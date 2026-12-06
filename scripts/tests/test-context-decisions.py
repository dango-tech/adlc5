#!/usr/bin/env python3
"""Decision memory: a new value ends the old one, reverts and Supersedes end facts, retrieval returns active facts only, off by default."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import assemble, decisions, ontology  # noqa: E402

D1, D2, D3 = 1_700_000_000, 1_700_100_000, 1_700_200_000


def commit(sha, ts, subject, files, body=""):
    return {"sha": sha * 40, "ts": ts, "subject": subject, "body": body, "files": files}


class DecisionTests(unittest.TestCase):
    def test_new_value_ends_old_one_and_keeps_it(self):
        facts = decisions.build([commit("b", D2, "Use k 14 (#2)", ["a.py"]), commit("a", D1, "Use k 10 (#1)", ["a.py"])])
        old, new = sorted(facts, key=lambda f: f["valid_from"])
        self.assertEqual(old["invalid_at"], new["valid_from"])
        self.assertEqual(old["superseded_by"], new["id"])
        self.assertIsNone(new["invalid_at"])
        self.assertEqual(len(facts), 2)  # invalidated, not deleted

    def test_active_is_as_of(self):
        facts = decisions.build([commit("b", D2, "Use k 14 (#2)", ["a.py"]), commit("a", D1, "Use k 10 (#1)", ["a.py"])])
        self.assertEqual([f["pr"] for f in decisions.active(facts, D1 + 5)], ["1"])
        self.assertEqual([f["pr"] for f in decisions.active(facts, D2 + 5)], ["2"])
        self.assertEqual(decisions.active(facts, D1 - 5), [])

    def test_revert_and_supersedes_end_facts(self):
        facts = decisions.build([
            commit("d", D3, "Replace the cache (#3)", ["c.py"], "Supersedes: #2"),
            commit("c", D3 - 10, 'Revert "Add x (#1)"', ["a.py"], "This reverts commit " + "a" * 40),
            commit("b", D2, "Add y (#2)", ["b.py"]),
            commit("a", D1, "Add x (#1)", ["a.py"])])
        by_pr = {f["pr"]: f for f in facts if f["subject"] in ("a.py", "b.py")}
        self.assertTrue(by_pr["1"]["invalid_at"] and by_pr["1"]["superseded_by"].startswith("revert:"))
        self.assertEqual(by_pr["2"]["superseded_by"], "pr:3")
        self.assertEqual([f["pr"] for f in decisions.active(facts, D3 + 5)], ["3"])

    def test_fix_and_revert_commits_carry_forward_on_the_file(self):
        facts = decisions.build([
            commit("d", D3, "Tune cache (#4)", ["a.py"]),
            commit("c", D3 - 10, 'Revert "Add y (#2)"', ["a.py"], "This reverts commit " + "b" * 40),
            commit("b", D2, "Add y (#2)", ["a.py"]),
            commit("a", D1, "Fix crash in cache (#1)", ["a.py"])])
        newest = max(facts, key=lambda f: f["valid_from"])
        self.assertEqual(newest["fixes"], ["a" * 40, "c" * 40])  # the fix and the revert, oldest first
        self.assertEqual(facts[0]["fixes"], ["a" * 40])  # a fix PR is its own first fix

    def test_rebuild_keeps_imported_model_facts_and_end_dates_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            decisions.write(ws, decisions.build([commit("a", D1, "Old (#1)", ["a.py"])]))
            self.assertEqual(decisions.import_facts(ws, [{"subject": "a.py", "value": "Model note", "valid_from": "2023-11-15T00:00:00Z", "commit": "m" * 40}]), 1)
            kept = [f for f in decisions.load(ws) if f["origin"] == "model"]
            self.assertEqual(len(kept), 1)
            rebuilt = decisions.add_model_facts(decisions.build([commit("b", D2, "New (#2)", ["a.py"]), commit("a", D1, "Old (#1)", ["a.py"])]), kept)
            model = next(f for f in rebuilt if f["origin"] == "model")
            self.assertTrue(model["invalid_at"])  # the later rules fact ended it
            self.assertEqual(len(decisions.active(rebuilt, D2 + 5)), 1)

    def test_sweep_with_supersedes_still_ends_the_old_fact(self):
        files = [f"f{i}.py" for i in range(decisions.MAX_FILES + 1)]
        facts = decisions.build([commit("b", D2, "Big sweep (#2)", files, "Supersedes: #1"), commit("a", D1, "Add x (#1)", ["a.py"])])
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["superseded_by"], "pr:2")

    def test_sweeps_and_non_pr_commits_make_no_facts(self):
        files = [f"f{i}.py" for i in range(decisions.MAX_FILES + 1)]
        self.assertEqual(decisions.build([commit("a", D1, "Big sweep (#1)", files), commit("b", D2, "no pr here", ["a.py"])]), [])

    def test_max_flag_comes_from_ontology(self):
        self.assertEqual(decisions.max_values(), {"decided": 1})
        facts = decisions.build([commit("b", D2, "B (#2)", ["a.py"]), commit("a", D1, "A (#1)", ["a.py"])], limits={})
        self.assertEqual(len(decisions.active(facts, D2 + 5)), 2)  # no max: both stay active

    def test_ontology_rejects_bad_max(self):
        onto = ontology.merge(ontology.load_yaml(ontology.DEFAULT_PATH), {}, "default")
        self.assertEqual(ontology.validate(onto), [])
        onto["relations"]["decided"]["max"] = 0
        self.assertTrue(any("max must be" in e for e in ontology.validate(onto)))

    def test_off_by_default_and_env_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ADLC5_DECISIONS", None)
            self.assertFalse(decisions.enabled())
            os.environ["ADLC5_DECISIONS"] = "1"
            self.assertTrue(decisions.enabled())

    def test_keep_n_holds_several_active_and_revert_still_ends_them(self):
        with mock.patch.object(decisions, "KEEP", 2):
            facts = decisions.build([commit("c", D3, "Use C (#3)", ["a.py"]), commit("b", D2, "Use B (#2)", ["a.py"]), commit("a", D1, "Use A (#1)", ["a.py"])])
        live = sorted(f["pr"] for f in decisions.active(facts, D3 + 5))
        self.assertEqual(live, ["2", "3"])  # A pushed out, B and C coexist
        with mock.patch.object(decisions, "KEEP", 2):
            reverted = decisions.build([commit("d", D3 + 9, 'Revert "Use C"', ["a.py"], "This reverts commit " + "c" * 40),
                                        commit("c", D3, "Use C (#3)", ["a.py"]), commit("b", D2, "Use B (#2)", ["a.py"])])
        self.assertEqual([f["pr"] for f in decisions.active(reverted, D3 + 20)], ["2"])

    def test_model_facts_honor_keep(self):
        row = lambda sha, ts: {"id": "m" + sha, "subject": "a.py", "relation": "decided", "value": "v", "detail": "", "valid_from": decisions.sig.iso(ts),
                               "invalid_at": None, "recorded_at": decisions.sig.iso(ts), "superseded_by": None, "commit": sha * 40, "pr": None, "origin": "model", "fixes": []}
        with mock.patch.object(decisions, "KEEP", 2):
            facts = decisions.add_model_facts([], [row("a", D1), row("b", D2), row("c", D3)])
        self.assertEqual(sorted(f["id"] for f in decisions.active(facts, D3 + 5)), ["mb", "mc"])

    def test_why_sidecar_survives_and_feeds_search_text(self):
        with tempfile.TemporaryDirectory() as t:
            ws = Path(t)
            self.assertEqual(decisions.import_why(ws, [{"commit": "a" * 40, "why": "  stale   reads\nbroke it "}, {"commit": "b"}]), 1)
            why = decisions.load_why(ws)
            self.assertEqual(why["a" * 40], "stale reads broke it")
            facts = decisions.build([commit("a", D1, "Use LRU (#1)", ["a.py"])])
            self.assertIn("stale reads", decisions.search_text(facts, why))


class AssembleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "cache.md").write_text("# Cache\n\nthe cache policy for retrieval\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        facts = decisions.build([commit("b", D2, "Cache policy is LRU (#2)", ["cache.md"]),
                                 commit("a", D1, "Cache policy is FIFO (#1)", ["cache.md"])])
        decisions.write(self.ws, facts)

    def tearDown(self):
        self.tmp.cleanup()

    def bundle(self, on, as_of):
        with mock.patch.dict(os.environ, {"ADLC5_DECISIONS": "1" if on else "0", "ADLC5_SEMANTICS": "0"}):
            return assemble.assemble(self.ws, "plan", "cache policy", as_of=as_of)

    def test_off_returns_no_decisions(self):
        self.assertEqual([i for i in self.bundle(False, D3)["items"] if i["source"] == "decisions"], [])

    def test_only_active_fact_is_returned(self):
        got = [i for i in self.bundle(True, D3)["items"] if i["source"] == "decisions"]
        self.assertEqual(len(got), 1)
        self.assertIn("LRU", got[0]["card"])
        self.assertNotIn("FIFO", got[0]["card"])
        early = [i for i in self.bundle(True, D1 + 5)["items"] if i["source"] == "decisions"]
        self.assertIn("FIFO", early[0]["card"])  # as of the earlier date the older fact was the active one



class WhyCardTests(AssembleTests):
    test_off_returns_no_decisions = test_only_active_fact_is_returned = None  # inherited cases already run above

    def test_card_shows_why_and_longer_history_when_asked(self):
        decisions.import_why(self.ws, [{"commit": "b" * 40, "why": "FIFO evicted hot keys"}])
        facts = decisions.build([commit("b", D2, "Cache policy is LRU (#2)", ["cache.md"]), commit("a", D1, "Cache policy is FIFO (#1)", ["cache.md"])],
                                limits={"decided": 2})
        decisions.write(self.ws, facts)
        with mock.patch.object(assemble, "DECISION_SHOWN", 2), mock.patch.object(decisions, "KEEP", 2):
            got = [i for i in self.bundle(True, D3)["items"] if i["source"] == "decisions"]
        self.assertIn("because FIFO evicted hot keys", got[0]["card"])
        self.assertIn("FIFO", got[0]["card"])  # both decisions are active under keep 2
        self.assertEqual(got[0]["commits"][:2], ["b" * 40, "a" * 40])


if __name__ == "__main__":
    unittest.main()

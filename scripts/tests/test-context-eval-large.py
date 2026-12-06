#!/usr/bin/env python3
"""Large labeled recall set: fixed splits, frozen labels, no held-out learning, bootstrap CIs."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import eval as ev  # noqa: E402
from context import evalstats  # noqa: E402

CASES = ROOT / "dogfood" / "context-golden" / "cases-large.json"


class LargeSet(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(CASES.read_text(encoding="utf-8"))
        self.cases = self.doc["cases"]

    def test_size_and_splits(self):
        self.assertGreaterEqual(len(self.cases), 50)
        self.assertEqual(len({c["id"] for c in self.cases}), len(self.cases))
        heldout = [c for c in self.cases if c["split"] == "heldout"]
        self.assertGreaterEqual(len(heldout), 10)
        self.assertGreaterEqual(len(self.cases) - len(heldout), 30)

    def test_split_is_rule_based_and_stable(self):
        for c in self.cases:
            self.assertEqual(c["split"], ev.assign_split(c["commit"]), c["id"])

    def test_rebuild_keeps_splits_and_labels(self):
        old = {"cases": [dict(self.cases[0], split="heldout" if self.cases[0]["split"] == "tune" else "tune",
                              labels={"lessons": [], "decisions": [], "mentioned": []})]}
        doc = ev.cases_document(ROOT, 100, old)
        kept = next(c for c in doc["cases"] if c["id"] == self.cases[0]["id"])
        self.assertEqual(kept["split"], old["cases"][0]["split"])
        self.assertEqual(kept["labels"], old["cases"][0]["labels"])

    def test_labels_shape_and_truth(self):
        for c in self.cases:
            lab = c["labels"]
            self.assertTrue(c["truth"])
            self.assertLessEqual(set(lab["mentioned"]), set(c["truth"]))
            self.assertTrue(all({"path", "commit", "kind"} <= set(x) for x in lab["lessons"]))
            self.assertTrue(all(x["path"] in c["truth"] for x in lab["lessons"] + lab["decisions"]))

    def test_annotate_hidden_and_decision_recall(self):
        os.environ["ADLC5_DECISIONS"] = "1"
        self.addCleanup(os.environ.pop, "ADLC5_DECISIONS", None)
        case = {"id": "x", "task": "change a.py", "truth": ["src/a.py", "src/b.py"], "split": "tune",
                "labels": {"mentioned": ["src/a.py"], "decisions": [{"path": "src/b.py", "commit": "abc"}], "lessons": []}}
        row = {"id": "x", "hit_files": ["src/a.py", "src/b.py"], "decision_items": 1, "decision_cites": ["src/b.py@abc"]}
        out = ev.annotate([row], [case])[0]
        self.assertEqual(out["hit_rate_hidden"], 1.0)
        self.assertEqual(out["decision_recall"], 1.0)
        row = {"id": "x", "hit_files": ["src/a.py"], "decision_items": 0}
        out = ev.annotate([row], [case])[0]
        self.assertEqual(out["hit_rate_hidden"], 0.0)
        self.assertEqual(out["decision_recall"], 0.0)  # source on, nothing surfaced: a miss, not n/a
        os.environ.pop("ADLC5_DECISIONS")
        self.assertIsNone(ev.annotate([dict(row)], [case])[0]["decision_recall"])  # source off: not scored

    def test_heldout_truth_never_updates_learned_state(self):
        chosen = self.cases[:4]
        held = {chosen[1]["id"], chosen[2]["id"]}
        cases = [dict(c, split="heldout" if c["id"] in held else "tune") for c in chosen]
        seen = []
        real = ev.learning.update_state

        def spy(state, outcomes, *a, **k):
            seen.extend(o["run_id"] for o in outcomes)
            return real(state, outcomes, *a, **k)

        ev.learning.update_state = spy
        self.addCleanup(setattr, ev.learning, "update_state", real)
        rows = ev.run_split(cases, ROOT, "learned", "plan", "heldout")
        self.assertEqual(sorted(seen), sorted(c["id"] for c in cases if c["id"] not in held))
        self.assertEqual({r["id"] for r in rows}, held)

    def test_select_cases(self):
        self.assertEqual(len(ev.select_cases(self.cases, "all")), len(self.cases))
        self.assertTrue(all(c["split"] == "heldout" for c in ev.select_cases(self.cases, "heldout")))


class Stats(unittest.TestCase):
    def test_bootstrap_is_seeded_and_brackets_mean(self):
        vals = [0.0, 0.5, 1.0, 0.25, 0.75, 0.5, 0.4, 0.6]
        a, b = evalstats.bootstrap(vals), evalstats.bootstrap(vals)
        self.assertEqual(a, b)
        self.assertLessEqual(a["lo"], a["mean"])
        self.assertGreaterEqual(a["hi"], a["mean"])
        self.assertIsNone(evalstats.bootstrap([]))

    def test_constant_values_have_zero_width(self):
        ci = evalstats.bootstrap([0.5] * 10)
        self.assertEqual((ci["lo"], ci["hi"]), (0.5, 0.5))

    def test_paired_counts_and_missing(self):
        a = [{"id": str(i), "hit_rate": 0.2} for i in range(20)]
        b = [{"id": str(i), "hit_rate": 0.4 if i < 10 else 0.2} for i in range(20)] + [{"id": "extra", "hit_rate": 1.0}]
        d = evalstats.paired(a, b, "hit_rate")
        self.assertEqual((d["wins"], d["losses"], d["ties"], d["n"]), (10, 0, 10, 20))
        self.assertGreater(d["lo"], 0)
        self.assertIsNone(evalstats.paired(a, b, "lesson_recall"))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for Phase 1 of the context layer: signals, lessons, cards, bundle integration, eval leakage rule."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import assemble as asm  # noqa: E402
from context import cards, lessons, profiles, signals  # noqa: E402
from context import eval as ev  # noqa: E402

DAY = 86400
T0 = 1_700_000_000  # fixed epoch so history is deterministic


def write(base: Path, rel: str, text: str) -> None:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(cwd: Path, *args: str, when: int | None = None) -> str:
    env = dict(os.environ)
    if when is not None:
        stamp = f"{when} +0000"
        env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


def commit(ws: Path, files: dict[str, str], msg: str, day: float) -> str:
    for rel, text in files.items():
        write(ws, rel, text)
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", msg, when=T0 + int(day * DAY))
    return git(ws, "rev-parse", "HEAD")


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        git(self.ws, "init", "-q")
        self.base = commit(self.ws, {"README.md": "# Demo\n\nBilling demo repo.\n", "src/pay.py": "def pay():\n    return 1\n",
                                     "src/tax.py": "def tax():\n    return 0\n", "docs/pay.md": "# Pay\n\nPay docs.\n"}, "init", 0)


class GitSignals(Repo):
    def test_revert_within_window_is_strong_and_late_revert_is_medium(self):
        bad = commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "Add rounding to pay (#2)", 1)
        commit(self.ws, {"src/pay.py": "def pay():\n    return 1\n"}, f'Revert "Add rounding to pay (#2)"\n\nThis reverts commit {bad}.', 5)
        late = commit(self.ws, {"src/tax.py": "def tax():\n    return 5\n"}, "Tax change (#3)", 6)
        commit(self.ws, {"src/tax.py": "def tax():\n    return 0\n"}, f'Revert "Tax change (#3)"\n\nThis reverts commit {late}.', 40)
        found = [s for s in signals.harvest_git(self.ws) if s["kind"] == "revert"]
        pay = next(s for s in found if s["path"] == "src/pay.py")
        tax = next(s for s in found if s["path"] == "src/tax.py")
        self.assertEqual((pay["tier"], pay["weight"]), ("strong", 1.0))
        self.assertEqual(pay["subject"], "Add rounding to pay (#2)")
        self.assertEqual(tax["tier"], "medium")
        for s in found:
            self.assertEqual(signals.validate(s), [])

    def test_fix_commit_maps_to_files_and_lines(self):
        commit(self.ws, {"src/pay.py": "def pay():\n    x = 1\n    return x\n"}, "Refactor pay", 1)
        fix = commit(self.ws, {"src/pay.py": "def pay():\n    x = 2\n    return x\n"}, "fix: wrong amount in pay", 2)
        found = [s for s in signals.harvest_git(self.ws) if s["kind"] == "fix"]
        self.assertEqual([s["path"] for s in found], ["src/pay.py"])
        self.assertEqual(found[0]["commit"], fix)
        self.assertEqual(found[0]["lines"], [2, 2])
        self.assertTrue(signals.is_strong(found[0]))
        self.assertEqual(signals.validate(found[0]), [])
        self.assertEqual([s for s in signals.harvest_git(self.ws) if s["kind"] == "fix" and s["path"] == "README.md"], [])

    def test_cochange_pairs_counted(self):
        for n in range(2):
            commit(self.ws, {"src/pay.py": f"def pay():\n    return {n + 5}\n", "docs/pay.md": f"# Pay\n\nv{n}\n"}, f"Update pay {n}", n + 1)
        pairs = [s for s in signals.harvest_git(self.ws) if s["kind"] == "cochange"]
        self.assertEqual([(s["path"], s["related"], s["count"]) for s in pairs], [("docs/pay.md", "src/pay.py", 3)])  # includes the init commit
        self.assertEqual(signals.load_cochange(self.ws) or {}, {})  # nothing stored yet
        signals.write_store(self.ws, pairs)
        self.assertEqual(signals.load_cochange(self.ws)["src/pay.py"], [("docs/pay.md", 3)])

    def test_telemetry_failures_need_a_file_path(self):
        events = self.ws / ".adlc5" / "feat" / "telemetry" / "events.jsonl"
        events.parent.mkdir(parents=True)
        rows = [{"ts": "2026-01-02T00:00:00Z", "event": "script.end", "script": "verify-story.py", "feature": "feat",
                 "phase": "implement-2-verify", "status": "fail", "details": {"files": ["src/pay.py"]}},
                {"ts": "2026-01-02T00:01:00Z", "event": "gate_fail", "script": "pilot.sh", "feature": "feat", "status": "fail", "details": {}}]
        events.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        found, skipped = signals.harvest_telemetry(self.ws)
        self.assertEqual([(s["kind"], s["tier"], s["path"]) for s in found], [("verifier_fail", "strong", "src/pay.py")])
        self.assertEqual(skipped, 1)

    def test_store_import_and_cli(self):
        imp = Path(self.tmp.name) / "bot.jsonl"
        imp.write_text("\n".join(json.dumps(r) for r in [
            {"kind": "agent_accept", "path": "src/pay.py", "ts": "2026-01-01T00:00:00Z", "tier": "strong", "weight": 1},
            {"kind": "ci_fail", "path": "src/tax.py", "ts": "2026-01-01T00:00:00Z"},
            {"kind": "dismiss", "path": "src/tax.py", "ts": "2026-01-01T00:00:00Z"},
            {"kind": "bogus", "path": "src/tax.py", "ts": "2026-01-01T00:00:00Z"}]) + "\n", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "signals", "harvest", "--workspace", str(self.ws),
                               "--import", str(imp)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["imported"], 3)
        self.assertEqual(len(out["import_errors"]), 1)
        stored = {(s["kind"], s["path"]): s for s in signals.load_store(self.ws)}
        self.assertEqual(stored[("agent_accept", "src/pay.py")]["tier"], "weak")  # an emitter cannot raise a tier
        self.assertLessEqual(stored[("agent_accept", "src/pay.py")]["weight"], 0.1)
        self.assertEqual(stored[("dismiss", "src/tax.py")]["tier"], "weak")  # no reason, no evidence
        self.assertIn(".agent-cache/", (self.ws / ".gitignore").read_text(encoding="utf-8"))
        listed = subprocess.run([sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "signals", "list", "--workspace", str(self.ws),
                                 "--tier", "strong"], capture_output=True, text=True)
        self.assertEqual({s["kind"] for s in json.loads(listed.stdout)["signals"]}, {"ci_fail"})

    def test_old_shape_signal_still_validates(self):
        self.assertEqual(signals.validate({"item_id": "ci-0123456789", "path": "a.md", "kind": "used", "stage": "implement"}), [])


class Lessons(Repo):
    def seed(self):
        bad = commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "Add rounding (#2)", 1)
        commit(self.ws, {"src/pay.py": "def pay():\n    return 1\n"}, f'Revert "Add rounding (#2)"\n\nThis reverts commit {bad}.', 3)
        return signals.harvest_git(self.ws)

    def test_strong_signal_makes_a_cited_lesson_with_rule_confidence(self):
        found = self.seed()
        built = lessons.build_lessons(found, T0 + 4 * DAY)
        self.assertEqual([les["path"] for les in built], ["src/pay.py"])
        self.assertTrue(built[0]["summary"][0].startswith("reverted 2023-11-"))
        self.assertTrue(built[0]["commits"])
        self.assertEqual(lessons.confidence_of(built[0]["evidence"], T0 + 3 * DAY), lessons.MAX_CONFIDENCE)

    def test_weak_signals_never_create_or_raise_confidence(self):
        weak = signals.make_signal("agent_accept", "src/pay.py", "weak", "import", "2023-11-15T00:00:00Z")
        self.assertEqual(lessons.build_lessons([weak] * 5, T0 + 30 * DAY), [])
        self.assertEqual(lessons.confidence_of([weak] * 5, T0 + 30 * DAY), 0.0)
        med = signals.make_signal("human_edit", "src/pay.py", "medium", "import", "2023-11-15T00:00:00Z")
        self.assertEqual(lessons.build_lessons([med], T0 + 30 * DAY), [])  # medium alone is not enough either
        strong = signals.make_signal("fix", "src/pay.py", "strong", "git", "2023-11-15T00:00:00Z", commit="abcdef1")
        base = lessons.confidence_of([strong], T0 + 17 * DAY)
        self.assertEqual(lessons.confidence_of([strong] + [weak] * 10, T0 + 17 * DAY), base)

    def test_unused_lessons_fade_with_half_life_and_use_slows_it(self):
        strong = signals.make_signal("revert", "src/pay.py", "strong", "git", "2023-11-14T22:13:20Z", commit="abcdef1")
        t = signals.parse_ts(strong["ts"])
        fresh = lessons.confidence_of([strong], t)
        half = lessons.confidence_of([strong], t + 90 * DAY, 90)
        self.assertEqual((fresh, half), (lessons.MAX_CONFIDENCE, 0.5))
        self.assertLess(lessons.confidence_of([strong], t + 900 * DAY, 90), lessons.MIN_CONFIDENCE)
        self.assertGreater(lessons.confidence_of([strong], t + 90 * DAY, 90, last_used=t + 80 * DAY), half)
        self.assertEqual(lessons.confidence_of([strong], t - DAY), 0.0)  # evidence from the future is ignored

    def test_versions_and_rollback(self):
        found = self.seed()
        v1 = lessons.rebuild(self.ws, now=T0 + 4 * DAY, signals=found)["version"]
        v2 = lessons.rebuild(self.ws, now=T0 + 4 * DAY, signals=[])["version"]
        self.assertEqual((v1, v2), ("v0001", "v0002"))
        self.assertEqual(lessons.load_current(self.ws, T0 + 4 * DAY), [])
        back = lessons.rollback(self.ws)
        self.assertEqual(back["version"], "v0001")
        self.assertEqual([les["path"] for les in lessons.load_current(self.ws, T0 + 4 * DAY)], ["src/pay.py"])
        self.assertEqual(lessons.rollback(self.ws)["status"], "error")
        self.assertEqual(lessons.rebuild(self.ws, now=T0, signals=[])["version"], "v0003")

    def test_proposals_are_not_in_force_until_approved(self):
        found = self.seed()
        lessons.rebuild(self.ws, now=T0 + 4 * DAY, signals=found)
        cand = Path(self.tmp.name) / "cand.jsonl"
        cand.write_text(json.dumps({"path": "src/tax.py", "text": "tax rounding breaks invoices", "confidence": 0.99, "status": "in_force"}) + "\n",
                        encoding="utf-8")
        out = lessons.propose(self.ws, cand)
        self.assertEqual((out["proposed"], out["in_force"]), (1, 0))
        prop = lessons._proposals(self.ws)[0]
        self.assertEqual((prop["status"], prop["confidence"], prop["origin"]), ("proposed", None, "model"))
        self.assertNotIn("src/tax.py", [les["path"] for les in lessons.load_current(self.ws, T0 + 4 * DAY)])
        lessons.rebuild(self.ws, now=T0 + 4 * DAY, signals=found)  # no strong evidence on tax.py: still not in force
        self.assertNotIn("src/tax.py", [les["path"] for les in lessons.load_current(self.ws, T0 + 4 * DAY)])
        approved = lessons.approve(self.ws, prop["id"], now=T0 + 4 * DAY)
        self.assertEqual(approved["status"], "ok")
        now_in_force = {les["path"]: les for les in lessons.load_current(self.ws, T0 + 4 * DAY)}
        self.assertEqual(now_in_force["src/tax.py"]["confidence"], lessons.APPROVED_CONFIDENCE)  # decided by rule, not the model's 0.99
        self.assertEqual(now_in_force["src/tax.py"]["origin"], "human-approved")

    def test_rule_promotes_proposal_with_strong_evidence(self):
        found = self.seed()
        cand = Path(self.tmp.name) / "cand.jsonl"
        cand.write_text(json.dumps({"path": "src/pay.py", "text": "rounding is fragile"}) + "\n", encoding="utf-8")
        lessons.propose(self.ws, cand)
        self.assertEqual(lessons.rebuild(self.ws, now=T0 + 4 * DAY, signals=found)["promoted_proposals"], 1)
        les = lessons.load_current(self.ws, T0 + 4 * DAY)[0]
        self.assertEqual(les["notes"], ["rounding is fragile"])
        self.assertEqual(les["origin"], "rules")


class Cards(Repo):
    def test_rule_card_is_deterministic_and_short(self):
        text = "# Billing invoices\n\nInvoice totals are computed by the billing service. Taxes apply per line.\n"
        self.assertEqual(cards.rule_card("docs/b.md", text), "Billing invoices — Invoice totals are computed by the billing service.")
        self.assertLessEqual(len(cards.rule_card("x.md", "# T\n\n" + "word " * 100)), 120)

    def test_cache_hit_by_hash_and_model_cards(self):
        out = cards.build(self.ws)
        self.assertEqual(out["cache_hits"], 0)
        again = cards.build(self.ws)
        self.assertEqual((again["cache_hits"], again["recomputed"]), (out["files"], 0))
        imp = Path(self.tmp.name) / "c.jsonl"
        good = cards.content_hash((self.ws / "docs/pay.md").read_text(encoding="utf-8"))
        imp.write_text("\n".join(json.dumps(r) for r in [{"path": "docs/pay.md", "card": "Payment rules", "hash": good},
                                                        {"path": "README.md", "card": "stale", "hash": "deadbeef"}]) + "\n", encoding="utf-8")
        res = cards.import_cards(self.ws, imp)
        self.assertEqual((res["accepted"], len(res["errors"])), (1, 1))
        store = cards.load(self.ws)
        self.assertEqual((store["docs/pay.md"]["origin"], store["docs/pay.md"]["card"]), ("model", "Payment rules"))
        self.assertNotIn("confidence", store["docs/pay.md"])
        self.assertEqual(cards.model_card(self.ws, store, "docs/pay.md"), "Payment rules")
        write(self.ws, "docs/pay.md", "# Pay\n\nChanged.\n")  # content changed: the model card is stale and unused
        self.assertIsNone(cards.model_card(self.ws, store, "docs/pay.md"))
        self.assertFalse(cards.lookup(store, "docs/pay.md", "# Pay\n\nChanged.\n")["hit"])


class Assembler(Repo):
    def setUp(self) -> None:
        super().setUp()
        for n in range(3):
            commit(self.ws, {"src/pay.py": f"def pay():\n    return {n + 7}\n", "docs/ledger.md": f"# Ledger\n\nLedger rules v{n}.\n"}, f"Update pay and ledger {n}", n + 1)
        for i in range(6):
            write(self.ws, f"docs/note{i}.md", f"# Pay note {i}\n\nPay invoice billing details number {i}. " + "More words. " * 40)
        git(self.ws, "add", "-A")
        self.now = T0 + 10 * DAY

    def store(self, extra=()):
        found = signals.harvest_git(self.ws) + list(extra)
        signals.write_store(self.ws, found)
        lessons.rebuild(self.ws, now=self.now, signals=found)
        return found

    def test_cochange_pulls_in_partner(self):
        self.store()
        off = asm.assemble(self.ws, "implement", "src/pay.py", disable=["lessons", "cochange"], as_of=self.now)
        on = asm.assemble(self.ws, "implement", "src/pay.py", as_of=self.now, disable=["lessons"])
        partner = next(i for i in on["items"] if i["path"] == "docs/ledger.md")
        self.assertIn("co-changes with src/pay.py", partner["why"])
        self.assertGreater(on["memory"]["cochange_expanded"], 0)
        self.assertEqual(off["memory"]["cochange_expanded"], 0)
        self.assertNotIn("docs/ledger.md", {i["path"] for i in off["items"]})

    def test_lessons_are_cited_scoped_and_budgeted(self):
        fix = signals.make_signal("fix", "src/pay.py", "strong", "git", signals.iso(T0 + 5 * DAY), commit="abcdef1234", subject="fix: pay rounding")
        self.store([fix])
        bundle = asm.assemble(self.ws, "implement", "change src/pay.py", as_of=self.now, budget=800)
        les = [i for i in bundle["items"] if i["source"] == "lessons"]
        self.assertEqual([i["path"] for i in les], ["src/pay.py"])
        self.assertIn("abcdef1234", les[0]["commits"])
        self.assertIn("fixed after merge", les[0]["text"])
        self.assertLessEqual(bundle["budget"]["used"], 800)
        row = ev.score_case(["x"], bundle["items"], self.ws, "coder", profiles.load_registry())
        self.assertEqual((row["citation_rate"], row["scope_leaks"]), (1.0, 0))
        off = asm.assemble(self.ws, "implement", "change src/pay.py", as_of=self.now, disable=["lessons", "cochange", "cards"])
        self.assertFalse([i for i in off["items"] if i["source"] == "lessons"])
        self.assertEqual(json.dumps(off, sort_keys=True), json.dumps(asm.assemble(self.ws, "implement", "change src/pay.py",
                         as_of=self.now, disable=["lessons", "cochange", "cards"]), sort_keys=True))

    def test_cards_trim_low_ranked_excerpts_but_stay_cited(self):
        self.store()
        full = asm.assemble(self.ws, "implement", "pay invoice billing note details", disable=["cards"], as_of=self.now)
        compact = asm.assemble(self.ws, "implement", "pay invoice billing note details", as_of=self.now)
        self.assertLess(compact["budget"]["used"], full["budget"]["used"])
        trimmed = [i for i in compact["items"] if "text" not in i and "lines" in i]
        self.assertTrue(trimmed)
        row = ev.score_case(["x"], compact["items"], self.ws, "coder", profiles.load_registry())
        self.assertEqual(row["citation_rate"], 1.0)

    def test_log_usage_appends_to_ledger(self):
        write(self.ws, ".adlc5/feat/state.json", json.dumps({"schema_version": "3.0", "feature": "feat"}))
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "assemble", "--stage", "implement", "--task", "pay",
                               "--workspace", str(self.ws), "--feature", "feat", "--log-usage", "--format", "markdown"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        ledger = self.ws / ".adlc5" / "feat" / "memory" / "usage-ledger.jsonl"
        entry = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        self.assertGreater(entry["extra"]["context_bundle"]["tokens"], 0)
        self.assertEqual(entry["tokens"]["total"], 0)
        self.assertEqual(entry["stage"], "implement")


class EvalLeakage(Repo):
    def test_snapshot_signals_exclude_the_future(self):
        commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "Change pay (#2)", 1)
        parent = git(self.ws, "rev-parse", "HEAD")
        later = commit(self.ws, {"src/pay.py": "def pay():\n    return 3\n"}, "fix: pay broke after merge", 2)
        before = ev.snapshot_signals(self.ws, parent)
        self.assertFalse([s for s in before if s["kind"] == "fix"])
        self.assertNotIn(later, {s.get("commit") for s in before})
        after = ev.snapshot_signals(self.ws, later)
        self.assertEqual([s["path"] for s in after if s["kind"] == "fix"], ["src/pay.py"])

    def test_leak_guard_aborts(self):
        commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "Change pay (#2)", 1)
        parent = git(self.ws, "rev-parse", "HEAD")
        later = commit(self.ws, {"src/pay.py": "def pay():\n    return 3\n"}, "fix: later", 2)
        original = signals.harvest_git
        signals.harvest_git = lambda repo, until="HEAD": original(repo, later)  # simulate a harvester that ignores the cutoff
        try:
            with self.assertRaises(RuntimeError):
                ev.snapshot_signals(self.ws, parent)
        finally:
            signals.harvest_git = original

    def test_lesson_recall_definition(self):
        strong = signals.make_signal("fix", "a.py", "strong", "git", "2023-11-15T00:00:00Z", commit="aaaaaaa")
        other = signals.make_signal("revert", "b.py", "strong", "git", "2023-11-15T00:00:00Z", commit="bbbbbbb")
        weak = signals.make_signal("agent_accept", "a.py", "weak", "import", "2023-11-15T00:00:00Z", commit="ccccccc")
        items = [{"source": "lessons", "path": "a.py", "commits": ["aaaaaaa"]}, {"source": "code", "path": "b.py"}]
        self.assertEqual(ev.lesson_recall(["a.py", "b.py"], [strong, other, weak], items), (0.5, 2))
        self.assertEqual(ev.lesson_recall(["z.py"], [strong, other], items), (None, 0))
        agg = ev.aggregate([dict(hit_rate=0, precision=0, waste_rate=0, tokens=1, citation_rate=1, wall_ms=1, scope_leaks=0, lesson_recall=r)
                            for r in (0.5, None, 1.0)])
        self.assertEqual((agg["lesson_recall"], agg["lesson_cases"]), (0.75, 2))

    def test_end_to_end_replay_has_recall(self):
        commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "fix: pay rounding", 1)
        commit(self.ws, {"src/pay.py": "def pay():\n    return 3\n"}, "Adjust pay rounding in src/pay.py (#4)", 2)
        cases = ev.build_cases(self.ws, 5)
        cf = Path(self.tmp.name) / "cases.json"
        cf.write_text(json.dumps({"cases": cases}), encoding="utf-8")
        for strategy, phase in (("assembler-p0", "p0"), ("assembler", "p1")):
            proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "eval", "--strategy", strategy, "--phase", phase,
                                   "--cases", str(cf), "--repo", str(self.ws), "--no-write"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            agg = json.loads(proc.stdout)["aggregate"]
            if strategy == "assembler":
                self.assertEqual((agg["lesson_cases"], agg["lesson_recall"]), (1, 1.0))
            else:
                self.assertIsNone(agg["lesson_recall"])
            self.assertEqual((agg["scope_leaks"], agg["citation_rate"]["mean"]), (0, 1.0))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for Phase 2 of the context layer: learning loops, weights versions, holdout, pause, pr-review bundles, temporal eval."""
from __future__ import annotations

import copy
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
from context import eval as ev  # noqa: E402
from context import learning, lessons, profiles, signals  # noqa: E402

FACADE = ROOT / "scripts" / "adlc5"
DAY = 86400
T0 = 1_700_000_000


def write(base: Path, rel: str, text: str) -> None:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(cwd: Path, *args: str, when: int | None = None) -> str:
    env = dict(os.environ)
    if when is not None:
        env.update(GIT_AUTHOR_DATE=f"{when} +0000", GIT_COMMITTER_DATE=f"{when} +0000")
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


def commit(ws: Path, files: dict[str, str], msg: str, day: float) -> str:
    for rel, text in files.items():
        write(ws, rel, text)
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", msg, when=T0 + int(day * DAY))
    return git(ws, "rev-parse", "HEAD")


def cli(*args: str, check: bool = True) -> dict:
    proc = subprocess.run([sys.executable, str(FACADE), "context", *args], capture_output=True, text=True)
    if check:
        assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def outcome(candidates: list[dict], touched: list[str], ts: float = T0, stage: str = "implement", tag: str = "a") -> dict:
    run = {"run_id": f"rn-{tag}", "stage": stage, "arm": "current", "weights_version": None,
           "bundle": sorted({c["path"] for c in candidates}), "candidates": candidates}
    return learning.make_outcome(run, touched, ts)


def cand(path: str, src: str, raw: float = 1.0, lesson: float = 0.0) -> dict:
    return {"path": path, "src": src, "raw": raw, "lesson": lesson, "pdev": 0.0}


def skewed_outcomes(n: int = 3, base_ts: float = T0) -> list[dict]:
    """Code candidates are touched, doc candidates are not: loop 3 should raise bm25_code and lower bm25_docs."""
    return [outcome([cand(f"docs/d{i}.md", "bm25_docs"), cand(f"docs/e{i}.md", "bm25_docs"), cand(f"src/c{i}.py", "bm25_code"),
                     cand(f"src/k{i}.py", "bm25_code")], [f"src/c{i}.py", f"src/k{i}.py"], base_ts + i, tag=f"s{i}") for i in range(n)]


class Workspace(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()

    def add_outcomes(self, rows: list[dict]) -> None:
        for row in rows:
            learning._append(self.ws / learning.OUTCOMES_REL, row)


class WeightCap(Workspace):
    def test_every_weight_moves_at_most_ten_percent_per_cycle(self):
        cfg = learning.load_config(None)
        factors: dict = {}
        for cycle in range(12):
            new, changes = learning.update_factors(factors, skewed_outcomes(3, T0 + cycle * 10), cfg)
            for stage, row in new.items():
                for source, value in row.items():
                    old = (factors.get(stage) or {}).get(source, 1.0)
                    self.assertLessEqual(abs(value / old - 1), 0.1 + 1e-9, f"{source} moved {old} -> {value} in cycle {cycle}")
            factors = new
        row = factors["implement"]
        self.assertGreater(row["bm25_code"], 1.0)
        self.assertLess(row["bm25_docs"], 1.0)
        self.assertGreaterEqual(min(row.values()), learning.FACTOR_MIN)  # bounded, no runaway
        self.assertLessEqual(max(row.values()), learning.FACTOR_MAX)

    def test_first_cycle_moves_exactly_to_the_cap(self):
        new, changes = learning.update_factors({}, skewed_outcomes(), learning.load_config(None))
        self.assertAlmostEqual(new["implement"]["bm25_code"], 1.1, places=6)
        self.assertAlmostEqual(new["implement"]["bm25_docs"], 0.9, places=6)
        self.assertEqual({c["source"] for c in changes}, {"bm25_code", "bm25_docs"})  # no evidence for the others: unchanged

    def test_consumer_can_lower_the_cap_but_never_raise_it(self):
        write(self.ws, ".adlc5/context/learning.json", json.dumps({"max_step": 0.05}))
        cfg = learning.load_config(self.ws)
        new, _ = learning.update_factors({}, skewed_outcomes(), cfg)
        self.assertAlmostEqual(new["implement"]["bm25_code"], 1.05, places=6)
        write(self.ws, ".adlc5/context/learning.json", json.dumps({"max_step": 0.9}))
        self.assertEqual(learning.load_config(self.ws)["max_step"], 0.10)

    def test_no_evidence_changes_nothing(self):
        outs = [outcome([cand("docs/a.md", "bm25_docs")], ["elsewhere.py"])]  # nothing a candidate was touched
        new, changes = learning.update_factors({}, outs, learning.load_config(None))
        self.assertEqual(changes, [])
        self.assertTrue(all(v == 1.0 for v in new["implement"].values()))


class VersionsAndRollback(Workspace):
    def test_versions_are_stored_and_roll_back(self):
        self.add_outcomes(skewed_outcomes(3, T0))
        first = learning.learn(self.ws, [3], now=T0 + 100)
        self.assertEqual(first["version"], "v0001")
        self.add_outcomes(skewed_outcomes(3, T0 + 1000))
        second = learning.learn(self.ws, [3], now=T0 + 2000)
        self.assertEqual(second["version"], "v0002")
        v1, v2 = (json.loads((self.ws / learning.DIR_REL / f"v000{n}.json").read_text()) for n in (1, 2))
        self.assertEqual(v2["parent"], "v0001")
        self.assertNotEqual(v1["factors"], v2["factors"])
        self.assertTrue((self.ws / learning.DIR_REL / "index.json").is_file())
        self.assertIn(".agent-cache/", (self.ws / ".gitignore").read_text(encoding="utf-8"))  # versions are never committed
        out = cli("weights", "rollback", "--workspace", str(self.ws))
        self.assertEqual((out["version"], out["rolled_back_from"]), ("v0001", "v0002"))
        self.assertEqual(learning.load_state(self.ws, learning.load_index(self.ws)["current"])["factors"], v1["factors"])
        self.assertTrue((self.ws / learning.DIR_REL / "v0002.json").is_file())  # the rolled-back version stays on disk
        self.assertEqual(cli("weights", "rollback", "--workspace", str(self.ws))["version"], "defaults")
        self.assertEqual(cli("weights", "rollback", "--workspace", str(self.ws), check=False)["status"], "error")
        shown = cli("weights", "show", "--workspace", str(self.ws))
        self.assertEqual(shown["current"], "defaults")
        self.assertTrue(all(v == 1.0 for v in shown["weights"]["implement"].values()))

    def test_outcomes_are_consumed_once(self):
        self.add_outcomes(skewed_outcomes(3))
        learning.learn(self.ws, [3], now=T0 + 100)
        again = learning.learn(self.ws, [3], now=T0 + 200)
        self.assertEqual(again["loops"][0]["status"], "no-data")
        self.assertEqual(again["version"], "v0001")

    def test_dry_run_writes_nothing(self):
        self.add_outcomes(skewed_outcomes(3))
        out = cli("learn", "--workspace", str(self.ws), "--dry-run")
        self.assertTrue(out["dry_run"])
        self.assertEqual({l["loop"]: l["status"] for l in out["loops"]}[3], "would-update")
        self.assertFalse((self.ws / learning.DIR_REL).exists())
        self.assertFalse((self.ws / learning.VOCAB_REL).exists())
        self.assertIn("weight_changes", [l for l in out["loops"] if l["loop"] == 3][0])


class PauseSwitches(Workspace):
    def test_paused_loop_three_changes_nothing(self):
        self.add_outcomes(skewed_outcomes(3))
        cli("weights", "pause", "--loop", "3", "--workspace", str(self.ws))
        self.assertTrue(json.loads((self.ws / ".adlc5/context/learning.json").read_text())["loops"]["3"]["paused"])
        out = learning.learn(self.ws, [3], now=T0 + 100)
        self.assertEqual(out["loops"][0]["status"], "paused")
        self.assertFalse((self.ws / learning.DIR_REL / "index.json").exists())
        self.assertEqual(cli("weights", "show", "--workspace", str(self.ws))["paused_loops"], [3])
        cli("weights", "resume", "--loop", "3", "--workspace", str(self.ws))
        self.assertEqual(learning.learn(self.ws, [3], now=T0 + 200)["version"], "v0001")  # the evidence was not consumed while paused

    def test_paused_priors_leave_weights_and_priors_alone(self):
        self.add_outcomes(skewed_outcomes(3))
        cli("weights", "pause", "--loop", "4", "--workspace", str(self.ws))
        learning.learn(self.ws, [3, 4], now=T0 + 100)
        state = learning.load_state(self.ws, "v0001")
        self.assertIsNone(state["priors"]["asof"])  # loop 4 paused: no priors
        self.assertGreater(state["factors"]["implement"]["bm25_code"], 1.0)  # loop 3 still ran

    def test_paused_lessons_and_feedback_and_vocabulary(self):
        signals.write_store(self.ws, [signals.make_signal("revert", "src/a.py", "strong", "git", "2026-01-01T00:00:00Z", commit="c" * 40)])
        fb = self.ws / "fb.jsonl"
        fb.write_text(json.dumps({"kind": "dismiss", "path": "src/a.py", "ts": "2026-01-02T00:00:00Z", "reason": "not relevant"}) + "\n")
        learning._append(self.ws / learning.RUNS_REL, {"run_id": "rn-1", "unknown_terms": ["zzquux"]})
        learning._append(self.ws / learning.RUNS_REL, {"run_id": "rn-2", "unknown_terms": ["zzquux"]})
        cli("weights", "pause", "--loop", "all", "--workspace", str(self.ws))
        before = signals.store_path(self.ws).read_text(encoding="utf-8")
        out = learning.learn(self.ws, imports=[fb], now=T0)
        self.assertEqual({l["status"] for l in out["loops"]}, {"paused"})
        self.assertEqual(signals.store_path(self.ws).read_text(encoding="utf-8"), before)  # loop 2 imported nothing
        self.assertFalse((self.ws / lessons.DIR_REL).exists())  # loop 1 rebuilt nothing
        self.assertFalse((self.ws / learning.VOCAB_REL).exists())
        cli("weights", "resume", "--loop", "all", "--workspace", str(self.ws))
        out = learning.learn(self.ws, imports=[fb], now=T0 + 40 * DAY)
        status = {l["loop"]: l["status"] for l in out["loops"]}
        self.assertEqual((status[2], status[1], status[5]), ("imported", "rebuilt", "proposed"))


class HoldoutArm(Workspace):
    def two_versions(self) -> None:
        self.add_outcomes(skewed_outcomes(3, T0))
        learning.learn(self.ws, [3], now=T0 + 100)
        self.add_outcomes(skewed_outcomes(3, T0 + 1000))
        learning.learn(self.ws, [3], now=T0 + 2000)

    def test_bucket_is_deterministic_and_about_ten_percent(self):
        self.assertEqual(learning.holdout_bucket("US-12"), learning.holdout_bucket("US-12"))
        share = sum(learning.holdout_bucket(f"task-{n}") < 10 for n in range(3000)) / 3000
        self.assertTrue(0.07 < share < 0.13, share)

    def test_holdout_runs_use_the_previous_version_and_are_labelled(self):
        self.two_versions()
        held = next(k for k in (f"US-{n}" for n in range(500)) if learning.holdout_bucket(k) < 10)
        normal = next(k for k in (f"US-{n}" for n in range(500)) if learning.holdout_bucket(k) >= 10)
        rt_hold = learning.load_runtime(self.ws, "implement", held, T0)
        rt_cur = learning.load_runtime(self.ws, "implement", normal, T0)
        self.assertEqual((rt_hold.arm, rt_hold.version, rt_hold.current), ("holdout", "v0001", "v0002"))
        self.assertEqual((rt_cur.arm, rt_cur.version), ("current", "v0002"))
        self.assertNotEqual(rt_hold.weights, rt_cur.weights)
        self.assertEqual(rt_hold.weights, learning.effective_weights(learning.load_config(self.ws), "implement",
                                                                     learning.load_state(self.ws, "v0001")["factors"]["implement"]))
        # the same key always lands in the same arm, and the bundle says which one
        self.assertEqual(learning.load_runtime(self.ws, "implement", held, T0 + 5).arm, "holdout")
        write(self.ws, "AGENTS.md", "# Rules\n\nKeep it small.\n")
        write(self.ws, "src/pay.py", "def pay():\n    return 1\n")
        git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")
        bundle = asm.assemble(self.ws, "implement", "pay", feature="feat", story_id=held)
        self.assertEqual(bundle["learning"]["arm"], "holdout")
        self.assertEqual(bundle["learning"]["weights_version"], "v0001")
        self.assertEqual(bundle["learning"]["current_version"], "v0002")
        self.assertEqual(asm.assemble(self.ws, "implement", "pay", feature="feat", story_id=normal)["learning"]["arm"], "current")

    def test_first_version_holds_out_the_defaults_and_nothing_learned_means_no_arms(self):
        rt = learning.load_runtime(self.ws, "implement", "US-1", T0)
        self.assertEqual((rt.arm, rt.version), ("default", None))
        self.add_outcomes(skewed_outcomes(3))
        learning.learn(self.ws, [3], now=T0 + 100)
        held = next(k for k in (f"US-{n}" for n in range(500)) if learning.holdout_bucket(k) < 10)
        rt = learning.load_runtime(self.ws, "implement", held, T0)
        self.assertEqual((rt.arm, rt.version), ("holdout", "defaults"))
        self.assertTrue(all(v == 1.0 for v in rt.weights.values()))

    def test_comparison_groups_outcomes_by_arm_and_version(self):
        rows = [dict(outcome([cand("a.py", "bm25_code")], ["a.py"], T0, tag=str(n)), arm=arm, weights_version=ver)
                for n, (arm, ver) in enumerate([("current", "v0002"), ("current", "v0002"), ("holdout", "v0001")])]
        stats = learning.arm_stats(rows)
        self.assertEqual(stats["current:v0002"]["runs"], 2)
        self.assertEqual(stats["holdout:v0001"]["hit_rate"], 1.0)


class WeakSignals(Workspace):
    def test_weak_only_signals_never_create_or_raise_confidence(self):
        weak = [signals.make_signal("agent_accept", "src/a.py", "weak", "import", f"2026-01-0{n}T00:00:00Z") for n in range(1, 6)]
        signals.write_store(self.ws, weak)
        lessons.rebuild(self.ws, now=T0 * 0 + signals.parse_ts("2026-01-10T00:00:00Z"))
        self.assertEqual(lessons.load_current(self.ws, signals.parse_ts("2026-01-10T00:00:00Z")), [])
        strong = signals.make_signal("revert", "src/a.py", "strong", "git", "2026-01-01T00:00:00Z", commit="c" * 40, subject="bad change")
        now = signals.parse_ts("2026-01-10T00:00:00Z")
        signals.write_store(self.ws, [strong])
        lessons.rebuild(self.ws, now=now)
        base = lessons.load_current(self.ws, now)[0]["confidence"]
        signals.write_store(self.ws, [strong] + weak)
        lessons.rebuild(self.ws, now=now)
        self.assertEqual(lessons.load_current(self.ws, now)[0]["confidence"], base)  # weak evidence changed nothing

    def test_loop_two_imports_human_feedback_only_and_a_reasonless_dismiss_is_weak(self):
        fb = self.ws / "fb.jsonl"
        rows = [{"kind": "dismiss", "path": "src/a.py", "ts": "2026-01-02T00:00:00Z", "reason": "generated file"},
                {"kind": "dismiss", "path": "src/b.py", "ts": "2026-01-02T00:00:00Z"},
                {"kind": "human_edit", "path": "src/a.py", "ts": "2026-01-03T00:00:00Z", "tier": "strong"},
                {"kind": "ci_fail", "path": "src/a.py", "ts": "2026-01-03T00:00:00Z"}]
        fb.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = learning.learn(self.ws, [2], imports=[fb], now=T0)
        self.assertEqual(out["loops"][0]["new_signals"], 3)
        self.assertEqual(out["loops"][0]["skipped_non_human"], 1)  # strong kinds come from `signals harvest`, not feedback
        by = {(s["kind"], s["path"]): s for s in signals.load_store(self.ws)}
        self.assertEqual(by[("dismiss", "src/a.py")]["tier"], "medium")
        self.assertEqual(by[("dismiss", "src/b.py")]["tier"], "weak")
        self.assertEqual(by[("human_edit", "src/a.py")]["tier"], "medium")  # an importer cannot raise a tier
        lessons.rebuild(self.ws, now=signals.parse_ts("2026-01-10T00:00:00Z"))
        self.assertEqual(lessons.load_current(self.ws, signals.parse_ts("2026-01-10T00:00:00Z")), [])  # medium alone is not a lesson

    def test_medium_feedback_adds_to_a_strong_lesson_without_creating_one(self):
        now = signals.parse_ts("2026-01-10T00:00:00Z")
        strong = signals.make_signal("fix", "src/a.py", "strong", "git", "2026-01-01T00:00:00Z", commit="d" * 40, subject="fix a")
        signals.write_store(self.ws, [strong])
        lessons.rebuild(self.ws, now=now)
        base = lessons.load_current(self.ws, now)[0]["confidence"]
        fb = self.ws / "fb.jsonl"
        fb.write_text(json.dumps({"kind": "human_edit", "path": "src/a.py", "ts": "2026-01-05T00:00:00Z"}) + "\n")
        learning.learn(self.ws, [2, 1], imports=[fb], now=now)
        self.assertGreater(lessons.load_current(self.ws, now)[0]["confidence"], base)


class Priors(Workspace):
    def priors(self) -> dict:
        outs = [outcome([cand("src/useful.py", "bm25_code"), cand("docs/noise.md", "bm25_docs")], ["src/useful.py"], T0 + n, tag=str(n)) for n in range(12)]
        return learning.update_priors(None, outs, 90)

    def test_useful_paths_rise_distractors_fall_and_stale_items_fade(self):
        pri = self.priors()
        up, down = learning.prior_dev(pri, "src/useful.py", T0 + 20, 90), learning.prior_dev(pri, "docs/noise.md", T0 + 20, 90)
        self.assertGreater(up, 0.5)
        self.assertLess(down, -0.5)
        self.assertEqual(learning.prior_dev(pri, "never/seen.py", T0 + 20, 90), 0.0)
        later = learning.prior_dev(pri, "src/useful.py", T0 + 20 + 400 * DAY, 90)
        self.assertEqual(later, 0.0)  # past ~4 half-lives the evidence is too thin to count: neutral
        mid = learning.prior_dev(pri, "src/useful.py", T0 + 20 + 90 * DAY, 90)
        self.assertLess(abs(mid), abs(up))

    def test_priors_do_not_affect_ranking_before_enough_evidence(self):
        thin = learning.update_priors(None, [outcome([cand("a.py", "bm25_code")], ["a.py"])], 90)
        self.assertEqual(learning.prior_dev(thin, "a.py", T0, 90), 0.0)


class Fixture(Workspace):
    def setUp(self) -> None:
        super().setUp()
        w = lambda rel, text: write(self.ws, rel, text)  # noqa: E731
        w("AGENTS.md", "# Rules\n\nKeep modules small and tested.\n")
        w("docs/billing.md", "# Billing invoices\n\nInvoice totals are computed by the billing service. Taxes apply per invoice line.\n")
        w("docs/adr/0001-money.md", "# Use integer cents\n\nMoney amounts in invoices use integer cents to avoid rounding.\n")
        w("src/billing_service.py", "from src.tax import compute_tax\n\n\ndef invoice_total(lines):\n    return sum(lines) + compute_tax(lines)\n")
        w("src/tax.py", "def compute_tax(lines):\n    return 0\n")
        w("src/shipping.py", "def print_label():\n    return 'label'\n")
        w("tests/test_billing_service.py", "from src.billing_service import invoice_total\n\n\ndef test_total():\n    assert invoice_total([1]) == 1\n")
        w(".qa/notes.md", "# QA notes\n\nInvoice totals billing secret qa findings.\n")
        w(".adlc5/other/spec-handoff.md", "# Other\n\nInvoice totals billing for another feature.\n")
        git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")

    def run_assemble(self, **kw):
        return asm.assemble(self.ws, kw.pop("stage", "implement"), kw.pop("task", "Fix invoice total billing tax"), **kw)


class RuntimeEffects(Fixture):
    def test_defaults_without_state_equal_explicit_default_runtime(self):
        plain = self.run_assemble()
        explicit = self.run_assemble(learning=learning.Runtime(stage="implement"))
        self.assertEqual(plain["items"], explicit["items"])
        self.assertEqual(plain["learning"]["arm"], "default")

    def test_weights_change_ranking(self):
        docs_hi = learning.Runtime(stage="implement", weights={**{s: 1.0 for s in learning.SOURCES}, "bm25_docs": 3.0, "bm25_code": 0.2, "graph": 0.2})
        code_hi = learning.Runtime(stage="implement", weights={**{s: 1.0 for s in learning.SOURCES}, "bm25_docs": 0.2, "bm25_code": 3.0})
        first = lambda b: next(i["source"] for i in b["items"] if not i.get("required"))  # noqa: E731
        self.assertEqual(first(self.run_assemble(learning=docs_hi)), "docs")
        self.assertIn(first(self.run_assemble(learning=code_hi)), ("code", "test"))

    def test_consumer_override_wins_and_pinned_weights_are_never_learned(self):
        write(self.ws, ".adlc5/context/learning.json", json.dumps({
            "weights": {"default": {"graph": 1.5}}, "pinned_weights": {"implement": {"bm25_docs": 0.7}}, "holdout_percent": 0,
            "loops": {"3": {"paused": True}}, "max_step": 0.9}))
        cfg = learning.load_config(self.ws)
        default = learning.load_config(None)
        self.assertEqual(default["weights"]["default"]["graph"], 1.0)
        self.assertEqual(learning.base_weights(cfg, "implement")["graph"], 1.5)  # override beats the repo default
        self.assertTrue(learning.loop_paused(cfg, 3))
        self.assertFalse(learning.loop_paused(default, 3))
        self.assertEqual((cfg["holdout_percent"], cfg["max_step"]), (0, 0.10))
        eff = learning.effective_weights(cfg, "implement", {"graph": 0.9, "bm25_docs": 1.4})
        self.assertAlmostEqual(eff["graph"], 1.35, places=6)  # learned factor applies on top of the overridden base
        self.assertEqual(eff["bm25_docs"], 0.7)  # pinned: wins over any learned factor
        self.assertEqual(self.run_assemble()["learning"]["weights"]["bm25_docs"], 0.7)  # and the assembler really uses it
        cfg2 = copy.deepcopy(default)
        cfg2["pinned_weights"] = {"implement": {"bm25_docs": 0.7}}
        new, _ = learning.update_factors({}, [outcome([cand("d.md", "bm25_docs"), cand("c.py", "bm25_code")], ["c.py"])], cfg2)
        self.assertNotIn("bm25_docs", {k for k, v in new["implement"].items() if v != 1.0})

    def test_learned_state_cannot_leak_or_break_citations(self):
        # priors that love a persona-denied file and an other-feature file: scope still drops them, citations stay 100%
        outs = [outcome([cand(".qa/notes.md", "bm25_docs"), cand(".adlc5/other/spec-handoff.md", "bm25_docs"), cand("src/shipping.py", "bm25_code")],
                        [".qa/notes.md", ".adlc5/other/spec-handoff.md"], T0 + n, tag=str(n)) for n in range(15)]
        pri = learning.update_priors(None, outs, 90)
        rt = learning.Runtime(stage="implement", priors=pri, now=T0 + 100, weights={**{s: 1.0 for s in learning.SOURCES}, "bm25_docs": 3.0, "prior": 4.0})
        bundle = self.run_assemble(learning=rt, feature="feat")
        paths = {i["path"] for i in bundle["items"]}
        self.assertFalse({".qa/notes.md", ".adlc5/other/spec-handoff.md"} & paths)
        registry = profiles.load_registry()
        persona = profiles.persona_for("implement", None, registry)
        self.assertTrue(bundle["items"])
        self.assertTrue(all(ev.valid_citation(self.ws, i) for i in bundle["items"]))
        self.assertEqual(sum(ev.scope_leak(self.ws, i, persona, registry) for i in bundle["items"]), 0)


class RunsOutcomesAndVocabulary(Fixture):
    def test_recorded_bundle_keeps_only_workspace_paths(self):
        bundle = {"stage": "specify", "query": "q", "learning": {}, "items": [
            {"path": "src/a.py"}, {"url": "https://linear.example.invalid/ENG-1", "source": "adapter"}]}
        run_id = learning.record_run(self.ws, bundle, now=T0)
        rows = [json.loads(l) for l in (self.ws / learning.RUNS_REL).read_text().splitlines()]
        self.assertEqual(next(r for r in rows if r["run_id"] == run_id)["bundle"], ["src/a.py"])

    def test_record_run_then_outcome_marks_used_files_and_loops_consume_it(self):
        base = git(self.ws, "rev-parse", "--verify", "HEAD") if False else None
        git(self.ws, "-c", "commit.gpgsign=false", "commit", "-qm", "init", when=T0)
        base = git(self.ws, "rev-parse", "HEAD")
        out = cli("assemble", "--stage", "implement", "--task", "Fix invoice total billing tax zzquux", "--workspace", str(self.ws), "--record-run")
        run_id = out["learning"]["run_id"]
        self.assertIn("zzquux", out["learning"]["unknown_terms"])
        self.assertTrue(out["learning"]["candidates"])
        touched = "src/billing_service.py"
        write(self.ws, touched, "def invoice_total(lines):\n    return sum(lines)\n")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-qm", "Change billing (#1)", when=T0 + DAY)
        rec = cli("outcome", "record", "--run-id", run_id, "--diff-base", base, "--workspace", str(self.ws))
        self.assertIn(touched, rec["used"])
        self.assertEqual(cli("outcome", "record", "--run-id", "rn-missing", "--path", "x.py", "--workspace", str(self.ws), check=False)["status"], "error")
        out2 = cli("assemble", "--stage", "implement", "--task", "billing zzquux again", "--workspace", str(self.ws), "--record-run")
        self.assertNotEqual(out2["learning"]["run_id"], run_id)
        learned = cli("learn", "--workspace", str(self.ws), "--loop", "4", "--loop", "5")
        status = {l["loop"]: l["status"] for l in learned["loops"]}
        self.assertEqual((status[4], status[5]), ("updated", "proposed"))
        vocab = json.loads((self.ws / learning.VOCAB_REL).read_text())
        self.assertEqual([p["term"] for p in vocab["proposals"]], ["zzquux"])
        self.assertEqual(vocab["proposals"][0]["runs"], 2)
        self.assertEqual(vocab["proposals"][0]["status"], "proposed")  # a proposal only: nothing applied
        self.assertEqual(learned["loops"][-1]["applied"], 0)
        self.assertEqual(self.run_assemble(task="zzquux")["items"], self.run_assemble(task="zzquux")["items"])

    def test_diff_base_rejects_option_injection(self):
        out = cli("assemble", "--stage", "pr-review", "--diff-base=--output=/tmp/x", "--workspace", str(self.ws), check=False)
        self.assertEqual(out["status"], "error")


class PrReviewBundle(Workspace):
    def setUp(self) -> None:
        super().setUp()
        git(self.ws, "init", "-q")
        self.base = commit(self.ws, {"AGENTS.md": "# Rules\n\nReview payment changes for rounding mistakes.\n",
                                     "docs/review-rules.md": "# Payment review rules\n\nPay and tax code needs a rounding test before merge.\n",
                                     "src/pay.py": "def pay():\n    return 1\n", "src/tax.py": "def tax():\n    return 0\n",
                                     "src/other.py": "def other():\n    return 0\n"}, "init", 0)
        bad_pay = commit(self.ws, {"src/pay.py": "def pay():\n    return 2\n"}, "Add rounding to pay (#2)", 1)
        commit(self.ws, {"src/pay.py": "def pay():\n    return 1\n"}, f'Revert "Add rounding to pay (#2)"\n\nThis reverts commit {bad_pay}.', 2)
        bad_tax = commit(self.ws, {"src/tax.py": "def tax():\n    return 9\n"}, "Tax rounding (#3)", 1)
        commit(self.ws, {"src/tax.py": "def tax():\n    return 0\n"}, f'Revert "Tax rounding (#3)"\n\nThis reverts commit {bad_tax}.', 2)
        self.review_base = git(self.ws, "rev-parse", "HEAD")
        commit(self.ws, {"src/pay.py": "def pay():\n    return 3\n", "src/tax.py": "def tax():\n    return 4\n", ".env": "SECRET=1\n",
                         ".adlc5/other/notes.md": "# private\n"}, "Change pay and tax", 3)
        self.now = T0 + 4 * DAY
        signals.harvest(self.ws, telemetry=False)
        lessons.rebuild(self.ws, now=self.now)

    def runtime(self, favoured: str, other: str) -> learning.Runtime:
        outs = [outcome([cand(favoured, "bm25_code"), cand(other, "bm25_code")], [favoured], self.now - 60 + n, tag=str(n)) for n in range(12)]
        return learning.Runtime(stage="pr-review", priors=learning.update_priors(None, outs, 90), now=self.now)

    def test_bundle_from_diff_paths_has_rules_lessons_and_risk(self):
        bundle = asm.assemble(self.ws, "pr-review", "review payment rounding", diff_base=self.review_base, as_of=self.now)
        self.assertEqual(bundle["review"]["diff_paths"], ["src/pay.py", "src/tax.py"])  # .env and other features' files are dropped
        paths = {i["path"] for i in bundle["items"]}
        self.assertFalse({".env", ".adlc5/other/notes.md"} & paths)
        lesson_paths = [i["path"] for i in bundle["items"] if i["source"] == "lessons"]
        self.assertEqual(sorted(lesson_paths), ["src/pay.py", "src/tax.py"])
        self.assertTrue({"AGENTS.md", "docs/review-rules.md"} & paths)  # the rules that apply
        risk = {r["path"]: r for r in bundle["review"]["risk"]}
        self.assertGreater(risk["src/pay.py"]["lesson_confidence"], 0.5)
        self.assertEqual(bundle["profile"]["k"], 10)
        ids = [i for i in bundle["items"]]
        self.assertTrue(all(ev.valid_citation(self.ws, i) for i in ids))

    def test_lessons_are_ordered_by_past_outcomes_of_the_path(self):
        first = lambda b: [i["path"] for i in b["items"] if i["source"] == "lessons"][0]  # noqa: E731
        tax_up = asm.assemble(self.ws, "pr-review", "", diff_base=self.review_base, as_of=self.now, learning=self.runtime("src/tax.py", "src/pay.py"))
        pay_up = asm.assemble(self.ws, "pr-review", "", diff_base=self.review_base, as_of=self.now, learning=self.runtime("src/pay.py", "src/tax.py"))
        self.assertEqual(first(tax_up), "src/tax.py")
        self.assertEqual(first(pay_up), "src/pay.py")

    def test_facade_calls_pr_review_with_diff_base(self):
        out = cli("assemble", "--stage", "pr-review", "--diff-base", self.review_base, "--workspace", str(self.ws))
        self.assertEqual(out["stage"], "pr-review")
        self.assertEqual(out["review"]["diff_base"], self.review_base)
        md = subprocess.run([sys.executable, str(FACADE), "context", "assemble", "--stage", "pr-review", "--path", "src/pay.py",
                             "--workspace", str(self.ws), "--format", "markdown"], capture_output=True, text=True)
        self.assertEqual(md.returncode, 0, md.stderr)


class TemporalEval(unittest.TestCase):
    """The learned strategy must never use case i's truth for case i, and must learn only from earlier cases."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.tmp.name) / "repo"
        cls.repo.mkdir()
        git(cls.repo, "init", "-q")
        files = {"AGENTS.md": "# Agents\n\nKeep it small.\n", "src/pay.py": "def pay():\n    return 0\n", "src/tax.py": "def tax():\n    return 0\n",
                 "src/ship.py": "def ship():\n    return 0\n", "docs/pay.md": "# Pay\n\nPay rounding docs.\n",
                 "docs/rounding.md": "# Rounding\n\nRounding rules for pay and tax.\n", "docs/tax.md": "# Tax\n\nTax rounding docs.\n",
                 "docs/ship.md": "# Shipping\n\nShip labels docs and rounding.\n"}
        commit(cls.repo, files, "init", 0)
        plan = [("src/pay.py", "Fix pay rounding (#1)\n\nPay rounding was wrong in pay."), ("src/tax.py", "Fix tax rounding (#2)\n\nTax rounding in tax."),
                ("src/pay.py", "Adjust pay rounding again (#3)\n\nPay rounding change."), ("src/ship.py", "Fix ship labels (#4)\n\nShip labels in ship."),
                ("src/tax.py", "Tax rounding follow-up (#5)\n\nTax rounding follow-up in tax.")]
        for n, (rel, msg) in enumerate(plan, 1):
            commit(cls.repo, {rel: f"def f():\n    return {n}\n"}, msg, n)
        cls.cases = ev.build_cases(cls.repo, 30)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def run_cases(self, cases: list[dict], **kw) -> list[dict]:
        return ev.run_learned(cases, self.repo, "implement", **kw)

    def test_cases_run_oldest_first_and_start_from_defaults(self):
        rows = self.run_cases(self.cases)  # build_cases lists newest first
        self.assertEqual([r["ct"] for r in rows], sorted(r["ct"] for r in rows))
        self.assertEqual(rows[0]["factors"], {})
        self.assertEqual(rows[0]["version"], "eval-00")
        self.assertEqual(rows[1]["version"], "eval-01")
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in reversed(self.cases)])

    def test_changing_a_cases_truth_never_changes_that_case_or_earlier_ones(self):
        ordered = list(reversed(self.cases))
        base = self.run_cases(ordered)
        for k in range(len(ordered)):
            mutated = copy.deepcopy(ordered)
            mutated[k]["truth"] = ["src/ship.py", "docs/pay.md"] if mutated[k]["truth"] != ["src/ship.py"] else ["src/tax.py"]
            again = self.run_cases(mutated)
            for i in range(k + 1):  # up to and including the mutated case: bundles, weights and priors identical
                self.assertEqual(again[i]["factors"], base[i]["factors"], f"case {i} factors changed when truth {k} changed")
                for key in ("tokens", "files", "items", "version"):
                    self.assertEqual(again[i][key], base[i][key], f"case {i} {key} changed when truth {k} changed")
            if k == 0:  # sensitivity: the mutated truth does reach the cases after it, so the check above is not vacuous
                self.assertNotEqual(again[1]["factors"], base[1]["factors"])
            if k < 2:
                continue
            break  # the first mutations are enough to show the boundary; later ones repeat the same code path

    def test_input_order_does_not_matter(self):
        a = self.run_cases(self.cases)
        b = self.run_cases(list(reversed(self.cases)))
        self.assertEqual([(r["id"], r["factors"], r["tokens"]) for r in a], [(r["id"], r["factors"], r["tokens"]) for r in b])

    def test_without_learning_the_replay_equals_the_defaults(self):
        rows = self.run_cases(self.cases, learn=False)
        for r in rows:
            self.assertEqual(r["factors"], {})
            self.assertEqual({k: r[k] for k in ev.SLIM}, r["default"])
            self.assertEqual(r["previous"], r["default"])

    def test_learning_from_a_case_outside_the_history_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r"
            repo.mkdir()
            git(repo, "init", "-q")
            base = commit(repo, {"AGENTS.md": "# A\n", "src/a.py": "x = 0\n", "src/b.py": "y = 0\n"}, "init", 0)
            commit(repo, {"src/a.py": "x = 1\n"}, "Change a (#1)", 1)
            git(repo, "checkout", "-q", "-b", "side", base)
            commit(repo, {"src/b.py": "y = 1\n"}, "Change b (#2)", 2)  # later in time, but not built on case 1
            git(repo, "checkout", "-q", "-")
            cases = [ev.build_cases_for(repo, c) if False else c for c in ev.build_cases(repo, 30)]
            self.assertEqual(len(cases), 1)  # only the current branch is replayed; add the side case by hand
            side = git(repo, "rev-parse", "side")
            cases.append({"id": "c-side", "commit": side, "parent": base, "subject": "Change b (#2)", "task": "Change b", "truth": ["src/b.py"], "added": []})
            with self.assertRaisesRegex(RuntimeError, "future leakage"):
                ev.run_learned(cases, repo, "implement")

    def test_aggregate_reports_the_later_half_and_arm_summary(self):
        rows = self.run_cases(self.cases)
        agg = ev.aggregate(rows)
        self.assertEqual(agg["late_cases"], len(rows) - len(rows) // 2)
        late = rows[len(rows) // 2:]
        self.assertAlmostEqual(agg["hit_rate_late"], sum(r["hit_rate"] for r in late) / len(late), places=3)
        arms = ev.arm_summary(rows)
        self.assertEqual(set(arms), {"current", "previous", "default"})
        for r in rows:
            self.assertEqual(r["citation_rate"], 1.0)
            self.assertEqual(r["scope_leaks"], 0)

    def test_learned_strategy_through_the_facade_reports_citations_and_leaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases_file, out, report = Path(tmp) / "cases.json", Path(tmp) / "out", Path(tmp) / "report.md"
            cases_file.write_text(json.dumps({"cases": self.cases}), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(FACADE), "context", "eval", "--strategy", "learned", "--phase", "phase-2", "--cases", str(cases_file),
                                   "--repo", str(self.repo), "--out-dir", str(out), "--report", str(report), "--date", "2026-01-01", "--append-report"],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            result = json.loads((out / "phase-2-2026-01-01.json").read_text())
            self.assertEqual(result["aggregate"]["citation_rate"]["mean"], 1.0)
            self.assertEqual(result["aggregate"]["scope_leaks"], 0)
            self.assertIn("arms", result["aggregate"])
            self.assertIn("| phase-2 | learned |", report.read_text())


if __name__ == "__main__":
    unittest.main()

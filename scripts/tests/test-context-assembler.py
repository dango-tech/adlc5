#!/usr/bin/env python3
"""Tests for the context assembler (scripts/context) and its eval metrics."""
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
from context import eval as ev  # noqa: E402
from context import profiles  # noqa: E402
from context.bm25 import BM25, tokenize  # noqa: E402
from lib import simple_yaml  # noqa: E402

FACADE = ROOT / "scripts" / "adlc5"
ASSEMBLE = ROOT / "scripts" / "context" / "assemble.py"


def write(base: Path, rel: str, text: str) -> None:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


class FixtureCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        w = lambda rel, text: write(self.ws, rel, text)  # noqa: E731
        w("AGENTS.md", "# Rules\n\nKeep modules small and tested.\n")
        w("docs/billing.md", "# Billing invoices\n\nInvoice totals are computed by the billing service. Taxes apply per invoice line.\n")
        w("docs/shipping.md", "# Shipping labels\n\nCarrier labels are printed by the warehouse team.\n")
        w("docs/adr/0001-money.md", "# Use integer cents\n\nMoney amounts in invoices use integer cents to avoid rounding.\n")
        w("src/billing_service.py", "from src.tax import compute_tax\n\n\ndef invoice_total(lines):\n    return sum(lines) + compute_tax(lines)\n")
        w("src/tax.py", "def compute_tax(lines):\n    return 0\n")
        w("src/shipping.py", "def print_label():\n    return 'label'\n")
        w("tests/test_billing_service.py", "from src.billing_service import invoice_total\n\n\ndef test_total():\n    assert invoice_total([1]) == 1\n")
        w(".qa/notes.md", "# QA notes\n\nInvoice totals billing secret qa findings.\n")
        w(".adlc5/feat/spec-handoff.md", "# Handoff\n\nInvoice totals must include tax per line.\n")
        w(".adlc5/feat/tasks/code-spec/US-1.md", "---\nstory_id: US-1\nfiles_to_modify: [src/billing_service.py]\n---\n# Spec\n\nChange invoice total.\n")
        w(".adlc5/feat/verify/verification-report.md", "# Report\n\nInvoice totals billing verification findings.\n")
        w(".adlc5/feat/design/plan.md", "# Plan\n\nInvoice totals billing design notes.\n")
        w(".adlc5/other/spec-handoff.md", "# Other\n\nInvoice totals billing for another feature.\n")
        w(".adlc5/feat/state.json", json.dumps({"schema_version": "3.0", "feature": "feat",
                                               "tasks": {"stories": [{"id": "US-1", "title": "Invoice total"}]}}))
        outside = Path(self.tmp.name) / "outside.md"
        outside.write_text("# Outside\n\nInvoice totals billing outside the workspace.\n", encoding="utf-8")
        try:
            os.symlink(outside, self.ws / "docs" / "linked.md")
        except OSError:
            pass
        git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")

    def run_assemble(self, task: str = "Fix invoice total billing tax", **kw):
        return asm.assemble(self.ws, kw.pop("stage", "implement"), task, **kw)


class RankingAndBudget(FixtureCase):
    def test_relevant_ranks_above_unrelated(self):
        paths = [i["path"] for i in self.run_assemble()["items"]]
        self.assertIn("docs/billing.md", paths)
        self.assertLess(paths.index("docs/billing.md"), paths.index("docs/shipping.md") if "docs/shipping.md" in paths else 99)
        self.assertIn("src/billing_service.py", paths)

    def test_graph_walk_adds_test_and_import(self):
        bundle = self.run_assemble(task="billing_service", paths=[])
        paths = {i["path"]: i for i in bundle["items"]}
        self.assertIn("tests/test_billing_service.py", paths)
        self.assertIn("src/tax.py", paths)
        self.assertIn("seed", paths["tests/test_billing_service.py"]["why"] + paths["src/tax.py"]["why"])

    def test_path_hint(self):
        bundle = self.run_assemble(task="unrelated words", paths=["src/shipping.py"])
        hit = next(i for i in bundle["items"] if i["path"] == "src/shipping.py")
        self.assertEqual(hit["why"], "path hint")

    def test_budget_limits_optional_and_lists_omitted(self):
        bundle = self.run_assemble(budget=40)
        self.assertLessEqual(bundle["budget"]["used"], 40)
        self.assertTrue(bundle["omitted"])
        for o in bundle["omitted"]:
            self.assertIn("path", o)

    def test_k_limits_items(self):
        registry = {"context_profiles": {"implement": {"k": 2}}}
        bundle = asm.assemble(self.ws, "implement", "invoice billing tax", registry=registry)
        self.assertLessEqual(len(bundle["items"]), 2)

    def test_required_items_never_trimmed(self):
        bundle = self.run_assemble(feature="feat", story_id="US-1", budget=5)
        required = [i for i in bundle["items"] if i.get("required")]
        self.assertEqual({i["path"] for i in required},
                         {".adlc5/feat/state.json", ".adlc5/feat/tasks/code-spec/US-1.md", ".adlc5/feat/spec-handoff.md"})
        self.assertTrue(bundle["budget"]["required_over_budget"])
        self.assertEqual([i for i in bundle["items"] if not i.get("required")], [])

    def test_missing_required_is_warned(self):
        bundle = self.run_assemble(feature="feat", story_id="US-9")
        self.assertTrue(any("story" in w for w in bundle["warnings"]))


class CitationsAndScope(FixtureCase):
    def test_every_item_is_cited(self):
        for kwargs in ({}, {"feature": "feat", "story_id": "US-1"}):
            bundle = self.run_assemble(**kwargs)
            self.assertTrue(bundle["items"])
            for item in bundle["items"]:
                target = self.ws / item["path"]
                self.assertTrue(target.is_file(), item["path"])
                self.assertTrue(item["why"] and item["id"].startswith("ci-"))
                self.assertLessEqual(len(item["card"]), 120)
                if "lines" in item:
                    count = len(target.read_text(encoding="utf-8").splitlines())
                    self.assertTrue(1 <= item["lines"][0] <= item["lines"][1] <= count or item.get("required"))
            self.assertEqual(ev.score_case(["x"], bundle["items"], self.ws, "coder", profiles.load_registry())["citation_rate"], 1.0)

    def test_scope_filter_drops_denied_and_foreign_paths(self):
        bundle = self.run_assemble(feature="feat", task="invoice totals billing secret qa findings verification design notes outside")
        seen = {i["path"] for i in bundle["items"]} | {o["path"] for o in bundle["omitted"]}
        for forbidden in (".qa/notes.md", ".adlc5/feat/verify/verification-report.md", ".adlc5/feat/design/plan.md",
                          ".adlc5/other/spec-handoff.md", "docs/linked.md"):
            self.assertNotIn(forbidden, seen)
        self.assertTrue(bundle["dropped_by_scope"])
        leaks = ev.score_case(["x"], bundle["items"], self.ws, "coder", profiles.load_registry())["scope_leaks"]
        self.assertEqual(leaks, 0)

    def test_tester_may_read_verification_report(self):
        bundle = self.run_assemble(stage="verify", feature="feat", task="verification findings billing")
        self.assertIn(".adlc5/feat/verify/verification-report.md", {i["path"] for i in bundle["items"]})

    def test_hint_outside_workspace_is_dropped(self):
        bundle = self.run_assemble(task="x", paths=["../outside.md", "/etc/passwd", ".qa/notes.md"])
        self.assertFalse({"../outside.md", "/etc/passwd", ".qa/notes.md"} & {i["path"] for i in bundle["items"]})

    def test_leak_detector_flags_denied_path(self):
        bad = [{"path": ".qa/notes.md", "tokens": 1}]
        self.assertEqual(ev.score_case(["a"], bad, self.ws, "coder", profiles.load_registry())["scope_leaks"], 1)


class Determinism(FixtureCase):
    def test_same_input_same_output(self):
        a = json.dumps(self.run_assemble(feature="feat", story_id="US-1"), sort_keys=True)
        b = json.dumps(self.run_assemble(feature="feat", story_id="US-1"), sort_keys=True)
        self.assertEqual(a, b)

    def test_cli_and_facade_match(self):
        args = ["--stage", "implement", "--task", "Fix invoice total billing tax", "--workspace", str(self.ws)]
        direct = subprocess.run([sys.executable, str(ASSEMBLE), *args], capture_output=True, text=True)
        facade = subprocess.run([sys.executable, str(FACADE), "context", "assemble", *args], capture_output=True, text=True)
        self.assertEqual(direct.returncode, 0, direct.stdout + direct.stderr)
        self.assertEqual(direct.stdout, facade.stdout)
        md = subprocess.run([sys.executable, str(ASSEMBLE), *args, "--format", "markdown"], capture_output=True, text=True)
        self.assertIn("# Context bundle", md.stdout)

    def test_usage_errors(self):
        proc = subprocess.run([sys.executable, str(ASSEMBLE), "--stage", "implement", "--workspace", str(self.ws)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_mcp_tool_registered(self):
        spec = __import__("importlib.util").util.spec_from_file_location("mcp", ROOT / "scripts" / "adlc5-mcp.py")
        mod = __import__("importlib.util").util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tool = mod.TOOL_SPECS["adlc5_context_assemble"]
        argv = tool["build"]({"stage": "implement", "task": "-x", "paths": ["a.py"], "workspace": "w"})
        self.assertEqual(argv[:4], ["context", "assemble", "--stage", "implement"])
        self.assertIn("--task=-x", argv)
        self.assertTrue(tool["annotations"]["readOnlyHint"])


class RelativeImports(unittest.TestCase):
    def test_parent_relative_python_imports(self) -> None:
        known = {"pkg/__init__.py", "pkg/mod.py", "pkg/sub/__init__.py", "pkg/sub/mod.py", "pkg/sub/x.py"}
        resolve = asm._resolver(known)
        self.assertEqual(resolve("pkg/sub/x.py", ".mod"), "pkg/sub/mod.py")
        self.assertEqual(resolve("pkg/sub/x.py", "..mod"), "pkg/mod.py")


class ScoreRange(unittest.TestCase):
    def test_item_score_capped_to_schema_range(self) -> None:
        from context.items import make_item
        item = make_item(source="docs", path="a.md", title="a", detail="a", score=1.7, scope="workspace", why="w")
        self.assertEqual(item["score"], 1.0)


class MarkdownRunId(unittest.TestCase):
    def test_recorded_run_id_is_printed(self) -> None:
        from context.assemble import render_markdown
        bundle = {"stage": "pr-review", "persona": "p", "budget": {"used": 0, "limit": 1}, "warnings": [], "items": [],
                  "omitted": [], "learning": {"run_id": "rn-abc"}}
        self.assertIn("Run id: `rn-abc`", render_markdown(bundle))


class Profiles(unittest.TestCase):
    def test_personas_yaml_profiles_parse_with_both_loaders(self):
        text = (ROOT / "core" / "personas.yaml").read_text(encoding="utf-8")
        parsed = simple_yaml.parse(text)["context_profiles"]
        self.assertEqual({k: v["budget_tokens"] for k, v in parsed.items()},
                         {"specify": 4000, "plan": 6000, "tasks": 3000, "implement": 8000, "verify": 4000, "pr-review": 4000})
        self.assertEqual(profiles.resolve_profile("implement")["budget_tokens"], 8000)
        self.assertEqual(profiles.resolve_profile("implement", registry={})["budget_tokens"], 8000)

    def test_plan_uses_memory_sources_in_yaml_and_defaults(self):
        for reg in (None, {}):
            prof = profiles.resolve_profile("plan", registry=reg)
            self.assertTrue(set(profiles.MEMORY) <= set(prof["sources"]), reg)
            self.assertEqual(prof["k"], 14)
        for stage in ("specify", "tasks"):
            self.assertFalse(set(profiles.MEMORY) & set(profiles.resolve_profile(stage)["sources"]), stage)

    def test_step_override_and_unknown_stage(self):
        reg = {"context_profiles": {"implement-1-build": {"k": 3}}}
        self.assertEqual(profiles.resolve_profile("implement", "implement-1-build", reg)["k"], 3)
        with self.assertRaises(ValueError):
            profiles.resolve_profile("nope")

    def test_bm25_prefers_matching_doc(self):
        docs = [tokenize("invoice billing tax"), tokenize("shipping label carrier"), tokenize("billing")]
        scores = BM25(docs).scores(tokenize("invoice billing"))
        self.assertEqual(max(scores, key=scores.get), 0)


class SnapshotLinks(unittest.TestCase):
    def test_absolute_symlink_is_skipped_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, dest = Path(tmp) / "repo", Path(tmp) / "out"
            repo.mkdir()
            git(repo, "init", "-q")
            write(repo, "a.md", "# A\n")
            (repo / "link").symlink_to("/etc/hostname")
            git(repo, "add", "-A")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
            dest.mkdir()
            ev.extract_snapshot(repo, "HEAD", dest)
            self.assertTrue((dest / "a.md").is_file())
            self.assertFalse((dest / "link").exists())


class EvalMetrics(unittest.TestCase):
    def test_score_case_math(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp)
            for name in ("a.md", "x.md"):
                (snap / name).write_text("l1\nl2\n", encoding="utf-8")
            items = [{"id": "ci-1", "path": "a.md", "tokens": 100, "why": "w"},
                     {"id": "ci-2", "path": "x.md", "tokens": 300, "why": "w", "lines": [1, 99]}]
            row = ev.score_case(["a.md", "b.md", "c.md"], items, snap, "coder", {})
        self.assertAlmostEqual(row["hit_rate"], 1 / 3, places=3)
        self.assertEqual(row["precision"], 0.5)
        self.assertEqual(row["waste_rate"], 0.75)
        self.assertEqual(row["tokens"], 400)
        self.assertEqual(row["citation_rate"], 0.5)  # second item's line range is invalid
        self.assertIsNone(row["lesson_recall"])

    def test_aggregate_mean_median(self):
        rows = [dict(hit_rate=h, precision=0.5, waste_rate=0.5, tokens=t, citation_rate=1.0, wall_ms=1.0, scope_leaks=0)
                for h, t in ((0.0, 100), (1.0, 300), (0.5, 200))]
        agg = ev.aggregate(rows)
        self.assertEqual(agg["n"], 3)
        self.assertEqual(agg["hit_rate"], {"mean": 0.5, "median": 0.5})
        self.assertEqual(agg["tokens"]["mean"], 200.0)
        self.assertIsNone(agg["lesson_recall"])

    def test_build_cases_and_end_to_end_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            write(repo, "AGENTS.md", "# Agents\n")
            write(repo, "src/pay.py", "def pay():\n    return 1\n")
            write(repo, "package-lock.json", "{}\n")
            git(repo, "add", "-A"); git(repo, "commit", "-qm", "init")
            write(repo, "src/pay.py", "def pay():\n    return 2\n")
            write(repo, "src/new.py", "x = 1\n")
            write(repo, "package-lock.json", "{\"a\":1}\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "Fix pay return value (#1)\n\nMake pay return two.\n\nCo-Authored-By: Someone <s@x>")
            cases = ev.build_cases(repo, 30)
            self.assertEqual(len(cases), 1)
            case = cases[0]
            self.assertEqual(case["truth"], ["src/pay.py"])
            self.assertEqual(case["added"], ["src/new.py"])
            self.assertIn("Make pay return two.", case["task"])
            self.assertNotIn("Co-Authored-By", case["task"])
            cases_file, out, report = Path(tmp) / "cases.json", Path(tmp) / "out", Path(tmp) / "report.md"
            cases_file.write_text(json.dumps({"cases": cases}), encoding="utf-8")
            base = ["--cases", str(cases_file), "--repo", str(repo), "--out-dir", str(out), "--report", str(report),
                    "--date", "2026-01-01", "--append-report"]
            for strategy, phase in (("baseline", "baseline"), ("assembler", "phase-0")):
                proc = subprocess.run([sys.executable, str(FACADE), "context", "eval", "--strategy", strategy, "--phase", phase, *base],
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((out / "baseline-2026-01-01.json").is_file())
            result = json.loads((out / "phase-0-2026-01-01.json").read_text(encoding="utf-8"))
            self.assertEqual(result["aggregate"]["n"], 1)
            self.assertEqual(result["aggregate"]["scope_leaks"], 0)
            self.assertEqual(result["aggregate"]["hit_rate"]["mean"], 1.0)  # "pay" names src/pay.py
            rows = [ln for ln in report.read_text(encoding="utf-8").splitlines() if ln.startswith("| phase-0") or ln.startswith("| baseline")]
            self.assertEqual(len(rows), 2)
            self.assertIn("vs baseline", report.read_text(encoding="utf-8"))
            self.assertIn("hit +", rows[1])
            proc = subprocess.run([sys.executable, str(FACADE), "context", "eval", "--strategy", "assembler", "--phase", "stages",
                                   "--stages", "specify,implement", *base], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            staged = json.loads((out / "stages-stages-2026-01-01.json").read_text(encoding="utf-8"))["stages"]
            self.assertEqual([s["stage"] for s in staged], ["specify", "implement"])
            self.assertIsNone(staged[0]["aggregate"]["hit_rate_reachable"])  # only truth is src/pay.py; specify reads no code
            self.assertEqual(staged[1]["aggregate"]["hit_rate_reachable"], 1.0)
            text = report.read_text(encoding="utf-8")
            self.assertEqual(text.count(ev.STAGE_START), 1)
            self.assertIn("| specify |", text)
            bad = subprocess.run([sys.executable, str(FACADE), "context", "eval", "--stages", "nope", *base], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)

    def test_reachable_truth_by_profile(self):
        registry = profiles.load_registry()
        truth = ["src/a.py", "docs/b.md", "core/c.yaml"]
        self.assertEqual(ev.reachable_truth(truth, "specify", registry), {"docs/b.md", "core/c.yaml"})
        self.assertEqual(ev.reachable_truth(truth, "implement", registry), set(truth))

    def test_score_case_reachable_hit_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp)
            (snap / "a.md").write_text("l1\n", encoding="utf-8")
            items = [{"id": "ci-1", "path": "a.md", "tokens": 10, "why": "w"}]
            row = ev.score_case(["a.md", "b.py"], items, snap, "coder", {}, reachable={"a.md"})
            none = ev.score_case(["b.py"], items, snap, "coder", {}, reachable=set())
        self.assertEqual(row["hit_rate"], 0.5)
        self.assertEqual(row["hit_rate_reachable"], 1.0)
        self.assertIsNone(none["hit_rate_reachable"])

    def test_write_stage_section_replaces_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "r.md"
            report.write_text("# R\n\nkeep\n", encoding="utf-8")
            ev.write_stage_section(report, f"{ev.STAGE_START}\nold\n{ev.STAGE_END}")
            ev.write_stage_section(report, f"{ev.STAGE_START}\nnew\n{ev.STAGE_END}")
            text = report.read_text(encoding="utf-8")
        self.assertIn("keep", text)
        self.assertIn("new", text)
        self.assertNotIn("old", text)
        self.assertEqual(text.count(ev.STAGE_START), 1)


if __name__ == "__main__":
    unittest.main()

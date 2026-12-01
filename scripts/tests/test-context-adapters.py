#!/usr/bin/env python3
"""Tests for external context adapters (scripts/context/external.py) and the Linear adapter."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import assemble as asm  # noqa: E402
from context import eval as ev  # noqa: E402
from context import profiles  # noqa: E402
from lib.state_v2 import validate_against_schema  # noqa: E402

FACADE = ROOT / "scripts" / "adlc5"
ECHO = ROOT / "templates" / "context-adapters" / "echo_adapter.py"
SCHEMA = json.loads((ROOT / "core" / "context-item.schema.json").read_text(encoding="utf-8"))


def write(base: Path, rel: str, text: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def record(citation: str, title: str, card: str, *, scope: str = "notes", text: str | None = None,
           key: str = "url") -> dict:
    """A valid ContextItem for an external source, with the id and token estimate the contract asks for."""
    rec = {"id": "ci-" + hashlib.sha1(f"{citation}:-".encode("utf-8")).hexdigest()[:10], "source": "adapter",
           "title": title, "card": card, "score": 0.5, "scope": scope, "why": "external item", key: citation}
    if text:
        rec["text"] = text
    rec["tokens"] = max(1, len((card + (text or "")).encode("utf-8")) // 4)
    return rec


class ExternalFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.ws = self.base / "ws"
        self.ws.mkdir()
        write(self.ws, "AGENTS.md", "# Rules\n\nKeep modules small.\n")
        write(self.ws, "docs/billing.md", "# Billing\n\nInvoice totals are computed by the billing service.\n")
        self.registry = {"context_profiles": {"specify": {"sources": ["constitution", "docs", "doc", "notes"], "k": 8,
                                                          "budget_tokens": 4000}},
                         "personas": {"analyst": {"memory_deny": [".qa/"]}}}

    def config(self, adapters: list[dict]) -> None:
        write(self.ws, ".adlc5/context/adapters.json", json.dumps(adapters))

    def jsonl(self, name: str, records: list[dict | str]) -> str:
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        write(self.ws, f".adlc5/context/{name}", "\n".join(lines) + "\n")
        return f".adlc5/context/{name}"

    def assemble(self, task: str = "Fix invoice rounding", stage: str = "specify", **kw):
        kw.setdefault("registry", self.registry)
        return asm.assemble(self.ws, stage, task, **kw)

    def adapter_items(self, bundle: dict) -> list[dict]:
        return [i for i in bundle["items"] if i["source"] == "adapter"]

    def report(self, bundle: dict, name: str) -> dict:
        return next(r for r in bundle["external"]["adapters"] if r["name"] == name)


class JsonlAdapter(ExternalFixture):
    def test_items_are_ranked_and_cited(self):
        rel = self.jsonl("notes.jsonl", [
            record("https://notes.example.invalid/shipping", "Shipping carriers", "Carrier labels and pickup times."),
            record("https://notes.example.invalid/invoice", "Invoice rounding", "Round invoice totals to whole cents.",
                   text="Invoice rounding uses banker rounding on each invoice line."),
            record("docs/billing.md", "Billing note", "Invoice totals live in the billing service.", key="path"),
        ])
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "weight": 1.0, "enabled": True}])
        bundle = self.assemble()
        ext = self.adapter_items(bundle)
        self.assertTrue(ext)
        for item in ext:
            self.assertTrue(item.get("url") or item.get("path"))
            self.assertEqual(item["adapter"], "notes")
            self.assertEqual(item["scope"], "notes")
        ranked = [i.get("url") or i.get("path") for i in ext]
        self.assertEqual(ranked[0], "https://notes.example.invalid/invoice")
        self.assertEqual(self.report(bundle, "notes")["read"], 3)
        self.assertEqual(ev.score_case([], bundle["items"], self.ws, "analyst", self.registry)["citation_rate"], 1.0)

    def test_invalid_items_are_dropped_and_counted(self):
        good = record("https://notes.example.invalid/invoice", "Invoice rounding", "Invoice rounding rules.")
        bad = dict(good, id="not-an-id")
        missing_tokens = {k: v for k, v in good.items() if k != "tokens"}
        rel = self.jsonl("notes.jsonl", [json.dumps(bad), json.dumps(missing_tokens), "{not json", good])
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "enabled": True}])
        bundle = self.assemble()
        report = self.report(bundle, "notes")
        self.assertEqual(report["dropped"], {"invalid-item": 2, "invalid-json": 1})
        self.assertEqual(report["used"], 1)
        self.assertEqual([i["url"] for i in self.adapter_items(bundle)], [good["url"]])

    def test_item_without_citation_is_dropped(self):
        rec = record("https://notes.example.invalid/x", "Invoice rounding", "Invoice rounding.")
        rec.pop("url")
        rel = self.jsonl("notes.jsonl", [rec])
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "enabled": True}])
        bundle = self.assemble()
        self.assertEqual(self.report(bundle, "notes")["dropped"], {"no-citation": 1})
        self.assertEqual(self.adapter_items(bundle), [])

    def test_out_of_scope_items_do_not_leak(self):
        leaks = [
            record("https://notes.example.invalid/a", "Invoice secret", "Invoice rounding.", scope="feature"),
            record(".adlc5/other/spec-handoff.md", "Invoice other feature", "Invoice rounding.", key="path"),
            record(".env", "Invoice env", "Invoice rounding.", key="path"),
            record("../outside.md", "Invoice outside", "Invoice rounding.", key="path"),
            record(".qa/notes.md", "Invoice QA", "Invoice rounding.", key="path"),
        ]
        rel = self.jsonl("notes.jsonl", leaks)
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "enabled": True}])
        bundle = self.assemble(task="invoice rounding secret other env outside QA")
        self.assertEqual(self.adapter_items(bundle), [])
        self.assertEqual(self.report(bundle, "notes")["dropped"],
                         {"out-of-scope": 1, "other-feature": 1, "secret": 1, "outside-workspace": 1, "persona-denied": 1})
        self.assertEqual(ev.score_case([], bundle["items"], self.ws, "analyst", self.registry)["scope_leaks"], 0)

    def test_disabled_adapter_adds_nothing(self):
        rel = self.jsonl("notes.jsonl", [record("https://notes.example.invalid/invoice", "Invoice rounding", "Invoice rounding.")])
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "enabled": False}])
        with_config = self.assemble()
        self.config([])
        without = self.assemble()
        self.assertEqual([i["id"] for i in with_config["items"]], [i["id"] for i in without["items"]])
        self.assertNotIn("external", with_config)

    def test_budget_is_still_respected(self):
        long_text = "Invoice rounding detail. " * 60
        rel = self.jsonl("notes.jsonl", [record(f"https://notes.example.invalid/{n}", f"Invoice note {n}", "Invoice rounding.",
                                                text=long_text) for n in range(8)])
        self.config([{"name": "notes", "kind": "jsonl", "path": rel, "scope": "notes", "enabled": True}])
        bundle = self.assemble(budget=300)
        self.assertLessEqual(bundle["budget"]["used"], 300)
        self.assertLess(len(self.adapter_items(bundle)), 8)

    def test_adapter_items_pass_the_schema(self):
        rec = record("https://notes.example.invalid/a", "Invoice rounding", "Invoice rounding.")
        self.assertEqual(validate_against_schema(rec, SCHEMA), [])
        self.assertTrue(validate_against_schema(dict(rec, scope="Bad Scope"), SCHEMA))


class CommandAdapter(ExternalFixture):
    def test_command_adapter_reads_items_from_stdout(self):
        items = self.base / "items.json"
        items.write_text(json.dumps([record("https://notes.example.invalid/invoice", "Invoice rounding", "Invoice rounding."),
                                     record("https://notes.example.invalid/other", "Other", "Other.", scope="feature")]),
                         encoding="utf-8")
        self.config([{"name": "echo", "kind": "command", "argv": [sys.executable, str(ECHO), str(items)],
                      "scope": "notes", "enabled": True}])
        bundle = self.assemble()
        self.assertEqual([i["url"] for i in self.adapter_items(bundle)], ["https://notes.example.invalid/invoice"])
        self.assertEqual(self.report(bundle, "echo")["dropped"], {})  # the echo adapter itself filters by scope
        self.assertEqual(self.report(bundle, "echo")["read"], 1)

    def test_command_adapter_times_out_cleanly(self):
        self.config([{"name": "slow", "kind": "command", "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                      "scope": "notes", "enabled": True, "timeout": 0.5}])
        started = time.monotonic()
        bundle = self.assemble()
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(self.report(bundle, "slow")["error"], "timeout")
        self.assertEqual(self.adapter_items(bundle), [])
        self.assertTrue(bundle["items"])  # the rest of the bundle is unaffected

    def test_bad_config_entries_are_skipped_with_a_warning(self):
        self.config([{"name": "Bad Name", "kind": "jsonl", "path": "x", "scope": "notes", "enabled": True},
                     {"name": "shell", "kind": "command", "argv": "echo hi", "scope": "notes", "enabled": True}])
        bundle = self.assemble()
        self.assertEqual(len(bundle["warnings"]), 2)
        self.assertNotIn("external", bundle)


class LinearAdapter(ExternalFixture):
    def export(self) -> Path:
        issues = [
            {"identifier": "ENG-12", "title": "Round invoice totals to cents", "url": "https://linear.example.invalid/ENG-12",
             "state": {"name": "In Progress"}, "description": "Invoice rounding drifts on multi-line invoices.",
             "updatedAt": "2026-11-20T10:00:00Z"},
            {"identifier": "OPS-3", "title": "Rotate printer labels", "url": "https://linear.example.invalid/OPS-3",
             "state": "Backlog", "description": "Carrier label printers.", "updatedAt": "2026-11-01T10:00:00Z"},
            {"identifier": "ENG-40", "title": "No link on this one", "state": "Todo", "updatedAt": "2026-11-30T10:00:00Z"},
        ]
        path = self.base / "linear-export.json"
        path.write_text(json.dumps({"data": {"issues": {"nodes": issues}}}), encoding="utf-8")
        return path

    def test_export_maps_to_url_cited_items(self):
        bundle = self.assemble(task="invoice rounding totals", linear_export=str(self.export()), registry=None)
        ext = self.adapter_items(bundle)
        self.assertTrue(ext)
        for item in ext:
            self.assertEqual(item["scope"], "linear")
            self.assertNotIn("path", item)
            self.assertTrue(item["url"].startswith("https://linear.example.invalid/"))
            self.assertLessEqual(len(item["card"]), 120)
        self.assertEqual(ext[0]["url"], "https://linear.example.invalid/ENG-12")
        self.assertIn("In Progress", ext[0]["card"])
        self.assertIn("ENG-12", ext[0]["title"])
        self.assertEqual(self.report(bundle, "linear")["read"], 2)  # the issue without a link is not mapped
        self.assertEqual(ev.score_case([], bundle["items"], self.ws, "analyst", self.registry)["citation_rate"], 1.0)

    def test_oversized_export_is_rejected_before_parsing(self):
        from context.adapters import linear
        path = self.base / "huge.json"
        path.write_text("[" + " " * (linear.MAX_EXPORT_BYTES + 1) + "]")
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/context/adapters/linear.py"), "--export", str(path)],
                              input="", capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("over", proc.stderr)

    def test_recorded_candidates_exclude_adapter_citations(self):
        bundle = self.assemble(task="invoice rounding totals", linear_export=str(self.export()), registry=None, record=True)
        self.assertTrue(self.adapter_items(bundle))
        paths = [c["path"] for c in bundle["learning"]["candidates"]]
        self.assertFalse([p for p in paths if "://" in p or p.startswith("linear")], paths)

    def test_linear_is_only_used_in_specify_and_plan(self):
        bundle = self.assemble(task="invoice rounding totals", stage="implement", linear_export=str(self.export()), registry=None)
        self.assertEqual(self.adapter_items(bundle), [])
        self.assertNotIn("external", bundle)

    def test_linear_is_off_without_config_or_flag(self):
        bundle = self.assemble(task="invoice rounding totals", registry=None)
        self.assertEqual(self.adapter_items(bundle), [])

    def test_cli_flag_matches_the_contract(self):
        proc = subprocess.run([sys.executable, str(FACADE), "context", "assemble", "--stage", "plan", "--task", "invoice rounding totals",
                               "--workspace", str(self.ws), "--linear-export", str(self.export())],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        bundle = json.loads(proc.stdout)
        self.assertTrue(any(i.get("url", "").startswith("https://linear.example.invalid/") for i in bundle["items"]))


class ProfileWiring(unittest.TestCase):
    def test_linear_is_listed_for_specify_and_plan_only(self):
        for stage in profiles.STAGES:
            sources = profiles.resolve_profile(stage)["sources"]
            self.assertEqual("linear" in sources, stage in ("specify", "plan"), stage)


if __name__ == "__main__":
    unittest.main()

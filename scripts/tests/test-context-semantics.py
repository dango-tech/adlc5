#!/usr/bin/env python3
"""Semantic layer: docstrings become search text, descriptions go stale with the file, assemble finds code by meaning."""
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
from context import semantics  # noqa: E402

TOOL = ROOT / "scripts" / "context" / "semantics.py"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SemanticsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws = Path(self.temp.name)
        write(self.ws / "src" / "ledger.py",
              '"""Reconcile customer refunds against the payment ledger."""\n\n'
              "def settle(x):\n    '''Match each refund to the original charge.'''\n    return x\n\n"
              "def _private():\n    '''hidden'''\n\n"
              "def plain(x):\n    return x\n")
        write(self.ws / "src" / "other.py", "def run(x):\n    return x\n")
        write(self.ws / "web" / "cart.ts",
              "/** Shopping cart totals shown at checkout. */\n\n"
              "/** Add up the line items. */\nexport function total(items) { return items.length; }\n")
        subprocess.run(["git", "-C", str(self.ws), "init", "-q"], check=True)

    def test_python_docstrings_become_summary_and_symbol_docs(self) -> None:
        rec = semantics.describe_text("src/ledger.py", (self.ws / "src" / "ledger.py").read_text())
        self.assertEqual(rec["summary"], "Reconcile customer refunds against the payment ledger.")
        self.assertEqual(rec["symbols"], {"settle": "Match each refund to the original charge."})  # private and bare ones are skipped

    def test_jsdoc_becomes_summary_and_symbol_docs(self) -> None:
        rec = semantics.describe_text("web/cart.ts", (self.ws / "web" / "cart.ts").read_text())
        self.assertEqual(rec["summary"], "Shopping cart totals shown at checkout.")
        self.assertEqual(rec["symbols"], {"total": "Add up the line items."})

    def test_comments_stand_in_where_there_is_no_docstring(self) -> None:
        py = ("#!/usr/bin/env python3\n# noqa: E501\n# Keeps the retry policy in one place:\n# callers must not sleep on their own.\n"
              "import time\n\n# Backoff doubles so a flapping host is not hammered.\n@staticmethod\ndef backoff(n):\n    return 2 ** n\n\n"
              "def bare(n):\n    return n\n")
        rec = semantics.describe_text("retry.py", py)
        self.assertEqual(rec["summary"], "Keeps the retry policy in one place: callers must not sleep on their own.")  # pragmas are dropped
        self.assertEqual(rec["symbols"], {"backoff": "Backoff doubles so a flapping host is not hammered."})
        both = semantics.describe_text("retry.py", '# Why: one policy for every caller.\n"""Retry policy."""\n\ndef f():\n    pass\n')
        self.assertEqual((both["summary"], both["notes"]), ("Retry policy.", "Why: one policy for every caller."))
        self.assertIn("one policy for every caller", semantics.search_text(both))
        below = "# SPDX-License-Identifier: MIT\n# Copyright 2026 Acme\n\n# Owns the retry policy for every caller.\nimport time\n"
        self.assertEqual(semantics.describe_text("p.py", below)["summary"], "Owns the retry policy for every caller.")  # licence block passed over
        js = "// Debounces saves so the editor does not flood the API.\n\n// Wait 300ms: slower than typing, faster than a pause.\nexport function save(x) { return x; }\n"
        rec = semantics.describe_text("save.ts", js)
        self.assertEqual(rec["summary"], "Debounces saves so the editor does not flood the API.")
        self.assertEqual(rec["symbols"], {"save": "Wait 300ms: slower than typing, faster than a pause."})

    def test_changed_reports_only_comment_edits(self) -> None:
        semantics._write(self.ws / semantics.CACHE_REL, semantics.build(self.ws))
        ledger = self.ws / "src" / "ledger.py"
        ledger.write_text(ledger.read_text().replace("return x\n\ndef _private", "return x + 0\n\ndef _private"))  # code only
        self.assertEqual(semantics.changed(self.ws), {"edited": [], "added": [], "removed": []})
        ledger.write_text(ledger.read_text().replace("original charge.", "original charge (updated 2026-12-06: partial refunds)."))
        write(self.ws / "src" / "new.py", "# Header: what this is for.\ndef f():\n    pass\n")
        self.assertEqual(semantics.changed(self.ws), {"edited": ["src/ledger.py"], "added": ["src/new.py"], "removed": []})

    def test_changed_ignores_files_that_only_have_a_stored_description(self) -> None:
        semantics.set_description(self.ws, "src/other.py", "Runs the thing.")  # no comments in this file, only tier 1 text
        self.assertEqual(semantics.changed(self.ws)["removed"], [])

    def test_files_with_nothing_to_say_are_left_out(self) -> None:
        data = semantics.build(self.ws)
        self.assertIn("src/ledger.py", data["files"])
        self.assertNotIn("src/other.py", data["files"])
        self.assertIsNone(semantics.describe_text("README.md", "# hi"))

    def test_description_goes_stale_when_the_file_changes(self) -> None:
        semantics.set_description(self.ws, "src/ledger.py", "Handles refunds.")
        self.assertEqual(semantics.stale(self.ws), [])
        self.assertIn("Handles refunds.", semantics.search_text(semantics.load(self.ws)["files"]["src/ledger.py"]))
        write(self.ws / "src" / "ledger.py", (self.ws / "src" / "ledger.py").read_text() + "\n# edited\n")
        self.assertEqual(semantics.stale(self.ws), ["src/ledger.py"])
        rec = semantics.build(self.ws, previous=json.loads((self.ws / semantics.CACHE_REL).read_text()))["files"]["src/ledger.py"]
        self.assertNotIn("Handles refunds.", semantics.search_text(rec))  # a stale description is not searched

    def test_build_keeps_descriptions_and_is_deterministic(self) -> None:
        semantics.set_description(self.ws, "src/ledger.py", "Handles refunds.")
        first = semantics.build(self.ws, previous=json.loads((self.ws / semantics.CACHE_REL).read_text()))
        second = semantics.build(self.ws, previous=first)
        self.assertEqual(first, second)
        self.assertEqual(first["files"]["src/ledger.py"]["description"]["text"], "Handles refunds.")

    def test_assemble_finds_code_by_meaning_not_name(self) -> None:
        def paths(flag: str) -> list[str]:
            os.environ["ADLC5_SEMANTICS"] = flag
            try:
                bundle = asm.assemble(self.ws, "implement", "customer refunds payment ledger")
            finally:
                os.environ.pop("ADLC5_SEMANTICS", None)
            return [i["path"] for i in bundle["items"]]

        self.assertEqual(paths("1")[0], "src/ledger.py")
        semantics._write(self.ws / semantics.CACHE_REL, semantics.build(self.ws))  # assemble reads the cache, it does not parse
        write(self.ws / "src" / "zz.py", '"""Reconcile customer refunds against the payment ledger."""\n\ndef z():\n    return 1\n')
        semantics._write(self.ws / semantics.CACHE_REL, semantics.build(self.ws))
        self.assertIn("src/zz.py", paths("1"))
        self.assertNotIn("src/zz.py", paths("0"))  # off by default: nothing in its path or symbol names matches the task

    def test_cache_miss_is_empty_and_edits_hide_old_descriptions(self) -> None:
        self.assertEqual(semantics.load(self.ws)["files"], {})  # no cache: assemble does no parsing
        self.assertIn("src/ledger.py", semantics.load(self.ws, fallback=True)["files"])
        semantics.set_description(self.ws, "src/ledger.py", "Handles refunds.")
        rec = semantics.load(self.ws)["files"]["src/ledger.py"]
        self.assertIn("Handles refunds.", semantics.live_search_text(self.ws, "src/ledger.py", rec))
        write(self.ws / "src" / "ledger.py", (self.ws / "src" / "ledger.py").read_text() + "\n# edited\n")
        self.assertNotIn("Handles refunds.", semantics.live_search_text(self.ws, "src/ledger.py", rec))  # no rebuild needed

    def test_cli_build_show_stale_set(self) -> None:
        run = lambda *a: subprocess.run([sys.executable, str(TOOL), *a, "--workspace", str(self.ws)], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run("build").returncode, 0)
        shown = json.loads(run("show").stdout)
        self.assertIn("web/cart.ts", shown["files"])
        done = run("set", "--path", "web/cart.ts", "--text", "Cart totals.")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(run("stale").stdout), {"stale": []})
        self.assertEqual(run("set", "--path", "missing.py", "--text", "x").returncode, 1)


class CallOrderTest(unittest.TestCase):
    def test_called_files_win_the_neighbour_slots(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        ws = Path(temp.name)
        names = [f"a{n}" for n in range(8)]  # eight imports that sort before the one that is called
        write(ws / "src" / "checkout.py",
              "".join(f"import src.{n}\n" for n in names) + "from src.zeta import charge\n\n\ndef run(x):\n    return charge(x)\n")
        for n in names + ["zeta"]:
            write(ws / "src" / f"{n}.py", f"def {'charge' if n == 'zeta' else 'noop_' + n}(x):\n    return x\n")
        subprocess.run(["git", "-C", str(ws), "init", "-q"], check=True)
        bundle = asm.assemble(ws, "implement", "checkout run", budget=20000)
        why = {i["path"]: i.get("why", "") for i in bundle["items"] if "path" in i}
        self.assertIn("src/zeta.py", why)  # the file the seed really calls is kept among the six neighbours
        self.assertIn("imported by seed", why["src/zeta.py"])


if __name__ == "__main__":
    unittest.main()

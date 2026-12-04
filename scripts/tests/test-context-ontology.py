#!/usr/bin/env python3
"""Ontology: default works with no setup, overlay merges, aliases fold, rules flag violations, strict gates."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import ontology  # noqa: E402

TOOL = ROOT / "scripts" / "context" / "ontology.py"
REPO_TOOL = ROOT / "scripts" / "repository-context.py"

ARCH = """schema_version: "1.0"
status: approved
system:
  name: shop
components:
  - id: ui
    paths:
      - src/ui/**
  - id: db
    paths:
      - src/db/**
"""
BOUNDARIES = """schema_version: "1.0"
status: approved
dependency_rules:
  - id: ui-no-db
    from: component:ui
    to: component:db
    relation: imports
    reason: UI must go through the service layer
trust_boundaries: []
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class OntologyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp.name)
        write(self.ws / "src" / "db" / "orders.py", "class Orders:\n    pass\n")
        write(self.ws / "src" / "ui" / "cart.py", "from src.db.orders import Orders\n\ndef show():\n    return Orders()\n")
        write(self.ws / "src" / "ui" / "page.py", "from src.ui.cart import show\n")
        write(self.ws / "tests" / "test_cart.py", "from src.ui.cart import show\n")
        subprocess.run(["git", "-C", str(self.ws), "init", "-q"], check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_cli(self, action: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(TOOL), action, "--workspace", str(self.ws), *extra],
                              capture_output=True, text=True)

    def test_default_ontology_is_valid_and_needs_no_setup(self) -> None:
        onto, used = ontology.load(self.ws)
        self.assertEqual(used, ["core/ontology.default.yaml"])
        self.assertEqual(ontology.validate(onto), [])
        for name in ("File", "Test", "Symbol", "Module", "Component", "Story"):
            self.assertIn(name, onto["entities"])
        for name in ("imports", "defines", "tests", "part_of", "calls", "implements"):
            self.assertIn(name, onto["relations"])
        report = ontology.check(self.ws)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["authority"], "align")
        self.assertEqual(report["violation_count"], 0)
        self.assertGreater(report["facts"]["imports"], 0)
        self.assertGreater(report["facts"]["defines"], 0)

    def test_align_folds_index_relation_names(self) -> None:
        report = ontology.check(self.ws)
        self.assertIn("import -> imports", report["renamed"])
        self.assertEqual(report["unknown_relations"], {})
        off = ontology.merge(ontology.load_yaml(ontology.DEFAULT_PATH), {"authority": "off"}, "t")
        self.assertEqual(off["authority"], "off")

    def test_rule_violation_is_reported_and_strict_fails(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml", ARCH)
        write(self.ws / ".agents" / "boundaries.yaml", BOUNDARIES)
        report = ontology.check(self.ws)
        self.assertEqual(report["status"], "warn")
        self.assertEqual(report["violation_count"], 1)
        hit = report["violations"][0]
        self.assertEqual((hit["rule"], hit["subject"], hit["object"]), ("ui-no-db", "src/ui/cart.py", "src/db/orders.py"))
        self.assertEqual(report["facts"]["part_of"], 3)
        done = self.run_cli("check")
        self.assertEqual(done.returncode, 0, done.stderr)
        strict = self.run_cli("check", "--strict")
        self.assertEqual(strict.returncode, 2)
        body = json.loads(strict.stdout)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["facts"].get("imports"), 2)  # cart -> orders dropped; page -> cart and test -> cart stay
        self.assertEqual(body["dropped"], 1)

    def test_clean_repo_passes_strict(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml", ARCH)
        write(self.ws / ".agents" / "boundaries.yaml", BOUNDARIES.replace("to: component:db", "to: component:ui").replace(
            "relation: imports", "relation: calls"))
        self.assertEqual(self.run_cli("check", "--strict").returncode, 0)

    def test_overlay_adds_types_and_aliases(self) -> None:
        write(self.ws / ".agents" / "ontology.yaml",
              'schema_version: "1.0"\nauthority: strict\nentities:\n  Service:\n    description: A deployable service\n'
              "relations:\n  owns:\n    domain: Component\n    range: Service\naliases:\n  relations:\n    needs: imports\n")
        onto, used = ontology.load(self.ws)
        self.assertEqual(used, ["core/ontology.default.yaml", ".agents/ontology.yaml"])
        self.assertEqual(onto["authority"], "strict")
        self.assertIn("Service", onto["entities"])
        self.assertIn("owns", onto["relations"])
        self.assertEqual(onto["aliases"]["relations"]["needs"], "imports")
        self.assertEqual(onto["aliases"]["relations"]["import"], "imports")  # default alias kept

    def test_invalid_overlay_is_rejected_with_reasons(self) -> None:
        write(self.ws / ".agents" / "ontology.yaml",
              'schema_version: "1.0"\nauthority: lenient\nrelations:\n  owns:\n    domain: Ghost\n    range: File\n')
        with self.assertRaises(ontology.OntologyError) as ctx:
            ontology.load(self.ws)
        self.assertIn("authority must be one of", str(ctx.exception))
        self.assertIn("Ghost", str(ctx.exception))
        done = self.run_cli("check")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(json.loads(done.stdout)["status"], "error")

    def test_is_a_cycle_and_bad_alias_target(self) -> None:
        write(self.ws / ".agents" / "ontology.yaml",
              'schema_version: "1.0"\nentities:\n  A:\n    is_a: B\n  B:\n    is_a: A\naliases:\n  relations:\n    x: nope\n')
        with self.assertRaises(ontology.OntologyError) as ctx:
            ontology.load(self.ws)
        self.assertIn("is_a cycle", str(ctx.exception))
        self.assertIn("nope", str(ctx.exception))

    def test_glob_match(self) -> None:
        self.assertTrue(ontology.glob_match("src/ui/a/b.py", "src/ui/**"))
        self.assertTrue(ontology.glob_match("src/ui/b.py", "src/ui/*.py"))
        self.assertFalse(ontology.glob_match("src/ui/a/b.py", "src/ui/*.py"))
        self.assertTrue(ontology.glob_match("a/b/c.ts", "**/c.ts"))
        self.assertTrue(ontology.glob_match("c.ts", "**/c.ts"))
        self.assertTrue(ontology.glob_match("src/ui/x.py", "src/ui/"))
        self.assertFalse(ontology.glob_match("src/uix/x.py", "src/ui/**"))

    def test_rule_problems_are_warnings_not_crashes(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml", ARCH)
        write(self.ws / ".agents" / "boundaries.yaml",
              'schema_version: "1.0"\nstatus: approved\ndependency_rules:\n  - id: bad\n    from: component:ghost\n    to: component:db\n'
              "  - id: partial\n    from: component:ui\ntrust_boundaries: []\n")
        report = ontology.check(self.ws)
        text = " ".join(report["warnings"])
        self.assertIn("names no component", text)
        self.assertIn("needs `from` and `to`", text)
        self.assertEqual(report["status"], "warn")

    def test_unparseable_architecture_is_reported_not_hidden(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml", 'schema_version: "1.0"\ncomponents: [unclosed\n')
        write(self.ws / ".agents" / "boundaries.yaml", BOUNDARIES)
        report = ontology.check(self.ws)
        text = " ".join(report["warnings"])
        self.assertIn("architecture.yaml:", text)  # the parse error itself is in the warnings
        self.assertEqual(report["components"], 0)
        self.assertEqual(report["status"], "warn")
        self.assertEqual(self.run_cli("check").returncode, 0)  # a warning, like an unparseable boundaries.yaml

    def test_rules_match_through_aliases_even_when_authority_is_off(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml", ARCH)
        write(self.ws / ".agents" / "boundaries.yaml", BOUNDARIES)
        write(self.ws / ".agents" / "ontology.yaml", 'schema_version: "1.0"\nauthority: off\n')
        report = ontology.check(self.ws)
        self.assertEqual(report["authority"], "off")
        self.assertEqual(report["violation_count"], 1)  # facts say `import`, the rule says `imports`
        self.assertEqual(report["renamed"], {})  # off leaves names as extracted

    def test_align_reports_type_problems_and_keeps_them_strict_drops_them(self) -> None:
        # `tests` is declared Doc -> File here, so every Test -> File fact breaks its domain
        overlay = 'schema_version: "1.0"\nauthority: {auth}\nrelations:\n  tests:\n    domain: Doc\n    range: File\n'
        results = {}
        for auth in ("off", "align", "strict"):
            write(self.ws / ".agents" / "ontology.yaml", overlay.format(auth=auth))
            results[auth] = ontology.check(self.ws)
        self.assertEqual(results["off"]["nonconforming"], [])
        self.assertEqual(results["off"]["status"], "ok")
        align = results["align"]
        self.assertEqual(align["status"], "warn")
        self.assertTrue(align["nonconforming"] and align["nonconforming"][0]["kind"] == "domain_range")
        self.assertEqual(align["dropped"], 0)  # kept
        self.assertIn("tests", align["facts"])
        strict = results["strict"]
        self.assertEqual(strict["status"], "error")
        self.assertGreater(strict["dropped"], 0)
        self.assertNotIn("tests", strict["facts"])

    def test_javascript_repo_works_with_glob_selectors(self) -> None:
        js = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(js, ignore_errors=True))
        write(js / "web" / "view.ts", "import { q } from '../data/query';\nexport const v = 1;\n")
        write(js / "data" / "query.ts", "export const q = 1;\n")
        write(js / ".agents" / "boundaries.yaml",
              'schema_version: "1.0"\nstatus: approved\ndependency_rules:\n  - id: web-no-data\n    from: web/**\n    to: data/**\n'
              "trust_boundaries: []\n")
        subprocess.run(["git", "-C", str(js), "init", "-q"], check=True)
        report = ontology.check(js)
        self.assertEqual(report["violation_count"], 1)
        self.assertEqual(report["violations"][0]["rule"], "web-no-data")

    def test_repo_spec_init_drafts_ontology_and_validate_checks_it(self) -> None:
        def tool(action: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(REPO_TOOL), "repo-spec", action, "--workspace", str(self.ws)],
                                  capture_output=True, text=True)

        init = tool("init")
        self.assertEqual(init.returncode, 0, init.stderr)
        draft = self.ws / ".agents" / "ontology.yaml"
        self.assertTrue(draft.is_file())
        self.assertEqual(json.loads(tool("validate").stdout)["status"], "ok")
        onto, used = ontology.load(self.ws)  # the drafted overlay merges without changing the default
        self.assertEqual(used[-1], ".agents/ontology.yaml")
        self.assertEqual(onto["authority"], "align")
        write(draft, 'schema_version: "1.0"\nauthority: nonsense\n')
        bad = tool("validate")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("ontology.yaml", bad.stdout)
        draft.unlink()
        self.assertEqual(json.loads(tool("validate").stdout)["status"], "ok")  # optional file

    def test_facade_exposes_ontology(self) -> None:
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "ontology", "check", "--workspace", str(self.ws)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["status"], "ok")


if __name__ == "__main__":
    unittest.main()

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


class TypedGraphTest(unittest.TestCase):
    """Phase 2: call and test edges, components mapped to files, old readers unchanged."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp.name)
        write(self.ws / "src" / "db" / "orders.py",
              "def load(order_id):\n    return helper(order_id)\n\ndef helper(x):\n    return x\n\nclass Orders:\n    pass\n")
        write(self.ws / "src" / "db" / "__init__.py", "")
        write(self.ws / "src" / "ui" / "cart.py",
              "import src.db.orders as store\nfrom src.db.orders import load, Orders\n\n"
              "def show(order_id):\n    Orders()\n    return load(order_id)\n\n"
              "def other():\n    return store.helper(1)\n\n"
              "def loop(n):\n    return loop(n - 1)\n\n"
              "print(show(1))\n")
        write(self.ws / "tests" / "test_flow.py", "from src.ui.cart import show\n\ndef test_show():\n    assert show(1) == 1\n")
        subprocess.run(["git", "-C", str(self.ws), "init", "-q"], check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def facts(self, relation: str) -> set[tuple[str, str]]:
        facts, _ = ontology.extract_facts(self.ws)
        return {(f["subject"], f["object"]) for f in facts if f["relation"] == relation}

    def test_python_calls_resolve_across_files_aliases_and_locally(self) -> None:
        calls = self.facts("calls")
        self.assertIn(("src/ui/cart.py#show", "src/db/orders.py#load"), calls)
        self.assertIn(("src/ui/cart.py#show", "src/db/orders.py#Orders"), calls)  # class instantiation
        self.assertIn(("src/ui/cart.py#other", "src/db/orders.py#helper"), calls)  # through `import ... as store`
        self.assertIn(("src/db/orders.py#load", "src/db/orders.py#helper"), calls)  # inside one file
        self.assertNotIn(("src/ui/cart.py#loop", "src/ui/cart.py#loop"), calls)  # recursion is not an edge
        self.assertFalse(any(subject.endswith("#<module>") for subject, _ in calls))
        _, stats = ontology.extract_facts(self.ws)
        self.assertEqual(stats["call_edges_skipped"]["module_level"], 1)  # show(1) at module level; print is not tracked

    def test_javascript_calls_are_heuristic_and_marked(self) -> None:
        js = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(js, ignore_errors=True))
        write(js / "lib" / "price.ts", "export function total(items) { return items.length; }\n")
        write(js / "web" / "cart.ts",
              "import { total as sum } from '../lib/price';\nimport * as p from '../lib/price';\n"
              "export function render(items) {\n  return sum(items) + p.total(items);\n}\n")
        subprocess.run(["git", "-C", str(js), "init", "-q"], check=True)
        facts, _ = ontology.extract_facts(js)
        hit = [f for f in facts if f["relation"] == "calls"]
        self.assertEqual({(f["subject"], f["object"]) for f in hit}, {("web/cart.ts#render", "lib/price.ts#total")})
        self.assertTrue(all(f["evidence"] == "regex" for f in hit))

    def test_call_rules_match_file_globs_through_symbol_nodes(self) -> None:
        sel = ontology._selects
        self.assertTrue(sel("src/ui/cart.py#render", "src/ui/cart.py", [], {}))
        self.assertTrue(sel("src/db/orders.py#load", "src/db/orders.py", [], {}))
        self.assertFalse(sel("src/db/orders.py#load", "src/ui/cart.py", [], {}))

    def test_javascript_default_import_resolves_to_default_export(self) -> None:
        js = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(js, ignore_errors=True))
        write(js / "lib" / "price.ts", "export default function total(items) { return items.length; }\n")
        write(js / "web" / "cart.ts",
              "import money from '../lib/price';\nexport function render(items) {\n  return money(items);\n}\n")
        subprocess.run(["git", "-C", str(js), "init", "-q"], check=True)
        facts, _ = ontology.extract_facts(js)
        hit = {(f["subject"], f["object"]) for f in facts if f["relation"] == "calls"}
        self.assertEqual(hit, {("web/cart.ts#render", "lib/price.ts#total")})

    def test_tests_edges_from_imports_carry_evidence(self) -> None:
        facts, _ = ontology.extract_facts(self.ws)
        mine = [f for f in facts if f["relation"] == "tests" and f["subject"] == "tests/test_flow.py"]
        self.assertEqual([(f["object"], f.get("evidence")) for f in mine], [("src/ui/cart.py", "import")])

    def test_index_artifact_keeps_imports_and_old_readers_see_only_imports(self) -> None:
        tool = [sys.executable, str(REPO_TOOL), "repo-index"]
        run = lambda action: subprocess.run([*tool, action, "--workspace", str(self.ws)], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run("build").returncode, 0)
        self.assertEqual(run("check").returncode, 0)  # a fresh cache is not stale
        graph = json.loads((self.ws / ".agent-cache" / "dependency-graph.json").read_text())
        self.assertEqual(graph["edge_types"], ["call", "import"])
        kinds = {e["type"] for e in graph["edges"]}
        self.assertEqual(kinds, {"call", "import"})
        from context import sources  # noqa: E402

        index = sources.load_code_index(self.ws)
        self.assertTrue(index["edges"] and all(e["type"] == "import" for e in index["edges"]))
        self.assertTrue(index["calls"] and all(e["type"] == "call" for e in index["calls"]))
        focus = subprocess.run([*tool, "focus", "--workspace", str(self.ws), "--path", "src/ui/cart.py"], capture_output=True, text=True)
        body = json.loads(focus.stdout)
        self.assertTrue(all(e["type"] == "import" for e in body["imports"]))
        self.assertTrue(body["calls"])

    def test_index_is_deterministic_with_calls(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("repo_ctx", REPO_TOOL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        first = mod.build_index(self.ws, write=False)[1]["dependency-graph.json"]
        second = mod.build_index(self.ws, write=False)[1]["dependency-graph.json"]
        self.assertEqual(first, second)

    def test_component_coverage_warnings(self) -> None:
        write(self.ws / ".agents" / "architecture.yaml",
              'schema_version: "1.0"\nstatus: approved\ncomponents:\n'
              "  - id: ui\n    paths:\n      - src/ui/**\n"
              "  - id: all\n    paths:\n      - src/**\n"
              "  - id: ghost\n    paths:\n      - nowhere/**\n"
              "  - id: bare\n")
        report = ontology.check(self.ws)
        text = " ".join(report["warnings"])
        self.assertIn("ghost: its paths match no indexed file", text)
        self.assertIn("bare: no `paths`", text)
        self.assertIn("belong to several components", text)
        self.assertEqual(report["files_per_component"]["ui"], 1)
        self.assertEqual(report["status"], "warn")

    def test_suggest_components(self) -> None:
        paths = ["src/api/a.py", "src/api/b.py", "src/web/c.ts", "tests/test_a.py", "tools/x.py", ".claude/h.py", "root.py", "packages/api/z.js"]
        comps = ontology.suggest_components(paths)
        self.assertEqual({tuple(c["paths"]) for c in comps},
                         {("src/api/**",), ("src/web/**",), ("tools/**",), ("packages/api/**",)})
        ids = [c["id"] for c in comps]
        self.assertEqual(len(ids), len(set(ids)))  # `api` under src and packages gets a disambiguated id
        done = subprocess.run([sys.executable, str(TOOL), "suggest-components", "--workspace", str(self.ws)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"src/db/**"', done.stdout)

    def test_init_drafts_components_that_map_files_and_parse_without_pyyaml(self) -> None:
        init = subprocess.run([sys.executable, str(REPO_TOOL), "repo-spec", "init", "--workspace", str(self.ws)], capture_output=True, text=True)
        self.assertEqual(init.returncode, 0, init.stderr)
        arch = self.ws / ".agents" / "architecture.yaml"
        text = arch.read_text(encoding="utf-8")
        self.assertIn('"src/ui/**"', text)
        import simple_yaml  # noqa: E402

        parsed = simple_yaml.parse(text)  # the stdlib fallback reads the drafted list-of-maps
        self.assertEqual({c["id"] for c in parsed["components"]}, {"db", "ui"})
        self.assertEqual(next(c for c in parsed["components"] if c["id"] == "ui")["paths"], ["src/ui/**"])
        report = ontology.check(self.ws)
        self.assertEqual(report["components"], 2)
        self.assertEqual(report["hints"], [])
        self.assertEqual(report["files_per_component"], {"db": 2, "ui": 1})
        self.assertEqual(report["source_files_without_component"], 0)
        done = subprocess.run([sys.executable, str(REPO_TOOL), "repo-spec", "validate", "--workspace", str(self.ws)], capture_output=True, text=True)
        self.assertEqual(json.loads(done.stdout)["status"], "ok")


if __name__ == "__main__":
    unittest.main()

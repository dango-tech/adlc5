#!/usr/bin/env python3
"""Repository ontology: the entity and relation types a workspace holds, and checks of the facts against them.

Deterministic, stdlib only (PyYAML used when installed). The default ontology ships in core/ontology.default.yaml;
a workspace extends it in .agents/ontology.yaml. Facts come from the repository index (.agent-cache/, or built in
memory) and .agents/architecture.yaml; rules come from .agents/boundaries.yaml `dependency_rules`.

  ./scripts/adlc5 context ontology show  [--workspace DIR]            # merged ontology + where each part came from
  ./scripts/adlc5 context ontology facts [--workspace DIR]            # typed facts (subject, relation, object)
  ./scripts/adlc5 context ontology check [--workspace DIR] [--strict] # conformance + rule violations
  ./scripts/adlc5 context ontology suggest-components [--workspace DIR]  # draft `components:` with paths for architecture.yaml

`authority` (graphrag-toolkit's ontology_authority): off = facts as extracted; align = names folded through aliases,
unknowns kept (default); strict = folded, and facts with an unknown relation, a domain/range mismatch or a rule
violation are dropped and fail the check (exit 2). Guide: core/guides/ontology.md
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
from context import sources  # noqa: E402

DEFAULT_PATH = ROOT / "core" / "ontology.default.yaml"
OVERLAY_REL = Path(".agents") / "ontology.yaml"
AUTHORITIES = ("off", "align", "strict")
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class OntologyError(ValueError):
    pass


def load_yaml(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
    except ImportError:
        import simple_yaml  # noqa: E402

        try:
            data = simple_yaml.parse(text)
        except ValueError as exc:
            raise OntologyError(f"{path.name}: {exc}") from exc
    else:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise OntologyError(f"{path.name}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise OntologyError(f"{path.name}: top level must be a map")
    return data


def _section(data: dict, key: str, where: str) -> dict:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        raise OntologyError(f"{where}: `{key}` must be a map")
    return value


def merge(base: dict, overlay: dict, where: str) -> dict:
    """Overlay entities/relations/aliases onto base by name; `authority` overrides."""
    out = {
        "schema_version": base.get("schema_version", "1.0"),
        "id": base.get("id", "adlc5-default"),
        "authority": base.get("authority", "align"),
        "entities": dict(_section(base, "entities", "default")),
        "relations": dict(_section(base, "relations", "default")),
        "aliases": {k: dict(v or {}) for k, v in _section(base, "aliases", "default").items()},
    }
    authority = overlay.get("authority")
    if authority is False:  # YAML 1.1 (PyYAML) reads an unquoted `off` as false
        authority = "off"
    if authority not in (None, ""):
        out["authority"] = authority
    for key in ("entities", "relations"):
        for name, spec in _section(overlay, key, where).items():
            merged = dict(out[key].get(name) or {})
            merged.update(spec or {})
            out[key][name] = merged
    for kind, table in _section(overlay, "aliases", where).items():
        if not isinstance(table, dict):
            raise OntologyError(f"{where}: aliases.{kind} must be a map")
        out["aliases"].setdefault(kind, {}).update(table)
    return out


def validate(onto: dict) -> list[str]:
    errors: list[str] = []
    if onto.get("authority") not in AUTHORITIES:
        errors.append(f"authority must be one of {', '.join(AUTHORITIES)} (got {onto.get('authority')!r})")
    entities, relations = onto["entities"], onto["relations"]
    for name, spec in entities.items():
        if not NAME.match(str(name)):
            errors.append(f"entity name {name!r} must be a letter then letters, digits or _")
        parent = (spec or {}).get("is_a")
        if parent and parent not in entities:
            errors.append(f"entity {name}: is_a {parent!r} is not a declared entity")
    for name, spec in relations.items():
        if not NAME.match(str(name)):
            errors.append(f"relation name {name!r} must be a letter then letters, digits or _")
        for end in ("domain", "range"):
            value = (spec or {}).get(end)
            if not value:
                errors.append(f"relation {name}: missing {end}")
            elif value not in entities:
                errors.append(f"relation {name}: {end} {value!r} is not a declared entity")
        cap = (spec or {}).get("max")
        if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
            errors.append(f"relation {name}: max must be a whole number of at least 1 (active values allowed per subject)")
    for kind, table in onto["aliases"].items():
        targets = relations if kind == "relations" else entities if kind == "entities" else None
        if targets is None:
            errors.append(f"aliases.{kind}: only `relations` and `entities` are allowed")
            continue
        for alias, target in table.items():
            if target not in targets:
                errors.append(f"aliases.{kind}.{alias} -> {target!r} is not a declared {kind[:-1]}")
    for name in entities:  # is_a cycles
        seen, cur = set(), name
        while cur and cur not in seen:
            seen.add(cur)
            cur = (entities.get(cur) or {}).get("is_a")
        if cur:
            errors.append(f"entity {name}: is_a cycle through {cur}")
    return errors


def load(workspace: Path) -> tuple[dict, list[str]]:
    """Return (merged ontology, sources used). Raises OntologyError on a malformed or invalid ontology."""
    onto = merge(load_yaml(DEFAULT_PATH), {}, "default")
    used = ["core/ontology.default.yaml"]
    overlay = workspace / OVERLAY_REL
    if overlay.is_file() and not overlay.is_symlink():
        onto = merge(onto, load_yaml(overlay), OVERLAY_REL.as_posix())
        used.append(OVERLAY_REL.as_posix())
    errors = validate(onto)
    if errors:
        raise OntologyError("; ".join(errors))
    return onto, used


# ---------- facts ----------

def glob_match(path: str, pattern: str) -> bool:
    """`**` spans directories, `*` stays within one; a trailing `/` or `/**` means everything under it."""
    pattern = pattern.strip().lstrip("./")
    if pattern.endswith("/"):
        pattern += "**"
    regex, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            regex, i = regex + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            regex, i = regex + ".*", i + 2
        elif pattern[i] == "*":
            regex, i = regex + "[^/]*", i + 1
        elif pattern[i] == "?":
            regex, i = regex + "[^/]", i + 1
        else:
            regex, i = regex + re.escape(pattern[i]), i + 1
    return re.fullmatch(regex, path) is not None


def components(workspace: Path, problems: list[str] | None = None) -> list[dict[str, Any]]:
    """components[] from .agents/architecture.yaml: each needs `id` (or `name`) and `paths` (globs) to own files.
    A file that does not parse yields no components; the parse error is appended to `problems` when given."""
    path = workspace / ".agents" / "architecture.yaml"
    if not path.is_file() or path.is_symlink():
        return []
    try:
        data = load_yaml(path)
    except OntologyError as exc:
        if problems is not None:
            problems.append(f"architecture.yaml: {exc}")
        return []
    out = []
    for comp in data.get("components") or []:
        if not isinstance(comp, dict):
            continue
        cid = comp.get("id") or comp.get("name")
        paths = comp.get("paths") or []
        if isinstance(paths, str):
            paths = [paths]
        if cid:
            out.append({"id": str(cid), "paths": [str(p) for p in paths]})
    return out


def owning_components(rel: str, comps: list[dict[str, Any]]) -> list[str]:
    return [c["id"] for c in comps if any(glob_match(rel, p) for p in c["paths"])]


def extract_facts(workspace: Path, index: dict | None = None) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Typed facts from the repository index, with the raw relation name each source used (before aliasing)."""
    index = index if index is not None else sources.load_code_index(workspace)
    facts: list[dict[str, str]] = []

    def add(subject: str, stype: str, relation: str, obj: str, otype: str, evidence: str = "") -> None:
        fact = {"subject": subject, "subject_type": stype, "relation": relation, "object": obj, "object_type": otype}
        if evidence:
            fact["evidence"] = evidence
        facts.append(fact)

    tests = set(index.get("tests") or [])
    ftype = lambda rel: "Test" if rel in tests else "File"  # noqa: E731
    known = {f["path"] for f in index["files"]}
    for f in index["files"]:
        rel = f["path"]
        add(rel.split("/", 1)[0] if "/" in rel else ".", "Module", "contains", rel, ftype(rel))
    for rel, names in sorted(index["symbols"].items()):
        for name in names:
            add(rel, ftype(rel), "defines", f"{rel}#{name}", "Symbol")
    resolve = sources.import_resolver(known)
    unresolved = 0
    tested: set[tuple[str, str]] = set()
    for src, test_files in sorted(index["tests_by_source"].items()):
        for test in test_files:
            tested.add((test, src))
            add(test, "Test", "tests", src, ftype(src), "name")
    for edge in index["edges"]:
        target = resolve(edge["source"], edge["target"])
        if not target or target == edge["source"]:
            unresolved += 1
            continue
        add(edge["source"], ftype(edge["source"]), edge.get("type") or "import", target, ftype(target))
        if edge["source"] in tests and target not in tests and (edge["source"], target) not in tested:
            tested.add((edge["source"], target))
            add(edge["source"], "Test", "tests", target, ftype(target), "import")
    symbol_sets = {rel: set(names) for rel, names in index["symbols"].items()}
    calls = skipped_module = skipped_unresolved = 0
    for edge in index.get("calls") or []:
        caller, name, src = edge.get("caller", ""), edge.get("name", ""), edge["source"]
        if caller == "<module>":
            skipped_module += 1
            continue
        target = src if edge["target"] == "" else resolve(src, edge["target"])
        if name == "default" and target:
            name = (index.get("defaults") or {}).get(target, name)
        if not target or name not in symbol_sets.get(target, ()) or caller not in symbol_sets.get(src, ()):
            skipped_unresolved += 1
            continue
        if (target, name) == (src, caller):
            continue
        calls += 1
        add(f"{src}#{caller}", "Symbol", "calls", f"{target}#{name}", "Symbol", edge.get("evidence", ""))
    comps = components(workspace)
    owners_by_file: dict[str, list[str]] = {}
    for rel in sorted(known):
        owners = owning_components(rel, comps)
        owners_by_file[rel] = owners
        for cid in owners:
            add(rel, ftype(rel), "part_of", f"component:{cid}", "Component")
    per_component = {c["id"]: sum(1 for owners in owners_by_file.values() if c["id"] in owners) for c in comps}
    source_files = [rel for rel in known if rel not in tests]
    stats = {
        "external_or_unresolved_imports": unresolved,
        "call_edges": calls,
        "call_edges_skipped": {"module_level": skipped_module, "unresolved": skipped_unresolved},
        "components": len(comps),
        "components_without_paths": sorted(c["id"] for c in comps if not c["paths"]),
        "components_matching_no_files": sorted(cid for cid, n in per_component.items() if n == 0 and cid not in {
            c["id"] for c in comps if not c["paths"]}),
        "files_in_several_components": sorted(rel for rel, owners in owners_by_file.items() if len(owners) > 1)[:20],
        "source_files_without_component": len([rel for rel in source_files if not owners_by_file[rel]]) if comps else None,
        "files_per_component": dict(sorted(per_component.items())),
    }
    return facts, stats


SOURCE_PARENTS = {"src", "lib", "app", "apps", "packages", "services", "internal", "pkg", "cmd", "source"}
TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__"}


def suggest_components(paths: list[str], limit: int = 25) -> list[dict[str, Any]]:
    """Draft components from source paths: one per top-level directory; a conventional parent (src, packages ...)
    is split one level further. Humans review the result; ids are the directory names."""
    groups: dict[str, set[str]] = {}
    for path in paths:
        parts = path.split("/")
        if len(parts) < 2 or parts[0].startswith(".") or parts[0] in TEST_DIRS or any(part in TEST_DIRS for part in parts[:-1]):
            continue
        if parts[0] in SOURCE_PARENTS and len(parts) >= 3:
            groups.setdefault("/".join(parts[:2]), set()).add(parts[0])
        else:
            groups.setdefault(parts[0], set()).add(parts[0])
    out = []
    for key in sorted(groups)[:limit]:
        out.append({"id": key.split("/")[-1] if "/" in key else key, "paths": [f"{key}/**"]})
    seen: dict[str, int] = {}
    for comp in out:  # an id shared by two parents (packages/api and services/api) gets the parent as a prefix
        seen[comp["id"]] = seen.get(comp["id"], 0) + 1
    for comp in out:
        if seen[comp["id"]] > 1:
            comp["id"] = comp["paths"][0][:-3].replace("/", "-")
    return out


def components_yaml(comps: list[dict[str, Any]]) -> list[str]:
    lines = []
    for comp in comps:
        lines.append(f"  - id: {comp['id']}")
        lines.append("    paths:")
        lines.extend(f'      - "{p}"' for p in comp["paths"])
    return lines


# ---------- rules + check ----------

def rules(workspace: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """dependency_rules from .agents/boundaries.yaml. Each: id, from, to, relation (default imports), effect (forbid)."""
    path = workspace / ".agents" / "boundaries.yaml"
    if not path.is_file() or path.is_symlink():
        return [], []
    try:
        data = load_yaml(path)
    except OntologyError as exc:
        return [], [str(exc)]
    out, problems = [], []
    for i, rule in enumerate(data.get("dependency_rules") or []):
        if not isinstance(rule, dict) or not rule.get("from") or not rule.get("to"):
            problems.append(f"boundaries.yaml dependency_rules[{i}]: needs `from` and `to` (skipped)")
            continue
        effect = rule.get("effect", "forbid")
        if effect != "forbid":
            problems.append(f"boundaries.yaml dependency_rules[{i}]: effect {effect!r} unsupported, only `forbid` (skipped)")
            continue
        out.append({"id": str(rule.get("id") or f"rule-{i + 1}"), "relation": str(rule.get("relation") or "imports"),
                    "from": str(rule["from"]), "to": str(rule["to"]), "reason": str(rule.get("reason") or "")})
    return out, problems


def _selects(node: str, selector: str, comps: list[dict[str, Any]], owners: dict[str, list[str]]) -> bool:
    node = node.partition("#")[0]  # a symbol node is `file#name`; rules select files
    if selector.startswith("component:"):
        cid = selector.split(":", 1)[1]
        if node == selector:
            return True
        if node not in owners:
            owners[node] = owning_components(node, comps)
        return cid in owners[node]
    return glob_match(node, selector)


def _is_a(etype: str, want: str, entities: dict) -> bool:
    seen = set()
    while etype and etype not in seen:
        if etype == want:
            return True
        seen.add(etype)
        etype = (entities.get(etype) or {}).get("is_a")
    return False


def check(workspace: Path, *, strict: bool = False, index: dict | None = None) -> dict[str, Any]:
    onto, used = load(workspace)
    authority = "strict" if strict else onto["authority"]
    raw_facts, stats = extract_facts(workspace, index)
    rel_alias = onto["aliases"].get("relations", {})
    ent_alias = onto["aliases"].get("entities", {})
    entities, relations = onto["entities"], onto["relations"]
    rule_list, problems = rules(workspace)
    comps = components(workspace, problems)
    canon = lambda name: rel_alias.get(name, name)  # noqa: E731  rules match through aliases even at authority off
    for rule in rule_list:
        name = canon(rule["relation"])
        if name not in relations:
            problems.append(f"rule {rule['id']}: relation {rule['relation']!r} is not in the ontology")
        rule["relation"] = name
        for side in ("from", "to"):
            sel = rule[side]
            if sel.startswith("component:") and sel.split(":", 1)[1] not in {c["id"] for c in comps}:
                problems.append(f"rule {rule['id']}: {side} {sel!r} names no component in architecture.yaml")
    kept: list[dict[str, str]] = []
    issues: list[dict[str, Any]] = []
    renamed: Counter = Counter()
    unknown: Counter = Counter()
    owners: dict[str, list[str]] = {}
    for fact in raw_facts:
        f = dict(fact)
        if authority != "off":
            for key, table in (("relation", rel_alias), ("subject_type", ent_alias), ("object_type", ent_alias)):
                if f[key] in table:
                    renamed[f"{f[key]} -> {table[f[key]]}"] += 1
                    f[key] = table[f[key]]
        bad = None
        spec = relations.get(f["relation"])
        if spec is None:
            unknown[f["relation"]] += 1
            bad = "unknown_relation"
        elif not (_is_a(f["subject_type"], spec["domain"], entities) and _is_a(f["object_type"], spec["range"], entities)):
            bad = "domain_range"
        if bad and authority != "off":
            issues.append({"kind": bad, **f})
            if authority == "strict":
                continue
        broke = [r for r in rule_list if r["relation"] == canon(f["relation"])
                 and _selects(f["subject"], r["from"], comps, owners) and _selects(f["object"], r["to"], comps, owners)]
        for r in broke:
            issues.append({"kind": "rule", "rule": r["id"], "reason": r["reason"], **f})
        if broke and authority == "strict":
            continue
        kept.append(f)
    violations = [i for i in issues if i["kind"] == "rule"]
    hints: list[str] = []
    if stats["components"] == 0:
        hints.append("no components in .agents/architecture.yaml; run `adlc5 context ontology suggest-components` for a draft")
    for cid in stats["components_without_paths"]:
        problems.append(f"component {cid}: no `paths` globs, so it owns no files")
    for cid in stats["components_matching_no_files"]:
        problems.append(f"component {cid}: its paths match no indexed file")
    if stats["files_in_several_components"]:
        problems.append(f"{len(stats['files_in_several_components'])}+ files belong to several components, e.g. {stats['files_in_several_components'][0]}")
    failed = authority == "strict" and bool(issues)
    return {
        "status": "error" if failed else ("warn" if issues or problems else "ok"),
        "authority": authority,
        "ontology": used,
        "facts": dict(sorted(Counter(f["relation"] for f in kept).items())),
        "dropped": len(raw_facts) - len(kept),
        "renamed": dict(sorted(renamed.items())),
        "unknown_relations": dict(sorted(unknown.items())),
        "rules": len(rule_list),
        "violations": violations[:200],
        "violation_count": len(violations),
        "nonconforming": [i for i in issues if i["kind"] != "rule"][:50],
        "warnings": problems,
        "hints": hints,
        **stats,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("show", "facts", "check", "suggest-components"))
    p.add_argument("--workspace", default=".")
    p.add_argument("--strict", action="store_true", help="check with authority strict (for CI), whatever the ontology says")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).resolve()
    try:
        if args.action == "show":
            onto, used = load(workspace)
            print(json.dumps({"status": "ok", "sources": used, "ontology": onto}, indent=2))
            return 0
        if args.action == "facts":
            load(workspace)
            facts, stats = extract_facts(workspace)
            print(json.dumps({"status": "ok", "facts": facts, **stats}, indent=2))
            return 0
        if args.action == "suggest-components":
            paths = [f["path"] for f in sources.load_code_index(workspace)["files"] if f.get("kind") != "test"]
            comps = suggest_components(paths)
            print("components:" if comps else "components: []")
            print("\n".join(components_yaml(comps)))
            return 0
        report = check(workspace, strict=args.strict)
    except OntologyError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    print(json.dumps(report, indent=2))
    return 2 if report["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())

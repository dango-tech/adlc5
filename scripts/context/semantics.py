#!/usr/bin/env python3
"""Semantic layer: what each file and symbol is for, in words, so a task can find code by meaning and not only by name.

Tier 0 is deterministic and free: the first line of each docstring (Python, through the AST) or JSDoc block (JS/TS) for
the file and for the symbols it defines, with the comment block that opens a file and the comment directly above a
function standing in where there is no docstring. Tier 1 is optional: a short description of a file written by any tool or model
and stored with `set`. A description records the hash of the file it was written for, so a changed file marks it stale
and `stale` lists what to describe again. Nothing here calls a model.

  ./scripts/adlc5 context semantics build [--workspace DIR]            # write .agent-cache/semantics.json (tier 0, keeps tier 1)
  ./scripts/adlc5 context semantics show  [--workspace DIR] [--path P] # what is recorded
  ./scripts/adlc5 context semantics stale [--workspace DIR]            # files whose tier 1 description is out of date
  ./scripts/adlc5 context semantics changed [--workspace DIR]          # files whose comments or docstrings differ from the cache
  ./scripts/adlc5 context semantics set --path P --text "..."          # store a tier 1 description for the file as it is now

`context assemble` adds the cached text to the search text of code files when `ADLC5_SEMANTICS=1` (off by default; see docs/context-eval.md); run `build` first. Guide: core/guides/ontology.md
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import sources  # noqa: E402

SCHEMA_VERSION = "1.0"
CACHE_REL = Path(".agent-cache") / "semantics.json"
LINE_CHARS = 160
WEIGHT = 0.5  # docstring BM25 is added to the path and symbol BM25 at this weight, before the common normalisation
DEFAULT_ON = False
SYMBOLS_PER_FILE = 40
JSDOC = re.compile(r"/\*\*(.*?)\*/\s*\n?\s*(?:export\s+(?:default\s+)?(?:abstract\s+)?(?:async\s+)?(?:class|function|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*))?", re.DOTALL)
PY_SUFFIX = (".py",)
JS_SUFFIX = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


def _first_line(text: str | None) -> str:
    for line in (text or "").splitlines():
        line = line.strip().lstrip("*#/ ").strip()
        if line and not line.startswith("@"):
            return line[:LINE_CHARS]
    return ""


def enabled() -> bool:
    """`ADLC5_SEMANTICS=1` or `0` overrides the default."""
    return {"1": True, "0": False}.get(os.environ.get("ADLC5_SEMANTICS", ""), DEFAULT_ON)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# Comment lines that carry no meaning for a reader: tool pragmas, encodings, licence headers.
NOISE = re.compile(r"^(noqa|type:|pylint|pragma|fmt:|isort|mypy|eslint|prettier|@?ts-|copyright|spdx|-\*-|coding)", re.I)
COMMENT_LINES = 2
JS_EXPORT = re.compile(
    r"^[ \t]*export\s+(?:default\s+)?(?:abstract\s+)?(?:async\s+)?(?:class|function|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)


def _comment_text(block: list[str]) -> str:
    """The first meaningful lines of a comment block as one string; pragmas and licence lines are dropped."""
    kept = []
    for raw in block:
        line = raw.strip().lstrip("#/ ").strip()
        if line and not NOISE.match(line):
            kept.append(line)
    return " ".join(kept[:COMMENT_LINES])[: LINE_CHARS * 2]


def _block_above(lines: list[str], idx: int, marker: str) -> list[str]:
    """Contiguous comment lines directly above line `idx` (0-based): a comment on the code below it."""
    block, i = [], idx - 1
    while i >= 0 and lines[i].lstrip().startswith(marker):
        block.append(lines[i])
        i -= 1
    return block[::-1]


def _header_block(lines: list[str], marker: str) -> list[str]:
    """The first comment block at the top of a file that says something, after any shebang or blank lines.

    A block holding only pragmas or a licence is passed over, so an intent header below it is still found."""
    i, block = 0, []
    while i < len(lines):
        while i < len(lines) and (not lines[i].strip() or lines[i].startswith("#!")):
            i += 1
        block = []
        while i < len(lines) and lines[i].lstrip().startswith(marker):
            block.append(lines[i])
            i += 1
        if not block or _comment_text(block):
            return block
    return block


def _python(text: str) -> tuple[str, str, dict[str, str]]:
    """(summary, header comment, symbol docs): docstrings first, comments where there is no docstring."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return "", "", {}
    lines = text.splitlines()
    header = _comment_text(_header_block(lines, "#"))
    summary = _first_line(ast.get_docstring(tree))
    symbols: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            line = _first_line(ast.get_docstring(node)) or _comment_text(_block_above(lines, first - 1, "#"))
            if line:
                symbols[node.name] = line
    return summary, header, symbols


def _javascript(text: str) -> tuple[str, str, dict[str, str]]:
    lines = text.splitlines()
    header = _comment_text(_header_block(lines, "//"))
    summary, symbols = "", {}
    for n, m in enumerate(JSDOC.finditer(text)):
        line, name = _first_line(m.group(1)), m.group(2)
        if not line:
            continue
        if name:
            symbols.setdefault(name, line)
        elif n == 0 and m.start() < 400 and not summary:
            summary = line
    for m in JS_EXPORT.finditer(text):
        name = m.group(1)
        if name not in symbols:
            line = _comment_text(_block_above(lines, text.count("\n", 0, m.start()), "//"))
            if line:
                symbols[name] = line
    return summary, header, symbols


def describe_text(rel: str, text: str) -> dict[str, Any] | None:
    """Tier 0 record for one file, or None when there is nothing to say.

    `summary` is the docstring or JSDoc first line; with none, the opening comment block stands in for it. A header comment
    that sits beside a docstring is kept as `notes`, since that is where the reason for a file tends to live."""
    if rel.endswith(PY_SUFFIX):
        summary, header, symbols = _python(text)
    elif rel.endswith(JS_SUFFIX):
        summary, header, symbols = _javascript(text)
    else:
        return None
    notes = ""
    if header:
        if summary:
            notes = header
        else:
            summary = header
    if not summary and not symbols:
        return None
    kept = dict(sorted(symbols.items())[:SYMBOLS_PER_FILE])
    # `docs_hash` covers only the words a person wrote about the file, so a code edit that leaves them alone does not change it
    rec: dict[str, Any] = {"hash": digest(text), "docs_hash": digest(json.dumps([summary, header, kept], sort_keys=True)), "summary": summary, "symbols": kept}
    if notes:
        rec["notes"] = notes
    return rec


def build(workspace: Path, files: list[str] | None = None, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tier 0 for every source file; tier 1 descriptions from `previous` are carried over."""
    if files is None:
        files = [f["path"] for f in sources.load_code_index(workspace)["files"]]
    old = (previous or {}).get("files", {})
    out: dict[str, Any] = {}
    for rel in sorted(set(files)):
        if not rel.endswith(PY_SUFFIX + JS_SUFFIX):
            continue
        text = sources.read_text(workspace, rel)
        rec = describe_text(rel, text) if text else None
        keep = old.get(rel, {}).get("description")
        if rec is None and not keep:
            continue
        rec = rec or {"hash": digest(text or ""), "summary": "", "symbols": {}}
        if keep:
            rec["description"] = keep
        out[rel] = rec
    return {"schema_version": SCHEMA_VERSION, "tier": 0, "files": out}


def load(workspace: Path, fallback: bool = False) -> dict[str, Any]:
    """The cached layer. On a cache miss: empty, or a fresh tier 0 build in memory when `fallback`. Never raises."""
    path = workspace / CACHE_REL
    try:
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("files"), dict):
                return data
    except (OSError, ValueError):
        pass
    if fallback:
        try:
            return build(workspace)
        except Exception:  # an unreadable repository must not break the command
            pass
    return {"schema_version": SCHEMA_VERSION, "tier": 0, "files": {}}


def search_text(record: dict[str, Any] | None, live_hash: str | None = None) -> str:
    """Words for the BM25 index: the file summary, its description when current, and its symbol docs.

    `live_hash` is the digest of the file as it is now; a description written for other content is left out."""
    if not record:
        return ""
    parts = [record.get("summary", ""), record.get("notes", "")]
    desc = record.get("description")
    if isinstance(desc, dict) and desc.get("hash") == (live_hash or record.get("hash")):
        parts.append(str(desc.get("text", "")))
    parts.extend(record.get("symbols", {}).values())
    return " ".join(p for p in parts if p)


def live_search_text(workspace: Path, rel: str, record: dict[str, Any] | None) -> str:
    """search_text checked against the file on disk, so an edit hides its old description without a rebuild."""
    if not record or not record.get("description"):
        return search_text(record)
    body = sources.read_text(workspace, rel)
    return search_text(record, digest(body) if body is not None else "")


def stale(workspace: Path, data: dict[str, Any] | None = None) -> list[str]:
    """Files whose tier 1 description was written for different content than the file holds now."""
    data = data if data is not None else load(workspace, fallback=True)
    out = []
    for rel, rec in sorted(data.get("files", {}).items()):
        desc = rec.get("description")
        text = sources.read_text(workspace, rel)
        if desc and text is not None and desc.get("hash") != digest(text):
            out.append(rel)
    return out


def changed(workspace: Path, data: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """Files whose comments or docstrings differ from the cache: `edited`, `added` (no record yet) and `removed` (all comments gone).

    Lets a reviewer, the PR bot or a later stage re-read only the intent text that moved."""
    data = data if data is not None else load(workspace)
    old = data.get("files", {})
    new = build(workspace, previous=data)["files"]  # carries description-only files over, so they are not reported as removed
    return {
        "edited": sorted(r for r in new if r in old and new[r].get("docs_hash") != old[r].get("docs_hash")),
        "added": sorted(r for r in new if r not in old),
        "removed": sorted(r for r in old if r not in new),
    }


def set_description(workspace: Path, rel: str, text: str) -> dict[str, Any]:
    body = sources.read_text(workspace, rel)
    if body is None:
        raise ValueError(f"cannot read {rel}")
    path = workspace / CACHE_REL
    data = build(workspace, previous=_cached(path))
    rec = data["files"].setdefault(rel, {"hash": digest(body), "summary": "", "symbols": {}})
    rec["hash"] = digest(body)
    rec["description"] = {"text": text.strip()[:400], "hash": digest(body)}
    data["tier"] = 1
    _write(path, data)
    return rec


def attach_summaries(workspace: Path, data: dict[str, Any], summaries: dict[str, str]) -> int:
    """Store `summaries` (path -> text) as tier 1 descriptions on `data`, hashed against the files as they are in `workspace`.

    Used by the replay eval to test model-written summaries: each snapshot gets the text for the files it holds."""
    n = 0
    for rel, text in summaries.items():
        body = sources.read_text(workspace, rel)
        if body is None or not text:
            continue
        rec = data["files"].setdefault(rel, {"hash": digest(body), "summary": "", "symbols": {}})
        rec["description"] = {"text": text.strip()[:400], "hash": digest(body)}
        n += 1
    if n:
        data["tier"] = 1
    return n


def _cached(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else None
    except (OSError, ValueError):
        return None


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["build", "show", "stale", "changed", "set"])
    p.add_argument("--workspace", default=".")
    p.add_argument("--path")
    p.add_argument("--text")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).resolve()
    try:
        if args.action == "build":
            cache = workspace / CACHE_REL
            prev = _cached(cache)
            data = build(workspace, previous=prev)
            data["tier"] = 1 if any("description" in r for r in data["files"].values()) else 0
            _write(cache, data)
            print(json.dumps({"files": len(data["files"]), "tier": data["tier"], "path": str(CACHE_REL)}, indent=2))
        elif args.action == "show":
            data = load(workspace, fallback=True)
            if args.path:
                data = {"files": {args.path: data["files"].get(args.path)}}
            print(json.dumps(data, indent=2, sort_keys=True))
        elif args.action == "changed":
            print(json.dumps(changed(workspace), indent=2))
        elif args.action == "stale":
            print(json.dumps({"stale": stale(workspace)}, indent=2))
        else:
            if not args.path or not args.text:
                p.error("set needs --path and --text")
            print(json.dumps(set_description(workspace, args.path, args.text), indent=2, sort_keys=True))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

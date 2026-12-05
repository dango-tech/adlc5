#!/usr/bin/env python3
"""Decision memory with end dates. Plain JSON, stdlib only, no model and no network.

A decision is a fact about a file: "what was decided last time this file changed, and why". Each fact has
`valid_from`, `invalid_at`, `recorded_at` and `superseded_by`. Facts are never deleted. A relation marked `max: 1` in the
ontology (`decided`) holds one active value per subject: a new value ends the old one (sets `invalid_at`, `superseded_by`).
A revert or a `Supersedes: #N` line also ends the facts it undoes. `active()` is the only reader the assembler uses, so
retrieval returns active facts only.

Facts come from merged PR commits (subject, then the first body line). A model may only PROPOSE extra facts offline
(`decisions import`), on the cheap tier; `assemble` never calls one. Off by default (`ADLC5_DECISIONS=1` turns it on).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import signals as sig  # noqa: E402

CACHE_REL = Path(".agent-cache") / "context" / "decisions.json"
SCHEMA = 1
DEFAULT_ON = False  # flipped only when the replay eval passes every gate (docs/context-eval.md)
RELATION = "decided"
FIXES_KEPT = 5  # most recent fix/revert commits kept on a fact
MAX_FILES = 12  # a commit touching more files is a sweep, not a decision about each file
DETAIL_MAX = 160
PR = re.compile(r"\(#(\d+)\)\s*$")
SUPERSEDES = re.compile(r"^supersedes:\s*#(\d+)", re.I | re.M)
REVERTS_SHA = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)
REVERT_QUOTED = re.compile(r'^Revert "(.*)"$')
TRAILER = re.compile(r"^(co-authored-by|signed-off-by|claude-session|generated with|supersedes:)", re.I)


def enabled() -> bool:
    """`ADLC5_DECISIONS=1` or `0` overrides the default (off)."""
    return {"1": True, "0": False}.get(os.environ.get("ADLC5_DECISIONS", ""), DEFAULT_ON)


def max_values(onto: dict | None = None) -> dict[str, int]:
    """Relations the ontology limits to one active value per subject (`max: 1`)."""
    if onto is None:
        from context import ontology
        onto = ontology.merge(ontology.load_yaml(ontology.DEFAULT_PATH), {}, "default")
    return {name: int(spec["max"]) for name, spec in onto["relations"].items() if (spec or {}).get("max")}


def _detail(body: str) -> str:
    for ln in body.splitlines():
        s = ln.strip()
        if s and not TRAILER.match(s) and not s.startswith("#"):
            return " ".join(s.split())[:DETAIL_MAX]
    return ""


def _fid(path: str, sha: str) -> str:
    return "dc-" + hashlib.sha1(f"{path}:{sha}".encode()).hexdigest()[:10]


def end(fact: dict, when: str, by: str) -> None:
    if fact["invalid_at"] is None:
        fact["invalid_at"], fact["superseded_by"] = when, by


def build(commits: list[dict], limits: dict[str, int] | None = None) -> list[dict]:
    """Facts from commits (as `signals.read_history` returns them, newest first). Oldest first here, so a later
    commit ends an earlier one. No commit newer than the list is read."""
    limits = max_values() if limits is None else limits
    facts: list[dict] = []
    by_sha: dict[str, list[dict]] = {}
    by_pr: dict[str, list[dict]] = {}
    active: dict[tuple[str, str], list[dict]] = {}
    lineage: dict[str, list[str]] = {}  # per file: fix and revert commits so far; a new fact inherits them
    for c in reversed(commits):
        when, body, subject = sig.iso(c["ts"]), c["body"], c["subject"]
        m = REVERTS_SHA.search(body)
        quoted = REVERT_QUOTED.match(subject)
        if m or quoted:  # a revert ends what it undoes; it is not a decision itself
            for path in c["files"][: sig.FIX_MAX_FILES]:
                lineage.setdefault(path, []).append(c["sha"])
            target = next((v for k, v in by_sha.items() if m and k.startswith(m.group(1).lower())), None)
            if target is None and quoted:
                target = next((v for k, v in reversed(list(by_sha.items())) if v[0]["value"] == PR.sub("", quoted.group(1)).strip()), None)
            for f in target or []:
                end(f, when, "revert:" + c["sha"][:7])
            continue
        is_fix = bool(sig.FIX_SUBJECT.search(subject)) and 0 < len(c["files"]) <= sig.FIX_MAX_FILES
        if is_fix:
            for path in c["files"]:
                lineage.setdefault(path, []).append(c["sha"])
        pr = PR.search(subject)
        if not pr or not c["files"] or len(c["files"]) > MAX_FILES:
            continue
        for n in SUPERSEDES.findall(body):
            for f in by_pr.get(n, []):
                end(f, when, "pr:" + pr.group(1))
        new: list[dict] = []
        for path in c["files"]:
            fact = {"id": _fid(path, c["sha"]), "subject": path, "relation": RELATION, "value": PR.sub("", subject).strip(),
                    "detail": _detail(body), "valid_from": when, "invalid_at": None, "recorded_at": when,
                    "superseded_by": None, "commit": c["sha"], "pr": pr.group(1), "origin": "rules",
                    "fixes": lineage.get(path, [])[-FIXES_KEPT:]}
            slot = active.setdefault((path, RELATION), [])
            keep = limits.get(RELATION, 0)
            if keep:  # max: N -> a new value pushes the oldest active ones out
                for old in slot[: max(0, len(slot) - keep + 1)]:
                    end(old, when, fact["id"])
                slot[:] = [f for f in slot if f["invalid_at"] is None]
            slot.append(fact)
            new.append(fact)
        facts += new
        by_sha[c["sha"]] = new
        by_pr[pr.group(1)] = new
    return facts


def is_active(fact: dict, as_of: float) -> bool:
    start, stop = sig.parse_ts(fact["valid_from"]), sig.parse_ts(fact["invalid_at"]) if fact.get("invalid_at") else None
    return start is not None and start <= as_of and (stop is None or stop > as_of)


def active(facts: list[dict], as_of: float) -> list[dict]:
    return [f for f in facts if is_active(f, as_of)]


def path(workspace: Path) -> Path:
    return workspace / CACHE_REL


def load(workspace: Path) -> list[dict]:
    p = path(workspace)
    try:
        doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() and not p.is_symlink() else {}
    except (json.JSONDecodeError, OSError):
        return []
    facts = doc.get("facts") if isinstance(doc, dict) else None
    return [f for f in facts if isinstance(f, dict) and {"id", "subject", "valid_from"} <= set(f)] if isinstance(facts, list) else []


def write(workspace: Path, facts: list[dict]) -> None:
    p = path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": SCHEMA, "facts": facts}, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def build_from_git(workspace: Path, until: str = "HEAD") -> list[dict]:
    return build(sig.read_history(workspace, until))


def by_subject(facts: list[dict], as_of: float) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in active(facts, as_of):
        out.setdefault(f["subject"], []).append(f)
    return out


def import_facts(workspace: Path, rows: list[dict]) -> int:
    """Offline model proposals ({subject, value, detail?, valid_from, commit?}). Stored as origin `model`; a row for a
    `max: 1` relation ends the active fact for that subject like any other new value. Never called from assemble."""
    facts, limits, n = load(workspace), max_values(), 0
    for r in rows:
        if not (isinstance(r.get("subject"), str) and isinstance(r.get("value"), str) and sig.parse_ts(str(r.get("valid_from", "")))):
            continue
        fid = _fid(r["subject"], str(r.get("commit") or r["value"]))
        if any(f["id"] == fid for f in facts):
            continue
        for old in facts:
            if limits.get(RELATION) and old["subject"] == r["subject"] and old["invalid_at"] is None and old["valid_from"] <= r["valid_from"]:
                end(old, r["valid_from"], fid)
        facts.append({"id": fid, "subject": r["subject"], "relation": RELATION, "value": r["value"][:DETAIL_MAX],
                      "detail": str(r.get("detail", ""))[:DETAIL_MAX], "valid_from": r["valid_from"], "invalid_at": None,
                      "recorded_at": r["valid_from"], "superseded_by": None, "commit": r.get("commit"), "pr": r.get("pr"), "origin": "model", "fixes": []})
        n += 1
    write(workspace, facts)
    return n


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("build", "show", "import"))
    p.add_argument("--workspace", default=".")
    p.add_argument("--path", help="show: only facts about this path")
    p.add_argument("--all", action="store_true", help="show: include ended facts")
    p.add_argument("--file", help="import: JSONL of proposed facts")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if args.action == "build":
        facts = build_from_git(ws)
        write(ws, facts)
        print(json.dumps({"status": "ok", "facts": len(facts), "active": len(active(facts, 1e12))}))
    elif args.action == "import":
        if not args.file or not Path(args.file).is_file():
            print(json.dumps({"status": "error", "error": "--file not found"}))
            return 2
        rows = [json.loads(ln) for ln in Path(args.file).read_text(encoding="utf-8").splitlines() if ln.strip()]
        print(json.dumps({"status": "ok", "imported": import_facts(ws, rows)}))
    else:
        facts = [f for f in load(ws) if (args.all or f["invalid_at"] is None) and (not args.path or f["subject"] == args.path)]
        print(json.dumps({"status": "ok", "enabled": enabled(), "facts": facts}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

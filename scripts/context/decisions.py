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
KEEP = max(1, int(os.environ.get("ADLC5_DECISION_KEEP", "1")))  # active decisions kept per file (longer history); 1 = today's behaviour
WHY_REL = Path(".agent-cache") / "context" / "decision-why.json"
WHY_MAX = 240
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
    if limits.get(RELATION):  # ADLC5_DECISION_KEEP raises the cap from the ontology's max: 1
        limits = dict(limits, **{RELATION: max(limits[RELATION], KEEP)})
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
        if not pr:
            continue
        for n in SUPERSEDES.findall(body):  # a sweep still ends what it says it replaces
            for f in by_pr.get(n, []):
                end(f, when, "pr:" + pr.group(1))
        if not c["files"] or len(c["files"]) > MAX_FILES:
            continue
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


def add_model_facts(facts: list[dict], model: list[dict], limits: dict[str, int] | None = None) -> list[dict]:
    """Add model-proposed facts (full fact dicts) to `facts`, oldest first. Under a `max: 1` relation a new fact ends the
    older active one for its subject, and is itself ended by any later fact for that subject. Used by `import` and to keep
    imported facts across `build`."""
    limits = max_values() if limits is None else limits
    have = {f["id"] for f in facts}
    for mf in sorted(model, key=lambda f: f["valid_from"]):
        if mf["id"] in have:
            continue
        mf = dict(mf, invalid_at=None, superseded_by=None)
        if limits.get(RELATION):
            keep = max(limits[RELATION], KEEP)  # same cap as `build`: a new fact pushes out only the oldest beyond it
            live = sorted((o for o in facts if o["subject"] == mf["subject"] and o["invalid_at"] is None and o["valid_from"] <= mf["valid_from"]),
                          key=lambda o: o["valid_from"])
            for old in live[: max(0, len(live) - keep + 1)]:
                end(old, mf["valid_from"], mf["id"])
            later = [f for f in facts if f["subject"] == mf["subject"] and f["valid_from"] > mf["valid_from"]]
            if later:
                nxt = min(later, key=lambda f: f["valid_from"])
                end(mf, nxt["valid_from"], nxt["id"])
        facts.append(mf)
        have.add(mf["id"])
    return facts


def load_why(workspace: Path) -> dict[str, str]:
    """Model-written reasons, keyed by commit sha (sidecar, so a rebuild from git never drops them)."""
    p = workspace / WHY_REL
    try:
        doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() and not p.is_symlink() else {}
    except (json.JSONDecodeError, OSError):
        return {}
    why = doc.get("why") if isinstance(doc, dict) else None
    return {k: v for k, v in why.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(why, dict) else {}


def write_why(workspace: Path, why: dict[str, str]) -> None:
    p = workspace / WHY_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": SCHEMA, "why": why}, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def import_why(workspace: Path, rows: list[dict]) -> int:
    """Offline model summaries of WHY a decision was made ({commit, why}). Written by a cheap-tier model (or a person) from the
    commit's own message and diff only. Stored beside the facts; `assemble` never calls a model."""
    why = load_why(workspace)
    n = 0
    for r in rows:
        if isinstance(r.get("commit"), str) and isinstance(r.get("why"), str) and r["why"].strip():
            why[r["commit"]] = " ".join(r["why"].split())[:WHY_MAX]
            n += 1
    write_why(workspace, why)
    return n


def search_text(facts: list[dict], why: dict[str, str], why_only: bool = False) -> str:
    """Words for ranking: what was decided and why, over the active facts about one file (`why_only`: the model-written reasons alone)."""
    pick = (lambda f: (why.get(f.get("commit") or ""),)) if why_only else (lambda f: (f.get("value"), f.get("detail"), why.get(f.get("commit") or "")))
    return " ".join(" ".join(x for x in pick(f) if x) for f in facts)


def import_facts(workspace: Path, rows: list[dict]) -> int:
    """Offline model proposals ({subject, value, detail?, valid_from, commit?}). Stored as origin `model`. Never called from assemble."""
    facts = load(workspace)
    new = []
    for r in rows:
        if isinstance(r.get("subject"), str) and isinstance(r.get("value"), str) and sig.parse_ts(str(r.get("valid_from", ""))):
            new.append({"id": _fid(r["subject"], str(r.get("commit") or r["value"])), "subject": r["subject"], "relation": RELATION,
                        "value": r["value"][:DETAIL_MAX], "detail": str(r.get("detail", ""))[:DETAIL_MAX], "valid_from": r["valid_from"],
                        "invalid_at": None, "recorded_at": r["valid_from"], "superseded_by": None, "commit": r.get("commit"),
                        "pr": r.get("pr"), "origin": "model", "fixes": []})
    before = len(facts)
    write(workspace, add_model_facts(facts, new))
    return len(load(workspace)) - before


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("build", "show", "import", "why"))
    p.add_argument("--workspace", default=".")
    p.add_argument("--path", help="show: only facts about this path")
    p.add_argument("--all", action="store_true", help="show: include ended facts")
    p.add_argument("--file", help="import: JSONL of proposed facts; why: JSONL of {commit, why}")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if args.action == "build":
        kept = [f for f in load(ws) if f.get("origin") == "model"]  # a rebuild keeps imported model facts
        facts = add_model_facts(build_from_git(ws), kept)
        write(ws, facts)
        print(json.dumps({"status": "ok", "facts": len(facts), "active": len(active(facts, 1e12))}))
    elif args.action == "why":
        if not args.file or not Path(args.file).is_file():
            print(json.dumps({"status": "error", "error": "--file not found"}))
            return 2
        rows = [json.loads(ln) for ln in Path(args.file).read_text(encoding="utf-8").splitlines() if ln.strip()]
        print(json.dumps({"status": "ok", "why": import_why(ws, rows)}))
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

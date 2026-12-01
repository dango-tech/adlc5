#!/usr/bin/env python3
"""Rule-built "risky file" lessons from strong signals. Versioned, fading, rollback-able. No LLM, no network.

A model may only PROPOSE lessons (`propose`); a proposal is never in force until a rule confirms it
(strong evidence on the same path during `rebuild`) or a person runs `approve`. Confidence is always
computed here from honesty weights; weak signals never create or raise a lesson.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import signals as sig  # noqa: E402

DIR_REL = Path(".agent-cache") / "context" / "lessons"
HALF_LIFE_DAYS = 90.0
MIN_CONFIDENCE = 0.2
MAX_CONFIDENCE = 0.95
PROMOTE_MIN = 0.6
APPROVED_CONFIDENCE = 0.5
EVIDENCE_CAP = 5
LESSON_KINDS = ("revert", "fix", "ci_fail", "verifier_fail", "gate_fail", "rework", "human_edit", "dismiss", "cited")
PHRASE = {"revert": "reverted", "fix": "fixed after merge", "ci_fail": "CI failed after done", "verifier_fail": "verifier failed after done",
          "gate_fail": "gate failed", "rework": "reworked", "human_edit": "edited by a human", "dismiss": "dismissed", "cited": "cited"}


def _dir(workspace: Path) -> Path:
    return workspace / DIR_REL


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else default
    except (json.JSONDecodeError, OSError):
        return default


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def confidence_of(evidence: list[dict], now: float, half_life_days: float = HALF_LIFE_DAYS, last_used: float | None = None) -> float:
    """1 - prod(1 - weight * decay) over strong and medium evidence. Weak evidence contributes nothing.
    Decay halves every `half_life_days` since the later of the evidence time and the last time the lesson was used."""
    remaining = 1.0
    for e in evidence:
        if e.get("tier") not in ("strong", "medium"):
            continue
        ts = sig.parse_ts(e.get("ts", ""))
        if ts is None or ts > now:
            continue  # evidence from the future is never counted
        anchor = max(ts, last_used) if last_used and last_used <= now else ts
        decay = 0.5 ** (((now - anchor) / 86400) / half_life_days) if half_life_days > 0 else 1.0
        remaining *= 1 - min(1.0, float(e.get("weight", 0))) * decay
    return round(min(MAX_CONFIDENCE, 1 - remaining), 3)


def _line(e: dict) -> str:
    day = e["ts"][:10]
    what = (e.get("subject") or e.get("note") or "").strip()
    sha = f" ({e['commit'][:7]})" if e.get("commit") else ""
    return f"{PHRASE.get(e['kind'], e['kind'])} {day}: {what}{sha}".strip()[:200]


def build_lessons(signals: list[dict], now: float) -> list[dict]:
    """One lesson per path that has at least one strong signal on or before `now`."""
    by_path: dict[str, list[dict]] = {}
    for s in signals:
        ts = sig.parse_ts(s.get("ts", ""))
        if s.get("kind") in LESSON_KINDS and s.get("tier") in ("strong", "medium") and ts is not None and ts <= now:
            by_path.setdefault(s["path"], []).append(s)
    out = []
    for path, group in sorted(by_path.items()):
        if not any(sig.is_strong(s) for s in group):
            continue
        group.sort(key=lambda s: (s["ts"], s["id"]), reverse=True)
        evidence = [{k: s[k] for k in ("kind", "tier", "weight", "ts", "commit", "subject", "note") if k in s} for s in group]
        out.append({"id": "ls-" + hashlib.sha1(path.encode()).hexdigest()[:10], "path": path, "kind": "risky_file",
                    "status": "in_force", "origin": "rules", "evidence": evidence[:EVIDENCE_CAP * 2],
                    "summary": [_line(e) for e in evidence[:3]],
                    "commits": [e["commit"] for e in evidence if e.get("commit")][:EVIDENCE_CAP]})
    return out


# --- store ------------------------------------------------------------------------------------------------------

def _index(workspace: Path) -> dict:
    return _read(_dir(workspace) / "index.json", {"current": None, "versions": []})


def _usage(workspace: Path) -> dict[str, float]:
    return _read(_dir(workspace) / "usage.json", {})


def mark_used(workspace: Path, paths: list[str], now: float | None = None) -> None:
    """Record that lessons were surfaced; used lessons fade more slowly than unused ones."""
    usage = _usage(workspace)
    for p in paths:
        usage[p] = now if now is not None else time.time()
    _write(_dir(workspace) / "usage.json", usage)


def _commit_version(workspace: Path, lessons: list[dict], params: dict, n_signals: int) -> str:
    idx = _index(workspace)
    num = max([int(v["id"][1:]) for v in idx["versions"]] + [0]) + 1
    vid = f"v{num:04d}"
    _write(_dir(workspace) / f"{vid}.json", {"version": vid, "params": params, "lessons": lessons})
    idx["versions"].append({"id": vid, "created": sig.iso(params["now"]), "signals": n_signals, "lessons": len(lessons)})
    idx["current"] = vid
    _write(_dir(workspace) / "index.json", idx)
    return vid


def _approved(workspace: Path) -> list[dict]:
    return _read(_dir(workspace) / "approved.json", [])


def _proposals(workspace: Path) -> list[dict]:
    return _read(_dir(workspace) / "proposed.json", [])


def rebuild(workspace: Path, now: float | None = None, half_life_days: float = HALF_LIFE_DAYS,
            signals: list[dict] | None = None) -> dict:
    now = time.time() if now is None else now
    signals = sig.load_store(workspace) if signals is None else signals
    lessons = build_lessons(signals, now)
    used = _usage(workspace)
    for les in lessons:
        les["confidence"] = confidence_of(les["evidence"], now, half_life_days, used.get(les["path"]))
    lessons = [les for les in lessons if les["confidence"] >= MIN_CONFIDENCE]
    by_path = {les["path"]: les for les in lessons}
    promoted = 0
    proposals = _proposals(workspace)
    for prop in proposals:  # rule promotion: a model's candidate is confirmed only by independent strong evidence
        les = by_path.get(prop["path"])
        if prop["status"] == "proposed" and les and les["confidence"] >= PROMOTE_MIN:
            prop["status"] = "promoted"
            les.setdefault("notes", []).append(prop["text"])
            promoted += 1
    if proposals:
        _write(_dir(workspace) / "proposed.json", proposals)
    for appr in _approved(workspace):
        les = by_path.get(appr["path"])
        if les:
            les.setdefault("notes", []).append(appr["text"])
        else:
            lessons.append(dict(appr))
    lessons.sort(key=lambda les: les["path"])
    params = {"now": now, "half_life_days": half_life_days}
    vid = _commit_version(workspace, lessons, params, len(signals))
    return {"status": "ok", "version": vid, "lessons": len(lessons), "promoted_proposals": promoted}


def load_current(workspace: Path, now: float | None = None) -> list[dict]:
    """In-force lessons with confidence recomputed at `now` (fade). Proposed lessons are never returned."""
    idx = _index(workspace)
    if not idx.get("current"):
        return []
    data = _read(_dir(workspace) / f"{idx['current']}.json", {})
    now = time.time() if now is None else now
    half = float(data.get("params", {}).get("half_life_days", HALF_LIFE_DAYS))
    used = _usage(workspace)
    out = []
    for les in data.get("lessons", []):
        if les.get("status") not in ("in_force", "approved"):
            continue
        les = dict(les)
        if les.get("origin") == "rules":
            les["confidence"] = confidence_of(les["evidence"], now, half, used.get(les["path"]))
        if les["confidence"] >= MIN_CONFIDENCE:
            out.append(les)
    return out


def rollback(workspace: Path) -> dict:
    idx = _index(workspace)
    ids = [v["id"] for v in idx["versions"]]
    if idx.get("current") not in ids or ids.index(idx["current"]) == 0:
        return {"status": "error", "error": "no previous version to roll back to"}
    idx["rolled_back_from"] = idx["current"]
    idx["current"] = ids[ids.index(idx["current"]) - 1]
    _write(_dir(workspace) / "index.json", idx)
    return {"status": "ok", "version": idx["current"], "rolled_back_from": idx["rolled_back_from"]}


def propose(workspace: Path, path: Path, now: float | None = None) -> dict:
    """Accept candidate lessons from a model as proposals only. Confidence and status in the input are ignored."""
    now = time.time() if now is None else now
    existing = _proposals(workspace)
    ids = {p["id"] for p in existing}
    added, errors = 0, []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            rel, text = str(rec.get("path", "")), " ".join(str(rec.get("text", "")).split())
            if not rel or not sig.keep_path(rel) or not text:
                raise ValueError("needs a workspace-relative path and text")
            pid = "pr-" + hashlib.sha1(f"{rel}|{text}".encode()).hexdigest()[:10]
            if pid not in ids:
                existing.append({"id": pid, "path": rel, "text": text[:240], "origin": "model", "status": "proposed",
                                 "confidence": None, "proposed_at": sig.iso(now)})
                ids.add(pid)
                added += 1
        except (ValueError, AttributeError) as exc:
            errors.append(f"line {n}: {exc}")
    _write(_dir(workspace) / "proposed.json", existing)
    return {"status": "ok", "proposed": added, "errors": errors, "in_force": 0}


def approve(workspace: Path, proposal_id: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    proposals = _proposals(workspace)
    prop = next((p for p in proposals if p["id"] == proposal_id), None)
    if prop is None or prop["status"] == "rejected":
        return {"status": "error", "error": f"proposal not found or rejected: {proposal_id}"}
    prop["status"] = "approved"
    approved = _approved(workspace)
    approved.append({"id": "ls-" + prop["id"][3:], "path": prop["path"], "kind": "risky_file", "status": "approved",
                     "origin": "human-approved", "confidence": APPROVED_CONFIDENCE, "evidence": [], "commits": [],
                     "summary": [prop["text"]], "text": prop["text"]})
    _write(_dir(workspace) / "approved.json", approved)
    _write(_dir(workspace) / "proposed.json", proposals)
    result = rebuild(workspace, now=now, half_life_days=_half_life(workspace))
    return {**result, "approved": proposal_id}


def reject(workspace: Path, proposal_id: str) -> dict:
    proposals = _proposals(workspace)
    prop = next((p for p in proposals if p["id"] == proposal_id), None)
    if prop is None:
        return {"status": "error", "error": f"proposal not found: {proposal_id}"}
    prop["status"] = "rejected"
    _write(_dir(workspace) / "proposed.json", proposals)
    return {"status": "ok", "rejected": proposal_id}


def _half_life(workspace: Path) -> float:
    idx = _index(workspace)
    data = _read(_dir(workspace) / f"{idx['current']}.json", {}) if idx.get("current") else {}
    return float(data.get("params", {}).get("half_life_days", HALF_LIFE_DAYS))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    for name in ("rebuild", "list", "rollback", "propose", "approve", "reject", "proposals"):
        s = sub.add_parser(name)
        s.add_argument("--workspace", default=".")
        if name == "rebuild":
            s.add_argument("--half-life-days", type=float, default=HALF_LIFE_DAYS)
            s.add_argument("--as-of", type=float, help="epoch seconds (default: now)")
        if name == "propose":
            s.add_argument("--import", dest="imports", required=True, metavar="PATH", help="candidate lessons JSONL: {path, text}")
        if name in ("approve", "reject"):
            s.add_argument("--id", required=True)
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if args.action == "rebuild":
        out = rebuild(ws, args.as_of, args.half_life_days)
    elif args.action == "list":
        cur = load_current(ws)
        out = {"status": "ok", "version": _index(ws).get("current"), "lessons": cur}
    elif args.action == "proposals":
        out = {"status": "ok", "proposals": _proposals(ws)}
    elif args.action == "rollback":
        out = rollback(ws)
    elif args.action == "propose":
        if not Path(args.imports).is_file():
            out = {"status": "error", "error": "import file not found"}
        else:
            out = propose(ws, Path(args.imports))
    elif args.action == "approve":
        out = approve(ws, args.id)
    else:
        out = reject(ws, args.id)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())

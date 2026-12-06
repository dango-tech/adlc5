#!/usr/bin/env python3
"""Harvest honest usefulness signals (git history, telemetry, imports) into a local store. No LLM, no network.

Honesty tiers (weights are computed by rule here; an emitter can never set or raise them):
  strong  revert of a change within 14 days, a fix commit, CI/verifier failure after the agent said done
  medium  human edit, dismiss with a reason, context item cited in a merged diff, other reverts
  weak    agent reply "fixed/accepted" (never raises confidence on its own)
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import itertools
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.state_v2 import validate_against_schema  # noqa: E402

SCHEMA_PATH = ROOT / "core" / "context-signal.schema.json"
STORE_REL = Path(".agent-cache") / "context" / "signals.jsonl"
REVERT_WINDOW_DAYS = 14
FIX_MAX_FILES = 25
COCHANGE_MIN_FILES, COCHANGE_MAX_FILES, COCHANGE_MIN_COUNT = 2, 15, 2
TIER_ORDER = {"weak": 0, "medium": 1, "strong": 2}
TIER_BASE = {"strong": 1.0, "medium": 0.5, "weak": 0.1}
KIND_FACTOR = {"revert": 1.0, "fix": 0.8, "ci_fail": 0.9, "verifier_fail": 0.9, "gate_fail": 0.7, "rework": 0.6,
               "human_edit": 1.0, "dismiss": 1.0, "cited": 0.8, "agent_accept": 1.0, "cochange": 1.0}
DEFAULT_TIER = {"revert": "strong", "fix": "strong", "ci_fail": "strong", "verifier_fail": "strong", "gate_fail": "medium",
                "rework": "medium", "human_edit": "medium", "dismiss": "medium", "cited": "medium",
                "agent_accept": "weak", "cochange": "weak"}
IMPORT_KINDS = ("revert", "fix", "ci_fail", "verifier_fail", "human_edit", "dismiss", "cited", "agent_accept")
POST_BUILD_PHASES = ("implement-2", "implement-3", "verify", "pr-")
VERIFIER_SCRIPTS = ("verify-story", "assure", "run-tests", "check-gates")
FIX_SUBJECT = re.compile(r"^\s*(fix(es|ed)?|bug(fix)?|hotfix)\b|\bregress", re.I)
REVERTS_SHA = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)
REVERT_QUOTED = re.compile(r'^Revert "(.+)"')
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum", "Gemfile.lock", "uv.lock"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".woff", ".woff2", ".ttf", ".mp4",
                   ".webp", ".svg", ".tgz", ".jar", ".class", ".pyc"}
GENERATED_PREFIXES = ("docs/benchmarks/context-eval/", "node_modules/", "dist/", ".agent-cache/")
_SCHEMA: dict | None = None


def keep_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name not in LOCKFILES and Path(path).suffix.lower() not in BINARY_SUFFIXES
            and not path.endswith(".min.js") and not path.startswith(GENERATED_PREFIXES)
            and not path.startswith("/") and ".." not in path.split("/"))


def iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str) -> float | None:
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def weight_for(kind: str, tier: str) -> float:
    return round(TIER_BASE[tier] * KIND_FACTOR.get(kind, 1.0), 3)


def make_signal(kind: str, path: str, tier: str, source: str, ts: str, **fields: Any) -> dict:
    sig: dict[str, Any] = {"kind": kind, "path": path, "tier": tier, "weight": weight_for(kind, tier), "source": source, "ts": ts}
    for key in ("commit", "subject", "related", "count", "lines", "stage", "feature", "note"):
        if fields.get(key) not in (None, ""):
            sig[key] = fields[key]
    if "subject" in sig:
        sig["subject"] = " ".join(sig["subject"].split())[:200]
    if "note" in sig:
        sig["note"] = " ".join(str(sig["note"]).split())[:240]
    key = "|".join(str(sig.get(k, "")) for k in ("kind", "path", "commit", "related", "ts", "source"))
    sig["id"] = "sg-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return sig


def validate(signal: dict) -> list[str]:
    global _SCHEMA
    if _SCHEMA is None:
        _SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return validate_against_schema(signal, _SCHEMA)


def is_strong(signal: dict) -> bool:
    return signal.get("tier") == "strong" and signal.get("kind") in ("revert", "fix", "ci_fail", "verifier_fail")


# --- git history -----------------------------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def read_history(repo: Path, until: str = "HEAD") -> list[dict]:
    """Commits reachable from `until`, newest first, with their changed paths. Nothing newer than `until` is read."""
    rec = "\x1e"
    raw = _git(repo, "log", until, "--no-renames", "--name-only", f"--format={rec}%H\x1f%ct\x1f%s\x1f%b\x1f")
    commits = []
    for chunk in raw.split(rec):
        if not chunk.strip():
            continue
        head, _, names = chunk.partition("\x1f\n")
        parts = head.split("\x1f")
        if len(parts) < 4:
            continue
        sha, ct, subject, body = parts[0], parts[1], parts[2], parts[3]
        files = sorted({n for n in names.splitlines() if n.strip() and keep_path(n)})
        commits.append({"sha": sha, "ts": int(ct), "subject": subject.strip(), "body": body, "files": files})
    return commits


def _line_ranges(repo: Path, sha: str) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    current = None
    for line in _git(repo, "show", "-U0", "--no-renames", "--format=", sha).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@") and current:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if not m:
                continue
            a, b = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            c, d = int(m.group(3)), int(m.group(4) if m.group(4) is not None else 1)
            lo, hi = (a, a + b - 1) if b > 0 else (c, c + max(d, 1) - 1)
            cur = out.setdefault(current, [lo, hi])
            cur[0], cur[1] = min(cur[0], lo), max(cur[1], hi)
    return out


def harvest_git(repo: Path, until: str = "HEAD") -> list[dict]:
    commits = read_history(repo, until)
    by_sha = {c["sha"]: c for c in commits}
    by_subject: dict[str, dict] = {}
    for c in reversed(commits):  # oldest first, so the latest commit with a subject wins
        by_subject[c["subject"]] = c
    signals: list[dict] = []
    pair_counts: dict[tuple[str, str], list] = {}
    for c in commits:
        files, when = c["files"], iso(c["ts"])
        is_revert = c["subject"].startswith('Revert "') or bool(REVERTS_SHA.search(c["body"]))
        if is_revert:
            target = None
            m = REVERTS_SHA.search(c["body"])
            if m:
                target = next((v for k, v in by_sha.items() if k.startswith(m.group(1).lower())), None)
            if target is None:
                q = REVERT_QUOTED.match(c["subject"])
                target = by_subject.get(q.group(1)) if q else None
            within = target is not None and 0 <= c["ts"] - target["ts"] <= REVERT_WINDOW_DAYS * 86400
            subject = target["subject"] if target else (REVERT_QUOTED.match(c["subject"]) or [None, c["subject"]])[1]
            for path in files[:FIX_MAX_FILES]:
                signals.append(make_signal("revert", path, "strong" if within else "medium", "git", when,
                                           commit=c["sha"], subject=subject,
                                           note=f"reverts {target['sha'][:12]}" if target else "revert of a change outside the history"))
        elif FIX_SUBJECT.search(c["subject"]) and 0 < len(files) <= FIX_MAX_FILES:
            ranges = _line_ranges(repo, c["sha"])
            for path in files:
                signals.append(make_signal("fix", path, "strong", "git", when, commit=c["sha"], subject=c["subject"],
                                           lines=ranges.get(path)))
        if COCHANGE_MIN_FILES <= len(files) <= COCHANGE_MAX_FILES and not is_revert:
            for a, b in itertools.combinations(files, 2):
                slot = pair_counts.setdefault((a, b), [0, c["ts"], c["sha"]])
                slot[0] += 1
                if c["ts"] > slot[1]:
                    slot[1], slot[2] = c["ts"], c["sha"]
    for (a, b), (count, ts, sha) in sorted(pair_counts.items()):
        if count >= COCHANGE_MIN_COUNT:
            sig = make_signal("cochange", a, "weak", "git", iso(ts), commit=sha, related=b, count=count)
            sig["weight"] = round(TIER_BASE["weak"] * min(1.0, count / 10), 3)
            signals.append(sig)
    return signals


# --- telemetry ---------------------------------------------------------------------------------------------------

def _event_paths(details: Any) -> list[str]:
    if not isinstance(details, dict):
        return []
    found: list[str] = []
    for key in ("files", "paths"):
        if isinstance(details.get(key), list):
            found += [p for p in details[key] if isinstance(p, str)]
    for key in ("path", "file"):
        if isinstance(details.get(key), str):
            found.append(details[key])
    return sorted({p.lstrip("./") for p in found if keep_path(p.lstrip("./"))})


def harvest_telemetry(workspace: Path) -> tuple[list[dict], int]:
    """Verifier/gate failures and rework events that name files. Events without a file path are counted and skipped."""
    signals: list[dict] = []
    skipped = 0
    for events in sorted((workspace / ".adlc5").glob("*/telemetry/events.jsonl")) if (workspace / ".adlc5").is_dir() else []:
        if events.is_symlink():
            continue
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            name, status, outcome = str(ev.get("event", "")), str(ev.get("status", "")), str(ev.get("outcome", ""))
            script = str(ev.get("script", ""))
            phase = str(ev.get("phase") or "")
            rework = outcome == "rework" or "rework" in name
            failed = status in ("fail", "failed", "blocked") and name in ("script.end", "gate_fail")
            if not (rework or failed):
                continue
            paths = _event_paths(ev.get("details"))
            if not paths:
                skipped += 1
                continue
            if rework:
                kind, tier = "rework", "medium"
            else:
                kind = "verifier_fail" if any(script.startswith(v) for v in VERIFIER_SCRIPTS) else "gate_fail"
                tier = "strong" if phase.startswith(POST_BUILD_PHASES) else "medium"
            when = str(ev.get("ts") or "")
            if parse_ts(when) is None:
                continue
            for path in paths:
                signals.append(make_signal(kind, path, tier, "telemetry", when, feature=ev.get("feature") or events.parent.parent.name,
                                           note=f"{script} {name} {status} {phase}".strip()))
    return signals, skipped


# --- external import -------------------------------------------------------------------------------------------

def import_signals(path: Path) -> tuple[list[dict], list[str]]:
    """JSONL from external emitters (for example pr-bot outcomes). One object per line:
    {"kind": ..., "path": ..., "ts": ISO8601, "tier"?: lower-only, "commit"?, "subject"?, "note"?, "reason"? (dismiss)}.
    Weight and tier are decided here; an emitter may lower a tier but never raise it."""
    good, errors = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            if not isinstance(rec, dict):
                raise ValueError("not an object")
            kind, rel = rec.get("kind"), str(rec.get("path", ""))
            if kind not in IMPORT_KINDS:
                raise ValueError(f"kind must be one of {', '.join(IMPORT_KINDS)}")
            if not keep_path(rel) or not rel:
                raise ValueError("path must be a workspace-relative path")
            if parse_ts(str(rec.get("ts", ""))) is None:
                raise ValueError("ts must be ISO8601")
            tier = DEFAULT_TIER[kind]
            if kind == "dismiss" and not str(rec.get("reason", "")).strip():
                tier = "weak"  # a dismiss without a reason is not evidence
            asked = rec.get("tier")
            if asked in TIER_ORDER and TIER_ORDER[asked] < TIER_ORDER[tier]:
                tier = asked
            sig = make_signal(kind, rel, tier, "import", str(rec["ts"]), commit=rec.get("commit"), subject=rec.get("subject"),
                              stage=rec.get("stage"), feature=rec.get("feature"), note=rec.get("reason") or rec.get("note"))
            problems = validate(sig)
            if problems:
                raise ValueError("; ".join(problems))
            good.append(sig)
        except ValueError as exc:
            errors.append(f"line {n}: {exc}")
    return good, errors


# --- store -----------------------------------------------------------------------------------------------------

def store_path(workspace: Path) -> Path:
    return workspace / STORE_REL


def load_store(workspace: Path) -> list[dict]:
    path = store_path(workspace)
    if not path.is_file() or path.is_symlink():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def write_store(workspace: Path, signals: Iterable[dict]) -> int:
    unique = {s["id"]: s for s in signals if "id" in s}
    ordered = sorted(unique.values(), key=lambda s: (s.get("ts", ""), s["id"]))
    path = store_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(s, sort_keys=True, ensure_ascii=False) + "\n" for s in ordered), encoding="utf-8")
    return len(ordered)


def add_cache_ignore(workspace: Path) -> None:
    gitignore = workspace / ".gitignore"
    current = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    if any(line.strip() == ".agent-cache/" for line in current.splitlines()):
        return
    sep = "" if not current or current.endswith("\n") else "\n"
    gitignore.write_text(current + sep + "\n# ADLC5 generated repository intelligence\n.agent-cache/\n", encoding="utf-8")


def load_cochange(workspace: Path) -> dict[str, list[tuple[str, int]]]:
    """path -> [(partner, count)] (symmetric), strongest first."""
    out: dict[str, dict[str, int]] = {}
    for s in load_store(workspace):
        if s.get("kind") == "cochange" and s.get("related") and s.get("count"):
            out.setdefault(s["path"], {})[s["related"]] = int(s["count"])
            out.setdefault(s["related"], {})[s["path"]] = int(s["count"])
    return {p: sorted(v.items(), key=lambda kv: (-kv[1], kv[0])) for p, v in out.items()}


def load_strong_links(workspace: Path) -> dict[str, list[tuple[str, int]]]:
    """path -> [(partner, shared strong commits)], strongest first. Two files are linked when the same fix or revert
    commit touched both, so a file that once broke pulls in the files that were repaired with it."""
    by_commit: dict[str, set[str]] = {}
    for s in load_store(workspace):
        if is_strong(s) and s.get("commit"):
            by_commit.setdefault(s["commit"], set()).add(s["path"])
    out: dict[str, dict[str, int]] = {}
    for paths in by_commit.values():
        for a in paths:
            for b in paths:
                if a != b:
                    out.setdefault(a, {})[b] = out.get(a, {}).get(b, 0) + 1
    return {p: sorted(v.items(), key=lambda kv: (-kv[1], kv[0])) for p, v in out.items()}


def load_strong_paths(workspace: Path) -> dict[str, int]:
    """path -> number of distinct strong events (fix, revert, failure) that touched it. A strong signal with no commit
    (a verifier failure) counts once per signal, so it raises rank too."""
    events: dict[str, set[str]] = {}
    for s in load_store(workspace):
        if is_strong(s):
            events.setdefault(s["path"], set()).add(s.get("commit") or s["id"])
    return {p: len(c) for p, c in events.items()}


def harvest(workspace: Path, until: str = "HEAD", telemetry: bool = True, imports: list[Path] | None = None,
            write: bool = True) -> dict:
    """Rebuild git and telemetry signals; imported signals already in the store are kept."""
    kept = [s for s in load_store(workspace) if s.get("source") == "import"]
    fresh: list[dict] = []
    git_error = None
    if (workspace / ".git").exists():
        try:
            fresh += harvest_git(workspace, until)
        except RuntimeError as exc:
            git_error = str(exc)
    skipped = 0
    if telemetry:
        tele, skipped = harvest_telemetry(workspace)
        fresh += tele
    import_errors: list[str] = []
    imported: list[dict] = []
    for p in imports or []:
        sigs, errs = import_signals(p)
        imported += sigs
        import_errors += [f"{p.name}: {e}" for e in errs]
    allsig = kept + fresh + imported
    count = write_store(workspace, allsig) if write else len(allsig)
    if write:
        add_cache_ignore(workspace)
    by_tier: dict[str, int] = {}
    for s in {s["id"]: s for s in allsig}.values():
        by_tier[s["tier"]] = by_tier.get(s["tier"], 0) + 1
    return {"status": "ok" if git_error is None else "partial", "signals": count, "by_tier": dict(sorted(by_tier.items())),
            "imported": len(imported), "import_errors": import_errors, "telemetry_skipped_no_path": skipped,
            "store": STORE_REL.as_posix(), **({"git_error": git_error} if git_error else {})}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    h = sub.add_parser("harvest", help="rebuild git and telemetry signals; optionally import external JSONL")
    h.add_argument("--workspace", default=".")
    h.add_argument("--until", default="HEAD", help="only read history reachable from this revision")
    h.add_argument("--no-telemetry", action="store_true")
    h.add_argument("--import", dest="imports", action="append", default=[], metavar="PATH", help="external signal JSONL (repeatable)")
    ls = sub.add_parser("list", help="print stored signals")
    ls.add_argument("--workspace", default=".")
    ls.add_argument("--kind")
    ls.add_argument("--tier", choices=tuple(TIER_ORDER))
    ls.add_argument("--path")
    ls.add_argument("--limit", type=int, default=50)
    args = p.parse_args(argv)
    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if args.action == "harvest":
        imports = [Path(i) for i in args.imports]
        missing = [str(i) for i in imports if not i.is_file()]
        if missing:
            print(json.dumps({"status": "error", "error": f"import file not found: {missing[0]}"}))
            return 2
        print(json.dumps(harvest(workspace, args.until, not args.no_telemetry, imports), indent=2))
        return 0
    rows = [s for s in load_store(workspace) if (not args.kind or s.get("kind") == args.kind)
            and (not args.tier or s.get("tier") == args.tier) and (not args.path or args.path in (s.get("path"), s.get("related")))]
    rows.sort(key=lambda s: s.get("ts", ""), reverse=True)
    print(json.dumps({"status": "ok", "total": len(rows), "signals": rows[: max(1, args.limit)]}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

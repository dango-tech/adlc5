#!/usr/bin/env python3
"""Replay a golden set and score context bundles per strategy (baseline vs assembler)."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import lessons as lessons_mod, profiles, signals as signals_mod  # noqa: E402
from context.items import item_id  # noqa: E402
from lib.personas_load import path_matches_pattern  # noqa: E402

SCHEMA_VERSION = "1.0"
DEFAULT_CASES = ROOT / "dogfood" / "context-golden" / "cases.json"
DEFAULT_OUT = ROOT / "docs" / "benchmarks" / "context-eval"
DEFAULT_REPORT = ROOT / "docs" / "context-eval.md"
MAX_TRUTH_FILES = 40
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum", "Gemfile.lock", "uv.lock"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".woff", ".woff2", ".ttf", ".mp4",
                   ".webp", ".svg", ".tgz", ".jar", ".class", ".pyc"}
GENERATED_PREFIXES = ("docs/benchmarks/context-eval/", "node_modules/", "dist/", ".agent-cache/")
TRAILER = re.compile(r"^(co-authored-by|signed-off-by|claude-session|generated with)\b", re.I)
PR_SUBJECT = re.compile(r"\(#\d+\)")
BASELINE_DEFINITION = (
    "baseline = the always-read constitution with no ranking: AGENTS.md, CLAUDE.md, README.md and every file under "
    ".agents/ that exists in the snapshot (core/guides/repository-context.md, Retrieval order step 1). Repo-history cases "
    "have no feature state, so no INDEX/handoff files exist. Whole files are counted at bytes/4 tokens."
)


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def keep_truth(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name not in LOCKFILES and Path(path).suffix.lower() not in BINARY_SUFFIXES
            and not path.endswith(".min.js") and not path.startswith(GENERATED_PREFIXES))


def clean_task(subject: str, body: str) -> str:
    lines = [ln for ln in body.splitlines() if not TRAILER.match(ln.strip())]
    return (subject.strip() + "\n\n" + "\n".join(lines).strip()).strip()


def build_cases(repo: Path, limit: int = 30) -> list[dict]:
    sep, rec = "\x1f", "\x1e"
    raw = git(repo, "log", "-n", str(limit * 6), f"--format=%H{sep}%P{sep}%s{sep}%b{rec}")
    cases: list[dict] = []
    for record in raw.split(rec):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, subject, body = (record.split(sep) + ["", "", "", ""])[:4]
        parent = parents.split()[:1]
        if not parent or not PR_SUBJECT.search(subject):
            continue
        if subprocess.run(["git", "cat-file", "-e", parent[0] + "^{commit}"], cwd=repo, capture_output=True).returncode != 0:
            continue  # shallow boundary: the snapshot cannot be rebuilt
        status = git(repo, "diff-tree", "--no-commit-id", "--name-status", "-r", "-M", parent[0], sha)
        truth, added = [], []
        for line in status.splitlines():
            cols = line.split("\t")
            code, files = cols[0][0], cols[1:]
            if code == "A":
                added += [f for f in files if keep_truth(f)]
            elif code == "R":
                truth.append(files[0]) if keep_truth(files[0]) else None
                added += [f for f in files[1:] if keep_truth(f)]
            elif code == "C":
                added += [f for f in files[1:] if keep_truth(f)]
            else:
                truth += [f for f in files if keep_truth(f)]
        truth, added = sorted(set(truth)), sorted(set(added))
        if not truth or len(truth) > MAX_TRUTH_FILES:
            continue
        cases.append({"id": f"c-{sha[:8]}", "commit": sha, "parent": parent[0], "subject": subject.strip(),
                      "task": clean_task(subject, body), "truth": truth, "added": added})
        if len(cases) >= limit:
            break
    return cases


def cases_document(repo: Path, limit: int) -> dict:
    return {"schema_version": SCHEMA_VERSION,
            "description": "Golden set from merged PR commits; truth = files modified/deleted/renamed-from that existed at the parent commit. Files created by the commit are listed under `added` and excluded from metrics (they cannot exist in a snapshot).",
            "filters": {"subject": "contains (#NN)", "max_truth_files": MAX_TRUTH_FILES,
                        "excluded": ["lockfiles", "binary and svg assets", "generated benchmark output"]},
            "cases": build_cases(repo, limit)}


def digest(cases: list[dict]) -> str:
    return hashlib.sha256(json.dumps([[c["id"], c["truth"]] for c in cases], sort_keys=True).encode()).hexdigest()[:12]


def extract_snapshot(repo: Path, commit: str, dest: Path) -> None:
    proc = subprocess.Popen(["git", "archive", "--format=tar", commit], cwd=repo, stdout=subprocess.PIPE)
    with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
        try:
            tar.extractall(dest, filter="data")
        except TypeError:  # Python < 3.12
            tar.extractall(dest)
    if proc.wait() != 0:
        raise RuntimeError(f"git archive {commit} failed")


def baseline_items(snapshot: Path) -> list[dict]:
    rels = [r for r in ("AGENTS.md", "CLAUDE.md", "README.md") if (snapshot / r).is_file()]
    agents = snapshot / ".agents"
    if agents.is_dir() and not agents.is_symlink():
        rels += sorted(p.relative_to(snapshot).as_posix() for p in agents.rglob("*")
                       if p.is_file() and not p.is_symlink() and p.suffix.lower() in {".md", ".yaml", ".yml", ".json"})
    return [{"id": item_id(r, None, None), "path": r, "tokens": max(1, (snapshot / r).stat().st_size // 4), "why": "always-read constitution"} for r in rels]


def assembler_items(snapshot: Path, task: str, stage: str, disable: str = "", as_of: float | None = None) -> list[dict]:
    cmd = [sys.executable, str(ROOT / "scripts" / "adlc5"), "context", "assemble", "--stage", stage,
           f"--task={task[:20000]}", "--workspace", str(snapshot), "--format", "json"]
    if disable:
        cmd += ["--disable", disable]
    if as_of is not None:
        cmd += ["--as-of", str(as_of)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"assemble failed: {proc.stdout[-300:]} {proc.stderr[-300:]}")
    return json.loads(proc.stdout)["items"]


def snapshot_signals(repo: Path, parent: str) -> list[dict]:
    """Signals from history up to and including `parent` only. Enforced: every cited commit must be an ancestor of
    (or equal to) the parent and no signal may be dated after it. The case commit and anything later are never read."""
    found = signals_mod.harvest_git(repo, parent)
    allowed = set(git(repo, "rev-list", parent).split())
    cutoff = int(git(repo, "show", "-s", "--format=%ct", parent).strip())
    for sg in found:
        ts = signals_mod.parse_ts(sg["ts"])
        if sg.get("commit") not in allowed or ts is None or ts > cutoff:
            raise RuntimeError(f"future leakage: signal {sg['id']} cites {sg.get('commit')} dated {sg['ts']} after snapshot {parent[:8]}")
    return found


def lesson_recall(truth: list[str], found: list[dict], items: list[dict]) -> tuple[float | None, int]:
    """Of strong signals (reverts, fixes, failures) recorded before the snapshot that touch the truth files, the share
    surfaced in the bundle as lesson items citing that commit. (None, 0) when the case has no such signal."""
    truth_set = set(truth)
    strong = {(s["path"], s["commit"]) for s in found if signals_mod.is_strong(s) and s["path"] in truth_set and s.get("commit")}
    if not strong:
        return None, 0
    surfaced = {(i["path"], c) for i in items if i.get("source") == "lessons" for c in i.get("commits", [])}
    return round(len(strong & surfaced) / len(strong), 4), len(strong)


def valid_citation(snapshot: Path, item: dict) -> bool:
    path = item.get("path")
    if not isinstance(path, str) or not path or not item.get("why") or not item.get("id"):
        return False
    target = snapshot / path
    if not target.is_file():
        return False
    lines = item.get("lines")
    if lines is None:
        return True
    try:
        count = len(target.read_text(encoding="utf-8").splitlines())
    except (UnicodeDecodeError, OSError):
        return False
    return len(lines) == 2 and 1 <= lines[0] <= lines[1] <= count


def scope_leak(snapshot: Path, item: dict, persona: str, registry: dict) -> bool:
    path = str(item.get("path", ""))
    if path.startswith("/") or ".." in path.split("/"):
        return True
    try:
        (snapshot / path).resolve().relative_to(snapshot.resolve())
    except ValueError:
        return True
    deny = ((registry.get("personas") or {}).get(persona) or {}).get("memory_deny") or []
    return any(d.startswith(".") and path_matches_pattern(path, d) for d in deny)


def score_case(truth: list[str], items: list[dict], snapshot: Path, persona: str, registry: dict,
               found: list[dict] | None = None) -> dict:
    truth_set = set(truth)
    paths = {i["path"] for i in items}
    total = sum(i["tokens"] for i in items)
    waste = sum(i["tokens"] for i in items if i["path"] not in truth_set)
    hit = len(paths & truth_set) / len(truth_set) if truth_set else 0.0
    recall, n_strong = lesson_recall(truth, found, items) if found is not None else (None, 0)
    return {
        "hit_rate": round(hit, 4),
        "precision": round(len(paths & truth_set) / len(paths), 4) if paths else 0.0,
        "waste_rate": round(waste / total, 4) if total else 0.0,
        "tokens": total,
        "items": len(items),
        "files": len(paths),
        "citation_rate": round(sum(valid_citation(snapshot, i) for i in items) / len(items), 4) if items else 1.0,
        "scope_leaks": sum(scope_leak(snapshot, i, persona, registry) for i in items),
        "lesson_recall": recall,
        "strong_signals": n_strong,
        "truth_files": len(truth_set),
        "hit_files": sorted(paths & truth_set),
    }


def aggregate(rows: list[dict]) -> dict:
    def stat(key: str, nd: int = 4) -> dict:
        vals = [r[key] for r in rows]
        return {"mean": round(statistics.fmean(vals), nd), "median": round(statistics.median(vals), nd)} if vals else {"mean": None, "median": None}

    recalls = [r["lesson_recall"] for r in rows if r.get("lesson_recall") is not None]
    return {"n": len(rows), "hit_rate": stat("hit_rate"), "precision": stat("precision"), "waste_rate": stat("waste_rate"),
            "tokens": stat("tokens", 1), "citation_rate": stat("citation_rate"), "wall_ms": stat("wall_ms", 1),
            "scope_leaks": sum(r["scope_leaks"] for r in rows),
            "lesson_recall": round(statistics.fmean(recalls), 4) if recalls else None,
            "lesson_cases": len(recalls)}


def run(cases: list[dict], repo: Path, strategy: str, stage: str) -> list[dict]:
    registry = profiles.load_registry()
    persona = profiles.persona_for(stage, None, registry)
    rows = []
    for case in cases:
        case_repo = Path(case["repo"]) if case.get("repo") else repo
        with tempfile.TemporaryDirectory(prefix="adlc5-ctx-eval-") as tmp:
            snapshot = Path(tmp)
            extract_snapshot(case_repo, case["parent"], snapshot)
            start = time.perf_counter()
            found, as_of = None, None
            if strategy == "baseline":
                items = baseline_items(snapshot)
            elif strategy == "assembler-p0":
                items = assembler_items(snapshot, case["task"], stage, disable=",".join(profiles.MEMORY))
            else:
                found = snapshot_signals(case_repo, case["parent"])
                as_of = float(git(case_repo, "show", "-s", "--format=%ct", case["parent"]).strip())
                signals_mod.write_store(snapshot, found)
                lessons_mod.rebuild(snapshot, now=as_of, signals=found)
                items = assembler_items(snapshot, case["task"], stage, as_of=as_of)
            wall = (time.perf_counter() - start) * 1000
            row = score_case(case["truth"], items, snapshot, persona, registry, found)
        rows.append({"id": case["id"], "subject": case["subject"], "wall_ms": round(wall, 1), **row})
    return rows


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


LESSON_DEFINITION = (
    "of the strong signals (reverts, later fix commits, verifier/CI failures) recorded in history up to and including the "
    "snapshot parent that touch a case's truth files, the share surfaced in the bundle as lesson items citing that commit. "
    "Null (n/a) for a case with no such signal; the table reports the mean over cases that have one and how many those are. "
    "Signals are harvested only from history reachable from the parent commit (the case commit and later are never read; the "
    "run aborts if a signal cites anything else)."
)

REPORT_HEAD = """# Context eval

Tracks how well each phase of the ADLC5 context layer assembles the files a change actually needed.
Every row replays the same golden set (see `dogfood/context-golden/cases.json`) and scores the bundle against
the files the real change touched. Raw per-case results live in `docs/benchmarks/context-eval/<phase>-<date>.json`.

```bash
./scripts/adlc5 context eval --strategy baseline  --phase baseline --append-report
./scripts/adlc5 context eval --strategy assembler --phase phase-0   --append-report
```

## Definitions

- Golden set: up to 30 most recent merged PR commits of this repository (subject contains `(#NN)`).
  Task = commit subject + body (trailers stripped). Snapshot = the parent commit, extracted with `git archive`,
  so a bundle sees only what existed then. Truth = files the commit modified, deleted or renamed away from
  (files it created cannot exist in the snapshot and are excluded), minus lockfiles, binaries/SVG and generated output.
- Baseline: __BASELINE__
- Assembler: `adlc5 context assemble --stage implement --task <task>`; token estimate is bytes/4 everywhere.
- Hit rate = truth files present in the bundle / truth files. Precision = bundle files in truth / bundle files.
  Waste = bundle tokens from files outside truth / bundle tokens. Citations = items with an existing path and valid
  line range. Leaks = items outside the workspace or denied by persona `memory_deny` (must be 0).
  Lesson recall: __LESSON__
- Table values are per-case means.

## Caveats

Truth is "files the PR touched", not "files a perfect agent needed". PR bodies are written after the fact and often
name files, which makes tasks easier than an unseen request. The set is one repository, small, and mostly framework
code and docs. Treat deltas between phases as directional, and prefer adding external case files (`--cases`).

## Results

| Phase | Strategy | Date | Cases | Hit rate | Precision | Waste | Mean tokens | Lesson recall | Citations | Leaks | vs baseline |
|---|---|---|---|---|---|---|---|---|---|---|---|
"""


def report_row(result: dict, baseline: dict | None) -> str:
    a = result["aggregate"]
    delta = "-"
    if baseline and baseline["phase"] != result["phase"]:
        b = baseline["aggregate"]
        tok = (a["tokens"]["mean"] / b["tokens"]["mean"] - 1) * 100 if b["tokens"]["mean"] else 0.0
        delta = (f"hit {(a['hit_rate']['mean'] - b['hit_rate']['mean']) * 100:+.1f} pp, "
                 f"waste {(a['waste_rate']['mean'] - b['waste_rate']['mean']) * 100:+.1f} pp, tokens {tok:+.0f}%")
    recall = (f"{pct(a['lesson_recall'])} ({a['lesson_cases']}/{a['n']} cases)" if a.get("lesson_recall") is not None
              else (f"n/a (0/{a['n']} cases)" if result["strategy"] == "assembler" else "n/a"))
    return (f"| {result['phase']} | {result['strategy']} | {result['date']} | {a['n']} | {pct(a['hit_rate']['mean'])} | "
            f"{pct(a['precision']['mean'])} | {pct(a['waste_rate']['mean'])} | {a['tokens']['mean']:.0f} | {recall} | "
            f"{pct(a['citation_rate']['mean'])} | {a['scope_leaks']} | {delta} |")


def append_report(report: Path, result: dict, out_dir: Path) -> None:
    baseline = None
    for path in sorted(out_dir.glob("baseline-*.json")):
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if loaded.get("cases_digest") == result["cases_digest"]:
            baseline = loaded
    text = report.read_text(encoding="utf-8") if report.is_file() else REPORT_HEAD.replace("__BASELINE__", BASELINE_DEFINITION).replace("__LESSON__", LESSON_DEFINITION)
    prefix = f"| {result['phase']} | {result['strategy']} | {result['date']} |"
    lines = [ln for ln in text.rstrip("\n").splitlines() if not ln.startswith(prefix)]
    lines.append(report_row(result, baseline))
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strategy", choices=("baseline", "assembler", "assembler-p0"), default="assembler",
                   help="assembler-p0 replays Phase 0 (memory sources disabled)")
    p.add_argument("--phase", help="label for this run (default: the strategy name)")
    p.add_argument("--stage", default="implement", choices=profiles.STAGES)
    p.add_argument("--cases", help="case file (default: dogfood/context-golden/cases.json)")
    p.add_argument("--repo", default=str(ROOT), help="git repository the cases are replayed from")
    p.add_argument("--rebuild-cases", action="store_true", help="rebuild the golden set from git history and save it")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--date", default=datetime.date.today().isoformat())
    p.add_argument("--out-dir", default=str(DEFAULT_OUT))
    p.add_argument("--report", default=str(DEFAULT_REPORT))
    p.add_argument("--append-report", action="store_true")
    p.add_argument("--no-write", action="store_true", help="print the result without saving JSON")
    args = p.parse_args(argv)
    repo = Path(args.repo).resolve()
    cases_path = Path(args.cases) if args.cases else DEFAULT_CASES
    try:
        if args.rebuild_cases or not cases_path.is_file():
            if args.cases and not args.rebuild_cases:
                raise ValueError(f"case file not found: {cases_path}")
            doc = cases_document(repo, args.limit)
            cases_path.parent.mkdir(parents=True, exist_ok=True)
            cases_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        else:
            doc = json.loads(cases_path.read_text(encoding="utf-8"))
        cases = doc["cases"][: args.limit]
        if not cases:
            raise ValueError("no cases")
        rows = run(cases, repo, args.strategy, args.stage)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    phase = args.phase or args.strategy
    result = {"schema_version": SCHEMA_VERSION, "phase": phase, "strategy": args.strategy, "stage": args.stage,
              "date": args.date, "cases_file": cases_path.name, "cases_digest": digest(cases), "n_cases": len(cases),
              "baseline_definition": BASELINE_DEFINITION if args.strategy == "baseline" else None,
              "aggregate": aggregate(rows), "per_case": rows}
    out_dir = Path(args.out_dir)
    if not args.no_write:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{phase}-{args.date}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.append_report:
            append_report(Path(args.report), result, out_dir)
    print(json.dumps({"status": "ok", "phase": phase, "aggregate": result["aggregate"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

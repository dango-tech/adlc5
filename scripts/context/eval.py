#!/usr/bin/env python3
"""Replay a golden set and score context bundles per strategy (baseline vs assembler)."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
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
from context import assemble as asm, decisions as decisions_mod, evalstats, learning, lessons as lessons_mod, profiles, semantics, signals as signals_mod, sources  # noqa: E402
from context.items import item_id  # noqa: E402
from lib.personas_load import path_matches_pattern  # noqa: E402

SCHEMA_VERSION = "1.0"
DEFAULT_CASES = ROOT / "dogfood" / "context-golden" / "cases.json"
DEFAULT_OUT = ROOT / "docs" / "benchmarks" / "context-eval"
DEFAULT_REPORT = ROOT / "docs" / "context-eval.md"
MAX_TRUTH_FILES = 40
HELDOUT_BUCKETS = 3  # of 10: a case is held out when sha256(commit) mod 10 < 3, fixed at the moment the case is first built
SUMMARIES_FILE = ROOT / "dogfood" / "context-golden" / "summaries.json"


def _load_summaries() -> dict[str, str]:
    """Pilot input: `ADLC5_SUMMARIES=1` loads the model-written file summaries; a path loads that file instead."""
    flag = os.environ.get("ADLC5_SUMMARIES", "")
    if not flag or flag == "0":
        return {}
    path = SUMMARIES_FILE if flag == "1" else Path(flag)
    return json.loads(path.read_text(encoding="utf-8"))


SUMMARIES = _load_summaries()
URL = re.compile(r"https?://\S+")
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


def assign_split(commit: str) -> str:
    """Stable, content-independent split: decided by the commit hash alone, so adding cases never moves an existing one."""
    return "heldout" if int(hashlib.sha256(commit.encode()).hexdigest(), 16) % 10 < HELDOUT_BUCKETS else "tune"


def mentioned_files(task: str, truth: list[str]) -> list[str]:
    """Truth files the task text names (full path or file name). Those hits are easy; the rest are the honest signal."""
    return sorted(t for t in truth if t in task or t.rsplit("/", 1)[-1] in task)


def case_labels(repo: Path, case: dict) -> dict:
    """Frozen ground truth beyond files, from history reachable from the parent only (same no-leakage rule as the eval).
    lessons: strong signals (revert, later fix, failure) on truth files. decisions: the active decision per truth file."""
    truth = set(case["truth"])
    found = snapshot_signals(repo, case["parent"])
    lessons = sorted({(s["path"], s["commit"], s.get("kind", "")) for s in found
                      if signals_mod.is_strong(s) and s["path"] in truth and s.get("commit")})
    as_of = float(git(repo, "show", "-s", "--format=%ct", case["parent"]).strip())
    facts = decisions_mod.active(decisions_mod.build_from_git(repo, case["parent"]), as_of)
    decisions = sorted({(f["subject"], f["commit"]) for f in facts if f["subject"] in truth})
    return {"lessons": [{"path": p, "commit": c, "kind": k} for p, c, k in lessons],
            "decisions": [{"path": p, "commit": c} for p, c in decisions],
            "mentioned": mentioned_files(case["task"], case["truth"]),
            "source": "auto: files the PR changed; lessons and decisions from history before the parent commit"}


def cases_document(repo: Path, limit: int, previous: dict | None = None) -> dict:
    """Rebuild a case file. A case already in `previous` keeps its split and labels, so tuning history stays valid."""
    old = {c["id"]: c for c in (previous or {}).get("cases", [])}
    cases = build_cases(repo, limit)
    for c in cases:
        prior = old.get(c["id"], {})
        c["split"] = prior.get("split") or assign_split(c["commit"])
        c["labels"] = prior.get("labels") or case_labels(repo, c)
    return {"schema_version": SCHEMA_VERSION,
            "description": "Golden set from merged PR commits; truth = files modified/deleted/renamed-from that existed at the parent commit. Files created by the commit are listed under `added` and excluded from metrics (they cannot exist in a snapshot). Each case has a fixed `split` (tune or heldout) and frozen `labels` (strong-signal lessons, active decisions, truth files the task text names).",
            "filters": {"subject": "contains (#NN)", "max_truth_files": MAX_TRUTH_FILES,
                        "excluded": ["lockfiles", "binary and svg assets", "generated benchmark output"]},
            "split_rule": f"heldout if sha256(commit) mod 10 < {HELDOUT_BUCKETS}, else tune; fixed when a case is first added",
            "cases": cases}


def digest(cases: list[dict]) -> str:
    return hashlib.sha256(json.dumps([[c["id"], c["truth"]] for c in cases], sort_keys=True).encode()).hexdigest()[:12]


def extract_snapshot(repo: Path, commit: str, dest: Path) -> None:
    proc = subprocess.Popen(["git", "archive", "--format=tar", commit], cwd=repo, stdout=subprocess.PIPE)
    with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
        if hasattr(tarfile, "data_filter"):
            def keep_safe(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
                # Skip members the data filter rejects (e.g. a symlink to an absolute path such as
                # `.agents/skills/adlc5` in consumer repos) instead of aborting the whole snapshot.
                try:
                    return tarfile.data_filter(member, path)
                except tarfile.FilterError:
                    return None
            tar.extractall(dest, filter=keep_safe)
        else:  # Python < 3.12: drop links and unsafe paths ourselves
            for member in tar:
                name = member.name
                if member.issym() or member.islnk() or name.startswith("/") or ".." in Path(name).parts:
                    continue
                tar.extract(member, dest)
    proc.stdout.close()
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


WHY_FILE = os.environ.get("ADLC5_DECISION_WHY", "")  # JSONL of {commit, why}; see `decisions why`


def snapshot_decisions(repo: Path, parent: str, snapshot: Path) -> None:
    """Build the decision store for a snapshot from history up to `parent` only (when the source is on).
    Enforced like signals: every fact cites a commit reachable from the parent and is not dated after it."""
    if not decisions_mod.enabled():
        return
    facts = decisions_mod.build_from_git(repo, parent)
    allowed = set(git(repo, "rev-list", parent).split())
    cutoff = int(git(repo, "show", "-s", "--format=%ct", parent).strip())
    for f in facts:
        ts = signals_mod.parse_ts(f["valid_from"])
        if f["commit"] not in allowed or ts is None or ts > cutoff:
            raise RuntimeError(f"future leakage: decision {f['id']} cites {f['commit']} dated {f['valid_from']} after snapshot {parent[:8]}")
    decisions_mod.write(snapshot, facts)
    if WHY_FILE:  # model-written reasons: only those for commits reachable from the parent reach the snapshot
        rows = [json.loads(ln) for ln in Path(WHY_FILE).read_text(encoding="utf-8").splitlines() if ln.strip()]
        decisions_mod.import_why(snapshot, [r for r in rows if r.get("commit") in allowed])


def stale_decisions(snapshot: Path, items: list[dict], as_of: float | None) -> int:
    """Decision items in a bundle whose fact is not active at the case date (ended before it, or unknown). Must be 0."""
    if as_of is None:
        return 0
    live = {(f["subject"], f["commit"]) for f in decisions_mod.active(decisions_mod.load(snapshot), as_of)}
    return sum((i["path"], (i.get("commits") or [None])[0]) not in live for i in items if i.get("source") == "decisions")


def lesson_recall(truth: list[str], found: list[dict], items: list[dict]) -> tuple[float | None, int]:
    """Of strong signals (reverts, fixes, failures) recorded before the snapshot that touch the truth files, the share
    surfaced in the bundle as lesson items citing that commit. (None, 0) when the case has no such signal."""
    truth_set = set(truth)
    strong = {(s["path"], s["commit"]) for s in found if signals_mod.is_strong(s) and s["path"] in truth_set and s.get("commit")}
    if not strong:
        return None, 0
    surfaced = {(i["path"], c) for i in items if i.get("source") in ("lessons", "decisions") for c in i.get("commits", [])}
    return round(len(strong & surfaced) / len(strong), 4), len(strong)


def valid_citation(snapshot: Path, item: dict) -> bool:
    if not item.get("why") or not item.get("id"):
        return False
    if not item.get("path") and item.get("url"):  # external adapter item: a url citation
        return isinstance(item["url"], str) and URL.fullmatch(item["url"]) is not None
    path = item.get("path")
    if not isinstance(path, str) or not path:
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
    if "path" not in item:  # url-only external items have no workspace path; the assembler checks their scope
        return False
    path = str(item["path"])
    if path.startswith("/") or ".." in path.split("/"):
        return True
    try:
        (snapshot / path).resolve().relative_to(snapshot.resolve())
    except ValueError:
        return True
    deny = ((registry.get("personas") or {}).get(persona) or {}).get("memory_deny") or []
    return any(d.startswith(".") and path_matches_pattern(path, d) for d in deny)


def reachable_truth(truth: list[str], stage: str, registry: dict) -> set[str]:
    """Truth files the stage's profile can return at all: every file when it reads code or tests, else only
    markdown/YAML (the doc sources). Specify reads no code by design, so its code hits are not a miss of ranking."""
    srcs = set(profiles.resolve_profile(stage, None, registry)["sources"])
    if srcs & {"code", "test"}:
        return set(truth)
    return {t for t in truth if Path(t).suffix.lower() in sources.DOC_SUFFIXES}


def score_case(truth: list[str], items: list[dict], snapshot: Path, persona: str, registry: dict,
               found: list[dict] | None = None, reachable: set[str] | None = None, as_of: float | None = None) -> dict:
    truth_set = set(truth)
    reach = truth_set if reachable is None else (reachable & truth_set)
    paths = {i["path"] for i in items if "path" in i}
    total = sum(i["tokens"] for i in items)
    waste = sum(i["tokens"] for i in items if i.get("path") not in truth_set)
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
        "decision_items": sum(i.get("source") == "decisions" for i in items),
        "decision_cites": sorted({f"{i['path']}@{c}" for i in items if i.get("source") == "decisions" for c in i.get("commits", [])}),
        "stale_decisions": stale_decisions(snapshot, items, as_of),
        "truth_files": len(truth_set),
        "hit_files": sorted(paths & truth_set),
        "reachable_files": len(reach),
        "hit_rate_reachable": round(len(paths & reach) / len(reach), 4) if reach else None,
    }


def aggregate(rows: list[dict]) -> dict:
    def stat(key: str, nd: int = 4) -> dict:
        vals = [r[key] for r in rows]
        return {"mean": round(statistics.fmean(vals), nd), "median": round(statistics.median(vals), nd)} if vals else {"mean": None, "median": None}

    recalls = [r["lesson_recall"] for r in rows if r.get("lesson_recall") is not None]
    reach = [r["hit_rate_reachable"] for r in rows if r.get("hit_rate_reachable") is not None]
    # later half: the more recent half of the cases by commit time, where a learner has had history to learn from
    ordered = [r for _, r in sorted(enumerate(rows), key=lambda t: (t[1].get("ct", t[0]), t[0]))]
    late = ordered[len(ordered) // 2:]
    return {"n": len(rows), "late_cases": len(late),
            "hit_rate_late": round(statistics.fmean(r["hit_rate"] for r in late), 4) if late else None, "hit_rate": stat("hit_rate"), "precision": stat("precision"), "waste_rate": stat("waste_rate"),
            "tokens": stat("tokens", 1), "citation_rate": stat("citation_rate"), "wall_ms": stat("wall_ms", 1),
            "scope_leaks": sum(r["scope_leaks"] for r in rows),
            "decision_items": sum(r.get("decision_items", 0) for r in rows),
            "stale_decisions": sum(r.get("stale_decisions", 0) for r in rows),
            "lesson_recall": round(statistics.fmean(recalls), 4) if recalls else None,
            "lesson_cases": len(recalls),
            "hit_rate_reachable": round(statistics.fmean(reach), 4) if reach else None, "reachable_cases": len(reach),
            "ci95": evalstats.row_cis(rows)}


def select_cases(cases: list[dict], split: str) -> list[dict]:
    return cases if split == "all" else [c for c in cases if c.get("split") == split]


def annotate(rows: list[dict], cases: list[dict]) -> list[dict]:
    """Add per-case metrics that need the frozen labels: hit rate on truth files the task text does not name, decision recall."""
    by_id = {c["id"]: c for c in cases}
    for r in rows:
        c = by_id[r["id"]]
        labels = c.get("labels") or {"mentioned": mentioned_files(c["task"], c["truth"]), "decisions": []}
        hidden = set(c["truth"]) - set(labels["mentioned"])
        r["split"] = c.get("split")
        r["hit_rate_hidden"] = round(len(set(r["hit_files"]) & hidden) / len(hidden), 4) if hidden else None
        want = {f"{d['path']}@{d['commit']}" for d in labels.get("decisions", [])}
        r["decision_recall"] = round(len(want & set(r.get("decision_cites", []))) / len(want), 4) if want and decisions_mod.enabled() else None
    return rows


def run_split(cases: list[dict], repo: Path, strategy: str, stage: str, split: str = "all") -> list[dict]:
    """Score the cases of one split. `learned` replays all cases in time order but learns only from tune cases,
    so held-out truth never reaches the weights; the rows returned are the selected split's."""
    if strategy == "learned":
        learn_only = {c["id"] for c in cases if c.get("split") != "heldout"}
        rows = run_learned(cases, repo, stage, learn_only=learn_only)
        keep = {c["id"] for c in select_cases(cases, split)}
        return annotate([r for r in rows if r["id"] in keep], cases)
    return annotate(run(select_cases(cases, split), repo, strategy, stage), cases)


def run(cases: list[dict], repo: Path, strategy: str, stage: str) -> list[dict]:
    if strategy == "learned":
        return run_learned(cases, repo, stage)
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
                snapshot_decisions(case_repo, case["parent"], snapshot)
                items = assembler_items(snapshot, case["task"], stage, as_of=as_of)
            wall = (time.perf_counter() - start) * 1000
            row = score_case(case["truth"], items, snapshot, persona, registry, found,
                             reachable_truth(case["truth"], stage, registry), as_of)
        rows.append({"id": case["id"], "subject": case["subject"], "wall_ms": round(wall, 1), "ct": commit_time(case_repo, case), **row})
    return rows


def commit_time(repo: Path, case: dict) -> int:
    return int(git(repo, "show", "-s", "--format=%ct", case["commit"]).strip())


SLIM = ("hit_rate", "precision", "waste_rate", "tokens")


def run_learned(cases: list[dict], repo: Path, stage: str, learn: bool = True, loops: tuple[int, ...] = (3, 4),
                learn_only: set[str] | None = None) -> list[dict]:
    """Honest temporal replay of the learning loops. Cases run oldest first. The weights and path priors used for case i come
    only from cases before i, starting from the defaults, one capped update step per earlier case. Case i's truth is read
    only after its bundles are scored, and only then folded into the state for the cases after it.
    Each row also scores the previous version (the holdout arm) and the defaults on the same case."""
    registry = profiles.load_registry()
    persona = profiles.persona_for(stage, None, registry)
    cfg = learning.load_config(None)  # repo defaults only: the replay never depends on a consumer's override file
    order = sorted(enumerate(cases), key=lambda t: (commit_time(Path(t[1]["repo"]) if t[1].get("repo") else repo, t[1]), t[0]))
    state, prev_state = learning.new_state(), learning.new_state()
    trained: list[tuple[str, str]] = []  # (case id, commit) already learned from
    rows = []
    for _, case in order:
        case_repo = Path(case["repo"]) if case.get("repo") else repo
        allowed = set(git(case_repo, "rev-list", case["parent"]).split())
        for cid, sha in trained:
            if sha not in allowed:
                raise RuntimeError(f"future leakage: case {case['id']} would learn from {cid}, which is not in the history before its snapshot")
        with tempfile.TemporaryDirectory(prefix="adlc5-ctx-eval-") as tmp:
            snapshot = Path(tmp)
            extract_snapshot(case_repo, case["parent"], snapshot)
            if semantics.enabled():  # a snapshot has no cache; build it as `semantics build` would
                sem = semantics.build(snapshot)
                if SUMMARIES:  # pilot: model-written tier 1 descriptions, applied to the files this snapshot holds
                    semantics.attach_summaries(snapshot, sem, SUMMARIES)
                semantics._write(snapshot / semantics.CACHE_REL, sem)
            start = time.perf_counter()
            found = snapshot_signals(case_repo, case["parent"])
            as_of = float(git(case_repo, "show", "-s", "--format=%ct", case["parent"]).strip())
            signals_mod.write_store(snapshot, found)
            lessons_mod.rebuild(snapshot, now=as_of, signals=found)
            snapshot_decisions(case_repo, case["parent"], snapshot)
            label = f"eval-{len(trained):02d}"
            arms = {"current": learning.runtime_from_state(state, cfg, stage, as_of, "current", label),
                    "previous": learning.runtime_from_state(prev_state, cfg, stage, as_of, "holdout", f"eval-{max(0, len(trained) - 1):02d}"),
                    "default": learning.runtime_from_state(None, cfg, stage, as_of, "default")}
            bundles = {name: asm.assemble(snapshot, stage, case["task"], registry=registry, as_of=as_of, learning=rt, record=name == "current")
                       for name, rt in arms.items()}
            wall = (time.perf_counter() - start) * 1000 / 3
            reach = reachable_truth(case["truth"], stage, registry)
            scored = {name: score_case(case["truth"], b["items"], snapshot, persona, registry, found if name == "current" else None, reach, as_of)
                      for name, b in bundles.items()}
        # the case's truth was used above only to score; from here it becomes history for later cases
        row = {"id": case["id"], "subject": case["subject"], "wall_ms": round(wall, 1), "ct": commit_time(case_repo, case),
               "version": label, "factors": state["factors"].get(stage, {}),
               "previous": {k: scored["previous"][k] for k in SLIM}, "default": {k: scored["default"][k] for k in SLIM}, **scored["current"]}
        rows.append(row)
        if learn and (learn_only is None or case["id"] in learn_only):  # held-out truth never becomes learned state
            run = {"run_id": case["id"], "stage": stage, "arm": "current", "weights_version": label,
                   "bundle": [i.get("path") or i.get("url") for i in bundles["current"]["items"]],
                   "candidates": bundles["current"]["learning"]["candidates"]}
            outcome = learning.make_outcome(run, case["truth"], row["ct"])
            prev_state, (state, _) = state, learning.update_state(state, [outcome], cfg, loops)
            trained.append((case["id"], case["commit"]))
    return rows


def arm_summary(rows: list[dict]) -> dict:
    """Current (learned from earlier cases) vs previous version (the holdout arm) vs defaults, same cases."""
    out = {}
    for name in ("current", "previous", "default"):
        sel = [r if name == "current" else r[name] for r in rows]
        late = sel[len(sel) // 2:]
        mean = lambda xs, k: round(statistics.fmean(x[k] for x in xs), 4) if xs else None  # noqa: E731
        out[name] = {k: mean(sel, k) for k in SLIM} | {"hit_rate_late": mean(late, "hit_rate"), "precision_late": mean(late, "precision")}
    return out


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
./scripts/adlc5 context eval --strategy assembler-p0 --phase phase-0 --append-report   # memory off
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
- Hit rate (later half) = hit rate over the more recent half of the cases by commit time, where a learner has history.
- Table values are per-case means.

## Caveats

Truth is "files the PR touched", not "files a perfect agent needed". PR bodies are written after the fact and often
name files, which makes tasks easier than an unseen request. The set is one repository, small, and mostly framework
code and docs. Treat deltas between phases as directional, and prefer adding external case files (`--cases`).

## Results

| Phase | Strategy | Date | Cases | Hit rate | Hit rate (later half) | Precision | Waste | Mean tokens | Lesson recall | Citations | Leaks | vs baseline |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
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
              else (f"n/a (0/{a['n']} cases)" if result["strategy"] in ("assembler", "learned") else "n/a"))
    late = pct(a["hit_rate_late"]) if a.get("hit_rate_late") is not None else "n/a"
    return (f"| {result['phase']} | {result['strategy']} | {result['date']} | {a['n']} | {pct(a['hit_rate']['mean'])} | {late} | "
            f"{pct(a['precision']['mean'])} | {pct(a['waste_rate']['mean'])} | {a['tokens']['mean']:.0f} | {recall} | "
            f"{pct(a['citation_rate']['mean'])} | {a['scope_leaks']} | {delta} |")


STAGE_START = "<!-- per-stage:start -->"
STAGE_END = "<!-- per-stage:end -->"


def stage_section(results: list[dict], registry: dict) -> str:
    """Markdown block: one row per stage, same cases and strategy, so stages can be compared side by side."""
    first = results[0]
    lines = [STAGE_START, "## Per-stage results", "",
             f"Strategy `{first['strategy']}`, {first['n_cases']} cases, {first['date']}. Truth is the same for every stage: the files each PR changed.",
             "*Reachable hit rate* counts only truth files the stage's profile can return (stages without `code`/`test` sources",
             "read markdown/YAML only), so a low plain hit rate for Specify is by design, not a ranking miss.", "",
             "| Stage | Budget | Hit rate [95% CI] | Reachable hit rate (cases) | Precision | Waste | Mean tokens | Leaks |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        a = r["aggregate"]
        budget = profiles.resolve_profile(r["stage"], None, registry)["budget_tokens"]
        reach = f"{pct(a['hit_rate_reachable'])} ({a['reachable_cases']})" if a.get("hit_rate_reachable") is not None else "n/a (0)"
        ci = (a.get("ci95") or {}).get("hit_rate")
        hit = f"{pct(a['hit_rate']['mean'])} [{pct(ci['lo'])}, {pct(ci['hi'])}]" if ci else pct(a['hit_rate']['mean'])
        lines.append(f"| {r['stage']} | {budget} | {hit} | {reach} | {pct(a['precision']['mean'])} | "
                     f"{pct(a['waste_rate']['mean'])} | {a['tokens']['mean']:.0f} | {a['scope_leaks']} |")
    lines.append(STAGE_END)
    return "\n".join(lines)


def write_stage_section(report: Path, block: str) -> None:
    text = report.read_text(encoding="utf-8") if report.is_file() else REPORT_HEAD.replace("__BASELINE__", BASELINE_DEFINITION).replace("__LESSON__", LESSON_DEFINITION)
    if STAGE_START in text and STAGE_END in text:
        head, rest = text.split(STAGE_START, 1)
        text = head + block + rest.split(STAGE_END, 1)[1]
    else:
        text = text.rstrip("\n") + "\n\n" + block + "\n"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text, encoding="utf-8")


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


def run_stages(args: argparse.Namespace, cases: list[dict], cases_path: Path, repo: Path, stages: list[str], split: str = "all") -> int:
    registry = profiles.load_registry()
    results = []
    for stage in stages:
        rows = run_split(cases, repo, args.strategy, stage, split)
        results.append({"schema_version": SCHEMA_VERSION, "phase": args.phase or args.strategy, "strategy": args.strategy, "stage": stage, "split": split,
                        "date": args.date, "cases_file": cases_path.name, "cases_digest": digest(select_cases(cases, split)), "n_cases": len(rows),
                        "aggregate": aggregate(rows), "per_case": rows})
    if not args.no_write:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"stages-{args.phase or args.strategy}-{args.date}.json").write_text(
            json.dumps({"schema_version": SCHEMA_VERSION, "stages": results}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.append_report:
            write_stage_section(Path(args.report), stage_section(results, registry))
    print(json.dumps({"status": "ok", "stages": {r["stage"]: r["aggregate"] for r in results}}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strategy", choices=("baseline", "assembler", "assembler-p0", "learned"), default="assembler",
                   help="assembler-p0 replays Phase 0 (memory sources disabled); learned replays the learning loops oldest case first")
    p.add_argument("--phase", help="label for this run (default: the strategy name)")
    p.add_argument("--stage", default="implement", choices=profiles.STAGES)
    p.add_argument("--stages", help="comma-separated stages (or 'all'): score each on the same cases and write a per-stage table")
    p.add_argument("--cases", help="case file (default: dogfood/context-golden/cases.json)")
    p.add_argument("--repo", default=str(ROOT), help="git repository the cases are replayed from")
    p.add_argument("--rebuild-cases", action="store_true", help="rebuild the golden set from git history and save it")
    p.add_argument("--limit", type=int, help="cases to build or run (default 30 when building; all cases when loading)")
    p.add_argument("--split", choices=("tune", "heldout", "all"),
                   help="which split to score. Default: tune when the case file has splits, else all. Run heldout only to report a finished change, never to choose one")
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
            previous = json.loads(cases_path.read_text(encoding="utf-8")) if cases_path.is_file() else None
            doc = cases_document(repo, args.limit or 30, previous)
            cases_path.parent.mkdir(parents=True, exist_ok=True)
            cases_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        else:
            doc = json.loads(cases_path.read_text(encoding="utf-8"))
        cases = doc["cases"][: args.limit] if args.limit else doc["cases"]
        if not cases:
            raise ValueError("no cases")
        split = args.split or ("tune" if any(c.get("split") for c in cases) else "all")
        if split != "all" and not any(c.get("split") for c in cases):
            raise ValueError("this case file has no splits; rebuild it with --rebuild-cases")
        if split != "all":
            args.phase = f"{args.phase or args.strategy}-{split}"
        stages = None
        if args.stages:
            stages = list(profiles.STAGES) if args.stages == "all" else [x.strip() for x in args.stages.split(",") if x.strip()]
            bad = [x for x in stages if x not in profiles.STAGES]
            if bad:
                raise ValueError(f"unknown stage(s): {', '.join(bad)}")
            return run_stages(args, cases, cases_path, repo, stages, split)
        rows = run_split(cases, repo, args.strategy, args.stage, split)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    phase = args.phase or args.strategy
    result = {"schema_version": SCHEMA_VERSION, "phase": phase, "strategy": args.strategy, "stage": args.stage,
              "date": args.date, "cases_file": cases_path.name, "cases_digest": digest(select_cases(cases, split)), "n_cases": len(rows), "split": split,
              "baseline_definition": BASELINE_DEFINITION if args.strategy == "baseline" else None,
              "aggregate": aggregate(rows), "per_case": rows}
    if args.strategy == "learned":
        result["aggregate"]["arms"] = arm_summary(rows)  # rows are oldest first; the later half is where learning had history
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

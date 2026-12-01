#!/usr/bin/env python3
"""Learning loops for the context layer: retrieval weights, path priors, lesson confidence, human feedback, vocabulary.

Rules decide, a model may only propose. Everything here is deterministic stdlib code: no model calls, no network.
Guardrails (tested in scripts/tests/test-context-loops.py):
  - a weight factor moves at most `max_step` (10%) per update cycle, per weight; every version is stored and can be rolled back
  - 10% of assemble runs (hash of the story id or task) use the previous version and are labelled `holdout`
  - every loop has a pause switch (config `loops.N.paused`, CLI `weights pause|resume`); a paused loop changes nothing
  - weak signals never raise lesson confidence (enforced in signals.py and lessons.py; loop 2 only imports human feedback)
  - scope is enforced by the assembler, not here: learned scores only re-rank candidates the assembler already allowed
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import lessons as lessons_mod, signals as sig  # noqa: E402

SOURCES = ("bm25_docs", "bm25_code", "graph", "cochange", "lessons", "prior")
ATTRIBUTED = ("bm25_docs", "bm25_code", "graph", "cochange")  # judged by the share of their score mass that landed on touched files
GROUPED = ("lessons",)  # judged by how often the bundle items that carry a lesson were touched
LEARNED = ATTRIBUTED + GROUPED  # the prior weight is configuration only: learning it is circular (favoured paths get ranked up, then touched more)
LOOPS = {1: "lesson confidence", 2: "human feedback import", 3: "retrieval weights", 4: "selection priors", 5: "vocabulary proposals"}
HUMAN_KINDS = ("dismiss", "human_edit", "cited", "agent_accept")  # loop 2 imports only these; strong kinds come from signals harvest
MAX_STEP = 0.10  # hard ceiling; configuration can only lower it
FACTOR_MIN, FACTOR_MAX = 0.5, 2.0  # learned factor bounds relative to the configured base weight
WEIGHT_MIN, WEIGHT_MAX = 0.05, 6.0
PRIOR_SPAN = 0.3  # a path with the best usefulness prior is ranked up to 30% x weight higher, the worst 30% lower
PRIOR_K = 2.0  # smoothing toward the global touch rate
PRIOR_MIN_TOTAL = 10.0  # observations (decayed) needed before priors affect ranking
MIN_GROUP = 2  # bundle items needed from a source before its usefulness counts
CANDIDATE_LIMIT = 40
UNKNOWN_TERM_LIMIT = 30

DEFAULT_CONFIG = ROOT / "core" / "context-learning.json"
OVERRIDE_REL = Path(".adlc5") / "context" / "learning.json"
DIR_REL = Path(".agent-cache") / "context" / "weights"
RUNS_REL = Path(".agent-cache") / "context" / "runs.jsonl"
OUTCOMES_REL = Path(".agent-cache") / "context" / "outcomes.jsonl"
VOCAB_REL = Path(".agent-cache") / "context" / "vocabulary-proposals.json"
LEARN_STATE_REL = Path(".agent-cache") / "context" / "learn-state.json"
REF_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^@{}-]*$")

BUILTIN: dict[str, Any] = {
    "max_step": MAX_STEP, "holdout_percent": 10, "prior_half_life_days": 90.0, "vocabulary_min_runs": 2,
    "loops": {str(n): {"paused": False} for n in LOOPS},
    "weights": {"default": {s: 1.0 for s in SOURCES}},
    "pinned_weights": {},
}


# --- config ----------------------------------------------------------------------------------------------------

def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file() and not path.is_symlink():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def _merge(base: dict, extra: Any) -> dict:
    if isinstance(extra, dict):
        for key, value in extra.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                _merge(base[key], value)
            elif key != "schema_version" and not key.startswith("_"):
                base[key] = copy.deepcopy(value)
    return base


def _num(value: Any, lo: float, hi: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return min(hi, max(lo, float(value)))


def load_config(workspace: Path | None) -> dict:
    """Repo default (core/context-learning.json) overridden by the consumer file `.adlc5/context/learning.json`."""
    cfg = copy.deepcopy(BUILTIN)
    _merge(cfg, _read_json(DEFAULT_CONFIG, {}))
    if workspace is not None:
        _merge(cfg, _read_json(workspace / OVERRIDE_REL, {}))
    cfg["max_step"] = min(MAX_STEP, _num(cfg.get("max_step"), 0.0, MAX_STEP) or 0.0)  # a consumer can lower the cap, never raise it
    cfg["holdout_percent"] = int(_num(cfg.get("holdout_percent"), 0, 50) or 0)
    cfg["prior_half_life_days"] = _num(cfg.get("prior_half_life_days"), 1, 3650) or 90.0
    cfg["vocabulary_min_runs"] = int(_num(cfg.get("vocabulary_min_runs"), 1, 1000) or 2)
    return cfg


def loop_paused(cfg: dict, loop: int) -> bool:
    return bool(((cfg.get("loops") or {}).get(str(loop)) or {}).get("paused"))


def _weight_block(cfg: dict, key: str, stage: str) -> dict[str, float]:
    out: dict[str, float] = {}
    table = cfg.get(key) or {}
    for block in (table.get("default"), table.get(stage)):
        for source, value in (block or {}).items():
            number = _num(value, 0.1, 5.0)
            if source in SOURCES and number is not None:
                out[source] = number
    return out


def base_weights(cfg: dict, stage: str) -> dict[str, float]:
    return {**{s: 1.0 for s in SOURCES}, **_weight_block(cfg, "weights", stage)}


def effective_weights(cfg: dict, stage: str, factors: dict[str, float] | None) -> dict[str, float]:
    weights = {s: round(min(WEIGHT_MAX, max(WEIGHT_MIN, v * (factors or {}).get(s, 1.0))), 6) for s, v in base_weights(cfg, stage).items()}
    weights.update(_weight_block(cfg, "pinned_weights", stage))  # pinned by the consumer: always wins, never learned
    return weights


def set_paused(workspace: Path, loops: list[int], paused: bool) -> dict:
    path = workspace / OVERRIDE_REL
    data = _read_json(path, {})
    for n in loops:
        data.setdefault("loops", {}).setdefault(str(n), {})["paused"] = paused
    _write_json(path, data)
    return {"status": "ok", "paused": sorted(n for n in LOOPS if loop_paused(load_config(workspace), n)), "config": OVERRIDE_REL.as_posix()}


# --- decay and priors ------------------------------------------------------------------------------------------

def decay(seconds: float, half_life_days: float) -> float:
    return 1.0 if seconds <= 0 or half_life_days <= 0 else 0.5 ** ((seconds / 86400.0) / half_life_days)


def empty_priors() -> dict:
    return {"asof": None, "total_seen": 0.0, "total_hit": 0.0, "paths": {}}


def prior_dev(priors: dict | None, path: str, now: float, half_life_days: float) -> float:
    """Usefulness of `path` relative to the global touch rate, in [-1, 1]; 0 when unknown or stale. Stale items fade to 0."""
    if not priors or priors.get("asof") is None:
        return 0.0
    d = decay(now - float(priors["asof"]), half_life_days)
    total_seen = priors.get("total_seen", 0.0) * d
    rec = (priors.get("paths") or {}).get(path)
    if not rec or total_seen < PRIOR_MIN_TOTAL:
        return 0.0
    base = max(priors.get("total_hit", 0.0) / priors["total_seen"], 0.02)
    rate = (rec["hit"] * d + PRIOR_K * base) / (rec["seen"] * d + PRIOR_K)
    return round(max(-1.0, min(1.0, (rate - base) / max(base, 0.05))), 4)


def prior_factor(weight: float, dev: float) -> float:
    return max(0.2, 1.0 + weight * PRIOR_SPAN * dev) if dev else 1.0


def update_priors(priors: dict | None, outcomes: list[dict], half_life_days: float) -> dict:
    """Fold outcomes (oldest first) into decayed per-path counts: seen = in the bundle or a graph/BM25 candidate; hit = touched."""
    out = copy.deepcopy(priors) if priors and priors.get("asof") is not None else empty_priors()
    for oc in sorted(outcomes, key=lambda o: (o["ts"], o["id"])):
        ts = float(oc["ts"])
        if out["asof"] is not None and ts > out["asof"]:
            d = decay(ts - out["asof"], half_life_days)
            out["total_seen"] *= d
            out["total_hit"] *= d
            for rec in out["paths"].values():
                rec["seen"] *= d
                rec["hit"] *= d
        out["asof"] = ts if out["asof"] is None else max(out["asof"], ts)
        touched = set(oc.get("touched") or [])
        seen = set(oc.get("bundle") or []) | {c["path"] for c in oc.get("candidates") or []}
        for path in sorted(seen):
            rec = out["paths"].setdefault(path, {"seen": 0.0, "hit": 0.0})
            rec["seen"] += 1.0
            out["total_seen"] += 1.0
            if path in touched:
                rec["hit"] += 1.0
                out["total_hit"] += 1.0
    out["paths"] = {p: {"seen": round(r["seen"], 6), "hit": round(r["hit"], 6)} for p, r in sorted(out["paths"].items()) if r["seen"] >= 0.05}
    out["total_seen"], out["total_hit"] = round(out["total_seen"], 6), round(out["total_hit"], 6)
    return out


# --- weights ---------------------------------------------------------------------------------------------------

def _inward(old: float, step: float) -> tuple[float, float]:
    """Bounds old*(1-step)..old*(1+step) rounded inward to 6 places so rounding can never exceed the cap."""
    lo = -(-old * (1 - step) * 1e6 // 1) / 1e6
    hi = (old * (1 + step) * 1e6 // 1) / 1e6
    return lo, hi


def cap_move(old: float, wanted: float, step: float) -> float:
    lo, hi = _inward(old, step)
    return round(min(hi, max(lo, wanted)), 6)


def _signals_for(outcomes: list[dict]) -> dict[str, float | None]:
    """Per source: how often its bundle items were used (touched by the merged diff) relative to all bundle items, minus 1,
    clamped to [-1, 1]. None when the evidence is too thin. Only items that were shown count; a path a source ranked but
    the bundle left out is not "used"."""
    shown = {s: 0 for s in ATTRIBUTED}
    used = {s: 0 for s in ATTRIBUTED}
    lesson_shown = lesson_used = shown_all = used_all = 0
    for oc in outcomes:
        touched, in_bundle = set(oc.get("touched") or []), set(oc.get("bundle") or [])
        for c in oc.get("candidates") or []:
            if c["path"] not in in_bundle:
                continue
            is_used = c["path"] in touched
            shown_all += 1
            used_all += is_used
            if c.get("src") in shown:
                shown[c["src"]] += 1
                used[c["src"]] += is_used
            if c.get("lesson", 0) > 0:
                lesson_shown += 1
                lesson_used += is_used
    result: dict[str, float | None] = {}
    for s in ATTRIBUTED:
        result[s] = (max(-1.0, min(1.0, (used[s] / shown[s]) / (used_all / shown_all) - 1.0))
                     if used_all > 0 and shown[s] >= MIN_GROUP else None)
    result["lessons"] = (max(-1.0, min(1.0, (lesson_used / lesson_shown) / (used_all / shown_all) - 1.0))
                         if used_all > 0 and lesson_shown >= MIN_GROUP else None)
    return result


def update_factors(factors: dict[str, dict[str, float]] | None, outcomes: list[dict], cfg: dict) -> tuple[dict, list[dict]]:
    """One update cycle: every factor moves toward usefulness by at most cfg['max_step'] (relative), never past its bounds."""
    out = copy.deepcopy(factors or {})
    changes: list[dict] = []
    step = cfg["max_step"]
    for stage in sorted({o.get("stage", "implement") for o in outcomes}):
        pinned = _weight_block(cfg, "pinned_weights", stage)
        signals = _signals_for([o for o in outcomes if o.get("stage", "implement") == stage])
        row = out.setdefault(stage, {})
        for source in LEARNED:
            old = row.get(source, 1.0)
            sg = signals.get(source)
            if sg is None or source in pinned:
                row.setdefault(source, old)
                continue
            new = cap_move(old, min(FACTOR_MAX, max(FACTOR_MIN, old * (1 + step * sg))), step)
            new = min(FACTOR_MAX, max(FACTOR_MIN, new))
            row[source] = new
            if new != old:
                changes.append({"stage": stage, "source": source, "from": old, "to": new, "signal": round(sg, 4)})
    return out, changes


def new_state() -> dict:
    return {"factors": {}, "priors": empty_priors()}


def update_state(state: dict, outcomes: list[dict], cfg: dict, loops: tuple[int, ...] = (3, 4)) -> tuple[dict, list[dict]]:
    """Apply outcomes to a copy of `state`; a paused loop (or one not in `loops`) leaves its part untouched."""
    out = copy.deepcopy(state)
    changes: list[dict] = []
    ordered = sorted(outcomes, key=lambda o: (o["ts"], o["id"]))
    if 3 in loops and not loop_paused(cfg, 3) and ordered:
        out["factors"], changes = update_factors(out.get("factors"), ordered, cfg)
    if 4 in loops and not loop_paused(cfg, 4) and ordered:
        out["priors"] = update_priors(out.get("priors"), ordered, cfg["prior_half_life_days"])
    return out, changes


# --- versions --------------------------------------------------------------------------------------------------

def _dir(workspace: Path) -> Path:
    return workspace / DIR_REL


def load_index(workspace: Path) -> dict:
    idx = _read_json(_dir(workspace) / "index.json", {})
    idx.setdefault("current", None)
    idx.setdefault("versions", [])
    idx.setdefault("consumed", {})
    return idx


def load_state(workspace: Path, version: str | None) -> dict:
    if not version:
        return new_state()
    data = _read_json(_dir(workspace) / f"{version}.json", {})
    return {"factors": data.get("factors") or {}, "priors": data.get("priors") or empty_priors()}


def parent_of(idx: dict, version: str | None) -> str | None:
    return next((v.get("parent") for v in idx["versions"] if v["id"] == version), None)


def commit_version(workspace: Path, state: dict, loops: list[int], outcomes: int, changes: list[dict], now: float) -> str:
    idx = load_index(workspace)
    num = max([int(v["id"][1:]) for v in idx["versions"]] + [0]) + 1
    vid = f"v{num:04d}"
    cfg = load_config(workspace)
    weights = {stage: effective_weights(cfg, stage, f) for stage, f in sorted((state.get("factors") or {}).items())}
    _write_json(_dir(workspace) / f"{vid}.json", {"version": vid, "parent": idx["current"], "created": sig.iso(now), "loops": loops,
                                                  "factors": state.get("factors") or {}, "weights": weights,
                                                  "priors": state.get("priors") or empty_priors(), "changes": changes})
    idx["versions"].append({"id": vid, "parent": idx["current"], "created": sig.iso(now), "loops": loops, "outcomes": outcomes,
                            "changes": len(changes)})
    idx["current"] = vid
    _write_json(_dir(workspace) / "index.json", idx)
    sig.add_cache_ignore(workspace)
    return vid


def rollback(workspace: Path) -> dict:
    idx = load_index(workspace)
    if not idx["current"]:
        return {"status": "error", "error": "no learned version to roll back"}
    previous = parent_of(idx, idx["current"])
    idx["rolled_back_from"], idx["current"] = idx["current"], previous
    _write_json(_dir(workspace) / "index.json", idx)
    return {"status": "ok", "version": previous or "defaults", "rolled_back_from": idx["rolled_back_from"]}


# --- runtime (what the assembler uses) -------------------------------------------------------------------------

def holdout_bucket(key: str) -> int:
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % 100


@dataclass
class Runtime:
    stage: str
    weights: dict[str, float] = field(default_factory=lambda: {s: 1.0 for s in SOURCES})
    priors: dict | None = None
    half_life_days: float = 90.0
    now: float = 0.0
    arm: str = "default"  # default (nothing learned) | current | holdout (previous version)
    version: str | None = None
    current: str | None = None
    bucket: int | None = None
    holdout_percent: int = 10

    def dev(self, path: str) -> float:
        return prior_dev(self.priors, path, self.now, self.half_life_days)

    def label(self) -> dict:
        return {"arm": self.arm, "weights_version": self.version, "current_version": self.current, "holdout_bucket": self.bucket,
                "holdout_percent": self.holdout_percent, "weights": {s: round(v, 4) for s, v in sorted(self.weights.items())}}


def runtime_from_state(state: dict | None, cfg: dict, stage: str, now: float, arm: str = "current", version: str | None = None,
                       current: str | None = None, bucket: int | None = None) -> Runtime:
    state = state or new_state()
    priors = state.get("priors") if (state.get("priors") or {}).get("asof") is not None else None
    return Runtime(stage=stage, weights=effective_weights(cfg, stage, (state.get("factors") or {}).get(stage)), priors=priors,
                   half_life_days=cfg["prior_half_life_days"], now=now, arm=arm, version=version, current=current, bucket=bucket,
                   holdout_percent=cfg["holdout_percent"])


def load_runtime(workspace: Path, stage: str, key: str, now: float) -> Runtime:
    cfg = load_config(workspace)
    idx = load_index(workspace)
    bucket = holdout_bucket(key)
    current = idx["current"]
    if not current:
        return runtime_from_state(None, cfg, stage, now, "default", None, None, bucket)
    if bucket < cfg["holdout_percent"]:  # deterministic 10% holdout: the previous version, so the new one can be compared
        previous = parent_of(idx, current)
        return runtime_from_state(load_state(workspace, previous), cfg, stage, now, "holdout", previous or "defaults", current, bucket)
    return runtime_from_state(load_state(workspace, current), cfg, stage, now, "current", current, current, bucket)


# --- runs and outcomes -----------------------------------------------------------------------------------------

def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")


def _rows(path: Path) -> list[dict]:
    if not path.is_file() or path.is_symlink():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                out.append(row)
        except ValueError:
            continue
    return out


def record_run(workspace: Path, bundle: dict, now: float | None = None) -> str:
    now = time.time() if now is None else now
    learning = bundle.get("learning") or {}
    run_id = "rn-" + hashlib.sha1(f"{now}|{bundle['stage']}|{bundle.get('query', '')}".encode()).hexdigest()[:10]
    _append(workspace / RUNS_REL, {"run_id": run_id, "ts": now, "stage": bundle["stage"], "arm": learning.get("arm"),
                                   "weights_version": learning.get("weights_version"),
                                   "bundle": sorted({i["path"] for i in bundle["items"] if i.get("path")}),  # url/adapter rows can never be touched by a diff
                                   "candidates": learning.get("candidates") or [], "unknown_terms": learning.get("unknown_terms") or []})
    sig.add_cache_ignore(workspace)
    return run_id


def make_outcome(run: dict, touched: list[str], ts: float) -> dict:
    """What happened to a run: which bundle paths a merged diff touched (those were used) and which it did not."""
    touched = sorted({p for p in touched if sig.keep_path(p)})
    bundle = sorted(set(run.get("bundle") or []))
    key = f"{run.get('run_id', '')}|{ts}|{','.join(bundle)}|{','.join(touched)}"
    return {"id": "oc-" + hashlib.sha1(key.encode()).hexdigest()[:12], "ts": float(ts), "run_id": run.get("run_id"),
            "stage": run.get("stage", "implement"), "arm": run.get("arm"), "weights_version": run.get("weights_version"),
            "bundle": bundle, "candidates": run.get("candidates") or [], "touched": touched,
            "used": sorted(set(bundle) & set(touched))}


def git_diff_paths(workspace: Path, ref: str) -> list[str]:
    if not REF_OK.match(ref or ""):
        raise ValueError("invalid git ref")
    proc = subprocess.run(["git", "diff", "--name-only", "--no-renames", f"{ref}...HEAD", "--"], cwd=workspace, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ValueError("git diff failed for ref: " + (proc.stderr.strip()[:120] or ref))
    return sorted({p for p in proc.stdout.splitlines() if p.strip() and sig.keep_path(p)})


def record_outcome(workspace: Path, run_id: str, touched: list[str], now: float | None = None) -> dict:
    run = next((r for r in _rows(workspace / RUNS_REL) if r.get("run_id") == run_id), None)
    if run is None:
        return {"status": "error", "error": f"run not found: {run_id}"}
    oc = make_outcome(run, touched, time.time() if now is None else now)
    if any(o["id"] == oc["id"] for o in _rows(workspace / OUTCOMES_REL)):
        return {"status": "ok", "outcome": oc["id"], "duplicate": True, "used": oc["used"]}
    _append(workspace / OUTCOMES_REL, oc)
    return {"status": "ok", "outcome": oc["id"], "used": oc["used"], "touched": len(oc["touched"]), "bundle": len(oc["bundle"])}


def arm_stats(outcomes: list[dict]) -> dict:
    """Hit rate (touched files that were in the bundle) and precision per weights version and arm, for comparing versions."""
    groups: dict[str, list[dict]] = {}
    for o in outcomes:
        groups.setdefault(f"{o.get('arm') or 'default'}:{o.get('weights_version') or 'defaults'}", []).append(o)
    out = {}
    for name, rows in sorted(groups.items()):
        hit = [len(o.get("used") or []) / len(o["touched"]) for o in rows if o.get("touched")]
        prec = [len(o.get("used") or []) / len(o["bundle"]) for o in rows if o.get("bundle")]
        out[name] = {"runs": len(rows), "hit_rate": round(sum(hit) / len(hit), 4) if hit else None,
                     "precision": round(sum(prec) / len(prec), 4) if prec else None}
    return out


# --- the update command ----------------------------------------------------------------------------------------

def _hash_store(workspace: Path) -> str:
    path = sig.store_path(workspace)
    return hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else ""


def _vocabulary(workspace: Path, min_runs: int, dry_run: bool, now: float) -> dict:
    counts: dict[str, list[str]] = {}
    runs = _rows(workspace / RUNS_REL)
    for run in runs:
        for term in run.get("unknown_terms") or []:
            counts.setdefault(term, []).append(run.get("run_id", ""))
    proposals = [{"term": t, "runs": len(ids), "examples": ids[:3], "status": "proposed"} for t, ids in sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0]))
                 if len(ids) >= min_runs]
    if not dry_run:
        _write_json(workspace / VOCAB_REL, {"generated": sig.iso(now), "runs": len(runs), "proposals": proposals,
                                             "note": "Proposals only: unknown query terms that matched nothing. Nothing is applied automatically."})
    return {"status": "proposed" if proposals else "no-data", "proposals": len(proposals), "file": VOCAB_REL.as_posix(), "applied": 0}


def learn(workspace: Path, loops: list[int] | None = None, dry_run: bool = False, imports: list[Path] | None = None,
          now: float | None = None) -> dict:
    now = time.time() if now is None else now
    cfg = load_config(workspace)
    wanted = sorted(set(loops or LOOPS))
    report: list[dict] = []
    state_file = workspace / LEARN_STATE_REL
    learn_state = _read_json(state_file, {})
    idx = load_index(workspace)
    outcomes = sorted(_rows(workspace / OUTCOMES_REL), key=lambda o: (o["ts"], o["id"]))

    def entry(n: int, status: str, **extra: Any) -> None:
        report.append({"loop": n, "name": LOOPS[n], "status": status, **extra})

    # order: 2 (import human feedback), 1 (rebuild lessons from signals), 4/3 (priors and weights), 5 (vocabulary proposals)
    if 2 in wanted:
        if loop_paused(cfg, 2):
            entry(2, "paused", changed=False)
        else:
            good: list[dict] = []
            errors: list[str] = []
            skipped = 0
            for path in imports or []:
                found, errs = sig.import_signals(path)
                errors += [f"{path.name}: {e}" for e in errs]
                keep = [s for s in found if s["kind"] in HUMAN_KINDS]
                skipped += len(found) - len(keep)
                good += keep
            fresh = {s["id"] for s in good} - {s["id"] for s in sig.load_store(workspace)}
            if good and not dry_run:
                sig.write_store(workspace, sig.load_store(workspace) + good)
                sig.add_cache_ignore(workspace)
            entry(2, "imported" if fresh else "no-data", changed=bool(fresh) and not dry_run, new_signals=len(fresh), skipped_non_human=skipped,
                  errors=errors, by_tier={t: sum(1 for s in good if s["tier"] == t) for t in ("medium", "weak") if any(s["tier"] == t for s in good)})
    if 1 in wanted:
        if loop_paused(cfg, 1):
            entry(1, "paused", changed=False)
        else:
            digest = _hash_store(workspace)
            if digest and digest != learn_state.get("signals_hash"):
                if dry_run:
                    entry(1, "would-rebuild", changed=False, signals=len(sig.load_store(workspace)))
                else:
                    result = lessons_mod.rebuild(workspace, now=now)
                    learn_state["signals_hash"] = digest
                    entry(1, "rebuilt", changed=True, version=result["version"], lessons=result["lessons"])
            else:
                entry(1, "unchanged", changed=False)
    consumed = idx["consumed"]
    state = load_state(workspace, idx["current"])
    new = state
    changes: list[dict] = []
    used_ids: dict[str, list[str]] = {}
    for n in (4, 3):
        if n not in wanted:
            continue
        if loop_paused(cfg, n):
            entry(n, "paused", changed=False)
            continue
        fresh_outcomes = [o for o in outcomes if o["id"] not in set(consumed.get(str(n), []))]
        if not fresh_outcomes:
            entry(n, "no-data", changed=False, outcomes=0)
            continue
        new, found_changes = update_state(new, fresh_outcomes, cfg, loops=(n,))
        used_ids[str(n)] = [o["id"] for o in fresh_outcomes]
        if n == 3:
            changes = found_changes
        entry(n, "would-update" if dry_run else "updated", changed=not dry_run, outcomes=len(fresh_outcomes),
              **({"weight_changes": found_changes} if n == 3 else {"paths_tracked": len(new["priors"]["paths"])}))
    if used_ids and not dry_run:
        done = sorted(int(k) for k in used_ids)
        vid = commit_version(workspace, new, done, sum(len(v) for v in used_ids.values()), changes, now) if (changes or "4" in used_ids) else None
        idx = load_index(workspace)
        for k, ids in used_ids.items():
            idx["consumed"][k] = sorted(set(idx["consumed"].get(k, [])) | set(ids))
        _write_json(_dir(workspace) / "index.json", idx)
        for r in report:
            if r["loop"] in done and vid:
                r["version"] = vid
    if 5 in wanted:
        if loop_paused(cfg, 5):
            entry(5, "paused", changed=False)
        else:
            res = _vocabulary(workspace, cfg["vocabulary_min_runs"], dry_run, now)
            entry(5, res.pop("status"), changed=False, **res)
    if not dry_run and any(r["loop"] == 1 and r["status"] == "rebuilt" for r in report):
        _write_json(state_file, learn_state)
    report.sort(key=lambda r: r["loop"])
    return {"status": "ok", "dry_run": dry_run, "version": load_index(workspace)["current"], "loops": report,
            "comparison": arm_stats(outcomes)}

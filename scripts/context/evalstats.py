#!/usr/bin/env python3
"""Noise estimates for the context eval: seeded bootstrap CIs and paired comparison of two runs. Standard library only."""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from pathlib import Path

SEED = 20261206
RESAMPLES = 2000
METRICS = ("hit_rate", "hit_rate_hidden", "precision", "tokens", "lesson_recall", "decision_recall")


def _mean(xs: list[float]) -> float:
    return statistics.fmean(xs)


def bootstrap(values: list[float], n: int = RESAMPLES, seed: int = SEED, alpha: float = 0.05) -> dict | None:
    """Percentile bootstrap CI of the mean over cases (cases are the unit; resampled with replacement)."""
    if not values:
        return None
    rng = random.Random(seed)
    k = len(values)
    means = sorted(_mean([values[rng.randrange(k)] for _ in range(k)]) for _ in range(n))
    lo, hi = means[int(n * alpha / 2)], means[min(n - 1, int(n * (1 - alpha / 2)))]
    return {"mean": round(_mean(values), 4), "lo": round(lo, 4), "hi": round(hi, 4), "n": k}


def row_cis(rows: list[dict]) -> dict:
    """95% CI per metric. Metrics that are None for a case (no strong signal, nothing hidden) are averaged over the cases that have one."""
    out = {}
    for m in METRICS:
        ci = bootstrap([r[m] for r in rows if r.get(m) is not None])
        if ci:
            out[m] = ci
    return out


def paired(a_rows: list[dict], b_rows: list[dict], metric: str, n: int = RESAMPLES, seed: int = SEED) -> dict | None:
    """B minus A on the cases both runs scored, bootstrapped over cases. The CI excluding 0 is the bar for 'real'."""
    a = {r["id"]: r.get(metric) for r in a_rows}
    diffs = [r[metric] - a[r["id"]] for r in b_rows if r.get(metric) is not None and a.get(r["id"]) is not None]
    ci = bootstrap(diffs, n, seed)
    if ci:
        ci["wins"] = sum(d > 1e-9 for d in diffs)
        ci["losses"] = sum(d < -1e-9 for d in diffs)
        ci["ties"] = len(diffs) - ci["wins"] - ci["losses"]
    return ci


def _stage_rows(doc: dict, stage: str | None) -> list[dict]:
    if "stages" in doc:
        picked = [s for s in doc["stages"] if stage in (None, s["stage"])]
        if len(picked) != 1:
            raise ValueError("pass --stage for a multi-stage file")
        return picked[0]["per_case"]
    return doc["per_case"]


def _fmt(ci: dict | None, pct: bool = True) -> str:
    if not ci:
        return "n/a"
    f = (lambda x: f"{x * 100:.1f}%") if pct else (lambda x: f"{x:.0f}")
    return f"{f(ci['mean'])} [{f(ci['lo'])}, {f(ci['hi'])}]"


def table(paths: list[str]) -> str:
    """Markdown rows (one per stage) from multi-stage result files; every number carries its 95% bootstrap CI over cases."""
    lines = ["| Run | Stage | Cases | Hit rate | Hit rate, files the task does not name | Precision | Tokens | Lesson recall (cases) | Leaks |",
             "|---|---|---|---|---|---|---|---|---|"]
    for path in paths:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        for r in doc.get("stages") or [doc]:
            ci = row_cis(r["per_case"])
            n_lesson = ci.get("lesson_recall", {}).get("n", 0)
            lines.append(f"| {r['phase']} | {r['stage']} | {r['n_cases']} | {_fmt(ci.get('hit_rate'))} | {_fmt(ci.get('hit_rate_hidden'))} | "
                         f"{_fmt(ci.get('precision'))} | {_fmt(ci.get('tokens'), False)} | {_fmt(ci.get('lesson_recall'))} ({n_lesson}) | "
                         f"{r['aggregate']['scope_leaks']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Eval noise tools. `table FILE...` prints CI tables; `compare A B` is a paired bootstrap of B minus A.")
    p.add_argument("command", choices=("table", "compare"))
    p.add_argument("files", nargs="+")
    p.add_argument("--stage")
    p.add_argument("--metrics", default="hit_rate,precision,tokens,lesson_recall")
    args = p.parse_args(argv)
    if args.command == "table":
        print(table(args.files))
        return 0
    if len(args.files) != 2:
        print(json.dumps({"status": "error", "error": "compare takes exactly two files"}))
        return 2
    args.a, args.b = args.files
    try:
        a = _stage_rows(json.loads(Path(args.a).read_text(encoding="utf-8")), args.stage)
        b = _stage_rows(json.loads(Path(args.b).read_text(encoding="utf-8")), args.stage)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    print(json.dumps({"status": "ok", "diff": {m: paired(a, b, m) for m in args.metrics.split(",")}}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

# ADLC5 benchmarks — proving efficacy

Benchmarks that support marketing claims. Each must produce a reproducible
artifact committed to `docs/benchmarks/` (results, not anecdotes).

## Suites

1. **Six-case consumer fixture** (existing): `dogfood/consumer/regression.py` +
   `scripts/evaluation/run-case.py`. Tracks: acceptance pass, escaped defects,
   rework count, token/cost, wall-clock. Runs per host × model tier.
2. **Brownfield change task**: apply a bounded feature to a real OSS repo with
   hidden acceptance tests; measure correctness, regression introduced,
   context tokens consumed, time.
3. **Greenfield scaffold**: from empty repo to working feature with tests;
   measure build success, test pass rate, lint clean, PR-ready gate pass.
4. **Resume/recovery**: kill mid-run, resume; measure state correctness and
   duplicate work avoided.
5. **Cost efficiency**: same task across tiers; report $/accepted-feature.
6. **Context retrieval replay** (measured): `adlc5 context eval` replays merged PRs
   at their parent snapshot and scores the implement-stage bundle against the files each PR changed.
   Other stages are not scored yet.

## Results: context retrieval

| Set | Strategy | Hit rate | Waste | Tokens per bundle |
| --- | --- | --- | --- | --- |
| ADLC5, 30 PRs | baseline | 2.6% | 87.5% | 3,802 |
| ADLC5, 30 PRs | learned | **42.3%** | 68.0% | **1,220** |
| Held-out private codebase, 30 PRs | baseline | 0.1% | 99.6% | 13,983 |
| Held-out private codebase, 30 PRs | learned | **31.8%** | 78.5% | **1,079** |

Raw results for the ADLC5 rows: `docs/benchmarks/context-eval/`. The held-out rows are
aggregate only: that codebase is private, so its cases and per-case results are not published.
Per-phase table: [context eval](https://github.com/dango-tech/adlc5/blob/main/docs/context-eval.md).

## Publication

- Raw: `docs/benchmarks/<date>-<suite>.json`
- Summary table in `website/docs/benchmarks.md` + README section.
- Claims only cite measured runs; "pending" stays until M2 (6 runs each).
" 
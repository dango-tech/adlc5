# Large labeled recall set

A bigger, split-up-front eval for the context layer. It replays **61 merged PRs** of this repository (the existing 30-case set in
`dogfood/context-golden/cases.json` is untouched, so older rows stay reproducible). Everything here is off by default for runtime
behavior: it changes only the eval harness and adds data files.

## Why

The 30-case set moves 3 points per case, and ranking changes were tuned and judged on the same cases, then did not hold on held-out
addna. This set adds cases, fixes the tune/held-out split before anyone tunes, and reports a
confidence interval on every number.

## Files

| File | What |
|---|---|
| `dogfood/context-golden/cases-large.json` | 61 cases: task, truth files, `split`, frozen `labels` |
| `scripts/context/evalstats.py` | bootstrap CIs, `table`, paired `compare` |
| `docs/benchmarks/context-eval/*large*` | raw per-case results behind the tables below |

## How a case is labeled

Labels are automatic and frozen in the case file, so they do not change when the code changes.

- **Files**: files the PR modified, deleted or renamed away from (same rule as the old set). Files the PR created are excluded.
- **Lessons**: strong signals (revert, later fix commit, verifier failure) on the truth files, found only in history before the parent commit.
- **Decisions**: the active decision per truth file, from history before the parent commit.
- **Task names files**: truth files the task text spells out (path or file name). The eval also reports *hit rate on files the task does not name*, which is the fairer number.
- **Split**: `heldout` if `sha256(commit) mod 10 < 3`, else `tune`. Decided once, by hash. Adding cases never moves an old one,
  and `--rebuild-cases` keeps existing splits and labels. Today: 44 tune, 17 held-out.

Caveats: truth is "files the PR touched", not "files a perfect agent needed". Labels are automatic, not hand-reviewed. 17 held-out cases
is small, so its intervals are wide. addna is private and was not reachable here; run the same commands against it with `--repo`.

## Rules for using the split

1. Tune and choose on `--split tune` (the default). Never read held-out numbers to pick a change.
2. Run `--split heldout` once per finished candidate and report both.
3. `learned` replays all cases in time order but folds **only tune cases** into the learned state, so held-out truth never reaches the weights.
4. Call a change real only if the paired CI excludes 0:
   `python3 scripts/context/evalstats.py compare OFF.json ON.json --stage plan`

## How to add cases

```bash
git pull   # full history; a shallow clone silently drops older cases
./scripts/adlc5 context eval --cases dogfood/context-golden/cases-large.json --rebuild-cases --limit 200 --strategy baseline --no-write
```

New PR commits get a split and labels; existing cases keep theirs. For another repo add `--repo PATH` and a private `--cases` file.

## Run

```bash
./scripts/adlc5 context eval --cases dogfood/context-golden/cases-large.json --strategy learned --stages all --phase large --split tune
./scripts/adlc5 context eval --cases dogfood/context-golden/cases-large.json --strategy learned --stages all --phase large --split heldout
python3 scripts/context/evalstats.py table docs/benchmarks/context-eval/stages-large-*.json
```

## Baseline (2026-12-06, runtime defaults: decisions, semantics and strong-rank off)

Mean per case with a 95% bootstrap CI (2000 resamples over cases, seeded). `learned` is the shipped strategy; `baseline` sends the always-read constitution.

| Run | Stage | Cases | Hit rate | Hit rate, files the task does not name | Precision | Tokens | Lesson recall (cases) | Leaks |
|---|---|---|---|---|---|---|---|---|
| large-tune | specify | 44 | 21.6% [14.4%, 29.6%] | 22.3% [15.4%, 30.8%] | 21.1% [15.6%, 27.0%] | 1898 [1798, 1992] | 0.0% [0.0%, 0.0%] (23) | 0 |
| large-tune | plan | 44 | 40.4% [30.9%, 50.2%] | 36.0% [26.9%, 46.2%] | 20.4% [15.7%, 25.3%] | 1127 [1049, 1207] | 43.0% [26.3%, 60.4%] (23) | 0 |
| large-tune | tasks | 44 | 36.9% [27.6%, 46.8%] | 32.5% [23.4%, 42.4%] | 28.7% [22.5%, 34.8%] | 1501 [1391, 1610] | 0.0% [0.0%, 0.0%] (23) | 0 |
| large-tune | implement | 44 | 40.4% [30.9%, 50.2%] | 36.0% [26.9%, 46.2%] | 20.4% [15.7%, 25.3%] | 1127 [1049, 1207] | 43.0% [26.3%, 60.4%] (23) | 0 |
| large-tune | verify | 44 | 42.3% [32.5%, 52.1%] | 37.8% [28.0%, 48.6%] | 25.9% [20.5%, 31.6%] | 948 [870, 1027] | 45.7% [29.4%, 62.0%] (23) | 0 |
| large-tune | pr-review | 44 | 42.3% [32.5%, 52.1%] | 37.8% [28.0%, 48.6%] | 25.9% [20.5%, 31.6%] | 948 [870, 1027] | 45.7% [29.4%, 62.0%] (23) | 0 |
| large-heldout | specify | 17 | 18.2% [11.7%, 25.0%] | 17.6% [10.8%, 24.9%] | 28.9% [17.5%, 41.2%] | 1839 [1644, 2031] | 0.0% [0.0%, 0.0%] (11) | 0 |
| large-heldout | plan | 17 | 37.5% [24.9%, 49.4%] | 34.1% [21.0%, 46.5%] | 27.5% [17.5%, 37.8%] | 1054 [911, 1206] | 64.1% [45.5%, 81.8%] (11) | 0 |
| large-heldout | tasks | 17 | 27.6% [18.4%, 38.0%] | 23.8% [14.4%, 34.6%] | 32.6% [21.1%, 44.7%] | 1352 [1162, 1540] | 0.0% [0.0%, 0.0%] (11) | 0 |
| large-heldout | implement | 17 | 37.5% [24.9%, 49.4%] | 34.1% [21.0%, 46.5%] | 27.5% [17.5%, 37.8%] | 1054 [911, 1206] | 64.1% [45.5%, 81.8%] (11) | 0 |
| large-heldout | verify | 17 | 32.2% [20.9%, 44.2%] | 28.4% [16.8%, 40.9%] | 29.9% [19.0%, 41.4%] | 798 [655, 945] | 61.1% [43.5%, 78.3%] (11) | 0 |
| large-heldout | pr-review | 17 | 32.2% [20.9%, 44.2%] | 28.4% [16.8%, 40.9%] | 29.9% [19.0%, 41.4%] | 798 [655, 945] | 61.1% [43.5%, 78.3%] (11) | 0 |
| large-baseline-tune | implement | 44 | 4.5% [1.6%, 8.2%] | 4.8% [1.7%, 8.3%] | 11.4% [5.7%, 18.2%] | 3489 [3283, 3687] | n/a (0) | 0 |
| large-baseline-heldout | implement | 17 | 1.3% [0.0%, 3.2%] | 1.4% [0.0%, 3.3%] | 8.8% [0.0%, 17.6%] | 3506 [3062, 3877] | n/a (0) | 0 |

## Reading it

- **Noise is large.** Tune hit-rate intervals are about +/-10 pp wide on 44 cases, held-out about +/-12 pp on 17. A change under roughly 5 pp is not detectable here unless the paired CI says so.
- **Held-out is not worse than tune** (plan 37.5% vs 40.4%, intervals overlap). The default `learned` ranking holds on cases it did not learn from.
- **Hard files are harder.** For plan, tasks, verify and pr-review, hit rate on files the task does not name is 3 to 5 pp lower than the headline. Specify shows no difference.
- **Specify and tasks have 0% lesson recall by design**: those profiles have no memory sources. That is the clear gap to test next.
- **Lesson recall is higher on held-out** (plan 64% vs 43%) but only 11 held-out cases have a signal; the intervals overlap.
- **Decision recall** is reported only when `ADLC5_DECISIONS=1` (otherwise n/a).

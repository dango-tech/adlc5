# Context eval

Tracks how well each phase of the ADLC5 context layer assembles the files a change actually needed.
Every row replays the same golden set (see `dogfood/context-golden/cases.json`) and scores the bundle against
the files the real change touched. Raw per-case results live in `docs/benchmarks/context-eval/<phase>-<date>.json`.

```bash
./scripts/adlc5 context eval --strategy baseline  --phase baseline --append-report
./scripts/adlc5 context eval --strategy assembler-p0 --phase phase-0 --append-report   # memory off
./scripts/adlc5 context eval --strategy assembler --phase phase-1   --append-report   # lessons, co-change, cards
./scripts/adlc5 context eval --strategy learned --phase phase-2 --append-report         # learning loops, oldest case first
./scripts/adlc5 context eval --strategy learned --stages all --phase stages --append-report  # one row per stage, same cases
```

## Definitions

- Golden set: up to 30 most recent merged PR commits of this repository (subject contains `(#NN)`).
  Task = commit subject + body (trailers stripped). Snapshot = the parent commit, extracted with `git archive`,
  so a bundle sees only what existed then. Truth = files the commit modified, deleted or renamed away from
  (files it created cannot exist in the snapshot and are excluded), minus lockfiles, binaries/SVG and generated output.
- Baseline: baseline = the always-read constitution with no ranking: AGENTS.md, CLAUDE.md, README.md and every file under .agents/ that exists in the snapshot (core/guides/repository-context.md, Retrieval order step 1). Repo-history cases have no feature state, so no INDEX/handoff files exist. Whole files are counted at bytes/4 tokens.
- Assembler: `adlc5 context assemble --stage implement --task <task>`; token estimate is bytes/4 everywhere.
- Hit rate = truth files present in the bundle / truth files. Precision = bundle files in truth / bundle files.
  Waste = bundle tokens from files outside truth / bundle tokens. Citations = items with an existing path and valid
  line range. Leaks = items outside the workspace or denied by persona `memory_deny` (must be 0).
  Lesson recall: of the strong signals (reverts, later fix commits, verifier/CI failures) recorded in history up to and including
  the snapshot parent that touch a case's truth files, the share surfaced in the bundle as lesson items citing that commit.
  Null (n/a) for a case with no such signal; the table shows the mean over cases that have one and how many those are.
- No future leakage: for each case, signals are harvested only from history reachable from the parent commit (the case commit
  and anything later are never read). The run aborts if a signal cites a commit outside that history or dated after it.
- `assembler-p0` replays Phase 0 (memory sources disabled) so earlier rows stay reproducible.
- Hit rate (later half) = hit rate over the more recent half of the cases by commit time (15 of 30). A learner has seen at least
  15 earlier cases there, so this is the number to read for "does learning help once it has data"; the first half is mostly
  defaults. It is reported for every row so the phases stay comparable.
- `learned` (Phase 2): cases run oldest first. For case i the retrieval weights and path priors come only from cases before i,
  starting from the defaults, with one update step per earlier case capped at 10% per weight (`core/context-learning.json`,
  consumer override ignored so the replay is reproducible). Loops 3 and 4 run; the lesson loop uses the same snapshot history as
  phase 1. A case's truth is read only to score it and is folded into the state after it; the run aborts if a case it learned from
  is not in the history before the snapshot. Nothing from case i, or from any later case, reaches case i.
- Holdout comparison: every `learned` case is also scored with the previous weights version (the state one update earlier, which
  is what 10% of live runs use) and with the defaults (the phase-1 behaviour, which `learned` must reproduce when nothing is
  learned). The JSON `aggregate.arms` holds all three; `per_case[].previous` and `.default` hold the per-case metrics.
- Table values are per-case means.

## Caveats

Truth is "files the PR touched", not "files a perfect agent needed". PR bodies are written after the fact and often
name files, which makes tasks easier than an unseen request. The set is one repository, small, and mostly framework
code and docs. Treat deltas between phases as directional, and prefer adding external case files (`--cases`).

## Phase 1 notes

Hit rate did not move: lessons only annotate files the bundle already ranks, and this repository's history is short (about 60
commits), so co-change pairs seen twice before a snapshot are rare. The gains are in waste and tokens (card-only excerpts)
and in lesson recall, which is bounded by what ranking already surfaces. Lesson recall is measured over the cases that have a
strong signal on a truth file; the other cases report n/a rather than 0.

## Phase 2 notes

Phase 2 re-ranks with learned per-source weights and per-path usefulness priors. Compared with phase 1 on the same 30 cases
(mean hit 35.9%, later half 33.1%, precision 17.4%, 1178 tokens): `learned` reaches hit 42.3%, later half 41.0%, precision
20.2%, waste 68.0%, 1220 tokens, lesson recall 49.8% (20 cases), citations 100%, leaks 0. Case by case the learned bundle
finds more truth files in 12 cases, fewer in 4 and the same in 14.

Holdout comparison (same cases, same temporal split): the previous version scores hit 42.8% / later half 41.0% / precision 20.4%,
essentially the same as the current one. The adjacent versions differ by less than one case, so most of the gain over the defaults
appears within the first few updates and then plateaus; there is no sign of a version regressing. Ablation while building it
(not separate rows): priors alone 40.0% hit, weights alone 39.3%, both 42.3%.

Read these gains with care:

- Thirty cases from one repository (framework code and docs). One case moves the mean by about 3 points.
- The learning protocol is leak-free (tested), but the design itself was tuned while looking at this set: the weight objective was
  switched to "used bundle items" and the `prior` weight was made configuration only after an earlier variant lost to phase 1.
  A fresh set (`--cases`) is needed to confirm the gain; treat the number as an upper bound.
- The loops learn from touched files only. A source that is rarely right but ranks the one needed file is down-weighted anyway.
  Mean tokens rose 4% over phase 1 (1178 to 1220).
- Lesson recall is bounded by what ranking surfaces, as in phase 1.

## Phase 3 notes

Phase 3 adds external adapters (see [context-assembler.md](../core/guides/context-assembler.md#external-sources-phase-3)).
It is a no-regression row. The golden set's repository-history cases have no `.adlc5/context/adapters.json`, so no adapter
is consulted, and the run reproduces phase 2 exactly: hit 42.3%, precision 20.2%, waste 68.0%, 1220 tokens. The added Linear
profile entry applies only to specify and plan, and neither is in this eval's stages. Real gains from adapters need
cases that have an external source, and none are in this set.

## Held-out check: addna

The phase-2 design was tuned while looking at the golden set from this repo, so it was re-checked on a set it never saw:
the 30 most recent merged PRs of the private `addna` consumer repository (snapshot `main` at 164d7f0), same rules
(parent-commit snapshot, files modified as truth, temporal split for `learned`). addna is private, so only aggregate
rows are published here; the case list and per-case results stay outside this repository.

```bash
./scripts/adlc5 context eval --repo /path/to/addna --cases /private/addna-cases.json --rebuild-cases --limit 30 \
  --strategy learned --out-dir /private/out --report /private/report.md --append-report
```

| Phase | Strategy | Date | Cases | Hit rate | Hit rate (later half) | Precision | Waste | Mean tokens | Lesson recall | Citations | Leaks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | baseline | 2026-12-01 | 30 | 0.1% | 0.3% | 0.0% | 99.6% | 13983 | n/a | 100.0% | 0 |
| phase-0 | assembler-p0 | 2026-12-01 | 30 | 26.9% | 27.0% | 13.3% | 87.5% | 3420 | n/a | 100.0% | 0 |
| phase-1 | assembler | 2026-12-01 | 30 | 26.9% | 27.0% | 13.3% | 79.6% | 1408 | 21.1% (24 cases) | 100.0% | 0 |
| phase-2/3 | learned | 2026-12-01 | 30 | 31.8% | 31.7% | 14.9% | 78.5% | 1079 | 23.9% (24 cases) | 100.0% | 0 |

The learning gain holds on unseen data: +4.9 pp hit rate over phase 1 (+6.4 pp on adlc5), with 23% fewer tokens.
The previous-weights holdout arm scores 32.7%, so most of the gain comes from the first updates, as on adlc5.
Absolute hit rates are lower than on adlc5, likely because addna is a larger product codebase (not verified per case).
The baseline sends the always-read constitution (about 14k tokens on addna) and almost never contains a changed file.

## Results

| Phase | Strategy | Date | Cases | Hit rate | Hit rate (later half) | Precision | Waste | Mean tokens | Lesson recall | Citations | Leaks | vs baseline |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | baseline | 2026-12-01 | 30 | 2.6% | 4.3% | 6.7% | 87.5% | 3802 | n/a | 100.0% | 0 | - |
| phase-0 | assembler-p0 | 2026-12-01 | 30 | 35.9% | 33.1% | 17.7% | 79.3% | 3115 | n/a | 100.0% | 0 | hit +33.3 pp, waste -8.2 pp, tokens -18% |
| phase-1 | assembler | 2026-12-01 | 30 | 35.9% | 33.1% | 17.4% | 69.3% | 1178 | 44.4% (20/30 cases) | 100.0% | 0 | hit +33.3 pp, waste -18.3 pp, tokens -69% |
| phase-2 | learned | 2026-12-01 | 30 | 42.3% | 41.0% | 20.2% | 68.0% | 1220 | 49.8% (20/30 cases) | 100.0% | 0 | hit +39.7 pp, waste -19.5 pp, tokens -68% |
| phase-3 | learned | 2026-12-01 | 30 | 42.3% | 41.0% | 20.2% | 68.0% | 1220 | 49.8% (20/30 cases) | 100.0% | 0 | hit +39.7 pp, waste -19.5 pp, tokens -68% |

<!-- per-stage:start -->
## Per-stage results

Strategy `learned`, 30 cases, 2026-12-04. Truth is the same for every stage: the files each PR changed.
*Reachable hit rate* counts only truth files the stage's profile can return (stages without `code`/`test` sources
read markdown/YAML only), so a low plain hit rate for Specify is by design, not a ranking miss.

| Stage | Budget | Hit rate | Reachable hit rate (cases) | Precision | Waste | Mean tokens | Leaks |
|---|---|---|---|---|---|---|---|
| specify | 4000 | 19.4% | 45.5% (26) | 21.2% | 72.4% | 1954 | 0 |
| plan | 6000 | 42.3% | 42.3% (30) | 20.2% | 68.0% | 1220 | 0 |
| tasks | 3000 | 31.8% | 31.8% (30) | 26.8% | 70.2% | 1773 | 0 |
| implement | 8000 | 42.3% | 42.3% (30) | 20.2% | 68.0% | 1220 | 0 |
| verify | 4000 | 35.7% | 35.7% (30) | 23.1% | 64.7% | 1065 | 0 |
| pr-review | 4000 | 35.7% | 35.7% (30) | 23.1% | 64.7% | 1065 | 0 |
<!-- per-stage:end -->

### Per-stage notes

- Implement reproduces the phase-2 row exactly (42.3%), so the per-stage harness matches the main eval.
- Plan now uses the memory sources (lessons, co-change, cards) with k 14. Before (no memory, k 10): hit 34.1%, precision 22.9%,
  waste 73.9%, 2100 tokens, lesson recall 0%. Memory alone (k 10): 35.7%, 1065 tokens. Memory and k 14: 42.3%, 1220 tokens, lesson
  recall 49.8%. Cards are compact, so more items cost fewer tokens. Plan and implement now return the same bundle in this eval
  because the cases have no feature state; with a feature, implement adds the story pack and a larger budget.
- Tasks still has no memory sources and scores 31.8% at 1773 tokens. It is the remaining stage to try the same change on.
- Specify reads docs only. Of the files PRs changed, it found 45.5% of the markdown/YAML ones (26 of 30 cases had any).
- Verify and pr-review share one profile here, so their rows are identical. Their bundles are the smallest (1065 tokens).
- Truth is code-change files for every stage. That is a fair target for implement and verify, a proxy for plan and tasks, and only
  a rough one for specify, whose real output is requirements, not a diff.

## Ontology phase 1 (no-regression row)

Phase 1 adds the ontology (`core/ontology.default.yaml`, `adlc5 context ontology ...`, a draft `.agents/ontology.yaml`) and moves the
import resolver from `assemble.py` into `sources.py`. It does not change ranking, so it is a no-regression row. Raw results:
`docs/benchmarks/context-eval/stages-ontology-p1-2026-12-04.json`.

Same 30 cases, strategy `learned`, all stages. Hit rate and tokens match a clean checkout of the parent commit (936c1af) run on the
same day, so phase 1 moves nothing: plan and implement 40.8% / 1148 tokens, verify and pr-review 34.1% / 998, specify 19.4% / 1954,
tasks 31.8% / 1773, leaks 0 in every stage.

These are lower than the 12-04 per-stage table above for plan, implement and verify (42.3% -> 40.8%, 35.7% -> 34.1%, about half a case).
A clean parent checkout shows the same drop today, so the difference comes from the replay environment, not from this change. The cause was
not investigated. Compare phase 2 and later rows against this row, not the table above.

## Ontology phase 2 (no-regression row)

Phase 2 adds typed graph facts: `call` edges in `dependency-graph.json`, import-derived `tests` facts and `part_of` through component
`paths`. The ranking graph walk reads `import` edges only, so ranking does not change. Raw results:
`docs/benchmarks/context-eval/stages-ontology-p2-2026-12-04.json`.

Same 30 cases, strategy `learned`, all stages. Every number equals the phase 1 row: plan and implement 40.8% / 1148 tokens, verify and
pr-review 34.1% / 998, specify 19.4% / 1954, tasks 31.8% / 1773, leaks 0 in every stage.

## Semantic layer (opt-in, not enabled)

Phase 3 adds `adlc5 context semantics ...` and, with `ADLC5_SEMANTICS=1`, appends each code file's docstring text to its BM25 search
text. Raw results with it on: `docs/benchmarks/context-eval/stages-semantics-on-2026-12-05.json`. Same 30 cases, strategy `learned`.

| Stage | Hit rate before | Hit rate with semantics | Tokens before | Tokens with semantics |
|-------|-----------------|-------------------------|---------------|-----------------------|
| specify | 19.4% | 19.4% | 1954 | 1954 |
| plan, implement | 40.8% | 38.1% | 1148 | 1117 |
| tasks | 31.8% | 32.6% | 1773 | 1645 |
| verify, pr-review | 34.1% | 32.3% | 998 | 1032 |

Leaks stay 0. Plan and verify lose 2 to 3 points, which breaks the rule of no hit-rate drop, so the flag stays off. The likely cause is
that docstring words lengthen every file's search text and dilute the path and symbol matches that already work. Phase 4 tests
semantics as its own score with a small weight instead of extra words in the same index. The default run is unchanged from the phase 2 row.

## Phase 4: why phase 3 looked wrong, and what changed

Phase 3 lost 2 to 3 points, against expectations. Findings:

- **The signal helps ranking.** Truth code files had a median rank of 240 without docstring text, 96 merged into the search text, 20 with a separate score.
- **The merge was the problem.** End-to-end replay, 30 cases, plan / verify hit rate:

| Variant | Plan | Verify |
|---------|------|--------|
| Off | 40.8% | 34.1% |
| Docstring words merged into the text (phase 3) | 38.1% | 32.3% |
| Separate score on its own scale, weight 0.5 / 1.0 | 31.6% / 30.6% | 29.0% / 25.3% |
| Separate score on the BM25 scale, weight 0.25 / 0.5 / 1.0 | 40.2 / 41.3 / 40.5% | 34.7 / 34.1 / 36.1% |

  Scaling the docstring score by its own maximum makes the best docstring match look like a perfect match whatever it is, so wrong code
  files push out right docs. Adding it on the same scale does not.
- **Precision is the limit.** Taking the top 10 files per case by score alone, plain search picks 14 code files in 300 slots (64% right).
  Docstrings raise that to 188 picks at weight 1.0, but only 15% are right. First docstring lines are too generic to choose a file.
- **The eval caps the gain.** 62 of 234 truth files are code and 99 are docs, so a perfect code signal adds at most about 19 points. With 30
  cases, one case moves the mean by up to 3 points.
- **Eval bug fixed.** A replay snapshot has no `.agent-cache/`, so a cache-only flag would have done nothing. The eval now builds the
  semantics cache in each snapshot when the flag is on.
- **Model-written summaries: tested in the pilot below.**

Phase 4 ships the calibrated weight (`semantics.WEIGHT = 0.5`) and makes `calls` edges order the graph walk's neighbours (files a seed
really calls come before files it only imports, before the six-neighbour cap). Raw results:
`docs/benchmarks/context-eval/stages-p4-calls-2026-12-05.json` (calls only) and `stages-p4-calls-sem-2026-12-05.json` (calls and semantics).

| Stage | Phase 2 | Calls order | Calls order and semantics |
|-------|---------|-------------|---------------------------|
| specify | 19.4% / 1954 | 19.4% / 1954 | 19.4% / 1954 |
| plan, implement | 40.8% / 1148 | 40.8% / 1148 | 41.3% / 1148 |
| tasks | 31.8% / 1773 | 31.8% / 1773 | 31.6% / 1745 |
| verify, pr-review | 34.1% / 998 | 34.1% / 998 | 34.1% / 1023 |

Leaks 0. Call ordering changes nothing on this set, because few seeds import more than six files. Semantics move plan by +0.5 and tasks by
-0.2, which is noise. The flag stays off by default: it needs a built cache and shows no gain here.


## Phase 5 notes: decision memory with end dates (pilot)

A `decisions` source (`scripts/context/decisions.py`, off by default, `ADLC5_DECISIONS=1` to try it). A fact says what was decided the last
time a file changed: `subject` (the file), `value` (the PR subject), `detail` (first body line), `valid_from`, `invalid_at`, `recorded_at`,
`superseded_by`, `commit`. The ontology relation `decided` is marked `max: 1`, so a newer decision about a file ends the older one. A revert
and a `Supersedes: #N` line end the facts they undo. Facts are never deleted. `assemble` reads only active facts (`invalid_at` unset or after
the case date), adds at most 2 decision cards for files already in the bundle, and makes no model call. Plain JSON, standard library only,
built from git history by `context decisions build`. Extraction is rule-based from PR commits; model-proposed facts can only be imported
offline (`decisions import`).

The eval builds the store in each snapshot from history up to the parent commit and aborts if a fact cites a later commit. Same 30 cases,
`--strategy learned --stages plan,verify`. Raw results: `docs/benchmarks/context-eval/stages-decisions-{off,on}-2026-12-05.json`.

| Gate | Off | On | Result |
|------|-----|----|--------|
| Stale decision items in bundles | n/a | 0 of 43 per stage | pass |
| Lesson recall, plan (10 cases) | 25.0% | 25.0% (+0.0 pp, gate +5 pp) | **fail** |
| Hit rate, plan | 40.8% | 40.8% | pass |
| Hit rate, verify | 34.1% | 34.1% | pass |
| Mean tokens, plan | 1148 | 1211 (+5.5%) | pass (max +10%) |
| Mean tokens, verify | 998 | 1061 (+6.3%) | pass (max +10%) |
| Leaks | 0 | 0 | pass |

The store at HEAD holds 137 facts and 61 are ended, so supersession does fire. 43 decision cards appear per stage (30 cases). The default
stays off because lesson recall did not move. Why: a decision card only annotates a file the bundle already holds, so it adds no new files
(hit rate unchanged), and lesson recall counts cards that cite a fix or revert commit, which a "last decision about this file" card rarely
does. This repository has about 50 commits, so only 10 of 30 cases have a strong signal to recall. Next try: let a decision card also carry
the fix and revert commits for its file, or extract decisions from fix PR bodies with a cheap-tier model offline.

### Second attempt: fix and revert commits on the decision card

Each fact now keeps the most recent fix and revert commits that touched its file (`fixes`, carried forward when a new decision ends the
old one), and the card cites them. Same 30 cases, raw results `stages-decisions-on-fixes-2026-12-05.json`.

| Gate | Off | On | Result |
|------|-----|----|--------|
| Stale decision items | n/a | 0 | pass |
| Lesson recall, plan | 25.0% | 25.0% (+0.0 pp, gate +5 pp) | **fail** |
| Hit rate plan / verify | 40.8% / 34.1% | 40.8% / 34.1% | pass |
| Tokens plan / verify | 1148 / 998 | 1211 / 1061 (+5.5% / +6.3%) | pass |
| Leaks | 0 | 0 | pass |

No change at all. The whole history holds 15 strong signals on 15 files; 23 of 137 facts carry a fix or revert commit, but a decision card
is only added for a file the bundle already ranks, and lessons already cover those files. Recall is capped by which files ranking reaches,
not by how they are described. Extracting decisions from fix-PR bodies would not change that, since it adds text for the same files, so it
was not run. Reaching more strong-signal files means widening what the bundle selects, which is a ranking change and belongs to its own
eval. Default stays off. A larger history (the addna held-out set) is the better place to test recall again.

### Third attempt: strong-signal ranking (plan only)

Ranking change, not a card change. With `ADLC5_STRONG_RANK=1`, on the plan stage, a candidate file's score is multiplied by
`1 + min(0.75, 0.25 x n)`, where n is the number of distinct strong commits (fix, revert, verifier failure) that touched it. Strong signals
come from git history and verifier results only. Pulling in files that were repaired together with a seed (`ADLC5_STRONG_LINKS`) is built but
off: it lowered hit rate and recall. Off by default. Same 30 cases, `--strategy learned --stages plan,verify`, full history (this clone was
deepened from 50 to 76 commits, so the earlier shallow numbers are not comparable: 20 of 30 cases now have a strong signal, not 10).
Raw results: `stages-strong-{off,decisions-only,on}-2026-12-06.json`.

| Gate | Off | Decisions on | Decisions + strong rank | Result |
|------|-----|--------------|-------------------------|--------|
| Stale decision items | n/a | 0 | 0 | pass |
| Lesson recall, plan (20 cases) | 49.8% | 54.3% | 55.3% (+5.5 pp vs off) | pass (gate +5 pp) |
| Hit rate, plan | 42.3% | 42.3% | 43.2% | pass |
| Hit rate, verify | 35.7% | 35.7% | 35.7% | pass |
| Mean tokens, plan | 1220 | 1289 | 1269 (+4.0%) | pass (max ~6%) |
| Mean tokens, verify | 1065 | 1128 | 1128 (+5.8%) | pass |
| Leaks | 0 | 0 | 0 | pass |

Caveats. Decisions alone already give +4.5 pp on full history, so strong rank adds only +1.0 pp over it. The recall gate is cleared by 0.5 pp
on 20 cases, which is within noise. Applying it to verify lowered verify hit rate 35.7% to 34.0% and raised tokens +11%, so it is plan only; that
choice and the boost size were made on these same 30 cases. Treat it as unproven until the addna held-out set agrees. Default stays off.

### Pilot: model-written file summaries (2026-12-06)

One sentence per code file (137 files, `dogfood/context-golden/summaries.json`, written by Claude from the files) stored as tier 1
descriptions in each replay snapshot. Run: `ADLC5_SEMANTICS=1 ADLC5_SUMMARIES=1 context eval --strategy learned --stages all`.
Raw: `docs/benchmarks/context-eval/stages-pilot-summaries-2026-12-06.json`.

| Stage | Calls order | Calls and docstrings | With summaries |
|-------|-------------|----------------------|----------------|
| specify | 19.4% / 1954 | 19.4% / 1954 | 19.4% / 1954 |
| plan, implement | 40.8% / 1148 | 41.3% / 1148 | 42.0% / 1066 |
| tasks | 31.8% / 1773 | 31.6% / 1745 | 36.0% / 1579 |
| verify, pr-review | 34.1% / 998 | 34.1% / 1023 | 37.5% / 998 |

Hit rate / mean tokens. Leaks 0. Lesson recall unchanged (0.20 plan, 0.20 verify).

- **Real lift, and fewer tokens.** Tasks +4.4 points, verify +3.4, plan +0.7, with equal or lower tokens.
- **Optimistic upper bound.** The summaries were written from today's files and applied to older snapshots, so they know what the
  files became. The 30 cases are the same PRs the repo's history is made of. Treat the gain as a ceiling.
- **Eval cap still applies.** Only 62 of 234 truth files are code, so most of the gap is docs.
- **Stays off by default.** A fair test needs summaries written per commit, which needs a model call at build time.


### Fourth attempt: longer decision history and model-written reasons (2026-12-06)

Two changes to the decisions source, both off by default. (1) `ADLC5_DECISION_KEEP=3` holds up to 3 active decisions per file, and
`ADLC5_DECISION_SHOWN=3` lists them on the card. (2) `decisions why --file` imports model-written reasons ("because ...") keyed by commit,
stored in `.agent-cache/context/decision-why.json`; the card shows them, and `ADLC5_DECISION_SEARCH=1` adds the decision text to a file's
ranking text at `ADLC5_DECISION_WEIGHT` (own BM25 pass). The 42 reasons in `dogfood/context-golden/decision-why.jsonl` were written by Claude
from each commit's own message only, and the eval gives a snapshot only the reasons for commits reachable from its parent. Same 30 cases, full
history, `--strategy learned`. Raw: `stages-decisions-*-2026-12-06.json`.

| Variant | Plan hit | Plan tokens | Plan lesson recall (20 cases) | Verify recall | Stale | Leaks |
|---------|----------|-------------|-------------------------------|---------------|-------|-------|
| Off | 42.3% | 1220 | 49.8% | 47.7% | n/a | 0 |
| Decisions on (PR 70) | 42.3% | 1289 | 54.3% (+4.5 pp) | 48.7% | 0 | 0 |
| Keep 3, show 3 | 42.3% | 1292 | 54.3% | 48.7% | 0 | 0 |
| Keep 3, show 3, with reasons | 42.3% | 1294 | 54.3% | 48.7% | 0 | 0 |
| ...and decision text in ranking, weight 0.5 | 36.6% | 1383 | 44.8% | 48.7% | 0 | 0 |
| ...weight 0.1 / 0.25 (all text) | 41.7% / 42.3% | 1283 / 1263 | 51.0% / 51.0% | n/a | 0 | 0 |
| ...weight 0.25, reasons only (`ADLC5_DECISION_WEIGHT=0.25 ADLC5_DECISION_WHY_ONLY=1`) | 42.8% | 1274 | 54.3% | n/a | 0 | 0 |

Result: **no gain over PR 70.** Longer history and reasons on the card change nothing, for the reason found before: a card only annotates files
ranking already selected, so recall depends on ranking, not on the card text. Putting the text into ranking either hurts plan (weight 0.5, 0.1,
0.25 with all text) or ties (reasons only: hit +0.5 pp, recall unchanged). The best variant adds 0.0 pp recall over decisions alone, so the +5 pp gate
is not met. The weight and variant sweep (F, G, H) used these same 30 cases, so even its +0.5 pp hit rate is not evidence. No held-out run was made,
because no variant earned one; the sibling thread's larger labeled set is the place to retest. Stays off by default.

Recheck on the larger labeled set (`cases-large.json`, tune split only, 44 cases, plan stage, 2026-12-07). The held-out split was not run: no
variant showed a gain on tune, so none earned a held-out report. Raw: `large-tune-*-2026-12-07.json`.

| Variant | Hit | Tokens | Lesson recall (23 cases) | Stale | Leaks |
|---------|-----|--------|--------------------------|-------|-------|
| Off | 40.4% | 1127 | 43.0% | n/a | 0 |
| Decisions (PR 70) | 40.4% | 1189 | 43.0% | 0 | 0 |
| Keep 3, reasons, reasons-only ranking 0.25 | 40.2% | 1209 | 43.0% | 0 | 0 |

On this set decisions memory itself adds 0.0 pp recall (the +4.5 pp on the 30-case set did not carry over), and the new variants add nothing more.

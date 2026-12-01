# Context eval

Tracks how well each phase of the ADLC5 context layer assembles the files a change actually needed.
Every row replays the same golden set (see `dogfood/context-golden/cases.json`) and scores the bundle against
the files the real change touched. Raw per-case results live in `docs/benchmarks/context-eval/<phase>-<date>.json`.

```bash
./scripts/adlc5 context eval --strategy baseline  --phase baseline --append-report
./scripts/adlc5 context eval --strategy assembler --phase phase-0   --append-report
./scripts/adlc5 context eval --strategy assembler --phase phase-1   --append-report   # lessons, co-change, cards
./scripts/adlc5 context eval --strategy assembler-p0 --phase phase-0 --no-write          # reproduce phase 0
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

## Results

| Phase | Strategy | Date | Cases | Hit rate | Precision | Waste | Mean tokens | Lesson recall | Citations | Leaks | vs baseline |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | baseline | 2026-12-01 | 30 | 2.6% | 6.7% | 87.5% | 3802 | n/a | 100.0% | 0 | - |
| phase-0 | assembler | 2026-12-01 | 30 | 35.9% | 17.7% | 79.3% | 3115 | n/a | 100.0% | 0 | hit +33.3 pp, waste -8.2 pp, tokens -18% |
| phase-1 | assembler | 2026-12-01 | 30 | 35.9% | 17.4% | 69.3% | 1178 | 44.4% (20/30 cases) | 100.0% | 0 | hit +33.3 pp, waste -18.3 pp, tokens -69% |

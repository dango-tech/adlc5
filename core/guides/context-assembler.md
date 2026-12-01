# Context assembler

`adlc5 context assemble` returns the smallest cited bundle a stage needs for a task.
It is deterministic and local: BM25 ranking in pure Python, a one-hop walk over the
repository index, no model calls and no vectors.

```bash
./scripts/adlc5 context assemble --stage implement --task "Fix invoice rounding" --workspace .
./scripts/adlc5 context assemble --stage implement --feature billing --story-id US-1 --path src/invoice.py --format markdown
```

Inputs: `--stage` (specify, plan, tasks, implement, verify, pr-review), `--task`
and/or `--feature`/`--story-id`, repeatable `--path` hints, `--budget` (tokens),
`--workspace`, `--format json|markdown`. MCP tool: `adlc5_context_assemble`.

## What it retrieves

- Markdown/YAML chunks (split by heading or 40-line window) from `AGENTS.md`, `.agents/`,
  specs, `docs/adr/`, `wiki/`, `docs/`, other tracked docs, and the active feature's
  `.adlc5/{feature}/` artifacts, ranked by BM25 over title, path and body.
- Code and test cards (path plus symbol names, no body) from `.agent-cache/` when it exists,
  otherwise from an in-memory index build. Paths named in the task or passed with `--path`
  are boosted; the top code hits are seeds for a one-hop walk over imports, importers and
  `test-map.json`. Neighbors score half of their seed.

## Bundle contract

Each item matches [context-item.schema.json](../context-item.schema.json): `id, source, path,
lines?, title, card (<=120 chars), text?, tokens, score, scope, why`. Every item has a path
(and a line range for slices), so citation rate is 100%. Tokens are estimated as bytes/4.

- Required items for implement, verify and pr-review with a feature are the story, the code
  spec (or `change.md`) and `spec-handoff.md`, the same set as `adlc5 pack`. They are never
  trimmed; if they exceed the budget the bundle reports `required_over_budget`.
- Optional items fill the stage `k` and `budget_tokens` by score (at most two chunks per file).
  Items that did not fit are listed under `omitted` with their citation to retrieve on demand.
- Scope is enforced by the assembler, never by prompt. Dropped before ranking: files outside the
  workspace or reached through symlinks, secret-looking files, other features' artifacts, and
  paths the stage persona may not read (`memory_deny`, `memory_allow` for feature artifacts, and
  repo-wide dot-directory rules such as `.qa/`). `dropped_by_scope` reports counts only.

## Profiles

`core/personas.yaml` `context_profiles` sets `sources`, `k` and `budget_tokens` per stage (a step id
key overrides its stage). Defaults: specify 4000, plan 6000, tasks 3000, implement 8000, verify 4000,
pr-review 4000. `--budget` overrides the budget for one call.

Memory sources (`lessons`, `cochange`, `cards`) are on for implement, verify and pr-review. `--disable lessons,cochange,cards`
reproduces the Phase 0 bundle exactly.

## Signals, lessons and cards (Phase 1)

```bash
./scripts/adlc5 context signals harvest [--until REV] [--import pr-bot.jsonl]   # -> .agent-cache/context/signals.jsonl (gitignored)
./scripts/adlc5 context lessons rebuild [--half-life-days 90]                    # rule-built, versioned
./scripts/adlc5 context lessons rollback | list | propose --import C.jsonl | approve --id ID | reject --id ID
./scripts/adlc5 context cards build [--import-cards CARDS.jsonl]                 # -> .agent-cache/context/cards.json
./scripts/adlc5 context assemble --stage implement --task "..." --feature NAME --log-usage
```

- **Signals** ([schema](../context-signal.schema.json)) come from git history (reverts, fix commits mapped to files and changed
  lines, co-change pairs), `.adlc5/*/telemetry/events.jsonl` (verifier and gate failures that name files, rework), and an
  external JSONL import (`--import`, one `{kind, path, ts, commit?, subject?, reason?}` per line, for example pr-bot outcomes).
- **Honesty tiers.** strong: revert within 14 days, a fix commit, CI or verifier failure after the agent said done. medium: human
  edit or dismiss with a reason, cited in a merged diff, a later revert. weak: the agent said fixed or accepted. Weights are
  computed by rule from tier and kind; an importer may lower a tier, never raise it, and weak signals never raise confidence.
  Co-change is structural (weak) and is used only for ranking, never for confidence.
- **Lessons** are one "risky file" card per path that has at least one strong signal ("reverted 2026-03-04: subject (sha)").
  Confidence = 1 - product(1 - weight x decay) over strong and medium evidence, capped at 0.95; decay halves every half-life
  (default 90 days) since the later of the evidence and the last time the lesson was surfaced, so unused lessons fade and drop
  below 0.2. Each rebuild writes a new version (`v0001`...); `rollback` returns to the previous one.
- **Guardrails.** A model never writes in-force context or a confidence. `lessons propose` stores candidates as `proposed`
  with null confidence; they enter force only when a rule confirms them (strong evidence on the same path, at the next rebuild)
  or a person runs `approve` (confidence fixed by rule at 0.5).
- **In bundles.** `lessons` adds up to three lesson items for selected files and their graph or co-change neighbours (source
  `lessons`, citing the path and `commits`); they fit the token budget but do not count toward `k`. `cochange` boosts files that
  historically change with the top-ranked files (0.2 + 0.1 x count of the seed score, at most 0.6) and adds them as cards when
  missing. Scope is enforced as before: citations stay 100% and leaks 0.
- **Cards.** The cache is keyed by file content hash. The default card is deterministic (first heading plus first sentence,
  at most 120 chars). A host's cheap-tier model (the Librarian agent) can supply better ones via `--import-cards` (stored
  `origin: model`, accepted only when the hash still matches, descriptions only). Beyond the fourth item, non-required excerpts
  are sent as a card with their citation instead of text.
- **Waste logging.** `--log-usage --feature NAME` appends bundle tokens and item count to the feature usage ledger through
  `usage-ledger.py record` (`extra.context_bundle`; model id `context-assembler`, zero tokens, so it appears as unpriced).

## Learning loops (Phase 2)

```bash
./scripts/adlc5 context assemble --stage implement --task "..." --record-run          # run + candidates -> .agent-cache/context/runs.jsonl
./scripts/adlc5 context outcome record --run-id ID --diff-base REF                     # what the merged diff touched (or --path P ...)
./scripts/adlc5 context learn [--loop N] [--dry-run] [--import feedback.jsonl]         # one command runs the loops
./scripts/adlc5 context weights show | rollback | pause --loop N|all | resume --loop N|all
./scripts/adlc5 context assemble --stage pr-review --diff-base origin/main --task "PR title" --format markdown
```

| Loop | Learns | From | Writes |
|------|--------|------|--------|
| 1 | lesson confidence | strong and medium signals (outcomes) | a new `lessons` version (skipped when signals are unchanged) |
| 2 | human feedback | `--import` JSONL: `dismiss` with a reason, `human_edit`, `cited` (medium tier at most), `agent_accept` (weak) | signals store |
| 3 | retrieval weights | outcomes: a bundle item whose path a merged diff touched counts as used | a weights version |
| 4 | path usefulness priors | outcomes: touched share of every path that was in a bundle or a BM25/graph candidate, with a half-life | the same weights version |
| 5 | vocabulary | query terms that matched nothing | `.agent-cache/context/vocabulary-proposals.json`, proposals only |

- **Weights.** Per stage profile, a multiplier per source: `bm25_docs`, `bm25_code`, `graph`, `cochange`, `lessons`, `prior`
  (the presentation cards of Phase 1 compact output and have no ranking weight). All start at 1.0, so with nothing learned the
  bundle is exactly the Phase 1 bundle. Loop 3 compares, per source, the share of its bundle items that were used with the share
  over all bundle items and moves that source's factor toward it, **at most 10% per update cycle, per weight**; factors stay within
  0.5x-2.0x of the base weight. The `prior` strength is configuration only (learning it is circular).
- **Priors.** A path's usefulness is its decayed touched rate over times it was in a bundle or a candidate, smoothed toward the
  global rate. It multiplies the score by up to 1 +/- 0.3 x `prior` weight. Counts halve every `prior_half_life_days` (default 90), so
  stale paths fade back to neutral; priors need 10 observations before they affect ranking. Explicit path hints are never re-ranked.
- **Versions and rollback.** Every update writes `.agent-cache/context/weights/vNNNN.json` (factors, effective weights, priors,
  changes) plus `index.json` with the current pointer (gitignored). `weights rollback` moves to the parent version, down to the
  defaults. Outcomes consumed by a rolled-back version are not re-applied.
- **Config.** Repo default: [core/context-learning.json](../context-learning.json). A consumer overrides any key in
  `.adlc5/context/learning.json`; the override wins (`weights` change the base, `pinned_weights` always win and are never learned,
  `loops.N.paused`, `holdout_percent`). `max_step` can be lowered but never raised above 0.10.
- **Holdout.** 10% of assemble runs, chosen by a hash of the story id (else the task), use the previous version (the defaults when
  only one version exists). The bundle says which arm it used: `learning.arm` (`current`, `holdout`, `default`) and
  `learning.weights_version`. `weights show` and `learn` print hit rate and precision per arm and version from recorded outcomes.
- **Pause.** `weights pause --loop N|all` writes `loops.N.paused` to the consumer config; a paused loop imports nothing, rebuilds
  nothing, writes no version and consumes no outcomes. It freezes what is already learned; use `rollback` to undo applied weights.
- **Honesty.** Rules decide; a model may only propose (lessons, cards, vocabulary). Weak signals never create or raise a lesson, and
  loop 2 imports only human feedback. Scope is enforced by the assembler before ranking, so learned scores can re-order allowed
  items but never admit one: citations stay 100% and leaks 0 (tested with priors that favour denied paths).
- **PR review.** `--stage pr-review --diff-base REF` (or `--path`) adds the changed paths as hints, lists lessons for those paths
  first (up to 8, ordered by confidence times the path's prior), and adds `review.risk` per diff path: lesson confidence, usefulness
  prior and files that usually change with it but are not in the diff. Rules come from the usual BM25 retrieval. Paths that scope
  denies are dropped. See [pr-reviewer phase 02](../../skills/pr-reviewer/phases/02-review.md).

## Measuring

`adlc5 context eval` replays merged-PR commits from git history at their parent snapshot and scores
bundles against the files the PR touched; `--strategy learned` replays the learning loops oldest case first, learning only from earlier cases. See [docs/context-eval.md](../../docs/context-eval.md) for
definitions, the baseline, caveats and one row per phase.

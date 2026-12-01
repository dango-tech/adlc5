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

## Measuring

`adlc5 context eval` replays merged-PR commits from git history at their parent snapshot and scores
bundles against the files the PR touched. See [docs/context-eval.md](../../docs/context-eval.md) for
definitions, the baseline, caveats and one row per phase.

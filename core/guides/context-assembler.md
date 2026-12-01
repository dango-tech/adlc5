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

`core/context-signal.schema.json` reserves the shape of usefulness signals for later phases.

## Measuring

`adlc5 context eval` replays merged-PR commits from git history at their parent snapshot and scores
bundles against the files the PR touched. See [docs/context-eval.md](../../docs/context-eval.md) for
definitions, the baseline, caveats and one row per phase.

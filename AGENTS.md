# adlc5 — Agent guidance

**Lifecycle:** Specify → Plan → Tasks → Implement — agent judgment + deterministic kernel — **`@adlc5 for [feature]`**

**Fifth pillar:** Intelligence — repository knowledge, focused context, and current evidence. See [repository context](core/guides/repository-context.md). SOUL supports it as the reasoning discipline.

Install: `./scripts/install.sh` · Version: `core/VERSION` · Update: `./scripts/update-adlc5.sh --self` \| `--global` · Reference: [docs/ADLC5.md](docs/ADLC5.md)

## Essentials

| Topic | Location |
|-------|----------|
| Install / agent self-update | [shared/docs/INSTALL.md](shared/docs/INSTALL.md) |
| Playbook (stages, craftsmanship) | [shared/docs/playbook.md](shared/docs/playbook.md) |
| Skill invokes | [shared/docs/SKILL-MAP.md](shared/docs/SKILL-MAP.md) |
| Knowledge base (on demand) | [shared/docs/knowledge-base/](shared/docs/knowledge-base/README.md) — timeless craftsmanship; live libs/APIs → Context7 + other MCPs ([README](README.md#knowledge-base-vs-live-docs-mcp)) |
| Cross-platform | [shared/docs/CROSS-PLATFORM.md](shared/docs/CROSS-PLATFORM.md) |
| Model routing | [core/guides/model-matrix.md](core/guides/model-matrix.md) · `./scripts/resolve-model.sh` |
| Current information | [core/guides/current-information.md](core/guides/current-information.md) — verify volatile claims against official primary sources before shipping |
| Evidence-driven fat kernel (4.x) | [docs/ADLC5-kernel.md](docs/ADLC5-kernel.md) · `./scripts/adlc5` · MCP `./scripts/adlc5-mcp.py` · plugin [`.cursor-plugin/`](.cursor-plugin/) |

**Mantra:** Repeatable work → scripts; skills call scripts using the SDD.

## Invoke map

| Intent | Invoke |
|--------|--------|
| New feature (full lifecycle) | **`@adlc5`** |
| Single stage | `@adlc5-specify` · `@adlc5-plan` · `@adlc5-tasks` · `@adlc5-implement` |
| Supporting reasoning discipline (cross-cutting) | `@adlc5-soul` |
| Requirements / discovery | `@discover` · `@prt` |
| Architecture review | `@clean-architecture-review` |
| Patterns | `@design-pattern-advisor` · `@pbe-select-patterns` |
| Algorithms (scale NFRs) | `@algorithm-advisor` |
| TDD build | `@build-implementer` · `@adlc5-tdd` |
| Verify story | `@assure-verifier` |
| Quality / security gate | `@qa` |
| PR workflow | `@pr-reviewer` · `@craftsmanship-code-review` |
| Pattern catalog (recurrence) | `@pbe-pattern-opportunity` → S8 → S7 |
| Project wiki | `@adlc5-project-wiki` |
| IaC / deployment (post-PR) | `@infra` · `@deploy` |
| Experimentation loops | `@autoresearch` |

Structured choices: **AskQuestion** — [askquestion-convention.md](core/guides/askquestion-convention.md)

## Workspace facts (rules; detail on demand)

- Feature names under `.adlc5/{feature}/` are **your** kebab-case labels.
- This repo is the **framework distribution**: run lifecycles in consumer app repos, not here (except `dogfood/`).
- Spine ops go through `./scripts/adlc5` (and thin MCP `./scripts/adlc5-mcp.py`); do not treat A2A as the SDLC kernel or invent a second gate/state engine.
- PR-ready requires `check-gates.py --gate pr-ready` (or `./scripts/adlc5 gate`), not story `verified` alone. Deployment approval and live production qualification are separate evidence.
- ADLC5 4.x is a single tree at repo root (`core/`, `skills/`, `scripts/`); VERSION in `core/VERSION`. No dual-version docs or parallel version tree.
- Knowledge base in `shared/docs/knowledge-base/` is the sole in-repo book reference; no PDF paths in config.
- Project wiki is team-shared memory; feature memory promotes only after `stage_status.implement: completed` with human-approved evidence.
- Hooks: `.cursor/hooks.json` (secret scan, scope guard, post-edit test hint).

**Detail, read only when the task touches it:** [docs/agent-workspace-facts.md](docs/agent-workspace-facts.md) covers install/update pruning and feature cleanup, context assembly (`context assemble|eval|signals|lessons|cards|learn`, external adapters), usage ledger and cost (`usage record|summary|fleet`), model routing, and code-spec frontmatter with `verify-story.py`.

## Delivery standard

Approved design package before any feature code (small obvious fixes: a short note of cause and proving test); no shortcuts or weakened checks; run only the test-ladder rung the change needs and state it in the PR. Detail: [design-first-and-test-ladder.md](core/guides/design-first-and-test-ladder.md).

## Token hygiene

Search with grep/head/filters rather than reading whole files or full logs; send broad searches to a sub-agent; use `/clear` or `/compact` between unrelated tasks. Keep this file to rules plus pointers: add detail to an on-demand doc and link it.

---
description: "Find the canonical ADLC5 references for installation, lifecycle stages, kernel commands, completion evidence, agent skills, and repository intelligence."
---

# Reference

The curated site covers getting started. Follow these repository documents for
the complete contracts and host-specific behavior.

[Intelligence](intelligence.md), the fifth pillar, explains how repository context
and current evidence connect all four stages.

## Canonical guides

| Guide | Contents |
| --- | --- |
| [Downloads](downloads.md) | Four host packages, checksums, OS prerequisites and installer steps |
| [Configuration](configuration.md) | Shared home, local overrides and Settings |
| [Requirements readiness](https://github.com/dango-tech/adlc5/blob/main/docs/requirements-readiness.md) | Intent review, clarification, traceability and stale evidence |
| [CI selection](https://github.com/dango-tech/adlc5/blob/main/docs/ci-selection.md) | PR-wide test selection and required checks |
| [Installation](https://github.com/dango-tech/adlc5/blob/main/shared/docs/INSTALL.md) | Hosts, configuration, worktrees, updates, cleanup |
| [ADLC5 lifecycle](https://github.com/dango-tech/adlc5/blob/main/docs/ADLC5.md) | Stages, gates, acceptance anchors |
| [Kernel](https://github.com/dango-tech/adlc5/blob/main/docs/ADLC5-kernel.md) | Command façade, state, MCP, usage |
| [Pulse](pulse.md) | On-demand snapshot, offline local board, evidence freshness and usage coverage |
| [Evidence-backed completion](https://github.com/dango-tech/adlc5/blob/main/docs/evidence-completion.md) | Checks, independent review, approvals, recovery |
| [Skill map](https://github.com/dango-tech/adlc5/blob/main/shared/docs/SKILL-MAP.md) | Lifecycle and auxiliary invokes |
| [Repository context](https://github.com/dango-tech/adlc5/blob/main/core/guides/repository-context.md) | Constitution and generated intelligence |
| [Context assembler](https://github.com/dango-tech/adlc5/blob/main/core/guides/context-assembler.md) | `adlc5 context assemble`: stage bundles, budgets, lessons, learning loops |
| [Context eval](https://github.com/dango-tech/adlc5/blob/main/docs/context-eval.md) | Replay eval: hit rate and tokens per phase |
| [Model routing](https://github.com/dango-tech/adlc5/blob/main/core/guides/model-matrix.md) | Host tiers and execution policy |
| [Agent governance](https://github.com/dango-tech/adlc5/blob/main/core/guides/agent-governance.md) | `product_type: agent`, the `agent_governance` Plan check, guardrail controls and agent red-team |
| [Agent orchestration](https://github.com/dango-tech/adlc5/blob/main/core/guides/agent-orchestration.md) | Building AI agent products: patterns, evals, release and observability |
| [Knowledge base](https://github.com/dango-tech/adlc5/blob/main/shared/docs/knowledge-base/README.md) | On-demand craftsmanship material |
| [Public project overview](https://github.com/dango-tech/adlc5/wiki/ADLC5-Overview) | Public preview, brownfield context, and current qualification limits |

## Commands from a consumer workspace

```bash
/path/to/adlc5/scripts/adlc5 --help
/path/to/adlc5/scripts/adlc5 state get --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 pilot --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 gate --feature my-feature --gate pr-ready --workspace .
/path/to/adlc5/scripts/adlc5 usage summary --feature my-feature --workspace .
```

Usage ledgers are best-effort, self-reported observations. Cost summaries use a
verified price snapshot rather than live billing; unknown models remain unpriced.
Framework version lives in `core/VERSION`; persisted state uses schema `3.0`.

## Supporting skills

| Intent | Invoke |
| --- | --- |
| Requirements discovery | `@discover`, `@prt` |
| Architecture and design review | `@clean-architecture-review`, `@design-pattern-advisor`, `@algorithm-advisor`, `@adlc5-design-critic` |
| Story implementation and verification | `@build-implementer`, `@adlc5-tdd`, `@assure-verifier`, `@adlc5-assure-reworker` |
| Code quality review | `@craftsmanship-code-review`, `@complexity-review` |
| Quality and PR review | `@qa`, `@pr-reviewer` |
| Pattern-based engineering | `@pbe-pattern-opportunity`, `@pbe-select-patterns`, `@pbe-review-with-patterns`, `@pbe-determine-business-impact`, `@pbe-exemplar-analysis`, `@pbe-pattern-description`, `@pbe-piecemeal-skill` |
| Budgeted experimentation | `@autoresearch` |
| Delivery snapshot and reasoning discipline | `@adlc5-pulse`, `@adlc5-soul` |
| Team-shared repository memory | `@adlc5-project-wiki` |
| Infrastructure and authorized deployment | `@infra`, `@deploy` |

These support the lifecycle; they do not add stages. Host plugin namespaces may
prefix invoke names. Use the skill map for the full catalog.

## Maintain this site

The [site maintenance guide](https://github.com/dango-tech/adlc5/blob/main/docs/documentation-site.md)
contains local preview, validation, and Vercel deployment instructions.

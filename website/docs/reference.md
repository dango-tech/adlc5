---
description: "Quick commands and links to the full ADLC5 guides."
---

# Reference

## Common commands

Run from your app repo.

```bash
/path/to/adlc5/scripts/adlc5 --help
/path/to/adlc5/scripts/adlc5 pilot --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 gate --feature my-feature --gate pr-ready --workspace .
/path/to/adlc5/scripts/adlc5 state get --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 usage summary --feature my-feature --workspace .
```

Usage and cost are self-reported estimates, not billing.

## Guides

| Topic | Link |
| --- | --- |
| Install, downloads | [Installation](installation.md) · [Downloads](downloads.md) |
| Stages and gates | [Lifecycle](lifecycle.md) · [full guide](https://github.com/dango-tech/adlc5/blob/main/docs/ADLC5.md) |
| Kernel | [Kernel guide](https://github.com/dango-tech/adlc5/blob/main/docs/ADLC5-kernel.md) |
| Evidence and review | [Evidence-backed completion](https://github.com/dango-tech/adlc5/blob/main/docs/evidence-completion.md) |
| Context layer | [Intelligence](intelligence.md) · [assembler](https://github.com/dango-tech/adlc5/blob/main/core/guides/context-assembler.md) · [eval](https://github.com/dango-tech/adlc5/blob/main/docs/context-eval.md) |
| Progress board | [Pulse](pulse.md) |
| Settings | [Configuration](configuration.md) |
| All skills | [Skill map](https://github.com/dango-tech/adlc5/blob/main/shared/docs/SKILL-MAP.md) |
| Model routing | [Model matrix](https://github.com/dango-tech/adlc5/blob/main/core/guides/model-matrix.md) |

## Helper skills

They support the four stages and add none.

| Need | Invoke |
| --- | --- |
| Requirements | `@discover` |
| Design review | `@clean-architecture-review`, `@adlc5-design-critic` |
| Build and verify | `@build-implementer`, `@adlc5-tdd`, `@assure-verifier` |
| Code and PR review | `@craftsmanship-code-review`, `@pr-reviewer`, `@qa` |
| Progress snapshot | `@adlc5-pulse` |
| Team wiki | `@adlc5-project-wiki` |
| Deploy | `@infra`, `@deploy` |

Maintaining this site: [guide](https://github.com/dango-tech/adlc5/blob/main/docs/documentation-site.md).

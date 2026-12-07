---
description: "How ADLC5 fits together: your agent, the kernel, and the evidence saved in your repo."
---

# How it works

![You ask your agent. The agent edits your repo. The kernel checks gates and saves evidence in .adlc5. Pulse reads it.](assets/diagrams/architecture-simple.svg)

- **Agent host** (Codex, Claude Code, Cursor, Hermes) does the reasoning and editing.
- **Kernel** (`scripts/adlc5`) checks gates and saves state. It does not trust claims, only recorded evidence.
- **Your repo** holds your code, your rules (`.agents/`) and the feature record (`.adlc5/`).
- **Pulse** is a board that reads that record. See [Pulse](pulse.md).

Because state lives in your repo, a new session can pick up where the last one stopped.

## Where the record comes from

![Request, decision, tasks, code, tests and review each leave a record](assets/diagrams/evidence-trail.svg)

Each step is saved under `.adlc5/<feature>/`: who asked, what was decided, which tests ran, who reviewed. Change the code and the old test and review records go stale until you redo them.

Deeper: [kernel reference](https://github.com/dango-tech/adlc5/blob/main/docs/ADLC5-kernel.md) · [Intelligence](intelligence.md)

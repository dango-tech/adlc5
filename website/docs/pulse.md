---
title: ADLC5 Pulse
description: A local board that shows feature progress, evidence and next action.
---

# Pulse

Pulse is a snapshot of where each feature stands: stage, evidence, usage and a suggested next step. It is on-demand and works offline, reading saved records. It does not change feature state or run checks, and does not watch continuously. Only `board` writes a file: the offline page below.

![Pulse board for an example CSV export](assets/pulse-export-demo.png)

*Synthetic example data.*

```bash
./scripts/adlc5 pulse board --workspace . --open
./scripts/adlc5 pulse band --workspace . --feature my-feature
```

- `board` writes an offline page at `~/.adlc5/pulse/board.html`. Rerun to refresh.
- `band` and `snapshot` are read-only. `handoff` prints a summary.

## Reading it

Projects, Workflow, Activity and Settings tabs. A passing `pr-ready` on the board is a local check, not CI, approval or production health. Unknown cost shows as unknown, not zero. Cost is shown as a known subtotal; `complete_total_usd` stays null because coverage is unproven. Claude Code also shows a band above the prompt. Codex, Cursor and Hermes use the shared skill or CLI. Live host qualification is tracked separately.

Details: [full Pulse guide](https://github.com/dango-tech/adlc5/blob/main/docs/pulse.md) · [Configuration](configuration.md)

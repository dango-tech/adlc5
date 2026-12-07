---
description: "Where ADLC5 stores settings and how overrides work."
---

# Configuration

Settings are layered. The most specific wins, except enforced policy.

| Location | What |
| --- | --- |
| `~/.adlc5/config.yaml` | Machine defaults and enforced policy |
| `~/.adlc5/projects/<id>/config.yaml` | Shared by a repo's worktrees |
| `<worktree>/.adlc5/overrides.yaml` | Local overrides |
| `<worktree>/.adlc5/<feature>/` | Feature state and evidence |

Other things under `~/.adlc5/`: `runtimes/`, `packages/`, `pulse/board.html`. Old files are kept, never deleted.

To see the final values and where each came from, open [Pulse](pulse.md) → Settings. It is read-only and hides secrets. Full rules: [shared home guide](https://github.com/dango-tech/adlc5/blob/main/docs/shared-home.md).

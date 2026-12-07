---
description: "Run ADLC5 agents under supervision with a model profile per host."
---

# Running agents

```bash
./scripts/adlc5 setup models --host HOST
./scripts/adlc5 run --feature FEATURE --host HOST --workspace PATH
```

Setup saves a mode per host. `--mode` overrides it for one run.

| Host | Default mode | Unattended? |
| --- | --- | --- |
| Codex | confined | Yes, sandboxed |
| Claude Code | allowlist | Yes, with approved commands |
| Cursor | confined | Yes, sandboxed |
| Hermes Agent | attended | Only inside a container you declare |

**attended** runs in your terminal with the host's own prompts. In `hitl`, denials wait for you. In `autonomous`, denials fail the run.

Tested scenarios and limits: [live host qualification](https://github.com/dango-tech/adlc5/blob/main/docs/live-host-qualification.md). Cost and quality gains are not yet proven. See [Configuration](configuration.md).

---
description: "ADLC5 makes your coding agent specify, plan, split into tasks, then build, with checks between each step."
---

# Your coding agent, with a checklist it can't skip

ADLC5 makes your agent work in four steps. A check must pass before the next step starts.

**Specify → Plan → Tasks → Implement**

*Example: "export orders to CSV".* The agent first writes what should happen, then plans using your existing code, then splits the work into small tasks. It builds only after that. A second reviewer checks the result, and the test output is recorded.

[Get started in 5 minutes](quickstart.md){ .md-button .md-button--primary }
[How it works](start-here.md){ .md-button }

## Works with

Codex · Claude Code · Cursor · Hermes Agent. [Install](installation.md)

## Why use it

- **No skipped steps.** Gates are pass/fail, run by a script, not by the agent.
- **Right files, less noise.** A context layer gives each step only the files that matter.
- **Proof, not promises.** Tests and reviews are recorded per feature.

!!! note "Public preview"
    The workflow rules are tested. Quality gains over a plain agent are not yet measured.

[Walkthrough](walkthrough.md) · [Troubleshooting](support.md) · [GitHub](https://github.com/dango-tech/adlc5)

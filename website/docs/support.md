---
description: "Fix common ADLC5 setup problems and find where to ask questions."
---

# Troubleshooting

| Problem | Fix |
| --- | --- |
| Plugin does not appear | Install the package for your host, restart the host, then run `adlc5-setup` in your app repo. See the [plugin guide](https://github.com/dango-tech/adlc5/blob/main/docs/agent-plugins.md). |
| Commands act on the wrong repo | Run from your app repo and add `--workspace .`. Feature state lives in its `.adlc5/` folder. |
| A gate fails | Read what it lists as missing or stale. Do that work and rerun. Never edit state to pass. See [completion](lifecycle.md#what-completion-establishes). |
| A run stopped | Check the branch and feature state, then resume from the recorded stage. Do not assume the last command finished. |

## Ask or report

- Questions: [Discussions](https://github.com/dango-tech/adlc5/discussions)
- Bugs: [Issues](https://github.com/dango-tech/adlc5/issues). Include release, host, OS, steps, and redacted output. Never post secrets.
- Security: [private report](https://github.com/dango-tech/adlc5/security/advisories/new)

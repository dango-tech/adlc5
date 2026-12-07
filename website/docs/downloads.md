---
description: "Download ADLC5 plugin packages for Codex, Claude Code, Cursor and Hermes Agent."
---

# Downloads

Public preview, **5.3.3 candidate**. Pick your **agent**. The same package works on Windows, macOS and Ubuntu. [All releases](https://github.com/dango-tech/adlc5/releases/tag/v5.3.3).

| Agent | ZIP (all systems) | tar.gz (macOS / Ubuntu) |
| --- | --- | --- |
| Codex | [ZIP](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-codex-plugin-5.3.3.zip) | [tar.gz](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-codex-plugin-5.3.3.tar.gz) |
| Claude Code | [ZIP](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-claude-code-plugin-5.3.3.zip) | [tar.gz](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-claude-code-plugin-5.3.3.tar.gz) |
| Cursor | [ZIP](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-cursor-plugin-5.3.3.zip) | [tar.gz](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-cursor-plugin-5.3.3.tar.gz) |
| Hermes Agent | [ZIP](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-hermes-plugin-5.3.3.zip) | [tar.gz](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/adlc5-hermes-plugin-5.3.3.tar.gz) |

Check the file against [SHA256SUMS](https://github.com/dango-tech/adlc5/releases/download/v5.3.3/SHA256SUMS) before installing.

## Install

You need Python 3.10+, Git, Bash 3.2+, jq, and your agent. Extract to an empty folder, then:

```bash
python3 install.py --dry-run   # shows what it will do, writes nothing
python3 install.py
```

On Windows PowerShell use `py -3 install.py`. Use Git for Windows Bash, not WSL, or install everything inside WSL2.

Then run `adlc5-setup` in your app repo. Host steps, registry copies and tested scenarios: [plugin guide](https://github.com/dango-tech/adlc5/blob/main/docs/agent-plugins.md).

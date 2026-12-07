---
description: "Set up ADLC5 in your repo and start your first feature in a few commands."
---

# Quickstart

[Install](installation.md) first. Then, in your app repo (replace `/path/to/adlc5` with your install):

## 1. Set up

```bash
/path/to/adlc5/scripts/init-workspace.sh --project .
/path/to/adlc5/scripts/init-feature.sh --feature my-feature --interaction hitl
```

This creates draft rules in `.agents/` and a `.adlc5/my-feature/` folder. Read the drafts and fix anything wrong. Commit `.agents/`. Leave `.adlc5/` and `.agent-cache/` untracked.

## 2. Start

In your agent:

```text
@adlc5 for my-feature
```

Describe what you want and how you will check it. `hitl` means you approve steps. Use `--interaction autonomous` for hands-off runs; gates still apply.

## 3. See progress

```bash
/path/to/adlc5/scripts/adlc5 pilot --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 gate --feature my-feature --gate pr-ready --workspace .
```

`pilot` says what to do next. A gate may fail mid-work. Read what is missing and do it.

Next: [Walkthrough](walkthrough.md) · [Lifecycle](lifecycle.md) · [Troubleshooting](support.md)

---
description: "ADLC5 in plain words: what it is, the four stages, the gates between them, and the context memory layer, with small examples."
---

# Start here

## What is ADLC5?

ADLC5 makes a coding agent work in steps and prove each step.

Without it, an agent gets a request and edits code. You find out later if it was right.

With it, the agent must **specify**, **plan**, **split into tasks**, then **implement**. A script checks the evidence at each step before the next one starts.

!!! note "Public preview"
    The workflow rules are tested. Quality gains over a plain agent are not yet measured.

## The four stages

Say you ask for "export orders to CSV".

| Stage | Question it answers | Example output |
| --- | --- | --- |
| **Specify** | What should happen? | "Admins can export. Others get an error." |
| **Plan** | How, in this codebase? | "Reuse `csv_writer.py`. Check roles in `auth.py`." |
| **Tasks** | What are the small pieces? | "US-1 admin export. US-2 denied for others." |
| **Implement** | Build and check it | Code, test results, a second reviewer's notes |

## Gates

A gate is a pass/fail check between stages. A stage only counts as done when its gate passes.

```text
Specify ──▶ Plan ──▶ Tasks ──▶ Implement
   │          │         │          │
specify-   plan-    tasks-     pr-ready
complete   complete complete
```

`pr-ready` is the last one. It passes when the required checks ran and a different session reviewed the patch. Edit the code afterward and it goes stale. Run it again.

A passing `pr-ready` does **not** mean deployed or bug-free.

A small script called the **kernel** (`scripts/adlc5`) runs the gates and keeps state. The agent does the thinking. The kernel does the checking.

## The context layer (the fifth pillar)

Agents waste effort reading the wrong files. The context layer fixes that.

1. **Index.** ADLC5 scans your repo once. It records modules, symbols, imports and tests in `.agent-cache/`. It stores no source code.
2. **Assemble.** Before each stage it picks the few files that matter for the task. Each pick cites its path and fits a size limit per stage.
3. **Learn.** Reverted commits and "fix after merge" commits become short lesson cards. Later bundles can include them.

Try it:

```bash
/path/to/adlc5/scripts/adlc5 context assemble --stage implement --task "Fix invoice rounding" --workspace . --format markdown
```

Output: a short list of cited files and lessons. No model is called.

Measured on 30 past PRs in this repo: the right files were in the bundle 42% of the time, up from 2.6%. Bundles shrank from 3,802 to 1,220 tokens. This measures file overlap, not code quality. Details: [Intelligence](intelligence.md#assemble-stage-context).

## Where things live

| Path | What | Commit it? |
| --- | --- | --- |
| `.agents/`, `AGENTS.md` | Your rules and commands for agents | Yes, after review |
| `.adlc5/<feature>/` | Feature state and evidence | No |
| `.agent-cache/` | Generated index | No |

## Try it in 5 minutes

1. [Install](installation.md) for your agent.
2. In your app repo: `init-workspace.sh --project .` then `init-feature.sh --feature my-feature --interaction hitl`.
3. In your agent: `@adlc5 for my-feature`.
4. Ask what is next: `scripts/adlc5 pilot --feature my-feature --workspace .`

Full steps: [Quickstart](quickstart.md). A worked example: [Walkthrough](walkthrough.md).

## Words you will see

| Term | Meaning |
| --- | --- |
| Host | The agent app: Codex, Claude Code, Cursor, Hermes |
| Kernel | The script that checks gates and records state |
| Gate | A pass/fail check between stages |
| Evidence | Recorded test output and reviews |
| Pulse | A snapshot board of progress and next action |
| HITL | Human in the loop: you approve steps. The alternative is `autonomous` |

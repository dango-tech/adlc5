---
description: "The four ADLC5 stages and the gate after each, in plain words."
---

# Lifecycle

![Four stages, each followed by a pass or fail gate](assets/diagrams/stages-gates.svg)

ADLC5 runs **Specify → Plan → Tasks → Implement**. The agent does the thinking. A script, the **kernel**, runs the gates and saves state.

| Stage | Invoke | You get | Gate |
| --- | --- | --- | --- |
| Specify | `@adlc5-specify` | What should happen, limits, how to check it | `specify-complete` |
| Plan | `@adlc5-plan` | What to reuse, what to change, key decisions | `plan-complete` |
| Tasks | `@adlc5-tasks` | Small stories, each with a check | `tasks-complete` |
| Implement | `@adlc5-implement` | Code, test results, independent review | `pr-ready` |

Run all four at once with `@adlc5 for my-feature`.

## Example: a gate failing

```text
$ /path/to/adlc5/scripts/adlc5 gate --feature csv-export --gate pr-ready --workspace .
{ "gate": "pr-ready", "status": "fail", ... }
```

The gate prints JSON. `"status": "fail"` plus the `checks` list shows what is missing, such as no recorded review or tests not run on the current code.

Run the tests, get the review, run the gate again. Do not edit state to force a pass.

## Risky work

Auth, money, secrets, migrations and destructive changes use the **high-risk profile**. It needs a human to approve the PR and a locked acceptance check tied to a file.

```bash
/path/to/adlc5/scripts/adlc5 anchors lock --feature my-feature --workspace .
/path/to/adlc5/scripts/adlc5 pilot --feature my-feature --workspace .
```

`pilot` tells you the next step. Details: [evidence-backed completion](https://github.com/dango-tech/adlc5/blob/main/docs/evidence-completion.md), [requirements readiness](https://github.com/dango-tech/adlc5/blob/main/docs/requirements-readiness.md).

## What completion establishes

`pr-ready` means the required checks and review passed on the current code.

It does **not** mean deployment, legal clearance, or bug-free code. Local records are writable, so this is a process guard, not protection from a hostile user. Deployment needs its own approval.

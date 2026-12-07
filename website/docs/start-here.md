---
description: "ADLC5 in plain words: what it is, the four stages, the gates between them, and the context layer."
---

# Start here

ADLC5 makes a coding agent work in steps and prove each step.

Without it, an agent gets a request and edits code. You find out later if it was right. With it, the agent must specify, plan, split into tasks, then build. A script checks evidence between steps.

![Four stages, each followed by a gate](assets/diagrams/stages-gates.svg)

*Example: "export orders to CSV".*

| Stage | Example output |
| --- | --- |
| Specify | "Admins can export. Others get an error." |
| Plan | "Reuse `csv_writer.py`. Check roles in `auth.py`." |
| Tasks | "US-1 admin export. US-2 denied for others." |
| Implement | Code, test results, a second reviewer's notes |

A **gate** is a pass/fail check. `pr-ready` is the last: required checks ran and a different session reviewed the patch. It does not mean deployed.

## The context layer

![Index, assemble, learn](assets/diagrams/context-layer.svg)

```bash
/path/to/adlc5/scripts/adlc5 context assemble --stage implement --task "Fix invoice rounding" --workspace . --format markdown
```

Output: a short list of cited files and lessons. On 30 past PRs it found the right files 42% of the time, up from 2.6%, in a third of the tokens. That measures file overlap, not code quality. See [Intelligence](intelligence.md).

## The evidence trail

![Request to review, each step recorded](assets/diagrams/evidence-trail.svg)

Every step is saved in your repo, so you can see who asked, what was decided and what was checked.

## Try it in 5 minutes

1. [Install](installation.md) for your agent.
2. In your app repo: `/path/to/adlc5/scripts/init-workspace.sh --project .` then `/path/to/adlc5/scripts/init-feature.sh --feature my-feature --interaction hitl`.
3. In your agent: `@adlc5 for my-feature`.
4. Ask what is next: `/path/to/adlc5/scripts/adlc5 pilot --feature my-feature --workspace .`

Full steps: [Quickstart](quickstart.md). Example: [Walkthrough](walkthrough.md). Need more? [Lifecycle](lifecycle.md) · [How it works](architecture.md) · [Reference](reference.md)

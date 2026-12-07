---
description: "Follow an illustrative CSV export request through ADLC5, from request to review."
---

# Walk through a feature

An illustrative example, not a recorded run. Use ADLC5 in your own app repo.

**The request:** "Add a CSV export." Start with:

```text
@adlc5 for csv-export
```

## Specify

Write what should happen. *An authorized user can export. Anyone else is denied. Existing export still works.* Note what is unknown instead of guessing.

## Decision

Who counts as authorized? That is a policy, so the product owner answers before work continues. The answer, say "admins only", and the reason are saved with the feature.

## Plan

Look at existing code. *Reuse `csv_writer.py`. Check the role at the existing auth boundary.*

## Tasks

Split into small stories, each with a test.

- **US-1:** an admin gets a CSV.
- **US-2:** a non-admin is denied and no file is made.

## Implement

The agent changes the code and runs the tests. You read the actual test output.

## Review

A second session reads the diff, the decision and the test output together. Then run the gate:

```bash
/path/to/adlc5/scripts/adlc5 gate --feature csv-export --gate pr-ready --workspace .
```

It checks the required tests and review. Remote CI and deployment are separate. See [completion limits](lifecycle.md#what-completion-establishes).

![Request, decision, tasks, code, tests, review](assets/diagrams/evidence-trail.svg)

Everything above stays in `.adlc5/csv-export/`, so the next session can resume. See [how it works](architecture.md).


# Clean Code (slim)

Tactical depth is in **R3** (`cc-functions-and-tests.mdc`) and `shared/docs/playbook.md` Part II. Do not duplicate R3 here.

## Self-documenting code

- **Meaningful names** — Intention-revealing; one word per concept; searchable
- **Small, focused units** — Functions and classes do one thing (see R3)
- **Express intent** — Code readable without narrating comments

## Comment policy

Code should explain itself *and* carry the reasoning behind it, so the next reader does not need the PR to understand it.

- **Every new file** opens with a short header (docstring, or `#` / `//` block): what the file is for and who calls it
- **Every non-trivial function or class** says its intent and why it is built this way: the constraint it meets, the invariant it keeps, the alternative you rejected, the story or acceptance criterion it implements
- **Non-obvious lines** get a *why* comment: business rule, edge case, ordering requirement, workaround with an issue link, TODO/FIXME with a ticket ref
- **Avoid** comments that restate what the code does line by line; if a comment only repeats the code, rename or restructure instead
- Keep comments true: change them in the same edit as the code
- **Never delete an intent comment to make a diff smaller.** When the code changes, edit the comment in place and add `(updated YYYY-MM-DD: what changed and why)` to it. Remove a comment only when the code it explains is gone
- Tools see the change: `adlc5 context semantics changed` compares each file's comment hash to the cache, so a reviewer, the PR bot or the next stage knows which comments to re-read

## DRY and fail fast

- Extract duplication; constants/enums over magic values
- Validate preconditions early; reduce nesting with early returns

## AI-generated noise

See `ai-slop-cleanup.mdc` for high-confidence removals vs intentional style.

## Review and smells

Cite G/F/N/T heuristic IDs in review — full tables in R3 and `shared/docs/playbook.md` Appendix G.

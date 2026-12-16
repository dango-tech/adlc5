# Design first, then build, then prove

Repo-agnostic delivery standard for every agent and developer. A request is the owner's vision to build well, not "make it work any way possible".

## 1. Design first

Before any feature code, deliver a design package and get the owner's approval:

| Part | What it holds |
|------|---------------|
| Mock | Clickable for UI work; a diagram or sample payloads otherwise |
| UX flow | Steps the user takes, including empty, error and approval states |
| Architecture | Which agents and services do what, and the data contracts |
| Framework choice | The pick, the alternatives, and why it wins |
| Test plan | Which ladder rung proves each part |
| Finish-line examples | 3 to 5 real cases on real data, kept as local fixtures |

Small fixes with an obvious cause need only a short note of the cause and the test that proves the fix. In the lifecycle this is the Specify and Plan output; Implement starts only after approval.

## 2. Quality bar

Best practices, clean code, the most appropriate framework. No shortcuts, hacks or weakened checks to pass a test; fix a wrong check openly and say so in the PR. Start a task with `adlc5 context assemble` and read the area map if one exists, rather than exploring broadly.

## 3. Test ladder

Run only the rung the change needs; the PR states which rung it proved.

| Rung | Scope | Use when |
|------|-------|----------|
| 1 | Unit and type checks for changed packages only | Every change; enough for docs-only |
| 2 | UI on mocked APIs with real-data fixtures and Playwright screenshots, no full stack | UI work |
| 3 | Only the touched service plus a local database emulator | Backend logic |
| 4 | Full container end-to-end | Once per release batch, or when infra, IAM, images or Dockerfiles change |

## 4. Done

1. **PR-ready:** the finish-line examples pass locally at the rung the test plan named. This is what the PR gate checks; the feature work is finished when the PR is ready.
2. **Closed:** after the owner merges, one batched release ships it and the same examples pass in production. This is a separate post-merge claim and never holds a PR back.
3. Nothing is tested in production before it passes in local containers.

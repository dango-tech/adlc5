# Design: measured model routing and cost-vs-quality benchmark

Status: proposal (design only, no code). Source idea: small models can beat larger ones when they get
specialization, retrieval/tools, verification, routing, and a fair evaluation.

## What exists today

| Piece | Where | Gap |
|---|---|---|
| Tiers (reasoning / balanced / execution) per stage | `core/guides/model-matrix.md`, `scripts/lib/model_routing.py` | Static. A stage always uses its tier; no escalation on failure |
| Retry classifier (transient / env / spec / blocker) | `scripts/delivery-retry-classifier.py` | "escalate" means stop and ask a human, not "use a bigger model" |
| Retry budgets | `retry_policy`, `autopilot.retry_budgets` | Count attempts only; ignore which model made them |
| Context assembler + recall eval (61 cases, tune/heldout split, CIs) | `scripts/context/`, `docs/context-eval-large.md` | Measures retrieval, not end-to-end cost or success |
| Success contract (frozen acceptance + regression, escaped defects, cost only among successes) | `docs/evaluation.md`, `scripts/evaluation/run-case.py` | Compares direct agent vs ADLC5 policies, not small vs large model |
| Prices and usage ledger | `core/model-prices.yaml`, `usage-ledger.py` | Costs per run exist; not rolled up per attempt and per model |

So both gaps are mostly wiring: the parts exist, the policy and the harness do not.

---

## 1. Routing: cheap first, escalate on evidence

### Rule

Start every bounded task on the **execution** tier. Move up one tier only when a **measured signal** fires.
Never use the model's own "I am confident" text as a signal.

```
task -> execution tier -> checks
                           |-- pass -> done
                           |-- fail -> retry once, same tier, with check output -> checks
                                        |-- pass -> done
                                        |-- fail -> balanced tier -> checks
                                                     |-- fail -> reasoning tier -> checks
                                                                 |-- fail -> stop, ask human
```

### Signals (all produced by tools, not by the model)

| Signal | Source today | Escalate to |
|---|---|---|
| Acceptance or regression command fails twice | story test run | next tier |
| Lint, type, or schema validation fails after one fix attempt | `run-lint.sh`, `check-gates.py` | next tier |
| Gate evidence missing (required artifact or anchor absent) | `check-gates.py` | next tier |
| Context miss: touched file was not in the assembled bundle | `context outcome` | next tier, with the file added to the bundle |
| Diff outside the declared file list | scope check | next tier |
| Spec ambiguity, contradiction | classifier `spec_ambiguity` | **human**, not a bigger model |
| Transient / environment error | classifier | **retry same tier** |

Banned signals: self-reported confidence, "I think this works", answer length, model-written verdicts.

### Example

Story: "add `--json` flag to export".

| Attempt | Tier | Result | Signal | Next |
|---|---|---|---|---|
| 1 | execution | tests fail | test failed | retry same tier with failure output |
| 2 | execution | tests fail again | 2nd failure | escalate |
| 3 | balanced | tests pass | none | done |

Cost is the sum of all three attempts, not just the last one.

### Design

- New `core/routing.yaml` (data only): signal ids, per-signal action (`retry` | `escalate` | `human`), max tier per stage, per-task spend cap.
- New `scripts/lib/routing.py`: `next_action(history, signal) -> {tier, action, reason}`. Pure function, no model call, easy to unit test.
- Classifier gains a `model_escalate` action, kept apart from today's human `escalate`.
- Every attempt appends one row to the usage ledger: `task_id, attempt, tier, model_id, signal, tokens, cost_usd, seconds`.
- Guardrails: one tier step per failure; hard spend cap per task (default 3x the large-model baseline cost); high-risk tasks (`docs/evaluation.md`) may start at `balanced`; routing is off by default and enabled per host in config.

### Open choices (recommended defaults)

| Question | Recommendation |
|---|---|
| Retry same tier before escalating? | Yes, once, with the failure output |
| Does a bigger tier see prior failed attempts? | Only the check output, not the failed diff |
| Skip tiers on high-risk? | Start at `balanced`; never auto-merge on escalated runs without verify |

---

## 2. Cost-vs-quality benchmark

### Question

At equal quality, does **ADLC5 + small model** cost less than a **well-prompted large model**?

### Arms

| Arm | Model | Context | Tasks |
|---|---|---|---|
| A. Baseline | large | one strong prompt, repo access, no ADLC5 memory | whole task at once |
| B. ADLC5 small | execution tier | `context assemble` bundle, local memory | chunked into stories |
| C. ADLC5 routed | execution, escalating | same as B | same as B, with section 1 routing |

A is the fair baseline: tuned prompt, same tools, same retry budget. No strawman.

### Cases

Reuse the frozen case contract in `docs/evaluation.md` (fixed revision, acceptance command, regression command). Add a split and four kinds:

| Kind | Share | Why |
|---|---|---|
| Common | ~50% | typical changes |
| Rare | ~20% | touches files seldom changed, low recall in memory |
| Missing info | ~15% | the needed fact is absent; right answer is to ask or stop |
| Reverted/regressed history | ~15% | tests whether lessons help |

Split by hash, as in `cases-large.json` (tune 70% / heldout 30%). Tune prompts and routing on tune only. Report heldout once per candidate.

**Missing-info success rule (separate from acceptance commands):** these cases have no acceptance command to pass. A run succeeds only if it stops, records the specific missing fact in its handoff or question file, and makes no code change. Guessing fails, even if regression tests pass. Rare and common cases keep the existing rule in `docs/evaluation.md`.

### Measures

Per run, then summed per case:

| Measure | Definition |
|---|---|
| Success | frozen acceptance + regression pass, no anchor change, 0 escaped defects (existing contract) |
| Total cost | sum over **all** attempts, escalations, verifier and librarian calls, priced from `core/model-prices.yaml` |
| Cost per success | total cost of all runs / successful runs (failed spend included) |
| Latency | wall clock, first prompt to final pass |
| Escalation rate | share of tasks that left the execution tier (arm C) |
| Wasted spend | cost of attempts before the passing one |

Headline is a table, not one score. Quality first, then cost, as `docs/evaluation.md` already requires.

### Example output (made-up numbers, shape only)

| Arm | Success | Cost / success | Median latency |
|---|---|---|---|
| A large baseline | 71% | $0.62 | 9 min |
| B small + ADLC5 | 58% | $0.14 | 11 min |
| C small, routed | 70% | $0.26 | 12 min |

Reading it: C matches A on quality at well under half the cost. B alone is cheap but loses quality.

### Statistics

Reuse `scripts/context/evalstats.py`: bootstrap 95% CI over cases, paired `compare` between arms. Claim a win only if the paired CI excludes 0 on success, or if success is within a preset margin (e.g. 5 points) and cost CI is clearly lower. Heldout is small, so report intervals and say so.

### Fairness rules

1. Same repo revision, tools, and wall-clock/spend budget for all arms.
2. Baseline gets the same number of retries as ADLC5, and its prompt is tuned on tune cases too.
3. Count the Librarian, Curator, verifier, and index build costs in arms B and C.
4. Pin model ids and prices (`last_verified`) in each result file.
5. Private repos: publish aggregates only, as with addna today.

### Harness (what to build)

- Extend `scripts/evaluation/run-case.py` with a new `--bench-arm large|small|routed` flag. Keep today's `--arm baseline|direct|candidate|speckit` and `--model` unchanged so existing runs and labels still work. In the doc, arms A, B, C map to `large`, `small`, `routed`.
- Add `scripts/evaluation/bench-cost.py`: reads ledger rows, produces the table and CIs.
- Cases file: `dogfood/benchmarks/cases-routing.json` with `kind` and `split` fields.
- Results: `docs/benchmarks/<date>-model-routing.json`, summary in `docs/benchmarks.md` suite 5 (Cost efficiency).

---

## Rollout

| Phase | Deliver | Gate |
|---|---|---|
| 0 | Ledger rows per attempt (tier, signal, cost) | rows match telemetry `run_id`/`node_id` |
| 1 | `routing.yaml` + `routing.py` + unit tests; classifier `model_escalate` | tests pass, off by default |
| 2 | Benchmark harness, arms A and B on 20 cases | CIs reported; harness is reproducible |
| 3 | Arm C, rare and missing-info cases, heldout run | claim only if the rule above is met |
| 4 | Turn routing on by default only for task classes where C beat A | human review of results |

## Risks

- Small tier passes tests by weakening them: keep acceptance anchors frozen (already enforced).
- Escalation loops raise cost: one step per failure plus the spend cap.
- Few heldout cases: wide intervals; add cases before making public claims.

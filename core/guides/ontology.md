# Repository ontology

An ontology says **what kinds of things a repository holds, how they may relate, and which relations are forbidden**.
ADLC5 ships a default one, so every repo has it with no setup. A repo extends it in `.agents/ontology.yaml`.

| Layer | Question | Where in ADLC5 |
|-------|----------|----------------|
| Raw source | What is there? | Repo files, git history |
| **Ontology** | What kinds of things exist and how can they relate? | `core/ontology.default.yaml` + `.agents/ontology.yaml` |
| Facts (graph) | Which concrete things exist and how are they linked? | `.agent-cache/` (`symbols`, `dependency-graph`, `test-map`, `module-map`) |
| Rules | What must not happen? | `.agents/boundaries.yaml` `dependency_rules` |
| Memory | What did we learn? | lessons, `context-learning.json` |

The ontology guides and checks the facts. It does not create them: the index is still built deterministically from source.

## Tiny example

```yaml
# .agents/architecture.yaml
components:
  - id: ui
    paths: [src/ui/**]
  - id: db
    paths: [src/db/**]

# .agents/boundaries.yaml
dependency_rules:
  - id: ui-no-db
    from: component:ui
    to: component:db
    relation: imports
    reason: UI must go through the service layer
```

`src/ui/cart.py` imports `src/db/orders.py`. The index already holds that as an `import` edge. With the ontology it becomes
the typed fact `(src/ui/cart.py, imports, src/db/orders.py)` and breaks rule `ui-no-db`:

```bash
./scripts/adlc5 context ontology check --workspace .           # reports the violation, exit 0
./scripts/adlc5 context ontology check --workspace . --strict  # same, exit 2 (use in CI)
```

## Commands

| Command | What it prints |
|---------|----------------|
| `adlc5 context ontology show` | The merged ontology and which files it came from |
| `adlc5 context ontology facts` | Typed facts: subject, relation, object, with types |
| `adlc5 context ontology check [--strict]` | Fact counts, renamed names, dropped facts, rule violations |

`adlc5 repo-spec init` writes a draft `.agents/ontology.yaml` (never overwrites). `adlc5 repo-spec validate` checks it when present.

## Default types

Entities: `Module`, `File`, `Test` (a `File`), `Symbol`, `Component`, `Story`, `Doc`, `Lesson`.
Relations: `contains`, `defines`, `imports`, `tests`, `part_of`, `calls`, `implements`, `documents`, `cochanges`.
Each relation declares a `domain` and `range`. Today the index produces `contains`, `defines`, `imports`, `tests` and
(with `paths:` on components) `part_of`. The rest are declared so later phases and your own tooling share one vocabulary.

## Authority

One setting, `authority`, borrowed from awslabs [graphrag-toolkit](https://github.com/awslabs/graphrag-toolkit)
(`ontology_authority`). It says how much say the ontology has over the facts.

| `authority` | Known name | Unknown relation, wrong types, or rule violation |
|-------------|------------|---------------------------------------------------|
| `off` | kept as extracted | kept |
| `align` (default) | folded through `aliases` (`import` becomes `imports`) | kept and reported |
| `strict` | folded | **dropped, and `check` exits 2** |

`off` still checks `dependency_rules`: rules match through aliases, so `import` facts meet an `imports` rule. It does not report type problems.

Write `authority: off` plainly or quoted; YAML reads an unquoted `off` as false and the loader accepts that as `off`.

Start at `align`. Use `strict` in CI once your rules describe the architecture you want. `--strict` forces it for one run.
The ontology checks **shape, not meaning**: it knows `ui` may not import `db`, not whether the code is correct.

## Extending

`.agents/ontology.yaml` merges over the default by name. Same shape as the default.

```yaml
schema_version: "1.0"
authority: align
entities:
  Service:
    description: A deployable service
relations:
  owns:
    domain: Component
    range: Service
aliases:
  relations:
    needs: imports
```

Rules for a valid ontology: every `domain`, `range`, `is_a` and alias target must name a declared entity or relation; names
start with a letter; `is_a` has no cycle. `repo-spec validate` reports each problem.

## Rule format

`dependency_rules[]` in `boundaries.yaml`:

| Key | Meaning | Default |
|-----|---------|---------|
| `id` | Name shown in violations | `rule-N` |
| `from`, `to` | `component:<id>` (needs `paths:` on that component) or a path glob (`web/**`) | required |
| `relation` | Any ontology relation or alias | `imports` |
| `effect` | Only `forbid` today | `forbid` |
| `reason` | Why, shown in the report | empty |

A rule with a missing `from` or `to`, an unknown component, or an unsupported `effect` is skipped and listed under `warnings`.
It never crashes the check.

## Limits

- `part_of` and component rules need `paths:` globs on components in `architecture.yaml`. A component with none owns no files
  (listed under `components_without_paths`).
- Imports to packages outside the workspace are not facts (`external_or_unresolved_imports`).
- `calls`, `implements`, `documents` and `cochanges` are declared but not yet produced by the index.

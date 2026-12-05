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
| `adlc5 context ontology check [--strict]` | Fact counts, renamed names, dropped facts, rule violations, component coverage |
| `adlc5 context ontology suggest-components` | A draft `components:` block with `paths` globs, from the top-level source directories |

`adlc5 repo-spec init` writes a draft `.agents/ontology.yaml` (never overwrites). `adlc5 repo-spec validate` checks it when present.

## Default types

Entities: `Module`, `File`, `Test` (a `File`), `Symbol`, `Component`, `Story`, `Doc`, `Lesson`.
Relations: `contains`, `defines`, `imports`, `tests`, `part_of`, `calls`, `implements`, `documents`, `cochanges`.
Each relation declares a `domain` and `range`. The index and ontology produce `contains`, `defines`, `imports`, `tests`, `calls`
and (with `paths:` on components) `part_of`. `implements`, `documents` and `cochanges` are declared so later phases and your own
tooling share one vocabulary.

## Where each relation comes from

| Relation | Source | Evidence |
|----------|--------|----------|
| `contains`, `defines` | `module-map.json`, `symbols.json` | parse |
| `imports` | `dependency-graph.json` (`type: import`) | parse |
| `calls` | `dependency-graph.json` (`type: call`): Python through the AST, JS/TS through regex | `ast` or `regex` on each fact |
| `tests` | test file name matches a source file (`name`), or the test imports it (`import`) | `name`, `import` |
| `part_of` | `components[].paths` in `architecture.yaml` | glob |

A `calls` fact is `file#caller -> file#callee`, both symbols the file really defines. Python resolves direct calls to imported
names, `module.func()` through an import alias, and calls inside one file. JS/TS resolve named and namespace imports and take the
nearest preceding exported symbol as the caller, so treat those as a heuristic (their facts carry `evidence: regex`). Calls at
module level, calls through `self.method()` or an object, and calls into packages outside the workspace are not facts; `check`
counts what it skipped under `call_edges_skipped`.

`dependency-graph.json` keeps one `edges` list: `type: import` edges as before, plus `type: call` edges with `caller` and `name`.
Readers that only want imports (the ranking graph walk, `repo-index focus` `imports`) filter on `type`, so ranking does not change.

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

## Components

`part_of` and component rules need `paths:` globs on each component in `.agents/architecture.yaml`:

```yaml
components:
  - id: ui
    paths:
      - "src/ui/**"
```

- New repos: `repo-spec init` drafts this block from the top-level source directories (a conventional parent such as `src` or
  `packages` is split one level further; test and dot directories are skipped). Review and rename it; it is `status: draft`.
- Existing repos: `adlc5 context ontology suggest-components` prints the same draft. Paste what you want.
- `check` warns about a component with no `paths`, a component whose paths match no indexed file, and files owned by several
  components. It reports `files_per_component` and `source_files_without_component`.

## Limits

- Imports into packages outside the workspace are not facts (`external_or_unresolved_imports`). Calls that cannot be resolved are
  counted under `call_edges_skipped` (`module_level`, `unresolved`).
- JS/TS call facts are a heuristic. Python call facts use the AST but do not follow `self.method()` or calls on objects.
- `implements`, `documents` and `cochanges` are declared but not yet produced.

## Semantic layer

The ontology says what kinds of things exist. The semantic layer says what each one is for, in words, so a task like "refunds
against the ledger" can match code whose name never says so.

```bash
./scripts/adlc5 context semantics build        # writes .agent-cache/semantics.json
./scripts/adlc5 context semantics show --path src/ledger.py
./scripts/adlc5 context semantics stale        # descriptions written for an older version of the file
./scripts/adlc5 context semantics set --path src/ledger.py --text "Matches refunds to the original charge"
```

| Tier | Source | Cost |
|------|--------|------|
| 0 | First line of each docstring (Python AST) or JSDoc block (JS/TS), for the file and its public symbols | none, deterministic |
| 1 | A description you or a model store with `set`. It keeps the hash of the file it was written for, so a changed file makes it stale and it stops being searched | one short write per file |

Nothing in the repo calls a model. A tool or agent writes tier 1 text and `stale` says which files need it again.

`context assemble` adds the cached text to code-file search only when `ADLC5_SEMANTICS=1` (run `build` first; with no cache it adds
nothing and parses nothing). The docstring words are scored on their own and added at weight `semantics.WEIGHT` on the same BM25
scale as the path and symbol words. A description is checked against the file on disk, so an edit hides it until you `set` it again.

It is **off by default**: on the replay eval it is neutral (plan 40.8% to 41.3%, tasks 31.8% to 31.6%), and it needs a built cache.
Merging the words straight into the search text lost 2 to 3 points, and scoring them on their own scale lost 9 or more: see
[context-eval.md](../../docs/context-eval.md). The first line of a docstring is too generic to pick a file; model-written descriptions
stored with `set` are untested.

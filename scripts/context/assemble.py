#!/usr/bin/env python3
"""Assemble a ranked, budgeted, cited context bundle for a stage (BM25 + 1-hop graph walk; no LLM, no vectors)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import cards as cards_mod, decisions as decisions_mod, external as external_mod, learning as learning_mod, lessons as lessons_mod, profiles, semantics, signals as signals_mod, sources  # noqa: E402
from context.bm25 import BM25, tokenize  # noqa: E402
from context.items import estimate_tokens, item_id, make_item  # noqa: E402
from lib.personas_load import check_persona_context, path_matches_pattern  # noqa: E402

SCHEMA_VERSION = "1.0"
MAX_CHUNKS_PER_PATH = 2
SEED_COUNT = 5
NEIGHBORS_PER_SEED = 6
TESTS_PER_SEED = 3
COCHANGE_PER_SEED = 5
LESSON_CAP_REVIEW = 8  # lesson cards when a pr-review bundle is built from diff paths
DECISION_SEARCH = os.environ.get("ADLC5_DECISION_SEARCH", "0") == "1"  # pilot: active decision text joins a file's ranking text
DECISION_WEIGHT = float(os.environ.get("ADLC5_DECISION_WEIGHT", "0.25"))  # own BM25 pass over decision text, added at this weight
DECISION_WHY_ONLY = os.environ.get("ADLC5_DECISION_WHY_ONLY", "0") == "1"
DECISION_SHOWN = int(os.environ.get("ADLC5_DECISION_SHOWN", "1"))  # decisions listed on one card (newest first)
DECISION_CAP = 2  # decision cards per bundle (active facts only); like lessons they do not count toward k
STRONG_LINKS_PER_SEED = int(os.environ.get("ADLC5_STRONG_LINKS", "0"))  # partners pulled in per seed from shared fix/revert commits
STRONG_LINK_BASE = float(os.environ.get("ADLC5_STRONG_BASE", "0.3"))
STRONG_BOOST = float(os.environ.get("ADLC5_STRONG_BOOST", "0.25"))  # score x (1 + boost per strong commit), capped
STRONG_BOOST_CAP = float(os.environ.get("ADLC5_STRONG_CAP", "0.75"))
LESSON_CAP = 3  # lesson cards per bundle; they fit the token budget but do not count toward k
FULL_TEXT_ITEMS = 4  # beyond this rank, non-required chunks are cards only (retrieve by citation)
MAX_OMITTED = 10
MAX_TASK_CHARS = 20_000
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STORY_ID = re.compile(r"[A-Za-z0-9_-]+")


def strong_rank_enabled() -> bool:
    """`ADLC5_STRONG_RANK=1` turns strong-signal ranking on. Off by default (pilot, see docs/context-eval.md)."""
    return os.environ.get("ADLC5_STRONG_RANK", "0") == "1"


STRONG_STAGES = tuple(os.environ.get("ADLC5_STRONG_STAGES", "plan").split(","))  # verify regressed in the pilot, so plan only


class ScopeFilter:
    """Deterministic scope wall: workspace containment, secrets, other features, persona memory_deny/allow."""

    def __init__(self, workspace: Path, persona: str, feature: str | None, registry: dict[str, Any]):
        self.workspace, self.persona, self.feature, self.registry = workspace, persona, feature, registry
        self.deny = [d for d in ((registry.get("personas") or {}).get(persona) or {}).get("memory_deny") or []]
        self.dropped: dict[str, int] = {}
        self._cache: dict[str, str | None] = {}

    def reason(self, rel: str) -> str | None:
        if rel not in self._cache:
            self._cache[rel] = self._reason(rel)
        return self._cache[rel]

    def external_reason(self, rel: str) -> str | None:
        """Scope for an adapter's logical path: no workspace file check, the same secret, feature and persona walls."""
        return self._reason(rel, external=True)

    def _reason(self, rel: str, external: bool = False) -> str | None:
        if rel.startswith("/") or ".." in rel.split("/") or (not external and not sources.safe_file(self.workspace, rel)):
            return "outside-workspace"
        if sources.is_secret(rel):
            return "secret"
        if rel.startswith(".adlc5/"):
            if not self.feature or not rel.startswith(f".adlc5/{self.feature}/"):
                return "other-feature"
            result = check_persona_context(self.persona, [rel], self.feature, self.registry)
            return None if result["status"] == "pass" else "persona-denied"
        # repo paths: only dot-directory deny rules (for example `.qa/`) are repo-wide; bare names like
        # `verify/` address feature-relative artifacts and must not hide ordinary source directories.
        if any(d.startswith(".") and path_matches_pattern(rel, d) for d in self.deny):
            return "persona-denied"
        return None

    def allow(self, rel: str) -> bool:
        why = self.reason(rel)
        if why:
            self.dropped[why] = self.dropped.get(why, 0) + 1
        return why is None


def _find_spec(directory: Path, story_id: str) -> Path | None:
    for base in ("tasks/code-spec", "delivery/code-spec"):
        for name in (f"{story_id}.md", f"US-{story_id}.md"):
            if (directory / base / name).is_file():
                return directory / base / name
    return None


def required_items(workspace: Path, stage: str, feature: str | None, story_id: str | None,
                   scope: ScopeFilter, warnings: list[str]) -> list[dict]:
    """Same required set as `adlc5 pack`: story, code spec (or change.md), spec-handoff. Never trimmed."""
    if not feature or stage not in ("implement", "verify", "pr-review"):
        return []
    directory = workspace / ".adlc5" / feature
    out: list[dict] = []

    def add(rel: str, title: str, text: str, why: str) -> None:
        if scope.reason(rel):
            warnings.append(f"required source dropped by scope filter: {title}")
            return
        out.append(make_item(source="feature", path=rel, title=title, detail="required", text=text,
                             lines=(1, max(1, len(text.splitlines()))), score=1.0, scope="feature", why=why))
        out[-1]["required"] = True

    if story_id:
        from lib.state_v2 import load_feature_state
        state = load_feature_state(workspace, feature) or {}
        story = next((s for s in (state.get("tasks") or {}).get("stories", []) if s.get("id") == story_id), None)
        if story is None:
            warnings.append("story not present in state.tasks.stories")
        else:
            rel = f".adlc5/{feature}/state.json"
            out.append(make_item(source="feature", path=rel, title=f"Story {story_id}", detail="story and acceptance",
                                 text=json.dumps(story, indent=2), score=1.0, scope="feature",
                                 why="required: declared story and acceptance"))
            out[-1]["required"] = True
        spec = _find_spec(directory, story_id) or ((directory / "change.md") if (directory / "change.md").is_file() else None)
        if spec is None:
            warnings.append("required code spec missing (tiny: provide change.md)")
        else:
            rel = spec.relative_to(workspace).as_posix()
            text = sources.read_text(workspace, rel)
            if text is not None:
                add(rel, "Code spec" if spec.name != "change.md" else "Bounded change", text, "required: story code spec")
    handoff = f".adlc5/{feature}/spec-handoff.md"
    text = sources.read_text(workspace, handoff)
    if text is None:
        warnings.append("required spec-handoff.md missing")
    else:
        add(handoff, "Locked requirements", text, "required: locked spec handoff")
    return out


def build_candidates(workspace: Path, profile: dict, feature: str | None, scope: ScopeFilter, warnings: list[str], as_of_now: float | None = None):
    wanted = set(profile["sources"])
    files = sources.list_workspace_files(workspace, feature)
    cands: list[dict] = []
    for rel, category in sources.doc_paths(workspace, feature, files):
        if category not in wanted or not scope.allow(rel):
            continue
        text = sources.read_text(workspace, rel)
        if not text:
            continue
        for chunk in sources.chunk_text(rel, text):
            cands.append({"kind": "chunk", "rel": rel, "source": category, "chunk": chunk,
                          "index_text": f"{chunk['title']} {chunk['title']} {sources.path_terms(rel)} {chunk['body']}"})
    index = {"files": [], "symbols": {}, "edges": [], "tests_by_source": {}, "tests": []}
    if wanted & {"code", "test"}:
        index = sources.load_code_index(workspace)
        if not index["files"]:
            warnings.append("repository index unavailable; code and test retrieval skipped")
    sem = semantics.load(workspace)["files"] if index["files"] and semantics.enabled() else {}
    dec_facts: dict[str, list[dict]] = {}
    dec_why: dict[str, str] = {}
    if DECISION_SEARCH and decisions_mod.enabled() and as_of_now is not None:
        dec_facts, dec_why = decisions_mod.by_subject(decisions_mod.load(workspace), as_of_now), decisions_mod.load_why(workspace)
    for f in index["files"]:
        rel = f["path"]
        source = "test" if f.get("kind") == "test" or rel in set(index["tests"]) else "code"
        if source not in wanted or not scope.allow(rel):
            continue
        syms = index["symbols"].get(rel, [])
        cand = {"kind": "file", "rel": rel, "source": source, "symbols": syms,
                "index_text": f"{sources.path_terms(rel)} {sources.path_terms(rel)} {' '.join(syms)}"}
        words = semantics.live_search_text(workspace, rel, sem.get(rel))
        cand_dec = None
        if dec_facts.get(rel):
            dtext = decisions_mod.search_text(dec_facts[rel], dec_why, DECISION_WHY_ONLY)
            if dtext:
                cand_dec = dtext
        if words:  # scored apart from the path and symbol words, then added on the same scale (see semantics.WEIGHT)
            cand["sem_text"] = words
        if cand_dec:
            cand["dec_text"] = cand_dec
        cands.append(cand)
    return files, cands, index


_resolver = sources.import_resolver  # moved to sources so the ontology shares it


def assemble(workspace: Path, stage: str, task: str = "", feature: str | None = None, story_id: str | None = None,
             paths: list[str] | None = None, budget: int | None = None, step: str | None = None,
             registry: dict[str, Any] | None = None, disable: tuple[str, ...] | list[str] = (),
             as_of: float | None = None, diff_base: str | None = None,
             learning: "learning_mod.Runtime | None" = None, record: bool = False,
             linear_export: str | None = None) -> dict:
    """`disable` switches off memory sources (lessons, cochange, cards); `as_of` pins lesson fade for replays.
    `diff_base` adds the paths changed since that git ref as hints (pr-review). `learning` pins learned weights and priors
    (default: the workspace's current version, or its holdout version for 10% of keys); `record` adds candidates for the loops."""
    workspace = workspace.resolve()
    if feature is not None and not KEBAB.fullmatch(feature):
        raise ValueError("feature must be kebab-case")
    if story_id is not None and not STORY_ID.fullmatch(story_id):
        raise ValueError("invalid story id")
    registry = registry if registry is not None else profiles.load_registry()
    profile = profiles.resolve_profile(stage, step, registry)
    profile["sources"] = [x for x in profile["sources"] if x not in set(disable)]
    memory = {x for x in profile["sources"] if x in profiles.MEMORY}
    persona = profiles.persona_for(stage, step, registry)
    limit = int(budget) if budget else profile["budget_tokens"]
    task = (task or "")[:MAX_TASK_CHARS]
    warnings: list[str] = []
    scope = ScopeFilter(workspace, persona, feature, registry)
    now = as_of if as_of is not None else time.time()
    diff_paths: list[str] = []
    if diff_base:
        diff_paths = learning_mod.git_diff_paths(workspace, diff_base)
        paths = list(paths or []) + [p for p in diff_paths if p not in (paths or [])]
    key = story_id or task or " ".join(paths or [])  # holdout bucket: hash of the story id, else of the task
    rt = learning if learning is not None else learning_mod.load_runtime(workspace, stage, key, now)
    w = rt.weights

    required = required_items(workspace, stage, feature, story_id, scope, warnings)
    files, cands, index = build_candidates(workspace, profile, feature, scope, warnings, now)
    adapters, adapter_warnings = external_mod.load_config(workspace, linear_export)
    warnings.extend(adapter_warnings)
    external_reports: list[dict[str, Any]] = []
    if adapters:
        query = {"schema_version": SCHEMA_VERSION, "stage": stage, "task": task[:external_mod.QUERY_TASK_CHARS], "feature": feature,
                 "story_id": story_id, "paths": list(paths or [])[:external_mod.QUERY_PATHS]}
        ext_cands, external_reports = external_mod.collect(workspace, profile["sources"], query, scope, adapters)
        cands += ext_cands
    known = {c["rel"] for c in cands if c["kind"] == "file"} | {f["path"] for f in index["files"]}
    all_files = {rel for rel in files if scope.reason(rel) is None}

    query_text = task + " " + " ".join(paths or [])
    query = tokenize(query_text)
    bm = BM25([tokenize(c["index_text"]) for c in cands])
    raw = bm.scores(query)
    sem_idx = [i for i, c in enumerate(cands) if c.get("sem_text")]
    if sem_idx and query:
        for k, v in BM25([tokenize(cands[i]["sem_text"]) for i in sem_idx]).scores(query).items():
            raw[sem_idx[k]] = raw.get(sem_idx[k], 0.0) + semantics.WEIGHT * v
    dec_idx = [i for i, c in enumerate(cands) if c.get("dec_text")]
    if dec_idx and query:  # decision text is its own pass on the BM25 scale, like the docstring layer
        for k, v in BM25([tokenize(cands[i]["dec_text"]) for i in dec_idx]).scores(query).items():
            raw[dec_idx[k]] = raw.get(dec_idx[k], 0.0) + DECISION_WEIGHT * v
    top = max(raw.values()) if raw else 0.0
    for i, cand in enumerate(cands):
        cand["raw"] = (raw.get(i, 0.0) / top) if top else 0.0
        if cand["kind"] == "adapter":  # external items: the adapter's own weight, not a learned source factor
            cand["src"] = "adapter"
            cand["score"] = cand["raw"] * cand["weight"]
        else:
            cand["src"] = "bm25_docs" if cand["kind"] == "chunk" else "bm25_code"
            cand["score"] = cand["raw"] * w[cand["src"]]
        cand["why"] = ("bm25: " + ", ".join(bm.matched_terms(i, query))) if raw.get(i) else ""
    by_rel: dict[str, list[dict]] = {}
    for cand in cands:
        if cand["kind"] != "adapter":
            by_rel.setdefault(cand["rel"], []).append(cand)

    # explicit and mentioned path hints
    hint_score: dict[str, tuple[float, str]] = {}
    for rel in paths or []:
        rel = rel.strip().lstrip("./") if not rel.startswith("/") else rel
        if rel in all_files or scope.reason(rel) is not None:
            hint_score[rel] = (1.0, "path hint")
    for rel in sources.mentioned_paths(task, all_files):
        hint_score.setdefault(rel, (0.95, "path named in task"))
    for rel, (score, why) in sorted(hint_score.items()):
        group = by_rel.get(rel)
        if group:
            best = group[0]
            if score >= best["score"]:
                best["score"], best["raw"], best["src"], best["why"] = score, score, "hint", why
        elif scope.allow(rel):
            category = sources.classify(rel, feature)
            if Path(rel).suffix.lower() in sources.DOC_SUFFIXES and category in profile["sources"]:
                text = sources.read_text(workspace, rel)
                chunks = sources.chunk_text(rel, text) if text else []
                if chunks:
                    cands.append({"kind": "chunk", "rel": rel, "source": category, "chunk": chunks[0], "score": score, "raw": score, "src": "hint", "why": why})
                    by_rel[rel] = [cands[-1]]
            elif "code" in profile["sources"]:
                cands.append({"kind": "file", "rel": rel, "source": "code", "symbols": index["symbols"].get(rel, []),
                              "score": score, "raw": score, "src": "hint", "why": why})
                by_rel[rel] = [cands[-1]]
        else:
            continue
    seen_hint_drop = {r for r in hint_score if scope.reason(r)}  # hints outside scope are dropped, never surfaced
    for rel in seen_hint_drop:
        by_rel.pop(rel, None)
    cands = [c for c in cands if c["rel"] not in seen_hint_drop]

    # 1-hop graph walk from the strongest code seeds
    resolve = _resolver(known)
    file_cands = {c["rel"]: c for c in cands if c["kind"] == "file"}
    seeds = sorted((c for c in file_cands.values() if c["score"] > 0), key=lambda c: (-c["score"], c["rel"]))[:SEED_COUNT]
    seeds += [file_cands[r] for r in sorted(hint_score) if r in file_cands and file_cands[r] not in seeds]
    outgoing: dict[str, list[str]] = {}
    incoming: dict[str, list[str]] = {}
    for edge in index["edges"]:
        tgt = resolve(edge["source"], edge["target"])
        if tgt and tgt != edge["source"]:
            outgoing.setdefault(edge["source"], []).append(tgt)
            incoming.setdefault(tgt, []).append(edge["source"])
    # typed call edges do not add neighbours (a call needs an import); they say which imported files a seed really uses
    called_by: dict[str, set[str]] = {}
    calling: dict[str, set[str]] = {}
    for edge in index.get("calls") or []:
        tgt = resolve(edge["source"], edge["target"]) if edge["target"] else None
        if tgt and tgt != edge["source"]:
            called_by.setdefault(edge["source"], set()).add(tgt)
            calling.setdefault(tgt, set()).add(edge["source"])
    for seed in seeds:
        rel = seed["rel"]
        first = lambda used: (lambda n: (n not in used, n))  # noqa: E731  files with a call edge come first, then by name
        links = [(n, f"imported by seed {rel}") for n in sorted(set(outgoing.get(rel, [])), key=first(called_by.get(rel, set())))[:NEIGHBORS_PER_SEED]]
        links += [(n, f"imports seed {rel}") for n in sorted(set(incoming.get(rel, [])), key=first(calling.get(rel, set())))[:NEIGHBORS_PER_SEED]]
        links += [(n, f"test for seed {rel}") for n in sorted(index["tests_by_source"].get(rel, []))[:TESTS_PER_SEED]]
        for neighbor, why in links:
            cand = file_cands.get(neighbor)
            if cand is None:
                continue
            raw_boost = 0.5 * seed["raw"]
            boosted = raw_boost * w["graph"]
            if boosted > cand["score"]:
                cand["score"], cand["raw"], cand["src"], cand["why"] = boosted, raw_boost, "graph", why

    def add_path_candidate(rel: str, score: float, why: str, raw: float | None = None, src: str = "hint") -> None:
        category = sources.classify(rel, feature)
        if Path(rel).suffix.lower() in sources.DOC_SUFFIXES:
            text = sources.read_text(workspace, rel) if category in profile["sources"] else None
            chunks = sources.chunk_text(rel, text) if text else []
            if chunks:
                cands.append({"kind": "chunk", "rel": rel, "source": category, "chunk": chunks[0], "score": score,
                              "raw": score if raw is None else raw, "src": src, "why": why})
                by_rel[rel] = [cands[-1]]
        elif "code" in profile["sources"]:
            cands.append({"kind": "file", "rel": rel, "source": "code", "symbols": index["symbols"].get(rel, []), "score": score,
                          "raw": score if raw is None else raw, "src": src, "why": why})
            by_rel[rel] = [cands[-1]]

    cochange_added = 0
    if "cochange" in memory:
        co = signals_mod.load_cochange(workspace)
        rel_best: dict[str, float] = {}
        rel_raw: dict[str, float] = {}
        for c in cands:
            if c["score"] > rel_best.get(c["rel"], 0.0):
                rel_best[c["rel"]], rel_raw[c["rel"]] = c["score"], c["raw"]
        tops = sorted(((sc, r) for r, sc in rel_best.items() if sc > 0), key=lambda t: (-t[0], t[1]))[:SEED_COUNT]
        for _seed_score, rel in tops:
            seed_raw = rel_raw[rel]
            for partner, count in co.get(rel, [])[:COCHANGE_PER_SEED]:
                if partner == rel or partner not in all_files:
                    continue
                raw_boost = seed_raw * min(0.6, 0.2 + 0.1 * count)
                boost = raw_boost * w["cochange"]
                why = f"co-changes with {rel} ({count}x)"
                group = by_rel.get(partner)
                if group:
                    best = max(group, key=lambda c: c["score"])
                    if boost > best["score"]:
                        best["score"], best["raw"], best["src"], best["why"] = boost, raw_boost, "cochange", why
                        cochange_added += 1
                else:
                    before = len(cands)
                    add_path_candidate(partner, boost, why, raw_boost, "cochange")
                    cochange_added += len(cands) - before

    # strong-signal ranking (pilot, off by default): files tied to fix/revert commits rank higher, and the files repaired
    # together with a strong seed are pulled in. Strong signals only come from git history and verifier failures.
    strong_added = 0
    if strong_rank_enabled() and stage in STRONG_STAGES:  # reads signals, not lesson cards, so `--disable lessons` leaves it on
        spaths = signals_mod.load_strong_paths(workspace)
        slinks = signals_mod.load_strong_links(workspace)
        rel_best = {}
        rel_raw = {}
        for c in cands:
            if c["score"] > rel_best.get(c["rel"], 0.0):
                rel_best[c["rel"]], rel_raw[c["rel"]] = c["score"], c["raw"]
        tops = sorted(((sc, r) for r, sc in rel_best.items() if sc > 0), key=lambda t: (-t[0], t[1]))[:SEED_COUNT]
        for _s, rel in tops:
            for partner, count in slinks.get(rel, [])[:STRONG_LINKS_PER_SEED]:
                if partner == rel or partner not in all_files or scope.reason(partner) is not None:
                    continue
                raw_boost = rel_raw[rel] * min(0.7, STRONG_LINK_BASE + 0.1 * count)
                why = f"repaired together with {rel} ({count}x)"
                group = by_rel.get(partner)
                if group:
                    best = max(group, key=lambda c: c["score"])
                    if raw_boost > best["score"]:
                        best["score"], best["raw"], best["src"], best["why"] = raw_boost, raw_boost, "strong", why
                        strong_added += 1
                else:
                    before = len(cands)
                    add_path_candidate(partner, raw_boost, why, raw_boost, "strong")
                    strong_added += len(cands) - before
        for c in cands:
            n = spaths.get(c["rel"], 0)
            if n and c["score"] > 0 and c.get("src") not in ("hint", "adapter"):
                c["score"] *= 1 + min(STRONG_BOOST_CAP, STRONG_BOOST * n)

    # learned re-ranking: files with an in-force lesson scale by the lessons weight, every path by its usefulness prior.
    # Explicit hints are never re-ranked. With default weights and no priors every factor is exactly 1.
    lesson_by_path: dict[str, list[dict]] = {}
    if "lessons" in memory:
        for les in lessons_mod.load_current(workspace, now):
            lesson_by_path.setdefault(les["path"], []).append(les)
    for c in cands:
        c["lesson"], c["pdev"] = 0.0, 0.0
        if c["score"] <= 0 or c.get("src") in ("hint", "adapter"):
            continue
        group = lesson_by_path.get(c["rel"])
        if group:
            c["lesson"] = max(x["confidence"] for x in group)
            c["score"] *= 1 + (w["lessons"] - 1) * c["lesson"]
        c["pdev"] = rt.dev(c["rel"])
        c["score"] *= learning_mod.prior_factor(w["prior"], c["pdev"])

    ranked = [c for c in cands if c["score"] > 0]
    ranked.sort(key=lambda c: (-c["score"], c["rel"], c["chunk"]["start"] if c["kind"] == "chunk" else 0))

    card_store = cards_mod.load(workspace) if "cards" in memory else {}
    model_cards: dict[str, str | None] = {}

    def to_item(c: dict, compact: bool = False) -> dict:
        category_scope = "feature" if c["source"] == "feature" else "workspace"
        if c["kind"] == "adapter":
            return external_mod.to_item(c, compact)
        if c["kind"] == "chunk":
            chunk = c["chunk"]
            text, last = sources.clip_chunk(chunk)
            detail = sources.first_detail(chunk["body"], chunk["title"])
            if compact:  # card only: the excerpt is retrievable by its citation
                if c["rel"] not in model_cards:
                    model_cards[c["rel"]] = cards_mod.model_card(workspace, card_store, c["rel"])
                detail = model_cards[c["rel"]] or detail
                text = None
            return make_item(source=c["source"], path=c["rel"], title=chunk["title"],
                             detail=detail, text=text,
                             lines=(chunk["start"], last), score=c["score"], scope=category_scope, why=c["why"])
        syms = ", ".join(c["symbols"][:6])
        return make_item(source=c["source"], path=c["rel"], title=c["rel"], detail=("symbols: " + syms) if syms else c["source"] + " file",
                         score=c["score"], scope=category_scope, why=c["why"])

    required_paths = {i["path"] for i in required}
    used = sum(i["tokens"] for i in required)
    selected: list[dict] = []
    omitted: list[dict] = []
    per_path: dict[str, int] = {}
    for c in ranked:
        if c["rel"] in required_paths and c["kind"] == "chunk":
            continue
        if per_path.get(c["rel"], 0) >= MAX_CHUNKS_PER_PATH:
            continue
        item = to_item(c, compact="cards" in memory and len(selected) >= FULL_TEXT_ITEMS)
        if len(selected) >= profile["k"] or used + item["tokens"] > limit:
            if len(omitted) < MAX_OMITTED:
                omitted.append({k: item[k] for k in ("id", "path", "url", "source", "card", "tokens", "score", "why") if k in item}
                               | ({"lines": item["lines"]} if "lines" in item else {}))
            continue
        per_path[c["rel"]] = per_path.get(c["rel"], 0) + 1
        selected.append(item)
        used += item["tokens"]

    lesson_items: list[dict] = []
    review_cap = min(LESSON_CAP_REVIEW, max(LESSON_CAP, len(diff_paths))) if diff_paths else LESSON_CAP
    if "lessons" in memory:
        by_path = lesson_by_path
        if by_path:
            base = [i["path"] for i in selected if i["source"] in ("code", "test")]
            near: list[str] = []
            for rel in base:
                near += sorted(set(outgoing.get(rel, [])) | set(incoming.get(rel, [])))
                near += [p for p, _ in co.get(rel, [])[:COCHANGE_PER_SEED]] if "cochange" in memory else []  # map loaded once for ranking
            order = [r for r in dict.fromkeys(base + near + [i["path"] for i in selected if "path" in i]) if r in by_path]
            order = [r for r in dict.fromkeys(diff_paths + order) if r in by_path] if diff_paths else order
            diff_set = set(diff_paths)
            # diff paths first, then by confidence weighted by the path's past outcomes (usefulness prior)
            order.sort(key=lambda r: (r not in diff_set, -max(x["confidence"] for x in by_path[r]) * learning_mod.prior_factor(w["prior"], rt.dev(r))))
            for rel in order:
                if len(lesson_items) >= review_cap:
                    break
                if rel not in all_files or scope.reason(rel) is not None:
                    continue
                group = by_path[rel]
                top = max(group, key=lambda x: x["confidence"])
                lines = [t for x in group for t in x["summary"]][:3]
                commits = [c for x in group for c in x.get("commits", [])][:5]
                item = make_item(source="lessons", path=rel, title=f"Lesson: {rel}", detail=lines[0] if lines else "risky file",
                                 text="\n".join(lines), score=min(1.0, top["confidence"]), scope="workspace",
                                 why=f"lesson (confidence {top['confidence']}): " + ("; ".join(lines[:1]) or "approved note"))
                item["id"] = item_id("lesson:" + rel, None, None)
                if commits:
                    item["commits"] = commits
                if used + item["tokens"] > limit:
                    continue
                used += item["tokens"]
                lesson_items.append(item)

    decision_items: list[dict] = []
    if decisions_mod.enabled() and "decisions" not in set(disable):
        facts = decisions_mod.by_subject(decisions_mod.load(workspace), now)  # ended facts never come back
        why_map = decisions_mod.load_why(workspace)
        taken = {i["path"] for i in lesson_items}
        for rel in dict.fromkeys(i["path"] for i in selected if i.get("path") and i["source"] in ("code", "test", "doc")):
            if len(decision_items) >= DECISION_CAP:
                break
            if rel not in facts or rel in taken or rel not in all_files or scope.reason(rel) is not None:
                continue
            shown = sorted(facts[rel], key=lambda f: f["valid_from"], reverse=True)[:max(1, DECISION_SHOWN)]
            fact = shown[0]
            lines = []
            for f in shown:
                ln = f"decided {f['valid_from'][:10]}: {f['value']}" + (f" (#{f['pr']})" if f.get("pr") else "")
                if why_map.get(f.get("commit") or ""):
                    ln += f" because {why_map[f['commit']]}"
                lines.append(ln)
            line = " | ".join(lines)
            fixes = list(dict.fromkeys(x for f in shown for x in f.get("fixes", [])))
            if fixes:
                line += "; fixed or reverted in " + ", ".join(x[:7] for x in fixes[-3:])
            item = make_item(source="decisions", path=rel, title=f"Decision: {rel}", detail=line, text=fact.get("detail") or None,
                             score=0.5, scope="workspace", why=f"decision, active since {fact['valid_from'][:10]}")
            item["id"] = item_id("decision:" + rel, None, None)
            cites = [f["commit"] for f in shown if f.get("commit")]
            if cites:  # the deciding commits first, then the fixes and reverts this file went through
                item["commits"] = list(dict.fromkeys(cites + [x for x in fixes if x not in cites]))
            if used + item["tokens"] > limit:
                continue
            used += item["tokens"]
            decision_items.append(item)
    items = required + selected + lesson_items + decision_items
    for report in external_reports:
        report["used"] = sum(1 for i in selected if i.get("adapter") == report["name"])
    external_block = {"adapters": external_reports} if external_reports else None
    learning_block: dict[str, Any] = rt.label()
    if record:
        seen_rel: set[str] = set()
        rows = []
        for c in ranked:
            if c["kind"] == "adapter" or c["rel"] in seen_rel:  # adapter citations are not workspace files a diff can touch
                continue
            seen_rel.add(c["rel"])
            rows.append({"path": c["rel"], "src": c.get("src", "hint"), "raw": round(c.get("raw", 0.0), 4),
                         "lesson": round(c.get("lesson", 0.0), 3), "pdev": round(c.get("pdev", 0.0), 3)})
            if len(rows) >= learning_mod.CANDIDATE_LIMIT:
                break
        learning_block["candidates"] = rows
        learning_block["unknown_terms"] = sorted({t for t in tokenize(task) if t not in bm.postings})[: learning_mod.UNKNOWN_TERM_LIMIT]
    review: dict[str, Any] | None = None
    if diff_base:
        cochange_map = signals_mod.load_cochange(workspace)
        diff_set = set(diff_paths)
        risk = []
        for rel in diff_paths:
            if rel not in all_files:
                continue
            group = lesson_by_path.get(rel) or []
            risk.append({"path": rel, "lesson_confidence": max((x["confidence"] for x in group), default=None),
                         "usefulness_prior": rt.dev(rel) or None,
                         "usually_changes_with": [p for p, _ in cochange_map.get(rel, [])[:COCHANGE_PER_SEED] if p not in diff_set and p in all_files][:3]})
        review = {"diff_base": diff_base, "diff_paths": [r for r in diff_paths if scope.reason(r) is None], "risk": risk}
    return {
        "schema_version": SCHEMA_VERSION,
        "stage": stage,
        "persona": persona,
        "feature": feature,
        "story_id": story_id,
        "query": task[:200],
        "profile": {"sources": profile["sources"], "k": profile["k"], "budget_tokens": limit},
        "budget": {"limit": limit, "used": used, "required": sum(i["tokens"] for i in required),
                   "required_over_budget": sum(i["tokens"] for i in required) > limit},
        "items": items,
        "omitted": omitted,
        "dropped_by_scope": dict(sorted(scope.dropped.items())),
        "warnings": warnings,
        "memory": {"enabled": sorted(memory), "lessons": len(lesson_items), "decisions": len(decision_items), "cochange_expanded": cochange_added, "strong_expanded": strong_added},
        "learning": learning_block,
        **({"review": review} if review is not None else {}),
        **({"external": external_block} if external_block is not None else {}),
    }


def render_markdown(bundle: dict) -> str:
    lines = [f"# Context bundle — {bundle['stage']} ({bundle['persona']})", "",
             f"Budget: {bundle['budget']['used']}/{bundle['budget']['limit']} tokens (estimate = bytes/4)", ""]
    run_id = (bundle.get("learning") or {}).get("run_id")
    if run_id:
        lines += [f"Run id: `{run_id}` (pass to `adlc5 context outcome record --run-id`)", ""]
    for w in bundle["warnings"]:
        lines.append(f"> warning: {w}")
    for item in bundle["items"]:
        cite = item.get("path") or item.get("url") or ""
        cite += f":{item['lines'][0]}-{item['lines'][1]}" if "lines" in item and "path" in item else ""
        flag = " [required]" if item.get("required") else ""
        lines += [f"## {item['title']}{flag}", f"`{cite}` · {item['source']} · score {item['score']} · {item['why']}", ""]
        lines += [item["text"] if item.get("text") else item["card"], ""]
    if bundle["omitted"]:
        lines += ["## Omitted — retrieve by citation", ""]
        for o in bundle["omitted"]:
            cite = o.get("path") or o.get("url") or ""
            cite += f":{o['lines'][0]}-{o['lines'][1]}" if "lines" in o and "path" in o else ""
            lines.append(f"- `{cite}` ({o['tokens']} tokens) — {o['card']}")
        lines.append("")
    return "\n".join(lines)


def log_usage(workspace: Path, feature: str | None, bundle: dict) -> str | None:
    """Append bundle size to the feature usage ledger via its documented `record` path (extra fields only)."""
    import subprocess
    if not feature or not (workspace / ".adlc5" / feature).is_dir():
        return "log-usage skipped: --feature must name an existing .adlc5/{feature} directory"
    extra = {"context_bundle": {"tokens": bundle["budget"]["used"], "items": len(bundle["items"]),
                                "required_tokens": bundle["budget"]["required"], "omitted": len(bundle["omitted"]),
                                "lessons": bundle["memory"]["lessons"], "stage": bundle["stage"]}}
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "memory" / "usage-ledger.py"), "record", "--feature", feature,
                           "--workspace", str(workspace), "--model-id", "context-assembler", "--stage", bundle["stage"],
                           "--total-tokens", "0", "--extra-json", json.dumps(extra), "--note", "context assemble bundle size"],
                          capture_output=True, text=True, check=False)
    lessons_used = [i["path"] for i in bundle["items"] if i["source"] == "lessons"]
    if lessons_used:
        lessons_mod.mark_used(workspace, lessons_used)
    return None if proc.returncode == 0 else "log-usage failed: " + (proc.stderr or proc.stdout)[-200:]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", required=True, choices=profiles.STAGES)
    p.add_argument("--step", help="optional step id for a step-level profile and persona")
    p.add_argument("--task", default="", help="task or query text")
    p.add_argument("--feature")
    p.add_argument("--story-id")
    p.add_argument("--path", action="append", default=[], help="repository-relative path hint (repeatable)")
    p.add_argument("--budget", type=int)
    p.add_argument("--workspace", default=".")
    p.add_argument("--format", choices=("json", "markdown"), default="json")
    p.add_argument("--disable", default="", help="comma-separated memory sources to switch off: lessons,cochange,cards (phase-0 replay)")
    p.add_argument("--as-of", type=float, help="epoch seconds used for lesson fade (deterministic replay)")
    p.add_argument("--diff-base", metavar="REF", help="pr-review: also use the paths changed since REF (git diff REF...HEAD) as hints")
    p.add_argument("--record-run", action="store_true", help="append this run (bundle and candidates) to .agent-cache/context/runs.jsonl for the learning loops")
    p.add_argument("--log-usage", action="store_true", help="append bundle tokens and item count to the feature usage ledger (needs --feature)")
    p.add_argument("--linear-export", metavar="PATH", help="enable the built-in Linear adapter for this call with an exported issues JSON (no network)")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if not (args.task.strip() or args.feature or args.path or args.diff_base):
        print(json.dumps({"status": "error", "error": "provide --task, --feature, --path or --diff-base"}))
        return 2
    try:
        bundle = assemble(workspace, args.stage, args.task, args.feature, args.story_id, args.path, args.budget, args.step,
                          disable=[d for d in args.disable.split(",") if d], as_of=args.as_of,
                          diff_base=args.diff_base, record=args.record_run,
                          linear_export=args.linear_export)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    if args.record_run:
        bundle["learning"]["run_id"] = learning_mod.record_run(workspace, bundle)
    if args.log_usage:
        problem = log_usage(workspace, args.feature, bundle)
        if problem:
            bundle["warnings"].append(problem)
    print(render_markdown(bundle) if args.format == "markdown" else json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Assemble a ranked, budgeted, cited context bundle for a stage (BM25 + 1-hop graph walk; no LLM, no vectors)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import cards as cards_mod, lessons as lessons_mod, profiles, signals as signals_mod, sources  # noqa: E402
from context.bm25 import BM25, tokenize  # noqa: E402
from context.items import estimate_tokens, item_id, make_item  # noqa: E402
from lib.personas_load import check_persona_context, path_matches_pattern  # noqa: E402

SCHEMA_VERSION = "1.0"
MAX_CHUNKS_PER_PATH = 2
SEED_COUNT = 5
NEIGHBORS_PER_SEED = 6
TESTS_PER_SEED = 3
COCHANGE_PER_SEED = 5
LESSON_CAP = 3  # lesson cards per bundle; they fit the token budget but do not count toward k
FULL_TEXT_ITEMS = 4  # beyond this rank, non-required chunks are cards only (retrieve by citation)
MAX_OMITTED = 10
MAX_TASK_CHARS = 20_000
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STORY_ID = re.compile(r"[A-Za-z0-9_-]+")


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

    def _reason(self, rel: str) -> str | None:
        if rel.startswith("/") or ".." in rel.split("/") or not sources.safe_file(self.workspace, rel):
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


def build_candidates(workspace: Path, profile: dict, feature: str | None, scope: ScopeFilter, warnings: list[str]):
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
    for f in index["files"]:
        rel = f["path"]
        source = "test" if f.get("kind") == "test" or rel in set(index["tests"]) else "code"
        if source not in wanted or not scope.allow(rel):
            continue
        syms = index["symbols"].get(rel, [])
        cands.append({"kind": "file", "rel": rel, "source": source, "symbols": syms,
                      "index_text": f"{sources.path_terms(rel)} {sources.path_terms(rel)} {' '.join(syms)}"})
    return files, cands, index


def _resolver(known: set[str]):
    """Map an import target (dotted module or relative JS path) to a workspace file, when unambiguous."""
    dotted: dict[str, list[str]] = {}
    for rel in sorted(known):
        if rel.endswith(".py"):
            parts = rel[:-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for i in range(len(parts)):
                dotted.setdefault(".".join(parts[i:]), []).append(rel)

    def resolve(source: str, target: str) -> str | None:
        if target.startswith("."):
            base = Path(source).parent
            stripped = target.lstrip(".")
            if "/" in target:
                joined = (base / target).as_posix()
                parts: list[str] = []
                for seg in joined.split("/"):
                    if seg == "..":
                        if parts:
                            parts.pop()
                    elif seg != ".":
                        parts.append(seg)
                norm = "/".join(parts)
                for ext in ("", ".ts", ".tsx", ".js", ".jsx", ".py", "/index.ts", "/index.js"):
                    if norm + ext in known:
                        return norm + ext
                return None
            hit = dotted.get(".".join(filter(None, [".".join(base.parts), stripped])))
            return hit[0] if hit and len(hit) == 1 else None
        hit = dotted.get(target)
        if hit and len(hit) == 1:
            return hit[0]
        for ext in (".ts", ".tsx", ".js", ".jsx", ""):
            if target + ext in known:
                return target + ext
        return None

    return resolve


def assemble(workspace: Path, stage: str, task: str = "", feature: str | None = None, story_id: str | None = None,
             paths: list[str] | None = None, budget: int | None = None, step: str | None = None,
             registry: dict[str, Any] | None = None, disable: tuple[str, ...] | list[str] = (),
             as_of: float | None = None) -> dict:
    """`disable` switches off memory sources (lessons, cochange, cards); `as_of` pins lesson fade for replays."""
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

    required = required_items(workspace, stage, feature, story_id, scope, warnings)
    files, cands, index = build_candidates(workspace, profile, feature, scope, warnings)
    known = {c["rel"] for c in cands if c["kind"] == "file"} | {f["path"] for f in index["files"]}
    all_files = {rel for rel in files if scope.reason(rel) is None}

    query_text = task + " " + " ".join(paths or [])
    query = tokenize(query_text)
    bm = BM25([tokenize(c["index_text"]) for c in cands])
    raw = bm.scores(query)
    top = max(raw.values()) if raw else 0.0
    for i, cand in enumerate(cands):
        cand["score"] = (raw.get(i, 0.0) / top) if top else 0.0
        cand["why"] = ("bm25: " + ", ".join(bm.matched_terms(i, query))) if raw.get(i) else ""
    by_rel: dict[str, list[dict]] = {}
    for cand in cands:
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
                best["score"], best["why"] = score, why
        elif scope.allow(rel):
            category = sources.classify(rel, feature)
            if Path(rel).suffix.lower() in sources.DOC_SUFFIXES and category in profile["sources"]:
                text = sources.read_text(workspace, rel)
                chunks = sources.chunk_text(rel, text) if text else []
                if chunks:
                    cands.append({"kind": "chunk", "rel": rel, "source": category, "chunk": chunks[0], "score": score, "why": why})
                    by_rel[rel] = [cands[-1]]
            elif "code" in profile["sources"]:
                cands.append({"kind": "file", "rel": rel, "source": "code", "symbols": index["symbols"].get(rel, []),
                              "score": score, "why": why})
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
    for seed in seeds:
        rel = seed["rel"]
        links = [(n, f"imported by seed {rel}") for n in sorted(set(outgoing.get(rel, [])))[:NEIGHBORS_PER_SEED]]
        links += [(n, f"imports seed {rel}") for n in sorted(set(incoming.get(rel, [])))[:NEIGHBORS_PER_SEED]]
        links += [(n, f"test for seed {rel}") for n in sorted(index["tests_by_source"].get(rel, []))[:TESTS_PER_SEED]]
        for neighbor, why in links:
            cand = file_cands.get(neighbor)
            if cand is None:
                continue
            boosted = 0.5 * seed["score"]
            if boosted > cand["score"]:
                cand["score"], cand["why"] = boosted, why

    def add_path_candidate(rel: str, score: float, why: str) -> None:
        category = sources.classify(rel, feature)
        if Path(rel).suffix.lower() in sources.DOC_SUFFIXES:
            text = sources.read_text(workspace, rel) if category in profile["sources"] else None
            chunks = sources.chunk_text(rel, text) if text else []
            if chunks:
                cands.append({"kind": "chunk", "rel": rel, "source": category, "chunk": chunks[0], "score": score, "why": why})
                by_rel[rel] = [cands[-1]]
        elif "code" in profile["sources"]:
            cands.append({"kind": "file", "rel": rel, "source": "code", "symbols": index["symbols"].get(rel, []), "score": score, "why": why})
            by_rel[rel] = [cands[-1]]

    cochange_added = 0
    if "cochange" in memory:
        co = signals_mod.load_cochange(workspace)
        rel_best: dict[str, float] = {}
        for c in cands:
            rel_best[c["rel"]] = max(rel_best.get(c["rel"], 0.0), c["score"])
        tops = sorted(((sc, r) for r, sc in rel_best.items() if sc > 0), key=lambda t: (-t[0], t[1]))[:SEED_COUNT]
        for seed_score, rel in tops:
            for partner, count in co.get(rel, [])[:COCHANGE_PER_SEED]:
                if partner == rel or partner not in all_files:
                    continue
                boost = seed_score * min(0.6, 0.2 + 0.1 * count)
                why = f"co-changes with {rel} ({count}x)"
                group = by_rel.get(partner)
                if group:
                    best = max(group, key=lambda c: c["score"])
                    if boost > best["score"]:
                        best["score"], best["why"] = boost, why
                        cochange_added += 1
                else:
                    before = len(cands)
                    add_path_candidate(partner, boost, why)
                    cochange_added += len(cands) - before

    ranked = [c for c in cands if c["score"] > 0]
    ranked.sort(key=lambda c: (-c["score"], c["rel"], c["chunk"]["start"] if c["kind"] == "chunk" else 0))

    card_store = cards_mod.load(workspace) if "cards" in memory else {}
    model_cards: dict[str, str | None] = {}

    def to_item(c: dict, compact: bool = False) -> dict:
        category_scope = "feature" if c["source"] == "feature" else "workspace"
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
                omitted.append({k: item[k] for k in ("id", "path", "source", "card", "tokens", "score", "why")}
                               | ({"lines": item["lines"]} if "lines" in item else {}))
            continue
        per_path[c["rel"]] = per_path.get(c["rel"], 0) + 1
        selected.append(item)
        used += item["tokens"]

    lesson_items: list[dict] = []
    if "lessons" in memory:
        now = as_of if as_of is not None else __import__("time").time()
        by_path = {}
        for les in lessons_mod.load_current(workspace, now):
            by_path.setdefault(les["path"], []).append(les)
        if by_path:
            base = [i["path"] for i in selected if i["source"] in ("code", "test")]
            near: list[str] = []
            for rel in base:
                near += sorted(set(outgoing.get(rel, [])) | set(incoming.get(rel, [])))
                near += [p for p, _ in signals_mod.load_cochange(workspace).get(rel, [])[:COCHANGE_PER_SEED]] if "cochange" in memory else []
            order = [r for r in dict.fromkeys(base + near + [i["path"] for i in selected]) if r in by_path]
            order.sort(key=lambda r: -max(x["confidence"] for x in by_path[r]))
            for rel in order:
                if len(lesson_items) >= LESSON_CAP:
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

    items = required + selected + lesson_items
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
        "memory": {"enabled": sorted(memory), "lessons": len(lesson_items), "cochange_expanded": cochange_added},
    }


def render_markdown(bundle: dict) -> str:
    lines = [f"# Context bundle — {bundle['stage']} ({bundle['persona']})", "",
             f"Budget: {bundle['budget']['used']}/{bundle['budget']['limit']} tokens (estimate = bytes/4)", ""]
    for w in bundle["warnings"]:
        lines.append(f"> warning: {w}")
    for item in bundle["items"]:
        cite = item["path"] + (f":{item['lines'][0]}-{item['lines'][1]}" if "lines" in item else "")
        flag = " [required]" if item.get("required") else ""
        lines += [f"## {item['title']}{flag}", f"`{cite}` · {item['source']} · score {item['score']} · {item['why']}", ""]
        lines += [item["text"] if item.get("text") else item["card"], ""]
    if bundle["omitted"]:
        lines += ["## Omitted — retrieve by citation", ""]
        for o in bundle["omitted"]:
            cite = o["path"] + (f":{o['lines'][0]}-{o['lines'][1]}" if "lines" in o else "")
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
    p.add_argument("--log-usage", action="store_true", help="append bundle tokens and item count to the feature usage ledger (needs --feature)")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if not (args.task.strip() or args.feature or args.path):
        print(json.dumps({"status": "error", "error": "provide --task, --feature or --path"}))
        return 2
    try:
        bundle = assemble(workspace, args.stage, args.task, args.feature, args.story_id, args.path, args.budget, args.step,
                          disable=[d for d in args.disable.split(",") if d], as_of=args.as_of)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    if args.log_usage:
        problem = log_usage(workspace, args.feature, bundle)
        if problem:
            bundle["warnings"].append(problem)
    print(render_markdown(bundle) if args.format == "markdown" else json.dumps(bundle, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

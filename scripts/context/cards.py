#!/usr/bin/env python3
"""Per-file content-hash card cache. Cards are short descriptions only; they never carry confidence.

Default card: deterministic extract (first heading + first sentence, <=120 chars, origin `rule`).
A host's cheap-tier model (the Librarian agent) may supply better cards with `--import-cards PATH`;
those are stored with `origin: model` and only used while the file hash still matches.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import sources  # noqa: E402
from context.items import CARD_MAX  # noqa: E402

CACHE_REL = Path(".agent-cache") / "context" / "cards.json"
_SENTENCE = re.compile(r"(.+?[.!?])(?:\s|$)")


def content_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _clip(card: str) -> str:
    card = " ".join(card.split())
    return card if len(card) <= CARD_MAX else card[: CARD_MAX - 1].rstrip() + "…"


def rule_card(rel: str, text: str) -> str:
    """First heading plus first sentence of the first paragraph (markdown); docstring or first comment for code."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    heading, body = "", []
    in_fence = in_front = False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if i == 0 and s == "---":
            in_front = True
            continue
        if in_front:
            in_front = s != "---"
            continue
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not s:
            if body and not s:
                break
            continue
        if s.startswith("#") and rel.endswith(".md"):
            if not heading:
                heading = s.lstrip("# ").strip()
            elif body:
                break
            continue
        if s.startswith(("#!", "from __future__")) or (s.startswith("#") and not rel.endswith(".md") and len(s) < 3):
            continue
        body.append(s.strip('"\'#/* ').strip())
    para = " ".join(b for b in body if b)
    m = _SENTENCE.match(para)
    sentence = m.group(1) if m else para
    head = heading or Path(rel).name
    return _clip(f"{head} — {sentence}" if sentence and sentence != head else head)


def load(workspace: Path) -> dict[str, dict]:
    path = workspace / CACHE_REL
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("cards", {})
    except (json.JSONDecodeError, OSError, AttributeError):
        return {}


def save(workspace: Path, cards: dict[str, dict]) -> None:
    path = workspace / CACHE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": "1.0", "cards": dict(sorted(cards.items()))}, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def lookup(cards: dict[str, dict], rel: str, text: str) -> dict:
    """Cached card when the content hash matches (hit), else a freshly extracted rule card (miss)."""
    h = content_hash(text)
    entry = cards.get(rel)
    if entry and entry.get("hash") == h:
        return {**entry, "hit": True}
    return {"hash": h, "card": rule_card(rel, text), "origin": "rule", "hit": False}


def model_card(workspace: Path, cards: dict[str, dict], rel: str) -> str | None:
    """A model-supplied card for `rel`, only while the file is unchanged. Reads the file once."""
    entry = cards.get(rel)
    if not entry or entry.get("origin") != "model":
        return None
    text = sources.read_text(workspace, rel)
    return entry["card"] if text is not None and entry.get("hash") == content_hash(text) else None


def build(workspace: Path, files: list[str] | None = None) -> dict:
    cards = load(workspace)
    files = files if files is not None else [r for r, _ in sources.doc_paths(workspace, None, sources.list_workspace_files(workspace, None))]
    hits = misses = 0
    for rel in files:
        if sources.is_secret(rel):
            continue
        text = sources.read_text(workspace, rel)
        if text is None:
            continue
        found = lookup(cards, rel, text)
        if found["hit"]:
            hits += 1
        else:
            misses += 1
            cards[rel] = {k: found[k] for k in ("hash", "card", "origin")}
    save(workspace, cards)
    return {"status": "ok", "files": hits + misses, "cache_hits": hits, "recomputed": misses, "store": CACHE_REL.as_posix()}


def import_cards(workspace: Path, path: Path) -> dict:
    """JSONL {path, card, hash?}. A card for a changed file (hash mismatch) is rejected; cards are descriptions only."""
    cards = load(workspace)
    accepted, errors = 0, []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            rel, card = str(rec["path"]), _clip(str(rec["card"]))
            text = sources.read_text(workspace, rel)
            if text is None or sources.is_secret(rel):
                raise ValueError(f"{rel}: not a readable workspace file")
            h = content_hash(text)
            if rec.get("hash") and rec["hash"] != h:
                raise ValueError(f"{rel}: hash mismatch (file changed since the card was written)")
            if not card:
                raise ValueError("empty card")
            cards[rel] = {"hash": h, "card": card, "origin": "model"}
            accepted += 1
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"line {n}: {exc}")
    save(workspace, cards)
    return {"status": "ok", "accepted": accepted, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("build", "show"))
    p.add_argument("--workspace", default=".")
    p.add_argument("--import-cards", metavar="PATH", help="JSONL from a host's cheap-tier model: {path, card, hash?}")
    p.add_argument("--path", help="show: one file")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if args.import_cards:
        if not Path(args.import_cards).is_file():
            print(json.dumps({"status": "error", "error": "import file not found"}))
            return 2
        print(json.dumps(import_cards(ws, Path(args.import_cards)), indent=2))
    if args.action == "build":
        print(json.dumps(build(ws), indent=2))
    elif not args.import_cards:
        cards = load(ws)
        print(json.dumps({"status": "ok", "cards": {args.path: cards.get(args.path)} if args.path else cards}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

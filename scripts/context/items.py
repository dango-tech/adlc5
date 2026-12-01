"""ContextItem helpers: ids, cards, token estimate (bytes/4, like the other scripts)."""
from __future__ import annotations

import hashlib

CARD_MAX = 120


def estimate_tokens(text: str) -> int:
    return max(1, len(text.encode("utf-8")) // 4) if text else 0


def item_id(path: str, start: int | None, end: int | None) -> str:
    key = f"{path}:{start or ''}-{end or ''}"
    return "ci-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def make_card(title: str, detail: str = "") -> str:
    card = " ".join((title + (" — " + detail if detail else "")).split())
    return card if len(card) <= CARD_MAX else card[: CARD_MAX - 1].rstrip() + "…"


def make_item(*, source: str, path: str, title: str, detail: str = "", text: str | None = None,
              lines: tuple[int, int] | None = None, score: float, scope: str, why: str) -> dict:
    card = make_card(title, detail)
    item: dict = {
        "id": item_id(path, lines[0] if lines else None, lines[1] if lines else None),
        "source": source,
        "path": path,
        "title": title,
        "card": card,
        "tokens": estimate_tokens(card + (text or "")),
        "score": round(min(1.0, max(0.0, score)), 4),  # schema range; ranking uses the raw score
        "scope": scope,
        "why": why,
    }
    if lines:
        item["lines"] = [lines[0], lines[1]]
    if text:
        item["text"] = text
    return item

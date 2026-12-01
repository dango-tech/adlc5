#!/usr/bin/env python3
"""Linear adapter: map an exported Linear issues JSON file to ContextItem JSON lines. No network calls.

A host or MCP produces the export (for example a saved list_issues result). The assembler runs this as a
command adapter with the query JSON on stdin:
  ./scripts/adlc5 context assemble --stage specify --task "..." --linear-export PATH
Accepted export shapes: a list of issues, or an object with "issues", "nodes" or "data" holding that list.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

SCOPE = "linear"
CARD_MAX = 120
TEXT_MAX = 1200
STATE_MAX = 24
MAX_ISSUES = 500
MAX_EXPORT_BYTES = 5_000_000  # same cap as jsonl adapters in external.py


def clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def card_of(title: str, state: str) -> str:
    card = f"{title} — {state}" if state else title
    return card if len(card) <= CARD_MAX else card[: CARD_MAX - 1].rstrip() + "…"


def state_of(issue: dict[str, Any]) -> str:
    state = issue.get("state")
    name = state.get("name") if isinstance(state, dict) else state
    return clean(name)[:STATE_MAX]


def issues_of(export: Any) -> list[dict[str, Any]]:
    if isinstance(export, dict):
        for key in ("issues", "nodes", "data"):
            if isinstance(export.get(key), (list, dict)):
                return issues_of(export[key])
        return []
    if not isinstance(export, list):
        return []
    return [i for i in export if isinstance(i, dict)]


def item_for(issue: dict[str, Any]) -> dict[str, Any] | None:
    ident = clean(issue.get("identifier"))
    title = clean(issue.get("title"))
    url = clean(issue.get("url"))
    if not title or not url.startswith(("http://", "https://")):
        return None  # without a title or a url there is nothing to cite
    label = f"{ident}: {title}" if ident else title
    state = state_of(issue)
    card = card_of(label, state)
    text = " ".join(str(issue.get("description") or "").split())[:TEXT_MAX] or None
    tokens = max(1, len((card + (text or "")).encode("utf-8")) // 4)
    return {"id": "ci-" + hashlib.sha1(f"{url}:-".encode("utf-8")).hexdigest()[:10], "source": "adapter",
            "url": url, "title": label, "card": card, "tokens": tokens, "score": 0.0, "scope": SCOPE,
            "why": f"linear issue ({state or 'no state'})"} | ({"text": text} if text else {})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True, help="Linear issues exported as JSON")
    args = parser.parse_args(argv)
    sys.stdin.read()  # the query arrives on stdin; ranking happens in the assembler, so it is not needed here
    try:
        path = Path(args.export)
        if path.stat().st_size > MAX_EXPORT_BYTES:
            print(f"linear export over {MAX_EXPORT_BYTES} bytes; skipped", file=sys.stderr)
            return 1
        export = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"linear export unreadable: {exc.__class__.__name__}", file=sys.stderr)
        return 1
    issues = sorted(issues_of(export), key=lambda i: (str(i.get("updatedAt") or ""), clean(i.get("identifier"))), reverse=True)
    for issue in issues[:MAX_ISSUES]:
        item = item_for(issue)
        if item is not None:
            print(json.dumps(item, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

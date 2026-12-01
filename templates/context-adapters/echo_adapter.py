#!/usr/bin/env python3
"""Example external context adapter (command kind): echo ContextItems from a JSON file.

Copy this file into your repository and register it in `.adlc5/context/adapters.json`:
  {"name": "my-source", "kind": "command", "argv": ["python3", "scripts/context-adapters/echo_adapter.py",
   ".adlc5/context/my-items.json"], "scope": "my-source", "weight": 1.0, "enabled": true}

The assembler sends the query JSON on stdin and reads one ContextItem JSON object per stdout line. This adapter
prints only the items whose scope equals the adapter's scope (the query's `scope`), so it never leaks other scopes.
Each item needs a citation (`path` or `url`), and an `id` of "ci-" plus 10 hex digits: the first 10 hex digits of
sha1("<citation>:-"). `tokens` is bytes/4 of card plus text. Items that fail these checks are dropped and counted.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path


def main() -> int:
    query = json.loads(sys.stdin.read() or "{}")
    items = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("scope") != query.get("scope"):
            continue
        citation = item.get("path") or item.get("url") or ""
        item.setdefault("id", "ci-" + hashlib.sha1(f"{citation}:-".encode("utf-8")).hexdigest()[:10])
        print(json.dumps(item, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

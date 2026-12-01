#!/usr/bin/env python3
"""`adlc5 context learn`: run the learning loops (1 lesson confidence, 2 human feedback, 3 weights, 4 priors, 5 vocabulary)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import learning  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", default=".")
    p.add_argument("--loop", type=int, action="append", choices=sorted(learning.LOOPS), help="run only this loop (repeatable); default all")
    p.add_argument("--dry-run", action="store_true", help="report what would change and write nothing")
    p.add_argument("--import", dest="imports", action="append", default=[], metavar="PATH",
                   help="loop 2: human feedback JSONL ({kind: dismiss|human_edit|cited|agent_accept, path, ts, reason?}); medium tier at most")
    p.add_argument("--as-of", type=float, help="epoch seconds (default: now)")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    imports = [Path(i) for i in args.imports]
    if any(not i.is_file() for i in imports):
        print(json.dumps({"status": "error", "error": "import file not found"}))
        return 2
    print(json.dumps(learning.learn(ws, args.loop, args.dry_run, imports, args.as_of), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""`adlc5 context outcome record`: tell the loops what a merged diff touched, for a run made with `assemble --record-run`."""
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
    sub = p.add_subparsers(dest="action", required=True)
    r = sub.add_parser("record")
    r.add_argument("--workspace", default=".")
    r.add_argument("--run-id", required=True)
    r.add_argument("--diff-base", metavar="REF", help="paths touched = git diff REF...HEAD")
    r.add_argument("--path", action="append", default=[], help="a touched path (repeatable)")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    try:
        touched = list(args.path) + (learning.git_diff_paths(ws, args.diff_base) if args.diff_base else [])
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    if not touched:
        print(json.dumps({"status": "error", "error": "no touched paths: give --diff-base or --path"}))
        return 2
    out = learning.record_outcome(ws, args.run_id, touched)
    print(json.dumps(out, indent=2))
    return 0 if out.get("status") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())

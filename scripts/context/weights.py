#!/usr/bin/env python3
"""`adlc5 context weights show|rollback|pause|resume`: inspect, undo and switch off the learning loops."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from context import learning, profiles  # noqa: E402


def show(ws: Path) -> dict:
    cfg = learning.load_config(ws)
    idx = learning.load_index(ws)
    state = learning.load_state(ws, idx["current"])
    prev = learning.parent_of(idx, idx["current"]) if idx["current"] else None
    outcomes = learning._rows(ws / learning.OUTCOMES_REL)
    return {"status": "ok", "current": idx["current"] or "defaults", "previous": (prev or "defaults") if idx["current"] else None,
            "versions": idx["versions"], "max_step": cfg["max_step"], "holdout_percent": cfg["holdout_percent"],
            "paused_loops": [n for n in learning.LOOPS if learning.loop_paused(cfg, n)],
            "weights": {s: learning.effective_weights(cfg, s, (state.get("factors") or {}).get(s)) for s in profiles.STAGES},
            "factors": state.get("factors") or {}, "priors_tracked": len((state.get("priors") or {}).get("paths") or {}),
            "pinned_weights": cfg.get("pinned_weights") or {}, "comparison": learning.arm_stats(outcomes)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    for name in ("show", "rollback", "pause", "resume"):
        s = sub.add_parser(name)
        s.add_argument("--workspace", default=".")
        if name in ("pause", "resume"):
            s.add_argument("--loop", required=True, help="1-5 or all")
    args = p.parse_args(argv)
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        print(json.dumps({"status": "error", "error": "workspace not found"}))
        return 2
    if args.action == "show":
        out = show(ws)
    elif args.action == "rollback":
        out = learning.rollback(ws)
    else:
        try:
            loops = sorted(learning.LOOPS) if args.loop == "all" else [int(args.loop)]
            if any(n not in learning.LOOPS for n in loops):
                raise ValueError
        except ValueError:
            print(json.dumps({"status": "error", "error": "--loop must be 1-5 or all"}))
            return 2
        out = learning.set_paused(ws, loops, args.action == "pause")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())

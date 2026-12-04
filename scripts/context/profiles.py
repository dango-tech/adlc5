"""Stage context profiles from core/personas.yaml (`context_profiles`)."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib import simple_yaml  # noqa: E402

STAGES = ("specify", "plan", "tasks", "implement", "verify", "pr-review")
SOURCES = ("constitution", "feature", "spec", "adr", "wiki", "docs", "doc", "code", "test", "lessons", "cochange", "cards")
ADAPTER_SCOPE = re.compile(r"[a-z][a-z0-9-]{0,39}")  # an external adapter's scope also names its profile source
CORPUS_SOURCES = SOURCES[:9]
# Phase 1 memory sources: lesson cards, co-change expansion, cached librarian cards.
MEMORY = ["lessons", "cochange", "cards"]
STAGE_PERSONA = {"specify": "analyst", "plan": "architect", "tasks": "analyst",
                 "implement": "coder", "verify": "tester", "pr-review": "tester"}
_ALL = list(CORPUS_SOURCES)
DEFAULTS: dict[str, dict[str, Any]] = {
    "specify": {"sources": ["constitution", "feature", "spec", "adr", "wiki", "docs", "doc", "linear"], "k": 8, "budget_tokens": 4000},
    "plan": {"sources": _ALL + ["linear"] + MEMORY, "k": 14, "budget_tokens": 6000},
    "tasks": {"sources": _ALL, "k": 8, "budget_tokens": 3000},
    "implement": {"sources": _ALL + MEMORY, "k": 14, "budget_tokens": 8000},
    "verify": {"sources": _ALL + MEMORY, "k": 10, "budget_tokens": 4000},
    "pr-review": {"sources": _ALL + MEMORY, "k": 10, "budget_tokens": 4000},
}


def load_registry(path: Path | None = None) -> dict[str, Any]:
    path = path or ROOT / "core" / "personas.yaml"
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        loaded = yaml.safe_load(text)
    except Exception:
        try:
            loaded = simple_yaml.parse(text)
        except Exception:
            loaded = {}
    return loaded if isinstance(loaded, dict) else {}


def resolve_profile(stage: str, step: str | None = None, registry: dict[str, Any] | None = None) -> dict[str, Any]:
    if stage not in DEFAULTS:
        raise ValueError(f"unknown stage: {stage} (expected one of {', '.join(STAGES)})")
    registry = registry if registry is not None else load_registry()
    configured = registry.get("context_profiles") or {}
    profile = dict(DEFAULTS[stage])
    for key in (stage, step):
        block = configured.get(key) if key and isinstance(configured, dict) else None
        if isinstance(block, dict):
            profile.update({k: v for k, v in block.items() if k in ("sources", "k", "budget_tokens")})
    profile["sources"] = [s for s in profile["sources"] if s in SOURCES or ADAPTER_SCOPE.fullmatch(str(s))]
    profile["k"] = max(1, int(profile["k"]))
    profile["budget_tokens"] = max(1, int(profile["budget_tokens"]))
    return profile


def persona_for(stage: str, step: str | None = None, registry: dict[str, Any] | None = None) -> str:
    registry = registry if registry is not None else load_registry()
    if step:
        mapped = (registry.get("step_persona") or {}).get(step)
        if mapped:
            return str(mapped)
    return STAGE_PERSONA[stage]

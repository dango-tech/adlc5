"""External context adapters: ContextItem records from a consumer's JSONL file or a local command (no network)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.state_v2 import validate_against_schema  # noqa: E402
from context.items import estimate_tokens  # noqa: E402

CONFIG_REL = Path(".adlc5") / "context" / "adapters.json"
SCHEMA_PATH = ROOT / "core" / "context-item.schema.json"
KINDS = ("jsonl", "command")
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
DEFAULT_TIMEOUT = 10.0
MAX_TIMEOUT = 60.0
MAX_WEIGHT = 2.0
MAX_RECORDS = 2000
MAX_BYTES = 5_000_000
QUERY_TASK_CHARS = 2000
QUERY_PATHS = 50
SOURCE = "adapter"
LINEAR_SCRIPT = ROOT / "scripts" / "context" / "adapters" / "linear.py"
_SCHEMA: dict[str, Any] | None = None


def _schema() -> dict[str, Any]:
    global _SCHEMA
    if _SCHEMA is None:
        _SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return _SCHEMA


def _normalize(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """One adapters.json entry -> a checked adapter, or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "entry is not an object"
    name, kind, scope = raw.get("name"), raw.get("kind"), raw.get("scope")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return None, "name must be kebab-case"
    if kind not in KINDS:
        return None, f"kind must be one of {', '.join(KINDS)}"
    if not isinstance(scope, str) or not NAME.fullmatch(scope):
        return None, "scope must be kebab-case"
    weight = raw.get("weight", 1.0)
    if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 < weight <= MAX_WEIGHT:
        return None, f"weight must be a number in (0, {MAX_WEIGHT}]"
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        return None, "enabled must be true or false"
    timeout = raw.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_TIMEOUT:
        return None, f"timeout must be seconds in (0, {MAX_TIMEOUT:g}]"
    adapter: dict[str, Any] = {"name": name, "kind": kind, "scope": scope, "weight": float(weight),
                               "enabled": enabled, "timeout": float(timeout)}
    if kind == "jsonl":
        if not isinstance(raw.get("path"), str) or not raw["path"]:
            return None, "jsonl adapters need a path"
        adapter["path"] = raw["path"]
    else:
        argv = raw.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            return None, "command adapters need a non-empty argv list of strings (no shell)"
        adapter["argv"] = list(argv)
    return adapter, None


def load_config(workspace: Path, linear_export: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Adapters from `.adlc5/context/adapters.json` (a JSON list). `linear_export` adds the built-in Linear adapter
    for this call; it replaces any `linear` entry in the file. Bad entries are skipped with a warning."""
    warnings: list[str] = []
    adapters: list[dict[str, Any]] = []
    path = workspace / CONFIG_REL
    if path.is_file() and not path.is_symlink():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            loaded = None
            warnings.append(f"adapters.json unreadable: {exc.__class__.__name__}")
        if loaded is not None and not isinstance(loaded, list):
            warnings.append("adapters.json must be a JSON list")
        for raw in (loaded if isinstance(loaded, list) else []):
            adapter, problem = _normalize(raw)
            name = (raw or {}).get("name") if isinstance(raw, dict) else None
            if problem:
                warnings.append(f"adapter {name!r} skipped: {problem}")
            elif any(a["name"] == adapter["name"] for a in adapters):
                warnings.append(f"adapter {adapter['name']!r} skipped: duplicate name")
            else:
                adapters.append(adapter)
    if linear_export:
        adapters = [a for a in adapters if a["name"] != "linear"]
        adapters.append({"name": "linear", "kind": "command", "scope": "linear", "weight": 1.0, "enabled": True,
                         "timeout": DEFAULT_TIMEOUT,
                         "argv": [sys.executable, str(LINEAR_SCRIPT), "--export", str(Path(linear_export).resolve())]})
    return adapters, warnings


def _resolve(workspace: Path, rel: str) -> Path | None:
    target = Path(rel) if Path(rel).is_absolute() else workspace / rel
    return target if target.is_file() and not target.is_symlink() else None


def _lines(text: str, report: dict[str, Any]) -> list[str]:
    lines = text.splitlines()
    if len(lines) > MAX_RECORDS:
        report["truncated"] = True
    return lines[:MAX_RECORDS]


def _read_jsonl(workspace: Path, adapter: dict[str, Any], report: dict[str, Any]) -> list[str]:
    target = _resolve(workspace, adapter["path"])
    if target is None:
        report["error"] = "file-missing"
        return []
    if target.stat().st_size > MAX_BYTES:
        report["error"] = "file-too-large"
        return []
    return _lines(target.read_text(encoding="utf-8", errors="replace"), report)


def _run_command(workspace: Path, adapter: dict[str, Any], query: dict[str, Any], report: dict[str, Any]) -> list[str]:
    try:
        proc = subprocess.run(adapter["argv"], input=json.dumps(query, sort_keys=True), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=workspace, timeout=adapter["timeout"],
                              shell=False, check=False)
    except subprocess.TimeoutExpired:
        report["error"] = "timeout"
        return []
    except OSError:
        report["error"] = "exec-failed"
        return []
    if proc.returncode != 0:
        report["error"] = f"exit-{proc.returncode}"
        return []
    if len(proc.stdout) > MAX_BYTES:
        report["error"] = "output-too-large"
        return []
    return _lines(proc.stdout, report)


def _citation(rec: dict[str, Any]) -> str | None:
    return rec.get("path") or rec.get("url")


def collect(workspace: Path, stage_sources: list[str], query: dict[str, Any], scope: Any,
            adapters: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Candidates from the enabled adapters whose scope the stage profile names, plus one report per adapter.
    `scope` is the assembler's ScopeFilter; adapter paths pass through its external check."""
    cands: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    for adapter in adapters:
        if not adapter["enabled"] or adapter["scope"] not in stage_sources:
            continue
        report: dict[str, Any] = {"name": adapter["name"], "kind": adapter["kind"], "scope": adapter["scope"],
                                  "read": 0, "used": 0, "dropped": {}}
        reports.append(report)
        if adapter["kind"] == "jsonl":
            lines = _read_jsonl(workspace, adapter, report)
        else:
            lines = _run_command(workspace, adapter, {**query, "adapter": adapter["name"], "scope": adapter["scope"]}, report)
        seen: set[str] = set()

        def drop(reason: str) -> None:
            report["dropped"][reason] = report["dropped"].get(reason, 0) + 1

        for raw in lines:
            if not raw.strip():
                continue
            report["read"] += 1
            try:
                rec = json.loads(raw)
            except ValueError:
                drop("invalid-json")
                continue
            if not isinstance(rec, dict):
                drop("invalid-item")
                continue
            if not _citation(rec):
                drop("no-citation")
                continue
            rec = {k: v for k, v in rec.items() if k != "required"}  # adapters cannot force a required item
            if validate_against_schema(rec, _schema()):
                drop("invalid-item")
                continue
            if rec["scope"] != adapter["scope"]:
                drop("out-of-scope")
                continue
            if "path" in rec:
                why = scope.external_reason(rec["path"])
                if why:
                    drop(why)
                    continue
            if rec["id"] in seen:
                drop("duplicate")
                continue
            seen.add(rec["id"])
            cands.append({"kind": "adapter", "rel": _citation(rec), "source": SOURCE, "record": rec,
                          "adapter": adapter["name"], "weight": adapter["weight"],
                          "index_text": f"{rec['title']} {rec['title']} {rec.get('text') or rec['card']}"})
    return cands, reports


def to_item(cand: dict[str, Any], compact: bool = False) -> dict[str, Any]:
    """Output ContextItem for an adapter candidate: the record's citation and card, tokens and score recomputed here."""
    rec = cand["record"]
    text = None if compact else rec.get("text")
    item: dict[str, Any] = {"id": rec["id"], "source": SOURCE, "title": rec["title"], "card": rec["card"],
                            "tokens": estimate_tokens(rec["card"] + (text or "")),
                            "score": round(min(1.0, cand["score"]), 4), "scope": rec["scope"],
                            "why": cand["why"], "adapter": cand["adapter"]}
    for key in ("path", "url", "lines"):
        if key in rec:
            item[key] = rec[key]
    if text:
        item["text"] = text
    return item

"""Workspace corpus: markdown/YAML chunks, plus code/test cards from repository intelligence."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DOC_SUFFIXES = {".md", ".yaml", ".yml"}
SKIP_PARTS = {".git", ".agent-cache", ".adlc5", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
              "coverage", "vendor", "target", "_archive"}
SECRET_NAMES = {".env", ".npmrc", ".pypirc", "credentials", "credentials.json", "secrets.json"}
SECRET_STEMS = {"credential", "credentials", "secret", "secrets"}
SECRET_SUFFIXES = {".key", ".p12", ".pfx", ".pem"}
MAX_FILE_BYTES = 200_000
CHUNK_LINES = 40
CHUNK_CHARS = 1200
_HEADING = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")


def is_secret(rel: str) -> bool:
    p = Path(rel)
    return (p.name in SECRET_NAMES or p.name.startswith(".env.") or p.stem.lower() in SECRET_STEMS
            or p.suffix.lower() in SECRET_SUFFIXES)


def classify(rel: str, feature: str | None) -> str:
    parts = rel.split("/")
    if feature and rel.startswith(f".adlc5/{feature}/"):
        return "feature"
    if rel in ("AGENTS.md", "CLAUDE.md") or parts[0] == ".agents":
        return "constitution"
    if "adr" in parts[:-1] and parts[0] in ("docs", "doc", "wiki"):
        return "adr"
    if parts[0] == "wiki":
        return "wiki"
    if parts[0] in ("spec", "specs") or "specs" in parts[:-1]:
        return "spec"
    if parts[0] in ("docs", "doc"):
        return "docs"
    return "doc"


def safe_file(workspace: Path, rel: str) -> bool:
    """True when `rel` is a regular, non-symlink file whose real path stays inside the workspace."""
    path = workspace / rel
    if path.is_symlink() or not path.is_file():
        return False
    try:
        path.resolve().relative_to(workspace.resolve())
    except ValueError:
        return False
    return True


def _git_files(workspace: Path) -> list[str]:
    if not (workspace / ".git").exists():
        return []
    proc = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                          cwd=workspace, capture_output=True, text=True, check=False)
    return [p for p in proc.stdout.split("\0") if p] if proc.returncode == 0 else []


def _walk(workspace: Path, base: str) -> list[str]:
    root = workspace / base
    if not root.is_dir() or root.is_symlink():
        return []
    return [p.relative_to(workspace).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink()]


def list_workspace_files(workspace: Path, feature: str | None) -> list[str]:
    """Candidate paths (relative, posix). Feature artifacts and `.agents/` are walked even when gitignored."""
    files = _git_files(workspace)
    if not files:
        files = [p.relative_to(workspace).as_posix() for p in workspace.rglob("*")
                 if not any(part in SKIP_PARTS for part in p.relative_to(workspace).parts[:-1]) and (p.is_file() or p.is_symlink())]
    extra = _walk(workspace, ".agents")
    if feature:
        extra += _walk(workspace, f".adlc5/{feature}")
    return sorted(set(files) | set(extra))


def doc_paths(workspace: Path, feature: str | None, files: list[str]) -> list[tuple[str, str]]:
    prefix = f".adlc5/{feature}/" if feature else None
    selected = []
    for rel in files:
        parts = rel.split("/")
        in_feature = bool(prefix and rel.startswith(prefix))
        if any(part in SKIP_PARTS for part in parts[:-1]) and not in_feature:
            continue
        if in_feature and "context-packs" in parts:
            continue
        if parts[0] == ".agents" and len(parts) > 1 and parts[1] == "skills":
            continue
        if Path(rel).suffix.lower() not in DOC_SUFFIXES or is_secret(rel):
            continue
        selected.append((rel, classify(rel, feature)))
    return sorted(selected)


def read_text(workspace: Path, rel: str) -> str | None:
    if not safe_file(workspace, rel):
        return None
    path = workspace / rel
    if path.stat().st_size > MAX_FILE_BYTES:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def chunk_text(rel: str, text: str) -> list[dict[str, Any]]:
    """Split into heading sections (markdown) or fixed windows (YAML); line numbers are 1-based inclusive."""
    lines = text.splitlines()
    if not lines:
        return []
    bounds: list[tuple[int, str]] = []
    if rel.lower().endswith(".md"):
        in_fence = False
        for idx, line in enumerate(lines):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
            m = None if in_fence else _HEADING.match(line)
            if m:
                bounds.append((idx, m.group(2)))
    stem = Path(rel).name
    if not bounds or bounds[0][0] > 0:
        bounds.insert(0, (0, stem))
    out = []
    for n, (start, title) in enumerate(bounds):
        end = bounds[n + 1][0] if n + 1 < len(bounds) else len(lines)
        for sub in range(start, end, CHUNK_LINES):
            stop = min(end, sub + CHUNK_LINES)
            body = "\n".join(lines[sub:stop])
            if body.strip():
                out.append({"title": title, "start": sub + 1, "end": stop, "body": body})
    return out


def clip_chunk(chunk: dict[str, Any]) -> tuple[str, int]:
    """Clip chunk text to CHUNK_CHARS on a line boundary; returns (text, last_line_included)."""
    kept, size, last = [], 0, chunk["start"] - 1
    for offset, line in enumerate(chunk["body"].splitlines()):
        if kept and size + len(line) + 1 > CHUNK_CHARS:
            break
        kept.append(line)
        size += len(line) + 1
        last = chunk["start"] + offset
    return "\n".join(kept), last


def first_detail(body: str, title: str) -> str:
    for line in body.splitlines():
        s = line.strip().lstrip("#-*> ").strip()
        if s and s != title and not s.startswith("```") and not s.startswith("---"):
            return s
    return ""


def path_terms(rel: str) -> str:
    p = Path(rel)
    return " ".join([rel.replace("/", " "), p.stem, p.stem])


def load_code_index(workspace: Path) -> dict[str, Any]:
    """Return {files, symbols, edges (imports), calls, tests_by_source}. Uses `.agent-cache/` when present, else builds in memory."""
    cache = workspace / ".agent-cache"
    try:
        if (cache / "manifest.json").is_file() and not cache.is_symlink():
            load = lambda name: json.loads((cache / name).read_text(encoding="utf-8"))  # noqa: E731
            arts = {n: load(n) for n in ("module-map.json", "symbols.json", "dependency-graph.json", "test-map.json")}
        else:
            spec = importlib.util.spec_from_file_location("adlc5_repository_context", ROOT / "scripts" / "repository-context.py")
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            _, arts = mod.build_index(workspace, write=False)
    except Exception:
        return {"files": [], "symbols": {}, "edges": [], "calls": [], "tests_by_source": {}, "tests": []}
    files = [{"path": f["path"], "kind": f.get("kind", "source")} for m in arts["module-map.json"]["modules"] for f in m["files"]]
    symbols: dict[str, list[str]] = {}
    defaults: dict[str, str] = {}  # file -> name of its `export default` symbol (JS/TS)
    for s in arts["symbols.json"]["symbols"]:
        symbols.setdefault(s["file"], []).append(s["name"])
        if s.get("default"):
            defaults[s["file"]] = s["name"]
    all_edges = arts["dependency-graph.json"]["edges"]
    # `edges` stays import-only (the ranking graph walk reads it); typed call edges are exposed separately.
    return {"files": files, "symbols": symbols, "edges": [e for e in all_edges if e.get("type", "import") == "import"],
            "calls": [e for e in all_edges if e.get("type") == "call"],
            "defaults": defaults, "tests_by_source": arts["test-map.json"]["by_source"], "tests": arts["test-map.json"]["tests"]}


def import_resolver(known: set[str]):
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
            # Python: one dot = the source's package, each extra dot = one parent up.
            for _ in range(len(target) - len(stripped) - 1):
                base = base.parent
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


_PATH_MENTION = re.compile(r"[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)+|[A-Za-z0-9_\-]+\.[A-Za-z]{1,5}")


def mentioned_paths(text: str, known: set[str]) -> list[str]:
    """Exact repo paths named in free text; bare file names count only when unambiguous."""
    by_name: dict[str, list[str]] = {}
    for rel in known:
        by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
    found: list[str] = []
    for token in _PATH_MENTION.findall(text):
        token = token.strip(".")
        if token in known:
            found.append(token)
        elif "/" not in token and len(by_name.get(token, ())) == 1:
            found.append(by_name[token][0])
    return sorted(set(found))

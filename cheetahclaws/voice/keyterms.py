"""Project/user vocabulary hints, with opt-in coding context for STT."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

# ── Global coding keyterms ────────────────────────────────────────────────
# Terms that speech engines consistently mishear during coding dictation.
# Exclude anything trivially recognised (e.g. "file", "code") — only add
# terms where phonetic ambiguity is high.

GLOBAL_KEYTERMS: list[str] = [
    # Tools and protocols
    "MCP",
    "grep",
    "regex",
    "regex pattern",
    "ripgrep",
    "localhost",
    "codebase",
    "webhook",
    "OAuth",
    "gRPC",
    "JSON",
    "YAML",
    "dotfiles",
    "symlink",
    "subprocess",
    "subagent",
    "worktree",
    # Languages / runtimes
    "TypeScript",
    "JavaScript",
    "Python",
    "Rust",
    "Golang",
    "Dockerfile",
    "bash",
    # Common coding words with phonetic twins
    "pytest",
    "linter",
    "formatter",
    "middleware",
    "endpoint",
    "namespace",
    "async",
    "await",
    "refactor",
    "deprecate",
    "serialize",
    "deserialize",
    "Pydantic",
    "FastAPI",
    "SQLAlchemy",
]

MAX_KEYTERMS = 50


# ── Helpers ───────────────────────────────────────────────────────────────

def split_identifier(name: str) -> list[str]:
    """Split camelCase / PascalCase / kebab-case / snake_case into words.

    Fragments ≤ 2 chars or > 20 chars are discarded.

    Examples:
        "cheetahclaws" → ["nano", "claude", "code"]
        "MyWebhookHandler" → ["My", "Webhook", "Handler"]
    """
    # camelCase / PascalCase
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    parts = re.split(r"[-_./\s]+", spaced)
    return [p.strip() for p in parts if 3 <= len(p.strip()) <= 20]


def _git_branch() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=3,
        )
        branch = result.stdout.strip()
        return branch if branch and branch != "HEAD" else None
    except Exception:
        return None


def _project_root() -> Path | None:
    """Find the git root or fall back to cwd."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=3,
        )
        root = result.stdout.strip()
        if root:
            return Path(root)
    except Exception:
        pass
    return Path.cwd()


def _recent_py_files(root: Path, limit: int = 20) -> list[Path]:
    """Return the most-recently modified Python/TS/JS files in the repo."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            capture_output=True, text=True, timeout=5, cwd=str(root),
        )
        files = [
            root / f for f in result.stdout.splitlines()
            if f.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"))
        ]
        # Sort by mtime descending
        files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        return files[:limit]
    except Exception:
        return []


# ── Public API ────────────────────────────────────────────────────────────

def _unique_keyterms(terms) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for term in terms:
        term = term.strip()
        if not term or term.startswith("#") or term in seen:
            continue
        seen.add(term)
        result.append(term)
        if len(result) >= MAX_KEYTERMS:
            break
    return result


def _configured_keyterms() -> list[str] | None:
    paths = (
        Path.cwd() / ".cheetahclaws" / "voice_keyterms.txt",
        Path.home() / ".cheetahclaws" / "voice_keyterms.txt",
    )
    for path in paths:
        if not path.is_file():
            continue
        try:
            return _unique_keyterms(path.read_text(encoding="utf-8-sig").splitlines())
        except (OSError, UnicodeError) as exc:
            from cheetahclaws import logging_utils
            logging_utils.warn("voice_keyterms_read_failed", path=str(path), error=str(exc))
            return []
    return None


def get_voice_keyterms(recent_files: list[str] | None = None, *, config: dict | None = None) -> list[str]:
    """Read project/user vocabulary, or explicitly opt into coding context."""
    configured = _configured_keyterms()
    if configured is not None:
        return configured
    if (config or {}).get("voice_coding_keyterms") is not True:
        return []
    terms: list[str] = list(GLOBAL_KEYTERMS)
    root = _project_root()
    if root and root.name:
        name = root.name
        if 2 < len(name) <= 50:
            terms.append(name)
        terms.extend(split_identifier(name))
    branch = _git_branch()
    if branch:
        terms.extend(split_identifier(branch))
    files = [Path(path) for path in (recent_files or [])] + _recent_py_files(root or Path.cwd())
    for path in files:
        if len(terms) >= MAX_KEYTERMS:
            break
        if path.stem:
            terms.extend(split_identifier(path.stem))
    return _unique_keyterms(terms)

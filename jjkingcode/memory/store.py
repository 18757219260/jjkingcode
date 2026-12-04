"""File-based memory storage with user-level and project-level scopes.

Storage layout:
  user scope    : ~/.jjkingcode/memory/<slug>.md
  project scope : .jjkingcode/memory/<slug>.md  (relative to cwd)

MEMORY.md in each directory is the index file — rebuilt automatically after
every save/delete. It is loaded into the system prompt to give Claude an
overview of available memories.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


def _atomic_write_text(
    path: Path,
    content: str,
    *,
    preserve_mtime: tuple[int, int] | None = None,
) -> None:
    """Write UTF-8 text via temp file + fsync + os.replace so partial writes never corrupt state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    try:
        existing_mode = path.stat().st_mode & 0o777
    except OSError:
        existing_mode = None

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        if preserve_mtime is not None:
            os.utime(tmp_path, ns=preserve_mtime)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


# ── Paths ──────────────────────────────────────────────────────────────────

def get_user_memory_root() -> Path:
    """Return the base user memory directory, configurable via JJKINGCODE_MEMORY_DIR."""
    import os
    custom = os.environ.get("JJKINGCODE_MEMORY_DIR")
    if custom and custom.strip():
        return Path(custom.strip()).expanduser()
    return Path.home() / ".jjkingcode" / "memory"


USER_MEMORY_DIR = get_user_memory_root()
INDEX_FILENAME = "MEMORY.md"

# Maximum lines/bytes for the index file (mirrors Claude Code limits)
MAX_INDEX_LINES = 200
MAX_INDEX_BYTES = 25_000


def get_project_memory_dir(config: dict | None = None) -> Path:
    """Return the project-local memory directory (relative to _worktree_cwd, _project_root, or cwd)."""
    if config:
        project_root = config.get("_worktree_cwd") or config.get("_project_root")
        if project_root:
            return Path(project_root) / ".jjkingcode" / "memory"
    return Path.cwd() / ".jjkingcode" / "memory"


def get_memory_dir(
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> Path:
    """Return the memory directory for the given scope.

    Args:
        scope: "user" (~/.jjkingcode/memory in local single-user mode, or user-isolated) or
               "project" (.jjkingcode/memory relative to project root)
        user_id: Optional user identifier for multi-user isolation.
        config: Optional session config dict containing user_id, memory_dir, or _worktree_cwd.
    """
    if config and config.get("memory_dir"):
        base = Path(config["memory_dir"])
        if scope == "user" and user_id:
            return base / "users" / str(user_id).strip()
        return base

    if scope == "project":
        return get_project_memory_dir(config=config)

    root = get_user_memory_root()
    if config and (config.get("_single_user_local") or (
        config.get("_command_surface") == "web" and user_id in (None, "", 1, "1", "local")
    )):
        return root

    uid = user_id
    if uid is None and config:
        if config.get("_command_surface") == "web":
            return root
        uid = (
            config.get("_authenticated_user_id")
            or config.get("user_id")
            or config.get("openid")
        )

    if uid is not None and str(uid).strip():
        return root / "users" / str(uid).strip()

    return root


# ── Data model ─────────────────────────────────────────────────────────────



@dataclass
class MemoryEntry:
    """A single memory entry loaded from a .md file.

    Attributes:
        name:           human-readable name (also the display title in the index)
        description:    short one-line description (used for relevance decisions)
        type:           "user" | "feedback" | "project" | "reference" | "reflexion" | arbitrary domain type
        content:        body text of the memory
        file_path:      absolute path to the .md file on disk
        created:        date string, e.g. "2026-04-02"
        scope:          "user" | "project" — which directory this was loaded from
        confidence:     0.0–1.0 reliability score (default 1.0 = explicit user statement)
        source:         origin: "user" | "model" | "tool" | "consolidator"
        last_used_at:   ISO date of last *retrieval* (updated on MemorySearch hits;
                        utility/analytics signal only — does NOT affect staleness)
        last_verified:  ISO date the memory's claim was last *re-checked* against the
                        live environment. Anchors the staleness clock. Defaults to
                        `created` at save time; refreshed only via mark_verified().
        conflict_group: tag linking related/conflicting memories (e.g. "writing_style")
        extra:          arbitrary domain metadata (e.g. crop, season, plot_id) preserved across rewrites
    """
    name: str
    description: str
    type: str
    content: str
    file_path: str = ""
    created: str = ""
    scope: str = "user"
    confidence: float = 1.0
    source: str = "user"
    last_used_at: str = ""
    last_verified: str = ""
    conflict_group: str = ""
    extra: dict = field(default_factory=dict)


# ── Helpers ────────────────────────────────────────────────────────────────

def _slugify(name: str) -> str:
    """Convert name to a filesystem-safe slug (max 60 chars), allowing unicode, hyphens, and underscores."""
    s = name.lower().strip().replace(" ", "_")
    s = re.sub(r"[^\w\-]", "", s).strip("_-")
    if not s:
        import hashlib
        s = "mem_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:10]
    return s[:60]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Parse ---\\nkey: value\\n---\\nbody format.

    Returns:
        (meta_dict, body_str)
    """
    from jjkingcode.common.frontmatter import parse_frontmatter as _parse_fm
    return _parse_fm(text)


_PREFERRED_FRONTMATTER_ORDER = (
    "name",
    "description",
    "type",
    "created",
    "last_verified",
    "confidence",
    "source",
    "last_used_at",
    "conflict_group",
)


def _safe_float(val, default: float = 1.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _format_fm_scalar(val) -> str:
    s = str(val)
    if any(ch in s for ch in ("\n", "\r", ":", "#", '"', "'")) or s != s.strip():
        return json.dumps(s, ensure_ascii=False)
    return s


def _resolve_memory_path(mem_dir: Path, name: str, *, for_write: bool = False) -> Path | None:
    """Resolve storage path for a memory name without overwriting slug collisions."""
    slug = _slugify(name)
    primary = mem_dir / f"{slug}.md"
    alt = mem_dir / f"{slug}_{hashlib.md5(name.encode('utf-8')).hexdigest()[:8]}.md"

    def _matches_name(path: Path) -> bool:
        try:
            meta, _ = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return False
        return str(meta.get("name", path.stem)) == name

    if primary.exists():
        if _matches_name(primary):
            return primary
        if for_write or alt.exists():
            return alt
        return None
    if alt.exists() and _matches_name(alt):
        return alt
    return primary if for_write else None


def format_frontmatter(meta: dict, body: str = "") -> str:
    """Render metadata dict and body into markdown with standard YAML frontmatter, preserving custom keys."""
    lines = ["---"]
    written = set()
    for k in _PREFERRED_FRONTMATTER_ORDER:
        if k in meta:
            v = meta[k]
            written.add(k)
            if v is not None and str(v) != "":
                if k == "confidence":
                    try:
                        fval = float(v)
                        if fval != 1.0:
                            lines.append(f"confidence: {fval:.2f}")
                    except (ValueError, TypeError):
                        lines.append(f"confidence: {_format_fm_scalar(v)}")
                elif k == "source" and str(v) == "user":
                    continue
                else:
                    lines.append(f"{k}: {_format_fm_scalar(v)}")

    # Preserve domain metadata without dropping keys
    for k, v in meta.items():
        if k not in written and v is not None and str(v) != "":
            lines.append(f"{k}: {_format_fm_scalar(v)}")

    lines.append("---")
    if body:
        lines.append(body)
    res = "\n".join(lines)
    return res if res.endswith("\n") else res + "\n"


def _format_entry_md(entry: MemoryEntry) -> str:
    """Render a MemoryEntry as a markdown file with YAML frontmatter."""
    lv = entry.last_verified or entry.created
    meta = {
        "name": entry.name,
        "description": entry.description,
        "type": entry.type,
        "created": entry.created,
        "last_verified": lv,
        "confidence": entry.confidence,
        "source": entry.source,
        "last_used_at": entry.last_used_at,
        "conflict_group": entry.conflict_group,
    }
    if entry.extra:
        meta.update(entry.extra)
    return format_frontmatter(meta, entry.content)


# ── Core storage operations ────────────────────────────────────────────────

def save_memory(
    entry: MemoryEntry,
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> None:
    """Write/update a memory file and rebuild the index for that scope.

    If a memory with the same name (slug) already exists, it is overwritten.

    Args:
        entry: MemoryEntry to persist
        scope: "user" or "project"
        user_id: Optional user identifier for multi-user isolation
        config: Optional session config dict
    """
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    mem_dir.mkdir(parents=True, exist_ok=True)
    fp = _resolve_memory_path(mem_dir, entry.name, for_write=True)
    assert fp is not None
    _atomic_write_text(fp, _format_entry_md(entry))
    entry.file_path = str(fp)
    entry.scope = scope
    _rewrite_index(scope, user_id=user_id, config=config)


def delete_memory(
    name: str,
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> None:
    """Remove the memory file matching name and rebuild the index.

    No error if not found.
    """
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    fp = _resolve_memory_path(mem_dir, name, for_write=False)
    if fp is not None and fp.exists():
        fp.unlink()
    _rewrite_index(scope, user_id=user_id, config=config)


def load_entries(
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> list[MemoryEntry]:
    """Scan all .md files (except MEMORY.md) in a scope and return entries.

    Returns:
        List of MemoryEntry sorted alphabetically by name.
    """
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    if not mem_dir.exists():
        return []
    entries: list[MemoryEntry] = []
    for fp in sorted(mem_dir.glob("*.md")):
        if fp.name == INDEX_FILENAME:
            continue
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        meta, body = parse_frontmatter(text)
        known = {
            "name",
            "description",
            "type",
            "created",
            "last_verified",
            "confidence",
            "source",
            "last_used_at",
            "conflict_group",
        }
        extra = {k: v for k, v in meta.items() if k not in known}
        entries.append(MemoryEntry(
            name=meta.get("name", fp.stem),
            description=meta.get("description", ""),
            type=meta.get("type", "user"),
            content=body,
            file_path=str(fp),
            created=meta.get("created", ""),
            scope=scope,
            confidence=_safe_float(meta.get("confidence", 1.0)),
            source=meta.get("source", "user"),
            last_used_at=meta.get("last_used_at", ""),
            last_verified=meta.get("last_verified", "") or meta.get("created", ""),
            conflict_group=meta.get("conflict_group", ""),
            extra=extra,
        ))
    return entries


def load_index(
    scope: str = "all",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> list[MemoryEntry]:
    """Load memory entries from one or both scopes.

    Args:
        scope: "user", "project", or "all" (both combined)
        user_id: Optional user identifier
        config: Optional session config dict

    Returns:
        List of MemoryEntry (user entries first, then project).
    """
    if scope == "all":
        return load_entries("user", user_id=user_id, config=config) + load_entries(
            "project", user_id=user_id, config=config
        )
    return load_entries(scope, user_id=user_id, config=config)


def search_memory(
    query: str,
    scope: str = "all",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> list[MemoryEntry]:
    """Search memory entries by keyword.

    Supports exact substring and flexible space-separated term matching.
    Entries are ranked by term match count and confidence.
    """
    raw_q = query.strip().lower()
    if not raw_q:
        return []
    terms = [t for t in re.split(r"[\s,;，；]+", raw_q) if t]

    results: list[tuple[int, float, MemoryEntry]] = []
    for entry in load_index(scope, user_id=user_id, config=config):
        extra_text = " ".join(f"{k}:{v}" for k, v in entry.extra.items())
        haystack = f"{entry.name} {entry.description} {entry.content} {extra_text}".lower()

        # Exact match bonus
        exact_hit = 2 if raw_q in haystack else 0
        # Term hits
        term_hits = sum(1 for t in terms if t in haystack)

        score = exact_hit + term_hits
        if score > 0:
            results.append((score, entry.confidence, entry))

    results.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in results]


def _rewrite_index(
    scope: str,
    user_id: str | int | None = None,
    config: dict | None = None,
) -> None:
    """Rebuild MEMORY.md for the given scope from all .md files in that dir."""
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    if not mem_dir.exists():
        return
    index_path = mem_dir / INDEX_FILENAME
    entries = load_entries(scope, user_id=user_id, config=config)
    lines = [
        f"- [{e.name}]({Path(e.file_path).name}) — {e.description}"
        for e in entries
    ]
    _atomic_write_text(index_path, "\n".join(lines) + ("\n" if lines else ""))


def get_index_content(
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> str:
    """Return raw MEMORY.md content for the given scope, or '' if absent."""
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    index_path = mem_dir / INDEX_FILENAME
    if not index_path.exists():
        return ""
    return index_path.read_text(encoding="utf-8", errors="replace").strip()


def check_conflict(
    entry: "MemoryEntry",
    scope: str = "user",
    user_id: str | int | None = None,
    config: dict | None = None,
) -> dict | None:
    """Check whether a same-named memory already exists with different content.

    Returns a dict with the existing memory's key fields if a conflict is found,
    or None if no existing file or if the content is identical.
    """
    mem_dir = get_memory_dir(scope, user_id=user_id, config=config)
    fp = _resolve_memory_path(mem_dir, entry.name, for_write=False)
    if fp is None or not fp.exists():
        return None
    try:
        meta, existing_content = parse_frontmatter(
            fp.read_text(encoding="utf-8", errors="replace")
        )
    except Exception:
        return None
    if existing_content.strip() == entry.content.strip():
        return None
    return {
        "existing_content": existing_content.strip(),
        "existing_confidence": _safe_float(meta.get("confidence", 1.0)),
        "existing_created": meta.get("created", ""),
        "existing_source": meta.get("source", "user"),
    }


def touch_last_used(file_path: str) -> None:
    """Update the last_used_at frontmatter field of a memory file to today.

    Called by MemorySearch when a memory is returned, so retrieval/utility
    tracking stays current. Silent on any error.

    Importantly, this is a *read*-side bookkeeping write: it must NOT make the
    memory look freshly verified. We therefore (a) never touch last_verified,
    and (b) restore the file's original mtime after rewriting, so any legacy
    mtime-based staleness consumer is not reset merely because the memory was
    retrieved. Staleness is anchored to last_verified (see mark_verified).
    """
    from datetime import date
    fp = Path(file_path)
    if not fp.exists():
        return
    try:
        st = fp.stat()  # capture original (a,m)time before the bookkeeping write
        text = fp.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(text)
        today = date.today().isoformat()
        if meta.get("last_used_at") == today:
            return  # already up to date, skip the write
        meta["last_used_at"] = today
        # Rebuild frontmatter with unified helper
        new_text = format_frontmatter(meta, body)
        # A read must not look like a write: restore the original mtime.
        _atomic_write_text(fp, new_text, preserve_mtime=(st.st_atime_ns, st.st_mtime_ns))
    except Exception:
        pass


def mark_verified(file_path: str) -> bool:
    """Stamp last_verified = today after a memory's claim was re-checked against
    the live environment.

    This is the ONLY operation that refreshes the staleness clock; plain
    retrieval (touch_last_used) deliberately does not. Call this once the
    agent has confirmed the memory still holds (e.g. the file/function/flag it
    cites still exists). Unlike touch_last_used, this is a genuine freshness
    event, so the file's mtime is allowed to advance.

    Returns True if the field is set to today, False on any error.
    """
    from datetime import date
    fp = Path(file_path)
    if not fp.exists():
        return False
    try:
        meta, body = parse_frontmatter(fp.read_text(encoding="utf-8", errors="replace"))
        today = date.today().isoformat()
        if meta.get("last_verified") == today:
            return True
        meta["last_verified"] = today
        _atomic_write_text(fp, format_frontmatter(meta, body))
        return True
    except Exception:
        return False

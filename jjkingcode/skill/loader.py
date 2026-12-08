"""Skill loading: parse markdown files with YAML frontmatter into SkillDef objects."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
import threading
from typing import Any, Optional


@dataclass
class SkillDef:
    name: str
    description: str
    triggers: list[str]          # ["/commit", "commit changes"]
    tools: list[str]             # ["Bash", "Read"]  (allowed-tools)
    prompt: str                  # full prompt body after frontmatter
    file_path: str
    # Enhanced fields
    when_to_use: str = ""        # when Claude should auto-invoke this skill
    argument_hint: str = ""      # e.g. "[branch] [description]"
    arguments: list[str] = field(default_factory=list)  # named arg names
    model: str = ""              # model override
    user_invocable: bool = True  # appears in /skills list
    context: str = "inline"      # "inline" or "fork" (fork = sub-agent)
    source: str = "user"         # "user", "project", "builtin"


# ── Directory paths ────────────────────────────────────────────────────────

def _get_skill_paths(project_root: Path | str | None = None) -> list[Path]:
    root = Path(project_root) if project_root else Path.cwd()
    return [
        root / ".jjkingcode" / "skills",   # project-level (priority)
        Path.home() / ".jjkingcode" / "skills",   # user-level
    ]


def _iter_skill_files(skill_dir: Path):
    """Yield skill markdown files found in `skill_dir`.

    Supports both layouts:
    - flat:  <skill_dir>/<name>.md
    - nested: <skill_dir>/<name>/skill.md
    """
    if not skill_dir.is_dir():
        return
    yield from sorted(skill_dir.glob("*.md"))
    for child in sorted(skill_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        for candidate in (child / "skill.md", child / "SKILL.md"):
            if candidate.exists():
                yield candidate
                break


# ── List field parser ──────────────────────────────────────────────────────

def _parse_list_field(value: str) -> list[str]:
    """Parse YAML-like list: ``[a, b, c]`` or ``"a, b, c"``."""
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [item.strip().strip('"').strip("'") for item in value.split(",") if item.strip()]


# ── Single-file parser ─────────────────────────────────────────────────────

def _parse_skill_file(path: Path, source: str = "user") -> Optional[SkillDef]:
    """Parse a markdown file with ``---`` frontmatter into a SkillDef.

    Frontmatter fields:
        name, description, triggers, tools / allowed-tools,
        when_to_use, argument-hint, arguments, model,
        user-invocable, context
    """
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None

    from jjkingcode.common.frontmatter import parse_frontmatter
    meta, prompt = parse_frontmatter(text)
    if not meta:
        return None

    fields: dict[str, Any] = {str(k).strip().lower(): v for k, v in meta.items()}
    name = str(fields.get("name", "")).strip()
    if not name:
        return None

    def _to_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(item).strip() for item in val if str(item).strip()]
        if isinstance(val, str):
            return _parse_list_field(val)
        return []

    # allowed-tools wins over tools if present
    tools_raw = fields.get("allowed-tools", fields.get("tools", []))
    tools = _to_list(tools_raw)

    triggers_raw = fields.get("triggers", [])
    triggers = _to_list(triggers_raw) if triggers_raw else [f"/{name}"]

    arguments_raw = fields.get("arguments", [])
    arguments = _to_list(arguments_raw)

    user_invocable_raw = fields.get("user-invocable", True)
    if isinstance(user_invocable_raw, bool):
        user_invocable = user_invocable_raw
    else:
        user_invocable = str(user_invocable_raw).lower() not in ("false", "0", "no")

    context = str(fields.get("context", "inline")).strip().lower()
    if context not in ("inline", "fork"):
        context = "inline"

    return SkillDef(
        name=name,
        description=fields.get("description", ""),
        triggers=triggers,
        tools=tools,
        prompt=prompt,
        file_path=str(path),
        when_to_use=fields.get("when_to_use", ""),
        argument_hint=fields.get("argument-hint", ""),
        arguments=arguments,
        model=fields.get("model", ""),
        user_invocable=user_invocable,
        context=context,
        source=source,
    )


# ── Registry of built-in skills (registered by builtin.py) ────────────────

_BUILTIN_SKILLS: list[SkillDef] = []
_SKILL_CACHE_LOCK = threading.Lock()
_SKILL_FILE_CACHE_MAX = 256
_SKILL_FILE_CACHE: dict[tuple[str, str], tuple[tuple[int, int, int] | None, int, Optional[SkillDef]]] = {}
_LOAD_SKILLS_CACHE: dict[tuple, tuple[SkillDef, ...]] = {}
_FAST_PLUGIN_CACHE: dict[tuple, tuple[tuple[tuple[str, Path, tuple[int, int, int] | None], ...], tuple[SkillDef, ...]]] = {}


def _file_stat_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    except OSError:
        return None


def _parse_skill_file_cached(path: Path, source: str, sig: tuple[int, int, int] | None) -> Optional[SkillDef]:
    parser_id = id(_parse_skill_file)
    cache_key = (str(path), source)
    if sig is not None:
        with _SKILL_CACHE_LOCK:
            cached = _SKILL_FILE_CACHE.get(cache_key)
            if cached is not None and cached[0] == sig and cached[1] == parser_id:
                return cached[2]
    parsed = _parse_skill_file(path, source=source)
    if sig is not None:
        with _SKILL_CACHE_LOCK:
            _SKILL_FILE_CACHE.pop(cache_key, None)
            _SKILL_FILE_CACHE[cache_key] = (sig, parser_id, parsed)
            while len(_SKILL_FILE_CACHE) > _SKILL_FILE_CACHE_MAX:
                _SKILL_FILE_CACHE.pop(next(iter(_SKILL_FILE_CACHE)))
    return parsed


def register_builtin_skill(skill: SkillDef) -> None:
    _BUILTIN_SKILLS.append(skill)


# ── Load all skills ────────────────────────────────────────────────────────

def _plugin_root_env_sig(project_root: Path | str | None) -> tuple:
    base = Path(project_root) if project_root is not None else Path.cwd()
    return (
        os.environ.get("JJKINGCODE_DISABLE_PLUGINS", "0"),
        os.environ.get("JJKINGCODE_PLUGIN_ALLOWLIST", ""),
        os.environ.get("JJKINGCODE_PLUGIN_PATH", ""),
        _file_stat_sig(Path.home() / ".jjkingcode" / "plugins" / "installed.json"),
        _file_stat_sig(Path.home() / ".jjkingcode" / "plugins.json"),
        _file_stat_sig(base / ".jjkingcode" / "plugins.json"),
    )


def load_skills(include_builtins: bool = True, *, project_root: Path | str | None = None) -> list[SkillDef]:
    """Return skills from disk + builtins, deduplicated (project > user > builtin)."""
    builtin_sig = tuple(id(sk) for sk in _BUILTIN_SKILLS) if include_builtins else ()

    skill_paths = _get_skill_paths(project_root)
    dir_entries: list[tuple[str, tuple[tuple[str, Path, tuple[int, int, int] | None], ...]]] = []
    for i, skill_dir in enumerate(reversed(skill_paths)):
        src = "user" if i == 0 else "project"
        files = tuple((str(p), p, _file_stat_sig(p)) for p in _iter_skill_files(skill_dir)) if skill_dir.is_dir() else ()
        dir_entries.append((src, files))

    dir_sig = tuple((src, tuple((path_str, sig) for path_str, _p, sig in files)) for src, files in dir_entries)
    try:
        from jjkingcode.plugin import loader as _plugin_loader
        plugin_fn = _plugin_loader.load_plugin_skills
        load_all_fn = getattr(_plugin_loader, "load_all_plugins", None)
    except Exception:
        plugin_fn = None
        load_all_fn = None

    fast_key = (
        include_builtins,
        builtin_sig,
        id(_parse_skill_file),
        id(plugin_fn),
        id(load_all_fn),
        dir_sig,
        _plugin_root_env_sig(project_root),
    )
    with _SKILL_CACHE_LOCK:
        fast_hit = _FAST_PLUGIN_CACHE.get(fast_key)
    if fast_hit is not None:
        prev_plugin_entries, cached_skills = fast_hit
        if all(_file_stat_sig(p) == prev_sig for _ps, p, prev_sig in prev_plugin_entries):
            return list(cached_skills)

    plugin_paths: list[Path] = []
    if plugin_fn is not None:
        try:
            try:
                plugin_paths = list(plugin_fn(project_root=project_root))
            except TypeError:
                plugin_paths = list(plugin_fn())
        except Exception:
            plugin_paths = []
    plugin_entries = tuple((str(p), p, _file_stat_sig(p)) for p in plugin_paths)

    cache_key = (
        include_builtins,
        builtin_sig,
        id(_parse_skill_file),
        tuple((path_str, sig) for path_str, _p, sig in plugin_entries),
        dir_sig,
    )
    with _SKILL_CACHE_LOCK:
        cached_result = _LOAD_SKILLS_CACHE.get(cache_key)
    if cached_result is not None:
        with _SKILL_CACHE_LOCK:
            if len(_FAST_PLUGIN_CACHE) > 32:
                _FAST_PLUGIN_CACHE.clear()
            _FAST_PLUGIN_CACHE[fast_key] = (plugin_entries, cached_result)
        return list(cached_result)

    seen: dict[str, SkillDef] = {}

    # Builtins go in first (lowest priority)
    if include_builtins:
        for sk in _BUILTIN_SKILLS:
            seen[sk.name] = sk

    # Plugin-level next
    for _path_str, skill_path, sig in plugin_entries:
        skill = _parse_skill_file_cached(skill_path, "plugin", sig)
        if skill:
            seen[skill.name] = skill

    # User-level next, project-level last (highest priority)
    for src, files in dir_entries:
        for _path_str, md_file, sig in files:
            skill = _parse_skill_file_cached(md_file, src, sig)
            if skill:
                seen[skill.name] = skill

    result = tuple(seen.values())
    with _SKILL_CACHE_LOCK:
        if len(_LOAD_SKILLS_CACHE) > 32:
            _LOAD_SKILLS_CACHE.clear()
        _LOAD_SKILLS_CACHE[cache_key] = result
        if len(_FAST_PLUGIN_CACHE) > 32:
            _FAST_PLUGIN_CACHE.clear()
        _FAST_PLUGIN_CACHE[fast_key] = (plugin_entries, result)
    return list(result)


def find_skill(query: str) -> Optional[SkillDef]:
    """Find a skill whose trigger matches the first word (or whole string) of query."""
    query = query.strip()
    if not query:
        return None

    first_word = query.split()[0]
    for skill in load_skills():
        for trigger in skill.triggers:
            if first_word == trigger:
                return skill
            if trigger.startswith(first_word + " "):
                return skill
    return None


# ── Argument substitution ─────────────────────────────────────────────────

def substitute_arguments(prompt: str, args: str, arg_names: list[str]) -> str:
    """Replace $ARGUMENTS (whole args string) and $ARG_NAME placeholders.

    Named args are positional: first word → first name, etc.
    """
    # Always substitute $ARGUMENTS
    result = prompt.replace("$ARGUMENTS", args)

    # Named args: split by whitespace
    arg_values = args.split()
    for i, arg_name in enumerate(arg_names):
        placeholder = f"${arg_name.upper()}"
        value = arg_values[i] if i < len(arg_values) else ""
        result = result.replace(placeholder, value)

    return result


def build_skill_prompt(skill: SkillDef, args: str = "") -> str:
    """Render skill instructions with their asset location and complete input."""
    if not skill.file_path or skill.file_path.startswith("<"):
        directory = Path(__file__).resolve().parent
    else:
        directory = Path(skill.file_path).expanduser().resolve().parent
    args = args or ""
    template = skill.prompt.replace("$SKILL_DIR", str(directory))
    rendered = substitute_arguments(template, args, skill.arguments)
    if args and "$ARGUMENTS" not in skill.prompt:
        rendered += f"\n\n## User arguments\n{args}"
    return (
        f"[Skill: {skill.name}]\n\n"
        f"Skill assets directory: {directory}\n"
        "The working directory is unchanged.\n\n"
        f"{rendered}"
    )

"""Plugin system types: manifest, entry, scope."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jjkingcode.project_trust import Approval


class PluginScope(str, Enum):
    USER     = "user"      # ~/.jjkingcode/plugins/
    PROJECT  = "project"   # .jjkingcode/plugins/ (cwd)
    EXTERNAL = "external"  # scanned from $JJKINGCODE_PLUGIN_PATH


@dataclass
class PluginManifest:
    """Parsed from PLUGIN.md YAML frontmatter or plugin.json."""
    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    tags: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)     # python modules exporting TOOL_DEFS
    skills: list[str] = field(default_factory=list)    # skill .md files
    commands: list[str] = field(default_factory=list)  # python modules exporting COMMAND_DEFS
    mcp_servers: dict[str, Any] = field(default_factory=dict)  # name → mcp server config
    dependencies: list[str] = field(default_factory=list)      # pip packages
    homepage: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "PluginManifest":
        return cls(
            name=data.get("name", "unknown"),
            version=str(data.get("version", "0.1.0")),
            description=data.get("description", ""),
            author=data.get("author", ""),
            tags=data.get("tags", []),
            tools=data.get("tools", []),
            skills=data.get("skills", []),
            commands=data.get("commands", []),
            mcp_servers=data.get("mcp_servers", {}),
            dependencies=data.get("dependencies", []),
            homepage=data.get("homepage", ""),
        )

    @classmethod
    def from_plugin_dir(cls, plugin_dir: Path) -> "PluginManifest | None":
        """Load manifest from a plugin directory (plugin.json or PLUGIN.md frontmatter)."""
        # Try plugin.json first
        json_file = plugin_dir / "plugin.json"
        if json_file.exists():
            import json
            try:
                return cls.from_dict(json.loads(json_file.read_text()))
            except Exception:
                pass

        # Try PLUGIN.md YAML frontmatter
        md_file = plugin_dir / "PLUGIN.md"
        if md_file.exists():
            return cls._from_md(md_file)

        return None

    @classmethod
    def _from_md(cls, md_file: Path) -> "PluginManifest | None":
        try:
            text = md_file.read_text(encoding="utf-8")
        except Exception:
            return None
        from jjkingcode.common.frontmatter import parse_frontmatter
        data, _ = parse_frontmatter(text)
        if isinstance(data, dict) and data:
            return cls.from_dict(data)
        return None


@dataclass
class PluginEntry:
    """A plugin registered in the config store."""
    name: str
    scope: PluginScope
    source: str          # git URL, local path, or marketplace name@url
    install_dir: Path
    enabled: bool = True
    manifest: PluginManifest | None = None
    approval: Approval | None = field(default=None, repr=False, compare=False)

    @property
    def qualified_name(self) -> str:
        return f"{self.name}@{self.scope.value}"

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "scope": self.scope.value,
            "source": self.source,
            "install_dir": str(self.install_dir),
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PluginEntry":
        return cls(
            name=data["name"],
            scope=PluginScope(data.get("scope", "user")),
            source=data.get("source", ""),
            install_dir=Path(data["install_dir"]),
            enabled=data.get("enabled", True),
        )


def _format_github_url(repo_spec: str) -> str:
    repo, _, branch = repo_spec.partition("#")
    base = f"https://github.com/{repo.strip()}.git"
    return f"{base}#{branch.strip()}" if branch else base


def parse_plugin_identifier(identifier: str) -> tuple[str, str | None]:
    """Parse 'name', 'name@source', raw git URL, or 'owner/repo' GitHub shorthand.
    Returns (name, source_or_None).
    """
    raw = identifier.strip()

    # 1. Shorthand prefixes: gh:user/repo or github:user/repo
    if raw.startswith("gh:"):
        repo_spec = raw[3:].strip()
        name = repo_spec.split("/")[-1].partition("#")[0]
        return name, _format_github_url(repo_spec)
    if raw.startswith("github:"):
        repo_spec = raw[7:].strip()
        name = repo_spec.split("/")[-1].partition("#")[0]
        return name, _format_github_url(repo_spec)

    # 2. Raw git URLs: git@..., https://..., http://..., ssh://...
    if raw.startswith(("git@", "http://", "https://", "ssh://")):
        source = raw
        url_part, _, _ = source.partition("#")
        s = url_part.rstrip("/")
        if s.endswith(".git"):
            s = s[:-4]
        parts = [p for p in re.split(r"[/:]", s) if p]
        repo_name = parts[-1] if parts else "plugin"
        return repo_name, source

    # 3. GitHub owner/repo shorthand (e.g. "agri-ai/wofost-sim" or "user/repo#dev")
    if re.fullmatch(r"^[\w\.\-]+/[\w\.\-]+(#[\w\.\-]+)?$", raw):
        repo_spec = raw
        name = repo_spec.split("/")[1].partition("#")[0]
        return name, _format_github_url(repo_spec)

    # 4. Explicit name@source
    if "@" in raw:
        name, _, source = raw.partition("@")
        name = name.strip()
        source = source.strip()
        if re.fullmatch(r"^[\w\.\-]+/[\w\.\-]+(#[\w\.\-]+)?$", source):
            source = _format_github_url(source)
        elif source.startswith("gh:"):
            source = _format_github_url(source[3:])
        elif source.startswith("github:"):
            source = _format_github_url(source[7:])
        return name, source

    return raw, None


def sanitize_plugin_name(name: str) -> str:
    """Ensure plugin name is safe for use as directory name (alphanumeric + underscore)."""
    return re.sub(r"[^\w]", "_", name)

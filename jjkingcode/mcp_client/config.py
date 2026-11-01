"""Load MCP server configs from .mcp.json files (project + user level).

Config search order (project-level overrides user-level by server name):
  1. ~/.jjkingcode/mcp.json          — user-level, lowest priority
  2. <cwd>/.mcp.json                  — project-level, highest priority

File format (matches Claude Code's .mcp.json format):
    {
      "mcpServers": {
        "my-server": {
          "type": "stdio",
          "command": "uvx",
          "args": ["mcp-server-git", "--repository", "."]
        },
        "remote-server": {
          "type": "sse",
          "url": "http://localhost:8080/sse",
          "headers": {"Authorization": "Bearer token"}
        }
      }
    }
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from .types import MCPServerConfig


# ── Config file locations ─────────────────────────────────────────────────────

USER_MCP_CONFIG  = Path.home() / ".jjkingcode" / "mcp.json"
PROJECT_MCP_NAME = ".mcp.json"   # looked up relative to cwd


def _load_file(path: Path) -> Dict[str, dict]:
    """Read a single mcp.json file and return the mcpServers dict."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("mcpServers", {})
    except Exception:
        return {}


def find_project_config(start: Optional[Path] = None, max_depth: int = 10) -> Optional[Path]:
    """Walk up from start (defaults to Path.cwd()) up to max_depth levels to find .mcp.json."""
    p = (start or Path.cwd()).resolve()
    for _ in range(max_depth):
        candidate = p / PROJECT_MCP_NAME
        if candidate.exists():
            return candidate
        parent = p.parent
        if parent == p:
            break
        p = parent
    return None


def load_mcp_configs() -> Dict[str, MCPServerConfig]:
    """Return all MCP server configs: plugin-level < user-level < project-level."""
    servers: Dict[str, dict] = {}

    # Plugin-contributed MCP configs (base priority)
    try:
        from jjkingcode.plugin.loader import load_plugin_mcp_configs
        plugin_servers = load_plugin_mcp_configs()
        if plugin_servers:
            servers.update(plugin_servers)
    except Exception:
        pass

    # User-level config
    servers.update(_load_file(USER_MCP_CONFIG))

    # Project-level config (highest priority)
    project_cfg = find_project_config()
    if project_cfg:
        project_servers = _load_file(project_cfg)
        servers.update(project_servers)   # project wins

    return {
        name: MCPServerConfig.from_dict(name, raw)
        for name, raw in servers.items()
    }


def save_user_mcp_config(servers: Dict[str, dict]) -> None:
    """Write (or update) the user-level MCP config file."""
    USER_MCP_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    existing: dict = {}
    if USER_MCP_CONFIG.exists():
        try:
            existing = json.loads(USER_MCP_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            pass
    existing["mcpServers"] = servers
    USER_MCP_CONFIG.write_text(json.dumps(existing, indent=2), encoding="utf-8")


def add_server_to_user_config(name: str, raw: dict) -> None:
    """Append or update one server entry in the user MCP config."""
    existing: dict = {}
    if USER_MCP_CONFIG.exists():
        try:
            existing = json.loads(USER_MCP_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            pass
    mcp_servers = existing.get("mcpServers", {})
    mcp_servers[name] = raw
    existing["mcpServers"] = mcp_servers
    USER_MCP_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    USER_MCP_CONFIG.write_text(json.dumps(existing, indent=2), encoding="utf-8")


def remove_server_from_user_config(name: str) -> bool:
    """Remove a server from the user MCP config. Returns True if found."""
    if not USER_MCP_CONFIG.exists():
        return False
    try:
        existing = json.loads(USER_MCP_CONFIG.read_text(encoding="utf-8"))
        mcp_servers = existing.get("mcpServers", {})
        if name not in mcp_servers:
            return False
        del mcp_servers[name]
        existing["mcpServers"] = mcp_servers
        USER_MCP_CONFIG.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def list_config_files() -> List[Path]:
    """Return paths of all mcp.json config files that exist."""
    found = []
    if USER_MCP_CONFIG.exists():
        found.append(USER_MCP_CONFIG)
    project_cfg = find_project_config()
    if project_cfg:
        found.append(project_cfg)
    return found

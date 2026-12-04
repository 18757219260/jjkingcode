"""Load MCP server configs from .mcp.json files (project + user level).

Config search order (approved project entries override by server name):
  1. ~/.jjkingcode/mcp.json          — user-level, lowest priority
  2. <project-root>/.mcp.json        — local approval required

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

from jjkingcode import project_trust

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


def find_project_config(start: Optional[Path] = None, max_depth: int | None = None) -> Optional[Path]:
    """Look only at the selected project root, not a parent of a Git checkout."""
    try:
        selected = (start or Path.cwd()).expanduser().resolve(strict=True)
        root = project_trust.workspace_root(selected)
        if max_depth is not None and len(selected.relative_to(root).parts) >= max_depth:
            return None
        candidate = project_trust.confined_path(root, Path(PROJECT_MCP_NAME))
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def load_mcp_configs(project_root: Path | str | None = None) -> Dict[str, MCPServerConfig]:
    """Merge only approved project entries; pending entries cannot shadow user config."""
    servers: Dict[str, dict] = {}
    approvals: dict[str, project_trust.Approval] = {}

    try:
        from jjkingcode.plugin.loader import load_plugin_mcp_configs
        servers.update(load_plugin_mcp_configs(approvals=approvals, project_root=project_root))
    except Exception:
        pass

    user_servers = _load_file(USER_MCP_CONFIG)
    if isinstance(user_servers, dict):
        servers.update(user_servers)
        for name in user_servers:
            approvals.pop(name, None)

    start_path = Path(project_root) if project_root is not None else None
    project_cfg = find_project_config(start=start_path)
    if project_cfg:
        root = project_cfg.parent
        for name, raw in project_trust.project_mcp_records(root).items():
            if not project_trust.valid_mcp_record(raw) or raw.get('disabled'):
                continue
            approval = project_trust.mcp_approval(root, name, raw)
            if approval.approved():
                servers[name] = raw
                approvals[name] = approval

    result = {}
    for name, raw in servers.items():
        try:
            config = MCPServerConfig.from_dict(name, raw)
        except (AttributeError, TypeError, ValueError):
            continue
        config.approval = approvals.get(name)
        result[name] = config
    return result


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

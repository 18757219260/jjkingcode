"""Register the tools of explicitly configured and connected MCP servers.

Import is side-effect free; project entries are gated before any transport is
started. Qualified tool names follow mcp__<server_name>__<tool_name>.
"""
from __future__ import annotations

import threading
from typing import Dict, Optional

from jjkingcode.tools.registry import ToolDef, ToolOutcome, register_tool, unregister_tool
from .client import MCPClient, MCPManager, get_mcp_manager
from .config import load_mcp_configs
from .types import MCPTool


# ── Global state ──────────────────────────────────────────────────────────────

_initialized = False
_init_lock = threading.RLock()
_connect_errors: Dict[str, Optional[str]] = {}   # server → error or None
_managed_servers: set[str] = set()
_registered_tools: dict[str, list[ToolDef]] = {}


# ── Tool wrapper ──────────────────────────────────────────────────────────────

def _make_mcp_func(tool: MCPTool, client: MCPClient):
    """Bind a registration to the vetted connection, never to a future namesake."""
    def _mcp_tool(params: dict, config: dict) -> str:
        if client not in get_mcp_manager().list_servers():
            return ToolOutcome('This MCP registration is no longer active.', 'denied', 'mcp_inactive')
        try:
            if not client.alive:
                client.reconnect()
                client.list_tools()
            return client.call_tool(tool.tool_name, params)
        except PermissionError as exc:
            return ToolOutcome(str(exc), 'denied', 'project_trust_required')
        except Exception as exc:
            return ToolOutcome(f'Error calling MCP tool: {type(exc).__name__}', 'error', 'mcp_error')
    return _mcp_tool


def _register_tools(client: MCPClient) -> None:
    key = MCPManager._sanitize_name(client.config.name)
    definitions = []
    for tool in client._tools:
        td = ToolDef(name=tool.qualified_name, schema=tool.to_tool_schema(), func=_make_mcp_func(tool, client),
                     read_only=tool.read_only, concurrent_safe=False)
        register_tool(td)
        definitions.append(td)
    _registered_tools[key] = definitions


def _unregister_tools(key: str) -> None:
    for definition in _registered_tools.pop(key, []):
        unregister_tool(definition.name, expected=definition)


# ── Initialization ────────────────────────────────────────────────────────────

def initialize_mcp(verbose: bool = False) -> Dict[str, Optional[str]]:
    """Load configs, connect servers, register tools. Idempotent.

    Returns a dict of {server_name: error_message_or_None}.
    """
    global _initialized, _connect_errors

    with _init_lock:
        if _initialized:
            return _connect_errors

        mgr = get_mcp_manager()
        configs = {MCPManager._sanitize_name(cfg.name): cfg for cfg in load_mcp_configs().values()}
        for key in _managed_servers | configs.keys():
            _unregister_tools(key)
            if key not in configs:
                mgr.remove_server(key)
        for cfg in configs.values():
            mgr.add_server(cfg)
        _managed_servers.clear()
        _managed_servers.update(configs)

        errors = mgr.connect_all() if configs or mgr.list_servers() else {}
        _connect_errors = errors
        for client in mgr.list_servers():
            if client.state.value == 'connected':
                _register_tools(client)
                if verbose:
                    print(f"[MCP] {client.config.name}: {len(client._tools)} tool(s) registered")

        _initialized = True
        return errors


def reload_mcp() -> Dict[str, Optional[str]]:
    """Force a full reload: re-read configs, reconnect, re-register all tools."""
    global _initialized
    with _init_lock:
        _initialized = False
        return initialize_mcp()


def refresh_server(server_name: str) -> Optional[str]:
    """Reload one server's current vetted config, rather than reconnecting stale settings."""
    key = MCPManager._sanitize_name(server_name)
    with _init_lock:
        configs = {MCPManager._sanitize_name(cfg.name): cfg for cfg in load_mcp_configs().values()}
        mgr = get_mcp_manager()
        cfg = configs.get(key)
        _unregister_tools(key)
        if cfg is None or cfg.disabled:
            if key in _managed_servers:
                mgr.remove_server(key)
                _managed_servers.discard(key)
                _connect_errors.pop(key, None)
            return f"Server '{server_name}' is disabled, not configured, or not approved"
        try:
            mgr.add_server(cfg)
            _managed_servers.add(key)
            client = mgr.connect_server(key)
            _register_tools(client)
            _connect_errors[key] = None
            return None
        except Exception as exc:
            _connect_errors[key] = str(exc)
            return str(exc)


def get_connect_errors() -> Dict[str, Optional[str]]:
    return dict(_connect_errors)

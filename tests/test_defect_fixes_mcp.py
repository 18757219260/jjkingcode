"""Unit tests verifying fixes for MCP client defects, redundancies, and headless safety."""
from __future__ import annotations

import collections
import inspect
import os
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from jjkingcode import VERSION
import jjkingcode.mcp_client.types as types_mod
from jjkingcode.mcp_client.types import MCPTransport, MCPServerConfig, CLIENT_INFO, INIT_PARAMS
import jjkingcode.mcp_client.config as config_mod
from jjkingcode.mcp_client.client import StdioTransport, HttpTransport, MCPClient
import jjkingcode.mcp_client.oauth as oauth_mod
from jjkingcode.mcp_client.oauth import OAuthSession


# ── 1. MCPTransport WS removed & unsupported handled ──────────────────────────

def test_ws_not_in_mcp_transport():
    """MCPTransport enum must not declare WS, and from_dict safely handles unrecognized types."""
    # WS must not be an enum variant in MCPTransport
    assert not hasattr(MCPTransport, "WS"), "MCPTransport.WS enum should be removed"
    assert "ws" not in [t.value for t in MCPTransport]

    # from_dict with "ws" should fallback to default (STDIO) without crashing
    cfg = MCPServerConfig.from_dict("test_ws", {"type": "ws"})
    assert cfg.transport == MCPTransport.STDIO


# ── 2. StdioTransport._stderr_lines bounded deque ──────────────────────────────

def test_stdio_transport_stderr_bounded_deque():
    """StdioTransport._stderr_lines must be a deque with maxlen=20 to prevent memory leak."""
    cfg = MCPServerConfig(name="test", command="echo", args=["hi"])
    transport = StdioTransport(cfg)

    assert isinstance(transport._stderr_lines, collections.deque), "_stderr_lines must be a collections.deque"
    assert transport._stderr_lines.maxlen == 20, "_stderr_lines maxlen must be 20"

    # Simulate 100 lines of stderr
    for i in range(100):
        transport._stderr_lines.append(f"line {i}")

    assert len(transport._stderr_lines) == 20
    assert transport._stderr_lines[0] == "line 80"
    assert transport._stderr_lines[-1] == "line 99"
    assert transport.stderr_output.startswith("line 80")
    assert transport.stderr_output.endswith("line 99")


# ── 3. config.py parent directory upward lookup deduplication ─────────────────

def test_config_find_project_config_deduplicated(tmp_path):
    """load_mcp_configs and list_config_files must reuse find_project_config helper."""
    assert hasattr(config_mod, "find_project_config"), "config.py should export find_project_config helper"

    # Check that the 10-level search loop is not duplicated in load_mcp_configs and list_config_files
    load_src = inspect.getsource(config_mod.load_mcp_configs)
    list_src = inspect.getsource(config_mod.list_config_files)

    assert "find_project_config(" in load_src, "load_mcp_configs must use find_project_config"
    assert "find_project_config(" in list_src, "list_config_files must use find_project_config"

    # Functional test: nested directory finds root .mcp.json
    proj_dir = tmp_path / "proj"
    sub_dir = proj_dir / "a" / "b" / "c"
    sub_dir.mkdir(parents=True)
    mcp_json = proj_dir / ".mcp.json"
    mcp_json.write_text('{"mcpServers": {"demo": {"type": "stdio", "command": "true"}}}', encoding="utf-8")

    found = config_mod.find_project_config(start=sub_dir)
    assert found == mcp_json


# ── 4. types.py CLIENT_INFO uses jjkingcode.VERSION ─────────────────────────

def test_types_client_info_uses_real_version():
    """CLIENT_INFO and INIT_PARAMS must use package VERSION instead of hardcoded '1.0.0'."""
    assert CLIENT_INFO["version"] == VERSION
    assert CLIENT_INFO["version"] != "1.0.0" or VERSION == "1.0.0"
    assert INIT_PARAMS["clientInfo"]["version"] == VERSION


# ── 5. tools.py import has no side-effects ─────────────────────────────────────

def test_tools_import_has_no_side_effects():
    """Importing mcp_client.tools must not unconditionally launch a background thread."""
    tools_src = inspect.getsource(sys.modules.get("jjkingcode.mcp_client.tools") or __import__("jjkingcode.mcp_client.tools"))
    # Check that module does not have a top-level thread start on import
    assert "_bg_thread.start()" not in tools_src, "_bg_thread.start() on module load must be removed"


# ── 6. oauth.py headless / server / web mode fail-fast ────────────────────────

def test_oauth_headless_fails_fast_without_hanging(monkeypatch):
    """In headless or web environments, OAuth must fail immediately rather than opening browser and blocking 120s."""
    monkeypatch.setenv("JJKINGCODE_HEADLESS", "1")

    session = OAuthSession("sap_service", "https://api.example.com/mcp")
    monkeypatch.setattr(session, "_as_metadata", lambda: {
        "authorization_endpoint": "https://auth.example.com/oauth/authorize",
        "token_endpoint": "https://auth.example.com/oauth/token",
    })

    with pytest.raises(RuntimeError) as exc_info:
        session._authorize({})

    err_msg = str(exc_info.value).lower()
    assert "headless" in err_msg or "web" in err_msg or "interactive" in err_msg


def test_oauth_web_server_env_fails_fast(monkeypatch):
    """In web server environment (JJKINGCODE_WEB_SERVER=1), OAuth must fail immediately."""
    monkeypatch.setenv("JJKINGCODE_WEB_SERVER", "1")

    session = OAuthSession("sap_service", "https://api.example.com/mcp")
    monkeypatch.setattr(session, "_as_metadata", lambda: {
        "authorization_endpoint": "https://auth.example.com/oauth/authorize",
        "token_endpoint": "https://auth.example.com/oauth/token",
    })

    with pytest.raises(RuntimeError) as exc_info:
        session._authorize({})

    err_msg = str(exc_info.value).lower()
    assert "headless" in err_msg or "web" in err_msg or "interactive" in err_msg

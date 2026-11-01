"""Tests for defect fixes and architectural improvements (Part 12: Plugin System & Frontmatter Unification).

Covers:
1. parse_plugin_identifier supports SSH git URLs (git@github.com:...), raw HTTPS URLs, and custom name@url.
2. recommend_plugins isolates query context and does not pollute query tokens with installed plugin tags.
3. BUILTIN_MARKETPLACE removes fake 404 URLs and format_recommendations handles empty/placeholder sources gracefully.
4. Plugin loader does not prepend to sys.path (avoids module shadowing risk like config.py).
5. Plugin MCP server configs are integrated into mcp_client.config.load_mcp_configs.
6. load_plugin_tools supports TOOL_DEFS as well as TOOL_SCHEMAS.
7. Unified frontmatter parser eliminates duplicate regex/partition implementations across modules.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.plugin.types import parse_plugin_identifier, PluginEntry, PluginManifest, PluginScope
from jjkingcode.plugin.recommend import (
    BUILTIN_MARKETPLACE,
    recommend_plugins,
    format_recommendations,
    PluginRecommendation,
)
from jjkingcode.plugin import loader


# ── Defect 1: parse_plugin_identifier SSH & HTTPS Git URLs ────────────────────

def test_parse_plugin_identifier_ssh_url():
    """SSH git URLs starting with git@ must not be split at the first @."""
    name, source = parse_plugin_identifier("git@github.com:user/agri-crop-tools.git")
    assert name == "agri-crop-tools"
    assert source == "git@github.com:user/agri-crop-tools.git"


def test_parse_plugin_identifier_https_raw_url():
    """Raw HTTPS git URL without explicit name prefix must extract repo name as plugin name."""
    name, source = parse_plugin_identifier("https://github.com/user/remote-sensing-plugin.git")
    assert name == "remote-sensing-plugin"
    assert source == "https://github.com/user/remote-sensing-plugin.git"


def test_parse_plugin_identifier_custom_name_ssh():
    """Explicit name@git@... must preserve name and the entire SSH URL."""
    name, source = parse_plugin_identifier("my-tools@git@github.com:org/repo.git")
    assert name == "my-tools"
    assert source == "git@github.com:org/repo.git"


def test_parse_plugin_identifier_standard():
    """Standard name@source and bare name formats remain supported."""
    name, source = parse_plugin_identifier("sql-tools@https://example.com/repo.git")
    assert name == "sql-tools"
    assert source == "https://example.com/repo.git"

    bare_name, bare_source = parse_plugin_identifier("simple-plugin")
    assert bare_name == "simple-plugin"
    assert bare_source is None


# ── Defect 2: recommend_plugins Cross-Pollination Bug ─────────────────────────

def test_recommend_plugins_does_not_cross_pollinate_installed_tags():
    """Installed plugins' tags must not pollute the query context tokens."""
    dummy_installed = [
        PluginEntry(
            name="agri-helper",
            scope=PluginScope.USER,
            source="https://example.com/agri.git",
            install_dir=Path("/tmp/agri-helper"),
            enabled=True,
            manifest=PluginManifest(
                name="agri-helper",
                # The installed plugin has a tag that matches docker-tools in marketplace
                tags=["docker", "container"],
            ),
        ),
    ]

    with patch("jjkingcode.plugin.recommend.list_plugins", return_value=dummy_installed):
        # User query has NOTHING to do with docker
        recs = recommend_plugins("agricultural crop yield and rainfall forecast", top_n=5)
        rec_names = [r.name for r in recs]
        # docker-tools must NOT be recommended due to installed plugin tag cross-pollination
        assert "docker-tools" not in rec_names


# ── Defect 3: BUILTIN_MARKETPLACE Fake 404 URLs Removed ───────────────────────

def test_builtin_marketplace_contains_no_fake_jjkingcode_plugins_urls():
    """Marketplace entries must not contain fabricated 404 jjkingcode-plugins URLs."""
    for entry in BUILTIN_MARKETPLACE:
        source = entry.get("source", "")
        assert "github.com/jjkingcode-plugins/" not in source, f"Fake 404 URL found in entry {entry.get('name')}: {source}"


def test_format_recommendations_handles_empty_or_placeholder_source():
    """format_recommendations must not suggest invalid 404 install commands when source is empty."""
    rec = PluginRecommendation(
        name="sql-tools",
        description="Query SQL databases",
        source="",
        score=5.0,
        reasons=["tags match: sql"],
    )
    formatted = format_recommendations([rec])
    assert "github.com/jjkingcode-plugins/" not in formatted
    assert "Install: /plugin install sql-tools@<git_url_or_path>" in formatted or "Install: /plugin install sql-tools" in formatted


# ── Defect 4: Loader sys.path Prepending & Module Shadowing ───────────────────

def test_loader_does_not_prepend_to_sys_path(tmp_path):
    """Loading a plugin must not insert its path at sys.path[0] (which shadows core config/models)."""
    fake_plugin_dir = tmp_path / "mock_plugin"
    fake_plugin_dir.mkdir()
    # Create a shadow config.py in the plugin dir
    (fake_plugin_dir / "config.py").write_text("IS_SHADOW = True\n")
    (fake_plugin_dir / "mod.py").write_text("TOOL_DEFS = []\n")

    entry = PluginEntry(
        name="mock_plugin",
        scope=PluginScope.USER,
        source=str(fake_plugin_dir),
        install_dir=fake_plugin_dir,
        enabled=True,
    )

    original_sys_path_0 = sys.path[0]
    mod = loader._import_plugin_module(entry, "mod")
    assert mod is not None
    # sys.path[0] must not be overwritten by plugin_dir
    assert sys.path[0] == original_sys_path_0
    assert str(fake_plugin_dir.resolve()) != sys.path[0]


# ── Defect 5: load_plugin_mcp_configs Integration ─────────────────────────────

def test_mcp_config_integrates_plugin_mcp_servers():
    """mcp_client.config.load_mcp_configs must include MCP servers declared by enabled plugins."""
    from jjkingcode.mcp_client.config import load_mcp_configs

    mock_plugin_entry = PluginEntry(
        name="agri_mcp_plugin",
        scope=PluginScope.USER,
        source="local",
        install_dir=Path("/tmp/agri_mcp"),
        enabled=True,
        manifest=PluginManifest(
            name="agri_mcp_plugin",
            mcp_servers={
                "wofost_server": {
                    "type": "stdio",
                    "command": "python3",
                    "args": ["-m", "wofost_mcp"],
                }
            },
        ),
    )

    with patch("jjkingcode.plugin.loader.load_all_plugins", return_value=[mock_plugin_entry]), \
         patch("jjkingcode.mcp_client.config._load_file", return_value={}), \
         patch("jjkingcode.mcp_client.config.find_project_config", return_value=None):
        configs = load_mcp_configs()
        # Qualified plugin server key should exist
        qualified_key = "agri_mcp_plugin__wofost_server"
        assert qualified_key in configs
        assert configs[qualified_key].command == "python3"


# ── Defect 6: load_plugin_tools Supports TOOL_DEFS ────────────────────────────

def test_load_plugin_tools_supports_tool_defs():
    """load_plugin_tools must be able to convert ToolDef objects from TOOL_DEFS into schemas."""
    from jjkingcode.tools.registry import ToolDef

    mock_tool = ToolDef(
        name="crop_forecast",
        schema={"name": "crop_forecast", "description": "Forecast crop yield"},
        func=lambda p, c: "ok",
    )

    mock_mod = MagicMock()
    mock_mod.TOOL_DEFS = [mock_tool]
    del mock_mod.TOOL_SCHEMAS

    mock_plugin = PluginEntry(
        name="crop_plugin",
        scope=PluginScope.USER,
        source="local",
        install_dir=Path("/tmp/crop_plugin"),
        enabled=True,
        manifest=PluginManifest(name="crop_plugin", tools=["crop_tools"]),
    )

    with patch("jjkingcode.plugin.loader.load_all_plugins", return_value=[mock_plugin]), \
         patch("jjkingcode.plugin.loader._import_plugin_module", return_value=mock_mod):
        schemas = loader.load_plugin_tools()
        assert len(schemas) == 1
        assert schemas[0]["name"] == "crop_forecast"


# ── Defect 7: Unified Frontmatter Parser ──────────────────────────────────────

def test_unified_frontmatter_parser(tmp_path):
    """jjkingcode.frontmatter.parse_frontmatter accurately parses YAML/fallback frontmatter."""
    from jjkingcode.common.frontmatter import parse_frontmatter

    text = """---
name: wheat-model
description: Simulation of wheat growth stages
tags: [wheat, crop, wofost]
version: "1.0"
---
# Instructions
Run model here.
"""
    meta, body = parse_frontmatter(text)
    assert meta["name"] == "wheat-model"
    assert meta["description"] == "Simulation of wheat growth stages"
    assert "wheat" in meta["tags"]
    assert "# Instructions" in body


# ── Flexibility Enhancements ──────────────────────────────────────────────────

def test_parse_plugin_identifier_shorthand_and_branch():
    """Support GitHub shorthand owner/repo, gh:owner/repo, and git #branch/tag refs."""
    # Shorthand: owner/repo
    name, source = parse_plugin_identifier("agri-ai/wofost-sim")
    assert name == "wofost-sim"
    assert source == "https://github.com/agri-ai/wofost-sim.git"

    # Shorthand with branch: owner/repo#dev
    name, source = parse_plugin_identifier("agri-ai/wofost-sim#dev")
    assert name == "wofost-sim"
    assert source == "https://github.com/agri-ai/wofost-sim.git#dev"

    # gh: shorthand with tag: gh:owner/repo#v1.0
    name, source = parse_plugin_identifier("gh:owner/remote-sensing-tools#v1.0")
    assert name == "remote-sensing-tools"
    assert source == "https://github.com/owner/remote-sensing-tools.git#v1.0"

    # Custom name@owner/repo
    name, source = parse_plugin_identifier("my-sim@agri-ai/crop-model#v2")
    assert name == "my-sim"
    assert source == "https://github.com/agri-ai/crop-model.git#v2"


def test_dynamic_marketplace_and_agricultural_templates():
    """get_marketplace includes agricultural templates and allows runtime registration."""
    from jjkingcode.plugin.recommend import (
        get_marketplace,
        register_marketplace_entry,
        clear_custom_marketplace,
    )

    clear_custom_marketplace()
    mp = get_marketplace()
    names = [e["name"] for e in mp]
    # Agricultural templates present
    assert "crop-model-sim" in names
    assert "remote-sensing-spatial" in names
    assert "agri-survey-speech" in names

    # Runtime registration works
    register_marketplace_entry({
        "name": "custom-drone-multispectral",
        "description": "UAV drone imagery processing",
        "tags": ["drone", "uav", "multispectral", "agriculture"],
        "source": "https://example.com/drone.git",
    })
    mp_updated = get_marketplace()
    assert "custom-drone-multispectral" in [e["name"] for e in mp_updated]
    clear_custom_marketplace()


def test_recommend_plugins_empty_context_synthesizes_from_installed():
    """When query is empty, recommend_plugins discovers context from installed tags."""
    from jjkingcode.plugin.recommend import clear_custom_marketplace

    clear_custom_marketplace()
    installed_plugin = PluginEntry(
        name="installed-crop",
        scope=PluginScope.USER,
        source="local",
        install_dir=Path("/tmp/installed-crop"),
        enabled=True,
        manifest=PluginManifest(name="installed-crop", tags=["wofost", "crop"]),
    )

    with patch("jjkingcode.plugin.recommend.list_plugins", return_value=[installed_plugin]):
        # Empty query context
        recs = recommend_plugins("", top_n=3)
        assert len(recs) > 0
        rec_names = [r.name for r in recs]
        assert "crop-model-sim" in rec_names

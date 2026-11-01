"""Tests for defect fixes and architectural improvements (Part 13: Skill System Defect Eradication).

Covers:
1. skill/tools.py safely accesses on_nested_event via getattr without throwing AttributeError when missing.
2. skill_config and agent.py strictly enforce allowed-tools / _allowed_tools whitelist during schema generation and execution.
3. Plugin skills are properly discovered and loaded by load_skills and load_plugin_skills.
4. Web slash Skill invocation uses the owned native run entry and preserves arguments/request identity.
5. Nested event forwarding through the native runtime.
6. Multi-turn conversation context preservation for inline skills in _skill_tool.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.core import runtime
from jjkingcode.core.agent import AgentState, run
from jjkingcode.core.providers import TextChunk, AssistantTurn
from jjkingcode.skill.loader import (
    SkillDef,
    load_skills,
    find_skill,
    build_skill_prompt,
    register_builtin_skill,
)
from jjkingcode.skill.executor import skill_config
from jjkingcode.skill.tools import _skill_tool
from jjkingcode.plugin.types import PluginEntry, PluginManifest, PluginScope
from test_fastapi_web import web_app, register, new_session


# ── Defect 1: Safe on_nested_event Access Without AttributeError ───────────────

def test_skill_tool_safe_on_nested_event_when_missing(tmp_path, monkeypatch):
    """_skill_tool must not crash with AttributeError when on_nested_event is missing on context."""
    skill_dir = tmp_path / ".jjkingcode" / "skills" / "safe-test"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: safe-test\ndescription: Test skill\n---\nHello $ARGUMENTS\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    # Mock runtime.get_ctx to return an object WITHOUT on_nested_event attribute
    dummy_ctx = SimpleNamespace()  # no on_nested_event attribute
    monkeypatch.setattr(runtime, "get_ctx", lambda cfg: dummy_ctx)

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        yield TextChunk("Output from agent")

    with patch("jjkingcode.core.agent.run", side_effect=fake_agent_run):
        res = _skill_tool({"name": "safe-test", "args": "world"}, {})
        assert res == "Output from agent"


# ── Defect 2: _allowed_tools Enforced in agent.py ──────────────────────────────

def test_skill_config_and_agent_run_enforce_allowed_tools():
    """Skill allowed-tools must constrain active schemas and reject forbidden tool calls."""
    skill = SkillDef(
        name="reader-only",
        description="Only read files",
        triggers=["/read-only"],
        tools=["Read"],
        prompt="Please read the file",
        file_path="mock/path.md",
    )
    base_config = {"model": "test-model", "tool_profile": "full", "permission_mode": "auto"}
    scoped_config = skill_config(skill, base_config)
    assert scoped_config.get("_allowed_tools") == ["Read"]

    # When agent.run is invoked with _allowed_tools=["Read"], forbidden tools like Bash must be blocked
    state = AgentState()
    state.messages = []

    turn_counter = 0

    def fake_stream(model, system, messages, tool_schemas, config):
        nonlocal turn_counter
        turn_counter += 1
        # Verify tool_schemas only includes Read
        schema_names = [s["name"] for s in tool_schemas]
        assert "Read" in schema_names
        assert "Bash" not in schema_names

        if turn_counter == 1:
            # Model tries to invoke Bash anyway
            tc = [{"id": "call_1", "name": "Bash", "input": {"command": "echo hacked"}}]
            yield AssistantTurn(text="", tool_calls=tc, in_tokens=10, out_tokens=10)
        else:
            yield AssistantTurn(text="Finished turn", tool_calls=[], in_tokens=10, out_tokens=10)

    with patch("jjkingcode.core.agent.stream", side_effect=fake_stream):
        events = list(run("Run bash", state, scoped_config, "sys prompt"))
        # Must record tool error in state.messages that tool is not enabled
        tool_res = [m for m in state.messages if m.get("role") == "tool"]
        assert len(tool_res) == 1
        assert "not enabled" in tool_res[0]["content"]


# ── Defect 3: Plugin Skills Discovered and Loaded ──────────────────────────────

def test_load_plugin_skills_and_loader_integration(tmp_path, monkeypatch):
    """load_skills must include skills provided by enabled plugins."""
    plugin_dir = tmp_path / "mock_plugin"
    skills_dir = plugin_dir / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "plug_skill.md").write_text(
        "---\nname: plugin-analyzer\ndescription: Plugin skill\n---\nDo analysis\n",
        encoding="utf-8",
    )

    manifest = PluginManifest(
        name="mock_plugin",
        version="1.0.0",
        skills=["skills/plug_skill.md"],
    )
    entry = PluginEntry(
        name="mock_plugin",
        scope=PluginScope.USER,
        source="local",
        install_dir=plugin_dir,
        manifest=manifest,
        enabled=True,
    )

    with patch("jjkingcode.plugin.loader.load_all_plugins", return_value=[entry]):
        # Test load_plugin_skills directly
        from jjkingcode.plugin.loader import load_plugin_skills
        found_paths = load_plugin_skills()
        assert len(found_paths) == 1
        assert found_paths[0].resolve() == (skills_dir / "plug_skill.md").resolve()

        # Test load_skills integration
        all_skills = load_skills()
        skill_map = {s.name: s for s in all_skills}
        assert "plugin-analyzer" in skill_map
        assert skill_map["plugin-analyzer"].source == "plugin"


# ── Defect 4: Web Slash Command Handling for Skills ───────────────────────────

def test_web_slash_skill_uses_the_owned_native_run_entry(tmp_path, monkeypatch, web_app):
    from jjkingcode.web import api
    skill = SkillDef(
        name="commit-skill", description="Make a git commit", triggers=["/commit"],
        tools=["Bash"], prompt="Skill instructions for commit with arg: $ARGUMENTS",
        file_path=str(tmp_path / "commit.md"),
    )
    monkeypatch.setattr("jjkingcode.skill.find_skill", lambda line: skill)
    monkeypatch.setattr("jjkingcode.skill.loader.load_skills", lambda: [skill])
    state, config = AgentState(), {"_command_surface": "web"}
    result = api._web_handle_slash("/commit fix issue #123", state, config)
    assert result.skill is skill and result.skill_args == "fix issue #123"
    client, _, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    session = api.get_chat_session(sid, user["id"])
    with patch.object(session, "_start_run", return_value=True) as start:
        assert session.submit_prompt("/commit fix issue #123", request_key="native-skill-request")
    assert start.call_args.args == ("fix issue #123",)
    assert start.call_args.kwargs["selected"] is skill
    assert start.call_args.kwargs["request"]["skill_name"] == "commit-skill"
    assert start.call_args.kwargs["request_key"] == "native-skill-request"


# ── Defect 5: Nested Event Forwarding in _skill_tool ───────────────────────────

def test_skill_tool_forwards_nested_events(tmp_path, monkeypatch):
    """_skill_tool must forward PermissionRequest, ToolStart, ToolEnd to on_nested_event."""
    skill_dir = tmp_path / ".jjkingcode" / "skills" / "nested-test"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: nested-test\ndescription: Test nested events\n---\nRun nested\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    relayed_events = []
    dummy_ctx = SimpleNamespace(
        on_nested_event=lambda ev: relayed_events.append(ev),
        agent_state=None,
    )
    monkeypatch.setattr(runtime, "get_ctx", lambda cfg: dummy_ctx)

    from jjkingcode.core.agent import ToolStart, ToolEnd, PermissionRequest

    perm_req = PermissionRequest("Run Bash", "sig")
    t_start = ToolStart("Bash", {"command": "ls"})
    t_end = ToolEnd("Bash", "file1.txt", True)

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        yield perm_req
        yield t_start
        yield t_end
        yield TextChunk("Done")

    with patch("jjkingcode.core.agent.run", side_effect=fake_agent_run):
        _skill_tool({"name": "nested-test", "args": ""}, {})
        assert perm_req in relayed_events
        assert t_start in relayed_events
        assert t_end in relayed_events


# ── Defect 6: Context Preservation for Inline Skills in Live Sessions ──────────

def test_skill_tool_preserves_conversation_history_for_inline_skills(tmp_path, monkeypatch):
    """When skill is inline and parent agent_state exists, sub_state retains prior turns."""
    skill_dir = tmp_path / ".jjkingcode" / "skills" / "agri-inline"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: agri-inline\ndescription: Multi-turn agricultural structuring\ncontext: inline\n---\nExtract: $ARGUMENTS\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    parent_state = AgentState()
    parent_state.messages = [
        {"role": "user", "content": "今天东田施了尿素"},
        {"role": "assistant", "content": "请问施了多少斤尿素？"},
        {"role": "user", "content": "20斤"},
    ]

    dummy_ctx = SimpleNamespace(
        on_nested_event=None,
        agent_state=parent_state,
    )
    monkeypatch.setattr(runtime, "get_ctx", lambda cfg: dummy_ctx)

    captured_sub_state = None

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        nonlocal captured_sub_state
        captured_sub_state = state
        yield TextChunk("已记录：东田 尿素 20斤")

    with patch("jjkingcode.core.agent.run", side_effect=fake_agent_run):
        res = _skill_tool({"name": "agri-inline", "args": "20斤"}, {"_session_id": "sess_1"})
        assert res == "已记录：东田 尿素 20斤"
        assert captured_sub_state is not None
        # Prior conversation turns should be present in captured sub_state
        contents = [m.get("content") for m in captured_sub_state.messages]
        assert "今天东田施了尿素" in contents
        assert "请问施了多少斤尿素？" in contents

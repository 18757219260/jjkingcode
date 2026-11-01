"""Regression tests for defect fixes (Part 18).

Validates:
1. ReadSpreadsheet schema specifies mode enum with 'auto' and default 'auto'.
2. skill/tools.py message cloning for inline skills cleanly handles:
   - Assistant message with content and pending Skill tool_calls (strips dangling tool_calls, keeps text).
   - Assistant message with empty content and pending Skill tool_calls (drops empty assistant turn).
   - Parallel tool calls where earlier tool completed and Skill is running (preserves completed tool pair, strips pending Skill).
"""
import pytest
from unittest.mock import patch

from jjkingcode.core import runtime
from jjkingcode.tools import registry as tool_registry
from jjkingcode.core.agent import AgentState
from jjkingcode.core.providers import TextChunk
from jjkingcode.skill import loader, tools as skill_tools
from jjkingcode.skill.loader import SkillDef


# ── Defect 1: ReadSpreadsheet schema enum and default mode ─────────────────────

def test_read_spreadsheet_schema_includes_auto_and_defaults_to_auto():
    tool = tool_registry.get_tool("ReadSpreadsheet")
    assert tool is not None, "ReadSpreadsheet tool should be registered"

    props = tool.schema.get("input_schema", {}).get("properties", {})
    mode_prop = props.get("mode", {})

    assert mode_prop.get("default") == "auto", (
        f"ReadSpreadsheet default mode should be 'auto', got {mode_prop.get('default')}"
    )

    enum_vals = mode_prop.get("enum", [])
    assert "auto" in enum_vals, (
        f"ReadSpreadsheet mode enum should contain 'auto', got {enum_vals}"
    )
    assert set(enum_vals) == {"auto", "data", "summary", "both"}


# ── Defect 2: skill/tools.py context message cloning ──────────────────────────

def test_clone_context_messages_assistant_with_content_strips_pending_tool_calls():
    # When assistant said something while calling Skill, dangling tool_calls must be stripped
    # while preserving text content.
    messages = [
        {"role": "user", "content": "帮我用农事技能规划"},
        {
            "role": "assistant",
            "content": "好的，我来调用农事技能处理：",
            "tool_calls": [{"id": "call_skill_1", "name": "Skill", "input": {"name": "commit"}}],
        },
    ]

    cloned = skill_tools._clone_context_messages(messages)

    assert len(cloned) == 2
    assert cloned[0] == {"role": "user", "content": "帮我用农事技能规划"}
    assert cloned[1]["role"] == "assistant"
    assert cloned[1]["content"] == "好的，我来调用农事技能处理："
    assert "tool_calls" not in cloned[1], "Pending tool_calls should be stripped"


def test_clone_context_messages_assistant_without_content_drops_empty_turn():
    # When assistant had no content and only pending tool_calls, empty assistant message is dropped.
    messages = [
        {"role": "user", "content": "帮我用农事技能规划"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_skill_1", "name": "Skill", "input": {"name": "commit"}}],
        },
    ]

    cloned = skill_tools._clone_context_messages(messages)

    assert len(cloned) == 1
    assert cloned[0] == {"role": "user", "content": "帮我用农事技能规划"}


def test_clone_context_messages_parallel_tools_preserves_paired_and_strips_pending():
    # Parallel tool calls: tool1 completed, Skill (tool2) is running.
    messages = [
        {"role": "user", "content": "读取文件并执行技能"},
        {
            "role": "assistant",
            "content": "正在读取并分析...",
            "tool_calls": [
                {"id": "call_rf_1", "name": "read_file", "input": {"file_path": "a.txt"}},
                {"id": "call_sk_2", "name": "Skill", "input": {"name": "commit"}},
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_rf_1",
            "name": "read_file",
            "content": "file contents",
        },
    ]

    cloned = skill_tools._clone_context_messages(messages)

    assert len(cloned) == 3
    assert cloned[0]["role"] == "user"
    assert cloned[1]["role"] == "assistant"
    assert cloned[1]["content"] == "正在读取并分析..."
    assert [tc["id"] for tc in cloned[1]["tool_calls"]] == ["call_rf_1"], (
        "Only completed tool calls should remain in assistant message"
    )
    assert cloned[2]["role"] == "tool"
    assert cloned[2]["tool_call_id"] == "call_rf_1"
    assert cloned[2]["content"] == "file contents"


def test_read_spreadsheet_execution_defaults_to_auto(tmp_path):
    # Small file (<= 300 rows): auto mode returns full table without summary
    small_csv = tmp_path / "small.csv"
    small_csv.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")

    tool = tool_registry.get_tool("ReadSpreadsheet")
    res_small = tool.func({"file_path": str(small_csv)}, {})
    assert "Spreadsheet Summary:" not in res_small
    assert "small.csv" in res_small

    # Large file (> 300 rows): auto mode returns summary + preview
    large_csv = tmp_path / "large.csv"
    lines = ["id,val\n"] + [f"{i},{i*10}\n" for i in range(350)]
    large_csv.write_text("".join(lines), encoding="utf-8")

    res_large = tool.func({"file_path": str(large_csv)}, {})
    assert "Spreadsheet Summary:" in res_large
    assert "large.csv Preview" in res_large


def test_skill_tool_execution_preserves_clean_history_with_parent_state(monkeypatch):
    dummy_skill = SkillDef(
        name="dummy_test_skill",
        description="A dummy test skill",
        triggers=["dummy"],
        tools=[],
        prompt="Result for $ARGUMENTS",
        file_path="/tmp/dummy",
        argument_hint="arg",
        when_to_use="",
        context="inline",
    )
    monkeypatch.setattr(skill_tools, "load_skills", lambda: [dummy_skill])

    config = {
        "model": "dummy-model",
        "_session_id": "test_skill_sub_session",
    }
    sctx = runtime.get_ctx(config)
    sctx.agent_state = AgentState()
    sctx.agent_state.messages = [
        {"role": "user", "content": "请运行测试技能"},
        {
            "role": "assistant",
            "content": "好的，我来调用测试技能：",
            "tool_calls": [{"id": "c_skill", "name": "Skill", "input": {"name": "dummy_test_skill"}}],
        },
    ]

    # Mock agent.run to inspect sub_state.messages passed to it
    captured_messages = []

    def fake_run(message, state, sub_config, system_prompt, depth=0, cancel_check=None):
        captured_messages.extend(state.messages)
        yield TextChunk("skill finished successfully")

    with patch("jjkingcode.core.agent.run", side_effect=fake_run):
        output = skill_tools._skill_tool({"name": "dummy_test_skill", "args": "foo"}, config)

    assert "skill finished successfully" in output
    assert len(captured_messages) == 2
    assert captured_messages[0]["role"] == "user"
    assert captured_messages[1]["role"] == "assistant"
    assert captured_messages[1]["content"] == "好的，我来调用测试技能："
    assert "tool_calls" not in captured_messages[1]

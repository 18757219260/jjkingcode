"""Regression tests for defect fixes (Part 17).

Validates:
1. Web turn terminal tool filtering in agent.py and context.py (ctx.in_web_turn / _command_surface == 'web')
2. jobs.py _RESULT_PREVIEW definition for stream_result and complete
3. agent.py _creates_new_workspace_file resolving relative paths against root (_worktree_cwd / allowed_root)
4. tool_registry._STANDARD_TOOLS containing PublishArtifact and profile tool name resolution
5. config.py flexible default model resolution based on env and keys
"""
import os
import pytest
from pathlib import Path
from unittest.mock import patch

from jjkingcode.common import jobs
from jjkingcode.core import runtime
from jjkingcode.core.agent import run, AgentState, _creates_new_workspace_file
from jjkingcode.common.context import _render_active_tool_surface
from jjkingcode.core.providers import AssistantTurn, TextChunk
from jjkingcode.tools.registry import (
    _STANDARD_TOOLS,
    get_profile_tool_names,
    get_tool_schemas,
    is_terminal_tool,
)


# ── Defect 1: Web turn filters terminal (Tmux*) tools ─────────────────────────

def test_web_turn_filters_terminal_tools_in_agent_run():
    config = {
        "model": "test-model",
        "tool_profile": "full",
        "_command_surface": "web",
        "_session_id": "web_test_turn_1",
    }
    sctx = runtime.get_ctx(config)
    sctx.in_web_turn = True

    captured_schemas = []

    def fake_stream(model, system, messages, tool_schemas, config):
        captured_schemas.extend(tool_schemas)
        yield AssistantTurn(text="ok", tool_calls=[], in_tokens=5, out_tokens=5)

    state = AgentState()
    with patch("jjkingcode.core.agent.stream", side_effect=fake_stream):
        list(run("Hello web", state, config, "System"))

    schema_names = [s["name"] for s in captured_schemas]
    assert len(schema_names) > 0, "Should have active tool schemas"
    tmux_tools = [n for n in schema_names if is_terminal_tool(n)]
    assert tmux_tools == [], f"Terminal tools should be filtered out in web turn, but found: {tmux_tools}"


def test_web_turn_filters_terminal_tools_in_context_surface():
    config = {
        "tool_profile": "full",
        "_command_surface": "web",
        "_session_id": "web_test_turn_2",
    }
    sctx = runtime.get_ctx(config)
    sctx.in_web_turn = True

    surface = _render_active_tool_surface(config)
    assert "TmuxNewSession" not in surface
    assert "TmuxSplitWindow" not in surface


# ── Defect 2: jobs.py _RESULT_PREVIEW defined ──────────────────────────────────

def test_jobs_stream_result_and_complete_do_not_throw_name_error(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_JOBS_PATH", tmp_path / "jobs.json")
    job = jobs.create("test prompt")
    job_id = job.id

    assert hasattr(jobs, "_RESULT_PREVIEW"), "_RESULT_PREVIEW should be defined in jobs.py"

    jobs.stream_result(job_id, "A" * 600)
    j = jobs.get(job_id)
    assert j is not None
    assert len(j.result) <= jobs._RESULT_PREVIEW

    jobs.complete(job_id, result_preview="B" * 800)
    j2 = jobs.get(job_id)
    assert j2 is not None
    assert len(j2.result) <= jobs._RESULT_PREVIEW
    assert j2.status == "done"


# ── Defect 3: _creates_new_workspace_file relative path resolution ───────────

def test_creates_new_workspace_file_uses_worktree_cwd(tmp_path):
    worktree = tmp_path / "sub_workspace"
    worktree.mkdir(parents=True, exist_ok=True)

    config = {
        "auto_create_files": True,
        "_worktree_cwd": str(worktree),
        "allowed_root": str(worktree),
    }

    tc = {
        "id": "tc_1",
        "name": "Write",
        "input": {
            "file_path": "nested/new_output.py",
            "content": "print(1)",
        },
    }

    assert _creates_new_workspace_file(tc, config) is True

    target = worktree / "nested" / "new_output.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("print(2)", encoding="utf-8")
    assert _creates_new_workspace_file(tc, config) is False


# ── Defect 4: PublishArtifact in _STANDARD_TOOLS and profile tool names ───────

def test_publish_artifact_in_standard_tools_and_profiles():
    assert "PublishArtifact" in _STANDARD_TOOLS

    std_names = get_profile_tool_names("standard")
    assert "PublishArtifact" in std_names

    agri_names = get_profile_tool_names("agriculture")
    assert "PublishArtifact" in agri_names


# ── Defect 5: Flexible default model resolution in config.py ──────────────────

def test_flexible_default_model_resolution(monkeypatch):
    from jjkingcode.common import config

    monkeypatch.setenv("LLM_MODEL", "zhipu/glm-4.7")
    assert config.get_default_model() == "zhipu/glm-4.7"

    monkeypatch.setenv("JJKINGCODE_MODEL", "qwen/qwen-plus")
    assert config.get_default_model() == "qwen/qwen-plus"

    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("JJKINGCODE_MODEL", raising=False)

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test_key")
    default_qwen = config.get_default_model()
    assert "qwen" in default_qwen

    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setenv("ZHIPU_API_KEY", "test_zhipu")
    default_zhipu = config.get_default_model()
    assert "zhipu" in default_zhipu or "glm" in default_zhipu

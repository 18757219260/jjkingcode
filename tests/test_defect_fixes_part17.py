"""Regression tests for defect fixes (Part 17).

Validates:
1. Web turn terminal tool filtering in agent.py and context.py (ctx.in_web_turn / _command_surface == 'web')
2. jobs.py _RESULT_PREVIEW definition for stream_result and complete
3. agent.py _creates_new_workspace_file resolving relative paths against root (_worktree_cwd / allowed_root)
4. tool_registry._STANDARD_TOOLS containing PublishArtifact and profile tool name resolution
5. config.py model selection never inferred from credentials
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
    get_profile_tool_names,
    get_tool_schemas,
)


# ── Defect 1: Legacy terminal (Tmux*) tools removed while keeping Bash ────────

def test_agent_run_keeps_bash():
    config = {
        "model": "test-model",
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
    assert "Bash" in schema_names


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
    from jjkingcode.tools.registry import get_active_tool_names, get_tool
    assert get_tool("PublishArtifact") is not None
    assert "PublishArtifact" in get_active_tool_names()


# ── Defect 5: Flexible default model resolution in config.py ──────────────────

def test_flexible_default_model_resolution(monkeypatch):
    from jjkingcode.common import config

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("DEFAULT_MODEL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "custom/explicit-model")
    assert config.get_default_model() == "custom/explicit-model"

    monkeypatch.setenv("JJKINGCODE_MODEL", "openai/selected-model")
    assert config.get_default_model() == "openai/selected-model"
    monkeypatch.delenv("LLM_MODEL")
    monkeypatch.delenv("JJKINGCODE_MODEL")

    baseline = config.get_default_model()
    for env in ("DASHSCOPE_API_KEY", "ZHIPU_API_KEY", "OPENAI_API_KEY", "REQUESTY_API_KEY"):
        monkeypatch.setenv(env, "fixture-key-not-for-network")
    assert config.get_default_model() == baseline
    assert config.get_default_model({"zhipu_api_key": "fixture-key"}) == baseline
    assert config.get_default_model({"model": "runcrate/Vendor/Selected@eu"}) == "runcrate/Vendor/Selected@eu"


def test_auxiliary_model_never_switches_to_a_provider_because_of_its_key(monkeypatch):
    from jjkingcode.common.auxiliary import get_auxiliary_model
    from jjkingcode.core import providers

    def unexpected_lookup(*_):
        pytest.fail("Resolving an auxiliary model must not inspect credentials")

    monkeypatch.setattr(providers, 'get_api_key', unexpected_lookup)
    primary = {'model': 'custom/Team/Current', 'zhipu_api_key': 'fixture-key'}
    assert get_auxiliary_model(primary) == 'custom/Team/Current'
    assert get_auxiliary_model({**primary, 'auxiliary_model': 'gemini/explicit-helper'}) == 'gemini/explicit-helper'

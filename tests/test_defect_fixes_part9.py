"""Tests for defect fixes and architectural improvements (Part 9: Multi-Agent & Fanout).

Covers:
1. Subagent PermissionRequest handling & session context preservation (_session_id, _auto_approve_session).
2. AgentDefinition.tools restriction enforced via _allowed_tools.
3. fanout.py make_llm_caller uses unified providers.stream() and records quota.
4. DEFAULT_FANOUT_TOOLS excludes SummarizeLargeFile (prevents double map-reduce).
5. SubAgentManager deadlock prevention across nested depth levels.
6. fanout.py token estimation with CJK 1:1 weighting.
7. Top-level jjkingcode/subagent.py shim export completeness.
8. Config defaults and SubAgentManager config initialization.
9. SubAgentTask token tracking, parent state accumulation, and planning context support.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.core.agent import AgentState, PermissionRequest, TextChunk, AssistantTurn
from jjkingcode.common.config import DEFAULTS
from jjkingcode.multi_agent.fanout import (
    DEFAULT_FANOUT_TOOLS,
    estimate_tokens_simple,
    make_llm_caller,
    should_fanout,
)
from jjkingcode.multi_agent.subagent import (
    AgentDefinition,
    SubAgentManager,
    SubAgentTask,
    get_agent_definition,
    load_agent_definitions,
    _BUILTIN_AGENTS,
)
from jjkingcode.multi_agent.tools import (
    get_agent_manager,
    _agent_tool,
)
import jjkingcode.core.subagent as top_subagent


# ── Bug 1: PermissionRequest handling & session context preservation ──────────

def test_subagent_permission_request_auto_approved():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)
    eff_config = {"_session_id": "test_sess", "_auto_approve_session": True}

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        req = PermissionRequest(description="Write to /tmp/foo", signature="Write:/tmp/foo")
        yield req
        if req.granted:
            state.messages.append({"role": "assistant", "content": "Done write"})
        else:
            state.messages.append({"role": "assistant", "content": "Denied: user rejected"})

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        task = mgr.spawn(
            prompt="write file",
            config=eff_config,
            system_prompt="sys",
        )
        mgr.wait(task.id, timeout=5)
        assert task.status == "completed"
        assert task.result == "Done write"


def test_agent_tool_preserves_session_keys():
    config = {
        "_session_id": "sess_123",
        "_auto_approve_session": True,
        "_depth": 1,
        "_system_prompt": "parent prompt",
        "model": "test-model",
    }
    captured_config = {}

    def fake_spawn(prompt, cfg, system_prompt, **kwargs):
        nonlocal captured_config
        captured_config = dict(cfg)
        task = SubAgentTask(id="task1", prompt=prompt)
        task.status = "completed"
        task.result = "ok"
        return task

    mgr = get_agent_manager()
    with patch.object(mgr, "spawn", side_effect=fake_spawn):
        _agent_tool({"prompt": "hello", "wait": True}, config)

    assert captured_config.get("_session_id") == "sess_123"
    assert captured_config.get("_auto_approve_session") is True
    # Transient execution keys must not leak from parent
    assert "_depth" not in captured_config
    assert "_system_prompt" not in captured_config


# ── Bug 2: AgentDefinition.tools enforced via _allowed_tools ──────────────────

def test_subagent_definition_tools_enforced():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)
    reviewer_def = _BUILTIN_AGENTS["reviewer"]
    assert reviewer_def.tools == ["Read", "Glob", "Grep"]

    captured_config = {}

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        nonlocal captured_config
        captured_config = dict(config)
        state.messages.append({"role": "assistant", "content": "Reviewed"})
        yield TextChunk("Reviewed")

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        task = mgr.spawn(
            prompt="review this code",
            config={"model": "base-model"},
            system_prompt="sys",
            agent_def=reviewer_def,
        )
        mgr.wait(task.id, timeout=5)

    assert task.status == "completed"
    assert captured_config.get("_allowed_tools") == ["Read", "Glob", "Grep"]


# ── Bug 3: make_llm_caller uses providers.stream() and records quota ──────────

def test_fanout_make_llm_caller_uses_providers_stream_and_quota():
    config = {
        "model": "ollama/gemma4:e4b",
        "_session_id": "fanout_sess",
        "max_tokens": 4096,
    }
    caller = make_llm_caller(config)

    def fake_stream(model, system, messages, tool_schemas, config):
        assert model == "ollama/gemma4:e4b"
        assert config.get("no_tools") is True
        assert tool_schemas == []
        yield TextChunk("Summary text")
        yield AssistantTurn(text="Summary text", tool_calls=[], in_tokens=150, out_tokens=50)

    with patch("jjkingcode.core.providers.stream", side_effect=fake_stream) as mock_stream, \
         patch("jjkingcode.core.quota.record_usage") as mock_record:
        result = caller("System prompt", "User query")

        assert result == "Summary text"
        assert mock_stream.called
        mock_record.assert_called_once_with(
            session_id="fanout_sess",
            model="ollama/gemma4:e4b",
            in_tokens=150,
            out_tokens=50,
            config=mock_record.call_args[1]["config"],
            cache_read_tokens=0,
            cache_write_tokens=0,
        )


# ── Bug 4: DEFAULT_FANOUT_TOOLS excludes SummarizeLargeFile ───────────────────

def test_default_fanout_tools_excludes_summarize_large_file():
    assert "SummarizeLargeFile" not in DEFAULT_FANOUT_TOOLS
    assert "Read" in DEFAULT_FANOUT_TOOLS
    assert "Bash" in DEFAULT_FANOUT_TOOLS
    assert "WebFetch" in DEFAULT_FANOUT_TOOLS


# ── Bug 5: SubAgentManager deadlock prevention across nested depths ───────────

def test_subagent_manager_no_starvation_deadlock_nested():
    mgr = SubAgentManager(max_concurrent=2, max_depth=4)

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        if depth == 1:
            child = mgr.spawn("child task", config, system_prompt, depth=depth)
            mgr.wait(child.id, timeout=10)
            state.messages.append({"role": "assistant", "content": f"Parent saw: {child.result}"})
        else:
            state.messages.append({"role": "assistant", "content": f"Depth {depth} done"})
        yield TextChunk("done")

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        # Spawn 2 top-level tasks to saturate depth 0/1 concurrency
        t1 = mgr.spawn("t1", {}, "sys", depth=0)
        t2 = mgr.spawn("t2", {}, "sys", depth=0)

        mgr.wait(t1.id, timeout=10)
        mgr.wait(t2.id, timeout=10)

        assert t1.status == "completed"
        assert t2.status == "completed"
        assert "Depth 2 done" in t1.result
        assert "Depth 2 done" in t2.result


# ── Redundancy 1: Token estimation with CJK weighting ─────────────────────────

def test_fanout_token_estimator_cjk_weighting():
    english_text = "This is a simple English sentence for testing token counts."
    chinese_text = "这是一个包含中文的水稻灌溉与施肥记录测试文本，用于检验汉字分词估算。"

    # English: ~len / 2.8 * 1.1
    eng_tokens = estimate_tokens_simple(english_text)
    assert 15 <= eng_tokens <= 30

    # Chinese: CJK heavy -> ~1 token per char
    cjk_tokens = estimate_tokens_simple(chinese_text)
    assert cjk_tokens >= len(chinese_text) * 0.95


# ── Redundancy 2: Subagent shim export completeness ───────────────────────────

def test_subagent_shim_exports():
    for symbol in ["AgentDefinition", "SubAgentManager", "SubAgentTask", "get_agent_definition"]:
        assert hasattr(top_subagent, symbol)


# ── Architectural Mismatch 1: Config defaults & get_agent_manager ─────────────

def test_subagent_manager_defaults_match_config():
    assert DEFAULTS["max_agent_depth"] == 3
    assert DEFAULTS["max_concurrent_agents"] == 3

    mgr = SubAgentManager()
    assert mgr.max_depth == 3
    assert mgr.max_concurrent == 3


def test_get_agent_manager_reads_config():
    custom_cfg = {"max_concurrent_agents": 4, "max_agent_depth": 2}
    with patch("jjkingcode.multi_agent.tools._agent_manager", None):
        mgr = get_agent_manager(custom_cfg)
        assert mgr.max_concurrent == 4
        assert mgr.max_depth == 2


# ── Architectural Mismatch 2: Parent state token accumulation & PlanningContext

def test_parent_state_token_accumulation_and_planning_context():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)
    parent_state = AgentState(total_input_tokens=100, total_output_tokens=50)

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        assert "[PlanningContext]" in prompt
        assert "圩田二号" in prompt
        state.total_input_tokens = 300
        state.total_output_tokens = 150
        state.messages.append({"role": "assistant", "content": "Plan verified"})
        yield TextChunk("Plan verified")

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        task = mgr.spawn(
            prompt="verify rice plan",
            config={},
            system_prompt="sys",
            parent_state=parent_state,
            context={"plot_name": "圩田二号", "target_yield": 650.0},
        )
        mgr.wait(task.id, timeout=5)

    assert task.status == "completed"
    assert task.total_input_tokens == 300
    assert task.total_output_tokens == 150
    assert task.result == "Plan verified"

    # Parent state accumulated sub-agent tokens
    assert parent_state.total_input_tokens == 400
    assert parent_state.total_output_tokens == 200


# ── Flexibility tests ─────────────────────────────────────────────────────────

def test_subagent_dynamic_tools_override():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)
    captured_config = {}

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        nonlocal captured_config
        captured_config = dict(config)
        state.messages.append({"role": "assistant", "content": "Done"})
        yield TextChunk("Done")

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        # Override builtin coder tools dynamically
        task = mgr.spawn(
            prompt="write plan",
            config={},
            system_prompt="sys",
            subagent_type="coder",
            tools=["Read", "AgriPreview"],
        )
        mgr.wait(task.id, timeout=5)

    assert task.status == "completed"
    assert captured_config.get("_allowed_tools") == ["Read", "AgriPreview"]


def test_subagent_custom_permission_handler():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)

    # Custom policy: only approve Read/Write, deny Bash
    def custom_policy(req):
        return not req.signature.startswith("Bash:")

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        req1 = PermissionRequest(description="run bash", signature="Bash:rm -rf")
        yield req1
        req2 = PermissionRequest(description="write report", signature="Write:/tmp/report.md")
        yield req2
        state.messages.append({"role": "assistant", "content": f"r1={req1.granted}, r2={req2.granted}"})

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        task = mgr.spawn(
            prompt="do actions",
            config={},
            system_prompt="sys",
            permission_handler=custom_policy,
        )
        mgr.wait(task.id, timeout=5)

    assert task.status == "completed"
    assert "r1=False, r2=True" in task.result


def test_subagent_structured_result_auto_extraction():
    mgr = SubAgentManager(max_concurrent=2, max_depth=3)

    def fake_agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        json_output = '```json\n{"crop": "rice", "yield_kg_mu": 620.5, "irrigation_days": [15, 30, 45]}\n```'
        state.messages.append({"role": "assistant", "content": json_output})
        yield TextChunk(json_output)

    with patch("jjkingcode.multi_agent.subagent._agent_run", side_effect=fake_agent_run):
        task = mgr.spawn("generate plan", {}, "sys")
        mgr.wait(task.id, timeout=5)

    assert task.status == "completed"
    assert task.structured_result == {
        "crop": "rice",
        "yield_kg_mu": 620.5,
        "irrigation_days": [15, 30, 45],
    }
    assert task.state is not None


def test_fanout_custom_map_reduce_prompts():
    from jjkingcode.multi_agent.fanout import fanout_summarize

    recorded_calls = []

    def mock_llm_call(sys_prompt, user_prompt):
        recorded_calls.append((sys_prompt, user_prompt))
        return "Custom domain summary"

    custom_map = "Custom Agronomy Map: extract nitrogen levels and growth stages."
    custom_reduce = "Custom Agronomy Reduce: unify agronomic findings into PoP."

    summary = fanout_summarize(
        text="A" * 5000,
        user_question="What are the soil parameters?",
        config={"auto_fanout_chunk_overlap_tokens": 50},
        llm_call=mock_llm_call,
        ctx_window=4000,
        max_subagents=2,
        map_system=custom_map,
        reduce_system=custom_reduce,
    )

    assert "Custom domain summary" in summary
    assert any(c[0] == custom_map for c in recorded_calls)
    assert any(c[0] == custom_reduce for c in recorded_calls)

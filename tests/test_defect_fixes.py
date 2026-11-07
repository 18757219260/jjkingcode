from __future__ import annotations

import json
import threading
import time
from unittest.mock import MagicMock

import pytest

from jjkingcode.core.agent import TextChunk, TurnDone
from jjkingcode.core import agent_runner
from jjkingcode.core import providers
from jjkingcode.common import jobs
from jjkingcode.core import compaction


# ── 1. agent_runner Token Accounting ──────────────────────────────────────────

def test_agent_runner_records_tokens(tmp_path, monkeypatch):
    """Verify that TurnDone events are accumulated and persisted by AgentRunner."""
    fake_log_dir = tmp_path / "agents" / "test_bot"
    fake_log_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(agent_runner.Path, "home", lambda: tmp_path)

    runner = agent_runner.AgentRunner(
        name="test_bot",
        template_content="test template",
        template_path="fake/path.md",
        args="",
        config={},
        send_fn=lambda text: None,
    )
    runner._log_dir = fake_log_dir

    def fake_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        yield TextChunk("Step 1 done")
        yield TurnDone(input_tokens=120, output_tokens=40)
        yield TextChunk("Step 2 done")
        yield TurnDone(input_tokens=80, output_tokens=30)
        runner.stop()

    monkeypatch.setattr("jjkingcode.core.agent.run", fake_run)

    runner._stop_event.clear()
    t = threading.Thread(target=runner._run_loop, daemon=True)
    t.start()
    t.join(timeout=3.0)

    assert len(runner._history) >= 1, "Expected at least 1 iteration record"
    rec = runner._history[0]
    assert rec.tokens_in == 200, f"Expected tokens_in=200, got {getattr(rec, 'tokens_in', None)}"
    assert rec.tokens_out == 70, f"Expected tokens_out=70, got {getattr(rec, 'tokens_out', None)}"

    # Verify persisted log.jsonl
    log_file = fake_log_dir / "log.jsonl"
    assert log_file.exists()
    entry = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry.get("tokens_in") == 200, f"Expected tokens_in in jsonl, got {entry}"
    assert entry.get("tokens_out") == 70, f"Expected tokens_out in jsonl, got {entry}"


def test_pipe_agent_runner_emits_tokens(tmp_path):
    """Verify _PipeAgentRunner._persist_record sends actual tokens over IPC."""
    sent_messages = []
    fake_chan = MagicMock()
    fake_chan.send = lambda msg: sent_messages.append(msg)

    runner = agent_runner._PipeAgentRunner(
        name="pipe_bot",
        template_content="test template",
        template_path="fake/path.md",
        args="",
        config={},
        send_fn=lambda text: None,
        chan=fake_chan,
    )
    runner._log_dir = tmp_path

    rec = agent_runner._IterationRecord(
        iteration=1,
        timestamp="2026-10-16T12:00:00",
        summary="Work done",
        status="ok",
        duration_s=1.5,
        tokens_in=350,
        tokens_out=120,
    )

    runner._persist_record(rec)

    done_msgs = [m for m in sent_messages if m.get("op") == "iteration_done"]
    assert len(done_msgs) == 1
    assert done_msgs[0].get("tokens_in") == 350, f"Expected 350, got {done_msgs[0].get('tokens_in')}"
    assert done_msgs[0].get("tokens_out") == 120, f"Expected 120, got {done_msgs[0].get('tokens_out')}"


# ── 2. providers OpenAI Client Caching ─────────────────────────────────────────

def test_providers_openai_client_caching(monkeypatch):
    """Verify stream_openai_compat leases client from _CLIENT_CACHE and reuses it."""
    providers._client_cache_clear()

    created_clients = []

    class DummyChatCompletions:
        def create(self, **kwargs):
            chunk = MagicMock()
            chunk.choices = [MagicMock()]
            chunk.choices[0].delta = MagicMock(content="hello", reasoning_content=None, tool_calls=None)
            chunk.choices[0].finish_reason = 'stop'
            chunk.usage = None
            return [chunk]

    class DummyOpenAI:
        def __init__(self, api_key=None, base_url=None, max_retries=None):
            assert max_retries == 0
            self.api_key = api_key
            self.base_url = base_url
            self.chat = MagicMock()
            self.chat.completions = DummyChatCompletions()
            self.closed = False
            created_clients.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr("openai.OpenAI", DummyOpenAI)

    # First call
    gen1 = providers.stream_openai_compat(
        api_key="test_key",
        base_url="https://api.example.com/v1",
        model="qwen-max",
        system="You are helpful.",
        messages=[{"role": "user", "content": "hi"}],
        tool_schemas=[],
        config={"_provider_name": "qwen"},
    )
    list(gen1)

    assert len(created_clients) == 1, "Expected 1 client created"
    c1 = created_clients[0]

    # Second call with same endpoint & key
    gen2 = providers.stream_openai_compat(
        api_key="test_key",
        base_url="https://api.example.com/v1",
        model="qwen-max",
        system="You are helpful.",
        messages=[{"role": "user", "content": "again"}],
        tool_schemas=[],
        config={"_provider_name": "qwen"},
    )
    list(gen2)

    assert len(created_clients) == 1, "Expected client to be reused from cache, not recreated"
    assert not c1.closed

    # When cache is cleared, client should be closed
    providers._client_cache_clear()
    assert c1.closed


# ── 3. jobs Concurrency Race Condition ────────────────────────────────────────

def test_jobs_add_step_concurrency_race(tmp_path, monkeypatch):
    """Verify concurrent add_step does not lose steps via Read-Modify-Write race."""
    from jjkingcode.daemon import schema
    db_file = tmp_path / "jobs_race.db"
    schema.set_db_path(db_file)
    schema.init_schema(db_file)

    job = jobs.create("Race test")
    orig_get = jobs.get

    def delayed_get(jid):
        res = orig_get(jid)
        time.sleep(0.01)  # simulate context switch during read-modify-write window
        return res

    monkeypatch.setattr(jobs, "get", delayed_get)

    def worker(idx):
        jobs.add_step(job.id, f"Tool_{idx}", f"preview_{idx}")

    t1 = threading.Thread(target=worker, args=(1,))
    t2 = threading.Thread(target=worker, args=(2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    updated = orig_get(job.id)
    assert updated is not None
    assert len(updated.steps) == 2, f"Race condition lost a step! Steps: {updated.steps}"


# ── 4. compaction Chinese Token Estimation ────────────────────────────────────

def test_compaction_chinese_token_estimation():
    """Verify estimate_tokens lowers divisor to 1.8~2.0 when text contains Chinese characters."""
    chinese_text = "今日在5号田块进行水稻拔节期施肥作业，施用尿素每亩15公斤，灌水深度保持在3厘米左右。"
    messages_cn = [{"role": "user", "content": chinese_text}]

    # In chars / 2.8: len(chinese_text) == 45 chars.
    # 45 / 2.8 ≈ 16.07 -> content_tokens = 16. Total ≈ (16 + 4) * 1.1 = 22.
    # In chars / 1.8: 45 / 1.8 = 25 -> content_tokens = 25. Total ≈ (25 + 4) * 1.1 = 31.
    tokens_cn = compaction.estimate_tokens(messages_cn)

    # For Chinese, estimate should reflect divisor <= 2.0 (i.e. significantly higher than 45/2.8)
    assert tokens_cn >= 28, f"Expected >= 28 tokens for Chinese sentence, got {tokens_cn}"

    # For pure English code, verify it retains the ~2.8 divisor
    english_code = "def calculate_matrix_norm(matrix):\n    return sum(abs(x) for x in matrix)\n"
    tokens_en = compaction.estimate_tokens([{"role": "user", "content": english_code}])
    raw_en_tokens = int((int(len(english_code) / 2.8) + 4) * 1.1)
    assert abs(tokens_en - raw_en_tokens) <= 2, f"English code token estimation diverged: {tokens_en} vs {raw_en_tokens}"


# ── 5. Tool Registry Cache Decoupling & Agri Invalidation ─────────────────────

def test_tool_cache_decoupling_cacheable_from_read_only():
    """Verify tool cache decouples read_only from cacheable: dynamic simulators/DB queries are not cached."""
    from jjkingcode.tools.registry import ToolDef, register_tool, execute_tool, clear_tool_cache

    clear_tool_cache()
    call_count = 0

    def dynamic_simulator(params, config):
        nonlocal call_count
        call_count += 1
        return f"simulation_seed_{call_count}"

    # Simulator marked read_only=True (does not edit filesystem), but cacheable=False
    tool_def = ToolDef(
        name="SimulateCropModel",
        schema={"name": "SimulateCropModel", "description": "sim", "input_schema": {"type": "object"}},
        func=dynamic_simulator,
        read_only=True,
        cacheable=False,
    )
    register_tool(tool_def)

    cfg = {"_session_id": "test_session", "model": "openai/gpt-4o-mini"}
    res1 = execute_tool("SimulateCropModel", {"plot_id": "plot_A"}, cfg)
    res2 = execute_tool("SimulateCropModel", {"plot_id": "plot_A"}, cfg)

    assert res1 == "simulation_seed_1"
    assert res2 == "simulation_seed_2", f"Stale cached result returned: {res2}"
    assert call_count == 2, f"Expected 2 executions for non-cacheable tool, got {call_count}"


def test_agri_write_tools_invalidate_tool_cache():
    """Verify agri write tools trigger tool cache invalidation."""
    from jjkingcode.tools.registry import ToolDef, register_tool, execute_tool, clear_tool_cache

    clear_tool_cache()
    db_reads = 0

    def query_plot(params, config):
        nonlocal db_reads
        db_reads += 1
        return f"plot_state_v{db_reads}"

    read_tool = ToolDef(
        name="QueryPlotCacheable",
        schema={"name": "QueryPlotCacheable", "description": "query", "input_schema": {"type": "object"}},
        func=query_plot,
        read_only=True,
        cacheable=True,
    )
    register_tool(read_tool)

    write_tool = ToolDef(
        name="AgriConfirmDraft",
        schema={"name": "AgriConfirmDraft", "description": "confirm", "input_schema": {"type": "object"}},
        func=lambda params, config: "draft_confirmed",
        read_only=False,
        invalidates_cache=True,
    )
    register_tool(write_tool)

    cfg = {"_session_id": "sess_1", "model": "openai/gpt-4o-mini"}
    r1 = execute_tool("QueryPlotCacheable", {"plot_id": "p1"}, cfg)
    assert r1 == "plot_state_v1"
    assert db_reads == 1

    # Same query should hit cache
    r2 = execute_tool("QueryPlotCacheable", {"plot_id": "p1"}, cfg)
    assert r2 == "plot_state_v1"
    assert db_reads == 1

    # Calling AgriConfirmDraft should invalidate cache
    execute_tool("AgriConfirmDraft", {"draft_id": "d1"}, cfg)

    # Next query should execute freshly and return updated state
    r3 = execute_tool("QueryPlotCacheable", {"plot_id": "p1"}, cfg)
    assert r3 == "plot_state_v2", f"AgriConfirmDraft failed to invalidate cache: got {r3}"
    assert db_reads == 2


def test_attachment_web_mutation_invalidates_tool_cache(tmp_path, monkeypatch):
    """The shared attachment write path invalidates cached tool queries."""
    from jjkingcode.tools.registry import ToolDef, register_tool, execute_tool, clear_tool_cache, _cache

    clear_tool_cache()
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "agri"))

    # Populate tool cache with a query result
    read_tool = ToolDef(
        name="CachedPlotData",
        schema={"name": "CachedPlotData", "description": "data", "input_schema": {"type": "object"}},
        func=lambda p, c: "old_plot_data",
        read_only=True,
        cacheable=True,
    )
    register_tool(read_tool)
    cfg = {"_session_id": "sess_web", "model": "openai/gpt-4o-mini"}
    execute_tool("CachedPlotData", {"id": "1"}, cfg)
    assert len(_cache) > 0, "Expected cache to contain entry"

    # Web mutating action invalidates tool cache
    from jjkingcode.web.attachment_routes import route as route_attachments
    response = route_attachments(
        method="POST",
        path="/api/attachments",
        query="",
        body={"session_id": "sess_web", "filename": "field.txt", "content_type": "text/plain", "data_base64": "dGVzdA=="},
        uid="user1",
        get_session_config=lambda uid, sid: {"model": "openai/gpt-4o-mini"},
    )
    assert response.status == 200, f"Mutation failed: {response.body.decode('utf-8', 'ignore')}"
    assert len(_cache) == 0, "Expected Web mutation to invalidate tool_registry cache"


# ── 6. Version Resolution Deduplication and Priority Alignment ─────────────────

def test_version_resolution_prioritizes_pyproject_toml_over_metadata(tmp_path, monkeypatch):
    """Verify _read_version prioritizes pyproject.toml (single source of truth) over installed metadata."""
    import jjkingcode
    from pathlib import Path

    fake_toml = tmp_path / "pyproject.toml"
    fake_toml.write_text('[project]\nname = "jjkingcode"\nversion = "2.0.0"\n', encoding="utf-8")

    orig_path = Path

    class FakePath:
        def __init__(self, *args, **kwargs):
            self._path = orig_path(*args, **kwargs)

        def resolve(self):
            return self

        @property
        def parent(self):
            return self

        def __truediv__(self, other):
            if other == "pyproject.toml":
                return fake_toml
            return self._path / other

    monkeypatch.setattr("jjkingcode.Path", FakePath)
    monkeypatch.setattr("importlib.metadata.version", lambda pkg: "1.0.0")

    version = jjkingcode._read_version()
    assert version == "2.0.0", f"Expected pyproject.toml version '2.0.0', got '{version}'"


def test_cli_version_is_consistent_with_jjkingcode_version():
    """Verify cli.VERSION is imported from jjkingcode rather than independently computed."""
    import jjkingcode
    try:
        from jjkingcode import cli
    except ImportError:
        pytest.skip("cli has been pruned")

    assert cli.VERSION == jjkingcode.VERSION
    assert cli.VERSION == jjkingcode.__version__


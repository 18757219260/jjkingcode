"""Unit tests verifying fixes for daemon defects (Part 6)."""
from __future__ import annotations

import io
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest


# ── Defect 1: agent.resume budget_overrides propagation ───────────────────────────

def test_agent_resume_passes_budget_overrides_to_supervisor(monkeypatch):
    """agent_resume RPC must pass budget_overrides to runner_supervisor.resume."""
    from jjkingcode.daemon import agent_methods, runner_supervisor

    captured = {}

    def fake_resume(name, budget_overrides=None):
        captured["name"] = name
        captured["budget_overrides"] = budget_overrides
        return True

    monkeypatch.setattr(runner_supervisor, "resume", fake_resume)

    registry = MagicMock()
    registered = {}
    registry.register.side_effect = lambda name, fn: registered.update({name: fn})

    daemon_state = MagicMock()
    daemon_state.config = {}

    agent_methods.register(registry, daemon_state)
    resume_fn = registered["agent.resume"]

    res = resume_fn({
        "name": "r1",
        "budget_overrides": {"session_token_budget": 500_000, "session_cost_budget": 5.0},
    }, None)

    assert res["resumed"] is True
    assert captured["name"] == "r1"
    assert captured["budget_overrides"] == {
        "session_token_budget": 500_000,
        "session_cost_budget": 5.0,
    }


def test_runner_supervisor_resume_sends_budget_overrides(monkeypatch):
    """runner_supervisor.resume must include budget_overrides in the IPC frame."""
    from jjkingcode.daemon import runner_supervisor

    fake_chan = MagicMock()
    fake_handle = MagicMock()
    fake_handle.is_alive.return_value = True
    fake_handle.chan = fake_chan

    monkeypatch.setattr(runner_supervisor, "get", lambda name: fake_handle if name == "r1" else None)

    ok = runner_supervisor.resume("r1", budget_overrides={"session_token_budget": 300_000})
    assert ok is True
    fake_chan.send.assert_called_once_with({
        "op": "resume",
        "budget_overrides": {"session_token_budget": 300_000},
    })


def test_agent_runner_subprocess_updates_config_on_resume(monkeypatch, tmp_path):
    """Subprocess runner control loop must update self._config when resume contains budget_overrides."""
    import sys
    from jjkingcode.core import agent_runner

    class DummyChannel:
        def __init__(self, messages):
            self._messages = list(messages)
            self.sent = []

        def recv(self, timeout=None):
            if self._messages:
                return self._messages.pop(0)
            raise agent_runner.IpcReadTimeout("no more messages")

        def send(self, msg):
            self.sent.append(msg)

    chan = DummyChannel([
        {"op": "init", "payload": {"name": "test_r", "template": "dummy", "config": {"session_token_budget": 100}}},
        {"op": "resume", "budget_overrides": {"session_token_budget": 999_999, "session_cost_budget": 42.0}},
        {"op": "stop"},
    ])

    monkeypatch.setattr(sys, "argv", ["agent_runner", "--pipe", "--name", "test_r"])
    monkeypatch.setattr(agent_runner, "load_template", lambda name: ("dummy content", "dummy.md"))

    saved_runner = []
    real_pipe_runner = agent_runner._PipeAgentRunner

    def capture_runner(*args, **kwargs):
        r = real_pipe_runner(*args, **kwargs)
        # Avoid running full agent loop
        r._run_loop = lambda: r._resume_event.wait(timeout=1.0)
        saved_runner.append(r)
        return r

    monkeypatch.setattr(agent_runner, "_PipeAgentRunner", capture_runner)
    from jjkingcode.daemon import runner_ipc
    monkeypatch.setattr(runner_ipc, "JsonLineChannel", lambda *a, **kw: chan)

    ret = agent_runner._pipe_main()
    assert ret == 0
    assert len(saved_runner) == 1
    runner = saved_runner[0]
    assert runner._config["session_token_budget"] == 999_999
    assert runner._config["session_cost_budget"] == 42.0


# ── Defect 2: bridge_supervisor module existence & notify error ──────────────────

def test_bridge_supervisor_module_and_notify_graceful():
    """daemon.bridge_supervisor exists, list_all returns list, and notify returns bool without error."""
    from jjkingcode.daemon import bridge_supervisor as bs

    assert hasattr(bs, "list_all")
    assert hasattr(bs, "notify")
    assert isinstance(bs.list_all(), list)
    # notify returns False if bridge target is not active
    delivered = bs.notify("tg:123", "test notification")
    assert delivered is False


def test_runner_supervisor_notify_does_not_set_import_error(monkeypatch):
    """When a runner sends notify, handle.error is not set to ImportError."""
    from jjkingcode.daemon import runner_supervisor

    handle = MagicMock()
    handle.error = ""
    handle.name = "r1"

    # Simulate handling notify frame in _reader_loop logic
    msg = {"op": "notify", "text": "hello from runner", "bridge": "*"}
    text = msg.get("text") or msg.get("msg") or ""
    target = str(msg.get("bridge", "*") or "*")

    delivered = False
    if text:
        try:
            from jjkingcode.daemon import bridge_supervisor as _bs
            delivered = _bs.notify(target, str(text))
        except Exception as e:
            handle.error = f"notify: {type(e).__name__}: {e}"[:512]
            delivered = False

    assert "ImportError" not in handle.error
    assert delivered is False


# ── Defect 3: runner_ipc oversized line and buffer contamination ─────────────────

def test_runner_ipc_oversized_line_drain_and_recovery():
    """When an oversized line (> max_line_bytes) arrives, it drains up to newline and doesn't pollute next read."""
    import os
    from jjkingcode.daemon.runner_ipc import JsonLineChannel

    r_fd, w_fd = os.pipe()
    r_file = os.fdopen(r_fd, "rb", buffering=0)
    w_file = os.fdopen(w_fd, "wb", buffering=0)

    try:
        chan = JsonLineChannel(r_file, w_file, max_line_bytes=50)

        # Write first chunk without newline (80 bytes > 50 bytes max_line_bytes)
        w_file.write(b"K" * 80)

        # First recv should detect oversized line
        with pytest.raises(ValueError, match="exceed|invalid"):
            chan.recv(timeout=1.0)

        # Now write the rest of the oversized line with newline, followed by a valid message
        w_file.write(b"K" * 40 + b"\n" + b'{"op": "subsequent"}\n')

        # Second recv MUST NOT see leftover 'K's; it must cleanly parse the next message!
        msg = chan.recv(timeout=1.0)
        assert msg == {"op": "subsequent"}
    finally:
        chan.close()


# ── Defect 4: schema close_conn & server request cleanup ─────────────────────────

def test_schema_close_conn_cleans_thread_local():
    """schema.close_conn closes and clears _local.conn."""
    from jjkingcode.daemon import schema

    conn = schema.get_conn()
    assert conn is not None
    assert schema._local.conn is conn

    schema.close_conn()
    assert getattr(schema._local, "conn", None) is None


def test_daemon_request_handler_finish_closes_db_conn():
    """DaemonRequestHandler.finish invokes schema.close_conn to prevent thread-local leak."""
    from jjkingcode.daemon import schema, server

    # Open a connection in current thread
    conn = schema.get_conn()
    assert schema._local.conn is not None

    handler = server.DaemonRequestHandler.__new__(server.DaemonRequestHandler)
    handler.wfile = MagicMock()
    handler.wfile.closed = False
    handler.rfile = MagicMock()
    # Call finish() on handler
    handler.finish()

    assert getattr(schema._local, "conn", None) is None

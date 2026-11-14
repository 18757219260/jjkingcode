"""Permission causes remain distinct without executing a denied operation."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from jjkingcode.core import agent, runtime
from jjkingcode.tools import registry
from jjkingcode.web import api


@pytest.mark.parametrize("reason,expected", [
    ("timeout", "permission request timed out"),
    ("cancelled", "operation cancelled before execution"),
    ("rejected", "user rejected this operation"),
    ("", "user rejected this operation"),
])
def test_native_denial_reason_is_returned_without_running_tool(tmp_path, monkeypatch, reason, expected):
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    effects = []
    registry.register_tool(registry.ToolDef(
        name="PermissionReasonProbe", schema={"name": "PermissionReasonProbe", "description": "permission regression",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
        func=lambda params, config: effects.append("executed") or "executed",
        read_only=False, profiles=frozenset({"full"}), cacheable=False))
    events = []
    config = {"permission_mode": "manual", "tool_profile": "full", "allowed_root": str(tmp_path), "log_level": "off"}
    for event in agent.run_tool_call("PermissionReasonProbe", {}, config):
        if isinstance(event, agent.PermissionRequest):
            event.granted = False
            event.denial_reason = reason
        events.append(event)
    assert any(isinstance(event, agent.PermissionRequest) for event in events)
    result = next(event for event in events if isinstance(event, agent.ToolEnd))
    assert result.permitted is False and result.status == "denied"
    assert expected in result.result
    assert effects == []


@pytest.mark.parametrize("outcome,reason,granted", [
    ("timeout", "timeout", False),
    ("cancelled_before_wait", "cancelled", False),
    ("cancelled_at_wait_boundary", "cancelled", False),
    ("cancelled_response", "cancelled", False),
    ("rejected", "rejected", False),
    ("granted", "", True),
])
def test_web_permission_wait_preserves_actual_cause(monkeypatch, outcome, reason, granted):
    sid = "permission-cause-" + outcome
    ctx = runtime.get_session_ctx(sid)
    cancel = threading.Event()
    emitted = []
    if outcome == "cancelled_before_wait":
        cancel.set()

    class ControlledWait:
        def wait(self, timeout):
            assert timeout == 300
            if outcome in {"cancelled_at_wait_boundary", "cancelled_response"}:
                cancel.set()
            ctx.web_input_value = "y" if outcome == "granted" else "n"
            return outcome not in {"timeout", "cancelled_at_wait_boundary"}

    monkeypatch.setattr(api, "threading", SimpleNamespace(Event=ControlledWait))
    session = SimpleNamespace(session_id=sid, _cancel_event=cancel, _active_run={"id": "demo-run"},
                              _pending_permission=None, _broadcast=emitted.append)
    event = agent.PermissionRequest(description="bounded demo operation")
    try:
        api.ChatSession._await_permission(session, event)
        assert event.granted is granted
        assert event.denial_reason == reason
        timeout_notices = [message for message in emitted if message.type == "error"]
        assert bool(timeout_notices) is (outcome == "timeout")
        assert session._pending_permission is None
        assert ctx.web_input_event is None and ctx.web_input_id == "" and ctx.web_input_value == ""
    finally:
        runtime.release_session_ctx(sid)

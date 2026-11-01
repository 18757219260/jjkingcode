"""Public protocol and snapshot barriers without a network or model provider."""
from __future__ import annotations

import copy
import json
import queue
import threading

import pytest
from pydantic import ValidationError

from test_agri_web import web
from jjkingcode.web import api, db
from jjkingcode.web.asgi_bridge import ChatSessionBridge
from jjkingcode.web.protocol import (
    ClientApproveCmd, ClientPromptCmd, ClientSubscribeCmd, SERVER_EVENT,
    parse_client_message,
)


def subscribe_command(sid):
    return ClientSubscribeCmd(type="subscribe", session_id=sid, csrf_token="offline-csrf-token-123456")


@pytest.mark.parametrize("changes", [
    {"user_id": 7}, {"cwd": "/tmp"}, {"granted": "true"},
])
def test_client_protocol_rejects_untrusted_and_coerced_fields(changes):
    command = {"type": "approve", "session_id": "s", "run_id": "r",
               "request_id": "request", "granted": False, **changes}
    with pytest.raises(ValidationError):
        parse_client_message(command)


@pytest.mark.parametrize("payload", [
    {"session_id": "s"},
    {"type": "subscribe", "session_id": "s"},
    {"type": "prompt", "session_id": "s", "request_key": "x"},
    {"type": "stop", "session_id": "s"},
    {"type": "subscribe", "session_id": "s", "csrf_token": "valid-long-csrf-token", "event_cursor": True},
])
def test_client_protocol_requires_explicit_command_identity(payload):
    with pytest.raises(ValidationError):
        parse_client_message(payload)


def test_false_approval_remains_a_boolean():
    command = parse_client_message({"type": "approve", "session_id": "s", "run_id": "r",
                                    "request_id": "request", "granted": False})
    assert isinstance(command, ClientApproveCmd) and command.granted is False


def test_snapshot_does_not_expose_model_only_content(web):
    chat = web.session
    chat._append_msg({"role": "user", "content": "短显示"}, model_content="PRIVATE_MODEL_ONLY_FACT")
    bridge = ChatSessionBridge(chat)
    try:
        snapshot = bridge.subscribe_snapshot(subscribe_command(chat.session_id))
        SERVER_EVENT.validate_python(snapshot)
        assert snapshot["type"] == "ui_snapshot"
        assert snapshot["data"]["messages"][0]["content"] == "短显示"
        assert "PRIVATE_MODEL_ONLY_FACT" not in json.dumps(snapshot)
        assert "model_content" not in json.dumps(snapshot)
    finally:
        bridge.unsubscribe()
    assert chat._subscribers == []


def test_message_event_uses_safe_content_and_correlates_request(web):
    bridge = ChatSessionBridge(web.session)
    try:
        bridge.subscribe_snapshot(subscribe_command(web.sid))
        web.session._append_msg({"role": "user", "content": "短文本与附件文件名"},
                                model_content="PRIVATE_FULL_ATTACHMENT", request_key="message-echo-key")
        event = bridge.poll()
        assert event["type"] == "message"
        assert event["data"]["request_key"] == "message-echo-key"
        assert event["data"]["message"]["id"]
        assert "PRIVATE_FULL_ATTACHMENT" not in json.dumps(event)
    finally:
        bridge.unsubscribe()


def test_saved_answer_and_live_delta_are_not_shown_twice(web):
    chat = web.session
    chat._append_msg({"role": "user", "content": "hello"})
    chat._broadcast(api.ChatEvent("text_chunk", {"text": "answer"}))
    before = chat.get_ui_snapshot()
    assert before["current_output"] == "answer"
    chat._append_msg({"role": "assistant", "content": "answer"})
    after = chat.get_ui_snapshot()
    assert after["current_output"] == ""
    assert after["messages"][-1]["content"] == "answer"
    assert after["messages"][-1]["id"] == before["current_message_id"]


def test_large_live_output_is_bounded_and_marked(web):
    chat = web.session
    chat._append_msg({"role": "user", "content": "hello"})
    chat._broadcast(api.ChatEvent("text_chunk", {"text": "a" * (160 * 1024) + "END"}))
    snapshot = chat.get_ui_snapshot()
    assert len(snapshot["current_output"]) == 128 * 1024
    assert snapshot["current_output"].endswith("END")
    assert snapshot["truncated"] is True


def test_subscribe_snapshot_has_no_publish_gap(web, monkeypatch):
    chat = web.session
    entered, release, published = threading.Event(), threading.Event(), threading.Event()
    state = chat.active_run_state

    def blocked_state():
        entered.set()
        assert release.wait(5)
        return state()

    monkeypatch.setattr(chat, "active_run_state", blocked_state)
    result, errors = [], []

    def attach():
        try:
            result.append(chat.subscribe_snapshot())
        except BaseException as exc:
            errors.append(exc)

    def publish():
        chat._broadcast(api.ChatEvent("text_chunk", {"text": "AFTER_BARRIER"}))
        published.set()

    subscriber = threading.Thread(target=attach)
    subscriber.start()
    assert entered.wait(3)
    producer = threading.Thread(target=publish)
    producer.start()
    assert not published.wait(.05)
    release.set()
    subscriber.join(3)
    producer.join(3)
    assert not subscriber.is_alive() and not producer.is_alive()
    assert errors == []
    events, snapshot = result[0]
    try:
        event = events.get(timeout=1)
        assert event.data["event_cursor"] == snapshot["event_cursor"] + 1
        assert event.data["text"] == "AFTER_BARRIER"
        assert "AFTER_BARRIER" not in snapshot["current_output"]
    finally:
        chat.unsubscribe(events)


def test_bridge_keeps_native_payload_immutable_and_filters_private_thinking(web):
    bridge = ChatSessionBridge(web.session)
    source = api.ChatEvent("thinking_chunk", {"text": "PRIVATE_REASONING", "session_id": web.sid,
        "event_stream": web.session._event_stream, "event_cursor": 1})
    before = copy.deepcopy(source.data)
    formatted = bridge.format_event(source)
    assert source.data == before
    assert "PRIVATE_REASONING" not in json.dumps(formatted)
    assert formatted["data"]["text"]


def test_native_permission_does_not_require_invented_tool_name(web):
    bridge = ChatSessionBridge(web.session)
    event = api.ChatEvent("permission_request", {
        "description": "确认保存", "request_id": "request", "run_id": None,
        "session_id": web.sid, "event_cursor": 1, "event_stream": web.session._event_stream,
    })
    assert bridge.format_event(event)["data"]["request_id"] == "request"


def test_tool_end_preserves_denied_status(web):
    bridge = ChatSessionBridge(web.session)
    event = api.ChatEvent("tool_end", {"name": "Bash", "tool_call_id": "call-1",
        "permitted": False, "result": "Denied", "event_cursor": 1,
        "event_stream": web.session._event_stream})
    assert bridge.format_event(event)["data"]["permitted"] is False


def test_subscriber_gap_is_not_silently_accepted(web):
    bridge = ChatSessionBridge(web.session)
    try:
        bridge.subscribe_snapshot(subscribe_command(web.sid))
        bridge._event_queue.put(api.ChatEvent("status", {"state": "idle", "event_cursor": bridge.cursor + 2}))
        with pytest.raises(RuntimeError, match="gap"):
            bridge.poll()
    finally:
        bridge.unsubscribe()


def test_idle_runtime_expiry_retains_sqlite_history_and_rehydrates(web):
    import time
    chat = web.session
    chat._append_msg({"role": "user", "content": "保留的短显示"}, model_content="PRIVATE_REHYDRATION_FACT")
    bridge = ChatSessionBridge(chat)
    chat.last_active = time.monotonic() - 1900
    api.reap_stale_chat_sessions()
    assert web.sid not in api._chat_sessions
    assert db.repo.get_session(web.sid, web.uid) is not None
    assert db.repo.get_messages(web.sid)[0]["content"] == "保留的短显示"
    restored = api.get_chat_session(web.sid, web.uid, chat.config)
    try:
        assert restored is not chat
        assert restored._agent_state.messages[0]["content"] == "PRIVATE_REHYDRATION_FACT"
        with pytest.raises(Exception, match="运行实例已变化"):
            bridge.handle_command(ClientPromptCmd(type="prompt", session_id=web.sid,
                prompt="must not execute", request_key="expired-instance-key"))
        assert restored.is_idle()
    finally:
        restored.cleanup()


def test_reaper_never_expires_a_busy_runtime(web):
    import time
    chat = web.session
    chat.last_active = time.monotonic() - 1900
    chat._busy.set()
    try:
        api.reap_stale_chat_sessions()
        assert api._chat_sessions[web.sid] is chat
        assert not chat._closing
        assert db.repo.get_session(web.sid, web.uid)
    finally:
        chat._busy.clear()


def test_explicit_clear_resets_live_view_and_only_owned_history(web):
    chat = web.session
    chat._append_msg({"role": "user", "content": "owner"}, model_content="PRIVATE_OWNER")
    web_other = api._chat_sessions[web.visitor_sid]
    web_other._append_msg({"role": "user", "content": "visitor"})
    chat._broadcast(api.ChatEvent("text_chunk", {"text": "OLD_LIVE_OUTPUT"}))
    bridge = ChatSessionBridge(chat)
    try:
        bridge.subscribe_snapshot(subscribe_command(web.sid))
        chat.clear_messages()
        event = bridge.poll()
        assert event["type"] == "history_reset" and event["data"] == {}
        snapshot = chat.get_ui_snapshot()
        assert snapshot["messages"] == [] and snapshot["current_output"] == ""
        assert snapshot["current_message_id"] is None
        assert db.repo.get_model_messages(web.sid, web.uid) == []
        assert db.repo.get_messages(web.visitor_sid)[0]["content"] == "visitor"
    finally:
        bridge.unsubscribe()


def test_command_cannot_target_another_session(web):
    bridge = ChatSessionBridge(web.session)
    command = ClientPromptCmd(type="prompt", session_id=web.visitor_sid,
                              prompt="hello", request_key="cross-session-key")
    with pytest.raises(Exception, match="会话不存在"):
        bridge.handle_command(command)
    assert web.session.is_idle()

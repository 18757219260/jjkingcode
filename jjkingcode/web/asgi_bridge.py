"""One owned native session subscription; this module never schedules an Agent."""
from __future__ import annotations

import copy
import queue
from typing import get_args

from jjkingcode.common.media import MediaError
from . import db
from .api import ChatEvent, ChatSession, get_chat_session
from .protocol import (
    ActionResultEvent, ClientApproveCmd, ClientCommand, ClientPingCmd,
    ClientPromptCmd, ClientStopCmd, ClientSubscribeCmd, ErrorEvent,
    PromptAcceptedEvent, RunStateEvent, SERVER_EVENT, ServerEvent,
    UiSnapshotData, UiSnapshotEvent, WatermarkEvent,
)
from .workspace import public_text

_EVENT_TYPES = {model.model_fields["type"].default: model
                for model in get_args(get_args(ServerEvent)[0])}


class ChatSessionBridge:
    def __init__(self, session: ChatSession):
        self.session = session
        self._event_queue: queue.Queue | None = None
        self.cursor = 0

    def assert_current(self) -> None:
        if get_chat_session(self.session.session_id, self.session.user_id) is not self.session \
                or self.session._closing:
            raise MediaError("会话运行实例已变化，请重新连接。", code="session_instance_changed", status=409)

    def _envelope(self, event_type: str, data: dict, **metadata) -> dict:
        return SERVER_EVENT.validate_python({
            "type": event_type, "session_id": self.session.session_id,
            "event_stream": self.session._event_stream,
            "event_cursor": None, "data": data, **metadata,
        }).model_dump(mode="json")

    def subscribe_snapshot(self, command: ClientSubscribeCmd, *, wakeup=None) -> dict:
        if command.session_id != self.session.session_id:
            raise MediaError("会话不存在", status=404)
        return self.attach(
            command.pending_request_keys,
            after_cursor=command.event_cursor,
            event_stream=command.event_stream,
            wakeup=wakeup,
        )

    def attach(self, pending_request_keys: list[str] | None = None, *,
               after_cursor: int | None = None, event_stream: str | None = None,
               wakeup=None) -> dict:
        """Attach an already owner-checked HTTP or WebSocket transport."""
        self.assert_current()
        if self._event_queue is not None:
            raise RuntimeError("subscription already attached")
        self._event_queue, snapshot = self.session.subscribe_snapshot(
            after_cursor=after_cursor, event_stream=event_stream, wakeup=wakeup,
        )
        try:
            snapshot["acknowledged_keys"] = [key for key in pending_request_keys or []
                if db.repo.find_run_request(self.session.user_id, self.session.session_id, key)]
            snapshot = {key: snapshot[key] for key in UiSnapshotData.model_fields if key in snapshot}
            validated = UiSnapshotData.model_validate(snapshot)
            with self._event_queue.mutex:
                first = self._event_queue.queue[0] if self._event_queue.queue else None
            if first is not None and isinstance(first.data.get("event_cursor"), int):
                self.cursor = first.data["event_cursor"] - 1
            else:
                self.cursor = validated.event_cursor
            return self._envelope("ui_snapshot", validated.model_dump(mode="json"),
                event_cursor=validated.event_cursor, event_stream=validated.event_stream,
                run_id=validated.state.run_id, run_sequence=validated.state.run_sequence)
        except BaseException:
            self.unsubscribe()
            raise

    def get_snapshot(self, pending_request_keys: list[str] | None = None) -> dict:
        self.assert_current()
        raw = self.session.get_ui_snapshot()
        raw["acknowledged_keys"] = [key for key in pending_request_keys or []
            if db.repo.find_run_request(self.session.user_id, self.session.session_id, key)]
        data = UiSnapshotData.model_validate({key: raw[key] for key in UiSnapshotData.model_fields if key in raw})
        return self._envelope("ui_snapshot", data.model_dump(mode="json"),
            event_cursor=data.event_cursor, run_id=data.state.run_id,
            run_sequence=data.state.run_sequence)

    def get_run_state(self) -> dict:
        state = self.session.active_run_state()
        return self._envelope("run_state", {"session_id": self.session.session_id, **state})

    def unsubscribe(self) -> None:
        if self._event_queue is not None:
            self.session.unsubscribe(self._event_queue)
            self._event_queue = None

    def has_pending(self) -> bool:
        return self._event_queue is not None and not self._event_queue.empty()

    def _consume_event(self, event: ChatEvent) -> dict:
        cursor = event.data.get("event_cursor")
        if not isinstance(cursor, int) or cursor != self.cursor + 1:
            raise RuntimeError("native event stream has a gap; resynchronization required")
        result = self.format_event(event)
        self.cursor = cursor
        return result

    def poll_nowait(self) -> dict | None:
        self.assert_current()
        if self._event_queue is None:
            raise RuntimeError("subscription not attached")
        try:
            event = self._event_queue.get_nowait()
        except queue.Empty:
            return None
        return self._consume_event(event)

    def poll(self) -> dict | None:
        self.assert_current()
        if self._event_queue is None:
            raise RuntimeError("subscription not attached")
        try:
            event = self._event_queue.get(timeout=0.25)
        except queue.Empty:
            return None
        return self._consume_event(event)

    def watermark(self) -> dict:
        head, _ = self.session.event_checkpoint()
        return self._envelope("watermark", {"head_cursor": head})

    def format_event(self, event: ChatEvent) -> dict:
        """Whitelist public fields and validate; never mutate the shared native event."""
        source = copy.deepcopy(event.data)
        model = _EVENT_TYPES.get(event.type)
        if model is None:
            raise ValueError(f"unregistered native Web event: {event.type}")
        payload_model = model.model_fields["data"].annotation
        payload = {key: source[key] for key in payload_model.model_fields if key in source}
        if event.type == "thinking_chunk":
            payload = {"text": source.get("text") or ""}
        elif event.type == "text_chunk":
            payload["message_id"] = source.get("message_id") or f"{source.get('run_id') or self.session.session_id}:assistant"
        elif event.type == "tool_end":
            payload["result"] = source.get("result") or ""
        elif event.type == "permission_request":
            payload["session_id"] = self.session.session_id
        return self._envelope(event.type, payload, ts=event.ts,
            event_stream=source.get("event_stream", self.session._event_stream),
            event_cursor=source.get("event_cursor"), run_id=source.get("run_id"),
            run_sequence=source.get("run_sequence"))

    def handle_command(self, command: ClientCommand) -> dict:
        self.assert_current()
        if command.session_id != self.session.session_id or not db.repo.get_session(
                command.session_id, self.session.user_id):
            raise MediaError("会话不存在", status=404)
        if isinstance(command, ClientPingCmd):
            return self.watermark()
        if isinstance(command, ClientPromptCmd):
            try:
                if command.prompt.startswith("/") and not self.session.is_idle():
                    raise MediaError("此会话有活动任务，请先等待结束或停止", status=409)
                accepted = self.session.submit_prompt(command.prompt,
                    attachment_ids=command.attachment_ids, skill_name=command.skill_name,
                    request_key=command.request_key,
                    **({"file_refs": command.file_refs} if command.file_refs else {}),
                    **({"map_context": command.map_context} if command.map_context is not None else {}))
                state = self.session.active_run_state()
                return self._envelope("prompt_accepted", {
                    "accepted": accepted, "session_id": self.session.session_id,
                    "request_key": command.request_key,
                    "run_id": self.session.accepted_run_id(command.request_key) if accepted else None,
                    "busy": state["busy"], "active_run_id": state["run_id"],
                    "run_status": state["run_status"], "run_sequence": state["run_sequence"],
                })
            except MediaError as exc:
                existing = db.repo.find_run_request(self.session.user_id,
                    self.session.session_id, command.request_key)
                return self._envelope("error", {
                    "message": public_text(exc.message, 1000), "code": exc.code,
                    "request_key": command.request_key,
                    "delivery": "unknown" if existing else "rejected",
                })
        if isinstance(command, ClientApproveCmd):
            ok = self.session.approve_permission(command.granted, command.request_id,
                run_id=command.run_id, match_run_id=True)
            return self._envelope("action_result", {
                "action": "approve", "ok": ok, "run_id": command.run_id,
                "request_id": command.request_id,
                "message": "" if ok else "审批已结束或不再属于此任务。",
            })
        if isinstance(command, ClientStopCmd):
            ok = self.session.request_stop(run_id=command.run_id, match_run_id=True)
            return self._envelope("action_result", {
                "action": "stop", "ok": bool(ok), "run_id": command.run_id,
                "message": "" if ok else "此任务已结束或不再是当前任务。",
            })
        raise ValueError("unsupported client command")

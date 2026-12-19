"""Best-effort, bounded execution metadata; never a private conversation transcript.

The native Agent remains the execution/state authority. Traces contain timings,
identifiers and usage only: no prompts, reasoning, config, tool payloads or tokens.
Old trace files are sanitized on read, not rewritten or silently removed.
"""
from __future__ import annotations

import json
import math
import os
import re
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator


MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_RECORD_BYTES = 8192
MAX_EVENTS = 5000
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:/@-]{1,200}\Z")
_EVENTS = {
    "turn/start", "request/header", "assistant/message", "tool/call",
    "tool/result", "approval/asked", "approval/decided", "compaction/summary", "turn/end",
}


def get_default_trace_dir() -> Path:
    """Return a path without creating storage during session reads/hydration."""
    return Path(os.environ.get("JJKINGCODE_HOME", Path.home() / ".jjkingcode")) / "traces"


def _identifier(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else default


def _number(value: Any) -> int | float:
    if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 10**15:
        return value
    return 0


def _metadata(event_type: str, data: dict) -> dict:
    """Allowlist at both write and read boundaries, including legacy records."""
    clean = {key: int(_number(data[key])) for key in ("turn", "step") if key in data}
    for key in ("call_id", "id", "name", "tool_name", "model"):
        if key in data:
            clean[key] = _identifier(data[key])
    if event_type == "turn/start":
        clean["input_chars"] = int(_number(data.get("input_chars", len(data.get("input", "")))))
    elif event_type == 'request/header':
        from jjkingcode.core.request_metrics import COUNTS, SECTIONS
        clean.update({key: _number(data[key]) for key in COUNTS if key in data})
        if 'skill' in data:
            clean['skill'] = _identifier(data['skill'])
        if data.get('status') in ('completed', 'failed', 'retried', 'interrupted'):
            clean['status'] = data['status']
        for key in ('tools_hash', 'system_hash'):
            if isinstance(data.get(key), str) and re.fullmatch('[0-9a-f]{24}', data[key]):
                clean[key] = data[key]
        if isinstance(data.get('sections'), dict):
            clean['sections'] = {key: value for key, value in data['sections'].items()
                                 if key in SECTIONS and isinstance(value, str) and re.fullmatch('[0-9a-f]{24}', value)}
    elif event_type == "assistant/message":
        clean["output_chars"] = int(_number(data.get("output_chars", len(data.get("content", "")))))
        usage = data.get("usage")
        clean["usage"] = {key: int(_number(usage.get(key))) for key in
                          ("in_tokens", "out_tokens", "reasoning_tokens", "cache_read", "cache_write")} if isinstance(usage, dict) else {}
        metrics = data.get("metrics")
        clean["metrics"] = {key: _number(metrics.get(key)) for key in ("ttft_ms", "decode_ms")} if isinstance(metrics, dict) else {}
        # Tool parameters are captured nowhere; only the number of declarations.
        clean["tool_call_count"] = int(_number(data.get("tool_call_count", len(data.get("tool_calls", [])))))
    elif event_type == "tool/call":
        clean["requires_approval"] = data.get("requires_approval") is True
    elif event_type == "tool/result":
        clean.update({key: _number(data.get(key)) for key in ("duration_ms", "output_chars")})
        clean["status"] = data.get("status") if data.get("status") in {"success", "error", "denied", "not_executed", "pending_approval"} else "unknown"
        clean["exit_code"] = data.get("exit_code") if type(data.get("exit_code")) is int else None
        clean["truncated"] = data.get("truncated") is True
        clean["cached"] = data.get("cached") is True
    elif event_type == "approval/asked":
        clean["expires_at"] = _number(data.get("expires_at"))
    elif event_type == "approval/decided":
        clean["outcome"] = data.get("outcome") if data.get("outcome") in {"allowed-once", "rejected", "expired", "cancelled"} else "unknown"
    elif event_type == "compaction/summary":
        clean.update({key: _number(data.get(key)) for key in ("before_tokens", "after_tokens", "saved_tokens")})
    elif event_type == "turn/end":
        reason = data.get("reason") or {}
        kind = reason.get("kind") if isinstance(reason, dict) else None
        clean["reason"] = {"kind": kind if kind in {"completed", "cancelled", "failed", "awaiting_input", "quota_paused", "interrupted"} else "unknown"}
    return clean


class TraceWriter:
    """Optional metadata sink. Recording failures disable tracing, not real work."""

    def __init__(self, session_id: str, *, trace_path: Path | None = None,
                 model: str = "default", agent_preset: str = "default",
                 cwd: str | None = None, delegation_depth: int = 0,
                 max_file_bytes: int = MAX_FILE_BYTES):
        self.session_id = session_id
        self.model = _identifier(model, "unknown")
        self.agent_preset = _identifier(agent_preset, "default")
        self.delegation_depth = int(_number(delegation_depth))
        self.trace_path = Path(trace_path) if trace_path is not None else get_default_trace_dir() / f"{session_id}.trace.jsonl"
        self._max_file_bytes = min(MAX_FILE_BYTES, max(0, int(max_file_bytes)))
        self._lock = threading.RLock()
        self._listeners: list[Callable[[dict], None]] = []
        self._seq = 1
        self._size = -1
        self.recording_error: str | None = None
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", session_id):
            self.recording_error = "invalid_trace_identity"

    @contextmanager
    def _open(self, *, create: bool = False) -> Iterator[int]:
        """Walk every directory without following links; refuse shared file links."""
        # Unsupported platforms disable this optional sink through the caller's
        # best-effort boundary, rather than preventing the Agent module importing.
        import fcntl
        path = self.trace_path.absolute()
        directory = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:-1]:
                if part in {".", ".."}:
                    raise OSError("unsafe trace path")
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=directory)
                    except FileExistsError:
                        pass
                next_dir = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = next_dir
            flags = (os.O_RDWR | os.O_CREAT | os.O_APPEND) if create else os.O_RDONLY
            fd = os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                    raise OSError("unsafe trace file")
                if create:
                    os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX if create else fcntl.LOCK_SH)
                yield fd
            finally:
                os.close(fd)
        finally:
            os.close(directory)

    def _header(self) -> dict:
        return {"type": "session", "version": 1, "id": self.session_id,
                "createdAt": int(time.time() * 1000), "model": self.model,
                "agentPreset": self.agent_preset, "delegationDepth": self.delegation_depth,
                "metadata_only": True}

    @staticmethod
    def _encode(record: dict) -> bytes:
        return json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"

    def _recover_seq(self, fd: int, size: int) -> int:
        """A bounded tail read handles multiple writers without rescanning history."""
        head = os.pread(fd, MAX_RECORD_BYTES, 0).split(b"\n", 1)[0]
        header = json.loads(head)
        if header.get("type") != "session" or header.get("id") != self.session_id:
            raise ValueError("trace identity mismatch")
        tail = os.pread(fd, min(size, MAX_RECORD_BYTES + 1), max(0, size - MAX_RECORD_BYTES - 1))
        if not tail.endswith(b"\n"):
            raise ValueError("incomplete trace record")
        last = json.loads(tail.splitlines()[-1])
        return 1 if last.get("type") == "session" else int(last["seq"]) + 1

    def add_listener(self, listener: Callable[[dict], None]) -> None:
        with self._lock:
            if listener not in self._listeners and len(self._listeners) < 32:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[dict], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def emit(self, event_type: str, data: dict[str, Any]) -> dict:
        with self._lock:
            if self.recording_error or event_type not in _EVENTS:
                return {}
            try:
                clean = _metadata(event_type, data)
                with self._open(create=True) as fd:
                    size = os.fstat(fd).st_size
                    if size > self._max_file_bytes:
                        self.recording_error = "trace_limit_reached"
                        return {}
                    prefix = self._encode(self._header()) if size == 0 else b""
                    seq = self._recover_seq(fd, size) if size and size != self._size else self._seq
                    event = {"seq": seq, "time": int(time.time() * 1000), "type": event_type, "data": clean}
                    line = self._encode(event)
                    if seq > MAX_EVENTS or len(line) > MAX_RECORD_BYTES or size + len(prefix) + len(line) > self._max_file_bytes:
                        self.recording_error = "trace_limit_reached"
                        return {}
                    payload = prefix + line
                    if os.write(fd, payload) != len(payload):
                        raise OSError("incomplete trace write")
                    self._seq, self._size = seq + 1, size + len(payload)
                for listener in tuple(self._listeners):
                    try:
                        # A listener may not mutate the record another observer sees.
                        listener(json.loads(line))
                    except Exception:
                        pass
                return event
            except Exception:
                self.recording_error = "trace_unavailable"
                return {}

    def next_turn(self) -> int:
        """Recover a bounded turn counter lazily; one Web session owns the sink."""
        with self._lock:
            if not hasattr(self, "_last_turn"):
                self._last_turn = max((record.get("data", {}).get("turn", 0) for record in self.read_all()), default=0)
            self._last_turn += 1
            return self._last_turn

    def turn_start(self, turn: int, input_text: str) -> dict:
        with self._lock:
            self._last_turn = max(getattr(self, "_last_turn", 0), turn)
        return self.emit("turn/start", {"turn": turn, "input_chars": len(input_text)})

    def exchange_prefix(self, signature):
        with self._lock:
            previous = getattr(self, '_prefix', ((), (), ()))
            self._prefix = signature
            return previous

    def request_header(self, turn: int, step: int, model: str, system: str,
                       tools: list[str], config: dict | None = None) -> dict:
        return self.emit("request/header", {"turn": turn, "step": step, "model": model})

    def assistant_message(self, turn: int, step: int, content: str, *,
                          tool_calls: list[dict] | None = None, reasoning_content: str | None = None,
                          usage: dict | None = None, metrics: dict | None = None) -> dict:
        return self.emit("assistant/message", {"turn": turn, "step": step,
                         "output_chars": len(content), "tool_call_count": len(tool_calls or []),
                         "usage": usage or {}, "metrics": metrics or {}})

    def tool_call(self, turn: int, step: int, call_id: str, name: str, arguments: Any, *,
                  risk_level: str = "normal", requires_approval: bool = False) -> dict:
        return self.emit("tool/call", {"turn": turn, "step": step, "call_id": call_id,
                         "name": name, "requires_approval": requires_approval})

    def approval_asked(self, *, id: str, call_id: str, tool_name: str, reason: str,
                       continuation_token: str, params_summary: str = "", params: dict | None = None,
                       policy: str = "ask", expires_at: float | None = None,
                       turn: int | None = None, step: int | None = None) -> dict:
        return self.emit("approval/asked", {"id": id, "call_id": call_id, "tool_name": tool_name,
                         **({"turn": turn} if turn is not None else {}),
                         **({"step": step} if step is not None else {}),
                         "expires_at": int(expires_at * 1000) if expires_at is not None else 0})

    def approval_decided(self, *, id: str, call_id: str, outcome: str,
                         decided_by: str | None = None, comment: str | None = None,
                         modified_arguments: dict | None = None) -> dict:
        return self.emit("approval/decided", {"id": id, "call_id": call_id, "outcome": outcome})

    def tool_result(self, turn: int, step: int, call_id: str, name: str, *, duration_ms: float,
                    exit_code: int | None = None, status: str = "success", result: str = "",
                    truncated: bool = False, cached: bool = False, error_code: str | None = None) -> dict:
        return self.emit("tool/result", {"turn": turn, "step": step, "call_id": call_id, "name": name,
                         "duration_ms": duration_ms, "exit_code": exit_code, "status": status,
                         "output_chars": len(result), "truncated": truncated, "cached": cached})

    def compaction(self, turn: int, before_tokens: int, after_tokens: int, saved_tokens: int) -> dict:
        return self.emit("compaction/summary", {"turn": turn, "before_tokens": before_tokens,
                         "after_tokens": after_tokens, "saved_tokens": saved_tokens})

    def turn_end(self, turn: int, kind: str = "completed", detail: str = "") -> dict:
        return self.emit("turn/end", {"turn": turn, "reason": {"kind": kind}})

    def read_all(self) -> list[dict]:
        """Return bounded, sanitized records; a GET never creates or rewrites files."""
        records = []
        try:
            with self._lock, self._open() as fd, os.fdopen(os.dup(fd), "rb") as source:
                if os.fstat(fd).st_size > MAX_FILE_BYTES:
                    self.recording_error = "trace_limit_reached"
                    return []
                for _ in range(MAX_EVENTS + 1):
                    line = source.readline(MAX_RECORD_BYTES + 1)
                    if not line:
                        break
                    if len(line) > MAX_RECORD_BYTES or not line.endswith(b"\n"):
                        raise ValueError("invalid trace record size")
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        raise ValueError("invalid trace record")
                    if not records:
                        if record.get("type") != "session" or record.get("id") != self.session_id:
                            raise ValueError("trace identity mismatch")
                        records.append({"type": "session", "version": 1, "id": self.session_id,
                                        "createdAt": _number(record.get("createdAt")), "metadata_only": True})
                    elif record.get("type") in _EVENTS and isinstance(record.get("data"), dict):
                        records.append({"seq": int(_number(record.get("seq"))), "time": _number(record.get("time")),
                                        "type": record["type"], "data": _metadata(record["type"], record["data"])})
                if source.read(1):
                    self.recording_error = "trace_limit_reached"
        except FileNotFoundError:
            pass
        except Exception:
            self.recording_error = "trace_unavailable"
        return records

    def read_events(self, after_seq: int = 0, limit: int = 1000) -> list[dict]:
        limit = min(MAX_EVENTS, max(0, limit))
        return [r for r in self.read_all() if r.get("seq", 0) > after_seq][:limit]

    def project_trajectory(self) -> dict:
        raw = self.read_all()
        header, events = (raw[0], raw[1:]) if raw else ({}, [])
        turns: dict[int, dict] = {}
        calls: dict[str, dict] = {}
        approvals: dict[str, dict] = {}
        tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0}
        active_turn, total_calls, steps, index = 1, 0, 0, 0
        status = "empty" if not events else "active"
        for event in events:
            kind, data, stamp = event["type"], event["data"], event["time"]
            active_turn = data.get("turn", active_turn)
            turn = turns.setdefault(active_turn, {"turn": active_turn, "started_at": stamp, "completed_at": stamp, "records": []})
            turn["started_at"] = min(turn["started_at"], stamp)
            turn["completed_at"] = max(turn["completed_at"], stamp)
            if kind in {"turn/start", "request/header", "assistant/message", "tool/call"}:
                status = "active"
            if kind == "turn/end":
                status = data["reason"]["kind"]
                continue
            if kind == "approval/decided":
                rec = approvals.get(data.get("id", ""))
                if rec and rec["approval_status"] in {"pending", "expired"}:
                    rec["approval_status"] = {"allowed-once": "granted", "rejected": "denied"}.get(data.get("outcome"), "expired")
                continue
            if kind == "tool/result" and data.get("call_id") in calls:
                rec = calls[data["call_id"]]
                rec["duration_ms"] = data.get("duration_ms", 0)
                rec["is_error"] = data.get("status") != "success"
                rec["details"]["exit_code"] = data.get("exit_code")
                rec["summary"] = f"{data.get('status', 'unknown')}; {data.get('output_chars', 0)} chars (payload omitted)"
                continue
            index += 1
            rec = {"record_id": f"event:{event['seq']}", "index": index, "lane": 2,
                   "kind": "tool", "turn": active_turn, "step": data.get("step", 0),
                   "title": kind, "summary": "Payload omitted", "started_at": stamp, "duration_ms": 0, "details": {}}
            if kind == "turn/start":
                rec.update(lane=0, kind="user", title="User Message", summary=f"{data.get('input_chars', 0)} chars (payload omitted)")
            elif kind == "assistant/message":
                steps += 1
                usage, metrics = data.get("usage", {}), data.get("metrics", {})
                total_input = sum(usage.get(key, 0) for key in ("in_tokens", "cache_read", "cache_write"))
                tokens["input"] += total_input
                for key, source in (("output", "out_tokens"), ("reasoning", "reasoning_tokens"), ("cache_read", "cache_read")):
                    tokens[key] += usage.get(source, 0)
                rec.update(lane=1, kind="message", title="Assistant Response",
                           summary=f"{data.get('output_chars', 0)} chars (payload omitted)",
                           metrics={**metrics, "input_tokens": total_input, "output_tokens": usage.get("out_tokens", 0), "reasoning_tokens": usage.get("reasoning_tokens", 0)},
                           duration_ms=metrics.get("ttft_ms", 0) + metrics.get("decode_ms", 0))
            elif kind == "tool/call":
                total_calls += 1
                rec["title"] = f"ToolCall: {data.get('name', '')}"
                calls[data.get("call_id", "")] = rec
            elif kind == "tool/result":
                rec.update(title=f"ToolResult: {data.get('name', '')}", duration_ms=data.get("duration_ms", 0), is_error=data.get("status") != "success")
                rec["details"]["exit_code"] = data.get("exit_code")
            elif kind == "approval/asked":
                rec.update(kind="approval", title=f"ApprovalRequired: {data.get('tool_name', '')}",
                           approval_status="expired" if 0 < data.get("expires_at", 0) <= int(time.time() * 1000) else "pending")
                approvals[data.get("id", "")] = rec
            elif kind == "request/header":
                rec.update(lane=1, kind="context", title="Model Request")
                if 'tool_count' in data:
                    summary = [(data.get('skill') or 'default')[:50], f"{data['tool_count']} tools",
                               f"system {data.get('system_chars', 0)} / tools {data.get('tools_chars', 0)} chars",
                               f"shared history {data.get('shared_messages', 0)} msgs"]
                    if 'ttft_ms' in data:
                        summary.append(f"TTFT {data['ttft_ms']} ms")
                    if 'cache_hit_pct' in data:
                        summary.append(f"cache {data['cache_hit_pct']}%")
                    if 'estimated_cny' in data:
                        summary.append(f"≈¥{data['estimated_cny']:.5f}")
                    rec.update(summary=' · '.join(summary)[:256], duration_ms=data.get('duration_ms', 0),
                               started_at=max(0, stamp - int(data.get('duration_ms', 0))),
                               is_error=data.get('status') in ('failed', 'interrupted'))
            elif kind == "compaction/summary":
                rec.update(lane=1, kind="compaction", title="Context Compaction")
            turn["records"].append(rec)
        ordered = [turns[key] for key in sorted(turns)]
        total_duration_ms = sum(max(0, t["completed_at"] - t["started_at"]) for t in ordered)
        return {"session_id": self.session_id, "created_at": header.get("createdAt", 0), "status": status,
                "recording_error": self.recording_error, "metadata_only": True,
                "stats": {"total_duration_ms": total_duration_ms, "total_turns": len(ordered),
                          "total_steps": steps, "total_tool_calls": total_calls, "tokens": tokens,
                          "approvals": {"total": len(approvals), "pending": sum(r["approval_status"] == "pending" for r in approvals.values()),
                                        "approved": sum(r["approval_status"] == "granted" for r in approvals.values()),
                                        "rejected": sum(r["approval_status"] == "denied" for r in approvals.values())}},
                "turns": ordered}

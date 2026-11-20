"""Bounded, owned, line-buffered process output; never a transcript of thinking."""
from __future__ import annotations

import json
import os
import re
import stat

from jjkingcode.common.media import MediaError


LOG_BYTES = 8 * 1024 * 1024
PAGE_BYTES = 64 * 1024
LINE_CHARS = 8192
# Keep the complete model receipt below the normal minimum tool output cap.
MODEL_PAGE_BYTES = 1500
_CURSOR_RADIX = PAGE_BYTES + 1
_SECRET_KEY = re.compile(r"api_?key|secret|token|password|authorization|cookie", re.I)
_SAFE_CALL = re.compile(r"^[A-Za-z0-9_-]{1,160}$")
_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~])")


class RunLog:
    def __init__(self, workspace, uid: int, rid: str, config: dict | None = None):
        self.workspace, self.uid, self.rid = workspace, uid, rid
        self.run = workspace.owned_run(uid, rid)
        self.pending = {}
        self.dropping = set()
        self.closed = False
        self._call_ranges: dict[str, tuple[int, int]] = {}
        values = []
        for source in (config or {}, os.environ if config is not None else {}):
            for key, value in source.items():
                if _SECRET_KEY.search(str(key)) and isinstance(value, str) and len(value) >= 8:
                    values.extend(part for part in value.splitlines() if len(part) >= 8)
        self.secrets = sorted(set(values), key=len, reverse=True)

    def redact(self, text: str) -> str:
        text = _ANSI.sub("", text)
        for value in self.secrets:
            text = text.replace(value, "[hidden]")
        text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[hidden]", text)
        text = re.sub(r"(?i)((?:api[-_ ]?key|password|secret|access[-_ ]?token|authorization|cookie)\s*[:=]\s*)[^\s,;]+", r"\1[hidden]", text)
        return re.sub(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{8,}\b", "[hidden]", text)

    def _directory(self, *, create=False):
        return self.workspace._directory(("logs", str(self.uid), self.run["session_id"], self.rid), create=create)

    @staticmethod
    def _regular(descriptor):
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise MediaError("任务日志存储不安全", code="run_log_unavailable", status=409)
        return info

    @staticmethod
    def _mark_truncated(fd):
        try:
            descriptor = os.open("truncated", os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
        except FileExistsError:
            return
        with os.fdopen(descriptor, "wb") as marker:
            marker.write(b"1")

    def _append(self, call_id, stream, text):
        if not text:
            return
        record = json.dumps({"tool_call_id": call_id, "stream": stream, "text": self.redact(text)},
                            ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
        _, fd = self._directory(create=True)
        try:
            descriptor = os.open("output.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
            with os.fdopen(descriptor, "ab") as output:
                info = self._regular(output.fileno())
                if info.st_size + len(record) > LOG_BYTES:
                    self._mark_truncated(fd)
                    return
                output.write(record)
                output.flush()
                start = self._call_ranges.get(call_id, (info.st_size, 0))[0]
                self._call_ranges[call_id] = (start, info.st_size + len(record))
        finally:
            os.close(fd)

    def write(self, call_id: str, stream: str, text: str):
        if not isinstance(call_id, str) or not _SAFE_CALL.fullmatch(call_id) or stream not in {"stdout", "stderr"}:
            raise MediaError("无效的进程输出身份", status=400)
        if not isinstance(text, str) or len(text) > 65536:
            raise MediaError("进程输出分块过大", status=413)
        with self.workspace._lock(self.uid, self.rid):
            if self.closed:
                return
            key = (call_id, stream)
            if key in self.dropping:
                if "\n" not in text:
                    return
                self.dropping.remove(key)
                text = text.split("\n", 1)[1]
            combined = self.pending.pop(key, "") + text
            parts = combined.splitlines(keepends=True)
            for index, line in enumerate(parts):
                complete = line.endswith(("\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", chr(0x2028), chr(0x2029)))
                if len(line) > LINE_CHARS:
                    self._append(call_id, stream, "[日志单行超过8K字符，已截断]\n")
                    _, fd = self._directory(create=True)
                    try:
                        self._mark_truncated(fd)
                    finally:
                        os.close(fd)
                    if not complete and index == len(parts) - 1:
                        self.dropping.add(key)
                elif complete:
                    self._append(call_id, stream, line)
                else:
                    self.pending[key] = line

    def flush(self, call_id: str | None = None):
        with self.workspace._lock(self.uid, self.rid):
            for key in list(self.pending):
                if call_id is None or key[0] == call_id:
                    self._append(key[0], key[1], self.pending.pop(key))
            self.dropping.difference_update({key for key in self.dropping if call_id is None or key[0] == call_id})
            if call_id is None:
                self.closed = True

    def has_call_output(self, call_id: str) -> bool:
        with self.workspace._lock(self.uid, self.rid):
            return call_id in self._call_ranges

    def read_for_model(self, call_id: str, cursor: int = 0) -> str:
        """Read only a captured call; the cursor can also address a line fragment."""
        if not isinstance(call_id, str) or not _SAFE_CALL.fullmatch(call_id):
            raise MediaError("无效的工具调用编号", code="run_log_call_invalid", status=400)
        if type(cursor) is not int or not 0 <= cursor <= LOG_BYTES * _CURSOR_RADIX:
            raise MediaError("无效的日志游标", code="run_log_cursor_invalid", status=400)
        with self.workspace._lock(self.uid, self.rid):
            bounds = self._call_ranges.get(call_id)
        if bounds is None:
            raise MediaError("本任务没有保留该调用的日志", code="run_log_call_unavailable", status=404)
        start, end = bounds
        offset, inner = divmod(cursor, _CURSOR_RADIX) if cursor else (start, 0)
        if not start <= offset <= end:
            raise MediaError("日志游标不属于此调用", code="run_log_cursor_invalid", status=400)
        rows, page = self._read_page(offset, end=end, call_id=call_id)
        if inner and (not rows or rows[0][0] != offset or inner >= len(rows[0][1]["text"])):
            raise MediaError("日志游标没有对齐此调用", code="run_log_cursor_invalid", status=400)

        def encode(text, stream, next_cursor, more):
            return json.dumps({"text": text, "stream": stream, "next_cursor": next_cursor,
                               "more": more, "truncated": page["truncated"]}, ensure_ascii=False,
                              separators=(",", ":"))

        text, stream, next_offset, next_inner = "", None, page["cursor"], 0
        # Reserve enough space for even the largest cursor and both booleans.
        budget = MODEL_PAGE_BYTES - len(encode("", "stderr", LOG_BYTES * _CURSOR_RADIX, False))

        def text_size(value):
            return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) - 2

        for position, entry in rows:
            if stream is not None and entry["stream"] != stream:
                next_offset = position
                break
            stream = entry["stream"]
            line = entry["text"]
            skip = inner if position == offset else 0
            remaining = line[skip:]
            size = text_size(remaining)
            if size <= budget:
                text += remaining
                budget -= size
                continue
            lo, hi = 0, min(len(remaining), budget)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if text_size(remaining[:mid]) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            text += remaining[:lo]
            next_offset, next_inner = position, skip + lo
            break
        return encode(text, stream, next_offset * _CURSOR_RADIX + next_inner, next_offset < end)

    def read(self, cursor: int = 0) -> dict:
        rows, page = self._read_page(cursor)
        return {"entries": [entry for _, entry in rows], **page}

    def _read_page(self, cursor: int, *, end: int | None = None, call_id: str | None = None) -> tuple[list, dict]:
        if type(cursor) is not int or cursor < 0:
            raise MediaError("日志游标须为非负整数", status=400)
        self.workspace.owned_run(self.uid, self.rid)
        with self.workspace._lock(self.uid, self.rid):
            try:
                _, fd = self._directory()
            except FileNotFoundError:
                if end is not None:
                    raise MediaError("已保留的日志不可读取", code="run_log_unavailable", status=409)
                return [], {"cursor": 0, "truncated": False, "more": False}
            try:
                try:
                    descriptor = os.open("output.jsonl", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                         | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
                except FileNotFoundError:
                    if end is not None:
                        raise MediaError("已保留的日志不可读取", code="run_log_unavailable", status=409)
                    return [], {"cursor": 0, "truncated": False, "more": False}
                with os.fdopen(descriptor, "rb") as source:
                    info = self._regular(source.fileno())
                    if info.st_size > LOG_BYTES or cursor > info.st_size or end is not None and end > info.st_size:
                        raise MediaError("日志游标无效，请从头读取", code="run_log_cursor_invalid", status=409)
                    target = info.st_size if end is None else end
                    if cursor:
                        source.seek(cursor - 1)
                        if source.read(1) != b"\n":
                            raise MediaError("日志游标未对齐", status=400)
                    source.seek(cursor)
                    entries, used = [], 0
                    while source.tell() < target:
                        position = source.tell()
                        line = source.readline(PAGE_BYTES + 1)
                        if not line:
                            break
                        if len(line) > PAGE_BYTES or not line.endswith(b"\n"):
                            raise MediaError("任务日志损坏", code="run_log_unavailable", status=409)
                        if used + len(line) > PAGE_BYTES:
                            source.seek(position)
                            break
                        used += len(line)
                        entry = json.loads(line)
                        if (not isinstance(entry, dict) or entry.get("stream") not in ("stdout", "stderr")
                                or not isinstance(entry.get("tool_call_id"), str) or not isinstance(entry.get("text"), str)):
                            raise ValueError("invalid process output record")
                        if call_id is None or entry["tool_call_id"] == call_id:
                            entries.append((position, entry))
                    offset = source.tell()
                try:
                    marker = os.stat("truncated", dir_fd=fd, follow_symlinks=False)
                    truncated = stat.S_ISREG(marker.st_mode) and marker.st_nlink == 1
                except FileNotFoundError:
                    truncated = False
                return entries, {"cursor": offset, "truncated": truncated, "more": offset < target}
            except (OSError, UnicodeError, ValueError) as exc:
                raise MediaError("任务日志不可读取", code="run_log_unavailable", status=409) from exc
            finally:
                os.close(fd)

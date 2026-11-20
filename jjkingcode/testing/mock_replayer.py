"""Explicit test-fixture replay, never a production provider or network fallback.

Privacy-safe runtime traces omit text/arguments and cannot be replayed. Tests
that need model output must supply a deliberate, non-sensitive JSONL fixture.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Iterator

from jjkingcode.core.providers import AssistantTurn, TextChunk, ThinkingChunk


class MockReplayer:
    """Consume synthetic assistant/message fixture records exactly once."""

    def __init__(self, trace_path: Path | str, *, override_patches: list[dict[str, Any]] | None = None):
        self.trace_path = Path(trace_path)
        self.override_patches = copy.deepcopy(override_patches or [])
        self._turns: list[dict[str, Any]] = []
        self._consumed_count = 0
        self._load_trace()

    def _load_trace(self) -> None:
        with self.trace_path.open("rb") as source:
            raw = source.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("Replay fixture exceeds the byte budget")
        for number, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"Invalid replay fixture JSON at line {number}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"Invalid replay fixture record at line {number}")
            if record.get("type") == "session" and record.get("metadata_only"):
                raise ValueError("Metadata-only runtime traces cannot replay model output; supply a test fixture")
            if record.get("type") == "assistant/message":
                data = record.get("data")
                if not isinstance(data, dict) or not isinstance(data.get("content"), str):
                    raise ValueError(f"Replay fixture needs explicit assistant content at line {number}")
                if not isinstance(data.get("tool_calls", []), list) or not isinstance(data.get("usage", {}), dict):
                    raise ValueError(f"Invalid replay fixture assistant data at line {number}")
                self._turns.append(data)

    @property
    def remaining(self) -> int:
        return len(self._turns) - self._consumed_count

    def assert_consumed(self) -> None:
        if self.remaining:
            raise AssertionError(f"Replay incomplete: consumed {self._consumed_count} of {len(self._turns)} fixture turns")

    def stream_mock(self, messages: list[dict], config: dict, *, model: str = "",
                    system: str = "", tool_schemas: list[dict] | None = None
                    ) -> Iterator[TextChunk | ThinkingChunk | AssistantTurn]:
        """Test adapter supporting the keyword arguments of providers.stream."""
        if not self.remaining:
            raise RuntimeError("MockReplayer exhausted; no network fallback is allowed")
        self._consumed_count += 1
        for patch in self.override_patches:
            if patch.get("at_step") == self._consumed_count and patch.get("kind") == "throw":
                raise RuntimeError(patch.get("message", "Simulated test error"))
        recorded = copy.deepcopy(self._turns[self._consumed_count - 1])
        content, reasoning = recorded["content"], recorded.get("reasoning_content", "")
        if reasoning:
            yield ThinkingChunk(text=reasoning)
        if content:
            mid = len(content) // 2
            if mid:
                yield TextChunk(text=content[:mid])
                yield TextChunk(text=content[mid:])
            else:
                yield TextChunk(text=content)
        usage = recorded.get("usage", {})
        yield AssistantTurn(text=content, tool_calls=recorded.get("tool_calls", []),
                            in_tokens=usage.get("in_tokens", 0), out_tokens=usage.get("out_tokens", 0),
                            cache_read_tokens=usage.get("cache_read", 0), cache_write_tokens=usage.get("cache_write", 0),
                            reasoning_content=reasoning)


def create_mock_llm_caller(replayer: MockReplayer):
    """Return the same (system, user) callable shape as make_llm_caller."""
    def caller(system: str, user: str) -> str:
        turns = replayer.stream_mock(messages=[{"role": "user", "content": user}], config={}, system=system)
        return "".join(chunk.text for chunk in turns if isinstance(chunk, TextChunk))
    return caller

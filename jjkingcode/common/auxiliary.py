"""Text-only helpers use the selected model unless an auxiliary is configured."""
from __future__ import annotations

from jjkingcode.core import providers


def get_auxiliary_model(config: dict) -> str:
    """Never change provider simply because another credential is available."""
    return config.get("auxiliary_model") or config.get("model", "")


def stream_auxiliary(
    system: str,
    messages: list,
    config: dict,
    *,
    require_complete: bool = False,
    max_chars: int | None = None,
    raise_on_error: bool = False,
) -> str:
    """Return text only. Strict consumers discard interrupted or incomplete text."""
    model = get_auxiliary_model(config)
    chunks: list[str] = []
    chars = 0
    completed = None
    try:
        for event in providers.stream(
            model=model,
            system=system,
            messages=messages,
            tool_schemas=[],
            config=config,
        ):
            if isinstance(event, providers.TextChunk):
                if max_chars is not None:
                    remaining = max_chars - chars
                    if remaining <= 0:
                        break
                    piece = event.text[:remaining]
                    chunks.append(piece)
                    chars += len(piece)
                    if len(event.text) > remaining:
                        break
                else:
                    chunks.append(event.text)
            elif isinstance(event, providers.AssistantTurn):
                completed = event
    except Exception as exc:
        from jjkingcode.core.quota import QuotaExceeded
        if isinstance(exc, (QuotaExceeded, InterruptedError)):
            raise
        if raise_on_error:
            raise
        if require_complete:
            return ""
    turn_tool_calls = getattr(completed, "tool_calls", None) if completed is not None else None
    has_tool_calls = isinstance(turn_tool_calls, (list, tuple, set)) and bool(turn_tool_calls)
    turn_text = (
        completed.text
        if completed is not None and isinstance(getattr(completed, "text", None), str)
        else ""
    )
    if require_complete:
        if completed is None or has_tool_calls:
            return ""
        text = turn_text or "".join(chunks)
        return text[:max_chars] if max_chars is not None else text
    text = "".join(chunks) or turn_text
    return text[:max_chars] if max_chars is not None else text

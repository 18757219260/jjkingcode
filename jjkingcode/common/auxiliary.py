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
) -> str:
    """Run a simple text completion with the auxiliary model.

    Returns the full response text (no streaming to user, no tools).
    """
    model = get_auxiliary_model(config)
    text = ""
    try:
        for event in providers.stream(
            model=model,
            system=system,
            messages=messages,
            tool_schemas=[],
            config=config,
        ):
            if isinstance(event, providers.TextChunk):
                text += event.text
    except Exception as exc:
        from jjkingcode.core.quota import QuotaExceeded
        if isinstance(exc, (QuotaExceeded, InterruptedError)):
            raise
        # Optional helper failure does not turn an unknown usage into free usage.
        pass
    return text

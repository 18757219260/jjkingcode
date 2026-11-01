"""Memory consolidator: extract long-term insights from completed sessions.

Called manually via `/memory consolidate` or programmatically after a session.
Uses a lightweight AI call to identify user preferences, feedback corrections,
and project decisions worth promoting to persistent semantic memory.

Design principles:
- Hard cap of 3 memories per session to avoid noise accumulation
- Auto-extracted memories start at 0.8 confidence (below explicit user saves)
- Won't overwrite a higher-confidence existing memory
- Skips short sessions (< MIN_MESSAGES_TO_CONSOLIDATE turns)
"""
from __future__ import annotations

from datetime import datetime

MIN_MESSAGES_TO_CONSOLIDATE = 8  # don't consolidate trivial sessions

_SYSTEM = """\
You are a memory consolidation assistant. Analyze the conversation below and extract
insights that are worth storing as persistent memories for future sessions.

Focus ONLY on:
1. New user preferences or working-style corrections revealed in this session
2. Project decisions or facts made explicit (NOT derivable from code/git)
3. Behavioral feedback given to the AI (what to do or avoid, and why)

Return a JSON object with key "memories" containing a list of objects, each with:
  "name":        short slug, e.g. "user_prefers_concise_responses"
  "type":        "user" | "feedback" | "project"
  "description": one-line description (used for search relevance)
  "content":     memory body; for feedback/project lead with the rule/fact then
                 **Why:** and **How to apply:** lines
  "confidence":  float 0.0–1.0 (use ~0.8 for inferred, ~0.9 for clearly stated)

Return {"memories": []} if nothing new or worth saving.

Do NOT extract:
- Code patterns, architecture, file paths — derivable from the codebase
- Git history or debugging fixes — already in commits
- Anything already obvious from CLAUDE.md
- Ephemeral task state or tool results

Keep to AT MOST 3 memories. Quality over quantity."""


def _extract_json(text: str):
    """Safely parse JSON from model output, handling ```json fences and surrounding text."""
    if not text or not isinstance(text, str):
        return None
    import json
    import re
    t = text.strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", t, re.IGNORECASE)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except Exception:
            pass
    s_obj, e_obj = t.find("{"), t.rfind("}")
    s_arr, e_arr = t.find("["), t.rfind("]")
    candidates = []
    if s_obj != -1 and e_obj != -1 and e_obj > s_obj:
        candidates.append((s_obj, e_obj))
    if s_arr != -1 and e_arr != -1 and e_arr > s_arr:
        candidates.append((s_arr, e_arr))
    for s, e in candidates:
        try:
            return json.loads(t[s : e + 1])
        except Exception:
            pass
    return None


def consolidate_session(messages: list, config: dict) -> list[str]:
    """Analyze a session's messages and extract memories worth keeping long-term.

    Args:
        messages: the conversation message list (neutral format)
        config:   the active config dict (must contain a "model" key)

    Returns:
        List of memory names that were saved. Empty list on skip or error.
    """
    min_turns = config.get("min_messages_to_consolidate", MIN_MESSAGES_TO_CONSOLIDATE)
    if len(messages) < min_turns:
        return []

    try:
        from jjkingcode.core.providers import stream, AssistantTurn
        from .store import MemoryEntry, save_memory, check_conflict

        user_id = (
            config.get("_authenticated_user_id")
            or config.get("user_id")
            or config.get("openid")
        )
        target_scope = config.get("consolidate_scope", "user")
        max_count = int(config.get("max_consolidated_memories", 3))
        system_prompt = config.get("consolidation_system_prompt", _SYSTEM)

        # Build condensed transcript from the last 40 messages (≈ 20 turns)
        recent = messages[-40:]
        parts: list[str] = []
        for m in recent:
            role = m.get("role", "")
            if role == "tool":
                continue  # Skip ephemeral tool outputs
            content = m.get("content", "")
            if isinstance(content, str) and content.strip():
                if role == "user":
                    prefix = "User"
                elif role == "assistant":
                    prefix = "Assistant"
                else:
                    continue
                snippet = content[:600].replace("\n", " ")
                parts.append(f"{prefix}: {snippet}")

        if not parts:
            return []

        transcript = "\n".join(parts)

        result_text = ""
        for event in stream(
            model=config.get("model", ""),
            system=system_prompt,
            messages=[{"role": "user", "content": f"Conversation:\n\n{transcript}"}],
            tool_schemas=[],
            config={**config, "max_tokens": 1024, "no_tools": True},
        ):
            if isinstance(event, AssistantTurn):
                result_text = event.text
                break

        if not result_text:
            return []

        parsed = _extract_json(result_text)
        if not isinstance(parsed, dict):
            return []
        memories_data = parsed.get("memories", [])
        if not isinstance(memories_data, list):
            return []

        saved: list[str] = []
        for m in memories_data[:max_count]:
            required = ("name", "type", "description", "content")
            if not all(k in m for k in required):
                continue

            known = {"name", "type", "description", "content", "confidence", "source", "created"}
            extra = {k: v for k, v in m.items() if k not in known}

            entry = MemoryEntry(
                name=str(m["name"]),
                description=str(m["description"]),
                type=str(m.get("type", "user")),
                content=str(m["content"]),
                created=datetime.now().strftime("%Y-%m-%d"),
                confidence=float(m.get("confidence", 0.8)),
                source="consolidator",
                extra=extra,
            )

            # Don't overwrite a more confident existing memory
            conflict = check_conflict(entry, scope=target_scope, user_id=user_id, config=config)
            if conflict and conflict["existing_confidence"] >= entry.confidence:
                continue

            save_memory(entry, scope=target_scope, user_id=user_id, config=config)
            saved.append(entry.name)

        return saved

    except Exception:
        return []

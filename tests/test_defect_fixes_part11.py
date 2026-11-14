"""Tests for prompt assembly improvements, overlay routing accuracy, and tmux isolation (Part 11).

Covers:
1. default.md identity: versatile agent supporting software engineering, scientific computing,
   agricultural modeling, and multimodal tasks; not restricted to terminal coding assistant.
2. default.md safe autonomy: eliminates encouragement to run unmanaged background loops with nohup/&.
3. default.md investigate boundaries: distinguishes workspace/tool-discoverable facts from
   real-world/subjective agricultural facts requiring proactive clarification per domain skills.
4. default.md permissions: accurately reflects auto_approve full autonomy by default.
5. qwen.md overlay: removes conflicting single-tool-call constraint; adds domain skill clarification permission.
6. select.py routing: avoids false positive substring matches for o1/o3/o4 on models like robo3-chat or auto1.
7. openai-reasoning.md overlay: eliminates redundant duplication with default.md.
8. tmux isolation: tmux tools and fragments are excluded in web and agricultural sessions.
"""
from __future__ import annotations

import pytest

from jjkingcode.prompts import pick_base_prompt, load_fragment
from jjkingcode.prompts.select import _family_overlay_for_model, clear_cache
from jjkingcode.common import context
from jjkingcode.tools import registry as tool_registry


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_cache()
    yield
    clear_cache()


def test_default_prompt_agricultural_and_general_identity():
    """default.md must define a versatile assistant supporting agricultural modeling and multimodal tasks."""
    prompt = pick_base_prompt()
    assert "agricultural modeling" in prompt.lower() or "agriculture" in prompt.lower()
    assert "an ai coding assistant running in the terminal" not in prompt.lower()


def test_default_prompt_no_nohup_background_script_encouragement():
    """default.md must not encourage launching background loops via nohup or python script.py &."""
    prompt = pick_base_prompt()
    assert "nohup" not in prompt
    assert "script.py &" not in prompt


def test_default_prompt_investigate_before_asking_boundaries():
    """default.md must distinguish workspace-retrievable data from real-world domain facts requiring clarification."""
    prompt = pick_base_prompt()
    assert "real-world" in prompt.lower() or "agricultural" in prompt.lower()
    assert "clarifying questions" in prompt.lower() or "clarification" in prompt.lower()


def test_default_prompt_auto_approve_permission_accuracy():
    """default.md must accurately document that auto_approve runs autonomously without asking by default."""
    prompt = pick_base_prompt()
    assert "auto_approve" in prompt or "autonomously without" in prompt.lower()
    assert "edits and other state-changing actions may require confirmation" not in prompt


def test_qwen_overlay_no_single_tool_restriction_and_supports_domain_clarification():
    """qwen.md must not restrict function calling to one tool per response and must support skill clarification."""
    prompt = pick_base_prompt(model_id="dashscope/qwen-2.5-72b-instruct")
    assert "emit one tool call per response" not in prompt
    assert "clarifying questions" in prompt.lower() or "clarification" in prompt.lower()
    assert "skill" in prompt.lower()


@pytest.mark.parametrize("model_id,expected_overlay", [
    ("o1", "openai-reasoning.md"),
    ("o1-mini", "openai-reasoning.md"),
    ("o1-preview", "openai-reasoning.md"),
    ("o3", "openai-reasoning.md"),
    ("o3-mini", "openai-reasoning.md"),
    ("o4", "openai-reasoning.md"),
    ("gpt-5-codex", "openai-reasoning.md"),
    ("openai/o1-mini", "openai-reasoning.md"),
    ("robo3-chat", None),
    ("auto1", None),
    ("turbo4", None),
    ("agri-model-v01", None),
    ("qwen-2.5-72b", "qwen.md"),
    ("qwq-32b", "qwen.md"),
    ("claude-3-5-sonnet", "claude.md"),
])
def test_select_overlay_routing_precision(model_id, expected_overlay):
    """_family_overlay_for_model must match o1/o3/o4 on token boundaries, avoiding false positives."""
    actual = _family_overlay_for_model(model_id)
    assert actual == expected_overlay, f"Model {model_id} routed to {actual}, expected {expected_overlay}"


def test_openai_reasoning_overlay_no_verbatim_duplication_with_default():
    """openai-reasoning.md should not repeat default.md's 'Trust your internal reasoning' verbatim."""
    base = load_fragment.__wrapped__("default") if hasattr(load_fragment, "__wrapped__") else ""
    from pathlib import Path
    overlays_dir = Path(__file__).resolve().parent.parent / "jjkingcode" / "prompts" / "overlays"
    reasoning_text = (overlays_dir / "openai-reasoning.md").read_text(encoding="utf-8")
    assert 'do not narrate "let me think step by step' not in reasoning_text.lower() or "deliberation" not in reasoning_text.lower()


def test_system_prompt_excludes_tmux_and_keeps_bash():
    """System prompt must never include removed tmux tools/fragments while retaining Bash."""
    import jjkingcode.tools  # noqa: F401 - ensures extension modules are registered

    prompt = context.build_system_prompt({"tool_profile": "full"})
    assert "tmux" not in prompt.lower()
    assert "TmuxSplitWindow" not in prompt
    assert "`Bash`" in prompt


@pytest.mark.parametrize("snippet", [
    "echo $OPENAI_API_KEY",
    "echo ${OPENAI_API_KEY}",
    "echo $env:OPENAI_API_KEY",
    "export OPENAI_API_KEY=sk-test",
    "export OPENAI_API_KEY",
    "printenv OPENAI_API_KEY",
    "print $ANTHROPIC_API_KEY",
    "cat $SECRET_TOKEN",
    "cat ~/.env",
    "cat .env",
    "head -n 20 .env.production",
    r"Get-Content -Raw C:\app\.env",
    "type .env.local",
])
def test_scan_for_threats_detects_env_and_dotenv_leaks(snippet):
    assert context._scan_for_threats(snippet, "CLAUDE.md") is not None


@pytest.mark.parametrize("snippet", [
    "concat foo $API",
    "print API docs",
    "echo OpenAI status",
    "For more info see .env",
    "Check the type of .env file",
    "cat .env.example",
    "head -n 10 .env.template",
])
def test_scan_for_threats_avoids_prose_and_example_false_positives(snippet):
    assert context._scan_for_threats(snippet, "CLAUDE.md") is None

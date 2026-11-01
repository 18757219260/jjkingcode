from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.common import bootstrap
from jjkingcode.core.agent_runner import AgentRunner
from jjkingcode.checkpoint import hooks


def test_bootstrap_is_truly_idempotent(monkeypatch):
    """Calling bootstrap() twice should be a no-op on subsequent calls."""
    bootstrap._bootstrapped = False

    log_mock = MagicMock()
    monkeypatch.setattr("jjkingcode.common.logging_utils.configure_from_config", log_mock)

    cfg = {"model": "test/model"}
    bootstrap.bootstrap(cfg)
    assert log_mock.call_count == 1
    assert bootstrap._bootstrapped is True

    # Second call must early-return without re-configuring or re-logging
    bootstrap.bootstrap(cfg)
    assert log_mock.call_count == 1, "bootstrap() must return immediately if already bootstrapped!"


def test_agent_runner_passes_cancel_check(monkeypatch, tmp_path):
    """AgentRunner._run_loop must pass cancel_check to agent.run."""
    template_file = tmp_path / "test_task.md"
    template_file.write_text("Test Task Program", encoding="utf-8")

    sent = []
    runner = AgentRunner(
        name="test_runner",
        template_path=str(template_file),
        template_content="Test Task Program",
        send_fn=lambda msg: sent.append(msg),
        args="",
        config={"_session_id": "test_runner_sess"},
    )

    passed_cancel_checks = []

    def fake_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
        passed_cancel_checks.append(cancel_check)
        runner.stop()
        yield MagicMock()

    monkeypatch.setattr("jjkingcode.core.agent.run", fake_run)

    runner._run_loop()

    assert len(passed_cancel_checks) > 0, "agent.run was not invoked"
    assert passed_cancel_checks[0] is not None, "cancel_check was not passed to agent.run!"
    assert callable(passed_cancel_checks[0]), "cancel_check must be a callable (e.g. stop_event.is_set)"


def test_checkpoint_hooks_session_isolation(tmp_path, monkeypatch):
    """File edits in different sessions must track separately and not leak across sessions."""
    file_a = tmp_path / "file_a.txt"
    file_a.write_text("original A", encoding="utf-8")
    file_b = tmp_path / "file_b.txt"
    file_b.write_text("original B", encoding="utf-8")

    monkeypatch.setattr(hooks.store, "track_file_edit", lambda sid, path: f"backup_{sid}_{path}")

    hooks.reset_tracked("sess_1")
    hooks.reset_tracked("sess_2")

    hooks._backup_before_write(str(file_a), session_id="sess_1")
    hooks._backup_before_write(str(file_b), session_id="sess_2")

    edits_1 = hooks.get_tracked_edits("sess_1")
    edits_2 = hooks.get_tracked_edits("sess_2")

    assert str(file_a) in edits_1, "file_a must be in sess_1"
    assert str(file_b) not in edits_1, "file_b from sess_2 must NOT leak into sess_1"
    assert str(file_b) in edits_2, "file_b must be in sess_2"
    assert str(file_a) not in edits_2, "file_a from sess_1 must NOT leak into sess_2"


def test_tmux_tools_registered_when_available(monkeypatch):
    """Tmux tools must register into the central tool registry when tmux binary is present."""
    from jjkingcode.tools import tmux as tmux_tools
    from jjkingcode.tools.registry import get_tool

    monkeypatch.setattr(tmux_tools, "tmux_available", lambda: True)
    count = tmux_tools.register_tmux_tools()
    assert count > 0

    for tool_name in ("TmuxListSessions", "TmuxNewSession", "TmuxSplitWindow", "TmuxSendKeys", "TmuxCapture"):
        assert get_tool(tool_name) is not None, f"{tool_name} was not registered!"


def test_tools_extension_modules_includes_tmux():
    """jjkingcode.tools must include jjkingcode.tmux_tools in _EXTENSION_MODULES."""
    from jjkingcode.tools import _EXTENSION_MODULES
    assert "jjkingcode.tools.tmux" in _EXTENSION_MODULES


def test_dead_code_modules_removed():
    """Unused legacy module cloudsave must not be importable."""
    import importlib
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("jjkingcode.cloudsave")

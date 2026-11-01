"""Shared command safety and native planning after the terminal retirement."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from jjkingcode.web import command_handlers
from jjkingcode.web.commands import core_commands, execute


def test_cli_only_commands_excluded_from_web():
    excluded = {"exit", "quit", "cwd", "load", "resume", "checkpoint", "plan", "agent"}
    assert not excluded & set(core_commands())


def test_cwd_and_exit_cannot_change_or_terminate_web_process(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("os.chdir", lambda path: (_ for _ in ()).throw(AssertionError("global chdir")))
    monkeypatch.setattr("sys.exit", lambda *args: (_ for _ in ()).throw(AssertionError("server exit")))
    config = {"_command_surface": "web"}
    state = SimpleNamespace(messages=[])
    for line in ("/cwd /tmp", "/exit", "/quit"):
        assert execute(line, state, config).output
    assert "_worktree_cwd" not in config


def test_thinking_deepseek_tristate_is_preserved_without_global_writes(monkeypatch):
    config = {"model": "deepseek/deepseek-chat", "thinking": None}
    monkeypatch.setattr("jjkingcode.common.config.save_config", lambda *args: (_ for _ in ()).throw(AssertionError("global config write")))
    execute("/thinking", None, config)
    assert config["thinking"] is False
    execute("/thinking", None, config)
    assert config["thinking"] is True


def test_unified_native_plan_mode(tmp_path):
    from jjkingcode.common import plan
    config = {"_worktree_cwd": str(tmp_path), "_session_id": "sess_plan_test", "permission_mode": "auto"}
    path = plan.enter_plan_mode(config, "Build feature X")
    assert path.exists()
    assert "# Plan: Build feature X" in path.read_text(encoding="utf-8")
    assert config["permission_mode"] == "plan"
    path.write_text("# Plan: Build feature X\n\n## Step 1\nDo task\n", encoding="utf-8")
    previous, content = plan.exit_plan_mode(config)
    assert previous == "auto" and config["permission_mode"] == "auto"
    assert "## Step 1" in content


def test_version_has_one_source():
    from jjkingcode import VERSION
    from jjkingcode.common.bootstrap import _get_version
    assert _get_version() == VERSION


def test_plugin_recommend_still_bounds_directory_traversal():
    source = inspect.getsource(command_handlers.command_plugin)
    assert "islice(" in source
    assert "list(Path.cwd().glob" not in source

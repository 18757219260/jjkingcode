from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys

import pytest

from jjkingcode.tools import bwrap
from jjkingcode.tools import _bash_with_config


def test_execution_defaults_to_explicit_trusted_mode(monkeypatch):
    monkeypatch.delenv("JJKINGCODE_EXECUTION_MODE", raising=False)

    assert bwrap.bwrap_configuration() == {"mode": "trusted", "configured": True}
    assert bwrap.execution_status() == {
        "mode": "trusted",
        "bwrap_configured": False,
        "os_sandbox": False,
        "message": "当前使用可信本机Python/Bash进程，不是操作系统沙箱。",
    }


@pytest.mark.parametrize("configured", [False, True])
def test_bwrap_mode_without_configuration_fails_closed_without_host_fallback(
    monkeypatch, configured
):
    settings = {
        "mode": "bwrap",
        "configured": configured,
        "message": "Bubblewrap未配置；不会回退本机执行。",
    }
    monkeypatch.setattr(bwrap, "bwrap_configuration", lambda: settings)
    if configured:
        monkeypatch.setattr(bwrap.shutil, "which", lambda name: None)
        monkeypatch.setattr(bwrap.os, "getuid", lambda: 1000)
        monkeypatch.setattr(bwrap.sys, "platform", "linux")
        settings["configured"] = False

    def host_execution_is_a_failure(*args, **kwargs):
        pytest.fail("Bash must not start on the host when bwrap is unavailable")

    monkeypatch.setattr("jjkingcode.tools._bash", host_execution_is_a_failure)

    result = _bash_with_config({"command": "touch host-fallback"}, {"_bwrap_runner": settings})

    assert "no host fallback occurred" in result


def test_runner_argv_confines_mounts_environment_and_resource_limits(tmp_path, monkeypatch):
    workspace = tmp_path / "run"
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    readonly = tmp_path / "approved-inputs"
    readonly.mkdir()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("HOST_API_SECRET", "must-not-cross-the-seam")

    runner = bwrap.BwrapRunner(
        {
            "mode": "bwrap",
            "configured": True,
            "bwrap": "/usr/bin/bwrap",
            "prlimit": "/usr/bin/prlimit",
            "runtime_roots": [str(runtime)],
        },
        str(workspace),
        [str(readonly)],
    )
    argv = runner._argv("printf safe")

    for namespace in ("user", "pid", "ipc", "uts", "net"):
        assert f"--unshare-{namespace}" in argv
    assert "--die-with-parent" in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert ["--ro-bind", "/usr", "/usr"] == argv[
        argv.index("--ro-bind") : argv.index("--ro-bind") + 3
    ]
    assert ["--bind", str(workspace), "/workspace"] == argv[
        argv.index("--bind") : argv.index("--bind") + 3
    ]
    assert ["--ro-bind", str(inputs), "/workspace/inputs"] == argv[
        argv.index("--ro-bind", argv.index("--bind")) : argv.index("--ro-bind", argv.index("--bind")) + 3
    ]
    assert ["--ro-bind", str(readonly), str(readonly)] == argv[
        argv.index("--ro-bind", argv.index("/workspace/inputs")) : argv.index("--ro-bind", argv.index("/workspace/inputs")) + 3
    ]
    assert ["--ro-bind", str(runtime), str(runtime)] == argv[
        argv.index("--ro-bind", argv.index(str(readonly))) : argv.index("--ro-bind", argv.index(str(readonly))) + 3
    ]
    assert "--cpu=3600" in argv
    assert "--as=1073741824" in argv
    assert "--fsize=536870912" in argv
    assert "--nofile=128" in argv
    assert "--nproc=64" in argv
    assert "--clearenv" in argv
    assert "must-not-cross-the-seam" not in argv
    assert "HOST_API_SECRET" not in argv


def test_popen_uses_only_controlled_host_environment(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("HOST_API_SECRET", "must-not-cross-the-seam")
    captured = {}

    class Process:
        pid = 123

    def capture_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return Process()

    monkeypatch.setattr(bwrap.subprocess, "Popen", capture_popen)
    runner = bwrap.BwrapRunner(
        {"mode": "bwrap", "configured": True, "bwrap": "/fake/bwrap", "prlimit": "/fake/prlimit"},
        str(workspace),
    )

    proc = runner.popen("true", cwd=str(workspace), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    assert isinstance(proc, Process)
    assert captured["kwargs"]["env"] == {"PATH": os.defpath}
    assert captured["kwargs"]["start_new_session"] is True
    assert "HOST_API_SECRET" not in captured["kwargs"]["env"]


def test_terminate_kills_process_group_and_reports_confirmed_exit(monkeypatch):
    killed = []

    class Process:
        pid = 314

        def wait(self, timeout):
            assert timeout == 3

        def poll(self):
            return -9

    monkeypatch.setattr(os, "getpgid", lambda pid: 2718)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed.append((pgid, sig)))

    assert bwrap.BwrapRunner.terminate(Process()) is True
    assert killed == [(2718, signal.SIGKILL)]


def test_real_bwrap_isolates_workspace_inputs_tmp_and_network(tmp_path, monkeypatch):
    monkeypatch.setenv("JJKINGCODE_EXECUTION_MODE", "bwrap")
    settings = bwrap.bwrap_configuration()
    assert settings["configured"], settings.get("message", "bwrap is not configured")

    workspace = tmp_path / "run"
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    input_file = inputs / "approved.txt"
    input_file.write_text("read-only input", encoding="utf-8")
    host_tmp_sentinel = tmp_path / "host-tmp-sentinel.txt"
    host_tmp_sentinel.write_text("host-only sentinel", encoding="utf-8")

    runner = bwrap.BwrapRunner(settings, str(workspace))
    host_net_inode = os.stat("/proc/self/ns/net").st_ino
    command = (
        "printf writable > /workspace/workspace-write.txt && "
        "if printf changed > /workspace/inputs/approved.txt 2>/dev/null; "
        "then echo INPUT_WRITABLE; else echo INPUT_READ_ONLY; fi; "
        f"if test -r {shlex.quote(str(host_tmp_sentinel))}; then echo HOST_TMP_READABLE; "
        "else echo HOST_TMP_HIDDEN; fi; "
        f"if printf sandbox-private > {shlex.quote(str(host_tmp_sentinel))} 2>/dev/null; then "
        f"if test \"$(cat {shlex.quote(str(host_tmp_sentinel))})\" = sandbox-private; "
        "then echo HOST_TMP_PRIVATE_FILE_CREATED; "
        "else echo HOST_TMP_PRIVATE_FILE_CONTENT_MISMATCH; fi; "
        "else echo HOST_TMP_WRITE_REJECTED; fi; "
        "stat -Lc 'NET_NS_INODE=%i' /proc/self/ns/net"
    )
    proc = runner.popen(
        command,
        cwd=str(workspace),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = proc.communicate(timeout=20)

    assert proc.returncode == 0, stderr
    assert (workspace / "workspace-write.txt").read_text(encoding="utf-8") == "writable"
    assert input_file.read_text(encoding="utf-8") == "read-only input"
    assert host_tmp_sentinel.read_text(encoding="utf-8") == "host-only sentinel"
    assert "INPUT_READ_ONLY" in stdout
    assert "HOST_TMP_HIDDEN" in stdout
    assert (
        "HOST_TMP_PRIVATE_FILE_CREATED" in stdout
        or "HOST_TMP_WRITE_REJECTED" in stdout
    )
    assert "HOST_TMP_PRIVATE_FILE_CONTENT_MISMATCH" not in stdout
    namespace_line = next(line for line in stdout.splitlines() if line.startswith("NET_NS_INODE="))
    assert int(namespace_line.split("=", 1)[1]) != host_net_inode


def test_real_bwrap_terminate_confirms_short_sleep_process_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("JJKINGCODE_EXECUTION_MODE", "bwrap")
    settings = bwrap.bwrap_configuration()
    assert settings["configured"], settings.get("message", "bwrap is not configured")

    workspace = tmp_path / "run"
    workspace.mkdir()
    runner = bwrap.BwrapRunner(settings, str(workspace))
    proc = runner.popen(
        "sleep 30",
        cwd=str(workspace),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    assert bwrap.BwrapRunner.terminate(proc) is True
    assert proc.poll() is not None


def test_popen_runs_host_absolute_script_and_keeps_input_aliases_readonly(tmp_path, monkeypatch):
    monkeypatch.setenv("JJKINGCODE_EXECUTION_MODE", "bwrap")
    settings = bwrap.bwrap_configuration()
    assert settings["configured"], settings.get("message", "bwrap is not configured")

    workspace = tmp_path / "run"
    inputs = workspace / "inputs"
    results = workspace / "results"
    inputs.mkdir(parents=True)
    results.mkdir()
    input_file = inputs / "approved.txt"
    input_file.write_text("read-only input", encoding="utf-8")
    script = workspace / "run.py"
    script.write_text(
        "from pathlib import Path\n"
        "import sys\n"
        "for name in (sys.argv[1], '/workspace/inputs/approved.txt'):\n"
        "    path = Path(name)\n"
        "    assert path.read_text(encoding='utf-8') == 'read-only input'\n"
        "    try:\n"
        "        path.write_text('changed', encoding='utf-8')\n"
        "    except OSError:\n"
        "        print(f'INPUT_READ_ONLY: {name}')\n"
        "        continue\n"
        "    raise AssertionError(f'input alias is writable: {name}')\n"
        "Path('/workspace/results/result.txt').write_text('completed', encoding='utf-8')\n",
        encoding="utf-8",
    )

    runner = bwrap.BwrapRunner(settings, str(workspace))
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {shlex.quote(str(input_file))}"
    proc = runner.popen(
        command,
        cwd=str(workspace),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = proc.communicate(timeout=20)

    assert proc.returncode == 0, stderr
    assert (results / "result.txt").read_text(encoding="utf-8") == "completed"
    assert input_file.read_text(encoding="utf-8") == "read-only input"
    assert "INPUT_READ_ONLY" in stdout

"""Optional Bubblewrap launcher with an explicit, non-fallback mode."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

_SYSTEM_ROOTS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc")


def _within_system(path: Path) -> bool:
    for root in _SYSTEM_ROOTS:
        candidate = Path(root)
        if candidate.exists():
            try:
                path.relative_to(candidate.resolve())
                return True
            except ValueError:
                pass
    return False


def _runtime_roots() -> list[str]:
    roots = []
    prefix = Path(sys.prefix).resolve()
    if not _within_system(prefix):
        roots.append(prefix)
    node = shutil.which("node")
    if node:
        executable = Path(node).resolve()
        if not _within_system(executable):
            root = executable.parent.parent if executable.parent.name in {"bin", "sbin"} else executable.parent
            roots.append(root)
    return list(dict.fromkeys(str(root) for root in roots))


def bwrap_configuration() -> dict:
    mode = os.environ.get("JJKINGCODE_EXECUTION_MODE", "trusted").strip().lower()
    if mode == "trusted":
        return {"mode": mode, "configured": True}
    if mode != "bwrap":
        return {"mode": "invalid", "configured": False,
                "message": "JJKINGCODE_EXECUTION_MODE仅接受trusted或bwrap。"}
    configured_path = os.environ.get("JJKINGCODE_BWRAP_PATH", "").strip()
    bwrap = configured_path if configured_path and Path(configured_path).is_absolute() \
        and os.access(configured_path, os.X_OK) else None if configured_path else shutil.which("bwrap")
    prlimit = shutil.which("prlimit")
    if sys.platform == "win32" or not hasattr(os, "getuid") or os.getuid() == 0:
        return {"mode": mode, "configured": False, "message": "Bubblewrap仅支持非root POSIX服务进程。"}
    if not bwrap or not prlimit:
        return {"mode": mode, "configured": False,
                "message": "Bubblewrap模式需要本地bwrap和prlimit；不会自动安装，也不会回退宿主执行。"}
    return {"mode": mode, "configured": True, "bwrap": bwrap, "prlimit": prlimit,
            "runtime_roots": _runtime_roots(),
            "message": "Bubblewrap已配置；user namespace能力将在明确执行时验证。资源限额按进程/单文件生效，未限制任务总内存或tmpfs总容量。"}


def execution_status() -> dict:
    config = bwrap_configuration()
    if config["mode"] == "trusted":
        return {"mode": "trusted", "bwrap_configured": False, "os_sandbox": False,
                "message": "当前使用可信本机Python/Bash进程，不是操作系统沙箱。"}
    return {"mode": config["mode"], "bwrap_configured": config["configured"],
            "os_sandbox": config["mode"] == "bwrap" and config["configured"],
            "message": config.get("message", "执行模式配置无效；不会回退本机执行。")}


def _directory(path: str | Path) -> Path:
    candidate = Path(path)
    try:
        info = candidate.lstat()
    except OSError as exc:
        raise RuntimeError("Bubblewrap挂载目录不可用") from exc
    import stat
    if not stat.S_ISDIR(info.st_mode) or candidate.is_symlink():
        raise RuntimeError("Bubblewrap只接受受管目录挂载")
    return candidate.resolve(strict=True)


class BwrapRunner:
    def __init__(self, settings: dict, workspace: str, readonly_roots: list[str] | None = None):
        if settings.get("mode") != "bwrap" or not settings.get("configured"):
            raise RuntimeError(settings.get("message", "Bubblewrap未配置；不会回退本机执行。"))
        self.bwrap = settings["bwrap"]
        self.prlimit = settings["prlimit"]
        self.runtime_roots = [_directory(path) for path in settings.get("runtime_roots", [])]
        self.workspace = _directory(workspace)
        self.readonly_roots = [_directory(path) for path in (readonly_roots or []) if Path(path).exists()]

    def _argv(self, command: str) -> list[str]:
        args = [self.bwrap, "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net",
                "--die-with-parent", "--new-session", "--cap-drop", "ALL"]
        for path in _SYSTEM_ROOTS:
            if Path(path).exists():
                args += ["--ro-bind", path, path]
        args += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/var/tmp"]
        args += ["--bind", str(self.workspace), "/workspace"]
        inputs = self.workspace / "inputs"
        if inputs.exists():
            args += ["--ro-bind", str(_directory(inputs)), "/workspace/inputs"]
        seen = {str(self.workspace), str(inputs.resolve()) if inputs.exists() else ""}
        for root in [*self.readonly_roots, *self.runtime_roots]:
            name = str(root)
            if name in seen or _within_system(root):
                continue
            args += ["--ro-bind", name, name]
            seen.add(name)
        # Native file tools and generated scripts share the original run path.
        if self.workspace != Path("/workspace"):
            args += ["--bind", str(self.workspace), str(self.workspace)]
            if inputs.exists():
                args += ["--ro-bind", str(_directory(inputs)), str(inputs)]
        paths = [*(str(root / "bin") for root in self.runtime_roots), "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        path_value = os.pathsep.join(dict.fromkeys(paths))
        venv_args: list[str] = []
        if sys.prefix != sys.base_prefix:
            resolved_prefix = Path(sys.prefix).resolve()
            if resolved_prefix in self.runtime_roots:
                venv_args = ["--setenv", "VIRTUAL_ENV", str(resolved_prefix)]
        args += ["--chdir", "/workspace", "--clearenv", "--setenv", "HOME", "/workspace",
                 "--setenv", "PATH", path_value, *venv_args, "--setenv", "LANG", "C.UTF-8",
                 "--setenv", "TMPDIR", "/tmp", "--setenv", "PYTHON_DOTENV_DISABLED", "1",
                 "--setenv", "JJKINGCODE_DISABLE_PLUGINS", "1", "--setenv", "PROJ_NETWORK", "OFF",
                 "--setenv", "OPENBLAS_NUM_THREADS", "1", "--setenv", "OMP_NUM_THREADS", "1",
                 "--", self.prlimit, "--cpu=3600", "--as=1073741824", "--fsize=536870912",
                 "--nofile=128", "--nproc=64", "--", "/bin/sh", "-c", command]
        return args

    def popen(self, command: str, **kwargs):
        if self.workspace != _directory(kwargs.get("cwd") or self.workspace):
            raise RuntimeError("Bubblewrap工作目录与当前run不一致")
        options = {key: kwargs[key] for key in ("stdout", "stderr", "text", "encoding", "errors") if key in kwargs}
        if sys.platform != "win32":
            options["start_new_session"] = True
        return subprocess.Popen(self._argv(command), cwd=self.workspace, env={"PATH": os.defpath}, **options)

    @staticmethod
    def terminate(proc) -> bool:
        from jjkingcode.tools.shell import _kill_proc_tree
        try:
            _kill_proc_tree(proc.pid)
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.poll() is not None

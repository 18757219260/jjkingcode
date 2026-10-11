"""tools_shell.py — Shell tool implementations: Bash, Grep."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


# Patterns that are *never* allowed, even under permission_mode=accept-all.
# These are obvious host-destroying / filesystem-corrupting invocations that
# no legitimate agent task should ever issue. The list is intentionally
# narrow to avoid false positives.
_BASH_HARD_DENY = (
    re.compile(r"\brm\s+(?:-[a-zA-Z]*[rRf][a-zA-Z]*\s+|--recursive\s+|--force\s+)+/\s*(?:$|\s)"),
    re.compile(r"\brm\s+-[a-zA-Z]*[rRf][a-zA-Z]*\s+/\*"),
    re.compile(r"\bmkfs(?:\.\w+)?\s"),
    re.compile(r"\bdd\b[^\n]*\bof=/dev/(?:sd|hd|nvme|vd|mmcblk|xvd)"),
    re.compile(r">\s*/dev/(?:sd|hd|nvme|vd|mmcblk|xvd)"),
    re.compile(r"\bchmod\s+-R\s+[0-7]{3,4}\s+/\s*(?:$|\s)"),
    re.compile(r"\bchown\s+-R\s+\S+\s+/\s*(?:$|\s)"),
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:&\s*\}\s*;\s*:"),  # classic fork bomb
)


def _bash_hard_denied(cmd: str) -> str | None:
    """Return a denial reason if cmd matches a hard denylist, else None."""
    for pat in _BASH_HARD_DENY:
        if pat.search(cmd):
            return (
                f"Error: command refused by Bash hard-denylist "
                f"(matched pattern: {pat.pattern!r}). This is a host-"
                f"destroying invocation and cannot be bypassed by "
                f"permission_mode."
            )
    return None


# ── Process tree kill ─────────────────────────────────────────────────────

def _kill_proc_tree(pid: int) -> None:
    """Kill a process and all its children."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=3)
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


# ── Bash ──────────────────────────────────────────────────────────────────

_BASH_MAX_CMD_LEN = 65536


def _process_output(stdout, stderr) -> str:
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    out = stdout or ""
    if stderr:
        out += ("\n" if out else "") + "[stderr]\n" + stderr
    return out.strip()


def _close_process_pipes(proc) -> None:
    import io
    for pipe in (proc.stdout, proc.stderr):
        if pipe is None:
            continue
        try:
            # Buffered close can wait on communicate's background reader.
            if isinstance(pipe, io.TextIOWrapper):
                raw = getattr(pipe.buffer, "raw", pipe.buffer)
                raw.close()
            else:
                pipe.close()
        except (OSError, ValueError):
            pass


def _bash(command: str, timeout: int = 30, cwd: str = None,
          shell_policy: str = "allow", session_id: str = "default") -> str:
    if shell_policy == "deny":
        return "Error: Bash execution is disabled (shell_policy=deny)."
    if not isinstance(command, str):
        return "Error: Bash command must be a string."
    if "\x00" in command:
        return "Error: Bash command contains a NUL byte."
    if len(command) > _BASH_MAX_CMD_LEN:
        return f"Error: Bash command exceeds {_BASH_MAX_CMD_LEN} chars."
    denied = _bash_hard_denied(command)
    if denied:
        print(
            f"[bash][session={session_id}] BLOCKED {command[:300]}",
            file=sys.stderr, flush=True,
        )
        return denied
    if shell_policy == "log":
        print(
            f"[bash][session={session_id}] {command[:300]}",
            file=sys.stderr, flush=True,
        )
    kwargs = dict(
        shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding='utf-8', errors='replace', cwd=cwd or os.getcwd(),
    )
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    proc = None
    try:
        proc = subprocess.Popen(command, **kwargs)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            try:
                _kill_proc_tree(proc.pid)
            except (OSError, subprocess.TimeoutExpired):
                pass
            try:
                proc.wait(timeout=3)
                status = "process exited after termination request"
            except subprocess.TimeoutExpired:
                status = "termination could not be confirmed"
            partial = _process_output(exc.output, exc.stderr)
            message = f"Error: timed out after {timeout}s ({status})"
            return message + (f"\n{partial}" if partial else "")
        return _process_output(stdout, stderr) or "(no output)"
    except Exception as e:
        return f"Error: {e}"
    finally:
        if proc is not None:
            _close_process_pipes(proc)


# ── Grep ──────────────────────────────────────────────────────────────────

def _has_rg() -> bool:
    try:
        subprocess.run(["rg", "--version"], capture_output=True, check=True, encoding='utf-8', errors='replace')
        return True
    except Exception:
        return False


def _grep(
    pattern: str,
    path: str = None,
    glob: str = None,
    output_mode: str = "files_with_matches",
    case_insensitive: bool = False,
    context: int = 0,
    cwd: str = None,
) -> str:
    use_rg = _has_rg()
    cmd = ["rg" if use_rg else "grep", "--no-heading"]
    if case_insensitive:
        cmd.append("-i")
    if output_mode == "files_with_matches":
        cmd.append("-l")
    elif output_mode == "count":
        cmd.append("-c")
    else:
        cmd.append("-n")
        if context:
            cmd += ["-C", str(context)]
    if glob:
        cmd += (["--glob", glob] if use_rg else ["--include", glob])
    cmd.append(pattern)
    cmd.append(path or cwd or str(Path.cwd()))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        out = r.stdout.strip()
        return out[:20000] if out else "No matches found"
    except Exception as e:
        return f"Error: {e}"

"""tools_shell.py — Shell tool implementations: Bash, Grep."""
from __future__ import annotations

import os
import codecs
from collections import deque
import functools
import io
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from jjkingcode.tools.registry import ToolOutcome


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
    re.compile(r"(?:agri\.sqlite3|review_drafts\.sqlite3)"),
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
    for pipe in (proc.stdout, proc.stderr):
        if pipe is None:
            continue
        try:
            # Buffered close can wait on communicate's background reader.
            if isinstance(pipe, io.TextIOWrapper):
                raw = getattr(pipe.buffer, "raw", pipe.buffer)
                raw.close()
            else:
                getattr(pipe, "raw", pipe).close()
        except (OSError, ValueError):
            pass


def _request_process_stop(proc, terminate_process=None):
    if callable(terminate_process):
        return terminate_process(proc)
    _kill_proc_tree(proc.pid)
    return None


def _stream_process(proc, timeout, cancel_check, on_output, on_unconfirmed_stop, terminate_process=None, *, keep_tail: bool = True):
    """Drain both pipes with bounded memory while preserving cancellation checks."""
    chunks = queue.Queue(maxsize=32)
    done = threading.Event()
    tail_cap = 32000

    def read_pipe(stream, pipe):
        try:
            while not done.is_set():
                data = pipe.read1(32768)
                if not data:
                    break
                while not done.is_set():
                    try:
                        chunks.put((stream, data), timeout=0.1)
                        break
                    except queue.Full:
                        pass
        except (OSError, ValueError):
            pass
        finally:
            while not done.is_set():
                try:
                    chunks.put((stream, None), timeout=0.1)
                    break
                except queue.Full:
                    pass

    readers = [threading.Thread(target=read_pipe, args=(name, pipe), daemon=True)
               for name, pipe in (("stdout", proc.stdout), ("stderr", proc.stderr))]
    for reader in readers:
        reader.start()
    decoders = {name: codecs.getincrementaldecoder("utf-8")("replace") for name in ("stdout", "stderr")}
    tail_parts = {"stdout": deque(), "stderr": deque()}
    tail_lens = {"stdout": 0, "stderr": 0}
    ended, truncated = set(), False
    deadline, stopping_deadline, reason = time.monotonic() + timeout, None, "exited"
    confirmed = True
    try:
        while len(ended) < 2 or proc.poll() is None:
            now = time.monotonic()
            if stopping_deadline is None and (callable(cancel_check) and cancel_check() or now >= deadline):
                reason = "cancelled" if callable(cancel_check) and cancel_check() else "timeout"
                stop_result = _request_process_stop(proc, terminate_process)
                if stop_result is False:
                    confirmed = False
                stopping_deadline = now + 3
            if stopping_deadline is not None and now >= stopping_deadline:
                confirmed = False
                if proc.poll() is None:
                    try:
                        _kill_proc_tree(proc.pid)
                        proc.wait(timeout=1)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if callable(on_unconfirmed_stop):
                    on_unconfirmed_stop()
                break
            if len(ended) == 2:
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
                continue
            try:
                stream, data = chunks.get(timeout=0.1)
            except queue.Empty:
                continue
            text = decoders[stream].decode(data or b"", final=data is None)
            if text:
                if callable(on_output):
                    on_output(stream, text)
                if keep_tail:
                    if len(text) >= tail_cap:
                        truncated = truncated or tail_lens[stream] > 0 or len(text) > tail_cap
                        tail_parts[stream].clear()
                        tail_parts[stream].append(text[-tail_cap:])
                        tail_lens[stream] = tail_cap
                    else:
                        buf = tail_parts[stream]
                        buf.append(text)
                        total = tail_lens[stream] + len(text)
                        if total > tail_cap:
                            truncated = True
                            while buf and total - len(buf[0]) >= tail_cap:
                                total -= len(buf.popleft())
                        tail_lens[stream] = total
            if data is None:
                ended.add(stream)
        stdout_tail = "".join(tail_parts["stdout"])[-tail_cap:] if keep_tail else ""
        stderr_tail = "".join(tail_parts["stderr"])[-tail_cap:] if keep_tail else ""
        return stdout_tail, stderr_tail, {
            "exit_code": proc.poll(), "reason": reason,
            "termination_confirmed": confirmed, "output_truncated": truncated,
        }
    finally:
        done.set()
        _close_process_pipes(proc)
        for reader in readers:
            reader.join(timeout=0.2)


def _active_python_env() -> tuple[Path | None, Path | None]:
    """Return (bin_dir, virtual_env_prefix) when running inside an isolated Python env."""
    bin_name = "Scripts" if sys.platform == "win32" else "bin"
    prefix = Path(sys.prefix)
    if sys.prefix != sys.base_prefix:
        candidate = prefix / bin_name
        bin_dir = candidate if candidate.is_dir() else Path(os.path.abspath(sys.executable)).parent
        return (bin_dir if bin_dir.is_dir() else None), prefix
    conda_prefix = os.environ.get("CONDA_PREFIX")
    if conda_prefix:
        try:
            if Path(conda_prefix).resolve() == prefix.resolve():
                candidate = prefix / bin_name
                bin_dir = candidate if candidate.is_dir() else Path(os.path.abspath(sys.executable)).parent
                return (bin_dir if bin_dir.is_dir() else None), None
        except OSError:
            pass
    return None, None


def _bash_subprocess_env() -> dict[str, str] | None:
    """Build a child env with the active virtual environment's bin dir prepended to PATH."""
    bin_dir, venv_prefix = _active_python_env()
    if bin_dir is None:
        return None
    env = os.environ.copy()
    bin_str = str(bin_dir)
    norm_bin = os.path.normcase(os.path.normpath(bin_str))
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    filtered = [p for p in existing if os.path.normcase(os.path.normpath(p)) != norm_bin]
    env["PATH"] = os.pathsep.join([bin_str, *filtered])
    if venv_prefix is not None:
        env["VIRTUAL_ENV"] = str(venv_prefix)
    return env


def _bash(command: str, timeout: int = 30, cwd: str = None,
          shell_policy: str = "allow", session_id: str = "default", cancel_check=None,
          on_unconfirmed_stop=None, on_output=None, on_exit=None, redact_output=None,
          process_factory=None, terminate_process=None, before_start=None) -> str:
    if shell_policy == "deny":
        return "Error: Bash execution is disabled (shell_policy=deny)."
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 3600:
        return "Error: Bash timeout must be between 0 and 3600 seconds."
    if callable(cancel_check) and cancel_check():
        return "Error: command cancelled before starting."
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
    streaming = callable(on_output) or callable(on_exit)
    kwargs = dict(shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd or os.getcwd())
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    proc = None
    try:
        if callable(before_start):
            try:
                before_start()
            except Exception:
                pass  # A checkpoint failure does not prevent the original run.
        if callable(process_factory):
            options = {key: kwargs[key] for key in ("stdout", "stderr", "cwd") if key in kwargs}
            proc = process_factory(command, **options)
        else:
            env = _bash_subprocess_env()
            if env is not None:
                kwargs["env"] = env
            proc = subprocess.Popen(command, **kwargs)
        stdout, stderr, outcome = _stream_process(proc, timeout, cancel_check, on_output, on_unconfirmed_stop, terminate_process)
        if callable(on_exit):
            on_exit(outcome)
        output = _process_output(stdout, stderr)
        if callable(redact_output):
            output = redact_output(output)
        if outcome["output_truncated"]:
            output = "[Output truncated by the streaming limit.]\n" + output
        if not outcome["termination_confirmed"]:
            return "Error: process termination could not be confirmed.\n" + output
        if outcome["reason"] == "cancelled":
            return "Error: command cancelled; process stopped.\n" + output
        if outcome["reason"] == "timeout":
            return f"Error: timed out after {timeout}s (process exited after termination request)\n" + output
        if streaming and outcome["exit_code"] != 0:
            return f"Error: command exited with code {outcome['exit_code']}.\n" + output
        return output or "(no output)"
    except Exception as e:
        if proc is not None and getattr(proc, "poll", lambda: 0)() is None:
            try:
                stopped = _request_process_stop(proc, terminate_process)
                proc.wait(timeout=3)
                if stopped is False and callable(on_unconfirmed_stop):
                    on_unconfirmed_stop()
            except (OSError, subprocess.TimeoutExpired):
                if callable(on_unconfirmed_stop):
                    on_unconfirmed_stop()
        return f"Error: {e}"
    finally:
        if proc is not None:
            _close_process_pipes(proc)


# ── Grep ──────────────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=4)
def _has_rg(path_env: str | None = None) -> bool:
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
    use_rg = _has_rg(os.environ.get("PATH", ""))
    cmd = ["rg", "--no-heading"] if use_rg else ["grep", "-r", "-E", "-I"]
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
    from jjkingcode.tools.security import secret_search_excludes
    root = Path(path or cwd or Path.cwd()).resolve()
    if not use_rg:
        cmd += ["--exclude-dir=.git", "--exclude-dir=node_modules", "--exclude-dir=.venv"]
    for name in secret_search_excludes(root):
        if use_rg:
            cmd += ["--glob", f"!{name}"]
        else:
            cmd += [f"--exclude={name}", f"--exclude-dir={name}"]
    cmd += ["-e", pattern, "--", str(root)]
    limit = 20_000
    out = error = pending = ""
    full = False
    newlines = io.IncrementalNewlineDecoder(None, translate=True)
    filter_counts = not use_rg and output_mode == "count"

    def collect(stream, text, final=False):
        nonlocal out, error, pending, full
        if stream == "stderr":
            error = (error + text)[:500]
            return
        if full:
            return
        text = newlines.decode(text, final=final)
        if filter_counts:
            # grep -c emits zero counts, and a pipe read can split a filename.
            lines = (pending + text).split("\n")
            pending = "" if final else lines.pop()
            text = "".join(line + "\n" for line in lines if line and line != "0" and not line.endswith(":0"))
        if not out:
            text = text.lstrip()
        room = limit - len(out)
        out += text[:room]
        # A space at the cutoff is significant only if more non-space text follows.
        full = len(out) == limit and (not out[-1].isspace() or bool(text[room:].strip()))

    try:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=sys.platform != "win32") as proc:
            _, _, outcome = _stream_process(
                proc, 30, lambda: full, collect, None, lambda p: p.kill(), keep_tail=False,
            )
        if outcome["reason"] == "timeout":
            return ToolOutcome("Error: search timed out after 30s", "error", "grep_timeout")
        collect("stdout", "", final=True)
        if out:
            return out if full else out.rstrip()
        if proc.returncode not in (0, 1):
            detail = error.strip() or f"exit code {proc.returncode}"
            return ToolOutcome(f"Error: {cmd[0]} failed: {detail}", "error", "grep_failed", exit_code=proc.returncode)
        return "No matches found"
    except Exception as e:
        return ToolOutcome(f"Error: {e}", "error", "grep_failed")

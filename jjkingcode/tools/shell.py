"""tools_shell.py — Shell tool implementations: Bash, Grep."""
from __future__ import annotations

import os
import codecs
import queue
import re
import subprocess
import sys
import threading
import time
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
                getattr(pipe, "raw", pipe).close()
        except (OSError, ValueError):
            pass


def _request_process_stop(proc, terminate_process=None):
    if callable(terminate_process):
        return terminate_process(proc)
    _kill_proc_tree(proc.pid)
    return None


def _stream_process(proc, timeout, cancel_check, on_output, on_unconfirmed_stop, terminate_process=None):
    """Drain both pipes with bounded memory while preserving cancellation checks."""
    chunks = queue.Queue(maxsize=32)
    done = threading.Event()

    def read_pipe(stream, pipe):
        try:
            while not done.is_set():
                data = pipe.read1(4096)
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
    tails = {"stdout": "", "stderr": ""}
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
            try:
                stream, data = chunks.get(timeout=0.1)
            except queue.Empty:
                continue
            text = decoders[stream].decode(data or b"", final=data is None)
            if text:
                if callable(on_output):
                    on_output(stream, text)
                combined = tails[stream] + text
                truncated = truncated or len(combined) > 32000
                tails[stream] = combined[-32000:]
            if data is None:
                ended.add(stream)
        return tails["stdout"], tails["stderr"], {
            "exit_code": proc.poll(), "reason": reason,
            "termination_confirmed": confirmed, "output_truncated": truncated,
        }
    finally:
        done.set()
        _close_process_pipes(proc)
        for reader in readers:
            reader.join(timeout=0.2)


def _bash(command: str, timeout: int = 30, cwd: str = None,
          shell_policy: str = "allow", session_id: str = "default", cancel_check=None,
          on_unconfirmed_stop=None, on_output=None, on_exit=None, redact_output=None,
          process_factory=None, terminate_process=None) -> str:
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
    if not streaming:
        kwargs.update(text=True, encoding="utf-8", errors="replace")
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    proc = None
    try:
        if callable(process_factory):
            options = {key: kwargs[key] for key in ("stdout", "stderr", "cwd", "text", "encoding", "errors") if key in kwargs}
            proc = process_factory(command, **options)
        else:
            proc = subprocess.Popen(command, **kwargs)
        if streaming:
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
            if outcome["exit_code"] != 0:
                return f"Error: command exited with code {outcome['exit_code']}.\n" + output
            return output or "(no output)"
        try:
            if not callable(cancel_check):
                stdout, stderr = proc.communicate(timeout=timeout)
            else:
                deadline = time.monotonic() + timeout
                while True:
                    if cancel_check():
                        stop_result = _request_process_stop(proc, terminate_process)
                        try:
                            stdout, stderr = proc.communicate(timeout=3)
                            partial = _process_output(stdout, stderr)
                            if stop_result is False:
                                if callable(on_unconfirmed_stop):
                                    on_unconfirmed_stop()
                                return "Error: cancellation requested; process termination could not be confirmed." + (f"\n{partial}" if partial else "")
                            return "Error: command cancelled; process stopped." + (f"\n{partial}" if partial else "")
                        except subprocess.TimeoutExpired:
                            if callable(on_unconfirmed_stop):
                                on_unconfirmed_stop()
                            return "Error: cancellation requested; process termination could not be confirmed."
                    remaining = deadline - time.monotonic()
                    try:
                        stdout, stderr = proc.communicate(timeout=max(0.01, min(0.2, remaining)))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise
        except subprocess.TimeoutExpired as exc:
            stop_result = _request_process_stop(proc, terminate_process)
            try:
                proc.wait(timeout=3)
                status = "process exited after termination request" if stop_result is not False else "termination could not be confirmed"
                if stop_result is False and callable(on_unconfirmed_stop):
                    on_unconfirmed_stop()
            except subprocess.TimeoutExpired:
                status = "termination could not be confirmed"
                if callable(on_unconfirmed_stop):
                    on_unconfirmed_stop()
            partial = _process_output(exc.output, exc.stderr)
            message = f"Error: timed out after {timeout}s ({status})"
            return message + (f"\n{partial}" if partial else "")
        return _process_output(stdout, stderr) or "(no output)"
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
    # grep needs its own flags: it rejects ripgrep's --no-heading outright, and
    # without -r it won't descend into a directory. -E keeps the regex dialect
    # close to ripgrep's; -I skips binary files as ripgrep does.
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
    cmd += ["-e", pattern]
    cmd.append(path or cwd or str(Path.cwd()))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        out = r.stdout.strip()
        if not use_rg and output_mode == "count":
            # grep -c lists every file it read; ripgrep only those that match.
            out = "\n".join(l for l in out.splitlines() if not l.endswith(":0"))
        if out:
            return out[:20000]
        # Both tools exit 1 for "nothing matched" and 2+ for a real failure
        # (bad regex, unreadable path, unsupported flag). Reporting the latter
        # as "No matches found" tells the model the text isn't there.
        if r.returncode > 1:
            return f"Error: {cmd[0]} failed: {r.stderr.strip()[:500] or f'exit code {r.returncode}'}"
        return "No matches found"
    except Exception as e:
        return f"Error: {e}"

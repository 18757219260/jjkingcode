"""Managed cloudflared Quick Tunnel subprocess wrapper."""
from __future__ import annotations

import atexit
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared() -> str:
    """Locate the cloudflared binary on PATH or ~/.local/bin."""
    found = shutil.which("cloudflared")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "cloudflared"
    if local_bin.is_file():
        return str(local_bin)
    raise FileNotFoundError(
        "未找到 cloudflared（已检查 PATH 与 ~/.local/bin/cloudflared）。"
        "如需仅局域网访问，请改用 --no-tunnel --lan。"
    )


class CloudflaredTunnel:
    """Lifecycle-managed cloudflared quick tunnel pointing at localhost:port."""

    def __init__(self, port: int, *, protocol: str = "http2") -> None:
        self.port = port
        self.protocol = protocol
        self.binary = find_cloudflared()
        self.public_url: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._url_event = threading.Event()
        self._ready_event = threading.Event()
        self._logs: deque[str] = deque(maxlen=40)
        self._lock = threading.Lock()
        self._stopped = False

    def _read_output(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                with self._lock:
                    self._logs.append(line)
                if not self._url_event.is_set():
                    match = _TRYCLOUDFLARE_RE.search(line)
                    if match:
                        self.public_url = match.group(0)
                        self._url_event.set()
                if "Registered tunnel connection" in line:
                    self._ready_event.set()
        except OSError:
            pass

    def tail_logs(self) -> str:
        with self._lock:
            return "\n".join(self._logs)

    def start(self, timeout: float = 30.0) -> str:
        if self._proc is not None:
            raise RuntimeError("tunnel already started")
        cmd = [
            self.binary,
            "tunnel",
            "--url",
            f"http://127.0.0.1:{self.port}",
            "--no-autoupdate",
            "--protocol",
            self.protocol,
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        atexit.register(self.stop)
        self._reader = threading.Thread(target=self._read_output, args=(self._proc,), daemon=True)
        self._reader.start()

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._url_event.wait(timeout=0.25):
                break
            code = self._proc.poll()
            if code is not None:
                raise RuntimeError(
                    f"cloudflared 提前退出（退出码 {code}）：\n{self.tail_logs()}"
                )

        if not self._url_event.is_set() or not self.public_url:
            logs = self.tail_logs()
            self.stop()
            raise RuntimeError(f"等待 cloudflared 分配公网地址超时（{timeout:.0f}s）：\n{logs}")

        # Give cloudflared a short window to finish edge connection registration.
        remaining = max(0.0, min(8.0, deadline - time.monotonic()))
        if remaining > 0 and not self._ready_event.is_set():
            self._ready_event.wait(timeout=remaining)

        return self.public_url

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except OSError:
                    pass
            except OSError:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
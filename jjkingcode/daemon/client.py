"""Local daemon RPC client shared by runtime services, without CLI imports."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import socket
from typing import Any

from . import auth, discovery, API_VERSION, API_VERSION_HEADER

RPC_TIMEOUT_S = 2.0


def _resolve_token_path(info: dict) -> Path:
    recorded = info.get("token_path")
    if isinstance(recorded, str) and recorded:
        return Path(recorded).expanduser()
    from .service import DEFAULT_TOKEN_PATH
    return DEFAULT_TOKEN_PATH


def call_rpc(method: str, params: Any = None) -> tuple[bool, Any]:
    info = discovery.locate()
    if info is None:
        return False, "not running"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       **({"params": params} if params is not None else {})}).encode("utf-8")
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body)),
               "Host": "localhost", API_VERSION_HEADER: API_VERSION}
    transport, address = info.get("transport"), info.get("address", "")
    if transport == "tcp":
        headers["Authorization"] = "Bearer " + auth.load_or_create_token(_resolve_token_path(info))
        return _post_tcp(address, "/rpc", body, headers)
    if transport == "unix":
        return _post_unix(address, "/rpc", body, headers)
    return False, f"unknown transport: {transport}"


def _post_tcp(address: str, path: str, body: bytes, headers: dict) -> tuple[bool, Any]:
    try:
        host, port = address.rsplit(":", 1)
        connection = http.client.HTTPConnection(host, int(port), timeout=RPC_TIMEOUT_S)
    except (TypeError, ValueError):
        return False, f"bad address: {address}"
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        if response.status >= 400:
            return False, f"http {response.status}: {raw[:200].decode('utf-8', 'replace')}"
        try:
            return True, json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            return False, "non-JSON response"
    except Exception as exc:
        return False, str(exc)
    finally:
        connection.close()


def _post_unix(address: str, path: str, body: bytes, headers: dict) -> tuple[bool, Any]:
    if not hasattr(socket, "AF_UNIX"):
        return False, "Unix sockets not supported on this platform"
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(RPC_TIMEOUT_S)
    try:
        connection.connect(address)
        lines = [f"POST {path} HTTP/1.1", *(f"{name}: {value}" for name, value in headers.items()),
                 "Connection: close", "", ""]
        connection.sendall("\r\n".join(lines).encode("ascii") + body)
        chunks = []
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
    except Exception as exc:
        return False, str(exc)
    finally:
        connection.close()
    head, separator, tail = raw.partition(b"\r\n\r\n")
    if not separator:
        return False, "malformed response"
    status_line = head.split(b"\r\n", 1)[0].decode("ascii", "replace")
    parts = status_line.split(" ", 2)
    if len(parts) < 2:
        return False, "malformed status line"
    try:
        status = int(parts[1])
    except ValueError:
        return False, "non-numeric status"
    if status >= 400:
        return False, f"http {status}: {tail[:200].decode('utf-8', 'replace')}"
    try:
        return True, json.loads(tail.decode("utf-8"))
    except (UnicodeError, ValueError):
        return False, "non-JSON response"

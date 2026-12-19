"""OAuth 2.0 token management for MCP HTTP servers (Web server runtime).

Supports reading persisted tokens from ~/.jjkingcode/mcp_oauth.json,
discovering OAuth metadata (RFC 9728 / RFC 8414), and refreshing expired
tokens via refresh_token without interactive terminal/browser popups.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Optional

_TOKEN_STORE = Path.home() / ".jjkingcode" / "mcp_oauth.json"


# ── Token persistence ─────────────────────────────────────────────────────────

def _load_store() -> dict:
    try:
        return json.loads(_TOKEN_STORE.read_text())
    except Exception:
        return {}


def _save_store(data: dict) -> None:
    _TOKEN_STORE.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_TOKEN_STORE.parent, 0o700)
    except OSError:
        pass
    tmp = _TOKEN_STORE.with_suffix(_TOKEN_STORE.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, _TOKEN_STORE)


# ── OAuth metadata discovery & refresh ────────────────────────────────────────

def _discover(resource_url: str, extra_headers: dict) -> dict:
    """Return authorization server metadata for the given MCP resource URL."""
    import httpx
    parsed = urllib.parse.urlparse(resource_url)
    path_suffix = parsed.path.lstrip("/")
    well_known_candidates = []
    if path_suffix:
        well_known_candidates.append(
            f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource/{path_suffix}"
        )
    well_known_candidates.append(
        f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource"
    )

    resource_meta = None
    for url in well_known_candidates:
        try:
            r = httpx.get(url, headers=extra_headers, timeout=10, follow_redirects=True)
            if r.status_code == 200:
                resource_meta = r.json()
                break
        except Exception:
            continue

    if not resource_meta:
        raise RuntimeError(f"Could not discover OAuth metadata for {resource_url}")

    auth_servers = resource_meta.get("authorization_servers", [])
    if not auth_servers:
        raise RuntimeError(f"No authorization_servers in OAuth metadata for {resource_url}")

    as_base = auth_servers[0].rstrip("/")
    as_meta_url = f"{as_base}/.well-known/oauth-authorization-server"
    r = httpx.get(as_meta_url, timeout=10, follow_redirects=True)
    if r.status_code != 200:
        raise RuntimeError(f"Failed to fetch authorization server metadata from {as_meta_url}: {r.status_code}")
    return r.json()


def _refresh_token(token_endpoint: str, client_id: str, refresh: str) -> dict:
    import httpx
    r = httpx.post(token_endpoint, data={
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
    }, timeout=15)
    r.raise_for_status()
    return r.json()


# ── OAuthSession ──────────────────────────────────────────────────────────────

class OAuthSession:
    """Manages stored OAuth access/refresh tokens for one MCP HTTP server."""

    def __init__(self, server_name: str, resource_url: str,
                 extra_headers: dict | None = None):
        self._name = server_name
        self._resource_url = resource_url
        self._extra_headers = extra_headers or {}
        self._lock = threading.Lock()
        self._as_meta: Optional[dict] = None

    def get_token(self) -> str:
        """Return a valid stored access token, refreshing when possible."""
        with self._lock:
            store = _load_store()
            entry = store.get(self._name, {})

            if entry.get("access_token") and not self._is_expired(entry):
                return entry["access_token"]

            if entry.get("refresh_token") and entry.get("client_id"):
                try:
                    meta = self._as_metadata()
                    tokens = _refresh_token(
                        meta["token_endpoint"],
                        entry["client_id"],
                        entry["refresh_token"],
                    )
                    entry = self._merge_tokens(entry, tokens)
                    store[self._name] = entry
                    _save_store(store)
                    return entry["access_token"]
                except Exception:
                    pass

            raise RuntimeError(
                f"OAuth authorization required for MCP server '{self._name}', "
                "and interactive terminal/browser login is unavailable in Web server mode. "
                "Provide a valid Authorization header in MCP server config or store a valid token in ~/.jjkingcode/mcp_oauth.json."
            )

    def clear(self) -> None:
        """Remove stored tokens."""
        store = _load_store()
        store.pop(self._name, None)
        _save_store(store)

    def _as_metadata(self) -> dict:
        if self._as_meta is None:
            self._as_meta = _discover(self._resource_url, self._extra_headers)
        return self._as_meta

    @staticmethod
    def _is_expired(entry: dict) -> bool:
        exp = entry.get("expires_at")
        if exp is None:
            return False
        return time.time() >= exp - 60

    @staticmethod
    def _merge_tokens(entry: dict, tokens: dict) -> dict:
        entry["access_token"] = tokens["access_token"]
        if "refresh_token" in tokens:
            entry["refresh_token"] = tokens["refresh_token"]
        if "expires_in" in tokens:
            entry["expires_at"] = time.time() + int(tokens["expires_in"])
        else:
            entry.pop("expires_at", None)
        return entry

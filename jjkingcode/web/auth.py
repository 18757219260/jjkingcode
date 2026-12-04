"""Local secret management for encrypting stored API credentials.

Single-user local workbench: login passwords and JWT cookies are no longer used.
The 32-byte server secret is persisted to ~/.jjkingcode/web_secret (mode 0600)
for HKDF-SHA256 derivation of the AES-256-GCM key used by db.repo.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Optional

_SECRET_PATH = Path.home() / ".jjkingcode" / "web_secret"


def _load_or_create_secret() -> str:
    """Return a stable 32-byte URL-safe secret, creating it on first use.

    The on-disk fallback must be readable only by the owner. If we can't
    enforce 0o600 we refuse to persist it — falling back to a per-run
    in-memory secret rather than writing a world-readable token file.
    """
    env = os.environ.get("JJKINGCODE_WEB_SECRET")
    if env:
        return env
    try:
        if _SECRET_PATH.exists():
            st = _SECRET_PATH.stat()
            mode = st.st_mode & 0o777
            if mode & 0o077:
                raise RuntimeError(
                    f"web_secret at {_SECRET_PATH} has insecure permissions "
                    f"{oct(mode)}. Run: chmod 600 '{_SECRET_PATH}' "
                    f"or set JJKINGCODE_WEB_SECRET in the environment."
                )
            return _SECRET_PATH.read_text().strip()
    except RuntimeError:
        raise
    except OSError:
        pass

    secret = secrets.token_urlsafe(32)
    try:
        _SECRET_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return secret
    try:
        fd = os.open(str(_SECRET_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, secret.encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(_SECRET_PATH, 0o600)
        st = _SECRET_PATH.stat()
        if st.st_mode & 0o077:
            try:
                _SECRET_PATH.unlink()
            except OSError:
                pass
            return secret
    except OSError:
        return secret
    return secret


_JWT_SECRET: Optional[str] = None


def _secret() -> str:
    global _JWT_SECRET
    if _JWT_SECRET is None:
        _JWT_SECRET = _load_or_create_secret()
    return _JWT_SECRET

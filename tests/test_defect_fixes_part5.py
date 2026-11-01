"""Unit tests verifying eradication of code and logic redundancy (Part 5)."""
from __future__ import annotations

from pathlib import Path

import pytest


def test_agri_folder_removed_and_skill_owns_domain_storage():
    """No old domain package or compatibility shell remains in the framework."""
    root = Path(__file__).resolve().parents[1]
    assert not (root / "jjkingcode" / "agri").exists()
    from agri_structed.storage import SQLiteStore
    from jjkingcode.common.media import MediaManager
    assert SQLiteStore.__module__ == "agri_structed.storage"
    assert MediaManager.__module__ == "jjkingcode.common.media"


def test_compaction_dead_function_removed():
    """Verify dead _count_str_chars function is eradicated from compaction.py."""
    import jjkingcode.core.compaction as compaction

    assert not hasattr(compaction, "_count_str_chars"), "_count_str_chars should be removed"
    assert hasattr(compaction, "_count_chars")
    assert hasattr(compaction, "estimate_tokens")
    assert compaction.estimate_tokens([{"role": "user", "content": "Hello world"}]) > 0


def test_browser_uses_central_registry_truncation():
    """Verify browser.py does not define a redundant private _truncate function."""
    import jjkingcode.tools.browser as browser

    assert not hasattr(browser, "_truncate"), "browser._truncate should be removed in favor of registry output capping"


def test_security_jwt_user_id_reuses_auth_module(monkeypatch):
    """The ASGI security boundary accepts both supported JWT cookie names."""
    from jjkingcode.web import auth, security

    token = auth.issue_token(42, "testuser")
    assert security.get_jwt_user_id(f"ccjwt={token}; other=foo") == 42
    assert security.get_jwt_user_id(f"cctoken={token}; other=bar") == 42
    assert security.get_jwt_user_id("invalid=token") is None


def test_server_csrf_rejection_no_duplicate_cors_headers(monkeypatch):
    """A real ASGI CSRF rejection emits exactly one allowed-origin header."""
    from fastapi.testclient import TestClient
    from jjkingcode.web.asgi import create_app

    client = TestClient(create_app(base_config={}, allowed_origins=("http://localhost:8080",)))
    try:
        response = client.post("/api/prompt", content=b"{}", headers={
            "Origin": "http://localhost:8080", "Cookie": "ccsrf=token1", "X-CSRF-Token": "token2",
        })
    finally:
        client.close()
    assert response.status_code == 403
    assert response.json()["error"] == "csrf token mismatch"
    assert response.headers.get_list("access-control-allow-origin") == ["http://localhost:8080"]


def test_server_content_length_validation_consolidated(monkeypatch):
    """Invalid and negative lengths are rejected at the ASGI HTTP boundary."""
    from asgi_http import request

    for bad_len in ("abc", "-5"):
        response = request("/api/prompt", method="POST", headers=f"Content-Length: {bad_len}\r\n")
        assert response.startswith(b"HTTP/1.1 400 Bad Request")
        assert b"invalid Content-Length" in response


def test_attachment_validation_helper_exported():
    """Verify attachments module exports validate_attachment helper to prevent redundant checks."""
    from jjkingcode.web import attachments

    assert hasattr(attachments, "validate_attachment")
    with pytest.raises(Exception):
        attachments.validate_attachment("bad.exe", "application/octet-stream", b"dummy")

    suffix, mime = attachments.validate_attachment("file.txt", "text/plain", b"hello")
    assert suffix == ".txt"
    assert mime == "text/plain"

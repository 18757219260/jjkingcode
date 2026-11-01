from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from jjkingcode.core import runtime
from jjkingcode.tools import interaction
from jjkingcode.tools import files
from jjkingcode.tools import web
from jjkingcode.tools import browser


# ── 1. AskUserQuestion in Web and Terminal ────────────────────────────────────

def test_ask_user_question_web_turn_does_not_deadlock():
    """Verify _ask_user_question does not block for 300s when in_web_turn is True."""
    cfg = {"_session_id": "test_web_ask"}
    ctx = runtime.get_session_ctx("test_web_ask")
    ctx.in_web_turn = True

    result_holder = []
    def runner():
        res = interaction._ask_user_question(
            "请问您种植的水稻品种是常规稻还是杂交稻？",
            options=[{"label": "常规稻"}, {"label": "杂交稻"}],
            config=cfg,
        )
        result_holder.append(res)

    import threading
    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(timeout=0.5)

    try:
        assert not t.is_alive(), "Test deadlocked: _ask_user_question blocked in web turn!"
        assert len(result_holder) == 1
        res = result_holder[0]
        assert "Web" in res or "web" in res or "reply" in res or "text" in res
    finally:
        ctx.in_web_turn = False


def test_missing_interactive_channel_never_reads_server_stdin(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("server stdin fallback"))
    assert interaction.ask_input_interactive("Enter something: ", config={}) == "n"


# ── 2. files.py passes config to get_context_limit ────────────────────────────

def test_files_maybe_redirect_respects_config_context_window(monkeypatch):
    """Verify _maybe_redirect_to_summarize passes config to get_context_limit."""
    captured_config = []

    def mock_get_context_limit(model, config=None):
        captured_config.append(config)
        return 16000

    monkeypatch.setattr("jjkingcode.core.compaction.get_context_limit", mock_get_context_limit)

    cfg = {"model": "custom/agri-llm", "context_window": 16000}
    # Provide text > 8000 chars to reach get_context_limit
    sample_text = "田块农事记录内容。" * 1000

    files._maybe_redirect_to_summarize(sample_text, "records.txt", cfg)

    assert len(captured_config) == 1, "get_context_limit must be called"
    assert captured_config[0] is cfg, "config must be forwarded to get_context_limit"


def test_summarize_large_file_respects_config_context_window(tmp_path, monkeypatch):
    """Verify _summarize_large_file passes config to get_context_limit."""
    captured_config = []

    def mock_get_context_limit(model, config=None):
        captured_config.append(config)
        return 16000

    monkeypatch.setattr("jjkingcode.core.compaction.get_context_limit", mock_get_context_limit)
    monkeypatch.setattr(files, "_plan_chunks", lambda content, model_ctx: ["chunk1"])
    monkeypatch.setattr(files, "_summarize_chunk_via_llm", lambda *a, **k: "chunk summary")

    test_file = tmp_path / "large_note.txt"
    test_file.write_text("大量农事记录数据" * 500, encoding="utf-8")

    cfg = {"model": "custom/agri-llm", "context_window": 16000}
    files._summarize_large_file({"file_path": str(test_file)}, cfg)

    assert len(captured_config) == 1, "get_context_limit must be called"
    assert captured_config[0] is cfg, "config must be forwarded to get_context_limit"


# ── 3. web.py running event loop safety & User-Agent ──────────────────────────

def test_web_stream_in_running_event_loop_does_not_crash():
    """Verify _stream_bounded_identity_bytes executes safely within an active event loop."""
    from unittest.mock import AsyncMock
    fake_httpx = MagicMock()
    client_mock = MagicMock()
    fake_httpx.AsyncClient.return_value.__aenter__ = AsyncMock(return_value=client_mock)
    fake_httpx.AsyncClient.return_value.__aexit__ = AsyncMock(return_value=None)

    resp_mock = MagicMock()
    resp_mock.headers = {"content-encoding": "identity"}
    resp_mock.status_code = 200
    resp_mock.encoding = "utf-8"
    resp_mock.raise_for_status = MagicMock()
    resp_mock.aclose = AsyncMock()

    async def async_iter():
        yield b"<html>weather info</html>"

    resp_mock.aiter_raw = MagicMock(side_effect=lambda: async_iter())
    client_mock.send = AsyncMock(return_value=resp_mock)

    async def run_in_loop():
        # Call the synchronous function from inside an active asyncio event loop
        return web._stream_bounded_identity_bytes(
            fake_httpx,
            "https://example.com/weather",
            params=None,
            headers={"User-Agent": "JjKingCode/1.0"},
            max_bytes=1000,
            deadline=time.monotonic() + 10,
        )

    import time
    # This must not raise RuntimeError: asyncio.run() cannot be called from a running event loop
    result = asyncio.run(run_in_loop())
    assert result is not None
    raw, truncated, headers, enc, err = result
    assert raw == b"<html>weather info</html>"
    assert err is None


# ── 4. browser.py WebBrowse screenshot persistence and pending_image ──────────

def test_browser_screenshot_persists_and_sets_pending_image(tmp_path, monkeypatch):
    """Verify screenshot saves image to disk and sets pending_image in runtime context."""
    fake_playwright_mod = MagicMock()
    fake_sync = MagicMock()
    fake_playwright_mod.sync_playwright.return_value.__enter__.return_value = fake_sync

    browser_mock = MagicMock()
    page_mock = MagicMock()
    fake_sync.chromium.launch.return_value = browser_mock
    browser_mock.new_page.return_value = page_mock

    # 1x1 dummy png bytes
    dummy_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    page_mock.screenshot.return_value = dummy_png

    import sys
    monkeypatch.setitem(sys.modules, "playwright", fake_playwright_mod)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_playwright_mod)

    target_png = tmp_path / "shot.png"
    cfg = {"_session_id": "test_shot_sess"}

    res = browser._web_browse(
        {"url": "https://example.com", "action": "screenshot", "file_path": str(target_png)},
        cfg,
    )

    # 1. Image must be written to disk
    assert target_png.exists(), "Screenshot must be saved to disk"
    assert target_png.read_bytes() == dummy_png

    # 2. pending_image must be set in runtime context
    ctx = runtime.get_session_ctx("test_shot_sess")
    assert ctx.pending_image is not None, "pending_image must be populated in context"
    import base64
    assert ctx.pending_image == base64.b64encode(dummy_png).decode()

    # 3. Return message must mention the saved file
    assert str(target_png) in res

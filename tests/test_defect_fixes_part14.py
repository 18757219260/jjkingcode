"""Tests for defect fixes and architectural improvements in JjKingCode tools (Part 14).

Covers:
1. Security regression fix:
   - scoped_file_params runs regardless of whether _worktree_cwd is set.
   - fields dictionary in scoped_file_params includes GetDiagnostics.
   - _is_secret_path denies .env and .env.* files.
   - _read_with_overflow_check enforces _check_path_allowed as defense-in-depth.
   - tool_registry.execute_tool intercepts secret paths and out-of-bounds paths even in standard CLI (no _worktree_cwd).
2. Artifacts registration and path traversal guard:
   - jjkingcode.tools auto-loads jjkingcode.tools.artifacts and self-registers PublishArtifact.
   - PublishArtifact tool rejects absolute paths and traversal paths (..) with workspace_path_denied.
3. ReadImage robustness on agricultural GeoTIFF / non-standard TIFF imagery:
   - Non-standard TIFF / GeoTIFF causing normalize_image to fail does not abort or return "Error reading image file".
   - It gracefully continues to OCR / status output without crashing.
   - Standard PNG images properly normalize and mount pending_image.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock
import pytest

from jjkingcode.tools.registry import execute_tool, get_tool
from jjkingcode.tools.security import scoped_file_params, _is_secret_path, _check_path_allowed
from jjkingcode.tools import _read_with_overflow_check
from jjkingcode.tools.artifacts import _publish_artifact
from jjkingcode.tools.file import _read_image
from jjkingcode.core import runtime


# ── Defect 1: scoped_file_params & security in standard CLI ───────────────────

def test_scoped_file_params_without_worktree_cwd(tmp_path, monkeypatch):
    """scoped_file_params must resolve relative paths against Path.cwd() when _worktree_cwd is not set."""
    monkeypatch.chdir(tmp_path)
    test_file = tmp_path / "sample.py"
    test_file.write_text("print('hello')", encoding="utf-8")

    params, denied = scoped_file_params("Read", {"file_path": "sample.py"}, {})
    assert denied is None
    assert params["file_path"] == str(test_file.resolve())


def test_scoped_file_params_includes_get_diagnostics(tmp_path, monkeypatch):
    """scoped_file_params must support GetDiagnostics tool."""
    monkeypatch.chdir(tmp_path)
    test_file = tmp_path / "diagnostics_test.py"
    test_file.write_text("def foo(): pass", encoding="utf-8")

    params, denied = scoped_file_params("GetDiagnostics", {"file_path": "diagnostics_test.py"}, {})
    assert denied is None
    assert params["file_path"] == str(test_file.resolve())


def test_secret_path_denies_dot_env(tmp_path):
    """_is_secret_path must flag .env and actual secret env files while allowing templates like .env.example."""
    assert _is_secret_path(tmp_path / ".env") is True
    assert _is_secret_path(tmp_path / ".env.local") is True
    assert _is_secret_path(tmp_path / ".env.production") is True
    assert _is_secret_path(tmp_path / "regular.txt") is False

    # Flexible exception: harmless templates are allowed
    assert _is_secret_path(tmp_path / ".env.example") is False
    assert _is_secret_path(tmp_path / ".env.sample") is False
    assert _is_secret_path(tmp_path / ".env.template") is False


def test_read_with_overflow_check_enforces_path_allowed(tmp_path):
    """_read_with_overflow_check must enforce _check_path_allowed even if called directly."""
    secret_env = tmp_path / ".env"
    secret_env.write_text("SECRET_KEY=123456", encoding="utf-8")

    res = _read_with_overflow_check({"file_path": str(secret_env)}, {})
    assert "credential denylist" in res or "Error:" in res


def test_execute_tool_blocks_env_file_in_cli_session(tmp_path, monkeypatch):
    """Calling execute_tool on Read with .env in default CLI (no _worktree_cwd) must be blocked."""
    monkeypatch.chdir(tmp_path)
    secret_env = tmp_path / ".env"
    secret_env.write_text("API_KEY=secret_token", encoding="utf-8")

    res = execute_tool("Read", {"file_path": ".env"}, {})
    assert "credential denylist" in res or "Error:" in res


def test_execute_tool_allows_env_example(tmp_path, monkeypatch):
    """Calling execute_tool on Read with .env.example must be allowed."""
    monkeypatch.chdir(tmp_path)
    sample_env = tmp_path / ".env.example"
    sample_env.write_text("API_KEY=your_key_here\nDATABASE_URL=postgres://...", encoding="utf-8")

    res = execute_tool("Read", {"file_path": ".env.example"}, {})
    assert "API_KEY=your_key_here" in res


def test_execute_tool_blocks_out_of_bounds_allowed_root(tmp_path):
    """Calling execute_tool with allowed_root set must block access outside allowed_root without _worktree_cwd."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data", encoding="utf-8")

    res = execute_tool("Read", {"file_path": str(outside)}, {"allowed_root": str(allowed)})
    assert "outside the allowed root" in res or "Error:" in res


# ── Defect 2: Artifacts auto-registration & path traversal protection ─────────

def test_publish_artifact_tool_registered_by_default():
    """PublishArtifact tool must be registered in central tool registry when jjkingcode.tools is loaded."""
    import jjkingcode.tools  # noqa: F401
    tool = get_tool("PublishArtifact")
    assert tool is not None, "PublishArtifact must be registered in tool_registry by default"


def test_publish_artifact_rejects_path_traversal():
    """_publish_artifact must reject absolute paths and parent traversal paths."""
    res_abs = json.loads(_publish_artifact({"file_path": "/etc/passwd"}, {}))
    assert res_abs.get("status") == "error"
    assert res_abs.get("code") == "workspace_path_denied"

    res_traversal = json.loads(_publish_artifact({"file_path": "../secrets.json"}, {}))
    assert res_traversal.get("status") == "error"
    assert res_traversal.get("code") == "workspace_path_denied"

    res_sub_traversal = json.loads(_publish_artifact({"file_path": "sub/../../foo"}, {}))
    assert res_sub_traversal.get("status") == "error"
    assert res_sub_traversal.get("code") == "workspace_path_denied"

    # Flexible: relative path with leading ./ is valid and not rejected with workspace_path_denied
    # (It will reach workspace runtime validation instead of being prematurely blocked)
    res_cur = json.loads(_publish_artifact({"file_path": "./results.csv"}, {}))
    assert res_cur.get("code") != "workspace_path_denied"


# ── Defect 3: ReadImage robustness on GeoTIFF / non-standard imagery ──────────

def test_read_image_handles_geotiff_without_crashing(tmp_path, monkeypatch):
    """If normalize_image raises an exception on corrupted GeoTIFF header, ReadImage must not crash."""
    test_tiff = tmp_path / "corrupted.tif"
    test_tiff.write_bytes(b"invalid_corrupt_data")

    from jjkingcode.common.media import MediaError
    def failing_normalize(data, **kwargs):
        raise MediaError("图片格式不支持或超过2000万像素", code="invalid_image")

    monkeypatch.setattr("jjkingcode.tools.file.normalize_image", failing_normalize)

    cfg = {"_session_id": "test_geotiff_sess"}
    # Call ReadImage in visual mode
    res = _read_image({"file_path": str(test_tiff), "mode": "visual"}, cfg)
    # Corrupt rasters report failure rather than claiming an image was loaded.
    assert res.status == "error"
    assert "Error inspecting GeoTIFF corrupted.tif" in res
    assert "Image loaded" not in res

    ctx = runtime.get_session_ctx("test_geotiff_sess")
    assert ctx.pending_image is None


def test_read_image_rescales_16bit_geotiff_raster_for_vision(tmp_path, monkeypatch):
    """A 16-bit GeoTIFF (e.g. NDVI or DEM) must be flexibly rescaled so vision models can observe it."""
    from PIL import Image
    import io

    # Create a 16-bit single-channel TIFF
    img = Image.new("I;16", (20, 20))
    for x in range(20):
        for y in range(20):
            img.putpixel((x, y), x * 1000 + y * 500)

    tiff_path = tmp_path / "drone_ndvi_field.tif"
    img.save(tiff_path, format="TIFF")

    # Raster containers must bypass ordinary-image normalization entirely.
    def failing_normalize(data, **kwargs):
        raise AssertionError("TIFF must use the raster inspector")

    monkeypatch.setattr("jjkingcode.tools.file.normalize_image", failing_normalize)

    cfg = {"_session_id": "test_ndvi_sess"}
    res = _read_image({"file_path": str(tiff_path), "mode": "visual"}, cfg)

    assert "GeoTIFF Raster: drone_ndvi_field.tif" in res
    assert '"view": "gray"' in res
    assert "Unknown band semantics" in res
    assert "Agricultural Index Distribution" not in res

    # The common raster module mounts a valid preview without guessing NDVI.
    ctx = runtime.get_session_ctx("test_ndvi_sess")
    assert ctx.pending_image is not None, "raster preview should be attached"

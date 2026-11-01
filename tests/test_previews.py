"""Typed preview responses and bounded local document views, with owned fixtures."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_session_files import file_app, ended_run, upload_data
from test_fastapi_web import web_app, register, new_session
from jjkingcode.web.artifact_protocol import PREVIEW_RESPONSE
from jjkingcode.web.artifact_preview import describe
from jjkingcode.common.media import MediaError


def publish(fixture, filename, content):
    _, _, _, uid, _, _ = fixture
    store, run, _ = ended_run(fixture)
    (Path(run["workspace"]) / filename).write_bytes(content)
    result = store.publish_file(uid, run["id"], filename, hashlib.sha256(content).hexdigest())
    return result


def test_artifact_preview_keeps_legacy_projection_and_adds_typed_asset(file_app):
    client, _, _, _, _, _ = file_app
    artifact = publish(file_app, "sample.csv", b"name,value\na,7\n")
    response = client.get(f'/api/artifacts/{artifact["id"]}/preview')
    assert response.status_code == 200, response.text
    result = PREVIEW_RESPONSE.validate_python(response.json())
    assert result.kind == "table" and result.rows == [["a", "7"]]
    assert result.artifact.id == result.asset.id == artifact["id"]
    assert result.asset.source == "artifact" and result.asset.sha256 == artifact["sha256"]
    assert client.get(f'/api/artifacts/{artifact["id"]}/preview', params={"sha256": "0" * 64}).status_code == 409


def test_data_preview_is_versioned_owned_and_does_not_publish_or_reference(file_app):
    client, app, _, _, sid, headers = file_app
    reference = upload_data(file_app, b'{"message":"ordinary JSON"}', "plain.json")
    endpoint = f'/api/data-assets/{reference["id"]}/preview'
    response = client.get(endpoint, params={"sha256": reference["sha256"]})
    assert response.status_code == 200, response.text
    result = PREVIEW_RESPONSE.validate_python(response.json())
    assert result.kind == "text" and "ordinary JSON" in result.text and result.artifact is None
    assert client.get(endpoint).status_code == 400
    assert client.get(endpoint, params={"sha256": "0" * 64}).status_code == 409
    assert client.get(f"/api/runs?session_id={sid}").json()["runs"] == []
    visitor = TestClient(app)
    try:
        _, other_headers = register(visitor, "previewvisitor")
        new_session(visitor, other_headers)
        assert visitor.get(endpoint, params={"sha256": reference["sha256"]}).status_code == 404
    finally:
        visitor.close()


def test_uploaded_large_raster_preview_and_pdf_budget(file_app, web_app):
    from PIL import Image
    from pypdf import PdfWriter

    client, app, _, _, _, _ = file_app
    assert app is web_app[1]

    pixels = bytes(range(256)) * ((3000 * 3000 + 255) // 256)
    image = Image.frombytes("L", (3000, 3000), pixels[: 3000 * 3000])
    raster_bytes = io.BytesIO()
    image.save(raster_bytes, format="TIFF")
    image.close()
    raster = raster_bytes.getvalue()
    assert len(raster) > 8 * 1024 * 1024

    reference = upload_data(file_app, raster, "large.tif")
    endpoint = f'/api/data-assets/{reference["id"]}/preview'
    response = client.get(endpoint, params={"sha256": reference["sha256"]})
    assert response.status_code == 200, response.text
    result = PREVIEW_RESPONSE.validate_python(response.json())
    assert result.kind == "raster"
    assert client.get(endpoint, params={"sha256": "0" * 64}).status_code == 409

    visitor = TestClient(app)
    try:
        _, other_headers = register(visitor, "large-raster-visitor")
        new_session(visitor, other_headers)
        assert visitor.get(endpoint, params={"sha256": reference["sha256"]}).status_code == 404
    finally:
        visitor.close()

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_attachment("payload.bin", b"x" * (8 * 1024 * 1024 + 1))
    pdf_bytes = io.BytesIO()
    writer.write(pdf_bytes)
    writer.close()
    pdf_reference = upload_data(file_app, pdf_bytes.getvalue(), "large.pdf")
    pdf_response = client.get(
        f'/api/data-assets/{pdf_reference["id"]}/preview',
        params={"sha256": pdf_reference["sha256"]},
    )
    assert pdf_response.status_code == 200, pdf_response.text
    assert pdf_response.json()["kind"] == "download"
    assert pdf_response.json()["asset"]["size_bytes"] > 8 * 1024 * 1024


def test_data_html_content_is_sanitized_and_never_served_raw(file_app):
    client, _, _, _, _, _ = file_app
    reference = upload_data(file_app, b'<h1>Report</h1><script>window.__xss=1</script><img src="https://invalid.example/x">', "report.html")
    endpoint = f'/api/data-assets/{reference["id"]}'
    result = client.get(endpoint + "/preview", params={"sha256": reference["sha256"]})
    assert result.status_code == 200 and result.json()["kind"] == "html"
    content = client.get(endpoint + "/content", params={"sha256": reference["sha256"]})
    assert content.status_code == 200
    assert "<h1>Report</h1>" in content.text and "<script" not in content.text and "invalid.example" not in content.text
    assert "sandbox" in content.headers["content-security-policy"]
    assert content.headers["cache-control"] == "private, no-store"


def test_xlsx_preview_selects_sheets_and_does_not_evaluate_formulas(file_app):
    from openpyxl import Workbook
    client, _, _, _, _, _ = file_app
    workbook = Workbook()
    workbook.active.title = "first"
    workbook.active.append(["input", "formula"])
    workbook.active.append([7, "=A2+1"])
    workbook.create_sheet("second").append(["other sheet"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    artifact = publish(file_app, "table.xlsx", buffer.getvalue())
    endpoint = f'/api/artifacts/{artifact["id"]}/preview'
    result = client.get(endpoint)
    assert result.status_code == 200, result.text
    document = PREVIEW_RESPONSE.validate_python(result.json())
    assert document.kind == "workbook" and document.sheets == ["first", "second"]
    assert document.rows[1] == ["7", "[公式未计算] =A2+1"]
    second = client.get(endpoint, params={"sheet": "second"}).json()
    assert second["sheet"] == "second" and second["rows"][0] == ["other sheet"]
    missing = client.get(endpoint, params={"sheet": "missing"}).json()
    assert missing["kind"] == "download" and "不存在" in missing["reason"]


def test_pdf_preview_reports_blank_pages_without_claiming_ocr(file_app):
    from pypdf import PdfWriter
    client, _, _, _, _, _ = file_app
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)
    output = io.BytesIO()
    writer.write(output)
    artifact = publish(file_app, "pages.pdf", output.getvalue())
    response = client.get(f'/api/artifacts/{artifact["id"]}/preview', params={"page": 2})
    assert response.status_code == 200, response.text
    result = PREVIEW_RESPONSE.validate_python(response.json())
    assert result.kind == "document" and result.page == 2 and result.page_count == 2
    assert result.status == "needs_ocr" and result.text == ""


@pytest.mark.parametrize("filename", ["fake.pdf", "fake.xlsx", "fake.tif"])
def test_document_extension_does_not_override_invalid_content(filename):
    with pytest.raises(MediaError):
        describe(filename, b"not the named format")


def test_encrypted_pdf_preview_falls_back_without_executing_or_guessing_password(file_app):
    from pypdf import PdfWriter
    client, _, _, _, _, _ = file_app
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("fixture-only")
    buffer = io.BytesIO()
    writer.write(buffer)
    artifact = publish(file_app, "encrypted.pdf", buffer.getvalue())
    result = client.get(f'/api/artifacts/{artifact["id"]}/preview').json()
    assert result["kind"] == "download" and "已加密" in result["reason"]


def test_document_worker_budget_rejects_without_starting_another_process(monkeypatch):
    import threading
    from jjkingcode.tools import documents
    monkeypatch.setattr(documents, "available", lambda suffix: True)
    monkeypatch.setattr(documents, "_parser_slots", threading.BoundedSemaphore(0))
    def must_not_run(*args, **kwargs):
        raise AssertionError("worker launched despite full budget")
    monkeypatch.setattr(documents.subprocess, "run", must_not_run)
    with pytest.raises(MediaError) as error:
        documents.preview_document("fixture.pdf", b"%PDF-1.7\n")
    assert error.value.code == "document_busy" and error.value.status == 503


def test_overflowing_json_exponents_are_not_silently_coerced_to_null():
    with pytest.raises(MediaError):
        describe("ordinary.json", b'{"value":1e999}')


def test_raster_signature_does_not_claim_spatial_metadata_or_tiles(file_app):
    client, _, _, _, _, _ = file_app
    artifact = publish(file_app, "small.tif", b"II*\0" + b"\0" * 16)
    result = client.get(f'/api/artifacts/{artifact["id"]}/preview').json()
    assert result["kind"] == "raster" and "签名已识别" in result["reason"]
    assert result["asset"]["metadata"]["spatial_metadata_verified"] is False


def test_large_invalid_raster_signature_is_rejected(file_app):
    client, _, _, _, _, _ = file_app
    fake_tiff = upload_data(
        file_app,
        b"not a tiff" + b"\0" * (8 * 1024 * 1024),
        "large-invalid.tif",
    )
    response = client.get(
        f'/api/data-assets/{fake_tiff["id"]}/preview',
        params={"sha256": fake_tiff["sha256"]},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_artifact_preview"

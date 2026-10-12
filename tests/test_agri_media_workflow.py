from __future__ import annotations

import io
import json
import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest

from cheetahclaws.agri import AgriError, AgriService
from cheetahclaws.agri import cloud_media, documents


@pytest.fixture(autouse=True)
def forbid_cloud(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Local documents must never invoke a cloud processor")
    monkeypatch.setattr(cloud_media, "transcribe", reject)
    monkeypatch.setattr(cloud_media, "understand_image", reject)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("ZHIPU_API_KEY", raising=False)


def pdf_bytes(text=None, encrypted=False):
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=400, height=300)
    if text:
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("test-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_uploaded_text_pdf_is_extracted_locally_with_page_source(tmp_path):
    service = AgriService(base_dir=tmp_path)
    saved = service.save_attachment("u", "record.pdf", pdf_bytes("Urea 10 kg"),
                                    media_type="application/pdf", session_id="s")["attachment"]
    assert saved["status"] == "text_extracted"
    assert "Urea 10 kg" in saved["text"]
    assert saved["metadata"]["processor"] == "pdf_local"
    assert saved["metadata"]["review_required"] is False
    assert saved["metadata"]["segments"][0]["page"] == 1
    assert service.create_draft("u", "s", attachment_ids=[saved["id"]])["sources"]


def test_blank_pdf_remains_needs_ocr_without_cloud_fallback(tmp_path):
    service = AgriService(base_dir=tmp_path)
    saved = service.save_attachment("u", "scan.pdf", pdf_bytes(),
                                    media_type="application/pdf", session_id="s")["attachment"]
    assert saved["status"] == "needs_ocr"
    assert not saved["text"]
    assert saved["metadata"]["processor"] == "pdf_local"


def test_encrypted_pdf_keeps_original_for_manual_processing(tmp_path):
    service = AgriService(base_dir=tmp_path)
    data = pdf_bytes("Urea 10 kg", encrypted=True)
    saved = service.save_attachment("u", "encrypted.pdf", data,
                                    media_type="application/pdf", session_id="s")["attachment"]
    assert saved["status"] == "processing_failed"
    assert saved["metadata"]["error_code"] == "encrypted_document"
    assert service.read_attachment("u", saved["id"]) == data
    assert service.set_transcript("u", saved["id"], "手工核对记录")["attachment"]["status"] == "transcript_reviewed"


def test_xlsx_preserves_units_locations_and_uncalculated_formulas(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    pytest.importorskip("defusedxml")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "施肥记录"
    sheet.append(["尿素", "20斤", "总量"])
    sheet.append(["=1+1"])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    service = AgriService(base_dir=tmp_path)
    saved = service.save_attachment("u", "record.xlsx", output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", session_id="s")["attachment"]
    assert saved["status"] == "text_extracted"
    assert "20斤" in saved["text"] and "总量" in saved["text"]
    assert "[公式未计算] =1+1" in saved["text"]
    assert saved["metadata"]["processor"] == "xlsx_local"
    assert saved["metadata"]["segments"][0]["sheet"] == "施肥记录"
    assert saved["metadata"]["segments"][0]["cell_range"] == "A1:C1"


def test_document_worker_limits_threads_without_inheriting_cloud_credentials(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-secret-not-for-parser")
    monkeypatch.setenv("ZHIPU_API_KEY", "test-secret-not-for-parser")
    monkeypatch.setattr(documents, "available", lambda suffix: True)
    environments = []

    def run(*args, **kwargs):
        environments.append(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout=json.dumps({"text": "本地文字", "status": "text_extracted"}).encode())

    monkeypatch.setattr(documents.subprocess, "run", run)
    assert documents.extract_document("record.xlsx", b"test-worker-input")["text"] == "本地文字"
    assert "DASHSCOPE_API_KEY" not in environments[0]
    assert "ZHIPU_API_KEY" not in environments[0]
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        assert environments[0][name] == "1"


def test_image_still_requires_zhipu_consent_not_dashscope(tmp_path, monkeypatch):
    service = AgriService(base_dir=tmp_path)
    saved = service.save_attachment("u", "leaf.png", b"local-image", media_type="image/png", session_id="s")["attachment"]
    with pytest.raises(AgriError) as failure:
        service.extract_attachment("u", saved["id"], {"dashscope_api_key": "asr-only"})
    assert failure.value.code == "cloud_consent_required"
    assert "智谱" in failure.value.message
    with pytest.raises(AgriError) as failure:
        service.extract_attachment("u", saved["id"], {"dashscope_api_key": "asr-only"}, cloud_consent=True)
    assert failure.value.code == "cloud_not_configured"


def test_same_attachment_concurrent_processing_and_manual_review_are_protected(tmp_path, monkeypatch):
    service = AgriService(base_dir=tmp_path)
    saved = service.save_attachment("u", "voice.wav", b"test", media_type="audio/wav", session_id="s")["attachment"]
    started, release = threading.Event(), threading.Event()
    calls = []

    def recognize(*args):
        calls.append(args)
        started.set()
        assert release.wait(timeout=5)
        return {"text": "迟到的识别文字", "status": "transcribed_unreviewed", "complete": True,
                "processor": "cloud_asr", "model": "qwen-audio-3.1-asr-flash-streaming", "segments": []}

    monkeypatch.setattr(cloud_media, "transcribe", recognize)
    config = {"dashscope_api_key": "mock-key"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.transcribe_attachment, "u", saved["id"], config, cloud_consent=True)
        try:
            assert started.wait(timeout=5)
            with pytest.raises(AgriError) as failure:
                service.transcribe_attachment("u", saved["id"], config, cloud_consent=True)
            assert failure.value.code == "attachment_busy"
            service.set_transcript("u", saved["id"], "农户已经校对的文字")
        finally:
            release.set()
        with pytest.raises(AgriError) as failure:
            pending.result(timeout=5)
        assert failure.value.code == "attachment_changed"
    assert len(calls) == 1
    row = service.get_attachment_metadata("u", saved["id"])["attachment"]
    assert row["text"] == "农户已经校对的文字"
    assert row["status"] == "transcript_reviewed"

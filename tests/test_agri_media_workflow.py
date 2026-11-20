from __future__ import annotations

import io
import json
import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.web.attachments import AttachmentStore
from jjkingcode.voice import qwen_asr
from jjkingcode.tools import documents, file


@pytest.fixture(autouse=True)
def forbid_cloud(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Local documents must never invoke a cloud processor")
    monkeypatch.setattr(qwen_asr, "transcribe", reject)
    monkeypatch.setattr(file, "understand_image", reject)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("ZHIPU_API_KEY", raising=False)


def pdf_bytes(text=None, encrypted=False):
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=400, height=300)
    if text:
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("test-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_uploaded_text_pdf_is_extracted_locally_with_page_source(tmp_path):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    saved = store.save("u", "s", "record.pdf", "application/pdf", pdf_bytes("Urea 10 kg"))["attachment"]
    assert saved["status"] == "text_extracted"
    assert "Urea 10 kg" in saved["text"]
    assert saved["metadata"]["processor"] == "pdf_local"
    assert saved["metadata"]["review_required"] is False
    assert saved["metadata"]["segments"][0]["page"] == 1
    sources, texts = store.sources("u", "s", [saved["id"]])
    assert sources and texts == [saved["text"]]
    assert any(source.get("page") == 1 for source in sources)


def test_blank_pdf_remains_needs_ocr_without_cloud_fallback(tmp_path):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    saved = store.save("u", "s", "scan.pdf", "application/pdf", pdf_bytes())["attachment"]
    assert saved["status"] == "needs_ocr"
    assert not saved["text"]
    assert saved["metadata"]["processor"] == "pdf_local"


def test_encrypted_pdf_keeps_original_for_manual_processing(tmp_path):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    data = pdf_bytes("Urea 10 kg", encrypted=True)
    saved = store.save("u", "s", "encrypted.pdf", "application/pdf", data)["attachment"]
    assert saved["status"] == "processing_failed"
    assert saved["metadata"]["error_code"] == "encrypted_document"
    assert store.read("u", saved["id"])["data"] == data
    assert store.set_transcript("u", saved["id"], "手工核对记录")["attachment"]["status"] == "transcript_reviewed"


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
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    saved = store.save("u", "s", "record.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", output.getvalue())["attachment"]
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


def test_image_ocr_is_local_and_asr_key_does_not_enable_backup_vision(tmp_path, monkeypatch):
    from jjkingcode.tools import file

    store = AttachmentStore(tmp_path / "agri.sqlite3")
    saved = store.save("u", "s", "leaf.png", "image/png", b"local-image")["attachment"]
    monkeypatch.setattr(file, 'ocr_image_bytes', lambda *_: '本地 OCR 文字')
    result = store.extract("u", saved["id"], {"dashscope_api_key": "asr-only"})
    assert result['attachment']['metadata']['processor'] == 'ocr_local'
    with pytest.raises(MediaError) as failure:
        store.extract("u", saved["id"], {"dashscope_api_key": "asr-only"}, cloud_consent=True)
    assert failure.value.code == "vision_not_ready"


def test_same_attachment_concurrent_processing_and_manual_review_are_protected(tmp_path, monkeypatch):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    saved = store.save("u", "s", "voice.wav", "audio/wav", b"test")["attachment"]
    started, release = threading.Event(), threading.Event()
    calls = []
    def recognize(*args):
        calls.append(args)
        started.set()
        assert release.wait(timeout=5)
        return {"text": "迟到的识别文字", "status": "transcribed_unreviewed", "complete": True,
                "processor": "cloud_asr", "model": "qwen-audio-3.1-asr-flash-streaming", "segments": []}
    monkeypatch.setattr(qwen_asr, "transcribe", recognize)
    config = {"dashscope_api_key": "mock-key", "speech_recording_backend": "dashscope"}
    monkeypatch.setattr(qwen_asr, "readiness", lambda _: {"configured": True, "sdk": True, "available": True})
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(store.transcribe, "u", saved["id"], config, cloud_consent=True, backend_id="dashscope")
        try:
            assert started.wait(timeout=5)
            with pytest.raises(MediaError) as failure:
                store.transcribe("u", saved["id"], config, cloud_consent=True, backend_id="dashscope")
            assert failure.value.code == "attachment_busy"
            store.set_transcript("u", saved["id"], "农户已经校对的文字")
        finally:
            release.set()
        with pytest.raises(MediaError) as failure:
            pending.result(timeout=5)
        assert failure.value.code == "attachment_changed"
    assert len(calls) == 1
    row = store.metadata("u", saved["id"])["attachment"]
    assert row["text"] == "农户已经校对的文字"
    assert row["status"] == "transcript_reviewed"


def test_direct_image_attachment_in_sources(tmp_path):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    image_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 30
    saved = store.save("u", "s", "field.png", "image/png", image_bytes)["attachment"]
    assert saved["status"] == "uploaded_pending"
    assert saved["text"] is None
    sources, texts = store.sources("u", "s", [saved["id"]])
    assert len(sources) == 1
    assert sources[0]["kind"] == "image"
    assert "[图片附件: field.png]" in sources[0]["raw"]
    assert texts == ["[图片附件: field.png]"]


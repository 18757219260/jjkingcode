"""Real HTTP resumable uploads, integrity, cancellation and private data assets."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from test_fastapi_web import web_app, register, new_session
from jjkingcode.web import db
from jjkingcode.web.attachment_routes import get_attachments
from jjkingcode.web.attachments import AttachmentStore, MAX_BYTES
from jjkingcode.web.models import UploadIntent
from jjkingcode.web.upload_protocol import UPLOAD_RESPONSE, UploadCreate
from jjkingcode.web.uploads import CHUNK_BYTES, UPLOAD_TTL, UploadService


@pytest.fixture
def upload_app(web_app):
    client, app, root = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    return client, app, root, user["id"], sid, headers


def create(client, sid, headers, content=b"field record", *, name="field.txt", mime="text/plain", kind="media", **changes):
    body = {"session_id": sid, "request_key": uuid.uuid4().hex, "filename": name, "content_type": mime,
            "size_bytes": len(content), "kind": kind, **changes}
    response = client.post("/api/uploads", json=body, headers=headers)
    assert response.status_code == 200, response.text
    UPLOAD_RESPONSE.validate_python(response.json())
    return response.json()["intent"], body


def part(client, identifier, number, content, headers, *, checksum=None):
    return client.put(f"/api/uploads/{identifier}/chunks/{number}", content=content,
        headers={**headers, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum or hashlib.sha256(content).hexdigest()})


def send_all(client, intent, content, headers):
    for number, offset in enumerate(range(0, len(content), intent["chunk_size"])):
        response = part(client, intent["id"], number, content[offset:offset + intent["chunk_size"]], headers)
        assert response.status_code == 200, response.text
        UPLOAD_RESPONSE.validate_python(response.json())


def finish(client, identifier, headers):
    return client.post(f"/api/uploads/{identifier}/finalize", headers=headers, json={})


def test_media_upload_is_resumable_and_preserves_attachment_review(upload_app):
    client, _, _, uid, sid, headers = upload_app
    content = b"fake wav bytes for transport, not cloud audio"
    intent, _ = create(client, sid, headers, content, name="sample.wav", mime="audio/wav")
    assert intent["received_bytes"] == 0 and intent["status"] == "uploading"
    assert not Path(get_attachments().db_path).exists()
    send_all(client, intent, content, headers)
    status = client.get(f'/api/uploads/{intent["id"]}').json()
    assert status["intent"]["received_bytes"] == len(content)
    assert len(status["intent"]["parts"]) == 1 and status["attachment"] is None
    response = finish(client, intent["id"], headers)
    assert response.status_code == 200, response.text
    result = response.json()
    UPLOAD_RESPONSE.validate_python(result)
    assert result["intent"]["status"] == "completed"
    assert result["intent"]["sha256"] == hashlib.sha256(content).hexdigest()
    aid = result["attachment"]["id"]
    assert aid == intent["asset_id"]
    assert result["attachment"]["status"] == "uploaded_pending" and result["attachment"]["text"] is None
    assert client.get(f"/api/attachments/{aid}").content == content
    assert finish(client, intent["id"], headers).json()["attachment"]["id"] == aid
    assert db.repo.list_runs(uid, session_id=sid) == []


def test_large_data_is_not_an_eight_megabyte_chat_attachment(upload_app):
    client, _, _, uid, sid, headers = upload_app
    content = b"\0" * (MAX_BYTES + 1)
    intent, _ = create(client, sid, headers, content, name="sample.tif", mime="image/tiff", kind="data")
    send_all(client, intent, content, headers)
    response = finish(client, intent["id"], headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["attachment"] is None
    asset = result["asset"]
    assert asset["size_bytes"] == len(content) and "user_id" not in asset
    assert asset["sha256"] == hashlib.sha256(content).hexdigest()
    download = client.get(f'/api/data-assets/{asset["id"]}/download')
    assert download.content == content and download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["cache-control"] == "private, no-store"
    assert client.get(f'/api/data-assets/{asset["id"]}/download', headers={"Range": "bytes=0-9"}).status_code == 416
    assert len(client.get("/api/data-assets").json()["assets"]) == 1
    assert not Path(get_attachments().db_path).exists()
    assert db.repo.list_runs(uid) == []


def test_intent_and_chunks_are_idempotent_but_conflicting_content_is_rejected(upload_app):
    client, _, _, _, sid, headers = upload_app
    intent, body = create(client, sid, headers)
    assert client.post("/api/uploads", headers=headers, json=body).json()["intent"]["id"] == intent["id"]
    assert client.post("/api/uploads", headers=headers, json={**body, "filename": "different.txt"}).status_code == 409
    content = b"field record"
    assert part(client, intent["id"], 0, content, headers).status_code == 200
    assert part(client, intent["id"], 0, content, headers).status_code == 200
    assert part(client, intent["id"], 0, b"other record", headers).status_code == 409
    reply = client.get(f'/api/uploads/{intent["id"]}').json()["intent"]
    assert reply["received_bytes"] == len(content) and len(reply["parts"]) == 1


def test_missing_blocks_and_wrong_hash_never_publish(upload_app):
    client, _, _, _, sid, headers = upload_app
    content = b"x" * (CHUNK_BYTES + 1)
    intent, _ = create(client, sid, headers, content, name="input.bin", mime="application/octet-stream", kind="data", sha256="0" * 64)
    assert part(client, intent["id"], 0, content[:CHUNK_BYTES], headers, checksum="0" * 64).status_code == 422
    assert part(client, intent["id"], 0, content[:CHUNK_BYTES], headers).status_code == 200
    assert finish(client, intent["id"], headers).status_code == 409
    assert part(client, intent["id"], 1, content[-1:], headers).status_code == 200
    assert finish(client, intent["id"], headers).status_code == 422
    assert client.get("/api/data-assets").json()["assets"] == []
    assert client.get(f'/api/uploads/{intent["id"]}').json()["intent"]["status"] == "uploading"


@pytest.mark.parametrize("name", ["../outside.tif", "x\\outside.tif", ".env", "credentials"])
def test_data_names_cannot_target_paths_or_credentials(upload_app, name):
    client, _, _, _, sid, headers = upload_app
    response = client.post("/api/uploads", headers=headers, json={"session_id": sid, "request_key": uuid.uuid4().hex,
        "filename": name, "content_type": "application/octet-stream", "size_bytes": 1, "kind": "data"})
    assert response.status_code in {400, 403}
    assert client.get("/api/uploads").json()["uploads"] == []


def test_invalid_media_size_mime_and_client_identity_fail_before_transfer(upload_app):
    client, _, _, _, sid, headers = upload_app
    body = {"session_id": sid, "request_key": uuid.uuid4().hex, "filename": "field.txt", "content_type": "text/plain", "size_bytes": 1}
    assert client.post("/api/uploads", headers=headers, json={**body, "user_id": 99}).status_code == 400
    assert client.post("/api/uploads", headers=headers, json={**body, "size_bytes": MAX_BYTES + 1}).status_code == 413
    assert client.post("/api/uploads", headers=headers, json={**body, "content_type": "audio/wav"}).status_code == 400
    assert client.post("/api/uploads", headers=headers, json={**body, "size_bytes": True}).status_code == 400
    assert client.post("/api/uploads", json=body).status_code == 403


def test_owner_and_session_checks_cover_every_upload_and_asset_route(upload_app):
    owner, app, _, _, sid, headers = upload_app
    intent, _ = create(owner, sid, headers, b"secret", name="secret.bin", mime="application/octet-stream", kind="data")
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, "uploadvisitor")
        assert visitor.post("/api/uploads", headers=vh, json={"session_id": sid, "request_key": uuid.uuid4().hex,
            "filename": "field.txt", "content_type": "text/plain", "size_bytes": 1}).status_code == 404
        assert visitor.get(f'/api/uploads/{intent["id"]}').status_code == 404
        assert part(visitor, intent["id"], 0, b"secret", vh).status_code == 404
        assert finish(visitor, intent["id"], vh).status_code == 404
        assert visitor.delete(f'/api/uploads/{intent["id"]}', headers=vh).status_code == 404
        send_all(owner, intent, b"secret", headers)
        asset = finish(owner, intent["id"], headers).json()["asset"]
        assert visitor.get(f'/api/data-assets/{asset["id"]}').status_code == 404
        assert visitor.get(f'/api/data-assets/{asset["id"]}/download').status_code == 404
        assert visitor.get("/api/data-assets").json()["assets"] == []
    finally:
        visitor.close()


def test_status_recovers_after_restart_and_rejects_unknown_finalize_fields(upload_app):
    client, _, _, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers)
    assert part(client, intent["id"], 0, b"field record", headers).status_code == 200
    service = UploadService()  # State is DB/files, not the previous service object.
    assert service.status(uid, intent["id"]).intent.parts[0].sha256 == hashlib.sha256(b"field record").hexdigest()
    assert client.post(f'/api/uploads/{intent["id"]}/finalize', headers=headers, json={"path": "/tmp/other"}).status_code == 400
    assert finish(client, intent["id"], headers).status_code == 200


def test_missing_on_disk_chunk_is_reported_as_missing_and_can_be_reuploaded(upload_app):
    client, _, _, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers)
    send_all(client, intent, b"field record", headers)
    service = UploadService()
    path, directory = service._directory(uid, intent["id"])
    os.close(directory)
    (path / "part_0000").unlink()
    assert service.status(uid, intent["id"]).intent.parts == []
    assert part(client, intent["id"], 0, b"field record", headers).status_code == 200
    assert finish(client, intent["id"], headers).status_code == 200


def test_cancel_and_expiration_only_clean_their_own_temporary_files(upload_app):
    client, _, root, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers)
    send_all(client, intent, b"field record", headers)
    keep = root / "unrelated.txt"
    keep.write_text("leave intact")
    result = client.delete(f'/api/uploads/{intent["id"]}', headers=headers)
    assert result.json()["intent"]["status"] == "cancelled"
    assert keep.read_text() == "leave intact"
    assert finish(client, intent["id"], headers).status_code == 409
    second, _ = create(client, sid, headers)
    send_all(client, second, b"field record", headers)
    with db.session_scope() as connection:
        row = connection.get(UploadIntent, second["id"])
        row.updated_at = time.time() - UPLOAD_TTL - 1
    UploadService().reap()
    assert client.get(f'/api/uploads/{second["id"]}').json()["intent"]["status"] == "expired"
    assert db.repo.upload_usage(uid) == {}
    assert keep.read_text() == "leave intact"


def test_active_and_double_buffer_temp_reservations_are_bounded(upload_app):
    client, _, _, _, sid, headers = upload_app
    for _ in range(4):
        create(client, sid, headers)
    response = client.post("/api/uploads", headers=headers, json={"session_id": sid, "request_key": uuid.uuid4().hex,
        "filename": "fifth.txt", "content_type": "text/plain", "size_bytes": 1})
    assert response.status_code == 429
    for item in client.get("/api/uploads").json()["uploads"]:
        client.delete(f'/api/uploads/{item["id"]}', headers=headers)
    large = {"session_id": sid, "request_key": uuid.uuid4().hex, "filename": "large.tif", "content_type": "image/tiff",
             "size_bytes": 128 * 1024 * 1024, "kind": "data"}
    assert client.post("/api/uploads", headers=headers, json=large).status_code == 200
    assert client.post("/api/uploads", headers=headers, json={**large, "request_key": uuid.uuid4().hex}).status_code == 429


def test_committed_attachment_receipt_loss_reconciles_without_reprocessing(upload_app, monkeypatch):
    client, _, _, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers)
    send_all(client, intent, b"field record", headers)
    original = db.repo.update_upload_intent
    calls = []

    def fail_once(owner, identifier, **changes):
        if changes.get("status") == "completed" and not calls:
            calls.append(identifier)
            raise RuntimeError("simulated receipt loss after attachment commit")
        return original(owner, identifier, **changes)

    monkeypatch.setattr(db.repo, "update_upload_intent", fail_once)
    assert finish(client, intent["id"], headers).status_code == 503
    get_attachments().set_transcript(str(uid), intent["asset_id"], "人工校对后文本")
    result = client.get(f'/api/uploads/{intent["id"]}').json()
    assert result["intent"]["status"] == "completed"
    assert result["attachment"]["id"] == intent["asset_id"]
    assert result["attachment"]["text"] == "人工校对后文本"
    assert finish(client, intent["id"], headers).json()["attachment"]["text"] == "人工校对后文本"


def test_cancel_waits_for_finalize_and_never_deletes_a_committed_attachment(upload_app, monkeypatch):
    client, _, _, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers)
    send_all(client, intent, b"field record", headers)
    service = UploadService()
    original = service._assemble
    entered, release = threading.Event(), threading.Event()

    def blocked(row, directory):
        entered.set()
        assert release.wait(5)
        return original(row, directory)

    monkeypatch.setattr(service, "_assemble", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        final = pool.submit(service.finalize, uid, intent["id"])
        assert entered.wait(3)
        cancel = pool.submit(service.cancel, uid, intent["id"])
        assert not cancel.done()
        release.set()
        assert final.result(timeout=5).intent.status == "completed"
        assert cancel.result(timeout=5).intent.status == "completed"
    assert get_attachments().read(str(uid), intent["asset_id"])["data"] == b"field record"


def test_untrusted_symlink_and_tampered_data_asset_are_not_served(upload_app):
    client, _, root, uid, sid, headers = upload_app
    intent, _ = create(client, sid, headers, b"secret", name="input.bin", mime="application/octet-stream", kind="data")
    service = UploadService()
    path, directory = service._directory(uid, intent["id"])
    os.close(directory)
    outside = root / "outside.txt"
    outside.write_bytes(b"secret")
    (path / "part_0000").symlink_to(outside)
    assert part(client, intent["id"], 0, b"secret", headers).status_code == 409
    assert outside.read_bytes() == b"secret"
    client.delete(f'/api/uploads/{intent["id"]}', headers=headers)
    assert outside.read_bytes() == b"secret"
    second, _ = create(client, sid, headers, b"secret", name="input.bin", mime="application/octet-stream", kind="data")
    send_all(client, second, b"secret", headers)
    asset = finish(client, second["id"], headers).json()["asset"]
    path = service.workspace.base / "data_assets" / str(uid) / (asset["id"] + ".bin")
    path.write_bytes(b"change")
    assert client.get(f'/api/data-assets/{asset["id"]}/download').status_code == 409


def test_resume_manifest_binds_even_previously_unsent_chunks_to_the_original_file(upload_app):
    client, _, _, _, sid, headers = upload_app
    content = b"A" * CHUNK_BYTES + b"tail"
    hashes = [hashlib.sha256(content[:CHUNK_BYTES]).hexdigest(), hashlib.sha256(b"tail").hexdigest()]
    intent, _ = create(client, sid, headers, content, name="data.bin", mime="application/octet-stream", kind="data", chunk_hashes=hashes)
    assert part(client, intent["id"], 0, content[:CHUNK_BYTES], headers).status_code == 200
    restored = client.get(f'/api/uploads/{intent["id"]}').json()["intent"]
    assert restored["chunk_hashes"] == hashes
    # Same filename and total size, but changed bytes in a not-yet-uploaded part.
    assert part(client, intent["id"], 1, b"fail", headers).status_code == 409
    assert finish(client, intent["id"], headers).status_code == 409
    assert part(client, intent["id"], 1, b"tail", headers).status_code == 200
    result = finish(client, intent["id"], headers)
    assert result.status_code == 200
    assert result.json()["asset"]["sha256"] == hashlib.sha256(content).hexdigest()


def test_original_chunk_manifest_must_match_chunk_count(upload_app):
    client, _, _, _, sid, headers = upload_app
    response = client.post("/api/uploads", headers=headers, json={"session_id": sid, "request_key": uuid.uuid4().hex,
        "filename": "data.bin", "content_type": "application/octet-stream", "size_bytes": CHUNK_BYTES + 1,
        "kind": "data", "chunk_hashes": ["0" * 64]})
    assert response.status_code == 400
    assert client.get("/api/uploads").json()["uploads"] == []


def test_duplicate_upload_deduplication(upload_app):
    client, _, _, _, sid, headers = upload_app
    content = b'{"type":"FeatureCollection","features":[]}'
    sha256 = hashlib.sha256(content).hexdigest()

    # First upload
    intent1, _ = create(client, sid, headers, content, name="field.geojson", mime="application/geo+json", kind="data", sha256=sha256)
    send_all(client, intent1, content, headers)
    result1 = finish(client, intent1["id"], headers)
    assert result1.status_code == 200
    asset1 = result1.json()["asset"]
    assert asset1["sha256"] == sha256

    # Second upload with same name and sha256 should deduplicate instantly
    req2 = {"session_id": sid, "request_key": uuid.uuid4().hex, "filename": "field.geojson", "content_type": "application/geo+json",
            "size_bytes": len(content), "kind": "data", "sha256": sha256}
    resp2 = client.post("/api/uploads", json=req2, headers=headers)
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["intent"]["status"] == "completed"
    assert data2["asset"]["id"] == asset1["id"]

    # Verify no duplicate assets in data_assets list
    assets_resp = client.get(f"/api/data-assets?session_id={sid}", headers=headers)
    assert assets_resp.status_code == 200
    matching = [a for a in assets_resp.json()["assets"] if a["filename"] == "field.geojson"]
    assert len(matching) == 1


"""Declarative visualization bundles: immutable dependencies, not domain algorithms."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_session_files import file_app, ended_run, upload_data
from test_fastapi_web import web_app, register, new_session
from jjkingcode.common.media import MediaError
from jjkingcode.web import db
from jjkingcode.web.viz_service import VizService, parse_viz


POINT = {"type": "Feature", "properties": {"name": "Original", "literal": "<img src=x onerror=bad()>"},
         "geometry": {"type": "Point", "coordinates": [120, 30]}}


def vector(source=None, identifier="points"):
    return {"type": "vector", "id": identifier, "source": source or {"type": "file", "file_path": "points.geojson"}}


def spec(layer=None):
    return {"kind": "viz.gis.map", "version": 1, "payload": {"layers": [layer or vector()]}}


@pytest.mark.parametrize("payload", [
    None, "invalid", [], 7, True,
    {"layers": None}, {"layers": "invalid"}, {"layers": 7}, {"layers": {"id": "points"}},
])
def test_malformed_viz_containers_return_declared_error(payload):
    raw = json.dumps({"kind": "viz.gis.map", "version": 1, "payload": payload}).encode()
    with pytest.raises(MediaError) as error:
        parse_viz(raw)
    assert error.value.code == "invalid_viz"


def test_viz_compatibility_fields_publish_canonical_preview_and_keep_original_bytes(file_app):
    client, _, _, uid, _, _ = file_app
    store, run, _ = ended_run(file_app)
    root = Path(run["workspace"])
    (root / "points.geojson").write_text(json.dumps(POINT), encoding="utf-8")
    document = spec({**vector(), "label": "演示点位"})
    document["title"] = "本地演示地图"
    document["payload"]["basemap"] = None
    raw = json.dumps(document, ensure_ascii=False).encode()
    (root / "compatible.viz").write_bytes(raw)
    artifact = store.publish_file(uid, run["id"], "compatible.viz", hashlib.sha256(raw).hexdigest())
    response = client.get(f'/api/artifacts/{artifact["id"]}/preview')
    assert response.status_code == 200, response.text
    canonical = response.json()["data"]
    assert "title" not in canonical
    assert canonical["payload"]["title"] == "本地演示地图"
    assert canonical["payload"]["basemap"] == {"provider": "none"}
    layer = canonical["payload"]["layers"][0]
    assert layer["title"] == "演示点位" and "label" not in layer
    assert client.get(f'/api/artifacts/{artifact["id"]}/download').content == raw


@pytest.mark.parametrize("scope,alias,title", [
    ("root", "alias", "canonical"),
    ("layer", "alias", "canonical"),
    ("root", None, "canonical"),
    ("layer", {"invalid": True}, "canonical"),
    ("root", True, "canonical"),
    ("layer", "x" * 201, "canonical"),
    ("root", "alias", None),
    ("layer", "alias", 0),
])
def test_viz_aliases_do_not_hide_conflicting_or_malformed_titles(scope, alias, title):
    document = spec()
    layer = document["payload"]["layers"][0]
    source, target, name = (document, document["payload"], "title") if scope == "root" else (layer, layer, "label")
    source[name] = alias
    target["title"] = title
    with pytest.raises(MediaError) as error:
        parse_viz(json.dumps(document).encode())
    assert error.value.code == "invalid_viz"


@pytest.mark.parametrize("alias,title,expected", [
    ("same", "same", "same"), ("alias", "", "alias"), ("", "canonical", "canonical"),
])
def test_viz_aliases_allow_matching_or_empty_display_names(alias, title, expected):
    document = spec({**vector(), "label": alias, "title": title})
    document["title"] = alias
    document["payload"]["title"] = title
    parsed = parse_viz(json.dumps(document).encode())
    assert parsed["payload"]["title"] == expected
    assert parsed["payload"]["layers"][0]["title"] == expected


def bundle(fixture, *, layout="session"):
    client, _, _, uid, sid, _ = fixture
    store, run, _ = ended_run(fixture, layout=layout)
    root = Path(run["workspace"])
    (root / "points.geojson").write_text(json.dumps(POINT), encoding="utf-8")
    raw = json.dumps(spec()).encode()
    (root / "report.viz").write_bytes(raw)
    checksum = hashlib.sha256(raw).hexdigest()
    artifact = store.publish_file(uid, run["id"], "report.viz", checksum)
    return store, run, artifact, raw


@pytest.mark.parametrize("layout", ["legacy", "session"])
def test_bundle_freezes_owned_resources_without_rewriting_original_or_exposing_paths(file_app, layout):
    client, _, _, uid, _, _ = file_app
    store, run, artifact, raw = bundle(file_app, layout=layout)
    response = client.get(f'/api/artifacts/{artifact["id"]}/preview')
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["kind"] == "viz" and len(view["resources"]) == 1
    resource = view["resources"][0]
    assert view["data"]["payload"]["layers"][0]["source"] == {"type": "resource", "asset_id": resource["asset_id"], "sha256": resource["sha256"]}
    assert "file_path" not in json.dumps(view) and str(store.base) not in json.dumps(view)
    assert "_viz_document" not in json.dumps(artifact)
    assert client.get(f'/api/artifacts/{artifact["id"]}/download').content == raw
    endpoint = f'/api/artifacts/{artifact["id"]}/resources/{resource["asset_id"]}'
    snapshot = client.get(endpoint + "/preview", params={"sha256": resource["sha256"]})
    assert snapshot.status_code == 200 and snapshot.json()["data"] == POINT
    assert client.get(endpoint + "/download", params={"sha256": resource["sha256"]}).content == json.dumps(POINT).encode()
    assert client.get(endpoint + "/preview", params={"sha256": "0" * 64}).status_code == 409
    manifest = client.get(f'/api/artifacts/{artifact["id"]}/manifest').json()
    assert manifest["bundle_sha256"] == artifact["metadata"]["bundle_sha256"]
    assert len(db.repo.list_artifacts(uid, run_id=run["id"])) == 2


def test_idempotency_includes_dependency_versions_and_old_bundle_stays_unchanged(file_app):
    client, _, _, uid, _, _ = file_app
    store, run, first, raw = bundle(file_app)
    root = Path(run["workspace"])
    original_resources = db.repo.list_artifact_resources(uid, first["id"])
    again = store.publish_file(uid, run["id"], "report.viz", hashlib.sha256(raw).hexdigest())
    assert again["id"] == first["id"]
    assert db.repo.list_artifact_resources(uid, again["id"]) == original_resources
    (root / "points.geojson").write_text(json.dumps({**POINT, "properties": {"name": "Changed"}}))
    second = store.publish_file(uid, run["id"], "report.viz", hashlib.sha256(raw).hexdigest())
    assert first["id"] != second["id"] and first["sha256"] == second["sha256"]
    assert first["metadata"]["bundle_sha256"] != second["metadata"]["bundle_sha256"]
    resource = original_resources[0]
    old = client.get(f'/api/artifacts/{first["id"]}/resources/{resource["asset_id"]}/preview', params={"sha256": resource["sha256"]})
    assert old.json()["data"]["properties"]["name"] == "Original"
    directory = store.base / "sessions" / str(uid) / run["session_id"] / "artifacts"
    assert len(list(directory.iterdir())) == 5  # source result + two roots and their resources


def test_bundle_resource_is_checked_through_parent_owner_and_parent_identity(file_app):
    client, app, _, uid, sid, _ = file_app
    _, run, artifact, _ = bundle(file_app)
    resource = db.repo.list_artifact_resources(uid, artifact["id"])[0]
    source_result = next(item for item in db.repo.list_artifacts(uid, run_id=run["id"]) if item["id"] != artifact["id"])
    path = f'/api/artifacts/{artifact["id"]}/resources/{resource["asset_id"]}/download'
    assert client.get(path.replace(artifact["id"], source_result["id"]), params={"sha256": resource["sha256"]}).status_code == 404
    visitor = TestClient(app)
    try:
        _, headers = register(visitor, "vizvisitor")
        new_session(visitor, headers)
        assert visitor.get(path, params={"sha256": resource["sha256"]}).status_code == 404
        assert visitor.get(f'/api/artifacts/{artifact["id"]}/manifest').status_code == 404
    finally:
        visitor.close()


@pytest.mark.parametrize("path", ["../secret.geojson", "/etc/passwd", "C:/secret.geojson", "https://127.0.0.1/private", "a\\b.geojson"])
def test_viz_rejects_host_paths_urls_and_traversal(path):
    with pytest.raises(MediaError):
        parse_viz(json.dumps(spec(vector({"type": "file", "file_path": path}))).encode())


def test_no_arbitrary_library_options_or_provider_urls_and_strict_version():
    values = [spec({"type": "xyz", "id": "online", "provider_id": "https://127.0.0.1"}),
              {**spec(), "version": True}, {**spec(), "version": 2},
              {**spec(), "formatter": "function(){alert(1)}"},
              spec({**vector(), "opacity": float("nan")})]
    for value in values:
        with pytest.raises(MediaError):
            parse_viz(json.dumps(value).encode())


def test_duplicate_ids_and_invalid_raster_modes_are_rejected():
    duplicate = spec()
    duplicate["payload"]["layers"].append(vector())
    raster = {"type": "raster", "id": "image", "source": {"type": "file", "file_path": "image.tif"},
              "rendering": {"mode": "rgb", "bands": [1, 1, 2]}}
    for value in (duplicate, spec(raster), spec({**raster, "rendering": {"mode": "singleband", "band": 1, "range": [2, 1]}})):
        with pytest.raises(MediaError):
            parse_viz(json.dumps(value).encode())


def test_bundle_failure_rolls_back_only_its_new_files_and_rows(file_app, monkeypatch):
    _, _, _, uid, _, _ = file_app
    store, run, initial, _ = bundle(file_app)
    directory = store.base / "sessions" / str(uid) / run["session_id"] / "artifacts"
    before = set(directory.iterdir())
    (Path(run["workspace"]) / "points.geojson").write_text(json.dumps({**POINT, "properties": {"name": "new"}}))
    def fail(*args, **kwargs):
        raise RuntimeError("fixture transaction rejection")
    monkeypatch.setattr(db.repo, "create_artifact", fail)
    with pytest.raises(RuntimeError, match="transaction rejection"):
        store.publish_file(uid, run["id"], "report.viz", initial["sha256"])
    assert set(directory.iterdir()) == before
    assert len(db.repo.list_artifacts(uid, run_id=run["id"])) == 2


def test_upload_viz_uses_inline_data_but_never_resolves_relative_host_files(file_app):
    client, _, _, _, _, _ = file_app
    inline = json.dumps(spec(vector({"type": "inline", "data": POINT}))).encode()
    reference = upload_data(file_app, inline, "inline.viz")
    response = client.get(f'/api/data-assets/{reference["id"]}/preview', params={"sha256": reference["sha256"]})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["payload"]["layers"][0]["source"]["type"] == "inline"
    relative = upload_data(file_app, json.dumps(spec()).encode(), "relative.viz")
    denied = client.get(f'/api/data-assets/{relative["id"]}/preview', params={"sha256": relative["sha256"]})
    assert denied.status_code == 422 and "先导入任务" in denied.text


def test_bundle_rejects_changed_resource_bytes_on_read(file_app):
    client, _, _, uid, _, _ = file_app
    store, _, artifact, _ = bundle(file_app)
    resource = db.repo.list_artifact_resources(uid, artifact["id"])[0]
    metadata, source = store.open_resource(uid, artifact["id"], resource["asset_id"])
    source.close()
    internal = db.repo.get_artifact_resource(uid, artifact["id"], resource["asset_id"])
    path = store.base / "sessions" / str(uid) / metadata["session_id"] / "artifacts" / internal["storage_name"]
    path.write_bytes(b"x" * resource["size_bytes"])
    endpoint = f'/api/artifacts/{artifact["id"]}/resources/{resource["asset_id"]}/download'
    assert client.get(endpoint, params={"sha256": resource["sha256"]}).status_code == 409


def test_bundle_total_budget_does_not_leave_new_rows_or_files(file_app, monkeypatch):
    _, _, _, uid, _, _ = file_app
    store, run, original, raw = bundle(file_app)
    before = db.repo.list_artifacts(uid, run_id=run["id"])
    monkeypatch.setattr(store, "max_bytes", len(raw) + 1)
    with pytest.raises(MediaError):
        store.publish_file(uid, run["id"], "report.viz", original["sha256"])
    assert db.repo.list_artifacts(uid, run_id=run["id"]) == before


def test_late_native_cancel_cleans_staged_bundle_and_keeps_existing_results(file_app):
    _, _, _, uid, sid, _ = file_app
    store, _, _, raw = bundle(file_app)
    directory = store.base / "sessions" / str(uid) / sid / "artifacts"
    before = set(directory.iterdir())
    run = store.begin(uid, sid, "cancelled publication")
    db.repo.append_run_event(uid, run["id"], "run_status", {"state": "running"}, status="running")
    config = {"_command_surface": "web", "_authenticated_user_id": uid, "_session_id": sid}
    store.configure(config, run)
    root = Path(run["workspace"])
    (root / "report.viz").write_bytes(raw)
    (root / "points.geojson").write_text(json.dumps(POINT))
    calls = 0
    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= 2
    config["_cancel_check"] = cancelled
    with pytest.raises(MediaError) as error:
        store.publish(config, "report.viz")
    assert error.value.code == "run_stopping"
    assert set(directory.iterdir()) == before
    assert db.repo.list_artifacts(uid, run_id=run["id"]) == []


def test_bundle_rejects_linked_source_and_vrt_without_decoding_external_references(file_app, tmp_path):
    _, _, _, uid, _, _ = file_app
    store, run, _, raw = bundle(file_app)
    root = Path(run["workspace"])
    (root / "points.geojson").unlink()
    outside = tmp_path / "outside.geojson"
    outside.write_text(json.dumps(POINT))
    (root / "points.geojson").symlink_to(outside)
    with pytest.raises(MediaError):
        store.publish_file(uid, run["id"], "report.viz", hashlib.sha256(raw).hexdigest())
    vrt = root / "external.vrt"
    vrt.write_text('<VRTDataset><SourceFilename>https://127.0.0.1/private</SourceFilename></VRTDataset>')
    raster = {"type": "raster", "id": "external", "source": {"type": "file", "file_path": "external.vrt"},
              "rendering": {"mode": "singleband", "band": 1, "range": [0, 1]}}
    with pytest.raises(MediaError):
        VizService(store).prepare(uid, run["id"], json.dumps(spec(raster)).encode())


def test_repeated_source_is_frozen_once_but_geometry_budget_is_global(file_app):
    _, _, _, uid, _, _ = file_app
    store, run, _, _ = bundle(file_app)
    document = spec()
    document["payload"]["layers"].append(vector(identifier="second"))
    prepared = VizService(store).prepare(uid, run["id"], json.dumps(document).encode())
    assert len(prepared.resources) == 1
    assert prepared.document["payload"]["layers"][0]["source"] == prepared.document["payload"]["layers"][1]["source"]
    many = {"type": "FeatureCollection", "features": [POINT] * 600}
    document["payload"]["layers"] = [vector({"type": "inline", "data": many}, "first"), vector({"type": "inline", "data": many}, "second")]
    with pytest.raises(MediaError) as error:
        VizService(store).prepare(uid, run["id"], json.dumps(document).encode())
    assert error.value.status == 413
    forged = spec(vector({"type": "resource", "asset_id": "a" * 32, "sha256": "b" * 64}))
    with pytest.raises(MediaError):
        VizService(store).prepare(uid, run["id"], json.dumps(forged).encode())


def test_resource_rows_follow_existing_orm_session_deletion(file_app):
    from sqlalchemy import select, func
    from jjkingcode.web.models import ArtifactResource
    client, _, _, _, sid, headers = file_app
    bundle(file_app)
    assert client.delete(f"/api/sessions/{sid}", headers=headers).status_code == 200
    with db.session_scope() as session:
        assert session.scalar(select(func.count(ArtifactResource.id))) == 0

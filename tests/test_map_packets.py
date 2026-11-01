"""Immutable map inputs and v3 requests using synthetic, owner-scoped fixtures."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_session_files import file_app, wait_chat
from test_fastapi_web import web_app, register, new_session
from jjkingcode.core import agent
from jjkingcode.web import api, db
from jjkingcode.web.map_packets import MapPackets
from jjkingcode.web.map_protocol import MapPacketCreate, canonical_map_json
from jjkingcode.web.protocol import MapContextRef


POINT = {"type": "Feature", "properties": {"name": "PRIVATE_MAP_FACT"},
         "geometry": {"type": "Point", "coordinates": [123.45, 45.67]}}


def command(*, key="map-create-original", features=None, viewport=False):
    return {"request_key": key, "snapshot": {"label": "测试范围", "viewport": {"center": [123.45, 45.67], "zoom": 12},
        "origin": {"selection": "viewport" if viewport else "drawing"},
        "features": {"type": "FeatureCollection", "features": [] if viewport else features or [copy.deepcopy(POINT)]}}}


def create_map(fixture, body=None):
    client, _, _, _, sid, headers = fixture
    response = client.post(f"/api/map-packets/{sid}", headers=headers, json=body or command())
    assert response.status_code == 200, response.text
    return response.json()


def test_map_packet_creates_two_private_immutable_inputs_without_starting_agent(file_app):
    client, _, _, uid, sid, _ = file_app
    info = create_map(file_app)
    assert db.repo.list_runs(uid, sid) == []
    assert db.repo.session_input_usage(uid, sid)["files"] == 2
    service = MapPackets()
    files = service.inputs(uid, sid, MapContextRef.model_validate(info["reference"]))
    assert {item["role"] for item in files} == {"map_packet", "map_aoi"}
    for item in files:
        path = Path(item["path"])
        assert path.stat().st_mode & 0o777 == 0o400
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
    aoi = next(item for item in files if item["role"] == "map_aoi")
    assert json.loads(Path(aoi["path"]).read_bytes())["features"] == [POINT]
    detail = client.get(f'/api/map-packets/{sid}/{info["reference"]["packet_id"]}', params={"sha256": info["reference"]["sha256"]})
    assert detail.status_code == 200 and detail.json()["packet"] == info
    assert "path" not in json.dumps(info)


def test_create_request_is_idempotent_but_different_snapshot_with_same_key_conflicts(file_app):
    client, _, _, uid, sid, headers = file_app
    original = command()
    first = create_map(file_app, original)
    assert create_map(file_app, original) == first
    assert db.repo.session_input_usage(uid, sid)["files"] == 2
    changed = copy.deepcopy(original)
    changed["snapshot"]["viewport"]["zoom"] = 13
    assert client.post(f"/api/map-packets/{sid}", headers=headers, json=changed).status_code == 409
    found = client.get(f'/api/map-packets/{sid}/requests/{original["request_key"]}')
    assert found.status_code == 200 and found.json() == first


def test_map_context_only_native_read_private_projection_and_v3_retry(file_app, monkeypatch):
    client, _, _, uid, sid, headers = file_app
    info = create_map(file_app)
    rounds, seen = {}, []
    def stream(model, system, messages, tool_schemas, config):
        rid = config["_web_run_id"]
        rounds[rid] = rounds.get(rid, 0) + 1
        inputs = [item for item in config["_input_files"] if item.get("role") == "map_aoi"]
        assert len(inputs) == 1
        seen.append(inputs[0]["path"])
        if rounds[rid] == 1:
            yield agent.AssistantTurn(text="", tool_calls=[{"id": "read-map-aoi", "name": "Read", "input": {"file_path": inputs[0]["path"]}}], in_tokens=1, out_tokens=1)
        else:
            assert "PRIVATE_MAP_FACT" in json.dumps(messages, ensure_ascii=False)
            yield agent.TextChunk("AOI已由原生工具读取。")
            yield agent.AssistantTurn(text="AOI已由原生工具读取。", tool_calls=[], in_tokens=1, out_tokens=1)
    monkeypatch.setattr(agent, "stream", stream)
    result = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "", "map_context": info["reference"], "request_key": "map-prompt-original"})
    assert result.status_code == 200, result.text
    rid = result.json()["run_id"]
    chat = api.get_chat_session(sid, uid)
    wait_chat(chat)
    assert db.repo.get_run_info(uid, rid)["status"] == "completed"
    assert db.repo.get_run_info(uid, rid)["retryable"] is True
    spec = db.repo.get_run_request(uid, rid)
    assert spec == {"version": 3, "kind": "agent", "prompt": "", "skill_name": None, "attachments": [], "map_context": info["reference"]}
    public = client.get(f"/api/sessions/{sid}").json()["messages"]
    assert public[0]["content"] == "请处理所选地图范围。\n\n地图：测试范围（1个要素，WGS84）"
    assert "PRIVATE_MAP_FACT" not in json.dumps(public) and "skill_inputs" not in public[0]["content"]
    history = client.get(f"/api/session-files/{sid}/download", params={"path": "messages.jsonl"})
    assert "PRIVATE_MAP_FACT" not in history.text and "model_content" not in history.text
    changed = command(key="map-created-after-original")
    changed["snapshot"]["features"]["features"][0]["geometry"]["coordinates"] = [120, 30]
    create_map(file_app, changed)
    retry = client.post(f"/api/runs/{rid}/retry", headers=headers, json={"request_key": "map-prompt-retry"})
    assert retry.status_code == 200, retry.text
    wait_chat(chat)
    assert db.repo.get_run_info(uid, retry.json()["run_id"])["status"] == "completed"
    assert len(set(seen)) == 1
    assert db.repo.session_input_usage(uid, sid)["files"] == 4


def test_map_and_explicit_aoi_file_reference_share_one_input_and_preserve_roles(file_app, monkeypatch):
    client, _, _, uid, sid, headers = file_app
    info = create_map(file_app)
    def stream(model, system, messages, tool_schemas, config):
        inputs = config["_input_files"]
        assert len(inputs) == 2 and len({item["path"] for item in inputs}) == 2
        assert {item["role"] for item in inputs} == {"map_aoi", "map_packet"}
        yield agent.TextChunk("组合输入已核对。")
        yield agent.AssistantTurn(text="组合输入已核对。", tool_calls=[], in_tokens=1, out_tokens=1)
    monkeypatch.setattr(agent, "stream", stream)
    response = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "核对组合输入",
        "file_refs": [info["aoi_file"]], "map_context": info["reference"], "request_key": "map-and-file-request"})
    assert response.status_code == 200, response.text
    wait_chat(api.get_chat_session(sid, uid))
    spec = db.repo.get_run_request(uid, response.json()["run_id"])
    assert spec["version"] == 3 and spec["file_refs"] == [info["aoi_file"]] and spec["map_context"] == info["reference"]
    assert db.repo.get_run_info(uid, response.json()["run_id"])["status"] == "completed"


def test_legacy_private_tool_history_is_projected_without_destroying_model_history(file_app):
    client, _, _, uid, sid, _ = file_app
    calls = [{"name": "Read", "inputs": {"file_path": "/managed/sessions/1/s/skill_inputs/aoi.geojson"},
              "result": "PRIVATE_LEGACY_MAP_FACT", "status": "done", "tool_call_id": "old-map-read", "run_id": None}]
    db.repo.append_message(sid, "assistant", "旧工具调用", calls)
    public = db.repo.get_messages(sid)
    assert "PRIVATE_LEGACY_MAP_FACT" not in json.dumps(public)
    assert "skill_inputs" not in json.dumps(public)
    model = db.repo.get_model_messages(sid, uid)
    assert "PRIVATE_LEGACY_MAP_FACT" in json.dumps(model)
    exported = client.get(f"/api/session-files/{sid}/download", params={"path": "messages.jsonl"})
    assert "PRIVATE_LEGACY_MAP_FACT" not in exported.text


def test_map_packet_owner_session_version_and_csrf_are_checked(file_app):
    client, app, _, uid, sid, headers = file_app
    info = create_map(file_app)
    assert client.post(f"/api/map-packets/{sid}", json=command()).status_code == 403
    wrong = {**info["reference"], "sha256": "0" * 64}
    assert client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "读地图", "map_context": wrong}).status_code == 409
    other_sid = new_session(client, headers)
    assert client.post("/api/prompt", headers=headers, json={"session_id": other_sid, "prompt": "读地图", "map_context": info["reference"]}).status_code == 404
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, "mapvisitor")
        visitor_sid = new_session(visitor, vh)
        assert visitor.get(f'/api/map-packets/{sid}/{info["reference"]["packet_id"]}', params={"sha256": info["reference"]["sha256"]}).status_code == 404
        assert visitor.post("/api/prompt", headers=vh, json={"session_id": visitor_sid, "prompt": "读地图", "map_context": info["reference"]}).status_code == 404
    finally:
        visitor.close()
    assert db.repo.list_runs(uid, sid) == []


@pytest.mark.parametrize("change", ["count", "size", "geometry", "version"])
def test_map_snapshot_limits_fail_without_writing_inputs(file_app, change):
    client, _, _, uid, sid, headers = file_app
    body = command()
    if change == "count":
        body["snapshot"]["features"]["features"] = [POINT] * 51
    elif change == "size":
        body["snapshot"]["features"]["features"][0]["properties"]["oversized"] = "x" * (64 * 1024)
    elif change == "geometry":
        body["snapshot"]["features"]["features"][0]["geometry"]["coordinates"] = [200, 30]
    else:
        body["snapshot"]["version"] = True
    response = client.post(f"/api/map-packets/{sid}", headers=headers, json=body)
    assert response.status_code in {400, 422}, response.text
    assert db.repo.session_input_usage(uid, sid)["files"] == 0


def test_packet_transaction_failure_cleans_only_new_files(file_app, monkeypatch):
    _, _, _, uid, sid, _ = file_app
    service = MapPackets()
    directory = service.files.ensure(uid, sid) / "skill_inputs"
    def fail(*args, **kwargs):
        raise RuntimeError("fixture transaction failure")
    monkeypatch.setattr(db.repo, "create_map_packet", fail)
    with pytest.raises(RuntimeError, match="transaction failure"):
        service.create(uid, sid, MapPacketCreate.model_validate(command()))
    assert list(directory.iterdir()) == []
    assert db.repo.session_input_usage(uid, sid)["files"] == 0


def test_viewport_quote_has_no_implicit_geometry_and_does_not_need_gis_packages(file_app):
    info = create_map(file_app, command(viewport=True))
    assert info["feature_count"] == info["vertex_count"] == 0


def test_polygon_does_not_silently_skip_missing_topology_dependency(file_app, monkeypatch):
    from jjkingcode.web import gis_runtime
    client, _, _, uid, sid, headers = file_app
    monkeypatch.setattr(gis_runtime, "gis_dependencies", lambda: {"topology": False})
    polygon = {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[[120, 30], [121, 30], [121, 31], [120, 30]]]}}
    response = client.post(f"/api/map-packets/{sid}", headers=headers, json=command(features=[polygon]))
    assert response.status_code == 503 and "shapely" in response.text
    assert db.repo.session_input_usage(uid, sid)["files"] == 0

from __future__ import annotations

import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from jjkingcode.core import runtime
from jjkingcode.common.media import MediaError
from jjkingcode.web import db, artifact_preview
from jjkingcode.web.workspace import Workspace


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(tmp_path / "web.db")
    uid = db.repo.create_user("researcher", "fixture-hash")["id"]
    other = db.repo.create_user("other", "fixture-hash")["id"]
    db.repo.upsert_session("session", uid)
    db.repo.upsert_session("other-session", other)
    store = Workspace()
    run = store.begin(uid, "session", "统计用户自己的数据", "fixture-analysis")
    store.event(uid, run["id"], "run_status", {"state": "running"}, status="running")
    config = {"_command_surface": "web", "_authenticated_user_id": uid, "_session_id": "session"}
    store.configure(config, run)
    yield store, config, run, other
    runtime.release_session_ctx("session")
    db._engine.dispose()


def write_output(run, filename, data):
    path = Path(run["workspace"]) / filename
    path.write_bytes(data)
    return path


def test_publish_snapshot_is_owned_immutable_and_idempotent(workspace):
    store, config, run, other = workspace
    source = write_output(run, "summary.csv", "方案,产量\nA,600\nB,650\n".encode())
    first = store.publish(config, "summary.csv")
    second = store.publish(config, "summary.csv")
    assert first["status"] == "published" and first["id"] == second["id"]
    assert first["kind"] == "table" and "storage_name" not in first
    source.write_text("changed", encoding="utf-8")
    preview = store.preview(config["_authenticated_user_id"], first["id"])
    assert preview["rows"] == [["A", "600"], ["B", "650"]]
    assert not preview["truncated"]
    with pytest.raises(MediaError, match="不存在"):
        store.artifact(other, first["id"], read=True)
    assert db.repo.list_runs(other)[0:1] == []
    assert db.repo.list_artifacts(other) == []
    assert len(db.repo.list_artifacts(config["_authenticated_user_id"])) == 1


def test_publish_uses_trusted_current_run_not_user_supplied_identity(workspace):
    store, config, run, other = workspace
    write_output(run, "result.txt", b"ready")
    with pytest.raises(MediaError):
        store.publish({**config, "_authenticated_user_id": other}, "result.txt")
    with pytest.raises(MediaError):
        store.publish({**config, "_session_id": "different"}, "result.txt")
    store.event(config["_authenticated_user_id"], run["id"], "run_status", {"state": "stopping"}, status="stopping")
    with pytest.raises(MediaError, match="不能发布"):
        store.publish(config, "result.txt")


@pytest.mark.parametrize("relative", ["../secret.txt", "/etc/passwd", "a\\secret.txt", "bad\x00name"])
def test_artifact_path_escape_rejected(workspace, relative):
    store, config, _, _ = workspace
    with pytest.raises(MediaError):
        store.publish(config, relative)


def test_symlinks_hardlinks_and_fifo_rejected(workspace, tmp_path):
    store, config, run, _ = workspace
    original = tmp_path / "not-an-output.txt"
    original.write_bytes(b"private")
    root = Path(run["workspace"])
    (root / "link.txt").symlink_to(original)
    os.link(original, root / "hardlink.txt")
    os.mkfifo(root / "pipe.txt")
    for name in ("link.txt", "hardlink.txt", "pipe.txt"):
        with pytest.raises(MediaError):
            store.publish(config, name)
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(MediaError):
        store.publish(config, "escape/not-an-output.txt")
    assert db.repo.list_artifacts(config["_authenticated_user_id"]) == []


def test_events_have_atomic_ids_and_never_persist_tool_content(workspace):
    store, config, run, _ = workspace
    uid, rid = config["_authenticated_user_id"], run["id"]
    def emit(index):
        return store.event(uid, rid, "tool_start", {
            "name": "Read", "tool_call_id": str(index),
            "inputs": {"secret": "must-not-persist"}, "result": "must-not-persist",
        })
    with ThreadPoolExecutor(max_workers=4) as pool:
        events = list(pool.map(emit, range(20)))
    assert len({item["sequence"] for item in events}) == 20
    result = store.get_run(uid, rid)
    assert "must-not-persist" not in json.dumps(result)
    store.event(uid, rid, "run_status", {"state": "completed"}, status="completed")
    assert store.event(uid, rid, "run_status", {"state": "running"}, status="running") is None
    assert store.get_run(uid, rid)["status"] == "completed"


def test_restart_marks_running_interrupted_without_resuming_execution(workspace):
    store, config, run, _ = workspace
    path = db.repo.data_directory() / "web.db"
    db._engine.dispose()
    db._engine = db._SessionLocal = None
    db.init_db(path)
    assert store.get_run(config["_authenticated_user_id"], run["id"])["status"] == "interrupted"


def test_generic_chart_and_geojson_are_validated_not_executed(workspace):
    store, config, run, _ = workspace
    chart = {"type": "chart", "chart_type": "line", "title": "指标", "x": [1, 2],
             "series": [{"name": "A", "values": [3, 4]}]}
    write_output(run, "plot.chart.json", json.dumps(chart).encode())
    result = store.publish(config, "plot.chart.json")
    assert store.preview(config["_authenticated_user_id"], result["id"])["data"] == chart
    bad = {**chart, "formatter": "fetch('https://example.invalid')"}
    write_output(run, "bad.chart.json", json.dumps(bad).encode())
    with pytest.raises(MediaError):
        store.publish(config, "bad.chart.json")
    geo = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"name": "样区"},
            "geometry": {"type": "Point", "coordinates": [120, 30]}}]}
    write_output(run, "area.geojson", json.dumps(geo).encode())
    geo_result = store.publish(config, "area.geojson")
    assert geo_result["metadata"]["bounds"] == [120, 30, 120, 30]
    assert store.preview(config["_authenticated_user_id"], geo_result["id"])["data"] == geo
    with pytest.raises(MediaError):
        artifact_preview.validate_geojson({"type": "Point", "coordinates": [30, 120]})
    with pytest.raises(MediaError):
        artifact_preview.validate_geojson({**geo, "crs": {"properties": {"name": "EPSG:3857"}}})


def test_static_html_never_contains_executable_or_external_content(workspace):
    store, config, run, _ = workspace
    payload = b'<h1>Result</h1><script>alert(1)</script><img src="https://example.invalid/x"><a href="https://example.invalid">link</a><table onclick="x()"><tr><td>42</td></tr></table>'
    write_output(run, "report.html", payload)
    item = store.publish(config, "report.html")
    safe = artifact_preview.static_report(store.artifact(config["_authenticated_user_id"], item["id"], read=True)["data"])
    assert b"<h1>Result</h1>" in safe and b"<td>42</td>" in safe
    for forbidden in (b"<script", b"onclick", b"https://", b"alert(1)", b"<img", b"href="):
        assert forbidden not in safe


def test_limits_and_preview_truncation_are_explicit(workspace):
    store, config, run, _ = workspace
    write_output(run, "too-big.txt", b"x" * 101)
    with pytest.raises(MediaError, match="大小限制"):
        Workspace(max_bytes=100).publish(config, "too-big.txt")
    rows = "value\n" + "\n".join(str(index) for index in range(300))
    value = artifact_preview.preview("table", "data.csv", rows.encode())
    assert len(value["rows"]) == 200 and value["truncated"]

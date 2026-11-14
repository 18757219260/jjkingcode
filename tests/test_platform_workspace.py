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


def test_batch_publication_returns_owned_receipts_in_declared_order(workspace):
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.tools.registry import execute_tool_outcome

    store, config, run, other = workspace
    register_artifact_tools()
    write_output(run, 'selection.csv', b'value\nsample_b\nsample_a\n')
    write_output(run, 'summary.md', '# 演示说明\n'.encode())
    params = {'title': '演示成果', 'items': [
        {'file_path': 'selection.csv', 'title': '选择结果', 'group': '数据', 'actions': ['download']},
        {'file_path': 'summary.md', 'title': '演示说明', 'group': '报告', 'actions': ['preview', 'download']},
    ]}
    outcome = execute_tool_outcome('PublishArtifact', params, config)
    result = json.loads(outcome)
    assert result['status'] == 'published'
    assert result['version'] == 1 and result['errors'] == []
    assert [item['index'] for item in result['artifacts']] == [0, 1]
    assert [item['actions'] for item in result['artifacts']] == [['download'], ['preview', 'download']]
    first, second = result['artifacts']
    assert store.preview(config['_authenticated_user_id'], first['id'])['rows'] == [['sample_b'], ['sample_a']]
    assert store.artifact(config['_authenticated_user_id'], second['id'], read=True)['data'] == '# 演示说明\n'.encode()
    with pytest.raises(MediaError):
        store.artifact(other, first['id'], read=True)
    repeated = json.loads(execute_tool_outcome('PublishArtifact', params, config))
    assert repeated == result
    assert len(store.get_run(config['_authenticated_user_id'], run['id'])['artifacts']) == 2


def test_batch_partial_success_keeps_real_assets_and_can_retry_failed_file(workspace):
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.tools.registry import execute_tool_outcome

    store, config, run, _ = workspace
    register_artifact_tools()
    write_output(run, 'ready.csv', b'value\n1\n')
    params = {'items': [{'file_path': 'ready.csv'}, {'file_path': 'later.md'}]}
    outcome = execute_tool_outcome('PublishArtifact', params, config)
    result = json.loads(outcome)
    assert result['status'] == 'partial'
    assert outcome.status == 'error' and outcome.error_code == 'artifact_partial'
    assert [item['index'] for item in result['artifacts']] == [0]
    assert [item['index'] for item in result['errors']] == [1]
    first = result['artifacts'][0]['id']
    assert store.artifact(config['_authenticated_user_id'], first, read=True)['data'] == b'value\n1\n'
    write_output(run, 'later.md', b'# Ready\n')
    retry = json.loads(execute_tool_outcome('PublishArtifact', {'items': [{'file_path': 'later.md'}]}, config))
    assert retry['status'] == 'published'
    complete = json.loads(execute_tool_outcome('PublishArtifact', params, config))
    assert complete['status'] == 'published' and complete['artifacts'][0]['id'] == first
    assert len(store.get_run(config['_authenticated_user_id'], run['id'])['artifacts']) == 2


def test_batch_receipt_stays_valid_json_at_the_web_result_limit(workspace):
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.tools.registry import execute_tool_outcome

    _, config, run, _ = workspace
    register_artifact_tools()
    items = []
    for index in range(20):
        filename = f'result-{index}.csv'
        write_output(run, filename, b'value\n1\n')
        items.append({'file_path': filename, 'title': '结果' * 100, 'group': '组' * 120})
    outcome = execute_tool_outcome('PublishArtifact', {'title': '成果' * 100, 'items': items}, config, max_output=2000)
    assert len(outcome) <= 2000
    result = json.loads(outcome)
    assert result['status'] == 'published'
    assert len(result['artifacts']) == 20 and result['errors'] == []
    assert [item['index'] for item in result['artifacts']] == list(range(20))
    assert len({item['id'] for item in result['artifacts']}) == 20


def test_batch_validates_every_item_before_publishing_a_title_or_unsafe_path(workspace):
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.tools.registry import execute_tool_outcome

    store, config, run, _ = workspace
    register_artifact_tools()
    write_output(run, 'ready.csv', b'value\n1\n')
    for invalid in ({'title': '一、结果文件', 'type': 'group'}, {'file_path': '../outside.csv'},
                    {'file_path': 'ready.csv', 'actions': ['execute']}):
        result = json.loads(execute_tool_outcome('PublishArtifact', {'items': [{'file_path': 'ready.csv'}, invalid]}, config))
        assert result['status'] == 'error'
        assert store.get_run(config['_authenticated_user_id'], run['id'])['artifacts'] == []


def test_batch_stop_retains_published_file_and_marks_the_rest_unexecuted(workspace):
    import threading
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.tools.registry import execute_tool_outcome

    store, config, run, _ = workspace
    register_artifact_tools()
    for filename in ('first.csv', 'second.csv'):
        write_output(run, filename, b'value\n1\n')
    cancelled = threading.Event()
    config['_cancel_check'] = cancelled.is_set
    context = runtime.get_ctx(config)
    previous = context.on_artifact
    context.on_artifact = lambda artifact: cancelled.set()
    try:
        result = json.loads(execute_tool_outcome('PublishArtifact', {'items': [
            {'file_path': 'first.csv'}, {'file_path': 'second.csv'},
        ]}, config))
    finally:
        context.on_artifact = previous
    assert result['status'] == 'partial'
    assert [item['index'] for item in result['artifacts']] == [0]
    assert result['errors'] == [{'index': 1, 'code': 'not_executed'}]
    assert len(store.get_run(config['_authenticated_user_id'], run['id'])['artifacts']) == 1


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

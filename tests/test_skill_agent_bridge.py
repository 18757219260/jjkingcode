from __future__ import annotations

import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from agri_structed.validation import event_path
from jjkingcode.core import agent
from jjkingcode.core import runtime
from jjkingcode.tools import registry as tool_registry
from jjkingcode.skill import loader, tools as skill_tools
from jjkingcode.web import agri_routes


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    directory = home / ".jjkingcode" / "skills"
    directory.mkdir(parents=True)
    for name in ("agri_structed",):
        (directory / name).symlink_to(root / name, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "records"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool_registry, "_registry", dict(tool_registry._registry))
    skill_tools._register()
    assert agri_routes.register_skill_tools()
    config = {"model": "openai/gpt-4o-mini", "context_window": 32768, "max_tokens": 1024,
              "log_level": "off", "permission_mode": "accept-all", "tool_profile": "full",
              "_command_surface": "web", "_authenticated_user_id": 7, "_session_id": tmp_path.name}
    backend = agri_routes.get_backend()
    yield SimpleNamespace(config=config, backend=backend, root=root, home=home, path=tmp_path)
    runtime.release_session_ctx(config["_session_id"])


def prepare(bridge):
    params = {"data": {"record": {"basic_info": {"area_mu": 2}, "season_info": {"crop_type": "rice"},
                       "sowing_info": {"field_sowing_date": "2025-05-01"}}},
              "context": {"plot_name": "东田", "season_label": "2025"}}
    return json.loads(tool_registry.get_tool("AgriPreview").func(params, bridge.config))


def test_invalid_fact_preview_uses_external_host_permission_under_auto_mode(bridge):
    params = {"data": {"events": [{"category": "cost", "event_id": "cost.1", "cost_category": "机收", "amount": "-5元"}]},
              "context": {"plot_name": "东田", "crop_type": "rice", "season_label": "2026晚稻"}}
    preview = json.loads(tool_registry.get_tool("AgriPreview").func(params, bridge.config))
    assert preview["status"] == "preview" and preview["warnings"]
    commit = {"preview_id": preview["preview_id"], "acknowledge_warnings": True}
    auto_config = {**bridge.config, "permission_mode": "auto"}
    denied = list(agent.run_tool_call("AgriCommit", commit, auto_config))
    requests = [event for event in denied if isinstance(event, agent.PermissionRequest)]
    assert len(requests) == 1
    assert "AgriCommit" in requests[0].description and preview["preview_id"] in requests[0].description
    assert not bridge.backend.storage.SQLiteStore().db_path.exists()

    requests = []
    for event in agent.run_tool_call("AgriCommit", commit, auto_config):
        if isinstance(event, agent.PermissionRequest):
            requests.append(event)
            event.granted = True
    assert len(requests) == 1
    result = json.loads(tool_registry.get_tool("AgriRead").func({"action": "records"}, bridge.config))
    assert len(result["records"]) == 1
    saved = result["records"][0]
    assert saved["record"]["economics_info"]["cost_records"][0]["amount"] is None
    assert saved["field_meta"][event_path("cost.1", "amount")]["issue"]["raw"] == "-5元"


def test_reference_record_can_be_read_with_bounded_fields(bridge):
    preview = json.loads(tool_registry.get_tool("AgriPreview").func({"data": {
        "record": {"extensions": {"soil_info": {"ph": 7.5, "data_source": "SoilGrids区域参考"}}},
        "field_meta": {"extensions.soil_info.ph": {"state": "known", "source": "tool_reference"}},
        "sources": [{"kind": "structured", "processor": "auxiliary", "raw": "区域格点参考资料" * 1000}],
    }, "context": {"plot_name": "东田", "crop_type": "rice", "season_label": "2024"}}, bridge.config))
    for event in agent.run_tool_call("AgriCommit", {"preview_id": preview["preview_id"]}, bridge.config):
        if isinstance(event, agent.PermissionRequest):
            event.granted = True
    stored = bridge.backend.storage.SQLiteStore().list_records("7")[0]
    events = list(agent.run_tool_call("AgriRead", {"action": "record", "record_id": stored["id"],
        "fields": ["id", "record.extensions", "field_meta"]}, bridge.config))
    end = next(event for event in events if isinstance(event, agent.ToolEnd))
    assert end.status == "success"
    result = json.loads(end.result)
    assert set(result) == {"id", "record.extensions", "field_meta"}
    assert result["record.extensions"]["soil_info"]["ph"] == 7.5
    assert result["field_meta"]["extensions.soil_info.ph"]["source"] == "tool_reference"
    assert "truncated" not in end.result
    assert "data" in bridge.backend.storage.SQLiteStore().get_record("7", stored["id"])


@pytest.mark.parametrize("fields", [[], ["id"] * 17, "record.extensions", [None], ["record[invalid"]])
def test_read_field_selection_rejects_malformed_requests(bridge, fields):
    preview = prepare(bridge)
    params = {"preview_id": preview["preview_id"]}
    for event in agent.run_tool_call("AgriCommit", params, bridge.config):
        if isinstance(event, agent.PermissionRequest):
            event.granted = True
    record = bridge.backend.storage.SQLiteStore().list_records("7")[0]
    result = json.loads(tool_registry.get_tool("AgriRead").func({"action": "record", "record_id": record["id"], "fields": fields}, bridge.config))
    assert result["status"] == "error"


def test_native_discovery_uses_installed_links_not_workspace_roots(bridge):
    skills = {skill.name: skill for skill in loader.load_skills()}
    for name in ("agri-structed",):
        assert name in skills
        prompt = loader.build_skill_prompt(skills[name], "东田追肥")
        assert "东田追肥" in prompt
        assert "$SKILL_DIR" not in prompt
        assert "working directory is unchanged" in prompt
    assert loader._get_skill_paths() == [Path.cwd() / ".jjkingcode/skills", bridge.home / ".jjkingcode/skills"]
    for path in (bridge.home / ".jjkingcode/skills").iterdir():
        path.unlink()
    assert not any(skill.name == "agri-structed" for skill in loader.load_skills())


def test_profile_prompt_and_actual_surface_both_enable_skills(bridge):
    disabled = {"SleepTimer", "NotebookEdit", "GetDiagnostics"}
    active = tool_registry.get_active_tool_names("full", disabled)
    prompt_surface = tool_registry.get_profile_tool_names("full", disabled)
    assert {"Skill", "SkillList", "AgriPreview", "AgriCommit", "AgriRead"} <= active & prompt_surface
    assert not disabled & active


def test_direct_registry_call_rejects_spoofed_owner_ambiguous_inputs_and_unacked_warnings(bridge):
    preview = prepare(bridge)
    assert preview["status"] == "preview"
    function = tool_registry.get_tool("AgriCommit").func
    assert json.loads(function({"preview_id": preview["preview_id"], "user_id": 8}, bridge.config))["code"] == "invalid_payload"
    assert json.loads(function({"preview_id": preview["preview_id"], "data": {}}, bridge.config))["code"] == "invalid_payload"
    assert json.loads(function({}, bridge.config))["code"] == "invalid_payload"
    bad = {"data": {"events": [{"category": "cost", "event_id": "cost.1", "cost_category": "机收", "amount": "-5元"}]},
           "context": {"plot_name": "东田", "crop_type": "rice", "season_label": "2026"}}
    assert json.loads(function(bad, bridge.config))["code"] == "warnings_unacknowledged"
    assert not bridge.backend.storage.SQLiteStore().db_path.exists()
    saved = json.loads(function({**bad, "acknowledge_warnings": True}, bridge.config))
    assert saved["status"] == "saved"
    assert json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, bridge.config))["preview"]["id"] == preview["preview_id"]
    same_season = json.loads(function({"data": {"events": [{"category": "observation", "observation": "补齐同季记录"}]},
                                       "context": {"plot_name": "东田", "season_label": "2025"}}, bridge.config))
    assert same_season["status"] == "saved"
    assert json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, bridge.config))["preview"] is None


def test_unified_web_callback_passes_season_and_field_metadata(bridge):
    params = {"data": {"season_info": {"crop_type": "rice", "crop_year": 2024},
        "sowing_info": {"nursery_sowing_date": "5月1日"},
        "fertilization_records": [{"date": "6月10号", "period": "追肥", "fertilizer_name": "有机肥", "quantity": "20斤/亩"}]},
        "context": {"plot_name": "东田", "season_label": "2024"},
        "field_meta": {"sowing_info.nursery_sowing_date": {"state": "known", "raw": "5月1日", "source": "farmer_reported"}}}
    result = json.loads(tool_registry.get_tool("AgriPreview").func(params, bridge.config))
    assert result['status'] == 'preview'
    pending = bridge.backend.agent_tools._read({'action': 'pending'}, bridge.config)['preview']
    assert pending['record']['sowing_info']['nursery_sowing_date'] == '2024-05-01'
    assert pending['events'][0]['date'] == '2024-06-10'
    assert pending['field_meta']['sowing_info.nursery_sowing_date']['raw'] == '5月1日'
    assert pending['field_meta'][event_path(pending['events'][0]['event_id'], 'date')]['source'] == 'context_year'


def test_superseded_preview_and_other_session_are_rejected(bridge):
    first, second = prepare(bridge), prepare(bridge)
    function = tool_registry.get_tool("AgriCommit").func
    for preview, config, code in ((first, bridge.config, "preview_changed"),
                                  (second, {**bridge.config, "_session_id": "different"}, "preview_not_found"),
                                  (second, {**bridge.config, "_authenticated_user_id": 8}, "preview_not_found")):
        result = json.loads(function({"preview_id": preview["preview_id"]}, config))
        assert result["code"] == code
    assert bridge.backend.storage.SQLiteStore().list_records("7") == []


def turn(text="", tools=None):
    return agent.AssistantTurn(text=text, tool_calls=tools or [], in_tokens=0, out_tokens=0)


@pytest.mark.parametrize("granted", [False, True])
def test_normal_agent_invokes_real_skill_then_uses_host_permission_for_commit(bridge, monkeypatch, granted):
    state = agent.AgentState()
    seen, pending = [], {}
    facts = {"record": {"season_info": {"crop_type": "rice"}, "basic_info": {"plot_name": "东田", "area_mu": 2}},
        "events": [{"category": "fertilization", "date": "2025-06-01", "period": "追肥", "fertilizer_name": "尿素",
                    "quantity": {"raw": "20斤/亩"}}]}

    def stream(model, system, messages, tool_schemas, config):
        names = {schema["name"] for schema in tool_schemas}
        seen.append(names)
        child = str(messages[0].get("content", "")).startswith("[Skill:")
        last = messages[-1]
        if child:
            assert {"AgriPreview", "AgriCommit", "AgriRead"} <= names
            if last["role"] == "user":
                yield turn(tools=[{"id": "preview", "name": "AgriPreview", "input": {
                    "data": facts,
                    "context": {"plot_name": "东田", "season_label": "2025"}}}])
            else:
                data = json.loads(last["content"])
                pending["id"] = data["preview_id"]
                yield turn(data["markdown"])
        elif last["role"] == "user":
            if last["content"] == "确认保存，事实已核对":
                yield turn(tools=[{"id": "commit", "name": "AgriCommit", "input": {
                    "preview_id": pending["id"], "acknowledge_warnings": True}}])
            else:
                yield turn(tools=[{"id": "skill", "name": "Skill", "input": {
                    "name": "agri-structed", "args": "2025作季，东田2亩，2025年6月1日每亩追施尿素20斤，请记录。"}}])
        else:
            yield turn("请核对预览，确认后保存。" if "Skill" in str(last) else "已处理确认请求。")
    monkeypatch.setattr(agent, "stream", stream)
    auto_config = {**bridge.config, "permission_mode": "auto"}
    first_events = list(agent.run("东田追肥，帮我记下", state, auto_config, "test system"))
    assert pending.get("id")
    assert not any(isinstance(event, agent.PermissionRequest) for event in first_events)
    assert bridge.backend.storage.SQLiteStore().list_records("7") == []
    requests = []
    for event in agent.run("确认保存，事实已核对", state, auto_config, "test system"):
        if isinstance(event, agent.PermissionRequest):
            requests.append(event)
            assert "AgriCommit" in event.description and pending["id"] in event.description
            event.granted = granted
    assert len(requests) == 1
    records = bridge.backend.storage.SQLiteStore().list_records("7")
    assert len(records) == int(granted)
    if granted:
        assert records[0]["events"][0]["quantity"]["value"] == 20
        assert records[0]["events"][0]["quantity"]["unit"] == "斤"
        item = records[0]["record"]["fertilization_records"][0]
        assert item["fertilizer_name"] == "尿素" and item["date"] == "2025-06-01"
        assert item["npk_ratio"] is None
        assert records[0]["data"]["session_id"] == bridge.config["_session_id"]
    assert "Skill" in seen[0]


def test_web_nested_skill_permission_reuses_bound_approval_without_losing_events(bridge, monkeypatch, request):
    from jjkingcode.web.api import ChatSession
    from jjkingcode.web import db
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(bridge.path / "web.db"))
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(bridge.path / "web.db")
    with db.session_scope() as store:
        store.add(db.User(id=7, username="owner", password_hash="test-only"))
    directory = bridge.home / ".jjkingcode/skills/permission-fixture"
    directory.mkdir()
    (directory / "SKILL.md").write_text("---\nname: permission-fixture\ndescription: test\nallowed-tools: [FixtureWrite]\n---\nExecute FixtureWrite once.", encoding="utf-8")
    calls = []
    tool_registry.register_tool(tool_registry.ToolDef(name="FixtureWrite", schema={"name": "FixtureWrite", "input_schema": {"type": "object", "properties": {}}},
        func=lambda params, config: calls.append(params) or "completed", read_only=False, concurrent_safe=False))
    session = ChatSession(bridge.config, user_id=7, session_id=bridge.config["_session_id"])
    session._active_run = session._workspace.begin(7, session.session_id, "nested skill approval", kind="agent")
    session._workspace.configure(session.config, session._active_run)
    session._busy.set()
    def cleanup():
        session._busy.clear()
        runtime.get_ctx(session.config).on_nested_event = None
        db._engine.dispose()
    request.addfinalizer(cleanup)
    events = []
    def broadcast(event):
        events.append(event)
        if event.type == "permission_request":
            assert not session.approve_permission(True, "stale-request")
            assert session.approve_permission(True, event.data["request_id"])
            assert not session.approve_permission(True, event.data["request_id"])
    session._broadcast = broadcast
    runtime.get_ctx(bridge.config).on_nested_event = session._relay_nested_event
    def stream(model, system, messages, tool_schemas, config):
        if messages[-1]["role"] == "user":
            yield turn(tools=[{"id": "write", "name": "FixtureWrite", "input": {}}])
        else:
            yield turn("完成")
    monkeypatch.setattr(agent, "stream", stream)
    result = skill_tools._skill_tool({"name": "permission-fixture"}, {**session.config, "permission_mode": "auto"})
    assert result == "完成" and calls == [{}]
    assert [event.type for event in events] == ["permission_request", "permission_response", "tool_start", "tool_end"]


def test_repreview_preserves_attachment_provenance_and_consumes_pending_snapshot(bridge):
    media = agri_routes.get_attachments()
    uid, sid = str(bridge.config["_authenticated_user_id"]), bridge.config["_session_id"]
    attachment = media.save(uid, sid, "record.txt", "text/plain", "东田灌水，用量待补充".encode())["attachment"]
    sources, _ = media.sources(uid, sid, [attachment["id"]])
    config = {**bridge.config, "_attachment_ids": [attachment["id"]], "_attachment_sources": sources}
    params = {"data": {"record": {"basic_info": {"area_mu": 2}, "season_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-06-01", "operation": "灌水"}]},
        "context": {"plot_name": "东田", "season_label": "2025"}}
    first = json.loads(tool_registry.get_tool("AgriPreview").func(params, config))
    pending = json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, config))["preview"]
    assert first["status"] == "preview"
    assert any(source.get("attachment_id") == attachment["id"] for source in pending["sources"])
    event = {**pending["events"][0], "intent": "supplement", "water_quantity": {"value": 10, "unit": "mm", "basis": "per_mu"}}
    second = json.loads(tool_registry.get_tool("AgriPreview").func(
        {**params, "data": {"record": params["data"]["record"], "events": [event]}, "raw_inputs": ["用量10毫米"]}, bridge.config))
    pending = json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, bridge.config))["preview"]
    assert any(source.get("attachment_id") == attachment["id"] for source in pending["sources"])
    assert pending["raw_inputs"] == ["东田灌水，用量待补充", "用量10毫米"]
    command = {"preview_id": second["preview_id"]}
    result = json.loads(tool_registry.get_tool("AgriCommit").func(command, bridge.config))
    assert result["status"] == "saved"
    saved = json.loads(tool_registry.get_tool("AgriRead").func(
        {"action": "record", "record_id": result["record_id"]}, bridge.config))
    irrigation = saved["record"]["water_management"]["records"][0]
    assert irrigation["event_id"] == pending["events"][0]["event_id"]
    assert irrigation["operation"] == "灌水"
    assert irrigation["water_quantity"] == {"raw": None, "value": 10, "unit": "mm", "basis": "per_mu"}
    assert json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, bridge.config))["preview"] is None
    prepare(bridge)
    next_pending = json.loads(tool_registry.get_tool("AgriRead").func({"action": "pending"}, bridge.config))["preview"]
    assert next_pending["raw_inputs"] == []
    assert any(source.get("attachment_id") == attachment["id"] for source in next_pending["sources"])  # 已保存档案的来源仍需保留。

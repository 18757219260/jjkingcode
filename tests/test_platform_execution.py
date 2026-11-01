from __future__ import annotations

import json
from pathlib import Path
import shlex
import sys
import time

import pytest

from jjkingcode.core import agent
from jjkingcode.core import runtime
from jjkingcode.tools import registry as tool_registry
from jjkingcode.skill import loader
from jjkingcode.skill.executor import execute_skill, skill_config
from jjkingcode.web import api, db, platform_routes
from jjkingcode.web.workspace import Workspace


@pytest.fixture
def platform(tmp_path, monkeypatch):
    home = tmp_path / "home"
    directory = home / ".jjkingcode" / "skills" / "file-analysis"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "---\nname: file-analysis\ndescription: Summarize a file and publish its output.\n"
        "allowed-tools: [Write, Read, PublishArtifact]\ncontext: fork\n---\n"
        "Use the native file tools to create and publish a completed result.\n", encoding="utf-8")
    (directory / "reference.txt").write_text("trusted skill asset", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "legacy-media"))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(tool_registry, "_registry", dict(tool_registry._registry))
    db.init_db(tmp_path / "web.db")
    user = db.repo.create_user("researcher", "fixture")
    other = db.repo.create_user("other", "fixture")
    config = {"model": "openai/gpt-4o-mini", "context_window": 32768, "max_tokens": 1024,
              "log_level": "off", "permission_mode": "accept-all", "tool_profile": "full"}
    chat = api.ChatSession(config, user["id"])
    yield chat, directory, other["id"], tmp_path
    runtime.release_session_ctx(chat.session_id)
    db._engine.dispose()


def turn(text="", tools=None):
    return agent.AssistantTurn(text=text, tool_calls=tools or [], in_tokens=1, out_tokens=1)


def finish(chat):
    chat._agent_thread.join(timeout=8)
    assert not chat._agent_thread.is_alive()
    assert not chat._busy.is_set()
    runs = db.repo.list_runs(chat.user_id)
    return runs[0]


def test_skill_catalog_is_dynamic_without_any_agricultural_install(platform):
    chat, directory, _, _ = platform
    result = platform_routes.skill_catalog(chat.config)
    names = {item["name"] for item in result["skills"]}
    assert "file-analysis" in names
    assert "agri-structed" not in names
    assert all("file_path" not in item and "prompt" not in item for item in result["skills"])
    second = directory.parent / "new-analysis"
    second.mkdir()
    (second / "SKILL.md").write_text("---\nname: new-analysis\ndescription: New installed capability\n---\nAnalyze.", encoding="utf-8")
    assert "new-analysis" in {item["name"] for item in platform_routes.skill_catalog(chat.config)["skills"]}
    (second / "SKILL.md").unlink()
    assert "new-analysis" not in {item["name"] for item in platform_routes.skill_catalog(chat.config)["skills"]}
    with pytest.raises(Exception, match="未安装"):
        chat.submit_prompt("test", skill_name="new-analysis")


def test_explicit_skill_uses_native_executor_and_publishes_real_output(platform, monkeypatch):
    chat, _, other, _ = platform
    count, seen = [], []

    def stream(model, system, messages, tool_schemas, config):
        count.append(1)
        seen.append({item["name"] for item in tool_schemas})
        assert config["_skill_run"] is True
        assert config["_authenticated_user_id"] == chat.user_id
        assert Path(config["_worktree_cwd"]).is_dir()
        if len(count) == 1:
            yield turn(tools=[{"id": "same-provider-id", "name": "Write", "input": {
                "file_path": "summary.csv", "content": "group,value\nA,10\nB,20\n"}}])
        elif len(count) == 2:
            yield turn(tools=[{"id": "same-provider-id", "name": "PublishArtifact", "input": {"file_path": "summary.csv"}}])
        else:
            yield turn("The completed result is published.")

    monkeypatch.setattr(agent, "stream", stream)
    assert chat.submit_prompt("Analyze my example", skill_name="file-analysis")
    run = finish(chat)
    assert run["status"] == "completed" and run["skill_name"] == "file-analysis"
    assert all("Bash" not in names and "PublishArtifact" in names for names in seen)
    details = Workspace().get_run(chat.user_id, run["id"])
    assert len(details["artifacts"]) == 1
    artifact = details["artifacts"][0]
    assert Workspace().preview(chat.user_id, artifact["id"])["rows"] == [["A", "10"], ["B", "20"]]
    starts = [item for item in details["events"] if item["type"] == "tool_start"]
    ends = [item for item in details["events"] if item["type"] == "tool_end"]
    assert len(starts) == len(ends) == 2
    assert len({item["data"]["tool_call_id"] for item in starts}) == 2
    assert [item["data"]["tool_call_id"] for item in starts] == [item["data"]["tool_call_id"] for item in ends]
    assert not db.repo.list_runs(other) and not db.repo.list_artifacts(other)
    assert "_web_run_id" not in chat.config and "_worktree_cwd" not in chat.config
    assert chat._agent_state.messages[0]["content"] == "Analyze my example"
    assert chat._agent_state.messages[-1]["content"] == "The completed result is published."
    assert any(event.type == "artifact_ready" for event in chat._event_buffer)
    assert all("inputs" not in item["data"] and "result" not in item["data"] for item in details["events"])


def test_native_skill_restrictions_intersect_and_apply_inline(platform, monkeypatch):
    chat, _, _, _ = platform
    skill = next(item for item in loader.load_skills() if item.name == "file-analysis")
    skill.context = "inline"
    parent = {**chat.config, "_allowed_tools": ["Read"]}
    scoped = skill_config(skill, parent)
    assert scoped["_allowed_tools"] == ["Read"] and parent["_allowed_tools"] == ["Read"]
    captured = []
    def fake_run(prompt, state, config, system_prompt, **kwargs):
        captured.append(config)
        yield agent.TextChunk("done")
    monkeypatch.setattr(agent, "run", fake_run)
    list(execute_skill(skill, "input", agent.AgentState(), parent, "system"))
    assert captured[0]["_allowed_tools"] == ["Read"]
    blocked = platform_routes.skill_catalog({**chat.config, "disabled_tools": ["Skill"]})
    assert not next(item for item in blocked["skills"] if item["name"] == "file-analysis")["available"]


def test_file_tools_rebase_to_workspace_and_skill_assets_stay_readonly(platform):
    chat, directory, _, _ = platform
    store = Workspace()
    run = store.begin(chat.user_id, chat.session_id, "filesystem scope")
    config = dict(chat.config)
    store.configure(config, run)
    from jjkingcode.tools import execute_tool
    result = execute_tool("Write", {"file_path": "own.txt", "content": "own output"}, permission_mode="accept-all", config=config)
    assert "Error" not in result
    assert (Path(run["workspace"]) / "own.txt").read_text() == "own output"
    result = execute_tool("Read", {"file_path": str(directory / "reference.txt")}, permission_mode="accept-all", config=config)
    assert "trusted skill asset" in result
    result = execute_tool("Write", {"file_path": str(directory / "reference.txt"), "content": "replace"}, permission_mode="accept-all", config=config)
    assert "Error" in result
    assert (directory / "reference.txt").read_text() == "trusted skill asset"


def test_cancel_stops_owned_shell_before_output_and_stale_run_cannot_cancel(platform, monkeypatch):
    chat, _, _, _ = platform
    command = (f"{shlex.quote(sys.executable)} -c " + shlex.quote(
        "from pathlib import Path; import time; Path('started').write_text('yes'); "
        "time.sleep(30); Path('must-not-exist').write_text('late')"))
    def stream(model, system, messages, tool_schemas, config):
        yield turn(tools=[{"id": "sleep", "name": "Bash", "input": {"command": command, "timeout": 40}}])
    monkeypatch.setattr(agent, "stream", stream)
    assert chat.submit_prompt("Run a local controlled task")
    rid = chat._last_run_id
    root = Path(chat._active_run["workspace"])
    deadline = time.monotonic() + 4
    while not (root / "started").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert (root / "started").exists()
    assert not chat.request_stop(run_id="old-run")
    assert not chat._cancel_event.is_set()
    assert chat.request_stop(run_id=rid)
    run = finish(chat)
    assert run["status"] == "cancelled"
    assert not (root / "must-not-exist").exists()
    assert not chat.request_stop(run_id=rid)


def test_route_ownership_download_and_controlled_html(platform, monkeypatch):
    chat, _, other, _ = platform
    store = Workspace()
    run = store.begin(chat.user_id, chat.session_id, "report")
    store.event(chat.user_id, run["id"], "run_status", {"state": "running"}, status="running")
    config = dict(chat.config)
    store.configure(config, run)
    (Path(run["workspace"]) / "report.html").write_text("<h1>Result</h1><script>fetch('/leak')</script>", encoding="utf-8")
    item = store.publish(config, "report.html")
    def route(path, uid=chat.user_id, method="GET", body=None):
        return platform_routes.route(method, path, "", body, uid,
            get_session_config=lambda uid, sid: chat.config if uid == chat.user_id and sid == chat.session_id else None,
            base_config=chat.config, cancel_run=lambda *args: False)
    response = route(f"/api/artifacts/{item['id']}/content")
    assert response.status == 200 and "sandbox" in response.headers
    assert b"<h1>Result</h1>" in response.body and b"fetch('/leak')" not in response.body
    assert route(f"/api/artifacts/{item['id']}/download").status == 200
    assert route(f"/api/artifacts/{item['id']}", other).status == 404
    assert route(f"/api/runs/{run['id']}", other).status == 404
    assert route(f"/api/runs/{run['id']}/cancel", method="POST", body={}).status == 409

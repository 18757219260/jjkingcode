"""Staged Web inputs must cross the real tool dispatcher, not process cwd."""
from __future__ import annotations

from dataclasses import replace
import importlib.util
import io
from pathlib import Path
import uuid

import pytest

from jjkingcode.core import agent
from jjkingcode.core import runtime
from jjkingcode.tools import registry as tool_registry
from jjkingcode.tools import execute_tool
from jjkingcode.web import api, attachment_routes, db
from jjkingcode.web.attachments import AttachmentStore
from jjkingcode.web.workspace import Workspace


@pytest.fixture
def staged(tmp_path, monkeypatch):
    from openpyxl import Workbook
    from PIL import Image
    from test_agri_media_workflow import pdf_bytes

    home, server_cwd = tmp_path / "home", tmp_path / "server-cwd"
    home.mkdir()
    server_cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(home / "agri"))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.chdir(server_cwd)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(tool_registry, "_registry", dict(tool_registry._registry))
    tool_registry.clear_tool_cache()
    db.init_db(tmp_path / "web.db")
    uid = db.repo.create_user("staged-reader", "fixture")["id"]
    sid = uuid.uuid4().hex[:12]
    db.repo.upsert_session(sid, uid)
    workspace = Workspace()
    run = workspace.begin(uid, sid, "Read staged inputs")
    config = {"_command_surface": "web", "_authenticated_user_id": uid,
              "_session_id": sid, "tool_profile": "full"}
    workspace.configure(config, run)

    book = Workbook()
    book.active.append(["name", "value"])
    book.active.append(["XLSX_MARKER", 17])
    spreadsheet = io.BytesIO()
    book.save(spreadsheet)
    book.close()
    image = io.BytesIO()
    Image.new("RGB", (12, 12), "green").save(image, format="PNG")
    samples = [
        ("csv", "气象 数据.csv", "text/csv", b"name,value\nCSV_MARKER,42\n"),
        ("xlsx", "survey.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", spreadsheet.getvalue()),
        ("pdf", "report.pdf", "application/pdf", pdf_bytes("STAGED_PDF_MARKER")),
        ("png", "field.png", "image/png", image.getvalue()),
    ]
    inputs = workspace.stage_inputs(config, [{"attachment": {"id": key, "filename": name,
        "content_type": content_type}, "data": data} for key, name, content_type, data in samples])
    paths = {item["attachment_id"]: item["path"] for item in inputs}
    db.repo.set_run_outcome(uid, run["id"], termination_confirmed=True)
    workspace.event(uid, run["id"], "run_status", {"state": "completed"}, status="completed")
    yield workspace, config, run, paths, server_cwd
    runtime.release_session_ctx(sid)
    tool_registry.clear_tool_cache()
    db._engine.dispose()


@pytest.mark.parametrize("kind,name,options,marker", [
    ("csv", "ReadSpreadsheet", {"mode": "data"}, "CSV_MARKER"),
    ("xlsx", "ReadSpreadsheet", {"mode": "data"}, "XLSX_MARKER"),
    ("png", "ReadImage", {"mode": "visual"}, "Image loaded:"),
    ("pdf", "ReadPDF", {}, "STAGED_PDF_MARKER"),
])
def test_staged_relative_input_reaches_real_reader_as_absolute_path(staged, monkeypatch, kind, name, options, marker):
    _, config, run, paths, server_cwd = staged
    definition = tool_registry.get_tool(name)
    observed = []
    def probe(params, actual_config):
        observed.append(params["file_path"])
        return definition.func(params, actual_config)
    tool_registry._registry[name] = replace(definition, func=probe)
    relative = paths[kind]
    assert Path.cwd() == server_cwd
    assert not (server_cwd / relative).exists()
    assert (Path(run["workspace"]) / relative).is_file()
    result = execute_tool(name, {"file_path": relative, **options}, config=config)
    assert observed == [str((Path(run["workspace"]) / relative).resolve())]
    assert Path.cwd() == server_cwd
    if kind == "pdf" and importlib.util.find_spec("fitz") is None:
        # This branch proves dispatch/path normalization, not PDF extraction.
        assert "requires pymupdf" in result
    else:
        assert marker in result, result
        assert not result.startswith("Error:")


@pytest.mark.parametrize("name", ["ReadSpreadsheet", "ReadPDF", "ReadImage"])
def test_reader_dispatch_rejects_outside_paths_before_calling_reader(staged, name):
    _, config, _, _, server_cwd = staged
    outside = server_cwd / "outside.txt"
    outside.write_text("OUTSIDE_FIXTURE", encoding="utf-8")
    definition = tool_registry.get_tool(name)
    called = []
    tool_registry._registry[name] = replace(definition, func=lambda params, cfg: called.append(params) or "must not run")
    for path in (str(outside), "../../../../outside.txt"):
        result = execute_tool(name, {"file_path": path}, config=config)
        assert "outside the allowed root" in result
    assert called == []


def test_optional_daemon_tickle_uses_its_registered_rpc(monkeypatch):
    from jjkingcode.daemon import client as daemon_client
    from jjkingcode.optional import proactive
    calls = []
    monkeypatch.setattr(proactive, "_proactive_daemon_running", lambda: True)
    monkeypatch.setattr(daemon_client, "call_rpc", lambda method, params=None:
                        (calls.append((method, params)) or True, {"result": {"last_tick_at": 123}}))
    proactive.tickle_daemon()
    proactive.tickle_daemon()
    assert [method for method, _ in calls] == ["proactive.tickle", "proactive.tickle"]


def test_web_agent_keeps_staged_input_root_without_daemon_side_effects(staged, tmp_path, monkeypatch):
    from jjkingcode.daemon import client as daemon_client
    from jjkingcode.optional import proactive

    workspace, config, _, _, server_cwd = staged
    chat = api.ChatSession({"model": "openai/gpt-4o-mini", "tool_profile": "full",
        "permission_mode": "auto", "context_window": 32768, "max_tokens": 1024,
        "optional_features": [], "log_level": "off", "_allowed_tools": ["ReadSpreadsheet"]},
        config["_authenticated_user_id"], session_id=config["_session_id"])
    attachments = AttachmentStore(tmp_path / "input-sources.db")
    saved = attachments.save(str(chat.user_id), chat.session_id, "weather.csv", "text/csv",
                             b"name,value\nWEB_READER_MARKER,73\n")["attachment"]
    monkeypatch.setattr(attachment_routes, "get_attachments", lambda: attachments)
    calls, observed = [], {}
    monkeypatch.setattr(proactive, "_proactive_daemon_running", lambda: True)
    def rpc(method, params=None):
        calls.append((method, params))
        return True, {"result": {"last_tick_at": 123}}
    monkeypatch.setattr(daemon_client, "call_rpc", rpc)
    interaction = runtime.get_session_ctx(chat.session_id)
    interaction.last_interaction_time = 0

    def stream(model, system, messages, tool_schemas, config):
        observed.setdefault("contexts", []).append({"cwd": Path.cwd(), "root": config.get("_worktree_cwd"),
                                                    "indexed": "Verified input file index" in system})
        if messages[-1]["role"] == "user":
            inputs = config.get("_input_files") or []
            relative = inputs[0].get("path") if inputs else None
            observed["path"] = relative
            if not isinstance(relative, str):
                yield agent.AssistantTurn(text="No staged input index supplied.", tool_calls=[], in_tokens=0, out_tokens=0)
                return
            yield agent.AssistantTurn(text="", tool_calls=[{"id": "read-staged",
                "name": "ReadSpreadsheet", "input": {"file_path": relative, "mode": "data"}}],
                in_tokens=0, out_tokens=0)
        else:
            observed["result"] = messages[-1]["content"]
            yield agent.AssistantTurn(text="附件读取工具已返回。", tool_calls=[], in_tokens=0, out_tokens=0)
    monkeypatch.setattr(agent, "stream", stream)
    try:
        assert chat.submit_prompt("请读取所选CSV附件。", [saved["id"]])
        chat._agent_thread.join(timeout=8)
        assert not chat._agent_thread.is_alive()
        assert chat.is_idle()
        assert workspace.get_run(chat.user_id, chat._last_run_id)["status"] == "completed"
        assert observed["contexts"]
        assert all(item["cwd"] == server_cwd and item["indexed"] and isinstance(item["root"], str)
                   and Path(item["root"]).is_absolute() and Path(item["root"]) != server_cwd
                   for item in observed["contexts"])
        assert isinstance(observed.get("path"), str) and observed["path"].startswith("inputs/")
        assert not Path(observed["path"]).is_absolute()
        assert "WEB_READER_MARKER" in observed.get("result", ""), observed
        assert Path.cwd() == server_cwd
        assert calls == []  # Web interaction must not wake an optional daemon.
        assert interaction.last_interaction_time > 0
    finally:
        if not chat.is_idle():
            chat.request_stop()
            chat._agent_thread.join(timeout=8)
        chat.cleanup()

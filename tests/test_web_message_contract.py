"""UI history stays compact without losing private attachment context on reload."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import uuid

import pytest
from sqlalchemy import select

from test_agri_web import request, response_json, status, upload, web
from jjkingcode.core import agent
from jjkingcode.skill import loader
from jjkingcode.web import api, db, platform_routes
from jjkingcode.web.message_content import (
    ATTACHMENT_CONTEXT, ATTACHMENT_PROMPT, legacy_attachment_text, user_message_text,
)
from jjkingcode.web.models import Message


def finish(chat):
    chat._agent_thread.join(timeout=10)
    assert not chat._agent_thread.is_alive()
    assert chat.is_idle()
    assert db.repo.list_runs(chat.user_id, chat.session_id)[0]["status"] == "completed"


@pytest.mark.parametrize("prompt", ["", "请整理这些事实"])
def test_attachment_ui_and_private_history_survive_reload(web, monkeypatch, prompt):
    body = "PRIVATE_ATTACHMENT_START\n" + "水稻实际操作记录。" * 2200 + "\nPRIVATE_ATTACHMENT_END"
    attachment = response_json(upload(web, filename="田间记录.txt", data=body.encode()))["attachment"]
    seen = []

    def stream(model, system, messages, tool_schemas, config):
        seen.append([dict(message) for message in messages])
        yield agent.TextChunk("已收到，请核对。")
        yield agent.AssistantTurn(text="已收到，请核对。", tool_calls=[], in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, "stream", stream)
    key = "message-contract-" + uuid.uuid4().hex
    assert web.session.submit_prompt(prompt, [attachment["id"]], request_key=key)
    finish(web.session)
    display = user_message_text(prompt, ["田间记录.txt"])
    expanded = (prompt or ATTACHMENT_PROMPT) + ATTACHMENT_CONTEXT + f"[附件 {attachment['id']}]\n{body}"
    assert seen[0][-1]["content"] == expanded
    assert web.session.get_messages()[0]["content"] == display
    assert db.repo.get_messages(web.sid)[0]["content"] == display
    assert db.repo.get_model_messages(web.sid, web.uid)[0]["content"] == expanded
    assert db.repo.get_model_messages(web.sid, web.visitor) == []
    with db.session_scope() as connection:
        row = connection.scalar(select(Message).where(Message.session_id == web.sid, Message.role == "user"))
        assert row.content == display and row.model_content == expanded
    run = db.repo.list_runs(web.uid, web.sid)[0]
    assert run["title"] == " ".join(display.split())[:200]
    assert web.session.title == display.splitlines()[0][:60]
    assert db.repo.get_run_request(web.uid, run["id"])["prompt"] == prompt
    for path in (f"/api/sessions/{web.sid}", f"/api/sessions/{web.sid}/export"):
        result = request(path, cookie=web.cookie)
        assert "200 OK" in status(result)
        assert b"PRIVATE_ATTACHMENT_START" not in result
        assert b"PRIVATE_ATTACHMENT_END" not in result
        assert b"model_content" not in result
    assert "404 Not Found" in status(request(f"/api/sessions/{web.sid}", cookie=web.visitor_cookie))

    # A duplicate request is a replay of acceptance, not another UI message.
    assert web.session.submit_prompt(prompt, [attachment["id"]], request_key=key)
    assert len([message for message in web.session.messages if message["role"] == "user"]) == 1
    restored = api.ChatSession(web.session.config, web.uid, session_id=web.sid)
    try:
        assert restored.messages[0]["content"] == display
        assert restored._agent_state.messages[0]["content"] == expanded
        assert restored.submit_prompt("继续追问")
        finish(restored)
        assert seen[-1][0]["content"] == expanded
        assert seen[-1][-1]["content"] == "继续追问"
    finally:
        restored.cleanup()


@pytest.mark.parametrize("prompt,skill,expected", [
    ("普通咨询", None, "普通咨询"),
    ("", "agri-structed", "请使用 agri-structed。"),
])
def test_plain_and_empty_selected_skill_have_one_default(web, monkeypatch, prompt, skill, expected):
    observed = []

    def run_agent(value):
        observed.append(value)

    monkeypatch.setattr(web.session, "_run_agent", run_agent)
    assert web.session.submit_prompt(prompt, skill_name=skill)
    finish(web.session)
    assert observed == [expected]
    assert web.session.messages[0]["content"] == expected
    assert db.repo.get_model_messages(web.sid, web.uid)[0]["content"] == expected
    with db.session_scope() as connection:
        row = connection.scalar(select(Message).where(Message.session_id == web.sid))
        assert row.model_content is None
    run = db.repo.list_runs(web.uid, web.sid)[0]
    assert db.repo.get_run_request(web.uid, run["id"])["prompt"] == prompt


@pytest.mark.parametrize("owner", [None, True, 0, -1, "1"])
def test_private_history_requires_explicit_owner(web, owner):
    with pytest.raises(ValueError, match="owning user"):
        db.repo.get_model_messages(web.sid, owner)


def test_legacy_expanded_messages_are_projected_not_rewritten(web):
    aid = "legacy-attachment-id"
    spec = {"version": 1, "kind": "agent", "prompt": "", "skill_name": None,
            "attachments": [{"id": aid, "version": "old-version"}]}
    expanded = ATTACHMENT_PROMPT + ATTACHMENT_CONTEXT + f"[附件 {aid}]\nPRIVATE_OLD_FACT"
    # Same-looking ordinary text outside the matching run interval stays intact.
    db.repo.append_message(web.sid, "user", expanded)
    rid = uuid.uuid4().hex
    db.repo.create_run(web.uid, web.sid, rid, "legacy", request=spec)
    mid = db.repo.append_message(web.sid, "user", expanded)
    db.repo.append_run_event(web.uid, rid, "run_status", {"state": "running"}, status="running")
    assert db.repo.get_messages(web.sid)[0]["content"] == expanded
    assert db.repo.get_messages(web.sid)[1]["content"] == user_message_text("", [aid])
    assert db.repo.get_model_messages(web.sid, web.uid)[1]["content"] == expanded
    with db.session_scope() as connection:
        assert connection.get(Message, mid).content == expanded
    assert legacy_attachment_text("quoted " + expanded, spec) is None
    assert legacy_attachment_text(expanded, {**spec, "attachments": [{"id": "other"}]}) is None
    assert legacy_attachment_text(expanded, {**spec, "version": 2}) is None


def test_old_message_table_migrates_without_changing_content(tmp_path, monkeypatch):
    path = tmp_path / "old-web.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, "
                           "role TEXT NOT NULL, content TEXT NOT NULL, tool_calls_json TEXT, created_at FLOAT NOT NULL)")
        connection.execute("INSERT INTO messages VALUES (1, 'old', 'user', 'original <text>', NULL, 123)")
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    try:
        db.init_db(path)
        db.init_db(path)
        assert db.repo.get_messages("old")[0]["content"] == "original <text>"
        with sqlite3.connect(path) as connection:
            columns = [row[1] for row in connection.execute("PRAGMA table_info(messages)")]
            assert columns.count("model_content") == 1
            assert connection.execute("SELECT content, model_content FROM messages").fetchone() == ("original <text>", None)
    finally:
        if db._engine is not None:
            db._engine.dispose()


def test_repository_skill_names_are_canonical_in_underscore_install_dirs(web, monkeypatch):
    monkeypatch.chdir(web.path)
    discovered = {skill.name: skill for skill in loader.load_skills()}
    root = Path(__file__).resolve().parents[1]
    for directory, canonical in (("agri_structed", "agri-structed"),):
        assert f"name: {canonical}\n" in (root / directory / "SKILL.md").read_text(encoding="utf-8")
        assert Path(discovered[canonical].file_path).parent.name == directory
    assert response_json(request("/api/platform/capabilities", cookie=web.cookie))["agri_records"] is True


@pytest.mark.parametrize("name,available", [("ordinary-analysis", False),
    ("agri-structed-renamed", False), ("agri-structed", True)])
def test_metadata_catalog_does_not_execute_skill_python(web, monkeypatch, name, available):
    directory = web.path / "metadata-only" / "agri_structed"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Metadata only\n---\nBody.", encoding="utf-8")
    (directory / "__init__.py").write_text("raise RuntimeError('metadata listing must not execute me')\n", encoding="utf-8")
    monkeypatch.setattr(loader, "_get_skill_paths", lambda: [directory.parent])
    # Exercise the actual metadata parser, not a fake Skill object.
    skills = loader.load_skills(include_builtins=False)
    selected = [skill for skill in skills if Path(skill.file_path).parent == directory]
    assert len(selected) == 1
    monkeypatch.setattr(loader, "load_skills", lambda: selected)
    payload = response_json(request("/api/platform/capabilities", cookie=web.cookie))
    assert payload["agri_records"] is available
    assert [skill["name"] for skill in platform_routes.skill_catalog(web.session.config)["skills"]] == [name]

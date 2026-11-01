from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jjkingcode.core import runtime
from jjkingcode.skill import tools as skill_tools  # noqa: F401
from jjkingcode.tools.registry import get_all_tools
from jjkingcode.tools import execute_tool


def _response(text="已整理农事。", reasoning="", tool_calls=None):
    delta = SimpleNamespace(content=text, reasoning_content=reasoning, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)


@pytest.fixture
def skill_session(tmp_path, monkeypatch):
    import openai

    monkeypatch.chdir(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    directory = tmp_path / ".jjkingcode" / "skills" / "upstream-note"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "---\nname: upstream-note\ndescription: 整理农事\n---\n"
        "输入：$ARGUMENTS\n资料：$SKILL_DIR\n", encoding="utf-8")
    requests = []
    responses = [[_response()]]
    latest = []

    class Completions:
        def create(self, **kwargs):
            requests.append(kwargs)
            if responses:
                latest[:] = responses.pop(0)

            def stream():
                for chunk in latest or [_response()]:
                    if isinstance(chunk, Exception):
                        raise chunk
                    yield chunk

            return stream()

    def client(**kwargs):
        return SimpleNamespace(chat=SimpleNamespace(completions=Completions()))

    monkeypatch.setattr(openai, "OpenAI", client)
    session_id = "upstream-skill-" + tmp_path.name
    config = {"model": "openai/gpt-4o-mini", "openai_api_key": "fixture-only-key",
              "context_window": 32768, "max_tokens": 1024, "log_level": "off",
              "_session_id": session_id,
              "disabled_tools": [tool.name for tool in get_all_tools()]}
    yield SimpleNamespace(config=config, requests=requests, responses=responses, directory=directory)
    runtime.release_session_ctx(session_id)


def test_skill_accepts_object_argument_without_losing_chinese_text(skill_session):
    text = "昨天东田施了二十斤尿素，日期待确认"
    result = execute_tool("Skill", {"name": "upstream-note", "args": {"args": text}},
                          config=skill_session.config)
    assert result == "已整理农事。"
    prompt = skill_session.requests[0]["messages"][1]["content"]
    assert text in prompt
    assert str(skill_session.directory) in prompt


@pytest.mark.parametrize("args,expected", [
    (None, ""), ({"value": "移栽"}, "移栽"),
    (["每亩", "10公斤"], "每亩 10公斤"), ([], ""),
    (5, "5"), (1.5, "1.5"), ("literal $SKILL_DIR", "literal $SKILL_DIR"),
])
def test_skill_accepts_unambiguous_argument_shapes(skill_session, args, expected):
    result = execute_tool("Skill", {"name": "upstream-note", "args": args},
                          config=skill_session.config)
    assert result == "已整理农事。"
    prompt = skill_session.requests[0]["messages"][1]["content"]
    assert f"输入：{expected}\n" in prompt


@pytest.mark.parametrize("params,field", [
    ({"name": None}, "name"), ({"name": {"name": "upstream-note"}}, "name"),
    ({"name": "upstream-note", "args": {"a": "x", "b": "y"}}, "args"),
    ({"name": "upstream-note", "args": {"args": {"args": "x"}}}, "args"),
    ({"name": "upstream-note", "args": {}}, "args"),
    ({"name": "upstream-note", "args": ["x", 1]}, "args"),
    ({"name": "upstream-note", "args": True}, "args"),
])
def test_skill_rejects_ambiguous_input_before_model_call(skill_session, params, field):
    result = execute_tool("Skill", params, config=skill_session.config)
    assert result.startswith(f'Error: Skill "{field}" must be a string')
    assert "Example:" in result
    assert skill_session.requests == []


def test_skill_returns_final_answer_without_tool_narration_or_reasoning(skill_session, tmp_path):
    note = tmp_path / "record.txt"
    note.write_text("东田尿素10公斤/亩", encoding="utf-8")
    tool_call = SimpleNamespace(index=0, id="note-read", function=SimpleNamespace(
        name="Read", arguments=json.dumps({"file_path": str(note)})))
    skill_session.responses[:] = [
        [_response("我先检查原记录。", "private-before", [tool_call])],
        [_response("每亩尿素10公斤。", "private-final")],
    ]
    config = {**skill_session.config,
              "disabled_tools": [tool.name for tool in get_all_tools() if tool.name != "Read"]}
    result = execute_tool("Skill", {"name": "upstream-note", "args": "整理用量"}, config=config)
    assert result == "每亩尿素10公斤。"
    assert any(message["role"] == "tool" and "东田尿素10公斤/亩" in message["content"]
               for request in skill_session.requests for message in request["messages"])


def test_skill_with_only_reasoning_returns_no_visible_output_placeholder(skill_session):
    skill_session.responses[:] = [[_response("", "private-only")]]
    result = execute_tool("Skill", {"name": "upstream-note"}, config=skill_session.config)
    assert result == "(skill completed with no text output)"


def test_skill_interrupted_stream_keeps_visible_text_without_reasoning(skill_session):
    import httpx
    from openai import AuthenticationError

    error = AuthenticationError("fixture unauthorized", response=httpx.Response(
        401, request=httpx.Request("POST", "https://fixture.invalid")), body=None)
    skill_session.responses[:] = [[_response("已识别的片段。", "private-partial"), error]]
    result = execute_tool("Skill", {"name": "upstream-note"}, config=skill_session.config)
    assert "已识别的片段。" in result
    assert "Failed" in result
    assert "private-partial" not in result

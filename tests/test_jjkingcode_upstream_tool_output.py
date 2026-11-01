from __future__ import annotations

import json

import pytest

from jjkingcode.tools.registry import (ToolDef, clear_registry, clear_tool_cache,
                                        execute_tool, get_all_tools, register_tool)


@pytest.fixture
def output_tool():
    previous = get_all_tools()
    register_tool(ToolDef(name="UpstreamOutput", schema={"name": "UpstreamOutput",
        "input_schema": {"type": "object", "properties": {}}},
        func=lambda params, config: "开始\n" + "x" * 16000 + "\n结尾"))
    yield "UpstreamOutput"
    clear_registry()
    for tool in previous:
        register_tool(tool)
    clear_tool_cache()


@pytest.mark.parametrize("window,expected", [(None, 7000), (16000, 2000), (24000, 4000)])
def test_tool_result_obeys_session_context_window(output_tool, window, expected):
    config = {"model": "openai/gpt-4o-mini", "tool_profile": "full"}
    if window is not None:
        config["context_window"] = window
    result = execute_tool(output_tool, {}, config)
    assert len(result) == expected
    assert result.startswith("开始\n") and result.endswith("\n结尾")


def test_tool_result_uses_selected_custom_model_not_endpoint_minimum(output_tool, tmp_path, monkeypatch):
    from jjkingcode.core import providers
    from jjkingcode.core.compaction import get_context_limit

    monkeypatch.setitem(providers.PROVIDERS, "custom", dict(providers.PROVIDERS["custom"]))

    class Response:
        def read(self):
            return json.dumps({"data": [
                {"id": "Farm/large", "max_model_len": 32768},
                {"id": "Farm/small", "max_model_len": 8192},
            ]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response())
    config = {"model": "custom/Farm/large", "custom_api_key": "fixture-only-key",
              "custom_base_url": f"http://fixture.invalid/{tmp_path.name}/v1"}
    assert get_context_limit(config["model"], config) == 32768
    result = execute_tool(output_tool, {}, config)
    assert len(result) == 7000


@pytest.mark.parametrize("profile", ["standard", "full"])
def test_long_file_hint_remains_within_output_limit(output_tool, profile):
    result = execute_tool(output_tool, {"file_path": "/tmp/" + "x" * 1500},
                          {"model": "openai/gpt-4o-mini", "context_window": 16000,
                           "tool_profile": profile})
    assert len(result) == 2000
    assert result.startswith("开始\n") and result.endswith("\n结尾")

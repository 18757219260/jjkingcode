from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jjkingcode.core import providers
from jjkingcode.core.compaction import get_context_limit


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    base_url = f"http://fixture.invalid/{tmp_path.name}/v1"
    state = SimpleNamespace(models=[], error=None, calls=[], now=1000.0)
    monkeypatch.setitem(providers.PROVIDERS, "custom",
                        {**providers.PROVIDERS["custom"], "context_limit": 128000})

    class Response:
        def read(self):
            return json.dumps({"data": state.models}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout=None):
        state.calls.append(request.full_url)
        if state.error is not None:
            raise state.error
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    config = {"model": "custom/Farm/big-model", "custom_base_url": base_url,
              "custom_api_key": "fixture-only-key"}
    return SimpleNamespace(state=state, config=config, base_url=base_url)


def test_custom_context_uses_exact_model_limit_and_reuses_metadata(endpoint):
    endpoint.state.models = [
        {"id": "Farm/big-model", "max_model_len": 65536},
        {"id": "small-model", "max_model_len": 8192},
    ]
    limits = [get_context_limit(endpoint.config["model"], endpoint.config) for _ in range(3)]
    assert limits == [65536, 65536, 65536]
    assert endpoint.state.calls == [endpoint.base_url + "/models"]


@pytest.mark.parametrize("models", [
    [], [{"id": "Farm/big-model"}],
    [{"id": "Farm/big-model", "max_model_len": None}],
])
def test_custom_context_without_published_limit_does_not_refetch_each_turn(endpoint, models):
    endpoint.state.models = models
    limits = [get_context_limit(endpoint.config["model"], endpoint.config) for _ in range(3)]
    assert limits == [128000, 128000, 128000]
    assert endpoint.state.calls == [endpoint.base_url + "/models"]


def test_custom_context_failed_endpoint_has_cooldown_then_recovers(endpoint, monkeypatch):
    monkeypatch.setattr("time.monotonic", lambda: endpoint.state.now)
    endpoint.state.error = OSError("fixture temporarily unavailable")
    for _ in range(3):
        assert get_context_limit(endpoint.config["model"], endpoint.config) == 128000
    assert len(endpoint.state.calls) == 1

    endpoint.state.error = None
    endpoint.state.models = [{"id": "Farm/big-model", "max_model_len": 24576}]
    endpoint.state.now += 29
    assert get_context_limit(endpoint.config["model"], endpoint.config) == 128000
    assert len(endpoint.state.calls) == 1
    endpoint.state.now += 2
    assert get_context_limit(endpoint.config["model"], endpoint.config) == 24576
    assert len(endpoint.state.calls) == 2


def test_custom_context_remembers_missing_limits_per_endpoint(endpoint):
    assert get_context_limit(endpoint.config["model"], endpoint.config) == 128000
    endpoint.state.models = [{"id": "Farm/big-model", "max_model_len": 24576}]
    other_config = {**endpoint.config, "custom_base_url": endpoint.base_url + "/other"}
    assert get_context_limit(other_config["model"], other_config) == 24576
    assert len(endpoint.state.calls) == 2


def test_custom_context_does_not_strip_a_real_custom_prefix(endpoint):
    endpoint.state.models = [
        {"id": "custom/m", "max_model_len": 8192},
        {"id": "m", "max_model_len": 4096},
    ]
    config = {**endpoint.config, "model": "custom/m"}
    assert get_context_limit(config["model"], config) == 8192


def test_glm_connection_has_no_legacy_model_presets():
    zhipu_models = providers.PROVIDERS['zhipu']['models']
    assert 'glm-5.3' in zhipu_models
    assert {'glm-5.3-flash', 'glm-4.6v'} <= set(zhipu_models)
    assert not ({'glm-4.7', 'glm-4.7-flash', 'glm-4-plus', 'glm-4-air', 'glm-4v-plus', 'codegeex-4'} & set(zhipu_models))
    assert providers.detect_provider('zhipu/glm-5.3') == 'zhipu'
    assert get_context_limit('zhipu/glm-5.3') == 1048576
    # Explicit IDs need not be in the catalogue, but have no fabricated limits.
    assert providers.bare_model('zhipu/New/Unlisted') == 'New/Unlisted'
    assert get_context_limit('zhipu/New/Unlisted') == 32768


def test_existing_deployer_key_fallback_and_precedence_are_preserved(tmp_path, monkeypatch):
    from jjkingcode.common import config

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"config_version": 2, "zhipu_api_key": "fixture-disk-key"}))
    monkeypatch.setattr(config, "CONFIG_FILE", path)
    monkeypatch.delenv("ZHIPU_API_KEY", raising=False)
    assert providers.get_api_key("zhipu", {}) == "fixture-disk-key"
    monkeypatch.setenv("ZHIPU_API_KEY", "fixture-env-key")
    assert providers.get_api_key("zhipu", {}) == "fixture-env-key"
    assert providers.get_api_key("zhipu", {"zhipu_api_key": "fixture-session-key"}) == "fixture-session-key"


def test_snip_old_tool_results_preserves_full_recent_turns():
    from jjkingcode.core.compaction import snip_old_tool_results

    messages = [
        {"role": "user", "content": "question 1"},
        {"role": "assistant", "content": "running tools batch 1"},
        {"role": "tool", "tool_call_id": "t1", "content": "A" * 3000},
        {"role": "tool", "tool_call_id": "t2", "content": "B" * 3000},
        {"role": "assistant", "content": "running tools batch 2"},
        {"role": "tool", "tool_call_id": "t3", "content": "C" * 3000},
        {"role": "tool", "tool_call_id": "t4", "content": "D" * 3000},
        {"role": "tool", "tool_call_id": "t5", "content": "E" * 3000},
    ]

    # Preserve only the latest 1 assistant turn
    snip_old_tool_results(messages, max_chars=1000, preserve_last_n_turns=1)

    # Old turn tools (t1, t2) should be snipped
    assert "snipped" in messages[2]["content"]
    assert "snipped" in messages[3]["content"]

    # Recent turn tools (t3, t4, t5) should be completely preserved
    assert messages[5]["content"] == "C" * 3000
    assert messages[6]["content"] == "D" * 3000
    assert messages[7]["content"] == "E" * 3000


def test_snip_old_tool_results_supports_anthropic_format():
    from jjkingcode.core.compaction import snip_old_tool_results

    messages = [
        {"role": "user", "content": "question 1"},
        {"role": "assistant", "content": "calling anthropic tool 1"},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "u1", "content": "X" * 3000}
        ]},
        {"role": "assistant", "content": "calling anthropic tool 2"},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "u2", "content": "Y" * 3000}
        ]},
    ]

    snip_old_tool_results(messages, max_chars=1000, preserve_last_n_turns=1)

    # Older turn tool_result u1 should be snipped
    assert "snipped" in messages[2]["content"][0]["content"]

    # Recent turn tool_result u2 should remain intact
    assert messages[4]["content"][0]["content"] == "Y" * 3000

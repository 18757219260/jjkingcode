from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from jjkingcode.common import config
from jjkingcode.common import features
from jjkingcode.web import api, db


@pytest.fixture
def session(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(features, "sync_session_features", lambda value: None)
    value = object.__new__(api.ChatSession)
    value.config = {"model": "test-model"}
    value.session_id = "asr-config-test"
    value.user_id = 7
    value.title = "ASR settings"
    value._turn_lock = threading.RLock()
    return value


def test_dashscope_setting_is_secret_and_stays_session_only(session, monkeypatch):
    disk_writes = []
    database_writes = []
    monkeypatch.setattr(config, "save_config", lambda value: disk_writes.append(value))
    monkeypatch.setattr(db, "repo", SimpleNamespace(
        upsert_session=lambda *args, **kwargs: database_writes.append(kwargs),
        save_settings=lambda uid, sid, conf, sec: database_writes.append({"config": conf, "secrets": sec}),
    ))
    result = session.update_config({"dashscope_api_key": "test-asr-secret"})
    assert session.config["dashscope_api_key"] == "test-asr-secret"
    assert result["api_keys_configured"]["dashscope"] is True
    assert "dashscope_api_key" not in result
    assert "test-asr-secret" not in str(result)
    assert disk_writes == []
    assert len(database_writes) == 1
    assert "dashscope_api_key" not in database_writes[0]["config"]


def test_dashscope_environment_reports_only_configured_boolean(session, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-env-secret")
    result = session.get_safe_config()
    assert result["api_keys_configured"]["dashscope"] is True
    assert "test-env-secret" not in str(result)
    assert "dashscope_api_key" not in result


@pytest.mark.parametrize("value", [None, 42, [], {}])
def test_dashscope_setting_rejects_non_text_values(session, value):
    with pytest.raises(ValueError, match="DashScope"):
        session.update_config({"dashscope_api_key": value})
    assert "dashscope_api_key" not in session.config

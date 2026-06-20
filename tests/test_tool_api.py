# tests/test_tool_api.py
from unittest.mock import MagicMock, patch
from tool_api import FarmingRecordTool


@patch("tool_api.LLMExtractor")
@patch("tool_api.Database")
def test_run_in_progress(mock_db, mock_ext):
    mock_db.return_value.load_draft.return_value = None
    mock_ext.return_value.extract.return_value = {
        "extracted": {"wheat": {"area_mu": 5}}, "corrections": {}, "erased": [],
        "next_question": "品种？", "user_wants_to_stop": False
    }
    tool = FarmingRecordTool(api_key="test")
    r = tool.run("5亩小麦", "s1", "f1")
    assert r["status"] == "in_progress"


@patch("tool_api.LLMExtractor")
@patch("tool_api.Database")
def test_same_session_reuses_manager(mock_db, mock_ext):
    mock_db.return_value.load_draft.return_value = None
    mock_ext.return_value.extract.return_value = {
        "extracted": {}, "corrections": {}, "erased": [],
        "next_question": "？", "user_wants_to_stop": False
    }
    tool = FarmingRecordTool(api_key="test")
    tool.run("a", "s1", "f1")
    tool.run("b", "s1", "f1")
    assert len(tool._sessions) == 1

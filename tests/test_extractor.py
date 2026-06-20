# tests/test_extractor.py
from unittest.mock import patch, MagicMock
from extractor import LLMExtractor


def test_extract_normal():
    ext = LLMExtractor(api_key="test", model="test")
    ext.client = MagicMock()
    ext.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(
            content='{"extracted":{"wheat":{"area_mu":5.0}},"corrections":{},"erased":[],"next_question":"品种？","user_wants_to_stop":false}'
        ))]
    )
    r = ext.extract({}, "5亩小麦")
    assert r["extracted"]["wheat"]["area_mu"] == 5.0


def test_extract_erased():
    ext = LLMExtractor(api_key="test", model="test")
    ext.client = MagicMock()
    ext.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(
            content='{"extracted":{},"corrections":{},"erased":["wheat.area_mu"],"next_question":"已删除","user_wants_to_stop":false}'
        ))]
    )
    r = ext.extract({}, "面积不算了")
    assert r["erased"] == ["wheat.area_mu"]


def test_extract_error_fallback():
    ext = LLMExtractor(api_key="test", model="test")
    ext.client = MagicMock()
    ext.client.chat.completions.create.side_effect = Exception("API down")
    r = ext.extract({}, "test")
    assert r["next_question"] == "刚才信号不太好，您可以再说一遍吗？"
    assert r["user_wants_to_stop"] is False

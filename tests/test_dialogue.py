# tests/test_dialogue.py
from unittest.mock import MagicMock
from dialogue import DialogueManager, translate_loc
from state_machine import DialogueState


def _ext(ret=None):
    m = MagicMock()
    m.extract.return_value = ret or {
        "extracted": {"wheat": {"area_mu": 5.0}}, "corrections": {},
        "erased": [], "next_question": "品种？", "user_wants_to_stop": False
    }
    return m


def test_init():
    mgr = DialogueManager("s1", "f1", _ext(), None)
    assert mgr.sm.draft == {"farmer_id": "f1"}


def test_reset():
    mgr = DialogueManager("s1", "f1", _ext(), None)
    mgr.process("5亩小麦")
    r = mgr.process("reset")
    assert r["status"] == "in_progress"
    assert mgr.sm.draft == {"farmer_id": "f1"}


def test_confirm():
    mgr = DialogueManager("s1", "f1", _ext(), None)
    mgr.sm.draft = {"farmer_id": "f1", "wheat": {"area_mu": 5.0, "crop_type": "wheat"}}
    mgr.sm.transition(DialogueState.SLOT_FILLING)
    mgr.sm.transition(DialogueState.PENDING_CONFIRM)
    r = mgr.process("确认")
    assert r["status"] == "completed"


def test_erase():
    ext = _ext({"extracted": {}, "corrections": {},
        "erased": ["wheat.area_mu"], "next_question": "", "user_wants_to_stop": False})
    mgr = DialogueManager("s1", "f1", ext, None)
    mgr.sm.draft = {"farmer_id": "f1", "wheat": {"area_mu": 5.0, "crop_type": "wheat"}}
    mgr.sm.transition(DialogueState.SLOT_FILLING)
    mgr.process("面积不算了")
    assert "area_mu" not in mgr.sm.draft.get("wheat", {})


def test_retry_force_confirm():
    ext = _ext({"extracted": {}, "corrections": {},
        "erased": [], "next_question": "品种？", "user_wants_to_stop": False})
    mgr = DialogueManager("s1", "f1", ext, None)
    mgr.sm.draft = {"farmer_id": "f1", "wheat": {"area_mu": 5.0, "crop_type": "wheat"}}
    mgr.sm.transition(DialogueState.SLOT_FILLING)
    mgr.sm.increment_retry("wheat.variety")
    mgr.sm.increment_retry("wheat.variety")
    mgr.sm.increment_retry("wheat.variety")
    r = mgr.process("不知道")
    assert r["status"] == "pending_confirm"


def test_translate_loc():
    assert "小麦地块" in translate_loc(("wheat", "area_mu"))

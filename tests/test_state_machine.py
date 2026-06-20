# tests/test_state_machine.py
import pytest
from state_machine import StateMachine, DialogueState, deep_merge, erase_fields


class TestStateMachine:
    def test_init(self):
        assert StateMachine("s1").state == DialogueState.INIT
    def test_full_flow(self):
        sm = StateMachine("s1")
        sm.transition(DialogueState.SLOT_FILLING)
        sm.transition(DialogueState.PENDING_CONFIRM)
        sm.transition(DialogueState.COMPLETED)
        assert sm.state == DialogueState.COMPLETED
    def test_invalid_raises(self):
        sm = StateMachine("s1")
        with pytest.raises(ValueError): sm.transition(DialogueState.COMPLETED)
    def test_completed_can_resume(self):
        sm = StateMachine("s1")
        sm.transition(DialogueState.SLOT_FILLING)
        sm.transition(DialogueState.PENDING_CONFIRM)
        sm.transition(DialogueState.COMPLETED)
        sm.transition(DialogueState.SLOT_FILLING)
        assert sm.state == DialogueState.SLOT_FILLING
    def test_retry(self):
        sm = StateMachine("s1")
        sm.transition(DialogueState.SLOT_FILLING)
        sm.increment_retry("wheat.variety")
        sm.increment_retry("wheat.variety")
        sm.increment_retry("wheat.variety")
        assert sm.should_force_confirm()
    def test_clear_retry(self):
        sm = StateMachine("s1")
        sm.increment_retry("wheat.variety")
        sm.clear_retry("wheat.variety")
        assert not sm.should_force_confirm()
    def test_ignored_fields(self):
        sm = StateMachine("s1")
        sm.mark_ignored(["wheat.variety"])
        assert "wheat.variety" in sm.ignored_fields


class TestDeepMerge:
    def test_simple_dict(self):
        assert deep_merge({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}
    def test_nested(self):
        assert deep_merge({"a": {"x": 1}}, {"a": {"y": 2}}) == {"a": {"x": 1, "y": 2}}
    def test_list_dedup_by_date_name(self):
        base = [{"date": "2025-03-15", "fertilizer_name": "尿素", "amount_jin_per_mu": 20}]
        upd = [{"date": "2025-03-15", "fertilizer_name": "尿素", "amount_jin_per_mu": 25},
               {"date": "2025-04-01", "fertilizer_name": "复合肥", "amount_jin_per_mu": 30}]
        r = deep_merge(base, upd)
        assert len(r) == 2  # 第一条被合并覆盖，第二条新增
    def test_override(self):
        assert deep_merge({"a": 1}, {"a": 2}) == {"a": 2}


class TestEraseFields:
    def test_single(self):
        d = {"wheat": {"area_mu": 5, "variety": "济麦22"}}
        erase_fields(d, ["wheat.area_mu"])
        assert "area_mu" not in d["wheat"]
        assert "variety" in d["wheat"]
    def test_nested(self):
        d = {"wheat": {"topdressings": [{"date": "3-15"}]}}
        erase_fields(d, ["wheat.topdressings"])
        assert "topdressings" not in d["wheat"]

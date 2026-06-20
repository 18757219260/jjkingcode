# state_machine.py
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, Set, Any, List


class DialogueState(Enum):
    INIT = "init"
    SLOT_FILLING = "slot_filling"
    PENDING_CONFIRM = "pending_confirm"
    COMPLETED = "completed"


VALID_TRANSITIONS: Dict[DialogueState, Set[DialogueState]] = {
    DialogueState.INIT: {DialogueState.SLOT_FILLING},
    DialogueState.SLOT_FILLING: {DialogueState.SLOT_FILLING, DialogueState.PENDING_CONFIRM},
    DialogueState.PENDING_CONFIRM: {DialogueState.SLOT_FILLING, DialogueState.COMPLETED},
    DialogueState.COMPLETED: {DialogueState.SLOT_FILLING}
}

MAX_RETRIES = 3


@dataclass
class StateMachine:
    session_id: str
    state: DialogueState = DialogueState.INIT
    field_retries: dict = field(default_factory=dict)
    ignored_fields: set = field(default_factory=set)
    draft: dict = field(default_factory=dict)

    def transition(self, target: DialogueState):
        if target not in VALID_TRANSITIONS[self.state]:
            raise ValueError(f"非法状态流转: {self.state.value} -> {target.value}")
        self.state = target

    def increment_retry(self, f: str):
        self.field_retries[f] = self.field_retries.get(f, 0) + 1

    def clear_retry(self, f: str):
        self.field_retries.pop(f, None)

    def mark_ignored(self, fields: list):
        self.ignored_fields.update(fields)

    def should_force_confirm(self) -> bool:
        return any(v >= MAX_RETRIES for v in self.field_retries.values())


def deep_merge(base: Any, update: Any) -> Any:
    if isinstance(base, dict) and isinstance(update, dict):
        merged = base.copy()
        for k, v in update.items():
            merged[k] = deep_merge(merged.get(k), v) if k in merged else v
        return merged
    elif isinstance(base, list) and isinstance(update, list):
        if len(base) > 0 and isinstance(base[0], dict):
            base_map = {}
            for item in base:
                fp = f"{item.get('date')}|{item.get('fertilizer_name') or item.get('method')}"
                base_map[fp] = item
            for u_item in update:
                fp = f"{u_item.get('date')}|{u_item.get('fertilizer_name') or u_item.get('method')}"
                base_map[fp] = deep_merge(base_map.get(fp, {}), u_item)
            return list(base_map.values())
        else:
            return list(set(base + update))
    return update if update is not None else base


def erase_fields(draft: dict, paths: List[str]) -> dict:
    for path in paths:
        parts = path.split(".")
        curr = draft
        for i, part in enumerate(parts):
            if not isinstance(curr, dict) or part not in curr:
                break
            if i == len(parts) - 1:
                curr.pop(part, None)
            else:
                curr = curr[part]
    return draft

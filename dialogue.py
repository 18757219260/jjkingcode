# dialogue.py
import json
from typing import Optional, Dict, Any, List
from pydantic import ValidationError
from schema import FarmerSurveyRecord
from state_machine import StateMachine, DialogueState, deep_merge, erase_fields, MAX_RETRIES

CROP_KEYS = ["wheat", "rice"]
REQUIRED_FIELDS_MAP = {
    "wheat": ["area_mu", "variety", "planting_date", "seeding_rate_jin_per_mu"],
    "rice": ["area_mu", "variety", "planting_date", "seeding_rate_jin_per_mu"]
}
FIELD_NAME_CN = {
    "wheat": "小麦地块", "rice": "水稻地块", "area_mu": "面积", "variety": "品种",
    "planting_date": "播种日期", "seeding_rate_jin_per_mu": "亩播量"
}


def translate_loc(loc: tuple) -> str:
    steps = []
    for x in loc:
        if isinstance(x, str): steps.append(FIELD_NAME_CN.get(x, x))
        elif isinstance(x, int): steps.append(f"第{x + 1}次记录")
    return "的".join(steps)


class DialogueManager:
    def __init__(self, session_id: str, farmer_id: str, extractor: Any, db: Any = None):
        self.session_id = session_id
        self.farmer_id = farmer_id
        self.extractor = extractor
        self.db = db
        self.sm = StateMachine(session_id=session_id)
        if self.db:
            saved = self.db.load_draft(session_id)
            if saved:
                self.sm.draft = saved
                self.sm.state = DialogueState.SLOT_FILLING
                return
        self.sm.draft = {"farmer_id": farmer_id}

    def process(self, user_input: str) -> dict:
        cmd = user_input.strip().lower()

        if cmd in ("reset", "重新开始", "清空"):
            self.sm.draft = {"farmer_id": self.farmer_id}
            self.sm.state = DialogueState.INIT
            self.sm.field_retries.clear()
            self.sm.ignored_fields.clear()
            if self.db: self.db.save_draft(self.session_id, self.sm.draft)
            return {"reply": "已为您清空重置，请告诉我种植的作物面积或品种。", "status": "in_progress",
                    "data": self.sm.draft, "missing_fields": []}

        if self.sm.state == DialogueState.INIT:
            self.sm.transition(DialogueState.SLOT_FILLING)

        if self.sm.state == DialogueState.PENDING_CONFIRM:
            if any(w in cmd for w in ("确认", "对", "好", "可以", "没问题", "保存", "提交")):
                self.sm.transition(DialogueState.COMPLETED)
                if self.db: self.db.save_completed(self.session_id, self.sm.draft)
                return {"reply": "农事数据已为您成功录入并存档归档！后续有新情况可随时告诉我来补充。",
                        "status": "completed", "data": self.sm.draft, "missing_fields": []}
            self.sm.transition(DialogueState.SLOT_FILLING)

        return self._handle_slot_filling(user_input)

    def _calculate_missing_fields(self, draft: dict) -> List[str]:
        missing = []
        for crop in CROP_KEYS:
            crop_data = draft.get(crop)
            if crop_data and any(v for v in crop_data.values() if v not in (None, [], "", {})):
                for f in REQUIRED_FIELDS_MAP[crop]:
                    if crop_data.get(f) is None:
                        missing.append(f"{crop}.{f}")
        return missing

    def _handle_slot_filling(self, user_input: str) -> dict:
        ctx = {**self.sm.draft, "_ignored": list(self.sm.ignored_fields)}
        raw = self.extractor.extract(ctx, user_input)

        if raw.get("erased"):
            self.sm.draft = erase_fields(self.sm.draft, raw["erased"])

        val_error = self._merge_and_validate(raw)
        if val_error:
            return {"reply": f"{val_error} 请您核实重新说一下。", "status": "in_progress",
                    "data": self.sm.draft, "missing_fields": self._calculate_missing_fields(self.sm.draft)}

        missing_fields = self._calculate_missing_fields(self.sm.draft)
        if self.db: self.db.save_draft(self.session_id, self.sm.draft)

        for f in missing_fields:
            if f not in [f"{c}.{k}" for c in CROP_KEYS
                         for k in (raw.get("extracted", {}).get(c) or {}).keys()]:
                self.sm.increment_retry(f)
            else:
                self.sm.clear_retry(f)

        if self.sm.should_force_confirm():
            over_retried = [f for f, count in self.sm.field_retries.items() if count >= MAX_RETRIES]
            self.sm.mark_ignored(over_retried)
            self.sm.transition(DialogueState.PENDING_CONFIRM)
            return {"reply": self._generate_confirm_text(self.sm.draft) +
                    "\n(注意：部分信息多次采集未成功，已自动跳过并留空)",
                    "status": "pending_confirm", "data": self.sm.draft, "missing_fields": missing_fields}

        if raw.get("user_wants_to_stop") or not missing_fields:
            self.sm.transition(DialogueState.PENDING_CONFIRM)
            return {"reply": self._generate_confirm_text(self.sm.draft),
                    "status": "pending_confirm", "data": self.sm.draft, "missing_fields": missing_fields}

        active_missing = [f for f in missing_fields if f not in self.sm.ignored_fields]
        if active_missing:
            m_cn = []
            for f in active_missing[:2]:
                crop, field = f.split(".")
                m_cn.append(f"【{'小麦' if crop == 'wheat' else '水稻'}】的【{FIELD_NAME_CN.get(field, field)}】")
            return {"reply": f"好的，已经记下了。还差 {'和'.join(m_cn)} 没有登记，方便说一下吗？",
                    "status": "in_progress", "data": self.sm.draft, "missing_fields": missing_fields}

        self.sm.transition(DialogueState.PENDING_CONFIRM)
        return {"reply": self._generate_confirm_text(self.sm.draft),
                "status": "pending_confirm", "data": self.sm.draft, "missing_fields": []}

    def _merge_and_validate(self, raw: dict) -> Optional[str]:
        temp = json.loads(json.dumps(self.sm.draft, default=str))
        for crop in CROP_KEYS:
            ext = raw.get("extracted", {}).get(crop)
            if ext: temp[crop] = deep_merge(temp.get(crop, {}), ext)
            corr = raw.get("corrections", {}).get(crop)
            if corr: temp[crop] = deep_merge(temp.get(crop, {}), corr)
        try:
            FarmerSurveyRecord.model_validate(temp)
            self.sm.draft = temp
            return None
        except ValidationError as e:
            errs = []
            for err in e.errors():
                loc_name = translate_loc(err.get("loc", ()))
                msg = err.get("msg", "数据矛盾").split("Value error, ")[-1]
                errs.append(f"【{loc_name}】：{msg}")
            return "登记的数据有些矛盾：" + "；".join(errs)

    def _generate_confirm_text(self, draft: dict) -> str:
        lines = ['已经为您整理好如下记录，核对无误请回复"确认"登记提交：']
        has_any = False
        crop_names = {"wheat": "小麦", "rice": "水稻"}
        for k, name in crop_names.items():
            crop_data = draft.get(k)
            if not crop_data or not any(v for v in crop_data.values() if v not in (None, [], "", {})):
                continue
            has_any = True
            lines.append(f"\n🌾 【{name}地块】")
            field_name_map = {
                "area_mu": "种植面积 (亩)", "variety": "作物品种", "planting_date": "播种日期",
                "seeding_rate_jin_per_mu": "亩播量 (斤)", "base_seedlings_wan_per_mu": "基本苗 (万/亩)",
                "yield_jin_per_mu": "亩产量 (斤)"
            }
            for attr, attr_cn in field_name_map.items():
                val = crop_data.get(attr)
                if val is not None: lines.append(f"  - {attr_cn}: {val}")
            topdressings = crop_data.get("topdressings", [])
            if topdressings:
                lines.append("  - 追肥明细:")
                for idx, td in enumerate(topdressings, 1):
                    lines.append(f"    [{idx}] 日期: {td.get('date', '未记')}, 名称: {td.get('fertilizer_name')}, "
                                 f"亩用量: {td.get('amount_jin_per_mu')}斤, 生育期: {td.get('growth_stage')}")
        if not has_any: return "当前暂未收集到有效的地块种植及施肥信息。"
        return "\n".join(lines)

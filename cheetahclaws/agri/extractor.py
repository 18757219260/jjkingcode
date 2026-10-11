"""Strict JSON extraction through the host's configured provider stream."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_SYSTEM = """你是农事记录结构化提取器。只根据输入中明确表达的事实输出一个 JSON 对象，不要补猜缺失值；不完整日期保留在 fields 的 raw/state/precision/source 中，不要补年份。未知、未记录、明确未实施分开。小麦未说明冬麦/春麦时 crop_type 写 wheat，等待追问。斤到千克按0.5；总量除亩数需面积明确；肥料产品量与 N-P2O5-K2O 养分量分开。输出形状：{\"record\":{...},\"events\":[],\"fields\":{},\"sources\":[]}。仅输出 JSON，不调用工具。"""


def _skill_guidance() -> str:
    root = Path(__file__).resolve().parents[2]
    paths = (
        root / "agri_skills_once" / "SKILL.md",
        root / "agri_skills_progressive" / "SKILL.md",
        root / "agri_skills_once" / "field_mapping.md",
        root / "agri_skills_once" / "terminology_guide.md",
    )
    sections = []
    for path in paths:
        try:
            # Bound prompt size and never load datasets, config, or skill outputs.
            content = path.read_text(encoding="utf-8")[:7000]
        except OSError:
            continue
        sections.append(f"\n--- Existing domain guidance: {path.name} ---\n{content}")
    overrides = """\n网页流程高优先级约束：这里只返回 JSON 草稿，不保存正式记录，不执行 SKILL 中提到的脚本、Bash、GIS、天气、品种库或其他工具（工具列表为空）。不补当前年份，不将冬小麦自动跨年修复；小麦亚类未明确时保留 crop_type=wheat 并追问。产品总量与每亩量、销售单价与亩收入不可混用；不可从未给定单位推算；原文与来源不得丢失。"""
    return "\n参考既有 Once/Progressive 技能、字段映射和术语表：\n" + "\n".join(sections) + overrides


class AgriExtractor:
    def extract(self, text: str, *, model: str | None = None,
                config: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("没有可提取的农事文本")
        direct = self._parse_json(text)
        if direct is not None:
            return self._validate_shape(direct)
        if not model:
            raise ValueError("自然语言提取需要配置当前会话模型；结构化 JSON 可离线校验保存")
        from cheetahclaws.providers import AssistantTurn, TextChunk, stream

        chunks: list[str] = []
        system_prompt = _SYSTEM + _skill_guidance()
        for event in stream(model, system_prompt, [{"role": "user", "content": text}], [], config or {}):
            if isinstance(event, AssistantTurn):
                if event.tool_calls:
                    raise ValueError("农事提取模型请求了工具；本流程不允许执行工具调用")
                if event.text:
                    chunks.append(event.text)
            elif isinstance(event, TextChunk):
                chunks.append(event.text)
            elif isinstance(getattr(event, "text", None), str):
                chunks.append(event.text)
        result = self._parse_json("".join(chunks))
        if result is None:
            raise ValueError("模型未返回合法 JSON 对象")
        return self._validate_shape(result)

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any] | None:
        candidate = text.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", candidate, re.IGNORECASE | re.DOTALL)
        if fenced:
            candidate = fenced.group(1)
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _validate_shape(data: dict[str, Any]) -> dict[str, Any]:
        if "record" in data and not isinstance(data["record"], dict):
            raise ValueError("提取结果中的 record 必须是 JSON 对象")
        if "events" in data and not isinstance(data["events"], list):
            raise ValueError("提取结果中的 events 必须是数组")
        return data

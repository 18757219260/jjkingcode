# extractor.py
import json
from typing import Optional
from openai import OpenAI

SYSTEM_RULES = """您是精确的农事数据提取系统。负责将农户口语描述抽取为匹配结构。

## 提取规范：
1. `extracted`: 仅包含农户本次明确说出的全新动作信息。
2. `corrections`: 用于记录农户修正之前说错了的信息。
3. `erased`: 如果农户说"之前说的不算数/删掉吧"，提取需物理删除的字段路径（如 ["wheat.area_mu"]）。
4. 追问时，每次聚合 1-2 个缺失的必填核心字段。

## 严格 JSON 输出格式：
{
  "extracted": {"wheat": null, "rice": null},
  "corrections": {"wheat": null, "rice": null},
  "erased": [],
  "next_question": "追问口语...",
  "user_wants_to_stop": false
}
"""


class LLMExtractor:
    def __init__(self, api_key: str, model="deepseek-chat", base_url: Optional[str] = None):
        self.client = OpenAI(api_key=api_key, base_url=base_url) if base_url else OpenAI(api_key=api_key)
        self.model = model

    def extract(self, current_state: dict, user_input: str) -> dict:
        prompt = f"## 已记录状态\n{json.dumps(current_state, ensure_ascii=False)}\n\n## 农户陈述\n{user_input}"
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                temperature=0.0,
                messages=[
                    {"role": "system", "content": SYSTEM_RULES},
                    {"role": "user", "content": prompt}
                ],
                response_format={"type": "json_object"}
            )
            return json.loads(resp.choices[0].message.content)
        except Exception:
            return {
                "extracted": {}, "corrections": {}, "erased": [],
                "next_question": "刚才信号不太好，您可以再说一遍吗？",
                "user_wants_to_stop": False
            }

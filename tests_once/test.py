import argparse
# -*- coding: utf-8 -*-
import anthropic
import dotenv
import os
import json
import subprocess
import datetime as dt
from pathlib import Path
import yaml
from tests_once.case import CASES

dotenv.load_dotenv()

# ---- 路径与常量（不依赖 cwd，统一锚定到仓库根目录）----
REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "agri_skills_once"
RESULTS_DIR = REPO_ROOT / "tests_once"/"results"
OUTPUTS_DIR = SKILLS_DIR / "skill_outputs"
WEATHER_DIR = SKILLS_DIR / "skill_outputs" / "weather"

MODEL = "MiniMax-M3"
# 确保国内接口直连，防止本地未开启的代理(如127.0.0.1:7890)导致 Connection Refused
os.environ["NO_PROXY"] = os.environ.get("NO_PROXY", "") + ",api.minimaxi.com"
os.environ["no_proxy"] = os.environ.get("no_proxy", "") + ",api.minimaxi.com"

client = anthropic.Anthropic(
    api_key=os.getenv("ANTHROPIC_API_KEY"),
    base_url="https://api.minimaxi.com/anthropic",
)

MAX_SKILL_TURNS = 1  # 每段口述内 skill↔农户 最大往返轮数（追问轮数上限）
MAX_TOOL_STEPS = 15   # 单轮 skill 内部最大工具调用次数


def load_skill_head() -> tuple:
    skill_path = SKILLS_DIR / "SKILL.md"
    with open(skill_path, encoding="utf-8") as f:
        content = f.read()
        parts = content.split('---', 2)
        meta = yaml.safe_load(parts[1])
        description = parts[2].strip()
        return meta, description


SKILL_meta, SKILL_description = load_skill_head()

SYSTEM_AGENT = f"""你是一个处理口语化信息的 agent。下面是你必须严格遵循的农事结构化 skill 介绍：
{SKILL_meta}
{SKILL_description}
"""

# 农户模拟器：扮演真实农户，回答 skill 的追问
SYSTEM_FARMER = """你扮演一位真实农户，正在用微信语音和农业记录员对话。必须严格遵守：
- 你只掌握【原始口述】和【额外已知事实】，除此之外你什么都不知道。
- 像真人一样说话：简短、口语化、有生活气。不知道的事说人话（"这个没留意""记不清了""具体数字我也说不准"），不要每次都机械背诵固定句式。
- 记录员问什么答什么；选择性主动补充对方没问到的信息，纠正记录员。
- 记录员说"确认无误吗"或请你确认 → 回答"确认无误，保存吧"。
- 记录员只是告知结果、没有提问 → 答"好"或"行"，一句话即可，不要复述你之前的口述。

【你的原始口述（按时间顺序多段）】: {input_agri}
【额外已知事实（空 {{}} 表示没有额外信息）】: {extra_facts}"""

# 评测专家：按关键信息点覆盖评估（保护 LLM 合理创造力，不做死板字段比对）
SYSTEM_EVAL = """你是一个农业数据结构化评测专家。
【信息源（农户原始口述多段 + 对话中农户的补充发言）】: {input_agri}
【关键信息点清单 (Key Facts)】: {expected_json}
【待评测 Skill 提取结果 (Actual，最后一次保存的文件)】: {actual_json}
评估：Actual 是否覆盖了关键信息点清单中的每一条信息——信息没有丢失即得分。
评分规则（保护 LLM 合理创造力，不做死板字段比对）：
1. 信息覆盖：每条 key fact 的信息在 Actual 是给你参考的，不是完全要对照的，如果有一些单位换算（如斤与公斤）、字段分类归属不同（例如放进 notes 或 scouting），请运用自己的农业常识合理分析，不扣分。
2. 幻觉扣分：Actual 中出现与信息源矛盾或完全凭空捏造的事实（数值/日期/品种/药剂名等硬事实）才扣分。
3. 创造力不扣分：合理的概括、合并、同义改写、信息放进 notes、字段归类不同，都不扣分。
4. 加分：信息源里农户对话中补充确认过的信息被正确提取。
请直接输出 JSON 格式：
{{
  "is_equivalent": true或false,
  "score": 0到100的分数,
  "missing_facts": ["未覆盖的信息点1", "..."],
  "hallucinations": ["捏造/矛盾的事实1", "..."],
  "reason": "简要扣分原因"
}}"""

# ============ 2. 工具定义与处理 ============
TOOLS = [
    {"name": "bash", "description": "Run a shell command.",
     "input_schema": {"type": "object",
                      "properties": {"command": {"type": "string"}},
                      "required": ["command"]}},
    {"name": "read_file", "description": "Read file contents.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "limit": {"type": "integer"},
                                     "offset": {"type": "integer"}},
                      "required": ["path"]}},
    {"name": "write_file", "description": "Write content to a file.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "content": {"type": "string"}},
                      "required": ["path", "content"]}},
    {"name": "edit_file", "description": "Replace exact text in a file once.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "old_text": {"type": "string"},
                                     "new_text": {"type": "string"}},
                      "required": ["path", "old_text", "new_text"]}},
    {"name": "glob", "description": "Find files matching a glob pattern.",
     "input_schema": {"type": "object",
                      "properties": {"pattern": {"type": "string"}},
                      "required": ["pattern"]}},
]


def run_bash(command: str, cwd: Path = None, run_in_background: bool = False) -> str:
    try:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SKILLS_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        r = subprocess.run(command, shell=True, cwd=cwd or REPO_ROOT,
                           capture_output=True, text=True, timeout=120, env=env)
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"


def run_read(path: str, limit: int | None = None,
             offset: int = 0, cwd: Path = None) -> str:
    try:
        base = cwd or REPO_ROOT
        file_path = (base / path).resolve()
        lines = file_path.read_text(encoding="utf-8").splitlines()
        offset = max(int(offset or 0), 0)
        limit = int(limit) if limit is not None else None
        lines = lines[offset:]
        if limit is not None and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"


def run_write(path: str, content: str, cwd: Path = None) -> str:
    try:
        base = cwd or REPO_ROOT
        fp = (base / path).resolve()
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def run_edit(path: str, old_text: str, new_text: str,
             cwd: Path = None) -> str:
    try:
        base = cwd or REPO_ROOT
        fp = (base / path).resolve()
        text = fp.read_text(encoding="utf-8")
        if old_text not in text:
            return f"Error: text not found in {path}"
        fp.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"


def run_glob(pattern: str, cwd: Path = None) -> str:
    import glob as g
    try:
        base = cwd or REPO_ROOT
        results = []
        for match in g.glob(pattern, root_dir=base):
            if (base / match).resolve().is_relative_to(base):
                results.append(match)
        return "\n".join(results) if results else "(no matches)"
    except Exception as e:
        return f"Error: {e}"


TOOL_HANDLERS = {
    "bash": run_bash, "read_file": run_read, "write_file": run_write,
    "edit_file": run_edit, "glob": run_glob,
}


def execute_tools(resp) -> list:
    """执行一次响应里的所有 tool_use，返回 tool_result 消息内容。"""
    results = []
    for block in resp.content:
        if block.type == "tool_use":
            handler = TOOL_HANDLERS.get(block.name)
            if handler is None:
                output = f"Unknown tool: {block.name}"
            else:
                try:
                    output = handler(**block.input)
                except Exception as e:
                    output = f"Error: {e}"
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
    return results


def assistant_content(resp) -> list:
    """只保留可回传的 text/tool_use 块（剔除 thinking 等），转成纯 dict。"""
    keep = []
    for b in resp.content:
        if b.type == "text":
            keep.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            keep.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return keep


def _text_of(resp) -> str:
    return "".join(b.text for b in resp.content if b.type == "text").strip()


# ============ 3. 大 case：steps 结构与信息点铺平 ============

def flatten_expected(exp: dict) -> list[str]:
    """把结构化 expected JSON 自动铺平为信息点列表（支持 AgriculturalRecord 嵌套结构）。"""
    facts: list[str] = []

    # 1. basic_info
    bi = exp.get("basic_info", {})
    if bi.get("crop_type") or exp.get("crop_type"):
        facts.append(f"作物类型：{bi.get('crop_type') or exp.get('crop_type')}")
    if bi.get("management_zone"):
        facts.append(f"管理分区/田块名：{bi['management_zone']}")
    if bi.get("variety_name") or exp.get("variety"):
        facts.append(f"品种：{bi.get('variety_name') or exp.get('variety')}")
    if bi.get("field_location") or exp.get("field_location"):
        facts.append(f"地块位置：{bi.get('field_location') or exp.get('field_location')}")
    if bi.get("area_mu") is not None or exp.get("area_mu") is not None:
        val = bi.get("area_mu", exp.get("area_mu"))
        facts.append(f"面积：{val}亩")
    if bi.get("crop_year"):
        facts.append(f"年份：{bi['crop_year']}")

    # 2. tillage_info
    ti = exp.get("tillage_info", {})
    if ti.get("previous_crop") or exp.get("previous_crop"):
        facts.append(f"前茬作物：{ti.get('previous_crop') or exp.get('previous_crop')}")
    if ti.get("straw_management"):
        facts.append(f"秸秆处理：{ti['straw_management']}")
    if ti.get("tillage_method"):
        facts.append(f"耕作方式：{ti['tillage_method']}")
    if ti.get("tillage_methods") or exp.get("tillage_methods"):
        methods = ti.get("tillage_methods") or exp.get("tillage_methods")
        facts.append(f"耕作工序：{'、'.join(methods)}")
    if ti.get("tillage_depth_cm"):
        facts.append(f"耕深：{ti['tillage_depth_cm']}cm")
    for key, label in [
        ("field_soaking_date", "泡田日期"), ("tillage_date", "耕地日期"),
        ("puddling_date", "打浆日期"), ("land_leveling_date", "平地日期"),
    ]:
        if ti.get(key):
            facts.append(f"{label}：{ti[key]}")

    # 3. sowing_info
    si = exp.get("sowing_info", {})
    if si.get("planting_method"):
        facts.append(f"种植方式：{si['planting_method']}")
    for key, label in [
        ("sowing_date", "播种/落谷日期"), ("seedling_date", "育秧日期"),
        ("transplanting_date", "移栽日期"),
    ]:
        v = si.get(key) or exp.get(key)
        if v:
            facts.append(f"{label}：{v}")
    if si.get("seed_rate_kg_per_mu") is not None:
        facts.append(f"播种量：{si['seed_rate_kg_per_mu']}kg/亩")
    if si.get("sowing_depth_cm") is not None:
        facts.append(f"播深：{si['sowing_depth_cm']}cm")
    if si.get("plants_per_hill") is not None:
        facts.append(f"每穴株数：{si['plants_per_hill']}株")
    if si.get("base_seedlings_wan_per_mu") is not None:
        facts.append(f"基本苗：{si['base_seedlings_wan_per_mu']}万株/亩")

    # 4. fertilization_records
    for i, r in enumerate(exp.get("fertilization_records", []), 1):
        parts = []
        if r.get("period"): parts.append(r["period"])
        if r.get("date"): parts.append(r["date"])
        if r.get("fertilizer_type"): parts.append(r["fertilizer_type"])
        if r.get("amount_kg_per_mu") is not None: parts.append(f"{r['amount_kg_per_mu']}kg/亩")
        if r.get("application_method"): parts.append(r["application_method"])
        if r.get("notes"): parts.append(r["notes"])
        facts.append(f"第{i}次施肥：{'，'.join(parts)}")

    # 5. irrigation_records
    for i, r in enumerate(exp.get("irrigation_records", []), 1):
        parts = []
        if r.get("date"): parts.append(r["date"])
        if r.get("operation_type"): parts.append(r["operation_type"])
        if r.get("water_depth"): parts.append(r["water_depth"])
        if r.get("amount_mm") is not None: parts.append(f"{r['amount_mm']}mm")
        if r.get("method"): parts.append(r["method"])
        facts.append(f"第{i}次灌排：{'，'.join(parts)}")

    # 6. plant_protection_records
    for i, r in enumerate(exp.get("plant_protection_records", []), 1):
        parts = []
        if r.get("date"): parts.append(r["date"])
        if r.get("target"): parts.append(f"防{r['target']}")
        if r.get("pesticide_name"): parts.append(r["pesticide_name"])
        if r.get("dosage"): parts.append(r["dosage"])
        if r.get("dosage_kg_per_mu") is not None: parts.append(f"{r['dosage_kg_per_mu']}kg/亩")
        if r.get("application_method"): parts.append(r["application_method"])
        facts.append(f"第{i}次植保：{'，'.join(parts)}")

    # 7. scouting_and_phenology
    sp = exp.get("scouting_and_phenology", {})
    for key, label in [
        ("emergence_date", "出苗期"), ("tillering_date", "分蘖期"),
        ("overwintering_date", "越冬期"), ("greening_date", "返青期"),
        ("jointing_date", "拔节期"), ("booting_date", "孕穗期"),
        ("heading_date", "抽穗期"), ("flowering_date", "开花期"),
        ("filling_date", "灌浆期"), ("maturity_stage", "成熟期"),
    ]:
        v = sp.get(key) or exp.get(key)
        if v:
            facts.append(f"{label}：{v}")

    # 8. harvest_info
    hi = exp.get("harvest_info", {})
    if hi.get("harvest_date") or exp.get("harvest_date"):
        facts.append(f"收获日期：{hi.get('harvest_date') or exp.get('harvest_date')}")
    if hi.get("yield_kg_per_mu") is not None:
        facts.append(f"实收产量：{hi['yield_kg_per_mu']}kg/亩")
    if hi.get("moisture_content_pct") is not None:
        facts.append(f"含水量：{hi['moisture_content_pct']}%")

    # 9. cost_and_economics
    ce = exp.get("cost_and_economics", {})
    for key, label in [
        ("seed_cost_per_mu", "种子成本"), ("fertilizer_cost_per_mu", "肥料成本"),
        ("pesticide_cost_per_mu", "农药成本"), ("irrigation_cost_per_mu", "灌溉成本"),
        ("machinery_cost_per_mu", "机械成本"), ("land_rent_per_mu", "土地租金"),
        ("selling_price_per_mu", "售卖价格"),
    ]:
        v = ce.get(key) or exp.get(key)
        if v is not None:
            facts.append(f"{label}：{v}元/亩")

    # 10. notes
    for n in exp.get("notes", []):
        facts.append(f"备注：{n}")

    return facts


def normalize_case(case: dict) -> dict:
    """兼容多段步骤格式：{'steps': [{'input','expected'}...]}。"""
    if "steps" in case:
        steps = case["steps"]
    else:
        steps = [{"input": case["input"], "expected": case.get("expected", {})}]
    facts: list[str] = []
    for i, s in enumerate(steps, 1):
        if "key_facts" in s:
            facts += [f"（第{i}段）{f}" for f in s["key_facts"]]
        else:
            facts += [f"（第{i}段）{f}" for f in flatten_expected(s.get("expected", {}))]
    return {
        "id": case.get("id", "unnamed"),
        "steps": steps,
        "facts": facts,
        "input": "\n".join(f"（第{i}段）{s['input']}" for i, s in enumerate(steps, 1)),
    }


# ============ 4. 核心执行与评估循环 ============
def tail_lines(text: str, n: int = 100) -> str:
    """控制台只显示尾部，避免长表格刷屏；完整内容存文件。"""
    lines = text.splitlines()
    if len(lines) <= n:
        return text
    return f"...（前面省略 {len(lines) - n} 行）...\n" + "\n".join(lines[-n:])


def scan_outputs() -> dict[Path, float]:
    """扫描所有可能的 skill_outputs 目录（包含 skills 内部、仓库根目录及 home 目录）及其子目录下所有 json 的 mtime。"""
    out: dict[Path, float] = {}
    scan_dirs = [
        OUTPUTS_DIR,
        WEATHER_DIR,
        REPO_ROOT / "skill_outputs",
        REPO_ROOT / "skill_outputs" / "weather",
        Path.home() / "skill_outputs",
        Path.home() / "skill_outputs" / "weather",
    ]
    for d in scan_dirs:
        if d.exists():
            for p in d.glob("*.json"):
                out[p.resolve()] = p.stat().st_mtime
    return out


def extract_json(text: str):
    """从评测文本里抠出 JSON（容忍 ```json 围栏 / 前后缀）。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    s, e = t.find("{"), t.rfind("}")
    if s != -1 and e != -1 and e > s:
        try:
            return json.loads(t[s:e + 1])
        except json.JSONDecodeError:
            return None
    return None


def run_agent_turn(messages):
    """让 skill agent 跑一轮（内部可多次工具调用）。返回 (最终文本, 工具日志)。"""
    tool_logs = []
    for _ in range(MAX_TOOL_STEPS):
        resp = client.messages.create(
            model=MODEL, max_tokens=10000,
            tools=TOOLS, system=SYSTEM_AGENT, messages=messages,
        )
        messages.append({"role": "assistant", "content": assistant_content(resp)})
        if resp.stop_reason == "tool_use":
            results = execute_tools(resp)
            for blk, out in zip([b for b in resp.content if b.type == "tool_use"], results):
                tool_logs.append(f"【工具调用】{blk.name}({json.dumps(blk.input, ensure_ascii=False)[:120]}) → {str(out)[:80]}")
            messages.append({"role": "user", "content": results})
            continue
        return _text_of(resp), tool_logs  # end_turn：skill 说完了
    return None, tool_logs


def ask_farmer(skill_text: str, input_agri: str, expected: dict, history: list) -> str:
    """农户模拟器：带对话历史回答 skill 的追问。"""
    messages = list(history) + [{"role": "user", "content": [{"type": "text", "text": skill_text}]}]
    resp = client.messages.create(
        model=MODEL, max_tokens=2000,
        system=SYSTEM_FARMER.format(
            input_agri=input_agri,
            extra_facts=json.dumps(expected, ensure_ascii=False) if expected else "{}",
        ),
        messages=messages,
    )
    text = _text_of(resp)
    history.append({"role": "user", "content": [{"type": "text", "text": skill_text}]})
    history.append({"role": "assistant", "content": [{"type": "text", "text": text}]})
    return text


def cleanup_after_case(case_start: float) -> None:
    """删除本 case 运行期间新产生的 skill_outputs 文件、根目录临时脚本与 tmp.json。"""
    # 清理 outputs
    for p, m in scan_outputs().items():
        if m > case_start:
            try:
                p.unlink()
            except Exception:
                pass

    # 清理根目录由 LLM 临时生成的 process_*.py, run_*.py, merge_*.py, tmp.json 等
    PROTECTED_FILES = {
        "schema.py", "pyproject.toml", "uv.lock", ".env", ".gitignore",
        "config.json", "七星农场慧耕耘大模型训练小麦水稻施肥及产量表.pdf",
        "结构化数据标准_参考.md", "README.md"
    }
    for p in REPO_ROOT.glob("*"):
        if p.is_file() and p.name not in PROTECTED_FILES:
            try:
                if p.stat().st_mtime > case_start:
                    p.unlink()
            except Exception:
                pass


def run_case(steps: list) -> tuple[dict, Path | None, list[str], list[str]]:
    """跑完一个大 case 的全部段，返回 (actual, 保存路径, 完整对话记录, 农户补充发言列表)。"""
    baseline = scan_outputs()
    messages: list = []
    transcript: list[str] = []
    farmer_history: list = []
    farmer_known: list[str] = []
    farmer_replies: list[str] = []
    actual = None
    saved_path = None

    for si, step in enumerate(steps):
        transcript.append(f"\n======== 第 {si+1}/{len(steps)} 段口述 ========")
        farmer_known.append(step["input"])
        user_text = step["input"]
        messages.append({"role": "user", "content": [{"type": "text", "text": user_text}]})
        transcript.append(f"[农户口述] {step['input']}")
        print(f"  🧑‍🌾 第{si+1}段口述: {step['input'][:60]}…")

        saved_this_seg = False
        for turn in range(1, MAX_SKILL_TURNS + 1):
            skill_text, tool_logs = run_agent_turn(messages)
            if skill_text is None:
                transcript.append(f"\n[第{si+1}段·第 {turn} 轮] ⚠️ 单轮工具调用超限")
                print("  ⚠️ 单轮工具调用超限")
                break

            for tl in tool_logs:
                transcript.append(f"[第{si+1}段·第 {turn} 轮·工具] {tl}")
                print(f"    {tl}")
            transcript.append(f"\n[第{si+1}段·第 {turn} 轮·Skill]\n{skill_text}\n")
            print(f"  🤖 Skill: {tail_lines(skill_text)}")

            # 完成信号：任一 skill_outputs 目录出现新写入的 json
            new_files = [(p, m) for p, m in scan_outputs().items()
                         if p not in baseline or m > baseline.get(p, 0)]
            if new_files:
                saved_path = max(new_files, key=lambda x: x[1])[0]
                try:
                    actual = json.loads(saved_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as e:
                    actual = {"_parse_error": str(e)}
                baseline = scan_outputs()  # 更新基线：下一段以当前为新基线
                transcript.append(f"\n[保存] {saved_path.relative_to(REPO_ROOT)}\n")
                print(f"  ✅ 已保存: {saved_path.relative_to(REPO_ROOT)}")
                saved_this_seg = True
                break

            farmer_context = "；\n".join(
                f"（你在第{j+1}段说过）{t}" for j, t in enumerate(farmer_known))
            farmer_reply = ask_farmer(skill_text, farmer_context, step["expected"], farmer_history)
            if farmer_reply:
                farmer_replies.append(farmer_reply)
            transcript.append(f"\n[第{si+1}段·第 {turn} 轮·农户]\n{farmer_reply}\n")
            print(f"  👨‍🌾 农户: {farmer_reply}")
            messages.append({"role": "user", "content": [{"type": "text", "text": farmer_reply}]})

        if not saved_this_seg:
            transcript.append(f"\n[第{si+1}段] ⚠️ 未检测到保存文件\n")

    if actual is None:
        actual = {}
        transcript.append("\n[结果] 未检测到任何保存文件\n")
    return actual, saved_path, transcript, farmer_replies


def evaluate(input_agri: str, facts: list[str], actual: dict, farmer_replies: list[str]) -> str:
    info_source = input_agri
    if farmer_replies:
        info_source += "\n\n[农户在对话中的补充发言]\n" + "\n".join(farmer_replies)
    resp = client.messages.create(
        model=MODEL, max_tokens=2000,
        system=SYSTEM_EVAL.format(
            input_agri=info_source,
            expected_json=json.dumps(facts, ensure_ascii=False, indent=2),
            actual_json=json.dumps(actual, ensure_ascii=False),
        ),
        messages=[{"role": "user", "content": [{"type": "text", "text": "请评测"}]}],
    )
    return _text_of(resp)


def run():
    parser = argparse.ArgumentParser(description="Run agri skills test suite with breakpoint resumption")
    parser.add_argument("--start", "-s", type=int, default=None, help="Start from case index (1-based, e.g. 64)")
    parser.add_argument("--case", "-c", type=int, default=None, help="Run a single case by index (e.g. 64)")
    parser.add_argument("--force", "-f", action="store_true", help="Force re-running already completed cases")
    parser.add_argument("case_num", nargs="?", type=int, default=None, help="Optional case number or start index")
    
    args = parser.parse_args()
    
    start_idx = args.start or (args.case_num if args.case_num is not None else int(os.getenv("START_CASE", "1")))
    single_case = args.case
    force = args.force

    print(f"🚀 开始测试（共 {len(CASES)} 个测试用例，起始索引: {start_idx}）...")

    for idx, case in enumerate(CASES, 1):
        if single_case is not None and idx != single_case:
            continue
        if idx < start_idx:
            continue

        sc = normalize_case(case)
        case_id = f"case_{idx:03d}"
        folder = RESULTS_DIR / case_id

        # 自动断点续跑：如果未指定 --force 且当前 case 已经有评估结果，直接跳过
        if not force and ((folder / "evaluation.json").exists() or (folder / "evaluation.txt").exists()):
            print(f"⏭️  【{case_id}】{sc['id']} 已有评测结果，自动跳过 (使用 --force 可重新运行)")
            continue

        case_start = dt.datetime.now().timestamp()
        print("=" * 70)
        print(f"【{case_id}】{sc['id']}（{len(sc['steps'])} 段时序口述）")

        actual, _, transcript, farmer_replies = run_case(sc["steps"])

        eval_text = evaluate(sc["input"], sc["facts"], actual, farmer_replies)
        print("\n  评测结果:")
        print("  " + eval_text.replace("\n", "\n  "))

        folder.mkdir(parents=True, exist_ok=True)
        (folder / "input.txt").write_text(sc["input"], encoding="utf-8")
        (folder / "expected.json").write_text(json.dumps(sc["facts"], ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "actual.json").write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "dialogue.txt").write_text("\n".join(transcript), encoding="utf-8")
        eval_json = extract_json(eval_text)
        if eval_json is not None:
            (folder / "evaluation.json").write_text(json.dumps(eval_json, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            (folder / "evaluation.txt").write_text(eval_text, encoding="utf-8")
        print(f"  📁 已落盘: {folder.relative_to(REPO_ROOT)}")

        # 清理本次运行产生的临时脚本与 skill_outputs
        cleanup_after_case(case_start)


if __name__ == "__main__":
    run()

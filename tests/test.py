import anthropic
import dotenv
import os
import json
import subprocess
import datetime as dt
from pathlib import Path
from case import CASES
dotenv.load_dotenv()

# ---- 路径与常量（不依赖 cwd，统一锚定到仓库根目录）----
REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "agri_skills"
OUTPUTS_DIR = SKILLS_DIR / "skill_outputs"
ROOT_OUTPUTS_DIR = REPO_ROOT / "skill_outputs"
RESULTS_DIR = REPO_ROOT / "eval_results"

MODEL = "MiniMax-M3"
client = anthropic.Anthropic(
    api_key=os.getenv("ANTHROPIC_API_KEY"),
    base_url="https://api.minimaxi.com/anthropic",
)

TODAY = dt.date.today()
TODAY_CN = f"{TODAY.year}年{TODAY.month}月{TODAY.day}日"

MAX_SKILL_TURNS = 20   # 每段口述内 skill↔农户 最大往返轮数（追问轮数上限）
MAX_TOOL_STEPS = 10    # 单轮 skill 内部最大工具调用次数


# ============ 1. 把 skill 内容真正注入到系统提示 ============
def build_skill_prompt() -> str:
    parts = []
    for fname in ["SKILL.md", "field_mapping.md", "terminology_guide.md", "schema.py"]:
        fp = SKILLS_DIR / fname
        if fp.exists():
            parts.append(f"===== {fname} =====\n" + fp.read_text())
    return "\n\n".join(parts)


SKILL_PROMPT = build_skill_prompt()

SYSTEM_AGENT = f"""你是一个处理口语化信息的 agent。下面是你必须严格遵循的农事结构化 skill 内容：

{SKILL_PROMPT}

环境信息：当前系统日期为 {TODAY_CN}。农户说"今天/昨天/前天"等相对日期时按此换算；口述中没有年份的日期默认补当前年（越冬期等秋冬季日期按生育期常识回退一年）。
"""

# 农户模拟器：扮演真实农户，回答 skill 的追问
SYSTEM_FARMER = """你扮演一位真实农户，正在用微信语音和农业记录员对话。必须严格遵守：
- 你只掌握【原始口述】和【额外已知事实】，除此之外你什么都不知道。
- 像真人一样说话：简短、口语化、有生活气。不知道的事说人话（"这个没留意""记不清了""具体数字我也说不准"），
  不要每次都机械背诵固定句式，更不要连珠炮式罗列"不知道/不记得/没测过/就这些"。
- 记录员问什么答什么；不主动补充对方没问到的信息；不纠正记录员。
- 记录员说"确认无误吗"或请你确认 → 回答"确认无误，保存吧"。
- 记录员只是告知结果、没有提问 → 答"好"或"行"，一句话即可，不要复述你之前的口述。

【你的原始口述（按时间顺序多段）】: {input_agri}
【额外已知事实（空 {{}} 表示没有额外信息）】: {extra_facts}"""

# 评测专家：对照 ground truth 评估提取结果（从宽）
SYSTEM_EVAL = """你是一个农业数据结构化评测专家。
【农户口语原话（多段，按时间顺序）】: {input_agri}
【标准答案 (Ground Truth，各段按作物合并后的记录)】: {expected_json}
【待评测 Skill 提取结果 (Actual，最后一次保存的文件)】: {actual_json}
请评估【实际提取结果】是否准确还原了【农户口语原话】中的农业事实，并对照【标准答案】。
评分规则（从宽）：
1. 事实正确性 (Fact Correctness): 提取的字段数值/名称与原话一致（无中生有/提取错误扣分）。
2. 完整性 (Completeness): 原话中明确提到的信息应提取到；原话没提、仅存在于标准答案中的推断值（如由"浅水层3公分"推断的水量）不计扣分。
3. 容错性: 同义表达（"尿素"与"尿素肥"、"孕穗期"与"保花期"、"三环唑加戊唑醇"与"三环唑+戊唑醇"）、日期格式差异、字段顺序、空字段省略、多段对话的追加顺序均不扣分。
4. 信息归类弹性: 农户的状态描述（苗情、水层管理等）归入 notes 或专门字段均可，只要信息没有丢失。
若标准答案为空 {{}}，则只按【农户口语原话】评估。
请直接输出 JSON 格式：
{{
  "is_equivalent": true或false,
  "score": 0到100的分数,
  "mismatched_fields": ["错误字段1", "缺失字段2"],
  "reason": "简要扣分原因"
}}"""

# ============ 2. 工具定义与处理 ============
TOOLS = [
    {"name": "bash", "description": "Run a shell command.",
     "input_schema": {"type": "object",
                      "properties": {"command": {"type": "string"},
                                     "run_in_background": {"type": "boolean"}},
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
    _ = run_in_background  # 评测环境同步执行，忽略后台标记
    try:
        # 把 agri_skills 加入 PYTHONPATH，让 bash 里 `from schema import ...` 生效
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
        lines = file_path.read_text().splitlines()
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
        fp.write_text(content)
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def run_edit(path: str, old_text: str, new_text: str,
             cwd: Path = None) -> str:
    try:
        base = cwd or REPO_ROOT
        fp = (base / path).resolve()
        text = fp.read_text()
        if old_text not in text:
            return f"Error: text not found in {path}"
        fp.write_text(text.replace(old_text, new_text, 1))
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


# ============ 3. 大 case：steps 结构与合并 ============

def merge_crop_expected(list_of_exp: list) -> dict:
    """把各段 expected 按 crop_type 深合并（子记录列表拼接、dict 浅合并）。"""
    merged: dict = {}
    for exp in list_of_exp:
        crop = exp.get("crop_type", "unknown")
        sub = {k: v for k, v in exp.items() if k != "crop_type"}
        target = merged.setdefault(crop, {})
        for k, v in sub.items():
            if k in target and isinstance(v, list) and isinstance(target[k], list):
                target[k] = target[k] + v
            elif k in target and isinstance(v, dict) and isinstance(target[k], dict):
                target[k] = {**target[k], **v}
            else:
                target[k] = v
    return merged


def normalize_case(case: dict) -> dict:
    """兼容两种格式：{'steps': [...]} 大 case；{'input','expected'} 单段。"""
    if "steps" in case:
        steps = case["steps"]
    else:
        steps = [{"input": case["input"], "expected": case.get("expected", {})}]
    return {
        "id": case.get("id", "unnamed"),
        "steps": steps,
        "expected": merge_crop_expected([s["expected"] for s in steps]),
        "input": "\n".join(f"（第{i+1}段）{s['input']}" for i, s in enumerate(steps)),
    }


# ============ 4. 核心循环 ============
def tail_lines(text: str, n: int = 100) -> str:
    """控制台只显示尾部，避免长表格刷屏；完整内容存文件。"""
    lines = text.splitlines()
    if len(lines) <= n:
        return text
    return f"...（前面省略 {len(lines) - n} 行）...\n" + "\n".join(lines[-n:])


def scan_outputs() -> dict[Path, float]:
    """扫描两个 skill_outputs 目录（agri_skills 与仓库根）下所有 json 的 mtime。"""
    out: dict[Path, float] = {}
    for d in (OUTPUTS_DIR, ROOT_OUTPUTS_DIR):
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
                tool_logs.append(f"🔧 {blk.name}({json.dumps(blk.input, ensure_ascii=False)[:120]}) → {str(out)[:80]}")
            messages.append({"role": "user", "content": results})
            continue
        return _text_of(resp), tool_logs  # end_turn：skill 说完了（提问 / 确认 / 已保存）
    return None, tool_logs  # 工具调用超限


def ask_farmer(skill_text: str, input_agri: str, expected: dict, history: list) -> str:
    """农户模拟器：带对话历史回答 skill 的追问（历史里是普通文本消息）。"""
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
    """删除本 case 运行期间新产生的 skill_outputs 文件与根 tmp.json。"""
    for p, m in scan_outputs().items():
        if m > case_start:
            try:
                p.unlink()
            except Exception:
                pass
    tmp = REPO_ROOT / "tmp.json"
    if tmp.exists() and tmp.stat().st_mtime > case_start:
        try:
            tmp.unlink()
        except Exception:
            pass


def run_case(steps: list) -> tuple[dict, Path | None, list[str]]:
    """跑完一个大 case 的全部段，返回 (actual, 保存路径, 完整对话记录)。"""
    baseline = scan_outputs()
    messages: list = []
    transcript: list[str] = []
    farmer_history: list = []
    farmer_known: list[str] = []   # 已披露的口述（农户"记得"自己说过的话）
    actual = None
    saved_path = None

    for si, step in enumerate(steps):
        transcript.append(f"\n======== 第 {si+1}/{len(steps)} 段口述 ========")
        farmer_known.append(step["input"])
        if si == 0:
            user_text = step["input"]
        else:
            user_text = f"（过了些天，农户又来说）{step['input']}"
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
                    actual = json.loads(saved_path.read_text())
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
            transcript.append(f"\n[第{si+1}段·第 {turn} 轮·农户]\n{farmer_reply}\n")
            print(f"  👨‍🌾 农户: {farmer_reply}")
            messages.append({"role": "user", "content": [{"type": "text", "text": farmer_reply}]})

        if not saved_this_seg:
            transcript.append(f"\n[第{si+1}段] ⚠️ 未检测到保存文件\n")

    if actual is None:
        actual = {}
        transcript.append("\n[结果] 未检测到任何保存文件\n")
    return actual, saved_path, transcript


def evaluate(input_agri: str, expected: dict, actual: dict) -> str:
    resp = client.messages.create(
        model=MODEL, max_tokens=2000,
        system=SYSTEM_EVAL.format(
            input_agri=input_agri,
            expected_json=json.dumps(expected, ensure_ascii=False),
            actual_json=json.dumps(actual, ensure_ascii=False),
        ),
        messages=[{"role": "user", "content": [{"type": "text", "text": "请评测"}]}],
    )
    return _text_of(resp)


def run():
    for idx, case in enumerate(CASES, 1):
        sc = normalize_case(case)
        case_id = f"case_{idx:03d}"
        case_start = dt.datetime.now().timestamp()
        print("=" * 70)
        print(f"【{case_id}】{sc['id']}（{len(sc['steps'])} 段时序对话）")

        actual, _, transcript = run_case(sc["steps"])

        eval_text = evaluate(sc["input"], sc["expected"], actual)
        print("\n  评测结果:")
        print("  " + eval_text.replace("\n", "\n  "))

        # 每个 case 一个文件夹，落盘：输入 / 期望 / 实际 / 完整对话 / 评测
        folder = RESULTS_DIR / case_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "input.txt").write_text(sc["input"])
        (folder / "expected.json").write_text(json.dumps(sc["expected"], ensure_ascii=False, indent=2))
        (folder / "actual.json").write_text(json.dumps(actual, ensure_ascii=False, indent=2))
        (folder / "dialogue.txt").write_text("\n".join(transcript))
        eval_json = extract_json(eval_text)
        if eval_json is not None:
            (folder / "evaluation.json").write_text(json.dumps(eval_json, ensure_ascii=False, indent=2))
        else:
            (folder / "evaluation.txt").write_text(eval_text)
        print(f"  📁 已落盘: {folder.relative_to(REPO_ROOT)}")

        # 清理本次运行产生的 skill_outputs / tmp.json，防止污染下一个 case
        cleanup_after_case(case_start)
        print("  🧹 已清理本次缓存")


if __name__ == "__main__":
    run()

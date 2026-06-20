# main.py
import os, json, sys, uuid
from tool_api import FarmingRecordTool

API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "deepseek-chat")
BASE_URL = os.environ.get("LLM_BASE_URL", None)


def main():
    if not API_KEY: print("请设置 LLM_API_KEY"); sys.exit(1)
    tool = FarmingRecordTool(api_key=API_KEY, model=MODEL, base_url=BASE_URL)
    fid = input("农户电话: ").strip()
    sid = f"demo_{fid}_{uuid.uuid4().hex[:8]}"
    print("=" * 50 + "\n农事记录 Demo | quit=退出 reset=重开 | 可分多次补充\n" + "=" * 50)
    while True:
        try: ui = input("\n> 农户: ").strip()
        except (EOFError, KeyboardInterrupt): print("\n再见"); break
        if ui.lower() in ("quit", "exit", "q"): break
        if not ui: continue
        try: r = tool.run(ui, sid, fid)
        except Exception as e: print(f"  错误: {e}"); continue
        print(f"\n系统: {r['reply']}")
        if r["status"] == "completed":
            _show(r["data"]); print("\n可继续说补充信息，或 quit 退出。")


def _show(data: dict):
    print("\n" + "=" * 50 + "\n结构化数据：\n" + json.dumps(data, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__": main()

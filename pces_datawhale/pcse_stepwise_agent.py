"""
PCSE 逐步决策 Demo — Agent 看着状态做决策
===========================================
真正的交互式模拟：跑一段 → 读状态 → Agent 决定 → 执行操作 → 继续跑

关键区别 vs pcse_interactive_demo.py:
  pcse_interactive_demo.py: 提前拼好 YAML → run_till_terminate() → 出结果
  pcse_stepwise_agent.py:   跑N天 → 读LAI/SM → 决定是否灌溉 → set_variable → 继续跑

用法: python pcse_stepwise_agent.py
"""

import random
import pcse

# ── 工具函数 ──
def safe(v, default=0.0):
    """安全取值，None 时返回默认值"""
    return v if v is not None else default

def read_state(w, day):
    """读取当前作物状态（Agent 的"眼睛"）"""
    return {
        "day": day,
        "DVS":  safe(w.get_variable("DVS")),
        "LAI":  safe(w.get_variable("LAI")),
        "TAGP": safe(w.get_variable("TAGP")),#total above ground biomass
        "TWSO": safe(w.get_variable("TWSO")),#total weight of storage organs
        "SM":   safe(w.get_variable("SM")),#soil moisture
        "RD":   safe(w.get_variable("RD")),#root depth
    }

def fmt_state(s):
    return (f"day={s['day']:3d}  DVS={s['DVS']:.3f}  LAI={s['LAI']:.2f}  "
            f"TAGP={s['TAGP']:6.0f}  TWSO={s['TWSO']:5.0f}  SM={s['SM']:.3f}  RD={s['RD']:.0f}")

# ═══════════════════════════════════════════════════════
# 实验：同一模拟内，在 3 个决策点逐步决策
# ═══════════════════════════════════════════════════════

print("=" * 65)
print("PCSE 逐步决策实验 — Agent 每次决策前先读状态")
print("=" * 65)
print()
print("决策点设定（模拟出苗后）：")
print("  DP1  出苗后 30 天 — 决定是否灌分蘖水")
print("  DP2  DP1 + 30 天  — 决定是否灌拔节水")
print("  DP3  DP2 + 30 天  — 决定是否灌灌浆水")
print()

# ── 初始化模型 ──
w = pcse.start_wofost(grid=31031, crop=1, year=2000, mode='wlp')

# ── 先跑到出苗（DVS 从 None 变成数值） ──
print("--- 等待出苗 ---")
elapsed_days = 0
for _ in range(60):
    w.run(days=1)
    elapsed_days += 1
    dvs = w.get_variable("DVS")
    if dvs is not None and dvs > 0:
        s = read_state(w, elapsed_days)
        print(f"  第 {elapsed_days} 天出苗！{fmt_state(s)}")
        break

# ── 决策循环 ──
decision_points = [
    ("DP1 分蘖期", 30),
    ("DP2 拔节期", 30),
    ("DP3 灌浆期", 30),
]

irrigation_applied = []
total_irrigation = 0.0

for dp_label, run_days in decision_points:
    # ① 跑到决策点
    w.run(days=run_days)
    elapsed_days += run_days

    # ② 读状态（Agent 的"眼睛"）
    state = read_state(w, elapsed_days)

    print(f"\n{'─'*50}")
    print(f"  {dp_label}")
    print(f"  状态: {fmt_state(state)}")

    # ③ Agent 决策
    #    mock: 基于规则的决策（真实场景接入 Q-learning 或 LLM）
    sm = state["SM"]
    lai = state["LAI"]

    if sm < 0.25:
        irrig_amount = 3.0
      
        if lai > 3.0 :
            irrig_amount += 2.0
            reason = f"SM={sm:.3f} < 0.25，土壤太干,并且LAI={lai:.1f} 较大，追加灌水保穗并且 "
        else:
            reason = f"SM={sm:.3f} < 0.25，土壤太干"
    else:
        irrig_amount = 0.0
        reason = f"SM={sm:.3f} 充足，LAI={lai:.1f}，不需要灌溉"

    # ④ 执行决策（通过 set_variable 修改土壤水分）
    if irrig_amount > 0:
        print(f"  🎯 Agent 决定: 灌溉 {irrig_amount:.1f} cm ({reason})")
        new_sm = sm + irrig_amount
        w.set_variable("SM", new_sm)
        total_irrigation += irrig_amount
        irrigation_applied.append(f"{dp_label}: +{irrig_amount:.1f}cm")
        sm_after = safe(w.get_variable("SM"))
        print(f"     SM: {sm:.3f} → {sm_after:.3f}")
    else:
        print(f"  🎯 Agent 决定: 不灌溉 ({reason})")

# ── 跑完剩余生育期 ──
print(f"\n{'─'*50}")
print("--- 跑完剩余生育期 ---")
try:
    w.run_till_terminate()
except Exception as e:
    print(f"  模拟终止: {e}")

# ── 最终结果 ──
final_state_at_end = read_state(w, elapsed_days)
summary = w.get_summary_output()
if summary:
    s = summary[0]
    print(f"\n{'='*65}")
    print(f"最终结果")
    print(f"{'='*65}")
    print(f"  总模拟天数:    {elapsed_days} 天")
    print(f"  总干物质 TAGP: {s.get('TAGP', 0):.0f} kg/ha")
    print(f"  籽粒产量 TWSO: {s.get('TWSO', 0):.0f} kg/ha")
    print(f"  收获指数 HI:   {s.get('TWSO',0)/max(s.get('TAGP',1),1)*100:.1f}%")
    print(f"  总灌溉量:      {total_irrigation:.1f} cm")
    print(f"  灌溉记录:      {irrigation_applied if irrigation_applied else '无'}")

# ═══════════════════════════════════════════════════════
# 对比：同样的决策，如果一次性预输入 YAML 会怎样
# ═══════════════════════════════════════════════════════
print(f"\n{'='*65}")
print("对比实验：无灌溉 vs 上述决策灌溉")
print(f"{'='*65}")

# 无灌溉
w_none = pcse.start_wofost(grid=31031, crop=1, year=2000, mode='wlp')
w_none.run_till_terminate()
y_none = w_none.get_summary_output()[0]['TWSO']

print(f"  无灌溉产量:     {y_none:.0f} kg/ha")
print(f"  逐步决策产量:   {s.get('TWSO', 0):.0f} kg/ha")
print(f"  差异:           {s.get('TWSO', 0) - y_none:.0f} kg/ha")
print()
print("关键区别：")
print("  旧方式 → 提前写好所有操作 → run_till_terminate → 不能中途改")
print("  新方式 → run(N天) → 读状态 → 决策 → set_variable → run(N天) → ...")
print("         → Agent 真的在\"看\"着作物状态做决策 ✅")

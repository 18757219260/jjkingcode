"""
验证 PCSE WOFOST 8.1 NWLP 灌溉能力 (多层水分平衡)
===================================================
核心问题: 灌溉策略(常规/晒田/不灌)会不会影响水稻产量?
对比三组, 其余参数全部锁定:
  1. 不灌溉 (靠雨水)
  2. 常规灌溉 (分蘖期充足, 孕穗期充足)
  3. 晒田灌溉 (拔节期晒田减少无效分蘖, 分蘖/孕穗期充足)

与 test_pcse_fert.py 的关键区别:
  - 模型: Wofost81_NWLP_CWB_CNB (单层) → Wofost81_NWLP_MLWB_CNB (多层水分)
  - 土壤: 单层 dict → SoilProfileDescription 多层剖面
  - 农事: 加入灌溉 TimedEvents (signals.irrigate, 单位 cm)

用法: python3 test_pcse_irrig.py
"""
import os
from datetime import date
from pcse.base import ParameterProvider
from pcse.input import YAMLCropDataProvider, NASAPowerWeatherDataProvider
from pcse.models import Wofost81_NWLP_MLWB_CNB

# ── 1. 作物参数 (同施肥脚本) ──
CROP_DIR = "/home/joe/vscode/post_graduate/cheetahclaws/pcse_data/wofost_params"
assert os.path.exists(os.path.join(CROP_DIR, "crops.yaml")), f"crops.yaml 不存在: {CROP_DIR}"

cropdata = YAMLCropDataProvider(model=Wofost81_NWLP_MLWB_CNB, fpath=CROP_DIR)
cropdata.set_active_crop("rice", "Rice_501")

# ── 2. 天气 ──
wdp = None
try:
    wdp = NASAPowerWeatherDataProvider(latitude=32.06, longitude=118.78)
    print("[OK] 使用 NASA POWER 南京天气")
except Exception as e:
    print(f"[WARN] NASA POWER 不可用: {e}")

# ── 3. 站点参数 (MLWB 版需要 CO2/WAV 等) ──
base_sitedata = {
    "CO2": 360.0,            # 大气 CO2 浓度 [ppm]
    "WAV": 5.0,             # 初始土壤有效水量 [cm]
    "IFUNRN": 0,
    "NOTINF": 0.0,
    "SSI": 0.0,
    "SSMAX": 0.0,
    "SMLIM": 0.4,
}

# ── 4. 多层土壤剖面 (南京水稻土简化剖面) ──
# SoilProfileDescription: 分 3 层 (耕层0-20cm / 犁底层20-40cm / 心土层40-120cm)
# 注意: SoilLayer 期望每层是"已展开的完整定义" (含 SMfromPF/CONDfromPF 等),
#       不能用 LayerType 引用。因此用 SoilLayerTypes 存物理特性, 再手动展开合并 Thickness。
_soil_layer_types = {
    "PaddyTop": {            # 耕层: 黏壤土, 有机质较高
        "SMfromPF": [-1.0, 0.54,  0.0, 0.52,  1.0, 0.48,  1.7, 0.42,
                     2.0, 0.38,  2.3, 0.30,  2.7, 0.24,  3.0, 0.20,
                     4.2, 0.16,  5.0, 0.14,  6.0, 0.13],
        "CONDfromPF": [-1.0, 1.8,  0.0, 1.7,  1.0, 1.2,  1.7, 0.5,
                       2.0, 0.0,  2.3, -0.5,  2.7, -1.2,  3.0, -2.0,
                       4.2, -4.0,  5.0, -5.0,  6.0, -6.0],
        "CRAIRC": 0.06,       # 临界空气含量 (水稻土淹水后低)
        "FSOMI": 0.03,        # 初始有机质比例
        "CNRatioSOMI": 10.0,
        "RHOD": 1.25,         # 容重 g/cm3 (耕层较松)
        "Soil_pH": 6.5,
    },
    "PaddySub": {            # 犁底层: 较紧实
        "SMfromPF": [-1.0, 0.50,  0.0, 0.48,  1.0, 0.44,  1.7, 0.38,
                     2.0, 0.34,  2.3, 0.28,  2.7, 0.22,  3.0, 0.18,
                     4.2, 0.14,  5.0, 0.12,  6.0, 0.11],
        "CONDfromPF": [-1.0, 1.5,  0.0, 1.4,  1.0, 1.0,  1.7, 0.3,
                       2.0, -0.2,  2.3, -0.7,  2.7, -1.4,  3.0, -2.2,
                       4.2, -4.2,  5.0, -5.2,  6.0, -6.2],
        "CRAIRC": 0.05,
        "FSOMI": 0.01,
        "CNRatioSOMI": 12.0,
        "RHOD": 1.45,         # 犁底层较实
        "Soil_pH": 6.8,
    },
    "PaddyDeep": {           # 心土层
        "SMfromPF": [-1.0, 0.48,  0.0, 0.46,  1.0, 0.42,  1.7, 0.36,
                     2.0, 0.32,  2.3, 0.26,  2.7, 0.20,  3.0, 0.16,
                     4.2, 0.12,  5.0, 0.10,  6.0, 0.09],
        "CONDfromPF": [-1.0, 1.2,  0.0, 1.1,  1.0, 0.8,  1.7, 0.1,
                       2.0, -0.4,  2.3, -0.9,  2.7, -1.6,  3.0, -2.4,
                       4.2, -4.4,  5.0, -5.4,  6.0, -6.4],
        "CRAIRC": 0.04,
        "FSOMI": 0.005,
        "CNRatioSOMI": 14.0,
        "RHOD": 1.50,
        "Soil_pH": 7.0,
    },
}

def _build_layers(specs):
    """把 [{"Thickness": 20, "LayerType": "PaddyTop"}, ...] 展开为完整层定义"""
    return [{**dict(_soil_layer_types[s["LayerType"]]), "Thickness": s["Thickness"]}
            for s in specs]

base_soildata = {
    "SoilProfileDescription": {
        "PFFieldCapacity": 2.0,      # pF 值定义田间持水量
        "PFWiltingPoint": 4.2,       # pF 值定义凋萎点
        "GroundWater": 0,            # 地下水影响: 0=不考虑 (MLWB 未实现, 必须提供假值)
        "SurfaceConductivity": 100.0,  # 地表饱和导水率 [cm/day], 控制降水/灌溉入渗速率
        "SoilLayers": _build_layers([
            {"Thickness": 20, "LayerType": "PaddyTop"},    # 耕层 0-20cm
            {"Thickness": 60, "LayerType": "PaddySub"},    # 犁底层+过渡 20-80cm (RDMCR=80 落在此层底)
            {"Thickness": 20, "LayerType": "PaddyDeep"},   # 心土层 80-100cm
        ]),
    },
    # 氮素土壤参数 (同施肥脚本)
    "NSOILBASE": 20.0,
    "NSOILBASE_FR": 0.01,
    "BG_N_SUPPLY": 0.0,
    "NAVAILI": 5.0,
    "RDMSOL": 100.0,           # 土壤最大可扎根深度 [cm] (根深80cm落层边界, 100>80且为层边界)
}

# ── 5. 农事管理: 灌溉策略 + 氮肥四段式 ──
# 水稻水分管理规律:
#   - 分蘖期: 浅水层 2-4cm, 促分蘖
#   - 拔节孕穗前期: 晒田 5-7天, 减少无效分蘖
#   - 孕穗抽穗期: 水层 3-5cm, 保穗
#   - 灌浆期: 干干湿湿
def make_agro(irrigation_mode, label=100):
    """irrigation_mode: 'none' | 'conventional' | 'shaitan'"""
    irrig_events = {
        "none": [],
        "conventional": [   # 常规: 分蘖/孕穗均灌水
            {"event_signal": "irrigate", "name": "分蘖期灌水",
             "comment": "amount 单位 cm",
             "events_table": [
                 {date(1985, 6, 5):  {"amount": 3.0, "efficiency": 0.7}},
                 {date(1985, 6, 20): {"amount": 3.0, "efficiency": 0.7}},
                 {date(1985, 7, 5):  {"amount": 3.0, "efficiency": 0.7}},
                 {date(1985, 8, 1):  {"amount": 4.0, "efficiency": 0.7}},
                 {date(1985, 8, 15): {"amount": 4.0, "efficiency": 0.7}},
                 {date(1985, 8, 30): {"amount": 3.0, "efficiency": 0.7}},
             ]},
        ],
        "shaitan": [        # 晒田: 分蘖期灌足 → 拔节期停灌晒田 → 孕穗期复灌
            {"event_signal": "irrigate", "name": "分蘖期灌水+拔节晒田+孕穗复灌",
             "comment": "amount 单位 cm; 7月中停灌=晒田",
             "events_table": [
                 {date(1985, 6, 5):  {"amount": 4.0, "efficiency": 0.7}},
                 {date(1985, 6, 20): {"amount": 4.0, "efficiency": 0.7}},
                 # 7月中-8月初 停灌 = 晒田 (无事件)
                 {date(1985, 8, 5):  {"amount": 5.0, "efficiency": 0.7}},  # 孕穗复灌
                 {date(1985, 8, 20): {"amount": 4.0, "efficiency": 0.7}},
                 {date(1985, 9, 1):  {"amount": 3.0, "efficiency": 0.7}},
             ]},
        ],
    }
    fert_events = [
        {"event_signal": "apply_n", "event_state": "DVS",
         "zero_condition": "rising", "name": "DVS-based N application",
         "comment": "all fertilizer amounts in kg/ha",
         "events_table": [
             {0.0: {"N_amount": 30, "N_recovery": 0.7}},   # 底肥
             {0.4: {"N_amount": 40, "N_recovery": 0.7}},   # 分蘖肥
             {0.7: {"N_amount": 20, "N_recovery": 0.7}},   # 拔节孕穗肥
             {1.0: {"N_amount": 10, "N_recovery": 0.7}},   # 穗肥
         ]},
    ]
    return {
        "Version": 1.0,
        "AgroManagement": [
            {date(1985, 5, 1): {
                "CropCalendar": {
                    "crop_name": "rice",
                    "variety_name": "Rice_501",
                    "crop_start_date": date(1985, 5, 1),
                    "crop_start_type": "sowing",
                    "crop_end_date": None,
                    "crop_end_type": "maturity",
                    "max_duration": 180,
                },
                "TimedEvents": irrig_events[irrigation_mode],
                "StateEvents": fert_events,
            }},
            {date(1985, 12, 31): {
                "CropCalendar": None,
                "TimedEvents": None,
                "StateEvents": None,
            }},
        ],
    }

# ── 6. 运行一次 (返回 summary + terminal 两个输出) ──
def run(irrigation_mode, label):
    params = ParameterProvider(sitedata=base_sitedata, soildata=base_soildata, cropdata=cropdata)
    sim = Wofost81_NWLP_MLWB_CNB(params, wdp, make_agro(irrigation_mode, label))
    try:
        sim.run_till_terminate()
    except Exception as e:
        print(f"[{irrigation_mode}] 运行失败: {e}")
        return None
    summary = sim.get_summary_output()
    terminal = sim.get_terminal_output()
    return (summary[0] if summary else None, terminal)

# ── 7. 三组灌溉策略对比 ──
MODES = [
    ("none",         "不灌溉(纯雨水)"),
    ("conventional", "常规灌溉(分蘖/孕穗灌水)"),
    ("shaitan",      "晒田(分蘖灌足→拔节停灌→孕穗复灌)"),
]

print("=" * 78)
print("灌溉策略 × 水稻产量对比  (氮肥四段式: 底30/分蘖40/拔节20/穗10 kg/ha)")
print("=" * 78)
print(f"{'策略':<26} | {'TWSO产量':>9} | {'TOTIRR':>7} | {'RAINT':>7}")
print("-" * 78)

results = {}
for key, label in MODES:
    r = run(key, 100)
    if r:
        summary, terminal = r
        results[key] = summary
        totirr = (terminal or {}).get('TOTIRR', 0)
        raint = (terminal or {}).get('RAINT', 0)
        print(f"{label:<26} | {summary['TWSO']:>9.1f} | {totirr:>7.1f} | {raint:>7.1f}")
    else:
        print(f"{label:<26} |   失败")



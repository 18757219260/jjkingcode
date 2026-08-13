"""
验证 PCSE WOFOST 8.1 NWLP 施肥能力
===================================
核心问题: 施氮肥会不会影响水稻产量?
对比两组: 不施肥 vs 施氮, 其余参数全部锁定。

数据来源:
  - 作物: WOFOST_crop_parameters 仓库 wofost81 分支的 rice.yaml (品种 Rice_501)
  - 天气: PCSE demo 数据库 grid 31031 (西班牙 2000)
  - 土壤/站点: PCSE demo 数据库 grid 31031 + 补充 8.1 需要的 N 土壤参数

用法: python3 test_pcse_fert.py
"""
import os  # 导入操作系统接口模块，用于文件与路径存在性校验

from datetime import date  # 从 datetime 模块导入 date 对象，用于定义农事历中的日期
from pcse.base import ParameterProvider  # 导入 PCSE 参数统一提供器，负责整合校验作物、土壤、站点三大类参数
from pcse.input import YAMLCropDataProvider, NASAPowerWeatherDataProvider  # 导入 YAML 格式作物数据解析器和 NASA POWER 在线气象数据源解析器
from pcse.models import Wofost81_NWLP_CWB_CNB  # 导入 WOFOST 8.1 养分与水限制模型类（CWB:水限制, CNB:碳氮平衡）

# ── 1. 作物参数配置 ──
CROP_DIR = "/tmp/wofost_params"  # 指定存储 WOFOST 8.1 作物 YAML 参数文件的本地目录路径
assert os.path.exists(os.path.join(CROP_DIR, "crops.yaml")), f"crops.yaml 不存在: {CROP_DIR}"  # 校验 crops.yaml 主配置文件是否存在，若不存在则报 AssertionError 中止执行

cropdata = YAMLCropDataProvider(model=Wofost81_NWLP_CWB_CNB, fpath=CROP_DIR)  # 初始化 YAML 作物数据读取器，绑定 WOFOST 8.1 NWLP 模型结构并加载路径下的参数
cropdata.set_active_crop("rice", "Rice_501")  # 设置当前模拟的目标作物类型为水稻 ("rice")，目标品种为 "Rice_501"

# ── 2. 天气数据加载 ──
# 优先尝试获取在线气象数据（南京格点），网络不可用时退回为内置示例数据库
wdp = None  # 初始化天气数据对象变量 wdp 为空值 None
try:
    wdp = NASAPowerWeatherDataProvider(latitude=32.06, longitude=118.78)  # 尝试通过 NASA POWER API 在线获取南京（北纬32.06°, 东经118.78°）的逐日气象数据
    print("[OK] 使用 NASA POWER 南京天气")  # 气象数据成功下载时输出成功日志
except Exception as e:  # 捕获网络连接超时、API限制或无网络连接等异常
    print(f"[WARN] NASA POWER 不可用: {e}")  # 打印警告日志

# ── 3. 土壤与站点基础参数提取 (基于 PCSE 内置 SQLite 数据库) ──
import sqlite3  # 导入 Python 原生 SQLite3 数据库驱动，用于访问 PCSE 随包自带的 pcse.db 数据库
from pcse import settings  # 导入 PCSE 全局配置模块，获取用户主目录及默认数据库存放路径
from collections import namedtuple  # 导入命名元组 namedtuple，用于将数据库查询结果的行数据转化为可按列名访问的对象
from pcse.tests.db_input import fetch_soildata, fetch_sitedata  # 从测试工具包导入从数据库读取站点(Site)和土壤(Soil)参数字典的内置函数

def namedtuple_factory(cursor, row):  # 自定义 SQLite 游标行转换工厂函数
    fields = [column[0] for column in cursor.description]  # 获取数据库 SQL 查询结果集中的所有列名列表
    cls = namedtuple("Row", fields)  # 以 "Row" 为类名、列名为属性动态生成 namedtuple 类
    return cls._make(row)  # 将当前行的数据元组解包并实例化为 namedtuple 返回

db = os.path.join(settings.PCSE_USER_HOME, "pcse.db")  # 拼接 PCSE 默认数据库文件 pcse.db 的绝对路径（通常位于 ~/.pcse/pcse.db）
conn = sqlite3.connect(db)  # 打开与 pcse.db SQLite 数据库文件的连接
conn.row_factory = namedtuple_factory  # 将连接的行工厂函数替换为自定义的 namedtuple_factory，满足 fetch_sitedata/fetch_soildata 的解析要求

base_sitedata = fetch_sitedata(conn, 31031, 2000)  # 从数据库查询网格 ID 31031、年份 2000 的站点基础参数（如大气压、纬度、白昼长度比例因子等）
base_soildata = fetch_soildata(conn, 31031)  # 从数据库查询网格 ID 31031 的基础土壤物理参数（如田间持水量、凋萎湿度、导水率等）

# 补充 WOFOST 8.1 NWLP 养分限制模型必需但传统 demo 数据库中缺少的站点参数
base_sitedata.update({  # 扩展 base_sitedata 字典
    "CO2": 360.0,            # 大气 CO2 浓度 [ppm]：设定为 360ppm（环境 CO2 基准值），用于同化作用与蒸腾速率计算
    "WAV": 10.0,             # 初始土壤有效水量 [cm]：模拟起始时刻根层中高于凋萎点可被植物吸收利用的水层厚度
})

# ── 4. 农事管理计划构建函数 ──
def make_agro(apply_fert=False, label=None):  # 定义生成 PCSE 农事管理字典的函数；apply_fert 控制是否开启追肥，label 传入具体施氮量 (kg N/ha)
    state_events = [  # 构建基于作物生长状态（State-driven）触发的农事事件列表
        {"event_signal": "apply_n",  # 事件触发信号类型："apply_n" 表示向土壤系统追施无机氮肥
         "event_state": "DVS",  # 监控的作物状态变量：DVS（Development Stage 作物发育阶段，0.0播种/出苗，1.0开花，2.0成熟）
         "zero_condition": "rising",  # 事件触发条件："rising" 表示 DVS 变量从下向上跨越阈值点时触发（上升沿触发）
         "name": "DVS-based N application",  # 农事事件的自定义描述名称
         "comment": "all fertilizer amounts in kg/ha",  # 农事事件注释说明：定义施肥量单位为千克氮/公顷
         "events_table": [  # 触发阈值与对应农事动作映射表
             {0.5: {"N_amount": label, "N_recovery": 0.7}},  # 当 DVS 达到 0.5（分蘖/拔节期）时，施入 label kg/ha 的氮肥，作物有效吸收回收率为 70% (0.7)
             {1.0: {"N_amount": max(label,0), "N_recovery": 0.7}},  # 当 DVS 达到 1.0（开花期）时，施入 max(label,0) kg/ha 的氮肥，有效回收率为 70%
         ]},
    ]
    return {  # 返回结构完全符合 PCSE 标准规范的 AgroManagement 嵌套字典
        "Version": 1.0,  # 农事管理配置文件的格式版本
        "AgroManagement": [  # 轮作与农事活动序列列表
            {date(2000, 5, 1): {  # 第一阶段农事季开始日期：2000 年 5 月 1 日
                "CropCalendar": {  # 作物历定义
                    "crop_name": "rice",  # 作物类别标识符，需与 YAML 参数库中的作物名称一致
                    "variety_name": "Rice_501",  # 作物品种标识符，绑定特定的生理生化参数集
                    "crop_start_date": date(2000, 5, 1),  # 作物种植/启动模拟日期：2000 年 5 月 1 日
                    "crop_start_type": "sowing",  # 启动类型："sowing" 表示从播种开始模拟（从发芽到出苗）
                    "crop_end_date": None,  # 指定结束日期：None 表示不设置硬性物理日期限制
                    "crop_end_type": "maturity",  # 结束条件类型："maturity" 表示生理成熟（DVS >= 2.0）时自动终止该作物品种模拟
                    "max_duration": 180,  # 允许的最大生长时间（天）：超过 180 天若未成熟也将强制结束，防止死循环
                },
                "TimedEvents": [],  # 基于日期的定时农事事件列表（此处为空，不使用固定日期施肥）
                "StateEvents": state_events if apply_fert else [],  # 状态事件列表：apply_fert 为 True 时启用追肥事件；为 False 时传入空列表（不施肥）
            }},
            # 尾随空 Campaign: PCSE 规范要求，当包含 StateEvents 时，必须在末尾提供一个终止轮作季字典以清空状态
            {date(2000, 12, 31): {  # 模拟终止时间戳：2000 年 12 月 31 日
                "CropCalendar": None,  # 置空作物日历，标志着作物生产季彻底结束
                "TimedEvents": None,  # 置空定时事件
                "StateEvents": None,  # 置空状态事件
            }},
        ],
    }

# ── 5. 模型单次运行封装函数 ──
def run(soildata, apply_fert, label):  # 定义单次 PCSE 模拟执行函数，接收土壤参数字典、施肥开关标志及施肥量 label
    soildata = dict(soildata)  # 浅拷贝土壤数据字典，确保单次运行对参数的修改不会污染外层全局变量
    params = ParameterProvider(sitedata=base_sitedata, soildata=soildata, cropdata=cropdata)  # 实例化 ParameterProvider，将站点、土壤、作物参数校验整合为统一接口
    sim = Wofost81_NWLP_CWB_CNB(params, wdp, make_agro(apply_fert, label))  # 初始化 WOFOST 8.1 养分与水限制模型对象，传入参数、气象及农事管理配置
    try:
        sim.run_till_terminate()  # 驱动 PCSE 内部时间步推进引擎，从启动日逐日模拟直到作物成熟或达到最大天数
    except Exception as e:  # 捕获模拟过程中可能发生的计算异常（如气象数据断裂、参数数值溢出等）
        print(f"[{label}] 运行失败: {e}")  # 输出当前施肥梯度的运行失败原因
        return None  # 发生异常时中断当前次计算并返回 None
    summary = sim.get_summary_output()  # 提取模型运行结束后的汇总结果字典列表（包含作物整个生育期的累积指标）
    return summary[0] if summary else None  # 返回汇总结果列表中的首个元素（当前生长季的结果字典），若无输出则返回 None

# ── 6. N 供给梯度扫描与效应对比主循环 ──
# 实验设计核心：切断背景氮源 (BG_N_SUPPLY=0)，锁定土壤初始矿化氮，对比不同施氮量梯度下的产量响应
INIT_N_VALUES = [0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 100.0,200,300,1000]  # 定义施氮量/氮供给梯度测试数组 (单位: kg N/ha)

print("=" * 76)  # 打印控制台美化顶部分隔线
print("N 供给梯度 × 施肥对比  (背景供给 BG_N_SUPPLY=0, 纯看初始土壤N + 施肥)")  # 打印控制台输出的主标题
print("=" * 76)  # 打印控制台美化分隔线
print(f"{'初始土壤N':>5} | {'不施肥产量':>5} | {'施氮产量':>5} | {'效应(kg/ha)':>5} | {'效应%':>5} | {'初始土壤N级别':>10}")  # 格式化输出表头，定义各列对齐和字符宽度
print("-" * 76)  # 打印表头底部分隔线

for init_n in INIT_N_VALUES:  # 循环遍历每一个施氮量/氮供给测试梯度值
    soildata = dict(base_soildata)  # 基于基础土壤参数字典建立当前循环独立的土壤数据副本
    soildata.update({  # 覆盖和补齐 WOFOST 8.1 氮素模块的关键土壤参数
        "NSOILBASE": 20,  # 土壤可矿化有机氮基质基础储量 [kg N/ha]：定义土壤中潜在可矿化的有机氮总池大小
        "NSOILBASE_FR": 0.01,  # 基础有机氮每日矿化释放比例 [1/day]：即每天有 1% 的 NSOILBASE 矿化转化为无机氮
        "BG_N_SUPPLY": 0.0,      # 土壤背景连续氮供给速率 [kg N/ha/day]：设为 0.0 以消除大气沉降或地下水补给氮，确保施肥是唯一的变动养分来源
        "NAVAILI": 5.0,  # 播种/模拟开始瞬间土壤中现成的有效无机氮初始量 [kg N/ha]
    })

    r_none = run(soildata, False, init_n)  # 运行对照组：不施肥 (apply_fert=False)，仅靠土壤本身的矿化氮供给
    r_fert = run(soildata, True, init_n)  # 运行实验组：施肥 (apply_fert=True)，在 DVS=0.5 和 DVS=1.0 时分别追施 init_n kg N/ha 的氮肥

    if r_none and r_fert:  # 判断对照组与实验组的模拟是否均成功完成并取得了有效结果
        y_none, y_fert = r_none["TWSO"], r_fert["TWSO"]  # 提取两组输出中的 TWSO（Total Weight of Storage Organs 储藏器官总干重，即水稻最终籽粒干物质产量，单位: kg/ha）
        diff = y_fert - y_none  # 计算施氮导致的物理增产量：施氮组产量 - 不施氮组产量 (单位: kg/ha)
        pct = diff / max(y_none, 1) * 100  # 计算相对增产百分比率：(增产量 / 不施氮产量) * 100%，使用 max(y_none, 1) 防止除零异常
        print(f"{init_n:>10.0f} | {y_none:>10.1f} | {y_fert:>10.1f} | {diff:>+11.1f} | {pct:>+6.1f}%|{init_n:>10.0f}kg级别")  # 格式化输出当前梯度的数值比较结果
    else:  # 若对照组或实验组任一运行抛出异常或未取得输出
        print(f"{init_n:>10.0f} |   失败       |   失败       |")  # 打印失败占位提示信息
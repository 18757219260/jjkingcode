import sys, os, sqlite3, yaml, datetime as dt
from pathlib import Path
from collections import namedtuple

# 1. 环境与路径兼容导入
base_dir = Path(__file__).resolve().parent
config_dir = base_dir / "phase1" / "envs" / "configs" / "wofost_params"
if not config_dir.exists():
    config_dir = base_dir / "phase1" / "configs" / "wofost_params"

from pcse import settings
from pcse.base import ParameterProvider
from pcse.input import YAMLCropDataProvider
from pcse.tests.db_input import fetch_soildata, fetch_sitedata
from pcse.models import Wofost81_NWLP_CWB_CNB

sys.path.append(str(base_dir))
from phase1.envs.weather_manager import WeatherManager

# 2. 加载 2008 湿润基准年与土壤站点底座
wm = WeatherManager(auto_load=True)
wdp = wm.scenarios_wdp['hist_2008']

db = os.path.join(settings.PCSE_USER_HOME, 'pcse.db')
conn = sqlite3.connect(db)
def namedtuple_factory(cursor, row):
    fields = [col[0] for col in cursor.description]
    return namedtuple('Row', fields)(*row)
conn.row_factory = namedtuple_factory
sitedata = fetch_sitedata(conn, 31031, 2000)
sitedata.update({'CO2': 380.0, 'WAV': 20.0})
soildata = fetch_soildata(conn, 31031)
soildata.update({'NSOILBASE': 20.0, 'NSOILBASE_FR': 0.01, 'BG_N_SUPPLY': 0.5, 'NAVAILI': 15.0})
conn.close()

sow_date = dt.date(2008, 6, 5)
end_date = sow_date + dt.timedelta(days=200)

# 3. 设置三组灌溉处理：0 cm、少量灌溉 (8 cm)、较多灌溉 (20 cm)
treatments = {
    '1. 无灌溉 (0 cm / 雨养)': 0.0,
    '2. 少量灌溉 (8 cm / 4次x2cm)': 2.0,
    '3. 较多灌溉 (20 cm / 4次x5cm)': 5.0
}

results = {}

for name, irr_val in treatments.items():
    cropd = YAMLCropDataProvider(fpath=str(config_dir))
    cropd.set_active_crop('rice', 'Rice_Zhenjiang_JS')
    params = ParameterProvider(cropdata=cropd, soildata=soildata, sitedata=sitedata)
    
    timed_events = [
        {'event_signal': 'apply_n', 'name': 'N', 'comment': 'N',
         'events_table': {sow_date: {'N_amount': 40.0, 'N_recovery': 0.7},
                          sow_date + dt.timedelta(days=20): {'N_amount': 30.0, 'N_recovery': 0.7},
                          sow_date + dt.timedelta(days=45): {'N_amount': 50.0, 'N_recovery': 0.7}}}
    ]
    
    if irr_val > 0:
        irr_events = {sow_date + dt.timedelta(days=d): {'amount': irr_val, 'efficiency': 0.7} 
                      for d in [0, 20, 45, 70]}
        timed_events.append({'event_signal': 'irrigate', 'name': 'W', 'comment': 'W', 'events_table': irr_events})

    agromanagement = [{
        sow_date: {
            'CropCalendar': {'crop_name': 'rice', 'variety_name': 'Rice_Zhenjiang_JS',
                             'crop_start_date': sow_date, 'crop_start_type': 'emergence',
                             'crop_end_date': end_date, 'crop_end_type': 'maturity', 'max_duration': 200},
            'TimedEvents': timed_events,
            'StateEvents': None
        }
    }, {end_date + dt.timedelta(days=1): None}]

    model = Wofost81_NWLP_CWB_CNB(params, wdp, agromanagement)
    
    daily_rftra = []
    while model.day < end_date and not model.flag_terminate:
        model.run(days=1)
        daily_rftra.append(float(model.kiosk.get('RFTRA', 1.0)))
        
    wb = model.soil.waterbalance.states
    twso = float(model.crop.storage_organs.states.WSO) if hasattr(model.crop, 'storage_organs') else 0.0
    
    results[name] = {
        'TOTIRR': float(wb.TOTIRR),
        'RAINT': float(wb.RAINT),
        'TOTINF': float(wb.TOTINF),
        'WTRAT': float(wb.WTRAT),
        'EVST': float(wb.EVST),
        'PERCT': float(wb.PERCT),
        'LOSST': float(wb.LOSST),
        'TSR': float(wb.TSR),
        'TWSO': twso,
        'min_RFTRA': min(daily_rftra),
        'avg_RFTRA': sum(daily_rftra) / len(daily_rftra)
    }

# 4. 终端格式化打印对比表
print("\n" + "=" * 92)
print("实验 A 输出：湿润年份 (hist_2008) 水分平衡与灌溉增益验证")
print("=" * 92)
header = f"{'处理方案':<26} | {'TOTIRR':<8} | {'RAINT':<8} | {'WTRAT':<8} | {'PERCT':<8} | {'最低RFTRA':<9} | {'TWSO(产量)':<10}"
print(header)
print("-" * 92)

for name, r in results.items():
    row = f"{name:<26} | {r['TOTIRR']:<8.1f} | {r['RAINT']:<8.1f} | {r['WTRAT']:<8.1f} | {r['PERCT']:<8.1f} | {r['min_RFTRA']:<9.3f} | {r['TWSO']:<10.1f}"
    print(row)
print("=" * 92)

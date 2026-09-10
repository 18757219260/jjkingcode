import json, datetime as dt
from schema import FarmerSurveyRecord, soft_validate, CropRecord

ww = CropRecord(
    crop_type="winter_wheat",
    field_block={"name": "大田", "area_mu": 40, "center_lon": 89.18976, "center_lat": 43.99747},
    area_mu=40,
    variety="新冬22号",
    planting_date=dt.date(2024,10,20),
    emergence_date=dt.date(2024,10,28),
    overwintering_date=dt.date(2024,11,15),
    greening_date=dt.date(2025,3,20),
    jointing_date=dt.date(2025,5,10),
    heading_date=dt.date(2025,5,12),
    flowering_date=dt.date(2025,5,15),
    filling_date=dt.date(2025,5,18),
    maturity_stage=dt.date(2025,7,5),
    harvest_date=dt.date(2025,7,6),
    seeding_rate_jin_per_mu=30,
    base_seedlings_wan_per_mu=25,
    base_fertilizer_name="二铵+尿素+硫酸钾（+羊粪20方农家肥）",
    base_fertilizer_amount_jin_per_mu=60,
    soil_texture="黏壤土",
    soil_test_available=False,
    soil_data_source="soilgrids",
    soil_organic_matter=35.7,
    soil_ph=8.2,
    soil_bulk_density=1.33,
    previous_crop="加工番茄",
    tillage_methods=["深翻30cm(翻转犁)", "耙平", "播种"],
    topdressings=[
        {"date": dt.date(2025,3,28), "fertilizer_type": "追肥", "fertilizer_name": "尿素", "amount_jin_per_mu": 15, "method": "水肥一体", "growth_stage": "返青"},
        {"date": dt.date(2025,4,22), "fertilizer_type": "追肥", "fertilizer_name": "尿素+一铵", "amount_jin_per_mu": 15, "method": "水肥一体", "growth_stage": "拔节前(分蘖末)", "npk_ratio": "尿素10斤+一铵5斤"},
        {"date": dt.date(2025,5,10), "fertilizer_type": "追肥", "fertilizer_name": "尿素", "amount_jin_per_mu": 15, "method": "水肥一体", "growth_stage": "拔节"},
        {"date": dt.date(2025,5,5), "fertilizer_type": "追肥", "fertilizer_name": "大量元素水溶肥", "amount_jin_per_mu": 8, "method": "水肥一体", "growth_stage": "孕穗"},
        {"date": dt.date(2025,5,22), "fertilizer_type": "追肥", "fertilizer_name": "磷酸二氢钾+尿素", "amount_jin_per_mu": 8, "method": "水肥一体", "growth_stage": "灌浆", "npk_ratio": "磷酸二氢钾3斤+尿素5斤"},
    ],
    irrigations=[
        {"date": dt.date(2024,10,21), "amount_mm": 37.5, "method": "滴灌", "growth_stage": "出苗"},
        {"date": dt.date(2024,11,5), "amount_mm": 60.0, "method": "滴灌", "growth_stage": "越冬"},
        {"date": dt.date(2025,3,28), "amount_mm": 52.5, "method": "滴灌", "growth_stage": "返青"},
        {"date": dt.date(2025,4,22), "amount_mm": 48.0, "method": "滴灌", "growth_stage": "拔节前(分蘖末)"},
        {"date": dt.date(2025,5,10), "amount_mm": 25.0, "method": "滴灌", "growth_stage": "拔节"},
        {"date": dt.date(2025,5,5), "amount_mm": 48.0, "method": "滴灌", "growth_stage": "孕穗"},
        {"date": dt.date(2025,5,12), "amount_mm": 48.0, "method": "滴灌", "growth_stage": "抽穗"},
        {"date": dt.date(2025,5,22), "amount_mm": 45.0, "method": "滴灌", "growth_stage": "灌浆"},
        {"date": dt.date(2025,5,28), "amount_mm": 45.0, "method": "滴灌", "growth_stage": "灌浆"},
    ],
    protections=[
        {"date": dt.date(2024,10,19), "target": "杂草", "chemical_name": "二甲戊灵", "method": "喷雾器", "growth_stage": "播前"},
        {"date": dt.date(2025,4,5), "target": "阔叶杂草", "chemical_name": "2,4-D丁酯", "method": "喷雾器", "growth_stage": "返青后"},
        {"date": dt.date(2025,5,15), "target": "蚜虫+白粉病", "chemical_name": "吡虫啉+戊唑醇", "method": "无人机", "growth_stage": "孕穗-抽穗"},
        {"date": dt.date(2025,5,28), "target": "蚜虫+锈病", "chemical_name": "吡虫啉+三唑酮", "method": "无人机", "growth_stage": "灌浆"},
    ],
    seed_cost_per_mu=60, fertilizer_cost_per_mu=210, pesticide_cost_per_mu=40,
    irrigation_cost_per_mu=85, machinery_cost_per_mu=120, land_rent_per_mu=300,
    selling_price_per_mu=2.5,
    notes=[
        "品种档案未建档（新冬22号为新疆昌吉主栽品种之一），生育期按区域典型280天估算",
        "灌溉方式：膜下滴灌",
        "播后第二天补出苗水（北疆防风跑墒常规做法，25方/亩）",
        "前茬为加工番茄，秸秆粉碎还田；秋季撒施羊粪20方（农家肥）",
        "基本苗25万/亩为按30斤/亩播种量区域经验推算，农户确认",
        "底肥用量=二铵30+尿素20+硫酸钾10=60斤/亩（种肥同播）",
        "土壤pH/有机质/容重为系统soilgrids推断参考值（农户未测土）",
        "地租300元/亩为机会成本（自有地未实际支出），现金总投入约515元/亩",
        "预期亩产480kg（参考2024年），售卖价2.5元/kg",
        "5月10日拔节期追肥为计划内常规操作（每年此时），非临时加追",
        "4月中下旬那次实为分蘖末/拔节前过渡期",
    ],
)

rec = FarmerSurveyRecord(field_location="新疆昌吉吉木萨尔县", winter_wheat=ww)
print("✅ 硬校验 PASS")

print("\n=== 自愈后 生育期 ===")
for k in ["planting_date","emergence_date","overwintering_date","greening_date","jointing_date","heading_date","flowering_date","filling_date","maturity_stage","harvest_date"]:
    v = getattr(ww, k)
    if v: print(f"  {k:20s}: {v}")

ws = soft_validate(ww)
print(f"\n⚠️ 软校验 {len(ws)} 条：")
for w in ws:
    print(f"  [{w['severity']}] {w['field_path']}: {w['message']}")

out = json.loads(rec.model_dump_json())
with open("tmp.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2, default=str)

print("\n=== 追肥序列（按时序）===")
for i, t in enumerate(sorted(ww.topdressings, key=lambda x: x.date)):
    print(f"  #{i+1} {t.date} {t.growth_stage:18s} {t.fertilizer_name:16s} {t.amount_jin_per_mu}斤/亩")

print("\n=== 灌溉序列（按时序）===")
for i, ir in enumerate(sorted(ww.irrigations, key=lambda x: x.date)):
    print(f"  #{i+1} {ir.date} {ir.growth_stage:18s} {ir.amount_mm}mm")

total = sum(ir.amount_mm for ir in ww.irrigations)
print(f"\n=== 总灌溉量 ===")
print(f"  共 {len(ww.irrigations)} 次，累计 {total:.1f} mm ({total/1.5:.0f} 方/亩)")
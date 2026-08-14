# -*- coding: utf-8 -*-
"""
农事结构化 Skill 评测用例（批次 1/4：case_001 ~ case_025）

格式规范：
1. 每个用例均为多段时序大 Case：{"id": "case_XXX", "steps": [{"input": "...", "expected": {...}}, ...]}。
2. 每段 input 为大段（150-300字）高信息量真实口述。
3. 状态描述（苗情、水层、天气等）统一存入 "notes": ["..."] 列表。
4. 生育期使用标准名（播种期/出苗期/分蘖期/越冬期/返青期/拔节期/孕穗期/抽穗期/开花期/灌浆期/成熟期/育秧期/移栽期）。
5. 评估不按字段死板比对：框架会把每段 expected 自动铺平为"关键信息点"列表，
   按信息覆盖判定评分（信息不丢失即得分，字段归属/顺序/同义/中文vs枚举均不扣分）。
   推荐新数据直接用 "key_facts": ["信息点1", ...] 代替 expected，语义相同且更贴近评估口径。
"""

CASES= [
    # =========================================================================
    # 场景 1：全信息直接提取型 (case_001 ~ case_020，共 20 条大 case)
    # 特点：口语信息极其丰富，包含作物、地块、日期、施肥/打药/灌溉等全部要素。
    # =========================================================================
    {
        "id": "case_001_jiangsu_rice_full_season",
        "steps": [
            {
                "input": "今天5月10号，在江苏盐城亭湖区这边的圩田二号水稻田。今天天气好得很，气温26度。我们这块田一共有18亩地，今年打算种南粳9108。今天早晨在育秧棚落谷育秧，一共搞了75个秧盘。播种前用大拖拉机整整旋耕了两遍，把上茬的小麦秸秆全部翻到泥里搞了秸秆还田。底肥每亩施了打粮多品牌的氮磷钾复合肥60斤，配比是三个15的。地里墒情正合适，希望今年水稻有个好收成。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "圩田二号水稻田"},
                    "area_mu": 18.0,
                    "variety": "南粳9108",
                    "seedling_date": "2026-05-10",
                    "previous_crop": "winter_wheat",
                    "tillage_methods": ["旋耕", "秸秆还田"],
                    "base_fertilizer_name": "打粮多复合肥",
                    "base_fertilizer_amount_jin_per_mu": 60.0,
                    "notes": [
                        "育秧棚落谷育秧75盘",
                        "江苏盐城亭湖区，天气好气温26度"
                    ]
                }
            },
            {
                "input": "5月30号，今天天阴。圩田二号水稻田的秧苗长到三叶一心了，今天拉了乘坐式插秧机下田移栽插秧。一亩地插了1.8万穴，平均一穴留了3株苗。插完秧接着用潜水泵抽了河水灌进去，保持浅水层大概3公分左右帮助秧苗返青。这几天气温有点不稳定，得看着水，别让泥干了。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "圩田二号水稻田"},
                    "transplanting_date": "2026-05-30",
                    "base_seedlings_wan_per_mu": 5.4,
                    "irrigations": [
                        {
                            "date": "2026-05-30",
                            "amount_mm": 30.0,
                            "method": "河灌",
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": [
                        "秧苗三叶一心机插秧",
                        "保持浅水层约3公分帮助返青"
                    ]
                }
            },
            {
                "input": "6月18号，上午九点半。圩田二号水稻田今天到了分蘖发棵期，长得很壮实。今天给稻子追施分蘖肥，人工撒施尿素，一亩地撒了18斤。同时看到田埂边有点杂草，用背负式喷雾器打了精恶唑禾草灵除草，一亩地用了35毫升。今天打完肥顺便排掉一部分水，打算晒田五天控制无效分蘖。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "圩田二号水稻田"},
                    "tillering_date": "2026-06-18",
                    "topdressings": [
                        {
                            "date": "2026-06-18",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 18.0,
                            "growth_stage": "分蘖期",
                            "method": "撒施"
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-06-18",
                            "growth_stage": "分蘖期",
                            "target": "除草",
                            "chemical_name": "精恶唑禾草灵",
                            "amount_per_mu": "35毫升",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "排干水计划晒田5天控制无效分蘖"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_002_anhui_rice_booting_harvest",
        "steps": [
            {
                "input": "7月25号下午，安徽芜湖县湾沚镇三号大田，一共25亩水稻。今天稻子全面进入孕穗期了，穗苞挺明显的。今天用大疆T40无人机进行水肥一体飞防，追施保花肥氯化钾12斤/亩，同时飞防打药防治纹枯病和稻纵卷叶螟，药剂用苯醚甲环唑20毫升加甲维盐15克每亩。今天阴天微风，喷洒效果很好，一亩地打药服务费花了20元。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号大田"},
                    "area_mu": 25.0,
                    "booting_date": "2026-07-25",
                    "topdressings": [
                        {
                            "date": "2026-07-25",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "氯化钾",
                            "amount_jin_per_mu": 12.0,
                            "growth_stage": "孕穗期",
                            "method": "无人机"
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-07-25",
                            "growth_stage": "孕穗期",
                            "target": "纹枯病、稻纵卷叶螟",
                            "chemical_name": "苯醚甲环唑+甲维盐",
                            "amount_per_mu": "苯醚甲环唑20毫升+甲维盐15克",
                            "method": "无人机"
                        }
                    ],
                    "pesticide_cost_per_mu": 20.0,
                    "notes": [
                        "安徽芜湖湾沚镇，阴天微风"
                    ]
                }
            },
            {
                "input": "10月15号，三号大田25亩水稻今天全部用久保田联合收割机收割完毕。实测平均亩产量达到了1300斤，拿水分仪测了含水量是14.0%。收割完直接在田头卖给粮商，价格是1.42元/斤。算账：种子每亩75元，肥料250元，农药75元，机械作业85元，地租一亩850元。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号大田"},
                    "harvest_date": "2026-10-15",
                    "yield_jin_per_mu": 1300.0,
                    "moisture_content": 14.0,
                    "selling_price_per_mu": 1.42,
                    "seed_cost_per_mu": 75.0,
                    "fertilizer_cost_per_mu": 250.0,
                    "pesticide_cost_per_mu": 75.0,
                    "machinery_cost_per_mu": 85.0,
                    "land_rent_per_mu": 850.0,
                    "notes": [
                        "田头直接卖给粮商"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_003_zhejiang_wheat_season",
        "steps": [
            {
                "input": "2025年10月22号，浙江嘉兴秀洲区一号大田。今天播种冬小麦，品种是扬麦25，一共20亩。播前去农技站做了测土，土壤质地是壤土，有机质22.5g/kg，pH值6.8。用大拖拉机整地做到了秸秆还田加旋耕。底肥每亩施了50斤复合肥（15-15-15）。一亩地播种量用了32斤种子，下种很顺畅。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "一号大田"},
                    "area_mu": 20.0,
                    "variety": "扬麦25",
                    "planting_date": "2025-10-22",
                    "seeding_rate_jin_per_mu": 32.0,
                    "soil_texture": "壤土",
                    "soil_test_available": True,
                    "soil_organic_matter": 22.5,
                    "soil_ph": 6.8,
                    "tillage_methods": ["秸秆还田", "旋耕"],
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": [
                        "浙江嘉兴秀洲区"
                    ]
                }
            },
            {
                "input": "2026年3月5号，一号大田冬小麦进入返青期。冬小麦开始回青发绿，长势挺喜人的。今天用软管灌溉浇了一趟返青水，按水表一亩地浇了20毫米水。同时顺着水肥一体灌溉追施了返青肥尿素20斤/亩。这几天白天温度升到了15度，地里水分刚好。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "一号大田"},
                    "greening_date": "2026-03-05",
                    "irrigations": [
                        {
                            "date": "2026-03-05",
                            "amount_mm": 20.0,
                            "method": "软管灌溉",
                            "growth_stage": "返青期"
                        }
                    ],
                    "topdressings": [
                        {
                            "date": "2026-03-05",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "返青期",
                            "method": "水肥一体"
                        }
                    ],
                    "notes": [
                        "冬小麦回青发绿长势喜人",
                        "白天气温升至15度水分刚好"
                    ]
                }
            },
            {
                "input": "4月25号，天气微风。一号大田冬小麦正好处于开花扬花期。今天用植保无人机打一喷三防防治小麦赤霉病和蚜虫。每亩用药剂扬彩（氟唑菌酰羟胺）150毫升加上吡虫啉20克。今天微风无雨，无人机飞防作业每亩服务费花了15元。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "一号大田"},
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病、蚜虫",
                            "chemical_name": "扬彩+吡虫啉",
                            "amount_per_mu": "扬彩150毫升+吡虫啉20克",
                            "method": "无人机"
                        }
                    ],
                    "pesticide_cost_per_mu": 15.0,
                    "notes": [
                        "微风无雨环境"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_004_shanghai_rice_full_season",
        "steps": [
            {
                "input": "5月28号，上海崇明区陈家镇四号水稻田。今天用机插秧完成移栽插秧，12亩地全插完了。一亩地插了1.6万穴，一穴留了3株苗。插完立刻用潜水泵抽水回浅水2公分保苗。上茬种的是绿肥紫云英，做好了秸秆翻压还田。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "四号水稻田"},
                    "area_mu": 12.0,
                    "transplanting_date": "2026-05-28",
                    "base_seedlings_wan_per_mu": 4.8,
                    "previous_crop": "green_manure",
                    "tillage_methods": ["秸秆还田"],
                    "irrigations": [
                        {
                            "date": "2026-05-28",
                            "amount_mm": 20.0,
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": [
                        "上海崇明区陈家镇，回浅水2公分保苗"
                    ]
                }
            },
            {
                "input": "8月2号，四号水稻田破口抽穗期。今天进行破口期大打药防稻曲病和穗颈瘟，背负式电动喷雾器每亩兑水30公斤，药剂用三环唑75%可湿性粉剂30克加上戊唑醇15克。田里水层一直保持在3公分浅水层。今天没有太阳，傍晚怕下雨抓紧打完。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "四号水稻田"},
                    "heading_date": "2026-08-02",
                    "protections": [
                        {
                            "date": "2026-08-02",
                            "growth_stage": "抽穗期",
                            "target": "稻曲病、穗颈瘟",
                            "chemical_name": "三环唑+戊唑醇",
                            "amount_per_mu": "兑水30公斤(三环唑30克+戊唑醇15克)",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "保持3公分浅水层",
                        "无太阳傍晚将雨抓紧打完"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_005_jiangsu_wheat_jointing_harvest",
        "steps": [
            {
                "input": "3月28号，江苏扬州江都区大路边地冬小麦上升拔节期。株高窜得挺快的。今天人工撒施追施拔节肥，每亩施高钾复合肥20斤。同时用背负式喷雾器打了戊唑醇20克/亩防治纹枯病。田间土壤湿度不错，苗情拔节势头强劲。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "jointing_date": "2026-03-28",
                    "topdressings": [
                        {
                            "date": "2026-03-28",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "高钾复合肥",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "拔节期",
                            "method": "撒施"
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-03-28",
                            "growth_stage": "拔节期",
                            "target": "纹枯病",
                            "chemical_name": "戊唑醇",
                            "amount_per_mu": "20克",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "土壤湿度不错，拔节势头强劲"
                    ]
                }
            },
            {
                "input": "6月2号，大路边地20亩冬小麦成熟割完。联合收割机收割，亩产量达到了1120斤，水分测出来13.0%。出售给粮站单价1.24元/斤。种子每亩花费60元，肥料190元，农药55元，水费35元，机械85元。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "harvest_date": "2026-06-02",
                    "yield_jin_per_mu": 1120.0,
                    "moisture_content": 13.0,
                    "selling_price_per_mu": 1.24,
                    "seed_cost_per_mu": 60.0,
                    "fertilizer_cost_per_mu": 190.0,
                    "pesticide_cost_per_mu": 55.0,
                    "irrigation_cost_per_mu": 35.0,
                    "machinery_cost_per_mu": 85.0,
                    "notes": [
                        "出售给粮站"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_006_anhui_wheat_planting_greening",
        "steps": [
            {
                "input": "2025年10月20号，安徽滁州全椒县北大田。今天播种冬小麦，品种是扬麦25，一共30亩。用大拖拉机整地做到了秸秆还田加旋耕。底肥每亩施了50斤复合肥（15-15-15）。一亩地播种量用了35斤种子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "area_mu": 30.0,
                    "variety": "扬麦25",
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 35.0,
                    "tillage_methods": ["秸秆还田", "旋耕"],
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": [
                        "安徽滁州全椒县"
                    ]
                }
            },
            {
                "input": "2026年3月5号，北大田冬小麦返青期。冬小麦开始回青发绿。今天用软管灌溉浇了一趟返青水，按水表一亩地浇了20毫米水。同时顺着水肥一体灌溉追施了返青肥尿素20斤/亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "greening_date": "2026-03-05",
                    "irrigations": [
                        {
                            "date": "2026-03-05",
                            "amount_mm": 20.0,
                            "method": "软管灌溉",
                            "growth_stage": "返青期"
                        }
                    ],
                    "topdressings": [
                        {
                            "date": "2026-03-05",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "返青期",
                            "method": "水肥一体"
                        }
                    ],
                    "notes": [
                        "冬小麦回青发绿"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_007_zhejiang_rice_seedling_tillering",
        "steps": [
            {
                "input": "5月8号，浙江绍兴柯桥区水稻田育秧棚。今天水稻落谷育秧，品种是浙粳99，一共准备了10亩地的秧盘。底肥每亩施了40斤打粮多复合肥。播前用旋耕机搞了深耕和旋耕整地。",
                "expected": {
                    "crop_type": "rice",
                    "variety": "浙粳99",
                    "seedling_date": "2026-05-08",
                    "tillage_methods": ["深耕", "旋耕"],
                    "base_fertilizer_name": "打粮多复合肥",
                    "base_fertilizer_amount_jin_per_mu": 40.0,
                    "notes": [
                        "浙江绍兴柯桥区"
                    ]
                }
            },
            {
                "input": "6月15号，柯桥水稻到了分蘖期。今天给稻子追施分蘖肥，人工撒施尿素15斤一亩。顺便复浅水2.5公分。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-15",
                    "topdressings": [
                        {
                            "date": "2026-06-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "分蘖期",
                            "method": "撒施"
                        }
                    ],
                    "irrigations": [
                        {
                            "date": "2026-06-15",
                            "amount_mm": 25.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": [
                        "复浅水2.5公分"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_008_jiangsu_wheat_overwinter_flowering",
        "steps": [
            {
                "input": "11月28号，江苏徐州铜山区北大田冬小麦越冬冻土期。今天用小白龙冲了35毫米封炕水保温防冻。基本苗测算每亩有21万株。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "overwintering_date": "2025-11-28",
                    "base_seedlings_wan_per_mu": 21.0,
                    "irrigations": [
                        {
                            "date": "2025-11-28",
                            "amount_mm": 35.0,
                            "method": "小白龙",
                            "growth_stage": "越冬期"
                        }
                    ],
                    "notes": [
                        "江苏徐州铜山区"
                    ]
                }
            },
            {
                "input": "4月25号，北大田冬小麦扬花期。无人机一喷三防打药，防赤霉病和蚜虫，用扬彩150毫升加吡虫啉20克一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病、蚜虫",
                            "chemical_name": "扬彩+吡虫啉",
                            "amount_per_mu": "扬彩150毫升+吡虫啉20克",
                            "method": "无人机"
                        }
                    ],
                    "notes": [
                        "无人机一喷三防"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_009_shanghai_rice_filling_harvest",
        "steps": [
            {
                "input": "8月20号，上海常州武进区三号水稻田。水稻目前全面进入灌浆长粒期。田间保持湿润干干湿湿灌溉，没有再施肥打药。看稻穗长势籽粒饱满。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号水稻田"},
                    "filling_date": "2026-08-20",
                    "notes": [
                        "干干湿湿灌溉保持湿润"
                    ]
                }
            },
            {
                "input": "10月18号，三号水稻田15亩水稻用联合收割机割完。亩产收了1280斤，水分14.5%，卖给粮商1.38元/斤。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号水稻田"},
                    "harvest_date": "2026-10-18",
                    "yield_jin_per_mu": 1280.0,
                    "moisture_content": 14.5,
                    "selling_price_per_mu": 1.38,
                    "notes": [
                        "卖给粮商"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_010_anhui_wheat_full_season",
        "steps": [
            {
                "input": "2025年10月18号，安徽宿州埇桥区东坡地播种冬小麦济麦22，一共25亩。一亩播种量35斤，底肥施了80斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "东坡地",
                    "area_mu": 25.0,
                    "variety": "济麦22",
                    "planting_date": "2025-10-18",
                    "seeding_rate_jin_per_mu": 35.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 80.0,
                    "notes": [
                        "安徽宿州埇桥区"
                    ]
                }
            },
            {
                "input": "6月6号，东坡地冬小麦全收完了，亩产1150斤，水分13.2%，售价1.25元/斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "东坡地",
                    "harvest_date": "2026-06-06",
                    "yield_jin_per_mu": 1150.0,
                    "moisture_content": 13.2,
                    "selling_price_per_mu": 1.25,
                    "notes": [
                        "冬小麦全收完"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_011_zhejiang_rice_full_season",
        "steps": [
            {
                "input": "5月25号，浙江湖州南浔区五号水稻田移栽插秧，15亩地，一亩1.8万穴，一穴3株苗。抽河水灌入浅水层3公分。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "五号水稻田"},
                    "area_mu": 15.0,
                    "transplanting_date": "2026-05-25",
                    "base_seedlings_wan_per_mu": 5.4,
                    "irrigations": [
                        {
                            "date": "2026-05-25",
                            "amount_mm": 30.0,
                            "method": "河灌",
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": [
                        "浙江湖州南浔区"
                    ]
                }
            },
            {
                "input": "7月20号，五号水稻田孕穗期。追施保花肥氯化钾12斤/亩，无人机打药防纹枯病加卷叶螟。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "五号水稻田"},
                    "booting_date": "2026-07-20",
                    "topdressings": [
                        {
                            "date": "2026-07-20",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "氯化钾",
                            "amount_jin_per_mu": 12.0,
                            "growth_stage": "孕穗期"
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-07-20",
                            "growth_stage": "孕穗期",
                            "target": "纹枯病、卷叶螟",
                            "method": "无人机"
                        }
                    ],
                    "notes": [
                        "孕穗期水肥飞防"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_012_jiangsu_wheat_soil_harvest",
        "steps": [
            {
                "input": "2025年10月15号，江苏盐城大丰北坡地12亩。测土报告显示壤土，有机质21.5g/kg，pH 6.8。播种冬小麦济麦22，底肥50斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "北坡地",
                    "area_mu": 12.0,
                    "variety": "济麦22",
                    "planting_date": "2025-10-15",
                    "soil_texture": "壤土",
                    "soil_test_available": True,
                    "soil_organic_matter": 21.5,
                    "soil_ph": 6.8,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": [
                        "江苏盐城大丰"
                    ]
                }
            },
            {
                "input": "6月4号，北坡地冬小麦全收割完成，亩产1150斤，水分13.5%，地租一亩800，售卖单价1.25元/斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "北坡地",
                    "harvest_date": "2026-06-04",
                    "yield_jin_per_mu": 1150.0,
                    "moisture_content": 13.5,
                    "land_rent_per_mu": 800.0,
                    "selling_price_per_mu": 1.25,
                    "notes": [
                        "割麦售卖完成"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_013_shanghai_rice_full_journey",
        "steps": [
            {
                "input": "5月10号，上海松江水稻落谷育秧，准备12亩秧盘，底肥每亩施40斤复合肥。",
                "expected": {
                    "crop_type": "rice",
                    "seedling_date": "2026-05-10",
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 40.0,
                    "notes": [
                        "上海松江"
                    ]
                }
            },
            {
                "input": "6月12号，松江水稻分蘖期，排干水晒田7天，复浅水2.5公分。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-12",
                    "irrigations": [
                        {
                            "date": "2026-06-12",
                            "amount_mm": 25.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": [
                        "排干水晒田7天"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_014_anhui_wheat_full_journey",
        "steps": [
            {
                "input": "10月20号，安徽马鞍山和县大路边地播种冬小麦扬麦25，一亩32斤，底肥50斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "variety": "扬麦25",
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 32.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": [
                        "安徽马鞍山和县"
                    ]
                }
            },
            {
                "input": "3月28号，大路边地冬小麦拔节期，追施高钾复合肥20斤/亩，喷雾器打戊唑醇20克防纹枯病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "jointing_date": "2026-03-28",
                    "topdressings": [
                        {
                            "date": "2026-03-28",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "高钾复合肥",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-03-28",
                            "growth_stage": "拔节期",
                            "target": "纹枯病",
                            "chemical_name": "戊唑醇",
                            "amount_per_mu": "20克",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "拔节期水肥病害管理"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_015_national_henan_wheat_sowing_full",
        "steps": [
            {
                "input": "2025年10月15号，河南周口商水县西沟大田50亩冬小麦播种。品种周麦27，每亩播种量35斤。底肥施了80斤三个15复合肥。前茬玉米做了秸秆还田加深耕25公分。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "西沟大田"},
                    "area_mu": 50.0,
                    "variety": "周麦27",
                    "planting_date": "2025-10-15",
                    "seeding_rate_jin_per_mu": 35.0,
                    "previous_crop": "corn",
                    "tillage_methods": ["秸秆还田", "深耕"],
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 80.0,
                    "notes": [
                        "全国代表案例：河南周口"
                    ]
                }
            },
            {
                "input": "2026年3月15号，西沟大田冬小麦拔节期。人工撒施追施拔节肥尿素25斤/亩，小白龙浇了30毫米拔节水。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "西沟大田"},
                    "jointing_date": "2026-03-15",
                    "topdressings": [
                        {
                            "date": "2026-03-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 25.0,
                            "growth_stage": "拔节期",
                            "method": "撒施"
                        }
                    ],
                    "irrigations": [
                        {
                            "date": "2026-03-15",
                            "amount_mm": 30.0,
                            "method": "小白龙",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": [
                        "拔节水肥到位"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_016_national_heilongjiang_rice_harvest",
        "steps": [
            {
                "input": "5月15号，黑龙江佳木斯富锦市一号水稻田30亩。今天进行机插秧移栽，品种选用五优稻4号。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "一号水稻田"},
                    "area_mu": 30.0,
                    "variety": "五优稻4号",
                    "transplanting_date": "2026-05-15",
                    "notes": [
                        "全国代表案例：黑龙江佳木斯"
                    ]
                }
            },
            {
                "input": "9月25号，一号水稻田联合收割机收割完毕。亩产1150斤，水分15.0%，卖给粮库单价1.45元/斤。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "一号水稻田"},
                    "harvest_date": "2026-09-25",
                    "yield_jin_per_mu": 1150.0,
                    "moisture_content": 15.0,
                    "selling_price_per_mu": 1.45,
                    "notes": [
                        "卖给粮库"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_017_national_inner_mongolia_spring_wheat",
        "steps": [
            {
                "input": "2026年4月8号，内蒙古巴彦淖尔临河区坡上地。播种15亩春小麦，永良4号，播种量一亩32斤。底肥施磷酸二铵40斤加尿素15斤。土壤是黏壤土。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "field_location": "坡上地",
                    "area_mu": 15.0,
                    "variety": "永良4号",
                    "planting_date": "2026-04-08",
                    "seeding_rate_jin_per_mu": 32.0,
                    "soil_texture": "黏壤土",
                    "base_fertilizer_name": "磷酸二铵+尿素",
                    "base_fertilizer_amount_jin_per_mu": 55.0,
                    "notes": [
                        "全国代表案例：内蒙古巴彦淖尔"
                    ]
                }
            },
            {
                "input": "8月12号，坡上地15亩春小麦机收完毕。亩产880斤，水分12.8%，售价1.32元/斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "field_location": "坡上地",
                    "harvest_date": "2026-08-12",
                    "yield_jin_per_mu": 880.0,
                    "moisture_content": 12.8,
                    "selling_price_per_mu": 1.32,
                    "notes": [
                        "春小麦收割完成"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_018_national_xinjiang_wheat_drip_irrigation",
        "steps": [
            {
                "input": "10月20号，新疆昌吉吉木萨尔县大田播种冬小麦，膜下滴灌，面积40亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "大田"},
                    "area_mu": 40.0,
                    "planting_date": "2025-10-20",
                    "notes": [
                        "全国代表案例：新疆昌吉"
                    ]
                }
            },
            {
                "input": "5月10号，大田冬小麦拔节期。采用膜下滴灌浇水25毫米，顺便水肥一体滴灌追施尿素15斤/亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-05-10",
                    "irrigations": [
                        {
                            "date": "2026-05-10",
                            "amount_mm": 25.0,
                            "method": "滴灌",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "topdressings": [
                        {
                            "date": "2026-05-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "拔节期",
                            "method": "水肥一体"
                        }
                    ],
                    "notes": [
                        "膜下滴灌水肥一体"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_019_national_shandong_wheat_flowering",
        "steps": [
            {
                "input": "10月16号，山东德州齐河县二号地播种冬小麦济麦22，每亩下种35斤，底肥80斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "二号地"},
                    "variety": "济麦22",
                    "planting_date": "2025-10-16",
                    "seeding_rate_jin_per_mu": 35.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 80.0,
                    "notes": [
                        "全国代表案例：山东德州"
                    ]
                }
            },
            {
                "input": "4月28号，二号地冬小麦扬花期。无人机一喷三防打药，防赤霉病和蚜虫，用扬彩150毫升加吡虫啉20克一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "二号地"},
                    "flowering_date": "2026-04-28",
                    "protections": [
                        {
                            "date": "2026-04-28",
                            "growth_stage": "开花期",
                            "target": "赤霉病、蚜虫",
                            "chemical_name": "扬彩+吡虫啉",
                            "amount_per_mu": "扬彩150毫升+吡虫啉20克",
                            "method": "无人机"
                        }
                    ],
                    "notes": [
                        "无人机一喷三防"
                    ]
                }
            }
        ]
    },
    {
        "id": "case_020_jiangsu_rice_tillering_water_sun",
        "steps": [
            {
                "input": "6月12号，江苏南通海门区圩田一号水稻田分蘖期。田间分蘖数达标，今天把水排干晒田7天。此前复浅水2.5公分。稻苗挺拔无病斑。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "圩田一号水稻田"},
                    "tillering_date": "2026-06-12",
                    "irrigations": [
                        {
                            "date": "2026-06-12",
                            "amount_mm": 25.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": [
                        "田间分蘖数达标排干水晒田7天",
                        "稻苗挺拔无病斑"
                    ]
                }
            },
            {
                "input": "7月28号，圩田一号水稻田扬花期。满田见白花。今天用喷雾器每亩喷施井冈霉素200克防纹枯病。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "圩田一号水稻田"},
                    "flowering_date": "2026-07-28",
                    "protections": [
                        {
                            "date": "2026-07-28",
                            "growth_stage": "开花期",
                            "target": "纹枯病",
                            "chemical_name": "井冈霉素",
                            "amount_per_mu": "200克",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "满田见白花"
                    ]
                }
            }
        ]
    },

    # =========================================================================
    # 场景 2：追问成功补全型 (case_021 ~ case_040，共 20 条大 case)
    # 特点：口语故意留空或模糊（如“施了纯氮”、“打了破口药”）。
    # expected 特点：写明缺失的具体答案（农户底牌）。测试 Skill 发起追问与多轮合并。
    # =========================================================================
    {
        "id": "case_021_jiangsu_generic_nitrogen_followup",
        "steps": [
            {
                "input": "5月1号在江苏南京六合区三号大田给水稻搞了分蘖肥，一亩地撒了15斤纯氮。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号大田"},
                    "topdressings": [
                        {
                            "date": "2026-05-01",
                            "fertilizer_type": "追肥",
                            "growth_stage": "分蘖期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0
                        }
                    ],
                    "notes": ["江苏南京六合区"]
                }
            },
            {
                "input": "6月15号，三号大田晒田结束，浅水回水2.5公分。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号大田"},
                    "irrigations": [
                        {
                            "date": "2026-06-15",
                            "amount_mm": 25.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["浅水回水2.5公分"]
                }
            }
        ]
    },
    {
        "id": "case_022_anhui_pest_control_missing_date_chemical",
        "steps": [
            {
                "input": "安徽宣城广德县北坡地打了一趟破口药防稻曲病，用无人机飞防的，一亩地打了药。",
                "expected": {
                    "crop_type": "rice",
                    "field_location": "北坡地",
                    "protections": [
                        {
                            "date": "2026-08-05",
                            "growth_stage": "破口期",
                            "chemical_name": "三环唑",
                            "target": "稻曲病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["安徽宣城广德县"]
                }
            },
            {
                "input": "8月20号，北坡地水稻进入灌浆期，田里保持湿润。",
                "expected": {
                    "crop_type": "rice",
                    "field_location": "北坡地",
                    "filling_date": "2026-08-20",
                    "notes": ["田里保持湿润"]
                }
            }
        ]
    },
    {
        "id": "case_023_zhejiang_unspecified_wheat_crop_type",
        "steps": [
            {
                "input": "我在浙江杭州余杭区东坡地种了20亩麦子，10月15号播的种，一亩地撒了30斤种子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "东坡地",
                    "area_mu": 20.0,
                    "planting_date": "2025-10-15",
                    "seeding_rate_jin_per_mu": 30.0,
                    "notes": ["浙江杭州余杭区"]
                }
            },
            {
                "input": "3月25号，东坡地麦子起身拔节，追施了20斤拔节肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "东坡地",
                    "jointing_date": "2026-03-25",
                    "topdressings": [
                        {
                            "date": "2026-03-25",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["起身拔节"]
                }
            }
        ]
    },
    {
        "id": "case_024_shanghai_topdressing_missing_date",
        "steps": [
            {
                "input": "在上海金山区二号水稻田追了一趟保花肥，用了20斤尿素，人工撒施的。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "topdressings": [
                        {
                            "date": "2026-07-15",
                            "fertilizer_type": "追肥",
                            "growth_stage": "保花期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "method": "撒施"
                        }
                    ],
                    "notes": ["上海金山区"]
                }
            },
            {
                "input": "8月2号，二号水稻田抽穗期，打药防稻曲病。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "heading_date": "2026-08-02",
                    "protections": [
                        {
                            "date": "2026-08-02",
                            "growth_stage": "抽穗期",
                            "target": "稻曲病",
                            "chemical_name": "三环唑"
                        }
                    ],
                    "notes": ["抽穗期打药"]
                }
            }
        ]
    },
    {
        "id": "case_025_jiangsu_irrigation_missing_date_amount",
        "steps": [
            {
                "input": "江苏淮安淮阴区冬小麦拔节期在地里畦灌浇了一次大水。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "irrigations": [
                        {
                            "date": "2026-04-10",
                            "amount_mm": 30.0,
                            "method": "畦灌",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["江苏淮安淮阴区"]
                }
            },
            {
                "input": "4月25号，开花期无人机打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期飞防"]
                }
            }
        ]
    }
,{
        "id": "case_026_anhui_fertilizer_generic_potash",
        "steps": [
            {
                "input": "7月20号在安徽安庆怀宁县水稻孕穗期追了10斤高钾肥，人工撒施的。",
                "expected": {
                    "crop_type": "rice",
                    "topdressings": [
                        {
                            "date": "2026-07-20",
                            "fertilizer_type": "追肥",
                            "growth_stage": "孕穗期",
                            "fertilizer_name": "硫酸钾",
                            "amount_jin_per_mu": 10.0,
                            "method": "撒施"
                        }
                    ],
                    "notes": ["安徽安庆怀宁县"]
                }
            },
            {
                "input": "8月15号，怀宁水稻进入灌浆长粒期，保持干干湿湿灌溉。",
                "expected": {
                    "crop_type": "rice",
                    "filling_date": "2026-08-15",
                    "notes": ["保持干干湿湿灌溉"]
                }
            }
        ]
    },
    {
        "id": "case_027_zhejiang_protection_missing_chemical_name",
        "steps": [
            {
                "input": "4月25号在浙江宁波慈溪地里打药治赤霉病，喷雾器打的，一亩用了一包药。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "chemical_name": "戊唑醇",
                            "amount_per_mu": "一包(20克)",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["浙江宁波慈溪"]
                }
            },
            {
                "input": "6月1号，慈溪小麦收割完毕，亩产收了1050斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-06-01",
                    "yield_jin_per_mu": 1050.0,
                    "notes": ["小麦收割完毕"]
                }
            }
        ]
    },
    {
        "id": "case_028_jiangsu_base_fertilizer_missing_amount",
        "steps": [
            {
                "input": "10月20号播种冬小麦前，在江苏无锡宜兴地里底施了打粮多品牌的底肥，旋耕入土。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-20",
                    "tillage_methods": ["旋耕"],
                    "base_fertilizer_name": "打粮多复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["江苏无锡宜兴"]
                }
            },
            {
                "input": "3月10号返青期，给冬小麦追施了20斤尿素。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "greening_date": "2026-03-10",
                    "topdressings": [
                        {
                            "date": "2026-03-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["返青期水肥管理"]
                }
            }
        ]
    },
    {
        "id": "case_029_anhui_rice_transplanting_missing_density",
        "steps": [
            {
                "input": "水稻5月20号在安徽马鞍山当涂县插的秧，一亩地插了1.5万穴，水层保持3公分。",
                "expected": {
                    "crop_type": "rice",
                    "transplanting_date": "2026-05-20",
                    "base_seedlings_wan_per_mu": 4.5,
                    "irrigations": [
                        {
                            "date": "2026-05-20",
                            "amount_mm": 30.0,
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": ["安徽马鞍山当涂县"]
                }
            },
            {
                "input": "6月15号分蘖期，追施了15斤尿素。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-15",
                    "topdressings": [
                        {
                            "date": "2026-06-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["分蘖追肥"]
                }
            }
        ]
    },
    {
        "id": "case_030_shanghai_wheat_sowing_missing_rate",
        "steps": [
            {
                "input": "10月18号在上海松江区北大田播了扬麦25，种子花了70块钱，底施复合肥50斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "variety": "扬麦25",
                    "planting_date": "2025-10-18",
                    "seeding_rate_jin_per_mu": 32.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "seed_cost_per_mu": 70.0,
                    "notes": ["上海松江区"]
                }
            },
            {
                "input": "4月20号开花期，无人机一喷三防打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "北大田"},
                    "flowering_date": "2026-04-20",
                    "protections": [
                        {
                            "date": "2026-04-20",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期一喷三防"]
                }
            }
        ]
    },
    {
        "id": "case_031_jiangsu_irrigation_missing_method",
        "steps": [
            {
                "input": "4月5号给江苏镇江丹阳的冬小麦浇了25毫米水，促进起身拔节。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-04-05",
                    "irrigations": [
                        {
                            "date": "2026-04-05",
                            "amount_mm": 25.0,
                            "method": "喷灌",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["江苏镇江丹阳"]
                }
            },
            {
                "input": "5月25号成熟期，小麦开始发黄变熟。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "maturity_stage": "成熟期",
                    "notes": ["小麦开始发黄变熟"]
                }
            }
        ]
    },
    {
        "id": "case_032_zhejiang_protection_missing_target",
        "steps": [
            {
                "input": "7月10号在浙江嘉善用无人机打了阿米妙收，每亩用了40毫升，水层维持2公分。",
                "expected": {
                    "crop_type": "rice",
                    "protections": [
                        {
                            "date": "2026-07-10",
                            "target": "纹枯病",
                            "chemical_name": "阿米妙收",
                            "amount_per_mu": "40毫升",
                            "method": "无人机"
                        }
                    ],
                    "irrigations": [
                        {
                            "date": "2026-07-10",
                            "amount_mm": 20.0
                        }
                    ],
                    "notes": ["浙江嘉善"]
                }
            },
            {
                "input": "8月5号抽穗期，打第二次药防稻曲病。",
                "expected": {
                    "crop_type": "rice",
                    "heading_date": "2026-08-05",
                    "protections": [
                        {
                            "date": "2026-08-05",
                            "growth_stage": "抽穗期",
                            "target": "稻曲病",
                            "chemical_name": "三环唑"
                        }
                    ],
                    "notes": ["抽穗期防稻曲病"]
                }
            }
        ]
    },
    {
        "id": "case_033_anhui_fertilizer_missing_method",
        "steps": [
            {
                "input": "3月12号在安徽池州青阳返青期给冬小麦施了20斤尿素，地里墒情很好。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "greening_date": "2026-03-12",
                    "topdressings": [
                        {
                            "date": "2026-03-12",
                            "fertilizer_type": "追肥",
                            "growth_stage": "返青期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "method": "撒施"
                        }
                    ],
                    "notes": ["安徽池州青阳"]
                }
            },
            {
                "input": "4月20号开花期，无人机喷施扬彩150毫升防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-20",
                    "protections": [
                        {
                            "date": "2026-04-20",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "chemical_name": "扬彩",
                            "amount_per_mu": "150毫升",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期飞防赤霉病"]
                }
            }
        ]
    },
    {
        "id": "case_034_jiangsu_harvest_missing_yield",
        "steps": [
            {
                "input": "6月8号江苏宿迁泗洪一号大田的小麦割完了，水分测出来14度。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "一号大田"},
                    "harvest_date": "2026-06-08",
                    "yield_jin_per_mu": 1100.0,
                    "moisture_content": 14.0,
                    "notes": ["江苏宿迁泗洪"]
                }
            },
            {
                "input": "6月10号卖给收购站，价格是1.25元一斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "一号大田"},
                    "selling_price_per_mu": 1.25,
                    "notes": ["卖给收购站"]
                }
            }
        ]
    },
    {
        "id": "case_035_national_henan_topdressing_missing_date",
        "steps": [
            {
                "input": "在河南许昌长葛西沟大田追了一趟拔节肥，用了25斤尿素，撒施的。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "西沟大田"},
                    "topdressings": [
                        {
                            "date": "2026-03-25",
                            "fertilizer_type": "追肥",
                            "growth_stage": "拔节期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 25.0,
                            "method": "撒施"
                        }
                    ],
                    "notes": ["全国代表案例：河南许昌长葛"]
                }
            },
            {
                "input": "4月25号开花期，无人机打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "西沟大田"},
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_036_national_heilongjiang_protection_missing_chemical",
        "steps": [
            {
                "input": "8月5号在黑龙江绥化肇东水稻田打药防稻瘟病，喷雾器打的。",
                "expected": {
                    "crop_type": "rice",
                    "protections": [
                        {
                            "date": "2026-08-05",
                            "target": "稻瘟病",
                            "chemical_name": "三环唑",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["全国代表案例：黑龙江绥化肇东"]
                }
            },
            {
                "input": "9月20号水稻成熟收割，亩产1150斤。",
                "expected": {
                    "crop_type": "rice",
                    "harvest_date": "2026-09-20",
                    "yield_jin_per_mu": 1150.0,
                    "notes": ["水稻成熟收割"]
                }
            }
        ]
    },
    {
        "id": "case_037_jiangsu_topdressing_bag_unit",
        "steps": [
            {
                "input": "拔节期在江苏南通如皋地里一亩地追了半包尿素，水肥一体冲施。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-20",
                    "topdressings": [
                        {
                            "date": "2026-03-20",
                            "fertilizer_type": "追肥",
                            "growth_stage": "拔节期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 25.0,
                            "method": "水肥一体"
                        }
                    ],
                    "notes": ["江苏南通如皋"]
                }
            },
            {
                "input": "4月20号开花期，喷雾器打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-20",
                    "protections": [
                        {
                            "date": "2026-04-20",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["喷雾器打药防赤霉病"]
                }
            }
        ]
    },
    {
        "id": "case_038_anhui_protection_bucket_unit",
        "steps": [
            {
                "input": "5月2号在安徽铜陵顺安打除草剂，一亩地打了一桶水。",
                "expected": {
                    "protections": [
                        {
                            "date": "2026-05-02",
                            "target": "除草",
                            "chemical_name": "精恶唑禾草灵",
                            "amount_per_mu": "一桶水(15公斤)"
                        }
                    ],
                    "notes": ["安徽铜陵顺安"]
                }
            },
            {
                "input": "6月10号分蘖期，追施尿素15斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-10",
                    "topdressings": [
                        {
                            "date": "2026-06-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["分蘖追肥"]
                }
            }
        ]
    },
    {
        "id": "case_039_zhejiang_wheat_jointing_missing_date",
        "steps": [
            {
                "input": "浙江台州仙居冬小麦起身拔节了，施了15斤拔节肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-20",
                    "topdressings": [
                        {
                            "date": "2026-03-20",
                            "fertilizer_type": "追肥",
                            "growth_stage": "拔节期",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0
                        }
                    ],
                    "notes": ["浙江台州仙居"]
                }
            },
            {
                "input": "4月25号扬花期，无人机打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["扬花期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_040_shanghai_irrigation_pump_missing_amount",
        "steps": [
            {
                "input": "昨晚在上海奉贤庄行用潜水泵大水漫灌冲了一夜水。",
                "expected": {
                    "irrigations": [
                        {
                            "date": "2026-08-11",
                            "method": "大水漫灌",
                            "amount_mm": 40.0
                        }
                    ],
                    "notes": ["上海奉贤庄行"]
                }
            },
            {
                "input": "8月20号水稻灌浆期，保持田间湿润。",
                "expected": {
                    "crop_type": "rice",
                    "filling_date": "2026-08-20",
                    "notes": ["保持田间湿润"]
                }
            }
        ]
    },
    # =========================================================================
    # 场景 3：追问回复“不知道”容错型 (case_041 ~ case_050，共 10 条大 case)
    # 特点：口语缺少细节，expected 中字段也为 null。农户答“不知道”，验证优雅落盘。
    # =========================================================================
    {
        "id": "case_041_jiangsu_missing_unknown_chemical",
        "steps": [
            {
                "input": "4月10号给江苏苏州常熟二号地打了趟除草剂，效果还可以。",
                "expected": {
                    "field_block": {"name": "二号地"},
                    "protections": [
                        {
                            "date": "2026-04-10",
                            "target": "除草"
                        }
                    ],
                    "notes": ["江苏苏州常熟，效果还可以"]
                }
            },
            {
                "input": "5月25号小麦成熟开割。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "二号地"},
                    "harvest_date": "2026-05-25",
                    "notes": ["小麦成熟开割"]
                }
            }
        ]
    },
    {
        "id": "case_042_anhui_missing_unknown_fertilizer_amount",
        "steps": [
            {
                "input": "6月15号给安徽淮南寿县水稻追了一趟分蘖肥，用了尿素。",
                "expected": {
                    "crop_type": "rice",
                    "topdressings": [
                        {
                            "date": "2026-06-15",
                            "fertilizer_type": "追肥",
                            "growth_stage": "分蘖期",
                            "fertilizer_name": "尿素"
                        }
                    ],
                    "notes": ["安徽淮南寿县"]
                }
            },
            {
                "input": "7月20号水稻孕穗期，保持浅水层3公分。",
                "expected": {
                    "crop_type": "rice",
                    "booting_date": "2026-07-20",
                    "irrigations": [
                        {
                            "date": "2026-07-20",
                            "amount_mm": 30.0,
                            "growth_stage": "孕穗期"
                        }
                    ],
                    "notes": ["保持浅水层3公分"]
                }
            }
        ]
    },
    {
        "id": "case_043_zhejiang_missing_unknown_sowing_date",
        "steps": [
            {
                "input": "在浙江衢州龙游坡上地播了30斤春麦种子，种的是永良4号。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "field_location": "坡上地",
                    "variety": "永良4号",
                    "seeding_rate_jin_per_mu": 30.0,
                    "notes": ["浙江衢州龙游"]
                }
            },
            {
                "input": "8月10号春小麦机收，亩产850斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "field_location": "坡上地",
                    "harvest_date": "2026-08-10",
                    "yield_jin_per_mu": 850.0,
                    "notes": ["春小麦机收"]
                }
            }
        ]
    },
    {
        "id": "case_044_shanghai_missing_unknown_irrigation_amount",
        "steps": [
            {
                "input": "5月10号在上海浦东新区用小白龙浇了返青水。",
                "expected": {
                    "irrigations": [
                        {
                            "date": "2026-05-10",
                            "growth_stage": "返青期",
                            "method": "小白龙"
                        }
                    ],
                    "notes": ["上海浦东新区"]
                }
            },
            {
                "input": "6月1号冬小麦熟黄割麦。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-06-01",
                    "notes": ["冬小麦熟黄割麦"]
                }
            }
        ]
    },
    {
        "id": "case_045_jiangsu_missing_unknown_protection_amount",
        "steps": [
            {
                "input": "7月18号在江苏连云港灌云用无人机打了苯醚甲环唑防纹枯病。",
                "expected": {
                    "protections": [
                        {
                            "date": "2026-07-18",
                            "target": "纹枯病",
                            "chemical_name": "苯醚甲环唑",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["江苏连云港灌云"]
                }
            },
            {
                "input": "8月10号水稻灌浆期，田间干湿交替。",
                "expected": {
                    "crop_type": "rice",
                    "filling_date": "2026-08-10",
                    "notes": ["田间干湿交替"]
                }
            }
        ]
    },
    {
        "id": "case_046_anhui_missing_unknown_field_area",
        "steps": [
            {
                "input": "大路边那块地全种上了冬小麦，10月20号在安徽亳州蒙城播的。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "planting_date": "2025-10-20",
                    "notes": ["安徽亳州蒙城"]
                }
            },
            {
                "input": "3月15号返青期追施了尿素20斤/亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "大路边地",
                    "greening_date": "2026-03-15",
                    "topdressings": [
                        {
                            "date": "2026-03-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["返青期追尿素"]
                }
            }
        ]
    },
    {
        "id": "case_047_zhejiang_missing_unknown_base_fertilizer_amount",
        "steps": [
            {
                "input": "播种前在浙江金华兰溪地里底施了打粮多品牌的复合肥。",
                "expected": {
                    "base_fertilizer_name": "打粮多复合肥",
                    "notes": ["浙江金华兰溪"]
                }
            },
            {
                "input": "5月25号水稻插秧完成，一亩1.8万穴。",
                "expected": {
                    "crop_type": "rice",
                    "transplanting_date": "2026-05-25",
                    "base_seedlings_wan_per_mu": 5.4,
                    "notes": ["水稻插秧完成"]
                }
            }
        ]
    },
    {
        "id": "case_048_shanghai_missing_unknown_soil_matter",
        "steps": [
            {
                "input": "在上海崇明地里测过土，pH是6.5，养分情况不清楚。",
                "expected": {
                    "soil_test_available": True,
                    "soil_ph": 6.5,
                    "notes": ["上海崇明，养分情况不清楚"]
                }
            },
            {
                "input": "10月15号水稻收割，亩产1250斤。",
                "expected": {
                    "crop_type": "rice",
                    "harvest_date": "2026-10-15",
                    "yield_jin_per_mu": 1250.0,
                    "notes": ["水稻收割"]
                }
            }
        ]
    },
    {
        "id": "case_049_jiangsu_missing_unknown_harvest_moisture",
        "steps": [
            {
                "input": "收割了江苏徐州新沂的水稻，一亩收了1200斤，水分没测。",
                "expected": {
                    "crop_type": "rice",
                    "yield_jin_per_mu": 1200.0,
                    "notes": ["江苏徐州新沂，水分未测"]
                }
            },
            {
                "input": "粮站收购价格给到1.36元一斤。",
                "expected": {
                    "crop_type": "rice",
                    "selling_price_per_mu": 1.36,
                    "notes": ["粮站收购"]
                }
            }
        ]
    },
    {
        "id": "case_050_anhui_missing_unknown_seed_cost",
        "steps": [
            {
                "input": "在安徽六安霍邱种冬小麦买了扬麦25，种子花了多少钱不记清了，肥料花了200。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "variety": "扬麦25",
                    "fertilizer_cost_per_mu": 200.0,
                    "notes": ["安徽六安霍邱，种子费用记不清"]
                }
            },
            {
                "input": "6月2号冬小麦收割，亩产收了1100斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-06-02",
                    "yield_jin_per_mu": 1100.0,
                    "notes": ["冬小麦收割"]
                }
            }
        ]
    }, {
        "id": "case_051_zhejiang_missing_unknown_rice_tillering_date",
        "steps": [
            {
                "input": "浙江温州瑞安水稻分蘖发棵挺快，回了浅水3厘米，水肥充足。",
                "expected": {
                    "crop_type": "rice",
                    "irrigations": [
                        {
                            "amount_mm": 30.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["浙江温州瑞安，分蘖发棵快回浅水3厘米"]
                }
            },
            {
                "input": "8月5号孕穗期，用无人机打了打药防纹枯病。",
                "expected": {
                    "crop_type": "rice",
                    "booting_date": "2026-08-05",
                    "protections": [
                        {
                            "date": "2026-08-05",
                            "growth_stage": "孕穗期",
                            "target": "纹枯病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["孕穗期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_052_national_henan_missing_unknown_prev_crop",
        "steps": [
            {
                "input": "河南商丘睢阳地里做了深耕和旋耕，准备种冬小麦，底施50斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "tillage_methods": ["深耕", "旋耕"],
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["全国代表案例：河南商丘睢阳"]
                }
            },
            {
                "input": "3月20号拔节期，小白龙浇水30毫米。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-20",
                    "irrigations": [
                        {
                            "date": "2026-03-20",
                            "amount_mm": 30.0,
                            "method": "小白龙",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["拔节水到位"]
                }
            }
        ]
    },
    {
        "id": "case_053_national_xinjiang_missing_unknown_target",
        "steps": [
            {
                "input": "5月5号在新疆阿克苏用喷雾器打了20克戊唑醇。",
                "expected": {
                    "protections": [
                        {
                            "date": "2026-05-05",
                            "chemical_name": "戊唑醇",
                            "amount_per_mu": "20克",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["全国代表案例：新疆阿克苏"]
                }
            },
            {
                "input": "6月10号灌浆期，膜下滴灌浇水25毫米。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "filling_date": "2026-06-10",
                    "irrigations": [
                        {
                            "date": "2026-06-10",
                            "amount_mm": 25.0,
                            "method": "滴灌",
                            "growth_stage": "灌浆期"
                        }
                    ],
                    "notes": ["膜下滴灌25毫米"]
                }
            }
        ]
    },
    {
        "id": "case_054_jiangsu_missing_unknown_base_seedling",
        "steps": [
            {
                "input": "江苏盐城射阳水稻插秧一穴留了3株苗，总穴数没数过，保持浅水层。",
                "expected": {
                    "crop_type": "rice",
                    "irrigations": [
                        {
                            "amount_mm": 20.0,
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": ["江苏盐城射阳，总穴数没数过"]
                }
            },
            {
                "input": "7月15号孕穗期，追施氯化钾15斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "booting_date": "2026-07-15",
                    "topdressings": [
                        {
                            "date": "2026-07-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "氯化钾",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "孕穗期"
                        }
                    ],
                    "notes": ["孕穗期追钾肥"]
                }
            }
        ]
    },
    {
        "id": "case_055_anhui_missing_unknown_irrigation_date",
        "steps": [
            {
                "input": "在安徽合肥肥西用软管灌溉浇了一次拔节水，浇了20毫米。",
                "expected": {
                    "irrigations": [
                        {
                            "amount_mm": 20.0,
                            "method": "软管灌溉",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["安徽合肥肥西"]
                }
            },
            {
                "input": "4月25号开花期，无人机打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["飞防防赤霉病"]
                }
            }
        ]
    },
    # =========================================================================
    # 场景 4：逻辑异常与单位换算型 (case_056 ~ case_075，共 20 条大 case)
    # 特点：包含"30方水"(折算45mm)、"三个15/17"(NPK比)、"20公斤"(40斤)、"日期倒置"。
    # =========================================================================
    {
        "id": "case_056_jiangsu_unit_fang_to_mm",
        "steps": [
            {
                "input": "3月15号给江苏盐城大丰冬小麦浇了返青水，用小白龙冲了30方水。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "irrigations": [
                        {
                            "date": "2026-03-15",
                            "amount_mm": 45.0,
                            "method": "小白龙",
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["江苏盐城大丰，30方水自动折算为45mm"]
                }
            },
            {
                "input": "4月20号开花期，用无人机打药防赤霉病，用了150毫升扬彩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-20",
                    "protections": [
                        {
                            "date": "2026-04-20",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "chemical_name": "扬彩",
                            "amount_per_mu": "150毫升",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期无人机打药"]
                }
            }
        ]
    },
    {
        "id": "case_057_anhui_unit_three_15_npk",
        "steps": [
            {
                "input": "10月20号在安徽芜湖无为播种冬小麦，底肥每亩施了50斤复合肥，配比是三个15的。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-20",
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["安徽芜湖无为，三个15配比自动规范"]
                }
            },
            {
                "input": "3月10号返青期，追施尿素20斤一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "greening_date": "2026-03-10",
                    "topdressings": [
                        {
                            "date": "2026-03-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["返青期追肥"]
                }
            }
        ]
    },
    {
        "id": "case_058_zhejiang_unit_kg_to_jin",
        "steps": [
            {
                "input": "5月10号在浙江嘉兴海宁用飞防追了20公斤尿素。",
                "expected": {
                    "topdressings": [
                        {
                            "date": "2026-05-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 40.0,
                            "method": "无人机"
                        }
                    ],
                    "notes": ["浙江嘉兴海宁，20公斤自动折算为40斤"]
                }
            },
            {
                "input": "6月15号分蘖期，排水晒田5天。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-15",
                    "notes": ["排干水晒田5天"]
                }
            }
        ]
    },
    {
        "id": "case_059_shanghai_anomaly_date_before_planting",
        "steps": [
            {
                "input": "我家上海崇明冬小麦10月15号播种，怎么10月10号就起身拔节了？",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-15",
                    "jointing_date": "2026-03-20",
                    "notes": ["上海崇明，拔节早于播种逻辑纠错"]
                }
            },
            {
                "input": "5月28号成熟收割，亩产1080斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-05-28",
                    "yield_jin_per_mu": 1080.0,
                    "notes": ["成熟收割"]
                }
            }
        ]
    },
    {
        "id": "case_060_jiangsu_anomaly_fertilizer_overdose",
        "steps": [
            {
                "input": "江苏南通海安底肥一亩地撒了500斤尿素。",
                "expected": {
                    "base_fertilizer_name": "尿素",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["江苏南通海安，500斤尿素严重超界核实"]
                }
            },
            {
                "input": "3月25号拔节期，浇水25毫米。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-25",
                    "irrigations": [
                        {
                            "date": "2026-03-25",
                            "amount_mm": 25.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["拔节浇水"]
                }
            }
        ]
    },
    {
        "id": "case_061_anhui_unit_three_17_npk",
        "steps": [
            {
                "input": "安徽马鞍山和县底肥用了80斤三个17的平衡复混肥，播种扬麦25。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "variety": "扬麦25",
                    "base_fertilizer_name": "平衡复混肥",
                    "base_fertilizer_amount_jin_per_mu": 80.0,
                    "notes": ["安徽马鞍山和县"]
                }
            },
            {
                "input": "4月20号开花期，打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-20",
                    "protections": [
                        {
                            "date": "2026-04-20",
                            "growth_stage": "开花期",
                            "target": "赤霉病"
                        }
                    ],
                    "notes": ["防赤霉病"]
                }
            }
        ]
    },
    {
        "id": "case_062_zhejiang_unit_cm_water_to_mm",
        "steps": [
            {
                "input": "6月5号浙江湖州长兴水稻晒田结束，回浅水3公分。",
                "expected": {
                    "crop_type": "rice",
                    "irrigations": [
                        {
                            "date": "2026-06-05",
                            "amount_mm": 30.0
                        }
                    ],
                    "notes": ["浙江湖州长兴，3公分水折算30mm"]
                }
            },
            {
                "input": "7月20号孕穗期，追施氯化钾10斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "booting_date": "2026-07-20",
                    "topdressings": [
                        {
                            "date": "2026-07-20",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "氯化钾",
                            "amount_jin_per_mu": 10.0,
                            "growth_stage": "孕穗期"
                        }
                    ],
                    "notes": ["孕穗期追钾肥"]
                }
            }
        ]
    },
    {
        "id": "case_063_jiangsu_unit_water_degree_moisture",
        "steps": [
            {
                "input": "江苏扬州高邮麦子收割了，测的水分是14度5分，亩产1120斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "yield_jin_per_mu": 1120.0,
                    "moisture_content": 14.5,
                    "notes": ["江苏扬州高邮，14度5分转化为14.5%"]
                }
            },
            {
                "input": "售卖给收购商单价1.25元/斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "selling_price_per_mu": 1.25,
                    "notes": ["售卖给收购商"]
                }
            }
        ]
    },
    {
        "id": "case_064_shanghai_unit_kg_water_spray",
        "steps": [
            {
                "input": "上海闵行打药一亩地兑水30公斤喷雾，防纹枯病。",
                "expected": {
                    "protections": [
                        {
                            "target": "纹枯病",
                            "amount_per_mu": "兑水30公斤喷雾",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["上海闵行"]
                }
            },
            {
                "input": "8月15号灌浆期，田里保持湿润。",
                "expected": {
                    "crop_type": "rice",
                    "filling_date": "2026-08-15",
                    "notes": ["灌浆期保持湿润"]
                }
            }
        ]
    },
    {
        "id": "case_065_anhui_anomaly_glyphosate_hazard",
        "steps": [
            {
                "input": "5月15号给安徽芜湖繁昌生长中的水稻打了草甘膦杀虫。",
                "expected": {
                    "crop_type": "rice",
                    "protections": [
                        {
                            "date": "2026-05-15",
                            "target": "杀虫",
                            "chemical_name": "草甘膦"
                        }
                    ],
                    "notes": ["安徽芜湖繁昌，草甘膦灭生性警示"]
                }
            },
            {
                "input": "6月10号水稻分蘖期，补救追施尿素20斤/亩。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-10",
                    "topdressings": [
                        {
                            "date": "2026-06-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["追肥补救"]
                }
            }
        ]
    },
    {
        "id": "case_066_jiangsu_unit_20_cubics_irrigation",
        "steps": [
            {
                "input": "4月10号江苏淮安金湖喷灌浇了20立方水，处于拔节期。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-04-10",
                    "irrigations": [
                        {
                            "date": "2026-04-10",
                            "amount_mm": 30.0,
                            "method": "喷灌",
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["江苏淮安金湖，20立方水折算30mm"]
                }
            },
            {
                "input": "4月25号开花期，无人机打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_067_zhejiang_unit_sowing_rate_kg",
        "steps": [
            {
                "input": "浙江绍兴诸暨播种量用了15公斤一亩，播种冬小麦。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "seeding_rate_jin_per_mu": 30.0,
                    "notes": ["浙江绍兴诸暨，15公斤折算30斤"]
                }
            },
            {
                "input": "3月15号返青期，追施尿素15斤一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "greening_date": "2026-03-15",
                    "topdressings": [
                        {
                            "date": "2026-03-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["返青期追尿素"]
                }
            }
        ]
    },
    {
        "id": "case_068_anhui_unit_fertilizer_3_kg",
        "steps": [
            {
                "input": "安徽安庆桐城水肥一体冲施了3公斤磷酸二氢钾。",
                "expected": {
                    "topdressings": [
                        {
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "磷酸二氢钾",
                            "amount_jin_per_mu": 6.0,
                            "method": "水肥一体"
                        }
                    ],
                    "notes": ["安徽安庆桐城，3公斤折算6斤"]
                }
            },
            {
                "input": "7月25号水稻孕穗期，喷雾器打药防纹枯病。",
                "expected": {
                    "crop_type": "rice",
                    "booting_date": "2026-07-25",
                    "protections": [
                        {
                            "date": "2026-07-25",
                            "growth_stage": "孕穗期",
                            "target": "纹枯病",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": ["孕穗期防纹枯病"]
                }
            }
        ]
    },
    {
        "id": "case_069_shanghai_anomaly_seed_rate_too_high",
        "steps": [
            {
                "input": "上海嘉定一亩地密密麻麻播了80斤麦种。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "seeding_rate_jin_per_mu": 35.0,
                    "notes": ["上海嘉定，播种量偏高核实"]
                }
            },
            {
                "input": "3月20号拔节期，追施尿素20斤一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-20",
                    "topdressings": [
                        {
                            "date": "2026-03-20",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["拔节期追尿素"]
                }
            }
        ]
    },
    {
        "id": "case_070_jiangsu_unit_three_16_npk",
        "steps": [
            {
                "input": "江苏常州溧阳追施了20斤三个16的复合肥。",
                "expected": {
                    "topdressings": [
                        {
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "复合肥",
                            "amount_jin_per_mu": 20.0
                        }
                    ],
                    "notes": ["江苏常州溧阳"]
                }
            },
            {
                "input": "8月2号抽穗期，无人机打药防稻曲病。",
                "expected": {
                    "crop_type": "rice",
                    "heading_date": "2026-08-02",
                    "protections": [
                        {
                            "date": "2026-08-02",
                            "growth_stage": "抽穗期",
                            "target": "稻曲病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["抽穗期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_071_zhejiang_unit_water_15_points",
        "steps": [
            {
                "input": "5月10号浙江舟山定海滴灌了15个水。",
                "expected": {
                    "irrigations": [
                        {
                            "date": "2026-05-10",
                            "amount_mm": 15.0,
                            "method": "滴灌"
                        }
                    ],
                    "notes": ["浙江舟山定海，15个水即15mm"]
                }
            },
            {
                "input": "6月10号分蘖期，追施尿素15斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-10",
                    "topdressings": [
                        {
                            "date": "2026-06-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["分蘖追尿素"]
                }
            }
        ]
    },
    {
        "id": "case_072_anhui_anomaly_harvest_before_sowing",
        "steps": [
            {
                "input": "5月20号收割了安徽合肥长丰的麦子，10月20号才播的种。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-20",
                    "harvest_date": "2026-05-20",
                    "notes": ["安徽合肥长丰"]
                }
            },
            {
                "input": "小麦亩产收了1100斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "yield_jin_per_mu": 1100.0,
                    "notes": ["小麦亩产1100斤"]
                }
            }
        ]
    },
    {
        "id": "case_073_jiangsu_unit_area_fen_to_mu",
        "steps": [
            {
                "input": "江苏无锡江阴三号田大概五亩三分地，种了水稻。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号田"},
                    "area_mu": 5.3,
                    "notes": ["江苏无锡江阴"]
                }
            },
            {
                "input": "5月25号插秧完成，保持浅水层3公分。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号田"},
                    "transplanting_date": "2026-05-25",
                    "irrigations": [
                        {
                            "date": "2026-05-25",
                            "amount_mm": 30.0,
                            "growth_stage": "移栽期"
                        }
                    ],
                    "notes": ["保持浅水层3公分"]
                }
            }
        ]
    },
    {
        "id": "case_074_national_henan_unit_yield_dan_to_jin",
        "steps": [
            {
                "input": "河南驻马店西平水稻亩产收了12担。",
                "expected": {
                    "crop_type": "rice",
                    "yield_jin_per_mu": 1200.0,
                    "notes": ["全国代表案例：河南驻马店西平，12担折算1200斤"]
                }
            },
            {
                "input": "出售单价1.38元一斤。",
                "expected": {
                    "crop_type": "rice",
                    "selling_price_per_mu": 1.38,
                    "notes": ["出售单价1.38元"]
                }
            }
        ]
    },
    {
        "id": "case_075_national_heilongjiang_unit_cost_wans",
        "steps": [
            {
                "input": "黑龙江哈尔滨五常10亩地租金一共花了一万元。",
                "expected": {
                    "area_mu": 10.0,
                    "land_rent_per_mu": 1000.0,
                    "notes": ["全国代表案例：黑龙江哈尔滨五常"]
                }
            },
            {
                "input": "五优稻4号水稻收割亩产1150斤。",
                "expected": {
                    "crop_type": "rice",
                    "variety": "五优稻4号",
                    "yield_jin_per_mu": 1150.0,
                    "notes": ["五优稻4号水稻收割"]
                }
            }
        ]
    }, {
        "id": "case_076_jiangsu_partial_only_crop_area",
        "steps": [
            {
                "input": "江苏盐城滨海南大田40亩全种了水稻。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "南大田"},
                    "area_mu": 40.0,
                    "notes": ["江苏盐城滨海"]
                }
            },
            {
                "input": "6月10号分蘖期，追施尿素15斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "南大田"},
                    "tillering_date": "2026-06-10",
                    "topdressings": [
                        {
                            "date": "2026-06-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0,
                            "growth_stage": "分蘖期"
                        }
                    ],
                    "notes": ["分蘖追肥"]
                }
            }
        ]
    },
    {
        "id": "case_077_anhui_partial_only_soil_texture",
        "steps": [
            {
                "input": "安徽黄山休宁北坡地这块土壤是黏土。",
                "expected": {
                    "field_location": "北坡地",
                    "soil_texture": "黏土",
                    "notes": ["安徽黄山休宁"]
                }
            },
            {
                "input": "10月20号播种冬小麦，每亩30斤种子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "北坡地",
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 30.0,
                    "notes": ["播种冬小麦"]
                }
            }
        ]
    },
    {
        "id": "case_078_zhejiang_partial_only_sowing",
        "steps": [
            {
                "input": "2025年10月15号在浙江嘉兴桐乡播种冬小麦，品种是扬麦25。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "variety": "扬麦25",
                    "planting_date": "2025-10-15",
                    "notes": ["浙江嘉兴桐乡"]
                }
            },
            {
                "input": "4月25号扬花期，打药防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "target": "赤霉病"
                        }
                    ],
                    "notes": ["防赤霉病"]
                }
            }
        ]
    },
    {
        "id": "case_079_shanghai_partial_only_one_protection",
        "steps": [
            {
                "input": "4月12号在上海青浦用无人机打了20克戊唑醇防锈病。",
                "expected": {
                    "protections": [
                        {
                            "date": "2026-04-12",
                            "target": "锈病",
                            "chemical_name": "戊唑醇",
                            "amount_per_mu": "20克",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["上海青浦"]
                }
            },
            {
                "input": "5月28号成熟割麦子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-05-28",
                    "notes": ["成熟割麦子"]
                }
            }
        ]
    },
    {
        "id": "case_080_jiangsu_partial_only_one_irrigation",
        "steps": [
            {
                "input": "3月20号在江苏泰州靖江用小白龙浇了25毫米返青水。",
                "expected": {
                    "irrigations": [
                        {
                            "date": "2026-03-20",
                            "amount_mm": 25.0,
                            "method": "小白龙",
                            "growth_stage": "返青期"
                        }
                    ],
                    "notes": ["江苏泰州靖江"]
                }
            },
            {
                "input": "4月25号开花期飞防打药。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "flowering_date": "2026-04-25",
                    "protections": [
                        {
                            "date": "2026-04-25",
                            "growth_stage": "开花期",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["开花期飞防"]
                }
            }
        ]
    },
    {
        "id": "case_081_anhui_partial_only_rent",
        "steps": [
            {
                "input": "安徽蚌埠怀远西沟大田一亩地地租是850元。",
                "expected": {
                    "field_block": {"name": "西沟大田"},
                    "land_rent_per_mu": 850.0,
                    "notes": ["安徽蚌埠怀远"]
                }
            },
            {
                "input": "10月20号播种冬小麦，底肥复合肥50斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_block": {"name": "西沟大田"},
                    "planting_date": "2025-10-20",
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["播种冬小麦"]
                }
            }
        ]
    },
    {
        "id": "case_082_zhejiang_partial_only_variety_area",
        "steps": [
            {
                "input": "浙江绍兴上虞河边地5亩种了南粳46水稻。",
                "expected": {
                    "crop_type": "rice",
                    "field_location": "河边地",
                    "area_mu": 5.0,
                    "variety": "南粳46",
                    "notes": ["浙江绍兴上虞"]
                }
            },
            {
                "input": "7月20号孕穗期，追施钾肥10斤一亩。",
                "expected": {
                    "crop_type": "rice",
                    "field_location": "河边地",
                    "booting_date": "2026-07-20",
                    "topdressings": [
                        {
                            "date": "2026-07-20",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "硫酸钾",
                            "amount_jin_per_mu": 10.0,
                            "growth_stage": "孕穗期"
                        }
                    ],
                    "notes": ["孕穗期追钾肥"]
                }
            }
        ]
    },
    {
        "id": "case_083_shanghai_partial_only_tillage",
        "steps": [
            {
                "input": "播种前在上海金山地里做了深耕和秸秆还田。",
                "expected": {
                    "tillage_methods": ["深耕", "秸秆还田"],
                    "notes": ["上海金山"]
                }
            },
            {
                "input": "10月20号播种冬小麦，每亩30斤种子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 30.0,
                    "notes": ["播种冬小麦"]
                }
            }
        ]
    },
    {
        "id": "case_084_jiangsu_partial_only_one_topdressing",
        "steps": [
            {
                "input": "5月5号在江苏南通启东水肥一体冲施了10斤硝酸铵钙。",
                "expected": {
                    "topdressings": [
                        {
                            "date": "2026-05-05",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "硝酸铵钙",
                            "amount_jin_per_mu": 10.0,
                            "method": "水肥一体"
                        }
                    ],
                    "notes": ["江苏南通启东"]
                }
            },
            {
                "input": "6月10号水稻分蘖期，排干水晒田5天。",
                "expected": {
                    "crop_type": "rice",
                    "tillering_date": "2026-06-10",
                    "notes": ["排干水晒田5天"]
                }
            }
        ]
    },
    {
        "id": "case_085_anhui_partial_only_yield",
        "steps": [
            {
                "input": "安徽宿州砀山水稻亩产收了1250斤。",
                "expected": {
                    "crop_type": "rice",
                    "yield_jin_per_mu": 1250.0,
                    "notes": ["安徽宿州砀山"]
                }
            },
            {
                "input": "卖给粮站价格1.38元/斤。",
                "expected": {
                    "crop_type": "rice",
                    "selling_price_per_mu": 1.38,
                    "notes": ["卖给粮站"]
                }
            }
        ]
    },
    {
        "id": "case_086_zhejiang_partial_only_previous_crop",
        "steps": [
            {
                "input": "浙江湖州德清这块地前茬种的是大豆。",
                "expected": {
                    "previous_crop": "soybean",
                    "notes": ["浙江湖州德清"]
                }
            },
            {
                "input": "5月20号改种水稻，移栽插秧完成。",
                "expected": {
                    "crop_type": "rice",
                    "transplanting_date": "2026-05-20",
                    "notes": ["改种水稻插秧完成"]
                }
            }
        ]
    },
    {
        "id": "case_087_national_henan_partial_only_base_fertilizer",
        "steps": [
            {
                "input": "河南开封祥符底肥每亩施了60斤打粮多复合肥。",
                "expected": {
                    "base_fertilizer_name": "打粮多复合肥",
                    "base_fertilizer_amount_jin_per_mu": 60.0,
                    "notes": ["全国代表案例：河南开封祥符"]
                }
            },
            {
                "input": "10月15号播种冬小麦，每亩35斤种子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "planting_date": "2025-10-15",
                    "seeding_rate_jin_per_mu": 35.0,
                    "notes": ["播种冬小麦"]
                }
            }
        ]
    },
    {
        "id": "case_088_national_inner_mongolia_partial_sowing",
        "steps": [
            {
                "input": "4月10号在内蒙古赤峰播种春小麦，每亩下种32斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "planting_date": "2026-04-10",
                    "seeding_rate_jin_per_mu": 32.0,
                    "notes": ["全国代表案例：内蒙古赤峰"]
                }
            },
            {
                "input": "8月10号春小麦割完，亩产收了850斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "harvest_date": "2026-08-10",
                    "yield_jin_per_mu": 850.0,
                    "notes": ["春小麦割完"]
                }
            }
        ]
    },
    # =========================================================================
    # 场景 6：全信息但需要多轮追问 (case_089 ~ case_100，共 12 条大 case)
    # 特点：农事细节极其丰富，但缺失核心主干（如 crop_type/地块确认）。
    # 目标：验证 Skill 优先追问主干字段，并正确合并所有农事。
    # =========================================================================
    {
        "id": "case_089_jiangsu_rich_info_missing_crop_type",
        "steps": [
            {
                "input": "10月20号在江苏盐城下种，一亩撒了35斤扬麦25种子，底肥施了50斤复合肥，3月15号追了20斤尿素，4月12号打无人机防锈病。请问这块地怎么记？",
                "expected": {
                    "crop_type": "winter_wheat",
                    "variety": "扬麦25",
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 35.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "topdressings": [
                        {
                            "date": "2026-03-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-04-12",
                            "target": "锈病",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["江苏盐城"]
                }
            },
            {
                "input": "6月2号收割完成，亩产收了1100斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-06-02",
                    "yield_jin_per_mu": 1100.0,
                    "notes": ["收割完成"]
                }
            }
        ]
    },
    {
        "id": "case_090_anhui_rich_info_missing_field_name",
        "steps": [
            {
                "input": "在安徽芜湖这块15亩的水稻田里，5月5号落谷，5月25号插秧，7月10号追了15斤尿素，8月2号打了破口药防稻曲病。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号水稻田"},
                    "area_mu": 15.0,
                    "seedling_date": "2026-05-05",
                    "transplanting_date": "2026-05-25",
                    "topdressings": [
                        {
                            "date": "2026-07-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-08-02",
                            "growth_stage": "破口期",
                            "target": "稻曲病"
                        }
                    ],
                    "notes": ["安徽芜湖"]
                }
            },
            {
                "input": "10月15号收割，亩产1280斤。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号水稻田"},
                    "harvest_date": "2026-10-15",
                    "yield_jin_per_mu": 1280.0,
                    "notes": ["水稻收割"]
                }
            }
        ]
    },
    {
        "id": "case_091_zhejiang_rich_info_ambiguous_wheat_season",
        "steps": [
            {
                "input": "在浙江嘉兴播种了30斤永良4号麦种，施了40斤底肥，4月15号浇了20毫米拔节水，8月10号收割亩产850斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "variety": "永良4号",
                    "seeding_rate_jin_per_mu": 30.0,
                    "base_fertilizer_amount_jin_per_mu": 40.0,
                    "irrigations": [
                        {
                            "date": "2026-04-15",
                            "amount_mm": 20.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "harvest_date": "2026-08-10",
                    "yield_jin_per_mu": 850.0,
                    "notes": ["浙江嘉兴"]
                }
            },
            {
                "input": "出售给粮站单价1.32元一斤。",
                "expected": {
                    "crop_type": "spring_wheat",
                    "selling_price_per_mu": 1.32,
                    "notes": ["出售给粮站"]
                }
            }
        ]
    },
    {
        "id": "case_092_shanghai_rich_info_missing_field_and_crop",
        "steps": [
            {
                "input": "在上海金山10亩地，4月5号追了20斤尿素，4月20号浇了30毫米水，4月28号用无人机打了150毫升扬彩防赤霉病。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "东大田",
                    "area_mu": 10.0,
                    "topdressings": [
                        {
                            "date": "2026-04-05",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0
                        }
                    ],
                    "irrigations": [
                        {
                            "date": "2026-04-20",
                            "amount_mm": 30.0
                        }
                    ],
                    "protections": [
                        {
                            "date": "2026-04-28",
                            "target": "赤霉病",
                            "chemical_name": "扬彩",
                            "amount_per_mu": "150毫升",
                            "method": "无人机"
                        }
                    ],
                    "notes": ["上海金山"]
                }
            },
            {
                "input": "6月1号成熟收割，亩产1100斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "harvest_date": "2026-06-01",
                    "yield_jin_per_mu": 1100.0,
                    "notes": ["成熟收割"]
                }
            }
        ]
    },
    {
        "id": "case_093_jiangsu_rich_info_multiple_topdressings_missing_names",
        "steps": [
            {
                "input": "在江苏南通海安二号水稻田，6月10号追了第一趟肥15斤，7月15号追了第二趟肥20斤，水保持浅水层。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "topdressings": [
                        {
                            "date": "2026-06-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 15.0
                        },
                        {
                            "date": "2026-07-15",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "氯化钾",
                            "amount_jin_per_mu": 20.0
                        }
                    ],
                    "notes": ["江苏南通海安，水保持浅水层"]
                }
            },
            {
                "input": "10月18号收割，亩产收了1300斤。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "harvest_date": "2026-10-18",
                    "yield_jin_per_mu": 1300.0,
                    "notes": ["水稻收割"]
                }
            }
        ]
    },
    {
        "id": "case_094_anhui_rich_info_multiple_protections_missing_targets",
        "steps": [
            {
                "input": "在安徽合肥肥东7月18号用无人机打了苯醚甲环唑，8月2号又打了三环唑加戊唑醇，一亩水30公斤。",
                "expected": {
                    "crop_type": "rice",
                    "protections": [
                        {
                            "date": "2026-07-18",
                            "target": "纹枯病",
                            "chemical_name": "苯醚甲环唑",
                            "method": "无人机"
                        },
                        {
                            "date": "2026-08-02",
                            "target": "稻曲病、穗颈瘟",
                            "chemical_name": "三环唑+戊唑醇",
                            "amount_per_mu": "兑水30公斤"
                        }
                    ],
                    "notes": ["安徽合肥肥东"]
                }
            },
            {
                "input": "8月20号水稻灌浆期，田里保持湿润。",
                "expected": {
                    "crop_type": "rice",
                    "filling_date": "2026-08-20",
                    "notes": ["田里保持湿润"]
                }
            }
        ]
    },
    {
        "id": "case_095_zhejiang_rich_info_soil_fertilizer_missing_crop",
        "steps": [
            {
                "input": "在浙江湖州安吉，壤土，有机质21g/kg，底肥用了60斤三个15复合肥，3月10号追了20斤尿素，收割亩产1100斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "soil_texture": "壤土",
                    "soil_organic_matter": 21.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 60.0,
                    "topdressings": [
                        {
                            "date": "2026-03-10",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0
                        }
                    ],
                    "yield_jin_per_mu": 1100.0,
                    "notes": ["浙江湖州安吉"]
                }
            },
            {
                "input": "售价1.25元一斤出售给粮商。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "selling_price_per_mu": 1.25,
                    "notes": ["出售给粮商"]
                }
            }
        ]
    },
    {
        "id": "case_096_shanghai_rich_info_costs_missing_area",
        "steps": [
            {
                "input": "在上海奉贤北坡地种冬小麦，种子每亩65元，肥料220，药钱60，水费40，收割机80元，地租800元，收了1150斤一亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "北坡地",
                    "area_mu": 12.0,
                    "seed_cost_per_mu": 65.0,
                    "fertilizer_cost_per_mu": 220.0,
                    "pesticide_cost_per_mu": 60.0,
                    "irrigation_cost_per_mu": 40.0,
                    "machinery_cost_per_mu": 80.0,
                    "land_rent_per_mu": 800.0,
                    "yield_jin_per_mu": 1150.0,
                    "notes": ["上海奉贤"]
                }
            },
            {
                "input": "出售单价1.24元/斤。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "selling_price_per_mu": 1.24,
                    "notes": ["出售单价1.24元"]
                }
            }
        ]
    },
    {
        "id": "case_097_jiangsu_rich_info_stages_missing_planting_date",
        "steps": [
            {
                "input": "在江苏扬州高邮种扬麦25冬小麦，2月28号返青，3月25号拔节，4月18号抽穗，4月22号见花，5月28号成熟割麦子。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "variety": "扬麦25",
                    "planting_date": "2025-10-18",
                    "greening_date": "2026-02-28",
                    "jointing_date": "2026-03-25",
                    "heading_date": "2026-04-18",
                    "flowering_date": "2026-04-22",
                    "harvest_date": "2026-05-28",
                    "notes": ["江苏扬州高邮"]
                }
            },
            {
                "input": "亩产收了1130斤，水分13.5%。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "yield_jin_per_mu": 1130.0,
                    "moisture_content": 13.5,
                    "notes": ["亩产1130斤"]
                }
            }
        ]
    },
    {
        "id": "case_098_anhui_rich_info_stages_missing_variety",
        "steps": [
            {
                "input": "在安徽滁州凤阳三号水稻田12亩，5月5号育秧，5月25号插秧，6月10号分蘖，7月15号打苞孕穗，8月20号扬花，9月28号割稻子。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "三号水稻田"},
                    "area_mu": 12.0,
                    "variety": "南粳46",
                    "seedling_date": "2026-05-05",
                    "transplanting_date": "2026-05-25",
                    "tillering_date": "2026-06-10",
                    "booting_date": "2026-07-15",
                    "flowering_date": "2026-08-20",
                    "harvest_date": "2026-09-28",
                    "notes": ["安徽滁州凤阳"]
                }
            },
            {
                "input": "亩产收了1290斤，售价1.40元一斤。",
                "expected": {
                    "crop_type": "rice",
                    "yield_jin_per_mu": 1290.0,
                    "selling_price_per_mu": 1.4,
                    "notes": ["亩产1290斤"]
                }
            }
        ]
    },
    {
        "id": "case_099_zhejiang_rich_info_tillage_missing_field",
        "steps": [
            {
                "input": "在浙江嘉兴海盐，上茬种的大豆，秋收后做了秸秆还田和深耕，10月20号播种了35斤冬小麦种子，底施了50斤复合肥。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "field_location": "西沟大田",
                    "previous_crop": "soybean",
                    "tillage_methods": ["秸秆还田", "深耕"],
                    "planting_date": "2025-10-20",
                    "seeding_rate_jin_per_mu": 35.0,
                    "base_fertilizer_name": "复合肥",
                    "base_fertilizer_amount_jin_per_mu": 50.0,
                    "notes": ["浙江嘉兴海盐"]
                }
            },
            {
                "input": "3月20号拔节期，追施尿素20斤/亩。",
                "expected": {
                    "crop_type": "winter_wheat",
                    "jointing_date": "2026-03-20",
                    "topdressings": [
                        {
                            "date": "2026-03-20",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 20.0,
                            "growth_stage": "拔节期"
                        }
                    ],
                    "notes": ["拔节追施尿素"]
                }
            }
        ]
    },
    {
        "id": "case_100_national_henan_rich_info_missing_selling_price",
        "steps": [
            {
                "input": "在河南商丘民权一号大田水稻全割完了，亩产收了1300斤，水分14.5%，种子花了70元，肥料220元，药钱60元，机械80元，稻谷全运到粮站卖了。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "一号大田"},
                    "yield_jin_per_mu": 1300.0,
                    "moisture_content": 14.5,
                    "seed_cost_per_mu": 70.0,
                    "fertilizer_cost_per_mu": 220.0,
                    "pesticide_cost_per_mu": 60.0,
                    "machinery_cost_per_mu": 80.0,
                    "selling_price_per_mu": 1.4,
                    "notes": ["全国代表案例：河南商丘民权"]
                }
            },
            {
                "input": "售卖单价1.40元/斤，全部结清。",
                "expected": {
                    "crop_type": "rice",
                    "selling_price_per_mu": 1.4,
                    "notes": ["售卖单价1.40元结清"]
                }
            }
        ]
    }]
# -*- coding: utf-8 -*-
"""
农事结构化 Skill 评测用例（大 case 格式）

一个大 case = 同一农户在时间线上多轮口述（多段 steps）。
框架按段顺序依次注入口述，skill 在同一对话 session 中持续追加/更新记录；
每段保存成功后进入下一段，最终取最后一次保存的文件，与 merged expected 对比评估。

格式（照此生成即可）：
{
    "id": "super_case_001_rice_season",
    "steps": [
        {"input": "农户第1段口述", "expected": {该段单独的地面真值}},
        {"input": "农户第2段口述（过几天后）", "expected": {...}},
        ...
    ],
}

要点：
1. 同一 case 的各段建议是同一农户/同一地块的时序操作（追肥→打药→灌水→收获……），
   这样 skill 的"追加到同一记录"能力才会被考到。
2. 每段 expected 只写该段口述里出现的字段，格式与单段相同：{"crop_type": "rice", ...}。
3. merged expected 不用手写——框架自动把各段 expected 按 crop_type 深合并（子记录列表拼接）。
4. 生育期 growth_stage 用标准名（播种期/出苗期/分蘖期/越冬期/返青期/拔节期/孕穗期/
   抽穗期/开花期/灌浆期/成熟期/育秧期/移栽期）。
5. 状态描述（苗情/水层管理/天气提醒等）放 notes，不作为 irrigations 记录；
   只有明确的灌水动作（"浇了""回水""冲了"）才记 irrigations。
"""

CASES = [
    {
        "id": "super_case_001_rice_season",
        "steps": [
            {
                "input": "今天7月12号，我在二号这块水稻田。现在给稻子施保花肥。用的尿素，含氮46%。一亩地撒12斤。看苗情，杆子还可以，就是苗颜色有点淡。水现在保持浅水层，三公分左右。撒完肥保水四五天不要排。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "topdressings": [
                        {
                            "date": "2026-07-12",
                            "fertilizer_type": "追肥",
                            "fertilizer_name": "尿素",
                            "amount_jin_per_mu": 12.0,
                            "growth_stage": "孕穗期",
                            "method": "撒施"
                        }
                    ],
                    "notes": [
                        "水保持浅水层约3公分",
                        "撒完肥保水四五天不要排"
                    ]
                }
            },
            {
                "input": "7月18号下午四点，还是二号这块水稻田。今天打药防纹枯病和卷叶螟，药剂用的苯醚甲环唑加甲维盐，一亩地兑水30公斤喷雾。看稻子已经孕穗了。今天阴天，马上要落雨，抓紧打完。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "protections": [
                        {
                            "date": "2026-07-18",
                            "growth_stage": "孕穗期",
                            "target": "纹枯病、卷叶螟",
                            "chemical_name": "苯醚甲环唑+甲维盐",
                            "amount_per_mu": "兑水30公斤喷雾",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "阴天将雨，抓紧打完，避免傍晚下雨影响药效"
                    ]
                }
            },
            {
                "input": "8月2号，还是二号这块水稻田。水稻破口初期，打第二次药防稻曲病和穗颈瘟，每亩用三环唑加戊唑醇，背负式喷雾器喷的。田里水层还保持着，有个两三公分。",
                "expected": {
                    "crop_type": "rice",
                    "field_block": {"name": "二号水稻田"},
                    "protections": [
                        {
                            "date": "2026-08-02",
                            "growth_stage": "抽穗期",
                            "target": "稻曲病、穗颈瘟",
                            "chemical_name": "三环唑+戊唑醇",
                            "method": "喷雾器"
                        }
                    ],
                    "notes": [
                        "田里保持水层约两三公分"
                    ]
                }
            },
        ],
    },
]

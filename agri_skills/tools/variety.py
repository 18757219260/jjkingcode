# -*- coding: utf-8 -*-
"""品种档案查询（轻量本地库，支持 yield_range 紧凑格式）。"""
import argparse
import json
import os
import re

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "varieties.json")


def clean(s):
    return re.sub(r'[\s·•号]', '', s or '').lower()


def lookup(name):
    q = clean(name)
    if not q or not os.path.exists(DATA):
        return {"found": False, "query": name}

    with open(DATA, encoding="utf-8") as f:
        varieties = json.load(f).get("varieties", [])

    fuzzy_hits = []
    for v in varieties:
        names = [clean(v["name"])] + [clean(a) for a in v.get("aliases", [])]
        
        # 构造扁平返回字段（兼顾 yield_range 与历史 min/max 字段调用）
        item = {k: val for k, val in v.items() if k != "aliases"}
        if "yield_range" in item:
            item["yield_jin_per_mu_min"] = item["yield_range"][0]
            item["yield_jin_per_mu_max"] = item["yield_range"][1]

        if q in names:
            return {"found": True, **item}

        if any(q in n or n in q for n in names if n):
            fuzzy_hits.append(item)

    if len(fuzzy_hits) == 1:
        return {"found": True, **fuzzy_hits[0]}

    if len(fuzzy_hits) > 1:
        return {
            "found": True,
            "ambiguous": True,
            "candidates": [v["name"] for v in fuzzy_hits],
            "hint": "存在多个相似品种，请提供更完整的品种名"
        }

    return {"found": False, "query": name}


def main():
    parser = argparse.ArgumentParser(description="品种档案查询")
    parser.add_argument("--name", required=True, help="品种名称（如 南粳46 / 9108）")
    args = parser.parse_args()
    print(json.dumps(lookup(args.name), ensure_ascii=False))


if __name__ == "__main__":
    main()
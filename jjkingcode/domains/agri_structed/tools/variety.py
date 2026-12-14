
import argparse
import copy
import json
import os
import re
import threading

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "varieties.json")
_CACHE_LOCK = threading.Lock()
_CACHE_KEY: tuple[str, int, int] | None = None
_CACHE_ENTRIES: list[tuple[tuple[str, ...], dict]] = []


def clean(s):
    return re.sub(r'[\s·•号]', '', s or '').lower()


def _load_index() -> list[tuple[tuple[str, ...], dict]]:
    global _CACHE_KEY, _CACHE_ENTRIES
    data_path = DATA
    if not data_path or not os.path.exists(data_path):
        return []
    st = os.stat(data_path)
    key = (data_path, st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if _CACHE_KEY == key:
            return _CACHE_ENTRIES
    with open(data_path, encoding="utf-8") as f:
        varieties = json.load(f).get("varieties", [])
    entries: list[tuple[tuple[str, ...], dict]] = []
    for v in varieties:
        names = tuple(n for n in ([clean(v["name"])] + [clean(a) for a in v.get("aliases", [])]) if n)
        item = {k: val for k, val in v.items() if k != "aliases"}
        if "yield_range" in item:
            item["yield_jin_per_mu_min"] = item["yield_range"][0]
            item["yield_jin_per_mu_max"] = item["yield_range"][1]
        entries.append((names, item))
    with _CACHE_LOCK:
        _CACHE_KEY = key
        _CACHE_ENTRIES = entries
        return _CACHE_ENTRIES


def lookup(name):
    q = clean(name)
    if not q:
        return {"found": False, "query": name}
    entries = _load_index()
    if not entries:
        return {"found": False, "query": name}

    fuzzy_hits = []
    for names, item in entries:
        if q in names:
            return {"found": True, **copy.deepcopy(item)}

        if any(q in n or n in q for n in names):
            fuzzy_hits.append(item)

    if len(fuzzy_hits) == 1:
        return {"found": True, **copy.deepcopy(fuzzy_hits[0])}

    if len(fuzzy_hits) > 1:
        return {
            "found": False,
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

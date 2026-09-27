"""Convert 126 weather scenarios from surrogate_model into ricegym format."""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import pickle
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from pcse.base import WeatherDataContainer

TRAIN_YEARS = frozenset(
    {
        1984, 1986, 1988, 1989, 1990, 1992, 1993, 1995, 1996, 1997,
        1998, 1999, 2002, 2005, 2007, 2008, 2009, 2011, 2012, 2014,
        2015, 2017, 2019, 2020, 2022, 2023, 2024, 2025,
    }
)
VALIDATION_YEARS = frozenset({1991, 2001, 2003, 2004, 2006, 2018, 2021})
TEST_YEARS = frozenset({1985, 1987, 1994, 2000, 2010, 2013, 2016})


def split_for_year(year: int) -> str:
    if year in TRAIN_YEARS:
        return "train"
    if year in VALIDATION_YEARS:
        return "val"
    if year in TEST_YEARS:
        return "test"
    raise ValueError(f"Year {year} not found in train/val/test splits")


def compute_macro_features(weather: pd.DataFrame, transplant_date: dt.date) -> dict[str, float | int]:
    frame = weather.copy()
    frame["DAY"] = pd.to_datetime(frame["DAY"])
    frame = frame.set_index("DAY").sort_index()

    pre_start = transplant_date - dt.timedelta(days=30)
    season_end = transplant_date + dt.timedelta(days=119)
    expected = pd.date_range(pre_start, season_end, freq="D")
    selected = frame.loc[expected]

    pre = selected.iloc[:30]
    season = selected.iloc[30:]
    return {
        "pre_rain_mm": float(pre["RAIN"].sum() * 10.0),
        "season_tmean": float(season["TEMP"].mean()),
        "season_rain_mm": float(season["RAIN"].sum() * 10.0),
        "season_rad_mj": float(season["IRRAD"].sum() / 1_000_000.0),
        "season_heat_days": int((season["TMAX"] >= 35.0).sum()),
    }


def build_scenarios_dataset(
    source_dir: Path,
    output_file: Path,
    lat: float = 32.20,
    lon: float = 119.45,
    elevation: float = 21.7,
) -> None:
    pkl_files = sorted(glob.glob(str(source_dir / "*.pkl")))
    if len(pkl_files) not in (126, 168):
        raise ValueError(f"Expected 126 or 168 scenario pkl files in {source_dir}, found {len(pkl_files)}")

    scenario_ids: list[str] = []
    info_dict: dict[str, dict[str, Any]] = {}
    records: dict[str, dict[dt.date, WeatherDataContainer]] = {}

    type_desc = {
        "orig": "原始真实气象",
        "dry": "干旱物理扰动",
        "wet": "暴雨物理扰动",
        "heat": "热浪物理扰动",
    }

    for pkl_path in pkl_files:
        sid = Path(pkl_path).stem
        parts = sid.split("_")
        year = int(parts[0])
        variant = parts[1]
        split = split_for_year(year)

        df = pd.read_pickle(pkl_path)
        json_path = Path(pkl_path).with_suffix(".json")
        meta = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}

        macro = compute_macro_features(df, dt.date(year, 5, 20))

        scenario_ids.append(sid)
        info_dict[sid] = {
            "scenario_id": sid,
            "base_year": year,
            "scenario_type": variant,
            "split_group": split,
            "description": f"{year}年 ({type_desc.get(variant, variant)})",
            "sha256": meta.get("sha256", ""),
            "weather_sha256": meta.get("weather_sha256", ""),
            **macro,
        }

        rec: dict[dt.date, WeatherDataContainer] = {}
        for _, row in df.iterrows():
            d = row["DAY"]
            rec[d] = WeatherDataContainer(
                DAY=d,
                LAT=lat,
                LON=lon,
                ELEV=elevation,
                TMIN=float(row["TMIN"]),
                TMAX=float(row["TMAX"]),
                TEMP=float(row["TEMP"]),
                RAIN=float(row["RAIN"]),
                IRRAD=float(row["IRRAD"]),
                VAP=float(row["VAP"]),
                WIND=float(row["WIND"]),
                E0=float(row["E0"]),
                ES0=float(row["ES0"]),
                ET0=float(row["ET0"]),
            )
        records[sid] = rec

    payload = {
        "format_version": "2.0",
        "scenario_ids": scenario_ids,
        "info_dict": info_dict,
        "records": records,
    }

    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("wb") as handle:
        pickle.dump(payload, handle, protocol=pickle.HIGHEST_PROTOCOL)

    print(f"Successfully wrote {len(scenario_ids)} scenarios to {output_file} (size: {output_file.stat().st_size / (1024*1024):.2f} MB)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 168 weather scenarios dataset for ricegym")
    default_src = Path(__file__).resolve().parents[2] / "surrogate_model" / "artifacts" / "full_run" / "weather"
    default_dst = Path(__file__).resolve().parents[1] / "ricegym" / "data" / "weather_168_scenarios.pkl"

    parser.add_argument("--source-dir", type=Path, default=default_src, help="Path to surrogate_model weather directory")
    parser.add_argument("--output-file", type=Path, default=default_dst, help="Path to target pickle file")

    args = parser.parse_args()
    build_scenarios_dataset(args.source_dir, args.output_file)


if __name__ == "__main__":
    main()

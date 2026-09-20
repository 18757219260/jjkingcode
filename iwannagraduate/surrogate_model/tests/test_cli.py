from pathlib import Path

import pandas as pd

from surrogate_model.cli import _partition_signature, main


def test_cli_sample_writes_main_and_holdout_plans(tmp_path: Path):
    exit_code = main(["sample", "--output", str(tmp_path)])

    assert exit_code == 0
    main_plans = pd.read_csv(tmp_path / "management_plans.csv")
    holdout = pd.read_csv(tmp_path / "management_holdout_plans.csv")
    assert len(main_plans) == 128
    assert len(holdout) == 32
    assert set(main_plans["plan_id"]).isdisjoint(holdout["plan_id"])


def test_partition_signature_changes_with_simulator_inputs():
    plans = pd.DataFrame([{"plan_id": "one", "n0": 40.0}])
    metadata = {"weather_sha256": "weather"}
    first = _partition_signature({}, plans, metadata, "simulator-a", None)
    second = _partition_signature({}, plans, metadata, "simulator-b", None)
    assert first != second

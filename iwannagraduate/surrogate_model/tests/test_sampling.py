import numpy as np
import pandas as pd

from surrogate_model.sampling import sample_management_plans


def test_management_sampler_returns_unique_feasible_reproducible_plans():
    first = sample_management_plans(128, seed=2026)
    second = sample_management_plans(128, seed=2026)

    pd.testing.assert_frame_equal(first, second)
    assert list(first.columns) == [
        "plan_id",
        "transplant_offset",
        "n0",
        "n1",
        "n2",
        "w0",
        "w1",
        "w2",
    ]
    assert len(first) == 128
    assert first["plan_id"].is_unique
    assert not first.drop(columns="plan_id").duplicated().any()

    assert np.issubdtype(first["transplant_offset"].dtype, np.integer)
    assert first["transplant_offset"].between(-10, 10).all()
    assert first["n0"].between(30.0, 90.0).all()
    assert first["n1"].between(20.0, 70.0).all()
    assert first["n2"].between(40.0, 120.0).all()
    assert first["w0"].between(1.0, 5.0).all()
    assert first["w1"].between(0.0, 6.0).all()
    assert first["w2"].between(1.0, 5.0).all()

    total_n = first[["n0", "n1", "n2"]].sum(axis=1)
    total_water = first[["w0", "w1", "w2"]].sum(axis=1)
    assert total_n.between(120.0, 260.0).all()
    assert total_water.between(2.0, 16.0).all()


def test_holdout_sampler_accepts_named_seed_and_excludes_main_plans():
    main = sample_management_plans(128, seed=2026)
    holdout = sample_management_plans(32, seed="2026_holdout", exclude=main)

    assert len(holdout) == 32
    assert set(main["plan_id"]).isdisjoint(holdout["plan_id"])
    pd.testing.assert_frame_equal(
        holdout,
        sample_management_plans(32, seed="2026_holdout", exclude=main),
    )

from datetime import date

from surrogate_model.dataset import (
    TEST_YEARS,
    TRAIN_YEARS,
    VALIDATION_YEARS,
    split_for_year,
    transplant_date,
)


def test_year_splits_are_complete_disjoint_and_fixed():
    assert len(TRAIN_YEARS) == 28
    assert len(VALIDATION_YEARS) == 7
    assert len(TEST_YEARS) == 7
    assert TRAIN_YEARS | VALIDATION_YEARS | TEST_YEARS == set(range(1984, 2026))
    assert not TRAIN_YEARS & VALIDATION_YEARS
    assert not TRAIN_YEARS & TEST_YEARS
    assert not VALIDATION_YEARS & TEST_YEARS
    assert split_for_year(1994) == "test"
    assert split_for_year(2004) == "val"
    assert split_for_year(2022) == "train"


def test_transplant_offset_converts_to_year_specific_date_and_doy():
    normal = transplant_date(2001, 0)
    leap = transplant_date(2000, 0)
    assert normal == date(2001, 6, 5)
    assert leap == date(2000, 6, 5)
    assert normal.timetuple().tm_yday == 156
    assert leap.timetuple().tm_yday == 157
    assert transplant_date(2001, -10) == date(2001, 5, 26)
    assert transplant_date(2000, 10) == date(2000, 6, 15)

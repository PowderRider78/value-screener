"""Unit tests for sector average / median summaries."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd
from screener.stats import (
    PE_AVG_MAX, PEG_AVG_MAX, for_average, sector_stats, summarize_sector, values,
)


def test_skips_blanks_and_uses_full_universe():
    rows = [
        {"trailing_pe": 10, "forward_pe": 8, "peg": 1, "fcf_yield": 5, "composite": 80},
        {"trailing_pe": 20, "forward_pe": 12, "peg": 2, "fcf_yield": 3, "composite": 60},
        {"trailing_pe": None, "forward_pe": 16, "peg": 3, "fcf_yield": 1, "composite": 40},
        {"trailing_pe": 30, "forward_pe": 20, "peg": None, "fcf_yield": 7, "composite": None},
    ]
    s = summarize_sector("Technology", rows)
    assert s["n"] == 4
    assert s["median"]["trailing_pe"] == 20  # 10, 20, 30
    assert s["average"]["trailing_pe"] == 20
    assert s["n_used"]["trailing_pe"] == {"median": 3, "average": 3}
    assert s["median"]["composite"] == 60
    assert s["n_used"]["composite"]["median"] == 3


def test_pe_and_peg_outliers_excluded_from_average_only():
    rows = [
        {"trailing_pe": 10, "forward_pe": 8, "peg": 1.0},
        {"trailing_pe": 20, "forward_pe": 12, "peg": 2.0},
        {"trailing_pe": 200, "forward_pe": 150, "peg": 25.0},  # absurd, average only
        {"trailing_pe": -5, "forward_pe": 0, "peg": 0},       # non-positive, average only
    ]
    s = summarize_sector("Technology", rows)
    assert s["average"]["trailing_pe"] == 15  # 10 and 20 only
    assert s["median"]["trailing_pe"] == 15  # -5, 10, 20, 200 -> midpoint of 10 and 20
    assert s["n_used"]["trailing_pe"]["average"] == 2
    assert s["n_used"]["trailing_pe"]["median"] == 4
    assert s["average"]["forward_pe"] == 10  # 8 and 12 (0 and 150 dropped)
    assert s["average"]["peg"] == 1.5
    assert s["median"]["peg"] == 1.5  # 0, 1, 2, 25 -> midpoint of 1 and 2
    # filters themselves
    assert for_average("trailing_pe", [0, -1, 10, PE_AVG_MAX, PE_AVG_MAX + 0.1]) == [10, PE_AVG_MAX]
    assert for_average("peg", [0, 1, PEG_AVG_MAX, PEG_AVG_MAX + 1]) == [1, PEG_AVG_MAX]


def test_financials_fcf_left_blank():
    rows = [{"fcf_yield": 8, "peg": 1.2, "trailing_pe": 12}] * 10
    fin = summarize_sector("Financials", rows)
    tech = summarize_sector("Technology", rows)
    assert "fcf_yield" not in fin["average"] and "fcf_yield" not in fin["median"]
    assert tech["median"]["fcf_yield"] == 8
    assert tech["average"]["fcf_yield"] == 8


def test_peg_blank_when_coverage_too_low():
    rows = [{"peg": 1.5 if i == 0 else None, "trailing_pe": 15} for i in range(10)]
    s = summarize_sector("Healthcare", rows)
    assert "peg" not in s["average"] and "peg" not in s["median"]
    assert s["median"]["trailing_pe"] == 15


def test_sector_stats_groups_dataframe():
    df = pd.DataFrame([
        {"sector": "Technology", "trailing_pe": 10, "peg": 1, "fcf_yield": 4, "composite": 70},
        {"sector": "Technology", "trailing_pe": 30, "peg": 2, "fcf_yield": 2, "composite": 50},
        {"sector": "Technology", "trailing_pe": 20, "peg": 1.5, "fcf_yield": 3, "composite": 60},
        {"sector": "Energy", "trailing_pe": 8, "peg": 1, "fcf_yield": 7, "composite": 55},
        {"sector": "Energy", "trailing_pe": 12, "peg": 1.2, "fcf_yield": 5, "composite": 45},
        {"sector": "Energy", "trailing_pe": 10, "peg": 1.1, "fcf_yield": 6, "composite": 50},
    ])
    out = sector_stats(df)
    assert out["Technology"]["n"] == 3
    assert out["Technology"]["median"]["trailing_pe"] == 20
    assert out["Energy"]["median"]["fcf_yield"] == 6
    assert set(out) == {"Technology", "Energy"}


def test_negative_fcf_kept_outside_excluded_sectors():
    rows = [{"fcf_yield": -8}, {"fcf_yield": -2}, {"fcf_yield": 4}]
    s = summarize_sector("Energy", rows)
    assert s["median"]["fcf_yield"] == -2
    assert s["average"]["fcf_yield"] == -2  # mean of -8, -2, 4


def test_upside_stats_skip_few_analysts_and_cap_average():
    rows = [
        {"upside_pct": 10, "upside_flag": None},
        {"upside_pct": 30, "upside_flag": None},
        {"upside_pct": 130, "upside_flag": "extreme"},
        {"upside_pct": 90, "upside_flag": "few"},   # fewer than 5 analysts: ignored
    ]
    s = summarize_sector("Technology", rows)
    assert s["median"]["upside_pct"] == 30          # 10, 30, 130 (uncapped)
    assert s["average"]["upside_pct"] == (10 + 30 + 50) / 3   # 130 capped to 50
    assert s["n_used"]["upside_pct"] == {"median": 3, "average": 3}


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
    print("ALL PASS")


def test_stats_rows_follow_scoring_exclusions():
    from screener.config import SECTOR_EXCLUDED
    rows = [{"fcf_yield": -3, "trailing_pe": 15, "forward_pe": 14, "peg": 2, "price_to_book": 2}] * 10
    util = summarize_sector("Utilities", rows)
    assert "fcf_yield" not in util["median"] and util["median"]["trailing_pe"] == 15
    re_ = summarize_sector("Real Estate", rows)
    for k in ("trailing_pe", "forward_pe", "peg"):
        assert k not in re_["median"] and k not in re_["average"]
    assert re_["median"]["fcf_yield"] == -3 and re_["median"]["price_to_book"] == 2
    for sector, keys in SECTOR_EXCLUDED.items():
        s = summarize_sector(sector, rows)
        assert all(k not in s["median"] for k in keys)

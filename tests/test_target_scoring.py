"""Tests for the analyst-target rules: median target, >=5 analysts, 50% cap, within-sector rank, weights."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd
from screener.config import DEFAULT_WEIGHTS, MIN_ANALYSTS, UPSIDE_CAP_PCT
from screener.scoring import build_rows, score, scored_upside, upside_flag

UNI = [{"ticker": t, "name": t, "sector": s, "sub_industry": ""} for t, s in
       [("A", "Technology"), ("B", "Technology"), ("C", "Technology"), ("D", "Energy"), ("E", "Energy")]]


def fund(**kw):
    f = {"_ref_price": 100.0, "trailingEps": 5, "forwardEps": 6, "trailingPE": 20, "forwardPE": 16, "priceToBook": 3,
         "priceToSalesTrailing12Months": 3, "trailingPegRatio": 1.5, "dividendYield": 1.0, "marketCap": 1e11,
         "freeCashflow": 4e9, "targetMeanPrice": 120, "targetMedianPrice": 115, "numberOfAnalystOpinions": 20,
         "shortName": "x"}
    f.update(kw)
    return f


def test_weights_sum_and_upside_is_a_tiebreaker():
    tot = sum(DEFAULT_WEIGHTS.values())
    assert abs(tot - 9.25) < 1e-9                     # same total as the old scheme
    assert 0.04 <= DEFAULT_WEIGHTS["upside_pct"] / tot <= 0.06
    old = {"trailing_pe": 1, "forward_pe": 1.5, "price_to_book": 1, "price_to_sales": 1, "peg": 1,
           "dividend_yield": .75, "fcf_yield": 1.5}
    ratio = DEFAULT_WEIGHTS["forward_pe"] / old["forward_pe"]
    for k in ("trailing_pe", "price_to_book", "price_to_sales", "peg", "fcf_yield"):  # proportional boost
        assert abs(DEFAULT_WEIGHTS[k] / old[k] - ratio) < 1e-9
    assert DEFAULT_WEIGHTS["dividend_yield"] == .75


def test_median_target_preferred_and_mean_fallback_flagged():
    df = build_rows(UNI, {"A": fund(), "B": fund(targetMedianPrice=None), "C": fund(targetMeanPrice=None, targetMedianPrice=None)},
                    {"A": 100, "B": 100, "C": 100}).set_index("ticker")
    assert df.loc["A", "analyst_target"] == 115 and df.loc["A", "target_basis"] == "median"
    assert abs(df.loc["A", "upside_pct"] - 15) < 1e-9
    assert df.loc["B", "analyst_target"] == 120 and df.loc["B", "target_basis"] == "mean"
    assert pd.isna(df.loc["C", "analyst_target"]) and pd.isna(df.loc["C", "upside_pct"])


def test_flags_and_scored_value():
    assert MIN_ANALYSTS == 5 and UPSIDE_CAP_PCT == 50
    assert upside_flag(20, 4) == "few" and upside_flag(20, None) == "few" and upside_flag(20, 5) is None
    assert upside_flag(50, 10) is None and upside_flag(50.1, 10) == "extreme" and upside_flag(None, 10) is None
    assert upside_flag(-10, 10) is None
    assert scored_upside(20, 4) is None and scored_upside(134, 24) == 50 and scored_upside(-8, 24) == -8


def test_few_analysts_excluded_and_reweighted():
    f_ok, f_few = fund(), fund(numberOfAnalystOpinions=3, targetMedianPrice=300, targetMeanPrice=300)
    df = build_rows(UNI[:3], {"A": f_ok, "B": f_few, "C": fund()}, {"A": 100, "B": 100, "C": 100}).set_index("ticker")
    assert pd.isna(df.loc["B", "_score_upside_pct"]) and df.loc["B", "upside_flag"] == "few"
    assert abs(df.loc["B", "upside_pct"] - 200) < 1e-9           # still displayed, just not scored
    sc = score(df.reset_index(), DEFAULT_WEIGHTS).set_index("ticker")
    assert pd.isna(sc.loc["B", "pct_upside_pct"]) and sc.loc["A", "pct_upside_pct"] == sc.loc["A", "pct_upside_pct"]
    assert sc.loc["B", "coverage"] < sc.loc["A", "coverage"]
    assert sc.loc["B", "composite"] == sc.loc["B", "composite"]   # re-weighted, not dropped


def test_cap_is_applied_and_ties_at_cap():
    # 60% and 400% upside both score as 50% -> identical percentile
    fs = {"A": fund(targetMedianPrice=160), "B": fund(targetMedianPrice=500), "C": fund(targetMedianPrice=110)}
    df = build_rows(UNI[:3], fs, {"A": 100, "B": 100, "C": 100})
    sc = score(df, DEFAULT_WEIGHTS).set_index("ticker")
    assert sc.loc["A", "pct_upside_pct"] == sc.loc["B", "pct_upside_pct"] > sc.loc["C", "pct_upside_pct"]
    assert sc.loc["B", "upside_flag"] == "extreme" and pd.isna(sc.loc["C", "upside_flag"])


def test_upside_ranked_within_sector_only():
    # same upside values in two sectors: percentiles are computed per sector, not across the universe
    fs = {"A": fund(targetMedianPrice=110), "B": fund(targetMedianPrice=120), "C": fund(targetMedianPrice=130),
          "D": fund(targetMedianPrice=105), "E": fund(targetMedianPrice=106)}
    sc = score(build_rows(UNI, fs, {t: 100 for t in fs}), DEFAULT_WEIGHTS).set_index("ticker")
    assert sc.loc["C", "pct_upside_pct"] == 100 and sc.loc["E", "pct_upside_pct"] == 100   # best in each sector
    assert sc.loc["D", "pct_upside_pct"] == 50


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
    print("ALL PASS")

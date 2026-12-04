"""Round-1 scoring fixes (Dec 4, 2026): sector-appropriate metrics, negative book, dividends, PEG sanity,
price-target counts, flags, stale cap, rank buffer, dual share classes."""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd
import pytest
from screener import data as D
from screener.config import DEFAULT_WEIGHTS, SECTOR_EXCLUDED, STALE_MAX_HOURS, METRICS
from screener.pipeline import load_prev_top, save_prev_top
from screener.scoring import (apply_rank_buffer, build_rows, dividend_yield, earnings_flags, peg_reliable, score)
from screener.universe import dedupe_share_classes


def fund(**kw):
    f = {"_ref_price": 100.0, "_fetched_at": time.time() - 3600, "trailingEps": 5, "forwardEps": 6, "trailingPE": 20,
         "forwardPE": 16, "priceToBook": 3, "priceToSalesTrailing12Months": 3, "trailingPegRatio": 1.5,
         "dividendYield": 1.0, "marketCap": 1e11, "freeCashflow": 4e9, "targetMeanPrice": 120, "targetMedianPrice": 115,
         "numberOfAnalystOpinions": 20, "shortName": "x"}
    f.update(kw)
    return f


def uni(sector, n):
    return [{"ticker": f"{sector[:2].upper()}{i}", "name": f"n{i}", "sector": sector, "sub_industry": ""} for i in range(n)]


def run(sector, funds):
    u = uni(sector, len(funds))
    fd = {x["ticker"]: f for x, f in zip(u, funds)}
    px = {t: 100.0 for t in fd}
    return score(build_rows(u, fd, px), DEFAULT_WEIGHTS).set_index("ticker").loc[[x["ticker"] for x in u]]   # input order


# 1. sector-appropriate metrics ---------------------------------------------------------------------------------
def test_fcf_not_scored_for_financials_or_utilities_and_pe_not_for_real_estate():
    for sector, skipped in SECTOR_EXCLUDED.items():
        funds = [fund(freeCashflow=x * 1e9, trailingPE=10 + x, forwardPE=9 + x, trailingPegRatio=1 + x / 10)
                 for x in range(1, 7)]
        df = run(sector, funds)
        for m in skipped:
            assert f"pct_{m}" not in df or df[f"pct_{m}"].isna().all(), (sector, m)
        scored_metrics = [m for m in METRICS if m not in skipped and f"pct_{m}" in df]
        assert scored_metrics and df["coverage"].min() >= 0.9, sector     # coverage is vs applicable weights


def test_fcf_still_scored_elsewhere():
    df = run("Technology", [fund(freeCashflow=x * 1e9) for x in range(1, 7)])
    assert df["pct_fcf_yield"].notna().all()


def test_real_estate_rank_ignores_pe():
    base = dict(priceToBook=3)
    a = [fund(trailingPE=5 + i, forwardPE=5 + i, **base) for i in range(6)]
    b = [fund(trailingPE=50 - i, forwardPE=50 - i, **base) for i in range(6)]
    assert (run("Real Estate", a)["composite"].values == run("Real Estate", b)["composite"].values).all()


# 2. negative book ----------------------------------------------------------------------------------------------
def test_negative_book_is_ranked_worst_and_flagged_not_dropped():
    funds = [fund(priceToBook=1 + i) for i in range(5)] + [fund(priceToBook=-4, bookValue=-3.0)]
    df = run("Technology", funds)
    neg = df.iloc[5]
    assert neg["pct_price_to_book"] == 0.0
    assert "neg_book" in neg["flags"].split(",")
    assert neg["coverage"] == 1.0                      # still counted at full weight, not re-weighted away
    assert (df.iloc[:5]["pct_price_to_book"] > 0).all()


def test_missing_book_is_not_a_penalty():
    df = run("Technology", [fund(priceToBook=None, bookValue=None)] + [fund(priceToBook=2)] * 3)
    assert pd.isna(df.iloc[0]["pct_price_to_book"]) and not df.iloc[0]["flags"]


# 3. dividends ---------------------------------------------------------------------------------------------------
def test_missing_dividend_is_missing_not_zero():
    assert dividend_yield(fund(dividendYield=None)) == (None, "missing")
    df = run("Technology", [fund(dividendYield=None)] + [fund()] * 3)
    assert pd.isna(df.iloc[0]["dividend_yield"]) and pd.isna(df.iloc[0]["pct_dividend_yield"])


def test_verified_nonpayer_is_zero():
    assert dividend_yield(fund(dividendYield=None, _div_ttm=0.0)) == (0.0, "history-nonpayer")


def test_dividend_units_checked_against_history():
    assert dividend_yield(fund(dividendYield=2.24, _div_ttm=2.12, _ref_price=100.0))[1] == "info"       # percent: ok
    v, src = dividend_yield(fund(dividendYield=0.0224, _div_ttm=2.24))                                    # fraction
    assert src == "info-fraction" and abs(v - 2.24) < 1e-9
    v, src = dividend_yield(fund(dividendYield=9.0, _div_ttm=1.0))                                        # way off
    assert src == "history-override" and abs(v - 1.0) < 1e-9
    v, src = dividend_yield(fund(dividendYield=0.54, _div_ttm=35.0, _ref_price=1000.0))                   # special dividend
    assert src == "info" and v == 0.54
    v, src = dividend_yield(fund(dividendYield=None, _div_ttm=2.0))
    assert src == "history" and v == 2.0


def test_yfinance_pinned():
    req = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text()
    import yfinance
    assert f"yfinance=={yfinance.__version__}" in req


# 4. PEG sanity --------------------------------------------------------------------------------------------------
def test_peg_sanity():
    assert not peg_reliable(0.05, 20)                    # < 0.1 artifact
    assert peg_reliable(15.0, 30.0)                      # implied growth exactly 2.0%: still ok
    assert peg_reliable(15.0, 45.0) is True              # growth 3%
    assert not peg_reliable(40.0, 20.0)                  # implied growth 0.5%: tiny denominator
    assert not peg_reliable(None, 20) and not peg_reliable(-1.0, 20)
    assert peg_reliable(1.2, 24.0)
    df = run("Technology", [fund(trailingPegRatio=0.04)] + [fund()] * 3)
    assert pd.isna(df.iloc[0]["peg"]) and pd.isna(df.iloc[0]["pct_peg"])
    df = run("Technology", [fund(trailingPegRatio=-2.0)] + [fund()] * 3)
    assert df.iloc[0]["pct_peg"] == 0.0                  # negative growth stays a penalty


# 5. analyst count = price targets ------------------------------------------------------------------------------
def test_target_count_beats_opinion_count_for_the_rule():
    df = run("Technology", [fund(numberOfAnalystOpinions=20, _n_targets=3), fund(numberOfAnalystOpinions=3, _n_targets=9),
                            fund(numberOfAnalystOpinions=20), fund()])
    assert df.iloc[0]["upside_flag"] == "few" and pd.isna(df.iloc[0]["pct_upside_pct"])
    assert df.iloc[1]["upside_flag"] != "few" and df.iloc[1]["pct_upside_pct"] == df.iloc[1]["pct_upside_pct"]
    assert df.iloc[2]["upside_flag"] != "few"            # no target count -> falls back to opinions


# 6. flags ----------------------------------------------------------------------------------------------------------
def test_peak_and_gap_flags():
    assert earnings_flags(5, 11, 20) == ["peak"]                 # fwd EPS > 2x
    assert earnings_flags(5, 6, 3.0) == ["peak"]                 # fwd P/E < 5
    assert earnings_flags(5, 16, 18) == ["gap"]                  # > 3x with a normal fwd P/E
    assert earnings_flags(5, 16, 3) == ["peak"]
    assert earnings_flags(5, 6, 16) == []
    assert earnings_flags(-1, 4, 20) == [] and earnings_flags(None, None, None) == []
    df = run("Technology", [fund(trailingEps=2, forwardEps=7, forwardPE=15)] + [fund()] * 3)
    assert df.iloc[0]["flags"] == "gap"


# 7. stale cap ----------------------------------------------------------------------------------------------------
@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "FUND_DIR", tmp_path)
    monkeypatch.setattr(D, "_yahoo_info", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(D, "_finnhub_info", lambda t: (_ for _ in ()).throw(RuntimeError("no key")))
    return tmp_path


def write(cache, age_h, **kw):
    rec = {"_fetched_at": time.time() - age_h * 3600, "_schema": D.FUND_SCHEMA, "_ref_price": 10.0}
    rec.update(kw)
    (cache / "XYZ.json").write_text(json.dumps(rec))


def test_stale_fallback_within_cap_is_flagged(cache):
    write(cache, STALE_MAX_HOURS - 2)
    rec, cached = D.get_fundamentals("XYZ", ttl_hours=1)
    assert cached and rec["_stale"] is True


def test_stale_fallback_older_than_cap_refused(cache):
    write(cache, STALE_MAX_HOURS + 1)
    with pytest.raises(RuntimeError, match="not usable"):
        D.get_fundamentals("XYZ", ttl_hours=1)


def test_stale_fallback_across_earnings_refused(cache):
    write(cache, 5, earningsTimestamp=time.time() - 3600)
    with pytest.raises(RuntimeError, match="earnings"):
        D.get_fundamentals("XYZ", ttl_hours=1)


def test_fresh_cache_across_earnings_is_refetched(cache, monkeypatch):
    write(cache, 2, earningsTimestamp=time.time() - 3600)
    monkeypatch.setattr(D, "_yahoo_info", lambda t: {"currentPrice": 11.0})
    rec, cached = D.get_fundamentals("XYZ", ttl_hours=6)
    assert not cached and rec["_ref_price"] == 11.0


def test_stale_flag_and_age_reach_rows():
    df = run("Technology", [fund(_stale=True, _fetched_at=time.time() - 7200)] + [fund()] * 3)
    assert "stale" in df.iloc[0]["flags"] and 1.9 <= df.iloc[0]["fund_age_h"] <= 2.1


# 8. rank buffer ---------------------------------------------------------------------------------------------------
def scored_frame(comps, sector="Technology"):
    return pd.DataFrame({"ticker": [f"T{i}" for i in range(len(comps))], "sector": sector, "composite": comps,
                         "flags": None}).assign(sector_rank=lambda d: d["composite"].rank(ascending=False, method="first").astype("Int64"))


def test_buffer_keeps_incumbent_against_small_margin():
    df = scored_frame([90, 80, 70, 60, 50, 50.6])           # T5 beats incumbent T4 by 0.6 (< 1.0)
    out, held = apply_rank_buffer(df, {"Technology": ["T0", "T1", "T2", "T3", "T4"]}, top=5, margin=1.0)
    o = out.set_index("ticker")
    assert held == 1 and o.loc["T4", "sector_rank"] == 5 and o.loc["T5", "sector_rank"] == 6
    assert o.loc["T4", "flags"] == "held"


def test_buffer_lets_clear_winner_in():
    df = scored_frame([90, 80, 70, 60, 50, 51.5])           # beats by 1.5
    out, held = apply_rank_buffer(df, {"Technology": ["T0", "T1", "T2", "T3", "T4"]}, top=5, margin=1.0)
    o = out.set_index("ticker")
    assert held == 0 and o.loc["T5", "sector_rank"] == 5 and o.loc["T4", "sector_rank"] == 6


def test_buffer_without_history_is_a_noop():
    df = scored_frame([90, 80, 70, 60, 50, 50.6])
    out, held = apply_rank_buffer(df, {}, top=5)
    assert held == 0 and out.set_index("ticker").loc["T5", "sector_rank"] == 5


def test_prev_top_roundtrip(tmp_path):
    p = tmp_path / "state" / "prev.json"
    save_prev_top(scored_frame([90, 80, 70, 60, 50, 40]), 5, path=p)
    assert load_prev_top(p) == {"Technology": ["T0", "T1", "T2", "T3", "T4"]}
    assert load_prev_top(tmp_path / "missing.json") == {}


# 9. dual share classes --------------------------------------------------------------------------------------------
def test_dual_class_dedupe():
    rows = [{"ticker": "GOOGL", "name": "Alphabet Inc. (Class A)", "sector": "Communication Services"},
            {"ticker": "GOOG", "name": "Alphabet Inc. (Class C)", "sector": "Communication Services"},
            {"ticker": "FOXA", "name": "Fox Corporation (Class A)", "sector": "Communication Services"},
            {"ticker": "FOX", "name": "Fox Corporation (Class B)", "sector": "Communication Services"},
            {"ticker": "NWSA", "name": "News Corp (Class A)", "sector": "Communication Services"},
            {"ticker": "NWS", "name": "News Corp (Class B)", "sector": "Communication Services"},
            {"ticker": "AAPL", "name": "Apple Inc.", "sector": "Technology"},
            {"ticker": "BRK.B", "name": "Berkshire Hathaway", "sector": "Financials"}]
    kept, dropped = dedupe_share_classes(rows)
    assert [r["ticker"] for r in kept] == ["GOOGL", "FOXA", "NWSA", "AAPL", "BRK.B"]
    assert dropped == [("GOOG", "GOOGL"), ("FOX", "FOXA"), ("NWS", "NWSA")]

"""Scoring v2 blocks: metric formulas, residual momentum, imputation, block coverage, distress gate, peer groups."""
import importlib, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import pandas as pd
import pytest
from screener import scoring_v2 as S
from screener.config import V2_BLOCK_WEIGHTS, V2_IMPUTE_PCT, V2_METRICS, V2_SECTOR_METRICS
from screener.data_v2 import residual_momentum


def v2rec(ebit=10e9, ebitda=12e9, gp=30e9, ta=100e9, ta0=96e9, ni=8e9, cfo=9e9, debt=20e9, cash=5e9, eq=40e9,
          ic=60e9, intexp=1e9, div=-3e9, rep=-2e9, iss=0.5e9, wc=10e9, re_=50e9, tl=60e9, rev=50e9):
    return {"income": {"EBIT": ebit, "EBITDA": ebitda, "Gross Profit": gp, "Net Income": ni, "Interest Expense": intexp,
                       "Tax Rate For Calcs": 0.2, "Total Revenue": rev},
            "cashflow": {"Operating Cash Flow": cfo, "Cash Dividends Paid": div, "Repurchase Of Capital Stock": rep,
                         "Issuance Of Capital Stock": iss},
            "balance": {"Total Assets": ta, "Total Debt": debt, "Cash And Cash Equivalents": cash, "Stockholders Equity": eq,
                        "Invested Capital": ic, "Working Capital": wc, "Retained Earnings": re_,
                        "Total Liabilities Net Minority Interest": tl},
            "balance_yago": {"Total Assets": ta0, "Stockholders Equity": eq},
            "eps_trend": {"+1y": {"current": 5.5, "90daysAgo": 5.0}, "0y": {"current": 5.0, "90daysAgo": 5.0}},
            "eps_revisions": {"+1y": {"upLast30days": 6, "downLast30days": 1}}}


def base_row(t, sector="Industrials", sub="Industrial Machinery & Supplies & Components", price=100.0, mcap_b=100.0,
             fcf=5.0, pb=3.0):
    return {"ticker": t, "name": t, "sector": sector, "sub_industry": sub, "price": price, "market_cap_b": mcap_b,
            "fcf_yield": fcf, "price_to_book": pb, "_pen_price_to_book": False, "flags": None}


FUND = {"forwardEps": 6.0, "numberOfAnalystOpinions": 10}


def test_altman_z_formula():
    z = S.altman_z(wc=10, re_=20, ebit=15, mve=200, tl=100, sales=150, ta=100)
    assert abs(z - (1.2 * .1 + 1.4 * .2 + 3.3 * .15 + 0.6 * 2 + 1.0 * 1.5)) < 1e-12
    assert S.altman_z(None, 1, 1, 1, 1, 1, 1) is None and S.altman_z(1, 1, 1, 1, 0, 1, 1) is None


def test_revisions():
    assert abs(S.eps_revision({"+1y": {"current": 5.5, "90daysAgo": 5.0}, "0y": {"current": 5.0, "90daysAgo": 5.0}}) - 5.0) < 1e-9
    assert S.eps_revision({"0y": {"current": 0.02, "90daysAgo": 0.01}}) is None      # tiny base: unreliable
    assert S.eps_revision({"0y": {"current": 2.0, "90daysAgo": None, "60daysAgo": 1.0}}) == 100.0
    assert S.revision_breadth({"+1y": {"upLast30days": 6, "downLast30days": 1}}, 10) == 0.5
    assert S.revision_breadth({}, 10) is None


def test_metric_formulas():
    m, d = S.v2_metrics(base_row("A"), FUND, v2rec(), {"resid_mom": 1.2, "mom_12_1": 0.3})
    ev = 100e9 + 20e9 - 5e9
    assert abs(m["ebit_ev"] - 10e9 / ev) < 1e-12 and abs(d["ev_ebit"] - ev / 10e9) < 1e-9
    assert m["fwd_ey"] == 0.06
    assert m["gpa"] == 0.3
    assert abs(m["roic"] - 10e9 * 0.8 / 60e9) < 1e-12
    assert abs(m["accruals"] - (8e9 - 9e9) / 98e9) < 1e-12
    assert abs(m["nd_ebitda"] - 15e9 / 12e9) < 1e-12
    assert m["int_cov"] == 10.0
    assert abs(m["sh_yield"] - (3e9 + 2e9 - 0.5e9) / 100e9) < 1e-12
    assert m["resid_mom"] == 1.2 and d["mom_12_1"] == 0.3
    assert d["altman_z"] is not None


def test_leverage_penalty_and_ebitda_fallback():
    m, d = S.v2_metrics(base_row("A"), FUND, v2rec(ebitda=-1e9, ebit=None), {})
    assert m["nd_ebitda"] is None and d["_pen_nd_ebitda"] is True
    m, _ = S.v2_metrics(base_row("A"), FUND, v2rec(ebit=None), {})
    assert abs(m["ebit_ev"] - 12e9 / 115e9) < 1e-12                       # EBITDA/EV when EBIT is unavailable


def test_residual_momentum_synthetic():
    idx = pd.date_range("2023-01-31", periods=40, freq="ME")
    rng = np.random.default_rng(0)
    rm = rng.normal(0.01, 0.04, 40)
    noise = rng.normal(0, 0.01, (40, 2))
    up = 1.2 * rm + noise[:, 0]; up[-12:] += 0.02                          # positive residual drift late
    dn = 0.8 * rm + noise[:, 1]; dn[-12:] -= 0.02
    m = pd.DataFrame({"SPY": np.cumprod(1 + rm), "UP": np.cumprod(1 + up), "DN": np.cumprod(1 + dn)}, index=idx)
    out = residual_momentum(m)
    assert out["UP"]["resid_mom"] > 1 and out["DN"]["resid_mom"] < -1
    assert 0.9 < out["UP"]["beta"] < 1.6


def frame(rows, v2=None, fund=None, mom=None):
    base = pd.DataFrame(rows)
    v2 = v2 or {r["ticker"]: v2rec() for r in rows}
    fund = fund or {r["ticker"]: FUND for r in rows}
    return S.build_v2(base, fund, v2, mom or {r["ticker"]: {"resid_mom": 0.0, "mom_12_1": 0.1} for r in rows})


def test_imputation_and_block_scores():
    rows = [base_row(f"T{i}", fcf=float(i)) for i in range(6)]
    v2 = {r["ticker"]: v2rec(ebit=(i + 1) * 1e9) for i, r in enumerate(rows)}
    v2["T0"]["income"].pop("Gross Profit")                                # one quality metric missing -> imputed 25
    df = S.score_v2(frame(rows, v2)).set_index("ticker")
    q = [k for k in V2_SECTOR_METRICS["default"] if V2_METRICS[k][0] == "quality"]
    w = {k: V2_METRICS[k][2] for k in q}
    exp = sum((V2_IMPUTE_PCT if k == "gpa" else df.loc["T0", f"p_{k}"]) * w[k] for k in q) / sum(w.values())
    assert abs(df.loc["T0", "blk_quality"] - round(exp, 1)) < 0.11
    assert df["blk_value"].idxmax() == "T5"                               # highest EBIT/EV and FCF
    assert set(df["blocks_present"]) == {3}


def test_two_of_three_blocks_required():
    rows = [base_row(f"T{i}") for i in range(4)]
    v2 = {r["ticker"]: v2rec() for r in rows}
    v2["T0"] = {}                                                          # no statements, no estimates
    mom = {r["ticker"]: {"resid_mom": float(i)} for i, r in enumerate(rows)}
    mom["T0"] = {}
    fund = {r["ticker"]: FUND for r in rows}
    fund["T0"] = {}
    rows[0]["fcf_yield"] = None
    df = S.score_v2(frame(rows, v2, fund, mom)).set_index("ticker")
    assert pd.isna(df.loc["T0", "composite"]) and "thin" in df.loc["T0", "flags"]
    assert df.drop("T0")["composite"].notna().all()


def test_composite_weights():
    rows = [base_row(f"T{i}") for i in range(5)]
    df = S.score_v2(frame(rows))
    r = df.iloc[0]
    exp = sum(r[f"blk_{b}"] * V2_BLOCK_WEIGHTS[b] for b in ("value", "quality", "momentum", "yield")) / 100
    assert abs(r["composite"] - exp) < 0.11
    assert sum(V2_BLOCK_WEIGHTS.values()) == 100


def test_distress_shown_but_not_in_top5():
    rows = [base_row(f"T{i}", fcf=float(10 - i)) for i in range(8)]
    v2 = {r["ticker"]: v2rec() for r in rows}
    v2["T0"] = v2rec(wc=-50e9, re_=-80e9, tl=400e9, rev=5e9, intexp=5e9)  # best value, Z in distress, cover 2x
    v2["T1"] = v2rec(wc=-50e9, re_=-80e9, tl=400e9, rev=5e9)              # low Z but cover 10x: not distress
    df = S.score_v2(frame(rows, v2)).set_index("ticker")
    assert "distress" in df.loc["T0", "flags"] and df.loc["T0", "sector_rank"] > 5
    assert df.loc["T0", "composite"] == df.loc["T0", "composite"]          # still scored and shown
    assert "lowz" in df.loc["T1", "flags"] and "distress" not in df.loc["T1", "flags"]


def test_distress_not_applied_to_financials_utilities_reits():
    for sector, sub in (("Utilities", "Electric Utilities"), ("Real Estate", "Office REITs"), ("Financials", "Diversified Banks")):
        rows = [base_row(f"T{i}", sector=sector, sub=sub) for i in range(4)]
        v2 = {r["ticker"]: v2rec(wc=-50e9, re_=-80e9, tl=400e9, rev=5e9) for r in rows}
        df = S.score_v2(frame(rows, v2))
        assert not df["distress"].any(), sector


def test_sector_metric_sets():
    fin = [base_row(f"F{i}", sector="Financials", sub="Diversified Banks", pb=1 + i / 2) for i in range(5)]
    df = S.score_v2(frame(fin))
    for k in ("ebit_ev", "fcf_yield", "gpa", "accruals", "nd_ebitda"):
        assert df[f"m_{k}"].isna().all() and df[f"p_{k}"].isna().all(), k
    assert df["p_bp"].notna().all() and df["p_roe"].notna().all()
    reit = [base_row(f"R{i}", sector="Real Estate", sub="Office REITs") for i in range(5)]
    df = S.score_v2(frame(reit))
    assert df["m_fwd_ey"].isna().all() and df["m_ebit_ev"].isna().all() and df["m_fcf_yield"].isna().all()
    assert df["m_ebitda_ev"].notna().all() and df["m_ffo_yield"].notna().all()


def test_negative_book_penalized_for_financials():
    fin = [base_row(f"F{i}", sector="Financials", sub="Diversified Banks", pb=1 + i) for i in range(4)]
    fin[0]["price_to_book"] = None; fin[0]["_pen_price_to_book"] = True
    df = S.score_v2(frame(fin)).set_index("ticker")
    assert df.loc["F0", "p_bp"] == 0.0


def test_peer_group_vs_sector():
    big = [base_row(f"S{i}", sector="Technology", sub="Semiconductors") for i in range(15)]
    small = [base_row(f"H{i}", sector="Technology", sub="Technology Hardware, Storage & Peripherals") for i in range(3)]
    df = S.build_v2(pd.DataFrame(big + small), {r["ticker"]: FUND for r in big + small},
                    {r["ticker"]: v2rec() for r in big + small}, {})
    pg = dict(zip(df["ticker"], df["peer_group"]))
    assert pg["S0"] == "Semiconductors & Semiconductor Equipment" and pg["H0"] == "Technology"


def test_buffer_never_holds_distress():
    rows = [base_row(f"T{i}", fcf=float(10 - i)) for i in range(8)]
    v2 = {r["ticker"]: v2rec() for r in rows}
    v2["T1"] = v2rec(wc=-50e9, re_=-80e9, tl=400e9, rev=5e9, intexp=5e9)
    df = S.score_v2(frame(rows, v2))
    out, held = S.apply_rank_buffer_v2(df, {"Industrials": ["T0", "T1", "T2", "T3", "T4"]}, top=5, margin=1.0)
    o = out.set_index("ticker")
    assert o.loc["T1", "sector_rank"] > 5 and (o["sector_rank"] <= 5).sum() == 5


def test_flag_defaults_off(monkeypatch):
    monkeypatch.delenv("BLINK_SCORING", raising=False)
    import screener.config as C
    importlib.reload(C)
    assert C.SCORING_VERSION == "v1"
    monkeypatch.setenv("BLINK_SCORING", "v2"); importlib.reload(C)
    assert C.SCORING_VERSION == "v2"
    monkeypatch.setenv("BLINK_SCORING", "bogus"); importlib.reload(C)
    assert C.SCORING_VERSION == "v1"
    monkeypatch.delenv("BLINK_SCORING"); importlib.reload(C)


# ---- relative trailing-vs-forward gap (display-only flags) ----
def test_implied_growth_and_history():
    assert S.implied_growth(2.0, 5.0) == 2.5
    assert S.implied_growth(-1.0, 5.0) is None and S.implied_growth(2.0, None) is None
    assert S.eps_history_growth({"2023": 1.0, "2024": 2.0, "2025": -1.0, "2026": 3.0}) == [2.0]


def gap_frame(gs, sub="Semiconductors", sector="Technology", hist=None):
    rows = [base_row(f"G{i}", sector=sector, sub=sub) for i in range(len(gs))]
    fund = {r["ticker"]: {"trailingEps": 1.0, "forwardEps": g, "numberOfAnalystOpinions": 10} for r, g in zip(rows, gs)}
    v2 = {r["ticker"]: {**v2rec(), "eps_hist": (hist or {}).get(r["ticker"], {})} for r in rows}
    return S.score_v2(S.build_v2(pd.DataFrame(rows), fund, v2, {})).set_index("ticker")


def test_gap_vs_peers_uses_sub_industry_median_and_p90():
    gs = [1.05, 1.1, 1.1, 1.12, 1.15, 1.08, 1.1, 1.2, 1.1, 2.6]          # 10 peers in one sub-industry
    df = gap_frame(gs)
    assert df.loc["G9", "g_peer"] == "Semiconductors" and df.loc["G9", "g_peer_n"] == 10
    assert abs(df.loc["G9", "g_peer_med"] - 1.1) < 1e-9
    assert "gap_peer" in df.loc["G9", "flags"] and df.loc["G9", "g_peer_pct"] == 100
    assert not any(isinstance(f, str) and "gap_peer" in f for f in df.drop("G9")["flags"])   # 1.2 is above p90 but below the 1.25 floor


def test_gap_vs_peers_cyclical_industry_not_flagged():
    gs = [2.0, 2.2, 2.4, 1.9, 2.1, 2.3, 2.5, 2.2, 2.0, 2.6]              # everyone expects a rebound
    df = gap_frame(gs)
    assert df.loc["G9", "g_peer_med"] > 2.0
    assert not any(isinstance(f, str) and "gap_peer" in f for f in df.drop("G9")["flags"])


def test_small_sub_industry_falls_back_to_group():
    df = gap_frame([1.1, 1.2, 3.0], sub="Semiconductors")
    assert df.loc["G0", "g_peer"] in ("Semiconductors & Semiconductor Equipment", "Technology")


def test_gap_vs_history():
    hist = {"G0": {"2022": 1.0, "2023": 1.05, "2024": 1.1, "2025": 1.15},  # steady ~5%/yr, now 2.6x -> flag
            "G1": {"2022": 1.0, "2023": 3.0, "2024": 1.0, "2025": 4.0}}    # cyclical, has done 3-4x before -> no flag
    df = gap_frame([2.6, 2.6, 1.1, 1.1, 1.1], hist=hist)
    assert "gap_hist" in df.loc["G0", "flags"]
    f1 = df.loc["G1", "flags"]
    assert not (isinstance(f1, str) and "gap_hist" in f1)
    assert df.loc["G2", "g_hist_n"] == 0                                  # no history -> never flagged

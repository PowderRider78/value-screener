"""Scoring v2: Value / Quality / Momentum+revisions / Shareholder-yield blocks (see config.V2_*).

Each metric is a percentile (0-100, 100 = best) within the stock's peer group: its GICS industry group when that
group has >= V2_GROUP_MIN names in the universe, otherwise its GICS sector. Inside a block, metrics are averaged
with their weights; a missing metric scores V2_IMPUTE_PCT (25th percentile) as long as the block has at least one
real metric, otherwise the block is missing. Composite = weighted mean of the blocks present (yield is imputed at
25 when missing). Fewer than V2_MIN_BLOCKS of value/quality/momentum -> unranked ("thin" flag).
Top 5 per sector: Altman-Z distress names are shown but ranked after every non-distress name.
"""
import math
import numpy as np
import pandas as pd
from .config import (V2_BLOCK_WEIGHTS, V2_MAIN_BLOCKS, V2_MIN_BLOCKS, V2_IMPUTE_PCT, V2_GROUP_MIN, V2_METRICS,
                     V2_SECTOR_METRICS, V2_DISTRESS_Z, V2_DISTRESS_SKIP_SECTORS, V2_KNIFE_DECILE,
                     V2_DISTRESS_MAX_COVER, V2_DISTRESS_MIN_ND_EBITDA)
from .config import (GAP_PEER_MIN_SUB, GAP_PEER_PCTL, GAP_PEER_MED_MULT, GAP_MIN_G, GAP_HIST_MULT,
                     GAP_HIST_MIN_YEARS)
from .gics import SUB_TO_GROUP
from .data import _num

BLOCKS = ("value", "quality", "momentum", "yield")


def sector_metrics(sector):
    return V2_SECTOR_METRICS.get(sector, V2_SECTOR_METRICS["default"])


def _div(a, b):
    if a is None or b is None or b == 0:
        return None
    v = a / b
    return v if math.isfinite(v) else None


def _first(d, *keys):
    for k in keys:
        v = _num((d or {}).get(k))
        if v is not None:
            return v
    return None


def altman_z(wc, re_, ebit, mve, tl, sales, ta):
    """Altman (1968): 1.2 WC/TA + 1.4 RE/TA + 3.3 EBIT/TA + 0.6 MVE/TL + 1.0 Sales/TA."""
    if None in (wc, re_, ebit, mve, tl, sales, ta) or ta <= 0 or tl <= 0:
        return None
    return 1.2 * wc / ta + 1.4 * re_ / ta + 3.3 * ebit / ta + 0.6 * mve / tl + 1.0 * sales / ta


def eps_revision(trend):
    """Mean % change of FY0 and FY1 consensus EPS over the last 90 days (60 if 90 is missing)."""
    out = []
    for p in ("0y", "+1y"):
        t = (trend or {}).get(p) or {}
        cur, old = _num(t.get("current")), _num(t.get("90daysAgo")) or _num(t.get("60daysAgo"))
        if cur is not None and old is not None and abs(old) >= 0.05:
            out.append((cur - old) / abs(old) * 100)
    return float(np.mean(out)) if out else None


def revision_breadth(revs, n_analysts):
    up = down = 0.0
    seen = False
    for p in ("0y", "+1y"):
        r = (revs or {}).get(p) or {}
        u, d = _num(r.get("upLast30days")), _num(r.get("downLast30days"))
        if u is not None or d is not None:
            seen = True
            up += u or 0; down += d or 0
    if not seen:
        return None
    return (up - down) / max(n_analysts or 0, up + down, 1.0)


def v2_metrics(row, f, v, mom):
    """Raw v2 metrics + display values for one stock. row = round-1 base row (prices already fresh)."""
    inc, cf, bs, bsy = (v or {}).get("income", {}), (v or {}).get("cashflow", {}), (v or {}).get("balance", {}), (v or {}).get("balance_yago", {})
    px = row["price"]
    mcap = row["market_cap_b"] * 1e9 if row.get("market_cap_b") else None
    sector = row["sector"]
    debt = _first(bs, "Total Debt")
    cash = _first(bs, "Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents")
    if debt is None:
        debt = _num(f.get("totalDebt"))
    if cash is None:
        cash = _num(f.get("totalCash"))
    ev = (mcap + (debt or 0) - (cash or 0)) if mcap else None
    if ev is not None and ev <= 0:
        ev = None
    ebit = _first(inc, "EBIT", "Operating Income")
    ebitda = _first(inc, "EBITDA", "Normalized EBITDA") or _num(f.get("ebitda"))
    ni = _first(inc, "Net Income Common Stockholders", "Net Income")
    cfo = _first(cf, "Operating Cash Flow")
    ta, ta0 = _first(bs, "Total Assets"), _first(bsy, "Total Assets")
    eq, eq0 = _first(bs, "Stockholders Equity", "Common Stock Equity"), _first(bsy, "Stockholders Equity")
    avg_ta = (ta + ta0) / 2 if ta and ta0 else ta
    avg_eq = (eq + eq0) / 2 if eq and eq0 else eq
    net_debt = (debt - (cash or 0)) if debt is not None else _first(bs, "Net Debt")
    tax = _num(inc.get("Tax Rate For Calcs"))
    tax = min(max(tax, 0.0), 0.35) if tax is not None else 0.21
    ic = _first(bs, "Invested Capital")
    intexp = _first(inc, "Interest Expense")
    feps = _num(f.get("forwardEps"))
    m = {}
    m["ebit_ev"] = _div(ebit if ebit is not None else ebitda, ev)
    m["ebitda_ev"] = _div(ebitda, ev)
    m["fwd_ey"] = _div(feps, px)
    m["fcf_yield"] = row.get("fcf_yield") / 100 if row.get("fcf_yield") is not None else None
    pb = row.get("price_to_book")
    m["bp"] = 1 / pb if pb else None
    dna = _first(cf, "Depreciation And Amortization", "Depreciation Amortization Depletion") or _first(inc, "Reconciled Depreciation")
    gain = _first(cf, "Gain Loss On Sale Of PPE")
    m["ffo_yield"] = _div(ni + (dna or 0) + (gain or 0), mcap) if ni is not None else None   # cash-flow gains are sign-reversed adjustments
    m["gpa"] = _div(_first(inc, "Gross Profit"), ta)
    m["roic"] = _div(ebit * (1 - tax), ic) if (ebit is not None and ic and ic > 0) else None
    m["roe"] = _div(ni, avg_eq) if (avg_eq and avg_eq > 0) else None
    m["accruals"] = _div(ni - cfo, avg_ta) if (ni is not None and cfo is not None) else None
    if net_debt is not None and ebitda is not None:
        m["nd_ebitda"] = net_debt / ebitda if ebitda > 0 else (None if net_debt <= 0 else None)
    else:
        m["nd_ebitda"] = None
    pen_lev = net_debt is not None and net_debt > 0 and ebitda is not None and ebitda <= 0
    if ebit is not None and intexp is not None and intexp > 0:
        m["int_cov"] = min(ebit / intexp, 100.0)
    elif ebit is not None and ebit > 0 and (intexp is None or intexp == 0) and (debt or 0) == 0:
        m["int_cov"] = 100.0
    else:
        m["int_cov"] = None
    m["eq_assets"] = _div(eq, ta) if eq is not None else None
    mo = (mom or {})
    m["resid_mom"] = _num(mo.get("resid_mom"))
    m["eps_rev"] = eps_revision((v or {}).get("eps_trend"))
    m["rev_breadth"] = revision_breadth((v or {}).get("eps_revisions"), _num(f.get("numberOfAnalystOpinions")))
    if v and (cf or inc):
        div = _num(cf.get("Cash Dividends Paid")) or 0.0
        rep = _num(cf.get("Repurchase Of Capital Stock")) or 0.0
        iss = _num(cf.get("Issuance Of Capital Stock")) or 0.0
        m["sh_yield"] = _div(-(div + rep) - iss, mcap) if cf else None
    else:
        m["sh_yield"] = None
    z = altman_z(_first(bs, "Working Capital"), _first(bs, "Retained Earnings"), ebit, mcap,
                 _first(bs, "Total Liabilities Net Minority Interest"), _first(inc, "Total Revenue"), ta)
    disp = {"ev_ebit": _div(ev, ebit) if ebit and ebit > 0 else None, "altman_z": z, "_ebit": ebit,
            "mom_12_1": _num(mo.get("mom_12_1")), "_pen_nd_ebitda": pen_lev,
            "_pen_bp": bool(row.get("_pen_price_to_book"))}
    return m, disp


def implied_growth(teps, feps):
    """g = forward EPS / trailing EPS (both positive), i.e. trailing P/E / forward P/E."""
    if teps is None or feps is None or teps <= 0 or feps <= 0:
        return None
    return feps / teps


def eps_history_growth(eps_hist):
    """Year-on-year annual EPS growth ratios (positive EPS both years), oldest first."""
    if not eps_hist:
        return []
    ser = [v for _, v in sorted(eps_hist.items())]
    return [b / a for a, b in zip(ser, ser[1:]) if a and b and a > 0 and b > 0]


def gap_context(df):
    """Relative trailing-vs-forward gap: compares each stock's implied growth g with its peers (sub-industry with
    >= GAP_PEER_MIN_SUB valid names, else industry group, else sector) and with its own annual EPS growth history.
    Adds g_implied, g_peer, g_peer_n, g_peer_med, g_peer_p90, g_peer_pct, g_hist_med, g_hist_max, g_hist_n and the
    booleans gap_peer / gap_hist (display-only flags)."""
    df = df.copy()
    g = pd.to_numeric(df["g_implied"], errors="coerce")
    grp = df["sub_industry"].map(lambda s: SUB_TO_GROUP.get(str(s)))
    n_sub = g.notna().groupby(df["sub_industry"]).transform("sum")
    n_grp = g.notna().groupby(grp.fillna(df["sector"])).transform("sum")
    peer = np.where(n_sub >= GAP_PEER_MIN_SUB, df["sub_industry"],
                    np.where((n_grp >= GAP_PEER_MIN_SUB) & grp.notna(), grp.fillna(""), df["sector"]))
    df["g_peer"] = peer
    stats = g.groupby(df["g_peer"]).agg(["median", lambda s: s.quantile(GAP_PEER_PCTL), "count"])
    stats.columns = ["med", "p90", "n"]
    df["g_peer_med"] = df["g_peer"].map(stats["med"])
    df["g_peer_p90"] = df["g_peer"].map(stats["p90"])
    df["g_peer_n"] = df["g_peer"].map(stats["n"]).astype("Int64")
    df["g_peer_pct"] = (g.groupby(df["g_peer"]).rank(pct=True) * 100).round(0)
    df["gap_peer"] = g.notna() & (g >= GAP_MIN_G) & ((g > df["g_peer_p90"]) | (g > GAP_PEER_MED_MULT * df["g_peer_med"])) \
        & (df["g_peer_n"].fillna(0) >= 5)
    hist = df["_eps_hist"].map(eps_history_growth) if "_eps_hist" in df else pd.Series([[]] * len(df), index=df.index)
    df["g_hist_n"] = hist.map(len)
    df["g_hist_med"] = hist.map(lambda h: float(np.median(h)) if h else np.nan)
    df["g_hist_max"] = hist.map(lambda h: float(max(h)) if h else np.nan)
    df["gap_hist"] = g.notna() & (g >= GAP_MIN_G) & (df["g_hist_n"] >= GAP_HIST_MIN_YEARS) \
        & (g >= GAP_HIST_MULT * df["g_hist_med"]) & (g > df["g_hist_max"])
    return df


def peer_groups(df):
    grp = df["sub_industry"].map(lambda s: SUB_TO_GROUP.get(str(s), None))
    counts = grp.value_counts()
    use = grp.where(grp.map(lambda g: g is not None and counts.get(g, 0) >= V2_GROUP_MIN), None)
    return use.fillna(df["sector"])


def build_v2(base, fundamentals, v2data, momentum):
    """Add v2 raw metrics to the round-1 base rows (one row per stock)."""
    recs = []
    for _, row in base.iterrows():
        t = row["ticker"]
        m, d = v2_metrics(row, fundamentals.get(t, {}), v2data.get(t), (momentum or {}).get(t))
        allowed = set(sector_metrics(row["sector"]))
        rec = {f"m_{k}": (val if k in allowed else None) for k, val in m.items()}
        rec.update(d)
        f = fundamentals.get(t, {})
        rec["g_implied"] = implied_growth(_num(f.get("trailingEps")), _num(f.get("forwardEps")))
        rec["_eps_hist"] = (v2data.get(t) or {}).get("eps_hist") or {}
        recs.append(rec)
    out = pd.concat([base.reset_index(drop=True), pd.DataFrame(recs)], axis=1)
    out["peer_group"] = peer_groups(out)
    return gap_context(out)


def score_v2(df, top=5):
    """Percentiles within peer group -> block scores -> composite -> sector rank (distress after the rest)."""
    if df.empty:
        return df
    df = df.copy()
    for k, (block, direction, w) in V2_METRICS.items():
        col = f"m_{k}"
        vals = pd.to_numeric(df[col], errors="coerce")
        # big industry groups rank within the group; everyone else ranks against the whole sector
        in_group = df["peer_group"] != df["sector"]
        pct = pd.Series(np.nan, index=df.index)
        for key, mask in (("peer_group", in_group), ("sector", ~in_group)):
            p_ = vals.groupby(df[key]).rank(pct=True, ascending=(direction == "high")) * 100
            n_ = vals.notna().groupby(df[key]).transform("sum")
            p_[(n_ == 1) & vals.notna()] = 50.0
            pct[mask] = p_[mask]
        pen = df.get(f"_pen_{k}")
        if pen is not None:
            pen = pen.fillna(False).astype(bool)
            # penalties only where the metric applies to the sector
            applies = df["sector"].map(lambda s: k in sector_metrics(s))
            pct[pen & applies] = 0.0
        df[f"p_{k}"] = pct.round(1)
    blocks = {b: [] for b in BLOCKS}
    for i, r in df.iterrows():
        allowed = sector_metrics(r["sector"])
        for b in BLOCKS:
            ms = [k for k in allowed if V2_METRICS[k][0] == b]
            real = [k for k in ms if pd.notna(r[f"p_{k}"])]
            if not real:
                blocks[b].append(np.nan)
                continue
            num = sum((r[f"p_{k}"] if pd.notna(r[f"p_{k}"]) else V2_IMPUTE_PCT) * V2_METRICS[k][2] for k in ms)
            blocks[b].append(num / sum(V2_METRICS[k][2] for k in ms))
    for b in BLOCKS:
        df[f"blk_{b}"] = np.round(blocks[b], 1)
    n_main = df[[f"blk_{b}" for b in V2_MAIN_BLOCKS]].notna().sum(axis=1)
    yld = df["blk_yield"].fillna(V2_IMPUTE_PCT)
    num = sum(df[f"blk_{b}"].fillna(0) * V2_BLOCK_WEIGHTS[b] for b in V2_MAIN_BLOCKS) + yld * V2_BLOCK_WEIGHTS["yield"]
    den = sum(df[f"blk_{b}"].notna() * V2_BLOCK_WEIGHTS[b] for b in V2_MAIN_BLOCKS) + V2_BLOCK_WEIGHTS["yield"]
    df["composite"] = (num / den).round(1)
    df["blocks_present"] = n_main
    df.loc[n_main < V2_MIN_BLOCKS, "composite"] = np.nan
    df["coverage"] = (n_main / len(V2_MAIN_BLOCKS)).round(2)
    # flags
    knife_cut = df["mom_12_1"].quantile(V2_KNIFE_DECILE) if df["mom_12_1"].notna().sum() >= 20 else None
    low_z = (df["altman_z"].notna() & (df["altman_z"] < V2_DISTRESS_Z) & ~df["sector"].isin(V2_DISTRESS_SKIP_SECTORS))
    weak_service = ((df["m_int_cov"] < V2_DISTRESS_MAX_COVER) | (df["m_nd_ebitda"] > V2_DISTRESS_MIN_ND_EBITDA)
                    | df["_pen_nd_ebitda"].fillna(False).astype(bool) | (df["_ebit"].fillna(1) <= 0))
    distress = low_z & weak_service.fillna(False)
    lowz_only = low_z & ~distress
    knife = df["mom_12_1"].notna() & (df["mom_12_1"] <= knife_cut) if knife_cut is not None else pd.Series(False, index=df.index)
    thin = n_main < V2_MIN_BLOCKS
    df["distress"] = distress

    def addflags(cur, extra):
        fl = [x for x in (cur.split(",") if isinstance(cur, str) and cur else []) if x != "held"] + extra
        return ",".join(fl) if fl else None
    gp = df["gap_peer"] if "gap_peer" in df else pd.Series(False, index=df.index)
    gh = df["gap_hist"] if "gap_hist" in df else pd.Series(False, index=df.index)
    df["flags"] = [addflags(c, [n for n, on in (("gap_peer", a), ("gap_hist", b), ("distress", d), ("lowz", z), ("knife", k), ("thin", t)) if on])
                   for c, a, b, d, z, k, t in zip(df["flags"], gp, gh, distress, lowz_only, knife, thin)]
    # rank: non-distress by composite first, then distress names, then unranked
    df["_rk_key"] = df["composite"] - distress.astype(float) * 1000
    df["sector_rank"] = df.groupby("sector")["_rk_key"].rank(ascending=False, method="first")
    df.loc[df["composite"].isna(), "sector_rank"] = np.nan
    df["sector_rank"] = df["sector_rank"].astype("Int64")
    df = df.drop(columns=["_rk_key"]).sort_values(["sector", "sector_rank"], na_position="last")
    return df


def apply_rank_buffer_v2(df, prev_top, top=5, margin=1.0):
    """Round-1 rank buffer, applied to the non-distress names only (a distress incumbent is never held)."""
    from .scoring import apply_rank_buffer
    if df.empty or not prev_top:
        return df, 0
    ok = df[~df["distress"] & df["composite"].notna()]
    rest = df.drop(ok.index)
    buf, held = apply_rank_buffer(ok, prev_top, top=top, margin=margin)
    # distress / unranked rows keep ranks after the eligible ones
    parts = [buf]
    for s, g in rest.groupby("sector"):
        n_ok = int((buf["sector"] == s).sum())
        g = g.copy()
        has = g["composite"].notna()
        g.loc[has, "sector_rank"] = g.loc[has, "composite"].rank(ascending=False, method="first").astype(int) + n_ok
        parts.append(g)
    out = pd.concat(parts)
    out["sector_rank"] = out["sector_rank"].astype("Int64")
    return out.sort_values(["sector", "sector_rank"], na_position="last"), held

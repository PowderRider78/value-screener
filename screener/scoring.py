"""Metric derivation and composite scoring."""
import time
import pandas as pd
from .config import (METRICS, MIN_WEIGHT_COVERAGE, MIN_ANALYSTS, UPSIDE_CAP_PCT, SECTOR_EXCLUDED, PEG_MIN,
                     PEG_MIN_GROWTH_PCT, PEAK_FWD_PE, PEAK_EPS_MULT, GAP_EPS_MULT, RANK_BUFFER_POINTS)


def _num(v):
    try:
        f = float(v)
        return f if f == f and abs(f) != float("inf") else None
    except (TypeError, ValueError):
        return None


def upside_flag(upside, n_analysts):
    """'few' = fewer than MIN_ANALYSTS (or count unknown), 'extreme' = upside over the cap, else None."""
    if upside is None:
        return None
    if n_analysts is None or n_analysts < MIN_ANALYSTS:
        return "few"
    return "extreme" if upside > UPSIDE_CAP_PCT else None


def scored_upside(upside, n_analysts):
    if upside is None or n_analysts is None or n_analysts < MIN_ANALYSTS:
        return None
    return min(upside, UPSIDE_CAP_PCT)


def dividend_yield(f):
    """(percent, source). Yahoo's dividendYield is in PERCENT (checked against cash dividends paid over the last
    12 months, `_div_ttm`). A missing value is a data gap (None), not 0%: a real non-payer is confirmed by an empty
    dividend history. If Yahoo claims far more than was actually paid, the history wins; if it claims less (the 12 months include a special dividend) Yahoo's regular rate is kept.
    Sources: info | history | history-nonpayer | info-fraction | history-override | missing"""
    info = _num(f.get("dividendYield"))
    ttm, ref = _num(f.get("_div_ttm")), _num(f.get("_ref_price"))
    hist = (ttm / ref * 100) if (ttm is not None and ref) else None
    if hist is None:                                   # no history to check against
        return (info, "info") if info is not None else (None, "missing")
    if ttm == 0:
        if info and info > 0.05:                       # Yahoo says it pays, history says nothing paid in 12 months
            return info, "info"
        return 0.0, "history-nonpayer"
    if info is None:
        return hist, "history"
    ratio = info / hist if hist else None
    if ratio is not None and 0.005 <= ratio <= 0.02:   # looks like a fraction (0.0224 vs 2.24)
        return info * 100, "info-fraction"
    if ratio is not None and ratio > 2.5:              # Yahoo claims far more than was actually paid (cut / suspended)
        return hist, "history-override"
    # ratio < 0.4: the last 12 months hold a special / variable dividend (COST, PGR); Yahoo's rate excludes it, so keep it
    return info, "info"


def peg_reliable(peg_raw, tpe):
    """PEG is only usable when it is >= PEG_MIN and its implied EPS growth (trailing P/E / PEG, in %) is not tiny."""
    if peg_raw is None or peg_raw <= 0:
        return False
    if peg_raw < PEG_MIN:
        return False
    if tpe and tpe > 0 and tpe / peg_raw < PEG_MIN_GROWTH_PCT:
        return False
    return True


def earnings_flags(teps, feps, fpe):
    """'peak' (peak earnings?): forward P/E under PEAK_FWD_PE, or forward EPS more than PEAK_EPS_MULT x trailing.
    'gap' (GAAP vs forward): forward EPS more than GAP_EPS_MULT x trailing GAAP EPS while forward P/E is >= 5,
    which is typically stock-comp / one-offs rather than a cyclical top."""
    out = []
    gap = teps is not None and feps is not None and teps > 0 and feps > GAP_EPS_MULT * teps and (fpe is None or fpe >= PEAK_FWD_PE)
    peak = (fpe is not None and 0 < fpe < PEAK_FWD_PE) or (
        not gap and teps is not None and feps is not None and teps > 0 and feps > PEAK_EPS_MULT * teps)
    if peak:
        out.append("peak")
    if gap:
        out.append("gap")
    return out


def build_rows(universe, fundamentals, prices):
    """Combine universe + cached fundamentals + fresh prices into metric rows.

    Price-dependent ratios are re-scaled by fresh_price / price_at_fundamentals_fetch.
    'Penalty' flags mark negative/zero earnings so scoring can rank them worst
    instead of treating them as missing (which would flatter them).
    """
    rows = []
    now = time.time()
    for u in universe:
        t = u["ticker"]
        f = fundamentals.get(t)
        if not f:
            continue
        ref = _num(f.get("_ref_price"))
        px = _num(prices.get(t)) or ref
        if not px:
            continue
        r = px / ref if ref else 1.0
        teps, feps = _num(f.get("trailingEps")), _num(f.get("forwardEps"))
        tpe, fpe = _num(f.get("trailingPE")), _num(f.get("forwardPE"))
        pb, ps = _num(f.get("priceToBook")), _num(f.get("priceToSalesTrailing12Months"))
        peg_raw = _num(f.get("trailingPegRatio")) or _num(f.get("pegRatio"))
        dy, dy_src = dividend_yield(f)
        bv = _num(f.get("bookValue"))
        neg_book = (pb is not None and pb < 0) or (pb is None and bv is not None and bv < 0)
        flags = earnings_flags(teps, feps, fpe)
        if neg_book:
            flags.append("neg_book")
        if f.get("_stale"):
            flags.append("stale")
        mcap, fcf = _num(f.get("marketCap")), _num(f.get("freeCashflow"))
        # Median target is less swayed by one outlier analyst; fall back to the mean and say so.
        tgt_med, tgt_mean = _num(f.get("targetMedianPrice")), _num(f.get("targetMeanPrice"))
        tgt = tgt_med if tgt_med else tgt_mean
        basis = "median" if tgt_med else ("mean" if tgt_mean else None)
        # count price TARGETS (distinct firms with one in the last 12 months); numberOfAnalystOpinions counts ratings
        n_opin = _num(f.get("numberOfAnalystOpinions"))
        n_tgt = _num(f.get("_n_targets"))
        n_an = n_tgt if n_tgt is not None else n_opin
        upside = ((tgt / px - 1) * 100) if tgt else None
        flag = upside_flag(upside, n_an)
        row = {
            "ticker": t,
            "name": f.get("shortName") or f.get("longName") or u.get("name"),
            "sector": u["sector"],
            "sub_industry": u.get("sub_industry", ""),
            "price": round(px, 2),
            "market_cap_b": round(mcap * r / 1e9, 1) if mcap else None,
            "trailing_pe": tpe * r if tpe and tpe > 0 else None,
            "forward_pe": fpe * r if fpe and fpe > 0 else None,
            "price_to_book": pb * r if pb and pb > 0 else None,    # negative book -> penalty below, flag "neg_book"
            "price_to_sales": ps * r if ps and ps > 0 else None,
            "peg": peg_raw * r if peg_reliable(peg_raw, tpe) else None,
            # None = unknown (Yahoo gap), 0.0 = verified non-payer; see dividend_yield()
            "dividend_yield": (dy / r) if dy is not None else None,
            "fcf_yield": (fcf / (mcap * r) * 100) if (fcf is not None and mcap) else None,
            "analyst_target": tgt,
            "target_basis": basis,
            "num_analysts": f.get("numberOfAnalystOpinions"),
            "num_targets": int(n_tgt) if n_tgt is not None else None,
            "recommendation": f.get("recommendationKey"),
            "upside_pct": upside,
            "upside_flag": flag,
            # what the composite sees: blank when fewer than MIN_ANALYSTS, capped at UPSIDE_CAP_PCT
            "_score_upside_pct": scored_upside(upside, n_an),
            # penalties: negative earnings -> worst rank on that multiple
            "_pen_trailing_pe": (teps is not None and teps <= 0) or (tpe is not None and tpe <= 0),
            "_pen_forward_pe": (feps is not None and feps <= 0) or (fpe is not None and fpe <= 0),
            "_pen_peg": peg_raw is not None and peg_raw <= 0,
            "_pen_price_to_book": neg_book,            # negative equity: worst rank, like negative earnings
            "flags": ",".join(flags) if flags else None,
            "fund_age_h": round((now - f["_fetched_at"]) / 3600, 1) if f.get("_fetched_at") else None,
            "_div_src": dy_src,
            "data_source": f.get("_source", "yahoo") + (" (stale)" if f.get("_stale") else ""),
            "fundamentals_as_of": f.get("_fetched_at"),
        }
        rows.append(row)
    return pd.DataFrame(rows)


def score(df, weights):
    """Within-sector percentile ranks (0-100, 100 = best) -> weighted composite.

    * implied upside is scored from a capped value (UPSIDE_CAP_PCT) and only with >= MIN_ANALYSTS analysts;
      with fewer it is missing, so the other metrics are re-weighted. It is ranked within the sector like the rest.
    * lower-is-better metrics are ranked ascending, higher-is-better descending
    * a metric flagged as a penalty (negative earnings) scores 0 on that metric
    * truly missing metrics are excluded and the remaining weights renormalised
    * stocks covering < MIN_WEIGHT_COVERAGE of total weight are left unranked
    """
    if df.empty:
        return df
    df = df.copy()
    parts = []
    for sector, g in df.groupby("sector"):
        g = g.copy()
        num = pd.Series(0.0, index=g.index)
        wsum = pd.Series(0.0, index=g.index)
        skip = set(SECTOR_EXCLUDED.get(sector, []))
        # coverage is measured against the weights that apply in this sector
        total_w = sum(weights.get(m, 0) for m in METRICS if m not in skip)
        for m, direction in METRICS.items():
            w = weights.get(m, 0)
            if w <= 0 or m in skip:
                continue
            src = "_score_upside_pct" if m == "upside_pct" and "_score_upside_pct" in g else m
            vals = pd.to_numeric(g[src], errors="coerce")
            pct = vals.rank(pct=True, ascending=(direction == "high")) * 100
            n_valid = vals.notna().sum()
            if n_valid == 1:
                pct[vals.notna()] = 50.0
            pen = g.get(f"_pen_{m}")
            if pen is not None:
                pct[pen.fillna(False).astype(bool)] = 0.0
            g[f"pct_{m}"] = pct.round(1)
            has = pct.notna()
            num[has] += pct[has] * w
            wsum[has] += w
        g["coverage"] = (wsum / total_w).round(2)
        g["composite"] = (num / wsum.where(wsum > 0)).round(1)
        g.loc[g["coverage"] < MIN_WEIGHT_COVERAGE, "composite"] = None
        g["sector_rank"] = g["composite"].rank(ascending=False, method="first")
        parts.append(g)
    out = pd.concat(parts).sort_values(["sector", "sector_rank"], na_position="last")
    out["sector_rank"] = out["sector_rank"].astype("Int64")
    return out


def apply_rank_buffer(df, prev_top, top=5, margin=RANK_BUFFER_POINTS):
    """Hysteresis on the top-N: a previous top-N member keeps its slot unless a challenger beats it by `margin`
    composite points (it is judged as composite + margin). Stops names flipping in and out on tiny moves.
    prev_top = {sector: [tickers]} from the last run. Re-ranks within each sector and appends the "held" flag to
    an incumbent that is only in the top N because of the buffer. Returns (df, n_held)."""
    if df is None or df.empty or not prev_top:
        return df, 0
    df = df.copy()
    n_held = 0
    for sector, g in df.groupby("sector"):
        inc = set(prev_top.get(sector, []))
        g = g[g["composite"].notna()]
        if not inc or g.empty:
            continue
        natural = list(g.sort_values("composite", ascending=False, kind="mergesort").index[:top])
        adj = g["composite"] + g["ticker"].isin(inc).astype(float) * margin
        chosen = list(adj.sort_values(ascending=False, kind="mergesort").index[:top])
        if set(chosen) == set(natural):
            continue
        rest = [i for i in g.sort_values("composite", ascending=False, kind="mergesort").index if i not in chosen]
        order = sorted(chosen, key=lambda i: -g.at[i, "composite"]) + rest
        for rank, i in enumerate(order, 1):
            df.at[i, "sector_rank"] = rank
        for i in chosen:
            if i not in natural:
                cur = df.at[i, "flags"]
                df.at[i, "flags"] = "held" if not isinstance(cur, str) or not cur else cur + ",held"
                n_held += 1
    df["sector_rank"] = df["sector_rank"].astype("Int64")
    df = df.sort_values(["sector", "sector_rank"], na_position="last", kind="mergesort")
    return df, n_held

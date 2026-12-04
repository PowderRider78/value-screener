"""Metric derivation and composite scoring."""
import pandas as pd
from .config import METRICS, MIN_WEIGHT_COVERAGE, MIN_ANALYSTS, UPSIDE_CAP_PCT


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


def build_rows(universe, fundamentals, prices):
    """Combine universe + cached fundamentals + fresh prices into metric rows.

    Price-dependent ratios are re-scaled by fresh_price / price_at_fundamentals_fetch.
    'Penalty' flags mark negative/zero earnings so scoring can rank them worst
    instead of treating them as missing (which would flatter them).
    """
    rows = []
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
        peg = _num(f.get("trailingPegRatio")) or _num(f.get("pegRatio"))
        dy = _num(f.get("dividendYield"))
        mcap, fcf = _num(f.get("marketCap")), _num(f.get("freeCashflow"))
        # Median target is less swayed by one outlier analyst; fall back to the mean and say so.
        tgt_med, tgt_mean = _num(f.get("targetMedianPrice")), _num(f.get("targetMeanPrice"))
        tgt = tgt_med if tgt_med else tgt_mean
        basis = "median" if tgt_med else ("mean" if tgt_mean else None)
        n_an = _num(f.get("numberOfAnalystOpinions"))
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
            "price_to_book": pb * r if pb and pb > 0 else None,
            "price_to_sales": ps * r if ps and ps > 0 else None,
            "peg": peg * r if peg and peg > 0 else None,
            # Yahoo omits dividendYield for non-payers -> treat as 0% (a real value, not missing)
            "dividend_yield": (dy / r) if dy is not None else 0.0,
            "fcf_yield": (fcf / (mcap * r) * 100) if (fcf is not None and mcap) else None,
            "analyst_target": tgt,
            "target_basis": basis,
            "num_analysts": f.get("numberOfAnalystOpinions"),
            "recommendation": f.get("recommendationKey"),
            "upside_pct": upside,
            "upside_flag": flag,
            # what the composite sees: blank when fewer than MIN_ANALYSTS, capped at UPSIDE_CAP_PCT
            "_score_upside_pct": scored_upside(upside, n_an),
            # penalties: negative earnings -> worst rank on that multiple
            "_pen_trailing_pe": (teps is not None and teps <= 0) or (tpe is not None and tpe <= 0),
            "_pen_forward_pe": (feps is not None and feps <= 0) or (fpe is not None and fpe <= 0),
            "_pen_peg": peg is not None and peg <= 0,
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
    total_w = sum(weights.get(m, 0) for m in METRICS)
    parts = []
    for sector, g in df.groupby("sector"):
        g = g.copy()
        num = pd.Series(0.0, index=g.index)
        wsum = pd.Series(0.0, index=g.index)
        for m, direction in METRICS.items():
            w = weights.get(m, 0)
            if w <= 0:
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

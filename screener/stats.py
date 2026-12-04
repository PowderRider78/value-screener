"""Sector average and median over the full S&P 500 universe in each sector.

Averages skip blanks and drop negative or extreme trailing/forward P/E and PEG
so a handful of outliers cannot pull the mean. The median uses every non-blank
value and is the better guide when multiples are skewed. FCF yield is left
blank where it is not scored (see SECTOR_EXCLUDED: Financials, Utilities; Real Estate P/E and PEG). Figures are
equal-weighted (each stock counts once), not weighted by market cap.
"""
from __future__ import annotations

import math
import statistics

from .config import SECTOR_EXCLUDED, SECTOR_EXCLUDED_WHY

# Trailing/forward P/E above this, or PEG above this, is treated as absurd
# and excluded from the *average* only. The median still includes them.
PE_AVG_MAX = 100.0
PEG_AVG_MAX = 10.0
UPSIDE_CAP_PCT = 50.0   # same cap the composite uses
# PEG / FCF also need enough of the sector reporting a value to be meaningful.
MIN_COVERAGE = 0.5
MIN_N = 3

# Numeric columns shown on the dashboard, plus market cap (used on Overview).
STAT_FIELDS = (
    "price",
    "composite",
    "trailing_pe",
    "forward_pe",
    "price_to_book",
    "price_to_sales",
    "peg",
    "dividend_yield",
    "fcf_yield",
    "analyst_target",
    "num_analysts",
    "upside_pct",
    "market_cap_b",
    # scoring v2 display columns (absent in v1 data, so skipped there)
    "blk_value", "blk_quality", "blk_momentum", "blk_yield", "ev_ebit", "m_roic", "m_resid_mom", "m_eps_rev",
    "m_sh_yield", "altman_z",
)

# Display rounding, matching screener.output.ROUND plus nearby columns.
ROUND = {
    "trailing_pe": 2,
    "forward_pe": 2,
    "price_to_book": 2,
    "price_to_sales": 2,
    "peg": 2,
    "dividend_yield": 2,
    "fcf_yield": 2,
    "upside_pct": 1,
    "analyst_target": 2,
    "price": 2,
    "composite": 1,
    "num_analysts": 1,
    "market_cap_b": 1,
}

STATS_NOTE = (
    "Average and median are over every S&P 500 stock in the sector, not just the rows above. "
    "Averages skip blanks and drop trailing/forward P/E at or below 0 or above 100, and PEG at or "
    "below 0 or above 10. The median uses every non-blank value and is the better guide when a few "
    "stocks have extreme multiples. Upside uses only stocks with at least 5 analyst price targets (target = "
    "median analyst target); its average caps each stock at +50%, its median does not. A metric the "
    "score ignores for a sector is blank here too: FCF % for Financials and Utilities, P/E and PEG for Real Estate. "
    "Dual share classes (e.g. GOOGL/GOOG) count once. Equal-weighted (each stock counts once)."
)


def _finite(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def values(rows, key):
    """Non-blank finite values for a metric, in row order.
    Upside only counts stocks with enough analysts (flag != 'few')."""
    out = []
    for r in rows:
        if key == "upside_pct" and isinstance(r, dict) and r.get("upside_flag") == "few":
            continue
        v = r.get(key) if isinstance(r, dict) else (r[key] if key in getattr(r, "index", []) else None)
        f = _finite(v)
        if f is not None:
            out.append(f)
    return out


def for_average(key, vals):
    """Subset of vals used in the average (outlier / sign filters)."""
    if key in ("trailing_pe", "forward_pe"):
        return [v for v in vals if 0 < v <= PE_AVG_MAX]
    if key == "peg":
        return [v for v in vals if 0 < v <= PEG_AVG_MAX]
    if key in ("price_to_book", "price_to_sales"):
        return [v for v in vals if v > 0]
    if key == "upside_pct":
        return [min(v, UPSIDE_CAP_PCT) for v in vals]
    return list(vals)


def _meaningful(sector, key, n_sector, n_vals):
    if key in SECTOR_EXCLUDED.get(sector, ()):      # stats rows follow scoring: not scored -> blank
        return False
    if key in ("peg", "fcf_yield"):
        return n_vals >= MIN_N and n_vals >= MIN_COVERAGE * n_sector
    return n_vals > 0


def _round(key, v):
    d = ROUND.get(key, 2)
    return None if v is None else round(float(v), d)


def summarize_sector(sector, rows):
    n = len(rows)
    average, median, n_used = {}, {}, {}
    for key in STAT_FIELDS:
        vals = values(rows, key)
        if not _meaningful(sector, key, n, len(vals)):
            continue
        if not vals:
            continue
        used = for_average(key, vals)
        median[key] = _round(key, statistics.median(vals))
        n_med, n_avg = len(vals), len(used)
        if used:
            average[key] = _round(key, sum(used) / len(used))
        n_used[key] = {"median": n_med, "average": n_avg}
    return {"n": n, "average": average, "median": median, "n_used": n_used}


def sector_stats(df):
    """Return {sector: summary} for a scored DataFrame (full universe)."""
    out = {}
    if df is None or len(df) == 0:
        return out
    for sector, g in df.groupby("sector", sort=False):
        out[str(sector)] = summarize_sector(str(sector), g.to_dict("records"))
    return out

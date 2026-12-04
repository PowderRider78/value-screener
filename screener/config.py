"""Defaults and configuration."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "cache"
OUTPUT_DIR = ROOT / "output"
LOG_DIR = ROOT / "logs"
STATE_DIR = ROOT / "state"
CONTROL_FILE = STATE_DIR / "control.json"
HISTORY_FILE = STATE_DIR / "history.jsonl"

TZ = "America/New_York"

# Wikipedia GICS name -> display name requested by Matt
SECTOR_MAP = {
    "Information Technology": "Technology",
    "Health Care": "Healthcare",
    "Financials": "Financials",
    "Energy": "Energy",
    "Consumer Discretionary": "Consumer Discretionary",
    "Consumer Staples": "Consumer Staples",
    "Industrials": "Industrials",
    "Materials": "Materials",
    "Communication Services": "Communication Services",
    "Utilities": "Utilities",
    "Real Estate": "Real Estate",
}
SECTORS = list(SECTOR_MAP.values())

# Metric -> direction ("low" = lower is better, "high" = higher is better)
METRICS = {
    "trailing_pe": "low",
    "forward_pe": "low",
    "price_to_book": "low",
    "price_to_sales": "low",
    "peg": "low",
    "dividend_yield": "high",
    "fcf_yield": "high",
    "upside_pct": "high",
}

# Analyst targets are a poor forecast in absolute terms (see README "How targets are used"), so upside is
# only a tie-breaker (~5% of total weight). Dec 4, 2026: the 1.5 it carried before was redistributed
# proportionally across the valuation and cash-flow metrics (dividend yield unchanged). Total stays 9.25.
#   old: trailing_pe 1.0, forward_pe 1.5, price_to_book 1.0, price_to_sales 1.0, peg 1.0, dividend_yield 0.75, fcf_yield 1.5, upside_pct 1.5
DEFAULT_WEIGHTS = {
    "trailing_pe": 1.15,
    "forward_pe": 1.725,
    "price_to_book": 1.15,
    "price_to_sales": 1.15,
    "peg": 1.15,
    "dividend_yield": 0.75,
    "fcf_yield": 1.725,
    "upside_pct": 0.45,
}

# Round-1 fixes (Dec 4, 2026), from the team critique ------------------------------------------------------
# Metrics that are NOT scored (and get blank sector stats) where they are not meaningful:
#  * Financials: free cash flow is not meaningful for banks/insurers (cash moves are their business).
#  * Utilities: FCF is structurally negative (regulated capex), so it only ranks capex intensity.
#  * Real Estate: GAAP earnings are distorted by real-estate depreciation, so P/E and PEG say little (the REIT
#    measure is FFO, which Yahoo does not provide). FCF yield (operating cash flow based) stands in for it.
SECTOR_EXCLUDED = {
    "Financials": ["fcf_yield"],
    "Utilities": ["fcf_yield"],
    "Real Estate": ["trailing_pe", "forward_pe", "peg"],
}
SECTOR_EXCLUDED_WHY = {
    "Financials": "FCF yield is not scored for Financials (not meaningful for banks and insurers).",
    "Utilities": "FCF yield is not scored for Utilities (structurally negative from regulated capex).",
    "Real Estate": "P/E and PEG are not scored for Real Estate (depreciation distorts GAAP earnings; FFO is not available from Yahoo). FCF yield stands in.",
}
PEG_MIN = 0.1                 # PEG below this is a near-zero-denominator artifact: treated as missing
PEG_MIN_GROWTH_PCT = 2.0      # implied EPS growth (trailing P/E / PEG) below this: PEG explodes, treated as missing
PEAK_FWD_PE = 5.0             # forward P/E under this, or forward EPS > PEAK_EPS_MULT x trailing: "peak earnings?"
PEAK_EPS_MULT = 2.0
GAP_EPS_MULT = 3.0            # forward EPS > 3x trailing GAAP EPS (and not already "peak"): large GAAP vs forward gap
TARGET_WINDOW_DAYS = 365      # price targets counted = distinct firms with a target in this window
STALE_MAX_HOURS = 24.0        # a stale fallback record older than this (or spanning an earnings date) is not used
RANK_BUFFER_POINTS = 1.0      # a challenger must beat the #5 incumbent's composite by this to enter the top 5
PREV_TOP_FILE = STATE_DIR / "prev_top5.json"

# Upside rules: need at least this many analysts to count, and upside is capped when scored.
MIN_ANALYSTS = 5
UPSIDE_CAP_PCT = 50.0

# A stock must have metrics covering at least this share of total weight to be ranked
MIN_WEIGHT_COVERAGE = 0.5

FUNDAMENTALS_TTL_HOURS = 6.0     # analyst targets + fundamentals (slow-changing)
UNIVERSE_TTL_HOURS = 24.0
REQUESTS_PER_SECOND = 3.0        # polite cap on Yahoo per-ticker calls
MAX_WORKERS = 3
RETRIES = 3

# Default refresh window: 8:30 AM through 5:30 PM ET weekdays, every 15 minutes, clock-aligned
# (8:30, 8:45, ... 17:30 = 37 runs/day). Start, end and interval are configurable.
DEFAULT_WINDOW_START = "08:30"
DEFAULT_WINDOW_END = "17:30"
DEFAULT_INTERVAL_MINUTES = 15

DEFAULT_CONTROL = {
    "paused": False,
    "interval_minutes": DEFAULT_INTERVAL_MINUTES,
    "window_start": DEFAULT_WINDOW_START,
    "window_end": DEFAULT_WINDOW_END,
    "market_hours_only": True,
    "run_now": False,
}


def parse_hhmm(s):
    """Parse HH:MM or H:MM as minutes from midnight."""
    parts = str(s).strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"expected HH:MM, got {s!r}")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"invalid time {s!r}")
    return h * 60 + m


def parse_weights(spec):
    """Parse 'forward_pe=2,upside_pct=1' or a path to a JSON file."""
    w = dict(DEFAULT_WEIGHTS)
    if not spec:
        return w
    p = Path(spec)
    if p.exists():
        w.update({k: float(v) for k, v in json.loads(p.read_text()).items()})
    else:
        for part in spec.split(","):
            k, v = part.split("=")
            k = k.strip()
            if k not in METRICS:
                raise SystemExit(f"Unknown weight '{k}'. Valid: {', '.join(METRICS)}")
            w[k] = float(v)
    return w

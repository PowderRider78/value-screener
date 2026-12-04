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


# ==============================================================================================================
# Scoring v2 (Dec 2026 rebuild). OFF unless BLINK_SCORING=v2 (env) or SCORING_VERSION below is changed to "v2".
# The live site and the box scheduler stay on v1 until Matt approves.
# ==============================================================================================================
import os as _os
SCORING_VERSION = _os.environ.get("BLINK_SCORING", "v1").strip().lower()
if SCORING_VERSION not in ("v1", "v2"):
    SCORING_VERSION = "v1"

# Block weights (sum 100). Value and momentum are negatively correlated (Asness, Moskowitz & Pedersen 2013,
# "Value and Momentum Everywhere", J. Finance 68(3)); value and profitability are complementary (Novy-Marx 2013).
V2_BLOCK_WEIGHTS = {"value": 45, "quality": 30, "momentum": 20, "yield": 5}
V2_MAIN_BLOCKS = ("value", "quality", "momentum")   # a stock needs >= V2_MIN_BLOCKS of these, else unranked
V2_MIN_BLOCKS = 2
V2_IMPUTE_PCT = 25.0          # a missing metric inside a block that has at least one real metric scores this
V2_GROUP_MIN = 15             # rank within the GICS industry group when it has >= 15 names, else within the sector

# metric -> (block, direction, weight inside the block). Directions: "high" = higher is better.
V2_METRICS = {
    # VALUE (equal-weighted). Yields, not multiples, so negative earnings rank low naturally.
    "ebit_ev":     ("value", "high", 1.0),   # EBIT / EV (EBITDA / EV if EBIT missing). Loughran & Wellman (2011), JFQA 46(6)
    "ebitda_ev":   ("value", "high", 1.0),   # Real Estate only (depreciation distorts EBIT)
    "fwd_ey":      ("value", "high", 1.0),   # forward E/P = forward EPS / price
    "fcf_yield":   ("value", "high", 1.0),   # FCF / market cap (not Financials, Utilities, Real Estate)
    "bp":          ("value", "high", 1.0),   # book / price, Financials only (paired with ROE in quality)
    "ffo_yield":   ("value", "high", 1.0),   # approx. FFO (NI + D&A - gains on property sales) / market cap, REITs
    # QUALITY
    "gpa":         ("quality", "high", 1.0),  # gross profit / total assets. Novy-Marx (2013), JFE 108(1)
    "roic":        ("quality", "high", 1.0),  # EBIT x (1 - tax) / invested capital
    "roe":         ("quality", "high", 1.0),  # net income / avg equity (Financials)
    "accruals":    ("quality", "low", 1.0),   # (NI - CFO) / avg assets, low is good. Sloan (1996), Acc. Review 71(3)
    "nd_ebitda":   ("quality", "low", 0.5),   # net debt / EBITDA (leverage)
    "int_cov":     ("quality", "high", 0.5),  # EBIT / interest expense (capped at 100)
    "eq_assets":   ("quality", "high", 1.0),  # equity / total assets (Financials)
    # MOMENTUM / REVISIONS
    "resid_mom":   ("momentum", "high", 2.0), # 12-1 residual momentum. Blitz, Huij & Martens (2011), J. Emp. Fin. 18(3)
    "eps_rev":     ("momentum", "high", 1.0), # % change in FY0/FY1 consensus EPS over 90 days. Gleason & Lee (2003)
    "rev_breadth": ("momentum", "high", 1.0), # (up - down revisions, last 30 days) / analysts
    # SHAREHOLDER YIELD. Boudoukh, Michaely, Richardson & Roberts (2007), J. Finance 62(2)
    "sh_yield":    ("yield", "high", 1.0),    # (dividends + buybacks - issuance) / market cap, TTM
}
_V2_DEFAULT = ["ebit_ev", "fwd_ey", "fcf_yield", "gpa", "roic", "accruals", "nd_ebitda", "int_cov",
               "resid_mom", "eps_rev", "rev_breadth", "sh_yield"]
V2_SECTOR_METRICS = {
    "default": _V2_DEFAULT,
    # banks/insurers: no EV/EBIT, FCF, GP/A, accruals or net debt (debt is their raw material). Damodaran (2009)
    "Financials": ["fwd_ey", "bp", "roe", "eq_assets", "resid_mom", "eps_rev", "rev_breadth", "sh_yield"],
    # regulated capex makes FCF structurally negative (round-1 rule)
    "Utilities": [m for m in _V2_DEFAULT if m != "fcf_yield"],
    # REITs: GAAP earnings distorted by depreciation (Nareit, FFO); E/P and EBIT/EV replaced by EBITDA/EV and FFO yield
    "Real Estate": ["ebitda_ev", "ffo_yield", "gpa", "roic", "accruals", "nd_ebitda", "int_cov",
                    "resid_mom", "eps_rev", "rev_breadth", "sh_yield"],
}
# Altman (1968) Z-score < 1.81 = distress zone. Applied to non-financials; shown but not allowed in the top 5.
# Not applied to Utilities and Real Estate: the model was fitted on manufacturers, and regulated / property balance
# sheets (low asset turnover, high leverage) put most healthy utilities and REITs in the "distress" zone.
V2_DISTRESS_Z = 1.81
V2_DISTRESS_SKIP_SECTORS = ("Financials", "Utilities", "Real Estate")
# Confirmation: Z < 1.81 counts as distress only with weak debt service too (interest cover < 3x, net debt/EBITDA
# > 4x, or EBIT <= 0). Z alone flags most capital-heavy telecom/cable names (CMCSA, VZ, T, TMUS had Z 0.8-1.6 on
# Dec 4, 2026 with interest cover above 3x). An unconfirmed Z < 1.81 shows the display-only "low Z" flag instead.
V2_DISTRESS_MAX_COVER = 3.0
V2_DISTRESS_MIN_ND_EBITDA = 4.0
V2_KNIFE_DECILE = 0.10        # bottom 10% of raw 12-1 momentum across the universe: "falling knife" flag (display)

# Trailing-vs-forward gap, RELATIVE (display-only flag, no score weight). g = forward EPS / trailing EPS
# (= trailing P/E / forward P/E), the growth the forward multiple assumes. Peers: GICS sub-industry when it has
# >= 8 stocks with a valid g, else the industry group, else the sector. La Porta (1996) and Chan, Karceski &
# Lakonishok (2003): high expected growth tends to be over-extrapolated; Bradshaw & Sloan (2002): GAAP vs Street EPS.
GAP_PEER_MIN_SUB = 8
GAP_PEER_PCTL = 0.90          # "gap vs peers": g above the peers' 90th percentile ...
GAP_PEER_MED_MULT = 2.0       # ... or above 2x the peer median
GAP_MIN_G = 1.25              # and g at least 1.25 (25% implied growth), so a tight industry does not flag 1.1x
GAP_HIST_MULT = 1.5           # "gap vs history": g >= 1.5x the stock's median annual EPS growth, above its best year,
GAP_HIST_MIN_YEARS = 2        # with at least 2 year-on-year ratios (positive EPS both years)

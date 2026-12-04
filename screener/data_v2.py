"""Extra inputs for scoring v2 (quality, momentum, revisions, shareholder yield). Off unless BLINK_SCORING=v2.

Per ticker (cache/v2/{T}.json):
  * statements (TTM income statement, TTM cash flow, latest + year-ago quarterly balance sheet): TTL 7 days,
    refetched early when an earnings date has passed since the fetch (statements only change at earnings);
  * estimates (eps_trend, eps_revisions): TTL 24 h.
Each TTL gets a per-ticker offset (0-20%) so 500 tickers do not all expire in the same run.
Momentum uses one batched daily-price download (~40 months, universe + SPY) per day: cache/v2/_momentum.json.
"""
import json, logging, math, time, zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import pandas as pd
import yfinance as yf
from .config import CACHE_DIR, MAX_WORKERS, RETRIES
from .data import _limiter, _num, _spans_earnings
from .util import atomic_write_json

log = logging.getLogger("screener")
V2_DIR = CACHE_DIR / "v2"
V2_SCHEMA = 1
STATEMENT_TTL_H = 7 * 24
ESTIMATE_TTL_H = 24
MOMENTUM_TTL_H = 20

INCOME_KEYS = ["Total Revenue", "Gross Profit", "EBIT", "Operating Income", "EBITDA", "Normalized EBITDA",
               "Interest Expense", "Net Income", "Net Income Common Stockholders", "Tax Rate For Calcs",
               "Reconciled Depreciation"]
CASHFLOW_KEYS = ["Operating Cash Flow", "Free Cash Flow", "Cash Dividends Paid", "Repurchase Of Capital Stock",
                 "Issuance Of Capital Stock", "Depreciation And Amortization", "Depreciation Amortization Depletion",
                 "Gain Loss On Sale Of PPE", "Net Income From Continuing Operations"]
BALANCE_KEYS = ["Total Assets", "Total Liabilities Net Minority Interest", "Stockholders Equity", "Common Stock Equity",
                "Total Debt", "Net Debt", "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments",
                "Working Capital", "Retained Earnings", "Invested Capital", "Current Assets", "Current Liabilities"]


def _jitter(ticker, hours):
    return hours * (1 + (zlib.crc32(ticker.encode()) % 200) / 1000)


def _col(df, keys, col=0):
    out = {}
    if df is None or not len(df) or df.shape[1] <= col:
        return out
    for k in keys:
        if k in df.index:
            v = _num(df.iloc[:, col].get(k) if hasattr(df.iloc[:, col], "get") else None)
            if v is not None:
                out[k] = v
    return out


def _fetch_statements(tk):
    rec = {}
    _limiter.wait(); rec["income"] = _col(tk.ttm_income_stmt, INCOME_KEYS)
    _limiter.wait(); rec["cashflow"] = _col(tk.ttm_cashflow, CASHFLOW_KEYS)
    _limiter.wait(); bs = tk.quarterly_balance_sheet
    rec["balance"] = _col(bs, BALANCE_KEYS)
    rec["balance_yago"] = _col(bs, ["Total Assets", "Stockholders Equity"], col=4) if bs is not None and bs.shape[1] > 4 else {}
    rec["balance_date"] = str(bs.columns[0].date()) if bs is not None and len(bs.columns) else None
    return rec


def _fetch_eps_history(tk):
    """Annual diluted EPS (last ~4 fiscal years) for the trailing-vs-forward gap vs the stock's own history."""
    _limiter.wait()
    inc = tk.income_stmt
    out = {}
    if inc is not None and len(inc):
        row = "Diluted EPS" if "Diluted EPS" in inc.index else ("Basic EPS" if "Basic EPS" in inc.index else None)
        if row:
            for c, v in inc.loc[row].items():
                v = _num(v)
                if v is not None:
                    out[str(getattr(c, "date", lambda: c)())] = v
    return out


def _fetch_estimates(tk):
    rec = {"eps_trend": {}, "eps_revisions": {}}
    _limiter.wait()
    tr = tk.eps_trend
    if tr is not None and len(tr):
        for p in ("0y", "+1y"):
            if p in tr.index:
                rec["eps_trend"][p] = {c: _num(tr.loc[p].get(c)) for c in ("current", "7daysAgo", "30daysAgo", "60daysAgo", "90daysAgo")}
    _limiter.wait()
    rv = tk.eps_revisions
    if rv is not None and len(rv):
        for p in ("0y", "+1y"):
            if p in rv.index:
                rec["eps_revisions"][p] = {c: _num(rv.loc[p].get(c)) for c in ("upLast7days", "upLast30days", "downLast7Days", "downLast30days", "downLast7days")}
    return rec


def get_v2(ticker, fund=None, force=False):
    """Returns (record, from_cache). fund = the ticker's fundamentals record (for earnings dates)."""
    path = V2_DIR / f"{ticker}.json"
    rec = json.loads(path.read_text()) if path.exists() else {}
    now = time.time()
    need_st = force or rec.get("_schema") != V2_SCHEMA or now - rec.get("_st_at", 0) > _jitter(ticker, STATEMENT_TTL_H) * 3600 \
        or (fund is not None and _spans_earnings({**fund, "_fetched_at": rec.get("_st_at", 0)}))
    need_es = force or rec.get("_schema") != V2_SCHEMA or now - rec.get("_es_at", 0) > _jitter(ticker, ESTIMATE_TTL_H) * 3600
    need_hist = need_st or "eps_hist" not in rec
    if not (need_st or need_es or need_hist):
        return rec, True
    last = None
    for attempt in range(RETRIES):
        try:
            tk = yf.Ticker(ticker)
            if need_st:
                rec.update(_fetch_statements(tk)); rec["_st_at"] = time.time()
            if need_es:
                rec.update(_fetch_estimates(tk)); rec["_es_at"] = time.time()
            if need_hist:
                rec["eps_hist"] = _fetch_eps_history(tk)
            rec["_schema"] = V2_SCHEMA
            atomic_write_json(path, rec)
            return rec, False
        except Exception as e:
            last = e
            time.sleep(2 ** attempt + 0.5)
    if rec.get("_schema") == V2_SCHEMA:          # keep the old record rather than nothing
        log.warning("%s: v2 refresh failed (%s); using cached v2 data", ticker, last)
        return rec, True
    raise RuntimeError(f"{ticker}: v2 data failed: {last}")


def fetch_all_v2(tickers, fundamentals, force=False):
    out, errors, n_cached = {}, {}, 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = {ex.submit(get_v2, t, fundamentals.get(t), force): t for t in tickers}
        for i, f in enumerate(as_completed(futs), 1):
            t = futs[f]
            try:
                out[t], cached = f.result(); n_cached += cached
            except Exception as e:
                errors[t] = str(e)[:200]
            if i % 50 == 0:
                log.info("v2 data: %d/%d done (%d from cache, %d errors)", i, len(tickers), n_cached, len(errors))
    return out, errors, n_cached


# ---------------------------------------------------------------- momentum
def monthly_closes(tickers, months=40):
    px = yf.download(tickers + ["SPY"], period=f"{months + 2}mo", interval="1d", auto_adjust=True,
                     progress=False, threads=True, group_by="column")["Close"]
    m = px.resample("ME").last()
    today = pd.Timestamp.now(tz=m.index.tz).normalize() if m.index.tz is not None else pd.Timestamp.now().normalize()
    if len(m) and m.index[-1] > today:            # drop the current, incomplete month
        m = m.iloc[:-1]
    return m


def residual_momentum(monthly, market="SPY", window=36, min_obs=24, skip=1, lookback=12):
    """Blitz, Huij & Martens (2011) style 12-1 residual momentum.
    Monthly returns r = a + b*r_mkt + e over the last `window` complete months; score = sum of e over months
    t-12..t-2 (skipping the most recent month) / std of those residuals. Also returns raw 12-1 total return.
    Uses the same-window fit (slight in-sample look-ahead in beta, as in most practitioner versions)."""
    R = monthly.pct_change().iloc[1:]
    R = R.iloc[-window:]
    rm = R[market]
    out = {}
    for t in R.columns:
        if t == market:
            continue
        y = R[t]
        ok = y.notna() & rm.notna()
        if ok.sum() < min_obs or ok.iloc[-lookback:].sum() < lookback - 1:
            continue
        x, yy = rm[ok].values, y[ok].values
        b, a = np.polyfit(x, yy, 1)
        e = (y - (a + b * rm))
        win = e.iloc[-lookback:len(e) - skip]
        sd = win.std(ddof=1)
        raw = (monthly[t].iloc[-1 - skip] / monthly[t].iloc[-1 - lookback]) - 1 if len(monthly) > lookback + skip else None
        out[t] = {"resid_mom": float(win.sum() / sd) if sd and sd > 0 else None, "beta": float(b),
                  "mom_12_1": float(raw) if raw is not None and math.isfinite(raw) else None}
    return out


def get_momentum(tickers, force=False):
    path = V2_DIR / "_momentum.json"
    if not force and path.exists():
        rec = json.loads(path.read_text())
        if time.time() - rec.get("_at", 0) < MOMENTUM_TTL_H * 3600 and set(tickers) <= set(rec["data"]) | set(rec.get("missing", [])):
            return rec
    m = monthly_closes(list(tickers))
    data = residual_momentum(m)
    rec = {"_at": time.time(), "as_of_month": str(m.index[-1].date()), "data": data,
           "missing": [t for t in tickers if t not in data]}
    atomic_write_json(path, rec)
    return rec


def save_g_snapshot(gmap, keep_days=400):
    """Append today's implied growth (fwd EPS / trailing EPS) per ticker, one entry per day, so a stock's own
    trailing-vs-forward history builds up going forward (cache/v2/g_snapshots.json)."""
    path = V2_DIR / "g_snapshots.json"
    snap = json.loads(path.read_text()) if path.exists() else {}
    day = time.strftime("%Y-%m-%d")
    snap[day] = {t: round(g, 4) for t, g in gmap.items() if g is not None and math.isfinite(g)}
    for d in sorted(snap)[:-keep_days]:
        snap.pop(d)
    atomic_write_json(path, snap)
    return snap

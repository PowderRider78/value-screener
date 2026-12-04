"""Data fetching with caching, polite rate limiting and retries.

Two tiers:
  * fundamentals + analyst targets (yfinance Ticker.info) -> cached on disk for
    FUNDAMENTALS_TTL_HOURS (default 6h) because they change slowly.
  * prices -> one batched yf.download() call per refresh (chunks of 100 tickers).
Price-dependent ratios are re-scaled to the fresh price each cycle.
Optional fallback: Finnhub free tier (FINNHUB_API_KEY env var) when Yahoo fails.
"""
import json, logging, os, time, math
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
import pandas as pd
import yfinance as yf
from .config import CACHE_DIR, FUNDAMENTALS_TTL_HOURS, REQUESTS_PER_SECOND, MAX_WORKERS, RETRIES
from .util import RateLimiter, atomic_write_json

log = logging.getLogger("screener")
FUND_DIR = CACHE_DIR / "fundamentals"
INFO_KEYS = ["shortName", "longName", "currency", "currentPrice", "regularMarketPrice",
             "trailingPE", "forwardPE", "trailingEps", "forwardEps", "priceToBook", "bookValue",
             "priceToSalesTrailing12Months", "trailingPegRatio", "pegRatio", "dividendYield",
             "freeCashflow", "marketCap", "targetMeanPrice", "targetMedianPrice", "targetHighPrice", "targetLowPrice",
             "numberOfAnalystOpinions", "recommendationKey", "regularMarketTime"]
# Cache records written before this schema lack targetMedianPrice, so they are refetched once.
FUND_SCHEMA = 2
_limiter = RateLimiter(REQUESTS_PER_SECOND)


def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _yahoo_info(ticker):
    last = None
    for attempt in range(RETRIES):
        _limiter.wait()
        try:
            info = yf.Ticker(ticker).info or {}
            if not info or (info.get("currentPrice") is None and info.get("regularMarketPrice") is None):
                raise ValueError("empty info")
            return {k: info.get(k) for k in INFO_KEYS}
        except Exception as e:  # network / 429 / parse
            last = e
            time.sleep(2 ** attempt + 0.5)
    raise RuntimeError(f"yahoo failed: {last}")


def _finnhub_info(ticker):
    key = os.environ.get("FINNHUB_API_KEY")
    if not key:
        raise RuntimeError("no FINNHUB_API_KEY")
    base = "https://finnhub.io/api/v1"
    _limiter.wait()
    q = requests.get(f"{base}/quote", params={"symbol": ticker, "token": key}, timeout=20).json()
    _limiter.wait()
    m = requests.get(f"{base}/stock/metric", params={"symbol": ticker, "metric": "all", "token": key},
                     timeout=20).json().get("metric", {})
    price = _num(q.get("c"))
    mcap = _num(m.get("marketCapitalization"))
    pfcf = _num(m.get("pfcfShareTTM"))
    return {
        "currentPrice": price, "trailingPE": _num(m.get("peTTM")), "forwardPE": None,
        "priceToBook": _num(m.get("pbQuarterly")), "priceToSalesTrailing12Months": _num(m.get("psTTM")),
        "trailingPegRatio": None, "dividendYield": _num(m.get("currentDividendYieldTTM")),
        "marketCap": mcap * 1e6 if mcap else None,
        "freeCashflow": (mcap * 1e6 / pfcf) if (mcap and pfcf) else None,
        "trailingEps": _num(m.get("epsTTM")), "targetMeanPrice": None, "targetMedianPrice": None,  # price targets are premium on Finnhub
        "_source": "finnhub",
    }


def get_fundamentals(ticker, ttl_hours=FUNDAMENTALS_TTL_HOURS, force=False):
    """Returns (record, from_cache)."""
    path = FUND_DIR / f"{ticker}.json"
    if not force and path.exists():
        rec = json.loads(path.read_text())
        if time.time() - rec.get("_fetched_at", 0) < ttl_hours * 3600 and rec.get("_schema", 0) >= FUND_SCHEMA:
            return rec, True
    try:
        rec = _yahoo_info(ticker)
        rec["_source"] = "yahoo"
    except Exception as e:
        try:
            rec = _finnhub_info(ticker)
            log.info("%s: Yahoo failed (%s); used Finnhub fallback", ticker, e)
        except Exception as e2:
            if path.exists():  # serve stale rather than nothing
                rec = json.loads(path.read_text())
                rec["_stale"] = True
                log.warning("%s: fetch failed (%s); using stale cache", ticker, e)
                return rec, True
            raise RuntimeError(f"{ticker}: {e}; fallback: {e2}")
    rec["_fetched_at"] = time.time()
    rec["_schema"] = FUND_SCHEMA
    rec["_ref_price"] = _num(rec.get("currentPrice")) or _num(rec.get("regularMarketPrice"))
    atomic_write_json(path, rec)
    return rec, False


def fetch_all_fundamentals(tickers, ttl_hours=FUNDAMENTALS_TTL_HOURS, force=False):
    out, errors, n_cached = {}, {}, 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = {ex.submit(get_fundamentals, t, ttl_hours, force): t for t in tickers}
        for i, f in enumerate(as_completed(futs), 1):
            t = futs[f]
            try:
                out[t], cached = f.result()
                n_cached += cached
            except Exception as e:
                errors[t] = str(e)[:200]
            if i % 50 == 0:
                log.info("fundamentals: %d/%d done (%d from cache, %d errors)", i, len(tickers), n_cached, len(errors))
    return out, errors, n_cached


def fetch_prices(tickers, chunk=100, _retry=True):
    """Latest price per ticker via batched yf.download (one request per chunk).
    Tickers that fail inside a batch are retried once in a small follow-up batch;
    anything still missing falls back to the price stored with its fundamentals."""
    prices = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        for attempt in range(RETRIES):
            try:
                df = yf.download(part, period="5d", interval="1d", progress=False,
                                 auto_adjust=False, threads=True, group_by="column")
                close = df["Close"] if "Close" in df else df
                if isinstance(close, pd.Series):
                    close = close.to_frame(part[0])
                for t in part:
                    if t in close:
                        s = close[t].dropna()
                        if len(s):
                            prices[t] = float(s.iloc[-1])
                break
            except Exception as e:
                log.warning("price batch %d failed (attempt %d): %s", i // chunk, attempt + 1, e)
                time.sleep(2 ** attempt + 1)
        time.sleep(1.0)  # be polite between chunks
    missing = [t for t in tickers if t not in prices]
    if missing and _retry:
        time.sleep(2.0)
        prices.update(fetch_prices(missing, chunk, _retry=False))
    return prices

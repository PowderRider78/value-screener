"""Buying vs selling pressure ESTIMATE from Yahoo 5-minute bars (free, no key).

Nobody publishes "buy volume" and "sell volume": every trade has a buyer and a seller. What can be estimated is
which side was the aggressor, from the direction of price. Method chosen (documented in README and the UI):

  TICK RULE ON 5-MINUTE BARS (primary)
    bar close > previous bar close  -> the bar's volume is counted as buy-side (up-volume)
    bar close < previous bar close  -> sell-side (down-volume)
    bar close == previous close     -> split 50/50
    the first bar of each session is compared with its own open (no overnight gap effect)
    per stock and day: buy_fraction = sum(bar dollars on up bars + half of flat bars) / sum(bar dollars)
    bar dollars = bar volume x bar close

  CLOSE-LOCATION VALUE (cross-check, Chaikin money-flow style)
    bar buy_fraction = (close - low) / (high - low), 0.5 for a zero-range bar; dollar-weighted per day

Yahoo's 5-minute bars carry only ~55-70% of the day's consolidated volume (no closing/opening auctions, off-hours),
so the bar-based buy FRACTION is applied to the consolidated daily dollar volume (shares x close) used everywhere else:
  buy$ = daily$ x buy_fraction, sell$ = daily$ - buy$, net$ = buy$ - sell$.
Sector numbers are sums of their constituents, so sector buy$ + sell$ = sector dollar volume.

This measures buying vs selling PRESSURE implied by price direction. It is not actual net investment, institutions
slice orders, and price up on a bar does not prove that every share in it was a buy.

Cadence: complete trading days only (same days as the dollar-volume chart). Per-day fractions are cached in
cache/volume/flow_YYYYMMDD.json and never re-downloaded; a run only fetches 5-minute bars when one of the trailing 5 days
is missing from the cache (normally once per trading day, ~10-15 s for ~514 symbols in batches of 100).
"""
import json, logging, time
import numpy as np
import pandas as pd
import yfinance as yf
from .config import CACHE_DIR
from .util import atomic_write_json

log = logging.getLogger("screener")
FCACHE = CACHE_DIR / "volume"


def _day_cache(d):
    return FCACHE / f"flow_{d:%Y%m%d}.json"


def _download_5m(tickers, period="10d"):
    frames = []
    for i in range(0, len(tickers), 100):
        part = tickers[i:i + 100]
        for attempt in range(3):
            try:
                df = yf.download(part, period=period, interval="5m", progress=False, auto_adjust=False,
                                 threads=True, group_by="ticker")
                if isinstance(df.columns, pd.MultiIndex):
                    frames.append(df)
                elif len(part) == 1:
                    df.columns = pd.MultiIndex.from_product([[part[0]], df.columns])
                    frames.append(df)
                break
            except Exception as e:
                log.warning("5m batch failed (%s), retry %d", e, attempt + 1)
                time.sleep(2 ** attempt + 1)
        time.sleep(0.7)
    return frames


def _fractions(df, days):
    """df: one batch (MultiIndex columns ticker x field). -> {day: {ticker: [tick_buy_frac, clv_buy_frac]}}"""
    out = {d: {} for d in days}
    idx_days = pd.Series(pd.to_datetime(df.index).tz_convert("America/New_York").date, index=df.index)
    for t in df.columns.get_level_values(0).unique():
        x = df[t].dropna(subset=["Close", "Volume"])
        x = x[x["Volume"] > 0]
        if x.empty:
            continue
        dd = idx_days.loc[x.index]
        first = dd != dd.shift(1)
        ref = x["Close"].shift(1).where(~first, x["Open"])
        up = np.where(x["Close"] > ref, 1.0, np.where(x["Close"] < ref, 0.0, 0.5))
        rng = (x["High"] - x["Low"]).to_numpy()
        clv = np.where(rng > 0, (x["Close"] - x["Low"]).to_numpy() / np.where(rng > 0, rng, 1), 0.5)
        w = (x["Volume"] * x["Close"]).to_numpy()
        g = pd.DataFrame({"d": dd.to_numpy(), "w": w, "tick": w * up, "clv": w * clv})
        s = g.groupby("d")[["w", "tick", "clv"]].sum()
        for d in days:
            if d in s.index and s.at[d, "w"] > 0:
                out[d][t] = [float(s.at[d, "tick"] / s.at[d, "w"]), float(s.at[d, "clv"] / s.at[d, "w"])]
    return out


def flow_fractions(tickers, days):
    """Per-day {ticker: [tick_frac, clv_frac]} for complete trading `days`; cached, incremental."""
    FCACHE.mkdir(parents=True, exist_ok=True)
    have, missing = {}, []
    for d in days:
        p = _day_cache(d)
        if p.exists():
            have[d] = json.loads(p.read_text())
        else:
            missing.append(d)
    if missing:
        t0 = time.time()
        acc = {d: {} for d in missing}
        for df in _download_5m(tickers):
            part = _fractions(df, missing)
            for d in missing:
                acc[d].update(part[d])
        for d in missing:
            # only cache a day if it looks complete (most of the universe has bars)
            if len(acc[d]) >= 0.8 * len(tickers):
                atomic_write_json(_day_cache(d), acc[d])
            have[d] = acc[d]
        log.info("5m flow bars fetched for %s in %.1fs (%s symbols/day)", [str(d) for d in missing],
                 time.time() - t0, [len(acc[d]) for d in missing])
    for old in sorted(FCACHE.glob("flow_*.json"))[:-12]:      # keep ~12 sessions
        old.unlink()
    return have


METHOD = ("Buying vs selling is an ESTIMATE of buying vs selling pressure, not reported data and not actual net investment "
          "(every trade has a buyer and a seller). Tick rule on Yahoo 5-minute bars: bar volume where the close is above the "
          "previous close counts as buy-side, below as sell-side, unchanged splits 50/50 (first bar of a session is compared "
          "with its open). The buy share of each stock's bar dollars is applied to its consolidated daily dollar volume "
          "(shares x close). Net flow = buy $ - sell $. A close-location-value (Chaikin-style) version is computed as a "
          "cross-check, and the sector ETF (XLK...) is run through the same method.")

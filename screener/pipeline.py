"""One refresh cycle: universe -> fundamentals (cached) -> prices -> score -> outputs."""
import logging, time
from .config import FUNDAMENTALS_TTL_HOURS, SECTORS
from .universe import load_universe
from .data import fetch_all_fundamentals, fetch_prices
from .scoring import build_rows, score
from .output import write_outputs
from .util import now_et

log = logging.getLogger("screener")


def run_refresh(universe_spec="sp500", sectors=None, top=5, weights=None, limit_per_sector=None,
                fundamentals_ttl=FUNDAMENTALS_TTL_HOURS, force=False, console=True, schedule_info=None):
    t0 = time.time()
    started = now_et()
    uni = load_universe(universe_spec)
    if sectors:
        wanted = {s.strip().lower() for s in sectors}
        uni = [u for u in uni if u["sector"].lower() in wanted]
    if limit_per_sector:
        by = {}
        for u in uni:
            by.setdefault(u["sector"], []).append(u)
        uni = [u for s in by.values() for u in s[:limit_per_sector]]
    tickers = [u["ticker"] for u in uni]
    log.info("refresh start: %d tickers", len(tickers))

    fund, errors, n_cached = fetch_all_fundamentals(tickers, fundamentals_ttl, force)
    t_fund = time.time() - t0
    prices = fetch_prices([t for t in tickers if t in fund])
    missing_px = [t for t in fund if t not in prices]
    df = build_rows(uni, fund, prices)
    scored = score(df, weights)
    elapsed = time.time() - t0
    meta = {
        "generated_at": now_et().isoformat(),
        "started_at": started.isoformat(),
        "run_seconds": round(elapsed, 1),
        "fundamentals_seconds": round(t_fund, 1),
        "universe": universe_spec,
        "universe_size": len(tickers),
        "fetched_fresh": len(fund) - n_cached,
        "from_cache": n_cached,
        "scored": int(scored["composite"].notna().sum()) if len(scored) else 0,
        "errors": errors,
        "prices_missing": missing_px,
        "top": top,
        "weights": weights,
        "fundamentals_ttl_hours": fundamentals_ttl,
        "schedule": schedule_info or {},
    }
    paths = write_outputs(scored, meta, top=top, console=console)
    log.info("refresh done in %.1fs: %d tickers, %d fresh, %d cached, %d errors, %d scored",
             elapsed, len(tickers), meta["fetched_fresh"], n_cached, len(errors), meta["scored"])
    return meta, paths

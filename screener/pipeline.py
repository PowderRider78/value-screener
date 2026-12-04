"""One refresh cycle: universe -> fundamentals (cached) -> prices -> score -> outputs."""
import json, logging, time
from .config import FUNDAMENTALS_TTL_HOURS, SECTORS, PREV_TOP_FILE, RANK_BUFFER_POINTS, SCORING_VERSION, V2_BLOCK_WEIGHTS
from .universe import load_universe, dedupe_share_classes
from .data import fetch_all_fundamentals, fetch_prices
from .scoring import build_rows, score, apply_rank_buffer
from .output import write_outputs
from .util import now_et, atomic_write_json

log = logging.getLogger("screener")


def load_prev_top(path=PREV_TOP_FILE):
    try:
        return json.loads(path.read_text()).get("top", {})
    except Exception:
        return {}


def save_prev_top(scored, top, path=PREV_TOP_FILE):
    tops = {}
    for sector, g in scored[scored["composite"].notna()].groupby("sector"):
        tops[sector] = [t for t in g[g["sector_rank"] <= top].sort_values("sector_rank")["ticker"]]
    atomic_write_json(path, {"saved_at": now_et().isoformat(), "top": tops})


def run_refresh(universe_spec="sp500", sectors=None, top=5, weights=None, limit_per_sector=None,
                fundamentals_ttl=FUNDAMENTALS_TTL_HOURS, force=False, console=True, schedule_info=None,
                version=None):
    version = version or SCORING_VERSION
    t0 = time.time()
    started = now_et()
    uni = load_universe(universe_spec)
    uni, dropped_classes = dedupe_share_classes(uni)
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
    full_run = not sectors and not limit_per_sector
    v2_meta = {}
    if version == "v2":
        from .data_v2 import fetch_all_v2, get_momentum, save_g_snapshot
        from .scoring_v2 import build_v2, score_v2, apply_rank_buffer_v2
        v2data, v2_errors, v2_cached = fetch_all_v2(list(fund), fund)
        mom = get_momentum(list(fund))
        scored = score_v2(build_v2(df, fund, v2data, mom["data"]), top=top)
        prev_path = PREV_TOP_FILE.with_name("prev_top5_v2.json")
        prev_top = load_prev_top(prev_path) if full_run else {}
        scored, n_held = apply_rank_buffer_v2(scored, prev_top, top=top, margin=RANK_BUFFER_POINTS)
        if full_run and len(scored):
            save_prev_top(scored, top, path=prev_path)
            save_g_snapshot(dict(zip(scored["ticker"], scored["g_implied"])))
        v2_meta = {"v2_errors": v2_errors, "v2_from_cache": v2_cached, "momentum_as_of_month": mom.get("as_of_month"),
                   "v2_block_weights": V2_BLOCK_WEIGHTS}
    else:
        scored = score(df, weights)
        prev_top = load_prev_top() if full_run else {}
        scored, n_held = apply_rank_buffer(scored, prev_top, top=top, margin=RANK_BUFFER_POINTS)
        if full_run and len(scored):
            save_prev_top(scored, top)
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
        "scoring_version": version,
        **v2_meta,
        "share_classes_dropped": [{"ticker": a, "same_company_as": b} for a, b in dropped_classes],
        "rank_buffer": {"points": RANK_BUFFER_POINTS, "had_previous": bool(prev_top), "held": n_held},
        "dividend_sources": (df["_div_src"].value_counts().to_dict() if len(df) and "_div_src" in df else {}),
        "targets_lt5": int((df["num_targets"].fillna(99) < 5).sum()) if len(df) and "num_targets" in df else None,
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

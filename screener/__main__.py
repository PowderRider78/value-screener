"""CLI.  python -m screener {run,schedule,serve,control,volume} ..."""
import argparse, json, logging, sys, time, urllib.request
from .config import parse_weights, FUNDAMENTALS_TTL_HOURS, SECTORS


def _common(p):
    p.add_argument("--universe", default="sp500",
                   help="'sp500' (Wikipedia, default), a CSV path (ticker,sector[,name]) or 'AAPL,XOM' / 'AAPL:Technology,...'")
    p.add_argument("--sectors", help=f"comma list, e.g. 'Technology,Energy'. Valid: {', '.join(SECTORS)}")
    p.add_argument("--top", type=int, default=5, help="top N per sector (default 5)")
    p.add_argument("--weights", help="'forward_pe=2,upside_pct=1' or path to JSON file")
    p.add_argument("--limit-per-sector", type=int, help="only first N stocks per sector (quick runs)")
    p.add_argument("--fundamentals-ttl", type=float, default=FUNDAMENTALS_TTL_HOURS,
                   help=f"hours to cache fundamentals/analyst targets (default {FUNDAMENTALS_TTL_HOURS})")
    p.add_argument("--force", action="store_true", help="ignore fundamentals cache")


def _run_kwargs(a):
    return dict(universe_spec=a.universe, sectors=a.sectors.split(",") if a.sectors else None, top=a.top,
                weights=parse_weights(a.weights), limit_per_sector=a.limit_per_sector,
                fundamentals_ttl=a.fundamentals_ttl, force=a.force)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m screener", description="S&P 500 value screener by GICS sector")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="one-shot refresh: fetch, score, write dashboard/CSV/JSON, print table")
    _common(r)
    r.add_argument("--no-volume", action="store_true", help="skip the sector-volume overlay data")

    s = sub.add_parser("schedule", help="run continuously (APScheduler) and serve the PWA")
    _common(s)
    s.add_argument("--interval", type=float, help="minutes between refreshes (default 15; overrides control file)")
    s.add_argument("--start", help="window start HH:MM ET (default 08:30)")
    s.add_argument("--end", help="window end HH:MM ET (default 17:30)")
    s.add_argument("--any-hours", action="store_true", help="also refresh outside the start–end window")
    s.add_argument("--market-hours-only", action="store_true", help="only refresh inside the start–end window on weekdays (default)")
    s.add_argument("--no-serve", action="store_true", help="don't start the web server")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--volume-cron", default="30 18 * * mon-fri",
                   help="cron (min hour dom mon dow, ET) for the sector-volume refresh (default 18:30 weekdays)")
    s.add_argument("--no-startup-refresh", action="store_true")

    v = sub.add_parser("serve", help="serve output/ only (no scheduler)")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8765)

    vol = sub.add_parser("volume", help="refresh sector volume / institutional-vs-retail estimate only")
    vol.add_argument("--universe", default="sp500")

    b = sub.add_parser("build-site", help="build the static GitHub Pages site from output/")
    b.add_argument("--dest", default="site")

    sm = sub.add_parser("sim", help="paper-trading simulation ($1,000, Dec 7 2026 open -> Mar 31 2027 close)")
    sm.add_argument("action", choices=["freeze", "step", "show"])
    sm.add_argument("--role", default="box", help="who is writing (actions|box), recorded with each decision")
    sm.add_argument("--no-push", action="store_true", help="step: do not commit/push sim/state.enc")
    sm.add_argument("--force", action="store_true", help="freeze: overwrite (refused after the Monday open anyway)")

    c = sub.add_parser("control", help="control a running scheduler (via state/control.json)")
    c.add_argument("action", choices=["status", "pause", "resume", "interval", "start", "end", "market-hours", "any-hours", "run-now"])
    c.add_argument("value", nargs="?", help="minutes for 'interval', or HH:MM for start/end")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("yfinance", "urllib3", "peewee", "apscheduler.executors.default"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if a.cmd == "run":
        from .pipeline import run_refresh
        from .scheduler import setup_refresh_log
        setup_refresh_log()
        if not a.no_volume:
            from .volume import build_volume
            try:
                build_volume(a.universe if not a.limit_per_sector else a.universe)
            except Exception as e:
                logging.getLogger("screener").warning("volume overlay data failed: %s", e)
        meta, paths = run_refresh(**_run_kwargs(a))
        logging.getLogger("screener.refresh").info(
            "REFRESH ok reason=cli duration=%.1fs tickers=%d fresh=%d cached=%d scored=%d errors=%d",
            meta["run_seconds"], meta["universe_size"], meta["fetched_fresh"], meta["from_cache"], meta["scored"],
            len(meta["errors"]))
        print(f"\nRun time {meta['run_seconds']}s | universe {meta['universe_size']} | scored {meta['scored']} | "
              f"errors {len(meta['errors'])}")
        for k, p in paths.items():
            print(f"  {k}: {p}")
    elif a.cmd == "schedule":
        from .scheduler import Runner, update_control
        from .server import serve
        update_control(interval_minutes=a.interval,
                       window_start=a.start, window_end=a.end,
                       market_hours_only=False if a.any_hours else (True if a.market_hours_only else None))
        runner = Runner(_run_kwargs(a), {"universe_spec": a.universe})
        runner.start(refresh_on_start=not a.no_startup_refresh, volume_cron=a.volume_cron)
        if not a.no_serve:
            serve(a.host, a.port, runner, block=False)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            runner.sched.shutdown(wait=False)
    elif a.cmd == "build-site":
        from .site import build_site
        print("site built:", build_site(dest=a.dest))
    elif a.cmd == "sim":
        from . import sim
        if a.action == "freeze":
            st = sim.freeze(force=a.force)
            print(json.dumps({"created_at": st["created_at"], "picks": [p["ticker"] for p in st["initial_picks"]],
                              "sha256": sim.sha256_obj(st)}, indent=1))
        elif a.action == "step":
            out, changes = sim.step(role=a.role, push=not a.no_push)
            print(json.dumps({"status": out and out.get("status"), "value": out and out.get("value"), "changes": changes}))
        else:
            print(sim.SIM_OUT.read_text() if sim.SIM_OUT.exists() else "no sim.json yet")
    elif a.cmd == "serve":
        from .server import serve
        serve(a.host, a.port)
    elif a.cmd == "volume":
        from .volume import build_volume
        p = build_volume(a.universe)
        print(json.dumps({k: p[k] for k in ("largest_by_dollars", "largest_by_shares", "days", "finra_week")}, indent=2))
    elif a.cmd == "control":
        from .scheduler import read_control, update_control
        act = a.action
        if act == "pause":
            c = update_control(paused=True)
        elif act == "resume":
            c = update_control(paused=False)
        elif act == "interval":
            if not a.value:
                sys.exit("usage: control interval MINUTES")
            c = update_control(interval_minutes=float(a.value))
        elif act == "start":
            if not a.value:
                sys.exit("usage: control start HH:MM")
            from .config import parse_hhmm
            parse_hhmm(a.value)
            c = update_control(window_start=a.value)
        elif act == "end":
            if not a.value:
                sys.exit("usage: control end HH:MM")
            from .config import parse_hhmm
            parse_hhmm(a.value)
            c = update_control(window_end=a.value)
        elif act == "market-hours":
            c = update_control(market_hours_only=True)
        elif act == "any-hours":
            c = update_control(market_hours_only=False)
        elif act == "run-now":
            c = update_control(run_now=True)
        else:
            c = read_control()
        print(json.dumps(c, indent=2))


if __name__ == "__main__":
    main()

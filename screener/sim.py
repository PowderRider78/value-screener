"""Paper-trading simulation: $1,000 run on blink's v2 rankings, Mon Dec 7 2026 open -> Wed Mar 31 2027 close.

Hypothetical only. No orders are ever placed anywhere.

Design (deterministic and rebuildable, so a lost runner or an evicted Actions cache loses nothing):
  * sim/strategy.enc  the frozen rules + the Monday picks, written once before Monday's open (AES-GCM, same key as the
                      site). Its sha256 is stamped into the state and shown on the page, so a later edit is detectable.
  * sim/state.enc     the only things that cannot be re-derived later: the weekly decisions (made from the rankings
                      live just before each week's close) and the recorded fill prices. Committed to the repo by
                      whichever refresher (Actions first, box scheduler as fallback) gets there first: the push is a
                      fast-forward on top of origin/main, so a second writer is rejected, re-reads, finds the item
                      already recorded and writes nothing (no double-writing).
  * everything else (ledger, lots, taxes, equity curve, checkpoints, benchmarks) is replayed from those two files plus
    yfinance bars on every refresh, which also backfills any missed refresh.
  * after the Mar 31 close is recorded the finished sim.json is stored as sim/final.enc and served unchanged.
"""
import copy, hashlib, json, logging, math, os, subprocess
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from .config import ROOT, OUTPUT_DIR, STATE_DIR, CACHE_DIR
from .util import ET, now_et, atomic_write, sanitize

log = logging.getLogger("screener.sim")

SIM_REPO_DIR = ROOT / "sim"                      # committed, encrypted
STRATEGY_ENC = SIM_REPO_DIR / "strategy.enc"
STATE_ENC = SIM_REPO_DIR / "state.enc"
FINAL_ENC = SIM_REPO_DIR / "final.enc"
LOCAL_DIR = STATE_DIR / "sim"                    # gitignored plaintext mirrors (box only)
STRATEGY_JSON = LOCAL_DIR / "strategy.json"
SIM_OUT = OUTPUT_DIR / "sim.json"

# ---------------------------------------------------------------- calendar (NYSE, Dec 2026 - Mar 2027)
START_DAY = date(2026, 12, 7)
END_DAY = date(2027, 3, 31)
OPEN_T = dtime(9, 30)
CLOSE_T = dtime(16, 0)
HOLIDAYS = {date(2026, 11, 26), date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15),
            date(2027, 3, 26)}                   # Thanksgiving, Christmas, New Year, MLK, Presidents Day, Good Friday
EARLY_CLOSE = {date(2026, 11, 27): dtime(13, 0), date(2026, 12, 24): dtime(13, 0)}
CHECKPOINTS = [("Week 1", date(2026, 12, 11)), ("Dec 31 (2026 tax year end)", date(2026, 12, 31)),
               ("Jan 29", date(2027, 1, 29)), ("Feb 26", date(2027, 2, 26)), ("Mar 31 (final)", date(2027, 3, 31))]
INITIAL = 1000.0
MISSED_GRACE_MIN = 60                            # a week counts as missed only an hour after the close
INTRADAY_DAYS = 5                                # 15-minute curve points for the last 5 sessions, daily before that


def is_trading_day(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def close_time(d):
    return EARLY_CLOSE.get(d, CLOSE_T)


def at(d, t):
    return datetime(d.year, d.month, d.day, t.hour, t.minute, tzinfo=ET)


def close_dt(d):
    return at(d, close_time(d))


START_DT = at(START_DAY, OPEN_T)
END_DT = close_dt(END_DAY)


def trading_days(a=START_DAY, b=END_DAY):
    d, out = a, []
    while d <= b:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def rebalance_days():
    """Last trading day of each week, Dec 7 week through the week before Mar 31 (that week has no rebalance)."""
    out = {}
    for d in trading_days():
        out[d.isocalendar()[:2]] = d
    days = sorted(out.values())
    return [d for d in days if d.isocalendar()[:2] != END_DAY.isocalendar()[:2]]


def next_week_window(d):
    """(first, last) trading day of the week after rebalance day d: the week a buy made at d's close is held."""
    days = [x for x in trading_days(d + timedelta(days=1), d + timedelta(days=10))
            if x.isocalendar()[:2] == (d + timedelta(days=7 - d.weekday())).isocalendar()[:2]]
    return (days[0], days[-1]) if days else (d, d)


# ---------------------------------------------------------------- frozen rules
RULES = {
    "portfolio_size": 10,
    "sector_cap": 2,
    "entry_rank_max": 20,
    "exit_rank_over": 30,
    "swap_margin_points": 5.0,
    "max_discretionary_sells_per_week": 2,
    "harvest_tiebreak_points": 1.0,
    "wash_sale_rebuy_block_days": 31,
    "slippage_bps": 5.0,
    "commission": 0.0,
    "exclude_flags": ["distress", "knife", "stale", "held", "gap", "gap_peer", "gap_hist", "thin"],
    "exclude_tickers": ["SO"],
    "decision_window_minutes": 30,
    "fill_capture_delay_minutes": 20,
}
RULES_TEXT = [
    "Universe: S&P 500 names blink scores with the standard v2 composite (Value 45%, Quality 30%, Momentum/revisions 20%, Shareholder yield 5%), ranked against each other by composite. Distress-flagged and thin-data names are not ranked.",
    "Hold 10 names, equal dollars at purchase, at most 2 per sector. Fractional shares. Cash from an unfilled slot waits in cash (0% interest).",
    "Never buy a name flagged distress, falling knife, stale, held, GAAP gap, gap vs peers or gap vs history, never buy SO (MNPI risk, personal-trading policy), and never buy a name whose next earnings date falls in the week it would be bought for.",
    "Earnings: names already held are held through their earnings (no forced sale); the no-buy rule applies to new purchases only.",
    "Start: buy the 10 frozen picks at Monday Dec 7's first trade after 9:30 AM ET (first 1-minute bar open). SPY and the 11 sector #1s get the same treatment as benchmarks.",
    "Weekly rebalance at the official close of the last trading day of each week (Fri, or Thu Dec 24 / Dec 31 / Mar 25 around holidays). The decision uses the first blink refresh that starts in the 30 minutes before the close (like a market-on-close order cutoff); if none does, that week is skipped. No rebalance in the final week (Mar 29-31).",
    "Sell (forced, no limit): a holding that turns distress or drops out of the rankings. Sell (hysteresis): a holding whose rank falls below #30. Swap: if the best buyable name beats the weakest holding by 5.0+ composite points, sell the weakest. At most 2 hysteresis/swap sales a week (turnover limit); the worst-ranked go first.",
    "Buy: fill empty slots with the best buyable names ranked #1-#20, respecting the sector cap. Each new name gets cash / empty slots.",
    "Tax-aware: no repurchase of a ticker within 31 days after selling it at a loss (avoids wash sales). When choosing which weak holding to swap out, a holding at a loss is preferred over one within 1.0 point of it at a gain (loss harvesting as a tie-break only).",
    "Costs: 5 bps slippage on every buy and sell; no commissions. Prices are not dividend-adjusted, for the portfolio and both benchmarks alike (price return).",
    "Stop: no trades after Mar 25; positions are marked to the Mar 31 4:00 PM ET close and the page freezes.",
]


def _rows(rankings):
    return [r for v in rankings.get("sectors", {}).values() for r in v]


def _flags(r):
    f = r.get("flags")
    return {x.strip() for x in f.split(",") if x.strip()} if isinstance(f, str) else set()


def ranked_universe(rankings):
    """Non-distress, non-thin names with a composite, best first, with 1-based rank."""
    rows = [r for r in _rows(rankings) if r.get("composite") is not None
            and not ({"distress", "thin"} & _flags(r))]
    rows.sort(key=lambda r: (-float(r["composite"]), r["ticker"]))
    return [dict(r, u_rank=i + 1) for i, r in enumerate(rows)]


def load_earnings(tickers, fund_dir=None):
    """ticker -> list of upcoming/last earnings timestamps (epoch s) from blink's fundamentals cache."""
    fund_dir = Path(fund_dir or CACHE_DIR / "fundamentals")
    out = {}
    for t in tickers:
        try:
            rec = json.loads((fund_dir / f"{t}.json").read_text())
            out[t] = [float(rec[k]) for k in ("earningsTimestamp", "earningsTimestampStart") if rec.get(k)]
        except Exception:
            out[t] = None
    return out


def earnings_in(ts_list, first, last):
    if not ts_list:
        return None
    for ts in ts_list:
        d = datetime.fromtimestamp(ts, ET).date()
        if first <= d <= last:
            return d
    return None


def next_earnings(ts_list, after):
    if not ts_list:
        return None
    ds = sorted(datetime.fromtimestamp(ts, ET).date() for ts in ts_list)
    ds = [d for d in ds if d >= after]
    return ds[0] if ds else None


def select(rankings, holdings, decision_day, earnings, loss_sales=None, cost_basis=None, rules=RULES, initial=False):
    """The weekly (or initial) decision. Pure function.

    holdings:   tickers currently held (after earlier trades)
    earnings:   ticker -> list of epoch timestamps (or None = unknown)
    loss_sales: ticker -> last date it was sold at a loss (wash-sale avoidance)
    cost_basis: ticker -> basis per share (for the loss-harvest tie-break), marked against row price
    Returns dict(sells=[{ticker, reason}], buys=[{ticker, why}], skipped=[{ticker, why}])
    """
    loss_sales = loss_sales or {}
    cost_basis = cost_basis or {}
    uni = ranked_universe(rankings)
    by_t = {r["ticker"]: r for r in uni}
    all_by_t = {r["ticker"]: r for r in _rows(rankings)}
    first, last = (decision_day, decision_day + timedelta(days=4 - decision_day.weekday())) if initial else next_week_window(decision_day)
    N, cap = rules["portfolio_size"], rules["sector_cap"]
    sells, keep = [], []
    for t in holdings:
        r = by_t.get(t)
        if r is None:
            why = "distress flag" if "distress" in _flags(all_by_t.get(t, {})) else "no longer ranked"
            sells.append({"ticker": t, "reason": f"forced: {why}"})
        else:
            keep.append(r)

    def buyable(r):
        f = _flags(r) & set(rules["exclude_flags"])
        if r["ticker"] in rules["exclude_tickers"]:
            return "excluded ticker (MNPI policy)"
        if f:
            return "flag: " + ", ".join(sorted(f))
        ed = earnings_in(earnings.get(r["ticker"]), first, last)
        if ed:
            return f"earnings {ed.isoformat()} in buy week"
        ls = loss_sales.get(r["ticker"])
        if ls and (decision_day - ls).days <= rules["wash_sale_rebuy_block_days"]:
            return f"sold at a loss {ls.isoformat()} (wash-sale block)"
        return None

    held = {r["ticker"] for r in keep}
    skipped, cands = [], []
    for r in uni:
        if r["ticker"] in held:
            continue
        if r["u_rank"] > rules["entry_rank_max"]:
            break
        why = buyable(r)
        if why:
            skipped.append({"ticker": r["ticker"], "u_rank": r["u_rank"], "why": why})
        else:
            cands.append(r)

    budget = 0 if initial else rules["max_discretionary_sells_per_week"]
    # hysteresis exits, worst first
    for r in sorted([r for r in keep if r["u_rank"] > rules["exit_rank_over"]], key=lambda r: -r["u_rank"]):
        if budget <= 0:
            break
        sells.append({"ticker": r["ticker"], "reason": f"rank #{r['u_rank']} (below #{rules['exit_rank_over']})"})
        keep.remove(r)
        budget -= 1

    def sector_count(rows, s):
        return sum(1 for x in rows if x["sector"] == s)

    # swap the weakest holding for a clearly better buyable name (each challenger justifies one swap)
    claimed = []
    while budget > 0 and keep and cands:
        weakest = min(keep, key=lambda r: r["composite"])
        near = [r for r in keep if r["composite"] - weakest["composite"] <= rules["harvest_tiebreak_points"]]

        def unreal(r):
            b = cost_basis.get(r["ticker"])
            return (r["price"] - b) / b if b and r.get("price") else 0.0
        losers = sorted([r for r in near if unreal(r) < 0], key=unreal)
        victim = losers[0] if losers else weakest
        rest = [x for x in keep if x is not victim]
        best = next((c for c in cands if c not in claimed and sector_count(rest + claimed, c["sector"]) < cap), None)
        if not best or best["composite"] < victim["composite"] + rules["swap_margin_points"]:
            break
        why = f"swap: {best['ticker']} scores {best['composite']:.1f} vs {victim['composite']:.1f}"
        if victim is not weakest:
            why += " (loss-harvest tie-break)"
        sells.append({"ticker": victim["ticker"], "reason": why})
        claimed.append(best)
        keep.remove(victim)
        budget -= 1

    buys = []
    slots = N - len(keep)
    for c in cands:
        if len(buys) >= slots:
            break
        if sector_count(keep + [by_t[b["ticker"]] for b in buys], c["sector"]) >= cap:
            skipped.append({"ticker": c["ticker"], "u_rank": c["u_rank"], "why": f"sector cap ({c['sector']})"})
            continue
        ne = next_earnings(earnings.get(c["ticker"]), first)
        buys.append({"ticker": c["ticker"], "sector": c["sector"], "u_rank": c["u_rank"], "composite": c["composite"],
                     "why": f"#{c['u_rank']} composite {c['composite']:.1f} (V {c.get('blk_value')} / Q {c.get('blk_quality')} / M {c.get('blk_momentum')} / Y {c.get('blk_yield')})",
                     "next_earnings": ne.isoformat() if ne else None, "ref_price": c.get("price")})
    return {"sells": sells, "buys": buys, "skipped": skipped[:30],
            "kept": [{"ticker": r["ticker"], "u_rank": r["u_rank"], "composite": r["composite"]} for r in keep],
            "buy_week": [first.isoformat(), last.isoformat()]}


# ---------------------------------------------------------------- crypto + persistence
def _key(password=None):
    from . import vault
    return vault.derive_key(password if password is not None else vault.load_password())


def enc_json(key, obj):
    from . import vault
    return vault.encrypt(key, json.dumps(obj, sort_keys=True, indent=1).encode())


def dec_json(key, blob):
    from . import vault
    return json.loads(vault.decrypt(key, blob))


def sha256_obj(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _git(*args, input=None, env=None):
    return subprocess.run(["git", *args], cwd=ROOT, input=input, capture_output=True, check=True,
                          env={**os.environ, **(env or {})})


class GitStore:
    """Reads/writes sim/*.enc on origin/main without touching the working tree (temporary index + commit-tree)."""

    def __init__(self, remote="origin", branch="main"):
        self.remote, self.branch = remote, branch

    def fetch(self):
        _git("fetch", "-q", self.remote, self.branch)

    def read(self, relpath):
        try:
            return _git("show", f"{self.remote}/{self.branch}:{relpath}").stdout
        except subprocess.CalledProcessError:
            p = ROOT / relpath
            return p.read_bytes() if p.exists() else None

    def write(self, files, message):
        """files: {relpath: bytes}. Fast-forward push on top of the fetched origin/main. False if rejected."""
        parent = _git("rev-parse", f"{self.remote}/{self.branch}").stdout.decode().strip()
        idx = ROOT / ".git" / f"sim-index-{os.getpid()}"
        env = {"GIT_INDEX_FILE": str(idx)}
        ident = {}
        for k, v in (("GIT_AUTHOR_NAME", "blink-sim"), ("GIT_AUTHOR_EMAIL", "blink-sim@users.noreply.github.com")):
            ident[k] = os.environ.get(k, v)
            ident[k.replace("AUTHOR", "COMMITTER")] = ident[k]
        try:
            _git("read-tree", parent, env=env)
            for rel, blob in files.items():
                h = _git("hash-object", "-w", "--stdin", input=blob).stdout.decode().strip()
                _git("update-index", "--add", "--cacheinfo", f"100644,{h},{rel}", env=env)
            tree = _git("write-tree", env=env).stdout.decode().strip()
            commit = _git("commit-tree", tree, "-p", parent, "-m", message, env={**env, **ident}).stdout.decode().strip()
        finally:
            idx.unlink(missing_ok=True)
        try:
            _git("push", "-q", self.remote, f"{commit}:refs/heads/{self.branch}")
            _git("fetch", "-q", self.remote, self.branch)
            return True
        except subprocess.CalledProcessError as e:
            log.info("SIM push rejected (another writer got there first?): %s", e.stderr.decode()[-200:])
            return False


class DirStore:
    """Plain directory store (tests, or a box without push access)."""

    def __init__(self, root):
        self.root = Path(root)

    def fetch(self):
        pass

    def read(self, relpath):
        p = self.root / relpath
        return p.read_bytes() if p.exists() else None

    def write(self, files, message):
        for rel, blob in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(blob)
        return True


# ---------------------------------------------------------------- freeze
def freeze(rankings_path=None, fund_dir=None, now=None, force=False, password=None):
    now = now or now_et()
    if now >= START_DT and not force:
        raise SystemExit("refusing to freeze after the Monday open (no hindsight edits)")
    if STRATEGY_ENC.exists() and not force:
        raise SystemExit(f"{STRATEGY_ENC} already exists; rules are frozen")
    rk = json.loads(Path(rankings_path or OUTPUT_DIR / "rankings.json").read_text())
    if rk.get("scoring_version") != "v2":
        raise SystemExit("rankings are not v2")
    uni = ranked_universe(rk)
    earn = load_earnings([r["ticker"] for r in uni[:80]] + [r["ticker"] for r in _rows(rk)], fund_dir)
    dec = select(rk, [], START_DAY, earn, initial=True)
    bench = sorted({r["ticker"] for r in _rows(rk) if r.get("sector_rank") == 1})
    strat = {
        "name": "blink v2 composite, weekly rebalance",
        "created_at": now.isoformat(),
        "rankings_generated_at": rk.get("generated_at"),
        "rankings_started_at": rk.get("started_at"),
        "start": START_DT.isoformat(), "end": END_DT.isoformat(), "initial_cash": INITIAL,
        "rules": RULES, "rules_text": RULES_TEXT,
        "rebalance_days": [d.isoformat() for d in rebalance_days()],
        "checkpoints": [[n, d.isoformat()] for n, d in CHECKPOINTS],
        "holidays": sorted(d.isoformat() for d in HOLIDAYS),
        "initial_picks": dec["buys"], "initial_skipped": dec["skipped"],
        "benchmarks": {"spy": "SPY", "sector_no1": bench},
    }
    key = _key(password)
    SIM_REPO_DIR.mkdir(exist_ok=True)
    STRATEGY_ENC.write_bytes(enc_json(key, strat))
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write(STRATEGY_JSON, json.dumps(strat, indent=1))
    return strat


# ---------------------------------------------------------------- prices
class Prices:
    """daily: {ticker: {date: (open, close)}}, intraday: {ticker: [(bar_end_dt, close)]} sorted, minute_open: entry."""

    def __init__(self, daily=None, intraday=None):
        self.daily = daily or {}
        self.intraday = intraday or {}

    def close(self, t, d):
        v = self.daily.get(t, {}).get(d)
        return v[1] if v else None

    def at(self, t, when):
        """Price of t at datetime `when`: the latest of (official daily closes at or before `when`, 15-minute bars
        ending at or before `when`); a daily close wins a tie with the last bar of the day."""
        best = None
        for d, (_o, c) in self.daily.get(t, {}).items():
            cd = close_dt(d)
            if cd <= when and (best is None or cd >= best[0]):
                best = (cd, c, 1)
        for end, px in self.intraday.get(t, []):
            if end > when:
                break
            if best is None or end > best[0]:
                best = (end, px, 0)
        return best[1] if best else None

    def last(self, t, now):
        return self.at(t, now)


def _yf_frame(tickers, **kw):
    import yfinance as yf
    df = yf.download(sorted(set(tickers)), auto_adjust=False, progress=False, group_by="ticker", threads=True, **kw)
    out = {}
    for t in set(tickers):
        try:
            sub = df[t] if len(set(tickers)) > 1 or isinstance(df.columns[0], tuple) else df
            sub = sub.dropna(subset=["Open", "Close"])
            if len(sub):
                out[t] = sub
        except Exception:
            pass
    return out


def fetch_prices(tickers, now):
    if not tickers:
        return Prices()
    daily, intraday = {}, {}
    for t, sub in _yf_frame(tickers, start=(START_DAY - timedelta(days=10)).isoformat(),
                            end=(now.date() + timedelta(days=1)).isoformat(), interval="1d").items():
        daily[t] = {ix.date(): (float(r.Open), float(r.Close)) for ix, r in sub.iterrows()}
    if now >= START_DT - timedelta(days=4):
        for t, sub in _yf_frame(tickers, period="10d", interval="15m", prepost=False).items():
            idx = sub.index.tz_convert(ET) if sub.index.tz is not None else sub.index.tz_localize(ET)
            intraday[t] = sorted((min(ix.to_pydatetime() + timedelta(minutes=15), now), float(c))
                                 for ix, c in zip(idx, sub["Close"]) if ix.to_pydatetime() < now)
    # never use today's daily bar as a "close" before the close: it is the live price
    for t in daily:
        if now < close_dt(now.date()) and now.date() in daily[t]:
            del daily[t][now.date()]
    return Prices(daily, intraday)


def fetch_open_prints(tickers, day):
    """First trade at/after 9:30 ET on `day`: 1-minute bar open (yfinance keeps ~30 days), then 5-minute (60 days),
    then the daily open. Returns {ticker: {price, time, source}}."""
    out = {}
    nxt = (day + timedelta(days=1)).isoformat()
    for interval, label in (("1m", "yfinance 1-min bar open, first bar at/after 9:30 ET"),
                            ("5m", "yfinance 5-min bar open, first bar at/after 9:30 ET")):
        need = [t for t in tickers if t not in out]
        if not need:
            break
        try:
            frames = _yf_frame(need, start=day.isoformat(), end=nxt, interval=interval, prepost=False)
        except Exception as e:
            log.warning("SIM %s open prints failed: %s", interval, e)
            continue
        for t, sub in frames.items():
            idx = sub.index.tz_convert(ET) if sub.index.tz is not None else sub.index.tz_localize(ET)
            sub = sub.set_index(idx)
            sub = sub[(sub.index >= at(day, OPEN_T)) & (sub.index.date == day)]
            if len(sub):
                out[t] = {"price": round(float(sub["Open"].iloc[0]), 4), "time": sub.index[0].isoformat(), "source": label}
    need = [t for t in tickers if t not in out]
    if need:
        for t, sub in _yf_frame(need, start=day.isoformat(), end=nxt, interval="1d").items():
            if len(sub) and sub.index[0].date() == day:
                out[t] = {"price": round(float(sub["Open"].iloc[0]), 4), "time": at(day, OPEN_T).isoformat(),
                          "source": "yfinance daily open (official opening price)"}
    return out


# ---------------------------------------------------------------- replay
def _slip(rules):
    return rules["slippage_bps"] / 10_000.0


def replay(strategy, state, prices=None, now=None, provisional=None):
    """Rebuild the trade ledger from the frozen strategy + recorded decisions/fills.

    provisional: {ticker: price} used for fills not yet recorded (marked provisional).
    Returns dict(trades, cash, positions{t: shares}, loss_sales{t: date}).
    """
    rules = strategy["rules"]
    s = _slip(rules)
    provisional = provisional or {}
    cash, pos, trades = float(strategy["initial_cash"]), {}, []
    entry = (state or {}).get("entry") or {}
    efills = entry.get("fills") or {}
    picks = strategy["initial_picks"]
    if efills:
        alloc = cash / rules["portfolio_size"]
        for p in picks:
            f = efills.get(p["ticker"])
            if not f:
                continue
            px = f["price"] * (1 + s)
            sh = alloc / px
            cash -= alloc
            pos[p["ticker"]] = pos.get(p["ticker"], 0) + sh
            trades.append({"time": f["time"], "date": START_DAY.isoformat(), "ticker": p["ticker"], "side": "BUY",
                           "shares": sh, "fill": f["price"], "exec": px, "amount": alloc, "slippage": sh * f["price"] * s,
                           "reason": "initial pick " + p["why"], "source": f["source"], "provisional": False})
    loss_sales = {}
    basis = {}   # running average basis per ticker for loss_sales tracking (tax module does FIFO properly)
    for tr in trades:
        basis[tr["ticker"]] = basis.get(tr["ticker"], 0) + tr["amount"]
    for wk in (state or {}).get("weeks", []):
        if wk.get("missed"):
            continue
        d = date.fromisoformat(wk["date"])
        fills = wk.get("fills") or {}
        tm = close_dt(d).isoformat()

        def fill_px(t):
            if t in fills:
                return fills[t]["price"], fills[t]["source"], False
            if t in provisional:
                return provisional[t], "provisional: latest price, official close not yet recorded", True
            return None, None, True
        for sl in wk.get("sells", []):
            t = sl["ticker"]
            if t not in pos:
                continue
            px, src, prov = fill_px(t)
            if px is None:
                continue
            sh = pos.pop(t)
            proceeds = sh * px * (1 - s)
            cash += proceeds
            if proceeds < basis.get(t, 0):
                loss_sales[t] = d
            basis.pop(t, None)
            trades.append({"time": tm, "date": d.isoformat(), "ticker": t, "side": "SELL", "shares": sh, "fill": px,
                           "exec": px * (1 - s), "amount": proceeds, "slippage": sh * px * s, "reason": sl["reason"],
                           "source": src, "provisional": prov})
        empty = rules["portfolio_size"] - len(pos)
        buys = [b for b in wk.get("buys", []) if fill_px(b["ticker"])[0] is not None]
        if buys and empty > 0:
            alloc = cash / empty
            for b in buys[:empty]:
                t = b["ticker"]
                px, src, prov = fill_px(t)
                ex = px * (1 + s)
                sh = alloc / ex
                cash -= alloc
                pos[t] = pos.get(t, 0) + sh
                basis[t] = basis.get(t, 0) + alloc
                trades.append({"time": tm, "date": d.isoformat(), "ticker": t, "side": "BUY", "shares": sh, "fill": px,
                               "exec": ex, "amount": alloc, "slippage": sh * px * s, "reason": b["why"],
                               "source": src, "provisional": prov})
    if abs(cash) < 1e-9:
        cash = 0.0
    return {"trades": trades, "cash": cash, "positions": pos, "loss_sales": loss_sales}


def bench_book(strategy, state, which):
    """Benchmark buy-and-hold book from the entry fills: {ticker: shares}."""
    efills = ((state or {}).get("entry") or {}).get("fills") or {}
    s = _slip(strategy["rules"])
    names = ["SPY"] if which == "spy" else strategy["benchmarks"]["sector_no1"]
    have = [t for t in names if t in efills]
    if not have:
        return None
    alloc = strategy["initial_cash"] / len(names)
    book = {t: alloc / (efills[t]["price"] * (1 + s)) for t in have}
    return {"shares": book, "cash": alloc * (len(names) - len(have))}


def book_value(book, prices, when):
    v = book.get("cash", 0.0)
    for t, sh in book["shares"].items():
        px = prices.at(t, when)
        if px is None:
            return None
        v += sh * px
    return v


def positions_at(trades, when, initial):
    cash, pos = initial, {}
    for tr in trades:
        if datetime.fromisoformat(tr["time"]) > when:
            break
        if tr["side"] == "BUY":
            cash -= tr["amount"]
            pos[tr["ticker"]] = pos.get(tr["ticker"], 0) + tr["shares"]
        else:
            cash += tr["amount"]
            pos.pop(tr["ticker"], None)
    return cash, pos


def portfolio_value(trades, prices, when, initial):
    cash, pos = positions_at(trades, when, initial)
    v = cash
    for t, sh in pos.items():
        px = prices.at(t, when)
        if px is None:
            return None
        v += sh * px
    return v


def curve_times(now, prices, intraday_days=INTRADAY_DAYS):
    """Entry time, then daily closes for older sessions and 15-min bar ends for the last few sessions (<= now)."""
    end = min(now, END_DT)
    days = [d for d in trading_days(START_DAY, end.date())]
    recent = set(days[-intraday_days:])
    bar_ends = sorted({e for lst in prices.intraday.values() for e, _ in lst})
    out = [START_DT]
    for d in days:
        if d in recent:
            out += [e for e in bar_ends if e.date() == d and at(d, OPEN_T) < e < close_dt(d) and e <= end]
        if close_dt(d) <= end:
            out.append(close_dt(d))
    if end < close_dt(end.date()) and is_trading_day(end.date()) and end > START_DT:
        out.append(end)
    return sorted(set(out))


# ---------------------------------------------------------------- tax (lot-level FIFO, wash sales)
def tax_report(trades, marks, now, year_split=date(2026, 12, 31)):
    """Lot-level FIFO accounting on the replayed trades.

    Wash sale: a sale at a loss with a purchase of the same ticker within 30 days before or after (other than the shares
    sold) -> the loss is disallowed in proportion to the replacement shares and added to the replacement lot's basis.
    Every lot is under 1 year old by Mar 31 2027, so everything is short-term.
    """
    lots = []
    for i, tr in enumerate(trades):
        if tr["side"] == "BUY":
            lots.append({"id": i, "ticker": tr["ticker"], "date": tr["date"], "time": tr["time"], "shares": tr["shares"],
                         "open": tr["shares"], "basis": tr["amount"], "wash_adj": 0.0, "repl_used": 0.0,
                         "provisional": tr.get("provisional", False)})
    realized, washes = [], []
    for i, tr in enumerate(trades):
        if tr["side"] != "SELL":
            continue
        t, sd, st = tr["ticker"], date.fromisoformat(tr["date"]), datetime.fromisoformat(tr["time"])
        need, consumed = tr["shares"], []
        for lot in lots:
            if lot["ticker"] != t or lot["open"] <= 1e-12 or datetime.fromisoformat(lot["time"]) > st:
                continue
            take = min(lot["open"], need)
            frac = take / lot["shares"]
            consumed.append((lot, take, (lot["basis"] + lot["wash_adj"]) * frac))
            lot["open"] -= take
            need -= take
            if need <= 1e-12:
                break
        for lot, take, basis in consumed:
            proceeds = tr["amount"] * take / tr["shares"]
            gain = proceeds - basis
            held_days = (sd - date.fromisoformat(lot["date"])).days
            rec = {"ticker": t, "acquired": lot["date"], "sold": tr["date"], "shares": take, "proceeds": proceeds,
                   "basis": basis, "gain": gain, "disallowed": 0.0, "days": held_days,
                   "term": "short" if held_days <= 365 else "long", "tax_year": sd.year,
                   "provisional": tr.get("provisional", False) or lot["provisional"]}
            if gain < 0:
                left = take
                for rl in lots:
                    if left <= 1e-12:
                        break
                    if rl["ticker"] != t or rl["id"] == lot["id"] or any(rl is c[0] for c in consumed):
                        continue
                    rd = date.fromisoformat(rl["date"])
                    if abs((rd - sd).days) > 30:
                        continue
                    cap = rl["shares"] - rl["repl_used"]
                    if cap <= 1e-12:
                        continue
                    use = min(cap, left)
                    dis = -gain * use / take
                    rl["repl_used"] += use
                    rl["wash_adj"] += dis
                    rec["disallowed"] += dis
                    left -= use
                    washes.append({"ticker": t, "loss_sale": tr["date"], "replacement": rl["date"], "shares": use,
                                   "disallowed": dis})
            rec["recognized"] = rec["gain"] + rec["disallowed"]
            realized.append(rec)
    open_lots, unreal = [], 0.0
    for lot in lots:
        if lot["open"] > 1e-9:
            frac = lot["open"] / lot["shares"]
            b = (lot["basis"] + lot["wash_adj"]) * frac
            px = marks.get(lot["ticker"])
            mv = lot["open"] * px if px is not None else None
            days = (now.date() - date.fromisoformat(lot["date"])).days
            open_lots.append({"ticker": lot["ticker"], "acquired": lot["date"], "shares": lot["open"], "basis": b,
                              "wash_adj": lot["wash_adj"] * frac, "value": mv,
                              "unrealized": (mv - b) if mv is not None else None, "days": days,
                              "term": "short" if days <= 365 else "long",
                              "long_term_on": (date.fromisoformat(lot["date"]) + timedelta(days=366)).isoformat()})
            if mv is not None:
                unreal += mv - b
    years = {}
    for y in (year_split.year, year_split.year + 1):
        rs = [r for r in realized if r["tax_year"] == y]
        g = sum(r["recognized"] for r in rs if r["recognized"] > 0)
        l = sum(r["recognized"] for r in rs if r["recognized"] < 0)
        years[str(y)] = {"st_gains": g, "st_losses": l, "net_st": g + l, "disallowed": sum(r["disallowed"] for r in rs),
                         "sales": len(rs)}
    # loss sales whose 30-day window is still open (a repurchase could still make them wash sales)
    open_windows = [{"ticker": r["ticker"], "sold": r["sold"],
                     "window_closes": (date.fromisoformat(r["sold"]) + timedelta(days=30)).isoformat(), "loss": r["gain"]}
                    for r in realized if r["gain"] < 0 and r["disallowed"] == 0
                    and date.fromisoformat(r["sold"]) + timedelta(days=30) >= now.date()]
    y2 = str(year_split.year + 1)
    return {"realized": realized, "open_lots": open_lots, "washes": washes, "years": years,
            "unrealized_st": unreal, "open_wash_windows": open_windows,
            "if_liquidated_2027_net_st": years[y2]["net_st"] + unreal,
            "loss_limit_note": "A net capital loss offsets up to $3,000 of ordinary income per year; the rest carries forward.",
            "label": "estimate, confirm with CPA"}


# ---------------------------------------------------------------- main step
def _pick_rankings(rankings, close_at, window_min):
    """True if these rankings may drive the decision for the close at `close_at` (started in the window before it)."""
    try:
        st = datetime.fromisoformat(rankings.get("started_at") or rankings.get("generated_at"))
    except Exception:
        return False
    return close_at - timedelta(minutes=window_min) <= st < close_at and rankings.get("scoring_version") == "v2"


def advance_state(strategy, state, now, rankings=None, earnings_fn=None, open_prints_fn=None, prices=None,
                  role="unknown"):
    """Record whatever is now due (entry fills, weekly decisions, weekly fills). Pure apart from the injected fetchers.
    Returns (new_state, list of change descriptions)."""
    st = copy.deepcopy(state)
    rules = strategy["rules"]
    changes = []
    entry = st.setdefault("entry", {})
    all_entry = sorted({p["ticker"] for p in strategy["initial_picks"]} | {"SPY"} | set(strategy["benchmarks"]["sector_no1"]))
    if now >= START_DT + timedelta(minutes=2) and len(entry.get("fills") or {}) < len(all_entry) and open_prints_fn:
        have = entry.get("fills") or {}
        got = open_prints_fn([t for t in all_entry if t not in have], START_DAY)
        if got:
            entry["fills"] = {**have, **got}
            entry["captured_at"] = now.isoformat()
            entry["captured_by"] = role
            changes.append(f"entry fills {len(got)}")
    weeks = st.setdefault("weeks", [])
    done = {w["date"] for w in weeks}
    for d in rebalance_days():
        cd = close_dt(d)
        if d.isoformat() in done or now < cd - timedelta(minutes=rules["decision_window_minutes"]):
            continue
        if not entry.get("fills"):
            break
        if rankings is not None and _pick_rankings(rankings, cd, rules["decision_window_minutes"]):
            led = replay(strategy, st, provisional={})
            holdings = list(led["positions"])
            basis = {}
            for tr in led["trades"]:
                if tr["side"] == "BUY":
                    basis[tr["ticker"]] = tr["exec"]
            uni_t = [r["ticker"] for r in _rows(rankings)]
            dec = select(rankings, holdings, d, earnings_fn(uni_t) if earnings_fn else {}, led["loss_sales"], basis, rules)
            weeks.append({"date": d.isoformat(), "decided_at": now.isoformat(), "decided_by": role,
                          "rankings_started_at": rankings.get("started_at"),
                          "rankings_generated_at": rankings.get("generated_at"),
                          "sells": dec["sells"], "buys": dec["buys"], "kept": dec["kept"], "skipped": dec["skipped"],
                          "buy_week": dec["buy_week"], "fills": {}})
            changes.append(f"decision {d}: sell {[x['ticker'] for x in dec['sells']]} buy {[x['ticker'] for x in dec['buys']]}")
            done.add(d.isoformat())
        elif now >= cd + timedelta(minutes=MISSED_GRACE_MIN):
            weeks.append({"date": d.isoformat(), "missed": True, "recorded_at": now.isoformat(), "decided_by": role,
                          "why": "no blink refresh started in the 30 minutes before the close"})
            changes.append(f"missed {d}")
            done.add(d.isoformat())
        break   # one week at a time, in order
    weeks.sort(key=lambda w: w["date"])
    if prices is not None:
        for wk in weeks:
            if wk.get("missed"):
                continue
            d = date.fromisoformat(wk["date"])
            if now < close_dt(d) + timedelta(minutes=rules["fill_capture_delay_minutes"]):
                continue
            need = [x["ticker"] for x in wk["sells"] + wk["buys"] if x["ticker"] not in wk.get("fills", {})]
            got = {}
            for t in need:
                c = prices.close(t, d)
                if c is not None:
                    got[t] = {"price": round(c, 4), "time": close_dt(d).isoformat(), "source": "yfinance daily bar close (official close)"}
            if got:
                wk.setdefault("fills", {}).update(got)
                changes.append(f"fills {d}: {sorted(got)}")
    return st, changes


def checkpoint_rows(trades, prices, strategy, state, now):
    spy, sec = bench_book(strategy, state, "spy"), bench_book(strategy, state, "sector")
    rows = []
    for name, d in CHECKPOINTS:
        when = close_dt(d)
        row = {"label": name, "date": d.isoformat(), "status": "pending"}
        if now >= when:
            pv = portfolio_value(trades, prices, when, strategy["initial_cash"])
            row.update(portfolio=pv, spy=book_value(spy, prices, when) if spy else None,
                       sector_no1=book_value(sec, prices, when) if sec else None,
                       status="final" if prices.close("SPY", d) is not None else "provisional")
        rows.append(row)
    return rows


def build_output(strategy, state, prices, now, strategy_sha):
    rules = strategy["rules"]
    efills = (state.get("entry") or {}).get("fills") or {}
    out = {"generated_at": now.isoformat(), "strategy_sha256": strategy_sha, "strategy_created_at": strategy["created_at"],
           "start": strategy["start"], "end": strategy["end"], "initial_cash": strategy["initial_cash"],
           "rules": rules, "rules_text": strategy["rules_text"], "rankings_generated_at": strategy["rankings_generated_at"],
           "checkpoints_def": strategy["checkpoints"], "benchmarks": strategy["benchmarks"],
           "caveats": [
               "Hypothetical paper trading: no orders are placed. Fills are modelled from Yahoo Finance prices (may be delayed or revised) plus 5 bps slippage.",
               "Entry = first 1-minute bar open after 9:30 ET (a real market order could fill differently); weekly trades fill at the official close.",
               "Price return only (dividends ignored for the portfolio and benchmarks); cash earns 0%.",
               "Taxes are estimates, not advice: federal short-term rates only, no state tax, no other income. Confirm with a CPA."]}
    nxt = next(((n, d) for n, d in strategy["checkpoints"] if close_dt(date.fromisoformat(d)) > now), None)
    out["next_checkpoint"] = {"label": nxt[0], "date": nxt[1], "at": close_dt(date.fromisoformat(nxt[1])).isoformat()} if nxt else None
    out["next_rebalance"] = next((d for d in strategy["rebalance_days"] if close_dt(date.fromisoformat(d)) > now), None)
    if not efills:
        last_close = {}
        for p in strategy["initial_picks"] + [{"ticker": "SPY"}]:
            days = sorted(prices.daily.get(p["ticker"], {}))
            if days:
                last_close[p["ticker"]] = {"date": days[-1].isoformat(), "close": prices.daily[p["ticker"]][days[-1]][1]}
        alloc = strategy["initial_cash"] / rules["portfolio_size"]
        out.update(status="pre-market", planned=[dict(p, alloc=alloc, last_close=last_close.get(p["ticker"]),
                                                      est_shares=(alloc / last_close[p["ticker"]]["close"]) if p["ticker"] in last_close else None)
                                                 for p in strategy["initial_picks"]],
                   spy_last_close=last_close.get("SPY"), value=strategy["initial_cash"], holdings=[], trades=[], curve=[],
                   checkpoints=[{"label": n, "date": d, "status": "pending"} for n, d in strategy["checkpoints"]],
                   tax=tax_report([], {}, now), decisions=[])
        return out
    marks_now = {}
    led0 = replay(strategy, state)
    tick = {tr["ticker"] for tr in led0["trades"]} | {b["ticker"] for w in state.get("weeks", []) for b in w.get("buys", [])}
    for t in tick | {"SPY"} | set(strategy["benchmarks"]["sector_no1"]):
        px = prices.last(t, min(now, END_DT))
        if px is not None:
            marks_now[t] = px
    led = replay(strategy, state, provisional=marks_now)
    when = min(now, END_DT)
    trades = [tr for tr in led["trades"] if datetime.fromisoformat(tr["time"]) <= when]
    pending = [tr for tr in led["trades"] if datetime.fromisoformat(tr["time"]) > when]
    cash_now, _pos = positions_at(trades, when, strategy["initial_cash"])
    value = cash_now + sum(sh * marks_now.get(t, 0) for t, sh in _pos.items())
    spy, sec = bench_book(strategy, state, "spy"), bench_book(strategy, state, "sector")
    spy_v = book_value(spy, prices, when) if spy else None
    sec_v = book_value(sec, prices, when) if sec else None
    curve = []
    for tm in curve_times(now, prices):
        pv = strategy["initial_cash"] if tm == START_DT else portfolio_value(trades, prices, tm, strategy["initial_cash"])
        sv = strategy["initial_cash"] if tm == START_DT else (book_value(spy, prices, tm) if spy else None)
        bv = strategy["initial_cash"] if tm == START_DT else (book_value(sec, prices, tm) if sec else None)
        if pv is not None:
            curve.append([tm.isoformat(), round(pv, 2), None if sv is None else round(sv, 2), None if bv is None else round(bv, 2)])
    # holdings with FIFO basis
    tax = tax_report(trades, marks_now, when)
    hold = {}
    for lot in tax["open_lots"]:
        h = hold.setdefault(lot["ticker"], {"ticker": lot["ticker"], "shares": 0.0, "basis": 0.0, "acquired": lot["acquired"]})
        h["shares"] += lot["shares"]
        h["basis"] += lot["basis"]
    sector_of = {p["ticker"]: p.get("sector") for p in strategy["initial_picks"]}
    for w in state.get("weeks", []):
        for b in w.get("buys", []):
            sector_of[b["ticker"]] = b.get("sector")
    holdings = []
    for t, h in hold.items():
        px = marks_now.get(t)
        mv = h["shares"] * px if px is not None else None
        holdings.append({**h, "sector": sector_of.get(t), "entry": h["basis"] / h["shares"], "last": px, "value": mv,
                         "weight": (mv / value) if mv is not None and value else None,
                         "pnl": (mv - h["basis"]) if mv is not None else None,
                         "pnl_pct": ((mv / h["basis"] - 1) * 100) if mv is not None and h["basis"] else None})
    holdings.sort(key=lambda h: -(h["value"] or 0))
    final = now >= END_DT + timedelta(minutes=rules["fill_capture_delay_minutes"]) and prices.close("SPY", END_DAY) is not None
    status = "final" if final else ("live" if START_DT <= now <= END_DT else "after-hours")
    out.update(status=status, value=value, cash=cash_now,
               pending=[{k: tr[k] for k in ("time", "ticker", "side", "fill", "amount", "reason")} for tr in pending], pnl=value - strategy["initial_cash"],
               pnl_pct=(value / strategy["initial_cash"] - 1) * 100,
               spy_value=spy_v, sector_no1_value=sec_v, holdings=holdings,
               trades=[{k: tr[k] for k in ("time", "date", "ticker", "side", "shares", "fill", "exec", "amount", "slippage",
                                          "reason", "source", "provisional")} for tr in trades][::-1],
               curve=curve, checkpoints=checkpoint_rows(trades, prices, strategy, state, now), tax=tax,
               entry_fills={t: efills[t] for t in sorted(efills)},
               decisions=[{k: w.get(k) for k in ("date", "decided_at", "decided_by", "rankings_started_at", "sells", "buys",
                                                 "kept", "missed", "why", "buy_week")} for w in state.get("weeks", [])][::-1],
               slippage_total=sum(tr["slippage"] for tr in trades), marks_as_of=when.isoformat())
    return out


def step(now=None, store=None, role="box", rankings_path=None, password=None, push=True, prices_fn=fetch_prices,
         open_prints_fn=fetch_open_prints, earnings_fn=load_earnings, out_path=SIM_OUT):
    """One sim cycle after a refresh: advance + persist the state if anything became due, then write sim.json."""
    now = now or now_et()
    store = store or GitStore()
    key = _key(password)
    for attempt in range(3):
        try:
            store.fetch()
        except Exception as e:
            log.warning("SIM fetch failed (%s); using local copies", e)
        fin = store.read("sim/final.enc")
        if fin:
            out = dec_json(key, fin)
            atomic_write(out_path, json.dumps(sanitize(out)))
            return out, ["final (frozen)"]
        sblob = store.read("sim/strategy.enc")
        if not sblob:
            log.info("SIM no frozen strategy yet; nothing to do")
            return None, []
        strategy = dec_json(key, sblob)
        sha = sha256_obj(strategy)
        stblob = store.read("sim/state.enc")
        state = dec_json(key, stblob) if stblob else {"version": 1, "strategy_sha256": sha, "weeks": []}
        if state.get("strategy_sha256") != sha:
            raise SystemExit("frozen strategy changed after the state was started (hash mismatch); refusing to continue")
        rankings = None
        try:
            rankings = json.loads(Path(rankings_path or OUTPUT_DIR / "rankings.json").read_text())
        except Exception:
            pass
        led = replay(strategy, state)
        tick = ({p["ticker"] for p in strategy["initial_picks"]} | {"SPY"} | set(strategy["benchmarks"]["sector_no1"])
                | {tr["ticker"] for tr in led["trades"]}
                | {x["ticker"] for w in state.get("weeks", []) for x in w.get("buys", []) + w.get("sells", [])})
        prices = prices_fn(sorted(tick), now)
        new, changes = advance_state(strategy, state, now, rankings, earnings_fn, open_prints_fn, prices, role)
        if any(c.startswith("decision") for c in changes):
            extra = {b["ticker"] for w in new["weeks"] for b in w.get("buys", [])} - tick
            if extra:
                prices = prices_fn(sorted(tick | extra), now)
        files = {}
        if changes:
            files["sim/state.enc"] = enc_json(key, new)
        out = build_output(strategy, new, prices, now, sha)
        if out["status"] == "final":
            files["sim/final.enc"] = enc_json(key, out)
        if files and push:
            ok = store.write(files, f"sim: {'; '.join(changes) or 'final'} ({role}, {now.strftime('%Y-%m-%d %H:%M')} ET)")
            if not ok:
                continue      # someone else wrote first: re-read and recompute
        if files:
            LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            atomic_write(LOCAL_DIR / "state.json", json.dumps(new, indent=1))
        atomic_write(out_path, json.dumps(sanitize(out)))
        for c in changes:
            log.info("SIM %s", c)
        return out, changes
    log.warning("SIM gave up after 3 push attempts")
    return None, []

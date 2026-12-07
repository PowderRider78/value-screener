"""Continuous mode: APScheduler loop with a watched control file.

Control file state/control.json (edit via `python -m screener control ...` or the HTTP API):
  {"paused": false, "interval_minutes": 15, "window_start": "08:30", "window_end": "17:30",
   "market_hours_only": true, "run_now": false}
Default: every 15 min, clock-aligned, 8:30 AM–5:30 PM America/New_York, weekdays (37 runs/day).
The scheduler polls the file every 5 s; interval or window changes reschedule the refresh job live.
"""
import json, logging, threading, time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from .config import (CONTROL_FILE, DEFAULT_CONTROL, DEFAULT_WINDOW_END, DEFAULT_WINDOW_START,
                     HISTORY_FILE, LOG_DIR, OUTPUT_DIR, TZ, parse_hhmm)
from .util import atomic_write_json, now_et, ET
from .pipeline import run_refresh

log = logging.getLogger("screener")
rlog = logging.getLogger("screener.refresh")


def setup_refresh_log():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if not any(isinstance(h, RotatingFileHandler) for h in rlog.handlers):
        h = RotatingFileHandler(LOG_DIR / "refresh.log", maxBytes=2_000_000, backupCount=5)
        h.setFormatter(logging.Formatter("%(asctime)s ET | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
        rlog.addHandler(h)
        rlog.setLevel(logging.INFO)


def read_control():
    c = dict(DEFAULT_CONTROL)
    try:
        c.update(json.loads(CONTROL_FILE.read_text()))
    except FileNotFoundError:
        atomic_write_json(CONTROL_FILE, c)
    except Exception as e:
        log.warning("bad control file (%s); using defaults", e)
    return c


def update_control(**kw):
    c = read_control()
    c.update({k: v for k, v in kw.items() if v is not None})
    atomic_write_json(CONTROL_FILE, c)
    return c


def market_open(t=None, ctl=None):
    """True during the configured weekday window (default 08:30–17:30 ET, inclusive).
    Exchange holidays are not modelled."""
    t = t or now_et()
    ctl = ctl or read_control()
    if ctl.get("market_hours_only", True) is False:
        return True
    if t.weekday() >= 5:
        return False
    try:
        start = parse_hhmm(ctl.get("window_start", DEFAULT_WINDOW_START))
        end = parse_hhmm(ctl.get("window_end", DEFAULT_WINDOW_END))
    except ValueError:
        start, end = 8 * 60 + 30, 17 * 60 + 30
    return start <= t.hour * 60 + t.minute <= end


def next_slot(after, start=None, end=None, interval_minutes=None, market_hours_only=True, tz=None):
    """Next clock-aligned run at or after `after` (aware datetime).

    Slots are window_start, window_start+interval, ... up through window_end (inclusive)
    on weekdays when market_hours_only is true; otherwise the same clock alignment all day.
    """
    from datetime import datetime, timedelta
    tz = tz or ET
    if after.tzinfo is None:
        after = after.replace(tzinfo=tz)
    else:
        after = after.astimezone(tz)
    start = start or DEFAULT_WINDOW_START
    end = end or DEFAULT_WINDOW_END
    interval_minutes = float(interval_minutes if interval_minutes is not None else 15)
    if interval_minutes <= 0:
        interval_minutes = 15
    start_m = parse_hhmm(start)
    end_m = parse_hhmm(end)
    step = timedelta(minutes=interval_minutes)
    day = after.date()
    for _ in range(16):
        weekday = datetime(day.year, day.month, day.day, tzinfo=tz).weekday()
        if (not market_hours_only) or weekday < 5:
            start_dt = datetime(day.year, day.month, day.day,
                                start_m // 60, start_m % 60, tzinfo=tz)
            if market_hours_only:
                end_dt = datetime(day.year, day.month, day.day,
                                  end_m // 60, end_m % 60, tzinfo=tz)
                t = start_dt
                # cap iterations (e.g. 1-min interval over 9 hours)
                for _k in range(int((end_m - start_m) / interval_minutes) + 3):
                    if t > end_dt:
                        break
                    if t >= after:
                        return t
                    t += step
            else:
                midnight = datetime(day.year, day.month, day.day, 0, 0, tzinfo=tz)
                first, guard = start_dt, 0
                while first - step >= midnight and guard < 2000:
                    first -= step
                    guard += 1
                t, next_mid, guard = first, midnight + timedelta(days=1), 0
                while t < next_mid and guard < 2000:
                    if t >= after:
                        return t
                    t += step
                    guard += 1
        day += timedelta(days=1)
    return None


def upcoming_runs(n=3, ctl=None, after=None):
    ctl = ctl or read_control()
    t = after or now_et()
    out = []
    for _ in range(n):
        slot = next_slot(t, ctl.get("window_start", DEFAULT_WINDOW_START),
                         ctl.get("window_end", DEFAULT_WINDOW_END),
                         ctl.get("interval_minutes", 15),
                         ctl.get("market_hours_only", True))
        if slot is None:
            break
        out.append(slot)
        t = slot + timedelta(seconds=1)
    return out


class WindowTrigger(BaseTrigger):
    """Clock-aligned runs inside a daily window (weekdays by default)."""

    def __init__(self, start, end, interval_minutes, market_hours_only=True, timezone=None):
        self.start = start
        self.end = end
        self.interval_minutes = float(interval_minutes)
        self.market_hours_only = bool(market_hours_only)
        self.timezone = timezone or ET

    def get_next_fire_time(self, previous_fire_time, now):
        tz = self.timezone
        now = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
        after = now
        if previous_fire_time is not None:
            prev = previous_fire_time.astimezone(tz) if previous_fire_time.tzinfo else previous_fire_time.replace(tzinfo=tz)
            if prev >= after:
                after = prev + timedelta(seconds=1)
        return next_slot(after, self.start, self.end, self.interval_minutes, self.market_hours_only, tz)

    def __str__(self):
        hours = "weekdays" if self.market_hours_only else "any-hours"
        return f"window[{self.start}–{self.end}/{self.interval_minutes:g}min {hours} {TZ}]"

    def __repr__(self):
        return f"<{self}>"


def make_trigger(ctl=None):
    ctl = ctl or read_control()
    return WindowTrigger(ctl.get("window_start", DEFAULT_WINDOW_START),
                         ctl.get("window_end", DEFAULT_WINDOW_END),
                         ctl.get("interval_minutes", 15),
                         ctl.get("market_hours_only", True), ET)


class Runner:
    def __init__(self, run_kwargs, volume_kwargs=None):
        self.run_kwargs = run_kwargs
        self.volume_kwargs = volume_kwargs or {}
        self.lock = threading.Lock()
        self.sched = BackgroundScheduler(timezone=TZ)
        self.ctl = read_control()
        self.last = None
        self.running = False

    # ---- jobs ----
    def refresh(self, reason="interval"):
        ctl = read_control()
        if ctl["paused"] and reason != "manual":
            rlog.info("SKIP reason=%s paused=true", reason)
            return
        if ctl.get("market_hours_only", True) and not market_open(ctl=ctl) and reason not in ("manual", "startup"):
            rlog.info("SKIP reason=%s outside window %s–%s ET (market_hours_only=true)",
                      reason, ctl.get("window_start", DEFAULT_WINDOW_START),
                      ctl.get("window_end", DEFAULT_WINDOW_END))
            return
        if not self.lock.acquire(blocking=False):
            rlog.info("SKIP reason=%s previous refresh still running", reason)
            return
        self.running = True
        t0 = time.time()
        try:
            job = self.sched.get_job("refresh")
            nxt = job.next_run_time.isoformat() if job and job.next_run_time else None
            sched_info = dict(ctl, next_run=nxt, market_open=market_open(ctl=ctl))
            meta, _ = run_refresh(console=False, schedule_info=sched_info, **self.run_kwargs)
            errs = meta["errors"]
            rec = {"ts": now_et().isoformat(), "reason": reason, "ok": True, "duration_s": meta["run_seconds"],
                   "tickers": meta["universe_size"], "fetched_fresh": meta["fetched_fresh"],
                   "from_cache": meta["from_cache"], "scored": meta["scored"], "errors": len(errs),
                   "prices_missing": len(meta["prices_missing"])}
            rlog.info("REFRESH ok reason=%s duration=%.1fs tickers=%d fresh=%d cached=%d scored=%d errors=%d%s",
                      reason, meta["run_seconds"], meta["universe_size"], meta["fetched_fresh"], meta["from_cache"],
                      meta["scored"], len(errs), (" error_tickers=" + ",".join(list(errs)[:15])) if errs else "")
        except Exception as e:
            rec = {"ts": now_et().isoformat(), "reason": reason, "ok": False,
                   "duration_s": round(time.time() - t0, 1), "error": str(e)[:300]}
            rlog.exception("REFRESH failed reason=%s: %s", reason, e)
        finally:
            self.running = False
            self.lock.release()
        self.last = rec
        self._append_history(rec)
        # Paper-trading sim: record anything now due (fallback writer; Actions usually gets there first) + sim.json
        try:
            from .sim import step as sim_step
            _out, changes = sim_step(role="box")
            if changes:
                rlog.info("SIM %s", "; ".join(changes))
        except SystemExit as e:
            rlog.warning("SIM stopped: %s", e)
        except Exception:
            rlog.exception("SIM error")
        # After an in-window cycle, keep GitHub Pages fresh if Actions did not start on its own.
        try:
            from .pages_fallback import maybe_dispatch
            maybe_dispatch()
        except Exception:
            rlog.exception("PAGES error: unexpected")

    def volume(self, reason="daily"):
        from .volume import build_volume
        t0 = time.time()
        try:
            p = build_volume(**self.volume_kwargs)
            rlog.info("VOLUME ok reason=%s duration=%.1fs largest=%s finra_week=%s finra_days=%d",
                      reason, p["run_seconds"], p["largest_by_dollars"], p["finra_week"], len(p["finra_days_available"]))
        except Exception as e:
            rlog.exception("VOLUME failed reason=%s after %.1fs: %s", reason, time.time() - t0, e)

    def _append_history(self, rec):
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(HISTORY_FILE, "a") as f:
            f.write(json.dumps(rec) + "\n")
        lines = HISTORY_FILE.read_text().splitlines()[-200:]
        atomic_write_json(OUTPUT_DIR / "history.json", [json.loads(l) for l in lines][::-1])

    def watch_control(self):
        ctl = read_control()
        keys = ("interval_minutes", "window_start", "window_end", "market_hours_only")
        if any(ctl.get(k) != self.ctl.get(k) for k in keys):
            trig = make_trigger(ctl)
            self.sched.reschedule_job("refresh", trigger=trig)
            upcoming = ", ".join(s.strftime("%a %-I:%M %p") for s in upcoming_runs(3, ctl))
            rlog.info("CONTROL rescheduled %s next: %s", trig, upcoming)
        if ctl["paused"] != self.ctl["paused"]:
            rlog.info("CONTROL %s", "PAUSED" if ctl["paused"] else "RESUMED")
        if ctl.get("run_now"):
            ctl = update_control(run_now=False)
            rlog.info("CONTROL run_now requested")
            threading.Thread(target=self.refresh, args=("manual",), daemon=True).start()
        self.ctl = ctl

    def status(self):
        job = self.sched.get_job("refresh")
        ctl = read_control()
        nxt = job.next_run_time.isoformat() if job and job.next_run_time else None
        upcoming = [s.isoformat() for s in upcoming_runs(3, ctl)]
        return dict(ctl, running=self.running, market_open=market_open(ctl=ctl),
                    next_run=nxt, upcoming_runs=upcoming, last=self.last, now=now_et().isoformat())

    def start(self, refresh_on_start=True, volume_cron="30 18 * * mon-fri"):
        setup_refresh_log()
        trig = make_trigger(self.ctl)
        self.sched.add_job(self.refresh, trig, id="refresh",
                           max_instances=1, coalesce=True, misfire_grace_time=600)
        self.sched.add_job(self.watch_control, "interval", seconds=5, id="control", max_instances=1,
                           coalesce=True, misfire_grace_time=30)
        m, h, _, _, dow = volume_cron.split()
        self.sched.add_job(self.volume, CronTrigger(minute=m, hour=h, day_of_week=dow, timezone=TZ),
                           id="volume", max_instances=1, coalesce=True,
                           misfire_grace_time=6 * 3600)  # still run if the machine slept through 18:30
        self.sched.start()
        upcoming = ", ".join(s.strftime("%a %b %-d %-I:%M %p %Z") for s in upcoming_runs(3, self.ctl))
        job = self.sched.get_job("refresh")
        nxt = job.next_run_time.strftime("%a %b %-d %-I:%M %p %Z") if job and job.next_run_time else "—"
        rlog.info("SCHEDULER start %s paused=%s volume_cron='%s' next=%s upcoming=[%s]",
                  trig, self.ctl["paused"], volume_cron, nxt, upcoming)
        if refresh_on_start:
            threading.Thread(target=self._startup, daemon=True).start()

    def _startup(self):
        if not (OUTPUT_DIR / "volume.json").exists() or \
                time.time() - (OUTPUT_DIR / "volume.json").stat().st_mtime > 20 * 3600:
            self.volume("startup")
        self.refresh("startup")

#!/usr/bin/env python3
"""Self-chaining helper for the refresh workflow (stdlib only).

GitHub's `schedule` trigger is unreliable (observed: one run every ~2 hours instead of every 15 min), and a
workflow started with the built-in GITHUB_TOKEN may still start another run via workflow_dispatch. So each run
ends by sleeping until the next :00/:15/:30/:45 Eastern slot and dispatching the workflow again, for as long as
the slot is inside Mon-Fri 08:30-17:30 America/New_York.

Prints `chain=true|false` and `sleep_seconds=N` (also written to $GITHUB_OUTPUT). Always exits 0.
Env: WINDOW_START (08:30), WINDOW_END (17:30), PRESTART_MIN (45: how far before the window a run may wait for it),
     NOW_ISO (testing only).
"""
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def mins(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def plan(now, start="08:30", end="17:30", prestart=45):
    """Return (chain, sleep_seconds, target) for `now` (aware, ET)."""
    if now.weekday() >= 5:
        return False, 0, None
    s, e = mins(start), mins(end)
    cur = now.hour * 60 + now.minute + now.second / 60
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if cur < s:
        if s - cur > prestart:
            return False, 0, None
        target = day0 + timedelta(minutes=s)
    else:
        nxt = (int(cur) // 15 + 1) * 15            # next quarter hour strictly after now
        if nxt > e:
            return False, 0, None
        target = day0 + timedelta(minutes=nxt)
    return True, max(0, int((target - now).total_seconds())) + 5, target


if __name__ == "__main__":
    iso = os.environ.get("NOW_ISO")
    now = datetime.fromisoformat(iso).astimezone(ET) if iso else datetime.now(ET)
    chain, secs, target = plan(now, os.environ.get("WINDOW_START", "08:30"), os.environ.get("WINDOW_END", "17:30"),
                               int(os.environ.get("PRESTART_MIN", "45")))
    print(f"now={now:%a %Y-%m-%d %H:%M:%S %Z} chain={str(chain).lower()} sleep_seconds={secs} "
          f"target={target:%H:%M} " if target else f"now={now:%a %Y-%m-%d %H:%M:%S %Z} chain=false")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"chain={str(chain).lower()}\nsleep_seconds={secs}\n")

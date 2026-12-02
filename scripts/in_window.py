#!/usr/bin/env python3
"""ET window guard for GitHub Actions (stdlib only).

The workflow's cron fires every 15 min across 12:00-22:59 UTC (covers both EST and EDT).
This script lets only runs inside Mon-Fri 08:30-17:30 America/New_York through
(+10 min grace at the end because GitHub delays scheduled runs).
Manual runs (workflow_dispatch) bypass the guard.

Prints go=true|false and writes it to $GITHUB_OUTPUT. Always exits 0.
Env: EVENT_NAME (github.event_name), WINDOW_START, WINDOW_END, GRACE_MIN (optional).
"""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

now = datetime.now(ZoneInfo("America/New_York"))
event = os.environ.get("EVENT_NAME", "")


def mins(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


start = mins(os.environ.get("WINDOW_START", "08:30"))
end = mins(os.environ.get("WINDOW_END", "17:30")) + int(os.environ.get("GRACE_MIN", "10"))
cur = now.hour * 60 + now.minute
inside = now.weekday() < 5 and start <= cur <= end
go = event != "schedule" or inside
print(f"now={now:%a %Y-%m-%d %H:%M %Z} event={event or 'local'} inside_window={inside} -> go={str(go).lower()}")
out = os.environ.get("GITHUB_OUTPUT")
if out:
    with open(out, "a") as f:
        f.write(f"go={str(go).lower()}\n")
        f.write(f"et_hhmm={now:%H%M}\n")

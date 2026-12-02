"""Tests for scripts/next_slot.py (self-chaining schedule)."""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from next_slot import plan

ET = ZoneInfo("America/New_York")
at = lambda s: datetime.fromisoformat(s).replace(tzinfo=ET)


def test_midday_waits_for_next_quarter():
    c, secs, t = plan(at("2026-12-02T12:17:00"))
    assert c and t.strftime("%H:%M") == "12:30" and 780 <= secs <= 790


def test_last_slot_included_then_stops():
    assert plan(at("2026-12-02T17:16:00"))[2].strftime("%H:%M") == "17:30"
    assert plan(at("2026-12-02T17:31:00"))[0] is False


def test_prestart_waits_for_open_only_when_close():
    assert plan(at("2026-12-02T08:00:00"))[2].strftime("%H:%M") == "08:30"
    assert plan(at("2026-12-02T07:00:00"))[0] is False


def test_weekend_never_chains():
    assert plan(at("2026-12-05T10:00:00"))[0] is False


def test_exactly_on_slot_goes_to_the_next_one():
    assert plan(at("2026-12-02T12:30:00"))[2].strftime("%H:%M") == "12:45"


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
    print("ALL PASS")

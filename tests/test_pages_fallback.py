"""Unit tests for the GitHub Pages dispatch fallback (no network)."""
from datetime import datetime, timezone, timedelta
from screener.pages_fallback import decide, STALE_SECONDS

NOW = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)  # 12:00 ET


def run(age_min, status="completed", event="schedule", i=1):
    t = NOW - timedelta(minutes=age_min)
    return {"databaseId": i, "status": status, "event": event,
            "createdAt": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "conclusion": "success"}


def test_dispatch_when_empty():
    assert decide([], NOW)[0] == "dispatch"


def test_skip_in_progress():
    a, m = decide([run(20, status="in_progress")], NOW)
    assert a == "skip" and "in_progress" in m


def test_skip_queued():
    a, m = decide([run(15, status="queued", event="workflow_dispatch"), run(30)], NOW)
    assert a == "skip" and "queued" in m


def test_skip_recent_any_event():
    a, m = decide([run(11, event="workflow_dispatch")], NOW)
    assert a == "skip" and "11.0 min ago" in m


def test_dispatch_when_stale():
    a, m = decide([run(12.1, event="schedule", i=99)], NOW)
    assert a == "dispatch" and "99" in m and "schedule" in m


def test_threshold_is_12_minutes():
    assert decide([run(STALE_SECONDS / 60 - 0.01)], NOW)[0] == "skip"
    assert decide([run(STALE_SECONDS / 60 + 0.01)], NOW)[0] == "dispatch"


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
    print("ALL PASS")

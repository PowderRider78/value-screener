"""Fallback: if GitHub's scheduled refresh has not started, dispatch it from the box scheduler.

GitHub cron is not reliable (delays, sometimes dropped runs, especially on a new repo). After each
in-window local refresh, we look at `gh run list` for `.github/workflows/refresh.yml`. If no run of
any event was created in the last STALE_SECONDS (12 minutes) and none is queued or in progress, we
call `gh workflow run refresh.yml`. The workflow's concurrency group (`pages`, cancel-in-progress:
false) keeps a dispatch from overlapping a run that starts a moment later.

Decisions are logged on the refresh logger as "PAGES skip: ..." or "PAGES dispatch: ...".
Set PAGES_FALLBACK=0 to disable. Requires `gh` authenticated for the repo (already set up on the box).
"""
import json, logging, os, shutil, subprocess
from datetime import datetime, timezone, timedelta

log = logging.getLogger("screener.refresh")

WORKFLOW = "refresh.yml"
STALE_SECONDS = 12 * 60
BUSY = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
DEFAULT_REPO = "PowderRider78/value-screener"


def repo_slug():
    return os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO


def _parse_ts(s):
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def decide(runs, now=None, stale_seconds=STALE_SECONDS):
    """Return (action, message) where action is 'dispatch' or 'skip'. `runs` is gh run list JSON."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    runs = list(runs or [])
    busy = [r for r in runs if (r.get("status") or "") in BUSY]
    if busy:
        r = busy[0]
        return "skip", (f"run {r.get('databaseId')} {r.get('status')} "
                        f"(event={r.get('event')}, created {_ago(r, now)})")
    if not runs:
        return "dispatch", "no runs found"
    latest = max(runs, key=lambda r: _parse_ts(r.get("createdAt")) or datetime.min.replace(tzinfo=timezone.utc))
    created = _parse_ts(latest.get("createdAt"))
    age = (now - created).total_seconds() if created else 1e9
    if age <= stale_seconds:
        return "skip", (f"last run {latest.get('databaseId')} created {age / 60:.1f} min ago "
                        f"(event={latest.get('event')}, status={latest.get('status')})")
    when = created.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") if created else "unknown"
    return "dispatch", (f"no run in last {stale_seconds // 60} min "
                        f"(last was {latest.get('databaseId')} at {when}, event={latest.get('event')})")


def _ago(r, now):
    t = _parse_ts(r.get("createdAt"))
    return f"{(now - t).total_seconds() / 60:.1f} min ago" if t else "unknown time"


def list_runs(repo=None, limit=10, timeout=30):
    repo = repo or repo_slug()
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh not on PATH")
    raw = subprocess.check_output(
        [gh, "run", "list", "-R", repo, "--workflow", WORKFLOW, "--limit", str(limit),
         "--json", "databaseId,status,conclusion,event,createdAt,updatedAt,displayTitle"],
        text=True, timeout=timeout, stderr=subprocess.STDOUT)
    return json.loads(raw)


def dispatch(repo=None, timeout=30):
    repo = repo or repo_slug()
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh not on PATH")
    subprocess.check_output([gh, "workflow", "run", WORKFLOW, "-R", repo],
                            text=True, timeout=timeout, stderr=subprocess.STDOUT)


def maybe_dispatch(repo=None, stale_seconds=STALE_SECONDS, now=None):
    """Inspect recent workflow runs and dispatch one if the live site looks stale. Never raises."""
    if os.environ.get("PAGES_FALLBACK", "1") in ("0", "false", "no"):
        log.info("PAGES skip: disabled (PAGES_FALLBACK=%s)", os.environ.get("PAGES_FALLBACK"))
        return "skip"
    try:
        runs = list_runs(repo)
        action, reason = decide(runs, now=now, stale_seconds=stale_seconds)
        if action == "skip":
            log.info("PAGES skip: %s", reason)
            return "skip"
        log.info("PAGES dispatch: %s", reason)
        dispatch(repo)
        log.info("PAGES dispatch accepted by GitHub")
        return "dispatch"
    except subprocess.CalledProcessError as e:
        log.warning("PAGES error: gh exited %s: %s", e.returncode, (e.output or "")[-400:])
        return "error"
    except Exception as e:
        log.warning("PAGES error: %s", e)
        return "error"

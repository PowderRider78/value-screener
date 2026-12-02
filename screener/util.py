import json, os, tempfile, threading, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from .config import TZ

ET = ZoneInfo(TZ)


def now_et():
    return datetime.now(ET)


def atomic_write(path, data, mode="w"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def sanitize(o):
    """Replace NaN/inf with None so output is strict JSON."""
    if isinstance(o, float):
        return o if o == o and abs(o) != float("inf") else None
    if isinstance(o, dict):
        return {k: sanitize(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [sanitize(v) for v in o]
    return o


def dumps(obj, **kw):
    return json.dumps(sanitize(obj), default=str, allow_nan=False, **kw)


def atomic_write_json(path, obj):
    atomic_write(path, dumps(obj, indent=2))


class RateLimiter:
    """Simple thread-safe minimum-interval limiter."""
    def __init__(self, per_second):
        self.interval = 1.0 / per_second if per_second > 0 else 0
        self.lock = threading.Lock()
        self.next_t = 0.0

    def wait(self):
        with self.lock:
            t = time.monotonic()
            if t < self.next_t:
                time.sleep(self.next_t - t)
                t = self.next_t
            self.next_t = t + self.interval

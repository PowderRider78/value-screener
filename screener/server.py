"""Tiny stdlib web server: serves output/ (the PWA) + a local control API.

  GET  /api/status                 -> scheduler/control state
  POST /api/pause | /api/resume    -> pause / resume
  POST /api/interval?minutes=N     -> change interval
  POST /api/window?start=HH:MM&end=HH:MM -> change weekday window
  POST /api/market_hours?only=0|1  -> toggle market-hours-only
  POST /api/refresh                -> run a refresh now
POST endpoints require the control token (header X-Control-Token), stored in state/control_token
or set via SCREENER_CONTROL_TOKEN. GET /api/status is read-only and public.
Binds 127.0.0.1 by default; use --host 0.0.0.0 only on a trusted network.
"""
import hmac, json, logging, os, secrets, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from .config import OUTPUT_DIR, STATE_DIR
from .scheduler import read_control, update_control

log = logging.getLogger("screener")
TOKEN_FILE = STATE_DIR / "control_token"


def control_token():
    """Token required for POST /api/* (env SCREENER_CONTROL_TOKEN or state/control_token, auto-generated)."""
    t = os.environ.get("SCREENER_CONTROL_TOKEN")
    if t:
        return t
    if not TOKEN_FILE.exists():
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(secrets.token_urlsafe(24))
        os.chmod(TOKEN_FILE, 0o600)
    return TOKEN_FILE.read_text().strip()


class Handler(SimpleHTTPRequestHandler):
    runner = None
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".webmanifest": "application/manifest+json", ".js": "text/javascript",
                      ".json": "application/json"}

    def log_message(self, fmt, *args):
        log.debug("http: " + fmt, *args)

    def end_headers(self):
        p = urlparse(self.path).path
        if p.endswith(("sw.js", ".json", ".html", "/")) or p.startswith("/api"):
            self.send_header("Cache-Control", "no-cache")
        if p.endswith("sw.js"):
            self.send_header("Service-Worker-Allowed", "/")
        super().end_headers()

    def _json(self, obj, code=200):
        b = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/status":
            return self._json(self.runner.status() if self.runner else dict(read_control(), scheduler=False))
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        sent = self.headers.get("X-Control-Token") or q.get("token", [""])[0]
        if not hmac.compare_digest(sent.encode(), control_token().encode()):
            return self._json({"error": "control token required (X-Control-Token header)"}, 401)
        if u.path == "/api/pause":
            c = update_control(paused=True)
        elif u.path == "/api/resume":
            c = update_control(paused=False)
        elif u.path == "/api/interval":
            try:
                mins = float(q["minutes"][0])
                assert 0.25 <= mins <= 1440
            except Exception:
                return self._json({"error": "minutes must be 0.25..1440"}, 400)
            c = update_control(interval_minutes=mins)
        elif u.path == "/api/window":
            from .config import parse_hhmm
            kw = {}
            try:
                if "start" in q:
                    parse_hhmm(q["start"][0]); kw["window_start"] = q["start"][0]
                if "end" in q:
                    parse_hhmm(q["end"][0]); kw["window_end"] = q["end"][0]
                if not kw:
                    raise ValueError("need start or end")
            except Exception as e:
                return self._json({"error": f"window: {e}"}, 400)
            c = update_control(**kw)
        elif u.path == "/api/market_hours":
            c = update_control(market_hours_only=q.get("only", ["1"])[0] in ("1", "true"))
        elif u.path == "/api/refresh":
            c = update_control(run_now=True)
        else:
            return self._json({"error": "not found"}, 404)
        return self._json({"ok": True, "control": c})


def serve(host="127.0.0.1", port=8765, runner=None, block=True):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Handler.runner = runner
    control_token()
    httpd = ThreadingHTTPServer((host, port), partial(Handler, directory=str(OUTPUT_DIR)))
    log.info("serving %s at http://%s:%d/", OUTPUT_DIR, host, port)
    if block:
        httpd.serve_forever()
    else:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd

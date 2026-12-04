"""Universe loading: S&P 500 from Wikipedia (cached), a CSV file, or a ticker list."""
import io, json, re, time, logging
from pathlib import Path
import pandas as pd
import requests
from .config import CACHE_DIR, SECTOR_MAP, UNIVERSE_TTL_HOURS

log = logging.getLogger("screener")
WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
UA = {"User-Agent": "value-screener/1.0 (personal research tool)"}


def _sp500():
    cache = CACHE_DIR / "universe_sp500.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < UNIVERSE_TTL_HOURS * 3600:
        return json.loads(cache.read_text())
    html = requests.get(WIKI_URL, headers=UA, timeout=30).text
    df = pd.read_html(io.StringIO(html))[0]
    rows = [{"ticker": str(r["Symbol"]).replace(".", "-"),   # Yahoo uses BRK-B
             "name": r["Security"],
             "sector": SECTOR_MAP.get(r["GICS Sector"], r["GICS Sector"]),
             "sub_industry": r["GICS Sub-Industry"]} for _, r in df.iterrows()]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(rows))
    return rows


def load_universe(spec="sp500"):
    """spec: 'sp500' | path to CSV with ticker,sector[,name] | 'AAPL:Technology,XOM:Energy,...'"""
    if spec in (None, "", "sp500"):
        return _sp500()
    p = Path(spec)
    if p.exists():
        df = pd.read_csv(p)
        df.columns = [c.lower() for c in df.columns]
        return [{"ticker": r["ticker"].upper().replace(".", "-"),
                 "name": r.get("name", r["ticker"]),
                 "sector": SECTOR_MAP.get(r["sector"], r["sector"]),
                 "sub_industry": r.get("sub_industry", "")} for _, r in df.iterrows()]
    out = []
    for part in spec.split(","):
        if ":" in part:
            t, s = part.split(":", 1)
            out.append({"ticker": t.strip().upper(), "name": t.strip().upper(),
                        "sector": SECTOR_MAP.get(s.strip(), s.strip()), "sub_industry": ""})
        else:
            # look the ticker up in the S&P list to get its sector
            sp = {r["ticker"]: r for r in _sp500()}
            t = part.strip().upper().replace(".", "-")
            if t in sp:
                out.append(sp[t])
            else:
                log.warning("Ticker %s not in S&P 500 list and no sector given; skipped", t)
    return out


_CLASS_RE = re.compile(r"\s*\((class|series)\s*[A-Z0-9]+\)\s*$", re.I)


def dedupe_share_classes(rows):
    """One row per company: GOOGL/GOOG, FOXA/FOX and NWSA/NWS are the same business, so only the first listed
    share class is kept (otherwise one company could take two top-5 slots and count twice in sector stats).
    Returns (kept_rows, dropped) where dropped = [(ticker, kept_ticker)]."""
    seen, kept, dropped = {}, [], []
    for r in rows:
        name = _CLASS_RE.sub("", str(r.get("name", ""))).strip().lower()
        if name and name != str(r.get("name", "")).strip().lower():     # only names that carried a "(Class X)" suffix
            key = (r["sector"], name)
            if key in seen:
                dropped.append((r["ticker"], seen[key]))
                continue
            seen[key] = r["ticker"]
        kept.append(r)
    return kept, dropped

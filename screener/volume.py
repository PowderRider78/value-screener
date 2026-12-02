"""Sector volume + institutional/retail ESTIMATE for the intro overlay.

Sources (all free, no key):
  * Consolidated daily share volume + close per constituent: Yahoo (yf.download, batched)
  * SPDR sector ETF volume (XLK...XLRE): Yahoo, cross-check only
  * FINRA Reg SHO daily short-sale volume files (cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt):
    'TotalVolume' = off-exchange volume reported to FINRA TRFs/ADF/ORF that day (published ~6 PM ET same day)
  * FINRA OTC Transparency weekly summary (api.finra.org otcMarket/weeklySummary, public):
    per-symbol ATS vs non-ATS ("OTC") off-exchange shares. Tier 1 NMS is published with ~2-3 week lag.

ESTIMATE (not reported data):
  retail_est(sym, day)        = FINRA off-exchange volume(day) x nonATS share of off-exchange (latest FINRA week)
  institutional_est(sym, day) = consolidated volume(day) - retail_est(sym, day)
Non-ATS off-exchange volume is where retail wholesaler (internalised) flow concentrates, but it also
contains institutional single-dealer / block principal trades, so retail_est is best read as an upper bound.
"""
import io, json, logging, time
from datetime import date, datetime, timedelta
import pandas as pd
import requests
import yfinance as yf
from .config import CACHE_DIR, OUTPUT_DIR, SECTORS
from .universe import load_universe
from . import flow as flowmod
from .util import atomic_write, atomic_write_json, now_et

log = logging.getLogger("screener")
SECTOR_ETFS = {"Technology": "XLK", "Healthcare": "XLV", "Financials": "XLF", "Energy": "XLE",
               "Consumer Discretionary": "XLY", "Consumer Staples": "XLP", "Industrials": "XLI",
               "Materials": "XLB", "Communication Services": "XLC", "Utilities": "XLU", "Real Estate": "XLRE"}
FINRA_DAILY = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d}.txt"
FINRA_API = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"
VCACHE = CACHE_DIR / "volume"
UA = {"User-Agent": "value-screener/1.0 (personal research tool)"}


def _download_daily(tickers, period="3mo"):
    vols, closes = [], []
    for i in range(0, len(tickers), 100):
        part = tickers[i:i + 100]
        for attempt in range(3):
            try:
                df = yf.download(part, period=period, interval="1d", progress=False, auto_adjust=False,
                                 threads=True, group_by="column")
                v, c = df["Volume"], df["Close"]
                if isinstance(v, pd.Series):
                    v, c = v.to_frame(part[0]), c.to_frame(part[0])
                vols.append(v); closes.append(c)
                break
            except Exception as e:
                log.warning("volume batch failed (%s), retry %d", e, attempt + 1)
                time.sleep(2 ** attempt + 1)
        time.sleep(1.0)
    V = pd.concat(vols, axis=1) if vols else pd.DataFrame()
    C = pd.concat(closes, axis=1) if closes else pd.DataFrame()
    V.index = pd.to_datetime(V.index).date
    C.index = pd.to_datetime(C.index).date
    return V, C


def _finra_daily(d):
    """Off-exchange (FINRA-reported) volume per symbol for one day, or None if unavailable."""
    p = VCACHE / f"finra_{d:%Y%m%d}.json"
    if p.exists():
        return json.loads(p.read_text())
    try:
        r = requests.get(FINRA_DAILY.format(d=f"{d:%Y%m%d}"), headers=UA, timeout=30)
        if r.status_code != 200 or "|" not in r.text[:200]:
            return None
        df = pd.read_csv(io.StringIO(r.text), sep="|")
        df = df[pd.to_numeric(df["Date"], errors="coerce").notna()]
        out = {str(s).replace(".", "-"): float(v) for s, v in zip(df["Symbol"], df["TotalVolume"])}
        atomic_write_json(p, out)
        return out
    except Exception as e:
        log.warning("FINRA daily %s unavailable: %s", d, e)
        return None


def _finra_weekly_split(today):
    """Latest FINRA week with Tier-1 ATS and OTC(non-ATS) per-symbol data -> (week, {sym: nonats_share})."""
    monday = today - timedelta(days=today.weekday())
    for k in range(1, 9):
        wk = monday - timedelta(weeks=k)
        p = VCACHE / f"finra_week_{wk}.json"
        if p.exists():
            return str(wk), json.loads(p.read_text())
        tot = {"ATS_W_SMBL": {}, "OTC_W_SMBL": {}}
        ok = True
        for code in tot:
            offset = 0
            while True:
                body = {"limit": 5000, "offset": offset, "compareFilters": [
                    {"compareType": "equal", "fieldName": "weekStartDate", "fieldValue": str(wk)},
                    {"compareType": "equal", "fieldName": "tierIdentifier", "fieldValue": "T1"},
                    {"compareType": "equal", "fieldName": "summaryTypeCode", "fieldValue": code}]}
                try:
                    r = requests.post(FINRA_API, json=body, headers={**UA, "Accept": "application/json"}, timeout=60)
                    rows = r.json() if r.status_code == 200 and r.text.strip() else []
                except Exception as e:
                    log.warning("FINRA weekly %s %s failed: %s", wk, code, e)
                    rows, ok = [], False
                for row in rows:
                    s = str(row["issueSymbolIdentifier"]).replace(".", "-").replace(" ", "-")
                    tot[code][s] = tot[code].get(s, 0) + float(row["totalWeeklyShareQuantity"] or 0)
                if len(rows) < 5000:
                    break
                offset += 5000
                time.sleep(0.5)
        if ok and tot["ATS_W_SMBL"] and tot["OTC_W_SMBL"]:
            split = {}
            for s in set(tot["ATS_W_SMBL"]) | set(tot["OTC_W_SMBL"]):
                a, o = tot["ATS_W_SMBL"].get(s, 0), tot["OTC_W_SMBL"].get(s, 0)
                if a + o > 0:
                    split[s] = o / (a + o)
            atomic_write_json(p, split)
            return str(wk), split
    return None, {}


def _flow_row(fr, DV, cols, d, dollars_total):
    """Buy/sell/net $ estimate for the given columns on day d from per-ticker buy fractions (tick rule + CLV cross-check)."""
    empty = dict(buy_dollars_est=None, sell_dollars_est=None, net_dollars_est=None, buy_pct_est=None,
                 net_dollars_clv_est=None, flow_covered_pct=None)
    if not fr:
        return empty
    buy = tot = clv_buy = 0.0
    for t in cols:
        f = fr.get(t)
        if f is None or t not in DV.columns:
            continue
        dv = DV.at[d, t]
        if pd.isna(dv) or dv <= 0:
            continue
        buy += dv * f[0]; clv_buy += dv * f[1]; tot += dv
    if tot <= 0:
        return empty
    return dict(buy_dollars_est=buy, sell_dollars_est=tot - buy, net_dollars_est=2 * buy - tot,
                buy_pct_est=round(buy / tot * 100, 1), net_dollars_clv_est=2 * clv_buy - tot,
                flow_covered_pct=round(tot / dollars_total * 100, 1) if dollars_total else None)


def _flow_total(daily):
    ds = [r for r in daily if r.get("buy_dollars_est") is not None]
    if not ds:
        return dict(buy_dollars_5d_est=None, sell_dollars_5d_est=None, net_dollars_5d_est=None, buy_pct_5d_est=None,
                    net_dollars_5d_clv_est=None, flow_covered_pct=None)
    b = sum(r["buy_dollars_est"] for r in ds); sl = sum(r["sell_dollars_est"] for r in ds)
    cov = [r["flow_covered_pct"] for r in ds if r.get("flow_covered_pct") is not None]
    return dict(buy_dollars_5d_est=b, sell_dollars_5d_est=sl, net_dollars_5d_est=b - sl,
                buy_pct_5d_est=round(b / (b + sl) * 100, 1),
                net_dollars_5d_clv_est=sum(r["net_dollars_clv_est"] for r in ds),
                flow_covered_pct=round(sum(cov) / len(cov), 1) if cov else None)


def build_volume(universe_spec="sp500", days=5, out=OUTPUT_DIR):
    t0 = time.time()
    uni = load_universe(universe_spec)
    sec_of = {u["ticker"]: u["sector"] for u in uni}
    tickers = list(sec_of) + list(SECTOR_ETFS.values())
    V, C = _download_daily(tickers)
    if V.empty:
        raise RuntimeError("no volume data from Yahoo")
    # Keep complete trading days only: drop today's bar while market is still open
    now = now_et()
    if V.index[-1] == now.date() and (now.hour, now.minute) < (16, 15):
        V, C = V.iloc[:-1], C.iloc[:-1]
    DV = V * C
    all_days = list(V.index)
    last5, prev5, prev20 = all_days[-days:], all_days[-2 * days:-days], all_days[-days - 20:-days]

    wk, nonats = _finra_weekly_split(now.date())
    finra = {d: _finra_daily(d) for d in last5}
    try:
        FR = flowmod.flow_fractions(list(V.columns), last5)
    except Exception as e:          # buy/sell is an add-on: never break the volume job
        log.warning("buy/sell flow estimate failed: %s", e)
        FR = {}

    sectors = []
    for s in SECTORS:
        cols = [t for t in sec_of if sec_of[t] == s and t in V.columns]
        if not cols:
            continue
        sv, sdv = V[cols].sum(axis=1, min_count=1), DV[cols].sum(axis=1, min_count=1)
        daily = []
        for d in last5:
            row = {"date": str(d), "shares": float(sv.get(d, float("nan"))), "dollars": float(sdv.get(d, float("nan")))}
            fd = finra.get(d)
            if fd and nonats:
                off = ret = ret_d = cons_cov = 0.0
                for t in cols:
                    cv = V.at[d, t]
                    if pd.isna(cv) or t not in fd or t not in nonats:
                        continue
                    r_sh = min(fd[t] * nonats[t], cv)
                    ret += r_sh; off += fd[t]; cons_cov += cv
                    px = C.at[d, t]
                    ret_d += r_sh * (px if not pd.isna(px) else 0)
                row["offexchange_shares"] = off
                row["retail_pct_est"] = round(ret / cons_cov * 100, 1) if cons_cov else None
                row["retail_shares_est"] = ret
                row["institutional_shares_est"] = row["shares"] - ret
                row["retail_dollars_est"] = ret_d
                row["institutional_dollars_est"] = row["dollars"] - ret_d
                row["offexchange_pct"] = round(off / cons_cov * 100, 1) if cons_cov else None
            else:
                row.update(retail_pct_est=None, retail_shares_est=None, institutional_shares_est=None,
                           retail_dollars_est=None, institutional_dollars_est=None, offexchange_pct=None)
            row.update(_flow_row(FR.get(d), DV, cols, d, row["dollars"]))
            daily.append(row)
        tot5 = sum(r["shares"] for r in daily)
        dtot5 = sum(r["dollars"] for r in daily)
        p5 = float(sv.loc[prev5].sum()) if prev5 else None
        avg20 = float(sv.loc[prev20].mean()) if prev20 else None
        rets = [r["retail_shares_est"] for r in daily if r["retail_shares_est"] is not None]
        etf = SECTOR_ETFS[s]
        etf_v = V[etf] if etf in V.columns else None
        fl = _flow_total(daily)
        etf_daily = [_flow_row(FR.get(d), DV, [etf], d, float(DV.at[d, etf]) if etf in DV.columns and not pd.isna(DV.at[d, etf]) else 0.0) for d in last5]
        efl = _flow_total(etf_daily)
        sectors.append({
            "sector": s, "constituents": len(cols), "daily": daily,
            "shares_5d": tot5, "dollars_5d": dtot5,
            "chg_vs_prior5_pct": round((tot5 / p5 - 1) * 100, 1) if p5 else None,
            "chg_vs_20d_avg_pct": round((tot5 / days / avg20 - 1) * 100, 1) if avg20 else None,
            "retail_pct_5d_est": round(sum(rets) / sum(r["shares"] for r in daily if r["retail_shares_est"] is not None) * 100, 1) if rets else None,
            **fl,
            "etf_buy_pct_5d_est": efl["buy_pct_5d_est"], "etf_net_dollars_5d_est": efl["net_dollars_5d_est"],
            "etf": etf,
            "etf_shares_5d": float(etf_v.loc[last5].sum()) if etf_v is not None else None,
            "etf_chg_vs_prior5_pct": round((float(etf_v.loc[last5].sum()) / float(etf_v.loc[prev5].sum()) - 1) * 100, 1)
                if etf_v is not None and prev5 and float(etf_v.loc[prev5].sum()) else None,
        })
    by_dollars = max(sectors, key=lambda x: x["dollars_5d"])
    by_shares = max(sectors, key=lambda x: x["shares_5d"])
    payload = {
        "generated_at": now.isoformat(), "days": [str(d) for d in last5],
        "largest_by_dollars": by_dollars["sector"], "largest_by_shares": by_shares["sector"],
        "finra_week": wk, "finra_days_available": [str(d) for d, v in finra.items() if v],
        "universe": universe_spec, "run_seconds": round(time.time() - t0, 1), "sectors": sectors,
        "flow_method": flowmod.METHOD, "flow_days_available": [str(d) for d in last5 if FR.get(d)],
        "flow_net_total_5d_est": sum(x["net_dollars_5d_est"] or 0 for x in sectors),
        "method": ("Institutional vs retail is an ESTIMATE. Retail = FINRA off-exchange (TRF) daily volume x the "
                   "non-ATS share of off-exchange volume from the latest FINRA OTC Transparency week (Tier 1, ~2-3 "
                   "week lag). Institutional = consolidated volume - retail estimate. Non-ATS volume also includes "
                   "institutional single-dealer/block trades, so retail is an upper-bound proxy."),
    }
    atomic_write_json(out / "volume.json", payload)
    log.info("volume refresh done in %.1fs (FINRA week %s, FINRA days %s)", payload["run_seconds"], wk,
             payload["finra_days_available"])
    return payload

"""CSV / JSON / console / HTML outputs, plus PWA assets."""
import json, logging, math, shutil
from datetime import datetime
from pathlib import Path
from .config import OUTPUT_DIR, METRICS, SECTORS, SECTOR_EXCLUDED, SECTOR_EXCLUDED_WHY
from .stats import STATS_NOTE, sector_stats
from .util import atomic_write, atomic_write_json, dumps

log = logging.getLogger("screener")
WEB_DIR = Path(__file__).resolve().parent / "web"
COLS = ["sector", "sector_rank", "ticker", "name", "price", "composite", "coverage", "trailing_pe",
        "forward_pe", "price_to_book", "price_to_sales", "peg", "dividend_yield", "fcf_yield",
        "analyst_target", "target_basis", "num_analysts", "num_targets", "flags", "fund_age_h", "upside_pct", "upside_flag", "recommendation", "market_cap_b",
        "sub_industry", "data_source"]
ROUND = {"trailing_pe": 2, "forward_pe": 2, "price_to_book": 2, "price_to_sales": 2, "peg": 2,
         "dividend_yield": 2, "fcf_yield": 2, "upside_pct": 1, "analyst_target": 2}


def _clean(v):
    if v is None:
        return None
    try:
        if isinstance(v, float) and math.isnan(v):
            return None
    except TypeError:
        pass
    if hasattr(v, "item"):
        v = v.item()
    if v is not None and str(v) == "<NA>":
        return None
    return v


def _records(df):
    recs = []
    for _, r in df.iterrows():
        d = {}
        for c in COLS + [f"pct_{m}" for m in METRICS]:
            if c in df.columns:
                v = _clean(r[c])
                if isinstance(v, float) and c in ROUND:
                    v = round(v, ROUND[c])
                d[c] = v
        recs.append(d)
    return recs


def ensure_pwa_assets(out=OUTPUT_DIR):
    out.mkdir(parents=True, exist_ok=True)
    for name in ["index.html", "sw.js", "manifest.webmanifest"]:
        src, dst = WEB_DIR / name, out / name
        if not dst.exists() or src.read_bytes() != dst.read_bytes():
            atomic_write(dst, src.read_bytes(), "wb")
    icons = out / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    for src in (WEB_DIR / "icons").glob("*.png"):
        dst = icons / src.name
        if not dst.exists() or src.read_bytes() != dst.read_bytes():
            atomic_write(dst, src.read_bytes(), "wb")


def console_table(df, top):
    lines = []
    for sector in SECTORS:
        g = df[(df["sector"] == sector) & df["composite"].notna()].head(top)
        if g.empty:
            continue
        lines.append(f"\n== {sector} ==")
        lines.append(f"{'#':>2} {'Ticker':<6} {'Company':<26} {'Price':>9} {'Score':>6} {'P/E':>7} {'FwdPE':>7} "
                     f"{'P/B':>6} {'P/S':>6} {'PEG':>6} {'Div%':>5} {'FCF%':>6} {'Target':>9} {'Upside':>7}")
        f = lambda v, w, p=2, suf="": (f"{v:.{p}f}{suf}".rjust(w) if v is not None and v == v else "N/A".rjust(w))
        for _, r in g.iterrows():
            lines.append(f"{int(r['sector_rank']):>2} {r['ticker']:<6} {str(r['name'])[:26]:<26} {f(r['price'],9)} "
                         f"{f(r['composite'],6,1)} {f(r['trailing_pe'],7,1)} {f(r['forward_pe'],7,1)} "
                         f"{f(r['price_to_book'],6,1)} {f(r['price_to_sales'],6,1)} {f(r['peg'],6,2)} "
                         f"{f(r['dividend_yield'],5,1)} {f(r['fcf_yield'],6,1)} {f(r['analyst_target'],9)} "
                         f"{f(r['upside_pct'],7,1,'%')}")
    return "\n".join(lines)


def write_outputs(df, meta, top=5, console=True, out=OUTPUT_DIR):
    ensure_pwa_assets(out)
    sectors = {}
    for sector in SECTORS:
        g = df[df["sector"] == sector] if len(df) else df
        if len(g):
            sectors[sector] = _records(g)
    payload = dict(meta, sectors=sectors, metrics=METRICS)
    payload["errors_count"] = len(meta.get("errors", {}))
    payload["sector_stats"] = sector_stats(df)
    payload["sector_stats_note"] = STATS_NOTE
    payload["sector_excluded"] = SECTOR_EXCLUDED
    payload["sector_excluded_why"] = SECTOR_EXCLUDED_WHY
    data = dumps(payload)

    # CSV (full ranked universe) + top-N CSV
    if len(df):
        cols = [c for c in COLS if c in df.columns]
        atomic_write(out / "rankings_all.csv", df[cols].to_csv(index=False, float_format="%.4g"))
        topdf = df[df["composite"].notna() & (df["sector_rank"] <= top)][cols]
        atomic_write(out / "rankings_top.csv", topdf.to_csv(index=False, float_format="%.4g"))
    atomic_write(out / "rankings.json", data)

    # Self-contained snapshot: same shell with the data inlined (works from file://)
    shell = (WEB_DIR / "index.html").read_text()
    inline = shell.replace("/*__INLINE_DATA__*/null", data.replace("</", "<\\/"))
    vol = out / "volume.json"
    if vol.exists():
        inline = inline.replace("/*__INLINE_VOLUME__*/null", vol.read_text().replace("</", "<\\/"))
    atomic_write(out / "dashboard.html", inline)

    if console and len(df):
        print(console_table(df, top))
    return {"dashboard": str(out / "dashboard.html"), "app": str(out / "index.html"),
            "json": str(out / "rankings.json"), "csv_all": str(out / "rankings_all.csv"),
            "csv_top": str(out / "rankings_top.csv")}

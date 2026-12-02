"""Build the static GitHub Pages site from output/ (works under any sub-path, e.g. /value-screener/).

All URLs in the shell, manifest and service worker are relative, so the same files work at
https://<user>.github.io/<repo>/ . The only change vs. the box build is STATIC_SITE=true, which
hides the control API UI (pause / interval / run-now) because Pages has no backend.
"""
import re, shutil
from pathlib import Path
from .config import OUTPUT_DIR

FILES = ["index.html", "sw.js", "manifest.webmanifest", "rankings.json", "volume.json", "dashboard.html",
         "rankings_top.csv", "rankings_all.csv"]


def build_site(out=OUTPUT_DIR, dest="site"):
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    missing = [f for f in ["index.html", "sw.js", "manifest.webmanifest", "rankings.json"] if not (out / f).exists()]
    if missing:
        raise SystemExit(f"cannot build site, missing in {out}: {missing}")
    for f in FILES:
        if (out / f).exists():
            shutil.copy2(out / f, dest / f)
    shutil.copytree(out / "icons", dest / "icons")
    idx = (dest / "index.html").read_text()
    assert "/*__STATIC_SITE__*/false" in idx or "STATIC_SITE = true" in idx, "STATIC_SITE placeholder missing"
    (dest / "index.html").write_text(idx.replace("/*__STATIC_SITE__*/false", "true"))
    (dest / ".nojekyll").write_text("")
    # sub-path safety: no root-absolute URLs in the shell, manifest or service worker
    bad = []
    for f in ["index.html", "sw.js", "manifest.webmanifest"]:
        txt = (dest / f).read_text()
        for m in re.finditer(r"""(?:href|src|start_url|scope|id)\s*[=:]\s*["'](/[^/"'][^"']*)["']""", txt):
            bad.append((f, m.group(1)))
    if bad:
        raise SystemExit(f"root-absolute URLs would break under a sub-path: {bad}")
    return dest

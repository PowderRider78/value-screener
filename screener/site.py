"""Build the static GitHub Pages site from output/ (works under any sub-path, e.g. /value-screener/).

The site is PASSWORD-PROTECTED. What gets published:
  index.html       tiny login page (no data, no tickers); decrypts app.enc in the browser with WebCrypto
  app.enc          the dashboard HTML/JS, AES-256-GCM encrypted
  rankings.enc, volume.enc, sim.enc   the data, same key (the page decrypts them after unlock)
  sw.js, manifest.webmanifest, icons/   generic PWA shell (no data)
Plaintext rankings/volume JSON, the CSVs and the inline-data dashboard.html are NOT published.
All URLs are relative, so the same files work at https://<user>.github.io/<repo>/ .
The password comes from $DASHBOARD_PASSWORD (the Actions secret) or state/dashboard_password; with neither, the build
fails rather than publish unprotected data.
"""
import re, shutil
from pathlib import Path
from .config import OUTPUT_DIR
from . import vault

DATA_FILES = ["rankings.json", "volume.json", "sim.json"]          # published only as .enc
WEB_DIR = Path(__file__).resolve().parent / "web"
ALLOWED = {"index.html", "app.enc", "rankings.enc", "volume.enc", "sim.enc", "sw.js", "manifest.webmanifest", ".nojekyll"}


def build_site(out=OUTPUT_DIR, dest="site", password=None):
    dest = Path(dest)
    out = Path(out)
    missing = [f for f in ["index.html", "sw.js", "manifest.webmanifest", "rankings.json"] if not (out / f).exists()]
    if missing:
        raise SystemExit(f"cannot build site, missing in {out}: {missing}")
    key = vault.derive_key(password if password is not None else vault.load_password())
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    app = (out / "index.html").read_text()
    assert "/*__STATIC_SITE__*/false" in app and "/*__ENCRYPTED__*/false" in app, "build placeholders missing in index.html"
    app = app.replace("/*__STATIC_SITE__*/false", "true").replace("/*__ENCRYPTED__*/false", "true")
    (dest / "app.enc").write_bytes(vault.encrypt(key, app.encode("utf-8")))
    for f in DATA_FILES:
        if (out / f).exists():
            (dest / f.replace(".json", ".enc")).write_bytes(vault.encrypt(key, (out / f).read_bytes()))

    login = (WEB_DIR / "login.html").read_text()
    assert "/*__SALT__*/" in login and "/*__ITER__*/0" in login
    (dest / "index.html").write_text(login.replace("/*__SALT__*/", vault.SALT_HEX).replace("/*__ITER__*/0", str(vault.ITERATIONS)))
    for f in ["sw.js", "manifest.webmanifest"]:
        shutil.copy2(out / f, dest / f)
    shutil.copytree(out / "icons", dest / "icons")
    (dest / ".nojekyll").write_text("")

    # sub-path safety: no root-absolute URLs in the shell, manifest or service worker
    bad = []
    for f in ["index.html", "sw.js", "manifest.webmanifest"]:
        txt = (dest / f).read_text()
        for m in re.finditer(r"""(?:href|src|start_url|scope|id)\s*[=:]\s*["'](/[^/"'][^"']*)["']""", txt):
            bad.append((f, m.group(1)))
    if bad:
        raise SystemExit(f"root-absolute URLs would break under a sub-path: {bad}")
    verify_protected(dest)
    return dest


def verify_protected(dest):
    """Fail the build if anything published could leak data: only whitelisted files, and no plaintext markers."""
    dest = Path(dest)
    extra = sorted(str(p.relative_to(dest)) for p in dest.rglob("*")
                   if p.is_file() and p.relative_to(dest).parts[0] != "icons" and str(p.relative_to(dest)) not in ALLOWED)
    if extra:
        raise SystemExit(f"unexpected files in published site (possible plaintext): {extra}")
    markers = [b"composite", b'"ticker"', b"sector_rank", b"analyst_target", b"price_to_book", b"Sandisk", b"SNDK", b"initial_picks", b"open_lots", b"strategy_sha256", b"rules_text"]
    for p in dest.rglob("*"):
        if p.is_file() and p.suffix not in (".png", ".ico"):
            blob = p.read_bytes()
            hit = [m.decode() for m in markers if m in blob]
            if hit:
                raise SystemExit(f"plaintext marker(s) {hit} found in published file {p.relative_to(dest)}")

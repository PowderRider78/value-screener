"""Headless Chrome check of the password-protected build (uses a throwaway test password, never the real one).
Builds the site from output/, serves it, and checks: login page leaks nothing, wrong password rejected, right password
unlocks and data loads, 'remember me' skips the prompt on reload, offline works, Lock returns to the login page.
Usage: python tests/enc_site_check.py [--live]   (--live tests the real Pages URL with the real password read from
state/dashboard_password; nothing secret is printed)"""
import functools, http.server, sys, tempfile, threading, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from playwright.sync_api import sync_playwright
from screener import vault
from screener.output import ensure_pwa_assets
from screener.site import build_site

LIVE = "--live" in sys.argv
ok = True
NTABS = 13   # Overview + Sim + 11 sectors
SHOTS = Path("/workspace/blink-notes/sim"); SHOTS.mkdir(parents=True, exist_ok=True)
def check(name, cond, detail=""):
    global ok; ok &= bool(cond); print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")

if LIVE:
    BASE, PW = "https://powderrider78.github.io/value-screener/", vault.PASSWORD_FILE.read_text().rstrip("\r\n")
else:
    PW = "throwaway-test-password"
    ensure_pwa_assets()
    tmp = tempfile.mkdtemp(); site = build_site(dest=Path(tmp) / "site", password=PW)
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k): pass
    h = functools.partial(Quiet, directory=str(site))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h); threading.Thread(target=srv.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{srv.server_port}/"

# what an anonymous visitor / crawler gets
for path in ["", "app.enc", "rankings.enc", "volume.enc", "sim.enc", "sw.js"]:
    blob = urllib.request.urlopen(BASE + path + ("?_=%d" % time.time())).read()
    check(f"anonymous GET /{path}: no plaintext", not any(m in blob for m in [b"SNDK", b"composite", b'"ticker"', b"sector_rank", b"holdings", b"open_lots", b"initial_picks"]), f"{len(blob)} bytes")
for path in ["rankings.json", "volume.json", "sim.json", "rankings_all.csv", "rankings_top.csv", "dashboard.html", "history.json", "sim/strategy.enc", "sim/state.enc"]:
    try:
        code = urllib.request.urlopen(BASE + path + "?_=%d" % time.time()).status
    except urllib.error.HTTPError as e:
        code = e.code
    check(f"plaintext /{path} is not published", code == 404, str(code))

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(tempfile.mkdtemp(), channel="chrome", headless=True)
    pg = ctx.new_page(); logs = []; pg.on("console", lambda m: logs.append(m.text))
    pg.goto(BASE); pg.wait_for_selector("#pw", timeout=10000)
    check("login page shown, no app content", pg.locator(".tab").count() == 0 and "SNDK" not in pg.content())
    pg.fill("#pw", "definitely-wrong"); pg.click("#go"); pg.wait_for_function("document.getElementById('msg').textContent.includes('Wrong')", timeout=15000)
    check("wrong password rejected", "Wrong password" in pg.inner_text("#msg") and pg.locator(".tab").count() == 0)
    check("wrong password stored nothing", pg.evaluate("localStorage.getItem('blinkKeyV1') === null && sessionStorage.getItem('blinkKeyV1') === null"))
    pg.fill("#pw", PW); pg.click("#go"); pg.wait_for_selector(".tab", timeout=20000)
    pg.wait_for_function("document.getElementById('updated').textContent.includes('ET')", timeout=20000)
    check("right password unlocks: app + sector tabs", pg.locator(".tab").count() == NTABS, str(pg.locator(".tab").count()))
    check("data decrypted and shown", "ET" in pg.inner_text("#updated"), pg.inner_text("#updated"))
    check("live badge OK", pg.inner_text("#netBadge") == "Live", pg.inner_text("#netBadge"))
    if pg.is_visible("#intro"):
        check("volume overlay data decrypted", pg.locator(".vcard").count() == 11, str(pg.locator(".vcard").count()))
        pg.click("#introGo")
    pg.click('.tab[data-s="Technology"]'); pg.wait_for_timeout(300)
    check("sector table + stat rows render", pg.locator("tr.top").count() >= 1 and pg.locator("tr.stat").count() == 2)
    check("Lock button visible", pg.is_visible("#btnLock"))
    # round-1 flags: some pick/row carries a peak?/GAAP gap/neg. book tag; excluded metrics are greyed (Utilities FCF)
    seen = {}
    for name in ["Technology", "Utilities", "Real Estate"]:
        pg.click(f'.tab[data-s="{name}"]'); pg.click("#toggleAll"); pg.wait_for_selector("tr.stat")
        seen[name] = pg.evaluate("""() => ({tags: [...document.querySelectorAll('td .tag.ext, td .tag.warn, td .tag.bad, td .tag.hold')].map(e => e.textContent),
            dim: document.querySelectorAll('td.dim').length, avgFcf: [...document.querySelectorAll('tr.stat.average td')].map(e => e.textContent)})""")
    allflags = sum((v["tags"] for v in seen.values()), [])
    check("flags (peak?/GAAP gap/neg. book) are shown in the table", any(f in ("peak?", "GAAP gap", "neg. book") for f in allflags), str(sorted(set(allflags))))
    check("Utilities / Real Estate: excluded metrics greyed in rows", seen["Utilities"]["dim"] > 0 and seen["Real Estate"]["dim"] > 0, str({k: v["dim"] for k, v in seen.items()}))
    meta = pg.evaluate("""() => ({tick: Object.values(DATA.sectors).flat().map(r => r.ticker), ex: DATA.sector_excluded,
        rb: DATA.rank_buffer, dc: DATA.share_classes_dropped, n: Object.values(DATA.sectors).flat().length,
        age: Object.values(DATA.sectors).flat().filter(r => r.fund_age_h != null).length})""")
    check("dual share classes counted once (no GOOG/FOX/NWS rows)", not ({"GOOG", "FOX", "NWS"} & set(meta["tick"])) and "GOOGL" in meta["tick"], str(meta["dc"]))
    check("data carries sector rules, rank buffer and fundamentals age", meta["ex"].get("Utilities") == ["fcf_yield"] and "Real Estate" in meta["ex"] and meta["rb"] is not None and meta["age"] > 400, f"{meta['rb']} age rows={meta['age']}")
    pg.click('.tab[data-s="Technology"]'); pg.wait_for_selector("tr.stat")
    ver = pg.evaluate("DATA && DATA.scoring_version")
    if LIVE:
        check("scoring version is v2", ver == "v2", str(ver))
    if ver == "v2":
        meta2 = pg.evaluate("""() => ({heads: [...document.querySelectorAll('thead th')].map(e => e.textContent),
            n1: Object.fromEntries(Object.entries(DATA.sectors).map(([s, rows]) => [s, (rows.find(r => r.sector_rank===1)||{}).ticker]))})""")
        check("v2 block columns present (Value, Qual, Mom, Yld)", all(h in meta2["heads"] for h in ("Value", "Qual", "Mom", "Yld")), str(meta2["heads"][:12]))
        Path("/tmp/live_v2_n1.json").write_text(__import__("json").dumps({"scoring_version": ver, "n1": meta2["n1"]}, indent=2))
    swv = pg.evaluate("""async () => { const regs = await navigator.serviceWorker.getRegistrations();
        const u = regs[0] && (regs[0].active || regs[0].installing || regs[0].waiting) && (regs[0].active||regs[0].installing||regs[0].waiting).scriptURL;
        if (!u) return null; const t = await (await fetch(u)).text(); const m = t.match(/vs-shell-v\d+/); return m && m[0]; }""")
    if LIVE or ver == "v2":
        check("sw is vs-shell-v15", swv == "vs-shell-v15", str(swv))
    # Sim tab: decrypted sim.enc, tax panel, frozen rules, countdown, checkpoints
    pg.click('.tab[data-s="Sim"]'); pg.wait_for_selector("#simCountdown", timeout=10000)
    txt = pg.inner_text("#panel")
    sim = pg.evaluate("SIM && {status: SIM.status, n: (SIM.holdings||[]).length + (SIM.planned||[]).length, tax: !!SIM.tax, sha: SIM.strategy_sha256}")
    check("Sim tab: sim.enc decrypted", bool(sim) and sim["n"] >= 1 and sim["tax"], str(sim and {k: sim[k] for k in ("status", "n")}))
    check("Sim tab: countdown to Mar 31 + next checkpoint", "to Mar 31, 4:00 PM ET close" in txt or "Ended Mar 31" in txt, pg.inner_text("#simCountdown"))
    check("Sim tab: tax panel (2026/2027 split, CPA label)", all(k in txt for k in ("Tax: short-term gains exposure", "Realized ST, 2026", "Realized ST, 2027", "Unrealized ST", "estimate, confirm with CPA")))
    check("Sim tab: frozen rules + caveats", "Frozen rules" in txt and "Caveats" in txt and len(pg.locator(".simrules li").all()) >= 10)
    pg.fill("#taxRateIn", "24"); pg.dispatch_event("#taxRateIn", "change"); pg.wait_for_timeout(200)
    check("Sim tab: tax rate kept client-side", pg.evaluate("localStorage.getItem('blinkTaxRate')") == "24")
    pg.evaluate("localStorage.removeItem('blinkTaxRate')"); pg.evaluate("renderSim()")
    tag = "live" if LIVE else "local"
    pg.screenshot(path=str(SHOTS / f"sim_desktop_{tag}.png"), full_page=True)
    pg.set_viewport_size({"width": 390, "height": 844}); pg.wait_for_timeout(300); pg.evaluate("renderSim()")
    check("Sim tab: mobile has no page-level horizontal scroll", pg.evaluate("document.documentElement.scrollWidth") <= 391, str(pg.evaluate("document.documentElement.scrollWidth")))
    pg.screenshot(path=str(SHOTS / f"sim_mobile_{tag}.png"), full_page=True)
    pg.set_viewport_size({"width": 1280, "height": 800})
    pg.click('.tab[data-s="Technology"]'); pg.wait_for_selector("tr.stat")
    pg.set_viewport_size({"width": 390, "height": 844}); pg.wait_for_timeout(300)
    pg.screenshot(path=str(Path(__file__).resolve().parent.parent / "output" / "screenshots" / ("flags_mobile_live.png" if LIVE else "flags_mobile.png")))
    pg.set_viewport_size({"width": 1280, "height": 800})
    pg.click('.tab[data-s="Overview"]')
    # remember me: reload goes straight to the app
    pg.reload(); pg.wait_for_selector(".tab", timeout=20000)
    check("remember me: reload skips the prompt", pg.locator(".tab").count() == NTABS and pg.locator("#pw:visible").count() == 0)
    pg.reload(); pg.wait_for_timeout(2500)   # now controlled by the service worker
    check("service worker controls the page", pg.evaluate("!!navigator.serviceWorker.controller"))
    pg.wait_for_function("document.getElementById('updated') && document.getElementById('updated').textContent.includes('ET')", timeout=20000)
    # offline: shell + encrypted data come from the SW cache, badge says Offline
    ctx.set_offline(True); pg.reload(); pg.wait_for_selector(".tab", timeout=20000); pg.wait_for_timeout(2500)
    check("offline: app unlocks from cache", pg.locator(".tab").count() == NTABS, pg.inner_text("#updated"))
    check("offline: badge says Offline", "Offline" in pg.inner_text("#netBadge"), pg.inner_text("#netBadge"))
    ctx.set_offline(False); pg.evaluate("loadData()"); pg.wait_for_timeout(3000)
    check("back online: Live again", pg.inner_text("#netBadge") == "Live", pg.inner_text("#netBadge"))
    # lock
    pg.click("#btnLock"); pg.wait_for_selector("#pw", timeout=10000)
    check("Lock returns to the login page and forgets the key", pg.evaluate("localStorage.getItem('blinkKeyV1') === null") and pg.locator(".tab").count() == 0)
    # session-only (remember unchecked)
    pg.fill("#pw", PW); pg.uncheck("#remember"); pg.click("#go"); pg.wait_for_selector(".tab", timeout=20000)
    check("remember unchecked: key only in sessionStorage", pg.evaluate("localStorage.getItem('blinkKeyV1') === null && sessionStorage.getItem('blinkKeyV1') !== null"))
    ctx.close()
    # iPhone viewport: login page fits
    b = p.chromium.launch(channel="chrome", headless=True)
    m = b.new_context(**p.devices["iPhone 13"]); mp = m.new_page(); mp.goto(BASE); mp.wait_for_selector("#pw")
    check("iPhone: login fits the screen", mp.evaluate("document.documentElement.scrollWidth") <= 391)
    mp.screenshot(path=str(Path(__file__).resolve().parent.parent / "output" / "screenshots" / ("login_mobile_live.png" if LIVE else "login_mobile.png")))
    m.close(); b.close()
print("ALL PASS" if ok else "SOME CHECKS FAILED"); sys.exit(0 if ok else 1)

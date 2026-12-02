"""Headless Chrome check: manifest, icons, SW registration, offline load, overlay, mobile render.
Usage: python tests/pwa_check.py [http://127.0.0.1:8765/]   (server must be running)"""
import json, sys, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
SHOTS = Path(__file__).resolve().parent.parent / "output" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")


man = json.loads(urllib.request.urlopen(BASE + "manifest.webmanifest").read())
for k in ["name", "short_name", "start_url", "scope", "display", "theme_color", "background_color", "icons"]:
    check(f"manifest.{k}", k in man, str(man.get(k))[:60])
check("manifest display standalone", man["display"] == "standalone")
from PIL import Image
import io
for ic in [("icons/icon-192.png", 192), ("icons/icon-512.png", 512), ("icons/apple-touch-icon.png", 180)]:
    im = Image.open(io.BytesIO(urllib.request.urlopen(BASE + ic[0]).read()))
    check(f"icon {ic[0]} is real PNG {ic[1]}px", im.format == "PNG" and im.size == (ic[1], ic[1]), str(im.size))

with sync_playwright() as p:
    import tempfile
    # persistent (non-incognito) profile so Chrome evaluates installability like a normal window
    ctx = p.chromium.launch_persistent_context(tempfile.mkdtemp(), channel="chrome", headless=True)
    page = ctx.new_page()
    logs = []
    page.on("console", lambda m: logs.append(m.text))
    page.goto(BASE + "index.html")
    reg = page.evaluate("""async () => { const r = await navigator.serviceWorker.ready; return {scope: r.scope, active: !!r.active}; }""")
    check("service worker registered + active", reg["active"], reg["scope"])
    cdp = ctx.new_cdp_session(page)
    errs = cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]
    check("Chromium installability (beforeinstallprompt-eligible)", not errs, str(errs))
    page.reload()  # now controlled
    page.wait_for_timeout(1500)
    ctrl = page.evaluate("!!navigator.serviceWorker.controller")
    check("page controlled by SW", ctrl)
    meta = page.evaluate("""() => ({capable: document.querySelector('meta[name=apple-mobile-web-app-capable]')?.content,
        status: document.querySelector('meta[name=apple-mobile-web-app-status-bar-style]')?.content,
        touch: document.querySelector('link[rel=apple-touch-icon]')?.href})""")
    check("iOS meta tags", meta["capable"] == "yes" and meta["status"] and meta["touch"], str(meta))
    check("intro overlay shown on launch", page.is_visible("#intro"))
    hero = page.inner_text("#vHero")
    check("overlay headline card has data", "largest sector" in hero.lower() and "$" in hero, hero.replace("\n", " | ")[:160])
    check("overlay has 11 sector cards", page.locator(".vcard").count() == 11, str(page.locator(".vcard").count()))
    page.screenshot(path=str(SHOTS / "desktop_intro.png"), full_page=False)
    page.click("#introGo")
    check("overlay dismissed", not page.is_visible("#intro"))
    upd = page.inner_text("#updated")
    check("Last updated shown in ET", upd.endswith("ET"), upd)
    check("sector tabs rendered", page.locator(".tab").count() == 12, str(page.locator(".tab").count()))
    page.screenshot(path=str(SHOTS / "desktop_overview.png"))
    page.click(".tab:nth-child(2)")
    page.wait_for_timeout(300)
    check("sector table shows top rows", page.locator("tr.top").count() >= 1, str(page.locator("tr.top").count()))
    page.screenshot(path=str(SHOTS / "desktop_sector.png"))
    page.click("#btnIntro")
    check("overlay reopens", page.is_visible("#intro"))
    page.click("#introSkip")

    # offline
    ctx.set_offline(True)
    page.reload()
    page.wait_for_timeout(2500)
    off_upd = page.inner_text("#updated")
    badge = page.inner_text("#netBadge")
    check("offline: shell loads from SW", page.locator(".tab").count() == 12, off_upd)
    check("offline: indicator shown", "Offline" in badge, badge)
    check("offline: overlay data from cache", page.locator(".vcard").count() == 11)
    page.screenshot(path=str(SHOTS / "offline.png"))
    ctx.set_offline(False)
    ctx.close()
    b = p.chromium.launch(channel="chrome", headless=True)

    # mobile (iPhone UA, Brave on iOS = WebKit UA with no 'Safari'-only assumptions)
    iphone = p.devices["iPhone 13"]
    for label, ua in [("iOS Safari", iphone["user_agent"]),
                      ("iOS Brave", iphone["user_agent"].replace("Version/", "Brave/1.70 Version/"))]:
        m = b.new_context(**{**iphone, "user_agent": ua})
        mp = m.new_page()
        mp.goto(BASE + "index.html")
        mp.wait_for_timeout(1500)
        check(f"{label}: Add-to-Home-Screen banner shown", mp.is_visible("#iosBanner"))
        w = mp.evaluate("document.documentElement.scrollWidth")
        check(f"{label}: overlay fits mobile width (no horizontal overflow)", w <= iphone["viewport"]["width"] + 1, f"scrollWidth={w}")
        if label == "iOS Safari":
            mp.screenshot(path=str(SHOTS / "mobile_intro.png"))
            mp.click("#introGo"); mp.wait_for_timeout(300)
            mp.screenshot(path=str(SHOTS / "mobile_overview.png"))
            mp.click("#iosClose")
            check("iOS banner dismissible", not mp.is_visible("#iosBanner"))
        m.close()
    b.close()
print("SW console:", [l for l in logs if "sw" in l.lower()][:3])
print("ALL PASS" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)

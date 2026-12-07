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
check("manifest name/short_name are blink", man["name"] == "blink" and man["short_name"] == "blink")
check("manifest has a maskable icon", any(i.get("purpose") == "maskable" for i in man["icons"]))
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
    for pid, nm in [("vDonutVol", "volume"), ("vDonutMc", "market value")]:
        check(f"donut[{nm}]: 11 slices + 11 legend rows", page.locator(f"#{pid} path.sl:not(.sell)").count() == 11 and page.locator(f"#{pid} .dlegend li").count() == 11)
        pcs = page.eval_on_selector_all(f"#{pid} .dlegend .pc", "els => els.map(e => parseFloat(e.textContent))")
        check(f"donut[{nm}]: shares sum to ~100%", abs(sum(pcs) - 100) < 0.7, f"{sum(pcs):.1f}")
        check(f"donut[{nm}]: largest sector highlighted", page.locator(f"#{pid} .dlegend li.lead .tag").count() == 1 and page.locator(f"#{pid} path.sl.lead").count() in (1, 2))
        tip = page.eval_on_selector(f"#{pid} path.sl:nth-of-type(1) title, #{pid} path.sl title", "e => e.textContent")
        check(f"donut[{nm}]: tooltip has % and $ amount", "$" in tip and "%" in tip, tip)
        page.hover(f"#{pid} path.sl[data-i='2']")
        check(f"donut[{nm}]: hover updates center label", (page.text_content(f"#{pid} [data-r=pct]") or "").endswith("%") and page.text_content(f"#{pid} [data-r=name]") != "")
        page.mouse.move(5, 5)
    check("buy/sell: volume donut has 11 hatched sell sub-slices + 11 patterns", page.locator("#vDonutVol path.sl.sell").count() == 11 and page.locator("#vDonutVol pattern").count() == 11)
    check("buy/sell: sell slices use the sector color (hatch pattern, same stroke as the solid slice)",
          page.eval_on_selector_all("#vDonutVol path.sl.sell", "e => e.every(x => x.getAttribute('fill').startsWith('url(#') && x.getAttribute('stroke'))") and
          page.eval_on_selector_all("#vDonutVol path.sl:not(.sell)", "e => e.map(x => x.getAttribute('fill'))") == page.eval_on_selector_all("#vDonutVol path.sl.sell", "e => e.map(x => x.getAttribute('stroke'))"))
    check("buy/sell: key says solid = buying, hatched = selling", "solid = buying" in page.inner_text("#vDonutVol .hkey") and "hatched = selling" in page.inner_text("#vDonutVol .hkey"))
    check("buy/sell: market-value donut stays solid", page.locator("#vDonutMc path.sl.sell").count() == 0)
    check("buy/sell: legend rows show buy, sell and net", page.locator("#vDonutVol .dlegend .sub").count() == 11 and "Net" in page.inner_text("#vDonutVol .dlegend .sub >> nth=0"))
    tip = page.eval_on_selector("#vDonutVol path.sl.sell title", "e => e.textContent")
    check("buy/sell: sell slice tooltip has $ and net", "SELLING" in tip and "$" in tip and "net" in tip, tip)
    nb = page.locator("#vNet rect").count()
    check("net flow ranking: 11 diverging bars, sorted, green/red", nb == 11 and set(page.eval_on_selector_all("#vNet rect", "e => e.map(x => x.getAttribute('fill'))")) <= {"#22c55e", "#f87171"})
    nv = page.eval_on_selector_all("#vNet svg g title", "e => e.map(x => x.textContent)")
    import re as _re
    nets = [float(_re.search(r"net flow ([+−])\$([\d.]+)([TBM])", t).group(2)) * (1 if _re.search(r"net flow ([+−])", t).group(1) == "+" else -1) * {"T": 1e3, "B": 1, "M": 1e-3}[_re.search(r"net flow [+−]\$[\d.]+([TBM])", t).group(1)] for t in nv]
    check("net flow ranking sorted by 5-day net $ (descending)", nets == sorted(nets, reverse=True), str(nets))
    check("buy/sell cards: default view is Buy / Sell with hatched sell bars", page.locator("#vSeg button.on").inner_text() == "Buy / Sell" and page.locator("#vGrid pattern").count() == 11 and page.locator("#vGrid .netrow").count() == 11)
    page.click("#vSeg button[data-m=inst]")
    check("toggle: Institutional / Retail view keeps the old bars", page.locator("#vGrid rect[fill^='url(']").count() == 0 and page.locator("#vGrid rect[fill='#c084fc']").count() > 0)
    page.click("#vSeg button[data-m=flow]")
    check("toggle back to Buy / Sell", page.locator("#vGrid pattern").count() == 11)
    check("donut: volume caption says not net investment flows", "not net investment flows" in page.inner_text("#vDonutVol .donut-cap"))
    check("donut: market value caption", "market value = sum of company market caps in the s&p 500 universe" in page.inner_text("#vDonutMc .donut-cap").lower().replace("&amp;", "&"))
    check("donut: market value title", page.inner_text("#vDonutMc h3") == "Share of total market value")
    check("donuts side by side on desktop", abs(page.locator("#vDonutVol").bounding_box()["y"] - page.locator("#vDonutMc").bounding_box()["y"]) < 2)
    cv = page.eval_on_selector_all("#vDonutVol path.sl", "e => e.map(x => x.getAttribute('fill'))") == page.eval_on_selector_all("#vDonutMc path.sl", "e => e.map(x => x.getAttribute('fill'))")
    print("   (info) same slice order in both charts (colors are per-sector either way):", cv)
    page.locator("#vDonut").scroll_into_view_if_needed()
    page.locator("#vDonut").screenshot(path=str(SHOTS / "donuts_desktop.png"))
    page.locator("#vNet").screenshot(path=str(SHOTS / "netflow_desktop.png"))
    page.locator("#vGrid").screenshot(path=str(SHOTS / "sector_cards_desktop.png"))
    page.evaluate("document.getElementById('intro').scrollTo(0,0)")
    ib = page.locator("#intro .wm").bounding_box()
    check("blink wordmark in intro overlay", page.is_visible("#intro .wm") and ib["height"] >= 24, str(ib))
    page.click("#introGo")
    check("overlay dismissed", not page.is_visible("#intro"))
    hb = page.locator("header .wm").bounding_box()
    check("blink wordmark in header (desktop)", hb["height"] >= 24 and hb["width"] > 80, str(hb))
    check("wordmark is white on dark theme", page.eval_on_selector("header .wm", "e => getComputedStyle(e).color") == "rgb(255, 255, 255)")
    check("page title / apple title are 'blink'", page.title() == "blink" and
          page.get_attribute("meta[name=apple-mobile-web-app-title]", "content") == "blink")
    page.locator("header").screenshot(path=str(SHOTS / "header_desktop.png"))
    upd = page.inner_text("#updated")
    check("Last updated shown in ET", upd.endswith("ET"), upd)
    check("Overview + Sim + 11 sector tabs rendered", page.locator(".tab").count() == 13, str(page.locator(".tab").count()))
    page.screenshot(path=str(SHOTS / "desktop_overview.png"))
    page.click(".tab[data-s=Technology]")
    page.wait_for_timeout(300)
    check("sector table shows top rows", page.locator("tr.top").count() >= 1, str(page.locator("tr.top").count()))
    check("sector average and median rows", page.locator("tr.stat").count() == 2, str(page.locator("tr.stat").count()))
    avg = page.inner_text("tr.stat.average")
    med = page.inner_text("tr.stat.median")
    check("stat rows labeled with n", "Sector average (n=" in avg and "Sector median (n=" in med, avg[:80] + " | " + med[:80])
    check("stat footnote present", "median is the better guide" in page.inner_text(".stats-note").lower() or "better guide" in page.inner_text(".stats-note"), page.inner_text(".stats-note")[:120])
    check("target-use key shown (extreme / n<5 / mean marks)", all(s in page.inner_text("#panel") for s in ["extreme", "n<5", "tie-breaker"]))
    n_ext = page.locator("#panel .tag.ext").count()
    print("   (info) extreme-upside badges in this sector's top rows:", n_ext)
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
    check("offline: shell loads from SW", page.locator(".tab").count() == 13, off_upd)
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
            ib = mp.locator("#intro .wm").bounding_box()
            check("mobile: wordmark visible in intro overlay", ib["height"] >= 20 and ib["x"] >= 0 and ib["x"] + ib["width"] <= iphone["viewport"]["width"], str(ib))
            mp.locator("#vDonut").scroll_into_view_if_needed()
            mp.locator("#vDonutVol").screenshot(path=str(SHOTS / "donut_volume_mobile.png"))
            mp.locator("#vDonutMc").screenshot(path=str(SHOTS / "donut_marketvalue_mobile.png"))
            dw = mp.evaluate("document.getElementById('vDonut').scrollWidth <= document.getElementById('vDonut').clientWidth + 1")
            check("mobile: donuts + legends fit without overflow", dw)
            check("mobile: donuts stacked", mp.locator("#vDonutMc").bounding_box()["y"] > mp.locator("#vDonutVol").bounding_box()["y"] + 100)
            mp.evaluate("document.getElementById('intro').scrollTo(0,0)")
            mp.click("#introGo"); mp.wait_for_timeout(300)
            mb = mp.locator("header .wm").bounding_box()
            check("mobile: wordmark visible in header", mb["height"] >= 20 and mb["x"] + mb["width"] <= iphone["viewport"]["width"], str(mb))
            mp.locator("header").screenshot(path=str(SHOTS / "header_mobile.png"))
            mp.screenshot(path=str(SHOTS / "mobile_overview.png"))
            mp.click("#iosClose")
            check("iOS banner dismissible", not mp.is_visible("#iosBanner"))
        m.close()
    b.close()
print("SW console:", [l for l in logs if "sw" in l.lower()][:3])
print("ALL PASS" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)

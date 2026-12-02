"""Tall screenshots of the market-volume overlay at iPhone width and desktop.  python tests/shots.py [BASE_URL]"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
OUT = Path(__file__).resolve().parent.parent / "output" / "screenshots"; OUT.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    for name, vp, dpr, mobile in [("volume_page_mobile", {"width": 390, "height": 3300}, 2, True), ("volume_page_desktop", {"width": 1280, "height": 1900}, 1, False)]:
        c = b.new_context(viewport=vp, device_scale_factor=dpr, is_mobile=mobile, has_touch=mobile)
        pg = c.new_page(); pg.goto(BASE + "index.html?nointro"); pg.wait_for_timeout(1500)
        pg.click("#btnIntro"); pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / f"{name}.png")); c.close()
    b.close()
print("ok")

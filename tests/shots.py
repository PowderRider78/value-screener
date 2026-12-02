"""Tall screenshots of the market-volume overlay at iPhone width and desktop.  python tests/shots.py [BASE_URL]"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
OUT = Path(__file__).resolve().parent.parent / "output" / "screenshots"; OUT.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    for tag, vp, dpr, mobile in [("mobile", {"width": 390, "height": 4200}, 2, True), ("desktop", {"width": 1280, "height": 2800}, 1, False)]:
        c = b.new_context(viewport=vp, device_scale_factor=dpr, is_mobile=mobile, has_touch=mobile)
        pg = c.new_page(); pg.goto(BASE + "index.html?nointro"); pg.wait_for_timeout(1500)
        pg.click("#btnIntro", force=True); pg.wait_for_timeout(600)
        pg.mouse.move(0, 0)
        pg.screenshot(path=str(OUT / f"volume_page_{tag}.png"))
        pg.locator("#vDonut").screenshot(path=str(OUT / f"donuts_{tag}.png"))
        pg.locator("#vDonutVol").screenshot(path=str(OUT / f"donut_volume_buysell_{tag}.png"))
        pg.locator("#vNet").screenshot(path=str(OUT / f"netflow_{tag}.png"))
        pg.locator("#vGrid").screenshot(path=str(OUT / f"sector_cards_{tag}.png"))
        pg.click("#vSeg button[data-m=inst]"); pg.wait_for_timeout(300); pg.mouse.move(0, 0)
        pg.locator("#vGrid").screenshot(path=str(OUT / f"sector_cards_inst_retail_{tag}.png"))
        c.close()
    b.close()
print("ok")

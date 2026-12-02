"""Render the blink mark into the PNG app icons (white mark on slate, matching the dark theme).
Needs playwright + Chrome (dev only); the PNGs are committed under screener/web/icons/.
Run: python tools/build_icons.py
"""
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "screener" / "web" / "brand" / "blink-mark.svg"
OUT = ROOT / "screener" / "web" / "icons"
OUT.mkdir(parents=True, exist_ok=True)
MARK = D.read_text()
BG = "#0f172a"
# name, px, mark width as share of the icon (maskable keeps the mark inside the 80% safe circle)
SPECS = [("icon-192.png", 192, .56), ("icon-512.png", 512, .56), ("icon-maskable-512.png", 512, .44),
         ("apple-touch-icon.png", 180, .60), ("favicon-32.png", 32, .74)]

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    for name, px, share in SPECS:
        w = px * share
        page = b.new_page(viewport={"width": px, "height": px}, device_scale_factor=1)
        page.set_content(f"<body style='margin:0;background:{BG};width:{px}px;height:{px}px;display:grid;place-items:center;color:#fff'>"
                         f"<div style='width:{w:.1f}px;margin-top:{px*0.01:.1f}px'>{MARK.replace('<svg ', '<svg style=\"display:block;width:100%;height:auto\" ')}</div>")
        page.screenshot(path=str(OUT / name))
        page.close()
    b.close()
print("icons written to", OUT)

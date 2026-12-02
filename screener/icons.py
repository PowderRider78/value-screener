"""Generate real PNG app icons with Pillow."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

BG = (15, 23, 42)       # slate-900
ACCENT = (34, 197, 94)  # green-500


def _icon(size, pad_ratio=0.18):
    img = Image.new("RGB", (size, size), BG)
    d = ImageDraw.Draw(img)
    pad = int(size * pad_ratio)
    w = size - 2 * pad
    bars = [0.35, 0.55, 0.45, 0.8]
    bw = w / (len(bars) * 1.6)
    for i, h in enumerate(bars):
        x0 = pad + i * bw * 1.6 + bw * 0.3
        y0 = pad + w * (1 - h)
        d.rounded_rectangle([x0, y0, x0 + bw, pad + w], radius=max(1, int(bw * 0.2)),
                            fill=ACCENT if i == len(bars) - 1 else (148, 163, 184))
    # trend line
    pts = [(pad + i * bw * 1.6 + bw * 0.8, pad + w * (1 - h) - size * 0.04) for i, h in enumerate(bars)]
    d.line(pts, fill=(250, 204, 21), width=max(2, size // 48), joint="curve")
    return img


def make_icons(dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    _icon(192).save(dest / "icon-192.png")
    _icon(512).save(dest / "icon-512.png")
    _icon(180, 0.14).save(dest / "apple-touch-icon.png")
    _icon(32, 0.1).save(dest / "favicon-32.png")

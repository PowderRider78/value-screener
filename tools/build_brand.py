"""Build the 'blink' wordmark (SVG paths) in the style of the HLGstudio logo.

mark    : three-blade triangular mark, redrawn as vector paths (not hotlinked / not a bitmap)
wordmark: 'blink' set in Saira Extra Condensed ExtraLight (SIL OFL 1.1, Omnibus-Type), converted to
          outlines so no webfont is needed (works offline, on GitHub Pages, in the PWA, in SVG icons).
Outputs go to screener/web/brand/ ; run:  python tools/build_brand.py
"""
import json
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "screener" / "web" / "brand"
OUT.mkdir(parents=True, exist_ok=True)

# --- the mark, in a 940 x 888 box (traced from the HLGstudio logo; left blade mirrored to the right) ---
LEFT = ("M385 88 Q402 60 428 60 Q460 63 460 102 L460 412 C460 520 432 582 342 628 "
        "L52 786 Q22 802 9 772 Q3 752 17 730 Z")
def mirror(path, cx2=937):
    # mirror x -> cx2 - x for an absolute M/L/Q/C/Z path of plain numbers
    toks, out, i = path.replace(",", " ").split(), [], 0
    import re
    parts = re.findall(r"[MLQCZ]|-?[\d.]+", path)
    res, xy = [], 0
    for p in parts:
        if p in "MLQCZ":
            res.append(p); xy = 0
        else:
            v = float(p)
            if xy % 2 == 0:
                v = cx2 - v
            res.append(f"{v:g}"); xy += 1
    return " ".join(res)
RIGHT = mirror(LEFT)
BOTTOM = ("M64 808 L378 640 Q470 598 562 640 L876 808 Q892 818 889 846 Q885 882 848 882 "
          "L92 882 Q56 882 52 846 Q50 820 64 808 Z")
MARK_W, MARK_H = 940, 888
MARK_D = f"{LEFT} {RIGHT} {BOTTOM}"

# --- 'blink' outlines ---
font = TTFont(HERE / "SairaExtraCondensed-ExtraLight.ttf")
gs = font.getGlyphSet(); cmap = font.getBestCmap(); upm = font["head"].unitsPerEm
TRACK = 14
x = 0; pieces = []
bp = BoundsPen(gs)
ymax = 0
for ch in "blink":
    g = cmap[ord(ch)]
    sp = SVGPathPen(gs)
    tp = TransformPen(sp, (1, 0, 0, -1, x, 0))      # flip y, move to pen position
    gs[g].draw(tp)
    pieces.append(sp.getCommands())
    b = BoundsPen(gs); gs[g].draw(b); ymax = max(ymax, b.bounds[3])
    x += gs[g].width + TRACK
text_w = x - TRACK
asc = ymax                      # top of ascenders ('b','l','k') in font units
# Scale the mark so its height equals the ascender height; gap between mark and text
scale = asc / MARK_H
mark_w = MARK_W * scale
gap = asc * 0.16
pad = 0
total_w = mark_w + gap + text_w
H = asc
vb = f"0 0 {total_w:.1f} {H:.1f}"

mark_path = f'<path d="{MARK_D}" transform="scale({scale:.5f})"/>'
text_paths = f'<g transform="translate({mark_w + gap:.1f} {asc:.1f})">' + "".join(f'<path d="{p}"/>' for p in pieces) + "</g>"
(OUT / "blink-wordmark.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" role="img" aria-label="blink" fill="currentColor">'
    f'{mark_path}{text_paths}</svg>\n')
(OUT / "blink-mark.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {MARK_W} {MARK_H}" role="img" aria-label="blink mark" fill="currentColor">'
    f'<path d="{MARK_D}"/></svg>\n')
# symbol fragment for inlining into index.html
(OUT / "symbols.svg.fragment").write_text(
    f'<symbol id="blink-wm" viewBox="{vb}" fill="currentColor">{mark_path}{text_paths}</symbol>'
    f'<symbol id="blink-mark" viewBox="0 0 {MARK_W} {MARK_H}" fill="currentColor"><path d="{MARK_D}"/></symbol>')
(OUT / "meta.json").write_text(json.dumps({"viewBox": vb, "aspect": total_w / H, "font": "Saira Extra Condensed ExtraLight (OFL 1.1)"}))
print("wordmark", vb, "aspect %.2f" % (total_w / H))

"""Draw the transport symbology as small SVG swatches for docs/transport-network/README.md.

Colours come from config/palette.json, so the legend always matches the map.
Usage: python scripts/make_symbol_swatches.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "transport-network" / "symbols"
P = json.loads((ROOT / "config" / "palette.json").read_text())
T, R, W = P["transport"], P["road"], P["water"]
BG = "#e9dfc4"  # parchment-ish backdrop so light symbols show


def line(name, layers):
    """layers: list of (colour, width, dash or None, cap)"""
    parts = [f'<rect width="96" height="24" rx="3" fill="{BG}"/>']
    for colour, width, dash, cap in layers:
        d = f' stroke-dasharray="{" ".join(str(v * width) for v in dash)}"' if dash else ""
        parts.append(f'<path d="M6 12 C 30 4, 60 20, 90 12" fill="none" stroke="{colour}" '
                     f'stroke-width="{width}" stroke-linecap="{cap}"{d}/>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="24" viewBox="0 0 96 24">{"".join(parts)}</svg>'
    (OUT / f"{name}.svg").write_text(svg + "\n")


def dot(name, fill, stroke, r=6):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
           f'<rect width="24" height="24" rx="3" fill="{BG}"/>'
           f'<circle cx="12" cy="12" r="{r}" fill="{fill}" stroke="{stroke}" stroke-width="2"/></svg>')
    (OUT / f"{name}.svg").write_text(svg + "\n")


OUT.mkdir(parents=True, exist_ok=True)
line("kings_road", [(R["casing"], 7, None, "round"), (R["kings"], 4, None, "round")])
line("major_road", [(R["casing"], 5, None, "round"), (R["high"], 2.6, None, "round")])
line("minor_road", [(T["minor"], 1.8, None, "round")])
line("mountain_trail", [(T["trail"], 2, (3, 2), "butt")])
line("desert_trail", [(T["desert"], 2.4, (0.3, 2), "round")])
line("lakeside_walk", [(T["walk"], 1.6, (2, 2), "butt")])
line("river_boat", [(T["water"], 2.4, (0.5, 2.5), "round")])
line("lake_ferry", [(T["water"], 2.4, (3, 2), "butt")])
line("sea_lane", [(T["sea_lane"], 2.4, (4, 3), "butt")])
dot("bridge", R["bridge"], R["casing"])
dot("ford", W["river"], R["casing"], 4.5)
dot("footbridge", T["trail"], R["casing"], 4.5)
dot("stepping_stones", W["river"], R["casing"], 3.5)
dot("ferry_crossing", T["water"], R["casing"], 4.5)
dot("dock", T["water"], R["casing"])
dot("summit", T["trail"], R["casing"])
dot("trade_port", P["port"]["fill"], P["port"]["stroke"], 7)
dot("harbour", P["port"]["harbour"], P["port"]["stroke"], 6)
print(f"wrote {len(list(OUT.glob('*.svg')))} swatches to {OUT.relative_to(ROOT)}")

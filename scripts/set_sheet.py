"""Write `sheet` into meta.json from this world's own edge-of-the-world bands.

Usage (from the repo root):
    .venv/bin/python scripts/set_sheet.py
"""
import json
from pathlib import Path

import numpy as np
from shapely.geometry import box, shape

ROOT = Path(__file__).resolve().parent.parent
EDGE = ROOT / "data/world/world_edge.geojson"
METAS = [ROOT / "data/world/meta.json", ROOT / "web/public/tiles/meta.json"]


def inner_x(band, side, samples=4000):
    """How far the band reaches in towards the island (the tips of its hex teeth)."""
    minx, miny, maxx, maxy = band.bounds
    trim = (maxy - miny) * 0.1
    reach = []
    for y in np.linspace(miny + trim, maxy - trim, samples):
        hit = band.intersection(box(minx - 1, y - 1e-9, maxx + 1, y + 1e-9))
        if not hit.is_empty:
            reach.append(hit.bounds[2] if side == "west" else hit.bounds[0])
    return max(reach) if side == "west" else min(reach)


bands = {f["properties"]["side"]: shape(f["geometry"]) for f in json.loads(EDGE.read_text())["features"]}
west = round(inner_x(bands["west"], "west"), 6)
east = round(inner_x(bands["east"], "east"), 6)

for path in METAS:
    if not path.exists():
        print(f"skip (missing): {path}")
        continue
    meta = json.loads(path.read_text())
    _, south, _, north = meta["bounds"]
    out = {}
    for k, v in meta.items():
        if k == "sheet":
            continue
        out[k] = v
        if k == "bounds":
            out["sheet"] = [west, south, east, north]
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"{path.relative_to(ROOT)}: bounds={meta['bounds']}  sheet={out['sheet']}")

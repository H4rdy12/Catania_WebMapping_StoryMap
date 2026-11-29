"""Step 1 of the pipeline: generate the basic hex world as one GeoJSON file per layer.

Usage:
    python pipeline/build_world.py                     # uses config/world.yml
    python pipeline/build_world.py --config my.yml --out data/world

Outputs (data/world/):
    hexes.geojson        every hex cell with zone/terrain/number
    land.geojson         the island outline (dissolved land hexes)
    coast_bands.geojson  concentric lines offshore, the classic coastal look
    world_edge.geojson   the edge-of-the-world bands, west and east
    ports.geojson        3:1 and 2:1 ports
    tokens.geojson       number-token points at land hex centres
    labels.geojson       island, region, sea and world-edge labels
    meta.json            bounds/centre/zooms for the web app
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from worldgen.board import build_board
from worldgen.export import feature, lonlat_to_merc, to_wgs84, write_layer
from worldgen.hexgrid import hex_center, hex_polygon

ROOT = Path(__file__).resolve().parent.parent
COAST_BAND_DISTANCES_M = [1500, 4000, 8000]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "world")
    args = parser.parse_args()

    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    board = build_board(cfg)
    size = cfg["hex"]["size_m"]
    origin = lonlat_to_merc(cfg["origin"]["lon"], cfg["origin"]["lat"])
    mz = cfg["minzoom"]
    resources = cfg["resources"]

    def centre(h) -> Point:
        x, y = hex_center(h, size)
        return Point(origin[0] + x, origin[1] + y)

    polys = {h: hex_polygon(h, size, origin) for h in board.cells}

    # --- hexes -------------------------------------------------------------
    hexes = []
    for h, c in board.cells.items():
        props = {"id": c.hex.id, "q": h.q, "r": h.r, "zone": c.zone}
        if c.zone == "land":
            props.update(terrain=c.terrain, resource=resources.get(c.terrain), number=c.number, name=c.name)
        if c.side:
            props["side"] = c.side
        hexes.append(feature(polys[h], props, mz["hexes"]))

    # --- land (dissolved island) --------------------------------------------
    land_geom = _clean_union([polys[c.hex] for c in board.zone("land")])
    land = [feature(land_geom, {"id": "land_0", "name": cfg["name"], "kind": "island"}, mz["land"])]

    # --- coast bands ---------------------------------------------------------
    coast_bands = []
    for i, dist in enumerate(COAST_BAND_DISTANCES_M):
        band = land_geom.buffer(dist, join_style="round").exterior
        coast_bands.append(
            feature(LineString(band.coords), {"id": f"coast_band_{i}", "band": i, "distance_m": dist}, mz["coast_bands"])
        )

    # --- world edge ----------------------------------------------------------
    world_edge = []
    for side in ("west", "east"):
        geom = _clean_union([polys[c.hex] for c in board.zone("world_edge") if c.side == side])
        world_edge.append(feature(geom, {"id": f"world_edge_{side}", "side": side}, mz["world_edge"]))

    # --- ports ---------------------------------------------------------------
    ports = []
    for p in board.ports:
        sea_pt, land_pt = centre(p.sea_hex), centre(p.land_hex)
        # Sit the port 40% of the way from the sea hex centre towards the land.
        pt = Point(sea_pt.x + (land_pt.x - sea_pt.x) * 0.4, sea_pt.y + (land_pt.y - sea_pt.y) * 0.4)
        label = p.ratio if p.kind == "generic" else f"{p.ratio} {p.kind.title()}"
        ports.append(
            feature(pt, {"id": p.id, "kind": p.kind, "ratio": p.ratio, "label": label, "story_id": None}, mz["ports"])
        )

    # --- number tokens -------------------------------------------------------
    tokens = []
    for c in board.zone("land"):
        if c.number is None:
            continue
        pips = 6 - abs(7 - c.number)
        tokens.append(
            feature(
                centre(c.hex),
                {"id": f"token_{c.hex.q}_{c.hex.r}", "number": c.number, "pips": pips, "hot": c.number in (6, 8)},
                mz["tokens"],
            )
        )

    # --- labels --------------------------------------------------------------
    labels = [
        feature(land_geom.centroid, {"id": "label_island", "name": cfg["name"], "kind": "island", "rank": 1}, mz["labels_island"])
    ]
    for c in board.zone("land"):
        x, y = hex_center(c.hex, size)
        pt = Point(origin[0] + x, origin[1] + y - size * 0.45)  # below the token
        labels.append(
            feature(pt, {"id": f"label_{c.hex.id}", "name": c.name, "kind": "region", "terrain": c.terrain, "rank": 3}, mz["labels_region"])
        )
    sea_cells = sorted(board.zone("deep_sea"), key=lambda c: (c.hex.r, c.hex.q))
    for i, (name, cell) in enumerate(zip(board.sea_names, (sea_cells[len(sea_cells) // 6], sea_cells[-len(sea_cells) // 6]))):
        labels.append(feature(centre(cell.hex), {"id": f"label_sea_{i}", "name": name, "kind": "sea", "rank": 2}, mz["labels_island"]))
    for side, rotate in (("west", -90), ("east", 90)):
        pt = _clean_union([polys[c.hex] for c in board.zone("world_edge") if c.side == side]).centroid
        labels.append(
            feature(pt, {"id": f"label_edge_{side}", "name": "The Edge of the World", "kind": "world_edge", "rotate": rotate, "rank": 2}, mz["labels_island"])
        )

    # --- write ---------------------------------------------------------------
    out: Path = args.out
    layers = {
        "hexes": hexes, "land": land, "coast_bands": coast_bands, "world_edge": world_edge,
        "ports": ports, "tokens": tokens, "labels": labels,
    }
    for name, feats in layers.items():
        write_layer(out / f"{name}.geojson", feats)

    all_geom = unary_union(list(polys.values()))
    minx, miny, maxx, maxy = to_wgs84(all_geom.envelope).bounds
    centre_ll = to_wgs84(land_geom.centroid)
    meta = {
        "name": cfg["name"],
        "seed": cfg["seed"],
        "bounds": [minx, miny, maxx, maxy],
        "center": [centre_ll.x, centre_ll.y],
        "minzoom": 6,
        "maxzoom": 16,
        "initial_zoom": 8,
        "layers": sorted(layers),
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    counts = ", ".join(f"{k}={len(v)}" for k, v in layers.items())
    print(f"Wrote {len(layers)} layers to {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}: {counts}")


def _clean_union(geoms):
    """Dissolve touching polygons and remove hairline slivers between them."""
    return unary_union(geoms).buffer(1).buffer(-1)


if __name__ == "__main__":
    main()

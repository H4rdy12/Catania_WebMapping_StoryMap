"""Generate the world: hex board -> terrain -> one GeoJSON file per layer.

Usage:
    python pipeline/build_world.py                     # uses config/world.yml
    python pipeline/build_world.py --config my.yml

Outputs:
    data/terrain/dem.tif        height map (GeoTIFF, EPSG:3857, metres) - open it in QGIS
    data/world/
        hexes.geojson           the underlying hex board (zone/terrain/number)
        regions.geojson         softened, organic regions with terrain/name/number
        land.geojson            land polygons traced from the height map (island + islets)
        coast_bands.geojson     concentric lines offshore, the classic coastal look
        bathymetry.geojson      depth contours in the sea
        contours.geojson        height contours on land (every 100 m, index every 500 m)
        world_edge.geojson      the edge-of-the-world bands, west and east
        ports.geojson           3:1 and 2:1 ports, placed on the real coastline
        tokens.geojson          number tokens, one per producing region
        labels.geojson          island, region, sea and world-edge labels
        meta.json               bounds/centre/zooms for the web app
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import yaml
from shapely.geometry import MultiPolygon, Point, box
from shapely.ops import polylabel, unary_union

from worldgen.board import build_board
from worldgen.export import feature, lonlat_to_merc, to_wgs84, write_layer
from worldgen.hexgrid import hex_center, hex_polygon
from worldgen.terrain import build_terrain, write_geotiff
from worldgen.vectorize import contour_lines, land_polygons, main_part, region_polygons

ROOT = Path(__file__).resolve().parent.parent
COAST_BAND_DISTANCES_M = [1200, 3500, 7000]
BATHYMETRY_LEVELS_M = [-10, -50, -150]
CONTOUR_STEP_M = 100
INDEX_CONTOUR_EVERY_M = 500


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    out_world = args.data / "world"
    started = time.time()

    def step(msg: str) -> None:
        print(f"[{time.time() - started:5.1f}s] {msg}", flush=True)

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

    # --- terrain ---------------------------------------------------------------
    step("generating height map (the slow bit)")
    terrain = build_terrain(board, cfg, origin)
    write_geotiff(terrain, args.data / "terrain" / "dem.tif")
    step(f"height map {terrain.shape[1]}x{terrain.shape[0]} px, "
         f"{terrain.elevation.min():.0f} to {terrain.elevation.max():.0f} m -> data/terrain/dem.tif")

    land_parts = land_polygons(terrain)
    land_geom = MultiPolygon(land_parts)
    step(f"coastline traced: {len(land_parts)} land polygons (1 island + islets)")

    regions_geom = region_polygons(terrain, land_geom)
    step(f"{len(regions_geom)} regions vectorised")

    # --- hexes (the board underneath) -----------------------------------------
    hexes = []
    for h, c in board.cells.items():
        props = {"id": c.hex.id, "q": h.q, "r": h.r, "zone": c.zone}
        if c.zone == "land":
            props.update(terrain=c.terrain, resource=resources.get(c.terrain), number=c.number, name=c.name)
        if c.side:
            props["side"] = c.side
        hexes.append(feature(polys[h], props, mz["hexes"]))

    # --- regions, tokens and region labels -------------------------------------
    regions, tokens, labels = [], [], []
    for idx, geom in regions_geom.items():
        c = board.cells[terrain.land_sites[idx]]
        rid = f"region_{c.hex.q}_{c.hex.r}"
        regions.append(feature(geom, {
            "id": rid, "name": c.name, "terrain": c.terrain, "resource": resources.get(c.terrain),
            "number": c.number, "story_id": None,
        }, mz["regions"]))
        anchor = polylabel(main_part(geom), tolerance=terrain.res * 2)
        if c.number is not None:
            tokens.append(feature(anchor, {
                "id": f"token_{c.hex.q}_{c.hex.r}", "number": c.number,
                "pips": 6 - abs(7 - c.number), "hot": c.number in (6, 8),
            }, mz["tokens"]))
        labels.append(feature(anchor, {
            "id": f"label_{rid}", "name": c.name, "kind": "region", "terrain": c.terrain, "rank": 3,
        }, mz["labels_region"]))

    # --- land, coast bands, bathymetry, contours --------------------------------
    land = [feature(p, {"id": f"land_{i}", "kind": "island" if i == 0 else "islet",
                        "area_km2": round(p.area / 1e6, 2)},
                    mz["land"] if i == 0 else mz["islets"])
            for i, p in enumerate(land_parts)]

    coast_bands = []
    for i, dist in enumerate(COAST_BAND_DISTANCES_M):
        band = land_geom.buffer(dist).simplify(terrain.res).boundary
        coast_bands.append(feature(band, {"id": f"coast_band_{i}", "band": i, "distance_m": dist}, mz["coast_bands"]))

    bathymetry = []
    for level, lines in contour_lines(terrain, BATHYMETRY_LEVELS_M, smooth_px=3).items():
        for j, line in enumerate(lines):
            bathymetry.append(feature(line, {"id": f"bathy_{-level}_{j}", "depth": -level}, mz["bathymetry"]))

    top = float(terrain.elevation.max())
    levels = list(np.arange(CONTOUR_STEP_M, top, CONTOUR_STEP_M))
    contours = []
    for level, lines in contour_lines(terrain, levels).items():
        index = int(level) % INDEX_CONTOUR_EVERY_M == 0
        for j, line in enumerate(lines):
            contours.append(feature(line, {"id": f"contour_{int(level)}_{j}", "elevation": int(level), "index": index},
                                    mz["contours_index"] if index else mz["contours"]))
    step(f"{len(contours)} contour lines, {len(bathymetry)} depth lines")

    # --- world edge --------------------------------------------------------------
    world_edge, edge_geoms = [], {}
    for side in ("west", "east"):
        edge_geoms[side] = _clean_union([polys[c.hex] for c in board.zone("world_edge") if c.side == side])
        world_edge.append(feature(edge_geoms[side], {"id": f"world_edge_{side}", "side": side}, mz["world_edge"]))

    # --- ports: on the real coastline, nudged just offshore ------------------------
    coastline = land_parts[0].exterior
    ports = []
    for p in board.ports:
        sea_pt, land_pt = centre(p.sea_hex), centre(p.land_hex)
        guess = Point(sea_pt.x + (land_pt.x - sea_pt.x) * 0.4, sea_pt.y + (land_pt.y - sea_pt.y) * 0.4)
        on_coast = coastline.interpolate(coastline.project(guess))
        dx, dy = on_coast.x - land_pt.x, on_coast.y - land_pt.y
        norm = max((dx * dx + dy * dy) ** 0.5, 1.0)
        pt = Point(on_coast.x + dx / norm * 400, on_coast.y + dy / norm * 400)
        label = p.ratio if p.kind == "generic" else f"{p.ratio} {p.kind.title()}"
        ports.append(feature(pt, {"id": p.id, "kind": p.kind, "ratio": p.ratio, "label": label, "story_id": None},
                             mz["ports"]))

    # --- island, sea and edge labels ----------------------------------------------
    labels.append(feature(polylabel(land_parts[0], tolerance=terrain.res * 4),
                          {"id": "label_island", "name": cfg["name"], "kind": "island", "rank": 1},
                          mz["labels_island"]))
    sea_cells = sorted(board.zone("deep_sea"), key=lambda c: (c.hex.r, c.hex.q))
    for i, (name, cell) in enumerate(zip(board.sea_names, (sea_cells[len(sea_cells) // 6],
                                                           sea_cells[-len(sea_cells) // 6]))):
        labels.append(feature(centre(cell.hex), {"id": f"label_sea_{i}", "name": name, "kind": "sea", "rank": 2},
                              mz["labels_island"]))
    for side, rotate in (("west", -90), ("east", 90)):
        labels.append(feature(edge_geoms[side].centroid, {
            "id": f"label_edge_{side}", "name": "The Edge of the World", "kind": "world_edge",
            "rotate": rotate, "rank": 2,
        }, mz["labels_island"]))

    # --- write ----------------------------------------------------------------------
    layers = {
        "hexes": hexes, "regions": regions, "land": land, "coast_bands": coast_bands,
        "bathymetry": bathymetry, "contours": contours, "world_edge": world_edge,
        "ports": ports, "tokens": tokens, "labels": labels,
    }
    for old in out_world.glob("*.geojson"):  # drop layers that no longer exist
        if old.stem not in layers:
            old.unlink()
    for name, feats in layers.items():
        write_layer(out_world / f"{name}.geojson", feats)

    all_geom = unary_union(list(polys.values()))
    minx, miny, maxx, maxy = to_wgs84(all_geom.envelope).bounds
    centre_ll = to_wgs84(land_parts[0].centroid)
    tminx, tminy, tmaxx, tmaxy = to_wgs84(box(*terrain.bounds)).bounds
    meta = {
        "name": cfg["name"],
        "seed": cfg["seed"],
        "bounds": [minx, miny, maxx, maxy],
        "center": [centre_ll.x, centre_ll.y],
        "minzoom": 6,
        "maxzoom": 16,
        "terrain": {
            "bounds": [tminx, tminy, tmaxx, tmaxy],
            "resolution_m": terrain.res,
            "min_m": round(float(terrain.elevation.min()), 1),
            "max_m": round(top, 1),
        },
        "layers": sorted(layers),
    }
    args.data.joinpath("world").mkdir(parents=True, exist_ok=True)
    (out_world / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    counts = ", ".join(f"{k}={len(v)}" for k, v in layers.items())
    step(f"wrote {len(layers)} layers to data/world: {counts}")


def _clean_union(geoms):
    """Dissolve touching polygons and remove hairline slivers between them."""
    return unary_union(geoms).buffer(1).buffer(-1)


if __name__ == "__main__":
    main()

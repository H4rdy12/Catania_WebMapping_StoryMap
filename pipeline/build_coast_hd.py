"""Trace the coastline at 1 m (data/coast/coastline.geojson) for close-up zooms.

The shoreline is the same continuous field the 5 m height map uses
(worldgen/detail.py: shore_field): the 50 m coast pushed in and out by fractal
noise, rough on rocky stretches and smooth on sandy ones, and held still at ports
and shore towns. Here it is evaluated on a 1 m grid, but only in blocks along the
shore, and traced at sea level. Away from the shore the 50 m land polygons are
used unchanged, and the two are joined along the block edges.

Usage (after build_world.py; build_dem5.py is not needed but uses the same shore):
    python pipeline/build_coast_hd.py
    python pipeline/build_coast_hd.py --bbox -0.45 0.10 -0.40 0.13   # an area, for testing
    python pipeline/build_coast_hd.py --resolution 2                # coarser and faster
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import contourpy
import numpy as np
import shapely
import yaml
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse
from worldgen.detail import DEFAULTS, merge, shore_field
from worldgen.export import to_wgs84
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent
_S: dict = {}


def _init(dem, regions, cfg):
    _S["coarse"] = load_coarse(Path(dem), Path(regions), cfg["shore"]["calm_m"])
    _S["cfg"] = cfg
    _S["noise"] = Noise(cfg["seed"] + cfg["seed_offset"])


def trace_block(coarse, cfg, noise, bx0: float, by0: float, size: float, res: float) -> list[Polygon]:
    """Land inside one square block (north-west corner bx0, by0), traced at sea level."""
    n = round(size / res)
    # One extra pixel each side, so the traced land fills the block right to its edges.
    xs = bx0 + (np.arange(-1, n + 1) + 0.5) * res
    ys = by0 - (np.arange(-1, n + 1) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    base = coarse.sample(coarse.dem, xs, ys, order=3)
    field = shore_field(coarse, cfg, X, Y, xs, ys, base, noise)
    if (field > 0).all():
        return [box(bx0, by0 - size, bx0 + size, by0)]
    if (field <= 0).all():
        return []
    gen = contourpy.contour_generator(xs, ys[::-1], field[::-1], fill_type=contourpy.FillType.OuterOffset)
    points, offsets = gen.filled(0.0, 1e9)
    clip = box(bx0, by0 - size, bx0 + size, by0)
    out = []
    for pts, offs in zip(points, offsets):
        rings = [pts[offs[i]:offs[i + 1]] for i in range(len(offs) - 1)]
        poly = Polygon(rings[0], rings[1:]).buffer(0).intersection(clip)
        if not poly.is_empty:
            out.extend(poly.geoms if hasattr(poly, "geoms") else [poly])
    return [p for p in out if p.geom_type == "Polygon"]


def _run(job):
    bx0, by0, size, res = job
    polys = trace_block(_S["coarse"], _S["cfg"], _S["noise"], bx0, by0, size, res)
    return [p.wkb for p in polys]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "coast" / "coastline.geojson")
    parser.add_argument("--resolution", type=float, default=1.0, help="metres per pixel (default 1)")
    parser.add_argument("--block", type=float, default=1024.0, help="block side in metres")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    started = time.time()

    world_cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    cfg = merge(DEFAULTS, world_cfg.get("detail"))
    cfg["seed"] = world_cfg["seed"]
    coarse = load_coarse(args.dem, args.world / "regions.geojson", cfg["shore"]["calm_m"])
    sh = cfg["shore"]
    reach = 0.7 * (sh["rock_m"] + sh["rough_m"]) + 100  # how far the coast can move, plus a margin

    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))

    # Blocks along the shore, on a grid aligned with the height map.
    rows, cols = coarse.dem.shape
    x1, y1 = coarse.x0 + cols * coarse.res, coarse.y0 - rows * coarse.res
    size, jobs, boxes = args.block, [], []
    k = size / coarse.res
    for by0 in np.arange(coarse.y0, y1, -size):
        for bx0 in np.arange(coarse.x0, x1, size):
            blk = box(bx0, by0 - size, bx0 + size, by0)
            if area is not None and not area.intersects(blk):
                continue
            r0, c0 = int((coarse.y0 - by0) / coarse.res), int((bx0 - coarse.x0) / coarse.res)
            win = coarse.coast_dist[max(r0 - 1, 0):int(r0 + k + 1), max(c0 - 1, 0):int(c0 + k + 1)]
            if win.size and (np.abs(win) < reach).any():
                jobs.append((float(bx0), float(by0), size, args.resolution))
                boxes.append(blk)
    print(f"{len(jobs)} shore blocks of {size:g} m at {args.resolution:g} m per pixel", flush=True)

    workers = args.workers or cfg["workers"] or os.cpu_count() or 1
    pieces = []
    with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world / "regions.geojson"), cfg)) as pool:
        for i, out in enumerate(pool.imap_unordered(_run, jobs, chunksize=4), start=1):
            pieces.extend(shapely.from_wkb(out))
            if i % max(1, len(jobs) // 20) == 0 or i == len(jobs):
                print(f"  {i}/{len(jobs)} blocks, {time.time() - started:.0f}s", flush=True)

    # Away from the shore: the 50 m land, minus the shore blocks it's replaced in.
    land50 = []
    lp = args.world / "land.geojson"
    if lp.exists():
        from build_dem5 import to3857
        land50 = [to3857(shape(f["geometry"])) for f in json.loads(lp.read_text())["features"]]
    shore_zone = shapely.union_all(boxes) if boxes else Polygon()
    core = shapely.union_all(land50).difference(shore_zone) if land50 else Polygon()
    if area is not None:
        core = core.intersection(area)
    print(f"joining {len(pieces)} pieces ...", flush=True)
    land = shapely.union_all([*pieces, core], grid_size=0.001)
    parts = list(land.geoms) if isinstance(land, MultiPolygon) else [land] if not land.is_empty else []
    min_area = 4 * args.resolution**2  # drop specks smaller than a few pixels
    cleaned = []
    for p in parts:
        holes = [h for h in p.interiors if Polygon(h).area >= min_area]
        p = Polygon(p.exterior, holes).simplify(args.resolution * 0.25)
        if p.area >= min_area:
            cleaned.append(p)
    cleaned.sort(key=lambda p: -p.area)

    feats = []
    for i, p in enumerate(cleaned):
        kind = "island" if i == 0 else "islet"
        feats.append({
            "type": "Feature",
            "properties": {"id": f"coast_{i}", "kind": kind, "area_m2": round(p.area, 1)},
            "geometry": mapping(to_wgs84(p)),
            "tippecanoe": {"minzoom": 12 if p.area > 2e4 else 14},
        })
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":")))
    verts = sum(len(p.exterior.coords) + sum(len(h.coords) for h in p.interiors) for p in cleaned)
    length = sum(p.exterior.length for p in cleaned) / 1000
    print(f"wrote {args.out.name}: {len(feats)} land pieces ({len(feats) - 1} islets), "
          f"{verts:,} points, {length:,.0f} km of shore, {args.out.stat().st_size / 1e6:.1f} MB, "
          f"{time.time() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()

"""Lakes and rivers at 1 m (data/water/), with depth bands for a sea-like depth gradient.

The lake shore is its own continuous field (worldgen/lakes.py: lake_field), built the
same way as the coast's: the 50 m lake outline as a smooth signed distance, pushed in
and out by fractal noise, held still at river mouths, landings and lakeside towns. It
is evaluated at 1 m only in blocks along each shore and traced at the water line; the
lake interiors away from the shore come from the 50 m lakes unchanged.

Each lake is then cut into nested depth bands (the lake shrunk inward by 0, 6, 15, 30 ...
metres), each carrying the depth there, so the map can shade them from a pale shallow
shelf to deeper blue in the middle.

Rivers are built straight from their courses (worldgen/lakes.py: river_polygon): a
smoothed course with a width that varies along it, outlined at about 1 m, cut where they
enter a lake or the sea, and banded across like the lakes.

Outputs (tiled as water.pmtiles, z8-16):
    data/water/lakes.geojson        one polygon per lake: id, name, surface_m, area_km2, depth_m
    data/water/rivers.geojson       one water shape per river (z13+): id, order, catchment_km2
    data/water/water_depth.geojson  nested depth bands of lakes and rivers: of, band, depth_m

Usage (after build_world.py; after build_coast_hd.py if you have the 1 m coastline):
    python pipeline/build_water_hd.py
    python pipeline/build_water_hd.py --bbox -0.05 0.17 0.07 0.27   # an area, for testing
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
from rasterio.features import rasterize
from rasterio.transform import from_origin
from scipy.ndimage import distance_transform_edt
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse, smooth_shore_distance, to3857
from worldgen.detail import DEFAULTS as DETAIL_DEFAULTS
from worldgen.detail import merge
from worldgen.export import to_wgs84
from worldgen.lakes import DEFAULTS, depth_at, lake_field, max_depth, river_depth, river_polygon
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent
_S: dict = {}


def feats(path: Path):
    return json.loads(path.read_text())["features"] if path.exists() else []


def lake_fields(coarse, world: Path, c: dict):
    """The lakes' smooth signed distance (+ on land) and the calm field (0 = held still)."""
    res = coarse.res
    rows, cols = coarse.dem.shape
    tr = from_origin(coarse.x0, coarse.y0, res, res)

    def burn(geoms, **kw):
        return rasterize(geoms, out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8", **kw) > 0 \
            if geoms else np.zeros((rows, cols), bool)

    lakes = [to3857(shape(f["geometry"])) for f in feats(world / "lakes.geojson")]
    water = burn(lakes)
    land = ~water
    dist = (distance_transform_edt(land) - distance_transform_edt(water)) * res
    lake_sd = smooth_shore_distance(land, dist.astype(np.float32), res)
    # Held still near river mouths (rivers meeting a lake), landings and docks, lakeside towns.
    near_lake = shapely.union_all(lakes).buffer(200) if lakes else Polygon()
    mouths = [g.intersection(near_lake) for g in (to3857(shape(f["geometry"])) for f in feats(world / "rivers.geojson"))
              if g.intersects(near_lake)]
    stops = [to3857(shape(f["geometry"])).buffer(30) for f in feats(world / "stops.geojson")
             if f["properties"].get("kind") in ("ferry_landing", "river_dock")]
    towns = [to3857(shape(f["geometry"])) for f in feats(world / "footprints.geojson")]
    fixed = burn([g for g in mouths if not g.is_empty], all_touched=True) | burn(stops, all_touched=True) | burn(towns)
    d_fixed = distance_transform_edt(~fixed) * res
    calm = np.clip(d_fixed / c["calm_m"], 0.0, 1.0).astype(np.float32)
    return lake_sd.astype(np.float32), calm, lakes


def _init(dem, world, dcfg, c):
    coarse = load_coarse(Path(dem), Path(world) / "regions.geojson", dcfg["shore"]["calm_m"])
    _S["coarse"] = coarse
    _S["lake_sd"], _S["calm"], _ = lake_fields(coarse, Path(world), c)
    _S["dcfg"], _S["c"] = dcfg, c
    _S["noise"] = Noise(dcfg["seed"] + c["seed_offset"])


def trace_block(coarse, lake_sd, calm, dcfg, c, noise, bx0: float, by0: float, size: float, res: float):
    """Water inside one square block (north-west corner bx0, by0), traced at the water line."""
    n = round(size / res)
    xs = bx0 + (np.arange(-1, n + 1) + 0.5) * res
    ys = by0 - (np.arange(-1, n + 1) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    field = lake_field(coarse, lake_sd, calm, dcfg, c, X, Y, xs, ys, noise)
    if (field >= 0).all():
        return []
    clip = box(bx0, by0 - size, bx0 + size, by0)
    if (field < 0).all():
        return [clip]
    gen = contourpy.contour_generator(xs, ys[::-1], field[::-1], fill_type=contourpy.FillType.OuterOffset)
    points, offsets = gen.filled(-1e9, 0.0)
    out = []
    for pts, offs in zip(points, offsets):
        rings = [pts[offs[i]:offs[i + 1]] for i in range(len(offs) - 1)]
        poly = Polygon(rings[0], rings[1:]).buffer(0).intersection(clip)
        if not poly.is_empty:
            out.extend(poly.geoms if hasattr(poly, "geoms") else [poly])
    return [p for p in out if p.geom_type == "Polygon"]


def _run(job):
    bx0, by0, size, res = job
    polys = trace_block(_S["coarse"], _S["lake_sd"], _S["calm"], _S["dcfg"], _S["c"], _S["noise"],
                        bx0, by0, size, res)
    return [p.wkb for p in polys]


def depth_bands(lake: Polygon, deepest: float, c: dict) -> list[tuple[Polygon, int, float, float]]:
    """Nested bands: the lake shrunk inward by each inset, with the depth at that inset."""
    out = []
    simple = lake.simplify(1.0)
    for k, inset in enumerate(c["bands_m"]):
        g = simple if inset == 0 else simple.buffer(-inset, quad_segs=4)
        if g.is_empty or g.area < 50:
            break
        out.append((g, k, float(inset), round(depth_at(inset, deepest, c), 1)))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--coast", type=Path, default=ROOT / "data" / "coast")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "water")
    parser.add_argument("--resolution", type=float, default=1.0, help="metres per pixel (default 1)")
    parser.add_argument("--block", type=float, default=512.0, help="block side in metres")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    started = time.time()

    def log(msg):
        print(f"[{time.time() - started:5.0f}s] {msg}", flush=True)

    wc = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    dcfg = merge(DETAIL_DEFAULTS, wc.get("detail"))
    dcfg["seed"] = wc["seed"]
    c = merge(DEFAULTS, wc.get("lakes"))
    coarse = load_coarse(args.dem, args.world / "regions.geojson", dcfg["shore"]["calm_m"])
    lake_sd, _, lakes50 = lake_fields(coarse, args.world, c)
    props = [f["properties"] for f in feats(args.world / "lakes.geojson")]
    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))

    # Blocks along every lake shore.
    reach = 0.7 * (c["rock_m"] + c["rough_m"]) + 60
    size, jobs, boxes = args.block, [], []
    k = size / coarse.res
    for lake in lakes50:
        if area is not None and not lake.intersects(area):
            continue
        x0, y0, x1, y1 = lake.buffer(reach + size).bounds
        gx0 = coarse.x0 + np.floor((x0 - coarse.x0) / size) * size
        gy0 = coarse.y0 - np.floor((coarse.y0 - y1) / size) * size
        for by0 in np.arange(gy0, y0, -size):
            for bx0 in np.arange(gx0, x1, size):
                blk = box(bx0, by0 - size, bx0 + size, by0)
                r0, c0 = int((coarse.y0 - by0) / coarse.res), int((bx0 - coarse.x0) / coarse.res)
                win = lake_sd[max(r0 - 1, 0):int(r0 + k + 1), max(c0 - 1, 0):int(c0 + k + 1)]
                if win.size and (np.abs(win) < reach).any():
                    key = (round(bx0), round(by0))
                    if key not in {(round(j[0]), round(j[1])) for j in jobs[-200:]}:
                        jobs.append((float(bx0), float(by0), size, args.resolution))
                        boxes.append(blk)
    jobs = list(dict.fromkeys(jobs))
    boxes = [box(j[0], j[1] - j[2], j[0] + j[2], j[1]) for j in jobs]
    log(f"{len(jobs)} lake-shore blocks of {size:g} m at {args.resolution:g} m per pixel")

    workers = args.workers or dcfg["workers"] or os.cpu_count() or 1
    pieces = []
    with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world), dcfg, c)) as pool:
        for i, out in enumerate(pool.imap_unordered(_run, jobs, chunksize=2), start=1):
            pieces.extend(shapely.from_wkb(out))
            if i % max(1, len(jobs) // 10) == 0 or i == len(jobs):
                log(f"  {i}/{len(jobs)} blocks")

    shore_zone = shapely.union_all(boxes) if boxes else Polygon()
    core = shapely.union_all(lakes50).difference(shore_zone) if lakes50 else Polygon()
    water = shapely.union_all([*pieces, core], grid_size=0.001)
    parts = list(water.geoms) if isinstance(water, MultiPolygon) else [water] if not water.is_empty else []
    min_area = 4 * args.resolution**2

    # Give each piece of water to the 50 m lake it overlaps most; drop stray specks.
    tree = shapely.STRtree(lakes50)
    by_lake: dict[int, list[Polygon]] = {}
    for p in parts:
        if area is not None and not p.intersects(area):
            continue
        cand = tree.query(p)
        if len(cand) == 0:
            continue
        j = int(max(cand, key=lambda q: lakes50[q].intersection(p).area))
        holes = [h for h in p.interiors if Polygon(h).area >= min_area]
        p = Polygon(p.exterior, holes).simplify(args.resolution * 0.25)
        if p.area >= min_area:
            by_lake.setdefault(j, []).append(p)

    lake_feats, band_feats = [], []
    for j, polys in sorted(by_lake.items()):
        lake = shapely.union_all(polys)
        if lake.is_empty:
            continue
        pr = props[j] if j < len(props) else {}
        lid = pr.get("id", f"lake_{j}")
        deepest = max_depth(lake.area, c)
        lake_feats.append({"type": "Feature",
                           "properties": {"id": lid, "name": pr.get("name", ""), "surface_m": pr.get("surface_m"),
                                          "area_km2": round(lake.area / 1e6, 3), "depth_m": round(deepest, 1)},
                           "geometry": mapping(to_wgs84(lake)), "tippecanoe": {"minzoom": 8}})
        for g, band, inset, depth in depth_bands(lake, deepest, c):
            band_feats.append({"type": "Feature",
                               "properties": {"of": lid, "kind": "lake", "band": band, "depth_m": depth},
                               "geometry": mapping(to_wgs84(g)),
                               "tippecanoe": {"minzoom": 8 if inset >= 50 or band == 0 else 11}})
    log(f"{len(lake_feats)} lakes traced; building the rivers")

    # Rivers: water shapes with varying widths, cut at the lakes and the sea.
    lake_water = shapely.union_all([shape(f["geometry"]) for f in lake_feats]) if lake_feats else Polygon()
    lake_water = to3857(lake_water) if not lake_water.is_empty else lake_water
    coast = feats(args.coast / "coastline.geojson") or feats(args.world / "land.geojson")
    land = shapely.union_all([to3857(shape(f["geometry"])) for f in coast]) if coast else None
    mouth = c["rivers"]["mouth_m"]
    land_strict, lake_strict = land, lake_water  # the river's banks stop at the water's edge ...
    for g_ in (land_strict, lake_strict):
        if g_ is not None and not g_.is_empty:
            shapely.prepare(g_)
    if land is not None:  # ... but its water runs on a little way out to sea
        land = land.buffer(mouth["sea"], quad_segs=2) if area is None else \
            land.intersection(area.buffer(5000)).buffer(mouth["sea"], quad_segs=2)
        shapely.prepare(land)
    # In a lake, each river band runs on only until the lake is as deep as that band: the
    # shallow edges stop at the shore, the deep mid-channel carries furthest, so the river
    # tapers into the lake and fades into its depth shading.
    lake_list = [(to3857(shape(f["geometry"])), f["properties"]["depth_m"]) for f in lake_feats]
    inset_cache: dict = {}

    def lake_reach(depth: float):
        """Water a river band of this depth may occupy inside the lakes (a ring at the shore)."""
        key = round(depth, 2)
        if key not in inset_cache:
            rings = []
            for lk, deepest in lake_list:
                if depth <= 0 or depth >= deepest:
                    ins = 0.0 if depth <= 0 else mouth["lake"]
                else:
                    ins = min(mouth["lake"], -c["depth"]["shelf_m"] * np.log(1 - depth / deepest))
                if ins > 0.5:
                    rings.append(lk.difference(lk.buffer(-ins, quad_segs=2)))
            g_ = shapely.union_all(rings) if rings else Polygon()
            shapely.prepare(g_)
            inset_cache[key] = g_
        return inset_cache[key]
    rnoise = Noise(dcfg["seed"] + c["seed_offset"] + 1)
    river_feats = []
    for f in feats(args.world / "rivers.geojson"):
        pr = f["properties"]
        line = to3857(shape(f["geometry"]))
        if line.geom_type != "LineString" or (area is not None and not line.intersects(area)):
            continue
        order, catch = int(pr.get("order") or 1), float(pr.get("catchment_km2") or 1)
        a, b = line.coords[0], line.coords[-1]
        z = coarse.sample(coarse.dem, np.array([a[0], b[0]]), np.array([a[1], b[1]]))
        src = 0 if z[0, 0] >= z[1, 1] else -1  # the higher end is the source
        whole = None
        for k, inset in enumerate(c["rivers"]["bands"]):
            g = river_polygon(line, order, catch, src, rnoise, c, inset)
            depth = round(river_depth(order, inset, c), 2)
            if land is not None and not land.contains(g):
                g = g.intersection(land)
            if not lake_strict.is_empty and lake_strict.intersects(g):
                g = g.difference(lake_strict).union(g.intersection(lake_reach(depth)))
            if g.is_empty:
                break
            if k == 0:
                whole = g
                banks = g
                if land_strict is not None and not land_strict.contains(banks):
                    banks = banks.intersection(land_strict)
                if not lake_strict.is_empty and lake_strict.intersects(banks):
                    banks = banks.difference(lake_strict)
                if not banks.is_empty:
                    river_feats.append({"type": "Feature",
                                        "properties": {"id": pr.get("id"), "order": order, "catchment_km2": catch},
                                        "geometry": mapping(to_wgs84(banks)), "tippecanoe": {"minzoom": 13}})
            band_feats.append({"type": "Feature",
                               "properties": {"of": pr.get("id"), "kind": "river", "band": k, "depth_m": depth},
                               "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 13}})
        if whole is None:
            continue
    args.out.mkdir(parents=True, exist_ok=True)
    for name, fs in (("lakes", lake_feats), ("rivers", river_feats), ("water_depth", band_feats)):
        (args.out / f"{name}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": fs},
                                                             separators=(",", ":")))
    shore = sum(to3857(shape(f["geometry"])).length for f in lake_feats) / 1000
    log(f"wrote {len(lake_feats)} lakes ({shore:.0f} km of shore), {len(river_feats)} rivers and "
        f"{len(band_feats)} depth bands")


if __name__ == "__main__":
    main()

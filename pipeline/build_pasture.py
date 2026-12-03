"""Sheep country for the pasture districts (data/pasture/): dry stone walls, field barns,
shepherds' huts, sheepfolds and fell land cover. Rules: worldgen/pasture.py.

Run after build_world.py, and after build_forest.py and build_farmland.py if you have
them: walls stop at the woods and at the farm patches.

Outputs:
    data/pasture/walls.geojson      wall lines: fell (head-dyke), field, lane, fellside, fold
    data/pasture/buildings.geojson  small square grey buildings: barn, hut
    data/pasture/landcover5.tif     land cover per 5 m pixel (1 in-bye, 2 rough grazing,
                                    3 bracken, 4 heather, 5 rushes, 6 scree; 0 elsewhere)

Usage:
    python pipeline/build_pasture.py
    python pipeline/build_pasture.py --bbox 0.14 0.24 0.33 0.52     # one area, for previews
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import contourpy
import numpy as np
import rasterio
import shapely
import yaml
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, gaussian_filter
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box, mapping, shape
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse, to3857
from worldgen.detail import DEFAULTS as DETAIL_DEFAULTS
from worldgen.detail import merge
from worldgen.export import to_wgs84
from worldgen.noise import Noise
from worldgen.pasture import (
    DEFAULTS,
    PastureFields,
    bracken_noise,
    common_noise,
    cover_block,
    enclosure_noise,
    field_spacing,
    heather_noise,
    sample_seeds,
    square,
    warp_geom,
)

ROOT = Path(__file__).resolve().parent.parent


def feats(path: Path):
    return json.loads(path.read_text())["features"] if path.exists() else []


# --- pre-pass at 50 m ------------------------------------------------------------------
def prepass(coarse, world: Path, forest_dir: Path, dcfg, c, log, farm_dir: Path | None = None):
    res = coarse.res
    rows, cols = coarse.dem.shape
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    regions = feats(world / "regions.geojson")
    reg_geoms = [to3857(shape(f["geometry"])) for f in regions]
    district = rasterize([(g, i + 1) for i, g in enumerate(reg_geoms)], out_shape=(rows, cols),
                         transform=tr, fill=0, dtype="int16").astype(np.int16) - 1
    ids = [i for i, f in enumerate(regions) if f["properties"].get("terrain") == c["terrain"]]

    def burn(geoms, **kw):
        return rasterize(geoms, out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8", **kw) > 0 \
            if geoms else np.zeros((rows, cols), bool)

    rivers = [to3857(shape(f["geometry"])) for f in feats(world / "rivers.geojson")]
    lakes = [to3857(shape(f["geometry"])) for f in feats(world / "lakes.geojson")]
    towns = [to3857(shape(f["geometry"])) for f in feats(world / "footprints.geojson")]
    forests = [to3857(shape(f["geometry"])) for f in feats(forest_dir / "forests.geojson")]
    farms = [to3857(shape(f["geometry"])) for f in feats(farm_dir / "fields.geojson")] if farm_dir else []
    farm_mask = burn(farms)
    forests = forests + farms  # walls, huts and enclosure all stop at woods and farm patches alike
    d_river = distance_transform_edt(~burn(rivers, all_touched=True)) * res
    d_town = distance_transform_edt(~burn(towns)) * res
    blocked = burn(lakes) | burn(forests) | (coarse.shore_sd < 20)

    # Height within each district, 0 (valley floor) .. 1 (top), and "valley-ness".
    height = np.zeros((rows, cols), np.float32)
    for i in ids:
        m = district == i
        lo, hi = np.percentile(coarse.dem[m], [5, 95])
        height[m] = np.clip((coarse.dem[m] - lo) / max(hi - lo, 1), 0, 1)
    rel = coarse.dem - gaussian_filter(coarse.dem, c["relief_sigma_m"] / res)

    xs = coarse.x0 + (np.arange(cols) + 0.5) * res
    ys = coarse.y0 - (np.arange(rows) + 0.5) * res
    noise = Noise(dcfg["seed"] + c["cover"]["seed_offset"])
    in_p = np.isin(district, ids)
    rr, cc = np.nonzero(in_p)
    X, Y = xs[cc], ys[rr]
    E = np.full((rows, cols), -9.0, np.float32)
    E[rr, cc] = (-rel[rr, cc] / 40 - d_river[rr, cc] / 2500 - d_town[rr, cc] / 3000 - 0.8 * height[rr, cc]
                 + enclosure_noise(noise, X, Y, c))
    # Open commons and hay meadows: knock holes in the low ground, so not every valley is walled.
    o = c["open_lowland"]
    E[rr, cc] -= o["strength"] * np.clip(common_noise(noise, X, Y, c), 0, None) / 0.3 * (height[rr, cc] < o["max_height"])
    E[d_town < c["town_buffer_m"]] = -9.0
    E[blocked] = -9.0

    # Threshold per district: wall about enclosed_share of it.
    tmap = np.zeros((rows, cols), np.float32)
    for i in ids:
        m = (district == i) & ~blocked
        t = float(np.quantile(E[m], 1 - c["enclosed_share"] * (district == i).sum() / max(m.sum(), 1)))
        tmap[district == i] = t
    num = gaussian_filter(tmap * in_p, 4)
    den = gaussian_filter(in_p.astype(np.float32), 4)
    t_s = np.where(den > 1e-3, num / np.maximum(den, 1e-3), 0)
    enclosure = np.where(in_p & ~blocked, E - t_s, -9.0).astype(np.float32)

    # Heather on the high, dry tops; bracken on about bracken_share of the district.
    open_fell = in_p & (enclosure <= 0) & ~blocked
    hscore = heather_noise(noise, X, Y) + 0.5 * height[rr, cc]
    H = np.full((rows, cols), -9.0, np.float32)
    H[rr, cc] = hscore
    heather_t = float(np.quantile(H[open_fell], 1 - c["heather_share"])) if open_fell.any() else 9.0
    lo, hi = c["cover"]["bracken_band"]
    band = np.clip(1 - np.abs(height - (lo + hi) / 2) / ((hi - lo) / 2), 0, 1)
    B = np.full((rows, cols), -9.0, np.float32)
    B[rr, cc] = bracken_noise(noise, X, Y) + 0.6 * band[rr, cc]
    target = c["bracken_share"] * in_p.sum()
    vals = np.sort(B[open_fell])[::-1]
    bracken_t = float(vals[min(int(target), len(vals) - 1)]) if len(vals) else 9.0

    pasture_w = gaussian_filter(in_p.astype(np.float32), 1.0)

    # The desert edge: parching inside the pasture, tufts bleeding out over the sand.
    de = c["desert_edge"]
    desert_ids = [i for i, f in enumerate(regions) if f["properties"].get("terrain") == "desert"]
    in_d = np.isin(district, desert_ids)
    if in_d.any():
        d_des = distance_transform_edt(~in_d) * res
        d_past = distance_transform_edt(~in_p) * res
        dry = np.where(in_p, np.clip(1 - d_des / de["fade_m"], 0, 1), 0).astype(np.float32)
        bleed = np.where(in_d, np.clip(1 - d_past / de["bleed_m"], 0, 1), 0).astype(np.float32)
    else:
        dry = bleed = np.zeros((rows, cols), np.float32)
    pf = PastureFields(enclosure=enclosure, height=height, pasture=pasture_w, dry=dry, bleed=bleed, d_town=d_town,
                       bracken_t=bracken_t, heather_t=heather_t,
                       farm=gaussian_filter(farm_mask.astype(np.float32), 0.6) if farms else None)
    for i in ids:
        m = district == i
        log(f"  {regions[i]['properties'].get('name')}: {100 * (enclosure[m] > 0).mean():.0f}% walled")
    ctx = {"regions": regions, "reg_geoms": reg_geoms, "ids": ids, "district": district, "rivers": rivers,
           "lakes": lakes, "towns": towns, "forests": forests, "d_town": d_town, "tr": tr}
    return pf, ctx


# --- vectors ------------------------------------------------------------------------------------
def build_vectors(coarse, pf, ctx, world: Path, coast_dir: Path, dcfg, c, area, log):
    res = coarse.res
    rng = np.random.default_rng(dcfg["seed"] + 101)
    noise = Noise(dcfg["seed"] + 202)
    xs = coarse.x0 + (np.arange(pf.enclosure.shape[1]) + 0.5) * res
    ys = coarse.y0 - (np.arange(pf.enclosure.shape[0]) + 0.5) * res
    wcfg = c["walls"]

    lanes = [(to3857(shape(f["geometry"])), f["properties"]["class"]) for f in feats(world / "roads.geojson")
             if f["properties"].get("class") in wcfg["lane_half_m"]]
    coast = feats(coast_dir / "coastline.geojson") or feats(world / "land.geojson")
    land = shapely.union_all([to3857(shape(f["geometry"])) for f in coast]).buffer(-wcfg["shore_gap_m"])
    river_gap = shapely.union_all([g.buffer(wcfg["river_gap_m"]) for g in ctx["rivers"]]) if ctx["rivers"] else Polygon()
    lake_gap = shapely.union_all([g.buffer(wcfg["lake_gap_m"]) for g in ctx["lakes"]]) if ctx["lakes"] else Polygon()
    forests = shapely.union_all(ctx["forests"]) if ctx["forests"] else Polygon()
    towns = shapely.union_all(ctx["towns"]).buffer(c["town_buffer_m"]) if ctx["towns"] else Polygon()
    lane_tree = STRtree([g for g, _ in lanes]) if lanes else None

    def nearest_px(x, y, arr):
        r = int(np.clip((coarse.y0 - y) // res, 0, arr.shape[0] - 1))
        cc = int(np.clip((x - coarse.x0) // res, 0, arr.shape[1] - 1))
        return arr[r, cc]

    walls, buildings = [], []
    gy, gx = np.gradient(coarse.dem, res)
    for i in ctx["ids"]:
        dgeom = ctx["reg_geoms"][i]
        if area is not None and not dgeom.intersects(area):
            continue
        name = ctx["regions"][i]["properties"].get("name")
        # Walled land: contour of the enclosure field inside this district.
        m = ctx["district"] == i
        r0, r1 = np.nonzero(m.any(1))[0][[0, -1]]
        c0, c1 = np.nonzero(m.any(0))[0][[0, -1]]
        sub = np.where(m, pf.enclosure, -9.0)[r0 - 1:r1 + 2, c0 - 1:c1 + 2]
        sx, sy = xs[c0 - 1:c1 + 2], ys[r0 - 1:r1 + 2]
        gen = contourpy.contour_generator(sx, sy[::-1], sub[::-1], fill_type=contourpy.FillType.OuterOffset)
        pts, offs = gen.filled(0.0, 1e9)
        polys = []
        for p, o in zip(pts, offs):
            rings = [p[o[k]:o[k + 1]] for k in range(len(o) - 1)]
            q = Polygon(rings[0], [r for r in rings[1:] if len(r) >= 4]).buffer(0)
            if q.area > 4e4:
                polys.append(q)
        if not polys:
            continue
        enclosed = shapely.union_all(polys).intersection(dgeom)
        if area is not None:
            enclosed = enclosed.intersection(area.buffer(2000))
        if enclosed.is_empty:
            continue

        # Field centres: close together near towns and low down, far apart higher up.
        def spacing_at(x, y):
            u = 0.6 * nearest_px(x, y, pf.height) + 0.4 * min(nearest_px(x, y, ctx["d_town"]) / 3000, 1)
            u = float(np.clip(u + 0.15 * noise.fbm(np.array([x / 2000]), np.array([y / 2000]), 2)[0], 0, 1))
            return field_spacing(u, c, rng)

        seeds = sample_seeds(enclosed, spacing_at, rng, c["field"]["small_m"] * 0.6)
        if len(seeds) < 2:
            continue
        cells = shapely.voronoi_polygons(MultiPoint(seeds), extend_to=enclosed.envelope.buffer(500))
        cells = [g.intersection(enclosed) for g in cells.geoms]
        cells = [g for g in cells if not g.is_empty and g.area > 1]
        # Merge some neighbours into larger, irregular blocks.
        tree = STRtree(cells)
        used, merged = set(), []
        for k, cell in enumerate(cells):
            if k in used:
                continue
            used.add(k)
            if rng.random() < c["field"]["merge"]:
                for j in tree.query(cell, predicate="touches"):
                    if j not in used:
                        cell = cell.union(cells[j])
                        used.add(int(j))
                        break
            merged.append(cell)

        # Wandering walls; the exclusions (streams, lakes, woods, villages, lanes, shore) cut them.
        warped_enclosed = warp_geom(enclosed, noise, c)
        near_lanes = [lanes[j] for j in lane_tree.query(enclosed.buffer(50))] if lane_tree is not None else []
        lane_cut = shapely.union_all([g.buffer(wcfg["lane_half_m"][k], cap_style="flat") for g, k in near_lanes]) \
            if near_lanes else Polygon()
        cut = shapely.union_all([river_gap, lake_gap, forests, towns, lane_cut])
        keep = warped_enclosed.intersection(land).difference(cut)
        fields = []
        for cell in merged:
            f = warp_geom(cell, noise, c).intersection(keep)
            for q in getattr(f, "geoms", [f]):
                if q.geom_type == "Polygon" and q.area >= c["field"]["min_area_m2"]:
                    fields.append(q)

        gaps = shapely.union_all([river_gap.buffer(2), lake_gap, towns, land.boundary.buffer(1)])
        fell = warped_enclosed.boundary.intersection(land).difference(shapely.union_all([gaps, forests, lane_cut]))
        lane_walls = lane_cut.boundary.intersection(warped_enclosed).difference(gaps) if not lane_cut.is_empty \
            else Polygon()
        inner = shapely.union_all([q.boundary for q in fields]).difference(
            shapely.union_all([fell.buffer(0.6), lane_walls.buffer(0.6) if not lane_walls.is_empty else Polygon(),
                               gaps]))
        for kind, geom in (("fell", fell), ("lane", lane_walls), ("field", inner)):
            geom = shapely.line_merge(geom) if geom.geom_type in ("MultiLineString",) else geom
            for g in getattr(geom, "geoms", [geom]):
                if g.geom_type == "LineString" and g.length > 8:
                    walls.append((g, kind, name))

        # A few walls straight up the fellside from the fell wall.
        outer = warped_enclosed.boundary
        lo, hi = wcfg["fellside_m"]
        for _ in range(wcfg["fellside"]):
            if outer.length == 0:
                break
            p = outer.interpolate(rng.random() * outer.length)
            target = rng.uniform(lo, hi)
            pts_, x, y, run = [(p.x, p.y)], p.x, p.y, 0.0
            while run < target:
                ddx, ddy = nearest_px(x, y, gx), nearest_px(x, y, gy)
                n = math.hypot(ddx, ddy)
                if n < 1e-4:
                    break
                x, y = x + 25 * ddx / n, y - 25 * ddy / n  # uphill (rows run north to south)
                if not dgeom.contains(Point(x, y)) or forests.contains(Point(x, y)):
                    break
                pts_.append((x, y))
                run += 25
            if len(pts_) > 4:
                line = warp_geom(LineString(pts_), noise, c).difference(gaps)
                for g in getattr(line, "geoms", [line]):
                    if g.geom_type == "LineString" and g.length > 50:
                        walls.append((g, "fellside", name))

        # Field barns: one per fields_per_barn fields, at a field corner, square to its wall.
        b = c["barns"]
        for q in fields:
            if q.area < 5000 or rng.random() > 1 / rng.uniform(*b["fields_per_barn"]):
                continue
            ring = list(q.exterior.coords)[:-1]
            k = int(rng.integers(len(ring)))
            (x1, y1), (x2, y2) = ring[k], ring[(k + 1) % len(ring)]
            ang = math.atan2(y2 - y1, x2 - x1)
            size = rng.uniform(*b["size_m"])
            cen = q.centroid
            vx, vy = cen.x - x1, cen.y - y1
            dist = math.hypot(vx, vy) or 1
            off = size * 0.8 + 3
            sq = square(x1 + vx / dist * off, y1 + vy / dist * off, size, ang)
            if q.contains(sq):
                buildings.append((sq, "barn", name))

        # Shepherds' huts out on the open fell, many with a sheepfold beside them.
        hcfg = c["huts"]
        fell_land = dgeom.intersection(land).difference(shapely.union_all([warped_enclosed, forests, lake_gap, towns]))
        if area is not None:
            fell_land = fell_land.intersection(area)
        n_huts = round(hcfg["per_km2"] * fell_land.area / 1e6)
        minx, miny, maxx, maxy = fell_land.bounds if not fell_land.is_empty else (0, 0, 0, 0)
        tries = 0
        placed = 0
        while placed < n_huts and tries < n_huts * 40:
            tries += 1
            x, y = rng.uniform(minx, maxx), rng.uniform(miny, maxy)
            if not fell_land.contains(Point(x, y)):
                continue
            if math.hypot(nearest_px(x, y, gx), nearest_px(x, y, gy)) > hcfg["max_slope"]:
                continue
            if river_gap.distance(Point(x, y)) < hcfg["river_gap_m"]:
                continue
            size = rng.uniform(*hcfg["size_m"])
            buildings.append((square(x, y, size, rng.uniform(0, math.pi / 2)), "hut", name))
            if rng.random() < hcfg["fold_share"]:
                a = rng.uniform(0, 2 * math.pi)
                rad = rng.uniform(*hcfg["fold_radius_m"])
                d = size / 2 + rad + 3
                ring = Point(x + d * math.cos(a), y + d * math.sin(a)).buffer(rad, quad_segs=6).exterior
                walls.append((LineString(ring.coords), "fold", name))
            placed += 1
        log(f"  {name}: {len(fields)} fields, {sum(1 for b_ in buildings if b_[2] == name and b_[1] == 'barn')} barns, "
            f"{placed} huts")
    return walls, buildings


# --- land cover blocks ------------------------------------------------------------------------
_S: dict = {}


def _init(dem, world, dcfg, c, pf):
    _S["coarse"] = load_coarse(Path(dem), Path(world) / "regions.geojson", dcfg["shore"]["calm_m"])
    rivers = [(to3857(shape(f["geometry"])), 1) for f in feats(Path(world) / "rivers.geojson")]
    _S["rivers"] = rivers
    _S["tree"] = STRtree([g for g, _ in rivers]) if rivers else None
    _S["dcfg"], _S["c"], _S["pf"] = dcfg, c, pf


def _run(job):
    i, j, x0, y0, w, h = job
    res, m = _S["dcfg"]["resolution_m"], 64
    bx0, by0, W, H = x0 - m * res, y0 + m * res, w + 2 * m, h + 2 * m
    rv = [_S["rivers"][k] for k in _S["tree"].query(box(bx0, by0 - H * res, bx0 + W * res, by0))] \
        if _S["tree"] is not None else []
    out = cover_block(_S["coarse"], _S["pf"], rv, _S["dcfg"], _S["c"], bx0, by0, W, H)
    return i, j, out[m:m + h, m:m + w]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--forest", type=Path, default=ROOT / "data" / "forest")
    parser.add_argument("--coast", type=Path, default=ROOT / "data" / "coast")
    parser.add_argument("--farmland", type=Path, default=ROOT / "data" / "farmland")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "pasture")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    started = time.time()

    def log(msg):
        print(f"[{time.time() - started:5.0f}s] {msg}", flush=True)

    wc = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    dcfg = merge(DETAIL_DEFAULTS, wc.get("detail"))
    dcfg["seed"] = wc["seed"]
    c = merge(DEFAULTS, wc.get("pasture"))
    coarse = load_coarse(args.dem, args.world / "regions.geojson", dcfg["shore"]["calm_m"])
    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    log("pre-pass")
    pf, ctx = prepass(coarse, args.world, args.forest, dcfg, c, log, args.farmland)
    log("walls, fields, barns and huts")
    walls, buildings = build_vectors(coarse, pf, ctx, args.world, args.coast, dcfg, c, area, log)
    if area is not None:
        walls = [(g.intersection(area), k, n) for g, k, n in walls if g.intersects(area)]
        buildings = [(g, k, n) for g, k, n in buildings if area.contains(g)]

    args.out.mkdir(parents=True, exist_ok=True)
    zoom = {"fell": 13, "fellside": 13, "lane": 14, "field": 14, "fold": 14}
    wf = []
    for k, (g, kind, name) in enumerate(walls):
        for part in getattr(g, "geoms", [g]):
            if part.geom_type == "LineString" and part.length > 4:
                wf.append({"type": "Feature", "properties": {"id": f"wall_{k}", "kind": kind, "district": name},
                           "geometry": mapping(to_wgs84(part)), "tippecanoe": {"minzoom": zoom[kind]}})
    bf = [{"type": "Feature", "properties": {"id": f"building_{k}", "kind": kind, "district": name},
           "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 14}}
          for k, (g, kind, name) in enumerate(buildings)]
    for fname, fs in (("walls", wf), ("buildings", bf)):
        (args.out / f"{fname}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": fs},
                                                               separators=(",", ":")))
    km = sum(g.length for g, _, _ in walls) / 1000
    log(f"wrote {len(wf)} walls ({km:.0f} km) and {len(bf)} buildings")

    # Land cover at 5 m, in blocks, over the pasture districts only.
    res, B = float(dcfg["resolution_m"]), int(dcfg["block_px"])
    ratio = round(coarse.res / res)
    rows, cols = coarse.dem.shape[0] * ratio, coarse.dem.shape[1] * ratio
    jobs = []
    for i in range(0, rows, B):
        for j in range(0, cols, B):
            h, w = min(B, rows - i), min(B, cols - j)
            bx0, by0 = coarse.x0 + j * res, coarse.y0 - i * res
            if area is not None and not area.intersects(box(bx0, by0 - h * res, bx0 + w * res, by0)):
                continue
            win = pf.pasture[i // ratio:(i + h) // ratio + 1, j // ratio:(j + w) // ratio + 1]
            if (win > 0.5).any():
                jobs.append((i // B, j // B, bx0, by0, w, h))
    log(f"land cover: {len(jobs)} blocks")
    profile = {"driver": "GTiff", "width": cols, "height": rows, "count": 1, "dtype": "uint8",
               "crs": "EPSG:3857", "transform": from_origin(coarse.x0, coarse.y0, res, res), "nodata": 0,
               "tiled": True, "blockxsize": 512, "blockysize": 512, "compress": "deflate",
               "BIGTIFF": "YES", "SPARSE_OK": "TRUE"}
    tif = args.out / "landcover5.tif"
    counts = np.zeros(9, np.int64)
    workers = args.workers or dcfg["workers"] or os.cpu_count() or 1
    with rasterio.open(tif, "w", **profile) as dst:
        dst.update_tags(1, values="1 in-bye, 2 rough grazing, 3 bracken, 4 heather, 5 rushes, 6 scree, 7 parched, 8 open meadow")
        with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world), dcfg, c, pf)) as pool:
            for n, (i, j, arr) in enumerate(pool.imap_unordered(_run, jobs), start=1):
                dst.write(arr, 1, window=Window(j * B, i * B, arr.shape[1], arr.shape[0]))
                counts += np.bincount(arr.ravel(), minlength=9)[:9]
                if n % max(1, len(jobs) // 10) == 0 or n == len(jobs):
                    log(f"  {n}/{len(jobs)} blocks")
    with rasterio.open(tif, "r+") as dst:
        dst.build_overviews([2, 4, 8, 16, 32, 64, 128], Resampling.mode)
    tot = max(counts[1:].sum(), 1)
    log("land cover: " + ", ".join(f"{name} {100 * counts[k] / tot:.0f}%" for k, name in
                                   ((1, "in-bye"), (2, "rough"), (3, "bracken"), (4, "heather"), (5, "rushes"),
                                    (6, "scree"), (7, "parched"), (8, "open meadow"))))


if __name__ == "__main__":
    main()

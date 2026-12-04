"""Brick country for the hills districts (data/brick/, data/brickworks/). Rules: worldgen/brick.py.

Run after build_world.py, build_forest.py and build_farmland.py (works and pits keep off
the woods and farm patches).

Outputs (data/brickworks/ is tiled as brickworks.pmtiles; data/brick/ is not):
    data/brickworks/buildings.geojson  kilns (body and mouth), drying sheds, chimneys
    data/brickworks/tracks.geojson     quarry tracks down to the roads
    data/brickworks/smoke.geojson      firing kilns (points, z16)
    data/brick/sites.geojson           quarries, spoil heaps, clay pits (working or flooded), works yards
    data/brick/brick5.tif              band 1: land cover class per 5 m pixel (see CLASS_NAMES)
                                       band 2: quarry bench direction in degrees (255 = none)

Usage:
    python pipeline/build_brick.py
    python pipeline/build_brick.py --bbox -0.15 -0.36 0.16 -0.12     # Silford Brickhills only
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

import numpy as np
import rasterio
import shapely
import yaml
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, gaussian_filter
from shapely.geometry import LineString, Point, box, mapping, shape
from shapely.ops import nearest_points
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse, polygons_3857, safe_union, to3857
from worldgen.brick import (
    CLASS_NAMES,
    CLAY,
    DEFAULTS,
    POND,
    QUARRY,
    REEDS,
    SPOIL,
    YARD,
    BrickFields,
    blob,
    cover_block,
    pit_water,
    tor_noise,
    unit_name,
)
from worldgen.detail import DEFAULTS as DETAIL_DEFAULTS
from worldgen.detail import merge
from worldgen.export import to_wgs84
from worldgen.farmland import rect
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent


def feats(path: Path):
    return json.loads(path.read_text())["features"] if path.exists() else []


def prepass(coarse, world: Path, c, dcfg, log):
    res = coarse.res
    rows, cols = coarse.dem.shape
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    regions = feats(world / "regions.geojson")
    reg = [to3857(shape(f["geometry"])) for f in regions]
    district = rasterize([(g, i + 1) for i, g in enumerate(reg)], out_shape=(rows, cols), transform=tr, fill=0,
                         dtype="int16").astype(np.int16) - 1
    ids = [i for i, f in enumerate(regions) if f["properties"].get("terrain") == c["terrain"]]
    towns = [to3857(shape(f["geometry"])) for f in feats(world / "footprints.geojson")]
    tmask = rasterize([(g, 1) for g in towns], out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8") > 0
    d_town = (distance_transform_edt(~tmask) * res).astype(np.float32)
    in_h = np.isin(district, ids)
    height = np.zeros((rows, cols), np.float32)
    for i in ids:
        m = district == i
        lo, hi = np.percentile(coarse.dem[m], [5, 95])
        height[m] = np.clip((coarse.dem[m] - lo) / max(hi - lo, 1), 0, 1)
    height = gaussian_filter(height, 1.0)
    # Tors: the knobbliest hilltops, tor_share of each district.
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    xs = coarse.x0 + (np.arange(cols) + 0.5) * res
    ys = coarse.y0 - (np.arange(rows) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    knoll = coarse.dem - gaussian_filter(coarse.dem, 600 / res)
    score = height * 1.4 + np.clip(knoll, 0, None) / 12 + 0.6 * tor_noise(noise, X, Y)
    tor = np.full((rows, cols), -9.0, np.float32)
    for i in ids:
        m = (district == i) & (d_town > 300)
        if m.any():
            t = float(np.quantile(score[m], 1 - c["tor_share"] * (district == i).sum() / m.sum()))
            tor[m] = score[m] - t
    gy, gx = np.gradient(coarse.dem, res)
    bf = BrickFields(weight=gaussian_filter(in_h.astype(np.float32), 1.0), height=height, tor=tor, d_town=d_town,
                     slope=np.hypot(gx, gy).astype(np.float32))
    return bf, {"regions": regions, "reg": reg, "ids": ids, "district": district, "slope": np.hypot(gx, gy),
                "gx": gx, "gy": gy, "d_town": d_town}


def build_vectors(coarse, bf, ctx, world: Path, forest_dir: Path, farm_dir: Path, c, dcfg, area, log):
    res = coarse.res
    rng = np.random.default_rng(dcfg["seed"] + 505)
    noise = Noise(dcfg["seed"] + 606)

    def px(arr, x, y):
        r = int(np.clip((coarse.y0 - y) // res, 0, arr.shape[0] - 1))
        k = int(np.clip((x - coarse.x0) // res, 0, arr.shape[1] - 1))
        return arr[r, k]

    roads = [to3857(shape(f["geometry"])) for f in feats(world / "roads.geojson")
             if f["properties"].get("class") in ("kings_road", "major_road", "minor_road")]
    road_u = safe_union(roads)
    rivers = [to3857(shape(f["geometry"])) for f in feats(world / "rivers.geojson")]
    river_u = safe_union(rivers)
    lakes = safe_union(polygons_3857(feats(world / "lakes.geojson")))
    blocked = safe_union([lakes.buffer(30), safe_union(polygons_3857(feats(forest_dir / "forests.geojson"))),
                          safe_union(polygons_3857(feats(farm_dir / "fields.geojson"))),
                          river_u.buffer(20)])
    shapely.prepare(blocked)
    towns = [(to3857(shape(f["geometry"])), f["properties"]) for f in feats(world / "footprints.geojson")]
    settle = feats(world / "settlements.geojson")

    sites, buildings, tracks, smoke, units = [], [], [], [], []
    taken: list = []

    def free(g, gap=40):
        return not (blocked.intersects(g) or any(g.distance(t) < gap for t in taken))

    SIZES = {"quarry_office": (18, 12), "cutting_shed": (36, 16), "store": (14, 10), "crane_base": (8, 8),
             "pit_house": (18, 12), "engine_house": (14, 14), "drying_shed": (30, 12), "ruin": (16, 10)}
    town_u = safe_union([g for g, _ in towns])

    def site_buildings(entrance, road_pt, kinds, site):
        """Small buildings just outside a working's entrance, either side of its track."""
        ex, ey = entrance
        rx, ry = road_pt
        dx, dy = rx - ex, ry - ey
        dn = math.hypot(dx, dy) or 1
        dx, dy = dx / dn, dy / dn  # towards the road
        th = math.atan2(dy, dx)
        placed_here = []
        ring = site.exterior
        s0 = ring.project(Point(ex, ey))
        cx, cy = site.centroid.coords[0]

        def spots(w_, h_):
            # Beside the track first, then round the rim either side of the entrance.
            for along in (14, 30, 46, 62):
                for side in (1, -1):
                    yield (ex + dx * (along + w_ / 2) - dy * side * (h_ / 2 + 7),
                           ey + dy * (along + w_ / 2) + dx * side * (h_ / 2 + 7), th)
            for off in (25, -25, 50, -50, 80, -80, 115, -115):
                rp = ring.interpolate((s0 + off) % ring.length)
                ox, oy = rp.x - cx, rp.y - cy
                on = math.hypot(ox, oy) or 1
                ox, oy = ox / on, oy / on
                d = h_ / 2 + 10
                yield rp.x + ox * d, rp.y + oy * d, math.atan2(-ox, oy)

        for kind in kinds:
            w_, h_ = SIZES[kind]
            for bx, by, ang in spots(w_, h_):
                b = rect(bx, by, w_, h_, ang)
                if (not b.buffer(4).intersects(site) and not blocked.intersects(b)
                        and not road_u.buffer(6).intersects(b) and not any(b.buffer(4).intersects(o) for o in placed_here)):
                    buildings.append((b, kind, current[0]))
                    placed_here.append(b)
                    break
        # The workers walk in: a footpath across the fields to the nearest settlement.
        if town_u.is_empty:
            return
        tp = nearest_points(Point(ex, ey), town_u)[1]
        if 150 < tp.distance(Point(ex, ey)) < 3000:
            ln = shapely.segmentize(LineString([(ex, ey), tp.coords[0]]), 80)
            pts = np.asarray(ln.coords)
            if len(pts) > 2:
                pts[1:-1] += rng.normal(0, 18, (len(pts) - 2, 2))
            tracks.append((LineString(pts), current[0], "footpath"))

    current = [""]
    for i in ctx["ids"]:
        dg = ctx["reg"][i]
        if area is not None and not dg.intersects(area):
            continue
        name = ctx["regions"][i]["properties"].get("name")
        current[0] = name
        inner = dg.buffer(-150)
        shapely.prepare(inner)
        km2 = dg.area / 1e6
        x0, y0, x1, y1 = dg.bounds

        def sample(n_try, ok, x0=x0, x1=x1, y0=y0, y1=y1, inner=inner):
            out = []
            for _ in range(n_try):
                x, y = rng.uniform(x0, x1), rng.uniform(y0, y1)
                if inner.contains(Point(x, y)) and ok(x, y):
                    out.append((x, y))
            return out

        # Quarries: hillsides at mid-upper height, near enough a road for a track.
        q = c["quarries"]
        cands = sample(20000, lambda x, y, q=q: q["height"][0] < px(bf.height, x, y) < q["height"][1]
                       and q["slope"][0] < px(ctx["slope"], x, y) < q["slope"][1]
                       and px(bf.tor, x, y) < -0.2 and px(ctx["d_town"], x, y) > 600)
        # Steepest ground first (escarpments and valley sides), with some randomness.
        cands.sort(key=lambda p_: -(px(ctx["slope"], *p_) * rng.uniform(0.6, 1.4)))
        nq = max(q["min"], round(q["per_km2"] * km2))
        placed = []
        for x, y in cands:
            if len(placed) >= nq:
                break
            if any(math.hypot(x - a, y - b) < q["spacing_m"] for a, b in placed):
                continue
            along = math.atan2(px(ctx["gx"], x, y), -px(ctx["gy"], x, y))  # along the contour
            g = blob(x, y, rng.uniform(*q["area_ha"]) * 1e4, rng.uniform(1.5, 2.4), along, noise, len(placed))
            if not free(g) or not inner.contains(g):
                continue
            road_pt = nearest_points(Point(x, y), road_u)[1] if not road_u.is_empty else None
            if road_pt is None or road_pt.distance(Point(x, y)) > q["track_max_m"]:
                continue
            placed.append((x, y))
            taken.append(g)
            sites.append((g, QUARRY, math.degrees(along), name, "quarry"))
            # Spoil heap downslope of the quarry.
            dx, dy = px(ctx["gx"], x, y), px(ctx["gy"], x, y)
            dn = math.hypot(dx, dy) or 1
            r_q = math.sqrt(g.area / math.pi)
            sx, sy = x - dx / dn * (r_q * 1.3), y - dy / dn * (r_q * 1.3)
            sp = blob(sx, sy, g.area * q["spoil_share"], 1.6, along, noise, 100 + len(placed))
            if free(sp, 0) or True:
                sp = sp.difference(g)
                if not sp.is_empty:
                    sites.append((sp, SPOIL, 0.0, name, "spoil"))
            # A track down to the road, gently wiggled.
            line = LineString([g.exterior.interpolate(g.exterior.project(road_pt)).coords[0], road_pt.coords[0]])
            line = shapely.segmentize(line, 60)
            pts = np.asarray(line.coords)
            if len(pts) > 2:
                pts[1:-1] += rng.normal(0, 18, (len(pts) - 2, 2))
            tracks.append((LineString(pts), name, "quarry_track"))
            site_buildings(line.coords[0], road_pt.coords[0], ("quarry_office", "cutting_shed", "store", "crane_base"), g)

        # Clay pits: low, flat ground near rivers or round the towns.
        p = c["pits"]
        cands = sample(8000, lambda x, y, p=p: px(bf.height, x, y) < p["height_max"] and px(ctx["slope"], x, y) < p["slope_max"]
                       and (river_u.distance(Point(x, y)) < p["near_river_m"]
                            or p["near_town_m"] > px(ctx["d_town"], x, y) > 250))
        np_ = max(p["min"], round(p["per_km2"] * km2))
        pits = []
        for x, y in cands:
            if len(pits) >= np_:
                break
            if any(math.hypot(x - a, y - b) < p["spacing_m"] for a, b in pits):
                continue
            g = blob(x, y, rng.uniform(*p["area_ha"]) * 1e4, rng.uniform(1.1, 1.8), rng.uniform(0, math.pi), noise,
                     300 + len(pits))
            if not free(g) or not inner.contains(g):
                continue
            pits.append((x, y))
            taken.append(g)
            old = rng.random() < p["old_share"]
            # A track to working pits (carts), a footpath to the old ones; buildings at the rim.
            rp = nearest_points(Point(x, y), road_u)[1] if not road_u.is_empty else None
            if rp is None or rp.distance(Point(x, y)) > q["track_max_m"]:
                # No road near: the access runs to the nearest settlement instead.
                rp = nearest_points(Point(x, y), town_u)[1] if not town_u.is_empty else Point(x + 200, y)
            rim = g.exterior.interpolate(g.exterior.project(rp))
            ln = shapely.segmentize(LineString([rim.coords[0], rp.coords[0]]), 60)
            pts = np.asarray(ln.coords)
            if len(pts) > 2:
                pts[1:-1] += rng.normal(0, 12, (len(pts) - 2, 2))
            tracks.append((LineString(pts), name, "footpath" if old else "pit_track"))
            site_buildings(rim.coords[0], rp.coords[0],
                           ("ruin", "ruin") if old else ("pit_house", "engine_house", "drying_shed"), g)
            if old:
                # The whole pit is dug (its stepped walls show), but the water sits well
                # down inside it, set back from the rim, with reeds at the waterline.
                water = pit_water(g, rng.uniform(*p["water_inset_m"]))
                sites.append((g, CLAY, 0.0, name, "flooded_pit"))
                if not water.is_empty:
                    sites.append((water.buffer(p["reed_m"]).intersection(g), REEDS, 0.0, name, "reeds"))
                    sites.append((water, POND, 0.0, name, "pit_water"))
            else:
                sites.append((g, CLAY, 0.0, name, "clay_pit"))

        # Works: Potteries-style clusters of units round each settlement, packed along the
        # roads, each joined to its road by a drive. Every unit is named after its district
        # ("Silford Unit 3"). A unit is a brickworks (kilns, drying sheds, a warehouse and a
        # chimney round a yard) or, one or two per settlement, a distribution centre
        # (big warehouses round a loading yard by a main road).
        w = c["works"]
        stem = name
        n_works = 0
        for s in settle:
            pt = to3857(shape(s["geometry"]))
            if not dg.contains(pt):
                continue
            kind = s["properties"].get("tier") or s["properties"].get("kind") or "village"
            lo, hi = w["per_town"].get(kind, [6, 10])
            want = int(rng.integers(lo, hi + 1))
            n_dist = int(rng.integers(*w["distribution_per_town"]))
            fp = min((g for g, _ in towns), key=lambda g, pt=pt: g.distance(pt))
            near_roads = [r for r in roads if r.distance(fp) < w["ring_m"][1] + 500]
            # Works streets: walk out along each road from the edge of town, filling the
            # frontage on both sides with units, shoulder to shoulder, until enough are placed.
            slots = []
            for r in near_roads:
                start = r.project(nearest_points(fp, r)[1])
                for sgn in (1, -1):
                    t = start + sgn * w["ring_m"][0]
                    while 0 <= t <= r.length:
                        q_ = r.interpolate(t)
                        if fp.distance(q_) > w["ring_m"][1]:
                            break
                        slots.append((fp.distance(q_), r, q_, 1))
                        slots.append((fp.distance(q_), r, q_, -1))
                        t += sgn * (w["yard_m"][0] + w["gap_m"])
            slots.sort(key=lambda v: v[0])
            got = 0
            for _, r, q_, side in slots:
                if got >= want + n_dist:
                    break
                dist_c = got >= want  # the last few are distribution centres
                a2 = r.interpolate(min(r.project(q_) + 20, r.length))
                a1 = r.interpolate(max(r.project(q_) - 20, 0))
                th = math.atan2(a2.y - a1.y, a2.x - a1.x)
                L = rng.uniform(*(w["dist_yard_m"] if dist_c else w["yard_m"]))
                D = L * rng.uniform(0.6, 0.8)
                off = w["setback_m"] + D / 2
                ux, uy = -math.sin(th) * side, math.cos(th) * side  # away from the road
                cx, cy = q_.x + ux * off, q_.y + uy * off
                yard = rect(cx, cy, L, D, th)
                if not free(yard, w["gap_m"]) or not inner.contains(yard) or yard.intersects(road_u.buffer(6)):
                    continue  # the next slot along the street
                taken.append(yard)
                n_works += 1
                uname = unit_name(stem, n_works)
                sites.append((yard, YARD, 0.0, name, "distribution_yard" if dist_c else "works_yard"))
                units.append((Point(cx, cy), uname, "distribution" if dist_c else "brickworks", name))
                # Drive from the road to the front of the yard.
                front = (cx - ux * D / 2, cy - uy * D / 2)
                tracks.append((LineString([q_.coords[0], front]), name, "drive"))
                ca, sa = math.cos(th), math.sin(th)

                def at(u, v, cx=cx, cy=cy, ca=ca, sa=sa, ux=ux, uy=uy):
                    # u along the road, v away from it (0 = yard centre)
                    return cx + u * ca + v * ux, cy + u * sa + v * uy
                if dist_c:
                    # Two or three big warehouses side by side along the back of the yard.
                    nb = int(rng.integers(2, 4))
                    bw = L / nb - 6
                    for j in range(nb):
                        hx, hy = at(-L / 2 + (j + 0.5) * L / nb, D * 0.12)
                        buildings.append((rect(hx, hy, bw, D * 0.62, th), "warehouse", name))
                else:
                    # Warehouse at the back, drying sheds behind the kilns, kilns in rows at the front.
                    hx, hy = at(-L * 0.18, D * 0.3)
                    buildings.append((rect(hx, hy, L * 0.55, D * 0.3, th), "warehouse", name))
                    sx, sy = at(L * 0.3, D * 0.3)
                    buildings.append((rect(sx, sy, L * 0.3, D * 0.22, th), "drying_shed", name))
                    sx, sy = at(0, D * 0.02)
                    buildings.append((rect(sx, sy, L * 0.85, D * 0.12, th), "drying_shed", name))
                    nk = int(rng.integers(w["kilns"][0], w["kilns"][1] + 1))
                    rows = 2 if nk > 3 else 1
                    per = math.ceil(nk / rows)
                    for j in range(nk):
                        kr = rng.uniform(*w["kiln_r_m"])
                        ku = (j % per - (per - 1) / 2) * (L * 0.85 / per)
                        kv = -D * 0.18 - (j // per) * (2.3 * w["kiln_r_m"][1])
                        kx, ky = at(ku, kv)
                        buildings.append((Point(kx, ky).buffer(kr, quad_segs=8), "kiln", name))
                        buildings.append((Point(kx, ky).buffer(kr * 0.42, quad_segs=6), "kiln_mouth", name))
                        if rng.random() < w["smoking"]:
                            smoke.append((Point(kx, ky), name))
                    hx, hy = at(L * 0.44, -D * 0.4)
                    buildings.append((rect(hx, hy, 4, 4, th), "chimney", name))
                got += 1
        log(f"  {name}: {len(placed)} quarries, {len(pits)} clay pits "
            f"({sum(1 for g, k, *_ in sites if k == POND and _[1] == name)} flooded), {n_works} works, "
            f"{sum(1 for _, k, n in buildings if k == 'kiln' and n == name)} kilns")
    return sites, buildings, tracks, smoke, units


_S: dict = {}


def _init(dem, world, dcfg, c, bf, sites, forest_dir):
    _S["coarse"] = load_coarse(Path(dem), Path(world) / "regions.geojson", dcfg["shore"]["calm_m"])
    _S["sites"], _S["tree"] = sites, (STRtree([g for g, *_ in sites]) if sites else None)
    woods = polygons_3857(feats(Path(forest_dir) / "forests.geojson")) if forest_dir else []
    _S["woods"], _S["wtree"] = woods, (STRtree(woods) if woods else None)
    _S["dcfg"], _S["c"], _S["bf"] = dcfg, c, bf


def _run(job):
    i, j, x0, y0, w, h = job
    res, m = _S["dcfg"]["resolution_m"], 32
    bx0, by0, W, H = x0 - m * res, y0 + m * res, w + 2 * m, h + 2 * m
    bb = box(bx0, by0 - H * res, bx0 + W * res, by0)
    fs = [_S["sites"][k] for k in _S["tree"].query(bb)] if _S["tree"] is not None else []
    wd = [_S["woods"][k] for k in _S["wtree"].query(bb)] if _S["wtree"] is not None else []
    out, ang = cover_block(_S["coarse"], _S["bf"], fs, _S["dcfg"], _S["c"], bx0, by0, W, H, wd)
    return i, j, out[m:m + h, m:m + w], ang[m:m + h, m:m + w]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    ap.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    ap.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    ap.add_argument("--forest", type=Path, default=ROOT / "data" / "forest")
    ap.add_argument("--farmland", type=Path, default=ROOT / "data" / "farmland")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "brick")
    ap.add_argument("--vectors", type=Path, default=None, help="tiled layers (default: data/brickworks)")
    ap.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    ap.add_argument("--workers", type=int, default=None)
    args = ap.parse_args()
    started = time.time()

    def log(msg):
        print(f"[{time.time() - started:5.0f}s] {msg}", flush=True)

    wc = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    dcfg = merge(DETAIL_DEFAULTS, wc.get("detail"))
    dcfg["seed"] = wc["seed"]
    c = merge(DEFAULTS, wc.get("brick"))
    coarse = load_coarse(args.dem, args.world / "regions.geojson", dcfg["shore"]["calm_m"])
    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    log("pre-pass")
    bf, ctx = prepass(coarse, args.world, c, dcfg, log)
    log("quarries, clay pits and works")
    sites, buildings, tracks, smoke, units = build_vectors(coarse, bf, ctx, args.world, args.forest, args.farmland, c, dcfg,
                                                    area, log)
    vec = args.vectors or args.out.parent / "brickworks"
    for d in (args.out, vec):
        d.mkdir(parents=True, exist_ok=True)

    def write(path, fs):
        path.write_text(json.dumps({"type": "FeatureCollection", "features": fs}, separators=(",", ":")))

    write(args.out / "sites.geojson", [{"type": "Feature", "properties": {"id": f"brick_{k}", "kind": kind,
                                                                          "district": n, "area_ha": round(g.area / 1e4, 2)},
                                        "geometry": mapping(to_wgs84(g))} for k, (g, _, _, n, kind) in enumerate(sites)])
    write(vec / "buildings.geojson", [{"type": "Feature", "properties": {"id": f"bw_{k}", "kind": kind, "district": n},
                                       "geometry": mapping(to_wgs84(g)),
                                       "tippecanoe": {"minzoom": 13 if kind in ("kiln", "drying_shed", "warehouse")
                                                      else 14}}
                                      for k, (g, kind, n) in enumerate(buildings)])
    write(vec / "tracks.geojson", [{"type": "Feature", "properties": {"id": f"qt_{k}", "kind": kd, "district": n},
                                    "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 13}}
                                   for k, (g, n, kd) in enumerate(tracks)])
    write(vec / "units.geojson", [{"type": "Feature", "properties": {"id": f"unit_{k}", "name": nm, "kind": kd,
                                                                     "district": n},
                                   "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 14}}
                                  for k, (g, nm, kd, n) in enumerate(units)])
    write(vec / "smoke.geojson", [{"type": "Feature", "properties": {"id": f"smoke_{k}", "district": n},
                                   "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 15}}
                                  for k, (g, n) in enumerate(smoke)])
    log(f"wrote {len(sites)} sites, {len(units)} named units, {len(buildings)} building parts, {len(tracks)} tracks "
        f"and drives, {len(smoke)} smoking kilns")

    # Land cover at 5 m.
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
            if (bf.weight[i // ratio:(i + h) // ratio + 1, j // ratio:(j + w) // ratio + 1] > 0.5).any():
                jobs.append((i // B, j // B, bx0, by0, w, h))
    log(f"land cover: {len(jobs)} blocks")
    profile = {"driver": "GTiff", "width": cols, "height": rows, "count": 2, "dtype": "uint8", "crs": "EPSG:3857",
               "transform": from_origin(coarse.x0, coarse.y0, res, res), "nodata": 0, "tiled": True,
               "blockxsize": 512, "blockysize": 512, "compress": "deflate", "BIGTIFF": "YES", "SPARSE_OK": "TRUE"}
    tif = args.out / "brick5.tif"
    n_cls = max(CLASS_NAMES) + 1
    counts = np.zeros(n_cls, np.int64)
    workers = args.workers or dcfg["workers"] or os.cpu_count() or 1
    site_list = [(g, k, a) for g, k, a, _, _ in sites]
    with rasterio.open(tif, "w", **profile) as dst:
        dst.update_tags(1, values=", ".join(f"{k} {v}" for k, v in CLASS_NAMES.items()))
        dst.update_tags(2, values="quarry bench direction, degrees 0-179 (255 none)")
        with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world), dcfg, c, bf, site_list,
                                                         str(args.forest))) as pool:
            for n, (i, j, arr, ang) in enumerate(pool.imap_unordered(_run, jobs), start=1):
                win = Window(j * B, i * B, arr.shape[1], arr.shape[0])
                dst.write(arr, 1, window=win)
                dst.write(ang, 2, window=win)
                counts += np.bincount(arr.ravel(), minlength=n_cls)[:n_cls]
                if n % max(1, len(jobs) // 10) == 0 or n == len(jobs):
                    log(f"  {n}/{len(jobs)} blocks")
    with rasterio.open(tif, "r+") as dst:
        dst.build_overviews([2, 4, 8, 16, 32, 64, 128], Resampling.nearest)
    tot = max(counts[1:].sum(), 1)
    log("land cover: " + ", ".join(f"{nm} {100 * counts[k] / tot:.1f}%" for k, nm in CLASS_NAMES.items()))


if __name__ == "__main__":
    main()

"""Wheat country for the fields districts, and the farm patches elsewhere: a patchwork of
grain, green and ploughed fields with hedgerows and dry stone walls, farmsteads, lone
trees and scarecrows, rock outcrops and wet floodplain meadows. Rules: worldgen/farmland.py.

Run after build_world.py and build_forest.py (fields stop at the woods), and before
build_pasture.py (pasture walls and sheep keep off the farm patches).

Outputs (data/farm/ is tiled as farm.pmtiles; data/farmland/ is not tiled):
    data/farm/boundaries.geojson      field boundaries: hedge or wall
    data/farm/trees.geojson           hedgerow trees and lone field trees (crowns)
    data/farm/buildings.geojson       farmsteads: farmhouse, barn, shed
    data/farm/scarecrows.geojson      scarecrows (points)
    data/farmland/fields.geojson      field polygons: state (grain, green, ploughed), area, angle
    data/farmland/farm5.tif           band 1: land cover class per 5 m pixel (see CLASS_NAMES)
                                      band 2: field direction in degrees (255 = none)
                                      band 3: per-field shade (0-255), for colour variety

Usage:
    python pipeline/build_farmland.py
    python pipeline/build_farmland.py --bbox 0.10 -0.50 0.35 -0.25     # one area, for previews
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
import shapely.ops
import yaml
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, gaussian_filter
from shapely import affinity
from shapely.geometry import MultiPoint, Point, Polygon, box, mapping, shape
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse, polygons_3857, safe_union, to3857
from worldgen.detail import DEFAULTS as DETAIL_DEFAULTS
from worldgen.detail import merge
from worldgen.export import to_wgs84
from worldgen.farmland import (
    CLASS_NAMES,
    DEFAULTS,
    STATE_CLASS,
    FarmFields,
    arable_noise,
    boundary_score,
    cover_block,
    outcrop_noise,
    pick_states,
    rect,
    split_rect,
    warp_geom,
)
from worldgen.noise import Noise
from worldgen.pasture import sample_seeds

ROOT = Path(__file__).resolve().parent.parent


def feats(path: Path):
    return json.loads(path.read_text())["features"] if path.exists() else []


def polygons_from(field2d, xs, ys, mask, min_area=4e4):
    """Polygons where field2d > 0 inside mask (50 m contour, like the pasture's walled land)."""
    r0, r1 = np.nonzero(mask.any(1))[0][[0, -1]]
    c0, c1 = np.nonzero(mask.any(0))[0][[0, -1]]
    # Clip and soften before tracing, so the edges against blocked 50 m cells (floodplain,
    # rings, outcrops) come out as smooth curves rather than 50 m stair steps.
    sub = np.where(mask, np.clip(field2d, -1.0, 1.0), -1.0)[max(r0 - 1, 0):r1 + 2, max(c0 - 1, 0):c1 + 2]
    sub = gaussian_filter(sub, 1.0)
    sx, sy = xs[max(c0 - 1, 0):c1 + 2], ys[max(r0 - 1, 0):r1 + 2]
    gen = contourpy.contour_generator(sx, sy[::-1], sub[::-1], fill_type=contourpy.FillType.OuterOffset)
    pts, offs = gen.filled(0.0, 1e9)
    out = []
    for p, o in zip(pts, offs):
        rings = [p[o[k]:o[k + 1]] for k in range(len(o) - 1)]
        q = Polygon(rings[0], [r for r in rings[1:] if len(r) >= 4]).buffer(0)
        if q.area > min_area:
            out.append(q)
    return shapely.union_all(out) if out else Polygon()


# --- pre-pass at 50 m ------------------------------------------------------------------
def prepass(coarse, world: Path, forest_dir: Path, dcfg, c, log):
    res = coarse.res
    rows, cols = coarse.dem.shape
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    regions = feats(world / "regions.geojson")
    reg_geoms = [to3857(shape(f["geometry"])) for f in regions]
    district = rasterize([(g, i + 1) for i, g in enumerate(reg_geoms)], out_shape=(rows, cols),
                         transform=tr, fill=0, dtype="int16").astype(np.int16) - 1
    terrain = [f["properties"].get("terrain") for f in regions]
    ids = [i for i, t in enumerate(terrain) if t == c["terrain"]]
    others = [i for i, t in enumerate(terrain) if t in c["other"]["terrains"]]
    deserts = [i for i, t in enumerate(terrain) if t == "desert"]

    def burn(geoms, **kw):
        return rasterize(geoms, out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8", **kw) > 0 \
            if geoms else np.zeros((rows, cols), bool)

    rivers = [(to3857(shape(f["geometry"])), int(f["properties"].get("order", 1)))
              for f in feats(world / "rivers.geojson")]
    lakes = [to3857(shape(f["geometry"])) for f in feats(world / "lakes.geojson")]
    fps = feats(world / "footprints.geojson")
    towns = [(to3857(shape(f["geometry"])), f["properties"].get("kind", "settlement")) for f in fps]
    forests = polygons_3857(feats(forest_dir / "forests.geojson"))
    d_town = (distance_transform_edt(~burn([g for g, _ in towns])) * res).astype(np.float32)
    d_city = distance_transform_edt(~burn([g for g, k in towns if k == "city"])) * res
    b = c["buffers"]
    in_ring = (d_town < b["settlement_m"]) | (d_city < b["city_m"])

    # Floodplain: height above the nearest river, against a flood line that rises with its order.
    fp = c["floodplain"]
    order = rasterize([(g, o) for g, o in sorted(rivers, key=lambda r: r[1])], out_shape=(rows, cols),
                      transform=tr, fill=0, dtype="uint8", all_touched=True) if rivers else np.zeros((rows, cols), np.uint8)
    d_riv, (ri, ci) = distance_transform_edt(order == 0, return_indices=True)
    d_riv = d_riv * res
    hand = coarse.dem - coarse.dem[ri, ci]
    flood_h = np.vectorize(lambda o: fp["height_m"].get(int(min(max(o, 1), 4)), 0.0))(order[ri, ci]).astype(np.float32)
    flood = np.where(d_riv < fp["max_width_m"], flood_h - hand, -9.0).astype(np.float32)
    flood = gaussian_filter(flood, 0.8)

    gy, gx = np.gradient(coarse.dem, res)
    slope = np.hypot(gx, gy)
    xs = coarse.x0 + (np.arange(cols) + 0.5) * res
    ys = coarse.y0 - (np.arange(rows) + 0.5) * res
    Xg, Yg = np.meshgrid(xs, ys)
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    in_f = np.isin(district, ids)
    in_d = np.isin(district, deserts)
    rr, cc = np.nonzero(in_f)
    X, Y = xs[cc], ys[rr]
    on_fp = flood > 0
    blocked = burn(lakes) | burn(forests) | (coarse.shore_sd < b["shore_m"]) | (d_town < 30) | (district < 0)

    # The desert edge: fields thin out over fade_m on the fields' side; none right at the border.
    de = c["desert_edge"]
    d_des = distance_transform_edt(~in_d) * res if in_d.any() else np.full((rows, cols), 1e9)
    fade = np.clip(1 - d_des / de["fade_m"], 0, 1).astype(np.float32)
    blocked |= d_des < de["clear_m"]

    # Rock outcrops: scattered knolls on the higher ground, top outcrop_share of each district.
    O = np.full((rows, cols), -9.0, np.float32)
    knoll = coarse.dem - gaussian_filter(coarse.dem, 800 / res)
    hgt = np.zeros_like(coarse.dem)
    for i in ids:
        m = district == i
        lo, hi = np.percentile(coarse.dem[m], [5, 95])
        hgt[m] = np.clip((coarse.dem[m] - lo) / max(hi - lo, 1), 0, 1)
    O[rr, cc] = (1.2 * outcrop_noise(noise, X, Y) + np.clip(knoll[rr, cc], 0, None) / 15 + 0.4 * hgt[rr, cc]
                 - np.clip(slope[rr, cc] - 0.06, 0, None) * 10)
    near_fp = distance_transform_edt(~on_fp) * res < 500
    O[on_fp | near_fp | blocked] = -9.0
    outcrop = np.full((rows, cols), -9.0, np.float32)

    # Arable score everywhere: gentle ground, patchy, thinning towards the desert.
    A = (-slope * 6 + arable_noise(noise, Xg, Yg, c) - d_town / 20000).astype(np.float32)
    arable = np.full((rows, cols), -9.0, np.float32)
    tmap = np.zeros((rows, cols), np.float32)
    usable = ~blocked & ~on_fp & ~in_ring & (slope <= c["max_slope"])
    for i in ids:
        m = district == i
        ok = m & ~blocked & ~on_fp
        t = float(np.quantile(O[ok], 1 - c["outcrop_share"] * m.sum() / max(ok.sum(), 1))) if ok.any() else 9.0
        outcrop[m] = O[m] - t
        ok &= (outcrop <= 0) & (slope <= c["max_slope"])
        share = min(c["arable_share"] * c["cut_allowance"] * m.sum() / max(ok.sum(), 1), 1.0)
        ta = float(np.quantile(A[ok], 1 - share)) if ok.any() else 9.0
        arable[ok] = A[ok] - ta + 1e-4
        tmap[m] = ta
        log(f"  {regions[i]['properties'].get('name')}: {100 * (arable[m] > 0).mean():.0f}% arable (50 m), "
            f"{100 * on_fp[m].mean():.0f}% floodplain, {100 * (outcrop[m] > 0).mean():.1f}% outcrop")

    # Towards the desert the farmland thins out whatever the district's target: applied after
    # the threshold, so a district short of good land still gives way to the sand.
    arable = np.where(in_f, arable - de["strength"] * fade ** 1.3, arable)

    # Bleeding edge: the fields spill over the border into the neighbours (never the desert),
    # thinning out over bleed_m.
    bl = c["bleed"]
    if ids:
        d_f, (fi, fj) = distance_transform_edt(~in_f, return_indices=True)
        d_f = d_f * res
        no_bleed = np.isin(district, [i for i, t in enumerate(terrain) if t in bl["not_into"]])
        zone = ~in_f & ~no_bleed & (d_f < bl["m"]) & usable & (district >= 0)
        val = A - tmap[fi, fj] - bl["strength"] * (d_f / bl["m"]) ** 0.7 + 1e-4
        arable[zone] = np.maximum(arable[zone], val[zone])

    # Farm patches in the other districts: under 5 %, near the settlements (or, in the
    # mountains, on the flattest valley floors).
    oc = c["other"]
    for i in others:
        prof = oc["terrains"][terrain[i]]
        m = district == i
        ok = m & usable
        if prof.get("near_coast_m"):
            ok &= coarse.shore_sd < prof["near_coast_m"]  # only the coastal fringe
        if prof["near_towns"]:
            ok &= d_town < oc["near_town_m"]
            score = A - d_town / 1500 - slope * 4
        else:
            lo_e = np.percentile(coarse.dem[m], 30) if m.any() else 0
            score = A - slope * 14 - np.clip(coarse.dem - lo_e, 0, None) / 150 - d_town / 6000
        if not ok.any():
            continue
        # About share of the district, but never more than the usable ground allows.
        share = min(oc["share"] * m.sum() / max(ok.sum(), 1), 1.0)
        t = float(np.quantile(score[ok], 1 - share))
        own = np.where(ok, score - t + 1e-4, -9.0)
        arable[m] = np.maximum(arable[m], own[m])
        log(f"  {regions[i]['properties'].get('name')} ({terrain[i]}): {100 * (own[m] > 0).mean():.1f}% farmed")

    ff = FarmFields(farm=gaussian_filter(in_f.astype(np.float32), 1.0), flood=np.where(in_f, flood, -9.0),
                    outcrop=np.where(in_f, outcrop, -9.0).astype(np.float32), d_town=d_town,
                    dry=np.where(in_f, fade, 0).astype(np.float32))
    ctx = {"regions": regions, "reg_geoms": reg_geoms, "ids": ids, "others": others, "terrain": terrain,
           "district": district, "rivers": rivers, "lakes": lakes, "towns": towns, "forests": forests,
           "arable": arable, "d_town": d_town, "xs": xs, "ys": ys, "gx": gx, "gy": gy, "outcrop": outcrop}
    return ff, ctx


# --- vectors ------------------------------------------------------------------------------------
def build_vectors(coarse, ff, ctx, world: Path, coast_dir: Path, dcfg, c, area, log):
    res = coarse.res
    rng = np.random.default_rng(dcfg["seed"] + 303)
    noise = Noise(dcfg["seed"] + 404)
    b = c["buffers"]
    fc = c["fields"]
    xs, ys = ctx["xs"], ctx["ys"]

    def px(x, y, arr):
        r = int(np.clip((coarse.y0 - y) // res, 0, arr.shape[0] - 1))
        k = int(np.clip((x - coarse.x0) // res, 0, arr.shape[1] - 1))
        return arr[r, k]

    roads = [(to3857(shape(f["geometry"])), f["properties"]["class"]) for f in feats(world / "roads.geojson")
             if f["properties"].get("class") in b["road_m"]]
    road_tree = STRtree([g for g, _ in roads]) if roads else None
    coast = feats(coast_dir / "coastline.geojson") or feats(world / "land.geojson")
    land = shapely.union_all([to3857(shape(f["geometry"])) for f in coast]).buffer(-b["shore_m"])
    rivers = shapely.union_all([g.buffer(b["river_m"]) for g, _ in ctx["rivers"]]) if ctx["rivers"] else Polygon()
    lakes = shapely.union_all([g.buffer(b["lake_m"]) for g in ctx["lakes"]]) if ctx["lakes"] else Polygon()
    forests = safe_union(ctx["forests"])
    rings = shapely.union_all([g.buffer(b["city_m"] if k == "city" else b["settlement_m"]) for g, k in ctx["towns"]]) \
        if ctx["towns"] else Polygon()

    fields_out, bounds_out, trees_out, build_out = [], [], [], []
    lone_out = []
    for i in ctx["ids"] + ctx["others"]:
        dgeom = ctx["reg_geoms"][i]
        if area is not None and not dgeom.intersects(area):
            continue
        name = ctx["regions"][i]["properties"].get("name")
        m = ctx["district"] == i
        if not (ctx["arable"][m] > 0).any():
            continue
        # Wheat districts use the main rules; elsewhere the district's own farming profile.
        prof = c["other"]["terrains"].get(ctx["terrain"][i]) if i not in ctx["ids"] else None
        states_p = prof["states"] if prof else c["states"]
        wall_share = prof["wall_share"] if prof else c["boundaries"]["wall_share"]
        arable = polygons_from(ctx["arable"], xs, ys, m, min_area=1.5e4).intersection(dgeom)
        if area is not None:
            arable = arable.intersection(area.buffer(2000))
        if arable.is_empty:
            continue
        near_roads = [roads[j] for j in road_tree.query(arable.buffer(100))] if road_tree is not None else []
        road_cut = shapely.union_all([g.buffer(b["road_m"][k], cap_style="flat") for g, k in near_roads]) \
            if near_roads else Polygon()
        keep = arable.intersection(land).difference(shapely.union_all([rivers, lakes, forests, rings, road_cut]))

        # Blocks, each with its own grain: along the nearest road, or across the slope.
        def angle_at(x, y, near_roads=near_roads):
            if near_roads:
                p = Point(x, y)
                g = near_roads[int(np.argmin([r[0].distance(p) for r in near_roads]))][0]
                if g.distance(p) < 1500:
                    d = g.project(p)
                    a1, a2 = g.interpolate(max(d - 30, 0)), g.interpolate(min(d + 30, g.length))
                    return math.atan2(a2.y - a1.y, a2.x - a1.x)
            return math.atan2(px(x, y, ctx["gx"]), -px(x, y, ctx["gy"])) + math.pi / 2

        lo, hi = fc["block_m"]
        seeds = sample_seeds(keep, lambda x, y, lo=lo, hi=hi: rng.uniform(lo, hi), rng, lo * 0.6)
        if len(seeds) < 2:
            seeds = np.array([[keep.centroid.x, keep.centroid.y], [keep.centroid.x + 1, keep.centroid.y]])
        cells = shapely.voronoi_polygons(MultiPoint(seeds), extend_to=keep.envelope.buffer(1000))
        s0, s1 = prof["size_m"] if prof else fc["size_m"]
        fields = []
        for cell in cells.geoms:
            blk = cell.intersection(keep).buffer(-fc["track_m"] / 2)
            if blk.is_empty or blk.area < fc["min_area_m2"]:
                continue
            cx, cy = blk.centroid.x, blk.centroid.y
            th = angle_at(cx, cy) + math.radians(rng.normal(0, 8))
            local = affinity.rotate(blk, -th, origin=(cx, cy), use_radians=True)
            bx0, by0, bx1, by1 = local.bounds

            def size_at(u, v, bx0=bx0, by0=by0, th=th, cx=cx, cy=cy, s0=s0, s1=s1):
                wx = cx + (bx0 + u - cx) * math.cos(th) - (by0 + v - cy) * math.sin(th)
                wy = cy + (bx0 + u - cx) * math.sin(th) + (by0 + v - cy) * math.cos(th)
                t = min(px(wx, wy, ctx["d_town"]) / fc["near_town_m"], 1.0)
                return s0 + (s1 - s0) * t

            rects = split_rect(bx1 - bx0, by1 - by0, size_at, rng, c)
            parts = []
            for u, v, w, h in rects:
                r = box(bx0 + u, by0 + v, bx0 + u + w, by0 + v + h)
                q = affinity.rotate(r, th, origin=(cx, cy), use_radians=True)
                parts.append(q)
            # Merge a few neighbours into L shapes and bigger blocks.
            tree = STRtree(parts)
            used, merged = set(), []
            for k, q in enumerate(parts):
                if k in used:
                    continue
                used.add(k)
                if rng.random() < fc["merge_share"]:
                    for j in tree.query(q.buffer(0.5)):
                        if int(j) not in used and q.buffer(0.5).intersection(parts[j]).area > 1:
                            q = q.union(parts[j]).buffer(0.01).buffer(-0.01)
                            used.add(int(j))
                            break
                merged.append(q)
            for q in merged:
                g = shapely.make_valid(warp_geom(q, noise, c)).intersection(blk)
                for p in getattr(g, "geoms", [g]):
                    if p.geom_type == "Polygon" and p.area >= fc["min_area_m2"]:
                        fields.append((p, math.degrees(th) % 180))
        if not fields:
            continue
        states = pick_states(np.array([p.area for p, _ in fields]), states_p, rng)
        lc = c["lone"]
        for (p, a), s in zip(fields, states):
            fields_out.append((p, s, a, name, int(rng.integers(256))))
            # A lone tree or a scarecrow in about one field in ten.
            if rng.random() < lc["share"]:
                inner = p.buffer(-lc["edge_m"])
                if inner.is_empty:
                    continue
                x0_, y0_, x1_, y1_ = inner.bounds
                for _ in range(20):
                    q = Point(rng.uniform(x0_, x1_), rng.uniform(y0_, y1_))
                    if inner.contains(q):
                        if rng.random() < lc["tree_share"]:
                            lone_out.append((q.buffer(rng.uniform(*lc["crown_m"]) / 2, quad_segs=5), "field_tree", name))
                        else:
                            lone_out.append((q, "scarecrow", name))
                        break

        # Boundaries: hedges and walls in stretches (walls on high or stony ground).
        bc = c["boundaries"]
        lines = shapely.line_merge(shapely.union_all([p.exterior for p, _ in fields]))
        lines = shapely.segmentize(lines, 10)
        dem_m = coarse.dem[m]
        lo_e, hi_e = np.percentile(dem_m, [10, 90])
        chunks = []
        for g in getattr(lines, "geoms", [lines]):
            n = max(1, round(g.length / bc["segment_m"]))
            for k in range(n):
                seg = shapely.ops.substring(g, k * g.length / n, (k + 1) * g.length / n)
                if seg.length < 2:
                    continue
                mp = seg.interpolate(0.5, normalized=True)
                hgt = (px(mp.x, mp.y, coarse.dem) - lo_e) / max(hi_e - lo_e, 1)
                stony = 1.0 if px(mp.x, mp.y, ctx["outcrop"]) > -0.6 else 0.0
                score = float(boundary_score(noise, mp.x, mp.y, c)) + 0.8 * (hgt - 0.5) + 0.8 * stony
                chunks.append((seg, score))
        if chunks:
            lens = np.array([s.length for s, _ in chunks])
            sc = np.array([v for _, v in chunks])
            order = np.argsort(-sc)
            cum = np.cumsum(lens[order]) / lens.sum()
            t = sc[order][min(np.searchsorted(cum, wall_share), len(order) - 1)]
            h = c["hedges"]
            runs = []  # consecutive chunks of one kind joined into one line
            for seg, v in chunks:
                kind = "wall" if v >= t else "hedge"
                if runs and runs[-1][1] == kind and runs[-1][0][-1] == seg.coords[0]:
                    runs[-1][0].extend(list(seg.coords)[1:])
                else:
                    runs.append([list(seg.coords), kind])
                if kind == "hedge":
                    d = rng.uniform(*h["tree_every_m"]) / 2
                    while d < seg.length:
                        if rng.random() < h["tree_share"]:
                            p = seg.interpolate(d)
                            trees_out.append((p.buffer(rng.uniform(*h["crown_m"]) / 2 + 1.5, quad_segs=4), name))
                        d += rng.uniform(*h["tree_every_m"])
            for pts, kind in runs:
                if len(pts) >= 2:
                    bounds_out.append((shapely.LineString(pts), kind, name))

        # Farmsteads: house and barn round a yard in a field corner, near a road if possible.
        fm = c["farms"]
        ha = sum(p.area for p, _ in fields) / 1e4
        n_farms = round(ha / rng.uniform(*fm["arable_ha_per_farm"]))
        placed = []
        areas = np.array([p.area for p, _ in fields])
        tries = 0
        while len(placed) < n_farms and tries < n_farms * 30:
            tries += 1
            k = int(rng.choice(len(fields), p=areas / areas.sum()))
            p, a = fields[k]
            if p.area < 2e4:
                continue
            ring = list(p.exterior.coords)[:-1]
            j = int(rng.integers(len(ring)))
            x, y = ring[j]
            if any(math.hypot(x - qx, y - qy) < 400 for qx, qy in placed):
                continue
            if near_roads and min(g.distance(Point(x, y)) for g, _ in near_roads) > 600 and rng.random() < 0.7:
                continue
            th = math.radians(a)
            cen = p.centroid
            vx, vy = cen.x - x, cen.y - y
            dist = math.hypot(vx, vy) or 1
            ys_ = fm["yard_m"]
            hx, hy = x + vx / dist * (ys_ * 0.9 + 6), y + vy / dist * (ys_ * 0.9 + 6)
            yard = rect(hx, hy, ys_ * 1.6, ys_ * 1.4, th)
            if not p.buffer(-2).contains(yard):
                continue
            ca, sa = math.cos(th), math.sin(th)

            def at(u, v, hx=hx, hy=hy, ca=ca, sa=sa):
                return hx + u * ca - v * sa, hy + u * sa + v * ca
            house_l = rng.uniform(*fm["house_m"])
            barn_l = rng.uniform(*fm["barn_m"])
            hx1, hy1 = at(-ys_ * 0.25, ys_ * 0.55)
            house = rect(hx1, hy1, house_l, 7.5, th)
            wx, wy = at(-ys_ * 0.25 - house_l / 2 + 3.5, ys_ * 0.55 - 6)
            wing = rect(wx, wy, 7.0, 9.0, th)
            bx, by = at(ys_ * 0.6, -ys_ * 0.05)
            barn = rect(bx, by, 10.0, barn_l, th)
            build_out.append((house.union(wing), "farmhouse", name))
            build_out.append((barn, "barn", name))
            if rng.random() < 0.6:
                sx, sy = at(-ys_ * 0.4, -ys_ * 0.45)
                build_out.append((rect(sx, sy, rng.uniform(6, 9), rng.uniform(5, 7), th), "shed", name))
            build_out.append((yard, "yard", name))
            placed.append((x, y))
        log(f"  {name}: {len(fields)} fields ({ha:.0f} ha), {len(placed)} farmsteads, "
            f"{sum(1 for _, k, n in bounds_out if n == name and k == 'hedge')} hedge and "
            f"{sum(1 for _, k, n in bounds_out if n == name and k == 'wall')} wall stretches")
    trees_out += [(g, n) for g, k, n in lone_out if k == "field_tree"]
    scarecrows = [(g, n) for g, k, n in lone_out if k == "scarecrow"]
    return fields_out, bounds_out, trees_out, build_out, scarecrows


# --- land cover blocks ------------------------------------------------------------------------
_S: dict = {}


def _init(dem, world, dcfg, c, ff, fields, yards, forest_dir=None):
    _S["coarse"] = load_coarse(Path(dem), Path(world) / "regions.geojson", dcfg["shore"]["calm_m"])
    woods = polygons_3857(feats(Path(forest_dir) / "forests.geojson")) if forest_dir else []
    _S["woods"], _S["wtree"] = woods, (STRtree(woods) if woods else None)
    rivers = [(to3857(shape(f["geometry"])), 1) for f in feats(Path(world) / "rivers.geojson")]
    _S["rivers"], _S["rtree"] = rivers, (STRtree([g for g, _ in rivers]) if rivers else None)
    _S["fields"], _S["ftree"] = fields, (STRtree([g for g, *_ in fields]) if fields else None)
    _S["yards"], _S["ytree"] = yards, (STRtree(yards) if yards else None)
    _S["dcfg"], _S["c"], _S["ff"] = dcfg, c, ff


def _run(job):
    i, j, x0, y0, w, h = job
    res, m = _S["dcfg"]["resolution_m"], 64
    bx0, by0, W, H = x0 - m * res, y0 + m * res, w + 2 * m, h + 2 * m
    bb = box(bx0, by0 - H * res, bx0 + W * res, by0)
    rv = [_S["rivers"][k] for k in _S["rtree"].query(bb)] if _S["rtree"] is not None else []
    fl = [_S["fields"][k] for k in _S["ftree"].query(bb)] if _S["ftree"] is not None else []
    yd = [_S["yards"][k] for k in _S["ytree"].query(bb)] if _S["ytree"] is not None else []
    wd = [_S["woods"][k] for k in _S["wtree"].query(bb)] if _S["wtree"] is not None else []
    out, ang = cover_block(_S["coarse"], _S["ff"], [(g, cls, a) for g, cls, a, _ in fl], yd, rv, _S["dcfg"],
                           _S["c"], bx0, by0, W, H, wd)
    shade = np.zeros_like(out)
    if fl:
        from rasterio.transform import from_origin as fo
        shade = rasterize(((g, s) for g, _, _, s in fl), out_shape=(H, W), transform=fo(bx0, by0, res, res),
                          fill=0, dtype="uint8")
    return i, j, out[m:m + h, m:m + w], ang[m:m + h, m:m + w], shade[m:m + h, m:m + w]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--forest", type=Path, default=ROOT / "data" / "forest")
    parser.add_argument("--coast", type=Path, default=ROOT / "data" / "coast")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "farmland")
    parser.add_argument("--vectors", type=Path, default=None,
                        help="where the tiled layers go (default: data/farm next to --out)")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    started = time.time()

    def log(msg):
        print(f"[{time.time() - started:5.0f}s] {msg}", flush=True)

    wc = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    dcfg = merge(DETAIL_DEFAULTS, wc.get("detail"))
    dcfg["seed"] = wc["seed"]
    c = merge(DEFAULTS, wc.get("farmland"))
    coarse = load_coarse(args.dem, args.world / "regions.geojson", dcfg["shore"]["calm_m"])
    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    log("pre-pass")
    ff, ctx = prepass(coarse, args.world, args.forest, dcfg, c, log)
    log("fields, hedges, walls and farmsteads")
    fields, bounds, trees, buildings, scarecrows = build_vectors(coarse, ff, ctx, args.world, args.coast, dcfg, c,
                                                                 area, log)
    if area is not None:
        fields = [f for f in fields if area.intersects(f[0])]
        bounds = [(g.intersection(area), k, n) for g, k, n in bounds if g.intersects(area)]
        trees = [(g, n) for g, n in trees if area.contains(g)]
        scarecrows = [(g, n) for g, n in scarecrows if area.contains(g)]
        buildings = [(g, k, n) for g, k, n in buildings if area.contains(g)]

    args.out.mkdir(parents=True, exist_ok=True)

    def fc_(fs):
        return {"type": "FeatureCollection", "features": fs}

    out = {
        "fields": [{"type": "Feature", "properties": {"id": f"field_{k}", "state": s, "angle": round(a, 1),
                                                      "area_ha": round(g.area / 1e4, 2), "district": n},
                    "geometry": mapping(to_wgs84(g))} for k, (g, s, a, n, _) in enumerate(fields)],
        "boundaries": [{"type": "Feature", "properties": {"id": f"boundary_{k}", "kind": kd, "district": n},
                        "geometry": mapping(to_wgs84(p)), "tippecanoe": {"minzoom": 13}}
                       for k, (g, kd, n) in enumerate(bounds) for p in getattr(g, "geoms", [g])
                       if p.geom_type == "LineString" and p.length > 2],
        "trees": [{"type": "Feature", "properties": {"id": f"htree_{k}", "district": n},
                   "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 14}} for k, (g, n) in enumerate(trees)],
        "buildings": [{"type": "Feature", "properties": {"id": f"farm_{k}", "kind": kd, "district": n},
                       "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 14 if kd != "shed" else 15}}
                      for k, (g, kd, n) in enumerate(buildings) if kd != "yard"],
        "scarecrows": [{"type": "Feature", "properties": {"id": f"scarecrow_{k}", "district": n},
                        "geometry": mapping(to_wgs84(g)), "tippecanoe": {"minzoom": 15}}
                       for k, (g, n) in enumerate(scarecrows)],
    }
    vec = args.vectors or args.out.parent / "farm"
    vec.mkdir(parents=True, exist_ok=True)
    for fname, fs in out.items():
        folder = args.out if fname == "fields" else vec
        (folder / f"{fname}.geojson").write_text(json.dumps(fc_(fs), separators=(",", ":")))
    tot = sum(g.area for g, *_ in fields) or 1
    shares = {s: sum(g.area for g, st, *_ in fields if st == s) / tot for s in c["states"]}  # all districts
    log(f"wrote {len(fields)} fields (" + ", ".join(f"{s} {100 * v:.0f}%" for s, v in shares.items()) + "), "
        f"{len(out['boundaries'])} boundaries ({sum(g.length for g, *_ in bounds) / 1000:.0f} km), "
        f"{len(trees)} trees, {len(scarecrows)} scarecrows, {sum(1 for b_ in buildings if b_[1] == 'farmhouse')} farmsteads")

    # Land cover at 5 m, in blocks, over the fields districts only.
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
            sl = (slice(i // ratio, (i + h) // ratio + 1), slice(j // ratio, (j + w) // ratio + 1))
            if (ff.farm[sl] > 0.5).any() or (ctx["arable"][sl] > 0).any():
                jobs.append((i // B, j // B, bx0, by0, w, h))
    log(f"land cover: {len(jobs)} blocks")
    profile = {"driver": "GTiff", "width": cols, "height": rows, "count": 3, "dtype": "uint8",
               "crs": "EPSG:3857", "transform": from_origin(coarse.x0, coarse.y0, res, res), "nodata": 0,
               "tiled": True, "blockxsize": 512, "blockysize": 512, "compress": "deflate",
               "BIGTIFF": "YES", "SPARSE_OK": "TRUE"}
    tif = args.out / "farm5.tif"
    n_cls = max(CLASS_NAMES) + 1
    counts = np.zeros(n_cls, np.int64)
    workers = args.workers or dcfg["workers"] or os.cpu_count() or 1
    fl = [(g, STATE_CLASS[s], a, sh) for g, s, a, _, sh in fields]
    yards = [g for g, k, _ in buildings if k == "yard"]
    with rasterio.open(tif, "w", **profile) as dst:
        dst.update_tags(1, values=", ".join(f"{k} {v}" for k, v in CLASS_NAMES.items()))
        dst.update_tags(2, values="field direction, degrees 0-179 (255 none)")
        dst.update_tags(3, values="per-field shade 0-255")
        with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world), dcfg, c, ff, fl, yards,
                                                                str(args.forest))) as pool:
            for n, (i, j, arr, ang, shade) in enumerate(pool.imap_unordered(_run, jobs), start=1):
                win = Window(j * B, i * B, arr.shape[1], arr.shape[0])
                dst.write(arr, 1, window=win)
                dst.write(ang, 2, window=win)
                dst.write(shade, 3, window=win)
                counts += np.bincount(arr.ravel(), minlength=n_cls)[:n_cls]
                if n % max(1, len(jobs) // 10) == 0 or n == len(jobs):
                    log(f"  {n}/{len(jobs)} blocks")
    with rasterio.open(tif, "r+") as dst:
        dst.build_overviews([2, 4, 8, 16, 32, 64, 128], Resampling.nearest)
    tot = max(counts[1:].sum(), 1)
    log("land cover: " + ", ".join(f"{name} {100 * counts[k] / tot:.1f}%" for k, name in CLASS_NAMES.items()))


if __name__ == "__main__":
    main()

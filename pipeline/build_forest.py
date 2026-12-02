"""Grow the forests and woodlands (data/forest/) on the finished world.

Run after build_world.py (dem5 isn't needed; the forest uses the same shore and
fields). Rules and their settings: worldgen/forest.py and `forest:` in world.yml.

  1. Pre-pass at 50 m: for each forest district, pick a cover between 60 and 75 % that
     gives at least two large forests (thinning to pockets near the desert, a large
     forest by woodland cities); place 1 sizeable forest + 3 small woodlands in each
     other district (broadleaf in pasture and fields, pine in mountains, none in hills);
     label each forest so it keeps one name.
  2. 5 m blocks in parallel: apply every buffer, decide broadleaf or conifer.
  3. Outputs:
       data/forest/forest5.tif        tree type per 5 m pixel (0 none, 1 broadleaf, 2 conifer)
       data/forest/forests.geojson    one (multi)polygon per named forest, wood or copse
       data/forest/forest_labels.geojson  name points, larger forests from lower zooms

Usage:
    python pipeline/build_forest.py
    python pipeline/build_forest.py --bbox 0.24 -0.16 0.56 0.13    # one area, for previews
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
import rasterio
import shapely
import yaml
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, gaussian_filter, label
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape
from shapely.ops import polylabel
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import _TO3857, load_coarse, to3857
from worldgen.detail import DEFAULTS as DETAIL_DEFAULTS
from worldgen.detail import merge
from worldgen.export import to_wgs84
from worldgen.forest import (
    DEFAULTS,
    TYPE_CONIFER,
    ForestFields,
    ForestVectors,
    blob_field,
    desert_thinning,
    forest_block,
    forest_noise,
    name_forests,
)
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent


# --- inputs --------------------------------------------------------------------------------
def load_vectors(world: Path) -> dict:
    def feats(name):
        p = world / f"{name}.geojson"
        return json.loads(p.read_text())["features"] if p.exists() else []

    out = {
        "rivers": [(to3857(shape(f["geometry"])), int(f["properties"].get("order") or 1)) for f in feats("rivers")],
        "lakes": [to3857(shape(f["geometry"])) for f in feats("lakes")],
        "crossings": [to3857(shape(f["geometry"])) for f in feats("crossings")],
        "cities": [], "settlements": [],
        "rides": [(to3857(shape(f["geometry"])), f["properties"]["class"]) for f in feats("roads")
                  if f["properties"].get("class") in ("kings_road", "major_road")],
    }
    faction = {f["properties"]["id"]: f["properties"].get("faction") for f in feats("settlements")}
    out["woodland_cities"] = []
    for f in feats("footprints"):
        g = to3857(shape(f["geometry"]))
        city = f["properties"].get("kind") == "city"
        (out["cities"] if city else out["settlements"]).append(g)
        if city:
            out["woodland_cities"].append((g, faction.get(f["properties"].get("site"))))
    return out


class Index:
    def __init__(self, vecs: dict):
        self.items = {}
        for kind, items in vecs.items():
            geoms = [it[0] if isinstance(it, tuple) else it for it in items]
            self.items[kind] = (items, STRtree(geoms) if geoms else None)

    def near(self, bounds) -> ForestVectors:
        q = box(*bounds)
        return ForestVectors(**{k: [items[i] for i in tree.query(q)] if tree is not None else []
                                for k, (items, tree) in self.items.items() if k != "woodland_cities"})


# --- pre-pass at 50 m ------------------------------------------------------------------
def prepass(coarse, world: Path, dcfg: dict, c: dict, log) -> tuple[ForestFields, list[dict]]:
    res = coarse.res
    rows, cols = coarse.dem.shape
    from rasterio.transform import from_origin
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    regions = json.loads((world / "regions.geojson").read_text())["features"]
    reg_geoms = [to3857(shape(f["geometry"])) for f in regions]
    district = rasterize([(g, i + 1) for i, g in enumerate(reg_geoms)], out_shape=(rows, cols), transform=tr,
                         fill=0, dtype="int16").astype(np.int16) - 1
    vec = load_vectors(world)
    b = c["buffers"]

    allowed = coarse.shore_sd > b["coast_m"]
    allowed &= coarse.dem < c["treeline_m"]
    for t in c["no_trees"]:
        allowed &= coarse.weights.get(t, np.zeros_like(coarse.dem)) < 0.5
    if vec["lakes"]:
        allowed &= rasterize(vec["lakes"], out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8") == 0
    if vec["cities"]:
        cities = rasterize(vec["cities"], out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8") > 0
        allowed &= distance_transform_edt(~cities) * res > b["city_m"]

    def ring_field(polys, start, end, boost, rise=150.0, fall=200.0):
        mask = rasterize(polys, out_shape=(rows, cols), transform=tr, fill=0, dtype="uint8") > 0
        d = distance_transform_edt(~mask) * res
        return (boost * np.clip((d - start) / rise, 0, 1) * np.clip((end - d) / fall, 0, 1)).astype(np.float32)

    # More forest in a ring round each settlement, and a large forest by woodland cities.
    ring = np.zeros((rows, cols), np.float32)
    if vec["settlements"]:
        r = c["ring"]
        ring += ring_field(vec["settlements"], r["start_m"], r["end_m"], r["boost"])
    cf = c["city_forest"]
    wcities = [g for g, fac in vec["woodland_cities"] if fac in cf["factions"]]
    if wcities:
        ring += ring_field(wcities, cf["start_m"], cf["end_m"], cf["boost"], rise=300, fall=1000)

    # Near the desert, forest districts break up into sparse pockets.
    desert = coarse.weights.get("desert", np.zeros_like(coarse.dem)) > 0.5
    desert_near = np.zeros((rows, cols), np.float32)
    if desert.any():
        desert_near = np.clip(1 - distance_transform_edt(~desert) * res / c["desert"]["fade_m"], 0, 1)
        desert_near = desert_near.astype(np.float32)

    xs = coarse.x0 + (np.arange(cols) + 0.5) * res
    ys = coarse.y0 - (np.arange(rows) + 0.5) * res
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    land = coarse.shore_sd > 0
    F = np.full((rows, cols), -9.0, np.float32)
    rr, cc = np.nonzero(land)
    Xl, Yl = xs[cc], ys[rr]
    F[rr, cc] = (forest_noise(noise, Xl, Yl, c) + ring[rr, cc]
                 + desert_thinning(noise, Xl, Yl, desert_near[rr, cc], c))
    log("pre-pass fields done")

    # Thresholds per forest district: a cover in range that gives >= min_large large forests.
    # The cover is counted away from the desert, where the forest is meant to thin out.
    big_px = c["min_large_km2"] * 1e6 / res**2
    lo, hi = c["cover_range"]
    thresholds, report = {}, []
    terrain_of = [f["properties"].get("terrain") for f in regions]
    for i, f in enumerate(regions):
        if terrain_of[i] != "forest":
            continue
        m = (district == i) & allowed
        if m.sum() < 100:
            continue
        r0, r1 = np.nonzero(m.any(1))[0][[0, -1]]
        c0, c1 = np.nonzero(m.any(0))[0][[0, -1]]
        mm, fv = m[r0:r1 + 1, c0:c1 + 1], F[r0:r1 + 1, c0:c1 + 1]
        far = mm & (desert_near[r0:r1 + 1, c0:c1 + 1] < 0.2)
        vals = fv[far] if far.sum() > 100 else fv[mm]
        best = None
        for cover in np.arange(lo, hi + 1e-6, 0.01):
            t = float(np.quantile(vals, 1 - cover))
            lab, _ = label((fv > t) & mm, structure=np.ones((3, 3)))
            sizes = np.bincount(lab.ravel())[1:]
            large = int((sizes >= big_px).sum())
            score = (large >= c["min_large"], -abs(cover - c["cover"]))
            if best is None or score > best[0]:
                best = (score, t, cover, large)
        _, t, cover, large = best
        thresholds[i] = t
        report.append({"district": f["properties"].get("name"), "cover": round(float(cover), 2), "large": large})
    is_fd = np.isin(district, list(thresholds)) if thresholds else np.zeros_like(allowed)
    tmap = np.zeros((rows, cols), np.float32)
    for i, t in thresholds.items():
        tmap[district == i] = t
    num = gaussian_filter(tmap * is_fd, 6)
    den = gaussian_filter(is_fd.astype(np.float32), 6)
    mean_t = float(np.mean(list(thresholds.values()))) if thresholds else 0.0
    threshold = np.where(den > 1e-3, num / np.maximum(den, 1e-3), mean_t).astype(np.float32)

    # Other districts: one sizeable forest and a few small woodlands each, placed on sites.
    sites = place_woods(regions, district, allowed, vec, coarse, c, dcfg["seed"])
    B = np.full((rows, cols), -1.0, np.float32)
    B[rr, cc] = blob_field(noise, Xl, Yl, sites, c)

    wf = coarse.weights["forest"]
    g = wf * (F - threshold) + (1 - wf) * B
    forest50 = (g > 0) & allowed
    labels = split_forests(forest50, district, vec, coarse, c)
    n = int(labels.max())

    # About a third of the larger forests lean to conifers (pinewoods), the rest to broadleaf.
    k = c["conifer"]
    rng = np.random.default_rng(dcfg["seed"] + 5)
    lean = np.where(rng.random(n + 1) < k["pinewood_share"], k["pinewood_bias"], k["broadleaf_bias"])
    lean[0] = 0.0
    bias = gaussian_filter(lean[labels].astype(np.float32), 3)  # leanings fade over about 150 m
    sizes = np.bincount(labels.ravel(), minlength=n + 1)[1:] * res**2 / 1e6
    other_cover = []
    for i, f in enumerate(regions):
        if terrain_of[i] not in ("forest", None):
            m = district == i
            other_cover.append(f"{f['properties'].get('name')} ({terrain_of[i]}) {100 * forest50[m].mean():.1f}%")
    log(f"pre-pass: {n} woods ({int((sizes >= c['min_large_km2']).sum())} large); forest districts: "
        + ", ".join(f"{r['district']} {int(r['cover'] * 100)}%" for r in report))
    log("other districts: " + ", ".join(other_cover))
    dlab, (lr, lc) = distance_transform_edt(labels == 0, return_indices=True)
    near = np.where(dlab <= 4, labels[lr, lc], 0).astype(np.int32)
    ff = ForestFields(threshold=threshold, sites=sites, desert_near=desert_near, ring=ring, labels=labels,
                      district=district, bias=bias, near=near)
    return ff, regions


def place_woods(regions, district, allowed, vec, coarse, c, seed) -> np.ndarray:
    """Sites (x, y, radius) for the woods of districts that aren't forest: one sizeable
    forest and small_count small woodlands each, where trees may grow (not hills or
    desert), away from the district's edge, from settlements and from each other."""
    o = c["other"]
    res = coarse.res
    rows, cols = district.shape
    from rasterio.transform import from_origin
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    towns = vec["settlements"] + vec["cities"]
    town_d = (distance_transform_edt(rasterize(towns, out_shape=(rows, cols), transform=tr, fill=0,
                                               dtype="uint8") == 0) * res) if towns else np.full((rows, cols), 1e9)
    rng = np.random.default_rng(seed + 77)
    sites = []
    for i, f in enumerate(regions):
        terrain = f["properties"].get("terrain")
        if terrain == "forest" or terrain not in o["species"]:
            continue
        inside = district == i
        area = inside.sum() * res**2
        edge_d = distance_transform_edt(inside) * res
        ok = inside & allowed & (town_d > o["settlement_gap_m"])
        shares = [o["sizeable_share"]] + [o["small_share"]] * o["small_count"]
        total = sum(shares)
        if total > o["max_share"]:
            shares = [s * o["max_share"] / total for s in shares]
        chosen = []
        for share in shares:
            r = float(np.sqrt(share * area / np.pi))
            cand = ok & (edge_d > r + o["border_gap_m"])
            for cx, cy, cr in chosen:
                yy, xx = np.ogrid[:rows, :cols]
                px, py = (cx - coarse.x0) / res, (coarse.y0 - cy) / res
                cand &= (xx - px) ** 2 + (yy - py) ** 2 > ((cr + r + o["min_gap_m"]) / res) ** 2
            idx = np.flatnonzero(cand)
            if idx.size == 0:
                continue
            pick = idx[rng.integers(idx.size)]
            pr, pc = divmod(int(pick), cols)
            x, y = coarse.x0 + (pc + 0.5) * res, coarse.y0 - (pr + 0.5) * res
            chosen.append((x, y, r))
        sites.extend(chosen)
    return np.asarray(sites, np.float64).reshape(-1, 3)


def split_forests(forest50, district, vec, coarse, c) -> np.ndarray:
    """One id per forest. Forests joined only by narrow necks, across a big river or
    across a district border are separate forests (each gets its own name)."""
    from rasterio.transform import from_origin
    from scipy.ndimage import binary_erosion

    res = coarse.res
    tr = from_origin(coarse.x0, coarse.y0, res, res)
    mask = forest50.copy()
    big = [g for g, o in vec["rivers"] if o >= 3]
    if big:
        mask &= rasterize(big, out_shape=mask.shape, transform=tr, fill=0, dtype="uint8", all_touched=True) == 0
    # Cores: what's left after shaving split_m off every edge, cut at district borders.
    it = max(1, round(c["split_m"] / res))
    cores = binary_erosion(mask, structure=np.ones((3, 3)), iterations=it)
    key = np.where(cores, (district.astype(np.int64) + 2) * 10_000_000, 0)
    core_lab, _ = label(cores, structure=np.ones((3, 3)))
    key = np.where(cores, key + core_lab, 0)
    _, inv = np.unique(key, return_inverse=True)
    core_ids = inv.reshape(key.shape).astype(np.int32)  # 0 stays 0 (the smallest key)
    # Every pixel of a wood that has a core joins its nearest core; woods too small to
    # have a core (copses) keep their own id.
    comp, _ = label(forest50, structure=np.ones((3, 3)))
    with_core = np.zeros(comp.max() + 1, bool)
    with_core[np.unique(comp[core_ids > 0])] = True
    with_core[0] = False
    _, (ir, ic) = distance_transform_edt(core_ids == 0, return_indices=True)
    labels = np.where(with_core[comp], core_ids[ir, ic], 0).astype(np.int32)
    copse = forest50 & ~with_core[comp]
    _, cinv = np.unique(np.where(copse, comp, 0), return_inverse=True)
    labels = np.where(copse, cinv.reshape(comp.shape) + labels.max(), labels).astype(np.int32)
    labels[~forest50] = 0
    return labels


# --- workers ----------------------------------------------------------------------------------
_S: dict = {}


def _init(dem, world, dcfg, c, ff):
    _S["coarse"] = load_coarse(Path(dem), Path(world) / "regions.geojson", dcfg["shore"]["calm_m"])
    _S["index"] = Index(load_vectors(Path(world)))
    _S["dcfg"], _S["c"], _S["ff"] = dcfg, c, ff


def _run(job):
    i, j, x0, y0, w, h = job
    coarse, ff, dcfg, c = _S["coarse"], _S["ff"], _S["dcfg"], _S["c"]
    res, m = dcfg["resolution_m"], 64
    bx0, by0, W, H = x0 - m * res, y0 + m * res, w + 2 * m, h + 2 * m
    vec = _S["index"].near((bx0, by0 - H * res, bx0 + W * res, by0))
    g, kind = forest_block(coarse, ff, vec, dcfg, c, bx0, by0, W, H)
    # Trace each forest's edge separately (with one pixel to spare) and clip it to the
    # block, so neighbouring forests keep their own outlines and names.
    g1 = g[m - 1:m + h + 1, m - 1:m + w + 1]
    xs = x0 + (np.arange(-1, w + 1) + 0.5) * res
    ys = y0 - (np.arange(-1, h + 1) + 0.5) * res
    rr = np.clip(((coarse.y0 - ys) // coarse.res).astype(int), 0, ff.near.shape[0] - 1)
    cc = np.clip(((xs - coarse.x0) // coarse.res).astype(int), 0, ff.near.shape[1] - 1)
    owner = ff.near[rr[:, None], cc[None, :]]
    clip = box(x0, y0 - h * res, x0 + w * res, y0)
    polys = []
    for fid in np.unique(owner[g1 > 0]):
        gi = np.where(owner == fid, g1, -1.0)
        gen = contourpy.contour_generator(xs, ys[::-1], gi[::-1], fill_type=contourpy.FillType.OuterOffset)
        pts, offs = gen.filled(0.0, 1e12)
        for p, o in zip(pts, offs):
            rings = [p[o[k]:o[k + 1]] for k in range(len(o) - 1)]
            poly = Polygon(rings[0], rings[1:]).buffer(0).intersection(clip)
            for q in getattr(poly, "geoms", [poly]):
                if q.geom_type == "Polygon" and q.area > 0:
                    polys.append((int(fid), q.wkb))
    kind = kind[m:m + h, m:m + w]
    # Count broadleaf / conifer pixels per pre-pass forest, for its tree mix.
    cs = ((np.arange(w) + 0.5) * res + x0 - coarse.x0) // coarse.res
    rs = (coarse.y0 - (y0 - (np.arange(h) + 0.5) * res)) // coarse.res
    lab = ff.labels[np.clip(rs.astype(int), 0, ff.labels.shape[0] - 1)[:, None],
                    np.clip(cs.astype(int), 0, ff.labels.shape[1] - 1)[None, :]]
    tree = kind > 0
    ids, counts = np.unique(lab[tree], return_counts=True)
    cids, ccounts = np.unique(lab[kind == TYPE_CONIFER], return_counts=True)
    return i, j, kind, polys, dict(zip(ids.tolist(), counts.tolist())), dict(zip(cids.tolist(), ccounts.tolist()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "forest")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    started = time.time()

    def log(msg):
        print(f"[{time.time() - started:5.0f}s] {msg}", flush=True)

    world_cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    dcfg = merge(DETAIL_DEFAULTS, world_cfg.get("detail"))
    dcfg["seed"] = world_cfg["seed"]
    c = merge(DEFAULTS, world_cfg.get("forest"))
    coarse = load_coarse(args.dem, args.world / "regions.geojson", dcfg["shore"]["calm_m"])
    ff, regions = prepass(coarse, args.world, dcfg, c, log)

    res, B = float(dcfg["resolution_m"]), int(dcfg["block_px"])
    ratio = round(coarse.res / res)
    rows, cols = coarse.dem.shape[0] * ratio, coarse.dem.shape[1] * ratio
    area = None
    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        bb = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], bb[0]), min(a[1], bb[1]), max(a[0], bb[0]), max(a[1], bb[1]))
    jobs = []
    for i in range(0, rows, B):
        for j in range(0, cols, B):
            h, w = min(B, rows - i), min(B, cols - j)
            bx0, by0 = coarse.x0 + j * res, coarse.y0 - i * res
            if area is not None and not area.intersects(box(bx0, by0 - h * res, bx0 + w * res, by0)):
                continue
            win = ff.labels[max(i // ratio - 1, 0):(i + h) // ratio + 2, max(j // ratio - 1, 0):(j + w) // ratio + 2]
            if (win > 0).any():
                jobs.append((i // B, j // B, bx0, by0, w, h))
    log(f"{len(jobs)} blocks of {B} px at {res:g} m")

    args.out.mkdir(parents=True, exist_ok=True)
    tif = args.out / "forest5.tif"
    profile = {"driver": "GTiff", "width": cols, "height": rows, "count": 1, "dtype": "uint8",
               "crs": "EPSG:3857", "transform": rasterio.transform.from_origin(coarse.x0, coarse.y0, res, res),
               "nodata": 0, "tiled": True, "blockxsize": 512, "blockysize": 512, "compress": "deflate",
               "BIGTIFF": "YES", "SPARSE_OK": "TRUE"}
    workers = args.workers or dcfg["workers"] or os.cpu_count() or 1
    pieces, total, conifer = {}, {}, {}
    with rasterio.open(tif, "w", **profile) as dst:
        dst.update_tags(1, values="0 none, 1 broadleaf, 2 conifer")
        with Pool(workers, initializer=_init, initargs=(str(args.dem), str(args.world), dcfg, c, ff)) as pool:
            for n, (i, j, kind, polys, tot, con) in enumerate(pool.imap_unordered(_run, jobs), start=1):
                dst.write(kind, 1, window=Window(j * B, i * B, kind.shape[1], kind.shape[0]))
                for fid, wkb in polys:
                    pieces.setdefault(fid, []).append(shapely.from_wkb(wkb))
                for k, v in tot.items():
                    total[k] = total.get(k, 0) + v
                for k, v in con.items():
                    conifer[k] = conifer.get(k, 0) + v
                if n % max(1, len(jobs) // 10) == 0 or n == len(jobs):
                    log(f"  {n}/{len(jobs)} blocks")
    with rasterio.open(tif, "r+") as dst:
        dst.build_overviews([2, 4, 8, 16, 32, 64, 128], Resampling.mode)
    log("overviews built; joining forest outlines ...")

    groups: dict[int, list[Polygon]] = {}
    next_id = int(ff.labels.max()) + 1
    for fid, ps in pieces.items():
        merged = shapely.union_all(ps, grid_size=0.01)
        parts = list(getattr(merged, "geoms", [merged]))
        for p in parts:
            if p.is_empty or p.area < 400:  # specks under 0.04 ha
                continue
            p = p.simplify(2.0)
            if fid == 0:  # woods the pre-pass didn't see: each piece of 2 ha or more is a copse
                if p.area < 2e4:
                    continue
                groups[next_id] = [p]
                next_id += 1
            else:
                groups.setdefault(fid, []).append(p)
    forests = []
    for fid, ps in groups.items():
        geom = ps[0] if len(ps) == 1 else MultiPolygon(ps)
        main_part = max(ps, key=lambda q: q.area)
        lp = polylabel(main_part, tolerance=20)
        r = int((coarse.y0 - lp.y) // coarse.res)
        cc_ = int((lp.x - coarse.x0) // coarse.res)
        d = int(ff.district[r, cc_]) if 0 <= r < ff.district.shape[0] and 0 <= cc_ < ff.district.shape[1] else -1
        forests.append({"fid": fid, "geom": geom, "label": lp, "area_km2": geom.area / 1e6,
                        "conifer_pct": round(100 * conifer.get(fid, 0) / max(total.get(fid, 1), 1)),
                        "district": regions[d]["properties"].get("name") if d >= 0 else None})
    name_forests(forests, c, dcfg["seed"])

    feats, labels = [], []
    for k, f in enumerate(sorted(forests, key=lambda f: -f["area_km2"])):
        props = {"id": f"forest_{k}", "name": f["name"], "kind": f["kind"], "area_km2": round(f["area_km2"], 2),
                 "conifer_pct": f["conifer_pct"], "district": f["district"], "story_id": None}
        z = 9 if f["kind"] == "forest" else 12 if f["kind"] == "wood" else 14
        feats.append({"type": "Feature", "properties": props, "geometry": mapping(to_wgs84(f["geom"])),
                      "tippecanoe": {"minzoom": 8}})
        labels.append({"type": "Feature", "properties": {**props, "id": f"forest_label_{k}"},
                       "geometry": mapping(to_wgs84(f["label"])), "tippecanoe": {"minzoom": z}})
    for name, fs in (("forests", feats), ("forest_labels", labels)):
        (args.out / f"{name}.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": fs},
                                                              separators=(",", ":")))
    n_f = sum(f["kind"] == "forest" for f in forests)
    log(f"wrote {len(forests)} named woodlands ({n_f} large forests), "
        f"{sum(f['area_km2'] for f in forests):.0f} km2 of trees -> {args.out}")


if __name__ == "__main__":
    main()

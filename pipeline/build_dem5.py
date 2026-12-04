"""Build the 5 m height map (data/terrain/dem5.tif) from the finished 50 m world.

Run after build_world.py. The 50 m world decides everything big (coastline, ridges,
valleys, lakes, town sites); this adds 5 m detail on top, block by block and in
parallel, only over land and a coastal strip of sea (see worldgen/detail.py).

Usage:
    python pipeline/build_dem5.py                       # the whole island
    python pipeline/build_dem5.py --bbox -0.2 -0.2 0.1 0.1   # just an area (lon/lat), for testing
    python pipeline/build_dem5.py --workers 4

Output: data/terrain/dem5.tif, a tiled BigTIFF in EPSG:3857 holding heights as
int16 decimetres (scale 0.1; QGIS shows metres). Open sea beyond the coastal strip
is left empty (nodata) and the relief renderer falls back to the 50 m map there.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import rasterio
import shapely
import yaml
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import box, shape
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worldgen.detail import DEFAULTS, TERRAINS, Coarse, Vectors, build_block, merge

ROOT = Path(__file__).resolve().parent.parent
NODATA = -32768


# --- loading (runs once in each worker) -----------------------------------------------
def load_coarse(dem_path: Path, regions_path: Path, calm_m: float = 300) -> Coarse:
    with rasterio.open(dem_path) as src:
        dem = src.read(1).astype(np.float32)
        t = src.transform
    x0, y0, res = t.c, t.f, t.a

    weights = {}
    codes = np.zeros(dem.shape, np.uint8)
    if regions_path.exists():
        feats = json.loads(regions_path.read_text())["features"]
        shapes = [(to3857(shape(f["geometry"])), TERRAINS.index(f["properties"]["terrain"]) + 1)
                  for f in feats if f["properties"].get("terrain") in TERRAINS]
        if shapes:
            codes = rasterize(shapes, out_shape=dem.shape, transform=t, fill=0, dtype="uint8")
    for i, name in enumerate(TERRAINS, start=1):
        # Soft weights: landform detail fades across a region border over ~300 m.
        weights[name] = gaussian_filter((codes == i).astype(np.float32), 300 / res)

    land = dem > 0
    coast_dist = ((distance_transform_edt(land) - distance_transform_edt(~land)) * res).astype(np.float32)
    upland = gaussian_filter(grey_dilation(np.clip(dem, 0, None), size=(5, 5)), 1.5).astype(np.float32)
    # Soften pixel-to-pixel steps in the 50 m map before it's enlarged 10x, or they show
    # as a plaid of 50 m squares. Not near the shore, so the coastline doesn't move.
    soft = gaussian_filter(dem, 0.9)
    near_shore = np.clip((np.abs(coast_dist) - 100) / 200, 0, 1)
    dem = (dem + near_shore * (soft - dem)).astype(np.float32)
    shore_sd = smooth_shore_distance(land, coast_dist, res)
    # Ports and shore towns keep the 50 m coastline: the shore may only wander away from them.
    world = regions_path.parent
    fixed = []
    for name, buf in (("footprints", 150), ("ports", 250)):
        p = world / f"{name}.geojson"
        if p.exists():
            fixed += [to3857(shape(f["geometry"])).buffer(buf) for f in json.loads(p.read_text())["features"]]
    calm = np.ones(dem.shape, np.float32)
    if fixed:
        held = rasterize(fixed, out_shape=dem.shape, transform=t, fill=0, dtype="uint8", all_touched=True) > 0
        calm = np.clip(distance_transform_edt(~held) * res / calm_m, 0, 1).astype(np.float32)
    return Coarse(dem=dem, x0=x0, y0=y0, res=res, weights=weights, coast_dist=coast_dist, upland=upland,
                  shore_sd=shore_sd, calm=calm)


def smooth_shore_distance(land: np.ndarray, coast_dist: np.ndarray, res: float) -> np.ndarray:
    """Signed distance to the shore (+ on land) without the 50 m staircase: near the
    shore it comes from a softened land mask (level / steepness), further away from the
    plain distance transform."""
    soft = gaussian_filter(land.astype(np.float32), 1.3) - 0.5
    gy, gx = np.gradient(soft, res)
    steep = np.maximum(np.hypot(gx, gy), 1e-6)
    near = np.abs(soft) < 0.4
    return np.where(near, soft / steep, coast_dist).astype(np.float32)


_TO3857 = Transformer.from_crs(4326, 3857, always_xy=True)


def to3857(geom):
    return shapely.transform(geom, lambda xy: np.column_stack(_TO3857.transform(xy[:, 0], xy[:, 1])))


def polygons_3857(features) -> list:
    """Polygon features read back from GeoJSON, in Web Mercator, repaired: the round trip
    through lon/lat can leave a ring very slightly self-touching, which makes GEOS unions
    fail ("side location conflict"). Keeps only the polygonal parts."""
    out = []
    for f in features:
        g = shapely.make_valid(to3857(shapely.geometry.shape(f["geometry"])))
        parts = getattr(g, "geoms", [g])
        out += [p for p in parts if p.geom_type in ("Polygon", "MultiPolygon") and not p.is_empty]
    return out


def safe_union(geoms):
    """Union that snaps to a 1 cm grid, which sidesteps GEOS topology errors on near-touching
    rings. An empty Polygon if there is nothing to union."""
    from shapely.geometry import Polygon

    return shapely.union_all(geoms, grid_size=0.01) if len(geoms) else Polygon()


def load_vectors(world: Path) -> dict:
    def feats(name):
        p = world / f"{name}.geojson"
        return json.loads(p.read_text())["features"] if p.exists() else []

    rivers = [(to3857(shape(f["geometry"])), int(f["properties"].get("order") or 1)) for f in feats("rivers")]
    lakes = [to3857(shape(f["geometry"])) for f in feats("lakes")]
    towns = [to3857(shape(f["geometry"])) for f in feats("footprints")]
    roads = [(to3857(shape(f["geometry"])), f["properties"]["class"]) for f in feats("roads")
             if f["properties"].get("class") in ("kings_road", "major_road", "minor_road")]
    return {"rivers": rivers, "lakes": lakes, "towns": towns, "roads": roads}


class Index:
    """Spatial index so each block only rasterises the features near it."""

    def __init__(self, vecs: dict):
        self.items = {}
        for kind, items in vecs.items():
            geoms = [it[0] if isinstance(it, tuple) else it for it in items]
            self.items[kind] = (items, STRtree(geoms) if geoms else None)

    def near(self, bounds) -> Vectors:
        out = {}
        for kind, (items, tree) in self.items.items():
            out[kind] = [items[i] for i in tree.query(box(*bounds))] if tree is not None else []
        return Vectors(**out)


_STATE: dict = {}


def _init_worker(dem_path, regions_path, world, cfg):
    _STATE["coarse"] = load_coarse(Path(dem_path), Path(regions_path), cfg["shore"]["calm_m"])
    _STATE["index"] = Index(load_vectors(Path(world)))
    _STATE["cfg"] = cfg


def _run_block(job):
    i, j, x0, y0, w, h = job
    cfg, coarse = _STATE["cfg"], _STATE["coarse"]
    res, m = cfg["resolution_m"], cfg["margin_px"]
    bx0, by0 = x0 - m * res, y0 + m * res
    W, H = w + 2 * m, h + 2 * m
    vec = _STATE["index"].near((bx0, by0 - H * res, bx0 + W * res, by0))
    heights = build_block(coarse, vec, cfg, bx0, by0, W, H)[m:m + h, m:m + w]
    # Open sea beyond the coastal strip stays empty.
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    keep = coarse.sample(coarse.coast_dist, xs, ys) > -cfg["coastal_strip_m"]
    out = np.where(keep, np.clip(np.round(heights * 10), -32767, 32767), NODATA).astype(np.int16)
    return i, j, out


# --- main ----------------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--world", type=Path, default=ROOT / "data" / "world")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "terrain" / "dem5.tif")
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"),
                        help="only build blocks touching this lon/lat box (for testing)")
    parser.add_argument("--workers", type=int, default=None, help="default: detail.workers, or one per core")
    args = parser.parse_args()

    world_cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    cfg = merge(DEFAULTS, world_cfg.get("detail"))
    cfg["seed"] = world_cfg["seed"]
    res, B = float(cfg["resolution_m"]), int(cfg["block_px"])
    started = time.time()

    with rasterio.open(args.dem) as src:
        t, rows50, cols50 = src.transform, src.height, src.width
    x0, y0, res50 = t.c, t.f, t.a
    ratio = res50 / res
    if abs(ratio - round(ratio)) > 1e-6:
        sys.exit(f"detail.resolution_m ({res}) must divide the 50 m map's pixel size ({res50}) exactly")
    ratio = round(ratio)
    cols, rows = cols50 * ratio, rows50 * ratio

    print(f"5 m grid: {cols} x {rows} px ({cols * rows / 1e9:.2f} billion), blocks of {B} px", flush=True)
    coarse = load_coarse(args.dem, args.world / "regions.geojson", cfg["shore"]["calm_m"])
    strip = cfg["coastal_strip_m"]

    if args.bbox:
        a = _TO3857.transform(args.bbox[0], args.bbox[1])
        b = _TO3857.transform(args.bbox[2], args.bbox[3])
        area = box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    else:
        area = None

    jobs = []
    for i in range(0, rows, B):
        for j in range(0, cols, B):
            h, w = min(B, rows - i), min(B, cols - j)
            bx0, by0 = x0 + j * res, y0 - i * res
            if area is not None and not area.intersects(box(bx0, by0 - h * res, bx0 + w * res, by0)):
                continue
            # Skip blocks that are all open sea beyond the coastal strip.
            r0, r1 = i // ratio, -(-(i + h) // ratio)
            c0, c1 = j // ratio, -(-(j + w) // ratio)
            if (coarse.coast_dist[r0:r1, c0:c1] > -strip).any():
                jobs.append((i // B, j // B, bx0, by0, w, h))
    del coarse
    print(f"{len(jobs)} blocks to build (land and the {strip / 1000:g} km coastal strip)", flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    profile = {"driver": "GTiff", "width": cols, "height": rows, "count": 1, "dtype": "int16", "crs": "EPSG:3857",
                   "transform": rasterio.transform.from_origin(x0, y0, res, res), "nodata": NODATA,
                   "tiled": True, "blockxsize": 512, "blockysize": 512, "compress": "deflate", "predictor": 2,
                   "BIGTIFF": "YES", "SPARSE_OK": "TRUE"}
    workers = args.workers or cfg["workers"] or os.cpu_count() or 1
    init = (str(args.dem), str(args.world / "regions.geojson"), str(args.world), cfg)
    lo, hi = np.inf, -np.inf
    with rasterio.open(args.out, "w", **profile) as dst:
        dst.scales = (0.1,)
        dst.units = ("metres",)
        dst.update_tags(1, units="decimetres (scale 0.1 = metres)", source="build_dem5.py")
        with Pool(workers, initializer=_init_worker, initargs=init) as pool:
            for n, (i, j, arr) in enumerate(pool.imap_unordered(_run_block, jobs), start=1):
                dst.write(arr, 1, window=Window(j * B, i * B, arr.shape[1], arr.shape[0]))
                valid = arr[arr != NODATA]
                if valid.size:
                    lo, hi = min(lo, valid.min() / 10), max(hi, valid.max() / 10)
                if n % max(1, len(jobs) // 20) == 0 or n == len(jobs):
                    el = time.time() - started
                    print(f"  {n}/{len(jobs)} blocks, {el:.0f}s elapsed, "
                          f"~{el / n * (len(jobs) - n):.0f}s to go", flush=True)

    size = args.out.stat().st_size / 1e9
    print(f"wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}: "
          f"{lo:.1f} to {hi:.1f} m, {size:.2f} GB, {time.time() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()

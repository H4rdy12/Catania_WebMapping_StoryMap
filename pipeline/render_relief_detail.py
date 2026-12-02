"""Render close-up shaded relief (z13 and up) from the 5 m height map -> relief5.pmtiles.

Same look as render_relief.py (palette colours, biome tints, hillshade + curvature,
TerraTexture-style); only the heights come from data/terrain/dem5.tif, read a window
at a time so the 5 m map never has to fit in memory.

Only tiles over land and the coastal strip are made. The web map draws this layer on
top of relief.pmtiles from z13, so the open sea (no tiles here) shows the 50 m relief
enlarged, which is all there is out there anyway.

Usage:
    python pipeline/render_relief_detail.py                 # z13 to the 5 m map's own zoom (z15)
    python pipeline/render_relief_detail.py --maxzoom 14 --workers 4
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import rasterio
import yaml
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from rasterio.enums import Resampling
from rasterio.windows import Window
from scipy.ndimage import distance_transform_edt, map_coordinates

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_relief import BLOCK, HALF, TILE, Renderer, pixel_m
from worldgen.detail import DEFAULTS, merge

ROOT = Path(__file__).resolve().parent.parent


class DetailRenderer(Renderer):
    """The 50 m renderer, sampling heights from the 5 m map where it has them."""

    def __init__(self, dem50: Path, dem5: Path, palette: dict, regions: Path, cfg_render: dict):
        super().__init__(dem50, palette, regions, cfg_render)
        self.dem5_path = dem5
        self._src = None
        with rasterio.open(dem5) as s:
            self.x5, self.y5, self.res5 = s.transform.c, s.transform.f, s.transform.a
            self.w5, self.h5, self.scale5 = s.width, s.height, s.scales[0]

    @property
    def src(self):
        if self._src is None:  # opened lazily: one handle per worker process
            self._src = rasterio.open(self.dem5_path)
        return self._src

    def sample(self, z, px0, py0, w, h):
        coarse = super().sample(z, px0, py0, w, h)
        pm = pixel_m(z)
        f = max(1, round(pm / self.res5))  # read the 5 m map averaged down to about this zoom's pixel
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        c0 = math.floor((xs[0] - self.x5) / self.res5) - 3 * f
        c1 = math.ceil((xs[-1] - self.x5) / self.res5) + 3 * f
        r0 = math.floor((self.y5 - ys[0]) / self.res5) - 3 * f
        r1 = math.ceil((self.y5 - ys[-1]) / self.res5) + 3 * f
        c0, r0 = max(c0, 0), max(r0, 0)
        c1, r1 = min(c1, self.w5), min(r1, self.h5)
        if c1 - c0 < 2 or r1 - r0 < 2:
            return coarse
        win = Window(c0, r0, c1 - c0, r1 - r0)
        out_h, out_w = max(2, -(-(r1 - r0) // f)), max(2, -(-(c1 - c0) // f))
        a = self.src.read(1, window=win, out_shape=(out_h, out_w), resampling=Resampling.average, masked=True)
        if a.mask.all():
            return coarse
        lres_x, lres_y = (c1 - c0) * self.res5 / out_w, (r1 - r0) * self.res5 / out_h
        cc = (xs - (self.x5 + c0 * self.res5)) / lres_x - 0.5
        rr = ((self.y5 - r0 * self.res5) - ys) / lres_y - 0.5
        C, R = np.meshgrid(cc, rr)
        valid = (~np.ma.getmaskarray(a)).astype(np.float32)
        vals = a.filled(0).astype(np.float32) * self.scale5
        # Normalised interpolation: blends smoothly into the 50 m map where the 5 m map ends.
        wsum = map_coordinates(valid, [R, C], order=1, mode="constant", cval=0)
        vsum = map_coordinates(vals * valid, [R, C], order=1, mode="constant", cval=0)
        fine = np.where(wsum > 1e-3, vsum / np.maximum(wsum, 1e-3), coarse)
        mix = np.clip(wsum, 0, 1)
        return (fine * mix + coarse * (1 - mix)).astype(np.float32)


def lon(x):
    return x / HALF * 180


def lat(y):
    return math.degrees(2 * math.atan(math.exp(y / 6378137)) - math.pi / 2)


# --- workers ---------------------------------------------------------------------------
_R: dict = {}


def _init(dem50, dem5, palette, regions, quality):
    _R["r"] = DetailRenderer(Path(dem50), Path(dem5), palette, Path(regions), palette["render"])
    _R["q"] = quality


def _render(job):
    z, bx, by, nx, ny, keep, stats = job
    img = _R["r"].render_block(z, bx, by, nx, ny, stats)
    out = []
    for i, j in keep:
        tile = img[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE]
        buf = io.BytesIO()
        Image.fromarray(tile, "RGB").save(buf, "WEBP", quality=_R["q"], method=4)
        out.append((zxy_to_tileid(z, bx + i, by + j), buf.getvalue()))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--dem5", type=Path, default=ROOT / "data" / "terrain" / "dem5.tif")
    parser.add_argument("--regions", type=Path, default=ROOT / "data" / "world" / "regions.geojson")
    parser.add_argument("--palette", type=Path, default=ROOT / "config" / "palette.json")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "public" / "tiles" / "relief5.pmtiles")
    parser.add_argument("--minzoom", type=int, default=13)
    parser.add_argument("--maxzoom", type=int, default=None, help="default: the zoom matching the 5 m map")
    parser.add_argument("--quality", type=int, default=88)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"),
                        help="only render tiles inside this lon/lat box (for testing)")
    args = parser.parse_args()
    started = time.time()

    palette = json.loads(args.palette.read_text())
    detail = merge(DEFAULTS, yaml.safe_load(args.config.read_text(encoding="utf-8")).get("detail"))
    r = DetailRenderer(args.dem, args.dem5, palette, args.regions, palette["render"])
    maxzoom = args.maxzoom or next(z for z in range(30) if pixel_m(z) < r.res5)

    # Which 50 m pixels need close-up tiles: land, plus the coastal strip of sea.
    dem = r.levels[0]
    land = dem > 0
    near = (distance_transform_edt(~land) * r.res) < detail["coastal_strip_m"]

    def wanted(z, tx, ty):
        pm = pixel_m(z)
        x0, x1 = -HALF + tx * TILE * pm, -HALF + (tx + 1) * TILE * pm
        y0, y1 = HALF - ty * TILE * pm, HALF - (ty + 1) * TILE * pm
        c0, c1 = int((x0 - r.x0) / r.res), math.ceil((x1 - r.x0) / r.res)
        r0, r1 = int((r.y0 - y0) / r.res), math.ceil((r.y0 - y1) / r.res)
        c0, r0 = max(c0, 0), max(r0, 0)
        if args.bbox:
            bw, bs, be, bn = args.bbox
            if lon(x1) < bw or lon(x0) > be or lat(y0) < bs or lat(y1) > bn:
                return False
        return c1 > c0 and r1 > r0 and bool(near[r0:r1, c0:c1].any())

    workers = args.workers or detail["workers"] or os.cpu_count() or 1
    tiles_out = []
    init = (str(args.dem), str(args.dem5), palette, str(args.regions), args.quality)
    with Pool(workers, initializer=_init, initargs=init) as pool:
        for z in range(args.minzoom, maxzoom + 1):
            n = 2**z
            tx0, tx1 = int((r.x0 + HALF) / (2 * HALF) * n), int((r.x1 + HALF) / (2 * HALF) * n)
            ty0, ty1 = int((HALF - r.y0) / (2 * HALF) * n), int((HALF - r.y1) / (2 * HALF) * n)
            tiles = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1) if wanted(z, tx, ty)]
            stats = r.stats(z, tiles)
            have = set(tiles)
            jobs = []
            for by in range(ty0, ty1 + 1, BLOCK):
                for bx in range(tx0, tx1 + 1, BLOCK):
                    nx, ny = min(BLOCK, tx1 + 1 - bx), min(BLOCK, ty1 + 1 - by)
                    keep = [(i, j) for j in range(ny) for i in range(nx) if (bx + i, by + j) in have]
                    if keep:
                        jobs.append((z, bx, by, nx, ny, keep, stats))
            for done, out in enumerate(pool.imap_unordered(_render, jobs), start=1):
                tiles_out.extend(out)
                if done % max(1, len(jobs) // 10) == 0 or done == len(jobs):
                    print(f"  z{z}: {done}/{len(jobs)} blocks, {time.time() - started:.0f}s", flush=True)
            print(f"  z{z}: {len(tiles)} tiles", flush=True)

    tiles_out.sort()
    x0, y0 = r.x5, r.y5
    x1, y1 = r.x5 + r.w5 * r.res5, r.y5 - r.h5 * r.res5
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("wb") as fh:
        w = Writer(fh)
        for tid, data in tiles_out:
            w.write_tile(tid, data)
        w.finalize(
            {
                "tile_type": TileType.WEBP, "tile_compression": Compression.NONE,
                "min_zoom": args.minzoom, "max_zoom": maxzoom,
                "min_lon_e7": int(lon(x0) * 1e7), "min_lat_e7": int(lat(y1) * 1e7),
                "max_lon_e7": int(lon(x1) * 1e7), "max_lat_e7": int(lat(y0) * 1e7),
                "center_zoom": args.minzoom,
                "center_lon_e7": int(lon((x0 + x1) / 2) * 1e7), "center_lat_e7": int(lat((y0 + y1) / 2) * 1e7),
            },
            {"name": "relief5", "description": "Close-up shaded relief from the 5 m height map"},
        )
    print(f"wrote {args.out.name}: {len(tiles_out)} tiles, z{args.minzoom}-{maxzoom}, "
          f"{args.out.stat().st_size / 1e6:.1f} MB, {time.time() - started:.0f}s")


if __name__ == "__main__":
    sys.exit(main())

"""Render the forest canopy (canopy.pmtiles): satellite-style tree cover, z8-16.

Reads the tree types from data/forest/forest5.tif (build_forest.py) and draws them as
see-through WebP tiles that sit on top of the relief:

  far out (z8-11)   a mottled dark green, tone varying from stand to stand
  mid (z12-15)      clumps and clusters of trees, finer as you zoom in
  close (z16)       individual crowns: round domes for broadleaf (about 8 m), smaller,
                    darker, pointed crowns for conifers (about 5.5 m), lit from the
                    north-west, with shadow in the gaps
  everywhere        the terrain's own hillshade, so hills show through the woods; a
                    darker rim at the forest edge and a short shadow cast on the
                    ground to the south-east

Usage:
    python pipeline/render_forest.py
    python pipeline/render_forest.py --bbox 0.24 -0.16 0.56 0.13 --workers 2   # an area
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
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from rasterio.enums import Resampling
from rasterio.windows import Window
from scipy.ndimage import binary_dilation, distance_transform_edt, gaussian_filter
from TerraTexture.derivatives import hillshade

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_relief import BLOCK, HALF, TILE, Renderer, pixel_m
from render_relief_detail import DetailRenderer, lat, lon
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent
MARGIN = 16

BROADLEAF = np.array([52, 86, 38], np.float32)  # dark leaf green
CONIFER = np.array([30, 58, 42], np.float32)  # darker, a little blue
SHADOW = np.array([12, 22, 10], np.float32)
TREE_H = (18.0, 24.0)  # typical canopy height in metres: broadleaf, conifer


class Canopy:
    def __init__(self, dem: Path, dem5: Path | None, forest: Path, palette: dict, regions: Path, seed: int):
        if dem5 is not None and dem5.exists():
            self.heights = DetailRenderer(dem, dem5, palette, regions, palette["render"])
        else:
            self.heights = Renderer(dem, palette, regions, palette["render"])
        self.forest_path = forest
        self._src = None
        with rasterio.open(forest) as s:
            self.fx0, self.fy0, self.fres = s.transform.c, s.transform.f, s.transform.a
            self.fw, self.fh = s.width, s.height
        self.noise = Noise(seed + 23)

    @property
    def src(self):
        if self._src is None:
            self._src = rasterio.open(self.forest_path)
        return self._src

    def types(self, z, px0, py0, w, h) -> np.ndarray:
        """Tree type (0, 1, 2) at each pixel of a block, nearest neighbour."""
        pm = pixel_m(z)
        f = max(1, round(pm / self.fres))
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        c0 = max(math.floor((xs[0] - self.fx0) / self.fres) - f, 0)
        c1 = min(math.ceil((xs[-1] - self.fx0) / self.fres) + f, self.fw)
        r0 = max(math.floor((self.fy0 - ys[0]) / self.fres) - f, 0)
        r1 = min(math.ceil((self.fy0 - ys[-1]) / self.fres) + f, self.fh)
        if c1 - c0 < 1 or r1 - r0 < 1:
            return np.zeros((h, w), np.uint8)
        oh, ow = max(1, -(-(r1 - r0) // f)), max(1, -(-(c1 - c0) // f))
        a = self.src.read(1, window=Window(c0, r0, c1 - c0, r1 - r0), out_shape=(oh, ow), resampling=Resampling.nearest)
        lx, ly = (c1 - c0) * self.fres / ow, (r1 - r0) * self.fres / oh
        ci = np.floor((xs - (self.fx0 + c0 * self.fres)) / lx).astype(int)
        ri = np.floor(((self.fy0 - r0 * self.fres) - ys) / ly).astype(int)
        ok_c = (ci >= 0) & (ci < ow)
        ok_r = (ri >= 0) & (ri < oh)
        out = a[np.clip(ri, 0, oh - 1)[:, None], np.clip(ci, 0, ow - 1)[None, :]]
        out[~ok_r, :] = 0
        out[:, ~ok_c] = 0
        return out

    def crowns(self, X, Y, cell, seed):
        """Jittered-grid tree crowns: distance to the nearest crown centre (0 at the centre,
        1 at its edge) and a per-crown random number."""
        cx, cy = np.floor(X / cell).astype(np.int64), np.floor(Y / cell).astype(np.int64)
        best = np.full(X.shape, 9.0, np.float32)
        ident = np.zeros(X.shape, np.float32)
        for j in (-1, 0, 1):
            for i in (-1, 0, 1):
                gx, gy = cx + i, cy + j
                h1 = _hash(gx, gy, seed)
                h2 = _hash(gx, gy, seed + 1)
                h3 = _hash(gx, gy, seed + 2)
                px, py = (gx + h1) * cell, (gy + h2) * cell
                r = cell * (0.45 + 0.25 * h3)
                d = np.hypot(X - px, Y - py) / r
                closer = d < best
                best = np.where(closer, d, best)
                ident = np.where(closer, h3, ident)
        return best, ident

    def render_block(self, z, tx0, ty0, nx, ny) -> np.ndarray:
        pm = pixel_m(z)
        m = MARGIN
        w, h = nx * TILE + 2 * m, ny * TILE + 2 * m
        px0, py0 = tx0 * TILE - m, ty0 * TILE - m
        T = self.types(z, px0, py0, w, h)
        rgba = np.zeros((h, w, 4), np.uint8)
        if not T.any():
            return rgba[m:-m, m:-m]
        # Round off the 5 m steps of the tree map when zoomed in past it, and blend the
        # tree types into each other instead of meeting at a hard line.
        sigma = max(0.6, 0.6 * 5 / pm)
        cover = gaussian_filter((T > 0).astype(np.float32), sigma)
        trees = cover > 0.5
        conifer_w = np.clip(gaussian_filter((T == 2).astype(np.float32), sigma * 1.8) / np.maximum(cover, 1e-3), 0, 1)
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        X, Y = np.meshgrid(xs, ys)
        n = self.noise

        # Trees stand on the terrain: the canopy is lit as the ground plus the trees' height
        # (about 18 m broadleaf, 24 m conifer, varying from clump to clump), so woods rise
        # from the fields, follow the hills and shade their own south-east edges.
        clumps = n.fbm(X / 220 + 5.0, Y / 220 - 5.0, 3)
        tree_h = (TREE_H[0] * (1 - conifer_w) + TREE_H[1] * conifer_w) * (0.85 + 0.3 * (clumps + 0.5))
        dem = self.heights.sample(z, px0, py0, w, h)
        ground_cover = np.clip((cover - 0.35) / 0.3, 0, 1)
        surface = dem + tree_h * ground_cover
        ve = float(np.clip((pm / 50) ** 0.45, 1, 5))
        shade = hillshade(surface * ve, pm, azimuth=315, altitude=45)
        terrain = np.clip(0.55 + 1.1 * (shade - math.sin(math.radians(45))), 0.35, 1.3)

        # Canopy texture: stands and clumps everywhere, single crowns close up.
        mottle = n.fbm(X / 55 - 9.0, Y / 55 + 9.0, 2)
        H = 1.0 * clumps + 0.35 * mottle
        if pm < 10:  # clusters of a few trees, from z14
            H = H + 0.3 * float(np.clip((10 - pm) / 5, 0, 1)) * n.fbm(X / 18 + 3.0, Y / 18 - 3.0, 2)
        gap = np.zeros_like(H)
        ident = np.full(H.shape, 0.5, np.float32)
        if pm < 3.6:
            fade = float(np.clip((3.6 - pm) / 1.0, 0, 1))  # single crowns at z16 (2.4 m pixels)
            db, ib = self.crowns(X, Y, 8.0, 101)
            dc, ic = self.crowns(X, Y, 5.5, 202)
            conifer = conifer_w > 0.5
            d = np.where(conifer, dc, db)
            ident = np.where(conifer, ic, ib)
            dome = np.clip(1 - d * d, 0, 1)
            cone = np.clip(1 - d, 0, 1) ** 0.8
            crown = np.where(conifer, cone, dome)
            H = H + fade * 1.6 * crown
            gap = fade * (crown < 0.06)
        k = 1.6 if pm < 3.6 else 1.2
        slope_light = (np.roll(np.roll(H, 1, 0), 1, 1) - np.roll(np.roll(H, -1, 0), -1, 1)) * k

        stand = n.fbm(X / 900 + 31.0, Y / 900 - 31.0, 2)
        tone = 0.86 + 0.28 * stand + 0.14 * (ident - 0.5)
        light = tone * terrain + slope_light
        light = np.clip(light * (1 - 0.5 * gap), 0.5, 1.2)

        # A slightly darker rim just inside the edge, where the crowns thin out.
        inside = distance_transform_edt(trees)
        light *= 0.82 + 0.18 * np.clip(inside / 2.0, 0, 1)

        base = BROADLEAF * (1 - conifer_w[..., None]) + CONIFER * conifer_w[..., None]
        rgb = np.clip(base * light[..., None], 0, 255)
        cover = ground_cover

        # Shadow cast on open ground to the south-east: as long as the trees are tall (sun
        # at 45 degrees), fading towards its tip.
        reach = float(np.mean(tree_h[trees])) / pm if trees.any() else 0.0
        steps = max(1, math.ceil(reach))
        sh_alpha = np.zeros(trees.shape, np.float32)
        for k in range(1, steps + 1):
            a = 0.34 * (1 - 0.6 * (k - 1) / steps) * min(1.0, max(reach - (k - 1), 0.4))
            shifted = np.roll(np.roll(trees, k, 0), k, 1)
            sh_alpha = np.maximum(sh_alpha, np.where(shifted & ~trees, a, 0))

        out_rgb = np.where(trees[..., None], rgb, SHADOW)
        alpha = np.where(trees, cover, np.maximum(cover * 0.9, sh_alpha))
        rgba[..., :3] = out_rgb.astype(np.uint8)
        rgba[..., 3] = (np.clip(alpha, 0, 1) * 255).astype(np.uint8)
        return rgba[m:-m, m:-m]


def _hash(x, y, s):
    h = (x * 374761393) ^ (y * 668265263) ^ (s * 982451653)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h ^ (h >> 16)) & 0xFFFFFFFF).astype(np.float32) / np.float32(4294967296.0)


# --- workers -------------------------------------------------------------------------------
_W: dict = {}


def _init(dem, dem5, forest, palette, regions, seed, quality):
    _W["c"] = Canopy(Path(dem), Path(dem5) if dem5 else None, Path(forest), palette, Path(regions), seed)
    _W["q"] = quality


def _render(job):
    z, bx, by, nx, ny, keep = job
    img = _W["c"].render_block(z, bx, by, nx, ny)
    out = []
    for i, j in keep:
        tile = img[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE]
        if tile[..., 3].max() == 0:
            continue
        buf = io.BytesIO()
        Image.fromarray(tile, "RGBA").save(buf, "WEBP", quality=_W["q"], method=4)
        out.append((zxy_to_tileid(z, bx + i, by + j), buf.getvalue()))
    return out


def main() -> None:
    import yaml

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--dem5", type=Path, default=ROOT / "data" / "terrain" / "dem5.tif")
    parser.add_argument("--forest", type=Path, default=ROOT / "data" / "forest" / "forest5.tif")
    parser.add_argument("--regions", type=Path, default=ROOT / "data" / "world" / "regions.geojson")
    parser.add_argument("--palette", type=Path, default=ROOT / "config" / "palette.json")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "public" / "tiles" / "canopy.pmtiles")
    parser.add_argument("--minzoom", type=int, default=8)
    parser.add_argument("--maxzoom", type=int, default=16)
    parser.add_argument("--quality", type=int, default=85)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    args = parser.parse_args()
    started = time.time()
    seed = yaml.safe_load(args.config.read_text(encoding="utf-8"))["seed"]
    palette = json.loads(args.palette.read_text())

    # Where there are trees, on the 50 m grid of the height map, to pick tiles.
    with rasterio.open(args.dem) as d:
        rows, cols, t = d.height, d.width, d.transform
    with rasterio.open(args.forest) as f:
        present = f.read(1, out_shape=(rows, cols), resampling=Resampling.average) > 0
    present = binary_dilation(present, iterations=2)
    x0, y0, res = t.c, t.f, t.a

    def wanted(z, tx, ty):
        pm = pixel_m(z)
        ax0, ax1 = -HALF + tx * TILE * pm, -HALF + (tx + 1) * TILE * pm
        ay0, ay1 = HALF - ty * TILE * pm, HALF - (ty + 1) * TILE * pm
        if args.bbox:
            bw, bs, be, bn = args.bbox
            if lon(ax1) < bw or lon(ax0) > be or lat(ay0) < bs or lat(ay1) > bn:
                return False
        c0, c1 = max(int((ax0 - x0) / res), 0), math.ceil((ax1 - x0) / res)
        r0, r1 = max(int((y0 - ay0) / res), 0), math.ceil((y0 - ay1) / res)
        return c1 > c0 and r1 > r0 and bool(present[r0:r1, c0:c1].any())

    x1, y1 = x0 + cols * res, y0 - rows * res
    workers = args.workers or os.cpu_count() or 1
    dem5 = str(args.dem5) if args.dem5.exists() else ""
    tiles_out = []
    init = (str(args.dem), dem5, str(args.forest), palette, str(args.regions), seed, args.quality)
    with Pool(workers, initializer=_init, initargs=init) as pool:
        for z in range(args.minzoom, args.maxzoom + 1):
            n = 2**z
            tx0, tx1 = int((x0 + HALF) / (2 * HALF) * n), int((x1 + HALF) / (2 * HALF) * n)
            ty0, ty1 = int((HALF - y0) / (2 * HALF) * n), int((HALF - y1) / (2 * HALF) * n)
            have = {(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1) if wanted(z, tx, ty)}
            jobs = []
            for by in range(ty0, ty1 + 1, BLOCK):
                for bx in range(tx0, tx1 + 1, BLOCK):
                    nx, ny = min(BLOCK, tx1 + 1 - bx), min(BLOCK, ty1 + 1 - by)
                    keep = [(i, j) for j in range(ny) for i in range(nx) if (bx + i, by + j) in have]
                    if keep:
                        jobs.append((z, bx, by, nx, ny, keep))
            for out in pool.imap_unordered(_render, jobs):
                tiles_out.extend(out)
            print(f"  z{z}: {len(have)} tiles, {time.time() - started:.0f}s", flush=True)

    tiles_out.sort()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("wb") as fh:
        w = Writer(fh)
        for tid, data in tiles_out:
            w.write_tile(tid, data)
        w.finalize(
            {"tile_type": TileType.WEBP, "tile_compression": Compression.NONE,
             "min_zoom": args.minzoom, "max_zoom": args.maxzoom,
             "min_lon_e7": int(lon(x0) * 1e7), "min_lat_e7": int(lat(y1) * 1e7),
             "max_lon_e7": int(lon(x1) * 1e7), "max_lat_e7": int(lat(y0) * 1e7),
             "center_zoom": args.minzoom + 2,
             "center_lon_e7": int(lon((x0 + x1) / 2) * 1e7), "center_lat_e7": int(lat((y0 + y1) / 2) * 1e7)},
            {"name": "canopy", "description": "Forest canopy (satellite-style), from build_forest.py"},
        )
    print(f"wrote {args.out.name}: {len(tiles_out)} tiles, z{args.minzoom}-{args.maxzoom}, "
          f"{args.out.stat().st_size / 1e6:.1f} MB, {time.time() - started:.0f}s")


if __name__ == "__main__":
    sys.exit(main())

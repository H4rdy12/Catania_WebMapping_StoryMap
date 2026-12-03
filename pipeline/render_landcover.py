"""Render the fell land cover (landcover.pmtiles) for the pasture districts, z8-16.

A see-through tint over the relief, deliberately quiet (it's grazing land), whose
contrast rises as you zoom in:

  z8-10   barely there: the walled valleys a touch greener, the tops a touch duskier
  z11-13  soft patches: in-bye grass, rough grazing, autumn-russet bracken, heather
  z14-16  textures: heather speckle, bracken fronds, tussocky rough grazing, rushes
  z16     and the sheep: tiny cream dots in loose flocks

Reads data/pasture/landcover5.tif (build_pasture.py).

Usage:
    python pipeline/render_landcover.py
    python pipeline/render_landcover.py --bbox 0.05 0.23 0.39 0.53 --workers 2
"""

from __future__ import annotations

import argparse
import io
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
from scipy.ndimage import binary_dilation, gaussian_filter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_relief import BLOCK, HALF, TILE, pixel_m
from render_relief_detail import lat, lon
from worldgen.noise import Noise

ROOT = Path(__file__).resolve().parent.parent
MARGIN = 24
FEATHER_M = 14  # soft edges between land cover patches, in metres

# Muted autumn fell colours, by class (0 = not pasture).
COLOURS = np.array([
    [0, 0, 0],
    [146, 184, 96],   # in-bye grass, inside the walls
    [172, 176, 112],  # rough grazing, the open fell
    [166, 114, 62],   # bracken, autumn russet
    [160, 134, 122],  # heather, dusky purple-brown (kept close in tone to the grass)
    [132, 152, 112],  # rushes and bog
    [158, 155, 145],  # scree
    [196, 184, 124],  # parched grass by the desert
    [156, 186, 102],  # open meadow and commons, and the ring round each settlement
], np.float32)
TEXTURE = np.array([0, 0.04, 0.10, 0.16, 0.20, 0.08, 0.14, 0.10, 0.05], np.float32)  # texture strength by class
OPACITY = {8: 0.10, 9: 0.12, 10: 0.15, 11: 0.25, 12: 0.30, 13: 0.45, 14: 0.60, 15: 0.70, 16: 0.80}
SHEEP = np.array([236, 232, 214], np.float32)


def _hash(x, y, s):
    h = (x * 374761393) ^ (y * 668265263) ^ (s * 982451653)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h ^ (h >> 16)) & 0xFFFFFFFF).astype(np.float32) / np.float32(4294967296.0)


class Cover:
    def __init__(self, path: Path, seed: int):
        self.path = path
        self._src = None
        with rasterio.open(path) as s:
            self.x0, self.y0, self.res = s.transform.c, s.transform.f, s.transform.a
            self.w, self.h = s.width, s.height
        self.noise = Noise(seed + 47)

    @property
    def src(self):
        if self._src is None:
            self._src = rasterio.open(self.path)
        return self._src

    def classes(self, z, px0, py0, w, h, band: int = 1) -> np.ndarray:
        pm = pixel_m(z)
        f = max(1, round(pm / self.res))
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        c0 = max(math.floor((xs[0] - self.x0) / self.res) - f, 0)
        c1 = min(math.ceil((xs[-1] - self.x0) / self.res) + f, self.w)
        r0 = max(math.floor((self.y0 - ys[0]) / self.res) - f, 0)
        r1 = min(math.ceil((self.y0 - ys[-1]) / self.res) + f, self.h)
        if c1 - c0 < 1 or r1 - r0 < 1:
            return np.zeros((h, w), np.uint8)
        oh, ow = max(1, -(-(r1 - r0) // f)), max(1, -(-(c1 - c0) // f))
        a = self.src.read(band, window=Window(c0, r0, c1 - c0, r1 - r0), out_shape=(oh, ow),
                          resampling=Resampling.nearest)
        lx, ly = (c1 - c0) * self.res / ow, (r1 - r0) * self.res / oh
        ci = np.floor((xs - (self.x0 + c0 * self.res)) / lx).astype(int)
        ri = np.floor(((self.y0 - r0 * self.res) - ys) / ly).astype(int)
        out = a[np.clip(ri, 0, oh - 1)[:, None], np.clip(ci, 0, ow - 1)[None, :]]
        out[(ri < 0) | (ri >= oh), :] = 0
        out[:, (ci < 0) | (ci >= ow)] = 0
        return out

    def render_block(self, z, tx0, ty0, nx, ny) -> np.ndarray:
        pm = pixel_m(z)
        m = MARGIN
        w, h = nx * TILE + 2 * m, ny * TILE + 2 * m
        px0, py0 = tx0 * TILE - m, ty0 * TILE - m
        K = self.classes(z, px0, py0, w, h)
        rgba = np.zeros((h, w, 4), np.uint8)
        if not K.any():
            return rgba[m:-m, m:-m]
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        X, Y = np.meshgrid(xs, ys)
        n = self.noise

        # Soft, feathered edges between classes so patches blend into each other.
        # Zoomed out, each pixel covers many 5 m cells: blur more so small patches blend
        # into a soft mottle instead of aliasing into salt-and-pepper speckle.
        sigma = min(max(FEATHER_M / pm, 1.4 if pm > 10 else 0.0), MARGIN / 3)
        rgb = COLOURS[K]
        if sigma > 0.3:
            rgb = np.stack([gaussian_filter(rgb[..., i], sigma) for i in range(3)], -1)
        inside = gaussian_filter((K > 0).astype(np.float32), max(sigma, 0.5))

        # Texture, only once it can be seen (z14 and closer), scaled to the pixel size.
        if pm < 12:
            s = max(4.0, 1.5 * pm)
            speck = n.fbm(X / s + 3.0, Y / s - 3.0, 2)
            frond = n.fbm(X / (s * 0.8) - 11.0, Y / (s * 2.5) + 5.0, 2)  # streaky, for bracken
            t = np.where(K == 3, frond, speck) * TEXTURE[K] * 2.2 * float(np.clip((12 - pm) / 6, 0, 1))
            rgb = rgb * (1 + t[..., None])
        # Grass texture: a soft mottle of yellower and deeper greens (visible from z12),
        # then a fine sward grain close in (z15-16). Kept light; it's still just grass.
        grass = ((K == 1) | (K == 2) | (K == 8)).astype(np.float32)
        if sigma > 0.3:
            grass = gaussian_filter(grass, sigma)
        if pm < 40:
            mot = n.fbm(X / 90 + 31.0, Y / 90 - 17.0, 3)
            warm, deep = np.array([176, 186, 104], np.float32), np.array([118, 164, 86], np.float32)
            tint = np.where(mot[..., None] > 0, warm, deep)
            k = (np.clip(np.abs(mot) * 0.9, 0, 0.35) * grass * float(np.clip((40 - pm) / 30, 0, 1)))[..., None]
            rgb = rgb * (1 - k) + tint * k
        if pm < 6:
            g = max(1.2, 0.8 * pm)
            grain = n.fbm(X / g + 5.0, Y / (g * 1.6) - 7.0, 2)
            rgb = rgb * (1 + 0.07 * grain * grass * float(np.clip((6 - pm) / 3, 0, 1)))[..., None]
        # Gentle patchiness everywhere, so no class reads as a flat fill.
        rgb = rgb * (1 + 0.05 * n.fbm(X / 300 + 9.0, Y / 300 - 9.0, 2))[..., None]

        alpha = OPACITY.get(z, 0.8) * inside
        out_rgb = np.clip(rgb, 0, 255)

        # The sheep (z16): tiny cream dots in loose flocks on the grazing.
        if pm < 3:
            cell = 7.0
            cx, cy = np.floor(X / cell).astype(np.int64), np.floor(Y / cell).astype(np.int64)
            sx = (cx + _hash(cx, cy, 5)) * cell
            sy = (cy + _hash(cx, cy, 6)) * cell
            flock = n.fbm(X / 140 + 21.0, Y / 140 - 21.0, 3)
            grazing = (K == 1) | (K == 2) | (K == 4)
            here = (np.abs(X - sx) < pm / 2) & (np.abs(Y - sy) < pm / 2) & (flock > 0.18) & grazing
            here &= _hash(cx, cy, 7) < 0.35
            shadow = np.roll(np.roll(here, 1, 0), 1, 1) & ~here
            out_rgb = np.where(shadow[..., None], out_rgb * 0.55, out_rgb)
            alpha = np.where(shadow, np.maximum(alpha, 0.85), alpha)
            out_rgb = np.where(here[..., None], SHEEP, out_rgb)
            alpha = np.where(here, 1.0, alpha)

        rgba[..., :3] = out_rgb.astype(np.uint8)
        rgba[..., 3] = (np.clip(alpha, 0, 1) * 255).astype(np.uint8)
        return rgba[m:-m, m:-m]


_W: dict = {}


# Renderers by name, so other land cover layers (render_farmland.py) reuse this tiler.
RENDERERS = {"landcover": Cover}


def _init(path, seed, quality, kind="landcover"):
    if kind not in RENDERERS:  # a worker started by spawn: load the module that registers it
        import importlib

        importlib.import_module(f"render_{kind}")
    _W["c"] = RENDERERS[kind](Path(path), seed)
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


def main(kind: str = "landcover", cover: Path | None = None, out: Path | None = None,
         title: str = "Fell land cover for the pasture districts", doc: str | None = None) -> None:
    import yaml

    parser = argparse.ArgumentParser(description=doc or __doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cover", type=Path, default=cover or ROOT / "data" / "pasture" / "landcover5.tif")
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--out", type=Path, default=out or ROOT / "web" / "public" / "tiles" / "landcover.pmtiles")
    parser.add_argument("--minzoom", type=int, default=8)
    parser.add_argument("--maxzoom", type=int, default=16)
    parser.add_argument("--quality", type=int, default=85)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
    args = parser.parse_args()
    started = time.time()
    seed = yaml.safe_load(args.config.read_text(encoding="utf-8"))["seed"]

    with rasterio.open(args.dem) as d:
        rows, cols, t = d.height, d.width, d.transform
    with rasterio.open(args.cover) as f:
        present = f.read(1, out_shape=(rows, cols), resampling=Resampling.average) > 0
    present = binary_dilation(present, iterations=2)
    x0, y0, res = t.c, t.f, t.a
    x1, y1 = x0 + cols * res, y0 - rows * res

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

    workers = args.workers or os.cpu_count() or 1
    tiles_out = []
    with Pool(workers, initializer=_init, initargs=(str(args.cover), seed, args.quality, kind)) as pool:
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
            for done in pool.imap_unordered(_render, jobs):
                tiles_out.extend(done)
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
            {"name": kind, "description": title},
        )
    print(f"wrote {args.out.name}: {len(tiles_out)} tiles, z{args.minzoom}-{args.maxzoom}, "
          f"{args.out.stat().st_size / 1e6:.1f} MB, {time.time() - started:.0f}s")


if __name__ == "__main__":
    sys.exit(main())

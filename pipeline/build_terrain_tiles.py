"""Build terrain.pmtiles (raster DEM tiles) from data/terrain/dem.tif.

Heights are stored as Terrarium-encoded PNGs (height = R*256 + G + B/256 - 32768),
which MapLibre reads with a `raster-dem` source for hillshading and colour relief.
Pure Python (numpy, scipy, Pillow, pmtiles), so no GDAL/rio-rgbify needed.

Usage:
    python pipeline/build_terrain_tiles.py [--dem data/terrain/dem.tif] [--out web/public/tiles/terrain.pmtiles]
"""

from __future__ import annotations

import argparse
import io
import math
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from scipy.ndimage import map_coordinates

ROOT = Path(__file__).resolve().parent.parent
TILE = 256
HALF = math.pi * 6378137  # half the Web Mercator world width in metres


def encode_terrarium(h: np.ndarray) -> bytes:
    v = np.clip(h + 32768.0, 0, 65535.99)
    r = np.floor(v / 256)
    g = np.floor(v - r * 256)
    b = np.floor((v - np.floor(v)) * 256)
    rgb = np.dstack([r, g, b]).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(buf, "PNG", compress_level=9)
    return buf.getvalue()


def pyramid(dem: np.ndarray, levels: int) -> list[np.ndarray]:
    """Successively halved copies (2x2 means), so low zooms aren't aliased."""
    out = [dem]
    for _ in range(levels):
        a = out[-1]
        a = a[: a.shape[0] // 2 * 2, : a.shape[1] // 2 * 2]
        out.append(a.reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean(axis=(1, 3)))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "public" / "tiles" / "terrain.pmtiles")
    parser.add_argument("--minzoom", type=int, default=5)
    parser.add_argument("--maxzoom", type=int, default=None, help="default: matched to the DEM resolution")
    args = parser.parse_args()

    with rasterio.open(args.dem) as src:
        dem = src.read(1).astype(np.float32)
        x0, y0, res = src.transform.c, src.transform.f, src.transform.a
    rows, cols = dem.shape
    x1, y1 = x0 + cols * res, y0 - rows * res
    sea_floor = float(dem.min())

    # Max zoom: the first zoom whose pixels are smaller than the DEM's.
    def pixel_m(z: int) -> float:
        return 2 * HALF / (TILE * 2**z)

    maxzoom = args.maxzoom or next(z for z in range(30) if pixel_m(z) < res)
    levels = pyramid(dem, 8)

    tiles = []
    for z in range(args.minzoom, maxzoom + 1):
        pm = pixel_m(z)
        k = max(i for i in range(len(levels)) if res * 2**i <= max(pm, res))  # coarsest level still fine enough
        lvl, lres = levels[k], res * 2**k
        n = 2**z
        tx0, tx1 = int((x0 + HALF) / (2 * HALF) * n), int((x1 + HALF) / (2 * HALF) * n)
        ty0, ty1 = int((HALF - y0) / (2 * HALF) * n), int((HALF - y1) / (2 * HALF) * n)
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                px = -HALF + (tx * TILE + np.arange(TILE) + 0.5) * pm
                py = HALF - (ty * TILE + np.arange(TILE) + 0.5) * pm
                cc, rr = np.meshgrid((px - x0) / lres - 0.5, (y0 - py) / lres - 0.5)
                h = map_coordinates(lvl, [rr, cc], order=1, mode="constant", cval=sea_floor)
                tiles.append((zxy_to_tileid(z, tx, ty), encode_terrarium(h)))
        print(f"  z{z}: {tx1 - tx0 + 1}x{ty1 - ty0 + 1} tiles (DEM level {k}, {lres:.0f} m)")

    tiles.sort()
    def lon(x):
        return x / HALF * 180

    def lat(y):
        return math.degrees(2 * math.atan(math.exp(y / 6378137)) - math.pi / 2)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("wb") as fh:
        writer = Writer(fh)
        for tile_id, data in tiles:
            writer.write_tile(tile_id, data)
        writer.finalize(
            {
                "tile_type": TileType.PNG, "tile_compression": Compression.NONE,
                "min_zoom": args.minzoom, "max_zoom": maxzoom,
                "min_lon_e7": int(lon(x0) * 1e7), "min_lat_e7": int(lat(y1) * 1e7),
                "max_lon_e7": int(lon(x1) * 1e7), "max_lat_e7": int(lat(y0) * 1e7),
                "center_zoom": args.minzoom + 2,
                "center_lon_e7": int(lon((x0 + x1) / 2) * 1e7), "center_lat_e7": int(lat((y0 + y1) / 2) * 1e7),
            },
            {"name": "terrain", "encoding": "terrarium", "description": "Hex World Atlas height map"},
        )
    size_mb = args.out.stat().st_size / 1e6
    print(f"wrote {args.out.relative_to(ROOT)}: {len(tiles)} tiles, z{args.minzoom}-{maxzoom}, {size_mb:.1f} MB")


if __name__ == "__main__":
    main()

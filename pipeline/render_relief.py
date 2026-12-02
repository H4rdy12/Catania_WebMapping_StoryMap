"""Render the shaded-relief image pyramid (relief.pmtiles) with TerraTexture.

For every zoom level:
  1. Sample the height map onto that zoom's pixel grid (averaging down first, so
     zoomed-out levels show only the broad landforms: a true image pyramid).
  2. Colour by height using the palette (config/palette.json -> relief.stops), mixed
     with each region's biome tint.
  3. Light it TerraTexture-style: hillshade soft-light-blended with profile + planform
     curvature (Zevenbergen & Thorne), then soft-light that onto the colours.
  4. Cut into 256 px WebP tiles.

Curvature is computed *per level*, so zoom 8 shows ranges and valley systems while
zoom 12 shows individual gullies. Contrast stretches are worked out once per level
across the whole island (not per tile), so there are no seams. Blocks of tiles are
processed with a margin of neighbouring pixels so derivatives are continuous across
tile edges.

Usage:
    python pipeline/render_relief.py [--maxzoom 12]
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from scipy.ndimage import gaussian_filter, map_coordinates
from TerraTexture.blend import soft_light
from TerraTexture.derivatives import curvatures, hillshade

ROOT = Path(__file__).resolve().parent.parent
TILE = 256
HALF = math.pi * 6378137
BLOCK = 8  # tiles per block side
MARGIN = 16  # pixels of overlap around each block


def pixel_m(z: int) -> float:
    return 2 * HALF / (TILE * 2**z)


def hex_rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


class Renderer:
    def __init__(self, dem_path: Path, palette: dict, regions_path: Path, cfg_render: dict):
        with rasterio.open(dem_path) as src:
            self.dem = src.read(1).astype(np.float32)
            t = src.transform
        self.x0, self.y0, self.res = t.c, t.f, t.a
        rows, cols = self.dem.shape
        self.x1, self.y1 = self.x0 + cols * self.res, self.y0 - rows * self.res
        self.sea_floor = float(self.dem.min())
        self.levels = [self.dem]
        for _ in range(8):  # 2x2 mean pyramid
            a = self.levels[-1]
            a = a[: a.shape[0] // 2 * 2, : a.shape[1] // 2 * 2]
            self.levels.append(a.reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean(axis=(1, 3)))

        stops = palette["relief"]["stops"]
        self.stop_h = np.array([s[0] for s in stops], np.float32)
        self.stop_rgb = np.array([hex_rgb(s[1]) for s in stops], np.float32)
        self.tint_mix = palette["region"]["tint_opacity"]
        # Only terrains with a "tint" colour (desert, hills) are tinted; the rest keep the height colours.
        self.terrain_names = [t for t, v in palette["terrain"].items() if v.get("tint")]
        self.terrain_rgb = np.array([hex_rgb(palette["terrain"][t]["tint"]) for t in self.terrain_names] or
                                    [(0, 0, 0)], np.float32)
        self.regions = json.loads(regions_path.read_text())["features"] if regions_path.exists() else []
        self.cfg = cfg_render

    # --- sampling ------------------------------------------------------------------
    def sample(self, z: int, px0: int, py0: int, w: int, h: int) -> np.ndarray:
        """Heights for a w x h block of zoom-z global pixels starting at (px0, py0)."""
        pm = pixel_m(z)
        k = max(i for i in range(len(self.levels)) if self.res * 2**i <= max(pm, self.res))
        lvl, lres = self.levels[k], self.res * 2**k
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        cc, rr = np.meshgrid((xs - self.x0) / lres - 0.5, (self.y0 - ys) / lres - 0.5)
        order = 3 if pm < lres else 1  # smooth (cubic) when enlarging past the data
        return map_coordinates(lvl, [rr, cc], order=order, mode="constant", cval=self.sea_floor).astype(np.float32)

    def tint(self, z: int, px0: int, py0: int, w: int, h: int) -> np.ndarray:
        """Biome tint (RGB) and its weight for a block, rasterised from regions.geojson."""
        import shapely
        from pyproj import Transformer
        from rasterio.features import rasterize
        from rasterio.transform import from_origin
        from shapely.geometry import shape

        if not hasattr(self, "_regions_3857"):
            tr = Transformer.from_crs(4326, 3857, always_xy=True)

            def to3857(xy):
                return np.column_stack(tr.transform(xy[:, 0], xy[:, 1]))

            self._regions_3857 = [
                (shapely.transform(shape(f["geometry"]), to3857), self.terrain_names.index(f["properties"]["terrain"]) + 1)
                for f in self.regions if f["properties"].get("terrain") in self.terrain_names
            ]
        pm = pixel_m(z)
        transform = from_origin(-HALF + px0 * pm, HALF - py0 * pm, pm, pm)
        if not self._regions_3857:
            return np.zeros((h, w), np.uint8)
        return rasterize(self._regions_3857, out_shape=(h, w), transform=transform, fill=0, dtype="uint8")

    # --- shading -----------------------------------------------------------------------
    def layers(self, dem: np.ndarray, pm: float):
        """Raw hillshade and curvature signal (before per-level stretching)."""
        ve = float(np.clip((pm / self.res) ** self.cfg["exaggeration_power"], 1, self.cfg["max_exaggeration"]))
        shade = hillshade(dem * ve, pm, azimuth=self.cfg["azimuth"], altitude=self.cfg["altitude"])
        profile, planform = curvatures(dem, pm)
        return shade, profile, planform

    def stats(self, z: int, tiles: list[tuple[int, int]]) -> dict:
        """Per-level stretch for curvature: percentiles over land, sampled across the island."""
        prof, plan = [], []
        rng = np.random.default_rng(z)
        for tx, ty in tiles[:: max(1, len(tiles) // 64)]:
            dem = self.sample(z, tx * TILE - 2, ty * TILE - 2, TILE + 4, TILE + 4)
            _, p, q = self.layers(dem, pixel_m(z))
            land = dem > 0
            if land.sum() > 50:
                idx = rng.choice(np.flatnonzero(land), size=min(4000, land.sum()), replace=False)
                prof.append(p.ravel()[idx])
                plan.append(q.ravel()[idx])
        if not prof:
            return {"profile": (-1e-4, 1e-4), "planform": (-1e-4, 1e-4)}
        lo, hi = self.cfg["curvature_percentiles"]
        p, q = np.concatenate(prof), np.concatenate(plan)
        return {"profile": tuple(np.percentile(p, [lo, hi])), "planform": tuple(np.percentile(q, [lo, hi]))}

    def render_block(self, z: int, tx0: int, ty0: int, nx: int, ny: int, stats: dict) -> np.ndarray:
        pm = pixel_m(z)
        m = MARGIN
        w, h = nx * TILE + 2 * m, ny * TILE + 2 * m
        px0, py0 = tx0 * TILE - m, ty0 * TILE - m
        dem = self.sample(z, px0, py0, w, h)

        shade, profile, planform = self.layers(dem, pm)

        def stretch(a, lohi):
            lo, hi = lohi
            # Symmetric around zero so flat ground stays neutral (0.5).
            s = max(abs(lo), abs(hi), 1e-12)
            return np.clip(0.5 + 0.5 * a / s, 0, 1)

        curv = 0.5 * stretch(profile, stats["profile"]) + 0.5 * stretch(planform, stats["planform"])
        curv = gaussian_filter(curv, self.cfg["curvature_smooth_sigma"])
        # Centre the hillshade on "flat = 0.5" so flat ground and open sea keep the palette colour exactly.
        flat = math.sin(math.radians(self.cfg["altitude"]))
        shade_c = np.clip(0.5 + (shade - flat) * self.cfg["hillshade_strength"], 0, 1).astype(np.float32)
        lit = soft_light(shade_c, curv.astype(np.float32))
        sea = dem <= 0
        lit = np.where(sea, 0.5 + (lit - 0.5) * self.cfg["sea_texture"], lit).astype(np.float32)

        # Colour: height ramp, plus biome tint on land.
        rgb = np.stack([np.interp(dem, self.stop_h, self.stop_rgb[:, i]) for i in range(3)], axis=-1).astype(np.float32)
        tint_idx = self.tint(z, px0, py0, w, h)
        has_tint = (tint_idx > 0) & ~sea
        if has_tint.any():
            tint = self.terrain_rgb[np.maximum(tint_idx.astype(int) - 1, 0)]
            mix = np.where(has_tint, self.tint_mix, 0)[..., None].astype(np.float32)
            soft = max(1.5, 1500 / pm)  # ~1.5 km blend between biomes, in pixels at this zoom
            mix = gaussian_filter(mix, (soft, soft, 0))  # soft edges between biomes
            rgb = rgb * (1 - mix) + tint * mix

        out = soft_light(rgb, np.repeat(lit[..., None], 3, axis=2))
        return (np.clip(out[m:-m, m:-m], 0, 1) * 255).astype(np.uint8)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dem", type=Path, default=ROOT / "data" / "terrain" / "dem.tif")
    parser.add_argument("--regions", type=Path, default=ROOT / "data" / "world" / "regions.geojson")
    parser.add_argument("--palette", type=Path, default=ROOT / "config" / "palette.json")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "public" / "tiles" / "relief.pmtiles")
    parser.add_argument("--minzoom", type=int, default=5)
    parser.add_argument("--maxzoom", type=int, default=None, help="default: the zoom matching the DEM resolution")
    parser.add_argument("--quality", type=int, default=88, help="WebP quality (images, so lossy is fine)")
    args = parser.parse_args()

    palette = json.loads(args.palette.read_text())
    r = Renderer(args.dem, palette, args.regions, palette["render"])
    maxzoom = args.maxzoom or next(z for z in range(30) if pixel_m(z) < r.res)

    tiles_out = []
    for z in range(args.minzoom, maxzoom + 1):
        n = 2**z
        tx0, tx1 = int((r.x0 + HALF) / (2 * HALF) * n), int((r.x1 + HALF) / (2 * HALF) * n)
        ty0, ty1 = int((HALF - r.y0) / (2 * HALF) * n), int((HALF - r.y1) / (2 * HALF) * n)
        all_tiles = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
        stats = r.stats(z, all_tiles)
        for by in range(ty0, ty1 + 1, BLOCK):
            for bx in range(tx0, tx1 + 1, BLOCK):
                nx, ny = min(BLOCK, tx1 + 1 - bx), min(BLOCK, ty1 + 1 - by)
                img = r.render_block(z, bx, by, nx, ny, stats)
                for j in range(ny):
                    for i in range(nx):
                        tile = img[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE]
                        buf = io.BytesIO()
                        Image.fromarray(tile, "RGB").save(buf, "WEBP", quality=args.quality, method=4)
                        tiles_out.append((zxy_to_tileid(z, bx + i, by + j), buf.getvalue()))
        print(f"  z{z}: {len(all_tiles)} tiles", flush=True)

    tiles_out.sort()
    def lon(x):
        return x / HALF * 180

    def lat(y):
        return math.degrees(2 * math.atan(math.exp(y / 6378137)) - math.pi / 2)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("wb") as fh:
        w = Writer(fh)
        for tid, data in tiles_out:
            w.write_tile(tid, data)
        w.finalize(
            {
                "tile_type": TileType.WEBP, "tile_compression": Compression.NONE,
                "min_zoom": args.minzoom, "max_zoom": maxzoom,
                "min_lon_e7": int(lon(r.x0) * 1e7), "min_lat_e7": int(lat(r.y1) * 1e7),
                "max_lon_e7": int(lon(r.x1) * 1e7), "max_lat_e7": int(lat(r.y0) * 1e7),
                "center_zoom": args.minzoom + 3,
                "center_lon_e7": int(lon((r.x0 + r.x1) / 2) * 1e7), "center_lat_e7": int(lat((r.y0 + r.y1) / 2) * 1e7),
            },
            {"name": "relief", "description": "Hex World Atlas shaded relief (TerraTexture curvature + hillshade)"},
        )
    print(f"wrote {args.out.relative_to(ROOT)}: {len(tiles_out)} tiles, z{args.minzoom}-{maxzoom}, "
          f"{args.out.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    sys.exit(main())

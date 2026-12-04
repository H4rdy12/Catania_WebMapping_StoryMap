"""Render brick country (brick.pmtiles) for the hills districts, z8-16.

A see-through layer over the relief, as for the farmland and fells: a light sandy
wash of heath, gorse and rough grass that reads more strongly as you zoom in, with the
reds where they are real: sandstone tors, quarry faces (benches along the contour),
spoil heaps, raw ochre clay pits, turquoise flooded pits and works yards.

Kilns, sheds, chimneys, quarry tracks and smoke are vectors (brickworks.pmtiles).
Reads data/brick/brick5.tif (build_brick.py): band 1 class, band 2 bench direction.

Usage:
    python pipeline/render_brick.py
    python pipeline/render_brick.py --bbox -0.15 -0.36 0.16 -0.12 --workers 2
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_landcover as rl
from render_relief import HALF, TILE, pixel_m

ROOT = Path(__file__).resolve().parent.parent

# By class: 1 heath, 2 gorse, 3 rough grass, 4 tor, 5 quarry, 6 spoil, 7 clay pit, 8 flooded pit,
# 9 reeds, 10 works yard, 11 green meadow, 12 gravel and scree. A sandy wash, never the old strong terracotta.
# A sandy wash (agreed 4 Dec 2026): the earlier rose-brown warmed towards sandstone.
COLOURS = np.array([
    [0, 0, 0],
    [180, 144, 108],  # heath: dusky sandy brown (close in tone to the grass, so they blend)
    [180, 166, 83],   # gorse: olive with a yellow glint
    [182, 164, 112],  # rough grass on the red soil
    [184, 131, 92],  # sandstone tor: warm, but not the old brick red
    [210, 133, 90],  # quarry face
    [223, 179, 131],  # spoil heap
    [218, 146, 70],   # working clay pit: raw ochre
    [116, 184, 178],  # flooded pit: milky turquoise
    [146, 156, 86],   # reeds
    [165, 127, 94],  # works yard: brick dust and cinders
    [156, 175, 97],  # green meadow: the greener patches, so it is not all brick
    [182, 173, 137],  # gravel and scree: cool grey
], np.float32)
# Strong enough from the start to soften the relief's old terracotta tint into a sandy wash.
OPACITY = {8: 0.55, 9: 0.58, 10: 0.6, 11: 0.62, 12: 0.64, 13: 0.66, 14: 0.68, 15: 0.7, 16: 0.72}
FEATHER_M = 4


class BrickCover(rl.Cover):
    def render_block(self, z, tx0, ty0, nx, ny) -> np.ndarray:
        pm = pixel_m(z)
        m = rl.MARGIN
        w, h = nx * TILE + 2 * m, ny * TILE + 2 * m
        px0, py0 = tx0 * TILE - m, ty0 * TILE - m
        K = self.classes(z, px0, py0, w, h)
        rgba = np.zeros((h, w, 4), np.uint8)
        if not K.any():
            return rgba[m:-m, m:-m]
        A = self.classes(z, px0, py0, w, h, band=2).astype(np.float32)
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        X, Y = np.meshgrid(xs, ys)
        n = self.noise
        rgb = COLOURS[K].copy()
        sigma = min(max(FEATHER_M / pm, 1.4 if pm > 10 else 0.0), m / 3)
        if sigma > 0.3:
            rgb = np.stack([gaussian_filter(rgb[..., i], sigma) for i in range(3)], -1)
        # A soft mottle everywhere, so the wash never reads as a flat fill.
        rgb *= (1 + 0.06 * n.fbm(X / 220 + 9.0, Y / 220 - 9.0, 2))[..., None]
        if pm < 12:
            fade = float(np.clip((12 - pm) / 6, 0, 1))
            # Quarry benches: dark steps along the contour.
            th = np.radians(np.where(A < 180, A, 0))
            v = -X * np.sin(th) + Y * np.cos(th)
            period = max(8.0, 3.0 * pm)
            bench = (np.mod(v, period) < period * 0.22) & (K == 5)
            rgb[bench] *= 1 - 0.28 * fade
            # Gorse flecks, heath speckle, stones on the tors, ripples on the flooded pits.
            fine = n.fbm(X / max(2.5, pm) + 3.0, Y / max(2.5, pm) - 3.0, 2)
            rgb *= (1 + 0.12 * fine * np.isin(K, [1, 2, 4, 6, 12]) * fade)[..., None]
            gold = (K == 2) & (fine > 0.35)
            rgb[gold] = rgb[gold] * 0.6 + np.array([214, 190, 80], np.float32) * 0.4
            rip = np.sin(2 * np.pi * (X * 0.3 + Y) / max(6.0, 2.5 * pm))
            rgb *= (1 + 0.04 * rip * (K == 8) * fade)[..., None]
        inside = gaussian_filter((K > 0).astype(np.float32), max(sigma, 0.5))
        # The workings are dug into the height map: keep the colour light over them so the
        # relief's shading of the benches, faces, hollows and heaps shows through.
        dug = gaussian_filter(np.isin(K, [5, 6, 7]).astype(np.float32), max(sigma, 0.5))  # not the water
        alpha = OPACITY.get(z, 0.86) * inside * (1 - 0.7 * dug)
        rgba[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        rgba[..., 3] = (np.clip(alpha, 0, 1) * 255).astype(np.uint8)
        return rgba[m:-m, m:-m]


rl.RENDERERS["brick"] = BrickCover

if __name__ == "__main__":
    sys.exit(rl.main("brick", cover=ROOT / "data" / "brick" / "brick5.tif",
                     out=ROOT / "web" / "public" / "tiles" / "brick.pmtiles",
                     title="Brick country: heath, tors, quarries and clay pits in the hills districts", doc=__doc__))

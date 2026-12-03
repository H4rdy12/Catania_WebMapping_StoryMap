"""Render the wheat country (farmland.pmtiles) for the fields districts, z8-16.

A see-through layer over the relief whose contrast rises as you zoom in:

  z8-11   a soft gold, green and brown mottle: the patchwork as a whole
  z12-14  the fields themselves: each its own shade of grain, green crop or plough,
          grass headlands, wet floodplain meadows, grey rock outcrops
  z15-16  texture laid along each field's own direction: furrows in the plough, drill
          rows in the green crop, a fine grain in the wheat; reeds and stones

Hedgerows, walls, hedgerow trees and farmsteads are vectors (farm.pmtiles), drawn on top.
Reads data/farmland/farm5.tif (build_farmland.py): band 1 class, band 2 field direction,
band 3 per-field shade.

Usage:
    python pipeline/render_farmland.py
    python pipeline/render_farmland.py --bbox 0.10 -0.50 0.35 -0.25 --workers 2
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

# By class: 1 grain, 2 green crop, 3 ploughed, 4 margins, 5 grass, 6 wet meadow, 7 reeds, 8 rock, 9 yard,
# 10 parched grass.
COLOURS = np.array([
    [0, 0, 0],
    [212, 180, 96],
    [126, 166, 80],
    [132, 98, 66],
    [156, 172, 104],
    [148, 172, 98],
    [118, 164, 112],
    [138, 156, 92],   # reeds: olive green-brown, not grey
    [174, 166, 142],  # rock and gravel: warm buff-grey
    [170, 152, 118],
    [196, 184, 124],  # parched grass towards the desert
], np.float32)
FIELD = np.array([0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], bool)
# Stripe strength and period (in pixels' worth of metres) along the field direction.
STRIPE = np.array([0, 0.06, 0.12, 0.18, 0, 0, 0, 0, 0, 0, 0], np.float32)
OPACITY = {8: 0.25, 9: 0.28, 10: 0.32, 11: 0.40, 12: 0.50, 13: 0.62, 14: 0.72, 15: 0.80, 16: 0.85}
FEATHER_M = 4  # fields keep crisp edges; only soften the 5 m steps


class FarmCover(rl.Cover):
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
        S = self.classes(z, px0, py0, w, h, band=3).astype(np.float32)
        xs = -HALF + (px0 + np.arange(w) + 0.5) * pm
        ys = HALF - (py0 + np.arange(h) + 0.5) * pm
        X, Y = np.meshgrid(xs, ys)
        n = self.noise

        rgb = COLOURS[K].copy()
        field = FIELD[K]
        # Each field its own shade: grain from pale straw to deep gold, plough from dry to damp.
        rgb[field] *= (0.9 + 0.2 * S[field] / 255)[:, None]
        # Soften only the 5 m steps of the base colours; texture goes on afterwards so the
        # blur doesn't wipe out the furrows.
        sigma = min(max(FEATHER_M / pm, 1.4 if pm > 10 else 0.0), m / 3)
        if sigma > 0.3:
            rgb = np.stack([gaussian_filter(rgb[..., i], sigma) for i in range(3)], -1)
        # Texture along each field's direction, once it can be seen.
        if pm < 6:
            th = np.radians(np.where(A < 180, A, 0))
            v = -X * np.sin(th) + Y * np.cos(th)
            period = max(5.0, 3.0 * pm)  # at least 3 pixels, so the stripes don't alias
            wave = np.sin(2 * np.pi * v / period)
            fade = float(np.clip((6 - pm) / 3, 0, 1))
            rgb *= (1 + STRIPE[K] * wave * fade)[..., None]
            grain = n.fbm(X / max(1.5, pm) + 5.0, Y / max(1.5, pm) - 5.0, 2)
            rgb *= (1 + 0.06 * grain * (K == 1) * fade)[..., None]
            reeds = n.fbm(X / 3 + 1.0, Y / 9 - 1.0, 2)
            rgb *= (1 + 0.14 * reeds * (K == 7) * fade)[..., None]
            stones = n.fbm(X / 2.5 - 4.0, Y / 2.5 + 4.0, 2)
            rgb *= (1 - 0.25 * np.clip(stones - 0.25, 0, 1) * 3 * (K == 8) * fade)[..., None]
        # Soft mottles off the fields (meadows, grass, outcrops) and a gentle large-scale wash.
        mot = n.fbm(X / 80 + 31.0, Y / 80 - 17.0, 2)
        rgb *= (1 + 0.06 * mot * ~field)[..., None]
        rgb *= (1 + 0.04 * n.fbm(X / 400 + 9.0, Y / 400 - 9.0, 2))[..., None]

        inside = gaussian_filter((K > 0).astype(np.float32), max(sigma, 0.5))
        alpha = OPACITY.get(z, 0.85) * inside
        rgba[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        rgba[..., 3] = (np.clip(alpha, 0, 1) * 255).astype(np.uint8)
        return rgba[m:-m, m:-m]


rl.RENDERERS["farmland"] = FarmCover

if __name__ == "__main__":
    sys.exit(rl.main("farmland", cover=ROOT / "data" / "farmland" / "farm5.tif",
                     out=ROOT / "web" / "public" / "tiles" / "farmland.pmtiles",
                     title="Wheat country: fields, meadows and outcrops in the fields districts", doc=__doc__))

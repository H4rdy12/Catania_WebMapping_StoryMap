"""5 m detail: blocks must join without seams, and the coastline must not move."""

import numpy as np
import pytest
from scipy.ndimage import gaussian_filter
from shapely.geometry import LineString, Point

from worldgen.detail import DEFAULTS, TERRAINS, Coarse, Vectors, build_block, merge, shore_field
from worldgen.noise import Noise


@pytest.fixture(scope="module")
def world():
    """A small synthetic 50 m world: a hilly island with every terrain, a river, a town and a road."""
    rng = np.random.default_rng(1)
    n, res = 80, 50.0
    yy, xx = np.mgrid[0:n, 0:n]
    dem = 400 * np.exp(-((xx - 40) ** 2 + (yy - 40) ** 2) / 500.0) - 40 + gaussian_filter(rng.normal(0, 30, (n, n)), 2)
    dem = dem.astype(np.float32)
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    for i, t in enumerate(TERRAINS):  # vertical stripes of each terrain, blended
        weights[t][:, i * n // 6:(i + 1) * n // 6] = 1
        weights[t] = gaussian_filter(weights[t], 4)
    land = dem > 0
    from scipy.ndimage import distance_transform_edt, grey_dilation
    coast = ((distance_transform_edt(land) - distance_transform_edt(~land)) * res).astype(np.float32)
    upland = gaussian_filter(grey_dilation(np.clip(dem, 0, None), size=(5, 5)), 1.5).astype(np.float32)
    from build_dem5 import smooth_shore_distance
    shore_sd = smooth_shore_distance(land, coast, res)
    calm = np.ones_like(dem)
    calm[:, : n // 4] = 0  # the west quarter of the coast is held (as if a port were there)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast, upland=upland,
                    shore_sd=shore_sd, calm=calm)
    vec = Vectors(
        rivers=[(LineString([(1000, 3000), (2000, 2000), (3000, 1500)]), 3)],
        towns=[Point(2200, 2200).buffer(260)],
        roads=[(LineString([(500, 2000), (3500, 2100)]), "major_road")],
        lakes=[],
    )
    cfg = merge(DEFAULTS, {"margin_px": 64})
    cfg["seed"] = 42
    return coarse, vec, cfg


def test_blocks_join_without_seams(world):
    coarse, vec, cfg = world
    res, m = cfg["resolution_m"], cfg["margin_px"]
    x0, y0, w, h = 1500.0, 2900.0, 240, 120  # crosses the river, road and town

    def block(bx, bw):
        X0 = x0 + (bx - m) * res
        full = build_block(coarse, vec, cfg, X0, y0 + m * res, bw + 2 * m, h + 2 * m)
        return full[m:m + h, m:m + bw]

    whole = block(0, w)
    halves = np.hstack([block(0, w // 2), block(w // 2, w // 2)])
    assert np.abs(whole - halves).max() < 1e-3


def _shore(coarse, cfg, xs, ys):
    X, Y = np.meshgrid(xs, ys)
    base = coarse.sample(coarse.dem, xs, ys, order=3)
    return shore_field(coarse, cfg, X, Y, xs, ys, base, Noise(cfg["seed"] + cfg["seed_offset"])), base


def test_land_follows_the_shore_field(world):
    coarse, vec, cfg = world
    res = cfg["resolution_m"]
    n = coarse.dem.shape[0] * 10
    out = build_block(coarse, vec, cfg, 0.0, coarse.y0, n, n)
    xs = (np.arange(n) + 0.5) * res
    ys = coarse.y0 - (np.arange(n) + 0.5) * res
    shore, base = _shore(coarse, cfg, xs, ys)
    assert np.array_equal(out > 0, shore > 0)
    # The shore really moves where it's allowed to ...
    free = xs > coarse.x0 + coarse.dem.shape[1] * coarse.res * 0.3
    assert ((shore > 0) != (base > 0))[:, free].sum() > 100
    # ... and stays on the (smoothed) 50 m coast where it's held (ports, shore towns).
    held = xs < coarse.x0 + coarse.dem.shape[1] * coarse.res * 0.2
    smooth = coarse.sample(coarse.shore_sd, xs, ys, order=3)
    assert np.array_equal((shore > 0)[:, held], (smooth > 0)[:, held])


def test_shore_is_the_same_at_any_resolution(world):
    """The 1 m coastline and the 5 m height map must agree: sample both at shared points."""
    coarse, _, cfg = world
    xs5 = 1000.0 + (np.arange(200) + 0.5) * 5
    ys5 = 3000.0 - (np.arange(200) + 0.5) * 5
    xs1 = 1000.0 + (np.arange(1000) + 0.5) * 1
    ys1 = 3000.0 - (np.arange(1000) + 0.5) * 1
    s5, _ = _shore(coarse, cfg, xs5, ys5)
    s1, _ = _shore(coarse, cfg, xs1, ys1)
    # 5 m pixel centres fall on every 5th 1 m centre, offset by 2.
    assert np.abs(s5 - s1[2::5, 2::5]).max() < 0.05


def test_detail_adds_relief_on_land(world):
    coarse, vec, cfg = world
    res = cfg["resolution_m"]
    out = build_block(coarse, vec, cfg, 1000.0, 2500.0, 200, 200)
    xs = 1000.0 + (np.arange(200) + 0.5) * res
    ys = 2500.0 - (np.arange(200) + 0.5) * res
    base = coarse.sample(coarse.dem, xs, ys, order=3)
    diff = (out - base)[base > 5]
    assert 0.3 < diff.std() < 30

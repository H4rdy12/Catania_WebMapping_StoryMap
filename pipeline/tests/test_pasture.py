"""Pasture: walled in-bye where the enclosure field says so, a clear ring round settlements,
parched grass by the desert, varied field spacing, and blocks that join without seams."""

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import Point, box

from build_dem5 import smooth_shore_distance
from worldgen.detail import DEFAULTS as DETAIL
from worldgen.detail import TERRAINS, Coarse, merge
from worldgen.pasture import DEFAULTS, DRY, INBYE, MEADOW, PastureFields, cover_block, sample_seeds


@pytest.fixture(scope="module")
def world():
    """An 8 km square of pasture: walled in the west half, a village at the centre,
    desert just off the south edge."""
    n, res = 160, 50.0
    dem = np.full((n, n), 150.0, np.float32) + np.linspace(0, 80, n, dtype=np.float32)[None, :]
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    weights["pasture"][:] = 1.0
    land = np.ones((n, n), bool)
    coast = (distance_transform_edt(np.pad(land, 1, constant_values=False))[1:-1, 1:-1] * res).astype(np.float32)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast,
                    upland=gaussian_filter(grey_dilation(dem, size=(5, 5)), 1.5),
                    shore_sd=smooth_shore_distance(land, coast, res), calm=np.ones_like(dem))
    xs = (np.arange(n) + 0.5) * res
    ys = n * res - (np.arange(n) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    enclosure = np.where(X < 4000, 1.0, -1.0).astype(np.float32)
    d_town = np.maximum(np.hypot(X - 4000, Y - 4000) - 250, 0).astype(np.float32)
    dry = np.clip(1 - Y / 2500, 0, 1).astype(np.float32)
    pf = PastureFields(enclosure=enclosure, height=np.clip((X - 4000) / 4000, 0, 1).astype(np.float32),
                       pasture=np.ones((n, n), np.float32), dry=dry, bleed=np.zeros((n, n), np.float32),
                       d_town=d_town, bracken_t=0.2, heather_t=0.3)
    c = merge(DEFAULTS, None)
    dcfg = merge(DETAIL, None)
    dcfg["seed"] = 42
    return coarse, pf, dcfg, c


def test_classes_and_town_ring(world):
    coarse, pf, dcfg, c = world
    res = dcfg["resolution_m"]
    out = cover_block(coarse, pf, [], dcfg, c, 0.0, 8000.0, 1600, 1600)
    xs = (np.arange(1600) + 0.5) * res
    ys = 8000.0 - (np.arange(1600) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    far = (np.hypot(X - 4000, Y - 4000) > 900) & (Y > 3000)
    assert (out[far & (X < 3500)] == INBYE).mean() > 0.9  # walled land is in-bye
    r = np.hypot(X - 4000, Y - 4000)
    assert (out[r < 200] == 0).all()  # nothing on the footprint
    ring = (r > 320) & (r < 250 + 0.6 * c["town_buffer_m"])
    assert (out[ring] == MEADOW).mean() > 0.9  # clear meadow round the village: no walls, no sheep
    assert (out[Y < 300] == DRY).mean() > 0.4  # parched by the desert
    assert (out[Y > 3000] == DRY).sum() == 0


def test_blocks_join_without_seams(world):
    coarse, pf, dcfg, c = world
    whole = cover_block(coarse, pf, [], dcfg, c, 1000.0, 7000.0, 400, 200)
    left = cover_block(coarse, pf, [], dcfg, c, 1000.0, 7000.0, 200, 200)
    right = cover_block(coarse, pf, [], dcfg, c, 2000.0, 7000.0, 200, 200)
    assert np.array_equal(whole, np.hstack([left, right]))


def test_field_spacing_varies():
    rng = np.random.default_rng(1)
    area = box(0, 0, 4000, 2000)
    seeds = sample_seeds(area, lambda x, y: 100 if x < 2000 else 400, rng, 100)
    west, east = (seeds[:, 0] < 2000).sum(), (seeds[:, 0] >= 2000).sum()
    assert west > 6 * east  # small fields low down, big intakes higher up
    from scipy.spatial import cKDTree
    d, _ = cKDTree(seeds).query(seeds, k=2)
    assert d[:, 1].min() > 0.45 * 100
    assert all(area.contains(Point(p)) for p in seeds)


def test_no_pasture_under_the_woods(world):
    from shapely.geometry import box

    coarse, pf, dcfg, c = world
    res = dcfg["resolution_m"]
    wood = box(1000, 5000, 2500, 6500)
    out = cover_block(coarse, pf, [], dcfg, c, 0.0, 8000.0, 1600, 1600, [wood])
    xs = (np.arange(1600) + 0.5) * res
    X, Y = np.meshgrid(xs, 8000.0 - xs)
    inside = (X > 1010) & (X < 2490) & (Y > 5010) & (Y < 6490)
    assert (out[inside] == 0).all()  # where there is forest there is no pasture
    ring = (X > 900) & (X < 2600) & (Y > 4900) & (Y < 6600) & ~((X > 990) & (X < 2510) & (Y > 4990) & (Y < 6510))
    assert (out[ring] > 0).mean() > 0.95  # right up to the trees

"""Farmland: squarish fields of mixed sizes, field states on target, floodplain and
settlement kept clear of crops, parching towards the desert, seamless blocks."""

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import box

from build_dem5 import smooth_shore_distance
from worldgen.detail import DEFAULTS as DETAIL
from worldgen.detail import TERRAINS, Coarse, merge
from worldgen.farmland import (
    DEFAULTS,
    DRY,
    FIELD_CLASSES,
    GRAIN,
    REEDS,
    WETMEADOW,
    FarmFields,
    cover_block,
    pick_states,
    split_rect,
)


def test_fields_are_squarish_and_mixed_in_size():
    c = merge(DEFAULTS, None)
    areas, aspects = [], []
    for seed in range(20):
        rects = split_rect(1200, 900, lambda u, v: 200, np.random.default_rng(seed), c)
        areas += [w * h for _, _, w, h in rects]
        aspects += [max(w, h) / min(w, h) for _, _, w, h in rects]
        assert abs(sum(w * h for _, _, w, h in rects) - 1200 * 900) < 1  # they tile the block
    assert max(aspects) <= c["fields"]["max_aspect"] + 1e-6  # no long thin strips
    p10, p90 = np.percentile(areas, [10, 90])
    assert p90 / p10 > 6  # very different sizes


def test_states_hit_their_shares():
    rng = np.random.default_rng(0)
    areas = rng.lognormal(10, 0.8, 2000)
    states = pick_states(areas, DEFAULTS["states"], rng)
    for name, share in DEFAULTS["states"].items():
        got = areas[[s == name for s in states]].sum() / areas.sum()
        assert abs(got - share) < 0.02


@pytest.fixture(scope="module")
def world():
    """An 8 km square of farmland: a floodplain band along y = 2000, a village at the
    centre, the desert just off the east edge."""
    n, res = 160, 50.0
    dem = np.full((n, n), 40.0, np.float32)
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    weights["fields"][:] = 1.0
    land = np.ones((n, n), bool)
    coast = (distance_transform_edt(np.pad(land, 1, constant_values=False))[1:-1, 1:-1] * res).astype(np.float32)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast,
                    upland=gaussian_filter(grey_dilation(dem, size=(5, 5)), 1.5),
                    shore_sd=smooth_shore_distance(land, coast, res), calm=np.ones_like(dem))
    xs = (np.arange(n) + 0.5) * res
    ys = n * res - (np.arange(n) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    flood = (2.0 - np.abs(Y - 2000) / 150).astype(np.float32)  # > 0 within 300 m of y = 2000
    ff = FarmFields(farm=np.ones((n, n), np.float32), flood=flood, outcrop=np.full((n, n), -9.0, np.float32),
                    d_town=np.maximum(np.hypot(X - 4000, Y - 4000) - 250, 0).astype(np.float32),
                    dry=np.clip(1 - (8000 - X) / 2000, 0, 1).astype(np.float32))
    fields = [(box(500, 4500, 3000, 7500), GRAIN, 0.0), (box(5000, 4600, 7500, 7600), GRAIN, 30.0)]
    c = merge(DEFAULTS, None)
    dcfg = merge(DETAIL, None)
    dcfg["seed"] = 42
    return coarse, ff, fields, dcfg, c


def test_cover_classes(world):
    coarse, ff, fields, dcfg, c = world
    res = dcfg["resolution_m"]
    out, ang = cover_block(coarse, ff, fields, [], [], dcfg, c, 0.0, 8000.0, 1600, 1600)
    xs = (np.arange(1600) + 0.5) * res
    ys = 8000.0 - (np.arange(1600) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    plain = np.abs(Y - 2000) < 150
    assert np.isin(out[plain], [WETMEADOW, REEDS]).mean() > 0.95  # the floodplain is wet meadow
    assert not np.isin(out[plain], list(FIELD_CLASSES)).any()  # never ploughed
    inside = (X > 700) & (X < 2800) & (Y > 4700) & (Y < 7300)
    assert (out[inside] == GRAIN).all() and (ang[inside] == 0).all()  # the field, with its direction
    assert (out[np.hypot(X - 4000, Y - 4000) < 200] == 0).all()  # nothing on the village footprint
    assert (out[(X > 7700) & (Y < 4000) & ~plain] == DRY).mean() > 0.4  # parched by the desert
    assert (out[X < 5000] == DRY).sum() == 0


def test_blocks_join_without_seams(world):
    coarse, ff, fields, dcfg, c = world
    whole, a1 = cover_block(coarse, ff, fields, [], [], dcfg, c, 2000.0, 6000.0, 400, 200)
    left, a2 = cover_block(coarse, ff, fields, [], [], dcfg, c, 2000.0, 6000.0, 200, 200)
    right, a3 = cover_block(coarse, ff, fields, [], [], dcfg, c, 3000.0, 6000.0, 200, 200)
    assert np.array_equal(whole, np.hstack([left, right]))
    assert np.array_equal(a1, np.hstack([a2, a3]))


def test_nothing_drawn_under_the_woods(world):
    coarse, ff, fields, dcfg, c = world
    res = dcfg["resolution_m"]
    wood = box(5200, 2600, 6800, 3800)  # on open grass, off the floodplain
    out, _ = cover_block(coarse, ff, fields, [], [], dcfg, c, 0.0, 8000.0, 1600, 1600, [wood])
    xs = (np.arange(1600) + 0.5) * res
    X, Y = np.meshgrid(xs, 8000.0 - xs)
    assert (out[(X > 5210) & (X < 6790) & (Y > 2610) & (Y < 3790)] == 0).all()
    assert (out[(X > 5000) & (X < 5150) & (Y > 2700) & (Y < 3700)] > 0).all()

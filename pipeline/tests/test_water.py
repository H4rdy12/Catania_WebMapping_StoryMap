"""Lakes and rivers: a smooth, seamless 1 m lake shore that agrees with the 50 m lake,
held still at fixed points; river shapes with varying widths; depth bands that deepen
inward."""

import itertools

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from build_dem5 import smooth_shore_distance
from build_water_hd import depth_bands, trace_block
from worldgen.detail import DEFAULTS as DETAIL
from worldgen.detail import TERRAINS, Coarse, merge
from worldgen.lakes import DEFAULTS, max_depth, river_depth, river_polygon
from worldgen.noise import Noise


@pytest.fixture(scope="module")
def world():
    """An 8 km square of hills with a round lake of 2 km radius in the middle."""
    n, res = 160, 50.0
    dem = np.full((n, n), 100.0, np.float32)
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    weights["hills"][:] = 1.0
    land = np.ones((n, n), bool)
    coast = (distance_transform_edt(np.pad(land, 1, constant_values=False))[1:-1, 1:-1] * res).astype(np.float32)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast,
                    upland=gaussian_filter(grey_dilation(dem, size=(5, 5)), 1.5),
                    shore_sd=smooth_shore_distance(land, coast, res), calm=np.ones_like(dem))
    xs = (np.arange(n) + 0.5) * res
    X, Y = np.meshgrid(xs, n * res - xs)
    water = np.hypot(X - 4000, Y - 4000) < 2000
    dist = ((distance_transform_edt(~water) - distance_transform_edt(water)) * res).astype(np.float32)
    lake_sd = smooth_shore_distance(~water, dist, res)
    calm = np.where(X < 2500, 0.0, 1.0).astype(np.float32)  # held still on the west shore
    dcfg = merge(DETAIL, None)
    dcfg["seed"] = 42
    c = merge(DEFAULTS, None)
    return coarse, lake_sd, calm, dcfg, c, Noise(dcfg["seed"] + c["seed_offset"])


def test_shore_follows_the_lake_and_is_still_where_held(world):
    coarse, lake_sd, calm, dcfg, c, noise = world
    polys = trace_block(coarse, lake_sd, calm, dcfg, c, noise, 5500.0, 4512.0, 1024.0, 2.0)
    assert polys, "the east shore crosses this block"
    edge = [Point(p) for g in polys for p in g.exterior.coords if 5520 < p[0] < 6500 and 3510 < p[1] < 4490]
    r = np.array([np.hypot(p.x - 4000, p.y - 4000) for p in edge])
    assert np.abs(r - 2000).max() < 0.7 * (c["rock_m"] + c["rough_m"]) + 40  # wanders, but stays near
    assert r.std() > 2  # and does wander (rocky hills)
    still = trace_block(coarse, lake_sd, calm, dcfg, c, noise, 1500.0, 4512.0, 1024.0, 2.0)
    pts = [p for g in still for p in g.exterior.coords if 1520 < p[0] < 2480 and 3510 < p[1] < 4490]
    rs = np.array([np.hypot(x - 4000, y - 4000) for x, y in pts])
    assert np.abs(rs - 2000).max() < 60  # held still: just the smoothed 50 m outline


def test_blocks_join_without_seams(world):
    coarse, lake_sd, calm, dcfg, c, noise = world
    whole = trace_block(coarse, lake_sd, calm, dcfg, c, noise, 5000.0, 5000.0, 1024.0, 2.0)
    halves = [g for x0, y0 in ((5000.0, 5000.0), (5512.0, 5000.0), (5000.0, 4488.0), (5512.0, 4488.0))
              for g in trace_block(coarse, lake_sd, calm, dcfg, c, noise, x0, y0, 512.0, 2.0)]  # four quarters
    a, b = unary_union(whole), unary_union(halves)
    assert a.area > 1000 and a.symmetric_difference(b).area < 1.0


def test_depth_bands_nest_and_deepen():
    c = merge(DEFAULTS, None)
    lake = Point(0, 0).buffer(1500)
    bands = depth_bands(lake, max_depth(lake.area, c), c)
    depths = [d for _, _, _, d in bands]
    assert depths[0] == 0 and depths == sorted(depths) and depths[-1] <= c["depth"]["max_m"]
    for (outer, *_), (inner, *_) in itertools.pairwise(bands):
        assert outer.buffer(0.5).contains(inner)


def test_rivers_vary_in_width_and_deepen_midstream():
    c = merge(DEFAULTS, None)
    noise = Noise(7)
    line = LineString([(0, 0), (1500, 300), (3000, 0), (4500, 400)])
    big = river_polygon(line, 3, 300, 0, noise, c)
    small = river_polygon(line, 1, 10, 0, noise, c)
    assert big.area > 2.5 * small.area
    widths = [big.intersection(LineString([(x, -200), (x, 600)])).length for x in range(400, 4200, 150)]
    assert max(widths) > 1.25 * min(widths)  # swells and narrows
    assert river_depth(3, 0.0, c) == 0 and river_depth(3, 0.8, c) > river_depth(3, 0.4, c)
    inner = river_polygon(line, 3, 300, 0, noise, c, 0.6)
    assert big.buffer(0.5).contains(inner)

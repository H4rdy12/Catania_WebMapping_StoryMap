"""Forests: kept off rivers, lakes, crossings, cities and settlement clearings; settlements
ringed by trees; blocks join without seams."""

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import LineString, Point

from build_dem5 import smooth_shore_distance
from worldgen.detail import DEFAULTS as DETAIL
from worldgen.detail import TERRAINS, Coarse, merge
from worldgen.forest import DEFAULTS, ForestFields, ForestVectors, forest_block


@pytest.fixture(scope="module")
def world():
    """An 8 km square of forest district, all land, with a river, lake, bridge, city and village."""
    n, res = 160, 50.0
    dem = np.full((n, n), 120.0, np.float32) + np.linspace(0, 60, n, dtype=np.float32)[None, :]
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    weights["forest"][:] = 1.0
    land = np.ones((n, n), bool)
    land[:, :2] = False  # a sliver of sea on the west edge
    coast = ((distance_transform_edt(land) - distance_transform_edt(~land)) * res).astype(np.float32)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast,
                    upland=gaussian_filter(grey_dilation(np.clip(dem, 0, None), size=(5, 5)), 1.5),
                    shore_sd=smooth_shore_distance(land, coast, res), calm=np.ones_like(dem))
    c = merge(DEFAULTS, None)
    ff = ForestFields(threshold=np.full((n, n), -0.05, np.float32), sites=np.zeros((0, 3)),
                      desert_near=np.zeros((n, n), np.float32),
                      ring=np.zeros((n, n), np.float32), labels=np.ones((n, n), np.int32),
                      district=np.zeros((n, n), np.int16), bias=np.zeros((n, n), np.float32),
                      near=np.ones((n, n), np.int32))
    vec = ForestVectors(
        rivers=[(LineString([(1000, 7000), (4000, 4000), (7000, 1000)]), 3)],
        lakes=[Point(6000, 6000).buffer(300)],
        crossings=[Point(4000, 4000)],
        cities=[Point(2000, 2000).buffer(400)],
        settlements=[Point(6000, 3000).buffer(260)],
        rides=[(LineString([(500, 4000), (7500, 4000)]), "kings_road")],
    )
    dcfg = merge(DETAIL, None)
    dcfg["seed"] = 42
    return coarse, ff, vec, dcfg, c


def _grid(x0, y0, w, h, res):
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    return np.meshgrid(xs, ys)


def test_buffers_are_clear(world):
    coarse, ff, vec, dcfg, c = world
    res = dcfg["resolution_m"]
    _, kind = forest_block(coarse, ff, vec, dcfg, c, 0.0, 8000.0, 1600, 1600)
    X, Y = _grid(0.0, 8000.0, 1600, 1600, res)
    b = c["buffers"]
    trees = kind > 0
    assert trees.mean() > 0.3  # it is a forest
    river = vec.rivers[0][0]
    d_river = np.vectorize(lambda x, y: river.distance(Point(x, y)))(X[::8, ::8], Y[::8, ::8])
    assert not (trees[::8, ::8] & (d_river < b["river_m"][2] - res)).any()
    for geom, buf in ((vec.lakes[0], b["lake_m"]), (vec.cities[0], b["city_m"]),
                      (vec.settlements[0], b["settlement_m"]), (vec.crossings[0], b["crossing_m"])):
        d = np.vectorize(lambda x, y, g=geom: g.distance(Point(x, y)))(X[::8, ::8], Y[::8, ::8])
        assert not (trees[::8, ::8] & (d < buf - res)).any()
    ride = vec.rides[0][0]
    d = np.vectorize(lambda x, y: ride.distance(Point(x, y)))(X[:, ::4], Y[:, ::4])
    assert not (trees[:, ::4] & (d < b["ride_m"]["kings_road"] - res)).any()


def test_settlements_are_ringed_by_trees(world):
    coarse, ff, vec, dcfg, c = world
    res = dcfg["resolution_m"]
    ring = ff.ring.copy()
    yy, xx = np.mgrid[0:ring.shape[0], 0:ring.shape[1]]
    d = np.hypot((xx + 0.5) * 50 - 6000, coarse.y0 - (yy + 0.5) * 50 - 3000) - 260
    ring[:] = c["ring"]["boost"] * np.clip((d - 120) / 150, 0, 1) * np.clip((650 - d) / 200, 0, 1)
    ff2 = ForestFields(**{**ff.__dict__, "threshold": np.full_like(ff.threshold, 0.1), "ring": ring})
    _, kind = forest_block(coarse, ff2, vec, dcfg, c, 5000.0, 4000.0, 400, 400)
    X, Y = _grid(5000.0, 4000.0, 400, 400, res)
    r = np.hypot(X - 6000, Y - 3000) - 260
    in_ring = (r > 300) & (r < 500)
    outside = (r > 1000)
    assert (kind > 0)[in_ring].mean() > (kind > 0)[outside].mean() + 0.2


def test_blocks_join_without_seams(world):
    coarse, ff, vec, dcfg, c = world
    m = 64
    x0, y0, w, h = 3000.0, 5000.0, 240, 120

    def block(bx, bw):
        X0 = x0 + (bx - m) * 5.0
        g, k = forest_block(coarse, ff, vec, dcfg, c, X0, y0 + m * 5.0, bw + 2 * m, h + 2 * m)
        return g[m:m + h, m:m + bw], k[m:m + h, m:m + bw]

    g, k = block(0, w)
    g1, k1 = block(0, w // 2)
    g2, k2 = block(w // 2, w // 2)
    assert np.abs(g - np.hstack([g1, g2])).max() < 1e-2
    assert (k == np.hstack([k1, k2])).mean() > 0.999


def test_woods_in_other_districts_follow_their_terrain(world):
    """A placed wood in pasture is broadleaf only; in the mountains, pine only; none in the hills."""
    coarse, ff, _vec, dcfg, c = world
    from worldgen.forest import TYPE_BROADLEAF, TYPE_CONIFER
    sites = np.array([[4000.0, 4000.0, 900.0]])
    for terrain, expect in (("pasture", {TYPE_BROADLEAF}), ("mountains", {TYPE_CONIFER}), ("hills", set())):
        w = {t: np.zeros_like(coarse.dem) for t in coarse.weights}
        w[terrain][:] = 1.0
        fields = {k: v for k, v in coarse.__dict__.items() if not k.startswith("_")}
        co = Coarse(**{**fields, "weights": w})
        f2 = ForestFields(**{**ff.__dict__, "sites": sites})
        _, kind = forest_block(co, f2, ForestVectors([], [], [], [], [], []), dcfg, c, 3000.0, 5000.0, 400, 400)
        assert set(np.unique(kind[kind > 0]).tolist()) == expect


def test_forest_thins_near_the_desert(world):
    coarse, ff, _vec, dcfg, c = world
    empty = ForestVectors([], [], [], [], [], [])
    _, far = forest_block(coarse, ff, empty, dcfg, c, 2000.0, 6000.0, 600, 600)
    f2 = ForestFields(**{**ff.__dict__, "desert_near": np.ones_like(ff.desert_near)})
    _, near = forest_block(coarse, f2, empty, dcfg, c, 2000.0, 6000.0, 600, 600)
    assert (near > 0).mean() < 0.5 * (far > 0).mean()

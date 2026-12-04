"""Brick country: the land cover classes and their shares, seamless blocks, no cover under
the woods, quarries and pits carved believably (and safely re-run), part-flooded old pits,
and unit names."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt, gaussian_filter, grey_dilation
from shapely.geometry import Point, box

from build_dem5 import smooth_shore_distance
from carve_brick import carve
from worldgen.brick import (
    DEFAULTS,
    GRASS,
    GREEN,
    HEATH,
    QUARRY,
    BrickFields,
    cover_block,
    pit_water,
    unit_name,
)
from worldgen.detail import DEFAULTS as DETAIL
from worldgen.detail import TERRAINS, Coarse, merge

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def world():
    """An 8 km square of hills rising west to east, a village in the middle."""
    n, res = 160, 50.0
    dem = np.full((n, n), 200.0, np.float32) + np.linspace(0, 300, n, dtype=np.float32)[None, :]
    weights = {t: np.zeros((n, n), np.float32) for t in TERRAINS}
    weights["hills"][:] = 1.0
    land = np.ones((n, n), bool)
    coast = (distance_transform_edt(np.pad(land, 1, constant_values=False))[1:-1, 1:-1] * res).astype(np.float32)
    coarse = Coarse(dem=dem, x0=0.0, y0=n * res, res=res, weights=weights, coast_dist=coast,
                    upland=gaussian_filter(grey_dilation(dem, size=(5, 5)), 1.5),
                    shore_sd=smooth_shore_distance(land, coast, res), calm=np.ones_like(dem))
    xs = (np.arange(n) + 0.5) * res
    X, Y = np.meshgrid(xs, n * res - xs)
    height = np.clip(X / 8000, 0, 1).astype(np.float32)
    bf = BrickFields(weight=np.ones((n, n), np.float32), height=height,
                     tor=np.where(height > 0.95, 1.0, -1.0).astype(np.float32),
                     d_town=np.maximum(np.hypot(X - 4000, Y - 4000) - 250, 0).astype(np.float32),
                     slope=np.full((n, n), 0.04, np.float32))
    c = merge(DEFAULTS, None)
    dcfg = merge(DETAIL, None)
    dcfg["seed"] = 42
    return coarse, bf, dcfg, c


def test_cover_classes_and_features(world):
    coarse, bf, dcfg, c = world
    q = box(1000, 6000, 1300, 6200)
    out, ang = cover_block(coarse, bf, [(q, QUARRY, 30.0)], dcfg, c, 0.0, 8000.0, 1600, 1600)
    share = np.bincount(out.ravel(), minlength=13) / out.size
    assert share[HEATH] + share[GRASS] > 0.6  # mostly heath and rough grass
    assert 0.01 < share[GREEN] < 0.2  # some greener meadow, so it is not all brick
    xs = (np.arange(1600) + 0.5) * dcfg["resolution_m"]
    X, Y = np.meshgrid(xs, 8000.0 - xs)
    inq = (X > 1020) & (X < 1280) & (Y > 6020) & (Y < 6180)
    assert (out[inq] == QUARRY).all() and (ang[inq] == 30).all()  # benches run along the quarry
    assert (out[(X > 2000) & (X < 6000)] != QUARRY).all()


def test_blocks_join_without_seams(world):
    coarse, bf, dcfg, c = world
    whole, _ = cover_block(coarse, bf, [], dcfg, c, 1000.0, 7000.0, 400, 200)
    left, _ = cover_block(coarse, bf, [], dcfg, c, 1000.0, 7000.0, 200, 200)
    right, _ = cover_block(coarse, bf, [], dcfg, c, 2000.0, 7000.0, 200, 200)
    assert np.array_equal(whole, np.hstack([left, right]))


def test_no_cover_under_the_woods(world):
    coarse, bf, dcfg, c = world
    wood = box(1000, 5000, 2500, 6500)
    out, _ = cover_block(coarse, bf, [], dcfg, c, 0.0, 8000.0, 1600, 1600, [wood])
    xs = (np.arange(1600) + 0.5) * dcfg["resolution_m"]
    X, Y = np.meshgrid(xs, 8000.0 - xs)
    assert (out[(X > 1010) & (X < 2490) & (Y > 5010) & (Y < 6490)] == 0).all()


def test_quarry_is_cut_in_benches_never_raised():
    c = merge(DEFAULTS, None)["carve"]
    n, res = 80, 5.0
    z = np.tile(np.linspace(100, 160, n, dtype=np.float32), (n, 1))  # a hillside rising east
    mask = np.zeros((n, n), bool)
    mask[20:60, 15:70] = True
    new = carve(z, mask, "quarry", res, c, np.random.default_rng(0))
    assert (new <= z + 1e-4).all() and (new[~mask] == z[~mask]).all()
    assert (z - new).max() <= c["max_face_m"] + 1e-3  # faces stay a believable height
    assert (z - new)[mask].mean() > 3  # it really is dug in
    assert len(np.unique(np.round(new[mask]))) > 3  # stepped benches, not one floor


def test_pits_are_hollows_and_flooded_ones_deeper():
    c = merge(DEFAULTS, None)["carve"]
    z = np.full((60, 60), 50.0, np.float32)
    mask = np.zeros_like(z, bool)
    mask[10:50, 10:50] = True
    dry = carve(z, mask, "clay_pit", 5.0, c, np.random.default_rng(1))
    wet = carve(z, mask, "flooded_pit", 5.0, c, np.random.default_rng(1))
    assert c["pit_depth_m"][0] - 0.1 <= 50 - dry.min() <= c["pit_depth_m"][1] + 0.1
    assert wet.min() < dry.min()
    spoil = carve(z, mask, "spoil", 5.0, c, np.random.default_rng(2))
    assert spoil[30, 30] > 50 + c["spoil_m"][0] - 0.5 and (spoil >= z).all()


def test_old_pits_are_only_part_flooded():
    for pit in (Point(0, 0).buffer(120), Point(0, 0).buffer(45), box(0, 0, 200, 60)):
        for bank in (16, 30):
            water = pit_water(pit, bank)
            assert not water.is_empty and pit.contains(water)
            assert 0.15 * pit.area <= water.area < 0.9 * pit.area  # walls show above the water
            assert pit.exterior.distance(water) > 4  # set back from the rim


def test_unit_names():
    assert unit_name("Silford Brickhills", 3) == "Silford Unit 3"
    assert unit_name("Penton Tors", 12) == "Penton Unit 12"


def test_carving_twice_gives_the_same_heights(tmp_path):
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_origin

    from build_dem5 import _TO3857

    # A small 5 m height map round (0.01, 0.01) lon/lat, and one quarry, pit and spoil heap.
    x0, y0 = _TO3857.transform(0.0, 0.02)
    n = 400
    z = (np.tile(np.linspace(1000, 1600, n), (n, 1))).astype(np.int16)  # decimetres
    dem = tmp_path / "dem5.tif"
    with rasterio.open(dem, "w", driver="GTiff", width=n, height=n, count=1, dtype="int16", crs="EPSG:3857",
                       transform=from_origin(x0, y0, 5.0, 5.0), nodata=-32768) as d:
        d.write(z, 1)

    def sq(lon, lat, s, kind):
        return {"type": "Feature", "properties": {"kind": kind},
                "geometry": box(lon, lat, lon + s, lat + s).__geo_interface__}

    sites = tmp_path / "sites.geojson"
    sites.write_text(json.dumps({"type": "FeatureCollection", "features": [
        sq(0.003, 0.010, 0.002, "quarry"), sq(0.006, 0.010, 0.001, "spoil"),
        sq(0.010, 0.005, 0.0015, "flooded_pit")]}))
    cmd = [sys.executable, str(ROOT / "pipeline" / "carve_brick.py"), "--dem5", str(dem), "--sites", str(sites)]
    runs = []
    for _ in range(3):
        subprocess.run(cmd, check=True, capture_output=True)
        with rasterio.open(dem) as d:
            runs.append(d.read(1))
    assert (runs[0] != z).any()  # something was carved
    assert np.array_equal(runs[0], runs[1]) and np.array_equal(runs[1], runs[2])

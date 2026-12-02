"""Terrain checks on a coarse grid (fast). Run with: make test"""

import copy
from pathlib import Path

import numpy as np
import pytest
import yaml

from worldgen.board import build_board
from worldgen.export import lonlat_to_merc
from worldgen.terrain import build_terrain
from worldgen.vectorize import land_polygons, region_polygons

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "world.yml").read_text())


@pytest.fixture(scope="module")
def coarse():
    cfg = copy.deepcopy(CONFIG)
    cfg["terrain"]["resolution_m"] = 500
    board = build_board(cfg)
    return cfg, board, build_terrain(board, cfg, lonlat_to_merc(0, 0))


def test_has_land_and_sea(coarse):
    _, _, t = coarse
    land = (t.elevation > 0).mean()
    assert 0.2 < land < 0.6
    assert t.elevation.min() < -100


def test_mountains_are_highest(coarse):
    _, board, t = coarse
    mean_height = {}
    for terrain in ("mountains", "fields"):
        idx = [i for i, h in enumerate(t.land_sites) if board.cells[h].terrain == terrain]
        mean_height[terrain] = t.elevation[np.isin(t.region, idx)].mean()
    assert mean_height["mountains"] > 3 * mean_height["fields"]


def test_reproducible(coarse):
    cfg, board, t = coarse
    again = build_terrain(board, cfg, lonlat_to_merc(0, 0))
    assert np.array_equal(t.elevation, again.elevation)


def test_every_land_hex_gets_a_region(coarse):
    _, _, t = coarse
    land = land_polygons(t)
    from shapely.geometry import MultiPolygon

    regions = region_polygons(t, MultiPolygon(land))
    assert len(regions) == len(t.land_sites) == 19


def test_rivers_and_lakes(coarse):
    from worldgen.hydrology import run_hydrology

    cfg, _, t = coarse
    cfg = copy.deepcopy(cfg)
    cfg["hydrology"]["coarse_factor"] = 1  # the coarse test grid is already 500 m
    hyd = run_hydrology(t, cfg)
    assert len(hyd.rivers) > 10
    assert all(p["order"] >= 1 for _, p in hyd.rivers)
    # Water ends up in the sea: the biggest catchment is a sizeable share of the island.
    assert hyd.accumulation_km2.max() > 50


def test_deserts_have_no_lakes_or_springs(coarse):
    from worldgen.hydrology import run_hydrology

    cfg, _, t = coarse
    cfg = copy.deepcopy(cfg)
    cfg["hydrology"]["coarse_factor"] = 1
    hyd = run_hydrology(t, cfg)
    desert = [i for i, terr in enumerate(t.land_terrain) if terr == "desert"]
    in_desert = np.isin(t.region, desert)
    # No water flows in the desert at all: nothing accumulates there, and no river enters it.
    assert hyd.accumulation_km2[in_desert].max() == 0
    for line, _ in hyd.rivers:
        inside = sum(in_desert[int((t.y0 - y) / t.res), int((x - t.x0) / t.res)] for x, y in line.coords[1:-1])
        assert inside <= 1  # at most touching the edge where it soaks away
    for poly, _ in hyd.lakes:
        c = poly.representative_point()
        r = int((t.y0 - c.y) / t.res)
        col = int((c.x - t.x0) / t.res)
        assert not in_desert[r, col]


def test_rotation_keeps_the_world_identical(coarse):
    from worldgen.rotate import rotate_point, rotate_terrain

    _, _, t = coarse
    t = copy.deepcopy(t)
    before = t.elevation.copy()
    origin = lonlat_to_merc(0, 0)
    rotate_terrain(t, origin, 1)
    assert t.elevation.shape == before.shape[::-1]
    assert np.array_equal(np.sort(t.elevation.ravel()), np.sort(before.ravel()))  # same heights, turned
    rotate_terrain(t, origin, 3)  # a full turn brings it back exactly
    assert np.array_equal(t.elevation, before)
    x, y = rotate_point(origin[0] + 1000, origin[1], origin, 1)  # east -> north
    assert abs(x - origin[0]) < 1e-6 and abs(y - origin[1] - 1000) < 1e-6

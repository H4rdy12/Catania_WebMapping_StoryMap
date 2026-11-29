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

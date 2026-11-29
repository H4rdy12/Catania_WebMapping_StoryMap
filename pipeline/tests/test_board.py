"""Sanity checks for the board generator. Run with: make test"""

from pathlib import Path

import yaml

from worldgen.board import HOT_NUMBERS, build_board
from worldgen.hexgrid import Hex, axial_to_offset, offset_to_axial, ring

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "world.yml").read_text())


def test_offset_axial_round_trip():
    for col in range(-8, 9):
        for row in range(-5, 6):
            assert axial_to_offset(offset_to_axial(col, row)) == (col, row)


def test_ring_sizes():
    assert len(ring(0)) == 1
    assert len(ring(3)) == 18


def test_catan_sized_island():
    board = build_board(CONFIG)
    assert len(board.zone("land")) == 19
    assert len(board.zone("sea")) == 18
    assert len(board.ports) == 9


def test_one_desert_without_number():
    board = build_board(CONFIG)
    deserts = [c for c in board.zone("land") if c.terrain == "desert"]
    assert len(deserts) == 1 and deserts[0].number is None


def test_no_adjacent_hot_numbers():
    board = build_board(CONFIG)
    hot = {c.hex for c in board.zone("land") if c.number in HOT_NUMBERS}
    for h in hot:
        assert not any(n in hot for n in h.neighbours())


def test_world_edge_on_both_sides():
    board = build_board(CONFIG)
    sides = {c.side for c in board.zone("world_edge")}
    assert sides == {"west", "east"}


def test_same_seed_same_world():
    a, b = build_board(CONFIG), build_board(CONFIG)
    assert [(c.hex, c.terrain, c.number) for c in a.cells.values()] == [
        (c.hex, c.terrain, c.number) for c in b.cells.values()
    ]


def test_ports_touch_land():
    board = build_board(CONFIG)
    for p in board.ports:
        assert p.land_hex in p.sea_hex.neighbours()
        assert board.cells[p.land_hex].zone == "land"
        assert p.sea_hex.distance(Hex(0, 0)) == 3

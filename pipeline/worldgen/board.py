"""Builds the board: which hex is land, sea or world edge, plus terrain,
number tokens, ports and names. Pure logic, no file I/O, so it's easy to test.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .hexgrid import Hex, axial_to_offset, offset_to_axial, ring
from .names import NameGenerator

HOT_NUMBERS = {6, 8}


@dataclass
class Cell:
    hex: Hex
    zone: str  # land | sea | deep_sea | world_edge
    terrain: str | None = None
    number: int | None = None
    name: str | None = None
    side: str | None = None  # for world_edge cells: "west" or "east"


@dataclass
class Port:
    id: str
    sea_hex: Hex
    land_hex: Hex
    kind: str  # "generic" or a resource name

    @property
    def ratio(self) -> str:
        return "3:1" if self.kind == "generic" else "2:1"


@dataclass
class Board:
    cells: dict[Hex, Cell] = field(default_factory=dict)
    ports: list[Port] = field(default_factory=list)
    sea_names: list[str] = field(default_factory=list)

    def zone(self, zone: str) -> list[Cell]:
        return [c for c in self.cells.values() if c.zone == zone]


def build_board(cfg: dict) -> Board:
    rng = random.Random(cfg["seed"])
    names = NameGenerator(rng)
    b = cfg["board"]
    land_r = b["land_radius"]
    sea_r = land_r + b["sea_ring"]
    rows, cols = b["rows"], b["columns"]
    edge_cols = b["world_edge_columns"]
    half_rows, half_cols = rows // 2, cols // 2

    board = Board()

    # 1. Classify every cell of the rectangular grid.
    for row in range(-half_rows, half_rows + 1):
        for col in range(-half_cols, half_cols + 1):
            h = offset_to_axial(col, row)
            d = h.distance()
            if d <= land_r:
                zone = "land"
            elif d <= sea_r:
                zone = "sea"
            elif abs(col) > half_cols - edge_cols:
                zone = "world_edge"
            else:
                zone = "deep_sea"
            cell = Cell(hex=h, zone=zone)
            if zone == "world_edge":
                cell.side = "west" if col < 0 else "east"
            board.cells[h] = cell

    land = sorted(board.zone("land"), key=lambda c: (c.hex.r, c.hex.q))

    # 2. Deal terrain from the bag.
    bag = [t for t, n in cfg["terrain_bag"].items() for _ in range(n)]
    if len(bag) != len(land):
        raise ValueError(f"terrain_bag has {len(bag)} tiles but there are {len(land)} land hexes")
    rng.shuffle(bag)
    for cell, terrain in zip(land, bag):
        cell.terrain = terrain
        cell.name = names.region(terrain)

    # 3. Deal number tokens, re-shuffling until no two 6/8s touch (Catan rule).
    producing = [c for c in land if c.terrain != "desert"]
    tokens = list(cfg["number_tokens"])
    if len(tokens) != len(producing):
        raise ValueError(f"{len(tokens)} number tokens for {len(producing)} producing hexes")
    for _ in range(1000):
        rng.shuffle(tokens)
        placed = {c.hex: t for c, t in zip(producing, tokens)}
        if not _hot_numbers_adjacent(placed):
            break
    for cell in producing:
        cell.number = placed[cell.hex]

    # 4. Ports on every other hex of the coastal sea ring.
    kinds = list(cfg["ports"])
    rng.shuffle(kinds)
    coast_ring = ring(land_r + 1)
    for i, sea_hex in enumerate(coast_ring[::2][: len(kinds)]):
        land_neighbours = [n for n in sea_hex.neighbours() if board.cells.get(n, Cell(n, "")).zone == "land"]
        board.ports.append(
            Port(id=f"port_{i}", sea_hex=sea_hex, land_hex=land_neighbours[0], kind=kinds[i])
        )

    board.sea_names = [names.sea() for _ in range(2)]
    return board


def _hot_numbers_adjacent(placed: dict[Hex, int]) -> bool:
    for h, n in placed.items():
        if n in HOT_NUMBERS and any(placed.get(nb) in HOT_NUMBERS for nb in h.neighbours()):
            return True
    return False


__all__ = ["Board", "Cell", "Port", "axial_to_offset", "build_board"]

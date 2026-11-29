"""Pointy-top hex grid maths (axial coordinates), in projected metres.

Reference: https://www.redblobgames.com/grids/hexagons/
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from shapely.geometry import Polygon

SQRT3 = math.sqrt(3.0)

# Axial neighbour directions for a pointy-top grid, clockwise from east.
DIRECTIONS: tuple[tuple[int, int], ...] = (
    (1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1),
)


@dataclass(frozen=True)
class Hex:
    """A hex cell in axial coordinates (q, r)."""

    q: int
    r: int

    @property
    def s(self) -> int:
        return -self.q - self.r

    def distance(self, other: Hex | None = None) -> int:
        """Hex distance to another hex (or to the origin)."""
        other = other or Hex(0, 0)
        return (abs(self.q - other.q) + abs(self.r - other.r) + abs(self.s - other.s)) // 2

    def neighbour(self, direction: int) -> Hex:
        dq, dr = DIRECTIONS[direction % 6]
        return Hex(self.q + dq, self.r + dr)

    def neighbours(self) -> list[Hex]:
        return [self.neighbour(d) for d in range(6)]

    @property
    def id(self) -> str:
        return f"hex_{self.q}_{self.r}"


def offset_to_axial(col: int, row: int) -> Hex:
    """Convert 'odd-r' offset coordinates (rectangular grid) to axial."""
    q = col - (row - (row & 1)) // 2
    return Hex(q, row)


def axial_to_offset(h: Hex) -> tuple[int, int]:
    """Convert axial to 'odd-r' offset coordinates (col, row)."""
    col = h.q + (h.r - (h.r & 1)) // 2
    return col, h.r


def hex_center(h: Hex, size: float) -> tuple[float, float]:
    """Centre of a hex in metres relative to the grid origin. North is +y."""
    x = size * SQRT3 * (h.q + h.r / 2.0)
    y = -size * 1.5 * h.r
    return x, y


def hex_polygon(h: Hex, size: float, origin: tuple[float, float] = (0.0, 0.0)) -> Polygon:
    """Hexagon polygon for a cell, offset by a projected origin."""
    cx, cy = hex_center(h, size)
    ox, oy = origin
    corners = []
    for i in range(6):
        angle = math.radians(60 * i - 30)
        corners.append((ox + cx + size * math.cos(angle), oy + cy + size * math.sin(angle)))
    return Polygon(corners)


ORIGIN = Hex(0, 0)


def ring(radius: int, center: Hex = ORIGIN) -> list[Hex]:
    """All hexes exactly `radius` steps from `center`, walked clockwise."""
    if radius == 0:
        return [center]
    results = []
    dq, dr = DIRECTIONS[4]
    h = Hex(center.q + dq * radius, center.r + dr * radius)
    for direction in range(6):
        for _ in range(radius):
            results.append(h)
            h = h.neighbour(direction)
    return results

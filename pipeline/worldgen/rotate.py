"""Rotate the finished island by quarter turns around its centre.

Everything is generated first (terrain, rivers, lakes, settlements), then turned as a
whole, so the world is identical, just facing a different way. The height map is
rotated by whole pixels (np.rot90), so nothing is resampled or blurred. The sheet,
the world-edge bands and the open-sea labels stay where they are.
"""

from __future__ import annotations

import numpy as np
from shapely import affinity

from .terrain import Terrain


def rotate_point(x: float, y: float, origin: tuple[float, float], quarter_turns: int) -> tuple[float, float]:
    """Counter-clockwise (to the left) by 90 degrees x quarter_turns."""
    dx, dy = x - origin[0], y - origin[1]
    for _ in range(quarter_turns % 4):
        dx, dy = -dy, dx
    return origin[0] + dx, origin[1] + dy


def rotate_geom(geom, origin, quarter_turns: int):
    return affinity.rotate(geom, 90 * (quarter_turns % 4), origin=origin)


def rotate_terrain(terrain: Terrain, origin: tuple[float, float], quarter_turns: int) -> None:
    """Rotate the height map and region grid in place."""
    k = quarter_turns % 4
    if k == 0:
        return
    minx, miny, maxx, maxy = terrain.bounds
    corners = [rotate_point(x, y, origin, k) for x, y in ((minx, miny), (maxx, maxy))]
    terrain.elevation = np.ascontiguousarray(np.rot90(terrain.elevation, k))
    terrain.region = np.ascontiguousarray(np.rot90(terrain.region, k))
    terrain.x0 = min(c[0] for c in corners)
    terrain.y0 = max(c[1] for c in corners)

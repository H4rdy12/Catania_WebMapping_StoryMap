"""Turns the height map into vector layers: coastline, regions, contours."""

from __future__ import annotations

from collections import defaultdict

import contourpy
import numpy as np
from scipy.ndimage import gaussian_filter
from shapely.geometry import LineString, MultiPolygon, Polygon, shape
from shapely.ops import unary_union

from .terrain import Terrain


def _generator(terrain: Terrain, z: np.ndarray) -> contourpy.ContourGenerator:
    # contourpy wants ascending y, so flip the north-up grid.
    return contourpy.contour_generator(
        terrain.xs(), terrain.ys()[::-1], z[::-1],
        line_type=contourpy.LineType.Separate,
        fill_type=contourpy.FillType.OuterOffset,
    )


def land_polygons(terrain: Terrain, min_area_px: float = 6) -> list[Polygon]:
    """Every piece of land (island, islet) as a polygon, traced at sea level."""
    gen = _generator(terrain, terrain.elevation)
    points, offsets = gen.filled(0.0, 1e6)
    polys = []
    for pts, offs in zip(points, offsets):
        rings = [pts[offs[i]:offs[i + 1]] for i in range(len(offs) - 1)]
        poly = Polygon(rings[0], rings[1:]).buffer(0)
        if poly.area >= min_area_px * terrain.res**2:
            polys.append(poly)
    return sorted(polys, key=lambda p: -p.area)


def contour_lines(terrain: Terrain, levels: list[float], smooth_px: float = 1.5,
                  min_length_px: float = 8) -> dict[float, list[LineString]]:
    """Contour lines at the given heights, lightly smoothed so they don't look pixelated."""
    gen = _generator(terrain, gaussian_filter(terrain.elevation, smooth_px))
    tol = terrain.res * 0.5
    out = {}
    for level in levels:
        lines = []
        for pts in gen.lines(level):
            if len(pts) < 3:
                continue
            line = LineString(pts).simplify(tol)
            if line.length >= min_length_px * terrain.res:
                lines.append(line)
        out[level] = lines
    return out


def region_polygons(terrain: Terrain, land: MultiPolygon) -> dict[int, MultiPolygon]:
    """One (multi)polygon per land region, clipped to the smooth coastline."""
    from rasterio.features import shapes
    from rasterio.transform import from_origin

    transform = from_origin(terrain.x0, terrain.y0, terrain.res, terrain.res)
    parts: dict[int, list] = defaultdict(list)
    for geom, value in shapes(terrain.region, mask=terrain.region >= 0, transform=transform):
        parts[int(value)].append(shape(geom))
    regions = {}
    for idx, geoms in parts.items():
        merged = unary_union(geoms).buffer(terrain.res * 0.6).buffer(-terrain.res * 0.6)  # close pixel gaps
        merged = merged.simplify(terrain.res * 0.75).intersection(land)
        if not merged.is_empty:
            regions[idx] = merged
    return regions


def main_part(geom) -> Polygon:
    """The largest polygon of a (multi)polygon."""
    if geom.geom_type == "Polygon":
        return geom
    return max(geom.geoms, key=lambda g: g.area)

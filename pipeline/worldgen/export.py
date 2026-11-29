"""Projection and GeoJSON writing helpers.

Geometry is built in Web Mercator metres (EPSG:3857) and written as WGS84
(EPSG:4326), which is what GeoJSON (RFC 7946) and tippecanoe expect.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pyproj import Transformer
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform

_TO_WGS84 = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
_TO_MERC = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)

COORD_DECIMALS = 6  # ~0.1 m at the equator: plenty, and keeps files small


def lonlat_to_merc(lon: float, lat: float) -> tuple[float, float]:
    return _TO_MERC.transform(lon, lat)


def to_wgs84(geom: BaseGeometry) -> BaseGeometry:
    """Reproject a 3857 geometry to 4326 and round coordinates."""

    def _project(x, y, z=None):
        lon, lat = _TO_WGS84.transform(x, y)
        if hasattr(lon, "__iter__"):
            return (
                tuple(round(v, COORD_DECIMALS) for v in lon),
                tuple(round(v, COORD_DECIMALS) for v in lat),
            )
        return round(lon, COORD_DECIMALS), round(lat, COORD_DECIMALS)

    return transform(_project, geom)


def feature(
    geom: BaseGeometry, properties: dict[str, Any], minzoom: int | None = None
) -> dict[str, Any]:
    """Build a GeoJSON feature (geometry in 3857 in, 4326 out).

    `minzoom` is written as a tippecanoe hint so the feature is left out of
    tiles below that zoom, and also copied into properties for the style.
    """
    props = dict(properties)
    f: dict[str, Any] = {"type": "Feature", "properties": props, "geometry": mapping(to_wgs84(geom))}
    if minzoom is not None:
        props["minzoom"] = minzoom
        f["tippecanoe"] = {"minzoom": minzoom}
    return f


def write_layer(path: Path, features: list[dict[str, Any]]) -> None:
    """Write a FeatureCollection with one feature per line (git-diff friendly)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ids = [f["properties"].get("id") for f in features]
    if None in ids or len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: every feature needs a unique 'id'")
    lines = [json.dumps(f, ensure_ascii=False, separators=(",", ":")) for f in features]
    with path.open("w", encoding="utf-8") as fh:
        fh.write('{"type":"FeatureCollection","features":[\n')
        fh.write(",\n".join(lines))
        fh.write("\n]}\n")

"""Brick country: the hills (brick) districts as sandstone and clay country.

Rules (agreed with the user, 4 Dec 2026):
  - The geology decides the layout: sandstone on the high ground (tors on the hilltops,
    stepped quarries in the hillsides, each with a spoil heap and a track down to a road),
    clay in the valley floors (clay pits, "marl holes", round the towns and down the
    valleys), and the brick and pottery works between, by the roads and rivers.
  - Potteries-style industry: dense clusters of bottle kilns, chimneys, drying sheds and
    yards round every settlement, the busiest round the biggest town.
  - About 30 % of the clay pits are old and worked out and part-flooded: milky turquoise
    water well down inside the pit, set back 16-30 m from the rim with reeds at the
    waterline, the stepped walls showing above it; the rest are raw ochre working pits.
  - A light rose-brown wash over the whole district: rose-brown heath and gorse on the
    high ground, rough grass in the valleys; the strong reds come from the tors, quarry
    faces, spoil, clay and brick buildings. No woods. To keep it from reading as all brick,
    about 5 % more is greener meadow (low ground, by streams and round the villages) and a
    few percent is grey gravel and scree (steep slopes, below the tors, gravel patches).
  - Working kilns smoke a little at close zoom.
  - The workings are cut into the land, not painted on: quarries are dug back into the
    hillside as stepped benches down to a flat floor at the entrance level, clay pits are
    shallow stepped hollows (the flooded ones deeper), spoil heaps stand up beside the
    quarries (carve_brick.py edits the 5 m height map, only under each site).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .detail import Coarse
from .noise import Noise

DEFAULTS = {
    "terrain": "hills",
    "tor_share": 0.025,  # of each district, on the hilltops
    "heath_level": 0.5,  # height (0..1 in the district) above which heath takes over from grass
    "gorse_share": 0.25,  # of the heath and rough grass, in patches
    "green_level": 0.3,  # greener meadow patches where the green noise is above this (about 5 %)
    "scree_slope": 0.16,  # scree on slopes steeper than this ...
    "gravel_level": 0.36,  # ... and gravel patches where the gravel noise is above this
    # Many quarries, cut into the steeper hillsides and escarpments, some in quarry
    # fields of several workings close together.
    "quarries": {"per_km2": 0.05, "min": 20, "area_ha": [1, 18], "spacing_m": 650,
                 "height": [0.25, 0.9], "slope": [0.05, 0.4], "spoil_share": 0.35, "track_max_m": 3000},
    "pits": {"per_km2": 0.05, "min": 12, "area_ha": [1, 6], "spacing_m": 550, "old_share": 0.3,
             "height_max": 0.45, "slope_max": 0.06, "near_river_m": 1500, "near_town_m": 2500, "reed_m": 4,
             "water_inset_m": [16, 30]},  # old pits: water set back this far from the rim, below the walls
    "works": {
        # Brickworks units per settlement, by kind (dense, Potteries-style), plus 1-2
        # distribution centres each. Units are named "<district> Unit <n>".
        "per_town": {"city": [18, 26], "free_town": [18, 26], "walled_city": [18, 26], "capital": [18, 26],
                     "village": [8, 12], "harbour_village": [5, 8]},
        "distribution_per_town": [1, 3],  # numpy upper bound is exclusive: 1 or 2
        "ring_m": [280, 1500],  # from the footprint
        "setback_m": 14,  # yard edge from the road centre line (the drive bridges it)
        "gap_m": 6,  # between neighbouring yards: packed close
        "kilns": [3, 6], "kiln_r_m": [5, 7],
        "yard_m": [55, 80], "dist_yard_m": [110, 170],
        "smoking": 0.6,  # share of kilns that are firing (smoke at z16)
    },
    # How the workings are dug into the 5 m height map (carve_brick.py).
    "carve": {
        "bench_m": 6, "bench_w_m": 9,  # quarry benches: height and width of each step
        "floor_below_m": 1.0,  # quarry floor this far below the lowest point of its rim (the entrance)
        "max_face_m": 35,  # tallest quarry face
        "pit_depth_m": [3, 7], "pit_bench_m": 1.5, "pit_bench_w_m": 6,  # clay pits: dug below ground
        "flooded_extra_m": 2,  # old pits were dug deeper before they flooded
        "spoil_m": [4, 10],  # spoil heap height
        "margin_m": 40,
    },
    "seed_offset": 83,
}

HEATH, GORSE, GRASS, TOR, QUARRY, SPOIL, CLAY, POND, REEDS, YARD, GREEN, SCREE = range(1, 13)
CLASS_NAMES = {HEATH: "heath", GORSE: "gorse", GRASS: "rough grass", TOR: "sandstone tor", QUARRY: "quarry",
               SPOIL: "spoil heap", CLAY: "clay pit", POND: "flooded pit", REEDS: "reeds", YARD: "works yard",
               GREEN: "green meadow", SCREE: "gravel and scree"}


@dataclass
class BrickFields:
    """50 m fields from the pre-pass (same grid as Coarse)."""

    weight: np.ndarray  # 0..1 weight of hills districts
    height: np.ndarray  # 0..1 height within the district
    tor: np.ndarray  # > 0 on the tors
    d_town: np.ndarray  # metres to the nearest settlement footprint
    slope: np.ndarray | None = None  # rise over run (50 m)


def unit_name(district: str, n: int) -> str:
    """'Silford Brickhills', 3 -> 'Silford Unit 3': the district's first word and a number."""
    return f"{district.split()[0]} Unit {n}"


def pit_water(pit, bank_m: float):
    """The water in an old, part-flooded pit: set back bank_m from the rim (at most a fifth of
    the pit's width), so the stepped walls show above it. Never the full pit."""
    import math

    bank = min(bank_m, 0.2 * math.sqrt(pit.area))
    water = pit.buffer(-bank)
    if water.is_empty or water.area < 0.15 * pit.area:
        water = pit.buffer(-bank / 2)
    return water


def tor_noise(noise: Noise, X, Y) -> np.ndarray:
    return 0.6 * noise.fbm(X / 300 + 17.0, Y / 300 - 4.0, 2) + 0.4 * noise.fbm(X / 80 - 9.0, Y / 80 + 2.0, 2)


def blob(cx: float, cy: float, area_m2: float, elong: float, angle: float, noise: Noise, k: int):
    """A rounded, slightly irregular shape of about this area, stretched along `angle`."""
    from shapely.geometry import Polygon

    a = math.sqrt(area_m2 * elong / math.pi)
    b = a / elong
    t = np.linspace(0, 2 * math.pi, 48, endpoint=False)
    wob = 1 + 0.4 * np.array([noise.fbm(math.cos(v) * 2.2 + k * 7.1, math.sin(v) * 2.2 - k * 3.3, 3) for v in t])
    x, y = a * np.cos(t) * wob, b * np.sin(t) * wob
    ca, sa = math.cos(angle), math.sin(angle)
    return Polygon(np.column_stack([cx + x * ca - y * sa, cy + x * sa + y * ca])).buffer(0)


def cover_block(coarse: Coarse, bf: BrickFields, feats: list, dcfg: dict, c: dict,
                x0: float, y0: float, w: int, h: int, woods: list | tuple = ()) -> tuple[np.ndarray, np.ndarray]:
    """Land cover class and a direction (degrees, 255 none: quarry benches run along it)
    per pixel of a w x h block. `feats` is a list of (polygon, class, angle_deg)."""
    from rasterio.features import rasterize
    from rasterio.transform import from_origin

    res = dcfg["resolution_m"]
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    tr = from_origin(x0, y0, res, res)

    hgt = coarse.sample(bf.height, xs, ys)
    # Heath gives way to grass downhill through a ragged, dithered mix, not a hard edge.
    up = (hgt + 0.18 * noise.fbm(X / 400 + 3.0, Y / 400 - 3.0, 2) + 0.1 * noise.fbm(X / 90 - 8.0, Y / 90 + 4.0, 2)
          + 0.1 * noise.fbm(X / 18 + 2.0, Y / 18 - 6.0, 1))
    out = np.where(up > c["heath_level"], HEATH, GRASS).astype(np.uint8)
    gorse = 0.6 * noise.fbm(X / 140 - 21.0, Y / 140 + 11.0, 2) + 0.4 * noise.fbm(X / 35 + 5.0, Y / 35 - 7.0, 1)
    out[gorse > 0.55 - c["gorse_share"]] = GORSE
    # Greener meadow: low ground, by the streams and round the villages, in soft patches.
    green = (0.6 * noise.fbm(X / 260 + 41.0, Y / 260 - 13.0, 2) + 0.4 * noise.fbm(X / 60 - 5.0, Y / 60 + 9.0, 2)
             + 0.35 * (0.5 - hgt))
    out[green > c["green_level"]] = GREEN
    # Gravel and scree: steep slopes, the aprons below the tors, and scattered gravel patches.
    tor = coarse.sample(bf.tor, xs, ys) + 0.3 * noise.fbm(X / 20 + 1.0, Y / 20 - 1.0, 2)
    grit = 0.5 * noise.fbm(X / 120 - 31.0, Y / 120 + 17.0, 2) + 0.5 * noise.fbm(X / 25 + 7.0, Y / 25 - 3.0, 1)
    scree = grit > c["gravel_level"]
    if bf.slope is not None:
        sl = coarse.sample(bf.slope, xs, ys)
        scree |= (sl > c["scree_slope"]) & (grit > 0.15)
    scree |= (tor > -0.35) & (grit > 0.05)
    out[scree] = SCREE
    out[tor > 0] = TOR
    ang = np.full(out.shape, 255, np.uint8)
    for cls in (QUARRY, SPOIL, CLAY, REEDS, POND, YARD):  # in drawing order (pit walls, then reeds, then water)
        geoms = [(g, a) for g, k, a in feats if k == cls]
        if not geoms:
            continue
        m = rasterize(((g, 1) for g, _ in geoms), out_shape=(h, w), transform=tr, fill=0, dtype="uint8") > 0
        out[m] = cls
        if cls == QUARRY:
            aa = rasterize(((g, int(a) % 180) for g, a in geoms), out_shape=(h, w), transform=tr, fill=255,
                           dtype="uint8")
            ang[m] = aa[m]
    if len(woods):
        under = rasterize(((g, 1) for g in woods), out_shape=(h, w), transform=tr, fill=0, dtype="uint8")
        out[under > 0] = 0
    out[coarse.sample(bf.d_town, xs, ys) < 30] = 0
    out[coarse.sample(bf.weight, xs, ys) < 0.5] = 0
    ang[out != QUARRY] = 255
    return out, ang

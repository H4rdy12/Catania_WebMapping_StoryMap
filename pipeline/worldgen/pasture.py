"""Sheep country: dry stone walls, field barns, shepherds' huts and fell land cover for
the pasture (wool) districts, after the English Lake District.

Rules (agreed with the user, 1 Dec 2026):
  - About 38 % of each pasture district is walled: valley floors, lower slopes and the
    land round settlements. The rest is open fell.
  - Walled blocks vary in size and shape: small in-bye fields (about 1-5 ha) near
    settlements and on the valley floor, bigger intakes higher up, the odd large block
    (neighbouring fields merged), all with gently wandering walls.
  - The fell wall (head-dyke) runs round the top of the walled land; a few walls climb
    straight up the fellside from it. Lanes through walled land are walled on both sides.
    Walls stop at streams, lakes, forests, settlements and the shore.
  - One field barn per 4-6 fields; shepherds' huts out on the fell (about 1 per 2 km2),
    many with a sheepfold. All small, square, grey and unnamed.
  - Land cover, kept low-contrast (it's grazing land): in-bye grass inside the walls,
    rough grazing on the open fell, autumn-russet bracken on about 5 % of the district
    (mid slopes), heather on the higher, drier tops, rushes along streams and in hollows,
    scree under the steepest ground.

Like the forests, everything is built from smooth 50 m fields (sampled the same way at
any resolution) plus noise in world metres, so the 5 m land cover agrees with the walls.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import distance_transform_edt

from .detail import Coarse, _burn_lines
from .noise import Noise

DEFAULTS = {
    "terrain": "pasture",
    "enclosed_share": 0.38,
    "bracken_share": 0.06,  # comes out at about 5 % once streams and scree take their share
    "heather_share": 0.08,  # of the open fell
    "relief_sigma_m": 1500,  # "valley floor" = lower than the land within about this distance
    "enclosure_noise": 0.6,
    "enclosure_scale_m": 1600,
    "field": {
        "small_m": 110,  # spacing of field centres in the in-bye (about 1 ha fields)
        "large_m": 520,  # ... and in the highest intakes (about 25 ha)
        "jitter": 0.4,  # each field's spacing varies by up to this much
        "merge": 0.12,  # share of fields merged with a neighbour into a bigger block
        "warp_m": 22,  # how far walls wander from straight
        "warp_scale_m": 260,
        "min_area_m2": 2500,
    },
    "walls": {
        "river_gap_m": 6,
        "lake_gap_m": 10,
        "lane_half_m": {"kings_road": 7, "major_road": 5, "minor_road": 4},
        "shore_gap_m": 15,
        "fellside": 6,  # walls running up the fell from the fell wall, per district
        "fellside_m": [400, 1500],
    },
    "barns": {"fields_per_barn": [4, 6], "size_m": [6, 10]},
    "huts": {"per_km2": 0.5, "fold_share": 0.4, "size_m": [5, 8], "fold_radius_m": [7, 12],
             "max_slope": 0.3, "river_gap_m": 30},
    "cover": {"rush_m": 40, "scree_slope": 0.45, "bracken_band": [0.25, 0.8], "seed_offset": 31},
    # Near the desert the grass parches and the land cover bleeds over the border:
    # fade_m into the pasture, bleed_m out into the sand as thinning tufts.
    "desert_edge": {"fade_m": 2500, "bleed_m": 700},
    # Not every valley is walled: open commons and hay meadows on low ground, no walls, no sheep.
    "open_lowland": {"scale_m": 2200, "level": 0.12, "strength": 1.6, "max_height": 0.4},
    # Settlements keep a clear ring (their own buildings and footprints go here): no walls,
    # no sheep, plain meadow fading out to the footprint.
    "town_buffer_m": 300,
}

INBYE, ROUGH, BRACKEN, HEATHER, RUSHES, SCREE, DRY, MEADOW = 1, 2, 3, 4, 5, 6, 7, 8
CLASS_NAMES = {INBYE: "in-bye grass", ROUGH: "rough grazing", BRACKEN: "bracken", HEATHER: "heather",
               RUSHES: "rushes", SCREE: "scree", DRY: "parched grass", MEADOW: "open meadow"}


@dataclass
class PastureFields:
    """50 m fields from the pre-pass (same grid as Coarse)."""

    enclosure: np.ndarray  # > 0 is walled land (threshold already taken off)
    height: np.ndarray  # 0 (valley floor) .. 1 (highest fell) within each district
    pasture: np.ndarray  # 0..1 weight of pasture districts
    dry: np.ndarray  # 0..1 parching near the desert (1 at the border)
    bleed: np.ndarray  # 0..1 tufts reaching into the desert (1 at the border, 0 at bleed_m)
    d_town: np.ndarray  # metres to the nearest settlement footprint
    bracken_t: float
    heather_t: float
    farm: np.ndarray | None = None  # 0..1 farm patches (build_farmland.py): no sheep, no walls


def enclosure_noise(noise: Noise, X, Y, c) -> np.ndarray:
    s = c["enclosure_scale_m"]
    return c["enclosure_noise"] * noise.fbm(X / s + 3.0, Y / s - 11.0, 3)


def common_noise(noise: Noise, X, Y, c) -> np.ndarray:
    """> 0 where low ground is left open (commons, hay meadows)."""
    o = c["open_lowland"]
    return noise.fbm(X / o["scale_m"] - 23.0, Y / o["scale_m"] + 47.0, 3) - o["level"]


def bracken_noise(noise: Noise, X, Y) -> np.ndarray:
    # Mostly small-scale, so it comes out as many scattered patches rather than one big blob.
    return (0.3 * noise.fbm(X / 380 + 41.0, Y / 380 - 3.0, 2) + 0.5 * noise.fbm(X / 110 - 7.0, Y / 110 + 2.0, 2)
            + 0.2 * noise.fbm(X / 35 + 3.0, Y / 35 - 5.0, 1))


def heather_noise(noise: Noise, X, Y) -> np.ndarray:
    return (0.25 * noise.fbm(X / 420 - 61.0, Y / 420 + 17.0, 2) + 0.35 * noise.fbm(X / 130 + 5.0, Y / 130 - 9.0, 2)
            + 0.15 * noise.fbm(X / 40 - 2.0, Y / 40 + 8.0, 1))


def cover_block(coarse: Coarse, pf: PastureFields, rivers: list, dcfg: dict, c: dict,
                x0: float, y0: float, w: int, h: int, woods: list | tuple = ()) -> np.ndarray:
    """Land cover class per pixel of a w x h block (0 outside pasture districts, and 0
    under the woods: where there is forest there is no pasture)."""
    res = dcfg["resolution_m"]
    noise = Noise(dcfg["seed"] + c["cover"]["seed_offset"])
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    elev = coarse.sample(coarse.dem, xs, ys, order=3)
    gy, gx = np.gradient(elev, res)
    slope = np.hypot(gx, gy)
    past = coarse.sample(pf.pasture, xs, ys)
    enc = coarse.sample(pf.enclosure, xs, ys)
    hgt = coarse.sample(pf.height, xs, ys)

    out = np.full(X.shape, ROUGH, np.uint8)
    lo, hi = c["cover"]["bracken_band"]
    band = np.clip(1 - np.abs(hgt - (lo + hi) / 2) / ((hi - lo) / 2), 0, 1)
    out[(heather_noise(noise, X, Y) + 0.5 * hgt) > pf.heather_t] = HEATHER
    out[(bracken_noise(noise, X, Y) + 0.6 * band) > pf.bracken_t] = BRACKEN
    out[(slope > c["cover"]["scree_slope"]) & (hgt > 0.5)] = SCREE
    wet = noise.fbm(X / 150 + 9.0, Y / 150 - 9.0, 2)
    if rivers:
        burned = _burn_lines(rivers, x0, y0, res, w, h)
        if burned.any():
            d = distance_transform_edt(burned == 0) * res
            out[(d < c["cover"]["rush_m"] * (0.6 + wet)) & (slope < 0.12)] = RUSHES
    out[(hgt < 0.12) & (slope < 0.03) & (wet > 0.18)] = RUSHES
    out[enc > 0] = INBYE
    # Open low ground (commons, hay meadows): unwalled, ungrazed.
    o = c["open_lowland"]
    out[(enc <= 0) & (hgt < o["max_height"]) & (common_noise(noise, X, Y, c) > 0) & (out != RUSHES)] = MEADOW
    # Parched grass near the desert, dithered so the change is a ragged blend, not a line.
    dry = coarse.sample(pf.dry, xs, ys)
    if dry.max() > 0:
        dither = 0.5 + 0.5 * noise.fbm(X / 60 + 13.0, Y / 60 - 29.0, 2) + 0.25 * (noise.fbm(X / 15, Y / 15, 1))
        p = np.where(out == INBYE, 0.6 * dry, dry) ** 0.8
        out[(dither < p) & (dry > 0.02) & (out != RUSHES)] = DRY
    # Settlements: a clear meadow ring with a ragged edge, and nothing on the footprint itself.
    dt = coarse.sample(pf.d_town, xs, ys)
    edge = c["town_buffer_m"] * (1 + 0.3 * noise.fbm(X / 120 + 7.0, Y / 120 - 7.0, 2))
    out[(dt < edge) & (out != RUSHES)] = MEADOW
    out[dt < 30] = 0
    if pf.farm is not None:  # under the farm patches: plain meadow (the farmland layer draws the fields)
        out[(coarse.sample(pf.farm, xs, ys) > 0.5) & (out != 0)] = MEADOW
    out[past < 0.5] = 0
    if len(woods):  # the forest's own outlines, at 5 m: nothing grazes under the trees
        from rasterio.features import rasterize
        from rasterio.transform import from_origin

        under = rasterize(((g, 1) for g in woods), out_shape=(h, w), transform=from_origin(x0, y0, res, res),
                          fill=0, dtype="uint8")
        out[under > 0] = 0
    bleed = coarse.sample(pf.bleed, xs, ys)
    if bleed.max() > 0:
        tuft = 0.5 + 0.5 * noise.fbm(X / 40 - 3.0, Y / 40 + 3.0, 2)
        out[(past < 0.5) & (bleed > 0.02) & (tuft < bleed ** 1.5)] = DRY
    return out


# --- walls and buildings (vector, per district) -------------------------------------------
def field_spacing(u: float, c: dict, rng) -> float:
    """Spacing between field centres: small in the in-bye (u=0) to large intakes (u=1)."""
    f = c["field"]
    s = f["small_m"] + (f["large_m"] - f["small_m"]) * u ** 1.5
    return s * (1 + f["jitter"] * (2 * rng.random() - 1))


def sample_seeds(area, spacing_at, rng, min_spacing: float) -> np.ndarray:
    """Field centres spread over `area` (a shapely geometry) with a spacing that varies
    with position (a dart-throwing Poisson-disc sampler on a hash grid)."""
    import shapely

    minx, miny, maxx, maxy = area.bounds
    cell = min_spacing
    n = int((maxx - minx) * (maxy - miny) / (min_spacing**2) * 1.6) + 10
    cand = np.column_stack([rng.uniform(minx, maxx, n), rng.uniform(miny, maxy, n)])
    inside = shapely.contains_xy(area, cand[:, 0], cand[:, 1])
    cand = cand[inside]
    grid: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    out = []
    for x, y in cand:
        r = spacing_at(x, y)
        gx, gy = int((x - minx) // cell), int((y - miny) // cell)
        reach = math.ceil(r / cell) + 3
        ok = True
        for i in range(gx - reach, gx + reach + 1):
            for j in range(gy - reach, gy + reach + 1):
                for px, py, pr in grid.get((i, j), ()):
                    if (px - x) ** 2 + (py - y) ** 2 < (0.5 * (r + pr)) ** 2:
                        ok = False
                        break
                if not ok:
                    break
            if not ok:
                break
        if ok:
            grid.setdefault((gx, gy), []).append((x, y, r))
            out.append((x, y))
    return np.asarray(out, np.float64).reshape(-1, 2)


def warp_geom(geom, noise: Noise, c: dict):
    """Let straight walls wander: densify, then move every vertex by a smooth noise field
    of its position (shared walls move identically on both sides)."""
    import shapely

    f = c["field"]
    s, a = f["warp_scale_m"], f["warp_m"]
    g = shapely.segmentize(geom, s / 6)

    def move(xy):
        x, y = xy[:, 0], xy[:, 1]
        dx = a * noise.fbm(x / s + 17.0, y / s - 5.0, 2) * 2
        dy = a * noise.fbm(x / s - 29.0, y / s + 13.0, 2) * 2
        return np.column_stack([x + dx, y + dy])

    return shapely.transform(g, move)


def square(cx, cy, size, angle):
    from shapely.geometry import Polygon

    h = size / 2
    ca, sa = math.cos(angle), math.sin(angle)
    pts = [(-h, -h), (h, -h), (h, h), (-h, h)]
    return Polygon([(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in pts])

"""Wheat country: a European patchwork of fields for the fields (wheat) districts.

Rules (agreed with the user, 3 Dec 2026):
  - About 60 % of each fields district is arable, laid out as an irregular rectangular
    patchwork: fields of very different sizes (smaller near villages, larger out on the
    plain, with plenty of exceptions), squarish rather than long and thin, the odd field
    merged with its neighbour into an L or a bigger block, each block turned to its own grain.
  - Field boundaries are a mix of hedgerows (with the odd hedgerow tree) and dry stone
    walls: walls on the higher, stonier ground and round the outcrops, hedges in the
    lower, softer country, in stretches rather than alternating field by field.
  - Each field is in one state, chosen per field so the colours make a patchwork:
    about 60 % ripe grain (gold), 10 % green crop, 30 % freshly ploughed (brown furrows).
  - Kept clear: roads (15-25 m), rivers (30 m), settlements (250 m ring) and cities
    (400 m ring), lakes, woods and the shore.
  - Nothing is ploughed on the river floodplain (land within a couple of metres of the
    height of the nearest river): wet meadow with reed beds and boggy patches instead.
  - About 3 % of each district is gravelly rock outcrops on knolls and the steepest bits.
  - Farmsteads (2-3 thatched buildings round a yard) at field corners, about one per
    40-80 ha of arable, never on the floodplain or in a settlement ring.
  - About one field in ten has a single tree or a scarecrow in it.
  - The fields spill a little over the borders into neighbouring districts (a bleeding
    edge), except into the mountains and the desert. Towards the desert the farmland
    thins out on its own side instead and the unploughed ground parches.
  - Other districts may farm too, but under 5 % of the district (about 4 %), placed where
    it makes sense: close to the settlements (outside their clear rings) in the forest,
    pasture and hills; in the mountains only on the coastal fringe (the flattest, lowest
    ground near the shore), none inland; none in the desert.
    Their crops suit the land: more green fodder in the pastures, more oats and barley
    (grain) in the mountains, walls rather than hedges in the stony uplands.

As with the forests and pastures, decisions are made once on smooth 50 m fields and the
5 m land cover is drawn from the same fields plus the field polygons, so they agree.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import distance_transform_edt

from .detail import Coarse, _burn_lines
from .noise import Noise

DEFAULTS = {
    "terrain": "fields",
    "arable_share": 0.60,
    "cut_allowance": 1.2,  # take a little more at 50 m: road buffers, rings and tracks cut into it
    "states": {"grain": 0.60, "green": 0.10, "ploughed": 0.30},  # by area of arable
    "outcrop_share": 0.03,
    "max_slope": 0.14,  # never ploughed above this
    "arable_noise": 0.5,  # how patchy the unploughed remainder is
    "arable_scale_m": 1400,
    "floodplain": {
        # Land less than this many metres above its nearest river is floodplain, by Strahler order.
        "height_m": {1: 0.5, 2: 1.2, 3: 2.2, 4: 3.0},
        "max_width_m": 1800,
        "reed_m": 45,  # reed beds along the water
        "bog_share": 0.08,  # boggy reed patches on the wettest ground
    },
    "buffers": {
        "road_m": {"kings_road": 25, "major_road": 18, "minor_road": 15},
        "river_m": 30,
        "lake_m": 30,
        "settlement_m": 250,
        "city_m": 400,
        "shore_m": 40,
    },
    "fields": {
        "block_m": [700, 1300],  # spacing of block centres (each block has its own grain)
        "size_m": [120, 360],  # typical field side: near villages .. out on the plain
        "size_spread": 0.55,  # each field's size varies by about this much (log-normal)
        "big_share": 0.12,  # chance a field stops splitting early (a big field)
        "max_aspect": 2.0,  # longest side / shortest side, so no long thin strips
        "merge_share": 0.15,  # fields merged with a neighbour (L shapes, big blocks)
        "near_town_m": 2500,  # fields grow from small to large over this distance
        "split_ratio": [0.3, 0.7],
        "warp_m": 6,  # hedges are nearly straight
        "warp_scale_m": 320,
        "margin_m": 3,  # grass headland inside each hedge
        "track_m": 6,  # wider grass track between blocks
        "min_area_m2": 4000,
    },
    "hedges": {"tree_every_m": [60, 160], "tree_share": 0.45, "crown_m": [4, 7]},
    # One field in ten gets a lone tree or a scarecrow.
    "lone": {"share": 0.1, "tree_share": 0.65, "crown_m": [8, 13], "edge_m": 15},
    # The fields spill over the border into neighbouring districts (not the desert, nor the
    # mountains, which only farm their coastal fringe) ...
    "bleed": {"m": 700, "strength": 0.9, "not_into": ["desert", "mountains"]},
    # ... and thin out towards the desert on their own side, the bare ground parching.
    "desert_edge": {"fade_m": 4500, "clear_m": 500, "strength": 2.2},
    # Farm patches in the other districts: share of the district, where, and what grows.
    "other": {
        "share": 0.04,
        "max_share": 0.05,
        "near_town_m": 2500,  # forest, pasture and hills: within this of a settlement
        "terrains": {
            "pasture": {"near_towns": True, "states": {"grain": 0.3, "green": 0.4, "ploughed": 0.3},
                        "wall_share": 0.75, "size_m": [90, 220]},
            "forest": {"near_towns": True, "states": {"grain": 0.5, "green": 0.2, "ploughed": 0.3},
                       "wall_share": 0.15, "size_m": [90, 220]},
            "hills": {"near_towns": True, "states": {"grain": 0.5, "green": 0.2, "ploughed": 0.3},
                      "wall_share": 0.6, "size_m": [90, 220]},
            "mountains": {"near_towns": False, "near_coast_m": 3000,  # coastal fringe only
                          "states": {"grain": 0.45, "green": 0.3, "ploughed": 0.25},
                          "wall_share": 0.9, "size_m": [70, 180]},
        },
    },
    # Hedge or wall: walls where the ground is high or stony (near outcrops), hedges in
    # the low country; a noise field keeps each kind in coherent stretches.
    "boundaries": {"wall_share": 0.4, "scale_m": 1800, "segment_m": 120},
    "farms": {"arable_ha_per_farm": [40, 80], "house_m": [14, 22], "barn_m": [16, 28], "yard_m": 22},
    "seed_offset": 57,
}

GRAIN, GREEN, PLOUGHED, MARGIN, GRASS, WETMEADOW, REEDS, ROCK, YARD, DRY = 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
CLASS_NAMES = {GRAIN: "grain", GREEN: "green crop", PLOUGHED: "ploughed", MARGIN: "margins and tracks",
               GRASS: "grass", WETMEADOW: "wet meadow", REEDS: "reeds", ROCK: "rock outcrop", YARD: "farmyard",
               DRY: "parched grass"}
STATE_CLASS = {"grain": GRAIN, "green": GREEN, "ploughed": PLOUGHED}
FIELD_CLASSES = {GRAIN, GREEN, PLOUGHED, MARGIN}


@dataclass
class FarmFields:
    """50 m fields from the pre-pass (same grid as Coarse)."""

    farm: np.ndarray  # 0..1 weight of fields districts (meadows, outcrops and grass drawn here)
    flood: np.ndarray  # > 0 on the floodplain (metres below the flood line)
    outcrop: np.ndarray  # > 0 on rock outcrops
    d_town: np.ndarray  # metres to the nearest settlement footprint
    dry: np.ndarray  # 0..1 parching of the bare ground towards the desert


def outcrop_noise(noise: Noise, X, Y) -> np.ndarray:
    return 0.6 * noise.fbm(X / 260 + 5.0, Y / 260 - 5.0, 2) + 0.4 * noise.fbm(X / 70 - 3.0, Y / 70 + 9.0, 2)


def arable_noise(noise: Noise, X, Y, c) -> np.ndarray:
    s = c["arable_scale_m"]
    return c["arable_noise"] * noise.fbm(X / s - 13.0, Y / s + 31.0, 3)


def cover_block(coarse: Coarse, ff: FarmFields, fields: list, yards: list, rivers: list, dcfg: dict, c: dict,
                x0: float, y0: float, w: int, h: int, woods: list | tuple = ()) -> tuple[np.ndarray, np.ndarray]:
    """Land cover class and field direction (degrees 0-179, 255 = none) per pixel of a
    w x h block (class 0 outside the fields districts).

    `fields` is a list of (polygon, class, angle_deg); `yards` a list of polygons."""
    from rasterio.features import rasterize
    from rasterio.transform import from_origin

    res = dcfg["resolution_m"]
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    tr = from_origin(x0, y0, res, res)

    out = np.full(X.shape, GRASS, np.uint8)
    ang = np.full(X.shape, 255, np.uint8)
    # Floodplain: wet meadow, reeds by the water, bog in the wettest hollows.
    fl = coarse.sample(ff.flood, xs, ys)
    wet = noise.fbm(X / 120 + 9.0, Y / 120 - 9.0, 2)
    on_fp = fl + 0.4 * noise.fbm(X / 90 - 7.0, Y / 90 + 7.0, 2) > 0
    out[on_fp] = WETMEADOW
    fp = c["floodplain"]
    if rivers:
        burned = _burn_lines(rivers, x0, y0, res, w, h)
        if burned.any():
            d = distance_transform_edt(burned == 0) * res
            out[on_fp & (d < fp["reed_m"] * (0.5 + wet))] = REEDS
    out[on_fp & (fl > 1.0) & (wet > 0.5 - fp["bog_share"])] = REEDS
    # Rock outcrops: broken-up gravel and stone with grass and scrub between, not a solid slab.
    oc = (coarse.sample(ff.outcrop, xs, ys) + 0.45 * noise.fbm(X / 30 + 1.0, Y / 30 - 1.0, 2)
          + 0.25 * noise.fbm(X / 8 - 5.0, Y / 8 + 5.0, 1))
    out[(oc > 0.1) & ~on_fp] = ROCK
    # Fields: hedge-to-hedge they are margin, then the crop inside the headland.
    if fields:
        m = c["fields"]["margin_m"]
        outer = rasterize(((g, 1) for g, _, _ in fields), out_shape=(h, w), transform=tr, fill=0, dtype="uint8")
        out[outer > 0] = MARGIN
        inner = [(g.buffer(-m), k, a) for g, k, a in fields]
        inner = [(g, k, a) for g, k, a in inner if not g.is_empty]
        if inner:
            kk = rasterize(((g, k) for g, k, _ in inner), out_shape=(h, w), transform=tr, fill=0, dtype="uint8")
            aa = rasterize(((g, int(a) % 180) for g, _, a in inner), out_shape=(h, w), transform=tr, fill=255,
                           dtype="uint8")
            sel = kk > 0
            out[sel] = kk[sel]
            ang[sel] = aa[sel]
    if yards:
        yy = rasterize(((g, 1) for g in yards), out_shape=(h, w), transform=tr, fill=0, dtype="uint8")
        out[yy > 0] = YARD
        ang[yy > 0] = 255
    dt = coarse.sample(ff.d_town, xs, ys)
    farm = coarse.sample(ff.farm, xs, ys)
    # Parched bare ground towards the desert, dithered into a ragged blend.
    dry = coarse.sample(ff.dry, xs, ys)
    if dry.max() > 0:
        dither = 0.5 + 0.5 * noise.fbm(X / 60 + 13.0, Y / 60 - 29.0, 2)
        out[((out == GRASS) | (out == ROCK)) & (dry > 0.02) & (dither < dry ** 0.8)] = DRY
    # Outside the fields districts only the fields themselves (and farmyards) are drawn:
    # the farm patches and the fields bleeding over the border.
    own = (out == MARGIN) | (out == GRAIN) | (out == GREEN) | (out == PLOUGHED) | (out == YARD)
    out[(farm < 0.5) & ~own] = 0
    out[dt < 30] = 0
    if len(woods):  # where there is forest there is no grass, meadow or outcrop drawn under it
        under = rasterize(((g, 1) for g in woods), out_shape=(h, w), transform=tr, fill=0, dtype="uint8")
        out[under > 0] = 0
    ang[out == 0] = 255
    return out, ang


# --- field layout -------------------------------------------------------------------------------
def split_rect(w: float, h: float, size_at, rng, c, x0=0.0, y0=0.0, depth=0, s=None) -> list:
    """Guillotine-split a w x h rectangle (in the block's own frame) into fields whose
    sides are about size_at(cx, cy) metres, each sub-area with its own jittered size,
    always cutting the longer side so fields stay squarish."""
    f = c["fields"]
    if s is None or rng.random() < 0.35:  # re-roll the local size now and then: mixed sizes
        s = size_at(x0 + w / 2, y0 + h / 2) * float(np.exp(f["size_spread"] * rng.standard_normal()))
    small_enough = w < 1.5 * s and h < 1.5 * s
    squarish = max(w, h) / max(min(w, h), 1) <= f["max_aspect"]
    if depth > 16 or (small_enough and squarish) or (squarish and depth > 2 and rng.random() < f["big_share"]):
        return [(x0, y0, w, h)]
    lo, hi = f["split_ratio"]
    r = rng.uniform(lo, hi)
    if w >= h:
        a = w * r
        return (split_rect(a, h, size_at, rng, c, x0, y0, depth + 1, s)
                + split_rect(w - a, h, size_at, rng, c, x0 + a, y0, depth + 1, s))
    a = h * r
    return (split_rect(w, a, size_at, rng, c, x0, y0, depth + 1, s)
            + split_rect(w, h - a, size_at, rng, c, x0, y0 + a, depth + 1, s))


def boundary_score(noise: Noise, x, y, c) -> np.ndarray:
    """Large-scale noise for hedge vs wall (higher = wall), before height and stoniness."""
    s = c["boundaries"]["scale_m"]
    return noise.fbm(np.asarray(x) / s + 41.0, np.asarray(y) / s - 17.0, 3)


def warp_geom(geom, noise: Noise, c: dict):
    import shapely

    f = c["fields"]
    s, a = f["warp_scale_m"], f["warp_m"]
    g = shapely.segmentize(geom, s / 5)

    def move(xy):
        x, y = xy[:, 0], xy[:, 1]
        return np.column_stack([x + 2 * a * noise.fbm(x / s + 7.0, y / s - 3.0, 2),
                                y + 2 * a * noise.fbm(x / s - 19.0, y / s + 23.0, 2)])

    return shapely.transform(g, move)


def rect(cx, cy, w, h, angle):
    from shapely.geometry import Polygon

    ca, sa = math.cos(angle), math.sin(angle)
    pts = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    return Polygon([(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in pts])


def pick_states(areas: np.ndarray, shares: dict, rng) -> list:
    """A state per field, random but steered so the totals land on the target shares by area."""
    names = list(shares)
    target = np.array([shares[n] for n in names], float)
    target /= target.sum()
    got = np.zeros(len(names))
    out = [""] * len(areas)
    for k in rng.permutation(len(areas)):
        need = np.clip(target * (got.sum() + areas[k]) - got, 0, None) + 1e-9
        p = 0.5 * target + 0.5 * need / need.sum()
        j = int(rng.choice(len(names), p=p / p.sum()))
        out[k] = names[j]
        got[j] += areas[k]
    return out

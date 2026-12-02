"""Forests and woodlands at 5 m: where they grow, what kind of trees, and their names.

Rules (agreed with the user, 1 Dec 2026):
  - Forest districts (terrain "forest") are 60-75 % wooded, as a few large masses with
    glades and ragged edges; every district gets at least 2 large forests.
  - Near the desert, forest districts thin out to sparse pockets (within about 4 km).
  - A large forest grows close to each woodland city (outside its buffer).
  - Other districts get 1 sizeable forest and 3 small woodlands each: broadleaf (oak,
    ash) in pasture and fields, pine only in the mountains, no trees in the hills or the
    desert. Pasture stays under 5 % trees (it's for the sheep).
  - Kept clear, with buffers: rivers and streams (wider for bigger rivers), lakes,
    bridges and other crossings, the coast, cities (+250 m), and a clearing round each
    settlement (+80 m) for its future buildings.
  - Settlements are enclosed: forest is more likely in a ring 120-650 m out.
  - Roads and paths run through the forest; king's and major roads cut a narrow ride.
  - Broadleaf (dark leaf green) on gentle ground, darker conifers on steeper and higher
    ground, in stands, so some woods read as pinewoods.

Everything here is resolution-independent: smooth 50 m fields (thresholds, weights,
the settlement ring) are sampled, noise is evaluated in world metres, and vector
buffers are rasterised per block with a margin wider than any of them. So the 5 m
blocks join without seams, and the 50 m pre-pass (thresholds, forest identities for
naming) agrees with them.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import distance_transform_edt

from .detail import Coarse, _burn_lines, _burn_polys, shore_field
from .noise import Noise

DEFAULTS = {
    "cover": 0.68,  # target share of each forest district that is wooded
    "cover_range": [0.60, 0.75],  # allowed, so each district can get >= min_large forests
    "desert": {"fade_m": 4000, "thin": 0.45, "pockets": 0.25, "pocket_scale_m": 300},
    "city_forest": {"factions": ["forest"], "start_m": 300, "end_m": 4000, "boost": 0.4},
    "other": {  # districts that aren't forest
        "sizeable_share": 0.025,  # the one sizeable forest, as a share of the district
        "small_count": 3,
        "small_share": 0.0015,  # each small woodland
        "max_share": 0.05,  # never more than this (pasture is for sheep)
        "species": {"pasture": "broadleaf", "fields": "broadleaf", "mountains": "conifer"},
        "edge_noise": 0.18,
        "min_gap_m": 2500,  # between woods in the same district
        "settlement_gap_m": 600,
        "border_gap_m": 300,
    },
    "min_large_km2": 3.0,
    "min_large": 2,  # large forests per forest district, at least
    "scale_m": 2000,  # size of the big forest masses
    "mid_scale_m": 650,  # bays and promontories of the edge, larger glades
    "edge_scale_m": 140,  # ragged edge, small glades
    "split_m": 200,  # forests joined only by necks narrower than about twice this are named separately
    "edge_m": 150,  # converts forest noise to metres, so it can be combined with buffers
    "ring": {"start_m": 120, "end_m": 650, "boost": 0.35},  # forest closing in round settlements
    "buffers": {
        "river_m": [8, 12, 20, 30],  # by Strahler order 1..4+
        "lake_m": 30,
        "crossing_m": 50,
        "coast_m": 40,
        "city_m": 250,
        "settlement_m": 80,  # the clearing for a settlement's buildings, beyond its footprint
        "ride_m": {"kings_road": 6, "major_road": 5},  # half-width of the cut along main roads
    },
    "treeline_m": 1500,
    "no_trees": ["desert", "hills"],
    # Conifers on steeper and higher ground (this island's woods are gentle: median slope
    # about 3 %), in stands, and about a third of named forests are pinewoods.
    "conifer": {"slope": 0.06, "slope_range": 0.08, "elev_m": 260, "elev_range_m": 200,
                "stands": 0.45, "stand_scale_m": 1800, "pinewood_share": 0.3, "pinewood_bias": 0.5,
                "broadleaf_bias": -0.1},
    "seed_offset": 11,
    "names": {
        "great_broadleaf": [
            "Whisperwood", "The Elder Oaks", "Greenheart", "Hartswood", "The Hanging Woods",
            "Oakhollow Deep", "Fernmantle", "Bramblemoot", "The Elderwick", "Acornreach",
            "Thistlewold", "Owl's Parliament", "The Lantern Grove", "Mossgloom", "The Thorn Maze",
            "Briarholt", "Hollinwood", "Ashgrove", "Wildmere Wood", "Old Ravelwood",
        ],
        "great_conifer": [
            "Blackpine Hold", "The Needlewood", "Greyfir Stand", "Darkspire Forest", "The Resin Wood",
            "Larchmoor", "Ironbark Pines", "Shadowfir", "Pinecrown", "The Spruce Deep",
        ],
        "roots": [
            "Ash", "Bram", "Hazel", "Rook", "Fox", "Hollin", "Wren", "Thorn", "Alder", "Moss",
            "Fern", "Badger", "Elder", "Holly", "Sloe", "Yew", "Birch", "Willow", "Hart", "Owl",
            "Crow", "Briar", "Hob", "Lark", "Oaken", "Bracken", "Wolf", "Doe", "Sorrel", "Heron",
        ],
        "small_broadleaf": ["Copse", "Spinney", "Wood", "Holt", "Grove", "Shaw", "Hanger"],
        "small_conifer": ["Pines", "Firs", "Stand"],
        "prefixes": ["Little", "Old", "Upper", "Lower", "Far", "Long", "High", "Nether"],
    },
}

TYPE_NONE, TYPE_BROADLEAF, TYPE_CONIFER = 0, 1, 2


@dataclass
class ForestFields:
    """50 m fields from the pre-pass (same grid as Coarse)."""

    threshold: np.ndarray  # forest-district threshold, spread smoothly across borders
    sites: np.ndarray  # (n, 3) x, y, radius (metres) of the woods placed in other districts
    desert_near: np.ndarray  # 1 at the desert edge -> 0 at desert.fade_m away
    ring: np.ndarray  # 0..boost: extra forest likelihood in the ring round settlements
    labels: np.ndarray  # int32 forest id per 50 m pixel (0 = none), from the pre-pass
    district: np.ndarray  # int16 region index per 50 m pixel (-1 = none)
    bias: np.ndarray  # conifer bias per 50 m pixel: pinewoods +, broadleaf woods -
    near: np.ndarray  # forest id of the nearest forest within 200 m (for tracing each forest)


@dataclass
class ForestVectors:
    rivers: list  # (LineString, order)
    lakes: list  # Polygon
    crossings: list  # Point
    cities: list  # Polygon (footprints)
    settlements: list  # Polygon (footprints)
    rides: list  # (LineString, class)


def forest_noise(noise: Noise, X, Y, c) -> np.ndarray:
    """Forest likelihood in forest districts (noise units, roughly -0.5..0.5)."""
    s, m, e = c["scale_m"], c["mid_scale_m"], c["edge_scale_m"]
    f = noise.fbm(X / s + 13.0, Y / s - 7.0, 3)
    f += 0.35 * noise.fbm(X / m - 31.0, Y / m + 5.0, 3)
    f += 0.07 * noise.fbm(X / e + 3.0, Y / e + 17.0, 3)
    return f


def desert_thinning(noise: Noise, X, Y, near, c) -> np.ndarray:
    """Close to the desert the forest breaks up into sparse pockets."""
    d = c["desert"]
    ps = d["pocket_scale_m"]
    return near * (-d["thin"] + d["pockets"] * noise.fbm(X / ps - 13.0, Y / ps + 29.0, 2))


def blob_field(noise: Noise, X, Y, sites: np.ndarray, c) -> np.ndarray:
    """The woods placed in other districts: organic blobs around their sites (noise units,
    > 0 inside, about the site's radius across)."""
    out = np.full(np.shape(X), -1.0, np.float32)
    if len(sites) == 0:
        return out
    e = c["other"]["edge_noise"]
    xmin, xmax, ymin, ymax = np.min(X), np.max(X), np.min(Y), np.max(Y)
    for sx, sy, r in sites:
        reach = 1.6 * r
        if sx + reach < xmin or sx - reach > xmax or sy + reach < ymin or sy - reach > ymax:
            continue
        d = np.hypot(X - sx, Y - sy)
        near = d < reach
        if not near.any():
            continue
        k = 0.5 * r
        v = 0.5 * (1 - d[near] / r) + e * noise.fbm(X[near] / k + sx * 1e-3, Y[near] / k - sy * 1e-3, 3)
        out[near] = np.maximum(out[near], v)
    return out


def conifer_score(noise: Noise, X, Y, slope, elev, bias, c) -> np.ndarray:
    k = c["conifer"]
    s = np.clip((slope - k["slope"]) / k["slope_range"] + 0.5, 0, 1)
    e = np.clip((elev - k["elev_m"]) / k["elev_range_m"] + 0.5, 0, 1)
    st = k["stand_scale_m"]
    stands = noise.fbm(X / st - 57.0, Y / st + 43.0, 2)
    return 0.55 * s + 0.35 * e + k["stands"] * stands + bias


def forest_block(coarse: Coarse, ff: ForestFields, vec: ForestVectors, dcfg: dict, c: dict,
                 x0: float, y0: float, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    """Signed forest field (metres, > 0 is forest) and tree type for a w x h block whose
    north-west corner is (x0, y0). Callers add a margin and crop it off."""
    res = dcfg["resolution_m"]
    noise = Noise(dcfg["seed"] + c["seed_offset"])
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    elev = coarse.sample(coarse.dem, xs, ys, order=3)
    gy, gx = np.gradient(elev, res)
    slope = np.hypot(gx, gy)

    wf = coarse.sample(coarse.weights["forest"], xs, ys)
    t_forest = coarse.sample(ff.threshold, xs, ys)
    ring = coarse.sample(ff.ring, xs, ys)
    near_desert = coarse.sample(ff.desert_near, xs, ys)
    f_forest = forest_noise(noise, X, Y, c) + ring - t_forest + desert_thinning(noise, X, Y, near_desert, c)
    f_other = blob_field(noise, X, Y, ff.sites, c)
    g = (wf * f_forest + (1 - wf) * f_other) * c["edge_m"]

    b = c["buffers"]
    # Not in the sea or on the beach: the same shoreline as the 5 m map and the 1 m coast.
    shore = shore_field(coarse, dcfg, X, Y, xs, ys, elev, Noise(dcfg["seed"] + dcfg["seed_offset"]))
    g = np.minimum(g, shore - b["coast_m"])
    # Not above the treeline, which wanders a little.
    tl = c["treeline_m"] + 60 * noise.fbm(X / 900 + 1.0, Y / 900 - 1.0, 2)
    g = np.minimum(g, (tl - elev) * 3)
    # Not in the desert.
    for t in c["no_trees"]:
        if t in coarse.weights:
            g = np.minimum(g, (0.5 - coarse.sample(coarse.weights[t], xs, ys)) * 1000)

    def dist(mask):
        return distance_transform_edt(~mask) * res if mask.any() else None

    if vec.rivers:
        order = _burn_lines(vec.rivers, x0, y0, res, w, h)
        if order.any():
            d, (ir, ic) = distance_transform_edt(order == 0, return_indices=True)
            o = np.clip(order[ir, ic], 1, len(b["river_m"])).astype(np.int64) - 1
            g = np.minimum(g, d * res - np.asarray(b["river_m"], np.float32)[o])
    for polys, buf in ((vec.lakes, b["lake_m"]), (vec.cities, b["city_m"]), (vec.settlements, b["settlement_m"])):
        d = dist(_burn_polys(polys, x0, y0, res, w, h)) if polys else None
        if d is not None:
            g = np.minimum(g, d - buf)
    if vec.crossings:
        pts = _burn_polys([p.buffer(res) for p in vec.crossings], x0, y0, res, w, h)
        d = dist(pts)
        if d is not None:
            g = np.minimum(g, d - b["crossing_m"])
    if vec.rides:
        widths = b["ride_m"]
        burned = _burn_lines([(gm, widths.get(k, 0)) for gm, k in vec.rides if widths.get(k)], x0, y0, res, w, h)
        if burned.any():
            d, (ir, ic) = distance_transform_edt(burned == 0, return_indices=True)
            g = np.minimum(g, d * res - burned[ir, ic])

    # Each forest's own leaning (pinewood or broadleaf), from the pre-pass, sampled smoothly
    # so stands don't end in 50 m steps.
    bias = coarse.sample(ff.bias, xs, ys)
    mixed = np.where(conifer_score(noise, X, Y, slope, elev, bias, c) > 0.5, TYPE_CONIFER, TYPE_BROADLEAF)
    # Outside forest districts each terrain has one kind: pine in the mountains, broadleaf
    # (oak, ash) in pasture and fields.
    pine = np.zeros(X.shape, np.float32)
    for t, sp in c["other"]["species"].items():
        if sp == "conifer" and t in coarse.weights:
            pine += coarse.sample(coarse.weights[t], xs, ys)
    single = np.where(pine > 0.5, TYPE_CONIFER, TYPE_BROADLEAF)
    kind = np.where(wf >= 0.5, mixed, single)
    kind = np.where(g > 0, kind, TYPE_NONE).astype(np.uint8)
    return g.astype(np.float32), kind


# --- naming --------------------------------------------------------------------------------
def name_forests(forests: list[dict], c: dict, seed: int) -> None:
    """Give every forest a name: the largest get the grand names (pinewood names where
    conifers dominate), the rest a root + 'Copse', 'Spinney', 'Wood', 'Pines' ...
    `forests` items need 'area_km2' and 'conifer_pct'; 'name' and 'kind' are filled in."""
    n = c["names"]
    rng = random.Random(seed)
    great_b, great_c = list(n["great_broadleaf"]), list(n["great_conifer"])
    rng.shuffle(great_b)
    rng.shuffle(great_c)
    used = set()
    roots = list(n["roots"])
    rng.shuffle(roots)
    root_i = 0
    for f in sorted(forests, key=lambda f: -f["area_km2"]):
        conifer = f["conifer_pct"] >= 50
        big = f["area_km2"] >= c["min_large_km2"]
        pool = great_c if conifer else great_b
        if big and pool:
            f["name"], f["kind"] = pool.pop(0), "forest"
        else:
            cand = None
            for attempt in range(len(roots) * 12):
                root = roots[root_i % len(roots)]
                root_i += 1
                suffix = rng.choice(n["small_conifer"] if conifer else n["small_broadleaf"])
                cand = f"{root}{suffix.lower()}" if suffix in ("Holt", "Shaw") else f"{root} {suffix}"
                if attempt >= len(roots) * 2:  # plain names used up: Little, Old, Upper ...
                    cand = f"{rng.choice(n['prefixes'])} {cand}"
                if cand not in used:
                    break
            f["name"] = cand
            f["kind"] = "wood" if f["area_km2"] >= 0.5 else "copse"
        used.add(f["name"])

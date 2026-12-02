"""Fine terrain detail for the 5 m height map.

The 50 m world (dem.tif) already holds every big decision: coastline, ridges, carved
valleys, lakes and levelled town sites. This module adds what 50 m can't show, one
block at a time, without moving any of those decisions:

    5 m height = smooth (bicubic) 50 m height
               + landform detail for the terrain underneath, faded across borders
                   mountains  crags and scree        hills   knolls
                   forest     hummocky ground        pasture smooth rolling swells
                   fields     terraces on slopes     desert  wind-aligned dunes + ripples
               + coast: a fractal shoreline (coves, rocky points and islets on rocky
                 coasts, smooth bays and spits on sandy ones), cliffs under high
                 ground, flat beaches under low ground, reefs and sand ripples
               + river channels cut by Strahler order
               detail calmed in valley floors, lakes, towns and along roads.

Every input is either sampled from world-wide 50 m fields (smooth, so any block gives
the same answer) or rasterised from vectors with a margin wider than any effect,
so blocks join without seams.

The shoreline is one continuous field (`shore_field`, metres from the shore, + on
land) that gives the same answer at any resolution: the 5 m height map uses it to
decide land and sea, and build_coast_hd.py traces it at 1 m for the coastline layer,
so the two agree. Around ports and towns on the shore it is held at the 50 m
coastline, so harbours stay where the rest of the world expects them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import distance_transform_edt, map_coordinates, spline_filter

from .noise import Noise

TERRAINS = ("mountains", "hills", "forest", "pasture", "fields", "desert")

DEFAULTS = {
    "resolution_m": 5.0,
    "coastal_strip_m": 2000,  # sea detail this far offshore; open sea beyond stays at 50 m
    "block_px": 2048,  # block side in 5 m pixels (10 km)
    "margin_px": 64,  # overlap around each block (320 m), wider than any vector effect
    "workers": 0,  # 0 = one per CPU core
    "seed_offset": 5,
    "micro_m": 0.8,  # small undulation everywhere on land
    "mountains": {"crag_m": 35, "crag_scale_m": 520, "scree_m": 0.7},
    "hills": {"knoll_m": 7, "knoll_scale_m": 450, "rough_m": 1.5},
    "forest": {"hummock_m": 4, "hummock_scale_m": 350, "rough_m": 1.0},
    "pasture": {"swell_m": 6, "swell_scale_m": 650},  # rolling fells
    "fields": {"swell_m": 1.2, "terrace_step_m": 2.5, "terrace_min_slope": 0.03, "terrace_max_slope": 0.3},
    "desert": {"dune_m": 10, "dune_wavelength_m": 380, "ripple_m": 0.08, "ripple_wavelength_m": 30,
               "wind_from_deg": 290},
    "coast": {"cliff_m": 8, "cliff_width_m": 20, "cliff_back_m": 400, "beach_width_m": 120, "reef_m": 2.0, "sand_ripple_m": 0.4},
    # The shoreline itself: noise strengths in metres (the shore typically moves about a
    # fifth of each, at most about two thirds) away from the 50 m coast. How rocky a
    # stretch is comes from the land behind it, varied along the coast so rocky headlands
    # and sandy bays alternate.
    "shore": {"rock_m": 110, "rock_scale_m": 150, "rock_octaves": 4, "rock_gain": 0.55,
              "rough_m": 14, "rough_scale_m": 14, "rough_octaves": 4, "rough_gain": 0.75,
              "sand_m": 20, "sand_scale_m": 600,
              "calm_m": 300, "variety": 0.6, "variety_scale_m": 5000,
              "rockiness": {"mountains": 1.0, "hills": 0.8, "forest": 0.45, "desert": 0.35, "pasture": 0.2,
                            "fields": 0.1}},
    "rivers": {"depth_m": [1.2, 1.8, 2.6, 3.5], "half_width_m": [3, 6, 10, 15], "floor_m": 60},
    "towns": {"keep": 0.1, "fade_m": 100},
    "roads": {"half_width_m": {"kings_road": 6, "major_road": 4, "minor_road": 3}, "fade_m": 30, "keep": 0.15},
    "lakes": {"fade_m": 40},
}


def merge(defaults: dict, override: dict | None) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in defaults.items()}
    for k, v in (override or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


@dataclass
class Coarse:
    """World-wide 50 m fields shared by every block."""

    dem: np.ndarray  # final 50 m heights (after erosion and levelling)
    x0: float
    y0: float
    res: float
    weights: dict[str, np.ndarray]  # per terrain, 0..1, softly blended across borders
    coast_dist: np.ndarray  # metres to the shore, + inland, - offshore
    upland: np.ndarray  # highest ground within ~250 m, for cliffs
    shore_sd: np.ndarray  # smooth signed distance to the 50 m shore (m, + on land), free of pixel steps
    calm: np.ndarray  # 0 at ports and shore towns -> 1 away from them: where the shore may wander

    def sample(self, arr: np.ndarray, xs: np.ndarray, ys: np.ndarray, order: int = 1) -> np.ndarray:
        """Sample a 50 m field at 3857 pixel centres (xs columns, ys rows)."""
        cc = (xs - self.x0) / self.res - 0.5
        rr = (self.y0 - ys) / self.res - 0.5
        C, R = np.meshgrid(cc, rr)
        if order == 3 and arr is self.dem:
            # Cubic spline coefficients for the whole map, worked out once (not per block).
            if getattr(self, "_spline", None) is None:
                self._spline = spline_filter(self.dem.astype(np.float64), order=3, mode="nearest")
            return map_coordinates(self._spline, [R, C], order=3, mode="nearest", prefilter=False).astype(np.float32)
        return map_coordinates(arr, [R, C], order=order, mode="nearest").astype(np.float32)


@dataclass
class Vectors:
    """Vector features in 3857 metres, already split by kind."""

    rivers: list = field(default_factory=list)  # (LineString, order)
    lakes: list = field(default_factory=list)  # Polygon
    towns: list = field(default_factory=list)  # Polygon (footprints)
    roads: list = field(default_factory=list)  # (LineString, class)


def rockiness(coarse: Coarse, cfg: dict, xs, ys, X, Y, noise: Noise) -> np.ndarray:
    """0 (sandy) .. 1 (rocky) for every pixel, from the terrain behind the shore plus a
    slow wander along the coast. Smooth and resolution-independent."""
    c = cfg["shore"]
    r = np.zeros(X.shape, np.float32)
    for t, k in c["rockiness"].items():
        if t in coarse.weights:
            r += k * coarse.sample(coarse.weights[t], xs, ys)
    vs = c["variety_scale_m"]
    r += c["variety"] * noise.fbm(X / vs - 3.0, Y / vs + 5.0, 2)
    return np.clip(r, 0, 1)


def shore_field(coarse: Coarse, cfg: dict, X: np.ndarray, Y: np.ndarray, xs: np.ndarray, ys: np.ndarray,
                base: np.ndarray, noise: Noise) -> np.ndarray:
    """Metres from the shoreline (+ on land, - at sea), clipped to +-300 m.

    The 50 m shore, as a smooth signed distance (from a softened land mask, so the
    50 m pixel steps don't show), pushed in and out by fractal noise: big and rough where the coast is rocky (coves, points,
    stacks and islets down to a metre or two), small and smooth where it's sandy.
    Only sampled fields and world-coordinate noise go in, so any resolution and any
    block gives the same shoreline.
    """
    c = cfg["shore"]
    sd = np.clip(coarse.sample(coarse.shore_sd, xs, ys, order=3), -300, 300)
    near = np.abs(sd) < 0.7 * (c["rock_m"] + c["rough_m"]) + 20
    if not near.any():
        return sd
    calm = coarse.sample(coarse.calm, xs, ys)[near]
    rocky = rockiness(coarse, cfg, xs, ys, X, Y, noise)[near]
    Xn, Yn = X[near], Y[near]
    rs, ss = c["rock_scale_m"], c["sand_scale_m"]
    # Rocky: coves and points (tens of metres) plus a rough edge down to about a metre.
    rock = c["rock_m"] * noise.fbm(Xn / rs + 211.0, Yn / rs - 137.0, c["rock_octaves"], gain=c["rock_gain"])
    gs = c["rough_scale_m"]
    rock += c["rough_m"] * noise.fbm(Xn / gs - 51.0, Yn / gs + 83.0, c["rough_octaves"], gain=c["rough_gain"])
    # Sandy: long, smooth bays and spits.
    sand = c["sand_m"] * noise.fbm(Xn / ss - 71.0, Yn / ss + 19.0, 2)
    out = sd.copy()
    out[near] = sd[near] + calm * (rocky * rock + (1 - rocky) * sand)
    return out


def build_block(coarse: Coarse, vec: Vectors, cfg: dict, x0: float, y0: float, w: int, h: int) -> np.ndarray:
    """5 m heights for a w x h block whose north-west corner is (x0, y0) in 3857 metres.

    Callers pass the block plus its margin and crop the margin off afterwards.
    """
    res = cfg["resolution_m"]
    noise = Noise(cfg.get("seed", 42) + cfg["seed_offset"])
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 - (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)

    base = coarse.sample(coarse.dem, xs, ys, order=3)
    shore = shore_field(coarse, cfg, X, Y, xs, ys, base, noise)
    land = shore > 0
    gy, gx = np.gradient(base, res)
    slope = np.hypot(gx, gy)

    wts = {t: coarse.sample(a, xs, ys) for t, a in coarse.weights.items()}
    detail = np.zeros_like(base)

    def where(weight, thresh=0.02):
        return land & (weight > thresh)

    # --- landforms ------------------------------------------------------------------
    m = land
    detail[m] += cfg["micro_m"] * noise.fbm(X[m] / 120 + 7.7, Y[m] / 120 - 3.1, 3)

    c = cfg["mountains"]
    m = where(wts["mountains"])
    if m.any():
        s = c["crag_scale_m"]
        crag = noise.soft_ridged(X[m] / s + 101.0, Y[m] / s - 57.0, 2, gain=0.35) - 0.45
        steep = np.clip(slope[m] / 0.35, 0.3, 1.0)  # crags on steep ground, gentler on cols
        scree = noise.fbm(X[m] / 60 + 13.0, Y[m] / 60 + 29.0, 2)
        detail[m] += wts["mountains"][m] * (c["crag_m"] * crag * steep + c["scree_m"] * scree)

    c = cfg["hills"]
    m = where(wts["hills"])
    if m.any():
        s = c["knoll_scale_m"]
        knolls = noise.fbm(X[m] / s - 211.0, Y[m] / s + 17.0, 4)
        rough = noise.fbm(X[m] / 90 + 3.3, Y[m] / 90 + 8.8, 2)
        detail[m] += wts["hills"][m] * (c["knoll_m"] * knolls + c["rough_m"] * rough)

    c = cfg["forest"]
    m = where(wts["forest"])
    if m.any():
        s = c["hummock_scale_m"]
        hummocks = noise.fbm(X[m] / s + 61.0, Y[m] / s + 44.0, 4)
        rough = noise.fbm(X[m] / 70 - 5.5, Y[m] / 70 + 2.2, 2)
        detail[m] += wts["forest"][m] * (c["hummock_m"] * hummocks + c["rough_m"] * rough)

    c = cfg["pasture"]
    m = where(wts["pasture"])
    if m.any():
        s = c["swell_scale_m"]
        detail[m] += wts["pasture"][m] * c["swell_m"] * noise.fbm(X[m] / s - 77.0, Y[m] / s - 91.0, 3)

    c = cfg["fields"]
    m = where(wts["fields"])
    if m.any():
        detail[m] += wts["fields"][m] * c["swell_m"] * noise.fbm(X[m] / 500 + 19.0, Y[m] / 500 + 71.0, 2)

    c = cfg["desert"]
    m = where(wts["desert"])
    if m.any():
        detail[m] += wts["desert"][m] * _dunes(noise, X[m], Y[m], c)

    # --- calm zones: valley floors, lakes, towns, roads ------------------------------------
    keep = np.ones_like(base)
    cut = np.zeros_like(base)
    lake_mask = _burn_polys(vec.lakes, x0, y0, res, w, h)
    if lake_mask.any():
        d = distance_transform_edt(~lake_mask) * res
        keep = np.minimum(keep, np.clip(d / cfg["lakes"]["fade_m"], 0, 1))

    c = cfg["rivers"]
    if vec.rivers:
        order = _burn_lines(vec.rivers, x0, y0, res, w, h)
        if order.any():
            d, (ir, ic) = distance_transform_edt(order == 0, return_indices=True)
            d = d * res
            o = np.clip(order[ir, ic], 1, len(c["depth_m"])).astype(np.int64) - 1
            half = np.asarray(c["half_width_m"], np.float32)[o]
            depth = np.asarray(c["depth_m"], np.float32)[o]
            inside = (d < half) & land & ~lake_mask
            cut[inside] = depth[inside] * (1 - (d[inside] / half[inside]) ** 2)
            floor = half + c["floor_m"] * (o + 1) / len(c["depth_m"])
            keep = np.minimum(keep, np.clip((d - half) / np.maximum(floor - half, 1), 0.15, 1))

    if vec.towns:
        town = _burn_polys(vec.towns, x0, y0, res, w, h)
        if town.any():
            d = distance_transform_edt(~town) * res
            c = cfg["towns"]
            keep = np.minimum(keep, c["keep"] + (1 - c["keep"]) * np.clip(d / c["fade_m"], 0, 1))

    if vec.roads:
        c = cfg["roads"]
        widths = c["half_width_m"]
        burned = _burn_lines([(g, widths.get(k, 3)) for g, k in vec.roads], x0, y0, res, w, h)
        if burned.any():
            d, (ir, ic) = distance_transform_edt(burned == 0, return_indices=True)
            d = d * res - burned[ir, ic]
            keep = np.minimum(keep, c["keep"] + (1 - c["keep"]) * np.clip(d / c["fade_m"], 0, 1))

    h_land = base + detail * keep

    # --- fields: terraces where wheat climbs a slope -----------------------------------
    c = cfg["fields"]
    m = where(wts["fields"])
    if m.any():
        lo, hi = c["terrace_min_slope"], c["terrace_max_slope"]
        sl = slope[m]
        on_slope = _smoothstep(np.clip((sl - lo) / lo, 0, 1)) * (sl < hi)
        tw = wts["fields"][m] * on_slope * keep[m]
        hv = h_land[m]
        h_land[m] = hv + tw * (_terrace(hv, c["terrace_step_m"]) - hv)

    # --- coast ---------------------------------------------------------------------
    c = cfg["coast"]
    rocky_all = rockiness(coarse, cfg, xs, ys, X, Y, noise)
    near = land & (shore < 250)
    if near.any():
        d = np.clip(shore[near], 0, None)
        rocky = rocky_all[near]
        # Bluffs on rocky stretches: the land rises to the top within a few tens of metres,
        # then eases back to the ground behind (this coast is a low plain, so tall cliffs
        # would stand like walls). Their height wanders along the coast.
        Xn, Yn = X[near], Y[near]
        height = c["cliff_m"] * (0.35 + 0.65 * (0.5 + 0.5 * noise.fbm(Xn / 1500 + 8.0, Yn / 1500 - 8.0, 2)))
        cliff = np.clip((rocky - 0.45) / 0.3, 0, 1)
        rise = _smoothstep(np.clip(d / c["cliff_width_m"], 0, 1))
        behind = _smoothstep(np.clip(1 - (d - c["cliff_width_m"]) / c["cliff_back_m"], 0, 1))  # eases back
        top = np.maximum(h_land[near], height * rise * behind + h_land[near] * (1 - behind))
        hv = h_land[near] + cliff * (top - h_land[near])
        # Beaches on sandy stretches: a smooth gentle slope with no bumps.
        beach = np.clip((0.4 - rocky) / 0.3, 0, 1) * (d < c["beach_width_m"])
        hv = hv + beach * (np.minimum(hv, 0.4 + d * 0.02) - hv)
        h_land[near] = hv

    sea = ~land
    h_sea = base.copy()
    shallow = sea & (base > -25)
    if shallow.any():
        rocky = rocky_all[shallow]
        Xs, Ys = X[shallow], Y[shallow]
        reef = c["reef_m"] * noise.fbm(Xs / 80 + 5.0, Ys / 80 - 5.0, 3)
        ripples = c["sand_ripple_m"] * noise.fbm(Xs / 25 - 9.0, Ys / 25 + 4.0, 2)
        fade = np.clip(-shore[shallow] / 15, 0, 1)  # keep the waterline itself where it is
        h_sea[shallow] = base[shallow] + fade * (rocky * reef + (1 - rocky) * ripples)

    # Land and sea follow the shore field exactly; where it has moved the shore, the
    # ground rises (or the sea deepens) gently away from the new waterline.
    out = np.where(land, np.maximum(h_land - cut, 0.3 + 0.02 * np.minimum(shore, 50)),
                   np.minimum(h_sea, -0.3 + 0.02 * np.maximum(shore, -50)))
    return out.astype(np.float32)


def _dunes(noise: Noise, X: np.ndarray, Y: np.ndarray, c: dict) -> np.ndarray:
    """Transverse dunes: crests across the wind, a long gentle windward slope and a steep
    lee face, with wandering crestlines and fine ripples on top."""
    lam = c["dune_wavelength_m"]
    ang = np.radians(c["wind_from_deg"] + 180)  # the direction the wind blows towards
    along = X * np.sin(ang) + Y * np.cos(ang)
    # Crests snake at three scales (a warp, not a changing wavelength: dividing the
    # coordinate by a varying wavelength turns small changes into wild swirls).
    warp = (1.0 * lam * noise.fbm(X / 3200 + 33.0, Y / 3200 - 33.0, 2)
            + 0.5 * lam * noise.fbm(X / 900 - 21.0, Y / 900 + 21.0, 2)
            + 0.1 * lam * noise.fbm(X / 250 + 7.0, Y / 250 - 7.0, 2))
    p = np.mod((along + warp) / lam, 1.0)
    profile = np.where(p < 0.8, p / 0.8, (1 - p) / 0.2)  # long windward slope, steep slip face
    profile = _smoothstep(profile) - 0.5
    # Dunes grow, shrink and break up across the sand sea.
    size = np.clip(0.55 + 0.75 * noise.fbm(X / 2200 - 41.0, Y / 2200 + 63.0, 3), 0.1, 1.0)
    breaks = np.clip(0.5 + 1.0 * noise.fbm(X / 700 + 17.0, Y / 700 - 29.0, 2), 0.1, 1.0)
    rip_warp = 4 * noise.fbm(X / 200, Y / 200, 2)
    ripples = np.sin(2 * np.pi * (along + rip_warp) / c["ripple_wavelength_m"])
    return c["dune_m"] * size * breaks * profile + c["ripple_m"] * ripples


def _terrace(h: np.ndarray, step: float) -> np.ndarray:
    """Flat treads with a short steep riser at the top of each step."""
    t = h / step
    f = t - np.floor(t)
    return step * (np.floor(t) + _smoothstep(np.clip((f - 0.8) / 0.2, 0, 1)))


def _smoothstep(t):
    return t * t * (3 - 2 * t)


def _transform(x0, y0, res):
    from rasterio.transform import from_origin

    return from_origin(x0, y0, res, res)


def _burn_polys(polys, x0, y0, res, w, h) -> np.ndarray:
    if not polys:
        return np.zeros((h, w), bool)
    from rasterio.features import rasterize

    return rasterize(polys, out_shape=(h, w), transform=_transform(x0, y0, res), fill=0, dtype="uint8") > 0


def _burn_lines(lines_with_value, x0, y0, res, w, h) -> np.ndarray:
    """Burn (line, value) pairs; where lines cross, the larger value wins."""
    out = np.zeros((h, w), np.float32)
    if not lines_with_value:
        return out
    from rasterio.features import rasterize

    # Later shapes overwrite earlier ones, so burn the larger values last.
    shapes = [(g, float(v)) for g, v in sorted(lines_with_value, key=lambda gv: gv[1])]
    return rasterize(shapes, out_shape=(h, w), transform=_transform(x0, y0, res), fill=0,
                     dtype="float32", all_touched=True)

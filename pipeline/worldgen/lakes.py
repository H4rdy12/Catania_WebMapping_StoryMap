"""Lakes and rivers at 1 m, like the coastline, with a depth gradient.

Rules (agreed with the user, 3 Dec 2026):
  - Lake shores are traced at 1 m, the same way as the sea coast: the 50 m lake outline
    as a smooth signed distance (no 50 m staircase), pushed in and out by fractal noise.
    Rocky where the land behind is rocky (mountains, hills): small coves, points and a
    rough edge; smooth, gently curving bays elsewhere. Calmer than the sea throughout.
  - The shore is held still at river mouths, ferry landings and docks, and lakeside
    towns, so the rest of the world still meets the water.
  - Lakes are filled with a depth gradient like the sea's, but gentler: a pale shallow
    shelf at the shore, deepening slowly towards the middle, and never as dark as the
    open sea. Bigger lakes are deeper.

  - Rivers are water shapes, not just lines, at close zoom: a gently smoothed course, a
    width that grows with the river's order and catchment and swells and narrows along
    its length, narrowing to a trickle at the source, with slightly rough banks. Across
    the river the same depth shading: shallow at the banks, deepest mid-stream (deeper for
    bigger rivers). Where a river meets a lake or the sea its shape runs on into the
    water, so the channel blends into the lake's depth shading rather than stopping dead.

Only smooth 50 m fields and world-coordinate noise go into the shore, so any block at
any resolution traces the same line (as for the coast).
"""

from __future__ import annotations

import math

import numpy as np

from .detail import Coarse, rockiness
from .noise import Noise

DEFAULTS = {
    # Shore movement (metres): rocky coves and points, a rough edge, smooth bays.
    "rock_m": 45, "rock_scale_m": 90, "rock_octaves": 4, "rock_gain": 0.55,
    "rough_m": 6, "rough_scale_m": 8, "rough_octaves": 3, "rough_gain": 0.7,
    "sand_m": 14, "sand_scale_m": 400,
    "calm_m": 150,  # held still within this of river mouths, landings and lakeside towns
    "seed_offset": 71,
    # Depth: max depth grows with lake size; the shelf deepens slowly (less steep than the sea).
    "depth": {"per_sqrt_km2": 4.0, "min_m": 3.0, "max_m": 30.0, "shelf_m": 450.0},
    # Depth bands drawn as nested fills (metres in from the shore), shallow to deep.
    # Close together near the shore, where the colour changes fastest, so no steps show.
    "bands_m": [0, 3, 7, 12, 18, 26, 36, 50, 68, 90, 120, 160, 210, 280, 370, 480, 620, 800, 1050],
    "rivers": {
        # Half-width by Strahler order 1..4 (matches the channels cut in the 5 m height map),
        # growing a little with catchment within an order.
        "half_width_m": [3, 6, 10, 15],
        "depth_m": [1.2, 1.8, 2.6, 3.5],  # mid-stream depth by order
        "swell": 0.3, "swell_scale_m": 160,  # width swells and narrows by up to this share
        "bank_m": 0.5, "bank_scale_m": 7,  # rough banks
        "source_taper_m": 400,  # narrows to a trickle over this distance at the source
        "smooth_passes": 3,  # Chaikin corner cutting of the 50 m course
        "step_m": 3,  # outline spacing before simplifying to 0.3 m
        "bands": [0.0, 0.2, 0.4, 0.6, 0.8],  # depth bands at these shares of the half-width in
        # Where a river meets a lake or the sea its shape runs on into the water this far, so
        # its channel blends into the lake's own depth shading instead of stopping at the shore.
        "mouth_m": {"lake": 90, "sea": 50},
    },
}


def lake_field(coarse: Coarse, lake_sd: np.ndarray, calm: np.ndarray, dcfg: dict, c: dict,
               X: np.ndarray, Y: np.ndarray, xs: np.ndarray, ys: np.ndarray, noise: Noise) -> np.ndarray:
    """Metres from the lake shore (+ on land, - in the water), clipped to +-300 m."""
    sd = np.clip(coarse.sample(lake_sd, xs, ys, order=3), -300, 300)
    near = np.abs(sd) < 0.7 * (c["rock_m"] + c["rough_m"]) + 20
    if not near.any():
        return sd
    still = coarse.sample(calm, xs, ys)[near]
    rocky = rockiness(coarse, dcfg, xs, ys, X, Y, noise)[near]
    Xn, Yn = X[near], Y[near]
    rs, gs, ss = c["rock_scale_m"], c["rough_scale_m"], c["sand_scale_m"]
    rock = c["rock_m"] * noise.fbm(Xn / rs + 311.0, Yn / rs - 237.0, c["rock_octaves"], gain=c["rock_gain"])
    rock += c["rough_m"] * noise.fbm(Xn / gs - 151.0, Yn / gs + 183.0, c["rough_octaves"], gain=c["rough_gain"])
    sand = c["sand_m"] * noise.fbm(Xn / ss - 171.0, Yn / ss + 119.0, 2)
    out = sd.copy()
    out[near] = sd[near] + still * (rocky * rock + (1 - rocky) * sand)
    return out


def max_depth(area_m2: float, c: dict) -> float:
    d = c["depth"]
    return float(np.clip(d["per_sqrt_km2"] * math.sqrt(area_m2 / 1e6), d["min_m"], d["max_m"]))


def depth_at(dist_in_m: float, deepest: float, c: dict) -> float:
    """Depth (m) at a distance in from the shore: a gentle shelf easing towards the deepest."""
    return deepest * (1 - math.exp(-dist_in_m / c["depth"]["shelf_m"]))


def chaikin(coords: np.ndarray, passes: int) -> np.ndarray:
    """Corner cutting, keeping the end points."""
    for _ in range(passes):
        a, b = coords[:-1], coords[1:]
        q, r = 0.75 * a + 0.25 * b, 0.25 * a + 0.75 * b
        mid = np.empty((2 * len(a), 2))
        mid[0::2], mid[1::2] = q, r
        coords = np.vstack([coords[:1], mid, coords[-1:]])
    return coords


def river_polygon(line, order: int, catchment_km2: float, upstream_end: int, noise: Noise, c: dict,
                  inset: float = 0.0):
    """The river as a water shape: a smoothed course, buffered by a width that varies
    along it (swells, a narrow source, rough banks). inset (0..1) shrinks it towards the
    mid-line for the depth bands. upstream_end is 0 or -1: which end is the source."""
    from shapely.geometry import LineString, Polygon

    rc = c["rivers"]
    o = int(min(max(order, 1), 4)) - 1
    pts = chaikin(np.asarray(line.coords, float), rc["smooth_passes"])
    course = LineString(pts)
    n = max(int(course.length / rc["step_m"]), 2)
    d = np.linspace(0, course.length, n + 1)
    p = np.array([course.interpolate(v).coords[0] for v in d])
    t = np.gradient(p, axis=0)
    t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-9)[:, None]
    nx, ny = -t[:, 1], t[:, 0]
    grow = float(np.clip((max(catchment_km2, 1) / [15, 60, 250, 900][o]) ** 0.15, 0.8, 1.3))
    hw = rc["half_width_m"][o] * grow
    s = rc["swell_scale_m"]
    hw = hw * (1 + rc["swell"] * noise.fbm(p[:, 0] / s + 401.0, p[:, 1] / s - 307.0, 2))
    if order == 1:  # narrow to a trickle at the source
        from_src = d if upstream_end == 0 else course.length - d
        hw *= 0.35 + 0.65 * np.clip(from_src / rc["source_taper_m"], 0, 1)
    b = rc["bank_scale_m"]
    left = hw * (1 - inset) + (1 - inset) * rc["bank_m"] * noise.fbm(p[:, 0] / b + 7.0, p[:, 1] / b - 9.0, 2)
    right = hw * (1 - inset) + (1 - inset) * rc["bank_m"] * noise.fbm(p[:, 0] / b - 13.0, p[:, 1] / b + 3.0, 2)
    lp = p + np.column_stack([nx, ny]) * left[:, None]
    rp = p - np.column_stack([nx, ny]) * right[:, None]
    poly = Polygon(np.vstack([lp, rp[::-1]])).buffer(0)
    return poly.simplify(0.3)


def river_depth(order: int, inset: float, c: dict) -> float:
    """Depth (m) at a share of the half-width in from the bank (0 at the bank)."""
    deepest = c["rivers"]["depth_m"][int(min(max(order, 1), 4)) - 1]
    return deepest * (1 - (1 - inset) ** 2)

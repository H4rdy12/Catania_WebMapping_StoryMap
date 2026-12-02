"""Rivers, lakes and valley erosion, worked out on a coarse copy of the height map.

Steps (standard GIS hydrology):
1. Priority-flood fill from the coast: pits fill up until they can drain to the sea.
   Big, deep fills become lakes; tiny ones are just noise.
2. D8 flow direction (steepest descent on the filled surface) and flow accumulation
   (how much land drains through each cell).
3. Valley carving: every channel cuts a V-shaped valley whose depth and width grow with
   the area draining into it. This erosion is what gives mountains realistic branching
   ridges and valleys, so noise doesn't have to fake them.
4. River lines (with Strahler order) and lake polygons, for the vector layers.

Run on a coarse grid (default 4x the DEM pixel, i.e. 200 m) so it takes seconds; the
carving is interpolated back onto the full-resolution height map.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter, label, map_coordinates
from shapely.geometry import LineString

from .noise import Noise
from .terrain import Terrain

# D8 neighbour offsets (row, col) and their distances in cells.
OFFSETS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
DIST = np.array([2**0.5, 1, 2**0.5, 1, 1, 2**0.5, 1, 2**0.5], dtype=np.float32)


@dataclass
class Hydrology:
    rivers: list[tuple[LineString, dict]] = field(default_factory=list)  # (3857 line, properties)
    lakes: list[tuple[object, dict]] = field(default_factory=list)  # (3857 polygon, properties)
    accumulation_km2: np.ndarray | None = None  # coarse grid, for settlement analysis
    river_mask: np.ndarray | None = None  # coarse cells on a drawn-size river
    lake_mask: np.ndarray | None = None  # coarse lake cells
    coarse_res: float = 0.0
    factor: int = 1


def run_hydrology(terrain: Terrain, cfg: dict) -> Hydrology:
    hcfg = cfg["hydrology"]
    factor = hcfg["coarse_factor"]
    res = terrain.res * factor
    cell_km2 = (res / 1000) ** 2

    # --- coarse grid (block mean) ---------------------------------------------
    e = terrain.elevation
    rows, cols = e.shape[0] // factor, e.shape[1] // factor
    coarse = e[: rows * factor, : cols * factor].reshape(rows, factor, cols, factor).mean(axis=(1, 3))
    land = coarse > 0

    # Water routing uses a slightly roughened copy of the terrain, so streams meander and
    # branch instead of running in straight parallel lines down smooth slopes.
    ys, xs = np.mgrid[0:rows, 0:cols].astype(np.float32) * res
    noise = Noise(cfg["seed"] + 7)
    wobble = hcfg["routing_noise_m"] * (1 + coarse.clip(0) / 500) * noise.fbm(xs / 1500, ys / 1500, 3)
    routing = np.where(land, coarse + wobble, coarse)

    # --- 1. priority-flood fill -------------------------------------------------
    filled, receiver = _priority_flood(routing, land)
    flow_height = filled.copy()  # strictly drops downstream along `receiver`

    # --- rainfall: each terrain makes a different amount of runoff (deserts none) ----
    region = terrain.region[: rows * factor: factor, : cols * factor: factor]
    rain_by_region = np.array([hcfg["rainfall"].get(t, 1.0) for t in terrain.land_terrain] + [0.0], np.float32)
    rain = np.where(land, rain_by_region[region], 0.0).astype(np.float32)  # region -1 -> last entry (0)
    dry = land & (rain <= 0.05)

    # --- 2. flow accumulation (rain-weighted: "effective" catchment) --------------
    # Water can't flow through the desert: whatever drains into it soaks into the sand.
    acc = _accumulate(filled, receiver, land, rain, absorbing=dry)
    acc_km2 = acc * cell_km2

    # --- lakes: deep, sizeable filled depressions ---------------------------------
    depth = np.where(land, filled - routing, 0)
    # Real basins drain out by cutting through their rims, so cap how deep a lake can fill.
    labels0, n0 = label(depth > hcfg["lake_min_depth_m"])
    if n0:
        bottom = np.full(n0 + 1, np.inf, np.float32)
        np.minimum.at(bottom, labels0.ravel(), np.where(labels0 > 0, routing, np.inf).ravel())
        cap = bottom[labels0] + hcfg["lake_max_depth_m"]
        filled = np.where(labels0 > 0, np.minimum(filled, cap), filled)
        depth = np.where(land, filled - routing, 0)
    # No lakes in deserts: hollows there stay dry (no runoff to fill them).
    lake_mask = (depth > hcfg["lake_min_depth_m"]) & ~dry
    labels, n = label(lake_mask)
    lake_level = np.full(coarse.shape, np.nan, np.float32)
    keep = np.zeros(n + 1, bool)
    sizes = np.bincount(labels.ravel(), minlength=n + 1) * cell_km2
    inflow = np.zeros(n + 1, np.float64)  # biggest catchment reaching each hollow
    np.maximum.at(inflow, labels.ravel(), acc_km2.ravel())
    keep[1:] = (sizes[1:] >= hcfg["lake_min_area_km2"]) & (inflow[1:] >= hcfg["lake_min_inflow_km2"])
    lake_mask = keep[labels]
    lake_level[lake_mask] = filled[lake_mask]

    # --- 3. valley carving --------------------------------------------------------
    carve = _carve_valleys(coarse, acc_km2, land & ~lake_mask, hcfg, res)
    _apply_to_terrain(terrain, carve, lake_level, factor)

    # --- 4. vectors -----------------------------------------------------------------
    hyd = Hydrology(accumulation_km2=acc_km2, coarse_res=res, factor=factor, lake_mask=lake_mask,
                    river_mask=land & ~lake_mask & (acc_km2 >= hcfg["river_min_km2"]))
    hyd.rivers = _trace_rivers(acc_km2, flow_height, receiver, land, lake_mask, hcfg, terrain, factor, dry)
    hyd.lakes = _lake_polygons(labels, keep, lake_level, terrain, factor)
    return hyd


def _priority_flood(elev: np.ndarray, land: np.ndarray, eps: float = 1e-3):
    """Fill pits so every land cell drains to the sea. Returns filled heights and,
    for each cell, the flat index of the cell it drains to (-1 for sea)."""
    rows, cols = elev.shape
    filled = elev.astype(np.float64).copy()
    receiver = np.full(elev.size, -1, np.int64)
    done = ~land.copy()
    heap: list[tuple[float, int]] = []

    # Seeds: land cells touching the sea (or the grid edge).
    padded = np.pad(land, 1, constant_values=False)
    touches_sea = np.zeros_like(land)
    for dr, dc in OFFSETS:
        touches_sea |= ~padded[1 + dr: 1 + dr + rows, 1 + dc: 1 + dc + cols]
    seeds = np.argwhere(land & touches_sea)
    for r, c in seeds:
        # Drain to the lowest neighbouring sea cell.
        best, best_h = -1, np.inf
        for dr, dc in OFFSETS:
            rr, cc = r + dr, c + dc
            if 0 <= rr < rows and 0 <= cc < cols and not land[rr, cc] and elev[rr, cc] < best_h:
                best, best_h = rr * cols + cc, elev[rr, cc]
        receiver[r * cols + c] = best
        done[r, c] = True
        heapq.heappush(heap, (filled[r, c], r * cols + c))

    flat_filled = filled.ravel()
    flat_done = done.ravel()
    # A random rise per cell when filling flats: the flood then spreads irregularly, so
    # rivers wander across filled hollows instead of following straight grid lines.
    jitter = np.random.default_rng(len(seeds)).uniform(eps, 20 * eps, elev.size)
    while heap:
        h, idx = heapq.heappop(heap)
        r, c = divmod(idx, cols)
        for dr, dc in OFFSETS:
            rr, cc = r + dr, c + dc
            if 0 <= rr < rows and 0 <= cc < cols:
                n = rr * cols + cc
                if not flat_done[n]:
                    flat_done[n] = True
                    if flat_filled[n] <= h:
                        flat_filled[n] = h + jitter[n]  # raised to drain out of a pit
                    receiver[n] = idx  # drains back the way the flood came in
                    heapq.heappush(heap, (flat_filled[n], n))

    # Prefer steepest descent where the filled surface has a real slope (straighter
    # flow than the flood order), keeping the flood route in filled flats.
    steep = _steepest_descent(filled, land)
    use = (steep >= 0) & land.ravel()
    receiver[use] = steep[use]
    return filled.astype(np.float32), receiver


def _steepest_descent(filled: np.ndarray, land: np.ndarray) -> np.ndarray:
    rows, cols = filled.shape
    padded = np.pad(filled, 1, constant_values=np.inf)
    best_drop = np.zeros(filled.shape, np.float32)
    best = np.full(filled.shape, -1, np.int64)
    rr, cc = np.mgrid[0:rows, 0:cols]
    for k, (dr, dc) in enumerate(OFFSETS):
        nb = padded[1 + dr: 1 + dr + rows, 1 + dc: 1 + dc + cols]
        drop = (filled - nb) / DIST[k]
        better = drop > best_drop + 1e-6
        best_drop = np.where(better, drop, best_drop)
        target = (rr + dr) * cols + (cc + dc)
        best = np.where(better, target, best)
    return best.ravel()


def _accumulate(filled: np.ndarray, receiver: np.ndarray, land: np.ndarray, rain: np.ndarray,
                absorbing: np.ndarray | None = None) -> np.ndarray:
    """Rain-weighted number of cells draining through each cell (including itself).
    Flow into an `absorbing` cell (desert) is lost: rivers end at the desert's edge."""
    acc = np.where(land, rain, 0).astype(np.float64).ravel().copy()
    sink = absorbing.ravel() if absorbing is not None else np.zeros(acc.size, bool)
    order = np.argsort(-filled.ravel(), kind="stable")  # highest first
    order = order[land.ravel()[order]]
    for i in order.tolist():
        j = receiver[i]
        if j >= 0 and not sink[j]:
            acc[j] += acc[i]
    return acc.reshape(filled.shape)


def _carve_valleys(coarse, acc_km2, land, hcfg, res) -> np.ndarray:
    """V-shaped valleys around every channel; deeper and wider for bigger catchments
    and in higher (steeper) ground."""
    channels = land & (acc_km2 >= hcfg["carve_min_km2"])
    if not channels.any():
        return np.zeros_like(coarse)
    relief = np.clip(coarse / 700.0, 0.15, 3.0)  # carve much harder in the mountains
    depth = np.where(channels, hcfg["carve_depth_m"] * np.sqrt(acc_km2) ** 0.6 * relief, 0)
    depth = np.minimum(depth, hcfg["carve_max_m"])
    width = np.where(channels, hcfg["valley_width_m"] * (1 + np.sqrt(acc_km2) * 0.25), 0)
    dist, (ir, ic) = distance_transform_edt(~channels, return_indices=True)
    dist_m = dist * res
    w = width[ir, ic]
    d = depth[ir, ic]
    t = np.clip(1 - dist_m / np.maximum(w, 1), 0, 1)
    carve = (d * t**1.6).astype(np.float32)
    return gaussian_filter(carve, 0.8)  # soften the grid pattern of the coarse channels


def _apply_to_terrain(terrain: Terrain, carve, lake_level, factor) -> None:
    """Interpolate carving and lake surfaces back onto the full-resolution height map."""
    e = terrain.elevation
    rows, cols = e.shape
    ri = (np.arange(rows) + 0.5) / factor - 0.5
    for r0 in range(0, rows, 512):
        rr, cc = np.meshgrid(ri[r0:r0 + 512], (np.arange(cols) + 0.5) / factor - 0.5, indexing="ij")
        cut = map_coordinates(carve, [rr, cc], order=1, mode="nearest")
        block = e[r0:r0 + 512]
        landish = block > 0
        # Keep land above sea level (rivers reach the sea at the coast, not inland).
        block[landish] = np.maximum(block[landish] - cut[landish], np.minimum(block[landish], 0.5))
        lvl = map_coordinates(np.nan_to_num(lake_level, nan=-9999), [rr, cc], order=0, mode="nearest")
        lake = (lvl > -9000) & landish
        block[lake] = np.minimum(block[lake], lvl[lake] - 0.5)  # flat lake surface, just below the rim


def _trace_rivers(acc_km2, filled, receiver, land, lake_mask, hcfg, terrain, factor, dry=None):
    cols = acc_km2.shape[1]
    river = land & (acc_km2 >= hcfg["river_min_km2"]) & ~lake_mask
    flat = river.ravel()
    acc = acc_km2.ravel()
    res = terrain.res * factor
    idx = np.flatnonzero(flat)
    # Walk the network by height (filled surface always drops downstream). Catchment size
    # can't be used: a river crossing a desert gains nothing, so it stays the same.
    height = filled.ravel()

    upstream: dict[int, list[int]] = {}
    for i in idx.tolist():
        j = int(receiver[i])
        if j >= 0 and flat[j]:
            upstream.setdefault(j, []).append(i)

    # Tributary level: 0 = main river, 1 = its tributaries, 2 = theirs... At every
    # confluence the branch with the bigger catchment continues the same level.
    level = np.full(acc.size, -1, np.int16)
    for j in idx[np.argsort(height[idx])].tolist():  # downstream (lowest) first
        level[j] = max(level[j], 0)  # an outlet (sea or lake)
        ups = sorted(upstream.get(j, []), key=lambda u: -acc[u])
        for k, u in enumerate(ups):
            level[u] = level[j] + (0 if k == 0 else 1)
    keep = flat & (level >= 0) & (level <= hcfg["max_tributary_level"])

    # Strahler order (for line width), on the kept network only.
    up_kept = {j: [u for u in us if keep[u]] for j, us in upstream.items() if keep[j]}
    order = np.zeros(acc.size, np.int8)
    kept = np.flatnonzero(keep)
    for i in kept[np.argsort(-height[kept])].tolist():  # upstream (highest) first
        ins = [order[u] for u in up_kept.get(i, [])]
        if not ins:
            order[i] = 1
        else:
            top = max(ins)
            order[i] = top + 1 if ins.count(top) >= 2 else top

    def xy(i):
        r, c = divmod(int(i), cols)
        return terrain.x0 + (c + 0.5) * res, terrain.y0 - (r + 0.5) * res

    noise = Noise(int(hcfg.get("meander_seed", 3)))
    starts = [i for i in kept.tolist() if len(up_kept.get(i, [])) != 1]
    rivers = []
    for k, start in enumerate(starts):
        pts, i = [xy(start)], start
        while True:
            j = int(receiver[i])
            if j < 0 or (dry is not None and dry.ravel()[j]):
                break  # the sea, or the desert's edge, where the river soaks away
            pts.append(xy(j))
            if not keep[j] or len(up_kept.get(j, [])) != 1:
                break  # reached the sea, a lake, a dropped reach or a confluence
            i = j
        if len(pts) < 2:
            continue
        lvl, o = int(level[start]), int(order[i])
        amp = hcfg["meander_m"] * (1 + 0.5 * (o - 1))
        coords = _meander(np.asarray(pts), amp, hcfg["meander_wavelength_m"] * (1 + 0.3 * (o - 1)), noise, k)
        line = LineString(_chaikin(coords, 3)).simplify(res * 0.05)
        props = {"id": f"river_{k}", "order": o, "level": lvl,
                 "catchment_km2": round(float(acc[i]), 1), "kind": "river" if lvl == 0 else "tributary"}
        rivers.append((line, props))
    return rivers


def _meander(pts: np.ndarray, amp: float, wavelength: float, noise: Noise, seed: int) -> np.ndarray:
    """Bend a grid-stepped river line into gentle meanders. The ends stay fixed so
    tributaries still meet their main river exactly."""
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    s = np.concatenate([[0], np.cumsum(seg)])
    length = s[-1]
    if length < wavelength * 0.5:
        return pts
    step = min(wavelength / 8, length / 4)
    t = np.arange(0, length, step)
    t = np.append(t, length)
    p = np.column_stack([np.interp(t, s, pts[:, 0]), np.interp(t, s, pts[:, 1])])
    # Smooth the path first, then offset it sideways by 1D noise along its length.
    if len(p) > 4:
        k = np.ones(5) / 5
        p[2:-2, 0] = np.convolve(p[:, 0], k, "valid")
        p[2:-2, 1] = np.convolve(p[:, 1], k, "valid")
    d = np.gradient(p, axis=0)
    n = np.column_stack([-d[:, 1], d[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
    taper = np.clip(np.minimum(t, length - t) / (wavelength * 0.5), 0, 1)
    off = amp * noise.noise2(t / wavelength, np.full_like(t, seed * 3.7)) * taper
    return p + n * off[:, None]


def _chaikin(pts, iterations):
    """Corner-cutting smoothing so river lines curve instead of zig-zagging."""
    p = np.asarray(pts)
    for _ in range(iterations):
        if len(p) < 3:
            break
        q = 0.75 * p[:-1] + 0.25 * p[1:]
        r = 0.25 * p[:-1] + 0.75 * p[1:]
        p = np.vstack([p[:1], np.column_stack([q, r]).reshape(-1, 2), p[-1:]])
    return p


def _lake_polygons(labels, keep, lake_level, terrain, factor):
    """Smooth lake outlines: contour a softened lake mask instead of tracing pixel edges."""
    import contourpy
    from shapely.geometry import Polygon

    res = terrain.res * factor
    rows, cols = labels.shape
    xs = terrain.x0 + (np.arange(cols) + 0.5) * res
    ys = terrain.y0 - (np.arange(rows) + 0.5) * res
    lakes = []
    k = 0
    for value in np.flatnonzero(keep):
        mask = labels == value
        r, c = np.nonzero(mask)
        r0, r1, c0, c1 = max(r.min() - 3, 0), min(r.max() + 4, rows), max(c.min() - 3, 0), min(c.max() + 4, cols)
        soft = gaussian_filter(mask[r0:r1, c0:c1].astype(np.float32), 0.9)
        gen = contourpy.contour_generator(xs[c0:c1], ys[r0:r1][::-1], soft[::-1],
                                          fill_type=contourpy.FillType.OuterOffset)
        points, offsets = gen.filled(0.45, 2.0)
        level = float(np.nanmean(lake_level[mask]))
        for pts, offs in zip(points, offsets):
            poly = Polygon(pts[offs[0]:offs[1]]).buffer(0).simplify(res * 0.15)
            if poly.is_empty or poly.area < res * res:
                continue
            lakes.append((poly, {"id": f"lake_{k}", "surface_m": round(level, 1),
                                 "area_km2": round(poly.area / 1e6, 2)}))
            k += 1
    return lakes

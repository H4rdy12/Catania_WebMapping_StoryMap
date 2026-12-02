"""Turns the hex board into realistic terrain.

1. Softened regions: each hex centre is jittered and the plane is split into
   Voronoi cells around them, after "domain warping" every pixel with noise so
   the borders wiggle instead of running straight.
2. Height map: each region's terrain sets a base height and relief, blurred so
   neighbours blend; layered noise adds landforms (ridged noise for mountains).
3. Coastline: a blurred land/sea field plus noise decides the shore, which
   gives coves, headlands and the odd offshore islet.

Everything is computed on a grid in Web Mercator metres (EPSG:3857), north-up.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter, map_coordinates
from scipy.spatial import cKDTree
from shapely.geometry import box

from .board import Board
from .hexgrid import Hex, hex_center
from .noise import Noise

CHUNK_ROWS = 256  # process the grid in strips to keep memory low
COARSE = 8  # smooth fields (border warp) are computed at 1/8 resolution, then interpolated


@dataclass
class Terrain:
    elevation: np.ndarray  # float32 metres, shape (rows, cols), row 0 = north
    region: np.ndarray  # int16 index into land_sites, -1 for none
    land_sites: list[Hex]  # region index -> hex
    land_terrain: list[str]  # region index -> terrain type (forest, desert, ...)
    x0: float  # west edge of the grid (3857 metres)
    y0: float  # north edge of the grid
    res: float  # pixel size in metres

    @property
    def shape(self) -> tuple[int, int]:
        return self.elevation.shape

    def xs(self) -> np.ndarray:
        """Pixel-centre x coordinates (1D, west to east)."""
        return self.x0 + (np.arange(self.shape[1]) + 0.5) * self.res

    def ys(self) -> np.ndarray:
        """Pixel-centre y coordinates (1D, north to south)."""
        return self.y0 - (np.arange(self.shape[0]) + 0.5) * self.res

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        rows, cols = self.shape
        return self.x0, self.y0 - rows * self.res, self.x0 + cols * self.res, self.y0


def build_terrain(board: Board, cfg: dict, origin: tuple[float, float]) -> Terrain:
    tcfg = cfg["terrain"]
    size = cfg["hex"]["size_m"]
    res = float(tcfg["resolution_m"])
    rng = random.Random(cfg["seed"] + 1)
    noise = Noise(cfg["seed"])

    # --- sites: jittered hex centres ----------------------------------------
    def site(h: Hex) -> tuple[float, float]:
        x, y = hex_center(h, size)
        j = tcfg["jitter"] * size
        return origin[0] + x + rng.uniform(-j, j), origin[1] + y + rng.uniform(-j, j)

    cells = list(board.cells.values())
    all_xy = np.array([site(c.hex) for c in cells])
    is_land = np.array([c.zone == "land" for c in cells])
    land_cells = [c for c in cells if c.zone == "land"]
    land_xy = all_xy[is_land]

    biomes = tcfg["biomes"]

    def attr(c, key):
        return biomes[c.terrain][key] if c.zone == "land" else 0.0

    site_base = np.array([attr(c, "base") for c in cells], dtype=np.float32)
    site_relief = np.array([attr(c, "relief") for c in cells], dtype=np.float32)
    site_ridged = np.array([attr(c, "ridged") for c in cells], dtype=np.float32)

    all_tree, land_tree = cKDTree(all_xy), cKDTree(land_xy)

    # --- grid extent: the land plus a margin of sea, snapped to the resolution --
    lx = [origin[0] + hex_center(c.hex, size)[0] for c in land_cells]
    ly = [origin[1] + hex_center(c.hex, size)[1] for c in land_cells]
    ext = box(min(lx) - size, min(ly) - size, max(lx) + size, max(ly) + size).buffer(tcfg["margin_m"]).bounds
    x0 = np.floor(ext[0] / res) * res
    y0 = np.ceil(ext[3] / res) * res
    cols = int(np.ceil((ext[2] - x0) / res))
    rows = int(np.ceil((y0 - ext[1]) / res))
    xs = (x0 + (np.arange(cols) + 0.5) * res).astype(np.float64)
    ys = (y0 - (np.arange(rows) + 0.5) * res).astype(np.float64)

    # --- pass 1: warped Voronoi -> region and per-pixel terrain parameters ----
    base = np.empty((rows, cols), np.float32)
    relief = np.empty_like(base)
    ridged_w = np.empty_like(base)
    land = np.empty_like(base)
    region = np.empty((rows, cols), np.int16)
    warp, ws = tcfg["warp_m"], tcfg["warp_scale_m"]

    # The border warp is smooth, so compute it on a coarse grid and interpolate.
    cX, cY = np.meshgrid((xs[::COARSE] - origin[0]) / ws, (ys[::COARSE] - origin[1]) / ws)
    warp_x = warp * noise.fbm(cX, cY, 4)
    warp_y = warp * noise.fbm(cX + 57.1, cY - 23.4, 4)
    col_idx = np.arange(cols) / COARSE

    for r0 in range(0, rows, CHUNK_ROWS):
        X, Y = np.meshgrid(xs, ys[r0:r0 + CHUNK_ROWS])
        ri, ci = np.meshgrid(np.arange(r0, r0 + X.shape[0]) / COARSE, col_idx, indexing="ij")
        wx = X + map_coordinates(warp_x, [ri, ci], order=1, mode="nearest")
        wy = Y + map_coordinates(warp_y, [ri, ci], order=1, mode="nearest")
        pts = np.column_stack([wx.ravel(), wy.ravel()])
        _, nearest = all_tree.query(pts, workers=-1)
        _, nearest_land = land_tree.query(pts, workers=-1)
        sl = slice(r0, r0 + X.shape[0])
        base[sl] = site_base[nearest].reshape(X.shape)
        relief[sl] = site_relief[nearest].reshape(X.shape)
        ridged_w[sl] = site_ridged[nearest].reshape(X.shape)
        land[sl] = is_land[nearest].reshape(X.shape)
        region[sl] = nearest_land.reshape(X.shape)

    # Blend neighbouring regions so heights don't step at borders.
    blend = tcfg["blend_m"] / res
    base = gaussian_filter(base, blend)
    relief = gaussian_filter(relief, blend)
    ridged_w = gaussian_filter(ridged_w, blend)
    # Signed distance to the (warped) land/sea border in metres: + inland, - offshore.
    is_land_px = land > 0.5
    dist = (distance_transform_edt(is_land_px) - distance_transform_edt(~is_land_px)).astype(np.float32) * res
    del land, is_land_px

    # Large, smooth noise added to the land/sea field -> bays and peninsulas.
    # It's smooth, so compute it coarsely and interpolate per strip below.
    bs = tcfg["bay_scale_m"]
    cX, cY = np.meshgrid((xs[::COARSE] - origin[0]) / bs, (ys[::COARSE] - origin[1]) / bs)
    bays = tcfg["bays_m"] * noise.fbm(cX - 311.0, cY + 87.0, 3)

    # --- pass 2: heights ------------------------------------------------------
    elev = np.empty((rows, cols), np.float32)
    cs, ds, rs = tcfg["coast_scale_m"], tcfg["detail_scale_m"], tcfg["ridge_scale_m"]
    for r0 in range(0, rows, CHUNK_ROWS):
        X, Y = np.meshgrid(xs, ys[r0:r0 + CHUNK_ROWS])
        X, Y = X - origin[0], Y - origin[1]
        sl = slice(r0, r0 + X.shape[0])

        # Coast: >0 is land, in metres from the shore. Smooth noise moves whole stretches
        # of coast in or out (bays, peninsulas); finer noise makes coves and islets.
        # Noise is bounded, so it can only change things within a few km of the shore.
        ri, ci = np.meshgrid(np.arange(r0, r0 + X.shape[0]) / COARSE, col_idx, indexing="ij")
        coast = dist[sl] + map_coordinates(bays, [ri, ci], order=1, mode="nearest")
        near = np.abs(coast) < 3 * tcfg["coast_noise_m"]
        coast[near] += tcfg["coast_noise_m"] * noise.fbm(X[near] / cs, Y[near] / cs, 5)
        inland = _smoothstep(np.clip(coast / tcfg["coastal_plain_m"], 0, 1))  # 0 at the shore -> 1 inland

        # Landforms only where there is (or nearly is) land.
        on_land = coast > -res
        h_land = np.zeros_like(coast)
        Xl, Yl = X[on_land], Y[on_land]
        detail = noise.fbm(Xl / ds, Yl / ds, 6)  # rolling landforms
        grain = noise.fbm(Xl / 3000, Yl / 3000, 2)  # gentle small-scale undulation
        rw = ridged_w[sl][on_land]
        rel = relief[sl][on_land]
        ridges = np.zeros_like(rw)
        steep = rw > 0.01
        # Sharp-crested ridgelines (fewer, bigger ones than plain noise would give); rivers
        # then erode valleys between them (hydrology.py).
        ridge_fn = noise.ridged if tcfg.get("ridge_style", "sharp") == "sharp" else noise.soft_ridged
        ridges[steep] = ridge_fn(Xl[steep] / rs, Yl[steep] / rs, tcfg["ridge_octaves"], gain=tcfg["ridge_gain"])
        rolling = rel * (0.5 + 0.5 * detail) * (1 - rw)
        massif = tcfg["massif"]  # share of mountain height that is a smooth dome rather than ridges
        knolls = np.zeros_like(rw)  # rounded medium-scale relief; erosion adds the valleys
        knolls[steep] = 0.5 + 0.5 * noise.fbm(Xl[steep] / 7000 + 40.0, Yl[steep] / 7000 - 40.0, 4)
        peaks = rel * rw * (massif * rw + (1 - massif) * (0.5 * ridges + 0.5 * knolls))
        h = (base[sl][on_land] + rolling + peaks) * inland[on_land] ** 0.7 + 4 * grain + 2
        h_land[on_land] = np.maximum(h, 1.0)

        depth = tcfg["sea_depth_m"] * _smoothstep(np.clip(-coast / tcfg["shelf_m"], 0, 1))
        h_sea = np.minimum(-2 - depth, -1.0)

        elev[sl] = np.where(coast > 0, h_land, h_sea)

    region = np.where(elev > 0, region, -1).astype(np.int16)
    return Terrain(elevation=elev, region=region, land_sites=[c.hex for c in land_cells],
                   land_terrain=[c.terrain for c in land_cells], x0=x0, y0=y0, res=res)


def _smoothstep(t: np.ndarray) -> np.ndarray:
    return t * t * (3 - 2 * t)


def write_geotiff(terrain: Terrain, path) -> None:
    """Save the height map as a GeoTIFF you can open in QGIS."""
    import rasterio
    from rasterio.transform import from_origin

    path.parent.mkdir(parents=True, exist_ok=True)
    rows, cols = terrain.shape
    with rasterio.open(
        path, "w", driver="GTiff", height=rows, width=cols, count=1, dtype="float32",
        crs="EPSG:3857", transform=from_origin(terrain.x0, terrain.y0, terrain.res, terrain.res),
        compress="deflate", predictor=3, tiled=True,
    ) as dst:
        dst.write(terrain.elevation, 1)
        dst.update_tags(1, units="metres")

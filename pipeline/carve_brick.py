"""Dig the brick country workings into the 5 m height map (data/terrain/dem5.tif), in place.

Only the ground under each site changes (plus a small margin):
  - quarries: cut back into the hillside as stepped benches (bench_m high, bench_w_m wide)
    down to a flat floor just below the lowest point of the rim, which is the entrance, so
    the uphill side is a tall stepped face and the downhill side opens onto the floor;
  - clay pits: shallow stepped hollows dug below the ground (old flooded pits deeper);
  - spoil heaps: flat-topped mounds beside the quarries.

Safe to run again: the original height of every window it changes is kept in
data/brick/dem5_patches.npz and put back before carving again. If the height map has been
rebuilt since (make dem5), the old patches no longer match and are simply dropped.

Run after build_dem5.py and build_brick.py, before the tiles (the 5 m relief is rendered
from the carved height map).

Usage:
    python pipeline/carve_brick.py
    python pipeline/carve_brick.py --dem5 data/terrain/dem5.tif --sites data/brick/sites.geojson
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import rasterio
import yaml
from rasterio.features import rasterize
from rasterio.windows import Window, from_bounds
from scipy.ndimage import binary_erosion, distance_transform_edt
from shapely.geometry import shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dem5 import to3857
from worldgen.brick import DEFAULTS
from worldgen.detail import merge

ROOT = Path(__file__).resolve().parent.parent
NAMES = {"quarry": "quarries", "clay_pit": "clay pits", "flooded_pit": "flooded pits", "spoil": "spoil heaps"}


def carve(z: np.ndarray, mask: np.ndarray, kind: str, res: float, c: dict, rng) -> np.ndarray:
    """New heights (metres) for one window; z is the original, mask the site."""
    if not mask.any():
        return z
    d_in = distance_transform_edt(mask) * res  # metres in from the site's edge
    rim = mask & ~binary_erosion(mask)
    out = z.copy()
    if kind == "quarry":
        # Floor at the entrance (the rim's low side), but never more than max_face_m below the
        # top of the rim, so the uphill face stays a believable height.
        floor = max(float(np.percentile(z[rim], 5)) - c["floor_below_m"], float(z[rim].max()) - c["max_face_m"])
        steps = c["bench_m"] * np.floor(d_in / c["bench_w_m"] + 1)
        cut = np.maximum(floor, z - steps)
        out[mask] = np.minimum(z, cut)[mask]
    elif kind in ("clay_pit", "flooded_pit"):
        depth = rng.uniform(*c["pit_depth_m"]) + (c["flooded_extra_m"] if kind == "flooded_pit" else 0)
        floor = float(z[rim].min()) - depth
        steps = c["pit_bench_m"] * np.floor(d_in / c["pit_bench_w_m"] + 1)
        cut = np.maximum(floor, z - steps)
        out[mask] = np.minimum(z, cut)[mask]
    elif kind == "spoil":
        r = max(float(d_in.max()), 1.0)
        h = rng.uniform(*c["spoil_m"])
        t = np.clip(d_in / (0.45 * r), 0, 1)
        out[mask] = (z + h * (1 - (1 - t) ** 2))[mask]
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    ap.add_argument("--dem5", type=Path, default=ROOT / "data" / "terrain" / "dem5.tif")
    ap.add_argument("--sites", type=Path, default=ROOT / "data" / "brick" / "sites.geojson")
    ap.add_argument("--patches", type=Path, default=None, help="default: dem5_patches.npz next to --sites")
    args = ap.parse_args()
    started = time.time()
    wc = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    c = merge(DEFAULTS, wc.get("brick"))["carve"]
    patches_path = args.patches or args.sites.parent / "dem5_patches.npz"
    if not args.dem5.exists():
        sys.exit(f"{args.dem5} not found: build the 5 m height map first (make dem5)")
    sites = json.loads(args.sites.read_text())["features"]
    rng = np.random.default_rng(wc["seed"] + 909)

    with rasterio.open(args.dem5, "r+") as dst:
        res = dst.transform.a
        nodata = dst.nodata
        # Put back what the last run changed, if the height map is still the carved one.
        restored = dropped = 0
        if patches_path.exists():
            old = np.load(patches_path, allow_pickle=True)
            # Newest first: windows overlap (a spoil heap beside its quarry), and undoing them
            # in reverse order steps back through exactly the states they were written over.
            for (r0, c0, h, w), orig, done in reversed(list(zip(old["wins"], old["orig"], old["done"]))):
                win = Window(int(c0), int(r0), int(w), int(h))
                cur = dst.read(1, window=win)
                if cur.shape == done.shape and np.array_equal(cur, done):
                    dst.write(orig, 1, window=win)
                    restored += 1
                else:
                    dropped += 1  # rebuilt since: already original
        wins, origs, dones = [], [], []
        counts: dict = {}
        for f in sites:
            kind = f["properties"]["kind"]
            if kind not in ("quarry", "clay_pit", "flooded_pit", "spoil"):
                continue
            g = to3857(shape(f["geometry"]))
            x0, y0, x1, y1 = g.buffer(c["margin_m"]).bounds
            win = from_bounds(x0, y0, x1, y1, dst.transform).round_offsets().round_lengths()
            win = win.intersection(Window(0, 0, dst.width, dst.height))
            if win.width < 3 or win.height < 3:
                continue
            raw = dst.read(1, window=win)
            if nodata is not None and (raw == nodata).all():
                continue
            z = raw.astype(np.float32) / 10.0
            tr = dst.window_transform(win)
            mask = rasterize([(g, 1)], out_shape=raw.shape, transform=tr, fill=0, dtype="uint8") > 0
            new = carve(z, mask, kind, res, c, rng)
            done = np.where((raw == nodata) if nodata is not None else False, raw,
                            np.round(new * 10).astype(np.int16))
            dst.write(done, 1, window=win)
            wins.append((win.row_off, win.col_off, win.height, win.width))
            origs.append(raw)
            dones.append(done)
            counts[kind] = counts.get(kind, 0) + 1
        np.savez_compressed(patches_path, wins=np.array(wins), orig=np.array(origs, dtype=object),
                            done=np.array(dones, dtype=object))
    print(f"restored {restored} windows from the last run ({dropped} already original); carved "
          + ", ".join(f"{n} {NAMES[k]}" for k, n in sorted(counts.items()))
          + f" into {args.dem5.name} in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()

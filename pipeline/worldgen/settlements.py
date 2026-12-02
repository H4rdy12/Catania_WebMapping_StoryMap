"""Find sites for cities and settlements, give each a building programme, and level
the ground under them so the terrain and the towns agree.

1. Suitability (on a 100 m grid), each factor 0-1, multiplied together:
   - flat ground over the whole footprint (a village needs ~500 m, a city ~2.5 km)
   - fresh water nearby (river or lake; the coast helps a little: wells, fishing)
   - not on the river bank itself (floods)
   - not too high (cold, poor soil)
   - farmland within reach (fields and pasture to feed the people)
   - cities also want a sheltered harbour or a big river (trade)
2. Placement:
   - a Catan port becomes a harbour settlement on the coast next to it
   - cities: every faction (terrain type) gets at least one, at the best city site in
     its regions, well spread out. Not every region gets one. The best becomes the
     capital; tiers set walls, gates and the seat of power
   - settlements: in every region, the best sites until it has at least `min_per_region`
     (desert and mountain regions get their least-bad sites: oases, valleys)
3. Programme: what each place must contain (homes, tavern, church, market stalls...),
   from config/settlements.yml. The town-plan generator will build from this later.
4. Levelling: the height map is smoothed under each footprint (a built-up area sits on
   gentler ground than the hills around it), keeping the overall slope and valleys.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import (
    distance_transform_edt,
    gaussian_filter,
    maximum_filter,
    minimum_filter,
    uniform_filter,
)

from .board import Board
from .hydrology import Hydrology
from .names import NameGenerator
from .terrain import Terrain

GRID_FACTOR = 2  # suitability grid = 2 x the height-map pixel (100 m)


@dataclass
class Site:
    id: str
    kind: str  # "city" or "settlement"
    x: float
    y: float
    region: int  # index into terrain.land_sites
    score: float
    name: str = ""
    tier: str = ""  # cities: capital / walled_city / free_town; settlements: village / harbour_village
    radius_m: float = 0.0
    elevation_m: float = 0.0
    water: str = ""  # river / lake / coast / well
    port: str | None = None  # "3:1", "2:1 Wool" ...
    faction: str = ""  # the terrain folk it belongs to: forest, pasture, fields, hills, mountains, desert
    programme: dict = field(default_factory=dict)


def plan_settlements(terrain: Terrain, hydro: Hydrology, board: Board, cfg: dict, scfg: dict,
                     port_points: list[tuple[float, float, str]]) -> list[Site]:
    g = _grid(terrain, hydro)
    scores = _suitability(g, scfg)
    rng = random.Random(cfg["seed"] + 11)
    names = NameGenerator(rng)
    sites: list[Site] = []

    # --- harbour settlements at the Catan ports -------------------------------------
    for i, (px, py, label) in enumerate(port_points):
        site = None
        for reach in (1, 2, 3):  # widen the search if the coast right by the port is poor
            site = _best_near(g, scores["settlement"] * g["coastal"], px, py, scfg["port_search_m"] * reach, sites,
                              scfg["settlement"]["spacing_m"])
            if site:
                break
        if site:
            r, c = site
            sites.append(Site(f"site_port_{i}", "settlement", *g["xy"](r, c), int(g["region"][r, c]),
                              float(scores["settlement"][r, c]), tier="harbour_village", port=label))

    # --- cities: every faction (terrain type) has at least one ----------------------------
    # Each faction's city goes at the best city site anywhere in its regions (mountain folk
    # build in a valley, desert folk at an oasis or on the coast). Extra cities, if any, go
    # to the best remaining sites island-wide. Not every region gets a city.
    ccfg = scfg["city"]
    names_by_region = terrain.land_terrain
    factions = list(dict.fromkeys(names_by_region))

    def take_city(cand, faction):
        for _ in range(500):
            r, c = np.unravel_index(np.argmax(cand), cand.shape)
            if cand[r, c] <= 0:
                return False
            cand[r, c] = 0
            x, y = g["xy"](r, c)
            if any(np.hypot(s.x - x, s.y - y) < (ccfg["spacing_m"] if s.kind == "city" else ccfg["radius_m"][-1])
                   for s in sites):
                continue
            reg = int(g["region"][r, c])
            n = len([s for s in sites if s.kind == "city"])
            sites.append(Site(f"site_city_{n}", "city", x, y, reg, float(scores["city"][r, c]),
                              tier="", faction=faction or names_by_region[reg]))
            return True
        return False

    for faction in factions:
        ids = [i for i, t in enumerate(names_by_region) if t == faction]
        take_city(np.where(np.isin(g["region"], ids), scores["city"], 0), faction)
    for _ in range(ccfg["extra_cities"]):
        used = {s.region for s in sites if s.kind == "city"}
        take_city(np.where(np.isin(g["region"], list(used)), 0, scores["city"]), None)

    # Status tiers by site quality: the best is the capital, then walled cities, then free towns.
    cities = sorted([s for s in sites if s.kind == "city"], key=lambda s: -s.score)
    tiers = list(ccfg["tiers"])
    for i, s in enumerate(cities):
        s.tier = tiers[min(i, len(tiers) - 1)]

    # --- settlements: at least min_per_region in every region ---------------------------
    scfg_s = scfg["settlement"]
    for reg in range(len(terrain.land_sites)):
        in_region = g["region"] == reg
        cand = np.where(in_region, scores["settlement"], 0)
        best = cand.max()
        while sum(1 for s in sites if s.region == reg and s.kind == "settlement") < scfg_s["max_per_region"]:
            count = sum(1 for s in sites if s.region == reg and s.kind == "settlement")
            r, c = np.unravel_index(np.argmax(cand), cand.shape)
            v = cand[r, c]
            # Past the minimum, only keep going while sites are reasonably good.
            if v <= 0 or (count >= scfg_s["min_per_region"] and v < scfg_s["extra_min_ratio"] * best):
                break
            x, y = g["xy"](r, c)
            cand[r, c] = 0
            if any(np.hypot(s.x - x, s.y - y) < (scfg_s["spacing_m"] if s.kind == "settlement"
                                                  else scfg_s["city_clearance_m"]) for s in sites):
                continue
            sites.append(Site(f"site_{reg}_{count}", "settlement", x, y, reg, float(v), tier="village"))
            _suppress(cand, g, x, y, scfg_s["spacing_m"])

    # --- details: names, water, size, programme ----------------------------------------------
    for s in sites:
        s.faction = s.faction or terrain.land_terrain[s.region]
        r, c = g["rc"](s.x, s.y)
        s.elevation_m = round(float(g["elev"][r, c]), 1)
        s.water = _water_source(g, r, c)
        s.name = names.base()
        if s.kind == "city":
            tier_i = list(ccfg["tiers"]).index(s.tier)
            s.radius_m = ccfg["radius_m"][min(tier_i, len(ccfg["radius_m"]) - 1)]
            s.programme = _city_programme(s, terrain, board, g, scfg, rng)
        else:
            s.radius_m = scfg_s["radius_m"]
            s.programme = _settlement_programme(s, scfg, rng)
    return sites


# --- grid and factors ------------------------------------------------------------------------
def _grid(terrain: Terrain, hydro: Hydrology) -> dict:
    f = GRID_FACTOR
    e = terrain.elevation
    rows, cols = e.shape[0] // f, e.shape[1] // f
    elev = e[: rows * f, : cols * f].reshape(rows, f, cols, f).mean(axis=(1, 3))
    region = terrain.region[: rows * f: f, : cols * f: f]
    res = terrain.res * f

    # Hydrology masks are on a coarser grid; repeat them up to this one.
    k = hydro.factor // f if hydro.factor >= f else 1

    def up(a):
        a = np.repeat(np.repeat(a, k, axis=0), k, axis=1)
        out = np.zeros((rows, cols), a.dtype)
        rr, cc = min(rows, a.shape[0]), min(cols, a.shape[1])
        out[:rr, :cc] = a[:rr, :cc]
        return out

    river, lake, acc = up(hydro.river_mask), up(hydro.lake_mask), up(hydro.accumulation_km2)
    land = (elev > 1.0) & ~lake & (region >= 0)
    sea = elev <= 0

    def xy(r, c):
        return terrain.x0 + (c + 0.5) * res, terrain.y0 - (r + 0.5) * res

    def rc(x, y):
        return (int(np.clip((terrain.y0 - y) / res, 0, rows - 1)),
                int(np.clip((x - terrain.x0) / res, 0, cols - 1)))

    d_river, (ir, ic) = distance_transform_edt(~river, return_indices=True)
    return {
        "elev": elev, "region": region, "res": res, "land": land, "sea": sea, "lake": lake,
        "river": river, "acc": acc, "xy": xy, "rc": rc,
        "d_river": d_river * res, "river_acc": acc[ir, ic],
        "d_lake": distance_transform_edt(~lake) * res,
        "d_sea": distance_transform_edt(~sea) * res,
        "coastal": ((distance_transform_edt(~sea) * res) < 900).astype(np.float32),
        "terrain_names": terrain.land_terrain,
    }


def _suitability(g: dict, scfg: dict) -> dict[str, np.ndarray]:
    res, elev, land = g["res"], g["elev"], g["land"]

    def relief(radius_m):
        size = max(3, int(2 * radius_m / res) | 1)
        return maximum_filter(elev, size) - minimum_filter(elev, size)

    flat_s = np.exp(-(relief(scfg["settlement"]["radius_m"]) / scfg["flat_relief_m"]) ** 2)
    flat_c = np.exp(-(relief(scfg["city"]["radius_m"][0]) / (scfg["flat_relief_m"] * 3)) ** 2)

    water = np.maximum.reduce([
        np.exp(-g["d_river"] / scfg["water_reach_m"]),
        np.exp(-g["d_lake"] / scfg["water_reach_m"]),
        0.6 * np.exp(-g["d_sea"] / scfg["water_reach_m"]),
        np.full(elev.shape, scfg["well_score"], np.float32),  # a deep well, if nothing else
    ])
    # The desert has no surface water: inside it, towns rely on deep wells (oases), however
    # close a river may end at its edge.
    desert_ids = [i for i, t in enumerate(g["terrain_names"]) if t == "desert"]
    in_desert = np.isin(g["region"], desert_ids)
    water = np.where(in_desert, scfg["oasis_score"], water)
    flood = np.where(g["d_river"] < scfg["flood_buffer_m"], 0.25, 1.0)
    high = np.clip(1 - (elev - scfg["comfortable_elevation_m"]) / scfg["elevation_falloff_m"], 0.05, 1)

    names = g["terrain_names"]
    farm_ids = [i for i, t in enumerate(names) if t in ("fields", "pasture")]
    farmland = np.isin(g["region"], farm_ids).astype(np.float32)
    reach = max(3, int(2 * scfg["farm_reach_m"] / res) | 1)
    farm = 0.35 + 0.65 * uniform_filter(farmland, reach)
    # Desert folk live by herding and caravans, not fields: farmland doesn't matter there,
    # so oasis towns spread through the desert instead of hugging its green edge.
    desert_ids_f = [i for i, t in enumerate(g["terrain_names"]) if t == "desert"]
    farm = np.where(np.isin(g["region"], desert_ids_f), 1.0, farm)

    # Harbour: on the coast, in a bay (some sea around, but not an exposed headland).
    size = max(3, int(2 * 3000 / res) | 1)
    sea_frac = uniform_filter(g["sea"].astype(np.float32), size)
    harbour = np.where(g["d_sea"] < 700, np.exp(-((sea_frac - 0.3) / 0.18) ** 2), 0)
    big_river = np.where(g["d_river"] < 1200, np.clip(np.log10(np.maximum(g["river_acc"], 1)) / 3, 0, 1), 0)

    base = land * water * flood * high * farm
    return {
        "settlement": (base * flat_s).astype(np.float32),
        "city": (base * flat_c * (0.35 + 0.65 * np.maximum(harbour, big_river))).astype(np.float32),
    }


def _suppress(cand, g, x, y, radius):
    r, c = g["rc"](x, y)
    k = int(radius / g["res"]) + 1
    r0, r1, c0, c1 = max(r - k, 0), r + k + 1, max(c - k, 0), c + k + 1
    rr, cc = np.mgrid[r0:min(r1, cand.shape[0]), c0:min(c1, cand.shape[1])]
    near = np.hypot(rr - r, cc - c) * g["res"] < radius
    cand[rr[near], cc[near]] = 0


def _best_near(g, score, x, y, radius, sites, spacing):
    r, c = g["rc"](x, y)
    k = int(radius / g["res"])
    r0, c0 = max(r - k, 0), max(c - k, 0)
    win = score[r0:r + k + 1, c0:c + k + 1].copy()
    rr, cc = np.mgrid[0:win.shape[0], 0:win.shape[1]]
    win[np.hypot(rr + r0 - r, cc + c0 - c) * g["res"] > radius] = 0
    for _ in range(50):
        i = np.argmax(win)
        if win.flat[i] <= 0:
            return None
        wr, wc = np.unravel_index(i, win.shape)
        sx, sy = g["xy"](wr + r0, wc + c0)
        if all(np.hypot(s.x - sx, s.y - sy) >= spacing for s in sites):
            return wr + r0, wc + c0
        win[wr, wc] = 0
    return None


def _water_source(g, r, c) -> str:
    if g["terrain_names"][int(g["region"][r, c])] == "desert":
        return "oasis"  # no surface water in the desert: a deep well
    d = {"river": g["d_river"][r, c], "lake": g["d_lake"][r, c], "coast": g["d_sea"][r, c]}
    kind, dist = min(d.items(), key=lambda kv: kv[1])
    return kind if dist < 1500 else "well"


# --- programmes -------------------------------------------------------------------------------
def _settlement_programme(s: Site, scfg: dict, rng: random.Random) -> dict:
    p = scfg["settlement"]["programme"]
    prog = {
        "homes": p["homes"] + rng.randint(0, p["extra_homes"]),
        "market_stalls": p["market_stalls"] + rng.randint(0, p["extra_stalls"]),
        "buildings": list(p["buildings"]),
    }
    if s.port or s.water == "coast":
        prog["buildings"] += p["harbour_extras"]
    return prog


def _city_programme(s: Site, terrain: Terrain, board: Board, g: dict, scfg: dict, rng: random.Random) -> dict:
    ccfg = scfg["city"]
    t = ccfg["tier_rules"][s.tier]
    homes = rng.randint(*t["homes"])
    prog = {
        "homes": homes,
        "derelict_homes": int(homes * rng.uniform(*ccfg["derelict_share"])),
        "walls": t["walls"],
        "gates": t["gates"],
        "seat": t["seat"],  # palace / castle / estate
        "market_stalls": rng.randint(*t["market_stalls"]),
        "taverns": rng.randint(*ccfg["taverns"]),
        "betting_shops": rng.randint(*ccfg["betting_shops"]),
        "distilleries": rng.randint(*ccfg["distilleries"]),
        "buildings": list(ccfg["buildings"]) + list(t.get("extra_buildings", [])),
    }
    # Guilds for the trades of the surrounding land (this region and any within reach).
    own = scfg["resources"].get(s.faction)
    resources = [own] if own else []  # the faction's own trade first
    for i, hx in enumerate(terrain.land_sites):
        cell = board.cells[hx]
        r, c = g["rc"](s.x, s.y)
        same = i == s.region
        near = np.any(g["region"][max(r - 150, 0):r + 150, max(c - 150, 0):c + 150] == i)  # ~15 km
        res = scfg["resources"].get(cell.terrain)
        if res and (same or near) and res not in resources:
            resources.append(res)
    prog["guilds"] = [ccfg["guilds"][r] for r in resources]
    if s.water == "coast" or g["d_sea"][g["rc"](s.x, s.y)] < 2000:
        prog["buildings"] += ccfg["harbour_extras"]
    return prog


# --- levelling the ground ---------------------------------------------------------------------
def level_sites(terrain: Terrain, sites: list[Site], strength: float) -> None:
    """Smooth the height map under each footprint: bumps and gullies go, the overall
    slope and valley stay, so streets and buildings sit on plausible ground."""
    e = terrain.elevation
    res = terrain.res
    for s in sites:
        rad = s.radius_m * 1.4
        k = int(rad / res) + 2
        r = int((terrain.y0 - s.y) / res)
        c = int((s.x - terrain.x0) / res)
        r0, r1, c0, c1 = max(r - k, 0), min(r + k + 1, e.shape[0]), max(c - k, 0), min(c + k + 1, e.shape[1])
        block = e[r0:r1, c0:c1]
        smooth = gaussian_filter(block, max(1.5, s.radius_m / res / 2.5), mode="nearest")
        rr, cc = np.mgrid[r0:r1, c0:c1]
        d = np.hypot(rr - r, cc - c) * res / rad
        w = strength * np.clip(1.6 - 1.6 * d, 0, 1) ** 2  # full inside the footprint, fading out
        land = block > 0.5
        block[land] = np.maximum(block[land] * (1 - w[land]) + smooth[land] * w[land], 0.6)

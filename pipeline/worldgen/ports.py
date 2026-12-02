"""Ports and coastal sea lanes.

Ports
  - The 9 Catan trade ports (3:1 and 2:1) already have harbour villages (settlements.py).
  - Natural harbours are added where the coastline makes a good one: a sheltered cove
    (sea on some sides, land wrapped round the rest, not an exposed headland), deep
    enough water close in, and decent land behind for a town. A region with an intricate,
    cove-rich coastline can get several; a straight, exposed coast gets none.
  - A harbour next to an existing town becomes that town's port; otherwise a new harbour
    village is founded there (with the usual settlement programme plus a quay).

Sea lanes
  - Boats link neighbouring ports around the coast, hugging the shore: least-cost routes
    over the sea where the cheapest water is a band about a kilometre offshore (not on the
    rocks, not far out). Each lane is a section with a stable id and an empty name.
"""

from __future__ import annotations

import random

import numpy as np
from scipy.ndimage import distance_transform_edt, maximum_filter, uniform_filter
from shapely.geometry import LineString
from skimage.graph import MCP_Geometric

from .names import NameGenerator
from .settlements import Site, _grid, _settlement_programme, _suitability


def plan_ports(terrain, hydro, sites: list[Site], cfg: dict, scfg: dict) -> list[dict]:
    """Add natural harbours (and new harbour villages where needed). Returns every port."""
    pcfg = scfg["ports"]
    g = _grid(terrain, hydro)
    res = g["res"]
    sea, land = g["sea"], g["land"]
    d_sea = distance_transform_edt(~sea) * res  # on land: distance to the sea

    # Shelter: share of sea in a ring around each coastal cell. A cove is partly enclosed.
    size = max(3, int(2 * pcfg["shelter_radius_m"] / res) | 1)
    sea_frac = uniform_filter(sea.astype(np.float32), size)
    shelter = np.exp(-((sea_frac - pcfg["ideal_sea_share"]) / pcfg["shelter_tolerance"]) ** 2)
    # Deep water close in: the deepest sea within reach of the cell.
    depth = maximum_filter(np.where(sea, -g["elev"], 0), int(2 * pcfg["deep_water_reach_m"] / res) | 1)
    deep_ok = np.clip((depth - 2) / (pcfg["min_depth_m"] - 2), 0, 1)
    town = _suitability(g, scfg)["settlement"]
    town = town / max(float(town.max()), 1e-9)
    coastal = land & (d_sea <= pcfg["coast_band_m"])
    score = np.where(coastal, shelter * deep_ok * (0.25 + 0.75 * town), 0)

    ports = []
    for s in sites:  # the Catan trade ports first
        if s.port:
            ratio, _, resource = s.port.partition(" ")
            ports.append({"id": f"port_{s.id}", "kind": "trade_port", "ratio": ratio,
                          "resource": resource.lower() or "any", "label": s.port, "site": s})

    rng = random.Random(cfg["seed"] + 23)
    names = NameGenerator(rng)
    names.used |= {s.name for s in sites}
    per_region: dict[int, int] = {}
    cand = score.copy()
    added = 0
    while added < pcfg["max_natural_harbours"]:
        r, c = np.unravel_index(np.argmax(cand), cand.shape)
        v = cand[r, c]
        if v < pcfg["min_score"]:
            break
        cand[r, c] = 0
        x, y = g["xy"](r, c)
        reg = int(g["region"][r, c])
        if any(np.hypot(p["site"].x - x, p["site"].y - y) < pcfg["spacing_m"] for p in ports):
            continue
        if per_region.get(reg, 0) >= pcfg["max_per_region"]:
            continue
        host = min(sites, key=lambda s: np.hypot(s.x - x, s.y - y))
        if np.hypot(host.x - x, host.y - y) <= pcfg["attach_to_town_m"] and not host.port:
            host.port = "harbour"
            site = host
        else:
            site = Site(f"site_harbour_{added}", "settlement", x, y, reg, float(v), tier="harbour_village",
                        port="harbour", faction=terrain.land_terrain[reg])
            site.name = names.base()
            site.radius_m = scfg["settlement"]["radius_m"]
            site.elevation_m = round(float(g["elev"][r, c]), 1)
            site.water = "coast"
            site.programme = _settlement_programme(site, scfg, rng)
            sites.append(site)
        ports.append({"id": f"port_{site.id}", "kind": "harbour", "ratio": None, "resource": None,
                      "label": "Harbour", "site": site, "shelter": round(float(shelter[r, c]), 2)})
        per_region[reg] = per_region.get(reg, 0) + 1
        added += 1
    return ports


def plan_sea_lanes(terrain, hydro, ports: list[dict], centre: tuple[float, float], scfg: dict):
    """Boat lanes between neighbouring ports, keeping a short way offshore."""
    lcfg = scfg["ports"]["sea_lanes"]
    g = _grid(terrain, hydro)
    res = g["res"]
    sea = g["sea"]
    d_land = distance_transform_edt(sea) * res  # in the sea: distance from land
    pref = lcfg["preferred_offshore_m"]
    cost = 1 + lcfg["offshore_weight"] * ((d_land - pref) / pref) ** 2
    cost = np.where(d_land < lcfg["min_offshore_m"], cost + lcfg["shore_penalty"], cost)  # rocks and shallows
    cost = np.where(sea, cost, np.inf)

    # Each port's mooring: the nearest sea cell a little way out from its town.
    sea_cells = np.argwhere(sea & (d_land >= lcfg["min_offshore_m"]))
    moorings = []
    for p in ports:
        s = p["site"]
        r, c = g["rc"](s.x, s.y)
        k = int(np.argmin(np.hypot(sea_cells[:, 0] - r, sea_cells[:, 1] - c)))
        moorings.append(tuple(sea_cells[k]))

    # Neighbours round the coast: order ports by their bearing from the island's centre.
    order = sorted(range(len(ports)),
                   key=lambda i: np.arctan2(ports[i]["site"].y - centre[1], ports[i]["site"].x - centre[0]))
    lanes = []
    for a, b in zip(order, order[1:] + order[:1]):
        if a == b:
            continue
        mcp = MCP_Geometric(cost, fully_connected=True)
        costs, _ = mcp.find_costs([moorings[a]], [moorings[b]], find_all_ends=False)
        if not np.isfinite(costs[moorings[b]]):
            continue
        path = mcp.traceback(moorings[b])
        pts = np.array([g["xy"](r, c) for r, c in path], dtype=float)
        from .roads import _chaikin

        line = LineString(_chaikin(pts, 4)).simplify(res * 0.1)
        pa, pb = ports[a], ports[b]
        lanes.append((line, {
            "id": f"sea_lane_{pa['site'].id}_{pb['site'].id}", "kind": "sea_lane", "route": "route_coastal_lanes",
            "name": None,
            "from_name": pa["site"].name, "to_name": pb["site"].name, "length_km": round(line.length / 1000, 2),
        }))
    return lanes

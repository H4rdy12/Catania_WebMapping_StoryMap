"""The transport network: a five-tier hierarchy built by least-cost network analysis.

    tier  class         connects                                   character
    1     kings_road    city to city                               trunk roads; bridges; hairpins on climbs
    2     major_road    every settlement to the network            main roads; bridges or fords
    3     minor_road    neighbouring villages (shortcuts)          lanes; go round steep ground; fords
    4     path          places no road reaches                     trails: mountain, summit, lakeside, desert
    5     water         river_boat, lake_ferry, ferry_crossing     boats on big lowland rivers, lake ferries

Each land tier routes over its own cost surface (100 m grid): slope cost (each tier
tolerates a different steepness), river crossings (bridges, fords, ferries), deserts,
towns, a little smooth "wander" so routes curve, and a discount for following an
existing route so tiers share ground and form junctions. Where tiers share a stretch,
it takes the higher tier.

Everything comes out as *sections* between junctions, towns, docks and landings, each
with a stable id and an empty `name`, grouped into named-later *routes*. Crossings,
docks, landing stages and summits are points with their own `name` fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

import numpy as np
from scipy.ndimage import binary_dilation, distance_transform_edt, gaussian_filter, label, map_coordinates
from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union
from skimage.graph import MCP_Geometric

from .noise import Noise
from .settlements import Site, _grid
from .terrain import Terrain

CLASS_RANK = {"kings_road": 0, "major_road": 1, "minor_road": 2, "path": 3}
CROSS4 = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], bool)


@dataclass
class Network:
    sections: list[tuple[LineString, dict]] = field(default_factory=list)  # land routes
    crossings: list[tuple[Point, dict]] = field(default_factory=list)  # bridges, fords, ferries...
    waterways: list[tuple[LineString, dict]] = field(default_factory=list)  # boat and ferry routes
    stops: list[tuple[Point, dict]] = field(default_factory=list)  # docks, landings, summits
    routes: list[dict] = field(default_factory=list)


def plan_network(terrain: Terrain, hydro, sites: list[Site], rcfg: dict) -> Network:
    b = _Builder(terrain, hydro, sites, rcfg)
    b.kings_and_major_roads()
    b.minor_roads()
    b.paths()
    return b.finish()


# Kept for older callers.
plan_roads = plan_network


class _Builder:
    def __init__(self, terrain, hydro, sites, rcfg):
        self.g = g = _grid(terrain, hydro)
        self.hydro, self.sites, self.cfg = hydro, sites, rcfg
        self.cols = g["elev"].shape[1]
        self.cell_of = {s.id: g["rc"](s.x, s.y) for s in sites}
        self.on_net = np.zeros(g["elev"].shape, bool)
        self.edge_class: dict[tuple[int, int], str] = {}
        self.edge_route: dict[tuple[int, int], str] = {}
        self.routes: dict[str, dict] = {}
        self.extra_sections: list[tuple[LineString, dict]] = []  # drawn directly (lakeside walks)
        self.stops: list[tuple[Point, dict]] = []
        self.waterways: list[tuple[LineString, dict]] = []
        self.extra_nodes: set[int] = set()  # landings etc. that must end a section
        self._surfaces: dict[str, np.ndarray] = {}
        self.river_wide = binary_dilation(g["river"], structure=CROSS4) & ~g["sea"]

    # --- cost surfaces ---------------------------------------------------------------------
    def surface(self, tier: str) -> np.ndarray:
        if tier in self._surfaces:
            return self._surfaces[tier]
        g, c = self.g, self.cfg
        t = c if tier == "road" else {**c, **c[tier]}
        elev, res = g["elev"], g["res"]
        gy, gx = np.gradient(elev, res)
        slope = np.hypot(gx, gy)
        cost = 1.0 + t["slope_weight"] * (slope / t["comfortable_grade"]) ** 2
        cost = np.minimum(cost, t["max_cell_cost"])
        if "max_slope" in t:
            cost = np.where(slope > t["max_slope"], np.inf, cost)
        ys, xs = np.mgrid[0:elev.shape[0], 0:elev.shape[1]].astype(np.float32) * res
        scale = t.get("wander_scale_m", c["wander_scale_m"])
        wander = Noise(c["wander_seed"]).fbm(xs / scale, ys / scale, 4)
        cost *= 1 + t.get("wander", c["wander"]) * (wander + 0.5)
        if t.get("scenic"):
            # Trails favour ridges and high ground (where the views are).
            ridge = np.clip((elev - gaussian_filter(elev, 1500 / res)) / 150, 0, 1)
            cost *= 1 - t["scenic"] * ridge
        # River crossings
        acc = g["acc"]
        big = acc >= c["big_river_km2"]
        crossing = t["bridge_cost"] * (1 + np.log10(np.maximum(acc, 1)))
        if tier == "minor":
            crossing = np.where(big, np.inf, crossing)  # lanes can't cross big rivers
        elif tier == "path":
            crossing = np.where(big, t["big_river_cost"], crossing)  # ...paths take a ferry
        cost = np.where(self.river_wide, cost + crossing, cost)
        # Towns are easy to pass through
        rr, cc = np.mgrid[0:elev.shape[0], 0:elev.shape[1]]
        for s in self.sites:
            r, col = g["rc"](s.x, s.y)
            k = int(s.radius_m / res) + 1
            win = (slice(max(r - k, 0), r + k + 1), slice(max(col - k, 0), col + k + 1))
            near = np.hypot(rr[win] - r, cc[win] - col) * res <= s.radius_m
            cost[win][near] *= c["town_discount"]
        desert_ids = [i for i, n in enumerate(g["terrain_names"]) if n == "desert"]
        cost = np.where(np.isin(g["region"], desert_ids), cost * t["desert_penalty"], cost)
        cost = np.where(g["sea"] | g["lake"], np.inf, cost)
        self._surfaces[tier] = cost.astype(np.float64)
        return self._surfaces[tier]

    def costs_now(self, tier: str) -> np.ndarray:
        t = self.cfg if tier == "road" else self.cfg[tier]
        base = self.surface(tier)
        return np.where(self.on_net, base * t["reuse_discount"], base)

    # --- adding routes ------------------------------------------------------------------------
    def route(self, tier, start, ends, own_line=False) -> list[tuple[int, int]] | None:
        """own_line: ignore existing routes (trails keep to their own way, not the roads)."""
        return _route(self.surface(tier) if own_line else self.costs_now(tier), start, ends)

    def add(self, path, cls, route_id, route: dict):
        self.routes.setdefault(route_id, {"id": route_id, "class": cls, "name": None, **route})
        flat = [r * self.cols + c for r, c in path]
        for a, b in pairwise(flat):
            key = (min(a, b), max(a, b))
            if key not in self.edge_class or CLASS_RANK[cls] < CLASS_RANK[self.edge_class[key]]:
                self.edge_class[key] = cls
                self.edge_route[key] = route_id
        rr, cc = zip(*path)
        self.on_net[list(rr), list(cc)] = True

    # --- tiers 1-2 ----------------------------------------------------------------------------
    def kings_and_major_roads(self):
        c, sites, cell_of = self.cfg, self.sites, self.cell_of
        base = self.surface("road")
        cities = sorted([s for s in sites if s.kind == "city"], key=lambda s: s.tier != "capital")
        n = len(cities)
        dist = np.full((n, n), np.inf)
        for i, a in enumerate(cities):
            cost, _ = MCP_Geometric(base, fully_connected=True).find_costs([cell_of[a.id]])
            for j, bb in enumerate(cities):
                dist[i, j] = cost[cell_of[bb.id]]
        links = _mst(dist)
        in_tree = _tree_distances(dist, links)
        for i in range(n):
            for j in range(i + 1, n):
                if (i, j) not in links and np.isfinite(dist[i, j]) and in_tree[i, j] > c["loop_detour"] * dist[i, j]:
                    links.add((i, j))
        for i, j in sorted(links, key=lambda ij: dist[ij]):
            a, bb = cities[i], cities[j]
            path = self.route("road", cell_of[a.id], [cell_of[bb.id]])
            if path:
                self.add(path, "kings_road", f"route_kings_{a.id}_{bb.id}",
                         {"kind": "kings_road", "from": a.name, "to": bb.name})

        pending = [s for s in sites if s.kind == "settlement"]
        while pending:
            reach, _ = MCP_Geometric(self.costs_now("road"), fully_connected=True).find_costs(
                [tuple(p) for p in np.argwhere(self.on_net)])
            pending.sort(key=lambda s: reach[cell_of[s.id]])
            batch, pending = pending[: c["batch"]], pending[c["batch"]:]
            for s in batch:
                start = cell_of[s.id]
                if self.on_net[start]:
                    continue
                path = self.route("road", start, [tuple(p) for p in np.argwhere(self.on_net)])
                if path:
                    self.add(path, "major_road", f"route_major_{s.id}",
                             {"kind": "major_road", "from": s.name, "to": None})

    # --- tier 3: minor roads --------------------------------------------------------------------
    def network_distance(self, start) -> np.ndarray:
        """Travel distance along the existing network only (metres)."""
        cost = np.where(self.on_net, 1.0, np.inf)
        d, _ = MCP_Geometric(cost, fully_connected=True).find_costs([start])
        return d * self.g["res"]

    def minor_roads(self):
        m, g = self.cfg["minor"], self.g
        towns = [s for s in self.sites]
        pairs = []
        for i, a in enumerate(towns):
            for bb in towns[i + 1:]:
                d = np.hypot(a.x - bb.x, a.y - bb.y)
                if d <= m["max_link_km"] * 1000:
                    pairs.append((d, a, bb))
        count = {s.id: 0 for s in towns}
        cache: dict[str, np.ndarray] = {}  # network distances, cleared whenever a lane is added
        for d, a, bb in sorted(pairs, key=lambda p: p[0]):
            if count[a.id] >= m["max_per_town"] or count[bb.id] >= m["max_per_town"]:
                continue
            if a.id not in cache:
                cache[a.id] = self.network_distance(self.cell_of[a.id])
            via_net = cache[a.id][self.cell_of[bb.id]]
            if via_net <= m["detour"] * d:
                continue  # the existing network is direct enough
            path = self.route("minor", self.cell_of[a.id], [self.cell_of[bb.id]])
            if not path or len(path) * g["res"] > m["max_length_ratio"] * d * 1.2:
                continue  # too steep or too winding for a lane
            self.add(path, "minor_road", f"route_minor_{a.id}_{bb.id}",
                     {"kind": "minor_road", "from": a.name, "to": bb.name})
            count[a.id] += 1
            count[bb.id] += 1
            cache.clear()

    # --- tier 4: paths ---------------------------------------------------------------------------
    def paths(self):
        p, g = self.cfg["path"], self.g
        res = g["res"]
        town_list = list(self.sites)

        # Mountain trails: across each range, between villages on opposite sides.
        mountain = (g["elev"] > p["mountain_min_m"]) & g["land"]
        labels, n = label(mountain)
        for k in range(1, n + 1):
            comp = labels == k
            if comp.sum() * (res / 1000) ** 2 < p["range_min_km2"]:
                continue
            outside = distance_transform_edt(~comp) * res
            rr, cc = np.nonzero(comp)
            cy, cx = g["xy"](int(rr.mean()), int(cc.mean()))[::-1]
            near = [s for s in town_list if outside[self.cell_of[s.id]] <= p["trail_reach_km"] * 1000]
            ang = {s.id: np.arctan2(s.y - cy, s.x - cx) for s in near}
            used: set[str] = set()
            made = 0
            for a in sorted(near, key=lambda s: -s.score):
                if made >= p["crossings_per_range"] or a.id in used:
                    continue
                opp = [s for s in near if s.id not in used and s.id != a.id]
                if not opp:
                    break
                bb = max(opp, key=lambda s: abs(np.angle(np.exp(1j * (ang[s.id] - ang[a.id])))))
                if abs(np.angle(np.exp(1j * (ang[bb.id] - ang[a.id])))) < np.radians(100):
                    continue
                path = self.route("path", self.cell_of[a.id], [self.cell_of[bb.id]], own_line=True)
                if path:
                    self.add(path, "path", f"route_trail_{k}_{made}",
                             {"kind": "mountain_trail", "from": a.name, "to": bb.name})
                    used |= {a.id, bb.id}
                    made += 1
            # Summit trails: up to the range's highest peaks, each from its nearest village.
            from scipy.ndimage import maximum_filter

            size = max(3, int(p["peak_spacing_km"] * 1000 / res) | 1)
            elev_c = np.where(comp, g["elev"], -np.inf)
            peaks = np.argwhere((elev_c == maximum_filter(elev_c, size)) & comp)
            peaks = sorted(peaks.tolist(), key=lambda rc: -g["elev"][rc[0], rc[1]])[: p["summits_per_range"]]
            for m, top in enumerate(peaks):
                top = tuple(top)
                tx, ty = g["xy"](*top)
                sid = f"summit_{k}_{m}"
                self.stops.append((Point(tx, ty), {"id": sid, "kind": "summit", "name": None,
                                                   "elevation_m": round(float(g["elev"][top]), 0)}))
                nearest = min(town_list, key=lambda s: np.hypot(s.x - tx, s.y - ty))
                path = self.route("path", self.cell_of[nearest.id], [top], own_line=True)
                if path:
                    self.add(path, "path", f"route_{sid}", {"kind": "summit_trail", "from": nearest.name, "to": sid})
                    self.extra_nodes.add(top[0] * self.cols + top[1])

        # Desert trails: caravan tracks linking the desert towns and those on its edge.
        desert_ids = [i for i, t in enumerate(g["terrain_names"]) if t == "desert"]
        desert = np.isin(g["region"], desert_ids)
        if desert.any():
            to_desert = distance_transform_edt(~desert) * res
            caravan = [s for s in town_list if to_desert[self.cell_of[s.id]] <= p["desert_reach_km"] * 1000]
            if len(caravan) >= 2:
                d = np.array([[np.hypot(a.x - bb.x, a.y - bb.y) for bb in caravan] for a in caravan])
                links = _mst(d)
                for i, a in enumerate(caravan):  # a second link for each, so trails form a web
                    j = int(np.argsort(d[i])[2]) if len(caravan) > 2 else None
                    if j is not None:
                        links.add(tuple(sorted((i, j))))
                for i, j in sorted(links):
                    a, bb = caravan[i], caravan[j]
                    path = self.route("path", self.cell_of[a.id], [self.cell_of[bb.id]], own_line=True)
                    if path:
                        self.add(path, "path", f"route_desert_{a.id}_{bb.id}",
                                 {"kind": "desert_trail", "from": a.name, "to": bb.name})

        # Lakeside walks: a loop round each sizeable lake, joined to the nearest town.
        for poly, props in self.hydro.lakes:
            if props["area_km2"] < p["lake_walk_min_km2"]:
                continue
            ring = poly.buffer(p["lake_walk_offset_m"], join_style="round").exterior
            ring = LineString(_chaikin(np.asarray(ring.coords), 2)).simplify(res * 0.1)
            rid = f"route_lakeside_{props['id']}"
            self.routes[rid] = {"id": rid, "class": "path", "kind": "lakeside_walk", "name": None,
                                "from": props["id"], "to": props["id"]}
            self.extra_sections.append((ring, {"route": rid}))
            nearest = min(town_list, key=lambda s: ring.distance(Point(s.x, s.y)))
            if ring.distance(Point(nearest.x, nearest.y)) < 4000:
                pt = ring.interpolate(ring.project(Point(nearest.x, nearest.y)))
                end = g["rc"](pt.x, pt.y)
                path = self.route("path", self.cell_of[nearest.id], [end])
                if path:
                    self.add(path, "path", f"route_lakeside_link_{props['id']}",
                             {"kind": "footpath", "from": nearest.name, "to": props["id"]})
                    self.extra_nodes.add(end[0] * self.cols + end[1])

        self.water()

    # --- tier 5: water ---------------------------------------------------------------------------
    def water(self):
        w, g = self.cfg["water"], self.g
        # River boats: big, low, gentle reaches.
        navigable = []
        for line, props in self.hydro.rivers:
            if props["order"] < w["navigable_min_order"] or props["catchment_km2"] < w["navigable_min_km2"]:
                continue
            pts = [line.interpolate(f, normalized=True) for f in (0.1, 0.5, 0.9)]
            if np.mean([g["elev"][g["rc"](q.x, q.y)] for q in pts]) <= w["navigable_max_m"]:
                navigable.append(line)
        merged = linemerge(unary_union(navigable)) if navigable else None
        lines = [] if merged is None else ([merged] if merged.geom_type == "LineString" else list(merged.geoms))
        for i, line in enumerate(lines):
            rid = f"route_river_boat_{i}"
            self.routes[rid] = {"id": rid, "class": "water", "kind": "river_boat", "name": None,
                                "from": None, "to": None}
            self.waterways.append((line, {"id": f"waterway_river_{i}", "kind": "river_boat", "route": rid,
                                          "name": None, "length_km": round(line.length / 1000, 2)}))
            for s in self.sites:
                pt = Point(s.x, s.y)
                if line.distance(pt) <= w["dock_reach_m"]:
                    dock = line.interpolate(line.project(pt))
                    self.stops.append((dock, {"id": f"dock_{s.id}_{i}", "kind": "river_dock", "name": None,
                                              "town": s.name, "route": rid}))

        # Lake ferries: between towns on opposite shores of a big lake.
        for poly, props in self.hydro.lakes:
            if props["area_km2"] < w["ferry_lake_min_km2"]:
                continue
            shore = poly.exterior
            near = [s for s in self.sites if poly.distance(Point(s.x, s.y)) <= w["ferry_town_reach_m"]]
            best = None
            for i, a in enumerate(near):
                for bb in near[i + 1:]:
                    la = shore.interpolate(shore.project(Point(a.x, a.y)))
                    lb = shore.interpolate(shore.project(Point(bb.x, bb.y)))
                    crossing = LineString([la, lb])
                    if crossing.length < w["ferry_min_crossing_m"]:
                        continue
                    inside = crossing.intersection(poly.buffer(1)).length / crossing.length
                    if inside > 0.8 and (best is None or crossing.length > best[0]):
                        best = (crossing.length, a, bb, la, lb)
            if not best:
                continue
            _, a, bb, la, lb = best
            rid = f"route_ferry_{props['id']}"
            self.routes[rid] = {"id": rid, "class": "water", "kind": "lake_ferry", "name": None,
                                "from": a.name, "to": bb.name}
            mid = Point((la.x + lb.x) / 2, (la.y + lb.y) / 2)
            dx, dy = lb.x - la.x, lb.y - la.y
            bow = Point(mid.x - dy * 0.06, mid.y + dx * 0.06)  # a gentle curve, not a ruler line
            curve = LineString(_chaikin(np.array([la.coords[0], bow.coords[0], lb.coords[0]]), 4))
            self.waterways.append((curve, {"id": f"waterway_{props['id']}", "kind": "lake_ferry", "route": rid,
                                           "name": None, "length_km": round(curve.length / 1000, 2)}))
            for town, landing in ((a, la), (bb, lb)):
                self.stops.append((landing, {"id": f"landing_{props['id']}_{town.id}", "kind": "ferry_landing",
                                             "name": None, "town": town.name, "route": rid}))
                if landing.distance(Point(town.x, town.y)) > 150:
                    end = g["rc"](landing.x, landing.y)
                    path = self.route("path", self.cell_of[town.id], [end])
                    if path:
                        self.add(path, "path", f"route_landing_{props['id']}_{town.id}",
                                 {"kind": "footpath", "from": town.name, "to": f"{props['id']} landing"})
                        self.extra_nodes.add(end[0] * self.cols + end[1])

    # --- output ---------------------------------------------------------------------------------
    def finish(self) -> Network:
        g, c = self.g, self.cfg
        town_cells = {self.cell_of[s.id][0] * self.cols + self.cell_of[s.id][1]: s for s in self.sites}
        sections = _sections(self.edge_class, self.edge_route, town_cells, self.extra_nodes, g, c,
                             {rid: r["kind"] for rid, r in self.routes.items()})
        for line, extra in self.extra_sections:
            rid = extra["route"]
            sections.append((line, {"id": rid.replace("route_", "path_"), "class": "path", "route": rid, "name": None,
                                    "from_name": None, "to_name": None, "from_node": None, "to_node": None,
                                    "length_km": round(line.length / 1000, 2), **_profile(np.asarray(line.coords), g)}))
        for line, props in sections:
            props["kind"] = self.routes[props["route"]]["kind"]
        routes = list(self.routes.values())
        for rt in routes:
            if rt.get("to") is None and rt["class"] != "water":
                ends = [p for _, p in sections if p["route"] == rt["id"]]
                names = ({p["from_name"] for p in ends} | {p["to_name"] for p in ends}) - {rt["from"], None}
                rt["to"] = min(names) if names else None
        crossings = _crossings(sections, self.hydro.rivers, c)
        return Network(sections=sections, crossings=crossings, waterways=self.waterways, stops=self.stops,
                       routes=routes)


# --- routing helpers ------------------------------------------------------------------------------
def _route(costs: np.ndarray, start, ends) -> list[tuple[int, int]] | None:
    if not np.isfinite(costs[start]):
        costs = costs.copy()
        costs[start] = 1.0  # always allowed to leave your own doorstep
    mcp = MCP_Geometric(costs, fully_connected=True)
    cost, _ = mcp.find_costs([start], ends, find_all_ends=False)
    vals = [cost[e] for e in ends]
    best = int(np.argmin(vals))
    if not np.isfinite(vals[best]):
        return None
    return [tuple(p) for p in mcp.traceback(ends[best])]


def _mst(dist: np.ndarray) -> set[tuple[int, int]]:
    n = len(dist)
    in_tree, links = {0}, set()
    while len(in_tree) < n:
        best = min(((i, j) for i in in_tree for j in range(n) if j not in in_tree), key=lambda ij: dist[ij])
        if not np.isfinite(dist[best]):
            break
        links.add(tuple(sorted(best)))
        in_tree.add(best[1])
    return links


def _tree_distances(dist, links):
    n = len(dist)
    d = np.full((n, n), np.inf)
    np.fill_diagonal(d, 0)
    for i, j in links:
        d[i, j] = d[j, i] = dist[i, j]
    for k in range(n):
        d = np.minimum(d, d[:, [k]] + d[[k], :])
    return d


# --- sections, profiles, hairpins -------------------------------------------------------------------
def _sections(edge_class, edge_route, town_cells, extra_nodes, g, rcfg, route_kind=None):
    """Split the network into sections between junctions, towns, landings and summits."""
    route_kind = route_kind or {}
    adj: dict[int, list[int]] = {}
    for a, b in edge_class:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    cols = g["elev"].shape[1]
    nodes = {v for v, nb in adj.items() if len(nb) != 2} | ((set(town_cells) | extra_nodes) & set(adj))

    def xy(v):
        r, c = divmod(v, cols)
        return g["xy"](r, c)

    seen: set[tuple[int, int]] = set()
    sections = []
    for start in sorted(nodes):
        for nxt in adj[start]:
            if (min(start, nxt), max(start, nxt)) in seen:
                continue
            chain = [start, nxt]
            while chain[-1] not in nodes:
                a, b = chain[-2], chain[-1]
                chain.append(next(v for v in adj[b] if v != a))
            keys = [(min(a, b), max(a, b)) for a, b in pairwise(chain)]
            seen.update(keys)
            cls = min((edge_class[k] for k in keys), key=lambda c: CLASS_RANK[c])
            routes = [edge_route[k] for k in keys if edge_class[k] == cls]
            route = max(set(routes), key=routes.count)
            pts = np.array([xy(v) for v in chain], dtype=float)
            kind_counts: dict[str, int] = {}
            for k in keys:
                rk = route_kind.get(edge_route[k])
                kind_counts[rk] = kind_counts.get(rk, 0) + 1
            main_kind = max(kind_counts, key=kind_counts.get) if kind_counts else None
            bend = rcfg.get("meander", {}).get(main_kind) or rcfg.get("meander", {}).get(cls)
            if bend and len(pts) > 3:
                # Lanes and trails wander (round fields, dunes, boulders); ends stay put.
                from .hydrology import _meander

                pts = _meander(pts, bend["amplitude_m"], bend["wavelength_m"], Noise(rcfg["wander_seed"] + 5),
                               (chain[0] * 7 + chain[-1]) % 997)
            pts = _chaikin(pts, rcfg["smoothing_passes"])
            if cls in ("kings_road", "major_road"):
                pts, profile = _switchbacks(pts, g, rcfg)  # carts need hairpins; lanes and paths don't
            else:
                profile = _profile(pts, g)
            line = LineString(pts).simplify(g["res"] * 0.05)
            a_town, b_town = town_cells.get(chain[0]), town_cells.get(chain[-1])
            sid = f"{cls}_{min(chain[0], chain[-1])}_{max(chain[0], chain[-1])}_{len(chain)}"
            sections.append((line, {
                "id": sid, "class": cls, "route": route, "name": None,
                "from_name": a_town.name if a_town else None, "to_name": b_town.name if b_town else None,
                "from_node": f"n{chain[0]}", "to_node": f"n{chain[-1]}",
                "length_km": round(line.length / 1000, 2), **profile,
            }))
    return sections


def _height_along(pts: np.ndarray, g: dict) -> np.ndarray:
    x0, y0 = g["xy"](0, 0)
    rows = (y0 - pts[:, 1]) / g["res"]
    cols = (pts[:, 0] - x0) / g["res"]
    return map_coordinates(g["elev"], [rows, cols], order=1, mode="nearest")


def _switchbacks(pts: np.ndarray, g: dict, rcfg: dict):
    """Where a road would climb more steeply than a cart can manage, wind it up the slope
    in hairpin bends: the path gets longer until its grade is back under the limit."""
    step = rcfg["profile_step_m"]
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    s = np.concatenate([[0], np.cumsum(seg)])
    if s[-1] < 2 * step:
        return pts, _profile(pts, g)
    t = np.append(np.arange(0, s[-1], step), s[-1])
    p = np.column_stack([np.interp(t, s, pts[:, 0]), np.interp(t, s, pts[:, 1])])
    h = _height_along(p, g)
    window = max(3, int(rcfg["grade_window_m"] / step))
    grade = np.abs(np.convolve(np.gradient(h, step), np.ones(window) / window, mode="same"))
    need = grade / rcfg["max_grade"]
    a = rcfg["hairpin_half_width_m"]
    offsets = np.zeros(len(t))
    i = 0
    while i < len(t):
        if need[i] <= 1:
            i += 1
            continue
        j = i
        while j + 1 < len(t) and need[j + 1] > 1:
            j += 1
        if t[j] - t[i] >= 2 * step:
            ratio = min(float(need[i:j + 1].mean()), rcfg["max_stretch"])
            period = max(4 * a / np.sqrt(max(ratio**2 - 1, 1e-6)), rcfg["min_hairpin_spacing_m"])
            tt = t[i:j + 1] - t[i]
            ramp = np.clip(np.minimum(tt, tt[-1] - tt) / (period / 2), 0, 1)
            tri = 2 * np.abs(2 * ((tt / period) % 1) - 1) - 1
            offsets[i:j + 1] = a * tri * ramp
        i = j + 1
    if not offsets.any():
        return pts, _profile(p, g)
    d = np.gradient(p, axis=0)
    n = np.column_stack([-d[:, 1], d[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
    wound = _chaikin(p + n * offsets[:, None], 2)
    return wound, _profile(wound, g)


def _profile(pts: np.ndarray, g: dict) -> dict:
    h = _height_along(pts, g)
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    dh = np.diff(h)
    grade = np.abs(dh) / np.maximum(seg, 1)
    return {
        "ascent_m": round(float(dh[dh > 0].sum()), 0),
        "descent_m": round(float(-dh[dh < 0].sum()), 0),
        "highest_m": round(float(h.max()), 0),
        "max_grade_pct": round(float(np.percentile(grade, 95) * 100), 1) if len(grade) else 0.0,
    }


# --- crossings ---------------------------------------------------------------------------------
def _crossings(sections, rivers, rcfg):
    """Where any route crosses a river: what kind of crossing depends on the tier and the river."""
    from shapely.strtree import STRtree

    if not rivers:
        return []
    tree = STRtree([line for line, _ in rivers])
    out = []
    for line, props in sections:
        for k in tree.query(line, predicate="intersects"):
            river_line, rp = rivers[int(k)]
            hit = line.intersection(river_line)
            for pt in [hit] if hit.geom_type == "Point" else list(getattr(hit, "geoms", [])):
                if pt.geom_type != "Point":
                    continue
                size = rp["catchment_km2"]
                if props["class"] in ("kings_road", "major_road", "minor_road"):
                    kind = "bridge" if size >= rcfg["ford_max_km2"] else "ford"
                elif size >= rcfg["big_river_km2"]:
                    kind = "ferry_crossing"
                else:
                    kind = "footbridge" if size >= rcfg["footbridge_max_km2"] else "stepping_stones"
                out.append((pt, {
                    "id": f"crossing_{props['id']}_{len(out)}", "kind": kind, "name": None,
                    "route_class": props["class"], "section": props["id"],
                    "river": rp["id"], "river_order": rp["order"], "river_catchment_km2": size,
                }))
    return out


def _chaikin(p: np.ndarray, iterations: int) -> np.ndarray:
    """Corner cutting: grid steps become gentle curves; the ends stay fixed."""
    for _ in range(iterations):
        if len(p) < 3:
            break
        q = 0.75 * p[:-1] + 0.25 * p[1:]
        r = 0.25 * p[:-1] + 0.75 * p[1:]
        p = np.vstack([p[:1], np.column_stack([q, r]).reshape(-1, 2), p[-1:]])
    return p

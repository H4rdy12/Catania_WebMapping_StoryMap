"""Build the route-finding graph for the web map's journey planner.

Reads the transport network the world build wrote (roads, waterways, crossings,
ports, settlements) plus the height map, and writes one small JSON file the
browser searches with A*:

    web/public/tiles/routing.json

Usage:
    python pipeline/build_routing.py

What it does:
  1. Joins every road section and waterway at shared end points (within 30 m)
     into one graph of junctions (nodes) and links (edges).
  2. Joins loose ends: a path or road ending partway along another road (a
     T-junction) splits that road there, and a waterway end that touches no
     road is linked by a short walk ("quay") to the nearest point on a road
     (up to 1.5 km).
  3. Measures each link's climb and descent in both directions from the height
     map (sampled every 50 m), so travel times can follow the terrain.
  4. Attaches the bridges, fords, footbridges, stepping stones and ferry
     crossings on each link, and the settlement and port at each junction.

Travel speeds are NOT baked in: the browser works them out, so they can be
tuned without rebuilding (web/src/directions/catan-directions.js).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import rasterio

ROOT = Path(__file__).resolve().parents[1]
WORLD = ROOT / "data" / "world"
DEM = ROOT / "data" / "terrain" / "dem.tif"
OUT = ROOT / "web" / "public" / "tiles" / "routing.json"

R = 6378137.0
SNAP_M = 30.0          # end points closer than this are one junction
QUAY_MAX_M = 1500.0    # longest walk from a quay to the road network
SAMPLE_M = 50.0        # height sampling interval along each link
SIMPLIFY_M = 12.0      # geometry kept for drawing the route


def to_m(lon: float, lat: float) -> tuple[float, float]:
    """lng/lat -> Web Mercator metres (the height map's CRS)."""
    x = R * math.radians(lon)
    y = R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


def ground_m(a, b) -> float:
    """True ground distance in metres between two lng/lat points (small-area approximation)."""
    lat = math.radians((a[1] + b[1]) / 2)
    dx = math.radians(b[0] - a[0]) * math.cos(lat) * R
    dy = math.radians(b[1] - a[1]) * R
    return math.hypot(dx, dy)


def line_m(coords) -> float:
    return sum(ground_m(coords[i], coords[i + 1]) for i in range(len(coords) - 1))


def rdp(points, tol_m):
    """Douglas-Peucker simplification in metres (keeps first and last point)."""
    if len(points) < 3:
        return list(points)
    a, b = points[0], points[-1]
    ax, ay = to_m(*a)
    bx, by = to_m(*b)
    L = math.hypot(bx - ax, by - ay) or 1.0
    best, idx = -1.0, 0
    for i in range(1, len(points) - 1):
        px, py = to_m(*points[i])
        d = abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / L
        if d > best:
            best, idx = d, i
    if best > tol_m:
        left = rdp(points[: idx + 1], tol_m)
        return left[:-1] + rdp(points[idx:], tol_m)
    return [a, b]


class HeightMap:
    def __init__(self, path: Path):
        self.ds = rasterio.open(path)
        self.band = self.ds.read(1)

    def at(self, lon: float, lat: float) -> float:
        x, y = to_m(lon, lat)
        row, col = self.ds.index(x, y)
        row = min(max(row, 0), self.band.shape[0] - 1)
        col = min(max(col, 0), self.band.shape[1] - 1)
        return float(self.band[row, col])

    def profile(self, coords) -> tuple[float, float, float]:
        """(climb a->b, descent a->b, steepest grade %) along a line."""
        pts = [coords[0]]
        for i in range(len(coords) - 1):
            a, b = coords[i], coords[i + 1]
            n = max(1, int(ground_m(a, b) // SAMPLE_M))
            pts += [(a[0] + (b[0] - a[0]) * t / n, a[1] + (b[1] - a[1]) * t / n) for t in range(1, n + 1)]
        h = np.array([max(self.at(*p), 0.0) for p in pts])
        # light smoothing so 50 m pixel noise doesn't add phantom climbing
        if len(h) >= 5:
            h = np.convolve(np.pad(h, 2, mode="edge"), np.ones(5) / 5, mode="valid")
        dh = np.diff(h)
        up, down = float(dh[dh > 0].sum()), float(-dh[dh < 0].sum())
        steps = np.array([ground_m(pts[i], pts[i + 1]) for i in range(len(pts) - 1)])
        grade = float(np.max(np.abs(dh) / np.maximum(steps, 1.0)) * 100) if len(dh) else 0.0
        return up, down, grade


class NodeIndex:
    """Clusters points closer than SNAP_M into one junction."""

    def __init__(self):
        self.coords: list[tuple[float, float]] = []
        self.grid: dict[tuple[int, int], list[int]] = defaultdict(list)

    def _cell(self, lon, lat):
        x, y = to_m(lon, lat)
        return int(x // 100), int(y // 100)

    def get(self, lon: float, lat: float) -> int:
        cx, cy = self._cell(lon, lat)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self.grid[(cx + dx, cy + dy)]:
                    if ground_m(self.coords[i], (lon, lat)) <= SNAP_M:
                        return i
        self.coords.append((lon, lat))
        self.grid[(cx, cy)].append(len(self.coords) - 1)
        return len(self.coords) - 1


def load(name):
    return json.loads((WORLD / name).read_text())


def build() -> dict:
    roads = [f for f in load("roads.geojson")["features"] if f["geometry"]["type"] == "LineString"]
    water = [f for f in load("waterways.geojson")["features"] if f["geometry"]["type"] == "LineString"]
    crossings = load("crossings.geojson")["features"]
    ports = load("ports.geojson")["features"]
    settlements = load("settlements.geojson")["features"]
    hm = HeightMap(DEM)

    # --- 1. loose ends: T-junctions onto a road, and quays ----------------------
    # A line end that meets no other line end either touches a road partway
    # along a section (a T-junction: split that road there) or, for a waterway,
    # is linked to the nearest point on a road by a short walk (a quay).
    probe = NodeIndex()
    ends = defaultdict(list)  # junction -> [(kind of line, line index, which end)]
    for i, f in enumerate(roads):
        c = f["geometry"]["coordinates"]
        ends[probe.get(*c[0])].append(("road", i, 0))
        ends[probe.get(*c[-1])].append(("road", i, -1))
    for i, f in enumerate(water):
        c = f["geometry"]["coordinates"]
        ends[probe.get(*c[0])].append(("water", i, 0))
        ends[probe.get(*c[-1])].append(("water", i, -1))
    road_nodes = {n for n, es in ends.items() if any(k == "road" for k, _, _ in es)}

    segs = []  # every road segment: (section, segment index, a, b)
    for si, f in enumerate(roads):
        c = f["geometry"]["coordinates"]
        segs += [(si, j, c[j], c[j + 1]) for j in range(len(c) - 1)]

    def nearest_on_roads(p, skip=None):
        """Nearest point on any road segment: (distance m, section, segment, point)."""
        px, py = to_m(*p)
        best = (float("inf"), None, None, None)
        for si, j, a, b in segs:
            if si == skip:
                continue
            ax, ay = to_m(*a)
            bx, by = to_m(*b)
            vx, vy = bx - ax, by - ay
            L2 = vx * vx + vy * vy or 1.0
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / L2))
            q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            d = ground_m(p, q)
            if d < best[0]:
                best = (d, si, j, q)
        return best

    splits: dict[int, list[tuple[int, tuple[float, float]]]] = defaultdict(list)
    quays = []  # (water end, point on road)
    for n, es in ends.items():
        p = probe.coords[n]
        lines = {(k, li) for k, li, _ in es}
        if n not in road_nodes and any(k == "water" for k, _ in lines):
            # a quay: water meets no road here, walk to the nearest road
            d, si, j, q = nearest_on_roads(p)
            if si is not None and d <= QUAY_MAX_M:
                splits[si].append((j, q))
                quays.append((p, q))
            continue
        if len(lines) > 1:
            continue  # already a junction of two or more lines
        _, li = next(iter(lines))  # a loose road end (or both ends of one loop)
        d, si, j, q = nearest_on_roads(p, skip=li)
        if si is not None and d <= 2 * SNAP_M:
            splits[si].append((j, q))  # T-junction: the end joins this road at q
            if d > SNAP_M:
                quays.append((p, q))

    # --- 2. the graph ----------------------------------------------------------
    nodes = NodeIndex()
    edges = []
    coords_out: list[float] = []

    def add_edge(line, kind, cls, source_id=None, extra=None):
        a, b = nodes.get(*line[0]), nodes.get(*line[-1])
        if a == b and len(line) < 3:
            return
        up, down, grade = hm.profile(line)
        geom = rdp([tuple(p) for p in line], SIMPLIFY_M)
        start = len(coords_out) // 2
        for lon, lat in geom:
            coords_out.extend((round(lon, 5), round(lat, 5)))
        e = {
            "a": a, "b": b, "k": kind, "cl": cls,
            "m": round(line_m(line)), "up": round(up), "dn": round(down), "g": round(grade, 1),
            "s": [start, len(geom)],
        }
        if source_id:
            e["id"] = source_id
        if extra:
            e.update(extra)
        edges.append(e)

    for si, f in enumerate(roads):
        c = [tuple(x) for x in f["geometry"]["coordinates"]]
        p = f["properties"]
        # insert each split point into its segment, then cut the line there
        ins = defaultdict(list)
        for j, q in splits.get(si, ()):
            ins[j].append(q)
        line, cut_at = [c[0]], []
        for j in range(len(c) - 1):
            for q in sorted(ins.get(j, ()), key=lambda q: ground_m(c[j], q)):
                if ground_m(q, line[-1]) > 1.0:
                    line.append(q)
                cut_at.append(len(line) - 1)
            if ground_m(c[j + 1], line[-1]) > 1.0:
                line.append(c[j + 1])
        cuts = sorted({0, len(line) - 1, *[k for k in cut_at if 0 < k < len(line) - 1]})
        for i in range(len(cuts) - 1):
            add_edge(line[cuts[i]: cuts[i + 1] + 1], p.get("kind") or p["class"], p["class"], p["id"])

    for f in water:
        p = f["properties"]
        add_edge(f["geometry"]["coordinates"], p["kind"], "water", p["id"])

    for p, c in quays:
        add_edge([p, c], "quay", "quay")

    # --- 3. crossings onto the edge of their section nearest to them ----------
    by_section = defaultdict(list)
    for i, e in enumerate(edges):
        if "id" in e:
            by_section[e["id"]].append(i)
    for f in crossings:
        p = f["properties"]
        cands = by_section.get(p.get("section"), [])
        if not cands:
            continue
        pt = f["geometry"]["coordinates"]

        def dist(i, pt=pt):
            s, n = edges[i]["s"]
            return min(ground_m(pt, (coords_out[2 * j], coords_out[2 * j + 1])) for j in range(s, s + n))

        i = min(cands, key=dist)
        edges[i].setdefault("x", []).append([p["kind"], round(p.get("river_catchment_km2") or 0)])

    # --- 4. names: settlements and ports at junctions -------------------------
    degree = defaultdict(int)
    for e in edges:
        degree[e["a"]] += 1
        degree[e["b"]] += 1

    def nearest_node(pt, max_m):
        best = min(degree, key=lambda n: ground_m(pt, nodes.coords[n]))
        return best if ground_m(pt, nodes.coords[best]) <= max_m else None

    port_by_town = {f["properties"].get("town"): f["properties"].get("ratio") for f in ports}
    places = []
    for f in settlements:
        p = f["properties"]
        pt = f["geometry"]["coordinates"]
        n = nearest_node(pt, 2500)
        if n is None:
            continue
        places.append({
            "name": p["name"], "tier": p.get("tier"), "node": n,
            "lng": round(pt[0], 5), "lat": round(pt[1], 5),
            **({"port": port_by_town[p["name"]]} if p["name"] in port_by_town else {}),
        })

    used = sorted(degree)
    return {
        "v": 1,
        "note": "Built by pipeline/build_routing.py. Distances and climbs in metres; speeds are set in the browser.",
        "nodes": [[round(nodes.coords[i][0], 5), round(nodes.coords[i][1], 5)] if i in degree else None
                  for i in range(len(nodes.coords))],
        "edges": edges,
        "coords": coords_out,
        "places": places,
        "stats": {"nodes": len(used), "edges": len(edges), "quays": len(quays)},
    }


def components(graph: dict) -> list[set[int]]:
    adj = defaultdict(set)
    for e in graph["edges"]:
        adj[e["a"]].add(e["b"])
        adj[e["b"]].add(e["a"])
    seen, comps = set(), []
    for n in adj:
        if n in seen:
            continue
        stack, comp = [n], set()
        while stack:
            m = stack.pop()
            if m in comp:
                continue
            comp.add(m)
            stack.extend(adj[m] - comp)
        seen |= comp
        comps.append(comp)
    return sorted(comps, key=len, reverse=True)


def main():
    graph = build()
    comps = components(graph)
    graph["stats"]["largest_component"] = len(comps[0])
    graph["stats"]["components"] = len(comps)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(graph, separators=(",", ":")))
    s = graph["stats"]
    print(f"routing.json: {s['nodes']} junctions, {s['edges']} links, {s['quays']} quays, "
          f"{len(graph['places'])} places; largest connected part {s['largest_component']} junctions "
          f"of {s['nodes']} ({s['components']} parts); {OUT.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()

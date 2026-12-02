"""Generate the world: hex board -> terrain -> one GeoJSON file per layer.

Usage:
    python pipeline/build_world.py                     # uses config/world.yml
    python pipeline/build_world.py --config my.yml

Outputs:
    data/terrain/dem.tif        height map (GeoTIFF, EPSG:3857, metres) - open it in QGIS
    data/world/
        hexes.geojson           the underlying hex board (zone/terrain)
        regions.geojson         softened, organic regions with terrain/name
        land.geojson            land polygons traced from the height map (island + islets)
        coast_bands.geojson     concentric lines offshore, the classic coastal look
        bathymetry.geojson      depth contours in the sea
        rivers.geojson          rivers and streams with Strahler order (flow downhill to the sea)
        lakes.geojson           lakes where hollows in the terrain fill with water
        contours.geojson        height contours on land (every 100 m, index every 500 m)
        world_edge.geojson      the edge-of-the-world bands, west and east
        ports.geojson           3:1 and 2:1 ports, on the coast beside their harbour village
        settlements.geojson     cities and settlements with their building programme
        footprints.geojson      the area each town will occupy (for the town plans)
        roads.geojson           land routes in four tiers (kings_road, major_road, minor_road, path),
                                as named sections between junctions, towns, landings and summits
        crossings.geojson       bridges, fords, footbridges, stepping stones and ferry crossings
        waterways.geojson       river boat routes and lake ferries
        stops.geojson           river docks, ferry landings and summits
        routes.json             the routes each section belongs to (for naming whole routes)
        region_borders.geojson  borders between regions (not along the coast)
        labels.geojson          island, region, sea and world-edge labels
        meta.json               bounds/centre/zooms for the web app, plus `sheet`: the printed
                                map's extent, cut at the inner edge of the edge-of-the-world bands
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import yaml
from shapely.geometry import MultiPolygon, Point, box
from shapely.ops import linemerge, polylabel, unary_union

from worldgen.board import build_board
from worldgen.export import feature, lonlat_to_merc, to_wgs84, write_layer
from worldgen.hexgrid import hex_center, hex_polygon
from worldgen.hydrology import run_hydrology
from worldgen.ports import plan_ports, plan_sea_lanes
from worldgen.roads import plan_network
from worldgen.rotate import rotate_geom, rotate_point, rotate_terrain
from worldgen.settlements import level_sites, plan_settlements
from worldgen.terrain import build_terrain, write_geotiff
from worldgen.vectorize import contour_lines, land_polygons, main_part, region_polygons

ROOT = Path(__file__).resolve().parent.parent
COAST_BAND_DISTANCES_M = [1200, 3500, 7000]
BATHYMETRY_LEVELS_M = [-10, -50, -150]
CONTOUR_STEP_M = 100
INDEX_CONTOUR_EVERY_M = 500


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "world.yml")
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--settlements", type=Path, default=ROOT / "config" / "settlements.yml")
    args = parser.parse_args()
    out_world = args.data / "world"
    started = time.time()

    def step(msg: str) -> None:
        print(f"[{time.time() - started:5.1f}s] {msg}", flush=True)

    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    board = build_board(cfg)
    size = cfg["hex"]["size_m"]
    origin = lonlat_to_merc(cfg["origin"]["lon"], cfg["origin"]["lat"])
    mz = cfg["minzoom"]
    resources = cfg["resources"]

    def centre(h) -> Point:
        x, y = hex_center(h, size)
        return Point(origin[0] + x, origin[1] + y)

    polys = {h: hex_polygon(h, size, origin) for h in board.cells}

    # --- terrain ---------------------------------------------------------------
    step("generating height map (the slow bit)")
    terrain = build_terrain(board, cfg, origin)
    step("rivers, lakes and valley erosion")
    hydro = run_hydrology(terrain, cfg)
    step(f"{len(hydro.rivers)} river segments, {len(hydro.lakes)} lakes")
    def port_label(p):
        return p.ratio if p.kind == "generic" else f"{p.ratio} {p.kind.title()}"

    # Catan ports: roughly between their sea hex and the land hex they serve.
    port_guesses = []
    for p in board.ports:
        sea_pt, land_pt = centre(p.sea_hex), centre(p.land_hex)
        port_guesses.append((sea_pt.x + (land_pt.x - sea_pt.x) * 0.4, sea_pt.y + (land_pt.y - sea_pt.y) * 0.4,
                             port_label(p)))

    step("finding sites for cities and settlements")
    scfg = yaml.safe_load(args.settlements.read_text(encoding="utf-8"))
    sites = plan_settlements(terrain, hydro, board, cfg, scfg, port_guesses)
    level_sites(terrain, sites, strength=0.85)
    n_city = sum(s.kind == "city" for s in sites)
    step(f"{n_city} cities, {len(sites) - n_city} settlements; ground levelled under each")

    step("finding natural harbours")
    known = {s.id for s in sites}
    ports = plan_ports(terrain, hydro, sites, cfg, scfg)
    level_sites(terrain, [s for s in sites if s.id not in known], strength=0.85)  # new harbour villages
    n_harbours = sum(p["kind"] == "harbour" for p in ports)
    step(f"{len(ports)} ports: {len(ports) - n_harbours} Catan trade ports + {n_harbours} natural harbours")

    step("routing the transport network (roads, lanes, paths, boats and ferries)")
    roads = plan_network(terrain, hydro, sites, scfg["roads"])
    by_class = {}
    for _, p in roads.sections:
        by_class[p["class"]] = by_class.get(p["class"], 0) + 1
    sea_lanes = plan_sea_lanes(terrain, hydro, ports, origin, scfg)
    roads.waterways += sea_lanes
    roads.routes.append({"id": "route_coastal_lanes", "class": "water", "kind": "sea_lane", "name": None,
                         "from": None, "to": None})
    step(f"{len(sea_lanes)} coastal sea lanes between ports")
    step(f"{len(roads.sections)} sections {by_class}, {len(roads.waterways)} waterways, "
         f"{len(roads.crossings)} crossings, {len(roads.stops)} stops")

    # --- optional: turn the finished island (same world, facing a different way) --------
    turns = int(cfg.get("rotate_quarter_turns", 0)) % 4
    if turns:
        rotate_terrain(terrain, origin, turns)
        hydro.rivers = [(rotate_geom(g, origin, turns), p) for g, p in hydro.rivers]
        hydro.lakes = [(rotate_geom(g, origin, turns), p) for g, p in hydro.lakes]
        roads.sections = [(rotate_geom(g, origin, turns), p) for g, p in roads.sections]
        roads.crossings = [(rotate_geom(g, origin, turns), p) for g, p in roads.crossings]
        roads.waterways = [(rotate_geom(g, origin, turns), p) for g, p in roads.waterways]
        roads.stops = [(rotate_geom(g, origin, turns), p) for g, p in roads.stops]
        for site in sites:
            site.x, site.y = rotate_point(site.x, site.y, origin, turns)
        port_guesses = [(*rotate_point(x, y, origin, turns), label) for x, y, label in port_guesses]
        island_hexes = [h for h, c in board.cells.items() if c.zone in ("land", "sea")]
        for h in island_hexes:
            polys[h] = rotate_geom(polys[h], origin, turns)
        ring = unary_union([polys[h] for h in island_hexes]).buffer(-10)
        # Open-sea hexes stay on the original grid; drop any now overlapped by the turned board.
        dropped = {h for h, c in board.cells.items() if c.zone == "deep_sea" and polys[h].intersects(ring)}
        step(f"island rotated {90 * turns} degrees to the left")
    else:
        dropped = set()
    write_geotiff(terrain, args.data / "terrain" / "dem.tif")
    step(f"height map {terrain.shape[1]}x{terrain.shape[0]} px, "
         f"{terrain.elevation.min():.0f} to {terrain.elevation.max():.0f} m -> data/terrain/dem.tif")

    land_parts = land_polygons(terrain)
    land_geom = MultiPolygon(land_parts)
    step(f"coastline traced: {len(land_parts)} land polygons (1 island + islets)")

    regions_geom = region_polygons(terrain, land_geom)
    step(f"{len(regions_geom)} regions vectorised")

    # --- hexes (the board underneath) -----------------------------------------
    hexes = []
    for h, c in board.cells.items():
        if h in dropped:
            continue
        props = {"id": c.hex.id, "q": h.q, "r": h.r, "zone": c.zone}
        if c.zone == "land":
            props.update(terrain=c.terrain, resource=resources.get(c.terrain), name=c.name)
        if c.side:
            props["side"] = c.side
        hexes.append(feature(polys[h], props, mz["hexes"]))

    # --- regions and region labels ---------------------------------------------
    regions, labels = [], []
    for idx, geom in regions_geom.items():
        c = board.cells[terrain.land_sites[idx]]
        rid = f"region_{c.hex.q}_{c.hex.r}"
        regions.append(feature(geom, {
            "id": rid, "name": c.name, "terrain": c.terrain, "resource": resources.get(c.terrain),
            "story_id": None,
        }, mz["regions"]))
        anchor = polylabel(main_part(geom), tolerance=terrain.res * 2)
        labels.append(feature(anchor, {
            "id": f"label_{rid}", "name": c.name, "kind": "region", "terrain": c.terrain, "rank": 3,
        }, mz["labels_region"]))

    # Borders between regions only: the region outlines minus the coastline, so the
    # coast isn't drawn twice (and the 1 m coastline doesn't have a 50 m twin beside it).
    shared = linemerge(unary_union([g.boundary for g in regions_geom.values()]).difference(
        land_geom.boundary.buffer(terrain.res * 0.75)))
    shared = [shared] if shared.geom_type == "LineString" else list(getattr(shared, "geoms", []))
    region_borders = [feature(g, {"id": f"region_border_{i}"}, mz["region_borders"])
                      for i, g in enumerate(shared) if g.length > terrain.res]

    # --- land, coast bands, bathymetry, contours --------------------------------
    land = [feature(p, {"id": f"land_{i}", "kind": "island" if i == 0 else "islet",
                        "area_km2": round(p.area / 1e6, 2)},
                    mz["land"] if i == 0 else mz["islets"])
            for i, p in enumerate(land_parts)]

    coast_bands = []
    for i, dist in enumerate(COAST_BAND_DISTANCES_M):
        band = land_geom.buffer(dist).simplify(terrain.res).boundary
        coast_bands.append(feature(band, {"id": f"coast_band_{i}", "band": i, "distance_m": dist}, mz["coast_bands"]))

    bathymetry = []
    for level, lines in contour_lines(terrain, BATHYMETRY_LEVELS_M, smooth_px=3).items():
        for j, line in enumerate(lines):
            bathymetry.append(feature(line, {"id": f"bathy_{-level}_{j}", "depth": -level}, mz["bathymetry"]))

    top = float(terrain.elevation.max())
    levels = list(np.arange(CONTOUR_STEP_M, top, CONTOUR_STEP_M))
    contours = []
    for level, lines in contour_lines(terrain, levels).items():
        index = int(level) % INDEX_CONTOUR_EVERY_M == 0
        for j, line in enumerate(lines):
            contours.append(feature(line, {"id": f"contour_{int(level)}_{j}", "elevation": int(level), "index": index},
                                    mz["contours_index"] if index else mz["contours"]))
    step(f"{len(contours)} contour lines, {len(bathymetry)} depth lines")

    # --- rivers and lakes ---------------------------------------------------------
    # Main rivers appear first; each level of tributary appears as you zoom in.
    level_minzoom = {0: mz["rivers"], 1: mz["rivers"] + 2, 2: mz["rivers"] + 3, 3: mz["rivers"] + 4}
    rivers = [feature(line, props, level_minzoom[props["level"]]) for line, props in hydro.rivers]
    lakes = [feature(poly, props, mz["lakes"] if props["area_km2"] >= 1 else mz["lakes"] + 2)
             for poly, props in hydro.lakes]

    # --- transport network: each tier appears one step further in -------------------------
    tier_zoom = {"kings_road": mz["kings_roads"], "major_road": mz["major_roads"],
                 "minor_road": mz["minor_roads"], "path": mz["paths"]}
    road_layer = [feature(line, props, tier_zoom[props["class"]]) for line, props in roads.sections]
    crossing_layer = [feature(pt, props, mz["crossings"]) for pt, props in roads.crossings]
    water_zoom = {"river_boat": mz["river_boats"], "lake_ferry": mz["lake_ferries"], "sea_lane": mz["sea_lanes"]}
    waterway_layer = [feature(line, props, water_zoom[props["kind"]]) for line, props in roads.waterways]
    stop_layer = [feature(pt, props, mz["stops"]) for pt, props in roads.stops]

    # --- world edge --------------------------------------------------------------
    world_edge, edge_geoms = [], {}
    for side in ("west", "east"):
        edge_geoms[side] = _clean_union([polys[c.hex] for c in board.zone("world_edge") if c.side == side])
        world_edge.append(feature(edge_geoms[side], {"id": f"world_edge_{side}", "side": side}, mz["world_edge"]))

    # --- ports: on the real coastline, nudged just offshore ------------------------
    coastline = land_parts[0].exterior
    # --- ports: on the coast beside their town ------------------------------------------------
    port_layer = []
    for p in ports:
        town = p["site"]
        anchor = Point(town.x, town.y)
        on_coast = coastline.interpolate(coastline.project(anchor))
        dx, dy = on_coast.x - anchor.x, on_coast.y - anchor.y
        norm = max((dx * dx + dy * dy) ** 0.5, 1.0)
        pt = Point(on_coast.x + dx / norm * 250, on_coast.y + dy / norm * 250)  # just offshore
        port_layer.append(feature(pt, {
            "id": p["id"], "kind": p["kind"], "ratio": p["ratio"], "resource": p["resource"],
            "label": p["label"], "town": town.name, "name": None, "story_id": None,
        }, mz["ports"]))

    # --- settlements, cities and their footprints ------------------------------------------
    settlements, footprints = [], []
    for s in sites:
        prog = s.programme
        props = {
            "id": s.id, "name": s.name, "kind": s.kind, "tier": s.tier, "faction": s.faction,
            "region": board.cells[terrain.land_sites[s.region]].name,
            "elevation_m": s.elevation_m, "water": s.water, "port": s.port,
            "homes": prog["homes"], "market_stalls": prog["market_stalls"],
            "rank": {"capital": 1, "walled_city": 2, "free_town": 3}.get(s.tier, 4),
            "score": round(s.score, 3), "radius_m": s.radius_m,
            "programme": json.dumps(prog),  # full building brief for the town-plan generator
            "story_id": None,
        }
        zoom = mz["cities"] if s.kind == "city" else mz["settlements"]
        settlements.append(feature(Point(s.x, s.y), props, zoom))
        footprints.append(feature(Point(s.x, s.y).buffer(s.radius_m, 32),
                                  {"id": f"footprint_{s.id}", "site": s.id, "kind": s.kind}, mz["footprints"]))

    # --- island, sea and edge labels ----------------------------------------------
    labels.append(feature(polylabel(land_parts[0], tolerance=terrain.res * 4),
                          {"id": "label_island", "name": cfg["name"], "kind": "island", "rank": 1},
                          mz["labels_island"]))
    sea_cells = sorted(board.zone("deep_sea"), key=lambda c: (c.hex.r, c.hex.q))
    for i, (name, cell) in enumerate(zip(board.sea_names, (sea_cells[len(sea_cells) // 6],
                                                           sea_cells[-len(sea_cells) // 6]))):
        labels.append(feature(centre(cell.hex), {"id": f"label_sea_{i}", "name": name, "kind": "sea", "rank": 2},
                              mz["labels_island"]))
    for side, rotate in (("west", -90), ("east", 90)):
        labels.append(feature(edge_geoms[side].centroid, {
            "id": f"label_edge_{side}", "name": "The Edge of the World", "kind": "world_edge",
            "rotate": rotate, "rank": 2,
        }, mz["labels_island"]))

    # --- write ----------------------------------------------------------------------
    layers = {
        "hexes": hexes, "regions": regions, "land": land, "coast_bands": coast_bands,
        "rivers": rivers, "lakes": lakes,
        "bathymetry": bathymetry, "contours": contours, "world_edge": world_edge,
        "ports": port_layer, "labels": labels, "region_borders": region_borders,
        "settlements": settlements, "footprints": footprints,
        "roads": road_layer, "crossings": crossing_layer, "waterways": waterway_layer, "stops": stop_layer,
    }
    for old in out_world.glob("*.geojson"):  # drop layers that no longer exist
        if old.stem not in layers:
            old.unlink()
    for name, feats in layers.items():
        write_layer(out_world / f"{name}.geojson", feats)

    all_geom = unary_union(list(polys.values()))
    minx, miny, maxx, maxy = to_wgs84(all_geom.envelope).bounds
    # The printed map stops at the edge of the world: west and east where the
    # edge bands begin, north and south at the board's own edge.
    sheet_w = to_wgs84(Point(sheet_inner_x(edge_geoms["west"], "west"), 0)).x
    sheet_e = to_wgs84(Point(sheet_inner_x(edge_geoms["east"], "east"), 0)).x
    centre_ll = to_wgs84(land_parts[0].centroid)
    tminx, tminy, tmaxx, tmaxy = to_wgs84(box(*terrain.bounds)).bounds
    meta = {
        "name": cfg["name"],
        "seed": cfg["seed"],
        "bounds": [minx, miny, maxx, maxy],
        "sheet": [sheet_w, miny, sheet_e, maxy],
        "center": [centre_ll.x, centre_ll.y],
        "minzoom": 6,
        "maxzoom": 16,
        "terrain": {
            "bounds": [tminx, tminy, tmaxx, tmaxy],
            "resolution_m": terrain.res,
            "min_m": round(float(terrain.elevation.min()), 1),
            "max_m": round(top, 1),
        },
        "layers": sorted(layers),
    }
    args.data.joinpath("world").mkdir(parents=True, exist_ok=True)
    # Routes (named as a whole later, e.g. "the King's Road from X to Y"); sections reference them.
    (out_world / "routes.json").write_text(json.dumps(roads.routes, indent=2) + "\n", encoding="utf-8")
    (out_world / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    counts = ", ".join(f"{k}={len(v)}" for k, v in layers.items())
    step(f"wrote {len(layers)} layers to data/world: {counts}")


def sheet_inner_x(band, side: str, samples: int = 4000) -> float:
    """Where the map's paper edge goes on one side: the furthest the
    edge-of-the-world band reaches in towards the island.

    The band's inner boundary is a hex sawtooth. Cutting the paper at the tips of
    the teeth leaves the whole band off the map, so none of it shows on the paper;
    the half-hexes of sea between the teeth go with it. The top and bottom tenth
    are skipped, where the band ends in hex points.
    """
    minx, miny, maxx, maxy = band.bounds
    trim = (maxy - miny) * 0.1
    ys = np.linspace(miny + trim, maxy - trim, samples)
    reach = []
    for y in ys:
        hit = band.intersection(box(minx - 1, y - 1e-9, maxx + 1, y + 1e-9))
        if hit.is_empty:
            continue
        reach.append(hit.bounds[2] if side == "west" else hit.bounds[0])
    if not reach:
        return maxx if side == "west" else minx
    return max(reach) if side == "west" else min(reach)


def _clean_union(geoms):
    """Dissolve touching polygons and remove hairline slivers between them."""
    return unary_union(geoms).buffer(1).buffer(-1)


if __name__ == "__main__":
    main()

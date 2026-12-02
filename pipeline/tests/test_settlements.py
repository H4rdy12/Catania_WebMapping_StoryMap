"""Checks the settlement rules on a coarse world (fast). Run with: make test"""

import copy
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
import yaml

from worldgen.board import build_board
from worldgen.export import lonlat_to_merc
from worldgen.hexgrid import hex_center
from worldgen.hydrology import run_hydrology
from worldgen.settlements import plan_settlements

ROOT = Path(__file__).resolve().parents[2]
CONFIG = yaml.safe_load((ROOT / "config" / "world.yml").read_text())
SETTLEMENTS = yaml.safe_load((ROOT / "config" / "settlements.yml").read_text())


@pytest.fixture(scope="module")
def world():
    from worldgen.terrain import build_terrain

    cfg = copy.deepcopy(CONFIG)
    cfg["terrain"]["resolution_m"] = 250
    cfg["hydrology"]["coarse_factor"] = 2
    board = build_board(cfg)
    origin = lonlat_to_merc(0, 0)
    terrain = build_terrain(board, cfg, origin)
    hydro = run_hydrology(terrain, cfg)
    size = cfg["hex"]["size_m"]
    ports = []
    for p in board.ports:
        sx, sy = hex_center(p.sea_hex, size)
        lx, ly = hex_center(p.land_hex, size)
        ports.append((origin[0] + sx + (lx - sx) * 0.4, origin[1] + sy + (ly - sy) * 0.4, p.kind))
    sites = plan_settlements(terrain, hydro, board, cfg, SETTLEMENTS, ports)
    return terrain, board, sites, hydro


def test_every_region_has_at_least_three_settlements(world):
    terrain, _, sites, _ = world
    per_region = Counter(s.region for s in sites if s.kind == "settlement")
    assert len(per_region) == len(terrain.land_sites)
    assert min(per_region.values()) >= SETTLEMENTS["settlement"]["min_per_region"]


def test_every_faction_has_a_city_but_not_every_region(world):
    terrain, _, sites, _ = world
    cities = [s for s in sites if s.kind == "city"]
    assert {s.faction for s in cities} == set(terrain.land_terrain)
    assert len({s.region for s in cities}) < len(terrain.land_sites)
    assert sum(s.tier == "capital" for s in cities) == 1


def test_settlement_programme(world):
    _, _, sites, _ = world
    for s in (s for s in sites if s.kind == "settlement"):
        p = s.programme
        assert p["homes"] >= 30 and p["market_stalls"] >= 5
        for b in ("tavern", "church", "stables", "smithy", "doctor", "square_with_well", "market"):
            assert b in p["buildings"]


def test_city_programme(world):
    _, _, sites, _ = world
    for s in (s for s in sites if s.kind == "city"):
        p = s.programme
        assert p["homes"] >= 200 and 0 < p["derelict_homes"] < p["homes"]
        assert p["walls"] and p["gates"] >= 2 and p["seat"] in ("palace", "castle", "estate")
        assert p["taverns"] >= 1 and p["betting_shops"] >= 1 and p["distilleries"] >= 1 and p["guilds"]
        for b in ("library", "university", "grand_market", "barracks"):
            assert b in p["buildings"]


def test_every_port_has_a_harbour_village(world):
    _, board, sites, _ = world
    assert sum(1 for s in sites if s.port) == len(board.ports)


def test_roads_connect_every_town_in_one_network(world):
    from worldgen.roads import plan_network

    terrain, _, sites, hydro = world
    net = plan_network(terrain, hydro, sites, SETTLEMENTS["roads"])
    ends = {p["from_name"] for _, p in net.sections} | {p["to_name"] for _, p in net.sections}
    assert {s.name for s in sites} <= ends  # every town is a stop on the network
    # One connected network (union-find over section end nodes).
    parent = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for _, p in net.sections:
        if p["from_node"]:  # lakeside loops are drawn directly and have no nodes
            parent[find(p["from_node"])] = find(p["to_node"])
    assert len({find(n) for n in list(parent)}) == 1
    # Every section can be named later, and cities are joined by king's roads.
    assert all("name" in p and p["id"] for _, p in net.sections)
    assert any(p["class"] == "kings_road" for _, p in net.sections)


def test_transport_hierarchy(world):
    from worldgen.roads import CLASS_RANK, plan_network

    terrain, _, sites, hydro = world
    net = plan_network(terrain, hydro, sites, SETTLEMENTS["roads"])
    classes = {p["class"] for _, p in net.sections}
    assert {"kings_road", "major_road", "path"} <= classes <= set(CLASS_RANK)
    kinds = {p["kind"] for _, p in net.sections}
    assert {"mountain_trail", "desert_trail"} <= kinds
    # Lanes never climb as steeply as paths may; roads keep under their limit where possible.
    lanes = [p for _, p in net.sections if p["class"] == "minor_road"]
    assert all(p["max_grade_pct"] < 30 for p in lanes)
    # Crossing types follow the tier: only paths take ferries, only roads/lanes have bridges or fords.
    for _, c in net.crossings:
        if c["kind"] in ("bridge", "ford"):
            assert c["route_class"] != "path"
        else:
            assert c["route_class"] == "path"
    # Water transport has stops, and every stop and route can be named.
    assert all("name" in p for _, p in net.waterways + net.stops + net.crossings)


def test_ports_and_sea_lanes(world):
    from worldgen.ports import plan_ports, plan_sea_lanes

    terrain, board, sites, hydro = world
    sites = list(sites)
    ports = plan_ports(terrain, hydro, sites, CONFIG, SETTLEMENTS)
    trade = [p for p in ports if p["kind"] == "trade_port"]
    harbours = [p for p in ports if p["kind"] == "harbour"]
    assert len(trade) == len(board.ports)
    assert all(p["site"].port == "harbour" for p in harbours)  # (the coarse test grid is too blunt for coves)
    # Ports are spread out, and every port has a town.
    for i, a in enumerate(ports):
        assert a["site"].name
        for b in ports[i + 1:]:
            assert np.hypot(a["site"].x - b["site"].x, a["site"].y - b["site"].y) >= 1000
    lanes = plan_sea_lanes(terrain, hydro, ports, lonlat_to_merc(0, 0), SETTLEMENTS)
    assert len(lanes) >= len(ports) - 2  # a ring round the coast (a few may be cut off)
    assert all(p["name"] is None for _, p in lanes)

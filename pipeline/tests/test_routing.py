"""Checks for the journey planner's routing graph. Run with: make test"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    not (ROOT / "data" / "world" / "roads.geojson").exists() or not (ROOT / "data" / "terrain" / "dem.tif").exists(),
    reason="run `make data` first",
)


@pytest.fixture(scope="module")
def graph():
    import build_routing

    g = build_routing.build()
    g["_components"] = build_routing.components(g)
    return g


def test_network_is_one_piece(graph):
    main = graph["_components"][0]
    assert len(main) >= 0.9 * graph["stats"]["nodes"]


def test_every_settlement_can_be_reached(graph):
    main = graph["_components"][0]
    assert graph["places"], "no settlements matched to the network"
    assert all(p["node"] in main for p in graph["places"])


def test_sea_lanes_join_the_land(graph):
    main = graph["_components"][0]
    lanes = [e for e in graph["edges"] if e["k"] == "sea_lane"]
    assert lanes and all(e["a"] in main and e["b"] in main for e in lanes)


def test_links_are_measured(graph):
    for e in graph["edges"]:
        assert e["m"] > 0 and e["up"] >= 0 and e["dn"] >= 0
        start, n = e["s"]
        assert n >= 2 and 2 * (start + n) <= len(graph["coords"])

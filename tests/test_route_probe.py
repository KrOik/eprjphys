"""Snapshot line replacement, geometry guards and actual bridge transport."""

import math
from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardGeometry, BoardOutline, CopperPolygon, StackupLayer, TraceSegment
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.route_probe import route_probe
from test_bridge_v03 import _post_json, _serve

CATALOG = {"catalog": True, "unit": "mm"}


@pytest.fixture
def board():
    rect = ((-1, -2), (12, -2), (12, 4), (-1, 4))
    slot = ((4, -1), (6, -1), (6, 1), (4, 1))
    return BoardGeometry(
        "test",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.0003, material="FR4", permittivity=4.3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        traces=[TraceSegment("P", "Top", (0, 0), (10, 0), 0.2)],
        polygons=[CopperPolygon("GND", "Bot", rect, (slot,))],
        outline=BoardOutline(rect),
    )


def probe(board, **kw):
    item = route_probe(board, CATALOG)["lines"][0]
    return route_probe(board, dict(item, unit="mm", assume_copper=False) | kw)


def test_strip_and_reference_hole(board):
    r = probe(board, width_mm=0.4, points_mm=[[0, 0], [5, 2], [10, 0]])
    ref = 1.7241e-8 * 0.01 / (0.0002 * 35e-6) * 1000
    assert r["before"]["r_mohm"] == pytest.approx(ref)
    assert r["before"]["gnd_polygon_fraction"] == pytest.approx(0.8)
    assert r["after"]["gnd_polygon_fraction"] == pytest.approx(1)
    assert r["after"]["r_mohm"] == pytest.approx(ref * math.sqrt(29) / 10)
    assert r["after"]["ideal_microstrip_ohm"] < r["before"]["ideal_microstrip_ohm"]
    assert board.traces[0].width_mm == 0.2
    board.polygons = []
    assert probe(board)["before"]["gnd_polygon_fraction"] is None


@pytest.mark.parametrize(
    "bad",
    [
        dict(index=True),
        dict(net="absent"),
        dict(unit="mil"),
        dict(layer="Bot"),
        dict(width_mm=0),
        dict(width_mm=math.nan),
        dict(assume_copper=1),
        dict(points_mm=[[0, 0], [None, 0]]),
        dict(points_mm=[[0, 0]] * 33),
        dict(write=True),
    ],
)
def test_reject(board, bad):
    with pytest.raises(ValueError):
        probe(board, **bad)


@pytest.mark.parametrize(
    "points,status",
    [
        ([], "incomplete"),
        ([[0, 0]], "incomplete"),
        ([[0, 0], [9, 0]], "disconnected"),
        ([[1, 0], [10, 0]], "disconnected"),
        ([[0, 0], [0, 0], [10, 0]], "incomplete"),
        ([[0, 0], [11, 0], [10, 0]], "incomplete"),
        ([[0, 0], [6, 5], [10, 0]], "outside"),
    ],
)
def test_no_old_metrics(board, points, status):
    r = probe(board, points_mm=points)
    assert r["status"] == status and "after" not in r and "before" not in r


def test_evidence(board):
    top = board.stackup[0]
    for rec in [("cu", None), ("cu", 1e-5), ("Al", 35e-6)]:
        board.stackup[0] = replace(top, foil_record=rec)
        assert probe(board, assume_copper=True)["status"] == "unknown"
    board.stackup[0] = replace(top, foil_record=("-", 35e-6))
    assert probe(board)["status"] == "unknown"
    assert probe(board, assume_copper=True)["assumed_material"]
    board.traces[0] = replace(board.traces[0], is_arc=True)
    assert route_probe(board, CATALOG)["lines"] == []


@pytest.mark.integration
def test_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        status, meta = _post_json(url + "/api/v1/inspect", {"sample": "builtin"})
        assert status == 200
        endpoint = url + "/api/v1/impedance"
        base = dict(
            board_token=meta["board_token"], geometry_hash=meta["geometry_hash"], revision=1
        )
        status, r = _post_json(endpoint, dict(base, route_probe=CATALOG))
        assert status == 200
        item = next(t for t in r["route_probe"]["lines"] if t["index"] == 11)
        req = dict(item, unit="mm", assume_copper=True, width_mm=0.3)
        status, r = _post_json(endpoint, dict(base, revision=2, route_probe=req))
        assert status == 200 and r["revision"] == 2
        assert verify_structured_dict(r).surface == "ext_ui"
        assert r["route_probe"]["status"] == "partial" and "after" not in r["route_probe"]
        req["width_mm"] = 0.8
        status, r = _post_json(endpoint, dict(base, revision=3, route_probe=req))
        assert status == 200
        assert r["route_probe"]["before"]["r_mohm"] == pytest.approx(3.94547)
        assert r["route_probe"]["after"]["r_mohm"] == pytest.approx(2.88118)
        for change in (dict(geometry_hash="stale"), dict(revision=False), dict(nets=[])):
            assert _post_json(endpoint, dict(base, route_probe=req) | change)[0] == 400
        _, r = _post_json(endpoint, dict(base, revision=4, route_probe=CATALOG))
        assert next(t for t in r["route_probe"]["lines"] if t["index"] == 11) == item


def test_displaced_branch(board):
    board.traces.append(TraceSegment("P", "Top", (5, 0), (5, -1), 0.15))
    assert probe(board)["status"] == "estimate"
    r = probe(board, points_mm=[[0, 0], [5, 1], [10, 0]])
    assert r["status"] == "partial" and "after" not in r


def test_ground_not_own_reference(board):
    board.traces[0] = replace(board.traces[0], net="GND")
    r = probe(board)
    assert r["before"]["gnd_polygon_fraction"] is None
    assert r["before"]["ideal_microstrip_ohm"] is None

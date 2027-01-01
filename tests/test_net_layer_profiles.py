"""Copper-layer ranking, view metadata and real /inspect -> /analyze round trips."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pytest

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.net_layers import NetLayerStat, compute_board_net_layer_profiles
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.server.http_bridge import (
    CachedBoardEntry,
    _analysis_primary_layer,
    _build_heatmaps_payload,
    _build_heatmaps_payload_from_dicts,
    _build_rails_payload,
    _materialize_analysis_response,
    create_bridge_server,
)

TOP, INNER, BOTTOM = "TopLayer", "Inner1", "BottomLayer"


def _board():
    # Deliberately not in stack order. A dielectric must never become a candidate.
    return BoardGeometry(
        "fixture",
        stackup=[
            StackupLayer(BOTTOM, 6, "copper", 35e-6),
            StackupLayer("core", 3, "dielectric", 200e-6),
            StackupLayer(INNER, 4, "copper", 35e-6),
            StackupLayer(TOP, 1, "copper", 35e-6),
        ],
    )


def _trace(layer, length, width=1.0, net="VCC"):
    return TraceSegment(net, layer, (0, 0), (length, 0), width)


def test_single_layer_and_sparse_named_nets_ignore_degenerate_and_non_copper_records():
    board = _board()
    board.nets["EMPTY"] = NetInfo("EMPTY")
    board.traces = [
        TraceSegment("VCC", INNER, (0, 0), (3, 4), 0.25),
        _trace(INNER, 2, -0.2),
        _trace(BOTTOM, 1e-6),
        _trace(TOP, 0),
        _trace("core", 4),
        _trace(TOP, 20, net=""),
        _trace(TOP, 2, net="IO"),
    ]
    board.polygons = [CopperPolygon("VCC", TOP, ((0, 0), (0, 1), (0, 2)))]
    board.pours = [PourRegion("unfilled", "VCC", TOP, ((0, 0), (0, 10), (10, 0)))]
    board.pads = [Pad("U1", "1", "VCC", INNER, 0, 0, 2, 3)]
    profiles = compute_board_net_layer_profiles(board)
    assert set(profiles) == {"EMPTY", "VCC", "IO"}
    assert profiles["EMPTY"].primary_layer is None
    assert profiles["EMPTY"].layer_stats == ()
    assert profiles["IO"].primary_layer == TOP
    profile = profiles["VCC"]
    assert profile.primary_layer == INNER and profile.layer_count == 1
    assert profile.layer_stats == (NetLayerStat(INNER, 0, 2, 7, 1.25, 1, 6),)


def test_large_pour_beats_more_and_longer_traces_but_holes_can_change_the_winner():
    board = _board()
    # Outer ring open, hole closed; orientation is immaterial, as is EDA origin.
    x = 1_000_000_000
    outer = ((x, x), (x + 10, x), (x + 10, x + 8), (x, x + 8))
    hole = ((x + 1, x + 1), (x + 7, x + 1), (x + 7, x + 6), (x + 1, x + 6))
    board.polygons = [CopperPolygon("VCC", BOTTOM, outer, (hole + hole[:1],))]
    board.traces = [_trace(TOP, 8, 0.5)] * 4 + [_trace(BOTTOM, 1, 0.1)]
    profile = compute_board_net_layer_profiles(board)["VCC"]
    assert profile.primary_layer == BOTTOM
    assert profile.layer_stats[1].pour_area_mm2 == 50
    board.polygons = [CopperPolygon("VCC", BOTTOM, outer[::-1], (hole,))]
    board.traces.append(_trace(TOP, 44))
    assert compute_board_net_layer_profiles(board)["VCC"].primary_layer == TOP


@pytest.mark.parametrize(
    ("largest", "other", "expected"),
    [(10, 9.2, BOTTOM), (10, 9.19, TOP), (1, 0.75, BOTTOM), (1, 0.749, TOP)],
)
def test_area_tie_count_thresholds_are_inclusive(largest, other, expected):
    board = _board()
    board.traces = [_trace(TOP, largest), _trace(BOTTOM, other / 2), _trace(BOTTOM, other / 2)]
    assert compute_board_net_layer_profiles(board)["VCC"].primary_layer == expected


def test_three_way_near_ties_use_maximum_area_not_a_nontransitive_comparator():
    board = _board()
    board.traces = [_trace(TOP, 100)] + [_trace(INNER, 47)] * 2 + [_trace(BOTTOM, 22)] * 4
    for _ in range(2):
        assert compute_board_net_layer_profiles(board)["VCC"].primary_layer == INNER
        board.traces.reverse()


def test_length_then_pad_footprint_then_stack_order_break_remaining_ties():
    board = _board()
    shape = CopperPolygon("VCC", BOTTOM, ((0, 0), (3, 0), (0, 2)))
    board.pads = [
        Pad("U1", "1", "VCC", BOTTOM, 0, 0, 3, 2, copper_polygons=(shape,)),
        Pad("J1", "1", "VCC", "Multi-Layer", 0, 0, 1, 1, drill_mm=0.3),
    ]
    board.traces = [_trace(BOTTOM, 5, 2), _trace(TOP, 10)]
    assert compute_board_net_layer_profiles(board)["VCC"].primary_layer == TOP
    board.traces[0] = _trace(BOTTOM, 10)
    profile = compute_board_net_layer_profiles(board)["VCC"]
    assert profile.primary_layer == BOTTOM
    assert [(s.layer, s.pad_count, s.pad_area_mm2) for s in profile.layer_stats] == [
        (TOP, 1, 1),
        (BOTTOM, 2, 4),
    ]
    board.pads.append(Pad("U2", "1", "VCC", TOP, 0, 0, 1, 3))
    assert compute_board_net_layer_profiles(board)["VCC"].primary_layer == TOP


@pytest.mark.integration
def test_heuristic_and_empty_rails_share_the_profile_contract():
    board = _board()
    board.traces = [_trace(BOTTOM, 9)]
    board.pads = [Pad(ref, "1", "VCC", BOTTOM, x, 0, 1, 1) for ref, x in [("A", 0), ("B", 9)]]
    rails, default = _build_rails_payload(board, PowerIntent(rails=[PowerRailIntent("EMPTY")]))
    empty, fallback = rails
    assert default == "VCC" and fallback["role_source"] == "heuristic"
    assert empty["primary_layer"] is None and empty["primary_layer_display"] is None
    assert empty["layer_count"] == 0 and empty["layer_stats"] == []
    assert fallback["primary_layer"] == BOTTOM and fallback["primary_layer_display"] == "底层"
    assert fallback["layer_count"] == 1 and fallback["layer_stats"][0]["trace_area_mm2"] == 9


@pytest.mark.integration
def test_summary_uses_geometry_unless_its_rendered_grid_is_empty():
    board = _board()
    board.traces = [_trace(INNER, 10)]
    entry = CachedBoardEntry("token", "board", board, PowerIntent())
    voltage = np.full((3, 1, 256), np.nan)
    voltage[0, 0, :2] = [1, 0.98765]  # one displayed cell at 2:1 downsampling
    voltage[2, 0, -4:] = [1, 1, 0.991, 0.992]
    data = dict(
        x_coords_mm=[0.5],
        y_coords_mm=[0.5],
        dx_mm=1,
        dy_mm=1,
        reference_voltage_v=1.0,
        layer_names=[TOP, INNER, BOTTOM],
        voltage_v=voltage,
        current_density_a_per_mm2=np.zeros_like(voltage),
    )
    for maps in (
        _build_heatmaps_payload(SimpleNamespace(**data), None),
        _build_heatmaps_payload_from_dicts(data, None),
    ):
        assert [h["active_cells"] for h in maps] == [1, 0, 2]
        assert [h["max_layer_drop_mv"] for h in maps] == [12.35, None, 9]
        assert _analysis_primary_layer(entry, "VCC", maps) == BOTTOM
    voltage[1, 0, 0] = 1.0
    maps = _build_heatmaps_payload(SimpleNamespace(**data), None)
    assert maps[1]["max_layer_drop_mv"] == 0 and maps[1]["active_cells"] == 1
    assert _analysis_primary_layer(entry, "VCC", maps) == INNER
    assert _analysis_primary_layer(entry, "OTHER", maps) == BOTTOM
    assert _analysis_primary_layer(entry, "VCC", []) is None


@pytest.mark.integration
def test_legacy_cache_hit_upgrades_the_view_without_mutating_the_cached_solution():
    board = _board()
    board.traces = [_trace(INNER, 10)]
    entry = CachedBoardEntry("current", "board", board, PowerIntent())
    old = {
        "summary": {"net": "VCC", "split_crossings_count": 0},
        "heatmaps": [
            {"layer": TOP, "drop_mv": [0, 1.2]},
            {"layer": INNER, "drop_mv": [None, None]},
        ],
        "geometry_hash": "fixture",
        "layers": [TOP, INNER],
        "bbox_mm": [0, 0, 1, 1],
        "hotspots": [],
        "overloaded_vias": [],
        "return_path_violations": [],
        "patches": [],
        "downgraded": [],
        "findings": [],
    }
    response, _ = _materialize_analysis_response(
        {"payload": old, "cache_key": "abc", "board_token": "old"},
        entry=entry,
        request_t0=perf_counter(),
        cache_hit=True,
        cache_source="disk",
        top_n=5,
        seal=False,
    )
    assert response["board_token"] == "current"
    assert response["summary"]["primary_layer"] == TOP
    assert [hm["active_cells"] for hm in response["heatmaps"]] == [2, 0]
    assert [hm["max_layer_drop_mv"] for hm in response["heatmaps"]] == [1.2, None]
    assert "primary_layer" not in old["summary"]
    assert all(set(hm) == {"layer", "drop_mv"} for hm in old["heatmaps"])


@pytest.mark.integration
@pytest.mark.watermark
def test_real_http_demo_inspect_analyze_cache_and_isolated_worker(tmp_path, monkeypatch):
    from conftest import assert_seal_valid
    from eprjphys.core.telemetry import get_telemetry_tracker

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    get_telemetry_tracker().set_watermark(enabled=True)
    server = create_bridge_server("127.0.0.1", 0, quiet=True, cache_dir=tmp_path / "cache")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def post(path, **body):
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=120)
        try:
            conn.request(
                "POST", "/api/v1/" + path, json.dumps(body), {"Content-Type": "application/json"}
            )
            response = conn.getresponse()
            result = json.load(response)
            assert response.status == 200 and result["ok"], result
            return result
        finally:
            conn.close()

    try:
        inspected = post("inspect", sample="builtin")
        rails = {rail["net"]: rail for rail in inspected["rails"]}
        top, bottom = inspected["board_summary"]["layers"]
        assert rails["+5V"]["primary_layer"] in {top, bottom}
        assert rails["3V3"]["primary_layer"] in {top, bottom}
        assert rails["3V3"]["primary_layer_display"] in {"顶层", "底层"}
        for net in ("+5V", "3V3"):
            rail = rails[net]
            assert rail["layer_count"] == len(rail["layer_stats"]) >= 1
            assert set(row["layer"] for row in rail["layer_stats"]) <= {top, bottom}
            assert any(row["trace_count"] > 0 for row in rail["layer_stats"])

        def analyze(net, **extra):
            result = post(
                "analyze",
                board_token=inspected["board_token"],
                net=net,
                skip_board_audits=True,
                **extra,
            )
            assert_seal_valid(result)
            assert result["summary"]["net"] == net
            assert result["summary"]["primary_layer"] == rails[net]["primary_layer"]
            assert result["heatmaps"]
            for layer in result["heatmaps"]:
                cells = [v for v in layer["drop_mv"] if v is not None]
                assert layer["active_cells"] == len(cells)
                assert layer["max_layer_drop_mv"] == max(cells, default=None)
            return result

        first = analyze("+5V")
        assert not first["cache"]["hit"]
        assert analyze("3V3")["summary"]["primary_layer"] == rails["3V3"]["primary_layer"]
        assert analyze("+5V")["cache"]["hit"]
        assert analyze("3V3", use_worker=True)["summary"]["worker_isolated"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        reset_default_tracker()

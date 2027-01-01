"""Tests for additive multi-rail copper Joule coupling in Thermal Study."""

from __future__ import annotations

import math
from unittest.mock import patch

import pytest

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    Via,
)
from eprjphys.orchestration import thermal_study as ts
from eprjphys.orchestration.thermal_inputs import joule_inputs, joule_rails_inputs, thermal_options
from eprjphys.orchestration.thermal_study import cached_thermal_trial
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.mesh_25d import BoardDiscretization
from helpers.board_builders import _board, _physics_two_layer_stackup, rect
from helpers.bridge_http import _post_json, _serve

pytestmark = pytest.mark.integration


def _make_multirail_board(*, disconnect_aux: bool = False) -> tuple[BoardGeometry, PowerIntent]:
    """Synthetic 2-layer board with two power rails (+12V, +5V), an optional disconnected rail, and GND."""
    outline = BoardOutline(exterior_mm=rect(0.0, 0.0, 40.0, 24.0))
    stackup = _physics_two_layer_stackup(top_name="Top", bottom_name="Bottom")
    polygons = [
        # +12V strip on Top (y: 4..6, x: 2..36)
        CopperPolygon(net="+12V", layer="Top", exterior_mm=rect(2.0, 4.0, 36.0, 6.0)),
        # +5V strip on Top (y: 16..18, x: 2..36)
        CopperPolygon(net="+5V", layer="Top", exterior_mm=rect(2.0, 16.0, 36.0, 18.0)),
        # Solid GND plane on Bottom
        CopperPolygon(net="GND", layer="Bottom", exterior_mm=rect(1.0, 1.0, 39.0, 23.0)),
    ]
    if disconnect_aux:
        # +3V3 has two disconnected islands
        polygons.append(CopperPolygon(net="+3V3", layer="Top", exterior_mm=rect(2.0, 10.0, 8.0, 12.0)))
        polygons.append(CopperPolygon(net="+3V3", layer="Top", exterior_mm=rect(30.0, 10.0, 36.0, 12.0)))
    else:
        polygons.append(CopperPolygon(net="+3V3", layer="Top", exterior_mm=rect(2.0, 10.0, 36.0, 12.0)))

    pads = [
        # +12V source J1 -> load U1
        Pad(refdes="J1", pin="1", net="+12V", layer="Top", x_mm=4.0, y_mm=5.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="J1", pin="2", net="GND", layer="Bottom", x_mm=4.0, y_mm=8.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U1", pin="1", net="+12V", layer="Top", x_mm=34.0, y_mm=5.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U1", pin="2", net="GND", layer="Bottom", x_mm=34.0, y_mm=8.0, width_mm=2.0, height_mm=2.0),
        # +5V source J2 -> load U2
        Pad(refdes="J2", pin="1", net="+5V", layer="Top", x_mm=4.0, y_mm=17.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="J2", pin="2", net="GND", layer="Bottom", x_mm=4.0, y_mm=20.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U2", pin="1", net="+5V", layer="Top", x_mm=34.0, y_mm=17.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U2", pin="2", net="GND", layer="Bottom", x_mm=34.0, y_mm=20.0, width_mm=2.0, height_mm=2.0),
        # +3V3 source J3 -> load U3
        Pad(refdes="J3", pin="1", net="+3V3", layer="Top", x_mm=4.0, y_mm=11.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="J3", pin="2", net="GND", layer="Bottom", x_mm=4.0, y_mm=13.5, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U3", pin="1", net="+3V3", layer="Top", x_mm=34.0, y_mm=11.0, width_mm=2.0, height_mm=2.0),
        Pad(refdes="U3", pin="2", net="GND", layer="Bottom", x_mm=34.0, y_mm=13.5, width_mm=2.0, height_mm=2.0),
    ]
    vias = [
        Via(net="GND", x_mm=4.0, y_mm=8.0, drill_mm=0.3, pad_mm=0.6, start_layer="Top", end_layer="Bottom"),
        Via(net="GND", x_mm=34.0, y_mm=8.0, drill_mm=0.3, pad_mm=0.6, start_layer="Top", end_layer="Bottom"),
        Via(net="GND", x_mm=4.0, y_mm=20.0, drill_mm=0.3, pad_mm=0.6, start_layer="Top", end_layer="Bottom"),
        Via(net="GND", x_mm=34.0, y_mm=20.0, drill_mm=0.3, pad_mm=0.6, start_layer="Top", end_layer="Bottom"),
    ]
    components = [
        Component(refdes="J1", component_id="c_j1", value="CONN", footprint="HDR-2", x_mm=4.0, y_mm=6.5, layer="Top"),
        Component(refdes="U1", component_id="c_u1", value="BUCK", footprint="QFN-16", x_mm=34.0, y_mm=6.5, layer="Top"),
        Component(refdes="J2", component_id="c_j2", value="CONN", footprint="HDR-2", x_mm=4.0, y_mm=18.5, layer="Top"),
        Component(refdes="U2", component_id="c_u2", value="MCU", footprint="QFN-16", x_mm=34.0, y_mm=18.5, layer="Top"),
        Component(refdes="J3", component_id="c_j3", value="CONN", footprint="HDR-2", x_mm=4.0, y_mm=12.0, layer="Top"),
        Component(refdes="U3", component_id="c_u3", value="LDO", footprint="SOT-23", x_mm=34.0, y_mm=12.0, layer="Top"),
    ]
    nets = {
        "+12V": NetInfo(name="+12V", is_power=True),
        "+5V": NetInfo(name="+5V", is_power=True),
        "+3V3": NetInfo(name="+3V3", is_power=True),
        "GND": NetInfo(name="GND", is_ground=True),
    }
    board = _board(
        name="multi_rail_fixture",
        outline=outline,
        stackup=stackup,
        polygons=polygons,
        pads=pads,
        vias=vias,
        components=components,
        nets=nets,
    )
    intent = PowerIntent(
        ambient_temp_c=25.0,
        rails=[
            PowerRailIntent(
                net="+12V",
                nominal_voltage_v=12.0,
                max_current_a=4.0,
                source_refs=["J1"],
                load_refs=["U1"],
                return_gnd_net="GND",
            ),
            PowerRailIntent(
                net="+5V",
                nominal_voltage_v=5.0,
                max_current_a=3.0,
                source_refs=["J2"],
                load_refs=["U2"],
                return_gnd_net="GND",
            ),
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=1.5,
                source_refs=["J3"],
                load_refs=["U3"],
                return_gnd_net="GND",
            ),
        ],
    )
    return board, intent


def _dc_spec(
    board: BoardGeometry,
    net: str,
    src: list[str],
    snk: list[str],
    voltage: float,
    current: float,
    *,
    include_loop_gnd: bool = True,
    gnd_net: str = "GND",
) -> dict:
    data = {
        "net": net,
        "current_a": current,
        "include_loop_gnd": include_loop_gnd,
        "gnd_net": gnd_net,
    }
    return joule_inputs(board, data, (net, src, snk, voltage, current), None)


def test_thermal_options_validates_joule_rails():
    # Valid multi-rail payload
    opts = thermal_options(
        {
            "joule": True,
            "devices": [],
            "joule_rails": [
                {"net": " +12V ", "current_a": 2.5, "include_loop_gnd": True},
                {"net": "+5V", "current_a": 1.5, "include_loop_gnd": False},
            ],
        },
        None,
        lambda: {"components": []},
    )
    assert [r["net"] for r in opts["joule_rails"]] == ["+12V", "+5V"]

    # Rejects duplicate nets, empty list, non-positive or bool current
    for bad in (
        {"joule": True, "devices": [], "joule_rails": []},
        {
            "joule": True,
            "devices": [],
            "joule_rails": [
                {"net": "+12V", "current_a": 1.0},
                {"net": "+12V", "current_a": 2.0},
            ],
        },
        {
            "joule": True,
            "devices": [],
            "joule_rails": [{"net": "+12V", "current_a": 0.0}],
        },
        {
            "joule": True,
            "devices": [],
            "joule_rails": [{"net": "+12V", "current_a": -1.5}],
        },
        {
            "joule": True,
            "devices": [],
            "joule_rails": [{"net": "+12V", "current_a": True}],
        },
        {
            "joule": True,
            "devices": [],
            "joule_rails": [{"net": "+12V", "current_a": float("nan")}],
        },
    ):
        with pytest.raises(ValueError):
            thermal_options(bad, None, lambda: {"components": []})


def test_multi_rail_steady_additive_and_legacy_parity():
    board, intent = _make_multirail_board()
    grid = BoardDiscretization(board, 1.0)

    dc_12v = _dc_spec(board, "+12V", ["J1"], ["U1"], 12.0, 2.5, include_loop_gnd=True)
    dc_5v = _dc_spec(board, "+5V", ["J2"], ["U2"], 5.0, 2.0, include_loop_gnd=True)

    devices = [{"refdes": "U1", "dissipation_w": 0.2}]

    # 1. Legacy single-rail payload (no joule_rails) vs single-rail joule_rails list
    legacy = cached_thermal_trial(
        board,
        {"devices": devices, "dx_mm": 1.0, "joule": True, "net": "+12V", "current_a": 2.5, "include_loop_gnd": True},
        lambda dx: grid,
        dc_12v,
        geometry_hash="multi-rail-parity-g",
        intent=intent,
        force_refresh=True,
    )
    single_via_list = cached_thermal_trial(
        board,
        {
            "devices": devices,
            "dx_mm": 1.0,
            "joule": True,
            "joule_rails": [{"net": "+12V", "current_a": 2.5, "include_loop_gnd": True}],
        },
        lambda dx: grid,
        [dc_12v],
        geometry_hash="multi-rail-parity-g",
        intent=intent,
        force_refresh=True,
    )
    assert legacy["peak_temp_c"] == pytest.approx(single_via_list["peak_temp_c"], rel=1e-9, abs=1e-9)
    assert legacy["joule_power_w"] == pytest.approx(single_via_list["joule_power_w"], rel=1e-9, abs=1e-9)
    assert legacy["supply_joule_power_w"] == pytest.approx(single_via_list["supply_joule_power_w"], rel=1e-9, abs=1e-9)
    assert legacy["ground_joule_power_w"] == pytest.approx(single_via_list["ground_joule_power_w"], rel=1e-9, abs=1e-9)
    assert legacy["drop_mv"] == pytest.approx(single_via_list["drop_mv"], rel=1e-9, abs=1e-9)

    # 2. Multi-rail steady solve sums copper losses and raises board temperature
    only_5v = cached_thermal_trial(
        board,
        {"devices": devices, "dx_mm": 1.0, "joule": True, "net": "+5V", "current_a": 2.0, "include_loop_gnd": True},
        lambda dx: grid,
        dc_5v,
        geometry_hash="multi-rail-parity-g",
        intent=intent,
        force_refresh=True,
    )
    combined = cached_thermal_trial(
        board,
        {
            "devices": devices,
            "dx_mm": 1.0,
            "joule": True,
            "joule_rails": [
                {"net": "+12V", "current_a": 2.5, "include_loop_gnd": True},
                {"net": "+5V", "current_a": 2.0, "include_loop_gnd": True},
            ],
        },
        lambda dx: grid,
        [dc_12v, dc_5v],
        geometry_hash="multi-rail-parity-g",
        intent=intent,
        force_refresh=True,
    )

    assert combined["feedback_converged"] is True
    assert combined["heat_balance_ok"] is True
    assert len(combined["joule_rails"]) == 2
    summed_rails_w = math.fsum(r["joule_power_w"] for r in combined["joule_rails"])
    summed_supply_w = math.fsum(r["supply_joule_power_w"] for r in combined["joule_rails"])
    summed_ground_w = math.fsum(r["ground_joule_power_w"] for r in combined["joule_rails"])
    assert combined["joule_power_w"] == pytest.approx(summed_rails_w, rel=1e-9, abs=1e-12)
    assert combined["supply_joule_power_w"] == pytest.approx(summed_supply_w, rel=1e-9, abs=1e-12)
    assert combined["ground_joule_power_w"] == pytest.approx(summed_ground_w, rel=1e-9, abs=1e-12)
    assert combined["supply_joule_power_w"] + combined["ground_joule_power_w"] == pytest.approx(
        combined["joule_power_w"], rel=1e-9, abs=1e-12
    )
    assert combined["joule_power_w"] > legacy["joule_power_w"]
    assert combined["joule_power_w"] > only_5v["joule_power_w"]
    assert combined["peak_temp_c"] > legacy["peak_temp_c"]
    assert combined["peak_temp_c"] > only_5v["peak_temp_c"]


def test_multi_rail_cache_order_independent_and_invalidates_on_change():
    board, intent = _make_multirail_board()
    grid = BoardDiscretization(board, 1.0)
    dc_12v = _dc_spec(board, "+12V", ["J1"], ["U1"], 12.0, 2.0, include_loop_gnd=True)
    dc_5v = _dc_spec(board, "+5V", ["J2"], ["U2"], 5.0, 1.5, include_loop_gnd=False)
    dc_5v_hi = _dc_spec(board, "+5V", ["J2"], ["U2"], 5.0, 2.5, include_loop_gnd=False)
    devices = [{"refdes": "U1", "dissipation_w": 0.1}]

    payload_ab = {
        "devices": devices,
        "dx_mm": 1.0,
        "joule": True,
        "joule_rails": [
            {"net": "+12V", "current_a": 2.0, "include_loop_gnd": True},
            {"net": "+5V", "current_a": 1.5, "include_loop_gnd": False},
        ],
    }
    payload_ba = {
        "devices": devices,
        "dx_mm": 1.0,
        "joule": True,
        "joule_rails": [
            {"net": "+5V", "current_a": 1.5, "include_loop_gnd": False},
            {"net": "+12V", "current_a": 2.0, "include_loop_gnd": True},
        ],
    }
    payload_changed = {
        "devices": devices,
        "dx_mm": 1.0,
        "joule": True,
        "joule_rails": [
            {"net": "+12V", "current_a": 2.0, "include_loop_gnd": True},
            {"net": "+5V", "current_a": 2.5, "include_loop_gnd": False},
        ],
    }

    with patch.object(ts, "thermal_trial", wraps=ts.thermal_trial) as spy:
        res1 = cached_thermal_trial(
            board, payload_ab, lambda dx: grid, [dc_12v, dc_5v],
            geometry_hash="multi-rail-cache-g", intent=intent, force_refresh=True,
        )
        assert spy.call_count == 1
        # Reversed order of the exact same rails must hit cache
        res2 = cached_thermal_trial(
            board, payload_ba, lambda dx: grid, [dc_5v, dc_12v],
            geometry_hash="multi-rail-cache-g", intent=intent, force_refresh=False,
        )
        assert spy.call_count == 1
        assert res2["joule_power_w"] == pytest.approx(res1["joule_power_w"])

        # Changing one rail's current must trigger a fresh solve
        res3 = cached_thermal_trial(
            board, payload_changed, lambda dx: grid, [dc_12v, dc_5v_hi],
            geometry_hash="multi-rail-cache-g", intent=intent, force_refresh=False,
        )
        assert spy.call_count == 2
        assert res3["joule_power_w"] > res1["joule_power_w"]


def test_multi_rail_mesh_check_and_transient_modes():
    board, intent = _make_multirail_board()
    dc_12v = _dc_spec(board, "+12V", ["J1"], ["U1"], 12.0, 2.0, include_loop_gnd=True)
    dc_5v = _dc_spec(board, "+5V", ["J2"], ["U2"], 5.0, 1.5, include_loop_gnd=True)
    devices = [{"refdes": "U1", "dissipation_w": 0.15}]
    rails_payload = [
        {"net": "+12V", "current_a": 2.0, "include_loop_gnd": True},
        {"net": "+5V", "current_a": 1.5, "include_loop_gnd": True},
    ]

    # Adaptive mesh refinement (mesh_check=True)
    refined = cached_thermal_trial(
        board,
        {"devices": devices, "dx_mm": 1.0, "mesh_check": True, "joule": True, "joule_rails": rails_payload},
        lambda dx: BoardDiscretization(board, dx),
        [dc_12v, dc_5v],
        geometry_hash="multi-rail-mesh-g",
        intent=intent,
        force_refresh=True,
    )
    assert refined["heat_balance_ok"] is True
    assert refined["feedback_converged"] is True
    assert len(refined["mesh_history"]) >= 2
    assert len(refined["joule_rails"]) == 2

    # Transient mode (ambient initial state)
    tr_ambient = cached_thermal_trial(
        board,
        {
            "devices": devices,
            "dx_mm": 1.0,
            "mode": "transient",
            "transient": {"duration_s": 1.0, "n_steps": 4, "initial_state": "ambient", "max_snapshots": 2},
            "joule": True,
            "joule_rails": rails_payload,
        },
        lambda dx: BoardDiscretization(board, dx),
        [dc_12v, dc_5v],
        geometry_hash="multi-rail-tr-g",
        intent=intent,
        force_refresh=True,
    )
    assert tr_ambient["mode"] == "transient"
    assert len(tr_ambient["joule_rails"]) == 2
    assert tr_ambient["joule_power_w"] == pytest.approx(
        math.fsum(r["joule_power_w"] for r in tr_ambient["joule_rails"]), rel=1e-9
    )
    assert tr_ambient["peak_temp_c"] > 25.0

    # Transient mode (steady_preheat initial state)
    tr_preheat = cached_thermal_trial(
        board,
        {
            "devices": devices,
            "dx_mm": 1.0,
            "mode": "transient",
            "transient": {"duration_s": 1.0, "n_steps": 4, "initial_state": "steady_preheat", "max_snapshots": 2},
            "joule": True,
            "joule_rails": rails_payload,
        },
        lambda dx: BoardDiscretization(board, dx),
        [dc_12v, dc_5v],
        geometry_hash="multi-rail-tr-g",
        intent=intent,
        force_refresh=True,
    )
    assert tr_preheat["mode"] == "transient"
    assert tr_preheat["feedback_converged"] is True
    assert len(tr_preheat["joule_rails"]) == 2
    assert tr_preheat["ground_joule_power_w"] > 0.0


def test_bridge_thermal_endpoint_multi_rail_and_rejections(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    board, intent = _make_multirail_board(disconnect_aux=True)
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    token = "multi-rail-bridge-token"
    entry = CachedBoardEntry(
        board_token=token,
        filename="multi_rail_fixture.epro2",
        board=board,
        intent=intent,
        geometry_hash="multi-rail-bridge-gh",
    )
    server.board_cache._entries[token] = entry

    with _serve(server) as (_, url):
        def post(**body):
            return _post_json(url + "/api/v1/board/thermal", dict(board_token=token, **body))

        # Multi-rail solve succeeds
        status, res = post(
            devices=[{"refdes": "U1", "dissipation_w": 0.1}],
            dx_mm=1.0,
            joule=True,
            joule_rails=[
                {"net": "+12V", "current_a": 2.0, "include_loop_gnd": True},
                {"net": "+5V", "current_a": 1.5, "include_loop_gnd": True},
            ],
        )
        assert status == 200, res
        assert len(res["joule_rails"]) == 2
        assert res["joule_power_w"] == pytest.approx(
            math.fsum(r["joule_power_w"] for r in res["joule_rails"]), rel=1e-9
        )

        # Reject duplicate nets
        status_dup, _ = post(
            devices=[{"refdes": "U1", "dissipation_w": 0.1}],
            dx_mm=1.0,
            joule=True,
            joule_rails=[
                {"net": "+12V", "current_a": 2.0},
                {"net": "+12V", "current_a": 1.0},
            ],
        )
        assert status_dup == 400

        # Reject non-positive current
        status_neg, _ = post(
            devices=[{"refdes": "U1", "dissipation_w": 0.1}],
            dx_mm=1.0,
            joule=True,
            joule_rails=[
                {"net": "+12V", "current_a": 2.0},
                {"net": "+5V", "current_a": 0.0},
            ],
        )
        assert status_neg == 400

        # Reject disconnected rail (+3V3 has disconnected source/sink islands)
        status_disc, disc_body = post(
            devices=[{"refdes": "U1", "dissipation_w": 0.1}],
            dx_mm=1.0,
            joule=True,
            joule_rails=[
                {"net": "+12V", "current_a": 2.0},
                {"net": "+3V3", "current_a": 1.0},
            ],
        )
        assert status_disc == 400, disc_body
        assert disc_body.get("error_code") == "DISCONNECTED_SINKS" or (
            isinstance(disc_body.get("error"), dict)
            and disc_body["error"].get("code") == "DISCONNECTED_SINKS"
        )


def test_joule_rails_inputs_rejects_duplicate_and_empty():
    board, _ = _make_multirail_board()
    with pytest.raises(ValueError):
        joule_rails_inputs(board, [])
    entry = (
        {"net": "+12V", "current_a": 1.0},
        ("+12V", ["J1"], ["U1"], 12.0, 1.0),
        None,
        None,
    )
    with pytest.raises(ValueError):
        joule_rails_inputs(board, [entry, entry])

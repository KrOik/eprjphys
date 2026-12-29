"""Exercise the thermal workbench through the real bridge, without private board data."""

from __future__ import annotations

import base64
from dataclasses import replace

import pytest

from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.thermal_study import thermal_catalog, thermal_trial
from eprjphys.solvers.mesh_25d import BoardDiscretization
from test_bridge_v03 import _post_json, _serve
from test_thermal_2r_integration import _make_board_with_ic_footprints


@pytest.mark.integration
def test_thermal_trial_through_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        status, meta = _post_json(
            url + "/api/v1/inspect",
            dict(
                filename="board.epro2", content_base64=base64.b64encode(demo_board_bytes()).decode()
            ),
        )
        assert status == 200, meta
        token = meta["board_token"]

        def post(**body):
            return _post_json(url + "/api/v1/board/thermal", dict(board_token=token, **body))

        status, catalog = post(catalog=True)
        assert status == 200
        assert catalog["board_token"] == token
        assert any(d["ref"] == "U1" for d in catalog["components"])
        assert any(p["family"] == "SOT-89" for p in catalog["packages"])
        device = dict(refdes="U1", dissipation_w=0.15, package_family="LQFP-48")
        status, board_only = post(devices=[device], dx_mm=1)
        assert status == 200
        row = board_only["devices"][0]
        assert row["temperature_kind"] == "board_only"
        assert row["junction_temp_c"] is board_only["max_junction_temp_c"] is None
        assert row["margin_c"] is board_only["lowest_tj_margin_c"] is None
        assert post(devices=[dict(device, heatsink_rth_c_per_w=10)], dx_mm=1)[0] == 400
        # Exercise the heatsink path with an explicit test model.
        device.update(theta_jb_c_per_w=26, theta_jc_c_per_w=10, thermal_model_source="fixture")
        status, result = post(devices=[device], dx_mm=1)
        assert status == 200, result
        assert result["device_power_w"] == 0.15
        assert result["joule_power_w"] == 0
        assert len(result["fields"]) == 2
        assert all(len(f["temp_c"]) == result["nx"] * result["ny"] for f in result["fields"])
        hot = result["devices"][0]
        assert hot["model_kind"] == "2r"
        assert hot["temperature_kind"] == "junction_2r"
        assert hot["junction_temp_c"] > hot["board_temp_c"] > 25
        assert hot["heat_to_board_w"] + hot["heat_to_top_w"] == pytest.approx(0.15, abs=0.001)
        status, cooled = post(devices=[dict(device, heatsink_rth_c_per_w=10)], dx_mm=1)
        assert status == 200
        assert cooled["devices"][0]["junction_temp_c"] < hot["junction_temp_c"]
        for bad in (
            dict(devices=[device, device]),
            dict(devices=[dict(device, dissipation_w=-1)]),
            dict(devices=[dict(device, refdes="NOT_ON_BOARD")]),
            dict(devices=[device], convection="forced", airflow=0),
            dict(devices=[device], copper="false"),
            dict(devices=[device], joule=True, net="+5V"),
            dict(devices=[]),
        ):
            assert post(**bad)[0] == 400, bad
        status, again = post(devices=[device], dx_mm=1)
        assert again["devices"] == result["devices"]


def test_package_fallback_and_empty_junction():
    board = _make_board_with_ic_footprints()
    board.components[0] = replace(
        board.components[0], footprint="8" * 32, footprint_name="LQFP-48_L7.0-W7.0"
    )
    assert thermal_catalog(board)["components"][0]["family"] == "LQFP-48"
    grid = BoardDiscretization(board, 0.5)
    payload = dict(devices=[dict(refdes="R1", dissipation_w=0.01)])
    unmodeled = thermal_trial(board, payload, lambda dx: grid)["devices"][0]
    assert unmodeled["board_temp_c"] > 25
    assert unmodeled["margin_c"] is unmodeled["junction_temp_c"] is None


def test_dc_losses_and_boundary_switches():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 0.5)
    payload = dict(devices=[dict(
        refdes="U1", dissipation_w=0.5, tj_max_c=30, theta_jb_c_per_w=26, theta_jc_c_per_w=10
    )])
    dc = dict(net="VDD_3V3", source_refs=["U1"], sink_refs=["Q1"], total_current_a=2)
    base = thermal_trial(board, payload, lambda dx: grid)
    assert base["devices"][0]["over_temp"]
    heated = thermal_trial(board, payload, lambda dx: grid, dc)
    assert heated["joule_power_w"] > 0 and heated["drop_mv"] > 0
    assert heated["peak_temp_c"] > base["peak_temp_c"]
    for extra in (dict(copper=False), dict(radiation=False)):
        trial = thermal_trial(board, payload | extra, lambda dx: grid)
        assert trial["peak_temp_c"] > base["peak_temp_c"]
    cool = thermal_trial(board, dict(payload, convection="forced", airflow=3), lambda dx: grid)
    assert cool["peak_temp_c"] < base["peak_temp_c"]


def _make_compact_usb_probe_board() -> "BoardGeometry":
    """Synthetic 4-layer 50.5x19.7mm USB debug probe PCB modeling DAPLINK geometry & stackup."""
    from eprjphys.core.ir import (
        BoardGeometry,
        BoardOutline,
        Component,
        CopperPolygon,
        NetInfo,
        Pad,
        PourRegion,
        StackupLayer,
        Via,
    )
    from eprjphys.core.units import oz_to_m

    outline = BoardOutline(
        exterior_mm=((0.0, 0.0), (50.5, 0.0), (50.5, 19.7), (0.0, 19.7), (0.0, 0.0))
    )
    stackup = [
        StackupLayer(name="Top Layer", index=1, kind="copper", thickness_m=oz_to_m(1.0)),
        StackupLayer(name="PP1", index=2, kind="dielectric", thickness_m=0.21e-3, material="FR4"),
        StackupLayer(name="GND", index=3, kind="copper", thickness_m=oz_to_m(0.5)),
        StackupLayer(name="Core", index=4, kind="dielectric", thickness_m=1.065e-3, material="FR4"),
        StackupLayer(name="VCC", index=5, kind="copper", thickness_m=oz_to_m(0.5)),
        StackupLayer(name="PP2", index=6, kind="dielectric", thickness_m=0.21e-3, material="FR4"),
        StackupLayer(name="Bottom Layer", index=7, kind="copper", thickness_m=oz_to_m(1.0)),
    ]
    polygons = [
        # Outer pours with realistic clearance islands
        CopperPolygon(
            net="+5V0",
            layer="Top Layer",
            exterior_mm=((7.8, 4.0), (13.0, 4.0), (13.0, 7.5), (7.8, 7.5), (7.8, 4.0)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="Top Layer",
            exterior_mm=((13.3, 3.9), (19.1, 3.9), (19.1, 8.4), (13.3, 8.4), (13.3, 3.9)),
        ),
        CopperPolygon(
            net="GND",
            layer="Top Layer",
            exterior_mm=((0.4, 0.4), (21.0, 0.4), (21.0, 19.3), (0.4, 19.3), (0.4, 0.4)),
            holes_mm=(((7.5, 1.0), (19.5, 1.0), (19.5, 8.8), (7.5, 8.8), (7.5, 1.0)),),
        ),
        CopperPolygon(
            net="GND",
            layer="Top Layer",
            exterior_mm=((36.0, 0.4), (50.1, 0.4), (50.1, 19.3), (36.0, 19.3), (36.0, 0.4)),
        ),
        # Inner solid GND & power planes
        CopperPolygon(
            net="GND",
            layer="GND",
            exterior_mm=((0.3, 0.3), (50.2, 0.3), (50.2, 19.4), (0.3, 19.4), (0.3, 0.3)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="VCC",
            exterior_mm=((0.3, 0.3), (50.2, 0.3), (50.2, 19.4), (0.3, 19.4), (0.3, 0.3)),
        ),
    ]
    # Include an unpoured PourRegion on Bottom Layer to verify zone fallback in thermal fill
    pours = [
        PourRegion(
            pour_id="POUR_BOT_GND",
            net="GND",
            layer="Bottom Layer",
            exterior_mm=((0.4, 0.4), (50.1, 0.4), (50.1, 19.3), (0.4, 19.3), (0.4, 0.4)),
        )
    ]
    components = [
        Component("USB1", "c_usb", "Top Layer", 4.2, 9.85, footprint="u1", footprint_name="USB-SMD_AM180"),
        Component("P1", "c_p1", "Top Layer", 47.8, 9.85, footprint="u2", footprint_name="IDC-TH_10P-P2.54"),
        Component("U4", "c_u4", "Top Layer", 14.06, 4.57, angle_deg=90.0, footprint="u3", footprint_name="SOT-89-3L_L4.5-W2.5-P1.50", value="ME6211C33"),
        Component("U1", "c_u1", "Top Layer", 24.0, 10.0, footprint="u4", footprint_name="LQFP-48_L7.0-W7.0-P0.50", value="STM32F103CBT6"),
        Component("D1", "c_d1", "Top Layer", 10.8, 9.9, footprint="u5", footprint_name="SOT-23-6_L2.9-W1.6-P0.95", value="USBLC6-2SC6"),
        Component("D2", "c_d2", "Top Layer", 38.3, 10.7, footprint="u6", footprint_name="SOT-143_L2.9-W1.3-P1.92"),
        Component("D4", "c_d4", "Top Layer", 39.0, 3.05, footprint="u7", footprint_name="SOD-123_L2.8-W1.8", value="B5819W"),
        Component("LED1", "c_led", "Top Layer", 7.2, 2.0, footprint="u8", footprint_name="LED-SMD_0603"),
    ]
    pads = [
        # USB1 Type-A blades + 2 Multi-Layer shield lugs
        Pad("USB1", "1", "USB_IN_+5V", "Top Layer", 5.55, 6.35, 3.20, 1.35),
        Pad("USB1", "2", "USB_DM", "Top Layer", 5.55, 8.85, 3.20, 1.35),
        Pad("USB1", "3", "USB_DP", "Top Layer", 5.55, 10.85, 3.20, 1.35),
        Pad("USB1", "4", "GND", "Top Layer", 5.55, 13.35, 3.20, 1.35),
        Pad("USB1", "5", "SHIELD", "Multi-Layer", 2.83, 3.65, 3.50, 1.50, drill_mm=0.90),
        Pad("USB1", "6", "SHIELD", "Multi-Layer", 2.83, 16.05, 3.50, 1.50, drill_mm=0.90),
        # U4 SOT-89-3L pads
        Pad("U4", "1", "GND", "Top Layer", 15.56, 5.93, 0.67, 1.58),
        Pad("U4", "2", "+3V3", "Top Layer", 14.05, 3.22, 1.90, 5.38),
        Pad("U4", "3", "+5V0", "Top Layer", 12.56, 5.93, 0.67, 1.58),
        # D1 (6 pads), D2 (4 pads), D4 (2 pads), LED1 (2 pads)
        *[Pad("D1", str(i + 1), "SIG", "Top Layer", 10.0 + (i % 3) * 0.95, 9.2 + (i // 3) * 1.4, 0.6, 0.7) for i in range(6)],
        *[Pad("D2", str(i + 1), "SIG", "Top Layer", 37.8 + (i % 2) * 1.0, 10.1 + (i // 2) * 1.2, 0.6, 0.7) for i in range(4)],
        Pad("D4", "1", "+5V0", "Top Layer", 38.2, 3.05, 0.9, 1.2),
        Pad("D4", "2", "OUT_5V", "Top Layer", 39.8, 3.05, 0.9, 1.2),
        Pad("LED1", "1", "+3V3", "Top Layer", 6.7, 2.0, 0.8, 0.8),
        Pad("LED1", "2", "LED_K", "Top Layer", 7.7, 2.0, 0.8, 0.8),
    ]
    # P1 10-pin 2.54mm THT IDC header
    for row in range(5):
        y_p = 4.76 + row * 2.54
        pads.append(Pad("P1", str(2 * row + 1), "SWD", "Multi-Layer", 46.54, y_p, 1.80, 1.80, drill_mm=1.10))
        pads.append(Pad("P1", str(2 * row + 2), "GND", "Multi-Layer", 49.08, y_p, 1.80, 1.80, drill_mm=1.10))
    # U1 LQFP-48 perimeter leads (9x9mm span)
    for side_idx in range(12):
        off = -2.75 + side_idx * 0.50
        pads.append(Pad("U1", str(side_idx + 1), "+3V3" if side_idx == 0 else "IO", "Top Layer", 28.25, 10.0 + off, 1.50, 0.27))
        pads.append(Pad("U1", str(side_idx + 13), "IO", "Top Layer", 24.0 - off, 14.25, 0.27, 1.50))
        pads.append(Pad("U1", str(side_idx + 25), "GND" if side_idx == 0 else "IO", "Top Layer", 19.75, 10.0 - off, 1.50, 0.27))
        pads.append(Pad("U1", str(side_idx + 37), "IO", "Top Layer", 24.0 + off, 5.75, 0.27, 1.50))

    vias = [
        Via("GND", x_v, y_v, 0.30, 0.55, "Top Layer", "Bottom Layer")
        for x_v in (6.0, 11.7, 16.8, 22.0, 26.0, 32.0, 40.0, 44.0)
        for y_v in (1.5, 10.0, 18.0)
    ] + [
        Via("+3V3", 18.8, 5.8, 0.30, 0.55, "Top Layer", "Bottom Layer"),
        Via("+5V0", 11.0, 7.1, 0.30, 0.55, "Top Layer", "Bottom Layer"),
    ]
    return BoardGeometry(
        name="CompactUsbProbe4L",
        stackup=stackup,
        nets={
            "USB_IN_+5V": NetInfo("USB_IN_+5V", is_power=True),
            "+5V0": NetInfo("+5V0", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
        },
        polygons=polygons,
        pours=pours,
        vias=vias,
        pads=pads,
        components=components,
        outline=outline,
    )


def _probe_2r_sources(ldo_w, mcu_w, **ldo_options):
    # Fixed synthetic legs keep the 2R and top-sink tests independent of
    # part recognition. Package names alone are insufficient to request Tj.
    return [
        dict(
            refdes="U4", dissipation_w=ldo_w, package_family="SOT-89",
            theta_jb_c_per_w=15.2, theta_jc_c_per_w=38.0, **ldo_options,
        ),
        dict(
            refdes="U1", dissipation_w=mcu_w, package_family="LQFP-48",
            theta_jb_c_per_w=26.0, theta_jc_c_per_w=15.0,
        ),
    ]


def test_compact_usb_probe_realistic_temps_mesh_convergence_and_energy_balance():
    board = _make_compact_usb_probe_board()

    # 1. Catalog role & passive-protection metadata
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}
    assert by_ref["D1"]["role"] == "esd_protection"
    assert by_ref["D1"]["is_passive_protection"] is True
    assert by_ref["D1"]["is_heat_candidate"] is False
    assert by_ref["D2"]["role"] == "esd_protection"
    assert by_ref["D2"]["is_passive_protection"] is True
    assert by_ref["D2"]["is_heat_candidate"] is False
    assert by_ref["LED1"]["role"] == "led" and by_ref["LED1"]["is_heat_candidate"] is False
    assert by_ref["D4"]["role"] == "power_diode" and by_ref["D4"]["is_heat_candidate"] is True
    assert by_ref["U1"]["role"] == "mcu" and by_ref["U1"]["is_heat_candidate"] is True
    assert by_ref["U4"]["role"] == "ldo" and by_ref["U4"]["is_heat_candidate"] is True
    assert by_ref["USB1"]["role"] == "connector" and by_ref["USB1"]["is_heat_candidate"] is False

    # 2. Normal 50 mA debug load (~27-32 C) across 1.0 / 0.5 / 0.25 mm
    debug_devs = _probe_2r_sources(0.085, 0.099)
    debug_runs = [
        thermal_trial(board, dict(connector_cooling=True, devices=debug_devs, dx_mm=dx), lambda d: BoardDiscretization(board, d))
        for dx in (1.0, 0.5, 0.25)
    ]
    for r in debug_runs:
        assert r["boundary_converged"] is True
        assert 27.0 <= r["peak_temp_c"] <= 32.0
        for dev in r["devices"]:
            assert 27.0 <= dev["junction_temp_c"] <= 32.5
            assert dev["heat_to_board_w"] + dev["heat_to_top_w"] == pytest.approx(
                dev["power_w"], abs=1e-4
            )
        assert r["heat_balance_error_w"] < 1e-4
        assert r["ambient_heat_w"] == pytest.approx(r["device_power_w"], abs=1e-4)

    # 3. Compare full 300 mA stress to the lighter load at each pitch.
    stress_devs = _probe_2r_sources(0.510, 0.150)
    stress_runs = [
        thermal_trial(board, dict(connector_cooling=True, devices=stress_devs, dx_mm=dx), lambda d: BoardDiscretization(board, d))
        for dx in (1.0, 0.5, 0.25)
    ]
    u4_tbs = []
    u4_tjs = []
    u1_tjs = []
    for r, light in zip(stress_runs, debug_runs, strict=True):
        assert r["boundary_converged"] is True
        assert light["peak_temp_c"] < r["peak_temp_c"] < max(d["junction_temp_c"] for d in r["devices"])
        assert r["ambient_heat_w"] == pytest.approx(0.660, abs=1e-4)
        assert r["board_sink_heat_w"] > 0.15
        # Same exposed rim at both loads. The integrated film law and
        # thickness scaling are checked in test_thermal_operating_point.
        assert 0 < light["edge_heat_w"] < r["edge_heat_w"] < r["board_sink_heat_w"]
        assert r["heat_balance_error_w"] < 1e-4
        dmap = {d["refdes"]: d for d in r["devices"]}
        u4 = dmap["U4"]
        assert u4["junction_temp_c"] > u4["board_temp_c"]
        assert abs(u4["junction_temp_c"] - u4["board_temp_c"] - u4["heat_to_board_w"] * u4["theta_jb"]) < 1e-5
        u4_tbs.append(dmap["U4"]["board_temp_c"])
        u4_tjs.append(dmap["U4"]["junction_temp_c"])
        u1_tjs.append(dmap["U1"]["junction_temp_c"])

    assert max(u4_tbs) - min(u4_tbs) < 2.2
    assert max(u4_tjs) - min(u4_tjs) < 2.2
    # The diagnostic 1 mm grid is wider than several contacts. Require
    # convergence on both refinements, rather than treating it as a reference.
    coarse_step, fine_step = (abs(a-b) for a,b in zip(u1_tjs, u1_tjs[1:]))
    assert coarse_step < 1.0
    assert fine_step < min(1.0, coarse_step)


def test_board_end_cooling_heatsink_unpoured_zones_and_mcpcb():
    board = _make_compact_usb_probe_board()
    grid_fn = lambda d: BoardDiscretization(board, d)
    stress = dict(
        board_end_cooling=True, dx_mm=0.5,
        devices=_probe_2r_sources(0.510, 0.150),
    )
    base = thermal_trial(board, stress, grid_fn)

    # Disabling board-end / connector / perimeter cooling raises whole-board & peak temperatures
    floating = thermal_trial(board, stress | dict(board_end_cooling=False), grid_fn)
    assert floating["board_sink_heat_w"] == 0.0 and floating["edge_heat_w"] == 0.0
    assert floating["peak_temp_c"] > base["peak_temp_c"] + 5.0
    assert floating["min_temp_c"] > base["min_temp_c"] + 5.0

    # Disabling copper (including unpoured Bottom Layer zone) or vias raises peak temperature
    no_cu = thermal_trial(board, stress | dict(copper=False), grid_fn)
    no_vias = thermal_trial(board, stress | dict(vias=False), grid_fn)
    assert no_cu["peak_temp_c"] > base["peak_temp_c"] + 20.0
    assert no_vias["peak_temp_c"] > base["peak_temp_c"]

    # Parallel top heatsink lowers BOTH Tj AND heat injected into the PCB (cooling Tb!)
    with_sink = thermal_trial(
        board,
        dict(
            board_end_cooling=True, dx_mm=0.5,
            devices=_probe_2r_sources(0.510, 0.150, heatsink_rth_c_per_w=10.0),
        ),
        grid_fn,
    )
    u4_base = next(d for d in base["devices"] if d["refdes"] == "U4")
    u4_sink = next(d for d in with_sink["devices"] if d["refdes"] == "U4")
    assert u4_sink["junction_temp_c"] < u4_base["junction_temp_c"] - 6.0
    assert u4_sink["heat_to_board_w"] < u4_base["heat_to_board_w"] * 0.70
    assert with_sink["peak_temp_c"] < base["peak_temp_c"] - 4.0

    # Forced air at 1.5 m/s on a compact 50x20mm PCB strictly cools below natural convection
    forced = thermal_trial(board, stress | dict(convection="forced", airflow=1.5), grid_fn)
    assert forced["peak_temp_c"] < base["peak_temp_c"] - 2.0

    # High-k MCPCB / IMS dielectric stackup conducts heat better than FR-4 in thermal_trial
    ims_board = replace(
        board,
        stackup=[
            replace(layer, thermal_k_xy_w_per_mk=120.0, thermal_k_z_w_per_mk=25.0)
            if layer.kind == "dielectric"
            else layer
            for layer in board.stackup
        ],
    )
    ims_res = thermal_trial(ims_board, stress, lambda d: BoardDiscretization(ims_board, d))
    assert ims_res["peak_temp_c"] < base["peak_temp_c"] - 3.0


def test_forced_air_adjustable_parameters_and_validation():
    board = _make_compact_usb_probe_board()
    grid_fn = lambda d: BoardDiscretization(board, d)
    stress = dict(
        dx_mm=0.5,
        devices=[
            dict(refdes="U4", dissipation_w=0.510, package_family="SOT-89"),
            dict(refdes="U1", dissipation_w=0.150, package_family="LQFP-48"),
        ],
    )
    both = thermal_trial(board, stress | dict(convection="forced", airflow=2.0, airflow_side="both"), grid_fn)
    top_only = thermal_trial(board, stress | dict(convection="forced", airflow=2.0, airflow_side="top"), grid_fn)
    bot_only = thermal_trial(board, stress | dict(convection="forced", airflow=2.0, airflow_side="bottom"), grid_fn)
    assert both["h_conv_top_w_per_m2k"] == pytest.approx(both["h_conv_bottom_w_per_m2k"], abs=0.05)
    assert top_only["h_conv_top_w_per_m2k"] > top_only["h_conv_bottom_w_per_m2k"] + 5.0
    assert bot_only["h_conv_bottom_w_per_m2k"] > bot_only["h_conv_top_w_per_m2k"] + 5.0
    assert both["peak_temp_c"] < top_only["peak_temp_c"]

    # Shorter flow length gives higher boundary-layer h and cooler peak temperature
    short_l = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_char_length_mm=10.0),
        grid_fn,
    )
    long_l = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_char_length_mm=200.0),
        grid_fn,
    )
    assert short_l["h_conv_top_w_per_m2k"] > long_l["h_conv_top_w_per_m2k"]
    assert short_l["peak_temp_c"] < long_l["peak_temp_c"]

    # Explicit manual forced-air h overrides take effect directly
    custom_h = thermal_trial(
        board,
        stress
        | dict(
            convection="forced",
            airflow=1.5,
            h_conv_top_w_per_m2k=65.0,
            h_conv_bottom_w_per_m2k=25.0,
        ),
        grid_fn,
    )
    assert custom_h["h_conv_top_w_per_m2k"] == pytest.approx(65.0, abs=0.05)
    assert custom_h["h_conv_bottom_w_per_m2k"] == pytest.approx(25.0, abs=0.05)
    assert custom_h["peak_temp_c"] < both["peak_temp_c"]

    # Invalid forced-air parameters raise ValueError
    for bad in (
        dict(convection="forced", airflow=1.5, airflow_side="left"),
        dict(convection="forced", airflow=1.5, airflow_char_length_mm=0.2),
        dict(convection="forced", airflow=1.5, h_conv_top_w_per_m2k=-5),
        dict(convection="forced", airflow=1.5, h_conv_bottom_w_per_m2k=5000),
    ):
        with pytest.raises(ValueError):
            thermal_trial(board, stress | bad, grid_fn)


def test_thermal_ui_shares_pcb_viewport_eda_colorbar_and_controls():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "jlc-extension" / "iframe" / "src"
    th_canvas = (root / "js" / "thermal_canvas.js").read_text("utf-8")
    th_js = (root / "js" / "physics_thermal.js").read_text("utf-8")
    th_css = (root / "css" / "physics_thermal.css").read_text("utf-8")
    th_html = (root / "html" / "physics_thermal.html").read_text("utf-8")

    # Unified renderer & interaction pipeline (no separate PcbCanvasEngine.create())
    assert "PcbCanvasEngine.create(" not in th_canvas
    assert "getPcbCanvasEngine()" in th_canvas
    assert "bindPcbViewport(" in th_canvas
    assert "renderPcbViewport(" in th_canvas

    # EDA-styled right colorbar without dark purple-tinted rgba(24, 28, 36, ...) backdrop
    assert "rgba(24, 28, 36" not in th_css
    assert "background:var(--bg-dialog)" in th_css

    # Configurable forced-air & heatsink parameters + hover readout fields
    for dom_id in ("thForcedBar", "thAirSide", "thAirLen", "thHTop", "thHBot", "thEmissivity"):
        assert f'id="{dom_id}"' in th_html
    assert "试加 10 K/W" not in th_js
    assert "风冷 1.5 m/s" not in th_js
    assert "heatsink_fin_density_per_cm" in th_js
    assert "heatsink_conductivity_w_per_mk" in th_js
    assert "片密度" in th_canvas and "热导率" in th_canvas and "散热率" in th_canvas


def test_thermal_study_validation_and_cancellation_and_schema_parity():
    import threading

    from pydantic import ValidationError

    from eprjphys.mcp.schemas.power import PowerSolveRequest, PowerThermalSolveRequest
    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 0.5)
    payload = dict(devices=[dict(refdes="U1", dissipation_w=0.5)])

    # String "false" for small_board_convection must be rejected instead of coercing to True
    with pytest.raises(ValueError, match="small_board_convection"):
        thermal_trial(board, payload | {"small_board_convection": "false"}, lambda dx: grid)

    # Cancelled solver stops before mesh_check refinement iterations
    calls = 0
    cancel_evt = threading.Event()

    def _counting_grid(dx):
        nonlocal calls
        calls += 1
        g = BoardDiscretization(board, dx)
        if calls == 1:
            cancel_evt.set()
        return g

    tok = current_cancel.set(cancel_evt)
    try:
        with pytest.raises(SolverWorkerError):
            thermal_trial(board, payload | {"dx_mm": 1.0, "mesh_check": True}, _counting_grid)
    finally:
        current_cancel.reset(tok)
    assert calls == 1

    # MCP schema parity & validation
    req_alias = PowerThermalSolveRequest(
        board_path="board.epro2",
        airflow_m_per_s=2.5,
        small_board_convection=False,
    )
    assert req_alias.airflow == pytest.approx(2.5)
    assert req_alias.small_board_convection is False

    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", device_powers_w={"U1": -1.0})
    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", ambient_temp_c=500.0)
    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", airflow_m_per_s=120.0)


@pytest.mark.integration
def test_worker_vs_in_process_coupled_thermal_parity(tmp_path, monkeypatch):
    """Worker-isolated coupled solve preserves forced convection, edge/connector BCs & health_level."""
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")

    with _serve(server) as (_, url):
        status, meta = _post_json(
            url + "/api/v1/inspect",
            dict(
                filename="board.epro2",
                content_base64=base64.b64encode(demo_board_bytes()).decode(),
            ),
        )
        assert status == 200, meta
        token = meta["board_token"]
        target_net = (
            meta.get("default_net")
            or (meta.get("rails") or [{}])[0].get("net")
            or "+5V"
        )

        common = dict(
            board_token=token,
            net=target_net,
            current_a=0.5,
            dx_mm=1.0,
            coupled=True,
            skip_board_audits=True,
            skip_return_path=True,
            force_refresh=True,
            device_thermal_overrides={
                "U1": {
                    "dissipation_w": 1.2,
                    "package_family": "LQFP-48",
                    "theta_jb_c_per_w": 26.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 45.0,
                }
            },
            thermal_env={
                "convection": "forced",
                "airflow_m_per_s": 3.0,
                "airflow_side": "top",
                "edge_cooling": False,
                "connector_cooling": False,
                "small_board_convection": True,
            },
        )
        st_in, res_in = _post_json(url + "/api/v1/analyze", {**common, "use_worker": False})
        assert st_in == 200, res_in
        st_wk, res_wk = _post_json(url + "/api/v1/analyze", {**common, "use_worker": True})
        assert st_wk == 200, res_wk

        assert res_wk["summary"]["worker_isolated"] is True
        assert res_in["summary"]["worker_isolated"] is False
        assert res_wk["summary"]["peak_temp_c"] == pytest.approx(
            res_in["summary"]["peak_temp_c"], abs=0.25
        )
        assert res_wk["summary"]["max_junction_temp_c"] == pytest.approx(
            res_in["summary"]["max_junction_temp_c"], abs=0.25
        )
        assert res_wk["summary"]["over_temp_devices"] == res_in["summary"]["over_temp_devices"] >= 1
        assert res_wk["summary"]["health_level"] == "error"
        assert res_wk["summary"]["coupled_converged"] is True
        assert res_wk["summary"]["thermal_runaway_risk"] is False

        # Also verify parity WITH solder_mask layers in board.stackup (no double-counted coating Rth)
        # and verify board-level PHY_TEMP finding parity when peak_temp_c exceeds warning threshold.
        from eprjphys.core.ir import StackupLayer

        cached = server.board_cache.get(token)
        assert cached is not None
        orig_stackup = list(cached.board.stackup)
        coated_stackup = [
            StackupLayer(
                name="TopSolderMask",
                index=0,
                kind="solder_mask",
                thickness_m=0.05e-3,
                material="soldermask",
                thermal_k_z_w_per_mk=0.2,
            ),
            *[replace(layer, index=layer.index + 1) for layer in orig_stackup],
            StackupLayer(
                name="BottomSolderMask",
                index=len(orig_stackup) + 1,
                kind="solder_mask",
                thickness_m=0.05e-3,
                material="soldermask",
                thermal_k_z_w_per_mk=0.2,
            ),
        ]
        cached.board = replace(cached.board, stackup=coated_stackup)
        cached.geometry_hash = ""

        hot_req = {
            **common,
            "device_thermal_overrides": {
                "U1": {
                    "dissipation_w": 5.0,
                    "package_family": "LQFP-48",
                    "theta_jb_c_per_w": 26.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 45.0,
                }
            },
        }
        st_in2, res_in2 = _post_json(url + "/api/v1/analyze", {**hot_req, "use_worker": False})
        assert st_in2 == 200, res_in2
        st_wk2, res_wk2 = _post_json(url + "/api/v1/analyze", {**hot_req, "use_worker": True})
        assert st_wk2 == 200, res_wk2

        assert res_wk2["summary"]["peak_temp_c"] == pytest.approx(
            res_in2["summary"]["peak_temp_c"], abs=0.15
        )
        assert res_wk2["summary"]["max_junction_temp_c"] == pytest.approx(
            res_in2["summary"]["max_junction_temp_c"], abs=0.15
        )
        in_codes = {f.get("rule_code") for f in res_in2.get("findings") or ()}
        wk_codes = {f.get("rule_code") for f in res_wk2.get("findings") or ()}
        assert "PHY_TEMP" in in_codes and "PHY_TEMP" in wk_codes
        assert "PHY_DEVICE_TJ" in in_codes and "PHY_DEVICE_TJ" in wk_codes

        # Verify PHY_TEMP parity when custom temperature rule_overrides are active.
        override_req = {
            **hot_req,
            "rule_overrides": {
                "temp_warn_c": 40.0,
                "temp_error_c": 50.0,
                "temp_rise_warn_c": 15.0,
                "temp_rise_error_c": 25.0,
            },
        }
        st_in3, res_in3 = _post_json(url + "/api/v1/analyze", {**override_req, "use_worker": False})
        assert st_in3 == 200, res_in3
        st_wk3, res_wk3 = _post_json(url + "/api/v1/analyze", {**override_req, "use_worker": True})
        assert st_wk3 == 200, res_wk3

        in_temp = next(
            f for f in res_in3.get("findings") or () if f.get("rule_code") == "PHY_TEMP"
        )
        wk_temp = next(
            f for f in res_wk3.get("findings") or () if f.get("rule_code") == "PHY_TEMP"
        )
        assert in_temp["severity_level"] == wk_temp["severity_level"] == "error"
        assert in_temp["limit"] == wk_temp["limit"] == 50.0
        assert in_temp["unit"] == wk_temp["unit"] == "°C"
        assert in_temp["limit_text"] == wk_temp["limit_text"]
        assert "50" in wk_temp["limit_text"]
        assert wk_temp["measured"] == pytest.approx(in_temp["measured"], abs=0.15)


def test_shared_thermal_finding_builders_edge_cases():
    """Shared thermal builders handle None peak_temp_c, layer fallback, and custom thresholds."""
    from eprjphys.report.rule_catalog import RuleThresholds
    from eprjphys.server.bridge.findings import _build_temp_finding

    assert (
        _build_temp_finding(
            target_net="VDD",
            peak_temp_c=None,
            ambient_temp_c=25.0,
            thermal_runaway_risk=False,
            default_layer="TopLayer",
        )
        is None
    )

    thresholds = RuleThresholds(
        temp_warn_c=55.0,
        temp_error_c=75.0,
        temp_rise_warn_c=20.0,
        temp_rise_error_c=40.0,
    )
    finding = _build_temp_finding(
        target_net="VDD",
        peak_temp_c=50.0,
        ambient_temp_c=25.0,
        thermal_runaway_risk=False,
        hotspot_x_mm=10.0,
        hotspot_y_mm=12.0,
        hotspot_layer=None,
        default_layer="TopLayer",
        thresholds=thresholds,
    )
    assert finding is not None
    assert finding["layer"] == "TopLayer"
    assert finding["severity_level"] == "warn"
    assert finding["unit"] == "K"
    assert finding["measured"] == 25.0
    assert finding["limit"] == 20.0
    assert "55" in finding["limit_text"]



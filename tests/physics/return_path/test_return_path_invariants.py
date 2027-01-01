"""Ground return-path skin-effect, DC-limit parity, 6-layer energy loss, 2-plane gap
accounting, and void invariants."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import numpy as np
import pytest
import shapely as sh

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import _classify_net
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import board_high_speed_nets, is_high_speed_net
from eprjphys.core.units import oz_to_m
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.solvers.dc_ir_25d import TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    _build_gnd_mesh,
    auto_identify_gnd_noise_setup,
    decap_admittance_s,
    evaluate_crossings,
    noise_spectrum_current_a,
    parse_capacitance_farads,
    parse_gnd_scan_config,
    reconstruct_bounce,
    sheet_impedance_ohm_per_sq,
    skin_depth_m,
    solve_gnd_return_noise_scan,
    via_partial_inductance_h,
)
from eprjphys.solvers.plugin_contract import board_geometry_from_dict, board_geometry_to_dict
from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry
from eprjphys.solvers.return_path import check_trace_return_path, scan_board_return_paths
from eprjphys.solvers.return_planes import EPS_0, MU_0, plane_inductance_matrix_h

# ===========================================================================
# Source: test_gnd_return_solver.py
# ===========================================================================


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _make_4layer_gnd_board(*, with_split: bool = False, with_decap: bool = True) -> BoardGeometry:
    """Build a deterministic 4-layer mixed-signal test board (40 x 24 mm)."""
    stackup = [
        StackupLayer("TopLayer", 0, "copper", oz_to_m(1.0)),
        StackupLayer(
            "Prepreg1", 1, "dielectric", 0.15e-3, "FR4", permittivity=4.4, loss_tangent=0.02
        ),
        StackupLayer("Inner1_GND", 2, "copper", oz_to_m(1.0)),
        StackupLayer("Core", 3, "dielectric", 1.10e-3, "FR4", permittivity=4.4, loss_tangent=0.02),
        StackupLayer("Inner2_PWR", 4, "copper", oz_to_m(1.0)),
        StackupLayer(
            "Prepreg2", 5, "dielectric", 0.15e-3, "FR4", permittivity=4.4, loss_tangent=0.02
        ),
        StackupLayer("BottomLayer", 6, "copper", oz_to_m(1.0)),
    ]

    holes = (_rect(18.0, 2.0, 22.0, 21.0),) if with_split else ()
    polygons = [
        # TopLayer + Inner1_GND + BottomLayer all have GND copper so layer share migrates with f.
        CopperPolygon("GND", "TopLayer", _rect(0.0, 0.0, 40.0, 24.0), holes_mm=holes),
        CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 40.0, 24.0), holes_mm=holes),
        CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 40.0, 24.0), holes_mm=holes),
        CopperPolygon("+3V3", "Inner2_PWR", _rect(0.0, 0.0, 40.0, 24.0)),
    ]

    # Stitching vias tying Top, Inner1_GND, and Bottom around key ports and corners.
    vias = [
        Via("GND", 4.0, 12.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        Via("GND", 12.0, 12.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        Via("GND", 28.0, 12.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        Via("GND", 35.0, 12.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
    ]

    # High-speed CLK trace running horizontally from U2 (12,12) to U3 (32,12) over the slot.
    traces = [
        TraceSegment("CLK_25M", "TopLayer", (12.0, 12.0), (32.0, 12.0), 0.2),
        TraceSegment("SW_BUCK", "TopLayer", (10.0, 6.0), (14.0, 6.0), 0.6),
    ]

    pads = [
        # J1 power input connector (0V anchor)
        Pad("J1", "1", "+3V3", "TopLayer", 4.0, 14.0, 1.5, 1.5),
        Pad("J1", "2", "GND", "TopLayer", 4.0, 12.0, 1.5, 1.5),
        # U1 switching buck regulator (aggressor)
        Pad("U1", "1", "SW_BUCK", "TopLayer", 10.0, 6.0, 1.2, 1.2),
        Pad("U1", "2", "+3V3", "TopLayer", 12.0, 8.0, 1.2, 1.2),
        Pad("U1", "3", "GND", "TopLayer", 12.0, 6.0, 1.2, 1.2),
        # U2 MCU / high-speed driver
        Pad("U2", "1", "CLK_25M", "TopLayer", 12.0, 12.0, 0.8, 0.8),
        Pad("U2", "2", "+3V3", "TopLayer", 12.0, 15.0, 0.8, 0.8),
        Pad("U2", "3", "GND", "TopLayer", 12.0, 12.0, 1.0, 1.0),
        # U3 ADC analog victim on the far side of the board/split
        Pad("U3", "1", "ADC_IN0", "TopLayer", 32.0, 14.0, 0.8, 0.8),
        Pad("U3", "2", "GND", "TopLayer", 32.0, 12.0, 1.0, 1.0),
        # Y1 Crystal victim
        Pad("Y1", "1", "XTAL_IN", "TopLayer", 28.0, 18.0, 0.8, 0.8),
        Pad("Y1", "2", "GND", "TopLayer", 28.0, 16.0, 0.8, 0.8),
    ]

    components = [
        Component("J1", "c_j1", "TopLayer", 4.0, 13.0, value="PWR_IN"),
        Component("U1", "c_u1", "TopLayer", 11.0, 7.0, value="BUCK_3V3"),
        Component("U2", "c_u2", "TopLayer", 12.0, 13.0, value="MCU"),
        Component("U3", "c_u3", "TopLayer", 32.0, 13.0, value="ADC_16BIT"),
        Component("Y1", "c_y1", "TopLayer", 28.0, 17.0, value="25MHz"),
    ]

    if with_decap:
        pads.extend(
            [
                Pad("C1", "1", "+3V3", "TopLayer", 13.0, 6.0, 0.8, 0.8),
                Pad("C1", "2", "GND", "TopLayer", 12.5, 6.0, 0.8, 0.8),
            ]
        )
        components.append(
            Component("C1", "c_c1", "TopLayer", 12.8, 6.0, footprint="0402", value="100nF")
        )

    nets = {
        "GND": NetInfo("GND", is_ground=True),
        "+3V3": NetInfo("+3V3", is_power=True),
        "CLK_25M": NetInfo("CLK_25M", is_high_speed=True),
        "SW_BUCK": NetInfo("SW_BUCK"),
        "ADC_IN0": NetInfo("ADC_IN0"),
        "XTAL_IN": NetInfo("XTAL_IN"),
    }

    return BoardGeometry(
        name="synthetic_4layer_gnd",
        stackup=stackup,
        nets=nets,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
        components=components,
        outline=BoardOutline(_rect(0.0, 0.0, 40.0, 24.0)),
    )


@pytest.mark.analytical
def test_analytic_skin_effect_and_cap_parser() -> None:
    t_cu = oz_to_m(1.0)
    z_dc = sheet_impedance_ohm_per_sq(0.0, t_cu, 0.2e-3, temp_c=25.0)
    assert z_dc.imag == 0.0
    assert z_dc.real > 0.0

    # At 300 MHz, skin depth ~3.8 um << 35 um, so R_ac ~ rho / delta and Re(Z_int) ~ Im(Z_int).
    f_hi = 300.0e6
    delta = skin_depth_m(f_hi, temp_c=25.0)
    assert 3.0e-6 < delta < 4.5e-6
    z_skin_only = sheet_impedance_ohm_per_sq(
        f_hi, t_cu, 0.0, temp_c=25.0, include_skin_effect=True, include_inductance=True
    )
    assert z_skin_only.real > 5.0 * z_dc.real
    assert math.isclose(z_skin_only.real, z_skin_only.imag, rel_tol=0.05)

    # Goldfarb-Pucel ground-referenced via inductance for 0.3 mm drill, 1.6 mm barrel is ~0.54 nH.
    l_via = via_partial_inductance_h(0.3, 1.6e-3)
    assert 0.45e-9 < l_via < 0.70e-9

    # Capacitor value parser.
    c_f, esl_h, esr_ohm = parse_capacitance_farads("100nF", "C_0402")
    assert math.isclose(c_f, 100.0e-9, rel_tol=1e-6)
    assert math.isclose(esl_h, 0.5e-9, rel_tol=1e-6)
    assert esr_ohm > 0.0

    c_u, _, _ = parse_capacitance_farads("4u7", "C_0805")
    assert math.isclose(c_u, 4.7e-6, rel_tol=1e-6)


@pytest.mark.analytical
def test_dc_limit_matches_dc_ir_25d_solver() -> None:
    """At f = 0 Hz, 2.5D GND return solver must match solve_dc_ir_from_board on a single plane."""
    board = BoardGeometry(
        name="single_gnd_dc_check",
        stackup=[StackupLayer("BottomLayer", 0, "copper", oz_to_m(1.0))],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 30.0, 10.0))],
        pads=[
            Pad("J1", "1", "GND", "BottomLayer", 2.5, 5.5, 0.5, 0.5),
            Pad("U1", "1", "GND", "BottomLayer", 27.5, 5.5, 0.5, 0.5),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 30.0, 10.0)),
    )
    agg = NoiseAggressorSpec(
        port_id="a1",
        label="U1",
        kind="custom",
        layer="BottomLayer",
        x_mm=27.5,
        y_mm=5.5,
        waveform="unit_ac",
        current_peak_a=1.0,
    )
    vic = NoiseVictimSpec(
        port_id="v1",
        label="Mid",
        kind="custom",
        layer="BottomLayer",
        x_mm=15.5,
        y_mm=5.5,
    )
    cfg = GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=1.0,
        n_points=9,
        include_dc=True,
        include_plane_capacitance=False,
        include_decaps=False,
        aggressors=[agg],
        victims=[vic],
        reference_point=("BottomLayer", 2.5, 5.5),
    )
    gnd_res = solve_gnd_return_noise_scan(board, cfg)

    dc_res = solve_dc_ir_from_board(
        board=board,
        net="GND",
        sources=[TerminalSpec("J1.1", "BottomLayer", (2.5, 5.5), voltage_v=0.0)],
        sinks=[TerminalSpec("U1.1", "BottomLayer", (27.5, 5.5), current_a=1.0)],
        dx_mm=1.0,
        dy_mm=1.0,
        bounds_mm=(-1.0, -1.0, 31.0, 11.0),
        temp_c=25.0,
        subtract_foreign_via_antipads=False,
    )
    r_gnd_dc_mohm = gnd_res.summary["z_dc_self_mohm"]
    r_gnd_curve_dc_mohm = gnd_res.transfer_z_curves["series"][0]["values_mohm"][0]
    r_ref_dc_mohm = dc_res.max_ir_drop_v * 1.0e3
    assert math.isclose(r_gnd_dc_mohm, r_ref_dc_mohm, abs_tol=1.0e-3)
    assert math.isclose(r_gnd_curve_dc_mohm, r_ref_dc_mohm, abs_tol=1.0e-4)


@pytest.mark.analytical
def test_auto_identification_recognizes_aggressors_victims_and_decaps() -> None:
    board = _make_4layer_gnd_board(with_split=False, with_decap=True)
    ident = auto_identify_gnd_noise_setup(board)

    assert ident.primary_gnd_net == "GND"
    assert ident.reference_anchor["refdes"] == "J1"
    agg_kinds = {a.kind for a in ident.aggressors}
    vic_kinds = {v.kind for v in ident.victims}
    assert "switching_power" in agg_kinds
    assert "high_speed_io" in agg_kinds
    assert "analog_ref" in vic_kinds
    assert "clock_pll" in vic_kinds
    assert len(ident.decaps) == 1
    assert ident.decaps[0].refdes == "C1"


@pytest.mark.analytical
def test_layer_share_migrates_and_decap_srf_reduces_impedance() -> None:
    """Verify multi-layer return share shifts toward inner GND and decap creates SRF valley."""
    board_cap = _make_4layer_gnd_board(with_split=False, with_decap=True)
    board_nocap = _make_4layer_gnd_board(with_split=False, with_decap=False)

    cap = DecapElement(
        refdes="C1",
        power_net="+3V3",
        gnd_net="GND",
        layer="TopLayer",
        x_mm=12.0,
        y_mm=6.0,
        capacitance_f=100.0e-9,
        esl_h=0.6e-9,
        esr_ohm=0.02,
    )
    f_srf = cap.srf_hz  # ~20.55 MHz
    assert 19.0e6 < f_srf < 22.0e6
    assert abs(1.0 / decap_admittance_s(cap, f_srf) - 0.02) < 1e-6

    agg = NoiseAggressorSpec(
        port_id="agg_u1",
        label="U1",
        kind="switching_power",
        layer="TopLayer",
        x_mm=12.0,
        y_mm=6.0,
        waveform="trapezoid",
        current_peak_a=1.0,
        fundamental_hz=1.0e6,
        rise_time_ns=2.0,
    )
    vic = NoiseVictimSpec(
        port_id="vic_u3",
        label="U3 ADC",
        kind="analog_ref",
        layer="TopLayer",
        x_mm=32.0,
        y_mm=12.0,
        noise_budget_mv=10.0,
    )

    res_cap = solve_gnd_return_noise_scan(
        board_cap,
        GndReturnScanConfig(
            dx_mm=2.0,
            n_points=33,
            aggressors=[agg],
            victims=[vic],
            decaps=[cap],
            cursor_freq_hz=f_srf,
        ),
    )
    res_nocap = solve_gnd_return_noise_scan(
        board_nocap,
        GndReturnScanConfig(
            dx_mm=2.0,
            n_points=33,
            aggressors=[agg],
            victims=[vic],
            include_decaps=False,
            cursor_freq_hz=f_srf,
        ),
    )

    # At f_srf, decoupling capacitor shunts local AC current and significantly cuts |Z11|.
    idx_cap = min(
        range(len(res_cap.frequencies_hz)), key=lambda i: abs(res_cap.frequencies_hz[i] - f_srf)
    )
    idx_nocap = min(
        range(len(res_nocap.frequencies_hz)), key=lambda i: abs(res_nocap.frequencies_hz[i] - f_srf)
    )
    z11_cap = res_cap.transfer_z_curves["series"][0]["values_mohm"][idx_cap]
    z11_nocap = res_nocap.transfer_z_curves["series"][0]["values_mohm"][idx_nocap]
    assert z11_cap < 0.45 * z11_nocap

    # Inner1_GND has smallest effective cavity height h_eff, so high-freq share exceeds DC share.
    inner_series = next(
        s for s in res_nocap.layer_share_curves["layer_series"] if s["layer"] == "Inner1_GND"
    )
    assert inner_series["values"][-1] > inner_series["values"][0]

    # Slew-rate parameter sweep: sharper rise time (0.25 ns) causes >= noise vs slow edge (50 ns).
    tr_vals = res_nocap.tr_sweep_curves["series"][0]["values"]
    assert tr_vals[0] >= tr_vals[-1]
    assert noise_spectrum_current_a(agg, 100e6) < noise_spectrum_current_a(agg, 1e6)


@pytest.mark.analytical
def test_split_plane_increases_high_frequency_coupling_and_bounce() -> None:
    """Return current forced across a GND split slot must increase loop Z and victim bounce."""
    solid = _make_4layer_gnd_board(with_split=False, with_decap=False)
    slotted = _make_4layer_gnd_board(with_split=True, with_decap=False)

    # Aggressor sits on the far side of the x=[18,22] slot (x=32) returning to J1 (x=4),
    # forcing return current to detour around the split and coupling into victim Y1 (x=28).
    agg = NoiseAggressorSpec(
        port_id="agg_far",
        label="Far-Side Driver",
        kind="high_speed_io",
        layer="TopLayer",
        x_mm=32.0,
        y_mm=12.0,
        waveform="trapezoid",
        current_peak_a=0.5,
        fundamental_hz=25.0e6,
        rise_time_ns=1.0,
        trace_layer="TopLayer",
        trace_path_mm=((32.0, 12.0), (12.0, 12.0)),
    )
    vic = NoiseVictimSpec(
        port_id="vic_xtal",
        label="Y1 Crystal",
        kind="clock_pll",
        layer="TopLayer",
        x_mm=28.0,
        y_mm=16.0,
    )
    cfg = GndReturnScanConfig(
        dx_mm=2.0,
        n_points=21,
        include_plane_capacitance=False,
        include_decaps=False,
        aggressors=[agg],
        victims=[vic],
    )
    res_solid = solve_gnd_return_noise_scan(solid, cfg)
    res_split = solve_gnd_return_noise_scan(slotted, cfg)

    assert res_split.summary["z_peak_self_mohm"] > res_solid.summary["z_peak_self_mohm"]
    assert (
        res_split.summary["peak_gnd_transfer_z_mohm"]
        > res_solid.summary["peak_gnd_transfer_z_mohm"]
    )
    assert (
        res_split.summary["peak_victim_gnd_noise_mv"]
        > res_solid.summary["peak_victim_gnd_noise_mv"]
    )


@pytest.fixture(scope="module")
def real_fixture_boards() -> dict[str, object]:
    return {
        path: load_board(path)
        for path in (
            "src/eprjphys/demo/eprjphys_demo.epro2",
            "tests/fixtures/public/mini_2layer.epro2",
            "tests/fixtures/public/mini_4layer.eprj3",
        )
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    "fixture_path",
    [
        "src/eprjphys/demo/eprjphys_demo.epro2",
        "tests/fixtures/public/mini_2layer.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
    ],
)
def test_real_fixtures_identify_and_scan_cleanly(
    fixture_path: str, real_fixture_boards: dict[str, object]
) -> None:
    board = real_fixture_boards[fixture_path]
    ident = auto_identify_gnd_noise_setup(board)
    assert ident.primary_gnd_net
    assert len(ident.aggressors) >= 1
    assert len(ident.victims) >= 1

    cfg = parse_gnd_scan_config({"n_points": 17, "dx_mm": 2.0})
    res = solve_gnd_return_noise_scan(board, cfg)
    payload = res.to_dict()
    assert payload["gnd_net"] == ident.primary_gnd_net
    assert set(payload["curves"].keys()) == {
        "layer_share",
        "impedance_components",
        "transfer_z",
        "noise_spectrum",
        "tr_sweep",
        "spatial_profile",
    }
    assert len(payload["frequencies_hz"]) >= 15
    assert payload["field_snapshots"]["available_indices"]


@pytest.mark.analytical
def test_slotted_oblong_mounting_holes_carve_gnd_mesh_cleanly() -> None:
    """Oblong/slotted mounting holes must carve exact slot openings without circular pad bleed.

    Covers a 4-layer board with:
    1. A plated GND USB-shell slotted mounting pad (top-left) whose synthetic THT via has
       ``pad_mm = max(w, h)``: the milled slot interior must be empty on all GND layers, the
       spurious oversized circular pad bleed outside the narrow axis must not appear on outer
       layers, and the oblong annular ring must remain active and vertically stitched.
    2. An NPTH oblong mounting slot (bottom-left) with no net: must be carved out on all GND
       layers rather than left as solid copper.
    3. A foreign-net plated oblong shield slot: must carve an oblong antipad (not an oversized
       circular bite along the narrow axis).
    """
    board = _make_4layer_gnd_board(with_split=False, with_decap=True)
    # Leave an open clearance bay on TopLayer around the top-left GND slot pad (6, 20) so any
    # spurious circular disk of diameter max(w, h) = 4.0 mm would visibly bleed into empty space.
    top_bay_hole = _rect(2.0, 17.0, 10.0, 23.0)
    board.polygons = [
        CopperPolygon("GND", "TopLayer", _rect(0.0, 0.0, 40.0, 24.0), holes_mm=(top_bay_hole,)),
        CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 40.0, 24.0)),
        CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 40.0, 24.0)),
        CopperPolygon("+3V3", "Inner2_PWR", _rect(0.0, 0.0, 40.0, 24.0)),
    ]

    # 1. Plated GND horizontal oblong slot pad at (6.0, 20.0): pad 4.0 x 1.8 mm, slot 2.8 x 0.8 mm.
    gnd_slot_pad_poly = CopperPolygon("GND", "Multi-Layer", _rect(4.0, 19.1, 8.0, 20.9))
    gnd_slot_drill = _rect(4.6, 19.6, 7.4, 20.4)
    board.pads.append(
        Pad(
            refdes="USB1",
            pin="S1",
            net="GND",
            layer="Multi-Layer",
            x_mm=6.0,
            y_mm=20.0,
            width_mm=4.0,
            height_mm=1.8,
            drill_mm=0.8,
            plated=True,
            copper_polygons=(gnd_slot_pad_poly,),
            drill_outline_mm=gnd_slot_drill,
        )
    )
    board.vias.append(
        Via(
            net="GND",
            x_mm=6.0,
            y_mm=20.0,
            drill_mm=0.8,
            pad_mm=4.0,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            is_tht_pad=True,
        )
    )

    # 2. NPTH oblong mounting slot at (6.0, 4.0): drill 2.8 x 1.0 mm, unassigned net.
    npth_slot_drill = _rect(4.6, 3.5, 7.4, 4.5)
    board.pads.append(
        Pad(
            refdes="USB1",
            pin="S2",
            net="",
            layer="Multi-Layer",
            x_mm=6.0,
            y_mm=4.0,
            width_mm=2.8,
            height_mm=1.0,
            drill_mm=1.0,
            plated=False,
            drill_outline_mm=npth_slot_drill,
        )
    )

    # 3. Foreign-net plated oblong slot at (20.0, 4.0): pad 4.0 x 1.4 mm, slot 3.0 x 0.8 mm.
    board.nets["SHIELD"] = NetInfo("SHIELD")
    shield_pad_poly = CopperPolygon("SHIELD", "Multi-Layer", _rect(18.0, 3.3, 22.0, 4.7))
    shield_slot_drill = _rect(18.5, 3.6, 21.5, 4.4)
    board.pads.append(
        Pad(
            refdes="USB1",
            pin="S3",
            net="SHIELD",
            layer="Multi-Layer",
            x_mm=20.0,
            y_mm=4.0,
            width_mm=4.0,
            height_mm=1.4,
            drill_mm=0.8,
            plated=True,
            copper_polygons=(shield_pad_poly,),
            drill_outline_mm=shield_slot_drill,
        )
    )
    board.vias.append(
        Via(
            net="SHIELD",
            x_mm=20.0,
            y_mm=4.0,
            drill_mm=0.8,
            pad_mm=4.0,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            is_tht_pad=True,
        )
    )

    cfg = GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=0.4,
        n_points=5,
        include_dc=True,
        antipad_clearance_mm=0.1,
    )
    res = solve_gnd_return_noise_scan(board, cfg)
    assert not res.field_snapshots["diagnostic_only"]
    assert res.summary["z_dc_self_mohm"] is not None

    grid = res.field_snapshots["grid"]
    nx = grid["nx"]
    ox, oy = grid["origin_mm"]
    dx, dy = grid["dx_mm"], grid["dy_mm"]

    def _is_active(layer_name: str, x_mm: float, y_mm: float) -> bool:
        c = int(round((x_mm - ox) / dx - 0.5))
        r = int(round((y_mm - oy) / dy - 0.5))
        return (r * nx + c) in set(grid["cells"][layer_name])

    # 1a. Milled slot interior of plated GND pad (6.0, 20.0) is carved out on ALL GND layers.
    for lname in ("TopLayer", "Inner1_GND", "BottomLayer"):
        assert not _is_active(lname, 6.0, 20.0), f"GND slot center still copper on {lname}"
        assert not _is_active(lname, 5.2, 20.0), f"GND slot left interior still copper on {lname}"
        assert not _is_active(lname, 6.8, 20.0), f"GND slot right interior still copper on {lname}"

    # 1b. Copper annular ring of plated GND pad stays active on TopLayer, while spurious circular
    # bleed at (6.0, 21.5) (inside r=2.0mm circle, outside y=20.9mm oblong pad) is absent.
    assert _is_active("TopLayer", 4.3, 20.0)
    assert _is_active("TopLayer", 7.7, 20.0)
    assert not _is_active("TopLayer", 6.0, 21.5)
    assert not _is_active("TopLayer", 6.0, 18.5)

    # 1c. Plated barrel vertical stitching via segment at (6.0, 20.0) remains connected!
    slot_vias = [
        seg
        for seg in grid["via_segments"]
        if abs(seg["x_mm"] - 6.0) < 0.05 and abs(seg["y_mm"] - 20.0) < 0.05
    ]
    assert len(slot_vias) >= 2

    # 2. NPTH oblong mounting slot at (6.0, 4.0) is carved out on all GND layers.
    for lname in ("TopLayer", "Inner1_GND", "BottomLayer"):
        assert not _is_active(lname, 6.0, 4.0), f"NPTH slot center still copper on {lname}"
        assert not _is_active(lname, 5.0, 4.0), f"NPTH slot interior still copper on {lname}"

    # 3. Foreign SHIELD slot at (20.0, 4.0): slot interior is carved out on all layers, while
    # GND copper at (20.0, 5.4) (outside 1.4mm pad + 0.1mm clearance = 4.8mm, inside old 4.0mm
    # circular antipad = 6.1mm!) is preserved on Inner1_GND and TopLayer.
    for lname in ("TopLayer", "Inner1_GND", "BottomLayer"):
        assert not _is_active(lname, 20.0, 4.0)
    assert _is_active("Inner1_GND", 20.0, 5.4)
    assert _is_active("TopLayer", 20.0, 5.4)


# ===========================================================================
# Source: test_return_physics.py
# ===========================================================================


def rect(a=0.0, b=18.0):
    return ((a, 0.0), (b, 0.0), (b, 10.0), (a, 10.0))


def stack(names, gaps_mm):
    layers = []
    for i, name in enumerate(names):
        layers.append(StackupLayer(name, i * 2, "copper", 35e-6))
        if i < len(gaps_mm):
            layers.append(
                StackupLayer(
                    f"d{i}",
                    2 * i + 1,
                    "dielectric",
                    gaps_mm[i] * 1e-3,
                    permittivity=4.0,
                    loss_tangent=0.0,
                )
            )
    return layers


def coupon():
    return BoardGeometry(
        name="slot",
        stackup=stack(["S1", "G1", "G2", "S2"], [0.15, 0.8, 0.15]),
        nets={"GND": NetInfo("GND", is_ground=True), "CLK": NetInfo("CLK", is_high_speed=True)},
        polygons=[
            CopperPolygon("GND", "G1", rect(0.0, 8.0)),
            CopperPolygon("GND", "G1", rect(10.0, 18.0)),
            CopperPolygon("GND", "G2", rect()),
        ],
        traces=[TraceSegment("CLK", "S1", (2.0, 5.0), (16.0, 5.0), 0.2)],
        vias=[Via("GND", x, 2.0, 0.3, 0.6, "G1", "G2") for x in (2.0, 16.0)]
        + [Via("CLK", 13.0, 6.0, 0.3, 0.6, "S1", "S2")],
    )


def source(**kw):
    return NoiseAggressorSpec("a", "CLK", "custom", "G1", 14.0, 5.0, **kw)


@pytest.mark.analytical
def test_six_layer_energy_gaps_rails_holes_and_loss():
    gaps = np.array([0.12, 0.18, 0.65, 0.24, 0.1]) * 1e-3
    lmat = plane_inductance_matrix_h(gaps)
    assert np.linalg.eigvalsh(lmat).min() > 0
    diff = np.diff(np.eye(6), axis=0)
    np.testing.assert_allclose(diff @ lmat @ diff.T, np.diag(MU_0 * gaps), atol=1e-22)
    assert lmat[0, 1] != 0.0
    names = ["L1", "L2", "L3", "L4", "L5", "L6"]
    board = BoardGeometry(
        name="six",
        stackup=stack(names, gaps * 1e3),
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon(net, name, rect(0.0, 9.0 if name == "L3" else 18.0))
            for name, net in zip(names, ["GND", "VCC", "GND", "VDD", "GND", "GND"], strict=True)
        ],
    )
    cfg = GndReturnScanConfig(dx_mm=1.0, max_ac_cells=10000)
    mesh = _build_gnd_mesh(board, "GND", [], {}, cfg)
    assert mesh.n_cav_nodes == 360
    pairs = mesh.planes.pairs
    assert len(pairs) == 5
    for pair, gap, area in zip(pairs, gaps, [180, 90, 90, 180, 180], strict=True):
        assert pair["capacitance_pf"] == pytest.approx(4 * EPS_0 * area * 1e6 / gap)
        assert pair["tan_delta"] == 0.0
    assert mesh.planes.port(2, 4, 4, "VDD") != mesh.planes.port(2, 4, 4, "VCC")
    # No ghost capacitance when only one conductor survives.
    bare = coupon()
    bare.polygons = bare.polygons[2:]
    bare.vias.clear()
    assert not _build_gnd_mesh(bare, "GND", [], {}, cfg).planes.pairs


@pytest.mark.analytical
def test_two_plane_differential_loop_counts_the_gap_once():
    outline = ((0.0, 0.0), (3.0, 0.0), (3.0, 1.0), (0.0, 1.0))
    b = BoardGeometry(
        name="strip",
        stackup=stack(["G1", "P"], [0.4]),
        nets={"GND": NetInfo("GND", is_ground=True), "VCC": NetInfo("VCC", is_power=True)},
        polygons=[CopperPolygon("GND", "G1", outline), CopperPolygon("VCC", "P", outline)],
    )
    cfg = GndReturnScanConfig(
        dx_mm=1.0,
        n_points=5,
        include_skin_effect=False,
        include_plane_capacitance=False,
        reference_point=("G1", 0.5, 0.5),
        aggressors=[replace(source(), x_mm=2.5, y_mm=0.5)],
        victims=[],
    )
    r = solve_gnd_return_noise_scan(b, cfg)
    last = r.impedance_component_curves["series"][2]["values"][-1]
    assert last == pytest.approx(
        2 * MU_0 * 0.4e-3 * 2 * np.pi * r.frequencies_hz[-1] * 1e3, abs=0.0001
    )


@pytest.mark.analytical
def test_mounted_decap_respects_nets_spans_and_round_trip():
    board = coupon()
    board.polygons[-1] = CopperPolygon("VCC", "G2", rect())
    board.components = [Component("C1", "1", "S1", 4.0, 4.0, footprint="0402", value="100nF")]
    board.pads = [
        Pad("C1", "1", "VCC", "S1", 4.0, 4.0, 0.5, 0.5),
        Pad("C1", "2", "GND", "S1", 5.0, 4.0, 0.5, 0.5),
    ]
    board.vias = [
        Via("VCC", 4.0, 4.0, 0.3, 0.6, "G1", "G2"),
        Via("GND", 5.0, 4.1, 0.3, 0.6, "S1", "S2"),
    ]

    def detect():
        return auto_identify_gnd_noise_setup(board).decaps[0]

    plain = detect()
    assert plain.mounting_esl_h == 0
    board.vias.append(Via("VCC", 4.0, 4.1, 0.3, 0.6, "S1", "S2"))
    near = detect()
    board.vias[-1] = replace(board.vias[-1], y_mm=6.0)
    far = detect()
    assert far.mounting_area_mm2 > near.mounting_area_mm2 > 0
    assert far.esl_h > near.esl_h > plain.esl_h
    assert far.srf_hz < near.srf_hz < plain.srf_hz
    assert far.esl_h == pytest.approx(plain.esl_h + far.mounting_esl_h)
    assert (1 / decap_admittance_s(far, far.srf_hz)).imag == pytest.approx(0, abs=1e-12)
    parsed = parse_gnd_scan_config({"decaps": [far.to_dict()]}).decaps[0]
    assert parsed.esl_h == pytest.approx(far.esl_h, abs=1e-15)
    assert parsed.power_contact == far.power_contact
    assert parsed.ground_contact == far.ground_contact


@pytest.mark.analytical
def test_local_image_port_and_single_stitch_match_fresh_remesh():
    board = coupon()
    probe = ("G1", 12.0, 5.0)
    report = scan_board_return_paths(board, field_probe=probe)
    assert report.evidence == "local_ac"
    assert len(report.layer_transitions) == 1
    assert len(report.crossings) == 2
    for crossing in report.crossings:
        row = crossing.field_result
        assert row["status"] == "compared"
        assert row["before"]["displacement_ma_per_a"] > 0
        assert row["saved_loop_nh"] > 0
        assert row["saved_transfer_mohm"] == pytest.approx(
            row["before"]["transfer_mohm"] - row["after"]["transfer_mohm"]
        )
        assert row["frequency_hz"] == 1e8
        # Rebuild from the actual extra via, preserving the original image port even
        # when the added barrel resolves the transition and removes the geometry issue.
        x, y = crossing.suggested_stitching_via_mm
        changed = replace(board, vias=[*board.vias, Via("GND", x, y, 0.3, 0.6, "G1", "G2")])
        fresh = evaluate_crossings(changed, [crossing], 1e8, probe=probe)[0]
        for key in ("loop_nh", "transfer_mohm", "displacement_ma_per_a"):
            assert row["after"][key] == pytest.approx(fresh["before"][key], rel=1e-7)
    assert scan_board_return_paths(board, field_frequency_hz=None).evidence == "geometry_only"


@pytest.mark.analytical
def test_no_invented_bridge_or_missing_displacement_return():
    b = coupon()
    b.vias = b.vias[-1:]
    b.polygons[-1] = CopperPolygon("VCC", "G2", rect())
    report = scan_board_return_paths(b)
    for c in report.crossings:
        row = c.field_result
        assert row["status"] == "baseline_only"
        assert row["before"]["displacement_ma_per_a"] == pytest.approx(1000, rel=0.001)
        assert row["before"]["reactance"] == "capacitive"
        assert "saved_loop_nh" not in row
        assert row["reason"] == "insufficient_ground_contacts"


@pytest.mark.analytical
def test_periodic_fourier_amplitude_delay_and_missing_dc():
    f = np.arange(201) * 1e6
    agg = source(fundamental_hz=1e6, current_peak_a=2.0, rise_time_ns=25.0, duty_cycle=0.25)
    t, v = reconstruct_bounce(f, np.full(len(f), 0.01), agg)
    assert v.mean() == pytest.approx(5.0)
    assert np.interp(100, t, v) == pytest.approx(20.0, abs=0.05)
    assert np.interp(700, t, v) == pytest.approx(0.0, abs=0.05)
    # Pure delay preserves the magnitude spectrum but shifts the waveform by T/8.
    _, delayed = reconstruct_bounce(f, 0.01 * np.exp(-2j * np.pi * f * 125e-9), agg)
    np.testing.assert_allclose(delayed, np.roll(v, len(t) // 8), atol=1e-10)
    _, ac = reconstruct_bounce(f[1:], np.full(len(f) - 1, 0.01), agg)
    np.testing.assert_allclose(ac, v - 5.0, atol=1e-10)
    _, tone = reconstruct_bounce(f, np.full(len(f), 0.01j), replace(agg, waveform="single_tone"))
    assert tone[len(tone) // 4] == pytest.approx(-20.0)
    with pytest.raises(ValueError, match="out_of_band"):
        reconstruct_bounce(f[:4], f[:4], replace(agg, fundamental_hz=5e6))


@pytest.mark.analytical
def test_underdamped_response_and_scan_ranking():
    f = np.arange(301) * 1e6
    s = 2j * np.pi * f
    wn = 2 * np.pi * 25e6
    # Causal second-order bandpass with a brief ringing response after each edge.
    z = 0.05 * (s / wn) / (1 + 0.1 * (s / wn) + (s / wn) ** 2)
    agg = source(fundamental_hz=1e6, current_peak_a=1.0, rise_time_ns=1.0)
    t, v = reconstruct_bounce(f, z, agg)
    assert np.interp(10, t, v) > 30 and np.interp(30, t, v) < -25
    assert abs(np.interp(210, t, v)) < 0.3 * np.interp(10, t, v)
    scan = solve_gnd_return_noise_scan(
        coupon(),
        GndReturnScanConfig(
            dx_mm=0.5,
            n_points=11,
            cursor_freq_hz=100e6,
            aggressors=[agg],
            victims=[NoiseVictimSpec("b", "ADC", "custom", "G1", 13.0, 4.0)],
            reference_point=("G1", 2.0, 2.0),
        ),
    )
    wave = scan.time_domain["waveforms"][0]
    assert scan.summary["peak_victim_gnd_noise_mv"] == pytest.approx(
        max(map(abs, wave["v_bounce_mv"])), abs=0.00051
    )
    assert scan.coupling_matrix[0]["peak_method"] == "periodic_irfft"
    assert scan.local_returns[0]["status"] == "compared"
    assert scan.local_returns[0]["frequency_hz"] == pytest.approx(1e8)
    assert scan.to_dict()["curves"]["transfer_z"]["complex_pairs"][0]["imag_mohm"][-1] != 0.0


# ===========================================================================
# Source: test_return_path.py
# ===========================================================================


@pytest.mark.analytical
def test_continuous_ground_plane_passes() -> None:
    ref_plane = [(0.0, 0.0), (50.0, 0.0), (50.0, 20.0), (0.0, 20.0)]
    trace = [(5.0, 10.0), (45.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[ref_plane],
        net_name="MIPI_CLK_P",
    )

    assert res.passed is True
    assert res.crossings == []
    assert math.isclose(res.coverage_ratio, 1.0, abs_tol=1e-9)


@pytest.mark.analytical
def test_split_reference_plane_detects_exact_crossing() -> None:
    left_plane = [(0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)]
    right_plane = [(22.0, 0.0), (50.0, 0.0), (50.0, 20.0), (22.0, 20.0)]
    trace = [(5.0, 10.0), (45.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[left_plane, right_plane],
        net_name="USB3_TX_P",
    )

    assert res.passed is False
    assert len(res.crossings) == 1
    assert math.isclose(res.uncovered_length_mm, 4.0, abs_tol=1e-6)
    assert math.isclose(res.crossings[0].suggested_stitching_via_mm[0], 20.0, abs_tol=1e-6)
    assert math.isclose(res.coverage_ratio, 0.9, abs_tol=1e-6)


@pytest.mark.analytical
def test_antipad_cutout_crossing_detected() -> None:
    full_plane = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)]
    antipad_void = [(15.0, 8.0), (20.0, 8.0), (20.0, 12.0), (15.0, 12.0)]
    trace = [(0.0, 10.0), (40.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[full_plane],
        ref_cutouts_mm=[antipad_void],
        net_name="DDR_DQS0",
    )

    assert res.passed is False
    assert len(res.crossings) == 1
    assert math.isclose(res.uncovered_length_mm, 5.0, abs_tol=1e-6)


@pytest.mark.analytical
def test_nearby_antipad_crossings_merge_on_same_trace() -> None:
    from eprjphys.core.ir import (
        BoardGeometry,
        CopperPolygon,
        NetInfo,
        StackupLayer,
        TraceSegment,
    )
    from eprjphys.report.rule_catalog import RuleThresholds
    from eprjphys.report.summary import describe_return_path
    from eprjphys.solvers.return_geometry import scan_return_geometry

    # Two adjacent via antipad voids (1.0 mm apart) crossed by two contiguous trace segments
    # on USB_P should merge into a single crossing by default (merge_radius_mm=3.0).
    hole1 = [(10.0, 9.5), (10.6, 9.5), (10.6, 10.5), (10.0, 10.5)]
    hole2 = [(11.6, 9.5), (12.2, 9.5), (12.2, 10.5), (11.6, 10.5)]
    far_hole = [(30.0, 9.5), (30.6, 9.5), (30.6, 10.5), (30.0, 10.5)]
    board = BoardGeometry(
        name="merge_test",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Inner1_GND", index=1, kind="copper", thickness_m=35e-6),
        ],
        nets={
            "USB_P": NetInfo(name="USB_P", is_high_speed=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        traces=[
            TraceSegment(
                net="USB_P",
                layer="TopLayer",
                start_mm=(5.0, 10.0),
                end_mm=(11.1, 10.0),
                width_mm=0.2,
            ),
            TraceSegment(
                net="USB_P",
                layer="TopLayer",
                start_mm=(11.1, 10.0),
                end_mm=(35.0, 10.0),
                width_mm=0.2,
            ),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=[(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)],
                holes_mm=[hole1, hole2, far_hole],
            )
        ],
    )

    merged_rep = scan_return_geometry(board, ["USB_P"], merge_radius_mm=3.0)
    assert len(merged_rep.crossings) == 2
    counts = sorted(c.merged_count for c in merged_rep.crossings)
    assert counts == [1, 2]

    unmerged_rep = scan_return_geometry(board, ["USB_P"], merge_radius_mm=0.0)
    assert len(unmerged_rep.crossings) == 3

    th = RuleThresholds.from_overrides(
        {"returnPathMergeRadiusMm": 4.5, "hotspotMergeRadiusMm": 8.0}
    )
    assert math.isclose(th.return_path_merge_radius_mm, 4.5)
    assert math.isclose(th.hotspot_merge_radius_mm, 8.0)

    desc = describe_return_path(
        net="USB_P",
        layer="TopLayer",
        ref_layer="Inner1_GND",
        kind="antipad_void",
        length_mm=1.2,
        severity_score=1.5,
        stitching_net="GND",
        merged_count=3,
    )
    assert "已合并同线邻近 3 处" in desc["explanation"]
    assert "已合并同线邻近 3 处" in desc["measured_text"]


@pytest.mark.analytical
def test_usb_control_does_not_override_explicit_high_speed_or_data_lanes():
    from eprjphys.core.net_classification import classify_high_speed_net_name as fast

    for name in ("USB_RENUMN", "USB_RE_ENUM", "USB1_ENUM_N"):
        assert not fast(name)
        assert fast(name, marked=True)
    for name in ("USB_N", "USB_P", "USB_DP", "USB_DM", "USB3_TX_N", "USB_CLK"):
        assert fast(name)


@pytest.mark.analytical
@pytest.mark.parametrize("indexed", [False, True])
def test_via_escape_requires_connected_local_gap_with_reference_recovery(indexed):
    from dataclasses import replace

    from eprjphys.core.ir import (
        BoardGeometry,
        CopperPolygon,
        NetInfo,
        StackupLayer,
        TraceSegment,
        Via,
    )
    from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry

    def box(left, right):
        return ((left, 4.6), (right, 4.6), (right, 5.4), (left, 5.4))

    via = Via("USB_N", 2, 5, 0.3, 0.5, "T", "B")
    plane = CopperPolygon("GND", "G", ((0, 0), (10, 0), (10, 10), (0, 10)), (box(1.6, 2.4),))
    board = BoardGeometry(
        name="fanout",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("T", "G", "B"))],
        nets={"USB_N": NetInfo("USB_N"), "GND": NetInfo("GND", is_ground=True)},
        traces=[
            TraceSegment("USB_N", "T", (2, 5), (2.2, 5), 0.15),
            TraceSegment("USB_N", "T", (8, 5), (2.2, 5), 0.15),
        ],
        vias=[via],
        polygons=[plane],
    )

    if indexed:
        # Exercise the spatial-index path (64+ segments) with covered traces.
        board.traces[:0] = [
            TraceSegment("USB_N", "T", (1, 1 + i / 32), (9, 1 + i / 32), 0.02) for i in range(64)
        ]

    def gaps():
        result = scan_return_geometry(board, merge_radius_mm=0)
        return [c for c in result.crossings if c.kind != ReturnPathIssueKind.LAYER_TRANSITION]

    assert not gaps()
    board.vias = [replace(via, net="OTHER")]
    assert gaps()
    board.vias = [via, replace(via, net="OTHER", x_mm=2.45)]
    assert gaps()
    board.vias = [via]
    board.polygons = [replace(plane, holes_mm=(box(1.6, 3.5),))]
    assert len(gaps()) == 2
    board.polygons = [replace(plane, holes_mm=(*plane.holes_mm, box(4, 4.1)))]
    remaining = gaps()
    assert len(remaining) == 1 and remaining[0].kind == ReturnPathIssueKind.SPLIT_CROSSING
    assert math.isclose(remaining[0].length_mm, 0.25, abs_tol=1e-6)
    board.polygons = [plane]
    board.traces.pop()
    assert gaps()  # Entire trace ends in the void.


# ===========================================================================
# Source: test_return_voids.py
# ===========================================================================


def _ring(poly):
    return tuple(poly.exterior.coords)[:-1]


def _board():
    return BoardGeometry(
        name="escapes",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("T", "G", "V", "B"))],
        nets={"USB_N": NetInfo("USB_N"), "GND": NetInfo("GND", is_ground=True)},
        traces=[TraceSegment("USB_N", "T", (2, 5), (8, 5), 0.12)],
        vias=[Via("USB_N", 2, 5, 0.25, 0.5, "T", "B")],
        polygons=[
            CopperPolygon(
                "GND", "G", _ring(sh.box(0, 0, 10, 10)), (_ring(sh.box(1.6, 4.6, 2.4, 5.4)),)
            )
        ],
    )


def _gaps(board, **kwargs):
    report = scan_return_geometry(board, transition_metric="euclidean", **kwargs)
    return [c for c in report.crossings if c.kind != ReturnPathIssueKind.LAYER_TRANSITION]


@pytest.mark.analytical
def test_pin_functions_outrank_imported_names_and_survive_worker_roundtrip():
    board = _board()
    pins = {
        "USB_CLK_AUX": "RENUMN",  # A misleading name is inferred fast on import.
        "USB_RENUMN": "USB_RENUMN",
        "N004": "USB_OTG_FS_DM",
        "N005": "D+",
        "USB_N": "PA11/USB_DM",
        "GPIO3": "PA11/USB_DM",
    }
    board.nets = {n: _classify_net(n, set(pins)) for n in pins}
    functions = {str(i): label for i, label in enumerate(pins.values())}
    board.components = [Component("U1", "IC", "T", 2, 1, pin_functions=functions)]
    board.pads = [Pad("U1", str(i), n, "T", i, 1, 0.3, 0.3) for i, n in enumerate(pins)]
    board.design_rules = BoardDesignRules(hole_clearance_mm=0.23)
    assert board.nets["USB_CLK_AUX"].is_high_speed
    expected = {"N004", "N005", "USB_N"}
    assert board_high_speed_nets(board, set(pins)) == expected
    assert set(scan_return_geometry(board).scanned_nets) == expected
    copy = board_geometry_from_dict(json.loads(json.dumps(board_geometry_to_dict(board))))
    assert board_high_speed_nets(copy, set(pins)) == expected
    assert copy.design_rules == board.design_rules
    assert compute_geometry_hash(copy) == compute_geometry_hash(board)
    copy.components[0].pin_functions["0"] = "USB_DP"
    assert is_high_speed_net("USB_CLK_AUX", copy)
    assert compute_geometry_hash(copy) != compute_geometry_hash(board)
    assert compute_geometry_hash(replace(board, design_rules=None)) != compute_geometry_hash(board)
    board.nets["USB_CLK_AUX"] = NetInfo("USB_CLK_AUX", is_high_speed=True)
    assert is_high_speed_net("USB_CLK_AUX", board)
    assert scan_return_geometry(board, ["USB_RENUMN"]).scanned_nets == ["USB_RENUMN"]


@pytest.mark.analytical
def test_usb_identity_alone_is_not_a_lane():
    for name in (
        "USB_ID",
        "USB_CC1",
        "USB_PWR",
        "USB_SUSPEND_N",
        "USB_MODE",
        "PA1/USB_RENUMN",
        "USB_DP_PULLUP",
        "USB_DM_DISCONNECT",
    ):
        assert not is_high_speed_net(name)
    for name in ("USB3_SSTX1N", "USB_OTG_FS_DP", "USB1DM", "USB_N", "USB_P", "USB_CLK"):
        assert is_high_speed_net(name)


@pytest.mark.analytical
@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_escape_and_short_slot_survive_changes_in_segmentation(indexed, reverse):
    board = _board()
    trace = board.traces[0]
    # Two sub-threshold stubs at the via, then recovery precisely at an EDA joint.
    xs = [2, 2.025, 2.04, 2.402, 2.46, 3, 3.04, 3.08, 8]
    board.traces = [
        replace(trace, start_mm=(a, 5), end_mm=(b, 5)) for a, b in zip(xs[:-1], xs[1:], strict=True)
    ]
    if reverse:
        board.traces = [
            replace(t, start_mm=t.end_mm, end_mm=t.start_mm) for t in board.traces[::-1]
        ]
    if indexed:
        board.traces.extend(
            replace(trace, start_mm=(1, i / 30 + 1), end_mm=(9, i / 30 + 1)) for i in range(64)
        )
    assert not _gaps(board)
    assert scan_return_geometry(board).screened_via_escapes == 1
    # A second opening, entirely outside the escape and close enough to merge.
    plane = board.polygons[0]
    board.polygons = [replace(plane, holes_mm=(*plane.holes_mm, _ring(sh.box(3, 4.9, 3.08, 5.1))))]
    (gap,) = _gaps(board, min_gap_mm=0.15)
    assert gap.kind == "split_crossing" and not gap.antipad_vias
    assert gap.length_mm == pytest.approx(0.20)
    assert not _gaps(board, min_gap_mm=0.21)


@pytest.mark.analytical
@pytest.mark.parametrize(
    "change",
    [
        {"net": "GND"},
        {"net": ""},
        {"is_tht_pad": True},
        {"drill_mm": 0.0},
        {"pad_mm": 0.95},
        {"start_layer": "V", "end_layer": "B"},
        {"end_layer": "missing"},
        {"x_mm": 2.45},  # close to the midpoint but outside the actual cutout
    ],
)
def test_no_aperture_attribution_without_compatible_barrel(change):
    board = _board()
    board.vias = [replace(board.vias[0], **change)]
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing"
    assert not gap.antipad_vias


@pytest.mark.analytical
def test_foreign_aperture_and_separate_layer_transition_are_retained():
    board = _board()
    own = scan_return_geometry(board, transition_metric="euclidean")
    assert own.screened_via_escapes == 1 and own.layer_transitions
    board.vias = [replace(board.vias[0], net="IO")]
    (gap,) = _gaps(board)
    assert gap.kind == "antipad_void"
    (barrel,) = gap.antipad_vias
    assert (barrel.net, barrel.ref_layer, barrel.x_mm, barrel.y_mm) == ("IO", "G", 2, 5)
    # A branch off the escape prevents automatic exemption even with a matching barrel.
    board.vias = _board().vias
    board.traces.append(TraceSegment("USB_N", "T", (2, 5), (2, 8), 0.12))
    assert _gaps(board)


@pytest.mark.analytical
def test_via_in_long_slot_is_not_an_antipad_even_if_crossed_on_short_axis():
    board = _board()
    board.polygons[0] = replace(board.polygons[0], holes_mm=(_ring(sh.box(1.6, 2, 2.4, 9)),))
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and gap.length_mm == pytest.approx(0.46)


@pytest.mark.analytical
def test_real_power_plane_absence_retains_the_entire_run_between_vias():
    board = _board()
    board.traces = [TraceSegment("USB_P", "B", (2, 5), (6.572, 5), 0.16)]
    board.vias = [Via("USB_P", x, 5, 0.25, 0.5, "T", "B") for x in (2, 6.572)]
    board.polygons.append(
        CopperPolygon("VCC", "V", _ring(sh.box(0, 0, 10, 10)), (_ring(sh.box(1.6, 4.6, 7, 5.4)),))
    )
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and gap.ref_layer == "V"
    assert gap.length_mm == pytest.approx(4.572)
    board.polygons.append(CopperPolygon("+5V", "V", _ring(sh.box(3, 4, 5, 6))))
    assert len(_gaps(board, merge_radius_mm=0)) == 2


@pytest.mark.analytical
def test_shared_opening_requires_local_arc_support_and_flags_crossing_a_neighbor():
    board = _board()
    # Two overlapping antipads produce just one interior ring.
    opening = sh.union_all([sh.Point(x, 5).buffer(0.4) for x in (2, 2.65)])
    board.polygons[0] = replace(board.polygons[0], holes_mm=(_ring(opening),))
    board.vias.append(replace(board.vias[0], net="IO", x_mm=2.65))
    (gap,) = _gaps(board)
    assert gap.kind == "antipad_void"
    assert {v.net for v in gap.antipad_vias} == {"IO", "USB_N"}
    board.vias.pop()
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and not gap.antipad_vias


@pytest.mark.analytical
def test_strict_stripline_missing_one_plane_cannot_pass():
    board = _board()
    board.traces[0] = replace(board.traces[0], layer="V", start_mm=(3, 5))
    assert not _gaps(board)
    (gap,) = _gaps(board, require_all_stripline_refs=True)
    assert gap.kind == "split_crossing" and gap.length_mm == pytest.approx(5.0)
    assert gap.ref_layer == "B"


@pytest.mark.analytical
def test_distinct_void_near_verified_via_and_refilled_opening():
    board = _board()
    plane = board.polygons[0]
    board.polygons[0] = replace(
        plane, holes_mm=(*plane.holes_mm, _ring(sh.box(2.53, 4.97, 2.56, 5.03)))
    )
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing"
    assert gap.length_mm == pytest.approx(0.15)
    board.polygons.append(CopperPolygon("GND", "G", _ring(sh.box(1.8, 4.8, 2.2, 5.2))))
    remaining = _gaps(board, merge_radius_mm=0)
    assert len(remaining) == 2
    assert all(c.kind == "split_crossing" for c in remaining)


@pytest.mark.integration
@pytest.mark.analytical
@pytest.mark.integration
def test_evidence_survives_worker_and_audit_cache_roundtrip():
    from eprjphys.server.http_bridge import (
        _reconstruct_return_path_crossings,
        _restore_crossing,
    )
    from eprjphys.solvers.plugin_contract import serialize_solver_result

    board = _board()
    board.vias[0] = replace(board.vias[0], net="IO")
    board.traces = [
        TraceSegment("USB_N", "T", (2, 5), (2.3, 5), 0.12),
        TraceSegment("USB_N", "T", (2.3, 5), (8, 5), 0.12),
    ]
    (gap,) = _gaps(board)
    raw = json.loads(json.dumps(serialize_solver_result(gap)))
    for item in (_restore_crossing(raw), _reconstruct_return_path_crossings([raw])[0]):
        assert item.antipad_vias == gap.antipad_vias
        assert len(item.antipad_vias) == 1
        assert item.merged_count == 2
        assert item.length_mm == pytest.approx(0.46)

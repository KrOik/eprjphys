"""Physics verification tests for the 2.5D R(f)+jwL+jwC copper GND return & noise solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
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
from eprjphys.core.units import oz_to_m
from eprjphys.solvers.dc_ir_25d import TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    auto_identify_gnd_noise_setup,
    decap_admittance_s,
    noise_spectrum_current_a,
    parse_capacitance_farads,
    parse_gnd_scan_config,
    sheet_impedance_ohm_per_sq,
    skin_depth_m,
    solve_gnd_return_noise_scan,
    via_partial_inductance_h,
)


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


@pytest.mark.parametrize(
    "fixture_path",
    [
        "src/eprjphys/demo/eprjphys_demo.epro2",
        "tests/fixtures/public/mini_2layer.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
    ],
)
def test_real_fixtures_identify_and_scan_cleanly(fixture_path: str) -> None:
    board = load_board(fixture_path)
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

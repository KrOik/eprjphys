"""Analytical physics regression tests for confirmed SI silent calculation bugs."""

from __future__ import annotations

import base64
import io
import math
import zipfile
from dataclasses import replace

import numpy as np
import pytest

from eprjphys.core.intent import LoadGroupIntent, LoadStep, PowerIntent, PowerRailIntent
from eprjphys.core.interface_profiles import GENERIC, PROFILES, InterfaceProfile
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetClassSpec,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.board_studies import run_study
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.joint_fields import JointFields
from eprjphys.solvers.peec_25d import cross_section
from eprjphys.solvers.si_chain import plate_impedance
from eprjphys.solvers.si_channel import analyze_channel
from eprjphys.solvers.si_crosstalk import scan_crosstalk
from eprjphys.solvers.si_export import compact_spice, export_bus
from eprjphys.solvers.si_eye import ctle_response
from eprjphys.solvers.si_line_rlgc import LineSpec
from eprjphys.solvers.si_route import Lane, build_lane
from eprjphys.solvers.si_via_ladder import (
    ViaSpec,
    _stub_parameters,
    via_from_board,
    via_scattering,
)
from eprjphys.solvers.switcher_noise import solve_crosstalk
from eprjphys.solvers.xs_field_2d import (
    CrossSection2D,
    ReferenceCopperIndex,
    extract_cross_section,
    solve_cross_section,
)


def _rect_poly(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


# ---------------------------------------------------------------------------
# 1. Bug 1: Switcher crosstalk Lenz's law polarity & homogeneous stripline FEXT=0
# ---------------------------------------------------------------------------
def test_switcher_crosstalk_lenz_law_and_homogeneous_stripline_zero_fext():
    """In a homogeneous stripline (v_even == v_odd) with matched forward traveling wave
    I_sw = V_sw / Z0, capacitive and inductive couplings cancel at the far end (FEXT = 0)
    and add constructively (+2 * V_cap > 0) at the near end (NEXT)."""
    h_mm = 0.20
    er = 4.2
    w_mm = 0.25
    gap_mm = 0.40
    cu_m = 35e-6
    cs = cross_section(w_mm, h_mm, er, gap_mm, w_mm, 0.0, h_mm)
    z0 = float(cs["z0_ohm"])

    stackup = [
        StackupLayer("G_TOP", 0, "copper", cu_m),
        StackupLayer("D1", 1, "dielectric", h_mm * 1e-3, permittivity=er, loss_tangent=0.0),
        StackupLayer("SIG", 2, "copper", cu_m),
        StackupLayer("D2", 3, "dielectric", h_mm * 1e-3, permittivity=er, loss_tangent=0.0),
        StackupLayer("G_BOT", 4, "copper", cu_m),
    ]
    outline = _rect_poly(-5.0, -5.0, 35.0, 10.0)
    polygons = [
        CopperPolygon("GND", "G_TOP", outline),
        CopperPolygon("GND", "G_BOT", outline),
    ]
    y_vic = 0.0
    y_agg = w_mm + gap_mm
    sw_seg = TraceSegment("SW", "SIG", (0.0, y_agg), (20.0, y_agg), w_mm)
    # Victim trace from x=0 (near end) to x=20 (far end)
    vic_seg = TraceSegment("VIC", "SIG", (0.0, y_vic), (20.0, y_vic), w_mm)

    vin_v = 24.0
    i_matched = vin_v / z0

    # Receiver defaults to the final node; reverse the victim to probe the physical near end.
    board_fwd = BoardGeometry(
        "fwd",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=polygons,
        traces=[sw_seg, TraceSegment("VIC", "SIG", (0.0, y_vic), (20.0, y_vic), w_mm)],
    )
    board_rev = BoardGeometry(
        "rev",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=polygons,
        traces=[sw_seg, TraceSegment("VIC", "SIG", (20.0, y_vic), (0.0, y_vic), w_mm)],
    )
    common_cfg = {
        "switchers": [
            {
                "net": "SW",
                "vin_v": vin_v,
                "vout_v": 5.0,
                "current_a": i_matched,
                "qrr_nc": 0.0,
                "rise_ns": 2.0,
                "fall_ns": 2.0,
                "frequency_khz": 1000.0,
            }
        ],
        "victims": ["VIC"],
        "harmonics": 64,
        "receivers": {
            "VIC": {
                "driver_ohm": z0,
                "termination_ohm": z0,
                "input_pf": 0.0,
                "loss_tangent": 0.0,
            }
        },
    }
    w_fwd = np.asarray(
        solve_crosstalk(board_fwd, common_cfg)["sources"][0]["victims"][0]["low"]["full"][
            "waves_mv"
        ]
    )
    w_rev = np.asarray(
        solve_crosstalk(board_rev, common_cfg)["sources"][0]["victims"][0]["low"]["full"][
            "waves_mv"
        ]
    )
    # Probe the physical ends explicitly: sorting by peak hides a polarity reversal.
    fext_waves, next_waves = w_fwd, w_rev
    half_src = [
        replace(sw_seg, end_mm=(10.0, y_agg)),
        replace(sw_seg, start_mm=(10.0, y_agg)),
    ]
    subdivided = replace(board_fwd, traces=[*half_src, vic_seg])
    w_split = solve_crosstalk(subdivided, common_cfg)["sources"][0]["victims"][0]["low"]["full"]["waves_mv"]
    np.testing.assert_allclose(w_split, w_fwd, atol=1e-8)

    v_cap_fext_pk = float(np.max(np.abs(fext_waves[0])))
    v_tot_fext_pk = float(np.max(np.abs(fext_waves[3])))
    assert v_cap_fext_pk > 1.0
    # FEXT cancellation in homogeneous stripline: residual < 5% of capacitive component alone
    assert v_tot_fext_pk < 0.05 * v_cap_fext_pk

    # At NEXT: positive dV/dt & positive dI/dt produce same-polarity positive pulse (~2 * V_cap)
    idx_cap_pos = int(np.argmax(next_waves[0]))
    assert next_waves[0, idx_cap_pos] > 1.0
    assert next_waves[1, idx_cap_pos] > 0.9 * next_waves[0, idx_cap_pos]
    assert next_waves[3, idx_cap_pos] == pytest.approx(2.0 * next_waves[0, idx_cap_pos], rel=0.06)


# ---------------------------------------------------------------------------
# 2. Bug 2: Single-ended high-Z CMOS channel normalization (DC |H(0)| <= 1.0)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("profile_name", ["ddr4dq", "qspi", "rgmii", "spi"])
def test_single_ended_cmos_profiles_preserve_passive_dc_gain_and_nominal_swing(profile_name):
    prof = PROFILES[profile_name]
    assert not prof.is_terminated_swing
    # Electrically short 5 mm lossless/low-loss 50-ohm trace
    line = LineSpec(5.0, 50.0, 3.2, 0.25, 0.035, 4.2, 0.005, "smooth", 0.15, True)
    lane = Lane((f"{profile_name.upper()}_SIG",), [[("line", line)]], 0.0, [], [], [])
    out = analyze_channel(lane, prof, points=257)
    h_ri = np.asarray(out["spectrum"]["h"])
    h_dc = complex(h_ri[0, 0], h_ri[0, 1])
    assert abs(h_dc) <= 1.0 + 1e-6
    assert abs(h_dc) == pytest.approx(prof.rx_ohm / (prof.tx_ohm + prof.rx_ohm), rel=1e-4)
    # Short trace without ringing cannot open eye above nominal driver swing_mv (800 mV)
    assert out["eye"]["height_mv"] <= prof.swing_mv * 1.05
    # Isolate amplitude normalization from the nominal pin-capacitance RC bandwidth.
    unloaded = analyze_channel(lane, replace(prof, rx_pf=0.0), points=257)
    assert prof.swing_mv * 0.95 < unloaded["eye"]["height_mv"] < prof.swing_mv * 1.05


# ---------------------------------------------------------------------------
# 3. Bug 3: 2L CPWG Z0 consistency & 85/90-ohm differential port reference impedance
# ---------------------------------------------------------------------------
def test_cpwg_2layer_impedance_matches_between_scanner_and_channel_solver():
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 1.53e-3, permittivity=4.5, loss_tangent=0.018),
        StackupLayer("BottomLayer", 2, "copper", 35e-6),
    ]
    w_mm = 0.60
    g_mm = 0.15
    half = 0.5 * w_mm + g_mm
    board = BoardGeometry(
        "cpwg_2l",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True), "RF_CLK": NetInfo("RF_CLK", is_high_speed=True)},
        polygons=[
            CopperPolygon("GND", "BottomLayer", _rect_poly(0.0, -10.0, 30.0, 10.0)),
            CopperPolygon("GND", "TopLayer", _rect_poly(0.0, half, 30.0, 10.0)),
            CopperPolygon("GND", "TopLayer", _rect_poly(0.0, -10.0, 30.0, -half)),
        ],
        traces=[TraceSegment("RF_CLK", "TopLayer", (2.0, 0.0), (28.0, 0.0), w_mm)],
    )
    rep = scan_board_impedance(board, nets=["RF_CLK"])
    se_z0 = rep.single_ended_checks[0].z0_ohm
    lane = build_lane(board, "RF_CLK")
    ch = analyze_channel(lane, GENERIC, points=257)
    lane_z0 = ch["trace_impedance_ohm"][0]
    assert lane_z0 == pytest.approx(se_z0, rel=1e-4)
    assert abs(lane_z0 - 50.0) < 4.0


@pytest.mark.parametrize(
    ("profile_name", "zdiff_ohm"),
    [("pcie4", 85.0), ("usb32gen2", 90.0)],
)
def test_differential_channel_uses_profile_reference_impedance_for_sdd11_and_tdr(
    profile_name, zdiff_ohm
):
    prof = PROFILES[profile_name]
    assert prof.target_zdiff_ohm == zdiff_ohm
    # Ideal uncoupled pair whose odd/even modes are both matched to zdiff_ohm / 2
    z_leg = zdiff_ohm / 2.0
    spec = LineSpec(25.0, z_leg, 3.3, 0.8, 0.035, 4.1, 0.0002, "smooth", 0.12, False)
    lane = Lane(("TX_P", "TX_N"), [[("line", spec)], [("line", spec)]], 0.0, [], [], [])
    res = analyze_channel(lane, prof, points=513)
    assert res["mixed_mode"]["differential_ref_ohm"] == pytest.approx(zdiff_ohm)
    # Perfectly matched 85/90-ohm line wrt its own protocol Zdiff must have deep return loss (>40 dB)
    assert res["return_loss_db"] > 40.0
    assert res["mixed_mode"]["sdd11_db"] < -40.0
    mid_tdr_z = float(np.median(res["tdr"]["z_ohm"][10:60]))
    assert mid_tdr_z == pytest.approx(zdiff_ohm, rel=0.02)
    # On a *lossy* nominally matched line, check RLGC S11 rather than
    # claiming an arbitrary 40 dB bound despite nonzero conductor losses.
    from eprjphys.solvers.si_line_rlgc import line_abcd

    lossy = replace(spec, width_mm=0.22, tan_delta=0.002)
    physical = replace(lane, modes=[[("line", lossy)], [("line", lossy)]])
    r = analyze_channel(physical, prof, points=513)
    f = np.asarray(r["spectrum"]["frequency_hz"])
    abcd = line_abcd(f, lossy)
    a, b, c, d = abcd[:, 0, 0], abcd[:, 0, 1], abcd[:, 1, 0], abcd[:, 1, 1]
    gamma = abs((a + b/z_leg - c*z_leg - d) / (a + b/z_leg + c*z_leg + d))
    band = np.r_[0.1*prof.nyquist_hz, f[(f > 0.1*prof.nyquist_hz) & (f < prof.nyquist_hz)], prof.nyquist_hz]
    assert r["return_loss_db"] == pytest.approx(-20*np.log10(np.interp(band, f, gamma).max()))



# ---------------------------------------------------------------------------
# 4. Bug 3.3 & #16 Bug 2: Arc trace path_length_mm preservation & SE ReferenceCuts
# ---------------------------------------------------------------------------
def test_curved_differential_pair_preserves_arc_length_and_eliminates_phantom_skew():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("D1", 1, "dielectric", 0.15e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    # P leg is a semicircle of chord 10 mm and true arc length 5*pi = 15.707963 mm;
    # N leg is a straight trace of identical physical length 5*pi mm!
    arc_len = 5.0 * math.pi
    board = BoardGeometry(
        "arc_pair",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(-5.0, -10.0, 25.0, 15.0))],
        traces=[
            TraceSegment(
                "SER_P",
                "Top",
                (0.0, 0.0),
                (10.0, 0.0),
                0.22,
                is_arc=True,
                arc_length_mm=arc_len,
                arc_mid_mm=(5.0, 5.0),
            ),
            TraceSegment("SER_N", "Top", (0.0, -2.0), (arc_len, -2.0), 0.22),
        ],
    )
    lane = build_lane(board, ("SER_P", "SER_N"))
    p_len = sum(p.length_mm for kind, p in lane.modes[0] if kind == "line")
    n_len = sum(p.length_mm for kind, p in lane.modes[1] if kind == "line")
    assert p_len == pytest.approx(arc_len, rel=1e-6)
    assert n_len == pytest.approx(arc_len, rel=1e-6)
    assert abs(lane.skew_ps) < 0.05


def test_single_ended_trace_crossing_plane_split_emits_detour_warning_and_reflection():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("D1", 1, "dielectric", 0.15e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    solid_board = BoardGeometry(
        "se_solid",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(0.0, -5.0, 30.0, 5.0))],
        traces=[TraceSegment("CLK", "Top", (2.0, 0.0), (28.0, 0.0), 0.26)],
    )
    # 4 mm wide plane split in the middle [13, 17]
    split_board = replace(
        solid_board,
        polygons=[
            CopperPolygon("GND", "GND_L", _rect_poly(0.0, -5.0, 13.0, 5.0)),
            CopperPolygon("GND", "GND_L", _rect_poly(17.0, -5.0, 30.0, 5.0)),
        ],
    )
    lane_solid = build_lane(solid_board, "CLK")
    lane_split = build_lane(split_board, "CLK")
    assert "local_reference_detour_estimate" not in lane_solid.warnings
    assert "local_reference_detour_estimate" in lane_split.warnings
    res_solid = analyze_channel(lane_solid, GENERIC, points=257)
    res_split = analyze_channel(lane_split, GENERIC, points=257)
    assert res_split["return_loss_db"] < res_solid["return_loss_db"] - 6.0


# ---------------------------------------------------------------------------
# 5. Bug 4: xs_field_2d unbacked layer & field_2d mid-segment plane split
# ---------------------------------------------------------------------------
def test_xs_field_2d_rejects_pure_neumann_and_detects_missing_reference_layer_pour():
    # Pure Neumann cross-section with slot wider than entire mesh domain must raise ValueError
    bad_xs = CrossSection2D(width_mm=0.30, h_mm=0.20, slots_mm=((-50.0, 50.0),))
    with pytest.raises(ValueError, match="no reference ground"):
        solve_cross_section(bad_xs, backend="fvm", resolution=6, cache_size=0)
    with pytest.raises(ValueError, match="no reference ground"):
        solve_cross_section(bad_xs, backend="fem", resolution=6, cache_size=0)

    # 2-layer board where TopLayer has a local ground pad/pour far away, while BottomLayer
    # has NO ground pour at all: BottomLayer must get a full-window slot, NOT slots_mm == ()!
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 0.20e-3, permittivity=4.2),
        StackupLayer("Bot", 2, "copper", 35e-6),
    ]
    seg = TraceSegment("SIG", "Top", (0.0, 0.0), (20.0, 0.0), 0.35)
    board_no_bot = BoardGeometry(
        "no_bot_ref",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "Top", _rect_poly(40.0, 40.0, 45.0, 45.0))],
        traces=[seg],
    )
    # A real coplanar ground strip still provides a finite return without
    # bottom copper. Adding an actual bottom ground lowers that impedance.
    side_ground = CopperPolygon("GND", "Top", _rect_poly(-1.0, 0.55, 21.0, 0.9))
    unbacked = replace(board_no_bot, polygons=[side_ground])
    backed = replace(unbacked, polygons=[
        side_ground, CopperPolygon("GND", "Bot", _rect_poly(-1, -4, 21, 4))
    ])
    def z0(board):
        return scan_board_impedance(board, nets=["SIG"], solver="field_2d").single_ended_checks[0].z0_ohm
    assert z0(unbacked) > 1.5 * z0(backed)
    # No local return conductor exists: a finite single-ended Z0 is not defined.
    report = scan_board_impedance(board_no_bot, nets=["SIG"], solver="field_2d")
    assert not report.passed and not report.single_ended_checks
    assert not report.unresolved_sections[0]["available"]
    assert "no reference ground" in report.unresolved_sections[0]["reason"]
    # A formula survey can still request a field preview. Keep unavailable
    # field data separate from any nominal formula impedance.
    nominal = run_study(board_no_bot, PowerIntent(), "fabband", {
        "nets": ["SIG"], "solver": "formula", "fields": True, "compare": False,
    })
    assert not nominal["section"]["available"]
    assert "z0_ohm" not in nominal["section"]


def test_field_2d_scanner_splits_segment_crossing_plane_gap_and_reports_step():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Prepreg", 1, "dielectric", 0.20e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    # Single 30 mm trace (0 -> 30): [0, 10] and [20, 30] over solid GND (20 mm total),
    # while midpoint x=15 sits inside a 10 mm void [10, 20]!
    seg = TraceSegment("NET_SPLIT", "Top", (0.0, 5.0), (30.0, 5.0), 0.36)
    board_solid = BoardGeometry(
        "solid_ref",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(-5.0, 0.0, 35.0, 10.0))],
        traces=[seg],
    )
    board_void = replace(
        board_solid,
        polygons=[
            CopperPolygon("GND", "GND_L", _rect_poly(-5.0, 0.0, 10.0, 10.0)),
            CopperPolygon("GND", "GND_L", _rect_poly(20.0, 0.0, 35.0, 10.0)),
        ],
    )
    board_all_void = replace(
        board_solid,
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(60.0, 0.0, 70.0, 10.0))],
    )
    z_solid = scan_board_impedance(board_solid, nets=["NET_SPLIT"], solver="field_2d").single_ended_checks[0].z0_ohm
    chk_partial = scan_board_impedance(board_void, nets=["NET_SPLIT"], solver="field_2d").single_ended_checks[0]
    z_all_void = scan_board_impedance(board_all_void, nets=["NET_SPLIT"], solver="field_2d").single_ended_checks[0].z0_ohm

    expected_weighted = (20.0 * z_solid + 10.0 * z_all_void) / 30.0
    assert chk_partial.z0_ohm == pytest.approx(expected_weighted, rel=0.05)
    assert chk_partial.max_step_ohm > 25.0


# ---------------------------------------------------------------------------
# 6. Bug 5 & Bug 6: scan_crosstalk Guard GND pour & CAD-invariant diff crosstalk
# ---------------------------------------------------------------------------
def test_scan_crosstalk_recognizes_intervening_coplanar_ground_guard_pour():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 0.25e-3, permittivity=4.3),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    # Victim at y=0 (w=0.25), Aggressor at y=0.85 (w=0.25) -> edge gap = 0.60 mm.
    # Guard GND strip centered at y=0.425 (width 0.30 mm -> y in [0.275, 0.575]).
    traces = [
        TraceSegment("VIC_CLK", "Top", (0.0, 0.0), (25.0, 0.0), 0.25),
        TraceSegment("AGG_CLK", "Top", (0.0, 0.85), (25.0, 0.85), 0.25),
    ]
    base_board = BoardGeometry(
        "xtalk_no_guard",
        stackup=stackup,
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "VIC_CLK": NetInfo("VIC_CLK", is_high_speed=True),
            "AGG_CLK": NetInfo("AGG_CLK", is_high_speed=True),
        },
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(-5.0, -5.0, 30.0, 5.0))],
        traces=traces,
    )
    guarded_board = replace(
        base_board,
        polygons=[
            *base_board.polygons,
            CopperPolygon("GND", "Top", _rect_poly(0.0, 0.275, 25.0, 0.575)),
        ],
    )
    r_no_guard = scan_crosstalk(
        base_board, nets=["VIC_CLK"], sources=["AGG_CLK"], threshold_pct=0.0, refine=True
    )["segments"][0]
    r_guarded = scan_crosstalk(
        guarded_board, nets=["VIC_CLK"], sources=["AGG_CLK"], threshold_pct=0.0, refine=True
    )["segments"][0]
    assert r_guarded["method"] in ("fem", "fvm")
    assert r_guarded["next_pct"] < 0.5 * r_no_guard["next_pct"]
    assert r_guarded["mutual_pf"] < 0.4 * r_no_guard["mutual_pf"]


def test_differential_crosstalk_invariant_to_segment_subdivision_and_direction():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 0.20e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    # Aggressor centered at y=0; DIFF_P at y=+0.50 (1 segment 0->30);
    # DIFF_N at y=-0.50 (split into 2 reversed segments 30->15 and 15->0)!
    board = BoardGeometry(
        "sym_diff_xtalk",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "GND_L", _rect_poly(-5.0, -5.0, 35.0, 5.0))],
        traces=[
            TraceSegment("AGG_CLK", "Top", (0.0, 0.0), (30.0, 0.0), 0.20),
            TraceSegment("DIFF_P", "Top", (0.0, 0.50), (30.0, 0.50), 0.20),
            TraceSegment("DIFF_N", "Top", (30.0, -0.50), (15.0, -0.50), 0.20),
            TraceSegment("DIFF_N", "Top", (15.0, -0.50), (0.0, -0.50), 0.20),
        ],
    )
    res = scan_crosstalk(
        board,
        nets=["DIFF_P", "DIFF_N"],
        sources=["AGG_CLK"],
        rise_ps=500.0,
        threshold_pct=0.0,
    )
    assert res["segments"]
    for row in res["segments"]:
        assert row["differential_next_pct"] == pytest.approx(0.0, abs=1e-6)
        assert row["differential_fext_pct"] == pytest.approx(0.0, abs=1e-6)
        assert row["common_next_pct"] > 0.5

    # Equal coupled lengths on disjoint sections of one source are not
    # balanced and must not cancel just because the totals happen to match.
    separated = replace(board, traces=[
        board.traces[0],
        replace(board.traces[1], end_mm=(15, 0.5)),
        board.traces[2],
    ])
    distinct = scan_crosstalk(
        separated, nets=["DIFF_P", "DIFF_N"], sources=["AGG_CLK"],
        rise_ps=500, threshold_pct=0,
    )["segments"]
    assert len(distinct) == 2
    for row in distinct:
        assert row["differential_next_pct"] == pytest.approx(row["next_pct"])
        assert row["differential_fext_pct"] == pytest.approx(row["fext_pct"])



# ---------------------------------------------------------------------------
# 7. Bug 7: Via radial plate open boundary & N=1 return via continuity
# ---------------------------------------------------------------------------
def test_via_plate_unbridged_cavity_is_not_dc_shorted_and_degrades_without_return_via():
    spec_none = ViaSpec(spans_mm=(0.4,), returns_mm=())
    spec_near = ViaSpec(spans_mm=(0.4,), returns_mm=(0.8,))
    f = np.array([0.0, 1e8, 2e9, 10e9])
    z_none = plate_impedance(f, spec_none, 0.4)
    z_near = plate_impedance(f, spec_near, 0.4)
    # No return via -> open DC cavity (|Z(0)| >> 1 kOhm), NOT 2 mOhm!
    assert abs(z_none[0]) > 1e5
    assert abs(z_near[0]) == pytest.approx(0.002, rel=1e-6)
    # Across RF/microwave band, missing return via has higher cavity impedance and worse |S21|
    s_none = via_scattering(np.array([2e9, 6e9, 12e9]), spec_none)
    s_near = via_scattering(np.array([2e9, 6e9, 12e9]), spec_near)
    assert np.all(np.abs(s_none[:, 1, 0]) < np.abs(s_near[:, 1, 0]))
    # Passivity check
    sv = np.linalg.svd(s_none, compute_uv=False)
    assert float(sv.max()) <= 1.0 + 1e-9

    # N=1 standalone return via stub radius follows exact two-wire formula smoothly
    s1 = ViaSpec(drill_mm=0.25, pad_mm=0.5, antipad_mm=0.8, stub_mm=1.0, stub_planes_mm=(0.5,), returns_mm=(1.2,))
    _, _, _, r_eq_1 = _stub_parameters(s1, entry=False)
    expected_r1 = 1.2 * (2.0 * 1.2 / 0.25)
    assert r_eq_1 == pytest.approx(expected_r1, rel=1e-6)


# ---------------------------------------------------------------------------
# 8. Bug 8 & #11 Bug 7: SPICE PWL t=0 & profile terminations + poles/fidelity_budget_db
# ---------------------------------------------------------------------------
def test_spice_export_pwl_starts_at_t0_uses_profile_terminations_and_forwards_options():
    line = LineSpec(15.0, 42.5, 3.2, 0.22, 0.035, 4.1, 0.015, "hvlp", 0.12, False)
    pair_lane = Lane(("PCIE_TX_P", "PCIE_TX_N"), [[("line", line)], [("line", line)]], 0.0, [], [], [])
    se_lane = Lane(("DDR_DQ0",), [[("line", replace(line, z0_ohm=50.0))]], 0.0, [], [], [])
    f = np.linspace(0.0, 20e9, 129)

    bundle = export_bus(
        [pair_lane, se_lane],
        [PROFILES["pcie4"], PROFILES["ddr4dq"]],
        f,
        poles=16,
        fidelity_budget_db=0.35,
    )
    assert bundle["fidelity"][0]["poles"] == 16
    assert bundle["fidelity"][0]["fidelity_budget_db"] == pytest.approx(0.35)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(bundle["zip_base64"]))) as zf:
        pcie_cir = zf.read("lane1/ngspice_eye.cir").decode()
        ddr_cir = zf.read("lane2/ngspice_eye.cir").decode()
    # PCIe4 bench uses 42.5-ohm per-leg terminations, Clp 0.45pF, and explicit "+ 0 " PWL anchor
    assert "Rsp sp pi 42.5" in pcie_cir
    assert "Rlp po 0 42.5" in pcie_cir
    assert "Clp po 0 4.5e-13" in pcie_cir
    assert "\n+ 0 " in pcie_cir
    # DDR4 DQ bench uses 50-ohm driver, 1e6 high-Z receiver, 3 pF load, and 1x rail-to-rail swing (+/-0.4 V)
    assert "Rsp sp pi 50" in ddr_cir
    assert "Rlp po 0 1e+06" in ddr_cir
    assert "Clp po 0 3e-12" in ddr_cir
    assert "0.4" in ddr_cir and "0.8" not in ddr_cir.split("PWL(")[1].split("+ )")[0]


def test_board_studies_forwards_netlist_poles_and_pdntarget_bga_loop_and_rise_time():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("D1", 1, "dielectric", 0.15e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
        StackupLayer("D2", 3, "dielectric", 0.15e-3, permittivity=4.2),
        StackupLayer("PWR_L", 4, "copper", 35e-6),
    ]
    board = BoardGeometry(
        "study_forward_board",
        stackup=stackup,
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "VDD_CORE": NetInfo("VDD_CORE", is_power=True),
            "CLK_OUT": NetInfo("CLK_OUT", is_high_speed=True),
        },
        polygons=[
            CopperPolygon("GND", "GND_L", _rect_poly(0.0, 0.0, 20.0, 20.0)),
            CopperPolygon("VDD_CORE", "PWR_L", _rect_poly(0.0, 0.0, 20.0, 20.0)),
        ],
        traces=[TraceSegment("CLK_OUT", "Top", (2.0, 10.0), (18.0, 10.0), 0.26)],
        pads=[
            Pad("U1", "VDD", "VDD_CORE", "Top", 10.0, 10.0, 0.5, 0.5),
            Pad("U1", "VSS", "GND", "Top", 10.8, 10.0, 0.5, 0.5),
            Pad("C1", "1", "VDD_CORE", "Top", 8.0, 10.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "Top", 8.0, 11.0, 0.6, 0.6),
        ],
        vias=[
            Via("VDD_CORE", 10.0, 10.0, 0.25, 0.5, "Top", "PWR_L"),
            Via("GND", 10.8, 10.0, 0.25, 0.5, "Top", "GND_L"),
            Via("VDD_CORE", 8.0, 10.0, 0.25, 0.5, "Top", "PWR_L"),
            Via("GND", 8.0, 11.0, 0.25, 0.5, "Top", "GND_L"),
        ],
        components=[
            Component("U1", "MCU", "Top", 10.0, 10.0),
            Component("C1", "CAP", "Top", 8.0, 10.5, footprint="C0402", value="100nF"),
        ],
    )
    intent = PowerIntent(
        rails=[PowerRailIntent("VDD_CORE", 1.0, max_current_a=2.0, load_refs=["U1"])],
        loads=[LoadGroupIntent("U1", "VDD_CORE", load_step=LoadStep(step_a=1.0, slew_a_per_us=500.0))],
    )
    nl = run_study(
        board,
        intent,
        "netlist",
        {"nets": ["CLK_OUT"], "points": 65, "poles": 12, "fidelity_budget_db": 0.4},
    )
    assert nl["fidelity"][0]["poles"] == 12
    assert nl["fidelity"][0]["fidelity_budget_db"] == pytest.approx(0.4)

    pdn_0 = run_study(board, intent, "pdntarget", {"points": 33, "ripple_pct": 5.0, "rise_time_ns": 0.5, "bga_loop_nh": 0.0})
    pdn_bga = run_study(board, intent, "pdntarget", {"points": 33, "ripple_pct": 5.0, "rise_time_ns": 0.5, "bga_loop_nh": 0.5})
    assert pdn_bga["rise_time_ns"] == pytest.approx(0.5)
    assert pdn_bga["bga_loop_nh"] == pytest.approx(0.5)
    # Reactive addition need not increase |Z| on the capacitive side of an
    # antiresonance. Validate monotonicity where the board is inductive.
    sweep = {"points": 33, "ripple_pct": 5.0, "f_max_hz": 1e5}
    ratios = [
        run_study(board, intent, "pdntarget", {**sweep, "bga_loop_nh": l})["worst_ic_pdn_ratio"]
        for l in (0, 0.25, 0.5)
    ]
    assert ratios[0] < ratios[1] < ratios[2]

    ic0, ic1 = pdn_0["ics"][0], pdn_bga["ics"][0]
    freq = np.asarray(ic0["frequency_hz"])
    z0 = np.asarray(ic0["z_ri_ohm"]) @ np.array([1, 1j])
    z1 = np.asarray(ic1["z_ri_ohm"]) @ np.array([1, 1j])
    np.testing.assert_allclose(z1-z0, 2j*np.pi*freq*0.5e-9, atol=1e-14)
    np.testing.assert_allclose(np.abs(z1), ic1["z_ohm"])
    slow = run_study(board, intent, "pdntarget", {"points": 33, "rise_time_ns": 5.0})
    assert freq[-1] == pytest.approx(10 * slow["ics"][0]["frequency_hz"][-1])



# ---------------------------------------------------------------------------
# 9. Bug 9 & #11 Bug 6: CTLE exact Nyquist gain & JointFields ac.band_hz
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("boost_db", [0.0, 3.0, 6.0, 9.0, 12.0])
def test_ctle_response_delivers_unity_dc_and_exact_nyquist_boost(boost_db):
    f_nyq = 8.0e9
    f = np.array([0.0, f_nyq, 10.0 * f_nyq])
    h = ctle_response(f, f_nyq, boost_db)
    assert h[0] == pytest.approx(1.0 + 0.0j, abs=1e-12)
    gain_nyq_db = 20.0 * math.log10(abs(h[1]))
    assert gain_nyq_db == pytest.approx(boost_db, abs=1e-9)
    if boost_db > 0:
        # Rolls off at 10 * f_nyq (-20 dB/dec above second pole)
        assert abs(h[2]) < abs(h[1])


def test_joint_fields_accepts_ac_band_hz_tuple():
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 0.20e-3, permittivity=4.2),
        StackupLayer("GND_L", 2, "copper", 35e-6),
    ]
    board = BoardGeometry(
        "jf_band_hz",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True), "VDD": NetInfo("VDD", is_power=True)},
        polygons=[
            CopperPolygon("VDD", "Top", _rect_poly(0.0, 0.0, 10.0, 6.0)),
            CopperPolygon("GND", "GND_L", _rect_poly(0.0, 0.0, 10.0, 6.0)),
        ],
        pads=[
            Pad("U_VRM", "1", "VDD", "Top", 1.5, 3.0, 0.8, 0.8),
            Pad("U_VRM", "2", "GND", "GND_L", 1.5, 3.0, 0.8, 0.8),
            Pad("U_LOAD", "1", "VDD", "Top", 8.5, 3.0, 0.8, 0.8),
            Pad("U_LOAD", "2", "GND", "GND_L", 8.5, 3.0, 0.8, 0.8),
        ],
        components=[
            Component("U_VRM", "VRM", "Top", 1.5, 3.0),
            Component("U_LOAD", "SOC", "Top", 8.5, 3.0),
        ],
    )
    jf = JointFields(
        board,
        ("VDD", ["U_VRM"], ["U_LOAD"], 1.0, 1.0),
        {
            "dx_mm": 1.0,
            "budget": {"M": 0},
            "ac": {
                "band_hz": [1e6, 5e7],
                "n_points": 5,
                "aggressors": [{"refdes": "U_LOAD", "current_a": 1.0}],
            },
        },
    )
    assert jf.ac is not None
    assert jf.ac.frequencies_hz[0] == pytest.approx(1e6)
    assert jf.ac.frequencies_hz[-1] == pytest.approx(5e7)
    assert len(jf.ac.frequencies_hz) == 5

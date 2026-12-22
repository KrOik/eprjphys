"""Tests for the built-in JLCPCB Impedance Calculator and CPWG/solder-mask models."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
from eprjphys.solvers.impedance import (
    DEFAULT_ETCH_FACTOR,
    MIL_TO_MM,
    calculate_jlc_impedance,
    coated_microstrip_z0_ohm,
    cpwg_diff_impedance,
    cpwg_z0_ohm,
    edge_coupled_diff_impedance,
    etch_trapezoid_widths_mm,
    microstrip_z0_ohm,
    scan_board_impedance,
    solve_jlc_trace_width,
    stripline_z0_ohm,
)

T_HALF_OZ = 0.0152
T_1OZ = 0.035
T_2OZ = 0.070


# ---------------------------------------------------------------------------
# Etch factor / trapezoidal cross-section
# ---------------------------------------------------------------------------
def test_etch_trapezoid_widths_by_copper_weight() -> None:
    # 1 oz copper with default etch_factor=4.0 -> undercut = 2 * 0.035 / 4 = 0.0175 mm (~0.69 mil).
    w_top_1, w_bot_1, w_eff_1 = etch_trapezoid_widths_mm(0.30, T_1OZ)
    assert w_bot_1 == pytest.approx(0.30)
    assert w_bot_1 - w_top_1 == pytest.approx(0.0175)
    assert w_eff_1 == pytest.approx(0.5 * (w_top_1 + w_bot_1))

    # 2 oz copper has double the etch undercut of 1 oz; 0.5 oz has ~half.
    w_top_2, _, _ = etch_trapezoid_widths_mm(0.30, T_2OZ)
    w_top_h, _, _ = etch_trapezoid_widths_mm(0.30, T_HALF_OZ)
    assert (0.30 - w_top_2) > (0.30 - w_top_1) > (0.30 - w_top_h) > 0.0

    # Rectangular limit when etch_factor is None or 0.
    assert etch_trapezoid_widths_mm(0.25, T_1OZ, etch_factor=None) == (0.25, 0.25, 0.25)
    assert etch_trapezoid_widths_mm(0.25, T_1OZ, etch_factor=0.0) == (0.25, 0.25, 0.25)

    # Explicit undercut override and narrow-trace clamping.
    w_top_narrow, _, _ = etch_trapezoid_widths_mm(0.05, T_2OZ, undercut_mm=0.10)
    assert w_top_narrow == pytest.approx(0.25 * 0.05)


# ---------------------------------------------------------------------------
# Coated microstrip & solder mask physics
# ---------------------------------------------------------------------------
def test_coated_microstrip_soldermask_effect_and_limits() -> None:
    z_bare, eps_bare = microstrip_z0_ohm(0.30, 0.2104, T_1OZ, 4.4)
    z_coated, eps_coated = coated_microstrip_z0_ohm(
        0.30, 0.2104, T_1OZ, 4.4, etch_factor=None
    )
    # Solder mask (Er=3.8) replaces air above the trace -> higher eps_eff, lower Z0 (1-5 ohm).
    assert eps_coated > eps_bare
    assert 1.0 < (z_bare - z_coated) < 5.0

    # Zero thickness or Er_sm=1 reduces identically to bare microstrip.
    assert microstrip_z0_ohm(
        0.30,
        0.2104,
        T_1OZ,
        4.4,
        include_soldermask=True,
        soldermask_c1_mm=0.0,
        soldermask_c2_mm=0.0,
    ) == pytest.approx((z_bare, eps_bare))
    assert microstrip_z0_ohm(
        0.30, 0.2104, T_1OZ, 4.4, include_soldermask=True, soldermask_er=1.0
    ) == pytest.approx((z_bare, eps_bare))

    # Very thick overlay with Er_sm == Er approaches homogeneous embedded permittivity (eps -> er).
    _, eps_thick = microstrip_z0_ohm(
        0.30,
        0.2104,
        T_1OZ,
        4.4,
        include_soldermask=True,
        soldermask_er=4.4,
        soldermask_c1_mm=5.0,
        soldermask_c2_mm=5.0,
    )
    assert eps_thick == pytest.approx(4.4, rel=1e-3)


# ---------------------------------------------------------------------------
# Calibration against verified JLCPCB reference points (<= 5% error)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("label", "w_mil", "s_mil", "h_mm", "er", "target_ohm"),
    [
        # Official JLC04161H-7628 (0.2104 mm 7628 prepreg, Er=4.4, 1 oz Cu): 50 ohm SE ~13.75 mil.
        ("JLC04161H-7628_0.2104_50SE", 13.75, None, 0.2104, 4.4, 50.0),
        # Pressed 7628 (7.1 mil = 0.1803 mm, Er=4.4, 1 oz Cu) JLC reference table:
        ("JLC04161H-7628_7.1mil_50SE", 11.66, None, 0.1803, 4.4, 50.0),
        ("JLC04161H-7628_7.1mil_90Diff", 7.50, 5.0, 0.1803, 4.4, 90.0),
        ("JLC04161H-7628_7.1mil_100Diff", 5.42, 5.0, 0.1803, 4.4, 100.0),
        # Pressed 3313 (3.5 mil = 0.0889 mm, Er=4.1, 1 oz Cu) JLC reference table:
        ("JLC04161H-3313_3.5mil_50SE", 5.42, None, 0.0889, 4.1, 50.0),
        ("JLC04161H-3313_3.5mil_90Diff", 4.58, 5.0, 0.0889, 4.1, 90.0),
        ("JLC04161H-3313_3.5mil_100Diff", 3.42, 5.0, 0.0889, 4.1, 100.0),
    ],
)
def test_jlc_reference_points_within_5_percent(
    label: str,
    w_mil: float,
    s_mil: float | None,
    h_mm: float,
    er: float,
    target_ohm: float,
) -> None:
    res = calculate_jlc_impedance(
        width_mm=w_mil * MIL_TO_MM,
        spacing_mm=s_mil * MIL_TO_MM if s_mil is not None else None,
        h_mm=h_mm,
        t_mm=T_1OZ,
        er=er,
        include_soldermask=True,
        etch_factor=DEFAULT_ETCH_FACTOR,
    )
    actual = res.z_diff_ohm if s_mil is not None else res.z0_ohm
    assert actual is not None
    rel_err = abs(actual - target_ohm) / target_ohm
    assert rel_err <= 0.05, f"{label}: got {actual:.2f} ohm vs {target_ohm} ({rel_err * 100:.2f}%)"


# ---------------------------------------------------------------------------
# CPWG (Coplanar Waveguide with Ground) — Surface & Embedded, SE & Diff
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("include_soldermask", [False, True])
def test_surface_cpwg_monotonic_and_microstrip_limit(include_soldermask: bool) -> None:
    w, h, t, er = 0.30, 0.2104, T_1OZ, 4.4
    z_ms, eps_ms = microstrip_z0_ohm(w, h, t, er, include_soldermask=include_soldermask)

    prev_z = 0.0
    for g in (0.10, 0.15, 0.20, 0.30, 0.50, 1.0, 3.0):
        z_cpwg, eps_cpwg = cpwg_z0_ohm(
            w, g, h, t, er, include_soldermask=include_soldermask
        )
        assert z_cpwg > prev_z
        assert z_cpwg < z_ms
        assert eps_cpwg > 1.0
        prev_z = z_cpwg

    # Wide coplanar gap converges smoothly to microstrip limit.
    z_far, eps_far = cpwg_z0_ohm(w, 20.0, h, t, er, include_soldermask=include_soldermask)
    assert z_far == pytest.approx(z_ms, rel=0.01)
    assert eps_far == pytest.approx(eps_ms, rel=0.01)


@pytest.mark.parametrize(
    "width,gap,height,thickness",
    [(0.19, 0.15, 0.12, 0.035), (0.08, 0.05, 0.09, 0.07), (0.35, 0.1, 0.2, 0.018)],
)
def test_cpwg_uses_physical_slots_and_tracks_independent_field_solution(
    width, gap, height, thickness
):
    from eprjphys.solvers.xs_field_2d import CrossSection2D, solve_cross_section

    edge = width / 2 + gap
    section = CrossSection2D(width, height, thickness, 4.2, coplanar_mm=((-2, -edge), (edge, 2)))
    field = solve_cross_section(section, backend="fvm", resolution=6)
    analytical, eps = cpwg_z0_ohm(width, gap, height, thickness, 4.2)
    assert analytical == pytest.approx(field["z0_ohm"], rel=0.065)
    assert eps == pytest.approx(field["eps_eff"], rel=0.065)


@pytest.mark.parametrize("width", [0.08, 0.215, 0.4])
def test_thick_microstrip_phase_and_impedance_agree_with_field(width):
    from eprjphys.solvers.xs_field_2d import CrossSection2D, solve_cross_section

    line = CrossSection2D(width, 0.12, 0.035, 4.2)
    field = solve_cross_section(line, backend="fvm", resolution=7)
    z, eps = microstrip_z0_ohm(width, 0.12, 0.035, 4.2)
    assert z == pytest.approx(field["z0_ohm"], rel=0.02)
    assert eps == pytest.approx(field["eps_eff"], rel=0.025)
    assert microstrip_z0_ohm(width, 0.12, 0.035, 1)[1] == pytest.approx(1)
    assert microstrip_z0_ohm(width * 2, 0.24, 0.07, 4.2) == pytest.approx((z, eps))


def test_vanishing_overcoat_recovers_bare_copper_at_finite_thickness():
    args = (0.19, 0.12, 0.035, 4.2)
    coated = coated_microstrip_z0_ohm(*args, c1_mm=1e-8, c2_mm=1e-8, etch_factor=None)
    assert coated == pytest.approx(microstrip_z0_ohm(*args), rel=1e-6)
    cpw = (0.19, 0.15, 0.12, 0.035, 4.2)
    assert cpwg_z0_ohm(*cpw, include_soldermask=True, c1_mm=1e-8, c2_mm=1e-8) == pytest.approx(
        cpwg_z0_ohm(*cpw), rel=1e-6
    )


def test_embedded_cpwg_monotonic_and_stripline_limit() -> None:
    w, h, t, er = 0.15, 0.20, T_HALF_OZ, 4.2
    b = 2.0 * h + t
    z_sl, eps_sl = stripline_z0_ohm(w, b, t, er)

    prev_z = 0.0
    for g in (0.10, 0.20, 0.40, 1.0, 5.0):
        z_cpwg, eps_cpwg = cpwg_z0_ohm(w, g, h, t, er, embedded=True, b_mm=b)
        assert z_cpwg > prev_z
        assert z_cpwg < z_sl
        assert eps_cpwg == pytest.approx(er, rel=1e-6)
        prev_z = z_cpwg

    z_far, _ = cpwg_z0_ohm(w, 20.0, h, t, er, embedded=True, b_mm=b)
    assert z_far == pytest.approx(z_sl, rel=0.01)


def test_cpwg_diff_impedance_bounds_and_limit() -> None:
    w, s, h, t, er = 0.18, 0.127, 0.2104, T_1OZ, 4.4
    _, _, z_diff_ms, _ = edge_coupled_diff_impedance(
        w, s, h, t, er, topology="microstrip", include_soldermask=True
    )
    prev_zd = 0.0
    for g in (0.12, 0.20, 0.40, 1.0, 10.0):
        z_even, z_odd, z_diff, _ = cpwg_diff_impedance(
            w, s, g, h, t, er, include_soldermask=True
        )
        assert z_odd < z_even
        assert z_diff == pytest.approx(2.0 * z_odd)
        assert z_diff > prev_zd
        prev_zd = z_diff

    _, _, z_diff_far, _ = cpwg_diff_impedance(w, s, 30.0, h, t, er, include_soldermask=True)
    assert z_diff_far == pytest.approx(z_diff_ms, rel=0.01)


# ---------------------------------------------------------------------------
# JLC Impedance Calculator forward & inverse synthesis with presets
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("preset_id", "layer", "target_ohm", "spacing_mm"),
    [
        # 4L 1oz & 2oz (and 2313 -> 3313 alias)
        ("JLC04161H-7628", 1, 50.0, None),
        ("JLC04161H-7628", 1, 75.0, None),
        ("JLC04161H-7628", 1, 90.0, 0.127),
        ("JLC04161H-7628", 1, 100.0, 0.127),
        ("JLC04161H-3313", 1, 50.0, None),
        ("JLC04161H-2313", 1, 50.0, None),  # 2313 alias -> 3313
        ("JLC04162H-7628", 1, 50.0, None),  # 2 oz outer copper
        ("JLC04162H-7628", 1, 100.0, 0.127),
        # 6L L1 microstrip & L3 inner stripline
        ("JLC06161H-3313", 1, 50.0, None),
        ("JLC06161H-3313", 3, 50.0, None),
        ("JLC06161H-3313", 3, 100.0, 0.127),
        ("JLC06162H-3313", 1, 50.0, None),
        # 8L L1 microstrip & L3 inner stripline
        ("JLC08161H-3313", 1, 50.0, None),
        ("JLC08161H-3313", 3, 50.0, None),
        ("JLC08161H-3313", 3, 100.0, 0.127),
    ],
)
def test_jlc_calculator_inverse_forward_roundtrip_presets(
    preset_id: str,
    layer: int,
    target_ohm: float,
    spacing_mm: float | None,
) -> None:
    solved = solve_jlc_trace_width(
        target_ohm=target_ohm,
        differential=spacing_mm is not None,
        spacing_mm=spacing_mm,
        preset_id=preset_id,
        signal_layer=layer,
    )
    assert solved is not None
    actual = solved.z_diff_ohm if spacing_mm is not None else solved.z0_ohm
    assert actual == pytest.approx(target_ohm, rel=1e-4)
    assert solved.width_mil == pytest.approx(solved.width_mm / MIL_TO_MM, rel=1e-9)
    assert solved.delay_ps_per_mm > 5.0
    assert solved.top_width_mm < solved.width_mm

    # Verify forward call reproduces exact result and to_dict() is clean.
    fwd = calculate_jlc_impedance(
        width_mm=solved.width_mm,
        spacing_mm=spacing_mm,
        preset_id=preset_id,
        signal_layer=layer,
    )
    assert fwd.z0_ohm == pytest.approx(solved.z0_ohm, rel=1e-12)
    payload = solved.to_dict()
    assert payload["mode"] == ("differential" if spacing_mm is not None else "single_ended")
    assert payload["width_mm"] == pytest.approx(solved.width_mm, abs=1e-4)


def test_jlc_calculator_2oz_vs_1oz_and_cpwg_synthesis() -> None:
    # At fixed width on 4L 7628, 2 oz copper has lower Z0 than 1 oz copper.
    z_1oz = calculate_jlc_impedance(width_mm=0.34, preset_id="JLC04161H-7628", signal_layer=1)
    z_2oz = calculate_jlc_impedance(width_mm=0.34, preset_id="JLC04162H-7628", signal_layer=1)
    assert z_2oz.z0_ohm < z_1oz.z0_ohm

    # CPWG 50 ohm synthesis on JLC04161H-7628 requires narrower width than pure microstrip.
    ms_50 = solve_jlc_trace_width(target_ohm=50.0, preset_id="JLC04161H-7628", signal_layer=1)
    cpwg_50 = solve_jlc_trace_width(
        target_ohm=50.0,
        coplanar_gap_mm=0.25,
        preset_id="JLC04161H-7628",
        signal_layer=1,
    )
    assert ms_50 is not None and cpwg_50 is not None
    assert cpwg_50.structure == "cpwg"
    assert cpwg_50.width_mm < ms_50.width_mm

    # Unreachable target returns None; missing spacing for diff raises ValueError.
    assert solve_jlc_trace_width(target_ohm=5.0, preset_id="JLC04161H-7628") is None
    with pytest.raises(ValueError):
        solve_jlc_trace_width(target_ohm=100.0, differential=True, preset_id="JLC04161H-7628")


# ---------------------------------------------------------------------------
# Upgraded scan_board_impedance: preset, auto-detect, solder mask, CPWG
# ---------------------------------------------------------------------------
def test_scan_board_impedance_preset_and_soldermask_and_cpwg() -> None:
    # Copper-only 4L board (missing dielectrics): auto-detect should populate a JLC 4L preset.
    cu_only_board = BoardGeometry(
        name="cu_only_4l",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", 35e-6),
            StackupLayer("Inner1_GND", 2, "copper", 15.2e-6),
            StackupLayer("Inner2_PWR", 3, "copper", 15.2e-6),
            StackupLayer("BottomLayer", 4, "copper", 35e-6),
        ],
        traces=[
            TraceSegment("RF_50", "TopLayer", (0.0, 10.0), (25.0, 10.0), 0.34),
        ],
    )
    auto_rep = scan_board_impedance(cu_only_board, nets=["RF_50"], auto_detect_stackup=True)
    assert auto_rep.stackup_preset is not None
    assert auto_rep.to_compact_dict()["stackup_preset"] == auto_rep.stackup_preset

    # Explicit preset + solder mask toggle.
    rep_coated = scan_board_impedance(
        cu_only_board,
        nets=["RF_50"],
        stackup_preset="JLC04161H-7628",
        include_soldermask=True,
    )
    rep_bare = scan_board_impedance(
        cu_only_board,
        nets=["RF_50"],
        stackup_preset="JLC04161H-7628",
        include_soldermask=False,
    )
    assert rep_coated.stackup_preset == "JLC04161H-7628"
    assert rep_coated.single_ended_checks[0].z0_ohm < rep_bare.single_ended_checks[0].z0_ohm
    assert abs(rep_coated.single_ended_checks[0].z0_ohm - 50.0) < 2.5

    # Same-layer GND pour within 3h (h=0.2104mm -> 3h=0.631mm; place pour 0.20mm from trace edge).
    # Trace centerline at y=10.0, w=0.34 -> upper edge y=10.17 -> pour at y=10.37 (g=0.20mm).
    cpwg_board = BoardGeometry(
        name="cpwg_4l",
        stackup=cu_only_board.stackup,
        traces=[TraceSegment("RF_50", "TopLayer", (0.0, 10.0), (25.0, 10.0), 0.34)],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="TopLayer",
                exterior_mm=((0.0, 10.37), (25.0, 10.37), (25.0, 20.0), (0.0, 20.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (25.0, 0.0), (25.0, 9.63), (0.0, 9.63)),
            ),
        ],
    )
    rep_cpwg = scan_board_impedance(
        cpwg_board, nets=["RF_50"], stackup_preset="JLC04161H-7628", detect_cpwg=True
    )
    rep_no_cpwg = scan_board_impedance(
        cpwg_board, nets=["RF_50"], stackup_preset="JLC04161H-7628", detect_cpwg=False
    )
    assert rep_cpwg.single_ended_checks[0].topology == "cpwg"
    assert rep_no_cpwg.single_ended_checks[0].topology == "microstrip"
    assert rep_cpwg.single_ended_checks[0].z0_ohm < rep_no_cpwg.single_ended_checks[0].z0_ohm

    # Far GND pour (> 3h away) stays microstrip.
    far_board = BoardGeometry(
        name="far_gnd_4l",
        stackup=cu_only_board.stackup,
        traces=[TraceSegment("RF_50", "TopLayer", (0.0, 10.0), (25.0, 10.0), 0.34)],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="TopLayer",
                exterior_mm=((0.0, 15.0), (25.0, 15.0), (25.0, 20.0), (0.0, 20.0)),
            )
        ],
    )
    rep_far = scan_board_impedance(
        far_board, nets=["RF_50"], stackup_preset="JLC04161H-7628", detect_cpwg=True
    )
    assert rep_far.single_ended_checks[0].topology == "microstrip"
    assert math.isclose(
        rep_far.single_ended_checks[0].z0_ohm,
        rep_coated.single_ended_checks[0].z0_ohm,
        rel_tol=1e-9,
    )

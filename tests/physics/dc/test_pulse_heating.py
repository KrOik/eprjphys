"""Unit, numerical, and integration tests for pulse heating and melting screening."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pytest

from eprjphys.cli import ampacity as cli_ampacity
from eprjphys.core.ir import (
    BoardGeometry,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import (
    CU_DENSITY_KG_PER_M3,
    CU_LATENT_HEAT_FUSION_J_PER_KG,
    CU_MELTING_TEMP_C,
    CU_SPECIFIC_HEAT_J_PER_KGK,
    CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3,
    FR4_DEFAULT_TG_C,
    FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    OZ_TO_METERS,
    mm_to_m,
)
from eprjphys.services.layout_audit_service import run_ampacity_screen
from eprjphys.solvers.ampacity import screen_board
from eprjphys.solvers.analytical import (
    copper_resistivity,
    onderdonk_action_integral_a2s,
    onderdonk_final_temp_c,
    onderdonk_melting_current_a,
    onderdonk_time_to_temp_s,
)
from eprjphys.solvers.pulse_heating import (
    PulseWaveform,
    classify_pulse_regime,
    screen_conductor_adiabatic,
    screen_trace_pulse,
    screen_via_pulse,
    solve_coupled_trace_transient,
    solve_coupled_via_transient,
    waveform_action_integral_a2s,
    waveform_current_at,
    waveform_time_to_action_s,
)
from eprjphys.solvers.via_check import via_barrel_area_m2


def _make_trace_board(width_mm: float, thickness_m: float = OZ_TO_METERS) -> BoardGeometry:
    b = BoardGeometry(
        "pulse_fixture",
        stackup=[
            StackupLayer("top", 0, "copper", thickness_m),
            StackupLayer("bottom", 1, "copper", thickness_m),
        ],
    )
    b.pads = [
        Pad("J1", "1", "VBUS", "top", 0.0, 0.0, 2.0, 2.0),
        Pad("J2", "1", "VBUS", "top", 16.0, 0.0, 2.0, 2.0),
    ]
    b.traces = [
        TraceSegment("VBUS", "top", (0.0, 0.0), (16.0, 0.0), width_mm),
    ]
    return b


def _write_minimal_kicad_pcb(path: Path, *, trace_width_mm: float, copper_mm: float = 0.034798) -> Path:
    pcb_text = f"""(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness {copper_mm}))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4"))
      (layer "B.Cu" (type "copper") (thickness {copper_mm}))
    )
  )
  (net 0 "")
  (net 1 "VBUS")
  (footprint "Test:Pad" (layer "F.Cu") (at 0 0)
    (property "Reference" "J1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VBUS"))
  )
  (footprint "Test:Pad" (layer "F.Cu") (at 16 0)
    (property "Reference" "J2")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VBUS"))
  )
  (segment (start 0 0) (end 16 0) (width {trace_width_mm}) (layer "F.Cu") (net 1))
)
"""
    path.write_text(pcb_text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. Core thermal constants & analytical Onderdonk benchmarks
# ---------------------------------------------------------------------------


@pytest.mark.analytical
def test_copper_and_fr4_thermal_constants() -> None:
    assert CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K == 3.45e6
    assert CU_MELTING_TEMP_C == 1084.62
    assert FR4_DEFAULT_TG_C == 135.0
    assert CU_DENSITY_KG_PER_M3 == 8960.0
    assert CU_SPECIFIC_HEAT_J_PER_KGK == 385.0
    assert CU_LATENT_HEAT_FUSION_J_PER_KG == 205.0e3
    assert math.isclose(
        CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3,
        CU_DENSITY_KG_PER_M3 * CU_LATENT_HEAT_FUSION_J_PER_KG,
        rel_tol=1.0e-12,
    )
    assert FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K == 1.60e6

    # Verify 5.084x copper resistivity increase from 25 C to 1084.62 C.
    rho_ratio = copper_resistivity(CU_MELTING_TEMP_C) / copper_resistivity(25.0)
    assert rho_ratio == pytest.approx(5.084, rel=1.0e-3)


@pytest.mark.analytical
def test_onderdonk_benign_inrush_benchmark() -> None:
    """14.41 A / 1 ms on a 1 oz, 0.50 mm trace -> 28.52 C peak (3.52 C rise) within 0.5%."""
    area_m2 = mm_to_m(0.50) * OZ_TO_METERS
    action_a2s = (14.41**2) * 1.0e-3
    peak_c = onderdonk_final_temp_c(area_m2, action_a2s, temp_initial_c=25.0)
    assert peak_c == pytest.approx(28.52, rel=0.005)
    assert (peak_c - 25.0) == pytest.approx(3.52, rel=0.005)


@pytest.mark.analytical
def test_onderdonk_fault_melting_benchmark() -> None:
    """40 A / 5 ms on a 1 oz, 0.25 mm trace -> melts at 3.916 ms (I^2*t = 6.2662 A^2*s), Tg at 0.851 ms."""
    area_m2 = mm_to_m(0.25) * OZ_TO_METERS
    i2t_melt = onderdonk_action_integral_a2s(area_m2, CU_MELTING_TEMP_C, temp_initial_c=25.0)
    t_melt_s = onderdonk_time_to_temp_s(area_m2, 40.0, CU_MELTING_TEMP_C, temp_initial_c=25.0)
    t_tg_s = onderdonk_time_to_temp_s(area_m2, 40.0, FR4_DEFAULT_TG_C, temp_initial_c=25.0)

    assert i2t_melt == pytest.approx(6.2662, rel=0.005)
    assert t_melt_s * 1.0e3 == pytest.approx(3.916, rel=0.005)
    assert t_tg_s * 1.0e3 == pytest.approx(0.851, rel=0.005)
    assert t_melt_s < 4.0e-3


@pytest.mark.analytical
def test_onderdonk_plated_via_melting_benchmark() -> None:
    """0.30 mm drill, 20 um plated via -> I_melt(1 ms) = 160.08 A (I^2*t = 25.6265 A^2*s)."""
    area_m2 = via_barrel_area_m2(mm_to_m(0.30), 20.0e-6)
    i2t_melt = onderdonk_action_integral_a2s(area_m2, CU_MELTING_TEMP_C, temp_initial_c=25.0)
    i_melt_1ms = onderdonk_melting_current_a(area_m2, 1.0e-3, temp_initial_c=25.0)

    assert i2t_melt == pytest.approx(25.6265, rel=0.005)
    assert i_melt_1ms == pytest.approx(160.08, rel=0.005)


@pytest.mark.analytical
def test_onderdonk_roundtrip_and_validation() -> None:
    area_m2 = mm_to_m(0.40) * OZ_TO_METERS
    for tf in (25.0, 60.0, 135.0, 500.0, CU_MELTING_TEMP_C):
        i2t = onderdonk_action_integral_a2s(area_m2, tf, temp_initial_c=25.0)
        recovered = onderdonk_final_temp_c(area_m2, i2t, temp_initial_c=25.0)
        assert recovered == pytest.approx(tf, rel=1.0e-12, abs=1.0e-12)

    # Overflow guard returns math.inf rather than raising OverflowError.
    assert math.isinf(onderdonk_final_temp_c(area_m2, 1.0e9, temp_initial_c=25.0))

    with pytest.raises(ValueError):
        onderdonk_action_integral_a2s(0.0, 100.0)
    with pytest.raises(ValueError):
        onderdonk_action_integral_a2s(area_m2, 20.0, temp_initial_c=25.0)
    with pytest.raises(ValueError):
        onderdonk_final_temp_c(area_m2, -1.0)
    with pytest.raises(ValueError):
        onderdonk_melting_current_a(area_m2, 0.0)
    with pytest.raises(ValueError):
        onderdonk_time_to_temp_s(area_m2, 0.0, 135.0)


# ---------------------------------------------------------------------------
# 2. Waveforms, regime classification, and adiabatic pulse screening
# ---------------------------------------------------------------------------


@pytest.mark.analytical
def test_waveforms_rectangular_pwl_and_action_integral() -> None:
    # Triangular pulse 0 -> 20 A -> 0 over 6 ms:
    # integral_0^3ms (20*t/3ms)^2 dt + symmetric = 2 * (3e-3 / 3) * 20^2 = 0.8 A^2*s
    tri = PulseWaveform.piecewise_linear([(0.0, 0.0), (3.0e-3, 20.0), (6.0e-3, 0.0)])
    assert waveform_action_integral_a2s(tri) == pytest.approx(0.8, rel=1.0e-12)
    assert waveform_current_at(tri, 1.5e-3) == pytest.approx(10.0)
    assert waveform_current_at(tri, 3.0e-3) == pytest.approx(20.0)
    # Half the total action integral occurs at the midpoint 3 ms by symmetry.
    assert waveform_time_to_action_s(tri, 0.4) == pytest.approx(3.0e-3, rel=1.0e-6)
    assert waveform_time_to_action_s(tri, 1.0) is None

    # Explicit fuse let-through I^2*t without duration (adiabatic-only).
    fuse_wf = PulseWaveform.from_action_integral(0.2076)
    area_m2 = mm_to_m(0.50) * OZ_TO_METERS
    res = screen_conductor_adiabatic(area_m2, fuse_wf)
    assert res.regime == "safe"
    assert res.verdict == "pass"
    assert res.peak_temp_c == pytest.approx(28.52, rel=0.005)
    assert res.tg_margin_c > 100.0
    assert res.tg_action_margin_a2s > 0.0
    assert res.melt_action_margin_a2s > 0.0


@pytest.mark.analytical
def test_regime_classification_thresholds() -> None:
    assert classify_pulse_regime(28.52) == "safe"
    assert classify_pulse_regime(134.99) == "safe"
    assert classify_pulse_regime(135.0) == "tg_exceeded"
    assert classify_pulse_regime(500.0) == "tg_exceeded"
    assert classify_pulse_regime(1084.62) == "melt_risk"
    assert classify_pulse_regime(math.inf) == "melt_risk"


# ---------------------------------------------------------------------------
# 3. Coupled nonlinear rho(T) copper-substrate transient diffusion solver
# ---------------------------------------------------------------------------


@pytest.mark.numerical
def test_coupled_trace_converges_to_adiabatic_at_10us_and_cools_at_100ms_to_1s() -> None:
    """Coupled solver converges to adiabatic at 10 us and predicts lower T for 100 ms - 1 s."""
    w_m = mm_to_m(0.50)
    t_m = OZ_TO_METERS
    action_a2s = 1.0  # Fixed I^2*t across durations

    # 10 us pulse: diffusion length in FR4 is ~1.4 um -> close to adiabatic Onderdonk bound.
    wf_10us = PulseWaveform.rectangular(math.sqrt(action_a2s / 1.0e-5), 1.0e-5)
    c_10us = solve_coupled_trace_transient(w_m, t_m, wf_10us)
    assert c_10us.peak_temp_c <= c_10us.adiabatic_peak_temp_c
    assert abs(c_10us.peak_temp_c - c_10us.adiabatic_peak_temp_c) / c_10us.adiabatic_peak_temp_c < 0.01
    assert c_10us.energy_balance_rel_error < 1.0e-9

    # 100 ms and 1 s pulses: heat diffuses into FR4 -> strictly lower peak temperature.
    wf_100ms = PulseWaveform.rectangular(math.sqrt(action_a2s / 0.1), 0.1)
    c_100ms = solve_coupled_trace_transient(w_m, t_m, wf_100ms)
    wf_1s = PulseWaveform.rectangular(math.sqrt(action_a2s / 1.0), 1.0)
    c_1s = solve_coupled_trace_transient(w_m, t_m, wf_1s)

    assert c_1s.peak_temp_c < c_100ms.peak_temp_c < c_10us.peak_temp_c <= c_10us.adiabatic_peak_temp_c
    # At 100 ms and 1 s, substantial fraction of Joule energy is stored in FR4.
    assert c_100ms.stored_fr4_energy_j_per_m > c_100ms.stored_copper_energy_j_per_m
    assert c_1s.stored_fr4_energy_j_per_m > 3.0 * c_1s.stored_copper_energy_j_per_m
    assert c_100ms.energy_balance_rel_error < 1.0e-9
    assert c_1s.energy_balance_rel_error < 1.0e-9


@pytest.mark.numerical
def test_coupled_solver_includes_nonlinear_rho_t_feedback() -> None:
    """Verify coupled solver accounts for rho(T) growth rather than constant resistivity."""
    w_m = mm_to_m(0.25)
    t_m = OZ_TO_METERS
    # 40 A, 4 ms pulse on 0.25 mm 1 oz trace: constant-rho(25 C) rise would only be:
    # dT_const = rho(25 C) * (40 / A)^2 * 4e-3 / C_v ~ 424 C (T ~ 449 C)
    # With nonlinear rho(T), even with FR4 diffusion, peak temperature exceeds 700 C.
    wf = PulseWaveform.rectangular(40.0, 4.0e-3)
    res = solve_coupled_trace_transient(w_m, t_m, wf)
    area_m2 = w_m * t_m
    dt_const_rho = (
        copper_resistivity(25.0) * ((40.0 / area_m2) ** 2) * 4.0e-3 / CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K
    )
    assert res.peak_temp_c > 25.0 + 1.5 * dt_const_rho
    assert res.peak_temp_c <= res.adiabatic_peak_temp_c
    assert res.energy_balance_rel_error < 1.0e-9


@pytest.mark.numerical
def test_coupled_via_transient_convergence_and_cooling() -> None:
    """Axisymmetric radial via diffusion converges at 10 us and cools significantly at 100 ms - 1 s."""
    drill_m = mm_to_m(0.30)
    plating_m = 20.0e-6
    action_a2s = 4.0

    c_1us = solve_coupled_via_transient(
        drill_m, plating_m, PulseWaveform.rectangular(math.sqrt(action_a2s / 1.0e-6), 1.0e-6)
    )
    c_10us = solve_coupled_via_transient(
        drill_m, plating_m, PulseWaveform.rectangular(math.sqrt(action_a2s / 1.0e-5), 1.0e-5)
    )
    c_100ms = solve_coupled_via_transient(
        drill_m, plating_m, PulseWaveform.rectangular(math.sqrt(action_a2s / 0.1), 0.1)
    )
    c_1s = solve_coupled_via_transient(
        drill_m, plating_m, PulseWaveform.rectangular(math.sqrt(action_a2s / 1.0), 1.0)
    )

    assert (
        c_1s.peak_temp_c
        < c_100ms.peak_temp_c
        < c_10us.peak_temp_c
        < c_1us.peak_temp_c
        <= c_1us.adiabatic_peak_temp_c
    )
    assert abs(c_1us.peak_temp_c - c_1us.adiabatic_peak_temp_c) / c_1us.adiabatic_peak_temp_c < 0.02
    assert abs(c_10us.peak_temp_c - c_10us.adiabatic_peak_temp_c) / c_10us.adiabatic_peak_temp_c < 0.05
    assert c_10us.energy_balance_rel_error < 1.0e-9
    assert c_100ms.energy_balance_rel_error < 1.0e-9
    assert c_1s.energy_balance_rel_error < 1.0e-9


@pytest.mark.numerical
def test_screen_via_pulse_benchmark_and_pwl() -> None:
    r = screen_via_pulse(0.30, 20.0, PulseWaveform.rectangular(160.08, 1.0e-3))
    assert r.adiabatic.melting_current_a == pytest.approx(160.08, rel=0.005)
    assert r.adiabatic.melt_action_limit_a2s == pytest.approx(25.6265, rel=0.005)
    assert r.coupled_transient is not None
    assert r.coupled_transient.peak_temp_c <= r.adiabatic.peak_temp_c

    # PWL waveform in coupled trace solver
    pwl = PulseWaveform.piecewise_linear([(0.0, 0.0), (5.0e-3, 30.0), (10.0e-3, 0.0)])
    r_pwl = screen_trace_pulse(0.50, OZ_TO_METERS * 1.0e6, pwl)
    assert r_pwl.coupled_transient is not None
    assert r_pwl.coupled_transient.peak_temp_c <= r_pwl.adiabatic.peak_temp_c
    assert r_pwl.coupled_transient.energy_balance_rel_error < 1.0e-9


# ---------------------------------------------------------------------------
# 4. Integration tests: screen_board, run_ampacity_screen, and cli/ampacity.py
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_screen_board_pulse_inrush_does_not_waive_steady_state_failure() -> None:
    """14.41 A / 1 ms inrush passes pulse screening (~28.52 C) without waiving DC ampacity fail."""
    b = _make_trace_board(width_mm=0.50, thickness_m=OZ_TO_METERS)

    # 5 A DC on 0.50 mm 1 oz trace fails steady-state DC ampacity.
    baseline = screen_board(b, paths=[("J1.1", "J2.1", 5.0)])
    assert baseline["status"] == "fail"
    assert "pulse_screening" not in baseline
    assert "pulse_heating" not in baseline["paths"][0]

    with_pulse = screen_board(
        b,
        paths=[("J1.1", "J2.1", 5.0)],
        pulse_current_a=14.41,
        pulse_duration_s=1.0e-3,
    )
    # Steady-state verdict is NEVER waived by a passing pulse screen.
    assert with_pulse["status"] == "fail"
    assert with_pulse["paths"][0]["status"] == "fail"

    # Pulse screening passes with peak near 28.52 C.
    assert with_pulse["pulse_screening"]["status"] == "pass"
    assert with_pulse["pulse_screening"]["worst_regime"] == "safe"
    ph = with_pulse["paths"][0]["pulse_heating"]
    assert ph["verdict"] == "pass"
    assert ph["regime"] == "safe"
    assert ph["adiabatic"]["peak_temp_c"] == pytest.approx(28.52, rel=0.01)
    assert ph["coupled_transient"]["peak_temp_c"] <= ph["adiabatic"]["peak_temp_c"]

    # Even when DC demand is 14.41 A (which hits steady-state required > 10 mm cap -> unknown),
    # pulse screening still evaluates the 0.50 mm corridor and passes at ~28.52 C.
    inrush_only = screen_board(
        b,
        paths=[("J1.1", "J2.1", 14.41)],
        pulse_current_a=14.41,
        pulse_duration_s=1.0e-3,
    )
    assert inrush_only["status"] == "unknown"
    assert inrush_only["pulse_screening"]["status"] == "pass"
    assert inrush_only["paths"][0]["pulse_heating"]["adiabatic"]["peak_temp_c"] == pytest.approx(
        28.52, rel=0.01
    )


@pytest.mark.integration
def test_screen_board_pulse_bypasses_35a_cap_and_catches_melting() -> None:
    """40 A / 5 ms fault on 1 oz, 0.25 mm trace bypasses 35 A cap and flags melt_risk < 4.0 ms."""
    b = _make_trace_board(width_mm=0.25, thickness_m=OZ_TO_METERS)
    report = screen_board(
        b,
        paths=[("J1.1", "J2.1", 40.0)],
        pulse_current_a=40.0,
        pulse_duration_s=5.0e-3,
    )
    # Steady-state remains unknown above 35 A correlation cap.
    assert report["status"] == "unknown"
    assert report["paths"][0]["status"] == "unknown"
    assert "outside correlation range" in report["paths"][0]["reason"]

    # Pulse screen evaluates the 0.25 mm corridor and flags copper melting before 4.0 ms.
    assert report["pulse_screening"]["status"] == "fail"
    assert report["pulse_screening"]["worst_regime"] == "melt_risk"
    ph = report["paths"][0]["pulse_heating"]
    assert ph["regime"] == "melt_risk"
    assert ph["verdict"] == "fail"
    assert ph["width_mm"] == pytest.approx(0.25, abs=0.002)
    assert ph["adiabatic"]["time_to_tg_s"] * 1.0e3 == pytest.approx(0.851, rel=0.02)
    assert ph["adiabatic"]["time_to_melt_s"] * 1.0e3 == pytest.approx(3.916, rel=0.02)
    assert ph["adiabatic"]["time_to_melt_s"] < 4.0e-3


@pytest.mark.integration
def test_screen_board_multilayer_via_pulse_screening() -> None:
    """Layer-changing path through a 0.30 mm / 20 um plated via is screened for pulse melting."""
    b = BoardGeometry(
        "via_pulse_fixture",
        stackup=[
            StackupLayer("top", 0, "copper", OZ_TO_METERS),
            StackupLayer("bottom", 1, "copper", OZ_TO_METERS),
        ],
    )
    b.pads = [
        Pad("J1", "1", "VBUS", "top", 0.0, 0.0, 2.0, 2.0),
        Pad("J2", "1", "VBUS", "bottom", 16.0, 0.0, 2.0, 2.0),
    ]
    b.traces = [
        TraceSegment("VBUS", "top", (0.0, 0.0), (8.0, 0.0), 2.0),
        TraceSegment("VBUS", "bottom", (8.0, 0.0), (16.0, 0.0), 2.0),
    ]
    b.vias = [Via("VBUS", 8.0, 0.0, 0.30, 0.60, "top", "bottom", plating_m=20.0e-6)]

    report = screen_board(
        b,
        paths=[("J1.1", "J2.1", 10.0)],
        pulse_current_a=170.0,
        pulse_duration_s=1.0e-3,
    )
    ph = report["paths"][0]["pulse_heating"]
    assert ph["conductor_kind"] == "via"
    assert ph["regime"] == "melt_risk"
    assert ph["adiabatic"]["melting_current_a"] == pytest.approx(160.08, rel=0.01)


@pytest.mark.integration
def test_run_ampacity_screen_and_cli_byte_compat_and_pulse_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Default CLI/service runs remain byte-compatible; opt-in pulse flags work above 35 A."""
    pcb = _write_minimal_kicad_pcb(tmp_path / "pulse_fault.kicad_pcb", trace_width_mm=0.25)

    # 1. Default service & CLI runs without pulse flags have identical steady-state payload.
    svc_default = run_ampacity_screen(pcb, paths=[("J1.1", "J2.1", 40.0)])
    assert "pulse_screening" not in svc_default.report
    assert "pulse_heating" not in svc_default.report["paths"][0]
    assert svc_default.report["status"] == "unknown"

    parser = argparse.ArgumentParser()
    cli_ampacity.add_arguments(parser)
    args_default = parser.parse_args([str(pcb), "--path", "J1.1", "J2.1", "40"])
    rc_default = cli_ampacity.execute(args_default)
    assert rc_default == 0
    cli_default_out = capsys.readouterr().out
    expected_default_out = (
        json.dumps(svc_default.report, ensure_ascii=False, allow_nan=False) + "\n"
    )
    assert cli_default_out == expected_default_out

    # 2. Opt-in pulse flags above 35 A via CLI produce valid JSON and melt_risk verdict.
    args_pulse = parser.parse_args(
        [
            str(pcb),
            "--path",
            "J1.1",
            "J2.1",
            "40",
            "--pulse-current",
            "40",
            "--pulse-duration-ms",
            "5",
        ]
    )
    rc_pulse = cli_ampacity.execute(args_pulse)
    assert rc_pulse == 0
    cli_pulse_doc = json.loads(capsys.readouterr().out)
    assert cli_pulse_doc["status"] == "unknown"
    assert cli_pulse_doc["pulse_screening"]["status"] == "fail"
    assert cli_pulse_doc["pulse_screening"]["worst_regime"] == "melt_risk"
    ph = cli_pulse_doc["paths"][0]["pulse_heating"]
    assert ph["regime"] == "melt_risk"
    assert ph["adiabatic"]["time_to_melt_s"] * 1.0e3 == pytest.approx(3.916, rel=0.02)

    # 3. Opt-in explicit I^2*t fuse let-through via CLI.
    args_i2t = parser.parse_args(
        [
            str(pcb),
            "--path",
            "J1.1",
            "J2.1",
            "2",
            "--pulse-i2t",
            "7.0",
        ]
    )
    rc_i2t = cli_ampacity.execute(args_i2t)
    assert rc_i2t == 0
    cli_i2t_doc = json.loads(capsys.readouterr().out)
    assert cli_i2t_doc["pulse_screening"]["worst_regime"] == "melt_risk"
    assert "coupled_transient" not in cli_i2t_doc["paths"][0]["pulse_heating"]

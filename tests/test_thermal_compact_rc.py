"""Analytical and 3D-transient integration tests for compact thermal RC extraction."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.copper_neck_electrothermal import (
    make_neck_geometry,
    solve_copper_neck_pulse,
)
from eprjphys.solvers.thermal_compact_rc import (
    FosterStage,
    cauer_impedance,
    export_thermal_spice_subckt,
    extract_thermal_compact_model_from_step,
    foster_impedance,
    foster_to_cauer_ladder,
    simulate_compact_thermal_profile,
)


def test_foster_to_cauer_5stage_exact_across_6_decades() -> None:
    stages = [
        FosterStage(r_k_w=0.4, c_j_k=2.5e-4),   # tau = 1e-4 s
        FosterStage(r_k_w=1.2, c_j_k=2.0e-3),   # tau = 2.4e-3 s
        FosterStage(r_k_w=3.5, c_j_k=1.5e-2),   # tau = 5.25e-2 s
        FosterStage(r_k_w=6.0, c_j_k=2.0e-1),   # tau = 1.2 s
        FosterStage(r_k_w=12.0, c_j_k=5.0),     # tau = 60 s
    ]
    cauer, info = foster_to_cauer_ladder(stages)
    assert len(cauer) == 5
    for rung in cauer:
        assert rung.c_j_k > 0.0 and rung.r_k_w > 0.0
    assert info["max_freq_rel_err"] < 1.0e-10
    assert info["dc_resistance_rel_err"] < 1.0e-11

    s_test = 1j * np.geomspace(1.0e-4, 1.0e6, 64)
    zf = foster_impedance(s_test, stages)
    zc = cauer_impedance(s_test, cauer)
    assert np.max(np.abs(zf - zc) / np.abs(zf)) < 1.0e-10


def test_step_response_extraction_and_spice_subckt() -> None:
    true_stages = [
        FosterStage(r_k_w=1.5, c_j_k=1.0e-3),   # tau = 1.5e-3 s
        FosterStage(r_k_w=4.0, c_j_k=2.5e-2),   # tau = 0.1 s
        FosterStage(r_k_w=8.0, c_j_k=5.0e-1),   # tau = 4.0 s
    ]
    t = np.geomspace(1.0e-4, 30.0, 120)
    z_true = np.zeros_like(t)
    for st in true_stages:
        z_true += st.r_k_w * (1.0 - np.exp(-t / st.tau_s))

    extracted = extract_thermal_compact_model_from_step(t, z_true, n_stages=4, subckt_name="QFN1")
    assert extracted["passed"] is True
    assert extracted["confidence_level"] == "verified"
    assert extracted["rel_rmse"] < 0.005
    assert extracted["foster_cauer_check"]["max_freq_rel_err"] < 1.0e-10
    assert math.isclose(extracted["r_th_dc_k_w"], 13.5, rel_tol=0.01)

    cauer_txt = extracted["spice_cauer"]
    assert ".SUBCKT QFN1_CAUER junction ambient" in cauer_txt
    assert ".ENDS QFN1_CAUER" in cauer_txt
    foster_txt = export_thermal_spice_subckt(true_stages, subckt_name="PKG", topology="foster")
    assert ".SUBCKT PKG junction ambient" in foster_txt


def test_dynamic_pwm_and_step_simulation() -> None:
    stages = [FosterStage(r_k_w=2.0, c_j_k=0.05), FosterStage(r_k_w=5.0, c_j_k=0.2)]
    t = np.linspace(0.0, 8.0, 801)
    step = simulate_compact_thermal_profile(stages, t, 1.0, ambient_c=25.0)
    z_exact = sum(st.r_k_w * (1.0 - np.exp(-t / st.tau_s)) for st in stages)
    assert np.max(np.abs(np.asarray(step["delta_t_k"]) - z_exact)) < 1.0e-12

    # 50% duty cycle square wave -> average rise approaches half steady-state rise (3.5 K).
    p_pwm = np.where((np.arange(t.size) % 2) == 0, 1.0, 0.0)
    pwm = simulate_compact_thermal_profile(stages, t, p_pwm, ambient_c=25.0)
    assert 3.0 < pwm["delta_t_k"][-1] < 4.0


def test_extract_compact_model_from_copper_neck_transient() -> None:
    mask, src, snk, dx, dy = make_neck_geometry(
        length_mm=8.0, wide_mm=2.0, neck_length_mm=2.0, neck_width_mm=0.6, dx_mm=0.2
    )
    pulse = solve_copper_neck_pulse(
        mask,
        src,
        snk,
        dx_mm=dx,
        dy_mm=dy,
        thickness_mm=0.035,
        current_a=2.0,
        duration_s=0.05,
        n_steps=25,
        ambient_c=25.0,
        h_top_w_m2k=10.0,
        h_bot_w_m2k=10.0,
    )
    t_arr = np.asarray(pulse["times_s"], dtype=float)
    dt_arr = np.asarray(pulse["peak_temp_c_series"], dtype=float) - 25.0
    ext = extract_thermal_compact_model_from_step(t_arr, dt_arr, n_stages=3, subckt_name="NECK")
    assert ext["rel_rmse"] < 0.02
    assert ext["foster_cauer_check"]["max_freq_rel_err"] < 1.0e-9


def test_extract_thermal_volume_compact_rc_end_to_end() -> None:
    from shapely.geometry import box

    from eprjphys.solvers.thermal_compact_rc import extract_thermal_volume_compact_rc
    from eprjphys.solvers.thermal_volume import Slab, SurfaceCooling, solve_coupon_transient

    layers = (
        Slab(thickness_mm=0.035, k_xy_w_mk=390.0, k_z_w_mk=390.0),
        Slab(thickness_mm=0.80, k_xy_w_mk=0.8, k_z_w_mk=0.3),
        Slab(thickness_mm=0.035, k_xy_w_mk=390.0, k_z_w_mk=390.0),
    )
    cooling = SurfaceCooling(ambient_c=25.0, top_h_w_m2k=15.0, bottom_h_w_m2k=15.0)
    src = box(3.0, 3.0, 5.0, 5.0)
    ext = extract_thermal_volume_compact_rc(
        bounds_mm=(0.0, 0.0, 8.0, 8.0),
        layers=layers,
        source_mm=src,
        cooling=cooling,
        power_step_w=1.0,
        duration_s=10.0,
        dt_s=0.25,
        refinement=1,
        n_stages=4,
        subckt_name="COUPON3D",
    )
    assert ext["fvm_energy_rel"] < 1.0e-4
    assert ext["rel_rmse"] < 0.05
    assert ext["foster_cauer_check"]["max_freq_rel_err"] < 1.0e-9
    assert ".SUBCKT COUPON3D_CAUER junction ambient" in ext["spice_cauer"]

    # Validate extracted compact RC against an independent direct 3D PWM run.
    fvm_pwm = solve_coupon_transient(
        bounds_mm=(0.0, 0.0, 8.0, 8.0),
        layers=layers,
        source_mm=src,
        power_w=1.0,
        cooling=cooling,
        refinement=1,
        duration_s=10.0,
        dt_s=0.25,
        waveform="pwm",
        period_s=2.0,
        duty_cycle=0.5,
    )
    stages = [FosterStage(s["r_k_w"], s["c_j_k"]) for s in ext["foster_stages"]]
    t_pwm = np.asarray(fvm_pwm["times_s"], dtype=float)
    p_pwm = np.where((t_pwm % 2.0) < 1.0, 1.0, 0.0)
    rc_pwm = simulate_compact_thermal_profile(stages, t_pwm, p_pwm, ambient_c=25.0)
    dt_fvm = np.asarray(fvm_pwm["source_surface_c_series"], dtype=float) - 25.0
    dt_rc = np.asarray(rc_pwm["delta_t_k"], dtype=float)
    rel_err = float(np.sqrt(np.mean((dt_rc - dt_fvm) ** 2)) / max(float(np.max(dt_fvm)), 1e-6))
    assert rel_err < 0.10


def test_board_extract_thermal_compact_rc_demo_board() -> None:
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.thermal_compact_rc import board_extract_thermal_compact_rc

    board = load_board(demo_board_path())
    pad_refs = {p.refdes for p in board.pads if p.refdes and not p.is_placeholder}
    refdes = next(
        c.refdes for c in board.components if c.refdes in pad_refs and c.refdes.startswith("U")
    )
    ext = board_extract_thermal_compact_rc(
        board,
        refdes=refdes,
        power_w=0.5,
        side_mm=6.0,
        duration_s=2.0,
        dt_s=0.25,
        refinement=1,
        n_stages=3,
    )
    assert ext["refdes"] == refdes
    assert ext["cells"] > 0
    assert ext["fvm_energy_rel"] < 1.0e-3
    assert ext["rel_rmse"] < 0.05
    assert ext["foster_cauer_check"]["max_freq_rel_err"] < 1.0e-9
    assert ext["confidence_level"] == "screen_only"
    assert f".SUBCKT EPRJPHYS_{refdes}_CAUER junction ambient" in ext["spice_cauer"]


def test_compact_rc_validation_guards() -> None:
    with pytest.raises(ValueError):
        FosterStage(r_k_w=-1.0, c_j_k=0.1)
    with pytest.raises(ValueError):
        foster_to_cauer_ladder([])

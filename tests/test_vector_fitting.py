"""Tests for real-valued Relaxed Vector Fitting, state-space realization, and passivity audit."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.pdn_cavity import CavityPort, CavitySpec, solve_cavity_impedance
from eprjphys.solvers.si_line_rlgc import LineSpec, line_abcd, scattering
from eprjphys.solvers.vector_fitting import (
    evaluate_delayed_vector_fit,
    evaluate_vector_fit,
    export_vector_fit_spice,
    fit_delayed_vector_model,
    fit_vector_model,
    vector_fit_state_space,
)


def test_vector_fit_recovers_exact_6pole_rational_and_state_space() -> None:
    poles = np.array(
        [
            -2.0e8,
            -1.5e9,
            -1.0e8 + 2.0j * math.pi * 0.8e9,
            -1.0e8 - 2.0j * math.pi * 0.8e9,
            -2.5e8 + 2.0j * math.pi * 2.2e9,
            -2.5e8 - 2.0j * math.pi * 2.2e9,
        ],
        dtype=complex,
    )
    residues = np.array(
        [
            1.2e8,
            -4.0e8,
            0.8e8 + 0.5e8j,
            0.8e8 - 0.5e8j,
            1.5e8 - 0.3e8j,
            1.5e8 + 0.3e8j,
        ],
        dtype=complex,
    )
    d_true = 0.25
    f_hz = np.linspace(1.0e7, 4.0e9, 240)
    s = 1j * 2.0 * math.pi * f_hz
    h_true = d_true + np.sum(residues[None, :] / (s[:, None] - poles[None, :]), axis=1)

    model = fit_vector_model(f_hz, h_true, n_poles=6, domain="transfer", fit_d=True, n_iter=10)
    assert model.all_poles_stable is True
    assert model.rel_rmse < 1.0e-7

    # Exact real state-space equivalence: C (sI - A)^{-1} B + D == evaluate_vector_fit(s)
    ss = vector_fit_state_space(model)
    a_m, b_m, c_m, d_m = ss["A"], ss["B"], ss["C"], ss["D"]
    eye_n = np.eye(a_m.shape[0])
    s_chk = 1j * 2.0 * math.pi * np.geomspace(2.0e7, 3.5e9, 24)
    y_vf = evaluate_vector_fit(s_chk, model)
    y_ss = np.array(
        [float((c_m @ np.linalg.solve(sk * eye_n - a_m, b_m) + d_m).real[0, 0])
         + 1j * float((c_m @ np.linalg.solve(sk * eye_n - a_m, b_m) + d_m).imag[0, 0])
         for sk in s_chk],
        dtype=complex,
    )
    assert np.max(np.abs(y_vf - y_ss) / np.maximum(np.abs(y_vf), 1.0e-12)) < 1.0e-12


def test_vector_fit_pdn_cavity_resonance() -> None:
    spec = CavitySpec(length_a_mm=80.0, width_b_mm=50.0, thickness_d_mm=0.2, er=4.0, tan_delta=0.04)
    port = CavityPort("P1", x_mm=8.0, y_mm=8.0)
    f_hz = np.linspace(2.0e8, 2.2e9, 180)
    cav = solve_cavity_impedance(f_hz, spec, [port])
    z00 = cav["z_matrix"][:, 0, 0]

    model = fit_vector_model(f_hz, z00, n_poles=12, domain="z", fit_d=True, n_iter=10)
    assert model.all_poles_stable is True
    assert model.rel_rmse < 0.02
    assert model.passivity_ok is True


def test_vector_fit_lossy_microstrip_s21_and_spice_export() -> None:
    line = LineSpec(length_mm=20.0, z0_ohm=50.0, eps_eff=3.3, er=4.2, tan_delta=0.02)
    f_hz = np.linspace(1.0e7, 15.0e9, 200)
    s21 = scattering(line_abcd(f_hz, line), ref=50.0)[:, 1, 0]

    model = fit_vector_model(f_hz, s21, n_poles=16, domain="s", fit_d=True, n_iter=10)
    assert model.all_poles_stable is True
    assert model.rel_rmse < 0.02
    assert model.passivity_ok is True

    spice = export_vector_fit_spice(model, subckt_name="LINE_S21")
    assert ".SUBCKT LINE_S21 p_in p_out gnd" in spice
    assert ".ENDS LINE_S21" in spice


def test_delayed_vector_fit_long_microstrips_20ghz() -> None:
    f_hz = np.linspace(1.0e7, 20.0e9, 250)
    s_grid = 1j * 2.0 * math.pi * f_hz
    for length_mm, rmse_tol in ((80.0, 0.005), (150.0, 0.02)):
        line = LineSpec(length_mm=length_mm, z0_ohm=50.0, eps_eff=3.3, er=4.2, tan_delta=0.02)
        s21 = scattering(line_abcd(f_hz, line), ref=50.0)[:, 1, 0]
        dmodel = fit_delayed_vector_model(f_hz, s21, n_poles=12, domain="s", n_iter=10)
        assert dmodel.all_poles_stable is True
        assert dmodel.passivity_ok is True
        assert math.isclose(dmodel.delay_s, line.delay_s, rel_tol=0.05)
        assert dmodel.rel_rmse < rmse_tol
        y_eval = evaluate_delayed_vector_fit(s_grid, dmodel)
        assert np.max(np.abs(y_eval - s21)) < 0.05


def test_vector_fit_validation_guards() -> None:
    with pytest.raises(ValueError):
        fit_vector_model([1e6, 2e6], [1.0, 0.5], n_poles=6)
    with pytest.raises(ValueError):
        fit_vector_model(np.linspace(1e6, 1e8, 20), np.ones(20), n_poles=0)

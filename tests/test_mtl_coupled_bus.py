"""Tests for coupled N-conductor MTL frequency-domain crosstalk & modal solver."""

from __future__ import annotations

import cmath
import math

import numpy as np

from eprjphys.solvers.mtl_coupled_bus import (
    solve_mtl_sparameters,
    sweep_coupled_bus_crosstalk,
)


def _single_mode_s(
    gamma: complex, zc: complex, length_m: float, z0: float
) -> tuple[complex, complex]:
    ch = cmath.cosh(gamma * length_m)
    sh = cmath.sinh(gamma * length_m)
    denom = 2.0 * ch + (zc / z0 + z0 / zc) * sh
    s11 = ((zc / z0 - z0 / zc) * sh) / denom
    s21 = 2.0 / denom
    return s11, s21


def test_two_line_lossy_matches_analytical_even_odd_modes() -> None:
    """Independent analytical verification against closed-form even/odd decomposition."""
    f_hz = 2.5e9
    omega = 2.0 * math.pi * f_hz
    length_m = 0.08
    z0 = 50.0

    r_mat = np.array([[4.0, 0.4], [0.4, 4.0]])
    l_mat = np.array([[320e-9, 65e-9], [65e-9, 320e-9]])
    g_mat = np.array([[1e-3, -0.15e-3], [-0.15e-3, 1e-3]])
    c_mat = np.array([[120e-12, -22e-12], [-22e-12, 120e-12]])

    sol = solve_mtl_sparameters(
        r_mat, l_mat, g_mat, c_mat, length_m=length_m, freq_hz=f_hz, z0_ohm=z0
    )
    assert sol["passive"] is True
    assert sol["reciprocal"] is True
    s = sol["s_matrix"]

    # Closed-form even & odd modes.
    z_e = (r_mat[0, 0] + r_mat[0, 1]) + 1j * omega * (l_mat[0, 0] + l_mat[0, 1])
    z_o = (r_mat[0, 0] - r_mat[0, 1]) + 1j * omega * (l_mat[0, 0] - l_mat[0, 1])
    y_e = (g_mat[0, 0] + g_mat[0, 1]) + 1j * omega * (c_mat[0, 0] + c_mat[0, 1])
    y_o = (g_mat[0, 0] - g_mat[0, 1]) + 1j * omega * (c_mat[0, 0] - c_mat[0, 1])

    s11_e, s21_e = _single_mode_s(cmath.sqrt(z_e * y_e), cmath.sqrt(z_e / y_e), length_m, z0)
    s11_o, s21_o = _single_mode_s(cmath.sqrt(z_o * y_o), cmath.sqrt(z_o / y_o), length_m, z0)

    s11_ref = 0.5 * (s11_e + s11_o)
    s_next_ref = 0.5 * (s11_e - s11_o)
    s_thru_ref = 0.5 * (s21_e + s21_o)
    s_fext_ref = 0.5 * (s21_e - s21_o)

    assert abs(s[0, 0] - s11_ref) < 1e-10
    assert abs(s[0, 1] - s_next_ref) < 1e-10
    assert abs(s[2, 0] - s_thru_ref) < 1e-10
    assert abs(s[3, 0] - s_fext_ref) < 1e-10


def test_four_line_bus_passivity_reciprocity_and_spacing_trend() -> None:
    freqs = np.linspace(1e8, 5e9, 10)
    tight = sweep_coupled_bus_crosstalk(
        freqs, length_m=0.05, n_lines=4, width_mm=0.15, spacing_mm=0.15, height_mm=0.12
    )
    wide = sweep_coupled_bus_crosstalk(
        freqs, length_m=0.05, n_lines=4, width_mm=0.15, spacing_mm=0.60, height_mm=0.12
    )
    assert tight["passive"] is True and tight["reciprocal"] is True
    assert wide["passive"] is True and wide["reciprocal"] is True
    assert tight["max_singular_value"] <= 1.0 + 1e-9
    assert tight["max_reciprocity_error"] <= 1e-9
    assert wide["worst_next_db"] < tight["worst_next_db"]
    assert wide["worst_psnext_db"] < tight["worst_psnext_db"]
    assert tight["confidence_level"] == "screen_only"

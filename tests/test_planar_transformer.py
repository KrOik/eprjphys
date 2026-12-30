"""Tests for planar PCB transformer Dowell AC loss, leakage & CM capacitance solver."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.planar_transformer import (
    PlanarTransformerSpec,
    analyze_planar_transformer,
    dowell_layer_fr,
)


def test_dowell_layer_matches_numerical_eddy_integral() -> None:
    h = 0.07e-3
    sigma = 5.8e7
    mu0 = 4.0 * math.pi * 1e-7
    f_hz = 500.0e3
    delta = math.sqrt(2.0 / (2.0 * math.pi * f_hz * mu0 * sigma))
    xi = h / delta
    k = (1.0 + 1.0j) / delta
    h_l, h_r = 1.3, 2.8
    z = np.linspace(0.0, h, 4001)
    j_z = k * (-h_l * np.cosh(k * (h - z)) + h_r * np.cosh(k * z)) / np.sinh(k * h)
    fr_num = float(np.trapezoid(np.abs(j_z) ** 2, z)) / (((h_r - h_l) ** 2) / h)
    fr_an = dowell_layer_fr(xi, h_l, h_r)
    assert math.isclose(fr_an, fr_num, rel_tol=1e-6)


def test_dc_limit_and_interleaving_tradeoff() -> None:
    dc = analyze_planar_transformer(PlanarTransformerSpec(freq_khz=0.01))
    assert math.isclose(dc["ac_to_dc_ratio"], 1.0, rel_tol=1e-5)
    assert dc["mmf_residual"] < 1e-12
    assert dc["dowell_confidence"] == "verified"

    non_int = analyze_planar_transformer(
        PlanarTransformerSpec(layer_sequence=("P", "P", "S", "S"), freq_khz=500.0)
    )
    inter = analyze_planar_transformer(
        PlanarTransformerSpec(layer_sequence=("P", "S", "P", "S"), freq_khz=500.0)
    )
    assert inter["l_leak_uh"] < non_int["l_leak_uh"] / 3.0
    assert inter["ac_to_dc_ratio"] < non_int["ac_to_dc_ratio"]
    assert inter["c_ps_pf"] > non_int["c_ps_pf"]
    assert inter["i_cm_peak_a"] > non_int["i_cm_peak_a"]

    with pytest.raises(ValueError):
        analyze_planar_transformer(PlanarTransformerSpec(layer_sequence=("P", "P")))

"""Tests for Euler-Bernoulli clamped-free PCB cantilever beam modes."""

from __future__ import annotations

import math

from eprjphys.solvers.mechanics_pcb_natural_freq_cantilever import (
    CantileverPcbSpec,
    solve_pcb_cantilever_modes,
)


def test_pcb_cantilever_modes_roots_and_ratio() -> None:
    res = solve_pcb_cantilever_modes(CantileverPcbSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["max_root_res"] < 1e-12
    assert abs(res["ratio_f2_f1"] - 6.26689) / 6.26689 < 1e-4
    assert res["freqs_hz"][0] < res["freqs_hz"][1] < res["freqs_hz"][2]
    assert res["provenance"]["conservation"]["passed"] is True


def test_pcb_cantilever_length_inverse_square_scaling() -> None:
    r1 = solve_pcb_cantilever_modes(CantileverPcbSpec(length_mm=50.0))
    r2 = solve_pcb_cantilever_modes(CantileverPcbSpec(length_mm=100.0))
    assert math.isclose(r1["freqs_hz"][0], 4.0 * r2["freqs_hz"][0], rel_tol=1e-12)

"""Unit tests for 3-level Richardson/GCI 2D conductive FVM solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.adaptive_gci_2d_fvm import (
    AdaptiveGci2DSpec,
    solve_adaptive_gci_2d_fvm,
)


def test_adaptive_gci_conservation_and_order() -> None:
    res = solve_adaptive_gci_2d_fvm(AdaptiveGci2DSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_gauss_err"] < 1e-12
    assert res["p_observed"] > 0.3
    assert 0.0 <= res["gci_fine_pct"] < 5.0
    assert res["r_ext_mohm"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_adaptive_gci_straight_strip_exact() -> None:
    # Uniform width (neck == width) matches analytical R = L / (sigma * t * W).
    res = solve_adaptive_gci_2d_fvm(
        AdaptiveGci2DSpec(length_mm=4.0, width_mm=2.0, neck_width_mm=2.0)
    )
    r_exact_mohm = (4.0e-3 / (5.8e7 * 35.0e-6 * 2.0e-3)) * 1e3
    assert res["r_fine_mohm"] == pytest.approx(r_exact_mohm, rel=1e-12)
    assert res["max_gauss_err"] < 1e-12


def test_adaptive_gci_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_adaptive_gci_2d_fvm(AdaptiveGci2DSpec(neck_width_mm=3.0, width_mm=2.0))
    with pytest.raises(ValueError):
        solve_adaptive_gci_2d_fvm(AdaptiveGci2DSpec(nx_coarse=2))

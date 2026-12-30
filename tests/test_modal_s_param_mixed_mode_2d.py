"""Unit tests for 4-port coupled mixed-mode S-parameter extraction."""

from __future__ import annotations

import pytest

from eprjphys.solvers.modal_s_param_mixed_mode_2d import (
    MixedMode2DSpec,
    solve_mixed_mode_s_params,
)


def test_mixed_mode_symmetric_zero_conversion() -> None:
    res = solve_mixed_mode_s_params(MixedMode2DSpec(skew_ps=0.0))
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["unitarity_err"] < 1e-13
    assert res["reciprocity_err"] < 1e-13
    assert res["scd21_mag"] < 1e-14
    assert res["sdc21_mag"] < 1e-14
    assert res["provenance"]["conservation"]["passed"] is True


def test_mixed_mode_skew_creates_mode_conversion() -> None:
    res = solve_mixed_mode_s_params(MixedMode2DSpec(skew_ps=15.0, freq_ghz=5.0))
    assert res["unitarity_err"] < 1e-13
    assert res["reciprocity_err"] < 1e-13
    assert res["scd21_mag"] > 0.05


def test_mixed_mode_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_mixed_mode_s_params(MixedMode2DSpec(length_mm=0.0))
    with pytest.raises(ValueError):
        solve_mixed_mode_s_params(MixedMode2DSpec(er_even=0.5))

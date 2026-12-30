"""Unit tests for Tikhonov-regularized 2D inverse thermal source localization."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_2d_inverse_source_id import (
    InverseThermalSourceSpec,
    solve_thermal_2d_inverse_source_id,
)


def test_inverse_source_exact_noiseless_and_regularized_noisy() -> None:
    exact = solve_thermal_2d_inverse_source_id(
        InverseThermalSourceSpec(noise_k=0.0, reg_lambda=0.0)
    )
    assert exact["heat_err_rel"] < 1e-12
    assert exact["rec_err_rel"] < 1e-11
    assert exact["provenance"]["conservation"]["passed"] is True

    noisy = solve_thermal_2d_inverse_source_id(
        InverseThermalSourceSpec(noise_k=0.5, reg_lambda=1e-2)
    )
    assert noisy["heat_err_rel"] < 1e-12
    assert noisy["rec_err_rel"] < 0.2
    assert noisy["provenance"]["conservation"]["passed"] is True


def test_inverse_source_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_2d_inverse_source_id(InverseThermalSourceSpec(nx=4))
    with pytest.raises(ValueError, match="non-negative"):
        solve_thermal_2d_inverse_source_id(
            InverseThermalSourceSpec(true_powers_w=(1.0, -1.0, 0.0, 0.0))
        )

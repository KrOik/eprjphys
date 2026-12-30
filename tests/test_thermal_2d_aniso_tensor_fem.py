"""Unit tests for 2D rotated full-tensor anisotropic thermal P1 FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_2d_aniso_tensor_fem import (
    AnisoTensor2DFemSpec,
    solve_thermal_2d_aniso_tensor_fem,
)


def test_aniso_tensor_patch_test_and_rotation() -> None:
    res = solve_thermal_2d_aniso_tensor_fem(AnisoTensor2DFemSpec(mode="patch_test"))
    assert res["patch_err_k"] is not None and res["patch_err_k"] < 1e-12
    assert res["flux_err_rel"] < 1e-12
    assert res["sym_err"] < 1e-14
    assert abs(res["k_xy_w_mk"]) > 10.0

    # Rotated 90 deg swaps principal axes (higher flux when fast axis aligns with x).
    fast_x = solve_thermal_2d_aniso_tensor_fem(
        AnisoTensor2DFemSpec(mode="gradient_x", theta_deg=0.0)
    )
    slow_x = solve_thermal_2d_aniso_tensor_fem(
        AnisoTensor2DFemSpec(mode="gradient_x", theta_deg=90.0)
    )
    assert fast_x["q_in_w_m"] > slow_x["q_in_w_m"]
    assert fast_x["flux_err_rel"] < 1e-12 and slow_x["flux_err_rel"] < 1e-12


def test_aniso_tensor_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_2d_aniso_tensor_fem(AnisoTensor2DFemSpec(nx=1))
    with pytest.raises(ValueError, match="Unsupported mode"):
        solve_thermal_2d_aniso_tensor_fem(AnisoTensor2DFemSpec(mode="bad"))

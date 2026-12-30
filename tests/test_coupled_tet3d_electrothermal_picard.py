"""Unit tests for 3D P1 tetrahedral coupled electro-thermal Picard FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.coupled_tet3d_electrothermal_picard import (
    CoupledTet3DEtSpec,
    solve_coupled_tet3d_electrothermal,
)


def test_coupled_tet3d_et_conservation_and_zero_drive() -> None:
    res = solve_coupled_tet3d_electrothermal(CoupledTet3DEtSpec())
    assert res["converged"] is True
    assert res["kcl_err_rel"] < 1e-12
    assert res["energy_err_rel"] < 1e-12
    assert res["t_max_c"] > 25.0
    assert res["p_joule_w"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True

    zero = solve_coupled_tet3d_electrothermal(CoupledTet3DEtSpec(v_drive_v=0.0))
    assert zero["converged"] is True
    assert zero["t_max_c"] == 25.0
    assert zero["p_joule_w"] == 0.0


def test_coupled_tet3d_et_invalid_inputs() -> None:
    with pytest.raises(ValueError, match=">= 2"):
        solve_coupled_tet3d_electrothermal(CoupledTet3DEtSpec(nx=1))
    with pytest.raises(ValueError, match="non-negative"):
        solve_coupled_tet3d_electrothermal(CoupledTet3DEtSpec(v_drive_v=-0.1))

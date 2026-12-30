"""Unit tests for 3D P1 tetrahedral transient thermal FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_fem_tet_transient import (
    Tet3DTransientSpec,
    solve_thermal_3d_fem_tet_transient,
)


def test_tet3d_transient_energy_and_uniform_limit() -> None:
    uni = solve_thermal_3d_fem_tet_transient(Tet3DTransientSpec(uniform_check=True))
    assert uni["energy_err_rel"] < 1e-12
    assert uni["uni_err_rel"] is not None and uni["uni_err_rel"] < 1e-12
    assert uni["provenance"]["conservation"]["passed"] is True

    spot = solve_thermal_3d_fem_tet_transient(Tet3DTransientSpec(uniform_check=False))
    assert spot["energy_err_rel"] < 1e-12
    assert spot["dt_max_k"] > uni["dt_max_k"]


def test_tet3d_transient_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_3d_fem_tet_transient(Tet3DTransientSpec(nx=1))
    with pytest.raises(ValueError, match="t_end_s"):
        solve_thermal_3d_fem_tet_transient(Tet3DTransientSpec(t_end_s=0.0))

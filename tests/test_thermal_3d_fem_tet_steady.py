"""Unit tests for 3D P1 tetrahedral steady-state thermal FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_fem_tet_steady import (
    Tet3DThermalSpec,
    solve_thermal_3d_fem_tet_steady,
)


def test_tet3d_thermal_patch_test_exact() -> None:
    res = solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(mode="patch_test", nx=3, ny=3, nz=3))
    assert res["patch_err_k"] is not None and res["patch_err_k"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_tet3d_thermal_1d_slab_exact() -> None:
    res = solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(mode="slab_1d", nx=4, ny=4, nz=3))
    assert res["flux_err_rel"] < 1e-12
    assert res["slab_err_rel"] is not None and res["slab_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_tet3d_thermal_cu_via_slab_reduces_rth() -> None:
    bare = solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(mode="slab_1d", nx=4, ny=4, nz=3))
    via = solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(mode="cu_via_slab", nx=4, ny=4, nz=3))
    assert via["flux_err_rel"] < 1e-12
    assert via["r_th_k_w"] < bare["r_th_k_w"]
    assert via["provenance"]["conservation"]["passed"] is True


def test_tet3d_thermal_invalid_inputs() -> None:
    with pytest.raises(ValueError, match=">= 2"):
        solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(nx=1))
    with pytest.raises(ValueError, match="Unsupported mode"):
        solve_thermal_3d_fem_tet_steady(Tet3DThermalSpec(mode="bad"))

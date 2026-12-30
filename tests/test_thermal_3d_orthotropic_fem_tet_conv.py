"""Tests for 3D orthotropic [kx, ky, kz] P1 tetrahedral FEM patch test."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_orthotropic_fem_tet_conv import (
    OrthoTet3DPatchSpec,
    solve_ortho_tet3d_patch,
)


def test_ortho_tet3d_patch_exact() -> None:
    res = solve_ortho_tet3d_patch(OrthoTet3DPatchSpec())
    assert res["patch_err_k"] < 1e-12
    assert res["res_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True

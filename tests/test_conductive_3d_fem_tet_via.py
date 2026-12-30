"""Unit tests for 3D P1 tetrahedral conductive FEM via/pad spreading."""

from __future__ import annotations

import pytest

from eprjphys.solvers.conductive_3d_fem_tet_via import (
    Tet3DConductiveViaSpec,
    solve_conductive_3d_fem_tet_via,
)


def test_tet3d_conductive_patch_test_exact() -> None:
    res = solve_conductive_3d_fem_tet_via(
        Tet3DConductiveViaSpec(mode="patch_test", nx=3, ny=3, nz=3)
    )
    assert res["patch_err_v"] is not None and res["patch_err_v"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_tet3d_conductive_kcl_reciprocity_and_throat() -> None:
    wide = solve_conductive_3d_fem_tet_via(Tet3DConductiveViaSpec(nx=4, ny=4, nz=3, throat_cells=2))
    narrow = solve_conductive_3d_fem_tet_via(
        Tet3DConductiveViaSpec(nx=4, ny=4, nz=3, throat_cells=1)
    )
    assert wide["kcl_err_rel"] < 1e-12 and wide["recip_err_rel"] < 1e-12
    assert narrow["kcl_err_rel"] < 1e-12 and narrow["recip_err_rel"] < 1e-12
    assert narrow["r_mohm"] > wide["r_mohm"]
    assert wide["provenance"]["conservation"]["passed"] is True


def test_tet3d_conductive_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="throat_cells"):
        solve_conductive_3d_fem_tet_via(Tet3DConductiveViaSpec(throat_cells=10))
    with pytest.raises(ValueError, match="positive"):
        solve_conductive_3d_fem_tet_via(Tet3DConductiveViaSpec(v_drive_v=0.0))

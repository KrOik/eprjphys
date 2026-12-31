"""Tests for real-board 3D voxel thermal grid-convergence (GCI) service."""

from __future__ import annotations

from eprjphys.services.board_voxel_3d_grid_convergence import (
    run_board_voxel_3d_grid_convergence,
)


def test_board_voxel_3d_gci_all_levels_conserved() -> None:
    rep = run_board_voxel_3d_grid_convergence("tests/fixtures/public/mini_2layer.epro2")
    assert rep["all_conservation_passed"] is True
    assert len(rep["levels"]) == 3
    n0, n1, n2 = (lv["n_voxels"] for lv in rep["levels"])
    assert n0 < n1 < n2
    assert rep["max_energy_err_rel"] < 1e-10
    assert "**PASS**" in rep["markdown"]

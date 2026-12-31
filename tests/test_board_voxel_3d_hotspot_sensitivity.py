"""Tests for real-board 3D discrete-adjoint thermal hotspot sensitivity."""

from __future__ import annotations

from eprjphys.services.board_voxel_3d_hotspot_sensitivity import (
    compute_board_voxel_3d_hotspot_sensitivity,
)


def test_board_voxel_3d_hotspot_sensitivity_daplink_and_mini() -> None:
    for board in (
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        "tests/fixtures/public/mini_2layer.epro2",
    ):
        rep = compute_board_voxel_3d_hotspot_sensitivity(board, nx=10, ny=10, top_k=5)
        assert rep["provenance"]["conservation"]["passed"] is True
        assert rep["energy_err_rel"] < 1e-10
        assert rep["top_is_cooling"] is True
        assert rep["adjoint_top_sens"] < 0.0
        assert rep["fd_rel_err"] < 1e-4
        assert len(rep["top_voxels"]) == 5
        assert "**PASS**" in rep["markdown"]

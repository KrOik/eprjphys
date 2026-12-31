"""Integration tests for real-board 3D transient PCB voxelizer."""

from __future__ import annotations

from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient


def test_board_voxel_3d_transient_daplink_and_mini4() -> None:
    for p in (
        "tests/fixtures/public/mini_4layer.eprj3",
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
    ):
        res = solve_board_voxel_3d_transient(p, t_end_s=8.0, n_steps=8)
        assert res["cu_voxel_fraction"] > 0.2
        assert res["energy_err_rel"] < 1e-10
        assert res["monotone"] is True
        assert res["t_end_max_c"] > 25.0
        assert res["provenance"]["conservation"]["passed"] is True

"""Tests for real-board 3D coupled electro-thermal voxelizer & SSOR-PCG solver."""

from __future__ import annotations

import pytest

from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_electrothermal,
)


@pytest.mark.parametrize(
    "board_file",
    [
        "tests/fixtures/public/mini_2layer.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
    ],
)
def test_board_voxel_3d_electrothermal_conservation(board_file: str) -> None:
    res = solve_board_voxel_3d_electrothermal(
        board_file, nx=12, ny=12, current_a=2.0
    )
    assert res["converged"] is True
    assert res["kcl_err_rel"] < 1e-11
    assert res["energy_err_rel"] < 1e-11
    assert res["r_hot_ohm"] >= res["r_cold_ohm"] - 1e-15
    assert res["v_drop_hot_v"] >= res["v_drop_cold_v"] - 1e-15
    assert res["t_max_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True

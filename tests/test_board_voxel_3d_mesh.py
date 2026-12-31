"""Integration tests for real-board 3D anisotropic voxelizer & SSOR-PCG thermal solver."""

from __future__ import annotations

import pytest

from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal


@pytest.mark.parametrize(
    "board_path",
    [
        "tests/fixtures/public/mini_2layer.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
    ],
)
def test_board_voxel_3d_thermal_real_boards(board_path: str) -> None:
    res = solve_board_voxel_3d_thermal(board_path)
    assert res["cu_voxel_fraction"] > 0.0
    assert res["energy_err_rel"] < 1e-10
    assert res["t_max_voxel_c"] < res["t_max_all_fr4_c"]
    assert res["cooling_benefit_k"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_board_voxel_component_power_mapping() -> None:
    res = solve_board_voxel_3d_thermal(
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        component_powers_w={"U1": 1.2, "U2": 0.8},
    )
    assert set(res["mapped_components"]) == {"U1", "U2"}
    assert abs(res["total_power_w"] - 2.0) < 1e-12
    assert res["energy_err_rel"] < 1e-10
    assert res["cooling_benefit_k"] > 0.0

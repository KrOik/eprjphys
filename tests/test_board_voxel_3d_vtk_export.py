"""Tests for real-board 3D voxel VTK export and round-trip parser."""

from __future__ import annotations

from eprjphys.services.board_voxel_3d_vtk_export import (
    export_board_voxel_3d_vtk,
    parse_vtk_structured_scalars,
)


def test_board_voxel_3d_vtk_export_roundtrip(tmp_path) -> None:
    out_vtk = tmp_path / "mini_4layer.vtk"
    res = export_board_voxel_3d_vtk(
        "tests/fixtures/public/mini_4layer.eprj3",
        nx=12,
        ny=12,
        output_path=out_vtk,
    )
    assert out_vtk.exists()
    assert res["energy_err_rel"] < 1e-10
    assert res["vtk_roundtrip_err_k"] < 1e-5
    assert len(res["layer_slices"]) == res["dimensions"][2]

    parsed = parse_vtk_structured_scalars(out_vtk.read_text(encoding="utf-8"))
    assert parsed["dimensions"] == tuple(res["dimensions"])
    assert set(parsed["scalars"].keys()) == {"T_C", "k_xy_W_mK", "cu_mask"}
    assert res["provenance"]["conservation"]["passed"] is True

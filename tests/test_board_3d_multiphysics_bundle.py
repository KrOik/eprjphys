"""Tests for unified real-board 3D multiphysics bundle service."""

from __future__ import annotations

from eprjphys.services.board_3d_multiphysics_bundle import (
    run_board_3d_multiphysics_bundle,
)


def test_board_3d_multiphysics_bundle_real_pcb() -> None:
    res = run_board_3d_multiphysics_bundle(
        "tests/fixtures/public/mini_4layer.eprj3",
        nx=12,
        ny=12,
        power_w=3.0,
        current_a=2.0,
    )
    assert res["all_passed"] is True
    assert "mini_4layer.eprj3" in res["markdown"]
    assert res["vtk_summary"]["vtk_roundtrip_err_k"] < 1e-5
    assert res["electrothermal"]["kcl_err_rel"] < 1e-11
    assert res["gci"]["all_conservation_passed"] is True
    assert len(res["gci"]["levels"]) == 3
    assert res["compact_rc_summary"]["all_passed"] is True

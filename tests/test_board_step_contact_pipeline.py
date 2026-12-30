"""Tests for combined STEP package void-map + real-board 3D voxel pipeline."""

from __future__ import annotations

from eprjphys.services.board_step_contact_pipeline import (
    run_board_step_contact_pipeline,
)


def test_board_step_contact_pipeline_end_to_end() -> None:
    res = run_board_step_contact_pipeline(
        "tests/fixtures/public/mini_4layer.eprj3",
        "tests/fixtures/public/thermal_feet.step",
        power_w=3.5,
        nx=12,
        ny=12,
    )
    assert res["contact_source"] == "step_brep_extracted"
    assert res["step_face_count"] == 3
    assert res["monotone"] is True
    assert res["max_flux_err_rel"] < 1e-10
    assert res["t_j_system_0pct_c"] < res["t_j_system_20pct_c"] < res["t_j_system_40pct_c"]
    assert res["provenance"]["conservation"]["passed"] is True

"""Tests for real-board 3D transient voxel compact thermal RC SPICE extractor."""

from __future__ import annotations

from eprjphys.services.board_voxel_3d_compact_rc import extract_board_voxel_3d_compact_rc


def test_board_voxel_3d_compact_rc_spice_roundtrip() -> None:
    rep = extract_board_voxel_3d_compact_rc("tests/fixtures/public/mini_2layer.epro2")
    assert rep["all_passed"] is True
    assert rep["transient_energy_err_rel"] < 1e-10
    assert rep["rel_rmse"] < 0.05
    assert rep["foster_cauer_check"]["max_freq_rel_err"] < 1e-8
    assert rep["foster_cauer_check"]["dc_resistance_rel_err"] < 1e-8
    assert ".SUBCKT" in rep["spice_subckt"] and ".ENDS" in rep["spice_subckt"]

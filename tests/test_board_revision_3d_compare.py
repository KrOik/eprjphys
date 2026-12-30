"""Tests for real-board 3D multiphysics revision comparison service."""

from __future__ import annotations

from eprjphys.services.board_revision_3d_compare import compare_board_revisions_3d

_BOARD_A = "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"
_BOARD_B = "tests/fixtures/public/tutorial_demo/daplink_sanitized_v2.epro2"


def test_compare_board_revisions_3d_real_diff() -> None:
    rep = compare_board_revisions_3d(_BOARD_A, _BOARD_B, nx=10, ny=10)
    assert rep["all_conservation_passed"] is True
    assert all(rep["checks"].values())
    assert "daplink_sanitized.epro2" in rep["markdown"]
    assert "daplink_sanitized_v2.epro2" in rep["markdown"]
    assert "**PASS**" in rep["markdown"]


def test_compare_board_revisions_3d_self_symmetry() -> None:
    rep = compare_board_revisions_3d(_BOARD_A, _BOARD_A, nx=10, ny=10)
    assert rep["all_conservation_passed"] is True
    for k, v in rep["deltas"].items():
        assert abs(v) < 1e-12, f"{k}={v}"

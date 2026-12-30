"""Tests for board_stackup_pde_audit coupled PDE workflow (Wave 167)."""

import pytest

from eprjphys.solvers.board_stackup_pde_audit import (
    BoardStackupPdeSpec,
    audit_board_stackup_pde,
)


def test_coupled_board_stackup_pde_invariants() -> None:
    res = audit_board_stackup_pde(BoardStackupPdeSpec())
    assert res["confidence_level"] == "verified"
    assert res["fvm_sym_err"] < 1e-11
    assert res["fvm_duality_err"] < 1e-11
    assert res["cavity_rect_err_pct"] < 1.0
    # Stitched cavity eliminates the 0 Hz DC mode (f1_stitched > 0 MHz).
    assert res["f1_stitched_mhz"] > 0.0 and res["f1_bare_mhz"] > 0.0


def test_invalid_board_pde_spec_rejected() -> None:
    with pytest.raises(ValueError):
        audit_board_stackup_pde(BoardStackupPdeSpec(n_conductors=1))

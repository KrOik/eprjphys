"""Unit tests for 2D MoM coupled differential microstrip solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_diff_microstrip_mom import (
    DiffMicrostripMomSpec,
    solve_diff_microstrip_mom,
)


def test_diff_microstrip_mom_spd_and_decoupling() -> None:
    tight = solve_diff_microstrip_mom(DiffMicrostripMomSpec(gap_mm=0.15))
    wide = solve_diff_microstrip_mom(DiffMicrostripMomSpec(gap_mm=15.0))
    assert tight["sym_err"] == 0.0
    assert tight["pot_res"] < 1e-12
    assert tight["spd_ok"] is True
    assert 0.0 < tight["z_odd_ohm"] < tight["z_even_ohm"]
    assert abs(wide["z_even_ohm"] - wide["z_odd_ohm"]) < 0.05
    assert tight["provenance"]["conservation"]["passed"] is True


def test_diff_microstrip_mom_invalid() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_diff_microstrip_mom(DiffMicrostripMomSpec(gap_mm=0.0))

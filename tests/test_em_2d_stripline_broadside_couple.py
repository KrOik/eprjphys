"""Unit tests for analytical elliptic-integral edge-coupled stripline solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_stripline_broadside_couple import (
    CoupledStriplineSpec,
    solve_coupled_stripline_modes,
)


def test_coupled_stripline_identities_and_decoupling() -> None:
    res = solve_coupled_stripline_modes(CoupledStriplineSpec())
    assert res["geom_err"] < 1e-14
    assert 0.0 < res["z_odd_ohm"] < res["z_even_ohm"]
    assert res["z_diff_ohm"] == pytest.approx(2.0 * res["z_odd_ohm"])
    assert res["provenance"]["conservation"]["passed"] is True

    wide = solve_coupled_stripline_modes(CoupledStriplineSpec(gap_s_mm=10.0))
    assert abs(wide["z_even_ohm"] - wide["z_odd_ohm"]) < 1e-5
    assert wide["coupling_k"] < 1e-6


def test_coupled_stripline_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_coupled_stripline_modes(CoupledStriplineSpec(gap_s_mm=0.0))
    with pytest.raises(ValueError, match="er_sub"):
        solve_coupled_stripline_modes(CoupledStriplineSpec(er_sub=0.5))

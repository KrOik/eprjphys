"""Tests for high-speed PCB via transition antipad capacitance model."""

from __future__ import annotations

from eprjphys.solvers.em_2d_via_antipad_cap_axi import (
    ViaAntipadCapSpec,
    solve_via_antipad_cap,
)


def test_via_antipad_cap_additivity_and_monotonicity() -> None:
    res = solve_via_antipad_cap(ViaAntipadCapSpec())
    assert res["add_err"] < 1e-15
    assert res["monotone"] is True
    assert res["c_wide_antipad_pf"] < res["c_via_pf"]
    assert res["provenance"]["conservation"]["passed"] is True

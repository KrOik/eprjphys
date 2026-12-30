"""Tests for 90-deg vs 45-deg mitered microstrip bend S-parameter model."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_bend_discontinuity import (
    MicrostripBendSpec,
    solve_microstrip_bend_discontinuity,
)


def test_microstrip_bend_passive_reciprocal_and_miter_gain() -> None:
    res = solve_microstrip_bend_discontinuity(MicrostripBendSpec())
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["max_recip_err"] < 1e-14
    assert res["s11_miter_db"] < res["s11_sharp_db"]
    assert res["provenance"]["conservation"]["passed"] is True

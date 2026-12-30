"""Tests for broadband CPW conductor + dielectric attenuation model."""

from __future__ import annotations

from eprjphys.solvers.em_2d_cpw_loss_tangent_attenuation import (
    CpwLossSpec,
    solve_cpw_broadband_loss,
)


def test_cpw_broadband_loss_additive_and_monotone() -> None:
    res = solve_cpw_broadband_loss(CpwLossSpec())
    assert res["max_add_err"] < 1e-15
    assert res["monotone"] is True
    assert res["provenance"]["conservation"]["passed"] is True

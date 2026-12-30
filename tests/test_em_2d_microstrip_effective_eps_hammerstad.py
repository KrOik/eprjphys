"""Tests for Hammerstad-Jensen microstrip effective permittivity & Z0."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_effective_eps_hammerstad import (
    HammerstadMicrostripSpec,
    solve_hammerstad_microstrip,
)


def test_hammerstad_microstrip_air_limit_and_monotonicity() -> None:
    res = solve_hammerstad_microstrip(HammerstadMicrostripSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["max_air_err"] < 1e-15
    assert res["monotone"] is True
    assert res["provenance"]["conservation"]["passed"] is True
    assert res["z0_values_ohm"][0] > res["z0_values_ohm"][-1]
    assert all(1.0 < e < 4.2 for e in res["eps_eff_values"])


def test_hammerstad_microstrip_air_substrate_returns_unity() -> None:
    res = solve_hammerstad_microstrip(HammerstadMicrostripSpec(eps_r=1.0))
    assert max(abs(e - 1.0) for e in res["eps_eff_values"]) < 1e-15

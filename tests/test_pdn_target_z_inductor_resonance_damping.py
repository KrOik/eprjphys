"""Tests for RLC damped PDN resonance suppression & passivity."""

from __future__ import annotations

from eprjphys.solvers.pdn_target_z_inductor_resonance_damping import (
    PdnDampingSpec,
    solve_pdn_resonance_damping,
)


def test_pdn_resonance_damping_passive_and_attenuates() -> None:
    res = solve_pdn_resonance_damping(PdnDampingSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["passive"] is True
    assert res["z_pk_damped_mohm"] < res["z_pk_raw_mohm"]
    assert res["attenuation_db"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True

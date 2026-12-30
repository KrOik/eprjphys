"""Tests for coaxial_via_transition solver (Wave 136)."""

import pytest

from eprjphys.solvers.coaxial_via_transition import (
    CoaxialViaSpec,
    analyze_coaxial_via_transition,
)


def test_tem_duality_and_optimal_antipad_match() -> None:
    base = analyze_coaxial_via_transition(CoaxialViaSpec())
    assert base["duality_rel"] < 1e-12
    assert base["z_id_rel"] < 1e-12
    assert base["max_sv"] <= 1.0 + 1e-12
    assert base["coax_confidence"] == "verified"
    assert base["confidence_level"] == "screen_only"

    opt = analyze_coaxial_via_transition(CoaxialViaSpec(antipad_mil=base["antipad_opt_mil"]))
    assert abs(opt["z_coax_ohm"] - 50.0) < 1e-9
    assert abs(opt["mismatch_pct"]) < 1e-9


def test_invalid_coaxial_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_coaxial_via_transition(CoaxialViaSpec(antipad_mil=8.0, drill_mil=10.0))

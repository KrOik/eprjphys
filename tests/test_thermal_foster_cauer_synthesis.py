"""Unit tests for exact rational Foster-to-Cauer RC thermal synthesis."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_foster_cauer_synthesis import (
    FosterCauerSpec,
    synthesize_foster_to_cauer,
)


def test_foster_to_cauer_exact_equivalence() -> None:
    res = synthesize_foster_to_cauer(FosterCauerSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["passive"] is True
    assert len(res["cauer_r_k_w"]) == 4
    assert len(res["cauer_c_j_k"]) == 4
    assert res["dc_sum_err"] < 1e-13
    assert res["max_freq_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_foster_to_cauer_single_pole_exact() -> None:
    res = synthesize_foster_to_cauer(FosterCauerSpec(r_poles_k_w=(2.5,), tau_poles_s=(0.5,)))
    assert res["cauer_r_k_w"][0] == pytest.approx(2.5, rel=1e-14)
    assert res["cauer_c_j_k"][0] == pytest.approx(0.2, rel=1e-14)


def test_foster_to_cauer_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        synthesize_foster_to_cauer(FosterCauerSpec(r_poles_k_w=(1.0, 2.0), tau_poles_s=(0.1, 0.1)))
    with pytest.raises(ValueError):
        synthesize_foster_to_cauer(FosterCauerSpec(r_poles_k_w=(-1.0,), tau_poles_s=(0.1,)))

"""Tests for buck inductor RMS ripple quadrature & Steinmetz core loss."""

from __future__ import annotations

import math

from eprjphys.solvers.power_inductor_ripple_core_steinmetz import (
    InductorRmsSteinmetzSpec,
    solve_inductor_rms_steinmetz,
)


def test_inductor_rms_steinmetz_identities() -> None:
    res = solve_inductor_rms_steinmetz(InductorRmsSteinmetzSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["rms_id_err"] < 1e-13
    assert res["scale_err"] < 1e-14
    assert res["provenance"]["conservation"]["passed"] is True
    assert res["p_core_w"] > 0.0


def test_inductor_rms_zero_ripple_matches_dc() -> None:
    res = solve_inductor_rms_steinmetz(InductorRmsSteinmetzSpec(i_dc_a=6.5, delta_i_a=0.0))
    assert math.isclose(res["i_rms_a"], 6.5, rel_tol=1e-15)
    assert res["rms_id_err"] < 1e-14

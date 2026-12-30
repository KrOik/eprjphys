"""Unit tests for exact Dowell multilayer foil/PCB winding AC loss solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.inductor_winding_dowell_2d_loss import (
    DowellWindingSpec,
    analyze_dowell_winding_loss,
)


def test_dowell_asymptotic_and_optimal_thickness() -> None:
    res = analyze_dowell_winding_loss(DowellWindingSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["f_r"] > 1.0
    assert res["asymp_err_rel"] < 1e-12
    assert res["optimal_thickness_um"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_dowell_dc_limit_and_layer_monotonicity() -> None:
    dc = analyze_dowell_winding_loss(DowellWindingSpec(freq_khz=0.0))
    assert dc["f_r"] == pytest.approx(1.0, abs=1e-12)
    m1 = analyze_dowell_winding_loss(DowellWindingSpec(m_layers=1))
    m6 = analyze_dowell_winding_loss(DowellWindingSpec(m_layers=6))
    assert m6["f_r"] > m1["f_r"]


def test_dowell_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_dowell_winding_loss(DowellWindingSpec(m_layers=0))
    with pytest.raises(ValueError):
        analyze_dowell_winding_loss(DowellWindingSpec(porosity_eta=1.5))

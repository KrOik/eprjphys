"""Tests for PCB Rogowski air-core current coil mutual inductance & damping."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_rogowski_current_coil import (
    RogowskiCoilSpec,
    analyze_pcb_rogowski_coil,
)


def test_rogowski_flux_matches_quadrature_exact() -> None:
    res = analyze_pcb_rogowski_coil(RogowskiCoilSpec())
    assert res["flux_confidence"] == "verified"
    assert res["flux_quad_rel_err"] < 1e-12
    assert res["m_nh"] > 0.0
    assert res["f_srf_mhz"] > 1.0
    assert res["v_out_mv"] > 0.0


def test_rogowski_invalid_radii_raise() -> None:
    with pytest.raises(ValueError):
        analyze_pcb_rogowski_coil(RogowskiCoilSpec(r_in_mm=15.0, r_out_mm=10.0))
    with pytest.raises(ValueError):
        analyze_pcb_rogowski_coil(RogowskiCoilSpec(n_turns=1))

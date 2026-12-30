"""Unit tests for planar PCB spiral inductor Grover PEEC solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_planar_spiral_peec_q import (
    PlanarSpiralPeecSpec,
    analyze_planar_spiral_peec,
)


def test_planar_spiral_peec_symmetry_and_turns() -> None:
    r3 = analyze_planar_spiral_peec(PlanarSpiralPeecSpec(n_turns=3))
    r5 = analyze_planar_spiral_peec(PlanarSpiralPeecSpec(n_turns=5))
    assert r3["model_basis"] == "analytical"
    assert r3["confidence_level"] == "verified"
    assert r3["sym_err"] == 0.0
    assert r3["l_peec_nh"] > 0.0
    assert r5["l_peec_nh"] > r3["l_peec_nh"]
    assert r3["q_factor"] > 1.0
    assert r3["f_srf_mhz"] > 13.56
    assert r3["provenance"]["conservation"]["passed"] is True


def test_planar_spiral_peec_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_planar_spiral_peec(PlanarSpiralPeecSpec(n_turns=0))
    with pytest.raises(ValueError):
        analyze_planar_spiral_peec(PlanarSpiralPeecSpec(outer_mm=0.2, n_turns=6))

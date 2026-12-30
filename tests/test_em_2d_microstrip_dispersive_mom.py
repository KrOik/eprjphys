"""Unit tests for 2D MoM microstrip charge solver & Kobayashi dispersion."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_microstrip_dispersive_mom import (
    MicrostripMomSpec,
    solve_microstrip_dispersive_mom,
)


def test_microstrip_mom_symmetry_residual_and_dispersion() -> None:
    dc = solve_microstrip_dispersive_mom(MicrostripMomSpec(freq_ghz=0.0))
    hi = solve_microstrip_dispersive_mom(MicrostripMomSpec(freq_ghz=40.0))
    assert dc["sym_err"] == 0.0
    assert dc["pot_res"] < 1e-12
    assert dc["edge_peaking_ratio"] > 1.3
    assert dc["eps_eff_0"] < hi["eps_eff_f"] < 4.2
    assert hi["z0_f_ohm"] < dc["z0_qs_ohm"]
    assert hi["provenance"]["conservation"]["passed"] is True


def test_microstrip_mom_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Positive"):
        solve_microstrip_dispersive_mom(MicrostripMomSpec(width_mm=0.0))
    with pytest.raises(ValueError, match="n_strips"):
        solve_microstrip_dispersive_mom(MicrostripMomSpec(n_strips=4))

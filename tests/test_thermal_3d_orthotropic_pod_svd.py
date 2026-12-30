"""Tests for POD-SVD parametric orthotropic thermal ROM."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_orthotropic_pod_svd import (
    PodThermalSweepSpec,
    solve_pod_thermal_sweep,
)


def test_pod_thermal_sweep_accuracy_and_orthogonality() -> None:
    res = solve_pod_thermal_sweep(PodThermalSweepSpec())
    assert res["orth_err"] < 1e-13
    assert res["energy_capture"] > 0.9999
    assert res["recon_err_rel"] < 0.01
    assert res["t_max_rom_c"] > 25.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True

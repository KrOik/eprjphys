"""Unit tests for large-scale SSOR-PCG 3D orthotropic transient heat FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_transient_pcg_large import (
    Thermal3DPcgSpec,
    solve_thermal_3d_transient_pcg,
)


def test_thermal_3d_pcg_large_energy_balance() -> None:
    res = solve_thermal_3d_transient_pcg(Thermal3DPcgSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["n_cells"] == 12 * 12 * 6
    assert res["max_pcg_res"] < 1e-10
    assert res["energy_err_rel"] < 1e-10
    assert res["t_peak_end_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_thermal_3d_pcg_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_thermal_3d_transient_pcg(Thermal3DPcgSpec(power_w=0.0))

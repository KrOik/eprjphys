"""Unit tests for 2D FVM Green's-matrix thermal placement optimizer."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_hotspot_placement_sa_opt import (
    ThermalPlacementOptSpec,
    optimize_thermal_placement,
)


def test_thermal_placement_opt_reduces_hotspot() -> None:
    res = optimize_thermal_placement(ThermalPlacementOptSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["delta_t_drop_k"] > 0.5
    assert res["t_peak_after_c"] < res["t_peak_before_c"]
    assert res["superpos_err_k"] < 1e-11
    assert res["heat_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_thermal_placement_opt_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        optimize_thermal_placement(ThermalPlacementOptSpec(powers_w=()))
    with pytest.raises(ValueError):
        optimize_thermal_placement(ThermalPlacementOptSpec(h_conv_w_m2k=0.0))

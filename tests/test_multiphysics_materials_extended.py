"""Tests for extended temperature-dependent material properties in multiphysics_core."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.multiphysics_core import (
    aluminum_6061_thermal_conductivity,
    copper_skin_depth_m,
    silicon_thermal_conductivity,
)


def test_silicon_and_aluminum_thermal_conductivity() -> None:
    k_si_27 = silicon_thermal_conductivity(26.85)  # 300 K
    assert abs(k_si_27 - 148.0) < 1e-10
    assert silicon_thermal_conductivity(125.0) < silicon_thermal_conductivity(25.0)
    assert abs(aluminum_6061_thermal_conductivity(20.0) - 167.0) < 1e-12
    assert aluminum_6061_thermal_conductivity(100.0) > aluminum_6061_thermal_conductivity(20.0)
    with pytest.raises(ValueError):
        silicon_thermal_conductivity(300.0)


def test_copper_skin_depth_scaling() -> None:
    d_1m = copper_skin_depth_m(1.0e6, 20.0)
    d_4m = copper_skin_depth_m(4.0e6, 20.0)
    assert abs(d_1m / d_4m - 2.0) < 1e-12
    assert copper_skin_depth_m(1.0e6, 100.0) > d_1m
    assert math.isclose(d_1m * 1e6, 65.2, rel_tol=0.05)

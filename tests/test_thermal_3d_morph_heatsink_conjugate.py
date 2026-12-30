"""Unit tests for conjugate plate-fin heatsink + 1D channel airflow solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_morph_heatsink_conjugate import (
    HeatsinkConjugateSpec,
    solve_heatsink_conjugate_thermal,
)


def test_heatsink_conjugate_enthalpy_conservation() -> None:
    res = solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["enthalpy_err_rel"] < 1e-12
    assert 0.5 < res["fin_efficiency"] <= 1.0
    assert res["t_air_out_c"] > 30.0
    assert res["t_base_max_c"] > res["t_air_out_c"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_heatsink_conjugate_airflow_monotonicity() -> None:
    low = solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec(flow_cfm=3.0))
    high = solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec(flow_cfm=18.0))
    assert high["t_air_out_c"] < low["t_air_out_c"]
    assert high["t_base_max_c"] < low["t_base_max_c"]


def test_heatsink_conjugate_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec(flow_cfm=0.0))
    with pytest.raises(ValueError):
        solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec(n_fins=60))

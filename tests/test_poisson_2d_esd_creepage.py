"""Tests for poisson_2d_esd_creepage solver (Wave 162)."""

import pytest

from eprjphys.solvers.poisson_2d_esd_creepage import (
    HvCreepage2DSpec,
    solve_poisson_2d_hv_creepage,
)


def test_parallel_plate_exact_field_and_charge_conservation() -> None:
    pp = solve_poisson_2d_hv_creepage(HvCreepage2DSpec(parallel_plate_check=True))
    assert pp["confidence_level"] == "verified"
    assert pp["charge_err_rel"] < 1e-11
    assert pp["pp_err_rel"] is not None and pp["pp_err_rel"] < 1e-11


def test_hv_trace_pair_shows_edge_enhancement() -> None:
    res = solve_poisson_2d_hv_creepage(HvCreepage2DSpec(mask_thickness_um=0.0))
    assert res["charge_err_rel"] < 1e-11
    assert res["enhancement_factor"] > 1.2


def test_invalid_hv_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_poisson_2d_hv_creepage(HvCreepage2DSpec(voltage_v=-100.0))

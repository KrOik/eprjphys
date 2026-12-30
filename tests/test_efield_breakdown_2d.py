"""Tests for 2D finite-volume electrostatic creepage & dielectric breakdown solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.efield_breakdown_2d import (
    EfieldCrossSectionSpec,
    solve_efield_2d_cross_section,
    solve_uniform_capacitor_2d,
)


def test_uniform_capacitor_matches_exact_analytical() -> None:
    v_app = 100.0
    gap_mm = 0.5
    width_mm = 4.0
    er = 4.4
    res = solve_uniform_capacitor_2d(v_app, gap_mm, width_mm, er=er, nx=8, ny=8)
    assert res["charge_balance_rel"] < 1e-10
    eps0 = 8.8541878128e-12
    c_ref_pf_cm = (eps0 * er * (width_mm * 1e-3) / (gap_mm * 1e-3)) * 1e12 * 1e-2
    assert math.isclose(res["c_pf_per_cm"], c_ref_pf_cm, rel_tol=1e-10)
    assert math.isclose(res["e_max_kv_mm"], (v_app * 1e-3) / gap_mm, rel_tol=1e-10)


def test_cross_section_conservation_gap_mask_and_altitude() -> None:
    narrow = solve_efield_2d_cross_section(
        EfieldCrossSectionSpec(voltage_v=500.0, gap_mm=0.4, soldermask_thickness_mm=0.0)
    )
    wide = solve_efield_2d_cross_section(
        EfieldCrossSectionSpec(voltage_v=500.0, gap_mm=1.2, soldermask_thickness_mm=0.0)
    )
    masked = solve_efield_2d_cross_section(
        EfieldCrossSectionSpec(voltage_v=500.0, gap_mm=0.4, soldermask_thickness_mm=0.025)
    )
    hi_alt = solve_efield_2d_cross_section(
        EfieldCrossSectionSpec(voltage_v=500.0, gap_mm=0.4, altitude_m=3000.0)
    )

    for res in (narrow, wide, masked, hi_alt):
        assert res["pde_confidence"] == "verified"
        assert res["charge_balance_rel"] < 1e-9
        assert res["confidence_level"] == "screen_only"

    assert wide["e_max_air_kv_mm"] < narrow["e_max_air_kv_mm"]
    assert masked["e_max_air_kv_mm"] < narrow["e_max_air_kv_mm"]
    assert masked["c_pf_per_cm"] > narrow["c_pf_per_cm"]
    assert hi_alt["v_paschen_v"] < narrow["v_paschen_v"]

    with pytest.raises(ValueError):
        solve_efield_2d_cross_section(EfieldCrossSectionSpec(voltage_v=-10.0))

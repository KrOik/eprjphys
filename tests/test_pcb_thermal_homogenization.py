"""Tests for anisotropic PCB thermal stackup homogenization & HS bounds."""

from __future__ import annotations

import math

import pytest
import shapely

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.pcb_thermal_homogenization import (
    StackupThermalLayer,
    board_homogenize_thermal_stackup,
    hashin_shtrikman_2d_bounds,
    homogenize_pcb_thermal_stackup,
)
from eprjphys.solvers.thermal_volume import Slab, SurfaceCooling, solve_coupon


def test_hashin_shtrikman_2d_bounds_ordering_and_limits() -> None:
    k_fr4, k_cu = 0.8, 385.0
    assert hashin_shtrikman_2d_bounds(0.0, k_fr4, k_cu) == (k_fr4, k_fr4)
    assert hashin_shtrikman_2d_bounds(1.0, k_fr4, k_cu) == (k_cu, k_cu)

    for alpha in (0.05, 0.25, 0.5, 0.75, 0.95):
        k_ser = 1.0 / (alpha / k_cu + (1.0 - alpha) / k_fr4)
        k_par = alpha * k_cu + (1.0 - alpha) * k_fr4
        k_lo, k_hi = hashin_shtrikman_2d_bounds(alpha, k_fr4, k_cu)
        assert k_ser <= k_lo <= k_hi <= k_par
        # Symmetry under phase swap
        s_lo, s_hi = hashin_shtrikman_2d_bounds(1.0 - alpha, k_cu, k_fr4)
        assert math.isclose(k_lo, s_lo, rel_tol=1e-12)
        assert math.isclose(k_hi, s_hi, rel_tol=1e-12)


def test_homogenization_matches_3d_coupon_1d_vertical_conduction() -> None:
    """Independent cross-check against 3D FVM coupon with adiabatic lateral cuts."""
    layers = (
        StackupThermalLayer("Top", thickness_mm=0.035, copper_fraction=1.0, k_cu_w_mk=385.0),
        StackupThermalLayer(
            "Core", thickness_mm=1.0, copper_fraction=0.0, k_diel_xy_w_mk=0.8, k_diel_z_w_mk=0.35
        ),
        StackupThermalLayer("Bot", thickness_mm=0.035, copper_fraction=1.0, k_cu_w_mk=385.0),
    )
    hom = homogenize_pcb_thermal_stackup(layers, via_count=0, roi_area_mm2=16.0)
    assert hom["confidence_level"] == "verified"

    bounds = (0.0, 0.0, 4.0, 4.0)
    power_w = 1.0
    slabs = (
        Slab(0.035, 385.0, 385.0),
        Slab(1.0, 0.8, 0.35),
        Slab(0.035, 385.0, 385.0),
    )
    vol = solve_coupon(
        bounds_mm=bounds,
        layers=slabs,
        source_mm=shapely.box(*bounds),
        power_w=power_w,
        cooling=SurfaceCooling(
            ambient_c=25.0,
            top_h_w_m2k=0.0,
            bottom_h_w_m2k=0.0,
            bottom_isothermal=True,
        ),
        refinement=1,
    )
    dt_fvm = float(vol["peak_top_surface_c"]) - 25.0
    area_m2 = 16.0 * 1e-6
    dt_hom = power_w * hom["r_z_bare_m2k_w"] / area_m2
    assert math.isclose(dt_fvm, dt_hom, rel_tol=1e-5), f"{dt_fvm} vs {dt_hom}"


def test_via_array_enhancement_and_demo_board_extraction() -> None:
    layers = (
        StackupThermalLayer("Top", 0.035, copper_fraction=0.5),
        StackupThermalLayer("Core", 1.50, copper_fraction=0.0),
        StackupThermalLayer("Bot", 0.035, copper_fraction=0.5),
    )
    r0 = homogenize_pcb_thermal_stackup(layers, via_count=0, roi_area_mm2=25.0)
    r9 = homogenize_pcb_thermal_stackup(layers, via_count=9, roi_area_mm2=25.0)
    r25 = homogenize_pcb_thermal_stackup(layers, via_count=25, roi_area_mm2=25.0)
    assert r0["k_z_eff_w_mk"] < r9["k_z_eff_w_mk"] < r25["k_z_eff_w_mk"]
    assert r25["anisotropy_ratio"] < r0["anisotropy_ratio"]
    assert r0["k_xy_hs_lower_w_mk"] < r0["k_xy_hs_upper_w_mk"] <= r0["k_xy_eff_w_mk"]

    board = load_board(demo_board_path())
    res_board = board_homogenize_thermal_stackup(board)
    assert res_board["total_thickness_mm"] > 0.0
    assert res_board["k_xy_eff_w_mk"] >= res_board["k_z_eff_w_mk"]
    for lyr in res_board["layers"]:
        assert 0.0 <= lyr["copper_fraction"] <= 1.0
    assert res_board["via_count"] >= 0
    with pytest.raises(ValueError):
        homogenize_pcb_thermal_stackup(())

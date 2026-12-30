"""Tests for exact 3D analytical thermal spreading resistance solver."""

from __future__ import annotations

import math

import pytest
import shapely

from eprjphys.solvers.thermal_spreading_3d import (
    RectangularHeatSource,
    SpreadingPlateSpec,
    solve_multi_source_spreading_3d,
    solve_thermal_spreading_3d,
)
from eprjphys.solvers.thermal_volume import Slab, SurfaceCooling, solve_coupon


def test_full_coverage_reduces_to_exact_1d_limit() -> None:
    res = solve_thermal_spreading_3d(
        SpreadingPlateSpec(
            plate_x_mm=30.0,
            plate_y_mm=20.0,
            thickness_mm=2.0,
            source_x_mm=30.0,
            source_y_mm=20.0,
            k_xy_w_mk=200.0,
            k_z_w_mk=50.0,
            h_bottom_w_m2k=40.0,
            power_w=10.0,
        )
    )
    assert res["confidence_level"] == "verified"
    assert res["r_spreading_avg_k_w"] < 1e-12
    assert math.isclose(res["r_total_avg_k_w"], res["r_1d_k_w"], rel_tol=1e-12)
    area = 30e-3 * 20e-3
    r_1d_exact = 2e-3 / (50.0 * area) + 1.0 / (40.0 * area)
    assert math.isclose(res["r_1d_k_w"], r_1d_exact, rel_tol=1e-12)


def test_cross_check_against_3d_fvm_thermal_volume() -> None:
    """Independent verification vs 3D FVM coupon on an orthotropic plate."""
    spec = SpreadingPlateSpec(
        plate_x_mm=16.0,
        plate_y_mm=16.0,
        thickness_mm=2.0,
        source_x_mm=4.0,
        source_y_mm=4.0,
        k_xy_w_mk=20.0,
        k_z_w_mk=4.0,
        h_bottom_w_m2k=100.0,
        bottom_isothermal=True,
        power_w=2.0,
        ambient_c=25.0,
        n_terms=80,
    )
    an = solve_thermal_spreading_3d(spec)
    vol = solve_coupon(
        bounds_mm=(0.0, 0.0, 16.0, 16.0),
        layers=(Slab(thickness_mm=2.0, k_xy_w_mk=20.0, k_z_w_mk=4.0),),
        source_mm=shapely.box(6.0, 6.0, 10.0, 10.0),
        power_w=2.0,
        cooling=SurfaceCooling(
            ambient_c=25.0, top_h_w_m2k=0.0, bottom_h_w_m2k=0.0, bottom_isothermal=True
        ),
        refinement=3,
    )
    dt_an = an["t_source_avg_c"] - 25.0
    dt_fvm = float(vol["source_surface_c"]) - 25.0
    rel_err = abs(dt_an - dt_fvm) / dt_an
    assert rel_err < 0.03, f"dt_an={dt_an:.4f} K vs dt_fvm={dt_fvm:.4f} K ({rel_err:.2%})"


def test_eccentricity_conductivity_and_source_size_trends() -> None:
    center = solve_thermal_spreading_3d(
        SpreadingPlateSpec(plate_x_mm=40.0, plate_y_mm=40.0, source_x_mm=6.0, source_y_mm=6.0)
    )
    corner = solve_thermal_spreading_3d(
        SpreadingPlateSpec(
            plate_x_mm=40.0,
            plate_y_mm=40.0,
            source_x_mm=6.0,
            source_y_mm=6.0,
            source_cx_mm=5.0,
            source_cy_mm=5.0,
        )
    )
    hi_k = solve_thermal_spreading_3d(
        SpreadingPlateSpec(
            plate_x_mm=40.0, plate_y_mm=40.0, source_x_mm=6.0, source_y_mm=6.0, k_xy_w_mk=385.0
        )
    )
    small = solve_thermal_spreading_3d(
        SpreadingPlateSpec(plate_x_mm=40.0, plate_y_mm=40.0, source_x_mm=3.0, source_y_mm=3.0)
    )
    assert corner["r_spreading_avg_k_w"] > center["r_spreading_avg_k_w"]
    assert hi_k["r_spreading_avg_k_w"] < center["r_spreading_avg_k_w"]
    assert small["r_spreading_avg_k_w"] > center["r_spreading_avg_k_w"]

    with pytest.raises(ValueError):
        solve_thermal_spreading_3d(SpreadingPlateSpec(source_x_mm=50.0, plate_x_mm=40.0))


def test_multi_source_reciprocity_single_equivalence_and_spacing() -> None:
    single_ref = solve_thermal_spreading_3d(
        SpreadingPlateSpec(
            plate_x_mm=40.0,
            plate_y_mm=40.0,
            thickness_mm=2.0,
            source_x_mm=6.0,
            source_y_mm=6.0,
            power_w=5.0,
            n_terms=60,
        )
    )
    single_ms = solve_multi_source_spreading_3d(
        40.0,
        40.0,
        2.0,
        [RectangularHeatSource("U1", 20.0, 20.0, 6.0, 6.0, 5.0)],
        n_terms=60,
    )
    assert single_ms["confidence_level"] == "verified"
    assert math.isclose(
        single_ms["sources"][0]["r_self_k_w"], single_ref["r_total_avg_k_w"], rel_tol=1e-12
    )

    near = solve_multi_source_spreading_3d(
        40.0,
        40.0,
        2.0,
        [
            RectangularHeatSource("U1", 16.0, 20.0, 6.0, 6.0, 5.0),
            RectangularHeatSource("U2", 24.0, 20.0, 4.0, 8.0, 3.0),
        ],
        n_terms=60,
    )
    far = solve_multi_source_spreading_3d(
        40.0,
        40.0,
        2.0,
        [
            RectangularHeatSource("U1", 8.0, 20.0, 6.0, 6.0, 5.0),
            RectangularHeatSource("U2", 32.0, 20.0, 4.0, 8.0, 3.0),
        ],
        n_terms=60,
    )
    assert near["matrix_symmetry_err"] < 1e-12
    assert near["sources"][0]["mutual_delta_t_k"] > far["sources"][0]["mutual_delta_t_k"]
    assert near["peak_source_c"] > far["peak_source_c"]

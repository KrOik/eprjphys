"""Tests for 2D quasi-TEM FVM transmission-line cross-section solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d


def test_microstrip_duality_gauss_and_reference() -> None:
    res = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="microstrip",
            width_mm=0.35,
            height_mm=0.2,
            thickness_mm=0.035,
            er=4.2,
            refinement=2,
        )
    )
    assert res["confidence_level"] == "verified"
    assert res["duality_err"] < 1e-12
    assert res["gauss_err"] < 1e-10
    assert abs(res["reference_err_pct"]) < 8.0
    assert 1.0 < res["eps_eff"] < 4.2


def test_stripline_homogeneous_eps_eff_exact() -> None:
    res = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="stripline",
            width_mm=0.2,
            height_mm=0.2,
            height_top_mm=0.2,
            thickness_mm=0.035,
            er=3.8,
            refinement=1,
        )
    )
    assert res["homogeneous_eps_err"] < 1e-9
    assert res["duality_err"] < 1e-12
    assert res["gauss_err"] < 1e-10
    assert abs(res["reference_err_pct"]) < 8.0


def test_diff_microstrip_odd_even_relations() -> None:
    res = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="diff_microstrip",
            width_mm=0.25,
            height_mm=0.2,
            spacing_mm=0.2,
            thickness_mm=0.035,
            er=4.2,
            refinement=1,
        )
    )
    assert res["z_diff_ohm"] == pytest.approx(2.0 * res["z_odd_ohm"], rel=1e-12)
    assert res["z_even_ohm"] > res["z_odd_ohm"]
    assert 0.0 < res["coupling_coeff"] < 1.0
    assert res["duality_err"] < 1e-12
    assert res["gauss_err"] < 1e-10


def test_soldermask_lowers_microstrip_z0() -> None:
    bare = solve_tline_fvm_2d(
        Tline2DSpec(width_mm=0.35, height_mm=0.2, thickness_mm=0.035, er=4.2)
    )
    coated = solve_tline_fvm_2d(
        Tline2DSpec(
            width_mm=0.35,
            height_mm=0.2,
            thickness_mm=0.035,
            er=4.2,
            soldermask_thickness_mm=0.025,
            er_soldermask=3.8,
        )
    )
    assert coated["z0_ohm"] < bare["z0_ohm"]
    assert coated["eps_eff"] > bare["eps_eff"]


def test_cpwg_lowers_z0_and_approaches_microstrip() -> None:
    ms = solve_tline_fvm_2d(
        Tline2DSpec(topology="microstrip", width_mm=0.35, height_mm=0.2, thickness_mm=0.035, er=4.2)
    )
    cpwg_tight = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="cpwg",
            width_mm=0.35,
            height_mm=0.2,
            spacing_mm=0.15,
            thickness_mm=0.035,
            er=4.2,
        )
    )
    cpwg_wide = solve_tline_fvm_2d(
        Tline2DSpec(
            topology="cpwg",
            width_mm=0.35,
            height_mm=0.2,
            spacing_mm=2.0,
            thickness_mm=0.035,
            er=4.2,
        )
    )
    assert cpwg_tight["duality_err"] < 1e-12
    assert cpwg_tight["gauss_err"] < 1e-10
    assert cpwg_tight["z0_ohm"] < cpwg_wide["z0_ohm"]
    assert cpwg_tight["z0_ohm"] < ms["z0_ohm"]
    assert abs(cpwg_wide["z0_ohm"] - ms["z0_ohm"]) / ms["z0_ohm"] < 0.02


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        solve_tline_fvm_2d(Tline2DSpec(er=0.5))
    with pytest.raises(ValueError):
        solve_tline_fvm_2d(Tline2DSpec(topology="diff_microstrip", spacing_mm=0.0))
    with pytest.raises(ValueError):
        solve_tline_fvm_2d(Tline2DSpec(topology="cpwg", spacing_mm=0.0))

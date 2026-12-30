"""Tests for solder-joint shear fatigue (Engelmaier + Norris-Landzberg)."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.solder_joint_fatigue import (
    SolderFatigueSpec,
    evaluate_solder_joint_fatigue,
)


def test_engelmaier_dnp_standoff_and_zero_mismatch() -> None:
    base = evaluate_solder_joint_fatigue(SolderFatigueSpec(pkg_length_mm=10.0, pkg_width_mm=10.0))
    dbl_pkg = evaluate_solder_joint_fatigue(
        SolderFatigueSpec(pkg_length_mm=20.0, pkg_width_mm=20.0)
    )
    dbl_h = evaluate_solder_joint_fatigue(
        SolderFatigueSpec(pkg_length_mm=10.0, pkg_width_mm=10.0, solder_standoff_mm=0.50)
    )
    assert math.isclose(dbl_pkg["delta_gamma"], 2.0 * base["delta_gamma"], rel_tol=1e-12)
    assert math.isclose(
        dbl_pkg["n50_test_cycles"],
        base["n50_test_cycles"] * (2.0 ** (1.0 / base["fatigue_exponent_c"])),
        rel_tol=1e-12,
    )
    assert math.isclose(dbl_h["delta_gamma"], 0.5 * base["delta_gamma"], rel_tol=1e-12)
    assert base["confidence_level"] == "screen_only"

    zero_cte = evaluate_solder_joint_fatigue(
        SolderFatigueSpec(cte_pcb_ppm_k=12.0, cte_pkg_ppm_k=12.0)
    )
    assert zero_cte["delta_gamma"] == 0.0
    assert zero_cte["n50_test_cycles"] is None
    assert zero_cte["meets_target"] is True


def test_norris_landzberg_identity_and_validation() -> None:
    same = evaluate_solder_joint_fatigue(
        SolderFatigueSpec(
            t_min_c=20.0,
            t_max_c=65.0,
            cycles_per_day=1.0,
            field_t_min_c=20.0,
            field_t_max_c=65.0,
            field_cycles_per_day=1.0,
        )
    )
    assert math.isclose(same["acceleration_factor"], 1.0, rel_tol=1e-12)

    harsh = evaluate_solder_joint_fatigue(SolderFatigueSpec(t_min_c=-40.0, t_max_c=125.0))
    assert harsh["acceleration_factor"] > 1.0

    with pytest.raises(ValueError):
        evaluate_solder_joint_fatigue(SolderFatigueSpec(t_min_c=100.0, t_max_c=80.0))

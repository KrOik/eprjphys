"""Unit tests for multiphysics_core materials, provenance contracts, and convergence."""

from __future__ import annotations

import json
import math

import pytest

from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C
from eprjphys.solvers.multiphysics_core import (
    CU_K_NOMINAL_385,
    FR4_K_XY,
    FR4_K_Z,
    FR4_RHO_CP,
    INTERFACE_MATERIALS,
    ConservationAudit,
    PhysicsProvenance,
    RefinementConvergenceResult,
    copper_conductivity,
    copper_resistivity,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
    evaluate_refinement_series,
    fr4_properties,
    get_interface_material,
    validate_positive_finite,
    validate_temperature_c,
)


def test_copper_temperature_dependent_properties() -> None:
    assert copper_resistivity(20.0) == pytest.approx(CU_RHO_20C, rel=1e-12)
    expected_100 = CU_RHO_20C * (1.0 + CU_ALPHA_20C * 80.0)
    assert copper_resistivity(100.0) == pytest.approx(expected_100, rel=1e-12)
    assert copper_conductivity(20.0) == pytest.approx(1.0 / CU_RHO_20C, rel=1e-12)
    assert copper_conductivity(100.0) == pytest.approx(1.0 / expected_100, rel=1e-12)

    assert copper_thermal_conductivity(20.0) == pytest.approx(401.0, rel=1e-12)
    assert copper_thermal_conductivity(100.0) == pytest.approx(395.56, rel=1e-12)
    assert copper_thermal_conductivity(100.0, nominal_385=True) == pytest.approx(
        CU_K_NOMINAL_385, rel=1e-12
    )

    assert copper_volumetric_heat_capacity(20.0) == pytest.approx(3.45e6, rel=1e-12)
    assert copper_volumetric_heat_capacity(120.0) == pytest.approx(
        3.45e6 * (1.0 + 3.2e-4 * 100.0), rel=1e-12
    )


def test_fr4_and_interface_materials_library() -> None:
    fr4 = fr4_properties()
    assert fr4.k_xy_w_per_mk == pytest.approx(FR4_K_XY)
    assert fr4.k_z_w_per_mk == pytest.approx(FR4_K_Z)
    assert fr4.rho_cp_j_per_m3k == pytest.approx(FR4_RHO_CP)
    d_fr4 = fr4.to_dict()
    json.dumps(d_fr4, allow_nan=False)
    assert d_fr4["k_xy_w_per_mk"] == pytest.approx(0.8)
    assert d_fr4["k_z_w_per_mk"] == pytest.approx(0.3)

    assert {
        "sac305_solder",
        "snagcu_solder",
        "tim_pad_standard",
        "tim_pad_high_k",
        "tim_grease",
        "conductive_via_fill",
        "epoxy_via_plug",
    } <= set(INTERFACE_MATERIALS)

    solder = get_interface_material("SAC305_Solder")
    assert 50.0 <= solder.k_w_per_mk <= 58.0
    assert solder.sigma_s_per_m > 0.0
    tim = get_interface_material("tim_grease")
    assert 1.0 <= tim.k_w_per_mk <= 8.0
    assert tim.sigma_s_per_m == 0.0
    json.dumps(solder.to_dict(), allow_nan=False)


@pytest.mark.parametrize("bad_temp", [-273.15, -300.0, float("nan"), float("inf"), float("-inf")])
def test_material_invalid_temperatures_raise(bad_temp: float) -> None:
    with pytest.raises(ValueError):
        copper_resistivity(bad_temp)
    with pytest.raises(ValueError):
        copper_thermal_conductivity(bad_temp)
    with pytest.raises(ValueError):
        copper_volumetric_heat_capacity(bad_temp)
    with pytest.raises(ValueError):
        validate_temperature_c(bad_temp)


def test_material_domain_and_positive_validation() -> None:
    with pytest.raises(ValueError):
        copper_resistivity(-60.0)
    with pytest.raises(ValueError):
        copper_resistivity(260.0)
    # strict_domain=False allows high fault temperatures while still forbidding <= -273.15 C
    assert copper_resistivity(300.0, strict_domain=False) > copper_resistivity(250.0)
    with pytest.raises(ValueError):
        copper_resistivity(-280.0, strict_domain=False)

    with pytest.raises(ValueError):
        copper_resistivity(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        fr4_properties(k_xy=0.0)
    with pytest.raises(ValueError):
        fr4_properties(k_z=-0.3)
    with pytest.raises(ValueError):
        validate_positive_finite(float("nan"), "x")
    with pytest.raises(ValueError):
        get_interface_material("unknown_tim")


def test_provenance_and_conservation_contracts_serialization() -> None:
    audit = ConservationAudit(
        checked=True,
        passed=True,
        kcl_rel_error=1.2e-11,
        energy_rel_error=3.4e-9,
        max_interior_residual=5.0e-10,
        tolerance=1e-6,
        notes=("Exact global balance",),
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2.5D_FVM_ElectroThermal_PDE",
        material_basis="design_verified",
        validity_bounds=("0 <= T <= 200 C", "laminar natural convection"),
        failure_conditions=("missing stackup dielectric thickness",),
        confidence_level="verified",
        conservation=audit,
    )
    payload = prov.to_dict()
    encoded = json.dumps(payload, allow_nan=False, sort_keys=True)
    decoded = json.loads(encoded)
    assert decoded["model_basis"] == "numerical"
    assert decoded["confidence_level"] == "verified"
    assert decoded["conservation"]["passed"] is True
    assert decoded["conservation"]["kcl_rel_error"] == pytest.approx(1.2e-11)

    with pytest.raises(ValueError):
        ConservationAudit(checked=True, passed=False, kcl_rel_error=-1e-3)
    with pytest.raises(ValueError):
        ConservationAudit(checked=True, passed=False, tolerance=0.0)
    with pytest.raises(ValueError):
        PhysicsProvenance(
            model_basis="guessed",  # type: ignore[arg-type]
            governing_equation="PDE",
            material_basis="nominal_assumed",
            validity_bounds=(),
            failure_conditions=(),
            confidence_level="screen_only",
        )


def test_convergence_equal_ratio_second_and_first_order() -> None:
    # f(h) = f0 + C * h^2
    f0 = 12.345
    c2 = 0.85
    spacings_h2 = [0.4, 0.2, 0.1]
    values_h2 = [f0 + c2 * (h**2) for h in spacings_h2]
    res2 = evaluate_refinement_series(spacings_h2, values_h2)
    assert isinstance(res2, RefinementConvergenceResult)
    assert res2.status == "converged"
    assert res2.converged is True
    assert res2.observed_order == pytest.approx(2.0, abs=1e-6)
    assert res2.extrapolated_value == pytest.approx(f0, abs=1e-9)
    assert res2.safety_factor == pytest.approx(1.25)
    assert res2.gci_abs is not None and res2.gci_abs > 0.0
    assert res2.gci_rel is not None and res2.gci_rel > 0.0
    json.dumps(res2.to_dict(), allow_nan=False)

    # f(h) = f0 + C * h^1
    c1 = -1.75
    spacings_h1 = [0.8, 0.4, 0.2, 0.1]
    values_h1 = [f0 + c1 * h for h in spacings_h1]
    res1 = evaluate_refinement_series(spacings_h1, values_h1)
    assert res1.status == "converged"
    assert res1.levels == 4
    assert res1.observed_order == pytest.approx(1.0, abs=1e-6)
    assert res1.extrapolated_value == pytest.approx(f0, abs=1e-9)


def test_convergence_unequal_refinement_ratios() -> None:
    f0 = 42.5
    c = 2.1
    for p_true in (2.0, 1.5, 1.0):
        spacings = [4.0, 2.0, 1.5]
        values = [f0 + c * (h**p_true) for h in spacings]
        res = evaluate_refinement_series(spacings, values)
        assert res.status == "converged"
        assert res.converged is True
        assert res.refinement_ratio_21 == pytest.approx(2.0)
        assert res.refinement_ratio_32 == pytest.approx(4.0 / 3.0)
        assert res.observed_order == pytest.approx(p_true, abs=1e-6)
        assert res.extrapolated_value == pytest.approx(f0, abs=1e-8)

    # Also test r32 > r21
    spacings_rev = [9.0, 6.0, 2.0]  # r21=1.5, r32=3.0
    values_rev = [f0 - 0.5 * (h**2) for h in spacings_rev]
    res_rev = evaluate_refinement_series(spacings_rev, values_rev)
    assert res_rev.status == "converged"
    assert res_rev.observed_order == pytest.approx(2.0, abs=1e-6)
    assert res_rev.extrapolated_value == pytest.approx(f0, abs=1e-8)


def test_convergence_two_level_and_edge_cases() -> None:
    # 2-level quick indicator
    res_2l = evaluate_refinement_series([0.4, 0.2], [10.4, 10.1], expected_order=2.0)
    assert res_2l.status == "two_level_only"
    assert res_2l.converged is False
    assert res_2l.observed_order is None
    assert res_2l.safety_factor == pytest.approx(3.0)
    assert res_2l.extrapolated_value == pytest.approx(10.0, abs=1e-9)
    assert res_2l.gci_abs == pytest.approx(3.0 * 0.3 / 3.0, abs=1e-9)

    # Exact / zero deltas
    res_exact = evaluate_refinement_series([0.4, 0.2, 0.1], [5.0, 5.0, 5.0])
    assert res_exact.status == "exact_or_saturated"
    assert res_exact.converged is True
    assert res_exact.gci_abs == 0.0
    assert res_exact.gci_rel == 0.0
    assert res_exact.extrapolated_value == pytest.approx(5.0)

    # Finest delta zero while coarse delta nonzero -> non_asymptotic, no extrapolation
    res_flat = evaluate_refinement_series([0.4, 0.2, 0.1], [5.4, 5.0, 5.0])
    assert res_flat.status == "non_asymptotic"
    assert res_flat.converged is False
    assert res_flat.extrapolated_value is None
    assert res_flat.gci_abs is None

    # Near-zero |f3| protection via abs_floor
    spacings = [0.4, 0.2, 0.1]
    values_zero_limit = [0.16, 0.04, 0.01]  # f0 = 0.0, C = 1.0, p = 2
    res_near_zero = evaluate_refinement_series(spacings, values_zero_limit, abs_floor=1e-6)
    assert res_near_zero.status == "converged"
    assert math.isfinite(res_near_zero.gci_rel or float("nan"))

    values_exact_zero_f3 = [1.0, 0.25, 0.0]
    res_f3_zero = evaluate_refinement_series(spacings, values_exact_zero_f3, abs_floor=1e-3)
    assert res_f3_zero.status == "converged"
    assert res_f3_zero.gci_rel == pytest.approx((res_f3_zero.gci_abs or 0.0) / 1e-3)


def test_convergence_non_asymptotic_oscillating_diverging_and_p_nonpositive() -> None:
    # Unequal ratios where ratio_err <= ln(r21)/ln(r32) -> true p <= 0 (must not divide)
    # r21 = 4.0, r32 = 2.0 => ln(r21)/ln(r32) = 2.0; e21 = 0.15, e32 = 0.10 => ratio = 1.5 <= 2.0
    res_nonpos = evaluate_refinement_series([8.0, 2.0, 1.0], [1.0, 1.15, 1.25])
    assert res_nonpos.status == "non_asymptotic"
    assert res_nonpos.converged is False
    assert res_nonpos.observed_order is None
    assert res_nonpos.extrapolated_value is None
    assert res_nonpos.gci_abs is None

    # Oscillating sequence
    res_osc = evaluate_refinement_series([0.4, 0.2, 0.1], [1.0, 1.2, 1.1])
    assert res_osc.status == "oscillating"
    assert res_osc.converged is False
    assert res_osc.extrapolated_value is None

    # Diverging sequence (|e32| >= |e21|)
    res_div = evaluate_refinement_series([0.4, 0.2, 0.1], [1.0, 1.1, 1.3])
    assert res_div.status == "diverging"
    assert res_div.converged is False
    assert res_div.extrapolated_value is None


def test_convergence_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.4], [1.0])
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.4, 0.2], [1.0, 2.0, 3.0])
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.2, 0.4, 0.1], [1.0, 2.0, 3.0])
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.4, 0.0], [1.0, 2.0])
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.4, 0.2], [1.0, float("nan")])
    with pytest.raises(ValueError):
        evaluate_refinement_series([0.4, 0.2], [1.0, 2.0], abs_floor=0.0)

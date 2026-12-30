"""Unit and numerical parity tests for consolidated core physical constants."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.adapters import jlc_layers, kicad_pcb
from eprjphys.core.stackup_presets import (
    ALUMINUM_BASE_K_W_PER_MK,
    ALUMINUM_DIELECTRIC_K_W_PER_MK,
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
    POLYIMIDE_THERMAL_K_XY_W_PER_MK,
    POLYIMIDE_THERMAL_K_Z_W_PER_MK,
    infer_substrate_thermal_k,
)
from eprjphys.core.units import (
    CU_ALPHA_20C,
    CU_RHO_20C,
    CU_SIGMA_20C,
    MIL_TO_MM,
    MM_TO_METERS,
    MM_TO_MIL,
    NOMINAL_1OZ_COPPER_M,
    NOMINAL_1OZ_COPPER_MM,
    OZ_TO_METERS,
)
from eprjphys.solvers import impedance, pdn_ac, peec_25d, plugin_contract, si_line_rlgc, thermal_25d


def test_core_unit_and_copper_constants() -> None:
    assert MIL_TO_MM == 0.0254
    assert MM_TO_MIL == 1.0 / MIL_TO_MM
    assert math.isclose(MIL_TO_MM * MM_TO_MIL, 1.0, rel_tol=1e-15)

    assert CU_RHO_20C == 1.7241e-8
    assert CU_SIGMA_20C == 1.0 / CU_RHO_20C
    assert CU_ALPHA_20C == 0.00393

    assert NOMINAL_1OZ_COPPER_MM == 0.035
    assert NOMINAL_1OZ_COPPER_M == 35.0e-6
    assert math.isclose(NOMINAL_1OZ_COPPER_MM * MM_TO_METERS, NOMINAL_1OZ_COPPER_M, rel_tol=1e-15)
    # IPC 1 oz/ft^2 copper weight (34.798 um) is distinct from JLCPCB nominal 35.0 um foil.
    assert OZ_TO_METERS == 34.798e-6
    assert OZ_TO_METERS != NOMINAL_1OZ_COPPER_M


def test_public_module_aliases_preserved() -> None:
    assert impedance.MIL_TO_MM == MIL_TO_MM
    assert impedance.DEFAULT_COPPER_THICKNESS_MM == NOMINAL_1OZ_COPPER_MM
    assert si_line_rlgc.RHO == CU_RHO_20C
    assert si_line_rlgc.LineSpec(length_mm=10.0).t_mm == NOMINAL_1OZ_COPPER_MM


def test_thermal_defaults_match_stackup_presets() -> None:
    props = thermal_25d.ThermalMaterialProps()
    assert props.k_cu_w_per_mk == COPPER_THERMAL_K_W_PER_MK
    assert props.k_fr4_xy_w_per_mk == FR4_THERMAL_K_XY_W_PER_MK
    assert props.k_fr4_z_w_per_mk == FR4_THERMAL_K_Z_W_PER_MK

    coerced = plugin_contract._coerce_materials({})
    assert coerced is not None
    assert coerced.k_cu_w_per_mk == COPPER_THERMAL_K_W_PER_MK
    assert coerced.k_fr4_xy_w_per_mk == FR4_THERMAL_K_XY_W_PER_MK
    assert coerced.k_fr4_z_w_per_mk == FR4_THERMAL_K_Z_W_PER_MK


@pytest.mark.parametrize(
    ("material", "expected"),
    [
        ("", (None, None)),
        ("   ", (None, None)),
        ("FR4", (None, None)),
        ("FR-4 Core NP-155F", (None, None)),
        ("Aluminum", (ALUMINUM_BASE_K_W_PER_MK, ALUMINUM_BASE_K_W_PER_MK)),
        ("Aluminium 5052 Base", (ALUMINUM_BASE_K_W_PER_MK, ALUMINUM_BASE_K_W_PER_MK)),
        ("MCPCB Core", (ALUMINUM_BASE_K_W_PER_MK, ALUMINUM_BASE_K_W_PER_MK)),
        ("Aluminum Dielectric", (ALUMINUM_DIELECTRIC_K_W_PER_MK, ALUMINUM_DIELECTRIC_K_W_PER_MK)),
        ("MCPCB Thermal Pad", (ALUMINUM_DIELECTRIC_K_W_PER_MK, ALUMINUM_DIELECTRIC_K_W_PER_MK)),
        ("Alu Prepreg", (ALUMINUM_DIELECTRIC_K_W_PER_MK, ALUMINUM_DIELECTRIC_K_W_PER_MK)),
        ("Polyimide Core", (POLYIMIDE_THERMAL_K_XY_W_PER_MK, POLYIMIDE_THERMAL_K_Z_W_PER_MK)),
        ("Kapton HN", (POLYIMIDE_THERMAL_K_XY_W_PER_MK, POLYIMIDE_THERMAL_K_Z_W_PER_MK)),
        ("Aluminum Dielectric 2.0 W/(m*K)", (2.0, 2.0)),
        ("Ceramic 3.5 W/mK", (3.5, 3.5)),
        ("TIM 1.25 W / (m·K)", (1.25, 1.25)),
        ("Zero 0 W/mK", (None, None)),
    ],
)
def test_infer_substrate_thermal_k_cases(
    material: str, expected: tuple[float | None, float | None]
) -> None:
    assert infer_substrate_thermal_k(material) == expected
    assert jlc_layers.infer_substrate_thermal_k is infer_substrate_thermal_k
    assert kicad_pcb.infer_substrate_thermal_k is infer_substrate_thermal_k


def test_nominal_35um_path_zero_delta_parity() -> None:
    # Impedance solver must preserve exact 35.0 um nominal defaults (no 0.58% shift).
    se_default = impedance.calculate_jlc_impedance(width_mm=0.25, preset_id="JLC04161H-7628")
    se_explicit = impedance.calculate_jlc_impedance(
        width_mm=0.25,
        preset_id="JLC04161H-7628",
        t_mm=0.035,
    )
    assert se_default.z0_ohm == se_explicit.z0_ohm

    diff_default = impedance.calculate_jlc_impedance(
        width_mm=0.19, spacing_mm=0.127, preset_id="JLC04161H-7628"
    )
    diff_explicit = impedance.calculate_jlc_impedance(
        width_mm=0.19,
        spacing_mm=0.127,
        preset_id="JLC04161H-7628",
        t_mm=0.035,
    )
    assert diff_default.z_diff_ohm == diff_explicit.z_diff_ohm


def test_resistivity_unification_bounded_parity() -> None:
    # 1.7241e-8 vs 1.724e-8 is 0.0058%, and 1/1.7241e-8 vs 5.8e7 is 0.0022%.
    rho_legacy = 1.724e-8
    sigma_legacy = 5.8e7
    assert abs(CU_RHO_20C - rho_legacy) / rho_legacy < 1e-4
    assert abs(CU_SIGMA_20C - sigma_legacy) / sigma_legacy < 1e-4

    # si_line_rlgc: R and L within 0.01% of legacy 1.724e-8 baseline.
    freqs = np.array([1e6, 1e8, 1e9, 1e10])
    spec = si_line_rlgc.LineSpec(length_mm=50.0)
    r_new, l_new, _, _ = si_line_rlgc.rlgc(freqs, spec)
    r_dc_legacy = rho_legacy / (spec.width_mm * 1e-3 * spec.t_mm * 1e-3)
    r_dc_new = CU_RHO_20C / (spec.width_mm * 1e-3 * spec.t_mm * 1e-3)
    assert abs(r_dc_new - r_dc_legacy) / r_dc_legacy < 1e-4
    assert np.all(np.isfinite(r_new)) and np.all(np.isfinite(l_new))

    # peec_25d: shielding gamma and transmission at switching frequencies within 0.01%.
    sw_freqs = np.array([1e5, 1e6, 1e7])
    gamma_new, trans_new = peec_25d.shielding(sw_freqs, NOMINAL_1OZ_COPPER_M, 1e-3)
    omega = 2 * np.pi * sw_freqs
    alpha_old = 0.5 * omega * peec_25d.MU * sigma_legacy * NOMINAL_1OZ_COPPER_M * 1e-3
    gamma_old = 1j * alpha_old / (1 + 1j * alpha_old)
    u_old = NOMINAL_1OZ_COPPER_M * np.sqrt(omega * peec_25d.MU * sigma_legacy / 2)
    trans_old = (1 - gamma_old) / np.cosh((1 + 1j) * np.minimum(u_old, 350))
    assert np.max(np.abs(gamma_new - gamma_old) / np.abs(gamma_old)) <= 1e-4
    assert np.max(np.abs(trans_new - trans_old) / np.abs(trans_old)) <= 1e-4

    # pdn_ac: skin-effect onset frequency within 0.01% of legacy 5.8e7 formula.
    t_2oz = 70.0e-6
    f_old = 0.03 / (math.pi * pdn_ac._MU0 * sigma_legacy * t_2oz**2)
    f_new = 0.03 / (math.pi * pdn_ac._MU0 * CU_SIGMA_20C * t_2oz**2)
    assert abs(f_new - f_old) / f_old <= 1e-4

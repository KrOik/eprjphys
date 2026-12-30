"""Thermo-mechanical PCB stackup warpage (CLPT), PTH via Z-CTE, and solder-joint fatigue.

Provides:
- ``solve_stackup_warpage_clpt``: Exact Classical Laminated Plate Theory (CLPT) 6x6 ABD
  thermo-elastic bending/stretching solver for multilayer PCB stackups (analytical, linear elastic).
- ``estimate_via_barrel_cte_fatigue``: Piecewise below/above-Tg Z-axis laminate expansion and
  Coffin-Manson copper-barrel fatigue cycle screening (empirical, screen_only).
- ``estimate_solder_joint_fatigue``: DNP/standoff shear strain range and Engelmaier solder-joint
  thermal-cycling fatigue screening (empirical, screen_only).
- ``board_thermal_mechanical_screening``: Board-level wrapper reading real stackup, outline,
  vias, components, and pads with explicit nominal material assumptions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)

# Nominal isotropic thermo-mechanical defaults (clearly surfaced as assumed inputs).
DEFAULT_CU_E_GPA = 117.0
DEFAULT_CU_NU = 0.34
DEFAULT_CU_CTE_PPM_K = 17.0

DEFAULT_FR4_E_GPA = 22.0
DEFAULT_FR4_NU = 0.14
DEFAULT_FR4_CTE_XY_PPM_K = 15.0
DEFAULT_FR4_CTE_Z_BELOW_TG_PPM_K = 55.0
DEFAULT_FR4_CTE_Z_ABOVE_TG_PPM_K = 280.0
DEFAULT_FR4_TG_C = 140.0

DEFAULT_RESIN_FILL_E_GPA = 3.5
DEFAULT_RESIN_FILL_CTE_PPM_K = 55.0

IPC_A600_BOW_LIMIT_PCT = 0.75


@dataclass(frozen=True, slots=True)
class LaminateLayer:
    """Single isotropic laminate or copper layer for CLPT thermo-elastic analysis."""

    name: str
    thickness_mm: float
    e_gpa: float
    nu: float
    cte_ppm_per_k: float
    coverage: float = 1.0
    kind: str = "dielectric"
    cte_z_below_tg_ppm_per_k: float | None = None
    cte_z_above_tg_ppm_per_k: float | None = None
    tg_c: float = DEFAULT_FR4_TG_C

    def __post_init__(self) -> None:
        validate_positive_finite(self.thickness_mm, f"{self.name}.thickness_mm")
        validate_positive_finite(self.e_gpa, f"{self.name}.e_gpa")
        if not (math.isfinite(self.nu) and -0.99 < self.nu < 0.5):
            raise ValueError(f"{self.name}.nu must be finite and in (-0.99, 0.5)")
        if not math.isfinite(self.cte_ppm_per_k):
            raise ValueError(f"{self.name}.cte_ppm_per_k must be finite")
        if not (math.isfinite(self.coverage) and 0.0 < self.coverage <= 1.0):
            raise ValueError(f"{self.name}.coverage must be finite and in (0, 1]")


def _isotropic_q_matrix(e_pa: float, nu: float) -> np.ndarray:
    """Reduced plane-stress stiffness matrix Q (Pa) for an isotropic lamina."""
    denom = 1.0 - nu * nu
    coeff = e_pa / denom
    return np.array(
        [
            [coeff, coeff * nu, 0.0],
            [coeff * nu, coeff, 0.0],
            [0.0, 0.0, 0.5 * coeff * (1.0 - nu)],
        ],
        dtype=float,
    )


def _effective_layer_properties(layer: LaminateLayer) -> tuple[float, float, float]:
    """Return effective (E_pa, nu, alpha_per_k) accounting for copper coverage."""
    cov = float(layer.coverage)
    if cov >= 1.0 - 1.0e-12 or layer.kind != "copper":
        return layer.e_gpa * 1.0e9, float(layer.nu), layer.cte_ppm_per_k * 1.0e-6

    # Voigt rule-of-mixtures homogenization with resin fill for patterned copper layers.
    e_cu = layer.e_gpa * 1.0e9
    e_fill = DEFAULT_RESIN_FILL_E_GPA * 1.0e9
    e_eff = cov * e_cu + (1.0 - cov) * e_fill
    nu_eff = cov * float(layer.nu) + (1.0 - cov) * DEFAULT_FR4_NU
    alpha_cu = layer.cte_ppm_per_k * 1.0e-6
    alpha_fill = DEFAULT_RESIN_FILL_CTE_PPM_K * 1.0e-6
    alpha_eff = (cov * e_cu * alpha_cu + (1.0 - cov) * e_fill * alpha_fill) / e_eff
    return e_eff, nu_eff, alpha_eff


def solve_stackup_warpage_clpt(
    layers: Sequence[LaminateLayer],
    *,
    delta_t_k: float,
    span_x_mm: float = 100.0,
    span_y_mm: float = 100.0,
    ref_temp_c: float = 25.0,
    bow_limit_pct: float = IPC_A600_BOW_LIMIT_PCT,
) -> dict[str, Any]:
    """Solve exact 6x6 CLPT thermo-elastic warpage for a multilayer PCB stackup.

    Layers are ordered from bottom (-z) to top (+z). Returns the symmetric ABD matrix,
    mid-plane strains, curvatures (1/m), chord bow/twist over ``(span_x_mm, span_y_mm)``,
    IPC-A-600 bow-percentage check, per-layer elastic stresses, and exact equilibrium audit.
    """
    if not layers:
        raise ValueError("layers must be non-empty")
    if not math.isfinite(delta_t_k):
        raise ValueError("delta_t_k must be finite")
    if not math.isfinite(ref_temp_c):
        raise ValueError("ref_temp_c must be finite")
    span_x_val = validate_positive_finite(span_x_mm, "span_x_mm")
    span_y_val = validate_positive_finite(span_y_mm, "span_y_mm")
    bow_limit = validate_positive_finite(bow_limit_pct, "bow_limit_pct")

    thicknesses_m = [float(lay.thickness_mm) * 1.0e-3 for lay in layers]
    total_h_m = sum(thicknesses_m)
    z_cursor = -0.5 * total_h_m

    a_mat = np.zeros((3, 3), dtype=float)
    b_mat = np.zeros((3, 3), dtype=float)
    d_mat = np.zeros((3, 3), dtype=float)
    n_therm = np.zeros(3, dtype=float)
    m_therm = np.zeros(3, dtype=float)

    layer_cache: list[tuple[LaminateLayer, float, float, np.ndarray, float]] = []
    for lay, t_m in zip(layers, thicknesses_m, strict=True):
        z0 = z_cursor
        z1 = z_cursor + t_m
        z_cursor = z1
        e_eff, nu_eff, alpha_eff = _effective_layer_properties(lay)
        q_mat = _isotropic_q_matrix(e_eff, nu_eff)

        dz1 = z1 - z0
        dz2 = 0.5 * (z1 * z1 - z0 * z0)
        dz3 = (z1 * z1 * z1 - z0 * z0 * z0) / 3.0

        a_mat += q_mat * dz1
        b_mat += q_mat * dz2
        d_mat += q_mat * dz3

        eps_free = np.array([alpha_eff * delta_t_k, alpha_eff * delta_t_k, 0.0], dtype=float)
        q_eps_t = q_mat @ eps_free
        n_therm += q_eps_t * dz1
        m_therm += q_eps_t * dz2
        layer_cache.append((lay, z0, z1, q_mat, alpha_eff))

    abd = np.block([[a_mat, b_mat], [b_mat, d_mat]])
    rhs = np.concatenate([n_therm, m_therm])
    sol = np.linalg.solve(abd, rhs)
    eps0 = sol[:3]
    kappa = sol[3:]

    # Equilibrium residual check (exactness of linear CLPT solve).
    res_vec = abd @ sol - rhs
    rhs_scale = max(float(np.linalg.norm(rhs)), 1.0)
    equilibrium_rel_residual = float(np.linalg.norm(res_vec) / rhs_scale)

    # Integrated stress resultant check: sum(N_k) == 0 and sum(M_k) == 0.
    n_net = np.zeros(3, dtype=float)
    m_net = np.zeros(3, dtype=float)
    layer_stresses: list[dict[str, Any]] = []
    max_vm_mpa = 0.0
    max_stress_layer = layers[0].name

    for lay, z0, z1, q_mat, alpha_eff in layer_cache:
        eps_free = np.array([alpha_eff * delta_t_k, alpha_eff * delta_t_k, 0.0], dtype=float)
        dz1 = z1 - z0
        dz2 = 0.5 * (z1 * z1 - z0 * z0)
        dz3 = (z1 * z1 * z1 - z0 * z0 * z0) / 3.0

        n_net += q_mat @ (eps0 - eps_free) * dz1 + q_mat @ kappa * dz2
        m_net += q_mat @ (eps0 - eps_free) * dz2 + q_mat @ kappa * dz3

        sig_bot = q_mat @ (eps0 + z0 * kappa - eps_free)
        sig_mid = q_mat @ (eps0 + 0.5 * (z0 + z1) * kappa - eps_free)
        sig_top = q_mat @ (eps0 + z1 * kappa - eps_free)

        vm_candidates = []
        for s in (sig_bot, sig_mid, sig_top):
            sx, sy, txy = float(s[0]), float(s[1]), float(s[2])
            vm = math.sqrt(max(sx * sx - sx * sy + sy * sy + 3.0 * txy * txy, 0.0))
            vm_candidates.append(vm)
        layer_vm_mpa = max(vm_candidates) * 1.0e-6
        if layer_vm_mpa > max_vm_mpa:
            max_vm_mpa = layer_vm_mpa
            max_stress_layer = lay.name

        layer_stresses.append(
            {
                "name": lay.name,
                "kind": lay.kind,
                "z_bottom_mm": round(z0 * 1.0e3, 6),
                "z_top_mm": round(z1 * 1.0e3, 6),
                "sigma_mid_mpa": {
                    "xx": round(float(sig_mid[0]) * 1.0e-6, 4),
                    "yy": round(float(sig_mid[1]) * 1.0e-6, 4),
                    "xy": round(float(sig_mid[2]) * 1.0e-6, 4),
                },
                "max_von_mises_mpa": round(layer_vm_mpa, 4),
            }
        )

    n_scale = max(float(np.linalg.norm(n_therm)), 1.0)
    m_scale = max(float(np.linalg.norm(m_therm)), 1.0)
    force_balance_rel = float(np.linalg.norm(n_net) / n_scale)
    moment_balance_rel = float(np.linalg.norm(m_net) / m_scale)
    max_eq_rel = max(equilibrium_rel_residual, force_balance_rel, moment_balance_rel)

    # Chord bow (sag) along rectangular spans: w_sag = |kappa| * L^2 / 8.
    lx_m = span_x_val * 1.0e-3
    ly_m = span_y_val * 1.0e-3
    kx = float(kappa[0])
    ky = float(kappa[1])
    kxy = float(kappa[2])

    bow_x_mm = abs(kx) * (lx_m * lx_m / 8.0) * 1.0e3
    bow_y_mm = abs(ky) * (ly_m * ly_m / 8.0) * 1.0e3
    twist_corner_mm = abs(kxy) * (0.25 * lx_m * ly_m) * 1.0e3
    bow_x_pct = (bow_x_mm / span_x_val) * 100.0
    bow_y_pct = (bow_y_mm / span_y_val) * 100.0
    max_bow_pct = max(bow_x_pct, bow_y_pct)
    max_bow_mm = max(bow_x_mm, bow_y_mm)
    within_ipc_limit = max_bow_pct <= bow_limit
    small_deflection_valid = max_bow_mm <= 0.5 * (total_h_m * 1.0e3)

    audit = ConservationAudit(
        checked=True,
        passed=max_eq_rel < 1.0e-9,
        max_interior_residual=max_eq_rel,
        tolerance=1.0e-9,
        notes=(
            f"ABD equilibrium rel residual={equilibrium_rel_residual:.3e}",
            f"net force rel={force_balance_rel:.3e}, net moment rel={moment_balance_rel:.3e}",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "CLPT 6x6 [A B; B D][eps0; kappa] = [N^T; M^T] with isotropic plane-stress Q"
        ),
        material_basis=(
            "Isotropic linear elastic laminas (Voigt rule-of-mixtures for partial copper coverage)"
        ),
        validity_bounds=(
            "Small deflection (bow <= 0.5 * total board thickness)",
            "Uniform through-thickness temperature change delta_t_k",
            "Linear elastic material response without viscoelastic relaxation",
        ),
        failure_conditions=(
            "Large-deflection geometric nonlinearity (bow > 0.5 * h)",
            "Temperature crossing resin Tg where modulus softens sharply",
            "Localized hot-spot thermal gradients violating uniform delta_t_k",
        ),
        confidence_level="verified",
        conservation=audit,
    )

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "passed": bool(within_ipc_limit and audit.passed),
        "total_thickness_mm": round(total_h_m * 1.0e3, 6),
        "ref_temp_c": float(ref_temp_c),
        "target_temp_c": float(ref_temp_c + delta_t_k),
        "delta_t_k": float(delta_t_k),
        "span_x_mm": float(span_x_val),
        "span_y_mm": float(span_y_val),
        "midplane_strain": {
            "exx": float(eps0[0]),
            "eyy": float(eps0[1]),
            "gxy": float(eps0[2]),
        },
        "curvatures_per_m": {
            "kx": kx,
            "ky": ky,
            "kxy": kxy,
        },
        "bow_x_mm": bow_x_mm,
        "bow_y_mm": bow_y_mm,
        "twist_corner_mm": twist_corner_mm,
        "max_bow_mm": max_bow_mm,
        "bow_x_pct": bow_x_pct,
        "bow_y_pct": bow_y_pct,
        "max_bow_pct": max_bow_pct,
        "ipc_bow_limit_pct": float(bow_limit),
        "within_ipc_limit": bool(within_ipc_limit),
        "small_deflection_valid": bool(small_deflection_valid),
        "max_von_mises_mpa": max_vm_mpa,
        "max_stress_layer": max_stress_layer,
        "equilibrium_rel_residual": equilibrium_rel_residual,
        "force_balance_rel_error": force_balance_rel,
        "moment_balance_rel_error": moment_balance_rel,
        "abd_matrix": abd.tolist(),
        "layer_stresses": layer_stresses,
        "provenance": provenance.to_dict(),
    }


def _piecewise_z_expansion(
    t_low_c: float,
    t_high_c: float,
    tg_c: float,
    cte_below_ppm_k: float,
    cte_above_ppm_k: float,
) -> tuple[float, float, bool]:
    """Return (signed thermal strain, effective CTE ppm/K, straddles_tg)."""
    if abs(t_high_c - t_low_c) < 1.0e-12:
        return 0.0, cte_below_ppm_k, False
    lo = min(t_low_c, t_high_c)
    hi = max(t_low_c, t_high_c)
    sign = 1.0 if t_high_c >= t_low_c else -1.0
    dt_below = max(0.0, min(hi, tg_c) - lo)
    dt_above = max(0.0, hi - max(lo, tg_c))
    eps_mag = (dt_below * cte_below_ppm_k + dt_above * cte_above_ppm_k) * 1.0e-6
    eff_cte_ppm_k = (eps_mag / (hi - lo)) * 1.0e6
    straddles_tg = lo < tg_c < hi
    return sign * eps_mag, eff_cte_ppm_k, straddles_tg


def estimate_via_barrel_cte_fatigue(
    *,
    board_thickness_mm: float,
    drill_mm: float,
    plating_mm: float = 0.025,
    delta_t_k: float,
    t_low_c: float = 25.0,
    t_high_c: float | None = None,
    tg_c: float = DEFAULT_FR4_TG_C,
    cte_z_below_tg_ppm_per_k: float = DEFAULT_FR4_CTE_Z_BELOW_TG_PPM_K,
    cte_z_above_tg_ppm_per_k: float = DEFAULT_FR4_CTE_Z_ABOVE_TG_PPM_K,
    cte_cu_ppm_per_k: float = DEFAULT_CU_CTE_PPM_K,
    e_cu_gpa: float = DEFAULT_CU_E_GPA,
    e_fr4_z_gpa: float = 3.5,
    cu_fatigue_ductility: float = 0.30,
    target_cycles: int = 1000,
) -> dict[str, Any]:
    """Screen PTH via copper-barrel Z-CTE axial strain and Coffin-Manson fatigue life.

    Uses piecewise below/above-Tg resin Z-expansion, 1D barrel-dielectric axial mismatch
    strain with an aspect-ratio/plating-ratio concentration factor, and an empirical
    Coffin-Manson life relation for electroplated copper. Strictly ``screen_only``.
    """
    h_mm = validate_positive_finite(board_thickness_mm, "board_thickness_mm")
    d_mm = validate_positive_finite(drill_mm, "drill_mm")
    p_mm = validate_positive_finite(plating_mm, "plating_mm")
    if 2.0 * p_mm >= d_mm:
        raise ValueError("2 * plating_mm must be smaller than drill_mm")
    if not math.isfinite(delta_t_k):
        raise ValueError("delta_t_k must be finite")
    if not math.isfinite(t_low_c) or not math.isfinite(tg_c):
        raise ValueError("t_low_c and tg_c must be finite")
    validate_positive_finite(e_cu_gpa, "e_cu_gpa")
    validate_positive_finite(e_fr4_z_gpa, "e_fr4_z_gpa")
    validate_positive_finite(cu_fatigue_ductility, "cu_fatigue_ductility")
    if target_cycles <= 0:
        raise ValueError("target_cycles must be positive")

    t_hi = float(t_low_c + delta_t_k) if t_high_c is None else float(t_high_c)
    if not math.isfinite(t_hi):
        raise ValueError("t_high_c must be finite")
    eff_dt_k = t_hi - float(t_low_c)

    eps_fr4_z, eff_cte_z_ppm_k, straddles_tg = _piecewise_z_expansion(
        float(t_low_c), t_hi, float(tg_c), cte_z_below_tg_ppm_per_k, cte_z_above_tg_ppm_per_k
    )
    eps_cu_z = float(cte_cu_ppm_per_k) * 1.0e-6 * eff_dt_k
    eps_mismatch = abs(eps_fr4_z - eps_cu_z)

    # 1D copper barrel vs local dielectric column stiffness sharing (nominal radius = 1.5*d).
    r_out = 0.5 * d_mm
    r_in = r_out - p_mm
    a_cu = math.pi * (r_out * r_out - r_in * r_in)
    r_eff_diel = 1.5 * d_mm
    a_diel = math.pi * (r_eff_diel * r_eff_diel - r_out * r_out)
    k_cu = e_cu_gpa * a_cu
    k_diel = e_fr4_z_gpa * a_diel
    load_transfer_ratio = k_diel / max(k_cu + k_diel, 1.0e-12)
    nominal_axial_strain = eps_mismatch * load_transfer_ratio

    # Empirical stress concentration for high aspect-ratio barrels.
    aspect_ratio = h_mm / d_mm
    conc_factor = max(1.0, (aspect_ratio / 6.0) ** 0.35)
    peak_effective_strain = nominal_axial_strain * conc_factor
    copper_axial_stress_mpa = peak_effective_strain * (e_cu_gpa * 1.0e3)

    # Universal-slopes-style Coffin-Manson screening estimate for electroplated Cu:
    # delta_eps_t = 3.5*(Su/E)*Nf^-0.12 + D_f^0.6 * Nf^-0.6 (here simplified single-term
    # ductility screen: eps_range = 0.5 * D_f * Nf^-0.5 -> Nf = (0.5*D_f / eps)^2).
    if peak_effective_strain <= 1.0e-12:
        n50_cycles: float | None = None
        within_target = True
    else:
        plastic_proxy = max(peak_effective_strain, 1.0e-9)
        n50_cycles = float((cu_fatigue_ductility / (2.0 * plastic_proxy)) ** 2.0)
        within_target = n50_cycles >= float(target_cycles)

    provenance = PhysicsProvenance(
        model_basis="empirical",
        governing_equation=(
            "Piecewise below/above-Tg Z-CTE mismatch + 1D barrel stiffness sharing + "
            "Coffin-Manson life screening"
        ),
        material_basis=(
            "Nominal FR-4 Z-CTE (below/above Tg) and electroplated copper modulus/ductility"
        ),
        validity_bounds=(
            "Early thermal-cycling screening only; ignores pad-ring delamination and voiding",
            "Assumes uniform plating thickness and defect-free barrel wall",
        ),
        failure_conditions=(
            "Reflow-induced knee cracks or plating voids",
            "Substantial resin-rich zones deviating from uniform Z-CTE",
        ),
        confidence_level="screen_only",
    )

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "passed": bool(within_target),
        "board_thickness_mm": h_mm,
        "drill_mm": d_mm,
        "plating_mm": p_mm,
        "aspect_ratio": aspect_ratio,
        "t_low_c": float(t_low_c),
        "t_high_c": t_hi,
        "delta_t_k": eff_dt_k,
        "tg_c": float(tg_c),
        "straddles_tg": bool(straddles_tg),
        "effective_cte_z_ppm_per_k": eff_cte_z_ppm_k,
        "fr4_z_strain": eps_fr4_z,
        "cu_z_strain": eps_cu_z,
        "load_transfer_ratio": load_transfer_ratio,
        "nominal_axial_strain": nominal_axial_strain,
        "concentration_factor": conc_factor,
        "peak_effective_strain": peak_effective_strain,
        "copper_axial_stress_mpa": copper_axial_stress_mpa,
        "n50_cycles": n50_cycles,
        "target_cycles": int(target_cycles),
        "within_target_cycles": bool(within_target),
        "provenance": provenance.to_dict(),
    }


def estimate_solder_joint_fatigue(
    *,
    dnp_mm: float,
    standoff_mm: float = 0.35,
    delta_t_k: float,
    cte_pkg_ppm_per_k: float = 6.5,
    cte_pcb_ppm_per_k: float = DEFAULT_FR4_CTE_XY_PPM_K,
    cyclic_freq_per_hour: float = 1.0,
    t_mean_c: float | None = None,
    fatigue_ductility_2epsf: float = 0.65,
    c_exp: float | None = None,
    target_cycles: int = 1000,
) -> dict[str, Any]:
    """Screen BGA/QFN solder-joint thermal-cycling fatigue via Engelmaier (IPC-SM-785).

    Computes shear strain range ``gamma = |cte_pcb - cte_pkg| * dnp * |delta_t| / standoff``
    and median cycles to failure ``N50 = 0.5 * (gamma / (2*eps_f)) ** (1/c)``.
    Strictly ``screen_only``.
    """
    dnp_val = float(dnp_mm)
    if not (math.isfinite(dnp_val) and dnp_val >= 0.0):
        raise ValueError("dnp_mm must be finite and >= 0")
    h_solder = validate_positive_finite(standoff_mm, "standoff_mm")
    if not math.isfinite(delta_t_k):
        raise ValueError("delta_t_k must be finite")
    if not (math.isfinite(cte_pkg_ppm_per_k) and math.isfinite(cte_pcb_ppm_per_k)):
        raise ValueError("CTE values must be finite")
    f_cyc = validate_positive_finite(cyclic_freq_per_hour, "cyclic_freq_per_hour")
    eps_2f = validate_positive_finite(fatigue_ductility_2epsf, "fatigue_ductility_2epsf")
    if target_cycles <= 0:
        raise ValueError("target_cycles must be positive")

    mean_temp = float(25.0 + 0.5 * abs(delta_t_k)) if t_mean_c is None else float(t_mean_c)
    if not math.isfinite(mean_temp):
        raise ValueError("t_mean_c must be finite")

    delta_cte_ppm_k = abs(float(cte_pcb_ppm_per_k) - float(cte_pkg_ppm_per_k))
    gamma = delta_cte_ppm_k * 1.0e-6 * dnp_val * abs(delta_t_k) / h_solder

    if c_exp is None:
        c_val = -0.442 - 6.0e-4 * mean_temp + 1.74e-2 * math.log(1.0 + f_cyc)
        c_val = max(-0.70, min(-0.20, c_val))
    else:
        c_val = float(c_exp)
        if not (math.isfinite(c_val) and c_val < 0.0):
            raise ValueError("c_exp must be finite and strictly negative")

    if gamma <= 1.0e-12:
        n50_cycles: float | None = None
        within_target = True
    else:
        ratio = gamma / eps_2f
        n50_cycles = float(0.5 * (ratio ** (1.0 / c_val)))
        within_target = n50_cycles >= float(target_cycles)

    provenance = PhysicsProvenance(
        model_basis="empirical",
        governing_equation=(
            "Engelmaier IPC-SM-785: gamma = |dCTE|*DNP*|dT|/h; N50 = 0.5*(gamma/(2*eps_f))^(1/c)"
        ),
        material_basis=(
            "Nominal SnAgCu/SnPb empirical fatigue ductility coefficient (screen_only)"
        ),
        validity_bounds=(
            "First-order shear-strain screening for leadless QFN/BGA perimeter/corner joints",
            "Assumes uniform component-to-PCB temperature swing and rigid package/board",
        ),
        failure_conditions=(
            "Creep-dominated long dwell times at extreme temperatures",
            "Intermetallic brittleness, voiding, or drop/vibration loading",
        ),
        confidence_level="screen_only",
    )

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "passed": bool(within_target),
        "dnp_mm": dnp_val,
        "standoff_mm": h_solder,
        "delta_t_k": float(delta_t_k),
        "delta_cte_ppm_per_k": delta_cte_ppm_k,
        "shear_strain_range": gamma,
        "t_mean_c": mean_temp,
        "cyclic_freq_per_hour": f_cyc,
        "engelmaier_c_exp": c_val,
        "n50_cycles": n50_cycles,
        "target_cycles": int(target_cycles),
        "within_target_cycles": bool(within_target),
        "provenance": provenance.to_dict(),
    }


def _board_spans_mm(board: Any) -> tuple[float, float]:
    """Infer PCB outer X/Y spans in mm from outline polygon or component/pad bounds."""
    xs: list[float] = []
    ys: list[float] = []
    outline = getattr(board, "outline", None)
    if outline is not None:
        pts = getattr(outline, "exterior_mm", None)
        if pts is None:
            pts = outline
        try:
            for item in pts:
                if isinstance(item, (tuple, list)) and len(item) >= 2 and isinstance(
                    item[0], (int, float)
                ):
                    xs.append(float(item[0]))
                    ys.append(float(item[1]))
                elif hasattr(item, "x_mm") and hasattr(item, "y_mm"):
                    xs.append(float(item.x_mm))
                    ys.append(float(item.y_mm))
        except TypeError:
            pass
    if len(xs) < 2:
        for pad in getattr(board, "pads", ()) or ():
            xs.append(float(pad.x_mm))
            ys.append(float(pad.y_mm))
    if len(xs) < 2:
        return 100.0, 100.0
    span_x = max(max(xs) - min(xs), 1.0)
    span_y = max(max(ys) - min(ys), 1.0)
    return span_x, span_y


def board_thermal_mechanical_screening(
    board: Any,
    *,
    delta_t_k: float = 75.0,
    ref_temp_c: float = 25.0,
    tg_c: float = DEFAULT_FR4_TG_C,
    cte_pkg_ppm_per_k: float = 6.5,
    standoff_mm: float = 0.35,
    target_cycles: int = 1000,
    bow_limit_pct: float = IPC_A600_BOW_LIMIT_PCT,
) -> dict[str, Any]:
    """Run board-level CLPT warpage, worst-via Z-CTE, and worst-component solder screening."""
    stackup = getattr(board, "stackup", ()) or ()
    if not stackup:
        raise ValueError("Board stackup is empty")

    # Board stackup is ordered top-to-bottom; CLPT expects bottom (-z) to top (+z).
    clpt_layers: list[LaminateLayer] = []
    for lay in reversed(stackup):
        t_mm = max(float(getattr(lay, "thickness_m", 0.0)) * 1.0e3, 1.0e-4)
        kind = str(getattr(lay, "kind", "dielectric")).lower()
        cov = float(getattr(lay, "coverage", 1.0) or 1.0)
        cov = max(0.05, min(1.0, cov))
        if kind == "copper":
            clpt_layers.append(
                LaminateLayer(
                    name=str(getattr(lay, "name", "cu")),
                    thickness_mm=t_mm,
                    e_gpa=DEFAULT_CU_E_GPA,
                    nu=DEFAULT_CU_NU,
                    cte_ppm_per_k=DEFAULT_CU_CTE_PPM_K,
                    coverage=cov,
                    kind="copper",
                    tg_c=tg_c,
                )
            )
        else:
            clpt_layers.append(
                LaminateLayer(
                    name=str(getattr(lay, "name", "diel")),
                    thickness_mm=t_mm,
                    e_gpa=DEFAULT_FR4_E_GPA,
                    nu=DEFAULT_FR4_NU,
                    cte_ppm_per_k=DEFAULT_FR4_CTE_XY_PPM_K,
                    coverage=1.0,
                    kind="dielectric",
                    cte_z_below_tg_ppm_per_k=DEFAULT_FR4_CTE_Z_BELOW_TG_PPM_K,
                    cte_z_above_tg_ppm_per_k=DEFAULT_FR4_CTE_Z_ABOVE_TG_PPM_K,
                    tg_c=tg_c,
                )
            )

    span_x_mm, span_y_mm = _board_spans_mm(board)
    warpage = solve_stackup_warpage_clpt(
        clpt_layers,
        delta_t_k=delta_t_k,
        span_x_mm=span_x_mm,
        span_y_mm=span_y_mm,
        ref_temp_c=ref_temp_c,
        bow_limit_pct=bow_limit_pct,
    )
    board_thickness_mm = float(warpage["total_thickness_mm"])

    # Worst-case PTH via by aspect ratio.
    vias = getattr(board, "vias", ()) or ()
    worst_via_info: dict[str, Any] | None = None
    worst_via_fatigue: dict[str, Any] | None = None
    if vias:
        candidate = max(
            (v for v in vias if float(getattr(v, "drill_mm", 0.0)) > 0.0),
            key=lambda v: board_thickness_mm / float(v.drill_mm),
            default=None,
        )
        if candidate is not None:
            plating_m = float(getattr(candidate, "plating_m", 0.0) or 25.0e-6)
            plating_mm = max(plating_m * 1.0e3, 0.01)
            drill_mm = float(candidate.drill_mm)
            if 2.0 * plating_mm >= drill_mm:
                plating_mm = 0.25 * drill_mm
            worst_via_fatigue = estimate_via_barrel_cte_fatigue(
                board_thickness_mm=board_thickness_mm,
                drill_mm=drill_mm,
                plating_mm=plating_mm,
                delta_t_k=delta_t_k,
                t_low_c=ref_temp_c,
                tg_c=tg_c,
                target_cycles=target_cycles,
            )
            worst_via_info = {
                "net": str(getattr(candidate, "net", "")),
                "x_mm": float(getattr(candidate, "x_mm", 0.0)),
                "y_mm": float(getattr(candidate, "y_mm", 0.0)),
                "drill_mm": drill_mm,
                "plating_mm": plating_mm,
            }

    # Component DNP calculation from real pad coordinates.
    pads_by_ref: dict[str, list[Any]] = {}
    for pad in getattr(board, "pads", ()) or ():
        ref = str(getattr(pad, "refdes", "")).strip()
        if ref:
            pads_by_ref.setdefault(ref, []).append(pad)

    comp_rows: list[dict[str, Any]] = []
    for comp in getattr(board, "components", ()) or ():
        if bool(getattr(comp, "dnp", False)):
            continue
        ref = str(getattr(comp, "refdes", "")).strip()
        c_pads = pads_by_ref.get(ref, [])
        if len(c_pads) < 2:
            continue
        cx = sum(float(p.x_mm) for p in c_pads) / len(c_pads)
        cy = sum(float(p.y_mm) for p in c_pads) / len(c_pads)
        dnp_mm = max(math.hypot(float(p.x_mm) - cx, float(p.y_mm) - cy) for p in c_pads)
        if dnp_mm < 0.05:
            continue
        solder = estimate_solder_joint_fatigue(
            dnp_mm=dnp_mm,
            standoff_mm=standoff_mm,
            delta_t_k=delta_t_k,
            cte_pkg_ppm_per_k=cte_pkg_ppm_per_k,
            cte_pcb_ppm_per_k=DEFAULT_FR4_CTE_XY_PPM_K,
            target_cycles=target_cycles,
        )
        comp_rows.append(
            {
                "refdes": ref,
                "footprint": str(getattr(comp, "footprint_name", "")),
                "pad_count": len(c_pads),
                "dnp_mm": round(dnp_mm, 4),
                "shear_strain_range": solder["shear_strain_range"],
                "n50_cycles": solder["n50_cycles"],
                "within_target_cycles": solder["within_target_cycles"],
            }
        )

    comp_rows.sort(
        key=lambda r: (
            float("inf") if r["n50_cycles"] is None else float(r["n50_cycles"]),
            -float(r["dnp_mm"]),
        )
    )
    worst_solder_fatigue = None
    if comp_rows:
        worst_solder_fatigue = estimate_solder_joint_fatigue(
            dnp_mm=float(comp_rows[0]["dnp_mm"]),
            standoff_mm=standoff_mm,
            delta_t_k=delta_t_k,
            cte_pkg_ppm_per_k=cte_pkg_ppm_per_k,
            cte_pcb_ppm_per_k=DEFAULT_FR4_CTE_XY_PPM_K,
            target_cycles=target_cycles,
        )
        worst_solder_fatigue["refdes"] = comp_rows[0]["refdes"]

    all_passed = bool(warpage["within_ipc_limit"])
    if worst_via_fatigue is not None:
        all_passed = all_passed and bool(worst_via_fatigue["within_target_cycles"])
    if worst_solder_fatigue is not None:
        all_passed = all_passed and bool(worst_solder_fatigue["within_target_cycles"])

    return {
        "board_name": str(getattr(board, "name", "")),
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "passed": all_passed,
        "warpage": warpage,
        "worst_via": worst_via_info,
        "worst_via_fatigue": worst_via_fatigue,
        "worst_solder_fatigue": worst_solder_fatigue,
        "component_solder_ranking": comp_rows[:10],
        "assumptions": {
            "cu_e_gpa": DEFAULT_CU_E_GPA,
            "cu_cte_ppm_per_k": DEFAULT_CU_CTE_PPM_K,
            "fr4_e_gpa": DEFAULT_FR4_E_GPA,
            "fr4_cte_xy_ppm_per_k": DEFAULT_FR4_CTE_XY_PPM_K,
            "fr4_cte_z_below_tg_ppm_per_k": DEFAULT_FR4_CTE_Z_BELOW_TG_PPM_K,
            "fr4_cte_z_above_tg_ppm_per_k": DEFAULT_FR4_CTE_Z_ABOVE_TG_PPM_K,
            "tg_c": float(tg_c),
            "cte_pkg_ppm_per_k": float(cte_pkg_ppm_per_k),
            "standoff_mm": float(standoff_mm),
            "note": (
                "Nominal FR-4/copper/package CTE and modulus defaults used; "
                "results are screen_only until datasheet material properties are supplied."
            ),
        },
        "provenance": PhysicsProvenance(
            model_basis="empirical",
            governing_equation=(
                "Combined CLPT board warpage (analytical) + Z-CTE via fatigue (empirical) + "
                "Engelmaier solder fatigue (empirical)"
            ),
            material_basis="Board stackup geometry with nominal FR-4/Cu/package elastic defaults",
            validity_bounds=(
                "Board-level thermo-mechanical screening under uniform delta_t_k",
                "Uses pad centroid DNP assuming uniform solder standoff",
            ),
            failure_conditions=(
                "Missing board laminate datasheet properties (Tg, CTE, E)",
                "Non-uniform power dissipation or mechanical fixture constraints",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


__all__ = [
    "IPC_A600_BOW_LIMIT_PCT",
    "LaminateLayer",
    "board_thermal_mechanical_screening",
    "estimate_solder_joint_fatigue",
    "estimate_via_barrel_cte_fatigue",
    "solve_stackup_warpage_clpt",
]

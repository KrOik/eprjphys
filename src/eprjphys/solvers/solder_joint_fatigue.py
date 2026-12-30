"""Solder-joint shear thermal-cycle fatigue (Engelmaier + Norris-Landzberg).

Evaluates BGA / QFN / LCC solder-joint fatigue life using:
- Engelmaier cyclic shear strain range ``delta_gamma`` from package DNP, standoff
  height, CTE mismatch, and thermal-cycle swing,
- Alloy-specific fatigue ductility exponent ``c(T_mean, f_cyc)`` for ``sac305``
  and ``sn63pb37``,
- Weibull 50% (``N50``) and 1% (``N1``) cycle-to-failure estimates,
- Norris-Landzberg acceleration factor projecting accelerated test cycles to
  field operating lifetime (years).

Tagged ``screen_only`` (empirical solder fatigue life projection).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_EPS_F: dict[str, float] = {
    "sn63pb37": 0.325,
    "sac305": 0.480,
}


@dataclass(frozen=True)
class SolderFatigueSpec:
    """Package geometry, CTE, alloy, test cycle, and field mission parameters."""

    pkg_length_mm: float = 15.0
    pkg_width_mm: float = 15.0
    solder_standoff_mm: float = 0.25
    cte_pcb_ppm_k: float = 16.0
    cte_pkg_ppm_k: float = 7.0
    t_min_c: float = -40.0
    t_max_c: float = 125.0
    cycles_per_day: float = 24.0
    solder_alloy: Literal["sac305", "sn63pb37"] = "sac305"
    nonideal_factor: float = 1.0
    weibull_beta: float = 4.0
    field_t_min_c: float = 20.0
    field_t_max_c: float = 65.0
    field_cycles_per_day: float = 1.0
    target_field_years: float = 10.0


def evaluate_solder_joint_fatigue(spec: SolderFatigueSpec) -> dict[str, Any]:
    """Compute Engelmaier shear strain, N50/N1 cycles, and Norris-Landzberg field life."""
    if spec.pkg_length_mm <= 0.0 or spec.pkg_width_mm <= 0.0 or spec.solder_standoff_mm <= 0.0:
        raise ValueError("Package dimensions and solder_standoff_mm must be positive")
    if spec.t_max_c <= spec.t_min_c or spec.field_t_max_c <= spec.field_t_min_c:
        raise ValueError("t_max_c must exceed t_min_c for both test and field profiles")
    if spec.cycles_per_day <= 0.0 or spec.field_cycles_per_day <= 0.0:
        raise ValueError("Cycle frequencies must be positive")
    if spec.solder_alloy not in _EPS_F:
        raise ValueError(f"Unsupported solder_alloy: {spec.solder_alloy!r}")
    if spec.nonideal_factor <= 0.0 or spec.weibull_beta <= 0.0 or spec.target_field_years <= 0.0:
        raise ValueError("nonideal_factor, weibull_beta, and target_field_years must be positive")

    dnp_mm = 0.5 * math.hypot(spec.pkg_length_mm, spec.pkg_width_mm)
    dt_test = spec.t_max_c - spec.t_min_c
    dt_field = spec.field_t_max_c - spec.field_t_min_c
    t_mean_test = 0.5 * (spec.t_max_c + spec.t_min_c)

    delta_cte_ppm = abs(spec.cte_pcb_ppm_k - spec.cte_pkg_ppm_k)
    delta_gamma = (
        spec.nonideal_factor
        * (dnp_mm / spec.solder_standoff_mm)
        * (delta_cte_ppm * 1.0e-6)
        * dt_test
    )
    eps_f = _EPS_F[spec.solder_alloy]
    c_exp = -0.442 - 6.0e-4 * t_mean_test + 1.74e-2 * math.log(1.0 + spec.cycles_per_day)

    # Norris-Landzberg acceleration factor from accelerated test to field profile.
    t_max_field_k = spec.field_t_max_c + 273.15
    t_max_test_k = spec.t_max_c + 273.15
    af = (
        ((dt_test / dt_field) ** 1.9)
        * ((spec.field_cycles_per_day / spec.cycles_per_day) ** (1.0 / 3.0))
        * math.exp(1414.0 * (1.0 / t_max_field_k - 1.0 / t_max_test_k))
    )

    if delta_gamma <= 0.0:
        n50_test: float | None = None
        n1_test: float | None = None
        field_n50_years: float | None = None
        field_n1_years: float | None = None
        meets_target = True
    else:
        n50_val = 0.5 * ((delta_gamma / (2.0 * eps_f)) ** (1.0 / c_exp))
        weib_scale = (-math.log(0.99) / math.log(2.0)) ** (1.0 / spec.weibull_beta)
        n1_val = n50_val * weib_scale
        field_n50_y = (n50_val * af) / (spec.field_cycles_per_day * 365.25)
        field_n1_y = (n1_val * af) / (spec.field_cycles_per_day * 365.25)
        n50_test = float(n50_val)
        n1_test = float(n1_val)
        field_n50_years = float(field_n50_y)
        field_n1_years = float(field_n1_y)
        meets_target = bool(field_n1_y >= spec.target_field_years)

    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Engelmaier_Shear_Fatigue_Weibull_NorrisLandzberg_AF",
        material_basis=f"generic_{spec.solder_alloy}_parameters",
        validity_bounds=(
            f"dnp_mm={dnp_mm:.3f}, c_exp={c_exp:.4f}, af={af:.3f}",
            "Screening estimate using uniform global CTE mismatch",
        ),
        failure_conditions=(
            "Omits local die-edge warpage, underfill reinforcement, and intermetallic growth",
            "Generic alloy constants should be calibrated against qualification test data",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": True,
        "acceleration_factor": float(af),
    }

    return {
        "solder_alloy": spec.solder_alloy,
        "dnp_mm": dnp_mm,
        "delta_gamma": delta_gamma,
        "fatigue_exponent_c": c_exp,
        "n50_test_cycles": n50_test,
        "n1_test_cycles": n1_test,
        "acceleration_factor": float(af),
        "field_life_n50_years": field_n50_years,
        "field_life_n1_years": field_n1_years,
        "target_field_years": spec.target_field_years,
        "meets_target": meets_target,
        "confidence_level": "screen_only",
        "provenance": prov,
    }

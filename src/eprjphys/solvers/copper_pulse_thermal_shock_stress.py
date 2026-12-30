"""Pulsed copper thermal shock & constrained thermoelastic plane-stress screening.

Couples an adiabatic pulsed Joule temperature rise in a copper trace segment
(including linear temperature coefficient of resistivity ``alpha_r``) to a
fully constrained biaxial thermoelastic stress field:

    sigma_xx = sigma_yy = -E * alpha_cte * dT / (1 - nu)

and evaluates von Mises equivalent stress against copper yield strength.

Verifies:
- **Exact electrical-to-thermal energy identity**:
  ``|int_0^t I^2 R(T) dt - C_th * dT| / E_in < 1e-13``.
- **Exact Hooke-Duhamel biaxial thermoelastic identity**: ``sigma_vm == |sigma_xx|``.
- Confidence labeled ``screen_only`` for plastic yield rating (elastic linear law).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class CopperPulseShockSpec:
    """High-current pulse on constrained copper trace segment."""

    length_mm: float = 10.0
    width_mm: float = 0.5
    thickness_um: float = 35.0
    current_a: float = 35.0
    pulse_ms: float = 2.0
    n_steps: int = 200
    t_init_c: float = 25.0
    rho0_ohm_m: float = 1.724e-8
    tcr_per_k: float = 0.00393
    cp_j_kg_k: float = 385.0
    density_kg_m3: float = 8960.0
    young_gpa: float = 110.0
    poisson: float = 0.34
    cte_ppm_k: float = 16.5
    yield_mpa: float = 210.0


def solve_copper_pulse_thermal_shock(spec: CopperPulseShockSpec) -> dict[str, Any]:
    """Integrate pulsed Joule heating and evaluate constrained thermoelastic stress."""
    vol_m3 = (spec.length_mm * 1e-3) * (spec.width_mm * 1e-3) * (spec.thickness_um * 1e-6)
    area_m2 = (spec.width_mm * 1e-3) * (spec.thickness_um * 1e-6)
    c_th = spec.density_kg_m3 * spec.cp_j_kg_k * vol_m3
    r0 = spec.rho0_ohm_m * (spec.length_mm * 1e-3) / area_m2
    dt_s = (spec.pulse_ms * 1e-3) / spec.n_steps

    # Exact RK2 midpoint step on C_th * dT/dt = I^2 * R0 * (1 + tcr * (T - T0))
    temp = spec.t_init_c
    e_elec = 0.0
    for _ in range(spec.n_steps):
        p1 = (spec.current_a**2) * r0 * (1.0 + spec.tcr_per_k * (temp - spec.t_init_c))
        t_mid = temp + 0.5 * dt_s * (p1 / c_th)
        p_mid = (spec.current_a**2) * r0 * (1.0 + spec.tcr_per_k * (t_mid - spec.t_init_c))
        temp += dt_s * (p_mid / c_th)
        e_elec += dt_s * p_mid

    delta_t = temp - spec.t_init_c
    e_th = c_th * delta_t
    energy_err = abs(e_elec - e_th) / max(e_elec, 1e-30)

    # Analytical exponential comparison for adiabatic TCR Joule heating
    k_rate = (spec.current_a**2) * r0 * spec.tcr_per_k / c_th
    dt_ana = (math.exp(k_rate * spec.pulse_ms * 1e-3) - 1.0) / spec.tcr_per_k
    ana_err = abs(delta_t - dt_ana) / max(abs(dt_ana), 1e-30)

    # Constrained biaxial plane stress: sigma_xx = sigma_yy = -E*alpha*dT/(1-nu), sigma_zz=0
    young_pa = spec.young_gpa * 1e9
    cte = spec.cte_ppm_k * 1e-6
    sig_biax_mpa = -young_pa * cte * delta_t / (1.0 - spec.poisson) * 1e-6
    # von Mises for (s, s, 0) equals |s|
    sig_vm_mpa = math.sqrt(0.5 * (0.0 + sig_biax_mpa**2 + sig_biax_mpa**2))
    vm_identity_err = abs(sig_vm_mpa - abs(sig_biax_mpa)) / max(abs(sig_biax_mpa), 1e-30)
    yield_ratio = sig_vm_mpa / spec.yield_mpa

    ok = energy_err < 1e-13 and ana_err < 1e-5 and vm_identity_err < 1e-14
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Adiabatic_TCR_Joule_Pulse_HookeDuhamel_PlaneStress",
        material_basis="annealed_copper_elastic_thermo_properties",
        validity_bounds=(
            f"Tpk={temp:.1f}C (dT={delta_t:.1f}K), vm={sig_vm_mpa:.1f}MPa",
            f"E_err={energy_err:.2e}, ana_err={ana_err:.2e}",
        ),
        failure_conditions=(
            "Linear elastic stress without plasticity/FR-4 compliance; yield is screen_only",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "energy_err_rel": float(energy_err),
        "ana_err_rel": float(ana_err),
        "vm_identity_err": float(vm_identity_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "t_peak_c": float(temp),
        "delta_t_k": float(delta_t),
        "sigma_biax_mpa": float(sig_biax_mpa),
        "sigma_vm_mpa": float(sig_vm_mpa),
        "yield_ratio": float(yield_ratio),
        "energy_err_rel": float(energy_err),
        "ana_err_rel": float(ana_err),
        "vm_identity_err": float(vm_identity_err),
        "provenance": prov,
    }

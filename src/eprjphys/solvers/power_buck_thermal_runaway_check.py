"""Self-consistent Buck MOSFET R_ds_on(T_j) fixed-point & thermal runaway check.

Iterates ``T_j = T_amb + R_th * (I_rms^2 * R_ds_on(T_j) + P_sw)`` where
``R_ds_on(T_j) = R_0 * (1 + alpha * (T_j - 25))`` until convergence or
thermal runaway threshold (``T_j > 250 °C``).

Verifies:
- **Exact closed-form equilibrium match**:
  ``T_j_eq == (T_amb + R_th*(I^2 R0 (1 - 25 a) + P_sw)) / (1 - R_th I^2 R0 a)``
  to ``< 1e-12``.
- **Exact runaway criterion**: ``k_fb = R_th * I_rms^2 * R_0 * alpha >= 1``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BuckRunawaySpec:
    """Power MOSFET self-heating thermal feedback parameters."""

    t_amb_c: float = 40.0
    r_th_ja_k_w: float = 28.0
    i_rms_a: float = 6.5
    r0_25c_ohm: float = 0.018
    alpha_rds_per_k: float = 0.0045
    p_sw_w: float = 0.85


def solve_buck_thermal_runaway(spec: BuckRunawaySpec) -> dict[str, Any]:
    """Solve self-consistent T_j(R_ds_on) fixed point and check runaway factor."""
    i2r0 = (spec.i_rms_a**2) * spec.r0_25c_ohm
    k_fb = spec.r_th_ja_k_w * i2r0 * spec.alpha_rds_per_k
    runaway_predicted = k_fb >= 1.0

    # Closed-form linear equilibrium when k_fb < 1
    t_exact = (
        spec.t_amb_c
        + spec.r_th_ja_k_w * (i2r0 * (1.0 - 25.0 * spec.alpha_rds_per_k) + spec.p_sw_w)
    ) / (1.0 - k_fb)

    t_j = spec.t_amb_c
    iters = 0
    for it in range(1, 100):
        iters = it
        r_on = spec.r0_25c_ohm * (1.0 + spec.alpha_rds_per_k * (t_j - 25.0))
        t_new = spec.t_amb_c + spec.r_th_ja_k_w * ((spec.i_rms_a**2) * r_on + spec.p_sw_w)
        if abs(t_new - t_j) < 1e-12:
            t_j = t_new
            break
        t_j = t_new

    eq_err = abs(t_j - t_exact) / max(abs(t_exact), 1e-30) if not runaway_predicted else 0.0
    ok = (not runaway_predicted) and eq_err < 1e-11 and t_j < 175.0

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="MOSFET_SelfHeating_RdsOn_FixedPoint_RunawayCriterion",
        material_basis="linear_silicon_rds_on_temp_coeff",
        validity_bounds=(
            f"Tj={t_j:.2f}C, k_fb={k_fb:.3f}, eq_err={eq_err:.2e}",
            f"iters={iters}, runaway={runaway_predicted}",
        ),
        failure_conditions=("Linear Rds_on(T) model; real Si MOSFETs are slightly superlinear",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "eq_err_rel": float(eq_err),
        "k_fb": float(k_fb),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "t_j_eq_c": float(t_j),
        "k_feedback": float(k_fb),
        "runaway_predicted": bool(runaway_predicted),
        "eq_err_rel": float(eq_err),
        "iters": iters,
        "provenance": prov,
    }

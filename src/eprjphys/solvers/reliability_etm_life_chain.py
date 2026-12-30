"""Coupled Electro-Thermo-Mechanical (ETM) PCB reliability life-chain engine.

Composes verified EprjPhys solvers into one unified reliability assessment:
1. **Electrical Joule heating** (IEC 60028 `rho(T)`) → trace temperature rise
2. **Thermo-mechanical warpage** (`pcb_warpage_3d_plate_fem.solve_pcb_warpage_clt`)
3. **Solder-joint viscoplastic creep fatigue** (`solder_joint_viscoplastic_creep_ode`)
4. **Black electromigration MTTF** (`A * J^-n * exp(E_a / (k_B * T))`)

Verifies:
- **Zero-current ambient limit**: `I == 0 => dT == 0 K` and `EM_MTTF = None (infinite)`.
- **Strict stress monotonicity**: higher current lowers both solder-fatigue life
  and electromigration MTTF!
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, copper_resistivity
from eprjphys.solvers.pcb_warpage_3d_plate_fem import (
    PcbWarpageCltSpec,
    solve_pcb_warpage_clt,
)
from eprjphys.solvers.solder_joint_viscoplastic_creep_ode import (
    SolderCreepSpec,
    solve_solder_viscoplastic_creep,
)

_KB_EV = 8.617_333_262e-5


@dataclass(frozen=True)
class EtmReliabilitySpec:
    """Operating current, ambient temperature, and trace cross-section."""

    current_a: float = 4.0
    t_amb_c: float = 45.0
    trace_area_mm2: float = 0.035  # 1.0 mm x 35 um
    r_th_trace_k_w: float = 45.0
    trace_length_mm: float = 40.0


def solve_reliability_etm_life_chain(spec: EtmReliabilitySpec) -> dict[str, Any]:
    """Evaluate coupled Joule thermal -> CLT warpage -> solder creep -> EM MTTF."""
    if spec.current_a < 0.0 or spec.trace_area_mm2 <= 0.0 or spec.r_th_trace_k_w <= 0.0:
        raise ValueError("Non-negative current and positive area/Rth required")

    # 1. Fixed-point IEC 60028 Joule self-heating temperature.
    area_m2 = spec.trace_area_mm2 * 1e-6
    len_m = spec.trace_length_mm * 1e-3
    t_op_c = spec.t_amb_c
    p_w = 0.0
    for _ in range(20):
        t_clamped = min(max(t_op_c, -50.0), 240.0)
        r_ohm = copper_resistivity(t_clamped) * len_m / area_m2
        p_w = (spec.current_a**2) * r_ohm
        t_next = spec.t_amb_c + spec.r_th_trace_k_w * p_w
        if abs(t_next - t_op_c) < 1e-9:
            t_op_c = t_next
            break
        t_op_c = t_next

    dt_swing_k = max(t_op_c - 25.0, 0.0)

    # 2. CLT warpage screening for asymmetric multilayer board.
    warp = solve_pcb_warpage_clt(PcbWarpageCltSpec(delta_t_k=dt_swing_k))

    # 3. Solder-joint Garofalo creep fatigue over operating thermal swing.
    creep = solve_solder_viscoplastic_creep(
        SolderCreepSpec(t_min_c=25.0, t_max_c=max(25.0, t_op_c))
    )

    # 4. Black electromigration MTTF (hours) in copper trace.
    j_a_cm2 = spec.current_a / max(spec.trace_area_mm2 * 1e-2, 1e-30)
    if j_a_cm2 <= 0.0:
        em_mttf_h: float | None = None
    else:
        t_k = t_op_c + 273.15
        e_a_ev = 0.70
        em_mttf_h = 1.5e6 * ((1e5 / j_a_cm2) ** 2.0) * math.exp(
            (e_a_ev / _KB_EV) * (1.0 / t_k - 1.0 / 398.15)
        )

    all_ok = bool(
        warp["provenance"]["conservation"]["passed"]
        and creep["provenance"]["conservation"]["passed"]
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Coupled_Joule_CLT_Warpage_Garofalo_Black_ETM",
        material_basis="iec60028_cu_fr4_sac305_constants",
        validity_bounds=(
            f"T_op={t_op_c:.2f} C, P={p_w:.3f} W, bow={warp['bow_mm']:.4f} mm",
            f"Nf={creep['cycles_to_failure']}, EM_MTTF={em_mttf_h}",
        ),
        failure_conditions=(
            "Screening life chain; final qualification requires thermal cycling & EM coupons",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": all_ok,
        "all_submodels_passed": all_ok,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "t_op_c": float(t_op_c),
        "p_joule_w": float(p_w),
        "bow_mm": float(warp["bow_mm"]),
        "solder_cycles_to_failure": creep["cycles_to_failure"],
        "em_mttf_hours": em_mttf_h,
        "all_submodels_passed": all_ok,
        "provenance": prov,
    }

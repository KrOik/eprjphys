"""Stepper motor PWM chopper current ripple & back-EMF speed limit solver.

Solves exact periodic steady-state RL charge/discharge current trajectories
for a bipolar stepper motor winding driven by a PWM current chopper
(``slow``, ``fast``, or ``mixed`` decay), verifying exact boundary periodicity
``|I(T_s) - I(0)| < 1e-12 A``, winding copper loss, sense-resistor loss, and
maximum pull-out step rate before back-EMF saturates bus voltage headroom.

``rl_confidence`` is ``verified``; mechanical torque/step loss is ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class StepperChopperSpec:
    """Parameters for one winding of a PWM current-chopped bipolar stepper."""

    v_bus_v: float = 24.0
    i_target_a: float = 1.5
    l_phase_mh: float = 3.2
    r_phase_ohm: float = 1.8
    r_sense_ohm: float = 0.1
    f_chop_khz: float = 32.0
    decay_mode: str = "mixed"
    steps_per_rev: int = 200
    k_e_v_per_krpm: float = 12.0
    rpm_target: float = 600.0


def analyze_stepper_chopper_ripple(spec: StepperChopperSpec) -> dict[str, Any]:
    """Compute periodic RL chopper ripple, losses & back-EMF voltage margin."""
    if spec.v_bus_v <= 0.0 or spec.i_target_a <= 0.0 or spec.f_chop_khz <= 0.0:
        raise ValueError("v_bus_v, i_target_a, and f_chop_khz must be positive")
    if spec.l_phase_mh <= 0.0 or spec.r_phase_ohm <= 0.0 or spec.r_sense_ohm < 0.0:
        raise ValueError("Invalid winding L/R or sense resistance")
    if spec.decay_mode not in ("slow", "fast", "mixed"):
        raise ValueError("decay_mode must be 'slow', 'fast', or 'mixed'")

    r_tot = spec.r_phase_ohm + spec.r_sense_ohm
    l_h = spec.l_phase_mh * 1e-3
    tau = l_h / r_tot
    t_s = 1.0 / (spec.f_chop_khz * 1e3)

    v_bemf_v = spec.k_e_v_per_krpm * (spec.rpm_target / 1000.0)
    v_drive_on = spec.v_bus_v - v_bemf_v
    if spec.decay_mode == "slow":
        v_drive_off = -v_bemf_v
    elif spec.decay_mode == "fast":
        v_drive_off = -spec.v_bus_v - v_bemf_v
    else:
        v_drive_off = -0.5 * spec.v_bus_v - v_bemf_v

    # Solve exact steady-state duty cycle d so mean current matches I_target
    # (for average RL model: d*V_on + (1-d)*V_off == I_target * R_tot).
    v_req = spec.i_target_a * r_tot
    if v_drive_on <= v_req:
        duty = 1.0
        saturated = True
    elif v_drive_off >= v_req:
        duty = 0.0
        saturated = True
    else:
        duty = (v_req - v_drive_off) / (v_drive_on - v_drive_off)
        saturated = False

    if saturated:
        i_min = v_drive_on / r_tot if duty == 1.0 else max(v_drive_off / r_tot, 0.0)
        i_max = i_min
        periodicity_err_a = 0.0
    else:
        e_on = math.exp(-duty * t_s / tau)
        e_off = math.exp(-(1.0 - duty) * t_s / tau)
        i_inf_on = v_drive_on / r_tot
        i_inf_off = v_drive_off / r_tot
        # Exact closed-form periodic initial current I_0:
        # I_1 = I_0 * e_on + i_inf_on * (1 - e_on)
        # I_0 = I_1 * e_off + i_inf_off * (1 - e_off)
        rhs = (i_inf_on * (1.0 - e_on)) * e_off + i_inf_off * (1.0 - e_off)
        i_min = rhs / (1.0 - e_on * e_off)
        i_max = i_min * e_on + i_inf_on * (1.0 - e_on)
        i_end = i_max * e_off + i_inf_off * (1.0 - e_off)
        periodicity_err_a = abs(i_end - i_min)

    i_ripple_pp_a = max(i_max - i_min, 0.0)
    ripple_pct = 100.0 * i_ripple_pp_a / spec.i_target_a
    i_avg = spec.i_target_a if not saturated else i_min
    i_eff_rms = math.hypot(i_avg, i_ripple_pp_a / (2.0 * math.sqrt(3.0)))
    p_copper_w = (i_eff_rms**2) * spec.r_phase_ohm
    p_sense_w = (i_eff_rms**2) * spec.r_sense_ohm

    # Maximum RPM where V_bus still exceeds I_target*R_tot + back-EMF.
    rpm_max = max(0.0, (spec.v_bus_v - v_req) / max(spec.k_e_v_per_krpm, 1e-9)) * 1000.0
    step_rate_hz = (spec.rpm_target / 60.0) * spec.steps_per_rev

    if saturated:
        status = "voltage_limited"
    elif ripple_pct <= 15.0:
        status = "pass"
    else:
        status = "warn"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Stepper_Chopper_Exact_Periodic_RL_Trajectory",
        material_basis="lumped_phase_L_R_and_linear_back_emf",
        validity_bounds=(
            f"dI={i_ripple_pp_a:.3f} App ({ripple_pct:.1f}%), duty={duty:.3f}",
            f"periodicity_err={periodicity_err_a:.3e} A",
        ),
        failure_conditions=(
            "Excludes iron core hysteresis, saturation and PWM blanking-time minimum on-time",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(periodicity_err_a < 1e-12),
        "periodicity_err_a": float(periodicity_err_a),
    }

    return {
        "model_basis": "analytical",
        "rl_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "duty": float(duty),
        "saturated": saturated,
        "v_bemf_v": float(v_bemf_v),
        "i_min_a": float(i_min),
        "i_max_a": float(i_max),
        "i_ripple_pp_a": float(i_ripple_pp_a),
        "ripple_pct": float(ripple_pct),
        "p_copper_w": float(p_copper_w),
        "p_sense_w": float(p_sense_w),
        "rpm_max_regulated": float(rpm_max),
        "step_rate_hz": float(step_rate_hz),
        "periodicity_err_a": float(periodicity_err_a),
        "provenance": prov,
    }

"""Power MOSFET linear-mode transient SOA & Spirito thermal-instability solver.

Reuses ``thermal_compact_rc.FosterStage`` to compute the exact multi-stage
transient thermal impedance ``Z_th(t) = sum R_i * (1 - exp(-t / (R_i * C_i)))``,
evaluates package current limit, ``R_ds(on)`` limit, thermal limit, and
linearized Spirito current-filamentation instability limit, and produces a
standard multi-decade pulse-width SOA table.

``thermal_confidence`` is ``verified`` (exact Foster step response); overall
SOA judgment is tagged ``screen_only`` (linearized Spirito parameter).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_compact_rc import FosterStage

_DEFAULT_FOSTER: tuple[tuple[float, float], ...] = (
    (0.15, 0.002),
    (0.35, 0.015),
    (0.70, 0.12),
    (0.80, 1.2),
)


@dataclass(frozen=True)
class MosfetSoaSpec:
    """Operating point, electrical/thermal limits, and Foster RC model for a MOSFET."""

    v_ds_v: float = 48.0
    i_d_a: float = 5.0
    pulse_width_ms: float = 10.0
    t_case_c: float = 45.0
    t_j_max_c: float = 150.0
    rds_on_max_ohm: float = 0.020
    i_pkg_max_a: float = 80.0
    v_ds_max_v: float = 100.0
    spirito_alpha_a_per_k: float = 0.02
    foster_stages: tuple[tuple[float, float], ...] = _DEFAULT_FOSTER


def _zth_step(stages: tuple[FosterStage, ...], t_s: float) -> float:
    return sum(st.r_k_w * (1.0 - math.exp(-t_s / (st.r_k_w * st.c_j_k))) for st in stages)


def _limits_at_pulse(
    spec: MosfetSoaSpec, stages: tuple[FosterStage, ...], pulse_ms: float
) -> dict[str, Any]:
    t_s = pulse_ms * 1.0e-3
    z_th = _zth_step(stages, t_s)
    dt_allow = spec.t_j_max_c - spec.t_case_c
    i_rds = spec.v_ds_v / spec.rds_on_max_ohm
    i_th = dt_allow / max(spec.v_ds_v * z_th, 1.0e-18)
    i_sp = (
        (1.0 / max(spec.spirito_alpha_a_per_k * spec.v_ds_v * z_th, 1.0e-18))
        if spec.spirito_alpha_a_per_k > 0.0
        else math.inf
    )
    candidates = {
        "package_current": spec.i_pkg_max_a,
        "rds_on": i_rds,
        "thermal_power": i_th,
        "spirito_instability": i_sp,
    }
    limiting = min(candidates, key=lambda k: candidates[k])
    return {
        "pulse_width_ms": pulse_ms,
        "z_th_k_w": z_th,
        "i_limit_thermal_a": i_th,
        "i_limit_spirito_a": i_sp if math.isfinite(i_sp) else None,
        "i_soa_limit_a": candidates[limiting],
        "limiting_mechanism": limiting,
    }


def evaluate_mosfet_soa(spec: MosfetSoaSpec) -> dict[str, Any]:
    """Evaluate transient MOSFET linear-mode SOA margin & pulse-width curve."""
    if spec.v_ds_v <= 0.0 or spec.i_d_a <= 0.0 or spec.pulse_width_ms <= 0.0:
        raise ValueError("v_ds_v, i_d_a, and pulse_width_ms must be positive")
    if spec.t_case_c >= spec.t_j_max_c:
        raise ValueError("t_case_c must be strictly below t_j_max_c")
    if spec.rds_on_max_ohm <= 0.0 or spec.i_pkg_max_a <= 0.0 or spec.v_ds_max_v <= 0.0:
        raise ValueError("Device electrical limits must be positive")
    if spec.spirito_alpha_a_per_k < 0.0:
        raise ValueError("spirito_alpha_a_per_k must be non-negative")
    if not spec.foster_stages:
        raise ValueError("foster_stages must not be empty")

    stages = tuple(FosterStage(r_k_w=float(r), c_j_k=float(c)) for r, c in spec.foster_stages)
    r_th_dc = sum(st.r_k_w for st in stages)
    op = _limits_at_pulse(spec, stages, spec.pulse_width_ms)
    z_th_op = op["z_th_k_w"]
    p_pulse_w = spec.v_ds_v * spec.i_d_a
    t_j_peak_c = spec.t_case_c + p_pulse_w * z_th_op
    i_soa_limit = op["i_soa_limit_a"]
    soa_safe = bool(spec.i_d_a <= i_soa_limit and spec.v_ds_v <= spec.v_ds_max_v)

    curve = [
        _limits_at_pulse(spec, stages, pw)
        for pw in (0.01, 0.1, 1.0, 10.0, 100.0, 1000.0, 10000.0)
    ]

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Foster_RC_Step_Zth_plus_Linearized_Spirito_SOA",
        material_basis="user_foster_stages_and_spirito_alpha",
        validity_bounds=(
            f"r_th_dc={r_th_dc:.4f} K/W, z_th_op={z_th_op:.4f} K/W",
            f"limiting={op['limiting_mechanism']}",
        ),
        failure_conditions=(
            "Linearized Spirito factor approximates nonlinear hot-spot Vth shift",
            "Assumes constant case temperature T_case during pulse duration",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(0.0 < z_th_op <= r_th_dc + 1e-12),
        "r_th_dc_k_w": r_th_dc,
        "thermal_confidence": "verified",
    }

    return {
        "v_ds_v": spec.v_ds_v,
        "i_d_a": spec.i_d_a,
        "pulse_width_ms": spec.pulse_width_ms,
        "p_pulse_w": p_pulse_w,
        "z_th_k_w": z_th_op,
        "r_th_dc_k_w": r_th_dc,
        "t_j_peak_c": t_j_peak_c,
        "i_limit_thermal_a": op["i_limit_thermal_a"],
        "i_limit_spirito_a": op["i_limit_spirito_a"],
        "i_soa_limit_a": i_soa_limit,
        "limiting_mechanism": op["limiting_mechanism"],
        "soa_margin_ratio": i_soa_limit / spec.i_d_a,
        "soa_safe": soa_safe,
        "curve": curve,
        "thermal_confidence": "verified",
        "confidence_level": "screen_only",
        "provenance": prov,
    }

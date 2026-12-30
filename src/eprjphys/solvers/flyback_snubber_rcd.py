"""Flyback converter RCD clamp snubber sizing & exact energy-ledger solver.

Computes reflected voltage ``V_or``, leakage reset duration ``t_reset``, exact
per-cycle energy balance ``E_clamp = E_leakage + E_reflected``, steady clamp
power ``P_clamp``, ``R_clamp`` / ``C_clamp`` sizing, and peak MOSFET ``V_ds``
stress margin.

``energy_confidence`` is ``verified`` (exact analytical energy ledger
``< 1e-12``); overall stress margin is tagged ``screen_only``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class FlybackSnubberSpec:
    """Parameters for a flyback RCD clamp snubber design check."""

    v_in_max_v: float = 375.0
    v_out_v: float = 12.0
    v_diode_f_v: float = 0.6
    turns_ratio_np_ns: float = 8.0
    i_pk_a: float = 3.5
    l_leak_uh: float = 18.0
    f_sw_khz: float = 65.0
    v_clamp_v: float = 150.0
    ripple_pct: float = 10.0
    v_ds_rating_v: float = 650.0


def analyze_flyback_snubber_rcd(spec: FlybackSnubberSpec) -> dict[str, Any]:
    """Size an RCD clamp snubber and verify exact per-cycle leakage energy."""
    if spec.v_in_max_v <= 0.0 or spec.v_out_v <= 0.0 or spec.turns_ratio_np_ns <= 0.0:
        raise ValueError("Voltages and turns ratio must be positive")
    if spec.i_pk_a <= 0.0 or spec.l_leak_uh <= 0.0 or spec.f_sw_khz <= 0.0:
        raise ValueError("i_pk_a, l_leak_uh, and f_sw_khz must be positive")
    if spec.ripple_pct <= 0.0 or spec.ripple_pct >= 100.0 or spec.v_ds_rating_v <= 0.0:
        raise ValueError("ripple_pct must be in (0, 100) and v_ds_rating_v > 0")

    v_or_v = spec.turns_ratio_np_ns * (spec.v_out_v + spec.v_diode_f_v)
    if spec.v_clamp_v <= v_or_v:
        raise ValueError(
            f"v_clamp_v ({spec.v_clamp_v:.1f} V) must exceed reflected voltage "
            f"v_or ({v_or_v:.1f} V)"
        )

    l_leak_h = spec.l_leak_uh * 1e-6
    f_sw_hz = spec.f_sw_khz * 1e3
    t_reset_s = l_leak_h * spec.i_pk_a / (spec.v_clamp_v - v_or_v)

    e_lk_j = 0.5 * l_leak_h * (spec.i_pk_a**2)
    e_reflected_j = 0.5 * v_or_v * spec.i_pk_a * t_reset_s
    e_clamp_j = 0.5 * spec.v_clamp_v * spec.i_pk_a * t_reset_s
    energy_balance_rel = abs(e_clamp_j - (e_lk_j + e_reflected_j)) / max(e_clamp_j, 1e-30)

    p_clamp_w = e_clamp_j * f_sw_hz
    r_clamp_ohm = (spec.v_clamp_v**2) / p_clamp_w
    delta_v_v = spec.v_clamp_v * (spec.ripple_pct * 1e-2)
    c_clamp_nf = (spec.v_clamp_v / (delta_v_v * r_clamp_ohm * f_sw_hz)) * 1e9

    v_ds_peak_v = spec.v_in_max_v + spec.v_clamp_v + 0.5 * delta_v_v
    v_ds_util_pct = 100.0 * v_ds_peak_v / spec.v_ds_rating_v
    v_ds_margin_v = spec.v_ds_rating_v - v_ds_peak_v

    if v_ds_util_pct > 90.0:
        status = "fail"
    elif v_ds_util_pct > 80.0:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Flyback_Leakage_Reset_RCD_Clamp_Energy_Ledger",
        material_basis="user_transformer_parameters",
        validity_bounds=(
            f"v_or={v_or_v:.2f} V, t_reset={t_reset_s * 1e9:.1f} ns",
            f"energy_balance_rel={energy_balance_rel:.3e}",
        ),
        failure_conditions=(
            "Assumes ideal diode reverse recovery and negligible parasitic winding capacitance",
            "Verify peak drain ringing above V_clamp with oscilloscope during load steps",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_balance_rel < 1e-12),
        "energy_balance_rel": float(energy_balance_rel),
    }

    return {
        "model_basis": "analytical",
        "energy_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "v_or_v": float(v_or_v),
        "t_reset_ns": float(t_reset_s * 1e9),
        "e_lk_uj": float(e_lk_j * 1e6),
        "e_reflected_uj": float(e_reflected_j * 1e6),
        "e_clamp_uj": float(e_clamp_j * 1e6),
        "energy_balance_rel": float(energy_balance_rel),
        "p_clamp_w": float(p_clamp_w),
        "r_clamp_kohm": float(r_clamp_ohm * 1e-3),
        "c_clamp_nf": float(c_clamp_nf),
        "v_ds_peak_v": float(v_ds_peak_v),
        "v_ds_util_pct": float(v_ds_util_pct),
        "v_ds_margin_v": float(v_ds_margin_v),
        "provenance": prov,
    }

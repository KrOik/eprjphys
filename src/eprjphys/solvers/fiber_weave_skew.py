"""PCB fiber-weave skew & glass-style differential mode-conversion solver.

Combines published FR-4 glass-style weave contrast presets (standard open weaves
``106``, ``1080``, ``2116``, ``3313``, ``7628`` and spread-glass ``1067``, ``1086``)
with routing-angle crossing averaging and calls
``diff_mode_conversion.solve_diff_mode_conversion`` to quantify worst-case
differential-to-common-mode conversion (``S_cd21``) and insertion-loss skew notch.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from eprjphys.solvers.diff_mode_conversion import solve_diff_mode_conversion
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299_792_458.0

FIBER_WEAVE_PRESETS: dict[str, dict[str, Any]] = {
    "106": {"pitch_mm": 0.45, "er_glass": 4.20, "er_resin": 3.45, "spread_glass": False},
    "1080": {"pitch_mm": 0.42, "er_glass": 4.25, "er_resin": 3.60, "spread_glass": False},
    "2116": {"pitch_mm": 0.42, "er_glass": 4.35, "er_resin": 3.90, "spread_glass": False},
    "3313": {"pitch_mm": 0.42, "er_glass": 4.35, "er_resin": 4.05, "spread_glass": False},
    "7628": {"pitch_mm": 0.58, "er_glass": 4.55, "er_resin": 4.25, "spread_glass": False},
    "1067": {"pitch_mm": 0.36, "er_glass": 4.05, "er_resin": 3.90, "spread_glass": True},
    "1086": {"pitch_mm": 0.36, "er_glass": 4.10, "er_resin": 3.92, "spread_glass": True},
}


def evaluate_fiber_weave_skew(
    *,
    glass_style: str = "1080",
    length_mm: float = 150.0,
    pair_pitch_mm: float = 0.35,
    routing_angle_deg: float = 0.0,
    data_rate_gbps: float = 10.0,
    max_skew_ui: float = 0.10,
    z_diff_ohm: float = 100.0,
    z_comm_ohm: float = 25.0,
) -> dict[str, Any]:
    """Evaluate worst-case glass-weave intra-pair skew and mixed-mode S_cd21 penalty."""
    key = str(glass_style or "1080").strip()
    if key not in FIBER_WEAVE_PRESETS:
        raise ValueError(
            f"Unknown glass_style {glass_style!r}; expected one of {sorted(FIBER_WEAVE_PRESETS)}"
        )
    len_mm = validate_positive_finite(length_mm, "length_mm")
    p_pitch = validate_positive_finite(pair_pitch_mm, "pair_pitch_mm")
    dr_gbps = validate_positive_finite(data_rate_gbps, "data_rate_gbps")
    skew_lim_ui = validate_positive_finite(max_skew_ui, "max_skew_ui")
    if not (math.isfinite(routing_angle_deg) and 0.0 <= routing_angle_deg <= 45.0):
        raise ValueError("routing_angle_deg must be in [0, 45]")

    preset = FIBER_WEAVE_PRESETS[key]
    er_hi = float(preset["er_glass"])
    er_lo = float(preset["er_resin"])
    pitch_mm = float(preset["pitch_mm"])
    is_spread = bool(preset["spread_glass"])

    # Geometric contrast: full contrast when pair_pitch aligns near half weave pitch.
    delta_er_full = er_hi - er_lo
    skew_per_m_s = (math.sqrt(er_hi) - math.sqrt(er_lo)) / C0_M_S
    worst_case_skew_ps = skew_per_m_s * (len_mm * 1.0e-3) * 1.0e12
    skew_ps_per_inch = skew_per_m_s * 0.0254 * 1.0e12

    # Routing-angle mitigation: crossing N_cross weave periods averages out Dk contrast.
    angle_rad = math.radians(float(routing_angle_deg))
    n_crossings = (len_mm * math.sin(angle_rad)) / pitch_mm
    mitigation_factor = 1.0 / math.sqrt(1.0 + n_crossings * n_crossings)
    effective_skew_ps = worst_case_skew_ps * mitigation_factor

    ui_ps = 1.0e3 / dr_gbps
    skew_ui_fraction = effective_skew_ps / ui_ps
    passed = bool(skew_ui_fraction <= skew_lim_ui)

    # Evaluate mixed-mode S_cd21 & S_dd21 skew notch up to 2x Nyquist frequency.
    f_nyq_hz = 0.5 * dr_gbps * 1.0e9
    freqs_hz = np.linspace(max(1.0e8, 0.05 * f_nyq_hz), 2.0 * f_nyq_hz, 40)
    mc = solve_diff_mode_conversion(
        freqs_hz,
        z_diff_ohm=z_diff_ohm,
        z_comm_ohm=z_comm_ohm,
        length_mm=len_mm,
        eps_eff_diff=0.5 * (er_hi + er_lo),
        eps_eff_comm=0.5 * (er_hi + er_lo),
        skew_ps=effective_skew_ps,
        f_nyquist_hz=f_nyq_hz,
    )

    if passed:
        rec = "keep_current_stackup"
    elif not is_spread and routing_angle_deg < 10.0:
        rec = "switch_to_spread_glass_or_rotate_10deg"
    elif not is_spread:
        rec = "switch_to_spread_glass_1067_or_1086"
    else:
        rec = "increase_routing_angle_or_shorten_pair"

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "FR4_Glass_Weave_Delta_Dk_Skew_with_Mixed_Mode_Scd21_Conversion"
        ),
        material_basis="published_glass_style_preset",
        validity_bounds=(
            f"glass_style={key}, spread_glass={is_spread}, pair_pitch_mm={p_pitch}",
            f"routing_angle_deg={routing_angle_deg}, n_crossings={n_crossings:.2f}",
            f"max_passivity_sv={mc['max_passivity_sv']:.12f}",
        ),
        failure_conditions=(
            "Actual resin content and ply stackup vary by laminate supplier",
            "Assumes worst-case bundle alignment at 0 deg routing angle",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "passed": passed,
        "glass_style": key,
        "spread_glass": is_spread,
        "length_mm": len_mm,
        "routing_angle_deg": float(routing_angle_deg),
        "data_rate_gbps": dr_gbps,
        "ui_ps": float(ui_ps),
        "delta_er": float(delta_er_full),
        "weave_pitch_mm": pitch_mm,
        "n_weave_crossings": float(n_crossings),
        "mitigation_factor": float(mitigation_factor),
        "skew_ps_per_inch": float(skew_ps_per_inch),
        "worst_case_skew_ps": float(worst_case_skew_ps),
        "effective_skew_ps": float(effective_skew_ps),
        "skew_ui_fraction": float(skew_ui_fraction),
        "max_skew_ui": float(skew_lim_ui),
        "max_s_cd21_db": float(mc["max_s_cd21_db"]),
        "min_s_dd21_db": float(min(mc["s_dd21_db"])),
        "recommendation": rec,
        "provenance": provenance,
    }


__all__ = ["FIBER_WEAVE_PRESETS", "evaluate_fiber_weave_skew"]

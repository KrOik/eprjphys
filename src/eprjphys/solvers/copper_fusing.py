"""PCB copper adiabatic fusing (Onderdonk I^2*t) and IPC-2152 current-derating solver.

Provides:
- Exact Onderdonk adiabatic copper fusing current/time and constant I^2*t withstand.
- Baseline IPC-2221 / IPC-2152 power-law steady-state ampacity and ambient derating curves.
- Board-level fault-current fusing audit reading real ``board.traces`` and ``board.stackup``.
Strictly empirical screening models (``model_basis="empirical"``,
``confidence_level="screen_only"``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

# Exact circular mil area in mm^2: (pi/4) * (0.0254 mm)^2.
MM2_PER_CMIL = (math.pi / 4.0) * (0.0254 * 0.0254)
MM2_PER_MIL2 = 0.0254 * 0.0254
CU_MELT_TEMP_C = 1083.0


def _onderdonk_factor(ambient_c: float, melt_c: float) -> float:
    ta = float(ambient_c)
    tm = float(melt_c)
    if not (math.isfinite(ta) and math.isfinite(tm)) or tm <= ta or ta <= -234.0:
        raise ValueError("Require -234 < ambient_c < melt_c (finite)")
    return math.log10((tm - ta) / (234.0 + ta) + 1.0) / 33.0


def onderdonk_fusing_current_a(
    area_mm2: float,
    duration_s: float,
    *,
    ambient_c: float = 25.0,
    melt_c: float = CU_MELT_TEMP_C,
) -> float:
    """Exact Onderdonk adiabatic copper fusing current (A) for pulse duration ``duration_s``."""
    a_mm2 = validate_positive_finite(area_mm2, "area_mm2")
    t_s = validate_positive_finite(duration_s, "duration_s")
    a_cmil = a_mm2 / MM2_PER_CMIL
    fac = _onderdonk_factor(ambient_c, melt_c)
    return float(a_cmil * math.sqrt(fac / t_s))


def onderdonk_fusing_time_s(
    area_mm2: float,
    current_a: float,
    *,
    ambient_c: float = 25.0,
    melt_c: float = CU_MELT_TEMP_C,
) -> float:
    """Exact inverse Onderdonk adiabatic copper fusing time (s) for fault current ``current_a``."""
    a_mm2 = validate_positive_finite(area_mm2, "area_mm2")
    i_a = validate_positive_finite(current_a, "current_a")
    a_cmil = a_mm2 / MM2_PER_CMIL
    fac = _onderdonk_factor(ambient_c, melt_c)
    return float(fac * (a_cmil / i_a) ** 2)


def i2t_withstand_a2s(
    area_mm2: float,
    *,
    ambient_c: float = 25.0,
    melt_c: float = CU_MELT_TEMP_C,
) -> float:
    """Duration-independent adiabatic copper I^2*t withstand energy (A^2*s)."""
    a_mm2 = validate_positive_finite(area_mm2, "area_mm2")
    a_cmil = a_mm2 / MM2_PER_CMIL
    fac = _onderdonk_factor(ambient_c, melt_c)
    return float((a_cmil * a_cmil) * fac)


def ipc2152_trace_ampacity_a(
    width_mm: float,
    thickness_mm: float,
    *,
    delta_t_k: float = 20.0,
    internal: bool = False,
) -> float:
    """Baseline IPC-2221/IPC-2152 steady-state trace ampacity I = k * dT^0.44 * A_mil2^0.725."""
    w_mm = validate_positive_finite(width_mm, "width_mm")
    t_mm = validate_positive_finite(thickness_mm, "thickness_mm")
    dt = float(delta_t_k)
    if not math.isfinite(dt) or dt < 0.0:
        raise ValueError("delta_t_k must be finite and >= 0")
    if dt == 0.0:
        return 0.0
    a_mil2 = (w_mm * t_mm) / MM2_PER_MIL2
    k = 0.024 if internal else 0.048
    return float(k * (dt**0.44) * (a_mil2**0.725))


def generate_copper_current_derating_curve(
    width_mm: float,
    thickness_mm: float,
    *,
    max_temp_c: float = 105.0,
    ambient_temps_c: Sequence[float] = (25.0, 45.0, 65.0, 85.0, 95.0, 105.0),
    pulse_durations_s: Sequence[float] = (1.0e-4, 1.0e-3, 1.0e-2, 1.0e-1, 1.0),
    internal: bool = False,
) -> dict[str, Any]:
    """Generate steady-state ambient derating curve and Onderdonk fusing envelope."""
    w_mm = validate_positive_finite(width_mm, "width_mm")
    t_mm = validate_positive_finite(thickness_mm, "thickness_mm")
    area_mm2 = w_mm * t_mm
    derating = [
        {
            "ambient_c": float(ta),
            "delta_t_budget_k": max(0.0, float(max_temp_c) - float(ta)),
            "ampacity_a": ipc2152_trace_ampacity_a(
                w_mm, t_mm, delta_t_k=max(0.0, float(max_temp_c) - float(ta)), internal=internal
            ),
        }
        for ta in ambient_temps_c
    ]
    fusing = [
        {
            "duration_s": float(dur),
            "fusing_current_a": onderdonk_fusing_current_a(area_mm2, float(dur), ambient_c=25.0),
        }
        for dur in pulse_durations_s
    ]
    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "width_mm": w_mm,
        "thickness_mm": t_mm,
        "area_mm2": area_mm2,
        "internal": bool(internal),
        "max_temp_c": float(max_temp_c),
        "i2t_withstand_a2s": i2t_withstand_a2s(area_mm2, ambient_c=25.0),
        "ambient_derating": derating,
        "fusing_envelope": fusing,
        "provenance": PhysicsProvenance(
            model_basis="empirical",
            governing_equation="Onderdonk_Adiabatic_Fusing_plus_IPC2152_PowerLaw_Derating",
            material_basis="nominal_assumed",
            validity_bounds=(
                f"area_mm2={area_mm2:.5f}, internal={internal}, max_temp_c={max_temp_c}",
                "Adiabatic fusing assumes negligible heat loss (typically t <= 10 s)",
            ),
            failure_conditions=(
                "Long pulses with significant FR-4 thermal diffusion",
                "Local plating defects, necking, or unmodeled via transitions",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


def _copper_layer_map(board: Any) -> tuple[dict[str, tuple[float, bool]], float]:
    """Return {layer_name: (thickness_mm, is_internal)} and fallback thickness."""
    cu_layers = [
        lay
        for lay in (getattr(board, "stackup", ()) or ())
        if str(getattr(lay, "kind", "")).lower() == "copper"
    ]
    out: dict[str, tuple[float, bool]] = {}
    for idx, lay in enumerate(cu_layers):
        name = str(getattr(lay, "name", "") or "")
        t_mm = max(float(getattr(lay, "thickness_m", 0.0) or 0.0) * 1.0e3, 0.017)
        is_int = 0 < idx < len(cu_layers) - 1
        if name:
            out[name] = (t_mm, is_int)
    fallback_t = out[next(iter(out))][0] if out else 0.035
    return out, fallback_t


def board_fusing_and_ampacity_audit(
    board: Any,
    net_fault_currents_a: Mapping[str, float],
    *,
    fault_duration_s: float = 0.01,
    ambient_c: float = 25.0,
    max_temp_c: float = 105.0,
    safety_factor: float = 1.5,
) -> dict[str, Any]:
    """Audit narrowest trace cross-sections per net against Onderdonk fusing and I^2*t."""
    if not net_fault_currents_a:
        raise ValueError("net_fault_currents_a must be non-empty")
    t_fault = validate_positive_finite(fault_duration_s, "fault_duration_s")
    sf = validate_positive_finite(safety_factor, "safety_factor")
    cu_map, fallback_t = _copper_layer_map(board)

    min_area_by_net: dict[str, tuple[float, float, float, str, bool]] = {}
    for tr in getattr(board, "traces", ()) or ():
        net = str(getattr(tr, "net", "") or "")
        if net not in net_fault_currents_a:
            continue
        w_mm = float(getattr(tr, "width_mm", 0.0) or 0.0)
        if w_mm <= 0.0:
            continue
        layer = str(getattr(tr, "layer", "") or "")
        t_mm, is_int = cu_map.get(layer, (fallback_t, False))
        area = w_mm * t_mm
        prev = min_area_by_net.get(net)
        if prev is None or area < prev[0]:
            min_area_by_net[net] = (area, w_mm, t_mm, layer, is_int)

    rows: list[dict[str, Any]] = []
    violations = 0
    for net, raw_i in net_fault_currents_a.items():
        i_fault = validate_positive_finite(float(raw_i), f"{net}.fault_current_a")
        info = min_area_by_net.get(net)
        if info is None:
            continue
        area_mm2, w_mm, t_mm, layer, is_int = info
        i_fuse = onderdonk_fusing_current_a(area_mm2, t_fault, ambient_c=ambient_c)
        t_fuse = onderdonk_fusing_time_s(area_mm2, i_fault, ambient_c=ambient_c)
        i2t_cap = i2t_withstand_a2s(area_mm2, ambient_c=ambient_c)
        i2t_req = (i_fault * i_fault) * t_fault * sf
        amp = ipc2152_trace_ampacity_a(
            w_mm, t_mm, delta_t_k=max(0.0, float(max_temp_c) - float(ambient_c)), internal=is_int
        )
        passed_net = i2t_cap >= i2t_req
        if not passed_net:
            violations += 1
        rows.append(
            {
                "net": net,
                "layer": layer,
                "min_width_mm": w_mm,
                "thickness_mm": t_mm,
                "area_mm2": area_mm2,
                "fault_current_a": i_fault,
                "fault_duration_s": t_fault,
                "fusing_current_a": i_fuse,
                "fusing_time_s": t_fuse,
                "i2t_withstand_a2s": i2t_cap,
                "i2t_required_a2s": i2t_req,
                "i2t_margin_ratio": float(i2t_cap / max(i2t_req, 1.0e-30)),
                "steady_ampacity_a": amp,
                "passed": bool(passed_net),
            }
        )

    return {
        "board_name": str(getattr(board, "name", "")),
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "passed": violations == 0 and len(rows) > 0,
        "violation_count": violations,
        "results": rows,
        "provenance": PhysicsProvenance(
            model_basis="empirical",
            governing_equation="Onderdonk_Adiabatic_Fusing_Board_Net_Audit",
            material_basis="nominal_assumed",
            validity_bounds=(
                f"fault_duration_s={t_fault}, ambient_c={ambient_c}, safety_factor={sf}",
                "Assumes worst-case narrowest trace segment carries full fault current",
            ),
            failure_conditions=(
                "Excludes thermal-relief necks and vias (use copper_neck_electrothermal for necks)",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


__all__ = [
    "board_fusing_and_ampacity_audit",
    "generate_copper_current_derating_curve",
    "i2t_withstand_a2s",
    "ipc2152_trace_ampacity_a",
    "onderdonk_fusing_current_a",
    "onderdonk_fusing_time_s",
]

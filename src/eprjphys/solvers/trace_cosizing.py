"""Coupled characteristic impedance (Z0) and 2D AC electro-thermal (dT) trace co-sizing."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_ac_electrothermal_2d
from eprjphys.solvers.impedance import (
    microstrip_z0_ohm,
    solve_width_for_impedance,
    stripline_z0_ohm,
)
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)


def solve_trace_impedance_thermal_cosize(
    *,
    target_z0_ohm: float = 50.0,
    current_rms_a: float,
    frequency_hz: float = 0.0,
    max_delta_t_k: float = 30.0,
    er: float = 4.2,
    topology: Literal["microstrip", "stripline"] = "microstrip",
    dielectric_h_candidates_mm: Sequence[float] = (0.10, 0.15, 0.20, 0.30, 0.50, 0.80, 1.20),
    copper_oz_candidates: Sequence[float] = (0.5, 1.0, 2.0),
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    roughness: str = "hvlp",
    cells_per_skin: float = 3.0,
) -> dict[str, Any]:
    """Find compact (copper_oz, dielectric_h, width) designs meeting BOTH Z0 and dT limits."""
    z_tgt = validate_positive_finite(target_z0_ohm, "target_z0_ohm")
    i_rms = validate_positive_finite(current_rms_a, "current_rms_a")
    dt_lim = validate_positive_finite(max_delta_t_k, "max_delta_t_k")
    er_val = validate_positive_finite(er, "er")
    if topology not in ("microstrip", "stripline"):
        raise ValueError("topology must be 'microstrip' or 'stripline'")

    candidates: list[dict[str, Any]] = []
    for oz in copper_oz_candidates:
        oz_f = float(oz)
        t_mm = oz_f * 0.035
        for h_raw in dielectric_h_candidates_mm:
            h_mm = float(h_raw)
            if topology == "microstrip":
                def _z_fn(w: float, _h: float = h_mm, _t: float = t_mm) -> float:
                    return float(microstrip_z0_ohm(w, _h, _t, er_val)[0])
            else:
                def _z_fn(w: float, _h: float = h_mm, _t: float = t_mm) -> float:
                    return float(stripline_z0_ohm(w, 2.0 * _h + _t, _t, er_val)[0])

            w_mm = solve_width_for_impedance(_z_fn, z_tgt, w_min_mm=0.05, w_max_mm=12.0)
            if w_mm is None:
                continue
            z_ach = _z_fn(w_mm)
            ret_w = max(8.0 * w_mm, 4.0)
            conds = [
                Conductor2D(
                    name="sig",
                    x_min_mm=-0.5 * w_mm,
                    x_max_mm=0.5 * w_mm,
                    z_min_mm=0.0,
                    z_max_mm=t_mm,
                    role="signal",
                    current_rms_a=i_rms,
                ),
                Conductor2D(
                    name="ret_bot",
                    x_min_mm=-0.5 * ret_w,
                    x_max_mm=0.5 * ret_w,
                    z_min_mm=-(h_mm + t_mm),
                    z_max_mm=-h_mm,
                    role="return",
                    current_rms_a=-i_rms if topology == "microstrip" else -0.5 * i_rms,
                    port_group="return" if topology == "stripline" else None,
                ),
            ]
            if topology == "stripline":
                conds.append(
                    Conductor2D(
                        name="ret_top",
                        x_min_mm=-0.5 * ret_w,
                        x_max_mm=0.5 * ret_w,
                        z_min_mm=t_mm + h_mm,
                        z_max_mm=2.0 * t_mm + h_mm,
                        role="return",
                        current_rms_a=-0.5 * i_rms,
                        port_group="return",
                    )
                )

            try:
                et = solve_ac_electrothermal_2d(
                    conds,
                    frequency_hz=float(frequency_hz),
                    ambient_c=float(ambient_c),
                    h_top_w_m2k=float(h_top_w_m2k),
                    h_bot_w_m2k=float(h_bot_w_m2k),
                    include_radiation=True,
                    roughness="smooth" if roughness == "smooth" else roughness,
                    cells_per_skin=float(cells_per_skin),
                    max_delta_t_limit_k=dt_lim,
                )
                candidates.append(
                    {
                        "copper_oz": oz_f,
                        "thickness_mm": t_mm,
                        "dielectric_h_mm": h_mm,
                        "trace_width_mm": float(w_mm),
                        "achieved_z0_ohm": float(z_ach),
                        "delta_t_k": float(et["delta_t_k"]),
                        "peak_temp_c": float(et["peak_temp_c"]),
                        "hot_rac_ohm_m": float(et["hot_rac_ohm_m"]),
                        "thermal_balance_rel": float(et["thermal_balance_rel"]),
                        "feasible": bool(et["converged"] and et["delta_t_k"] <= dt_lim),
                        "thermal_runaway": False,
                    }
                )
            except ValueError:
                candidates.append(
                    {
                        "copper_oz": oz_f,
                        "thickness_mm": t_mm,
                        "dielectric_h_mm": h_mm,
                        "trace_width_mm": float(w_mm),
                        "achieved_z0_ohm": float(z_ach),
                        "delta_t_k": None,
                        "peak_temp_c": None,
                        "hot_rac_ohm_m": None,
                        "thermal_balance_rel": None,
                        "feasible": False,
                        "thermal_runaway": True,
                    }
                )

    feasible = [c for c in candidates if c["feasible"]]
    feasible.sort(key=lambda c: (c["dielectric_h_mm"], c["copper_oz"], c["trace_width_mm"]))
    recommended = feasible[0] if feasible else None

    # Pareto frontier over (dielectric_h_mm, delta_t_k) among valid thermal solves.
    solved = [c for c in candidates if not c["thermal_runaway"] and c["delta_t_k"] is not None]
    pareto: list[dict[str, Any]] = []
    best_dt = float("inf")
    for row in sorted(solved, key=lambda c: (c["dielectric_h_mm"], c["copper_oz"])):
        if float(row["delta_t_k"]) < best_dt:
            pareto.append(row)
            best_dt = float(row["delta_t_k"])

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Hammerstad_Wheeler_Z0_Coupled_2D_MQS_Thermal_CoSizing",
        material_basis="nominal_assumed",
        validity_bounds=(
            f"topology={topology}, target_z0={z_tgt} Ohm, I_rms={i_rms} A, f={frequency_hz} Hz",
            f"max_delta_t_k={dt_lim} K, er={er_val}",
        ),
        failure_conditions=(
            "Co-planar ground coupling and solder-mask shift excluded from nominal Z0 screen",
            "3D longitudinal heat spreading toward vias/pads excluded",
        ),
        confidence_level="verified" if recommended is not None else "screen_only",
        conservation=ConservationAudit(
            checked=True,
            passed=all(
                (c["thermal_balance_rel"] is None or c["thermal_balance_rel"] < 1e-6)
                for c in candidates
            ),
            tolerance=1.0e-6,
            notes=(f"feasible={len(feasible)}/{len(candidates)}",),
        ),
    ).to_dict()

    return {
        "topology": topology,
        "target_z0_ohm": z_tgt,
        "current_rms_a": i_rms,
        "frequency_hz": float(frequency_hz),
        "max_delta_t_k": dt_lim,
        "feasible_count": len(feasible),
        "total_candidates": len(candidates),
        "recommended": recommended,
        "pareto_frontier": pareto,
        "all_candidates": candidates,
        "provenance": provenance,
    }


__all__ = ["solve_trace_impedance_thermal_cosize"]

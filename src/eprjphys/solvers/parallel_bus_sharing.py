"""Coupled electro-thermal parallel busbar / multi-path current-sharing solver.

Models ``M`` parallel copper current paths sharing a common voltage drop ``V_bus`` with
temperature-dependent IEC 60028 copper resistivity ``rho(T_k)`` and optional thermal
mutual-coupling matrix ``R_th[i, j]``.

Verifies exact KCL (``sum(I_k) = I_total``), branch-voltage equality, and Joule power
conservation (``sum(P_k) = V_bus * I_total``) to ``< 1e-12``. Detects thermal runaway
cleanly and evaluates ``N-1`` open-path contingency overload risk.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.multiphysics_core import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)


@dataclass(frozen=True, slots=True)
class ParallelPathSpec:
    """One conductive copper branch in a parallel current-sharing bus."""

    name: str
    length_mm: float
    width_mm: float
    thickness_mm: float
    r_th_k_w: float
    extra_r_ohm: float = 0.0
    max_temp_c: float = 105.0

    def __post_init__(self) -> None:
        if not str(self.name).strip():
            raise ValueError("path name must be non-empty")
        validate_positive_finite(self.length_mm, f"{self.name}.length_mm")
        validate_positive_finite(self.width_mm, f"{self.name}.width_mm")
        validate_positive_finite(self.thickness_mm, f"{self.name}.thickness_mm")
        validate_positive_finite(self.r_th_k_w, f"{self.name}.r_th_k_w")
        if not (math.isfinite(self.extra_r_ohm) and self.extra_r_ohm >= 0.0):
            raise ValueError(f"{self.name}.extra_r_ohm must be finite and >= 0")
        if not (math.isfinite(self.max_temp_c) and self.max_temp_c <= CU_MAX_TEMP_C):
            raise ValueError(f"{self.name}.max_temp_c must be <= {CU_MAX_TEMP_C}")


def _branch_resistance_ohm(path: ParallelPathSpec, temp_c: float) -> float:
    rho = float(copper_resistivity(temp_c))
    l_m = float(path.length_mm) * 1.0e-3
    a_m2 = (float(path.width_mm) * 1.0e-3) * (float(path.thickness_mm) * 1.0e-3)
    return rho * l_m / a_m2 + float(path.extra_r_ohm)


def _solve_network(
    paths: Sequence[ParallelPathSpec],
    r_th_mat: np.ndarray,
    total_current_a: float,
    ambient_c: float,
    *,
    max_iter: int,
    tol_c: float,
) -> dict[str, Any]:
    n = len(paths)
    r_cold = np.array([_branch_resistance_ohm(p, ambient_c) for p in paths], dtype=float)
    g_cold = 1.0 / r_cold
    v_cold = total_current_a / float(np.sum(g_cold))
    i_cold = v_cold * g_cold

    temps = np.full(n, ambient_c, dtype=float)
    converged = False
    runaway = False
    iters = 0
    relax = 0.6

    r_hot = r_cold.copy()
    i_hot = i_cold.copy()
    v_bus = v_cold
    p_hot = np.zeros(n, dtype=float)

    for it in range(1, max_iter + 1):
        iters = it
        r_hot = np.array([_branch_resistance_ohm(paths[k], float(temps[k])) for k in range(n)])
        g_hot = 1.0 / r_hot
        v_bus = total_current_a / float(np.sum(g_hot))
        i_hot = v_bus * g_hot
        p_hot = i_hot * i_hot * r_hot
        t_next = ambient_c + r_th_mat @ p_hot

        if not np.all(np.isfinite(t_next)) or float(np.max(t_next)) > CU_MAX_TEMP_C:
            runaway = True
            temps = np.minimum(np.where(np.isfinite(t_next), t_next, CU_MAX_TEMP_C), CU_MAX_TEMP_C)
            break
        if float(np.min(t_next)) < CU_MIN_TEMP_C:
            runaway = True
            break
        delta = float(np.max(np.abs(t_next - temps)))
        temps = (1.0 - relax) * temps + relax * t_next
        if delta <= tol_c:
            # Final consistent electrical solve at converged temperature.
            r_hot = np.array([_branch_resistance_ohm(paths[k], float(temps[k])) for k in range(n)])
            g_hot = 1.0 / r_hot
            v_bus = total_current_a / float(np.sum(g_hot))
            i_hot = v_bus * g_hot
            p_hot = i_hot * i_hot * r_hot
            converged = True
            break

    kcl_err = abs(float(np.sum(i_hot)) - total_current_a) / max(total_current_a, 1.0e-18)
    v_drops = i_hot * r_hot
    v_eq_err = float(np.max(np.abs(v_drops - v_bus))) / max(abs(v_bus), 1.0e-18)
    p_err = abs(float(np.sum(p_hot)) - v_bus * total_current_a) / max(
        abs(v_bus * total_current_a), 1.0e-18
    )

    return {
        "converged": converged,
        "thermal_runaway": runaway,
        "iterations": iters,
        "v_cold_v": float(v_cold),
        "v_bus_v": float(v_bus),
        "r_cold_ohm": r_cold,
        "r_hot_ohm": r_hot,
        "i_cold_a": i_cold,
        "i_hot_a": i_hot,
        "p_hot_w": p_hot,
        "temps_c": temps,
        "kcl_rel_err": float(kcl_err),
        "voltage_eq_rel_err": float(v_eq_err),
        "power_rel_err": float(p_err),
    }


def solve_parallel_bus_sharing(
    paths: Sequence[ParallelPathSpec],
    *,
    total_current_a: float,
    ambient_c: float = 25.0,
    coupling_matrix_k_w: Sequence[Sequence[float]] | np.ndarray | None = None,
    max_iter: int = 60,
    tol_c: float = 1.0e-5,
    evaluate_contingency: bool = True,
) -> dict[str, Any]:
    """Solve coupled electro-thermal current sharing and optional N-1 contingency."""
    if not paths:
        raise ValueError("paths must be non-empty")
    i_tot = validate_positive_finite(total_current_a, "total_current_a")
    if not (math.isfinite(ambient_c) and CU_MIN_TEMP_C <= ambient_c < CU_MAX_TEMP_C):
        raise ValueError(f"ambient_c must be in [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C})")

    n = len(paths)
    if coupling_matrix_k_w is None:
        r_th_mat = np.diag([float(p.r_th_k_w) for p in paths])
    else:
        r_th_mat = np.asarray(coupling_matrix_k_w, dtype=float)
        if r_th_mat.shape != (n, n) or not np.all(np.isfinite(r_th_mat)):
            raise ValueError(f"coupling_matrix_k_w must be a finite ({n}, {n}) matrix")

    base = _solve_network(
        paths, r_th_mat, i_tot, ambient_c, max_iter=max_iter, tol_c=tol_c
    )
    within_temp = all(
        float(base["temps_c"][k]) <= float(paths[k].max_temp_c) for k in range(n)
    )
    cons_ok = (
        base["kcl_rel_err"] < 1.0e-12
        and base["voltage_eq_rel_err"] < 1.0e-12
        and base["power_rel_err"] < 1.0e-12
    )
    ok_verified = bool(base["converged"] and not base["thermal_runaway"] and cons_ok)

    branch_rows = [
        {
            "name": paths[k].name,
            "r_cold_mohm": float(base["r_cold_ohm"][k] * 1.0e3),
            "r_hot_mohm": float(base["r_hot_ohm"][k] * 1.0e3),
            "i_cold_a": float(base["i_cold_a"][k]),
            "i_hot_a": float(base["i_hot_a"][k]),
            "share_cold_pct": float(100.0 * base["i_cold_a"][k] / i_tot),
            "share_hot_pct": float(100.0 * base["i_hot_a"][k] / i_tot),
            "loss_w": float(base["p_hot_w"][k]),
            "temp_c": float(base["temps_c"][k]),
            "max_temp_c": float(paths[k].max_temp_c),
            "within_temp_limit": bool(base["temps_c"][k] <= paths[k].max_temp_c),
        }
        for k in range(n)
    ]

    contingency: dict[str, Any] | None = None
    if evaluate_contingency and n >= 2:
        worst_idx = int(np.argmax(base["temps_c"]))
        rem_idx = [k for k in range(n) if k != worst_idx]
        rem_paths = [paths[k] for k in rem_idx]
        rem_rth = r_th_mat[np.ix_(rem_idx, rem_idx)]
        cont = _solve_network(
            rem_paths, rem_rth, i_tot, ambient_c, max_iter=max_iter, tol_c=tol_c
        )
        contingency = {
            "opened_path": paths[worst_idx].name,
            "converged": bool(cont["converged"]),
            "thermal_runaway": bool(cont["thermal_runaway"]),
            "peak_temp_c": float(np.max(cont["temps_c"])),
            "v_bus_v": float(cont["v_bus_v"]),
            "within_temp_limits": bool(
                not cont["thermal_runaway"]
                and all(
                    float(cont["temps_c"][j]) <= float(rem_paths[j].max_temp_c)
                    for j in range(len(rem_paths))
                )
            ),
            "branch_currents_a": {
                rem_paths[j].name: float(cont["i_hot_a"][j]) for j in range(len(rem_paths))
            },
        }

    audit = ConservationAudit(
        checked=True,
        passed=cons_ok,
        kcl_rel_error=float(base["kcl_rel_err"]),
        energy_rel_error=float(base["power_rel_err"]),
        max_interior_residual=float(base["voltage_eq_rel_err"]),
        tolerance=1.0e-12,
    )
    conf = "verified" if ok_verified else "screen_only"
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Parallel_Bus_ElectroThermal_FixedPoint_IEC60028_Resistivity_T"
        ),
        material_basis="iec_60028_copper_plus_user_rth",
        validity_bounds=(
            f"n_paths={n}, total_current_a={i_tot}, iterations={base['iterations']}",
            f"kcl_rel={base['kcl_rel_err']:.3e}, power_rel={base['power_rel_err']:.3e}",
        ),
        failure_conditions=(
            "Temperature exceeding IEC 60028 copper domain or thermal runaway",
            "Branch skin-effect crowding at high AC frequencies",
        ),
        confidence_level=conf,
        conservation=audit,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "converged": bool(base["converged"]),
        "thermal_runaway": bool(base["thermal_runaway"]),
        "passed": bool(ok_verified and within_temp),
        "within_temp_limits": bool(within_temp),
        "total_current_a": float(i_tot),
        "ambient_c": float(ambient_c),
        "v_cold_v": float(base["v_cold_v"]),
        "v_bus_v": float(base["v_bus_v"]),
        "peak_temp_c": float(np.max(base["temps_c"])),
        "total_loss_w": float(np.sum(base["p_hot_w"])),
        "kcl_rel_err": float(base["kcl_rel_err"]),
        "voltage_eq_rel_err": float(base["voltage_eq_rel_err"]),
        "power_rel_err": float(base["power_rel_err"]),
        "branches": branch_rows,
        "n_minus_1_contingency": contingency,
        "provenance": provenance,
    }


__all__ = ["ParallelPathSpec", "solve_parallel_bus_sharing"]

"""BMS parallel cell-bank electro-thermal current-sharing solver.

Solves the exact ``2*N`` nodal DC busbar ladder network for ``c_config``
(same-side positive/negative tabs) or ``z_config`` (opposite-side tabs)
coupled to an ``N``-node steady-state thermal network with Arrhenius
temperature-dependent internal resistance:

    R_cell(T) = R_ref * exp(E_a / R * (1 / T_K - 1 / T_ref_K))

Because lithium-ion internal resistance decreases with temperature, a hotter
cell draws even more current—potentially causing positive electro-thermal
feedback. Exact KCL, electrical power balance, and thermal energy balance are
verified at convergence.

Tagged ``screen_only`` because electrochemical OCV hysteresis, SOC drift, and
transient thermal capacity are omitted from this steady-state screening model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BmsPackSpec:
    """Parameters for a parallel battery cell-bank electro-thermal analysis."""

    n_parallel: int = 4
    total_current_a: float = 80.0
    topology: Literal["c_config", "z_config"] = "c_config"
    r_cell_mohm: float = 15.0
    r_bus_mohm: float = 0.5
    r_th_cell_k_w: float = 8.0
    r_th_neighbor_k_w: float = 25.0
    t_ambient_c: float = 25.0
    ea_r_k: float = 1800.0
    max_iters: int = 120


def _solve_dc_ladder(
    n: int,
    i_total: float,
    topology: str,
    r_cells_ohm: np.ndarray,
    r_bus_ohm: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Solve exact 2*N nodal equations; return ``(i_cell, i_pos_bus, i_neg_bus, v_term, kcl_rel)``.

    Node indexing: ``pos[k] = k``, ``neg[k] = n + k``.
    Positive current enters ``pos[0]``. Negative current leaves ``neg[0]``
    (``c_config``) or ``neg[n-1]`` (``z_config``), which is pinned to ``0 V``.
    """
    n_nodes = 2 * n
    g_mat = np.zeros((n_nodes, n_nodes), dtype=np.float64)
    rhs = np.zeros(n_nodes, dtype=np.float64)

    for k in range(n):
        gc = 1.0 / r_cells_ohm[k]
        p, m = k, n + k
        g_mat[p, p] += gc
        g_mat[m, m] += gc
        g_mat[p, m] -= gc
        g_mat[m, p] -= gc

    if r_bus_ohm > 0.0:
        gb = 1.0 / r_bus_ohm
        for k in range(n - 1):
            p0, p1 = k, k + 1
            m0, m1 = n + k, n + k + 1
            g_mat[p0, p0] += gb
            g_mat[p1, p1] += gb
            g_mat[p0, p1] -= gb
            g_mat[p1, p0] -= gb

            g_mat[m0, m0] += gb
            g_mat[m1, m1] += gb
            g_mat[m0, m1] -= gb
            g_mat[m1, m0] -= gb
    else:
        # Ideal zero-resistance bus: tie pos nodes together via huge conductance
        # isn't well-conditioned; handle analytically.
        g_tot = float(np.sum(1.0 / r_cells_ohm))
        v_term = i_total / g_tot
        i_cell = v_term / r_cells_ohm
        i_pos = np.array([i_total - float(np.sum(i_cell[: k + 1])) for k in range(n - 1)])
        if topology == "c_config":
            i_neg = -i_pos
        else:
            i_neg = np.array([float(np.sum(i_cell[: k + 1])) for k in range(n - 1)])
        kcl_rel = abs(float(np.sum(i_cell)) - i_total) / max(abs(i_total), 1e-30)
        return i_cell, i_pos, i_neg, float(v_term), float(kcl_rel)

    rhs[0] = i_total
    gnd_node = n if topology == "c_config" else (2 * n - 1)
    rhs[gnd_node] = -i_total

    # Reference pin at ground node.
    g_solve = g_mat.copy()
    rhs_solve = rhs.copy()
    g_solve[gnd_node, :] = 0.0
    g_solve[gnd_node, gnd_node] = 1.0
    rhs_solve[gnd_node] = 0.0

    v = np.linalg.solve(g_solve, rhs_solve)
    v_pos = v[:n]
    v_neg = v[n:]
    i_cell = (v_pos - v_neg) / r_cells_ohm
    i_pos_bus = (v_pos[:-1] - v_pos[1:]) / r_bus_ohm
    i_neg_bus = (v_neg[:-1] - v_neg[1:]) / r_bus_ohm
    v_term = float(v_pos[0] - v_neg[0 if topology == "c_config" else (n - 1)])

    # Check KCL on full original system.
    kcl_res = g_mat @ v - rhs
    kcl_rel = float(np.max(np.abs(kcl_res)) / max(abs(i_total), 1e-30))
    return i_cell, i_pos_bus, i_neg_bus, v_term, kcl_rel


def _build_thermal_matrix(n: int, r_amb: float, r_nbr: float) -> np.ndarray:
    g_th = np.zeros((n, n), dtype=np.float64)
    g_amb = 1.0 / r_amb
    for k in range(n):
        g_th[k, k] += g_amb
    if n > 1 and r_nbr > 0.0 and math.isfinite(r_nbr):
        gn = 1.0 / r_nbr
        for k in range(n - 1):
            g_th[k, k] += gn
            g_th[k + 1, k + 1] += gn
            g_th[k, k + 1] -= gn
            g_th[k + 1, k] -= gn
    return g_th


def solve_bms_cell_thermal(spec: BmsPackSpec) -> dict[str, Any]:
    """Solve coupled DC busbar current sharing and steady cell temperatures."""
    n = int(spec.n_parallel)
    if n < 2 or n > 64:
        raise ValueError("n_parallel must be between 2 and 64")
    if spec.topology not in ("c_config", "z_config"):
        raise ValueError(f"Unsupported topology: {spec.topology!r}")
    if spec.r_cell_mohm <= 0.0 or spec.r_bus_mohm < 0.0:
        raise ValueError("r_cell_mohm must be > 0 and r_bus_mohm >= 0")
    if spec.r_th_cell_k_w <= 0.0 or spec.r_th_neighbor_k_w <= 0.0:
        raise ValueError("Thermal resistances must be positive")
    if spec.total_current_a < 0.0:
        raise ValueError("total_current_a must be non-negative")

    r_ref_ohm = spec.r_cell_mohm * 1e-3
    r_bus_ohm = spec.r_bus_mohm * 1e-3
    t_ref_k = 25.0 + 273.15
    g_th = _build_thermal_matrix(n, spec.r_th_cell_k_w, spec.r_th_neighbor_k_w)

    temps_c = np.full(n, spec.t_ambient_c, dtype=np.float64)
    converged = False
    iters = 0
    thermal_runaway = False

    i_cell = np.zeros(n, dtype=np.float64)
    i_pos_bus = np.zeros(n - 1, dtype=np.float64)
    i_neg_bus = np.zeros(n - 1, dtype=np.float64)
    r_cells_ohm = np.full(n, r_ref_ohm, dtype=np.float64)
    v_term = 0.0
    kcl_rel = 0.0

    for it in range(1, spec.max_iters + 1):
        iters = it
        t_k = temps_c + 273.15
        exp_arg = np.clip(spec.ea_r_k * (1.0 / t_k - 1.0 / t_ref_k), -4.0, 4.0)
        r_cells_ohm = r_ref_ohm * np.exp(exp_arg)
        i_cell, i_pos_bus, i_neg_bus, v_term, kcl_rel = _solve_dc_ladder(
            n, spec.total_current_a, spec.topology, r_cells_ohm, r_bus_ohm
        )
        p_cells_w = (i_cell**2) * r_cells_ohm
        t_new_c = spec.t_ambient_c + np.linalg.solve(g_th, p_cells_w)
        delta_t = float(np.max(np.abs(t_new_c - temps_c)))
        temps_c = 0.6 * t_new_c + 0.4 * temps_c
        if float(np.max(temps_c)) > 150.0:
            thermal_runaway = True
        if delta_t < 1e-10:
            temps_c = t_new_c
            # Re-evaluate at final temperature for exact residual.
            t_k = temps_c + 273.15
            exp_arg = np.clip(spec.ea_r_k * (1.0 / t_k - 1.0 / t_ref_k), -4.0, 4.0)
            r_cells_ohm = r_ref_ohm * np.exp(exp_arg)
            i_cell, i_pos_bus, i_neg_bus, v_term, kcl_rel = _solve_dc_ladder(
                n, spec.total_current_a, spec.topology, r_cells_ohm, r_bus_ohm
            )
            converged = True
            break

    p_cells_w = (i_cell**2) * r_cells_ohm
    p_bus_w = float(np.sum((i_pos_bus**2 + i_neg_bus**2) * r_bus_ohm))
    p_total_w = float(np.sum(p_cells_w) + p_bus_w)
    p_in_w = float(spec.total_current_a * v_term)
    power_balance_rel = abs(p_in_w - p_total_w) / max(p_in_w, 1e-30)

    th_res = g_th @ (temps_c - spec.t_ambient_c) - p_cells_w
    th_balance_rel = float(np.max(np.abs(th_res)) / max(float(np.max(p_cells_w)), 1e-30))

    i_mean = spec.total_current_a / n
    i_imbalance_pct = (
        float(100.0 * (np.max(i_cell) - np.min(i_cell)) / i_mean) if i_mean > 0.0 else 0.0
    )

    cells = [
        {
            "index": int(k),
            "current_a": float(i_cell[k]),
            "share_pct": float(
                100.0 * i_cell[k] / max(spec.total_current_a, 1e-30)
                if spec.total_current_a > 0.0
                else 100.0 / n
            ),
            "r_cell_mohm": float(r_cells_ohm[k] * 1e3),
            "power_w": float(p_cells_w[k]),
            "temp_c": float(temps_c[k]),
        }
        for k in range(n)
    ]

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2N_DC_Busbar_Ladder_Arrhenius_N_Node_Steady_Thermal",
        material_basis="user_cell_and_busbar_parameters",
        validity_bounds=(
            f"n={n}, topology={spec.topology}, iters={iters}, converged={converged}",
            f"kcl_rel={kcl_rel:.3e}, power_rel={power_balance_rel:.3e}, "
            f"th_rel={th_balance_rel:.3e}",
        ),
        failure_conditions=(
            "Steady-state only; ignores SOC imbalance, OCV curve, and transient thermal mass",
            "Severe thermal runaway (>120 C) requires nonlinear safety cutoff modeling",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(
            converged
            and kcl_rel < 1e-12
            and power_balance_rel < 1e-11
            and th_balance_rel < 1e-10
        ),
        "kcl_rel": float(kcl_rel),
        "power_balance_rel": float(power_balance_rel),
        "thermal_balance_rel": float(th_balance_rel),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "topology": spec.topology,
        "n_parallel": n,
        "converged": bool(converged),
        "iterations": int(iters),
        "thermal_runaway_flag": bool(thermal_runaway or float(np.max(temps_c)) > 120.0),
        "v_terminal_v": float(v_term),
        "p_cells_w": float(np.sum(p_cells_w)),
        "p_bus_w": float(p_bus_w),
        "p_total_w": float(p_total_w),
        "i_max_a": float(np.max(i_cell)),
        "i_min_a": float(np.min(i_cell)),
        "i_imbalance_pct": float(i_imbalance_pct),
        "t_max_c": float(np.max(temps_c)),
        "t_min_c": float(np.min(temps_c)),
        "delta_t_spread_k": float(np.max(temps_c) - np.min(temps_c)),
        "kcl_rel": float(kcl_rel),
        "power_balance_rel": float(power_balance_rel),
        "thermal_balance_rel": float(th_balance_rel),
        "cells": cells,
        "provenance": prov,
    }

"""Multi-board panelized PCB thermal array & inter-board coupling solver.

Solves an ``nx x ny`` V-score or tab-routed PCB manufacturing panel sharing lateral
inter-board thermal conductance (copper/FR-4 bridges) plus ambient convection/radiation
cooling per board. Quantifies center-vs-edge mutual heating penalty compared against
isolated single-board operation and verifies exact global energy conservation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)


@dataclass(frozen=True, slots=True)
class PanelThermalSpec:
    """Thermal specification for an ``nx x ny`` panelized PCB array."""

    nx: int = 3
    ny: int = 3
    board_width_mm: float = 40.0
    board_height_mm: float = 40.0
    board_power_w: float = 2.5
    ambient_c: float = 25.0
    h_conv_w_m2k: float = 12.0
    emissivity: float = 0.85
    # Lateral thermal conductance across adjacent board seam (W/K per shared edge).
    # For V-score FR-4, typically 0.01 - 0.15 W/K; for solid copper rails, higher.
    tab_conductance_w_k: float = 0.08
    # Additional cooling multiplier on exposed panel perimeter edges (convection enhancement).
    edge_cooling_factor: float = 1.15
    max_board_temp_c: float = 85.0

    def __post_init__(self) -> None:
        if type(self.nx) is not int or type(self.ny) is not int or self.nx < 1 or self.ny < 1:
            raise ValueError("nx and ny must be integers >= 1")
        if self.nx * self.ny > 400:
            raise ValueError("Panel array exceeds 400 boards limit")
        validate_positive_finite(self.board_width_mm, "board_width_mm")
        validate_positive_finite(self.board_height_mm, "board_height_mm")
        validate_positive_finite(self.h_conv_w_m2k, "h_conv_w_m2k")
        if not (math.isfinite(self.board_power_w) and self.board_power_w >= 0.0):
            raise ValueError("board_power_w must be finite and >= 0")
        if not (math.isfinite(self.tab_conductance_w_k) and self.tab_conductance_w_k >= 0.0):
            raise ValueError("tab_conductance_w_k must be finite and >= 0")
        if not (math.isfinite(self.emissivity) and 0.0 <= self.emissivity <= 1.0):
            raise ValueError("emissivity must be in [0, 1]")
        if not (math.isfinite(self.edge_cooling_factor) and self.edge_cooling_factor >= 1.0):
            raise ValueError("edge_cooling_factor must be finite and >= 1.0")


SIGMA_SB = 5.670374419e-8


def _linearized_rad_h(t_surf_c: float, t_amb_c: float, emissivity: float) -> float:
    ts = t_surf_c + 273.15
    ta = t_amb_c + 273.15
    return float(emissivity * SIGMA_SB * (ts + ta) * (ts * ts + ta * ta))


def solve_panel_thermal_array(
    spec: PanelThermalSpec,
    *,
    power_map_w: np.ndarray | list[list[float]] | None = None,
    max_iter: int = 30,
    tol_k: float = 1.0e-7,
) -> dict[str, Any]:
    """Solve coupled panel board temperatures and compare against isolated single board."""
    n_boards = spec.nx * spec.ny
    area_two_sides_m2 = 2.0 * (spec.board_width_mm * 1.0e-3) * (spec.board_height_mm * 1.0e-3)

    if power_map_w is None:
        p_grid = np.full((spec.ny, spec.nx), float(spec.board_power_w), dtype=float)
    else:
        p_grid = np.asarray(power_map_w, dtype=float)
        if p_grid.shape != (spec.ny, spec.nx):
            raise ValueError(f"power_map_w must have shape ({spec.ny}, {spec.nx})")
        if np.any(~np.isfinite(p_grid)) or np.any(p_grid < 0.0):
            raise ValueError("power_map_w entries must be finite and >= 0")

    p_vec = p_grid.ravel()
    total_power_w = float(np.sum(p_vec))

    # Solve isolated single-board temperature (using average non-zero or nominal power).
    p_iso = float(np.max(p_vec)) if total_power_w > 0.0 else 0.0
    dt_iso = 0.0
    for _ in range(max_iter):
        h_rad = _linearized_rad_h(spec.ambient_c + dt_iso, spec.ambient_c, spec.emissivity)
        g_iso = (spec.h_conv_w_m2k + h_rad) * area_two_sides_m2
        nxt = p_iso / g_iso
        if abs(nxt - dt_iso) < tol_k:
            dt_iso = nxt
            break
        dt_iso = nxt
    t_isolated_c = spec.ambient_c + dt_iso

    # Build topology adjacency & perimeter edge count.
    n_exposed = np.zeros(n_boards, dtype=float)
    neighbors: list[list[int]] = [[] for _ in range(n_boards)]
    for iy in range(spec.ny):
        for ix in range(spec.nx):
            idx = iy * spec.nx + ix
            exp_cnt = 0
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx_i, ny_i = ix + dx, iy + dy
                if 0 <= nx_i < spec.nx and 0 <= ny_i < spec.ny:
                    neighbors[idx].append(ny_i * spec.nx + nx_i)
                else:
                    exp_cnt += 1
            n_exposed[idx] = float(exp_cnt)

    # Interior boards lose edge cooling factor; perimeter boards receive edge enhancement.
    # For single board (n_exposed == 4), scale equals 1.0 cleanly.
    edge_gain = np.where(
        n_boards == 1,
        1.0,
        1.0 + (spec.edge_cooling_factor - 1.0) * (n_exposed / 4.0),
    )

    dt_vec = np.full(n_boards, dt_iso, dtype=float)
    g_amb = np.zeros(n_boards, dtype=float)
    converged = False
    iters = 0
    for it in range(1, max(1, int(max_iter)) + 1):
        iters = it
        g_mat = np.zeros((n_boards, n_boards), dtype=float)
        for i in range(n_boards):
            h_rad = _linearized_rad_h(spec.ambient_c + dt_vec[i], spec.ambient_c, spec.emissivity)
            g_i = (spec.h_conv_w_m2k + h_rad) * area_two_sides_m2 * edge_gain[i]
            g_amb[i] = g_i
            g_mat[i, i] += g_i
            for nb in neighbors[i]:
                g_mat[i, i] += spec.tab_conductance_w_k
                g_mat[i, nb] -= spec.tab_conductance_w_k
        nxt_vec = np.linalg.solve(g_mat, p_vec)
        if float(np.max(np.abs(nxt_vec - dt_vec))) < tol_k:
            dt_vec = nxt_vec
            converged = True
            break
        dt_vec = nxt_vec

    # Exact global energy conservation check: sum(G_amb_i * dT_i) == sum(P_i).
    p_rejected_w = float(np.dot(g_amb, dt_vec))
    energy_rel = abs(p_rejected_w - total_power_w) / max(total_power_w, 1.0e-12)

    temps_c = spec.ambient_c + dt_vec
    t_max = float(np.max(temps_c))
    t_min = float(np.min(temps_c))
    hot_idx = int(np.argmax(temps_c))
    hot_y, hot_x = divmod(hot_idx, spec.nx)

    audit = ConservationAudit(
        checked=True,
        passed=energy_rel < 1.0e-9,
        energy_rel_error=energy_rel,
        tolerance=1.0e-9,
        notes=("Exact nodal energy balance across panel seams and ambient cooling",),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Panel_Nodal_Conductance_Balance_with_Linearized_Radiation",
        material_basis="user_override",
        validity_bounds=(
            f"panel={spec.nx}x{spec.ny}, G_tab={spec.tab_conductance_w_k:.4g} W/K",
            f"energy_rel={energy_rel:.3e}, edge_cooling_factor={spec.edge_cooling_factor}",
        ),
        failure_conditions=(
            "Ignores intra-board localized hotspot gradients (use 2.5D/3D thermal per board)",
            "Assumes uniform ambient air temperature across all panel rows (no chimney plume)",
        ),
        confidence_level="verified" if (converged and audit.passed) else "screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": provenance["confidence_level"],
        "converged": bool(converged),
        "iterations": iters,
        "nx": spec.nx,
        "ny": spec.ny,
        "total_power_w": total_power_w,
        "p_rejected_w": p_rejected_w,
        "energy_rel": float(energy_rel),
        "isolated_board_temp_c": float(t_isolated_c),
        "panel_max_temp_c": t_max,
        "panel_min_temp_c": t_min,
        "center_to_edge_spread_k": float(t_max - t_min),
        "mutual_heating_penalty_k": float(t_max - t_isolated_c),
        "hottest_board_rc": [hot_y, hot_x],
        "board_temps_c": temps_c.reshape((spec.ny, spec.nx)).tolist(),
        "passed": bool(converged and audit.passed and t_max <= spec.max_board_temp_c),
        "provenance": provenance,
    }


__all__ = ["PanelThermalSpec", "solve_panel_thermal_array"]

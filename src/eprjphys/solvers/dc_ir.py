"""2D structured-grid finite-volume DC IR-Drop solver with island detection."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csc_matrix, lil_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.analytical import copper_resistivity


@dataclass(slots=True)
class DcIrGridResult:
    voltage_v: np.ndarray
    current_density_a_per_mm2: np.ndarray
    max_ir_drop_v: float
    sink_avg_ir_drop_v: float
    effective_resistance_ohm: float
    joule_power_w: float
    peak_current_density_a_per_mm2: float
    active_cell_count: int
    island_cell_count: int


def solve_dc_ir_grid(
    copper_mask: np.ndarray,
    dx_m: float,
    dy_m: float,
    thickness_m: float,
    source_mask: np.ndarray,
    sink_mask: np.ndarray,
    current_a: float,
    temp_c: float = 25.0,
    v_source: float = 3.3,
) -> DcIrGridResult:
    """Solve steady-state 2D DC conduction `div(sigma * t * grad(V)) = 0`.

    Disconnected copper islands not reachable from `source_mask` are detected
    and excluded cleanly so floating copper never produces a singular matrix.
    """
    copper = np.asarray(copper_mask, dtype=bool)
    src = np.asarray(source_mask, dtype=bool) & copper
    snk = np.asarray(sink_mask, dtype=bool) & copper

    if copper.ndim != 2:
        raise ValueError("copper_mask must be a 2D boolean array.")
    if dx_m <= 0 or dy_m <= 0 or thickness_m <= 0:
        raise ValueError("Grid spacing and copper thickness must be positive.")
    if not np.any(src):
        raise ValueError("source_mask must overlap at least one copper cell.")
    if not np.any(snk):
        raise ValueError("sink_mask must overlap at least one copper cell.")
    if np.any(src & snk):
        raise ValueError("source_mask and sink_mask must not overlap.")
    if not math.isfinite(temp_c):
        raise ValueError("temp_c must be finite.")
    rho = copper_resistivity(temp_c)
    if not math.isfinite(rho) or rho <= 0.0:
        raise ValueError("copper_resistivity(temp_c) must be positive and finite.")

    ny, nx = copper.shape
    sigma = 1.0 / rho
    gx = sigma * thickness_m * (dy_m / dx_m)
    gy = sigma * thickness_m * (dx_m / dy_m)

    # Index all copper cells first to identify connected components (island detection).
    cell_index = np.full((ny, nx), -1, dtype=np.int64)
    copper_coords = np.argwhere(copper)
    n_copper = len(copper_coords)
    for idx, (r, c) in enumerate(copper_coords):
        cell_index[r, c] = idx

    adj = lil_matrix((n_copper, n_copper), dtype=np.int8)
    for r, c in copper_coords:
        u = cell_index[r, c]
        if c + 1 < nx and cell_index[r, c + 1] >= 0:
            v = cell_index[r, c + 1]
            adj[u, v] = 1
            adj[v, u] = 1
        if r + 1 < ny and cell_index[r + 1, c] >= 0:
            v = cell_index[r + 1, c]
            adj[u, v] = 1
            adj[v, u] = 1

    _, labels = connected_components(adj.tocsr(), directed=False)
    src_labels = {labels[cell_index[r, c]] for r, c in np.argwhere(src)}
    active_mask = np.zeros_like(copper)
    for idx, (r, c) in enumerate(copper_coords):
        if labels[idx] in src_labels:
            active_mask[r, c] = True

    active_sink = snk & active_mask
    if not np.any(active_sink):
        raise ValueError("Sink region is electrically disconnected from source region.")

    active_coords = np.argwhere(active_mask)
    n_active = len(active_coords)
    island_count = int(n_copper - n_active)

    active_idx = np.full((ny, nx), -1, dtype=np.int64)
    for idx, (r, c) in enumerate(active_coords):
        active_idx[r, c] = idx

    mat = lil_matrix((n_active, n_active), dtype=np.float64)
    rhs = np.zeros(n_active, dtype=np.float64)
    sink_current_per_cell = float(current_a) / float(np.count_nonzero(active_sink))

    for idx, (r, c) in enumerate(active_coords):
        if src[r, c]:
            mat[idx, idx] = 1.0
            rhs[idx] = v_source
            continue

        diag = 0.0
        for dr, dc, g_edge in ((0, -1, gx), (0, 1, gx), (-1, 0, gy), (1, 0, gy)):
            nr, nc = r + dr, c + dc
            if 0 <= nr < ny and 0 <= nc < nx:
                n_idx = active_idx[nr, nc]
                if n_idx >= 0:
                    mat[idx, n_idx] -= g_edge
                    diag += g_edge
        mat[idx, idx] = diag
        if active_sink[r, c]:
            rhs[idx] = -sink_current_per_cell

    sol = spsolve(csc_matrix(mat), rhs)
    voltage = np.full((ny, nx), np.nan, dtype=np.float64)
    for idx, (r, c) in enumerate(active_coords):
        voltage[r, c] = sol[idx]

    # Compute per-cell current density magnitude |J| (A/mm^2) and exact edge Joule power.
    j_mag = np.full((ny, nx), np.nan, dtype=np.float64)
    joule_w = 0.0
    for r, c in active_coords:
        v_here = voltage[r, c]
        if c + 1 < nx and active_mask[r, c + 1]:
            dv = v_here - voltage[r, c + 1]
            joule_w += gx * dv * dv
        if r + 1 < ny and active_mask[r + 1, c]:
            dv = v_here - voltage[r + 1, c]
            joule_w += gy * dv * dv

        jx_samples: list[float] = []
        if c - 1 >= 0 and active_mask[r, c - 1]:
            jx_samples.append(-sigma * (v_here - voltage[r, c - 1]) / dx_m)
        if c + 1 < nx and active_mask[r, c + 1]:
            jx_samples.append(-sigma * (voltage[r, c + 1] - v_here) / dx_m)

        jy_samples: list[float] = []
        if r - 1 >= 0 and active_mask[r - 1, c]:
            jy_samples.append(-sigma * (v_here - voltage[r - 1, c]) / dy_m)
        if r + 1 < ny and active_mask[r + 1, c]:
            jy_samples.append(-sigma * (voltage[r + 1, c] - v_here) / dy_m)

        jx = float(np.mean(jx_samples)) if jx_samples else 0.0
        jy = float(np.mean(jy_samples)) if jy_samples else 0.0
        j_mag[r, c] = float(np.hypot(jx, jy)) * 1.0e-6  # A/m^2 -> A/mm^2

    ir_drops = v_source - voltage[active_mask]
    max_drop = float(np.max(ir_drops))
    sink_avg_drop = float(v_source - np.mean(voltage[active_sink]))
    r_eff = sink_avg_drop / abs(current_a) if abs(current_a) > 0 else 0.0
    peak_j = float(np.nanmax(j_mag))

    return DcIrGridResult(
        voltage_v=voltage,
        current_density_a_per_mm2=j_mag,
        max_ir_drop_v=max_drop,
        sink_avg_ir_drop_v=sink_avg_drop,
        effective_resistance_ohm=r_eff,
        joule_power_w=float(joule_w),
        peak_current_density_a_per_mm2=peak_j,
        active_cell_count=n_active,
        island_cell_count=island_count,
    )

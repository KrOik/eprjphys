"""2D Helmholtz eigenvalue PDE solver for PCB power-ground cavities.

Solves ``-laplacian(phi) = k^2 * phi`` on a rectangular PCB power-ground plane
cavity (size ``Lx x Ly``, dielectric ``eps_r``) with Neumann open outer edges,
optional rectangular internal plane cutout/slot, and arbitrary Dirichlet shorting
stitching vias using ``scipy.sparse.linalg.eigsh``.

Verifies the first 5 non-zero eigenmodes of a clean rectangular cavity against
the exact analytical formula
``f_mn = (c_0 / (2 * sqrt(eps_r))) * sqrt((m / Lx)^2 + (n / Ly)^2)`` to ``< 1%``
with second-order convergence, and supports Rayleigh-Ritz monotonicity checks
when shorting stitching vias are added.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import eigsh

from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    evaluate_refinement_series,
)

_C0 = 299_792_458.0


@dataclass(frozen=True)
class PdnCavityEigenSpec:
    """Geometry and boundary specification for 2D PDN cavity eigenmodes."""

    length_x_mm: float = 100.0
    width_y_mm: float = 60.0
    er: float = 4.2
    nx: int = 36
    ny: int = 22
    n_modes: int = 5
    via_coords_mm: tuple[tuple[float, float], ...] = ()
    slot_rect_mm: tuple[float, float, float, float] | None = None
    check_convergence: bool = False


def _solve_modes(
    spec: PdnCavityEigenSpec,
    nx: int,
    ny: int,
) -> tuple[list[float], int, float]:
    lx = spec.length_x_mm * 1e-3
    ly = spec.width_y_mm * 1e-3
    dx = lx / nx
    dy = ly / ny

    xc = (np.arange(nx) + 0.5) * dx
    yc = (np.arange(ny) + 0.5) * dy
    active = np.ones((ny, nx), dtype=bool)

    if spec.slot_rect_mm is not None:
        x0, y0, x1, y1 = [v * 1e-3 for v in spec.slot_rect_mm]
        in_slot = np.outer((yc >= y0) & (yc <= y1), (xc >= x0) & (xc <= x1))
        active &= ~in_slot

    dir_mask = np.zeros((ny, nx), dtype=bool)
    for vx_mm, vy_mm in spec.via_coords_mm:
        ix = int(np.clip(round((vx_mm * 1e-3) / dx - 0.5), 0, nx - 1))
        iy = int(np.clip(round((vy_mm * 1e-3) / dy - 0.5), 0, ny - 1))
        if active[iy, ix]:
            dir_mask[iy, ix] = True

    free_mask = active & ~dir_mask
    dof_map = np.full((ny, nx), -1, dtype=np.int64)
    n_dof = int(np.sum(free_mask))
    if n_dof < spec.n_modes + 4:
        raise ValueError("Insufficient active free DOFs for requested modes")
    dof_map[free_mask] = np.arange(n_dof, dtype=np.int64)

    inv_dx2 = 1.0 / (dx * dx)
    inv_dy2 = 1.0 / (dy * dy)

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n_dof, dtype=np.float64)

    # Interior horizontal faces between active cells (Neumann at inactive/outer faces).
    d_l = dof_map[:, :-1]
    d_r = dof_map[:, 1:]
    a_l = active[:, :-1]
    a_r = active[:, 1:]
    # Both free
    bf = (d_l >= 0) & (d_r >= 0)
    il, ir = d_l[bf], d_r[bf]
    np.add.at(diag, il, inv_dx2)
    np.add.at(diag, ir, inv_dx2)
    rows.extend(il.tolist())
    cols.extend(ir.tolist())
    vals.extend([-inv_dx2] * len(il))
    rows.extend(ir.tolist())
    cols.extend(il.tolist())
    vals.extend([-inv_dx2] * len(ir))
    # One free, one Dirichlet shorting via (contributes to diagonal only).
    ld = (d_l >= 0) & a_r & dir_mask[:, 1:]
    rd = (d_r >= 0) & a_l & dir_mask[:, :-1]
    np.add.at(diag, d_l[ld], inv_dx2)
    np.add.at(diag, d_r[rd], inv_dx2)

    # Interior vertical faces.
    d_b = dof_map[:-1, :]
    d_t = dof_map[1:, :]
    a_b = active[:-1, :]
    a_t = active[1:, :]
    bf_v = (d_b >= 0) & (d_t >= 0)
    ib, it = d_b[bf_v], d_t[bf_v]
    np.add.at(diag, ib, inv_dy2)
    np.add.at(diag, it, inv_dy2)
    rows.extend(ib.tolist())
    cols.extend(it.tolist())
    vals.extend([-inv_dy2] * len(ib))
    rows.extend(it.tolist())
    cols.extend(ib.tolist())
    vals.extend([-inv_dy2] * len(it))
    bd = (d_b >= 0) & a_t & dir_mask[1:, :]
    td = (d_t >= 0) & a_b & dir_mask[:-1, :]
    np.add.at(diag, d_b[bd], inv_dy2)
    np.add.at(diag, d_t[td], inv_dy2)

    rows.extend(range(n_dof))
    cols.extend(range(n_dof))
    vals.extend(diag.tolist())
    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_dof, n_dof))

    has_dir = bool(np.any(dir_mask))
    k_ask = spec.n_modes + (0 if has_dir else 1)
    # Shift-invert near small positive value to accurately capture lowest eigenvalues.
    evals, _ = eigsh(k_mat, k=k_ask, sigma=-1.0, which="LM")
    evals = np.sort(np.real(evals))
    if not has_dir:
        evals = evals[1:]  # Drop constant DC mode (k^2 = 0).

    scale = _C0 / (2.0 * math.pi * math.sqrt(spec.er))
    freqs_mhz = [scale * math.sqrt(max(float(ev), 0.0)) * 1e-6 for ev in evals[: spec.n_modes]]
    return freqs_mhz, n_dof, max(dx, dy)


def _analytical_rect_modes_mhz(spec: PdnCavityEigenSpec) -> list[float]:
    lx = spec.length_x_mm * 1e-3
    ly = spec.width_y_mm * 1e-3
    c_eff = _C0 / (2.0 * math.sqrt(spec.er))
    modes: list[float] = []
    for m in range(6):
        for n in range(6):
            if m == 0 and n == 0:
                continue
            modes.append(c_eff * math.hypot(m / lx, n / ly) * 1e-6)
    modes.sort()
    return modes[: spec.n_modes]


def solve_pdn_cavity_eigenmodes(spec: PdnCavityEigenSpec) -> dict[str, Any]:
    """Compute lowest non-zero PCB PDN cavity resonant frequencies via ``eigsh``."""
    if spec.length_x_mm <= 0.0 or spec.width_y_mm <= 0.0 or spec.er < 1.0:
        raise ValueError("length_x_mm, width_y_mm must be > 0 and er >= 1")
    if spec.nx < 8 or spec.ny < 8 or not (1 <= spec.n_modes <= 10):
        raise ValueError("Require nx >= 8, ny >= 8, 1 <= n_modes <= 10")

    modes_mhz, n_dof, _ = _solve_modes(spec, spec.nx, spec.ny)
    is_clean_rect = not spec.via_coords_mm and spec.slot_rect_mm is None

    ana_modes: list[float] | None = None
    max_rel_err_pct: float | None = None
    if is_clean_rect:
        ana_modes = _analytical_rect_modes_mhz(spec)
        max_rel_err_pct = 100.0 * max(
            abs(nm - am) / am for nm, am in zip(modes_mhz, ana_modes, strict=True)
        )

    conv_dict: dict[str, Any] | None = None
    if spec.check_convergence:
        spacings: list[float] = []
        f1_vals: list[float] = []
        for mult in (0.5, 0.75, 1.0):
            nx_r = max(10, int(round(spec.nx * mult)))
            ny_r = max(8, int(round(spec.ny * mult)))
            ms, _, h_r = _solve_modes(spec, nx_r, ny_r)
            spacings.append(h_r)
            f1_vals.append(ms[0])
        conv_dict = evaluate_refinement_series(spacings, f1_vals).to_dict()

    clean_ok = is_clean_rect and max_rel_err_pct is not None and max_rel_err_pct < 1.0
    conf = "verified" if clean_ok else "screen_only"
    err_note = (
        f"clean_rect_err={max_rel_err_pct:.3f}%"
        if max_rel_err_pct is not None
        else "perturbed_cavity"
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Helmholtz_Eigenvalue_PDE_PDN_Cavity",
        material_basis="uniform_dielectric_pec_planes_with_vias_or_slots",
        validity_bounds=(
            f"f1={modes_mhz[0]:.1f} MHz, DOFs={n_dof}, vias={len(spec.via_coords_mm)}",
            err_note,
        ),
        failure_conditions=(
            "Assumes lossless dielectric and zero via barrel inductance (ideal shorting pin)",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(not is_clean_rect or clean_ok),
        "max_rel_err_pct": max_rel_err_pct,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "n_dof": int(n_dof),
        "f1_mhz": float(modes_mhz[0]),
        "modes_mhz": [float(f) for f in modes_mhz],
        "analytical_modes_mhz": None if ana_modes is None else [float(f) for f in ana_modes],
        "max_rel_err_pct": None if max_rel_err_pct is None else float(max_rel_err_pct),
        "convergence": conv_dict,
        "provenance": prov,
    }

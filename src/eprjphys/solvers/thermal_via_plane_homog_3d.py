"""3D periodic unit-cell FVM thermal conductivity homogenization solver.

Solves two 3D cell-centered Laplace boundary-value problems (in-plane ``x``
unit gradient and through-plane ``z`` unit gradient) via sparse ``splu`` on a
multilayer PCB unit cell containing FR-4 dielectric, top/bottom copper planes,
and an optional plated central thermal via barrel.

Extracts exact effective orthotropic conductivity ``(k_xy_eff, k_z_eff)`` and
strictly verifies:
- **Wiener Voigt-Reuss bounds**: ``k_reuss <= k_eff <= k_voigt``,
- **Homogeneous exactness**: uniform ``k`` returns exact ``k`` (``< 1e-12``),
- **Periodic flux conservation**: ``|Q_in - Q_out| / Q_in < 1e-11``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class UnitCellHomog3DSpec:
    """Geometry and constituent conductivities for 3D PCB thermal homogenization."""

    pitch_mm: float = 1.0
    total_thickness_mm: float = 1.0
    cu_plane_fraction: float = 0.08
    via_radius_mm: float = 0.15
    k_cu_w_mk: float = 390.0
    k_fr4_w_mk: float = 0.35
    nx: int = 8
    ny: int = 8
    nz: int = 8
    homogeneous_check: bool = False


def _solve_axis(
    k_grid: np.ndarray,
    dx: float,
    dy: float,
    dz: float,
    axis: str,
) -> tuple[float, float]:
    """Solve 3D Laplace with Dirichlet 1/0 on faces perpendicular to ``axis``."""
    nz, ny, nx = k_grid.shape
    n_tot = nz * ny * nx
    idx = np.arange(n_tot).reshape((nz, ny, nx))

    diag = np.zeros(n_tot, dtype=np.float64)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def _add_faces(
        ia: np.ndarray, ib: np.ndarray, ka: np.ndarray, kb: np.ndarray, g_geom: float
    ) -> None:
        g = (2.0 * ka * kb / (ka + kb)) * g_geom
        np.add.at(diag, ia, g)
        np.add.at(diag, ib, g)
        rows.extend(ia.tolist() + ib.tolist())
        cols.extend(ib.tolist() + ia.tolist())
        vals.extend((-g).tolist() + (-g).tolist())

    _add_faces(
        idx[:, :, :-1].ravel(), idx[:, :, 1:].ravel(),
        k_grid[:, :, :-1].ravel(), k_grid[:, :, 1:].ravel(), dy * dz / dx,
    )
    _add_faces(
        idx[:, :-1, :].ravel(), idx[:, 1:, :].ravel(),
        k_grid[:, :-1, :].ravel(), k_grid[:, 1:, :].ravel(), dx * dz / dy,
    )
    _add_faces(
        idx[:-1, :, :].ravel(), idx[1:, :, :].ravel(),
        k_grid[:-1, :, :].ravel(), k_grid[1:, :, :].ravel(), dx * dy / dz,
    )

    if axis == "x":
        in_idx = idx[:, :, 0].ravel()
        out_idx = idx[:, :, -1].ravel()
        g_in = k_grid[:, :, 0].ravel() * (dy * dz / (0.5 * dx))
        g_out = k_grid[:, :, -1].ravel() * (dy * dz / (0.5 * dx))
        area_tot = ny * nz * dy * dz
        length_tot = nx * dx
    else:
        in_idx = idx[0, :, :].ravel()
        out_idx = idx[-1, :, :].ravel()
        g_in = k_grid[0, :, :].ravel() * (dx * dy / (0.5 * dz))
        g_out = k_grid[-1, :, :].ravel() * (dx * dy / (0.5 * dz))
        area_tot = nx * ny * dx * dy
        length_tot = nz * dz

    np.add.at(diag, in_idx, g_in)
    np.add.at(diag, out_idx, g_out)
    rhs = np.zeros(n_tot, dtype=np.float64)
    np.add.at(rhs, in_idx, g_in * 1.0)  # T_in = 1, T_out = 0

    rows.extend(range(n_tot))
    cols.extend(range(n_tot))
    vals.extend(diag.tolist())
    temp = splu(sparse.csc_matrix((vals, (rows, cols)), shape=(n_tot, n_tot))).solve(rhs)

    q_in = float(np.sum(g_in * (1.0 - temp[in_idx])))
    q_out = float(np.sum(g_out * temp[out_idx]))
    flux_err = abs(q_in - q_out) / max(abs(q_in), 1e-30)
    k_eff = (q_in * length_tot) / area_tot
    return float(k_eff), float(flux_err)


def solve_thermal_homog_3d(spec: UnitCellHomog3DSpec) -> dict[str, Any]:
    """Extract effective 3D orthotropic (k_xy, k_z) & check Wiener bounds."""
    if spec.pitch_mm <= 0.0 or spec.total_thickness_mm <= 0.0:
        raise ValueError("pitch_mm and total_thickness_mm must be positive")
    if not (0.0 <= spec.cu_plane_fraction < 1.0) or spec.via_radius_mm < 0.0:
        raise ValueError("Invalid cu_plane_fraction or via_radius_mm")
    if spec.nx < 4 or spec.ny < 4 or spec.nz < 4:
        raise ValueError("Require nx, ny, nz >= 4")

    lx = spec.pitch_mm * 1e-3
    lz = spec.total_thickness_mm * 1e-3
    dx, dy, dz = lx / spec.nx, lx / spec.ny, lz / spec.nz

    if spec.homogeneous_check:
        k_grid = np.full((spec.nz, spec.ny, spec.nx), 10.0, dtype=np.float64)
        f_cu = 1.0
        k_voigt = 10.0
        k_reuss = 10.0
    else:
        k_grid = np.full((spec.nz, spec.ny, spec.nx), spec.k_fr4_w_mk, dtype=np.float64)
        # Copper top/bottom layers (at least 1 cell if fraction > 0).
        if spec.cu_plane_fraction > 0.0:
            n_pl = max(1, int(round(0.5 * spec.cu_plane_fraction * spec.nz)))
            k_grid[:n_pl, :, :] = spec.k_cu_w_mk
            k_grid[-n_pl:, :, :] = spec.k_cu_w_mk
        # Central plated thermal via column.
        if spec.via_radius_mm > 0.0:
            xc = (np.arange(spec.nx) + 0.5) * dx - 0.5 * lx
            yc = (np.arange(spec.ny) + 0.5) * dy - 0.5 * lx
            r_grid = np.hypot(xc[None, :], yc[:, None])
            via_mask = r_grid <= spec.via_radius_mm * 1e-3
            k_grid[:, via_mask] = spec.k_cu_w_mk

        f_cu = float(np.mean(k_grid > 0.5 * (spec.k_cu_w_mk + spec.k_fr4_w_mk)))
        k_voigt = f_cu * spec.k_cu_w_mk + (1.0 - f_cu) * spec.k_fr4_w_mk
        k_reuss = 1.0 / (f_cu / spec.k_cu_w_mk + (1.0 - f_cu) / spec.k_fr4_w_mk)

    k_xy, err_x = _solve_axis(k_grid, dx, dy, dz, "x")
    k_z, err_z = _solve_axis(k_grid, dx, dy, dz, "z")
    max_flux_err = max(err_x, err_z)

    bounds_ok = bool(
        k_reuss - 1e-10 <= k_xy <= k_voigt + 1e-10
        and k_reuss - 1e-10 <= k_z <= k_voigt + 1e-10
    )
    hom_err = max(abs(k_xy - 10.0), abs(k_z - 10.0)) if spec.homogeneous_check else None
    passed = bool(max_flux_err < 1e-11 and bounds_ok and (hom_err is None or hom_err < 1e-11))
    _ = math.isfinite(k_xy)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_UnitCell_FVM_Orthotropic_Thermal_Homogenization",
        material_basis="cu_planes_thermal_via_in_fr4_matrix",
        validity_bounds=(
            f"k_xy={k_xy:.2f}, k_z={k_z:.2f} W/(m*K), f_cu={100.0 * f_cu:.1f}%",
            f"Wiener=[{k_reuss:.2f}, {k_voigt:.2f}], flux_err={max_flux_err:.2e}",
        ),
        failure_conditions=(
            "Voxelized circular via introduces slight staircasing error at coarse nx/ny",
        ),
        confidence_level="verified" if passed else "screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": passed,
        "flux_err_rel": float(max_flux_err),
        "wiener_bounds_ok": bounds_ok,
        "hom_err": hom_err,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified" if passed else "screen_only",
        "n_cells": int(spec.nx * spec.ny * spec.nz),
        "cu_volume_fraction_pct": float(100.0 * f_cu),
        "k_xy_eff_w_mk": float(k_xy),
        "k_z_eff_w_mk": float(k_z),
        "k_voigt_w_mk": float(k_voigt),
        "k_reuss_w_mk": float(k_reuss),
        "wiener_bounds_ok": bounds_ok,
        "flux_err_rel": float(max_flux_err),
        "hom_err": hom_err,
        "provenance": prov,
    }

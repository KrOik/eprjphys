"""Reusable vectorized 3D structured orthotropic FVM diffusion operator.

Builds a symmetric positive (semi-)definite 7-point cell-centered finite-volume
diffusion matrix on a structured ``(nz, ny, nx)`` grid with harmonic-mean
inter-cell face conductances and consistent half-cell plus Robin boundary
conductances on the top (``z = nz - 1``) and bottom (``z = 0``) surfaces.
"""

from __future__ import annotations

import numpy as np
from scipy import sparse


def assemble_structured_3d_fvm_diffusion(
    k_xy: np.ndarray,
    k_z: np.ndarray,
    dx: float,
    dy: float,
    dz: float,
    *,
    h_top: float = 0.0,
    h_bot: float = 0.0,
) -> tuple[sparse.csc_matrix, np.ndarray, np.ndarray]:
    """Assemble vectorized 3D FVM diffusion matrix and top/bottom Robin conductances.

    Parameters
    ----------
    k_xy, k_z:
        3D arrays of shape ``(nz, ny, nx)`` containing strictly positive in-plane
        and through-thickness conductivities ``[W/(m*K)]``.
    dx, dy, dz:
        Uniform voxel dimensions ``[m]``.
    h_top, h_bot:
        Convective Robin heat-transfer coefficients ``[W/(m^2*K)]`` on the top
        and bottom faces (``0.0`` selects adiabatic faces).

    Returns
    -------
    mat_csc:
        Sparse CSC matrix of shape ``(n, n)`` with ``n = nx * ny * nz``.
    g_top_2d, g_bot_2d:
        2D boundary conductance arrays of shape ``(ny, nx)`` ``[W/K]``.
    """
    k_xy_arr = np.asarray(k_xy, dtype=np.float64)
    k_z_arr = np.asarray(k_z, dtype=np.float64)
    if k_xy_arr.ndim != 3 or k_z_arr.shape != k_xy_arr.shape:
        raise ValueError("k_xy and k_z must be matching 3D arrays of shape (nz, ny, nx)")
    if min(dx, dy, dz) <= 0.0:
        raise ValueError("Voxel dimensions dx, dy, dz must be strictly positive")
    if h_top < 0.0 or h_bot < 0.0:
        raise ValueError("Convection coefficients h_top, h_bot must be non-negative")

    nz, ny, nx = k_xy_arr.shape
    n = nx * ny * nz
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    rows: list[np.ndarray] = []
    cols: list[np.ndarray] = []
    vals: list[np.ndarray] = []
    diag = np.zeros(n, dtype=np.float64)

    def _add(p: np.ndarray, q: np.ndarray, c: np.ndarray) -> None:
        pf, qf, cf = p.ravel(), q.ravel(), c.ravel()
        rows.extend([pf, qf])
        cols.extend([qf, pf])
        vals.extend([-cf, -cf])
        np.add.at(diag, pf, cf)
        np.add.at(diag, qf, cf)

    if nx > 1:
        khx = 2.0 * k_xy_arr[:, :, :-1] * k_xy_arr[:, :, 1:] / (
            k_xy_arr[:, :, :-1] + k_xy_arr[:, :, 1:]
        )
        _add(idx_grid[:, :, :-1], idx_grid[:, :, 1:], khx * (dy * dz / dx))
    if ny > 1:
        khy = 2.0 * k_xy_arr[:, :-1, :] * k_xy_arr[:, 1:, :] / (
            k_xy_arr[:, :-1, :] + k_xy_arr[:, 1:, :]
        )
        _add(idx_grid[:, :-1, :], idx_grid[:, 1:, :], khy * (dx * dz / dy))
    if nz > 1:
        khz = 2.0 * k_z_arr[:-1, :, :] * k_z_arr[1:, :, :] / (
            k_z_arr[:-1, :, :] + k_z_arr[1:, :, :]
        )
        _add(idx_grid[:-1, :, :], idx_grid[1:, :, :], khz * (dx * dy / dz))

    area_xy = dx * dy
    g_top_2d = (
        area_xy / (1.0 / h_top + 0.5 * dz / k_z_arr[nz - 1, :, :])
        if h_top > 0.0
        else np.zeros((ny, nx), dtype=np.float64)
    )
    g_bot_2d = (
        area_xy / (1.0 / h_bot + 0.5 * dz / k_z_arr[0, :, :])
        if h_bot > 0.0
        else np.zeros((ny, nx), dtype=np.float64)
    )
    if h_top > 0.0:
        np.add.at(diag, idx_grid[nz - 1, :, :].ravel(), g_top_2d.ravel())
    if h_bot > 0.0:
        np.add.at(diag, idx_grid[0, :, :].ravel(), g_bot_2d.ravel())

    all_i = np.arange(n, dtype=np.int64)
    rows.append(all_i)
    cols.append(all_i)
    vals.append(diag)
    mat_csc = sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    )
    return mat_csc, g_top_2d, g_bot_2d

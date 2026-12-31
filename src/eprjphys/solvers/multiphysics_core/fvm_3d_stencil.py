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


def assemble_structured_3d_fvm_conductance(
    g_x: np.ndarray,
    g_y: np.ndarray,
    g_z: np.ndarray,
    *,
    g_top: np.ndarray | None = None,
    g_bot: np.ndarray | None = None,
) -> sparse.csc_matrix:
    """Assemble SPD 3D structured FVM matrix directly from precomputed face conductances.

    Parameters
    ----------
    g_x:
        X-normal inter-cell face conductances of shape ``(nz, ny, max(nx - 1, 0))`` ``[W/K or S]``.
    g_y:
        Y-normal inter-cell face conductances of shape ``(nz, max(ny - 1, 0), nx)`` ``[W/K or S]``.
    g_z:
        Z-normal inter-cell face conductances of shape ``(max(nz - 1, 0), ny, nx)`` ``[W/K or S]``.
    g_top, g_bot:
        Optional 2D boundary conductance arrays of shape ``(ny, nx)`` on ``z = nz - 1``
        and ``z = 0`` faces.

    Returns
    -------
    mat_csc:
        Sparse symmetric positive (semi-)definite CSC matrix of shape ``(n, n)``.
    """
    gx_arr = np.asarray(g_x, dtype=np.float64)
    gy_arr = np.asarray(g_y, dtype=np.float64)
    gz_arr = np.asarray(g_z, dtype=np.float64)
    if gx_arr.ndim != 3 or gy_arr.ndim != 3 or gz_arr.ndim != 3:
        raise ValueError("g_x, g_y, and g_z must all be 3D arrays")

    nz = int(gx_arr.shape[0])
    ny = int(gx_arr.shape[1])
    nx = int(gx_arr.shape[2]) + 1
    if nz < 1 or ny < 1 or nx < 1:
        raise ValueError(f"Invalid grid dimensions inferred from g_x: {(nz, ny, nx)}")
    if gy_arr.shape != (nz, max(ny - 1, 0), nx):
        raise ValueError(
            f"g_y shape {gy_arr.shape} incompatible with grid {(nz, ny, nx)}"
        )
    if gz_arr.shape != (max(nz - 1, 0), ny, nx):
        raise ValueError(
            f"g_z shape {gz_arr.shape} incompatible with grid {(nz, ny, nx)}"
        )

    for arr, label in ((gx_arr, "g_x"), (gy_arr, "g_y"), (gz_arr, "g_z")):
        if arr.size > 0 and (not np.all(np.isfinite(arr)) or float(np.min(arr)) < 0.0):
            raise ValueError(f"{label} must contain finite non-negative conductances")

    n = nx * ny * nz
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny, nx))
    rows: list[np.ndarray] = []
    cols: list[np.ndarray] = []
    vals: list[np.ndarray] = []
    diag_3d = np.zeros((nz, ny, nx), dtype=np.float64)

    def _add_faces(p: np.ndarray, q: np.ndarray, c: np.ndarray) -> None:
        pf = p.ravel()
        qf = q.ravel()
        cf = c.ravel()
        rows.extend([pf, qf])
        cols.extend([qf, pf])
        vals.extend([-cf, -cf])

    if nx > 1 and gx_arr.size > 0:
        _add_faces(idx_grid[:, :, :-1], idx_grid[:, :, 1:], gx_arr)
        diag_3d[:, :, :-1] += gx_arr
        diag_3d[:, :, 1:] += gx_arr
    if ny > 1 and gy_arr.size > 0:
        _add_faces(idx_grid[:, :-1, :], idx_grid[:, 1:, :], gy_arr)
        diag_3d[:, :-1, :] += gy_arr
        diag_3d[:, 1:, :] += gy_arr
    if nz > 1 and gz_arr.size > 0:
        _add_faces(idx_grid[:-1, :, :], idx_grid[1:, :, :], gz_arr)
        diag_3d[:-1, :, :] += gz_arr
        diag_3d[1:, :, :] += gz_arr

    if g_top is not None:
        g_top_arr = np.asarray(g_top, dtype=np.float64)
        if g_top_arr.shape != (ny, nx):
            raise ValueError(f"g_top shape {g_top_arr.shape} must match (ny, nx)={(ny, nx)}")
        if not np.all(np.isfinite(g_top_arr)) or float(np.min(g_top_arr)) < 0.0:
            raise ValueError("g_top must contain finite non-negative conductances")
        diag_3d[nz - 1, :, :] += g_top_arr

    if g_bot is not None:
        g_bot_arr = np.asarray(g_bot, dtype=np.float64)
        if g_bot_arr.shape != (ny, nx):
            raise ValueError(f"g_bot shape {g_bot_arr.shape} must match (ny, nx)={(ny, nx)}")
        if not np.all(np.isfinite(g_bot_arr)) or float(np.min(g_bot_arr)) < 0.0:
            raise ValueError("g_bot must contain finite non-negative conductances")
        diag_3d[0, :, :] += g_bot_arr

    all_i = np.arange(n, dtype=np.int64)
    rows.append(all_i)
    cols.append(all_i)
    vals.append(diag_3d.ravel())
    return sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    )

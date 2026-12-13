"""Passive DC monopole correction on locally intact, rectangular copper sheets."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.sparse import diags, kronsum
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.roi_mesh import CopperGrid


@lru_cache(maxsize=512)
def _radius(
    support: tuple[tuple[int, int, float], ...],
    dx: float,
    dy: float,
    margin: int,
) -> float:
    """Unit sheet, 1 A. Dirichlet far field is the log potential of the same barycentre."""
    r, c, w = np.asarray(support).T
    r, c = r.astype(int) + margin, c.astype(int) + margin
    shape = (int(r.max()) + margin + 1, int(c.max()) + margin + 1)
    if math.prod(shape) > 100_000:
        raise ValueError("Contact exceeds the local self-response budget.")
    y, x = np.indices(shape)
    radial = np.hypot((y - r @ w) * dy, (x - c @ w) * dx)
    ref = math.sqrt(dx * dy)
    potential = -np.log(np.maximum(radial / ref, 1.0)) / (2 * math.pi)
    rhs = np.zeros(shape)
    np.add.at(rhs, (r, c), w)
    rhs[1] += dx / dy * potential[0]
    rhs[-2] += dx / dy * potential[-1]
    rhs[:, 1] += dy / dx * potential[:, 0]
    rhs[:, -2] += dy / dx * potential[:, -1]

    def line(n):
        return diags([-1.0, 2.0, -1.0], [-1, 0, 1], shape=(n - 2, n - 2))

    lap = kronsum(line(shape[1]) * (dy / dx), line(shape[0]) * (dx / dy), format="csc")
    interior = rhs[1:-1, 1:-1]
    potential[1:-1, 1:-1] = spsolve(lap, interior.ravel()).reshape(interior.shape)
    return ref * math.exp(-2 * math.pi * float(w @ potential[r, c]))


def effective_radius_mm(
    row_col: np.ndarray,
    dx_mm: float,
    dy_mm: float | None = None,
    weights: np.ndarray | None = None,
    *,
    margin: int = 32,
) -> float:
    """Numerical self-radius of a normalized current/voltage projection on a full sheet."""
    rc = np.asarray(row_col)
    dy = dx_mm if dy_mm is None else dy_mm
    if (
        rc.ndim != 2
        or rc.shape[1] != 2
        or len(rc) == 0
        or not np.isfinite(rc).all()
        or not np.array_equal(rc, rc.astype(int))
        or not all(math.isfinite(h) and h > 0 for h in (dx_mm, dy))
        or type(margin) is not int
        or margin < 2
    ):
        raise ValueError("Invalid self-response stencil or grid.")
    w = np.ones(len(rc)) / len(rc) if weights is None else np.asarray(weights)
    if (
        w.shape != (len(rc),)
        or np.any(w < 0)
        or not np.isfinite(w).all()
        or abs(w.sum() - 1) > 1e-10
    ):
        raise ValueError("Projection weights must be nonnegative and sum to one.")
    rc = rc.astype(int) - rc.min(axis=0).astype(int)
    signature = tuple(sorted((int(r), int(c), float(v)) for (r, c), v in zip(rc, w, strict=True)))
    return _radius(signature, dx_mm, dy, margin)


@dataclass(frozen=True, slots=True)
class Projection:
    ids: np.ndarray
    weights: np.ndarray
    radius_mm: float
    effective_radius_mm: float

    @property
    def squares(self) -> float:
        """Number of squares not already resolved by the numerical sheet."""
        return math.log(self.effective_radius_mm / self.radius_mm) / (2 * math.pi)


def _weights(x: np.ndarray, y: np.ndarray) -> np.ndarray | None:
    """Minimum-norm first-moment solution, pruning negative weights from the support."""
    if max(abs(x.mean()), abs(y.mean())) < 1e-11:
        return np.ones(len(x)) / len(x)
    a = np.array([np.ones(len(x)), x, y])
    b = np.array([1.0, 0.0, 0.0])
    support = np.arange(len(x))
    while len(support):
        w = np.linalg.lstsq(a[:, support], b, rcond=None)[0]
        if w.min() >= -1e-12:
            out = np.zeros(len(x))
            out[support] = np.maximum(w, 0)
            if np.max(abs(a @ out - b)) < 1e-10:
                return out / out.sum()
            break
        support = np.delete(support, w.argmin())
    return None


class ContactSheet:
    """Do not extrapolate the infinite-sheet Green function across a split or cut cell."""

    def __init__(self, grid: CopperGrid) -> None:
        self.grid = grid
        self.full = np.full(grid.shape, -1, dtype=np.int64)
        self.full[tuple(grid.coords.T)] = np.arange(len(grid.coords))
        if grid.cut:
            self.full[tuple(grid.coords[list(grid.cut)].T)] = -1

    def project(
        self, layer: int, x: float, y: float, radius: float, initial: np.ndarray | None = None
    ) -> Projection | None:
        grid = self.grid
        if not (math.isfinite(radius) and radius > 0):
            raise ValueError("Invalid physical contact radius.")

        def _fit(ids: np.ndarray) -> Projection | None:
            if not len(ids):
                return None
            rc = grid.coords[ids, 1:]
            w = _weights((grid.xs[rc[:, 1]] - x) / grid.dx, (grid.ys[rc[:, 0]] - y) / grid.dy)
            if w is None:
                return None
            eff = effective_radius_mm(rc, grid.dx, grid.dy, w)
            if eff > radius * (1.0 + 1e-9):
                # Use exactly this same w for injection, readback and power projection.
                return Projection(ids, w, radius, eff)
            return None

        h = max(grid.dx, grid.dy)
        intact: list[tuple[np.ndarray, np.ndarray, np.ndarray, float]] = []
        for k in range(3):
            if k == 0:
                if initial is None:
                    continue
                ids = np.unique(initial)
                if any(i in grid.cut for i in ids):
                    return None
            else:
                reach = radius + k * h
                if (
                    min(
                        x - grid.x0,
                        grid.x0 + len(grid.xs) * grid.dx - x,
                        y - grid.y0,
                        grid.y0 + len(grid.ys) * grid.dy - y,
                    )
                    < reach - 0.5 * h - 1e-10
                ):
                    break
                r = np.flatnonzero(abs(grid.ys - y) <= reach + 1e-10)
                c = np.flatnonzero(abs(grid.xs - x) <= reach + 1e-10)
                if len(r) * len(c) > 8192:
                    raise ValueError("Contact stencil exceeds the projection budget.")
                dist = np.hypot(grid.ys[r, None] - y, grid.xs[c] - x)
                ids = self.full[layer][np.ix_(r, c)][dist <= reach + 1e-10]
                if np.any(ids < 0):
                    break
                intact.append((r, c, dist, reach))
            if (p := _fit(ids)) is not None:
                return p
        # When h << radius, a filled disk shrinks self-radius by exp(-1/4); project onto
        # the outer rim inside an already-verified intact copper disk instead.
        for r, c, dist, reach in intact:
            rim = (dist >= radius - 1e-10) & (dist <= reach + 1e-10)
            if (p := _fit(self.full[layer][np.ix_(r, c)][rim])) is not None:
                return p
        return None

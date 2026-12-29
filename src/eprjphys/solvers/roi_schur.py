"""Joint conservative Schur replacement and load-adjoint selection.

Only the small interface is dense. The coarse solver is shared by the primal, adjoint
and batched flexibility columns; the full board is never refined or re-factored
to apply the correction. Voltages here are shifted by the highest source voltage.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from scipy.linalg import block_diag
from scipy.sparse import bmat, csr_matrix
from scipy.sparse.linalg import splu

from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.solvers.dc_types import CoupledRoiConfig
from eprjphys.solvers.parallel_linalg import ParallelSpdSolver, rhs_block_size, solve_multi_rhs
from eprjphys.solvers.roi_mesh import Window, build_traces, merge_windows
from eprjphys.solvers.roi_network import Network, Operator

if TYPE_CHECKING:
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel


def _factor(matrix):
    try:
        return splu(matrix.tocsc())
    except RuntimeError as exc:
        raise ValueError("Unanchored copper component or dependent interface constraint.") from exc


class CoarseSolve:
    @staticmethod
    def uses_cache(net: Network) -> bool:
        return current_performance_budget() is not None and np.count_nonzero(net.free) >= 4_000

    def __init__(self, op: Operator, *, cache: ParallelSpdSolver | None = None):
        self.op = op
        net = op.network
        self.free = free = net.free
        self.voltage = net.fixed.copy()
        self.lookup = np.full(len(free), -1, dtype=np.int64)
        self.lookup[free] = np.arange(free.sum())
        # The reciprocal coarse operator is SPD. On large performance-mode jobs
        # share a hierarchy for all columns instead of forcing a fill-heavy LU.
        matrix = op.matrix[free][:, free]
        use_cache = self.uses_cache(net)
        if use_cache:
            # Sparse products often arrive unsorted. Normalize once so all
            # streamed columns can reuse the very same immutable operator.
            matrix.sum_duplicates()
        self._matrix = matrix if use_cache else None
        self._cache = (cache or ParallelSpdSolver(track_stage=False)) if use_cache else None
        self.factor = None if use_cache else _factor(matrix)
        rhs = net.load[free] - op.matrix[free][:, ~free] @ self.voltage[~free]
        self.voltage[free] = self._solve(rhs)
        self.backend = self._cache.last_method if use_cache else "lu"
        if self.backend == "spsolve":
            self.backend = "lu"
        if not np.isfinite(self.voltage).all():
            raise ValueError("Non-finite DC solution.")

    def _solve(self, rhs, *, adjoint=False):
        if self.factor is not None:
            return self.factor.solve(rhs, trans="T" if adjoint else "N")
        # A.T = A; a different excitation should start cold.
        sol, _, _ = self._cache.solve(
            self._matrix, rhs, x0=np.zeros_like(rhs), immutable_operator=True
        )
        return sol

    def adjoint(self) -> np.ndarray:
        load = self.op.network.load
        total = -float(load.sum())
        if abs(total) < 1e-15:
            raise ValueError("Automatic ROI requires nonzero net load current.")
        z = np.zeros_like(load)
        z[self.free] = self._solve(load[self.free] / total, adjoint=True)
        return z

    def correct(
        self, interface: np.ndarray, delta: np.ndarray, residual: np.ndarray
    ) -> tuple[np.ndarray, float]:
        """Batched Z = E A^-1 E.T. Duplicate trace IDs remain power conjugate."""
        m = len(interface)
        if not m:
            return self.voltage.copy(), 0.0
        idx = self.lookup[interface]
        if np.any(idx < 0):
            raise ValueError("Interface must consist of free traces.")
        n = int(self.free.sum())
        z = np.empty((m, m))
        width = rhs_block_size(n)
        for a in range(0, m, width):
            b = min(a + width, m)
            rhs = np.zeros((n, b - a), order="F")
            rhs[idx[a:b], np.arange(b - a)] = 1.0
            z[:, a:b] = solve_multi_rhs(
                self._matrix, rhs, cache=self._cache, factor=self.factor, immutable_operator=True
            )[idx]
        correction = np.linalg.solve(np.eye(m) + delta @ z, residual)
        rhs = np.bincount(idx, weights=correction, minlength=n)
        updated = self.voltage.copy()
        updated[self.free] += self._solve(rhs)
        mismatch = correction + delta @ (updated[interface] - self.voltage[interface]) - residual
        return updated, float(np.max(abs(mismatch), initial=0.0))


class LocalResponse:
    """K v = f + C.T q, C v = lambda. q enters the subdomain. No diagonal leakage."""

    def __init__(self, matrix, fixed, load, mean):
        self.free = free = np.isnan(fixed)
        self.fixed = fixed
        self.m = mean.shape[0]
        self.n = int(free.sum())
        c = mean[:, free]
        self.rhs = np.r_[
            load[free] - matrix[free][:, ~free] @ fixed[~free], -mean[:, ~free] @ fixed[~free]
        ]
        k = matrix[free][:, free]
        # Conductances are typically kS, whereas C is dimensionless. Balance
        # the KKT rows/columns before pivoting and unscale the dual current.
        self.scale = float(np.median(k.diagonal())) if self.m and self.n else 1.0
        c = c * self.scale
        system = bmat([[k, -c.T], [c, None]], format="csc") if self.m else k
        self.factor = _factor(system) if self.n + self.m else None

    def solve(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        voltage = self.fixed.copy()
        rhs = self.rhs.copy()
        rhs[self.n :] = self.scale * (rhs[self.n :] + values)
        sol = self.factor.solve(rhs) if self.factor else rhs
        voltage[self.free] = sol[: self.n]
        return voltage, self.scale * sol[self.n :]

    def stiffness(self) -> np.ndarray:
        s = np.empty((self.m, self.m))
        width = rhs_block_size(len(self.rhs))
        for a in range(0, self.m, width):
            b = min(a + width, self.m)
            rhs = np.zeros((len(self.rhs), b - a), order="F")
            rhs[self.n + np.arange(a, b), np.arange(b - a)] = self.scale
            # This KKT matrix is not SPD. Reuse the pivoted LU, never run CG on it.
            response = solve_multi_rhs(None, rhs, factor=self.factor)
            s[:, a:b] = self.scale * response[self.n :]
        return s


@dataclass(slots=True)
class Patch:
    window: Window
    interface: np.ndarray
    rows: np.ndarray
    interior: np.ndarray
    fine: Network

    @classmethod
    def build(
        cls,
        model: CachedDCIRModel,
        coarse: Network,
        window: Window,
        factor: int,
        max_interface: int,
    ) -> Patch:
        inside = window.contains(coarse.grid.coords)
        interface, boundary = coarse.mesh.interface(inside)
        if len(interface) > max_interface:
            raise ValueError("Joint Schur interface exceeds max_interface_dofs.")
        via_ids = [idx for idx, w in coarse.via_support.items() if window.overlaps(w)]
        grid = coarse.grid.refine(model, window, factor, via_ids)
        fine = Network(model, build_traces(grid, boundary), coarse.calibration, coarse)
        rows = inside[coarse.owner]
        internal = np.zeros(coarse.n_dofs, dtype=bool)
        touched = coarse.diff[rows].indices
        internal[touched] = True
        internal[: coarse.n] = inside
        internal[interface] = False
        counts = np.bincount(touched, minlength=coarse.n_dofs)
        if np.any(internal & (counts != coarse.incidence_count)):
            raise ValueError("Contact straddles a subdomain boundary; expand the ROI.")
        return cls(window, interface, rows, internal, fine)

    def coarse_response(self, op: Operator) -> LocalResponse:
        net = op.network
        ids = np.r_[np.flatnonzero(self.interior), self.interface]
        d = net.diff[self.rows][:, ids]
        matrix = (d.T @ op.metric[self.rows][:, self.rows] @ d).tocsr()
        m = len(self.interface)
        mean = csr_matrix(
            (np.ones(m), np.arange(len(ids) - m, len(ids)), np.arange(m + 1)), shape=(m, len(ids))
        )
        return LocalResponse(matrix, net.fixed[ids], net.load[ids], mean)


@dataclass(slots=True)
class FineState:
    patch: Patch
    op: Operator
    voltage: np.ndarray
    current: np.ndarray


def solve_patches(
    base: CoarseSolve, patches: list[Patch], temperature: np.ndarray, sheet: np.ndarray
) -> tuple[np.ndarray, list[FineState], float]:
    if not patches:
        return base.voltage, [], 0.0
    changes, forces, local = [], [], []
    for p in patches:
        op = p.fine.evaluate(temperature, sheet)
        old = p.coarse_response(base.op)
        new = LocalResponse(op.matrix, p.fine.fixed, p.fine.load, p.fine.mean)
        boundary = base.voltage[p.interface]
        changes.append(new.stiffness() - old.stiffness())
        # Includes the affine source/load part even for a loaded and/or grounded ROI.
        forces.append(old.solve(boundary)[1] - new.solve(boundary)[1])
        local.append((op, new))
    interface = np.concatenate([p.interface for p in patches])
    voltage, mismatch = base.correct(interface, block_diag(*changes), np.concatenate(forces))
    states = []
    for p, (op, response) in zip(patches, local, strict=True):
        v, q = response.solve(voltage[p.interface])
        states.append(FineState(p, op, v, q))
    return voltage, states, mismatch


def _candidate_windows(net, coarse, adjoint, cfg):
    """Prioritize high-energy geometrical changes, never use algebraic KCL as an eta."""
    grid = net.grid

    def energy(field):
        dv, currents = coarse.op.currents(field)
        return np.bincount(net.owner, weights=dv * currents, minlength=net.n)

    # Bound the local primal/dual pairing by the product of energy norms.
    # A strong parasitic source-to-source current need not affect any load.
    priority_score = np.sqrt(np.maximum(energy(coarse.voltage) * energy(adjoint), 0.0))
    # Only a geometric or boundary change can alter an affine interior stencil.
    # Include irregular topology in masks too, e.g. a one-cell step in a copper rail.
    degree = np.bincount(net.mesh.owner, minlength=net.n)
    special = degree != 4
    special[list(grid.cut)] = True
    for barrel in net.barrels:
        special[barrel.u] = True
        special[barrel.v] = True
    active = np.flatnonzero(special)
    priority: dict[tuple[int, int], float] = {}
    for i in active:
        _, row, col = grid.coords[i]
        if priority_score[i] > 0:
            key = (int(row), int(col))
            priority[key] = priority.get(key, 0.0) + float(priority_score[i])

    ports = np.zeros(net.n_dofs, dtype=bool)
    for p in net.electrodes:
        ports[p.ids] = True
    for c in net.contacts:
        if c.via_index is None:
            ports[c.projection.ids] = True
    seen = set()
    for r, c in sorted(priority, key=lambda rc: (-priority[rc], rc)):
        w = merge_windows([Window(r, c, r + 1, c + 1)], net.footprints)[0]
        if w in seen or w.cells * grid.layer_count * 4 > cfg.max_fine_cells:
            continue
        # The target derivative is a pure boundary flux only outside electrode supports.
        if np.any(ports[: net.n] & w.contains(grid.coords)):
            continue
        seen.add(w)
        yield r, c, w, priority[r, c]
        if len(seen) >= cfg.max_probes:
            break


def _expand_necks(
    net: Network,
    windows: list[Window],
    scores: dict[tuple[int, int], float],
    cfg: CoupledRoiConfig,
) -> list[Window]:
    """Keep consecutive high-energy cut cells and their spreading regions together."""
    if not windows or not scores:
        return windows
    grid = net.grid
    # A straight narrow strip has almost zero local flux defect. Its shoulders
    # trigger refinement, but cutting the interface through the strip leaves
    # the coarse spreading resistance in series with the refined shoulder.
    threshold = 0.25 * max(scores.values())
    hot = np.zeros(net.n, dtype=bool)
    for i in grid.cut:
        _, r, c = grid.coords[i]
        hot[i] = scores.get((r, c), 0.0) >= threshold
    # Only follow physical openings, never adjacent islands or different layers.
    a, b = net.mesh.openings[:2]
    links = np.flatnonzero(hot[a] & hot[b])
    if not len(links):
        return windows
    expanded = windows.copy()
    for node in np.unique(np.r_[a[links], b[links]]):
        _, r, c = map(int, grid.coords[node])
        rim = Window(
            max(0, r - 1), max(0, c - 1), min(len(grid.ys), r + 2), min(len(grid.xs), c + 2)
        )
        expanded.append(rim)
    joined = [
        w
        for w in merge_windows(expanded, net.footprints)
        if any(w.overlaps(seed) for seed in windows)
    ]
    if sum(w.cells for w in joined) * grid.layer_count * cfg.factor**2 > cfg.max_fine_cells:
        return windows
    interface_size = 0
    for w in joined:
        inside = w.contains(grid.coords)
        interface_size += np.count_nonzero(inside[a] != inside[b])
        if interface_size > cfg.max_interface_dofs:
            return windows
    return joined


def choose_patches(
    model: CachedDCIRModel,
    base: CoarseSolve,
    cfg: CoupledRoiConfig,
    temperature: np.ndarray,
    sheet: np.ndarray,
) -> tuple[list[Patch], int, tuple[tuple[int, int, float], ...]]:
    net = base.op.network
    grid = net.grid
    probes = 0
    indicators = []
    if cfg.rois is not None:
        windows = [grid.snap(roi) for roi in cfg.rois]
    else:
        z = base.adjoint()
        _, currents = base.op.currents(base.voltage)
        floor = max(cfg.min_eta_v, 1e-11 * float(np.max(abs(base.voltage))))
        scores = {}
        for r, c, w, score in _candidate_windows(net, base, z, cfg):
            scores[r, c] = score
            probe = Patch.build(model, net, w, 2, cfg.max_interface_dofs)
            idx = probe.interface
            if not len(idx):
                continue
            fine = probe.fine
            op = fine.evaluate(temperature, sheet)
            response = LocalResponse(op.matrix, fine.fixed, fine.load, fine.mean)
            _, q_fine = response.solve(base.voltage[idx])
            q_old = net.diff[probe.rows][:, idx].T @ currents[probe.rows]
            probes += 1
            eta = abs(float(z[idx] @ (q_old - q_fine)))
            if not math.isfinite(eta):
                raise ValueError("Non-finite dual indicator.")
            if eta > floor:
                indicators.append((r, c, eta))
        indicators.sort(key=lambda item: (-item[2], item[:2]))
        halo = cfg.halo_cells
        windows = [
            Window(
                max(0, r - halo),
                max(0, c - halo),
                min(len(grid.ys), r + 1 + halo),
                min(len(grid.xs), c + 1 + halo),
            )
            for r, c, _ in indicators[: cfg.max_rois]
        ]
        windows = _expand_necks(net, windows, scores, cfg)
    windows = merge_windows(windows, net.footprints)
    if sum(w.cells for w in windows) * grid.layer_count * cfg.factor**2 > cfg.max_fine_cells:
        raise ValueError("Expanded joint ROI exceeds max_fine_cells.")
    patches = []
    budget = cfg.max_interface_dofs
    for w in windows:
        patch = Patch.build(model, net, w, cfg.factor, budget)
        patches.append(patch)
        budget -= len(patch.interface)
    return patches, probes, tuple(indicators)

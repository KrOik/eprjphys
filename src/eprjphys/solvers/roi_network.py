"""Temperature-independent assembly of a trace network and its physical DC contacts.

D maps potentials to half-face/contact voltage differences. The channel metric is
block diagonal: one mimetic block per copper piece and scalar conductances for
barrels and contacts. The same D, D.T and metric are used for solution and audit.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from scipy.sparse import block_diag, csr_matrix, diags, vstack

from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.dc_contacts import ContactSheet, Projection
from eprjphys.solvers.dc_types import ContactCalibration, TerminalSpec
from eprjphys.solvers.mesh_25d import NodeSet
from eprjphys.solvers.mesh_geometry import terminal_geometry
from eprjphys.solvers.roi_mesh import CopperGrid, TraceMesh, Window

if TYPE_CHECKING:
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel


@dataclass(slots=True)
class Electrode:
    term: TerminalSpec
    ids: np.ndarray
    weights: np.ndarray
    source: bool
    calibrated: bool = False


@dataclass(slots=True)
class Barrel:
    via_index: int
    top: int
    bottom: int
    rows: slice
    r20: float
    u: np.ndarray
    v: np.ndarray


@dataclass(slots=True)
class Contact:
    row: int
    via_index: int | None
    projection: Projection


@dataclass(slots=True)
class Operator:
    network: Network
    metric: csr_matrix
    matrix: csr_matrix
    segment_r: list[float]

    def currents(self, voltage: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        drops = self.network.diff @ voltage
        return drops, self.metric @ drops


def _envelope(coords: np.ndarray) -> Window:
    lo = coords[:, 1:].min(axis=0)
    hi = coords[:, 1:].max(axis=0) + 1
    return Window(int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1]))


def _child_distribution(grid: CopperGrid, nodes: list[int], geometry) -> np.ndarray:
    """Preserve each parent load share. Resolve geometric footprints inside the parent."""
    if len(nodes) == 1:
        return np.ones(1)
    if geometry is None and not grid.cut:
        return np.full(len(nodes), 1 / len(nodes))
    polygons = [grid.polygon(i) for i in nodes]
    if geometry is None:
        weights = np.array([p.area for p in polygons])
    else:
        weights = np.array([p.intersection(geometry).area for p in polygons])
        if not weights.sum():
            dist = np.array([p.distance(geometry) for p in polygons])
            weights = (dist <= dist.min() + 1e-10).astype(float)
    return weights / weights.sum()


def _electrodes(model: CachedDCIRModel, grid: CopperGrid) -> list[Electrode]:
    descendants = defaultdict(list)
    for i, parent in enumerate(grid.parent):
        descendants[parent].append(i)
    out = []
    for source, terms in (
        (True, model.source_terms),
        (False, [t for t, _, _ in model.active_sink_entries]),
    ):
        for term in terms:
            layer = model.layer_names.index(term.layer)
            parents, weights = model.terminal_nodes(term, layer)
            geom = None if isinstance(term.region, NodeSet) else terminal_geometry(term.region)
            ids, coeff = [], []
            for parent, share in zip(parents, weights, strict=True):
                if parent not in descendants:
                    continue
                children = descendants[parent]
                mask = _child_distribution(grid, children, geom)
                for node, part in zip(children, mask, strict=True):
                    if part > 0:
                        ids.append(node)
                        coeff.append(share * part)
            if ids:
                out.append(Electrode(term, np.asarray(ids), np.asarray(coeff), source))
    return out


class Network:
    """One entire active coarse grid, or one aligned, multi-layer subdomain."""

    def __init__(
        self,
        model: CachedDCIRModel,
        mesh: TraceMesh,
        calibration: ContactCalibration | None,
        baseline: Network | None = None,
    ):
        self.mesh = mesh
        self.grid = grid = mesh.grid
        self.n = len(grid.coords)
        self.n_plane = len(mesh.owner)
        self.n_dofs = mesh.mean.shape[1]
        self.calibration = calibration
        self.contact_sheet = ContactSheet(grid) if calibration else None
        self.contacts: list[Contact] = []
        self.barrels: list[Barrel] = []
        self.footprints: list[Window] = []
        self.via_support: dict[int, Window] = {}
        self.fallback: list[int] = []  # owner nodes of native contacts
        self.calibrated_vias: set[int] = set()
        self.electrodes = _electrodes(model, grid)
        self._extra: list[tuple[np.ndarray, np.ndarray]] = []
        self._extra_owner: list[int] = []
        self._heat_rows: list[int] = []
        self._heat_nodes: list[int] = []
        self._heat_cols: list[int] = []
        self._heat_weights: list[float] = []
        for idx in grid.vias:
            self._via(idx, baseline)

        fixed, sinks = {}, []
        for port in self.electrodes:
            self._terminal(port, baseline)
            if port.source:
                for idx in port.ids:
                    value = float(port.term.voltage_v) - model.v_ref
                    if idx in fixed and fixed[idx] != value:
                        raise ValueError("Conflicting source voltages.")
                    fixed[idx] = value
            else:
                sinks.append(port)
        self.fixed = np.full(self.n_dofs, np.nan)
        if fixed:
            self.fixed[list(fixed)] = list(fixed.values())
        self.load = np.zeros(self.n_dofs)
        for port in sinks:
            np.add.at(
                self.load,
                port.ids,
                -float(port.term.current_a) * model.current_scale * port.weights,
            )
        if np.any(self.load[np.isfinite(self.fixed)]):
            raise ValueError("Load overlaps a fixed voltage.")
        self.free = np.isnan(self.fixed)
        self.owner = np.concatenate([mesh.owner, np.asarray(self._extra_owner, dtype=int)])
        plane = csr_matrix(
            (
                np.tile([-1.0, 1.0], self.n_plane),
                np.column_stack((mesh.owner, mesh.trace)).ravel(),
                np.arange(0, 2 * self.n_plane + 1, 2),
            ),
            shape=(self.n_plane, self.n_dofs),
        )
        if self._extra:
            ids, weights = zip(*self._extra, strict=True)
            ptr = np.cumsum([0] + [len(a) for a in ids])
            extra = csr_matrix(
                (np.concatenate(weights), np.concatenate(ids), ptr), shape=(len(ids), self.n_dofs)
            )
            self.diff = vstack([plane, extra], format="csr")
        else:
            self.diff = plane
        self.incidence_count = np.bincount(self.diff.indices, minlength=self.n_dofs)
        self.mean = mesh.mean.copy()
        self.mean.resize((mesh.mean.shape[0], self.n_dofs))
        self.heat = csr_matrix(
            (self._heat_weights, (self._heat_rows, self._heat_cols)),
            shape=(int(np.prod(grid.shape)), len(self._extra)),
        )
        # Keep copper fragments distinct even when several share a raster cell.
        # The last row represents barrel heat on layers without a copper landing.
        self.node_heat = csr_matrix(
            (self._heat_weights, (self._heat_nodes, self._heat_cols)),
            shape=(self.n + 1, len(self._extra)),
        )
        self._heat_nodes.clear()
        self._extra.clear()
        self._extra_owner.clear()
        self._heat_rows.clear()
        self._heat_cols.clear()
        self._heat_weights.clear()
        self.contact_sheet = None

    def _new_node(self) -> int:
        self.n_dofs += 1
        return self.n_dofs - 1

    def _stamp(self, ids, weights, owner) -> int:
        i = self.n_plane + len(self._extra)
        self._extra.append((np.asarray(ids), np.asarray(weights)))
        self._extra_owner.append(owner)
        return i

    def _deposit(self, row, nodes, weights, layers=None, footprints=None):
        layer, r, c = self.grid.coords[nodes].T
        subs = [layer] if layers is None else layers
        for k in subs:
            if layers is None:
                self._heat_nodes.extend(nodes)
            else:
                self._heat_nodes.extend(
                    node if k == z else footprints.get((k, y, x), self.n)
                    for node, z, y, x in zip(nodes, layer, r, c, strict=True)
                )
            self._heat_rows.extend(np.ravel_multi_index((k, r, c), self.grid.shape))
            self._heat_cols.extend([row - self.n_plane] * len(nodes))
            self._heat_weights.extend(weights / len(subs))

    def _contact(self, p: Projection, via: int | None) -> int:
        wall = self._new_node()
        row = self._stamp(np.r_[wall, p.ids], np.r_[1.0, -p.weights], p.ids[0])
        self.contacts.append(Contact(row, via, p))
        self._deposit(row, p.ids, p.weights)
        return wall

    def _unsupported(self, owner: int, previously_calibrated: bool):
        if previously_calibrated or self.calibration.strict:
            raise ValueError(
                "Contact requires an intact copper sheet and passive centred "
                "projection. Enlarge the ROI or resolve the physical rim."
            )
        self.fallback.append(owner)

    def _terminal(self, port: Electrode, baseline: Network | None) -> None:
        if not self.calibration or self.calibration.port_radius_mm is None:
            return
        previous = baseline and any(
            p.term is port.term and p.calibrated for p in baseline.electrodes
        )
        if baseline is not None and not previous:
            # A native electrode may straddle a cut. Count its fallback only
            # in the subdomain containing the original representative node.
            parent = next(p.ids[0] for p in baseline.electrodes if p.term is port.term)
            reps = port.ids[self.grid.parent[port.ids] == baseline.grid.parent[parent]]
            if len(reps):
                self.fallback.append(reps[0])
            return
        geometry = (
            None if isinstance(port.term.region, NodeSet) else terminal_geometry(port.term.region)
        )
        projection = None
        if geometry is not None and not geometry.is_empty:
            center = geometry.centroid
            projection = self.contact_sheet.project(
                int(self.grid.coords[port.ids[0], 0]),
                center.x,
                center.y,
                self.calibration.port_radius_mm,
            )
        if projection is None:
            self._unsupported(port.ids[0], bool(previous))
            return
        support = np.r_[port.ids, projection.ids]
        self.footprints.append(_envelope(self.grid.coords[support]))
        port.ids = np.array([self._contact(projection, None)])
        port.weights = np.ones(1)
        port.calibrated = True

    def _via(self, idx: int, baseline: Network | None) -> None:
        meta = self.grid.vias[idx]
        via = meta.via
        support = defaultdict(list)
        for s in meta.segments:
            support[s.l_a].extend(s.u_cells)
            support[s.l_b].extend(s.v_cells)
        nodes = [np.unique(ids) for ids in support.values()]
        walls = {}
        if self.calibration and self.calibration.vias:
            previously = baseline and idx in baseline.calibrated_vias
            projections = {}
            if baseline is None or previously:
                for layer, ids in support.items():
                    p = self.contact_sheet.project(
                        layer, via.x_mm, via.y_mm, via.drill_mm / 2, np.asarray(ids)
                    )
                    if p is None:
                        break
                    projections[layer] = p
            if len(projections) == len(support):
                for layer, p in projections.items():
                    walls[layer] = self._contact(p, idx)
                    nodes.append(p.ids)
                self.calibrated_vias.add(idx)
            else:
                self._unsupported(nodes[0][0], bool(previously))
        # Include every cell intersecting the physical pad, not just the old centroid.
        radius = max(via.pad_mm, via.drill_mm) * 0.5
        g = self.grid
        rr = np.flatnonzero(abs(g.ys - via.y_mm) <= radius + g.dy / 2 + 1e-10)
        cc = np.flatnonzero(abs(g.xs - via.x_mm) <= radius + g.dx / 2 + 1e-10)
        footprint = _envelope(g.coords[np.concatenate(nodes)])
        if len(rr) and len(cc):
            footprint = footprint.union(
                Window(int(rr[0]), int(cc[0]), int(rr[-1] + 1), int(cc[-1] + 1))
            )
        self.via_support[idx] = footprint
        self.footprints.append(footprint)
        landings = {tuple(g.coords[node]): node for ids in nodes for node in ids}

        for s in meta.segments:
            start = self.n_plane + len(self._extra)
            if walls:
                row = self._stamp([walls[s.l_a], walls[s.l_b]], [1.0, -1.0], s.u_cells[0])
                for layer in (s.l_a, s.l_b):
                    p = projections[layer]
                    self._deposit(row, p.ids, 0.5 * p.weights, s.traversed_layers, landings)
            else:
                for u, v in zip(s.u_cells, s.v_cells, strict=True):
                    row = self._stamp([u, v], [1.0, -1.0], u)
                    self._deposit(
                        row, np.array([u, v]), np.array([0.5, 0.5]), s.traversed_layers, landings
                    )
            self.barrels.append(
                Barrel(idx, s.l_a, s.l_b, slice(start, row + 1), s.r_seg_20c, s.u_cells, s.v_cells)
            )

    def evaluate(self, temperature: np.ndarray, sheet: np.ndarray) -> Operator:
        """Update all stamps using the same parent temperature as the thermal projection."""
        local_t = temperature[self.grid.parent]
        local_g = sheet[self.grid.parent]
        plane = self.mesh.unit.multiply(local_g[self.mesh.owner, None])
        segment_r = []
        if len(self.owner) == self.n_plane:
            metric = plane.tocsr()
        else:
            extra = np.zeros(len(self.owner))
            for b in self.barrels:
                t = 0.5 * np.mean(local_t[b.u] + local_t[b.v])
                r = b.r20 * (1 + CU_ALPHA_20C * (t - 20.0))
                if not np.isfinite(r) or r <= 0:
                    raise ValueError("Invalid via resistance.")
                segment_r.append(float(r))
                extra[b.rows] = 1 / (r * (b.rows.stop - b.rows.start))
            for contact in self.contacts:
                p = contact.projection
                rc = p.squares * float(p.weights @ (1.0 / local_g[p.ids]))
                extra[contact.row] = 1.0 / rc
            metric = block_diag([plane, diags(extra[self.n_plane :])], format="csr")
        matrix = (self.diff.T @ metric @ self.diff).tocsr()
        return Operator(self, metric, matrix, segment_r)

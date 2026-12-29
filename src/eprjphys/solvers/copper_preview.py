"""Local finite-volume edits on an immutable copper lattice."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from eprjphys.core.ir import TraceSegment
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.gnd_field_assembly import (
    build_trace_mutual_stencils,
    sheet_admittances,
)
from eprjphys.solvers.mesh_geometry import (
    WIDTH_SCALED_TRACE_CELLS,
    rasterize_rects_and_disks_and_traces,
    sub_cell_copper_fraction,
    trace_to_polygon,
)
from eprjphys.solvers.raster_ops import rasterize_traces_supercover_batch
from eprjphys.solvers.return_planes import EPS_0, SheetCoupling


@dataclass(frozen=True, slots=True)
class CopperCellEdit:
    """Absolute in-plane width factor at a point. Empty cells become new copper."""

    layer: str
    x_mm: float
    y_mm: float
    scale: float = 1.0


def _trace_cells(mesh, trace: TraceSegment, width: float):
    """Rasterize only the edited bounding box with the production width law."""
    if not math.isfinite(width) or not 0 < trace.width_mm <= width:
        raise ValueError("Specify a finite widened trace.")
    if width == trace.width_mm:
        return {}
    dx, dy = mesh.dx_mm, mesh.dy_mm
    layer = mesh.layer_names.index(trace.layer)
    x, y = mesh.x_coords_mm, mesh.y_coords_mm
    changed = replace(trace, width_mm=width)
    outline = trace_to_polygon(changed)
    left, bottom, right, top = outline.bounds
    if (
        left < x[0] - dx / 2
        or right > x[-1] + dx / 2
        or bottom < y[0] - dy / 2
        or top > y[-1] + dy / 2
    ):
        raise RebuildRequiredError("Widening extends beyond the study lattice.")
    c0, c1 = np.searchsorted(x, (left - dx, right + dx))
    r0, r1 = np.searchsorted(y, (bottom - dy, top + dy))
    xs, ys = x[c0:c1], y[r0:r1]
    # Match the round-trace lattice path. Polygon edge hits would change the
    # number of cells sharing the centreline conductance at grid corners.
    segments = np.array([[*trace.start_mm, *trace.end_mm, width]], dtype=float)
    mask = np.zeros((len(ys), len(xs)), dtype=bool)
    rasterize_rects_and_disks_and_traces(None, None, segments, mask, xs, ys, dx, dy)
    rasterize_traces_supercover_batch([changed], mask, xs, ys, dx, dy)
    factors = None
    if width < WIDTH_SCALED_TRACE_CELLS * min(dx, dy):
        factors = sub_cell_copper_fraction(mask[None], [segments], [[]], xs, ys, dx, dy)
    result = {}
    for r, c in zip(*np.nonzero(mask), strict=True):
        pos = layer, r0 + r, c0 + c
        scale = 1.0 if factors is None else float(factors[0, r, c])
        if mesh.copper_mask[pos]:
            old = 1.0 if mesh.conductance_scale is None else mesh.conductance_scale[pos]
            # A pour or pad at a junction can dominate the trace.
            if scale <= old and factors is not None:
                continue
        result[pos] = scale
    return result


@dataclass(slots=True)
class CopperStencil:
    # Coordinates of affected x/y faces, with each endpoint in lattice order.
    faces: list[tuple[tuple, tuple, float, float]]
    added: dict[tuple, int]

    @classmethod
    def build(
        cls,
        mesh,
        net: str,
        cells: Sequence[CopperCellEdit],
        widths: Mapping[TraceSegment, float] | None,
    ):
        changes = {}
        for trace, width in (widths or {}).items():
            if trace.net != net or trace.layer not in mesh.layer_names:
                raise RebuildRequiredError("Trace belongs to another layer or net.")
            for pos, scale in _trace_cells(mesh, trace, width).items():
                changes[pos] = max(changes.get(pos, 0), scale)
        _, ny, nx = mesh.copper_mask.shape
        for cell in cells:
            if not all(map(math.isfinite, (cell.x_mm, cell.y_mm, cell.scale))) or cell.scale <= 0:
                raise ValueError("Copper cells require finite coordinates and positive scale.")
            c = math.floor((cell.x_mm - mesh.x_coords_mm[0]) / mesh.dx_mm + 0.5)
            r = math.floor((cell.y_mm - mesh.y_coords_mm[0]) / mesh.dy_mm + 0.5)
            if cell.layer not in mesh.layer_names or not (0 <= r < ny and 0 <= c < nx):
                raise RebuildRequiredError("Copper cell lies outside the study lattice.")
            pos = (mesh.layer_names.index(cell.layer), r, c)
            if pos in changes:
                raise ValueError("Overlapping copper cell edits.")
            changes[pos] = cell.scale
        if len(changes) > 1024:
            raise RebuildRequiredError("Copper edit exceeds the local preview budget.")
        added = {}
        pairs = set()
        for pos in sorted(changes):
            if not mesh.copper_mask[pos]:
                added[pos] = len(added)
            layer, r, c = pos
            for dr, dc in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                neighbor = (layer, r + dr, c + dc)
                if (
                    0 <= r + dr < ny
                    and 0 <= c + dc < nx
                    and (neighbor in changes or mesh.copper_mask[neighbor])
                ):
                    pairs.add((min(pos, neighbor), max(pos, neighbor)))
        if len(added) > 256:
            raise RebuildRequiredError("Too many new copper cells.")

        def original(pos):
            if pos in added:
                return 0.0
            return 1.0 if mesh.conductance_scale is None else mesh.conductance_scale[pos]

        faces = []
        for a, b in sorted(pairs):
            aspect = mesh.dy_mm / mesh.dx_mm if a[1] == b[1] else mesh.dx_mm / mesh.dy_mm
            x, y = original(a), original(b)
            before = 2 * aspect * x * y / (x + y) if x and y else 0.0
            x, y = changes.get(a, x), changes.get(b, y)
            after = 2 * aspect * x * y / (x + y)
            if before != after:
                faces.append((a, b, before, after))
        return cls(faces, added)

    def dc(self, model, sigma):
        def endpoint(pos):
            if pos in self.added:
                return model.n_unknown + self.added[pos], 0.0
            node = model.mesh.cell_id[pos]
            if not model.active_copper_flags[node]:
                raise RebuildRequiredError("Copper changes the active island set.")
            return model.unknown_idx[node], model.dirichlet_val_cell[node]

        size = len(self.faces)
        u, v = np.empty((2, size), int)
        delta, offsets = np.empty((2, size))
        for i, (a, b, old, new) in enumerate(self.faces):
            u[i], va = endpoint(a)
            v[i], vb = endpoint(b)
            offsets[i] = va - vb
            sa, sb = sigma[a], sigma[b]
            if not np.isfinite([sa, sb]).all() or min(sa, sb) <= 0:
                raise ValueError("Invalid copper temperature.")
            delta[i] = (new - old) * model.mesh.thicknesses_m[a[0]] * 2 * sa * sb / (sa + sb)
        return u, v, delta, offsets


class ReturnCopper:
    """Recompute only stacks of parallel edges intersecting an edited face."""

    def __init__(self, setup, stencil: CopperStencil, *, ac: bool):
        m = setup.mesh
        self.mesh, self.cfg = m, setup.cfg
        self.n = m.n_gnd_nodes + (m.n_cav_nodes if ac else 0)
        self.added = stencil.added
        planes = m.planes
        if any(planes.nodes[pos] >= 0 for pos in self.added):
            raise RebuildRequiredError("Copper edit overlaps a power plane.")

        def node(pos):
            if pos in self.added:
                return self.n + self.added[pos]
            if ac and planes.nodes[pos] >= 0:
                return planes.nodes[pos]
            return m.node_id[pos]

        # Widening changes both diagonal and mutual sheet admittances. Adding a
        # parallel face can also change the inductance of an unedited layer.
        faces = {(a, b): (old, new) for a, b, old, new in stencil.faces}
        if ac and self.cfg.include_inductance:
            for a, b, _, _ in stencil.faces:
                for layer in range(len(m.layer_names)):
                    i, j = (layer, *a[1:]), (layer, *b[1:])
                    if (i, j) in faces:
                        continue
                    aspect = m.dy_mm / m.dx_mm if a[1] == b[1] else m.dx_mm / m.dy_mm
                    if m.copper_mask[i] and m.copper_mask[j]:
                        x, y = m.conductance_scale[i], m.conductance_scale[j]
                        aspect *= 2 * x * y / (x + y)
                    elif not (planes.rail_id[i] and planes.rail_id[i] == planes.rail_id[j]):
                        continue
                    faces[i, j] = aspect, aspect
        if not faces or len(faces) > 512:
            raise RebuildRequiredError("Empty or oversized local sheet block.")
        ends = list(faces)
        self.ends = ends
        self._display = None
        self.layers = np.array([a[0] for a, _ in ends])
        self.old, self.new = np.array(list(faces.values())).T
        self.existing = np.flatnonzero(self.old)
        coords = np.asarray(ends).reshape(-1, 3)
        u = np.arange(0, len(coords), 2)
        gaps = [h for h, _, _ in m.dielectric_gaps]
        self.before = SheetCoupling.build(
            coords, u[self.existing], u[self.existing] + 1, self.old[self.existing], gaps
        )
        self.after = SheetCoupling.build(coords, u, u + 1, self.new, gaps)
        self.u = np.array([node(a) for a, _ in ends])
        self.v = np.array([node(b) for _, b in ends])
        self.emf = np.zeros((len(u), len(setup.agg_gnd_nodes)))
        if (
            ac
            and self.cfg.include_trace_mutual
            and self.cfg.include_inductance
            and any(a.enabled and a.trace_path_mm for a in setup.aggressors)
        ):
            ground = np.array([not planes.rail_id[a] for a, _ in ends])
            local = replace(
                m,
                h_layer=self.layers[ground],
                h_u=u[ground],
                h_v=u[ground] + 1,
                active_coords=coords,
            )
            stencils = build_trace_mutual_stencils(
                local, [a for a in setup.aggressors if a.enabled], all_edge_layers=m.h_layer
            )
            for col, (idx, signs, values, _) in enumerate(stencils):
                self.emf[np.flatnonzero(ground)[idx], col] = signs * values

        # Only newly occupied cells add parallel-plate area in the parent model.
        caps = {}
        if ac and self.cfg.include_plane_capacitance:
            for pos in self.added:
                layer, r, c = pos
                for other in (layer - 1, layer + 1):
                    if not 0 <= other < len(m.layer_names):
                        continue
                    v = node((other, r, c))
                    if v >= 0:
                        h, er, loss = m.dielectric_gaps[min(layer, other)]
                        value = EPS_0 * er * m.dx_mm * m.dy_mm * 1e-6 / h
                        caps[tuple(sorted((node(pos), v)))] = value * (loss + 1j)
        self.caps = np.asarray(list(caps.values()), complex)
        if caps:
            cu, cv = np.array(list(caps)).T
            self.u, self.v = np.r_[self.u, cu], np.r_[self.v, cv]

    def stamps(self, freq, delta):
        """Include original cap/via edits first, followed by local sheet and C blocks."""
        k = len(delta)
        size = k + len(self.u)
        if size > 1024:
            raise RebuildRequiredError("Combined return edit exceeds the local budget.")
        omega = 2 * math.pi * freq
        out = np.zeros((size, size), complex)
        out[np.diag_indices(size)] = np.r_[delta, np.zeros(len(self.new)), omega * self.caps]
        for idx, geom, coupling, sign in (
            (self.existing, self.old[self.existing], self.before, -1),
            (np.arange(len(self.new)), self.new, self.after, 1),
        ):
            diag, cross = sheet_admittances(
                self.mesh, freq, self.cfg, self.layers[idx], geom, coupling
            )
            rows = k + idx
            out[rows, rows] += sign * diag
            if len(cross):
                i, j = rows[coupling.i], rows[coupling.j]
                out[i, j] += sign * cross
                out[j, i] += sign * cross
        offset = np.zeros((size, self.emf.shape[1]), complex)
        offset[k : k + len(self.new)] = -1j * omega * self.emf
        return out, offset

    def field_mesh(self):
        """Map both frames to the union mask, keeping original barrel indexing."""
        if self._display is not None:
            return self._display
        m = self.mesh
        mask = m.active_mask.copy()
        for pos in self.added:
            mask[pos] = True
        nodes = np.full(mask.shape, -1, int)
        nodes[mask] = np.arange(mask.sum())
        self._original = nodes[m.active_mask]
        self._new = np.array([nodes[pos] for pos in self.added], int)
        u, v = self._original[m.h_u], self._original[m.h_v]
        index = {(a, b): e for e, (a, b) in enumerate(zip(u, v, strict=True))}
        more_u, more_v, layers, axes = [], [], [], []
        self._indices = []
        for i, (a, b) in enumerate(self.ends):
            if nodes[a] < 0:  # a power-rail edge in the parallel stack
                continue
            if self.old[i]:
                self._indices.append((i, index[nodes[a], nodes[b]]))
            else:
                self._indices.append((i, len(u) + len(more_u)))
                more_u.append(nodes[a])
                more_v.append(nodes[b])
                layers.append(a[0])
                axes.append(int(a[1] != b[1]))
        self._display = replace(
            m,
            active_mask=mask,
            n_gnd_nodes=int(mask.sum()),
            density_map=None,
            h_u=np.r_[u, np.asarray(more_u, int)],
            h_v=np.r_[v, np.asarray(more_v, int)],
            h_layer=np.r_[m.h_layer, np.asarray(layers, int)],
            h_axis=np.r_[m.h_axis, np.asarray(axes, int)],
        )
        return self._display

    def field_data(self, solution, currents, correction):
        display = self.field_mesh()
        if correction is None:
            # Compute the before-frame average with its original edge counts.
            return self.mesh, solution[: self.mesh.n_gnd_nodes, 0], currents
        voltage = np.zeros(display.n_gnd_nodes, complex)
        voltage[self._original] = solution[: self.mesh.n_gnd_nodes, 0]
        voltage[self._new] = solution[self.n :, 0]
        updated = np.zeros(len(display.h_u), complex)
        updated[: len(currents)] = currents
        for i, edge in self._indices:
            updated[edge] += correction[i]
        return display, voltage, updated

"""Adjacent-plane magnetic energy and distributed dielectric branches on a copper lattice."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from shapely.ops import unary_union

from eprjphys.core.intent import is_power_net_name
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import (
    is_config_or_control_net,
    is_switching_power_node_name,
    is_unassigned_net_name,
)
from eprjphys.solvers.mesh_25d import (
    CopperMesh,
    ViaClearances,
    via_stencils,
)
from eprjphys.solvers.mesh_geometry import (
    coerce_via_spec,
    rasterize_geometry,
    to_polygon_geom,
    trace_to_polygon,
)

MU_0 = 4e-7 * math.pi
EPS_0 = 8.854_187_812_8e-12

_NON_DC_PLANE_RE = re.compile(
    r"(?:^|[_.\-])(?:"
    r"V?SW[AB]|LX[AB]|PH[ABC]|PHASE[_.\-]?[ABCUVW0-9]+|"
    r"M\d*_[UVW]OUT|MOT(?:OR)?[_.\-]?[ABCUVW0-9]+|SH[_.\-]?[ABC12]\w*|"
    r"V?BOOT\d*|V?BST\d*|CBOOT\d*|CBST\d*|BS|"
    r"VB[_.\-]?[ABC123]|VS[_.\-]?[ABC123]|HO[_.\-]?[ABC123]?|LO[_.\-]?[ABC123]?|"
    r"GH[_.\-]?[ABC123]?|GL[_.\-]?[ABC123]?|"
    r"U3[TR]X\w*|SSTX\w*|SSRX\w*|SGMII\w*|PCIE\w*|MDI\w*"
    r")(?:$|[_.\-\d+-])|^(?:OUT[12]|[UVW])(?:$|[_.\-])",
    re.I,
)


def is_power(board: BoardGeometry, net: str) -> bool:
    if (
        not net
        or is_unassigned_net_name(net)
        or is_config_or_control_net(net)
        or is_switching_power_node_name(net)
        or _NON_DC_PLANE_RE.search(net)
    ):
        return False
    return bool(
        (net in board.nets and board.nets[net].is_power) or is_power_net_name(net)
    )


@dataclass(slots=True)
class PlaneStack:
    """AC power pours share GND's lattice, but never share nodes across rails or layers."""

    rails: list[str]
    rail_id: np.ndarray
    nodes: np.ndarray
    coords: np.ndarray
    h_u: np.ndarray
    h_v: np.ndarray
    h_geom: np.ndarray
    via_u: np.ndarray
    via_v: np.ndarray
    via_params: np.ndarray
    cap_u: np.ndarray
    cap_v: np.ndarray
    cap_f: np.ndarray
    loss: np.ndarray
    pairs: list[dict]
    via_segments: tuple[tuple[str, str, int, int], ...] = ()

    def port(
        self,
        layer: int,
        row: int,
        col: int,
        net: str = "",
        *,
        max_radius_cells: int = 0,
    ) -> int:
        """Pick a physical power node at the port. Never cross to an unrelated rail."""
        if net and net not in self.rails:
            return -1
        target = self.rails.index(net) + 1 if net else 0
        ids = self.rail_id[:, row, col]
        if target:
            ids = np.where(ids == target, ids, 0)
        choices = np.flatnonzero(ids)
        if len(choices):
            nearest = choices[np.argmin(abs(choices - layer))]
            return int(self.nodes[nearest, row, col])
        if max_radius_cells > 0:
            _, ny, nx = self.rail_id.shape
            r0 = max(0, row - max_radius_cells)
            r1 = min(ny - 1, row + max_radius_cells)
            c0 = max(0, col - max_radius_cells)
            c1 = min(nx - 1, col + max_radius_cells)
            sub = self.rail_id[:, r0 : r1 + 1, c0 : c1 + 1]
            mask = (sub == target) if target else (sub > 0)
            ll, rr, cc = np.nonzero(mask)
            if len(ll):
                dr = (rr + r0) - row
                dc = (cc + c0) - col
                d2 = dr * dr + dc * dc
                within = d2 <= max_radius_cells * max_radius_cells
                if np.any(within):
                    ll = ll[within]
                    rr = rr[within] + r0
                    cc = cc[within] + c0
                    d2 = d2[within]
                    order = np.lexsort((np.abs(ll - layer), d2))
                    pick = int(order[0])
                    return int(self.nodes[ll[pick], rr[pick], cc[pick]])
        return -1


def build_planes(
    board: BoardGeometry,
    copper: CopperMesh,
    gnd: str,
    gaps: list[tuple[float, float, float]],
    *,
    enabled: bool,
    capacitance: bool,
    clearance_mm: float | None,
    trace_layers: frozenset[tuple[str, str]] = frozenset(),
    progress=None,
) -> PlaneStack:
    names = copper.layer_names
    x, y = copper.x_coords_mm, copper.y_coords_mm
    dx, dy = copper.dx_mm, copper.dy_mm
    rail = np.zeros_like(copper.cell_id)
    pours = defaultdict(list)
    if enabled:
        for p in board.polygons:
            if p.layer in names and p.net != gnd and is_power(board, p.net):
                pours[p.net, names.index(p.layer)].append(to_polygon_geom(p))
        # A real via may land on a trace that then reaches a distant pour.
        # Rasterize that conductor rather than teleporting the port to the pour.
        # Do not include the pad-side fanout already integrated into mounting L.
        for t in board.traces:
            if (t.net, t.layer) in trace_layers and t.layer in names and t.net != gnd:
                pours[t.net, names.index(t.layer)].append(trace_to_polygon(t))
    rails = sorted({net for net, _ in pours})
    clearances = {}
    for i, ((net, li), polys) in enumerate(sorted(pours.items())):
        if progress:
            progress(i, len(pours))
        geom = unary_union(polys)
        if clearance_mm is not None:
            if li not in clearances:
                vias = [
                    v
                    for v in board.vias
                    if v.start_layer in names
                    and v.end_layer in names
                    and min(names.index(v.start_layer), names.index(v.end_layer))
                    <= li
                    <= max(names.index(v.start_layer), names.index(v.end_layer))
                ]
                clearances[li] = ViaClearances(vias, clearance_mm)
            geom = clearances[li].subtract(geom, net, quad_segs=8)
        mask = rasterize_geometry(geom, x, y, dx, dy)
        rail[li, mask & ~copper.copper_mask[li] & (rail[li] == 0)] = rails.index(net) + 1
    coords = np.argwhere(rail)
    nodes = np.full_like(rail, -1)
    nodes[rail > 0] = len(copper.copper_coords) + np.arange(len(coords))
    hu, hv, hg = [], [], []
    for axis, scale in [(2, dy / dx), (1, dx / dy)]:
        start = [slice(None)] * 3
        end = start.copy()
        start[axis], end[axis] = slice(None, -1), slice(1, None)
        a, b = tuple(start), tuple(end)
        valid = (rail[a] > 0) & (rail[a] == rail[b])
        hu.append(nodes[a][valid])
        hv.append(nodes[b][valid])
        hg.append(np.full(valid.sum(), scale))
    vu, vv, params = [], [], []
    segments = []
    for ri, net in enumerate(rails, 1):
        vias = [
            coerce_via_spec(v, i)
            for i, v in enumerate(board.vias)
            if v.net == net and v.start_layer in names and v.end_layer in names
        ]
        if not vias:
            continue
        u, v, meta = via_stencils(vias, names, copper.layer_z_mm, x, y, dx, dy, rail == ri, nodes)
        offset = len(vu)
        vu.extend(u)
        vv.extend(v)
        for item in meta:
            for seg in item.segments:
                n = len(seg.u_cells)
                segments.append(
                    (net, item.via.via_id, offset + seg.edge_start, offset + seg.edge_end)
                )
                params.extend([(item.via.drill_mm, seg.seg_len_m, item.via.plating_m, 1 / n)] * n)

    # Each gap is stamped exactly once. The middle conductor is common to both cavities.
    all_nodes = np.where(rail > 0, nodes, copper.cell_id)
    cu, cv, cf, loss, pairs = [], [], [], [], []
    for li, (h, er, td) in enumerate(gaps):
        both = (all_nodes[li] >= 0) & (all_nodes[li + 1] >= 0)
        area = dx * dy * 1e-6
        c = EPS_0 * er * area / h if capacitance else 0.0
        if c:
            cu.extend(all_nodes[li][both])
            cv.extend(all_nodes[li + 1][both])
            cf.extend([c] * int(both.sum()))
            loss.extend([td] * int(both.sum()))
        if both.any():
            nets = [gnd, *rails]
            ids, counts = np.unique(rail[li : li + 2, both].T, axis=0, return_counts=True)
            for (a, b), count in zip(ids, counts, strict=True):
                pairs.append(
                    dict(
                        layers=[names[li], names[li + 1]],
                        nets=[nets[a], nets[b]],
                        gap_mm=h * 1e3,
                        er=er,
                        tan_delta=td,
                        cells=int(count),
                        capacitance_pf=float(count * c * 1e12),
                        loop_nh_per_square=MU_0 * h * 1e9,
                    )
                )
    return PlaneStack(
        rails,
        rail,
        nodes,
        coords,
        np.concatenate(hu),
        np.concatenate(hv),
        np.concatenate(hg),
        np.asarray(vu, int),
        np.asarray(vv, int),
        np.asarray(params, float).reshape(-1, 4).T,
        np.asarray(cu, int),
        np.asarray(cv, int),
        np.asarray(cf),
        np.asarray(loss),
        pairs,
        tuple(segments),
    )


def plane_inductance_matrix_h(gaps_m: np.ndarray) -> np.ndarray:
    """Local sheet partial L from gap energy. Differential pairs see exactly mu0 * h.

    In each gap the infinite-sheet field is (sum above - sum below)/2 per unit width.
    For unbalanced current close the external field one stack height on either side.
    This explicit common-mode approximation cancels from every balanced loop.
    """
    h = np.asarray(gaps_m, float)
    signs = np.where(np.arange(len(h) + 1) <= np.arange(len(h))[:, None], 0.5, -0.5)
    return MU_0 * ((signs.T * h) @ signs + 0.5 * h.sum())


@dataclass(slots=True)
class SheetCoupling:
    """Precomputed parallel edge groups. Only tiny per-stack matrices vary with frequency."""

    groups: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    i: np.ndarray
    j: np.ndarray
    stamp_u: np.ndarray
    stamp_v: np.ndarray
    is_x: np.ndarray = None  # type: ignore[assignment]

    @classmethod
    def build(cls, coords, u, v, geom, gaps):
        # A column is identified by grid position and edge direction. Group
        # parallel faces in NumPy so setup doesn't allocate a tuple per face.
        is_x = np.asarray(coords[v, 2] != coords[u, 2], dtype=bool) if len(u) else np.empty(0, bool)
        layer, row, col = coords[u].T
        stride = int(col.max(initial=0)) + 1
        site = (row.astype(np.int64) * stride + col) * 2 + (coords[v, 2] == col)
        order = np.lexsort((layer, site))
        start = np.flatnonzero(np.r_[True, np.diff(site[order]) != 0])
        counts = np.diff(np.r_[start, len(order)])
        stacks, ii, jj = [], [], []
        z = np.cumsum([0.0, *gaps])
        for size in np.unique(counts[counts > 1]):
            parallel = order[start[counts == size, None] + np.arange(size)]
            levels = layer[parallel]
            a, b = np.triu_indices(size, 1)
            # Identical layer sequences share a single dense impedance inverse.
            if np.all(levels == levels[0]):
                groups = [parallel]
            else:
                _, labels = np.unique(levels, axis=0, return_inverse=True)
                groups = [parallel[labels.ravel() == k] for k in range(labels.max() + 1)]
            for edges in groups:
                ii.append(edges[:, a].ravel())
                jj.append(edges[:, b].ravel())
                distance = np.diff(z[layer[edges[0]]])
                widths = geom[edges]
                # Save the congruence factors once, including non-uniform
                # widths at the boundary of a pour or a trace.
                cross = np.sqrt(widths[:, a] * widths[:, b])
                stacks.append((edges, widths, cross, plane_inductance_matrix_h(distance)))
        i = np.concatenate(ii) if ii else np.empty(0, int)
        j = np.concatenate(jj) if jj else np.empty(0, int)
        return cls(
            stacks,
            i,
            j,
            np.concatenate([u[i], v[i], u[i], v[i]]),
            np.concatenate([u[j], v[j], v[j], u[j]]),
            is_x,
        )

    def admittance(self, omega, internal, layer, y_diag, inductive_geom=None):
        """Invert Z per stack, with width correction by symmetric congruence."""
        mutual = []
        for edges, widths, cross, inductance in self.groups:
            a, b = np.triu_indices(len(inductance), 1)
            if inductive_geom is None or np.allclose(inductive_geom[edges], widths):
                z = np.diag(internal[layer[edges[0]]]) + 1j * omega * inductance
                y = np.linalg.inv(z)
                y_diag[edges] = widths * y.diagonal()
                mutual.append((cross * y[a, b]).ravel())
            else:
                w_l = np.maximum(inductive_geom[edges], 1e-12)
                wl_inv_sqrt = 1.0 / np.sqrt(w_l)
                z_s = 1j * omega * (
                    wl_inv_sqrt[:, :, None] * inductance[None, :, :] * wl_inv_sqrt[:, None, :]
                )
                idx = np.arange(len(inductance))
                z_s[:, idx, idx] += internal[layer[edges]] / np.maximum(widths, 1e-12)
                y_s = np.linalg.inv(z_s)
                y_diag[edges] = y_s[:, idx, idx]
                mutual.append(y_s[:, a, b].ravel())
        if len(mutual) == 1:
            return mutual[0]
        return np.concatenate(mutual) if mutual else np.empty(0, complex)

    def currents(self, diag, mutual, drop):
        currents = diag[:, None] * drop
        if len(mutual):
            np.add.at(currents, self.i, mutual[:, None] * drop[self.j])
            np.add.at(currents, self.j, mutual[:, None] * drop[self.i])
        return currents

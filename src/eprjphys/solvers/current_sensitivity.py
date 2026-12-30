"""Transfer impedance and signed current sensitivities on the 2.5-D cut mesh.

A condensed mimetic edge is *not* a physical copper cross section. Decondense
its signed current through the owning piece, sum contiguous face intervals and
keep disjoint copper on the same grid line separate. This preserves flux even
when the local stiffness contains negative or diagonal branches.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import coo_matrix, csr_matrix

from eprjphys.core.dc_precheck import EnvelopeSpec
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.units import MIL_TO_MM, NOMINAL_1OZ_COPPER_MM
from eprjphys.solvers.dc_ir_core import CachedDCIRModel, resolve_board_terminals
from eprjphys.solvers.mesh_25d import CopperMesh, build_board_layer_specs
from eprjphys.solvers.parallel_linalg import ParallelSpdSolver, rhs_block_size, solve_multi_rhs
from eprjphys.solvers.via_check import via_rated_current_a


@dataclass(slots=True)
class Sections:
    layer: np.ndarray
    x_mm: np.ndarray
    y_mm: np.ndarray
    width_mm: np.ndarray
    thickness_mm: np.ndarray
    thermal_a: np.ndarray
    current_exp: np.ndarray
    width_exp: np.ndarray
    rating_a: np.ndarray

    def location(self, index: int) -> dict[str, Any]:
        width = float(self.width_mm[index])
        thickness = float(self.thickness_mm[index])
        rating = float(self.rating_a[index])
        return {
            "kind": "copper",
            "layer": str(self.layer[index]),
            "x_mm": float(self.x_mm[index]),
            "y_mm": float(self.y_mm[index]),
            "width_mm": width,
            "thickness_um": 1000 * thickness,
            "rating_a": rating,
            "thermal_rating_a": float(self.thermal_a[index]),
            "current_exponent": float(self.current_exp[index]),
            "width_exponent": float(self.width_exp[index]),
            "density_limit_a_mm2": rating / (width * thickness),
        }


@dataclass(slots=True)
class Response:
    """Column j is the solution for a 1 A draw at ref j and all other loads idle."""

    net: str
    refs: tuple[str, ...]
    invalid: dict[str, str]
    pad_counts: np.ndarray
    declared: np.ndarray
    transfer_mohm: np.ndarray
    pin_mohm: dict[str, np.ndarray]
    pin_names: dict[str, list[str]]
    sections: Sections
    copper: np.ndarray
    vias: list[dict[str, Any]]
    via: np.ndarray
    diagnostics: dict[str, Any]


def neck_pitch_mm(board: BoardGeometry, nets: list[str], requested: float) -> float:
    """Resolve short axial pour throats even if they fit between two mesh lines.

    A straight wall between two inward 90° steps exposes the throat only for
    the length of that wall. A slightly finer pitch guarantees at least one
    cut strictly inside. Long traces already get their exact normal width.
    """
    pitch = requested
    for pour in board.polygons:
        if pour.net not in nets:
            continue
        coords = np.asarray(pour.exterior_mm)
        if len(coords) < 4:
            continue
        if np.array_equal(coords[0], coords[-1]):
            coords = coords[:-1]
        dx, dy = (np.roll(coords, -1, axis=0) - coords).T
        orientation = np.sign(coords[:, 0] @ dy - coords[:, 1] @ dx)
        corners = orientation * (np.roll(dx, 1) * dy - np.roll(dy, 1) * dx)
        axis = np.minimum(abs(dx), abs(dy)) < 1e-9
        inward = (corners < -1e-10) & axis & np.roll(axis, 1)
        length = np.maximum(abs(dx), abs(dy))
        candidates = length[inward & np.roll(inward, -1) & (length > 1e-6)]
        if len(candidates):
            pitch = min(pitch, 0.9 * float(candidates.min()))
    return pitch


def _normal_widths(
    board: BoardGeometry,
    net: str,
    layers: np.ndarray,
    axis: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    span: np.ndarray,
) -> np.ndarray:
    """Deproject a complete isolated trace slice, never shrink a merged pour/pad."""
    widths = span.copy()
    for trace in board.traces_on_net(net):
        x0, y0 = trace.start_mm
        x1, y1 = trace.end_mm
        dx, dy = x1 - x0, y1 - y0
        length = np.hypot(dx, dy)
        if min(abs(dx), abs(dy)) < 1e-10:
            continue
        cosine = np.where(axis == 0, abs(dx), abs(dy)) / length
        mask = (layers == trace.layer) & (np.abs(span * cosine - trace.width_mm) < 1e-6)
        indices = np.flatnonzero(mask)
        rx, ry = x[indices] - x0, y[indices] - y0
        along, lateral = rx * dx + ry * dy, rx * dy - ry * dx
        isolated = (along > 0) & (along < length**2) & (np.abs(lateral) < 1e-6 * length)
        widths[indices[isolated]] = trace.width_mm
    return widths


def _thermal_limits(
    widths: np.ndarray, thickness: np.ndarray, outer: np.ndarray, rise_c: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Invert the Brooks & Adam IPC-2152 fits in mils (Table 3-1).

    ΔT = K I^a / (W^b t^c). Use the high end of K for ranges on internal
    layers, the nearest nominal foil weight, and the actual foil thickness.
    This is an isolated-trace screen, not a board thermal simulation.
    """
    # columns: K, a, b, c. Rows: outer, inner 0.5/1/2/3 oz.
    coeff = np.array(
        [
            (215.3, 2.0, 1.15, 1.0),
            (130.0, 2.0, 1.10, 1.52),
            (200.0, 1.9, 1.10, 1.52),
            (300.0, 2.0, 1.15, 1.52),
            (300.0, 1.9, 1.15, 1.52),
        ]
    )
    weights = 1 + np.searchsorted([0.75, 1.5, 2.5], thickness / NOMINAL_1OZ_COPPER_MM)
    k, a, b, c = coeff[np.where(outer, 0, weights)].T
    limit = (rise_c * (widths / MIL_TO_MM) ** b * (thickness / MIL_TO_MM) ** c / k) ** (1 / a)
    return limit, a, b


def _sections(
    model: CachedDCIRModel, board: BoardGeometry, net: str, spec: EnvelopeSpec
) -> tuple[Sections, csr_matrix]:
    mesh = model.mesh
    u = np.concatenate((mesh.u_x, mesh.u_y))
    v = np.concatenate((mesh.v_x, mesh.v_y))
    axis = np.repeat([0, 1], [len(mesh.u_x), len(mesh.u_y)])
    layer, row, col = mesh.copper_coords[u].T
    plane = np.where(axis == 0, col, row)
    pitch = np.where(axis == 0, mesh.dx_mm, mesh.dy_mm)
    opening = np.concatenate((mesh.geom_x, mesh.geom_y)) * pitch / mesh.thicknesses_m[layer]
    if mesh.open_x_lo_mm is None or mesh.open_y_lo_mm is None:
        raise ValueError("Need a cut-cell mesh with physical face intervals")
    lo = np.concatenate((mesh.open_x_lo_mm, mesh.open_y_lo_mm))
    # Do not join opposed sides of a slot, even if both lie inside one pixel.
    order = np.lexsort((lo, plane, axis, layer))
    a, b = order[:-1], order[1:]
    breaks = (
        (layer[a] != layer[b])
        | (axis[a] != axis[b])
        | (plane[a] != plane[b])
        | (np.abs(lo[a] + opening[a] - lo[b]) > 1e-8)
    )
    starts = np.r_[0, np.flatnonzero(breaks) + 1] if len(order) else np.array([], dtype=int)
    first = order[starts]
    groups = np.empty(len(u), dtype=np.int64)
    groups[order] = np.repeat(np.arange(len(first)), np.diff(np.r_[starts, len(u)]))
    span = np.bincount(groups, weights=opening).astype(float)
    middle = lo[first] + span / 2
    face_x = axis[first] == 0
    x = np.where(face_x, mesh.x_coords_mm[col[first]] + mesh.dx_mm / 2, middle)
    y = np.where(face_x, middle, mesh.y_coords_mm[row[first]] + mesh.dy_mm / 2)
    layer_ids = layer[first]
    layers = np.asarray(mesh.layer_names)[layer_ids]
    widths = _normal_widths(board, net, layers, axis[first], x, y, span)
    thickness = mesh.thicknesses_m[layer_ids] * 1e3
    areas = widths * thickness
    outer = (layer_ids == 0) | (layer_ids == len(mesh.layer_names) - 1)
    thermal, a_exp, b_exp = _thermal_limits(widths, thickness, outer, spec.policy.max_trace_rise_c)
    density = spec.policy.max_density_a_mm2
    ratings = thermal if density is None else np.minimum(thermal, areas * density)
    sections = Sections(layers, x, y, widths, thickness, thermal, a_exp, b_exp, ratings)

    # One condensed edge may leave one neighbour and enter another via its owner.
    eu, ev, owner = model.eu_in, model.ev_in, model.owner_in
    split = (owner >= 0) & (owner != eu) & (owner != ev)
    left = np.r_[eu, owner[split]]
    right = np.r_[np.where(split, owner, ev), ev[split]]
    edge = np.r_[np.arange(len(eu)), np.flatnonzero(split)]

    # Distinct subcell pieces can share (row,column), so key by physical node pair.
    def pair(p: np.ndarray, q: np.ndarray) -> np.ndarray:
        return np.minimum(p, q) * model.n_copper + np.maximum(p, q)

    keys, inverse = np.unique(pair(u, v), return_inverse=True)
    idx = np.searchsorted(keys, pair(left, right))
    if np.any(idx >= len(keys)) or np.any(keys[idx] != pair(left, right)):
        raise ValueError("Unmapped cut-cell flux")
    signed = coo_matrix((np.sign(right - left), (idx, edge)), shape=(len(keys), len(eu)))
    fraction = opening / np.bincount(inverse, weights=opening)[inverse]
    projection = coo_matrix(
        (np.sign(v - u) * fraction, (groups, inverse)), shape=(len(span), len(keys))
    )
    return sections, projection.tocsr() @ signed.tocsr()


def _barrels(
    model: CachedDCIRModel, spec: EnvelopeSpec, segment_r: list[list[float]]
) -> tuple[list[dict[str, Any]], csr_matrix]:
    info: list[dict[str, Any]] = []
    rows, columns, values = [], [], []
    for i, meta in enumerate(model.via_meta):
        via = meta.via
        rating = via_rated_current_a(via.drill_mm, via.plating_m, spec.policy.max_via_rise_c)
        for j, seg in enumerate(meta.segments):
            # A barrel stencil can have many lateral taps. Sum *signed* flux per
            # physical segment; do not add magnitudes or average across layers.
            for edge in range(seg.edge_start, seg.edge_end):
                rows.append(len(info))
                columns.append(edge)
                values.append(meta.direction_sign)
            info.append(
                {
                    "kind": "via",
                    "via_id": via.via_id or f"VIA#{i + 1}",
                    "layer": f"{model.mesh.layer_names[seg.l_a]}→{model.mesh.layer_names[seg.l_b]}",
                    "x_mm": via.x_mm,
                    "y_mm": via.y_mm,
                    "drill_mm": via.drill_mm,
                    "plating_um": via.plating_m * 1e6,
                    "rating_a": rating,
                    "resistance_mohm": segment_r[i][j] * 1e3,
                }
            )
    return info, coo_matrix((values, (rows, columns)), shape=(len(info), len(model.u_via))).tocsr()


def _unit_columns(matrix, loads, columns, cache):
    """Stream valid ports only, sharing one solver across bounded dense batches."""
    width = rhs_block_size(matrix.shape[0])
    for start in range(0, len(columns), width):
        ids = columns[start : start + width]
        rhs = loads[:, ids].toarray(order="F")
        fields = solve_multi_rhs(matrix, rhs, cache=cache, immutable_operator=True)
        for col, j in enumerate(ids):
            yield j, rhs[:, col], fields[:, col]


def unit_response(
    board: BoardGeometry,
    spec: EnvelopeSpec,
    net: str,
    pitch_mm: float,
    *,
    discretization=None,
) -> Response:
    """Factor once and stream each unit right-hand side (never a dense n×n inverse).

    Use voltage *loss* as the unknown, so every source is at zero. B uses the same
    pad-area weights for injection and measurement; Bᵀ A⁻¹ B must be reciprocal.
    In addition to the energy-conjugate port value retain every pad's drop.
    """
    if discretization is not None:
        discretization.check_board(board)
        mesh = discretization.power_grid(
            net,
            False,
            dx_mm=pitch_mm,
            max_grid_cells=spec.max_grid_cells,
            force_cut_cells=True,
        ).copper(net)
    else:
        layers, barrels = build_board_layer_specs(board, net)
        mesh = CopperMesh.from_specs(
            layers,
            barrels,
            dx_mm=pitch_mm,
            dy_mm=pitch_mm,
            use_cut_cells=True,
            auto_coarsen=True,
            max_grid_cells=spec.max_grid_cells,
        )
    present = {p.refdes for p in board.pads_on_net(net)}
    if not spec.sources or set(spec.sources) - present:
        raise ValueError("missing_source")
    sources, _, _ = resolve_board_terminals(
        board,
        net,
        source_refs=spec.sources,
        v_source=0.0,
        layer_names=mesh.layer_names,
    )
    model = CachedDCIRModel.from_mesh(mesh, sources, [], allow_empty_sinks=True)
    refs = spec.loads
    n = len(refs)
    if n * n > 12_000_000:
        raise ValueError("sensitivity_budget")
    selected = set(spec.primary)
    pins = {ref: [] for ref in refs}
    # Bind the actual requested vector before exploring optional ports. Otherwise
    # a spare header silently takes part of an explicitly declared residual load.
    for group in (spec.primary, tuple(r for r in refs if r not in selected)):
        if not present.intersection(group):
            continue
        power = net == spec.net and group == spec.primary
        _, sinks, _ = resolve_board_terminals(
            board,
            net,
            sink_refs=group,
            layer_names=mesh.layer_names,
            total_current_a=(spec.plan.operating_current_a or 1.0) if power else 1.0,
            sink_currents=spec.currents if power else None,
            sink_weights=spec.weights if power else None,
        )
        for term in sinks:
            pins[term.name.split(".", 1)[0]].append(term)

    invalid, pin_names = {}, {}
    rows, cols, data = [], [], []
    pad_counts, declared = np.zeros(n), np.zeros(n)
    readings: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for j, ref in enumerate(refs):
        terminals = pins[ref]
        if not terminals:
            invalid[ref] = "missing_pad"
            continue
        amounts = np.asarray([float(t.current_a or 0.0) for t in terminals])
        if ref in selected:
            declared[j] = float(amounts.sum())
        pad_counts[j] = len(terminals)
        if amounts.sum() <= 0.0:
            amounts[:] = 1.0
        amounts /= amounts.sum()
        entries = []
        for term in terminals:
            ids, weights = mesh.resolve_terminal_nodes(
                mesh.layer_names.index(term.layer), term.region
            )
            if not len(ids) or not np.all(model.active_copper_flags[ids]):
                invalid[ref] = "disconnected"
                break
            if np.any(model.unknown_idx[ids] < 0):
                invalid[ref] = "terminal_overlap"
                break
            entries.append((model.unknown_idx[ids], weights))
        if ref in invalid:
            continue
        readings[ref] = entries
        pin_names[ref] = [t.name for t in terminals]
        for amount, (ids, weights) in zip(amounts, entries, strict=True):
            rows.extend(ids)
            cols.extend([j] * len(ids))
            data.extend(amount * weights)
    loads = coo_matrix((data, (rows, cols)), shape=(model.n_unknown, n)).tocsc()
    _, gin, _, gvia, segment_r = model.update_sigma(spec.plan.copper_temp_c)
    g = np.concatenate((gin, gvia))[model.edge_active]
    matrix, _ = model.pattern.assemble(g, model.base_rhs)
    sections, to_section = _sections(model, board, net, spec)
    vias, to_via = _barrels(model, spec, segment_r)
    if n * (len(sections.width_mm) + len(vias) + n + sum(map(len, readings.values()))) > 12_000_000:
        raise ValueError("sensitivity_budget")
    pin_mohm = {r: np.zeros((len(entries), n)) for r, entries in readings.items()}
    z = np.zeros((n, n))
    copper = np.zeros((len(sections.width_mm), n))
    via = np.zeros((len(vias), n))
    residual, balance, injection_error = 0.0, 0.0, 0.0
    mode = "auto" if current_performance_budget() and matrix.shape[0] >= 4_000 else "spsolve"
    cache = ParallelSpdSolver(mode, track_stage=False)
    if readings:
        loss = np.zeros(model.n_copper)
        columns = [j for j, ref in enumerate(refs) if ref not in invalid]
        for j, rhs, h in _unit_columns(matrix, loads, columns, cache):
            loss[model.unknown_cell_ids] = h
            z[:, j] = (loads.T @ h) * 1e3
            for target, entries in readings.items():
                pin_mohm[target][:, j] = [float(w @ h[ids]) * 1e3 for ids, w in entries]
            dv = loss[model.eu] - loss[model.ev]
            current = g * dv
            # Positive through-currents follow the physical face/barrel orientation.
            # Loss is -V on supply and +V on return.
            sign = -1.0 if net == spec.net else 1.0
            copper[:, j] = sign * (to_section @ current[: len(model.eu_in)])
            via[:, j] = sign * (to_via @ (gvia * (loss[mesh.u_via] - loss[mesh.v_via])))
            residual = max(residual, float(np.max(np.abs(matrix @ h - rhs))))
            src_current = float(current[model.src_out_v].sum() - current[model.src_out_u].sum())
            injection_error = max(injection_error, abs(src_current - 1.0))
            power = float(rhs @ h)
            if power <= 0.0 or not np.isfinite(power):
                raise ValueError("invalid_transfer")
            balance = max(balance, abs(float(current @ dv) / power - 1.0))
    symmetry = float(np.max(np.abs(z - z.T), initial=0.0))
    if max(residual, balance, injection_error) > 1e-6 or symmetry > 1e-6 * max(
        1.0, float(z.max(initial=0.0))
    ):
        raise ValueError("numerical_residual")
    return Response(
        net,
        refs,
        invalid,
        pad_counts,
        declared,
        z,
        pin_mohm,
        pin_names,
        sections,
        copper,
        vias,
        via,
        {
            "net": net,
            "pitch_mm": max(mesh.dx_mm, mesh.dy_mm),
            "nodes": model.n_copper,
            "max_kcl_residual_a": residual,
            "max_power_error": balance,
            "max_source_error_a": injection_error,
            "reciprocity_error_mohm": symmetry,
            # Count AMG rebuilds and LU fallbacks, not individual RHS columns.
            "factorizations": max(int(bool(readings)), cache.amg_builds + cache.lu_builds),
            "unit_solves": len(readings),
        },
    )

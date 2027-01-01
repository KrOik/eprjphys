"""Core 2.5D multi-layer polygon DC IR-Drop FVM engine with geometry/topology caching."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import copy
from dataclasses import dataclass, fields, replace
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.linalg import splu

from eprjphys.core.ir import BoardGeometry, Pad, Via
from eprjphys.core.net_classification import require_assigned_net
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.solvers.adaptive_dc import AdaptiveDC
from eprjphys.solvers.dc_types import (
    ContactCalibration,
    CoupledRoiConfig,
    CurrentHotspot,
    DcBalance,
    DcIr25DResult,
    DisconnectedSinksError,
    TerminalSpec,
    _extract_top_hotspots,
)
from eprjphys.solvers.dc_types import (
    ViaCurrentResult as _ViaCurrentResult,
)
from eprjphys.solvers.field_operator import DirichletPattern
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    NodeSet,
    build_board_layer_specs,
)
from eprjphys.solvers.mesh_geometry import (
    LayerCopperSpec,
    Point2D,
    ViaSpec,
    board_layer_z_positions_mm,
    coerce_layer_spec,
    coerce_via_spec,
    extract_polygonal,
    iter_geom_parts,
    pad_copper_layer,
    rasterize_geometry,
    rasterize_part_boxes,
    rasterize_trace_supercover,
    resolve_layer_z_mm,
    terminal_to_mask,
    to_polygon_geom,
    trace_to_polygon,
)
from eprjphys.solvers.parallel_linalg import ParallelSpdSolver, amg_hierarchy

# Compatibility shims for legacy private geometry imports from dc_ir_core.
_board_layer_z_positions_mm = board_layer_z_positions_mm
_coerce_layer_spec = coerce_layer_spec
_coerce_via_spec = coerce_via_spec
_extract_polygonal = extract_polygonal
_iter_geom_parts = iter_geom_parts
_pad_copper_layer = pad_copper_layer
_rasterize_geometry = rasterize_geometry
_rasterize_part_boxes = rasterize_part_boxes
_rasterize_trace_supercover = rasterize_trace_supercover
_resolve_layer_z_mm = resolve_layer_z_mm
_terminal_to_mask = terminal_to_mask
_to_polygon_geom = to_polygon_geom
_trace_to_polygon = trace_to_polygon

# Preserve the existing solver facade while geometry lives in mesh_25d.
__all__ = [
    "CachedDCIRModel",
    "CurrentHotspot",
    "DcIr25DResult",
    "DcBalance",
    "LayerCopperSpec",
    "NodeSet",
    "TerminalSpec",
    "ViaCurrentResult",
    "ViaSpec",
    "build_board_layer_specs",
    "resolve_board_terminals",
    "solve_dc_ir_25d",
    "Point2D",
    "_board_layer_z_positions_mm",
    "_coerce_layer_spec",
    "_coerce_via_spec",
    "_extract_polygonal",
    "_iter_geom_parts",
    "_rasterize_geometry",
    "_rasterize_part_boxes",
    "_rasterize_trace_supercover",
    "_resolve_layer_z_mm",
    "_terminal_to_mask",
    "_to_polygon_geom",
    "_trace_to_polygon",
]


@dataclass(frozen=True, slots=True)
class ViaCurrentResult(_ViaCurrentResult):
    """Temperature reference for the solved, segment-integrated barrel loss."""

    ref_temp_c: float | None = None
    resistance_ref_temp_c: float | None = None


def _trace_via_references(model, adaptive, result, temperatures):
    """Recover the reference of segment-integrated trace losses, using native fine nodes."""
    coarse = adaptive.coarse
    mean_t = float(np.mean(temperatures))
    node_t = model.mesh.node_temperatures(temperatures)

    def recover(dc, net, *, local):
        parent = net.grid.parent
        temp = node_t[parent]
        voltage = dc.node_voltage_v if local else dc.node_voltage_v[parent]
        records = {(v.via_id, v.x_mm, v.y_mm): v for v in dc.via_currents}
        refs = {}
        for idx, meta in net.grid.vias.items():
            via = meta.via
            key = (via.via_id, via.x_mm, via.y_mm)
            if key not in records:
                continue
            record = records[key]
            sum_r = sum_rt = sum_p = sum_pt = 0.0
            for seg in meta.segments:
                labels = (model.layer_names[seg.l_a], model.layer_names[seg.l_b])
                if labels not in record.segment_currents_a:
                    continue
                u, v = seg.u_cells, seg.v_cells
                t = float(np.mean(temp[u] + temp[v]) * 0.5)
                r20 = seg.r_seg_20c
                if idx in net.calibrated_vias:
                    p20 = record.segment_currents_a[labels] ** 2 * r20
                else:
                    # Native barrels stamp parallel equal-area paths. Do not square
                    # only their sum when those paths have unequal voltage drops.
                    ratio = 1.0 + CU_ALPHA_20C * (t - 20.0)
                    p20 = float(np.mean(((voltage[u] - voltage[v]) / ratio) ** 2)) / r20
                sum_r += r20
                sum_rt += r20 * t
                sum_p += p20
                sum_pt += p20 * t
            refs[key] = (
                sum_pt / sum_p if sum_p > 0 else mean_t,
                sum_rt / sum_r if sum_r > 0 else mean_t,
            )
        return refs

    ref = result.roi_refinement
    combined = recover(result, coarse, local=False)
    refs = {id(result): combined}
    if ref is not None:
        refs[id(ref.coarse_result)] = recover(ref.coarse_result, coarse, local=False)
        refs[id(ref.coupled_result)] = combined
        for patch, roi in zip(adaptive.selection[0], ref.rois, strict=True):
            fine = recover(roi.fine_result, patch.fine, local=True)
            refs[id(roi.fine_result)] = fine
            combined.update(fine)
    return refs


class _CachedSpdFactorSolver(ParallelSpdSolver):
    """DC/thermal compatibility adapter; each physical model owns its cache."""

    def __init__(self) -> None:
        super().__init__(amg_factory=amg_hierarchy, lu_factory=splu, track_stage=False)


def _solve_spd_system(
    mat_csr: csr_matrix,
    rhs: np.ndarray,
    solver: str,
    amg_threshold: int,
) -> tuple[np.ndarray, str, float]:
    """One-shot solve with the same backend selection as a cached DC model."""
    return _CachedSpdFactorSolver().solve(
        mat_csr, rhs, solver=solver, amg_threshold=amg_threshold
    )


def resolve_board_terminals(
    board: BoardGeometry,
    net: str,
    *,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    layer_names: Sequence[str] = (),
) -> tuple[list[TerminalSpec], list[TerminalSpec], dict[str, float]]:
    """Resolve source and sink `TerminalSpec`s with per-component / per-pin current distribution.

    Supports three sink-distribution modes (in priority order):
    1. Explicit `sink_currents` (`{refdes: amps}` and/or `{"refdes.pin": amps}`).
       Each component's assigned current is distributed evenly across its own pads on *net*
       (with pin-level entries taking precedence). Any remaining unassigned `sink_refs`
       split `max(total_current_a - assigned, 0)` if `total_current_a` is provided.
    2. Relative `sink_weights` (`{refdes: weight}` and/or `{"refdes.pin": weight}`).
       Distributes `total_current_a` proportionally by component/pin weight, then splits
       each component's share evenly across its own pads on *net*.
    3. Fallback equal split across all matching sink pads when neither `sink_currents`
       nor `sink_weights` is given (100% backward compatible with existing behavior).

    Returns `(resolved_sources, resolved_sinks, component_currents_a)`.
    """
    copper_names = tuple(layer_names) or tuple(layer.name for layer in board.copper_layers())

    resolved_sources: list[TerminalSpec] = list(sources) if sources is not None else []
    if not resolved_sources and source_refs:
        src_ref_set = set(source_refs)
        for pad in board.pads:
            if pad.net == net and pad.refdes in src_ref_set:
                resolved_sources.append(
                    TerminalSpec(
                        name=f"{pad.refdes}.{pad.pin}",
                        layer=_pad_copper_layer(pad, copper_names),
                        region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                        voltage_v=v_source,
                    )
                )

    resolved_sinks: list[TerminalSpec] = list(sinks) if sinks is not None else []
    component_currents: dict[str, float] = {}

    if resolved_sinks:
        for term in resolved_sinks:
            ref = term.name.split(".", 1)[0] if "." in term.name else term.name
            if term.current_a is not None:
                component_currents[ref] = component_currents.get(ref, 0.0) + float(term.current_a)
        return resolved_sources, resolved_sinks, component_currents

    sc_clean: dict[str, float] = {}
    if sink_currents:
        for k, v in sink_currents.items():
            val = float(v)
            if val < 0.0:
                raise ValueError(f"sink_currents[{k!r}] must be non-negative, got {val}.")
            sc_clean[str(k)] = val

    sw_clean: dict[str, float] = {}
    if sink_weights:
        for k, v in sink_weights.items():
            val = float(v)
            if val < 0.0:
                raise ValueError(f"sink_weights[{k!r}] must be non-negative, got {val}.")
            sw_clean[str(k)] = val

    # Collect target sink refdes set from explicit sink_refs + keys in sink_currents/sink_weights.
    snk_ref_order: list[str] = list(dict.fromkeys(sink_refs))
    for key in list(sc_clean.keys()) + list(sw_clean.keys()):
        base_ref = key.split(".", 1)[0] if "." in key else key
        if base_ref not in snk_ref_order:
            snk_ref_order.append(base_ref)
    snk_ref_set = set(snk_ref_order)

    if not snk_ref_set:
        return resolved_sources, resolved_sinks, component_currents

    matching_pads = [p for p in board.pads if p.net == net and p.refdes in snk_ref_set]
    if not matching_pads:
        raise ValueError(f"No pads found on net {net!r} for sink_refs={list(snk_ref_order)}.")

    # Group matching pads by refdes preserving board order.
    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in matching_pads:
        pads_by_ref.setdefault(pad.refdes, []).append(pad)

    if sc_clean:
        # Mode 1: Explicit per-component / per-pin currents.
        pad_assigned: dict[int, float] = {}
        assigned_refs: set[str] = set()
        total_assigned = 0.0

        # Pin-level currents first ("U2.1").
        for idx, pad in enumerate(matching_pads):
            pin_key = f"{pad.refdes}.{pad.pin}"
            if pin_key in sc_clean:
                val = sc_clean[pin_key]
                pad_assigned[idx] = val
                total_assigned += val

        # Component-level currents ("U2") distributed evenly across that component's remaining pads.
        for ref in pads_by_ref:
            if ref in sc_clean:
                assigned_refs.add(ref)
                unassigned_idxs = [
                    idx
                    for idx, p in enumerate(matching_pads)
                    if p.refdes == ref and idx not in pad_assigned
                ]
                if unassigned_idxs:
                    per_pad = sc_clean[ref] / float(len(unassigned_idxs))
                    for idx in unassigned_idxs:
                        pad_assigned[idx] = per_pad
                    total_assigned += sc_clean[ref]

        # Remaining pads whose refdes had neither pin-level nor component-level current.
        unassigned_refs = [
            ref
            for ref in pads_by_ref
            if ref not in assigned_refs
            and any(
                idx not in pad_assigned for idx, p in enumerate(matching_pads) if p.refdes == ref
            )
        ]
        if unassigned_refs and total_current_a is not None:
            remaining_i = max(float(total_current_a) - total_assigned, 0.0)
            if remaining_i > 0.0:
                weights_rem = {ref: sw_clean.get(ref, 1.0) for ref in unassigned_refs}
                sum_w = sum(weights_rem.values())
                if sum_w > 0.0:
                    for ref in unassigned_refs:
                        ref_i = remaining_i * (weights_rem[ref] / sum_w)
                        rem_idxs = [
                            idx
                            for idx, p in enumerate(matching_pads)
                            if p.refdes == ref and idx not in pad_assigned
                        ]
                        if rem_idxs:
                            per_pad = ref_i / float(len(rem_idxs))
                            for idx in rem_idxs:
                                pad_assigned[idx] = per_pad

        for idx, pad in enumerate(matching_pads):
            cur = pad_assigned.get(idx, 0.0)
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=cur,
                )
            )
            component_currents[pad.refdes] = component_currents.get(pad.refdes, 0.0) + cur

    elif sw_clean:
        # Mode 2: Relative weights distributing total_current_a.
        if total_current_a is None:
            raise ValueError("total_current_a must be provided when using sink_weights.")
        total_i = float(total_current_a)

        # Support both pin-level and component-level weights cleanly.
        pad_weight: list[float] = []
        for pad in matching_pads:
            pin_key = f"{pad.refdes}.{pad.pin}"
            if pin_key in sw_clean:
                pad_weight.append(sw_clean[pin_key])
            else:
                comp_w = sw_clean.get(pad.refdes, 1.0)
                n_comp_pads = sum(
                    1 for p2 in pads_by_ref[pad.refdes] if f"{p2.refdes}.{p2.pin}" not in sw_clean
                )
                pad_weight.append(comp_w / float(max(n_comp_pads, 1)))

        sum_w = sum(pad_weight)
        if sum_w <= 0.0:
            raise ValueError("Sum of sink_weights across matching sink pads must be positive.")

        for pad, w in zip(matching_pads, pad_weight, strict=True):
            cur = total_i * (w / sum_w)
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=cur,
                )
            )
            component_currents[pad.refdes] = component_currents.get(pad.refdes, 0.0) + cur

    else:
        # Mode 3: Classic equal-split across all matching pads (100% backward compatible).
        if total_current_a is None:
            raise ValueError("total_current_a must be provided when using sink_refs.")
        per_pad_current = float(total_current_a) / float(len(matching_pads))
        for pad in matching_pads:
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=per_pad_current,
                )
            )
            component_currents[pad.refdes] = (
                component_currents.get(pad.refdes, 0.0) + per_pad_current
            )

    return resolved_sources, resolved_sinks, component_currents


class CachedDCIRModel:
    """Reusable rasterized 2.5D copper & FVM topology cache for fast temperature sweeps.

    Runs Shapely boolean operations, rasterization, via stencil extraction,
    and connected-component island detection ONCE. Subsequent calls to
    `solve_with_temperature(T_field)` only update copper conductivity
    `sigma(T) = sigma_0 / (1 + alpha * (T - T_ref))` and re-solve the SPD system.
    """

    def __init__(
        self,
        *,
        mesh: CopperMesh,
        active_mask: np.ndarray,
        active_copper_flags: np.ndarray,
        island_count: int,
        island_cell_count: int,
        src_cell_ids: np.ndarray,
        is_dirichlet_cell: np.ndarray,
        dirichlet_val_cell: np.ndarray,
        source_voltages: list[float],
        unknown_cell_ids: np.ndarray,
        unknown_idx: np.ndarray,
        base_rhs: np.ndarray,
        active_sink_entries: list[tuple[TerminalSpec, int, np.ndarray]],
        skipped_sinks: tuple[str, ...],
        current_scale: float,
        total_sink_current: float,
        default_solver: str,
        amg_threshold: int,
        default_top_n_hotspots: int,
        min_hotspot_separation_mm: float,
        terminal_nodes: dict[int, tuple[TerminalSpec, np.ndarray, np.ndarray]] | None = None,
    ) -> None:
        self.mesh = mesh
        self.source_terms: tuple[TerminalSpec, ...] = ()
        self._adaptive_dc: AdaptiveDC | None = None
        self._adaptive_rail_view = None
        self.net: str | None = None
        self.layer_names = mesh.layer_names
        self.thicknesses_m = mesh.thicknesses_m
        self.layer_z_mm = mesh.layer_z_mm
        self.x_coords_mm, self.y_coords_mm = mesh.x_coords_mm, mesh.y_coords_mm
        self.dx_mm, self.dy_mm = mesh.dx_mm, mesh.dy_mm
        self.dx_m, self.dy_m = mm_to_m(mesh.dx_mm), mm_to_m(mesh.dy_mm)
        self.copper_mask = mesh.copper_mask
        self.active_mask = active_mask
        self.copper_coords = mesh.copper_coords
        self.active_copper_flags = active_copper_flags
        self.cell_id = mesh.cell_id
        self.n_layers, self.ny, self.nx = mesh.copper_mask.shape
        self.n_copper = len(mesh.copper_coords)
        self.n_active = int(np.count_nonzero(active_copper_flags))
        self.island_count = island_count
        self.island_cell_count = island_cell_count

        self.src_cell_ids = src_cell_ids
        self.is_dirichlet_cell = is_dirichlet_cell
        self.dirichlet_val_cell = dirichlet_val_cell
        self.source_voltages = source_voltages
        self.v_ref = min(source_voltages) if max(source_voltages) < 0 else max(source_voltages)
        self.unknown_cell_ids = unknown_cell_ids
        self.unknown_idx = unknown_idx
        self.n_unknown = len(unknown_cell_ids)
        self.base_rhs = base_rhs

        self.active_sink_entries = active_sink_entries
        self.skipped_sinks = skipped_sinks
        self.current_scale = current_scale
        self.total_sink_current = total_sink_current

        self.u_x, self.v_x, self.geom_x = mesh.u_x, mesh.v_x, mesh.geom_x
        self.u_y, self.v_y, self.geom_y = mesh.u_y, mesh.v_y, mesh.geom_y
        self.u_via, self.v_via = mesh.u_via, mesh.v_via
        self.via_meta = mesh.via_meta
        self.default_solver = default_solver
        self.amg_threshold = amg_threshold
        self.default_top_n_hotspots = default_top_n_hotspots
        self.min_hotspot_separation_mm = min_hotspot_separation_mm
        self.conductance_scale = mesh.conductance_scale
        in_u, in_v, _, in_owner = mesh.inplane_operator()
        self.all_u = np.concatenate([in_u, self.u_via])
        self.all_v = np.concatenate([in_v, self.v_via])
        # Cut-cell branches are owned by one copper piece (its sigma, its heat); -1 = shared.
        self.all_owner = np.concatenate([in_owner, np.full(len(self.u_via), -1, dtype=np.int64)])
        self.n_inplane_edges = len(in_u)
        self.has_cut_cells = mesh.has_cut_cells
        self.n_cells = int(np.count_nonzero(mesh.copper_mask))
        self._terminal_nodes: dict[int, tuple[TerminalSpec, np.ndarray, np.ndarray]] = dict(
            terminal_nodes or {}
        )

        self.edge_active = active_copper_flags[self.all_u] & active_copper_flags[self.all_v]
        self.eu = self.all_u[self.edge_active]
        self.ev = self.all_v[self.edge_active]

        self.pattern = DirichletPattern(self.eu, self.ev, unknown_idx, dirichlet_val_cell)
        self.src_out_u = is_dirichlet_cell[self.eu] & (~is_dirichlet_cell[self.ev])
        self.src_out_v = is_dirichlet_cell[self.ev] & (~is_dirichlet_cell[self.eu])

        self.inplane_act_mask = self.edge_active[: self.n_inplane_edges]
        self.eu_in = self.all_u[: self.n_inplane_edges][self.inplane_act_mask]
        self.ev_in = self.all_v[: self.n_inplane_edges][self.inplane_act_mask]
        self.owner_in = self.all_owner[: self.n_inplane_edges][self.inplane_act_mask]

        # Precompute active cell masks for vectorized current density |J|.
        self.valid_dx = active_mask[:, :, :-1] & active_mask[:, :, 1:]
        self.valid_dy = active_mask[:, :-1, :] & active_mask[:, 1:, :]
        self.jx_cnt = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.int8)
        if np.any(self.valid_dx):
            vx_i8 = self.valid_dx.astype(np.int8)
            self.jx_cnt[:, :, :-1] += vx_i8
            self.jx_cnt[:, :, 1:] += vx_i8
        self.jy_cnt = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.int8)
        if np.any(self.valid_dy):
            vy_i8 = self.valid_dy.astype(np.int8)
            self.jy_cnt[:, :-1, :] += vy_i8
            self.jy_cnt[:, 1:, :] += vy_i8
        self.jx_denom = np.maximum(self.jx_cnt, 1).astype(np.float64)
        self.jy_denom = np.maximum(self.jy_cnt, 1).astype(np.float64)

        self._density_stencil = None
        self._spd_solver = _CachedSpdFactorSolver()

    @classmethod
    def from_specs(
        cls,
        layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
        sources: Sequence[TerminalSpec],
        sinks: Sequence[TerminalSpec],
        vias: Sequence[ViaSpec | Via] = (),
        *,
        dx_mm: float = 0.5,
        dy_mm: float = 0.5,
        bounds_mm: tuple[float, float, float, float] | None = None,
        default_board_thickness_mm: float = 1.6,
        top_n_hotspots: int = 10,
        min_hotspot_separation_mm: float | None = None,
        max_grid_cells: int = 500_000,
        auto_coarsen: bool = False,
        solver: str = "auto",
        amg_threshold: int = 4_000,
        trace_cap_style: str = "round",
        ignore_disconnected_sinks: bool = False,
        use_cut_cells: bool = True,
    ) -> CachedDCIRModel:
        """Build a cached 2.5D FVM model from layer specs, terminals, and vias."""
        mesh = CopperMesh.from_specs(
            layers,
            vias,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            trace_cap_style=trace_cap_style,
            use_cut_cells=use_cut_cells,
        )
        return cls.from_mesh(
            mesh,
            sources,
            sinks,
            top_n_hotspots=top_n_hotspots,
            solver=solver,
            min_hotspot_separation_mm=min_hotspot_separation_mm,
            amg_threshold=amg_threshold,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )

    @classmethod
    def from_mesh(
        cls,
        mesh: CopperMesh,
        sources: Sequence[TerminalSpec],
        sinks: Sequence[TerminalSpec],
        *,
        top_n_hotspots: int = 10,
        min_hotspot_separation_mm: float | None = None,
        solver: str = "auto",
        amg_threshold: int = 4_000,
        ignore_disconnected_sinks: bool = False,
        allow_empty_sinks: bool = False,
    ) -> CachedDCIRModel:
        """Bind another load case without repeating geometry, via or island extraction."""
        if not sources:
            raise ValueError("At least one voltage source terminal is required.")
        if not sinks and not allow_empty_sinks:
            raise ValueError("At least one current sink terminal is required.")
        if solver not in {"auto", "spsolve", "pyamg", "pardiso"}:
            raise ValueError(f"Unsupported solver mode: {solver!r}")
        layer_index = {name: i for i, name in enumerate(mesh.layer_names)}
        dx_mm, dy_mm = mesh.dx_mm, mesh.dy_mm
        copper_mask = mesh.copper_mask
        n_layers, ny, nx = copper_mask.shape
        copper_coords, n_copper = mesh.copper_coords, len(mesh.copper_coords)
        n_comp, labels = mesh.n_comp, mesh.labels
        is_dirichlet_cell = np.zeros(n_copper, dtype=bool)
        dirichlet_val_cell = np.zeros(n_copper, dtype=np.float64)
        source_voltages: list[float] = []

        for term in sources:
            if term.layer not in layer_index:
                raise ValueError(
                    f"Source terminal {term.name!r} references unknown layer {term.layer!r}."
                )
            if term.voltage_v is None:
                raise ValueError(f"Source terminal {term.name!r} must specify voltage_v.")
            l_idx = layer_index[term.layer]
            nodes, _ = mesh.resolve_terminal_nodes(l_idx, term.region)
            if not len(nodes):
                raise ValueError(
                    f"Source terminal {term.name!r} on layer {term.layer!r} "
                    "does not overlap copper."
                )
            if not np.isfinite(term.voltage_v):
                raise ValueError("Source voltage must be finite.")
            if np.any(is_dirichlet_cell[nodes] & (dirichlet_val_cell[nodes] != term.voltage_v)):
                raise ValueError("Conflicting fixed voltages on the same cell.")
            is_dirichlet_cell[nodes] = True
            dirichlet_val_cell[nodes] = float(term.voltage_v)
            source_voltages.append(float(term.voltage_v))

        sink_entries: list[tuple[TerminalSpec, int, np.ndarray, np.ndarray]] = []
        for term in sinks:
            if term.layer not in layer_index:
                raise ValueError(
                    f"Sink terminal {term.name!r} references unknown layer {term.layer!r}."
                )
            if term.current_a is None:
                raise ValueError(f"Sink terminal {term.name!r} must specify current_a.")
            l_idx = layer_index[term.layer]
            nodes, weights = mesh.resolve_terminal_nodes(l_idx, term.region)
            if not len(nodes):
                raise ValueError(
                    f"Sink terminal {term.name!r} on layer {term.layer!r} does not overlap copper."
                )
            if np.any(is_dirichlet_cell[nodes]):
                raise ValueError(
                    f"Sink terminal {term.name!r} overlaps a source terminal "
                    f"on layer {term.layer!r}."
                )
            if not np.isfinite(term.current_a):
                raise ValueError("Sink current must be finite.")
            sink_entries.append((term, l_idx, nodes, weights))

        src_cell_ids = np.flatnonzero(is_dirichlet_cell)
        active_labels = set(int(labels[cid]) for cid in src_cell_ids)
        island_count = int(n_comp - len(active_labels))

        active_copper_flags = np.isin(labels, list(active_labels))
        active_mask = np.zeros((n_layers, ny, nx), dtype=bool)
        active_coords = copper_coords[active_copper_flags]
        active_mask[active_coords[:, 0], active_coords[:, 1], active_coords[:, 2]] = True

        n_active = int(np.count_nonzero(active_copper_flags))
        island_cell_count = int(n_copper - n_active)

        cell_current_inj = np.zeros(n_copper, dtype=np.float64)
        active_sink_entries: list[tuple[TerminalSpec, int, np.ndarray]] = []
        bound: list[tuple[TerminalSpec, np.ndarray, np.ndarray]] = []
        skipped_sinks: list[str] = []
        requested_sink_current = sum(float(term.current_a) for term, _, _, _ in sink_entries)

        for term, l_idx, nodes, weights in sink_entries:
            act = active_copper_flags[nodes]
            if not np.any(act):
                if ignore_disconnected_sinks:
                    skipped_sinks.append(term.name)
                    continue
                raise DisconnectedSinksError(
                    f"Sink terminal {term.name!r} on layer {term.layer!r} is electrically "
                    "disconnected from all voltage sources."
                )
            nodes, weights = nodes[act], weights[act]
            weights = weights / float(weights.sum())
            footprint = np.zeros((ny, nx), dtype=bool)
            footprint[copper_coords[nodes, 1], copper_coords[nodes, 2]] = True
            active_sink_entries.append((term, l_idx, footprint))
            bound.append((term, nodes, weights))

        if not active_sink_entries and not allow_empty_sinks:
            raise DisconnectedSinksError(
                "All sink terminals are electrically disconnected from voltage sources."
            )

        connected_sink_current = sum(float(term.current_a) for term, _, _ in active_sink_entries)
        if skipped_sinks and abs(connected_sink_current) > 0.0:
            current_scale = requested_sink_current / connected_sink_current
        else:
            current_scale = 1.0

        # Load specifications are magnitudes relative to the rail, not conventional current.
        polarity = -1.0 if max(source_voltages) < 0 else 1.0
        for term, nodes, weights in bound:
            np.add.at(cell_current_inj, nodes, -polarity * float(term.current_a) * current_scale * weights)

        unknown_mask_1d = active_copper_flags & (~is_dirichlet_cell)
        unknown_cell_ids = np.flatnonzero(unknown_mask_1d)
        n_unknown = len(unknown_cell_ids)
        unknown_idx = np.full(n_copper, -1, dtype=np.int64)
        unknown_idx[unknown_cell_ids] = np.arange(n_unknown, dtype=np.int64)

        base_rhs = cell_current_inj[unknown_cell_ids].copy()
        total_sink_current = sum(
            float(term.current_a) * current_scale for term, _, _ in active_sink_entries
        )
        min_sep = (
            float(min_hotspot_separation_mm)
            if min_hotspot_separation_mm is not None
            else max(2.0 * max(dx_mm, dy_mm), 1.0)
        )

        model = cls(
            mesh=mesh,
            active_mask=active_mask,
            active_copper_flags=active_copper_flags,
            island_count=island_count,
            island_cell_count=island_cell_count,
            src_cell_ids=src_cell_ids,
            is_dirichlet_cell=is_dirichlet_cell,
            dirichlet_val_cell=dirichlet_val_cell,
            source_voltages=source_voltages,
            unknown_cell_ids=unknown_cell_ids,
            unknown_idx=unknown_idx,
            base_rhs=base_rhs,
            active_sink_entries=active_sink_entries,
            skipped_sinks=tuple(skipped_sinks),
            current_scale=current_scale,
            total_sink_current=total_sink_current,
            default_solver=solver,
            amg_threshold=amg_threshold,
            default_top_n_hotspots=top_n_hotspots,
            min_hotspot_separation_mm=min_sep,
            terminal_nodes={id(term): (term, nodes, weights) for term, nodes, weights in bound},
        )
        model.source_terms = tuple(sources)
        return model

    @classmethod
    def from_board(
        cls,
        board: BoardGeometry,
        net: str,
        sources: Sequence[TerminalSpec] | None = None,
        sinks: Sequence[TerminalSpec] | None = None,
        *,
        source_refs: Sequence[str] = (),
        sink_refs: Sequence[str] = (),
        v_source: float = 3.3,
        total_current_a: float | None = None,
        sink_currents: Mapping[str, float] | None = None,
        sink_weights: Mapping[str, float] | None = None,
        dx_mm: float = 0.5,
        dy_mm: float = 0.5,
        bounds_mm: tuple[float, float, float, float] | None = None,
        grid_origin_mm: tuple[float, float] | None = None,
        subtract_foreign_via_antipads: bool = True,
        antipad_clearance_mm: float = 0.1,
        default_board_thickness_mm: float = 1.6,
        top_n_hotspots: int = 10,
        max_grid_cells: int = 500_000,
        auto_coarsen: bool = False,
        solver: str = "auto",
        ignore_disconnected_sinks: bool = False,
        discretization: BoardDiscretization | None = None,
        use_cut_cells: bool = True,
    ) -> CachedDCIRModel:
        """Build a cached 2.5D FVM model directly from a `BoardGeometry`."""
        require_assigned_net(net)
        if discretization is not None:
            discretization.check_board(board)
            if (
                not subtract_foreign_via_antipads
                or antipad_clearance_mm != 0.1
                or default_board_thickness_mm != 1.6
                or auto_coarsen
                or grid_origin_mm is not None
                or bounds_mm not in (None, discretization.bounds_mm)
            ):
                raise ValueError("Incompatible geometry overrides for shared discretization.")
            mesh = discretization.copper(net)
            if mesh.copper_mask.size > max_grid_cells:
                raise ValueError("Shared copper grid exceeds max_grid_cells.")
            layer_names = mesh.layer_names
        else:
            layer_specs, net_vias = build_board_layer_specs(
                board,
                net,
                subtract_foreign_via_antipads=subtract_foreign_via_antipads,
                antipad_clearance_mm=antipad_clearance_mm,
                default_board_thickness_mm=default_board_thickness_mm,
            )
            layer_names = tuple(spec.name for spec in layer_specs)
        resolved_sources, resolved_sinks, _ = resolve_board_terminals(
            board,
            net,
            sources=sources,
            sinks=sinks,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=v_source,
            total_current_a=total_current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            layer_names=layer_names,
        )
        if discretization is None:
            mesh = CopperMesh.from_specs(
                layer_specs,
                net_vias,
                dx_mm=dx_mm,
                dy_mm=dy_mm,
                bounds_mm=bounds_mm,
                grid_origin_mm=grid_origin_mm,
                default_board_thickness_mm=default_board_thickness_mm,
                max_grid_cells=max_grid_cells,
                auto_coarsen=auto_coarsen,
                use_cut_cells=use_cut_cells,
            )
        model = cls.from_mesh(
            mesh,
            resolved_sources,
            resolved_sinks,
            top_n_hotspots=top_n_hotspots,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        model.net = net
        return model

    def _prepare_temp_field(self, temp_c: float | np.ndarray) -> np.ndarray:
        if np.ndim(temp_c) == 0:
            return np.full((self.n_layers, self.ny, self.nx), float(temp_c), dtype=np.float64)
        temp_field = np.asarray(temp_c, dtype=np.float64)
        if temp_field.shape != (self.n_layers, self.ny, self.nx):
            raise ValueError(
                f"temp_c array shape {temp_field.shape} does not match grid "
                f"{(self.n_layers, self.ny, self.nx)}."
            )
        return temp_field

    def update_sigma(
        self,
        temp_c: float | np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[list[float]]]:
        """Recompute temperature-dependent conductivity & edge conductances without re-meshing.

        Returns ``(sigma, g_inplane, g_empty, g_via, seg_r)``; concatenating items 1..3 gives
        the conductance of every branch in ``all_u``/``all_v`` order.
        """
        sigma, g_in, g_via, seg_r = self.mesh.dc_conductances(self._prepare_temp_field(temp_c))
        return sigma, g_in, np.zeros(0, dtype=np.float64), g_via, seg_r

    def edge_node_mean(self, node_values: np.ndarray) -> np.ndarray:
        """Per-branch mean of a node field (owner value for cut-cell branches), all branches."""
        values = 0.5 * (node_values[self.all_u] + node_values[self.all_v])
        owned = self.all_owner >= 0
        if np.any(owned):
            values[owned] = node_values[self.all_owner[owned]]
        return values

    def terminal_nodes(
        self, term: TerminalSpec, l_idx: int, footprint: np.ndarray | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Active copper nodes and normalized weights a terminal binds to (cached)."""
        hit = self._terminal_nodes.get(id(term))
        if hit is not None and hit[0] is term:
            return hit[1], hit[2]
        nodes, weights = self.mesh.resolve_terminal_nodes(l_idx, term.region)
        act = self.active_copper_flags[nodes] if len(nodes) else np.zeros(0, dtype=bool)
        nodes, weights = nodes[act], weights[act]
        if not len(nodes) and footprint is not None:
            nodes = self.cell_id[l_idx, footprint & self.active_mask[l_idx]]
            weights = np.ones(len(nodes))
        if len(nodes):
            weights = weights / float(weights.sum())
        self._terminal_nodes[id(term)] = (term, nodes, weights)
        return nodes, weights

    def solve_with_temperature(
        self,
        temp_c: float | np.ndarray = 25.0,
        *,
        solver: str | None = None,
        top_n_hotspots: int | None = None,
        coupled_roi: CoupledRoiConfig | None = None,
        contact_calibration: ContactCalibration | None = None,
    ) -> DcIr25DResult:
        """Solve the default graph, or the opt-in trace/contact model at this temperature.

        A coupled configuration freezes the initial dual-flux marking across temperature
        iterations. A new model or a different configuration triggers a new selection.
        """
        temp_field = self._prepare_temp_field(temp_c)
        if coupled_roi is not None or contact_calibration is not None:
            # Trace subdomains work in a positive-rail frame. Mirror *all* fixed
            # potentials together; I^2R, drop magnitudes and KCL norms are invariant.
            native = self
            negative = self.v_ref < 0
            if negative:
                if self._adaptive_rail_view is None:
                    native = copy(self)
                    native.v_ref = -self.v_ref
                    native.source_terms = tuple(
                        replace(t, voltage_v=-t.voltage_v) for t in self.source_terms
                    )
                    native._terminal_nodes = dict(self._terminal_nodes)
                    self._adaptive_rail_view = native
                native = self._adaptive_rail_view
            adaptive = self._adaptive_dc
            if (adaptive is None or adaptive.config != coupled_roi
                    or adaptive.calibration != contact_calibration):
                adaptive = self._adaptive_dc = AdaptiveDC(native, coupled_roi, contact_calibration)
            result = adaptive.solve(native, temp_field, top_n_hotspots)
            # Convert the trace solver's legacy result contract at this public boundary.
            uniform = (
                float(temp_field.flat[0]) if np.all(temp_field == temp_field.flat[0]) else None
            )

            by_domain = (
                _trace_via_references(self, adaptive, result, temp_field)
                if uniform is None and self.via_meta
                else {}
            )
            default_ref = uniform if uniform is not None else float(np.mean(temp_field))

            def physical(dc):
                if negative:
                    dc.reference_voltage_v = -dc.reference_voltage_v
                    dc.voltage_v = -dc.voltage_v
                    dc.node_voltage_v = -dc.node_voltage_v
                    dc.sink_voltages_v = {k: -v for k, v in dc.sink_voltages_v.items()}
                    dc.hotspots = [replace(h, voltage_v=-h.voltage_v) for h in dc.hotspots]
                signed = -1 if negative else 1
                records = []
                for via in dc.via_currents:
                    data = {f.name: getattr(via, f.name) for f in fields(_ViaCurrentResult)}
                    data.update(
                        current_a=signed * via.current_a,
                        segment_currents_a={
                            k: signed * v for k, v in via.segment_currents_a.items()
                        },
                    )
                    ref_t, resistance_t = by_domain.get(id(dc), {}).get(
                        (via.via_id, via.x_mm, via.y_mm), (default_ref, default_ref)
                    )
                    records.append(
                        ViaCurrentResult(
                            **data, ref_temp_c=ref_t, resistance_ref_temp_c=resistance_t
                        )
                    )
                dc.via_currents = records

            physical(result)
            ref = result.roi_refinement
            if ref is not None:
                physical(ref.coarse_result)
                physical(ref.coupled_result)
                for roi in ref.rois:
                    physical(roi.fine_result)
                    roi.hotspots = roi.fine_result.hotspots
                    if negative:
                        roi.interface_currents_a = tuple(-i for i in roi.interface_currents_a)
                        roi.interface_voltages_v = tuple(-v for v in roi.interface_voltages_v)
            return result
        sigma_field, g_x, g_y, g_via, via_seg_r = self.update_sigma(temp_field)

        mat_csr, rhs = self.pattern.assemble(
            np.concatenate([g_x, g_y, g_via])[self.edge_active], self.base_rhs
        )

        sol_unknown, solver_used, residual_norm = self._spd_solver.solve(
            mat_csr,
            rhs,
            solver=solver or self.default_solver,
            amg_threshold=self.amg_threshold,
        )

        cell_voltage = np.full(self.n_copper, np.nan, dtype=np.float64)
        cell_voltage[self.src_cell_ids] = self.dirichlet_val_cell[self.src_cell_ids]
        cell_voltage[self.unknown_cell_ids] = sol_unknown

        return self.result_from_voltages(
            temp_field,
            (sigma_field, g_x, g_y, g_via, via_seg_r),
            cell_voltage,
            solver_used,
            residual_norm,
            top_n_hotspots=top_n_hotspots,
        )

    def project_edge_power(self, edge_power: np.ndarray) -> np.ndarray:
        """Conservative mapping for both losses and directional heat derivatives.

        Lattice faces split 50/50 between their cells. A cut piece's condensed branches sum
        to its non-negative local quadratic form and are credited to that piece's cell.
        """
        n = len(self.eu_in)
        inplane = edge_power[:n]
        shared = self.owner_in < 0
        if np.all(shared):
            half = 0.5 * inplane
            cell_joule = np.bincount(
                self.eu_in, weights=half, minlength=self.n_copper
            ) + np.bincount(self.ev_in, weights=half, minlength=self.n_copper)
        else:
            half_sh = 0.5 * inplane[shared]
            cell_joule = (
                np.bincount(self.eu_in[shared], weights=half_sh, minlength=self.n_copper)
                + np.bincount(self.ev_in[shared], weights=half_sh, minlength=self.n_copper)
                + np.bincount(
                    self.owner_in[~shared], weights=inplane[~shared], minlength=self.n_copper
                )
            )
        coords = self.copper_coords
        flat_idx = (coords[:, 0] * self.ny + coords[:, 1]) * self.nx + coords[:, 2]
        power = np.bincount(
            flat_idx, weights=cell_joule, minlength=int(np.prod(self.copper_mask.shape))
        ).reshape(self.copper_mask.shape)
        if not len(self.u_via):
            return power
        barrel = np.zeros(len(self.u_via))
        barrel[self.edge_active[self.n_inplane_edges :]] = edge_power[n:]
        for meta in self.via_meta:
            for seg in meta.segments:
                contact_heat = barrel[seg.edge_start : seg.edge_end] * (
                    0.5 / len(seg.traversed_layers)
                )
                for cells in (seg.u_cells, seg.v_cells):
                    rows, cols = self.copper_coords[cells, 1:].T
                    for layer in seg.traversed_layers:
                        np.add.at(power[layer], (rows, cols), contact_heat)
        return power

    def result_from_voltages(
        self,
        temp_field: np.ndarray,
        conductances: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[list[float]]],
        cell_voltage: np.ndarray,
        solver_used: str,
        residual_norm: float,
        *,
        top_n_hotspots: int | None = None,
        injections: np.ndarray | None = None,
        tied_groups: Sequence[np.ndarray] = (),
        reference_v: float | None = None,
        terminals: Sequence[tuple[TerminalSpec, int, np.ndarray]] | None = None,
    ) -> DcIr25DResult:
        """Recover fields and check edge work, also for externally solved port systems.

        For a port solution, injections include *both* ends of every supply. On an
        ideal equipotential contact the reaction is known only in aggregate.
        """
        sigma_field, g_x, g_y, g_via, via_seg_r = conductances
        all_g = np.concatenate([g_x, g_y, g_via])
        eg = all_g[self.edge_active]
        v_ref = self.v_ref if reference_v is None else reference_v
        polarity = -1.0 if v_ref < 0.0 else 1.0
        entries = self.active_sink_entries if terminals is None else terminals
        voltage_v = np.full((self.n_layers, self.ny, self.nx), np.nan, dtype=np.float64)
        coords = self.copper_coords
        # Extra pieces first, so a cell's largest active piece is the displayed potential.
        extra = np.flatnonzero(self.active_copper_flags[self.n_cells :]) + self.n_cells
        if len(extra):
            voltage_v[coords[extra, 0], coords[extra, 1], coords[extra, 2]] = cell_voltage[extra]
        prim = np.flatnonzero(self.active_copper_flags[: self.n_cells])
        voltage_v[coords[prim, 0], coords[prim, 1], coords[prim, 2]] = cell_voltage[prim]

        edge_dv = cell_voltage[self.eu] - cell_voltage[self.ev]
        edge_power = eg * edge_dv * edge_dv
        total_joule_w = float(np.sum(edge_power))

        source_current_a = float(
            np.sum(
                eg[self.src_out_u]
                * (cell_voltage[self.eu[self.src_out_u]] - cell_voltage[self.ev[self.src_out_u]])
            )
            + np.sum(
                eg[self.src_out_v]
                * (cell_voltage[self.ev[self.src_out_v]] - cell_voltage[self.eu[self.src_out_v]])
            )
        )

        joule_power_map_w = self.project_edge_power(edge_power)

        if self.has_cut_cells:
            j_mag, j_x, j_y = self._piece_current_density(cell_voltage, eg[:len(self.eu_in)])
        else:
            j_mag, j_x, j_y = self._lattice_current_density(voltage_v, sigma_field)

        via_results: list[ViaCurrentResult] = []
        mean_t = float(np.mean(temp_field))
        for meta, seg_r_list in zip(self.via_meta, via_seg_r, strict=True):
            via = meta.via
            sign = meta.direction_sign
            seg_currents: dict[tuple[str, str], float] = {}
            via_power = 0.0
            power_20c = 0.0
            total_r = 0.0
            connected = False

            for seg, r_seg in zip(meta.segments, seg_r_list, strict=True):
                e0 = seg.edge_start
                e1 = seg.edge_end
                u_slice = self.u_via[e0:e1]
                v_slice = self.v_via[e0:e1]
                g_slice = g_via[e0:e1]
                both_act = self.active_copper_flags[u_slice] & self.active_copper_flags[v_slice]
                if np.any(both_act):
                    connected = True
                    dv_s = cell_voltage[u_slice[both_act]] - cell_voltage[v_slice[both_act]]
                    i_seg = float(np.sum(g_slice[both_act] * dv_s)) * sign
                    p_seg = float(np.sum(g_slice[both_act] * dv_s * dv_s))
                else:
                    i_seg = 0.0
                    p_seg = 0.0
                key = (self.layer_names[seg.l_a], self.layer_names[seg.l_b])
                seg_currents[key] = i_seg
                via_power += p_seg
                power_20c += p_seg * seg.r_seg_20c / r_seg
                total_r += r_seg

            if not meta.segments:
                total_r = meta.r_nom_20c * (1.0 + CU_ALPHA_20C * (mean_t - 20.0))

            peak_seg_current = (
                max(seg_currents.values(), key=lambda val: abs(val)) if seg_currents else 0.0
            )
            via_results.append(
                ViaCurrentResult(
                    via_id=via.via_id,
                    net=via.net,
                    x_mm=via.x_mm,
                    y_mm=via.y_mm,
                    start_layer=via.start_layer,
                    end_layer=via.end_layer,
                    drill_mm=via.drill_mm,
                    pad_mm=via.pad_mm,
                    plating_m=via.plating_m,
                    barrel_length_m=meta.total_barrel_m,
                    resistance_ohm=total_r,
                    current_a=float(peak_seg_current),
                    joule_power_w=float(via_power),
                    ref_temp_c=(
                        20.0 + (via_power / power_20c - 1.0) / CU_ALPHA_20C
                        if power_20c > 0
                        else mean_t
                    ),
                    resistance_ref_temp_c=(
                        20.0
                        + (total_r / sum(seg.r_seg_20c for seg in meta.segments) - 1.0)
                        / CU_ALPHA_20C
                        if meta.segments
                        else mean_t
                    ),
                    connected=connected,
                    segment_currents_a=seg_currents,
                )
            )

        ir_drops = polarity * (v_ref - cell_voltage[self.active_copper_flags])
        max_ir_drop_v = float(np.max(ir_drops))

        sink_voltages_v: dict[str, float] = {}
        comp_weighted_v: dict[str, float] = {}
        comp_weight_sum: dict[str, float] = {}
        comp_pad_v_sum: dict[str, float] = {}
        comp_pad_count: dict[str, int] = {}

        for term, l_idx, act_overlap in entries:
            t_nodes, t_weights = self.terminal_nodes(term, l_idx, act_overlap)
            if len(t_nodes):
                v_term = float(t_weights @ cell_voltage[t_nodes])
            else:
                v_term = float(np.mean(voltage_v[l_idx, act_overlap]))
            sink_voltages_v[term.name] = v_term
            ref = term.name.split(".", 1)[0] if "." in term.name else term.name
            i_eff = abs(float(term.current_a) * self.current_scale)
            comp_weighted_v[ref] = comp_weighted_v.get(ref, 0.0) + i_eff * v_term
            comp_weight_sum[ref] = comp_weight_sum.get(ref, 0.0) + i_eff
            comp_pad_v_sum[ref] = comp_pad_v_sum.get(ref, 0.0) + v_term
            comp_pad_count[ref] = comp_pad_count.get(ref, 0) + 1

        component_ir_drops_mv: dict[str, float] = {}
        for ref in sorted(comp_pad_count):
            w_sum = comp_weight_sum[ref]
            v_comp = (
                comp_weighted_v[ref] / w_sum
                if w_sum > 0.0
                else comp_pad_v_sum[ref] / float(comp_pad_count[ref])
            )
            component_ir_drops_mv[ref] = float(polarity * (v_ref - v_comp) * 1.0e3)

        # Report source and load currents in the same rail-relative convention.
        source_current_a *= polarity
        total_current = self.total_sink_current
        if injections is not None:
            total_current = float(np.maximum(-injections, 0).sum())
            source_current_a = float(np.maximum(injections, 0).sum())
        sink_current = sum(float(term.current_a) * self.current_scale for term, _, _ in entries)
        if abs(sink_current) > 0.0:
            weighted_sink_v = (
                sum(
                    (float(term.current_a) * self.current_scale) * sink_voltages_v[term.name]
                    for term, _, _ in entries
                )
                / sink_current
            )
            sink_avg_ir_drop_v = float(polarity * (v_ref - weighted_sink_v))
        else:
            sink_avg_ir_drop_v = 0.0
        effective_r = float(total_joule_w / total_current**2) if total_current else 0.0

        peak_j = float(np.nanmax(j_mag)) if np.any(np.isfinite(j_mag)) else 0.0
        hotspots = _extract_top_hotspots(
            layer_names=self.layer_names,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            j_mag=j_mag,
            voltage_v=voltage_v,
            joule_map_w=joule_power_map_w,
            v_ref=v_ref,
            top_n=self.default_top_n_hotspots if top_n_hotspots is None else top_n_hotspots,
            min_separation_mm=self.min_hotspot_separation_mm,
        )

        if polarity < 0:
            hotspots = [replace(h, ir_drop_mv=-h.ir_drop_mv) for h in hotspots]

        # Check edge currents directly, independent of the assembled matrix norm.
        net_current = np.zeros(self.n_copper)
        edge_current = eg * edge_dv
        np.add.at(net_current, self.eu, edge_current)
        np.add.at(net_current, self.ev, -edge_current)
        if injections is None:
            mismatch = net_current[self.unknown_cell_ids] - self.base_rhs
            # Shift by V_ref for cancellation safety, preserving unequal Dirichlet voltages.
            src = self.src_cell_ids
            work = np.sum(net_current[src] * (cell_voltage[src] - v_ref))
            work += np.sum(self.base_rhs * (cell_voltage[self.unknown_cell_ids] - v_ref))
            current_scale = float(np.sum(np.abs(self.base_rhs)))
        else:
            mismatch = net_current - injections
            for group in tied_groups:
                error = mismatch[group].sum()
                mismatch[group] = 0
                mismatch[group[0]] = error
            active = self.active_copper_flags
            work = np.sum(injections[active] * (cell_voltage[active] - v_ref))
            current_scale = float(np.sum(np.abs(injections)))
        max_kcl = float(np.max(np.abs(mismatch), initial=0.0))
        port_error = abs(source_current_a - total_current)
        work_error = abs(float(work) - total_joule_w)
        map_error = abs(float(joule_power_map_w.sum()) - total_joule_w)
        current_tol = 1e-9 + 1e-6 * current_scale
        power_tol = 1e-12 + 1e-6 * abs(total_joule_w)
        balance = DcBalance(
            max_kcl,
            port_error,
            work_error,
            map_error,
            bool(
                np.isfinite(residual_norm)
                and residual_norm <= 1e-8
                and max_kcl <= current_tol
                and port_error <= current_tol
                and work_error <= power_tol
                and map_error <= power_tol
            ),
        )
        return DcIr25DResult(
            balance=balance,
            layer_names=self.layer_names,
            layer_thicknesses_m=tuple(float(t) for t in self.thicknesses_m),
            layer_z_mm=self.layer_z_mm,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            copper_mask=self.copper_mask,
            active_mask=self.active_mask,
            voltage_v=voltage_v,
            current_density_a_per_mm2=j_mag,
            current_density_x_a_per_mm2=j_x,
            current_density_y_a_per_mm2=j_y,
            joule_power_map_w=joule_power_map_w,
            max_ir_drop_v=max_ir_drop_v,
            sink_avg_ir_drop_v=sink_avg_ir_drop_v,
            effective_resistance_ohm=effective_r,
            total_current_a=float(total_current),
            source_current_a=source_current_a,
            joule_power_w=total_joule_w,
            peak_current_density_a_per_mm2=peak_j,
            active_cell_count=self.n_active,
            island_count=self.island_count,
            island_cell_count=self.island_cell_count,
            via_currents=via_results,
            hotspots=hotspots,
            solver_used=solver_used,
            residual_norm=residual_norm,
            reference_voltage_v=v_ref,
            skipped_sinks=self.skipped_sinks,
            sink_voltages_v=sink_voltages_v,
            component_ir_drops_mv=component_ir_drops_mv,
            conductance_scale=self.conductance_scale,
            node_voltage_v=cell_voltage,
        )

    def _build_density_stencil(self):
        """Map condensed branch currents to oriented physical copper openings.

        A local branch from neighbours a to b of owner k contributes a->k->b, not
        a diagonal face from a to b. Multiple openings between one node pair share
        the unresolved net flux by open width; this does not resolve crowding
        within an opening.
        """
        import shapely

        m = self.mesh
        u = np.r_[self.u_x, self.u_y]
        v = np.r_[self.v_x, self.v_y]
        active = self.active_copper_flags[u] & self.active_copper_flags[v]
        u, v = u[active], v[active]
        coords = self.copper_coords
        t_mm = self.thicknesses_m[coords[u, 0]] * 1e3
        width = np.r_[self.geom_x * self.dx_mm, self.geom_y * self.dy_mm][active] / (t_mm * 1e-3)
        axis = np.repeat([0, 1], [len(self.u_x), len(self.u_y)])[active]
        start = np.r_[m.open_x_lo_mm, m.open_y_lo_mm][active]
        xc, yc = self.x_coords_mm[coords[:, 2]], self.y_coords_mm[coords[:, 1]]
        mid = np.column_stack(
            (
                np.where(axis == 0, xc[u] + self.dx_mm / 2, start + width / 2),
                np.where(axis == 1, yc[u] + self.dy_mm / 2, start + width / 2),
            )
        )
        center = np.column_stack((xc, yc))
        pieces = [(node, poly) for bucket in m.cut_cells.values() for node, poly, _ in bucket]
        if pieces:
            ids, polys = zip(*pieces, strict=True)
            center[list(ids)] = shapely.get_coordinates(shapely.centroid(polys))

        def pair(a, b):
            return np.minimum(a, b) * np.int64(self.n_copper) + np.maximum(a, b)

        keys, group = np.unique(pair(u, v), return_inverse=True)
        # Width fractions convert oriented net pair current to individual face flux.
        face_sign_frac = (
            np.where(u < v, 1.0, -1.0) * width / np.bincount(group, weights=width)[group]
        )
        a, b, k = self.eu_in, self.ev_in, self.owner_in
        shared = k < 0
        left = ~shared & (a != k)
        right = ~shared & (b != k)
        i_branch = np.r_[np.flatnonzero(shared), np.flatnonzero(left), np.flatnonzero(right)]
        first, last = np.r_[a[shared], a[left], k[right]], np.r_[b[shared], k[left], b[right]]
        ii = np.searchsorted(keys, pair(first, last))
        if not np.array_equal(keys[ii], pair(first, last)):
            raise ValueError("Condensed branch does not map to an open copper face.")
        return (
            u,
            v,
            width * t_mm,
            group,
            face_sign_frac,
            i_branch,
            ii,
            np.where(first < last, 1.0, -1.0),
            mid - center[u],
            mid - center[v],
        )

    def _piece_current_density(
        self, cell_voltage: np.ndarray, conductance: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """First flux moment divided by piece volume, with a face-throat lower bound (A/mm2)."""
        if self._density_stencil is None:
            self._density_stencil = self._build_density_stencil()
        u, v, area, group, frac, idx, target, sign, arm_u, arm_v = self._density_stencil
        branch = conductance * (cell_voltage[self.eu_in] - cell_voltage[self.ev_in])
        flux = np.bincount(target, weights=sign * branch[idx], minlength=len(u))[group] * frac
        coords = self.copper_coords
        volume = self.mesh.node_area_mm2 * (self.thicknesses_m[coords[:, 0]] * 1e3)
        comps = []
        moment = []
        throat = np.zeros(self.n_copper)
        # A split face can include a zero-width endpoint alongside an open
        # interval. Its flux fraction is zero. Do not turn 0/0 into NaN and
        # discard the finite density of both adjacent copper pieces.
        face_density = np.divide(
            np.abs(flux), area, out=np.zeros_like(flux), where=area > 0
        )
        for nodes in (u, v):
            np.maximum.at(throat, nodes, face_density)
        for d in (0, 1):
            comp = np.bincount(u, weights=flux * arm_u[:, d], minlength=self.n_copper)
            comp -= np.bincount(v, weights=flux * arm_v[:, d], minlength=self.n_copper)
            comps.append(comp)
            moment.append(comp / volume)
        magnitude = np.maximum(np.hypot(*moment), throat)
        shape = self.copper_mask.shape
        raster = np.full(shape, np.nan, dtype=np.float64)
        act = self.active_copper_flags
        act_idx = tuple(coords[act].T)
        np.fmax.at(raster, act_idx, magnitude[act])

        # Volume-weighted average of signed vector components for cells with multiple pieces.
        vol_sum = np.zeros(shape, dtype=np.float64)
        cx_sum = np.zeros(shape, dtype=np.float64)
        cy_sum = np.zeros(shape, dtype=np.float64)
        np.add.at(vol_sum, act_idx, volume[act])
        np.add.at(cx_sum, act_idx, comps[0][act])
        np.add.at(cy_sum, act_idx, comps[1][act])
        has_vol = vol_sum > 0.0
        jx_raster = np.full(shape, np.nan, dtype=np.float64)
        jy_raster = np.full(shape, np.nan, dtype=np.float64)
        jx_raster[has_vol] = cx_sum[has_vol] / vol_sum[has_vol]
        jy_raster[has_vol] = cy_sum[has_vol] / vol_sum[has_vol]
        return raster, jx_raster, jy_raster

    def _lattice_current_density(
        self, voltage_v: np.ndarray, sigma_field: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        shape = (self.n_layers, self.ny, self.nx)
        j_mag = np.full(shape, np.nan, dtype=np.float64)
        j_x = np.full(shape, np.nan, dtype=np.float64)
        j_y = np.full(shape, np.nan, dtype=np.float64)
        jx_sum = np.zeros(shape, dtype=np.float64)
        if np.any(self.valid_dx):
            dv_x = voltage_v[:, :, 1:] - voltage_v[:, :, :-1]
            s_harm_x = (
                2.0
                * sigma_field[:, :, :-1]
                * sigma_field[:, :, 1:]
                / (sigma_field[:, :, :-1] + sigma_field[:, :, 1:])
            )
            jx_edge = np.where(self.valid_dx, -s_harm_x * dv_x / self.dx_m, 0.0)
            jx_sum[:, :, :-1] += jx_edge
            jx_sum[:, :, 1:] += jx_edge

        jy_sum = np.zeros(shape, dtype=np.float64)
        if np.any(self.valid_dy):
            dv_y = voltage_v[:, 1:, :] - voltage_v[:, :-1, :]
            s_harm_y = (
                2.0
                * sigma_field[:, :-1, :]
                * sigma_field[:, 1:, :]
                / (sigma_field[:, :-1, :] + sigma_field[:, 1:, :])
            )
            jy_edge = np.where(self.valid_dy, -s_harm_y * dv_y / self.dy_m, 0.0)
            jy_sum[:, :-1, :] += jy_edge
            jy_sum[:, 1:, :] += jy_edge

        jx_cell = jx_sum / self.jx_denom
        jy_cell = jy_sum / self.jy_denom
        j_x[self.active_mask] = jx_cell[self.active_mask] * 1.0e-6
        j_y[self.active_mask] = jy_cell[self.active_mask] * 1.0e-6
        j_mag[self.active_mask] = np.hypot(j_x[self.active_mask], j_y[self.active_mask])
        return j_mag, j_x, j_y


def solve_dc_ir_25d(
    layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
    sources: Sequence[TerminalSpec],
    sinks: Sequence[TerminalSpec],
    vias: Sequence[ViaSpec | Via] = (),
    *,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    temp_c: float | np.ndarray = 25.0,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    trace_cap_style: str = "round",
    ignore_disconnected_sinks: bool = False,
    use_cut_cells: bool = True,
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
) -> DcIr25DResult:
    """Solve coupled multi-layer 2.5D DC conduction with via barrels and island exclusion.

    Polygon/trace copper uses conservative cut cells by default (``use_cut_cells``):
    sub-cell moats stay open and oblique copper keeps its true sheet resistance.
    """
    model = CachedDCIRModel.from_specs(
        layers=layers,
        sources=sources,
        sinks=sinks,
        vias=vias,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        bounds_mm=bounds_mm,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        min_hotspot_separation_mm=min_hotspot_separation_mm,
        max_grid_cells=max_grid_cells,
        auto_coarsen=auto_coarsen,
        solver=solver,
        amg_threshold=amg_threshold,
        trace_cap_style=trace_cap_style,
        ignore_disconnected_sinks=ignore_disconnected_sinks,
        use_cut_cells=use_cut_cells,
    )
    return model.solve_with_temperature(
        temp_c=temp_c, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
    )

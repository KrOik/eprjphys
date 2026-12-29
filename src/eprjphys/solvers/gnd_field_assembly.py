"""Shared public GND mesh construction and frequency-domain field assembly helpers."""

from __future__ import annotations

import base64
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, Pad, TraceSegment
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.decap_ports import DecapPorts, contacts
from eprjphys.solvers.gnd_decap_helpers import (
    DecapElement,
    _is_dc_supply_rail_net,
    _is_phase_node_name,
    dielectric_between_layers,
    is_connector_component,
    layer_effective_return_heights_m,
)
from eprjphys.solvers.gnd_identification import (
    GndNoiseIdentification,
    GndPortCache,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    auto_identify_gnd_noise_setup,
)
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    LayerCopperSpec,
    build_board_layer_specs,
)
from eprjphys.solvers.mesh_geometry import (
    CachedViaMeta,
    pad_copper_layer,
    to_polygon_geom,
)
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_linear import ReturnPattern
from eprjphys.solvers.return_planes import MU_0, PlaneStack, SheetCoupling, build_planes

__all__ = [
    "GndMesh",
    "build_frequency_pattern",
    "build_gnd_mesh",
    "build_trace_mutual_stencils",
    "compute_2d_fields_for_freq",
    "copper_admittances",
    "decap_admittance_s",
    "decap_pair",
    "field_grid",
    "frequency_system",
    "horizontal_currents",
    "pack_field_frame",
    "power_via_admittances",
    "prepare_scan",
    "sheet_admittances",
    "sheet_impedance_ohm_per_sq",
    "skin_depth_m",
]


def skin_depth_m(freq_hz: float, temp_c: float = 25.0) -> float:
    """Copper electromagnetic skin depth (m) at *freq_hz* and *temp_c*."""
    if freq_hz <= 0.0:
        return math.inf
    rho = copper_resistivity(temp_c)
    return math.sqrt(rho / (math.pi * freq_hz * MU_0))


def sheet_impedance_ohm_per_sq(
    freq_hz: float,
    thickness_m: float,
    h_eff_m: float,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> complex:
    """Complex sheet impedance (Ohm/sq) for a copper plane of thickness *thickness_m*.

    Uses the exact 1D finite-slab skin-effect surface impedance:
    ``Z_int(f) = (rho / t) * ((1 + j) u / tanh((1 + j) u))`` with ``u = t / delta(f)``,
    plus parallel-plate external cavity inductance ``j * omega * mu_0 * h_eff_m``.
    At ``freq_hz == 0`` this equals ``rho / t + 0j`` identically.
    """
    t = max(float(thickness_m), 1.0e-7)
    rho = copper_resistivity(temp_c)
    r_dc = rho / t
    if freq_hz <= 0.0:
        return complex(r_dc, 0.0)

    omega = 2.0 * math.pi * freq_hz
    if include_skin_effect:
        delta = math.sqrt(rho / (math.pi * freq_hz * MU_0))
        u = t / max(delta, 1.0e-12)
        if u < 1.0e-4:
            z_int = complex(r_dc, omega * MU_0 * t / 3.0)
        elif u > 25.0:
            r_s = rho / delta
            z_int = complex(r_s, r_s)
        else:
            gamma_t = complex(u, u)
            z_int = r_dc * (gamma_t / np.tanh(gamma_t))
        if not include_inductance:
            z_int = complex(z_int.real, 0.0)
    else:
        z_int = complex(r_dc, 0.0)

    l_ext = MU_0 * max(float(h_eff_m), 0.0) if include_inductance else 0.0
    return complex(z_int.real, z_int.imag + omega * l_ext)


def decap_admittance_s(decap: DecapElement, freq_hz: float) -> complex:
    """Series RLC admittance ``1 / (ESR + j*omega*ESL + 1/(j*omega*C))`` of a decoupling cap."""
    if freq_hz <= 0.0 or decap.capacitance_f <= 0.0:
        return 0.0j
    omega = 2.0 * math.pi * freq_hz
    z = complex(
        max(decap.esr_ohm, 1.0e-4),
        omega * max(decap.esl_h, 0.0) - 1.0 / (omega * decap.capacitance_f),
    )
    return 1.0 / z


@dataclass(slots=True)
class _ViaTransfer:
    """Frequency-independent mapping from contact edges to dielectric gaps."""

    contacts: list[tuple[np.ndarray, np.ndarray]]
    segment_ids: np.ndarray
    gap_ids: np.ndarray
    direction: np.ndarray
    plane_pair: np.ndarray
    n_gaps: int

    @classmethod
    def build(cls, via_meta, active_mask):
        counts = np.count_nonzero(active_mask, axis=(1, 2))
        planes = counts >= max(16, int(0.05 * counts.max()))
        multi = np.count_nonzero(planes) >= 2
        segments = [seg for meta in via_meta for seg in meta.segments]
        groups: dict[int, list[int]] = {}
        ids, gaps, signs, pairs = [], [], [], []
        for i, seg in enumerate(segments):
            groups.setdefault(seg.edge_end - seg.edge_start, []).append(i)
            lo, hi = sorted((seg.l_a, seg.l_b))
            for gap in range(lo, hi):
                ids.append(i)
                gaps.append(gap)
                signs.append(1 if seg.l_a < seg.l_b else -1)
                pairs.append(not multi or (planes[lo] and planes[hi]))
        # Keep each segment's original contact order and np.sum reduction.
        contacts = []
        for width, group in groups.items():
            starts = np.array([segments[i].edge_start for i in group])
            contacts.append((np.asarray(group), starts[:, None] + np.arange(width)))
        return cls(contacts, np.asarray(ids, int), np.asarray(gaps, int),
                   np.asarray(signs, float), np.asarray(pairs, bool), max(1, len(counts) - 1))

    def transfer(self, currents):
        segments = np.empty(sum(len(group) for group, _ in self.contacts), complex)
        for group, edges in self.contacts:
            segments[group] = np.sum(currents[edges], axis=1)
        signed = self.direction * segments[self.segment_ids]
        magnitudes = np.abs(signed)
        # Preserve barrel order within each gap, including reverse and blind vias.
        keep = self.plane_pair
        absolute = np.bincount(self.gap_ids[keep], magnitudes[keep], minlength=self.n_gaps)
        if absolute.max() <= 1e-12:
            keep = slice(None)
            absolute = np.bincount(self.gap_ids, magnitudes, minlength=self.n_gaps)
        net = np.zeros(self.n_gaps, complex)
        np.add.at(net, self.gap_ids[keep], signed[keep])
        return float(np.max(np.abs(net))), float(np.max(np.maximum(np.abs(net), 0.5 * absolute)))


@dataclass(slots=True)
class GndMesh:
    layer_names: tuple[str, ...]
    layer_thicknesses_m: tuple[float, ...]
    layer_z_mm: tuple[float, ...]
    layer_h_eff_m: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    copper_mask: np.ndarray  # (L, ny, nx) bool
    conductance_scale: np.ndarray  # (L, ny, nx) float64
    active_mask: np.ndarray  # (L, ny, nx) bool
    node_id: np.ndarray  # (L, ny, nx) int32, -1 if inactive
    n_gnd_nodes: int
    # Horizontal edges within GND layers: (u, v, layer_idx, geom_factor, dir_axis)
    h_u: np.ndarray
    h_v: np.ndarray
    h_layer: np.ndarray
    h_geom: np.ndarray  # (dy/dx or dx/dy) * harmonic_scale
    h_axis: np.ndarray  # 0 = x-edge, 1 = y-edge
    # Vertical GND stitching vias: (u, v, drill_mm, barrel_len_m, plating_m)
    via_weight: np.ndarray  # distributed contact fractions sum to one per barrel segment
    via_count: int
    via_meta: tuple[CachedViaMeta, ...]
    via_transfer: _ViaTransfer
    dc_labels: np.ndarray
    via_u: np.ndarray
    via_v: np.ndarray
    via_drill_mm: np.ndarray
    via_len_m: np.ndarray
    via_plating_m: np.ndarray
    planes: PlaneStack
    coupling: SheetCoupling
    ac_u: np.ndarray
    ac_v: np.ndarray
    ac_layer: np.ndarray
    ac_geom: np.ndarray
    has_cavity: bool
    n_cav_nodes: int
    ideal_rails: tuple[str, ...]
    # Decoupling cap links between GND node and cavity node
    decap_u: np.ndarray
    decap_v: np.ndarray
    decap_specs: tuple[DecapElement, ...]
    decap_ports: DecapPorts
    # Reference Dirichlet nodes (0 V)
    ref_gnd_nodes: np.ndarray
    ref_cav_nodes: np.ndarray
    # Cell lookup helpers for spatial snapshots
    active_coords: np.ndarray  # (n_gnd_nodes, 3) -> (l, r, c)
    dielectric_gaps: tuple[tuple[float, float, float], ...]
    density_map: csr_matrix | None = None
    agg_port_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))
    agg_ret_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))
    vic_ref_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))


def _nearest_active_node(
    active_mask: np.ndarray,
    node_id: np.ndarray,
    layer_names: Sequence[str],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    layer: str,
    x_mm: float,
    y_mm: float,
) -> tuple[int, int, int, int] | None:
    """Return ``(node_idx, l_idx, r, c)`` for active GND cell nearest ``(layer, x_mm, y_mm)``."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    c0 = int(np.clip(np.argmin(np.abs(x_coords_mm - x_mm)), 0, nx - 1))
    r0 = int(np.clip(np.argmin(np.abs(y_coords_mm - y_mm)), 0, ny - 1))

    l_candidates: list[int] = []
    if layer in layer_names:
        l_candidates.append(layer_names.index(layer))
    for i in range(len(layer_names)):
        if i not in l_candidates:
            l_candidates.append(i)

    # Fast hit on exact cell.
    for li in l_candidates:
        if active_mask[li, r0, c0]:
            return int(node_id[li, r0, c0]), li, r0, c0

    # Nearest active cell on preferred layer, else any active layer.
    for li in l_candidates:
        ys, xs = np.nonzero(active_mask[li])
        if len(xs) == 0:
            continue
        d2 = (x_coords_mm[xs] - x_mm) ** 2 + (y_coords_mm[ys] - y_mm) ** 2
        best = int(np.argmin(d2))
        r_b, c_b = int(ys[best]), int(xs[best])
        return int(node_id[li, r_b, c_b]), li, r_b, c_b
    return None


def decap_pair(
    cap, active_mask, node_id, layer_names, x_coords, y_coords, z_map_mm, planes,
    n_gnd_nodes, ideal,
):
    """Project a routed mounting pair using the same law during remesh and port edits."""
    layer_z_mm = [z_map_mm[name] for name in layer_names]
    gl, gx, gy = cap.ground_contact or (cap.layer, cap.x_mm, cap.y_mm)
    hit = _nearest_active_node(
        active_mask, node_id, layer_names, x_coords, y_coords, gl, gx, gy
    )
    if hit is None:
        return None
    pl, px, py = cap.power_contact or (cap.layer, cap.x_mm, cap.y_mm)
    ri = planes.rails.index(cap.power_net) + 1 if cap.power_net in planes.rails else -1
    li, rr, cc = np.nonzero(planes.rail_id == ri)
    if len(li):
        distance = (
            (x_coords[cc] - px) ** 2
            + (y_coords[rr] - py) ** 2
            + (np.asarray(layer_z_mm)[li] - z_map_mm.get(pl, 0.0)) ** 2
        )
        if cap.power_contact and pl in layer_names:
            distance[li != layer_names.index(pl)] = np.inf
        nearest = int(np.argmin(distance))
        if not math.isfinite(distance[nearest]):
            return None
        port = int(planes.nodes[li[nearest], rr[nearest], cc[nearest]])
    else:
        # No exported plane for this rail. Keep an explicit ideal supply terminal,
        # without inventing a copper sheet or capacitance across the board.
        port = ideal.setdefault(
            cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal)
        )
    return hit[0], port


def _pad_hole_geom(pad: Pad) -> BaseGeometry | None:
    """Return the physical drill/slot polygon for *pad*, preserving oblong slot orientation."""
    if len(pad.drill_outline_mm) >= 3:
        g = to_polygon_geom(pad.drill_outline_mm)
        if not g.is_empty:
            return g
    if pad.drill_mm > 0.0:
        return Point(pad.x_mm, pad.y_mm).buffer(0.5 * pad.drill_mm, quad_segs=16)
    return None


def _pad_copper_geom(pad: Pad) -> BaseGeometry | None:
    """Return the exact copper silhouette polygon for *pad*."""
    if pad.copper_polygons:
        parts = [to_polygon_geom(cp) for cp in pad.copper_polygons]
        parts = [g for g in parts if not g.is_empty]
        if parts:
            return unary_union(parts) if len(parts) > 1 else parts[0]
    if pad.width_mm > 0.0 and pad.height_mm > 0.0:
        g = to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
        if not g.is_empty:
            return g
    return None


def _apply_gnd_hole_and_slot_geometry(
    board: BoardGeometry,
    gnd_net: str,
    layer_specs: Sequence[LayerCopperSpec],
    net_vias: Sequence[Any],
    *,
    subtract_foreign_antipads: bool,
    antipad_clearance_mm: float,
) -> list[LayerCopperSpec]:
    """Refine GND layer specs for oblong/slotted pads, NPTH/foreign holes, and board cutouts.

    Fixes three rasterization artifacts around slotted/oblong mounting holes:
    1. Strips redundant oversized circular pad disks that ``build_board_layer_specs`` appends for
       synthetic ``is_tht_pad`` vias (where ``via.pad_mm = max(w, h)`` bleeds outside oblong pads).
    2. Subtracts exact routed/slotted drill outlines (``pad.drill_outline_mm``) and board cutouts
       (``board.outline.cutouts_mm``) across all layers instead of leaving uncarved copper inside
       milled slots or approximating foreign slots as circular antipads.
    3. Preserves copper annular rings and plated vertical barrel connectivity for same-net GND
       slotted pads by carving only the physical slot opening (zero clearance).
    """
    n_layers = len(layer_specs)
    if n_layers == 0:
        return list(layer_specs)

    layer_idx_map = {spec.name: i for i, spec in enumerate(layer_specs)}
    clearance = max(float(antipad_clearance_mm), 0.0)

    # Identify spurious circular disks added for synthetic is_tht_pad vias whose pad copper is
    # already represented accurately by pad.copper_polygons / pad bbox.
    gnd_tht_pad_xy = [
        (p.x_mm, p.y_mm)
        for p in board.pads
        if p.net == gnd_net and (p.drill_mm > 0.0 or len(p.drill_outline_mm) >= 3)
    ]
    spurious_tht_disks: set[tuple[float, float, float]] = set()
    for via in net_vias:
        if (
            getattr(via, "is_tht_pad", False)
            and via.pad_mm > 0.0
            and any(
                abs(via.x_mm - px) < 0.05 and abs(via.y_mm - py) < 0.05
                for px, py in gnd_tht_pad_xy
            )
        ):
            spurious_tht_disks.add((via.x_mm, via.y_mm, 0.5 * via.pad_mm))

    per_layer_voids: list[list[BaseGeometry]] = [[] for _ in range(n_layers)]

    # 1. Board outline internal cutouts pierce all copper layers.
    if board.outline is not None:
        for ring in board.outline.cutouts_mm:
            if len(ring) >= 3:
                g = to_polygon_geom(ring)
                if not g.is_empty:
                    for voids in per_layer_voids:
                        voids.append(g)

    # 2. Foreign vias (regular vias, plus any standalone foreign is_tht_pad without a Pad record).
    foreign_pad_xy = [
        (p.x_mm, p.y_mm)
        for p in board.pads
        if p.net != gnd_net and (p.drill_mm > 0.0 or len(p.drill_outline_mm) >= 3)
    ]
    if subtract_foreign_antipads:
        for fvia in board.vias:
            if fvia.net == gnd_net:
                continue
            if getattr(fvia, "is_tht_pad", False) and any(
                abs(fvia.x_mm - px) < 0.05 and abs(fvia.y_mm - py) < 0.05
                for px, py in foreign_pad_xy
            ):
                # Handled below with exact oblong/slotted pad & drill geometry.
                continue
            if fvia.start_layer in layer_idx_map and fvia.end_layer in layer_idx_map:
                lo = min(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                hi = max(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                r_ap = max(0.5 * fvia.pad_mm, 0.5 * fvia.drill_mm) + clearance
                if r_ap > 0.0:
                    ap = Point(fvia.x_mm, fvia.y_mm).buffer(r_ap, quad_segs=12)
                    for l_i in range(lo, hi + 1):
                        per_layer_voids[l_i].append(ap)

    # 3. Drilled / slotted pads: NPTH, unassigned, foreign-net, and same-net physical slot openings.
    for pad in board.pads:
        hole_geom = _pad_hole_geom(pad)
        if hole_geom is None or hole_geom.is_empty:
            continue

        is_unassigned = not pad.net or is_unassigned_net_name(pad.net)
        if not pad.plated or is_unassigned:
            void_geom = (
                hole_geom.buffer(clearance, quad_segs=12)
                if (subtract_foreign_antipads and clearance > 0.0)
                else hole_geom
            )
            for voids in per_layer_voids:
                voids.append(void_geom)
        elif pad.net != gnd_net:
            if subtract_foreign_antipads:
                pad_geom = _pad_copper_geom(pad)
                outer_base = (
                    unary_union([pad_geom, hole_geom]) if pad_geom is not None else hole_geom
                )
                outer_void = (
                    outer_base.buffer(clearance, quad_segs=12) if clearance > 0.0 else outer_base
                )
                inner_void = (
                    hole_geom.buffer(clearance, quad_segs=12) if clearance > 0.0 else hole_geom
                )
                for l_i in range(n_layers):
                    if l_i in (0, n_layers - 1):
                        per_layer_voids[l_i].append(outer_void)
                    else:
                        per_layer_voids[l_i].append(inner_void)
        else:
            # Same-net plated THT/slotted pad: carve only the physical milled/drilled hole interior
            # (zero clearance) so the copper annular ring and plated barrel stay intact.
            has_annular_ring = len(pad.drill_outline_mm) >= 3 or (
                pad.width_mm > pad.drill_mm + 1.0e-3 and pad.height_mm > pad.drill_mm + 1.0e-3
            )
            if has_annular_ring:
                for voids in per_layer_voids:
                    voids.append(hole_geom)

    refined: list[LayerCopperSpec] = []
    for l_i, spec in enumerate(layer_specs):
        polys = (
            [p for p in spec.polygons if not (isinstance(p, tuple) and p in spurious_tht_disks)]
            if spurious_tht_disks
            else list(spec.polygons)
        )
        antipads = list(spec.antipads)
        if per_layer_voids[l_i]:
            antipads.extend(per_layer_voids[l_i])
        refined.append(
            LayerCopperSpec(
                name=spec.name,
                thickness_m=spec.thickness_m,
                polygons=polys,
                traces=spec.traces,
                antipads=antipads,
                z_mm=spec.z_mm,
                copper_mask=spec.copper_mask,
                tcr_per_c=spec.tcr_per_c,
            )
        )
    return refined


def _native_gnd_copper(board, gnd_net, cfg, factor):
    """Build the AC-native hole, slot and antipad raster on its own bounds."""
    layer_specs, net_vias = build_board_layer_specs(
        board,
        gnd_net,
        subtract_foreign_via_antipads=False,
        antipad_clearance_mm=cfg.antipad_clearance_mm,
        default_board_thickness_mm=cfg.default_board_thickness_mm,
    )
    layer_specs = _apply_gnd_hole_and_slot_geometry(
        board,
        gnd_net,
        layer_specs,
        net_vias,
        subtract_foreign_antipads=cfg.subtract_foreign_via_antipads,
        antipad_clearance_mm=cfg.antipad_clearance_mm,
    )
    # Determine bounding box from actual GND copper features (polys, traces, vias, pads).
    # Never rely solely on board.outline because some EDA exports offset or mirror outline Y.
    xs_bb: list[float] = []
    ys_bb: list[float] = []
    for sp in layer_specs:
        for p in sp.polygons:
            g = to_polygon_geom(p)
            if not g.is_empty:
                gx0, gy0, gx1, gy1 = g.bounds
                xs_bb.extend((gx0, gx1))
                ys_bb.extend((gy0, gy1))
        for tr in sp.traces:
            if isinstance(tr, TraceSegment):
                hw = 0.5 * max(tr.width_mm, 0.0)
                xs_bb.extend(
                    (
                        tr.start_mm[0] - hw,
                        tr.start_mm[0] + hw,
                        tr.end_mm[0] - hw,
                        tr.end_mm[0] + hw,
                    )
                )
                ys_bb.extend(
                    (
                        tr.start_mm[1] - hw,
                        tr.start_mm[1] + hw,
                        tr.end_mm[1] - hw,
                        tr.end_mm[1] + hw,
                    )
                )
    for via in net_vias:
        r_v = 0.5 * max(via.pad_mm, via.drill_mm, 0.2)
        xs_bb.extend((via.x_mm - r_v, via.x_mm + r_v))
        ys_bb.extend((via.y_mm - r_v, via.y_mm + r_v))
    if not xs_bb:
        bb = board.bounding_box_mm()
        if bb is None:
            raise ValueError("BoardGeometry has no outline or copper geometry.")
        x0, y0, x1, y1 = bb
    else:
        x0, y0, x1, y1 = min(xs_bb), min(ys_bb), max(xs_bb), max(ys_bb)
    span_x = max(x1 - x0, 1.0)
    span_y = max(y1 - y0, 1.0)

    dx = max(float(cfg.dx_mm), 0.1)
    est_cells = factor * (span_x / dx + 2.0) * (span_y / dx + 2.0)
    if est_cells > cfg.max_ac_cells:
        scale = math.sqrt(est_cells / float(cfg.max_ac_cells))
        dx = round(dx * scale, 3)

    bounds = (x0 - dx, y0 - dx, x1 + dx, y1 + dx)
    return CopperMesh.from_specs(
        layer_specs,
        net_vias,
        dx_mm=dx,
        dy_mm=dx,
        bounds_mm=bounds,
        default_board_thickness_mm=cfg.default_board_thickness_mm,
        max_grid_cells=(cfg.max_ac_cells // factor) * factor,
        auto_coarsen=True,
    )


def build_gnd_mesh(
    board: BoardGeometry,
    gnd_net: str,
    decaps: Sequence[DecapElement],
    ref_anchor: Mapping[str, Any],
    cfg: GndReturnScanConfig,
    discretization: BoardDiscretization | None = None,
) -> GndMesh:
    """Rasterize copper GND layers, vias, and opposing AC return cavity into FVM stencils."""
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")

    n_layers = len(copper_layers)
    factor = n_layers  # at most one conductor per (layer,row,column)
    if cfg.max_ac_cells < factor:
        raise ValueError("max_ac_cells must allow at least one cell per layer.")
    if discretization is None:
        copper = _native_gnd_copper(board, gnd_net, cfg, factor)
    elif isinstance(discretization, CachedDiscretization):
        discretization.check_board(board)
        if (cfg.dx_mm, cfg.max_ac_cells) != (
            discretization.requested_dx_mm, discretization.max_grid_cells
        ):
            raise ValueError("Incompatible AC grid budget or spacing.")
        key = (
            "return",
            gnd_net,
            cfg.subtract_foreign_via_antipads,
            cfg.antipad_clearance_mm,
            cfg.default_board_thickness_mm,
        )
        copper = discretization.native_mesh(
            key, lambda: _native_gnd_copper(board, gnd_net, cfg, factor)
        )
    else:
        discretization.check_board(board)
        if (
            not cfg.subtract_foreign_via_antipads
            or cfg.antipad_clearance_mm != 0.1
            or cfg.default_board_thickness_mm != 1.6
        ):
            raise ValueError("Incompatible geometry overrides for shared discretization.")
        if (
            len(discretization.x_coords_mm) * len(discretization.y_coords_mm) * factor
            > cfg.max_ac_cells
        ):
            raise ValueError("Shared lattice exceeds max_ac_cells. Use a coarser snapshot.")
        copper = discretization.copper(gnd_net)

    layer_names, layer_z_mm = copper.layer_names, copper.layer_z_mm
    layer_thicknesses_m = tuple(map(float, copper.thicknesses_m))
    z_map_mm = dict(zip(layer_names, layer_z_mm, strict=True))
    h_eff_map = layer_effective_return_heights_m(board, copper_layers, z_map_mm)
    layer_h_eff_m = tuple(float(h_eff_map[n]) for n in layer_names)
    x_coords, y_coords, dx, dy = copper.x_coords_mm, copper.y_coords_mm, copper.dx_mm, copper.dy_mm
    copper_mask = copper.copper_mask
    conductance_scale = copper.conductance_scale
    if conductance_scale is None:
        conductance_scale = np.ones(copper_mask.shape, dtype=np.float64)

    # Never create a DC connection to a floating pad. AC displacement currents
    # and explicit decaps can still couple the disconnected conductors.
    active_mask, node_id = copper_mask, copper.cell_id
    active_coords = copper.copper_coords
    n_gnd_nodes = len(active_coords)
    h_u = np.concatenate((copper.u_x, copper.u_y))
    h_v = np.concatenate((copper.v_x, copper.v_y))
    h_layer = active_coords[h_u, 0]
    h_geom = np.concatenate((copper.geom_x, copper.geom_y)) / copper.thicknesses_m[h_layer]
    h_axis = (np.arange(len(h_u)) >= len(copper.u_x)).astype(np.int8)
    via_u, via_v = copper.u_via, copper.v_via
    via_drill_mm = np.empty(len(via_u))
    via_len_m = np.empty(len(via_u))
    via_plating_m = np.empty(len(via_u))
    via_weight = np.empty(len(via_u))
    for meta in copper.via_meta:
        for segment in meta.segments:
            sl = slice(segment.edge_start, segment.edge_end)
            via_drill_mm[sl] = meta.via.drill_mm
            via_len_m[sl] = segment.seg_len_m
            via_plating_m[sl] = meta.via.plating_m
            via_weight[sl] = 1.0 / len(segment.u_cells)

    gaps = [
        dielectric_between_layers(board, a, b, z_map_mm)
        for a, b in zip(layer_names[:-1], layer_names[1:], strict=True)
    ]
    trace_layers = frozenset(
        (c.power_net, contact[0])
        for c in decaps
        for contact, _ in contacts(c, "power")
        if any(
            p.get("landing") == "trace" and p["contact"] == contact for p in c.mounting["power"]
        )
    )
    tracker = current_progressive_tracker()

    def plane_progress(i, total):
        check_solver_cancelled()
        if tracker:
            tracker.update_subprogress(
                "mesh_ports", 0.63 + 0.25 * i / total, f"构建电源平面 {i + 1}/{total}"
            )

    planes = build_planes(
        board,
        copper,
        gnd_net,
        gaps,
        enabled=cfg.include_plane_capacitance or cfg.include_decaps,
        capacitance=cfg.include_plane_capacitance,
        trace_layers=trace_layers,
        progress=plane_progress,
        clearance_mm=cfg.antipad_clearance_mm if cfg.subtract_foreign_via_antipads else None,
    )
    if tracker:
        tracker.update_subprogress("mesh_ports", 0.88, "计算层间耦合并映射去耦电容")
    ac_u, ac_v = np.r_[h_u, planes.h_u], np.r_[h_v, planes.h_v]
    coords = np.vstack((active_coords, planes.coords))
    ac_geom = np.r_[h_geom, planes.h_geom]
    coupling = SheetCoupling.build(coords, ac_u, ac_v, ac_geom, [h for h, _, _ in gaps])
    bound_decaps, du, dv = [], [], []
    ideal: dict[str, int] = {}
    ideal_frozen = False
    rail_nodes = {}

    # Bound the displacement introduced by rasterization. A missing contact
    # is preferable to a jumper across a split to a distant, same-net island.
    contact_radius_sq = (math.hypot(dx, dy) + 0.3) ** 2
    gnd_layer_rc = {li: np.nonzero(active_mask[li]) for li in range(len(layer_names))}

    # Lazily verify whether a power contact that lost its coarse-grid cell to co-planar GND
    # actually lands on real power-net copper (trace or pour) on that layer.
    rail_copper_cache: dict[tuple[str, str], list[BaseGeometry]] = {}

    def _has_real_rail_copper_at(net: str, layer_name: str, px: float, py: float) -> bool:
        key = (net, layer_name)
        geoms = rail_copper_cache.get(key)
        if geoms is None:
            geoms = []
            for p in board.polygons:
                if p.net == net and p.layer == layer_name:
                    g = to_polygon_geom(p)
                    if not g.is_empty:
                        geoms.append(g)
            for t in board.traces:
                if t.net == net and t.layer == layer_name:
                    geoms.append(
                        LineString([t.start_mm, t.end_mm]).buffer(
                            max(0.5 * float(t.width_mm), 0.1), cap_style=1, quad_segs=4
                        )
                    )
            rail_copper_cache[key] = geoms
        if not geoms:
            return False
        pt = Point(px, py).buffer(0.25, quad_segs=4)
        return any(g.intersects(pt) for g in geoms)

    def _occluded_by_coplanar_gnd(layer_name: str, px: float, py: float) -> bool:
        if layer_name not in layer_names:
            return False
        li = layer_names.index(layer_name)
        c_idx = int(np.clip(np.argmin(np.abs(x_coords - px)), 0, len(x_coords) - 1))
        r_idx = int(np.clip(np.argmin(np.abs(y_coords - py)), 0, len(y_coords) - 1))
        return bool(copper_mask[li, r_idx, c_idx])

    def ground_port(cap, contact):
        if contact is None:
            return None
        gl, gx, gy = contact
        strict = bool(cap.ground_contact or cap.mounting is not None)
        if strict and gl in layer_names:
            layer = layer_names.index(gl)
            # A hit at the same XY on a different layer is not a contact.
            rr, cc = gnd_layer_rc[layer]
            if len(rr):
                d2 = (x_coords[cc] - gx) ** 2 + (y_coords[rr] - gy) ** 2
                nearest = np.argmin(d2)
                if d2[nearest] <= contact_radius_sq:
                    return int(node_id[layer, rr[nearest], cc[nearest]])
            return None
        if strict:
            return None
        hit = _nearest_active_node(
            active_mask, node_id, layer_names, x_coords, y_coords, gl, gx, gy
        )
        return hit[0] if hit is not None else None

    def power_port(cap, contact):
        if cap.power_net not in rail_nodes:
            ri = planes.rails.index(cap.power_net) + 1 if cap.power_net in planes.rails else -1
            rail_nodes[cap.power_net] = np.nonzero(planes.rail_id == ri)
        li, rr, cc = rail_nodes[cap.power_net]
        if not len(li):
            if (cap.mounting or {}).get("power_status") == "disconnected_copper":
                return None
            # No exported plane for this rail. Keep an explicit ideal supply
            # terminal without inventing a sheet or parallel plate capacitance.
            if ideal_frozen:
                return ideal.get(cap.power_net)
            return ideal.setdefault(cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal))
        if contact is None:
            return None
        pl, px, py = contact
        strict = bool(cap.power_contact or cap.mounting is not None)
        if strict and pl not in layer_names:
            return None
        distance = (
            (x_coords[cc] - px) ** 2
            + (y_coords[rr] - py) ** 2
            + (np.asarray(layer_z_mm)[li] - z_map_mm.get(pl, 0.0)) ** 2
        )
        if strict and pl in layer_names:
            distance[li != layer_names.index(pl)] = np.inf
        nearest = int(np.argmin(distance))
        if not math.isfinite(distance[nearest]) or (
            strict and distance[nearest] > contact_radius_sq
        ):
            # On 2-layer / co-planar split boards, a narrow power trace or pour island can share a
            # coarse raster cell with adjacent GND copper (~copper_mask wipes out planes.rail_id).
            # When mounting verified continuity (not disconnected_copper/no_landing) AND real
            # power-net copper exists at (pl, px, py) under a GND-occluded cell, bind to the
            # rail's AC supply terminal instead of silently deleting the decoupling capacitor.
            mt = cap.mounting or {}
            p_stat = mt.get("power_status")
            if (
                p_stat in {"ok", "limited", "outside_search", "unsupported_pad_layer"}
                and _occluded_by_coplanar_gnd(pl, px, py)
                and _has_real_rail_copper_at(cap.power_net, pl, px, py)
            ):
                if ideal_frozen:
                    return ideal.get(cap.power_net)
                return ideal.setdefault(
                    cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal)
                )
            return None
        return int(planes.nodes[li[nearest], rr[nearest], cc[nearest]])

    # A mounting search that only ran out of window (``outside_search``) or met a through-hole
    # pad (``unsupported_pad_layer``) never proves the capacitor is disconnected. Fall back
    # to the soldered pad itself within the same bounded contact radius. A proven open
    # (``disconnected_copper``/``no_landing``) stays unbound.
    unresolved = {"outside_search", "unsupported_pad_layer", "limited", "ok"}
    cap_pads: dict[tuple[str, str], list[Pad]] = {}
    if cfg.include_decaps and decaps:
        cap_refs = {c.refdes for c in decaps}
        for pad in board.pads:
            if pad.refdes in cap_refs:
                cap_pads.setdefault((pad.refdes, pad.net), []).append(pad)

    def pad_fallback(cap, net, resolve):
        mt = cap.mounting or {}
        if (
            mt.get("method") != "package_only"
            or mt.get("power_status") not in unresolved
            or mt.get("ground_status") not in unresolved
        ):
            return None
        for pad in cap_pads.get((cap.refdes, net), ()):
            p_layer = pad_copper_layer(pad, layer_names)
            # A plated barrel touches every copper layer it spans.
            layers = (
                layer_names
                if pad.drill_mm > 0.0 or p_layer not in layer_names
                else (p_layer,)
            )
            for name in layers:
                hit = resolve(cap, (name, float(pad.x_mm), float(pad.y_mm)))
                if hit is not None:
                    return hit
        return None

    if cfg.include_decaps:
        for cap in decaps:
            if cap.gnd_net != gnd_net:
                continue
            default = None if cap.mounting is not None else (cap.layer, cap.x_mm, cap.y_mm)
            g_contact = (
                cap.ground_contact
                or (cap.mounting or {}).get("ground_contact")
                or default
            )
            ground = ground_port(cap, g_contact)
            if ground is None and g_contact is None:
                ground = pad_fallback(cap, cap.gnd_net, ground_port)
            if ground is None:
                continue
            p_contact = (
                cap.power_contact
                or (cap.mounting or {}).get("power_contact")
                or default
            )
            port = power_port(cap, p_contact)
            if port is None and p_contact is None:
                port = pad_fallback(cap, cap.power_net, power_port)
            if port is None:
                continue
            du.append(ground)
            dv.append(port)
            bound_decaps.append(cap)
    ideal_frozen = True
    n_cav_nodes = len(planes.coords) + len(ideal)
    decap_ports = DecapPorts.build(
        bound_decaps, du, dv, copper, planes, n_gnd_nodes + n_cav_nodes, ground_port, power_port
    )

    # Resolve reference 0V Dirichlet anchor on GND (and corresponding cavity node).
    ref_layer = str(ref_anchor.get("layer", layer_names[0]))
    ref_x = float(ref_anchor.get("x_mm", x_coords[0]))
    ref_y = float(ref_anchor.get("y_mm", y_coords[0]))
    ref_hit = _nearest_active_node(
        active_mask, node_id, layer_names, x_coords, y_coords, ref_layer, ref_x, ref_y
    )
    if ref_hit is None:
        raise ValueError("Failed to anchor 0V reference node on active GND copper.")
    ref_gnd_idx, ref_li, ref_r, ref_c = ref_hit

    # Only physical references are fixed. ReturnPattern handles floating components.
    ref_gnd_nodes = np.array([ref_gnd_idx], dtype=np.int32)
    antipad_radius_cells = max(1, int(math.ceil(1.15 / max(min(dx, dy), 0.1))))
    ref_refdes = str(ref_anchor.get("refdes", "") or "").strip()
    anchors = list(ideal.values())
    for rail in planes.rails:
        # Only a DC supply is an AC short to the source reference. A switching node or a
        # control pour that happens to lie under the anchor stays a floating conductor.
        if not _is_dc_supply_rail_net(board, rail) or _is_phase_node_name(rail):
            continue
        port = planes.port(ref_li, ref_r, ref_c, rail, max_radius_cells=antipad_radius_cells)
        if port < 0 and ref_refdes:
            for p in board.pads:
                if p.refdes == ref_refdes and p.net == rail:
                    pl_name = pad_copper_layer(p, layer_names)
                    p_li = layer_names.index(pl_name) if pl_name in layer_names else ref_li
                    p_c = int(np.clip(np.argmin(np.abs(x_coords - p.x_mm)), 0, len(x_coords) - 1))
                    p_r = int(np.clip(np.argmin(np.abs(y_coords - p.y_mm)), 0, len(y_coords) - 1))
                    port = planes.port(
                        p_li, p_r, p_c, rail, max_radius_cells=antipad_radius_cells
                    )
                    if port >= 0:
                        break
        if port >= 0:
            anchors.append(port)
    ref_cav_nodes = np.array(sorted(set(anchors)), dtype=np.int32)

    return GndMesh(
        layer_names=layer_names,
        layer_thicknesses_m=layer_thicknesses_m,
        layer_z_mm=layer_z_mm,
        layer_h_eff_m=layer_h_eff_m,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx,
        dy_mm=dy,
        copper_mask=copper_mask,
        conductance_scale=conductance_scale,
        active_mask=active_mask,
        node_id=node_id,
        n_gnd_nodes=n_gnd_nodes,
        h_u=h_u,
        h_v=h_v,
        h_layer=h_layer,
        h_geom=h_geom,
        h_axis=h_axis,
        via_weight=via_weight,
        via_meta=copper.via_meta,
        via_transfer=_ViaTransfer.build(copper.via_meta, active_mask),
        via_count=sum(bool(item.segments) for item in copper.via_meta),
        dc_labels=copper.labels,
        via_u=via_u,
        via_v=via_v,
        via_drill_mm=via_drill_mm,
        via_len_m=via_len_m,
        via_plating_m=via_plating_m,
        planes=planes,
        coupling=coupling,
        dielectric_gaps=tuple(gaps),
        ac_u=ac_u,
        ac_v=ac_v,
        ac_layer=coords[ac_u, 0],
        ac_geom=ac_geom,
        n_cav_nodes=n_cav_nodes,
        has_cavity=n_cav_nodes > 0,
        ideal_rails=tuple(ideal),
        decap_u=np.asarray(du, int),
        decap_v=np.asarray(dv, int),
        decap_specs=tuple(bound_decaps),
        decap_ports=decap_ports,
        ref_gnd_nodes=ref_gnd_nodes,
        ref_cav_nodes=ref_cav_nodes,
        active_coords=active_coords,
    )


def build_trace_mutual_stencils(
    mesh: GndMesh,
    aggressors: Sequence[NoiseAggressorSpec],
    *,
    all_edge_layers: np.ndarray | None = None,
) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Pre-compute KCL-conserving edge mutual-inductance stencils for trace-coupled aggressors.

    For an aggressor carrying an associated signal trace path ``Gamma``, returns
    ``(edge_indices, sign_array, l_mut_per_edge_h, layer_idx_array)`` so at frequency ``omega``,
    the longitudinal mutual EMF ``E_m = j * omega * l_mut * I`` pulls return current directly
    under the projected trace corridor on the nearest GND copper layer.
    """
    if len(mesh.h_u) == 0:
        return [
            (
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.float64),
                np.zeros(0, dtype=np.float64),
                np.zeros(0, dtype=np.int32),
            )
            for _ in aggressors
        ]

    # Pre-compute horizontal edge midpoints and unit direction vectors on GND layers.
    u_rc = mesh.active_coords[mesh.h_u]
    v_rc = mesh.active_coords[mesh.h_v]
    ex0 = mesh.x_coords_mm[u_rc[:, 2]]
    ey0 = mesh.y_coords_mm[u_rc[:, 1]]
    ex1 = mesh.x_coords_mm[v_rc[:, 2]]
    ey1 = mesh.y_coords_mm[v_rc[:, 1]]
    emx = 0.5 * (ex0 + ex1)
    emy = 0.5 * (ey0 + ey1)
    edx = ex1 - ex0
    edy = ey1 - ey0
    elen = np.hypot(edx, edy)
    eux = np.where(elen > 1.0e-12, edx / np.maximum(elen, 1.0e-12), 0.0)
    euy = np.where(elen > 1.0e-12, edy / np.maximum(elen, 1.0e-12), 0.0)
    is_x_all = u_rc[:, 2] != v_rc[:, 2]
    dw_all_mm = np.where(is_x_all, mesh.dy_mm, mesh.dx_mm)
    ds_all_mm = np.where(is_x_all, mesh.dx_mm, mesh.dy_mm)
    h_arr_m = np.asarray(mesh.layer_h_eff_m, float)
    l_edge_gnd = MU_0 * h_arr_m[mesh.h_layer]

    out: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    n_layers = len(mesh.layer_names)
    for agg in aggressors:
        if len(agg.trace_path_mm) < 2:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue

        # Orient polyline starting from the endpoint nearest (agg.x_mm, agg.y_mm) so the
        # ground return image current flows away from the +1 A GND injection port.
        pts = list(agg.trace_path_mm)
        if math.hypot(pts[-1][0] - agg.x_mm, pts[-1][1] - agg.y_mm) < math.hypot(
            pts[0][0] - agg.x_mm, pts[0][1] - agg.y_mm
        ):
            pts = pts[::-1]

        # Target reference GND layer closest in Z to agg.trace_layer (or agg.layer).
        src_layer = agg.trace_layer if agg.trace_layer in mesh.layer_names else agg.layer
        src_li = mesh.layer_names.index(src_layer) if src_layer in mesh.layer_names else 0
        active_layers = [li for li in range(n_layers) if np.any(mesh.active_mask[li])]
        edge_layers = mesh.h_layer if all_edge_layers is None else all_edge_layers
        adjacent = [
            li for li in active_layers if abs(li - src_li) == 1 and np.any(edge_layers == li)
        ]
        cand_layers = adjacent or active_layers
        if not cand_layers:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue
        ref_li = min(
            cand_layers,
            key=lambda li: (
                abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li])
                + (0.05 if li == src_li and len(cand_layers) > 1 else 0.0),
                li,
            ),
        )
        layer_eids = np.nonzero(mesh.h_layer == ref_li)[0]
        if len(layer_eids) == 0:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue

        h_mm = max(abs(mesh.layer_z_mm[ref_li] - mesh.layer_z_mm[src_li]), 0.12)
        corridor_mm = max(3.0 * max(mesh.dx_mm, mesh.dy_mm), 6.0 * h_mm)
        mx_l = emx[layer_eids]
        my_l = emy[layer_eids]
        ux_l = eux[layer_eids]
        uy_l = euy[layer_eids]
        dw_l = dw_all_mm[layer_eids]
        ds_l = ds_all_mm[layer_eids]

        i_img_gnd = np.zeros(len(mesh.h_u), dtype=np.float64)
        i_local = np.zeros(len(layer_eids), dtype=np.float64)
        for p0, p1 in zip(pts[:-1], pts[1:], strict=False):
            sx, sy = p1[0] - p0[0], p1[1] - p0[1]
            slen = math.hypot(sx, sy)
            if slen < 1.0e-6:
                continue
            tx, ty = sx / slen, sy / slen
            px = mx_l - p0[0]
            py = my_l - p0[1]
            proj = px * tx + py * ty
            overlap = np.clip(
                (np.minimum(proj + 0.5 * ds_l, slen) - np.maximum(proj - 0.5 * ds_l, 0.0))
                / np.maximum(ds_l, 1.0e-9),
                0.0,
                1.0,
            )
            in_span = overlap > 1.0e-6
            if not np.any(in_span):
                continue
            perp = np.abs(px[in_span] * (-ty) + py[in_span] * tx)
            close = perp <= corridor_mm
            if not np.any(close):
                continue
            idxs = np.nonzero(in_span)[0][close]
            r_perp = perp[close]
            hw = 0.5 * dw_l[idxs]
            # Exact cell-integrated Poisson image distribution (sums transversely to 1.0 A).
            w_trans = (np.arctan((r_perp + hw) / h_mm) - np.arctan((r_perp - hw) / h_mm)) / math.pi
            norm_corr = (
                2.0 * math.atan((corridor_mm + 0.5 * float(np.mean(dw_l[idxs]))) / h_mm) / math.pi
            )
            w_trans = w_trans / max(norm_corr, 0.5)
            align = -(ux_l[idxs] * tx + uy_l[idxs] * ty)
            i_local[idxs] += overlap[idxs] * w_trans * align
        i_img_gnd[layer_eids] = i_local
        # When ref_li has a split/slot opening over a secondary GND plane (e.g. 4L stitched split),
        # high-speed trace flux penetrates through the void onto the secondary GND plane.
        if agg.kind == "high_speed_io" and all_edge_layers is None:
            backup_layers = [li for li in active_layers if li != ref_li and np.any(edge_layers == li)]
            if backup_layers:
                b_li = min(
                    backup_layers,
                    key=lambda li: (abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li]), li),
                )
                b_eids = np.nonzero(mesh.h_layer == b_li)[0]
                if len(b_eids):
                    u_b, v_b = u_rc[b_eids], v_rc[b_eids]
                    in_void = (~mesh.active_mask[ref_li, u_b[:, 1], u_b[:, 2]]) | (
                        ~mesh.active_mask[ref_li, v_b[:, 1], v_b[:, 2]]
                    )
                    b_eids = b_eids[in_void]
                if len(b_eids):
                    hb_mm = max(abs(mesh.layer_z_mm[b_li] - mesh.layer_z_mm[src_li]), 0.12)
                    cb_mm = max(3.0 * max(mesh.dx_mm, mesh.dy_mm), 6.0 * hb_mm)
                    mxb, myb = emx[b_eids], emy[b_eids]
                    uxb, uyb = eux[b_eids], euy[b_eids]
                    dwb, dsb = dw_all_mm[b_eids], ds_all_mm[b_eids]
                    ib_loc = np.zeros(len(b_eids), dtype=np.float64)
                    for p0, p1 in zip(pts[:-1], pts[1:], strict=False):
                        sx, sy = p1[0] - p0[0], p1[1] - p0[1]
                        slen = math.hypot(sx, sy)
                        if slen < 1.0e-6:
                            continue
                        tx, ty = sx / slen, sy / slen
                        px, py = mxb - p0[0], myb - p0[1]
                        proj = px * tx + py * ty
                        ov = np.clip(
                            (np.minimum(proj + 0.5 * dsb, slen) - np.maximum(proj - 0.5 * dsb, 0.0))
                            / np.maximum(dsb, 1.0e-9),
                            0.0,
                            1.0,
                        )
                        sp_m = ov > 1.0e-6
                        if not np.any(sp_m):
                            continue
                        perp = np.abs(px[sp_m] * (-ty) + py[sp_m] * tx)
                        cl_m = perp <= cb_mm
                        if not np.any(cl_m):
                            continue
                        b_idxs = np.nonzero(sp_m)[0][cl_m]
                        rp = perp[cl_m]
                        hwb = 0.5 * dwb[b_idxs]
                        wt = (np.arctan((rp + hwb) / hb_mm) - np.arctan((rp - hwb) / hb_mm)) / math.pi
                        nc = 2.0 * math.atan((cb_mm + 0.5 * float(np.mean(dwb[b_idxs]))) / hb_mm) / math.pi
                        ib_loc[b_idxs] += ov[b_idxs] * (wt / max(nc, 0.5)) * (-(uxb[b_idxs] * tx + uyb[b_idxs] * ty))
                    i_img_gnd[b_eids] += ib_loc

        l_mut_gnd = i_img_gnd * l_edge_gnd
        if (
            agg.kind == "high_speed_io"
            and all_edge_layers is None
            and hasattr(mesh, "coupling")
            and mesh.coupling is not None
            and len(mesh.coupling.groups) > 0
            and len(mesh.ac_geom) >= len(mesh.h_u)
        ):
            n_gnd_e = len(mesh.h_u)
            i_ac = np.zeros(len(mesh.ac_geom), dtype=np.float64)
            i_ac[:n_gnd_e] = i_img_gnd
            l_mut_ac = np.zeros(len(mesh.ac_geom), dtype=np.float64)
            l_mut_ac[:n_gnd_e] = l_mut_gnd
            for edges, widths, _cross, inductance in mesh.coupling.groups:
                i_s = i_ac[edges]
                if not np.any(i_s):
                    continue
                w_inv_sqrt = 1.0 / np.sqrt(np.maximum(widths, 1.0e-12))
                flux = ((i_s * w_inv_sqrt) @ inductance.T) * w_inv_sqrt
                l_mut_ac[edges] = flux
            l_mut_gnd = l_mut_ac[:n_gnd_e]
        nz = np.abs(l_mut_gnd) > 1.0e-16
        sel_eids = np.nonzero(nz)[0].astype(np.int32)
        sel_lmut = l_mut_gnd[sel_eids]
        out.append(
            (
                sel_eids,
                np.sign(sel_lmut),
                np.abs(sel_lmut),
                mesh.h_layer[sel_eids].astype(np.int32),
            )
        )
    return out


@dataclass(slots=True)
class _FrequencySystem:
    matrix: csc_matrix
    rhs: np.ndarray
    fixed: np.ndarray
    y_h: tuple[np.ndarray, np.ndarray]
    y_via: np.ndarray
    y_decap: np.ndarray
    y_gc: np.ndarray
    weights: np.ndarray


def _via_impedance_ohm_vec(
    freq_hz: float,
    drill_mm: np.ndarray,
    barrel_length_m: np.ndarray,
    plating_m: np.ndarray,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> np.ndarray:
    """Vectorized complex via segment impedance matching :func:`via_impedance_ohm`."""
    n = len(drill_mm)
    if n == 0:
        return np.zeros(0, dtype=np.complex128)
    d_m = np.maximum(drill_mm, 0.05) * 1.0e-3
    p_m = np.maximum(plating_m, 1.0e-6)
    h_m = np.maximum(barrel_length_m, 1.0e-5)
    outer_r = d_m * 0.5
    inner_r = np.maximum(outer_r - p_m, 0.0)
    cross_section = math.pi * (outer_r * outer_r - inner_r * inner_r)
    rho = copper_resistivity(temp_c)
    r_dc = rho * h_m / cross_section
    if freq_hz <= 0.0:
        return r_dc.astype(np.complex128)

    r_ac = r_dc.copy()
    if include_skin_effect:
        delta = skin_depth_m(freq_hz, temp_c=temp_c)
        u = p_m / max(delta, 1.0e-12)
        hi = u > 25.0
        mid = (~hi) & (u >= 1.0e-3)
        if np.any(hi):
            r_ac[hi] = r_dc[hi] * u[hi]
        if np.any(mid):
            gamma_t = u[mid] * (1.0 + 1.0j)
            r_ac[mid] = r_dc[mid] * np.real(gamma_t / np.tanh(gamma_t))

    if include_inductance:
        r_m = np.maximum(outer_r, 1.0e-5)
        hyp = np.hypot(r_m, h_m)
        l_via = np.maximum(
            (MU_0 / (2.0 * math.pi)) * (h_m * np.log((h_m + hyp) / r_m) + 1.5 * (r_m - hyp)),
            1.0e-12,
        )
        x_l = (2.0 * math.pi * freq_hz) * l_via
    else:
        x_l = np.zeros(n, dtype=np.float64)
    return r_ac + 1.0j * x_l


def build_frequency_pattern(
    mesh: GndMesh,
    cfg: GndReturnScanConfig,
    *,
    use_cav: bool,
    include_ac_caps: bool,
) -> ReturnPattern:
    """Build a reusable fixed CSC sparsity pattern for all frequencies sharing this topology."""
    n_tot = mesh.n_gnd_nodes + (mesh.n_cav_nodes if use_cav else 0)
    p = mesh.planes
    eu, ev = (mesh.ac_u, mesh.ac_v) if use_cav else (mesh.h_u, mesh.h_v)
    eu, ev = np.r_[eu, mesh.via_u], np.r_[ev, mesh.via_v]
    if include_ac_caps:
        eu = np.r_[eu, p.via_u, p.cap_u, mesh.decap_ports.u]
        ev = np.r_[ev, p.via_v, p.cap_v, mesh.decap_ports.v]
        if cfg.include_inductance:
            eu = np.r_[eu, mesh.coupling.stamp_u]
            ev = np.r_[ev, mesh.coupling.stamp_v]

    dir_nodes = (
        np.concatenate([mesh.ref_gnd_nodes, mesh.ref_cav_nodes])
        if (use_cav and len(mesh.ref_cav_nodes) > 0)
        else mesh.ref_gnd_nodes
    )
    dir_mask = np.zeros(n_tot, dtype=bool)
    dir_mask[dir_nodes] = True
    conductors = len(mesh.h_u) + len(mesh.via_u)
    caps = np.empty(0, dtype=bool)
    if include_ac_caps:
        conductors += len(p.h_u) + len(p.via_u)
        enabled = np.asarray([c.capacitance_f > 0 for c in mesh.decap_specs], bool)
        caps = np.r_[p.cap_f > 0, enabled[mesh.decap_ports.owner]]
    return ReturnPattern(n_tot, eu, ev, dir_mask, conductors, caps)


def sheet_admittances(mesh, freq_hz, cfg, layer, geom, coupling):
    internal = np.array(
        [
            sheet_impedance_ohm_per_sq(
                freq_hz,
                t,
                0.0,
                temp_c=cfg.ambient_temp_c,
                include_skin_effect=cfg.include_skin_effect,
                include_inductance=cfg.include_inductance,
            )
            for t in mesh.layer_thicknesses_m
        ]
    )
    omega = 2 * math.pi * freq_hz
    mutual = np.empty(0, complex)
    if not (cfg.include_inductance and omega) or len(geom) == 0:
        return geom * (1.0 / internal)[layer], mutual

    # Full-width plane cells (frac == 1) preserve exact parallel-plate sheet inductance
    # mu0 * h_eff / geom. Sub-cell narrow traces / boundary slivers (frac < 1) keep exact
    # resistive scaling internal / geom while capping inductance by Wheeler microstrip
    # fringing so thin slivers never blow up by 1 / w_eff.
    dx_m = float(mesh.dx_mm) * 1.0e-3
    dy_m = float(mesh.dy_mm) * 1.0e-3
    if getattr(coupling, "is_x", None) is not None and len(coupling.is_x) == len(geom):
        is_x = coupling.is_x
    elif len(geom) == len(mesh.h_axis):
        is_x = mesh.h_axis == 0
    else:
        is_x = np.ones(len(geom), dtype=bool)
    dw_m = np.where(is_x, dy_m, dx_m)
    ds_m = np.where(is_x, dx_m, dy_m)
    aspect = dw_m / np.maximum(ds_m, 1.0e-12)
    frac = np.clip(geom / np.maximum(aspect, 1.0e-12), 1.0e-6, 1.0)
    if np.all(frac >= 0.999999):
        z = internal + 1j * omega * MU_0 * np.array(mesh.layer_h_eff_m)
        diag = geom * (1.0 / z)[layer]
        mutual = coupling.admittance(omega, internal, layer, diag)
        return diag, mutual

    h_arr = np.asarray(mesh.layer_h_eff_m, float)
    t_arr = np.asarray(mesh.layer_thicknesses_m, float)
    h_e = h_arr[layer]
    t_e = np.maximum(t_arr[layer], 1.0e-6)
    z_int_edge = internal[layer] / np.maximum(geom, 1.0e-12)
    w_eff_t = frac * dw_m + (t_e / math.pi) * (1.0 + np.log(1.0 + 2.0 * h_e / t_e))
    l_wheeler = (
        ds_m
        * (MU_0 / (2.0 * math.pi))
        * np.log(8.0 * h_e / w_eff_t + w_eff_t / (4.0 * h_e))
    )
    l_pp = MU_0 * h_e / np.maximum(geom, 1.0e-12)
    l_edge = np.where(frac < 0.999999, np.minimum(l_pp, l_wheeler), l_pp)
    diag = 1.0 / (z_int_edge + 1j * omega * l_edge)
    inductive_geom = np.where(
        frac < 0.999999, MU_0 * h_e / np.maximum(l_edge, 1.0e-18), geom
    )
    mutual = coupling.admittance(omega, internal, layer, diag, inductive_geom=inductive_geom)
    return diag, mutual


def copper_admittances(
    mesh: GndMesh, freq_hz: float, cfg: GndReturnScanConfig
) -> tuple[tuple[np.ndarray, np.ndarray], np.ndarray]:
    layer, geom = (mesh.ac_layer, mesh.ac_geom) if freq_hz else (mesh.h_layer, mesh.h_geom)
    y_h = sheet_admittances(mesh, freq_hz, cfg, layer, geom, mesh.coupling)

    # Vertical stitching via admittances (vectorized).
    if len(mesh.via_u) > 0:
        z_via = _via_impedance_ohm_vec(
            freq_hz,
            mesh.via_drill_mm,
            mesh.via_len_m,
            mesh.via_plating_m,
            temp_c=cfg.ambient_temp_c,
            include_skin_effect=cfg.include_skin_effect,
            include_inductance=cfg.include_inductance,
        )
        y_via = mesh.via_weight / z_via
    else:
        y_via = np.zeros(0, dtype=np.complex128)

    return y_h, y_via


def horizontal_currents(
    mesh: GndMesh,
    voltage: np.ndarray,
    y_h: tuple[np.ndarray, np.ndarray],
    freq_hz: float,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
) -> np.ndarray:
    """Recover physical currents including the mutual EMF, also for Woodbury previews."""
    u, v = (mesh.ac_u, mesh.ac_v) if freq_hz else (mesh.h_u, mesh.h_v)
    drop = voltage[u] - voltage[v]
    if cfg.include_trace_mutual and cfg.include_inductance and freq_hz > 0.0:
        for m in range(voltage.shape[1]):
            eids, signs, lmut_abs, _ = trace_stencils[m]
            drop[eids, m] -= 2j * math.pi * freq_hz * signs * lmut_abs
    return mesh.coupling.currents(*y_h, drop)[: len(mesh.h_u)]


def power_via_admittances(p: PlaneStack, freq_hz: float, cfg: GndReturnScanConfig):
    """Use the same split-contact weights for assembly and current attribution."""
    d, length, plating, weight = p.via_params
    return weight / _via_impedance_ohm_vec(
        freq_hz,
        d,
        length,
        plating,
        temp_c=cfg.ambient_temp_c,
        include_skin_effect=cfg.include_skin_effect,
        include_inductance=cfg.include_inductance,
    )


def frequency_system(
    mesh: GndMesh,
    freq_hz: float,
    agg_gnd_nodes: np.ndarray,
    agg_cav_nodes: np.ndarray,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
    *,
    pattern: ReturnPattern | None = None,
) -> _FrequencySystem:
    n_agg = len(agg_gnd_nodes)
    use_cav = mesh.has_cavity and freq_hz > 0.0
    include_ac_caps = freq_hz > 0.0
    n_tot = mesh.n_gnd_nodes + (mesh.n_cav_nodes if use_cav else 0)
    omega = 2.0 * math.pi * max(freq_hz, 0.0)

    if pattern is None:
        pattern = build_frequency_pattern(
            mesh, cfg, use_cav=use_cav, include_ac_caps=include_ac_caps
        )

    y_h, y_via = copper_admittances(mesh, freq_hz, cfg)

    diag, mutual = y_h
    parts = [diag, y_via]
    y_gc = y_decap = np.empty(0, complex)
    if include_ac_caps:
        p = mesh.planes
        y_pvia = power_via_admittances(p, freq_hz, cfg)
        y_gc = omega * p.cap_f * (p.loss + 1j)
        y_decap = np.array(
            [decap_admittance_s(cap, freq_hz) for cap in mesh.decap_specs], dtype=complex
        )
        # Four two-node stamps per off-diagonal pair implement B_i Y_ij B_j^T + transpose.
        parts.extend(
            [y_pvia, y_gc, mesh.decap_ports.admittances(y_decap), -mutual, -mutual, mutual, mutual]
        )
    ey = np.concatenate(parts)
    matrix = pattern.assemble(ey)
    dir_mask = pattern.fixed

    # Build multi-column unit-current RHS B (shape: n_tot x n_agg).
    rhs = np.zeros((n_tot, n_agg), dtype=np.complex128)
    has_ret_map = (
        len(mesh.agg_ret_gnd_nodes) == n_agg
        and len(mesh.agg_port_gnd_nodes) == n_agg
        and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd_nodes)
    )
    for m in range(n_agg):
        g_idx = int(agg_gnd_nodes[m])
        if not dir_mask[g_idx]:
            rhs[g_idx, m] += 1.0
        if has_ret_map and int(mesh.agg_ret_gnd_nodes[m]) >= 0:
            r_idx = int(mesh.agg_ret_gnd_nodes[m])
            if 0 <= r_idx < mesh.n_gnd_nodes and not dir_mask[r_idx]:
                rhs[r_idx, m] -= 1.0
        elif use_cav:
            c_idx = int(agg_cav_nodes[m])
            if 0 <= c_idx < n_tot and not dir_mask[c_idx]:
                rhs[c_idx, m] -= 1.0

    if (
        cfg.include_trace_mutual
        and cfg.include_inductance
        and omega
        and n_agg
        and any(len(stencil[0]) for stencil in trace_stencils)
    ):
        emf = np.zeros((len(diag), n_agg), complex)
        for m, (eids, signs, lmut_abs, _) in enumerate(trace_stencils):
            emf[eids, m] = 1j * omega * signs * lmut_abs
        if np.any(emf):
            norton = mesh.coupling.currents(diag, mutual, emf)
            np.add.at(rhs, mesh.ac_u, norton)
            np.add.at(rhs, mesh.ac_v, -norton)
            rhs[dir_mask] = 0

    return _FrequencySystem(matrix, rhs, dir_mask, y_h, y_via, y_decap, y_gc, ey)


def _cell_current_density(mesh: GndMesh, i_h_col: np.ndarray) -> np.ndarray:
    """Average signed complex edge densities at cell centres before taking magnitudes."""
    if mesh.density_map is None:
        # The same endpoint areas and averaging counts apply to every frame.
        n = mesh.n_gnd_nodes
        offset = mesh.h_axis.astype(np.int64) * n
        rows = np.r_[offset + mesh.h_u, offset + mesh.h_v]
        cols = np.tile(np.arange(len(mesh.h_u)), 2)
        width = np.where(mesh.h_axis == 0, mesh.dy_mm, mesh.dx_mm)
        thickness = np.asarray(mesh.layer_thicknesses_m)[mesh.h_layer] * 1e3
        area = np.maximum(width * thickness, 1e-9)
        weights = 1.0 / (area[cols] * np.bincount(rows)[rows])
        mesh.density_map = csr_matrix(
            (weights.astype(complex), (rows, cols)), shape=(2 * n, len(mesh.h_u))
        )
    return (mesh.density_map @ i_h_col).reshape(2, mesh.n_gnd_nodes)


def compute_2d_fields_for_freq(
    mesh: GndMesh,
    v_gnd_col: np.ndarray,
    i_h_col: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Materialize dense fields only where spatial profiles or maps need them."""
    shape = mesh.active_mask.shape
    v_mag_mv = np.full(shape, np.nan)
    v_mag_mv[mesh.active_mask] = np.abs(v_gnd_col) * 1.0e3
    density = _cell_current_density(mesh, i_h_col)
    jx, jy = np.zeros((2, *shape), dtype=np.complex128)
    jx[mesh.active_mask], jy[mesh.active_mask] = density
    j_mag = np.where(mesh.active_mask, np.hypot(np.abs(jx), np.abs(jy)), np.nan)
    return v_mag_mv, j_mag, jx, jy


def field_grid(
    mesh: GndMesh, cfg: GndReturnScanConfig, candidates: tuple[CachedViaMeta, ...] = ()
) -> dict[str, Any]:
    """Shared native grid. Sparse cell indices are row-major, with y increasing upwards."""
    return {
        "encoding": "base64-f32le",
        "channels": ["v_mv", "jx_re", "jx_im", "jy_re", "jy_im"],
        "nx": len(mesh.x_coords_mm),
        "ny": len(mesh.y_coords_mm),
        "origin_mm": [
            float(mesh.x_coords_mm[0] - mesh.dx_mm / 2),
            float(mesh.y_coords_mm[0] - mesh.dy_mm / 2),
        ],
        "dx_mm": mesh.dx_mm,
        "dy_mm": mesh.dy_mm,
        "antipad_mm": cfg.antipad_clearance_mm if cfg.subtract_foreign_via_antipads else None,
        "cells": {
            name: np.flatnonzero(mesh.active_mask[i]).tolist()
            for i, name in enumerate(mesh.layer_names)
        },
        "via_segments": [
            {
                "id": i,
                "x_mm": meta.via.x_mm,
                "y_mm": meta.via.y_mm,
                "from_layer": mesh.layer_names[seg.l_a],
                "to_layer": mesh.layer_names[seg.l_b],
                "candidate": i >= len(mesh.via_meta),
            }
            for i, meta in enumerate((*mesh.via_meta, *candidates))
            for seg in meta.segments
        ],
    }


def _via_segment_sums(
    metas: Sequence[CachedViaMeta],
    currents: np.ndarray | None,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> np.ndarray:
    """Sum each barrel locally; a large upstream current must not erase a small via."""
    if bounds is None:
        starts_l = [seg.edge_start for meta in metas for seg in meta.segments]
        if not starts_l:
            return np.empty(0, dtype="<c8")
        starts = np.asarray(starts_l, dtype=np.intp)
        ends = np.asarray([seg.edge_end for meta in metas for seg in meta.segments], dtype=np.intp)
    else:
        starts, ends = bounds
        if len(starts) == 0:
            return np.empty(0, dtype="<c8")
    if currents is None or len(currents) == 0:
        return np.zeros(len(starts), dtype="<c8")
    if np.all(ends > starts) and np.array_equal(ends[:-1], starts[1:]):
        summed = np.add.reduceat(
            currents[starts[0] : ends[-1]], starts - starts[0], dtype=np.complex128
        )
    else:
        # Empty, overlapping or noncontiguous contact ranges retain independent sums.
        summed = [
            np.sum(currents[i:j], dtype=np.complex128) for i, j in zip(starts, ends, strict=True)
        ]
    return np.asarray(summed, dtype="<c8")


def pack_field_frame(
    mesh: GndMesh,
    fields: tuple[np.ndarray, np.ndarray | None, np.ndarray, np.ndarray],
    via_currents: np.ndarray,
    candidates: tuple[CachedViaMeta, ...] = (),
    added_currents: np.ndarray | None = None,
    *,
    layer_counts: Sequence[int] | None = None,
    via_bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> dict[str, Any]:
    """Pack one 1 A excitation. Sum complex contacts per barrel segment before projection."""
    v, _, jx, jy = fields
    # Copper cell IDs are row-major within each layer. In the scan most
    # frames only need this packed order and never need a full board array.
    if v.ndim == 3:
        v, jx, jy = (a[mesh.active_mask] for a in (v, jx, jy))
    data = np.empty((len(v), 5), dtype="<f4")
    data[:, 0] = v
    data[:, 1], data[:, 2] = jx.real, jx.imag
    data[:, 3], data[:, 4] = jy.real, jy.imag
    layers = {}
    start = 0
    for i, name in enumerate(mesh.layer_names):
        cnt = (
            layer_counts[i]
            if layer_counts is not None
            else int(np.count_nonzero(mesh.active_mask[i]))
        )
        end = start + cnt
        layers[name] = base64.b64encode(data[start:end].ravel()).decode("ascii")
        start = end
    base_segs = _via_segment_sums(mesh.via_meta, via_currents, via_bounds)
    if candidates:
        cand_segs = _via_segment_sums(candidates, added_currents)
        seg_arr = np.concatenate((base_segs, cand_segs)) if len(base_segs) else cand_segs
    else:
        seg_arr = base_segs
    return {
        "layers": layers,
        "via_a": base64.b64encode(seg_arr.tobytes()).decode("ascii"),
    }


@dataclass(slots=True)
class _ScanSetup:
    cfg: GndReturnScanConfig
    ident: GndNoiseIdentification
    aggressors: list[NoiseAggressorSpec]
    victims: list[NoiseVictimSpec]
    ref_anchor: dict[str, Any]
    mesh: GndMesh
    agg_gnd_nodes: np.ndarray
    agg_cav_nodes: np.ndarray
    vic_gnd_nodes: np.ndarray
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]


def prepare_scan(
    board: BoardGeometry,
    config: GndReturnScanConfig | None = None,
    *,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    discretization: BoardDiscretization | None = None,
    port_cache: GndPortCache | None = None,
    precomputed_ident: GndNoiseIdentification | None = None,
    identify_fn: Any = None,
    build_mesh_fn: Any = None,
) -> _ScanSetup:
    cfg = deepcopy(config) if config is not None else GndReturnScanConfig()
    if precomputed_ident is not None:
        ident = replace(precomputed_ident, notes=list(precomputed_ident.notes))
    else:
        default_identify = (
            auto_identify_gnd_noise_setup if identify_fn is None else identify_fn
        )
        identify = port_cache.identify if port_cache else default_identify
        ident = identify(
            board,
            gnd_net=cfg.gnd_net,
            intent=intent,
            pinout=pinout,
            default_board_thickness_mm=cfg.default_board_thickness_mm,
        )
    if tracker := current_progressive_tracker():
        tracker.update_subprogress("mesh_ports", 0.5, "构建地回流网格与过孔连接")
    gnd_net = ident.primary_gnd_net

    aggressors = [
        replace(a)
        for a in (cfg.aggressors if cfg.aggressors is not None else ident.aggressors)
    ]
    victims = [
        replace(v)
        for v in (cfg.victims if cfg.victims is not None else ident.victims)
    ]
    decaps = list(cfg.decaps) if cfg.decaps is not None else list(ident.decaps)

    active_aggs = [a for a in aggressors if a.enabled]
    if not active_aggs:
        if aggressors:
            aggressors[0] = replace(aggressors[0], enabled=True)
            active_aggs = [aggressors[0]]
        else:
            raise ValueError("At least one aggressor port is required for GND return scan.")

    active_vics = [v for v in victims if v.enabled]
    if not active_vics and victims:
        victims[0].enabled = True
        active_vics = [victims[0]]

    ref_anchor = dict(ident.reference_anchor)
    if cfg.reference_point is not None:
        ref_anchor = {
            "label": "自定义参考地 (0V)",
            "refdes": "",
            "pin": "",
            "layer": cfg.reference_point[0],
            "x_mm": round(float(cfg.reference_point[1]), 3),
            "y_mm": round(float(cfg.reference_point[2]), 3),
        }

    mesh_builder = build_gnd_mesh if build_mesh_fn is None else build_mesh_fn
    mesh = mesh_builder(board, gnd_net, decaps, ref_anchor, cfg, discretization)
    antipad_radius_cells = max(1, int(math.ceil(1.15 / max(min(mesh.dx_mm, mesh.dy_mm), 0.1))))

    port_gnd_pads: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if pad.refdes and pad.net == gnd_net:
            port_gnd_pads.setdefault(pad.refdes, []).append(pad)

    # If the auto-selected 0V reference pad happened to land on a tiny disconnected pour
    # stub at the current raster pitch while the dominant ground plane holds the enabled
    # aggressors, re-anchor onto a GND pad on the dominant component so the entire board
    # does not unnecessarily remesh or lose DC reference.
    if cfg.reference_point is None and len(mesh.dc_labels) > 0:
        dc_counts = np.bincount(mesh.dc_labels)
        cur_ref_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
        dom_label = int(np.argmax(dc_counts))
        if (
            len(dc_counts) > 1
            and cur_ref_label != dom_label
            and dc_counts[cur_ref_label] < 0.25 * dc_counts[dom_label]
            and dc_counts[dom_label] >= 0.5 * mesh.n_gnd_nodes
        ):
            raw_agg_hits = [
                _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    a.layer,
                    a.x_mm,
                    a.y_mm,
                )
                for a in active_aggs
            ]
            agg_node_set = {h[0] for h in raw_agg_hits if h is not None}
            agg_on_dom = sum(
                1 for h in raw_agg_hits if h is not None and int(mesh.dc_labels[h[0]]) == dom_label
            )
            agg_on_cur = sum(
                1
                for h in raw_agg_hits
                if h is not None and int(mesh.dc_labels[h[0]]) == cur_ref_label
            )
            if agg_on_dom > agg_on_cur:
                agg_ref_set = {a.refdes for a in active_aggs if a.refdes}
                comp_by_ref = {c.refdes: c for c in board.components if c.refdes}
                orig_refdes = str(ref_anchor.get("refdes", "") or "").strip()
                ax0, ay0 = active_aggs[0].x_mm, active_aggs[0].y_mm
                best_reanchor: tuple[int, float, Pad, tuple[int, int, int, int], str] | None = None
                for pad in board.pads:
                    if pad.net != gnd_net or not pad.refdes:
                        continue
                    pl_name = pad_copper_layer(pad, mesh.layer_names)
                    cand = _nearest_active_node(
                        mesh.active_mask,
                        mesh.node_id,
                        mesh.layer_names,
                        mesh.x_coords_mm,
                        mesh.y_coords_mm,
                        pl_name,
                        pad.x_mm,
                        pad.y_mm,
                    )
                    if (
                        cand is None
                        or int(mesh.dc_labels[cand[0]]) != dom_label
                        or cand[0] in agg_node_set
                    ):
                        continue
                    c_obj = comp_by_ref.get(pad.refdes)
                    if pad.refdes == orig_refdes:
                        tier = 0
                    elif is_connector_component(pad.refdes, c_obj) and pad.refdes not in agg_ref_set:
                        tier = 1
                    elif pad.refdes not in agg_ref_set:
                        tier = 2
                    else:
                        tier = 3
                    # Prefer same refdes / connector, then farthest from primary aggressor for clean 0V ref
                    dist = math.hypot(pad.x_mm - ax0, pad.y_mm - ay0)
                    score = (tier, -dist)
                    if best_reanchor is None or score < (best_reanchor[0], best_reanchor[1]):
                        best_reanchor = (tier, -dist, pad, cand, pl_name)
                if best_reanchor is not None:
                    _, _, r_pad, (new_ref_idx, new_ref_li, new_ref_r, new_ref_c), new_pl = best_reanchor
                    mesh.ref_gnd_nodes = np.array([new_ref_idx], dtype=np.int32)
                    ref_anchor = {
                        "label": f"{r_pad.refdes}.{r_pad.pin} ({gnd_net} 0V 参考)",
                        "refdes": r_pad.refdes,
                        "pin": r_pad.pin,
                        "layer": new_pl,
                        "x_mm": round(float(r_pad.x_mm), 3),
                        "y_mm": round(float(r_pad.y_mm), 3),
                    }
                    # Recompute cavity rail anchors around the updated 0V reference node.
                    n_ideal_start = mesh.n_gnd_nodes + len(mesh.planes.coords)
                    new_anchors = list(
                        range(n_ideal_start, n_ideal_start + len(mesh.ideal_rails))
                    )
                    for rail in mesh.planes.rails:
                        if not _is_dc_supply_rail_net(board, rail) or _is_phase_node_name(rail):
                            continue
                        port = mesh.planes.port(
                            new_ref_li,
                            new_ref_r,
                            new_ref_c,
                            rail,
                            max_radius_cells=antipad_radius_cells,
                        )
                        if port < 0 and r_pad.refdes:
                            for p in board.pads:
                                if p.refdes == r_pad.refdes and p.net == rail:
                                    p_ln = pad_copper_layer(p, mesh.layer_names)
                                    p_li = (
                                        mesh.layer_names.index(p_ln)
                                        if p_ln in mesh.layer_names
                                        else new_ref_li
                                    )
                                    p_c = int(
                                        np.clip(
                                            np.argmin(np.abs(mesh.x_coords_mm - p.x_mm)),
                                            0,
                                            len(mesh.x_coords_mm) - 1,
                                        )
                                    )
                                    p_r = int(
                                        np.clip(
                                            np.argmin(np.abs(mesh.y_coords_mm - p.y_mm)),
                                            0,
                                            len(mesh.y_coords_mm) - 1,
                                        )
                                    )
                                    port = mesh.planes.port(
                                        p_li, p_r, p_c, rail, max_radius_cells=antipad_radius_cells
                                    )
                                    if port >= 0:
                                        break
                        if port >= 0:
                            new_anchors.append(port)
                    mesh.ref_cav_nodes = np.array(sorted(set(new_anchors)), dtype=np.int32)

    # Map aggressor & victim ports onto active GND (and cavity) mesh nodes.
    # Validate power-cavity binding per electrical CONNECTED COMPONENT of mesh.planes (not just
    # by rail name), so an unanchored 1-cell raster fragment with ~0.05 pF and zero decaps never
    # receives -1 A and produces a 300 GOhm 1/(omega*C) open-circuit artifact.
    n_plane = len(mesh.planes.coords)
    cav_comp_labels: np.ndarray | None = None
    valid_cav_comps: set[int] = set()
    if n_plane > 0:
        pu = np.r_[mesh.planes.h_u, mesh.planes.via_u] - mesh.n_gnd_nodes
        pv = np.r_[mesh.planes.h_v, mesh.planes.via_v] - mesh.n_gnd_nodes
        p_graph = csr_matrix(
            (np.ones(len(pu), dtype=np.int8), (pu, pv)), shape=(n_plane, n_plane)
        )
        _, cav_comp_labels = connected_components(p_graph, directed=False, return_labels=True)
        for cid in mesh.ref_cav_nodes:
            local = int(cid) - mesh.n_gnd_nodes
            if 0 <= local < n_plane:
                valid_cav_comps.add(int(cav_comp_labels[local]))
        for dv_node in mesh.decap_v:
            local = int(dv_node) - mesh.n_gnd_nodes
            if 0 <= local < n_plane:
                valid_cav_comps.add(int(cav_comp_labels[local]))
        if len(mesh.planes.cap_f) > 0:
            lu = mesh.planes.cap_u - mesh.n_gnd_nodes
            lv = mesh.planes.cap_v - mesh.n_gnd_nodes
            pf = mesh.planes.cap_f * 1.0e12
            n_comp = int(np.max(cav_comp_labels)) + 1
            cap_pf_comp = np.zeros(n_comp, dtype=np.float64)
            mu = (lu >= 0) & (lu < n_plane)
            if np.any(mu):
                np.add.at(cap_pf_comp, cav_comp_labels[lu[mu]], pf[mu])
            mv = (lv >= 0) & (lv < n_plane)
            if np.any(mv):
                same = (
                    mu
                    & mv
                    & (
                        cav_comp_labels[np.clip(lu, 0, n_plane - 1)]
                        == cav_comp_labels[np.clip(lv, 0, n_plane - 1)]
                    )
                )
                mv_add = mv & ~same
                if np.any(mv_add):
                    np.add.at(cap_pf_comp, cav_comp_labels[lv[mv_add]], pf[mv_add])
            valid_cav_comps.update(int(c) for c in np.flatnonzero(cap_pf_comp >= 20.0))

    agg_gnd_nodes_l: list[int] = []
    agg_cav_nodes_l: list[int] = []
    agg_ret_nodes_l: list[int] = []
    agg_rcv_refs: list[str] = []

    # A port whose snapped cell sits on a DC-floating island (an exposed pad or pin whose
    # thermal spokes the raster cannot resolve) would report a capacitive 1/(jwC) impedance
    # instead of the copper return path. Prefer another GND pin of the same part on the
    # referenced copper, then referenced copper on the same layer touching the pad outline.
    ref_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
    cell_diag_mm = math.hypot(mesh.dx_mm, mesh.dy_mm)

    def _referenced_hit(port, hit):
        if hit is None or int(mesh.dc_labels[hit[0]]) == ref_label:
            return hit
        best = None
        for pad in port_gnd_pads.get(port.refdes or "", ()):
            p_layer = pad_copper_layer(pad, mesh.layer_names)
            cand = _nearest_active_node(
                mesh.active_mask, mesh.node_id, mesh.layer_names,
                mesh.x_coords_mm, mesh.y_coords_mm, p_layer, pad.x_mm, pad.y_mm,
            )
            if (
                cand is None
                or int(mesh.dc_labels[cand[0]]) != ref_label
                or cand[0] in mesh.ref_gnd_nodes
            ):
                continue
            dist = math.hypot(pad.x_mm - port.x_mm, pad.y_mm - port.y_mm)
            if best is None or dist < best[0]:
                best = (dist, cand, pad, p_layer)
        if best is not None:
            _, cand, pad, p_layer = best
            port.x_mm, port.y_mm, port.pin, port.layer = (
                float(pad.x_mm), float(pad.y_mm), pad.pin, p_layer
            )
            return cand
        pad_ref = port.refdes or ""
        if pad_ref not in port_gnd_pads and port.pin and "." in str(port.pin):
            pad_ref = str(port.pin).split(".", 1)[0]
        own = [
            p
            for p in port_gnd_pads.get(pad_ref, ())
            if math.hypot(p.x_mm - port.x_mm, p.y_mm - port.y_mm) < 1e-3
        ]
        if not own:
            # A free-standing probe or a user coordinate has no outline to extend.
            return hit
        snap_radius_mm = 0.5 * math.hypot(own[0].width_mm, own[0].height_mm) + cell_diag_mm
        ll, rr, cc = np.nonzero(mesh.active_mask)
        ids = mesh.node_id[ll, rr, cc]
        keep = (mesh.dc_labels[ids] == ref_label) & ~np.isin(ids, mesh.ref_gnd_nodes)
        if not np.any(keep):
            return hit
        ll, rr, cc, ids = ll[keep], rr[keep], cc[keep], ids[keep]
        d2 = (mesh.x_coords_mm[cc] - port.x_mm) ** 2 + (mesh.y_coords_mm[rr] - port.y_mm) ** 2
        # Only the pad's own layer: an unresolved spoke joins the surrounding pour. Moving a
        # port to another layer without a via would invent a connection that does not exist.
        same = ll == hit[1]
        if np.any(same):
            k = int(np.flatnonzero(same)[np.argmin(d2[same])])
            if d2[k] <= snap_radius_mm**2:
                return int(ids[k]), int(ll[k]), int(rr[k]), int(cc[k])
        return hit

    def _find_valid_same_rail_cav(layer_i: int, row_i: int, col_i: int, r_id: int) -> int:
        if cav_comp_labels is None or r_id <= 0 or not valid_cav_comps:
            return -1
        ny_p, nx_p = mesh.planes.rail_id.shape[1:]
        r0 = max(0, row_i - antipad_radius_cells)
        r1 = min(ny_p, row_i + antipad_radius_cells + 1)
        c0 = max(0, col_i - antipad_radius_cells)
        c1 = min(nx_p, col_i + antipad_radius_cells + 1)
        sub_rid = mesh.planes.rail_id[:, r0:r1, c0:c1]
        sub_nodes = mesh.planes.nodes[:, r0:r1, c0:c1]
        ll, rr, cc = np.nonzero(sub_rid == r_id)
        if not len(ll):
            return -1
        best_score: tuple[int, int] | None = None
        best_node = -1
        for k in range(len(ll)):
            node = int(sub_nodes[ll[k], rr[k], cc[k]])
            local = node - mesh.n_gnd_nodes
            if 0 <= local < n_plane and int(cav_comp_labels[local]) in valid_cav_comps:
                dr = int(r0 + rr[k]) - row_i
                dc = int(c0 + cc[k]) - col_i
                dist2 = dr * dr + dc * dc
                if dist2 <= antipad_radius_cells * antipad_radius_cells:
                    sc = (dist2, abs(int(ll[k]) - layer_i))
                    if best_score is None or sc < best_score:
                        best_score = sc
                        best_node = node
        return best_node

    for agg in active_aggs:
        hit = _nearest_active_node(
            mesh.active_mask,
            mesh.node_id,
            mesh.layer_names,
            mesh.x_coords_mm,
            mesh.y_coords_mm,
            agg.layer,
            agg.x_mm,
            agg.y_mm,
        )
        hit = _referenced_hit(agg, hit)
        if hit is None:
            raise ValueError(f"Could not bind aggressor {agg.port_id!r} to active GND copper.")
        g_idx, li, r_a, c_a = hit
        # Fixed rows discard the unit-current RHS. Distinct pad coordinates
        # can still snap to the same cell, including in ReturnStudy previews.
        if g_idx in mesh.ref_gnd_nodes:
            raise ValueError(
                f"注入源 {agg.port_id} 与参考地 {ref_anchor['label']} 落在同一网格节点，"
                "无法计算回流阻抗。请更换注入点或参考地，若两点相邻可细化网格。"
            )
        agg_gnd_nodes_l.append(g_idx)
        # Never return a high-speed IO signal or non-supply net through an unrelated power rail.
        power = agg.associated_net
        if agg.kind == "high_speed_io":
            cav_idx = -1
        elif power and (not _is_dc_supply_rail_net(board, power, intent) or power not in mesh.planes.rails):
            cav_idx = -1
        else:
            cav_idx = mesh.planes.port(
                li, r_a, c_a, power, max_radius_cells=antipad_radius_cells
            )
            if (
                cav_comp_labels is not None
                and mesh.n_gnd_nodes <= cav_idx < mesh.n_gnd_nodes + n_plane
            ):
                local = cav_idx - mesh.n_gnd_nodes
                if int(cav_comp_labels[local]) not in valid_cav_comps:
                    c_pos = tuple(mesh.planes.coords[local])
                    r_id = int(mesh.planes.rail_id[c_pos])
                    cav_idx = _find_valid_same_rail_cav(li, r_a, c_a, r_id)
        agg_cav_nodes_l.append(cav_idx)

        # Resolve balanced signal-loop receiver GND node for routed high-speed signals.
        ret_idx = -1
        rcv_ref = ""
        if agg.kind == "high_speed_io" and len(agg.trace_path_mm) >= 2 and cav_idx < 0:
            pts_tr = list(agg.trace_path_mm)
            if math.hypot(pts_tr[-1][0] - agg.x_mm, pts_tr[-1][1] - agg.y_mm) < math.hypot(
                pts_tr[0][0] - agg.x_mm, pts_tr[0][1] - agg.y_mm
            ):
                pts_tr = pts_tr[::-1]
            rx, ry = float(pts_tr[-1][0]), float(pts_tr[-1][1])
            best_gpad: Pad | None = None
            if agg.associated_net:
                cand_refs = {
                    p.refdes
                    for p in board.pads
                    if p.refdes
                    and p.refdes != agg.refdes
                    and p.net == agg.associated_net
                    and math.hypot(p.x_mm - rx, p.y_mm - ry) <= 4.0
                }
                if cand_refs:
                    cand_gpads = [
                        p for p in board.pads if p.refdes in cand_refs and p.net == gnd_net
                    ]
                    if cand_gpads:
                        best_gpad = min(
                            cand_gpads, key=lambda p: (p.x_mm - rx) ** 2 + (p.y_mm - ry) ** 2
                        )
                        rcv_ref = best_gpad.refdes
            if best_gpad is not None:
                r_hit = _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    pad_copper_layer(best_gpad, mesh.layer_names),
                    best_gpad.x_mm,
                    best_gpad.y_mm,
                )
            else:
                r_hit = _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    agg.trace_layer if agg.trace_layer in mesh.layer_names else agg.layer,
                    rx,
                    ry,
                )
            if (
                r_hit is not None
                and r_hit[0] != g_idx
                and mesh.dc_labels[r_hit[0]] == mesh.dc_labels[g_idx]
            ):
                ret_idx = int(r_hit[0])
        agg_ret_nodes_l.append(ret_idx)
        agg_rcv_refs.append(rcv_ref)

    agg_gnd_nodes = np.array(agg_gnd_nodes_l, dtype=np.int32)
    agg_cav_nodes = np.array(agg_cav_nodes_l, dtype=np.int32)
    mesh.agg_port_gnd_nodes = agg_gnd_nodes.copy()
    mesh.agg_ret_gnd_nodes = np.array(agg_ret_nodes_l, dtype=np.int32)
    # When all active excitations are balanced signal loops (zero power-cavity injection),
    # do not short supply planes to GND at an arbitrary reference_point corner.
    if len(agg_ret_nodes_l) > 0 and all(r >= 0 for r in agg_ret_nodes_l) and np.all(
        agg_cav_nodes < mesh.n_gnd_nodes
    ):
        mesh.ref_cav_nodes = np.empty(0, dtype=np.int32)

    vic_gnd_nodes_l: list[int] = []
    for vic in active_vics:
        hit = _nearest_active_node(
            mesh.active_mask,
            mesh.node_id,
            mesh.layer_names,
            mesh.x_coords_mm,
            mesh.y_coords_mm,
            vic.layer,
            vic.x_mm,
            vic.y_mm,
        )
        hit = _referenced_hit(vic, hit)
        if hit is None:
            raise ValueError(f"Could not bind victim {vic.port_id!r} to active GND copper.")
        vic_gnd_nodes_l.append(hit[0])
    # A probe on a copper island with no DC path to the reference is a separate return
    # domain. Its bounce relative to this GND is undefined at DC; keep it out of the
    # comparison rather than discarding the DC point of every other port.
    floating_probe = [
        int(mesh.dc_labels[node]) != ref_label for node in vic_gnd_nodes_l
    ]
    if any(floating_probe) and not all(floating_probe):
        dropped = [v.port_id for v, f in zip(active_vics, floating_probe, strict=True) if f]
        for vic, flag in zip(active_vics, floating_probe, strict=True):
            if flag:
                vic.enabled = False
        vic_gnd_nodes_l = [
            n for n, f in zip(vic_gnd_nodes_l, floating_probe, strict=True) if not f
        ]
        active_vics = [v for v, f in zip(active_vics, floating_probe, strict=True) if not f]
        ident.notes.append(
            f"敏感端 {', '.join(dropped)} 所在地铜与参考地无直流连接（独立地岛），已停用其地弹比较。"
        )
    vic_gnd_nodes = np.array(vic_gnd_nodes_l, dtype=np.int32)

    # For each (victim j, aggressor m), store driver reference node g_m when victim j IS the
    # signal receiver of balanced loop m (else -1 => zero-mean island gauge).
    vic_ref_mat = np.full((len(active_vics), len(active_aggs)), -1, dtype=np.int32)
    for m, agg in enumerate(active_aggs):
        r_idx = agg_ret_nodes_l[m]
        if r_idx < 0:
            continue
        for j, vic in enumerate(active_vics):
            if vic_gnd_nodes_l[j] == r_idx or (
                vic.refdes and agg_rcv_refs[m] and vic.refdes == agg_rcv_refs[m]
            ):
                vic_ref_mat[j, m] = agg_gnd_nodes_l[m]
    mesh.vic_ref_gnd_nodes = vic_ref_mat

    if tracker:
        tracker.update_subprogress("mesh_ports", 0.96, "映射激励端口与走线互感")
    trace_stencils = build_trace_mutual_stencils(mesh, active_aggs)

    return _ScanSetup(
        cfg,
        ident,
        aggressors,
        victims,
        ref_anchor,
        mesh,
        agg_gnd_nodes,
        agg_cav_nodes,
        vic_gnd_nodes,
        trace_stencils,
    )

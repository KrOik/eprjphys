"""Conjugate power and field recovery after trace replacement.

The original copper raster remains the thermal grid. Voltage is averaged separately
per connected piece, |J| is a peak envelope, and watts are *summed*, not averaged.
No coarse interior value or old barrel loss contributes inside a replaced window.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np

from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.dc_types import (
    DcBalance,
    DcIr25DResult,
    RoiRefinedIrResult,
    RoiSubmodelResult,
    ViaCurrentResult,
    _extract_top_hotspots,
)
from eprjphys.solvers.roi_network import Network, Operator
from eprjphys.solvers.roi_schur import CoarseSolve, FineState

if TYPE_CHECKING:
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel


@dataclass
class _Ledger:
    kcl: float = 0.0
    interface_kcl: float = 0.0
    source_a: float = 0.0
    sink_a: float = 0.0
    work: float = 0.0
    power: float = 0.0
    contact_w: float = 0.0
    port_w: float = 0.0
    via_count: int = 0
    port_count: int = 0
    fallback_count: int = 0
    max_drop: float = -np.inf
    # Shifted potential weighted by each terminal's share in this subdomain.
    sink_values: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    sink_weights: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    vias: dict[int, ViaCurrentResult] = field(default_factory=dict)

    def add(self, other: _Ledger) -> None:
        self.kcl = max(self.kcl, other.kcl)
        self.max_drop = max(self.max_drop, other.max_drop)
        for key in (
            "source_a",
            "sink_a",
            "work",
            "power",
            "contact_w",
            "port_w",
            "via_count",
            "port_count",
            "fallback_count",
        ):
            setattr(self, key, getattr(self, key) + getattr(other, key))
        for name in other.sink_values:
            self.sink_values[name] += other.sink_values[name]
            self.sink_weights[name] += other.sink_weights[name]
        if self.vias.keys() & other.vias.keys():
            raise ValueError("Barrel assigned to more than one domain.")
        self.vias.update(other.vias)


@dataclass(slots=True)
class _Fields:
    nodes: np.ndarray
    density: np.ndarray
    heat: np.ndarray
    ledger: _Ledger
    node_heat: np.ndarray


def _via(meta, segments, resistance, power, contact):
    spec = meta.via
    return ViaCurrentResult(
        spec.via_id,
        spec.net,
        spec.x_mm,
        spec.y_mm,
        spec.start_layer,
        spec.end_layer,
        spec.drill_mm,
        spec.pad_mm,
        spec.plating_m,
        meta.total_barrel_m,
        float(resistance),
        max(segments.values(), key=abs, default=0.0),
        float(power),
        bool(segments),
        segments,
        float(contact),
    )


def _barrels(op, keep, current, power, ledger):
    net = op.network
    contact_w = defaultdict(float)
    for c in net.contacts:
        if keep[c.row]:
            ledger.contact_w += float(power[c.row])
            if c.via_index is None:
                ledger.port_count += 1
                ledger.port_w += float(power[c.row])
            else:
                ledger.via_count += 1
                contact_w[c.via_index] += power[c.row]
    segments = defaultdict(dict)
    axial = defaultdict(float)
    resistance = defaultdict(float)
    for b, r in zip(net.barrels, op.segment_r, strict=True):
        if not keep[b.rows.start]:
            continue
        idx = b.via_index
        i = net.grid.vias[idx].direction_sign * float(current[b.rows].sum())
        segments[idx][b.top, b.bottom] = float(i)
        resistance[idx] += r
        axial[idx] += power[b.rows].sum()
    for idx, currents in segments.items():
        ledger.vias[idx] = _via(
            net.grid.vias[idx], currents, resistance[idx], axial[idx], contact_w[idx]
        )


def _recover(
    model: CachedDCIRModel,
    op: Operator,
    v: np.ndarray,
    *,
    fine: FineState | None = None,
    states: list[FineState] | None = None,
) -> _Fields:
    net = op.network
    mesh, grid = net.mesh, net.grid
    keep = np.ones(len(net.owner), dtype=bool)
    live = np.ones(net.n_dofs, dtype=bool)
    reaction = np.zeros_like(v)
    if fine is not None:
        reaction -= net.mean.T @ fine.current
    for state in states or ():
        keep[state.patch.rows] = False
        live[state.patch.interior] = False
        reaction[state.patch.interface] += state.current

    dv, i = op.currents(v)
    i[~keep] = 0.0
    power = dv * i
    # Reconstruct physical currents from differences rather than using the LU residual.
    imbalance = net.diff.T @ i - net.load + reaction
    fixed = live & ~net.free
    ledger = _Ledger()
    ledger.kcl = float(np.max(abs(imbalance[live & net.free]), initial=0.0))
    for state in states or ():
        # Shared faces of adjacent subdomains carry both reactions.
        mismatch = float(np.max(abs(imbalance[state.patch.interface]), initial=0.0))
        ledger.interface_kcl = max(ledger.interface_kcl, mismatch)
    ledger.source_a = float(imbalance[fixed].sum())
    ledger.sink_a = -float(net.load[live].sum())
    ledger.power = float(power.sum())
    ledger.work = float(net.load[live] @ v[live] + imbalance[fixed] @ v[fixed])
    ledger.max_drop = float(np.max(-v[: net.n][live[: net.n]], initial=-np.inf))
    if fine is not None:
        # These two terms are included only in the standalone submodel's audit.
        ledger.work += float(fine.current @ (net.mean @ v))
        ledger.source_a += float(fine.current.sum())
    ledger.fallback_count = sum(int(live[a]) for a in net.fallback)
    _barrels(op, keep, i, power, ledger)
    for port in net.electrodes:
        selected = live[port.ids]
        if port.source or not np.any(selected):
            continue
        weights = port.weights[selected]
        values = v[port.ids[selected]]
        ledger.sink_values[port.term.name] += float(weights @ values)
        ledger.sink_weights[port.term.name] += float(weights.sum())
        ledger.max_drop = max(ledger.max_drop, float(np.max(-values)))

    n = net.n_plane
    cell_w = np.bincount(mesh.owner, weights=power[:n], minlength=net.n)
    heat = np.asarray(net.heat @ power[n:]).reshape(grid.shape)
    np.add.at(heat, tuple(grid.coords.T), cell_w)
    # First moment of the inward flux divided by piece area equals the mean sheet
    # current (up to sign). A/mm divided by thickness in mm gives A/mm^2.
    components = [
        np.bincount(mesh.owner, weights=i[:n] * x, minlength=net.n) for x in mesh.offsets.T
    ]
    thickness_mm = 1e3 * model.thicknesses_m[grid.coords[:, 0]]
    density = np.hypot(*components) / (mesh.areas * thickness_mm)
    node_heat = cell_w + (net.node_heat @ power[n:])[: net.n]
    return _Fields(v[: net.n].copy(), density, heat, ledger, node_heat)


def _sink_values(model, ledger):
    volts = {}
    comp = defaultdict(list)
    weights = defaultdict(list)
    weighted = 0.0
    for term, _, _ in model.active_sink_entries:
        weight = ledger.sink_weights.get(term.name, 0.0)
        if not weight:
            continue
        value = ledger.sink_values[term.name] / weight
        current = float(term.current_a) * model.current_scale * weight
        weighted -= current * value
        volts[term.name] = model.v_ref + value
        ref = term.name.split(".", 1)[0]
        comp[ref].append(-1e3 * value)
        weights[ref].append(abs(current))
    by_component = {
        k: float(np.average(v, weights=weights[k] if sum(weights[k]) else None))
        for k, v in comp.items()
    }
    return volts, by_component, weighted / ledger.sink_a if ledger.sink_a else 0.0


def _to_result(
    model: CachedDCIRModel,
    net: Network,
    fields: _Fields,
    temp: np.ndarray,
    top_n: int,
    *,
    local: bool,
    solver: str,
) -> DcIr25DResult:
    grid = net.grid
    ledger = fields.ledger
    v = model.v_ref + fields.nodes
    vv, j = (np.full(grid.shape, np.nan) for _ in range(2))
    # Display the largest piece, not the potential averaged across an insulating gap.
    coords = grid.coords
    order = np.argsort(net.mesh.areas, kind="stable")
    vv[tuple(coords[order].T)] = v[order]
    np.fmax.at(j, tuple(coords.T), fields.density)
    active = np.isfinite(vv)
    nodes = v
    node_heat = fields.node_heat
    if not local:
        nodes = np.full(model.n_copper, np.nan)
        nodes[grid.parent] = v
        node_heat = np.zeros(model.n_copper)
        node_heat[grid.parent] = fields.node_heat
        for idx, meta in enumerate(model.via_meta):
            if idx not in ledger.vias:
                r = meta.r_nom_20c * (1.0 + CU_ALPHA_20C * (float(np.mean(temp)) - 20.0))
                ledger.vias[idx] = _via(meta, {}, r, 0.0, 0.0)
    vias = []
    for _, record in sorted(ledger.vias.items()):
        segments = {
            (model.layer_names[a], model.layer_names[b]): value
            for (a, b), value in record.segment_currents_a.items()
        }
        vias.append(replace(record, segment_currents_a=segments))
    sinks, components, avg = _sink_values(model, ledger)
    hotspots = _extract_top_hotspots(
        model.layer_names,
        grid.xs,
        grid.ys,
        grid.dx,
        grid.dy,
        j,
        vv,
        fields.heat,
        model.v_ref,
        top_n,
        model.min_hotspot_separation_mm,
    )
    port = abs(ledger.source_a - ledger.sink_a)
    work = abs(ledger.work - ledger.power)
    integral = abs(float(fields.heat.sum()) - ledger.power)
    limit = 1e-12 + 1e-7 * abs(ledger.power)
    scale = max(1.0, abs(ledger.sink_a))
    balance = DcBalance(
        ledger.kcl,
        port,
        work,
        integral,
        bool(
            max(ledger.kcl, port) <= 1e-8 * scale
            and max(work, integral) <= limit
            and np.min(fields.heat, initial=0.0) >= -limit
        ),
    )
    calibration = None
    if net.calibration:
        calibration = {
            "model": "log_self_response",
            "via_contacts": ledger.via_count,
            "port_contacts": ledger.port_count,
            "native_fallbacks": ledger.fallback_count,
            "via_contact_power_w": ledger.contact_w - ledger.port_w,
            "port_contact_power_w": ledger.port_w,
            "port_radius_mm": net.calibration.port_radius_mm,
        }
    return DcIr25DResult(
        layer_names=model.layer_names,
        layer_thicknesses_m=tuple(map(float, model.thicknesses_m)),
        layer_z_mm=model.layer_z_mm,
        x_coords_mm=grid.xs,
        y_coords_mm=grid.ys,
        dx_mm=grid.dx,
        dy_mm=grid.dy,
        copper_mask=active if local else model.copper_mask,
        active_mask=active,
        voltage_v=vv,
        current_density_a_per_mm2=j,
        joule_power_map_w=fields.heat,
        max_ir_drop_v=ledger.max_drop,
        sink_avg_ir_drop_v=avg,
        total_current_a=ledger.sink_a,
        effective_resistance_ohm=ledger.power / ledger.sink_a**2 if ledger.sink_a else 0.0,
        source_current_a=ledger.source_a,
        joule_power_w=ledger.power,
        peak_current_density_a_per_mm2=float(np.nanmax(j)),
        active_cell_count=net.n,
        island_count=0 if local else model.island_count,
        island_cell_count=0 if local else model.island_cell_count,
        via_currents=vias,
        hotspots=hotspots,
        solver_used=solver,
        residual_norm=ledger.kcl / scale,
        reference_voltage_v=model.v_ref,
        skipped_sinks=() if local else model.skipped_sinks,
        sink_voltages_v=sinks,
        component_ir_drops_mv=components,
        conductance_scale=None if local else model.conductance_scale,
        balance=balance,
        node_voltage_v=nodes,
        node_joule_power_w=node_heat,
        contact_calibration=calibration,
    )


def _restrict(coarse, coarse_net, local, fine_net, w):
    parent = fine_net.grid.parent
    inside = w.contains(coarse_net.grid.coords)
    ids = coarse_net.grid.parent[inside]
    unique, inverse = np.unique(parent, return_inverse=True)
    if not np.array_equal(unique, ids):
        raise ValueError("Refined grid lost a connected copper piece.")
    areas = fine_net.mesh.areas
    coarse.nodes[inside] = np.bincount(inverse, weights=areas * local.nodes) / np.bincount(
        inverse, weights=areas
    )
    density = np.zeros(len(ids))
    np.maximum.at(density, inverse, local.density)
    coarse.density[inside] = density
    coarse.node_heat[inside] += np.bincount(inverse, weights=local.node_heat, minlength=len(ids))
    layers, nr, nc = local.heat.shape
    sy, sx = w.r1 - w.r0, w.c1 - w.c0
    coarse.heat[:, w.r0 : w.r1, w.c0 : w.c1] += local.heat.reshape(
        layers, sy, nr // sy, sx, nc // sx
    ).sum(axis=(2, 4))


def recover_result(
    model: CachedDCIRModel,
    base: CoarseSolve,
    states: list[FineState],
    updated: np.ndarray,
    residual: float,
    temp: np.ndarray,
    top_n: int,
    reason: str | None,
    probes: int,
    indicators: tuple,
) -> DcIr25DResult:
    op = base.op
    net = op.network
    coarse = _to_result(
        model,
        net,
        _recover(model, op, base.voltage),
        temp,
        top_n,
        local=False,
        solver=f"trace_{base.backend}",
    )
    if reason is None:
        return coarse
    fields = _recover(model, op, updated, states=states)
    residual = max(residual, fields.ledger.interface_kcl)
    fields.ledger.kcl = max(fields.ledger.kcl, residual)
    rois = []
    for index, state in enumerate(states, 1):
        patch = state.patch
        w = patch.window
        fine = patch.fine
        local = _recover(model, state.op, state.voltage, fine=state)
        result = _to_result(model, fine, local, temp, top_n, local=True, solver="trace_kkt")
        _restrict(fields, net, local, fine, w)
        # Cancel internal interface work exactly once. It was included in the
        # standalone ROI balance, never in the external board work.
        part = replace(
            local.ledger,
            source_a=local.ledger.source_a - float(state.current.sum()),
            work=local.ledger.work - float(state.current @ (fine.mean @ state.voltage)),
        )
        fields.ledger.add(part)
        roi = net.grid.roi_box(w, reason)
        sl = np.s_[:, w.r0 : w.r1, w.c0 : w.c1]
        # Include the same trace locations on both grids. A one-cell neck has
        # a nonzero drop even though its single coarse centre has zero range.
        old_nodes = base.voltage[: net.n][w.contains(net.grid.coords)]
        old = 1e3 * float(np.ptp(np.r_[old_nodes, base.voltage[patch.interface]]))
        new = 1e3 * float(np.ptp(np.r_[local.nodes, updated[patch.interface]]))
        rois.append(
            RoiSubmodelResult(
                index,
                roi,
                fine.grid.dx,
                fine.grid.dy,
                float(np.nanmax(coarse.current_density_a_per_mm2[sl])),
                result.peak_current_density_a_per_mm2,
                old,
                new,
                new - old,
                result.joule_power_w,
                float(coarse.joule_power_map_w[sl].sum()),
                "schur",
                result,
                result.hotspots,
                tuple(map(float, state.current)),
                tuple(map(float, updated[patch.interface] + model.v_ref)),
            )
        )
    dc = _to_result(model, net, fields, temp, top_n, local=False, solver=f"schur_{base.backend}")
    refinement = RoiRefinedIrResult(
        coarse,
        rois,
        1e3 * coarse.max_ir_drop_v,
        1e3 * dc.max_ir_drop_v,
        1e3 * (dc.max_ir_drop_v - coarse.max_ir_drop_v),
        coarse.peak_current_density_a_per_mm2,
        dc.peak_current_density_a_per_mm2,
        net.grid.dx,
        min((r.dx_fine_mm for r in rois), default=net.grid.dx),
        coupled_result=dc,
        interface_size=sum(len(s.patch.interface) for s in states),
        interface_residual_a=residual,
        probe_count=probes,
        dual_indicators=indicators,
    )
    # Avoid a reference cycle when an external consumer serializes dataclass fields.
    return replace(dc, roi_refinement=refinement)

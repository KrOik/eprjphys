"""Joint Power + Return GND complete loop 2.5D DC IR-Drop solver."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from eprjphys.core.intent import PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry, Pad
from eprjphys.core.net_layers import _polygon_area
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    CurrentHotspot,
    DcIr25DResult,
    TerminalSpec,
    resolve_board_terminals,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.dc_ir_core import _pad_copper_layer
from eprjphys.solvers.dc_types import (
    ContactCalibration,
    CoupledRoiConfig,
    DisconnectedSinksError,
    RoiBcMode,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents


@dataclass(frozen=True, slots=True)
class ComponentLoopDrop:
    """Per-component Power + GND return loop voltage-drop breakdown."""

    refdes: str
    current_a: float
    power_voltage_v: float
    power_drop_mv: float
    gnd_bounce_mv: float
    loop_drop_mv: float
    effective_supply_v: float
    gnd_return_matched: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "refdes": self.refdes,
            "current_a": round(self.current_a, 4),
            "power_voltage_v": round(self.power_voltage_v, 4),
            "power_drop_mv": round(self.power_drop_mv, 3),
            "gnd_bounce_mv": round(self.gnd_bounce_mv, 3),
            "loop_drop_mv": round(self.loop_drop_mv, 3),
            "effective_supply_v": round(self.effective_supply_v, 4),
            "gnd_return_matched": self.gnd_return_matched,
        }


@dataclass(slots=True)
class LoopIr25DResult:
    """Complete Power + GND return loop 2.5D IR-Drop solution."""

    power_net: str
    gnd_net: str
    nominal_voltage_v: float
    total_current_a: float
    power_result: DcIr25DResult
    gnd_result: DcIr25DResult
    gnd_bounce_map_v: np.ndarray
    power_drop_mv: float
    gnd_bounce_mv: float
    loop_drop_mv: float
    sink_avg_loop_drop_mv: float
    worst_effective_supply_v: float
    worst_component_refdes: str | None
    loop_effective_resistance_ohm: float
    total_loop_joule_power_w: float
    component_drops: list[ComponentLoopDrop]
    power_via_check: ViaCheckReport
    gnd_via_check: ViaCheckReport
    gnd_hotspots: list[CurrentHotspot]
    notes: tuple[str, ...] = ()
    thermal_feedback: bool = False

    def to_summary_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "power_net": self.power_net,
            "gnd_net": self.gnd_net,
            "nominal_voltage_v": round(self.nominal_voltage_v, 4),
            "total_current_a": round(self.total_current_a, 4),
            "power_drop_mv": round(self.power_drop_mv, 3),
            "gnd_bounce_mv": round(self.gnd_bounce_mv, 3),
            "loop_drop_mv": round(self.loop_drop_mv, 3),
            "sink_avg_loop_drop_mv": round(self.sink_avg_loop_drop_mv, 3),
            "worst_effective_supply_v": round(self.worst_effective_supply_v, 4),
            "worst_component_refdes": self.worst_component_refdes,
            "loop_effective_resistance_mohm": round(self.loop_effective_resistance_ohm * 1.0e3, 3),
            "supply_joule_power_w": self.power_result.joule_power_w,
            "ground_joule_power_w": self.gnd_result.joule_power_w,
            "total_loop_joule_power_w": self.total_loop_joule_power_w,
            "thermal_feedback": self.thermal_feedback,
            "ground_return_estimated": bool(self.notes),
            "power_overloaded_vias": self.power_via_check.overloaded_count,
            "gnd_overloaded_vias": self.gnd_via_check.overloaded_count,
            "gnd_max_via_utilization": round(self.gnd_via_check.max_utilization, 4),
            "component_drops": [c.to_dict() for c in self.component_drops],
            "notes": list(self.notes),
        }
        if getattr(self.power_result.roi_refinement, "coupled_result", None) is not None:
            out["bc_mode"] = "schur"
        if self.power_result.contact_calibration is not None:
            out["calibrated"] = True
        return out


def _rail_decouplers(board: BoardGeometry, net: str) -> dict[str, list[Pad]]:
    """Index the opposite lands of two-terminal capacitors, excluding connectors (CN*)."""
    parts: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if pad.is_netlist_pin and re.fullmatch(r"C\d+[A-Z]*", pad.refdes or "", re.I):
            parts.setdefault(pad.refdes, []).append(pad)
    returns: dict[str, list[Pad]] = {}
    for pads in parts.values():
        if len(pads) != 2 or not all(p.is_conductive for p in pads):
            continue
        a, b = pads
        if b.net == net:
            a, b = b, a
        if a.net == net and b.net and b.net != net and a.pin != b.pin:
            returns.setdefault(b.net, []).append(b)
    return returns


def _pad_area(pad: Pad) -> float:
    if pad.copper_polygons:
        return math.fsum(map(_polygon_area, pad.copper_polygons))
    return pad.width_mm * pad.height_mm


def _detect_return_gnd_net(
    board: BoardGeometry,
    power_net: str,
    target_refs: set[str],
    *,
    intent: PowerIntent | None = None,
    decouplers: dict[str, list[Pad]] | None = None,
) -> str:
    """Auto-detect the best return ground net with copper geometry on *board*."""
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}

    if intent is not None:
        rail = intent.get_rail(power_net)
        # An unconfirmed auto-draft may describe a different set of endpoints.
        if (
            rail is not None
            and rail.return_gnd_net in copper_nets
            and (rail.confirmed or not intent.auto_inferred or rail.role_source == "intent")
        ):
            return rail.return_gnd_net

    candidates: set[str] = set()
    if intent is not None:
        candidates.update(g for g in intent.ground_nets if g)
    candidates.update(n for n in board.nets if is_ground_net_name(n))
    candidates.update(n for n in copper_nets if is_ground_net_name(n))
    candidates.update(p.net for p in board.pads if p.net and is_ground_net_name(p.net))
    candidates.discard(power_net)

    copper_candidates = [n for n in candidates if n in copper_nets]
    if not copper_candidates:
        raise ValueError(
            f"Could not find a return ground net with copper geometry on board {board.name!r}. "
            "Pass gnd_net explicitly."
        )

    if decouplers is None:
        decouplers = _rail_decouplers(board, power_net)

    def _score(net_name: str) -> tuple[int, int, float, int, int, str]:
        g_pads = [p for p in board.pads_on_net(net_name) if p.is_conductive and p.is_netlist_pin]
        g_refs = {p.refdes for p in g_pads if p.refdes}
        overlap = len(g_refs & target_refs)
        caps = decouplers.get(net_name, [])
        area = math.fsum(map(_pad_area, caps))
        exact_gnd = 1 if net_name.strip().upper() == "GND" else 0
        return (-overlap, -len(caps), -area, -exact_gnd, -len(g_pads), net_name)

    copper_candidates.sort(key=_score)
    return copper_candidates[0]


def _terminal_centroid(terms: Sequence[TerminalSpec]) -> tuple[float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for t in terms:
        reg = t.region
        if (
            isinstance(reg, tuple)
            and len(reg) >= 2
            and all(isinstance(v, (int, float)) for v in reg[:2])
        ):
            xs.append(float(reg[0]))
            ys.append(float(reg[1]))
    if not xs:
        return (0.0, 0.0)
    return (float(np.mean(xs)), float(np.mean(ys)))


def _nearest_pad(
    pads: Sequence[Pad],
    x_mm: float,
    y_mm: float,
    exclude_keys: set[tuple[str, str]] | None = None,
) -> Pad | None:
    best: Pad | None = None
    best_d2 = math.inf
    for pad in pads:
        key = (pad.refdes, pad.pin)
        if exclude_keys and key in exclude_keys:
            continue
        d2 = (pad.x_mm - x_mm) ** 2 + (pad.y_mm - y_mm) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best = pad
    return best


@dataclass(slots=True)
class ReturnPath:
    net: str
    sources: list[TerminalSpec]
    sinks: list[TerminalSpec]
    load_currents: dict[str, float]
    terminal_names: dict[str, list[str]]
    matched: dict[str, bool]
    notes: list[str]


class GroundReturnDisconnectedError(ValueError):
    """The load has no connection to a return reference in the copper graph."""

    def __init__(self, net: str, load_refs: Sequence[str]) -> None:
        refs = "、".join(load_refs)
        super().__init__(f"当前求解网格中，负载 {refs} 在回流网络 {net} 上与电源的回流端点不连通。")


def resolve_return_path(
    board: BoardGeometry,
    net: str,
    power_res: DcIr25DResult,
    resolved_pwr_src: Sequence[TerminalSpec],
    resolved_pwr_snk: Sequence[TerminalSpec],
    *,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    gnd_sources: Sequence[TerminalSpec] | None = None,
    gnd_sinks: Sequence[TerminalSpec] | None = None,
) -> ReturnPath:
    """Share the same active loads and return pad assignment across DC and thermal solves."""
    layer_names = power_res.layer_names
    if gnd_net == net:
        raise ValueError(f"回流网络 {net!r} 不能与供电网络相同。")
    if gnd_net and not any(
        copper.net == gnd_net
        for group in (board.polygons, board.traces, board.pads)
        for copper in group
    ):
        raise ValueError(f"找不到回流网络 {gnd_net!r} 的铜层或焊盘，请检查网络名称。")
    # Determine effective active sink component currents (excluding any skipped sinks).
    skipped_set = set(power_res.skipped_sinks)
    active_comp_currents: dict[str, float] = {}
    active_comp_pads: dict[str, list[TerminalSpec]] = {}
    raw_active_total = 0.0
    for term in resolved_pwr_snk:
        if term.name in skipped_set:
            continue
        ref = term.name.split(".", 1)[0] if "." in term.name else term.name
        c_val = float(term.current_a or 0.0)
        active_comp_currents[ref] = active_comp_currents.get(ref, 0.0) + c_val
        active_comp_pads.setdefault(ref, []).append(term)
        raw_active_total += c_val

    # Scale if ignore_disconnected_sinks rescaled currents in power_res.
    if skipped_set and abs(raw_active_total) > 0.0:
        scale = power_res.total_current_a / raw_active_total
        for ref in active_comp_currents:
            active_comp_currents[ref] *= scale

    src_ref_set = {(t.name.split(".", 1)[0] if "." in t.name else t.name) for t in resolved_pwr_src}
    all_target_refs = src_ref_set | set(active_comp_currents.keys())

    # 2. Detect GND net and build GND return terminals.
    decouplers = _rail_decouplers(board, net)
    resolved_gnd_net = gnd_net or _detect_return_gnd_net(
        board, net, all_target_refs, intent=intent, decouplers=decouplers
    )
    gnd_pads = [
        p for p in board.pads_on_net(resolved_gnd_net) if p.is_conductive and p.is_netlist_pin
    ]
    caps = decouplers.get(resolved_gnd_net, [])
    notes: list[str] = []

    def anchor(x: float, y: float, exclude: set[tuple[str, str]]) -> tuple[Pad | None, str]:
        # Capacitors locate the local reference plane. No current is routed through
        # their dielectric. Avoid moving a terminal all the way across the board.
        cap = _nearest_pad(caps, x, y, exclude)
        if cap is not None and math.hypot(cap.x_mm - x, cap.y_mm - y) <= 12.0:
            return cap, f"same-rail {net} decoupling capacitor GND pad"

        def cost(p: Pad) -> float:
            # Limit the distance advantage of a wide land to 2x relative to 1 mm².
            return math.hypot(p.x_mm - x, p.y_mm - y) / min(2.0, max(0.5, _pad_area(p) ** 0.25))

        available = (p for p in gnd_pads if (p.refdes, p.pin) not in exclude)
        return min(available, key=cost, default=None), (
            "area-weighted nearby GND pad (no available same-rail capacitor within 12 mm, "
            "verify return path)"
        )

    # 2a. GND 0V reference terminals at source component(s).
    resolved_gnd_src: list[TerminalSpec] = list(gnd_sources) if gnd_sources is not None else []
    source_names = {t.name for t in resolved_gnd_src}
    used_gnd_src_pad_keys = {
        (p.refdes, p.pin) for p in gnd_pads if f"{p.refdes}.{p.pin}" in source_names
    }
    if not resolved_gnd_src:
        direct_src_gnd_pads = [p for p in gnd_pads if p.refdes in src_ref_set]
        if direct_src_gnd_pads:
            for pad in direct_src_gnd_pads:
                resolved_gnd_src.append(
                    TerminalSpec(
                        name=f"{pad.refdes}.{pad.pin}",
                        layer=_pad_copper_layer(pad, layer_names),
                        region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                        voltage_v=0.0,
                    )
                )
                used_gnd_src_pad_keys.add((pad.refdes, pad.pin))
        else:
            sx, sy = _terminal_centroid(resolved_pwr_src)
            # A proxy must not short a load's own ground pin to the reference.
            reserved = {(p.refdes, p.pin) for p in gnd_pads if p.refdes in active_comp_currents}
            nearest, origin = anchor(sx, sy, reserved)
            if nearest is not None:
                resolved_gnd_src.append(
                    TerminalSpec(
                        name=f"{nearest.refdes}.{nearest.pin}",
                        layer=_pad_copper_layer(nearest, layer_names),
                        region=(nearest.x_mm, nearest.y_mm, nearest.width_mm, nearest.height_mm),
                        voltage_v=0.0,
                    )
                )
                used_gnd_src_pad_keys.add((nearest.refdes, nearest.pin))
                notes.append(
                    f"Source ref(s) {sorted(src_ref_set)} had no direct pads on "
                    f"{resolved_gnd_net!r}; anchored 0V return reference at {origin} "
                    f"{nearest.refdes}.{nearest.pin}."
                )
            else:
                # Fallback to copper layer point nearest source centroid.
                gnd_layer = next(
                    (
                        p.layer
                        for p in board.polygons
                        if p.net == resolved_gnd_net and p.layer in layer_names
                    ),
                    layer_names[0],
                )
                resolved_gnd_src.append(
                    TerminalSpec(
                        name="GND_REF",
                        layer=gnd_layer,
                        region=(sx, sy),
                        voltage_v=0.0,
                    )
                )
                notes.append(
                    f"No pads found on {resolved_gnd_net!r}; anchored 0V return reference "
                    f"at ({sx:.2f}, {sy:.2f}) mm on {gnd_layer}."
                )

    # 2b. GND return current terminals for each active sink component.
    resolved_gnd_snk: list[TerminalSpec] = list(gnd_sinks) if gnd_sinks is not None else []
    # Track which GND terminal names belong to which power sink refdes (for exact bounce lookup).
    comp_to_gnd_term_names: dict[str, list[str]] = {}
    comp_gnd_matched: dict[str, bool] = {}

    if not resolved_gnd_snk:
        for ref in sorted(active_comp_currents):
            i_ref = active_comp_currents[ref]
            ref_gnd_pads = [
                p
                for p in gnd_pads
                if p.refdes == ref and (p.refdes, p.pin) not in used_gnd_src_pad_keys
            ]
            if ref_gnd_pads:
                comp_gnd_matched[ref] = True
                per_pad_i = i_ref / float(len(ref_gnd_pads))
                term_names: list[str] = []
                for pad in ref_gnd_pads:
                    tname = f"{ref}__GND__{pad.refdes}.{pad.pin}"
                    resolved_gnd_snk.append(
                        TerminalSpec(
                            name=tname,
                            layer=_pad_copper_layer(pad, layer_names),
                            region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                            current_a=per_pad_i,
                        )
                    )
                    term_names.append(tname)
                comp_to_gnd_term_names[ref] = term_names
            else:
                comp_gnd_matched[ref] = False
                cx, cy = _terminal_centroid(active_comp_pads.get(ref, ()))
                nearest, origin = anchor(cx, cy, used_gnd_src_pad_keys)
                if nearest is not None:
                    tname = f"{ref}__GND__{nearest.refdes}.{nearest.pin}"
                    resolved_gnd_snk.append(
                        TerminalSpec(
                            name=tname,
                            layer=_pad_copper_layer(nearest, layer_names),
                            region=(
                                nearest.x_mm,
                                nearest.y_mm,
                                nearest.width_mm,
                                nearest.height_mm,
                            ),
                            current_a=i_ref,
                        )
                    )
                    comp_to_gnd_term_names[ref] = [tname]
                    notes.append(
                        f"Sink {ref!r} has no direct pad on {resolved_gnd_net!r}; "
                        f"returned {i_ref:.3f} A via {origin} "
                        f"{nearest.refdes}.{nearest.pin}."
                    )
                else:
                    gnd_layer = next(
                        (
                            p.layer
                            for p in board.polygons
                            if p.net == resolved_gnd_net and p.layer in layer_names
                        ),
                        layer_names[0],
                    )
                    tname = f"{ref}__GND__PT"
                    resolved_gnd_snk.append(
                        TerminalSpec(
                            name=tname,
                            layer=gnd_layer,
                            region=(cx, cy),
                            current_a=i_ref,
                        )
                    )
                    comp_to_gnd_term_names[ref] = [tname]
                    notes.append(
                        f"Sink {ref!r} has no pad on {resolved_gnd_net!r}; "
                        f"returned {i_ref:.3f} A at ({cx:.2f}, {cy:.2f}) mm on {gnd_layer}."
                    )
    else:
        for term in resolved_gnd_snk:
            ref = term.name.split(".", 1)[0] if "." in term.name else term.name
            comp_to_gnd_term_names.setdefault(ref, []).append(term.name)
            comp_gnd_matched[ref] = True

    return ReturnPath(
        resolved_gnd_net,
        resolved_gnd_src,
        resolved_gnd_snk,
        active_comp_currents,
        comp_to_gnd_term_names,
        comp_gnd_matched,
        notes,
    )


def build_return_model(
    board: BoardGeometry,
    net: str,
    power: DcIr25DResult,
    *,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    default_board_thickness_mm: float = 1.6,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    **terminals: Any,
) -> tuple[ReturnPath, CachedDCIRModel]:
    """Build a cut-cell return graph on the forward lattice, including its coarsening."""
    src, snk, _ = resolve_board_terminals(board, net, layer_names=power.layer_names, **terminals)
    path = resolve_return_path(board, net, power, src, snk, gnd_net=gnd_net, intent=intent)
    dx, dy = power.dx_mm, power.dy_mm
    x, y = power.x_coords_mm, power.y_coords_mm
    # Ground-pour thermal reliefs can join a pad to its plane between lattice
    # centers. Cut cells retain these paths and keep separate pieces in one
    # cell electrically distinct, while losses still map to the same lattice.
    bounds = (x[0] - dx / 2, y[0] - dy / 2, x[-1] + dx / 2, y[-1] + dy / 2)
    try:
        model = CachedDCIRModel.from_board(
            board,
            path.net,
            sources=path.sources,
            sinks=path.sinks,
            dx_mm=dx,
            dy_mm=dy,
            bounds_mm=bounds,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells,
            solver=solver,
            use_cut_cells=True,
            ignore_disconnected_sinks=True,
        )
    except DisconnectedSinksError as exc:
        load_refs = [ref for ref, amps in sorted(path.load_currents.items()) if amps > 0]
        raise GroundReturnDisconnectedError(path.net, load_refs) from exc
    if (
        model.layer_names != power.layer_names
        or model.copper_mask.shape != power.voltage_v.shape
        or not np.allclose(model.x_coords_mm, x, rtol=0, atol=1e-9)
        or not np.allclose(model.y_coords_mm, y, rtol=0, atol=1e-9)
    ):
        raise ValueError("Return copper and thermal grids do not match.")
    if model.skipped_sinks:
        # Do not allow the DC solver's global rescaling to transfer one load's
        # return current to another device when a return pad is disconnected.
        active = {term.name for term, _, _ in model.active_sink_entries}
        missing_refs = [
            ref
            for ref, names in path.terminal_names.items()
            if path.load_currents[ref] > 0 and not active.intersection(names)
        ]
        if missing_refs:
            raise GroundReturnDisconnectedError(path.net, missing_refs)
        connected = []
        terms = {t.name: t for t in path.sinks}
        for ref, names in path.terminal_names.items():
            live = [terms[name] for name in names if name in active]
            connected.extend(
                replace(term, current_a=path.load_currents[ref] / len(live)) for term in live
            )
        model = CachedDCIRModel.from_mesh(
            model.mesh,
            path.sources,
            connected,
            solver=solver,
            ignore_disconnected_sinks=False,
        )
        model.net = path.net
    if not math.isclose(
        model.total_sink_current,
        power.total_current_a,
        rel_tol=1e-8,
        abs_tol=1e-12,
    ):
        raise ValueError("Return current does not match the supplied current.")
    return path, model


def solve_loop_ir_from_board(
    board: BoardGeometry,
    net: str,
    *,
    discretization=None,
    _power_result: DcIr25DResult | None = None,
    _ground_result: DcIr25DResult | None = None,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    gnd_sources: Sequence[TerminalSpec] | None = None,
    gnd_sinks: Sequence[TerminalSpec] | None = None,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    temp_c: float | np.ndarray = 25.0,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
    ambient_temp_c: float = 25.0,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    max_rois: int = 3,
    roi_bc_mode: RoiBcMode = "flux_matched",
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
) -> LoopIr25DResult:
    """Solve joint Power rail + Return GND network complete loop 2.5D IR-Drop.

    Computes both forward power-rail drop (`V_drop_pwr`) and return ground-plane
    bounce (`V_rise_gnd`), returning per-component effective supply voltages
    `V_eff = V_nom - V_drop_pwr - V_rise_gnd` and separate Power/GND via overload reports.
    """
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    layer_names = tuple(layer.name for layer in copper_layers)

    # Pull defaults from PowerIntent if provided and caller left kwargs unset.
    eff_sink_currents = sink_currents
    eff_sink_weights = sink_weights
    eff_source_refs = list(source_refs)
    eff_sink_refs = list(sink_refs)
    eff_v_source = v_source
    eff_total_current = total_current_a
    # The orchestration layer has already resolved the load distribution when
    # reusing a forward result. Do not reapply intent currents over its weights.
    if intent is not None and _power_result is None:
        rail = intent.get_rail(net)
        if rail is not None:
            if not eff_source_refs and sources is None:
                eff_source_refs = list(rail.source_refs)
            if not eff_sink_refs and sinks is None:
                eff_sink_refs = list(rail.load_refs)
            if eff_sink_currents is None and rail.sink_currents:
                eff_sink_currents = rail.sink_currents
            if eff_sink_weights is None and rail.sink_weights:
                eff_sink_weights = rail.sink_weights
            if eff_total_current is None and rail.max_current_a is not None:
                eff_total_current = float(rail.max_current_a)

    # Resolve power rail terminals & exact per-component sink currents.
    resolved_pwr_src, resolved_pwr_snk, comp_currents = resolve_board_terminals(
        board,
        net,
        sources=sources,
        sinks=sinks,
        source_refs=eff_source_refs,
        sink_refs=eff_sink_refs,
        v_source=eff_v_source,
        total_current_a=eff_total_current,
        sink_currents=eff_sink_currents,
        sink_weights=eff_sink_weights,
        layer_names=layer_names,
    )

    # 1. Solve Power rail forward path.
    def grid_for(rail, dx, dy):
        if (
            discretization is not None
            and dx == dy == discretization.requested_dx_mm
            and bounds_mm is None
            and auto_coarsen
            and subtract_foreign_via_antipads
            and antipad_clearance_mm == 0.1
            and default_board_thickness_mm == 1.6
            and max_grid_cells == discretization.max_grid_cells
        ):
            discretization.check_board(board)
            return discretization.power_grid(rail, False)
        return None

    # power_grid already coarsens to the requested cell budget. A second
    # coarsening pass is incompatible with the shared mesh and its contacts.
    # The orchestrator has already solved this load. Keep its terminal
    # voltages, including the temperature feedback and actual grid origin.
    power_grid = grid_for(net, dx_mm, dy_mm) if _power_result is None else None
    power_res = (
        _power_result
        if _power_result is not None
        else solve_dc_ir_from_board(
            board=board,
            discretization=power_grid,
            net=net,
            sources=resolved_pwr_src,
            sinks=resolved_pwr_snk,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            temp_c=temp_c,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen and power_grid is None,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            refine_hotspots=refine_hotspots,
            roi_dx_mm=roi_dx_mm,
            max_rois=max_rois,
            roi_bc_mode=roi_bc_mode,
            coupled_roi=coupled_roi,
            contact_calibration=contact_calibration,
        )
    )

    path = resolve_return_path(
        board,
        net,
        power_res,
        resolved_pwr_src,
        resolved_pwr_snk,
        gnd_net=gnd_net,
        intent=intent,
        gnd_sources=gnd_sources,
        gnd_sinks=gnd_sinks,
    )
    resolved_gnd_net = path.net
    resolved_gnd_src, resolved_gnd_snk = path.sources, path.sinks
    active_comp_currents = path.load_currents
    comp_to_gnd_term_names, comp_gnd_matched = path.terminal_names, path.matched
    notes = path.notes

    # 3. Solve Return GND network (Dirichlet 0V at source GND, +I_ref -> bounce = -V >= 0).
    # Use the same grid spacing/auto_coarsen as power rail for consistent resolution.
    gnd_grid = (
        grid_for(resolved_gnd_net, power_res.dx_mm, power_res.dy_mm)
        if _ground_result is None
        else None
    )
    gnd_res = (
        _ground_result
        if _ground_result is not None
        else solve_dc_ir_from_board(
            board=board,
            discretization=gnd_grid,
            net=resolved_gnd_net,
            sources=resolved_gnd_src,
            sinks=resolved_gnd_snk,
            dx_mm=power_res.dx_mm,
            dy_mm=power_res.dy_mm,
            bounds_mm=bounds_mm,
            temp_c=temp_c if np.ndim(temp_c) == 0 else float(np.mean(temp_c)),
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen and gnd_grid is None,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            refine_hotspots=refine_hotspots,
            roi_dx_mm=roi_dx_mm,
            max_rois=max_rois,
            roi_bc_mode=roi_bc_mode,
            coupled_roi=coupled_roi,
            contact_calibration=contact_calibration,
        )
    )

    gnd_bounce_map_v = np.where(
        gnd_res.active_mask,
        gnd_res.reference_voltage_v - gnd_res.voltage_v,
        np.nan,
    )

    # 4. Assemble per-component loop voltage drops & effective supply voltages.
    v_nom = power_res.reference_voltage_v
    sgn = -1.0 if v_nom < 0.0 else 1.0
    component_drops: list[ComponentLoopDrop] = []
    for ref in sorted(active_comp_currents):
        i_ref = active_comp_currents[ref]
        pwr_drop_mv = power_res.component_ir_drops_mv.get(ref, power_res.sink_avg_ir_drop_v * 1.0e3)
        pwr_v = v_nom - sgn * pwr_drop_mv * 1.0e-3

        gnd_t_names = comp_to_gnd_term_names.get(ref, [])
        gnd_vs = [
            gnd_res.reference_voltage_v - gnd_res.sink_voltages_v[tn]
            for tn in gnd_t_names
            if tn in gnd_res.sink_voltages_v
        ]
        gnd_bounce_mv_c = (
            float(np.mean(gnd_vs)) * 1.0e3 if gnd_vs else gnd_res.sink_avg_ir_drop_v * 1.0e3
        )
        loop_drop_c = pwr_drop_mv + gnd_bounce_mv_c
        v_eff = v_nom - sgn * loop_drop_c * 1.0e-3
        component_drops.append(
            ComponentLoopDrop(
                refdes=ref,
                current_a=i_ref,
                power_voltage_v=pwr_v,
                power_drop_mv=pwr_drop_mv,
                gnd_bounce_mv=gnd_bounce_mv_c,
                loop_drop_mv=loop_drop_c,
                effective_supply_v=v_eff,
                gnd_return_matched=comp_gnd_matched.get(ref, True),
            )
        )

    component_drops.sort(key=lambda c: (-c.loop_drop_mv, c.refdes))

    power_drop_mv = power_res.max_ir_drop_v * 1.0e3
    gnd_bounce_mv = gnd_res.max_ir_drop_v * 1.0e3
    sink_avg_loop_drop_mv = (power_res.sink_avg_ir_drop_v + gnd_res.sink_avg_ir_drop_v) * 1.0e3

    if component_drops:
        worst_comp = component_drops[0]
        loop_drop_mv = worst_comp.loop_drop_mv
        worst_v_eff = worst_comp.effective_supply_v
        worst_ref: str | None = worst_comp.refdes
    else:
        loop_drop_mv = power_drop_mv + gnd_bounce_mv
        worst_v_eff = v_nom - sgn * loop_drop_mv * 1.0e-3
        worst_ref = None

    power_via_check = check_via_currents(power_res.via_currents, ambient_temp_c=ambient_temp_c)
    gnd_via_check = check_via_currents(gnd_res.via_currents, ambient_temp_c=ambient_temp_c)

    return LoopIr25DResult(
        power_net=net,
        gnd_net=resolved_gnd_net,
        nominal_voltage_v=v_nom,
        total_current_a=power_res.total_current_a,
        power_result=power_res,
        gnd_result=gnd_res,
        gnd_bounce_map_v=gnd_bounce_map_v,
        power_drop_mv=power_drop_mv,
        gnd_bounce_mv=gnd_bounce_mv,
        loop_drop_mv=loop_drop_mv,
        sink_avg_loop_drop_mv=sink_avg_loop_drop_mv,
        worst_effective_supply_v=worst_v_eff,
        worst_component_refdes=worst_ref,
        loop_effective_resistance_ohm=(
            power_res.effective_resistance_ohm + gnd_res.effective_resistance_ohm
        ),
        total_loop_joule_power_w=power_res.joule_power_w + gnd_res.joule_power_w,
        component_drops=component_drops,
        power_via_check=power_via_check,
        gnd_via_check=gnd_via_check,
        gnd_hotspots=gnd_res.hotspots,
        notes=tuple(notes),
        thermal_feedback=_ground_result is not None,
    )

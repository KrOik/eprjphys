"""Multi-rail PDN solver: per-rail PWR + GND return loop IR-drop with shared thermal grid."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from eprjphys.core.intent import DevicePowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.dc_ir_25d import (
    DcIr25DResult,
    _board_layer_z_positions_mm,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    _rasterize_board_copper_fill,
    solve_thermal_25d,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents

_DEFAULT_DEVICE_FOOTPRINT_MM: float = 2.0


@dataclass(frozen=True, slots=True)
class RailSolveSpec:
    """One power rail to solve: supply voltage, total load current, and source/load refdes."""

    net: str
    voltage_v: float
    current_a: float
    source_refs: tuple[str, ...] = ()
    sink_refs: tuple[str, ...] = ()
    max_ir_drop_mv: float = 50.0


@dataclass(slots=True)
class RailLoopResult:
    """Per-rail PWR + GND return-path loop result.

    `gnd_result` is solved as the sign-mirrored return problem (source-side GND pads held at
    0 V, load-side GND pads carrying the rail current) so that `gnd_result.max_ir_drop_v`
    equals the peak ground rise magnitude (>= 0). Its voltage field is therefore <= 0; the
    physical ground potential is `-gnd_result.voltage_v`.

    `passed` requires `loop_ir_drop_v <= max_ir_drop_mv` AND no overloaded rail vias.
    """

    net: str
    rail_result: DcIr25DResult
    via_report: ViaCheckReport
    gnd_result: DcIr25DResult | None
    loop_ir_drop_v: float
    passed: bool
    gnd_skipped_reason: str | None = None


@dataclass(slots=True)
class MultiRailPdnResult:
    """Aggregate multi-rail PDN solution with an optional unified board temperature field.

    `worst_rail_net` is the rail with the highest loop IR-drop budget utilization
    (`loop_ir_drop_v / max_ir_drop_mv`), which is not necessarily the rail with the largest
    absolute drop (`peak_loop_ir_drop_v`).
    """

    board_name: str
    rail_results: list[RailLoopResult]
    ground_net: str | None
    thermal_result: Thermal25DResult | None
    total_joule_power_w: float
    total_device_power_w: float
    peak_loop_ir_drop_v: float
    worst_rail_net: str | None
    peak_temp_c: float | None
    peak_temp_rise_c: float | None


def _copper_layer_names(board: BoardGeometry) -> list[str]:
    return [layer.name for layer in board.copper_layers()]


def device_intents_to_heat_sources(
    board: BoardGeometry,
    devices: Sequence[DevicePowerIntent],
    *,
    default_footprint_mm: float = _DEFAULT_DEVICE_FOOTPRINT_MM,
    strict: bool = False,
) -> list[HeatSourceSpec]:
    """Map `dissipation_w > 0` device intents to rectangular heat sources on the board.

    The heat region is the bounding box of the device's pads (on the copper layer carrying most
    of its pads); without pads, a `default_footprint_mm` square at the component origin is used.
    Devices that cannot be located are skipped, or raise `ValueError` when `strict=True`.
    """
    if default_footprint_mm <= 0.0:
        raise ValueError("default_footprint_mm must be positive.")
    copper_names = _copper_layer_names(board)
    if not copper_names:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    copper_set = set(copper_names)

    sources: list[HeatSourceSpec] = []
    for dev in devices:
        power = dev.dissipation_w
        if power is None or not math.isfinite(power) or power <= 0.0:
            continue
        pads = [p for p in board.pads if p.refdes == dev.refdes]
        comp = next((c for c in board.components if c.refdes == dev.refdes), None)

        if pads:
            min_x = min(p.x_mm - 0.5 * max(p.width_mm, 0.0) for p in pads)
            max_x = max(p.x_mm + 0.5 * max(p.width_mm, 0.0) for p in pads)
            min_y = min(p.y_mm - 0.5 * max(p.height_mm, 0.0) for p in pads)
            max_y = max(p.y_mm + 0.5 * max(p.height_mm, 0.0) for p in pads)
            region = (
                0.5 * (min_x + max_x),
                0.5 * (min_y + max_y),
                max_x - min_x,
                max_y - min_y,
            )
            layer_counts = Counter(p.layer for p in pads if p.layer in copper_set)
            if layer_counts:
                # Deterministic: most pads first, then stackup order.
                layer = min(
                    layer_counts,
                    key=lambda name: (-layer_counts[name], copper_names.index(name)),
                )
            elif comp is not None and comp.layer in copper_set:
                layer = comp.layer
            else:
                layer = copper_names[0]
        elif comp is not None:
            region = (comp.x_mm, comp.y_mm, default_footprint_mm, default_footprint_mm)
            layer = comp.layer if comp.layer in copper_set else copper_names[0]
        else:
            if strict:
                raise ValueError(f"Device {dev.refdes!r} has no pads or component on the board.")
            continue

        sources.append(
            HeatSourceSpec(
                name=dev.refdes,
                layer=layer,
                region=region,
                power_w=float(power),
            )
        )
    return sources


def _board_extent_mm(board: BoardGeometry) -> tuple[float, float, float, float]:
    """Bounding box (mm) of outline and all copper features including widths and pad sizes."""
    xs: list[float] = []
    ys: list[float] = []
    if board.outline and board.outline.exterior_mm:
        for x, y in board.outline.exterior_mm:
            xs.append(x)
            ys.append(y)
    for poly in board.polygons:
        for x, y in poly.exterior_mm:
            xs.append(x)
            ys.append(y)
    for tr in board.traces:
        hw = 0.5 * max(tr.width_mm, 0.0)
        for x, y in (tr.start_mm, tr.end_mm):
            xs.extend((x - hw, x + hw))
            ys.extend((y - hw, y + hw))
    for pad in board.pads:
        hw = 0.5 * max(pad.width_mm, 0.0)
        hh = 0.5 * max(pad.height_mm, 0.0)
        xs.extend((pad.x_mm - hw, pad.x_mm + hw))
        ys.extend((pad.y_mm - hh, pad.y_mm + hh))
    for via in board.vias:
        r = 0.5 * max(via.pad_mm, via.drill_mm, 0.0)
        xs.extend((via.x_mm - r, via.x_mm + r))
        ys.extend((via.y_mm - r, via.y_mm + r))
    if not xs:
        raise ValueError("BoardGeometry has no outline or copper geometry to grid.")
    return (min(xs), min(ys), max(xs), max(ys))


def _common_grid(
    board: BoardGeometry, dx_mm: float
) -> tuple[tuple[float, float, float, float], np.ndarray, np.ndarray]:
    """Shared grid bounds and cell centers, matching `solve_dc_ir_25d` gridding exactly."""
    x0, y0, x1, y1 = _board_extent_mm(board)
    bounds = (x0 - dx_mm, y0 - dx_mm, x1 + dx_mm, y1 + dx_mm)
    nx = max(1, int(math.ceil((bounds[2] - bounds[0]) / dx_mm - 1.0e-9)))
    ny = max(1, int(math.ceil((bounds[3] - bounds[1]) / dx_mm - 1.0e-9)))
    xs = bounds[0] + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    ys = bounds[1] + (np.arange(ny, dtype=np.float64) + 0.5) * dx_mm
    return bounds, xs, ys


def _gnd_skip_reason(board: BoardGeometry, ground_net: str, rail: RailSolveSpec) -> str | None:
    """Return why the GND return solve cannot run for this rail, or None if it can."""
    has_copper = (
        any(p.net == ground_net for p in board.polygons)
        or any(t.net == ground_net for t in board.traces)
        or any(p.net == ground_net for p in board.pads)
    )
    if not has_copper:
        return f"No copper found on ground net {ground_net!r}."
    if not rail.source_refs or not rail.sink_refs:
        return f"Rail {rail.net!r} has no source_refs/sink_refs to anchor the GND return path."
    gnd_pads = [p for p in board.pads if p.net == ground_net]
    src_set = set(rail.source_refs)
    snk_set = set(rail.sink_refs)
    if not any(p.refdes in src_set for p in gnd_pads):
        return (
            f"No {ground_net!r} pads on source refs {sorted(src_set)} for rail {rail.net!r}."
        )
    if not any(p.refdes in snk_set for p in gnd_pads):
        return f"No {ground_net!r} pads on sink refs {sorted(snk_set)} for rail {rail.net!r}."
    return None


def solve_multirail_pdn(
    board: BoardGeometry,
    rails: Sequence[RailSolveSpec],
    *,
    ground_net: str | None = "GND",
    include_gnd: bool = True,
    coupled_thermal: bool = True,
    device_heat_sources: Sequence[HeatSourceSpec] = (),
    dx_mm: float = 0.5,
    ambient_temp_c: float = 25.0,
    thermal_props: ThermalMaterialProps | None = None,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
) -> MultiRailPdnResult:
    """Solve every rail's PWR IR-drop, its GND return drop, and a unified board thermal field.

    All rails (and GND solves) share one grid covering the whole board so their Joule power
    maps can be summed. The thermal coupling is one-way: Joule heat from every solved rail and
    GND return plus `device_heat_sources` feed a single `solve_thermal_25d` run; copper
    resistivity is evaluated at `ambient_temp_c`.
    """
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive.")
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    for rail in rails:
        if rail.current_a < 0.0 or not math.isfinite(rail.current_a):
            raise ValueError(f"Rail {rail.net!r} current_a must be finite and non-negative.")
        if rail.max_ir_drop_mv <= 0.0:
            raise ValueError(f"Rail {rail.net!r} max_ir_drop_mv must be positive.")

    bounds, x_coords, y_coords = _common_grid(board, dx_mm)
    layer_names = tuple(layer.name for layer in copper_layers)
    grid_shape = (len(layer_names), len(y_coords), len(x_coords))
    joule_total = np.zeros(grid_shape, dtype=np.float64)
    copper_union = np.zeros(grid_shape, dtype=bool)

    def _solve_net(net: str, rail: RailSolveSpec, v_source: float) -> DcIr25DResult:
        res = solve_dc_ir_from_board(
            board=board,
            net=net,
            source_refs=rail.source_refs,
            sink_refs=rail.sink_refs,
            v_source=v_source,
            total_current_a=rail.current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            bounds_mm=bounds,
            temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            solver=solver,
        )
        if res.voltage_v.shape != grid_shape:
            raise RuntimeError(
                f"Net {net!r} solved on grid {res.voltage_v.shape}, expected {grid_shape}."
            )
        return res

    rail_results: list[RailLoopResult] = []
    total_joule_w = 0.0

    for rail in rails:
        try:
            rail_res = _solve_net(rail.net, rail, rail.voltage_v)
        except ValueError as exc:
            raise ValueError(f"Rail {rail.net!r}: {exc}") from exc
        via_report = check_via_currents(
            rail_res.via_currents, ambient_temp_c=ambient_temp_c, top_n=top_n
        )
        joule_total += rail_res.joule_power_map_w
        copper_union |= rail_res.copper_mask
        total_joule_w += rail_res.joule_power_w

        gnd_res: DcIr25DResult | None = None
        skip_reason: str | None
        if not include_gnd:
            skip_reason = "GND return solve disabled (include_gnd=False)."
        elif not ground_net:
            skip_reason = "No ground_net specified."
        else:
            skip_reason = _gnd_skip_reason(board, ground_net, rail)
            if skip_reason is None:
                try:
                    # Sign-mirrored return solve: source-side GND = 0 V reference, load-side
                    # GND pads carry the rail current, so max_ir_drop_v is the ground rise.
                    gnd_res = _solve_net(ground_net, rail, 0.0)
                except ValueError as exc:
                    skip_reason = f"GND return solve failed: {exc}"
                    gnd_res = None
        if gnd_res is not None:
            joule_total += gnd_res.joule_power_map_w
            copper_union |= gnd_res.copper_mask
            total_joule_w += gnd_res.joule_power_w

        loop_drop_v = rail_res.max_ir_drop_v + (gnd_res.max_ir_drop_v if gnd_res else 0.0)
        passed = loop_drop_v * 1.0e3 <= rail.max_ir_drop_mv and via_report.passed
        rail_results.append(
            RailLoopResult(
                net=rail.net,
                rail_result=rail_res,
                via_report=via_report,
                gnd_result=gnd_res,
                loop_ir_drop_v=float(loop_drop_v),
                passed=bool(passed),
                gnd_skipped_reason=skip_reason,
            )
        )

    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in device_heat_sources))

    thermal_res: Thermal25DResult | None = None
    if coupled_thermal:
        fill = _rasterize_board_copper_fill(
            board, layer_names, x_coords, y_coords, dx_mm, dx_mm
        )
        fill = np.maximum(fill, copper_union.astype(np.float64))
        z_map = _board_layer_z_positions_mm(board)
        th_layers = [
            ThermalLayerSpec(
                name=layer.name,
                copper_thickness_m=layer.thickness_m,
                copper_fill=fill[i],
                z_mm=z_map.get(layer.name),
            )
            for i, layer in enumerate(copper_layers)
        ]
        thermal_vias: list[ThermalViaSpec] = [
            ThermalViaSpec(
                x_mm=v.x_mm,
                y_mm=v.y_mm,
                drill_mm=v.drill_mm,
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                plating_m=v.plating_m,
            )
            for v in board.vias
            if v.drill_mm > 0.0
        ]
        thermal_res = solve_thermal_25d(
            layers=th_layers,
            x_coords_mm=x_coords,
            y_coords_mm=y_coords,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            joule_power_map_w=joule_total,
            heat_sources=device_heat_sources,
            thermal_vias=thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=thermal_props,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            solver=solver,
        )

    peak_loop = max((r.loop_ir_drop_v for r in rail_results), default=0.0)
    worst_net: str | None = None
    if rail_results:
        worst = max(
            zip(rail_results, rails, strict=True),
            key=lambda pair: pair[0].loop_ir_drop_v * 1.0e3 / pair[1].max_ir_drop_mv,
        )
        worst_net = worst[0].net

    return MultiRailPdnResult(
        board_name=board.name,
        rail_results=rail_results,
        ground_net=ground_net,
        thermal_result=thermal_res,
        total_joule_power_w=float(total_joule_w),
        total_device_power_w=device_power_w,
        peak_loop_ir_drop_v=float(peak_loop),
        worst_rail_net=worst_net,
        peak_temp_c=thermal_res.peak_temp_c if thermal_res is not None else None,
        peak_temp_rise_c=thermal_res.peak_temp_rise_c if thermal_res is not None else None,
    )

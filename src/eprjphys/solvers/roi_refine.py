"""Coarse-to-fine hotspot ROI refinement for 2.5D DC IR-Drop (sub-modeling with Dirichlet cuts)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from shapely.geometry import LineString, Point, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_ir_25d import (
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    _board_layer_z_positions_mm,
    _extract_polygonal,
    _rasterize_geometry,
    _rasterize_part_boxes,
    _rasterize_trace_supercover,
    _terminal_to_mask,
    _to_polygon_geom,
    _trace_to_polygon,
    solve_dc_ir_25d,
)


@dataclass(slots=True)
class RoiRefinementResult:
    """Fine-grid ROI re-solve of a coarse DC IR hotspot.

    Drops are referenced to the coarse solution's source voltage
    (`coarse_result.reference_voltage_v`) so coarse and fine values are directly comparable;
    `coarse_peak_j_a_per_mm2` / `coarse_max_drop_v` are evaluated over coarse cells inside
    the ROI window only.
    """

    net: str
    center_mm: tuple[float, float]
    window_bounds_mm: tuple[float, float, float, float]
    coarse_dx_mm: float
    fine_dx_mm: float
    coarse_peak_j_a_per_mm2: float
    fine_peak_j_a_per_mm2: float
    coarse_max_drop_v: float
    fine_max_drop_v: float
    fine_result: DcIr25DResult
    boundary_terminal_count: int
    port_count: int = 0
    flux_corrected: bool = False
    coarse_port_currents_a: tuple[float, ...] = ()
    fine_port_currents_a: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class _RoiPort:
    """Contiguous run of Dirichlet cut cells on one ROI side and copper layer."""

    side: str
    layer_idx: int
    cells: tuple[tuple[int, int], ...]
    voltages: tuple[float, ...]
    span: tuple[float, float]


def _fine_port_currents(
    fine: DcIr25DResult, ports: Sequence[_RoiPort], sigma: float
) -> np.ndarray:
    """Current (A) injected into the ROI interior through each Dirichlet port."""
    volt = fine.voltage_v
    active = fine.active_mask
    _, ny, nx = volt.shape
    port_cells = {(p.layer_idx, r, c) for p in ports for r, c in p.cells}
    out = np.zeros(len(ports), dtype=np.float64)
    for p_i, port in enumerate(ports):
        l_i = port.layer_idx
        g = sigma * fine.layer_thicknesses_m[l_i]  # square cells: dy/dx == 1
        total = 0.0
        for r, c in port.cells:
            if not active[l_i, r, c]:
                continue
            v0 = float(volt[l_i, r, c])
            for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                rr, cc = r + dr, c + dc
                if not (0 <= rr < ny and 0 <= cc < nx):
                    continue
                if not active[l_i, rr, cc] or (l_i, rr, cc) in port_cells:
                    continue
                total += g * (v0 - float(volt[l_i, rr, cc]))
        out[p_i] = total
    return out


def _coarse_port_currents(
    coarse: DcIr25DResult,
    ports: Sequence[_RoiPort],
    window_bounds: tuple[float, float, float, float],
    sigma: float,
) -> np.ndarray:
    """Coarse-grid current crossing each port's cut line, flowing into the ROI.

    Every coarse in-plane edge straddling a cut line is attributed to at most one port (the
    nearest one on that layer/side within one coarse cell), so coarse rasterization bloat or
    shrink of a copper run does not change the conserved current assigned to its port.
    """
    out = np.zeros(len(ports), dtype=np.float64)
    if not ports:
        return out
    xs, ys = coarse.x_coords_mm, coarse.y_coords_mm
    dx, dy = coarse.dx_mm, coarse.dy_mm
    volt, active = coarse.voltage_v, coarse.active_mask
    wx0, wy0, wx1, wy1 = window_bounds
    x_edge0 = float(xs[0]) - 0.5 * dx
    y_edge0 = float(ys[0]) - 0.5 * dy

    def _edge_pair(coord: float, origin: float, step: float, n: int) -> tuple[int, int] | None:
        k = int(round((coord - origin) / step))
        lo, hi = k - 1, k
        if lo < 0 or hi >= n:
            return None
        return lo, hi

    for side in ("left", "right", "bottom", "top"):
        side_ports = [(i, p) for i, p in enumerate(ports) if p.side == side]
        if not side_ports:
            continue
        vertical_cut = side in ("left", "right")
        if vertical_cut:
            pair = _edge_pair(wx0 if side == "left" else wx1, x_edge0, dx, len(xs))
            along, step_along, ratio = ys, dy, dy / dx
        else:
            pair = _edge_pair(wy0 if side == "bottom" else wy1, y_edge0, dy, len(ys))
            along, step_along, ratio = xs, dx, dx / dy
        if pair is None:
            continue
        a, b = pair  # a on the low side of the cut line, b on the high side
        sign = 1.0 if side in ("left", "bottom") else -1.0
        for l_i in sorted({p.layer_idx for _, p in side_ports}):
            g = sigma * coarse.layer_thicknesses_m[l_i] * ratio
            scale = coarse.conductance_scale
            layer_ports = [(i, p) for i, p in side_ports if p.layer_idx == l_i]
            for k, s in enumerate(along):
                s_val = float(s)
                best: tuple[float, int] | None = None
                for i, p in layer_ports:
                    dist = max(p.span[0] - s_val, s_val - p.span[1], 0.0)
                    if dist <= step_along + 1.0e-9 and (best is None or dist < best[0]):
                        best = (dist, i)
                if best is None:
                    continue
                if vertical_cut:
                    ia, ib = (l_i, k, a), (l_i, k, b)
                else:
                    ia, ib = (l_i, a, k), (l_i, b, k)
                if not (active[ia] and active[ib]):
                    continue
                g_edge = g
                if scale is not None:
                    fa, fb = float(scale[ia]), float(scale[ib])
                    g_edge = g * (2.0 * fa * fb / (fa + fb))
                out[best[1]] += sign * g_edge * (float(volt[ia]) - float(volt[ib]))
    return out


def _grid_coords(lo: float, hi: float, step: float) -> np.ndarray:
    """Cell centers exactly as `solve_dc_ir_25d` lays them out for explicit bounds."""
    span = max(hi - lo, step)
    n = max(1, int(math.ceil(span / step - 1.0e-9)))
    return lo + (np.arange(n, dtype=np.float64) + 0.5) * step


def _interp_coarse_voltage(
    coarse: DcIr25DResult, l_idx: int, x_mm: float, y_mm: float
) -> float | None:
    """Bilinear interpolation of the coarse voltage over active cells (NaNs renormalized out)."""
    xs = coarse.x_coords_mm
    ys = coarse.y_coords_mm
    v_layer = coarse.voltage_v[l_idx]
    fx = (x_mm - float(xs[0])) / coarse.dx_mm
    fy = (y_mm - float(ys[0])) / coarse.dy_mm
    c0 = int(math.floor(fx))
    r0 = int(math.floor(fy))
    tx = fx - c0
    ty = fy - r0
    num = 0.0
    den = 0.0
    for dr, wy in ((0, 1.0 - ty), (1, ty)):
        for dc, wx in ((0, 1.0 - tx), (1, tx)):
            r = r0 + dr
            c = c0 + dc
            if 0 <= r < len(ys) and 0 <= c < len(xs):
                v = float(v_layer[r, c])
                w = wx * wy
                if math.isfinite(v) and w > 0.0:
                    num += w * v
                    den += w
    if den > 1.0e-12:
        return num / den

    # Fall back to the nearest active coarse cell within ~1.5 coarse cells.
    c_n = int(np.clip(round(fx), 0, len(xs) - 1))
    r_n = int(np.clip(round(fy), 0, len(ys) - 1))
    best: tuple[float, float] | None = None
    for r in range(max(0, r_n - 1), min(len(ys), r_n + 2)):
        for c in range(max(0, c_n - 1), min(len(xs), c_n + 2)):
            v = float(v_layer[r, c])
            if math.isfinite(v):
                d2 = (float(xs[c]) - x_mm) ** 2 + (float(ys[r]) - y_mm) ** 2
                if best is None or d2 < best[0]:
                    best = (d2, v)
    return best[1] if best is not None else None


def _build_roi_layers(
    board: BoardGeometry,
    net: str,
    window: BaseGeometry,
    *,
    antipad_clearance_mm: float,
) -> tuple[list[LayerCopperSpec], list[Any]]:
    """Clip/filter `net` copper on every copper layer to the ROI window."""
    copper_layers = board.copper_layers()
    z_map = _board_layer_z_positions_mm(board)
    layer_idx = {layer.name: i for i, layer in enumerate(copper_layers)}

    def _span(via: Any) -> tuple[int, int] | None:
        if via.start_layer not in layer_idx or via.end_layer not in layer_idx:
            return None
        a, b = layer_idx[via.start_layer], layer_idx[via.end_layer]
        return (min(a, b), max(a, b))

    # Only vias centered inside the window: a via straddling the cut would otherwise snap to a
    # clamped edge cell and short layers that the coarse field already accounts for.
    net_vias = [v for v in board.vias if v.net == net and window.contains(Point(v.x_mm, v.y_mm))]
    foreign_vias = [v for v in board.vias if v.net != net]

    specs: list[LayerCopperSpec] = []
    for l_i, layer in enumerate(copper_layers):
        polys: list[Any] = []
        pour_geoms = [_to_polygon_geom(p) for p in board.polygons_on_layer(layer.name, net=net)]
        clipped = [
            _extract_polygonal(g.intersection(window))
            for g in pour_geoms
            if not g.is_empty and g.intersects(window)
        ]
        clipped = [g for g in clipped if not g.is_empty]
        if clipped:
            merged = _extract_polygonal(unary_union(clipped))
            voids = []
            for fvia in foreign_vias:
                span = _span(fvia)
                if span is None or not (span[0] <= l_i <= span[1]):
                    continue
                r_ap = max(0.5 * fvia.pad_mm, 0.5 * fvia.drill_mm) + antipad_clearance_mm
                void = Point(fvia.x_mm, fvia.y_mm).buffer(r_ap, 12)
                if void.intersects(merged):
                    voids.append(void)
            if voids:
                merged = _extract_polygonal(merged.difference(unary_union(voids)))
            if not merged.is_empty:
                polys.append(merged)

        traces = [
            t
            for t in board.traces
            if t.net == net
            and t.layer == layer.name
            and window.intersects(
                LineString([t.start_mm, t.end_mm]).buffer(0.5 * max(t.width_mm, 0.0))
                if t.start_mm != t.end_mm
                else Point(t.start_mm).buffer(0.5 * max(t.width_mm, 0.0))
            )
        ]
        for pad in board.pads:
            if pad.net != net or pad.layer != layer.name:
                continue
            if pad.copper_polygons:
                polys.extend(
                    p for p in pad.copper_polygons if _to_polygon_geom(p).intersects(window)
                )
                continue
            pad_box = box(
                pad.x_mm - 0.5 * pad.width_mm,
                pad.y_mm - 0.5 * pad.height_mm,
                pad.x_mm + 0.5 * pad.width_mm,
                pad.y_mm + 0.5 * pad.height_mm,
            )
            if pad_box.intersects(window):
                polys.append((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
        for via in net_vias:
            span = _span(via)
            if span is not None and l_i in span and via.pad_mm > 0.0:
                polys.append((via.x_mm, via.y_mm, 0.5 * via.pad_mm))

        specs.append(
            LayerCopperSpec(
                name=layer.name,
                thickness_m=layer.thickness_m,
                polygons=polys,
                traces=traces,
                z_mm=z_map.get(layer.name),
            )
        )
    return specs, net_vias


def refine_dc_ir_hotspot_roi(
    board: BoardGeometry,
    net: str,
    coarse_result: DcIr25DResult,
    *,
    center_mm: tuple[float, float] | None = None,
    window_half_mm: float = 5.0,
    fine_dx_mm: float = 0.1,
    temperature_c: float = 25.0,
    top_n: int = 10,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    total_current_a: float | None = None,
    v_source: float | None = None,
    antipad_clearance_mm: float = 0.1,
    match_coarse_port_currents: bool = True,
    max_flux_ports: int = 16,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
) -> RoiRefinementResult:
    """Re-solve a coarse DC IR hotspot on a fine grid inside a square ROI window.

    Window sides that cut through the coarse domain become Dirichlet boundaries whose values
    are bilinearly interpolated from the coarse voltage field; sides clamped to the coarse
    grid extent stay insulating (Neumann). Contiguous cut cells form "ports". Because a
    coarse grid typically bloats or shrinks narrow copper, the interpolated coarse gradient
    alone carries the wrong current through the finer copper; with
    `match_coarse_port_currents=True` (default) a per-port voltage offset is solved (the fine
    system is linear in boundary voltages) so each port carries the conserved coarse current.
    `temperature_c` should match the coarse solve's temperature for that current match.

    Pass the coarse problem's `source_refs` / `sink_refs` / `total_current_a` (as given to
    `solve_dc_ir_from_board`) so source and load pads inside the window are reproduced;
    otherwise the ROI is a pass-through region driven solely by its cut boundaries.
    """
    if window_half_mm <= 0.0:
        raise ValueError("window_half_mm must be positive.")
    if fine_dx_mm <= 0.0:
        raise ValueError("fine_dx_mm must be positive.")
    if list(coarse_result.layer_names) != [layer.name for layer in board.copper_layers()]:
        raise ValueError("coarse_result layers do not match the board copper stackup.")

    if center_mm is None:
        if not coarse_result.hotspots:
            raise ValueError("coarse_result has no hotspots; pass center_mm explicitly.")
        top = coarse_result.hotspots[0]
        center_mm = (float(top.x_mm), float(top.y_mm))
    cx, cy = float(center_mm[0]), float(center_mm[1])

    # Clamp the window to the coarse grid extent (where coarse voltages exist).
    gx0 = float(coarse_result.x_coords_mm[0] - 0.5 * coarse_result.dx_mm)
    gx1 = float(coarse_result.x_coords_mm[-1] + 0.5 * coarse_result.dx_mm)
    gy0 = float(coarse_result.y_coords_mm[0] - 0.5 * coarse_result.dy_mm)
    gy1 = float(coarse_result.y_coords_mm[-1] + 0.5 * coarse_result.dy_mm)
    wx0 = max(cx - window_half_mm, gx0)
    wx1 = min(cx + window_half_mm, gx1)
    wy0 = max(cy - window_half_mm, gy0)
    wy1 = min(cy + window_half_mm, gy1)
    if wx1 - wx0 < fine_dx_mm or wy1 - wy0 < fine_dx_mm:
        raise ValueError("ROI window does not overlap the coarse solution domain.")
    window_bounds = (wx0, wy0, wx1, wy1)
    cut_left = wx0 > gx0 + 1.0e-9
    cut_right = wx1 < gx1 - 1.0e-9
    cut_bottom = wy0 > gy0 + 1.0e-9
    cut_top = wy1 < gy1 - 1.0e-9

    window = box(wx0, wy0, wx1, wy1)
    layer_specs, net_vias = _build_roi_layers(
        board, net, window, antipad_clearance_mm=antipad_clearance_mm
    )
    layer_names = tuple(spec.name for spec in layer_specs)

    xs = _grid_coords(wx0, wx1, fine_dx_mm)
    ys = _grid_coords(wy0, wy1, fine_dx_mm)
    ny, nx = len(ys), len(xs)

    # Rasterize ROI copper once with the 2.5D solver's own primitives; the masks are handed to
    # `solve_dc_ir_25d` directly so terminal placement and the solve share an identical grid.
    copper =np.zeros((len(layer_specs), ny, nx), dtype=bool)
    for l_i, spec in enumerate(layer_specs):
        parts = [g for g in (_to_polygon_geom(p) for p in spec.polygons) if not g.is_empty]
        parts += [g for g in (_trace_to_polygon(t) for t in spec.traces) if not g.is_empty]
        if parts:
            merged = _extract_polygonal(unary_union(parts))
            if not merged.is_empty:
                copper[l_i] = _rasterize_geometry(merged, xs, ys, fine_dx_mm, fine_dx_mm)
        for p in spec.polygons:
            g = _to_polygon_geom(p)
            if g.is_empty:
                continue
            b = g.bounds
            if (b[2] - b[0]) < 2.0 * fine_dx_mm or (b[3] - b[1]) < 2.0 * fine_dx_mm:
                _rasterize_part_boxes(g, copper[l_i], xs, ys, fine_dx_mm, fine_dx_mm)
        for t in spec.traces:
            _rasterize_trace_supercover(t, copper[l_i], xs, ys, fine_dx_mm, fine_dx_mm)
    if not np.any(copper):
        raise ValueError(f"No copper on net {net!r} inside the ROI window.")

    # Interior source / sink pads from the coarse problem definition.
    v_src = float(v_source) if v_source is not None else float(coarse_result.reference_voltage_v)
    src_terms: list[TerminalSpec] = []
    src_mask = np.zeros_like(copper)
    src_set = set(source_refs)
    for pad in board.pads:
        if pad.net == net and pad.refdes in src_set and window.contains(Point(pad.x_mm, pad.y_mm)):
            region = (pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm)
            l_i = layer_names.index(pad.layer) if pad.layer in layer_names else -1
            if l_i < 0:
                continue
            m = _terminal_to_mask(region, xs, ys, fine_dx_mm, fine_dx_mm) & copper[l_i]
            if np.any(m):
                src_mask[l_i] |= m
                src_terms.append(
                    TerminalSpec(
                        name=f"{pad.refdes}.{pad.pin}", layer=pad.layer, region=m, voltage_v=v_src
                    )
                )

    sink_terms: list[TerminalSpec] = []
    sink_mask = np.zeros_like(copper)
    if sink_refs:
        if total_current_a is None:
            raise ValueError("total_current_a must be provided when using sink_refs.")
        snk_set = set(sink_refs)
        all_sink_pads = [p for p in board.pads if p.net == net and p.refdes in snk_set]
        per_pad = float(total_current_a) / float(max(len(all_sink_pads), 1))
        for pad in all_sink_pads:
            if pad.layer not in layer_names or not window.contains(Point(pad.x_mm, pad.y_mm)):
                continue
            l_i = layer_names.index(pad.layer)
            region = (pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm)
            m = _terminal_to_mask(region, xs, ys, fine_dx_mm, fine_dx_mm) & copper[l_i]
            m &= ~src_mask[l_i]
            if np.any(m):
                sink_mask[l_i] |= m
                sink_terms.append(
                    TerminalSpec(
                        name=f"{pad.refdes}.{pad.pin}", layer=pad.layer, region=m, current_a=per_pad
                    )
                )

    # Dirichlet cut boundary: active copper cells on cut sides of the ROI perimeter, grouped
    # into contiguous "ports" (one per copper run crossing a cut side on a layer).
    side_cells: dict[str, list[tuple[int, int]]] = {
        "left": [(r, 0) for r in range(ny)] if cut_left else [],
        "right": [(r, nx - 1) for r in range(ny)] if cut_right else [],
        "bottom": [(0, c) for c in range(nx)] if cut_bottom else [],
        "top": [(ny - 1, c) for c in range(nx)] if cut_top else [],
    }
    ports: list[_RoiPort] = []
    taken = np.zeros_like(copper)
    for l_i in range(len(layer_names)):
        for side, cells in side_cells.items():
            run: list[tuple[int, int, float]] = []
            for r, c in [*cells, (-1, -1)]:
                ok = (
                    r >= 0
                    and copper[l_i, r, c]
                    and not taken[l_i, r, c]
                    and not src_mask[l_i, r, c]
                    and not sink_mask[l_i, r, c]
                )
                v = (
                    _interp_coarse_voltage(coarse_result, l_i, float(xs[c]), float(ys[r]))
                    if ok
                    else None
                )
                if v is not None:
                    run.append((r, c, v))
                    taken[l_i, r, c] = True
                    continue
                if run:
                    s_vals = [
                        float(ys[rr]) if side in ("left", "right") else float(xs[cc])
                        for rr, cc, _ in run
                    ]
                    ports.append(
                        _RoiPort(
                            side=side,
                            layer_idx=l_i,
                            cells=tuple((rr, cc) for rr, cc, _ in run),
                            voltages=tuple(vv for _, _, vv in run),
                            span=(min(s_vals), max(s_vals)),
                        )
                    )
                    run = []

    boundary_count = sum(len(p.cells) for p in ports)
    if not src_terms and not ports:
        raise ValueError(
            "ROI has no Dirichlet boundary: no copper crosses a cut side and no source pad "
            "lies inside the window."
        )

    if not sink_terms:
        # The 2.5D solver needs >= 1 sink; add a zero-current probe next to a Dirichlet cell
        # (guaranteed connected) so the ROI is solved as a pure pass-through region.
        dir_mask = src_mask.copy()
        for port in ports:
            for r, c in port.cells:
                dir_mask[port.layer_idx, r, c] = True
        probe: tuple[int, int, int] | None = None
        for l_i, r, c in np.argwhere(dir_mask):
            for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                rr, cc = r + dr, c + dc
                if 0 <= rr < ny and 0 <= cc < nx and copper[l_i, rr, cc] and not dir_mask[
                    l_i, rr, cc
                ]:
                    probe = (int(l_i), int(rr), int(cc))
                    break
            if probe is not None:
                break
        if probe is None:
            raise ValueError("ROI copper consists only of boundary cells; nothing to refine.")
        m = np.zeros((ny, nx), dtype=bool)
        m[probe[1], probe[2]] = True
        sink_terms.append(
            TerminalSpec(name="ROI.probe", layer=layer_names[probe[0]], region=m, current_a=0.0)
        )

    # Hand the solver the exact masks we placed terminals on so grids match bit-for-bit.
    mask_specs = [
        LayerCopperSpec(
            name=spec.name,
            thickness_m=spec.thickness_m,
            z_mm=spec.z_mm,
            copper_mask=copper[l_i],
        )
        for l_i, spec in enumerate(layer_specs)
    ]

    def _fine_solve(offsets_v: np.ndarray) -> DcIr25DResult:
        boundary_terms: list[TerminalSpec] = []
        for p_i, port in enumerate(ports):
            lname = layer_names[port.layer_idx]
            for (r, c), v in zip(port.cells, port.voltages, strict=True):
                m = np.zeros((ny, nx), dtype=bool)
                m[r, c] = True
                boundary_terms.append(
                    TerminalSpec(
                        name=f"ROI.{lname}.{r}.{c}",
                        layer=lname,
                        region=m,
                        voltage_v=float(v + offsets_v[p_i]),
                    )
                )
        return solve_dc_ir_25d(
            layers=mask_specs,
            sources=src_terms + boundary_terms,
            sinks=sink_terms,
            vias=net_vias,
            dx_mm=fine_dx_mm,
            dy_mm=fine_dx_mm,
            bounds_mm=(wx0, wy0, wx1, wy1),
            temp_c=temperature_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            solver=solver,
            ignore_disconnected_sinks=True,
        )

    n_ports = len(ports)
    zero = np.zeros(n_ports, dtype=np.float64)
    fine = _fine_solve(zero)
    sigma = 1.0 / copper_resistivity(temperature_c)
    coarse_port_i = _coarse_port_currents(coarse_result, ports, window_bounds, sigma)
    fine_port_i = _fine_port_currents(fine, ports, sigma)
    flux_corrected = False

    if match_coarse_port_currents and 0 < n_ports <= max_flux_ports and (
        n_ports >= 2 or src_terms
    ):
        # Boundary voltages enter the fine system linearly, so port currents obey
        # I(delta) = I0 + R @ delta. Probe R with unit offsets, then solve for the per-port
        # offsets that reproduce the (conservative) coarse port currents.
        probe_v = 1.0e-3
        resp = np.zeros((n_ports, n_ports), dtype=np.float64)
        for p_i in range(n_ports):
            e = zero.copy()
            e[p_i] = probe_v
            resp[:, p_i] = (_fine_port_currents(_fine_solve(e), ports, sigma) - fine_port_i) / (
                probe_v
            )
        free = list(range(n_ports))
        if not src_terms:
            # Without an interior source a uniform shift is a null direction: anchor the port
            # with the largest coarse inflow at its interpolated coarse voltage.
            anchor = int(np.argmax(coarse_port_i))
            free.remove(anchor)
        delta = zero.copy()
        if free:
            sol, *_ = np.linalg.lstsq(
                resp[:, free], coarse_port_i - fine_port_i, rcond=None
            )
            delta[free] = sol
        if np.all(np.isfinite(delta)):
            fine = _fine_solve(delta)
            fine_port_i = _fine_port_currents(fine, ports, sigma)
            flux_corrected = True

    v_ref = float(coarse_result.reference_voltage_v)
    in_x = (coarse_result.x_coords_mm >= wx0) & (coarse_result.x_coords_mm <= wx1)
    in_y = (coarse_result.y_coords_mm >= wy0) & (coarse_result.y_coords_mm <= wy1)
    sub_v = coarse_result.voltage_v[:, in_y][:, :, in_x]
    sub_j = coarse_result.current_density_a_per_mm2[:, in_y][:, :, in_x]
    coarse_drop = float(v_ref - np.nanmin(sub_v)) if np.any(np.isfinite(sub_v)) else 0.0
    coarse_j = float(np.nanmax(sub_j)) if np.any(np.isfinite(sub_j)) else 0.0
    fine_drop = (
        float(v_ref - np.nanmin(fine.voltage_v)) if np.any(np.isfinite(fine.voltage_v)) else 0.0
    )

    return RoiRefinementResult(
        net=net,
        center_mm=(cx, cy),
        window_bounds_mm=window_bounds,
        coarse_dx_mm=float(coarse_result.dx_mm),
        fine_dx_mm=float(fine_dx_mm),
        coarse_peak_j_a_per_mm2=coarse_j,
        fine_peak_j_a_per_mm2=float(fine.peak_current_density_a_per_mm2),
        coarse_max_drop_v=coarse_drop,
        fine_max_drop_v=fine_drop,
        fine_result=fine,
        boundary_terminal_count=boundary_count,
        port_count=n_ports,
        flux_corrected=flux_corrected,
        coarse_port_currents_a=tuple(float(v) for v in coarse_port_i),
        fine_port_currents_a=tuple(float(v) for v in fine_port_i),
    )

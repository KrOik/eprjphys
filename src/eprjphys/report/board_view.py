"""Lightweight 2D vector PCB scene builder for the offline interactive PCB renderer.

Converts ``BoardGeometry`` IR into compact JSON primitives (board outline, copper
pours with holes, traces, pads, vias, component courtyards) so the browser canvas
engine can render realistic PCB layers and highlight modified points, components,
copper traces/pours, and vias without shipping raw EDA binaries to the iframe.
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.core.ir import BoardGeometry

_MAX_POINTS_PER_RING = 8000


def _r3(val: float) -> float:
    return round(float(val), 3) if math.isfinite(val) else 0.0


def _rdp_simplify(
    pts: list[tuple[float, float]],
    eps: float,
) -> list[tuple[float, float]]:
    """Iterative Ramer-Douglas-Peucker simplification preserving sharp copper corners."""
    n = len(pts)
    if n <= 3 or eps <= 0.0:
        return pts
    keep = [False] * n
    keep[0] = True
    keep[-1] = True
    stack: list[tuple[int, int]] = [(0, n - 1)]
    eps_sq = eps * eps
    while stack:
        s, e = stack.pop()
        if e <= s + 1:
            continue
        x1, y1 = pts[s]
        x2, y2 = pts[e]
        dx = x2 - x1
        dy = y2 - y1
        seg_len_sq = dx * dx + dy * dy
        max_d_sq = -1.0
        max_idx = -1
        for i in range(s + 1, e):
            px, py = pts[i]
            if seg_len_sq <= 1e-12:
                d_sq = (px - x1) ** 2 + (py - y1) ** 2
            else:
                t = ((px - x1) * dx + (py - y1) * dy) / seg_len_sq
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                proj_x = x1 + t * dx
                proj_y = y1 + t * dy
                d_sq = (px - proj_x) ** 2 + (py - proj_y) ** 2
            if d_sq > max_d_sq:
                max_d_sq = d_sq
                max_idx = i
        if max_d_sq > eps_sq and max_idx > s:
            keep[max_idx] = True
            stack.append((s, max_idx))
            stack.append((max_idx, e))
    return [pts[i] for i in range(n) if keep[i]]


def _simplify_ring(
    pts: tuple[tuple[float, float], ...],
    max_pts: int = _MAX_POINTS_PER_RING,
) -> list[list[float]]:
    if not pts:
        return []
    n = len(pts)
    if n <= max_pts:
        return [[_r3(x), _r3(y)] for x, y in pts]
    # Preserve corners with progressive RDP tolerance instead of naive stride decimation
    raw = [(float(x), float(y)) for x, y in pts]
    simplified = raw
    for eps in (0.008, 0.015, 0.025, 0.04):
        simplified = _rdp_simplify(raw, eps)
        if len(simplified) <= max_pts:
            break
    return [[_r3(x), _r3(y)] for x, y in simplified]


def _copper_ring(pts: tuple[tuple[float, float], ...]) -> list[list[float]]:
    # These rings also clip the physics overlay. A decimated edge can close a slot.
    return [[_r3(x), _r3(y)] for x, y in pts]


def build_pcb_scene(board: BoardGeometry) -> dict[str, Any]:
    """Build a deterministic, compact 2D vector PCB scene dictionary from ``BoardGeometry``."""
    bbox = board.bounding_box_mm() or (0.0, 0.0, 100.0, 80.0)
    copper_layers = [
        {
            "name": layer.name,
            "index": layer.index,
            "layer_id": layer.layer_id,
            "thickness_um": round(layer.thickness_m * 1e6, 1),
            "color": layer.color,
        }
        for layer in board.copper_layers()
    ]

    outline_obj: dict[str, Any] | None = None
    if board.outline is not None and board.outline.exterior_mm:
        outline_obj = {
            "exterior": _copper_ring(board.outline.exterior_mm),
            "cutouts": [
                _copper_ring(ring)
                for ring in board.outline.cutouts_mm
                if len(ring) >= 3
            ],
        }

    pours = [
        {
            "net": poly.net,
            "layer": poly.layer,
            "ext": _copper_ring(poly.exterior_mm),
            "holes": [_copper_ring(h) for h in poly.holes_mm if len(h) >= 3],
        }
        for poly in sorted(board.polygons, key=lambda poly: poly.layer)
        if len(poly.exterior_mm) >= 3
    ]
    traces = [
        {
            "id": f"T{idx}",
            "net": tr.net,
            "layer": tr.layer,
            "x1": _r3(tr.start_mm[0]),
            "y1": _r3(tr.start_mm[1]),
            "x2": _r3(tr.end_mm[0]),
            "y2": _r3(tr.end_mm[1]),
            "w": round(tr.width_mm, 5),
        }
        for idx, tr in sorted(enumerate(board.traces), key=lambda item: item[1].layer)
    ]

    # Pads (and track per-component pad extents for crisp courtyard boxes)
    pads: list[dict[str, Any]] = []
    comp_pad_bounds: dict[str, list[float]] = {}
    for pad in board.pads:
        w = pad.width_mm
        h = pad.height_mm
        pads.append(
            {
                "ref": pad.refdes,
                "pin": pad.pin,
                "net": pad.net,
                "layer": pad.layer,
                "x": _r3(pad.x_mm),
                "y": _r3(pad.y_mm),
                "w": _r3(w),
                "h": _r3(h),
                "drill": _r3(pad.drill_mm),
                **({"copper": [
                    {"ext": _copper_ring(poly.exterior_mm),
                     "holes": [_copper_ring(hole) for hole in poly.holes_mm]}
                    for poly in pad.copper_polygons
                ]} if pad.copper_polygons else {}),
                **({"drill_outline": _copper_ring(pad.drill_outline_mm)}
                   if pad.drill_outline_mm else {}),
            }
        )
        if pad.refdes:
            b = comp_pad_bounds.get(pad.refdes)
            if pad.copper_polygons:
                points = [point for poly in pad.copper_polygons for point in poly.exterior_mm]
                xs, ys = zip(*points, strict=True)
                x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            else:
                x0, x1 = pad.x_mm - w * 0.5, pad.x_mm + w * 0.5
                y0, y1 = pad.y_mm - h * 0.5, pad.y_mm + h * 0.5
            if b is None:
                comp_pad_bounds[pad.refdes] = [x0, y0, x1, y1]
            else:
                b[0] = min(b[0], x0)
                b[1] = min(b[1], y0)
                b[2] = max(b[2], x1)
                b[3] = max(b[3], y1)

    # Vias
    vias: list[dict[str, Any]] = [
        {
            "id": f"V{idx}",
            "net": via.net,
            "x": _r3(via.x_mm),
            "y": _r3(via.y_mm),
            "pad": _r3(via.pad_mm),
            "drill": _r3(via.drill_mm),
            "start_layer": via.start_layer,
            "end_layer": via.end_layer,
        }
        for idx, via in enumerate(board.vias)
        if not via.is_tht_pad
    ]

    # Components (derive realistic body bounding box from pads when available)
    components: list[dict[str, Any]] = []
    for comp in board.components:
        bounds = list(comp_pad_bounds.get(comp.refdes, ()))
        for graphic in comp.footprint_graphics:
            if graphic.layer != comp.layer:
                continue
            for path in graphic.paths_mm:
                xs, ys = zip(*path, strict=True)
                stroke = graphic.width_mm * 0.5
                box = [min(xs) - stroke, min(ys) - stroke, max(xs) + stroke, max(ys) + stroke]
                if bounds:
                    bounds = [min(bounds[0], box[0]), min(bounds[1], box[1]),
                              max(bounds[2], box[2]), max(bounds[3], box[3])]
                else:
                    bounds = box
        if bounds:
            pad_margin = 0.25
            cx = (bounds[0] + bounds[2]) * 0.5
            cy = (bounds[1] + bounds[3]) * 0.5
            cw = max(bounds[2] - bounds[0] + pad_margin * 2, 1.0)
            ch = max(bounds[3] - bounds[1] + pad_margin * 2, 1.0)
            # Pad bounds are already axis-aligned in world space after component rotation;
            # passing angle_deg again would double-rotate the courtyard box.
            comp_angle = 0.0
        else:
            cx, cy, cw, ch = comp.x_mm, comp.y_mm, 2.0, 1.4
            comp_angle = comp.angle_deg
        components.append(
            {
                "ref": comp.refdes,
                "layer": comp.layer,
                "x": _r3(cx),
                "y": _r3(cy),
                "w": _r3(cw),
                "h": _r3(ch),
                "angle": _r3(comp_angle),
                "footprint": comp.footprint,
                "footprint_name": comp.footprint_name,
                "graphics": [
                    {"layer": graphic.layer, "paths": [_simplify_ring(p) for p in graphic.paths_mm],
                     "w": _r3(graphic.width_mm), "fill": graphic.filled}
                    for graphic in comp.footprint_graphics
                ],
                "value": comp.value,
            }
        )

    return {
        "board_name": board.name,
        "bbox_mm": [_r3(bbox[0]), _r3(bbox[1]), _r3(bbox[2]), _r3(bbox[3])],
        "layers": copper_layers,
        "outline": outline_obj,
        "pours": pours,
        "traces": traces,
        "pads": pads,
        "vias": vias,
        "components": components,
        "counts": {
            "pours": len(pours),
            "traces": len(traces),
            "pads": len(pads),
            "vias": len(vias),
            "components": len(components),
        },
    }


__all__ = ["build_pcb_scene"]

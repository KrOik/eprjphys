"""Read-only, board-wide LINE style screening in physical board coordinates."""

from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict
from typing import Any

import shapely as sh

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.stitch_coverage import pad_shape

_EPS = 1e-6
_ANGLE_TOL = 1.0
# Order is also the tie-breaker within each review tier.
_RULES = {
    "dangling_end": ("review", "核对同网实铜、测试点和预留支路，再用连通性检查确认端点用途。"),
    "duplicate": ("review", "核对两个对象的端点、线宽和来源，保留所需铜形并复查连通性。"),
    "acute_corner": ("review", "检查尖角处的实际铜形、工艺间距及改线后的回流路径。"),
    "under_passive": ("info", "核对器件底部间距、阻焊和耦合要求，必要时绕开焊盘间隙。"),
    "t_junction": ("info", "核对支路用途、支路长度和信号边沿，保留有意的分支。"),
    "right_angle": ("info", "结合布线空间及回流路径，评估是否改用双 45° 转角。"),
    "off_grid_angle": ("info", "检查端点对齐及斜向出线需求，保留有意的任意角布线。"),
    "long_diagonal": ("info", "核对斜线沿途参考面与耦合，避免为对齐而增加路径长度。"),
    "fragment": ("info", "检查短段是否用于逃线、变宽或调长，同宽共线时可评估合并。"),
}


def _contacts(board, groups, coverage):
    """Index realized area copper only. A pour boundary is not proof of contact."""
    areas = defaultdict(list)
    layers = [layer.name for layer in board.copper_layers()]
    used = {layer for _, layer in groups}
    for pad in board.pads:
        if not pad.is_conductive:
            continue
        levels = used if pad.drill_mm and pad.plated else [pad.layer]
        keys = [(pad.net, level) for level in levels if (pad.net, level) in groups]
        if keys:
            shape = pad_shape(pad)
            for key in keys:
                areas[key].append(shape)
    for via in board.vias:
        if via.pad_mm <= 0:
            continue
        levels = {via.start_layer, via.end_layer}
        if levels.issubset(layers):
            low, high = sorted((layers.index(via.start_layer), layers.index(via.end_layer)))
            levels = layers[low : high + 1]
        elif via.start_layer != via.end_layer:
            coverage["unresolved_via_spans"] += 1
        for layer in levels:
            if (via.net, layer) in groups:
                areas[via.net, layer].append(sh.Point(via.x_mm, via.y_mm).buffer(via.pad_mm / 2))
    for poly in board.polygons:
        key = poly.net, poly.layer
        if key not in groups:
            continue
        if len(poly.exterior_mm) < 3 or any(len(ring) < 3 for ring in poly.holes_mm):
            coverage["skipped_polygons"] += 1
            continue
        shape = sh.Polygon(poly.exterior_mm, poly.holes_mm)
        areas[key].append(shape if shape.is_valid else shape.buffer(0))
    return areas


def _passive_gaps(board):
    """Use the central half of the open gap on the pad axis, independent of rotation."""
    omitted = {part.refdes for part in board.components if part.dnp}
    parts = defaultdict(list)
    for pad in board.pads:
        if pad.refdes not in omitted and re.fullmatch(r"(?:R|C|L|FB)\d+\w*", pad.refdes, re.I):
            parts[pad.refdes].append(pad)
    gaps = defaultdict(list)
    for ref, pads in parts.items():
        if len(pads) != 2 or any(not p.is_conductive or p.drill_mm for p in pads):
            continue
        a, b = pads
        if a.layer != b.layer or a.pin == b.pin or any(is_unassigned_net_name(p.net) for p in pads):
            continue
        axis = sh.LineString([(a.x_mm, a.y_mm), (b.x_mm, b.y_mm)])
        if axis.length <= _EPS:
            continue
        space = axis.difference(pad_shape(a)).difference(pad_shape(b))
        if space.geom_type != "LineString" or space.length <= _EPS:
            continue
        gap = sh.LineString([space.interpolate(t, normalized=True) for t in (0.25, 0.75)])
        gaps[a.layer].append((gap, ref, {a.net, b.net}))
    return gaps


def _item(kind, trace, indices, xy, **details):
    severity, suggestion = _RULES[kind]
    return {
        "kind": kind,
        "severity": severity,
        "net": trace.net,
        "layer": trace.layer,
        "xy_mm": [round(float(c), 6) for c in xy],
        "trace_indices": sorted(indices),
        "suggestion": suggestion,
        **details,
    }


def _junctions(traces, indices, areas):
    """Count rays only at LINE endpoints. Other copper can terminate an endpoint."""
    nodes = defaultdict(list)
    axes = []
    for i in indices:
        t = traces[i]
        a, b = t.start_mm, t.end_mm
        axes.append(sh.LineString([a, b]))
        if t.editable and not t.is_arc:
            for xy, far in ((a, b), (b, a)):
                nodes[tuple(round(v, 6) for v in xy)].append((i, far))
    tree = sh.STRtree(axes)
    copper = sh.STRtree(areas)
    max_radius = max(traces[i].width_mm for i in indices) / 2
    for n, (xy, ends) in enumerate(nodes.items()):
        if n % 512 == 0:
            check_solver_cancelled()
        t = traces[ends[0][0]]
        p = sh.Point(xy)
        radius = max(traces[i].width_mm for i, _ in ends) / 2 + _EPS
        if len(copper.query(p, predicate="dwithin", distance=radius)):
            continue
        rays = ends.copy()
        attached = False
        for j in tree.query(p, predicate="dwithin", distance=radius + max_radius):
            i = indices[j]
            if any(i == k for k, _ in ends):
                continue
            other = traces[i]
            dist = axes[j].distance(p)
            if dist > radius + other.width_mm / 2:
                continue
            attached = True
            if dist <= _EPS and other.editable and not other.is_arc:
                rays.extend([(i, other.start_mm), (i, other.end_mm)])
        ids = {i for i, _ in rays}
        if len(rays) == 1 and not attached:
            yield _item("dangling_end", t, ids, xy)
        elif len(rays) in (2, 3):
            angles = sorted(math.degrees(math.atan2(y - xy[1], x - xy[0])) for _, (x, y) in rays)
            gaps = [b - a for a, b in zip(angles, angles[1:] + [angles[0] + 360], strict=True)]
            angle = min(gaps)
            if len(rays) == 3:
                if abs(max(gaps) - 180) <= _ANGLE_TOL and angle > _ANGLE_TOL:
                    yield _item("t_junction", t, ids, xy, angle_deg=round(angle, 3))
            elif _ANGLE_TOL < angle <= 90 + _ANGLE_TOL:
                kind = "acute_corner" if angle < 90 - _ANGLE_TOL else "right_angle"
                yield _item(kind, t, ids, xy, angle_deg=round(angle, 3))


def analyze_route_style(
    board: BoardGeometry, *, limit: int = 50, fragment_mm: float = 0.5, diagonal_mm: float = 3.0
) -> dict[str, Any]:
    """Screen board geometry without scoring, modifying or deducing electrical failure."""
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    if any(not math.isfinite(v) or v <= 0 for v in (fragment_mm, diagonal_mm)):
        raise ValueError("Length thresholds must be finite and positive")
    check_solver_cancelled()
    counts = dict.fromkeys(_RULES, 0)
    metrics = {
        "line_count": 0,
        "line_length_mm": 0.0,
        "arc_length_mm": 0.0,
        "via_count": sum(not v.is_tht_pad for v in board.vias),
        "net_count": 0,
        "by_kind": counts,
    }
    coverage = {
        "input_trace_count": len(board.traces),
        "realized_polygon_count": len(board.polygons),
        "pour_region_count": len(board.pours),
        "skipped_invalid": 0,
        "arc_facets": 0,
        "non_line_strokes": 0,
        "unassigned_lines": 0,
        "unresolved_via_spans": 0,
        "skipped_polygons": 0,
        "passive_gap_count": 0,
    }
    groups = defaultdict(list)
    layer_lines = defaultdict(list)
    active = set()
    seen = {}
    nets = set()

    def candidates():
        for i, t in enumerate(board.traces):
            if i % 512 == 0:
                check_solver_cancelled()
            a, b = t.start_mm, t.end_mm
            length = t.path_length_mm
            if (
                not all(map(math.isfinite, (*a, *b, t.width_mm, length)))
                or t.width_mm <= 0
                or math.dist(a, b) <= _EPS
                or length <= 0
            ):
                coverage["skipped_invalid"] += 1
                continue
            assigned = not is_unassigned_net_name(t.net)
            key = t.net, t.layer
            if t.is_arc or not t.editable:
                if t.is_arc:
                    coverage["arc_facets"] += 1
                    metrics["arc_length_mm"] += length
                    if assigned:
                        nets.add(t.net)
                else:
                    coverage["non_line_strokes"] += 1
                if assigned:
                    groups[key].append(i)
                continue
            metrics["line_count"] += 1
            metrics["line_length_mm"] += length
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            if assigned:
                nets.add(t.net)
                identity = (key, min(a, b), max(a, b), t.width_mm)
                if identity in seen:
                    yield _item(
                        "duplicate", t, [seen[identity], i], mid, length_mm=round(length, 6)
                    )
                    continue
                seen[identity] = i
                groups[key].append(i)
                active.add(key)
            else:
                coverage["unassigned_lines"] += 1
            layer_lines[t.layer].append(i)
            angle = math.degrees(math.atan2(abs(b[1] - a[1]), abs(b[0] - a[0])))
            details = {"length_mm": round(length, 6), "angle_deg": round(angle, 3)}
            if length < fragment_mm:
                yield _item("fragment", t, [i], mid, **details)
            if abs(angle - 45) <= _ANGLE_TOL:
                if length >= diagonal_mm:
                    yield _item("long_diagonal", t, [i], mid, **details)
            elif _ANGLE_TOL < angle < 90 - _ANGLE_TOL:
                yield _item("off_grid_angle", t, [i], mid, **details)

        # Large poured nets may consist entirely of thermal strokes.
        areas = _contacts(board, active, coverage)
        for key, indices in groups.items():
            if key in active:
                yield from _junctions(board.traces, indices, areas[key])
        for layer, gaps in _passive_gaps(board).items():
            check_solver_cancelled()
            coverage["passive_gap_count"] += len(gaps)
            tree = sh.STRtree([gap for gap, _, _ in gaps])
            for n, i in enumerate(layer_lines[layer]):
                if n % 512 == 0:
                    check_solver_cancelled()
                t = board.traces[i]
                if is_unassigned_net_name(t.net):
                    continue
                axis = sh.LineString([t.start_mm, t.end_mm])
                for j in tree.query(axis, predicate="crosses"):
                    gap, ref, pins = gaps[j]
                    if t.net not in pins:
                        xy = axis.intersection(gap).coords[0]
                        yield _item("under_passive", t, [i], xy, refdes=ref)

    def counted():
        for item in candidates():
            counts[item["kind"]] += 1
            yield item

    priority = {kind: i for i, kind in enumerate(_RULES)}

    def order(item):
        return (
            priority[item["kind"]],
            item["net"],
            item["layer"],
            item["xy_mm"],
            item["trace_indices"],
            item.get("refdes", ""),
        )

    # nsmallest(0, ...) would skip iteration, losing the full metrics.
    findings = heapq.nsmallest(max(1, limit), counted(), key=order)[:limit]
    metrics["net_count"] = len(nets)
    metrics["finding_count"] = sum(counts.values())
    for name in ("line_length_mm", "arc_length_mm"):
        metrics[name] = round(metrics[name], 6)
    omitted = metrics["finding_count"] - len(findings)
    return {
        "metrics": metrics,
        "findings": findings,
        "coverage": coverage,
        "limits": {
            "limit": limit,
            "fragment_mm": fragment_mm,
            "diagonal_mm": diagonal_mm,
            "angle_tolerance_deg": _ANGLE_TOL,
        },
        "truncated": omitted > 0,
        "omitted_count": omitted,
        "limitations": [
            "仅作几何复核提示，不能判定电气失效、替代 DRC 或作为自动删线依据。",
            "板坐标以毫米计，Y 向上。trace_indices 从 0 起算，不能用作编辑器对象 ID。",
            "直线总长含重复对象；同网同层同宽完全重合线仅首条参与其他检查。弧线和铜皮描边仅辅助连通。",
            "端点按已命名同网同层实铜估算，忽略未填充区域。缺失铜形或层叠可能误报，局部接触不保证整网连通。",
            "仅检查直线端点处转角和分支。器件下穿仅筛查 R/C/L/FB 双贴片焊盘间隙中央的异网直线。",
        ],
    }

"""Read-only replacement of one snapshot LINE by a constant-width centreline."""

import math

import shapely

from .analytical import trace_dc_resistance_ohm
from .impedance import microstrip_z0_ohm


def _valid(x, lo, hi):
    return type(x) in (int, float) and lo <= x <= hi


def _line(t):
    return (
        t.editable
        and not t.is_arc
        and t.arc_id is None
        and t.net
        and t.layer
        and _valid(t.width_mm, 0.001, 100)
        and all(_valid(x, -1e5, 1e5) for x in (*t.start_mm, *t.end_mm))
        and math.dist(t.start_mm, t.end_mm) >= 0.001
    )


def _reference(board, layer):
    stack = sorted(board.stackup, key=lambda s: s.index)
    if (
        [s.kind for s in stack] != ["copper", "dielectric", "copper"]
        or len({s.index for s in stack}) != 3
        or len({s.name for s in stack}) != 3
    ):
        return None, None
    other = stack[2] if layer == stack[0] else stack[0]
    core = stack[1]
    dielectric = None
    if (
        not core.assumed
        and _valid(core.thickness_m, 1e-6, 0.01)
        and _valid(core.permittivity, 1, 20)
    ):
        dielectric = (core.thickness_m * 1000, core.permittivity)
    # Only explicit poured copper with holes, never unfilled pour outlines.
    shapes = []
    budget = 50000
    for p in board.polygons:
        if p.layer != other.name or p.net != "GND":
            continue
        budget -= len(p.exterior_mm) + sum(map(len, p.holes_mm))
        if budget < 0 or len(shapes) >= 512:
            return None, dielectric
        poly = shapely.Polygon(p.exterior_mm, p.holes_mm)
        if not poly.is_valid or poly.is_empty:
            return None, dielectric
        shapes.append(poly)
    return (shapely.union_all(shapes) if shapes else None), dielectric


def _measure(line, width, t, ground, dielectric):
    area = width * t
    resistance = trace_dc_resistance_ohm(line.length * 0.001, width * 0.001, t * 0.001, 20)
    cover = None
    if ground is not None:
        strip = line.buffer(width / 2, cap_style="flat")
        cover = min(1.0, strip.intersection(ground).area / strip.area)
    z = None
    if dielectric and 0.1 <= width / dielectric[0] <= 10 and t <= min(width, dielectric[0]) * 0.5:
        z = microstrip_z0_ohm(width, dielectric[0], t, dielectric[1])[0]
    return dict(
        length_mm=line.length,
        width_mm=width,
        section_mm2=area,
        r_mohm=1000 * resistance,
        gnd_polygon_fraction=cover,
        ideal_microstrip_ohm=z,
    )


def _lost_contact(board, trace, original, path, width):
    """Guard local branch tips only. This does not establish net connectivity."""
    anchors = [
        point
        for other in board.traces
        if other is not trace and other.layer == trace.layer and other.net == trace.net
        for point in (other.start_mm, other.end_mm)
    ]
    anchors.extend(
        (v.x_mm, v.y_mm)
        for v in board.vias
        if trace.layer in (v.start_layer, v.end_layer) and v.net == trace.net
    )
    anchors.extend(
        (p.x_mm, p.y_mm)
        for p in board.pads
        if p.net == trace.net and p.layer == trace.layer and not p.is_placeholder
    )
    if not anchors:
        return False
    points = shapely.points(anchors)
    touched = points[shapely.dwithin(points, original, trace.width_mm / 2)]
    return not shapely.dwithin(touched, path, width / 2 + 1e-9).all()


def route_probe(board, request):
    """All point coordinates and widths are mm. Invalid drafts never get metrics."""
    if not isinstance(request, dict) or request.get("unit") != "mm":
        raise ValueError("走线坐标和线宽仅接受 mm")
    if len(board.traces) > 20000 or len(board.pads) + len(board.vias) > 50000:
        raise ValueError("快照超过交互预算（两万条走线或五万个焊盘和过孔）")
    if set(request) == {"unit", "catalog"} and request["catalog"] is True:
        return dict(
            status="catalog",
            lines=[
                dict(
                    index=i,
                    net=t.net,
                    layer=t.layer,
                    points_mm=[list(t.start_mm), list(t.end_mm)],
                    width_mm=t.width_mm,
                )
                for i, t in enumerate(board.traces)
                if _line(t)
            ],
        )
    if set(request) != {"unit", "index", "net", "layer", "points_mm", "width_mm", "assume_copper"}:
        raise ValueError("候选参数不完整或含未知字段")
    idx = request["index"]
    if type(idx) is not int or not 0 <= idx < len(board.traces):
        raise ValueError("快照走线编号无效")
    trace = board.traces[idx]
    if not _line(trace) or (trace.net, trace.layer) != (request["net"], request["layer"]):
        raise ValueError("快照网络或层不符，仅支持原层直线")
    pts = request["points_mm"]
    width = request["width_mm"]
    if not _valid(width, 0.001, 100) or type(request["assume_copper"]) is not bool:
        raise ValueError("线宽应为 0.001–100 mm，请核对材料假设")
    if (
        not isinstance(pts, list)
        or len(pts) > 32
        or any(
            not isinstance(p, list) or len(p) != 2 or not all(_valid(x, -1e5, 1e5) for x in p)
            for p in pts
        )
    ):
        raise ValueError("需要最多 32 个有效的二维坐标")
    if len(pts) < 2:
        return dict(status="incomplete", reason="候选路径尚未完成")
    if math.dist(pts[0], trace.start_mm) > 1e-8 or math.dist(pts[-1], trace.end_mm) > 1e-8:
        return dict(status="disconnected", reason="候选路径未接回原线段两端")
    path = shapely.LineString(pts)
    if not path.is_simple or any(
        math.dist(a, b) < 0.0001 for a, b in zip(pts, pts[1:], strict=False)
    ):
        return dict(status="incomplete", reason="存在自交、折返或重复点")
    if not board.outline or len(board.outline.exterior_mm) < 3:
        return dict(status="unknown", reason="缺少板框，无法核对候选范围")
    domain = shapely.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
    if not domain.is_valid or not domain.covers(path.buffer(width / 2)):
        return dict(status="outside", reason="候选铜带越过板框或开槽")
    layers = [s for s in board.copper_layers() if s.name == trace.layer]
    if len(layers) != 1:
        return dict(status="unknown", reason="无法唯一定位原铜层")
    layer = layers[0]
    names = {"cu", "copper", "铜", "铜箔", "copper foil", "annealed copper"}
    t = layer.thickness_m
    if (
        layer.assumed
        or not _valid(t, 1e-6, 0.001)
        or str(layer.material).strip().lower() not in names
    ):
        return dict(status="unknown", reason="缺少可核验的铜厚或铜材")
    nominal = False
    if layer.foil_record is not None:
        rec = layer.foil_record
        if (
            not isinstance(rec, (list, tuple))
            or len(rec) != 2
            or not _valid(rec[1], 1e-6, 0.001)
            or not math.isclose(rec[1], t)
        ):
            return dict(status="unknown", reason="原始层厚缺失或冲突")
        raw = str(rec[0]).strip().lower() if rec[0] is not None else ""
        nominal = raw in {"", "-", "—"}
        if nominal and not request["assume_copper"]:
            return dict(status="unknown", reason="原文件未标铜材，请核对后选择标称铜试算")
        if not nominal and raw not in names:
            return dict(status="unknown", reason="原始材料不支持铜模型")
    original = shapely.LineString([trace.start_mm, trace.end_mm])
    if _lost_contact(board, trace, original, path, width):
        return dict(status="partial", reason="候选不再覆盖原支路端点或孔盘中心，请核对连接")
    ground, dielectric = _reference(board, layer) if trace.net != "GND" else (None, None)
    before = _measure(original, trace.width_mm, t * 1000, ground, dielectric)
    after = _measure(path, width, t * 1000, ground, dielectric)
    return dict(
        status="estimate",
        draft=request,
        before=before,
        after=after,
        delta_mohm=after["r_mohm"] - before["r_mohm"],
        thickness_um=t * 1e6,
        assumed_material=nominal,
        dielectric_mm_er=dielectric,
        scope="20 C local anchors only. No full net, DRC or return continuity check.",
    )

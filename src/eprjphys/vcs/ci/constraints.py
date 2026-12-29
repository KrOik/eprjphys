"""Declarative geometric and BOM constraints evaluated against `BoardGeometry`."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points

from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, KeepoutRegion, Pad
from eprjphys.vcs.ci.board_inputs import _bom_rows_from_board
from eprjphys.vcs.ci.findings import _make_finding
from eprjphys.vcs.manifest import ConstraintsConfig, parse_manifest_dict


def _coerce_constraints(cfg: ConstraintsConfig | Mapping[str, Any]) -> ConstraintsConfig:
    if isinstance(cfg, ConstraintsConfig):
        return cfg
    if isinstance(cfg, Mapping):
        return parse_manifest_dict({"constraints": cfg}).constraints
    raise TypeError("constraints_cfg must be a ConstraintsConfig or mapping.")


def _build_outline_polygon(board: BoardGeometry) -> Polygon | None:
    if board.outline is None or len(board.outline.exterior_mm) < 3:
        return None
    holes = [ring for ring in board.outline.cutouts_mm if len(ring) >= 3]
    poly = Polygon(board.outline.exterior_mm, holes=holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty:
        return None
    if not isinstance(poly, Polygon):
        geoms = getattr(poly, "geoms", ())
        polygons = [g for g in geoms if isinstance(g, Polygon) and not g.is_empty]
        if not polygons:
            return None
        poly = max(polygons, key=lambda g: g.area)
    return poly


_INNER_LAYER_ZH_RE = re.compile(
    r"^(?:innerlayer|inner|in|midlayer|mid|l)[_\-\s]?(\d+)(?:\.cu|[_\-\s]+(.+))?$",
    re.IGNORECASE,
)


_EDGE_CONNECTOR_REFDES_RE = re.compile(
    r"^(?:USB[A-Z]*|J|JP|CON|CN|SW|KEY|BTN|TF|SD|SIM|ANT|SMA|DC|XT\d*|FPC)[_\-]?\d+",
    re.IGNORECASE,
)


_EDGE_CONNECTOR_META_RE = re.compile(
    r"(?:(?:^|[^a-z0-9])(?:connector|conn|usb|type[\-_]?c|rj45|hdmi|header|pinheader|"
    r"socket|jack|barrel|switch|tact|button|antenna|sma|ipex|u\.?fl|fpc|ffc|"
    r"microsd|tf|sd|sim)(?:$|[^a-z0-9]))|"
    r"(?:连接器|接插件|接口|排针|排母|插座|按键|开关|天线|卡座)",
    re.IGNORECASE,
)


_INTERFACE_PIN_RE = re.compile(
    r"(?:^(?:vbus|dp|dm|d\+|d\-|cc[12]|sbu[12]|shield|shell|gnd_shell|sh\d*|mh\d*|mp\d*|ant|rf)$)|"
    r"(?:(?:^|[^a-z0-9])(?:usb|vbus|hdmi|rj45|eth|sbu[12]|cc[12]|sd[_\-]?(?:clk|cmd|dat)|"
    r"sim[_\-]?(?:clk|rst|io|vcc)|shield|shell|mount)(?:$|[^a-z0-9]))",
    re.IGNORECASE,
)


def _layer_zh(layer: str | None, *, multi_as_all: bool = False) -> str:
    raw = (layer or "").strip()
    if not raw:
        return "全层" if multi_as_all else "未知层"
    low = raw.lower()
    if low in {"all", "*", "multilayer", "multi-layer", "multi layer", "*.cu"}:
        return "全层" if multi_as_all else "多层"
    if low in {"f&b.cu", "top&bottom"}:
        return "顶/底层"
    if low in {"toplayer", "top layer", "top", "f.cu", "l1_top", "l1"}:
        return "顶层"
    if low in {"bottomlayer", "bottom layer", "bottom", "bot", "b.cu"}:
        return "底层"
    match = _INNER_LAYER_ZH_RE.match(raw)
    if match:
        idx = match.group(1)
        suffix = (match.group(2) or "").strip()
        if suffix and suffix.lower() != "cu":
            return f"内层{idx}（{suffix}）"
        return f"内层{idx}"
    return raw


def _keepout_matches_layer(keepout_layer: str, feature_layer: str) -> bool:
    ko = keepout_layer.strip().lower()
    fl = feature_layer.strip().lower()
    if ko in ("", "all", "*", "multilayer", "multi-layer", "*.cu"):
        return True
    if fl in ("", "all", "*", "multilayer", "multi-layer", "*.cu"):
        return True
    return ko == fl


def _keepout_prohibits(keepout: KeepoutRegion, feature_kind: str) -> bool:
    if not keepout.prohibit_types:
        return True
    aliases: dict[str, frozenset[str]] = {
        "trace": frozenset(
            {"trace", "traces", "track", "tracks", "wire", "wires", "routing", "route", "all"}
        ),
        "via": frozenset({"via", "vias", "drill", "hole", "holes", "all"}),
        "pad": frozenset(
            {
                "pad",
                "pads",
                "component",
                "components",
                "part",
                "parts",
                "footprint",
                "footprints",
                "all",
            }
        ),
        "pour": frozenset(
            {
                "copper",
                "copperpour",
                "copper_pour",
                "pour",
                "pours",
                "fill",
                "fills",
                "plane",
                "all",
            }
        ),
    }
    allowed = aliases.get(feature_kind, frozenset({feature_kind, "all"}))
    return any(p.strip().lower() in allowed for p in keepout.prohibit_types)


def _describe_keepout_zh(keepout: KeepoutRegion) -> str:
    """Format keepout layer + prohibited types into self-explanatory Chinese."""
    layer_zh = _layer_zh(keepout.layer, multi_as_all=True)
    raw_types = [p.strip().lower() for p in keepout.prohibit_types if p and p.strip()]
    if not raw_types or any(p in {"all", "*"} for p in raw_types):
        return f"{layer_zh}全禁止区域"
    p_pour = _keepout_prohibits(keepout, "pour")
    p_trace = _keepout_prohibits(keepout, "trace")
    p_via = _keepout_prohibits(keepout, "via")
    p_pad = _keepout_prohibits(keepout, "pad")
    if p_pour and p_trace and p_via and p_pad:
        return f"{layer_zh}全禁止区域"
    active: list[tuple[str, str]] = []
    if p_pour:
        active.append(("禁止铺铜区", "禁铺铜"))
    if p_trace:
        active.append(("禁止布线区", "禁布线"))
    if p_via:
        active.append(("禁止过孔区", "禁过孔"))
    if p_pad:
        active.append(("禁止器件区", "禁器件"))
    if not active:
        return f"{layer_zh}禁布区"
    if len(active) == 1:
        return f"{layer_zh}{active[0][0]}"
    short_joined = "/".join(short for _, short in active)
    return f"{layer_zh}禁布区（{short_joined}）"


def _build_copper_polygon_geom(poly: CopperPolygon) -> Any | None:
    if len(poly.exterior_mm) < 3:
        return None
    holes = [h for h in poly.holes_mm if len(h) >= 3]
    geom = Polygon(poly.exterior_mm, holes=holes)
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return None
    return geom


def _pad_box_or_point(pad: Pad) -> Any:
    if getattr(pad, "copper_polygons", ()):
        parts = [
            g for cp in pad.copper_polygons if (g := _build_copper_polygon_geom(cp)) is not None
        ]
        if parts:
            merged = parts[0] if len(parts) == 1 else shapely.unary_union(parts)
            if not merged.is_empty:
                return merged
    hw = max(float(pad.width_mm), 0.0) / 2.0
    hh = max(float(pad.height_mm), 0.0) / 2.0
    if hw > 0.0 and hh > 0.0:
        return box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
    return Point(pad.x_mm, pad.y_mm)


_GENERIC_KEEPOUT_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "all",
        "*",
        "keepout",
        "prohibit",
        "region",
        "trace",
        "traces",
        "track",
        "tracks",
        "wire",
        "wires",
        "routing",
        "route",
        "via",
        "vias",
        "drill",
        "hole",
        "holes",
        "pad",
        "pads",
        "component",
        "components",
        "part",
        "parts",
        "footprint",
        "footprints",
        "copper",
        "copperpour",
        "copper_pour",
        "pour",
        "pours",
        "fill",
        "fills",
        "plane",
    }
)


def _extract_keepout_label(reason: str | None) -> str:
    raw = (reason or "").strip()
    if not raw:
        return ""
    for prefix in ("keepout:", "prohibit:", "region:"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :].strip()
            break
    if not raw:
        return ""
    tokens = [tok.strip().lower() for tok in re.split(r"[,;/\s]+", raw) if tok.strip()]
    if tokens and all(tok in _GENERIC_KEEPOUT_TOKENS for tok in tokens):
        return ""
    return raw


def _find_nearby_components(
    board: BoardGeometry,
    geom: Any,
    *,
    index=None,
    max_dist_mm: float = 3.0,
    limit: int = 2,
) -> list[str]:
    """Return refdes of components overlapping or closest to *geom*."""
    gminx, gminy, gmaxx, gmaxy = geom.bounds
    x0, y0 = gminx - max_dist_mm, gminy - max_dist_mm
    x1, y1 = gmaxx + max_dist_mm, gmaxy + max_dist_mm
    candidates: dict[str, float] = {}
    index = index or _FeatureIndex(board)
    for comp, _ in index.near("component", geom, distance=max_dist_mm):
        ref = (comp.refdes or "").strip()
        if not ref:
            continue
        cx, cy = comp.x_mm, comp.y_mm
        if cx < x0 or cx > x1 or cy < y0 or cy > y1:
            continue
        dist = float(geom.distance(Point(cx, cy)))
        if dist <= max_dist_mm:
            prev = candidates.get(ref)
            if prev is None or dist < prev:
                candidates[ref] = dist
    for pad, pgeom in index.near("pad", geom, distance=max_dist_mm):
        ref = (pad.refdes or "").strip()
        if not ref:
            continue
        pminx, pminy, pmaxx, pmaxy = pgeom.bounds
        if pmaxx < x0 or pminx > x1 or pmaxy < y0 or pminy > y1:
            continue
        dist = float(geom.distance(pgeom))
        if dist <= max_dist_mm:
            prev = candidates.get(ref)
            if prev is None or dist < prev:
                candidates[ref] = dist
    ordered = sorted(candidates.items(), key=lambda kv: (kv[1], kv[0]))
    return [ref for ref, _ in ordered[:limit]]


def _describe_keepout_location_zh(
    keepout: KeepoutRegion,
    ko_poly: Any,
    board: BoardGeometry,
    *,
    index=None,
    keepout_idx: int = 1,
    total_keepouts: int = 1,
) -> tuple[str, list[str], list[float]]:
    """Build a human-identifiable keepout description with landmark and coordinates."""
    base = _describe_keepout_zh(keepout)
    minx, miny, maxx, maxy = ko_poly.bounds
    cx = 0.5 * (minx + maxx)
    cy = 0.5 * (miny + maxy)
    ko_bbox = [
        round(float(minx), 3),
        round(float(miny), 3),
        round(float(maxx), 3),
        round(float(maxy), 3),
    ]
    nearby = _find_nearby_components(board, ko_poly, index=index)
    label = _extract_keepout_label(keepout.reason)

    qualifiers: list[str] = []
    if label and label not in base:
        qualifiers.append(label)
    if nearby:
        qualifiers.append(f"{'/'.join(nearby)} 附近")
    qualifiers.append(f"({cx:.1f}, {cy:.1f}) mm")

    idx_tag = f" #{keepout_idx}" if total_keepouts > 1 else ""
    q_text = " · ".join(qualifiers)
    if base.endswith("）") and "（" in base:
        head, tail = base.rsplit("（", 1)
        inner = tail[:-1]
        desc = f"{head}{idx_tag}（{inner} · {q_text}）"
    else:
        desc = f"{base}{idx_tag}（{q_text}）"
    return desc, nearby, ko_bbox


def _format_trace_subject_zh(net: str, layer: str, width_mm: float | None = None) -> str:
    layer_zh = _layer_zh(layer)
    base = f"{net} {layer_zh}走线" if net else f"无网络{layer_zh}走线"
    if width_mm is not None:
        return f"{base}（宽 {float(width_mm):g} mm）"
    return base


def _format_via_subject_zh(
    net: str,
    *,
    drill_mm: float | None = None,
    pad_mm: float | None = None,
) -> str:
    base = f"{net} 过孔" if net else "无网络过孔"
    if drill_mm is not None and pad_mm is not None and float(drill_mm) > 0 and float(pad_mm) > 0:
        return f"{base}（Ø{float(drill_mm):g}/{float(pad_mm):g} mm）"
    return base


def _format_pad_subject_zh(pad: Pad) -> str:
    pad_id = (
        f"{pad.refdes}.{pad.pin}" if (pad.refdes and pad.pin) else (pad.refdes or pad.pin or "")
    )
    if pad_id:
        if pad.net:
            return f"焊盘 {pad_id}（{pad.net}）"
        return f"焊盘 {pad_id}"
    if pad.net:
        return f"独立焊盘（{pad.net}）"
    return "独立焊盘"


def _format_pour_subject_zh(poly: CopperPolygon) -> str:
    layer_zh = _layer_zh(poly.layer)
    return f"{poly.net} {layer_zh}铺铜" if poly.net else f"无网络{layer_zh}铺铜"


def _is_edge_exempt_connector(
    comp: Component,
    comp_pads: Sequence[Pad],
    outline_poly: Polygon,
    min_clear: float = 0.0,
) -> bool:
    """Return True when a board-edge / overhanging connector is exempt from edge clearance."""
    ref_str = (comp.refdes or "").strip()
    is_connector_like = bool(_EDGE_CONNECTOR_REFDES_RE.match(ref_str))
    if not is_connector_like:
        for meta_val in (comp.part_class, comp.footprint, comp.footprint_name):
            if meta_val and _EDGE_CONNECTOR_META_RE.search(meta_val):
                is_connector_like = True
                break

    boundary = outline_poly.boundary
    edge_band = max(float(min_clear) * 2.0, 1.5)
    near_or_outside = False
    body_overhangs = False

    cpt = Point(comp.x_mm, comp.y_mm)
    if not outline_poly.covers(cpt) or float(cpt.distance(boundary)) <= edge_band + 1e-6:
        near_or_outside = True

    for pad in comp_pads:
        pgeom = _pad_box_or_point(pad)
        if not outline_poly.covers(pgeom) or float(pgeom.distance(boundary)) <= edge_band + 1e-6:
            near_or_outside = True

    for graphic in comp.footprint_graphics:
        for path in graphic.paths_mm:
            if not path:
                continue
            g_geom = LineString(path) if len(path) >= 2 else Point(path[0])
            if not outline_poly.covers(g_geom):
                near_or_outside = True
                if any(float(Point(pt).distance(outline_poly)) > 0.05 for pt in path):
                    body_overhangs = True
            elif float(g_geom.distance(boundary)) <= edge_band + 1e-6:
                near_or_outside = True

    if is_connector_like and near_or_outside:
        return True

    if body_overhangs:
        for pad in comp_pads:
            if (pad.net and _INTERFACE_PIN_RE.search(pad.net)) or (
                pad.pin and _INTERFACE_PIN_RE.search(pad.pin)
            ):
                return True
        for fn_name in (comp.pin_functions or {}).values():
            if fn_name and _INTERFACE_PIN_RE.search(fn_name):
                return True

    return False


class _FeatureIndex:
    """One immutable geometry per object, with stable input-order candidate lists."""

    def __init__(self, board):
        self.data = {}
        self.trees = {}
        if board.traces:
            lines = shapely.linestrings([(t.start_mm, t.end_mm) for t in board.traces])
        else:
            lines = []
        self.data["trace"] = (
            board.traces,
            lines,
            max((t.width_mm / 2 for t in board.traces), default=0),
        )
        self.data["via"] = (
            board.vias,
            [Point(v.x_mm, v.y_mm) for v in board.vias],
            max((max(v.drill_mm, v.pad_mm) / 2 for v in board.vias), default=0),
        )
        self.data["pad"] = board.pads, [_pad_box_or_point(p) for p in board.pads], 0
        self.data["pour"] = (
            board.polygons,
            [_build_copper_polygon_geom(p) for p in board.polygons],
            0,
        )
        self.data["component"] = (
            board.components,
            [Point(c.x_mm, c.y_mm) for c in board.components],
            0,
        )

    def edge(self, kind, outline, clearance):
        objects, shapes, hw = self.data[kind]
        if not objects:
            return
        # A negative buffer approximates concave arcs with chords. Inflate
        # the erosion radius to keep even the chord midpoint conservative.
        inner = outline.buffer(-(clearance + max(0, hw)) * 1.002, quad_segs=16)
        shapely.prepare(inner)
        for obj, geom, safe in zip(objects, shapes, shapely.covers(inner, shapes), strict=True):
            if not safe and geom is not None:
                yield obj, geom

    def near(self, kind, region, layer=None, distance=0):
        objects, shapes, hw = self.data[kind]
        if kind not in self.trees:
            groups = {}
            for i, obj in enumerate(objects):
                name = getattr(obj, "layer", None)
                if kind == "via":
                    name = obj.start_layer if obj.start_layer == obj.end_layer else None
                if kind == "pad" and (obj.drill_mm > 0 or obj.copper_polygons):
                    name = None
                groups.setdefault(name, []).append(i)
            self.trees[kind] = [
                (name, ids, shapely.STRtree([shapes[i] for i in ids]))
                for name, ids in groups.items()
            ]
        hits = []
        for name, ids, tree in self.trees[kind]:
            if name is None or layer is None or _keepout_matches_layer(layer, name):
                hits.extend(
                    ids[i]
                    for i in tree.query(
                        region, predicate="dwithin", distance=distance + max(hw, 1e-4)
                    )
                )
        for i in sorted(hits):
            yield objects[i], shapes[i]


def evaluate_constraints(
    board: BoardGeometry,
    constraints_cfg: ConstraintsConfig | Mapping[str, Any],
    bom: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate declarative geometric & BOM constraints against `BoardGeometry`.

    Returns a deterministically sorted list of structured violation dicts carrying:
    `{rule_id, severity, message, net, refdes, layer, x_mm, y_mm, measured, limit}`.
    """
    cfg = _coerce_constraints(constraints_cfg)
    violations: list[dict[str, Any]] = []
    eps = 1e-6
    index = None

    # 1) Board outline bounding-box envelope
    bbox = board.bounding_box_mm()
    if bbox is not None:
        min_x, min_y, max_x, max_y = bbox
        width_mm = max_x - min_x
        height_mm = max_y - min_y
        if cfg.board_size_max_mm.width is not None and width_mm > cfg.board_size_max_mm.width + eps:
            max_w = float(cfg.board_size_max_mm.width)
            w_subj = "PCB 外框总宽度"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_WIDTH",
                    severity="error",
                    message=(f"Board width {width_mm:.3f} mm exceeds maximum {max_w:.3f} mm."),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=width_mm,
                    limit=max_w,
                    subject_zh=w_subj,
                    limit_op="max",
                    unit_override="mm",
                    rule_source_zh=f"S4 项目规则：最大允许板宽（上限 ≤ {max_w:g} mm）",
                    is_default_rule=False,
                    headline_override=f"板宽超限：{w_subj}",
                )
            )
        if (
            cfg.board_size_max_mm.height is not None
            and height_mm > cfg.board_size_max_mm.height + eps
        ):
            max_h = float(cfg.board_size_max_mm.height)
            h_subj = "PCB 外框总高度"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_HEIGHT",
                    severity="error",
                    message=(f"Board height {height_mm:.3f} mm exceeds maximum {max_h:.3f} mm."),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=height_mm,
                    limit=max_h,
                    subject_zh=h_subj,
                    limit_op="max",
                    unit_override="mm",
                    rule_source_zh=f"S4 项目规则：最大允许板高（上限 ≤ {max_h:g} mm）",
                    is_default_rule=False,
                    headline_override=f"板高超限：{h_subj}",
                )
            )

    # 2) Edge clearance to board outline boundary (traces, vias, non-exempt pads, copper pours)
    if cfg.edge_clearance_mm is not None and cfg.edge_clearance_mm > 0.0:
        outline_poly = _build_outline_polygon(board)
        if outline_poly is not None:
            shapely.prepare(outline_poly)
            boundary = outline_poly.boundary
            shapely.prepare(boundary)
            min_clear = float(cfg.edge_clearance_mm)
            edge_rule_src = (
                f"S4 项目规则：板边最小净空（要求 ≥ {min_clear:g} mm，压边连接器焊盘已自动豁免）"
            )

            comps_by_ref = {c.refdes: c for c in board.components if c.refdes}
            pads_by_ref: dict[str, list[Pad]] = {}
            for p in board.pads:
                if p.refdes:
                    pads_by_ref.setdefault(p.refdes, []).append(p)
            exempt_refs: set[str] = set()
            for ref_name, c_pads in pads_by_ref.items():
                comp_obj = comps_by_ref.get(ref_name)
                if comp_obj is None:
                    comp_obj = Component(
                        refdes=ref_name,
                        component_id=ref_name,
                        layer=c_pads[0].layer,
                        x_mm=c_pads[0].x_mm,
                        y_mm=c_pads[0].y_mm,
                    )
                if _is_edge_exempt_connector(comp_obj, c_pads, outline_poly, min_clear):
                    exempt_refs.add(ref_name)

            index = _FeatureIndex(board)
            for trace, seg in index.edge("trace", outline_poly, min_clear):
                if seg.is_empty:
                    continue
                if outline_poly.covers(seg):
                    clearance = float(seg.distance(boundary)) - (float(trace.width_mm) / 2.0)
                elif seg.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(seg.distance(boundary))
                if clearance < min_clear - eps:
                    witness = nearest_points(seg, boundary)[0]
                    t_subj = _format_trace_subject_zh(trace.net, trace.layer)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Trace on net '{trace.net}' ({trace.layer}) has edge clearance "
                                f"{clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=trace.net or None,
                            layer=trace.layer or None,
                            x_mm=float(witness.x),
                            y_mm=float(witness.y),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=t_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{t_subj}",
                        )
                    )

            for via, pt in index.edge("via", outline_poly, min_clear):
                radius = max(float(via.pad_mm), float(via.drill_mm), 0.0) / 2.0
                if outline_poly.covers(pt):
                    clearance = float(pt.distance(boundary)) - radius
                else:
                    clearance = -float(pt.distance(boundary))
                if clearance < min_clear - eps:
                    v_subj = _format_via_subject_zh(via.net)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Via on net '{via.net}' at ({via.x_mm:.2f}, {via.y_mm:.2f}) "
                                f"has edge clearance {clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=via.net or None,
                            layer=via.start_layer or None,
                            x_mm=float(via.x_mm),
                            y_mm=float(via.y_mm),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=v_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{v_subj}",
                        )
                    )

            for pad, geom in index.edge("pad", outline_poly, min_clear):
                if pad.refdes and pad.refdes in exempt_refs:
                    continue
                if outline_poly.covers(geom):
                    clearance = float(geom.distance(boundary))
                elif geom.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(geom.distance(boundary))
                if clearance < min_clear - eps:
                    p_subj = _format_pad_subject_zh(pad)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Pad {pad.refdes}.{pad.pin} ({pad.layer}) has edge clearance "
                                f"{clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=pad.net or None,
                            refdes=pad.refdes or None,
                            layer=pad.layer or None,
                            x_mm=float(pad.x_mm),
                            y_mm=float(pad.y_mm),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=p_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{p_subj}",
                        )
                    )

            for poly, poly_geom in index.edge("pour", outline_poly, min_clear):
                if poly_geom is None:
                    continue
                if outline_poly.covers(poly_geom):
                    clearance = float(poly_geom.distance(boundary))
                elif poly_geom.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(poly_geom.distance(boundary))
                if clearance < min_clear - eps:
                    witness = nearest_points(poly_geom, boundary)[0]
                    pour_subj = _format_pour_subject_zh(poly)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Copper pour on net '{poly.net}' ({poly.layer}) has edge "
                                f"clearance {clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=poly.net or None,
                            layer=poly.layer or None,
                            x_mm=float(witness.x),
                            y_mm=float(witness.y),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=pour_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{pour_subj}",
                        )
                    )

    # 3) Minimum trace width (global default + per-net overrides)
    default_tw = cfg.min_trace_width_mm.default
    by_net_tw = cfg.min_trace_width_mm.by_net
    if default_tw is not None or by_net_tw:
        for trace in board.traces:
            is_by_net = bool(trace.net and trace.net in by_net_tw)
            limit_w = by_net_tw[trace.net] if is_by_net else default_tw
            if limit_w is not None and float(trace.width_mm) < float(limit_w) - eps:
                mid_x = 0.5 * (float(trace.start_mm[0]) + float(trace.end_mm[0]))
                mid_y = 0.5 * (float(trace.start_mm[1]) + float(trace.end_mm[1]))
                lim_val = float(limit_w)
                t_subj = _format_trace_subject_zh(trace.net, trace.layer)
                tw_src = (
                    f"S4 项目规则：网络 {trace.net} 专属最小线宽（要求 ≥ {lim_val:g} mm）"
                    if is_by_net
                    else f"S4 项目规则：全局最小线宽（要求 ≥ {lim_val:g} mm）"
                )
                violations.append(
                    _make_finding(
                        rule_id="CONSTRAINT_MIN_TRACE_WIDTH",
                        severity="error",
                        message=(
                            f"Trace on net '{trace.net}' ({trace.layer}) width "
                            f"{trace.width_mm:.3f} mm < minimum {lim_val:.3f} mm."
                        ),
                        net=trace.net or None,
                        layer=trace.layer or None,
                        x_mm=mid_x,
                        y_mm=mid_y,
                        measured=float(trace.width_mm),
                        limit=lim_val,
                        subject_zh=t_subj,
                        limit_op="min",
                        unit_override="mm",
                        rule_source_zh=tw_src,
                        is_default_rule=False,
                        headline_override=f"走线过细：{t_subj}",
                    )
                )

    # 4) Minimum via count per net
    for net_name, min_vias in sorted(cfg.min_via_count_per_net.items()):
        actual_vias = len(board.vias_on_net(net_name))
        if actual_vias < int(min_vias):
            witness_x: float | None = None
            witness_y: float | None = None
            net_pads = board.pads_on_net(net_name)
            if net_pads:
                witness_x = float(net_pads[0].x_mm)
                witness_y = float(net_pads[0].y_mm)
            else:
                net_traces = board.traces_on_net(net_name)
                if net_traces:
                    witness_x = float(net_traces[0].start_mm[0])
                    witness_y = float(net_traces[0].start_mm[1])
            net_subj = f"网络 {net_name}"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_MIN_VIA_COUNT",
                    severity="error",
                    message=(
                        f"Net '{net_name}' has {actual_vias} via(s), below required "
                        f"minimum {min_vias}."
                    ),
                    net=net_name,
                    x_mm=witness_x,
                    y_mm=witness_y,
                    measured=actual_vias,
                    limit=int(min_vias),
                    subject_zh=net_subj,
                    limit_op="min",
                    unit_override="个",
                    rule_source_zh=(
                        f"S4 项目规则：网络 {net_name} 最少过孔数（要求 ≥ {int(min_vias)} 个）"
                    ),
                    is_default_rule=False,
                    headline_override=f"过孔数量不足：网络 {net_name}",
                )
            )

    # 5) Keepout polygon overlap check (traces, vias, pads, copper pours)
    if cfg.forbidden_keepout_overlap and board.keepouts:
        index = index or _FeatureIndex(board)
        keepout_rule_src = "S4 默认基础规则：禁止受限图元侵入对应禁布区"
        valid_keepouts: list[tuple[KeepoutRegion, Any]] = []
        for keepout in board.keepouts:
            if len(keepout.exterior_mm) < 3:
                continue
            ko_poly = Polygon(keepout.exterior_mm)
            if not ko_poly.is_valid:
                ko_poly = ko_poly.buffer(0)
            if ko_poly.is_empty:
                continue
            valid_keepouts.append((keepout, ko_poly))
        total_keepouts = len(valid_keepouts)

        for ko_idx, (keepout, ko_poly) in enumerate(valid_keepouts, start=1):
            shapely.prepare(ko_poly)
            ko_minx, ko_miny, ko_maxx, ko_maxy = ko_poly.bounds
            ko_target_zh, ko_nearby, ko_bbox = _describe_keepout_location_zh(
                keepout,
                ko_poly,
                board,
                index=index,
                keepout_idx=ko_idx,
                total_keepouts=total_keepouts,
            )

            if _keepout_prohibits(keepout, "trace"):
                for trace, seg in index.near("trace", ko_poly, keepout.layer):
                    if not _keepout_matches_layer(keepout.layer, trace.layer):
                        continue
                    half_w = max(float(trace.width_mm) / 2.0, 1e-4)
                    (sx, sy), (ex, ey) = trace.start_mm, trace.end_mm
                    if (
                        max(sx, ex) + half_w < ko_minx
                        or min(sx, ex) - half_w > ko_maxx
                        or max(sy, ey) + half_w < ko_miny
                        or min(sy, ey) - half_w > ko_maxy
                    ):
                        continue
                    trace_geom = seg.buffer(half_w) if seg.length > 0 else seg
                    if ko_poly.intersects(trace_geom):
                        inter = ko_poly.intersection(trace_geom)
                        if not inter.is_empty and (
                            getattr(inter, "area", 0.0) > 1e-8 or getattr(inter, "length", 0.0) > 0
                        ):
                            rep = inter.representative_point()
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            t_subj = _format_trace_subject_zh(
                                trace.net, trace.layer, trace.width_mm
                            )
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Trace on net '{trace.net}' ({trace.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=trace.net or None,
                                    layer=trace.layer or None,
                                    x_mm=float(rep.x),
                                    y_mm=float(rep.y),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=t_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{t_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "trace",
                                        "object_kind_zh": "走线",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "via"):
                for via, _ in index.near("via", ko_poly, keepout.layer):
                    via_spans_layer = (
                        _keepout_matches_layer(keepout.layer, via.start_layer)
                        or _keepout_matches_layer(keepout.layer, via.end_layer)
                        or (via.start_layer != via.end_layer)
                    )
                    if not via_spans_layer:
                        continue
                    radius = max(float(via.pad_mm) / 2.0, float(via.drill_mm) / 2.0, 1e-4)
                    if (
                        via.x_mm + radius < ko_minx
                        or via.x_mm - radius > ko_maxx
                        or via.y_mm + radius < ko_miny
                        or via.y_mm - radius > ko_maxy
                    ):
                        continue
                    via_geom = Point(via.x_mm, via.y_mm).buffer(radius)
                    if ko_poly.intersects(via_geom):
                        inter = ko_poly.intersection(via_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            v_subj = _format_via_subject_zh(
                                via.net, drill_mm=via.drill_mm, pad_mm=via.pad_mm
                            )
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Via on net '{via.net}' at ({via.x_mm:.2f}, "
                                        f"{via.y_mm:.2f}) overlaps keepout '{keepout.reason}'."
                                    ),
                                    net=via.net or None,
                                    layer=keepout.layer or via.start_layer or None,
                                    x_mm=float(via.x_mm),
                                    y_mm=float(via.y_mm),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=v_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{v_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "via",
                                        "object_kind_zh": "过孔",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "pad"):
                for pad, pad_geom in index.near("pad", ko_poly, keepout.layer):
                    pad_matches = (
                        _keepout_matches_layer(keepout.layer, pad.layer)
                        or float(pad.drill_mm) > 0
                        or any(
                            _keepout_matches_layer(keepout.layer, cp.layer)
                            for cp in (pad.copper_polygons or ())
                        )
                    )
                    if not pad_matches:
                        continue
                    if isinstance(pad_geom, Point):
                        hw = max(float(pad.width_mm) / 2.0, 1e-4)
                        hh = max(float(pad.height_mm) / 2.0, 1e-4)
                        pad_geom = box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
                    pminx, pminy, pmaxx, pmaxy = pad_geom.bounds
                    if pmaxx < ko_minx or pminx > ko_maxx or pmaxy < ko_miny or pminy > ko_maxy:
                        continue
                    if ko_poly.intersects(pad_geom):
                        inter = ko_poly.intersection(pad_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            p_subj = _format_pad_subject_zh(pad)
                            pad_nearby = list(ko_nearby)
                            if pad.refdes and pad.refdes not in pad_nearby:
                                pad_nearby.insert(0, pad.refdes)
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Pad {pad.refdes}.{pad.pin} ({pad.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=pad.net or None,
                                    refdes=pad.refdes or None,
                                    layer=pad.layer or None,
                                    x_mm=float(pad.x_mm),
                                    y_mm=float(pad.y_mm),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=p_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{p_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "pad",
                                        "object_kind_zh": "焊盘",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": pad_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "pour"):
                for poly, _ in index.near("pour", ko_poly, keepout.layer):
                    if not _keepout_matches_layer(keepout.layer, poly.layer):
                        continue
                    if len(poly.exterior_mm) < 3:
                        continue
                    xs = [p[0] for p in poly.exterior_mm]
                    ys = [p[1] for p in poly.exterior_mm]
                    if (
                        max(xs) < ko_minx
                        or min(xs) > ko_maxx
                        or max(ys) < ko_miny
                        or min(ys) > ko_maxy
                    ):
                        continue
                    poly_geom = _build_copper_polygon_geom(poly)
                    if poly_geom is None:
                        continue
                    if ko_poly.intersects(poly_geom):
                        inter = ko_poly.intersection(poly_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            rep = inter.representative_point()
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            pour_subj = _format_pour_subject_zh(poly)
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Copper pour on net '{poly.net}' ({poly.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=poly.net or None,
                                    layer=poly.layer or keepout.layer or None,
                                    x_mm=float(rep.x),
                                    y_mm=float(rep.y),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=pour_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{pour_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "pour",
                                        "object_kind_zh": "铺铜",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

    # 6) Required BOM fields & disallowed DNP nets
    bom_rows = bom if bom is not None else _bom_rows_from_board(board)
    if cfg.required_bom_fields:
        for row in bom_rows:
            if bool(row.get("dnp")):
                continue
            refdes = str(row.get("refdes") or "")
            for field_name in cfg.required_bom_fields:
                raw_val = row.get(field_name)
                if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_REQUIRED_BOM_FIELD",
                            severity="error",
                            message=(
                                f"Component '{refdes}' is missing required BOM field "
                                f"'{field_name}'."
                            ),
                            refdes=refdes or None,
                            layer=str(row.get("layer") or "") or None,
                            x_mm=(
                                float(row["x_mm"])
                                if isinstance(row.get("x_mm"), (int, float))
                                else None
                            ),
                            y_mm=(
                                float(row["y_mm"])
                                if isinstance(row.get("y_mm"), (int, float))
                                else None
                            ),
                            measured="",
                            limit=field_name,
                            subject_zh=f"器件 {refdes}" if refdes else "BOM 器件",
                            rule_source_zh=f"S4 项目规则：BOM 必填字段（要求填写 {field_name}）",
                            is_default_rule=False,
                        )
                    )

    if cfg.disallowed_dnp_nets:
        disallowed = set(cfg.disallowed_dnp_nets)
        dnp_rows = {
            str(row.get("refdes")): row
            for row in bom_rows
            if bool(row.get("dnp")) and row.get("refdes")
        }
        if dnp_rows:
            seen_pairs: set[tuple[str, str]] = set()
            for pad in board.pads:
                if pad.refdes in dnp_rows and pad.net in disallowed:
                    pair = (pad.refdes, pad.net)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_DISALLOWED_DNP_NET",
                            severity="error",
                            message=(
                                f"DNP component '{pad.refdes}' is connected to disallowed "
                                f"net '{pad.net}'."
                            ),
                            net=pad.net,
                            refdes=pad.refdes,
                            layer=pad.layer or None,
                            x_mm=float(pad.x_mm),
                            y_mm=float(pad.y_mm),
                            measured="DNP",
                            limit="populated",
                            subject_zh=f"不贴装器件 {pad.refdes}（网络 {pad.net}）",
                            rule_source_zh=(
                                f"S4 项目规则：关键网络禁止挂载不贴装器件（{pad.net}）"
                            ),
                            is_default_rule=False,
                        )
                    )

    violations.sort(
        key=lambda v: (
            str(v.get("rule_id") or ""),
            str(v.get("layer") or ""),
            str(v.get("net") or ""),
            str(v.get("refdes") or ""),
            float(v["x_mm"]) if v.get("x_mm") is not None else 0.0,
            float(v["y_mm"]) if v.get("y_mm") is not None else 0.0,
            str(v.get("message") or ""),
        )
    )
    return violations

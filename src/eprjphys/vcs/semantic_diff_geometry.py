"""Geometry normalization, quantization, and ECN risk classifiers for semantic PCB diff."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from shapely.geometry import Polygon

from eprjphys.core.payload import PREC_MM, quantize_float

SCHEMA_SNAPSHOT_V1: str = "eprjphys/vcs-snapshot/v1"
SCHEMA_DIFF_V1: str = "eprjphys/vcs-diff/v1"

_SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}

_BOM_TRACKED_FIELDS: tuple[str, ...] = (
    "value",
    "footprint",
    "part_class",
    "lcsc_part",
    "manufacturer",
    "mpn",
    "dnp",
)

# Regex patterns for 4-tier ECN risk classification.
_POWER_NET_RE = re.compile(
    r"(?:^|[_\-\s\+])"
    r"(?:vdd|vcc|vbus|vbat|vin|vout|vref|vcore|vsys|avdd|dvdd|pvdd|pwr|power|"
    r"3v3|3\.3v|5v|5v0|12v|24v|1v8|1\.8v|2v5|2\.5v|1v2|1\.2v|0v9|sw|bst|boot)"
    r"(?:$|[_\-\s0-9a-z])",
    re.IGNORECASE,
)
_GROUND_NET_RE = re.compile(
    r"(?:^|[_\-\s])(?:gnd|agnd|dgnd|pgnd|sgnd|vss|avss|dvss|ground|return|chassis)"
    r"(?:$|[_\-\s0-9])",
    re.IGNORECASE,
)
_CRITICAL_SIGNAL_NET_RE = re.compile(
    r"(?:^|[_\-\s])(?:clk|clock|xtal|osc|mclk|sclk|bclk|lrclk|pclk|refclk|"
    r"rst|reset|nrst|rstn|por|en|enable|usb|usbd|dp|dm|d\+|d\-|"
    r"hdmi|eth|rgmii|rmii|mdi|pcie|mipi|dsi|csi|lvds|canh|canl|rs485|"
    r"swd|swdio|swclk|jtag|tck|tms|tdi|tdo|spi_clk|i2c_scl)"
    r"(?:$|[_\-\s0-9])|(?:_p|_n|\+|\-)$",
    re.IGNORECASE,
)

_IC_CONN_PREFIX_RE = re.compile(
    r"^(?:u|ic|j|p|cn|con|x|y|q|m|mod|mcu|fpga|soc|usb|sw|k|t|ps|reg)\d*",
    re.IGNORECASE,
)
_IC_CONN_KEYWORD_RE = re.compile(
    r"(?:ic|mcu|soc|fpga|qfn|bga|lqfp|tqfp|soic|sop|tssop|ssop|dfn|wlcsp|"
    r"connector|header|usb|rj45|fpc|ffc|crystal|osc|regulator|ldo|buck|boost|mosfet)",
    re.IGNORECASE,
)
_ALPHA_PREFIX_RE = re.compile(r"^[A-Za-z]+")
_PASSIVE_PREFIXES: frozenset[str] = frozenset(
    {"R", "C", "L", "D", "FB", "TP", "FID", "H", "MH", "RN", "LED", "F"}
)
_ZERO_TOL_BY_DECIMALS: dict[int, float] = {d: 0.5 * (10.0 ** (-d)) for d in range(7)}


def _q(val: float | int | None, decimals: int = PREC_MM) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        fval = float(val)
        if not math.isfinite(fval):
            return 0.0
        tol = _ZERO_TOL_BY_DECIMALS.get(decimals)
        if tol is None:
            tol = 0.5 * (10.0 ** (-decimals))
        if abs(fval) < tol:
            return 0.0
        rounded = round(fval, decimals)
        return 0.0 if rounded == 0.0 else rounded
    res = quantize_float(val, decimals)
    return 0.0 if res is None else float(res)


def _q_opt(val: float | int | None, decimals: int = PREC_MM) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    return quantize_float(val, decimals)


def _q_pt(pt: Sequence[Any]) -> list[float]:
    # Snapshot coordinates are already quantized. Verify the decimal grid
    # before skipping rounding so arbitrary user-supplied diffs still work.
    return [_coordinate(pt[0]), _coordinate(pt[1])]


def _coordinate(value):
    if type(value) is float and value and abs(value) < 1e7:
        scaled = value * (10 ** PREC_MM)
        if scaled.is_integer() and scaled / (10 ** PREC_MM) == value:
            return value
    return _q(value)


def _bbox_from_points(points: Sequence[Sequence[float]], pad: float = 0.0) -> list[float] | None:
    if not points:
        return None
    p0 = points[0]
    min_x = max_x = float(p0[0])
    min_y = max_y = float(p0[1])
    for p in points[1:]:
        x = float(p[0])
        y = float(p[1])
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        elif y > max_y:
            max_y = y
    return [_q(min_x - pad), _q(min_y - pad), _q(max_x + pad), _q(max_y + pad)]


def _union_bbox(bboxes: Sequence[Sequence[float] | None]) -> list[float] | None:
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf
    found = False
    for b in bboxes:
        if b is None or len(b) != 4:
            continue
        found = True
        x0, y0, x1, y1 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
        if x0 < min_x:
            min_x = x0
        if y0 < min_y:
            min_y = y0
        if x1 > max_x:
            max_x = x1
        if y1 > max_y:
            max_y = y1
    if not found:
        return None
    return [_q(min_x), _q(min_y), _q(max_x), _q(max_y)]


def _bbox_center(bbox: Sequence[float]) -> tuple[float, float]:
    return (0.5 * (float(bbox[0]) + float(bbox[2])), 0.5 * (float(bbox[1]) + float(bbox[3])))


def _bbox_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dx = max(0.0, float(a[0]) - float(b[2]), float(b[0]) - float(a[2]))
    dy = max(0.0, float(a[1]) - float(b[3]), float(b[1]) - float(a[3]))
    return math.hypot(dx, dy)


def _bbox_iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix0 = max(float(a[0]), float(b[0]))
    iy0 = max(float(a[1]), float(b[1]))
    ix1 = min(float(a[2]), float(b[2]))
    iy1 = min(float(a[3]), float(b[3]))
    iw = max(0.0, ix1 - ix0)
    ih = max(0.0, iy1 - iy0)
    inter = iw * ih
    area_a = max(0.0, float(a[2]) - float(a[0])) * max(0.0, float(a[3]) - float(a[1]))
    area_b = max(0.0, float(b[2]) - float(b[0])) * max(0.0, float(b[3]) - float(b[1]))
    union = area_a + area_b - inter
    if union <= 1e-12:
        return 1.0 if _bbox_distance(a, b) <= 1e-6 else 0.0
    return inter / union


def _polygon_area(rings: Sequence[Sequence[Sequence[float]]]) -> float:
    """Compute net area (outer - cutouts) of outline rings in mm^2 using shapely."""
    if not rings:
        return 0.0
    outer_pts = [(float(p[0]), float(p[1])) for p in rings[0]]
    if len(outer_pts) < 3:
        return 0.0
    try:
        poly = Polygon(outer_pts)
        area = abs(float(poly.area))
        for hole in rings[1:]:
            if len(hole) >= 3:
                hpoly = Polygon([(float(p[0]), float(p[1])) for p in hole])
                area = max(0.0, area - abs(float(hpoly.area)))
        return area
    except Exception:
        return 0.0


def _angle_delta_deg(base_deg: float, head_deg: float) -> float:
    diff = (float(head_deg) - float(base_deg) + 180.0) % 360.0 - 180.0
    if abs(diff + 180.0) < 1e-9:
        diff = 180.0
    return _q(diff, 2)


def _norm_str(val: Any) -> str:
    if val is None:
        return ""
    return val.strip() if isinstance(val, str) else str(val).strip()


def _norm_net(net: Any) -> str:
    return _norm_str(net)


def _is_power_or_gnd_net(net: str) -> bool:
    if not net:
        return False
    return bool(_POWER_NET_RE.search(net) or _GROUND_NET_RE.search(net))


def _is_critical_net(net: str) -> bool:
    if not net:
        return False
    return bool(
        _POWER_NET_RE.search(net)
        or _GROUND_NET_RE.search(net)
        or _CRITICAL_SIGNAL_NET_RE.search(net)
    )


def _is_ic_or_connector(refdes: str, part_class: str = "", footprint: str = "") -> bool:
    ref = _norm_str(refdes)
    if ref and _IC_CONN_PREFIX_RE.match(ref):
        prefix = _ALPHA_PREFIX_RE.match(ref)
        if prefix and prefix.group(0).upper() not in _PASSIVE_PREFIXES:
            return True
    combined = f"{part_class} {footprint}".strip()
    return bool(combined and _IC_CONN_KEYWORD_RE.search(combined))


def _is_side_flip(base_layer: str, head_layer: str) -> bool:
    b = _norm_str(base_layer).lower()
    h = _norm_str(head_layer).lower()
    return bool(b and h and b != h)


def _via_layer_bucket(via: Mapping[str, Any]) -> str:
    layers = via.get("layers")
    if isinstance(layers, (list, tuple)) and len(layers) == 1 and layers[0]:
        return str(layers[0])
    start = _norm_str(via.get("start_layer"))
    end = _norm_str(via.get("end_layer"))
    if start and end and start == end:
        return start
    return "Multi-Layer"


def _normalize_bom_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "refdes": _norm_str(item.get("refdes")),
        "value": _norm_str(item.get("value")),
        "footprint": _norm_str(item.get("footprint")),
        "part_class": _norm_str(item.get("part_class")),
        "lcsc_part": _norm_str(item.get("lcsc_part")),
        "manufacturer": _norm_str(item.get("manufacturer")),
        "mpn": _norm_str(item.get("mpn")),
        "dnp": bool(item.get("dnp", False)),
        "x_mm": _q(item.get("x_mm", 0.0)),
        "y_mm": _q(item.get("y_mm", 0.0)),
        "rotation_deg": _q(item.get("rotation_deg", item.get("angle_deg", 0.0)), 2),
        "layer": _norm_str(item.get("layer")),
    }


def _normalize_trace(tr: Mapping[str, Any]) -> dict[str, Any]:
    raw_pts = tr.get("points") or []
    pts = [_q_pt(p) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(pts) == 2 and pts[1] < pts[0]:
        pts = [pts[1], pts[0]]
    width = _q(tr.get("width_mm", 0.0))
    bbox = _bbox_from_points(pts, pad=max(width * 0.5, 0.05)) or [0.0, 0.0, 0.0, 0.0]
    return {
        "id": _norm_str(tr.get("id")),
        "net": _norm_net(tr.get("net")),
        "layer": _norm_str(tr.get("layer")) or "TopLayer",
        "width_mm": width,
        "points": pts,
        "bbox_mm": bbox,
    }


def _normalize_via(via: Mapping[str, Any]) -> dict[str, Any]:
    x = _q(via.get("x_mm", 0.0))
    y = _q(via.get("y_mm", 0.0))
    drill = _q(via.get("drill_mm", 0.0))
    outer = _q(via.get("outer_mm", via.get("pad_mm", max(drill, 0.2))))
    raw_layers = via.get("layers")
    if isinstance(raw_layers, (list, tuple)) and raw_layers:
        layers = sorted({_norm_str(lyr) for lyr in raw_layers if _norm_str(lyr)})
    else:
        s = _norm_str(via.get("start_layer"))
        e = _norm_str(via.get("end_layer"))
        layers = sorted({lyr for lyr in (s, e) if lyr})
    r = max(outer * 0.5, 0.1)
    return {
        "id": _norm_str(via.get("id")),
        "net": _norm_net(via.get("net")),
        "x_mm": x,
        "y_mm": y,
        "drill_mm": drill,
        "outer_mm": outer,
        "layers": layers,
        "layer": _via_layer_bucket({"layers": layers}),
        "bbox_mm": [_q(x - r), _q(y - r), _q(x + r), _q(y + r)],
    }


def _normalize_pad_polygons(raw_polys: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_polys, (list, tuple)):
        return []
    polys: list[dict[str, Any]] = []
    for raw_poly in raw_polys:
        if not isinstance(raw_poly, Mapping):
            continue
        raw_pts = raw_poly.get("points") or raw_poly.get("exterior_mm") or []
        if not isinstance(raw_pts, (list, tuple)):
            continue
        pts = [_q_pt(p) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        if not pts:
            continue
        raw_holes = raw_poly.get("holes") or raw_poly.get("holes_mm") or []
        holes: list[list[list[float]]] = []
        if isinstance(raw_holes, (list, tuple)):
            for raw_hole in raw_holes:
                if not isinstance(raw_hole, (list, tuple)):
                    continue
                h_pts = [
                    _q_pt(p) for p in raw_hole if isinstance(p, (list, tuple)) and len(p) >= 2
                ]
                if h_pts:
                    holes.append(h_pts)
        holes.sort()
        entry: dict[str, Any] = {"points": pts}
        if holes:
            entry["holes"] = holes
        polys.append(entry)
    polys.sort(key=lambda item: (item["points"], item.get("holes", [])))
    return polys


def _normalize_pad(pad: Mapping[str, Any]) -> dict[str, Any]:
    x = _q(pad.get("x_mm", 0.0))
    y = _q(pad.get("y_mm", 0.0))
    w = _q(pad.get("w_mm", pad.get("width_mm", 0.2)))
    h = _q(pad.get("h_mm", pad.get("height_mm", 0.2)))
    drill = _q(pad.get("drill_mm", 0.0))
    plated_raw = pad.get("plated", True)
    plated = True if plated_raw is None else bool(plated_raw)
    copper_polygons = _normalize_pad_polygons(pad.get("copper_polygons"))
    hw = max(w * 0.5, 0.05)
    hh = max(h * 0.5, 0.05)
    return {
        "id": _norm_str(pad.get("id")),
        "refdes": _norm_str(pad.get("refdes")),
        "pin": _norm_str(pad.get("pin")),
        "net": _norm_net(pad.get("net")),
        "layer": _norm_str(pad.get("layer")) or "TopLayer",
        "x_mm": x,
        "y_mm": y,
        "w_mm": w,
        "h_mm": h,
        "drill_mm": drill,
        "plated": plated,
        "copper_polygons": copper_polygons,
        "bbox_mm": [_q(x - hw), _q(y - hh), _q(x + hw), _q(y + hh)],
    }


def _normalize_pour(pour: Mapping[str, Any]) -> dict[str, Any]:
    raw_pts = pour.get("points") or pour.get("exterior_mm") or []
    pts = [_q_pt(p) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    bbox = pour.get("bbox_mm")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        norm_bbox = [_q(bbox[0]), _q(bbox[1]), _q(bbox[2]), _q(bbox[3])]
    else:
        norm_bbox = _bbox_from_points(pts) or [0.0, 0.0, 0.0, 0.0]
    return {
        "id": _norm_str(pour.get("id")),
        "net": _norm_net(pour.get("net")),
        "layer": _norm_str(pour.get("layer")) or "TopLayer",
        "points": pts,
        "bbox_mm": norm_bbox,
    }


def _normalize_keepout(ko: Mapping[str, Any]) -> dict[str, Any]:
    raw_pts = ko.get("points") or ko.get("exterior_mm") or []
    pts = [_q_pt(p) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    bbox = _bbox_from_points(pts) or [0.0, 0.0, 0.0, 0.0]
    return {
        "id": _norm_str(ko.get("id")),
        "layer": _norm_str(ko.get("layer")) or "Multi-Layer",
        "points": pts,
        "bbox_mm": bbox,
    }


def _normalize_outline(raw_outline: Any) -> list[list[list[float]]]:
    if not isinstance(raw_outline, (list, tuple)):
        return []
    rings: list[list[list[float]]] = []
    for ring in raw_outline:
        if not isinstance(ring, (list, tuple)):
            continue
        pts = [_q_pt(p) for p in ring if isinstance(p, (list, tuple)) and len(p) >= 2]
        if pts:
            rings.append(pts)
    return rings


def _component_bboxes(
    bom: Sequence[dict[str, Any]],
    pads: Sequence[dict[str, Any]],
) -> dict[str, list[float]]:
    pad_boxes: dict[str, list[list[float]]] = {}
    for pad in pads:
        if pad["refdes"]:
            pad_boxes.setdefault(pad["refdes"], []).append(pad["bbox_mm"])
    out: dict[str, list[float]] = {}
    for comp in bom:
        ref = comp["refdes"]
        if not ref:
            continue
        if ref in pad_boxes:
            ub = _union_bbox(pad_boxes[ref])
            if ub is not None:
                out[ref] = [_q(ub[0] - 0.3), _q(ub[1] - 0.3), _q(ub[2] + 0.3), _q(ub[3] + 0.3)]
                continue
        x, y = comp["x_mm"], comp["y_mm"]
        out[ref] = [_q(x - 0.8), _q(y - 0.8), _q(x + 0.8), _q(y + 0.8)]
    return out


def _normalize_geometry(
    snapshot: Mapping[str, Any],
    bom: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    geom = snapshot.get("geometry")
    geom_map: Mapping[str, Any] = geom if isinstance(geom, Mapping) else {}
    outline = _normalize_outline(geom_map.get("outline"))
    traces = [_normalize_trace(t) for t in (geom_map.get("traces") or []) if isinstance(t, Mapping)]
    vias = [_normalize_via(v) for v in (geom_map.get("vias") or []) if isinstance(v, Mapping)]
    pads = [_normalize_pad(p) for p in (geom_map.get("pads") or []) if isinstance(p, Mapping)]
    pours = [_normalize_pour(p) for p in (geom_map.get("pours") or []) if isinstance(p, Mapping)]
    keepouts = [
        _normalize_keepout(k) for k in (geom_map.get("keepouts") or []) if isinstance(k, Mapping)
    ]
    comp_boxes = _component_bboxes(bom, pads)
    components = [
        {
            "refdes": c["refdes"],
            "value": c["value"],
            "footprint": c["footprint"],
            "layer": c["layer"],
            "x_mm": c["x_mm"],
            "y_mm": c["y_mm"],
            "rotation_deg": c["rotation_deg"],
            "dnp": c["dnp"],
            "bbox_mm": comp_boxes.get(
                c["refdes"],
                [
                    _q(c["x_mm"] - 0.8),
                    _q(c["y_mm"] - 0.8),
                    _q(c["x_mm"] + 0.8),
                    _q(c["y_mm"] + 0.8),
                ],
            ),
        }
        for c in bom
        if c["refdes"]
    ]
    return {
        "outline": outline,
        "traces": traces,
        "vias": vias,
        "pads": pads,
        "pours": pours,
        "keepouts": keepouts,
        "components": components,
    }


def _extract_meta(snapshot: Mapping[str, Any], geom: Mapping[str, Any]) -> dict[str, Any]:
    bm = snapshot.get("board_meta")
    bm_map: Mapping[str, Any] = bm if isinstance(bm, Mapping) else {}
    bbox = bm_map.get("bbox_mm")
    if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
        all_boxes: list[list[float]] = []
        for ring in geom.get("outline") or []:
            rb = _bbox_from_points(ring)
            if rb:
                all_boxes.append(rb)
        for kind in ("traces", "vias", "pads", "pours", "keepouts", "components"):
            for item in geom.get(kind) or []:
                if isinstance(item, Mapping) and item.get("bbox_mm"):
                    all_boxes.append(list(item["bbox_mm"]))
        bbox = _union_bbox(all_boxes) or [0.0, 0.0, 0.0, 0.0]
    else:
        bbox = [_q(bbox[0]), _q(bbox[1]), _q(bbox[2]), _q(bbox[3])]

    return {
        "name": _norm_str(bm_map.get("name")) or _norm_str(snapshot.get("source_path")),
        "source_path": _norm_str(snapshot.get("source_path")),
        "source_format": _norm_str(snapshot.get("source_format")),
        "source_sha256": _norm_str(snapshot.get("source_sha256")),
        "canonical_sha256": _norm_str(snapshot.get("canonical_sha256")),
        "layer_count": int(bm_map.get("layer_count") or 0),
        "bbox_mm": bbox,
        "width_mm": _q(bm_map.get("width_mm", bbox[2] - bbox[0])),
        "height_mm": _q(bm_map.get("height_mm", bbox[3] - bbox[1])),
    }


def _normalize_stackup(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = snapshot.get("stackup")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        t_mm = item.get("thickness_mm")
        if t_mm is None and item.get("thickness_m") is not None:
            t_mm = float(item["thickness_m"]) * 1000.0
        er = item.get("er", item.get("permittivity"))
        out.append(
            {
                "name": _norm_str(item.get("name")),
                "kind": _norm_str(item.get("kind")),
                "thickness_mm": _q_opt(t_mm, 4),
                "copper_oz": _q_opt(item.get("copper_oz"), 3),
                "er": _q_opt(er, 3),
            }
        )
    return out


__all__ = [
    "SCHEMA_DIFF_V1",
    "SCHEMA_SNAPSHOT_V1",
    "_BOM_TRACKED_FIELDS",
    "_CRITICAL_SIGNAL_NET_RE",
    "_GROUND_NET_RE",
    "_IC_CONN_KEYWORD_RE",
    "_IC_CONN_PREFIX_RE",
    "_POWER_NET_RE",
    "_SEVERITY_RANK",
    "_angle_delta_deg",
    "_bbox_center",
    "_bbox_distance",
    "_bbox_from_points",
    "_bbox_iou",
    "_component_bboxes",
    "_extract_meta",
    "_is_critical_net",
    "_is_ic_or_connector",
    "_is_power_or_gnd_net",
    "_is_side_flip",
    "_norm_net",
    "_norm_str",
    "_normalize_bom_item",
    "_normalize_geometry",
    "_normalize_keepout",
    "_normalize_outline",
    "_normalize_pad",
    "_normalize_pour",
    "_normalize_stackup",
    "_normalize_trace",
    "_normalize_via",
    "_polygon_area",
    "_q",
    "_q_opt",
    "_q_pt",
    "_union_bbox",
    "_via_layer_bucket",
]

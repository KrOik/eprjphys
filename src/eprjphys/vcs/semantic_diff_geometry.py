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
_COORD_SCALE: float = float(10**PREC_MM)
_COORD_LIMIT: float = 1e7 * _COORD_SCALE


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


def _coordinate(value: Any) -> float:
    if type(value) is float:
        if not value:
            return 0.0
        scaled = value * _COORD_SCALE
        if (
            -_COORD_LIMIT < scaled < _COORD_LIMIT
            and scaled.is_integer()
            and scaled / _COORD_SCALE == value
        ):
            return value
    return _q(value)


def _normalize_points(raw_pts: Sequence[Any]) -> list[list[float]]:
    scale = _COORD_SCALE
    limit = _COORD_LIMIT
    pts: list[list[float]] = []
    append = pts.append
    for p in raw_pts:
        if type(p) is list and len(p) == 2:
            x, y = p
            if type(x) is float and type(y) is float:
                if not x:
                    qx = 0.0
                else:
                    sx = x * scale
                    qx = (
                        x
                        if (-limit < sx < limit and sx.is_integer() and sx / scale == x)
                        else _q(x)
                    )
                if not y:
                    qy = 0.0
                else:
                    sy = y * scale
                    qy = (
                        y
                        if (-limit < sy < limit and sy.is_integer() and sy / scale == y)
                        else _q(y)
                    )
                append([qx, qy])
                continue
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            append(_q_pt(p))
    return pts


def _normalize_bbox4(bbox: Sequence[Any]) -> list[float]:
    scale = _COORD_SCALE
    limit = _COORD_LIMIT
    x0, y0, x1, y1 = bbox
    if type(x0) is float and type(y0) is float and type(x1) is float and type(y1) is float:
        if not x0:
            qx0 = 0.0
        else:
            sx0 = x0 * scale
            qx0 = (
                x0
                if (-limit < sx0 < limit and sx0.is_integer() and sx0 / scale == x0)
                else _q(x0)
            )
        if not y0:
            qy0 = 0.0
        else:
            sy0 = y0 * scale
            qy0 = (
                y0
                if (-limit < sy0 < limit and sy0.is_integer() and sy0 / scale == y0)
                else _q(y0)
            )
        if not x1:
            qx1 = 0.0
        else:
            sx1 = x1 * scale
            qx1 = (
                x1
                if (-limit < sx1 < limit and sx1.is_integer() and sx1 / scale == x1)
                else _q(x1)
            )
        if not y1:
            qy1 = 0.0
        else:
            sy1 = y1 * scale
            qy1 = (
                y1
                if (-limit < sy1 < limit and sy1.is_integer() and sy1 / scale == y1)
                else _q(y1)
            )
        return [qx0, qy0, qx1, qy1]
    return [_q(x0), _q(y0), _q(x1), _q(y1)]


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
    raw_pts = tr.get("points") or ()
    pts = _normalize_points(raw_pts)
    if len(pts) == 2 and pts[1] < pts[0]:
        pts = [pts[1], pts[0]]
    width = _coordinate(tr.get("width_mm", 0.0))
    bbox = _bbox_from_points(pts, pad=max(width * 0.5, 0.05)) or [0.0, 0.0, 0.0, 0.0]
    raw_id = tr.get("id")
    raw_net = tr.get("net")
    raw_layer = tr.get("layer")
    return {
        "id": raw_id.strip() if type(raw_id) is str else _norm_str(raw_id),
        "net": raw_net.strip() if type(raw_net) is str else _norm_net(raw_net),
        "layer": (raw_layer.strip() if type(raw_layer) is str else _norm_str(raw_layer))
        or "TopLayer",
        "width_mm": width,
        "points": pts,
        "bbox_mm": bbox,
    }


def _stackup_copper_order(snapshot: Mapping[str, Any]) -> list[str]:
    """Return ordered, deduplicated copper layer names from a snapshot's stackup."""
    out: list[str] = []
    seen: set[str] = set()
    for item in _normalize_stackup(snapshot):
        name = item.get("name") or ""
        if item.get("kind") == "copper" and name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def normalize_via_layers(
    *,
    layers: Sequence[Any] | None = None,
    start_layer: Any = None,
    end_layer: Any = None,
    copper_order: Sequence[str] | None = None,
) -> list[str]:
    """Normalize via layer endpoints or layer lists into an ordered full copper span.

    When `copper_order` is supplied and contains all referenced layers, expands the
    contiguous copper span `[min_idx .. max_idx]` in stackup order. Otherwise falls
    back safely to a deduplicated, deterministically sorted list without raising.
    """
    raw: list[str] = []
    if isinstance(layers, (list, tuple)) and layers:
        for lyr in layers:
            norm = _norm_str(lyr)
            if norm and norm not in raw:
                raw.append(norm)
    else:
        for lyr in (start_layer, end_layer):
            norm = _norm_str(lyr)
            if norm and norm not in raw:
                raw.append(norm)

    if not raw:
        return []

    if copper_order:
        order_list: list[str] = []
        order_idx: dict[str, int] = {}
        for lyr in copper_order:
            norm = _norm_str(lyr)
            if norm and norm not in order_idx:
                order_idx[norm] = len(order_list)
                order_list.append(norm)
        if order_list and all(lyr in order_idx for lyr in raw):
            indices = [order_idx[lyr] for lyr in raw]
            lo, hi = min(indices), max(indices)
            return order_list[lo : hi + 1]

    return sorted(raw)


def _normalize_via(
    via: Mapping[str, Any],
    *,
    copper_order: Sequence[str] | None = None,
) -> dict[str, Any]:
    x = _q(via.get("x_mm", 0.0))
    y = _q(via.get("y_mm", 0.0))
    drill = _q(via.get("drill_mm", 0.0))
    outer = _q(via.get("outer_mm", via.get("pad_mm", max(drill, 0.2))))
    layers = normalize_via_layers(
        layers=via.get("layers"),
        start_layer=via.get("start_layer"),
        end_layer=via.get("end_layer"),
        copper_order=copper_order,
    )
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
    raw_pts = pour.get("points") or pour.get("exterior_mm") or ()
    pts = _normalize_points(raw_pts)
    bbox = pour.get("bbox_mm")
    if (type(bbox) is list or type(bbox) is tuple) and len(bbox) == 4:
        norm_bbox = _normalize_bbox4(bbox)
    else:
        norm_bbox = _bbox_from_points(pts) or [0.0, 0.0, 0.0, 0.0]
    raw_id = pour.get("id")
    raw_net = pour.get("net")
    raw_layer = pour.get("layer")
    return {
        "id": raw_id.strip() if type(raw_id) is str else _norm_str(raw_id),
        "net": raw_net.strip() if type(raw_net) is str else _norm_net(raw_net),
        "layer": (raw_layer.strip() if type(raw_layer) is str else _norm_str(raw_layer))
        or "TopLayer",
        "points": pts,
        "bbox_mm": norm_bbox,
    }


def _normalize_keepout(ko: Mapping[str, Any]) -> dict[str, Any]:
    raw_pts = ko.get("points") or ko.get("exterior_mm") or ()
    pts = _normalize_points(raw_pts)
    bbox = _bbox_from_points(pts) or [0.0, 0.0, 0.0, 0.0]
    raw_id = ko.get("id")
    raw_layer = ko.get("layer")
    return {
        "id": raw_id.strip() if type(raw_id) is str else _norm_str(raw_id),
        "layer": (raw_layer.strip() if type(raw_layer) is str else _norm_str(raw_layer))
        or "Multi-Layer",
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
        pts = _normalize_points(ring)
        if pts:
            rings.append(pts)
    return rings


def _component_instance_bboxes(
    bom: Sequence[dict[str, Any]],
    pads: Sequence[dict[str, Any]],
) -> list[list[float]]:
    """Compute an independent `bbox_mm` for each component instance in `bom`.

    Single-instance `refdes` values follow the O(N) fast path; duplicate `refdes`
    instances partition pads by layer affinity and spatial proximity so distinct
    physical instances do not overwrite or merge each other's bounding boxes.
    """
    comp_indices_by_ref: dict[str, list[int]] = {}
    for idx, comp in enumerate(bom):
        ref = comp["refdes"]
        if ref:
            comp_indices_by_ref.setdefault(ref, []).append(idx)

    pads_by_ref: dict[str, list[dict[str, Any]]] = {}
    for pad in pads:
        ref = pad["refdes"]
        if ref and ref in comp_indices_by_ref:
            pads_by_ref.setdefault(ref, []).append(pad)

    boxes: list[list[float]] = [
        [
            _q(comp["x_mm"] - 0.8),
            _q(comp["y_mm"] - 0.8),
            _q(comp["x_mm"] + 0.8),
            _q(comp["y_mm"] + 0.8),
        ]
        for comp in bom
    ]

    for ref, indices in comp_indices_by_ref.items():
        ref_pads = pads_by_ref.get(ref)
        if not ref_pads:
            continue
        if len(indices) == 1:
            ub = _union_bbox([p["bbox_mm"] for p in ref_pads])
            if ub is not None:
                boxes[indices[0]] = [
                    _q(ub[0] - 0.3),
                    _q(ub[1] - 0.3),
                    _q(ub[2] + 0.3),
                    _q(ub[3] + 0.3),
                ]
            continue

        assigned: dict[int, list[list[float]]] = {idx: [] for idx in indices}
        for pad in ref_pads:
            px, py = pad["x_mm"], pad["y_mm"]
            pad_layer = pad.get("layer") or ""
            best_idx = min(
                indices,
                key=lambda ci: (
                    0
                    if (
                        not pad_layer
                        or pad_layer == "Multi-Layer"
                        or not bom[ci]["layer"]
                        or pad_layer == bom[ci]["layer"]
                    )
                    else 1,
                    math.hypot(px - bom[ci]["x_mm"], py - bom[ci]["y_mm"]),
                    ci,
                ),
            )
            assigned[best_idx].append(pad["bbox_mm"])

        for ci in indices:
            if assigned[ci]:
                ub = _union_bbox(assigned[ci])
                if ub is not None:
                    boxes[ci] = [
                        _q(ub[0] - 0.3),
                        _q(ub[1] - 0.3),
                        _q(ub[2] + 0.3),
                        _q(ub[3] + 0.3),
                    ]
    return boxes


def _component_bboxes(
    bom: Sequence[dict[str, Any]],
    pads: Sequence[dict[str, Any]],
) -> dict[str, list[float]]:
    instance_boxes = _component_instance_bboxes(bom, pads)
    out: dict[str, list[float]] = {}
    for comp, box in zip(bom, instance_boxes, strict=True):
        ref = comp["refdes"]
        if ref:
            out[ref] = box
    return out


def _normalize_geometry(
    snapshot: Mapping[str, Any],
    bom: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    geom = snapshot.get("geometry")
    geom_map: Mapping[str, Any] = geom if (type(geom) is dict or isinstance(geom, Mapping)) else {}
    copper_order = _stackup_copper_order(snapshot)
    outline = _normalize_outline(geom_map.get("outline"))
    traces = [
        _normalize_trace(t)
        for t in (geom_map.get("traces") or ())
        if type(t) is dict or isinstance(t, Mapping)
    ]
    vias = [
        _normalize_via(v, copper_order=copper_order)
        for v in (geom_map.get("vias") or ())
        if type(v) is dict or isinstance(v, Mapping)
    ]
    pads = [
        _normalize_pad(p)
        for p in (geom_map.get("pads") or ())
        if type(p) is dict or isinstance(p, Mapping)
    ]
    pours = [
        _normalize_pour(p)
        for p in (geom_map.get("pours") or ())
        if type(p) is dict or isinstance(p, Mapping)
    ]
    keepouts = [
        _normalize_keepout(k)
        for k in (geom_map.get("keepouts") or ())
        if type(k) is dict or isinstance(k, Mapping)
    ]
    instance_boxes = _component_instance_bboxes(bom, pads)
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
            "bbox_mm": instance_boxes[idx],
        }
        for idx, c in enumerate(bom)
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
    "_component_instance_bboxes",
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
    "_stackup_copper_order",
    "_union_bbox",
    "_via_layer_bucket",
    "normalize_via_layers",
]

"""Semantic hardware PCB diff engine, 4-tier ECN risk classifier, and physics attribution.

Consumes canonical `eprjphys/vcs-snapshot/v1` snapshots (or `BoardGeometry` objects / board
files via lazy fallback) and produces deterministic, low-noise structural diffs across:
- BOM & component attributes (value, footprint, LCSC/MPN/manufacturer, DNP)
- Placement & side flips (dx, dy, distance, rotation delta)
- Netlist & pin-to-net reassignments
- Stackup & board outline area deltas
- Per-layer copper geometry (traces, vias, pads, pours, keepouts) with bounding boxes
- 4-tier ECN risk classification (`critical`, `high`, `medium`, `low`)
- Physics-attributed regression cause-and-effect joins with `report.board_diff`

Layering: imports ONLY `eprjphys.core`, `eprjphys.adapters` (lazy), `eprjphys.report` (optional).
Never imports `server`, `mcp`, or `cli`. Zero third-party dependencies beyond existing core deps.
"""

from __future__ import annotations

import csv
import importlib.metadata
import io
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import PREC_MM, PREC_MV, PREC_TEMP_C, quantize_float
from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    encode_zero_width_token,
    strip_text_watermark,
    weave_text_watermark,
)

_DEFAULT_BUILD_STAMP: str = "0.4.0"


def _resolve_build_stamp() -> str:
    try:
        ver = importlib.metadata.version("eprjphys").strip()
        if ver:
            return ver
    except Exception:
        pass
    return _DEFAULT_BUILD_STAMP


def _build_ecn_watermark_payload(*, surface: str) -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface=surface,
        carrier="unicode_zw",
        install_fp=install_fp,
        build_stamp=_resolve_build_stamp(),
    )

__all__ = [
    "SCHEMA_DIFF_V1",
    "SCHEMA_SNAPSHOT_V1",
    "attach_physics_diff",
    "compute_semantic_diff",
    "compute_semantic_diff_from_files",
    "render_ecn_csv",
    "render_ecn_markdown",
    "snapshot_from_board_geometry",
    "to_ai_summary",
]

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


# ---------------------------------------------------------------------------
# Numeric & geometry helpers
# ---------------------------------------------------------------------------
def _q(val: float | int | None, decimals: int = PREC_MM) -> float:
    res = quantize_float(val, decimals)
    return 0.0 if res is None else float(res)


def _q_opt(val: float | int | None, decimals: int = PREC_MM) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    return quantize_float(val, decimals)


def _q_pt(pt: Sequence[Any]) -> list[float]:
    return [_q(pt[0]), _q(pt[1])]


def _bbox_from_points(points: Sequence[Sequence[float]], pad: float = 0.0) -> list[float] | None:
    if not points:
        return None
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [
        _q(min(xs) - pad),
        _q(min(ys) - pad),
        _q(max(xs) + pad),
        _q(max(ys) + pad),
    ]


def _union_bbox(bboxes: Sequence[Sequence[float] | None]) -> list[float] | None:
    valid = [b for b in bboxes if b is not None and len(b) == 4]
    if not valid:
        return None
    return [
        _q(min(float(b[0]) for b in valid)),
        _q(min(float(b[1]) for b in valid)),
        _q(max(float(b[2]) for b in valid)),
        _q(max(float(b[3]) for b in valid)),
    ]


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
    return str(val).strip()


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
        # Avoid matching plain passives R/C/L/D/FB/TP/FID/H/MH.
        prefix = re.match(r"^[A-Za-z]+", ref)
        if prefix:
            p = prefix.group(0).upper()
            if p not in {"R", "C", "L", "D", "FB", "TP", "FID", "H", "MH", "RN", "LED", "F"}:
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


# ---------------------------------------------------------------------------
# Snapshot builder fallback from BoardGeometry
# ---------------------------------------------------------------------------
def snapshot_from_board_geometry(
    board: BoardGeometry,
    source_path: str = "",
) -> dict[str, Any]:
    """Convert a `BoardGeometry` IR object into canonical `eprjphys/vcs-snapshot/v1`."""
    source_basename = Path(source_path).name if source_path else ""

    stackup_rows: list[dict[str, Any]] = []
    for layer in board.ordered_stackup():
        thickness_mm = _q(layer.thickness_m * 1000.0, 4)
        copper_oz = (
            _q(layer.thickness_m / 34.798e-6, 3) if layer.kind == "copper" else None
        )
        stackup_rows.append(
            {
                "name": layer.name,
                "kind": layer.kind,
                "thickness_mm": thickness_mm,
                "copper_oz": copper_oz,
                "er": _q_opt(layer.permittivity, 3),
            }
        )

    bom_rows: list[dict[str, Any]] = []
    for comp in sorted(board.components, key=lambda c: (c.refdes, c.component_id)):
        bom_rows.append(
            {
                "refdes": comp.refdes,
                "value": comp.value,
                "footprint": comp.footprint,
                "part_class": comp.part_class,
                "lcsc_part": "",
                "manufacturer": "",
                "mpn": "",
                "dnp": False,
                "x_mm": _q(comp.x_mm),
                "y_mm": _q(comp.y_mm),
                "rotation_deg": _q(comp.angle_deg, 2),
                "layer": comp.layer,
            }
        )

    net_pins: dict[str, set[str]] = {}
    pads_out: list[dict[str, Any]] = []
    sorted_pads = sorted(
        board.pads,
        key=lambda p: (
            p.refdes,
            p.pin,
            p.layer,
            _q(p.x_mm),
            _q(p.y_mm),
            p.net,
        ),
    )
    for idx, pad in enumerate(sorted_pads, start=1):
        px = _q(pad.x_mm)
        py = _q(pad.y_mm)
        pw = _q(pad.width_mm)
        ph = _q(pad.height_mm)
        pad_id = f"{pad.refdes}.{pad.pin}" if pad.refdes and pad.pin else f"PAD-{idx:04d}"
        pads_out.append(
            {
                "id": pad_id,
                "refdes": pad.refdes,
                "pin": pad.pin,
                "net": pad.net,
                "layer": pad.layer,
                "x_mm": px,
                "y_mm": py,
                "w_mm": pw,
                "h_mm": ph,
            }
        )
        if pad.net:
            net_pins.setdefault(pad.net, set()).add(pad_id)

    netlist = {net: sorted(pins) for net, pins in sorted(net_pins.items())}

    outline_rings: list[list[list[float]]] = []
    if board.outline and board.outline.exterior_mm:
        outline_rings.append([_q_pt(pt) for pt in board.outline.exterior_mm])
        for hole in board.outline.cutouts_mm:
            if hole:
                outline_rings.append([_q_pt(pt) for pt in hole])

    traces_out: list[dict[str, Any]] = []
    sorted_traces = sorted(
        board.traces,
        key=lambda t: (
            t.layer,
            t.net,
            _q(t.width_mm),
            min(_q_pt(t.start_mm), _q_pt(t.end_mm)),
            max(_q_pt(t.start_mm), _q_pt(t.end_mm)),
        ),
    )
    for idx, tr in enumerate(sorted_traces, start=1):
        p0 = _q_pt(tr.start_mm)
        p1 = _q_pt(tr.end_mm)
        if p1 < p0:
            p0, p1 = p1, p0
        traces_out.append(
            {
                "id": f"T{idx:05d}",
                "net": tr.net,
                "layer": tr.layer,
                "width_mm": _q(tr.width_mm),
                "points": [p0, p1],
            }
        )

    vias_out: list[dict[str, Any]] = []
    sorted_vias = sorted(
        board.vias,
        key=lambda v: (
            v.net,
            _q(v.x_mm),
            _q(v.y_mm),
            _q(v.drill_mm),
            _q(v.pad_mm),
            v.start_layer,
            v.end_layer,
        ),
    )
    for idx, via in enumerate(sorted_vias, start=1):
        layers = (
            [via.start_layer, via.end_layer]
            if via.start_layer != via.end_layer
            else [via.start_layer]
        )
        vias_out.append(
            {
                "id": f"V{idx:05d}",
                "net": via.net,
                "x_mm": _q(via.x_mm),
                "y_mm": _q(via.y_mm),
                "drill_mm": _q(via.drill_mm),
                "outer_mm": _q(via.pad_mm),
                "layers": [lyr for lyr in layers if lyr],
            }
        )

    pours_out: list[dict[str, Any]] = []
    seen_pours: set[tuple[str, str, tuple[tuple[float, float], ...]]] = set()
    raw_pours: list[tuple[str, str, str, tuple[tuple[float, float], ...]]] = []
    for pr in board.pours:
        pts = tuple((_q(p[0]), _q(p[1])) for p in pr.exterior_mm)
        raw_pours.append((pr.pour_id or "", pr.net, pr.layer, pts))
    for poly in board.polygons:
        pts = tuple((_q(p[0]), _q(p[1])) for p in poly.exterior_mm)
        raw_pours.append(("", poly.net, poly.layer, pts))
    raw_pours.sort(key=lambda item: (item[2], item[1], item[3]))
    for idx, (pid, net, layer, pts) in enumerate(raw_pours, start=1):
        sig = (layer, net, pts)
        if not pts or sig in seen_pours:
            continue
        seen_pours.add(sig)
        pts_list = [[p[0], p[1]] for p in pts]
        pours_out.append(
            {
                "id": pid or f"P{idx:05d}",
                "net": net,
                "layer": layer,
                "bbox_mm": _bbox_from_points(pts_list) or [0.0, 0.0, 0.0, 0.0],
                "points": pts_list,
            }
        )

    keepouts_out: list[dict[str, Any]] = []
    sorted_keepouts = sorted(
        board.keepouts,
        key=lambda k: (k.layer, tuple((_q(p[0]), _q(p[1])) for p in k.exterior_mm)),
    )
    for idx, ko in enumerate(sorted_keepouts, start=1):
        pts_list = [_q_pt(pt) for pt in ko.exterior_mm]
        if not pts_list:
            continue
        keepouts_out.append(
            {
                "id": f"K{idx:05d}",
                "layer": ko.layer,
                "points": pts_list,
            }
        )

    raw_bbox = board.bounding_box_mm()
    if raw_bbox is not None:
        bbox = [_q(raw_bbox[0]), _q(raw_bbox[1]), _q(raw_bbox[2]), _q(raw_bbox[3])]
        width_mm = _q(bbox[2] - bbox[0])
        height_mm = _q(bbox[3] - bbox[1])
    else:
        bbox = [0.0, 0.0, 0.0, 0.0]
        width_mm = 0.0
        height_mm = 0.0

    all_nets = set(netlist.keys()) | {n for n in board.nets if n}
    copper_layers = [lyr for lyr in board.stackup if lyr.kind == "copper"]
    board_meta = {
        "name": board.name,
        "layer_count": len(copper_layers),
        "bbox_mm": bbox,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "track_count": len(traces_out),
        "via_count": len(vias_out),
        "pad_count": len(pads_out),
        "pour_count": len(pours_out),
        "component_count": len(bom_rows),
        "net_count": len(all_nets),
        "section_inventory": {},
        "parse_warnings": list(board.parse_warnings),
    }

    geometry = {
        "outline": outline_rings,
        "traces": traces_out,
        "vias": vias_out,
        "pads": pads_out,
        "pours": pours_out,
        "keepouts": keepouts_out,
    }

    canonical_payload = {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "board_meta": {
            "name": board_meta["name"],
            "layer_count": board_meta["layer_count"],
            "bbox_mm": board_meta["bbox_mm"],
        },
        "stackup": stackup_rows,
        "bom": bom_rows,
        "netlist": netlist,
        "geometry": geometry,
    }

    return {
        "schema_version": SCHEMA_SNAPSHOT_V1,
        "source_path": source_basename,
        "source_format": board.source_eda or "board_geometry",
        "source_sha256": "",
        "canonical_sha256": canonical_json_fingerprint(canonical_payload),
        "board_meta": board_meta,
        "stackup": stackup_rows,
        "bom": bom_rows,
        "netlist": netlist,
        "geometry": geometry,
    }


def _load_snapshot_from_path(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        from eprjphys.vcs.archive import extract_board_snapshot  # type: ignore[import-not-found]

        return extract_board_snapshot(target)
    except ImportError:
        from eprjphys.adapters import load_board

        board = load_board(target)
        return snapshot_from_board_geometry(board, source_path=str(target))


def compute_semantic_diff_from_files(
    base_path: str | Path,
    head_path: str | Path,
    *,
    move_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Load two board files/archives and compute their canonical semantic diff."""
    base_snapshot = _load_snapshot_from_path(base_path)
    head_snapshot = _load_snapshot_from_path(head_path)
    return compute_semantic_diff(
        base_snapshot,
        head_snapshot,
        move_tolerance_mm=move_tolerance_mm,
    )


# ---------------------------------------------------------------------------
# Snapshot normalization helpers
# ---------------------------------------------------------------------------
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


def _normalize_pad(pad: Mapping[str, Any]) -> dict[str, Any]:
    x = _q(pad.get("x_mm", 0.0))
    y = _q(pad.get("y_mm", 0.0))
    w = _q(pad.get("w_mm", pad.get("width_mm", 0.2)))
    h = _q(pad.get("h_mm", pad.get("height_mm", 0.2)))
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


# ---------------------------------------------------------------------------
# Geometry matching per layer
# ---------------------------------------------------------------------------
def _trace_exact_key(t: dict[str, Any]) -> tuple[Any, ...]:
    pts = tuple((p[0], p[1]) for p in t["points"])
    rev = tuple(reversed(pts))
    canon_pts = min(pts, rev)
    return (t["net"], t["width_mm"], canon_pts)


def _via_exact_key(v: dict[str, Any]) -> tuple[Any, ...]:
    return (v["net"], v["x_mm"], v["y_mm"], v["drill_mm"], v["outer_mm"], tuple(v["layers"]))


def _pad_exact_key(p: dict[str, Any]) -> tuple[Any, ...]:
    return (p["refdes"], p["pin"], p["net"], p["x_mm"], p["y_mm"], p["w_mm"], p["h_mm"])


def _pour_exact_key(p: dict[str, Any]) -> tuple[Any, ...]:
    return (p["net"], tuple((pt[0], pt[1]) for pt in p["points"]))


def _keepout_exact_key(k: dict[str, Any]) -> tuple[Any, ...]:
    return (tuple((pt[0], pt[1]) for pt in k["points"]),)


def _match_geometry_category(
    base_items: list[dict[str, Any]],
    head_items: list[dict[str, Any]],
    *,
    kind: str,
) -> dict[str, Any]:
    key_fn = {
        "traces": _trace_exact_key,
        "vias": _via_exact_key,
        "pads": _pad_exact_key,
        "pours": _pour_exact_key,
        "keepouts": _keepout_exact_key,
    }[kind]

    # Step 1: exact canonical multiset matching
    head_buckets: dict[tuple[Any, ...], list[int]] = {}
    for idx, item in enumerate(head_items):
        head_buckets.setdefault(key_fn(item), []).append(idx)

    matched_head: set[int] = set()
    unmatched_base: list[dict[str, Any]] = []
    unchanged_count = 0
    for b_item in base_items:
        key = key_fn(b_item)
        bucket = head_buckets.get(key)
        if bucket:
            h_idx = bucket.pop(0)
            matched_head.add(h_idx)
            unchanged_count += 1
        else:
            unmatched_base.append(b_item)

    unmatched_head = [item for idx, item in enumerate(head_items) if idx not in matched_head]

    # Step 2: deterministic near-match for modifications
    modified: list[dict[str, Any]] = []
    used_b: set[int] = set()
    used_h: set[int] = set()

    candidate_pairs: list[tuple[float, int, int, list[str]]] = []
    for bi, b in enumerate(unmatched_base):
        for hi, h in enumerate(unmatched_head):
            score, changes = _pair_similarity(kind, b, h)
            if score is not None:
                candidate_pairs.append((score, bi, hi, changes))

    candidate_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
    for _score, bi, hi, changes in candidate_pairs:
        if bi in used_b or hi in used_h:
            continue
        used_b.add(bi)
        used_h.add(hi)
        b = unmatched_base[bi]
        h = unmatched_head[hi]
        mod_entry: dict[str, Any] = {
            "base": b,
            "head": h,
            "changes": changes,
            "layer": h["layer"],
            "bbox_mm": _union_bbox([b["bbox_mm"], h["bbox_mm"]]) or h["bbox_mm"],
        }
        if "net" in h:
            mod_entry["net"] = h["net"] or b.get("net", "")
        modified.append(mod_entry)

    removed = [b for bi, b in enumerate(unmatched_base) if bi not in used_b]
    added = [h for hi, h in enumerate(unmatched_head) if hi not in used_h]

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged_count": unchanged_count,
    }


def _pair_similarity(
    kind: str,
    b: dict[str, Any],
    h: dict[str, Any],
) -> tuple[float | None, list[str]]:
    if kind == "traces":
        b_pts = b["points"]
        h_pts = h["points"]
        if not b_pts or not h_pts:
            return None, []
        bc = _bbox_center(b["bbox_mm"])
        hc = _bbox_center(h["bbox_mm"])
        center_dist = math.hypot(hc[0] - bc[0], hc[1] - bc[1])
        same_pts = _trace_exact_key({**b, "net": "", "width_mm": 0.0}) == _trace_exact_key(
            {**h, "net": "", "width_mm": 0.0}
        )
        same_net = b["net"] == h["net"]
        if same_pts:
            changes = []
            if b["width_mm"] != h["width_mm"]:
                changes.append(f"width:{b['width_mm']}->{h['width_mm']}mm")
            if not same_net:
                changes.append(f"net:{b['net']}->{h['net']}")
            return (0.0 if same_net else 0.1), changes
        if same_net and (center_dist <= 2.0 or _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 0.25):
            changes = ["rerouted"]
            if b["width_mm"] != h["width_mm"]:
                changes.append(f"width:{b['width_mm']}->{h['width_mm']}mm")
            return (1.0 + center_dist), changes
        return None, []

    if kind == "vias":
        dist = math.hypot(h["x_mm"] - b["x_mm"], h["y_mm"] - b["y_mm"])
        same_net = b["net"] == h["net"]
        if (same_net and dist <= 0.5) or (not same_net and dist <= 0.1):
            changes = []
            if dist > 0.001:
                changes.append(f"moved:{_q(dist)}mm")
            if b["drill_mm"] != h["drill_mm"]:
                changes.append(f"drill:{b['drill_mm']}->{h['drill_mm']}mm")
            if b["outer_mm"] != h["outer_mm"]:
                changes.append(f"outer:{b['outer_mm']}->{h['outer_mm']}mm")
            if b["net"] != h["net"]:
                changes.append(f"net:{b['net']}->{h['net']}")
            if b["layers"] != h["layers"]:
                changes.append("layers_changed")
            return (dist if same_net else 0.25 + dist), changes
        return None, []

    if kind == "pads":
        same_ref_pin = bool(
            b["refdes"] and b["pin"] and b["refdes"] == h["refdes"] and b["pin"] == h["pin"]
        )
        dist = math.hypot(h["x_mm"] - b["x_mm"], h["y_mm"] - b["y_mm"])
        if same_ref_pin or dist <= 0.25:
            changes = []
            if dist > 0.001:
                changes.append(f"moved:{_q(dist)}mm")
            if b["net"] != h["net"]:
                changes.append(f"net:{b['net']}->{h['net']}")
            if b["w_mm"] != h["w_mm"] or b["h_mm"] != h["h_mm"]:
                changes.append(f"size:{b['w_mm']}x{b['h_mm']}->{h['w_mm']}x{h['h_mm']}mm")
            return (0.0 if same_ref_pin else 1.0 + dist), changes
        return None, []

    if kind == "pours":
        if b["net"] != h["net"]:
            return None, []
        iou = _bbox_iou(b["bbox_mm"], h["bbox_mm"])
        same_id = bool(b["id"] and b["id"] == h["id"])
        if iou >= 0.2 or (same_id and _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 5.0):
            return (1.0 - iou), ["shape_modified"]
        return None, []

    if kind == "keepouts":
        iou = _bbox_iou(b["bbox_mm"], h["bbox_mm"])
        same_id = bool(b["id"] and b["id"] == h["id"])
        if iou >= 0.2 or (same_id and _bbox_distance(b["bbox_mm"], h["bbox_mm"]) <= 5.0):
            return (1.0 - iou), ["shape_modified"]
        return None, []

    return None, []


# ---------------------------------------------------------------------------
# Stackup & outline diff
# ---------------------------------------------------------------------------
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


def _diff_stackup_and_outline(
    base_snapshot: Mapping[str, Any],
    head_snapshot: Mapping[str, Any],
    base_outline: list[list[list[float]]],
    head_outline: list[list[list[float]]],
) -> dict[str, Any]:
    b_stack = _normalize_stackup(base_snapshot)
    h_stack = _normalize_stackup(head_snapshot)
    b_map = {item["name"]: item for item in b_stack if item["name"]}
    h_map = {item["name"]: item for item in h_stack if item["name"]}

    added_layers = [h_map[k] for k in sorted(set(h_map) - set(b_map))]
    removed_layers = [b_map[k] for k in sorted(set(b_map) - set(h_map))]
    modified_layers: list[dict[str, Any]] = []
    for name in sorted(set(b_map) & set(h_map)):
        bl = b_map[name]
        hl = h_map[name]
        fields: dict[str, dict[str, Any]] = {}
        for fld in ("kind", "thickness_mm", "copper_oz", "er"):
            if bl.get(fld) != hl.get(fld):
                fields[fld] = {"base": bl.get(fld), "head": hl.get(fld)}
        if fields:
            modified_layers.append({"name": name, "fields": fields})

    outline_changed = base_outline != head_outline
    base_area = _polygon_area(base_outline)
    head_area = _polygon_area(head_outline)
    if base_area > 1e-9:
        area_delta_pct = _q((head_area - base_area) / base_area * 100.0, 3)
    elif head_area > 1e-9:
        area_delta_pct = 100.0
    else:
        area_delta_pct = 0.0

    changed = bool(added_layers or removed_layers or modified_layers or outline_changed)
    return {
        "changed": changed,
        "added_layers": added_layers,
        "removed_layers": removed_layers,
        "modified_layers": modified_layers,
        "outline_changed": outline_changed,
        "area_delta_pct": area_delta_pct,
    }


# ---------------------------------------------------------------------------
# Core semantic diff computation
# ---------------------------------------------------------------------------
def compute_semantic_diff(
    base_snapshot: Mapping[str, Any],
    head_snapshot: Mapping[str, Any],
    *,
    move_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Compute a complete semantic, geometric, and 4-tier ECN risk diff between two snapshots."""
    tol = max(0.0, float(move_tolerance_mm))

    base_bom_list = [
        _normalize_bom_item(c)
        for c in (base_snapshot.get("bom") or [])
        if isinstance(c, Mapping) and _norm_str(c.get("refdes"))
    ]
    head_bom_list = [
        _normalize_bom_item(c)
        for c in (head_snapshot.get("bom") or [])
        if isinstance(c, Mapping) and _norm_str(c.get("refdes"))
    ]

    base_geom = _normalize_geometry(base_snapshot, base_bom_list)
    head_geom = _normalize_geometry(head_snapshot, head_bom_list)
    base_meta = _extract_meta(base_snapshot, base_geom)
    head_meta = _extract_meta(head_snapshot, head_geom)

    base_comp_boxes = {c["refdes"]: c["bbox_mm"] for c in base_geom["components"]}
    head_comp_boxes = {c["refdes"]: c["bbox_mm"] for c in head_geom["components"]}

    # 1. BOM & Placement diff
    base_bom = {c["refdes"]: c for c in base_bom_list}
    head_bom = {c["refdes"]: c for c in head_bom_list}
    added_refs = sorted(set(head_bom) - set(base_bom))
    removed_refs = sorted(set(base_bom) - set(head_bom))
    common_refs = sorted(set(base_bom) & set(head_bom))

    bom_added = [{**head_bom[r], "bbox_mm": head_comp_boxes.get(r)} for r in added_refs]
    bom_removed = [{**base_bom[r], "bbox_mm": base_comp_boxes.get(r)} for r in removed_refs]
    bom_modified: list[dict[str, Any]] = []
    placement_diff: list[dict[str, Any]] = []

    for ref in common_refs:
        bc = base_bom[ref]
        hc = head_bom[ref]
        fields: dict[str, dict[str, Any]] = {}
        for fld in _BOM_TRACKED_FIELDS:
            if bc[fld] != hc[fld]:
                fields[fld] = {"base": bc[fld], "head": hc[fld]}
        comp_bbox = _union_bbox([base_comp_boxes.get(ref), head_comp_boxes.get(ref)])
        if fields:
            bom_modified.append(
                {
                    "refdes": ref,
                    "fields": fields,
                    "base": bc,
                    "head": hc,
                    "bbox_mm": comp_bbox,
                }
            )

        dx = _q(hc["x_mm"] - bc["x_mm"])
        dy = _q(hc["y_mm"] - bc["y_mm"])
        dist = _q(math.hypot(dx, dy))
        drot = _angle_delta_deg(bc["rotation_deg"], hc["rotation_deg"])
        side_flipped = _is_side_flip(bc["layer"], hc["layer"])
        if dist > tol or abs(drot) > 0.5 or side_flipped:
            placement_diff.append(
                {
                    "refdes": ref,
                    "dx_mm": dx,
                    "dy_mm": dy,
                    "distance_mm": dist,
                    "drot_deg": drot,
                    "side_flipped": side_flipped,
                    "base_layer": bc["layer"],
                    "head_layer": hc["layer"],
                    "bbox_mm": comp_bbox,
                }
            )

    # 2. Netlist & pin-reassignment diff
    base_netlist_raw = base_snapshot.get("netlist")
    head_netlist_raw = head_snapshot.get("netlist")
    base_netlist: dict[str, list[str]] = (
        {
            _norm_net(k): sorted({_norm_str(p) for p in v if _norm_str(p)})
            for k, v in base_netlist_raw.items()
            if _norm_net(k) and isinstance(v, (list, tuple))
        }
        if isinstance(base_netlist_raw, Mapping)
        else {}
    )
    head_netlist: dict[str, list[str]] = (
        {
            _norm_net(k): sorted({_norm_str(p) for p in v if _norm_str(p)})
            for k, v in head_netlist_raw.items()
            if _norm_net(k) and isinstance(v, (list, tuple))
        }
        if isinstance(head_netlist_raw, Mapping)
        else {}
    )

    added_nets = sorted(set(head_netlist) - set(base_netlist))
    removed_nets = sorted(set(base_netlist) - set(head_netlist))

    base_pin_to_net: dict[str, str] = {}
    for net, pins in base_netlist.items():
        for pin in pins:
            base_pin_to_net[pin] = net
    head_pin_to_net: dict[str, str] = {}
    for net, pins in head_netlist.items():
        for pin in pins:
            head_pin_to_net[pin] = net

    added_ref_set = set(added_refs)
    removed_ref_set = set(removed_refs)
    pin_reassignments: list[dict[str, Any]] = []
    for pin_ref in sorted(set(base_pin_to_net) | set(head_pin_to_net)):
        b_net = base_pin_to_net.get(pin_ref)
        h_net = head_pin_to_net.get(pin_ref)
        if b_net == h_net:
            continue
        pin_owner = pin_ref.split(".", 1)[0] if "." in pin_ref else ""
        # Skip pins purely caused by adding/removing an entire component in BOM.
        if b_net is None and pin_owner in added_ref_set:
            continue
        if h_net is None and pin_owner in removed_ref_set:
            continue
        if _is_critical_net(b_net or "") or _is_critical_net(h_net or ""):
            risk = "critical"
        else:
            risk = "high"
        pin_reassignments.append(
            {
                "pin_ref": pin_ref,
                "base_net": b_net,
                "head_net": h_net,
                "risk": risk,
            }
        )

    netlist_diff = {
        "added_nets": added_nets,
        "removed_nets": removed_nets,
        "pin_reassignments": pin_reassignments,
    }

    # 3. Stackup & Outline diff
    stackup_diff = _diff_stackup_and_outline(
        base_snapshot,
        head_snapshot,
        base_geom["outline"],
        head_geom["outline"],
    )

    # 4. Per-layer geometry diff
    layer_names: set[str] = set()
    for geom_src in (base_geom, head_geom):
        for kind in ("traces", "vias", "pads", "pours", "keepouts"):
            for item in geom_src[kind]:
                layer_names.add(item["layer"])

    layer_diff: dict[str, dict[str, Any]] = {}
    geometry_added = 0
    geometry_removed = 0
    geometry_modified = 0

    for layer_name in sorted(layer_names):
        entry: dict[str, Any] = {}
        for kind in ("traces", "vias", "pads", "pours", "keepouts"):
            b_items = [x for x in base_geom[kind] if x["layer"] == layer_name]
            h_items = [x for x in head_geom[kind] if x["layer"] == layer_name]
            res = _match_geometry_category(b_items, h_items, kind=kind)
            entry[kind] = res
            geometry_added += len(res["added"])
            geometry_removed += len(res["removed"])
            geometry_modified += len(res["modified"])
        layer_diff[layer_name] = entry

    # Build quick lookup maps for pad/net bounding boxes to enrich ECNs
    pad_bbox_by_pin: dict[str, list[float]] = {}
    net_bboxes: dict[str, list[list[float]]] = {}
    for geom_src in (head_geom, base_geom):
        for pad in geom_src["pads"]:
            key = f"{pad['refdes']}.{pad['pin']}" if pad["refdes"] and pad["pin"] else pad["id"]
            if key and key not in pad_bbox_by_pin:
                pad_bbox_by_pin[key] = pad["bbox_mm"]
            if pad["net"]:
                net_bboxes.setdefault(pad["net"], []).append(pad["bbox_mm"])
        for kind in ("traces", "vias", "pours"):
            for item in geom_src[kind]:
                if item.get("net"):
                    net_bboxes.setdefault(item["net"], []).append(item["bbox_mm"])

    board_bbox = _union_bbox([base_meta["bbox_mm"], head_meta["bbox_mm"]])

    # 5. Build 4-tier ECN Risk Items
    raw_ecns: list[dict[str, Any]] = []

    def _add_ecn(
        *,
        severity: str,
        category: str,
        title: str,
        detail: str,
        refdes: str | None = None,
        net: str | None = None,
        layer: str | None = None,
        bbox_mm: list[float] | None = None,
        base_value: Any = None,
        head_value: Any = None,
    ) -> None:
        raw_ecns.append(
            {
                "id": "",
                "severity": severity,
                "category": category,
                "title": title,
                "detail": detail,
                "refdes": refdes,
                "net": net,
                "layer": layer,
                "bbox_mm": bbox_mm,
                "base_value": base_value,
                "head_value": head_value,
            }
        )

    # 5a. Stackup & Outline ECNs (critical)
    if stackup_diff["outline_changed"]:
        _add_ecn(
            severity="critical",
            category="outline",
            title="Board outline changed",
            detail=(
                f"Board outline geometry modified "
                f"(area delta {stackup_diff['area_delta_pct']:+.2f}%)."
            ),
            bbox_mm=board_bbox,
            base_value=f"{base_meta['width_mm']}x{base_meta['height_mm']}mm",
            head_value=f"{head_meta['width_mm']}x{head_meta['height_mm']}mm",
        )
    for lyr in stackup_diff["added_layers"]:
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer added: {lyr['name']}",
            detail=f"Added {lyr['kind']} layer '{lyr['name']}' ({lyr['thickness_mm']} mm).",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value=None,
            head_value=lyr["thickness_mm"],
        )
    for lyr in stackup_diff["removed_layers"]:
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer removed: {lyr['name']}",
            detail=f"Removed {lyr['kind']} layer '{lyr['name']}' ({lyr['thickness_mm']} mm).",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value=lyr["thickness_mm"],
            head_value=None,
        )
    for lyr in stackup_diff["modified_layers"]:
        fld_desc = ", ".join(
            f"{k}: {v['base']} -> {v['head']}" for k, v in sorted(lyr["fields"].items())
        )
        _add_ecn(
            severity="critical",
            category="stackup",
            title=f"Stackup layer modified: {lyr['name']}",
            detail=f"Modified stackup parameters on '{lyr['name']}': {fld_desc}.",
            layer=lyr["name"],
            bbox_mm=board_bbox,
            base_value={k: v["base"] for k, v in lyr["fields"].items()},
            head_value={k: v["head"] for k, v in lyr["fields"].items()},
        )

    # 5b. Netlist ECNs
    for net in removed_nets:
        sev = "critical" if _is_critical_net(net) else "high"
        _add_ecn(
            severity=sev,
            category="netlist",
            title=f"Net removed: {net}",
            detail=f"Net '{net}' ({len(base_netlist.get(net, []))} pins) removed from netlist.",
            net=net,
            bbox_mm=_union_bbox(net_bboxes.get(net, [])),
            base_value=len(base_netlist.get(net, [])),
            head_value=0,
        )
    for net in added_nets:
        sev = "high" if _is_critical_net(net) else "medium"
        _add_ecn(
            severity=sev,
            category="netlist",
            title=f"Net added: {net}",
            detail=f"New net '{net}' ({len(head_netlist.get(net, []))} pins) added to netlist.",
            net=net,
            bbox_mm=_union_bbox(net_bboxes.get(net, [])),
            base_value=0,
            head_value=len(head_netlist.get(net, [])),
        )
    for pr in pin_reassignments:
        pin_ref = pr["pin_ref"]
        owner_ref = pin_ref.split(".", 1)[0] if "." in pin_ref else None
        b_net = pr["base_net"]
        h_net = pr["head_net"]
        if h_net is None:
            title = f"Pin disconnected: {pin_ref} from {b_net}"
            detail = f"Pin '{pin_ref}' disconnected from net '{b_net}'."
        elif b_net is None:
            title = f"Pin connected: {pin_ref} to {h_net}"
            detail = f"Pin '{pin_ref}' newly connected to net '{h_net}'."
        else:
            title = f"Pin reassigned: {pin_ref} ({b_net} -> {h_net})"
            detail = f"Pin '{pin_ref}' moved from net '{b_net}' to '{h_net}'."
        bbox = pad_bbox_by_pin.get(pin_ref) or (
            head_comp_boxes.get(owner_ref) if owner_ref else None
        ) or (base_comp_boxes.get(owner_ref) if owner_ref else None)
        _add_ecn(
            severity=pr["risk"],
            category="netlist",
            title=title,
            detail=detail,
            refdes=owner_ref,
            net=h_net or b_net,
            bbox_mm=bbox,
            base_value=b_net,
            head_value=h_net,
        )

    # 5c. BOM ECNs
    for comp in bom_removed:
        ref = comp["refdes"]
        is_ic = _is_ic_or_connector(ref, comp["part_class"], comp["footprint"])
        sev = "critical" if is_ic else "high"
        _add_ecn(
            severity=sev,
            category="bom",
            title=f"Component removed: {ref} ({comp['value'] or comp['footprint'] or 'part'})",
            detail=(
                f"Removed {ref} (value='{comp['value']}', footprint='{comp['footprint']}', "
                f"layer='{comp['layer']}')."
            ),
            refdes=ref,
            layer=comp["layer"] or None,
            bbox_mm=comp.get("bbox_mm"),
            base_value=comp["value"] or comp["footprint"],
            head_value=None,
        )
    for comp in bom_added:
        ref = comp["refdes"]
        is_ic = _is_ic_or_connector(ref, comp["part_class"], comp["footprint"])
        sev = "high" if is_ic else "medium"
        _add_ecn(
            severity=sev,
            category="bom",
            title=f"Component added: {ref} ({comp['value'] or comp['footprint'] or 'part'})",
            detail=(
                f"Added {ref} (value='{comp['value']}', footprint='{comp['footprint']}', "
                f"layer='{comp['layer']}')."
            ),
            refdes=ref,
            layer=comp["layer"] or None,
            bbox_mm=comp.get("bbox_mm"),
            base_value=None,
            head_value=comp["value"] or comp["footprint"],
        )
    for mod in bom_modified:
        ref = mod["refdes"]
        fields = mod["fields"]
        bc = mod["base"]
        hc = mod["head"]
        is_ic = _is_ic_or_connector(
            ref,
            hc["part_class"] or bc["part_class"],
            hc["footprint"] or bc["footprint"],
        )
        if is_ic and ("footprint" in fields or "dnp" in fields):
            sev = "critical"
        elif any(
            k in fields for k in ("value", "footprint", "lcsc_part", "mpn", "manufacturer", "dnp")
        ):
            sev = "high"
        else:
            sev = "low"
        summary_str = ", ".join(
            f"{k}: {v['base']!r} -> {v['head']!r}" for k, v in sorted(fields.items())
        )
        _add_ecn(
            severity=sev,
            category="bom",
            title=f"BOM modified: {ref} ({', '.join(sorted(fields.keys()))})",
            detail=f"Updated {ref}: {summary_str}.",
            refdes=ref,
            layer=hc["layer"] or bc["layer"] or None,
            bbox_mm=mod.get("bbox_mm"),
            base_value={k: v["base"] for k, v in fields.items()},
            head_value={k: v["head"] for k, v in fields.items()},
        )

    # 5d. Placement ECNs
    for mv in placement_diff:
        ref = mv["refdes"]
        if mv["side_flipped"]:
            sev = "high"
            title = f"Component side flipped: {ref} ({mv['base_layer']} -> {mv['head_layer']})"
            detail = (
                f"{ref} flipped from {mv['base_layer']} to {mv['head_layer']} "
                f"(dx={mv['dx_mm']:+.3f}, dy={mv['dy_mm']:+.3f} mm, "
                f"drot={mv['drot_deg']:+.1f} deg)."
            )
        elif mv["distance_mm"] > 0.2 or abs(mv["drot_deg"]) > 5.0:
            sev = "medium"
            title = f"Component moved: {ref} ({mv['distance_mm']:.2f} mm)"
            detail = (
                f"{ref} shifted by dx={mv['dx_mm']:+.3f} mm, dy={mv['dy_mm']:+.3f} mm "
                f"(dist={mv['distance_mm']:.3f} mm, drot={mv['drot_deg']:+.1f} deg)."
            )
        else:
            sev = "low"
            title = f"Minor placement nudge: {ref} ({mv['distance_mm']:.3f} mm)"
            detail = (
                f"{ref} nudged by dx={mv['dx_mm']:+.3f} mm, dy={mv['dy_mm']:+.3f} mm "
                f"(drot={mv['drot_deg']:+.1f} deg)."
            )
        _add_ecn(
            severity=sev,
            category="placement",
            title=title,
            detail=detail,
            refdes=ref,
            layer=mv["head_layer"] or mv["base_layer"] or None,
            bbox_mm=mv["bbox_mm"],
            base_value=f"{mv['base_layer']}@({base_bom[ref]['x_mm']},{base_bom[ref]['y_mm']})",
            head_value=f"{mv['head_layer']}@({head_bom[ref]['x_mm']},{head_bom[ref]['y_mm']})",
        )

    # 5e. Per-layer geometry ECNs
    for layer_name, ldiff in sorted(layer_diff.items()):
        # Keepouts -> always high
        for ko in ldiff["keepouts"]["added"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout added on {layer_name}",
                detail=f"New keepout region '{ko['id']}' added on {layer_name}.",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=None,
                head_value=ko["id"],
            )
        for ko in ldiff["keepouts"]["removed"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout removed on {layer_name}",
                detail=f"Keepout region '{ko['id']}' removed from {layer_name}.",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=ko["id"],
                head_value=None,
            )
        for ko in ldiff["keepouts"]["modified"]:
            _add_ecn(
                severity="high",
                category="keepout",
                title=f"Keepout modified on {layer_name}",
                detail=f"Keepout region modified on {layer_name} ({', '.join(ko['changes'])}).",
                layer=layer_name,
                bbox_mm=ko["bbox_mm"],
                base_value=ko["base"]["id"],
                head_value=ko["head"]["id"],
            )

        # Traces per layer
        for tr in ldiff["traces"]["removed"]:
            net = tr["net"]
            sev = "high" if _is_critical_net(net) else "medium"
            _add_ecn(
                severity=sev,
                category="routing",
                title=f"Trace removed: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Removed {tr['width_mm']:.3f} mm trace on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=f"{tr['width_mm']}mm",
                head_value=None,
            )
        for tr in ldiff["traces"]["modified"]:
            net = tr.get("net") or tr["head"]["net"] or tr["base"]["net"]
            narrowed = tr["head"]["width_mm"] < tr["base"]["width_mm"] - 1e-6
            sev = "high" if (_is_critical_net(net) and narrowed) else "medium"
            _add_ecn(
                severity=sev,
                category="routing",
                title=f"Trace modified: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Trace on '{net or 'unassigned'}' ({layer_name}) modified: "
                    f"{', '.join(tr['changes'])}."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=f"{tr['base']['width_mm']}mm",
                head_value=f"{tr['head']['width_mm']}mm",
            )
        for tr in ldiff["traces"]["added"]:
            net = tr["net"]
            _add_ecn(
                severity="medium",
                category="routing",
                title=f"Trace added: {net or 'unassigned'} ({layer_name})",
                detail=(
                    f"Added {tr['width_mm']:.3f} mm trace on net '{net or 'unassigned'}' "
                    f"({layer_name})."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=tr["bbox_mm"],
                base_value=None,
                head_value=f"{tr['width_mm']}mm",
            )

        # Vias
        for via in ldiff["vias"]["removed"]:
            net = via["net"]
            sev = "high" if _is_critical_net(net) else "medium"
            _add_ecn(
                severity=sev,
                category="via",
                title=f"Via removed: {net or 'unassigned'} at ({via['x_mm']}, {via['y_mm']})",
                detail=(
                    f"Removed via (drill {via['drill_mm']} mm, outer {via['outer_mm']} mm) "
                    f"on net '{net or 'unassigned'}'."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=f"drill={via['drill_mm']}mm",
                head_value=None,
            )
        for via in ldiff["vias"]["modified"]:
            net = via.get("net") or via["head"]["net"] or via["base"]["net"]
            net_changed = via["base"]["net"] != via["head"]["net"]
            sev = "high" if (net_changed and _is_critical_net(net)) else "medium"
            _add_ecn(
                severity=sev,
                category="via",
                title=f"Via modified: {net or 'unassigned'}",
                detail=f"Via modified on {layer_name}: {', '.join(via['changes'])}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=via["base"]["net"] or f"{via['base']['drill_mm']}mm",
                head_value=via["head"]["net"] or f"{via['head']['drill_mm']}mm",
            )
        for via in ldiff["vias"]["added"]:
            net = via["net"]
            _add_ecn(
                severity="medium",
                category="via",
                title=f"Via added: {net or 'unassigned'} at ({via['x_mm']}, {via['y_mm']})",
                detail=(
                    f"Added via (drill {via['drill_mm']} mm, outer {via['outer_mm']} mm) "
                    f"on net '{net or 'unassigned'}'."
                ),
                net=net or None,
                layer=layer_name,
                bbox_mm=via["bbox_mm"],
                base_value=None,
                head_value=f"drill={via['drill_mm']}mm",
            )

        # Pours
        for pour in ldiff["pours"]["removed"]:
            net = pour["net"]
            sev = "high" if _is_power_or_gnd_net(net) else "medium"
            _add_ecn(
                severity=sev,
                category="pour",
                title=f"Copper pour removed: {net or 'unassigned'} ({layer_name})",
                detail=f"Copper pour on net '{net or 'unassigned'}' removed from {layer_name}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=pour["id"],
                head_value=None,
            )
        for pour in ldiff["pours"]["modified"]:
            net = pour.get("net") or pour["head"]["net"] or pour["base"]["net"]
            _add_ecn(
                severity="medium",
                category="pour",
                title=f"Copper pour modified: {net or 'unassigned'} ({layer_name})",
                detail=f"Copper pour geometry edited on '{net or 'unassigned'}' ({layer_name}).",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=pour["base"]["id"],
                head_value=pour["head"]["id"],
            )
        for pour in ldiff["pours"]["added"]:
            net = pour["net"]
            _add_ecn(
                severity="medium",
                category="pour",
                title=f"Copper pour added: {net or 'unassigned'} ({layer_name})",
                detail=f"New copper pour on net '{net or 'unassigned'}' added on {layer_name}.",
                net=net or None,
                layer=layer_name,
                bbox_mm=pour["bbox_mm"],
                base_value=None,
                head_value=pour["id"],
            )

    # Sort ECN items deterministically by severity then category/refdes/net/title
    raw_ecns.sort(
        key=lambda e: (
            _SEVERITY_RANK.get(e["severity"], 9),
            e["category"],
            e["refdes"] or "",
            e["net"] or "",
            e["layer"] or "",
            e["title"],
        )
    )
    for idx, item in enumerate(raw_ecns, start=1):
        item["id"] = f"ECN-{idx:03d}"

    risk_counts = {
        "critical": sum(1 for e in raw_ecns if e["severity"] == "critical"),
        "high": sum(1 for e in raw_ecns if e["severity"] == "high"),
        "medium": sum(1 for e in raw_ecns if e["severity"] == "medium"),
        "low": sum(1 for e in raw_ecns if e["severity"] == "low"),
    }

    total_changes = (
        len(bom_added)
        + len(bom_removed)
        + len(bom_modified)
        + len(placement_diff)
        + len(added_nets)
        + len(removed_nets)
        + len(pin_reassignments)
        + geometry_added
        + geometry_removed
        + geometry_modified
        + (1 if stackup_diff["outline_changed"] else 0)
        + len(stackup_diff["added_layers"])
        + len(stackup_diff["removed_layers"])
        + len(stackup_diff["modified_layers"])
    )

    base_sha = base_meta["canonical_sha256"]
    head_sha = head_meta["canonical_sha256"]
    unchanged_canonical = (
        (bool(base_sha) and base_sha == head_sha and total_changes == 0)
        if (base_sha and head_sha)
        else (total_changes == 0)
    )

    summary = {
        "total_changes": total_changes,
        "risk_counts": risk_counts,
        "bom_added": len(bom_added),
        "bom_removed": len(bom_removed),
        "bom_modified": len(bom_modified),
        "placement_moved": len(placement_diff),
        "net_added": len(added_nets),
        "net_removed": len(removed_nets),
        "pin_reassignments": len(pin_reassignments),
        "geometry_added": geometry_added,
        "geometry_removed": geometry_removed,
        "geometry_modified": geometry_modified,
        "unchanged_canonical": unchanged_canonical,
    }

    return {
        "schema_version": SCHEMA_DIFF_V1,
        "summary": summary,
        "bom_diff": {
            "added": bom_added,
            "removed": bom_removed,
            "modified": bom_modified,
        },
        "placement_diff": placement_diff,
        "netlist_diff": netlist_diff,
        "stackup_diff": stackup_diff,
        "layer_diff": layer_diff,
        "ecn_items": raw_ecns,
        "base_meta": base_meta,
        "head_meta": head_meta,
        "base_geometry": base_geom,
        "head_geometry": head_geom,
        "physics_attribution": [],
    }


# ---------------------------------------------------------------------------
# Physics attribution join (semantic_diff x report.board_diff)
# ---------------------------------------------------------------------------
def _build_refdes_to_nets(semantic_diff: Mapping[str, Any]) -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    for geom_key in ("head_geometry", "base_geometry"):
        geom = semantic_diff.get(geom_key)
        if not isinstance(geom, Mapping):
            continue
        for pad in geom.get("pads") or []:
            if isinstance(pad, Mapping):
                ref = _norm_str(pad.get("refdes"))
                net = _norm_net(pad.get("net"))
                if ref and net:
                    mapping.setdefault(ref, set()).add(net)
    return mapping


def _find_causes_for_target(
    *,
    metric: str,
    target_net: str | None,
    target_bbox: Sequence[float] | None,
    ecn_items: Sequence[Mapping[str, Any]],
    refdes_to_nets: Mapping[str, set[str]],
    layer_diff: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[float] | None]:
    norm_target = (target_net or "").strip().lower()
    scored: list[tuple[int, int, dict[str, Any]]] = []

    for ecn in ecn_items:
        ecn_net = _norm_net(ecn.get("net")).lower()
        ecn_ref = _norm_str(ecn.get("refdes"))
        ecn_cat = _norm_str(ecn.get("category"))
        ecn_bbox = ecn.get("bbox_mm")
        score: int | None = None

        if norm_target and ecn_net == norm_target:
            score = 0
        elif norm_target and ecn_ref and any(
            n.lower() == norm_target for n in refdes_to_nets.get(ecn_ref, set())
        ):
            score = 1
        elif ecn_cat in {"stackup", "outline"} and metric in {
            "ir_drop_mv",
            "impedance_violations",
            "impedance_ohm",
            "return_path_crossings",
            "peak_temp_c",
        }:
            score = 2
        elif metric == "return_path_crossings" and (
            (ecn_cat == "pour" and _GROUND_NET_RE.search(_norm_net(ecn.get("net"))))
            or ecn_cat in {"keepout", "routing"}
        ):
            score = 2 if ecn_cat == "pour" else 3
        elif (
            metric in {"impedance_violations", "impedance_ohm"}
            and ecn_cat in {"routing", "pour", "stackup"}
        ) or (metric == "peak_temp_c" and ecn_cat in {"pour", "via", "routing", "placement"}):
            score = 3
        elif (
            target_bbox is not None
            and isinstance(ecn_bbox, (list, tuple))
            and len(ecn_bbox) == 4
            and _bbox_distance(target_bbox, ecn_bbox) <= 5.0
        ):
            score = 4

        if score is not None:
            scored.append((score, _SEVERITY_RANK.get(str(ecn.get("severity")), 9), dict(ecn)))

    scored.sort(key=lambda item: (item[0], item[1], str(item[2].get("id") or "")))

    causes: list[dict[str, Any]] = []
    cause_bboxes: list[list[float]] = []
    seen_ids: set[str] = set()
    for _score, _sev, ecn in scored[:8]:
        eid = str(ecn.get("id") or "")
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        bb = ecn.get("bbox_mm")
        bb_list = list(bb) if isinstance(bb, (list, tuple)) and len(bb) == 4 else None
        if bb_list is not None:
            cause_bboxes.append(bb_list)
        causes.append(
            {
                "ecn_id": eid,
                "title": str(ecn.get("title") or ""),
                "severity": str(ecn.get("severity") or "medium"),
                "bbox_mm": bb_list,
            }
        )

    # Also check layer_diff directly for net bbox if no cause bbox was found
    if not cause_bboxes and norm_target:
        for ldiff in layer_diff.values():
            if not isinstance(ldiff, Mapping):
                continue
            for kind in ("traces", "vias", "pours", "pads"):
                kmap = ldiff.get(kind)
                if not isinstance(kmap, Mapping):
                    continue
                for bucket in ("removed", "modified", "added"):
                    for item in kmap.get(bucket) or []:
                        if not isinstance(item, Mapping):
                            continue
                        item_net = _norm_net(item.get("net")).lower()
                        if item_net == norm_target and isinstance(item.get("bbox_mm"), list):
                            cause_bboxes.append(list(item["bbox_mm"]))

    combined_bbox = (
        list(target_bbox)
        if isinstance(target_bbox, (list, tuple)) and len(target_bbox) == 4
        else _union_bbox(cause_bboxes)
    )
    return causes, combined_bbox


def _normalize_physics_payload(physics_diff: Any) -> dict[str, Any]:
    if physics_diff is None:
        return {}
    if not isinstance(physics_diff, Mapping) and hasattr(physics_diff, "to_compact_dict"):
        return dict(physics_diff.to_compact_dict())
    if not isinstance(physics_diff, Mapping) and hasattr(physics_diff, "to_dict"):
        return dict(physics_diff.to_dict())
    if isinstance(physics_diff, Mapping):
        return dict(physics_diff)
    return {}


def attach_physics_diff(
    semantic_diff: dict[str, Any],
    physics_diff: Any,
) -> dict[str, Any]:
    """Join physics regression deltas (`compute_board_diff` output) with semantic ECN causes.

    Populates `semantic_diff["physics_attribution"]` with cause-and-effect entries linking
    IR-drop, thermal, via overload, return-path, and impedance deltas to concrete ECN IDs and
    board bounding boxes.
    """
    payload = _normalize_physics_payload(physics_diff)
    ecn_items = semantic_diff.get("ecn_items") or []
    layer_diff = semantic_diff.get("layer_diff") or {}
    refdes_to_nets = _build_refdes_to_nets(semantic_diff)

    attributions: list[dict[str, Any]] = []

    # 1. Per-rail diffs from `rail_diffs` (BoardDiffReport) or `power_rails`
    raw_rails = payload.get("rail_diffs")
    if not isinstance(raw_rails, list):
        raw_rails = payload.get("power_rails")
    if isinstance(raw_rails, list):
        for rail in raw_rails:
            if not isinstance(rail, Mapping):
                continue
            net = _norm_net(rail.get("net") or rail.get("target_net"))
            if not net:
                continue
            status = _norm_str(rail.get("status")) or "unchanged"
            rail_bbox = rail.get("bbox_mm")
            if rail_bbox is None and rail.get("x_mm") is not None and rail.get("y_mm") is not None:
                rx, ry = _q(rail["x_mm"]), _q(rail["y_mm"])
                rail_bbox = [_q(rx - 1.0), _q(ry - 1.0), _q(rx + 1.0), _q(ry + 1.0)]

            causes, bbox = _find_causes_for_target(
                metric="ir_drop_mv",
                target_net=net,
                target_bbox=rail_bbox,
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
            )

            # IR drop metric
            b_drop = _q_opt(rail.get("before_drop_mv", rail.get("base_drop_mv")), PREC_MV)
            h_drop = _q_opt(rail.get("after_drop_mv", rail.get("head_drop_mv")), PREC_MV)
            d_drop = _q_opt(rail.get("delta_drop_mv"), PREC_MV)
            if d_drop is None and b_drop is not None and h_drop is not None:
                d_drop = _q(h_drop - b_drop, PREC_MV)
            if b_drop is not None or h_drop is not None:
                drop_status = status
                if d_drop is not None and status == "unchanged":
                    drop_status = (
                        "regressed"
                        if d_drop > 0.0
                        else ("improved" if d_drop < 0.0 else "unchanged")
                    )
                attributions.append(
                    {
                        "metric": "ir_drop_mv",
                        "target": net,
                        "base_value": b_drop,
                        "head_value": h_drop,
                        "delta": d_drop,
                        "unit": "mV",
                        "status": drop_status,
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

            # Peak temperature metric (if changed or regressed)
            b_temp = _q_opt(
                rail.get("before_peak_temp_c", rail.get("base_peak_temp_c")),
                PREC_TEMP_C,
            )
            h_temp = _q_opt(
                rail.get("after_peak_temp_c", rail.get("head_peak_temp_c")),
                PREC_TEMP_C,
            )
            d_temp = _q_opt(rail.get("delta_temp_c"), PREC_TEMP_C)
            if d_temp is None and b_temp is not None and h_temp is not None:
                d_temp = _q(h_temp - b_temp, PREC_TEMP_C)
            if d_temp is not None and abs(d_temp) > 1e-6:
                t_causes, t_bbox = _find_causes_for_target(
                    metric="peak_temp_c",
                    target_net=net,
                    target_bbox=rail_bbox,
                    ecn_items=ecn_items,
                    refdes_to_nets=refdes_to_nets,
                    layer_diff=layer_diff,
                )
                attributions.append(
                    {
                        "metric": "peak_temp_c",
                        "target": net,
                        "base_value": b_temp,
                        "head_value": h_temp,
                        "delta": d_temp,
                        "unit": "C",
                        "status": "regressed" if d_temp > 0 else "improved",
                        "suspected_causes": t_causes,
                        "bbox_mm": t_bbox,
                    }
                )

            # Overloaded vias delta
            b_ov = rail.get("before_overloaded_vias")
            h_ov = rail.get("after_overloaded_vias")
            if b_ov is not None and h_ov is not None and int(h_ov) != int(b_ov):
                d_ov = int(h_ov) - int(b_ov)
                attributions.append(
                    {
                        "metric": "overloaded_vias",
                        "target": net,
                        "base_value": int(b_ov),
                        "head_value": int(h_ov),
                        "delta": d_ov,
                        "unit": "count",
                        "status": "regressed" if d_ov > 0 else "improved",
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

    # 2. Board-level summary deltas (`return_path_crossings`, `impedance_violations`, `thermal`)
    summary_deltas = payload.get("summary_deltas")
    seen_board_metrics: set[str] = set()
    if isinstance(summary_deltas, list):
        for md in summary_deltas:
            if not isinstance(md, Mapping):
                continue
            mname = _norm_str(md.get("name"))
            mstatus = _norm_str(md.get("status"))
            if mname not in {"return_path_crossings", "impedance_violations"}:
                continue
            if mstatus == "na":
                continue
            seen_board_metrics.add(mname)
            causes, bbox = _find_causes_for_target(
                metric=mname,
                target_net=None,
                target_bbox=None,
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
            )
            attributions.append(
                {
                    "metric": mname,
                    "target": "board",
                    "base_value": md.get("before"),
                    "head_value": md.get("after"),
                    "delta": md.get("delta"),
                    "unit": _norm_str(md.get("unit")) or "count",
                    "status": mstatus or "unchanged",
                    "suspected_causes": causes,
                    "bbox_mm": bbox,
                }
            )

    # 3. Direct dict keys (`return_path`, `impedance`, `thermal`, `regressions`)
    for section_key, metric_name, default_unit in (
        ("return_path", "return_path_crossings", "count"),
        ("impedance", "impedance_violations", "count"),
        ("thermal", "peak_temp_c", "C"),
    ):
        sec = payload.get(section_key)
        if isinstance(sec, Mapping) and metric_name not in seen_board_metrics:
            b_val = sec.get("before", sec.get("base_value"))
            h_val = sec.get("after", sec.get("head_value"))
            d_val = sec.get("delta")
            if (
                d_val is None
                and isinstance(b_val, (int, float))
                and isinstance(h_val, (int, float))
            ):
                d_val = _q(float(h_val) - float(b_val), 3)
            target = _norm_str(sec.get("target") or sec.get("net")) or "board"
            status = _norm_str(sec.get("status"))
            if not status and isinstance(d_val, (int, float)):
                status = "regressed" if d_val > 0 else ("improved" if d_val < 0 else "unchanged")
            causes, bbox = _find_causes_for_target(
                metric=metric_name,
                target_net=None if target == "board" else target,
                target_bbox=sec.get("bbox_mm"),
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
            )
            attributions.append(
                {
                    "metric": metric_name,
                    "target": target,
                    "base_value": b_val,
                    "head_value": h_val,
                    "delta": d_val,
                    "unit": _norm_str(sec.get("unit")) or default_unit,
                    "status": status or "unchanged",
                    "suspected_causes": causes,
                    "bbox_mm": bbox,
                }
            )
        elif isinstance(sec, list):
            for entry in sec:
                if not isinstance(entry, Mapping):
                    continue
                target = _norm_str(entry.get("target") or entry.get("net")) or "board"
                b_val = entry.get("before", entry.get("base_value"))
                h_val = entry.get("after", entry.get("head_value"))
                d_val = entry.get("delta")
                if (
                    d_val is None
                    and isinstance(b_val, (int, float))
                    and isinstance(h_val, (int, float))
                ):
                    d_val = _q(float(h_val) - float(b_val), 3)
                status = _norm_str(entry.get("status")) or (
                    "regressed"
                    if isinstance(d_val, (int, float)) and d_val > 0
                    else "improved"
                    if isinstance(d_val, (int, float)) and d_val < 0
                    else "unchanged"
                )
                mname = _norm_str(entry.get("metric")) or metric_name
                causes, bbox = _find_causes_for_target(
                    metric=mname,
                    target_net=None if target == "board" else target,
                    target_bbox=entry.get("bbox_mm"),
                    ecn_items=ecn_items,
                    refdes_to_nets=refdes_to_nets,
                    layer_diff=layer_diff,
                )
                attributions.append(
                    {
                        "metric": mname,
                        "target": target,
                        "base_value": b_val,
                        "head_value": h_val,
                        "delta": d_val,
                        "unit": _norm_str(entry.get("unit")) or default_unit,
                        "status": status,
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

    status_rank = {"regressed": 0, "improved": 1, "added": 2, "removed": 3, "unchanged": 4}
    attributions.sort(
        key=lambda a: (
            status_rank.get(str(a["status"]), 9),
            -abs(float(a["delta"])) if isinstance(a["delta"], (int, float)) else 0.0,
            str(a["metric"]),
            str(a["target"]),
        )
    )

    semantic_diff["physics_attribution"] = attributions
    if payload:
        semantic_diff["physics_verdict"] = _norm_str(payload.get("verdict")) or (
            "regressed"
            if any(a["status"] == "regressed" for a in attributions)
            else "improved"
            if any(a["status"] == "improved" for a in attributions)
            else "unchanged"
        )
    return semantic_diff


# ---------------------------------------------------------------------------
# Low-token AI summary & human ECN renderers
# ---------------------------------------------------------------------------
def to_ai_summary(
    diff_result: Mapping[str, Any],
    *,
    top_k: int = 20,
) -> dict[str, Any]:
    """Return a compact, low-token JSON-safe summary stripping raw geometry arrays."""
    limit = max(1, int(top_k))
    ecn_items = list(diff_result.get("ecn_items") or [])
    physics_attr = list(diff_result.get("physics_attribution") or [])

    layer_summary: dict[str, dict[str, int]] = {}
    for layer_name, ldiff in sorted((diff_result.get("layer_diff") or {}).items()):
        if not isinstance(ldiff, Mapping):
            continue
        counts: dict[str, int] = {}
        for kind in ("traces", "vias", "pads", "pours", "keepouts"):
            kmap = ldiff.get(kind)
            if not isinstance(kmap, Mapping):
                continue
            a = len(kmap.get("added") or [])
            r = len(kmap.get("removed") or [])
            m = len(kmap.get("modified") or [])
            if a or r or m:
                counts[f"{kind}_added"] = a
                counts[f"{kind}_removed"] = r
                counts[f"{kind}_modified"] = m
        if counts:
            layer_summary[layer_name] = counts

    bom_diff = diff_result.get("bom_diff") or {}
    netlist_diff = diff_result.get("netlist_diff") or {}
    placement = list(diff_result.get("placement_diff") or [])

    out: dict[str, Any] = {
        "schema_version": diff_result.get("schema_version", SCHEMA_DIFF_V1),
        "base_meta": diff_result.get("base_meta", {}),
        "head_meta": diff_result.get("head_meta", {}),
        "summary": diff_result.get("summary", {}),
        "stackup_diff": diff_result.get("stackup_diff", {}),
        "layer_diff_summary": layer_summary,
        "bom_diff": {
            "added": [
                {
                    "refdes": c.get("refdes"),
                    "value": c.get("value"),
                    "footprint": c.get("footprint"),
                    "bbox_mm": c.get("bbox_mm"),
                }
                for c in (bom_diff.get("added") or [])[:limit]
            ],
            "removed": [
                {
                    "refdes": c.get("refdes"),
                    "value": c.get("value"),
                    "footprint": c.get("footprint"),
                    "bbox_mm": c.get("bbox_mm"),
                }
                for c in (bom_diff.get("removed") or [])[:limit]
            ],
            "modified": [
                {
                    "refdes": c.get("refdes"),
                    "fields": c.get("fields"),
                    "bbox_mm": c.get("bbox_mm"),
                }
                for c in (bom_diff.get("modified") or [])[:limit]
            ],
        },
        "placement_diff": placement[:limit],
        "netlist_diff": {
            "added_nets": list(netlist_diff.get("added_nets") or [])[:limit],
            "removed_nets": list(netlist_diff.get("removed_nets") or [])[:limit],
            "pin_reassignments": list(netlist_diff.get("pin_reassignments") or [])[:limit],
        },
        "ecn_items": ecn_items[:limit],
        "physics_attribution": physics_attr[:limit],
    }
    if len(ecn_items) > limit:
        out["ecn_items_omitted"] = len(ecn_items) - limit
    if len(physics_attr) > limit:
        out["physics_attribution_omitted"] = len(physics_attr) - limit
    if diff_result.get("physics_verdict"):
        out["physics_verdict"] = diff_result["physics_verdict"]
    return out


def _md_esc(text: Any) -> str:
    raw = str(text if text is not None else "-")
    return raw.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def render_ecn_markdown(diff_result: Mapping[str, Any], *, max_rows: int = 50) -> str:
    """Render a deterministic GitHub-Flavored Markdown Engineering Change Notice (ECN)."""
    summary = diff_result.get("summary") or {}
    risks = summary.get("risk_counts") or {}
    base_meta = diff_result.get("base_meta") or {}
    head_meta = diff_result.get("head_meta") or {}
    base_name = _md_esc(base_meta.get("name") or base_meta.get("source_path") or "Base")
    head_name = _md_esc(head_meta.get("name") or head_meta.get("source_path") or "Head")

    bom_col = (
        f"+{summary.get('bom_added', 0)} / -{summary.get('bom_removed', 0)} "
        f"/ ~{summary.get('bom_modified', 0)}"
    )
    net_col = (
        f"+{summary.get('net_added', 0)} / -{summary.get('net_removed', 0)} "
        f"/ ~{summary.get('pin_reassignments', 0)}"
    )
    geo_col = (
        f"+{summary.get('geometry_added', 0)} / -{summary.get('geometry_removed', 0)} "
        f"/ ~{summary.get('geometry_modified', 0)}"
    )
    lines: list[str] = [
        f"## Hardware ECN Semantic Diff: `{base_name}` -> `{head_name}`",
        "",
        (
            "| Total Changes | Critical | High | Medium | Low | BOM (+/-/~) "
            "| Moves | Netlist (+/-/~) | Geometry (+/-/~) |"
        ),
        "|---:|---:|---:|---:|---:|---|---:|---|---|",
        (
            f"| {summary.get('total_changes', 0)} "
            f"| {risks.get('critical', 0)} "
            f"| {risks.get('high', 0)} "
            f"| {risks.get('medium', 0)} "
            f"| {risks.get('low', 0)} "
            f"| {bom_col} "
            f"| {summary.get('placement_moved', 0)} "
            f"| {net_col} "
            f"| {geo_col} |"
        ),
        "",
    ]

    ecn_items = list(diff_result.get("ecn_items") or [])
    lines.append("### ECN Risk Items")
    lines.append("")
    if ecn_items:
        lines.extend(
            [
                "| ID | Severity | Category | Target | Title | Detail | BBox (mm) |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for item in ecn_items[:max_rows]:
            target = item.get("refdes") or item.get("net") or item.get("layer") or "-"
            bbox = item.get("bbox_mm")
            bbox_str = (
                f"[{bbox[0]:.2f}, {bbox[1]:.2f}, {bbox[2]:.2f}, {bbox[3]:.2f}]"
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                else "-"
            )
            lines.append(
                f"| `{_md_esc(item.get('id'))}` | **{str(item.get('severity', '')).upper()}** "
                f"| {_md_esc(item.get('category'))} | `{_md_esc(target)}` "
                f"| {_md_esc(item.get('title'))} | {_md_esc(item.get('detail'))} | `{bbox_str}` |"
            )
        if len(ecn_items) > max_rows:
            lines.extend(["", f"_{len(ecn_items) - max_rows} additional ECN item(s) omitted._"])
    else:
        lines.append("_No engineering changes detected (canonical match)._")

    physics_attr = list(diff_result.get("physics_attribution") or [])
    if physics_attr:
        lines.extend(["", "### Physics-Attributed Regressions & Deltas", ""])
        lines.extend(
            [
                "| Metric | Target | Base | Head | Delta | Status | Suspected ECN Causes |",
                "|---|---|---:|---:|---:|---|---|",
            ]
        )
        for attr in physics_attr:
            causes = attr.get("suspected_causes") or []
            cause_str = (
                ", ".join(f"`{c.get('ecn_id')}` ({c.get('title')})" for c in causes[:3])
                if causes
                else "-"
            )
            raw_unit = attr.get("unit")
            unit = f" {raw_unit}" if raw_unit and raw_unit != "count" else ""
            lines.append(
                f"| {_md_esc(attr.get('metric'))}{unit} | `{_md_esc(attr.get('target'))}` "
                f"| {_md_esc(attr.get('base_value'))} | {_md_esc(attr.get('head_value'))} "
                f"| {_md_esc(attr.get('delta'))} | **{str(attr.get('status', '')).upper()}** "
                f"| {_md_esc(cause_str)} |"
            )

    rendered = "\n".join(lines) + "\n"
    return weave_text_watermark(rendered, _build_ecn_watermark_payload(surface="cli"))


def render_ecn_csv(diff_result: Mapping[str, Any]) -> str:
    """Render ECN items as deterministic RFC 4180 CSV with safe text-cell EPWM v1 watermark."""
    buf = io.StringIO()
    fieldnames = [
        "id",
        "severity",
        "category",
        "title",
        "detail",
        "refdes",
        "net",
        "layer",
        "base_value",
        "head_value",
        "bbox_mm",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    ecn_items = list(diff_result.get("ecn_items") or [])
    zw_token = (
        encode_zero_width_token(_build_ecn_watermark_payload(surface="visual_diff"))
        if ecn_items
        else ""
    )
    anchored = 0
    max_anchors = 4
    for idx, item in enumerate(ecn_items):
        bbox = item.get("bbox_mm")
        bbox_str = (
            ",".join(f"{float(v):.3f}" for v in bbox)
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4
            else ""
        )
        title_val = str(item.get("title") or "")
        detail_val = str(item.get("detail") or "")
        if zw_token and anchored < max_anchors:
            if detail_val.strip():
                detail_val = strip_text_watermark(detail_val) + zw_token
                anchored += 1
            elif title_val.strip():
                title_val = strip_text_watermark(title_val) + zw_token
                anchored += 1
            elif idx == len(ecn_items) - 1 and anchored == 0:
                detail_val = zw_token
                anchored += 1
        writer.writerow(
            {
                "id": item.get("id") or "",
                "severity": item.get("severity") or "",
                "category": item.get("category") or "",
                "title": title_val,
                "detail": detail_val,
                "refdes": item.get("refdes") or "",
                "net": item.get("net") or "",
                "layer": item.get("layer") or "",
                "base_value": "" if item.get("base_value") is None else str(item.get("base_value")),
                "head_value": "" if item.get("head_value") is None else str(item.get("head_value")),
                "bbox_mm": bbox_str,
            }
        )
    return buf.getvalue()

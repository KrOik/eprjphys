"""Local copper DRC and DFM precheck solver (``eprjphys ci dfm``, codes D001-D014).

Ported from the reference ``scripts/lib/drc.js`` of ``easyeda/easyeda-eprj3-skill``
(MIT): same codes, levels, weights, ``100 - sum(weight)`` score and ``pcb.rules``
keys (values in mil, as the reference ``design.json`` writes them; ``*_mm``
equivalents are accepted too). Geometry is evaluated on true shapely polygons in
board millimetres instead of the reference AABBs, except where the reference rule
is itself defined on a box (D011 text estimate, D013/D014 footprint body box).

- ``D001`` diff-net copper spacing; two pads of ONE footprint overlapping on
  different nets is reported as a shorted land pattern
- ``D002`` track narrower than ``max(trackWidth, per-net width)``
- ``D003`` copper too close to / crossing the real outline polygon (and cutouts)
- ``D004`` multi-pad net not connected by copper. A filled ``CopperPolygon``
  joins a pad only when it actually overlaps that pad on a compatible layer;
  outline-only ``PourRegion`` records never count
- ``D005`` board outline missing or degenerate (< 100 mil on a side)
- ``D006`` no copper pour on the ground (pour) net
- ``D007`` plated pads without a net (one aggregated warning)
- ``D008`` via diameter outside ``[viaMin, viaMax]`` or drill >= diameter
- ``D009`` drill below ``minDrill`` (default 12 mil, taken as 0.30 mm)
- ``D010`` annular ring below ``minRing`` (default 4 mil)
- ``D011`` same-side silkscreen text (estimated box) overlapping an exposed pad
- ``D012`` same-net same-layer segments sharing an endpoint at ``< minAngle``
  (default 45 deg; 45/60/75 deg legal; joins under 1 deg are fold-backs left to
  the spacing rules)
- ``D013`` rotated footprint body boxes overlapping (same board side)
- ``D014`` footprint body outside the board outline
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import shapely as shp
from shapely import Polygon, STRtree, affinity, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.gate_findings import GateReport
from eprjphys.core.ir import BoardGeometry, Component, Pad, SilkscreenText, TraceSegment, Via
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.units import MIL_TO_MM
from eprjphys.solvers.padcheck_2d import (
    canonical_layer,
    layer_side,
    ordered_copper_layers,
    pad_copper_polygon,
    pad_drill_polygon,
    physical_vias,
    report_missing_pad_geometry,
    trace_polygon,
    via_copper_polygon,
)

from .gate_progress import checked, gate_step
from .progressive_hooks import study_progress

_EPS = 1e-6
# The reference compares every threshold with a 0.001 mil tolerance.
_TOL_MM = 0.001 * MIL_TO_MM
# Copper closer than this is treated as touching for connectivity.
_TOUCH_MM = 1e-4

# (level, weight, short text): identical to the reference RULES table.
DFM_RULES: dict[str, tuple[str, int, str]] = {
    "D001": ("error", 12, "copper-to-copper spacing"),
    "D002": ("error", 8, "track narrower than the minimum"),
    "D003": ("error", 8, "copper too close to the board edge"),
    "D004": ("error", 12, "net not fully routed"),
    "D005": ("error", 10, "board outline missing or degenerate"),
    "D006": ("warning", 4, "no ground pour"),
    "D007": ("warning", 2, "pad without a net"),
    "D008": ("warning", 2, "via geometry out of range"),
    "D009": ("error", 6, "drill below the manufacturing minimum"),
    "D010": ("warning", 3, "annular ring below the minimum"),
    "D011": ("warning", 2, "silkscreen text overlaps a pad"),
    "D012": ("warning", 2, "track bends at an acute angle"),
    "D013": ("error", 6, "footprint body extents overlap"),
    "D014": ("error", 6, "footprint body outside the board outline"),
}
DFM_RULE_WEIGHTS: dict[str, int] = {code: spec[1] for code, spec in DFM_RULES.items()}

# Reference DEFAULTS in mil (minAngle in degrees).
DFM_DEFAULTS_MIL: dict[str, float] = {
    "clearance": 10.0,
    "minTrack": 8.0,
    "edge": 12.0,
    "viaMin": 16.0,
    "viaMax": 60.0,
    "minDrill": 12.0,
    "minRing": 4.0,
    "minAngle": 45.0,
}
# The reference documents minDrill 12 mil as "0.30 mm (JLC basic process)"; the
# metric value is used so a nominal 0.30 mm drill is not flagged.
DEFAULT_MIN_DRILL_MM = 0.30
DEFAULT_POUR_NET = "GND"
MIN_OUTLINE_SIDE_MM = 100.0 * MIL_TO_MM
GLYPH_W_EM = 0.6
GLYPH_H_EM = 0.7
MIN_JOIN_ANGLE_DEG = 1.0

_NC_NET_RE = re.compile(r"^(D?NC\d*|N/C)$", re.IGNORECASE)

# Official pcb.rules keys (and drc.js CLI aliases) -> attribute; values in mil.
_MIL_KEYS: dict[str, str] = {
    "clearance": "clearance_mm",
    "trackWidth": "track_width_mm",
    "minTrack": "track_width_mm",
    "edgeClearance": "edge_clearance_mm",
    "edge": "edge_clearance_mm",
    "minDrill": "min_drill_mm",
    "minRing": "min_ring_mm",
    "viaMin": "via_min_mm",
    "viaMax": "via_max_mm",
}
# Millimetre equivalents (eprjphys.yaml ``dfm_rules``, OTA ``numeric_rules.dfm_rules``).
_MM_KEYS: dict[str, str] = {
    "clearance_mm": "clearance_mm",
    "min_clearance_mm": "clearance_mm",
    "track_width_mm": "track_width_mm",
    "min_track_width_mm": "track_width_mm",
    "edge_clearance_mm": "edge_clearance_mm",
    "min_drill_mm": "min_drill_mm",
    "min_ring_mm": "min_ring_mm",
    "min_annular_ring_mm": "min_ring_mm",
    "via_min_mm": "via_min_mm",
    "via_min_pad_mm": "via_min_mm",
    "via_max_mm": "via_max_mm",
    "via_max_pad_mm": "via_max_mm",
}
_ANGLE_KEYS = ("minAngle", "min_angle_deg", "min_track_angle_deg")


@dataclass(slots=True)
class ResolvedDfmRules:
    """Effective thresholds in millimetres (angles in degrees)."""

    clearance_mm: float = DFM_DEFAULTS_MIL["clearance"] * MIL_TO_MM
    track_to_track_mm: float | None = None
    track_width_mm: float = DFM_DEFAULTS_MIL["minTrack"] * MIL_TO_MM
    edge_clearance_mm: float = DFM_DEFAULTS_MIL["edge"] * MIL_TO_MM
    min_drill_mm: float = DEFAULT_MIN_DRILL_MM
    min_ring_mm: float = DFM_DEFAULTS_MIL["minRing"] * MIL_TO_MM
    min_angle_deg: float = DFM_DEFAULTS_MIL["minAngle"]
    via_min_mm: float = DFM_DEFAULTS_MIL["viaMin"] * MIL_TO_MM
    via_max_mm: float = DFM_DEFAULTS_MIL["viaMax"] * MIL_TO_MM
    net_widths_mm: dict[str, float] = field(default_factory=dict)
    pour_nets: tuple[str, ...] = (DEFAULT_POUR_NET,)
    no_connect_pins: frozenset[str] = frozenset()

    def to_dict(self) -> dict[str, Any]:
        """Thresholds in mm plus the official ``pcb.rules`` six keys in mil."""
        out: dict[str, Any] = {
            "clearance_mm": round(self.clearance_mm, 4),
            "track_to_track_mm": round(self.track_to_track_mm or self.clearance_mm, 4),
            "track_width_mm": round(self.track_width_mm, 4),
            "edge_clearance_mm": round(self.edge_clearance_mm, 4),
            "min_drill_mm": round(self.min_drill_mm, 4),
            "min_ring_mm": round(self.min_ring_mm, 4),
            "min_angle_deg": round(self.min_angle_deg, 4),
            "via_min_mm": round(self.via_min_mm, 4),
            "via_max_mm": round(self.via_max_mm, 4),
            "pcb_rules_mil": {
                "clearance": round(self.clearance_mm / MIL_TO_MM, 3),
                "trackWidth": round(self.track_width_mm / MIL_TO_MM, 3),
                "edgeClearance": round(self.edge_clearance_mm / MIL_TO_MM, 3),
                "minDrill": round(self.min_drill_mm / MIL_TO_MM, 3),
                "minRing": round(self.min_ring_mm / MIL_TO_MM, 3),
                "minAngle": round(self.min_angle_deg, 4),
            },
            "pour_nets": list(self.pour_nets),
        }
        if self.net_widths_mm:
            out["net_widths_mm"] = {k: round(v, 4) for k, v in sorted(self.net_widths_mm.items())}
        return out


def _finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _length_mm(raw: Any, *, unit: str) -> float | None:
    """Parse a length; bare numbers use ``unit`` (``"mil"`` or ``"mm"``), suffixes win."""
    if isinstance(raw, str):
        text = raw.strip().lower()
        scale = MIL_TO_MM if unit == "mil" else 1.0
        for suffix, suffix_scale in (("mm", 1.0), ("mil", MIL_TO_MM)):
            if text.endswith(suffix):
                text, scale = text[: -len(suffix)].strip(), suffix_scale
                break
        val = _finite_float(text)
        return None if val is None else val * scale
    val = _finite_float(raw)
    if val is None:
        return None
    return val * MIL_TO_MM if unit == "mil" else val


def _net_list(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return ()
    return tuple(sorted({str(n).strip() for n in raw if str(n).strip()}))


def _apply_rules(resolved: ResolvedDfmRules, mapping: Mapping[str, Any]) -> None:
    for key, attr in _MIL_KEYS.items():
        raw = mapping.get(key)
        if key == "trackWidth" and isinstance(raw, Mapping):
            # Extension: {"default": 6, "<net>": 20} (mil).
            for net, net_raw in raw.items():
                val = _length_mm(net_raw, unit="mil")
                if val is None or val <= 0:
                    continue
                if str(net).lower() in {"default", "min", "global"}:
                    resolved.track_width_mm = val
                else:
                    resolved.net_widths_mm[str(net)] = val
            continue
        val = _length_mm(raw, unit="mil")
        if val is not None:
            setattr(resolved, attr, val)
            if attr == "clearance_mm":
                resolved.track_to_track_mm = None
    for key, attr in _MM_KEYS.items():
        val = _length_mm(mapping.get(key), unit="mm")
        if val is not None:
            setattr(resolved, attr, val)
            if attr == "clearance_mm":
                resolved.track_to_track_mm = None
    for key in _ANGLE_KEYS:
        val = _finite_float(mapping.get(key))
        if val is not None:
            resolved.min_angle_deg = val
    for key, unit in (("netWidths", "mil"), ("net_widths_mil", "mil"), ("net_widths_mm", "mm")):
        widths = mapping.get(key)
        if isinstance(widths, Mapping):
            for net, raw in widths.items():
                val = _length_mm(raw, unit=unit)
                if val is not None and val > 0:
                    resolved.net_widths_mm[str(net)] = val
    for key in ("pourNet", "pour_net", "groundNets", "ground_nets"):
        nets = _net_list(mapping.get(key))
        if nets:
            resolved.pour_nets = nets


def _design_net_widths_mil(design: Mapping[str, Any]) -> dict[str, float]:
    """``nets.<n>.width``, else ``netClasses[nets.<n>.class].width`` (mil), as the reference."""
    classes: dict[str, float] = {}
    raw_classes = design.get("netClasses")
    if isinstance(raw_classes, Mapping):
        for name, spec in raw_classes.items():
            width = _finite_float(spec.get("width")) if isinstance(spec, Mapping) else None
            if width is not None and width > 0:
                classes[str(name)] = width
    out: dict[str, float] = {}
    raw_nets = design.get("nets")
    if isinstance(raw_nets, Mapping):
        for name, spec in raw_nets.items():
            if not isinstance(spec, Mapping):
                continue
            width = _finite_float(spec.get("width"))
            if width is not None and width > 0:
                out[str(name)] = width
            elif str(spec.get("class", "")) in classes:
                out[str(name)] = classes[str(spec["class"])]
    return out


def _design_no_connect_pins(design: Mapping[str, Any]) -> set[str]:
    """``REF.pin`` for every ``parts[].pins`` entry wired to an NC-style net."""
    pins: set[str] = set()
    parts = design.get("parts")
    if not isinstance(parts, list):
        return pins
    for part in parts:
        if not isinstance(part, Mapping) or not isinstance(part.get("pins"), Mapping):
            continue
        ref = str(part.get("multiUnitBase") or part.get("id") or part.get("designator") or "")
        for num, net in part["pins"].items():
            if ref and isinstance(net, str) and _NC_NET_RE.match(net.strip()):
                pins.add(f"{ref}.{num}")
    return pins


def resolve_dfm_rules(
    board: BoardGeometry,
    *,
    rules: Mapping[str, Any] | None = None,
    design: Mapping[str, Any] | None = None,
    ground_nets: Iterable[str] | None = None,
) -> ResolvedDfmRules:
    """Merge defaults < OTA ``dfm_rules`` < ``BoardDesignRules`` < ``design.json`` < ``rules``.

    ``design`` is an official ``design.json``: ``pcb.rules`` (six keys, mil),
    ``pcb.pour.net``, ``nets``/``netClasses`` widths and ``parts[].pins`` NC pins.
    ``rules`` accepts the same mil keys plus ``*_mm`` equivalents. Board-level EDA
    rules tune spacing, width, edge, ring and angle only; the D009 drill floor stays
    the fab basic-process minimum unless ``design``/``rules`` override it.
    """
    resolved = ResolvedDfmRules()
    ota_rules = get_ota_domain("numeric_rules").get("dfm_rules")
    if isinstance(ota_rules, Mapping):
        _apply_rules(resolved, ota_rules)

    dr = board.design_rules
    if dr is not None:
        for src, attr in (
            ("min_clearance_mm", "clearance_mm"),
            ("track_to_track_mm", "track_to_track_mm"),
            ("min_trace_width_mm", "track_width_mm"),
            ("edge_clearance_mm", "edge_clearance_mm"),
            ("min_annular_ring_mm", "min_ring_mm"),
            ("min_track_angle_deg", "min_angle_deg"),
        ):
            val = _finite_float(getattr(dr, src))
            if val is not None and val > 0:
                setattr(resolved, attr, val)

    if isinstance(design, Mapping):
        pcb = design.get("pcb")
        if isinstance(pcb, Mapping):
            if isinstance(pcb.get("rules"), Mapping):
                _apply_rules(resolved, pcb["rules"])
            pour = pcb.get("pour")
            if isinstance(pour, Mapping) and _net_list(pour.get("net")):
                resolved.pour_nets = _net_list(pour.get("net"))
        for net, width_mil in _design_net_widths_mil(design).items():
            resolved.net_widths_mm[net] = width_mil * MIL_TO_MM
        resolved.no_connect_pins = frozenset(_design_no_connect_pins(design))

    if isinstance(rules, Mapping):
        _apply_rules(resolved, rules)

    if ground_nets is not None and _net_list(list(ground_nets)):
        resolved.pour_nets = _net_list(list(ground_nets))
    return resolved


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def _valid_polygon(
    exterior: tuple[tuple[float, float], ...],
    holes: tuple[tuple[tuple[float, float], ...], ...] = (),
) -> BaseGeometry | None:
    if len(exterior) < 3:
        return None
    geom = Polygon(exterior, [h for h in holes if len(h) >= 3])
    if not geom.is_valid:
        geom = geom.buffer(0)
    return None if geom.is_empty or geom.area <= _EPS else geom


def _all_layers(all_layers: list[str]) -> frozenset[str]:
    return frozenset(all_layers) | {"Multi-Layer"}


def _pad_layers(pad: Pad, all_layers: list[str]) -> frozenset[str]:
    canon = canonical_layer(pad.layer)
    if pad.drill_mm > 0 or canon == "Multi-Layer":
        return _all_layers(all_layers)
    if pad.copper_polygons:
        cp_layers = {canonical_layer(cp.layer) for cp in pad.copper_polygons if cp.layer}
        if "Multi-Layer" in cp_layers:
            return _all_layers(all_layers)
        if cp_layers:
            return frozenset(cp_layers)
    return frozenset({canon})


def _via_layers(via: Via, all_layers: list[str]) -> frozenset[str]:
    start = canonical_layer(via.start_layer)
    end = canonical_layer(via.end_layer)
    if "Multi-Layer" in (start, end):
        return _all_layers(all_layers)
    if start in all_layers and end in all_layers:
        i0, i1 = sorted((all_layers.index(start), all_layers.index(end)))
        if i0 == 0 and i1 == len(all_layers) - 1 and via.hole_type == "through":
            return _all_layers(all_layers)
        return frozenset(all_layers[i0 : i1 + 1])
    if via.hole_type == "through":
        return _all_layers(all_layers)
    return _all_layers(all_layers)


def _midpoint(geom_a: BaseGeometry, geom_b: BaseGeometry) -> tuple[float, float]:
    if geom_a.intersects(geom_b):
        inter = geom_a.intersection(geom_b)
        if not inter.is_empty:
            pt = inter.representative_point()
            return (float(pt.x), float(pt.y))
    ca, cb = geom_a.centroid, geom_b.centroid
    return ((float(ca.x) + float(cb.x)) / 2.0, (float(ca.y) + float(cb.y)) / 2.0)


def _origin_alignment(origin: str) -> tuple[str, str]:
    """Map an EDA text origin to (horizontal, vertical) anchors.

    Word codes follow the reference (``LEFT_BOTTOM``, ``CENTER_MIDDLE``...; with no
    ``TOP``/``MIDDLE`` the anchor is the bottom; empty means centre-middle). Short
    codes (``L``, ``LT``, ``CC``, ``RB``...) read horizontal letter, then optional
    vertical letter; a lone ``L``/``R`` anchors at the baseline.
    """
    code = (origin or "").strip().upper()
    if not code:
        return ("center", "middle")
    if any(word in code for word in ("LEFT", "RIGHT", "CENTER", "TOP", "MIDDLE", "BOTTOM")):
        hor = (
            "left" if code.startswith("LEFT") else "right" if code.startswith("RIGHT") else "center"
        )
        ver = "top" if "TOP" in code else "middle" if "MIDDLE" in code else "bottom"
        return (hor, ver)
    hor = {"L": "left", "R": "right"}.get(code[0], "center")
    if len(code) == 1:
        return (hor, "middle" if hor == "center" else "bottom")
    ver = {"T": "top", "C": "middle", "M": "middle"}.get(code[1], "bottom")
    return (hor, ver)


def silkscreen_text_box(st: SilkscreenText) -> BaseGeometry | None:
    """Estimated board-axis box of a silk string (0.6 x 0.7 em glyph cells, rotated)."""
    rows = (st.text or "").splitlines()
    longest = max((len(r) for r in rows), default=0)
    size = _finite_float(st.font_size_mm) or 0.0
    if longest == 0 or size <= 0:
        return None
    w = longest * size * GLYPH_W_EM
    h = len(rows) * size * GLYPH_H_EM
    hor, ver = _origin_alignment(st.origin)
    x0 = 0.0 if hor == "left" else -w if hor == "right" else -w / 2.0
    y0 = -h if ver == "top" else -h / 2.0 if ver == "middle" else 0.0
    rect = box(x0, y0, x0 + w, y0 + h)
    if abs(st.angle_deg) > 1e-9:
        rect = affinity.rotate(rect, float(st.angle_deg), origin=(0.0, 0.0))
    return box(*affinity.translate(rect, xoff=float(st.x_mm), yoff=float(st.y_mm)).bounds)


def component_body_box(comp: Component, pad_geoms: Iterable[BaseGeometry]) -> BaseGeometry | None:
    """Footprint body box in the part frame, rotated into board coordinates.

    Built from the footprint graphics (strokes grown by half their width), or from
    the part's own pads when it has no graphics, like the reference pads-only
    fallback.
    """
    rad = math.radians(float(comp.angle_deg))
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    ox, oy = float(comp.x_mm), float(comp.y_mm)
    xs: list[float] = []
    ys: list[float] = []

    def _add(px: float, py: float, grow: float) -> None:
        dx, dy = px - ox, py - oy
        lx, ly = dx * cos_a + dy * sin_a, -dx * sin_a + dy * cos_a
        xs.extend((lx - grow, lx + grow))
        ys.extend((ly - grow, ly + grow))

    for graphic in comp.footprint_graphics:
        grow = max(float(graphic.width_mm), 0.0) / 2.0
        for path in graphic.paths_mm:
            for px, py in path:
                _add(float(px), float(py), grow)
    if not xs:
        for geom in pad_geoms:
            for px, py in shp.get_coordinates(geom):
                _add(float(px), float(py), 0.0)
    if not xs:
        return None
    x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
    if x2 - x1 <= _EPS or y2 - y1 <= _EPS:
        return None
    corners = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
    return Polygon([(ox + x * cos_a - y * sin_a, oy + x * sin_a + y * cos_a) for x, y in corners])


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


@dataclass(frozen=True, slots=True)
class _Copper:
    kind: str  # "pad" | "via" | "track" | "pour"
    net: str
    refdes: str
    pin: str
    geom: BaseGeometry
    layers: frozenset[str]
    obj_id: str = ""
    endpoints_mm: tuple[tuple[float, float], tuple[float, float]] | None = None
    has_net: bool = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "has_net", _has_net(self.net))

    @property
    def label(self) -> str:
        if self.kind == "pad":
            return f"pad {self.refdes}.{self.pin}"
        if self.kind in {"pour", "pour_edge_only"}:
            return "copper polygon"
        return self.kind


_DFM_RULE_META_ZH: dict[str, tuple[str, str]] = {
    "D001": (
        "异网铜间距不足或同封装焊盘短路",
        "异网铜距过小或同封装内异网焊盘重叠会在蚀刻或回流焊时发生桥连短路。",
    ),
    "D002": (
        "走线宽度低于最小线宽",
        "过细走线在蚀刻公差下易发生侧蚀断线，或因局部直流电阻过大导致压降与发热。",
    ),
    "D003": (
        "铜皮或过孔距板边过近",
        "走线、过孔或焊盘距板框/内槽边缘过近，在数控铣边或 V 割分板时易产生露铜毛刺或分层短路。",
    ),
    "D004": (
        "多焊盘网络未完全连通",
        "同一网络的多个焊盘之间缺少真实连通铜皮（未布通飞线或仅有空覆铜框未实际填充），制板后将开路。",
    ),
    "D005": (
        "板框缺失或外轮廓退化",
        "缺少闭合板框或外轮廓尺寸退化会导致板厂无法识别有效加工外形边界。",
    ),
    "D006": (
        "参考地网络缺少覆铜平面",
        "主参考地网络缺少覆铜平面会拉长高频回流路径，显著恶化地弹噪声与电磁辐射。",
    ),
    "D007": (
        "金属化焊盘未分配网络",
        "未声明悬空的金属化焊盘缺少网络归属，不会参与连通性与间距核验，可能掩盖漏连风险。",
    ),
    "D008": (
        "过孔外径或钻孔超出工艺范围",
        "过孔焊盘外径超出常规工艺范围或钻孔不小于外径，会导致孔环失效或触发板厂特种工艺拒单。",
    ),
    "D009": (
        "金属化钻孔孔径低于制板下限",
        "过小钻孔会显著增加断刀与孔壁电镀空洞风险，超出常规经济制板钻孔能力。",
    ),
    "D010": (
        "过孔或焊盘孔环宽度不足",
        "单侧孔环过窄在机械钻孔对位偏移时易发生破环断铜，造成层间或插件焊盘导通失效。",
    ),
    "D011": (
        "丝印文字压盖露铜焊盘",
        "丝印油墨印在露铜焊盘上会阻碍焊锡润湿导致虚焊，板厂裁切丝印后也会造成位号字符残缺。",
    ),
    "D012": (
        "同网走线存在锐角折弯",
        "同层同网走线夹角过小易在蚀刻时形成酸角积液过蚀，造成局部线宽变细甚至断线。",
    ),
    "D013": (
        "同面器件封装体轮廓重叠",
        "同面相邻器件封装体物理重叠会在 SMT 贴片或焊接时发生机械顶撞、立碑或无法贴装。",
    ),
    "D014": (
        "器件封装体超出板框边界",
        "非板边伸出型器件超出板框边界，在拼板分板或装入外壳时易发生机械碰撞损坏。",
    ),
}

_LAYER_DISPLAY_ZH: dict[str, str] = {
    "Top Layer": "顶层 (Top Layer)",
    "Bottom Layer": "底层 (Bottom Layer)",
    "Multi-Layer": "通孔多层 (Multi-Layer)",
    "Top Silkscreen": "顶层丝印 (Top Silkscreen)",
    "Bottom Silkscreen": "底层丝印 (Bottom Silkscreen)",
    "Board Outline": "板框层 (Board Outline)",
}


def _layer_zh(layer: str | None) -> str:
    if not layer:
        return "未知层"
    s = str(layer).strip()
    if s in _LAYER_DISPLAY_ZH:
        return _LAYER_DISPLAY_ZH[s]
    if s.startswith("Inner"):
        return f"内电/信号层 ({s})"
    return s


def _fmt_coord_zh(at_mm: tuple[float, float] | None) -> str:
    if at_mm is None:
        return "全板范围（无单一局部坐标）"
    return f"({at_mm[0]:.2f}, {at_mm[1]:.2f} mm)"


def _geom_bbox_mm(geom: BaseGeometry) -> list[float]:
    x0, y0, x1, y1 = geom.bounds
    return [float(x0), float(y0), float(x1), float(y1)]


def _copper_id(item: _Copper) -> str:
    if item.obj_id:
        return item.obj_id
    if item.kind == "pad":
        return f"{item.refdes}.{item.pin}".strip(".") or "PAD"
    return item.kind.upper()


def _copper_subject_zh(item: _Copper, layer: str | None = None) -> str:
    net_txt = f"网络 {item.net}" if item.has_net else "无网络"
    eff_layer = layer or ("Multi-Layer" if "Multi-Layer" in item.layers else min(item.layers))
    lay_txt = _layer_zh(eff_layer)
    cid = _copper_id(item)
    if item.kind == "pad":
        return f"焊盘 {cid}（{net_txt}，{lay_txt}）"
    if item.kind == "via":
        return f"过孔 {cid}（{net_txt}，{lay_txt}）"
    if item.kind in {"pour", "pour_edge_only"}:
        return f"铜皮 {cid}（{net_txt}，{lay_txt}）"
    return f"走线 {cid}（{net_txt}，{lay_txt}）"


def _dfm_meta(
    code: str,
    *,
    object_id: str,
    subject_zh: str,
    message_zh: str,
    fix_zh: str,
    at_mm: tuple[float, float] | None = None,
    measured_value: float | None = None,
    threshold_value: float | None = None,
    limit_op: str = "",
    unit: str = "",
    measured_text_zh: str = "",
    bbox_mm: list[float] | None = None,
    board_global_reason_zh: str = "",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    rule_name_zh, why_zh = _DFM_RULE_META_ZH.get(code, (code, ""))
    is_global = at_mm is None and bool(board_global_reason_zh)
    out: dict[str, Any] = {
        "rule_name_zh": rule_name_zh,
        "why_zh": why_zh,
        "object_id": object_id,
        "subject_zh": subject_zh,
        "coord_text_zh": _fmt_coord_zh(at_mm),
        "location_scope": "board_global" if is_global else ("region" if bbox_mm else "point"),
        "message_zh": message_zh,
        "fix_zh": fix_zh,
    }
    if measured_value is not None:
        out["measured_value"] = measured_value
    if threshold_value is not None:
        out["threshold_value"] = threshold_value
    if limit_op:
        out["limit_op"] = limit_op
    if unit:
        out["unit"] = unit
    if measured_text_zh:
        out["measured_text_zh"] = measured_text_zh
    if bbox_mm is not None:
        out["bbox_mm"] = bbox_mm
    if board_global_reason_zh:
        out["no_locate_reason_zh"] = board_global_reason_zh
    if extra:
        out.update(extra)
    return out


def _has_net(net: str) -> bool:
    return not is_unassigned_net_name(net)


def _nets(*names: str) -> tuple[str, ...]:
    return tuple(sorted({n for n in names if _has_net(n)}))


def _refs(*names: str) -> tuple[str, ...]:
    return tuple(sorted({n for n in names if n}))


def _layers_compatible(a: Collection[str], b: Collection[str]) -> bool:
    return not set(a).isdisjoint(b)


# ---------------------------------------------------------------------------
# Rule passes
# ---------------------------------------------------------------------------


def _check_d001(report: GateReport, copper: list[_Copper], cfg: ResolvedDfmRules) -> None:
    by_layer: dict[str, list[int]] = defaultdict(list)
    for idx, item in enumerate(copper):
        for lname in item.layers:
            by_layer[lname].append(idx)
    seen: set[tuple[int, int]] = set()
    track_gap = cfg.track_to_track_mm or cfg.clearance_mm
    margin = max(track_gap, cfg.clearance_mm)
    # Query both axes in batches, then emit only the original ordered half.
    # GEOS dwithin expands bounds by margin before exact distance checks.
    for k, layer in enumerate(sorted(by_layer)):
        study_progress("gate_clearance", f"铜间距 · {layer}", k, len(by_layer))
        ids = by_layer[layer]
        if len(ids) < 2:
            continue
        geoms = np.asarray([copper[i].geom for i in ids], dtype=object)
        tree = STRtree(geoms)
        for first in checked(range(0, len(ids), 512)):
            rows, cols = tree.query(
                geoms[first : first + 512], predicate="dwithin", distance=margin
            )
            rows += first
            mask = rows < cols
            rows, cols = rows[mask], cols[mask]
            for k in np.lexsort((cols, rows)):
                ia, ib = ids[rows[k]], ids[cols[k]]
                pair = (ia, ib)
                a, b = copper[ia], copper[ib]
                if len(a.layers) > 1 and len(b.layers) > 1:
                    if pair in seen:
                        continue
                    seen.add(pair)
                if "pour_edge_only" in (a.kind, b.kind):
                    continue
                if not a.has_net and not b.has_net:
                    continue
                if a.has_net and a.net == b.net:
                    continue
                if a.kind == b.kind == "pad" and a.refdes and a.refdes == b.refdes:
                    # Internal land-pattern spacing is the footprint's business,
                    # but diff-net pads of one footprint overlapping is a short.
                    if not (a.has_net and b.has_net):
                        continue
                    overlap = float(a.geom.intersection(b.geom).area)
                    if overlap <= _EPS:
                        continue
                    seen.add(pair)
                    at_pt = _midpoint(a.geom, b.geom)
                    pair_bbox = _geom_bbox_mm(a.geom.union(b.geom))
                    obj_id = f"{a.refdes}.{a.pin} ↔ {b.refdes}.{b.pin}"
                    subj_zh = (
                        f"器件 {a.refdes} 同封装焊盘 {a.refdes}.{a.pin}({a.net}) "
                        f"与 {b.refdes}.{b.pin}({b.net})"
                    )
                    report.error(
                        "D001",
                        f"Pads {a.refdes}.{a.pin} ({a.net}) and {b.refdes}.{b.pin} ({b.net}) "
                        "overlap; the land pattern shorts the two nets.",
                        fix=f"Fix the land pattern of {a.refdes}: its own pads must not "
                        "touch across nets.",
                        refdes=(a.refdes,),
                        nets=_nets(a.net, b.net),
                        layer=layer,
                        at_mm=at_pt,
                        metrics=_dfm_meta(
                            "D001",
                            object_id=obj_id,
                            subject_zh=subj_zh,
                            at_mm=at_pt,
                            measured_value=overlap,
                            threshold_value=0.0,
                            limit_op="zero",
                            unit="mm²",
                            measured_text_zh=f"实测重叠 {overlap:.4f} mm² / 要求 = 0 mm²",
                            bbox_mm=pair_bbox,
                            message_zh=(
                                f"{subj_zh} 在 {_layer_zh(layer)} "
                                f"坐标 {_fmt_coord_zh(at_pt)} 处发生重叠"
                                f"（重叠面积 {overlap:.4f} mm²），导致异网直接短路。"
                            ),
                            fix_zh=(
                                f"检查并修正 {a.refdes} 封装焊盘图形或引脚网络分配，"
                                "禁止同封装异网焊盘铜皮交叠。"
                            ),
                            extra={"overlap_area_mm2": overlap, "intra_footprint_short": True},
                        ),
                    )
                    continue
                gap = float(a.geom.distance(b.geom))
                threshold = track_gap if a.kind == b.kind == "track" else cfg.clearance_mm
                if gap >= threshold - _TOL_MM:
                    continue
                seen.add(pair)
                at_pt = _midpoint(a.geom, b.geom)
                pair_bbox = _geom_bbox_mm(a.geom.union(b.geom))
                obj_id = f"{_copper_id(a)} ↔ {_copper_id(b)}"
                subj_a = _copper_subject_zh(a, layer)
                subj_b = _copper_subject_zh(b, layer)
                subj_zh = f"{subj_a} ↔ {subj_b}"
                report.error(
                    "D001",
                    f"{a.label} ({a.net or 'no net'}) is {gap:.4f} mm from {b.label} "
                    f"({b.net or 'no net'}) on {layer}; minimum {threshold:.4f} mm.",
                    fix="Move the parts or reroute the segment to open the gap, or lower "
                    "pcb.rules.clearance for a fine-pitch design.",
                    refdes=_refs(a.refdes, b.refdes),
                    nets=_nets(a.net, b.net),
                    layer=layer,
                    at_mm=at_pt,
                    metrics=_dfm_meta(
                        "D001",
                        object_id=obj_id,
                        subject_zh=subj_zh,
                        at_mm=at_pt,
                        measured_value=gap,
                        threshold_value=threshold,
                        limit_op="min",
                        unit="mm",
                        measured_text_zh=f"实测间距 {gap:.3f} mm / 阈值 ≥ {threshold:.3f} mm",
                        bbox_mm=pair_bbox,
                        message_zh=(
                            f"{subj_a} 与 {subj_b} 在坐标 {_fmt_coord_zh(at_pt)} 处净距实测 "
                            f"{gap:.3f} mm，低于最小安全铜距阈值 {threshold:.3f} mm。"
                        ),
                        fix_zh="拉开异网器件/走线/过孔间距并重建铺铜；若属高密细间距工艺，请在项目规则中核对最小安全间距。",
                        extra={
                            "gap_mm": gap,
                            "threshold_mm": threshold,
                            "pair_kind": f"{a.kind}_{b.kind}",
                        },
                    ),
                )


def _check_d002(report: GateReport, traces: list[TraceSegment], cfg: ResolvedDfmRules) -> None:
    for ti, trace in enumerate(traces, 1):
        floor = max(cfg.track_width_mm, cfg.net_widths_mm.get(trace.net, 0.0))
        if trace.width_mm >= floor - _TOL_MM:
            continue
        layer = canonical_layer(trace.layer)
        at_pt = (
            (trace.start_mm[0] + trace.end_mm[0]) / 2.0,
            (trace.start_mm[1] + trace.end_mm[1]) / 2.0,
        )
        tid = f"T{ti}"
        net_txt = f"网络 {trace.net}" if _has_net(trace.net) else "无网络"
        subj_zh = f"走线 {tid}（{net_txt}，{_layer_zh(layer)}）"
        seg_bbox = [
            min(trace.start_mm[0], trace.end_mm[0]),
            min(trace.start_mm[1], trace.end_mm[1]),
            max(trace.start_mm[0], trace.end_mm[0]),
            max(trace.start_mm[1], trace.end_mm[1]),
        ]
        report.error(
            "D002",
            f"Track on net {trace.net or 'no net'} is {trace.width_mm:.3f} mm wide; "
            f"minimum {floor:.3f} mm.",
            fix="Widen the track to the net or board minimum.",
            nets=_nets(trace.net),
            layer=layer,
            at_mm=at_pt,
            metrics=_dfm_meta(
                "D002",
                object_id=tid,
                subject_zh=subj_zh,
                at_mm=at_pt,
                measured_value=trace.width_mm,
                threshold_value=floor,
                limit_op="min",
                unit="mm",
                measured_text_zh=f"实测线宽 {trace.width_mm:.3f} mm / 阈值 ≥ {floor:.3f} mm",
                bbox_mm=seg_bbox,
                message_zh=(
                    f"{subj_zh} 中点位于 {_fmt_coord_zh(at_pt)}，实测线宽 {trace.width_mm:.3f} mm，"
                    f"低于最小允许线宽阈值 {floor:.3f} mm。"
                ),
                fix_zh=f"将该段走线加宽至 ≥ {floor:.3f} mm，电源或大电流通路按载流余量进一步加宽。",
                extra={"width_mm": trace.width_mm, "threshold_mm": floor},
            ),
        )


def _check_d003(
    report: GateReport,
    copper: list[_Copper],
    outline: BaseGeometry,
    cutouts: list[BaseGeometry],
    cfg: ResolvedDfmRules,
) -> None:
    edges = [outline.exterior, *(cp.exterior for cp in cutouts)]
    inside = outline.buffer(_TOL_MM)
    limit = cfg.edge_clearance_mm - _TOL_MM
    for item in checked(copper):
        geom = item.geom
        c = geom.centroid
        at_pt = (float(c.x), float(c.y))
        eff_layer = "Multi-Layer" if "Multi-Layer" in item.layers else min(item.layers)
        common: dict[str, Any] = {
            "refdes": _refs(item.refdes),
            "nets": _nets(item.net),
            "layer": eff_layer,
            "at_mm": at_pt,
        }
        cid = _copper_id(item)
        subj_zh = _copper_subject_zh(item, eff_layer)
        item_bbox = _geom_bbox_mm(geom)
        crosses = not inside.covers(geom) or any(
            float(geom.intersection(cp).area) > _EPS for cp in cutouts
        )
        if crosses:
            report.error(
                "D003",
                f"{item.label} ({item.net or 'no net'}) crosses the board outline.",
                fix="Move that copper inside the board outline, or enlarge the board.",
                metrics=_dfm_meta(
                    "D003",
                    object_id=cid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=0.0,
                    threshold_value=cfg.edge_clearance_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=f"越出板边 (0.000 mm) / 阈值 ≥ {cfg.edge_clearance_mm:.3f} mm",
                    bbox_mm=item_bbox,
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，铜皮直接越出板框或内槽边界"
                        f"（要求板边最小净距 ≥ {cfg.edge_clearance_mm:.3f} mm）。"
                    ),
                    fix_zh="将该铜图元移回有效板框内部并留足分板安全净空，或按结构需求调整板框轮廓。",
                    extra={"edge_gap_mm": 0.0, "threshold_mm": cfg.edge_clearance_mm},
                ),
                **common,
            )
            continue
        gap = min(float(geom.distance(edge)) for edge in edges)
        if gap < limit:
            report.error(
                "D003",
                f"{item.label} ({item.net or 'no net'}) is {gap:.3f} mm from the board "
                f"edge; minimum {cfg.edge_clearance_mm:.3f} mm.",
                fix="Pull the copper back from the outline or cutout, or enlarge the board.",
                metrics=_dfm_meta(
                    "D003",
                    object_id=cid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=gap,
                    threshold_value=cfg.edge_clearance_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=(
                        f"实测距板边 {gap:.3f} mm / 阈值 ≥ {cfg.edge_clearance_mm:.3f} mm"
                    ),
                    bbox_mm=item_bbox,
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，距板框/内槽边缘实测 {gap:.3f} mm，"
                        f"低于最小板边净距阈值 {cfg.edge_clearance_mm:.3f} mm。"
                    ),
                    fix_zh=(
                        f"将该过孔/走线/焊盘向板内平移至距板边 ≥ {cfg.edge_clearance_mm:.3f} mm，"
                        "避免铣边或 V 割分板时露铜毛刺。"
                    ),
                    extra={"edge_gap_mm": gap, "threshold_mm": cfg.edge_clearance_mm},
                ),
                **common,
            )


def _contact_candidates(tree: STRtree, geom: BaseGeometry):
    """Bounding-box filter only. The caller checks exact distances and layer spans."""
    x0, y0, x1, y1 = geom.bounds
    margin = _TOUCH_MM + _EPS
    return tree.query(box(x0 - margin, y0 - margin, x1 + margin, y1 + margin))


def _check_d004(
    report: GateReport,
    board: BoardGeometry,
    copper: list[_Copper],
    all_layers: list[str],
) -> int:
    """Union-find over same-net copper. Returns how many pads a filled pour joined."""

    def _routable(net: str) -> bool:
        return _has_net(net) and not _NC_NET_RE.match(net.strip())

    items_by_net: dict[str, list[_Copper]] = defaultdict(list)
    for item in checked(copper):
        if item.kind not in {"pour", "pour_edge_only"} and _routable(item.net):
            items_by_net[item.net].append(item)
    fills_by_net: dict[str, list[tuple[BaseGeometry, frozenset[str]]]] = defaultdict(list)
    for poly in checked(board.polygons):
        if not _routable(poly.net):
            continue
        geom = _valid_polygon(poly.exterior_mm, poly.holes_mm)
        if geom is None:
            continue
        canon = canonical_layer(poly.layer)
        layers = _all_layers(all_layers) if canon == "Multi-Layer" else frozenset({canon})
        fills_by_net[poly.net].append((geom, layers))

    pour_joined_pads = 0
    for n, net in enumerate(sorted(items_by_net)):
        study_progress("gate_routing", f"连通检查 · {net}", n, len(items_by_net))
        items = items_by_net[net]
        pad_ids = [i for i, it in enumerate(items) if it.kind == "pad"]
        if len(pad_ids) < 2:
            continue
        fills = fills_by_net.get(net, [])
        n_items = len(items)
        uf = _UnionFind(n_items + len(fills))
        # Limit the batch size even for high-fanout planes.
        geoms = np.asarray([item.geom for item in items], dtype=object)
        tree = STRtree(geoms)
        for first in checked(range(0, n_items, 512)):
            rows, cols = tree.query(
                geoms[first : first + 512], predicate="dwithin", distance=_TOUCH_MM
            )
            rows += first
            mask = rows < cols
            for i, j in zip(rows[mask].tolist(), cols[mask].tolist(), strict=True):
                a, b = items[i], items[j]
                if a.kind == b.kind == "pad":
                    continue
                if _layers_compatible(a.layers, b.layers):
                    uf.union(i, j)
        fill_tree = STRtree([f for f, _ in fills]) if len(fills) > 1 else None
        for k, (fill, fill_layers) in enumerate(fills):
            node = n_items + k
            shp.prepare(fill)
            for hit in _contact_candidates(tree, fill):
                i = int(hit)
                item = items[i]
                if not _layers_compatible(item.layers, fill_layers):
                    continue
                if item.kind == "pad":
                    # A pour joins a pad only where its copper actually overlaps it:
                    # a border ring around the pad or a fill on another layer does not.
                    if fill.disjoint(item.geom):
                        continue
                    overlap = item.geom if fill.covers(item.geom) else fill.intersection(item.geom)
                    if float(overlap.area) > _EPS:
                        uf.union(node, i)
                        pour_joined_pads += 1
                elif fill.intersects(item.geom) or fill.distance(item.geom) <= _TOUCH_MM:
                    uf.union(node, i)
            if fill_tree is None:
                continue
            for hit in fill_tree.query(fill):
                k2 = int(hit)
                if k2 <= k:
                    continue
                other, other_layers = fills[k2]
                if _layers_compatible(fill_layers, other_layers) and fill.intersects(other):
                    uf.union(node, n_items + k2)

        groups = {uf.find(i) for i in pad_ids}
        if len(groups) <= 1:
            continue
        first = items[pad_ids[0]].geom.centroid
        at_pt = (float(first.x), float(first.y))
        sample_pads = ", ".join(_copper_id(items[i]) for i in pad_ids[:4])
        if len(pad_ids) > 4:
            sample_pads += f" 等 {len(pad_ids)} 个焊盘"
        subj_zh = f"网络 {net}（{sample_pads}）"
        report.error(
            "D004",
            f"Net {net} is not fully routed ({len(pad_ids)} pads in {len(groups)} "
            "disconnected groups).",
            fix="Connect the isolated pad groups with tracks and vias, or rebuild a filled "
            "pour on the pads' layer that actually covers them.",
            refdes=_refs(*(items[i].refdes for i in pad_ids)),
            nets=(net,),
            at_mm=at_pt,
            metrics=_dfm_meta(
                "D004",
                object_id=f"NET:{net}",
                subject_zh=subj_zh,
                at_mm=at_pt,
                measured_value=float(len(groups)),
                threshold_value=1.0,
                limit_op="max",
                unit="组",
                measured_text_zh=(
                    f"实测分裂为 {len(groups)} 个孤立铜皮组"
                    f"（共 {len(pad_ids)} 个焊盘）/ 要求 = 1 组连通"
                ),
                message_zh=(
                    f"网络 {net} 未完全连通：共 {len(pad_ids)} 个焊盘（{sample_pads}）分裂为 "
                    f"{len(groups)} 个互不导通的铜皮组，首个焊盘位于 {_fmt_coord_zh(at_pt)}。"
                ),
                fix_zh=(
                    "使用走线或过孔连接孤立焊盘组；若依赖覆铜连接，"
                    "请在焊盘所在铜层按 Shift+B 重新填充覆铜并确认真实覆盖焊盘。"
                ),
                extra={
                    "pad_count": len(pad_ids),
                    "group_count": len(groups),
                    "filled_pour_count": len(fills),
                },
            ),
        )
    return pour_joined_pads


def _check_d006(
    report: GateReport, board: BoardGeometry, cfg: ResolvedDfmRules, *, placed_only: bool
) -> None:
    pour_nets = {p.net for p in board.pours} | {p.net for p in board.polygons}
    pour_nets.discard("")
    pad_nets = {p.net for p in board.pads}
    for net in cfg.pour_nets:
        if net not in pad_nets:
            continue  # a board without the plane net is not asked for one
        if pour_nets and net not in pour_nets:
            total_pours = len(board.pours) + len(board.polygons)
            report.warning(
                "D006",
                f"The board has copper pours, but none on net {net}.",
                fix=f"Set the pour's net to {net}, or judge with the board's real plane net.",
                nets=(net,),
                metrics=_dfm_meta(
                    "D006",
                    object_id=f"POUR:{net}",
                    subject_zh=f"全板覆铜平面（目标地网络 {net}）",
                    measured_value=0.0,
                    threshold_value=1.0,
                    limit_op="min",
                    unit="处",
                    measured_text_zh=(
                        f"{net} 覆铜 0 处（板上其他网络覆铜 {total_pours} 处）/ 要求 ≥ 1 处"
                    ),
                    board_global_reason_zh=(
                        f"全板级覆铜平面检查项（板上未检出网络 {net} 的覆铜，无单一局部坐标）"
                    ),
                    message_zh=(
                        f"板上已存在 {total_pours} 处覆铜，"
                        f"但主参考地网络 {net} 没有任何覆铜平面（全板级检查）。"
                    ),
                    fix_zh=(
                        f"将参考地覆铜区域的网络属性设为 {net} 并重建铺铜，"
                        "或在规则中指定实际主参考地网络。"
                    ),
                    extra={"pour_count": total_pours},
                ),
            )
        elif not pour_nets and not placed_only:
            report.warning(
                "D006",
                f"No copper pour on the board (expected a {net} plane).",
                fix=f"Add and rebuild a {net} pour, or record why a plane is not required.",
                nets=(net,),
                metrics=_dfm_meta(
                    "D006",
                    object_id=f"POUR:{net}",
                    subject_zh=f"全板覆铜平面（目标地网络 {net}）",
                    measured_value=0.0,
                    threshold_value=1.0,
                    limit_op="min",
                    unit="处",
                    measured_text_zh=f"全板覆铜 0 处 / 要求 {net} 覆铜 ≥ 1 处",
                    board_global_reason_zh=(
                        "全板级覆铜平面检查项（全板尚无任何覆铜，无单一局部坐标）"
                    ),
                    message_zh=(
                        f"全板未检出任何覆铜区域（预期至少包含网络 {net} 的参考地覆铜平面）。"
                    ),
                    fix_zh=f"在顶/底层或内电层为网络 {net} 绘制覆铜区域并执行重建铺铜。",
                    extra={"pour_count": 0},
                ),
            )


def _check_d007(report: GateReport, pads: list[Pad], cfg: ResolvedDfmRules) -> None:
    orphan = [
        p
        for p in pads
        if p.plated and not _has_net(p.net) and f"{p.refdes}.{p.pin}" not in cfg.no_connect_pins
    ]
    if not orphan:
        return
    names = " ".join(f"{p.refdes}.{p.pin}" for p in orphan[:6])
    names_zh = "、".join(f"{p.refdes}.{p.pin}" for p in orphan[:6])
    if len(orphan) > 6:
        names_zh += f" 等共 {len(orphan)} 个焊盘"
    real_orphan = next((p for p in orphan if not p.is_placeholder), None)
    at_pt = None if orphan[0].is_placeholder else (orphan[0].x_mm, orphan[0].y_mm)
    if at_pt is None and real_orphan is not None:
        at_pt = (real_orphan.x_mm, real_orphan.y_mm)
    report.warning(
        "D007",
        f"{len(orphan)} pad(s) have no net: {names}",
        fix="Restore the pin-to-net mapping, or declare the pin as no-connect.",
        refdes=_refs(*(p.refdes for p in orphan)),
        at_mm=at_pt,
        metrics=_dfm_meta(
            "D007",
            object_id=", ".join(f"{p.refdes}.{p.pin}" for p in orphan[:4]),
            subject_zh=f"无网络金属化焊盘（{names_zh}）",
            at_mm=at_pt,
            measured_value=float(len(orphan)),
            threshold_value=0.0,
            limit_op="zero",
            unit="个",
            measured_text_zh=f"无网络焊盘 {len(orphan)} 个 / 要求 = 0 个",
            board_global_reason_zh=""
            if at_pt is not None
            else "占位焊盘缺少物理封装坐标，无法在画布单点定位",
            message_zh=(
                f"共 {len(orphan)} 个金属化焊盘未分配网络：{names_zh}"
                + (f"（首个焊盘坐标 {_fmt_coord_zh(at_pt)}）。" if at_pt is not None else "。")
            ),
            fix_zh=(
                "从原理图更新 PCB 恢复引脚网络映射；"
                "若确为悬空空脚，请在原理图中放置不连接（NC）标记。"
            ),
            extra={"pad_count": len(orphan)},
        ),
    )


def _check_vias(report: GateReport, vias: list[Via], cfg: ResolvedDfmRules) -> None:
    for vi, via in enumerate(vias, 1):
        vid = f"V{vi}"
        at_pt = (via.x_mm, via.y_mm)
        common: dict[str, Any] = {
            "nets": _nets(via.net),
            "layer": "Multi-Layer",
            "at_mm": at_pt,
        }
        net_txt = f"网络 {via.net}" if _has_net(via.net) else "无网络"
        subj_zh = f"过孔 {vid}（{net_txt}，{_layer_zh('Multi-Layer')}）"
        where = f"Via at ({via.x_mm:.3f}, {via.y_mm:.3f})"
        if (
            via.pad_mm < cfg.via_min_mm - _TOL_MM
            or via.pad_mm > cfg.via_max_mm + _TOL_MM
            or via.drill_mm >= via.pad_mm
        ):
            range_txt = f"[{cfg.via_min_mm:.3f}, {cfg.via_max_mm:.3f}] mm 且外径 > 钻孔"
            report.warning(
                "D008",
                f"{where} has diameter {via.pad_mm:.3f} mm and drill {via.drill_mm:.3f} mm.",
                fix=f"Keep the via diameter within {cfg.via_min_mm:.3f}-{cfg.via_max_mm:.3f} mm "
                "with drill < diameter.",
                metrics=_dfm_meta(
                    "D008",
                    object_id=vid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=via.pad_mm,
                    threshold_value=cfg.via_min_mm
                    if via.pad_mm < cfg.via_min_mm
                    else cfg.via_max_mm,
                    limit_op="range",
                    unit="mm",
                    measured_text_zh=(
                        f"实测外径 {via.pad_mm:.3f} mm、钻孔 {via.drill_mm:.3f} mm "
                        f"/ 要求外径 {range_txt}"
                    ),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，实测外径 {via.pad_mm:.3f} mm、"
                        f"钻孔 {via.drill_mm:.3f} mm，超出常规过孔外径范围 {range_txt}。"
                    ),
                    fix_zh=(
                        f"将过孔 {vid} 外径调整至 "
                        f"{cfg.via_min_mm:.3f}–{cfg.via_max_mm:.3f} mm 范围内，"
                        "并保持外径显著大于钻孔直径。"
                    ),
                    extra={"pad_mm": via.pad_mm, "drill_mm": via.drill_mm, "via_id": vid},
                ),
                **common,
            )
        if via.drill_mm < cfg.min_drill_mm - _TOL_MM:
            report.error(
                "D009",
                f"{where} on net {via.net or 'no net'} has a {via.drill_mm:.3f} mm drill; "
                f"minimum {cfg.min_drill_mm:.3f} mm.",
                fix=f"Raise the via drill to {cfg.min_drill_mm:.3f} mm or more.",
                metrics=_dfm_meta(
                    "D009",
                    object_id=vid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=via.drill_mm,
                    threshold_value=cfg.min_drill_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=(
                        f"实测钻孔 {via.drill_mm:.3f} mm / 阈值 ≥ {cfg.min_drill_mm:.3f} mm"
                    ),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，"
                        f"实测钻孔直径 {via.drill_mm:.3f} mm，"
                        f"低于常规制板最小钻孔阈值 {cfg.min_drill_mm:.3f} mm。"
                    ),
                    fix_zh=(
                        f"将过孔 {vid} 钻孔直径增大至 ≥ {cfg.min_drill_mm:.3f} mm"
                        "（同时相应放大过孔外径）。"
                    ),
                    extra={
                        "drill_mm": via.drill_mm,
                        "threshold_mm": cfg.min_drill_mm,
                        "via_id": vid,
                    },
                ),
                **common,
            )
        ring = (via.pad_mm - via.drill_mm) / 2.0
        if ring < cfg.min_ring_mm - _TOL_MM:
            report.warning(
                "D010",
                f"{where} has a {ring:.3f} mm annular ring (diameter {via.pad_mm:.3f}, drill "
                f"{via.drill_mm:.3f}); minimum {cfg.min_ring_mm:.3f} mm.",
                fix="Enlarge the via diameter or shrink its drill so the ring reaches the minimum.",
                metrics=_dfm_meta(
                    "D010",
                    object_id=vid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=ring,
                    threshold_value=cfg.min_ring_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=(
                        f"实测孔环 {ring:.3f} mm"
                        f"（外径 {via.pad_mm:.3f} / 钻孔 {via.drill_mm:.3f} mm）"
                        f"/ 阈值 ≥ {cfg.min_ring_mm:.3f} mm"
                    ),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，单侧孔环实测 {ring:.3f} mm"
                        f"（外径 {via.pad_mm:.3f} mm，钻孔 {via.drill_mm:.3f} mm），"
                        f"低于最小孔环阈值 {cfg.min_ring_mm:.3f} mm。"
                    ),
                    fix_zh=(
                        f"增大过孔 {vid} 外径或减小钻孔，"
                        f"使单侧孔环宽度达到 ≥ {cfg.min_ring_mm:.3f} mm。"
                    ),
                    extra={
                        "annular_ring_mm": ring,
                        "threshold_mm": cfg.min_ring_mm,
                        "pad_mm": via.pad_mm,
                        "drill_mm": via.drill_mm,
                        "via_id": vid,
                    },
                ),
                **common,
            )


def _check_pad_holes(report: GateReport, pads: list[Pad], cfg: ResolvedDfmRules) -> None:
    for pad in pads:
        if pad.is_placeholder or pad.drill_mm <= 0:
            continue
        at_pt = (pad.x_mm, pad.y_mm)
        pid = f"{pad.refdes}.{pad.pin}".strip(".") or "PAD"
        net_txt = f"网络 {pad.net}" if _has_net(pad.net) else "无网络"
        subj_zh = f"通孔焊盘 {pid}（{net_txt}，{_layer_zh('Multi-Layer')}）"
        common: dict[str, Any] = {
            "refdes": _refs(pad.refdes),
            "nets": _nets(pad.net),
            "layer": "Multi-Layer",
            "at_mm": at_pt,
        }
        if pad.drill_mm < cfg.min_drill_mm - _TOL_MM:
            report.error(
                "D009",
                f"Pad {pad.refdes}.{pad.pin} is drilled {pad.drill_mm:.3f} mm; minimum "
                f"{cfg.min_drill_mm:.3f} mm.",
                fix="Use a footprint whose through-hole drills meet the minimum; smaller "
                "drills need a special fab capability.",
                metrics=_dfm_meta(
                    "D009",
                    object_id=pid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=pad.drill_mm,
                    threshold_value=cfg.min_drill_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=(
                        f"实测钻孔 {pad.drill_mm:.3f} mm / 阈值 ≥ {cfg.min_drill_mm:.3f} mm"
                    ),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，"
                        f"实测钻孔直径 {pad.drill_mm:.3f} mm，"
                        f"低于最小钻孔阈值 {cfg.min_drill_mm:.3f} mm。"
                    ),
                    fix_zh=f"修改封装将焊盘 {pid} 的钻孔直径放大至 ≥ {cfg.min_drill_mm:.3f} mm。",
                    extra={"drill_mm": pad.drill_mm, "threshold_mm": cfg.min_drill_mm},
                ),
                **common,
            )
        if not pad.plated:
            continue  # an unplated hole has no ring
        copper = pad_copper_polygon(pad)
        drill = pad_drill_polygon(pad)
        if pad.copper_polygons and copper is not None and drill is not None:
            ring = float(drill.distance(copper.exterior)) if copper.covers(drill) else 0.0
        else:
            ring = (min(pad.width_mm, pad.height_mm) - pad.drill_mm) / 2.0
        if ring < cfg.min_ring_mm - _TOL_MM:
            report.warning(
                "D010",
                f"Pad {pad.refdes}.{pad.pin} has a {ring:.3f} mm annular ring (drill "
                f"{pad.drill_mm:.3f} mm); minimum {cfg.min_ring_mm:.3f} mm.",
                fix="Grow the pad copper in the footprint so the ring reaches the minimum.",
                metrics=_dfm_meta(
                    "D010",
                    object_id=pid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=ring,
                    threshold_value=cfg.min_ring_mm,
                    limit_op="min",
                    unit="mm",
                    measured_text_zh=(
                        f"实测孔环 {ring:.3f} mm（钻孔 {pad.drill_mm:.3f} mm）"
                        f"/ 阈值 ≥ {cfg.min_ring_mm:.3f} mm"
                    ),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，单侧孔环实测 {ring:.3f} mm"
                        f"（钻孔 {pad.drill_mm:.3f} mm），"
                        f"低于最小孔环阈值 {cfg.min_ring_mm:.3f} mm。"
                    ),
                    fix_zh=(
                        f"在封装中增大焊盘 {pid} 的铜环尺寸，"
                        f"使单侧孔环宽度 ≥ {cfg.min_ring_mm:.3f} mm。"
                    ),
                    extra={
                        "annular_ring_mm": ring,
                        "threshold_mm": cfg.min_ring_mm,
                        "drill_mm": pad.drill_mm,
                    },
                ),
                **common,
            )


def _exposed_pad_geom(pad: Pad, copper: BaseGeometry, board: BoardGeometry) -> BaseGeometry | None:
    """Exposed pad metal: the copper, shrunk when the mask expansion is negative."""
    exp = pad.solder_mask_expansion_mm
    if exp is None and board.design_rules is not None:
        exp = board.design_rules.solder_mask_expansion_mm
    if exp is None or exp >= 0:
        return copper
    opening = copper.buffer(float(exp))
    return None if opening.is_empty else opening


def _check_d011(
    report: GateReport,
    board: BoardGeometry,
    pads: list[tuple[Pad, BaseGeometry, frozenset[str]]],
) -> None:
    by_side: dict[str, list[tuple[Pad, BaseGeometry]]] = {"top": [], "bottom": []}
    for pad, geom, layers in pads:
        exposed = _exposed_pad_geom(pad, geom, board)
        if exposed is None:
            continue
        sides = {layer_side(name) for name in layers}
        for side in ("top", "bottom"):
            if side in sides or "both" in sides:
                by_side[side].append((pad, exposed))
    trees = {side: STRtree([g for _, g in items]) for side, items in by_side.items() if items}
    for st in board.silkscreen_texts:
        side = layer_side(st.layer)
        if side not in trees:
            continue
        text_box = silkscreen_text_box(st)
        if text_box is None:
            continue
        items = by_side[side]
        for hit in sorted(int(h) for h in trees[side].query(text_box)):
            pad, geom = items[hit]
            overlap = float(text_box.intersection(geom).area)
            if overlap <= _EPS:
                continue
            label = st.text if len(st.text) <= 20 else f"{st.text[:20]}..."
            at_pt = _midpoint(text_box, geom)
            pid = f"{pad.refdes}.{pad.pin}".strip(".") or "PAD"
            side_zh = "顶层丝印" if side == "top" else "底层丝印"
            subj_zh = f'{side_zh} "{label}" ↔ 焊盘 {pid}'
            report.warning(
                "D011",
                f'Silkscreen "{label}" at ({st.x_mm:.3f}, {st.y_mm:.3f}) ({side} silk) '
                f"overlaps pad {pad.refdes}.{pad.pin}.",
                fix="Move the text into the silk-safe gap between pads; silk must not print "
                "on exposed copper.",
                refdes=_refs(pad.refdes),
                nets=_nets(pad.net),
                layer=st.layer,
                at_mm=at_pt,
                metrics=_dfm_meta(
                    "D011",
                    object_id=pid,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=overlap,
                    threshold_value=0.0,
                    limit_op="zero",
                    unit="mm²",
                    measured_text_zh=f"实测压盖面积 {overlap:.3f} mm² / 要求 = 0 mm²",
                    bbox_mm=_geom_bbox_mm(text_box.union(geom)),
                    message_zh=(
                        f'{side_zh}文字 "{label}" 在坐标 {_fmt_coord_zh(at_pt)} 处压盖露铜焊盘 '
                        f"{pid}（重叠面积 {overlap:.3f} mm²）。"
                    ),
                    fix_zh=f'将丝印文字 "{label}" 移至焊盘外的绿油安全区，避免油墨上焊盘影响焊接。',
                    extra={"overlap_area_mm2": overlap, "silk_text": label},
                ),
            )
            break  # one finding per text string


def _check_d012(report: GateReport, traces: list[TraceSegment], cfg: ResolvedDfmRules) -> None:
    joints: dict[tuple[str, str, int, int], list[tuple[int, float, float]]] = defaultdict(list)
    for ti, t in enumerate(traces):
        if not _has_net(t.net):
            continue
        (x1, y1), (x2, y2) = t.start_mm, t.end_mm
        layer = canonical_layer(t.layer)
        for (x, y), (vx, vy) in (((x1, y1), (x2 - x1, y2 - y1)), ((x2, y2), (x1 - x2, y1 - y2))):
            joints[(t.net, layer, round(x * 1e4), round(y * 1e4))].append((ti, vx, vy))
    seen: set[tuple[int, int]] = set()
    for (net, layer, qx, qy), arms in sorted(joints.items()):
        for i, (ti, ax, ay) in enumerate(arms):
            for tj, bx, by in arms[i + 1 :]:
                pair = (min(ti, tj), max(ti, tj))
                if ti == tj or pair in seen:
                    continue
                l1, l2 = math.hypot(ax, ay), math.hypot(bx, by)
                if l1 < 1e-9 or l2 < 1e-9:
                    continue
                cos_t = max(-1.0, min(1.0, (ax * bx + ay * by) / (l1 * l2)))
                angle = math.degrees(math.acos(cos_t))
                if angle < MIN_JOIN_ANGLE_DEG or angle >= cfg.min_angle_deg - 1e-3:
                    continue
                seen.add(pair)
                x, y = qx / 1e4, qy / 1e4
                at_pt = (x, y)
                obj_id = f"T{pair[0] + 1}∠T{pair[1] + 1}"
                subj_zh = f"走线拐点 {obj_id}（网络 {net}，{_layer_zh(layer)}）"
                report.warning(
                    "D012",
                    f"Net {net} bends {angle:.0f} deg at ({x:.3f}, {y:.3f}) on {layer}; "
                    f"minimum {cfg.min_angle_deg:.0f} deg.",
                    fix="Reroute that corner as a 45 deg chamfer or an arc (segments meeting "
                    f"at >= {cfg.min_angle_deg:.0f} deg).",
                    nets=(net,),
                    layer=layer,
                    at_mm=at_pt,
                    metrics=_dfm_meta(
                        "D012",
                        object_id=obj_id,
                        subject_zh=subj_zh,
                        at_mm=at_pt,
                        measured_value=angle,
                        threshold_value=cfg.min_angle_deg,
                        limit_op="min",
                        unit="°",
                        measured_text_zh=f"实测夹角 {angle:.1f}° / 阈值 ≥ {cfg.min_angle_deg:.0f}°",
                        message_zh=(
                            f"{subj_zh} 在坐标 {_fmt_coord_zh(at_pt)} 处呈 {angle:.1f}° 锐角折弯，"
                            f"低于最小走线夹角阈值 {cfg.min_angle_deg:.0f}°。"
                        ),
                        fix_zh=(
                            "将该锐角拐点改为 45° 斜角倒角或圆弧过渡"
                            f"（使夹角 ≥ {cfg.min_angle_deg:.0f}°）。"
                        ),
                        extra={"angle_deg": angle, "threshold_deg": cfg.min_angle_deg},
                    ),
                )


def _check_bodies(
    report: GateReport,
    board: BoardGeometry,
    pad_geoms: Mapping[str, list[BaseGeometry]],
    outline: BaseGeometry | None,
) -> int:
    bodies: list[tuple[Component, BaseGeometry, str]] = []
    for comp in sorted(board.components, key=lambda c: (c.refdes, c.component_id)):
        body = component_body_box(comp, pad_geoms.get(comp.refdes, ()))
        if body is not None:
            bodies.append((comp, body, layer_side(comp.layer) or "top"))

    body_tree = STRtree([g for _, g, _ in bodies])
    for i, (ca, ga, sa) in enumerate(bodies):
        for j in sorted(body_tree.query(ga)):
            if j <= i:
                continue
            cb, gb, sb = bodies[j]
            if sa != sb or (ca.refdes and ca.refdes == cb.refdes):
                continue
            overlap = float(ga.intersection(gb).area)
            if overlap <= _EPS:
                continue
            at_pt = _midpoint(ga, gb)
            layer = canonical_layer(ca.layer)
            obj_id = f"{ca.refdes} ↔ {cb.refdes}"
            subj_zh = f"器件 {ca.refdes} 与 {cb.refdes}（{_layer_zh(layer)}）"
            report.error(
                "D013",
                f"Footprints {ca.refdes} and {cb.refdes} overlap ({overlap:.3f} mm^2).",
                fix="Move one of them so the footprint bodies do not intersect.",
                refdes=_refs(ca.refdes, cb.refdes),
                layer=layer,
                at_mm=at_pt,
                metrics=_dfm_meta(
                    "D013",
                    object_id=obj_id,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=overlap,
                    threshold_value=0.0,
                    limit_op="zero",
                    unit="mm²",
                    measured_text_zh=f"实测重叠面积 {overlap:.3f} mm² / 要求 = 0 mm²",
                    bbox_mm=_geom_bbox_mm(ga.union(gb)),
                    message_zh=(
                        f"{subj_zh} 在坐标 {_fmt_coord_zh(at_pt)} 处封装体包围盒重叠"
                        f"（重叠面积 {overlap:.3f} mm²）。"
                    ),
                    fix_zh=(
                        f"调整 {ca.refdes} 或 {cb.refdes} 的摆放位置与旋转角度，"
                        "消除同面器件本体交叠。"
                    ),
                    extra={"overlap_area_mm2": overlap},
                ),
            )

    if outline is not None:
        inside = outline.buffer(_TOL_MM)
        for comp, body, _ in bodies:
            if inside.covers(body):
                continue
            at_pt = (comp.x_mm, comp.y_mm)
            layer = canonical_layer(comp.layer)
            outside_area = float(body.difference(outline).area)
            subj_zh = f"器件 {comp.refdes}（{_layer_zh(layer)}）"
            report.error(
                "D014",
                f"Footprint {comp.refdes} extends past the board outline.",
                fix=f"Move {comp.refdes} inside the board outline, or enlarge the board.",
                refdes=_refs(comp.refdes),
                layer=layer,
                at_mm=at_pt,
                metrics=_dfm_meta(
                    "D014",
                    object_id=comp.refdes,
                    subject_zh=subj_zh,
                    at_mm=at_pt,
                    measured_value=outside_area,
                    threshold_value=0.0,
                    limit_op="zero",
                    unit="mm²",
                    measured_text_zh=f"实测越界 {outside_area:.3f} mm² / 要求 = 0 mm²",
                    bbox_mm=_geom_bbox_mm(body),
                    message_zh=(
                        f"{subj_zh} 位于 {_fmt_coord_zh(at_pt)}，封装体轮廓超出板框边界"
                        f"（越界面积 {outside_area:.3f} mm²）。"
                    ),
                    fix_zh=(
                        f"将器件 {comp.refdes} 移回有效板框内；"
                        "若为板边接口伸出结构，请核对外壳装配余量。"
                    ),
                    extra={"outside_area_mm2": outside_area},
                ),
            )
    return len(bodies)


def _resolve_outline(
    report: GateReport, board: BoardGeometry
) -> tuple[BaseGeometry | None, list[BaseGeometry]]:
    """D005: outline missing, or its bounding box under 100 mil on a side."""
    if board.outline is None or len(board.outline.exterior_mm) < 3:
        report.error(
            "D005",
            "No board outline in the PCB document.",
            fix="Draw a closed board outline.",
            layer="Board Outline",
            metrics=_dfm_meta(
                "D005",
                object_id="BOARD_OUTLINE",
                subject_zh="板框外轮廓 (Board Outline)",
                measured_value=0.0,
                threshold_value=MIN_OUTLINE_SIDE_MM,
                limit_op="min",
                unit="mm",
                measured_text_zh=f"未检出闭合板框 / 要求长宽 ≥ {MIN_OUTLINE_SIDE_MM:.2f} mm",
                board_global_reason_zh="板框缺失属于全板级外形问题，无单一局部违规坐标",
                message_zh="当前 PCB 文档未检出有效闭合板框外轮廓（全板级检查）。",
                fix_zh="在板框层（Board Outline）绘制完整、连续闭合的板外形边框。",
            ),
        )
        return None, []
    xs = [p[0] for p in board.outline.exterior_mm]
    ys = [p[1] for p in board.outline.exterior_mm]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    outline = _valid_polygon(board.outline.exterior_mm)
    if outline is None or w < MIN_OUTLINE_SIDE_MM or h < MIN_OUTLINE_SIDE_MM:
        report.error(
            "D005",
            f"Board outline is degenerate ({w:.3f} x {h:.3f} mm).",
            fix="Draw a closed, non-self-intersecting board outline.",
            layer="Board Outline",
            metrics=_dfm_meta(
                "D005",
                object_id="BOARD_OUTLINE",
                subject_zh="板框外轮廓 (Board Outline)",
                measured_value=min(w, h),
                threshold_value=MIN_OUTLINE_SIDE_MM,
                limit_op="min",
                unit="mm",
                measured_text_zh=(
                    f"实测板框 {w:.3f} × {h:.3f} mm / 要求各边 ≥ {MIN_OUTLINE_SIDE_MM:.2f} mm"
                ),
                board_global_reason_zh="板框尺寸退化属于全板级外形问题，无单一局部违规坐标",
                message_zh=(
                    f"板框外轮廓尺寸退化或自交无效（实测 {w:.3f} × {h:.3f} mm，"
                    f"要求各边长 ≥ {MIN_OUTLINE_SIDE_MM:.2f} mm）。"
                ),
                fix_zh="清理板框层重复、自交或碎线段，重绘闭合有效的板外形轮廓。",
                extra={"width_mm": w, "height_mm": h},
            ),
        )
        return None, []
    cutouts = [g for ring in board.outline.cutouts_mm if (g := _valid_polygon(ring)) is not None]
    return outline, cutouts


def _effective_weights() -> dict[str, float]:
    ota_weights = get_ota_domain("numeric_rules").get("dfm_weights")
    if isinstance(ota_weights, Mapping) and ota_weights:
        return {**DFM_RULE_WEIGHTS, **{str(k): float(v) for k, v in ota_weights.items()}}
    return dict(DFM_RULE_WEIGHTS)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run_copper_dfm(
    board: BoardGeometry,
    *,
    rules: Mapping[str, Any] | None = None,
    design: Mapping[str, Any] | None = None,
    ground_nets: Iterable[str] | None = None,
    strict: bool = False,
    placed_only: bool | None = None,
) -> dict[str, Any]:
    """Run D001-D014 and return a ``GateReport`` dict (gate ``dfm``).

    ``summary.score`` is ``100 - sum(weight)`` over the final findings, clamped at 0.
    ``placed_only`` skips D004 and the "no pour at all" D006 case, as the reference
    does for placement deliverables. ``None`` (auto) means placed-only when the board
    has no tracks, vias, filled copper or pour outlines.
    """
    report = GateReport(
        "dfm",
        scope="Local copper DRC and DFM precheck (D001-D014), 100 - sum(weight) score.",
        strict=strict,
    )
    if not isinstance(board, BoardGeometry):
        report.not_runnable("No board geometry was supplied.")
        return report.build()

    cfg = resolve_dfm_rules(board, rules=rules, design=design, ground_nets=ground_nets)
    report_missing_pad_geometry(report, board)
    vias = physical_vias(board)
    if placed_only is None:
        placed_only = not (board.traces or vias or board.polygons or board.pours)
    all_layers = ordered_copper_layers(board)

    copper: list[_Copper] = []
    pad_entries: list[tuple[Pad, BaseGeometry, frozenset[str]]] = []
    pad_geoms: dict[str, list[BaseGeometry]] = defaultdict(list)
    for pad in checked(board.pads):
        geom = pad_copper_polygon(pad)
        if geom is None:
            continue
        layers = _pad_layers(pad, all_layers)
        pad_entries.append((pad, geom, layers))
        if pad.refdes:
            pad_geoms[pad.refdes].append(geom)
        pid = f"{pad.refdes}.{pad.pin}".strip(".") or "PAD"
        copper.append(_Copper("pad", pad.net, pad.refdes, pad.pin, geom, layers, obj_id=pid))
    for vi, via in enumerate(checked(vias), 1):
        geom = via_copper_polygon(via)
        if geom is not None:
            copper.append(
                _Copper(
                    "via",
                    via.net,
                    "",
                    "",
                    geom,
                    _via_layers(via, all_layers),
                    obj_id=f"V{vi}",
                )
            )
    traces = board.traces
    trace_geoms = []
    for first in checked(range(0, len(traces), 1024)):
        batch = traces[first : first + 1024]
        lines = shp.linestrings([(t.start_mm, t.end_mm) for t in batch])
        trace_geoms.extend(shp.buffer(lines, [t.width_mm / 2 for t in batch], quad_segs=8))
    for ti, trace in enumerate(checked(traces), 1):
        geom = (
            trace_geoms[ti - 1]
            if trace.width_mm > 0 and trace.start_mm != trace.end_mm
            else trace_polygon(trace)
        )
        if geom is not None:
            layer = canonical_layer(trace.layer)
            copper.append(
                _Copper(
                    "track",
                    trace.net,
                    "",
                    "",
                    geom,
                    frozenset({layer}),
                    obj_id=f"T{ti}",
                    endpoints_mm=(trace.start_mm, trace.end_mm),
                )
            )
    for pi, poly in enumerate(checked(board.polygons), 1):
        geom = _valid_polygon(poly.exterior_mm, poly.holes_mm)
        if geom is not None:
            canon = canonical_layer(poly.layer)
            layers = _all_layers(all_layers) if canon == "Multi-Layer" else frozenset({canon})
            is_unrepoured_gnd_box = (
                not poly.holes_mm
                and poly.net in cfg.pour_nets
                and len(poly.exterior_mm) in (4, 5)
                and not any(pr.net == poly.net for pr in board.pours)
            )
            copper.append(
                _Copper(
                    "pour_edge_only" if is_unrepoured_gnd_box else "pour",
                    poly.net,
                    "",
                    "",
                    geom,
                    layers,
                    obj_id=f"P{pi}",
                )
            )

    outline, cutouts = _resolve_outline(report, board)
    gate_step("model", "clearance")
    _check_d002(report, board.traces, cfg)
    _check_d001(report, copper, cfg)
    gate_step("clearance", "outline")
    if outline is not None:
        _check_d003(report, copper, outline, cutouts, cfg)
    components_checked = _check_bodies(report, board, pad_geoms, outline)
    gate_step("outline", "routing")
    pour_joined_pads = 0
    if placed_only:
        report.skip("D004", "placed-only board (no tracks, vias or pours): routing not judged")
    else:
        pour_joined_pads = _check_d004(report, board, copper, all_layers)
    _check_d006(report, board, cfg, placed_only=placed_only)
    _check_d007(report, board.pads, cfg)
    _check_vias(report, vias, cfg)
    _check_pad_holes(report, board.pads, cfg)
    _check_d011(report, board, pad_entries)
    _check_d012(report, board.traces, cfg)

    gate_step("routing", "results")
    weights = _effective_weights()
    penalty = sum(weights.get(f.code, 0) for f in report.final_findings())
    score = max(0.0, 100.0 - penalty)
    report.summary(
        score=int(score) if float(score).is_integer() else round(score, 4),
        penalty=int(penalty) if float(penalty).is_integer() else round(penalty, 4),
        mode="placed-only" if placed_only else "routed",
        rules=cfg.to_dict(),
        pads_checked=len(pad_entries),
        vias_checked=len(vias),
        tracks_checked=len(board.traces),
        pours=len(board.pours) + len(board.polygons),
        pour_joined_pads=pour_joined_pads,
        components_checked=components_checked,
    )
    return report.build()


__all__ = [
    "DEFAULT_MIN_DRILL_MM",
    "DFM_DEFAULTS_MIL",
    "DFM_RULES",
    "DFM_RULE_WEIGHTS",
    "ResolvedDfmRules",
    "component_body_box",
    "resolve_dfm_rules",
    "run_copper_dfm",
    "silkscreen_text_box",
]

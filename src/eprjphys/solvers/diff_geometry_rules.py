"""Physics-based SI, ESD, crystal & differential geometry rule checks (Single Source of Truth).

Reusable by ``design_review``, ``ci_runner``, and ``patching.meander_planner``:

1. ``SI_DIFF_WIDTH_UNIFORMITY``: Non-uniform trace width (>10% or >0.02 mm from
   same-layer trunk nominal width, exempting pad fanout within 1.5 mm of pads),
   reporting local ΔZ_diff (Ω), |Γ|, and segment coordinates.
2. ``SI_DIFF_GAP_UNIFORMITY``: Unjustified differential pair gap widening ("belly"
   splits deviating >50% from nominal coupling gap over >1.0 mm, excluding fanout,
   vias, and clean single-sided local phase-matching bumps <=4.5 mm), reporting
   coordinates and Z_diff drift.
3. ``SI_MEANDER_GEOMETRY``: Validates meander/tuning regions enforce uniform trunk
   width, self-coupling spacing >= max(3*W, 3*h_diel), and clean 45-deg or tangent
   arc corners (flagging acute, unmitered 90-deg, or arbitrary slanted jogs).
4. ``SI_XTAL_PROXIMITY`` (error, blocking): Crystal/oscillator components
   (X*/Y*/crystal footprints) and XTAL/OSC/HSE/LSE nets within a 1.5 mm keepout
   zone of sensitive/high-speed/analog traces or pins.
5. ``SI_XTAL_BODY_KEEPOUT`` (error, blocking): Crystal/oscillator footprint body
   projection containing internal vias, copper pour / foreign traces on mounted
   or directly opposite/adjacent copper layer, or missing top+underneath pour
   keepout regions.
6. ``SI_ESD_BYPASS_TRACE`` (error, blocking): Multi-pin flow-through ESD/TVS
   same-net input/output pins illegally bridged by PCB copper traces (bypassing
   the TVS clamping node), plus ``detect_flow_through_esd_pairs`` and
   ``filter_waived_esd_drc_violations`` for expected unrouted ratline DRC waiver.
7. ``SI_PWR_THIN_FEED`` (warning): Power/supply traces (<0.30 mm wide over >1.2 mm,
   exempting short fine-pitch SMD pad neckdowns), especially squeezing between
   through-hole/signal pads.
8. ``SI_TRACE_RIGHT_OR_ACUTE_ANGLE`` (error <=95 deg, warning 95..120 deg):
   Same-layer 90-degree right-angle and acute-angle trace corners.
9. ``SI_SAME_NET_REDUNDANT_LOOP`` (error on diff/HS, warning on other nets):
   Redundant overlapping/parallel same-net trace paths, local self-loops, or
   dangling T-stubs.
10. ``SI_PAD_BLOAT_WITHOUT_TAPER`` (warning): Blindly widened trace (>=0.45 mm and
    >1.25x pad narrow width) overhanging or landing off-center on a smaller SMD pad
    without teardrop/pour taper.
11. ``SI_RETURN_GROUND_CROWDING`` (warning): High-speed/meander trace hugging
    foreign component pads (< max(2*W, 0.45 mm)), pinching off coplanar return GND.
12. ``SI_HS_PATH_XTALK`` (error, blocking): High-speed data paths / different
    differential pairs (including pin fanout) running closer than
    max(3*W, 3*S_diff) over >1.0 mm or exceeding ``si_crosstalk`` thresholds.
"""

from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import shapely
from shapely import STRtree
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box

from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    KeepoutRegion,
    Pad,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.solvers.impedance import (
    LayerTransmissionGeometry,
    _resolve_layer_transmission_geometry,
    detect_differential_pairs,
    detect_topology_diff_pairs,
)
from eprjphys.solvers.padcheck_2d import pad_copper_polygon
from eprjphys.solvers.si_crosstalk import scan_crosstalk

SI_DIFF_WIDTH_UNIFORMITY: str = "SI_DIFF_WIDTH_UNIFORMITY"
SI_DIFF_GAP_UNIFORMITY: str = "SI_DIFF_GAP_UNIFORMITY"
SI_DIFF_ASYMMETRIC_FANOUT: str = "SI_DIFF_ASYMMETRIC_FANOUT"
SI_MEANDER_GEOMETRY: str = "SI_MEANDER_GEOMETRY"
SI_XTAL_PROXIMITY: str = "SI_XTAL_PROXIMITY"
SI_XTAL_BODY_KEEPOUT: str = "SI_XTAL_BODY_KEEPOUT"
SI_ESD_BYPASS_TRACE: str = "SI_ESD_BYPASS_TRACE"
SI_PWR_THIN_FEED: str = "SI_PWR_THIN_FEED"
SI_TRACE_RIGHT_OR_ACUTE_ANGLE: str = "SI_TRACE_RIGHT_OR_ACUTE_ANGLE"
SI_SAME_NET_REDUNDANT_LOOP: str = "SI_SAME_NET_REDUNDANT_LOOP"
SI_PAD_BLOAT_WITHOUT_TAPER: str = "SI_PAD_BLOAT_WITHOUT_TAPER"
SI_RETURN_GROUND_CROWDING: str = "SI_RETURN_GROUND_CROWDING"
SI_HS_PATH_XTALK: str = "SI_HS_PATH_XTALK"

DIFF_GEOMETRY_RULE_IDS: tuple[str, ...] = (
    SI_DIFF_WIDTH_UNIFORMITY,
    SI_DIFF_GAP_UNIFORMITY,
    SI_DIFF_ASYMMETRIC_FANOUT,
    SI_MEANDER_GEOMETRY,
    SI_XTAL_PROXIMITY,
    SI_XTAL_BODY_KEEPOUT,
    SI_ESD_BYPASS_TRACE,
    SI_PWR_THIN_FEED,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    SI_SAME_NET_REDUNDANT_LOOP,
    SI_PAD_BLOAT_WITHOUT_TAPER,
    SI_RETURN_GROUND_CROWDING,
    SI_HS_PATH_XTALK,
)

# Crystal / oscillator component & net patterns
_XTAL_REF_RE = re.compile(r"^(?:X|Y|XTAL|OSC)\d+[A-Z]?$", re.I)
_XTAL_DESC_RE = re.compile(
    r"CRYSTAL|XTAL|OSCILLATOR|RESONATOR|TCXO|VCXO|XO\b|HC-?49|"
    r"SMD[-_ ]?(?:3225|2520|2016|1612|5032|7050)",
    re.I,
)
_XTAL_NET_RE = re.compile(
    r"(?:^|[_./ -])(?:XTAL\d*(?:_?[PNIO]|_?(?:IN|OUT))?|X(?:IN|OUT)\d*|"
    r"OSC(?:32)?\d*_?(?:IN|OUT|P|N)?|HSE_?(?:IN|OUT)|LSE_?(?:IN|OUT)|"
    r"CLK_?32K(?:_?(?:IN|OUT))?)(?:$|[_./ -])",
    re.I,
)
_ANALOG_SENSITIVE_NET_RE = re.compile(
    r"(?:^|[_./ -])(?:ADC\d*|DAC\d*|AIN\d*|AOUT\d*|ANALOG\w*|VREF\w*|AREF\w*|"
    r"MIC\d*(?:_?[PN+-]|_?(?:IN|BIAS))?|SPK\d*(?:_?[PN+-])?|AUDIO\w*|"
    r"LINE_?(?:IN|OUT)\d*|SENSE\w*|SNS_?[PN+-]\d*|CS[PN+-]\d*|"
    r"V?FB\d*|COMP\d*|RF_?\w*|ANT_?\w*|LNA_?\w*|OP[IO][PN])(?:$|[_./ -])",
    re.I,
)

# Flow-through ESD / TVS component & exclusion patterns
_ESD_REF_RE = re.compile(r"^(?:D|ESD|TVS|ZD|VZ)\d+[A-Z]?$", re.I)
_ESD_META_RE = re.compile(
    r"(?:ESD|TVS|USBLC\d*|RCLAMP\w*|SRV05\w*|UCLAMP\w*|TPD\d[A-Z0-9]*|"
    r"IP42\d+|PRTR5V\w*|PESD\w*|SP05\d*|SP30\d*|ECMF?\d*|AZC?\d{4}|DT\d{4})",
    re.I,
)
_NON_ESD_REF_RE = re.compile(
    r"^(?:J|JP|CON|CN|USB|TYPE|SW|KEY|BTN|P|PL|XS|XP|XT|DC|HDMI|RJ|SD|TF|SIM|FPC|"
    r"ANT|R|RN|RA|C|L|FB|F|X|Y|XTAL|OSC|TP|MH|H|LED|Q|M|T)\d+[A-Z]?$",
    re.I,
)
_NON_ESD_META_RE = re.compile(
    r"(?:CONNECTOR|CONN\b|TYPE[-_ ]?C|RECEPTACLE|PLUG|HEADER|PINHEADER|SOCKET|JACK|"
    r"SWITCH|TACT|BUTTON|CHOKE|CMC\b|TRANSFORMER|RELAY|COIL|JUMPER|CRYSTAL|XTAL|"
    r"连接器|接插件|接口|母座|公头|插座|排针|排母|开关|按键|共模电感|晶振)",
    re.I,
)

# Power / supply feed net pattern (augments is_power_or_supply_net with VPORT etc.)
_PWR_FEED_NET_RE = re.compile(
    r"^(?:[+-]?(?:VPORT|VBUS|VIN|VOUT|VBAT|VSYS|VMAIN|VCHG|VPWR|VCC|VDD|"
    r"AVCC|AVDD|DVCC|DVDD|PVCC|PVDD|IOVDD|VDDIO)(?:[_./A-Z0-9-]*)?|"
    r"[+-]?(?:5V|3V3|3\.3V|1V8|1\.8V|1V2|1\.2V|2V5|2\.5V|12V|24V|9V|4V2)(?:[_./A-Z0-9-]*)?)$",
    re.I,
)

_INNER_LAYER_NORM_RE = re.compile(
    r"^(?:innerlayer|inner|in|midlayer|mid|l)[_\-\s]*(\d+)(?:\.cu.*|[_\-\s].*)?$",
    re.I,
)

_DRC_NEVER_WAIVE_RE = re.compile(
    r"(?:safe\s*spacing|clearance|short|bridge|bridging|overlap|trace\s*width|"
    r"min\s*width|annular|drill|hole\s*to|silk|courtyard|collision|keepout|"
    r"differential|skew|board\s*edge|edge\s*clearance|"
    r"间距|安全间距|短路|桥接|重叠|线宽|孔环|钻孔|丝印|禁布|干涉|板边)",
    re.I,
)
_DRC_UNROUTED_RATLINE_RE = re.compile(
    r"(?:connection\s*error|unrouted|unconnected|incomplete\s*net|ratline|ratsnest|"
    r"open\s*net|broken\s*net|netlist|disconnection|not\s*connected|floating\s*connection|"
    r"connection|未连接|未布线|飞线|断线|开路|网络未连通|连接错误|网表)",
    re.I,
)

_ENDPOINT_DECIMALS: int = 3


def _r4(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    out = round(float(val), 4)
    return 0.0 if out == 0.0 else out


def _pt_key(pt: tuple[float, float]) -> tuple[float, float]:
    return (round(float(pt[0]), _ENDPOINT_DECIMALS), round(float(pt[1]), _ENDPOINT_DECIMALS))


def _seg_len(seg: TraceSegment) -> float:
    return math.hypot(seg.end_mm[0] - seg.start_mm[0], seg.end_mm[1] - seg.start_mm[1])


def _seg_mid(seg: TraceSegment) -> tuple[float, float]:
    return (
        0.5 * (seg.start_mm[0] + seg.end_mm[0]),
        0.5 * (seg.start_mm[1] + seg.end_mm[1]),
    )


def _pad_radius(pad: Pad) -> float:
    return 0.5 * max(float(pad.width_mm), float(pad.height_mm), float(pad.drill_mm), 0.2)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DiffGeometryFinding:
    """One SI / differential-geometry rule finding."""

    rule_id: str
    severity: str  # "warning" | "error"
    blocking: bool
    message: str
    layer: str | None = None
    net: str | None = None
    nets: tuple[str, ...] = ()
    pair: str | None = None
    refdes: str | None = None
    at_mm: tuple[float, float] | None = None
    start_mm: tuple[float, float] | None = None
    end_mm: tuple[float, float] | None = None
    measured: float | None = None
    limit: float | None = None
    unit: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "blocking": self.blocking,
            "message": self.message,
            "layer": self.layer,
            "net": self.net,
            "nets": list(self.nets),
            "pair": self.pair,
            "refdes": self.refdes,
            "at_mm": [_r4(self.at_mm[0]), _r4(self.at_mm[1])] if self.at_mm else None,
            "start_mm": [_r4(self.start_mm[0]), _r4(self.start_mm[1])] if self.start_mm else None,
            "end_mm": [_r4(self.end_mm[0]), _r4(self.end_mm[1])] if self.end_mm else None,
            "measured": _r4(self.measured),
            "limit": _r4(self.limit),
            "unit": self.unit,
        }
        if self.details:
            out["details"] = dict(self.details)
        return out


@dataclass(frozen=True, slots=True)
class EsdPinPair:
    """One same-net input/output pin pair on a multi-pin flow-through ESD/TVS device."""

    refdes: str
    net: str
    pin_a: str
    pad_a_mm: tuple[float, float]
    pin_b: str
    pad_b_mm: tuple[float, float]
    bbox_mm: tuple[float, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "refdes": self.refdes,
            "net": self.net,
            "pin_a": self.pin_a,
            "pad_a_mm": [_r4(self.pad_a_mm[0]), _r4(self.pad_a_mm[1])],
            "pin_b": self.pin_b,
            "pad_b_mm": [_r4(self.pad_b_mm[0]), _r4(self.pad_b_mm[1])],
            "bbox_mm": [
                _r4(self.bbox_mm[0]),
                _r4(self.bbox_mm[1]),
                _r4(self.bbox_mm[2]),
                _r4(self.bbox_mm[3]),
            ],
        }


@dataclass(frozen=True, slots=True)
class DiffGeometryReport:
    """Aggregated result of :func:`evaluate_diff_geometry_rules`."""

    findings: tuple[DiffGeometryFinding, ...] = ()
    pairs_checked: int = 0
    xtal_components: tuple[str, ...] = ()
    xtal_nets: tuple[str, ...] = ()
    esd_pin_pairs: tuple[EsdPinPair, ...] = ()

    @property
    def blocking_count(self) -> int:
        return sum(1 for f in self.findings if f.blocking)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def passed(self) -> bool:
        return self.blocking_count == 0

    @property
    def counts_by_rule(self) -> dict[str, int]:
        counts: dict[str, int] = {rid: 0 for rid in DIFF_GEOMETRY_RULE_IDS}
        for f in self.findings:
            counts[f.rule_id] = counts.get(f.rule_id, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "blocking_count": self.blocking_count,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "pairs_checked": self.pairs_checked,
            "xtal_components": list(self.xtal_components),
            "xtal_nets": list(self.xtal_nets),
            "esd_pin_pairs": [p.to_dict() for p in self.esd_pin_pairs],
            "counts_by_rule": self.counts_by_rule,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True, slots=True)
class SIKeepoutZone:
    """Physical keepout region for meander/routing obstacle avoidance."""

    kind: str  # "xtal_keepout" | "hs_path_keepout"
    layer: str | None  # None = all layers
    polygon_mm: tuple[tuple[float, float], ...]
    center_mm: tuple[float, float]
    radius_mm: float
    clearance_mm: float
    source_ref: str | None = None
    source_net: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "layer": self.layer,
            "polygon_mm": [[_r4(x), _r4(y)] for x, y in self.polygon_mm],
            "center_mm": [_r4(self.center_mm[0]), _r4(self.center_mm[1])],
            "radius_mm": _r4(self.radius_mm),
            "clearance_mm": _r4(self.clearance_mm),
            "source_ref": self.source_ref,
            "source_net": self.source_net,
            "reason": self.reason,
        }


# ---------------------------------------------------------------------------
# Shared board semantic helpers
# ---------------------------------------------------------------------------
def _detect_all_diff_pairs(board: BoardGeometry) -> list[tuple[str, str, str]]:
    """Detect both naming-based and topology-based differential pairs."""
    lines: dict[str, list[TraceSegment]] = defaultdict(list)
    for trace in board.traces:
        if trace.net and not is_unassigned_net_name(trace.net):
            lines[trace.net].append(trace)
    pairs = list(detect_differential_pairs(sorted(lines)))
    taken = {n for _, p, q in pairs for n in (p, q)}
    pairs.extend(detect_topology_diff_pairs(board, lines, taken))
    return pairs


def with_declared_pairs(
    board: BoardGeometry, declared: Sequence[tuple[str, str, str]]
) -> list[tuple[str, str, str]]:
    """Keep explicit routing mates and include unrelated pairs as potential aggressors."""
    bound = {net for _, p, n in declared for net in (p, n)}
    return [
        *declared,
        *(entry for entry in _detect_all_diff_pairs(board) if bound.isdisjoint(entry[1:])),
    ]


def _fast_and_paired_nets(board, pairs):
    candidates = {p.net for p in board.pads} | {t.net for t in board.traces}
    return board_high_speed_nets(board, candidates) | {n for _, p, q in pairs for n in (p, q)}


def _is_xtal_component(comp: Component) -> bool:
    if comp.dnp:
        return False
    if _XTAL_REF_RE.match((comp.refdes or "").strip()):
        return True
    desc = " ".join(
        filter(None, (comp.footprint, comp.footprint_name, comp.value, comp.part_class))
    )
    return bool(desc and _XTAL_DESC_RE.search(desc))


def _is_xtal_net(net: str) -> bool:
    if (
        not net
        or is_unassigned_net_name(net)
        or is_ground_like_net(net)
        or is_power_or_supply_net(net)
    ):
        return False
    return bool(_XTAL_NET_RE.search(net))


def _is_sensitive_or_hs_net(
    net: str,
    board: BoardGeometry,
    fast_nets: set[str],
) -> bool:
    if (
        not net
        or is_unassigned_net_name(net)
        or is_ground_like_net(net)
        or is_power_or_supply_net(net)
    ):
        return False
    return _is_hs_data_net(net, board, fast_nets) or bool(_ANALOG_SENSITIVE_NET_RE.search(net))


def _is_hs_data_net(
    net: str,
    board: BoardGeometry,
    fast_nets: set[str],
) -> bool:
    if (
        not net
        or is_unassigned_net_name(net)
        or is_ground_like_net(net)
        or is_power_or_supply_net(net)
    ):
        return False
    if net in fast_nets:
        return True
    cls = board.net_class(net)
    # A USB family profile supplies electrical defaults for an identified
    # lane. Do not turn a rejected control back into a lane by its prefix.
    label = "" if "USB" in net.upper() else net
    return match_interface_profile(label, cls.name if cls else "") is not None


def _weighted_median(items: Sequence[tuple[float, float]]) -> float:
    """Length-weighted median of ``(value, weight)`` pairs."""
    valid = [(v, w) for v, w in items if w > 0.0 and math.isfinite(v)]
    if not valid:
        return 0.0
    valid.sort(key=lambda kv: kv[0])
    total = sum(w for _, w in valid)
    half = 0.5 * total
    acc = 0.0
    for val, w in valid:
        acc += w
        if acc >= half:
            return val
    return valid[-1][0]


def _segment_in_pad_fanout(
    seg: TraceSegment,
    net_pads: Sequence[Pad],
    pad_exempt_mm: float,
) -> bool:
    """True when the entire segment lies within ``pad_exempt_mm`` of pads on the same net."""
    if not net_pads or pad_exempt_mm <= 0.0:
        return False
    sx, sy = seg.start_mm
    ex, ey = seg.end_mm
    start_near = any(
        math.hypot(sx - p.x_mm, sy - p.y_mm) - _pad_radius(p) <= pad_exempt_mm for p in net_pads
    )
    if not start_near:
        return False
    end_near = any(
        math.hypot(ex - p.x_mm, ey - p.y_mm) - _pad_radius(p) <= pad_exempt_mm for p in net_pads
    )
    return end_near


def trunk_nominal_width_mm(
    board: BoardGeometry,
    net: str,
    layer: str,
    *,
    pad_exempt_mm: float = 1.5,
) -> float | None:
    """Compute the length-weighted nominal trunk width for ``(net, layer)``.

    Excludes pad fanout segments within ``pad_exempt_mm`` of pads on ``net`` when
    non-fanout trunk segments exist.
    """
    segs = [t for t in board.traces if t.net == net and t.layer == layer and _seg_len(t) > 1e-6]
    if not segs:
        return None
    net_pads = [p for p in board.pads if p.net == net and not p.is_placeholder]
    trunk = [s for s in segs if not _segment_in_pad_fanout(s, net_pads, pad_exempt_mm)]
    pool = trunk if trunk else segs
    return _weighted_median([(s.width_mm, _seg_len(s)) for s in pool])


def _pair_nominal_gap_mm(
    pos_segs: Sequence[TraceSegment],
    neg_segs: Sequence[TraceSegment],
    w_nom: float,
    fanout_pts: Sequence[tuple[float, float, float]],
    pad_exempt_mm: float,
) -> float:
    """Estimate nominal edge-to-edge coupling gap for a differential pair on one layer."""
    if not pos_segs or not neg_segs:
        return max(w_nom, 0.15)
    neg_lines = [LineString([s.start_mm, s.end_mm]) for s in neg_segs]
    neg_widths = [s.width_mm for s in neg_segs]
    neg_tree = STRtree(neg_lines)
    weighted_samples: list[tuple[float, float]] = []
    for seg in pos_segs:
        length = _seg_len(seg)
        if length <= 1e-6:
            continue
        steps = max(1, int(math.ceil(length / 0.5)))
        sample_w = seg.path_length_mm / (steps + 1)
        for k in range(steps + 1):
            t = k / steps
            px = seg.start_mm[0] + t * (seg.end_mm[0] - seg.start_mm[0])
            py = seg.start_mm[1] + t * (seg.end_mm[1] - seg.start_mm[1])
            if any(math.hypot(px - fx, py - fy) - fr <= pad_exempt_mm for fx, fy, fr in fanout_pts):
                continue
            pt = Point(px, py)
            idx = int(neg_tree.nearest(pt))
            dist = float(neg_lines[idx].distance(pt))
            gap = max(0.0, dist - 0.5 * (seg.width_mm + neg_widths[idx]))
            weighted_samples.append((gap, sample_w))
    if not weighted_samples:
        # Fallback without fanout exclusion
        for seg in pos_segs:
            length = _seg_len(seg)
            if length <= 1e-6:
                continue
            mid = Point(_seg_mid(seg))
            idx = int(neg_tree.nearest(mid))
            dist = float(neg_lines[idx].distance(mid))
            weighted_samples.append(
                (max(0.0, dist - 0.5 * (seg.width_mm + neg_widths[idx])), seg.path_length_mm)
            )
    if not weighted_samples:
        return max(w_nom, 0.15)
    weighted_samples.sort(key=lambda kv: kv[0])
    total_w = sum(w for _, w in weighted_samples)
    # Length-weighted 25th percentile: invariant to arc chord tessellation density and
    # unbiased by wide belly splits or multi-wave length-matching meanders.
    target_w = 0.25 * total_w
    acc = 0.0
    for gap_val, w in weighted_samples:
        acc += w
        if acc >= target_w:
            return max(gap_val, 0.05)
    return max(weighted_samples[-1][0], 0.05)


def _component_body_polygon(
    comp: Component,
    comp_pads: Sequence[Pad],
) -> Polygon:
    """Build a conservative 2D footprint hull for a component."""
    pts: list[tuple[float, float]] = [(comp.x_mm, comp.y_mm)]
    for p in comp_pads:
        if p.is_placeholder:
            continue
        hw = 0.5 * max(float(p.width_mm), 0.2)
        hh = 0.5 * max(float(p.height_mm), 0.2)
        pts.extend(
            [
                (p.x_mm - hw, p.y_mm - hh),
                (p.x_mm + hw, p.y_mm - hh),
                (p.x_mm + hw, p.y_mm + hh),
                (p.x_mm - hw, p.y_mm + hh),
            ]
        )
    for graphic in comp.footprint_graphics:
        for path in graphic.paths_mm:
            pts.extend(path)
    if len(pts) <= 1:
        return Point(comp.x_mm, comp.y_mm).buffer(0.5)
    xs = [pt[0] for pt in pts]
    ys = [pt[1] for pt in pts]
    if max(xs) - min(xs) < 1e-4 or max(ys) - min(ys) < 1e-4:
        return Point(comp.x_mm, comp.y_mm).buffer(0.5)
    return box(min(xs), min(ys), max(xs), max(ys))


def _poly_exterior_ring(geom: Any) -> tuple[tuple[float, float], ...]:
    if geom is None or geom.is_empty:
        return ()
    if isinstance(geom, Polygon):
        return tuple((float(x), float(y)) for x, y in geom.exterior.coords)
    hull = geom.convex_hull
    if isinstance(hull, Polygon):
        return tuple((float(x), float(y)) for x, y in hull.exterior.coords)
    return ()


def _norm_layer_token(layer: str | None) -> str:
    raw = (layer or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in {"toplayer", "top layer", "top", "f.cu", "l1_top", "l1"}:
        return "top"
    if low in {"bottomlayer", "bottom layer", "bottom", "bot", "b.cu"}:
        return "bottom"
    m = _INNER_LAYER_NORM_RE.match(raw)
    if m:
        return f"inner{m.group(1)}"
    return re.sub(r"[\s_\-]+", "", low)


def _is_wildcard_layer(layer: str | None) -> bool:
    low = (layer or "").strip().lower()
    return low in {
        "",
        "all",
        "*",
        "multilayer",
        "multi-layer",
        "multi layer",
        "*.cu",
        "f&b.cu",
        "top&bottom",
    }


def _layers_match(layer_a: str | None, layer_b: str | None, *, wildcard_all: bool = False) -> bool:
    if wildcard_all and (_is_wildcard_layer(layer_a) or _is_wildcard_layer(layer_b)):
        return True
    if not layer_a or not layer_b:
        return False
    return _norm_layer_token(layer_a) == _norm_layer_token(layer_b)


def _pad_on_layer(pad: Pad, layer: str) -> bool:
    if pad.drill_mm > 0.0:
        return True
    return _layers_match(pad.layer, layer, wildcard_all=True)


def _pad_has_multilayer_polygons(pad: Pad) -> bool:
    return bool(pad.copper_polygons) and (
        len({getattr(p, "layer", pad.layer) for p in pad.copper_polygons}) > 1
    )


class _DiffGeometryContext:
    """Strictly per-run cache for Shapely geometries within ``evaluate_diff_geometry_rules``."""

    __slots__ = ("_copper_poly_cache", "_pad_geom_cache", "_pad_buf_cache")

    def __init__(self) -> None:
        self._copper_poly_cache: dict[int, Any | None] = {}
        self._pad_geom_cache: dict[tuple[int, str | None], Any] = {}
        self._pad_buf_cache: dict[tuple[int, str | None, float], Any] = {}

    def copper_poly_geom(self, poly: CopperPolygon) -> Any | None:
        key = id(poly)
        if key in self._copper_poly_cache:
            return self._copper_poly_cache[key]
        geom = _copper_poly_geom(poly)
        self._copper_poly_cache[key] = geom
        return geom

    def pad_geom(self, pad: Pad, layer: str | None = None) -> Any:
        layer_token = (
            None
            if layer is None or not _pad_has_multilayer_polygons(pad)
            else _norm_layer_token(layer)
        )
        key = (id(pad), layer_token)
        if key in self._pad_geom_cache:
            return self._pad_geom_cache[key]
        try:
            geom = _pad_geom(pad, layer, _ctx=self)
        except TypeError:
            geom = _pad_geom(pad, layer)
        self._pad_geom_cache[key] = geom
        return geom

    def pad_geom_buffered(self, pad: Pad, radius_mm: float, layer: str | None = None) -> Any:
        layer_token = (
            None
            if layer is None or not _pad_has_multilayer_polygons(pad)
            else _norm_layer_token(layer)
        )
        key = (id(pad), layer_token, float(radius_mm))
        if key in self._pad_buf_cache:
            return self._pad_buf_cache[key]
        geom = self.pad_geom(pad, layer).buffer(radius_mm)
        self._pad_buf_cache[key] = geom
        return geom


def _pad_geom(
    pad: Pad,
    layer: str | None = None,
    *,
    _ctx: _DiffGeometryContext | None = None,
) -> Any:
    if pad.copper_polygons:
        parts: list[Any] = []
        layered = layer is not None and len({
            getattr(p, "layer", pad.layer) for p in pad.copper_polygons
        }) > 1
        for item in pad.copper_polygons:
            if layered and not _layers_match(
                getattr(item, "layer", pad.layer), layer, wildcard_all=True
            ):
                continue
            if hasattr(item, "exterior_mm"):
                g = _ctx.copper_poly_geom(item) if _ctx is not None else _copper_poly_geom(item)
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                poly = Polygon(item)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                g = None if poly.is_empty else poly
            else:
                g = None
            if g is not None:
                parts.append(g)
        if parts:
            return parts[0] if len(parts) == 1 else shapely.unary_union(parts)
        if layered:
            return Polygon()
    hw = 0.5 * max(float(pad.width_mm), 0.0)
    hh = 0.5 * max(float(pad.height_mm), 0.0)
    if hw > 1e-4 and hh > 1e-4:
        return box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
    return Point(pad.x_mm, pad.y_mm).buffer(max(0.5 * float(pad.drill_mm), 0.1))


def _copper_poly_geom(poly: CopperPolygon) -> Any | None:
    if len(poly.exterior_mm) < 3:
        return None
    holes = [h for h in poly.holes_mm if len(h) >= 3]
    geom = Polygon(poly.exterior_mm, holes=holes)
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return None
    return geom


def _dedup_stroke_facets(segs: Sequence[TraceSegment]) -> list[TraceSegment]:
    """Collapse exact reverse-duplicate ``editable=False`` stroke facets from parser contours.

    Never collapses ``editable=True`` LINE primitives (duplicate addressable PCB traces
    are genuine overlapping-trace defects caught by ``SI_SAME_NET_REDUNDANT_LOOP``).
    """
    out: list[TraceSegment] = []
    seen_non_editable: set[tuple[tuple[float, float], tuple[float, float], int]] = set()
    for seg in segs:
        if not seg.editable:
            ka = _pt_key(seg.start_mm)
            kb = _pt_key(seg.end_mm)
            ukey = (min(ka, kb), max(ka, kb), round(float(seg.width_mm) * 1000))
            if ukey in seen_non_editable:
                continue
            seen_non_editable.add(ukey)
        out.append(seg)
    return out


def _chain_segments_into_polylines(
    segs: Sequence[TraceSegment],
) -> list[list[tuple[TraceSegment, tuple[float, float], tuple[float, float]]]]:
    """Order connected trace segments head-to-tail into continuous polylines.

    Essential after virtual patch application where replacement lines/arcs are
    appended out-of-order at the end of ``board.traces``.
    """
    clean = [s for s in _dedup_stroke_facets(segs) if _seg_len(s) > 1e-6]
    if not clean:
        return []
    adj: dict[tuple[float, float], list[int]] = defaultdict(list)
    keys: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for idx, seg in enumerate(clean):
        ka = _pt_key(seg.start_mm)
        kb = _pt_key(seg.end_mm)
        keys.append((ka, kb))
        adj[ka].append(idx)
        adj[kb].append(idx)

    visited = [False] * len(clean)
    chains: list[list[tuple[TraceSegment, tuple[float, float], tuple[float, float]]]] = []

    # Start from non-degree-2 vertices (pad/via ends or branches) first, then closed cycles
    start_vertices = [v for v, inc in adj.items() if len(inc) != 2] + [
        v for v, inc in adj.items() if len(inc) == 2
    ]
    for start_v in start_vertices:
        for first_idx in adj[start_v]:
            if visited[first_idx]:
                continue
            chain: list[tuple[TraceSegment, tuple[float, float], tuple[float, float]]] = []
            cur_v = start_v
            cur_idx: int | None = first_idx
            while cur_idx is not None:
                visited[cur_idx] = True
                seg = clean[cur_idx]
                ka, kb = keys[cur_idx]
                if ka == cur_v:
                    p0, p1 = seg.start_mm, seg.end_mm
                    next_v = kb
                else:
                    p0, p1 = seg.end_mm, seg.start_mm
                    next_v = ka
                chain.append((seg, p0, p1))
                # Continue smoothly across degree-2 joins
                nxt_candidates = [i for i in adj[next_v] if not visited[i]]
                if len(adj[next_v]) == 2 and len(nxt_candidates) == 1:
                    cur_v = next_v
                    cur_idx = nxt_candidates[0]
                else:
                    cur_idx = None
            chains.append(chain)
    return chains


def _build_arc_centers(segs: Sequence[TraceSegment]) -> dict[int, tuple[float, float]]:
    """Recover exact circle center ``(cx, cy)`` per ``arc_id`` from endpoints + ``arc_mid_mm``."""
    by_arc: dict[int, list[TraceSegment]] = defaultdict(list)
    for seg in segs:
        if seg.is_arc and seg.arc_id is not None and seg.arc_mid_mm is not None:
            by_arc[seg.arc_id].append(seg)
    centers: dict[int, tuple[float, float]] = {}
    for arc_id, arc_segs in by_arc.items():
        mid = arc_segs[0].arc_mid_mm
        if mid is None:
            continue
        deg: dict[tuple[float, float], int] = defaultdict(int)
        pt_of: dict[tuple[float, float], tuple[float, float]] = {}
        for s in arc_segs:
            ks = _pt_key(s.start_mm)
            ke = _pt_key(s.end_mm)
            deg[ks] += 1
            deg[ke] += 1
            pt_of[ks] = s.start_mm
            pt_of[ke] = s.end_mm
        ends = [pt_of[k] for k, cnt in deg.items() if cnt == 1]
        if len(ends) >= 2:
            a, b = ends[0], ends[-1]
        else:
            all_pts = list(pt_of.values())
            if len(all_pts) < 2:
                continue
            all_pts.sort(key=lambda p: -math.hypot(p[0] - mid[0], p[1] - mid[1]))
            a, b = all_pts[0], all_pts[1]
        ax, ay = a
        bx, by = mid
        cx, cy = b
        d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
        if abs(d) <= 1.0e-12:
            continue
        a2 = ax * ax + ay * ay
        b2 = bx * bx + by * by
        c2 = cx * cx + cy * cy
        ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
        uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
        if math.isfinite(ux) and math.isfinite(uy):
            centers[arc_id] = (ux, uy)
    return centers


def _outgoing_unit_vec(
    seg: TraceSegment,
    vertex: tuple[float, float],
    other_pt: tuple[float, float],
    arc_centers: Mapping[int, tuple[float, float]],
) -> tuple[float, float]:
    """Return outgoing unit tangent of ``seg`` at ``vertex`` toward ``other_pt``."""
    dx = other_pt[0] - vertex[0]
    dy = other_pt[1] - vertex[1]
    clen = math.hypot(dx, dy)
    if clen <= 1.0e-12:
        return (0.0, 0.0)
    ux, uy = dx / clen, dy / clen
    if seg.is_arc and seg.arc_id is not None and seg.arc_id in arc_centers:
        cx, cy = arc_centers[seg.arc_id]
        rx, ry = vertex[0] - cx, vertex[1] - cy
        rn = math.hypot(rx, ry)
        if rn > 1.0e-9:
            tx, ty = -ry / rn, rx / rn
            if tx * ux + ty * uy < 0.0:
                tx, ty = -tx, -ty
            return (tx, ty)
    return (ux, uy)


def _tangent_deflection_deg(
    seg_a: TraceSegment,
    other_a: tuple[float, float],
    vertex: tuple[float, float],
    seg_b: TraceSegment,
    other_b: tuple[float, float],
    arc_centers: Mapping[int, tuple[float, float]],
) -> float:
    """Analytical tangent deflection angle (deg) at ``vertex`` between ``seg_a`` and ``seg_b``."""
    ra = _outgoing_unit_vec(seg_a, vertex, other_a, arc_centers)
    rb = _outgoing_unit_vec(seg_b, vertex, other_b, arc_centers)
    na = math.hypot(ra[0], ra[1])
    nb = math.hypot(rb[0], rb[1])
    if na <= 1.0e-9 or nb <= 1.0e-9:
        return 0.0
    cos_a = max(-1.0, min(1.0, ((-ra[0]) * rb[0] + (-ra[1]) * rb[1]) / (na * nb)))
    return math.degrees(math.acos(cos_a))


# ---------------------------------------------------------------------------
# Rule 1: SI_DIFF_WIDTH_UNIFORMITY
# ---------------------------------------------------------------------------
def _check_diff_width_uniformity(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    layer_geom: dict[str, LayerTransmissionGeometry],
    *,
    width_rel_tol: float,
    width_abs_tol_mm: float,
    pad_exempt_mm: float,
    net_filter: set[str] | None,
) -> list[DiffGeometryFinding]:
    findings: list[DiffGeometryFinding] = []
    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net and not p.is_placeholder:
            pads_by_net[p.net].append(p)
    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if t.net and _seg_len(t) > 1e-6:
            traces_by_net_layer[(t.net, t.layer)].append(t)

    for pair_name, pos_net, neg_net in pairs:
        if net_filter is not None and pos_net not in net_filter and neg_net not in net_filter:
            continue
        layers = {layer for (n, layer) in traces_by_net_layer if n in (pos_net, neg_net)}
        for layer in sorted(layers):
            pos_segs = traces_by_net_layer.get((pos_net, layer), [])
            neg_segs = traces_by_net_layer.get((neg_net, layer), [])
            # Compute pair-level trunk nominal width on this layer (combining both legs
            # so a single widened leg is caught even if half of it is widened).
            trunk_samples: list[tuple[float, float]] = []
            for net_name, segs in ((pos_net, pos_segs), (neg_net, neg_segs)):
                net_pads = pads_by_net.get(net_name, [])
                for seg in segs:
                    if not _segment_in_pad_fanout(seg, net_pads, pad_exempt_mm):
                        trunk_samples.append((seg.width_mm, _seg_len(seg)))
            if not trunk_samples:
                for seg in (*pos_segs, *neg_segs):
                    trunk_samples.append((seg.width_mm, _seg_len(seg)))
            w_nom = _weighted_median(trunk_samples)
            if w_nom <= 0.0:
                continue

            fanout_pts = [
                (p.x_mm, p.y_mm, _pad_radius(p))
                for p in (*pads_by_net.get(pos_net, []), *pads_by_net.get(neg_net, []))
            ]
            s_nom = _pair_nominal_gap_mm(pos_segs, neg_segs, w_nom, fanout_pts, pad_exempt_mm)
            if layer not in layer_geom:
                layer_geom[layer] = _resolve_layer_transmission_geometry(board, layer)
            geom = layer_geom[layer]
            _, _, z_diff_nom, _ = geom.coupled(w_nom, s_nom)

            for net_name, segs in ((pos_net, pos_segs), (neg_net, neg_segs)):
                if net_filter is not None and net_name not in net_filter:
                    continue
                net_pads = pads_by_net.get(net_name, [])
                for seg in segs:
                    if _segment_in_pad_fanout(seg, net_pads, pad_exempt_mm):
                        continue
                    abs_dev = abs(seg.width_mm - w_nom)
                    rel_dev = abs_dev / w_nom
                    if rel_dev <= width_rel_tol and abs_dev <= width_abs_tol_mm:
                        continue
                    _, _, z_diff_local, _ = geom.coupled(seg.width_mm, s_nom)
                    delta_z = z_diff_local - z_diff_nom
                    denom = z_diff_local + z_diff_nom
                    gamma = abs(delta_z / denom) if denom > 1e-9 else 0.0
                    mid = _seg_mid(seg)
                    direction = "加宽" if seg.width_mm > w_nom else "收窄"
                    findings.append(
                        DiffGeometryFinding(
                            rule_id=SI_DIFF_WIDTH_UNIFORMITY,
                            severity="warning",
                            blocking=False,
                            layer=layer,
                            net=net_name,
                            nets=(pos_net, neg_net),
                            pair=pair_name,
                            at_mm=mid,
                            start_mm=seg.start_mm,
                            end_mm=seg.end_mm,
                            measured=seg.width_mm,
                            limit=w_nom,
                            unit="mm",
                            message=(
                                f"差分线 {net_name} ({pair_name}) 在 {layer} 层"
                                f"存在非必要{direction}：段宽 {seg.width_mm:.3f} mm "
                                f"vs 干线标称 {w_nom:.3f} mm (偏差 {rel_dev * 100:.1f}%)，"
                                f"局部 ΔZ_diff={delta_z:+.2f} Ω，|Γ|={gamma:.3f}。"
                            ),
                            details={
                                "nominal_width_mm": _r4(w_nom),
                                "measured_width_mm": _r4(seg.width_mm),
                                "abs_deviation_mm": _r4(abs_dev),
                                "rel_deviation_pct": _r4(rel_dev * 100.0),
                                "nominal_gap_mm": _r4(s_nom),
                                "z_diff_nom_ohm": _r4(z_diff_nom),
                                "z_diff_local_ohm": _r4(z_diff_local),
                                "delta_z_diff_ohm": _r4(delta_z),
                                "gamma": _r4(gamma),
                            },
                        )
                    )
    return findings


# ---------------------------------------------------------------------------
# Rule 2: SI_DIFF_GAP_UNIFORMITY (with clean single-sided phase-bump exemption)
# ---------------------------------------------------------------------------
def _classify_single_sided_phase_bump(
    *,
    run_pts: Sequence[tuple[float, float]],
    coupled_before: bool,
    coupled_after: bool,
    pos_segs: Sequence[TraceSegment],
    neg_segs: Sequence[TraceSegment],
    neg_lines: Sequence[LineString],
    neg_tree: STRtree,
    w_nom: float,
    width_rel_tol: float,
    width_abs_tol_mm: float,
    max_phase_bump_span_mm: float,
    meander_bad_pts: Sequence[tuple[float, float]],
    arc_max_phase_bump_span_mm: float = 25.0,
) -> tuple[bool, bool]:
    """Classify a widened-gap run, returning ``(is_clean_phase_bump, is_two_sided)``.

    Exempts C1-tangent arc bumps (up to ``arc_max_phase_bump_span_mm``, default 25.0 mm
    for multi-wave arc length matching) or non-arc 45-deg trombones (up to
    ``max_phase_bump_span_mm``, default 4.5 mm) on ONE leg while the partner leg runs
    straight, provided:
    1. It starts and ends on coupled differential trunk (closed local bump);
    2. Strictly single-sided: one leg stays straight (lateral deviation <= 0.065 mm)
       while only the other leg detours (catches symmetric two-sided belly splits!);
    3. Every segment in the bump window preserves uniform trunk width ``w_nom``
       (catches wide-trace bloated bulges!);
    4. Zero ``SI_MEANDER_GEOMETRY`` violations in the bump window.
    """
    if len(run_pts) < 2:
        return False, False
    start_pt = run_pts[0]
    end_pt = run_pts[-1]
    idx_s = int(neg_tree.nearest(Point(start_pt)))
    idx_e = int(neg_tree.nearest(Point(end_pt)))
    np_s = shapely.shortest_line(Point(start_pt), neg_lines[idx_s])
    np_e = shapely.shortest_line(Point(end_pt), neg_lines[idx_e])
    q_start = (float(np_s.coords[-1][0]), float(np_s.coords[-1][1]))
    q_end = (float(np_e.coords[-1][0]), float(np_e.coords[-1][1]))

    span_pos = math.hypot(end_pt[0] - start_pt[0], end_pt[1] - start_pt[1])
    span_neg = math.hypot(q_end[0] - q_start[0], q_end[1] - q_start[1])
    axial_span = max(span_pos, span_neg)

    # Check lateral deviation of pos_net from its straight chord [start_pt, end_pt]
    chord_pos = LineString([start_pt, end_pt]) if span_pos > 1e-6 else Point(start_pt)
    dev_pos = max((float(chord_pos.distance(Point(p))) for p in run_pts), default=0.0)

    # Sample neg_net points between q_start and q_end and measure lateral deviation
    chord_neg = LineString([q_start, q_end]) if span_neg > 1e-6 else Point(q_start)
    ux = (q_end[0] - q_start[0]) / span_neg if span_neg > 1e-6 else 0.0
    uy = (q_end[1] - q_start[1]) / span_neg if span_neg > 1e-6 else 0.0
    search_lat = max(max_phase_bump_span_mm, 6.0)
    dev_neg = 0.0
    for nseg, nline in zip(neg_segs, neg_lines, strict=True):
        if float(nline.distance(chord_neg)) > search_lat:
            continue
        nlen = _seg_len(nseg)
        nsteps = max(1, int(math.ceil(nlen / 0.20)))
        for k in range(nsteps + 1):
            t = k / nsteps
            qx = nseg.start_mm[0] + t * (nseg.end_mm[0] - nseg.start_mm[0])
            qy = nseg.start_mm[1] + t * (nseg.end_mm[1] - nseg.start_mm[1])
            if span_neg > 1e-6:
                proj = (qx - q_start[0]) * ux + (qy - q_start[1]) * uy
                if proj < -0.15 or proj > span_neg + 0.15:
                    continue
                d = abs((qx - q_start[0]) * (-uy) + (qy - q_start[1]) * ux)
            else:
                d = float(chord_neg.distance(Point(qx, qy)))
            if d <= search_lat and d > dev_neg:
                dev_neg = d

    is_two_sided = dev_pos > 0.065 and dev_neg > 0.065
    if not coupled_before or not coupled_after:
        return False, is_two_sided

    hard_span_cap = max(max_phase_bump_span_mm, arc_max_phase_bump_span_mm)
    if axial_span > hard_span_cap + 1e-6:
        return False, is_two_sided

    # Build local bounding box enclosing both legs across the bump
    all_x = [p[0] for p in run_pts] + [q_start[0], q_end[0]]
    all_y = [p[1] for p in run_pts] + [q_start[1], q_end[1]]
    bump_box = box(min(all_x), min(all_y), max(all_x), max(all_y)).buffer(0.25)

    # If neg_net bowed outward, expand bump_box to include neg_net's detoured segments
    if dev_neg > 0.06:
        neg_near: list[LineString] = []
        for nseg, nl in zip(neg_segs, neg_lines, strict=True):
            if float(nl.distance(chord_neg)) > dev_neg + 1.0 or float(nl.distance(bump_box)) > 2.5:
                continue
            if span_neg > 1e-6:
                m_x, m_y = _seg_mid(nseg)
                proj = (m_x - q_start[0]) * ux + (m_y - q_start[1]) * uy
                if proj < -0.25 or proj > span_neg + 0.25:
                    continue
            neg_near.append(nl)
        if neg_near:
            u_geom = shapely.unary_union([bump_box, *neg_near])
            minx, miny, maxx, maxy = u_geom.bounds
            bump_box = box(minx, miny, maxx, maxy).buffer(0.25)

    # Must pass SI_MEANDER_GEOMETRY locally
    check_box = bump_box.buffer(0.35)
    for bx, by in meander_bad_pts:
        if check_box.covers(Point(bx, by)):
            return False, is_two_sided

    # Single-sided requirement: ONE leg stays straight (<= 0.065 mm), ONE leg detours (> 0.08 mm)
    if min(dev_pos, dev_neg) > 0.065:
        return False, True  # Symmetric / two-sided belly split!
    if max(dev_pos, dev_neg) <= 0.08:
        return False, False

    # Uniform trunk width requirement across all segments touching the bump window
    max_w_tol = max(width_abs_tol_mm, width_rel_tol * w_nom) + 1e-6
    for seg in (*pos_segs, *neg_segs):
        sline = LineString([seg.start_mm, seg.end_mm])
        if sline.intersects(bump_box) and abs(seg.width_mm - w_nom) > max_w_tol:
            return False, False

    if axial_span <= max_phase_bump_span_mm + 1e-6:
        return True, False

    # Extended span (> 4.5 mm up to 25.0 mm) is exclusively for clean single-sided
    # multi-wave tangent circular arc meanders (is_arc=True, zero non-arc corners).
    if dev_pos >= dev_neg:
        detour_segs = pos_segs
        d_start, d_end, d_span = start_pt, end_pt, span_pos
    else:
        detour_segs = neg_segs
        d_start, d_end, d_span = q_start, q_end, span_neg
    if d_span <= 1e-6:
        return False, False
    dux = (d_end[0] - d_start[0]) / d_span
    duy = (d_end[1] - d_start[1]) / d_span
    window_segs: list[TraceSegment] = []
    for seg in detour_segs:
        sline = LineString([seg.start_mm, seg.end_mm])
        if not sline.intersects(bump_box):
            continue
        mx, my = _seg_mid(seg)
        proj = (mx - d_start[0]) * dux + (my - d_start[1]) * duy
        if -0.15 <= proj <= d_span + 0.15:
            window_segs.append(seg)
    if not any(seg.is_arc for seg in window_segs):
        return False, False

    # Reject any non-arc polyline corner (> 2.5 deg) inside the extended detour window.
    w_adj: dict[tuple[float, float], list[tuple[tuple[float, float], TraceSegment]]] = defaultdict(
        list
    )
    for seg in window_segs:
        w_adj[_pt_key(seg.start_mm)].append((seg.end_mm, seg))
        w_adj[_pt_key(seg.end_mm)].append((seg.start_mm, seg))
    for vkey, inc in w_adj.items():
        if len(inc) != 2:
            continue
        (other_a, seg_a), (other_b, seg_b) = inc
        if seg_a.is_arc or seg_b.is_arc:
            continue
        proj_v = (vkey[0] - d_start[0]) * dux + (vkey[1] - d_start[1]) * duy
        if -0.05 <= proj_v <= d_span + 0.05 and _angle_deflection_deg(other_a, vkey, other_b) > 2.5:
            return False, False

    return True, False


def _is_clean_single_sided_phase_bump(
    *,
    run_pts: Sequence[tuple[float, float]],
    coupled_before: bool,
    coupled_after: bool,
    pos_segs: Sequence[TraceSegment],
    neg_segs: Sequence[TraceSegment],
    neg_lines: Sequence[LineString],
    neg_tree: STRtree,
    w_nom: float,
    width_rel_tol: float,
    width_abs_tol_mm: float,
    max_phase_bump_span_mm: float,
    meander_bad_pts: Sequence[tuple[float, float]],
    arc_max_phase_bump_span_mm: float = 25.0,
) -> bool:
    """Return True if a widened-gap run is a valid local single-sided phase bump."""
    is_clean, _ = _classify_single_sided_phase_bump(
        run_pts=run_pts,
        coupled_before=coupled_before,
        coupled_after=coupled_after,
        pos_segs=pos_segs,
        neg_segs=neg_segs,
        neg_lines=neg_lines,
        neg_tree=neg_tree,
        w_nom=w_nom,
        width_rel_tol=width_rel_tol,
        width_abs_tol_mm=width_abs_tol_mm,
        max_phase_bump_span_mm=max_phase_bump_span_mm,
        meander_bad_pts=meander_bad_pts,
        arc_max_phase_bump_span_mm=arc_max_phase_bump_span_mm,
    )
    return is_clean


def _check_diff_gap_uniformity(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    layer_geom: dict[str, LayerTransmissionGeometry],
    *,
    gap_dev_ratio: float,
    min_gap_span_mm: float,
    pad_exempt_mm: float,
    net_filter: set[str] | None,
    max_phase_bump_span_mm: float = 4.5,
    width_rel_tol: float = 0.10,
    width_abs_tol_mm: float = 0.02,
    meander_findings: Sequence[DiffGeometryFinding] = (),
) -> list[DiffGeometryFinding]:
    findings: list[DiffGeometryFinding] = []
    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net and not p.is_placeholder:
            pads_by_net[p.net].append(p)
    vias_by_net: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    for v in board.vias:
        if v.net:
            vias_by_net[v.net].append((v.x_mm, v.y_mm, 0.5 * max(v.pad_mm, v.drill_mm, 0.3)))

    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if t.net and _seg_len(t) > 1e-6:
            traces_by_net_layer[(t.net, t.layer)].append(t)

    meander_pts_by_net_layer: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for mf in meander_findings:
        if mf.rule_id == SI_MEANDER_GEOMETRY and mf.net and mf.layer and mf.at_mm:
            meander_pts_by_net_layer[(mf.net, mf.layer)].append(mf.at_mm)

    step_mm = 0.15
    for pair_name, pos_net, neg_net in pairs:
        if net_filter is not None and pos_net not in net_filter and neg_net not in net_filter:
            continue
        layers = {layer for (n, layer) in traces_by_net_layer if n == pos_net} & {
            layer for (n, layer) in traces_by_net_layer if n == neg_net
        }
        fanout_pts: list[tuple[float, float, float]] = [
            (p.x_mm, p.y_mm, _pad_radius(p))
            for p in (*pads_by_net.get(pos_net, []), *pads_by_net.get(neg_net, []))
        ]
        fanout_pts.extend(vias_by_net.get(pos_net, []))
        fanout_pts.extend(vias_by_net.get(neg_net, []))

        for layer in sorted(layers):
            pos_segs = _dedup_stroke_facets(traces_by_net_layer[(pos_net, layer)])
            neg_segs = _dedup_stroke_facets(traces_by_net_layer[(neg_net, layer)])
            w_nom = _weighted_median([(s.width_mm, _seg_len(s)) for s in (*pos_segs, *neg_segs)])
            if w_nom <= 0.0:
                continue
            s_nom = _pair_nominal_gap_mm(pos_segs, neg_segs, w_nom, fanout_pts, pad_exempt_mm)
            gap_limit = s_nom * (1.0 + gap_dev_ratio)

            neg_lines = [LineString([s.start_mm, s.end_mm]) for s in neg_segs]
            neg_widths = [s.width_mm for s in neg_segs]
            neg_tree = STRtree(neg_lines)

            if layer not in layer_geom:
                layer_geom[layer] = _resolve_layer_transmission_geometry(board, layer)
            geom = layer_geom[layer]
            _, _, z_diff_nom, _ = geom.coupled(w_nom, s_nom)

            meander_bad_pts = meander_pts_by_net_layer.get(
                (pos_net, layer), []
            ) + meander_pts_by_net_layer.get((neg_net, layer), [])

            # Walk continuous head-to-tail polylines on pos_net to measure true widened spans.
            polylines = _chain_segments_into_polylines(pos_segs)
            for chain in polylines:
                run_pts: list[tuple[float, float]] = []
                run_gaps: list[float] = []
                run_len = 0.0
                prev_pt: tuple[float, float] | None = None
                had_coupled_before = False

                def _flush_run(
                    *,
                    coupled_before: bool,
                    coupled_after: bool,
                    _pos_segs: list[TraceSegment] = pos_segs,
                    _neg_segs: list[TraceSegment] = neg_segs,
                    _neg_lines: list[LineString] = neg_lines,
                    _neg_tree: STRtree = neg_tree,
                    _w_nom: float = w_nom,
                    _meander_bad_pts: list[tuple[float, float]] = meander_bad_pts,
                    _geom: LayerTransmissionGeometry = geom,
                    _z_diff_nom: float = z_diff_nom,
                    _layer: str = layer,
                    _pos_net: str = pos_net,
                    _neg_net: str = neg_net,
                    _pair_name: str = pair_name,
                    _gap_limit: float = gap_limit,
                    _s_nom: float = s_nom,
                ) -> None:
                    nonlocal run_pts, run_gaps, run_len, prev_pt
                    if run_len > min_gap_span_mm and run_pts:
                        is_clean_bump, is_two_sided = _classify_single_sided_phase_bump(
                            run_pts=run_pts,
                            coupled_before=coupled_before,
                            coupled_after=coupled_after,
                            pos_segs=_pos_segs,
                            neg_segs=_neg_segs,
                            neg_lines=_neg_lines,
                            neg_tree=_neg_tree,
                            w_nom=_w_nom,
                            width_rel_tol=width_rel_tol,
                            width_abs_tol_mm=width_abs_tol_mm,
                            max_phase_bump_span_mm=max_phase_bump_span_mm,
                            meander_bad_pts=_meander_bad_pts,
                        )
                        if not is_clean_bump:
                            max_gap = max(run_gaps)
                            avg_gap = sum(run_gaps) / len(run_gaps)
                            start_pt = run_pts[0]
                            end_pt = run_pts[-1]
                            mid_pt = run_pts[len(run_pts) // 2]
                            _, _, z_diff_wide, _ = _geom.coupled(_w_nom, max_gap)
                            delta_z = z_diff_wide - _z_diff_nom
                            findings.append(
                                DiffGeometryFinding(
                                    rule_id=SI_DIFF_GAP_UNIFORMITY,
                                    severity="warning",
                                    blocking=False,
                                    layer=_layer,
                                    net=_pos_net,
                                    nets=(_pos_net, _neg_net),
                                    pair=_pair_name,
                                    at_mm=mid_pt,
                                    start_mm=start_pt,
                                    end_mm=end_pt,
                                    measured=max_gap,
                                    limit=_gap_limit,
                                    unit="mm",
                                    message=(
                                        f"差分对 {_pair_name} 在 {_layer} 层存在非必要间距外扩"
                                        f"（鼓包/分叉）：持续长度 {run_len:.2f} mm，"
                                        f"最大间距 {max_gap:.3f} mm "
                                        f"(标称 {_s_nom:.3f} mm，上限 {_gap_limit:.3f} mm)，"
                                        f"ΔZ_diff={delta_z:+.2f} Ω。"
                                    ),
                                    details={
                                        "nominal_gap_mm": _r4(_s_nom),
                                        "max_gap_mm": _r4(max_gap),
                                        "avg_gap_mm": _r4(avg_gap),
                                        "span_mm": _r4(run_len),
                                        "two_sided": is_two_sided,
                                        "z_diff_nom_ohm": _r4(_z_diff_nom),
                                        "z_diff_wide_ohm": _r4(z_diff_wide),
                                        "delta_z_diff_ohm": _r4(delta_z),
                                    },
                                )
                            )
                    run_pts = []
                    run_gaps = []
                    run_len = 0.0
                    prev_pt = None

                for seg, p0, p1 in chain:
                    length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    steps = max(1, int(math.ceil(length / step_mm)))
                    for k in range(steps + 1):
                        if (
                            k == 0
                            and prev_pt is not None
                            and math.hypot(p0[0] - prev_pt[0], p0[1] - prev_pt[1]) <= 1e-4
                        ):
                            continue  # Avoid double-sampling shared chain vertex
                        t = k / steps
                        px = p0[0] + t * (p1[0] - p0[0])
                        py = p0[1] + t * (p1[1] - p0[1])
                        in_fanout = any(
                            math.hypot(px - fx, py - fy) - fr <= pad_exempt_mm
                            for fx, fy, fr in fanout_pts
                        )
                        if in_fanout:
                            _flush_run(
                                coupled_before=had_coupled_before,
                                coupled_after=False,
                            )
                            had_coupled_before = False
                            continue
                        pt = Point(px, py)
                        idx = int(neg_tree.nearest(pt))
                        dist = float(neg_lines[idx].distance(pt))
                        gap = max(0.0, dist - 0.5 * (seg.width_mm + neg_widths[idx]))
                        if gap > gap_limit:
                            if prev_pt is not None:
                                run_len += math.hypot(px - prev_pt[0], py - prev_pt[1])
                            run_pts.append((px, py))
                            run_gaps.append(gap)
                            prev_pt = (px, py)
                        else:
                            _flush_run(
                                coupled_before=had_coupled_before,
                                coupled_after=True,
                            )
                            had_coupled_before = True
                _flush_run(coupled_before=had_coupled_before, coupled_after=False)

    return findings


# ---------------------------------------------------------------------------
# Rule 3: SI_MEANDER_GEOMETRY
# ---------------------------------------------------------------------------
def _angle_deflection_deg(
    a_other: tuple[float, float],
    vertex: tuple[float, float],
    b_other: tuple[float, float],
) -> float:
    """Turn deflection angle in degrees: 0 = straight, 45 = miter, 90 = right, >90 = acute."""
    # Incoming vector: a_other -> vertex; Outgoing vector: vertex -> b_other
    v1x, v1y = vertex[0] - a_other[0], vertex[1] - a_other[1]
    v2x, v2y = b_other[0] - vertex[0], b_other[1] - vertex[1]
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 <= 1e-9 or n2 <= 1e-9:
        return 0.0
    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
    return math.degrees(math.acos(cos_a))


def _partner_lateral_deviation_mm(
    a_pt: tuple[float, float],
    b_pt: tuple[float, float],
    partner_segs: Sequence[TraceSegment],
    partner_lines: Sequence[LineString],
    partner_tree: STRtree,
    max_couple_dist_mm: float,
) -> float | None:
    """Measure max lateral deviation of ``partner_segs`` across the span opposite ``[a_pt, b_pt]``.

    Returns ``None`` if ``a_pt`` or ``b_pt`` is not coupled near the partner leg.
    """
    if not partner_segs:
        return None
    idx_s = int(partner_tree.nearest(Point(a_pt)))
    idx_e = int(partner_tree.nearest(Point(b_pt)))
    if (
        float(partner_lines[idx_s].distance(Point(a_pt))) > max_couple_dist_mm
        or float(partner_lines[idx_e].distance(Point(b_pt))) > max_couple_dist_mm
    ):
        return None
    np_s = shapely.shortest_line(Point(a_pt), partner_lines[idx_s])
    np_e = shapely.shortest_line(Point(b_pt), partner_lines[idx_e])
    q_start = (float(np_s.coords[-1][0]), float(np_s.coords[-1][1]))
    q_end = (float(np_e.coords[-1][0]), float(np_e.coords[-1][1]))
    span = math.hypot(q_end[0] - q_start[0], q_end[1] - q_start[1])
    if span <= 1e-4:
        return None
    ux = (q_end[0] - q_start[0]) / span
    uy = (q_end[1] - q_start[1]) / span
    chord = LineString([q_start, q_end])
    search_lat = max(max_couple_dist_mm, 4.0)
    max_dev = 0.0
    for pseg, pline in zip(partner_segs, partner_lines, strict=True):
        if float(pline.distance(chord)) > search_lat:
            continue
        plen = _seg_len(pseg)
        steps = max(1, int(math.ceil(plen / 0.20)))
        for k in range(steps + 1):
            t = k / steps
            qx = pseg.start_mm[0] + t * (pseg.end_mm[0] - pseg.start_mm[0])
            qy = pseg.start_mm[1] + t * (pseg.end_mm[1] - pseg.start_mm[1])
            proj = (qx - q_start[0]) * ux + (qy - q_start[1]) * uy
            if proj < -0.15 or proj > span + 0.15:
                continue
            d = abs((qx - q_start[0]) * (-uy) + (qy - q_start[1]) * ux)
            if d <= search_lat and d > max_dev:
                max_dev = d
    return max_dev


def _detect_non_arc_meanders_on_chain(
    chain: Sequence[tuple[TraceSegment, tuple[float, float], tuple[float, float]]],
    *,
    w_nom: float,
    h_diel: float,
    net_pads: Sequence[Pad],
    pad_exempt_mm: float,
    partner_segs: Sequence[TraceSegment],
    partner_lines: Sequence[LineString],
    partner_tree: STRtree | None,
) -> list[tuple[tuple[float, float], str, int]]:
    """Detect non-arc polyline meanders on one chain.

    Returns list of ``(at_mm, pattern_code, corner_count)`` for:
    1. ``antiparallel_foldback``: non-adjacent antiparallel arms whose turnback lacks
       ``is_arc=True`` and has ``>= 30 deg`` polyline corners;
    2. ``single_sided_polyline_bump``: differential-pair one-sided detour leaving and
       returning to the same trunk axis with ``>= 3`` non-arc corners (``30..100 deg``)
       while the partner leg runs straight;
    3. ``sawtooth_wave``: ``>= 3`` consecutive non-arc corners (``35..100 deg``) with
       alternating turn signs (>= 2 reversals), oscillating laterally, and no ``is_arc=True``.
    """
    if len(chain) < 3:
        return []

    def _pt_in_pad_exempt(pt: tuple[float, float]) -> bool:
        if not net_pads or pad_exempt_mm <= 0.0:
            return False
        return any(
            math.hypot(pt[0] - p.x_mm, pt[1] - p.y_mm) - _pad_radius(p) <= pad_exempt_mm
            for p in net_pads
        )

    # Collapse consecutive collinear non-arc straight segments so split trunks stay intact.
    # Each logical entry: (start_pt, end_pt, is_arc, raw_segs)
    logical: list[tuple[tuple[float, float], tuple[float, float], bool, list[TraceSegment]]] = []
    for seg, p0, p1 in chain:
        slen = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if slen <= 1e-6:
            continue
        if logical and not seg.is_arc and not logical[-1][2]:
            lp0, lp1, _, lsegs = logical[-1]
            if _angle_deflection_deg(lp0, lp1, p1) <= 2.5:
                logical[-1] = (lp0, p1, False, [*lsegs, seg])
                continue
        logical.append((p0, p1, bool(seg.is_arc), [seg]))

    n = len(logical)
    if n < 3:
        return []

    unit_vecs: list[tuple[float, float]] = []
    lengths: list[float] = []
    lines: list[LineString] = []
    for p0, p1, _, _ in logical:
        ln = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        lengths.append(ln)
        unit_vecs.append(((p1[0] - p0[0]) / ln, (p1[1] - p0[1]) / ln))
        lines.append(LineString([p0, p1]))

    # Vertex turn metadata at interior vertex k joining logical[k-1] -> logical[k]
    # turns[k] = (vertex_pt, deflection_deg, turn_sign, is_non_arc_join)
    turns: dict[int, tuple[tuple[float, float], float, int, bool]] = {}
    for k in range(1, n):
        p_prev0, v_pt, is_arc_prev, _ = logical[k - 1]
        _, p_next1, is_arc_next, _ = logical[k]
        defl = _angle_deflection_deg(p_prev0, v_pt, p_next1)
        u1 = unit_vecs[k - 1]
        u2 = unit_vecs[k]
        cross = u1[0] * u2[1] - u1[1] * u2[0]
        sign = 1 if cross > 1e-6 else (-1 if cross < -1e-6 else 0)
        turns[k] = (v_pt, defl, sign, (not is_arc_prev and not is_arc_next))

    hits: list[tuple[tuple[float, float], str, int]] = []

    # Pattern 1: Antiparallel self-folding arms without arcs
    max_arm_center_dist = max(10.0 * w_nom, 10.0 * h_diel, 2.5)
    for i in range(n - 2):
        if logical[i][2] or lengths[i] < 0.15:
            continue
        p0_i, p1_i, _, segs_i = logical[i]
        ui = unit_vecs[i]
        for j in range(i + 2, n):
            if logical[j][2] or lengths[j] < 0.15:
                continue
            uj = unit_vecs[j]
            if ui[0] * uj[0] + ui[1] * uj[1] > -0.90:
                continue
            p0_j, p1_j, _, segs_j = logical[j]
            proj0 = (p0_j[0] - p0_i[0]) * ui[0] + (p0_j[1] - p0_i[1]) * ui[1]
            proj1 = (p1_j[0] - p0_i[0]) * ui[0] + (p1_j[1] - p0_i[1]) * ui[1]
            ov = min(lengths[i], max(proj0, proj1)) - max(0.0, min(proj0, proj1))
            if ov < 0.15:
                continue
            cdist = float(lines[i].distance(lines[j]))
            if cdist > max_arm_center_dist + 1e-6:
                continue
            bridge_len = sum(lengths[k] for k in range(i + 1, j))
            if bridge_len > max(3.0 * cdist + 1.0, 6.0):
                continue
            if any(logical[k][2] for k in range(i + 1, j)):
                continue
            bridge_corners = [
                k for k in range(i + 1, j + 1) if turns[k][3] and turns[k][1] >= 30.0
            ]
            if not bridge_corners:
                continue
            if all(_segment_in_pad_fanout(s, net_pads, pad_exempt_mm) for s in segs_i) and all(
                _segment_in_pad_fanout(s, net_pads, pad_exempt_mm) for s in segs_j
            ):
                continue
            mid_k = bridge_corners[len(bridge_corners) // 2]
            hits.append((turns[mid_k][0], "antiparallel_foldback", len(bridge_corners)))
            break

    # Pattern 2: Differential pair single-sided polyline bump returning to same trunk axis
    if partner_tree is not None and partner_segs:
        max_couple_dist = max(8.0 * w_nom, 2.5)
        i = 0
        while i < n - 2:
            if logical[i][2]:
                i += 1
                continue
            ui = unit_vecs[i]
            ni = (-ui[1], ui[0])
            a_pt = logical[i][1]
            matched_j: int | None = None
            for j in range(i + 2, n):
                if logical[j][2]:
                    continue
                uj = unit_vecs[j]
                if ui[0] * uj[0] + ui[1] * uj[1] < 0.985:
                    continue
                b_pt = logical[j][0]
                fwd = (b_pt[0] - a_pt[0]) * ui[0] + (b_pt[1] - a_pt[1]) * ui[1]
                if fwd <= 0.10 or fwd > 25.0:
                    continue
                ret_dev = abs((b_pt[0] - a_pt[0]) * ni[0] + (b_pt[1] - a_pt[1]) * ni[1])
                if ret_dev > 0.10:
                    continue
                if any(logical[k][2] for k in range(i + 1, j)):
                    continue
                interior_verts = [logical[k][0] for k in range(i + 1, j + 1)]
                if all(_pt_in_pad_exempt(pt) for pt in interior_verts):
                    continue
                peak_lat = max(
                    abs((pt[0] - a_pt[0]) * ni[0] + (pt[1] - a_pt[1]) * ni[1])
                    for pt in interior_verts
                )
                if peak_lat < 0.12:
                    continue
                qual_corners = [
                    k for k in range(i + 1, j + 1) if turns[k][3] and 30.0 <= turns[k][1] <= 100.0
                ]
                if len(qual_corners) < 3:
                    continue
                partner_dev = _partner_lateral_deviation_mm(
                    a_pt, b_pt, partner_segs, partner_lines, partner_tree, max_couple_dist
                )
                if partner_dev is not None and partner_dev <= 0.065:
                    mid_pt = interior_verts[len(interior_verts) // 2]
                    hits.append((mid_pt, "single_sided_polyline_bump", len(qual_corners)))
                    matched_j = j
                    break
            i = matched_j if matched_j is not None else (i + 1)

    # Pattern 3: Continuous sawtooth wave \/\/\/ (>= 3 alternating non-arc turns 35..100 deg)
    k = 1
    while k < n:
        v_pt, defl, sign, is_non_arc = turns[k]
        if not (is_non_arc and 35.0 <= defl <= 100.0 and sign != 0):
            k += 1
            continue
        run_end = k
        while run_end + 1 < n:
            _, n_defl, n_sign, n_non_arc = turns[run_end + 1]
            if n_non_arc and 35.0 <= n_defl <= 100.0 and n_sign == -turns[run_end][2]:
                run_end += 1
            else:
                break
        run_len = run_end - k + 1
        if run_len >= 3:
            run_verts = [turns[idx][0] for idx in range(k, run_end + 1)]
            if not all(_pt_in_pad_exempt(pt) for pt in run_verts):
                # Require genuine lateral oscillation (excludes monotonic two-shift staircases)
                u_entry = unit_vecs[k - 1]
                u_exit = unit_vecs[run_end]
                if u_entry[0] * u_exit[0] + u_entry[1] * u_exit[1] >= 0.96:
                    ax_x, ax_y = u_entry
                    check_segs = range(k, run_end)
                else:
                    p_first, p_last = run_verts[0], run_verts[-1]
                    cd = math.hypot(p_last[0] - p_first[0], p_last[1] - p_first[1])
                    if cd > 1e-4:
                        ax_x, ax_y = (p_last[0] - p_first[0]) / cd, (p_last[1] - p_first[1]) / cd
                    else:
                        ax_x, ax_y = u_entry
                    check_segs = range(k - 1, run_end + 1)
                nx_ax, ny_ax = -ax_y, ax_x
                lats = [
                    unit_vecs[s_idx][0] * nx_ax + unit_vecs[s_idx][1] * ny_ax
                    for s_idx in check_segs
                ]
                if lats and max(lats) > 0.15 and min(lats) < -0.15:
                    mid_pt = run_verts[len(run_verts) // 2]
                    hits.append((mid_pt, "sawtooth_wave", run_len))
        k = run_end + 1

    return hits


def _check_meander_geometry(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    layer_geom: dict[str, LayerTransmissionGeometry],
    *,
    meander_spacing_ratio: float,
    require_arc_meander: bool = False,
    pad_exempt_mm: float,
    net_filter: set[str] | None,
    explicit_scope: bool = False,
) -> list[DiffGeometryFinding]:
    findings: list[DiffGeometryFinding] = []
    fast_nets = _fast_and_paired_nets(board, pairs)
    pair_of = {n: pair for pair, p, q in pairs for n in (p, q)}
    mate_of = {a: b for _, p, q in pairs for a, b in ((p, q), (q, p))}

    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net and not p.is_placeholder:
            pads_by_net[p.net].append(p)
    vias_by_net: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for v in board.vias:
        if v.net:
            vias_by_net[v.net].append((v.x_mm, v.y_mm))

    all_traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if not t.net or _seg_len(t) <= 1e-6:
            continue
        all_traces_by_net_layer[(t.net, t.layer)].append(t)
        if net_filter is not None and t.net not in net_filter:
            continue
        in_scope = t.net in fast_nets or (
            explicit_scope
            and net_filter is not None
            and t.net in net_filter
            and not is_ground_like_net(t.net)
            and not is_power_or_supply_net(t.net)
        )
        if in_scope:
            traces_by_net_layer[(t.net, t.layer)].append(t)

    for (net_name, layer), raw_segs in sorted(traces_by_net_layer.items()):
        segs = _dedup_stroke_facets(raw_segs)
        if len(segs) < 2:
            continue
        if layer not in layer_geom:
            layer_geom[layer] = _resolve_layer_transmission_geometry(board, layer)
        geom = layer_geom[layer]
        h_diel = geom.h_mm
        w_nom = _weighted_median([(s.width_mm, s.path_length_mm) for s in segs])
        min_self_gap = max(meander_spacing_ratio * w_nom, meander_spacing_ratio * h_diel)
        arc_centers = _build_arc_centers(segs)

        # Build vertex incidence graph for this (net, layer)
        # Map vertex -> list of (seg_index, other_endpoint, seg)
        adj: dict[tuple[float, float], list[tuple[int, tuple[float, float], TraceSegment]]] = (
            defaultdict(list)
        )
        for idx, seg in enumerate(segs):
            adj[_pt_key(seg.start_mm)].append((idx, seg.end_mm, seg))
            adj[_pt_key(seg.end_mm)].append((idx, seg.start_mm, seg))

        net_pads = pads_by_net.get(net_name, [])
        net_vias = vias_by_net.get(net_name, [])

        # (A) Corner geometry check at degree-2 vertices
        for vkey, inc in adj.items():
            if len(inc) != 2:
                continue
            (_, other_a, seg_a), (_, other_b, seg_b) = inc
            vx, vy = vkey
            # Skip vertices directly on a pad or via
            if any(math.hypot(vx - p.x_mm, vy - p.y_mm) <= _pad_radius(p) + 0.1 for p in net_pads):
                continue
            if any(math.hypot(vx - ux, vy - uy) <= 0.25 for ux, uy in net_vias):
                continue

            if seg_a.is_arc and seg_b.is_arc:
                if seg_a.arc_id is not None and seg_a.arc_id == seg_b.arc_id:
                    continue  # Internal chord join of the same circular arc
                defl = _tangent_deflection_deg(
                    seg_a, other_a, (vx, vy), seg_b, other_b, arc_centers
                )
                both_exact = (
                    seg_a.arc_id is not None
                    and seg_a.arc_id in arc_centers
                    and seg_b.arc_id is not None
                    and seg_b.arc_id in arc_centers
                )
                if defl <= (10.0 if both_exact else 25.0):
                    continue
            elif seg_a.is_arc or seg_b.is_arc:
                defl = _tangent_deflection_deg(
                    seg_a, other_a, (vx, vy), seg_b, other_b, arc_centers
                )
                arc_seg = seg_a if seg_a.is_arc else seg_b
                if arc_seg.arc_id is not None and arc_seg.arc_id in arc_centers:
                    if defl <= 10.0:
                        continue  # C1-tangent straight-to-arc junction
                elif defl <= 25.0 and _seg_len(arc_seg) <= 0.6:
                    continue
            else:
                defl = _angle_deflection_deg(other_a, (vx, vy), other_b)
                if defl <= 2.5:
                    continue  # Straight continuation
                if not require_arc_meander:
                    # Legacy compatibility for editable=False synthetic chords without is_arc
                    if (not seg_a.editable and not seg_b.editable) and defl < 80.0:
                        continue
                    if (not seg_a.editable or not seg_b.editable) and defl <= 45.0:
                        continue
                    if defl <= 25.0 and min(_seg_len(seg_a), _seg_len(seg_b)) <= 0.6:
                        continue
                # Clean 45-degree miter
                if 40.0 <= defl <= 50.0:
                    continue

            # Classify bad corner
            if defl > 95.0:
                issue = "锐角折弯"
                reason = (
                    f"转角偏转 {defl:.1f}°（内角 {180.0 - defl:.1f}° < 85°），"
                    "会引起严重阻抗不连续与酸蚀陷阱"
                )
            elif 85.0 <= defl <= 95.0:
                issue = "未倒角 90° 直角"
                reason = (
                    f"转角偏转 {defl:.1f}°，直角拐角等效局部寄生电容增大，应改为 45° 倒角或相切圆弧"
                )
            else:
                issue = "非规范斜角折弯"
                reason = (
                    f"转角偏转 {defl:.1f}°，既非 45° 倒角也非相切圆弧，建议统一为 45° 或圆弧绕线"
                )

            findings.append(
                DiffGeometryFinding(
                    rule_id=SI_MEANDER_GEOMETRY,
                    severity="warning",
                    blocking=False,
                    layer=layer,
                    net=net_name,
                    nets=(net_name,),
                    pair=pair_of.get(net_name),
                    at_mm=(vx, vy),
                    measured=defl,
                    limit=45.0,
                    unit="deg",
                    message=f"绕线/高速走线 {net_name} ({layer}) 存在{issue}：{reason}。",
                    details={
                        "subrule": "corner_geometry",
                        "issue": issue,
                        "deflection_deg": _r4(defl),
                        "interior_angle_deg": _r4(180.0 - defl),
                    },
                )
            )

        # (B) Self-coupling spacing check between non-adjacent parallel segments of the same net
        lines = [LineString([s.start_mm, s.end_mm]) for s in segs]
        tree = STRtree(lines)
        reported_pairs: set[tuple[int, int]] = set()
        meander_seg_indices: set[int] = set()
        for i, seg_a in enumerate(segs):
            if seg_a.is_arc:
                continue
            len_a = _seg_len(seg_a)
            if len_a < 0.15:
                continue
            ua_x = (seg_a.end_mm[0] - seg_a.start_mm[0]) / len_a
            ua_y = (seg_a.end_mm[1] - seg_a.start_mm[1]) / len_a
            a_keys = {_pt_key(seg_a.start_mm), _pt_key(seg_a.end_mm)}
            search_r = max(min_self_gap, 5.0 * w_nom) + seg_a.width_mm + w_nom + 0.05
            for j in tree.query(lines[i], predicate="dwithin", distance=search_r):
                j = int(j)
                if j <= i or (i, j) in reported_pairs:
                    continue
                seg_b = segs[j]
                if seg_b.is_arc:
                    continue
                b_keys = {_pt_key(seg_b.start_mm), _pt_key(seg_b.end_mm)}
                if a_keys & b_keys:
                    continue  # Directly connected segments at a corner
                len_b = _seg_len(seg_b)
                if len_b < 0.15:
                    continue
                ub_x = (seg_b.end_mm[0] - seg_b.start_mm[0]) / len_b
                ub_y = (seg_b.end_mm[1] - seg_b.start_mm[1]) / len_b
                # Must be approximately parallel (|cos(angle)| >= 0.96, i.e. <= ~16 deg)
                if abs(ua_x * ub_x + ua_y * ub_y) < 0.96:
                    continue
                # Check projection overlap along seg_a
                proj0 = (seg_b.start_mm[0] - seg_a.start_mm[0]) * ua_x + (
                    seg_b.start_mm[1] - seg_a.start_mm[1]
                ) * ua_y
                proj1 = (seg_b.end_mm[0] - seg_a.start_mm[0]) * ua_x + (
                    seg_b.end_mm[1] - seg_a.start_mm[1]
                ) * ua_y
                ov_lo = max(0.0, min(proj0, proj1))
                ov_hi = min(len_a, max(proj0, proj1))
                overlap = ov_hi - ov_lo
                if overlap < 0.2:
                    continue
                meander_seg_indices.add(i)
                meander_seg_indices.add(j)
                # Compute edge-to-edge gap
                center_dist = float(lines[i].distance(lines[j]))
                gap = max(0.0, center_dist - 0.5 * (seg_a.width_mm + seg_b.width_mm))
                if gap + 1e-4 >= min_self_gap:
                    continue
                # Skip if both segments are tiny pad fanout stubs
                if _segment_in_pad_fanout(
                    seg_a, net_pads, pad_exempt_mm
                ) and _segment_in_pad_fanout(seg_b, net_pads, pad_exempt_mm):
                    continue
                reported_pairs.add((i, j))
                mid_ov = 0.5 * (ov_lo + ov_hi)
                at_pt = (seg_a.start_mm[0] + mid_ov * ua_x, seg_a.start_mm[1] + mid_ov * ua_y)
                findings.append(
                    DiffGeometryFinding(
                        rule_id=SI_MEANDER_GEOMETRY,
                        severity="warning",
                        blocking=False,
                        layer=layer,
                        net=net_name,
                        nets=(net_name,),
                        pair=pair_of.get(net_name),
                        at_mm=at_pt,
                        measured=gap,
                        limit=min_self_gap,
                        unit="mm",
                        message=(
                            f"蛇形绕线自耦合间距不足：{net_name} ({layer}) 相邻平行臂净距 "
                            f"{gap:.3f} mm < 要求 {min_self_gap:.3f} mm "
                            f"(max({meander_spacing_ratio:g}*W, "
                            f"{meander_spacing_ratio:g}*h_diel))，"
                            f"平行重叠 {overlap:.2f} mm，会缩短有效延时并引入阶梯反射。"
                        ),
                        details={
                            "subrule": "self_coupling_spacing",
                            "gap_mm": _r4(gap),
                            "min_required_gap_mm": _r4(min_self_gap),
                            "overlap_mm": _r4(overlap),
                            "nominal_width_mm": _r4(w_nom),
                            "h_diel_mm": _r4(h_diel),
                        },
                    )
                )

        # (B2) Pure-arc / arc-crest self-coupling spacing check by chain arc-length separation
        polylines = _chain_segments_into_polylines(segs)
        seg_idx_by_id = {id(s): idx for idx, s in enumerate(segs)}
        for chain in polylines:
            if not any(s.is_arc for s, _, _ in chain):
                continue
            # Sample points along the chain:
            # (s_mm, pt, unit_tangent, width, is_arc, seg_idx, arc_geom=(cx, cy, radius) | None)
            samples: list[
                tuple[
                    float,
                    tuple[float, float],
                    tuple[float, float],
                    float,
                    bool,
                    int,
                    tuple[float, float, float] | None,
                ]
            ] = []
            s_acc = 0.0
            for c_pos, (seg, p0, p1) in enumerate(chain):
                chord = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if chord <= 1e-6:
                    continue
                path_len = seg.path_length_mm
                s_idx = seg_idx_by_id.get(id(seg), -1)
                ux = (p1[0] - p0[0]) / chord
                uy = (p1[1] - p0[1]) / chord
                arc_geom: tuple[float, float, float] | None = None
                if seg.is_arc and seg.arc_id is not None and seg.arc_id in arc_centers:
                    cx, cy = arc_centers[seg.arc_id]
                    r_arc = 0.5 * (
                        math.hypot(p0[0] - cx, p0[1] - cy) + math.hypot(p1[0] - cx, p1[1] - cy)
                    )
                    if r_arc > 1.0e-9:
                        arc_geom = (cx, cy, r_arc)
                prev_same_arc = (
                    c_pos > 0
                    and seg.is_arc
                    and chain[c_pos - 1][0].is_arc
                    and seg.arc_id is not None
                    and seg.arc_id == chain[c_pos - 1][0].arc_id
                )
                next_same_arc = (
                    c_pos + 1 < len(chain)
                    and seg.is_arc
                    and chain[c_pos + 1][0].is_arc
                    and seg.arc_id is not None
                    and seg.arc_id == chain[c_pos + 1][0].arc_id
                )
                if seg.is_arc and not prev_same_arc:
                    t0 = _outgoing_unit_vec(seg, p0, p1, arc_centers)
                    samples.append((s_acc, p0, t0, seg.width_mm, True, s_idx, arc_geom))
                if seg.is_arc or chord <= 0.15:
                    mid = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
                    if arc_geom is not None:
                        cx, cy, r_arc = arc_geom
                        vx = mid[0] - cx
                        vy = mid[1] - cy
                        vn = math.hypot(vx, vy)
                        if vn > 1.0e-6 * r_arc:
                            mid = (cx + vx * (r_arc / vn), cy + vy * (r_arc / vn))
                    samples.append(
                        (
                            s_acc + 0.5 * path_len,
                            mid,
                            (ux, uy),
                            seg.width_mm,
                            seg.is_arc,
                            s_idx,
                            arc_geom,
                        )
                    )
                else:
                    n_sub = max(1, int(math.ceil(chord / 0.15)))
                    for k in range(n_sub):
                        frac = (k + 0.5) / n_sub
                        pt = (p0[0] + frac * (p1[0] - p0[0]), p0[1] + frac * (p1[1] - p0[1]))
                        samples.append(
                            (
                                s_acc + frac * path_len,
                                pt,
                                (ux, uy),
                                seg.width_mm,
                                False,
                                s_idx,
                                None,
                            )
                        )
                if seg.is_arc and not next_same_arc:
                    t1_back = _outgoing_unit_vec(seg, p1, p0, arc_centers)
                    samples.append(
                        (
                            s_acc + path_len,
                            p1,
                            (-t1_back[0], -t1_back[1]),
                            seg.width_mm,
                            True,
                            s_idx,
                            arc_geom,
                        )
                    )
                s_acc += path_len

            arc_clusters: list[tuple[tuple[float, float], float]] = []
            max_search_d = min_self_gap + max(s.width_mm for s, _, _ in chain) + 0.05
            for ia in range(len(samples)):
                s_a, pt_a, u_a, w_a, arc_a, idx_a, geom_a = samples[ia]
                for ib in range(ia + 1, len(samples)):
                    s_b, pt_b, u_b, w_b, arc_b, idx_b, geom_b = samples[ib]
                    if not (arc_a or arc_b):
                        continue
                    if s_b - s_a < max(1.5 * (w_a + w_b), 0.35):
                        continue
                    dot = u_a[0] * u_b[0] + u_a[1] * u_b[1]
                    if dot > -0.92:
                        continue
                    dx = pt_b[0] - pt_a[0]
                    dy = pt_b[1] - pt_a[1]
                    dist = math.hypot(dx, dy)
                    if dist >= max_search_d:
                        continue
                    axial_off = abs(dx * u_a[0] + dy * u_a[1])
                    if axial_off > max(0.35 * dist, 0.25):
                        continue
                    if arc_a and arc_b:
                        sin_half = math.sqrt(max(0.25, 0.5 * (1.0 - dot)))
                        eff_dist = dist / sin_half
                    else:
                        # Straight-arm vs anti-parallel arc: when the arc is concave toward
                        # the straight arm (e.g. opposite side of the same U-turn bending
                        # inward), restore the true parallel-arm normal distance (d_c + R ==
                        # 2*R for a tangent U-turn) instead of the foreshortened chord.
                        str_pt, str_u, arc_pt, arc_g = (
                            (pt_a, u_a, pt_b, geom_b) if arc_b else (pt_b, u_b, pt_a, geom_a)
                        )
                        if arc_g is not None:
                            cx, cy, r_arc = arc_g
                            nx, ny = -str_u[1], str_u[0]
                            if (arc_pt[0] - str_pt[0]) * nx + (arc_pt[1] - str_pt[1]) * ny < 0.0:
                                nx, ny = -nx, -ny
                            d_c = (cx - str_pt[0]) * nx + (cy - str_pt[1]) * ny
                            r_proj = (arc_pt[0] - cx) * nx + (arc_pt[1] - cy) * ny
                            if r_proj > 0.0 and d_c >= r_arc - 0.02:
                                eff_dist = max(dist, d_c + r_arc)
                            else:
                                eff_dist = dist
                        else:
                            sin_half = math.sqrt(max(0.25, 0.5 * (1.0 - dot)))
                            eff_dist = dist / sin_half
                    gap = max(0.0, eff_dist - 0.5 * (w_a + w_b))
                    if idx_a >= 0:
                        meander_seg_indices.add(idx_a)
                    if idx_b >= 0:
                        meander_seg_indices.add(idx_b)
                    if gap + 1e-4 >= min_self_gap:
                        continue
                    if (
                        idx_a >= 0
                        and idx_b >= 0
                        and _segment_in_pad_fanout(segs[idx_a], net_pads, pad_exempt_mm)
                        and _segment_in_pad_fanout(segs[idx_b], net_pads, pad_exempt_mm)
                    ):
                        continue
                    mid_ab = (0.5 * (pt_a[0] + pt_b[0]), 0.5 * (pt_a[1] + pt_b[1]))
                    cluster_r = max(2.0 * min_self_gap, 1.0)
                    merged = False
                    for c_i, (c_pt, c_gap) in enumerate(arc_clusters):
                        if math.hypot(mid_ab[0] - c_pt[0], mid_ab[1] - c_pt[1]) <= cluster_r:
                            if gap < c_gap:
                                arc_clusters[c_i] = (mid_ab, gap)
                            merged = True
                            break
                    if not merged:
                        arc_clusters.append((mid_ab, gap))

            for at_pt, gap in arc_clusters:
                findings.append(
                    DiffGeometryFinding(
                        rule_id=SI_MEANDER_GEOMETRY,
                        severity="warning",
                        blocking=False,
                        layer=layer,
                        net=net_name,
                        nets=(net_name,),
                        pair=pair_of.get(net_name),
                        at_mm=at_pt,
                        measured=gap,
                        limit=min_self_gap,
                        unit="mm",
                        message=(
                            f"圆弧蛇形绕线自耦合间距不足：{net_name} ({layer}) 相邻反相波峰/臂净距 "
                            f"{gap:.3f} mm < 要求 {min_self_gap:.3f} mm "
                            f"(max({meander_spacing_ratio:g}*W, "
                            f"{meander_spacing_ratio:g}*h_diel))，会缩短有效延时并引入自耦合反射。"
                        ),
                        details={
                            "subrule": "self_coupling_spacing",
                            "arc_meander": True,
                            "gap_mm": _r4(gap),
                            "min_required_gap_mm": _r4(min_self_gap),
                            "nominal_width_mm": _r4(w_nom),
                            "h_diel_mm": _r4(h_diel),
                        },
                    )
                )

        # (C) Uniform trunk width inside meander/tuning regions
        for idx in sorted(meander_seg_indices):
            seg = segs[idx]
            if _segment_in_pad_fanout(seg, net_pads, pad_exempt_mm):
                continue
            abs_dev = abs(seg.width_mm - w_nom)
            rel_dev = abs_dev / w_nom if w_nom > 0.0 else 0.0
            if rel_dev <= 0.10 and abs_dev <= 0.02:
                continue
            findings.append(
                DiffGeometryFinding(
                    rule_id=SI_MEANDER_GEOMETRY,
                    severity="warning",
                    blocking=False,
                    layer=layer,
                    net=net_name,
                    nets=(net_name,),
                    pair=pair_of.get(net_name),
                    at_mm=_seg_mid(seg),
                    start_mm=seg.start_mm,
                    end_mm=seg.end_mm,
                    measured=seg.width_mm,
                    limit=w_nom,
                    unit="mm",
                    message=(
                        f"绕线区线宽不统一：{net_name} ({layer}) 绕线段宽 {seg.width_mm:.3f} mm "
                        f"偏离干线标称宽度 {w_nom:.3f} mm ({rel_dev * 100:.1f}%)，"
                        "等长绕线必须严格锁定干线线宽。"
                    ),
                    details={
                        "subrule": "meander_width_uniformity",
                        "nominal_width_mm": _r4(w_nom),
                        "measured_width_mm": _r4(seg.width_mm),
                        "rel_deviation_pct": _r4(rel_dev * 100.0),
                    },
                )
            )

        # (D) Non-arc polyline meander detection (active when require_arc_meander=True)
        if require_arc_meander:
            partner_net = mate_of.get(net_name)
            partner_segs = (
                _dedup_stroke_facets(all_traces_by_net_layer.get((partner_net, layer), ()))
                if partner_net
                else []
            )
            partner_lines = [LineString([s.start_mm, s.end_mm]) for s in partner_segs]
            partner_tree = STRtree(partner_lines) if partner_lines else None

            raw_non_arc_hits: list[tuple[tuple[float, float], str, int]] = []
            for chain in polylines:
                raw_non_arc_hits.extend(
                    _detect_non_arc_meanders_on_chain(
                        chain,
                        w_nom=w_nom,
                        h_diel=h_diel,
                        net_pads=net_pads,
                        pad_exempt_mm=pad_exempt_mm,
                        partner_segs=partner_segs,
                        partner_lines=partner_lines,
                        partner_tree=partner_tree,
                    )
                )

            # Cluster overlapping pattern hits within 2.5 mm into clean findings
            clusters: list[tuple[tuple[float, float], set[str], int]] = []
            for at_pt, pat, cnt in raw_non_arc_hits:
                merged = False
                for c_i, (c_pt, c_pats, c_cnt) in enumerate(clusters):
                    if math.hypot(at_pt[0] - c_pt[0], at_pt[1] - c_pt[1]) <= 2.5:
                        c_pats.add(pat)
                        clusters[c_i] = (c_pt, c_pats, max(c_cnt, cnt))
                        merged = True
                        break
                if not merged:
                    clusters.append((at_pt, {pat}, cnt))

            pat_labels = {
                "antiparallel_foldback": "反平行折线自折叠臂",
                "single_sided_polyline_bump": "单边折线鼓包",
                "sawtooth_wave": "连续折线锯齿波",
            }
            for at_pt, pats, cnt in clusters:
                desc = " / ".join(pat_labels.get(p, p) for p in sorted(pats))
                findings.append(
                    DiffGeometryFinding(
                        rule_id=SI_MEANDER_GEOMETRY,
                        severity="error",
                        blocking=True,
                        layer=layer,
                        net=net_name,
                        nets=(net_name,),
                        pair=pair_of.get(net_name),
                        at_mm=at_pt,
                        measured=float(cnt),
                        limit=0.0,
                        unit="count",
                        message=(
                            f"非圆弧折线蛇形违规：{net_name} ({layer}) 存在{desc}"
                            f"（含 {cnt} 处非圆弧折角），必须改用切线圆弧蛇形绕线。"
                        ),
                        details={
                            "subrule": "non_arc_meander",
                            "patterns": sorted(pats),
                            "non_arc_corners": cnt,
                        },
                    )
                )

    return findings


# ---------------------------------------------------------------------------
# Rule 4: SI_XTAL_PROXIMITY (severity="error", blocking=True)
# ---------------------------------------------------------------------------
def _collect_xtal_sources(
    board: BoardGeometry,
) -> tuple[list[tuple[str, Polygon, set[str]]], set[str]]:
    """Return crystal footprints ``(refdes, body_poly, own_nets)`` and all crystal nets."""
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes:
            pads_by_ref[p.refdes].append(p)

    xtal_comps: list[tuple[str, Polygon, set[str]]] = []
    xtal_nets: set[str] = set()

    for comp in board.components:
        if not _is_xtal_component(comp):
            continue
        cpads = pads_by_ref.get(comp.refdes, [])
        own_nets = {
            p.net
            for p in cpads
            if p.net and not is_unassigned_net_name(p.net) and not is_ground_like_net(p.net)
        }
        xtal_nets.update(own_nets)
        body = _component_body_polygon(comp, cpads)
        xtal_comps.append((comp.refdes, body, own_nets))

    for t in board.traces:
        if _is_xtal_net(t.net):
            xtal_nets.add(t.net)
    for p in board.pads:
        if _is_xtal_net(p.net):
            xtal_nets.add(p.net)

    return xtal_comps, xtal_nets


def _check_xtal_proximity(
    board: BoardGeometry,
    fast_nets: set[str],
    *,
    xtal_clearance_mm: float,
    net_filter: set[str] | None,
) -> tuple[list[DiffGeometryFinding], tuple[str, ...], tuple[str, ...]]:
    xtal_comps, xtal_nets = _collect_xtal_sources(board)
    xtal_ref_names = tuple(sorted(ref for ref, _, _ in xtal_comps))
    xtal_net_names = tuple(sorted(xtal_nets))
    if not xtal_comps and not xtal_nets:
        return [], xtal_ref_names, xtal_net_names

    # Build source geometries:
    # (source label, component, net, physical terminal, XY projection)
    sources: list[tuple[str, str | None, str | None, str | None, Any]] = []
    for ref, body, _ in xtal_comps:
        sources.append((ref, ref, None, None, body))

    for t in board.traces:
        if t.net in xtal_nets and _seg_len(t) > 1e-6:
            line = LineString([t.start_mm, t.end_mm]).buffer(
                0.5 * max(t.width_mm, 0.05), cap_style="round"
            )
            sources.append((t.net, None, t.net, None, line))
    for p in board.pads:
        if p.net in xtal_nets and not p.is_placeholder:
            geom = pad_copper_polygon(p)
            if geom is not None:
                terminal = f"{p.refdes}.{p.pin}" if p.refdes and p.pin else None
                sources.append((p.net, p.refdes or None, p.net, terminal, geom))

    if not sources:
        return [], xtal_ref_names, xtal_net_names

    # Build victim geometries: traces and pads of sensitive / high-speed / analog nets
    # Deduplicate worst violation per (source_label, victim_net)
    best: dict[tuple[str, str], DiffGeometryFinding] = {}

    def _record_victim(
        src_label: str,
        src_ref: str | None,
        src_net: str | None,
        src_geom: Any,
        victim_net: str,
        victim_layer: str | None,
        victim_geom: Any,
        victim_kind: str,
        victim_ref: str | None = None,
        src_pin: str | None = None,
    ) -> None:
        dist = float(src_geom.distance(victim_geom))
        if dist >= xtal_clearance_mm - 1e-6:
            return
        key = (src_label, victim_net)
        prev = best.get(key)
        if prev is not None and prev.measured is not None and prev.measured <= dist:
            return
        nearest = shapely.shortest_line(src_geom, victim_geom)
        coords = list(nearest.coords) if not nearest.is_empty else []
        at_pt = (
            (float(coords[-1][0]), float(coords[-1][1]))
            if coords
            else (float(victim_geom.centroid.x), float(victim_geom.centroid.y))
        )
        ref_out = src_ref or victim_ref
        src_desc = (
            f"网络 {src_net} 的焊盘 {src_pin}"
            if src_pin
            else f"网络 {src_net}" if src_net else f"器件 {src_ref}"
        )
        best[key] = DiffGeometryFinding(
            rule_id=SI_XTAL_PROXIMITY,
            severity="error",
            blocking=True,
            layer=victim_layer,
            net=victim_net,
            nets=tuple(n for n in (victim_net, src_net) if n),
            refdes=ref_out,
            at_mm=at_pt,
            measured=dist,
            limit=xtal_clearance_mm,
            unit="mm",
            message=(
                f"晶振隔离违规：{victim_net} ({victim_kind}) 距晶振{src_desc} "
                f"仅 {dist:.3f} mm < 禁布区要求 {xtal_clearance_mm:.2f} mm，"
                "存在时钟辐射耦合与振荡停振风险。"
            ),
            details={
                "source_kind": "xtal_pad" if src_pin else "xtal_net" if src_net else "component",
                "source_pin": src_pin,
                "source_refdes": src_ref,
                "source_net": src_net,
                "victim_net": victim_net,
                "victim_kind": victim_kind,
                "victim_refdes": victim_ref,
                "clearance_mm": _r4(dist),
                "required_clearance_mm": _r4(xtal_clearance_mm),
            },
        )

    # Index sources with STRtree for fast spatial query
    src_geoms = [s[4] for s in sources]
    src_tree = STRtree(src_geoms)

    xtal_ref_set = set(xtal_ref_names)
    for t in board.traces:
        if not t.net or t.net in xtal_nets or _seg_len(t) <= 1e-6:
            continue
        if net_filter is not None and t.net not in net_filter:
            continue
        if not _is_sensitive_or_hs_net(t.net, board, fast_nets):
            continue
        v_geom = LineString([t.start_mm, t.end_mm]).buffer(
            0.5 * max(t.width_mm, 0.05), cap_style="round"
        )
        for s_idx in src_tree.query(v_geom, predicate="dwithin", distance=xtal_clearance_mm):
            src_label, src_ref, src_net, src_pin, src_geom = sources[int(s_idx)]
            _record_victim(
                src_label, src_ref, src_net, src_geom, t.net, t.layer, v_geom, "走线",
                src_pin=src_pin,
            )

    for p in board.pads:
        if not p.net or p.net in xtal_nets or p.is_placeholder:
            continue
        if p.refdes in xtal_ref_set:
            continue
        if net_filter is not None and p.net not in net_filter:
            continue
        if not _is_sensitive_or_hs_net(p.net, board, fast_nets):
            continue
        v_geom = pad_copper_polygon(p)
        if v_geom is None:
            continue
        for s_idx in src_tree.query(v_geom, predicate="dwithin", distance=xtal_clearance_mm):
            src_label, src_ref, src_net, src_pin, src_geom = sources[int(s_idx)]
            # A package fixes the pin pitch. Nearby routed copper is checked separately.
            if src_ref and src_ref == p.refdes and src_net is not None:
                continue
            _record_victim(
                src_label,
                src_ref,
                src_net,
                src_geom,
                p.net,
                p.layer,
                v_geom,
                "引脚",
                victim_ref=p.refdes or None,
                src_pin=src_pin,
            )

    findings = sorted(
        best.values(),
        key=lambda f: (
            f.measured if f.measured is not None else 999.0,
            f.net or "",
            f.refdes or "",
        ),
    )
    return findings, xtal_ref_names, xtal_net_names


# ---------------------------------------------------------------------------
# Rule 5: SI_HS_PATH_XTALK (severity="error", blocking=True)
# ---------------------------------------------------------------------------
def _check_hs_path_xtalk(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    *,
    hs_spacing_ratio: float,
    min_hs_overlap_mm: float,
    xtalk_threshold_pct: float,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    fast_nets = _fast_and_paired_nets(board, pairs)
    mates = {a: b for _, p, q in pairs for a, b in ((p, q), (q, p))}
    pair_of = {n: pair for pair, p, q in pairs for n in (p, q)}

    hs_traces = [
        t
        for t in board.traces
        if t.net and _seg_len(t) > 1e-6 and _is_hs_data_net(t.net, board, fast_nets)
    ]
    hs_nets = {t.net for t in hs_traces}
    if not hs_nets:
        return []

    # Estimate nominal pair gap S_diff per differential pair for max(3*W, 3*S_diff)
    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in hs_traces:
        traces_by_net_layer[(t.net, t.layer)].append(t)

    pair_s_diff: dict[tuple[str, str], float] = {}
    for pair_name, pos_net, neg_net in pairs:
        layers = {layer for (n, layer) in traces_by_net_layer if n in (pos_net, neg_net)}
        for layer in layers:
            pos_segs = traces_by_net_layer.get((pos_net, layer), [])
            neg_segs = traces_by_net_layer.get((neg_net, layer), [])
            if pos_segs and neg_segs:
                w_nom = _weighted_median(
                    [(s.width_mm, _seg_len(s)) for s in (*pos_segs, *neg_segs)]
                )
                s_nom = _pair_nominal_gap_mm(pos_segs, neg_segs, w_nom, [], 0.0)
                pair_s_diff[(pair_name, layer)] = s_nom

    def _required_gap(net_a: str, net_b: str, layer: str, w_a: float, w_b: float) -> float:
        w_ref = max(w_a, w_b)
        s_a = pair_s_diff.get((pair_of.get(net_a, ""), layer), 0.0)
        s_b = pair_s_diff.get((pair_of.get(net_b, ""), layer), 0.0)
        return max(hs_spacing_ratio * w_ref, hs_spacing_ratio * max(s_a, s_b))

    best: dict[tuple[str, str, str], DiffGeometryFinding] = {}

    def _pair_key(net_a: str, net_b: str, layer: str) -> tuple[str, str, str]:
        a, b = sorted((net_a, net_b))
        return (a, b, layer)

    # (A) Fast formula-based si_crosstalk scan integrated with interface_profiles
    xtalk_nets = sorted(hs_nets)
    query_nets = sorted(hs_nets & net_filter) if net_filter is not None else xtalk_nets
    if query_nets:
        xtalk = scan_crosstalk(
            board,
            query_nets,
            threshold_pct=xtalk_threshold_pct,
            refine=False,
            top_n=200,
            extra_mates=mates,
            min_overlap_mm=0.0,
        )
        for seg in xtalk.get("segments", []):
            vic = seg["victim"]
            agg = seg["aggressor"]
            if vic not in hs_nets or agg not in hs_nets:
                continue
            if mates.get(vic) == agg:
                continue
            if not seg.get("warning"):
                continue
            layer = seg["layer"]
            gap = float(seg["gap_mm"])
            ov = float(seg["length_mm"])
            next_pct = float(seg["next_pct"])
            fext_pct = float(seg["fext_pct"])
            worst_pct = max(next_pct, fext_pct)
            start_pt = tuple(seg["start_mm"])
            end_pt = tuple(seg["end_mm"])
            mid_pt = (0.5 * (start_pt[0] + end_pt[0]), 0.5 * (start_pt[1] + end_pt[1]))
            key = _pair_key(vic, agg, layer)
            prev = best.get(key)
            if prev is not None and prev.details.get("worst_xtalk_pct", 0.0) >= worst_pct:
                continue
            best[key] = DiffGeometryFinding(
                rule_id=SI_HS_PATH_XTALK,
                severity="error",
                blocking=True,
                layer=layer,
                net=vic,
                nets=(vic, agg),
                pair=pair_of.get(vic),
                at_mm=mid_pt,
                start_mm=start_pt,
                end_mm=end_pt,
                measured=worst_pct,
                limit=xtalk_threshold_pct,
                unit="%",
                message=(
                    f"高速路径串扰超标：{vic} 与 {agg} 在 {layer} 层间距 {gap:.3f} mm、"
                    f"并行 {ov:.2f} mm，耦合串扰 NEXT={next_pct:.2f}% / FEXT={fext_pct:.2f}% "
                    f"(≥ 阈值 {xtalk_threshold_pct:.1f}%)。"
                ),
                details={
                    "trigger": "si_crosstalk",
                    "victim": vic,
                    "aggressor": agg,
                    "gap_mm": _r4(gap),
                    "overlap_mm": _r4(ov),
                    "next_pct": _r4(next_pct),
                    "fext_pct": _r4(fext_pct),
                    "worst_xtalk_pct": _r4(worst_pct),
                    "profile": seg.get("profile"),
                    "coupling": seg.get("coupling"),
                },
            )

    # (B) Geometric 3W / 3*S_diff parallel separation check (> min_hs_overlap_mm)
    by_layer: dict[str, list[TraceSegment]] = defaultdict(list)
    for t in hs_traces:
        by_layer[t.layer].append(t)

    for layer, segs in sorted(by_layer.items()):
        if len(segs) < 2:
            continue
        lines = [LineString([s.start_mm, s.end_mm]) for s in segs]
        tree = STRtree(lines)
        max_w = max(s.width_mm for s in segs)
        max_s = max((v for (_, lyr), v in pair_s_diff.items() if lyr == layer), default=0.0)
        max_search = max(hs_spacing_ratio * max_w, hs_spacing_ratio * max_s) + max_w + 0.05

        for i, seg_a in enumerate(segs):
            if net_filter is not None and seg_a.net not in net_filter:
                continue
            len_a = _seg_len(seg_a)
            ua_x = (seg_a.end_mm[0] - seg_a.start_mm[0]) / len_a
            ua_y = (seg_a.end_mm[1] - seg_a.start_mm[1]) / len_a
            for j in tree.query(lines[i], predicate="dwithin", distance=max_search):
                j = int(j)
                if j <= i:
                    continue
                seg_b = segs[j]
                if seg_b.net == seg_a.net or mates.get(seg_a.net) == seg_b.net:
                    continue
                len_b = _seg_len(seg_b)
                ub_x = (seg_b.end_mm[0] - seg_b.start_mm[0]) / len_b
                ub_y = (seg_b.end_mm[1] - seg_b.start_mm[1]) / len_b
                if abs(ua_x * ub_x + ua_y * ub_y) < 0.96:
                    continue
                proj0 = (seg_b.start_mm[0] - seg_a.start_mm[0]) * ua_x + (
                    seg_b.start_mm[1] - seg_a.start_mm[1]
                ) * ua_y
                proj1 = (seg_b.end_mm[0] - seg_a.start_mm[0]) * ua_x + (
                    seg_b.end_mm[1] - seg_a.start_mm[1]
                ) * ua_y
                ov_lo = max(0.0, min(proj0, proj1))
                ov_hi = min(len_a, max(proj0, proj1))
                overlap = ov_hi - ov_lo
                if overlap <= min_hs_overlap_mm:
                    continue
                req_gap = _required_gap(seg_a.net, seg_b.net, layer, seg_a.width_mm, seg_b.width_mm)
                gap = max(
                    0.0,
                    float(lines[i].distance(lines[j])) - 0.5 * (seg_a.width_mm + seg_b.width_mm),
                )
                if gap + 1e-4 >= req_gap:
                    continue
                key = _pair_key(seg_a.net, seg_b.net, layer)
                if key in best:
                    continue
                start_pt = (seg_a.start_mm[0] + ov_lo * ua_x, seg_a.start_mm[1] + ov_lo * ua_y)
                end_pt = (seg_a.start_mm[0] + ov_hi * ua_x, seg_a.start_mm[1] + ov_hi * ua_y)
                mid_pt = (0.5 * (start_pt[0] + end_pt[0]), 0.5 * (start_pt[1] + end_pt[1]))
                cls_a = board.net_class(seg_a.net)
                prof_a = match_interface_profile(
                    seg_a.net, getattr(cls_a, "name", "") if cls_a else ""
                )
                best[key] = DiffGeometryFinding(
                    rule_id=SI_HS_PATH_XTALK,
                    severity="error",
                    blocking=True,
                    layer=layer,
                    net=seg_a.net,
                    nets=(seg_a.net, seg_b.net),
                    pair=pair_of.get(seg_a.net),
                    at_mm=mid_pt,
                    start_mm=start_pt,
                    end_mm=end_pt,
                    measured=gap,
                    limit=req_gap,
                    unit="mm",
                    message=(
                        f"高速数据路径间距不足：{seg_a.net} 与 {seg_b.net} 在 {layer} 层并行 "
                        f"{overlap:.2f} mm，净距 {gap:.3f} mm < 要求 {req_gap:.3f} mm "
                        f"(max({hs_spacing_ratio:g}*W, {hs_spacing_ratio:g}*S_diff))。"
                    ),
                    details={
                        "trigger": "spacing_3w_3s",
                        "gap_mm": _r4(gap),
                        "min_required_gap_mm": _r4(req_gap),
                        "overlap_mm": _r4(overlap),
                        "profile": prof_a.name if prof_a else None,
                    },
                )

    # (C) Pin fanout proximity check: HS trace passing too close to a foreign HS pad/pin
    hs_pads = [
        p
        for p in board.pads
        if p.net and not p.is_placeholder and _is_hs_data_net(p.net, board, fast_nets)
    ]
    if hs_pads:
        pads_by_layer: dict[str, list[Pad]] = defaultdict(list)
        for p in hs_pads:
            pads_by_layer[p.layer].append(p)
        for layer, segs in sorted(by_layer.items()):
            lpads = pads_by_layer.get(layer, [])
            if not lpads:
                continue
            pad_geoms = [ctx.pad_geom(p) if ctx is not None else _pad_geom(p) for p in lpads]
            pad_tree = STRtree(pad_geoms)
            for seg in segs:
                if net_filter is not None and seg.net not in net_filter:
                    continue
                seg_line = LineString([seg.start_mm, seg.end_mm])
                req_base = _required_gap(seg.net, seg.net, layer, seg.width_mm, seg.width_mm)
                # Pin fanout threshold: tighter than long parallel run, flag if < 0.5 * req_base
                fanout_limit = max(0.25, 0.5 * req_base)
                for p_idx in pad_tree.query(
                    seg_line, predicate="dwithin", distance=fanout_limit + 0.5 * seg.width_mm
                ):
                    pad = lpads[int(p_idx)]
                    if pad.net == seg.net or mates.get(seg.net) == pad.net:
                        continue
                    gap = max(
                        0.0, float(seg_line.distance(pad_geoms[int(p_idx)])) - 0.5 * seg.width_mm
                    )
                    if gap + 1e-4 >= fanout_limit:
                        continue
                    key = _pair_key(seg.net, pad.net, layer)
                    if key in best:
                        continue
                    best[key] = DiffGeometryFinding(
                        rule_id=SI_HS_PATH_XTALK,
                        severity="error",
                        blocking=True,
                        layer=layer,
                        net=seg.net,
                        nets=(seg.net, pad.net),
                        pair=pair_of.get(seg.net),
                        refdes=pad.refdes or None,
                        at_mm=(pad.x_mm, pad.y_mm),
                        measured=gap,
                        limit=fanout_limit,
                        unit="mm",
                        message=(
                            f"高速走线逼近异网络高速引脚：{seg.net} 在 {layer} 层距 "
                            f"{pad.refdes}.{pad.pin} ({pad.net}) 净距仅 {gap:.3f} mm "
                            f"< 扇出隔离要求 {fanout_limit:.3f} mm。"
                        ),
                        details={
                            "trigger": "pin_fanout_proximity",
                            "pad_refdes": pad.refdes,
                            "pad_pin": pad.pin,
                            "pad_net": pad.net,
                            "gap_mm": _r4(gap),
                            "min_required_gap_mm": _r4(fanout_limit),
                        },
                    )

    return sorted(
        best.values(),
        key=lambda f: (f.layer or "", f.net or "", f.measured if f.measured is not None else 0.0),
    )


# ---------------------------------------------------------------------------
# Public API: keepout extractor & rule evaluator
# ---------------------------------------------------------------------------
def extract_si_keepout_zones(
    board: BoardGeometry,
    *,
    exclude_nets: Sequence[str] = (),
    xtal_clearance_mm: float = 1.5,
    hs_spacing_ratio: float = 3.0,
) -> list[SIKeepoutZone]:
    """Extract hard SI keepout zones for meander/routing obstacle avoidance.

    Includes:
    - Crystal/oscillator component bodies and XTAL/OSC/HSE/LSE nets buffered by
      ``xtal_clearance_mm`` (default 1.5 mm).
    - Foreign high-speed data / differential-pair traces and pads buffered by
      ``max(hs_spacing_ratio * W, hs_spacing_ratio * S_diff)``, excluding
      ``exclude_nets``.
    """
    excluded = set(exclude_nets)
    pairs = _detect_all_diff_pairs(board)
    fast_nets = _fast_and_paired_nets(board, pairs)
    zones: list[SIKeepoutZone] = []

    # 1. Crystal / oscillator keepouts
    xtal_comps, xtal_nets = _collect_xtal_sources(board)
    for ref, body, _ in xtal_comps:
        buffered = body.buffer(xtal_clearance_mm, quad_segs=4)
        minx, miny, maxx, maxy = buffered.bounds
        cx, cy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
        rad = 0.5 * math.hypot(maxx - minx, maxy - miny)
        zones.append(
            SIKeepoutZone(
                kind="xtal_keepout",
                layer=None,
                polygon_mm=_poly_exterior_ring(buffered),
                center_mm=(cx, cy),
                radius_mm=rad,
                clearance_mm=xtal_clearance_mm,
                source_ref=ref,
                source_net=None,
                reason=f"晶振器件 {ref} {xtal_clearance_mm:g} mm 禁布区",
            )
        )

    for t in board.traces:
        if t.net in xtal_nets and t.net not in excluded and _seg_len(t) > 1e-6:
            buffered = LineString([t.start_mm, t.end_mm]).buffer(
                0.5 * max(t.width_mm, 0.05) + xtal_clearance_mm,
                quad_segs=4,
                cap_style="round",
            )
            minx, miny, maxx, maxy = buffered.bounds
            cx, cy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
            rad = 0.5 * math.hypot(maxx - minx, maxy - miny)
            zones.append(
                SIKeepoutZone(
                    kind="xtal_keepout",
                    layer=t.layer,
                    polygon_mm=_poly_exterior_ring(buffered),
                    center_mm=(cx, cy),
                    radius_mm=rad,
                    clearance_mm=xtal_clearance_mm,
                    source_ref=None,
                    source_net=t.net,
                    reason=f"晶振网络 {t.net} {xtal_clearance_mm:g} mm 禁布区",
                )
            )

    # 2. Foreign high-speed path keepouts (3W / 3*S_diff)
    pair_of = {n: pair for pair, p, q in pairs for n in (p, q)}
    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if t.net and _seg_len(t) > 1e-6 and _is_hs_data_net(t.net, board, fast_nets):
            traces_by_net_layer[(t.net, t.layer)].append(t)

    pair_s_diff: dict[tuple[str, str], float] = {}
    for pair_name, pos_net, neg_net in pairs:
        layers = {layer for (n, layer) in traces_by_net_layer if n in (pos_net, neg_net)}
        for layer in layers:
            pos_segs = traces_by_net_layer.get((pos_net, layer), [])
            neg_segs = traces_by_net_layer.get((neg_net, layer), [])
            if pos_segs and neg_segs:
                w_nom = _weighted_median(
                    [(s.width_mm, _seg_len(s)) for s in (*pos_segs, *neg_segs)]
                )
                pair_s_diff[(pair_name, layer)] = _pair_nominal_gap_mm(
                    pos_segs, neg_segs, w_nom, [], 0.0
                )

    for (net_name, layer), segs in sorted(traces_by_net_layer.items()):
        if net_name in excluded or net_name in xtal_nets:
            continue
        s_diff = pair_s_diff.get((pair_of.get(net_name, ""), layer), 0.0)
        for seg in segs:
            clearance = max(hs_spacing_ratio * seg.width_mm, hs_spacing_ratio * s_diff)
            buffered = LineString([seg.start_mm, seg.end_mm]).buffer(
                0.5 * seg.width_mm + clearance,
                quad_segs=4,
                cap_style="round",
            )
            minx, miny, maxx, maxy = buffered.bounds
            cx, cy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
            rad = 0.5 * math.hypot(maxx - minx, maxy - miny)
            zones.append(
                SIKeepoutZone(
                    kind="hs_path_keepout",
                    layer=layer,
                    polygon_mm=_poly_exterior_ring(buffered),
                    center_mm=(cx, cy),
                    radius_mm=rad,
                    clearance_mm=clearance,
                    source_ref=None,
                    source_net=net_name,
                    reason=f"高速路径 {net_name} {clearance:.2f} mm 串扰隔离区",
                )
            )

    return zones


# ---------------------------------------------------------------------------
# Rule 2b: SI_DIFF_ASYMMETRIC_FANOUT
# ---------------------------------------------------------------------------
def _fanout_contacts(positive: list[Pad], negative: list[Pad]) -> list[tuple[Pad, Pad]]:
    """Repeated contacts need an unambiguous bank on *both* polarities."""
    if len(positive) == len(negative) == 1:
        return [(positive[0], negative[0])]

    def banks(pads):
        result = {}
        for pad in pads:
            match = re.fullmatch(r"([A-Za-z]+)[_-]?(\d+)", pad.pin.strip())
            if not match or match[1].upper() in result:
                return {}
            result[match[1].upper()] = (pad, int(match[2]))
        return result

    pos, neg = banks(positive), banks(negative)
    if not pos or pos.keys() != neg.keys():
        return []
    pairs = []
    for bank in sorted(pos):
        p, i = pos[bank]
        n, j = neg[bank]
        if (
            abs(i - j) != 1
            or not _layers_match(p.layer, n.layer, wildcard_all=True)
            or not 0.20 <= math.hypot(p.x_mm - n.x_mm, p.y_mm - n.y_mm) <= 4.5
        ):
            return []
        pairs.append((p, n))
    return pairs


def _repeated_pad_exit(pad, chains, contacts, ctx: _DiffGeometryContext | None = None):
    """A pad may lie inside a chain. Follow the side towards the remote component."""
    center = Point(pad.x_mm, pad.y_mm)
    land = ctx.pad_geom(pad) if ctx is not None else _pad_geom(pad)
    if pad.copper_polygons:
        land = shapely.union_all(
            [
                ctx.copper_poly_geom(p) if ctx is not None else _copper_poly_geom(p)
                for p in pad.copper_polygons
            ]
        )
    exits = []
    for chain in chains:
        for path in (chain, [(seg, b, a) for seg, a, b in reversed(chain)]):
            for i, (seg, a, b) in enumerate(path):
                axis = LineString([a, b])
                if math.dist(b, center.coords[0]) < 1e-6:
                    continue
                if axis.distance(center) <= 1e-6:
                    start = (pad.x_mm, pad.y_mm)
                elif i == 0 and land.covers(Point(a)):
                    # Keep the actual offset: snapping every start to the pad
                    # center would hide severe off-center exits.
                    start = a
                else:
                    continue
                # Never continue through the local pad bridge if the other end
                # of this path terminates at another pin of the same component.
                end = path[-1][2]
                if any(
                    other is not pad and math.dist(end, (other.x_mm, other.y_mm)) < 1e-6
                    for other in contacts
                ):
                    continue
                exits.append([(seg, start, b), *path[i + 1 :]])
                break
    return exits[0] if len(exits) == 1 else None


def _check_diff_asymmetric_fanout(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    *,
    pad_exempt_mm: float,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Check symmetric differential pad center exit & two-sided gathering into coupling."""
    findings: list[DiffGeometryFinding] = []
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and p.net and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)

    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if t.net and _seg_len(t) > 1e-6:
            traces_by_net_layer[(t.net, t.layer)].append(t)

    def _find_pad_exit_chain(
        pad: Pad,
        polylines: Sequence[
            Sequence[tuple[TraceSegment, tuple[float, float], tuple[float, float]]]
        ],
    ) -> list[tuple[TraceSegment, tuple[float, float], tuple[float, float]]] | None:
        rad = _pad_radius(pad) + 0.12
        best_chain: list[tuple[TraceSegment, tuple[float, float], tuple[float, float]]] | None = (
            None
        )
        best_dist = 999.0
        for ch in polylines:
            if not ch:
                continue
            _, s0, _ = ch[0]
            _, _, e_last = ch[-1]
            d0 = math.hypot(s0[0] - pad.x_mm, s0[1] - pad.y_mm)
            d1 = math.hypot(e_last[0] - pad.x_mm, e_last[1] - pad.y_mm)
            if d0 <= rad and d0 < best_dist:
                best_dist = d0
                best_chain = list(ch)
            if d1 <= rad and d1 < best_dist:
                best_dist = d1
                best_chain = [(seg, p1, p0) for seg, p0, p1 in reversed(ch)]
        return best_chain

    for pair_name, pos_net, neg_net in pairs:
        if net_filter is not None and pos_net not in net_filter and neg_net not in net_filter:
            continue
        for refdes, cpads in sorted(pads_by_ref.items()):
            p_pads = [p for p in cpads if p.net == pos_net]
            n_pads = [p for p in cpads if p.net == neg_net]
            if not p_pads or not n_pads:
                continue
            repeated = len(p_pads) > 1 or len(n_pads) > 1
            contacts = _fanout_contacts(p_pads, n_pads)
            if not contacts:
                findings.append(
                    DiffGeometryFinding(
                        rule_id=SI_DIFF_ASYMMETRIC_FANOUT,
                        severity="warning",
                        blocking=False,
                        net=pos_net,
                        nets=(pos_net, neg_net),
                        pair=pair_name,
                        refdes=refdes,
                        message=f"{refdes} 的 {pair_name} 重复触点无法唯一配对，请核对引脚分组。",
                        details={
                            "subrule": "ambiguous_pad_pairing",
                            "pins_pos": sorted(p.pin for p in p_pads),
                            "pins_neg": sorted(p.pin for p in n_pads),
                        },
                    )
                )
                continue
            for pad_p, pad_n in contacts:
                if not _layers_match(pad_p.layer, pad_n.layer, wildcard_all=True):
                    continue
                p_pitch = math.hypot(pad_p.x_mm - pad_n.x_mm, pad_p.y_mm - pad_n.y_mm)
                if p_pitch < 0.20 or p_pitch > 4.5:
                    continue

                # Resolve concrete routing layer shared by exiting traces
                common_layers = {
                    lyr
                    for (n, lyr) in traces_by_net_layer
                    if n == pos_net and _pad_on_layer(pad_p, lyr)
                } & {
                    lyr
                    for (n, lyr) in traces_by_net_layer
                    if n == neg_net and _pad_on_layer(pad_n, lyr)
                }
                for layer in sorted(common_layers) or ([pad_p.layer] if repeated else []):
                    pos_segs = traces_by_net_layer.get((pos_net, layer), [])
                    neg_segs = traces_by_net_layer.get((neg_net, layer), [])
                    pos_chains = _chain_segments_into_polylines(pos_segs)
                    neg_chains = _chain_segments_into_polylines(neg_segs)
                    if repeated:
                        ch_p = _repeated_pad_exit(pad_p, pos_chains, p_pads, ctx=ctx)
                        ch_n = _repeated_pad_exit(pad_n, neg_chains, n_pads, ctx=ctx)
                        if not ch_p or not ch_n:
                            findings.append(
                                DiffGeometryFinding(
                                    rule_id=SI_DIFF_ASYMMETRIC_FANOUT,
                                    severity="warning",
                                    blocking=False,
                                    layer=layer,
                                    net=pos_net,
                                    nets=(pos_net, neg_net),
                                    pair=pair_name,
                                    refdes=refdes,
                                    at_mm=(pad_p.x_mm, pad_p.y_mm),
                                    message=(
                                        f"{refdes} 的 {pad_p.pin}/{pad_n.pin} 无法确定唯一出线，"
                                        "请核对焊盘连接及通向主干的方向。"
                                    ),
                                    details={
                                        "subrule": "ambiguous_pad_exit",
                                        "pin_pos": pad_p.pin,
                                        "pin_neg": pad_n.pin,
                                    },
                                )
                            )
                            continue
                    else:
                        ch_p = _find_pad_exit_chain(pad_p, pos_chains)
                        ch_n = _find_pad_exit_chain(pad_n, neg_chains)
                    if not ch_p or not ch_n:
                        continue

                    def _sample_chain_at_arclen(
                        ch: Sequence[tuple[TraceSegment, tuple[float, float], tuple[float, float]]],
                        dist_mm: float,
                    ) -> tuple[float, float]:
                        rem = dist_mm
                        for _, a, b in ch:
                            sl = math.hypot(b[0] - a[0], b[1] - a[1])
                            if sl >= rem - 1e-6 and sl > 1e-6:
                                t = max(0.0, min(1.0, rem / sl))
                                return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
                            rem -= sl
                        return ch[-1][2]

                    def _initial_chain_polyline(
                        ch: Sequence[tuple[TraceSegment, tuple[float, float], tuple[float, float]]],
                        dist_mm: float,
                    ) -> LineString:
                        pts: list[tuple[float, float]] = [ch[0][1]]
                        rem = dist_mm
                        for _, a, b in ch:
                            sl = math.hypot(b[0] - a[0], b[1] - a[1])
                            if sl <= 1e-6:
                                continue
                            if sl >= rem - 1e-6:
                                t = max(0.0, min(1.0, rem / sl))
                                pts.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
                                break
                            pts.append(b)
                            rem -= sl
                        return (
                            LineString(pts) if len(pts) >= 2 else LineString([ch[0][1], ch[0][2]])
                        )

                    def _leading_straight_stub_len(
                        ch: Sequence[tuple[TraceSegment, tuple[float, float], tuple[float, float]]],
                    ) -> float:
                        seg0, a0, b0 = ch[0]
                        if seg0.is_arc:
                            return 0.0
                        total = math.hypot(b0[0] - a0[0], b0[1] - a0[1])
                        prev_a, prev_b = a0, b0
                        for seg, a, b in ch[1:]:
                            if seg.is_arc or _angle_deflection_deg(prev_a, prev_b, b) > 2.5:
                                break
                            total += math.hypot(b[0] - a[0], b[1] - a[1])
                            prev_a, prev_b = a, b
                        return total

                    seg_p0, p0_s, p0_e = ch_p[0]
                    seg_n0, n0_s, n0_e = ch_n[0]
                    chain_len_p = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for _, a, b in ch_p)
                    chain_len_n = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for _, a, b in ch_n)
                    if chain_len_p <= 0.08 or chain_len_n <= 0.08:
                        continue

                    dir_d_p = min(0.4, chain_len_p)
                    dir_d_n = min(0.4, chain_len_n)
                    p_dir_end = _sample_chain_at_arclen(ch_p, dir_d_p)
                    n_dir_end = _sample_chain_at_arclen(ch_n, dir_d_n)
                    vp_x, vp_y = p_dir_end[0] - p0_s[0], p_dir_end[1] - p0_s[1]
                    vn_x, vn_y = n_dir_end[0] - n0_s[0], n_dir_end[1] - n0_s[1]
                    vp_norm = math.hypot(vp_x, vp_y)
                    vn_norm = math.hypot(vn_x, vn_y)
                    if vp_norm <= 1e-6 or vn_norm <= 1e-6:
                        continue

                    len_p0 = _leading_straight_stub_len(ch_p)
                    len_n0 = _leading_straight_stub_len(ch_n)

                    # 1) Off-center pad exit check
                    p_init_geom = (
                        LineString([p0_s, p0_e])
                        if (
                            not seg_p0.is_arc
                            and math.hypot(p0_e[0] - p0_s[0], p0_e[1] - p0_s[1]) > 0.08
                        )
                        else _initial_chain_polyline(ch_p, dir_d_p)
                    )
                    n_init_geom = (
                        LineString([n0_s, n0_e])
                        if (
                            not seg_n0.is_arc
                            and math.hypot(n0_e[0] - n0_s[0], n0_e[1] - n0_s[1]) > 0.08
                        )
                        else _initial_chain_polyline(ch_n, dir_d_n)
                    )
                    off_p = float(p_init_geom.distance(Point(pad_p.x_mm, pad_p.y_mm)))
                    off_n = float(n_init_geom.distance(Point(pad_n.x_mm, pad_n.y_mm)))
                    p_min_dim = max(0.15, min(float(pad_p.width_mm), float(pad_p.height_mm)))
                    n_min_dim = max(0.15, min(float(pad_n.width_mm), float(pad_n.height_mm)))
                    off_tol_p = max(0.08, 0.22 * p_min_dim)
                    off_tol_n = max(0.08, 0.22 * n_min_dim)
                    off_violation = off_p > off_tol_p or off_n > off_tol_n
                    severe_off = off_p > max(0.18, 0.38 * p_min_dim) or off_n > max(
                        0.18, 0.38 * n_min_dim
                    )

                    # 2) Exit axis & symmetric two-sided gathering check
                    e_lat_x = (pad_n.x_mm - pad_p.x_mm) / p_pitch
                    e_lat_y = (pad_n.y_mm - pad_p.y_mm) / p_pitch
                    up_x, up_y = vp_x / vp_norm, vp_y / vp_norm
                    un_x, un_y = vn_x / vn_norm, vn_y / vn_norm

                    # Candidate forward axis perpendicular to pad-to-pad vector
                    fwd_ax, fwd_ay = -e_lat_y, e_lat_x
                    if (up_x + un_x) * fwd_ax + (up_y + un_y) * fwd_ay < 0.0:
                        fwd_ax, fwd_ay = -fwd_ax, -fwd_ay

                    fwd_p = up_x * fwd_ax + up_y * fwd_ay
                    fwd_n = un_x * fwd_ax + un_y * fwd_ay
                    inward_p_dir = up_x * e_lat_x + up_y * e_lat_y
                    inward_n_dir = un_x * (-e_lat_x) + un_y * (-e_lat_y)
                    ang_p_deg = math.degrees(
                        math.atan2(abs(inward_p_dir), max(-1.0, min(1.0, fwd_p)))
                    )
                    ang_n_deg = math.degrees(
                        math.atan2(abs(inward_n_dir), max(-1.0, min(1.0, fwd_n)))
                    )
                    angle_asym_deg = abs(ang_p_deg - ang_n_deg)

                    # Estimate coupled pitch & lateral gathering share over fanout window
                    w_nom = _weighted_median(
                        [(s.width_mm, s.path_length_mm) for s in (*pos_segs, *neg_segs)]
                    )
                    s_nom = _pair_nominal_gap_mm(pos_segs, neg_segs, w_nom, [], 0.0)
                    p_diff = w_nom + s_nom
                    gather_needed = p_pitch - p_diff

                    probe_d = min(max(1.4, 1.3 * p_pitch), chain_len_p, chain_len_n)
                    pt_p = _sample_chain_at_arclen(ch_p, probe_d)
                    pt_n = _sample_chain_at_arclen(ch_n, probe_d)
                    shift_p = (pt_p[0] - pad_p.x_mm) * e_lat_x + (pt_p[1] - pad_p.y_mm) * e_lat_y
                    shift_n = (pt_n[0] - pad_n.x_mm) * (-e_lat_x) + (pt_n[1] - pad_n.y_mm) * (
                        -e_lat_y
                    )
                    actual_gather = shift_p + shift_n

                    one_sided_gather = False
                    stub_len_asym = False
                    min_share = 0.5
                    if gather_needed >= 0.30 and actual_gather >= 0.22:
                        min_share = min(shift_p, shift_n) / max(actual_gather, 1e-6)
                        if min_share < 0.18:
                            one_sided_gather = True
                        if (
                            ang_p_deg <= 8.0
                            and ang_n_deg <= 8.0
                            and len_p0 > 0.0
                            and len_n0 > 0.0
                            and len(ch_p) >= 2
                            and len(ch_n) >= 2
                            and abs(len_p0 - len_n0) > max(0.35, 0.45 * max(len_p0, len_n0))
                        ):
                            stub_len_asym = True

                    axis_mismatch = angle_asym_deg > 22.0 or fwd_p < 0.15 or fwd_n < 0.15
                    if not (off_violation or one_sided_gather or axis_mismatch or stub_len_asym):
                        continue

                    severe = bool(
                        severe_off
                        or fwd_p < 0.0
                        or fwd_n < 0.0
                        or (angle_asym_deg >= 38.0 and gather_needed >= 0.45)
                        or (one_sided_gather and angle_asym_deg >= 25.0 and gather_needed >= 0.50)
                        or (one_sided_gather and gather_needed >= 0.50 and min_share < 0.10)
                    )
                    reasons: list[str] = []
                    if off_violation:
                        reasons.append(f"偏离焊盘中心出线(最大偏移 {max(off_p, off_n):.3f} mm)")
                    if one_sided_gather:
                        reasons.append(
                            f"单边斜拉非对称汇合({pos_net} 内聚 {shift_p:.2f} mm "
                            f"vs {neg_net} 内聚 {shift_n:.2f} mm)"
                        )
                    elif axis_mismatch:
                        reasons.append(f"出焊盘方向角不对称({ang_p_deg:.1f}° vs {ang_n_deg:.1f}°)")
                    if stub_len_asym:
                        reasons.append(f"直出短桩不等长({len_p0:.2f} mm vs {len_n0:.2f} mm)")

                    mid_pad = (0.5 * (pad_p.x_mm + pad_n.x_mm), 0.5 * (pad_p.y_mm + pad_n.y_mm))
                    ideal_half_gather = max(0.0, 0.5 * gather_needed)
                    advice = (
                        "请核对重复触点之间的跨接、两路路径长度和汇合后的耦合。"
                        if repeated
                        else "应从焊盘中心同向等长直出"
                        + (
                            f"并按两侧各 {ideal_half_gather:.3f} mm 双侧对称 45°/圆弧聚合。"
                            if ideal_half_gather > 0.0
                            else "，复核与主干的连接。"
                        )
                    )
                    findings.append(
                        DiffGeometryFinding(
                            rule_id=SI_DIFF_ASYMMETRIC_FANOUT,
                            severity="error" if severe else "warning",
                            blocking=severe,
                            layer=layer,
                            net=pos_net,
                            nets=(pos_net, neg_net),
                            pair=pair_name,
                            refdes=refdes,
                            at_mm=mid_pad,
                            measured=max(off_p, off_n) if off_violation else abs(shift_p - shift_n),
                            limit=0.0,
                            unit="mm",
                            message=(
                                f"差分对 {pair_name} 在 {refdes} {pad_p.pin}/{pad_n.pin} "
                                f"({layer}) 焊盘出线不对称：{'；'.join(reasons)}。{advice}"
                            ),
                            details={
                                "refdes": refdes,
                                "pin_pos": pad_p.pin,
                                "pin_neg": pad_n.pin,
                                "pad_pitch_mm": _r4(p_pitch),
                                "coupled_pitch_mm": _r4(p_diff),
                                "ideal_each_side_gather_mm": _r4(ideal_half_gather),
                                "shift_pos_mm": _r4(shift_p),
                                "shift_neg_mm": _r4(shift_n),
                                "off_center_pos_mm": _r4(off_p),
                                "off_center_neg_mm": _r4(off_n),
                                "exit_angle_asym_deg": _r4(angle_asym_deg),
                                "stub_len_pos_mm": _r4(len_p0),
                                "stub_len_neg_mm": _r4(len_n0),
                                "off_center": off_violation,
                                "one_sided_gather": one_sided_gather,
                                "axis_mismatch": axis_mismatch,
                                "stub_len_asymmetry": stub_len_asym,
                            },
                        )
                    )
    return findings


# ---------------------------------------------------------------------------
# Rule 5: SI_XTAL_BODY_KEEPOUT (severity="error", blocking=True)
# ---------------------------------------------------------------------------
def _resolve_xtal_target_layers(
    board: BoardGeometry,
    comp: Component,
    cpads: Sequence[Pad],
) -> tuple[str, str]:
    """Return ``(mounted_layer, under_layer)`` for a crystal component."""
    mounted = (comp.layer or "").strip()
    if not mounted or _is_wildcard_layer(mounted):
        pad_layer = next(
            (
                p.layer
                for p in cpads
                if not p.is_placeholder and p.layer and not _is_wildcard_layer(p.layer)
            ),
            "",
        )
        mounted = pad_layer or (
            board.copper_layers()[0].name if board.copper_layers() else "TopLayer"
        )

    cu_layers = board.copper_layers()
    if len(cu_layers) >= 2:
        idx = next(
            (i for i, ly in enumerate(cu_layers) if _layers_match(ly.name, mounted)),
            None,
        )
        if idx is not None:
            mounted_name = cu_layers[idx].name
            if idx == 0:
                under_name = cu_layers[1].name
            elif idx == len(cu_layers) - 1:
                under_name = cu_layers[idx - 1].name
            else:
                under_name = cu_layers[idx + 1].name
            return mounted_name, under_name
        # Fallback if mounted didn't match stackup literally
        if _norm_layer_token(mounted) == "bottom":
            return mounted, cu_layers[-2].name
        return mounted, cu_layers[1].name

    if _norm_layer_token(mounted) == "bottom":
        under = "Top Layer" if " " in mounted else ("F.Cu" if ".Cu" in mounted else "TopLayer")
    else:
        under = (
            "Bottom Layer" if " " in mounted else ("B.Cu" if ".Cu" in mounted else "BottomLayer")
        )
    return mounted, under


def _keepout_prohibits_pour(ko: KeepoutRegion) -> bool:
    if not ko.prohibit_types:
        return True
    pour_tokens = {
        "pour",
        "pours",
        "copper",
        "copperpour",
        "copper_pour",
        "fill",
        "fills",
        "plane",
        "all",
        "*",
    }
    return any(p.strip().lower() in pour_tokens for p in ko.prohibit_types if p)


def _check_xtal_body_keepout(
    board: BoardGeometry,
    *,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Check crystal body projection for internal vias, copper intrusion, and missing keepouts."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)

    # Lazy spatial indexes built only if the board contains at least one crystal component
    via_index_built = False
    via_points: list[Point] = []
    via_tree: STRtree | None = None
    max_via_radius = 0.0

    polys_by_layer_tok: dict[str, list[CopperPolygon]] | None = None
    poly_index_by_layer: dict[str, tuple[list[CopperPolygon], list[Any], STRtree] | None] = {}

    traces_by_layer_tok: dict[str, list[TraceSegment]] | None = None
    trace_index_by_layer: dict[
        str, tuple[list[TraceSegment], list[LineString], STRtree, float] | None
    ] = {}

    def _get_poly_index(
        layer_name: str,
    ) -> tuple[list[CopperPolygon], list[Any], STRtree] | None:
        nonlocal polys_by_layer_tok
        if not layer_name:
            return None
        ltok = _norm_layer_token(layer_name)
        if ltok in poly_index_by_layer:
            return poly_index_by_layer[ltok]
        if polys_by_layer_tok is None:
            grouped: dict[str, list[CopperPolygon]] = defaultdict(list)
            for poly in board.polygons:
                if poly.layer:
                    grouped[_norm_layer_token(poly.layer)].append(poly)
            polys_by_layer_tok = grouped
        layer_polys = polys_by_layer_tok.get(ltok, [])
        valid_polys: list[CopperPolygon] = []
        valid_geoms: list[Any] = []
        for poly in layer_polys:
            pgeom = local_ctx.copper_poly_geom(poly)
            if pgeom is not None:
                valid_polys.append(poly)
                valid_geoms.append(pgeom)
        entry = (valid_polys, valid_geoms, STRtree(valid_geoms)) if valid_geoms else None
        poly_index_by_layer[ltok] = entry
        return entry

    def _get_trace_index(
        layer_name: str,
    ) -> tuple[list[TraceSegment], list[LineString], STRtree, float] | None:
        nonlocal traces_by_layer_tok
        if not layer_name:
            return None
        ltok = _norm_layer_token(layer_name)
        if ltok in trace_index_by_layer:
            return trace_index_by_layer[ltok]
        if traces_by_layer_tok is None:
            grouped_t: dict[str, list[TraceSegment]] = defaultdict(list)
            for tr in board.traces:
                if tr.layer and _seg_len(tr) > 1e-6:
                    grouped_t[_norm_layer_token(tr.layer)].append(tr)
            traces_by_layer_tok = grouped_t
        layer_traces = traces_by_layer_tok.get(ltok, [])
        if not layer_traces:
            trace_index_by_layer[ltok] = None
            return None
        layer_lines = [LineString([tr.start_mm, tr.end_mm]) for tr in layer_traces]
        max_hw = max(0.5 * max(float(tr.width_mm), 0.05) for tr in layer_traces)
        entry = (layer_traces, layer_lines, STRtree(layer_lines), max_hw)
        trace_index_by_layer[ltok] = entry
        return entry

    findings: list[DiffGeometryFinding] = []
    for comp in board.components:
        if not _is_xtal_component(comp):
            continue
        cpads = pads_by_ref.get(comp.refdes, [])
        own_pad_nets = {p.net for p in cpads if p.net and not is_unassigned_net_name(p.net)}
        mounted_layer, under_layer = _resolve_xtal_target_layers(board, comp, cpads)
        target_layers: list[str] = [mounted_layer]
        if not _layers_match(mounted_layer, under_layer):
            target_layers.append(under_layer)

        body_poly = _component_body_polygon(comp, cpads)
        minx, miny, maxx, maxy = body_poly.bounds
        bbox_mm = [_r4(minx), _r4(miny), _r4(maxx), _r4(maxy)]
        interior_core = body_poly.buffer(-0.02)
        if interior_core.is_empty:
            interior_core = body_poly

        # (a) Internal vias inside crystal body/pad hull projection
        if not via_index_built:
            via_index_built = True
            if board.vias:
                via_points = [Point(v.x_mm, v.y_mm) for v in board.vias]
                via_tree = STRtree(via_points)
                max_via_radius = max(0.5 * max(float(v.drill_mm), 0.1) for v in board.vias)

        internal_vias: list[tuple[float, float]] = []
        internal_via_nets: set[str] = set()
        if via_tree is not None:
            for v_idx_raw in sorted(
                via_tree.query(body_poly, predicate="dwithin", distance=max_via_radius + 1e-9)
            ):
                v_idx = int(v_idx_raw)
                v = board.vias[v_idx]
                v_pt = via_points[v_idx]
                if body_poly.covers(v_pt):
                    internal_vias.append((float(v.x_mm), float(v.y_mm)))
                    if v.net:
                        internal_via_nets.add(v.net)
                    continue
                v_rad = 0.5 * max(float(v.drill_mm), 0.1)
                if float(v_pt.distance(interior_core)) > v_rad + 1e-9:
                    continue
                if v_pt.buffer(v_rad).intersects(interior_core):
                    internal_vias.append((float(v.x_mm), float(v.y_mm)))
                    if v.net:
                        internal_via_nets.add(v.net)

        # (b) Copper pour/polygon or foreign trace intruding on mounted_layer OR under_layer
        intruding_layers: set[str] = set()
        intruding_nets: set[str] = set()
        for tl in target_layers:
            poly_entry = _get_poly_index(tl)
            if poly_entry is None:
                continue
            valid_polys, valid_geoms, poly_tree = poly_entry
            for p_idx_raw in poly_tree.query(body_poly, predicate="intersects"):
                p_idx = int(p_idx_raw)
                if valid_geoms[p_idx].intersection(body_poly).area > 1e-4:
                    poly = valid_polys[p_idx]
                    intruding_layers.add(poly.layer)
                    if poly.net:
                        intruding_nets.add(poly.net)

        trace_layer_checks: list[tuple[str, bool]] = [(mounted_layer, True)]
        if not _layers_match(mounted_layer, under_layer):
            trace_layer_checks.append((under_layer, False))
        for tl, on_mounted in trace_layer_checks:
            trace_entry = _get_trace_index(tl)
            if trace_entry is None:
                continue
            layer_traces, layer_lines, trace_tree, max_hw = trace_entry
            for t_idx_raw in trace_tree.query(
                interior_core, predicate="dwithin", distance=max_hw + 1e-9
            ):
                t_idx = int(t_idx_raw)
                t = layer_traces[t_idx]
                # On mounted layer, crystal's own pad nets connect to its pads;
                # foreign nets are forbidden. On underneath layer, NO trace of any
                # net is permitted directly under crystal body.
                if on_mounted and t.net in own_pad_nets:
                    continue
                half_w = 0.5 * max(float(t.width_mm), 0.05)
                t_line = layer_lines[t_idx]
                if float(t_line.distance(interior_core)) > half_w + 1e-9:
                    continue
                tgeom = t_line.buffer(half_w, cap_style="round")
                if tgeom.intersects(interior_core):
                    intruding_layers.add(t.layer)
                    if t.net:
                        intruding_nets.add(t.net)

        # (c) KeepoutRegion covering crystal body on mounted_layer & under_layer prohibiting pour
        missing_keepout_layers: list[str] = []
        body_area = max(float(body_poly.area), 1e-6)
        for tl in target_layers:
            matching_kos: list[Polygon] = []
            for ko in board.keepouts:
                if len(ko.exterior_mm) < 3:
                    continue
                if not _layers_match(ko.layer, tl, wildcard_all=True):
                    continue
                if not _keepout_prohibits_pour(ko):
                    continue
                kpoly = Polygon(ko.exterior_mm)
                if not kpoly.is_valid:
                    kpoly = kpoly.buffer(0)
                if not kpoly.is_empty:
                    matching_kos.append(kpoly)
            if not matching_kos:
                missing_keepout_layers.append(tl)
            else:
                ko_union = shapely.unary_union(matching_kos)
                covered = (
                    ko_union.buffer(0.05).covers(body_poly)
                    or float(ko_union.intersection(body_poly).area) >= 0.90 * body_area
                )
                if not covered:
                    missing_keepout_layers.append(tl)

        # When net_filter is supplied (e.g. meander self-check on a specific differential pair),
        # only report if one of the filtered nets is involved with this crystal.
        if net_filter is not None:
            involved_nets = own_pad_nets | internal_via_nets | intruding_nets
            if not (involved_nets & net_filter):
                continue

        reasons: list[str] = []
        reason_labels_zh: list[str] = []
        if internal_vias:
            reasons.append("internal_via")
            reason_labels_zh.append(f"本体内存在 {len(internal_vias)} 个过孔")
        if intruding_layers:
            reasons.append("copper_under_crystal")
            reason_labels_zh.append(
                f"本体/正下方存在铺铜或走线侵入({', '.join(sorted(intruding_layers))})"
            )
        if missing_keepout_layers:
            reasons.append("missing_keepout_region")
            reason_labels_zh.append(f"缺少双面禁止铺铜区({', '.join(missing_keepout_layers)})")

        if not reasons:
            continue

        findings.append(
            DiffGeometryFinding(
                rule_id=SI_XTAL_BODY_KEEPOUT,
                severity="error",
                blocking=True,
                layer=mounted_layer,
                refdes=comp.refdes,
                nets=tuple(sorted(own_pad_nets)),
                at_mm=(float(comp.x_mm), float(comp.y_mm)),
                measured=float(
                    len(internal_vias) + len(intruding_layers) + len(missing_keepout_layers)
                ),
                limit=0.0,
                unit="count",
                message=(
                    f"晶振 {comp.refdes} 本体双面禁区违规：{'；'.join(reason_labels_zh)}。"
                    f"须清空内部过孔并在 {mounted_layer} 与 {under_layer} 放置禁止铺铜区。"
                ),
                details={
                    "reasons": reasons,
                    "internal_via": bool(internal_vias),
                    "copper_under_crystal": bool(intruding_layers),
                    "missing_keepout_region": bool(missing_keepout_layers),
                    "mounted_layer": mounted_layer,
                    "under_layer": under_layer,
                    "target_layers": target_layers,
                    "bbox_mm": bbox_mm,
                    "polygon_mm": [[_r4(x), _r4(y)] for x, y in _poly_exterior_ring(body_poly)],
                    "internal_vias_mm": [[_r4(vx), _r4(vy)] for vx, vy in internal_vias],
                    "intruding_copper_layers": sorted(intruding_layers),
                    "intruding_nets": sorted(intruding_nets),
                    "missing_keepout_layers": missing_keepout_layers,
                },
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Rule 6: SI_ESD_BYPASS_TRACE + Flow-Through ESD Detection & DRC Waiver
# ---------------------------------------------------------------------------
def _pin_sort_key(pin: str) -> tuple[int, int, str]:
    s = (pin or "").strip()
    if s.isdigit():
        return (0, int(s), s)
    m = re.match(r"^([A-Za-z]+)(\d+)$", s)
    if m:
        return (1, int(m.group(2)), m.group(1).upper())
    return (2, 0, s)


def _is_candidate_flow_through_esd(
    comp: Component | None, refdes: str, cpads: Sequence[Pad]
) -> bool:
    if comp is not None and comp.dnp:
        return False
    ref = (refdes or "").strip()
    if not ref:
        return False
    meta = " ".join(
        filter(
            None,
            (
                comp.value if comp else "",
                comp.footprint if comp else "",
                comp.footprint_name if comp else "",
                comp.part_class if comp else "",
                " ".join((comp.attributes or {}).values()) if comp else "",
            ),
        )
    )
    # Explicit ESD/TVS part number or description qualifies unless explicitly a connector/choke
    has_esd_meta = bool(meta and _ESD_META_RE.search(meta))
    if meta and _NON_ESD_META_RE.search(meta) and not has_esd_meta:
        return False
    if _NON_ESD_REF_RE.match(ref) and not has_esd_meta:
        return False
    if len(cpads) < 3 or len(cpads) > 16:
        return False
    # A grounded IC with two pins on one net may be e.g. a transceiver
    # whose DE and /RE need external copper. Package size and repeated nets
    # alone cannot justify an internal link or an unrouted DRC exemption.
    return has_esd_meta or bool(_ESD_REF_RE.match(ref))


def detect_flow_through_esd_pairs(board: BoardGeometry) -> list[EsdPinPair]:
    """Detect multi-pin flow-through ESD/TVS same-net input/output pin pairs on ``board``."""
    comps_by_ref = {c.refdes: c for c in board.components if c.refdes}
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)

    pairs: list[EsdPinPair] = []
    for refdes in sorted(pads_by_ref):
        cpads = pads_by_ref[refdes]
        comp = comps_by_ref.get(refdes)
        if not _is_candidate_flow_through_esd(comp, refdes, cpads):
            continue

        # Group distinct physical pins by signal net
        by_sig_net: dict[str, list[Pad]] = defaultdict(list)
        for p in cpads:
            net = (p.net or "").strip()
            if (
                not net
                or is_unassigned_net_name(net)
                or is_ground_like_net(net)
                or is_power_or_supply_net(net)
                or bool(_PWR_FEED_NET_RE.match(net))
            ):
                continue
            # Avoid counting duplicate overlapping pad shapes on the exact same pin/xy
            if any(
                (str(existing.pin) == str(p.pin) and str(p.pin) != "")
                or math.hypot(existing.x_mm - p.x_mm, existing.y_mm - p.y_mm) < 0.12
                for existing in by_sig_net[net]
            ):
                continue
            by_sig_net[net].append(p)

        if not any(len(plist) == 2 for plist in by_sig_net.values()):
            continue

        if comp is not None:
            body_poly = _component_body_polygon(comp, cpads)
            minx, miny, maxx, maxy = body_poly.bounds
        else:
            xs = [p.x_mm - 0.5 * max(p.width_mm, 0.2) for p in cpads] + [
                p.x_mm + 0.5 * max(p.width_mm, 0.2) for p in cpads
            ]
            ys = [p.y_mm - 0.5 * max(p.height_mm, 0.2) for p in cpads] + [
                p.y_mm + 0.5 * max(p.height_mm, 0.2) for p in cpads
            ]
            minx, miny, maxx, maxy = min(xs), min(ys), max(xs), max(ys)
        comp_bbox = (float(minx), float(miny), float(maxx), float(maxy))

        for net in sorted(by_sig_net):
            plist = by_sig_net[net]
            if len(plist) != 2:
                continue
            ordered = sorted(plist, key=lambda p: (_pin_sort_key(str(p.pin)), p.x_mm, p.y_mm))
            pa, pb = ordered[0], ordered[1]
            pairs.append(
                EsdPinPair(
                    refdes=refdes,
                    net=net,
                    pin_a=str(pa.pin),
                    pad_a_mm=(float(pa.x_mm), float(pa.y_mm)),
                    pin_b=str(pb.pin),
                    pad_b_mm=(float(pb.x_mm), float(pb.y_mm)),
                    bbox_mm=comp_bbox,
                )
            )
    return pairs


def _trace_touches_pad(
    seg: TraceSegment,
    seg_line: LineString,
    pad: Pad,
    ctx: _DiffGeometryContext | None = None,
) -> bool:
    if not _pad_on_layer(pad, seg.layer):
        return False
    pgeom = ctx.pad_geom(pad) if ctx is not None else _pad_geom(pad)
    return float(seg_line.distance(pgeom)) <= 0.5 * max(float(seg.width_mm), 0.05) + 0.06


def _analyze_esd_pair_copper(
    board: BoardGeometry,
    esd_pair: EsdPinPair,
    *,
    ctx: _DiffGeometryContext | None = None,
) -> tuple[list[TraceSegment], float, bool, bool, bool]:
    """Analyze PCB copper connectivity for one ``EsdPinPair``.

    Returns ``(bridging_segments, bridge_len_mm, pad_a_routed, pad_b_routed, all_external_routed)``.
    """
    net_segs = [t for t in board.traces if t.net == esd_pair.net and _seg_len(t) > 1e-6]
    net_vias = [v for v in board.vias if v.net == esd_pair.net]
    net_pads = [p for p in board.pads if p.net == esd_pair.net and not p.is_placeholder]

    pad_a = next(
        (p for p in net_pads if p.refdes == esd_pair.refdes and str(p.pin) == esd_pair.pin_a),
        Pad(
            refdes=esd_pair.refdes,
            pin=esd_pair.pin_a,
            net=esd_pair.net,
            layer="TopLayer",
            x_mm=esd_pair.pad_a_mm[0],
            y_mm=esd_pair.pad_a_mm[1],
            width_mm=0.4,
            height_mm=0.4,
            drill_mm=0.1,  # wildcard layer fallback if pad missing
        ),
    )
    pad_b = next(
        (p for p in net_pads if p.refdes == esd_pair.refdes and str(p.pin) == esd_pair.pin_b),
        Pad(
            refdes=esd_pair.refdes,
            pin=esd_pair.pin_b,
            net=esd_pair.net,
            layer="TopLayer",
            x_mm=esd_pair.pad_b_mm[0],
            y_mm=esd_pair.pad_b_mm[1],
            width_mm=0.4,
            height_mm=0.4,
            drill_mm=0.1,
        ),
    )
    if not net_segs:
        return [], 0.0, False, False, False

    seg_lines = [LineString([s.start_mm, s.end_mm]) for s in net_segs]
    seg_lens = [_seg_len(s) for s in net_segs]
    n_segs = len(net_segs)

    touches_a = [
        i for i in range(n_segs) if _trace_touches_pad(net_segs[i], seg_lines[i], pad_a, ctx=ctx)
    ]
    touches_b = [
        i for i in range(n_segs) if _trace_touches_pad(net_segs[i], seg_lines[i], pad_b, ctx=ctx)
    ]

    # Build segment adjacency graph (same-layer copper touch + via layer transitions)
    adj: dict[int, list[int]] = defaultdict(list)
    for i in range(n_segs):
        for j in range(i + 1, n_segs):
            if _layers_match(net_segs[i].layer, net_segs[j].layer):
                tol = 0.5 * (net_segs[i].width_mm + net_segs[j].width_mm) + 0.05
                if float(seg_lines[i].distance(seg_lines[j])) <= tol:
                    adj[i].append(j)
                    adj[j].append(i)
    for v in net_vias:
        v_pt = Point(v.x_mm, v.y_mm)
        v_rad = 0.5 * max(float(v.pad_mm), float(v.drill_mm), 0.3)
        v_inc = [
            i
            for i in range(n_segs)
            if float(seg_lines[i].distance(v_pt)) <= v_rad + 0.5 * net_segs[i].width_mm + 0.05
        ]
        for idx1 in range(len(v_inc)):
            for idx2 in range(idx1 + 1, len(v_inc)):
                a_i, b_i = v_inc[idx1], v_inc[idx2]
                adj[a_i].append(b_i)
                adj[b_i].append(a_i)

    # Dijkstra shortest trace path from pad_a to pad_b
    bridging_segs: list[TraceSegment] = []
    bridge_len = 0.0
    if touches_a and touches_b:
        target_set = set(touches_b)
        dist_map: dict[int, float] = {}
        parent: dict[int, int | None] = {}
        pq: list[tuple[float, int]] = []
        for idx in touches_a:
            w = seg_lens[idx]
            if idx not in dist_map or w < dist_map[idx]:
                dist_map[idx] = w
                parent[idx] = None
                heapq.heappush(pq, (w, idx))
        end_idx: int | None = None
        while pq:
            d_cur, u = heapq.heappop(pq)
            if d_cur > dist_map.get(u, 1e18) + 1e-9:
                continue
            if u in target_set:
                end_idx = u
                bridge_len = d_cur
                break
            for nxt in adj[u]:
                nd = d_cur + seg_lens[nxt]
                if nd + 1e-9 < dist_map.get(nxt, 1e18):
                    dist_map[nxt] = nd
                    parent[nxt] = u
                    heapq.heappush(pq, (nd, nxt))
        if end_idx is not None:
            path_indices: list[int] = []
            cur: int | None = end_idx
            while cur is not None:
                path_indices.append(cur)
                cur = parent.get(cur)
            path_indices.reverse()
            bridging_segs = [net_segs[i] for i in path_indices]

    # Check if every external (non-ESD) pad on this net reaches either pad_a or pad_b
    reachable: set[int] = set()
    stack = list(set(touches_a) | set(touches_b))
    while stack:
        u = stack.pop()
        if u in reachable:
            continue
        reachable.add(u)
        for nxt in adj[u]:
            if nxt not in reachable:
                stack.append(nxt)

    esd_refs_on_net = {
        p.refdes
        for p in net_pads
        if _is_candidate_flow_through_esd(
            next((c for c in board.components if c.refdes == p.refdes), None),
            p.refdes,
            [q for q in board.pads if q.refdes == p.refdes and not q.is_placeholder],
        )
    }
    ext_pads = [p for p in net_pads if p.refdes not in esd_refs_on_net]
    all_ext_routed = True
    for ep in ext_pads:
        if not any(
            _trace_touches_pad(net_segs[i], seg_lines[i], ep, ctx=ctx) for i in reachable
        ):
            all_ext_routed = False
            break

    return bridging_segs, bridge_len, bool(touches_a), bool(touches_b), all_ext_routed


def _check_esd_bypass_trace(
    board: BoardGeometry,
    esd_pairs: Sequence[EsdPinPair],
    *,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Emit blocking ``SI_ESD_BYPASS_TRACE`` when PCB copper bridges flow-through ESD pins."""
    findings: list[DiffGeometryFinding] = []
    for pair in esd_pairs:
        if net_filter is not None and pair.net not in net_filter:
            continue
        bridge_segs, bridge_len, _, _, _ = _analyze_esd_pair_copper(board, pair, ctx=ctx)
        if not bridge_segs:
            continue
        # Prefer the editable segment closest to the midpoint between pad_a and pad_b as anchor
        mid_ab = (
            0.5 * (pair.pad_a_mm[0] + pair.pad_b_mm[0]),
            0.5 * (pair.pad_a_mm[1] + pair.pad_b_mm[1]),
        )
        primary = min(
            bridge_segs,
            key=lambda s: (
                0 if s.editable else 1,
                math.hypot(_seg_mid(s)[0] - mid_ab[0], _seg_mid(s)[1] - mid_ab[1]),
            ),
        )
        segments_mm = [
            [
                _r4(s.start_mm[0]),
                _r4(s.start_mm[1]),
                _r4(s.end_mm[0]),
                _r4(s.end_mm[1]),
                _r4(s.width_mm),
            ]
            for s in bridge_segs
        ]
        findings.append(
            DiffGeometryFinding(
                rule_id=SI_ESD_BYPASS_TRACE,
                severity="error",
                blocking=True,
                layer=primary.layer,
                net=pair.net,
                nets=(pair.net,),
                refdes=pair.refdes,
                at_mm=_seg_mid(primary),
                start_mm=primary.start_mm,
                end_mm=primary.end_mm,
                measured=bridge_len,
                limit=0.0,
                unit="mm",
                message=(
                    f"直通式 ESD 旁路违规：{pair.refdes} 的同网进出脚 {pair.pin_a} 与 {pair.pin_b} "
                    f"({pair.net}) 被 PCB 铜走线直接连通（桥接路径 {bridge_len:.3f} mm），"
                    f"静电浪涌将绕过 TVS 钳位节点使防护失效！请删除桥接铜线段。"
                ),
                details={
                    "refdes": pair.refdes,
                    "net": pair.net,
                    "pin_a": pair.pin_a,
                    "pin_b": pair.pin_b,
                    "pad_a_mm": [_r4(pair.pad_a_mm[0]), _r4(pair.pad_a_mm[1])],
                    "pad_b_mm": [_r4(pair.pad_b_mm[0]), _r4(pair.pad_b_mm[1])],
                    "bbox_mm": [_r4(v) for v in pair.bbox_mm],
                    "bridge_length_mm": _r4(bridge_len),
                    "is_short_direct_bridge": bool(bridge_len < 4.0),
                    "bridging_segments_mm": segments_mm,
                    "bridging_segments": [
                        {
                            "layer": s.layer,
                            "start_mm": [_r4(s.start_mm[0]), _r4(s.start_mm[1])],
                            "end_mm": [_r4(s.end_mm[0]), _r4(s.end_mm[1])],
                            "width_mm": _r4(s.width_mm),
                        }
                        for s in bridge_segs
                    ],
                },
            )
        )
    return findings


def _extract_drc_item_points_mm(item: Mapping[str, Any]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    x_mm = item.get("x_mm")
    y_mm = item.get("y_mm")
    if isinstance(x_mm, (int, float)) and isinstance(y_mm, (int, float)):
        pts.append((float(x_mm), float(y_mm)))
    for key in ("at_mm", "location_mm", "start_mm", "end_mm", "pt_mm", "xy_mm"):
        val = item.get(key)
        if (
            isinstance(val, (list, tuple))
            and len(val) >= 2
            and isinstance(val[0], (int, float))
            and isinstance(val[1], (int, float))
        ):
            pts.append((float(val[0]), float(val[1])))
    for kx, ky in (("x1_mm", "y1_mm"), ("x2_mm", "y2_mm")):
        vx, vy = item.get(kx), item.get(ky)
        if isinstance(vx, (int, float)) and isinstance(vy, (int, float)):
            pts.append((float(vx), float(vy)))
    return pts


def filter_waived_esd_drc_violations(
    board: BoardGeometry,
    host_drc: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Classify expected flow-through ESD open-link ratline DRC items as waived.

    Only waives ``Connection Error`` / ``Unrouted`` / ``Netlist`` ratline errors
    corresponding to a :func:`detect_flow_through_esd_pairs` device whose two branches
    ARE routed to ``pin_a`` and ``pin_b`` respectively and intentionally unbridged
    across the ESD body. Never waives ``Safe Spacing``, ``Clearance``, or ``Short`` errors.
    """
    if not isinstance(host_drc, Mapping) or not host_drc:
        return dict(host_drc) if isinstance(host_drc, Mapping) else {}

    out = dict(host_drc)
    raw_violations = host_drc.get("violations")
    if not isinstance(raw_violations, list) or not raw_violations:
        out.setdefault("waived_violations", [])
        out.setdefault("waived_count", 0)
        out.setdefault("waived_esd_pairs", [])
        return out

    esd_pairs = detect_flow_through_esd_pairs(board)
    eligible_pairs: list[EsdPinPair] = []
    for pair in esd_pairs:
        bridge_segs, _, a_routed, b_routed, all_ext_routed = _analyze_esd_pair_copper(board, pair)
        if not bridge_segs and a_routed and b_routed and all_ext_routed:
            eligible_pairs.append(pair)

    if not eligible_pairs:
        out["waived_violations"] = []
        out["waived_count"] = 0
        out["waived_esd_pairs"] = []
        return out

    active_violations: list[Any] = []
    waived_violations: list[dict[str, Any]] = []
    matched_pair_keys: set[tuple[str, str, str, str]] = set()
    matched_pairs: list[EsdPinPair] = []
    waived_err_cnt = 0
    waived_warn_cnt = 0

    for item in raw_violations:
        if not isinstance(item, Mapping):
            active_violations.append(item)
            continue

        rule_txt = " ".join(
            str(item.get(k) or "") for k in ("rule", "type", "category", "code")
        ).strip()
        msg_txt = " ".join(
            str(item.get(k) or "") for k in ("message", "desc", "description")
        ).strip()
        combined_txt = f"{rule_txt} {msg_txt}".strip()

        # Hard safety gate: NEVER waive spacing / clearance / short / width / drill errors
        if _DRC_NEVER_WAIVE_RE.search(combined_txt):
            active_violations.append(item)
            continue
        if not _DRC_UNROUTED_RATLINE_RE.search(combined_txt):
            active_violations.append(item)
            continue

        item_net = str(item.get("net") or "").strip()
        item_nets_raw = item.get("nets")
        item_nets = (
            {str(n).strip() for n in item_nets_raw if str(n).strip()}
            if isinstance(item_nets_raw, (list, tuple))
            else set()
        )
        if item_net:
            item_nets.add(item_net)

        item_ref = str(item.get("refdes") or "").strip()
        objs_raw = item.get("objs") or item.get("objects") or item.get("primitives")
        objs_txt = (
            " ".join(str(o) for o in objs_raw)
            if isinstance(objs_raw, (list, tuple))
            else str(objs_raw or "")
        )
        ref_blob = f"{item_ref} {objs_txt} {msg_txt}"
        pts = _extract_drc_item_points_mm(item)

        matched_pair: EsdPinPair | None = None
        for pair in eligible_pairs:
            if (
                item_nets
                and pair.net not in item_nets
                and not any(n.lower() == pair.net.lower() for n in item_nets)
            ):
                continue

            pbox = box(*pair.bbox_mm).buffer(1.5)
            ratline_seg = LineString([pair.pad_a_mm, pair.pad_b_mm])
            coord_match = bool(
                pts
                and any(
                    pbox.covers(Point(px, py)) or float(ratline_seg.distance(Point(px, py))) <= 1.5
                    for px, py in pts
                )
            )
            ref_match = bool(
                re.search(rf"(?<![A-Za-z0-9_]){re.escape(pair.refdes)}(?![A-Za-z0-9_])", ref_blob)
            )
            net_only_match = bool(
                not pts
                and not item_ref
                and (
                    pair.net in item_nets
                    or any(n.lower() == pair.net.lower() for n in item_nets)
                    or re.search(
                        rf"(?<![A-Za-z0-9_]){re.escape(pair.net)}(?![A-Za-z0-9_])", combined_txt
                    )
                )
            )
            if coord_match or ref_match or net_only_match:
                matched_pair = pair
                break

        if matched_pair is None:
            active_violations.append(item)
            continue

        sev_raw = str(item.get("severity") or "error").lower()
        if sev_raw in ("warn", "warning", "note", "info"):
            waived_warn_cnt += 1
        else:
            waived_err_cnt += 1

        waived_entry = dict(item)
        waived_entry["waived_kind"] = "flow_through_esd_open_link"
        waived_entry["waived_esd_refdes"] = matched_pair.refdes
        waived_entry["waived_esd_net"] = matched_pair.net
        waived_entry["waived_esd_pins"] = [matched_pair.pin_a, matched_pair.pin_b]
        waived_entry["waiver_reason"] = (
            f"直通式 ESD {matched_pair.refdes} ({matched_pair.net}: "
            f"Pin {matched_pair.pin_a} <-> Pin {matched_pair.pin_b}) 预期物理穿通断路豁免"
        )
        waived_violations.append(waived_entry)

        pkey = (matched_pair.refdes, matched_pair.net, matched_pair.pin_a, matched_pair.pin_b)
        if pkey not in matched_pair_keys:
            matched_pair_keys.add(pkey)
            matched_pairs.append(matched_pair)

    out["violations"] = active_violations
    out["waived_violations"] = waived_violations
    out["waived_count"] = len(waived_violations)
    out["waived_esd_pairs"] = [p.to_dict() for p in matched_pairs]

    if isinstance(out.get("errors"), int):
        out["errors"] = max(0, int(out["errors"]) - waived_err_cnt)
    if isinstance(out.get("warnings"), int):
        out["warnings"] = max(0, int(out["warnings"]) - waived_warn_cnt)
    if isinstance(out.get("count"), int):
        out["count"] = max(0, int(out["count"]) - len(waived_violations))

    rem_err = sum(
        1
        for v in active_violations
        if isinstance(v, Mapping)
        and str(v.get("severity") or "error").lower() not in ("warn", "warning", "note", "info")
    )
    if isinstance(out.get("errors"), int):
        rem_err = max(rem_err, int(out["errors"]))
    if not bool(out.get("incomplete", False)) and rem_err == 0 and waived_violations:
        out["ok"] = True

    return out


# ---------------------------------------------------------------------------
# Rule 7: SI_PWR_THIN_FEED (severity="warning", blocking=False)
# ---------------------------------------------------------------------------
def _is_power_supply_feed_net(net: str, board: BoardGeometry) -> bool:
    if not net or is_unassigned_net_name(net) or is_ground_like_net(net):
        return False
    net_info = board.nets.get(net)
    if net_info is not None and net_info.is_power:
        return True
    if is_power_or_supply_net(net):
        return True
    return bool(_PWR_FEED_NET_RE.match(net.strip()))


def _check_pwr_thin_feed(
    board: BoardGeometry,
    *,
    min_pwr_trace_width_mm: float = 0.30,
    max_pwr_neckdown_mm: float = 1.2,
    small_smd_pad_max_width_mm: float = 0.45,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Flag thin (<0.30 mm) power/supply feeds (>1.2 mm), especially squeezing between pads."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    findings: list[DiffGeometryFinding] = []
    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if not t.net or _seg_len(t) <= 1e-6:
            continue
        if net_filter is not None and t.net not in net_filter:
            continue
        if _is_power_supply_feed_net(t.net, board):
            traces_by_net_layer[(t.net, t.layer)].append(t)

    if not traces_by_net_layer:
        return []

    non_placeholder_pads = [p for p in board.pads if not p.is_placeholder]
    polys_by_net_layer: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for poly in board.polygons:
        if poly.net:
            pgeom = local_ctx.copper_poly_geom(poly)
            if pgeom is not None:
                polys_by_net_layer[(poly.net, poly.layer)].append(pgeom)

    for (net_name, layer), segs in sorted(traces_by_net_layer.items()):
        same_pours = [
            pg
            for (pn, pl), pgs in polys_by_net_layer.items()
            if pn == net_name and _layers_match(pl, layer)
            for pg in pgs
        ]
        pour_cover = shapely.unary_union(same_pours).buffer(0.03) if same_pours else None
        thin_segs = [
            s
            for s in _dedup_stroke_facets(segs)
            if float(s.width_mm) < min_pwr_trace_width_mm - 1e-6
            and (pour_cover is None or not pour_cover.covers(LineString([s.start_mm, s.end_mm])))
        ]
        if not thin_segs:
            continue

        same_net_pads = [
            p for p in non_placeholder_pads if p.net == net_name and _pad_on_layer(p, layer)
        ]
        small_smd_pads = [
            p
            for p in same_net_pads
            if p.drill_mm <= 0.0
            and min(float(p.width_mm), float(p.height_mm)) < small_smd_pad_max_width_mm - 1e-6
        ]
        foreign_pads = [
            p for p in non_placeholder_pads if p.net != net_name and _pad_on_layer(p, layer)
        ]
        fpad_geoms = [local_ctx.pad_geom(p) for p in foreign_pads]
        fpad_tree = STRtree(fpad_geoms) if fpad_geoms else None

        # Group connected thin segments into chains, breaking at pad centers so two separate
        # short neckdowns on opposite sides of a small SMD pad are not merged together.
        pad_centers = [(p.x_mm, p.y_mm, _pad_radius(p) + 0.03) for p in same_net_pads]
        adj: dict[int, list[int]] = defaultdict(list)
        for i in range(len(thin_segs)):
            si = thin_segs[i]
            ki_s, ki_e = _pt_key(si.start_mm), _pt_key(si.end_mm)
            for j in range(i + 1, len(thin_segs)):
                sj = thin_segs[j]
                kj_s, kj_e = _pt_key(sj.start_mm), _pt_key(sj.end_mm)
                shared = {ki_s, ki_e} & {kj_s, kj_e}
                if not shared:
                    continue
                vx, vy = next(iter(shared))
                if any(math.hypot(vx - px, vy - py) <= pr for px, py, pr in pad_centers):
                    continue
                adj[i].append(j)
                adj[j].append(i)

        visited = [False] * len(thin_segs)
        for start_i in range(len(thin_segs)):
            if visited[start_i]:
                continue
            comp_idx: list[int] = []
            stack = [start_i]
            while stack:
                u = stack.pop()
                if visited[u]:
                    continue
                visited[u] = True
                comp_idx.append(u)
                for nxt in adj[u]:
                    if not visited[nxt]:
                        stack.append(nxt)

            chain_segs = [thin_segs[i] for i in comp_idx]
            total_len = sum(_seg_len(s) for s in chain_segs)
            if total_len <= max_pwr_neckdown_mm + 1e-6:
                continue

            # Exempt short fine-pitch SMD pad neckdowns (< 1.2 mm per pad touch)
            touches_small_smd = any(
                math.hypot(pt[0] - p.x_mm, pt[1] - p.y_mm) <= _pad_radius(p) + 0.12
                for s in chain_segs
                for pt in (s.start_mm, s.end_mm)
                for p in small_smd_pads
            )
            if touches_small_smd and total_len <= max_pwr_neckdown_mm + 1e-6:
                continue

            min_w = min(float(s.width_mm) for s in chain_segs)
            lines = [LineString([s.start_mm, s.end_mm]) for s in chain_segs]
            chain_geom = MultiLineString(lines) if len(lines) > 1 else lines[0]

            nearby_pad_labels: list[str] = []
            tht_nearby = 0
            if fpad_tree is not None:
                for pidx in fpad_tree.query(chain_geom, predicate="dwithin", distance=0.95):
                    fp = foreign_pads[int(pidx)]
                    gap = max(0.0, float(chain_geom.distance(fpad_geoms[int(pidx)])) - 0.5 * min_w)
                    if gap <= 0.85:
                        lbl = (
                            f"{fp.refdes}.{fp.pin}"
                            if (fp.refdes and fp.pin)
                            else (fp.refdes or fp.net or "pad")
                        )
                        if lbl not in nearby_pad_labels:
                            nearby_pad_labels.append(lbl)
                        if fp.drill_mm > 0.0:
                            tht_nearby += 1

            squeezing = len(nearby_pad_labels) >= 2
            squeezing_tht = tht_nearby >= 2 or (squeezing and tht_nearby >= 1)
            anchor_seg = max(chain_segs, key=_seg_len)
            squeeze_note = (
                f"，且从{'通孔/' if squeezing_tht else ''}信号焊盘夹缝 "
                f"({', '.join(nearby_pad_labels[:4])}) 间穿行"
                if squeezing
                else ""
            )
            findings.append(
                DiffGeometryFinding(
                    rule_id=SI_PWR_THIN_FEED,
                    severity="warning",
                    blocking=False,
                    layer=layer,
                    net=net_name,
                    nets=(net_name,),
                    at_mm=_seg_mid(anchor_seg),
                    start_mm=anchor_seg.start_mm,
                    end_mm=anchor_seg.end_mm,
                    measured=min_w,
                    limit=min_pwr_trace_width_mm,
                    unit="mm",
                    message=(
                        f"电源供电线过细：{net_name} 在 {layer} 层线宽仅 {min_w:.3f} mm "
                        f"(< {min_pwr_trace_width_mm:.2f} mm)，连续细线长 {total_len:.2f} mm"
                        f"{squeeze_note}；建议就近打过孔换到底层/相邻层用宽电源线或铺铜连接。"
                    ),
                    details={
                        "min_width_mm": _r4(min_w),
                        "required_width_mm": _r4(min_pwr_trace_width_mm),
                        "thin_length_mm": _r4(total_len),
                        "max_neckdown_mm": _r4(max_pwr_neckdown_mm),
                        "squeezing_between_pads": squeezing,
                        "squeezing_through_hole": squeezing_tht,
                        "nearby_pads": nearby_pad_labels[:8],
                    },
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Rule 8: SI_TRACE_RIGHT_OR_ACUTE_ANGLE
# ---------------------------------------------------------------------------
def _connector_fork(segs, pads, arc_centers, vertex, min_angle, min_through, parts):
    """Prove a three-leaf tree with two sibling contacts and one remote endpoint."""
    if len(pads) != 3 or min_angle < 90.0 - 1e-6:
        return None
    if any(not p.refdes or not p.pin or not p.is_conductive for p in pads):
        return None
    if any(not t.editable and not t.is_arc for t in segs):
        return None
    chains = _chain_segments_into_polylines(segs)
    if len(chains) != 3:
        return None
    axes = MultiLineString([[chain[0][1], *(b for _, _, b in chain)] for chain in chains])
    if not axes.is_simple:
        return None
    arms = defaultdict(list)
    for chain in chains:
        if _pt_key(chain[-1][2]) == vertex:
            chain = [(seg, b, a) for seg, a, b in reversed(chain)]
        seg, a, b = chain[0]
        if _pt_key(a) != vertex:
            return None
        end = chain[-1][2]
        matches = [p for p in pads if math.dist((p.x_mm, p.y_mm), end) < 1e-6]
        if len(matches) != 1:
            return None
        pad = matches[0]
        arms[pad.refdes].append((pad.pin, _outgoing_unit_vec(seg, a, b, arc_centers)))
    if sorted(map(len, arms.values())) != [1, 2]:
        return None
    ref = next(ref for ref, rays in arms.items() if len(rays) == 2)
    from eprjphys.solvers.gnd_return import _is_connector_component

    if any(parts[name].dnp for name in arms if name in parts):
        return None
    if not _is_connector_component(ref, parts.get(ref)) or len({pin for pin, _ in arms[ref]}) != 2:
        return None
    remote = next(ref2 for ref2 in arms if ref2 != ref)
    tx, ty = arms[remote][0][1]
    through = {
        pin: math.degrees(math.acos(max(-1.0, min(1.0, tx * x + ty * y))))
        for pin, (x, y) in sorted(arms[ref])
    }
    if min(through.values()) < min_through - 1e-6:
        return None
    return {
        "subrule": "connector_branch_review",
        "connector": ref,
        "remote": remote,
        "through_angles_deg": {k: _r4(v) for k, v in through.items()},
        "branch_angle_deg": _r4(min_angle),
    }


def _check_trace_right_or_acute_angle(
    board: BoardGeometry,
    *,
    error_max_interior_deg: float = 95.0,
    warn_max_interior_deg: float = 120.0,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Flag 90-degree right-angle (<=95 deg interior) and acute/sharp (<120 deg) trace corners."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    findings: list[DiffGeometryFinding] = []
    parts = {c.refdes: c for c in board.components}
    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net and not p.is_placeholder:
            pads_by_net[p.net].append(p)
    vias_by_net: dict[str, list[Via]] = defaultdict(list)
    for v in board.vias:
        if v.net:
            vias_by_net[v.net].append(v)
    polys_by_net_layer_tok: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for poly in board.polygons:
        if poly.net and poly.layer:
            pgeom = local_ctx.copper_poly_geom(poly)
            if pgeom is not None:
                polys_by_net_layer_tok[(poly.net, _norm_layer_token(poly.layer))].append(pgeom)

    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        slen = _seg_len(t)
        if not t.net or is_unassigned_net_name(t.net) or slen <= 1e-6:
            continue
        if not t.is_arc and slen <= 0.05:
            continue
        if net_filter is not None and t.net not in net_filter:
            continue
        traces_by_net_layer[(t.net, t.layer)].append(t)

    for (net_name, layer), raw_segs in sorted(traces_by_net_layer.items()):
        segs = _dedup_stroke_facets(raw_segs)
        if len(segs) < 2:
            continue
        arc_centers = _build_arc_centers(segs)
        net_pads = [p for p in pads_by_net.get(net_name, []) if _pad_on_layer(p, layer)]
        pad_geoms = [local_ctx.pad_geom_buffered(p, 0.08) for p in net_pads]
        net_vias = vias_by_net.get(net_name, [])
        same_pours = (
            polys_by_net_layer_tok.get((net_name, _norm_layer_token(layer)), []) if layer else []
        )

        pad_index = STRtree(pad_geoms) if len(pad_geoms) > 16 else None
        via_index = None
        via_radius = 0.0
        if len(net_vias) > 16:
            via_index = STRtree([Point(v.x_mm, v.y_mm) for v in net_vias])
            via_radius = max(0.5 * max(v.pad_mm, v.drill_mm, 0.3) + 0.08 for v in net_vias)
        pour_index = STRtree(same_pours) if len(same_pours) > 4 else None

        def _in_bulk_copper(
            vx: float,
            vy: float,
            _pad_geoms: list[Any] = pad_geoms,
            _net_vias: list[Via] = net_vias,
            _same_pours: list[Any] = same_pours,
            _pad_index: STRtree | None = pad_index,
            _via_index: STRtree | None = via_index,
            _via_radius: float = via_radius,
            _pour_index: STRtree | None = pour_index,
        ) -> bool:
            pt = Point(vx, vy)
            if _pad_geoms:
                cand_pads = (
                    _pad_index.query(pt) if _pad_index is not None else range(len(_pad_geoms))
                )
                if any(_pad_geoms[int(i)].covers(pt) for i in cand_pads):
                    return True
            if _net_vias:
                cand_vias = (
                    _via_index.query(pt, predicate="dwithin", distance=_via_radius + 1e-12)
                    if _via_index is not None
                    else range(len(_net_vias))
                )
                for i in cand_vias:
                    v = _net_vias[int(i)]
                    if (
                        math.hypot(vx - v.x_mm, vy - v.y_mm)
                        <= 0.5 * max(v.pad_mm, v.drill_mm, 0.3) + 0.08
                    ):
                        return True
            if _same_pours:
                cand_pours = (
                    _pour_index.query(pt) if _pour_index is not None else range(len(_same_pours))
                )
                if any(_same_pours[int(i)].covers(pt) for i in cand_pours):
                    return True
            return False

        # Collect outgoing ray unit vectors at every shared endpoint AND mid-segment T-junction
        vertex_rays: dict[tuple[float, float], list[tuple[float, float]]] = defaultdict(list)
        vertex_has_editable: dict[tuple[float, float], bool] = defaultdict(bool)
        vertex_arc_meta: dict[tuple[float, float], list[tuple[bool, int | None]]] = defaultdict(
            list
        )
        vertex_has_tjunction: dict[tuple[float, float], bool] = defaultdict(bool)
        endpoint_segs: dict[tuple[float, float], set[int]] = defaultdict(set)
        seg_lines = [LineString([s.start_mm, s.end_mm]) for s in segs]
        seg_tree = STRtree(seg_lines)
        max_seg_width = max(float(s.width_mm) for s in segs)
        t_search_dist = 0.5 * max_seg_width + 0.03 + 1e-9
        for idx, seg in enumerate(segs):
            ks = _pt_key(seg.start_mm)
            ke = _pt_key(seg.end_mm)
            endpoint_segs[ks].add(idx)
            endpoint_segs[ke].add(idx)

        for idx, seg in enumerate(segs):
            ks = _pt_key(seg.start_mm)
            ke = _pt_key(seg.end_mm)
            rs = _outgoing_unit_vec(seg, seg.start_mm, seg.end_mm, arc_centers)
            re_vec = _outgoing_unit_vec(seg, seg.end_mm, seg.start_mm, arc_centers)
            vertex_rays[ks].append(rs)
            vertex_rays[ke].append(re_vec)
            vertex_arc_meta[ks].append((seg.is_arc, seg.arc_id))
            vertex_arc_meta[ke].append((seg.is_arc, seg.arc_id))
            if seg.editable:
                vertex_has_editable[ks] = True
                vertex_has_editable[ke] = True

            # Only a degree-1 endpoint (not already joined to another segment at ep_key)
            # can form a mid-segment T-junction on another non-neighboring segment.
            for ep, ep_key in ((seg.start_mm, ks), (seg.end_mm, ke)):
                if len(endpoint_segs[ep_key]) != 1:
                    continue
                pt = Point(ep)
                for j_raw in sorted(
                    seg_tree.query(pt, predicate="dwithin", distance=t_search_dist)
                ):
                    j = int(j_raw)
                    if j == idx:
                        continue
                    other = segs[j]
                    if (
                        seg.is_arc
                        and other.is_arc
                        and seg.arc_id is not None
                        and seg.arc_id == other.arc_id
                    ):
                        continue
                    oj_s = _pt_key(other.start_mm)
                    oj_e = _pt_key(other.end_mm)
                    if ep_key in (oj_s, oj_e):
                        continue
                    # Skip immediate polyline neighbors connected through seg's other endpoint
                    other_ep = ke if ep_key == ks else ks
                    if other_ep in (oj_s, oj_e):
                        continue
                    olen = _seg_len(other)
                    oux = (other.end_mm[0] - other.start_mm[0]) / olen
                    ouy = (other.end_mm[1] - other.start_mm[1]) / olen
                    proj = (ep[0] - other.start_mm[0]) * oux + (ep[1] - other.start_mm[1]) * ouy
                    margin = max(0.05, 0.5 * other.width_mm)
                    if (
                        margin < proj < olen - margin
                        and float(seg_lines[j].distance(pt)) <= 0.5 * other.width_mm + 0.03
                    ):
                        vertex_rays[ep_key].append((oux, ouy))
                        vertex_rays[ep_key].append((-oux, -ouy))
                        vertex_has_tjunction[ep_key] = True
                        if other.editable:
                            vertex_has_editable[ep_key] = True

        for (vx, vy), rays in sorted(vertex_rays.items()):
            if len(rays) < 2 or _in_bulk_copper(vx, vy):
                continue
            # Skip internal chord vertices belonging exclusively to the same circular arc
            arc_meta = vertex_arc_meta[(vx, vy)]
            if (
                not vertex_has_tjunction[(vx, vy)]
                and arc_meta
                and all(is_a and aid is not None for is_a, aid in arc_meta)
                and len({aid for _, aid in arc_meta}) == 1
            ):
                continue
            # Deduplicate nearly identical ray directions
            unique_rays: list[tuple[float, float]] = []
            for rx, ry in rays:
                if math.hypot(rx, ry) <= 1e-9:
                    continue
                if not any(rx * ux + ry * uy > 0.999 for ux, uy in unique_rays):
                    unique_rays.append((rx, ry))
            if len(unique_rays) < 2:
                continue

            min_interior = 180.0
            for i in range(len(unique_rays)):
                for j in range(i + 1, len(unique_rays)):
                    dot = max(
                        -1.0,
                        min(
                            1.0,
                            unique_rays[i][0] * unique_rays[j][0]
                            + unique_rays[i][1] * unique_rays[j][1],
                        ),
                    )
                    ang = math.degrees(math.acos(dot))
                    if ang < min_interior:
                        min_interior = ang

            if min_interior >= warn_max_interior_deg - 1e-6:
                continue
            if not vertex_has_editable[(vx, vy)] and min_interior > error_max_interior_deg:
                continue
            if (
                len(unique_rays) == 3
                and len(rays) == 3
                and not vertex_has_tjunction[(vx, vy)]
                and not net_vias
                and not same_pours
                and len(pads_by_net[net_name]) == len(net_pads)
                and (
                    fork := _connector_fork(
                        segs,
                        net_pads,
                        arc_centers,
                        (vx, vy),
                        min_interior,
                        warn_max_interior_deg,
                        parts,
                    )
                )
            ):
                findings.append(
                    DiffGeometryFinding(
                        rule_id=SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
                        severity="warning",
                        blocking=False,
                        layer=layer,
                        net=net_name,
                        nets=(net_name,),
                        at_mm=(vx, vy),
                        measured=min_interior,
                        unit="deg",
                        details=fork,
                        message=(
                            f"{net_name} 在 {layer} 的 {fork['connector']} 双触点支路汇合，"
                            f"臂间夹角 {min_interior:.1f}°，通向 {fork['remote']} 的两路内角均"
                            f" ≥ {warn_max_interior_deg:.0f}°。请复核支路长度与阻抗变化。"
                        ),
                    )
                )
                continue
            is_blocking = min_interior <= error_max_interior_deg + 1e-6
            kind_zh = (
                "锐角折弯"
                if min_interior < 85.0
                else ("90° 直角拐角" if is_blocking else "小钝角急转拐角")
            )
            if len(unique_rays) > 2:
                kind_zh = "多支路汇合处夹角过小"
            findings.append(
                DiffGeometryFinding(
                    rule_id=SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
                    severity="error" if is_blocking else "warning",
                    blocking=is_blocking,
                    layer=layer,
                    net=net_name,
                    nets=(net_name,),
                    at_mm=(vx, vy),
                    measured=min_interior,
                    limit=warn_max_interior_deg,
                    unit="deg",
                    message=(
                        f"走线 {net_name} 在 {layer} 层 ({vx:.2f}, {vy:.2f}) mm 存在{kind_zh}："
                        f"内角 {min_interior:.1f}°（要求 ≥ {warn_max_interior_deg:.0f}°，"
                        "推荐 135° 倒角或相切圆弧）。"
                    ),
                    details={
                        "interior_angle_deg": _r4(min_interior),
                        "deflection_deg": _r4(180.0 - min_interior),
                        "error_max_interior_deg": _r4(error_max_interior_deg),
                        "warn_max_interior_deg": _r4(warn_max_interior_deg),
                    },
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Rule 9: SI_SAME_NET_REDUNDANT_LOOP
# ---------------------------------------------------------------------------
def _check_same_net_redundant_loop(
    board: BoardGeometry,
    fast_nets: set[str],
    *,
    max_local_loop_perimeter_mm: float = 25.0,
    min_stub_length_mm: float = 0.30,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Detect redundant overlapping/parallel same-net trace paths, self-loops, or open T-stubs."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    findings: list[DiffGeometryFinding] = []
    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net and not p.is_placeholder:
            pads_by_net[p.net].append(p)
    vias_by_net: dict[str, list[Via]] = defaultdict(list)
    for v in board.vias:
        if v.net:
            vias_by_net[v.net].append(v)
    polys_by_net_layer: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for poly in board.polygons:
        if poly.net:
            pgeom = local_ctx.copper_poly_geom(poly)
            if pgeom is not None:
                polys_by_net_layer[(poly.net, poly.layer)].append(pgeom)

    traces_by_net_layer: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        slen = _seg_len(t)
        if not t.net or is_unassigned_net_name(t.net) or slen <= 1e-6:
            continue
        if not t.is_arc and slen <= 0.05:
            continue
        if net_filter is not None and t.net not in net_filter:
            continue
        traces_by_net_layer[(t.net, t.layer)].append(t)

    for (net_name, layer), raw_segs in sorted(traces_by_net_layer.items()):
        same_pours = [
            pg
            for (pn, pl), pgs in polys_by_net_layer.items()
            if pn == net_name and _layers_match(pl, layer)
            for pg in pgs
        ]
        # Exclude segments submerged inside a same-net copper pour / teardrop polygon
        buffered = [pg.buffer(0.03) for pg in same_pours]
        shapely.prepare(buffered)
        segs = []
        for s in _dedup_stroke_facets(raw_segs):
            if buffered:
                line = LineString([s.start_mm, s.end_mm])
                if any(pg.covers(line) for pg in buffered):
                    continue
            segs.append(s)
        if len(segs) < 2:
            continue

        is_hs = net_name in fast_nets or _is_hs_data_net(net_name, board, fast_nets)
        sev = "error" if is_hs else "warning"
        blk = is_hs

        net_pads = [p for p in pads_by_net.get(net_name, []) if _pad_on_layer(p, layer)]
        pad_geoms = [local_ctx.pad_geom_buffered(p, 0.08) for p in net_pads]
        net_vias = vias_by_net.get(net_name, [])

        # (A) Collinear/parallel overlapping duplicate trace segments on same layer
        lines = [LineString([s.start_mm, s.end_mm]) for s in segs]
        tree = STRtree(lines)
        found_overlap = False
        for i, seg_a in enumerate(segs):
            if found_overlap:
                break
            la = _seg_len(seg_a)
            if la < 0.20:
                continue
            uax = (seg_a.end_mm[0] - seg_a.start_mm[0]) / la
            uay = (seg_a.end_mm[1] - seg_a.start_mm[1]) / la
            for j in tree.query(lines[i], predicate="dwithin", distance=seg_a.width_mm + 0.1):
                j = int(j)
                if j <= i:
                    continue
                seg_b = segs[j]
                if (
                    seg_a.is_arc
                    and seg_b.is_arc
                    and seg_a.arc_id is not None
                    and seg_a.arc_id == seg_b.arc_id
                ):
                    continue
                lb = _seg_len(seg_b)
                if lb < 0.20:
                    continue
                ubx = (seg_b.end_mm[0] - seg_b.start_mm[0]) / lb
                uby = (seg_b.end_mm[1] - seg_b.start_mm[1]) / lb
                if abs(uax * ubx + uay * uby) < 0.98:
                    continue
                p0 = (seg_b.start_mm[0] - seg_a.start_mm[0]) * uax + (
                    seg_b.start_mm[1] - seg_a.start_mm[1]
                ) * uay
                p1 = (seg_b.end_mm[0] - seg_a.start_mm[0]) * uax + (
                    seg_b.end_mm[1] - seg_a.start_mm[1]
                ) * uay
                ov = min(la, max(p0, p1)) - max(0.0, min(p0, p1))
                cdist = float(lines[i].distance(lines[j]))
                if ov >= 0.25 and cdist <= 0.45 * (seg_a.width_mm + seg_b.width_mm):
                    found_overlap = True
                    findings.append(
                        DiffGeometryFinding(
                            rule_id=SI_SAME_NET_REDUNDANT_LOOP,
                            severity=sev,
                            blocking=blk,
                            layer=layer,
                            net=net_name,
                            nets=(net_name,),
                            at_mm=_seg_mid(seg_a),
                            start_mm=seg_a.start_mm,
                            end_mm=seg_a.end_mm,
                            measured=ov,
                            limit=0.0,
                            unit="mm",
                            message=(
                                f"同网走线重复叠画：{net_name} 在 {layer} 层存在重叠冗余铜线段"
                                f"（重叠长度 {ov:.2f} mm），请清理多余叠线保持单一路径。"
                            ),
                            details={
                                "subrule": "overlapping_duplicate_trace",
                                "overlap_mm": _r4(ov),
                            },
                        )
                    )
                    break

        # Build planar topological graph (splitting segments at mid-segment T-junctions
        # and merging points that fall inside the same pad or via).
        pad_index = STRtree(pad_geoms) if len(pad_geoms) > 16 else None
        via_index = None
        via_radius = 0.0
        if len(net_vias) > 16:
            via_index = STRtree([Point(v.x_mm, v.y_mm) for v in net_vias])
            via_radius = max(0.5 * max(v.pad_mm, v.drill_mm, 0.3) + 0.08 for v in net_vias)

        def _canonical_node(
            pt: tuple[float, float],
            _pad_geoms: list[Any] = pad_geoms,
            _net_pads: list[Pad] = net_pads,
            _net_vias: list[Via] = net_vias,
            _pads=pad_index, _vias=via_index, _radius=via_radius,
        ) -> tuple[str, float, float]:
            p_obj = Point(pt)
            # Preserve the original first-match order, even for coincident lands.
            for idx_p in (sorted(_pads.query(p_obj)) if _pads else range(len(_pad_geoms))):
                if _pad_geoms[idx_p].covers(p_obj):
                    return (
                        f"pad_{idx_p}",
                        round(_net_pads[idx_p].x_mm, 3),
                        round(_net_pads[idx_p].y_mm, 3),
                    )
            for idx_v in (
                sorted(_vias.query(p_obj, predicate="dwithin", distance=_radius + 1e-12))
                if _vias else range(len(_net_vias))
            ):
                v = _net_vias[idx_v]
                if (
                    math.hypot(pt[0] - v.x_mm, pt[1] - v.y_mm)
                    <= 0.5 * max(v.pad_mm, v.drill_mm, 0.3) + 0.08
                ):
                    return (f"via_{idx_v}", round(v.x_mm, 3), round(v.y_mm, 3))
            rk = _pt_key(pt)
            return ("pt", rk[0], rk[1])

        # Collect all split parameters along each segment where other endpoints touch it
        # (exclude internal tessellation vertices of a single circular arc to prevent fake cuts).
        arc_vert_meta: dict[tuple[float, float], list[tuple[bool, int | None]]] = defaultdict(list)
        for s in segs:
            arc_vert_meta[_pt_key(s.start_mm)].append((s.is_arc, s.arc_id))
            arc_vert_meta[_pt_key(s.end_mm)].append((s.is_arc, s.arc_id))
        internal_arc_keys = {
            k
            for k, meta in arc_vert_meta.items()
            if len(meta) == 2
            and all(is_a and aid is not None for is_a, aid in meta)
            and meta[0][1] == meta[1][1]
        }
        all_endpoints = [
            pt
            for s in segs
            for pt in (s.start_mm, s.end_mm)
            if _pt_key(pt) not in internal_arc_keys
        ]
        nearby = defaultdict(list)
        if all_endpoints:
            radii = [0.5 * seg.width_mm + 0.03 for seg in segs]
            points = shapely.points(all_endpoints)
            for ei, si in tree.query(points, predicate="dwithin", distance=max(radii)).T:
                nearby[int(si)].append(int(ei))
        edges: list[
            tuple[tuple[str, float, float], tuple[str, float, float], float, tuple[float, float]]
        ] = []
        for idx, seg in enumerate(segs):
            slen = _seg_len(seg)
            ux = (seg.end_mm[0] - seg.start_mm[0]) / slen
            uy = (seg.end_mm[1] - seg.start_mm[1]) / slen
            cuts: list[float] = [0.0, slen]
            for ei in nearby[idx]:
                ep = all_endpoints[ei]
                if lines[idx].distance(points[ei]) <= radii[idx]:
                    proj = (ep[0] - seg.start_mm[0]) * ux + (ep[1] - seg.start_mm[1]) * uy
                    if 0.04 < proj < slen - 0.04:
                        cuts.append(proj)
            cuts.sort()
            dedup_cuts: list[float] = [cuts[0]]
            for c in cuts[1:]:
                if c - dedup_cuts[-1] > 0.03:
                    dedup_cuts.append(c)
            for k in range(len(dedup_cuts) - 1):
                t0, t1 = dedup_cuts[k], dedup_cuts[k + 1]
                pa = (seg.start_mm[0] + t0 * ux, seg.start_mm[1] + t0 * uy)
                pb = (seg.start_mm[0] + t1 * ux, seg.start_mm[1] + t1 * uy)
                na = _canonical_node(pa)
                nb = _canonical_node(pb)
                if na == nb:
                    continue
                edges.append((na, nb, t1 - t0, (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))))

        if not edges:
            continue

        # (B) Cycle detection via shortest alternative path (finds minimal local loop perimeter!)
        adj_g: dict[tuple[str, float, float], list[tuple[tuple[str, float, float], float, int]]] = (
            defaultdict(list)
        )
        for e_idx, (na, nb, elen, _) in enumerate(edges):
            adj_g[na].append((nb, elen, e_idx))
            adj_g[nb].append((na, elen, e_idx))

        # Quick cycle rank check per connected component: E - V + C > 0
        seen_nodes: set[tuple[str, float, float]] = set()
        for start_node in adj_g:
            if start_node in seen_nodes:
                continue
            comp_nodes: set[tuple[str, float, float]] = set()
            comp_edges: set[int] = set()
            st = [start_node]
            while st:
                u = st.pop()
                if u in comp_nodes:
                    continue
                comp_nodes.add(u)
                seen_nodes.add(u)
                for nxt, _, e_idx in adj_g[u]:
                    comp_edges.add(e_idx)
                    if nxt not in comp_nodes:
                        st.append(nxt)
            if len(comp_edges) >= len(comp_nodes) and not found_overlap:
                # Find shortest cycle perimeter in this component
                best_loop_len = 1e18
                best_mid: tuple[float, float] = (start_node[1], start_node[2])
                for e_idx in sorted(comp_edges):
                    na, nb, elen, emid = edges[e_idx]
                    # Dijkstra from na to nb skipping e_idx
                    dmap: dict[tuple[str, float, float], float] = {na: 0.0}
                    pq_c: list[tuple[float, tuple[str, float, float]]] = [(0.0, na)]
                    while pq_c:
                        d_u, u = heapq.heappop(pq_c)
                        if d_u > best_loop_len:
                            break
                        if u == nb:
                            if d_u + elen < best_loop_len:
                                best_loop_len = d_u + elen
                                best_mid = emid
                            break
                        for nxt, w_e, idx2 in adj_g[u]:
                            if idx2 == e_idx:
                                continue
                            nd = d_u + w_e
                            if nd + 1e-9 < dmap.get(nxt, 1e18):
                                dmap[nxt] = nd
                                heapq.heappush(pq_c, (nd, nxt))
                if is_hs or best_loop_len <= max_local_loop_perimeter_mm:
                    findings.append(
                        DiffGeometryFinding(
                            rule_id=SI_SAME_NET_REDUNDANT_LOOP,
                            severity=sev,
                            blocking=blk,
                            layer=layer,
                            net=net_name,
                            nets=(net_name,),
                            at_mm=best_mid,
                            measured=best_loop_len,
                            limit=0.0,
                            unit="mm",
                            message=(
                                f"同网走线闭合冗余环路：{net_name} 在 {layer} 层存在并联闭合自环"
                                f"（环路周长 {best_loop_len:.2f} mm），"
                                "会引起多径谐振与涡流干扰，请删减为单一路径。"
                            ),
                            details={
                                "subrule": "same_net_cycle",
                                "loop_perimeter_mm": _r4(best_loop_len),
                            },
                        )
                    )

        # (C) Dangling open T-stub check (branch from degree>=3 junction ending in mid-air)
        has_branch_junction = any(len(inc) >= 3 and node[0] == "pt" for node, inc in adj_g.items())
        if has_branch_junction and not is_ground_like_net(net_name):
            for leaf_node, inc in sorted(adj_g.items()):
                if len(inc) != 1 or leaf_node[0] != "pt":
                    continue
                lx, ly = leaf_node[1], leaf_node[2]
                if any(pg.covers(Point(lx, ly)) for pg in same_pours):
                    continue
                # Walk back along degree-2 chain to the nearest junction
                stub_len = 0.0
                cur_n = leaf_node
                prev_e = -1
                reached_junction = False
                while True:
                    nxts = [(nb, w, ei) for nb, w, ei in adj_g[cur_n] if ei != prev_e]
                    if not nxts:
                        break
                    nb, w, ei = nxts[0]
                    stub_len += w
                    if len(adj_g[nb]) >= 3:
                        reached_junction = True
                        break
                    if len(adj_g[nb]) != 2 or nb[0] != "pt":
                        break
                    cur_n = nb
                    prev_e = ei
                if reached_junction and stub_len >= min_stub_length_mm:
                    findings.append(
                        DiffGeometryFinding(
                            rule_id=SI_SAME_NET_REDUNDANT_LOOP,
                            severity=sev,
                            blocking=blk,
                            layer=layer,
                            net=net_name,
                            nets=(net_name,),
                            at_mm=(lx, ly),
                            measured=stub_len,
                            limit=0.0,
                            unit="mm",
                            message=(
                                f"同网走线悬空分叉残桩：{net_name} 在 {layer} 层 "
                                f"({lx:.2f}, {ly:.2f}) mm 存在长 {stub_len:.2f} mm "
                                "的未连接 T 型悬空残桩，请清理多余分支。"
                            ),
                            details={
                                "subrule": "dangling_t_stub",
                                "stub_length_mm": _r4(stub_len),
                            },
                        )
                    )
    return findings


# ---------------------------------------------------------------------------
# Rule 10: SI_PAD_BLOAT_WITHOUT_TAPER
# ---------------------------------------------------------------------------
def _check_pad_bloat_without_taper(
    board: BoardGeometry,
    *,
    width_to_pad_ratio: float = 1.25,
    min_bloated_width_mm: float = 0.45,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Flag blindly widened traces overhanging/off-center on smaller SMD pads without taper."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    findings: list[DiffGeometryFinding] = []
    smd_pads = [
        p
        for p in board.pads
        if p.net
        and not p.is_placeholder
        and p.drill_mm <= 0.0
        and p.width_mm > 0.05
        and p.height_mm > 0.05
        and (net_filter is None or p.net in net_filter)
    ]
    if not smd_pads:
        return []

    polys_by_net_layer: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for poly in board.polygons:
        if poly.net:
            pgeom = local_ctx.copper_poly_geom(poly)
            if pgeom is not None:
                polys_by_net_layer[(poly.net, poly.layer)].append(pgeom)

    traces_by_net: dict[str, list[TraceSegment]] = defaultdict(list)
    for t in board.traces:
        if (
            t.net
            and float(t.width_mm) >= min_bloated_width_mm - 1e-6
            and _seg_len(t) > 0.05
            and (net_filter is None or t.net in net_filter)
        ):
            traces_by_net[t.net].append(t)

    seen_pad_keys: set[tuple[str, str, str]] = set()
    for pad in smd_pads:
        p_rect = local_ctx.pad_geom(pad)
        mrr = p_rect.minimum_rotated_rectangle
        if isinstance(mrr, Polygon) and len(mrr.exterior.coords) >= 4:
            mc = list(mrr.exterior.coords)
            e0 = math.hypot(mc[1][0] - mc[0][0], mc[1][1] - mc[0][1])
            e1 = math.hypot(mc[2][0] - mc[1][0], mc[2][1] - mc[1][1])
            pad_min = max(min(e0, e1), 0.05)
        else:
            pad_min = min(float(pad.width_mm), float(pad.height_mm))
        w_limit = width_to_pad_ratio * pad_min
        candidates = traces_by_net.get(pad.net, [])
        if not candidates:
            continue

        for seg in candidates:
            if float(seg.width_mm) <= w_limit + 1e-6:
                continue
            if not _pad_on_layer(pad, seg.layer):
                continue
            sline = LineString([seg.start_mm, seg.end_mm])
            if float(sline.distance(p_rect)) > 0.5 * seg.width_mm + 1e-3:
                continue

            # Exempt if wrapped inside a geometric copper pour / teardrop polygon on same net+layer
            same_pours = [
                pg
                for (pn, pl), pgs in polys_by_net_layer.items()
                if pn == pad.net and _layers_match(pl, seg.layer)
                for pg in pgs
            ]
            if any(pg.buffer(0.02).covers(p_rect) for pg in same_pours):
                continue

            slen = _seg_len(seg)
            # Orient endpoint landing on/nearest to pad
            d_s = math.hypot(seg.start_mm[0] - pad.x_mm, seg.start_mm[1] - pad.y_mm)
            d_e = math.hypot(seg.end_mm[0] - pad.x_mm, seg.end_mm[1] - pad.y_mm)
            if d_s <= d_e:
                ep = seg.start_mm
                ux = (seg.start_mm[0] - seg.end_mm[0]) / slen
                uy = (seg.start_mm[1] - seg.end_mm[1]) / slen
            else:
                ep = seg.end_mm
                ux = (seg.end_mm[0] - seg.start_mm[0]) / slen
                uy = (seg.end_mm[1] - seg.start_mm[1]) / slen
            nx, ny = -uy, ux

            lateral_offset = abs((ep[0] - pad.x_mm) * nx + (ep[1] - pad.y_mm) * ny)
            if pad.copper_polygons and not p_rect.is_empty:
                rc = shapely.get_coordinates(p_rect)
                dx_c = rc[:, 0] - pad.x_mm
                dy_c = rc[:, 1] - pad.y_mm
                pad_half_perp = float(abs(dx_c * nx + dy_c * ny).max())
                pad_half_para = float(abs(dx_c * ux + dy_c * uy).max())
            else:
                pad_half_perp = 0.5 * float(pad.width_mm) * abs(nx) + 0.5 * float(
                    pad.height_mm
                ) * abs(ny)
                pad_half_para = 0.5 * float(pad.width_mm) * abs(ux) + 0.5 * float(
                    pad.height_mm
                ) * abs(uy)
            para_pos = (ep[0] - pad.x_mm) * ux + (ep[1] - pad.y_mm) * uy

            half_w = 0.5 * float(seg.width_mm)
            perp_overhang = (lateral_offset + half_w) - pad_half_perp
            cap_overhang = (para_pos + half_w) - pad_half_para
            overhang_mm = max(perp_overhang, cap_overhang)
            off_center = lateral_offset > 0.15 * pad_min

            if overhang_mm <= 0.015 and not off_center:
                continue

            pkey = (pad.refdes, str(pad.pin), seg.layer)
            if pkey in seen_pad_keys:
                continue
            seen_pad_keys.add(pkey)

            pad_lbl = (
                f"{pad.refdes}.{pad.pin}" if (pad.refdes and pad.pin) else (pad.refdes or pad.net)
            )
            findings.append(
                DiffGeometryFinding(
                    rule_id=SI_PAD_BLOAT_WITHOUT_TAPER,
                    severity="warning",
                    blocking=False,
                    layer=seg.layer,
                    net=pad.net,
                    nets=(pad.net,),
                    refdes=pad.refdes or None,
                    at_mm=(pad.x_mm, pad.y_mm),
                    start_mm=seg.start_mm,
                    end_mm=seg.end_mm,
                    measured=seg.width_mm,
                    limit=w_limit,
                    unit="mm",
                    message=(
                        f"粗走线直接压小焊盘未做渐变：{pad.net} ({seg.layer}) "
                        f"线宽 {seg.width_mm:.3f} mm 接入小贴片焊盘 {pad_lbl} "
                        f"({pad.width_mm:.2f}×{pad.height_mm:.2f} mm)，"
                        f"铜皮外溢 {max(0.0, overhang_mm):.3f} mm（偏心 {lateral_offset:.3f} mm）；"
                        f"应改用几何渐变铜皮或锥形泪滴过渡。"
                    ),
                    details={
                        "pad_refdes": pad.refdes,
                        "pad_pin": pad.pin,
                        "pad_width_mm": _r4(pad.width_mm),
                        "pad_height_mm": _r4(pad.height_mm),
                        "trace_width_mm": _r4(seg.width_mm),
                        "max_untapered_width_mm": _r4(w_limit),
                        "overhang_mm": _r4(max(0.0, overhang_mm)),
                        "lateral_offset_mm": _r4(lateral_offset),
                    },
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Rule 11: SI_RETURN_GROUND_CROWDING
# ---------------------------------------------------------------------------
def _check_return_ground_crowding(
    board: BoardGeometry,
    pairs: Sequence[tuple[str, str, str]],
    *,
    min_return_ground_mm: float = 0.45,
    return_ground_width_ratio: float = 2.0,
    net_filter: set[str] | None,
    ctx: _DiffGeometryContext | None = None,
) -> list[DiffGeometryFinding]:
    """Flag high-speed/meander traces hugging foreign component pads (< max(2*W, 0.45 mm))."""
    local_ctx = ctx if ctx is not None else _DiffGeometryContext()
    fast_nets = _fast_and_paired_nets(board, pairs)
    mates = {a: b for _, p, q in pairs for a, b in ((p, q), (q, p))}
    pair_of = {n: pair for pair, p, q in pairs for n in (p, q)}

    hs_traces = [
        t
        for t in board.traces
        if t.net
        and _seg_len(t) > 1e-6
        and (t.is_arc or _seg_len(t) > 0.08)
        and (net_filter is None or t.net in net_filter)
        and _is_hs_data_net(t.net, board, fast_nets)
    ]
    if not hs_traces:
        return []

    # Components connected to a net (or its differential mate) are its own endpoint/series parts,
    # NOT foreign neighboring components.
    refs_by_net: dict[str, set[str]] = defaultdict(set)
    valid_pads = [p for p in board.pads if not p.is_placeholder and p.refdes]
    for p in valid_pads:
        if p.net:
            refs_by_net[p.net].add(p.refdes)

    if not valid_pads:
        return []

    trees_by_layer = {}

    best: dict[tuple[str, str, str], DiffGeometryFinding] = {}
    for seg in hs_traces:
        own_refs = set(refs_by_net.get(seg.net, ()))
        mate = mates.get(seg.net)
        if mate:
            own_refs |= refs_by_net.get(mate, set())

        req_clear = max(return_ground_width_ratio * float(seg.width_mm), min_return_ground_mm)
        sline = LineString([seg.start_mm, seg.end_mm])
        search_d = req_clear + 0.5 * float(seg.width_mm)

        if seg.layer not in trees_by_layer:
            geoms = [local_ctx.pad_geom(p, seg.layer) for p in valid_pads]
            trees_by_layer[seg.layer] = (geoms, STRtree(geoms))
        pad_geoms, pad_tree = trees_by_layer[seg.layer]
        for pidx in pad_tree.query(sline, predicate="dwithin", distance=search_d):
            pad = valid_pads[int(pidx)]
            if pad.refdes in own_refs:
                continue
            if not _pad_on_layer(pad, seg.layer):
                continue
            pgeom = pad_geoms[int(pidx)]
            clearance = max(0.0, float(sline.distance(pgeom)) - 0.5 * float(seg.width_mm))
            if clearance >= req_clear - 1e-4:
                continue

            key = (seg.net, pad.refdes, seg.layer)
            prev = best.get(key)
            if prev is not None and prev.measured is not None and prev.measured <= clearance:
                continue

            nearest = shapely.shortest_line(sline, pgeom)
            at_pt = (
                (float(nearest.coords[0][0]), float(nearest.coords[0][1]))
                if not nearest.is_empty
                else _seg_mid(seg)
            )
            best[key] = DiffGeometryFinding(
                rule_id=SI_RETURN_GROUND_CROWDING,
                severity="warning",
                blocking=False,
                layer=seg.layer,
                net=seg.net,
                nets=(seg.net,),
                pair=pair_of.get(seg.net),
                refdes=pad.refdes,
                at_mm=at_pt,
                start_mm=seg.start_mm,
                end_mm=seg.end_mm,
                measured=clearance,
                limit=req_clear,
                unit="mm",
                message=(
                    f"共面回流地空间被挤断：高速走线 {seg.net} 在 {seg.layer} 层紧贴邻近器件 "
                    f"{pad.refdes}.{pad.pin} 焊盘"
                    f"（净距 {clearance:.3f} mm < 要求 {req_clear:.3f} mm），"
                    f"请外移走线/绕线以保留完整回流地通道。"
                ),
                details={
                    "foreign_refdes": pad.refdes,
                    "foreign_pin": pad.pin,
                    "foreign_net": pad.net,
                    "clearance_mm": _r4(clearance),
                    "required_clearance_mm": _r4(req_clear),
                    "trace_width_mm": _r4(seg.width_mm),
                },
            )

    return sorted(
        best.values(),
        key=lambda f: (f.layer or "", f.net or "", f.refdes or "", f.measured or 0.0),
    )


def evaluate_diff_geometry_rules(
    board: BoardGeometry,
    *,
    xtal_clearance_mm: float = 1.5,
    width_rel_tol: float = 0.10,
    width_abs_tol_mm: float = 0.02,
    pad_exempt_mm: float = 1.5,
    gap_dev_ratio: float = 0.50,
    min_gap_span_mm: float = 1.0,
    max_phase_bump_span_mm: float = 4.5,
    meander_spacing_ratio: float | None = None,
    require_arc_meander: bool = False,
    hs_spacing_ratio: float = 3.0,
    min_hs_overlap_mm: float = 1.0,
    xtalk_threshold_pct: float = 3.0,
    min_pwr_trace_width_mm: float = 0.30,
    max_pwr_neckdown_mm: float = 1.2,
    small_smd_pad_max_width_mm: float = 0.45,
    min_return_ground_mm: float = 0.45,
    pairs: Sequence[tuple[str, str, str]] | None = None,
    nets: Sequence[str] | None = None,
    rules: Sequence[str] | None = None,
) -> DiffGeometryReport:
    """Run all physics-based SI, ESD, crystal & differential geometry rules on ``board``."""
    active_rules = set(rules) if rules is not None else set(DIFF_GEOMETRY_RULE_IDS)
    net_filter = set(nets) if nets is not None else None
    explicit_pairs = pairs is not None
    resolved_pairs = (
        [(str(name), str(pos), str(neg)) for name, pos, neg in pairs]
        if pairs is not None
        else _detect_all_diff_pairs(board)
    )
    effective_meander_ratio = (
        3.0 if meander_spacing_ratio is None else float(meander_spacing_ratio)
    )
    fast_nets = _fast_and_paired_nets(board, resolved_pairs)
    layer_geom: dict[str, LayerTransmissionGeometry] = {}
    geom_ctx = _DiffGeometryContext()

    all_findings: list[DiffGeometryFinding] = []
    xtal_comps: tuple[str, ...] = ()
    xtal_nets: tuple[str, ...] = ()
    esd_pairs = (
        tuple(detect_flow_through_esd_pairs(board))
        if SI_ESD_BYPASS_TRACE in active_rules
        else ()
    )

    if SI_DIFF_WIDTH_UNIFORMITY in active_rules:
        all_findings.extend(
            _check_diff_width_uniformity(
                board,
                resolved_pairs,
                layer_geom,
                width_rel_tol=width_rel_tol,
                width_abs_tol_mm=width_abs_tol_mm,
                pad_exempt_mm=pad_exempt_mm,
                net_filter=net_filter,
            )
        )

    meander_findings: list[DiffGeometryFinding] = []
    if SI_MEANDER_GEOMETRY in active_rules or SI_DIFF_GAP_UNIFORMITY in active_rules:
        meander_findings = _check_meander_geometry(
            board,
            resolved_pairs,
            layer_geom,
            meander_spacing_ratio=effective_meander_ratio,
            require_arc_meander=require_arc_meander,
            pad_exempt_mm=pad_exempt_mm,
            net_filter=net_filter,
            explicit_scope=explicit_pairs,
        )
    if SI_MEANDER_GEOMETRY in active_rules:
        all_findings.extend(meander_findings)

    if SI_DIFF_GAP_UNIFORMITY in active_rules:
        all_findings.extend(
            _check_diff_gap_uniformity(
                board,
                resolved_pairs,
                layer_geom,
                gap_dev_ratio=gap_dev_ratio,
                min_gap_span_mm=min_gap_span_mm,
                pad_exempt_mm=pad_exempt_mm,
                net_filter=net_filter,
                max_phase_bump_span_mm=max_phase_bump_span_mm,
                width_rel_tol=width_rel_tol,
                width_abs_tol_mm=width_abs_tol_mm,
                meander_findings=meander_findings,
            )
        )

    if SI_DIFF_ASYMMETRIC_FANOUT in active_rules:
        all_findings.extend(
            _check_diff_asymmetric_fanout(
                board,
                resolved_pairs,
                pad_exempt_mm=pad_exempt_mm,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_XTAL_PROXIMITY in active_rules:
        xtal_f, xtal_comps, xtal_nets = _check_xtal_proximity(
            board,
            fast_nets,
            xtal_clearance_mm=xtal_clearance_mm,
            net_filter=net_filter,
        )
        all_findings.extend(xtal_f)
    elif SI_XTAL_BODY_KEEPOUT in active_rules:
        raw_xc, raw_xn = _collect_xtal_sources(board)
        xtal_comps = tuple(sorted(ref for ref, _, _ in raw_xc))
        xtal_nets = tuple(sorted(raw_xn))

    if SI_XTAL_BODY_KEEPOUT in active_rules:
        all_findings.extend(
            _check_xtal_body_keepout(
                board,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_ESD_BYPASS_TRACE in active_rules:
        all_findings.extend(
            _check_esd_bypass_trace(
                board,
                esd_pairs,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_PWR_THIN_FEED in active_rules:
        all_findings.extend(
            _check_pwr_thin_feed(
                board,
                min_pwr_trace_width_mm=min_pwr_trace_width_mm,
                max_pwr_neckdown_mm=max_pwr_neckdown_mm,
                small_smd_pad_max_width_mm=small_smd_pad_max_width_mm,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_TRACE_RIGHT_OR_ACUTE_ANGLE in active_rules:
        all_findings.extend(
            _check_trace_right_or_acute_angle(
                board,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_SAME_NET_REDUNDANT_LOOP in active_rules:
        all_findings.extend(
            _check_same_net_redundant_loop(
                board,
                fast_nets,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_PAD_BLOAT_WITHOUT_TAPER in active_rules:
        all_findings.extend(
            _check_pad_bloat_without_taper(
                board,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_RETURN_GROUND_CROWDING in active_rules:
        all_findings.extend(
            _check_return_ground_crowding(
                board,
                resolved_pairs,
                min_return_ground_mm=min_return_ground_mm,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    if SI_HS_PATH_XTALK in active_rules:
        all_findings.extend(
            _check_hs_path_xtalk(
                board,
                resolved_pairs,
                hs_spacing_ratio=hs_spacing_ratio,
                min_hs_overlap_mm=min_hs_overlap_mm,
                xtalk_threshold_pct=xtalk_threshold_pct,
                net_filter=net_filter,
                ctx=geom_ctx,
            )
        )

    # Sort errors/blocking first, then by rule_id and net for deterministic output
    all_findings.sort(
        key=lambda f: (
            0 if f.blocking else 1,
            0 if f.severity == "error" else 1,
            f.rule_id,
            f.layer or "",
            f.net or "",
            f.refdes or "",
        )
    )

    return DiffGeometryReport(
        findings=tuple(all_findings),
        pairs_checked=len(resolved_pairs),
        xtal_components=xtal_comps,
        xtal_nets=xtal_nets,
        esd_pin_pairs=esd_pairs,
    )

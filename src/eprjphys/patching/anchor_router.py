"""Generalized Anchor-Node & Trunk/Branch Span Constrained Router.

Enables LLMs and engineers to place components, drop sparse ``AnchorNode`` waypoints
(portals, branch junctions, via-pair layer transitions), and declare typed
``SpanSpec`` intervals (``trunk`` | ``branch`` | ``fanout``), while EprjPhys
deterministically routes between anchors under physics, impedance, SI, and DRC
constraints:

- Differential pairs: USB 2.0, USB 3.0 TX/RX, PCIe, HDMI, MIPI, Ethernet, LVDS.
- Single-ended / debug / multi-bit bus groups: SWD, JTAG, SPI/QSPI, DDR DQ/DQS/CA.
- Canonical ``AdditivePatch(kind=PatchKind.ROUTE_ANCHOR_SPAN)`` output only
  (strictly private capability consolidation — zero ``gateway_ops`` coupling).
"""

from __future__ import annotations

import copy
import dataclasses
import heapq
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import shapely as shp
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.interface_profiles import PROFILES, match_interface_profile
from eprjphys.core.ir import BoardGeometry, Pad, Point2D, Via
from eprjphys.core.net_classification import are_same_assigned_net
from eprjphys.patching.anchor_geometry import (
    _compute_diff_impedance,
    _grid_dimension,
    _is_repourable_gnd_polygon,
    _solve_diff_width,
)
from eprjphys.patching.anchor_landings import span_layer as resolve_span_layer
from eprjphys.patching.corridor import Feature, Scene, _on_layer, _region
from eprjphys.patching.meander_planner import (
    MeanderConfig,
    plan_esd_and_crystal_fixes,
    plan_multi_pair_meanders,
)
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import (
    DEFAULT_VIA_DRILL_MM,
    DEFAULT_VIA_PAD_MM,
    apply_patches_to_geometry,
)
from eprjphys.solvers.diff_geometry_rules import (
    EsdPinPair,
    detect_flow_through_esd_pairs,
    evaluate_diff_geometry_rules,
    with_declared_pairs,
)
from eprjphys.solvers.impedance import (
    detect_differential_pairs,
    infer_target_diff_impedance_ohm,
    microstrip_z0_ohm,
    stripline_z0_ohm,
    suggest_se_width_mm,
)
from eprjphys.solvers.impedance import (
    resolve_layer_transmission_geometry as _resolve_layer_transmission_geometry,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

AnchorKind = Literal["portal", "junction", "via_pair"]
SpanRole = Literal["trunk", "branch", "fanout"]
CornerStyle = Literal["arc", "45deg"]
MatchScope = Literal["path_cumulative", "per_span"]

_EPS = 1.0e-9
_DIRS_8: tuple[tuple[int, int], ...] = (
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
    (-1, -1),
    (0, -1),
    (1, -1),
)
_DIR_COSTS: tuple[float, ...] = tuple(math.hypot(dx, dy) for dx, dy in _DIRS_8)


def _r4(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    out = round(float(val), 4)
    return 0.0 if out == 0.0 else out


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AnchorNode:
    """Sparse routing waypoint: corridor portal, trunk/branch junction, or via pair."""

    node_id: str
    x_mm: float
    y_mm: float
    layer: str
    kind: AnchorKind = "portal"
    heading_deg: float | None = None
    via_to_layer: str | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "node_id": self.node_id,
            "x_mm": _r4(self.x_mm),
            "y_mm": _r4(self.y_mm),
            "layer": self.layer,
            "kind": self.kind,
        }
        if self.heading_deg is not None:
            out["heading_deg"] = round(float(self.heading_deg), 2)
        if self.via_to_layer:
            out["via_to_layer"] = self.via_to_layer
        return out


@dataclass(frozen=True, slots=True)
class SpanConstraint:
    """Physics, geometry, and length-matching policy for one span."""

    target_impedance_ohm: float | None = None
    width_mm: float | None = None
    gap_mm: float | None = None
    clearance_mm: float | None = None
    corner_style: CornerStyle = "arc"
    tune_allowed: bool = True
    lock: bool = True
    profile: str | None = None
    coplanar_gap_mm: float | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "corner_style": self.corner_style,
            "tune_allowed": self.tune_allowed,
            "lock": self.lock,
        }
        if self.target_impedance_ohm is not None:
            out["target_impedance_ohm"] = round(float(self.target_impedance_ohm), 2)
        if self.width_mm is not None:
            out["width_mm"] = _r4(self.width_mm)
        if self.gap_mm is not None:
            out["gap_mm"] = _r4(self.gap_mm)
        if self.clearance_mm is not None:
            out["clearance_mm"] = _r4(self.clearance_mm)
        if self.coplanar_gap_mm is not None:
            out["coplanar_gap_mm"] = self.coplanar_gap_mm
        if self.profile:
            out["profile"] = self.profile
        return out


@dataclass(frozen=True, slots=True)
class SpanSpec:
    """Typed trunk, branch, or fanout interval between two endpoints through anchors."""

    span_id: str
    role: SpanRole = "trunk"
    start_endpoint: str | tuple[float, float] = ""
    end_endpoint: str | tuple[float, float] = ""
    via_anchors: tuple[str, ...] = ()
    pair: str | None = None
    nets: tuple[str, ...] = ()
    constraints: SpanConstraint = field(default_factory=SpanConstraint)


@dataclass(frozen=True, slots=True)
class AnchorRouteConfig:
    """Top-level configuration for ``plan_anchor_routes(board, config)``."""

    anchors: tuple[AnchorNode, ...] = ()
    spans: tuple[SpanSpec, ...] = ()
    pair: str | None = None
    nets: tuple[str, ...] = ()
    match_scope: MatchScope = "path_cumulative"
    style: CornerStyle = "arc"
    spacing_ratio: float = 3.5
    min_amplitude_mm: float = 0.127
    acceptable_tolerance_mm: float = 0.254
    relocate_gnd_vias: bool = True
    allow_via_between_pads: bool = True
    avoid_nodes_mm: tuple[tuple[float, float, float], ...] = ()
    include_esd_crystal_fixes: bool = False
    extra_keepouts_mm: tuple[tuple[float, float, float], ...] = ()
    search_budget: int = 8
    impedance_tolerance_pct: float = 10.0

    def __post_init__(self) -> None:
        if type(self.search_budget) is not int or not 1 <= self.search_budget <= 24:
            raise ValueError("search_budget must be an integer in [1, 24]")
        if not 0 < self.impedance_tolerance_pct < 100:
            raise ValueError("impedance_tolerance_pct must be between 0 and 100")
        if len({s.span_id for s in self.spans}) != len(self.spans):
            raise ValueError("Duplicate span_id")
        if len({a.node_id for a in self.anchors}) != len(self.anchors):
            raise ValueError("Duplicate node_id")


@dataclass(frozen=True, slots=True)
class BottleneckGradient:
    """Quantitative geometric feedback when an anchor corridor is pinched."""

    span_id: str
    at_mm: tuple[float, float]
    throat_width_mm: float
    required_envelope_mm: float
    blocking_features: tuple[dict[str, Any], ...] = ()
    suggested_anchor_shift_mm: tuple[float, float] = (0.0, 0.0)

    def to_compact_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "at_mm": [_r4(self.at_mm[0]), _r4(self.at_mm[1])],
            "throat_width_mm": _r4(self.throat_width_mm),
            "required_envelope_mm": _r4(self.required_envelope_mm),
            "blocking_features": [dict(f) for f in self.blocking_features],
            "suggested_anchor_shift_mm": [
                _r4(self.suggested_anchor_shift_mm[0]),
                _r4(self.suggested_anchor_shift_mm[1]),
            ],
        }


@dataclass(frozen=True, slots=True)
class SpanReport:
    """Per-span routing, impedance, length, and SI outcome."""

    span_id: str
    role: str
    nets: tuple[str, ...]
    layer: str
    status: str  # "routed" | "blocked"
    width_mm: float
    gap_mm: float | None = None
    target_impedance_ohm: float | None = None
    computed_impedance_ohm: float | None = None
    length_mm_by_net: dict[str, float] = field(default_factory=dict)
    bbox_mm: tuple[float, float, float, float] | None = None
    tune_allowed: bool = True
    lock: bool = True
    polarity_crossover: bool = False
    differential: bool = False
    esd_split_refdes: tuple[str, ...] = ()
    vias_added: int = 0
    warnings: tuple[str, ...] = ()
    blocked_reason: str | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "span_id": self.span_id,
            "role": self.role,
            "nets": list(self.nets),
            "layer": self.layer,
            "status": self.status,
            "width_mm": _r4(self.width_mm),
            "tune_allowed": self.tune_allowed,
            "lock": self.lock,
        }
        if self.gap_mm is not None:
            out["gap_mm"] = _r4(self.gap_mm)
        if self.target_impedance_ohm is not None:
            out["target_impedance_ohm"] = round(float(self.target_impedance_ohm), 2)
        if self.computed_impedance_ohm is not None:
            out["computed_impedance_ohm"] = round(float(self.computed_impedance_ohm), 2)
        if self.length_mm_by_net:
            out["length_mm_by_net"] = {k: _r4(v) for k, v in sorted(self.length_mm_by_net.items())}
        if self.bbox_mm is not None:
            out["bbox_mm"] = [_r4(v) for v in self.bbox_mm]
        if self.polarity_crossover:
            out["polarity_crossover"] = True
        if self.esd_split_refdes:
            out["esd_split_refdes"] = list(self.esd_split_refdes)
        if self.vias_added:
            out["vias_added"] = self.vias_added
        if self.warnings:
            out["warnings"] = list(self.warnings)
        if self.blocked_reason:
            out["blocked_reason"] = self.blocked_reason
        return out


@dataclass(frozen=True, slots=True)
class AnchorRoutePlan:
    """Complete deterministic output of ``plan_anchor_routes(board, config)``."""

    status: str  # "planned" | "partial" | "blocked"
    match_scope: MatchScope
    spans: tuple[SpanReport, ...] = ()
    patches: tuple[AdditivePatch, ...] = ()
    bottleneck_gradients: tuple[BottleneckGradient, ...] = ()
    meander_plan: dict[str, Any] | None = None
    rule_check_passed: bool = True
    rule_check_findings: tuple[dict[str, Any], ...] = ()
    diff_pairs: tuple[dict[str, Any], ...] = ()
    equal_groups: tuple[dict[str, Any], ...] = ()
    esd_pin_pairs: tuple[dict[str, Any], ...] = ()
    warnings: tuple[str, ...] = ()
    blocked_reason: str | None = None

    search: dict[str, Any] | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "match_scope": self.match_scope,
            "spans": [s.to_compact_dict() for s in self.spans],
            "rule_check_passed": self.rule_check_passed,
        }
        if self.search is not None:
            out["search"] = self.search
        if self.patches:
            out["patches"] = [p.to_compact_dict() for p in self.patches]
        if self.bottleneck_gradients:
            out["bottleneck_gradients"] = [g.to_compact_dict() for g in self.bottleneck_gradients]
        if self.meander_plan is not None:
            out["meander_plan"] = dict(self.meander_plan)
        if self.rule_check_findings:
            out["rule_check_findings"] = list(self.rule_check_findings)
        if self.diff_pairs:
            out["diff_pairs"] = list(self.diff_pairs)
        if self.equal_groups:
            out["equal_groups"] = list(self.equal_groups)
        if self.esd_pin_pairs:
            out["esd_pin_pairs"] = list(self.esd_pin_pairs)
        if self.warnings:
            out["warnings"] = list(self.warnings)
        if self.blocked_reason:
            out["blocked_reason"] = self.blocked_reason
        return out


# ---------------------------------------------------------------------------
# Dict deserialization helper (for MCP / CLI / JSON callers)
# ---------------------------------------------------------------------------
def _parse_endpoint(raw: Any) -> str | tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return (float(raw[0]), float(raw[1]))
        except (TypeError, ValueError):
            pass
    return str(raw or "").strip()


def _parse_circle_list(raw: Any) -> tuple[tuple[float, float, float], ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[tuple[float, float, float]] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            try:
                x, y, r = float(item[0]), float(item[1]), float(item[2])
            except (TypeError, ValueError):
                continue
            if all(math.isfinite(v) for v in (x, y, r)) and r > 0.0:
                out.append((x, y, r))
    return tuple(out)


def anchor_route_config_from_dict(data: Mapping[str, Any]) -> AnchorRouteConfig:
    """Parse a JSON/dict payload into a typed ``AnchorRouteConfig``."""
    anchors: list[AnchorNode] = []
    for raw_a in data.get("anchors") or ():
        if isinstance(raw_a, AnchorNode):
            anchors.append(raw_a)
        elif isinstance(raw_a, Mapping):
            kind_raw = str(raw_a.get("kind") or "portal").strip().lower()
            kind: AnchorKind = (
                kind_raw if kind_raw in ("portal", "junction", "via_pair") else "portal"  # type: ignore[assignment]
            )
            heading_raw = raw_a.get("heading_deg")
            anchors.append(
                AnchorNode(
                    node_id=str(raw_a.get("node_id") or "").strip(),
                    x_mm=float(raw_a.get("x_mm", 0.0)),
                    y_mm=float(raw_a.get("y_mm", 0.0)),
                    layer=str(raw_a.get("layer") or "TopLayer").strip(),
                    kind=kind,
                    heading_deg=float(heading_raw) if heading_raw is not None else None,
                    via_to_layer=(
                        str(raw_a["via_to_layer"]).strip() if raw_a.get("via_to_layer") else None
                    ),
                )
            )

    default_style_raw = str(data.get("style") or "arc").strip().lower()
    default_style: CornerStyle = "45deg" if default_style_raw == "45deg" else "arc"

    spans: list[SpanSpec] = []
    for idx, raw_s in enumerate(data.get("spans") or ()):
        if isinstance(raw_s, SpanSpec):
            spans.append(raw_s)
        elif isinstance(raw_s, Mapping):
            role_raw = str(raw_s.get("role") or "trunk").strip().lower()
            role: SpanRole = (
                role_raw if role_raw in ("trunk", "branch", "fanout") else "trunk"  # type: ignore[assignment]
            )
            raw_c = raw_s.get("constraints")
            if isinstance(raw_c, SpanConstraint):
                constraints = raw_c
            elif isinstance(raw_c, Mapping):
                c_style_raw = str(raw_c.get("corner_style") or default_style).strip().lower()
                c_style: CornerStyle = "45deg" if c_style_raw == "45deg" else "arc"
                constraints = SpanConstraint(
                    target_impedance_ohm=(
                        float(raw_c["target_impedance_ohm"])
                        if raw_c.get("target_impedance_ohm") is not None
                        else None
                    ),
                    coplanar_gap_mm=float(raw_c["coplanar_gap_mm"])
                    if raw_c.get("coplanar_gap_mm") is not None
                    else None,
                    width_mm=(
                        float(raw_c["width_mm"]) if raw_c.get("width_mm") is not None else None
                    ),
                    gap_mm=(float(raw_c["gap_mm"]) if raw_c.get("gap_mm") is not None else None),
                    clearance_mm=(
                        float(raw_c["clearance_mm"])
                        if raw_c.get("clearance_mm") is not None
                        else None
                    ),
                    corner_style=c_style,
                    tune_allowed=bool(raw_c.get("tune_allowed", True)),
                    lock=bool(raw_c.get("lock", True)),
                    profile=str(raw_c["profile"]).strip() if raw_c.get("profile") else None,
                )
            else:
                constraints = SpanConstraint(corner_style=default_style)
            spans.append(
                SpanSpec(
                    span_id=str(raw_s.get("span_id") or f"span_{idx + 1}").strip(),
                    role=role,
                    start_endpoint=_parse_endpoint(raw_s.get("start_endpoint")),
                    end_endpoint=_parse_endpoint(raw_s.get("end_endpoint")),
                    via_anchors=tuple(
                        str(a).strip() for a in (raw_s.get("via_anchors") or ()) if str(a).strip()
                    ),
                    pair=str(raw_s["pair"]).strip() if raw_s.get("pair") else None,
                    nets=tuple(str(n).strip() for n in (raw_s.get("nets") or ()) if str(n).strip()),
                    constraints=constraints,
                )
            )

    scope_raw = str(data.get("match_scope") or "path_cumulative").strip().lower()
    match_scope: MatchScope = "per_span" if scope_raw == "per_span" else "path_cumulative"

    return AnchorRouteConfig(
        search_budget=data.get("search_budget", 8),
        impedance_tolerance_pct=float(data.get("impedance_tolerance_pct", 10)),
        anchors=tuple(anchors),
        spans=tuple(spans),
        pair=str(data["pair"]).strip() if data.get("pair") else None,
        nets=tuple(str(n).strip() for n in (data.get("nets") or ()) if str(n).strip()),
        match_scope=match_scope,
        style=default_style,
        spacing_ratio=float(data.get("spacing_ratio", 3.5)),
        min_amplitude_mm=float(data.get("min_amplitude_mm", 0.127)),
        acceptable_tolerance_mm=float(data.get("acceptable_tolerance_mm", 0.254)),
        relocate_gnd_vias=bool(data.get("relocate_gnd_vias", True)),
        allow_via_between_pads=bool(data.get("allow_via_between_pads", True)),
        avoid_nodes_mm=_parse_circle_list(data.get("avoid_nodes_mm")),
        include_esd_crystal_fixes=bool(data.get("include_esd_crystal_fixes", False)),
        extra_keepouts_mm=_parse_circle_list(data.get("extra_keepouts_mm")),
    )


# ---------------------------------------------------------------------------
# Impedance -> (W, S) resolution
# ---------------------------------------------------------------------------
def _compute_se_impedance(geom: Any, width_mm: float) -> float | None:
    try:
        if geom.topology == "stripline" and geom.b_mm is not None:
            z0, _ = stripline_z0_ohm(
                width_mm,
                geom.b_mm,
                geom.t_mm,
                geom.er,
                h1_mm=geom.h1_mm,
                etch_factor=geom.etch_factor,
            )
        else:
            z0, _ = microstrip_z0_ohm(
                width_mm,
                geom.h_mm,
                geom.t_mm,
                geom.er,
                include_soldermask=geom.include_soldermask,
                soldermask_er=geom.soldermask_er,
                soldermask_c1_mm=geom.soldermask_c1_mm,
                soldermask_c2_mm=geom.soldermask_c2_mm,
                etch_factor=geom.etch_factor,
            )
        return float(z0) if math.isfinite(z0) else None
    except ValueError:
        return None


def resolve_span_geometry(
    board: BoardGeometry,
    layer: str,
    *,
    is_diff: bool,
    nets: Sequence[str],
    pair_name: str | None,
    constraints: SpanConstraint,
) -> tuple[float, float | None, float | None, float | None]:
    """Resolve ``(width_mm, gap_mm, target_z_ohm, computed_z_ohm)`` for a span."""
    rules = board.design_rules
    min_w = float(rules.min_trace_width_mm) if rules and rules.min_trace_width_mm else 0.127
    min_clr = float(rules.min_clearance_mm) if rules and rules.min_clearance_mm else 0.127
    geom = _resolve_layer_transmission_geometry(board, layer)

    profile = None
    if constraints.profile:
        profile = PROFILES.get(constraints.profile.strip().lower())
    if profile is None and nets:
        cand = match_interface_profile(net=nets[0])
        if cand is not None and cand.name != "generic":
            profile = cand

    if is_diff:
        pos_net = nets[0] if len(nets) >= 1 else ""
        neg_net = nets[1] if len(nets) >= 2 else ""
        target_z = constraints.target_impedance_ohm
        if target_z is None:
            cls = board.net_class(pos_net) or board.net_class(neg_net)
            if cls is not None:
                target_z = cls.target_zdiff_ohm
        if target_z is None and profile is not None and profile.target_zdiff_ohm is not None:
            target_z = float(profile.target_zdiff_ohm)
        if target_z is None:
            target_z = float(
                infer_target_diff_impedance_ohm(pair_name or pos_net, pos_net, neg_net, board=board)
            )
        gap_mm = (
            float(constraints.gap_mm)
            if constraints.gap_mm is not None and constraints.gap_mm > 0.0
            else max(min_clr, 0.15)
        )
        if constraints.width_mm is not None and constraints.width_mm > 0.0:
            width_mm = float(constraints.width_mm)
        else:
            solved = _solve_diff_width(geom, target_z, gap_mm, constraints.coplanar_gap_mm)
            if solved is None and constraints.gap_mm is None:
                for trial_gap in (0.127, 0.15, 0.20, 0.25, 0.30):
                    if trial_gap < min_clr - 1e-6:
                        continue
                    trial_w = _solve_diff_width(
                        geom, target_z, trial_gap, constraints.coplanar_gap_mm
                    )
                    if trial_w is not None and trial_w >= min_w:
                        solved = trial_w
                        gap_mm = trial_gap
                        break
            width_mm = (
                max(min_w, min(1.5, float(solved))) if solved is not None else max(min_w, 0.20)
            )
        width_mm = _grid_dimension(width_mm, min_w)
        gap_mm = _grid_dimension(gap_mm, min_clr)
        computed_z = _compute_diff_impedance(geom, width_mm, gap_mm, constraints.coplanar_gap_mm)
        return width_mm, gap_mm, target_z, computed_z

    # Single-ended / multi-bit bus
    target_z = constraints.target_impedance_ohm
    if target_z is None and profile is not None and profile.target_z0_ohm:
        target_z = float(profile.target_z0_ohm)
    if constraints.width_mm is not None and constraints.width_mm > 0.0:
        width_mm = float(constraints.width_mm)
    elif target_z is not None:
        solved = suggest_se_width_mm(geom, target_z)
        width_mm = max(min_w, min(1.5, float(solved))) if solved is not None else max(min_w, 0.20)
    else:
        width_mm = max(min_w, 0.20)
    gap_mm = (
        float(constraints.gap_mm)
        if constraints.gap_mm is not None and constraints.gap_mm > 0.0
        else max(min_clr, round(width_mm * 1.5, 4), 0.20)
    )
    width_mm = _grid_dimension(width_mm, min_w)
    computed_z = _compute_se_impedance(geom, width_mm)
    return width_mm, _grid_dimension(gap_mm, min_clr), target_z, computed_z


# ---------------------------------------------------------------------------
# Endpoint & ESD pad resolution
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class _ResolvedDiffEndpoint:
    center_mm: Point2D
    layer: str | None
    pad_p: Pad | None = None
    pad_n: Pad | None = None
    anchor: AnchorNode | None = None
    esd_refdes: str | None = None

    @property
    def pads(self) -> tuple[Pad, ...]:
        return tuple(p for p in (self.pad_p, self.pad_n) if p is not None)


@dataclass(slots=True)
class _ResolvedSeEndpoint:
    center_mm: Point2D
    layer: str | None
    pads_by_net: dict[str, Pad] = field(default_factory=dict)
    anchor: AnchorNode | None = None
    esd_refdes: str | None = None

    @property
    def pads(self) -> tuple[Pad, ...]:
        return tuple(self.pads_by_net.values())


def _all_board_nets(board: BoardGeometry) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for n in board.nets:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    for p in board.pads:
        if p.net and p.net not in seen:
            seen.add(p.net)
            out.append(p.net)
    for t in board.traces:
        if t.net and t.net not in seen:
            seen.add(t.net)
            out.append(t.net)
    return out


def _find_pad_for_pin(board: BoardGeometry, refdes: str, pin: str) -> Pad | None:
    hits = [p for p in board.pads if p.refdes == refdes and str(p.pin) == pin]
    return hits[0] if len(hits) == 1 else None


def _select_esd_pad(
    board: BoardGeometry,
    esd_pair: EsdPinPair,
    toward_pt: Point2D | None,
) -> Pad | None:
    pad_a = _find_pad_for_pin(board, esd_pair.refdes, esd_pair.pin_a)
    pad_b = _find_pad_for_pin(board, esd_pair.refdes, esd_pair.pin_b)
    if pad_a is None:
        return pad_b
    if pad_b is None or toward_pt is None:
        return pad_a
    da = math.hypot(pad_a.x_mm - toward_pt[0], pad_a.y_mm - toward_pt[1])
    db = math.hypot(pad_b.x_mm - toward_pt[0], pad_b.y_mm - toward_pt[1])
    return pad_a if da <= db else pad_b


def _explicit_pair_pads(board: BoardGeometry, endpoint: str) -> tuple[Pad, Pad] | None:
    """Canonical endpoint U1.A6,U1.A7. Resolve polarity from the two actual nets."""
    match = re.fullmatch(r"([^\s.,/|:]+)[.:]([^\s.,/|]+)\s*[,/|]\s*(?:\1\.)?([^\s.,/|]+)", endpoint)
    if not match:
        return None
    ref, first, second = match.groups()
    a = _find_pad_for_pin(board, ref, first)
    b = _find_pad_for_pin(board, ref, second)
    if a is None or b is None or a is b or a.net == b.net:
        return None
    if a.layer != b.layer and not (a.drill_mm or b.drill_mm):
        return None
    return a, b


def _endpoint_problem(board: BoardGeometry, endpoint: Any, pos: str, neg: str) -> str:
    ref = re.split(r"[.:\[]", str(endpoint))[0]
    options = {
        net: sorted(
            {f"{p.refdes}.{p.pin}" for p in board.pads if p.refdes == ref and p.net == net}
        )[:8]
        for net in (pos, neg)
    }
    return (
        f"Unresolved endpoint {endpoint!r}. Use REF or REF.P,REF.N on the same component. "
        f"Available pins: {options}"
    )


def _approx_endpoint_xy(
    board: BoardGeometry,
    endpoint: str | tuple[float, float],
    nets: Sequence[str],
    anchor_map: Mapping[str, AnchorNode],
) -> Point2D | None:
    if isinstance(endpoint, tuple) and len(endpoint) == 2:
        return (float(endpoint[0]), float(endpoint[1]))
    ep_str = str(endpoint).strip()
    if ep_str in anchor_map:
        a = anchor_map[ep_str]
        return (a.x_mm, a.y_mm)
    pins = _explicit_pair_pads(board, ep_str)
    if pins:
        a, b = pins
        return ((a.x_mm + b.x_mm) / 2, (a.y_mm + b.y_mm) / 2)
    if "." in ep_str:
        refdes, pin = ep_str.split(".", 1)
        pad = _find_pad_for_pin(board, refdes.strip(), pin.strip())
        if pad is not None:
            return (pad.x_mm, pad.y_mm)
    net_set = set(nets)
    pads = [p for p in board.pads if p.refdes == ep_str and (not net_set or p.net in net_set)]
    if pads:
        return (
            sum(p.x_mm for p in pads) / len(pads),
            sum(p.y_mm for p in pads) / len(pads),
        )
    return None


def _resolve_diff_endpoint(
    board: BoardGeometry,
    endpoint: str | tuple[float, float],
    pos_net: str,
    neg_net: str,
    anchor_map: Mapping[str, AnchorNode],
    esd_by_ref_net: Mapping[tuple[str, str], EsdPinPair],
    toward_pt: Point2D | None,
) -> _ResolvedDiffEndpoint | None:
    if isinstance(endpoint, tuple) and len(endpoint) == 2:
        return _ResolvedDiffEndpoint(center_mm=(float(endpoint[0]), float(endpoint[1])), layer=None)
    ep_str = str(endpoint).strip()
    if ep_str in anchor_map:
        a = anchor_map[ep_str]
        return _ResolvedDiffEndpoint(center_mm=(a.x_mm, a.y_mm), layer=a.layer, anchor=a)

    pins = _explicit_pair_pads(board, ep_str)
    if pins:
        pp, pn = pins if pins[0].net == pos_net else pins[::-1]
        if pp.net != pos_net or pn.net != neg_net:
            return None
        return _ResolvedDiffEndpoint(
            center_mm=((pp.x_mm + pn.x_mm) / 2, (pp.y_mm + pn.y_mm) / 2),
            layer=next(
                (
                    p.layer
                    for p in (pp, pn)
                    if p.layer and p.layer.lower() not in ("*", "all", "multilayer")
                ),
                None,
            ),
            pad_p=pp,
            pad_n=pn,
            esd_refdes=pp.refdes if (pp.refdes, pos_net) in esd_by_ref_net else None,
        )

    # Component refdes lookup (with flow-through ESD upstream/downstream split!)
    esd_p = esd_by_ref_net.get((ep_str, pos_net))
    esd_n = esd_by_ref_net.get((ep_str, neg_net))
    if esd_p is not None and esd_n is not None:
        pad_p = _select_esd_pad(board, esd_p, toward_pt)
        pad_n = _select_esd_pad(board, esd_n, toward_pt)
        if pad_p is not None and pad_n is not None:
            layer = (
                pad_p.layer
                if pad_p.layer and pad_p.layer.lower() not in ("*", "all", "multilayer")
                else None
            )
            return _ResolvedDiffEndpoint(
                center_mm=(0.5 * (pad_p.x_mm + pad_n.x_mm), 0.5 * (pad_p.y_mm + pad_n.y_mm)),
                layer=layer,
                pad_p=pad_p,
                pad_n=pad_n,
                esd_refdes=ep_str,
            )

    p_pads = [p for p in board.pads if p.refdes == ep_str and p.net == pos_net]
    n_pads = [p for p in board.pads if p.refdes == ep_str and p.net == neg_net]
    if p_pads and n_pads:
        if (len(p_pads) > 1 or len(n_pads) > 1) and any(p.drill_mm for p in (*p_pads, *n_pads)):
            return None
        # Pick closest pair (and closest to toward_pt if multiple pairs exist)
        best_pair: tuple[Pad, Pad] | None = None
        best_score = math.inf
        for pp in p_pads:
            for pn in n_pads:
                pitch = math.hypot(pp.x_mm - pn.x_mm, pp.y_mm - pn.y_mm)
                mid_x = 0.5 * (pp.x_mm + pn.x_mm)
                mid_y = 0.5 * (pp.y_mm + pn.y_mm)
                dist_bias = (
                    0.25 * math.hypot(mid_x - toward_pt[0], mid_y - toward_pt[1])
                    if toward_pt is not None
                    else 0.0
                )
                score = pitch + dist_bias
                if score < best_score:
                    best_score = score
                    best_pair = (pp, pn)
        assert best_pair is not None
        pad_p, pad_n = best_pair
        layer = (
            pad_p.layer
            if pad_p.layer and pad_p.layer.lower() not in ("*", "all", "multilayer")
            else None
        )
        return _ResolvedDiffEndpoint(
            center_mm=(0.5 * (pad_p.x_mm + pad_n.x_mm), 0.5 * (pad_p.y_mm + pad_n.y_mm)),
            layer=layer,
            pad_p=pad_p,
            pad_n=pad_n,
        )
    return None


def _resolve_se_endpoint(
    board: BoardGeometry,
    endpoint: str | tuple[float, float],
    nets: Sequence[str],
    anchor_map: Mapping[str, AnchorNode],
    esd_by_ref_net: Mapping[tuple[str, str], EsdPinPair],
    toward_pt: Point2D | None,
) -> _ResolvedSeEndpoint | None:
    if isinstance(endpoint, tuple) and len(endpoint) == 2:
        return _ResolvedSeEndpoint(center_mm=(float(endpoint[0]), float(endpoint[1])), layer=None)
    ep_str = str(endpoint).strip()
    if ep_str in anchor_map:
        a = anchor_map[ep_str]
        return _ResolvedSeEndpoint(center_mm=(a.x_mm, a.y_mm), layer=a.layer, anchor=a)
    if "." in ep_str:
        refdes, pin = ep_str.split(".", 1)
        pad = _find_pad_for_pin(board, refdes.strip(), pin.strip())
        if pad is not None and len(nets) == 1 and are_same_assigned_net(pad.net, nets[0]):
            layer = (
                pad.layer
                if pad.layer and pad.layer.lower() not in ("*", "all", "multilayer")
                else None
            )
            return _ResolvedSeEndpoint(
                center_mm=(pad.x_mm, pad.y_mm), layer=layer, pads_by_net={pad.net: pad}
            )
        return None

    pads_by_net: dict[str, Pad] = {}
    esd_ref: str | None = None
    for net in nets:
        esd_info = esd_by_ref_net.get((ep_str, net))
        if esd_info is not None:
            pad = _select_esd_pad(board, esd_info, toward_pt)
            if pad is not None:
                pads_by_net[net] = pad
                esd_ref = ep_str
                continue
        cands = [p for p in board.pads if p.refdes == ep_str and p.net == net]
        if cands:
            if len(cands) > 1 and any(p.drill_mm for p in cands):
                return None
            if toward_pt is not None and len(cands) > 1:
                cands.sort(key=lambda p: math.hypot(p.x_mm - toward_pt[0], p.y_mm - toward_pt[1]))
            pads_by_net[net] = cands[0]
    if pads_by_net and set(pads_by_net) == set(nets):
        pts = [(p.x_mm, p.y_mm) for p in pads_by_net.values()]
        center = (sum(x for x, _ in pts) / len(pts), sum(y for _, y in pts) / len(pts))
        first_pad = next(iter(pads_by_net.values()))
        layer = (
            first_pad.layer
            if first_pad.layer and first_pad.layer.lower() not in ("*", "all", "multilayer")
            else None
        )
        return _ResolvedSeEndpoint(
            center_mm=center,
            layer=layer,
            pads_by_net=pads_by_net,
            esd_refdes=esd_ref,
        )
    return None


# ---------------------------------------------------------------------------
# Symmetric differential pad fanout (SI_DIFF_ASYMMETRIC_FANOUT compliant)
# ---------------------------------------------------------------------------
def _normal_lead(pad_p: Pad, pad_n: Pad) -> float:
    smallest = min(
        pad_p.width_mm or 0.3,
        pad_p.height_mm or 0.3,
        pad_n.width_mm or 0.3,
        pad_n.height_mm or 0.3,
    )
    return max(0.35, 0.65 * smallest)


def _opposed_leads(
    start: _ResolvedDiffEndpoint, end: _ResolvedDiffEndpoint, pitch: float, width: float
) -> tuple[float | None, float | None]:
    """Fit both 45-degree gathers between facing pad banks without folding back.

    Keep the drill clear of the bend. Leave a straight portion between gathers,
    and let the ordinary copper, angle and impedance checks judge the candidate.
    """
    original = (None, None)
    span = math.dist(start.center_mm, end.center_mm)
    if span < 1e-4 or len(start.pads) != 2 or len(end.pads) != 2:
        return original
    dx = (end.center_mm[0] - start.center_mm[0]) / span
    dy = (end.center_mm[1] - start.center_mm[1]) / span
    room = span - width / 2
    required, margins = [], []
    for a, b in (start.pads, end.pads):
        x, y = b.x_mm - a.x_mm, b.y_mm - a.y_mm
        if abs(x * dx + y * dy) > 1e-5:
            return original
        room -= abs(math.hypot(x, y) - pitch) / 2
        minimum = max(width, a.drill_mm or 0, b.drill_mm or 0) / 2
        required.append(minimum)
        margins.append(max(0.0, _normal_lead(a, b) - minimum))
    free = room - sum(required)
    if free < 0 or free >= sum(margins):
        return original
    scale = free / sum(margins)
    return required[0] + scale * margins[0], required[1] + scale * margins[1]


def _build_symmetric_diff_fanout(
    pad_p: Pad,
    pad_n: Pad,
    toward_pt: Point2D,
    coupled_pitch_mm: float,
    lead_mm: float | None = None,
) -> tuple[list[Point2D], list[Point2D], Point2D, Point2D]:
    """Build strictly symmetric pad-center exit + two-sided 45-deg gather.

    Returns ``(p_pts, n_pts, coupled_center_mm, fwd_unit)``.
    """
    px, py = float(pad_p.x_mm), float(pad_p.y_mm)
    nx, ny = float(pad_n.x_mm), float(pad_n.y_mm)
    p_pitch = math.hypot(nx - px, ny - py)
    mid = (0.5 * (px + nx), 0.5 * (py + ny))
    if p_pitch <= 1.0e-6:
        return [(px, py)], [(nx, ny)], mid, (1.0, 0.0)

    e_lat_x = (nx - px) / p_pitch
    e_lat_y = (ny - py) / p_pitch
    fwd_x, fwd_y = -e_lat_y, e_lat_x
    if (toward_pt[0] - mid[0]) * fwd_x + (toward_pt[1] - mid[1]) * fwd_y < 0.0:
        fwd_x, fwd_y = -fwd_x, -fwd_y

    stub_len = lead_mm if lead_mm is not None else _normal_lead(pad_p, pad_n)
    half_gather = 0.5 * (p_pitch - coupled_pitch_mm)

    p1 = (px + stub_len * fwd_x, py + stub_len * fwd_y)
    n1 = (nx + stub_len * fwd_x, ny + stub_len * fwd_y)

    if abs(half_gather) > 0.015:
        adv = abs(half_gather)
        p2 = (
            p1[0] + adv * fwd_x + half_gather * e_lat_x,
            p1[1] + adv * fwd_y + half_gather * e_lat_y,
        )
        n2 = (
            n1[0] + adv * fwd_x - half_gather * e_lat_x,
            n1[1] + adv * fwd_y - half_gather * e_lat_y,
        )
        entry_c = (0.5 * (p2[0] + n2[0]), 0.5 * (p2[1] + n2[1]))
        return [(px, py), p1, p2], [(nx, ny), n1, n2], entry_c, (fwd_x, fwd_y)

    entry_c = (0.5 * (p1[0] + n1[0]), 0.5 * (p1[1] + n1[1]))
    return [(px, py), p1], [(nx, ny), n1], entry_c, (fwd_x, fwd_y)


# ---------------------------------------------------------------------------
# Obstacle indexing, GND stitching via relocation, & 8-dir octilinear A*
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class _LayerObstacleIndex:
    layer: str
    clearance_mm: float
    hole_clearance_mm: float
    edge_clearance_mm: float
    outline: Polygon | None
    features: list[tuple[Feature, float, str]]  # (feature, extra_clearance_mm, label)
    expanded_geoms: list[BaseGeometry]
    tree: shp.STRtree | None


def _build_layer_obstacle_index(
    board: BoardGeometry,
    layer: str,
    own_nets: frozenset[str],
    env_half_mm: float,
    clearance_mm: float,
    extra_keepouts_mm: Sequence[tuple[float, float, float]] = (),
    avoid_nodes_mm: Sequence[tuple[float, float, float]] = (),
    exempt_points_mm: Sequence[Point2D] = (),
) -> _LayerObstacleIndex:
    scene = Scene(board)
    eff_clr = max(clearance_mm, scene.limits.copper)
    eff_hole = max(eff_clr, scene.limits.hole)
    eff_edge = scene.limits.edge

    features: list[tuple[Feature, float, str]] = []
    expanded: list[BaseGeometry] = []

    def _is_exempt_pt(pt: Point2D) -> bool:
        return any(math.hypot(pt[0] - ex, pt[1] - ey) <= 0.15 for ex, ey in exempt_points_mm)

    # Keepouts (only regions that block tracks)
    for k in board.keepouts:
        if k.blocks_tracks and _on_layer(layer, k.layer):
            poly = _region(k.exterior_mm)
            feat = Feature(poly, "", 0.0, kind="keepout")
            features.append((feat, 0.0, f"keepout:{k.reason or 'region'}"))
            expanded.append(poly.buffer(env_half_mm, quad_segs=6))

    # Traces on this layer (excluding own nets)
    for idx, tr in enumerate(board.traces):
        if tr.layer != layer:
            continue
        if any(are_same_assigned_net(tr.net, own) for own in own_nets):
            continue
        if math.hypot(tr.end_mm[0] - tr.start_mm[0], tr.end_mm[1] - tr.start_mm[1]) <= _EPS:
            continue
        line = LineString((tr.start_mm, tr.end_mm))
        rad = 0.5 * tr.width_mm
        feat = Feature(line, tr.net, rad, kind="trace", trace_index=idx)
        features.append((feat, eff_clr, f"trace:{tr.net or 'unassigned'}"))
        expanded.append(line.buffer(rad + eff_clr + env_half_mm, quad_segs=6))

    # Copper polygons (skip repourable GND pours since EDA rebuilds them around new copper)
    for poly in board.polygons:
        if not _on_layer(layer, poly.layer):
            continue
        if any(are_same_assigned_net(poly.net, own) for own in own_nets):
            continue
        if _is_repourable_gnd_polygon(board, poly.net):
            continue
        reg = _region(poly.exterior_mm, poly.holes_mm)
        feat = Feature(reg, poly.net, 0.0, kind="polygon")
        features.append((feat, eff_clr, f"polygon:{poly.net or 'unassigned'}"))
        expanded.append(reg.buffer(eff_clr + env_half_mm, quad_segs=6))

    # Pads (excluding own nets; also check hole clearance for non-plated/foreign drills)
    for p in board.pads:
        same_net = any(are_same_assigned_net(p.net, own) for own in own_nets)
        if same_net:
            continue
        if _is_exempt_pt((p.x_mm, p.y_mm)):
            continue
        if p.drill_mm > 0.0 or p.drill_outline_mm:
            if len(p.drill_outline_mm) >= 3:
                hgeom = _region(p.drill_outline_mm)
                hrad = 0.0
            else:
                hgeom = Point(p.x_mm, p.y_mm)
                hrad = 0.5 * p.drill_mm
            feat_h = Feature(hgeom, p.net if p.plated else "", hrad, kind="hole")
            features.append((feat_h, eff_hole, f"pad_hole:{p.refdes}.{p.pin}"))
            expanded.append(hgeom.buffer(hrad + eff_hole + env_half_mm, quad_segs=6))
        if (
            ((p.plated and p.drill_mm > 0.0) or _on_layer(layer, p.layer))
            and p.width_mm > 0.0
            and p.height_mm > 0.0
        ):
            from eprjphys.solvers.stitch_coverage import pad_shape

            pshape = pad_shape(p)
            feat_p = Feature(pshape, p.net, 0.0, kind="pad")
            features.append((feat_p, eff_clr, f"pad:{p.refdes}.{p.pin}"))
            expanded.append(pshape.buffer(eff_clr + env_half_mm, quad_segs=6))

    # Vias
    layer_names = [ly.name for ly in board.copper_layers()]
    for v in board.vias:
        if any(are_same_assigned_net(v.net, own) for own in own_nets):
            continue
        if all(name in layer_names for name in (layer, v.start_layer, v.end_layer)):
            lo, hi = sorted((layer_names.index(v.start_layer), layer_names.index(v.end_layer)))
            if not lo <= layer_names.index(layer) <= hi:
                continue
        pt = Point(v.x_mm, v.y_mm)
        pad_r = 0.5 * v.pad_mm
        hole_r = 0.5 * v.drill_mm
        reach = max(pad_r + eff_clr, hole_r + eff_hole)
        feat_v = Feature(pt, v.net, pad_r, kind="via")
        features.append((feat_v, reach - pad_r, f"via:{v.net or 'unassigned'}"))
        expanded.append(pt.buffer(reach + env_half_mm, quad_segs=6))

    # Extra keepouts & avoid_nodes_mm
    for cx, cy, rad in (*extra_keepouts_mm, *avoid_nodes_mm):
        pt = Point(cx, cy)
        feat_k = Feature(pt, "", rad, kind="keepout")
        features.append((feat_k, 0.0, "avoid_node"))
        expanded.append(pt.buffer(rad + env_half_mm, quad_segs=6))

    tree = shp.STRtree(expanded) if expanded else None
    return _LayerObstacleIndex(
        layer=layer,
        clearance_mm=eff_clr,
        hole_clearance_mm=eff_hole,
        edge_clearance_mm=eff_edge,
        outline=scene.outline,
        features=features,
        expanded_geoms=expanded,
        tree=tree,
    )


def _path_is_clear(
    obs: _LayerObstacleIndex,
    geom: BaseGeometry,
    env_half_mm: float,
) -> bool:
    if obs.outline is not None:
        if not obs.outline.covers(geom):
            return False
        if geom.distance(obs.outline.boundary) < obs.edge_clearance_mm + env_half_mm - 1e-6:
            return False
    if obs.tree is None:
        return True
    for idx in obs.tree.query(geom, predicate="intersects"):
        # Touching boundary is allowed, interior penetration is blocked
        if obs.expanded_geoms[idx].distance(geom) < 1e-6 and obs.expanded_geoms[idx].intersects(
            geom
        ):
            # Verify exact distance against analytic feature to avoid buffer polygon false positives
            feat, extra_clr, _ = obs.features[idx]
            req = feat.radius + extra_clr + env_half_mm
            if geom.distance(feat.shape) < req - 1e-5:
                return False
    return True


def _is_standalone_gnd_via(board: BoardGeometry, via: Via) -> bool:
    if not _is_repourable_gnd_polygon(board, via.net):
        return False
    # Not overlapping a component pad
    for p in board.pads:
        if (
            math.hypot(p.x_mm - via.x_mm, p.y_mm - via.y_mm)
            <= max(0.5 * p.width_mm, 0.5 * p.height_mm, 0.4) + 0.5 * via.pad_mm
        ):
            return False
    # Not directly connected to an explicit trace segment
    for tr in board.traces:
        if tr.net == via.net and (
            math.hypot(tr.start_mm[0] - via.x_mm, tr.start_mm[1] - via.y_mm)
            <= 0.5 * via.pad_mm + 0.05
            or math.hypot(tr.end_mm[0] - via.x_mm, tr.end_mm[1] - via.y_mm)
            <= 0.5 * via.pad_mm + 0.05
        ):
            return False
    return True


def _try_relocate_blocking_gnd_vias(
    board: BoardGeometry,
    layer: str,
    corridor_line: LineString,
    env_half_mm: float,
    clearance_mm: float,
    patch_counter: list[int],
) -> list[AdditivePatch]:
    """Relocate standalone GND stitching vias blocking ``corridor_line``."""
    patches: list[AdditivePatch] = []
    coords = list(corridor_line.coords)
    if len(coords) < 2:
        return patches
    dx = coords[-1][0] - coords[0][0]
    dy = coords[-1][1] - coords[0][1]
    seg_len = math.hypot(dx, dy)
    if seg_len <= _EPS:
        return patches
    nx, ny = -dy / seg_len, dx / seg_len

    blocking_vias: list[Via] = []
    for v in board.vias:
        if not _is_standalone_gnd_via(board, v):
            continue
        req = 0.5 * v.pad_mm + clearance_mm + env_half_mm
        if corridor_line.distance(Point(v.x_mm, v.y_mm)) < req - 1e-5:
            blocking_vias.append(v)
    if not blocking_vias:
        return patches

    scene = Scene(board)
    for v in blocking_vias:
        req_corridor = 0.5 * v.pad_mm + clearance_mm + env_half_mm + 0.25
        placed: Point2D | None = None
        for dist in (req_corridor, req_corridor + 0.4, req_corridor + 0.8, req_corridor + 1.4):
            for sign in (1.0, -1.0):
                cand = (v.x_mm + sign * dist * nx, v.y_mm + sign * dist * ny)
                cand_pt = Point(cand)
                if corridor_line.distance(cand_pt) < req_corridor - 0.05:
                    continue
                if scene.outline is not None:
                    if not scene.outline.covers(cand_pt):
                        continue
                    if (
                        cand_pt.distance(scene.outline.boundary)
                        < scene.limits.edge + 0.5 * v.pad_mm + 0.1
                    ):
                        continue
                # Ensure clear of pads, traces, and other vias
                conflict = False
                for p in board.pads:
                    if (
                        math.hypot(p.x_mm - cand[0], p.y_mm - cand[1])
                        < 0.5 * max(p.width_mm, p.height_mm) + 0.5 * v.pad_mm + clearance_mm + 0.15
                    ):
                        conflict = True
                        break
                if conflict:
                    continue
                for other_v in board.vias:
                    if other_v is v:
                        continue
                    if (
                        math.hypot(other_v.x_mm - cand[0], other_v.y_mm - cand[1])
                        < 0.5 * (other_v.pad_mm + v.pad_mm) + clearance_mm + 0.15
                    ):
                        conflict = True
                        break
                if conflict:
                    continue
                for tr in board.traces:
                    if (
                        LineString((tr.start_mm, tr.end_mm)).distance(cand_pt)
                        < 0.5 * tr.width_mm + 0.5 * v.pad_mm + clearance_mm + 0.1
                    ):
                        conflict = True
                        break
                if not conflict:
                    placed = cand
                    break
            if placed is not None:
                break

        if placed is not None:
            patch_counter[0] += 1
            patches.append(
                AdditivePatch(
                    patch_id=f"anchor_reloc_via_{patch_counter[0]}",
                    kind=PatchKind.MOVE_STITCHING_VIA,
                    net=v.net,
                    layer=f"{v.start_layer}->{v.end_layer}",
                    params={
                        "action": "move",
                        "from_mm": [round(v.x_mm, 4), round(v.y_mm, 4)],
                        "to_mm": [round(placed[0], 4), round(placed[1], 4)],
                        "drill_mm": round(v.drill_mm, 4),
                        "pad_mm": round(v.pad_mm, 4),
                    },
                    rationale=(
                        "Relocated standalone GND stitching via to clear anchor "
                        f"corridor on {layer}."
                    ),
                )
            )
    return patches


def _direct_octilinear_candidates(a: Point2D, b: Point2D) -> list[list[Point2D]]:
    """Return 1-segment straight or 2-segment 45-deg dogleg candidates from ``a`` to ``b``."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    adx, ady = abs(dx), abs(dy)
    if max(adx, ady) <= 1e-6:
        return [[a]]
    # Already axis-aligned or 45-degree diagonal
    if adx <= 1e-4 or ady <= 1e-4 or abs(adx - ady) <= 1e-4:
        return [[a, b]]
    sx = 1.0 if dx > 0 else -1.0
    sy = 1.0 if dy > 0 else -1.0
    diag = min(adx, ady)
    # Candidate 1: 45-deg diagonal first, then straight
    m1 = (a[0] + sx * diag, a[1] + sy * diag)
    # Candidate 2: straight first, then 45-deg diagonal
    m2 = (a[0] + sx * (adx - diag), a[1]) if adx > ady else (a[0], a[1] + sy * (ady - diag))
    return [[a, m1, b], [a, m2, b]]


def _dir_index_between(a: Point2D, b: Point2D) -> int | None:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    if math.hypot(dx, dy) <= 1e-6:
        return None
    ang = math.atan2(dy, dx)
    idx = int(round(ang / (math.pi / 4.0))) % 8
    # Verify close to octilinear (within 3 deg)
    target = idx * (math.pi / 4.0)
    diff = abs(math.atan2(math.sin(ang - target), math.cos(ang - target)))
    if diff > math.radians(4.0):
        return None
    return idx


def _angle_diff_steps(d1: int, d2: int) -> int:
    diff = abs(d1 - d2) % 8
    return min(diff, 8 - diff)


def _simplify_octilinear(
    pts: list[Point2D], obs: _LayerObstacleIndex, env_half_mm: float
) -> list[Point2D]:
    """Merge collinear points and safely shortcut redundant jogs while keeping 45-deg turns."""
    if len(pts) <= 2:
        return pts
    merged: list[Point2D] = [pts[0]]
    for pt in pts[1:]:
        if math.hypot(pt[0] - merged[-1][0], pt[1] - merged[-1][1]) <= 1e-6:
            continue
        if len(merged) >= 2:
            d_prev = _dir_index_between(merged[-2], merged[-1])
            d_curr = _dir_index_between(merged[-1], pt)
            if d_prev is not None and d_prev == d_curr:
                merged[-1] = pt
                continue
        merged.append(pt)
    if len(merged) <= 2:
        return merged

    # Safe shortcutting: if i -> j can be replaced by a 1- or 2-segment octilinear path
    # that is clear and preserves <=45 deg turns at junctions, shortcut it.
    out: list[Point2D] = [merged[0]]
    i = 0
    while i < len(merged) - 1:
        best_j = i + 1
        best_sub: list[Point2D] | None = None
        for j in range(len(merged) - 1, i + 1, -1):
            for cand in _direct_octilinear_candidates(merged[i], merged[j]):
                # Check turn angle with previous segment
                if len(out) >= 2:
                    d_in = _dir_index_between(out[-2], out[-1])
                    d_out = _dir_index_between(cand[0], cand[1])
                    if (
                        d_in is not None
                        and d_out is not None
                        and _angle_diff_steps(d_in, d_out) > 1
                    ):
                        continue
                # Check turn angle with next segment
                if j < len(merged) - 1:
                    d_end = _dir_index_between(cand[-2], cand[-1])
                    d_next = _dir_index_between(merged[j], merged[j + 1])
                    if (
                        d_end is not None
                        and d_next is not None
                        and _angle_diff_steps(d_end, d_next) > 1
                    ):
                        continue
                if _path_is_clear(obs, LineString(cand), env_half_mm):
                    best_j = j
                    best_sub = cand[1:]
                    break
            if best_sub is not None:
                break
        if best_sub is not None:
            out.extend(best_sub)
            i = best_j
        else:
            out.append(merged[i + 1])
            i += 1

    # Final collinear merge
    final: list[Point2D] = [out[0]]
    for pt in out[1:]:
        if math.hypot(pt[0] - final[-1][0], pt[1] - final[-1][1]) <= 1e-6:
            continue
        if len(final) >= 2:
            d_prev = _dir_index_between(final[-2], final[-1])
            d_curr = _dir_index_between(final[-1], pt)
            if d_prev is not None and d_prev == d_curr:
                final[-1] = pt
                continue
        final.append(pt)
    return final


def _route_octilinear_leg(
    obs: _LayerObstacleIndex,
    start_pt: Point2D,
    end_pt: Point2D,
    env_half_mm: float,
    *,
    entry_dir: int | None = None,
    alternate: bool = False,
    validate_connectors: bool = False,
) -> tuple[list[Point2D] | None, Point2D]:
    """Route an 8-direction octilinear centerline from ``start_pt`` to ``end_pt``.

    Returns ``(polyline_or_None, closest_reached_pt)``.
    """
    if math.hypot(end_pt[0] - start_pt[0], end_pt[1] - start_pt[1]) <= 1e-4:
        return [start_pt, end_pt], end_pt

    if validate_connectors:
        for point in (start_pt, end_pt):
            if not _path_is_clear(obs, Point(point), env_half_mm):
                return None, point

    if alternate and entry_dir is None:
        # Search from the far end, keeping pad polarity and layer transitions unchanged.
        rev, closest = _route_octilinear_leg(
            obs, end_pt, start_pt, env_half_mm, validate_connectors=validate_connectors
        )
        return (rev[::-1], end_pt) if rev else (None, closest)

    # 1. Fast path: direct 1- or 2-segment octilinear candidates
    candidates = _direct_octilinear_candidates(start_pt, end_pt)
    if alternate:
        candidates.reverse()
    for cand in candidates:
        if entry_dir is not None and len(cand) >= 2:
            d0 = _dir_index_between(cand[0], cand[1])
            if d0 is not None and _angle_diff_steps(entry_dir, d0) > 1:
                continue
        if _path_is_clear(obs, LineString(cand), env_half_mm):
            return cand, end_pt

    # 2. Adaptive 8-direction octilinear A* with <=45-deg turn constraint
    dist = math.hypot(end_pt[0] - start_pt[0], end_pt[1] - start_pt[1])
    margin = max(4.0, min(12.0, 0.5 * dist + 2.0))
    min_x = min(start_pt[0], end_pt[0]) - margin
    max_x = max(start_pt[0], end_pt[0]) + margin
    min_y = min(start_pt[1], end_pt[1]) - margin
    max_y = max(start_pt[1], end_pt[1]) + margin
    if obs.outline is not None:
        ox0, oy0, ox1, oy1 = obs.outline.bounds
        min_x = max(min_x, ox0)
        max_x = min(max_x, ox1)
        min_y = max(min_y, oy0)
        max_y = min(max_y, oy1)

    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)
    step = max(0.25, min(0.5, env_half_mm * 0.9))
    while (span_x / step) * (span_y / step) > 4500.0:
        step *= 1.25

    nx = max(2, int(math.ceil(span_x / step)))
    ny = max(2, int(math.ceil(span_y / step)))

    def to_xy(ix: int, iy: int) -> Point2D:
        return (min_x + ix * step, min_y + iy * step)

    def to_grid(pt: Point2D) -> tuple[int, int]:
        ix = max(0, min(nx, int(round((pt[0] - min_x) / step))))
        iy = max(0, min(ny, int(round((pt[1] - min_y) / step))))
        return ix, iy

    s_cell = to_grid(start_pt)
    g_cell = to_grid(end_pt)

    cell_valid_cache: dict[tuple[int, int], bool] = {}

    def cell_ok(ix: int, iy: int) -> bool:
        key = (ix, iy)
        if key not in cell_valid_cache:
            pt = Point(to_xy(ix, iy))
            cell_valid_cache[key] = _path_is_clear(obs, pt, env_half_mm)
        return cell_valid_cache[key]

    # Find nearest valid start/goal grid cells if start/goal sit slightly off-grid
    def nearest_valid_cell(target: tuple[int, int], real_pt: Point2D) -> tuple[int, int] | None:
        if cell_ok(*target):
            return target
        best: tuple[int, int] | None = None
        best_d = math.inf
        for r in range(1, 5):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if abs(dx) != r and abs(dy) != r:
                        continue
                    cx, cy = target[0] + dx, target[1] + dy
                    if 0 <= cx <= nx and 0 <= cy <= ny and cell_ok(cx, cy):
                        d = math.hypot(to_xy(cx, cy)[0] - real_pt[0], to_xy(cx, cy)[1] - real_pt[1])
                        if d < best_d:
                            best_d = d
                            best = (cx, cy)
            if best is not None:
                return best
        return None

    start_grid = nearest_valid_cell(s_cell, start_pt)
    goal_grid = nearest_valid_cell(g_cell, end_pt)
    if start_grid is None or goal_grid is None:
        return None, start_pt

    def octile_h(ix: int, iy: int) -> float:
        adx = abs(ix - goal_grid[0])
        ady = abs(iy - goal_grid[1])
        return (max(adx, ady) + (math.sqrt(2.0) - 1.0) * min(adx, ady)) * step

    # State: (ix, iy, prev_dir) where prev_dir in -1..7
    start_state = (start_grid[0], start_grid[1], entry_dir if entry_dir is not None else -1)
    open_heap: list[tuple[float, float, tuple[int, int, int]]] = [
        (octile_h(*start_grid), 0.0, start_state)
    ]
    g_score: dict[tuple[int, int, int], float] = {start_state: 0.0}
    came_from: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    closest_pt = start_pt
    closest_dist = dist
    expansions = 0
    max_expansions = 9000

    goal_state: tuple[int, int, int] | None = None
    while open_heap and expansions < max_expansions:
        _, g_curr, state = heapq.heappop(open_heap)
        if g_curr > g_score.get(state, math.inf) + 1e-9:
            continue
        if expansions % 256 == 0:
            check_solver_cancelled()
        expansions += 1
        ix, iy, prev_d = state
        curr_xy = to_xy(ix, iy)
        d_goal = math.hypot(curr_xy[0] - end_pt[0], curr_xy[1] - end_pt[1])
        if d_goal < closest_dist:
            closest_dist = d_goal
            closest_pt = curr_xy
        if (ix, iy) == goal_grid:
            goal_state = state
            break

        for d_idx, (ddx, ddy) in enumerate(_DIRS_8):
            if prev_d != -1 and _angle_diff_steps(prev_d, d_idx) > 1:
                continue  # Strictly forbid 90-deg and acute bends!
            nix, niy = ix + ddx, iy + ddy
            if not (0 <= nix <= nx and 0 <= niy <= ny):
                continue
            if not cell_ok(nix, niy):
                continue
            nxt_xy = to_xy(nix, niy)
            if not _path_is_clear(obs, LineString((curr_xy, nxt_xy)), env_half_mm):
                continue
            turn_pen = 0.0 if (prev_d == -1 or prev_d == d_idx) else 0.15 * step
            ng = g_curr + _DIR_COSTS[d_idx] * step + turn_pen
            n_state = (nix, niy, d_idx)
            if ng < g_score.get(n_state, math.inf) - 1e-9:
                g_score[n_state] = ng
                came_from[n_state] = state
                heapq.heappush(open_heap, (ng + octile_h(nix, niy), ng, n_state))

    if goal_state is None:
        return None, closest_pt

    # Reconstruct polyline
    raw_pts: list[Point2D] = []
    cur: tuple[int, int, int] | None = goal_state
    while cur is not None:
        raw_pts.append(to_xy(cur[0], cur[1]))
        cur = came_from.get(cur)
    raw_pts.reverse()

    # Anchor exact start_pt and end_pt via clean octilinear connectors
    full_pts: list[Point2D] = [start_pt]
    if math.hypot(raw_pts[0][0] - start_pt[0], raw_pts[0][1] - start_pt[1]) > 1e-4:
        full_pts.extend(_direct_octilinear_candidates(start_pt, raw_pts[0])[0][1:])
    full_pts.extend(raw_pts[1:])
    if math.hypot(end_pt[0] - raw_pts[-1][0], end_pt[1] - raw_pts[-1][1]) > 1e-4:
        full_pts.extend(_direct_octilinear_candidates(raw_pts[-1], end_pt)[0][1:])

    result = _simplify_octilinear(full_pts, obs, env_half_mm)
    if validate_connectors and (
        len(result) < 2 or not _path_is_clear(obs, LineString(result), env_half_mm)
    ):
        return None, closest_pt
    return result, end_pt


def _compute_bottleneck_gradient(
    span_id: str,
    obs: _LayerObstacleIndex,
    start_pt: Point2D,
    end_pt: Point2D,
    probe_pt: Point2D,
    env_half_mm: float,
) -> BottleneckGradient:
    """Measure throat width, blocking obstacles, and suggested anchor shift vector."""
    required_envelope = 2.0 * env_half_mm
    direct = LineString((start_pt, end_pt))
    seg_len = max(direct.length, 1e-6)
    n_samples = max(5, min(25, int(math.ceil(seg_len / 0.5))))

    worst_pt = probe_pt
    worst_margin = math.inf
    for k in range(n_samples + 1):
        pt_geom = direct.interpolate(seg_len * (k / n_samples))
        pt = (float(pt_geom.x), float(pt_geom.y))
        margin = math.inf
        for feat, extra_clr, _ in obs.features:
            d = pt_geom.distance(feat.shape) - feat.radius - extra_clr
            if d < margin:
                margin = d
        if obs.outline is not None:
            ed = (
                pt_geom.distance(obs.outline.boundary)
                if obs.outline.covers(pt_geom)
                else -pt_geom.distance(obs.outline.boundary)
            ) - obs.edge_clearance_mm
            margin = min(margin, ed)
        if margin < worst_margin:
            worst_margin = margin
            worst_pt = pt

    worst_geom = Point(worst_pt)
    # Find nearest blocking features around worst_pt
    ranked: list[tuple[float, dict[str, Any], Point2D]] = []
    for feat, extra_clr, label in obs.features:
        d_edge = float(worst_geom.distance(feat.shape)) - feat.radius - extra_clr
        c = feat.shape.centroid
        c_pt = (float(c.x), float(c.y))
        ranked.append(
            (
                d_edge,
                {
                    "kind": feat.kind,
                    "label": label,
                    "net": feat.net,
                    "at_mm": [_r4(c_pt[0]), _r4(c_pt[1])],
                    "clearance_mm": _r4(d_edge),
                },
                c_pt,
            )
        )
    ranked.sort(key=lambda item: item[0])
    top_blockers = ranked[:4]

    # Estimate throat width between closest two blockers on opposite sides (or 2 * margin)
    throat_width = max(0.0, 2.0 * worst_margin) if math.isfinite(worst_margin) else 0.0
    if len(top_blockers) >= 2:
        d0 = max(0.0, top_blockers[0][0])
        d1 = max(0.0, top_blockers[1][0])
        throat_width = min(throat_width, d0 + d1)

    # Suggested shift: push away from nearest blocking feature centroid, perpendicular to path
    shift_mag = max(0.5, required_envelope - throat_width + 0.35)
    dx_line = (end_pt[0] - start_pt[0]) / seg_len
    dy_line = (end_pt[1] - start_pt[1]) / seg_len
    perp_x, perp_y = -dy_line, dx_line
    if top_blockers:
        bx, by = top_blockers[0][2]
        vx, vy = worst_pt[0] - bx, worst_pt[1] - by
        vlen = math.hypot(vx, vy)
        if vlen > 1e-6:
            # Project onto perpendicular direction so shift moves corridor laterally around obstacle
            dot_p = (vx * perp_x + vy * perp_y) / vlen
            if abs(dot_p) >= 0.25:
                sign = 1.0 if dot_p >= 0.0 else -1.0
                sx, sy = sign * perp_x * shift_mag, sign * perp_y * shift_mag
            else:
                sx, sy = (vx / vlen) * shift_mag, (vy / vlen) * shift_mag
        else:
            sx, sy = perp_x * shift_mag, perp_y * shift_mag
    else:
        sx, sy = perp_x * shift_mag, perp_y * shift_mag

    return BottleneckGradient(
        span_id=span_id,
        at_mm=worst_pt,
        throat_width_mm=max(0.0, throat_width),
        required_envelope_mm=required_envelope,
        blocking_features=tuple(item[1] for item in top_blockers),
        suggested_anchor_shift_mm=(sx, sy),
    )


# ---------------------------------------------------------------------------
# Concentric arc & dual-45deg parallel offset synthesis
# ---------------------------------------------------------------------------
def _offset_diff_centerline(
    centerline: Sequence[Point2D],
    half_pitch_mm: float,
    p_side: float,
) -> tuple[list[Point2D], list[Point2D]]:
    """Compute exact mitered parallel offset polylines for P (``p_side``) and N (``-p_side``)."""
    pts = list(centerline)
    if len(pts) < 2:
        return list(pts), list(pts)

    # Segment unit vectors and left normals
    normals: list[Point2D] = []
    for a, b in zip(pts, pts[1:], strict=False):
        dx, dy = b[0] - a[0], b[1] - a[1]
        sl = math.hypot(dx, dy)
        if sl <= _EPS:
            normals.append(normals[-1] if normals else (0.0, 1.0))
        else:
            normals.append((-dy / sl, dx / sl))

    p_pts: list[Point2D] = []
    n_pts: list[Point2D] = []
    d_p = p_side * half_pitch_mm
    d_n = -d_p

    for i, pt in enumerate(pts):
        if i == 0:
            mx, my = normals[0]
        elif i == len(pts) - 1:
            mx, my = normals[-1]
        else:
            n0x, n0y = normals[i - 1]
            n1x, n1y = normals[i]
            denom = 1.0 + n0x * n1x + n0y * n1y
            if denom <= 0.15:
                mx, my = n1x, n1y
            else:
                mx, my = (n0x + n1x) / denom, (n0y + n1y) / denom
        p_pts.append((pt[0] + d_p * mx, pt[1] + d_p * my))
        n_pts.append((pt[0] + d_n * mx, pt[1] + d_n * my))
    return p_pts, n_pts


def _fillet_polyline_to_primitives(
    pts: Sequence[Point2D],
    width_mm: float,
    *,
    corner_style: CornerStyle,
    min_radius_mm: float | None = None,
) -> tuple[list[list[float]], list[list[float]], float]:
    """Convert a polyline to ``(lines_mm, arcs_mm, total_length_mm)``."""
    clean: list[Point2D] = []
    for pt in pts:
        if not clean or math.hypot(pt[0] - clean[-1][0], pt[1] - clean[-1][1]) > 1e-6:
            clean.append(pt)
    if len(clean) < 2:
        return [], [], 0.0

    if corner_style == "45deg" or len(clean) == 2:
        lines: list[list[float]] = []
        total = 0.0
        for a, b in zip(clean, clean[1:], strict=False):
            sl = math.hypot(b[0] - a[0], b[1] - a[1])
            if sl > 1e-6:
                lines.append([round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4)])
                total += sl
        return lines, [], total

    # Tangent circular arc filleting at each interior vertex
    target_r = min_radius_mm if min_radius_mm is not None else max(0.35, 2.0 * width_mm)
    lines = []
    arcs: list[list[float]] = []
    total = 0.0
    curr = clean[0]

    for i in range(1, len(clean) - 1):
        a = clean[i - 1]
        v = clean[i]
        b = clean[i + 1]
        v1x, v1y = v[0] - a[0], v[1] - a[1]
        v2x, v2y = b[0] - v[0], b[1] - v[1]
        l1 = math.hypot(v1x, v1y)
        l2 = math.hypot(v2x, v2y)
        if l1 <= 1e-5 or l2 <= 1e-5:
            continue
        u1x, u1y = v1x / l1, v1y / l1
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
        cross = u1x * u2y - u1y * u2x
        turn_rad = math.atan2(cross, dot)  # signed CCW turn angle
        if abs(turn_rad) < math.radians(5.0) or abs(turn_rad) > math.radians(170.0):
            continue

        tan_half = math.tan(abs(turn_rad) * 0.5)
        max_setback = 0.42 * min(math.hypot(v[0] - curr[0], v[1] - curr[1]), l2)
        setback = min(target_r * tan_half, max_setback)
        eff_r = setback / tan_half if tan_half > 1e-9 else 0.0
        if eff_r < max(0.12, 0.6 * width_mm) or setback < 0.04:
            # Too short for arc fillet -> keep clean 45-deg vertex
            sl = math.hypot(v[0] - curr[0], v[1] - curr[1])
            if sl > 1e-6:
                lines.append([round(curr[0], 4), round(curr[1], 4), round(v[0], 4), round(v[1], 4)])
                total += sl
            curr = v
            continue

        t1 = (v[0] - setback * u1x, v[1] - setback * u1y)
        t2 = (v[0] + setback * u2x, v[1] + setback * u2y)
        sl = math.hypot(t1[0] - curr[0], t1[1] - curr[1])
        if sl > 1e-5:
            lines.append([round(curr[0], 4), round(curr[1], 4), round(t1[0], 4), round(t1[1], 4)])
            total += sl
        ang_deg = math.degrees(turn_rad)
        arcs.append(
            [
                round(t1[0], 4),
                round(t1[1], 4),
                round(t2[0], 4),
                round(t2[1], 4),
                round(ang_deg, 3),
            ]
        )
        total += eff_r * abs(turn_rad)
        curr = t2

    end_pt = clean[-1]
    sl = math.hypot(end_pt[0] - curr[0], end_pt[1] - curr[1])
    if sl > 1e-5:
        lines.append(
            [round(curr[0], 4), round(curr[1], 4), round(end_pt[0], 4), round(end_pt[1], 4)]
        )
        total += sl
    return lines, arcs, total


def _sanitize_diff_centerline(
    pts: Sequence[Point2D],
    half_pitch_mm: float,
) -> list[Point2D]:
    """Ensure a differential centerline has no tiny crossover segments or sharp >=90-deg corners."""
    clean: list[Point2D] = []
    for pt in pts:
        if not clean or math.hypot(pt[0] - clean[-1][0], pt[1] - clean[-1][1]) > 1e-4:
            clean.append(pt)
    if len(clean) <= 2:
        return clean

    # Merge collinear points first
    merged: list[Point2D] = [clean[0]]
    for pt in clean[1:]:
        if len(merged) >= 2:
            v1x, v1y = merged[-1][0] - merged[-2][0], merged[-1][1] - merged[-2][1]
            v2x, v2y = pt[0] - merged[-1][0], pt[1] - merged[-1][1]
            l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
            if l1 > 1e-6 and l2 > 1e-6:
                dot = (v1x * v2x + v1y * v2y) / (l1 * l2)
                if dot > 0.999:
                    merged[-1] = pt
                    continue
        merged.append(pt)

    # Collapse interior micro-segments shorter than inner-miter crossover length
    min_seg = max(0.25, 2.4 * half_pitch_mm * math.tan(math.pi / 8.0) + 0.05)
    pruned: list[Point2D] = [merged[0]]
    for i in range(1, len(merged) - 1):
        if math.hypot(merged[i][0] - pruned[-1][0], merged[i][1] - pruned[-1][1]) < min_seg:
            continue
        pruned.append(merged[i])
    pruned.append(merged[-1])

    # Chamfer any >=80-deg turn into two clean ~45-deg turns with sufficient flat length
    out: list[Point2D] = [pruned[0]]
    bevel = max(0.35, 2.2 * half_pitch_mm)
    for i in range(1, len(pruned) - 1):
        a = out[-1]
        v = pruned[i]
        b = pruned[i + 1]
        v1x, v1y = v[0] - a[0], v[1] - a[1]
        v2x, v2y = b[0] - v[0], b[1] - v[1]
        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if l1 <= 1e-5 or l2 <= 1e-5:
            continue
        u1x, u1y = v1x / l1, v1y / l1
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
        turn_deg = math.degrees(math.acos(dot))
        if turn_deg >= 75.0:
            cut = min(bevel, 0.4 * l1, 0.4 * l2)
            if cut > 0.05:
                out.append((v[0] - cut * u1x, v[1] - cut * u1y))
                out.append((v[0] + cut * u2x, v[1] + cut * u2y))
                continue
        out.append(v)
    out.append(pruned[-1])
    return out


def _concentric_diff_primitives(
    centerline: Sequence[Point2D],
    half_pitch_mm: float,
    p_side: float,
    width_mm: float,
    corner_style: CornerStyle,
) -> tuple[
    list[list[float]], list[list[float]], float, list[list[float]], list[list[float]], float
]:
    """Generate concentric arc or mitered 45-deg primitives for a differential pair centerline."""
    clean_c = _sanitize_diff_centerline(centerline, half_pitch_mm)
    p_poly, n_poly = _offset_diff_centerline(clean_c, half_pitch_mm, p_side)
    if corner_style == "45deg" or len(clean_c) <= 2:
        p_l, p_a, p_len = _fillet_polyline_to_primitives(p_poly, width_mm, corner_style="45deg")
        n_l, n_a, n_len = _fillet_polyline_to_primitives(n_poly, width_mm, corner_style="45deg")
        return p_l, p_a, p_len, n_l, n_a, n_len

    p_lines: list[list[float]] = []
    p_arcs: list[list[float]] = []
    n_lines: list[list[float]] = []
    n_arcs: list[list[float]] = []
    p_len = 0.0
    n_len = 0.0

    # Initial offset points
    u0x = clean_c[1][0] - clean_c[0][0]
    u0y = clean_c[1][1] - clean_c[0][1]
    l0 = max(math.hypot(u0x, u0y), _EPS)
    n0x, n0y = -u0y / l0, u0x / l0
    curr_p = (
        clean_c[0][0] + p_side * half_pitch_mm * n0x,
        clean_c[0][1] + p_side * half_pitch_mm * n0y,
    )
    curr_n = (
        clean_c[0][0] - p_side * half_pitch_mm * n0x,
        clean_c[0][1] - p_side * half_pitch_mm * n0y,
    )
    curr_c = clean_c[0]

    target_rc = max(0.35, 1.8 * width_mm) + half_pitch_mm

    for i in range(1, len(clean_c) - 1):
        a = clean_c[i - 1]
        v = clean_c[i]
        b = clean_c[i + 1]
        v1x, v1y = v[0] - a[0], v[1] - a[1]
        v2x, v2y = b[0] - v[0], b[1] - v[1]
        l1 = math.hypot(v1x, v1y)
        l2 = math.hypot(v2x, v2y)
        if l1 <= 1e-5 or l2 <= 1e-5:
            continue
        u1x, u1y = v1x / l1, v1y / l1
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
        cross = u1x * u2y - u1y * u2x
        turn_rad = math.atan2(cross, dot)
        if abs(turn_rad) < math.radians(5.0) or abs(turn_rad) > math.radians(170.0):
            continue

        n1x, n1y = -u1y, u1x
        n2x, n2y = -u2y, u2x
        tan_half = math.tan(abs(turn_rad) * 0.5)
        max_setback = 0.42 * min(math.hypot(v[0] - curr_c[0], v[1] - curr_c[1]), l2)
        setback = min(target_rc * tan_half, max_setback)
        eff_rc = setback / tan_half if tan_half > 1e-9 else 0.0
        eff_r_in = eff_rc - half_pitch_mm

        if eff_r_in < max(0.12, 0.6 * width_mm) or setback < 0.04:
            # Fallback to mitered 45-deg vertex for this short corner
            denom = max(0.15, 1.0 + n1x * n2x + n1y * n2y)
            mx, my = (n1x + n2x) / denom, (n1y + n2y) / denom
            vp = (v[0] + p_side * half_pitch_mm * mx, v[1] + p_side * half_pitch_mm * my)
            vn = (v[0] - p_side * half_pitch_mm * mx, v[1] - p_side * half_pitch_mm * my)
            sl_p = math.hypot(vp[0] - curr_p[0], vp[1] - curr_p[1])
            sl_n = math.hypot(vn[0] - curr_n[0], vn[1] - curr_n[1])
            if sl_p > 1e-5:
                p_lines.append(
                    [round(curr_p[0], 4), round(curr_p[1], 4), round(vp[0], 4), round(vp[1], 4)]
                )
                p_len += sl_p
            if sl_n > 1e-5:
                n_lines.append(
                    [round(curr_n[0], 4), round(curr_n[1], 4), round(vn[0], 4), round(vn[1], 4)]
                )
                n_len += sl_n
            curr_p, curr_n, curr_c = vp, vn, v
            continue

        c1 = (v[0] - setback * u1x, v[1] - setback * u1y)
        c2 = (v[0] + setback * u2x, v[1] + setback * u2y)
        p1 = (c1[0] + p_side * half_pitch_mm * n1x, c1[1] + p_side * half_pitch_mm * n1y)
        p2 = (c2[0] + p_side * half_pitch_mm * n2x, c2[1] + p_side * half_pitch_mm * n2y)
        n1 = (c1[0] - p_side * half_pitch_mm * n1x, c1[1] - p_side * half_pitch_mm * n1y)
        n2 = (c2[0] - p_side * half_pitch_mm * n2x, c2[1] - p_side * half_pitch_mm * n2y)

        sl_p = math.hypot(p1[0] - curr_p[0], p1[1] - curr_p[1])
        sl_n = math.hypot(n1[0] - curr_n[0], n1[1] - curr_n[1])
        if sl_p > 1e-5:
            p_lines.append(
                [round(curr_p[0], 4), round(curr_p[1], 4), round(p1[0], 4), round(p1[1], 4)]
            )
            p_len += sl_p
        if sl_n > 1e-5:
            n_lines.append(
                [round(curr_n[0], 4), round(curr_n[1], 4), round(n1[0], 4), round(n1[1], 4)]
            )
            n_len += sl_n

        ang_deg = math.degrees(turn_rad)
        p_arcs.append(
            [round(p1[0], 4), round(p1[1], 4), round(p2[0], 4), round(p2[1], 4), round(ang_deg, 3)]
        )
        n_arcs.append(
            [round(n1[0], 4), round(n1[1], 4), round(n2[0], 4), round(n2[1], 4), round(ang_deg, 3)]
        )
        # Arc radius for P and N depending on turn sign
        sign_turn = 1.0 if turn_rad > 0 else -1.0
        r_p = eff_rc - sign_turn * p_side * half_pitch_mm
        r_n = eff_rc + sign_turn * p_side * half_pitch_mm
        p_len += abs(r_p * turn_rad)
        n_len += abs(r_n * turn_rad)
        curr_p, curr_n, curr_c = p2, n2, c2

    # Final straight segments
    ulx = clean_c[-1][0] - clean_c[-2][0]
    uly = clean_c[-1][1] - clean_c[-2][1]
    ll = max(math.hypot(ulx, uly), _EPS)
    nlx, nly = -uly / ll, ulx / ll
    end_p = (
        clean_c[-1][0] + p_side * half_pitch_mm * nlx,
        clean_c[-1][1] + p_side * half_pitch_mm * nly,
    )
    end_n = (
        clean_c[-1][0] - p_side * half_pitch_mm * nlx,
        clean_c[-1][1] - p_side * half_pitch_mm * nly,
    )
    sl_p = math.hypot(end_p[0] - curr_p[0], end_p[1] - curr_p[1])
    sl_n = math.hypot(end_n[0] - curr_n[0], end_n[1] - curr_n[1])
    if sl_p > 1e-5:
        p_lines.append(
            [round(curr_p[0], 4), round(curr_p[1], 4), round(end_p[0], 4), round(end_p[1], 4)]
        )
        p_len += sl_p
    if sl_n > 1e-5:
        n_lines.append(
            [round(curr_n[0], 4), round(curr_n[1], 4), round(end_n[0], 4), round(end_n[1], 4)]
        )
        n_len += sl_n

    return p_lines, p_arcs, p_len, n_lines, n_arcs, n_len


def _land_at_via(lines: list[list[float]], via: Mapping[str, Any], *, at_start: bool) -> float:
    """Replace part of the terminal straight by a 45-degree fanout to the exact via center.

    Return the length delta. Leave short/arc-only approaches for the final landing check
    to reject instead of splicing an acute corner or extending beyond the available run.
    """
    if not lines:
        return 0.0
    index = 0 if at_start else -1
    segment = lines[index]
    origin, far = segment[:2], segment[2:4]
    if not at_start:
        origin, far = far, origin
    center = [via["x_mm"], via["y_mm"]]
    length = math.dist(origin, far)
    if origin == center or length < 1e-5:
        return 0.0
    ux, uy = (far[0] - origin[0]) / length, (far[1] - origin[1]) / length
    dx, dy = center[0] - origin[0], center[1] - origin[1]
    along = dx * ux + dy * uy
    spread = abs(dx * uy - dy * ux)
    stub = via["pad_mm"] / 2
    cut = along + stub + spread
    if cut < 0 or length - cut < 0.05:
        return 0.0
    points = [center]
    if spread > 0.00015:
        points.extend(
            [
                [round(x + ux * t, 4), round(y + uy * t, 4)]
                for (x, y), t in ((center, stub), (origin, cut))
            ]
        )
    points.append(far)
    if not at_start:
        points.reverse()
    replacements = [a + b for a, b in zip(points[:-1], points[1:], strict=True)]
    if at_start:
        lines[:1] = replacements
    else:
        lines[-1:] = replacements
    return sum(math.dist(line[:2], line[2:]) for line in replacements) - length


def _compute_tracks_bbox(
    tracks_mm: Sequence[Mapping[str, Any]],
) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for tr in tracks_mm:
        for seg in tr.get("lines_mm", ()):
            xs.extend((float(seg[0]), float(seg[2])))
            ys.extend((float(seg[1]), float(seg[3])))
        for arc in tr.get("arcs_mm", ()):
            xs.extend((float(arc[0]), float(arc[2])))
            ys.extend((float(arc[1]), float(arc[3])))
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


# ---------------------------------------------------------------------------
# Main planner entry point
# ---------------------------------------------------------------------------
def plan_anchor_routes(
    board: BoardGeometry,
    config: AnchorRouteConfig,
) -> AnchorRoutePlan:
    """Search a bounded set of complete, independently validated board previews."""
    from .anchor_search import search_routes

    if not config.spans and len(config.anchors) >= 2:
        config = dataclasses.replace(
            config,
            spans=(
                SpanSpec(
                    span_id="span_1",
                    start_endpoint=config.anchors[0].node_id,
                    end_endpoint=config.anchors[-1].node_id,
                    via_anchors=tuple(a.node_id for a in config.anchors[1:-1]),
                    pair=config.pair,
                    nets=config.nets,
                    constraints=SpanConstraint(corner_style=config.style),
                ),
            ),
        )
    return search_routes(board, config, _plan_once)


def _plan_once(
    board: BoardGeometry,
    config: AnchorRouteConfig,
    alternate_spans: frozenset[str],
    local_keepouts: Mapping[str, tuple[tuple[float, float, float], ...]],
) -> AnchorRoutePlan:
    working_board = copy.deepcopy(board)
    copper_layers = [ly.name for ly in working_board.copper_layers()]
    default_layer = copper_layers[0] if copper_layers else "TopLayer"
    min_clr_board = (
        float(working_board.design_rules.min_clearance_mm)
        if working_board.design_rules and working_board.design_rules.min_clearance_mm is not None
        else 0.15
    )

    anchor_map: dict[str, AnchorNode] = {a.node_id: a for a in config.anchors}
    all_nets = _all_board_nets(working_board)
    detected_pairs = detect_differential_pairs(all_nets)
    pair_by_name: dict[str, tuple[str, str, str]] = {p[0].lower(): p for p in detected_pairs}
    pair_by_netset: dict[frozenset[str], tuple[str, str, str]] = {
        frozenset((p[1], p[2])): p for p in detected_pairs
    }

    # Flow-through ESD detection (for automatic upstream/downstream split + waiver export)
    esd_pairs_list = detect_flow_through_esd_pairs(working_board)
    esd_by_ref_net: dict[tuple[str, str], EsdPinPair] = {
        (e.refdes, e.net): e for e in esd_pairs_list
    }
    esd_pin_pairs_dicts = tuple(
        {
            "refdes": e.refdes,
            "net": e.net,
            "pin_a": e.pin_a,
            "pad_a_mm": [_r4(e.pad_a_mm[0]), _r4(e.pad_a_mm[1])],
            "pin_b": e.pin_b,
            "pad_b_mm": [_r4(e.pad_b_mm[0]), _r4(e.pad_b_mm[1])],
            "bbox_mm": [_r4(v) for v in e.bbox_mm],
        }
        for e in esd_pairs_list
    )

    all_patches: list[AdditivePatch] = []
    warnings: list[str] = []
    patch_counter = [0]

    # Optional ESD bypass / crystal keepout fixes first
    if config.include_esd_crystal_fixes:
        fix_patches = plan_esd_and_crystal_fixes(working_board)
        if fix_patches:
            working_board, _ = apply_patches_to_geometry(working_board, fix_patches)
            all_patches.extend(fix_patches)

    spans_to_route = config.spans
    if not spans_to_route:
        return AnchorRoutePlan(
            status="blocked",
            match_scope=config.match_scope,
            esd_pin_pairs=esd_pin_pairs_dicts,
            blocked_reason="No spans or anchor chain specified in AnchorRouteConfig.",
        )

    span_reports: list[SpanReport] = []
    bottlenecks: list[BottleneckGradient] = []
    routed_nets_all: set[str] = set()
    diff_pairs_meta: dict[str, dict[str, Any]] = {}
    pair_assignments: dict[str, tuple[str, str]] = {}
    assigned_mates: dict[str, str] = {}
    # Track bound differential polarity vectors `(px - cx, py - cy)` at shared AnchorNodes
    # so multi-span differential routes preserve P/N side continuity across waypoints.
    anchor_p_offset: dict[tuple[str, str, str], Point2D] = {}
    span_ledgers: list[dict[str, Any]] = []

    for span in spans_to_route:
        check_solver_cancelled()
        # Resolve target nets & differential pair classification
        eff_pair = span.pair or config.pair
        eff_nets = span.nets or config.nets
        is_diff = False
        pair_name: str | None = None
        resolved_nets: tuple[str, ...] = ()

        if eff_pair and eff_pair.lower() in pair_by_name:
            p_name, pos_n, neg_n = pair_by_name[eff_pair.lower()]
            is_diff = True
            pair_name = p_name
            resolved_nets = (pos_n, neg_n)
        elif len(eff_nets) == 2 and frozenset(eff_nets) in pair_by_netset:
            p_name, pos_n, neg_n = pair_by_netset[frozenset(eff_nets)]
            is_diff = True
            pair_name = p_name
            resolved_nets = (pos_n, neg_n)
        elif eff_pair and len(set(eff_nets)) == len(eff_nets) == 2:
            is_diff = True
            pair_name = eff_pair
            resolved_nets = (eff_nets[0], eff_nets[1])
        elif eff_nets:
            resolved_nets = tuple(eff_nets)
        elif not eff_pair and len(detected_pairs) == 1:
            p_name, pos_n, neg_n = detected_pairs[0]
            is_diff = True
            pair_name = p_name
            resolved_nets = (pos_n, neg_n)

        if eff_pair and (not is_diff or (eff_nets and set(resolved_nets) != set(eff_nets))):
            resolved_nets = ()
        if is_diff and resolved_nets and pair_name:
            p, n = resolved_nets
            if (
                pair_assignments.get(pair_name.casefold(), (p, n)) != (p, n)
                or assigned_mates.get(p, n) != n
                or assigned_mates.get(n, p) != p
            ):
                resolved_nets = ()
            else:
                pair_assignments[pair_name.casefold()] = (p, n)
                assigned_mates.update({p: n, n: p})
        needs_pair = (
            not is_diff
            and len(resolved_nets) == 2
            and any(
                isinstance(ep, str)
                and ("," in ep or "|" in ep or "/" in ep)
                and ep not in anchor_map
                for ep in (span.start_endpoint, span.end_endpoint)
            )
        )
        if not resolved_nets or needs_pair:
            span_reports.append(
                SpanReport(
                    span_id=span.span_id,
                    role=span.role,
                    nets=resolved_nets,
                    layer=default_layer,
                    status="blocked",
                    width_mm=0.2,
                    tune_allowed=span.constraints.tune_allowed,
                    lock=span.constraints.lock,
                    differential=needs_pair,
                    blocked_reason=(
                        "Explicit paired pads need a pair name (--pair) and two nets."
                        if needs_pair
                        else "Unable to resolve target nets or differential pair for span."
                    ),
                )
            )
            continue

        # Resolve via-anchors
        via_nodes: list[AnchorNode] = []
        missing_anchor: str | None = None
        for aid in span.via_anchors:
            if aid not in anchor_map:
                missing_anchor = aid
                break
            via_nodes.append(anchor_map[aid])
        if missing_anchor is not None:
            span_reports.append(
                SpanReport(
                    span_id=span.span_id,
                    role=span.role,
                    nets=resolved_nets,
                    layer=default_layer,
                    status="blocked",
                    width_mm=0.2,
                    tune_allowed=span.constraints.tune_allowed,
                    lock=span.constraints.lock,
                    blocked_reason=f"Unknown anchor node_id '{missing_anchor}'.",
                )
            )
            continue

        # Approximate opposite waypoint coordinates for flow-through ESD side disambiguation
        first_toward = (
            (via_nodes[0].x_mm, via_nodes[0].y_mm)
            if via_nodes
            else _approx_endpoint_xy(working_board, span.end_endpoint, resolved_nets, anchor_map)
        )
        last_toward = (
            (via_nodes[-1].x_mm, via_nodes[-1].y_mm)
            if via_nodes
            else _approx_endpoint_xy(working_board, span.start_endpoint, resolved_nets, anchor_map)
        )

        corner_style: CornerStyle = span.constraints.corner_style or config.style
        eff_clr = (
            float(span.constraints.clearance_mm)
            if span.constraints.clearance_mm is not None
            else min_clr_board
        )

        if is_diff:
            pos_net, neg_net = resolved_nets[0], resolved_nets[1]
            ep_start = _resolve_diff_endpoint(
                working_board,
                span.start_endpoint,
                pos_net,
                neg_net,
                anchor_map,
                esd_by_ref_net,
                first_toward,
            )
            ep_end = _resolve_diff_endpoint(
                working_board,
                span.end_endpoint,
                pos_net,
                neg_net,
                anchor_map,
                esd_by_ref_net,
                last_toward,
            )
            if ep_start is None or ep_end is None:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=default_layer,
                        status="blocked",
                        width_mm=0.2,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        differential=True,
                        blocked_reason="; ".join(
                            _endpoint_problem(working_board, ep, pos_net, neg_net)
                            for ep, resolved in (
                                (span.start_endpoint, ep_start),
                                (span.end_endpoint, ep_end),
                            )
                            if resolved is None
                        ),
                    )
                )
                continue

            span_layer, layer_error = resolve_span_layer(
                working_board, ep_start, ep_end, via_nodes, default_layer
            )
            if ep_start.center_mm == ep_end.center_mm and not via_nodes:
                layer_error = "Start and end coincide. Select distinct endpoints."
            if layer_error:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=span_layer,
                        status="blocked",
                        width_mm=0.0,
                        differential=True,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        blocked_reason=layer_error,
                    )
                )
                continue
            width_mm, gap_mm_opt, target_z, computed_z = resolve_span_geometry(
                working_board,
                span_layer,
                is_diff=True,
                nets=resolved_nets,
                pair_name=pair_name,
                constraints=span.constraints,
            )
            gap_mm = gap_mm_opt if gap_mm_opt is not None else max(eff_clr, 0.15)
            coupled_pitch = width_mm + gap_mm
            half_pitch = 0.5 * coupled_pitch
            # Obstacle shapes already carry their own copper/hole/edge clearance.
            env_half = width_mm + 0.5 * gap_mm
            span_keepouts = config.extra_keepouts_mm + local_keepouts.get(span.span_id, ())

            # Symmetric pad fanouts at start / end when endpoints are component pads
            start_p_fan: list[Point2D] = []
            start_n_fan: list[Point2D] = []
            end_p_fan: list[Point2D] = []
            end_n_fan: list[Point2D] = []
            esd_refs: list[str] = []
            if ep_start.esd_refdes:
                esd_refs.append(ep_start.esd_refdes)
            if ep_end.esd_refdes and ep_end.esd_refdes not in esd_refs:
                esd_refs.append(ep_end.esd_refdes)

            start_c = ep_start.center_mm
            end_c = ep_end.center_mm
            start_fwd: Point2D | None = None
            end_fwd: Point2D | None = None
            p_side_start = 1.0
            p_side_end = 1.0
            start_lead, end_lead = (
                (None, None)
                if via_nodes
                else _opposed_leads(ep_start, ep_end, coupled_pitch, width_mm)
            )

            has_start_pads = ep_start.pad_p is not None and ep_start.pad_n is not None
            has_end_pads = ep_end.pad_p is not None and ep_end.pad_n is not None
            if has_start_pads:
                tgt = (via_nodes[0].x_mm, via_nodes[0].y_mm) if via_nodes else ep_end.center_mm
                start_p_fan, start_n_fan, start_c, start_fwd = _build_symmetric_diff_fanout(
                    ep_start.pad_p, ep_start.pad_n, tgt, coupled_pitch, start_lead
                )
                # Left normal of start_fwd is (-fwd_y, fwd_x)
                lnx, lny = -start_fwd[1], start_fwd[0]
                dp_dot = (start_p_fan[-1][0] - start_c[0]) * lnx + (
                    start_p_fan[-1][1] - start_c[1]
                ) * lny
                p_side_start = 1.0 if dp_dot >= 0.0 else -1.0

            if has_end_pads:
                tgt = (via_nodes[-1].x_mm, via_nodes[-1].y_mm) if via_nodes else start_c
                end_p_fan, end_n_fan, end_c, end_fwd = _build_symmetric_diff_fanout(
                    ep_end.pad_p, ep_end.pad_n, tgt, coupled_pitch, end_lead
                )
                # End fanout points *toward* start_c, so forward along the span is -end_fwd
                efx, efy = -end_fwd[0], -end_fwd[1]
                lnx, lny = -efy, efx
                dp_dot = (end_p_fan[-1][0] - end_c[0]) * lnx + (end_p_fan[-1][1] - end_c[1]) * lny
                p_side_end = 1.0 if dp_dot >= 0.0 else -1.0

            if not has_start_pads:
                bound_s = (
                    anchor_p_offset.get((str(span.start_endpoint), pos_net, neg_net))
                    if isinstance(span.start_endpoint, str)
                    else None
                )
                if bound_s is not None:
                    tgt = (via_nodes[0].x_mm, via_nodes[0].y_mm) if via_nodes else end_c
                    fx, fy = tgt[0] - start_c[0], tgt[1] - start_c[1]
                    lnx, lny = -fy, fx
                    if abs(bound_s[0] * lnx + bound_s[1] * lny) > 1e-9:
                        p_side_start = 1.0 if (bound_s[0] * lnx + bound_s[1] * lny) >= 0.0 else -1.0
                elif has_end_pads:
                    p_side_start = p_side_end
            if not has_end_pads:
                bound_e = (
                    anchor_p_offset.get((str(span.end_endpoint), pos_net, neg_net))
                    if isinstance(span.end_endpoint, str)
                    else None
                )
                if bound_e is not None:
                    src = (via_nodes[-1].x_mm, via_nodes[-1].y_mm) if via_nodes else start_c
                    fx, fy = end_c[0] - src[0], end_c[1] - src[1]
                    lnx, lny = -fy, fx
                    if abs(bound_e[0] * lnx + bound_e[1] * lny) > 1e-9:
                        p_side_end = 1.0 if (bound_e[0] * lnx + bound_e[1] * lny) >= 0.0 else -1.0
                    if not has_start_pads and bound_s is None:
                        p_side_start = p_side_end
                else:
                    p_side_end = p_side_start

            # Build layer-segmented waypoint chain (handling via_pair layer transitions)
            # Add a short straight lead-in/lead-out along start_fwd / -end_fwd when fanouts exist
            # so the offset centerline connects flush with fanout exits (zero acute hooks/loops).
            lead_mm = max(0.35, 1.5 * coupled_pitch)
            route_start_c = (
                (start_c[0] + lead_mm * start_fwd[0], start_c[1] + lead_mm * start_fwd[1])
                if start_fwd is not None
                and math.hypot(end_c[0] - start_c[0], end_c[1] - start_c[1]) > 2.5 * lead_mm
                else start_c
            )
            route_end_c = (
                (end_c[0] + lead_mm * end_fwd[0], end_c[1] + lead_mm * end_fwd[1])
                if end_fwd is not None
                and math.hypot(end_c[0] - start_c[0], end_c[1] - start_c[1]) > 2.5 * lead_mm
                else end_c
            )
            layer_chains: list[tuple[str, list[Point2D], AnchorNode | None]] = []
            cur_layer = span_layer
            cur_wps: list[Point2D] = [route_start_c]
            for vn in via_nodes:
                cur_wps.append((vn.x_mm, vn.y_mm))
                if vn.kind == "via_pair" and vn.via_to_layer and vn.via_to_layer != cur_layer:
                    layer_chains.append((cur_layer, cur_wps, vn))
                    cur_layer = vn.via_to_layer
                    cur_wps = [(vn.x_mm, vn.y_mm)]
            cur_wps.append(route_end_c)
            layer_chains.append((cur_layer, cur_wps, None))

            tracks_payload: list[dict[str, Any]] = []
            vias_payload: list[dict[str, Any]] = []
            len_p = 0.0
            len_n = 0.0
            span_blocked: str | None = None
            span_warnings: list[str] = []
            own_nets_fs = frozenset((pos_net, neg_net))
            polarity_crossover = p_side_start != p_side_end
            if polarity_crossover:
                span_warnings.append(
                    f"Differential polarity crossover detected on {span.span_id} "
                    f"({pos_net}/{neg_net}); consider a via_pair layer swap or pin-swap."
                )

            exempt_pts: list[Point2D] = []
            if ep_start.pad_p:
                exempt_pts.append((ep_start.pad_p.x_mm, ep_start.pad_p.y_mm))
            if ep_start.pad_n:
                exempt_pts.append((ep_start.pad_n.x_mm, ep_start.pad_n.y_mm))
            if ep_end.pad_p:
                exempt_pts.append((ep_end.pad_p.x_mm, ep_end.pad_p.y_mm))
            if ep_end.pad_n:
                exempt_pts.append((ep_end.pad_n.x_mm, ep_end.pad_n.y_mm))

            for chain_idx, (c_layer, wps, via_anchor) in enumerate(layer_chains):
                full_centerline: list[Point2D] = []
                for wp_i in range(len(wps) - 1):
                    pt_a, pt_b = wps[wp_i], wps[wp_i + 1]
                    obs = _build_layer_obstacle_index(
                        working_board,
                        c_layer,
                        own_nets_fs,
                        env_half,
                        eff_clr,
                        span_keepouts,
                        config.avoid_nodes_mm,
                        exempt_pts,
                    )
                    # Try relocating standalone GND vias if direct path is blocked only by them
                    if config.relocate_gnd_vias and not _path_is_clear(
                        obs, LineString((pt_a, pt_b)), env_half
                    ):
                        reloc_patches = _try_relocate_blocking_gnd_vias(
                            working_board,
                            c_layer,
                            LineString((pt_a, pt_b)),
                            env_half,
                            eff_clr,
                            patch_counter,
                        )
                        if reloc_patches:
                            working_board, _ = apply_patches_to_geometry(
                                working_board, reloc_patches
                            )
                            all_patches.extend(reloc_patches)
                            obs = _build_layer_obstacle_index(
                                working_board,
                                c_layer,
                                own_nets_fs,
                                env_half,
                                eff_clr,
                                span_keepouts,
                                config.avoid_nodes_mm,
                                exempt_pts,
                            )

                    entry_d = (
                        _dir_index_between(full_centerline[-2], full_centerline[-1])
                        if len(full_centerline) >= 2
                        else None
                    )
                    leg_pts, closest_pt = _route_octilinear_leg(
                        obs,
                        pt_a,
                        pt_b,
                        env_half,
                        entry_dir=entry_d,
                        alternate=span.span_id in alternate_spans,
                        validate_connectors=True,
                    )
                    if leg_pts is None:
                        grad = _compute_bottleneck_gradient(
                            span.span_id, obs, pt_a, pt_b, closest_pt, env_half
                        )
                        bottlenecks.append(grad)
                        span_blocked = (
                            f"Corridor pinched on {c_layer} near "
                            f"({grad.at_mm[0]:.2f}, {grad.at_mm[1]:.2f}): "
                            f"throat {grad.throat_width_mm:.2f} mm < required "
                            f"{grad.required_envelope_mm:.2f} mm."
                        )
                        break
                    if not full_centerline:
                        full_centerline.extend(leg_pts)
                    else:
                        full_centerline.extend(leg_pts[1:])

                if span_blocked is not None:
                    break

                # Prepend/append exact fanout centerline anchor points so tangents match fanout
                if chain_idx == 0 and route_start_c != start_c:
                    full_centerline = [start_c, *full_centerline]
                if chain_idx == len(layer_chains) - 1 and route_end_c != end_c:
                    full_centerline = [*full_centerline, end_c]

                # If no start fanout set p_side_start, infer from start_c -> end_c
                p_l, p_a, pl_c, n_l, n_a, nl_c = _concentric_diff_primitives(
                    full_centerline, half_pitch, p_side_start, width_mm, corner_style
                )

                # Prepend start symmetric fanout on first layer chain
                if chain_idx == 0 and start_p_fan and start_n_fan:
                    fp_l, fp_a, fp_len = _fillet_polyline_to_primitives(
                        start_p_fan, width_mm, corner_style="45deg"
                    )
                    fn_l, fn_a, fn_len = _fillet_polyline_to_primitives(
                        start_n_fan, width_mm, corner_style="45deg"
                    )
                    # Connect fanout exit to centerline offset start if slightly separated
                    if p_l:
                        p_join_end = (p_l[0][0], p_l[0][1])
                    elif p_a:
                        p_join_end = (p_a[0][0], p_a[0][1])
                    else:
                        p_join_end = start_p_fan[-1]
                    if (
                        math.hypot(
                            p_join_end[0] - start_p_fan[-1][0], p_join_end[1] - start_p_fan[-1][1]
                        )
                        > 1e-4
                    ):
                        fp_l.append(
                            [
                                round(start_p_fan[-1][0], 4),
                                round(start_p_fan[-1][1], 4),
                                round(p_join_end[0], 4),
                                round(p_join_end[1], 4),
                            ]
                        )
                        fp_len += math.hypot(
                            p_join_end[0] - start_p_fan[-1][0], p_join_end[1] - start_p_fan[-1][1]
                        )
                    if n_l:
                        n_join_end = (n_l[0][0], n_l[0][1])
                    elif n_a:
                        n_join_end = (n_a[0][0], n_a[0][1])
                    else:
                        n_join_end = start_n_fan[-1]
                    if (
                        math.hypot(
                            n_join_end[0] - start_n_fan[-1][0], n_join_end[1] - start_n_fan[-1][1]
                        )
                        > 1e-4
                    ):
                        fn_l.append(
                            [
                                round(start_n_fan[-1][0], 4),
                                round(start_n_fan[-1][1], 4),
                                round(n_join_end[0], 4),
                                round(n_join_end[1], 4),
                            ]
                        )
                        fn_len += math.hypot(
                            n_join_end[0] - start_n_fan[-1][0], n_join_end[1] - start_n_fan[-1][1]
                        )
                    p_l = fp_l + p_l
                    p_a = fp_a + p_a
                    n_l = fn_l + n_l
                    n_a = fn_a + n_a
                    pl_c += fp_len
                    nl_c += fn_len

                # Append end symmetric fanout on final layer chain
                if chain_idx == len(layer_chains) - 1 and end_p_fan and end_n_fan:
                    ep_rev = list(reversed(end_p_fan))
                    en_rev = list(reversed(end_n_fan))
                    ep_l, ep_a, ep_len = _fillet_polyline_to_primitives(
                        ep_rev, width_mm, corner_style="45deg"
                    )
                    en_l, en_a, en_len = _fillet_polyline_to_primitives(
                        en_rev, width_mm, corner_style="45deg"
                    )
                    if p_l:
                        p_tail = (p_l[-1][2], p_l[-1][3])
                    elif p_a:
                        p_tail = (p_a[-1][2], p_a[-1][3])
                    else:
                        p_tail = ep_rev[0]
                    if math.hypot(ep_rev[0][0] - p_tail[0], ep_rev[0][1] - p_tail[1]) > 1e-4:
                        p_l.append(
                            [
                                round(p_tail[0], 4),
                                round(p_tail[1], 4),
                                round(ep_rev[0][0], 4),
                                round(ep_rev[0][1], 4),
                            ]
                        )
                        pl_c += math.hypot(ep_rev[0][0] - p_tail[0], ep_rev[0][1] - p_tail[1])
                    if n_l:
                        n_tail = (n_l[-1][2], n_l[-1][3])
                    elif n_a:
                        n_tail = (n_a[-1][2], n_a[-1][3])
                    else:
                        n_tail = en_rev[0]
                    if math.hypot(en_rev[0][0] - n_tail[0], en_rev[0][1] - n_tail[1]) > 1e-4:
                        n_l.append(
                            [
                                round(n_tail[0], 4),
                                round(n_tail[1], 4),
                                round(en_rev[0][0], 4),
                                round(en_rev[0][1], 4),
                            ]
                        )
                        nl_c += math.hypot(en_rev[0][0] - n_tail[0], en_rev[0][1] - n_tail[1])
                    p_l = p_l + ep_l
                    p_a = p_a + ep_a
                    n_l = n_l + en_l
                    n_a = n_a + en_a
                    pl_c += ep_len
                    nl_c += en_len

                tracks_payload.append(
                    {
                        "net": pos_net,
                        "layer": c_layer,
                        "width_mm": width_mm,
                        "lines_mm": p_l,
                        "arcs_mm": p_a,
                    }
                )
                tracks_payload.append(
                    {
                        "net": neg_net,
                        "layer": c_layer,
                        "width_mm": width_mm,
                        "lines_mm": n_l,
                        "arcs_mm": n_a,
                    }
                )
                if chain_idx:
                    pl_c += _land_at_via(p_l, vias_payload[-2], at_start=True)
                    nl_c += _land_at_via(n_l, vias_payload[-1], at_start=True)

                # Emit symmetric via pair at via_pair anchor transition
                if via_anchor is not None and via_anchor.via_to_layer:
                    ulx = full_centerline[-1][0] - full_centerline[-2][0]
                    uly = full_centerline[-1][1] - full_centerline[-2][1]
                    ll = max(math.hypot(ulx, uly), _EPS)
                    nlx, nly = -uly / ll, ulx / ll
                    if via_anchor.heading_deg is not None:
                        angle = math.radians(via_anchor.heading_deg)
                        nlx, nly = -math.sin(angle), math.cos(angle)
                    via_half_pitch = max(
                        half_pitch, 0.5 * (DEFAULT_VIA_PAD_MM + max(eff_clr, min_clr_board) + 0.05)
                    )
                    vp_xy = (
                        via_anchor.x_mm + p_side_start * via_half_pitch * nlx,
                        via_anchor.y_mm + p_side_start * via_half_pitch * nly,
                    )
                    vn_xy = (
                        via_anchor.x_mm - p_side_start * via_half_pitch * nlx,
                        via_anchor.y_mm - p_side_start * via_half_pitch * nly,
                    )
                    vias_payload.append(
                        {
                            "net": pos_net,
                            "x_mm": round(vp_xy[0], 4),
                            "y_mm": round(vp_xy[1], 4),
                            "drill_mm": DEFAULT_VIA_DRILL_MM,
                            "pad_mm": DEFAULT_VIA_PAD_MM,
                            "start_layer": c_layer,
                            "end_layer": via_anchor.via_to_layer,
                        }
                    )
                    vias_payload.append(
                        {
                            "net": neg_net,
                            "x_mm": round(vn_xy[0], 4),
                            "y_mm": round(vn_xy[1], 4),
                            "drill_mm": DEFAULT_VIA_DRILL_MM,
                            "pad_mm": DEFAULT_VIA_PAD_MM,
                            "start_layer": c_layer,
                            "end_layer": via_anchor.via_to_layer,
                        }
                    )

                    pl_c += _land_at_via(p_l, vias_payload[-2], at_start=False)
                    nl_c += _land_at_via(n_l, vias_payload[-1], at_start=False)
                len_p += pl_c
                len_n += nl_c

            if span_blocked is not None:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=span_layer,
                        status="blocked",
                        width_mm=width_mm,
                        gap_mm=gap_mm,
                        target_impedance_ohm=target_z,
                        computed_impedance_ohm=computed_z,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        differential=True,
                        polarity_crossover=polarity_crossover,
                        esd_split_refdes=tuple(esd_refs),
                        warnings=tuple(span_warnings),
                        blocked_reason=span_blocked,
                    )
                )
                continue

            patch_counter[0] += 1
            span_patch = AdditivePatch(
                patch_id=f"anchor_span_{span.span_id}_{patch_counter[0]}",
                kind=PatchKind.ROUTE_ANCHOR_SPAN,
                net=pos_net,
                layer=span_layer,
                params={
                    "span_id": span.span_id,
                    "role": span.role,
                    "lock": bool(span.constraints.lock),
                    "replace_existing_span": False,
                    "tracks_mm": tracks_payload,
                    "diff_pair": {
                        "pair": pair_name,
                        "pos_net": pos_net,
                        "neg_net": neg_net,
                        "width_mm": width_mm,
                        "gap_mm": gap_mm,
                        "target_zdiff_ohm": target_z,
                    },
                    "vias_mm": vias_payload,
                },
                rationale=(
                    f"Routed differential {span.role} span '{span.span_id}' ({pos_net}/{neg_net}) "
                    f"on {span_layer} at W={width_mm:.3f}mm, S={gap_mm:.3f}mm."
                ),
            )
            working_board, _ = apply_patches_to_geometry(working_board, [span_patch])
            all_patches.append(span_patch)
            routed_nets_all.update(resolved_nets)

            # Record bound P/N landing offset at anchor endpoints for downstream connected spans
            if isinstance(span.start_endpoint, str) and span.start_endpoint in anchor_map:
                p_tracks = [t for t in tracks_payload if t["net"] == pos_net]
                if p_tracks:
                    pt0 = None
                    if p_tracks[0]["lines_mm"]:
                        pt0 = (p_tracks[0]["lines_mm"][0][0], p_tracks[0]["lines_mm"][0][1])
                    elif p_tracks[0]["arcs_mm"]:
                        pt0 = (p_tracks[0]["arcs_mm"][0][0], p_tracks[0]["arcs_mm"][0][1])
                    if pt0 is not None:
                        an = anchor_map[span.start_endpoint]
                        anchor_p_offset.setdefault(
                            (span.start_endpoint, pos_net, neg_net),
                            (pt0[0] - an.x_mm, pt0[1] - an.y_mm),
                        )
            if isinstance(span.end_endpoint, str) and span.end_endpoint in anchor_map:
                p_tracks = [t for t in tracks_payload if t["net"] == pos_net]
                if p_tracks:
                    pt1 = None
                    if p_tracks[-1]["lines_mm"]:
                        pt1 = (p_tracks[-1]["lines_mm"][-1][2], p_tracks[-1]["lines_mm"][-1][3])
                    elif p_tracks[-1]["arcs_mm"]:
                        pt1 = (p_tracks[-1]["arcs_mm"][-1][2], p_tracks[-1]["arcs_mm"][-1][3])
                    if pt1 is not None:
                        an = anchor_map[span.end_endpoint]
                        anchor_p_offset[(span.end_endpoint, pos_net, neg_net)] = (
                            pt1[0] - an.x_mm,
                            pt1[1] - an.y_mm,
                        )

            bbox = _compute_tracks_bbox(tracks_payload)
            lengths_map = {pos_net: round(len_p, 4), neg_net: round(len_n, 4)}
            span_reports.append(
                SpanReport(
                    span_id=span.span_id,
                    role=span.role,
                    nets=resolved_nets,
                    layer=span_layer,
                    status="routed",
                    width_mm=width_mm,
                    gap_mm=gap_mm,
                    target_impedance_ohm=target_z,
                    computed_impedance_ohm=computed_z,
                    length_mm_by_net=lengths_map,
                    bbox_mm=bbox,
                    tune_allowed=span.constraints.tune_allowed,
                    lock=span.constraints.lock,
                    differential=True,
                    polarity_crossover=polarity_crossover,
                    esd_split_refdes=tuple(esd_refs),
                    vias_added=len(vias_payload),
                    warnings=tuple(span_warnings),
                )
            )
            if pair_name:
                diff_pairs_meta[pair_name] = {
                    "pair": pair_name,
                    "pos_net": pos_net,
                    "neg_net": neg_net,
                    "width_mm": width_mm,
                    "gap_mm": gap_mm,
                    "target_zdiff_ohm": target_z,
                }
            if bbox is not None:
                span_ledgers.append(
                    {
                        "span_id": span.span_id,
                        "role": span.role,
                        "nets": list(resolved_nets),
                        "bbox_mm": list(bbox),
                        "tune_allowed": span.constraints.tune_allowed,
                        "length_mm_by_net": lengths_map,
                        "group_id": pair_name or span.span_id,
                    }
                )
            warnings.extend(span_warnings)

        else:
            # Single-ended / debug / multi-bit bus group routing
            ep_start_se = _resolve_se_endpoint(
                working_board,
                span.start_endpoint,
                resolved_nets,
                anchor_map,
                esd_by_ref_net,
                first_toward,
            )
            ep_end_se = _resolve_se_endpoint(
                working_board,
                span.end_endpoint,
                resolved_nets,
                anchor_map,
                esd_by_ref_net,
                last_toward,
            )
            if ep_start_se is None or ep_end_se is None:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=default_layer,
                        status="blocked",
                        width_mm=0.2,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        blocked_reason=(
                            "Could not resolve start or end endpoint for single-ended span."
                        ),
                    )
                )
                continue

            span_layer, layer_error = resolve_span_layer(
                working_board, ep_start_se, ep_end_se, via_nodes, default_layer
            )
            if layer_error:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=span_layer,
                        status="blocked",
                        width_mm=0.0,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        blocked_reason=layer_error,
                    )
                )
                continue
            width_mm, gap_mm_opt, target_z, computed_z = resolve_span_geometry(
                working_board,
                span_layer,
                is_diff=False,
                nets=resolved_nets,
                pair_name=None,
                constraints=span.constraints,
            )
            lane_pitch = width_mm + (gap_mm_opt if gap_mm_opt is not None else max(eff_clr, 0.2))
            env_half = 0.5 * width_mm

            esd_refs_se: list[str] = []
            if ep_start_se.esd_refdes:
                esd_refs_se.append(ep_start_se.esd_refdes)
            if ep_end_se.esd_refdes and ep_end_se.esd_refdes not in esd_refs_se:
                esd_refs_se.append(ep_end_se.esd_refdes)

            tracks_payload_se: list[dict[str, Any]] = []
            vias_payload_se: list[dict[str, Any]] = []
            lengths_se: dict[str, float] = {}
            span_blocked_se: str | None = None

            # Compute perpendicular lane offset vector at anchors for multi-bit bus spacing
            dx_span = ep_end_se.center_mm[0] - ep_start_se.center_mm[0]
            dy_span = ep_end_se.center_mm[1] - ep_start_se.center_mm[1]
            span_d = max(math.hypot(dx_span, dy_span), _EPS)
            bus_nx, bus_ny = -dy_span / span_d, dx_span / span_d

            n_nets = len(resolved_nets)
            temp_board = copy.deepcopy(working_board)
            span_reloc_patches: list[AdditivePatch] = []

            for net_idx, net_name in enumerate(resolved_nets):
                lane_offset = (net_idx - 0.5 * (n_nets - 1)) * lane_pitch
                if net_name in ep_start_se.pads_by_net:
                    sp = ep_start_se.pads_by_net[net_name]
                    s_pt: Point2D = (sp.x_mm, sp.y_mm)
                else:
                    s_pt = (
                        ep_start_se.center_mm[0] + lane_offset * bus_nx,
                        ep_start_se.center_mm[1] + lane_offset * bus_ny,
                    )
                if net_name in ep_end_se.pads_by_net:
                    ep_p = ep_end_se.pads_by_net[net_name]
                    e_pt: Point2D = (ep_p.x_mm, ep_p.y_mm)
                else:
                    e_pt = (
                        ep_end_se.center_mm[0] + lane_offset * bus_nx,
                        ep_end_se.center_mm[1] + lane_offset * bus_ny,
                    )

                layer_chains_se: list[tuple[str, list[Point2D], AnchorNode | None]] = []
                cur_layer = span_layer
                cur_wps = [s_pt]
                for vn in via_nodes:
                    wp_pt = (vn.x_mm + lane_offset * bus_nx, vn.y_mm + lane_offset * bus_ny)
                    cur_wps.append(wp_pt)
                    if vn.kind == "via_pair" and vn.via_to_layer and vn.via_to_layer != cur_layer:
                        layer_chains_se.append((cur_layer, cur_wps, vn))
                        cur_layer = vn.via_to_layer
                        cur_wps = [wp_pt]
                cur_wps.append(e_pt)
                layer_chains_se.append((cur_layer, cur_wps, None))

                net_total_len = 0.0
                net_tracks_temp: list[dict[str, Any]] = []
                net_vias_temp: list[dict[str, Any]] = []

                for c_layer, wps, via_anchor in layer_chains_se:
                    full_poly: list[Point2D] = []
                    for wp_i in range(len(wps) - 1):
                        pt_a, pt_b = wps[wp_i], wps[wp_i + 1]
                        obs = _build_layer_obstacle_index(
                            temp_board,
                            c_layer,
                            frozenset((net_name,)),
                            env_half,
                            eff_clr,
                            config.extra_keepouts_mm,
                            config.avoid_nodes_mm,
                            (s_pt, e_pt),
                        )
                        if config.relocate_gnd_vias and not _path_is_clear(
                            obs, LineString((pt_a, pt_b)), env_half
                        ):
                            reloc_patches = _try_relocate_blocking_gnd_vias(
                                temp_board,
                                c_layer,
                                LineString((pt_a, pt_b)),
                                env_half,
                                eff_clr,
                                patch_counter,
                            )
                            if reloc_patches:
                                temp_board, _ = apply_patches_to_geometry(temp_board, reloc_patches)
                                span_reloc_patches.extend(reloc_patches)
                                obs = _build_layer_obstacle_index(
                                    temp_board,
                                    c_layer,
                                    frozenset((net_name,)),
                                    env_half,
                                    eff_clr,
                                    config.extra_keepouts_mm,
                                    config.avoid_nodes_mm,
                                    (s_pt, e_pt),
                                )
                        entry_d = (
                            _dir_index_between(full_poly[-2], full_poly[-1])
                            if len(full_poly) >= 2
                            else None
                        )
                        leg_pts, closest_pt = _route_octilinear_leg(
                            obs, pt_a, pt_b, env_half, entry_dir=entry_d
                        )
                        if leg_pts is None:
                            grad = _compute_bottleneck_gradient(
                                span.span_id, obs, pt_a, pt_b, closest_pt, env_half
                            )
                            bottlenecks.append(grad)
                            span_blocked_se = (
                                f"Net '{net_name}' pinched on {c_layer} near "
                                f"({grad.at_mm[0]:.2f}, {grad.at_mm[1]:.2f}): "
                                f"throat {grad.throat_width_mm:.2f} mm < required "
                                f"{grad.required_envelope_mm:.2f} mm."
                            )
                            break
                        if not full_poly:
                            full_poly.extend(leg_pts)
                        else:
                            full_poly.extend(leg_pts[1:])

                    if span_blocked_se is not None:
                        break

                    l_mm, a_mm, seg_total = _fillet_polyline_to_primitives(
                        full_poly, width_mm, corner_style=corner_style
                    )
                    net_tracks_temp.append(
                        {
                            "net": net_name,
                            "layer": c_layer,
                            "width_mm": width_mm,
                            "lines_mm": l_mm,
                            "arcs_mm": a_mm,
                        }
                    )
                    net_total_len += seg_total
                    if via_anchor is not None and via_anchor.via_to_layer:
                        vx, vy = full_poly[-1]
                        net_vias_temp.append(
                            {
                                "net": net_name,
                                "x_mm": round(vx, 4),
                                "y_mm": round(vy, 4),
                                "drill_mm": DEFAULT_VIA_DRILL_MM,
                                "pad_mm": DEFAULT_VIA_PAD_MM,
                                "start_layer": c_layer,
                                "end_layer": via_anchor.via_to_layer,
                            }
                        )

                if span_blocked_se is not None:
                    break

                # Commit this net to temp_board so subsequent nets in the bus avoid it!
                temp_patch = AdditivePatch(
                    patch_id=f"_tmp_{span.span_id}_{net_idx}",
                    kind=PatchKind.ROUTE_ANCHOR_SPAN,
                    net=net_name,
                    layer=span_layer,
                    params={
                        "span_id": span.span_id,
                        "role": span.role,
                        "lock": bool(span.constraints.lock),
                        "tracks_mm": net_tracks_temp,
                        "vias_mm": net_vias_temp,
                    },
                )
                temp_board, _ = apply_patches_to_geometry(temp_board, [temp_patch])
                tracks_payload_se.extend(net_tracks_temp)
                vias_payload_se.extend(net_vias_temp)
                lengths_se[net_name] = round(net_total_len, 4)

            if span_blocked_se is not None:
                span_reports.append(
                    SpanReport(
                        span_id=span.span_id,
                        role=span.role,
                        nets=resolved_nets,
                        layer=span_layer,
                        status="blocked",
                        width_mm=width_mm,
                        gap_mm=gap_mm_opt,
                        target_impedance_ohm=target_z,
                        computed_impedance_ohm=computed_z,
                        tune_allowed=span.constraints.tune_allowed,
                        lock=span.constraints.lock,
                        esd_split_refdes=tuple(esd_refs_se),
                        blocked_reason=span_blocked_se,
                    )
                )
                continue

            if span_reloc_patches:
                working_board, _ = apply_patches_to_geometry(working_board, span_reloc_patches)
                all_patches.extend(span_reloc_patches)

            patch_counter[0] += 1
            span_patch = AdditivePatch(
                patch_id=f"anchor_span_{span.span_id}_{patch_counter[0]}",
                kind=PatchKind.ROUTE_ANCHOR_SPAN,
                net=resolved_nets[0],
                layer=span_layer,
                params={
                    "span_id": span.span_id,
                    "role": span.role,
                    "lock": bool(span.constraints.lock),
                    "replace_existing_span": False,
                    "tracks_mm": tracks_payload_se,
                    "vias_mm": vias_payload_se,
                },
                rationale=(
                    f"Routed single-ended/bus {span.role} span '{span.span_id}' "
                    f"({', '.join(resolved_nets)}) on {span_layer} at W={width_mm:.3f}mm."
                ),
            )
            working_board, _ = apply_patches_to_geometry(working_board, [span_patch])
            all_patches.append(span_patch)
            routed_nets_all.update(resolved_nets)
            bbox_se = _compute_tracks_bbox(tracks_payload_se)

            span_reports.append(
                SpanReport(
                    span_id=span.span_id,
                    role=span.role,
                    nets=resolved_nets,
                    layer=span_layer,
                    status="routed",
                    width_mm=width_mm,
                    gap_mm=gap_mm_opt,
                    target_impedance_ohm=target_z,
                    computed_impedance_ohm=computed_z,
                    length_mm_by_net=lengths_se,
                    bbox_mm=bbox_se,
                    tune_allowed=span.constraints.tune_allowed,
                    lock=span.constraints.lock,
                    esd_split_refdes=tuple(esd_refs_se),
                    vias_added=len(vias_payload_se),
                )
            )
            if bbox_se is not None:
                span_ledgers.append(
                    {
                        "span_id": span.span_id,
                        "role": span.role,
                        "nets": list(resolved_nets),
                        "bbox_mm": list(bbox_se),
                        "tune_allowed": span.constraints.tune_allowed,
                        "length_mm_by_net": lengths_se,
                        "group_id": span.span_id,
                    }
                )

    # Tune only explicitly eligible portions of fully routed paths.
    meander_plan_dict: dict[str, Any] | None = None
    equal_groups_meta: list[dict[str, Any]] = []
    tuning_errors: list[dict[str, Any]] = []
    tuning_blocked = False
    routed_spans = [s for s in span_reports if s.status == "routed"]

    if (
        routed_spans
        and len(routed_spans) == len(span_reports)
        and any(s.tune_allowed for s in routed_spans)
    ):
        # A shared route request does not make independent single-net spans a bus.
        # Keep each explicit multi-lane span set separate from the differential pairs.
        groups: list[tuple[str | None, tuple[str, ...]]] = [
            (pair["pair"], (pair["pos_net"], pair["neg_net"])) for pair in diff_pairs_meta.values()
        ]
        buses = dict.fromkeys(
            tuple(sorted(set(s.nets)))
            for s in routed_spans
            if not s.differential and len(s.nets) > 1
        )
        groups.extend((None, nets) for nets in buses if len(nets) > 1)
        configs = []
        for pair, nets in groups:
            ledgers = tuple(
                row
                for row in span_ledgers
                if set(row["nets"]) == set(nets) and (not pair or row["group_id"] == pair)
            )
            boxes = tuple(tuple(row["bbox_mm"]) for row in ledgers if row["tune_allowed"])
            if not boxes:
                continue
            configs.append(
                MeanderConfig(
                    nets=nets,
                    pair=pair,
                    mode="intra_pair_bump" if pair else "bus_group",
                    style=config.style,
                    spacing_ratio=config.spacing_ratio,
                    min_amplitude_mm=config.min_amplitude_mm,
                    acceptable_tolerance_mm=config.acceptable_tolerance_mm,
                    relocate_gnd_vias=config.relocate_gnd_vias,
                    allow_via_between_pads=config.allow_via_between_pads,
                    avoid_nodes_mm=config.avoid_nodes_mm,
                    extra_keepouts_mm=config.extra_keepouts_mm,
                    match_scope=config.match_scope,
                    allowed_span_bboxes_mm=boxes,
                    span_ledgers=ledgers,
                )
            )
        plans = plan_multi_pair_meanders(working_board, configs) if configs else []
        for plan in plans:
            failed = plan.status not in ("planned", "already_matched")
            tuning_blocked |= failed
            if failed or not plan.rule_check_passed:
                tuning_errors.append(
                    {
                        "rule_id": "PAIR_TUNING" if plan.mode != "bus_group" else "BUS_TUNING",
                        "blocking": True,
                        "severity": "error",
                        "nets": list(plan.target_nets),
                        "message": plan.blocked_reason or "Length matching failed rule checks.",
                    }
                )
        if tuning_errors:
            # A failed sibling must not leak executable edits through nested summaries.
            plans = []
        if len(plans) == 1:
            meander_plan_dict = plans[0].to_compact_dict()
        elif plans:
            meander_plan_dict = {"pairs": [m.to_compact_dict() for m in plans]}
        for m_plan in plans:
            equal_groups_meta.extend(m_plan.equal_groups)
            if m_plan.status == "planned" and m_plan.patches:
                working_board, _ = apply_patches_to_geometry(working_board, m_plan.patches)
                all_patches.extend(m_plan.patches)

    # Run diff_geometry_rules self-check on the final in-memory patched board
    rule_check_passed = True
    rule_findings_dicts: list[dict[str, Any]] = []
    if routed_nets_all:
        # An explicitly bound pair can have no naming convention at all. Retain
        # unrelated pairs for aggressor checks, but never re-pair a selected leg.
        pairs = [(row["pair"], row["pos_net"], row["neg_net"]) for row in diff_pairs_meta.values()]
        report = evaluate_diff_geometry_rules(
            working_board,
            nets=sorted(routed_nets_all),
            pairs=with_declared_pairs(working_board, pairs) if pairs else None,
        )
        rule_findings_dicts = [f.to_dict() for f in report.findings]
        rule_check_passed = not any(f.blocking for f in report.findings)

    n_routed = len(routed_spans)
    n_total = len(span_reports)
    if tuning_errors:
        # Non-differential topology can be complete but fail its self-check.
        # Preserve that distinction, withholding the entire batch in either case.
        overall_status = "blocked" if tuning_blocked else "planned"
        blocked_reason = "; ".join(error["message"] for error in tuning_errors)
        rule_findings_dicts.extend(tuning_errors)
        rule_check_passed = False
        all_patches.clear()
        meander_plan_dict = None
    elif n_routed == n_total and n_total > 0:
        overall_status = "planned"
        blocked_reason = None
    elif n_routed > 0:
        overall_status = "partial"
        blocked_reason = "; ".join(
            f"{s.span_id}: {s.blocked_reason}" for s in span_reports if s.blocked_reason
        )
    else:
        overall_status = "blocked"
        blocked_reason = (
            "; ".join(f"{s.span_id}: {s.blocked_reason}" for s in span_reports if s.blocked_reason)
            or "All spans blocked."
        )

    return AnchorRoutePlan(
        status=overall_status,
        match_scope=config.match_scope,
        spans=tuple(span_reports),
        patches=tuple(all_patches),
        bottleneck_gradients=tuple(bottlenecks),
        meander_plan=meander_plan_dict,
        rule_check_passed=rule_check_passed and overall_status == "planned",
        rule_check_findings=tuple(rule_findings_dicts),
        diff_pairs=tuple(diff_pairs_meta.values()),
        equal_groups=tuple(equal_groups_meta),
        esd_pin_pairs=esd_pin_pairs_dicts,
        warnings=tuple(warnings),
        blocked_reason=blocked_reason,
    )

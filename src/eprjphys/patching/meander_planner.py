"""Deterministic differential length-matching (arc & 45-deg serpentine/bump) planner.

Generates exact, C1-tangent arc or 45-degree serpentine/bump `AdditivePatch` edits
with strictly locked uniform trunk trace width, analytic `corridor.Scene` obstacle
clearance, per-layer `impedance` / `si_route` wave-speed skew conversion, and
optional `diff_geometry_rules` SI keepout & rule self-check integration.
"""

from __future__ import annotations

import heapq
import importlib
import inspect
import math
import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import shapely as shp
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.ir import BoardGeometry, Component, Pad, Point2D, TraceSegment, Via
from eprjphys.core.net_classification import (
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.patching.corridor import Scene, _on_layer, _region
from eprjphys.patching.coupled_meander import (
    _append_local_single_trace_bump as _append_local_single_trace_bump,
)
from eprjphys.patching.coupled_meander import (
    _build_coupled_45deg_offset_vertices as _build_coupled_45deg_offset_vertices,
)
from eprjphys.patching.coupled_meander import (
    _build_coupled_arc_centerline as _build_coupled_arc_centerline,
)
from eprjphys.patching.coupled_meander import (
    _build_coupled_leg_meander as _build_coupled_leg_meander,
)
from eprjphys.patching.coupled_meander import (
    _check_coupled_pair_clear as _check_coupled_pair_clear,
)
from eprjphys.patching.coupled_meander import (
    _corridor_side_clearance_order as _corridor_side_clearance_order,
)
from eprjphys.patching.coupled_meander import (
    _coupled_miter45_amp_for_delta as _coupled_miter45_amp_for_delta,
)
from eprjphys.patching.coupled_meander import (
    _coupled_miter45_wave_metrics as _coupled_miter45_wave_metrics,
)
from eprjphys.patching.coupled_meander import (
    _coupled_wave_candidates as _coupled_wave_candidates,
)
from eprjphys.patching.coupled_meander import (
    _CoupledPairCandidate as _CoupledPairCandidate,
)
from eprjphys.patching.coupled_meander import (
    _emit_coupled_pair_patches as _emit_coupled_pair_patches,
)
from eprjphys.patching.coupled_meander import (
    _find_coupled_segment_pairs as _find_coupled_segment_pairs,
)
from eprjphys.patching.coupled_meander import (
    _inline_skew_bump_specs as _inline_skew_bump_specs,
)
from eprjphys.patching.coupled_meander import (
    _make_partner_filtered_board as _make_partner_filtered_board,
)
from eprjphys.patching.coupled_meander import (
    _plan_coupled_concentric_meander as _plan_coupled_concentric_meander,
)
from eprjphys.patching.coupled_meander import (
    _search_coupled_on_pair as _search_coupled_on_pair,
)
from eprjphys.patching.coupled_meander import (
    _solve_reduced_arc_alpha as _solve_reduced_arc_alpha,
)
from eprjphys.patching.coupled_meander import (
    _try_coupled_with_gnd_via_relocation as _try_coupled_with_gnd_via_relocation,
)
from eprjphys.patching.line_edits import line_values
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import _discretize_arc_mm, apply_patches_to_geometry
from eprjphys.solvers.impedance import (
    _resolve_layer_transmission_geometry,
    detect_differential_pairs,
    detect_topology_diff_pairs,
    propagation_delay_ps,
)
from eprjphys.solvers.si_route import build_lane
from eprjphys.solvers.stitch_coverage import pad_shape

MeanderStyle = Literal["arc", "45deg"]
MeanderMode = Literal["intra_pair_bump", "coupled_meander", "single_net", "bus_group"]
CoupledTopology = Literal["auto", "single_sided", "bidirectional"]
MatchScope = Literal["path_cumulative", "per_span"]

_MIN_LEAD_MM = 0.05
_EPS = 1.0e-9
_STANDALONE_VIA_PAD_CLEAR_MM = 0.85
_RELOCATED_VIA_OBSTACLE_CLEAR_MM = 0.80
_REDUNDANT_GND_VIA_RADIUS_MM = 4.0
_RETURN_GND_PAD_RATIO = 2.0
_RETURN_GND_PAD_MIN_MM = 0.45

_ESD_REF_RE = re.compile(r"^(?:D|ESD|TVS|VR|ZD)\d+[A-Z]?$", re.I)
_ESD_DESC_RE = re.compile(
    r"ESD|TVS|USBLC|SRV05|RCLAMP|TPD[12468]E|PRTR5V|IP42\d+|SP05\d+|PESD|ECM[F]?\d+",
    re.I,
)
_XTAL_REF_RE = re.compile(r"^(?:X|Y|XTAL|OSC)\d+[A-Z]?$", re.I)
_XTAL_DESC_RE = re.compile(
    r"CRYSTAL|XTAL|OSCILLATOR|RESONATOR|TCXO|VCXO|XO\b|HC-?49|"
    r"SMD[-_ ]?(?:3225|2520|2016|1612|5032|7050)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class MeanderConfig:
    """Configuration for deterministic differential or single-net length matching."""

    nets: tuple[str, ...] = ()
    pair: str | None = None
    mode: MeanderMode = "intra_pair_bump"
    style: MeanderStyle = "arc"
    spacing_ratio: float = 3.5
    spacing_mm: float | None = None
    min_amplitude_mm: float = 0.127
    max_amplitude_mm: float | None = None
    preferred_amplitude_mm: float | None = None
    arc_angle_deg: float = 90.0
    arc_segments: int = 8
    target_skew_ps: float | None = None
    target_delta_mm: float | None = None
    preferred_region_mm: tuple[float, float, float, float] | None = None
    extra_keepouts_mm: tuple[tuple[float, float, float], ...] = ()
    clearance_margin_mm: float = 0.02
    length_tolerance_mm: float = 0.015
    acceptable_tolerance_mm: float = 0.254
    max_edits_per_net: int = 1
    relocate_gnd_vias: bool = True
    allow_via_between_pads: bool = True
    avoid_nodes_mm: tuple[tuple[float, float, float], ...] = ()
    match_scope: MatchScope = "path_cumulative"
    allowed_span_bboxes_mm: tuple[tuple[float, float, float, float], ...] = ()
    span_ledgers: tuple[dict[str, Any], ...] = ()
    coupled_topology: CoupledTopology = "auto"
    preferred_side: Literal[1, -1] | None = None


@dataclass(frozen=True, slots=True)
class MeanderEditSummary:
    """Per-segment summary of a planned meander edit."""

    net: str
    layer: str
    style: MeanderStyle
    nominal_width_mm: float
    original_length_mm: float
    new_length_mm: float
    delta_length_mm: float
    amplitude_mm: float
    spacing_mm: float
    bumps: int
    arc_angle_deg: float
    side: int
    segment_index: int
    meander_center_mm: Point2D = (0.0, 0.0)
    arc_3pt_mm: tuple[dict[str, Any], ...] = ()
    kicad_primitives: dict[str, Any] | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "net": self.net,
            "layer": self.layer,
            "style": self.style,
            "nominal_width_mm": round(self.nominal_width_mm, 4),
            "original_length_mm": round(self.original_length_mm, 4),
            "new_length_mm": round(self.new_length_mm, 4),
            "delta_length_mm": round(self.delta_length_mm, 4),
            "amplitude_mm": round(self.amplitude_mm, 4),
            "spacing_mm": round(self.spacing_mm, 4),
            "bumps": self.bumps,
            "arc_angle_deg": round(self.arc_angle_deg, 2),
            "side": self.side,
            "segment_index": self.segment_index,
            "meander_center_mm": [
                round(self.meander_center_mm[0], 4),
                round(self.meander_center_mm[1], 4),
            ],
        }
        if self.arc_3pt_mm:
            out["arc_3pt_mm"] = [dict(a) for a in self.arc_3pt_mm]
        if self.kicad_primitives is not None:
            out["kicad_primitives"] = self.kicad_primitives
        return out


@dataclass(frozen=True, slots=True)
class MeanderPlan:
    """Complete deterministic output of `plan_meander(board, config)`."""

    status: str  # "planned" | "already_matched" | "blocked"
    mode: MeanderMode
    style: MeanderStyle
    target_nets: tuple[str, ...]
    pair_name: str | None
    layer: str | None
    nominal_width_mm: float | None
    before_skew_ps: float
    after_skew_ps: float
    before_delta_mm: float
    after_delta_mm: float
    target_delta_mm: float
    achieved_delta_mm: float
    target_skew_ps: float | None
    delay_ps_per_mm: float
    patches: tuple[AdditivePatch, ...] = ()
    edits: tuple[MeanderEditSummary, ...] = ()
    warnings: tuple[str, ...] = ()
    blocked_reason: str | None = None
    rule_check_passed: bool = True
    rule_check_findings: tuple[dict[str, Any], ...] = ()
    diff_pairs: tuple[dict[str, Any], ...] = ()
    equal_groups: tuple[dict[str, Any], ...] = ()
    esd_pin_pairs: tuple[dict[str, Any], ...] = ()
    match_scope: MatchScope = "path_cumulative"
    span_results: tuple[dict[str, Any], ...] = ()

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "mode": self.mode,
            "style": self.style,
            "target_nets": list(self.target_nets),
            "before_skew_ps": round(self.before_skew_ps, 3),
            "after_skew_ps": round(self.after_skew_ps, 3),
            "before_delta_mm": round(self.before_delta_mm, 4),
            "after_delta_mm": round(self.after_delta_mm, 4),
            "target_delta_mm": round(self.target_delta_mm, 4),
            "achieved_delta_mm": round(self.achieved_delta_mm, 4),
            "delay_ps_per_mm": round(self.delay_ps_per_mm, 4),
            "rule_check_passed": self.rule_check_passed,
        }
        if self.pair_name:
            out["pair_name"] = self.pair_name
        if self.layer:
            out["layer"] = self.layer
        if self.nominal_width_mm is not None:
            out["nominal_width_mm"] = round(self.nominal_width_mm, 4)
        if self.target_skew_ps is not None:
            out["target_skew_ps"] = round(self.target_skew_ps, 3)
        if self.patches:
            out["patches"] = [p.to_compact_dict() for p in self.patches]
        if self.edits:
            out["edits"] = [e.to_compact_dict() for e in self.edits]
        if self.warnings:
            out["warnings"] = list(self.warnings)
        if self.blocked_reason:
            out["blocked_reason"] = self.blocked_reason
        if self.rule_check_findings:
            out["rule_check_findings"] = list(self.rule_check_findings)
        if self.diff_pairs:
            out["diff_pairs"] = list(self.diff_pairs)
        if self.equal_groups:
            out["equal_groups"] = list(self.equal_groups)
        if self.esd_pin_pairs:
            out["esd_pin_pairs"] = list(self.esd_pin_pairs)
        if self.match_scope != "path_cumulative":
            out["match_scope"] = self.match_scope
        if self.span_results:
            out["span_results"] = list(self.span_results)
        return out


@dataclass(slots=True)
class _BuiltMeander:
    lines_mm: list[list[float]]
    arcs_mm: list[list[float]]
    delta_length_mm: float
    new_length_mm: float
    amplitude_mm: float
    spacing_mm: float
    bumps: int
    arc_angle_deg: float
    side: int
    center_mm: Point2D = (0.0, 0.0)


@dataclass(frozen=True, slots=True)
class _EsdPinPairInfo:
    refdes: str
    net: str
    pin_a: str
    pad_a_mm: Point2D
    pin_b: str
    pad_b_mm: Point2D
    bbox_mm: tuple[float, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "refdes": self.refdes,
            "net": self.net,
            "pin_a": self.pin_a,
            "pad_a_mm": [round(self.pad_a_mm[0], 4), round(self.pad_a_mm[1], 4)],
            "pin_b": self.pin_b,
            "pad_b_mm": [round(self.pad_b_mm[0], 4), round(self.pad_b_mm[1], 4)],
            "bbox_mm": [round(v, 4) for v in self.bbox_mm],
        }


@dataclass(frozen=True, slots=True)
class _KeepoutZone:
    geometry: BaseGeometry
    layer: str | None
    reason: str
    exempt_nets: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# Validation & Net / Pair Resolution
# ---------------------------------------------------------------------------
def _validate_config(config: MeanderConfig) -> None:
    if config.style not in ("arc", "45deg"):
        raise ValueError(f"Unsupported meander style {config.style!r}; expected 'arc' or '45deg'.")
    if config.mode not in ("intra_pair_bump", "coupled_meander", "single_net", "bus_group"):
        raise ValueError(f"Unsupported meander mode {config.mode!r}.")
    if config.coupled_topology not in ("auto", "single_sided", "bidirectional"):
        raise ValueError(
            f"Unsupported coupled_topology {config.coupled_topology!r}; "
            "expected 'auto', 'single_sided', or 'bidirectional'."
        )
    if config.preferred_side is not None and (
        isinstance(config.preferred_side, bool) or config.preferred_side not in (1, -1)
    ):
        raise ValueError(f"preferred_side must be 1, -1, or None, got {config.preferred_side!r}.")
    if config.match_scope not in ("path_cumulative", "per_span"):
        raise ValueError(
            f"Unsupported match_scope {config.match_scope!r}; "
            "expected 'path_cumulative' or 'per_span'."
        )
    if not math.isfinite(config.spacing_ratio) or config.spacing_ratio <= 0.0:
        raise ValueError(f"spacing_ratio must be positive, got {config.spacing_ratio!r}.")
    if config.spacing_mm is not None and (
        not math.isfinite(config.spacing_mm) or config.spacing_mm <= 0.0
    ):
        raise ValueError(f"spacing_mm must be positive, got {config.spacing_mm!r}.")
    if not math.isfinite(config.min_amplitude_mm) or config.min_amplitude_mm <= 0.0:
        raise ValueError(f"min_amplitude_mm must be positive, got {config.min_amplitude_mm!r}.")
    if config.max_amplitude_mm is not None and (
        not math.isfinite(config.max_amplitude_mm)
        or config.max_amplitude_mm < config.min_amplitude_mm
    ):
        raise ValueError(
            f"max_amplitude_mm ({config.max_amplitude_mm!r}) must be >= min_amplitude_mm "
            f"({config.min_amplitude_mm!r})."
        )
    if config.preferred_amplitude_mm is not None:
        if (
            not math.isfinite(config.preferred_amplitude_mm)
            or config.preferred_amplitude_mm < config.min_amplitude_mm
        ):
            raise ValueError(
                f"preferred_amplitude_mm ({config.preferred_amplitude_mm!r}) must be >= "
                f"min_amplitude_mm ({config.min_amplitude_mm!r})."
            )
        if (
            config.max_amplitude_mm is not None
            and config.preferred_amplitude_mm > config.max_amplitude_mm
        ):
            raise ValueError(
                f"preferred_amplitude_mm ({config.preferred_amplitude_mm!r}) must be <= "
                f"max_amplitude_mm ({config.max_amplitude_mm!r})."
            )
    if not math.isfinite(config.acceptable_tolerance_mm) or config.acceptable_tolerance_mm < 0.0:
        raise ValueError(
            f"acceptable_tolerance_mm must be non-negative, got {config.acceptable_tolerance_mm!r}."
        )
    if (
        not math.isfinite(config.arc_angle_deg)
        or abs(config.arc_angle_deg) <= 1.0e-3
        or abs(config.arc_angle_deg) >= 360.0
    ):
        raise ValueError(
            f"arc_angle_deg must satisfy 0 < |angle| < 360, got {config.arc_angle_deg!r}."
        )
    if config.arc_segments < 2:
        raise ValueError(f"arc_segments must be >= 2, got {config.arc_segments!r}.")
    if config.target_delta_mm is not None and (
        not math.isfinite(config.target_delta_mm) or config.target_delta_mm < 0.0
    ):
        raise ValueError(f"target_delta_mm must be non-negative, got {config.target_delta_mm!r}.")
    if config.target_skew_ps is not None and (
        not math.isfinite(config.target_skew_ps) or config.target_skew_ps < 0.0
    ):
        raise ValueError(f"target_skew_ps must be non-negative, got {config.target_skew_ps!r}.")
    if (
        isinstance(config.max_edits_per_net, bool)
        or not isinstance(config.max_edits_per_net, int)
        or config.max_edits_per_net < 1
    ):
        raise ValueError(
            f"max_edits_per_net must be an integer >= 1, got {config.max_edits_per_net!r}."
        )
    for node in config.avoid_nodes_mm:
        if (
            not isinstance(node, (list, tuple))
            or len(node) != 3
            or not all(math.isfinite(float(v)) for v in node)
            or float(node[2]) < 0.0
        ):
            raise ValueError(
                f"Invalid avoid_nodes_mm entry {node!r}; expected (x_mm, y_mm, radius_mm >= 0)."
            )
    for bb in config.allowed_span_bboxes_mm:
        if (
            not isinstance(bb, (list, tuple))
            or len(bb) != 4
            or not all(math.isfinite(float(v)) for v in bb)
        ):
            raise ValueError(
                f"Invalid allowed_span_bboxes_mm entry {bb!r}; "
                "expected (min_x, min_y, max_x, max_y)."
            )
    for ledger in config.span_ledgers:
        if not isinstance(ledger, dict):
            raise ValueError(f"Invalid span_ledgers entry {ledger!r}; expected dict.")
        bb = ledger.get("bbox_mm")
        if bb is not None and (
            not isinstance(bb, (list, tuple))
            or len(bb) != 4
            or not all(math.isfinite(float(v)) for v in bb)
        ):
            raise ValueError(f"Invalid bbox_mm in span_ledger {ledger.get('span_id')!r}: {bb!r}.")


def _detect_board_pairs(board: BoardGeometry) -> list[tuple[str, str, str]]:
    traces_by_net: dict[str, list[TraceSegment]] = {}
    for tr in board.traces:
        if tr.net:
            traces_by_net.setdefault(tr.net, []).append(tr)
    all_nets = sorted(set(traces_by_net) | set(board.nets))
    pairs = detect_differential_pairs(all_nets, explicit=True)
    already = {n for _, p, q in pairs for n in (p, q)}
    topo = detect_topology_diff_pairs(board, traces_by_net, already)
    return sorted((*pairs, *topo), key=lambda item: (item[0].upper(), item[1], item[2]))


def _resolve_target_nets(
    board: BoardGeometry, config: MeanderConfig
) -> tuple[tuple[str, ...], str | None, str | None]:
    """Return ``(nets, pair_name, error_reason)``."""
    explicit_nets = tuple(n.strip() for n in config.nets if n and n.strip())
    if config.mode == "single_net":
        if len(explicit_nets) == 1:
            return explicit_nets, None, None
        if not explicit_nets and config.pair:
            return (config.pair.strip(),), None, None
        return (), None, "single_net mode requires exactly one net in config.nets."

    # Multi-net bus group mode (DDR DQ/DQS/CA, SPI/QSPI, JTAG/SWD, multi-lane buses)
    if config.mode == "bus_group" or (len(explicit_nets) > 2 and config.mode == "intra_pair_bump"):
        dedup = tuple(dict.fromkeys(explicit_nets))
        if len(dedup) < 2 and config.span_ledgers:
            ledger_nets: list[str] = []
            for ledger in config.span_ledgers:
                for n in ledger.get("nets") or ():
                    ns = str(n).strip()
                    if ns and ns not in ledger_nets:
                        ledger_nets.append(ns)
            dedup = tuple(ledger_nets)
        if len(dedup) < 2:
            return (), None, "bus_group mode requires at least 2 distinct nets."
        return dedup, config.pair or f"BUS_{dedup[0]}", None

    # Differential modes: intra_pair_bump or coupled_meander
    if len(explicit_nets) == 2:
        if explicit_nets[0] == explicit_nets[1]:
            return (), None, "Differential pair requires two distinct nets."
        return explicit_nets, config.pair or f"{explicit_nets[0]}/{explicit_nets[1]}", None
    if len(explicit_nets) not in (0, 2):
        return (), None, f"{config.mode} requires 2 nets, got {len(explicit_nets)}."

    # If span_ledgers supplies nets when neither explicit nets nor pair were provided:
    if not explicit_nets and not config.pair and config.span_ledgers:
        ledger_nets_all: list[str] = []
        for ledger in config.span_ledgers:
            for n in ledger.get("nets") or ():
                ns = str(n).strip()
                if ns and ns not in ledger_nets_all:
                    ledger_nets_all.append(ns)
        if len(ledger_nets_all) == 2:
            return (
                (ledger_nets_all[0], ledger_nets_all[1]),
                f"{ledger_nets_all[0]}/{ledger_nets_all[1]}",
                None,
            )
        if len(ledger_nets_all) > 2:
            return tuple(ledger_nets_all), f"BUS_{ledger_nets_all[0]}", None
        if len(ledger_nets_all) == 1:
            return (ledger_nets_all[0],), None, None

    board_nets = {t.net for t in board.traces if t.net} | set(board.nets)
    if config.pair:
        raw = config.pair.strip()
        for sep in ("/", ","):
            if sep in raw:
                parts = [p.strip() for p in raw.split(sep, 1)]
                if len(parts) == 2 and parts[0] in board_nets and parts[1] in board_nets:
                    return (parts[0], parts[1]), raw, None
        pairs = _detect_board_pairs(board)
        needle = raw.upper()
        needle_norm = needle.rstrip("_-./ ")
        for pname, pnet, nnet in pairs:
            if needle in {pname.upper(), pnet.upper(), nnet.upper(), f"{pnet}/{nnet}".upper()}:
                return (pnet, nnet), pname, None
            if (
                needle_norm
                and pnet.upper().startswith(needle_norm)
                and nnet.upper().startswith(needle_norm)
            ):
                return (pnet, nnet), pname, None
        return (), None, f"Could not resolve differential pair {config.pair!r} on board."

    pairs = _detect_board_pairs(board)
    if not pairs:
        return (), None, "No differential pairs detected on board."
    if len(pairs) == 1:
        pname, pnet, nnet = pairs[0]
        return (pnet, nnet), pname, None
    # Deterministic selection of the pair with largest length mismatch when unspecified.
    best_pair = max(
        pairs,
        key=lambda item: abs(_net_length_mm(board, item[1]) - _net_length_mm(board, item[2])),
    )
    return (best_pair[1], best_pair[2]), best_pair[0], None


# ---------------------------------------------------------------------------
# Strict Uniform Trunk Width & Wave Speed / Skew Measurement
# ---------------------------------------------------------------------------
def _chord_length(seg: TraceSegment) -> float:
    return math.hypot(seg.end_mm[0] - seg.start_mm[0], seg.end_mm[1] - seg.start_mm[1])


def _seg_length(seg: TraceSegment) -> float:
    return seg.path_length_mm


def _net_length_mm(board: BoardGeometry, net: str) -> float:
    return sum(_seg_length(t) for t in board.traces if t.net == net)


def _trunk_nominal_width_mm(board: BoardGeometry, net: str, layer: str) -> float | None:
    """Length-weighted mode (or median fallback) trace width on ``(net, layer)``.

    NEVER widens or narrows: locks generated meander primitives to the trunk's
    existing nominal width.
    """
    items: list[tuple[float, float]] = []  # (width_mm, length_mm)
    for t in board.traces:
        if t.net == net and t.layer == layer and t.width_mm > 0.0:
            length = _seg_length(t)
            if length > 1.0e-6:
                items.append((float(t.width_mm), length))
    if not items:
        return None

    total_len = sum(length for _, length in items)
    buckets: dict[float, list[tuple[float, float]]] = {}
    for w, length in items:
        buckets.setdefault(round(w, 4), []).append((w, length))

    best_key, best_group = max(
        buckets.items(),
        key=lambda kv: (sum(length for _, length in kv[1]), -kv[0]),
    )
    best_len = sum(length for _, length in best_group)
    if best_len >= 0.4 * total_len:
        return sum(w * length for w, length in best_group) / best_len

    # Fallback: length-weighted median.
    items.sort(key=lambda pair: pair[0])
    half = 0.5 * total_len
    acc = 0.0
    for w, length in items:
        acc += length
        if acc >= half:
            return w
    return items[-1][0]


def _layer_delay_ps_per_mm(
    board: BoardGeometry, layer: str, width_mm: float
) -> tuple[float, float]:
    """Return ``(delay_ps_per_mm, h_diel_mm)`` from layer transmission geometry."""
    geom = _resolve_layer_transmission_geometry(board, layer)
    _, eps_eff = geom.z0(max(width_mm, 0.05))
    return propagation_delay_ps(1.0, eps_eff), float(geom.h_mm)


def _detect_esd_pin_pairs(board: BoardGeometry) -> list[_EsdPinPairInfo]:
    """Detect flow-through ESD same-net pin pairs via `diff_geometry_rules` or local fallback."""
    mod = _load_diff_geometry_rules()
    if mod is not None and hasattr(mod, "detect_flow_through_esd_pairs"):
        try:
            raw_pairs = mod.detect_flow_through_esd_pairs(board)
        except Exception:
            raw_pairs = None
        if raw_pairs:
            parsed: list[_EsdPinPairInfo] = []
            for item in raw_pairs:
                if isinstance(item, dict):
                    refdes = str(item.get("refdes") or "")
                    net = str(item.get("net") or "")
                    pin_a = str(item.get("pin_a") or "")
                    pin_b = str(item.get("pin_b") or "")
                    pa = item.get("pad_a_mm")
                    pb = item.get("pad_b_mm")
                    bb = item.get("bbox_mm")
                else:
                    refdes = str(getattr(item, "refdes", "") or "")
                    net = str(getattr(item, "net", "") or "")
                    pin_a = str(getattr(item, "pin_a", "") or "")
                    pin_b = str(getattr(item, "pin_b", "") or "")
                    pa = getattr(item, "pad_a_mm", None)
                    pb = getattr(item, "pad_b_mm", None)
                    bb = getattr(item, "bbox_mm", None)
                if (
                    refdes
                    and net
                    and isinstance(pa, (list, tuple))
                    and len(pa) == 2
                    and isinstance(pb, (list, tuple))
                    and len(pb) == 2
                ):
                    pad_a_pt = (float(pa[0]), float(pa[1]))
                    pad_b_pt = (float(pb[0]), float(pb[1]))
                    if isinstance(bb, (list, tuple)) and len(bb) == 4:
                        bbox = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                    else:
                        bbox = (
                            min(pad_a_pt[0], pad_b_pt[0]) - 0.5,
                            min(pad_a_pt[1], pad_b_pt[1]) - 0.5,
                            max(pad_a_pt[0], pad_b_pt[0]) + 0.5,
                            max(pad_a_pt[1], pad_b_pt[1]) + 0.5,
                        )
                    parsed.append(
                        _EsdPinPairInfo(
                            refdes=refdes,
                            net=net,
                            pin_a=pin_a,
                            pad_a_mm=pad_a_pt,
                            pin_b=pin_b,
                            pad_b_mm=pad_b_pt,
                            bbox_mm=bbox,
                        )
                    )
            if parsed:
                return parsed

    # Local fallback: detect multi-pin D*/ESD*/TVS*/USBLC* parts with 2 pins sharing a signal net.
    comp_by_ref = {c.refdes: c for c in board.components}
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for pad in board.pads:
        if pad.refdes and not pad.is_placeholder:
            pads_by_ref[pad.refdes].append(pad)

    out: list[_EsdPinPairInfo] = []
    for refdes, comp_pads in sorted(pads_by_ref.items()):
        comp = comp_by_ref.get(refdes)
        if comp is not None and comp.dnp:
            continue
        if len(comp_pads) < 2 or len(comp_pads) > 16:
            continue
        desc = (
            " ".join(
                filter(
                    None,
                    (comp.footprint, comp.footprint_name, comp.value, comp.part_class),
                )
            )
            if comp is not None
            else ""
        )
        is_esd_like = bool(_ESD_REF_RE.match(refdes)) or bool(desc and _ESD_DESC_RE.search(desc))
        if not is_esd_like:
            continue

        xs = [p.x_mm for p in comp_pads]
        ys = [p.y_mm for p in comp_pads]
        max_hw = max((0.5 * max(p.width_mm, 0.2) for p in comp_pads), default=0.3)
        max_hh = max((0.5 * max(p.height_mm, 0.2) for p in comp_pads), default=0.3)
        bbox = (min(xs) - max_hw, min(ys) - max_hh, max(xs) + max_hw, max(ys) + max_hh)

        by_net: dict[str, list[Pad]] = defaultdict(list)
        for p in comp_pads:
            if (
                not p.net
                or is_unassigned_net_name(p.net)
                or is_ground_like_net(p.net)
                or is_power_or_supply_net(p.net)
            ):
                continue
            ni = board.nets.get(p.net)
            if ni is not None and (ni.is_ground or ni.is_power):
                continue
            by_net[p.net].append(p)

        for net_name, net_pads in sorted(by_net.items()):
            # Deduplicate multi-layer pad entries sharing the same pin identifier.
            unique_by_pin: dict[str, Pad] = {}
            for p in net_pads:
                pin_key = p.pin or f"{round(p.x_mm, 3)}:{round(p.y_mm, 3)}"
                unique_by_pin.setdefault(pin_key, p)
            pins_sorted = sorted(unique_by_pin.items(), key=lambda kv: kv[0])
            if len(pins_sorted) != 2:
                continue
            (pin_a, pad_a), (pin_b, pad_b) = pins_sorted
            pt_a = (float(pad_a.x_mm), float(pad_a.y_mm))
            pt_b = (float(pad_b.x_mm), float(pad_b.y_mm))
            if math.dist(pt_a, pt_b) <= 0.1:
                continue
            out.append(
                _EsdPinPairInfo(
                    refdes=refdes,
                    net=net_name,
                    pin_a=pin_a,
                    pad_a_mm=pt_a,
                    pin_b=pin_b,
                    pad_b_mm=pt_b,
                    bbox_mm=bbox,
                )
            )
    return out


def _net_delay_ps_fallback(board: BoardGeometry, net: str) -> float:
    """Per-layer quasi-TEM delay sum across all routed branches on `net` (including via barrels)."""
    cache: dict[tuple[str, float], float] = {}
    total_ps = 0.0
    for tr in board.traces:
        if tr.net != net:
            continue
        length = _seg_length(tr)
        if length <= 1.0e-9:
            continue
        key = (tr.layer, round(tr.width_mm, 4))
        ps_per_mm = cache.get(key)
        if ps_per_mm is None:
            ps_per_mm, _ = _layer_delay_ps_per_mm(board, tr.layer, tr.width_mm)
            cache[key] = ps_per_mm
        total_ps += length * ps_per_mm
    return total_ps


def _net_has_unbridged_esd_branches(
    board: BoardGeometry,
    net: str,
    esd_pairs: Sequence[_EsdPinPairInfo],
) -> bool:
    """Return True if `net` has >=2 disconnected copper branches split across a flow-through ESD."""
    net_esds = [ep for ep in esd_pairs if ep.net == net]
    if not net_esds:
        return False
    net_traces = [t for t in board.traces if t.net == net and _seg_length(t) > 1.0e-6]
    if len(net_traces) < 2:
        return False

    # Union-find over trace segments + vias on `net`.
    n = len(net_traces)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    lines = [LineString((t.start_mm, t.end_mm)) for t in net_traces]
    net_vias = [v for v in board.vias if v.net == net]
    for i in range(n):
        ti = net_traces[i]
        for j in range(i + 1, n):
            tj = net_traces[j]
            if ti.layer == tj.layer and lines[i].distance(lines[j]) <= 0.06:
                union(i, j)
        for v in net_vias:
            vpt = Point(v.x_mm, v.y_mm)
            if lines[i].distance(vpt) <= max(0.5 * v.pad_mm, 0.12):
                for j in range(i + 1, n):
                    if lines[j].distance(vpt) <= max(0.5 * v.pad_mm, 0.12):
                        union(i, j)

    for ep in net_esds:
        pa_pt = Point(ep.pad_a_mm)
        pb_pt = Point(ep.pad_b_mm)
        touch_a = {find(i) for i in range(n) if lines[i].distance(pa_pt) <= 0.45}
        touch_b = {find(i) for i in range(n) if lines[i].distance(pb_pt) <= 0.45}
        if touch_a and touch_b and touch_a.isdisjoint(touch_b):
            return True
    return False


def _measure_unbridged_net_delay_ps(
    board: BoardGeometry,
    net: str,
    esd_pairs: Sequence[_EsdPinPairInfo],
) -> float:
    """Sum physical propagation delay across BOTH branches of a flow-through ESD net.

    Includes series 2-pin R/C passive links when present (matching `si_route` semantics)
    while summing both connector->ESD and ESD->IC copper branches.
    """
    # Collect any series 2-pin R/C linked nets.
    parts = {c.refdes: c for c in board.components if not c.dnp}
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)
    adj_nets: dict[str, set[str]] = defaultdict(set)
    for ref, ps in pads_by_ref.items():
        if ref not in parts or not re.match(r"^[RC]\d", ref) or len(ps) != 2:
            continue
        if any(
            (ni := board.nets.get(p.net)) is not None and (ni.is_power or ni.is_ground) for p in ps
        ):
            continue
        if ps[0].net and ps[1].net and ps[0].net != ps[1].net:
            adj_nets[ps[0].net].add(ps[1].net)
            adj_nets[ps[1].net].add(ps[0].net)

    chain_nets = {net}
    queue = [net]
    while queue:
        cur = queue.pop()
        for nxt in adj_nets.get(cur, ()):
            if nxt not in chain_nets:
                chain_nets.add(nxt)
                queue.append(nxt)

    total_ps = sum(_net_delay_ps_fallback(board, n_name) for n_name in sorted(chain_nets))

    # Add signal via barrel propagation delay (~7 ps/mm in FR4) on `chain_nets`
    # when layer-changing vias exist.
    cu_layers = board.copper_layers()
    if len(cu_layers) >= 2:
        layer_names = [ly.name for ly in cu_layers]
        er_vals = [
            float(s.permittivity)
            for s in board.stackup
            if s.kind == "dielectric" and s.permittivity is not None
        ]
        er_avg = sum(er_vals) / len(er_vals) if er_vals else 4.3
        total_board_t_mm = (
            sum(s.thickness_m * 1.0e3 for s in board.stackup if s.thickness_m > 0) or 1.6
        )
        for v in board.vias:
            if v.net not in chain_nets:
                continue
            touched_layers = {
                t.layer
                for t in board.traces
                if t.net == v.net
                and LineString((t.start_mm, t.end_mm)).distance(Point(v.x_mm, v.y_mm))
                <= max(0.5 * v.pad_mm, 0.1)
            }
            if len(touched_layers) >= 2 and all(ly in layer_names for ly in touched_layers):
                idxs = [layer_names.index(ly) for ly in touched_layers]
                frac = (max(idxs) - min(idxs)) / max(1, len(layer_names) - 1)
                span_mm = total_board_t_mm * frac
                total_ps += propagation_delay_ps(span_mm, er_avg)
    return total_ps


def _measure_pair_delay_ps(
    board: BoardGeometry,
    pos_net: str,
    neg_net: str,
    esd_pairs: Sequence[_EsdPinPairInfo] = (),
) -> tuple[float, float, float]:
    """Return ``(delay_pos_ps, delay_neg_ps, signed_skew_ps)`` where ``skew = neg - pos``.

    When either leg traverses an unbridged flow-through ESD (two same-net pins with no
    PCB bypass trace), sums the physical delays of BOTH branches (`connector <-> ESD pin A`
    + `ESD pin B <-> IC`) so true end-to-end pair skew is measured accurately.
    """
    pos_split = _net_has_unbridged_esd_branches(board, pos_net, esd_pairs)
    neg_split = _net_has_unbridged_esd_branches(board, neg_net, esd_pairs)
    if pos_split or neg_split:
        d_pos = _measure_unbridged_net_delay_ps(board, pos_net, esd_pairs)
        d_neg = _measure_unbridged_net_delay_ps(board, neg_net, esd_pairs)
        return d_pos, d_neg, d_neg - d_pos

    try:
        lane = build_lane(board, (pos_net, neg_net))
        if "disconnected_segments" in getattr(lane, "warnings", ()):
            d_pos = _measure_unbridged_net_delay_ps(board, pos_net, esd_pairs)
            d_neg = _measure_unbridged_net_delay_ps(board, neg_net, esd_pairs)
            return d_pos, d_neg, d_neg - d_pos
        d_pos = _net_delay_ps_fallback(board, pos_net)
        d_neg = d_pos + lane.skew_ps
        return d_pos, d_neg, float(lane.skew_ps)
    except Exception:
        d_pos = _measure_unbridged_net_delay_ps(board, pos_net, esd_pairs)
        d_neg = _measure_unbridged_net_delay_ps(board, neg_net, esd_pairs)
        return d_pos, d_neg, d_neg - d_pos


def _resolve_profile_max_skew_ps(board: BoardGeometry, nets: Sequence[str]) -> float | None:
    for net in nets:
        nc = board.net_class(net)
        nc_name = nc.name if nc else ""
        profile = match_interface_profile(net=net, net_class=nc_name)
        if profile is not None:
            return float(profile.max_skew_ps)
    return None


# ---------------------------------------------------------------------------
# Optional `diff_geometry_rules` Integration (Lazy Import)
# ---------------------------------------------------------------------------
def _load_diff_geometry_rules() -> Any | None:
    try:
        return importlib.import_module("eprjphys.solvers.diff_geometry_rules")
    except Exception:
        return None


def _local_xtal_keepout_zones(
    board: BoardGeometry,
    exclude_nets: Sequence[str] = (),
    xtal_clearance_mm: float = 1.5,
) -> list[_KeepoutZone]:
    excluded = set(exclude_nets)
    comp_by_ref = {c.refdes: c for c in board.components}
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)
    zones: list[_KeepoutZone] = []
    for ref in sorted(set(comp_by_ref) | set(pads_by_ref)):
        comp = comp_by_ref.get(ref)
        if not _is_xtal_comp_or_ref(ref, comp):
            continue
        c_pads = pads_by_ref.get(ref, [])
        exempt = {p.net for p in c_pads if p.net}
        if exempt & excluded:
            continue
        pts: list[Point2D] = []
        if comp is not None:
            pts.append((comp.x_mm, comp.y_mm))
        for p in c_pads:
            hw = 0.5 * max(float(p.width_mm), 0.2)
            hh = 0.5 * max(float(p.height_mm), 0.2)
            pts.extend(
                (
                    (p.x_mm - hw, p.y_mm - hh),
                    (p.x_mm + hw, p.y_mm - hh),
                    (p.x_mm + hw, p.y_mm + hh),
                    (p.x_mm - hw, p.y_mm + hh),
                )
            )
        if not pts:
            continue
        xs = [pt[0] for pt in pts]
        ys = [pt[1] for pt in pts]
        hull = box(min(xs), min(ys), max(xs), max(ys)).buffer(xtal_clearance_mm, quad_segs=12)
        zones.append(_KeepoutZone(hull, None, "SI_XTAL_PROXIMITY", frozenset(exempt)))
    return zones


def _collect_si_keepout_zones(
    board: BoardGeometry, exclude_nets: Sequence[str] = ()
) -> list[_KeepoutZone]:
    mod = _load_diff_geometry_rules()
    if mod is None or not hasattr(mod, "extract_si_keepout_zones"):
        return _local_xtal_keepout_zones(board, exclude_nets)
    try:
        raw_zones = mod.extract_si_keepout_zones(board, exclude_nets=tuple(exclude_nets))
    except TypeError:
        try:
            raw_zones = mod.extract_si_keepout_zones(board)
        except Exception:
            return _local_xtal_keepout_zones(board, exclude_nets)
    except Exception:
        return _local_xtal_keepout_zones(board, exclude_nets)

    zones: list[_KeepoutZone] = []
    if not raw_zones:
        return zones
    for item in raw_zones:
        geom: BaseGeometry | None = None
        layer: str | None = None
        reason = "si_keepout"
        exempt: set[str] = set()

        if isinstance(item, dict):
            layer = item.get("layer")
            reason = str(item.get("reason") or item.get("kind") or "si_keepout")
            src_net = item.get("source_net")
            if src_net:
                exempt.add(str(src_net))
            raw_exempt = item.get("exempt_nets") or item.get("nets") or ()
            if isinstance(raw_exempt, str):
                exempt.add(raw_exempt)
            else:
                exempt.update(str(n) for n in raw_exempt if n)
            if isinstance(item.get("geometry"), BaseGeometry):
                geom = item["geometry"]
            elif item.get("polygon_mm") and len(item["polygon_mm"]) >= 3:
                geom = Polygon(item["polygon_mm"])
            elif item.get("exterior_mm") and len(item["exterior_mm"]) >= 3:
                geom = Polygon(item["exterior_mm"])
            elif all(k in item for k in ("x_mm", "y_mm", "radius_mm")):
                geom = Point(float(item["x_mm"]), float(item["y_mm"])).buffer(
                    float(item["radius_mm"]), quad_segs=16
                )
        else:
            layer = getattr(item, "layer", None)
            reason = str(
                getattr(item, "reason", None) or getattr(item, "kind", None) or "si_keepout"
            )
            src_net = getattr(item, "source_net", None)
            if src_net:
                exempt.add(str(src_net))
            raw_exempt = getattr(item, "exempt_nets", None) or getattr(item, "nets", None) or ()
            if isinstance(raw_exempt, str):
                exempt.add(raw_exempt)
            else:
                exempt.update(str(n) for n in raw_exempt if n)
            if isinstance(getattr(item, "geometry", None), BaseGeometry):
                geom = item.geometry
            elif getattr(item, "polygon_mm", None) and len(item.polygon_mm) >= 3:
                geom = Polygon(item.polygon_mm)
            elif getattr(item, "exterior_mm", None) and len(item.exterior_mm) >= 3:
                geom = Polygon(item.exterior_mm)
            elif all(hasattr(item, k) for k in ("center_mm", "radius_mm")):
                cx, cy = item.center_mm
                geom = Point(float(cx), float(cy)).buffer(float(item.radius_mm), quad_segs=16)
            elif all(hasattr(item, k) for k in ("x_mm", "y_mm", "radius_mm")):
                geom = Point(float(item.x_mm), float(item.y_mm)).buffer(
                    float(item.radius_mm), quad_segs=16
                )

        if geom is not None and not geom.is_empty:
            zones.append(_KeepoutZone(geom, layer, reason, frozenset(exempt)))
    return zones


def _run_rule_self_check(
    board: BoardGeometry,
    patches: Sequence[AdditivePatch],
    target_nets: Sequence[str],
    *,
    require_arc_meander: bool = False,
    meander_spacing_ratio: float | None = None,
) -> tuple[bool, tuple[dict[str, Any], ...]]:
    if not patches:
        return True, ()
    mod = _load_diff_geometry_rules()
    if mod is None:
        return True, ()
    checker = getattr(mod, "evaluate_diff_geometry_rules", None)
    if checker is None:
        return True, ()
    call_kwargs: dict[str, Any] = {"nets": list(target_nets)}
    if require_arc_meander or meander_spacing_ratio is not None:
        try:
            sig = inspect.signature(checker)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if require_arc_meander and ("require_arc_meander" in sig.parameters or has_var_kw):
                call_kwargs["require_arc_meander"] = True
            if meander_spacing_ratio is not None and (
                "meander_spacing_ratio" in sig.parameters or has_var_kw
            ):
                call_kwargs["meander_spacing_ratio"] = float(meander_spacing_ratio)
        except (TypeError, ValueError):
            pass
    try:
        baseline_report = checker(board, **call_kwargs)
        patched_board, _ = apply_patches_to_geometry(board, patches)
        report = checker(patched_board, **call_kwargs)
    except Exception:
        return True, ()

    raw_findings = getattr(report, "findings", None) or ()
    if not raw_findings:
        return True, ()

    def _finding_dict(f: Any) -> dict[str, Any]:
        if hasattr(f, "to_dict"):
            return f.to_dict()
        if hasattr(f, "to_compact_dict"):
            return f.to_compact_dict()
        return {"message": str(f)}

    def _finding_sig(fd: dict[str, Any]) -> tuple[Any, ...]:
        return (
            fd.get("rule_id"),
            fd.get("layer"),
            fd.get("net"),
            tuple(fd.get("nets") or ()),
            fd.get("refdes"),
            tuple(fd.get("at_mm") or ()),
        )

    baseline_sigs = {
        _finding_sig(_finding_dict(bf)) for bf in (getattr(baseline_report, "findings", None) or ())
    }
    target_set = set(target_nets)

    relevant: list[dict[str, Any]] = []
    passed = True
    for f in raw_findings:
        f_dict = _finding_dict(f)
        f_net = f_dict.get("net")
        f_nets = set(f_dict.get("nets") or ())
        involves_target = (f_net in target_set) or bool(f_nets & target_set)
        is_new = _finding_sig(f_dict) not in baseline_sigs
        # Ignore pre-existing board-level findings unrelated to `target_nets`
        # (e.g. an unpatched crystal keepout).
        if not involves_target and not is_new:
            continue
        severity = str(getattr(f, "severity", None) or f_dict.get("severity", "")).lower()
        is_blocking = bool(getattr(f, "blocking", False) or f_dict.get("blocking", False))
        rule_id = str(getattr(f, "rule_id", None) or f_dict.get("rule_id", ""))
        if severity == "error" or is_blocking or (is_new and rule_id == "SI_MEANDER_GEOMETRY"):
            passed = False
        relevant.append(f_dict)
    return passed, tuple(relevant)


# ---------------------------------------------------------------------------
# Exact Closed-Form Meander Geometry Builders (Arc & 45-deg)
# ---------------------------------------------------------------------------
def _effective_arc_corner_deg(arc_angle_deg: float) -> tuple[float, bool]:
    """Return ``(corner_deg_le_90, use_180_top_arc)``."""
    mag = abs(float(arc_angle_deg))
    if abs(mag - 180.0) <= 1.0e-6:
        return 90.0, True
    if mag > 90.0:
        return 90.0, False
    return mag, False


def _arc_bump_metrics(
    amplitude_mm: float,
    pitch_arm_mm: float,
    corner_deg: float,
) -> tuple[float, float, float, float, float]:
    """Return ``(R, h_s, flat_top, span_mm, delta_length_mm)`` for one arc bump."""
    alpha = math.radians(corner_deg)
    sin_a = math.sin(alpha)
    cos_a = math.cos(alpha)
    one_minus_cos = 1.0 - cos_a
    r_max = 0.5 * pitch_arm_mm
    a_knee = 2.0 * r_max * one_minus_cos
    if amplitude_mm <= a_knee + _EPS:
        r = amplitude_mm / (2.0 * one_minus_cos)
        h_s = 0.0
    else:
        r = r_max
        h_s = (amplitude_mm - a_knee) / sin_a
    flat_top = max(0.0, pitch_arm_mm - 2.0 * r * sin_a)
    span = 4.0 * r * sin_a + 2.0 * h_s * cos_a + flat_top
    delta = 4.0 * r * (alpha - sin_a) + 2.0 * h_s * one_minus_cos
    return r, h_s, flat_top, span, delta


def _arc_amplitude_for_delta(
    delta_mm: float,
    pitch_arm_mm: float,
    corner_deg: float,
) -> float:
    """Exact closed-form inverse of `_arc_bump_metrics` for amplitude `A`."""
    alpha = math.radians(corner_deg)
    sin_a = math.sin(alpha)
    cos_a = math.cos(alpha)
    one_minus_cos = 1.0 - cos_a
    r_max = 0.5 * pitch_arm_mm
    a_knee = 2.0 * r_max * one_minus_cos
    delta_knee = 4.0 * r_max * (alpha - sin_a)
    if delta_mm <= delta_knee:
        return delta_mm * one_minus_cos / (2.0 * (alpha - sin_a))
    slope = 2.0 * one_minus_cos / sin_a
    return a_knee + (delta_mm - delta_knee) / slope


def _miter45_bump_metrics(
    amplitude_mm: float,
    pitch_arm_mm: float,
) -> tuple[float, float, float, float, float]:
    """Return ``(chamfer, h_s, flat_top, span_mm, delta_length_mm)`` for one 45-deg bump.

    Caps ``c_max = 0.35 * pitch_arm_mm`` so ``flat_top = pitch_arm_mm - 2*c > 0``,
    guaranteeing every corner is strictly 45 degrees (135 deg interior angle) and never 90 degrees.
    """
    c_max = 0.35 * pitch_arm_mm
    a_knee = 2.0 * c_max
    if amplitude_mm <= a_knee + _EPS:
        c = 0.5 * amplitude_mm
        h_s = 0.0
    else:
        c = c_max
        h_s = amplitude_mm - a_knee
    flat_top = max(0.0, pitch_arm_mm - 2.0 * c)
    span = 4.0 * c + flat_top
    delta = 4.0 * c * (math.sqrt(2.0) - 1.0) + 2.0 * h_s
    return c, h_s, flat_top, span, delta


def _miter45_amplitude_for_delta(delta_mm: float, pitch_arm_mm: float) -> float:
    c_max = 0.35 * pitch_arm_mm
    a_knee = 2.0 * c_max
    delta_knee = 4.0 * c_max * (math.sqrt(2.0) - 1.0)
    if delta_mm <= delta_knee:
        return delta_mm / (2.0 * (math.sqrt(2.0) - 1.0))
    return a_knee + 0.5 * (delta_mm - delta_knee)


def _bump_gap_between(
    style: MeanderStyle,
    amplitude_mm: float,
    pitch_arm_mm: float,
    corner_deg: float,
) -> float:
    """Axial trunk gap between consecutive bumps so adjacent arms stay >= arm_gap apart."""
    if style == "arc":
        r, _, _, _, _ = _arc_bump_metrics(amplitude_mm, pitch_arm_mm, corner_deg)
        return max(0.0, pitch_arm_mm - 2.0 * r * math.sin(math.radians(corner_deg)))
    c, _, _, _, _ = _miter45_bump_metrics(amplitude_mm, pitch_arm_mm)
    return max(0.0, pitch_arm_mm - 2.0 * c)


def _clean_zero(value: float) -> float:
    fval = float(value)
    return 0.0 if fval == 0.0 else fval


def _flip_y_kicad(y_ir: float) -> float:
    return _clean_zero(-float(y_ir))


def _arc_midpoint_mm(
    sx: float,
    sy: float,
    ex: float,
    ey: float,
    sweep_deg: float,
) -> tuple[float, float, float, float]:
    """Return ``(mid_x, mid_y, radius_mm, arc_len_mm)`` for an IR Y-up CCW-positive arc.

    Handles ``0 < |sweep_deg| <= 180`` (including ``±180°`` semicircles) and both sweep signs
    via the singularity-free sagitta identity ``P_mid = M - (chord / 2) * tan(theta / 4) * N``.
    """
    dx = ex - sx
    dy = ey - sy
    chord = math.hypot(dx, dy)
    mx = 0.5 * (sx + ex)
    my = 0.5 * (sy + ey)
    if not math.isfinite(sweep_deg) or abs(sweep_deg) >= 360.0:
        raise ValueError(f"sweep_deg must be finite with |sweep_deg| < 360, got {sweep_deg!r}.")
    theta = math.radians(sweep_deg)
    abs_theta = abs(theta)
    sin_half = math.sin(0.5 * abs_theta)
    if chord <= _EPS or abs_theta <= _EPS or sin_half <= _EPS:
        return (_clean_zero(mx), _clean_zero(my), 0.0, chord)

    radius_mm = chord / (2.0 * sin_half)
    arc_len_mm = radius_mm * abs_theta
    sagitta = 0.5 * chord * math.tan(0.25 * theta)
    nx = -dy / chord
    ny = dx / chord
    mid_x = _clean_zero(mx - sagitta * nx)
    mid_y = _clean_zero(my - sagitta * ny)
    return (mid_x, mid_y, radius_mm, arc_len_mm)


def _exact_arc_length(sx: float, sy: float, ex: float, ey: float, angle_deg: float) -> float:
    chord = math.hypot(ex - sx, ey - sy)
    theta = math.radians(abs(angle_deg))
    sin_half = math.sin(0.5 * theta)
    if chord <= _EPS or sin_half <= _EPS:
        return chord
    return (chord / (2.0 * sin_half)) * theta


def _build_arc_3pt_and_kicad_primitives(
    board: BoardGeometry,
    seg: TraceSegment,
    nominal_w: float,
    built: _BuiltMeander,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Build IR Y-up 3-point arcs and (for KiCad boards) Y-down `kicad_primitives`."""
    arc_3pt_mm: list[dict[str, Any]] = []
    for arc in built.arcs_mm:
        asx, asy, aex, aey, sweep_deg, aw = arc
        mid_x, mid_y, radius_mm, arc_len_mm = _arc_midpoint_mm(asx, asy, aex, aey, sweep_deg)
        arc_3pt_mm.append(
            {
                "start_mm": [_clean_zero(asx), _clean_zero(asy)],
                "mid_mm": [mid_x, mid_y],
                "end_mm": [_clean_zero(aex), _clean_zero(aey)],
                "width_mm": aw,
                "sweep_deg": sweep_deg,
                "radius_mm": radius_mm,
                "length_mm": arc_len_mm,
            }
        )

    kicad_primitives: dict[str, Any] | None = None
    if board.source_eda == "kicad":
        kicad_primitives = {
            "layer": seg.layer,
            "net": seg.net,
            "width_mm": nominal_w,
            "replace_segment": {
                "start_mm": [_clean_zero(seg.start_mm[0]), _flip_y_kicad(seg.start_mm[1])],
                "end_mm": [_clean_zero(seg.end_mm[0]), _flip_y_kicad(seg.end_mm[1])],
                "width_mm": seg.width_mm,
            },
            "segments": [
                {
                    "start_mm": [_clean_zero(ln[0]), _flip_y_kicad(ln[1])],
                    "end_mm": [_clean_zero(ln[2]), _flip_y_kicad(ln[3])],
                    "width_mm": ln[4],
                }
                for ln in built.lines_mm
            ],
            "arcs": [
                {
                    "start_mm": [_clean_zero(a["start_mm"][0]), _flip_y_kicad(a["start_mm"][1])],
                    "mid_mm": [_clean_zero(a["mid_mm"][0]), _flip_y_kicad(a["mid_mm"][1])],
                    "end_mm": [_clean_zero(a["end_mm"][0]), _flip_y_kicad(a["end_mm"][1])],
                    "width_mm": a["width_mm"],
                }
                for a in arc_3pt_mm
            ],
        }
    return arc_3pt_mm, kicad_primitives


def _emit_single_trace_bumps(
    to_world: Callable[[float, float], Point2D],
    emit_line: Callable[[Point2D, Point2D], None],
    emit_arc: Callable[[Point2D, Point2D, float], None],
    *,
    style: MeanderStyle,
    t_start: float,
    amplitude_mm: float,
    arm_gap_mm: float,
    nominal_w: float,
    bumps: int,
    side: int,
    arc_angle_deg: float,
) -> tuple[float, float]:
    """Emit exact C1-tangent arc or 45-deg single-trace bumps starting at `t_start`.

    Shared by `_build_meander_primitives` and coupled inline skew equalization.
    Returns ``(t_end, representative_arc_angle_deg)``.
    """
    pitch_arm = arm_gap_mm + nominal_w
    corner_deg, use_180_top = _effective_arc_corner_deg(arc_angle_deg)

    if style == "arc":
        r, h_s, flat_top, bump_span, _ = _arc_bump_metrics(amplitude_mm, pitch_arm, corner_deg)
        inter_gap = _bump_gap_between("arc", amplitude_mm, pitch_arm, corner_deg)
        total_span = bumps * bump_span + (bumps - 1) * inter_gap
        use_smooth_accordion = (
            bumps >= 2
            and flat_top <= 1.0e-7
            and inter_gap <= 1.0e-7
            and abs(corner_deg - 90.0) <= 1.0e-6
        )
        if use_smooth_accordion:
            # C1-continuous single-sided accordion: +90deg entry, -180deg peaks,
            # smooth +180deg reverse valley U-turns (zero dead baseline flat stalls),
            # and +90deg exit.
            emit_arc(to_world(t_start, 0.0), to_world(t_start + r, r), side * 90.0)
            for b_idx in range(bumps):
                t_up = t_start + (4.0 * b_idx + 1.0) * r
                t_dn = t_up + 2.0 * r
                if h_s > 1.0e-7:
                    emit_line(to_world(t_up, r), to_world(t_up, r + h_s))
                emit_arc(to_world(t_up, r + h_s), to_world(t_dn, r + h_s), -side * 180.0)
                if h_s > 1.0e-7:
                    emit_line(to_world(t_dn, r + h_s), to_world(t_dn, r))
                if b_idx + 1 < bumps:
                    emit_arc(to_world(t_dn, r), to_world(t_dn + 2.0 * r, r), side * 180.0)
                else:
                    emit_arc(to_world(t_dn, r), to_world(t_dn + r, 0.0), side * 90.0)
            return t_start + total_span, 180.0

        alpha = math.radians(corner_deg)
        sin_a = math.sin(alpha)
        cos_a = math.cos(alpha)
        one_minus_cos = 1.0 - cos_a
        cur_t = t_start

        for b_idx in range(bumps):
            t0 = cur_t
            q0 = to_world(t0, 0.0)
            q1 = to_world(t0 + r * sin_a, r * one_minus_cos)
            emit_arc(q0, q1, side * corner_deg)

            t_r_top = t0 + r * sin_a + h_s * cos_a
            d_r_top = r * one_minus_cos + h_s * sin_a
            q2 = to_world(t_r_top, d_r_top)
            if h_s > 1.0e-7:
                emit_line(q1, q2)

            if use_180_top and flat_top <= 1.0e-7 and abs(corner_deg - 90.0) <= 1.0e-6:
                q5 = to_world(t_r_top + 2.0 * r, d_r_top)
                emit_arc(q2, q5, -side * 180.0)
                t_f_top = t_r_top + 2.0 * r
            else:
                t_top_l = t_r_top + r * sin_a
                q3 = to_world(t_top_l, amplitude_mm)
                emit_arc(q2, q3, -side * corner_deg)

                t_top_r = t_top_l + flat_top
                q4 = to_world(t_top_r, amplitude_mm)
                if flat_top > 1.0e-7:
                    emit_line(q3, q4)

                t_f_top = t_top_r + r * sin_a
                q5 = to_world(t_f_top, d_r_top)
                emit_arc(q4, q5, -side * corner_deg)

            t_f_bot = t_f_top + h_s * cos_a
            q6 = to_world(t_f_bot, r * one_minus_cos)
            if h_s > 1.0e-7:
                emit_line(q5, q6)

            t_end = t0 + bump_span
            q7 = to_world(t_end, 0.0)
            emit_arc(q6, q7, side * corner_deg)

            cur_t = t_end
            if b_idx + 1 < bumps:
                next_t = cur_t + inter_gap
                if inter_gap > 1.0e-7:
                    emit_line(q7, to_world(next_t, 0.0))
                cur_t = next_t

        rep_deg = 180.0 if (use_180_top and flat_top <= 1.0e-7) else corner_deg
        return cur_t, rep_deg

    c, h_s, flat_top, bump_span, _ = _miter45_bump_metrics(amplitude_mm, pitch_arm)
    inter_gap = _bump_gap_between("45deg", amplitude_mm, pitch_arm, corner_deg)
    cur_t = t_start
    for b_idx in range(bumps):
        t0 = cur_t
        q0 = to_world(t0, 0.0)
        q1 = to_world(t0 + c, c)
        emit_line(q0, q1)

        q2 = to_world(t0 + c, c + h_s)
        if h_s > 1.0e-7:
            emit_line(q1, q2)

        q3 = to_world(t0 + 2.0 * c, amplitude_mm)
        emit_line(q2, q3)

        q4 = to_world(t0 + 2.0 * c + flat_top, amplitude_mm)
        if flat_top > 1.0e-7:
            emit_line(q3, q4)

        q5 = to_world(t0 + 3.0 * c + flat_top, c + h_s)
        emit_line(q4, q5)

        q6 = to_world(t0 + 3.0 * c + flat_top, c)
        if h_s > 1.0e-7:
            emit_line(q5, q6)

        t_end = t0 + bump_span
        q7 = to_world(t_end, 0.0)
        emit_line(q6, q7)

        cur_t = t_end
        if b_idx + 1 < bumps:
            next_t = cur_t + inter_gap
            if inter_gap > 1.0e-7:
                emit_line(q7, to_world(next_t, 0.0))
            cur_t = next_t
    return cur_t, corner_deg


def _build_meander_primitives(
    seg: TraceSegment,
    nominal_w: float,
    *,
    style: MeanderStyle,
    amplitude_mm: float,
    arm_gap_mm: float,
    bumps: int,
    side: int,
    arc_angle_deg: float,
    center_fraction: float = 0.5,
) -> _BuiltMeander | None:
    """Generate exact C1-tangent `lines_mm` and `arcs_mm` replacing `seg`."""
    seg_len = _chord_length(seg)
    if seg_len <= 2.0 * _MIN_LEAD_MM:
        return None
    p0 = seg.start_mm
    p1 = seg.end_mm
    ux = (p1[0] - p0[0]) / seg_len
    uy = (p1[1] - p0[1]) / seg_len
    nx = -uy * side
    ny = ux * side

    def to_world(t: float, d: float) -> Point2D:
        return (p0[0] + t * ux + d * nx, p0[1] + t * uy + d * ny)

    pitch_arm = arm_gap_mm + nominal_w
    corner_deg, _ = _effective_arc_corner_deg(arc_angle_deg)

    if style == "arc":
        _, _, _, bump_span, _ = _arc_bump_metrics(amplitude_mm, pitch_arm, corner_deg)
        inter_gap = _bump_gap_between("arc", amplitude_mm, pitch_arm, corner_deg)
    else:
        _, _, _, bump_span, _ = _miter45_bump_metrics(amplitude_mm, pitch_arm)
        inter_gap = _bump_gap_between("45deg", amplitude_mm, pitch_arm, corner_deg)

    total_span = bumps * bump_span + (bumps - 1) * inter_gap
    min_lead = max(_MIN_LEAD_MM, 0.5 * nominal_w)
    if total_span + 2.0 * min_lead > seg_len - _EPS:
        return None

    avail = seg_len - total_span
    t_start = max(min_lead, min(avail - min_lead, avail * center_fraction))

    lines_mm: list[list[float]] = []
    arcs_mm: list[list[float]] = []

    def add_line(a: Point2D, b: Point2D) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            lines_mm.append([a[0], a[1], b[0], b[1], nominal_w])

    def add_arc(a: Point2D, b: Point2D, sweep_deg: float) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            arcs_mm.append([a[0], a[1], b[0], b[1], sweep_deg, nominal_w])

    if t_start > 1.0e-7:
        add_line(p0, to_world(t_start, 0.0))

    cur_t, rep_arc_deg = _emit_single_trace_bumps(
        to_world,
        add_line,
        add_arc,
        style=style,
        t_start=t_start,
        amplitude_mm=amplitude_mm,
        arm_gap_mm=arm_gap_mm,
        nominal_w=nominal_w,
        bumps=bumps,
        side=side,
        arc_angle_deg=arc_angle_deg,
    )

    if seg_len - cur_t > 1.0e-7:
        add_line(to_world(cur_t, 0.0), p1)

    new_len = sum(math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in lines_mm) + sum(
        _exact_arc_length(a[0], a[1], a[2], a[3], a[4]) for a in arcs_mm
    )
    center_pt = to_world(t_start + 0.5 * total_span, 0.5 * amplitude_mm)
    return _BuiltMeander(
        lines_mm=lines_mm,
        arcs_mm=arcs_mm,
        delta_length_mm=new_len - seg_len,
        new_length_mm=new_len,
        amplitude_mm=amplitude_mm,
        spacing_mm=arm_gap_mm,
        bumps=bumps,
        arc_angle_deg=rep_arc_deg,
        side=side,
        center_mm=center_pt,
    )


def _point_to_segment_dist(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    d2 = dx * dx + dy * dy
    if d2 <= 1.0e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / d2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _arc_polyline(arc: Sequence[float], arc_segments: int) -> LineString | None:
    chords = _discretize_arc_mm((arc[0], arc[1]), (arc[2], arc[3]), arc[4], arc_segments)
    if not chords:
        return None
    pts = [chords[0][0], *(cb for _, cb in chords)]
    return LineString(pts)


def _meander_geometries_pair(
    seg: TraceSegment,
    built: _BuiltMeander,
    arc_segments: int,
) -> tuple[BaseGeometry, BaseGeometry]:
    """Build `(full_geom, excursion_geom)` in ONE pass with 1 polyline per arc."""
    all_parts: list[LineString] = []
    exc_parts: list[LineString] = []
    ax, ay = seg.start_mm
    bx, by = seg.end_mm
    for ln in built.lines_mm:
        ls = LineString(((ln[0], ln[1]), (ln[2], ln[3])))
        all_parts.append(ls)
        if (
            _point_to_segment_dist(ln[0], ln[1], ax, ay, bx, by) > 1.0e-5
            or _point_to_segment_dist(ln[2], ln[3], ax, ay, bx, by) > 1.0e-5
        ):
            exc_parts.append(ls)
    for arc in built.arcs_mm:
        poly = _arc_polyline(arc, arc_segments)
        if poly is not None:
            all_parts.append(poly)
            exc_parts.append(poly)
    full_geom: BaseGeometry = MultiLineString(all_parts) if len(all_parts) > 1 else all_parts[0]
    if not exc_parts:
        return full_geom, full_geom
    exc_geom: BaseGeometry = MultiLineString(exc_parts) if len(exc_parts) > 1 else exc_parts[0]
    return full_geom, exc_geom


def _meander_geometry(built: _BuiltMeander, arc_segments: int) -> BaseGeometry:
    """Discretize a built meander into a Shapely geometry (1 polyline per arc) for clearance."""
    parts: list[LineString] = []
    for ln in built.lines_mm:
        parts.append(LineString(((ln[0], ln[1]), (ln[2], ln[3]))))
    for arc in built.arcs_mm:
        poly = _arc_polyline(arc, arc_segments)
        if poly is not None:
            parts.append(poly)
    return MultiLineString(parts) if len(parts) > 1 else parts[0]


# ---------------------------------------------------------------------------
# Clearance, Partner-Side, and Keepout Checks
# ---------------------------------------------------------------------------
def _preferred_side_away_from_partner(
    board: BoardGeometry,
    seg: TraceSegment,
    partner_net: str | None,
) -> tuple[int, int]:
    """Return ``(first_side, second_side)`` preferring the side away from partner net."""
    if not partner_net:
        return (1, -1)
    seg_len = _chord_length(seg)
    if seg_len <= _EPS:
        return (1, -1)
    ux = (seg.end_mm[0] - seg.start_mm[0]) / seg_len
    uy = (seg.end_mm[1] - seg.start_mm[1]) / seg_len
    nx, ny = -uy, ux
    mx = 0.5 * (seg.start_mm[0] + seg.end_mm[0])
    my = 0.5 * (seg.start_mm[1] + seg.end_mm[1])

    best_dist = math.inf
    best_proj = 0.0
    for tr in board.traces:
        if tr.net != partner_net or tr.layer != seg.layer:
            continue
        pmx = 0.5 * (tr.start_mm[0] + tr.end_mm[0])
        pmy = 0.5 * (tr.start_mm[1] + tr.end_mm[1])
        d = math.hypot(pmx - mx, pmy - my)
        if d < best_dist:
            best_dist = d
            best_proj = (pmx - mx) * nx + (pmy - my) * ny

    if best_dist < math.inf and abs(best_proj) > 1.0e-5:
        away = -1 if best_proj > 0.0 else 1
        return (away, -away)
    return (1, -1)


def _meander_excursion_geometry(
    seg: TraceSegment, built: _BuiltMeander, arc_segments: int
) -> BaseGeometry:
    """Return only the meander excursion primitives (excluding collinear trunk stubs)."""
    _, exc_geom = _meander_geometries_pair(seg, built, arc_segments)
    return exc_geom


def _avoid_node_min_margin(
    pt: Point2D,
    avoid_nodes_mm: Sequence[tuple[float, float, float]],
) -> float:
    """Return minimum `(dist(pt, center) - radius)` across `avoid_nodes_mm` (+inf if empty)."""
    margin = math.inf
    for ax, ay, ar in avoid_nodes_mm:
        d = math.hypot(pt[0] - float(ax), pt[1] - float(ay)) - float(ar)
        if d < margin:
            margin = d
    return margin


def _check_meander_clear(
    scene: Scene,
    board: BoardGeometry,
    seg_index: int,
    seg: TraceSegment,
    nominal_w: float,
    built: _BuiltMeander,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    enforce_avoid_nodes: bool = True,
    precomputed_geom: BaseGeometry | None = None,
    precomputed_bump_geom: BaseGeometry | None = None,
) -> tuple[bool, str]:
    """Check analytic corridor clearance, return-ground pad buffer, self-collision, and keepouts."""
    if (
        enforce_avoid_nodes
        and config.avoid_nodes_mm
        and _avoid_node_min_margin(built.center_mm, config.avoid_nodes_mm) < -1.0e-6
    ):
        return False, "avoid_node_stagger"

    eff_segs = _effective_patch_arc_segments(config, built.arcs_mm)
    if precomputed_geom is not None and precomputed_bump_geom is not None:
        geom = precomputed_geom
        bump_geom = precomputed_bump_geom
    elif precomputed_geom is None and precomputed_bump_geom is None:
        geom, bump_geom = _meander_geometries_pair(seg, built, eff_segs)
    else:
        geom = (
            precomputed_geom if precomputed_geom is not None else _meander_geometry(built, eff_segs)
        )
        bump_geom = (
            precomputed_bump_geom
            if precomputed_bump_geom is not None
            else _meander_excursion_geometry(seg, built, eff_segs)
        )
    half_w = 0.5 * nominal_w

    # Fast-reject explicit circular keepouts & SI keepout zones before heavier scene queries.
    for kx, ky, kr in config.extra_keepouts_mm:
        if not (math.isfinite(kx) and math.isfinite(ky) and math.isfinite(kr)):
            continue
        dist = bump_geom.distance(Point(kx, ky)) - max(kr, 0.0) - half_w
        if dist < config.clearance_margin_mm - 1.0e-9:
            return False, "extra_keepout"

    for kz in si_keepouts:
        if kz.layer is not None and kz.layer != seg.layer:
            continue
        if seg.net in kz.exempt_nets:
            continue
        if bump_geom.distance(kz.geometry) - half_w < -1.0e-9:
            return False, kz.reason

    reach = half_w + config.clearance_margin_mm + 0.05
    win = scene.window(seg.net, seg.layer, geom, reach)

    slack, why = win.slack(geom, nominal_w)
    if slack < config.clearance_margin_mm - 1.0e-9:
        bump_slack, bump_why = win.slack(bump_geom, nominal_w)
        if bump_slack < -1.0e-9:
            return False, bump_why
        orig_line = LineString((seg.start_mm, seg.end_mm))
        if win.edge is not None:
            edge_gap = (
                (geom.distance(win.edge.boundary) if win.edge.covers(geom) else 0.0)
                - win.limits.edge
                - half_w
            )
            orig_edge_gap = (
                (orig_line.distance(win.edge.boundary) if win.edge.covers(orig_line) else 0.0)
                - win.limits.edge
                - half_w
            )
            if edge_gap < config.clearance_margin_mm - 1.0e-9 and edge_gap < orig_edge_gap - 1.0e-9:
                return False, "board_edge_clearance"
        for feature, f_reach in win.obstacles:
            gap = geom.distance(feature.shape) - f_reach - half_w
            if gap < config.clearance_margin_mm - 1.0e-9:
                orig_gap = orig_line.distance(feature.shape) - f_reach - half_w
                if gap < orig_gap - 1.0e-9:
                    f_why = (
                        "keepout_region"
                        if feature.kind == "keepout"
                        else (
                            "hole_clearance"
                            if feature.kind == "hole"
                            else "foreign_copper_clearance"
                        )
                    )
                    return False, f_why

    # Same-net non-adjacent trace self-clearance check (prevent meandering into own bends/branches).
    orig_endpoints = (seg.start_mm, seg.end_mm)
    orig_line = LineString(orig_endpoints)
    min_self_gap = scene.limits.copper + config.clearance_margin_mm
    adjacent_arc_ids = {
        other.arc_id
        for f in win.own
        if f.trace_index is not None and f.trace_index != seg_index
        for other in (board.traces[f.trace_index],)
        if other.is_arc
        and other.arc_id is not None
        and any(
            math.dist(ep, op) <= max(nominal_w, 0.05)
            for ep in orig_endpoints
            for op in (other.start_mm, other.end_mm)
        )
    }
    for f in win.own:
        if f.trace_index is None or f.trace_index == seg_index:
            continue
        other = board.traces[f.trace_index]
        # Skip immediate connected neighbor segments sharing an endpoint with `seg`.
        if any(
            math.dist(ep, op) <= max(nominal_w, 0.05)
            for ep in orig_endpoints
            for op in (other.start_mm, other.end_mm)
        ):
            continue
        gap = bump_geom.distance(f.shape) - f.radius - half_w
        if gap < min_self_gap - 1.0e-9:
            if other.is_arc and other.arc_id in adjacent_arc_ids:
                orig_gap = orig_line.distance(f.shape) - f.radius - half_w
                if gap >= orig_gap - 1.0e-9:
                    continue
            return False, "same_net_clearance"

    # Return-ground component pad buffer: keep meander excursions >= max(2.0 * W, 0.45 mm)
    # from foreign component pads so coplanar return ground beside the trace isn't pinched.
    min_pad_return_gap = max(_RETURN_GND_PAD_RATIO * nominal_w, _RETURN_GND_PAD_MIN_MM)
    for pad in board.pads:
        if pad.is_placeholder or pad.net == seg.net:
            continue
        on_seg_layer = (pad.plated and pad.drill_mm > 0.0) or _on_layer(seg.layer, pad.layer)
        if not on_seg_layer or pad.width_mm <= 0.0 or pad.height_mm <= 0.0:
            continue
        # Fast bounding check before exact pad_shape distance.
        pad_rad = 0.5 * math.hypot(pad.width_mm, pad.height_mm)
        if bump_geom.distance(Point(pad.x_mm, pad.y_mm)) - pad_rad - half_w > min_pad_return_gap:
            continue
        if bump_geom.distance(pad_shape(pad)) - half_w < min_pad_return_gap - 1.0e-9:
            return False, "return_ground_pad_buffer"

    return True, "ok"


# ---------------------------------------------------------------------------
# Per-Segment Search & Flexible Standalone GND Stitching Via Relocation
# ---------------------------------------------------------------------------
def _segment_in_region(seg: TraceSegment, region: tuple[float, float, float, float] | None) -> bool:
    if region is None:
        return False
    min_x, min_y, max_x, max_y = region
    if min_x > max_x:
        min_x, max_x = max_x, min_x
    if min_y > max_y:
        min_y, max_y = max_y, min_y
    mx = 0.5 * (seg.start_mm[0] + seg.end_mm[0])
    my = 0.5 * (seg.start_mm[1] + seg.end_mm[1])
    return min_x <= mx <= max_x and min_y <= my <= max_y


def _ordered_center_fractions(
    seg: TraceSegment,
    avoid_nodes_mm: Sequence[tuple[float, float, float]],
) -> tuple[float, ...]:
    base = (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9, 0.0, 1.0)
    if not avoid_nodes_mm:
        return base
    p0, p1 = seg.start_mm, seg.end_mm

    def _cf_key(cf: float) -> tuple[int, float, float]:
        pt = (p0[0] + cf * (p1[0] - p0[0]), p0[1] + cf * (p1[1] - p0[1]))
        margin = _avoid_node_min_margin(pt, avoid_nodes_mm)
        outside = 0 if margin >= 0.0 else 1
        # Outside avoid zones: prefer centered windows; inside: maximize margin away from nodes.
        return (outside, abs(cf - 0.5) if outside == 0 else -margin, abs(cf - 0.5))

    return tuple(sorted(base, key=_cf_key))


def _search_segment_meander(
    scene: Scene,
    board: BoardGeometry,
    seg_index: int,
    seg: TraceSegment,
    nominal_w: float,
    remaining_delta_mm: float,
    arm_gap_mm: float,
    partner_net: str | None,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    enforce_avoid_nodes: bool = True,
) -> tuple[_BuiltMeander | None, str]:
    """Find the best obstacle-free meander on `seg` adding up to `remaining_delta_mm`."""
    seg_len = _chord_length(seg)
    pitch_arm = arm_gap_mm + nominal_w
    corner_deg, _ = _effective_arc_corner_deg(config.arc_angle_deg)
    min_lead = max(_MIN_LEAD_MM, 0.5 * nominal_w)
    usable_len = seg_len - 2.0 * min_lead
    if usable_len <= 0.0:
        return None, "segment_too_short"

    # Compute minimum delta for 1 bump at min_amplitude_mm.
    if config.style == "arc":
        _, _, _, min_bump_span, min_bump_delta = _arc_bump_metrics(
            config.min_amplitude_mm, pitch_arm, corner_deg
        )
    else:
        _, _, _, min_bump_span, min_bump_delta = _miter45_bump_metrics(
            config.min_amplitude_mm, pitch_arm
        )
    if min_bump_span > usable_len + _EPS:
        return None, "segment_too_short_for_bump"

    if config.preferred_side is not None:
        ps = int(config.preferred_side)
        sides: tuple[int, int] = (ps, -ps)
    else:
        sides = _preferred_side_away_from_partner(board, seg, partner_net)
    centers = _ordered_center_fractions(seg, config.avoid_nodes_mm)

    # Estimate maximum bump count that could possibly fit in usable_len.
    min_period = max(pitch_arm, min_bump_span * 0.5)
    max_bumps = max(1, min(64, int(usable_len // max(min_period, 0.05)) + 1))

    best_partial: _BuiltMeander | None = None
    last_reason = "blocked_by_obstacles"

    for side in sides:
        # Phase A: Try exact hit of `remaining_delta_mm` across valid bump counts.
        exact_candidates: list[tuple[int, float]] = []
        for n_bumps in range(1, max_bumps + 1):
            delta_per = remaining_delta_mm / n_bumps
            if config.style == "arc":
                amp = _arc_amplitude_for_delta(delta_per, pitch_arm, corner_deg)
            else:
                amp = _miter45_amplitude_for_delta(delta_per, pitch_arm)

            if amp < config.min_amplitude_mm - _EPS:
                if n_bumps == 1:
                    if min_bump_delta < 1.95 * remaining_delta_mm:
                        amp = config.min_amplitude_mm
                    else:
                        last_reason = "delta_below_min_amplitude"
                        break
                else:
                    break

            if config.max_amplitude_mm is not None and amp > config.max_amplitude_mm + _EPS:
                continue
            exact_candidates.append((n_bumps, amp))

        if config.preferred_amplitude_mm is not None and len(exact_candidates) > 1:
            pref_a = float(config.preferred_amplitude_mm)
            exact_candidates.sort(key=lambda item: (abs(item[1] - pref_a), item[0]))
        elif len(exact_candidates) > 1:
            # Prefer balanced multi-wave aspect ratios (~1.4..2.0x arm pitch, >= ~1.38 mm)
            # instead of stretching 1 single tall needle bump when multi-wave fits cleanly.
            a_knee = (
                pitch_arm * (1.0 - math.cos(math.radians(corner_deg)))
                if config.style == "arc"
                else 0.70 * pitch_arm
            )
            ideal_a = max(1.38, 1.42 * pitch_arm, config.min_amplitude_mm)
            if config.max_amplitude_mm is not None:
                ideal_a = min(ideal_a, float(config.max_amplitude_mm))
            exact_candidates.sort(
                key=lambda item: (
                    1 if (item[0] > 1 and item[1] < a_knee - 1.0e-6) else 0,
                    abs(item[1] - ideal_a),
                    item[0],
                )
            )

        for n_bumps, amp in exact_candidates:
            for cf in centers:
                built = _build_meander_primitives(
                    seg,
                    nominal_w,
                    style=config.style,
                    amplitude_mm=amp,
                    arm_gap_mm=arm_gap_mm,
                    bumps=n_bumps,
                    side=side,
                    arc_angle_deg=config.arc_angle_deg,
                    center_fraction=cf,
                )
                if built is None:
                    break
                ok, why = _check_meander_clear(
                    scene,
                    board,
                    seg_index,
                    seg,
                    nominal_w,
                    built,
                    config,
                    si_keepouts,
                    enforce_avoid_nodes=enforce_avoid_nodes,
                )
                if ok:
                    return built, "ok"
                last_reason = why

        # Phase B: Obstacle-constrained binary search for maximum legal partial meander.
        amp_hi_cap = (
            config.max_amplitude_mm
            if config.max_amplitude_mm is not None
            else max(config.min_amplitude_mm * 4.0, remaining_delta_mm)
        )
        for n_bumps in range(max_bumps, 0, -1):
            delta_per = remaining_delta_mm / n_bumps
            if config.style == "arc":
                target_amp = _arc_amplitude_for_delta(delta_per, pitch_arm, corner_deg)
            else:
                target_amp = _miter45_amplitude_for_delta(delta_per, pitch_arm)
            hi = min(target_amp, amp_hi_cap)
            lo = config.min_amplitude_mm
            if hi < lo - _EPS:
                continue

            for cf in centers[:5]:
                test_lo = _build_meander_primitives(
                    seg,
                    nominal_w,
                    style=config.style,
                    amplitude_mm=lo,
                    arm_gap_mm=arm_gap_mm,
                    bumps=n_bumps,
                    side=side,
                    arc_angle_deg=config.arc_angle_deg,
                    center_fraction=cf,
                )
                if test_lo is None:
                    continue
                ok_lo, why_lo = _check_meander_clear(
                    scene,
                    board,
                    seg_index,
                    seg,
                    nominal_w,
                    test_lo,
                    config,
                    si_keepouts,
                    enforce_avoid_nodes=enforce_avoid_nodes,
                )
                if not ok_lo:
                    last_reason = why_lo
                    continue

                best_here = test_lo
                a_lo, a_hi = lo, hi
                for _ in range(14):
                    mid = 0.5 * (a_lo + a_hi)
                    cand = _build_meander_primitives(
                        seg,
                        nominal_w,
                        style=config.style,
                        amplitude_mm=mid,
                        arm_gap_mm=arm_gap_mm,
                        bumps=n_bumps,
                        side=side,
                        arc_angle_deg=config.arc_angle_deg,
                        center_fraction=cf,
                    )
                    if cand is None:
                        a_hi = mid
                        continue
                    ok_mid, _ = _check_meander_clear(
                        scene,
                        board,
                        seg_index,
                        seg,
                        nominal_w,
                        cand,
                        config,
                        si_keepouts,
                        enforce_avoid_nodes=enforce_avoid_nodes,
                    )
                    if ok_mid:
                        best_here = cand
                        a_lo = mid
                    else:
                        a_hi = mid

                if best_here.delta_length_mm <= remaining_delta_mm + config.length_tolerance_mm:
                    if (
                        best_partial is None
                        or best_here.delta_length_mm > best_partial.delta_length_mm
                    ):
                        best_partial = best_here
                    if remaining_delta_mm - best_here.delta_length_mm <= config.length_tolerance_mm:
                        return best_here, "ok"

    return best_partial, last_reason


def _via_spans_layer(board: BoardGeometry, via: Via, layer: str) -> bool:
    cu_names = [ly.name for ly in board.copper_layers()]
    if all(name in cu_names for name in (layer, via.start_layer, via.end_layer)):
        lo, hi = sorted((cu_names.index(via.start_layer), cu_names.index(via.end_layer)))
        return lo <= cu_names.index(layer) <= hi
    return True


def _is_ground_net(board: BoardGeometry, net: str) -> bool:
    if not net or is_unassigned_net_name(net):
        return False
    ni = board.nets.get(net)
    if ni is not None and ni.is_ground:
        return True
    return is_ground_like_net(net)


def _meander_corridor_scene(board: BoardGeometry) -> Scene:
    """Build a `Scene` treating repourable ground flood polygons as dynamic pour."""
    target = (
        replace(
            board,
            polygons=[p for p in board.polygons if not _is_ground_net(board, p.net)],
        )
        if any(_is_ground_net(board, p.net) for p in board.polygons)
        else board
    )
    rules = board.design_rules
    clearances: dict[str, float] = {}
    if rules is not None:
        if rules.min_clearance_mm is not None and rules.min_clearance_mm > 0.0:
            clearances["clearance_mm"] = float(rules.min_clearance_mm)
        if rules.hole_clearance_mm is not None and rules.hole_clearance_mm > 0.0:
            clearances["hole_clearance_mm"] = float(rules.hole_clearance_mm)
        if rules.edge_clearance_mm is not None and rules.edge_clearance_mm > 0.0:
            clearances["board_edge_clearance_mm"] = float(rules.edge_clearance_mm)
        if rules.min_trace_width_mm is not None and rules.min_trace_width_mm > 0.0:
            clearances["min_trace_width_mm"] = float(rules.min_trace_width_mm)
    return Scene(target, params={"clearances_mm": clearances} if clearances else None)


def _is_standalone_gnd_via(board: BoardGeometry, via: Via) -> bool:
    """True when `via` is a standalone GND stitching via (not near pads, not a trace endpoint)."""
    if via.is_tht_pad or not _is_ground_net(board, via.net):
        return False
    vpt = Point(via.x_mm, via.y_mm)
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if math.hypot(via.x_mm - pad.x_mm, via.y_mm - pad.y_mm) < _STANDALONE_VIA_PAD_CLEAR_MM:
            return False
        if pad.width_mm > 0.0 and pad.height_mm > 0.0 and pad_shape(pad).distance(vpt) < 0.35:
            return False
    ep_tol = max(0.5 * via.pad_mm, 0.15)
    for tr in board.traces:
        if (
            math.hypot(via.x_mm - tr.start_mm[0], via.y_mm - tr.start_mm[1]) <= ep_tol
            or math.hypot(via.x_mm - tr.end_mm[0], via.y_mm - tr.end_mm[1]) <= ep_tol
        ):
            return False
        if tr.net == via.net and LineString((tr.start_mm, tr.end_mm)).distance(vpt) <= max(
            0.5 * tr.width_mm, 0.08
        ):
            return False
    return True


def _gnd_pour_union_by_layer(board: BoardGeometry, gnd_net: str) -> dict[str, BaseGeometry]:
    """Collect explicit same-net GND pour/polygon unions per copper layer."""
    cu_names = [ly.name for ly in board.copper_layers()] or sorted(
        {p.layer for p in board.polygons} | {p.layer for p in board.pours}
    )
    by_layer: dict[str, BaseGeometry] = {}
    for ly in cu_names:
        geoms: list[BaseGeometry] = []
        for poly in board.polygons:
            if poly.net == gnd_net and _on_layer(ly, poly.layer):
                geoms.append(_region(poly.exterior_mm, poly.holes_mm))
        for pour in board.pours:
            if pour.net == gnd_net and _on_layer(ly, pour.layer) and len(pour.exterior_mm) >= 3:
                geoms.append(_region(pour.exterior_mm))
        if geoms:
            merged = shp.union_all(geoms)
            if not merged.is_empty:
                by_layer[ly] = merged
    return by_layer


def _find_gnd_via_relocation_or_delete(
    board_free: BoardGeometry,
    scene_free: Scene,
    via: Via,
    meander_geom: BaseGeometry,
    seg: TraceSegment,
    nominal_w: float,
    side: int,
    amplitude_mm: float,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    gnd_pours: dict[str, BaseGeometry],
    already_placed: Sequence[Point2D],
) -> tuple[str, Point2D | None] | None:
    """Find a legal `(action, to_mm)` (`"move"` or `"delete"`) for a blocking standalone GND via."""
    seg_len = _chord_length(seg)
    ux = (seg.end_mm[0] - seg.start_mm[0]) / seg_len
    uy = (seg.end_mm[1] - seg.start_mm[1]) / seg_len
    nx, ny = -uy * side, ux * side

    via_rad = 0.5 * via.pad_mm
    half_w = 0.5 * nominal_w
    min_drc = max(scene_free.limits.copper, scene_free.limits.hole) + config.clearance_margin_mm
    obs_clear = max(_RELOCATED_VIA_OBSTACLE_CLEAR_MM, via_rad + min_drc)
    pad_clear = (via_rad + min_drc) if config.allow_via_between_pads else obs_clear

    cu_names = [ly.name for ly in board_free.copper_layers()]
    if cu_names and via.start_layer in cu_names and via.end_layer in cu_names:
        lo, hi = sorted((cu_names.index(via.start_layer), cu_names.index(via.end_layer)))
        spanned_layers = set(cu_names[lo : hi + 1])
    else:
        spanned_layers = set(cu_names) or {seg.layer}

    # Build candidate relocation points sorted by shortest displacement from `(via.x_mm, via.y_mm)`.
    cand_pts: list[Point2D] = []
    proj_t = (via.x_mm - seg.start_mm[0]) * ux + (via.y_mm - seg.start_mm[1]) * uy
    base_d = amplitude_mm + half_w + obs_clear + 0.05
    for d_off in (0.0, 0.3, 0.6, 1.0, 1.5, 2.0, 2.6):
        d_lat = base_d + d_off
        for dt in (0.0, -0.6, 0.6, -1.2, 1.2, -2.0, 2.0):
            t_pos = proj_t + dt
            cand_pts.append(
                (
                    round(seg.start_mm[0] + t_pos * ux + d_lat * nx, 3),
                    round(seg.start_mm[1] + t_pos * uy + d_lat * ny, 3),
                )
            )
    # Also sample polar rings around original via location (including opposite side of trunk).
    for rad in (0.9, 1.25, 1.6, 2.0, 2.5, 3.0, 3.5):
        for k in range(16):
            ang = (2.0 * math.pi * k) / 16.0
            cand_pts.append(
                (
                    round(via.x_mm + rad * math.cos(ang), 3),
                    round(via.y_mm + rad * math.sin(ang), 3),
                )
            )

    seen_pts: set[Point2D] = set()
    unique_cands: list[Point2D] = []
    for pt in cand_pts:
        if pt not in seen_pts:
            seen_pts.add(pt)
            unique_cands.append(pt)
    unique_cands.sort(key=lambda pt: math.hypot(pt[0] - via.x_mm, pt[1] - via.y_mm))

    relevant_pours = {ly: geom for ly, geom in gnd_pours.items() if ly in spanned_layers}

    for cx, cy in unique_cands:
        pt = Point(cx, cy)
        # 1. Board outline & edge clearance.
        if scene_free.outline is not None:
            if not scene_free.outline.covers(pt):
                continue
            if pt.distance(scene_free.outline.boundary) < scene_free.limits.edge + via_rad - 1.0e-9:
                continue

        # 2. Must lie on same-net GND pour wherever explicit GND pours exist on spanned layers.
        if relevant_pours:
            via_disk = pt.buffer(via_rad, quad_segs=16)
            if not all(pour_geom.covers(via_disk) for pour_geom in relevant_pours.values()):
                continue

        # 3. Outside planned meander envelope + >= 0.8 mm obstacle clearance.
        if meander_geom.distance(pt) - half_w < obs_clear - 1.0e-9:
            continue

        # 4. Keepouts (board keepouts + SI crystal keepouts).
        ko_blocked = False
        for ko in board_free.keepouts:
            if (
                any(_on_layer(ly, ko.layer) for ly in spanned_layers)
                and _region(ko.exterior_mm).distance(pt) < via_rad + config.clearance_margin_mm
            ):
                ko_blocked = True
                break
        if ko_blocked:
            continue
        for kz in si_keepouts:
            if ("xtal" in kz.reason.lower() or "晶振" in kz.reason) and kz.geometry.distance(
                pt
            ) < via_rad:
                ko_blocked = True
                break
        if ko_blocked:
            continue

        # 5. Distance from existing/placed vias.
        via_blocked = False
        for px, py in already_placed:
            if math.hypot(cx - px, cy - py) < max(
                _RELOCATED_VIA_OBSTACLE_CLEAR_MM, 2.0 * via_rad + min_drc
            ):
                via_blocked = True
                break
        if via_blocked:
            continue
        for ov in board_free.vias:
            dist_center = math.hypot(cx - ov.x_mm, cy - ov.y_mm)
            if ov.net == via.net:
                if dist_center < max(
                    _RELOCATED_VIA_OBSTACLE_CLEAR_MM,
                    via_rad + 0.5 * ov.pad_mm + scene_free.limits.hole,
                ):
                    via_blocked = True
                    break
            else:
                if dist_center - 0.5 * ov.pad_mm < obs_clear - 1.0e-9:
                    via_blocked = True
                    break
        if via_blocked:
            continue

        # 6. Distance from traces across spanned layers (excluding `seg`).
        tr_blocked = False
        for tr in board_free.traces:
            if tr.layer not in spanned_layers:
                continue
            if tr is seg:
                continue
            d_edge = LineString((tr.start_mm, tr.end_mm)).distance(pt) - 0.5 * tr.width_mm
            req = (via_rad + min_drc) if tr.net == via.net else obs_clear
            if d_edge < req - 1.0e-9:
                tr_blocked = True
                break
        if tr_blocked:
            continue

        # 7. Distance from component pads.
        pad_blocked = False
        for pad in board_free.pads:
            if pad.is_placeholder:
                continue
            on_spanned = (pad.plated and pad.drill_mm > 0.0) or any(
                _on_layer(ly, pad.layer) for ly in spanned_layers
            )
            if not on_spanned or pad.width_mm <= 0.0 or pad.height_mm <= 0.0:
                continue
            req = (via_rad + min_drc) if pad.net == via.net else pad_clear
            if pad_shape(pad).distance(pt) < req - 1.0e-9:
                pad_blocked = True
                break
        if pad_blocked:
            continue

        # 8. Foreign copper polygons on spanned layers.
        poly_blocked = False
        for poly in board_free.polygons:
            if poly.net == via.net:
                continue
            if (
                any(_on_layer(ly, poly.layer) for ly in spanned_layers)
                and _region(poly.exterior_mm, poly.holes_mm).distance(pt) < obs_clear - 1.0e-9
            ):
                poly_blocked = True
                break
        if poly_blocked:
            continue

        return ("move", (cx, cy))

    # Fallback: delete if surrounded by other same-net GND stitching vias within 4.0 mm.
    nearby_same_gnd = sum(
        1
        for ov in board_free.vias
        if ov.net == via.net
        and math.hypot(ov.x_mm - via.x_mm, ov.y_mm - via.y_mm) <= _REDUNDANT_GND_VIA_RADIUS_MM
    )
    if nearby_same_gnd >= 2:
        return ("delete", None)
    return None


def _try_segment_with_gnd_via_relocation(
    board: BoardGeometry,
    seg_index: int,
    seg: TraceSegment,
    nominal_w: float,
    remaining_delta_mm: float,
    arm_gap_mm: float,
    partner_net: str | None,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    standalone_via_indices: Sequence[int],
    via_patch_prefix: str,
    *,
    enforce_avoid_nodes: bool = True,
) -> tuple[list[AdditivePatch], _BuiltMeander | None, str]:
    """Attempt relocating/deleting 1..3 blocking standalone GND vias to unlock a clean meander."""
    if not standalone_via_indices:
        return [], None, "no_standalone_gnd_vias"

    seg_line = LineString((seg.start_mm, seg.end_mm))
    max_amp_reach = (
        config.max_amplitude_mm
        if config.max_amplitude_mm is not None
        else min(6.0, max(2.5, remaining_delta_mm * 1.25))
    )
    corridor_reach = max_amp_reach + nominal_w + 1.5

    nearby_vias: list[tuple[float, int, Via]] = []
    for v_idx in standalone_via_indices:
        v = board.vias[v_idx]
        if not _via_spans_layer(board, v, seg.layer):
            continue
        dist = seg_line.distance(Point(v.x_mm, v.y_mm))
        if dist <= corridor_reach:
            nearby_vias.append((dist, v_idx, v))
    if not nearby_vias:
        return [], None, "no_nearby_gnd_vias"

    nearby_vias.sort(key=lambda item: (item[0], item[1]))
    # Test with nearby standalone GND vias removed to find which 1..3 vias block the meander.
    candidate_sets: list[list[tuple[int, Via]]] = [[(vi, v) for _, vi, v in nearby_vias]]
    if len(nearby_vias) > 3:
        candidate_sets.append([(vi, v) for _, vi, v in nearby_vias[:3]])

    for cand_set in candidate_sets:
        rm_set = {vi for vi, _ in cand_set}
        board_free = replace(
            board,
            vias=[v for idx_v, v in enumerate(board.vias) if idx_v not in rm_set],
        )
        scene_free = _meander_corridor_scene(board_free)
        free_built, free_why = _search_segment_meander(
            scene_free,
            board_free,
            seg_index,
            seg,
            nominal_w,
            remaining_delta_mm,
            arm_gap_mm,
            partner_net,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_nodes,
        )
        if free_built is None:
            continue

        free_geom = _meander_geometry(free_built, config.arc_segments)
        min_drc = max(scene_free.limits.copper, scene_free.limits.hole) + config.clearance_margin_mm
        colliding: list[tuple[int, Via]] = []
        for vi, v in cand_set:
            gap = free_geom.distance(Point(v.x_mm, v.y_mm)) - 0.5 * nominal_w - 0.5 * v.pad_mm
            if gap < min_drc + 0.02:
                colliding.append((vi, v))
        if not (1 <= len(colliding) <= 3):
            continue

        # Build exact board without ONLY the 1..3 colliding vias so other GND vias stay in place.
        colliding_ids = {vi for vi, _ in colliding}
        board_only_colliding_removed = replace(
            board,
            vias=[v for idx_v, v in enumerate(board.vias) if idx_v not in colliding_ids],
        )
        scene_colliding_free = _meander_corridor_scene(board_only_colliding_removed)
        gnd_pours_cache: dict[str, dict[str, BaseGeometry]] = {}
        placed_spots: list[Point2D] = []
        via_patches: list[AdditivePatch] = []
        reloc_ok = True

        for k_idx, (_, v) in enumerate(colliding, start=1):
            if v.net not in gnd_pours_cache:
                gnd_pours_cache[v.net] = _gnd_pour_union_by_layer(
                    board_only_colliding_removed, v.net
                )
            decision = _find_gnd_via_relocation_or_delete(
                board_only_colliding_removed,
                scene_colliding_free,
                v,
                free_geom,
                seg,
                nominal_w,
                free_built.side,
                free_built.amplitude_mm,
                config,
                si_keepouts,
                gnd_pours_cache[v.net],
                placed_spots,
            )
            if decision is None:
                reloc_ok = False
                break
            action, to_pt = decision
            if to_pt is not None:
                placed_spots.append(to_pt)
            via_layer = (
                f"{v.start_layer}->{v.end_layer}"
                if v.start_layer and v.end_layer and v.start_layer != v.end_layer
                else (v.start_layer or seg.layer)
            )
            rationale = (
                f"Relocate standalone {v.net} stitching via from ({v.x_mm:.3f}, {v.y_mm:.3f}) mm "
                f"to ({to_pt[0]:.3f}, {to_pt[1]:.3f}) mm to clear single-segment meander corridor."
                if action == "move" and to_pt is not None
                else f"Remove redundant standalone {v.net} stitching via at "
                f"({v.x_mm:.3f}, {v.y_mm:.3f}) mm (backed up by neighboring GND vias within 4 mm) "
                "to clear meander corridor."
            )
            via_patches.append(
                AdditivePatch(
                    patch_id=f"{via_patch_prefix}-via-{k_idx}",
                    kind=PatchKind.MOVE_STITCHING_VIA,
                    net=v.net,
                    layer=via_layer,
                    params={
                        "from_mm": [v.x_mm, v.y_mm],
                        "to_mm": [to_pt[0], to_pt[1]] if to_pt is not None else None,
                        "action": action,
                        "drill_mm": v.drill_mm,
                        "pad_mm": v.pad_mm,
                    },
                    rationale=rationale,
                )
            )

        if not reloc_ok or not via_patches:
            continue

        # Virtually apply the via move/delete patch(es) FIRST and re-verify meander clearance!
        board_after_vias, v_summary = apply_patches_to_geometry(board, via_patches)
        if v_summary.skipped_patches:
            continue
        scene_after_vias = _meander_corridor_scene(board_after_vias)
        verified_built, verified_why = _search_segment_meander(
            scene_after_vias,
            board_after_vias,
            seg_index,
            board_after_vias.traces[seg_index],
            nominal_w,
            remaining_delta_mm,
            arm_gap_mm,
            partner_net,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_nodes,
        )
        if verified_built is not None:
            return via_patches, verified_built, "ok"
        _ = (free_why, verified_why)

    return [], None, "gnd_via_relocation_blocked"


def _normalize_bbox(
    bbox: Sequence[float],
) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0
    return (x0, y0, x1, y1)


def _segment_in_bbox(
    seg: TraceSegment,
    bbox: tuple[float, float, float, float],
    *,
    tol_mm: float = 1.0e-3,
) -> bool:
    min_x, min_y, max_x, max_y = _normalize_bbox(bbox)
    mx = 0.5 * (seg.start_mm[0] + seg.end_mm[0])
    my = 0.5 * (seg.start_mm[1] + seg.end_mm[1])
    return min_x - tol_mm <= mx <= max_x + tol_mm and min_y - tol_mm <= my <= max_y + tol_mm


def _allowed_bboxes_for_net(
    config: MeanderConfig,
    net: str,
) -> tuple[bool, tuple[tuple[float, float, float, float], ...]]:
    """Return ``(is_restricted, allowed_bboxes)`` for candidate segment filtering on ``net``."""
    matched_ledgers: list[dict[str, Any]] = []
    for ledger in config.span_ledgers:
        l_nets = ledger.get("nets")
        if not l_nets or net in l_nets:
            matched_ledgers.append(ledger)

    if not config.allowed_span_bboxes_mm and not matched_ledgers:
        return False, ()

    bboxes: list[tuple[float, float, float, float]] = []
    for ledger in matched_ledgers:
        if not bool(ledger.get("tune_allowed", True)):
            continue
        bb = ledger.get("bbox_mm")
        if isinstance(bb, (list, tuple)) and len(bb) == 4:
            bboxes.append(_normalize_bbox(bb))
    for bb in config.allowed_span_bboxes_mm:
        bboxes.append(_normalize_bbox(bb))
    return True, tuple(bboxes)


def _measure_span_net_metrics(
    board: BoardGeometry,
    net: str,
    bbox: tuple[float, float, float, float] | None,
    *,
    length_override_mm: float | None = None,
) -> tuple[float, float, str, float, float]:
    """Return ``(length_mm, delay_ps, primary_layer, nominal_w, ps_per_mm)`` for ``net``."""
    segs = [
        t
        for t in board.traces
        if t.net == net and _seg_length(t) > 1.0e-6 and (bbox is None or _segment_in_bbox(t, bbox))
    ]
    if not segs and bbox is not None:
        # Fallback: include segments intersecting the bbox if midpoint check found none.
        min_x, min_y, max_x, max_y = _normalize_bbox(bbox)
        region_box = box(min_x - 1.0e-3, min_y - 1.0e-3, max_x + 1.0e-3, max_y + 1.0e-3)
        segs = [
            t
            for t in board.traces
            if t.net == net
            and _seg_length(t) > 1.0e-6
            and LineString((t.start_mm, t.end_mm)).intersects(region_box)
        ]

    by_layer: dict[str, float] = {}
    for tr in segs:
        by_layer[tr.layer] = by_layer.get(tr.layer, 0.0) + _seg_length(tr)
    if not by_layer:
        for tr in board.traces:
            if tr.net == net:
                by_layer[tr.layer] = by_layer.get(tr.layer, 0.0) + _seg_length(tr)
    if not by_layer:
        cu = board.copper_layers()
        primary_ly = cu[0].name if cu else "TopLayer"
        nominal_w = 0.2
    else:
        primary_ly = max(by_layer.items(), key=lambda kv: (kv[1], kv[0]))[0]
        nominal_w = _trunk_nominal_width_mm(board, net, primary_ly) or 0.2

    primary_ps_per_mm, _ = _layer_delay_ps_per_mm(board, primary_ly, nominal_w)
    if length_override_mm is not None and math.isfinite(length_override_mm):
        length_mm = max(0.0, float(length_override_mm))
        return length_mm, length_mm * primary_ps_per_mm, primary_ly, nominal_w, primary_ps_per_mm

    cache: dict[tuple[str, float], float] = {}
    total_len = 0.0
    total_ps = 0.0
    for tr in segs:
        seg_l = _seg_length(tr)
        total_len += seg_l
        key = (tr.layer, round(tr.width_mm, 4))
        ps_pm = cache.get(key)
        if ps_pm is None:
            ps_pm, _ = _layer_delay_ps_per_mm(board, tr.layer, tr.width_mm)
            cache[key] = ps_pm
        total_ps += seg_l * ps_pm
    return total_len, total_ps, primary_ly, nominal_w, primary_ps_per_mm


def _plan_net_delta(
    board: BoardGeometry,
    net: str,
    target_delta_mm: float,
    partner_net: str | None,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    patch_prefix: str,
    *,
    allowed_bboxes_override: tuple[tuple[float, float, float, float], ...] | None = None,
    span_meta: dict[str, Any] | None = None,
) -> tuple[
    list[AdditivePatch],
    list[MeanderEditSummary],
    float,
    float | None,
    str | None,
    list[str],
    str | None,
]:
    """Plan meander patch(es) on `net` adding `target_delta_mm`.

    By default (`max_edits_per_net=1`), concentrates 100% of the length tuning onto a SINGLE
    best trunk segment (relocating 1..3 blocking standalone GND stitching vias first when
    `relocate_gnd_vias=True` unlocks a clean single-segment arc meander).
    """
    copper_names = {ly.name for ly in board.copper_layers()} or {t.layer for t in board.traces}

    if allowed_bboxes_override is not None:
        span_restricted = True
        allowed_bboxes = tuple(_normalize_bbox(bb) for bb in allowed_bboxes_override)
    else:
        span_restricted, allowed_bboxes = _allowed_bboxes_for_net(config, net)

    if span_restricted and not allowed_bboxes:
        return (
            [],
            [],
            0.0,
            None,
            None,
            [],
            f"No tune_allowed spans available for net {net!r}.",
        )

    def _in_allowed_spans(tr: TraceSegment) -> bool:
        if not span_restricted:
            return True
        return any(_segment_in_bbox(tr, bb) for bb in allowed_bboxes)

    raw_cands: list[tuple[int, TraceSegment]] = [
        (idx, tr)
        for idx, tr in enumerate(board.traces)
        if tr.net == net
        and tr.editable
        and not tr.is_arc
        and tr.layer in copper_names
        and _chord_length(tr) > 0.2
        and _in_allowed_spans(tr)
    ]
    if not raw_cands and span_restricted:
        # Tune-allowed span may contain freshly routed locked segments from virtual_apply.
        raw_cands = [
            (idx, tr)
            for idx, tr in enumerate(board.traces)
            if tr.net == net
            and not tr.is_arc
            and tr.layer in copper_names
            and _chord_length(tr) > 0.2
            and _in_allowed_spans(tr)
        ]
    if not raw_cands:
        msg = (
            f"No editable trunk segments found on net {net!r} inside allowed tune spans."
            if span_restricted
            else f"No editable trunk segments found on net {net!r}."
        )
        return [], [], 0.0, None, None, [], msg

    nominal_by_layer: dict[str, float] = {}
    for _, tr in raw_cands:
        if tr.layer not in nominal_by_layer:
            nw = _trunk_nominal_width_mm(board, net, tr.layer)
            if nw is not None:
                nominal_by_layer[tr.layer] = nw

    # Filter strictly to segments matching layer trunk nominal width (never step necked segments).
    uniform_cands: list[tuple[int, TraceSegment, float]] = []
    for idx, tr in raw_cands:
        nw = nominal_by_layer.get(tr.layer, tr.width_mm)
        if abs(tr.width_mm - nw) <= max(0.015, 0.05 * nw):
            uniform_cands.append((idx, tr, nw))
    if not uniform_cands:
        return [], [], 0.0, None, None, [], f"No uniform-width trunk segments found on net {net!r}."

    def _seg_avoid_best_margin(tr: TraceSegment) -> float:
        if not config.avoid_nodes_mm:
            return math.inf
        mid = (0.5 * (tr.start_mm[0] + tr.end_mm[0]), 0.5 * (tr.start_mm[1] + tr.end_mm[1]))
        return max(
            _avoid_node_min_margin(tr.start_mm, config.avoid_nodes_mm),
            _avoid_node_min_margin(mid, config.avoid_nodes_mm),
            _avoid_node_min_margin(tr.end_mm, config.avoid_nodes_mm),
        )

    def cand_sort_key(
        item: tuple[int, TraceSegment, float],
    ) -> tuple[int, int, float, str, float, float, int]:
        idx, tr, _ = item
        in_pref = 0 if _segment_in_region(tr, config.preferred_region_mm) else 1
        outside_avoid = 0 if _seg_avoid_best_margin(tr) >= 0.0 else 1
        return (
            in_pref,
            outside_avoid,
            -_seg_length(tr),
            tr.layer,
            round(tr.start_mm[0], 4),
            round(tr.start_mm[1], 4),
            idx,
        )

    ordered_cands = sorted(uniform_cands, key=cand_sort_key)

    warnings: list[str] = []
    if (
        config.style == "arc"
        and abs(config.arc_angle_deg) > 90.0
        and abs(abs(config.arc_angle_deg) - 180.0) > 1.0e-6
    ):
        warnings.append(
            f"arc_angle_deg={config.arc_angle_deg:g} clamped to 90deg corners "
            "to prevent self-pinching."
        )

    scene_base = _meander_corridor_scene(board)
    min_clear_base = scene_base.limits.copper + config.clearance_margin_mm

    def _arm_gap_for(layer: str, nominal_w: float) -> float:
        _, h_diel = _layer_delay_ps_per_mm(board, layer, nominal_w)
        if config.spacing_mm is not None:
            return max(float(config.spacing_mm), min_clear_base)
        return max(
            config.spacing_ratio * nominal_w,
            config.spacing_ratio * h_diel,
            min_clear_base,
        )

    standalone_via_indices = (
        [vi for vi, v in enumerate(board.vias) if _is_standalone_gnd_via(board, v)]
        if config.relocate_gnd_vias
        else []
    )

    def _search_single_segment_pass(
        enforce_avoid: bool,
    ) -> tuple[list[AdditivePatch], tuple[int, TraceSegment, float, _BuiltMeander] | None, str]:
        best_choice: tuple[int, TraceSegment, float, _BuiltMeander] | None = None
        best_via_patches: list[AdditivePatch] = []
        last_why = "no_feasible_corridor"

        # 1) Clean single-segment pass (0 via moves) looking for exact 0.00 mm target match.
        for idx, seg, nominal_w in ordered_cands:
            arm_gap = _arm_gap_for(seg.layer, nominal_w)
            built, why = _search_segment_meander(
                scene_base,
                board,
                idx,
                seg,
                nominal_w,
                target_delta_mm,
                arm_gap,
                partner_net,
                config,
                si_keepouts,
                enforce_avoid_nodes=enforce_avoid,
            )
            if built is None:
                last_why = why
                continue
            if target_delta_mm - built.delta_length_mm <= config.length_tolerance_mm:
                return [], (idx, seg, nominal_w, built), "ok"
            if (
                best_choice is None
                or built.delta_length_mm > best_choice[3].delta_length_mm + 1.0e-6
            ):
                best_choice = (idx, seg, nominal_w, built)
                best_via_patches = []

        # 2) Flexible standalone GND stitching via relocation pass for full single-segment hit.
        if standalone_via_indices:
            for idx, seg, nominal_w in ordered_cands:
                arm_gap = _arm_gap_for(seg.layer, nominal_w)
                v_patches, v_built, v_why = _try_segment_with_gnd_via_relocation(
                    board,
                    idx,
                    seg,
                    nominal_w,
                    target_delta_mm,
                    arm_gap,
                    partner_net,
                    config,
                    si_keepouts,
                    standalone_via_indices,
                    patch_prefix,
                    enforce_avoid_nodes=enforce_avoid,
                )
                if v_built is None:
                    if last_why == "no_feasible_corridor":
                        last_why = v_why
                    continue
                if target_delta_mm - v_built.delta_length_mm <= config.length_tolerance_mm:
                    return v_patches, (idx, seg, nominal_w, v_built), "ok"
                if (
                    best_choice is None
                    or v_built.delta_length_mm
                    > best_choice[3].delta_length_mm + config.length_tolerance_mm
                ):
                    best_choice = (idx, seg, nominal_w, v_built)
                    best_via_patches = v_patches

        return best_via_patches, best_choice, last_why

    via_patches_single, single_choice, last_reason = _search_single_segment_pass(enforce_avoid=True)
    if single_choice is None and config.avoid_nodes_mm:
        via_patches_single, single_choice, last_reason = _search_single_segment_pass(
            enforce_avoid=False
        )
        if single_choice is not None:
            warnings.append(
                f"avoid_nodes_mm relaxed on {net}: net span could not clear all "
                "stagger radii simultaneously."
            )

    accept_tol = max(config.length_tolerance_mm, config.acceptable_tolerance_mm)

    # Emit single-segment result whenever:
    # - `max_edits_per_net == 1` (the default: NEVER split across multiple segments!), OR
    # - A single segment already achieved `target_delta_mm` within `accept_tol`!
    if single_choice is not None and (
        config.max_edits_per_net == 1
        or (target_delta_mm - single_choice[3].delta_length_mm <= accept_tol)
    ):
        idx, seg, nominal_w, built = single_choice
        arc_3pt_mm, kicad_primitives = _build_arc_3pt_and_kicad_primitives(
            board, seg, nominal_w, built
        )
        edit_payload: dict[str, Any] = {
            "original_mm": line_values(seg),
            "lines_mm": built.lines_mm,
            "arcs_mm": built.arcs_mm,
            "arc_3pt_mm": arc_3pt_mm,
            "style": config.style,
            "delta_length_mm": round(built.delta_length_mm, 6),
        }
        if kicad_primitives is not None:
            edit_payload["kicad_primitives"] = kicad_primitives
        summary = MeanderEditSummary(
            net=net,
            layer=seg.layer,
            style=config.style,
            nominal_width_mm=nominal_w,
            original_length_mm=_chord_length(seg),
            new_length_mm=built.new_length_mm,
            delta_length_mm=built.delta_length_mm,
            amplitude_mm=built.amplitude_mm,
            spacing_mm=built.spacing_mm,
            bumps=built.bumps,
            arc_angle_deg=built.arc_angle_deg,
            side=built.side,
            segment_index=idx,
            meander_center_mm=built.center_mm,
            arc_3pt_mm=tuple(arc_3pt_mm),
            kicad_primitives=kicad_primitives,
        )
        patch_params: dict[str, Any] = {
            "meander_edits": [edit_payload],
            "style": config.style,
            "mode": config.mode,
            "nominal_width_mm": nominal_w,
            "arc_segments": _effective_patch_arc_segments(config, built.arcs_mm),
            "delta_length_mm": round(built.delta_length_mm, 6),
        }
        if span_meta:
            if span_meta.get("span_id"):
                patch_params["span_id"] = str(span_meta["span_id"])
            if span_meta.get("role"):
                patch_params["role"] = str(span_meta["role"])
            if "lock" in span_meta:
                patch_params["lock"] = bool(span_meta["lock"])
        meander_patch = AdditivePatch(
            patch_id=f"{patch_prefix}-1",
            kind=PatchKind.MEANDER_TRACE,
            net=net,
            layer=seg.layer,
            params=patch_params,
            rationale=(
                f"Deterministic single-segment {config.style} meander on {net} ({seg.layer}), "
                f"width locked at {nominal_w:.4f} mm, +{built.delta_length_mm:.4f} mm."
            ),
            fallback_advice=(
                "Corridor blocked automatic meander; widen local clearance "
                "or specify preferred_region_mm."
            ),
        )
        rem = max(0.0, target_delta_mm - built.delta_length_mm)
        if rem > accept_tol:
            warnings.append(
                f"Partial single-segment length match on {net}: achieved "
                f"+{built.delta_length_mm:.4f} mm of +{target_delta_mm:.4f} mm "
                f"(remaining {rem:.4f} mm; max_edits_per_net=1)."
            )
        return (
            [*via_patches_single, meander_patch],
            [summary],
            built.delta_length_mm,
            nominal_w,
            seg.layer,
            warnings,
            None,
        )

    if config.max_edits_per_net == 1:
        return [], [], 0.0, None, None, warnings, last_reason

    # Multi-segment fallback ONLY when `config.max_edits_per_net > 1` was explicitly requested
    # and no single segment could absorb `target_delta_mm` within `accept_tol`.
    working_board = board
    scene_work = scene_base
    remaining = target_delta_mm
    achieved = 0.0
    all_via_patches: list[AdditivePatch] = []
    edits_by_layer: dict[str, list[dict[str, Any]]] = {}
    summaries: list[MeanderEditSummary] = []
    primary_layer: str | None = None
    primary_width: float | None = None
    enforce_avoid_multi = bool(config.avoid_nodes_mm)

    for idx, seg, nominal_w in ordered_cands:
        if remaining <= config.length_tolerance_mm or len(summaries) >= config.max_edits_per_net:
            break
        arm_gap = _arm_gap_for(seg.layer, nominal_w)
        cur_seg = working_board.traces[idx]
        built, reason = _search_segment_meander(
            scene_work,
            working_board,
            idx,
            cur_seg,
            nominal_w,
            remaining,
            arm_gap,
            partner_net,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_multi,
        )
        v_patches_here: list[AdditivePatch] = []
        if built is None and config.relocate_gnd_vias:
            cur_standalone = [
                vi
                for vi, v in enumerate(working_board.vias)
                if _is_standalone_gnd_via(working_board, v)
            ]
            v_patches_here, built, reason = _try_segment_with_gnd_via_relocation(
                working_board,
                idx,
                cur_seg,
                nominal_w,
                remaining,
                arm_gap,
                partner_net,
                config,
                si_keepouts,
                cur_standalone,
                f"{patch_prefix}-s{len(summaries) + 1}",
                enforce_avoid_nodes=enforce_avoid_multi,
            )
        if built is None:
            last_reason = reason
            continue

        if v_patches_here:
            working_board, _ = apply_patches_to_geometry(working_board, v_patches_here)
            scene_work = _meander_corridor_scene(working_board)
            all_via_patches.extend(v_patches_here)

        if primary_layer is None:
            primary_layer = seg.layer
            primary_width = nominal_w

        arc_3pt_mm, kicad_primitives = _build_arc_3pt_and_kicad_primitives(
            board, seg, nominal_w, built
        )
        edit_payload: dict[str, Any] = {
            "original_mm": line_values(seg),
            "lines_mm": built.lines_mm,
            "arcs_mm": built.arcs_mm,
            "arc_3pt_mm": arc_3pt_mm,
            "style": config.style,
            "delta_length_mm": round(built.delta_length_mm, 6),
        }
        if kicad_primitives is not None:
            edit_payload["kicad_primitives"] = kicad_primitives
        edits_by_layer.setdefault(seg.layer, []).append(edit_payload)
        summaries.append(
            MeanderEditSummary(
                net=net,
                layer=seg.layer,
                style=config.style,
                nominal_width_mm=nominal_w,
                original_length_mm=_chord_length(seg),
                new_length_mm=built.new_length_mm,
                delta_length_mm=built.delta_length_mm,
                amplitude_mm=built.amplitude_mm,
                spacing_mm=built.spacing_mm,
                bumps=built.bumps,
                arc_angle_deg=built.arc_angle_deg,
                side=built.side,
                segment_index=idx,
                meander_center_mm=built.center_mm,
                arc_3pt_mm=tuple(arc_3pt_mm),
                kicad_primitives=kicad_primitives,
            )
        )
        achieved += built.delta_length_mm
        remaining = max(0.0, target_delta_mm - achieved)
        if remaining <= accept_tol:
            break

    if not edits_by_layer:
        return [], [], 0.0, primary_width, primary_layer, warnings, last_reason

    meander_patches: list[AdditivePatch] = []
    for p_idx, (layer, layer_edits) in enumerate(sorted(edits_by_layer.items()), start=1):
        nw = nominal_by_layer[layer]
        layer_delta = sum(float(e["delta_length_mm"]) for e in layer_edits)
        layer_arcs = [a for e in layer_edits for a in (e.get("arcs_mm") or ())]
        layer_params: dict[str, Any] = {
            "meander_edits": layer_edits,
            "style": config.style,
            "mode": config.mode,
            "nominal_width_mm": nw,
            "arc_segments": _effective_patch_arc_segments(config, layer_arcs),
            "delta_length_mm": round(layer_delta, 6),
        }
        if span_meta:
            if span_meta.get("span_id"):
                layer_params["span_id"] = str(span_meta["span_id"])
            if span_meta.get("role"):
                layer_params["role"] = str(span_meta["role"])
            if "lock" in span_meta:
                layer_params["lock"] = bool(span_meta["lock"])
        meander_patches.append(
            AdditivePatch(
                patch_id=f"{patch_prefix}-{p_idx}",
                kind=PatchKind.MEANDER_TRACE,
                net=net,
                layer=layer,
                params=layer_params,
                rationale=(
                    f"Deterministic {config.style} meander on {net} ({layer}), "
                    f"width locked at {nw:.4f} mm, +{layer_delta:.4f} mm."
                ),
                fallback_advice=(
                    "Corridor blocked automatic meander; widen local clearance "
                    "or specify preferred_region_mm."
                ),
            )
        )

    if remaining > accept_tol:
        warnings.append(
            f"Partial length match on {net}: achieved +{achieved:.4f} mm "
            f"of +{target_delta_mm:.4f} mm (remaining {remaining:.4f} mm; {last_reason})."
        )
    return (
        [*all_via_patches, *meander_patches],
        summaries,
        achieved,
        primary_width,
        primary_layer,
        warnings,
        None,
    )


def _plan_bus_group_path_cumulative(
    board: BoardGeometry,
    nets: tuple[str, ...],
    pair_name: str | None,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    all_esd_pairs: Sequence[_EsdPinPairInfo],
    target_esd_meta: tuple[dict[str, Any], ...],
) -> MeanderPlan:
    """Equalize a multi-net bus group (DDR DQ/DQS/CA, SPI/QSPI, JTAG/SWD, multi-lane) end-to-end."""
    working_board = board
    net_metrics: dict[
        str, tuple[float, str, float, float]
    ] = {}  # net -> (delay_ps, ly, nw, ps_per_mm)
    for net in nets:
        d_ps = _measure_unbridged_net_delay_ps(board, net, all_esd_pairs)
        by_layer: dict[str, float] = {}
        for tr in board.traces:
            if tr.net == net:
                by_layer[tr.layer] = by_layer.get(tr.layer, 0.0) + _seg_length(tr)
        if by_layer:
            ly = max(by_layer.items(), key=lambda kv: (kv[1], kv[0]))[0]
            nw = _trunk_nominal_width_mm(board, net, ly) or 0.2
        else:
            cu = board.copper_layers()
            ly = cu[0].name if cu else "TopLayer"
            nw = 0.2
        ps_per_mm, _ = _layer_delay_ps_per_mm(board, ly, nw)
        net_metrics[net] = (d_ps, ly, nw, ps_per_mm)

    delays = [net_metrics[n][0] for n in nets]
    max_delay_ps = max(delays)
    min_delay_ps = min(delays)
    before_skew_ps = max_delay_ps - min_delay_ps

    shortest_net = min(nets, key=lambda n: net_metrics[n][0])
    _, rep_ly, rep_nw, rep_ps_per_mm = net_metrics[shortest_net]
    before_delta_mm = before_skew_ps / rep_ps_per_mm if rep_ps_per_mm > _EPS else 0.0

    eff_target_skew_ps = config.target_skew_ps
    if eff_target_skew_ps is None and config.target_delta_mm is None:
        eff_target_skew_ps = _resolve_profile_max_skew_ps(board, nets)

    equal_group_meta = (
        {
            "name": f"EQ_{pair_name or nets[0]}",
            "nets": list(nets),
            "tolerance_mm": round(
                max(
                    (eff_target_skew_ps / rep_ps_per_mm)
                    if eff_target_skew_ps is not None and rep_ps_per_mm > _EPS
                    else 0.0,
                    config.acceptable_tolerance_mm,
                ),
                4,
            ),
        },
    )

    if (
        eff_target_skew_ps is not None
        and config.target_delta_mm is None
        and before_skew_ps <= eff_target_skew_ps + 1.0e-6
    ) or (config.target_delta_mm is None and before_delta_mm <= config.length_tolerance_mm):
        return MeanderPlan(
            status="already_matched",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=rep_ly,
            nominal_width_mm=rep_nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=before_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=before_delta_mm,
            target_delta_mm=0.0,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=rep_ps_per_mm,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
            match_scope=config.match_scope,
        )

    all_patches: list[AdditivePatch] = []
    all_edits: list[MeanderEditSummary] = []
    all_warnings: list[str] = []
    blocked_reasons: list[str] = []
    total_target_delta = 0.0
    total_achieved_delta = 0.0
    after_delays: dict[str, float] = {n: net_metrics[n][0] for n in nets}

    # Sort shorter nets by largest deficit first so the tightest net claims open corridor first.
    nets_by_deficit = sorted(nets, key=lambda n: -(max_delay_ps - net_metrics[n][0]))
    for net in nets_by_deficit:
        d_ps, _, _, ps_pm = net_metrics[net]
        deficit_ps = max(0.0, max_delay_ps - d_ps)
        if config.target_delta_mm is not None:
            needed_mm = float(config.target_delta_mm) + (
                deficit_ps / ps_pm if ps_pm > _EPS else 0.0
            )
        else:
            needed_mm = deficit_ps / ps_pm if ps_pm > _EPS else 0.0
        if needed_mm <= config.length_tolerance_mm:
            continue
        total_target_delta += needed_mm
        p_net, e_net, a_net, _, _, w_net, blk_net = _plan_net_delta(
            working_board,
            net,
            needed_mm,
            None,
            config,
            si_keepouts,
            f"meander-{net}",
        )
        all_warnings.extend(w_net)
        if blk_net:
            if (
                config.target_delta_mm is None
                and needed_mm <= config.acceptable_tolerance_mm + 1.0e-6
            ):
                continue
            blocked_reasons.append(f"{net}: {blk_net}")
            continue
        all_patches.extend(p_net)
        all_edits.extend(e_net)
        total_achieved_delta += a_net
        after_delays[net] = d_ps + a_net * ps_pm
        working_board, _ = apply_patches_to_geometry(working_board, p_net)

    via_first = [p for p in all_patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
    meander_rest = [p for p in all_patches if p.kind != PatchKind.MOVE_STITCHING_VIA]
    ordered_patches = tuple((*via_first, *meander_rest))

    after_skew_ps = max(after_delays.values()) - min(after_delays.values())
    after_delta_mm = after_skew_ps / rep_ps_per_mm if rep_ps_per_mm > _EPS else 0.0

    if not ordered_patches:
        status = "blocked" if blocked_reasons else "already_matched"
        return MeanderPlan(
            status=status,
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=rep_ly,
            nominal_width_mm=rep_nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=after_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=after_delta_mm,
            target_delta_mm=total_target_delta,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=rep_ps_per_mm,
            warnings=tuple(all_warnings),
            blocked_reason="; ".join(blocked_reasons) if blocked_reasons else None,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
            match_scope=config.match_scope,
        )

    if blocked_reasons:
        all_warnings.append(f"Some bus nets blocked: {'; '.join(blocked_reasons)}")

    rule_ok, rule_findings = _run_rule_self_check(
        board,
        ordered_patches,
        nets,
        require_arc_meander=(config.style == "arc"),
        meander_spacing_ratio=config.spacing_ratio,
    )
    return MeanderPlan(
        status="planned",
        mode=config.mode,
        style=config.style,
        target_nets=nets,
        pair_name=pair_name,
        layer=rep_ly,
        nominal_width_mm=rep_nw,
        before_skew_ps=before_skew_ps,
        after_skew_ps=after_skew_ps,
        before_delta_mm=before_delta_mm,
        after_delta_mm=after_delta_mm,
        target_delta_mm=total_target_delta,
        achieved_delta_mm=total_achieved_delta,
        target_skew_ps=eff_target_skew_ps,
        delay_ps_per_mm=rep_ps_per_mm,
        patches=ordered_patches,
        edits=tuple(all_edits),
        warnings=tuple(all_warnings),
        rule_check_passed=rule_ok,
        rule_check_findings=rule_findings,
        equal_groups=equal_group_meta,
        esd_pin_pairs=target_esd_meta,
        match_scope=config.match_scope,
    )


def _plan_per_span_meanders(
    board: BoardGeometry,
    nets: tuple[str, ...],
    pair_name: str | None,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    target_esd_meta: tuple[dict[str, Any], ...],
) -> MeanderPlan | None:
    """Independently equalize tunable trunk spans and sibling branch groups inside their bboxes."""
    if config.span_ledgers:
        raw_ledgers = list(config.span_ledgers)
    elif config.allowed_span_bboxes_mm:
        raw_ledgers = [
            {
                "span_id": f"span_{i + 1}",
                "role": "trunk",
                "nets": list(nets),
                "bbox_mm": list(bb),
                "tune_allowed": True,
            }
            for i, bb in enumerate(config.allowed_span_bboxes_mm)
        ]
    else:
        return None

    tunable_ledgers = [ld for ld in raw_ledgers if bool(ld.get("tune_allowed", True))]
    if not tunable_ledgers:
        return MeanderPlan(
            status="blocked",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=None,
            nominal_width_mm=None,
            before_skew_ps=0.0,
            after_skew_ps=0.0,
            before_delta_mm=0.0,
            after_delta_mm=0.0,
            target_delta_mm=0.0,
            achieved_delta_mm=0.0,
            target_skew_ps=config.target_skew_ps,
            delay_ps_per_mm=0.0,
            blocked_reason="No tune_allowed spans in span_ledgers.",
            esd_pin_pairs=target_esd_meta,
            match_scope="per_span",
        )

    # Partition into:
    # 1) Sibling branch groups (role == "branch" with non-empty group_id)
    # 2) Independent span units (trunks, fanouts, or ungrouped branches)
    sibling_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    independent_spans: list[dict[str, Any]] = []
    for ld in tunable_ledgers:
        role = str(ld.get("role") or "trunk").lower()
        gid = str(ld.get("group_id") or "").strip()
        if role == "branch" and gid:
            sibling_groups[gid].append(ld)
        else:
            independent_spans.append(ld)

    working_board = board
    all_patches: list[AdditivePatch] = []
    all_edits: list[MeanderEditSummary] = []
    all_warnings: list[str] = []
    blocked_reasons: list[str] = []
    span_results: list[dict[str, Any]] = []
    equal_groups_meta: list[dict[str, Any]] = []
    diff_pairs_meta: list[dict[str, Any]] = []
    all_touched_nets: list[str] = list(nets)

    max_before_skew_ps = 0.0
    max_after_skew_ps = 0.0
    max_before_delta_mm = 0.0
    max_after_delta_mm = 0.0
    total_target_delta_mm = 0.0
    total_achieved_delta_mm = 0.0
    rep_layer: str | None = None
    rep_width: float | None = None
    rep_ps_per_mm: float = 0.0

    def _equalize_unit(
        unit_label: str,
        entries: list[tuple[dict[str, Any], str, tuple[float, float, float, float] | None]],
        *,
        group_id: str | None = None,
    ) -> None:
        nonlocal working_board, max_before_skew_ps, max_after_skew_ps
        nonlocal max_before_delta_mm, max_after_delta_mm
        nonlocal total_target_delta_mm, total_achieved_delta_mm
        nonlocal rep_layer, rep_width, rep_ps_per_mm

        if not entries:
            return

        measured: list[
            tuple[
                dict[str, Any],
                str,
                tuple[float, float, float, float] | None,
                float,
                float,
                str,
                float,
                float,
            ]
        ] = []
        for ld, net, bb in entries:
            if net not in all_touched_nets:
                all_touched_nets.append(net)
            len_map = ld.get("length_mm_by_net")
            len_override = (
                float(len_map[net])
                if isinstance(len_map, dict) and net in len_map and len_map[net] is not None
                else None
            )
            length_mm, delay_ps, ly, nw, ps_pm = _measure_span_net_metrics(
                working_board, net, bb, length_override_mm=len_override
            )
            measured.append((ld, net, bb, length_mm, delay_ps, ly, nw, ps_pm))
            if rep_layer is None:
                rep_layer = ly
                rep_width = nw
                rep_ps_per_mm = ps_pm

        unit_nets = tuple(dict.fromkeys(m[1] for m in measured))
        eff_skew_ps = config.target_skew_ps
        if eff_skew_ps is None and config.target_delta_mm is None:
            eff_skew_ps = _resolve_profile_max_skew_ps(working_board, unit_nets)

        if len(measured) == 1:
            ld, net, bb, length_mm, delay_ps, ly, nw, ps_pm = measured[0]
            sid = str(ld.get("span_id") or unit_label)
            role = str(ld.get("role") or "trunk")
            target_d = float(ld.get("target_delta_mm") or config.target_delta_mm or 0.0)
            if target_d <= config.length_tolerance_mm:
                span_results.append(
                    {
                        "span_id": sid,
                        "role": role,
                        "status": "already_matched",
                        "nets": [net],
                        "before_delta_mm": 0.0,
                        "after_delta_mm": 0.0,
                        **({"group_id": group_id} if group_id else {}),
                    }
                )
                return
            total_target_delta_mm += target_d
            p_n, e_n, a_n, _, _, w_n, blk_n = _plan_net_delta(
                working_board,
                net,
                target_d,
                None,
                config,
                si_keepouts,
                f"meander-{sid}-{net}",
                allowed_bboxes_override=(bb,) if bb is not None else None,
                span_meta={"span_id": sid, "role": role},
            )
            all_warnings.extend(w_n)
            if blk_n:
                blocked_reasons.append(f"{sid}/{net}: {blk_n}")
                span_results.append(
                    {
                        "span_id": sid,
                        "role": role,
                        "status": "blocked",
                        "nets": [net],
                        "blocked_reason": blk_n,
                        **({"group_id": group_id} if group_id else {}),
                    }
                )
                return
            all_patches.extend(p_n)
            all_edits.extend(e_n)
            total_achieved_delta_mm += a_n
            working_board, _ = apply_patches_to_geometry(working_board, p_n)
            rem = abs(target_d - a_n)
            max_before_delta_mm = max(max_before_delta_mm, target_d)
            max_after_delta_mm = max(max_after_delta_mm, rem)
            max_before_skew_ps = max(max_before_skew_ps, target_d * ps_pm)
            max_after_skew_ps = max(max_after_skew_ps, rem * ps_pm)
            span_results.append(
                {
                    "span_id": sid,
                    "role": role,
                    "status": "planned",
                    "nets": [net],
                    "before_delta_mm": round(target_d, 4),
                    "after_delta_mm": round(rem, 4),
                    "achieved_delta_mm": round(a_n, 4),
                    **({"group_id": group_id} if group_id else {}),
                }
            )
            return

        # 2+ entries in this span or sibling branch group
        max_delay_ps = max(m[4] for m in measured)
        min_delay_ps = min(m[4] for m in measured)
        unit_before_skew_ps = max_delay_ps - min_delay_ps
        min_entry = min(measured, key=lambda m: m[4])
        unit_ps_pm = min_entry[7] or rep_ps_per_mm or 6.5
        unit_before_delta_mm = unit_before_skew_ps / unit_ps_pm if unit_ps_pm > _EPS else 0.0

        max_before_skew_ps = max(max_before_skew_ps, unit_before_skew_ps)
        max_before_delta_mm = max(max_before_delta_mm, unit_before_delta_mm)

        equal_groups_meta.append(
            {
                "name": f"EQ_{unit_label}",
                "nets": list(unit_nets),
                "tolerance_mm": round(
                    max(
                        (eff_skew_ps / unit_ps_pm)
                        if eff_skew_ps is not None and unit_ps_pm > _EPS
                        else 0.0,
                        config.acceptable_tolerance_mm,
                    ),
                    4,
                ),
            }
        )
        if len(unit_nets) == 2 and group_id is None:
            diff_pairs_meta.append(
                {"name": unit_label, "positive": unit_nets[0], "negative": unit_nets[1]}
            )

        if (
            eff_skew_ps is not None
            and config.target_delta_mm is None
            and unit_before_skew_ps <= eff_skew_ps + 1.0e-6
        ) or (
            config.target_delta_mm is None and unit_before_delta_mm <= config.length_tolerance_mm
        ):
            max_after_skew_ps = max(max_after_skew_ps, unit_before_skew_ps)
            max_after_delta_mm = max(max_after_delta_mm, unit_before_delta_mm)
            span_results.append(
                {
                    "span_id": unit_label,
                    "role": str(measured[0][0].get("role") or "trunk"),
                    "status": "already_matched",
                    "nets": list(unit_nets),
                    "before_delta_mm": round(unit_before_delta_mm, 4),
                    "after_delta_mm": round(unit_before_delta_mm, 4),
                    "achieved_delta_mm": 0.0,
                    **({"group_id": group_id} if group_id else {}),
                }
            )
            return

        after_delays: list[float] = []
        unit_achieved = 0.0
        unit_blocked: list[str] = []
        unit_planned = False

        # For per-span `coupled_meander` on a 2-net differential span, plan concentrically
        # inside this span's bounding box before ever falling back to uncoupled per-net bumps.
        if config.mode == "coupled_meander" and group_id is None and len(measured) == 2:
            ld0, pos_n, bb0, _, d_pos_ps, _, _, ps_pos = measured[0]
            ld1, neg_n, bb1, _, d_neg_ps, _, _, ps_neg = measured[1]
            sid_c = str(ld0.get("span_id") or unit_label)
            role_c = str(ld0.get("role") or "trunk")
            raw_td = (
                ld0.get("target_delta_mm")
                if ld0.get("target_delta_mm") is not None
                else config.target_delta_mm
            )
            base_delta_c = float(raw_td) if raw_td is not None else 0.0
            if base_delta_c > config.length_tolerance_mm and pos_n != neg_n:
                shorter_c, longer_c = (pos_n, neg_n) if d_pos_ps <= d_neg_ps else (neg_n, pos_n)
                span_bb = bb0 if bb0 is not None else bb1
                span_cfg = replace(
                    config,
                    allowed_span_bboxes_mm=((span_bb,) if span_bb is not None else ()),
                    span_ledgers=(),
                )
                (
                    has_cp,
                    c_patches,
                    c_edits,
                    a_short_c,
                    a_long_c,
                    _,
                    _,
                    w_c,
                    blk_c,
                ) = _plan_coupled_concentric_meander(
                    working_board,
                    pos_n,
                    neg_n,
                    shorter_c,
                    longer_c,
                    base_delta_c,
                    unit_before_delta_mm,
                    span_cfg,
                    si_keepouts,
                    patch_prefix=f"meander-{sid_c}",
                    span_meta={"span_id": sid_c, "role": role_c},
                )
                all_warnings.extend(w_c)
                if has_cp:
                    total_target_delta_mm += base_delta_c
                    if blk_c:
                        unit_blocked.append(f"{sid_c}/{pos_n},{neg_n}: {blk_c}")
                        blocked_reasons.append(f"{sid_c}/{pos_n},{neg_n}: {blk_c}")
                        max_after_skew_ps = max(max_after_skew_ps, unit_before_skew_ps)
                        max_after_delta_mm = max(max_after_delta_mm, unit_before_delta_mm)
                        span_results.append(
                            {
                                "span_id": unit_label,
                                "role": role_c,
                                "status": "blocked",
                                "nets": list(unit_nets),
                                "before_delta_mm": round(unit_before_delta_mm, 4),
                                "after_delta_mm": round(unit_before_delta_mm, 4),
                                "achieved_delta_mm": 0.0,
                                "blocked_reason": "; ".join(unit_blocked),
                            }
                        )
                        return
                    all_patches.extend(c_patches)
                    all_edits.extend(c_edits)
                    ach_pos = a_short_c if shorter_c == pos_n else a_long_c
                    ach_neg = a_long_c if shorter_c == pos_n else a_short_c
                    unit_achieved = min(a_short_c, a_long_c)
                    total_achieved_delta_mm += unit_achieved
                    after_pos_ps = d_pos_ps + ach_pos * ps_pos
                    after_neg_ps = d_neg_ps + ach_neg * ps_neg
                    unit_after_skew_ps = abs(after_pos_ps - after_neg_ps)
                    unit_after_delta_mm = (
                        unit_after_skew_ps / unit_ps_pm if unit_ps_pm > _EPS else 0.0
                    )
                    max_after_skew_ps = max(max_after_skew_ps, unit_after_skew_ps)
                    max_after_delta_mm = max(max_after_delta_mm, unit_after_delta_mm)
                    working_board, _ = apply_patches_to_geometry(working_board, c_patches)
                    span_results.append(
                        {
                            "span_id": unit_label,
                            "role": role_c,
                            "status": "planned",
                            "nets": list(unit_nets),
                            "before_delta_mm": round(unit_before_delta_mm, 4),
                            "after_delta_mm": round(unit_after_delta_mm, 4),
                            "achieved_delta_mm": round(unit_achieved, 4),
                        }
                    )
                    return
                all_warnings.append(
                    f"Span {sid_c} ({pos_n}/{neg_n}): no parallel coupled segment pairs detected; "
                    "falling back to independent single-trace meandering "
                    "(differential coupling gap may diverge)."
                )

        # Plan largest-deficit entries first
        order = sorted(range(len(measured)), key=lambda i: -(max_delay_ps - measured[i][4]))
        after_by_idx: dict[int, float] = {i: measured[i][4] for i in range(len(measured))}
        for idx_m in order:
            ld, net, bb, _, delay_ps, _, _, ps_pm = measured[idx_m]
            sid = str(ld.get("span_id") or unit_label)
            role = str(ld.get("role") or "trunk")
            deficit_ps = max(0.0, max_delay_ps - delay_ps)
            needed_mm = deficit_ps / ps_pm if ps_pm > _EPS else 0.0
            if config.target_delta_mm is not None and config.mode == "coupled_meander":
                needed_mm += float(config.target_delta_mm)
            if needed_mm <= config.length_tolerance_mm:
                continue

            total_target_delta_mm += needed_mm
            ld_nets = [str(n) for n in (ld.get("nets") or ())]
            partner = next((n for n in ld_nets if n != net), None) if len(ld_nets) == 2 else None
            p_n, e_n, a_n, _, _, w_n, blk_n = _plan_net_delta(
                working_board,
                net,
                needed_mm,
                partner,
                config,
                si_keepouts,
                f"meander-{sid}-{net}",
                allowed_bboxes_override=(bb,) if bb is not None else None,
                span_meta={"span_id": sid, "role": role},
            )
            all_warnings.extend(w_n)
            if blk_n:
                if (
                    config.target_delta_mm is None
                    and needed_mm <= config.acceptable_tolerance_mm + 1.0e-6
                ):
                    continue
                unit_blocked.append(f"{sid}/{net}: {blk_n}")
                blocked_reasons.append(f"{sid}/{net}: {blk_n}")
                continue
            unit_planned = True
            all_patches.extend(p_n)
            all_edits.extend(e_n)
            unit_achieved += a_n
            total_achieved_delta_mm += a_n
            after_by_idx[idx_m] = delay_ps + a_n * ps_pm
            working_board, _ = apply_patches_to_geometry(working_board, p_n)

        after_delays = list(after_by_idx.values())
        unit_after_skew_ps = max(after_delays) - min(after_delays)
        unit_after_delta_mm = unit_after_skew_ps / unit_ps_pm if unit_ps_pm > _EPS else 0.0
        max_after_skew_ps = max(max_after_skew_ps, unit_after_skew_ps)
        max_after_delta_mm = max(max_after_delta_mm, unit_after_delta_mm)

        unit_status = (
            "planned" if unit_planned else ("blocked" if unit_blocked else "already_matched")
        )
        span_results.append(
            {
                "span_id": unit_label,
                "role": str(measured[0][0].get("role") or "trunk"),
                "status": unit_status,
                "nets": list(unit_nets),
                "before_delta_mm": round(unit_before_delta_mm, 4),
                "after_delta_mm": round(unit_after_delta_mm, 4),
                "achieved_delta_mm": round(unit_achieved, 4),
                **({"group_id": group_id} if group_id else {}),
                **({"blocked_reason": "; ".join(unit_blocked)} if unit_blocked else {}),
            }
        )

    # 1. Equalize each independent span (trunks, etc.)
    for ld in independent_spans:
        sid = str(ld.get("span_id") or "trunk")
        bb_raw = ld.get("bbox_mm")
        bb = (
            _normalize_bbox(bb_raw)
            if isinstance(bb_raw, (list, tuple)) and len(bb_raw) == 4
            else None
        )
        ld_nets = tuple(str(n).strip() for n in (ld.get("nets") or nets) if str(n).strip())
        _equalize_unit(sid, [(ld, n, bb) for n in ld_nets])

    # 2. Equalize each sibling branch group sharing a group_id
    for gid, group_ledgers in sibling_groups.items():
        group_entries: list[
            tuple[dict[str, Any], str, tuple[float, float, float, float] | None]
        ] = []
        for ld in group_ledgers:
            bb_raw = ld.get("bbox_mm")
            bb = (
                _normalize_bbox(bb_raw)
                if isinstance(bb_raw, (list, tuple)) and len(bb_raw) == 4
                else None
            )
            ld_nets = tuple(str(n).strip() for n in (ld.get("nets") or ()) if str(n).strip())
            for n in ld_nets:
                group_entries.append((ld, n, bb))
        _equalize_unit(gid, group_entries, group_id=gid)

    via_first = [p for p in all_patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
    meander_rest = [p for p in all_patches if p.kind != PatchKind.MOVE_STITCHING_VIA]
    ordered_patches = tuple((*via_first, *meander_rest))
    touched_tuple = tuple(dict.fromkeys(all_touched_nets))

    if not ordered_patches:
        status = "blocked" if blocked_reasons else "already_matched"
        return MeanderPlan(
            status=status,
            mode=config.mode,
            style=config.style,
            target_nets=touched_tuple,
            pair_name=pair_name,
            layer=rep_layer,
            nominal_width_mm=rep_width,
            before_skew_ps=max_before_skew_ps,
            after_skew_ps=max_after_skew_ps,
            before_delta_mm=max_before_delta_mm,
            after_delta_mm=max_after_delta_mm,
            target_delta_mm=total_target_delta_mm,
            achieved_delta_mm=0.0,
            target_skew_ps=config.target_skew_ps,
            delay_ps_per_mm=rep_ps_per_mm,
            warnings=tuple(all_warnings),
            blocked_reason="; ".join(blocked_reasons) if blocked_reasons else None,
            diff_pairs=tuple(diff_pairs_meta),
            equal_groups=tuple(equal_groups_meta),
            esd_pin_pairs=target_esd_meta,
            match_scope="per_span",
            span_results=tuple(span_results),
        )

    if blocked_reasons:
        all_warnings.append(f"Some spans blocked: {'; '.join(blocked_reasons)}")

    rule_ok, rule_findings = _run_rule_self_check(
        board,
        ordered_patches,
        touched_tuple,
        require_arc_meander=(config.style == "arc"),
        meander_spacing_ratio=config.spacing_ratio,
    )
    return MeanderPlan(
        status="planned",
        mode=config.mode,
        style=config.style,
        target_nets=touched_tuple,
        pair_name=pair_name,
        layer=rep_layer,
        nominal_width_mm=rep_width,
        before_skew_ps=max_before_skew_ps,
        after_skew_ps=max_after_skew_ps,
        before_delta_mm=max_before_delta_mm,
        after_delta_mm=max_after_delta_mm,
        target_delta_mm=total_target_delta_mm,
        achieved_delta_mm=total_achieved_delta_mm,
        target_skew_ps=config.target_skew_ps,
        delay_ps_per_mm=rep_ps_per_mm,
        patches=ordered_patches,
        edits=tuple(all_edits),
        warnings=tuple(all_warnings),
        rule_check_passed=rule_ok,
        rule_check_findings=rule_findings,
        diff_pairs=tuple(diff_pairs_meta),
        equal_groups=tuple(equal_groups_meta),
        esd_pin_pairs=target_esd_meta,
        match_scope="per_span",
        span_results=tuple(span_results),
    )


def _effective_patch_arc_segments(
    config: MeanderConfig,
    arcs_mm: Sequence[Sequence[float]],
) -> int:
    """Ensure 180-deg semicircle U-turns use at least 16 chords (~11.25 deg/chord)."""
    if any(abs(float(a[4])) > 90.0 + 1.0e-6 for a in arcs_mm):
        if config.arc_segments <= 12:
            return max(config.arc_segments * 2, 16)
        return config.arc_segments
    return config.arc_segments


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------
def plan_meander(board: BoardGeometry, config: MeanderConfig) -> MeanderPlan:
    """Plan deterministic arc or 45-degree serpentine/bump length-matching patches."""
    _validate_config(config)
    nets, pair_name, resolve_err = _resolve_target_nets(board, config)
    if resolve_err or not nets:
        return MeanderPlan(
            status="blocked",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=None,
            nominal_width_mm=None,
            before_skew_ps=0.0,
            after_skew_ps=0.0,
            before_delta_mm=0.0,
            after_delta_mm=0.0,
            target_delta_mm=0.0,
            achieved_delta_mm=0.0,
            target_skew_ps=config.target_skew_ps,
            delay_ps_per_mm=0.0,
            blocked_reason=resolve_err or "no_target_nets",
            match_scope=config.match_scope,
        )

    all_esd_pairs = _detect_esd_pin_pairs(board)
    net_set = set(nets)
    target_esd_meta = tuple(ep.to_dict() for ep in all_esd_pairs if ep.net in net_set)

    keepout_exclude: set[str] = set(nets)
    for _, pnet, nnet in _detect_board_pairs(board):
        if pnet in keepout_exclude or nnet in keepout_exclude:
            keepout_exclude.update((pnet, nnet))
    si_keepouts = _collect_si_keepout_zones(board, exclude_nets=sorted(keepout_exclude))

    # Per-span interval equalization (trunk spans + sibling branch groups)
    if config.match_scope == "per_span":
        per_span_plan = _plan_per_span_meanders(
            board, nets, pair_name, config, si_keepouts, target_esd_meta
        )
        if per_span_plan is not None:
            return per_span_plan

    # Multi-net bus group path-cumulative equalization (DDR DQ/DQS/CA, SPI/QSPI, JTAG/SWD, etc.)
    if config.mode == "bus_group" or (len(nets) > 2 and config.mode != "single_net"):
        return _plan_bus_group_path_cumulative(
            board, nets, pair_name, config, si_keepouts, all_esd_pairs, target_esd_meta
        )

    def _primary_layer_and_speed(net: str) -> tuple[str, float, float]:
        by_layer: dict[str, float] = {}
        for tr in board.traces:
            if tr.net == net:
                by_layer[tr.layer] = by_layer.get(tr.layer, 0.0) + _seg_length(tr)
        if not by_layer:
            cu = board.copper_layers()
            ly = cu[0].name if cu else "TopLayer"
            nw = 0.2
        else:
            ly = max(by_layer.items(), key=lambda kv: (kv[1], kv[0]))[0]
            nw = _trunk_nominal_width_mm(board, net, ly) or 0.2
        ps_per_mm, _ = _layer_delay_ps_per_mm(board, ly, nw)
        return ly, nw, ps_per_mm

    if config.mode == "single_net":
        net = nets[0]
        ly, nw, ps_per_mm = _primary_layer_and_speed(net)
        if config.target_delta_mm is not None:
            target_delta = float(config.target_delta_mm)
        elif config.target_skew_ps is not None:
            target_delta = float(config.target_skew_ps) / ps_per_mm
        else:
            return MeanderPlan(
                status="blocked",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=None,
                layer=ly,
                nominal_width_mm=nw,
                before_skew_ps=0.0,
                after_skew_ps=0.0,
                before_delta_mm=0.0,
                after_delta_mm=0.0,
                target_delta_mm=0.0,
                achieved_delta_mm=0.0,
                target_skew_ps=None,
                delay_ps_per_mm=ps_per_mm,
                blocked_reason="single_net mode requires target_delta_mm or target_skew_ps.",
                esd_pin_pairs=target_esd_meta,
            )
        if target_delta <= config.length_tolerance_mm:
            return MeanderPlan(
                status="already_matched",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=None,
                layer=ly,
                nominal_width_mm=nw,
                before_skew_ps=0.0,
                after_skew_ps=0.0,
                before_delta_mm=target_delta,
                after_delta_mm=target_delta,
                target_delta_mm=target_delta,
                achieved_delta_mm=0.0,
                target_skew_ps=config.target_skew_ps,
                delay_ps_per_mm=ps_per_mm,
                esd_pin_pairs=target_esd_meta,
            )

        patches, edits, achieved, used_w, used_ly, warns, blocked = _plan_net_delta(
            board, net, target_delta, None, config, si_keepouts, f"meander-{net}"
        )
        if blocked:
            return MeanderPlan(
                status="blocked",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=None,
                layer=used_ly or ly,
                nominal_width_mm=used_w or nw,
                before_skew_ps=target_delta * ps_per_mm,
                after_skew_ps=target_delta * ps_per_mm,
                before_delta_mm=target_delta,
                after_delta_mm=target_delta,
                target_delta_mm=target_delta,
                achieved_delta_mm=0.0,
                target_skew_ps=config.target_skew_ps,
                delay_ps_per_mm=ps_per_mm,
                warnings=tuple(warns),
                blocked_reason=blocked,
                esd_pin_pairs=target_esd_meta,
            )

        rule_ok, rule_findings = _run_rule_self_check(
            board,
            patches,
            nets,
            require_arc_meander=(config.style == "arc"),
            meander_spacing_ratio=config.spacing_ratio,
        )
        rem_delta = abs(target_delta - achieved)
        return MeanderPlan(
            status="planned",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=None,
            layer=used_ly or ly,
            nominal_width_mm=used_w or nw,
            before_skew_ps=target_delta * ps_per_mm,
            after_skew_ps=rem_delta * ps_per_mm,
            before_delta_mm=target_delta,
            after_delta_mm=rem_delta,
            target_delta_mm=target_delta,
            achieved_delta_mm=achieved,
            target_skew_ps=config.target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            patches=tuple(patches),
            edits=tuple(edits),
            warnings=tuple(warns),
            rule_check_passed=rule_ok,
            rule_check_findings=rule_findings,
            esd_pin_pairs=target_esd_meta,
        )

    # Differential modes: intra_pair_bump or coupled_meander
    pos_net, neg_net = nets[0], nets[1]
    d_pos_ps, d_neg_ps, signed_skew_ps = _measure_pair_delay_ps(
        board, pos_net, neg_net, all_esd_pairs
    )
    before_skew_ps = abs(signed_skew_ps)
    shorter_net, longer_net = (pos_net, neg_net) if d_pos_ps <= d_neg_ps else (neg_net, pos_net)
    ly, nw, ps_per_mm = _primary_layer_and_speed(shorter_net)
    before_delta_mm = (
        before_skew_ps / ps_per_mm
        if ps_per_mm > _EPS
        else abs(_net_length_mm(board, longer_net) - _net_length_mm(board, shorter_net))
    )

    eff_target_skew_ps = config.target_skew_ps
    if eff_target_skew_ps is None and config.target_delta_mm is None:
        eff_target_skew_ps = _resolve_profile_max_skew_ps(board, nets)

    diff_pair_meta = (
        {"name": pair_name or f"{pos_net}/{neg_net}", "positive": pos_net, "negative": neg_net},
    )
    equal_group_meta = (
        {
            "name": f"EQ_{pair_name or pos_net}",
            "nets": [pos_net, neg_net],
            "tolerance_mm": round(
                max(
                    (eff_target_skew_ps / ps_per_mm)
                    if eff_target_skew_ps is not None and ps_per_mm > _EPS
                    else 0.0,
                    config.acceptable_tolerance_mm,
                ),
                4,
            ),
        },
    )

    if config.mode == "intra_pair_bump":
        if config.target_delta_mm is not None:
            needed_delta = float(config.target_delta_mm)
        else:
            if eff_target_skew_ps is not None and before_skew_ps <= eff_target_skew_ps + 1.0e-6:
                return MeanderPlan(
                    status="already_matched",
                    mode=config.mode,
                    style=config.style,
                    target_nets=nets,
                    pair_name=pair_name,
                    layer=ly,
                    nominal_width_mm=nw,
                    before_skew_ps=before_skew_ps,
                    after_skew_ps=before_skew_ps,
                    before_delta_mm=before_delta_mm,
                    after_delta_mm=before_delta_mm,
                    target_delta_mm=0.0,
                    achieved_delta_mm=0.0,
                    target_skew_ps=eff_target_skew_ps,
                    delay_ps_per_mm=ps_per_mm,
                    diff_pairs=diff_pair_meta,
                    equal_groups=equal_group_meta,
                    esd_pin_pairs=target_esd_meta,
                )
            needed_delta = before_delta_mm

        if needed_delta <= config.length_tolerance_mm:
            return MeanderPlan(
                status="already_matched",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=pair_name,
                layer=ly,
                nominal_width_mm=nw,
                before_skew_ps=before_skew_ps,
                after_skew_ps=before_skew_ps,
                before_delta_mm=before_delta_mm,
                after_delta_mm=before_delta_mm,
                target_delta_mm=needed_delta,
                achieved_delta_mm=0.0,
                target_skew_ps=eff_target_skew_ps,
                delay_ps_per_mm=ps_per_mm,
                diff_pairs=diff_pair_meta,
                equal_groups=equal_group_meta,
                esd_pin_pairs=target_esd_meta,
            )

        patches, edits, achieved, used_w, used_ly, warns, blocked = _plan_net_delta(
            board,
            shorter_net,
            needed_delta,
            longer_net,
            config,
            si_keepouts,
            f"meander-{shorter_net}",
        )
        if blocked:
            # Accept tiny residual within `acceptable_tolerance_mm` instead of choppy bumps.
            if (
                config.target_delta_mm is None
                and needed_delta <= config.acceptable_tolerance_mm + 1.0e-6
            ):
                return MeanderPlan(
                    status="already_matched",
                    mode=config.mode,
                    style=config.style,
                    target_nets=nets,
                    pair_name=pair_name,
                    layer=used_ly or ly,
                    nominal_width_mm=used_w or nw,
                    before_skew_ps=before_skew_ps,
                    after_skew_ps=before_skew_ps,
                    before_delta_mm=before_delta_mm,
                    after_delta_mm=before_delta_mm,
                    target_delta_mm=needed_delta,
                    achieved_delta_mm=0.0,
                    target_skew_ps=eff_target_skew_ps,
                    delay_ps_per_mm=ps_per_mm,
                    warnings=tuple(warns),
                    diff_pairs=diff_pair_meta,
                    equal_groups=equal_group_meta,
                    esd_pin_pairs=target_esd_meta,
                )
            return MeanderPlan(
                status="blocked",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=pair_name,
                layer=used_ly or ly,
                nominal_width_mm=used_w or nw,
                before_skew_ps=before_skew_ps,
                after_skew_ps=before_skew_ps,
                before_delta_mm=before_delta_mm,
                after_delta_mm=before_delta_mm,
                target_delta_mm=needed_delta,
                achieved_delta_mm=0.0,
                target_skew_ps=eff_target_skew_ps,
                delay_ps_per_mm=ps_per_mm,
                warnings=tuple(warns),
                blocked_reason=blocked,
                diff_pairs=diff_pair_meta,
                equal_groups=equal_group_meta,
                esd_pin_pairs=target_esd_meta,
            )

        after_delta_mm = abs(before_delta_mm - achieved)
        after_skew_ps = after_delta_mm * ps_per_mm
        rule_ok, rule_findings = _run_rule_self_check(
            board,
            patches,
            nets,
            require_arc_meander=(config.style == "arc"),
            meander_spacing_ratio=config.spacing_ratio,
        )
        return MeanderPlan(
            status="planned",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=used_ly or ly,
            nominal_width_mm=used_w or nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=after_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=after_delta_mm,
            target_delta_mm=needed_delta,
            achieved_delta_mm=achieved,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            patches=tuple(patches),
            edits=tuple(edits),
            warnings=tuple(warns),
            rule_check_passed=rule_ok,
            rule_check_findings=rule_findings,
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    # mode == "coupled_meander": lengthen BOTH legs of the pair cleanly.
    if config.target_delta_mm is not None:
        base_delta = float(config.target_delta_mm)
    elif config.target_skew_ps is not None:
        base_delta = float(config.target_skew_ps) / ps_per_mm
    else:
        return MeanderPlan(
            status="blocked",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=ly,
            nominal_width_mm=nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=before_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=before_delta_mm,
            target_delta_mm=0.0,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            blocked_reason="coupled_meander mode requires target_delta_mm or target_skew_ps.",
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    if base_delta <= config.length_tolerance_mm:
        return MeanderPlan(
            status="already_matched",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=ly,
            nominal_width_mm=nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=before_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=before_delta_mm,
            target_delta_mm=base_delta,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    (
        has_coupled_pairs,
        c_patches,
        c_edits,
        a_short_c,
        a_long_c,
        w_c,
        ly_c,
        warns_c,
        blk_c,
    ) = _plan_coupled_concentric_meander(
        board,
        pos_net,
        neg_net,
        shorter_net,
        longer_net,
        base_delta,
        before_delta_mm,
        config,
        si_keepouts,
    )
    if has_coupled_pairs:
        if blk_c:
            return MeanderPlan(
                status="blocked",
                mode=config.mode,
                style=config.style,
                target_nets=nets,
                pair_name=pair_name,
                layer=ly_c or ly,
                nominal_width_mm=w_c or nw,
                before_skew_ps=before_skew_ps,
                after_skew_ps=before_skew_ps,
                before_delta_mm=before_delta_mm,
                after_delta_mm=before_delta_mm,
                target_delta_mm=base_delta,
                achieved_delta_mm=0.0,
                target_skew_ps=eff_target_skew_ps,
                delay_ps_per_mm=ps_per_mm,
                warnings=tuple(warns_c),
                blocked_reason=blk_c,
                diff_pairs=diff_pair_meta,
                equal_groups=equal_group_meta,
                esd_pin_pairs=target_esd_meta,
            )

        via_first_c = [p for p in c_patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
        meander_rest_c = [p for p in c_patches if p.kind != PatchKind.MOVE_STITCHING_VIA]
        all_patches_c = tuple((*via_first_c, *meander_rest_c))
        after_delta_c = abs((before_delta_mm + a_long_c) - a_short_c)
        after_skew_c = after_delta_c * ps_per_mm
        rule_ok_c, rule_findings_c = _run_rule_self_check(
            board,
            all_patches_c,
            nets,
            require_arc_meander=(config.style == "arc"),
            meander_spacing_ratio=config.spacing_ratio,
        )
        return MeanderPlan(
            status="planned",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=ly_c or ly,
            nominal_width_mm=w_c or nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=after_skew_c,
            before_delta_mm=before_delta_mm,
            after_delta_mm=after_delta_c,
            target_delta_mm=base_delta,
            achieved_delta_mm=min(a_short_c, a_long_c),
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            patches=all_patches_c,
            edits=tuple(c_edits),
            warnings=tuple(warns_c),
            rule_check_passed=rule_ok_c,
            rule_check_findings=rule_findings_c,
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    # Fallback ONLY when the two pair traces have no parallel coupled segment pair at all.
    uncoupled_fallback_warn = (
        f"No parallel coupled segment pairs detected on {pos_net}/{neg_net}; "
        "falling back to independent single-trace meandering "
        "(differential coupling gap may diverge)."
    )
    delta_shorter = base_delta + before_delta_mm
    delta_longer = base_delta

    p1, e1, a1, w1, ly1, warns1, blk1 = _plan_net_delta(
        board,
        shorter_net,
        delta_shorter,
        longer_net,
        config,
        si_keepouts,
        f"meander-{shorter_net}",
    )
    if blk1:
        return MeanderPlan(
            status="blocked",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=ly1 or ly,
            nominal_width_mm=w1 or nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=before_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=before_delta_mm,
            target_delta_mm=base_delta,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            warnings=tuple((uncoupled_fallback_warn, *warns1)),
            blocked_reason=f"{shorter_net}: {blk1}",
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    board_after_1, _ = apply_patches_to_geometry(board, p1)
    p2, e2, a2, w2, ly2, warns2, blk2 = _plan_net_delta(
        board_after_1,
        longer_net,
        delta_longer,
        shorter_net,
        config,
        si_keepouts,
        f"meander-{longer_net}",
    )
    if blk2:
        return MeanderPlan(
            status="blocked",
            mode=config.mode,
            style=config.style,
            target_nets=nets,
            pair_name=pair_name,
            layer=ly2 or ly1 or ly,
            nominal_width_mm=w2 or w1 or nw,
            before_skew_ps=before_skew_ps,
            after_skew_ps=before_skew_ps,
            before_delta_mm=before_delta_mm,
            after_delta_mm=before_delta_mm,
            target_delta_mm=base_delta,
            achieved_delta_mm=0.0,
            target_skew_ps=eff_target_skew_ps,
            delay_ps_per_mm=ps_per_mm,
            warnings=tuple((uncoupled_fallback_warn, *warns1, *warns2)),
            blocked_reason=f"{longer_net}: {blk2}",
            diff_pairs=diff_pair_meta,
            equal_groups=equal_group_meta,
            esd_pin_pairs=target_esd_meta,
        )

    via_first = [p for p in (*p1, *p2) if p.kind == PatchKind.MOVE_STITCHING_VIA]
    meander_rest = [p for p in (*p1, *p2) if p.kind != PatchKind.MOVE_STITCHING_VIA]
    all_patches = tuple((*via_first, *meander_rest))
    all_edits = tuple((*e1, *e2))
    all_warns = tuple((uncoupled_fallback_warn, *warns1, *warns2))
    after_delta_mm = abs((before_delta_mm + a2) - a1)
    after_skew_ps = after_delta_mm * ps_per_mm
    rule_ok, rule_findings = _run_rule_self_check(
        board,
        all_patches,
        nets,
        require_arc_meander=(config.style == "arc"),
        meander_spacing_ratio=config.spacing_ratio,
    )
    return MeanderPlan(
        status="planned",
        mode=config.mode,
        style=config.style,
        target_nets=nets,
        pair_name=pair_name,
        layer=ly1 or ly,
        nominal_width_mm=w1 or nw,
        before_skew_ps=before_skew_ps,
        after_skew_ps=after_skew_ps,
        before_delta_mm=before_delta_mm,
        after_delta_mm=after_delta_mm,
        target_delta_mm=base_delta,
        achieved_delta_mm=min(a1, a2),
        target_skew_ps=eff_target_skew_ps,
        delay_ps_per_mm=ps_per_mm,
        patches=all_patches,
        edits=all_edits,
        warnings=all_warns,
        rule_check_passed=rule_ok,
        rule_check_findings=rule_findings,
        diff_pairs=diff_pair_meta,
        equal_groups=equal_group_meta,
        esd_pin_pairs=target_esd_meta,
    )


def plan_multi_pair_meanders(
    board: BoardGeometry,
    configs: Sequence[MeanderConfig],
    *,
    stagger_distance_mm: float = 4.0,
) -> list[MeanderPlan]:
    """Plan length-matching meanders across multiple differential pairs at staggered nodes.

    Each pair avoids previous pairs' meander centers by `stagger_distance_mm` and plans
    against the virtually updated board so meanders never bunch up or collide across pairs.
    """
    if not math.isfinite(stagger_distance_mm) or stagger_distance_mm < 0.0:
        raise ValueError(f"stagger_distance_mm must be >= 0, got {stagger_distance_mm!r}.")

    working_board = board
    occupied_nodes: list[tuple[float, float, float]] = []
    plans: list[MeanderPlan] = []

    for cfg in configs:
        eff_cfg = (
            replace(cfg, avoid_nodes_mm=(*cfg.avoid_nodes_mm, *occupied_nodes))
            if occupied_nodes
            else cfg
        )
        plan = plan_meander(working_board, eff_cfg)
        plans.append(plan)
        if plan.status == "planned" and plan.patches:
            working_board, _ = apply_patches_to_geometry(working_board, plan.patches)
            if stagger_distance_mm > 0.0:
                seen_centers: set[tuple[float, float]] = set()
                for edit in plan.edits:
                    cx, cy = edit.meander_center_mm
                    key = (round(cx, 4), round(cy, 4))
                    if key not in seen_centers:
                        seen_centers.add(key)
                        occupied_nodes.append((cx, cy, float(stagger_distance_mm)))
    return plans


# ---------------------------------------------------------------------------
# Crystal Keepout, Flow-Through ESD Bypass Split, and Pad Teardrop Pour Helpers
# ---------------------------------------------------------------------------
def _is_xtal_comp_or_ref(refdes: str, comp: Component | None) -> bool:
    if comp is not None and comp.dnp:
        return False
    if _XTAL_REF_RE.match(refdes.strip()):
        return True
    if comp is None:
        return False
    desc = " ".join(
        filter(None, (comp.footprint, comp.footprint_name, comp.value, comp.part_class))
    )
    return bool(desc and _XTAL_DESC_RE.search(desc))


def _find_esd_bridging_trace_indices(
    board: BoardGeometry,
    ep: _EsdPinPairInfo,
) -> list[int]:
    """Find PCB `board.traces` indices illegally bridging `ep.pad_a_mm` and `ep.pad_b_mm`."""
    net_segs = [
        (idx, tr)
        for idx, tr in enumerate(board.traces)
        if tr.net == ep.net and _seg_length(tr) > 1.0e-6
    ]
    if not net_segs:
        return []

    comp_pads = [
        p for p in board.pads if p.refdes == ep.refdes and p.net == ep.net and not p.is_placeholder
    ]
    rad_a = max(
        (
            0.5 * max(p.width_mm, p.height_mm, 0.25)
            for p in comp_pads
            if math.dist((p.x_mm, p.y_mm), ep.pad_a_mm) <= 0.1
        ),
        default=0.3,
    )
    rad_b = max(
        (
            0.5 * max(p.width_mm, p.height_mm, 0.25)
            for p in comp_pads
            if math.dist((p.x_mm, p.y_mm), ep.pad_b_mm) <= 0.1
        ),
        default=0.3,
    )
    pin_dist = math.dist(ep.pad_a_mm, ep.pad_b_mm)
    max_bridge_len = max(6.0, 4.0 * pin_dist)

    def _qpt(pt: Point2D) -> tuple[float, float]:
        return (round(pt[0], 3), round(pt[1], 3))

    pad_a_node = ("__PAD_A__", 0.0, 0.0)
    pad_b_node = ("__PAD_B__", 0.0, 0.0)

    bridging: list[int] = []
    banned: set[int] = set()

    while True:
        adj: dict[
            tuple[str, float, float], list[tuple[tuple[str, float, float], float, int | None]]
        ] = defaultdict(list)

        def _add_edge(
            u: tuple[str, float, float],
            v: tuple[str, float, float],
            w: float,
            t_idx: int | None,
            _adj: dict[
                tuple[str, float, float],
                list[tuple[tuple[str, float, float], float, int | None]],
            ] = adj,
        ) -> None:
            _adj[u].append((v, w, t_idx))
            _adj[v].append((u, w, t_idx))

        active_nodes: list[tuple[str, float, float]] = []
        for idx, tr in net_segs:
            if idx in banned:
                continue
            n0 = (tr.layer, *_qpt(tr.start_mm))
            n1 = (tr.layer, *_qpt(tr.end_mm))
            seg_l = _seg_length(tr)
            _add_edge(n0, n1, seg_l, idx)
            active_nodes.extend((n0, n1))

            # Direct single-segment bridge touching both pads (even if endpoints overshoot).
            ls = LineString((tr.start_mm, tr.end_mm))
            if (
                ls.distance(Point(ep.pad_a_mm)) <= rad_a + 0.12
                and ls.distance(Point(ep.pad_b_mm)) <= rad_b + 0.12
                and seg_l <= max_bridge_len
            ):
                _add_edge(pad_a_node, pad_b_node, seg_l, idx)

        if not active_nodes and not adj[pad_a_node]:
            break

        # Merge coincident endpoints (within 0.06 mm on same layer) and via layer transitions.
        unique_nodes = sorted(set(active_nodes))
        for i, na in enumerate(unique_nodes):
            pa = (na[1], na[2])
            if math.dist(pa, ep.pad_a_mm) <= rad_a + 0.12:
                _add_edge(pad_a_node, na, 0.0, None)
            if math.dist(pa, ep.pad_b_mm) <= rad_b + 0.12:
                _add_edge(pad_b_node, na, 0.0, None)
            for j in range(i + 1, len(unique_nodes)):
                nb = unique_nodes[j]
                pb = (nb[1], nb[2])
                if na[0] == nb[0] and math.dist(pa, pb) <= 0.06:
                    _add_edge(na, nb, 0.0, None)

        for v in board.vias:
            if v.net != ep.net:
                continue
            vp = (v.x_mm, v.y_mm)
            v_tol = max(0.5 * v.pad_mm, 0.12)
            touched = [nd for nd in unique_nodes if math.dist((nd[1], nd[2]), vp) <= v_tol]
            for a_nd, b_nd in zip(touched, touched[1:], strict=False):
                _add_edge(a_nd, b_nd, 0.05, None)

        # Dijkstra shortest path from pad_a_node to pad_b_node.
        dist_map: dict[tuple[str, float, float], float] = {pad_a_node: 0.0}
        prev_map: dict[tuple[str, float, float], tuple[tuple[str, float, float], int | None]] = {}
        pq: list[tuple[float, tuple[str, float, float]]] = [(0.0, pad_a_node)]
        found_cost: float | None = None

        while pq:
            cost, cur = heapq.heappop(pq)
            if cost > dist_map.get(cur, math.inf) + 1.0e-12:
                continue
            if cur == pad_b_node:
                found_cost = cost
                break
            for nxt, w, t_idx in adj.get(cur, ()):
                ncost = cost + w
                if ncost + 1.0e-12 < dist_map.get(nxt, math.inf):
                    dist_map[nxt] = ncost
                    prev_map[nxt] = (cur, t_idx)
                    heapq.heappush(pq, (ncost, nxt))

        if found_cost is None or found_cost > max_bridge_len:
            break

        path_indices: list[int] = []
        cursor = pad_b_node
        while cursor != pad_a_node:
            parent_node, edge_idx = prev_map[cursor]
            if edge_idx is not None and edge_idx not in banned:
                path_indices.append(edge_idx)
            cursor = parent_node
        if not path_indices:
            break
        for pi in path_indices:
            banned.add(pi)
            bridging.append(pi)

    return sorted(set(bridging))


def plan_esd_and_crystal_fixes(board: BoardGeometry) -> list[AdditivePatch]:
    """Generate `ADD_KEEPOUT_REGION` (crystal) and `SPLIT_ESD_BYPASS` (ESD) patches."""
    patches: list[AdditivePatch] = []

    # Optional hints from `diff_geometry_rules.evaluate_diff_geometry_rules` if present.
    rule_xtal_bboxes: dict[str, tuple[float, float, float, float]] = {}
    rule_xtal_vias: dict[str, list[Point2D]] = defaultdict(list)
    rule_xtal_layers: dict[str, list[str]] = defaultdict(list)
    mod = _load_diff_geometry_rules()
    if mod is not None and hasattr(mod, "evaluate_diff_geometry_rules"):
        try:
            rep = mod.evaluate_diff_geometry_rules(board)
            for f in getattr(rep, "findings", None) or ():
                rid = getattr(f, "rule_id", "")
                ref = getattr(f, "refdes", None)
                details = getattr(f, "details", None) or {}
                if rid == "SI_XTAL_BODY_KEEPOUT" and ref:
                    bb = details.get("bbox_mm")
                    if isinstance(bb, (list, tuple)) and len(bb) == 4:
                        rule_xtal_bboxes[ref] = (
                            float(bb[0]),
                            float(bb[1]),
                            float(bb[2]),
                            float(bb[3]),
                        )
                    for iv in details.get("internal_vias_mm") or ():
                        if isinstance(iv, (list, tuple)) and len(iv) == 2:
                            rule_xtal_vias[ref].append((float(iv[0]), float(iv[1])))
                    for ly in details.get("layers") or ():
                        if isinstance(ly, str) and ly:
                            rule_xtal_layers[ref].append(ly)
                    f_ly = getattr(f, "layer", None)
                    if isinstance(f_ly, str) and f_ly:
                        rule_xtal_layers[ref].append(f_ly)
        except Exception:
            pass

    # 1. Crystal dual-layer keepout + internal via removal + copper pour subtraction.
    comp_by_ref = {c.refdes: c for c in board.components}
    pads_by_ref: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.refdes and not p.is_placeholder:
            pads_by_ref[p.refdes].append(p)

    cu_names = [ly.name for ly in board.copper_layers()]
    if not cu_names:
        cu_names = ["TopLayer", "BottomLayer"]

    xtal_refs = sorted(
        {
            ref
            for ref in (set(comp_by_ref) | set(pads_by_ref))
            if _is_xtal_comp_or_ref(ref, comp_by_ref.get(ref))
        }
    )
    for refdes in xtal_refs:
        comp = comp_by_ref.get(refdes)
        c_pads = pads_by_ref.get(refdes, [])
        pts: list[Point2D] = []
        if comp is not None:
            pts.append((comp.x_mm, comp.y_mm))
            for g in comp.footprint_graphics:
                for path in g.paths_mm:
                    pts.extend(path)
        for p in c_pads:
            hw = 0.5 * max(float(p.width_mm), 0.2)
            hh = 0.5 * max(float(p.height_mm), 0.2)
            pts.extend(
                (
                    (p.x_mm - hw, p.y_mm - hh),
                    (p.x_mm + hw, p.y_mm - hh),
                    (p.x_mm + hw, p.y_mm + hh),
                    (p.x_mm - hw, p.y_mm + hh),
                )
            )
        if refdes in rule_xtal_bboxes:
            bx0, by0, bx1, by1 = rule_xtal_bboxes[refdes]
            pts.extend(((bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)))
        if not pts:
            continue

        xs = [pt[0] for pt in pts]
        ys = [pt[1] for pt in pts]
        if max(xs) - min(xs) < 0.2:
            xs = [min(xs) - 0.5, max(xs) + 0.5]
        if max(ys) - min(ys) < 0.2:
            ys = [min(ys) - 0.5, max(ys) + 0.5]
        margin = 0.05
        x0, y0, x1, y1 = min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin
        body_box = box(min(xs), min(ys), max(xs), max(ys))
        ko_box = box(x0, y0, x1, y1)
        poly_mm = [
            [round(x0, 6), round(y0, 6)],
            [round(x1, 6), round(y0, 6)],
            [round(x1, 6), round(y1, 6)],
            [round(x0, 6), round(y1, 6)],
        ]

        mounted_layer = (
            comp.layer
            if comp is not None and comp.layer in cu_names
            else (c_pads[0].layer if c_pads and c_pads[0].layer in cu_names else cu_names[0])
        )
        m_idx = cu_names.index(mounted_layer) if mounted_layer in cu_names else 0
        wanted_layers: list[str] = [mounted_layer]
        if len(cu_names) >= 2:
            adj_idx = (
                m_idx + 1
                if m_idx == 0
                else (m_idx - 1 if m_idx == len(cu_names) - 1 else m_idx + 1)
            )
            opp_idx = len(cu_names) - 1 if m_idx == 0 else 0
            for candidate_ly in (
                cu_names[adj_idx],
                cu_names[opp_idx],
                *rule_xtal_layers.get(refdes, ()),
            ):
                if candidate_ly in cu_names and candidate_ly not in wanted_layers:
                    wanted_layers.append(candidate_ly)
        wanted_layers.sort(key=lambda ly: cu_names.index(ly) if ly in cu_names else 999)

        # Detect internal crystal vias.
        rm_vias: list[list[float]] = []
        seen_via_pts: set[tuple[float, float]] = set()
        for v in board.vias:
            if (
                ko_box.covers(Point(v.x_mm, v.y_mm))
                or body_box.distance(Point(v.x_mm, v.y_mm)) <= 1.0e-6
            ):
                key = (round(v.x_mm, 4), round(v.y_mm, 4))
                if key not in seen_via_pts:
                    seen_via_pts.add(key)
                    rm_vias.append([v.x_mm, v.y_mm])
        for vx, vy in rule_xtal_vias.get(refdes, ()):
            key = (round(vx, 4), round(vy, 4))
            if key not in seen_via_pts and any(
                math.hypot(v.x_mm - vx, v.y_mm - vy) <= 0.08 for v in board.vias
            ):
                seen_via_pts.add(key)
                rm_vias.append([vx, vy])

        # Check idempotency: emit only if internal vias, intruding pours, or missing keepouts exist.
        has_intruding_poly = any(
            any(_on_layer(ly, poly.layer) or _on_layer(poly.layer, ly) for ly in wanted_layers)
            and _region(poly.exterior_mm, poly.holes_mm).intersection(ko_box).area > 1.0e-7
            for poly in board.polygons
        )
        core_check = body_box.buffer(-1.0e-3)
        if core_check.is_empty:
            core_check = body_box
        missing_ko = False
        for ly in wanted_layers:
            covered = any(
                _on_layer(ly, ko.layer) and _region(ko.exterior_mm).covers(core_check)
                for ko in board.keepouts
            )
            if not covered:
                missing_ko = True
                break

        if rm_vias or has_intruding_poly or missing_ko:
            layer_label = (
                f"{wanted_layers[0]}->{wanted_layers[-1]}"
                if len(wanted_layers) > 1
                else wanted_layers[0]
            )
            patches.append(
                AdditivePatch(
                    patch_id=f"xtal-keepout-{refdes}",
                    kind=PatchKind.ADD_KEEPOUT_REGION,
                    net="",
                    layer=layer_label,
                    params={
                        "refdes": refdes,
                        "layers": list(wanted_layers),
                        "polygon_mm": poly_mm,
                        "prohibit_types": ["copper_pour", "via"],
                        "remove_vias_mm": rm_vias,
                    },
                    rationale=(
                        f"Add crystal body keepout for {refdes} across {', '.join(wanted_layers)} "
                        f"and remove {len(rm_vias)} internal via(s)."
                    ),
                )
            )

    # 2. Flow-through ESD illegal PCB bypass split patches.
    esd_pairs = _detect_esd_pin_pairs(board)
    by_esd_group: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for ep in esd_pairs:
        bridge_idxs = _find_esd_bridging_trace_indices(board, ep)
        for t_idx in bridge_idxs:
            tr = board.traces[t_idx]
            by_esd_group[(ep.refdes, ep.net, tr.layer)].append(t_idx)

    for (refdes, net_name, layer_name), idxs in sorted(by_esd_group.items()):
        unique_idxs = sorted(set(idxs))
        segs_mm = [line_values(board.traces[i]) for i in unique_idxs]
        patches.append(
            AdditivePatch(
                patch_id=f"esd-split-{refdes}-{net_name}-{layer_name}",
                kind=PatchKind.SPLIT_ESD_BYPASS,
                net=net_name,
                layer=layer_name,
                params={
                    "refdes": refdes,
                    "segments_mm": segs_mm,
                },
                rationale=(
                    f"Delete {len(segs_mm)} illegal PCB trace segment(s) bridging flow-through ESD "
                    f"{refdes} same-net pins on {net_name} ({layer_name})."
                ),
            )
        )

    return patches


def plan_pad_teardrop_pour(
    board: BoardGeometry,
    net: str,
    layer: str,
    via_or_src_mm: Point2D,
    pad: Pad | str,
) -> AdditivePatch | None:
    """Plan a smooth tapered teardrop copper pour + fan lines from `via_or_src_mm` into `pad`.

    Avoids blindly widening a single trace beyond the SMD pad width (`SI_PAD_BLOAT_WITHOUT_TAPER`)
    and uses zero 90-degree corners.
    """
    if not net or not layer:
        return None
    vx, vy = float(via_or_src_mm[0]), float(via_or_src_mm[1])
    if not (math.isfinite(vx) and math.isfinite(vy)):
        return None

    target_pad: Pad | None = None
    if isinstance(pad, Pad):
        target_pad = pad
    else:
        raw_ref = str(pad).strip()
        if "." in raw_ref:
            r_part, p_part = raw_ref.split(".", 1)
            target_pad = next(
                (
                    p
                    for p in board.pads
                    if p.refdes == r_part and p.pin == p_part and not p.is_placeholder
                ),
                None,
            )
        else:
            target_pad = next(
                (
                    p
                    for p in board.pads
                    if p.refdes == raw_ref and p.net == net and not p.is_placeholder
                ),
                None,
            )
    if target_pad is None or target_pad.width_mm <= 0.0 or target_pad.height_mm <= 0.0:
        return None

    px, py = float(target_pad.x_mm), float(target_pad.y_mm)
    dx, dy = px - vx, py - vy
    dist = math.hypot(dx, dy)
    if dist <= 1.0e-5:
        return None
    ux, uy = dx / dist, dy / dist
    nx, ny = -uy, ux

    min_dim = min(float(target_pad.width_mm), float(target_pad.height_mm))
    max_dim = max(float(target_pad.width_mm), float(target_pad.height_mm))
    scene = _meander_corridor_scene(board)
    min_w = scene.limits.minimum
    # Keep fan trace width strictly within pad dimension so round caps never overhang the SMD pad.
    line_w = max(min(min_w, 0.9 * min_dim), min(0.8 * min_dim, 0.35))

    # Determine source radius from any matching via at `(vx, vy)`, else clean feed radius.
    matched_via = next(
        (
            v
            for v in board.vias
            if (not v.net or v.net == net) and math.hypot(v.x_mm - vx, v.y_mm - vy) <= 0.1
        ),
        None,
    )
    base_src_rad = (
        0.5 * matched_via.pad_mm
        if matched_via is not None
        else min(0.45 * max_dim, max(0.6 * line_w, 0.25))
    )

    p_poly = pad_shape(target_pad)
    inset = min(0.45 * line_w, 0.22 * min_dim)
    p_core = p_poly.buffer(-inset)
    if p_core.is_empty:
        p_core = Point(px, py)

    # Project pad lateral half-span along normal `(nx, ny)` to find inset corner anchors.
    lat_span = 0.5 * (abs(nx) * float(target_pad.width_mm) + abs(ny) * float(target_pad.height_mm))
    lat_off = max(0.0, lat_span - max(0.48 * line_w, 0.08 * min_dim))

    def _clip_to_core(cand: Point2D) -> Point2D:
        cpt = Point(cand[0], cand[1])
        if p_core.covers(cpt):
            return cand
        near_pt = nearest_points(p_core, cpt)[0]
        return (float(near_pt.x), float(near_pt.y))

    anchor_l = _clip_to_core((px + lat_off * nx, py + lat_off * ny))
    anchor_c = (px, py)
    anchor_r = _clip_to_core((px - lat_off * nx, py - lat_off * ny))

    anchors: list[Point2D] = [anchor_c]
    if math.dist(anchor_l, anchor_c) > 0.03:
        anchors.insert(0, anchor_l)
    if math.dist(anchor_r, anchor_c) > 0.03 and math.dist(anchor_r, anchor_l) > 0.03:
        anchors.append(anchor_r)

    pad_ref = f"{target_pad.refdes}.{target_pad.pin}" if target_pad.pin else target_pad.refdes

    for scale in (1.0, 0.8, 0.65, 0.5):
        r_src = max(0.45 * line_w, base_src_rad * scale)
        hull_parts = [
            Point(vx, vy).buffer(r_src, quad_segs=6),
            *(Point(ax, ay).buffer(0.45 * line_w, quad_segs=4) for ax, ay in anchors),
        ]
        teardrop_poly = shp.union_all(hull_parts).convex_hull
        if not isinstance(teardrop_poly, Polygon) or teardrop_poly.area <= 1.0e-7:
            continue

        fan_lines = [
            [vx, vy, ax, ay, line_w] for ax, ay in anchors if math.hypot(ax - vx, ay - vy) > 1.0e-6
        ]
        if not fan_lines:
            continue
        fan_geom = MultiLineString(
            [LineString(((ln[0], ln[1]), (ln[2], ln[3]))) for ln in fan_lines]
        )

        win = scene.window(net, layer, teardrop_poly, r_src + line_w + 0.1)
        slack_poly, _ = win.slack(teardrop_poly, 0.0)
        slack_lines, _ = win.slack(fan_geom, line_w)
        if slack_poly >= -1.0e-9 and slack_lines >= -1.0e-9:
            coords = [
                [round(float(x), 6), round(float(y), 6)] for x, y in teardrop_poly.exterior.coords
            ]
            lines_out = [[round(float(v), 6) for v in ln] for ln in fan_lines]
            return AdditivePatch(
                patch_id=f"teardrop-{net}-{pad_ref}-{layer}",
                kind=PatchKind.ADD_TEARDROP_POUR,
                net=net,
                layer=layer,
                params={
                    "layer": layer,
                    "polygon_mm": coords,
                    "lines_mm": lines_out,
                    "pad_ref": pad_ref,
                    "via_mm": [round(vx, 6), round(vy, 6)],
                },
                rationale=(
                    f"Tapered teardrop copper pour and {len(lines_out)}-line fan on {net} "
                    f"({layer}) from ({vx:.3f}, {vy:.3f}) mm into SMD pad {pad_ref}."
                ),
            )
    return None

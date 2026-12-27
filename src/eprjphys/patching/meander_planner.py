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
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import shapely as shp
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.ir import BoardGeometry, Component, Pad, Point2D, TraceSegment
from eprjphys.core.net_classification import (
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.patching.corridor import _on_layer, _region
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
from eprjphys.patching.meander_common import (
    _EPS as _EPS,
)
from eprjphys.patching.meander_common import (
    _MIN_LEAD_MM as _MIN_LEAD_MM,
)
from eprjphys.patching.meander_common import (
    _REDUNDANT_GND_VIA_RADIUS_MM as _REDUNDANT_GND_VIA_RADIUS_MM,
)
from eprjphys.patching.meander_common import (
    _RELOCATED_VIA_OBSTACLE_CLEAR_MM as _RELOCATED_VIA_OBSTACLE_CLEAR_MM,
)
from eprjphys.patching.meander_common import (
    _RETURN_GND_PAD_MIN_MM as _RETURN_GND_PAD_MIN_MM,
)
from eprjphys.patching.meander_common import (
    _RETURN_GND_PAD_RATIO as _RETURN_GND_PAD_RATIO,
)
from eprjphys.patching.meander_common import (
    _STANDALONE_VIA_PAD_CLEAR_MM as _STANDALONE_VIA_PAD_CLEAR_MM,
)
from eprjphys.patching.meander_common import (
    CoupledTopology as CoupledTopology,
)
from eprjphys.patching.meander_common import (
    MatchScope as MatchScope,
)
from eprjphys.patching.meander_common import (
    MeanderConfig as MeanderConfig,
)
from eprjphys.patching.meander_common import (
    MeanderEditSummary as MeanderEditSummary,
)
from eprjphys.patching.meander_common import (
    MeanderMode as MeanderMode,
)
from eprjphys.patching.meander_common import (
    MeanderStyle as MeanderStyle,
)
from eprjphys.patching.meander_common import (
    _allowed_bboxes_for_net as _allowed_bboxes_for_net,
)
from eprjphys.patching.meander_common import (
    _arc_amplitude_for_delta as _arc_amplitude_for_delta,
)
from eprjphys.patching.meander_common import (
    _arc_bump_metrics as _arc_bump_metrics,
)
from eprjphys.patching.meander_common import (
    _arc_midpoint_mm as _arc_midpoint_mm,
)
from eprjphys.patching.meander_common import (
    _arc_polyline as _arc_polyline,
)
from eprjphys.patching.meander_common import (
    _avoid_node_min_margin as _avoid_node_min_margin,
)
from eprjphys.patching.meander_common import (
    _build_arc_3pt_and_kicad_primitives as _build_arc_3pt_and_kicad_primitives,
)
from eprjphys.patching.meander_common import (
    _build_meander_primitives as _build_meander_primitives,
)
from eprjphys.patching.meander_common import (
    _BuiltMeander as _BuiltMeander,
)
from eprjphys.patching.meander_common import (
    _bump_gap_between as _bump_gap_between,
)
from eprjphys.patching.meander_common import (
    _check_meander_clear as _check_meander_clear,
)
from eprjphys.patching.meander_common import (
    _chord_length as _chord_length,
)
from eprjphys.patching.meander_common import (
    _clean_zero as _clean_zero,
)
from eprjphys.patching.meander_common import (
    _effective_arc_corner_deg as _effective_arc_corner_deg,
)
from eprjphys.patching.meander_common import (
    _effective_patch_arc_segments as _effective_patch_arc_segments,
)
from eprjphys.patching.meander_common import (
    _emit_single_trace_bumps as _emit_single_trace_bumps,
)
from eprjphys.patching.meander_common import (
    _exact_arc_length as _exact_arc_length,
)
from eprjphys.patching.meander_common import (
    _find_gnd_via_relocation_or_delete as _find_gnd_via_relocation_or_delete,
)
from eprjphys.patching.meander_common import (
    _flip_y_kicad as _flip_y_kicad,
)
from eprjphys.patching.meander_common import (
    _gnd_pour_union_by_layer as _gnd_pour_union_by_layer,
)
from eprjphys.patching.meander_common import (
    _is_ground_net as _is_ground_net,
)
from eprjphys.patching.meander_common import (
    _is_standalone_gnd_via as _is_standalone_gnd_via,
)
from eprjphys.patching.meander_common import (
    _KeepoutZone as _KeepoutZone,
)
from eprjphys.patching.meander_common import (
    _layer_delay_ps_per_mm as _layer_delay_ps_per_mm,
)
from eprjphys.patching.meander_common import (
    _meander_corridor_scene as _meander_corridor_scene,
)
from eprjphys.patching.meander_common import (
    _meander_excursion_geometry as _meander_excursion_geometry,
)
from eprjphys.patching.meander_common import (
    _meander_geometries_pair as _meander_geometries_pair,
)
from eprjphys.patching.meander_common import (
    _meander_geometry as _meander_geometry,
)
from eprjphys.patching.meander_common import (
    _miter45_amplitude_for_delta as _miter45_amplitude_for_delta,
)
from eprjphys.patching.meander_common import (
    _miter45_bump_metrics as _miter45_bump_metrics,
)
from eprjphys.patching.meander_common import (
    _net_length_mm as _net_length_mm,
)
from eprjphys.patching.meander_common import (
    _normalize_bbox as _normalize_bbox,
)
from eprjphys.patching.meander_common import (
    _ordered_center_fractions as _ordered_center_fractions,
)
from eprjphys.patching.meander_common import (
    _plan_net_delta as _plan_net_delta,
)
from eprjphys.patching.meander_common import (
    _point_to_segment_dist as _point_to_segment_dist,
)
from eprjphys.patching.meander_common import (
    _preferred_side_away_from_partner as _preferred_side_away_from_partner,
)
from eprjphys.patching.meander_common import (
    _search_segment_meander as _search_segment_meander,
)
from eprjphys.patching.meander_common import (
    _seg_length as _seg_length,
)
from eprjphys.patching.meander_common import (
    _segment_in_bbox as _segment_in_bbox,
)
from eprjphys.patching.meander_common import (
    _segment_in_region as _segment_in_region,
)
from eprjphys.patching.meander_common import (
    _trunk_nominal_width_mm as _trunk_nominal_width_mm,
)
from eprjphys.patching.meander_common import (
    _try_segment_with_gnd_via_relocation as _try_segment_with_gnd_via_relocation,
)
from eprjphys.patching.meander_common import (
    _via_spans_layer as _via_spans_layer,
)
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.impedance import (
    detect_differential_pairs,
    detect_topology_diff_pairs,
    propagation_delay_ps,
)
from eprjphys.solvers.si_route import build_lane
from eprjphys.solvers.stitch_coverage import pad_shape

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

    def __post_init__(self) -> None:
        # No verified edit exists for a blocked plan, including early exits.
        if self.status == "blocked":
            object.__setattr__(self, "rule_check_passed", False)
            object.__setattr__(self, "patches", ())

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
                    if parts[0] == parts[1]:
                        return (), raw, "Differential pair requires two distinct nets."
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
        d_pos_arc = _measure_unbridged_net_delay_ps(board, pos_net, esd_pairs)
        d_neg_arc = _measure_unbridged_net_delay_ps(board, neg_net, esd_pairs)
        has_arc_excess = any(
            tr.net in (pos_net, neg_net)
            and tr.arc_length_mm is not None
            and abs(float(tr.arc_length_mm) - _chord_length(tr)) > 1.0e-5
            for tr in board.traces
        )
        if has_arc_excess and abs((d_neg_arc - d_pos_arc) - float(lane.skew_ps)) > 0.05:
            return d_pos_arc, d_neg_arc, d_neg_arc - d_pos_arc
        # Extract consistent per-leg physical delays directly from the same lane model
        # when both legs use uniform segment geometry; never mix incompatible models.
        lane_pos = build_lane(board, pos_net)
        lane_neg = build_lane(board, neg_net)
        if not ("disconnected_segments" in getattr(lane_pos, "warnings", ())) and not (
            "disconnected_segments" in getattr(lane_neg, "warnings", ())
        ):
            # Single-net build_lane returns skew_ps == 0; sum physical chain delays directly
            # or keep exact coupled lane.skew_ps anchored symmetrically around arc-aware mean.
            skew = float(lane.skew_ps)
            mean_d = 0.5 * (d_pos_arc + d_neg_arc)
            return mean_d - 0.5 * skew, mean_d + 0.5 * skew, skew
        return d_pos_arc, d_neg_arc, d_neg_arc - d_pos_arc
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
    pair_name: str | None = None,
) -> tuple[bool, tuple[dict[str, Any], ...]]:
    from eprjphys.solvers.worker_runner import SolverWorkerError

    if not patches:
        return True, ()

    def unavailable(reason):
        return False, (
            {
                "rule_id": "MEANDER_VALIDATION_INCOMPLETE",
                "nets": list(target_nets),
                "blocking": True,
                "severity": "error",
                "message": reason,
            },
        )

    mod = _load_diff_geometry_rules()
    checker = getattr(mod, "evaluate_diff_geometry_rules", None)
    if checker is None:
        return unavailable("Differential geometry checker unavailable.")
    call_kwargs: dict[str, Any] = {"nets": list(target_nets)}
    if require_arc_meander or meander_spacing_ratio is not None or pair_name:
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
            if pair_name and len(target_nets) == 2 and "pairs" in sig.parameters:
                call_kwargs["pairs"] = mod.with_declared_pairs(
                    board, [(pair_name, target_nets[0], target_nets[1])]
                )
        except (TypeError, ValueError):
            pass
    try:
        baseline_report = checker(board, **call_kwargs)
        patched_board, summary = apply_patches_to_geometry(board, patches)
        if summary.skipped_patches:
            return unavailable("The preview could not apply all length-matching edits.")
        report = checker(patched_board, **call_kwargs)
    except SolverWorkerError:
        raise
    except Exception as exc:
        return unavailable(f"Length-matching geometry check failed ({type(exc).__name__}).")
    if any(getattr(r, "findings", None) is None for r in (baseline_report, report)):
        return unavailable("Missing geometry findings for the source or preview.")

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
        pair_name=pair_name if config.mode in ("intra_pair_bump", "coupled_meander") else None,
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


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------
def _measurement_scope(
    board: BoardGeometry,
    nets: tuple[str, ...],
    config: MeanderConfig,
    esd_pairs: Sequence[_EsdPinPairInfo],
) -> tuple[BoardGeometry, str | None]:
    """Validate the physical route before drawing conclusions from lane timing."""
    from eprjphys.patching.meander_path import trace_path_error
    from eprjphys.solvers.layout_model import LayoutContext
    from eprjphys.solvers.route_quality import _SHUNT
    from eprjphys.solvers.si_route import RouteIndex

    routed = {t.net for t in board.traces if t.width_mm > 0 and t.start_mm != t.end_mm}
    for net in nets:
        if net not in routed:
            return board, f"{net}: no routed trace for length matching; check net name and route."

    if config.match_scope == "per_span" and (config.span_ledgers or config.allowed_span_bboxes_mm):
        # Explicit intervals are measured independently, not as a whole-net path.
        return board, None

    pads = defaultdict(list)
    for pad in board.pads:
        if pad.is_conductive:
            pads[pad.net].append(pad)
    if any(p.net in nets and p.is_placeholder for p in board.pads):
        return board, "Unresolved terminal placeholder; verify physical pads before matching."
    if not any(len(pads[n]) >= 2 for n in nets) and not any(
        p.refdes == c.refdes for n in nets for p in pads[n] for c in board.components
    ):
        # Trace-only routes still need one continuous, unbranched path. Individual
        # obstacle pads are not evidence of a terminal pair.
        ctx = LayoutContext(replace(board, polygons=[], pads=[]))
        for net in nets:
            error = trace_path_error(ctx, net, ledgers=config.span_ledgers)
            if error:
                return board, error
        return board, None

    # A fill cannot complete the trace path measured by the delay solver.
    ctx = LayoutContext(replace(board, polygons=[]))
    links = RouteIndex(board).links

    def is_endpoint(p):
        return getattr(ctx.parts.get(p.refdes), "kind", "") not in _SHUNT

    selected = set(nets)
    shunts = set()
    adjacent = defaultdict(set)
    for ref, (a, b) in links.items():
        if a.net in selected and b.net in selected:
            # A termination across two fully populated legs is not a series link.
            if len(nets) != 2 or any(
                sum(is_endpoint(p) and p.refdes != ref for p in pads[n]) != 2 for n in nets
            ):
                return (
                    board,
                    f"{ref}: linked nets are not independent targets; select one per path.",
                )
            shunts.add(ref)
        else:
            adjacent[a.net].add(b.net)
            adjacent[b.net].add(a.net)

    seen = set()
    for root in nets:
        pending = [root]
        chain = set()
        while pending:
            net = pending.pop()
            if net in chain:
                continue
            chain.add(net)
            pending.extend(adjacent[net] - chain)
        if seen & chain:
            return board, f"{root}: series path shared by multiple targets; select one per path."
        seen.update(chain)
        external_ports = 0
        for net in sorted(chain):
            contacts = pads[net]
            ports = [
                p
                for p in contacts
                if p.refdes not in shunts and (p.refdes in links or is_endpoint(p))
            ]
            if len(ports) > 2:
                names = ", ".join(sorted(f"{p.refdes}.{p.pin}" for p in ports))
                return board, (
                    f"{net}: ambiguous multi-terminal path ({names}); "
                    "measure each connector orientation separately or use per-span targets."
                )
            if net not in routed or len(ports) != 2:
                return board, f"{net}: no unique routed terminal pair; specify explicit spans."
            external_ports += sum(p.refdes not in links for p in ports)
            islands = ctx.copper._net_pad_components(net)
            if any(p not in islands for p in contacts):
                return board, f"{net}: unresolved copper contacts."
            bridge = ()
            if len(set(islands.values())) != 1:
                # An unbridged flow-through ESD intentionally divides the main
                # path into two sections. Require one real terminal on each side.
                sides = {islands[p] for p in ports}
                if len(sides) == 2 and set(islands.values()) == sides:
                    for ep in esd_pairs:
                        if (
                            ep.net != net
                            or getattr(ctx.parts.get(ep.refdes), "kind", "") != "diode_esd"
                        ):
                            continue
                        pins = tuple(
                            p
                            for p in contacts
                            if p.refdes == ep.refdes and p.pin in (ep.pin_a, ep.pin_b)
                        )
                        if len(pins) == 2 and {islands[p] for p in pins} == sides:
                            bridge = pins
                            break
                if not bridge:
                    return (
                        board,
                        f"{net}: disconnected terminal path; complete routing before matching.",
                    )
            error = trace_path_error(ctx, net, ports, bridge)
            if error:
                return board, error

        # Every individual net may be point-to-point even if two or more
        # series passives close the entire chain into a loop.
        if external_ports != 2:
            return board, f"{root}: series loop or missing external terminals; verify main path."

    if shunts:
        # Keep every pad and obstacle on the planning board. Only the SI
        # measurement view must omit the cross-leg passive links.
        board = replace(board, components=[c for c in board.components if c.refdes not in shunts])
    return board, None


def plan_meander(board: BoardGeometry, config: MeanderConfig) -> MeanderPlan:
    """Plan deterministic arc or 45-degree serpentine/bump length-matching patches."""
    _validate_config(config)
    nets, pair_name, resolve_err = _resolve_target_nets(board, config)
    all_esd_pairs = _detect_esd_pin_pairs(board)
    measurement_board = board
    if not resolve_err and nets:
        measurement_board, resolve_err = _measurement_scope(board, nets, config, all_esd_pairs)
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
            rule_check_passed=False,
            match_scope=config.match_scope,
        )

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
        measurement_board, pos_net, neg_net, all_esd_pairs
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
            pair_name=pair_name,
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
            pair_name=pair_name,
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
        pair_name=pair_name,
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
        if plan.status == "planned" and plan.rule_check_passed and plan.patches:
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

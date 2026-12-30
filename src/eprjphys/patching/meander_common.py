"""Shared models, geometry and single-trace search for both meander planners."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import shapely as shp
from shapely.geometry import LineString, MultiLineString, Point
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, Point2D, TraceSegment, Via
from eprjphys.core.net_classification import (
    is_ground_like_net,
    is_unassigned_net_name,
)
from eprjphys.patching.corridor import Scene, _on_layer, _region
from eprjphys.patching.line_edits import line_values
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import _discretize_arc_mm, apply_patches_to_geometry
from eprjphys.solvers.impedance import (
    propagation_delay_ps,
)
from eprjphys.solvers.impedance import (
    resolve_layer_transmission_geometry as _resolve_layer_transmission_geometry,
)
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
class _KeepoutZone:
    geometry: BaseGeometry
    layer: str | None
    reason: str
    exempt_nets: frozenset[str] = frozenset()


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
            def _signed_edge_gap(g) -> float:
                if win.edge.covers(g):
                    return float(g.distance(win.edge.boundary)) - win.limits.edge - half_w
                out_g = g.difference(win.edge)
                depth = (
                    float(shp.hausdorff_distance(out_g, win.edge.boundary))
                    if not out_g.is_empty
                    else 1.0e-6
                )
                return -max(depth, 1.0e-6) - win.limits.edge - half_w

            edge_gap = _signed_edge_gap(geom)
            orig_edge_gap = _signed_edge_gap(orig_line)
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

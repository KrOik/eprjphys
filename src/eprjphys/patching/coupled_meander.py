"""Concentric-arc and parallel-offset 45-deg coupled differential meander planner.

Both planners share trace geometry and obstacle checks through `meander_common`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import shapely as shp
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import BoardGeometry, Point2D, TraceSegment, Via
from eprjphys.patching import meander_common as mp
from eprjphys.patching.corridor import Scene, _on_layer
from eprjphys.patching.line_edits import line_values, same_line
from eprjphys.patching.meander_common import (
    _EPS,
    _MIN_LEAD_MM,
    _RETURN_GND_PAD_MIN_MM,
    _RETURN_GND_PAD_RATIO,
    MeanderConfig,
    MeanderEditSummary,
    MeanderStyle,
    _BuiltMeander,
    _KeepoutZone,
)
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.stitch_coverage import pad_shape


@dataclass(frozen=True, slots=True)
class _CoupledPairCandidate:
    idx_p: int
    seg_p: TraceSegment
    idx_n: int
    seg_n: TraceSegment
    layer: str
    nominal_w: float
    gap_mm: float
    pitch_mm: float
    origin_c: Point2D
    ux: float
    uy: float
    nx: float
    ny: float
    sigma_p: float
    sigma_n: float
    p_t0: float
    p_t1: float
    n_t0: float
    n_t1: float
    n_reversed: bool
    ov_t0: float
    ov_t1: float


def _find_coupled_segment_pairs(
    board: BoardGeometry,
    pos_net: str,
    neg_net: str,
    config: MeanderConfig,
) -> list[_CoupledPairCandidate]:
    """Discover parallel coupled uniform-width trunk segment pairs on `(pos_net, neg_net)`."""
    copper_names = {ly.name for ly in board.copper_layers()} or {t.layer for t in board.traces}
    p_restr, p_bboxes = mp._allowed_bboxes_for_net(config, pos_net)
    n_restr, n_bboxes = mp._allowed_bboxes_for_net(config, neg_net)
    if (p_restr and not p_bboxes) or (n_restr and not n_bboxes):
        return []

    def _collect_net_segs(
        net: str, restricted: bool, bboxes: tuple[tuple[float, float, float, float], ...]
    ) -> list[tuple[int, TraceSegment, float]]:
        raw = [
            (idx, tr)
            for idx, tr in enumerate(board.traces)
            if tr.net == net
            and tr.editable
            and not tr.is_arc
            and tr.layer in copper_names
            and mp._chord_length(tr) > 0.4
            and (not restricted or any(mp._segment_in_bbox(tr, bb) for bb in bboxes))
        ]
        if not raw and restricted:
            raw = [
                (idx, tr)
                for idx, tr in enumerate(board.traces)
                if tr.net == net
                and not tr.is_arc
                and tr.layer in copper_names
                and mp._chord_length(tr) > 0.4
                and any(mp._segment_in_bbox(tr, bb) for bb in bboxes)
            ]
        nom_by_ly: dict[str, float] = {}
        for _, tr in raw:
            if tr.layer not in nom_by_ly:
                nw = mp._trunk_nominal_width_mm(board, net, tr.layer)
                if nw is not None:
                    nom_by_ly[tr.layer] = nw
        out: list[tuple[int, TraceSegment, float]] = []
        for idx, tr in raw:
            nw = nom_by_ly.get(tr.layer, tr.width_mm)
            if abs(tr.width_mm - nw) <= max(0.015, 0.05 * nw):
                out.append((idx, tr, nw))
        return out

    p_segs = _collect_net_segs(pos_net, p_restr, p_bboxes)
    n_segs = _collect_net_segs(neg_net, n_restr, n_bboxes)
    if not p_segs or not n_segs:
        return []

    pairs: list[_CoupledPairCandidate] = []
    for idx_p, seg_p, nw_p in p_segs:
        lp = mp._chord_length(seg_p)
        if lp <= 0.4:
            continue
        ux = (seg_p.end_mm[0] - seg_p.start_mm[0]) / lp
        uy = (seg_p.end_mm[1] - seg_p.start_mm[1]) / lp
        nx, ny = -uy, ux
        p0x, p0y = seg_p.start_mm

        for idx_n, seg_n, nw_n in n_segs:
            if seg_n.layer != seg_p.layer:
                continue
            w_tol = max(0.015, 0.05 * max(nw_p, nw_n))
            if abs(nw_p - nw_n) > w_tol or abs(seg_p.width_mm - seg_n.width_mm) > w_tol:
                continue
            ln = mp._chord_length(seg_n)
            if ln <= 0.4:
                continue
            vnx = (seg_n.end_mm[0] - seg_n.start_mm[0]) / ln
            vny = (seg_n.end_mm[1] - seg_n.start_mm[1]) / ln
            # Allow tiny grid-rounding angular drift (~0.8 deg on short grid-snapped diagonals).
            if abs(ux * vnx + uy * vny) < 1.0 - 1.0e-4:
                continue

            dn0 = (seg_n.start_mm[0] - p0x) * nx + (seg_n.start_mm[1] - p0y) * ny
            dn1 = (seg_n.end_mm[0] - p0x) * nx + (seg_n.end_mm[1] - p0y) * ny
            dn = 0.5 * (dn0 + dn1)
            pitch = abs(dn)
            # Tolerate EDA coordinate grid rounding (e.g. 0.005 mm on 45-deg pairs).
            if abs(dn0 - dn1) > max(0.005, 0.015 * pitch):
                continue
            nominal_w = 0.5 * (seg_p.width_mm + seg_n.width_mm)
            gap = pitch - nominal_w
            if gap <= 0.02 or pitch > max(8.0 * nominal_w, 2.5):
                continue

            nt_s = (seg_n.start_mm[0] - p0x) * ux + (seg_n.start_mm[1] - p0y) * uy
            nt_e = (seg_n.end_mm[0] - p0x) * ux + (seg_n.end_mm[1] - p0y) * uy
            n_t0 = min(nt_s, nt_e)
            n_t1 = max(nt_s, nt_e)
            ov_t0 = max(0.0, n_t0)
            ov_t1 = min(lp, n_t1)
            if ov_t1 - ov_t0 <= 2.0 * _MIN_LEAD_MM + 0.4:
                continue

            origin_c = (p0x + 0.5 * dn * nx, p0y + 0.5 * dn * ny)
            pairs.append(
                _CoupledPairCandidate(
                    idx_p=idx_p,
                    seg_p=seg_p,
                    idx_n=idx_n,
                    seg_n=seg_n,
                    layer=seg_p.layer,
                    nominal_w=nominal_w,
                    gap_mm=gap,
                    pitch_mm=pitch,
                    origin_c=origin_c,
                    ux=ux,
                    uy=uy,
                    nx=nx,
                    ny=ny,
                    sigma_p=-0.5 * dn,
                    sigma_n=0.5 * dn,
                    p_t0=0.0,
                    p_t1=lp,
                    n_t0=n_t0,
                    n_t1=n_t1,
                    n_reversed=(nt_s > nt_e),
                    ov_t0=ov_t0,
                    ov_t1=ov_t1,
                )
            )

    def _pair_sort_key(
        c: _CoupledPairCandidate,
    ) -> tuple[int, int, float, str, float, float, int, int]:
        in_pref = (
            0
            if (
                mp._segment_in_region(c.seg_p, config.preferred_region_mm)
                or mp._segment_in_region(c.seg_n, config.preferred_region_mm)
            )
            else 1
        )
        ov_mid_t = 0.5 * (c.ov_t0 + c.ov_t1)
        mid_pt = (c.origin_c[0] + ov_mid_t * c.ux, c.origin_c[1] + ov_mid_t * c.uy)
        p_lo = (c.origin_c[0] + c.ov_t0 * c.ux, c.origin_c[1] + c.ov_t0 * c.uy)
        p_hi = (c.origin_c[0] + c.ov_t1 * c.ux, c.origin_c[1] + c.ov_t1 * c.uy)
        best_avoid = (
            max(
                mp._avoid_node_min_margin(p_lo, config.avoid_nodes_mm),
                mp._avoid_node_min_margin(mid_pt, config.avoid_nodes_mm),
                mp._avoid_node_min_margin(p_hi, config.avoid_nodes_mm),
            )
            if config.avoid_nodes_mm
            else math.inf
        )
        outside_avoid = 0 if best_avoid >= 0.0 else 1
        return (
            in_pref,
            outside_avoid,
            -(c.ov_t1 - c.ov_t0),
            c.layer,
            round(c.origin_c[0], 4),
            round(c.origin_c[1], 4),
            c.idx_p,
            c.idx_n,
        )

    pairs.sort(key=_pair_sort_key)
    return pairs


def _solve_reduced_arc_alpha(rhs: float) -> float:
    """Solve `alpha - sin(alpha) = rhs` for `alpha in (0, pi/2]`."""
    max_rhs = 0.5 * math.pi - 1.0
    if rhs <= 0.0:
        return 0.0
    if rhs >= max_rhs:
        return 0.5 * math.pi
    lo, hi = 0.0, 0.5 * math.pi
    alpha = min(0.5 * math.pi, (6.0 * rhs) ** (1.0 / 3.0))
    for _ in range(40):
        val = alpha - math.sin(alpha) - rhs
        if abs(val) <= 1.0e-15:
            break
        if val < 0.0:
            lo = alpha
        else:
            hi = alpha
        deriv = 1.0 - math.cos(alpha)
        if deriv > 1.0e-12:
            nxt = alpha - val / deriv
            alpha = nxt if lo < nxt < hi else 0.5 * (lo + hi)
        else:
            alpha = 0.5 * (lo + hi)
    return alpha


def _build_coupled_arc_centerline(
    topology: Literal["single_sided", "bidirectional"],
    s0: int,
    t_c0: float,
    r_c: float,
    n_waves: int,
    riser_h: float,
    alpha_rad: float,
    inter_flat: float = 0.0,
) -> tuple[
    list[tuple[str, Point2D, Point2D, float, Point2D, Point2D]],
    float,
]:
    """Build C1 centerline primitives `(kind, p0, p1, sweep_deg, t0, t1)` and axial span.

    Unifies full 90-deg U-turn waves, multi-wave reduced-angle (`0 < alpha < pi/2`,
    `riser_h == 0`) waves, and custom `arc_angle_deg < 90` slanted-riser waves (`riser_h > 0`),
    for arbitrary `n_waves >= 1` (`single_sided`) or `n_waves >= 2` (`bidirectional`).
    Total signed curvature is strictly zero, guaranteeing exact `L_P == L_N`.
    """
    prims: list[tuple[str, Point2D, Point2D, float, Point2D, Point2D]] = []
    is_90 = abs(alpha_rad - 0.5 * math.pi) <= 1.0e-7
    if is_90:
        sin_a = 1.0
        cos_a = 0.0
        omc = 1.0
        deg_a = 90.0
    else:
        sin_a = math.sin(alpha_rad)
        cos_a = math.cos(alpha_rad)
        omc = 1.0 - cos_a
        deg_a = math.degrees(alpha_rad)

    riser_dt = riser_h * cos_a
    riser_dy = riser_h * sin_a
    t_in = (1.0, 0.0)

    if topology == "single_sided":
        s = float(s0)
        t_up = (cos_a, s * sin_a)
        t_dn = (cos_a, -s * sin_a)
        y_inf = s * r_c * omc
        y_pk = s * (r_c * omc + riser_dy)

        if inter_flat <= 1.0e-7:
            # Smooth continuous accordion: +alpha entry, N peaks (-2*alpha) joined by
            # (N - 1) smooth +2*alpha valleys tangent to baseline y = 0, and +alpha exit.
            prims.append(("arc", (t_c0, 0.0), (t_c0 + r_c * sin_a, y_inf), s * deg_a, t_in, t_up))
            cur_t = t_c0 + r_c * sin_a
            for k in range(n_waves):
                t_pk0 = cur_t + riser_dt
                if riser_h > 1.0e-7:
                    prims.append(("line", (cur_t, y_inf), (t_pk0, y_pk), 0.0, t_up, t_up))
                t_pk1 = t_pk0 + 2.0 * r_c * sin_a
                prims.append(("arc", (t_pk0, y_pk), (t_pk1, y_pk), -2.0 * s * deg_a, t_up, t_dn))
                t_dn1 = t_pk1 + riser_dt
                if riser_h > 1.0e-7:
                    prims.append(("line", (t_pk1, y_pk), (t_dn1, y_inf), 0.0, t_dn, t_dn))
                if k + 1 < n_waves:
                    t_next = t_dn1 + 2.0 * r_c * sin_a
                    prims.append(
                        ("arc", (t_dn1, y_inf), (t_next, y_inf), 2.0 * s * deg_a, t_dn, t_up)
                    )
                    cur_t = t_next
                else:
                    t_exit = t_dn1 + r_c * sin_a
                    prims.append(("arc", (t_dn1, y_inf), (t_exit, 0.0), s * deg_a, t_dn, t_in))
                    cur_t = t_exit
            return prims, cur_t - t_c0

        # Separated single-sided waves with flat baseline bridge `inter_flat` (for alpha < 45 deg
        # with slanted risers so adjacent wave risers maintain full self-coupling clearance).
        cur_t = t_c0
        for k in range(n_waves):
            t1 = cur_t + r_c * sin_a
            prims.append(("arc", (cur_t, 0.0), (t1, y_inf), s * deg_a, t_in, t_up))
            t_pk0 = t1 + riser_dt
            if riser_h > 1.0e-7:
                prims.append(("line", (t1, y_inf), (t_pk0, y_pk), 0.0, t_up, t_up))
            t_pk1 = t_pk0 + 2.0 * r_c * sin_a
            prims.append(("arc", (t_pk0, y_pk), (t_pk1, y_pk), -2.0 * s * deg_a, t_up, t_dn))
            t_dn1 = t_pk1 + riser_dt
            if riser_h > 1.0e-7:
                prims.append(("line", (t_pk1, y_pk), (t_dn1, y_inf), 0.0, t_dn, t_dn))
            t_end = t_dn1 + r_c * sin_a
            prims.append(("arc", (t_dn1, y_inf), (t_end, 0.0), s * deg_a, t_dn, t_in))
            cur_t = t_end
            if k + 1 < n_waves:
                prims.append(("line", (cur_t, 0.0), (cur_t + inter_flat, 0.0), 0.0, t_in, t_in))
                cur_t += inter_flat
        return prims, cur_t - t_c0

    assert n_waves >= 2
    # Share one tangent between adjacent crests, crossing the baseline without
    # flattening. Only the entry and exit need a turn through alpha.
    s = float(s0)
    cur_t = t_c0 + r_c * sin_a
    y_inf = s * r_c * omc
    prims.append(("arc", (t_c0, 0.0), (cur_t, y_inf), s * deg_a, t_in, (cos_a, s * sin_a)))
    y_pk = y_inf + s * riser_dy
    if riser_h > 1e-7:
        prims.append(
            (
                "line",
                (cur_t, y_inf),
                (cur_t + riser_dt, y_pk),
                0.0,
                (cos_a, s * sin_a),
                (cos_a, s * sin_a),
            )
        )
    cur_t += riser_dt
    bridge_dx = 2 * (riser_h + r_c * math.tan(alpha_rad / 2)) * cos_a
    for k in range(n_waves):
        up = (cos_a, s * sin_a)
        down = (cos_a, -s * sin_a)
        end = cur_t + 2 * r_c * sin_a
        prims.append(("arc", (cur_t, y_pk), (end, y_pk), -2 * s * deg_a, up, down))
        if k + 1 < n_waves:
            cur_t = end + bridge_dx
            prims.append(("line", (end, y_pk), (cur_t, -y_pk), 0.0, down, down))
            s, y_pk = -s, -y_pk
    cur_t = end + riser_dt
    if riser_h > 1e-7:
        prims.append(("line", (end, y_pk), (cur_t, s * r_c * omc), 0.0, down, down))
    end = cur_t + r_c * sin_a
    prims.append(("arc", (cur_t, s * r_c * omc), (end, 0.0), s * deg_a, down, t_in))
    cur_t = end
    return prims, cur_t - t_c0


def _coupled_miter45_wave_metrics(
    amplitude_mm: float,
    pitch_eff_mm: float,
    half_p: float,
) -> tuple[float, float, float, float, float]:
    """Return `(chamfer, riser_h, flat_top, wave_span, delta_per_wave)` for 45-deg coupled wave."""
    c_max = 0.35 * pitch_eff_mm
    min_trapezoid_c = half_p * (math.sqrt(2.0) - 1.0) + 0.08
    if amplitude_mm <= 2.0 * c_max + _EPS:
        # 4-turn 45-deg trapezoid (H = 0): rise (A, A) -> flat_top -> fall (A, -A)
        c = max(amplitude_mm, min_trapezoid_c)
        h_s = 0.0
        flat_top = max(pitch_eff_mm, 2.0 * half_p * (math.sqrt(2.0) - 1.0) + 0.16)
        span = 2.0 * c + flat_top
        delta = 2.0 * c * (math.sqrt(2.0) - 1.0)
        return c, h_s, flat_top, span, delta
    c = c_max
    h_s = amplitude_mm - 2.0 * c
    flat_top = max(0.0, pitch_eff_mm - 2.0 * c)
    span = 4.0 * c + flat_top
    delta = 4.0 * c * (math.sqrt(2.0) - 1.0) + 2.0 * h_s
    return c, h_s, flat_top, span, delta


def _coupled_miter45_amp_for_delta(
    delta_per_wave: float,
    pitch_eff_mm: float,
) -> float:
    c_max = 0.35 * pitch_eff_mm
    delta_trap_knee = 4.0 * c_max * (math.sqrt(2.0) - 1.0)
    if delta_per_wave <= delta_trap_knee + _EPS:
        return delta_per_wave / (2.0 * (math.sqrt(2.0) - 1.0))
    return 2.0 * c_max + 0.5 * (delta_per_wave - delta_trap_knee)


def _build_coupled_45deg_offset_vertices(
    topology: Literal["single_sided", "bidirectional"],
    s0: int,
    t_c0: float,
    n_waves: int,
    amplitude_mm: float,
    pitch_eff_mm: float,
    half_p: float,
    sigma: float,
) -> tuple[list[Point2D] | None, float]:
    """Build exact parallel-offset 45-deg mitered polyline vertices `(t, y)` for offset `sigma`."""
    c_max = 0.35 * pitch_eff_mm
    is_trapezoid = amplitude_mm <= 2.0 * c_max + _EPS
    c, h_s, flat_top, wave_span, _ = _coupled_miter45_wave_metrics(
        amplitude_mm, pitch_eff_mm, half_p
    )
    inter_flat = max(
        pitch_eff_mm - (0.0 if is_trapezoid else 2.0 * c),
        2.0 * half_p * (math.sqrt(2.0) - 1.0) + 0.18,
    )

    verts_c: list[Point2D] = []
    cur_t = t_c0
    for k in range(n_waves):
        sk = float(s0 if (topology == "single_sided" or k % 2 == 0) else -s0)
        if k == 0:
            verts_c.append((cur_t, 0.0))
        if is_trapezoid:
            verts_c.append((cur_t + c, sk * c))
            verts_c.append((cur_t + c + flat_top, sk * c))
            verts_c.append((cur_t + 2.0 * c + flat_top, 0.0))
        else:
            verts_c.append((cur_t + c, sk * c))
            if h_s > 1.0e-7:
                verts_c.append((cur_t + c, sk * (c + h_s)))
            verts_c.append((cur_t + 2.0 * c, sk * amplitude_mm))
            verts_c.append((cur_t + 2.0 * c + flat_top, sk * amplitude_mm))
            verts_c.append((cur_t + 3.0 * c + flat_top, sk * (c + h_s)))
            if h_s > 1.0e-7:
                verts_c.append((cur_t + 3.0 * c + flat_top, sk * c))
            verts_c.append((cur_t + wave_span, 0.0))
        cur_t += wave_span
        if k + 1 < n_waves:
            cur_t += inter_flat
            verts_c.append((cur_t, 0.0))

    total_span = cur_t - t_c0
    normals: list[Point2D] = [(0.0, 1.0)]
    for a, b in zip(verts_c, verts_c[1:], strict=False):
        seg_l = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg_l <= 1.0e-9:
            return None, total_span
        normals.append((-(b[1] - a[1]) / seg_l, (b[0] - a[0]) / seg_l))
    normals.append((0.0, 1.0))

    out_pts: list[Point2D] = []
    for idx_v, v in enumerate(verts_c):
        n_prev = normals[idx_v]
        n_next = normals[idx_v + 1]
        denom = 1.0 + n_prev[0] * n_next[0] + n_prev[1] * n_next[1]
        if denom <= 0.25:
            return None, total_span
        bx = (n_prev[0] + n_next[0]) / denom
        by = (n_prev[1] + n_next[1]) / denom
        out_pts.append((v[0] + sigma * bx, v[1] + sigma * by))

    for a, b in zip(out_pts, out_pts[1:], strict=False):
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 0.05:
            return None, total_span
    return out_pts, total_span


def _append_local_single_trace_bump(
    pair_cand: _CoupledPairCandidate,
    sigma_base: float,
    s_bump: int,
    t_b0: float,
    nominal_w: float,
    style: MeanderStyle,
    amplitude_mm: float,
    arm_gap_mm: float,
    bumps: int,
    arc_angle_deg: float,
    emit_line: Any,
    emit_arc: Any,
) -> float:
    """Append an inline single-trace skew-equalization bump at `[t_b0, t_b1]` in `(t, y)` frame."""

    def _pt(t_val: float, d_val: float) -> Point2D:
        y_val = sigma_base + float(s_bump) * d_val
        return (
            pair_cand.origin_c[0] + t_val * pair_cand.ux + y_val * pair_cand.nx,
            pair_cand.origin_c[1] + t_val * pair_cand.uy + y_val * pair_cand.ny,
        )

    t_end, _ = mp._emit_single_trace_bumps(
        _pt,
        emit_line,
        emit_arc,
        style=style,
        t_start=t_b0,
        amplitude_mm=amplitude_mm,
        arm_gap_mm=arm_gap_mm,
        nominal_w=nominal_w,
        bumps=bumps,
        side=s_bump,
        arc_angle_deg=arc_angle_deg,
    )
    return t_end


def _build_inline_bump_only_meander(
    pair_cand: _CoupledPairCandidate,
    *,
    is_pos: bool,
    style: MeanderStyle,
    tb0: float,
    b_span: float,
    b_amp: float,
    b_count: int,
    s_bump: int,
    arm_gap_mm: float,
    arc_angle_deg: float,
) -> _BuiltMeander | None:
    """Build standalone inline skew-bump meander on one leg for fast clearance pre-filtering."""
    seg = pair_cand.seg_p if is_pos else pair_cand.seg_n
    sigma = pair_cand.sigma_p if is_pos else pair_cand.sigma_n
    t_lo = pair_cand.p_t0 if is_pos else pair_cand.n_t0
    t_hi = pair_cand.p_t1 if is_pos else pair_cand.n_t1
    need_reverse = (not is_pos) and pair_cand.n_reversed
    nominal_w = pair_cand.nominal_w
    min_lead = max(_MIN_LEAD_MM, 0.5 * nominal_w)
    if tb0 < t_lo + min_lead - _EPS or tb0 + b_span > t_hi - min_lead + _EPS:
        return None

    def to_world_ty(t_val: float, y_val: float) -> Point2D:
        return (
            pair_cand.origin_c[0] + t_val * pair_cand.ux + y_val * pair_cand.nx,
            pair_cand.origin_c[1] + t_val * pair_cand.uy + y_val * pair_cand.ny,
        )

    ordered_prims: list[tuple[str, Point2D, Point2D, float]] = []

    def emit_line(a: Point2D, b: Point2D) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            ordered_prims.append(("line", a, b, 0.0))

    def emit_arc(a: Point2D, b: Point2D, sweep_deg: float) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            ordered_prims.append(("arc", a, b, sweep_deg))

    asc_start_pt = seg.end_mm if need_reverse else seg.start_mm
    asc_end_pt = seg.start_mm if need_reverse else seg.end_mm
    emit_line(asc_start_pt, to_world_ty(tb0, sigma))
    tb_actual_end = _append_local_single_trace_bump(
        pair_cand,
        sigma,
        s_bump,
        tb0,
        nominal_w,
        style,
        b_amp,
        arm_gap_mm,
        b_count,
        arc_angle_deg,
        emit_line,
        emit_arc,
    )
    emit_line(to_world_ty(tb_actual_end, sigma), asc_end_pt)

    if need_reverse:
        ordered_prims = [
            (kind, pb, pa, -sweep if kind == "arc" else 0.0)
            for kind, pa, pb, sweep in reversed(ordered_prims)
        ]

    lines_mm: list[list[float]] = []
    arcs_mm: list[list[float]] = []
    for kind, pa, pb, sweep in ordered_prims:
        if kind == "line":
            lines_mm.append([pa[0], pa[1], pb[0], pb[1], nominal_w])
        else:
            arcs_mm.append([pa[0], pa[1], pb[0], pb[1], sweep, nominal_w])

    seg_len = mp._chord_length(seg)
    return _BuiltMeander(
        lines_mm=lines_mm,
        arcs_mm=arcs_mm,
        delta_length_mm=0.0,
        new_length_mm=seg_len,
        amplitude_mm=b_amp,
        spacing_mm=arm_gap_mm,
        bumps=b_count,
        arc_angle_deg=arc_angle_deg,
        side=s_bump,
        center_mm=to_world_ty(tb0 + 0.5 * b_span, sigma + 0.5 * float(s_bump) * b_amp),
    )


def _build_coupled_leg_meander(
    pair_cand: _CoupledPairCandidate,
    *,
    is_pos: bool,
    style: MeanderStyle,
    topology: Literal["single_sided", "bidirectional"],
    s0: int,
    t_c0: float,
    r_c: float,
    n_waves: int,
    riser_h: float,
    alpha_rad: float,
    amp_c: float,
    arm_gap_mm: float,
    pitch_eff_45: float,
    arc_angle_deg: float,
    crest_extension: float = 0.0,
    inline_skew_bump: tuple[float, float, float, int, int] | None = None,
    inter_flat: float = 0.0,
) -> _BuiltMeander | None:
    """Build exact `_BuiltMeander` for one leg (`pos_net` or `neg_net`) of a coupled pair."""
    seg = pair_cand.seg_p if is_pos else pair_cand.seg_n
    sigma = pair_cand.sigma_p if is_pos else pair_cand.sigma_n
    t_lo = pair_cand.p_t0 if is_pos else pair_cand.n_t0
    t_hi = pair_cand.p_t1 if is_pos else pair_cand.n_t1
    need_reverse = (not is_pos) and pair_cand.n_reversed
    nominal_w = pair_cand.nominal_w
    half_p = 0.5 * pair_cand.pitch_mm
    min_lead = max(_MIN_LEAD_MM, 0.5 * nominal_w)

    def to_world_ty(t_val: float, y_val: float) -> Point2D:
        return (
            pair_cand.origin_c[0] + t_val * pair_cand.ux + y_val * pair_cand.nx,
            pair_cand.origin_c[1] + t_val * pair_cand.uy + y_val * pair_cand.ny,
        )

    ordered_prims: list[tuple[str, Point2D, Point2D, float]] = []

    def emit_line(a: Point2D, b: Point2D) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            ordered_prims.append(("line", a, b, 0.0))

    def emit_arc(a: Point2D, b: Point2D, sweep_deg: float) -> None:
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-7:
            ordered_prims.append(("arc", a, b, sweep_deg))

    # Build coupled serpentine sub-chain and retrieve exact [tc_start_leg, tc_end_leg]
    coupled_prims: list[tuple[str, Point2D, Point2D, float]] = []
    if style == "arc":
        c_prims, c_span = _build_coupled_arc_centerline(
            topology, s0, t_c0, r_c, n_waves, riser_h, alpha_rad, inter_flat=inter_flat
        )
        tc_start_leg = t_c0
        tc_end_leg = t_c0 + c_span
        for kind, pa, pb, sweep, ta, tb in c_prims:
            na = (-ta[1], ta[0])
            nb = (-tb[1], tb[0])
            wa = to_world_ty(pa[0] + sigma * na[0], pa[1] + sigma * na[1])
            wb = to_world_ty(pb[0] + sigma * nb[0], pb[1] + sigma * nb[1])
            is_crest = math.isclose(abs(sweep), 2 * math.degrees(alpha_rad), abs_tol=1e-5)
            if crest_extension and sweep * sigma < 0 and is_crest:
                # Slide both endpoints along their tangents. The arc loses
                # 2*alpha*extension*cot(alpha) in length, with no change in sweep.
                a1 = (
                    wa[0] + crest_extension * (ta[0] * pair_cand.ux + ta[1] * pair_cand.nx),
                    wa[1] + crest_extension * (ta[0] * pair_cand.uy + ta[1] * pair_cand.ny),
                )
                b1 = (
                    wb[0] - crest_extension * (tb[0] * pair_cand.ux + tb[1] * pair_cand.nx),
                    wb[1] - crest_extension * (tb[0] * pair_cand.uy + tb[1] * pair_cand.ny),
                )
                coupled_prims.extend(
                    [("line", wa, a1, 0.0), ("arc", a1, b1, sweep), ("line", b1, wb, 0.0)]
                )
            elif kind == "line":
                if math.hypot(wb[0] - wa[0], wb[1] - wa[1]) > 1.0e-7:
                    coupled_prims.append(("line", wa, wb, 0.0))
            else:
                if math.hypot(wb[0] - wa[0], wb[1] - wa[1]) > 1.0e-7:
                    coupled_prims.append(("arc", wa, wb, sweep))
    else:
        pts_45, c_span = _build_coupled_45deg_offset_vertices(
            topology, s0, t_c0, n_waves, amp_c, pitch_eff_45, half_p, sigma
        )
        if pts_45 is None or len(pts_45) < 2:
            return None
        tc_start_leg = pts_45[0][0]
        tc_end_leg = pts_45[-1][0]
        for pa, pb in zip(pts_45, pts_45[1:], strict=False):
            wa = to_world_ty(pa[0], pa[1])
            wb = to_world_ty(pb[0], pb[1])
            if math.hypot(wb[0] - wa[0], wb[1] - wa[1]) > 1.0e-7:
                coupled_prims.append(("line", wa, wb, 0.0))

    if tc_start_leg < t_lo + min_lead - _EPS or tc_end_leg > t_hi - min_lead + _EPS:
        return None

    # Assemble active intervals in ascending t: [("coupled", tc_start_leg, tc_end_leg)]
    # plus optional [("bump", tb_start, tb_end)] when this leg has an inline skew bump.
    intervals: list[tuple[str, float, float]] = [("coupled", tc_start_leg, tc_end_leg)]
    if inline_skew_bump is not None:
        tb_start, tb_end, _, _, _ = inline_skew_bump
        if tb_start < t_lo + min_lead - _EPS or tb_end > t_hi - min_lead + _EPS:
            return None
        intervals.append(("bump", tb_start, tb_end))
        intervals.sort(key=lambda item: item[1])
        if intervals[0][2] > intervals[1][1] - min_lead + _EPS:
            return None

    asc_start_pt = seg.end_mm if need_reverse else seg.start_mm
    asc_end_pt = seg.start_mm if need_reverse else seg.end_mm

    cur_pt = asc_start_pt
    for iv_kind, _, _ in intervals:
        if iv_kind == "coupled":
            iv_entry_pt = coupled_prims[0][1]
            emit_line(cur_pt, iv_entry_pt)
            for primitive in coupled_prims:
                # Tangent extensions are collinear with adjoining risers.
                if crest_extension and primitive[0] == "line" and ordered_prims[-1][0] == "line":
                    ordered_prims[-1] = ("line", ordered_prims[-1][1], primitive[2], 0.0)
                else:
                    ordered_prims.append(primitive)
            cur_pt = coupled_prims[-1][2]
        else:
            assert inline_skew_bump is not None
            tb0, _, b_amp, b_count, s_bump = inline_skew_bump
            iv_entry_pt = to_world_ty(tb0, sigma)
            emit_line(cur_pt, iv_entry_pt)
            tb_actual_end = _append_local_single_trace_bump(
                pair_cand,
                sigma,
                s_bump,
                tb0,
                nominal_w,
                style,
                b_amp,
                arm_gap_mm,
                b_count,
                arc_angle_deg,
                emit_line,
                emit_arc,
            )
            cur_pt = to_world_ty(tb_actual_end, sigma)

    emit_line(cur_pt, asc_end_pt)

    if need_reverse:
        ordered_prims = [
            (kind, pb, pa, -sweep if kind == "arc" else 0.0)
            for kind, pa, pb, sweep in reversed(ordered_prims)
        ]

    lines_mm: list[list[float]] = []
    arcs_mm: list[list[float]] = []
    for kind, pa, pb, sweep in ordered_prims:
        if kind == "line":
            lines_mm.append([pa[0], pa[1], pb[0], pb[1], nominal_w])
        else:
            arcs_mm.append([pa[0], pa[1], pb[0], pb[1], sweep, nominal_w])

    seg_len = mp._chord_length(seg)
    new_len = sum(math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in lines_mm) + sum(
        mp._exact_arc_length(a[0], a[1], a[2], a[3], a[4]) for a in arcs_mm
    )
    mid_y = (0.5 * float(s0) * amp_c) if topology == "single_sided" else 0.0
    center_pt = to_world_ty(t_c0 + 0.5 * c_span, mid_y)
    rep_angle = (
        45.0
        if style == "45deg"
        else (180.0 if alpha_rad >= 0.5 * math.pi - 1.0e-7 else round(math.degrees(alpha_rad), 4))
    )
    return _BuiltMeander(
        lines_mm=lines_mm,
        arcs_mm=arcs_mm,
        delta_length_mm=new_len - seg_len,
        new_length_mm=new_len,
        amplitude_mm=amp_c + crest_extension * math.tan(alpha_rad / 2),
        spacing_mm=arm_gap_mm,
        bumps=n_waves,
        arc_angle_deg=rep_angle,
        side=s0,
        center_mm=center_pt,
    )


def _make_partner_filtered_board(
    board: BoardGeometry,
    keep_idx: int,
    partner_net: str,
) -> tuple[BoardGeometry, Scene, int]:
    """Build a board/scene excluding `partner_net` copper so coupled legs don't self-block."""
    new_traces: list[TraceSegment] = []
    mapped_idx = -1
    for idx, tr in enumerate(board.traces):
        if tr.net == partner_net:
            continue
        if idx == keep_idx:
            mapped_idx = len(new_traces)
        new_traces.append(tr)
    filtered = replace(
        board,
        traces=new_traces,
        vias=[v for v in board.vias if v.net != partner_net],
        pads=[p for p in board.pads if p.net != partner_net],
    )
    return filtered, mp._meander_corridor_scene(filtered), mapped_idx


def _check_partner_copper_clear_for_excursion(
    board: BoardGeometry,
    pair_cand: _CoupledPairCandidate,
    *,
    is_pos: bool,
    bump_geom: BaseGeometry,
    scene_limits: Any,
    config: MeanderConfig,
) -> tuple[bool, str]:
    """Check one leg's meander excursion against partner-net traces, vias, and pads."""
    partner_net = pair_cand.seg_n.net if is_pos else pair_cand.seg_p.net
    partner_seg = pair_cand.seg_n if is_pos else pair_cand.seg_p
    own_seg = pair_cand.seg_p if is_pos else pair_cand.seg_n
    partner_eps = (partner_seg.start_mm, partner_seg.end_mm)
    orig_own_line = LineString((own_seg.start_mm, own_seg.end_mm))

    min_cross_gap = min(pair_cand.gap_mm, scene_limits.copper) - 1.0e-3
    min_pad_return_gap = max(_RETURN_GND_PAD_RATIO * pair_cand.nominal_w, _RETURN_GND_PAD_MIN_MM)
    half_w = 0.5 * pair_cand.nominal_w

    for idx_tr, tr in enumerate(board.traces):
        if tr.layer != pair_cand.layer or tr.net != partner_net:
            continue
        if idx_tr in (pair_cand.idx_p, pair_cand.idx_n):
            continue
        if any(
            math.dist(ep, op) <= max(pair_cand.nominal_w, 0.05)
            for ep in partner_eps
            for op in (tr.start_mm, tr.end_mm)
        ):
            continue
        gap = bump_geom.distance(LineString((tr.start_mm, tr.end_mm))) - 0.5 * tr.width_mm - half_w
        if gap < min_cross_gap:
            return False, "partner_net_clearance"

    for v in board.vias:
        if v.net != partner_net or not mp._via_spans_layer(board, v, pair_cand.layer):
            continue
        vpt = Point(v.x_mm, v.y_mm)
        vrad = 0.5 * v.pad_mm
        if bump_geom.distance(vpt) - vrad - half_w < min_cross_gap:
            return False, "partner_via_clearance"

    for pad in board.pads:
        if (
            pad.is_placeholder
            or pad.net != partner_net
            or pad.width_mm <= 0.0
            or pad.height_mm <= 0.0
        ):
            continue
        on_layer = (pad.plated and pad.drill_mm > 0.0) or _on_layer(pair_cand.layer, pad.layer)
        if not on_layer:
            continue
        pad_pt = Point(pad.x_mm, pad.y_mm)
        pad_rad = 0.5 * math.hypot(pad.width_mm, pad.height_mm)
        req_hard = min_cross_gap
        if pad.drill_mm > 0.0:
            req_hard = max(req_hard, scene_limits.hole + config.clearance_margin_mm)
        req_upper = max(req_hard, min_pad_return_gap)
        if bump_geom.distance(pad_pt) - pad_rad - half_w > req_upper + 1.0e-6:
            continue
        pshape = pad_shape(pad)
        gap = bump_geom.distance(pshape) - half_w
        if gap < min_cross_gap - 1.0e-9:
            return False, "partner_pad_clearance"
        is_endpoint_pad = any(
            math.dist(ep, (pad.x_mm, pad.y_mm)) <= pad_rad + max(pair_cand.nominal_w, 0.1)
            for ep in partner_eps
        )
        orig_gap = orig_own_line.distance(pshape) - half_w
        if (
            pad.drill_mm > 0.0
            and gap < req_hard - 1.0e-9
            and (not is_endpoint_pad or gap < orig_gap - 1.0e-9)
        ):
            return False, "partner_pad_clearance"
        if (not is_endpoint_pad or orig_gap >= min_pad_return_gap - 1.0e-6) and (
            gap < min_pad_return_gap - 1.0e-9
        ):
            return False, "partner_pad_clearance"
        if is_endpoint_pad and gap < min_pad_return_gap - 1.0e-9 and gap < orig_gap - 1.0e-9:
            return False, "partner_pad_clearance"

    return True, "ok"


def _check_coupled_pair_clear(
    board: BoardGeometry,
    pair_cand: _CoupledPairCandidate,
    built_p: _BuiltMeander,
    built_n: _BuiltMeander,
    board_for_p: BoardGeometry,
    scene_for_p: Scene,
    mapped_idx_p: int,
    board_for_n: BoardGeometry,
    scene_for_n: Scene,
    mapped_idx_n: int,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    enforce_avoid_nodes: bool = True,
) -> tuple[bool, str]:
    """Verify full corridor clearance, keepouts, return-ground pad buffer, and constant P/N gap."""
    eff_segs = mp._effective_patch_arc_segments(config, (*built_p.arcs_mm, *built_n.arcs_mm))
    cfg_check = (
        replace(config, arc_segments=eff_segs) if eff_segs != config.arc_segments else config
    )

    # Discretize each leg ONCE (1 polyline per arc) and reuse across all checks.
    geom_p, bump_p = mp._meander_geometries_pair(pair_cand.seg_p, built_p, eff_segs)
    ok_p, why_p = mp._check_meander_clear(
        scene_for_p,
        board_for_p,
        mapped_idx_p,
        pair_cand.seg_p,
        pair_cand.nominal_w,
        built_p,
        cfg_check,
        si_keepouts,
        enforce_avoid_nodes=enforce_avoid_nodes,
        precomputed_geom=geom_p,
        precomputed_bump_geom=bump_p,
    )
    if not ok_p:
        return False, why_p

    geom_n, bump_n = mp._meander_geometries_pair(pair_cand.seg_n, built_n, eff_segs)
    ok_n, why_n = mp._check_meander_clear(
        scene_for_n,
        board_for_n,
        mapped_idx_n,
        pair_cand.seg_n,
        pair_cand.nominal_w,
        built_n,
        cfg_check,
        si_keepouts,
        enforce_avoid_nodes=enforce_avoid_nodes,
        precomputed_geom=geom_n,
        precomputed_bump_geom=bump_n,
    )
    if not ok_n:
        return False, why_n

    # Mutual P <-> N clearance: prevent any crossing or gap pinching below nominal pair gap G.
    min_pn_center_dist = (
        pair_cand.nominal_w + pair_cand.gap_mm - max(0.012, 0.05 * pair_cand.gap_mm)
    )
    if geom_p.distance(geom_n) < min_pn_center_dist - 1.0e-9:
        return False, "intra_pair_gap_pinch"

    # Cross-check excursions against non-coupled segments, vias, AND pads of partner net.
    ok_cp, why_cp = _check_partner_copper_clear_for_excursion(
        board,
        pair_cand,
        is_pos=True,
        bump_geom=bump_p,
        scene_limits=scene_for_p.limits,
        config=cfg_check,
    )
    if not ok_cp:
        return False, why_cp

    ok_cn, why_cn = _check_partner_copper_clear_for_excursion(
        board,
        pair_cand,
        is_pos=False,
        bump_geom=bump_n,
        scene_limits=scene_for_n.limits,
        config=cfg_check,
    )
    if not ok_cn:
        return False, why_cn

    return True, "ok"


def _corridor_side_clearance_order(
    scene_for_p: Scene,
    pair_cand: _CoupledPairCandidate,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    board: BoardGeometry | None = None,
) -> tuple[int, int]:
    """Return `(clearer_side, other_side)` in `{+1, -1}` probing obstacle slack beside the pair."""
    half_p = 0.5 * pair_cand.pitch_mm
    probe_depth = 2.6
    ov_len = pair_cand.ov_t1 - pair_cand.ov_t0
    t_a = pair_cand.ov_t0 + 0.1 * ov_len
    t_b = pair_cand.ov_t1 - 0.1 * ov_len
    partner_nets = (pair_cand.seg_p.net, pair_cand.seg_n.net)
    seg_eps = (
        pair_cand.seg_p.start_mm,
        pair_cand.seg_p.end_mm,
        pair_cand.seg_n.start_mm,
        pair_cand.seg_n.end_mm,
    )

    def _side_score(s_dir: int) -> float:
        y_probe = float(s_dir) * (half_p + 0.5 * probe_depth)
        pa = (
            pair_cand.origin_c[0] + t_a * pair_cand.ux + y_probe * pair_cand.nx,
            pair_cand.origin_c[1] + t_a * pair_cand.uy + y_probe * pair_cand.ny,
        )
        pb = (
            pair_cand.origin_c[0] + t_b * pair_cand.ux + y_probe * pair_cand.nx,
            pair_cand.origin_c[1] + t_b * pair_cand.uy + y_probe * pair_cand.ny,
        )
        probe_line = LineString((pa, pb))
        win = scene_for_p.window(
            pair_cand.seg_p.net, pair_cand.layer, probe_line, probe_depth + 1.0
        )
        slack, _ = win.slack(probe_line, probe_depth)
        for kx, ky, kr in config.extra_keepouts_mm:
            if math.isfinite(kx) and math.isfinite(ky) and math.isfinite(kr):
                ko_slack = probe_line.distance(Point(kx, ky)) - max(kr, 0.0) - 0.5 * probe_depth
                slack = min(slack, ko_slack)
        for kz in si_keepouts:
            if kz.layer is not None and kz.layer != pair_cand.layer:
                continue
            if pair_cand.seg_p.net in kz.exempt_nets:
                continue
            slack = min(slack, probe_line.distance(kz.geometry) - 0.5 * probe_depth)
        if board is not None:
            for pad in board.pads:
                if (
                    pad.is_placeholder
                    or pad.net not in partner_nets
                    or pad.width_mm <= 0.0
                    or pad.height_mm <= 0.0
                ):
                    continue
                on_ly = (pad.plated and pad.drill_mm > 0.0) or _on_layer(pair_cand.layer, pad.layer)
                if not on_ly:
                    continue
                pad_rad = 0.5 * math.hypot(pad.width_mm, pad.height_mm)
                if any(
                    math.dist(ep, (pad.x_mm, pad.y_mm)) <= pad_rad + max(pair_cand.nominal_w, 0.1)
                    for ep in seg_eps
                ):
                    continue
                pad_slack = probe_line.distance(pad_shape(pad)) - 0.5 * probe_depth
                slack = min(slack, pad_slack)
        return slack

    s_pos = _side_score(1)
    s_neg = _side_score(-1)
    if s_neg > s_pos + 1.0e-4:
        return (-1, 1)
    return (1, -1)


def _coupled_wave_candidates_with_reason(
    style: MeanderStyle,
    topology: Literal["single_sided", "bidirectional"],
    target_delta_mm: float,
    usable_span_mm: float,
    r_c: float,
    pitch_eff_45: float,
    half_p: float,
    config: MeanderConfig,
) -> tuple[list[tuple[int, float, float, float, float, float]], str]:
    """Return `(candidates, fail_reason)` where each candidate is
    `(n_waves, riser_h, alpha_rad, amp_c, total_span, inter_flat)`.
    """
    if usable_span_mm <= 0.1:
        return [], "segment_too_short_for_coupled_wave"

    n_min = 2 if topology == "bidirectional" else 1

    if style == "arc":
        corner_deg, _ = mp._effective_arc_corner_deg(config.arc_angle_deg)
        alpha_max = math.radians(corner_deg)
        sin_max = math.sin(alpha_max)
        cos_max = math.cos(alpha_max)
        omc_max = 1.0 - cos_max

        delta_1_min = 4.0 * r_c * (alpha_max - sin_max)
        span_1_min = 4.0 * r_c * sin_max
        amp_1_min = 2.0 * r_c * omc_max

        full_cands: list[tuple[int, float, float, float, float, float]] = []
        reduced_cands: list[tuple[int, float, float, float, float, float]] = []
        saw_below_min_amp = False
        saw_above_max_amp = False
        saw_span_too_long = False

        # A direct crossing replaces two alpha turns with a straight of
        # length 2*r*tan(alpha/2). Only the excess over its projection adds length.
        direct = topology == "bidirectional"

        def crossing_delta(n: int, angle: float) -> float:
            return (
                2
                * r_c
                * (
                    (n + 1) * (angle - math.sin(angle))
                    + (n - 1) * math.tan(angle / 2) * (1 - math.cos(angle))
                )
            )

        for n_w in range(n_min, 65):
            knee = crossing_delta(n_w, alpha_max) if direct else n_w * delta_1_min
            if knee > target_delta_mm + 1e-7:
                break
            h_val = max(0.0, (target_delta_mm - knee) / (2 * n_w * omc_max))
            amp_c = amp_1_min + h_val * sin_max
            w_span = span_1_min + 2 * h_val * cos_max
            inter_flat = 0.0
            if direct:
                span_n = 2 * (n_w + 1) * r_c * sin_max + 2 * cos_max * (
                    n_w * h_val + (n_w - 1) * r_c * math.tan(alpha_max / 2)
                )
            else:
                if n_w >= 2 and h_val > 1e-7 and sin_max > 1e-6:
                    inter_flat = max(0.0, 2 * r_c / sin_max - w_span)
                span_n = n_w * w_span + (n_w - 1) * inter_flat
            if span_n > usable_span_mm + _EPS:
                saw_span_too_long = True
                continue
            if amp_c < config.min_amplitude_mm - _EPS:
                saw_below_min_amp = True
                continue
            if config.max_amplitude_mm is not None and amp_c > config.max_amplitude_mm + _EPS:
                saw_above_max_amp = True
                continue
            full_cands.append((n_w, h_val, alpha_max, amp_c, span_n, inter_flat))

        # 2) Multi-wave reduced-angle (`0 < alpha < alpha_max`, `riser_h = 0`) candidates.
        # Unlocks `max_amplitude_mm < 2*r_c`, tight multi-pair corridors, and sub-knee deltas.
        raw_reduced: list[tuple[int, float, float, float, float, float]] = []
        for n_w in range(n_min, 65):
            if direct:
                if crossing_delta(n_w, alpha_max) <= target_delta_mm + 1e-7:
                    continue
                lo, hi = 0.0, alpha_max
                for _ in range(36):
                    mid = (lo + hi) / 2
                    if crossing_delta(n_w, mid) < target_delta_mm:
                        lo = mid
                    else:
                        hi = mid
                alpha = (lo + hi) / 2
            else:
                if n_w * delta_1_min <= target_delta_mm:
                    continue
                alpha = _solve_reduced_arc_alpha(target_delta_mm / (4 * n_w * r_c))
            if alpha <= 1.0e-5 or alpha >= alpha_max - 1.0e-7:
                continue
            amp_c = 2.0 * r_c * (1.0 - math.cos(alpha))
            span_n = 4.0 * n_w * r_c * math.sin(alpha)
            if direct:
                span_n = (
                    2
                    * r_c
                    * (
                        (n_w + 1) * math.sin(alpha)
                        + (n_w - 1) * math.tan(alpha / 2) * math.cos(alpha)
                    )
                )
            if span_n > usable_span_mm + _EPS:
                saw_span_too_long = True
                break
            if amp_c < config.min_amplitude_mm - _EPS:
                saw_below_min_amp = True
                # Only relax `min_amplitude_mm` on `n_w == 1` when `target_delta` itself requires it
                # (never relax on `n_w >= 2` or in `bidirectional` mode).
                if (
                    n_w == 1
                    and not full_cands
                    and amp_c >= 0.015
                    and (config.max_amplitude_mm is None or amp_c <= config.max_amplitude_mm + _EPS)
                ):
                    raw_reduced.append((1, 0.0, alpha, amp_c, span_n, 0.0))
                break
            if config.max_amplitude_mm is not None and amp_c > config.max_amplitude_mm + _EPS:
                saw_above_max_amp = True
                continue
            raw_reduced.append((n_w, 0.0, alpha, amp_c, span_n, 0.0))

        # Subsample large reduced-angle ranges cleanly so corridor search stays fast while
        # covering the full amplitude spectrum down to the shallowest legal wave.
        if len(raw_reduced) > 16:
            head = raw_reduced[:8]
            tail = raw_reduced[8:]
            step = max(1, len(tail) // 7)
            sampled = [tail[i] for i in range(0, len(tail), step)]
            if tail[-1] not in sampled:
                sampled.append(tail[-1])
            reduced_cands = [*head, *sampled]
        else:
            reduced_cands = raw_reduced

        if config.preferred_amplitude_mm is not None:
            pref_a = float(config.preferred_amplitude_mm)
            combined = [*full_cands, *reduced_cands]
            combined.sort(key=lambda item: (abs(item[3] - pref_a), item[0]))
            out = combined
        else:
            if len(full_cands) > 1:
                ideal_amp = max(1.55, 2.50 * r_c, config.min_amplitude_mm)
                if config.max_amplitude_mm is not None:
                    ideal_amp = min(ideal_amp, float(config.max_amplitude_mm))
                full_cands.sort(key=lambda item: (abs(item[3] - ideal_amp), item[0]))
            # Keep full-angle candidates ahead of reduced-angle so open-space waveforms stay crisp.
            out = [*full_cands, *reduced_cands]

        if out:
            return out, "ok"
        if saw_below_min_amp and not saw_above_max_amp:
            return [], "delta_below_min_amplitude"
        if saw_above_max_amp and not saw_span_too_long:
            return [], "amplitude_exceeds_max_amplitude"
        return [], "segment_too_short_for_coupled_wave"

    # style == "45deg"
    min_c = half_p * (math.sqrt(2.0) - 1.0) + 0.08
    min_amp_45 = max(config.min_amplitude_mm, min_c)
    max_n45 = max(n_min, min(32, int(usable_span_mm // max(pitch_eff_45, 0.2)) + 1))
    out_45: list[tuple[int, float, float, float, float, float]] = []
    saw_below_min_45 = False
    saw_above_max_45 = False
    saw_span_45 = False

    for n_w in range(n_min, max_n45 + 1):
        delta_per = target_delta_mm / n_w
        amp45 = _coupled_miter45_amp_for_delta(delta_per, pitch_eff_45)
        if amp45 < min_amp_45 - _EPS:
            saw_below_min_45 = True
            break
        if config.max_amplitude_mm is not None and amp45 > config.max_amplitude_mm + _EPS:
            saw_above_max_45 = True
            continue
        c_v, _, _, w_span, _ = _coupled_miter45_wave_metrics(amp45, pitch_eff_45, half_p)
        is_trap = amp45 <= 0.70 * pitch_eff_45 + _EPS
        inter_f = max(
            pitch_eff_45 - (0.0 if is_trap else 2.0 * c_v),
            2.0 * half_p * (math.sqrt(2.0) - 1.0) + 0.18,
        )
        total_sp = n_w * w_span + (n_w - 1) * inter_f + 2.0 * half_p * math.tan(math.pi / 8.0)
        if total_sp > usable_span_mm + _EPS:
            saw_span_45 = True
            continue
        out_45.append((n_w, 0.0, 0.0, amp45, total_sp, 0.0))

    if len(out_45) > 1:
        if config.preferred_amplitude_mm is not None:
            pref_a = float(config.preferred_amplitude_mm)
            out_45.sort(key=lambda item: (abs(item[3] - pref_a), item[0]))
        else:
            ideal_45 = max(1.40, 1.45 * pitch_eff_45, config.min_amplitude_mm)
            if config.max_amplitude_mm is not None:
                ideal_45 = min(ideal_45, float(config.max_amplitude_mm))
            out_45.sort(key=lambda item: (abs(item[3] - ideal_45), item[0]))

    if out_45:
        return out_45, "ok"
    if saw_below_min_45 and not saw_above_max_45 and not saw_span_45:
        return [], "delta_below_min_amplitude"
    if saw_above_max_45 and not saw_span_45:
        return [], "amplitude_exceeds_max_amplitude"
    return [], "segment_too_short_for_coupled_wave"


def _coupled_wave_candidates(
    style: MeanderStyle,
    topology: Literal["single_sided", "bidirectional"],
    target_delta_mm: float,
    usable_span_mm: float,
    r_c: float,
    pitch_eff_45: float,
    half_p: float,
    config: MeanderConfig,
) -> list[tuple[int, float, float, float, float]]:
    """Return ordered `(n_waves, riser_h, alpha_rad, amp_c, total_span)` candidates."""
    cands, _ = _coupled_wave_candidates_with_reason(
        style,
        topology,
        target_delta_mm,
        usable_span_mm,
        r_c,
        pitch_eff_45,
        half_p,
        config,
    )
    return [(n_w, h_v, a_r, amp, sp) for n_w, h_v, a_r, amp, sp, _ in cands]


def _inline_skew_bump_specs(
    skew_delta_mm: float,
    nominal_w: float,
    arm_gap_mm: float,
    s_bump: int,
    config: MeanderConfig,
) -> list[tuple[float, float, int, int]]:
    """Return `(bump_span, bump_amp, bump_count, s_bump)` candidates for inline skew bump."""
    if skew_delta_mm <= config.length_tolerance_mm:
        return []
    pitch_arm = arm_gap_mm + nominal_w
    corner_deg, _ = mp._effective_arc_corner_deg(config.arc_angle_deg)
    specs: list[tuple[float, float, int, int]] = []
    for n_b in range(1, 17):
        d_per = skew_delta_mm / n_b
        if config.style == "arc":
            amp = mp._arc_amplitude_for_delta(d_per, pitch_arm, corner_deg)
            if amp < 0.015:
                break
            _, _, _, b_span, _ = mp._arc_bump_metrics(amp, pitch_arm, corner_deg)
            i_gap = mp._bump_gap_between("arc", amp, pitch_arm, corner_deg)
        else:
            amp = mp._miter45_amplitude_for_delta(d_per, pitch_arm)
            if amp < 0.015:
                break
            _, _, _, b_span, _ = mp._miter45_bump_metrics(amp, pitch_arm)
            i_gap = mp._bump_gap_between("45deg", amp, pitch_arm, corner_deg)
        if n_b > 1 and amp < config.min_amplitude_mm - _EPS:
            break
        if config.max_amplitude_mm is not None and amp > config.max_amplitude_mm + _EPS:
            continue
        tot_sp = n_b * b_span + (n_b - 1) * i_gap
        specs.append((tot_sp, amp, n_b, s_bump))

    if len(specs) > 1:
        ideal_b = (
            float(config.preferred_amplitude_mm)
            if config.preferred_amplitude_mm is not None
            else max(1.38, 1.42 * pitch_arm, config.min_amplitude_mm)
        )
        a_knee = (
            pitch_arm * (1.0 - math.cos(math.radians(corner_deg)))
            if config.style == "arc"
            else 0.70 * pitch_arm
        )
        specs.sort(
            key=lambda item: (
                1 if (item[2] > 1 and item[1] < a_knee - 1.0e-6) else 0,
                abs(item[1] - ideal_b),
                item[2],
            )
        )
    return specs


def _search_coupled_on_pair(
    board: BoardGeometry,
    pair_cand: _CoupledPairCandidate,
    base_delta_mm: float,
    inline_skew_delta_mm: float,
    shorter_is_p: bool,
    arm_gap_mm: float,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    enforce_avoid_nodes: bool = True,
) -> tuple[tuple[_BuiltMeander, _BuiltMeander] | None, str]:
    """Search concentric coupled serpentine (plus optional inline skew bump) on `pair_cand`."""
    board_for_p, scene_for_p, mapped_idx_p = _make_partner_filtered_board(
        board, pair_cand.idx_p, pair_cand.seg_n.net
    )
    board_for_n, scene_for_n, mapped_idx_n = _make_partner_filtered_board(
        board, pair_cand.idx_n, pair_cand.seg_p.net
    )
    if mapped_idx_p < 0 or mapped_idx_n < 0:
        return None, "coupled_segment_missing"

    nominal_w = pair_cand.nominal_w
    half_p = 0.5 * pair_cand.pitch_mm
    min_lead = max(_MIN_LEAD_MM, 0.5 * nominal_w)
    ov_len = pair_cand.ov_t1 - pair_cand.ov_t0
    usable_ov = ov_len - 2.0 * min_lead
    if usable_ov <= 0.2:
        return None, "segment_too_short"

    r_c = half_p + 0.5 * (nominal_w + arm_gap_mm) + 1.0e-4
    pitch_eff_45 = max(
        nominal_w + arm_gap_mm + pair_cand.pitch_mm,
        2.2 * pair_cand.pitch_mm + 0.35,
    )
    miter_pad = half_p * math.tan(math.pi / 8.0) if config.style == "45deg" else 0.0

    clearer_s, other_s = _corridor_side_clearance_order(
        scene_for_p, pair_cand, config, si_keepouts, board=board
    )
    if config.coupled_topology == "single_sided":
        if config.preferred_side is not None:
            ps = int(config.preferred_side)
            topo_modes: list[tuple[Literal["single_sided", "bidirectional"], int]] = [
                ("single_sided", ps),
                ("single_sided", -ps),
            ]
        else:
            topo_modes = [("single_sided", clearer_s), ("single_sided", other_s)]
    elif config.coupled_topology == "bidirectional":
        if config.preferred_side is not None:
            ps = int(config.preferred_side)
            topo_modes = [("bidirectional", ps), ("bidirectional", -ps)]
        else:
            topo_modes = [("bidirectional", clearer_s), ("bidirectional", other_s)]
    else:
        # coupled_topology == "auto"
        if config.preferred_side is not None:
            ps = int(config.preferred_side)
            topo_modes = [
                ("single_sided", ps),
                ("bidirectional", ps),
                ("single_sided", -ps),
                ("bidirectional", -ps),
            ]
        else:
            topo_modes = [
                ("bidirectional", clearer_s),
                ("bidirectional", other_s),
                ("single_sided", clearer_s),
                ("single_sided", other_s),
            ]

    sigma_short = pair_cand.sigma_p if shorter_is_p else pair_cand.sigma_n
    s_bump_away = 1 if sigma_short >= 0.0 else -1
    bump_specs = (
        _inline_skew_bump_specs(inline_skew_delta_mm, nominal_w, arm_gap_mm, s_bump_away, config)
        if inline_skew_delta_mm > config.length_tolerance_mm
        else []
    )

    ov_seg_proxy = TraceSegment(
        pair_cand.seg_p.net,
        pair_cand.layer,
        (
            pair_cand.origin_c[0] + pair_cand.ov_t0 * pair_cand.ux,
            pair_cand.origin_c[1] + pair_cand.ov_t0 * pair_cand.uy,
        ),
        (
            pair_cand.origin_c[0] + pair_cand.ov_t1 * pair_cand.ux,
            pair_cand.origin_c[1] + pair_cand.ov_t1 * pair_cand.uy,
        ),
        nominal_w,
    )
    centers = mp._ordered_center_fractions(ov_seg_proxy, config.avoid_nodes_mm)
    last_reason = "no_feasible_coupled_corridor"

    # Pre-compute pure-float circular keepouts for exact analytical apex fast-reject.
    half_w = 0.5 * nominal_w
    ko_fast = tuple(
        (kx, ky, (max(kr, 0.0) + half_w + config.clearance_margin_mm - 1.0e-6) ** 2)
        for kx, ky, kr in config.extra_keepouts_mm
        if math.isfinite(kx) and math.isfinite(ky) and math.isfinite(kr)
    )

    polygons = [
        shp.Polygon(k.exterior_mm)
        for k in board.keepouts
        if k.blocks_tracks and len(k.exterior_mm) >= 3 and _on_layer(pair_cand.layer, k.layer)
    ]
    for polygon in polygons:
        shp.prepare(polygon)

    def _wave_apex_hits_extra_keepout(
        topology: Literal["single_sided", "bidirectional"],
        s0: int,
        n_w: int,
        amp_c: float,
        c_span: float,
        inter_flat: float,
        t_c0: float,
        alpha_rad: float,
        rise: float = 0.0,
    ) -> bool:
        """Sound O(n_w * K) float check on outer/inner wave apices (points on centerline)."""
        if (not ko_fast and not polygons) or n_w <= 0:
            return False
        if topology == "bidirectional" and config.style == "arc":
            inset = r_c * math.tan(alpha_rad / 2)
            t_c0 += inset
            c_span -= 2 * inset
        w_sp = (c_span - max(0, n_w - 1) * inter_flat) / n_w
        y_outer = amp_c + half_p
        y_inner = amp_c - half_p
        ox, oy = pair_cand.origin_c
        ux, uy = pair_cand.ux, pair_cand.uy
        nx, ny = pair_cand.nx, pair_cand.ny
        for k in range(n_w):
            sk = float(s0 if (topology == "single_sided" or k % 2 == 0) else -s0)
            t_pk = t_c0 + k * (w_sp + inter_flat) + 0.5 * w_sp
            for y_mag in (y_outer + (rise if sk == s_bump_away else 0.0), y_inner):
                yv = sk * y_mag
                px = ox + t_pk * ux + yv * nx
                py = oy + t_pk * uy + yv * ny
                for polygon in polygons:
                    if shp.contains_xy(polygon, px, py):
                        return True
                for kx, ky, r2 in ko_fast:
                    dx = px - kx
                    dy = py - ky
                    if dx * dx + dy * dy < r2:
                        return True
        return False

    # Helper to test standalone inline skew bump clearance (cached) before building coupled waves.
    bump_cache: dict[tuple[float, float, int, int], tuple[bool, str]] = {}
    board_short = board_for_p if shorter_is_p else board_for_n
    scene_short = scene_for_p if shorter_is_p else scene_for_n
    mapped_short = mapped_idx_p if shorter_is_p else mapped_idx_n
    seg_short = pair_cand.seg_p if shorter_is_p else pair_cand.seg_n

    def _bump_only_clear(
        tb0: float, b_span: float, b_amp: float, b_count: int, s_bump: int
    ) -> tuple[bool, str]:
        key = (round(tb0, 3), round(b_amp, 4), b_count, s_bump)
        cached = bump_cache.get(key)
        if cached is not None:
            return cached
        if ko_fast:
            # Sound apex check for the inline bump midpoint before building geometry.
            t_mid = tb0 + 0.5 * b_span
            y_apex = sigma_short + float(s_bump) * b_amp
            px = pair_cand.origin_c[0] + t_mid * pair_cand.ux + y_apex * pair_cand.nx
            py = pair_cand.origin_c[1] + t_mid * pair_cand.uy + y_apex * pair_cand.ny
            for kx, ky, r2 in ko_fast:
                dx = px - kx
                dy = py - ky
                if dx * dx + dy * dy < r2:
                    res = (False, "extra_keepout")
                    bump_cache[key] = res
                    return res
        bump_built = _build_inline_bump_only_meander(
            pair_cand,
            is_pos=shorter_is_p,
            style=config.style,
            tb0=tb0,
            b_span=b_span,
            b_amp=b_amp,
            b_count=b_count,
            s_bump=s_bump,
            arm_gap_mm=arm_gap_mm,
            arc_angle_deg=config.arc_angle_deg,
        )
        if bump_built is None:
            res = (False, "skew_bump_out_of_bounds")
            bump_cache[key] = res
            return res
        eff_b_segs = mp._effective_patch_arc_segments(config, bump_built.arcs_mm)
        geom_b, ex_b = mp._meander_geometries_pair(seg_short, bump_built, eff_b_segs)
        ok_b, why_b = mp._check_meander_clear(
            scene_short,
            board_short,
            mapped_short,
            seg_short,
            nominal_w,
            bump_built,
            config,
            si_keepouts,
            enforce_avoid_nodes=False,
            precomputed_geom=geom_b,
            precomputed_bump_geom=ex_b,
        )
        if ok_b:
            ok_b, why_b = _check_partner_copper_clear_for_excursion(
                board,
                pair_cand,
                is_pos=shorter_is_p,
                bump_geom=ex_b,
                scene_limits=scene_short.limits,
                config=config,
            )
        res = (ok_b, why_b)
        bump_cache[key] = res
        return res

    # Cache coupled-wave-only clearance across bump_specs / bridge_gaps to avoid redundant checks.
    wave_clear_cache: dict[tuple[str, int, int, float, float, float], tuple[bool, str]] = {}

    def _wave_only_clear(
        topology: Literal["single_sided", "bidirectional"],
        s0: int,
        n_w: int,
        h_val: float,
        alpha_rad: float,
        amp_c: float,
        c_span: float,
        inter_flat: float,
        t_c0: float,
    ) -> tuple[bool, str]:
        key = (topology, s0, n_w, round(h_val, 4), round(alpha_rad, 5), round(t_c0, 3))
        cached = wave_clear_cache.get(key)
        if cached is not None:
            return cached
        if _wave_apex_hits_extra_keepout(
            topology, s0, n_w, amp_c, c_span, inter_flat, t_c0, alpha_rad
        ):
            res = (False, "extra_keepout")
            wave_clear_cache[key] = res
            return res
        bp = _build_coupled_leg_meander(
            pair_cand,
            is_pos=True,
            style=config.style,
            topology=topology,
            s0=s0,
            t_c0=t_c0,
            r_c=r_c,
            n_waves=n_w,
            riser_h=h_val,
            alpha_rad=alpha_rad,
            amp_c=amp_c,
            arm_gap_mm=arm_gap_mm,
            pitch_eff_45=pitch_eff_45,
            arc_angle_deg=config.arc_angle_deg,
            inter_flat=inter_flat,
        )
        bn = _build_coupled_leg_meander(
            pair_cand,
            is_pos=False,
            style=config.style,
            topology=topology,
            s0=s0,
            t_c0=t_c0,
            r_c=r_c,
            n_waves=n_w,
            riser_h=h_val,
            alpha_rad=alpha_rad,
            amp_c=amp_c,
            arm_gap_mm=arm_gap_mm,
            pitch_eff_45=pitch_eff_45,
            arc_angle_deg=config.arc_angle_deg,
            inter_flat=inter_flat,
        )
        if bp is None or bn is None:
            res = (False, "coupled_wave_out_of_bounds")
            wave_clear_cache[key] = res
            return res
        res = _check_coupled_pair_clear(
            board,
            pair_cand,
            bp,
            bn,
            board_for_p,
            scene_for_p,
            mapped_idx_p,
            board_for_n,
            scene_for_n,
            mapped_idx_n,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_nodes,
        )
        wave_clear_cache[key] = res
        return res

    def try_wave(
        topology: Literal["single_sided", "bidirectional"], s0: int, fuse: bool
    ) -> tuple[_BuiltMeander, _BuiltMeander] | None:
        nonlocal last_reason
        wave_cands, cand_reason = _coupled_wave_candidates_with_reason(
            config.style,
            topology,
            base_delta_mm,
            usable_ov,
            r_c,
            pitch_eff_45,
            half_p,
            config,
        )
        if not wave_cands:
            last_reason = cand_reason
            return None
        for n_w, h_val, alpha_rad, amp_c, c_span, inter_flat in wave_cands:
            free_span = usable_ov - c_span
            if free_span < -_EPS:
                continue
            free_span = max(0.0, free_span)
            extension = rise = 0.0
            if fuse:
                # Only outward-facing crests can grow without pinching the gap.
                count = (
                    (n_w + int(s0 == s_bump_away)) // 2
                    if topology == "bidirectional"
                    else (n_w if s0 == s_bump_away else 0)
                )
                if not count:
                    continue
                cot = 1 / math.tan(alpha_rad)
                extension = inline_skew_delta_mm / (2 * count * (1 - alpha_rad * cot))
                rise = extension * math.tan(alpha_rad / 2)
                # Preserve the nominal inner bend radius and limit local
                # gap growth to the default 50% SI allowance.
                if extension * cot > 2 * half_p or rise > 0.5 * pair_cand.gap_mm:
                    continue
                if (
                    config.max_amplitude_mm is not None
                    and amp_c + rise > config.max_amplitude_mm + _EPS
                ):
                    continue
            for cf in centers:
                t_c0 = pair_cand.ov_t0 + min_lead + miter_pad + cf * free_span
                if _wave_apex_hits_extra_keepout(
                    topology, s0, n_w, amp_c, c_span, inter_flat, t_c0, alpha_rad, rise
                ):
                    last_reason = "extra_keepout"
                    continue
                built_p = _build_coupled_leg_meander(
                    pair_cand,
                    is_pos=True,
                    crest_extension=extension if shorter_is_p else 0.0,
                    style=config.style,
                    topology=topology,
                    s0=s0,
                    t_c0=t_c0,
                    r_c=r_c,
                    n_waves=n_w,
                    riser_h=h_val,
                    alpha_rad=alpha_rad,
                    amp_c=amp_c,
                    arm_gap_mm=arm_gap_mm,
                    pitch_eff_45=pitch_eff_45,
                    arc_angle_deg=config.arc_angle_deg,
                    inter_flat=inter_flat,
                )
                built_n = _build_coupled_leg_meander(
                    pair_cand,
                    is_pos=False,
                    crest_extension=extension if not shorter_is_p else 0.0,
                    style=config.style,
                    topology=topology,
                    s0=s0,
                    t_c0=t_c0,
                    r_c=r_c,
                    n_waves=n_w,
                    riser_h=h_val,
                    alpha_rad=alpha_rad,
                    amp_c=amp_c,
                    arm_gap_mm=arm_gap_mm,
                    pitch_eff_45=pitch_eff_45,
                    arc_angle_deg=config.arc_angle_deg,
                    inter_flat=inter_flat,
                )
                if built_p is None or built_n is None:
                    continue
                ok, why = _check_coupled_pair_clear(
                    board,
                    pair_cand,
                    built_p,
                    built_n,
                    board_for_p,
                    scene_for_p,
                    mapped_idx_p,
                    board_for_n,
                    scene_for_n,
                    mapped_idx_n,
                    config,
                    si_keepouts,
                    enforce_avoid_nodes=enforce_avoid_nodes,
                )
                if ok:
                    return built_p, built_n
                last_reason = why
        return None

    need_skew = inline_skew_delta_mm > config.length_tolerance_mm
    if not need_skew or config.style == "arc":
        # With substantial skew, using every crest on the shorter side
        # requires fewer bends than using alternate crests.
        order = topo_modes
        if (
            need_skew
            and inline_skew_delta_mm > pair_cand.gap_mm
            and config.coupled_topology == "auto"
            and config.preferred_side is None
        ):
            order = sorted(topo_modes, key=lambda item: item != ("single_sided", s_bump_away))
        for topology, s0 in order:
            hit = try_wave(topology, s0, need_skew)
            if hit is not None:
                return hit, "ok"
    if not need_skew:
        return None, last_reason
    if not bump_specs:
        return None, "skew_bump_infeasible"

    # Fast pre-check of inline bump specs: if `bump_specs` exists, pre-probe if each bump spec
    # can fit ANYWHERE along `[ov_t0, ov_t1]` before running the nested coupled-wave loop.
    feasible_bump_specs = bump_specs[:4]
    if feasible_bump_specs:
        filtered_bumps: list[tuple[float, float, int, int]] = []
        for b_span, b_amp, b_count, s_bump in feasible_bump_specs:
            b_free = usable_ov - b_span
            if b_free < -_EPS:
                last_reason = "segment_too_short_for_combined_coupled_wave"
                continue
            b_free = max(0.0, b_free)
            step = max(0.35, 0.4 * b_span)
            n_probes = max(1, min(40, int(math.ceil(b_free / step)) + 1))
            any_clear = False
            for pi in range(n_probes):
                frac = 0.5 if n_probes == 1 else (pi / (n_probes - 1))
                tb_probe = pair_cand.ov_t0 + min_lead + frac * b_free
                ok_pr, why_pr = _bump_only_clear(tb_probe, b_span, b_amp, b_count, s_bump)
                if ok_pr:
                    any_clear = True
                    break
                last_reason = why_pr
            if any_clear:
                filtered_bumps.append((b_span, b_amp, b_count, s_bump))
        if not filtered_bumps:
            return None, last_reason
        feasible_bump_specs = filtered_bumps

    for topology, s0 in topo_modes:
        # Wave-first combined inline skew bump + coupled serpentine search:
        # Validate each coupled wave placement ONCE per `(topology, s0)` instead of
        # multiplying across `bump_specs x bridge_gaps` when the wave corridor is blocked.
        min_b_span = min(bs[0] for bs in feasible_bump_specs)
        pref_bridge = max(1.2, pair_cand.pitch_mm + arm_gap_mm)
        min_bridge = max(0.55, pair_cand.pitch_mm + 0.5 * arm_gap_mm)
        max_rem_usable = usable_ov - min_b_span - min_bridge
        if max_rem_usable <= 0.2:
            last_reason = "segment_too_short_for_combined_coupled_wave"
            continue
        wave_cands, cand_reason = _coupled_wave_candidates_with_reason(
            config.style,
            topology,
            base_delta_mm,
            max_rem_usable,
            r_c,
            pitch_eff_45,
            half_p,
            config,
        )
        if not wave_cands:
            last_reason = (
                cand_reason
                if cand_reason != "segment_too_short_for_coupled_wave"
                else "segment_too_short_for_combined_coupled_wave"
            )
            continue

        t_base_lo = pair_cand.ov_t0 + min_lead
        t_base_hi = pair_cand.ov_t1 - min_lead
        for n_w, h_val, alpha_rad, amp_c, c_span, inter_flat in wave_cands:
            # Generate deduplicated candidate wave start positions `t_c0` leaving enough room
            # on the left or right for at least the shortest feasible bump + `min_bridge`.
            raw_tc0s: list[float] = []
            # Room on left (bump_first=True)
            lo_r = t_base_lo + min_b_span + min_bridge + miter_pad
            hi_r = t_base_hi - c_span + miter_pad
            if hi_r >= lo_r - _EPS:
                span_r = max(0.0, hi_r - lo_r)
                raw_tc0s.extend(lo_r + cf * span_r for cf in centers[:5])

            # Room on right (bump_first=False)
            lo_l = t_base_lo + miter_pad
            hi_l = t_base_hi - min_b_span - min_bridge - c_span + miter_pad
            if hi_l >= lo_l - _EPS:
                span_l = max(0.0, hi_l - lo_l)
                raw_tc0s.extend(lo_l + cf * span_l for cf in centers[:5])

            cand_tc0s: list[float] = []
            seen_tc0: set[int] = set()
            for val in raw_tc0s:
                k_tc = round(val * 20.0)
                if k_tc not in seen_tc0:
                    seen_tc0.add(k_tc)
                    cand_tc0s.append(val)

            for t_c0 in cand_tc0s:
                ok_w, why_w = _wave_only_clear(
                    topology,
                    s0,
                    n_w,
                    h_val,
                    alpha_rad,
                    amp_c,
                    c_span,
                    inter_flat,
                    t_c0,
                )
                if not ok_w:
                    last_reason = why_w
                    continue

                tc_raw_lo = t_c0 - miter_pad
                tc_raw_hi = tc_raw_lo + c_span
                for b_span, b_amp, b_count, s_bump in feasible_bump_specs:
                    for bridge_gap in (pref_bridge, min_bridge):
                        tb_cands: list[float] = []
                        left_hi = tc_raw_lo - bridge_gap - b_span
                        if left_hi >= t_base_lo - _EPS:
                            tb_cands.append(left_hi)
                            if left_hi - t_base_lo > 0.25:
                                tb_cands.append(0.5 * (t_base_lo + left_hi))
                                tb_cands.append(t_base_lo)
                        right_lo = tc_raw_hi + bridge_gap
                        right_hi = t_base_hi - b_span
                        if right_hi >= right_lo - _EPS:
                            tb_cands.append(right_lo)
                            if right_hi - right_lo > 0.25:
                                tb_cands.append(0.5 * (right_lo + right_hi))
                                tb_cands.append(right_hi)

                        for t_b0 in tb_cands:
                            ok_b, why_b = _bump_only_clear(t_b0, b_span, b_amp, b_count, s_bump)
                            if not ok_b:
                                last_reason = why_b
                                continue

                            inline_spec = (t_b0, t_b0 + b_span, b_amp, b_count, s_bump)
                            built_p = _build_coupled_leg_meander(
                                pair_cand,
                                is_pos=True,
                                style=config.style,
                                topology=topology,
                                s0=s0,
                                t_c0=t_c0,
                                r_c=r_c,
                                n_waves=n_w,
                                riser_h=h_val,
                                alpha_rad=alpha_rad,
                                amp_c=amp_c,
                                arm_gap_mm=arm_gap_mm,
                                pitch_eff_45=pitch_eff_45,
                                arc_angle_deg=config.arc_angle_deg,
                                inline_skew_bump=inline_spec if shorter_is_p else None,
                                inter_flat=inter_flat,
                            )
                            built_n = _build_coupled_leg_meander(
                                pair_cand,
                                is_pos=False,
                                style=config.style,
                                topology=topology,
                                s0=s0,
                                t_c0=t_c0,
                                r_c=r_c,
                                n_waves=n_w,
                                riser_h=h_val,
                                alpha_rad=alpha_rad,
                                amp_c=amp_c,
                                arm_gap_mm=arm_gap_mm,
                                pitch_eff_45=pitch_eff_45,
                                arc_angle_deg=config.arc_angle_deg,
                                inline_skew_bump=inline_spec if not shorter_is_p else None,
                                inter_flat=inter_flat,
                            )
                            if built_p is None or built_n is None:
                                continue
                            ok, why = _check_coupled_pair_clear(
                                board,
                                pair_cand,
                                built_p,
                                built_n,
                                board_for_p,
                                scene_for_p,
                                mapped_idx_p,
                                board_for_n,
                                scene_for_n,
                                mapped_idx_n,
                                config,
                                si_keepouts,
                                enforce_avoid_nodes=enforce_avoid_nodes,
                            )
                            if ok:
                                return (built_p, built_n), "ok"
                            last_reason = why

    return None, last_reason


def _emit_coupled_pair_patches(
    board: BoardGeometry,
    pair_cand: _CoupledPairCandidate,
    built_p: _BuiltMeander,
    built_n: _BuiltMeander,
    config: MeanderConfig,
    *,
    patch_prefix: str | None = None,
    span_meta: dict[str, Any] | None = None,
) -> tuple[list[AdditivePatch], list[MeanderEditSummary]]:
    """Build `MEANDER_TRACE` patches and `MeanderEditSummary` entries for `(pos_net, neg_net)`."""
    patches: list[AdditivePatch] = []
    summaries: list[MeanderEditSummary] = []
    for idx_seg, seg, built in (
        (pair_cand.idx_p, pair_cand.seg_p, built_p),
        (pair_cand.idx_n, pair_cand.seg_n, built_n),
    ):
        arc_3pt_mm, kicad_primitives = mp._build_arc_3pt_and_kicad_primitives(
            board, seg, pair_cand.nominal_w, built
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
        eff_arc_segs = mp._effective_patch_arc_segments(config, built.arcs_mm)
        patch_id = f"{patch_prefix}-{seg.net}-1" if patch_prefix else f"meander-{seg.net}-1"
        params: dict[str, Any] = {
            "meander_edits": [edit_payload],
            "style": config.style,
            "mode": config.mode,
            "coupled_topology": config.coupled_topology,
            "nominal_width_mm": pair_cand.nominal_w,
            "arc_segments": eff_arc_segs,
            "delta_length_mm": round(built.delta_length_mm, 6),
        }
        if span_meta:
            if span_meta.get("span_id"):
                params["span_id"] = str(span_meta["span_id"])
            if span_meta.get("role"):
                params["role"] = str(span_meta["role"])
            if "lock" in span_meta:
                params["lock"] = bool(span_meta["lock"])
        patches.append(
            AdditivePatch(
                patch_id=patch_id,
                kind=PatchKind.MEANDER_TRACE,
                net=seg.net,
                layer=seg.layer,
                params=params,
                rationale=(
                    f"Concentric coupled {config.style} serpentine on {seg.net} ({seg.layer}), "
                    f"width locked at {pair_cand.nominal_w:.4f} mm, "
                    f"gap {pair_cand.gap_mm:.4f} mm, +{built.delta_length_mm:.4f} mm."
                ),
                fallback_advice=(
                    "Corridor blocked coupled serpentine; widen local clearance "
                    "or specify coupled_topology='single_sided'."
                ),
            )
        )
        summaries.append(
            MeanderEditSummary(
                net=seg.net,
                layer=seg.layer,
                style=config.style,
                nominal_width_mm=pair_cand.nominal_w,
                original_length_mm=mp._chord_length(seg),
                new_length_mm=built.new_length_mm,
                delta_length_mm=built.delta_length_mm,
                amplitude_mm=built.amplitude_mm,
                spacing_mm=built.spacing_mm,
                bumps=built.bumps,
                arc_angle_deg=built.arc_angle_deg,
                side=built.side,
                segment_index=idx_seg,
                meander_center_mm=built.center_mm,
                arc_3pt_mm=tuple(arc_3pt_mm),
                kicad_primitives=kicad_primitives,
            )
        )
    return patches, summaries


def _try_coupled_with_gnd_via_relocation(
    board: BoardGeometry,
    pair_cand: _CoupledPairCandidate,
    base_delta_mm: float,
    inline_skew_delta_mm: float,
    shorter_is_p: bool,
    arm_gap_mm: float,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    standalone_via_indices: Sequence[int],
    via_patch_prefix: str,
    *,
    enforce_avoid_nodes: bool = True,
) -> tuple[list[AdditivePatch], tuple[_BuiltMeander, _BuiltMeander] | None, str]:
    """Relocate/delete 1..3 blocking standalone GND vias to unlock a coupled concentric corridor."""
    if not standalone_via_indices:
        return [], None, "no_standalone_gnd_vias"
    center_line = LineString(
        (
            (
                pair_cand.origin_c[0] + pair_cand.ov_t0 * pair_cand.ux,
                pair_cand.origin_c[1] + pair_cand.ov_t0 * pair_cand.uy,
            ),
            (
                pair_cand.origin_c[0] + pair_cand.ov_t1 * pair_cand.ux,
                pair_cand.origin_c[1] + pair_cand.ov_t1 * pair_cand.uy,
            ),
        )
    )
    max_reach = (
        (
            config.max_amplitude_mm
            if config.max_amplitude_mm is not None
            else min(6.5, max(3.0, base_delta_mm))
        )
        + pair_cand.pitch_mm
        + 1.5
    )

    nearby: list[tuple[float, int, Via]] = []
    for vi in standalone_via_indices:
        v = board.vias[vi]
        if mp._via_spans_layer(board, v, pair_cand.layer):
            d = center_line.distance(Point(v.x_mm, v.y_mm))
            if d <= max_reach:
                nearby.append((d, vi, v))
    if not nearby:
        return [], None, "no_nearby_gnd_vias"
    nearby.sort(key=lambda item: (item[0], item[1]))

    cand_sets: list[list[tuple[int, Via]]] = [[(vi, v) for _, vi, v in nearby]]
    if len(nearby) > 3:
        cand_sets.append([(vi, v) for _, vi, v in nearby[:3]])

    for cand_set in cand_sets:
        rm_ids = {vi for vi, _ in cand_set}
        board_free = replace(
            board, vias=[v for idx_v, v in enumerate(board.vias) if idx_v not in rm_ids]
        )
        free_res, _ = _search_coupled_on_pair(
            board_free,
            pair_cand,
            base_delta_mm,
            inline_skew_delta_mm,
            shorter_is_p,
            arm_gap_mm,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_nodes,
        )
        if free_res is None:
            continue
        built_p_free, built_n_free = free_res
        eff_segs = mp._effective_patch_arc_segments(
            config, (*built_p_free.arcs_mm, *built_n_free.arcs_mm)
        )
        union_geom = shp.union_all(
            [
                mp._meander_geometry(built_p_free, eff_segs),
                mp._meander_geometry(built_n_free, eff_segs),
            ]
        )
        scene_free = mp._meander_corridor_scene(board_free)
        min_drc = max(scene_free.limits.copper, scene_free.limits.hole) + config.clearance_margin_mm

        colliding: list[tuple[int, Via]] = []
        for vi, v in cand_set:
            gap = (
                union_geom.distance(Point(v.x_mm, v.y_mm))
                - 0.5 * pair_cand.nominal_w
                - 0.5 * v.pad_mm
            )
            if gap < min_drc + 0.02:
                colliding.append((vi, v))
        if not (1 <= len(colliding) <= 3):
            continue

        col_ids = {vi for vi, _ in colliding}
        board_col_free = replace(
            board, vias=[v for idx_v, v in enumerate(board.vias) if idx_v not in col_ids]
        )
        scene_col_free = mp._meander_corridor_scene(board_col_free)
        gnd_pours_cache: dict[str, dict[str, BaseGeometry]] = {}
        placed_spots: list[Point2D] = []
        via_patches: list[AdditivePatch] = []
        reloc_ok = True

        for k_idx, (_, v) in enumerate(colliding, start=1):
            if v.net not in gnd_pours_cache:
                gnd_pours_cache[v.net] = mp._gnd_pour_union_by_layer(board_col_free, v.net)
            decision = mp._find_gnd_via_relocation_or_delete(
                board_col_free,
                scene_col_free,
                v,
                union_geom,
                pair_cand.seg_p,
                pair_cand.nominal_w,
                built_p_free.side,
                built_p_free.amplitude_mm + 0.5 * pair_cand.pitch_mm,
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
                else (v.start_layer or pair_cand.layer)
            )
            rationale = (
                f"Relocate standalone {v.net} stitching via from "
                f"({v.x_mm:.3f}, {v.y_mm:.3f}) mm to ({to_pt[0]:.3f}, {to_pt[1]:.3f}) mm "
                "to clear coupled differential meander corridor."
                if action == "move" and to_pt is not None
                else f"Remove redundant standalone {v.net} stitching via at "
                f"({v.x_mm:.3f}, {v.y_mm:.3f}) mm (backed up by neighboring GND vias within 4 mm) "
                "to clear coupled differential meander corridor."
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

        board_after_vias, v_summary = apply_patches_to_geometry(board, via_patches)
        if v_summary.skipped_patches:
            continue
        verified, _ = _search_coupled_on_pair(
            board_after_vias,
            pair_cand,
            base_delta_mm,
            inline_skew_delta_mm,
            shorter_is_p,
            arm_gap_mm,
            config,
            si_keepouts,
            enforce_avoid_nodes=enforce_avoid_nodes,
        )
        if verified is not None:
            return via_patches, verified, "ok"

    return [], None, "gnd_via_relocation_blocked"


def _remap_summaries_to_original_board(
    orig_board: BoardGeometry,
    derived_board: BoardGeometry,
    summaries: Sequence[MeanderEditSummary],
) -> list[MeanderEditSummary] | None:
    """Remap `MeanderEditSummary.segment_index` from `derived_board` back to `orig_board`."""
    remapped: list[MeanderEditSummary] = []
    for es in summaries:
        if not (0 <= es.segment_index < len(derived_board.traces)):
            return None
        target_tr = derived_board.traces[es.segment_index]
        orig_idx = next(
            (idx for idx, tr in enumerate(orig_board.traces) if same_line(tr, target_tr)),
            None,
        )
        if orig_idx is None:
            return None
        remapped.append(replace(es, segment_index=orig_idx))
    return remapped


def _merge_meander_patches_by_net_layer(
    base_patches: list[AdditivePatch],
    extra_meanders: Sequence[AdditivePatch],
    config: MeanderConfig,
) -> list[AdditivePatch]:
    """Merge `MEANDER_TRACE` patches sharing `(net, layer)` so edits apply atomically."""
    merged_list = list(base_patches)
    unmerged: list[AdditivePatch] = []
    for em in extra_meanders:
        merged = False
        for idx_cp, cp in enumerate(merged_list):
            if cp.kind == PatchKind.MEANDER_TRACE and cp.net == em.net and cp.layer == em.layer:
                comb_edits = [
                    *cp.params["meander_edits"],
                    *em.params["meander_edits"],
                ]
                comb_arcs = [a for ed in comb_edits for a in (ed.get("arcs_mm") or ())]
                comb_delta = float(cp.params["delta_length_mm"]) + float(
                    em.params["delta_length_mm"]
                )
                merged_list[idx_cp] = replace(
                    cp,
                    params={
                        **cp.params,
                        "meander_edits": comb_edits,
                        "arc_segments": mp._effective_patch_arc_segments(config, comb_arcs),
                        "delta_length_mm": round(comb_delta, 6),
                    },
                )
                merged = True
                break
        if not merged:
            unmerged.append(em)
    merged_list.extend(unmerged)
    return merged_list


def _plan_coupled_concentric_meander(
    board: BoardGeometry,
    pos_net: str,
    neg_net: str,
    shorter_net: str,
    longer_net: str,
    base_delta_mm: float,
    before_delta_mm: float,
    config: MeanderConfig,
    si_keepouts: Sequence[_KeepoutZone],
    *,
    patch_prefix: str | None = None,
    span_meta: dict[str, Any] | None = None,
) -> tuple[
    bool,
    list[AdditivePatch],
    list[MeanderEditSummary],
    float,
    float,
    float | None,
    str | None,
    list[str],
    str | None,
]:
    """Plan concentric-arc (or parallel-offset 45-deg) coupled differential serpentine.

    Returns ``(has_coupled_pairs, patches, edits, achieved_shorter, achieved_longer,
    nominal_w, layer, warnings, blocked_reason)``.
    """
    coupled_pairs = _find_coupled_segment_pairs(board, pos_net, neg_net, config)
    if not coupled_pairs:
        return False, [], [], 0.0, 0.0, None, None, [], "no_parallel_coupled_segments"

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

    scene_base = mp._meander_corridor_scene(board)
    min_clear_base = scene_base.limits.copper + config.clearance_margin_mm

    def _arm_gap_for(layer: str, nominal_w: float) -> float:
        _, h_diel = mp._layer_delay_ps_per_mm(board, layer, nominal_w)
        if config.spacing_mm is not None:
            return max(float(config.spacing_mm), min_clear_base)
        return max(
            config.spacing_ratio * nominal_w,
            config.spacing_ratio * h_diel,
            min_clear_base,
        )

    standalone_via_indices = (
        [vi for vi, v in enumerate(board.vias) if mp._is_standalone_gnd_via(board, v)]
        if config.relocate_gnd_vias
        else []
    )
    shorter_is_p = shorter_net == pos_net
    need_skew_eq = before_delta_mm > config.length_tolerance_mm
    inline_skew = before_delta_mm if need_skew_eq else 0.0
    via_prefix = patch_prefix or f"meander-{pos_net}-{neg_net}"

    def _run_coupled_pass(
        skew_inline_mm: float,
        enforce_avoid: bool,
    ) -> tuple[
        list[AdditivePatch],
        tuple[_CoupledPairCandidate, _BuiltMeander, _BuiltMeander] | None,
        str,
    ]:
        last_why = "no_feasible_coupled_corridor"
        for pair_cand in coupled_pairs:
            arm_gap = _arm_gap_for(pair_cand.layer, pair_cand.nominal_w)
            res, why = _search_coupled_on_pair(
                board,
                pair_cand,
                base_delta_mm,
                skew_inline_mm,
                shorter_is_p,
                arm_gap,
                config,
                si_keepouts,
                enforce_avoid_nodes=enforce_avoid,
            )
            if res is not None:
                return [], (pair_cand, res[0], res[1]), "ok"
            last_why = why

        if standalone_via_indices:
            for pair_cand in coupled_pairs:
                arm_gap = _arm_gap_for(pair_cand.layer, pair_cand.nominal_w)
                v_patches, v_res, v_why = _try_coupled_with_gnd_via_relocation(
                    board,
                    pair_cand,
                    base_delta_mm,
                    skew_inline_mm,
                    shorter_is_p,
                    arm_gap,
                    config,
                    si_keepouts,
                    standalone_via_indices,
                    via_prefix,
                    enforce_avoid_nodes=enforce_avoid,
                )
                if v_res is not None:
                    return v_patches, (pair_cand, v_res[0], v_res[1]), "ok"
                if last_why == "no_feasible_coupled_corridor":
                    last_why = v_why
        return [], None, last_why

    # Pass 1: Fit concentric coupled serpentine (+ inline skew bump when before_delta_mm > tol).
    via_patches, hit, last_reason = _run_coupled_pass(inline_skew, enforce_avoid=True)
    if hit is None and config.avoid_nodes_mm:
        via_patches, hit, last_reason = _run_coupled_pass(inline_skew, enforce_avoid=False)
        if hit is not None:
            warnings.append(
                f"avoid_nodes_mm relaxed on {pos_net}/{neg_net}: coupled span could not "
                "clear all stagger radii simultaneously."
            )

    if hit is not None:
        pair_cand, built_p, built_n = hit
        c_patches, c_summaries = _emit_coupled_pair_patches(
            board,
            pair_cand,
            built_p,
            built_n,
            config,
            patch_prefix=patch_prefix,
            span_meta=span_meta,
        )
        ach_short = built_p.delta_length_mm if shorter_is_p else built_n.delta_length_mm
        ach_long = built_n.delta_length_mm if shorter_is_p else built_p.delta_length_mm
        return (
            True,
            [*via_patches, *c_patches],
            c_summaries,
            ach_short,
            ach_long,
            pair_cand.nominal_w,
            pair_cand.layer,
            warnings,
            None,
        )

    # Pass 2: When `need_skew_eq` is True and a coupled segment pair can absorb `base_delta_mm`
    # while `shorter_net` has ANOTHER original segment for the `before_delta_mm` intra-pair bump.
    shorter_straight_indices = {
        idx
        for idx, tr in enumerate(board.traces)
        if tr.net == shorter_net and not tr.is_arc and mp._chord_length(tr) > 0.2
    }
    can_split_skew_to_other_seg = before_delta_mm <= config.acceptable_tolerance_mm + 1.0e-6 or any(
        len(shorter_straight_indices - ({cp.idx_p} if shorter_is_p else {cp.idx_n})) > 0
        for cp in coupled_pairs
    )
    if need_skew_eq and can_split_skew_to_other_seg:
        via_p2, hit2, reason2 = _run_coupled_pass(0.0, enforce_avoid=True)
        if hit2 is None and config.avoid_nodes_mm:
            via_p2, hit2, reason2 = _run_coupled_pass(0.0, enforce_avoid=False)
        if hit2 is not None:
            pair_cand, built_p, built_n = hit2
            c_patches, c_summaries = _emit_coupled_pair_patches(
                board,
                pair_cand,
                built_p,
                built_n,
                config,
                patch_prefix=patch_prefix,
                span_meta=span_meta,
            )
            board_after_coupled, _ = apply_patches_to_geometry(board, [*via_p2, *c_patches])
            bump_cfg = replace(config, mode="intra_pair_bump")
            p_bump, e_bump, a_bump, _, _, w_bump, blk_bump = mp._plan_net_delta(
                board_after_coupled,
                shorter_net,
                before_delta_mm,
                longer_net,
                bump_cfg,
                si_keepouts,
                f"{via_prefix}-{shorter_net}-skew",
            )
            remapped_e_bump = (
                _remap_summaries_to_original_board(board, board_after_coupled, e_bump)
                if (not blk_bump and p_bump)
                else None
            )
            if not blk_bump and p_bump and remapped_e_bump is not None:
                warnings.extend(w_bump)
                extra_vias = [p for p in p_bump if p.kind == PatchKind.MOVE_STITCHING_VIA]
                extra_meanders = [p for p in p_bump if p.kind == PatchKind.MEANDER_TRACE]
                merged_c_patches = _merge_meander_patches_by_net_layer(
                    c_patches, extra_meanders, config
                )
                ach_short = (
                    built_p.delta_length_mm if shorter_is_p else built_n.delta_length_mm
                ) + a_bump
                ach_long = built_n.delta_length_mm if shorter_is_p else built_p.delta_length_mm
                return (
                    True,
                    [*via_p2, *extra_vias, *merged_c_patches],
                    [*c_summaries, *remapped_e_bump],
                    ach_short,
                    ach_long,
                    pair_cand.nominal_w,
                    pair_cand.layer,
                    warnings,
                    None,
                )
            if before_delta_mm <= config.acceptable_tolerance_mm + 1.0e-6:
                ach_short = built_p.delta_length_mm if shorter_is_p else built_n.delta_length_mm
                ach_long = built_n.delta_length_mm if shorter_is_p else built_p.delta_length_mm
                return (
                    True,
                    [*via_p2, *c_patches],
                    c_summaries,
                    ach_short,
                    ach_long,
                    pair_cand.nominal_w,
                    pair_cand.layer,
                    warnings,
                    None,
                )
            last_reason = blk_bump or last_reason
        else:
            last_reason = reason2

    # Pass 3: Multi-segment coupled split when `max_edits_per_net > 1` and >= 2 disjoint
    # coupled trunk segment pairs exist (e.g. tight `max_amplitude_mm` with large delta).
    if config.max_edits_per_net > 1 and len(coupled_pairs) >= 2:
        disjoint_pairs: list[_CoupledPairCandidate] = []
        used_seg_indices: set[int] = set()
        for cp in coupled_pairs:
            if cp.idx_p not in used_seg_indices and cp.idx_n not in used_seg_indices:
                disjoint_pairs.append(cp)
                used_seg_indices.add(cp.idx_p)
                used_seg_indices.add(cp.idx_n)
            if len(disjoint_pairs) >= config.max_edits_per_net:
                break

        if len(disjoint_pairs) >= 2:
            working_b = board
            multi_vias: list[AdditivePatch] = []
            multi_meanders: list[AdditivePatch] = []
            multi_summaries: list[MeanderEditSummary] = []
            rem_base = base_delta_mm
            rem_skew = inline_skew
            ach_short_tot = 0.0
            ach_long_tot = 0.0

            for k_seg, orig_cp in enumerate(disjoint_pairs):
                if rem_base <= config.length_tolerance_mm:
                    break
                # Locate the corresponding coupled pair on `working_b` via `same_line`.
                cur_pairs = _find_coupled_segment_pairs(working_b, pos_net, neg_net, config)
                matched_cp = next(
                    (
                        cand
                        for cand in cur_pairs
                        if same_line(cand.seg_p, orig_cp.seg_p)
                        and same_line(cand.seg_n, orig_cp.seg_n)
                    ),
                    None,
                )
                if matched_cp is None:
                    continue
                rem_ov = sum(max(0.1, cp.ov_t1 - cp.ov_t0) for cp in disjoint_pairs[k_seg:])
                share = (
                    rem_base
                    if k_seg == len(disjoint_pairs) - 1
                    else rem_base * (max(0.1, orig_cp.ov_t1 - orig_cp.ov_t0) / max(rem_ov, 0.1))
                )
                arm_gap = _arm_gap_for(matched_cp.layer, matched_cp.nominal_w)
                skew_here = rem_skew if rem_skew > config.length_tolerance_mm else 0.0
                hit_m, _ = _search_coupled_on_pair(
                    working_b,
                    matched_cp,
                    share,
                    skew_here,
                    shorter_is_p,
                    arm_gap,
                    config,
                    si_keepouts,
                    enforce_avoid_nodes=False,
                )
                if hit_m is None and skew_here > 0.0:
                    skew_here = 0.0
                    hit_m, _ = _search_coupled_on_pair(
                        working_b,
                        matched_cp,
                        share,
                        0.0,
                        shorter_is_p,
                        arm_gap,
                        config,
                        si_keepouts,
                        enforce_avoid_nodes=False,
                    )
                if hit_m is None:
                    # Binary search largest feasible coupled delta on this segment pair.
                    lo_d, hi_d = max(0.25, config.length_tolerance_mm * 2.0), share
                    best_m: tuple[_BuiltMeander, _BuiltMeander] | None = None
                    for _ in range(8):
                        mid_d = 0.5 * (lo_d + hi_d)
                        cand_m, _ = _search_coupled_on_pair(
                            working_b,
                            matched_cp,
                            mid_d,
                            0.0,
                            shorter_is_p,
                            arm_gap,
                            config,
                            si_keepouts,
                            enforce_avoid_nodes=False,
                        )
                        if cand_m is not None:
                            best_m = cand_m
                            lo_d = mid_d
                        else:
                            hi_d = mid_d
                    hit_m = best_m
                if hit_m is None:
                    continue

                bp_m, bn_m = hit_m
                cp_patches, cp_summaries = _emit_coupled_pair_patches(
                    working_b,
                    matched_cp,
                    bp_m,
                    bn_m,
                    config,
                    patch_prefix=patch_prefix,
                    span_meta=span_meta,
                )
                remapped_m = _remap_summaries_to_original_board(board, working_b, cp_summaries)
                if remapped_m is None:
                    continue
                working_b, app_sum = apply_patches_to_geometry(working_b, cp_patches)
                if app_sum.skipped_patches:
                    continue
                multi_meanders = _merge_meander_patches_by_net_layer(
                    multi_meanders, cp_patches, config
                )
                multi_summaries.extend(remapped_m)
                d_short = bp_m.delta_length_mm if shorter_is_p else bn_m.delta_length_mm
                d_long = bn_m.delta_length_mm if shorter_is_p else bp_m.delta_length_mm
                ach_short_tot += d_short
                ach_long_tot += d_long
                rem_base = max(0.0, base_delta_mm - ach_long_tot)
                rem_skew = max(0.0, before_delta_mm - max(0.0, ach_short_tot - ach_long_tot))

            if (
                multi_meanders
                and rem_base <= max(config.acceptable_tolerance_mm, config.length_tolerance_mm)
                and rem_skew <= max(config.acceptable_tolerance_mm, config.length_tolerance_mm)
            ):
                rep_m = disjoint_pairs[0]
                return (
                    True,
                    [*multi_vias, *multi_meanders],
                    multi_summaries,
                    ach_short_tot,
                    ach_long_tot,
                    rep_m.nominal_w,
                    rep_m.layer,
                    warnings,
                    None,
                )

    rep = coupled_pairs[0]
    return True, [], [], 0.0, 0.0, rep.nominal_w, rep.layer, warnings, last_reason

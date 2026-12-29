"""Deterministic Huawei PCB Design & Process Guidelines + IPC layout checks.

Implements 12 non-redundant, geometry/graph-based layout review checks:
- Default ON (5 universal DFM / assembly rules):
  1. LAY_ACUTE_ANGLE — 锐角走线（酸蚀陷阱）
  2. LAY_VIA_IN_PAD — 未塞孔盘中孔/吸锡净距
  3. LAY_COPPER_EDGE_CLEARANCE — 铜皮/走线距板边净距
  4. LAY_TOMBSTONE_ASYMMETRY — 小封装阻容热不对称（立碑风险）
  5. LAY_MOUNTING_HOLE_KEEPOUT — 安装孔周边器件禁布距
- Default OFF (7 strict / high-speed / multi-layer rules):
  6. LAY_COMPONENT_EDGE_CLEARANCE — 贴片器件距板边工艺距
  7. LAY_3W_CROSSTALK_SPACING — 高速/时钟线 3W 串扰间距
  8. LAY_20H_PLANE_PULLBACK — 电源层相对地层 20H 内缩
  9. LAY_HS_PLANE_SPLIT_CROSSING — 高速信号跨参考平面分割
  10. LAY_RETURN_VIA_DISTANCE — 高速换层伴随回流地过孔距
  11. LAY_HS_STUB_LENGTH — 高速信号分支残桩（Stub）长
  12. LAY_DIFF_INTRA_SKEW — 差分对内等长偏差
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from itertools import combinations
from typing import Any

import numpy as np
import shapely as sh
from scipy.spatial import cKDTree
from shapely.ops import nearest_points

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.net_classification import board_high_speed_nets, is_unassigned_net_name

from .impedance import detect_differential_pairs
from .layout_copper import _polygon
from .layout_model import ICS, LayoutContext, description
from .return_geometry import adjacent_copper_layers
from .return_voids import PlaneSources, screen_reference_gaps

_EDGE_CONN_REF_RE = re.compile(
    r"^(?:USB|TYPEC|J|P|CN|CON|HDMI|ETH|RJ|SD|TF|SIM|CARD|ANT|SMA|RF|EDGE|FPC|FFC|"
    r"SW|KEY|BTN|DC|JACK|AUDIO)\d*",
    re.I,
)
_EDGE_CONN_DESC_RE = re.compile(
    r"USB|TYPE[\-_]?C|CONNECTOR|HEADER|JACK|CARD|CASTELLATED|SOCKET|HDMI|RJ45|"
    r"邮票孔|板边|连接器|排针|插座",
    re.I,
)
_EDGE_COMP_EXCLUDE_RE = re.compile(
    r"^(?:USB|TYPEC|J|P|CN|CON|HDMI|ETH|RJ|SD|TF|SIM|CARD|SW|KEY|BTN|ANT|SMA|RF|"
    r"FPC|FFC|DC|JACK|AUDIO|H|MH|MOUNT|HOLE|MTG|FID|TP|LED)\d*",
    re.I,
)
_MOUNT_HOLE_REF_RE = re.compile(r"^(?:H|MH|MOUNT|HOLE|MTG|SCREW)\d*$", re.I)
_NON_BODY_REF_RE = re.compile(r"^(?:H|MH|MOUNT|HOLE|MTG|SCREW|TP|TEST|PROBE|FID)\d*$", re.I)
_TESTPOINT_REF_RE = re.compile(r"^(?:TP|TEST|PROBE)\d*$", re.I)
_PASSIVE_2PIN_REF_RE = re.compile(r"^(?:R|C|L|FB)\d+", re.I)
_SMALL_PKG_RE = re.compile(r"(?:^|[^0-9])(0201|0402|0603)(?:[^0-9]|$)")
_THERMAL_PIN_RE = re.compile(r"^(?:EP|EPAD|THERMAL|DAP|TAB|SLUG|HEAT|EXP)", re.I)
_CLK_RST_NET_RE = re.compile(
    r"(?:^|[_\-\s/])(?:CLK|CLOCK|SCLK|MCLK|BCLK|LRCLK|PCLK|HCLK|SYSCLK|XTAL|OSC|RST|RESET)(?:$|[_\-\s/0-9])",
    re.I,
)


def _is_fitted(part: Any) -> bool:
    return not (part.placement and part.placement.dnp)


def _qpt(pt: tuple[float, float]) -> tuple[float, float]:
    return (round(float(pt[0]), 3), round(float(pt[1]), 3))


def _hs_and_diff_nets(
    ctx: LayoutContext,
) -> tuple[set[str], dict[str, str], list[tuple[str, str, str]]]:
    """Return (high_speed_or_clk_nets, diff_mate_map, diff_pairs)."""
    routed_nets = {
        t.net
        for t in ctx.board.traces
        if t.width_mm > 0 and t.layer in ctx.copper.z and not is_unassigned_net_name(t.net)
    }
    all_sig_nets = {
        n
        for n in (routed_nets | set(ctx.board.nets.keys()))
        if not is_unassigned_net_name(n) and n not in ctx.grounds and n not in ctx.rails
    }
    pairs = detect_differential_pairs(sorted(all_sig_nets))
    seen_pair_nets = {n for _, p, q in pairs for n in (p, q)}
    # Also include explicitly declared differential net classes.
    for nc in ctx.board.net_classes:
        if nc.target_zdiff_ohm is not None and nc.nets:
            nc_rem = [n for n in nc.nets if n not in seen_pair_nets and n in all_sig_nets]
            for pair in detect_differential_pairs(nc_rem, explicit=True):
                pairs.append(pair)
                seen_pair_nets.update((pair[1], pair[2]))

    diff_mate: dict[str, str] = {}
    for _, pos_net, neg_net in pairs:
        diff_mate[pos_net] = neg_net
        diff_mate[neg_net] = pos_net

    hs_nets = seen_pair_nets | board_high_speed_nets(ctx.board, all_sig_nets)
    hs_nets.update(net for net in all_sig_nets if _CLK_RST_NET_RE.search(net))
    return hs_nets, diff_mate, pairs


# ---------------------------------------------------------------------------
# 1. LAY_ACUTE_ANGLE — 锐角走线（酸蚀陷阱）
# ---------------------------------------------------------------------------


def check_acute_angle(ctx: LayoutContext) -> None:
    """Detect acute trace corners (< 90 deg) that form acid traps and impedance steps."""
    limit = LAYOUT_LIMITS["LAY_ACUTE_ANGLE"]
    if not limit.enabled:
        return

    grouped: dict[tuple[str, str], list[tuple[tuple[float, float], tuple[float, float], float]]] = (
        defaultdict(list)
    )
    for t in ctx.board.traces:
        if (
            not t.editable
            or t.width_mm <= 0
            or t.layer not in ctx.copper.z
            or is_unassigned_net_name(t.net)
        ):
            continue
        dx = t.end_mm[0] - t.start_mm[0]
        dy = t.end_mm[1] - t.start_mm[1]
        seg_len = math.hypot(dx, dy)
        if seg_len < 0.05:
            # Skip tiny micro-segments / rounding jitter / arc facets.
            continue
        grouped[(t.net, t.layer)].append((t.start_mm, t.end_mm, seg_len))

    record_ceiling = max(limit.value, 90.0) + 10.0

    for (net, layer), segs in sorted(grouped.items()):
        adj: dict[tuple[float, float], list[tuple[float, float, float]]] = defaultdict(list)
        for a, b, seg_len in segs:
            qa, qb = _qpt(a), _qpt(b)
            if qa == qb:
                continue
            dx = b[0] - a[0]
            dy = b[1] - a[1]
            adj[qa].append((dx / seg_len, dy / seg_len, seg_len))
            adj[qb].append((-dx / seg_len, -dy / seg_len, seg_len))

        best_clean: tuple[float, tuple[float, float], float, float] | None = None
        recorded_any = False

        for vertex, dirs in sorted(adj.items()):
            if len(dirs) < 2:
                continue
            min_angle = 180.0
            best_pair_lens = (0.0, 0.0)
            for (ux1, uy1, l1), (ux2, uy2, l2) in combinations(dirs, 2):
                dot = max(-1.0, min(1.0, ux1 * ux2 + uy1 * uy2))
                ang = math.degrees(math.acos(dot))
                if ang <= 1.0:
                    # Overlapping / retracing collinear segment, not an acid-trap corner.
                    continue
                if ang < min_angle:
                    min_angle = ang
                    best_pair_lens = (l1, l2)
            if min_angle >= 180.0:
                continue
            if min_angle < record_ceiling:
                recorded_any = True
                ctx.audit.record(
                    "LAY_ACUTE_ANGLE",
                    min_angle,
                    net=net,
                    layer=layer,
                    loc=vertex,
                    angle_deg=round(min_angle, 2),
                    seg1_len_mm=round(best_pair_lens[0], 3),
                    seg2_len_mm=round(best_pair_lens[1], 3),
                )
            elif best_clean is None or min_angle < best_clean[0]:
                best_clean = (min_angle, vertex, best_pair_lens[0], best_pair_lens[1])

        if not recorded_any and best_clean is not None:
            ang, vertex, l1, l2 = best_clean
            ctx.audit.record(
                "LAY_ACUTE_ANGLE",
                ang,
                net=net,
                layer=layer,
                loc=vertex,
                angle_deg=round(ang, 2),
                seg1_len_mm=round(l1, 3),
                seg2_len_mm=round(l2, 3),
            )


# ---------------------------------------------------------------------------
# 2. LAY_VIA_IN_PAD — 未塞孔盘中孔/吸锡净距
# ---------------------------------------------------------------------------


def _is_thermal_pad(ctx: LayoutContext, pad: Any, comp_median_area: dict[str, float]) -> bool:
    pin_u = (pad.pin or "").strip().upper()
    if pin_u in {"EP", "EPAD", "THERMAL", "TAB", "SLUG", "0"}:
        return True
    fn = ctx.function(pad)
    if fn and _THERMAL_PIN_RE.match(fn):
        return True
    part = ctx.parts.get(pad.refdes)
    n_pads = len(ctx.pad_map.get(pad.refdes, ()))
    if (
        pad.width_mm >= 2.0
        and pad.height_mm >= 2.0
        and ((part and part.kind in ICS) or n_pads >= 5)
    ):
        return True
    if n_pads >= 4:
        area = pad.width_mm * pad.height_mm
        med = comp_median_area.get(pad.refdes, 0.0)
        if area >= 4.0 and med > 0.0 and area >= 3.0 * med:
            return True
    return False


def check_via_in_pad(ctx: LayoutContext) -> None:
    """Detect untented, unfilled vias inside or too close to SMD pads (solder wicking)."""
    limit = LAYOUT_LIMITS["LAY_VIA_IN_PAD"]
    if not limit.enabled:
        return

    layer_idx = {name: i for i, name in enumerate(ctx.copper.layers)}
    board_via_sme = (
        ctx.board.design_rules.via_solder_mask_expansion_mm
        if ctx.board.design_rules is not None
        else None
    )

    vias_by_layer: dict[str, list[Any]] = defaultdict(list)
    for v in ctx.board.vias:
        if v.is_tht_pad or v.drill_mm <= 0:
            continue
        # Skip resin-filled or conductive-filled vias.
        if v.fill_k_w_per_mk > 0 or v.fill_sigma_s_per_m > 0:
            continue
        # Skip tented vias (negative solder mask expansion).
        sme = (
            v.solder_mask_expansion_mm if v.solder_mask_expansion_mm is not None else board_via_sme
        )
        if sme is not None and sme < 0.0:
            continue
        if v.start_layer not in layer_idx or v.end_layer not in layer_idx:
            continue
        a, b = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
        for lyr in ctx.copper.layers[a : b + 1]:
            vias_by_layer[lyr].append(v)

    if not vias_by_layer:
        return

    comp_median_area: dict[str, float] = {}
    for ref, plist in ctx.pad_map.items():
        if len(plist) >= 4:
            areas = sorted(p.width_mm * p.height_mm for p in plist if p.drill_mm <= 0)
            if areas:
                comp_median_area[ref] = areas[len(areas) // 2]

    pads_by_layer: dict[str, list[Any]] = defaultdict(list)
    for p in ctx.pads:
        if p.drill_mm > 0 or p.layer not in vias_by_layer:
            continue
        if _is_thermal_pad(ctx, p, comp_median_area):
            continue
        pads_by_layer[p.layer].append(p)

    search_r = max(limit.value, 0.5) + 0.5

    for layer, smd_pads in sorted(pads_by_layer.items()):
        vias = vias_by_layer[layer]
        if not vias:
            continue
        via_geoms = [
            sh.Point(v.x_mm, v.y_mm).buffer(max(v.pad_mm, v.drill_mm) / 2.0, quad_segs=10)
            for v in vias
        ]
        tree = sh.STRtree(via_geoms)

        for pad in smd_pads:
            pgeom = ctx.copper._pad_geom(pad)
            if pgeom.is_empty:
                continue
            cand_idxs = tree.query(pgeom.buffer(search_r))
            if len(cand_idxs) == 0:
                continue
            best_d = float("inf")
            best_via = None
            for vi in cand_idxs:
                d = float(pgeom.distance(via_geoms[int(vi)]))
                if d < best_d:
                    best_d = d
                    best_via = vias[int(vi)]
            if best_via is None:
                continue
            ctx.audit.record(
                "LAY_VIA_IN_PAD",
                best_d,
                pad=pad,
                via_x_mm=round(best_via.x_mm, 3),
                via_y_mm=round(best_via.y_mm, 3),
                via_net=best_via.net,
                via_drill_mm=round(best_via.drill_mm, 3),
                via_pad_mm=round(best_via.pad_mm, 3),
                inside_pad=(best_d <= 1e-6),
            )


# ---------------------------------------------------------------------------
# 3. LAY_COPPER_EDGE_CLEARANCE — 铜皮/走线距板边净距
# ---------------------------------------------------------------------------


def _is_edge_connector_ref(ctx: LayoutContext, ref: str) -> bool:
    if not ref:
        return False
    if _EDGE_CONN_REF_RE.match(ref):
        return True
    part = ctx.parts.get(ref)
    return bool(part is not None and _EDGE_CONN_DESC_RE.search(description(part)))


def check_copper_edge_clearance(ctx: LayoutContext) -> None:
    """Check minimum clearance from traces, copper polygons, and pads to board edge."""
    limit = LAYOUT_LIMITS["LAY_COPPER_EDGE_CLEARANCE"]
    if not limit.enabled:
        return
    outline = ctx.copper.outline
    boundary = ctx.copper._outline_boundary
    if outline is None or boundary is None:
        return

    margin = max(limit.value, 0.5) + 0.05
    safe_interior = outline.buffer(-margin)
    if not safe_interior.is_empty:
        sh.prepare(safe_interior)

    excluded_pad_pts: list[tuple[float, float]] = []
    excluded_pad_ids: set[int] = set()
    for p in ctx.pads:
        if (
            p.drill_mm >= 2.0
            or _is_edge_connector_ref(ctx, p.refdes)
            or sh.Point(p.x_mm, p.y_mm).distance(boundary) <= 0.15
        ):
            excluded_pad_ids.add(id(p))
            excluded_pad_pts.append((p.x_mm, p.y_mm))

    excl_tree = cKDTree(np.asarray(excluded_pad_pts, dtype=float)) if excluded_pad_pts else None

    # Track worst (smallest distance) per (net, layer) to avoid duplicate spam.
    worst: dict[tuple[str, str], tuple[float, tuple[float, float], str, Any]] = {}

    def _consider(
        net: str,
        layer: str,
        dist: float,
        pt: tuple[float, float],
        feat: str,
        pad: Any = None,
    ) -> None:
        key = (net, layer)
        cur = worst.get(key)
        if cur is None or dist < cur[0]:
            worst[key] = (dist, pt, feat, pad)

    # 1. Traces
    for t in ctx.board.traces:
        if t.width_mm <= 0 or t.layer not in ctx.copper.z or is_unassigned_net_name(t.net):
            continue
        seg = sh.LineString([t.start_mm, t.end_mm])
        if not safe_interior.is_empty and safe_interior.covers(seg):
            continue
        # Skip direct fanout from edge connectors / castellated pads.
        if excl_tree is not None:
            d_a, _ = excl_tree.query(t.start_mm)
            d_b, _ = excl_tree.query(t.end_mm)
            if min(float(d_a), float(d_b)) <= 0.5:
                continue
        raw_d = float(seg.distance(boundary))
        d = max(0.0, raw_d - t.width_mm / 2.0)
        pt_on_seg = nearest_points(seg, boundary)[0]
        _consider(t.net, t.layer, d, (float(pt_on_seg.x), float(pt_on_seg.y)), "trace")

    # 2. Copper polygons
    for poly in ctx.board.polygons:
        if poly.layer not in ctx.copper.z or is_unassigned_net_name(poly.net):
            continue
        if len(poly.exterior_mm) < 3:
            continue
        pgeom = _polygon(poly.exterior_mm, poly.holes_mm)
        if pgeom.is_empty:
            continue
        if not safe_interior.is_empty and safe_interior.covers(pgeom):
            continue
        d = float(pgeom.distance(boundary))
        pt_on_poly = nearest_points(pgeom, boundary)[0]
        _consider(poly.net, poly.layer, d, (float(pt_on_poly.x), float(pt_on_poly.y)), "polygon")

    # 3. Non-excluded pads
    for p in ctx.pads:
        if id(p) in excluded_pad_ids or p.layer not in ctx.copper.z:
            continue
        pgeom = ctx.copper._pad_geom(p)
        if pgeom.is_empty:
            continue
        if not safe_interior.is_empty and safe_interior.covers(pgeom):
            continue
        d = float(pgeom.distance(boundary))
        pt_on_pad = nearest_points(pgeom, boundary)[0]
        _consider(p.net, p.layer, d, (float(pt_on_pad.x), float(pt_on_pad.y)), "pad", pad=p)

    for (net, layer), (dist, loc, feat, pad) in sorted(worst.items()):
        ctx.audit.record(
            "LAY_COPPER_EDGE_CLEARANCE",
            dist,
            pad=pad,
            net=net,
            layer=layer,
            loc=loc,
            feature=feat,
        )


# ---------------------------------------------------------------------------
# 4. LAY_TOMBSTONE_ASYMMETRY — 小封装阻容热不对称（立碑风险）
# ---------------------------------------------------------------------------


def check_tombstone_asymmetry(ctx: LayoutContext) -> None:
    """Detect thermal copper connection asymmetry on 0201/0402/0603 2-pin passives."""
    limit = LAYOUT_LIMITS["LAY_TOMBSTONE_ASYMMETRY"]
    if not limit.enabled:
        return

    for ref, part in sorted(ctx.parts.items()):
        if not _is_fitted(part) or not _PASSIVE_2PIN_REF_RE.match(ref):
            continue
        fp_text = " ".join(
            s
            for s in (
                part.footprint,
                part.placement.footprint_name if part.placement else "",
                part.placement.footprint if part.placement else "",
            )
            if s
        )
        m_pkg = _SMALL_PKG_RE.search(fp_text)
        if m_pkg is None:
            continue
        pkg_code = m_pkg.group(1)

        pads = ctx.pads_for(ref)
        if len(pads) != 2:
            continue
        p1, p2 = pads
        if (
            p1.drill_mm > 0
            or p2.drill_mm > 0
            or p1.layer != p2.layer
            or p1.layer not in ctx.copper.z
        ):
            continue
        if max(p1.width_mm, p1.height_mm, p2.width_mm, p2.height_mm) > 1.5:
            continue

        layer = p1.layer
        widths: list[float] = []
        for p in (p1, p2):
            if is_unassigned_net_name(p.net):
                widths.append(0.0)
                continue
            solid = ctx.copper.solid(p.net, layer)
            if solid.is_empty:
                widths.append(0.0)
                continue
            pgeom = ctx.copper._pad_geom(p)
            ring = pgeom.buffer(0.15, quad_segs=8).boundary
            widths.append(float(ring.intersection(solid).length))

        w1, w2 = widths
        if w1 < 1e-4 and w2 < 1e-4:
            continue
        ratio = max(w1, w2) / max(min(w1, w2), 0.10)
        heavy_pad = p1 if w1 >= w2 else p2
        loc = (
            (part.placement.x_mm, part.placement.y_mm)
            if part.placement is not None
            else (heavy_pad.x_mm, heavy_pad.y_mm)
        )
        ctx.audit.record(
            "LAY_TOMBSTONE_ASYMMETRY",
            ratio,
            pad=heavy_pad,
            net=heavy_pad.net,
            layer=layer,
            loc=loc,
            pad1=p1.pin,
            pad1_net=p1.net,
            pad1_width_mm=round(w1, 3),
            pad2=p2.pin,
            pad2_net=p2.net,
            pad2_width_mm=round(w2, 3),
            package=pkg_code,
        )


# ---------------------------------------------------------------------------
# 5. LAY_MOUNTING_HOLE_KEEPOUT — 安装孔周边器件禁布距
# ---------------------------------------------------------------------------


def check_mounting_hole_keepout(ctx: LayoutContext) -> None:
    """Detect components placed too close to mounting holes (drill >= 2.0 mm)."""
    limit = LAYOUT_LIMITS["LAY_MOUNTING_HOLE_KEEPOUT"]
    if not limit.enabled:
        return

    holes: list[tuple[Any, Any]] = []
    seen_holes: set[tuple[float, float, float]] = set()
    for p in ctx.board.pads:
        if p.drill_mm < 2.0:
            continue
        if p.plated and not _MOUNT_HOLE_REF_RE.match(p.refdes or ""):
            continue
        hkey = (round(p.x_mm, 2), round(p.y_mm, 2), round(p.drill_mm, 2))
        if hkey in seen_holes:
            continue
        seen_holes.add(hkey)
        drill_geom = (
            _polygon(p.drill_outline_mm)
            if p.drill_outline_mm and len(p.drill_outline_mm) >= 3
            else sh.Point(p.x_mm, p.y_mm).buffer(p.drill_mm / 2.0, quad_segs=12)
        )
        holes.append((p, drill_geom))

    if not holes:
        return

    comp_hulls: list[tuple[str, Any, list[Any], str]] = []
    for ref, part in sorted(ctx.parts.items()):
        if not _is_fitted(part) or _NON_BODY_REF_RE.match(ref):
            continue
        pads = ctx.pads_for(ref)
        if not pads:
            continue
        hull = ctx.hull(ref)
        if hull.is_empty:
            continue
        comp_hulls.append((ref, hull, pads, ctx.layer(ref)))

    if not comp_hulls:
        return

    record_ceiling = max(limit.value, 1.5) + 1.0

    for hole, drill_geom in holes:
        hole_ref = hole.refdes or "MOUNT"
        nearest_clean: tuple[float, str, Any, str] | None = None
        recorded_any = False

        for ref, hull, pads, comp_layer in comp_hulls:
            if ref == hole.refdes:
                continue
            d = float(drill_geom.distance(hull))
            if d < record_ceiling:
                recorded_any = True
                near_pad = min(
                    pads,
                    key=lambda p: math.hypot(p.x_mm - hole.x_mm, p.y_mm - hole.y_mm),
                )
                ctx.audit.record(
                    "LAY_MOUNTING_HOLE_KEEPOUT",
                    d,
                    pad=near_pad,
                    layer=comp_layer,
                    loc=(hole.x_mm, hole.y_mm),
                    hole_ref=hole_ref,
                    hole_drill_mm=round(hole.drill_mm, 2),
                    component_ref=ref,
                    component_layer=comp_layer,
                )
            elif nearest_clean is None or d < nearest_clean[0]:
                near_pad = min(
                    pads,
                    key=lambda p: math.hypot(p.x_mm - hole.x_mm, p.y_mm - hole.y_mm),
                )
                nearest_clean = (d, ref, near_pad, comp_layer)

        if not recorded_any and nearest_clean is not None:
            d, ref, near_pad, comp_layer = nearest_clean
            ctx.audit.record(
                "LAY_MOUNTING_HOLE_KEEPOUT",
                d,
                pad=near_pad,
                layer=comp_layer,
                loc=(hole.x_mm, hole.y_mm),
                hole_ref=hole_ref,
                hole_drill_mm=round(hole.drill_mm, 2),
                component_ref=ref,
                component_layer=comp_layer,
            )


# ---------------------------------------------------------------------------
# 6. LAY_COMPONENT_EDGE_CLEARANCE — 贴片器件距板边工艺距 (Default OFF)
# ---------------------------------------------------------------------------


def check_component_edge_clearance(ctx: LayoutContext) -> None:
    """Check clearance from non-edge SMD components to board outline."""
    limit = LAYOUT_LIMITS["LAY_COMPONENT_EDGE_CLEARANCE"]
    if not limit.enabled:
        return
    outline = ctx.copper.outline
    boundary = ctx.copper._outline_boundary
    if outline is None or boundary is None:
        return

    for ref, part in sorted(ctx.parts.items()):
        if not _is_fitted(part):
            continue
        if _EDGE_COMP_EXCLUDE_RE.match(ref) or _EDGE_CONN_DESC_RE.search(description(part)):
            continue
        pads = ctx.pads_for(ref)
        if not pads or any(p.drill_mm > 0 for p in pads):
            continue
        hull = ctx.hull(ref)
        if hull.is_empty:
            continue
        d = float(hull.distance(boundary))
        near_pad = min(pads, key=lambda p: sh.Point(p.x_mm, p.y_mm).distance(boundary))
        ctx.audit.record(
            "LAY_COMPONENT_EDGE_CLEARANCE",
            d,
            pad=near_pad,
            layer=ctx.layer(ref),
            loc=(near_pad.x_mm, near_pad.y_mm),
            component_ref=ref,
        )


# ---------------------------------------------------------------------------
# 7. LAY_3W_CROSSTALK_SPACING — 高速/时钟线 3W 串扰间距 (Default OFF)
# ---------------------------------------------------------------------------


def check_3w_crosstalk_spacing(ctx: LayoutContext) -> None:
    """Check 3W rule (edge clearance >= 2W) for parallel high-speed / clock traces."""
    limit = LAYOUT_LIMITS["LAY_3W_CROSSTALK_SPACING"]
    if not limit.enabled:
        return

    hs_nets, diff_mate, _ = _hs_and_diff_nets(ctx)
    if not hs_nets:
        return

    by_layer: dict[str, list[Any]] = defaultdict(list)
    for t in ctx.board.traces:
        if t.width_mm <= 0 or t.layer not in ctx.copper.z or is_unassigned_net_name(t.net):
            continue
        if math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1]) < 0.5:
            continue
        by_layer[t.layer].append(t)

    min_parallel_mm = 5.0

    for layer, traces in sorted(by_layer.items()):
        if len(traces) < 2:
            continue
        lines = [sh.LineString([t.start_mm, t.end_mm]) for t in traces]
        dirs = []
        lengths = []
        for t in traces:
            dx = t.end_mm[0] - t.start_mm[0]
            dy = t.end_mm[1] - t.start_mm[1]
            seg_len = math.hypot(dx, dy)
            dirs.append((dx / seg_len, dy / seg_len))
            lengths.append(seg_len)
        tree = sh.STRtree(lines)

        # Accumulate parallel run length and minimum spacing ratio per (hs_net, neighbor_net).
        pair_stats: dict[tuple[str, str], dict[str, Any]] = {}

        for i, t1 in enumerate(traces):
            if t1.net not in hs_nets:
                continue
            w1 = t1.width_mm
            ux1, uy1 = dirs[i]
            ax1, ay1 = t1.start_mm
            p1_lo, p1_hi = 0.0, lengths[i]
            search_r = (max(limit.value, 2.0) + 1.0) * max(w1, 0.25) + w1 + 0.5
            cands = tree.query(lines[i].buffer(search_r))
            for j_raw in cands:
                j = int(j_raw)
                if j == i:
                    continue
                t2 = traces[j]
                if t2.net == t1.net or diff_mate.get(t1.net) == t2.net:
                    continue
                ux2, uy2 = dirs[j]
                if abs(ux1 * ux2 + uy1 * uy2) <= 0.95:
                    continue
                # Project t2 endpoints onto t1 axis.
                proj_a = (t2.start_mm[0] - ax1) * ux1 + (t2.start_mm[1] - ay1) * uy1
                proj_b = (t2.end_mm[0] - ax1) * ux1 + (t2.end_mm[1] - ay1) * uy1
                ov_lo = max(p1_lo, min(proj_a, proj_b))
                ov_hi = min(p1_hi, max(proj_a, proj_b))
                ov = ov_hi - ov_lo
                if ov <= 0.05:
                    continue
                # Perpendicular center-to-center distance at overlap midpoint.
                mid_s = 0.5 * (ov_lo + ov_hi)
                mx1 = ax1 + mid_s * ux1
                my1 = ay1 + mid_s * uy1
                perp = abs((t2.start_mm[0] - ax1) * (-uy1) + (t2.start_mm[1] - ay1) * ux1)
                w_ref = max(w1, t2.width_mm)
                edge_gap = max(0.0, perp - 0.5 * (w1 + t2.width_mm))
                ratio = edge_gap / w_ref

                # Avoid double-counting symmetric HS-HS pairs by ordering when both are HS.
                if t2.net in hs_nets and t1.net > t2.net:
                    continue
                pkey = (t1.net, t2.net)
                st = pair_stats.get(pkey)
                if st is None:
                    pair_stats[pkey] = {
                        "parallel_mm": ov,
                        "min_ratio": ratio,
                        "min_gap_mm": edge_gap,
                        "loc": (mx1, my1),
                    }
                else:
                    st["parallel_mm"] += ov
                    if ratio < st["min_ratio"]:
                        st["min_ratio"] = ratio
                        st["min_gap_mm"] = edge_gap
                        st["loc"] = (mx1, my1)

        for (hs_net, nbr_net), st in sorted(pair_stats.items()):
            if st["parallel_mm"] < min_parallel_mm:
                continue
            ctx.audit.record(
                "LAY_3W_CROSSTALK_SPACING",
                st["min_ratio"],
                net=hs_net,
                layer=layer,
                loc=st["loc"],
                neighbor_net=nbr_net,
                parallel_mm=round(st["parallel_mm"], 2),
                spacing_mm=round(st["min_gap_mm"], 3),
            )


# ---------------------------------------------------------------------------
# 8. LAY_20H_PLANE_PULLBACK — 电源层相对地层 20H 内缩 (Default OFF)
# ---------------------------------------------------------------------------


def _dielectric_between_mm(ctx: LayoutContext, layer_a: Any, layer_b: Any) -> float:
    lo_idx, hi_idx = sorted((layer_a.index, layer_b.index))
    diel_m = sum(
        sl.thickness_m
        for sl in ctx.board.stackup
        if lo_idx < sl.index < hi_idx and sl.kind == "dielectric" and sl.thickness_m > 0
    )
    if diel_m > 0:
        return diel_m * 1000.0
    za = ctx.copper.z.get(layer_a.name)
    zb = ctx.copper.z.get(layer_b.name)
    if za is not None and zb is not None:
        return abs(zb - za)
    return 0.0


def _outer_envelope(geom: Any) -> Any:
    """Strip interior antipad holes so 20H measures outer-perimeter pullback only."""
    polys = [sh.Polygon(p.exterior) for p in sh.get_parts(geom) if p.geom_type == "Polygon"]
    if not polys:
        return sh.GeometryCollection()
    return polys[0] if len(polys) == 1 else sh.unary_union(polys)


def check_20h_plane_pullback(ctx: LayoutContext) -> None:
    """Check 20H pullback of inner power planes relative to adjacent ground planes."""
    limit = LAYOUT_LIMITS["LAY_20H_PLANE_PULLBACK"]
    if not limit.enabled:
        return

    copper_layers = ctx.board.copper_layers()
    if len(copper_layers) < 4:
        return

    min_area = 25.0
    if ctx.copper.outline is not None and ctx.copper._outline_area > 0:
        min_area = min(25.0, 0.10 * ctx.copper._outline_area)

    for idx in range(1, len(copper_layers) - 1):
        pwr_layer = copper_layers[idx]
        adj_layers = [copper_layers[idx - 1], copper_layers[idx + 1]]

        # Collect substantial power planes on this inner layer.
        pwr_planes: list[tuple[str, Any]] = []
        for net in sorted(ctx.rails):
            if (net, pwr_layer.name) not in ctx.copper._raw_fills:
                continue
            pl = ctx.copper.plane(net, pwr_layer.name)
            if not pl.is_empty and pl.area >= min_area:
                pwr_planes.append((net, pl))
        if not pwr_planes:
            continue

        # Collect adjacent ground planes.
        adj_gnd_envelopes: list[tuple[Any, Any, float]] = []
        for adj_lyr in adj_layers:
            gnd_geoms = []
            for gnet in sorted(ctx.grounds):
                if (gnet, adj_lyr.name) not in ctx.copper._raw_fills:
                    continue
                gpl = ctx.copper.plane(gnet, adj_lyr.name)
                if not gpl.is_empty and gpl.area >= min_area:
                    gnd_geoms.append(gpl)
            if not gnd_geoms:
                continue
            gnd_outer = _outer_envelope(
                gnd_geoms[0] if len(gnd_geoms) == 1 else sh.unary_union(gnd_geoms)
            )
            if gnd_outer.is_empty:
                continue
            h_mm = _dielectric_between_mm(ctx, pwr_layer, adj_lyr)
            if h_mm <= 1e-4:
                continue
            adj_gnd_envelopes.append((adj_lyr, gnd_outer, h_mm))

        if not adj_gnd_envelopes:
            continue

        for pwr_net, pwr_geom in pwr_planes:
            pwr_outer = _outer_envelope(pwr_geom)
            if pwr_outer.is_empty:
                continue
            best_ratio = float("inf")
            best_info: tuple[float, float, str, tuple[float, float]] | None = None

            for adj_lyr, gnd_outer, h_mm in adj_gnd_envelopes:
                if not gnd_outer.intersects(pwr_outer):
                    continue
                if not gnd_outer.covers(pwr_outer):
                    delta_d = 0.0
                    outside = pwr_outer.difference(gnd_outer)
                    rp = (outside if not outside.is_empty else pwr_outer).representative_point()
                    loc = (float(rp.x), float(rp.y))
                else:
                    delta_d = float(pwr_outer.boundary.distance(gnd_outer.boundary))
                    pt_on_pwr = nearest_points(pwr_outer.boundary, gnd_outer.boundary)[0]
                    loc = (float(pt_on_pwr.x), float(pt_on_pwr.y))
                ratio_h = delta_d / h_mm
                if ratio_h < best_ratio:
                    best_ratio = ratio_h
                    best_info = (delta_d, h_mm, adj_lyr.name, loc)

            if best_info is not None:
                delta_d, h_mm, ref_lyr_name, loc = best_info
                ctx.audit.record(
                    "LAY_20H_PLANE_PULLBACK",
                    best_ratio,
                    net=pwr_net,
                    layer=pwr_layer.name,
                    loc=loc,
                    pullback_mm=round(delta_d, 3),
                    dielectric_h_mm=round(h_mm, 3),
                    ref_layer=ref_lyr_name,
                )


# ---------------------------------------------------------------------------
# 9. LAY_HS_PLANE_SPLIT_CROSSING — 高速信号跨参考平面分割 (Default OFF)
# ---------------------------------------------------------------------------


def check_hs_plane_split_crossing(ctx: LayoutContext) -> None:
    """Detect high-speed / clock / diff traces crossing adjacent reference plane splits."""
    limit = LAYOUT_LIMITS["LAY_HS_PLANE_SPLIT_CROSSING"]
    if not limit.enabled:
        return

    hs_nets, _, _ = _hs_and_diff_nets(ctx)
    if not hs_nets:
        return

    adj_map = adjacent_copper_layers(ctx.board)
    ref_nets = ctx.grounds | ctx.rails
    if not ref_nets:
        return

    traces_by_layer: dict[str, list[Any]] = defaultdict(list)
    for t in ctx.board.traces:
        if t.width_mm > 0 and t.layer in ctx.copper.z and t.net in hs_nets:
            traces_by_layer[t.layer].append(t)

    if not traces_by_layer:
        return

    sources: PlaneSources = {}
    for layer, hs_traces in sorted(traces_by_layer.items()):
        adj_layers = adj_map.get(layer, ())
        if not adj_layers:
            continue
        ref_geoms = []
        used_ref_layers = []
        for rlyr in adj_layers:
            lyr_hits = []
            sources[rlyr] = []
            for rnet in sorted(ref_nets):
                if (rnet, rlyr) not in ctx.copper._raw_fills:
                    continue
                pl = ctx.copper.plane(rnet, rlyr)
                if not pl.is_empty and pl.area >= 1.0:
                    lyr_hits.append(pl)
                    sources[rlyr].append((rnet, pl))
            if lyr_hits:
                used_ref_layers.append(rlyr)
                ref_geoms.extend(lyr_hits)
        if not ref_geoms:
            continue

        ref_union = ref_geoms[0] if len(ref_geoms) == 1 else sh.unary_union(ref_geoms)
        sh.prepare(ref_union)

        worst_by_net: dict[str, tuple[float, tuple[float, float]]] = {}

        items = []
        for t in hs_traces:
            line = sh.LineString([t.start_mm, t.end_mm])
            if line.length <= 1e-9:
                continue
            gaps = (
                []
                if ref_union.covers(line)
                else [
                    part
                    for part in sh.get_parts(line.difference(ref_union))
                    if part.geom_type == "LineString" and part.length > 1e-6
                ]
            )
            items.append((t, line.length, gaps))
        # This rule measures centerline length. Share the physical proof for
        # local escapes with the full-width SI scan, without masking nearby slots.
        screen = screen_reference_gaps(ctx.board, items, sources, adj_map, 0.05, centerline=True)
        for i, (t, _, gaps) in enumerate(items):
            if t.net not in worst_by_net:
                mid = sh.LineString([t.start_mm, t.end_mm]).interpolate(0.5, normalized=True)
                worst_by_net[t.net] = (0.0, (float(mid.x), float(mid.y)))
            for j, gap in enumerate(gaps):
                length = screen.contiguous_lengths.get((i, j), float(gap.length))
                if length > worst_by_net[t.net][0]:
                    mid = gap.interpolate(0.5, normalized=True)
                    worst_by_net[t.net] = (length, (float(mid.x), float(mid.y)))

        for net, (cross_len, loc) in sorted(worst_by_net.items()):
            ctx.audit.record(
                "LAY_HS_PLANE_SPLIT_CROSSING",
                cross_len,
                net=net,
                layer=layer,
                loc=loc,
                ref_layers=used_ref_layers,
                crossing_length_mm=round(cross_len, 3),
            )


# ---------------------------------------------------------------------------
# 10. LAY_RETURN_VIA_DISTANCE — 高速换层伴随回流地过孔距 (Default OFF)
# ---------------------------------------------------------------------------


def check_return_via_distance(ctx: LayoutContext) -> None:
    """Check distance from high-speed layer-transition vias to nearest GND return via."""
    limit = LAYOUT_LIMITS["LAY_RETURN_VIA_DISTANCE"]
    if not limit.enabled:
        return

    hs_nets, _, _ = _hs_and_diff_nets(ctx)
    if not hs_nets:
        return

    layer_idx = {name: i for i, name in enumerate(ctx.copper.layers)}

    hs_vias: list[tuple[Any, int, int]] = []
    gnd_vias: list[tuple[Any, int, int]] = []

    for v in ctx.board.vias:
        if v.drill_mm <= 0 or v.start_layer not in layer_idx or v.end_layer not in layer_idx:
            continue
        a, b = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
        if a == b:
            continue
        if v.net in ctx.grounds:
            gnd_vias.append((v, a, b))
        elif not v.is_tht_pad and v.net in hs_nets:
            hs_vias.append((v, a, b))

    if not hs_vias:
        return

    # Fallback sentinel distance when no qualifying GND via exists.
    sentinel_mm = 99.9
    if ctx.copper._outline_bounds is not None:
        ox0, oy0, ox1, oy1 = ctx.copper._outline_bounds
        sentinel_mm = min(99.9, max(limit.value + 10.0, math.hypot(ox1 - ox0, oy1 - oy0)))

    seen_locs: set[tuple[str, float, float]] = set()
    for sv, sa, sb in hs_vias:
        lkey = (sv.net, round(sv.x_mm, 3), round(sv.y_mm, 3))
        if lkey in seen_locs:
            continue
        seen_locs.add(lkey)

        best_d = float("inf")
        best_gnd_net = ""
        for gv, ga, gb in gnd_vias:
            # Ground via must span overlapping layers to stitch reference planes.
            if gb < sa or ga > sb:
                continue
            d = math.hypot(sv.x_mm - gv.x_mm, sv.y_mm - gv.y_mm)
            if d < best_d:
                best_d = d
                best_gnd_net = gv.net

        missing = best_d == float("inf")
        measured = sentinel_mm if missing else best_d
        ctx.audit.record(
            "LAY_RETURN_VIA_DISTANCE",
            measured,
            net=sv.net,
            layer=sv.start_layer,
            loc=(sv.x_mm, sv.y_mm),
            start_layer=sv.start_layer,
            end_layer=sv.end_layer,
            nearest_gnd_net=best_gnd_net,
            missing_gnd_via=missing,
        )


# ---------------------------------------------------------------------------
# 11. LAY_HS_STUB_LENGTH — 高速信号分支残桩（Stub）长 (Default OFF)
# ---------------------------------------------------------------------------


def check_hs_stub_length(ctx: LayoutContext) -> None:
    """Detect dangling stubs or testpoint branches on high-speed / clock nets."""
    limit = LAYOUT_LIMITS["LAY_HS_STUB_LENGTH"]
    if not limit.enabled:
        return

    hs_nets, _, _ = _hs_and_diff_nets(ctx)
    if not hs_nets:
        return

    traces_by_net: dict[str, list[Any]] = defaultdict(list)
    for t in ctx.board.traces:
        if t.width_mm > 0 and t.layer in ctx.copper.z and t.net in hs_nets:
            traces_by_net[t.net].append(t)

    vias_by_net: dict[str, list[Any]] = defaultdict(list)
    for v in ctx.board.vias:
        if v.drill_mm > 0 and v.net in hs_nets:
            vias_by_net[v.net].append(v)

    pads_by_net: dict[str, list[Any]] = defaultdict(list)
    for p in ctx.pads:
        if p.net in hs_nets:
            pads_by_net[p.net].append(p)

    layer_idx = {name: i for i, name in enumerate(ctx.copper.layers)}

    def _add_edge(
        graph: dict[tuple[str, float, float], dict[tuple[str, float, float], float]],
        u: tuple[str, float, float],
        v: tuple[str, float, float],
        length: float,
    ) -> None:
        if u == v:
            return
        prev = graph[u].get(v)
        if prev is None or length < prev:
            graph[u][v] = length
            graph[v][u] = length

    for net, traces in sorted(traces_by_net.items()):
        if len(traces) < 2:
            continue

        # Collect all segment endpoints and via coordinates per layer for T-junction splitting.
        pts_by_layer: dict[str, set[tuple[float, float]]] = defaultdict(set)
        for t in traces:
            pts_by_layer[t.layer].add(_qpt(t.start_mm))
            pts_by_layer[t.layer].add(_qpt(t.end_mm))
        for v in vias_by_net.get(net, ()):
            if v.start_layer in layer_idx and v.end_layer in layer_idx:
                a, b = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
                vq = _qpt((v.x_mm, v.y_mm))
                for lyr in ctx.copper.layers[a : b + 1]:
                    pts_by_layer[lyr].add(vq)

        # Build undirected graph: node = (layer, qx, qy), adj[node] -> dict[nbr, length_mm]
        adj: dict[tuple[str, float, float], dict[tuple[str, float, float], float]] = defaultdict(
            dict
        )

        for t in traces:
            qa, qb = _qpt(t.start_mm), _qpt(t.end_mm)
            if qa == qb:
                continue
            dx = qb[0] - qa[0]
            dy = qb[1] - qa[1]
            seg_len = math.hypot(dx, dy)
            if seg_len < 1e-4:
                continue
            ux, uy = dx / seg_len, dy / seg_len
            tol = max(0.05, t.width_mm * 0.5 + 0.02)

            # Split segment at any interior point belonging to another trace or via.
            splits: list[tuple[float, tuple[float, float]]] = [(0.0, qa), (seg_len, qb)]
            for pt in pts_by_layer[t.layer]:
                if pt in (qa, qb):
                    continue
                rx = pt[0] - qa[0]
                ry = pt[1] - qa[1]
                proj = rx * ux + ry * uy
                if proj <= 1e-3 or proj >= seg_len - 1e-3:
                    continue
                perp = abs(rx * (-uy) + ry * ux)
                if perp <= tol:
                    splits.append((proj, pt))
            splits.sort(key=lambda item: item[0])
            for (_, p0), (_, p1) in zip(splits, splits[1:], strict=False):
                d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if d > 1e-5:
                    _add_edge(adj, (t.layer, p0[0], p0[1]), (t.layer, p1[0], p1[1]), d)

        # Add vertical via edges connecting layers.
        for v in vias_by_net.get(net, ()):
            if v.start_layer not in layer_idx or v.end_layer not in layer_idx:
                continue
            a, b = sorted((layer_idx[v.start_layer], layer_idx[v.end_layer]))
            vq = _qpt((v.x_mm, v.y_mm))
            span_lyrs = ctx.copper.layers[a : b + 1]
            v_nodes = []
            for lyr in span_lyrs:
                vn = (lyr, vq[0], vq[1])
                if vn in adj:
                    v_nodes.append(vn)
            for u, w in zip(v_nodes, v_nodes[1:], strict=False):
                _add_edge(adj, u, w, 0.0)

        # Classify terminal nodes (fitted non-testpoint pads) vs testpoint nodes.
        terminal_nodes: set[tuple[str, float, float]] = set()
        tp_nodes: set[tuple[str, float, float]] = set()
        net_pads = pads_by_net.get(net, ())
        for node in adj:
            n_lyr, nx, ny = node
            for p in net_pads:
                if p.drill_mm <= 0 and p.layer != n_lyr:
                    continue
                rad = 0.5 * max(p.width_mm, p.height_mm, p.drill_mm) + 0.10
                if math.hypot(nx - p.x_mm, ny - p.y_mm) <= rad:
                    if _TESTPOINT_REF_RE.match(p.refdes or ""):
                        tp_nodes.add(node)
                    else:
                        terminal_nodes.add(node)

        # Walk back from every non-terminal degree-1 leaf to nearest branch (deg >= 3) or terminal.
        for leaf, nbrs in sorted(adj.items()):
            if len(nbrs) != 1 or leaf in terminal_nodes:
                continue
            cur = leaf
            prev = None
            stub_len = 0.0
            reached_branch = False
            visited = {leaf}
            while True:
                next_cands = [n for n in adj[cur] if n != prev]
                if not next_cands:
                    break
                nxt = next_cands[0]
                stub_len += adj[cur][nxt]
                if nxt in visited:
                    break
                visited.add(nxt)
                if len(adj[nxt]) >= 3 or nxt in terminal_nodes:
                    reached_branch = True
                    break
                if len(adj[nxt]) == 1:
                    break
                prev, cur = cur, nxt

            if reached_branch and stub_len > 1e-4:
                ctx.audit.record(
                    "LAY_HS_STUB_LENGTH",
                    stub_len,
                    net=net,
                    layer=leaf[0],
                    loc=(leaf[1], leaf[2]),
                    stub_length_mm=round(stub_len, 3),
                    is_testpoint=(leaf in tp_nodes),
                )


# ---------------------------------------------------------------------------
# 12. LAY_DIFF_INTRA_SKEW — 差分对内等长偏差 (Default OFF)
# ---------------------------------------------------------------------------


def check_diff_intra_skew(ctx: LayoutContext) -> None:
    """Check intra-pair length skew |L_P - L_N| for differential pairs."""
    limit = LAYOUT_LIMITS["LAY_DIFF_INTRA_SKEW"]
    if not limit.enabled:
        return

    _, _, pairs = _hs_and_diff_nets(ctx)
    if not pairs:
        return

    trace_len: dict[str, float] = defaultdict(float)
    rep_trace: dict[str, tuple[float, str, tuple[float, float]]] = {}
    for t in ctx.board.traces:
        if t.width_mm <= 0 or t.layer not in ctx.copper.z or is_unassigned_net_name(t.net):
            continue
        seg_len = math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1])
        trace_len[t.net] += seg_len
        cur = rep_trace.get(t.net)
        if cur is None or seg_len > cur[0]:
            mid = (0.5 * (t.start_mm[0] + t.end_mm[0]), 0.5 * (t.start_mm[1] + t.end_mm[1]))
            rep_trace[t.net] = (seg_len, t.layer, mid)

    via_len: dict[str, float] = defaultdict(float)
    for v in ctx.board.vias:
        if v.is_tht_pad or v.drill_mm <= 0 or is_unassigned_net_name(v.net):
            continue
        za = ctx.copper.z.get(v.start_layer)
        zb = ctx.copper.z.get(v.end_layer)
        if za is not None and zb is not None:
            via_len[v.net] += abs(zb - za)

    for pair_name, pos_net, neg_net in sorted(pairs):
        l_pos = trace_len.get(pos_net, 0.0) + via_len.get(pos_net, 0.0)
        l_neg = trace_len.get(neg_net, 0.0) + via_len.get(neg_net, 0.0)
        if l_pos <= 0.0 or l_neg <= 0.0:
            continue
        skew = abs(l_pos - l_neg)
        rep = rep_trace.get(pos_net) or rep_trace.get(neg_net)
        if rep is None:
            continue
        _, rep_layer, rep_loc = rep
        ctx.audit.record(
            "LAY_DIFF_INTRA_SKEW",
            skew,
            net=pos_net,
            layer=rep_layer,
            loc=rep_loc,
            pair_name=pair_name,
            pos_net=pos_net,
            neg_net=neg_net,
            pos_length_mm=round(l_pos, 3),
            neg_length_mm=round(l_neg, 3),
            skew_mm=round(skew, 3),
        )

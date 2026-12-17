"""Geometry-only surge-order and local high-frequency return checks."""

from __future__ import annotations

import math
import re
from itertools import combinations

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.net_classification import classify_high_speed_net_name
from eprjphys.core.passive_fields import capacitor_fields
from eprjphys.core.power_components import nets, resistor, supply_pin

from .layout_copper import xy
from .layout_model import ICS, description, pad_key


def _simple_planar_area(pts_2d: list[tuple[float, float]]) -> float | None:
    """Exact shoelace area if closed 2D polyline has no self-crossings, else None."""
    segs = [(a, b) for a, b in zip(pts_2d[:-1], pts_2d[1:], strict=True) if a != b]
    m = len(segs)
    if m < 3:
        return 0.0
    if m > 24 or segs[0][0] != segs[-1][1]:
        return None
    for idx_a in range(m):
        (ax, ay), (bx, by) = segs[idx_a]
        abx, aby = bx - ax, by - ay
        for idx_b in range(idx_a + 1, m):
            if idx_b == idx_a + 1 or (idx_a == 0 and idx_b == m - 1):
                continue
            (cx, cy), (dx, dy) = segs[idx_b]
            cdx, cdy = dx - cx, dy - cy
            d1 = abx * (cy - ay) - aby * (cx - ax)
            d2 = abx * (dy - ay) - aby * (dx - ax)
            if (d1 >= -1e-11 and d2 <= 1e-11) or (d1 <= 1e-11 and d2 >= -1e-11):
                d3 = cdx * (ay - cy) - cdy * (ax - cx)
                d4 = cdx * (by - cy) - cdy * (bx - cx)
                if (d3 >= -1e-11 and d4 <= 1e-11) or (d3 <= 1e-11 and d4 >= -1e-11):
                    return None
    two_a = sum(ax * by - bx * ay for (ax, ay), (bx, by) in segs)
    return 0.5 * abs(two_a)


def loop_area(points):
    """Norm of three projected envelopes; opposite lobes must not cancel.

    The two package links close the loop, not electrically routed PCB arcs.
    For a simple planar loop this equals its area in any orientation.
    """
    areas = []
    for i, j in combinations(range(3), 2):
        pts_2d = [(p[i], p[j]) for p in points]
        fast_a = _simple_planar_area(pts_2d)
        if fast_a is not None:
            if fast_a > 0.0:
                areas.append(fast_a)
            continue
        line = sh.LineString(pts_2d)
        if line.length:
            faces = sh.polygonize(sh.get_parts(sh.node(line)))
            areas.append(faces.area)
    return math.hypot(*areas)


def _supplies(ctx, ref):
    for pad in ctx.pad_map[ref]:
        if pad.net in ctx.grounds | ctx.switch:
            continue
        pin = ctx.pin.get((ref, pad.pin))
        if not pin or pin.electrical_type == "power_out":
            continue
        label = ctx.function(pad)
        if label.startswith(("VBAT", "VREF", "VOUT")) or label in {"OUT", "VO", "EN", "CE"}:
            continue
        if (
            supply_pin(pin)
            or (label in {"PVIN", "AVIN", "VDD", "VCC"} and pad.net in ctx.rails)
            or (pad.net in ctx.rails and (not label or label.isdigit()))
        ):
            yield pad


def _capacitors(ctx, net, gnd):
    """Separate evidence of absence from absent metadata."""
    unknown = False
    candidates = []
    models = ctx.intent.models.get("capacitors", {})
    for part in ctx.attached[net]:
        if part.kind != "capacitor" or nets(part) != {net, gnd}:
            continue
        fields = capacitor_fields(part.placement) if part.placement else None
        model = models.get(part.ref, {}) if isinstance(models, dict) else {}
        value = model.get("nominal_f") if isinstance(model, dict) else None
        if not isinstance(value, (int, float)) or value <= 0:
            value = fields.nominal if fields else None
        if not value:
            unknown = True
            continue
        if not (1e-9 <= value <= 22.00001e-6) or re.search(
            "TANTAL|ELECTROLY|钽电容|电解", description(part)
        ):
            continue
        for a in ctx.pads_for(part.ref, net):
            for b in ctx.pads_for(part.ref, gnd):
                candidates.append((a, b))
    return candidates, unknown


def _best_loop(ctx, supply, ground, caps, *, exact=False):
    s_xy = xy(supply)
    g_xy = xy(ground)
    z_map = getattr(ctx.copper, "z", None)
    s_z = z_map.get(supply.layer) if (z_map and not supply.drill_mm) else None
    g_z = z_map.get(ground.layer) if (z_map and not ground.drill_mm) else None
    pg_lb = (
        math.hypot(s_xy[0] - g_xy[0], s_xy[1] - g_xy[1], s_z - g_z)
        if (s_z is not None and g_z is not None)
        else math.dist(s_xy, g_xy)
    )

    def _pad_3d_lb(p_src, src_xy, src_z, p_dst):
        dx = src_xy[0] - p_dst.x_mm
        dy = src_xy[1] - p_dst.y_mm
        if src_z is not None and z_map and not p_dst.drill_mm:
            dz = src_z - z_map.get(p_dst.layer, src_z)
            return math.hypot(dx, dy, dz)
        return math.hypot(dx, dy)

    def _pair_ab_lb(a_p, b_p):
        dx = a_p.x_mm - b_p.x_mm
        dy = a_p.y_mm - b_p.y_mm
        if z_map and not a_p.drill_mm and not b_p.drill_mm:
            za = z_map.get(a_p.layer)
            zb = z_map.get(b_p.layer)
            if za is not None and zb is not None:
                return math.hypot(dx, dy, za - zb)
        return math.hypot(dx, dy)

    def bound(pair):
        a, b = pair
        return (
            _pad_3d_lb(supply, s_xy, s_z, a)
            + _pad_3d_lb(ground, g_xy, g_z, b)
            + _pair_ab_lb(a, b)
        )

    route_fn = (
        getattr(ctx.copper, "route_exact", ctx.copper.route) if exact else ctx.copper.route
    )
    conn_fn = None if exact else getattr(ctx.copper, "is_pair_connected", None)
    if conn_fn is not None:
        caps = [
            pair
            for pair in caps
            if conn_fn(supply.net, supply, pair[0]) and conn_fn(ground.net, ground, pair[1])
        ]
        if not caps:
            return None
    ordered_caps = sorted(caps, key=bound)
    ds_row = None
    dg_row = None
    nw_s = None
    nw_g = None
    unb_s = False
    unb_g = False
    lim_s = 0.0
    lim_g = 0.0
    if not exact:
        routes_map = getattr(ctx.copper, "_routes", None)
        nw_s = routes_map.get(supply.net) if routes_map else None
        nw_g = routes_map.get(ground.net) if routes_map else None
        r_s = nw_s.roots.get(supply) if nw_s is not None else None
        r_g = nw_g.roots.get(ground) if nw_g is not None else None
        if r_s is not None:
            ds_row, _, unb_s, lim_s = r_s
        if r_g is not None:
            dg_row, _, unb_g, lim_g = r_g
        if len(ordered_caps) >= 3 and (ds_row is not None or dg_row is not None):
            def _graph_est(pair):
                a_p, b_p = pair
                a_xy, b_xy = xy(a_p), xy(b_p)
                if ds_row is not None and nw_s is not None:
                    a_ns = nw_s.ports.get(a_p, ())
                    da = min((float(ds_row[k]) for k in a_ns), default=math.inf)
                else:
                    da = math.dist(s_xy, a_xy)
                if dg_row is not None and nw_g is not None:
                    b_ns = nw_g.ports.get(b_p, ())
                    db = min((float(dg_row[k]) for k in b_ns), default=math.inf)
                else:
                    db = math.dist(b_xy, g_xy)
                return da + db + math.dist(a_xy, b_xy)

            seed_idx = min(range(len(ordered_caps)), key=lambda idx: _graph_est(ordered_caps[idx]))
            if seed_idx > 0 and math.isfinite(_graph_est(ordered_caps[seed_idx])):
                seed_pair = ordered_caps[seed_idx]
                ordered_caps = [seed_pair, *ordered_caps[:seed_idx], *ordered_caps[seed_idx + 1 :]]

    # Keil & Gutwin (1992) universal 2D Delaunay triangulation stretch bound: <= 2*pi/(3*cos(pi/6))
    cdt_inv = 0.41
    best_total = None
    best_key = None
    best_payload = None
    for idx_c, (a, b) in enumerate(ordered_caps):
        lb_pair = bound((a, b)) + pg_lb
        if best_total is not None and lb_pair > best_total + 1e-9:
            if idx_c == 0:
                continue
            break
        da_lb = _pad_3d_lb(supply, s_xy, s_z, a)
        db_lb = _pad_3d_lb(ground, g_xy, g_z, b)
        if ds_row is not None and nw_s is not None:
            a_ns = nw_s.ports.get(a, ())
            if not a_ns:
                continue
            da_g = min(float(ds_row[k]) for k in a_ns)
            if not math.isfinite(da_g):
                if unb_s:
                    continue
                da_lb = max(da_lb, lim_s * cdt_inv)
            else:
                da_lb = max(da_lb, da_g * cdt_inv)
        if dg_row is not None and nw_g is not None:
            b_ns = nw_g.ports.get(b, ())
            if not b_ns:
                continue
            db_g = min(float(dg_row[k]) for k in b_ns)
            if not math.isfinite(db_g):
                if unb_g:
                    continue
                db_lb = max(db_lb, lim_g * cdt_inv)
            else:
                db_lb = max(db_lb, db_g * cdt_inv)
        ab_lb = _pair_ab_lb(a, b)
        if best_total is not None and da_lb + db_lb + ab_lb + pg_lb > best_total + 1e-9:
            continue
        out = route_fn(supply, a)
        if not out:
            continue
        if (
            best_total is not None
            and out.length + db_lb + ab_lb + pg_lb
            > best_total + 1e-9
        ):
            continue
        ret = route_fn(ground, b)
        if not ret:
            continue
        total = float(out.length + ret.length + math.dist(out.points[-1], ret.points[-1]))
        total += float(math.dist(out.points[0], ret.points[0]))
        key = (total, pad_key(a), pad_key(b))
        if best_key is None or key < best_key:
            best_total = total
            best_key = key
            best_payload = (a, out, ret)
    if best_payload is None or best_total is None:
        return None
    a, out, ret = best_payload
    points = tuple(out.points) + tuple(reversed(ret.points)) + (out.points[0],)
    area = loop_area(points)
    return dict(
        capacitor=a.refdes,
        ground_pin=ground.pin,
        ground_net=ground.net,
        power_mm=round(out.length, 6),
        return_mm=round(ret.length, 6),
        connection_mm=round(best_total - out.length - ret.length, 6),
        length_mm=round(best_total, 6),
        area_mm2=round(area, 6),
        layer_changes=out.hops + ret.hops,
        sparse=out.sparse or ret.sparse,
    )


def check_decoupling(ctx):
    """Use the nearest physical ground pin in the supply's return domain."""
    audit = ctx.audit
    by_net = {}
    tasks = []
    for ref, part in ctx.parts.items():
        if part.kind not in ICS:
            continue
        for p in _supplies(ctx, ref):
            rail = ctx.intent.get_rail(p.net)
            domain = rail.return_gnd_net if rail else None
            grounds = ctx.grounds_for(ref, domain, terminals=True)
            if not grounds:
                audit.skipped["missing_ground_pin"] += 1
                continue
            # A converter bonded to the same GND with both PGND and AGND
            # uses its nearest physical return, not the first pad in the file.
            g = min(grounds, key=lambda q: (math.dist(xy(q), xy(p)), pad_key(q)))
            ctx.rails.add(p.net)
            key = p.net, g.net
            if key not in by_net:
                by_net[key] = _capacitors(ctx, *key)
            caps, unknown = by_net[key]
            tasks.append((ref, p, g, key, caps, unknown))

    los_fn = getattr(ctx.copper, "_direct_los_route", None)
    pre_solids = getattr(ctx.copper, "_solids", None)
    pre_routes = getattr(ctx.copper, "_routes", None)
    pre_loops = {}
    supply_sources_by_net = {}
    gnd_sources_by_net = {}
    for idx_t, (_, p, g, _, caps, _) in enumerate(tasks):
        if not caps:
            continue
        can_try_los = los_fn is not None and (
            pre_solids is None
            or (pre_routes is not None and p.net in pre_routes)
            or (not p.drill_mm and (p.net, p.layer) in pre_solids)
        )
        if can_try_los:
            z_m = getattr(ctx.copper, "z", None)
            pxy, gxy = xy(p), xy(g)
            pz = z_m.get(p.layer) if (z_m and not p.drill_mm) else None
            gz = z_m.get(g.layer) if (z_m and not g.drill_mm) else None
            pg_lb0 = (
                math.hypot(pxy[0] - gxy[0], pxy[1] - gxy[1], pz - gz)
                if (pz is not None and gz is not None)
                else math.dist(pxy, gxy)
            )

            def _c_lb(pair_c, _pxy=pxy, _gxy=gxy, _pz=pz, _gz=gz, _zm=z_m):
                ca, cb = pair_c
                da = (
                    math.hypot(
                        _pxy[0] - ca.x_mm, _pxy[1] - ca.y_mm, _pz - _zm.get(ca.layer, _pz)
                    )
                    if (_pz is not None and _zm and not ca.drill_mm)
                    else math.hypot(_pxy[0] - ca.x_mm, _pxy[1] - ca.y_mm)
                )
                db = (
                    math.hypot(
                        _gxy[0] - cb.x_mm, _gxy[1] - cb.y_mm, _gz - _zm.get(cb.layer, _gz)
                    )
                    if (_gz is not None and _zm and not cb.drill_mm)
                    else math.hypot(_gxy[0] - cb.x_mm, _gxy[1] - cb.y_mm)
                )
                dab = (
                    math.hypot(
                        ca.x_mm - cb.x_mm,
                        ca.y_mm - cb.y_mm,
                        _zm.get(ca.layer, 0.0) - _zm.get(cb.layer, 0.0),
                    )
                    if (_zm and not ca.drill_mm and not cb.drill_mm)
                    else math.hypot(ca.x_mm - cb.x_mm, ca.y_mm - cb.y_mm)
                )
                return da + db + dab

            ordered_c = sorted(caps, key=_c_lb)
            max_los_k = min(len(ordered_c), 3)
            best_los = None
            best_los_tot = math.inf
            min_non_los_lb = math.inf
            stopped_at = max_los_k
            for k_c in range(max_los_k):
                ak, bk = ordered_c[k_c]
                lb_k = _c_lb((ak, bk)) + pg_lb0
                if best_los is not None and lb_k >= min(best_los_tot, min_non_los_lb) - 1e-9:
                    stopped_at = k_c
                    break
                out_k = los_fn(p, ak)
                ret_k = los_fn(g, bk) if out_k is not None else None
                if out_k is None or ret_k is None:
                    if lb_k < min_non_los_lb:
                        min_non_los_lb = lb_k
                    if best_los is not None and best_los_tot <= min_non_los_lb + 1e-9:
                        stopped_at = k_c + 1
                        break
                    continue
                tot_k = float(
                    out_k.length
                    + ret_k.length
                    + math.dist(out_k.points[-1], ret_k.points[-1])
                    + math.dist(out_k.points[0], ret_k.points[0])
                )
                uk = (tot_k, pad_key(ak), pad_key(bk))
                if best_los is None or uk < best_los[0]:
                    best_los_tot = tot_k
                    best_los = (uk, ak, out_k, ret_k)
            next_untested_lb = (
                _c_lb(ordered_c[stopped_at]) + pg_lb0
                if stopped_at < len(ordered_c)
                else math.inf
            )
            cert_lb = min(min_non_los_lb, next_untested_lb)
            if best_los is not None and best_los_tot <= cert_lb + 1e-9:
                _, a_best, out_b, ret_b = best_los
                pts_b = tuple(out_b.points) + tuple(reversed(ret_b.points)) + (out_b.points[0],)
                pre_loops[idx_t] = dict(
                    capacitor=a_best.refdes,
                    ground_pin=g.pin,
                    ground_net=g.net,
                    power_mm=round(out_b.length, 6),
                    return_mm=round(ret_b.length, 6),
                    connection_mm=round(best_los_tot - out_b.length - ret_b.length, 6),
                    length_mm=round(best_los_tot, 6),
                    area_mm2=round(loop_area(pts_b), 6),
                    layer_changes=out_b.hops + ret_b.hops,
                    sparse=out_b.sparse or ret_b.sparse,
                )
                continue
        supply_sources_by_net.setdefault(p.net, []).append(p)
        gnd_sources_by_net.setdefault(g.net, []).append(g)
    prep_nw = getattr(ctx.copper, "prepare_networks", None)
    if prep_nw is not None and supply_sources_by_net:
        prep_nw(supply_sources_by_net.keys())
    for s_net, s_pads in supply_sources_by_net.items():
        if len(s_pads) >= 4:
            ctx.copper.prepare_sources(s_net, s_pads, limit=14.5)
    for g_net, g_pads in gnd_sources_by_net.items():
        if len(g_pads) >= 6:
            ctx.copper.prepare_sources(g_net, g_pads, limit=14.5)

    len_lim_val = LAYOUT_LIMITS["LAY_DECOUPLING_LENGTH"].value
    for idx_t, (ref, p, g, key, caps, unknown) in enumerate(tasks):
        if not caps and unknown:
            audit.skipped["unresolved_capacitance"] += 1
            continue
        audit.record(
            "LAY_DECOUPLING_MISSING",
            len({c.refdes for c, _ in caps}),
            pad=p,
            ground_pin=g.pin,
            ground_net=g.net,
        )
        if not caps:
            continue
        loop = pre_loops.get(idx_t) if idx_t in pre_loops else _best_loop(ctx, p, g, caps)
        if loop and abs(loop["length_mm"] - len_lim_val) <= 0.12:
            loop = _best_loop(ctx, p, g, caps, exact=True) or loop
        if not loop:
            if unknown or not all(
                any(n == name for n, _ in ctx.copper.lines.keys() | ctx.copper.fills.keys())
                for name in key
            ):
                audit.skipped["unresolved_return_copper"] += 1
                continue
            audit.record(
                "LAY_DECOUPLING_OPEN",
                0,
                pad=p,
                ground_pin=g.pin,
                ground_net=g.net,
                capacitors=sorted({c.refdes for c, _ in caps}),
            )
            continue
        if unknown and (
            LAYOUT_LIMITS["LAY_DECOUPLING_LENGTH"].tripped(loop["length_mm"])
            or LAYOUT_LIMITS["LAY_DECOUPLING_AREA"].tripped(loop["area_mm2"])
        ):
            # An unlabelled nearby capacitor could close a much shorter loop.
            # Do not advise moving an identified bulk part in its place.
            audit.skipped["unresolved_capacitance"] += 1
            continue
        audit.checked["LAY_DECOUPLING_OPEN"] += 1
        audit.loops.append(dict(refdes=ref, pin=p.pin, net=p.net, **loop))
        # One actionable finding per pair. Include both measurements even
        # when both limits trip; do not flood the board with duplicate fixes.
        if LAYOUT_LIMITS["LAY_DECOUPLING_LENGTH"].tripped(loop["length_mm"]):
            audit.record("LAY_DECOUPLING_LENGTH", loop["length_mm"], pad=p, **loop)
            audit.checked["LAY_DECOUPLING_AREA"] += 1
        else:
            audit.checked["LAY_DECOUPLING_LENGTH"] += 1
            audit.record("LAY_DECOUPLING_AREA", loop["area_mm2"], pad=p, **loop)


_CLAMP = re.compile(
    r"(?<![A-Z0-9])(?:TVS|ESD|USBLC|RCLAMP|PESD|TPD\d)|浪涌保护|静电防护|静电保护|瞬态抑制|"
    r"(?:EMI|EMC|FEED.?THROUGH)[\s_-]*FILTER|接口滤波|穿心电容"
)


def _is_shunt(ctx, part):
    if not ctx.grounds_for(part.ref):
        return False
    # A generic diode or an arbitrary capacitor on an interface is not proof
    # of protection. Do not treat steering diodes or the crystal load as TVS.
    return bool(_CLAMP.search(description(part))) and part.kind not in {
        "connector",
        "clock_source",
        "mcu_soc",
    }


def _channels(ctx, net):
    """Join endpoints through at most one verified inline filter channel.

    The opposite side must actually reach its endpoint. A collapse to the
    local land would get the stub right but give a false arrival order. Keep
    the remote trace and approximate the device itself by its land spacing.
    """
    for part in ctx.attached[net]:
        if _is_shunt(ctx, part):
            continue
        if part.kind == "connector" or part.kind in ICS:
            for pad in ctx.pads_for(part.ref, net):
                yield part, pad, pad, 0.0, False
            continue
        if part.kind not in {"cm_choke", "inductor_bead", "resistor"}:
            continue
        if part.kind == "resistor":
            ohms = resistor(part)
            if ohms is None or not 0 <= ohms <= 200:
                continue
        for pair in part.channels():
            if net not in pair:
                continue
            other = next(n for n in pair if n != net)
            if other in ctx.grounds | ctx.rails:
                continue
            near, far = ctx.pads_for(part.ref, net), ctx.pads_for(part.ref, other)
            if len(near) != 1 or len(far) != 1:
                ctx.audit.skipped["filter_channel_ambiguous"] += 1
                continue
            across = math.dist(xy(near[0]), xy(far[0]))
            for end in ctx.attached[other]:
                if end.kind not in ICS | {"connector"} or _is_shunt(ctx, end):
                    continue
                for pad in ctx.pads_for(end.ref, other):
                    path = ctx.copper.route(far[0], pad)
                    if not path:
                        ctx.audit.skipped["filter_unrouted"] += 1
                        continue
                    yield end, near[0], pad, across + path.length, path.sparse


def _return_to_connector(ctx, entry, chip, guard, best_cache=None):
    if best_cache is None:
        best_cache = {}

    def best(ref, target):
        ckey = (ref, target)
        if ckey in best_cache:
            return best_cache[ckey]
        pads = ctx.grounds_for(ref, target.net, terminals=True)
        best_len = ctx.copper.min_route_length(target, pads)
        best_cache[ckey] = best_len
        return best_len

    entry_grounds = list(ctx.grounds_for(entry.ref))
    if not entry_grounds:
        return None
    guard_grounds_by_net = {}
    chip_grounds_by_net = {}
    for t in entry_grounds:
        if t.net not in guard_grounds_by_net:
            guard_grounds_by_net[t.net] = list(
                ctx.grounds_for(guard.ref, t.net, terminals=True)
            )
            chip_grounds_by_net[t.net] = list(
                ctx.grounds_for(chip.ref, t.net, terminals=True)
            )

    def _guard_lb(t):
        gps = guard_grounds_by_net.get(t.net, ())
        if not gps:
            return math.inf
        tx, ty = xy(t)
        return min(math.hypot(gp.x_mm - tx, gp.y_mm - ty) for gp in gps)

    ordered_targets = sorted(entry_grounds, key=lambda t: (_guard_lb(t), t.pin))
    limit_ret = LAYOUT_LIMITS["LAY_PROTECTION_RETURN"]
    min_lb_fn = getattr(ctx.copper, "min_connected_3d_lb", None)
    if min_lb_fn is not None:
        lb_cands = []
        best_a = None
        for target in ordered_targets:
            if not guard_grounds_by_net.get(target.net) or not chip_grounds_by_net.get(target.net):
                continue
            if best_a is not None and _guard_lb(target) > best_a + 1e-12:
                break
            b_lb = min_lb_fn(target, chip_grounds_by_net[target.net])
            if b_lb is None:
                continue
            a = best(guard.ref, target)
            if a is None:
                continue
            if best_a is None or a < best_a:
                best_a = a
            if a <= best_a + 1e-12:
                lb_cands.append((a, b_lb, target))
        if not lb_cands:
            return None
        top_cands = [c for c in lb_cands if c[0] <= best_a + 1e-12]
        if all(not limit_ret.tripped(a_c - blb_c) for a_c, blb_c, _ in top_cands):
            a_w, blb_w, t_w = min(top_cands, key=lambda c: (c[0], c[1], c[2].pin))
            return (a_w, blb_w, t_w.pin)
        best_tuple = None
        for a_c, _, t_c in top_cands:
            b_c = best(chip.ref, t_c)
            if b_c is not None:
                cand = (a_c, b_c, t_c.pin)
                if best_tuple is None or cand < best_tuple:
                    best_tuple = cand
        return best_tuple

    best_tuple = None
    for target in ordered_targets:
        if not guard_grounds_by_net.get(target.net):
            continue
        if best_tuple is not None and _guard_lb(target) > best_tuple[0] + 1e-12:
            break
        a = best(guard.ref, target)
        if a is None:
            continue
        if best_tuple is not None and a > best_tuple[0] + 1e-12:
            continue
        b = best(chip.ref, target)
        if b is not None:
            cand = (a, b, target.pin)
            if best_tuple is None or cand < best_tuple:
                best_tuple = cand
    # Both discharge paths must terminate at the same accessible reference.
    return best_tuple


def check_protection(ctx):
    if not getattr(ctx.copper, "_prewarmed", False):
        pour_nets = set(ctx.grounds) | set(ctx.rails)
        route_nets = set(pour_nets)
        for net, devices in ctx.attached.items():
            if net in ctx.grounds | ctx.switch:
                continue
            if any(_is_shunt(ctx, part) for part in devices):
                route_nets.add(net)
                for part in devices:
                    if part.kind in {"cm_choke", "inductor_bead", "resistor"}:
                        for pair in part.channels():
                            if net in pair:
                                route_nets.update(pair)
        for ref, part in ctx.parts.items():
            if part.kind in ICS:
                for p in _supplies(ctx, ref):
                    route_nets.add(p.net)
                    pour_nets.add(p.net)
        extra_nets = set(ctx.switch)
        for cls in ctx.board.net_classes:
            if cls.interface_profile or cls.target_z0_ohm or cls.target_zdiff_ohm:
                extra_nets.update(cls.nets)
        for n in ctx.copper.nets - ctx.grounds - ctx.rails:
            info = ctx.board.nets.get(n)
            if (info and info.is_high_speed) or classify_high_speed_net_name(
                n, board_net_names=ctx.copper.nets
            ):
                extra_nets.add(n)
        for ref, part in ctx.parts.items():
            if part.kind not in ICS:
                continue
            for p in ctx.pad_map[ref]:
                if re.fullmatch(
                    r"(?:[HL]?PWM|HRPWM|TIM\d+CH)\d*[ABHLN]?", ctx.function(p)
                ) or re.fullmatch(r"(?:[A-Z0-9]+_)?PWM\d*(?:_[ABHLN])?", p.net.upper()):
                    extra_nets.add(p.net)
        extra_nets -= ctx.grounds | ctx.rails
        sens_lyrs = set()
        layers_list = ctx.copper.layers
        for ref, part in ctx.parts.items():
            is_sens = False
            if part.kind == "clock_source":
                p_nodes = nets(part) - ctx.grounds
                if len(p_nodes) == 2 and not (p_nodes & ctx.rails):
                    is_sens = True
            elif part.kind in ICS | {"passive_hub"} and re.search(
                r"VOLTAGE.?REF|PRECISION.?REF|电压基准|基准源|高精度基准|"
                r"\b(?:REF[0-9]{3,5}|ADR[0-9]{3,5}|LM40[34][01]|MAX60\d\d|TL431)",
                description(part),
            ):
                is_sens = True
            if is_sens:
                lvl = ctx.layer(ref)
                if lvl in layers_list:
                    li = layers_list.index(lvl)
                    sens_lyrs.update(layers_list[max(0, li - 1) : li + 2])
        if not sens_lyrs:
            extra_nets = set()
        ctx.copper.prewarm(
            pour_nets,
            route_nets,
            extra_nets=extra_nets,
            sensitive_layers=sens_lyrs or None,
        )
    processed = set()
    return_best_cache = {}
    def _has_connector_reach(net_name, devices):
        if any(p.kind == "connector" and not _is_shunt(ctx, p) for p in devices):
            return True
        for part in devices:
            if _is_shunt(ctx, part) or part.kind not in {"cm_choke", "inductor_bead", "resistor"}:
                continue
            if part.kind == "resistor":
                ohms = resistor(part)
                if ohms is None or not 0 <= ohms <= 200:
                    continue
            for pair in part.channels():
                if net_name not in pair:
                    continue
                other = next(n for n in pair if n != net_name)
                if other in ctx.grounds | ctx.rails:
                    continue
                if any(
                    end.kind == "connector" and not _is_shunt(ctx, end)
                    for end in ctx.attached[other]
                ):
                    return True
        return False

    prep_nw = getattr(ctx.copper, "prepare_networks", None)
    cand_prot = []
    filter_other_nets = set()
    for net, devices in sorted(ctx.attached.items()):
        if net in ctx.grounds | ctx.switch:
            continue
        guards = [part for part in devices if _is_shunt(ctx, part)]
        if not guards or not _has_connector_reach(net, devices):
            continue
        cand_prot.append((net, devices, guards))
        for part in devices:
            if _is_shunt(ctx, part) or part.kind not in {"cm_choke", "inductor_bead", "resistor"}:
                continue
            if part.kind == "resistor":
                ohms = resistor(part)
                if ohms is None or not 0 <= ohms <= 200:
                    continue
            for pair in part.channels():
                if net in pair:
                    other = next(n for n in pair if n != net)
                    if other not in ctx.grounds | ctx.rails:
                        filter_other_nets.add(other)
    if prep_nw is not None and filter_other_nets:
        prep_nw(filter_other_nets)

    net_jobs = []
    for net, _, guards in cand_prot:
        pairs = list(_channels(ctx, net))
        if any(src.kind == "connector" for src, *_ in pairs) and any(
            chp.kind in ICS for chp, *_ in pairs
        ):
            net_jobs.append((net, guards, pairs))

    if prep_nw is not None and net_jobs:
        los_chk = getattr(ctx.copper, "_direct_los_route", None)
        need_nw_nets = []
        for net, guards, pairs in net_jobs:
            if los_chk is None:
                need_nw_nets.append(net)
                continue
            g_taps = [tp for gd in guards for tp in ctx.pads_for(gd.ref, net)]
            conns = [a for s, a, *_ in pairs if s.kind == "connector"]
            chips = [b for c, b, *_ in pairs if c.kind in ICS]
            all_los = True
            for a_p in conns:
                for b_p in chips:
                    if a_p == b_p:
                        continue
                    if los_chk(a_p, b_p) is None:
                        all_los = False
                        break
                    for tp in g_taps:
                        if los_chk(a_p, tp) is None or los_chk(b_p, tp) is None:
                            all_los = False
                            break
                    if not all_los:
                        break
                if not all_los:
                    break
            if not all_los:
                need_nw_nets.append(net)
        if need_nw_nets:
            prep_nw(need_nw_nets)

    conn_gnds = {}
    conn_gnd_max_d = {}
    conn_guard_map = {}
    for _, guards, pairs in net_jobs:
        g_pads_job = [gp for gd in guards for gp in ctx.grounds_for(gd.ref, terminals=True)]
        if not g_pads_job:
            continue
        for source, *_ in pairs:
            if source.kind == "connector":
                conn_guard_map.setdefault(source.ref, []).extend(g_pads_job)
    for c_ref, g_pads_all in conn_guard_map.items():
        c_targets = list(ctx.grounds_for(c_ref))
        if not c_targets:
            continue
        dists_c = []
        for t in c_targets:
            d_t = min(
                (
                    math.hypot(gp.x_mm - t.x_mm, gp.y_mm - t.y_mm)
                    for gp in g_pads_all
                    if gp.net == t.net
                ),
                default=math.inf,
            )
            dists_c.append((d_t, t))
        min_dc = min((d for d, _ in dists_c), default=math.inf)
        if not math.isfinite(min_dc):
            continue
        keep_cut = min_dc * 1.6 + 3.5
        for d_t, t in dists_c:
            if d_t <= keep_cut:
                conn_gnds.setdefault(t.net, []).append(t)
                if keep_cut > conn_gnd_max_d.get(t.net, 0.0):
                    conn_gnd_max_d[t.net] = keep_cut
    for g_net, g_pads in conn_gnds.items():
        lim_g = min(65.0, max(16.0, conn_gnd_max_d.get(g_net, 16.0) * 1.8 + 5.0))
        ctx.copper.prepare_sources(g_net, g_pads, limit=lim_g)

    for net, guards, pairs in net_jobs:
        guard_taps = [(gd, tuple(ctx.pads_for(gd.ref, net))) for gd in guards]
        for source, a, start, before, first_sparse in pairs:
            if source.kind != "connector":
                continue
            for chip, b, end, after, last_sparse in pairs:
                if chip.kind not in ICS or a == b:
                    continue
                if (
                    all((source.ref, chip.ref, net, gd.ref) in processed for gd in guards)
                    and ctx.copper.is_pair_connected(net, a, b)
                    and any(
                        ctx.copper.is_pair_connected(net, a, tap)
                        for _, taps in guard_taps
                        for tap in taps
                    )
                ):
                    continue
                direct = ctx.copper.route(a, b)
                if not direct:
                    ctx.audit.skipped["interface_unrouted"] += 1
                    continue
                candidates = []
                for guard, taps in guard_taps:
                    for tap in taps:
                        left, right = ctx.copper.route(a, tap), ctx.copper.route(b, tap)
                        if not left or not right:
                            continue
                        # For a routed tree this is exactly the T leg; with
                        # parallel paths it is half the detour via the clamp.
                        excess = max(0, (left.length + right.length - direct.length) / 2)
                        candidates.append(
                            (
                                excess,
                                left.length + before,
                                pad_key(tap),
                                guard,
                                tap,
                                right.length + after,
                                left.sparse or right.sparse,
                            )
                        )
                if not candidates:
                    ctx.audit.skipped["protection_unrouted"] += 1
                    continue
                stub, distance, _, guard, tap, right, sparse = min(candidates, key=lambda c: c[:3])
                chip_distance = before + direct.length + after
                key = (source.ref, chip.ref, net, guard.ref)
                if key in processed:
                    continue
                processed.add(key)
                details = dict(
                    connector=source.ref,
                    protected=chip.ref,
                    chip_pin=end.pin,
                    connector_pin=start.pin,
                    inline_mm=round(before + after, 6),
                    sparse=sparse or first_sparse or last_sparse or direct.sparse,
                    entry_mm=round(distance, 6),
                    chip_mm=round(chip_distance, 6),
                    stub_mm=round(stub, 6),
                    tap_to_chip_mm=round(right, 6),
                    branch_mm=round(max(0, distance - stub), 6),
                )
                # A long branch in front of the chip is still a stub, but its
                # actual takeoff isn't after the IC. Keep the wording literal.
                if LAYOUT_LIMITS["LAY_PROTECTION_ORDER"].tripped(distance - chip_distance):
                    ctx.audit.record(
                        "LAY_PROTECTION_ORDER", distance - chip_distance, pad=tap, **details
                    )
                else:
                    ctx.audit.record("LAY_PROTECTION_STUB", stub, pad=tap, **details)
                ret = _return_to_connector(
                    ctx, source, chip, guard, best_cache=return_best_cache
                )
                if ret:
                    via_guard, via_chip, gnd_pin = ret
                    ctx.audit.record(
                        "LAY_PROTECTION_RETURN",
                        via_guard - via_chip,
                        pad=tap,
                        ground_pin=gnd_pin,
                        guard_return_mm=round(via_guard, 6),
                        chip_return_mm=round(via_chip, 6),
                        **details,
                    )
                else:
                    ctx.audit.skipped["protection_ground_unresolved"] += 1

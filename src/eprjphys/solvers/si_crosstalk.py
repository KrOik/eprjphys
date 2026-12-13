"""Indexed parallel overlap search and weakly coupled step-response estimates."""

import math
from collections import defaultdict

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net

from .impedance import (
    _resolve_layer_transmission_geometry,
    detect_differential_pairs,
    is_high_speed_net,
)
from .xs_field_2d import CrossSection2D, solve_cross_section


def _overlap(a, b):
    u = np.subtract(a.end_mm, a.start_mm, dtype=float)
    v = np.subtract(b.end_mm, b.start_mm)
    length = math.hypot(*u)
    if length == 0 or math.hypot(*v) == 0:
        return None
    u /= float(length)
    if abs(u @ v) < 0.996 * math.hypot(*v):
        return None
    low, high = sorted(float(np.subtract(pt, a.start_mm) @ u) for pt in (b.start_mm, b.end_mm))
    low, high = max(low, 0), min(high, length)
    if high <= low:
        return None
    near = a.start_mm + low * u
    far = a.start_mm + high * u
    mid = (near + far) / 2
    offset = LineString([b.start_mm, b.end_mm]).distance(Point(mid))
    return high - low, offset - (a.width_mm + b.width_mm) / 2, near.tolist(), far.tolist()


def scan_crosstalk(board, nets=None, *, rise_ps=None, threshold_pct=1.0, refine=True, top_n=50):
    if (rise_ps is not None and rise_ps <= 0) or threshold_pct < 0:
        raise ValueError("Invalid edge or threshold")
    segments = [
        t
        for t in board.traces
        if t.net
        and t.start_mm != t.end_mm
        and not (is_power_or_supply_net(t.net) or is_ground_like_net(t.net))
    ]
    names = {t.net for t in segments}
    pairs = detect_differential_pairs(sorted(names))
    mates = {a: b for _, p, n in pairs for a, b in ((p, n), (n, p))}
    controlled = (
        set(nets)
        if nets is not None
        else {
            n
            for n in names
            if n in mates
            or is_high_speed_net(n, board)
            or (board.net_class(n) and board.net_class(n).name != "Default")
        }
    )
    controlled.update(mates[n] for n in list(controlled) if n in mates)
    tree = STRtree([LineString([t.start_mm, t.end_mm]) for t in segments])
    z = {}
    depth = 0.0
    for layer in board.ordered_stackup():
        if layer.kind == "copper":
            z[layer.name] = depth + layer.thickness_m * 500
        depth += layer.thickness_m * 1000
    layers = {
        layer: [
            Polygon(p.exterior_mm, p.holes_mm).buffer(0)
            for p in board.polygons_on_layer(layer)
            if is_ground_like_net(p.net) or is_power_or_supply_net(p.net)
        ]
        for layer in z
    }
    rows = []
    cache = {}
    max_width = max((t.width_mm for t in segments), default=0)

    def percentages(kl, kc, delay, rise):
        return 25 * (kl + kc) * min(1, 2 * delay / rise), 50 * (kc - kl) * delay / rise

    for a in segments:
        if a.net not in controlled:
            continue
        g = _resolve_layer_transmission_geometry(board, a.layer)
        h = g.h_mm
        prof = match_interface_profile(a.net, getattr(board.net_class(a.net), "name", ""))
        tr = rise_ps or (prof.rise_ps if prof else 150.0)
        for j in sorted(
            tree.query(
                LineString([a.start_mm, a.end_mm]), predicate="dwithin", distance=5 * h + max_width
            )
        ):
            b = segments[j]
            if b.net in (a.net, mates.get(a.net)):
                continue
            overlap = _overlap(a, b)
            if not overlap:
                continue
            length, gap, start, end = overlap
            broad = a.layer != b.layer
            height = abs(z.get(a.layer, 0) - z.get(b.layer, 0))
            if broad:
                mid = Point(np.mean([start, end], axis=0))
                if (
                    gap >= 0
                    or height <= g.t_mm
                    or any(
                        abs(v - z[a.layer]) + abs(v - z[b.layer]) <= height + 1e-8
                        and layer not in (a.layer, b.layer)
                        and any(p.covers(mid) for p in layers[layer])
                        for layer, v in z.items()
                    )
                ):
                    continue
            elif gap <= 0 or gap > 5 * h:
                continue
            even, odd, _, eps = g.coupled((a.width_mm + b.width_mm) / 2, height if broad else gap)
            k = (even - odd) / (even + odd)
            if broad:
                k = min(0.85, max(k, min(-gap / min(a.width_mm, b.width_mm), 1) * h / (h + height)))
            kl = k
            kc = k * (1 if g.h2_mm or broad else 0.75)
            td = length * math.sqrt(max(1, eps)) / 0.299792458

            near, far = percentages(kl, kc, td, tr)
            method = "formula"
            if refine and max(abs(near), abs(far)) >= threshold_pct:
                xs = CrossSection2D(
                    a.width_mm,
                    h,
                    g.t_mm,
                    g.er,
                    round(gap, 6),
                    b.width_mm,
                    height + h if broad else g.h2_mm,
                    partner_z_mm=height if broad else 0,
                )
                if xs not in cache:
                    cache[xs] = solve_cross_section(xs, resolution=5)
                sol = cache[xs]
                method = sol["backend"]

                def coupling(m):
                    return m[0][1] / math.sqrt(m[0][0] * m[1][1])

                kl, kc = coupling(sol["l_h_m"]), -coupling(sol["c_f_m"])
                td = length * math.sqrt(sol["eps_eff"]) / 0.299792458
                near, far = percentages(kl, kc, td, tr)
            rows.append(
                dict(
                    victim=a.net,
                    aggressor=b.net,
                    layer=a.layer,
                    other_layer=b.layer,
                    coupling="broadside" if broad else "edge",
                    length_mm=length,
                    gap_mm=height if broad else gap,
                    start_mm=start,
                    end_mm=end,
                    method=method,
                    rise_ps=tr,
                    flight_ps=td,
                    next_pct=near,
                    fext_pct=abs(far),
                    signed_fext_pct=far,
                    warning=max(near, abs(far)) >= threshold_pct,
                )
            )
    groups = defaultdict(list)
    for r in rows:
        groups[r["victim"], r["aggressor"]].append(r)
    for r in rows:
        if r["victim"] not in mates:
            continue
        other = groups[mates[r["victim"]], r["aggressor"]]
        closest = min(other, key=lambda t: math.dist(t["start_mm"], r["start_mm"]), default={})
        for name, key in (("next", "next_pct"), ("fext", "signed_fext_pct")):
            r["differential_" + name + "_pct"] = abs(r[key] - closest.get(key, 0))
            r["common_" + name + "_pct"] = abs(r[key] + closest.get(key, 0)) / 2
    rows.sort(key=lambda r: -max(r["next_pct"], r["fext_pct"]))
    return dict(
        segments=rows[:top_n],
        count=len(rows),
        warning_count=sum(r["warning"] for r in rows),
        worst_aggressor=rows[0]["aggressor"] if rows else None,
        max_next_pct=max((r["next_pct"] for r in rows), default=0),
        max_fext_pct=max((r["fext_pct"] for r in rows), default=0),
        **tags("coupled_lines"),
    )

"""Indexed parallel overlap search and weakly coupled step-response estimates."""

import math
from collections import defaultdict

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.interface_profiles import PROFILES, match_interface_profile
from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net

from .impedance import (
    _resolve_layer_transmission_geometry,
    detect_differential_pairs,
    is_high_speed_net,
)
from .progressive_hooks import check_solver_cancelled, study_progress
from .xs_field_2d import CrossSection2D, solve_cross_section


class _Neighbors:
    """Reject impossible overlaps before invoking GEOS on each pair of tracks."""

    def __init__(self, segments):
        self.start = np.asarray([t.start_mm for t in segments], float).reshape(-1, 2)
        self.end = np.asarray([t.end_mm for t in segments], float).reshape(-1, 2)
        self.delta = self.end - self.start
        self.length = np.hypot(*self.delta.T)
        self.width = np.asarray([t.width_mm for t in segments])
        self.layer = np.asarray([t.layer for t in segments], dtype=object)
        self.net = np.asarray([t.net for t in segments], dtype=object)
        self.lines = shapely.linestrings(np.stack((self.start, self.end), axis=1))
        self.tree = STRtree(self.lines)
        self.lo = np.minimum(self.start, self.end)
        self.hi = np.maximum(self.start, self.end)

    def query(self, i, mate, radius):
        # STRtree's distance predicate was evaluating many unrelated layers
        # and perpendicular tracks. Keep borderline pairs for the original
        # scalar projection and exact distance checks, in board order.
        window = shapely.box(*(self.lo[i] - radius), *(self.hi[i] + radius))
        ids = self.tree.query(window)
        ids = ids[(self.net[ids] != self.net[i]) & (self.net[ids] != mate)]
        if not len(ids) or not self.length[i]:
            return ()
        unit = self.delta[i] / self.length[i]
        parallel = np.abs(self.delta[ids] @ unit) >= (0.996 - 1e-12) * self.length[ids]
        ids = ids[parallel]
        if not len(ids):
            return ()
        a = self.start[ids] - self.start[i]
        b = self.end[ids] - self.start[i]
        # Projection onto the tangent must overlap. On different layers the
        # normal projection must also meet the victim's copper width. These
        # are necessary conditions only, never the reported measurements.
        tol = 1e-10 * (1 + radius + self.length[i] + self.length[ids])
        s, t = a @ unit, b @ unit
        possible = (np.maximum(s, t) >= -tol) & (np.minimum(s, t) <= self.length[i] + tol)
        normal = np.array([-unit[1], unit[0]])
        s, t = a @ normal, b @ normal
        limit = (
            np.where(
                self.layer[ids] == self.layer[i], radius, (self.width[i] + self.width[ids]) / 2
            )
            + tol
        )
        ids = ids[possible & (np.minimum(s, t) <= limit) & (np.maximum(s, t) >= -limit)]
        return np.sort(ids[shapely.dwithin(self.lines[i], self.lines[ids], radius)])


def _overlap(a, b, line=None):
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
    if line is None:
        line = LineString([b.start_mm, b.end_mm])
    offset = line.distance(Point(mid))
    return high - low, offset - (a.width_mm + b.width_mm) / 2, near.tolist(), far.tolist()


def scan_crosstalk(
    board,
    nets=None,
    *,
    rise_ps=None,
    threshold_pct=1.0,
    refine=True,
    top_n=50,
    profile=None,
    source_edges_ps=None,
    sources=None,
    source_swings_mv=None,
    source_tones=None,
    extra_mates=None,
    include_sources=(),
    max_spacing_mm=None,
    min_overlap_mm=0,
    backend="auto",
):
    if profile is not None and profile not in PROFILES:
        raise ValueError(f"Unknown interface profile: {profile}")
    source_edges_ps = source_edges_ps or {}
    source_swings_mv = source_swings_mv or {}
    source_tones = source_tones or {}
    if (
        not math.isfinite(threshold_pct)
        or threshold_pct < 0
        or any(
            type(v) not in (int, float) or not math.isfinite(v) or v <= 0
            for v in [
                *source_edges_ps.values(),
                *source_swings_mv.values(),
                *([] if rise_ps is None else [rise_ps]),
            ]
        )
    ):
        raise ValueError("Invalid edge or threshold")
    segments = [
        t
        for t in board.traces
        if t.net
        and t.start_mm != t.end_mm
        and not is_ground_like_net(t.net)
        and (t.net in include_sources or not is_power_or_supply_net(t.net))
    ]
    names = {t.net for t in segments}
    pairs = detect_differential_pairs(sorted(names))
    mates = {a: b for _, p, n in pairs for a, b in ((p, n), (n, p))}
    mates.update(extra_mates or {})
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
    neighbors = _Neighbors(segments)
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

    geometry = {}
    profiles = {}
    victims = [i for i, t in enumerate(segments) if t.net in controlled]
    for done, i in enumerate(victims):
        a = segments[i]
        if done % 32 == 0:
            study_progress("study_solve", f"串扰 · {a.net}", done, len(victims))
        if a.layer not in geometry:
            geometry[a.layer] = _resolve_layer_transmission_geometry(board, a.layer)
        g = geometry[a.layer]
        h = g.h_mm
        for j in neighbors.query(i, mates.get(a.net), 5 * h + max_width):
            b = segments[j]
            if sources is not None and b.net not in sources:
                continue
            # The aggressor drives the edge, even when the victim is in another class.
            if b.net not in profiles:
                cls = board.net_class(b.net)
                key = profile or getattr(cls, "interface_profile", None)
                if key and key not in PROFILES:
                    raise ValueError(f"Unknown interface profile: {key}")
                prof = PROFILES.get(key) or match_interface_profile(b.net, getattr(cls, "name", ""))
                edge = source_edges_ps.get(b.net, rise_ps)
                origin = (
                    "source_edges_ps"
                    if b.net in source_edges_ps
                    else "rise_ps"
                    if rise_ps is not None
                    else "profile"
                    if key
                    else "inferred"
                    if prof
                    else "fallback"
                )
                profiles[b.net] = (
                    edge or (prof.rise_ps if prof else 150.0),
                    origin,
                    prof.name if prof else None,
                )
            tr, origin, profile_name = profiles[b.net]
            overlap = _overlap(a, b, neighbors.lines[j])
            if not overlap:
                continue
            length, gap, start, end = overlap
            broad = a.layer != b.layer
            height = abs(z.get(a.layer, 0) - z.get(b.layer, 0))
            if length < min_overlap_mm or (
                max_spacing_mm is not None and (height if broad else gap) > max_spacing_mm
            ):
                continue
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
            extraction = {}
            tone = source_tones.get(b.net)
            if tone or (refine and max(abs(near), abs(far)) >= threshold_pct):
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
                    check_solver_cancelled()
                    cache[xs] = solve_cross_section(xs, backend=backend, resolution=5)
                sol = cache[xs]
                method = sol["backend"]

                def coupling(m):
                    return m[0][1] / math.sqrt(m[0][0] * m[1][1])

                kl, kc = coupling(sol["l_h_m"]), -coupling(sol["c_f_m"])
                extraction = dict(
                    mutual_pf=-sol["c_f_m"][0][1] * length * 1e9,
                    mutual_nh=sol["l_h_m"][0][1] * length * 1e6,
                )
                td = length * math.sqrt(sol["eps_eff"]) / 0.299792458
                near, far = percentages(kl, kc, td, tr)
                if tone:
                    # Electrically short, sinusoidal weak-coupling limit. Keep
                    # capacitive injection and open-loop induction separate.
                    omega = 2 * math.pi * tone["frequency_hz"]
                    response = dict(
                        frequency_hz=tone["frequency_hz"],
                        electrical_rad=omega * td * 1e-12,
                        model="short_section",
                        valid=omega * td * 1e-12 <= 0.3,
                    )
                    if response["valid"]:
                        yc = omega * abs(extraction["mutual_pf"]) * 1e-12
                        zm = omega * abs(extraction["mutual_nh"]) * 1e-9
                        response.update(capacitive_s=yc, inductive_ohm=zm)
                        if "voltage_mv_rms" in tone:
                            response["injected_ua_rms"] = yc * tone["voltage_mv_rms"] * 1e3
                        if "current_ma_rms" in tone:
                            response["open_circuit_mv_rms"] = zm * tone["current_ma_rms"]
                    extraction["tone"] = response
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
                    edge_source=origin,
                    profile=profile_name,
                    **extraction,
                    **(
                        {
                            "next_mv": near * source_swings_mv[b.net] / 100,
                            "fext_mv": abs(far) * source_swings_mv[b.net] / 100,
                        }
                        if b.net in source_swings_mv
                        else {}
                    ),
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
    observed = {r["aggressor"] for r in rows}
    return dict(
        assumptions=dict(
            profile=profile,
            rise_ps=rise_ps,
            threshold_pct=threshold_pct,
            refine=refine,
            excitation="aggressor_step",
            backend=backend,
            max_spacing_mm=max_spacing_mm,
            min_overlap_mm=min_overlap_mm,
        ),
        edges={
            n: dict(rise_ps=e, source=s, profile=p)
            for n, (e, s, p) in profiles.items()
            if n in observed
        },
        omitted=max(0, len(rows) - top_n),
        tone_coverage={
            net: sum(r["aggressor"] == net and r.get("tone", {}).get("valid", False) for r in rows)
            for net in source_tones
        },
        coverage=dict(
            victims=len(victims),
            eligible_nets=len(names),
            missing_nets=sorted(controlled - names),
            scope="parallel_overlap",
        ),
        segments=rows[:top_n],
        count=len(rows),
        warning_count=sum(r["warning"] for r in rows),
        worst_aggressor=rows[0]["aggressor"] if rows else None,
        max_next_pct=max((r["next_pct"] for r in rows), default=0),
        max_fext_pct=max((r["fext_pct"] for r in rows), default=0),
        **tags("coupled_lines"),
    )

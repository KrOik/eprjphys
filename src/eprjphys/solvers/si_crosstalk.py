"""Indexed parallel overlap search and weakly coupled step-response estimates."""

import math
import re
from collections import defaultdict
from dataclasses import replace

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString, Point

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.interface_profiles import (
    PROFILES,
    match_interface_profile,
    match_interface_profile_for_component,
)
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)

from .impedance import (
    _resolve_layer_transmission_geometry,
    detect_differential_pairs,
)
from .progressive_hooks import check_solver_cancelled, study_progress
from .si_line_rlgc import LineSpec, roughness_parameters, series_shunt
from .xs_field_2d import (
    CrossSection2D,
    ReferenceCopperIndex,
    extract_cross_section,
    solve_cross_section,
)


class _CoupledStack:
    """Stack depth increases downwards. The field solver's z points away from its first plane."""

    def __init__(self, board):
        self.z, self.t, self.sheets = {}, {}, []
        self.copper = ReferenceCopperIndex(board)
        depth = 0.0
        for layer in board.ordered_stackup():
            thickness = layer.thickness_m * 1000
            if layer.kind == "copper":
                thickness = thickness or 0.035
                self.t[layer.name] = thickness
                self.z[layer.name] = depth + thickness / 2
            self.sheets.append((depth, depth + thickness, layer))
            depth += thickness

    def references(self, a, b, start, end):
        """A reference must cover the coupled run, including its lateral offset."""
        tangent = np.subtract(end, start, dtype=float)
        length = np.linalg.norm(tangent)
        if length == 0:
            return []
        tangent /= length
        normal = np.array([-tangent[1], tangent[0]])
        # The neighbour can run backwards and at a small angle. Project
        # both ends of the overlap and test the full widths at each end.
        delta = np.subtract(b.end_mm, b.start_mm)
        projection = delta @ tangent
        if projection == 0:
            return []
        slope = delta / projection
        corners = []
        for pt in (start, end):
            other = b.start_mm + slope * (np.subtract(pt, b.start_mm) @ tangent)
            for center, width in ((pt, a.width_mm), (other, b.width_mm)):
                corners.extend((center + normal * width / 2, center - normal * width / 2))
        footprint = shapely.MultiPoint(corners).convex_hull
        lo, hi = sorted((self.z[a.layer], self.z[b.layer]))
        # Any intervening plane shields the pair, even with outer references.
        for name, depth in self.z.items():
            if lo < depth < hi and self.copper.covering_by_net(name, footprint):
                return [name]
        refs = []
        for layers, side in ((reversed(self.z), -1), (self.z, 1)):
            for name in layers:
                if (
                    self.z[name] < lo if side < 0 else self.z[name] > hi
                ) and self.copper.covering_by_net(name, footprint):
                    refs.append(name)
                    break
        return refs

    def broadside(self, a, b, gap, refs, geometry):
        """Orient the nearer signal at z=0 and retain air above an exterior trace."""
        z, t = self.z, self.t
        lo, hi = sorted((z[a.layer], z[b.layer]))
        if not refs:
            # With no local reference evidence keep the historical bounded
            # estimate, clearly distinguishable from a measured cross-section.
            height = hi - lo
            return CrossSection2D(
                a.width_mm,
                geometry.h_mm,
                geometry.t_mm,
                geometry.er,
                gap,
                b.width_mm,
                height + geometry.h_mm,
                partner_z_mm=height,
            )
        ref = min(refs, key=lambda name: min(abs(z[name] - lo), abs(z[name] - hi)))
        direction = 1 if z[ref] < lo else -1
        base, partner = sorted((a, b), key=lambda trace: direction * z[trace.layer])
        origin = z[base.layer] - direction * t[base.layer] / 2

        def local(value):
            return round(direction * (value - origin), 9)

        h = round(-local(z[ref]) - t[ref] / 2, 9)
        other = min(
            (local(z[name]) - t[name] / 2 for name in refs if local(z[name]) > 0), default=None
        )
        if h <= 0 or (
            other is not None and other <= local(z[partner.layer]) + t[partner.layer] / 2
        ):
            return self.broadside(a, b, gap, (), geometry)
        # Fill dielectric around buried copper up to the outer foil, where
        # the substrate ends. Explicit sheets override the bulk permittivity.
        sheets = []
        exterior = max(self.z, key=lambda name: direction * z[name])
        # The resin in the buried foil's clearance is on the side facing
        # the other signal. This orientation is independent of victim order.
        facing = [
            (min(local(start), local(end)), layer.permittivity)
            for start, end, layer in self.sheets
            if layer.kind == "dielectric"
            and layer.permittivity
            and min(local(start), local(end)) >= 0
        ]
        bulk = min(facing)[1] if facing else 4.2
        for start, end, layer in self.sheets:
            y1, y2 = sorted((local(start), local(end)))
            y1 = max(y1, -h)
            if other is not None:
                y2 = min(y2, other)
            if y2 - y1 <= 1e-9:
                continue
            if layer.kind == "copper" and layer.name != exterior:
                er = layer.permittivity or bulk
            elif layer.kind in ("dielectric", "solder_mask"):
                er = layer.permittivity or (3.5 if layer.kind == "solder_mask" else bulk)
            else:
                continue
            sheets.append((y1, y2, er))
        return CrossSection2D(
            base.width_mm,
            h,
            t[base.layer],
            max((er for _, _, er in sheets), default=bulk),
            gap,
            partner.width_mm,
            None if other is None else other - t[base.layer],
            sheets=tuple(sheets),
            partner_z_mm=local(z[partner.layer]) - t[partner.layer] / 2,
            partner_t_mm=t[partner.layer],
        )


def _mode_delays_ps(sol, length_mm):
    """Two quasi-TEM propagation times from the eigenvalues of L'C'."""
    product = np.asarray(sol["l_h_m"]) @ sol["c_f_m"]
    trace = float(product.trace())
    split = math.sqrt(max(0.0, trace**2 - 4 * np.linalg.det(product)))
    return tuple(length_mm * 1e9 * math.sqrt((trace + d) / 2) for d in (-split, split))


def _forward_loss(lines, length_mm, knee_hz, cache):
    """Average the two propagation losses over distributed forward injection."""
    exponents = []
    for line in lines:
        key = (line, knee_hz)
        if key not in cache:
            z, y = series_shunt(knee_hz, line)
            cache[key] = float(np.sqrt(z * y).real)
        exponents.append(cache[key] * length_mm * 1e-3)
    a, b = min(exponents), max(exponents)
    return math.exp(-a) * (-math.expm1(a - b) / (b - a) if b > a else 1.0)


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


_PASSIVE_REF_RE = re.compile(r"^(?:R|RN|RP|C|L|FB|D|TVS|ESD|TP|MH|FID|H|SW|K|LED)\d", re.I)
_DRIVER_IC_REF_RE = re.compile(r"^(?:U|IC|MCU|SOC|FPGA|Q|M)\d", re.I)
_IO_RAIL_HINT_RE = re.compile(r"(?:VDD|VCC|VIO|IO|3V3|1V8|2V5|5V)", re.I)


def _infer_aggressor_swing_v(
    board,
    net: str,
    *,
    explicit_swing_mv: float | None = None,
    explicit_v_aggressor_v: float | None = None,
    refs_by_net: dict[str, list[str]],
    nets_by_ref: dict[str, set[str]],
    comp_map: dict[str, object],
    driver_cache=None,
) -> tuple[float, str, str]:
    """Infer aggressor logic swing voltage (V) with explicit provenance."""
    if explicit_swing_mv is not None:
        v = float(explicit_swing_mv) / 1000.0
        return v, "user", f"explicit source_swings_mv[{net}]={explicit_swing_mv:g} mV"
    if explicit_v_aggressor_v is not None:
        v = float(explicit_v_aggressor_v)
        return v, "user", f"explicit v_aggressor_v={v:g} V"

    attached_refs = refs_by_net.get(net, [])
    # Prioritize active ICs (U*, IC*, Q*) before connectors or other non-passives.
    ordered_refs = sorted(
        [r for r in attached_refs if not _PASSIVE_REF_RE.match(r)],
        key=lambda r: (0 if _DRIVER_IC_REF_RE.match(r) else 1, r),
    )

    if driver_cache is None:
        driver_cache = {}
    for ref in ordered_refs:
        key = ("rail", ref)
        if key in driver_cache:
            if driver_cache[key] is not None:
                return driver_cache[key]
            continue
        driver_cache[key] = None
        comp = comp_map.get(ref)
        if comp is not None and getattr(comp, "dnp", False):
            continue
        rail_candidates: list[tuple[int, float, str]] = []
        for pnet in sorted(nets_by_ref.get(ref, ())):
            if not pnet or is_ground_like_net(pnet):
                continue
            info = board.nets.get(pnet)
            if not (is_power_or_supply_net(pnet) or (info and info.is_power)):
                continue
            v_guess = guess_voltage_from_net_name(pnet)
            if v_guess is None or not (0.8 <= v_guess <= 5.5):
                continue
            # Prefer IO logic supply rails (1.8/2.5/3.3/5.0 V) over sub-1.3V core rails.
            io_rank = (
                0
                if (v_guess >= 1.5 and _IO_RAIL_HINT_RE.search(pnet))
                else (1 if v_guess >= 1.5 else 2)
            )
            rail_candidates.append((io_rank, float(v_guess), pnet))
        if rail_candidates:
            rail_candidates.sort(key=lambda t: (t[0], -t[1], t[2]))
            _, v_rail, rail_net = rail_candidates[0]
            driver_cache[key] = (
                v_rail,
                "power_tree_derived",
                f"driver {ref} connected IO supply rail {rail_net} ({v_rail:g} V)",
            )
            return driver_cache[key]
    # Secondary check: datasheet catalog nominal VDD window for driver IC.
    for ref in ordered_refs:
        key = ("catalog", ref)
        if key in driver_cache:
            if driver_cache[key] is not None:
                return driver_cache[key]
            continue
        driver_cache[key] = None
        comp = comp_map.get(ref)
        if comp is None or getattr(comp, "dnp", False):
            continue
        spec = match_component_spec(component=comp)
        if spec is None:
            continue
        vr = spec.params.get("vin_range_v")
        if isinstance(vr, (list, tuple)) and len(vr) == 2:
            lo, hi = float(vr[0]), float(vr[1])
            mid = 0.5 * (lo + hi)
            if 0.8 <= mid <= 5.5 and (hi - lo) <= 1.2:
                v_nom = round(mid, 2)
                driver_cache[key] = (
                    v_nom,
                    "datasheet_catalog",
                    f"{spec.canonical_name} ({spec.datasheet_ref}) VDD={v_nom:g} V",
                )
                return driver_cache[key]
    return 3.3, "heuristic_default", "default 3.3 V CMOS swing (no driver IO supply rail detected)"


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
    v_aggressor_v=None,
    source_tones=None,
    extra_mates=None,
    include_sources=(),
    max_spacing_mm=None,
    min_overlap_mm=0,
    backend="auto",
    lossy=True,
    loss_tangent=None,
    roughness="smooth",
    roughness_model="huray",
    rq_um=None,
):
    if profile is not None and profile not in PROFILES:
        raise ValueError(f"Unknown interface profile: {profile}")
    source_edges_ps = source_edges_ps or {}
    source_swings_mv = source_swings_mv or {}
    source_tones = source_tones or {}
    if type(lossy) is not bool:
        raise ValueError("lossy must be boolean")
    roughness_parameters(roughness, roughness_model, rq_um)
    if loss_tangent is None:
        dielectrics = [
            layer
            for layer in board.stackup
            if layer.kind == "dielectric"
            and layer.loss_tangent is not None
            and layer.thickness_m > 0
        ]
        loss_tangent = (
            sum(d.loss_tangent * d.thickness_m for d in dielectrics)
            / sum(d.thickness_m for d in dielectrics)
            if dielectrics
            else 0.018
        )
    if not 0 <= loss_tangent <= 0.12:
        raise ValueError("Invalid loss_tangent")
    if (
        not math.isfinite(threshold_pct)
        or threshold_pct < 0
        or any(
            type(v) not in (int, float) or not math.isfinite(v) or v <= 0
            for v in [
                *source_edges_ps.values(),
                *source_swings_mv.values(),
                *([] if rise_ps is None else [rise_ps]),
                *([] if v_aggressor_v is None else [v_aggressor_v]),
            ]
        )
    ):
        raise ValueError("Invalid edge or threshold")
    comp_map = {c.refdes: c for c in board.components if c.refdes}
    refs_by_net: dict[str, list[str]] = defaultdict(list)
    nets_by_ref: dict[str, set[str]] = defaultdict(set)
    for pad in board.pads:
        if pad.refdes and pad.net:
            if pad.refdes not in refs_by_net[pad.net]:
                refs_by_net[pad.net].append(pad.refdes)
            nets_by_ref[pad.refdes].add(pad.net)
    swing_cache: dict[str, tuple[float, str, str]] = {}
    driver_cache = {}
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
        else board_high_speed_nets(board, names)
        | {
            n
            for n in names
            if n in mates or (board.net_class(n) and board.net_class(n).name != "Default")
        }
    )
    controlled.update(mates[n] for n in list(controlled) if n in mates)
    neighbors = _Neighbors(segments)
    stack = _CoupledStack(board)
    z = stack.z
    rows = []
    corridors = defaultdict(list)
    cache = {}
    loss_cache = {}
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
                if prof is None:
                    for ref in refs_by_net.get(b.net, ()):
                        comp = comp_map.get(ref)
                        if comp is not None and not getattr(comp, "dnp", False):
                            prof = match_interface_profile_for_component(comp)
                            if prof is not None:
                                break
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
            if b.net not in swing_cache:
                swing_cache[b.net] = _infer_aggressor_swing_v(
                    board,
                    b.net,
                    explicit_swing_mv=source_swings_mv.get(b.net),
                    explicit_v_aggressor_v=v_aggressor_v,
                    refs_by_net=refs_by_net,
                    nets_by_ref=nets_by_ref,
                    comp_map=comp_map,
                    driver_cache=driver_cache,
                )
            tr, origin, profile_name = profiles[b.net]
            agg_v, agg_v_source, agg_v_basis = swing_cache[b.net]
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
                if (
                    gap >= 0
                    or a.layer not in z
                    or b.layer not in z
                    or height <= (stack.t[a.layer] + stack.t[b.layer]) / 2
                ):
                    continue
                refs = stack.references(a, b, start, end)
                if any((z[name] - z[a.layer]) * (z[name] - z[b.layer]) < 0 for name in refs):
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
            spread = 0.0
            lines = []
            tone = source_tones.get(b.net)
            if tone or (refine and max(abs(near), abs(far)) >= threshold_pct):
                if broad:
                    xs = stack.broadside(a, b, round(gap, 6), refs, g)
                    extraction["reference_layers"] = refs
                    extraction["assumed_reference"] = not refs or not xs.sheets
                else:
                    # Extract real coplanar ground pours (e.g. guard ground traces/pours
                    # between victim and aggressor) and reference plane slots along the
                    # coupled overlap midpoint normal, oriented toward the aggressor!
                    mid_ov = 0.5 * (np.asarray(start, float) + np.asarray(end, float))
                    tan_ov = np.asarray(end, float) - np.asarray(start, float)
                    len_ov = float(np.linalg.norm(tan_ov))
                    if len_ov > 1e-9:
                        tan_ov /= len_ov
                        n_cand = np.array([-tan_ov[1], tan_ov[0]])
                        b_vec = np.asarray(b.start_mm, float) - mid_ov
                        if float(b_vec @ n_cand) < 0.0:
                            # Flip fake segment direction so left-hand normal (+x in CrossSection2D)
                            # points from victim toward aggressor at +w_a/2 + gap!
                            p_s = mid_ov + 0.5 * len_ov * tan_ov
                            p_e = mid_ov - 0.5 * len_ov * tan_ov
                        else:
                            p_s = mid_ov - 0.5 * len_ov * tan_ov
                            p_e = mid_ov + 0.5 * len_ov * tan_ov
                        probe = replace(
                            a,
                            start_mm=(float(p_s[0]), float(p_s[1])),
                            end_mm=(float(p_e[0]), float(p_e[1])),
                        )
                        xs = extract_cross_section(
                            board,
                            probe,
                            g,
                            round(gap, 6),
                            b.width_mm,
                            copper_index=stack.copper,
                            interval_digits=4,
                        )
                    else:
                        xs = CrossSection2D(
                            a.width_mm, h, g.t_mm, g.er, round(gap, 6), b.width_mm, g.h2_mm
                        )
                # A legacy stack-only board has no artwork at all. Keep its
                # explicitly nominal screening model separate from measured copper.
                if not broad and not board.polygons:
                    extraction["assumed_reference"] = True
                    extraction["reference_basis"] = "stack_only_nominal_plane"
                    xs = replace(xs, absent_lower_reference=False, absent_upper_reference=False)
                if xs not in cache:
                    check_solver_cancelled()
                    cache[xs] = solve_cross_section(xs, backend=backend, resolution=5)
                sol = cache[xs]
                method = sol["backend"]

                def coupling(m):
                    return m[0][1] / math.sqrt(m[0][0] * m[1][1])

                kl, kc = coupling(sol["l_h_m"]), -coupling(sol["c_f_m"])
                extraction.update(
                    mutual_pf=-sol["c_f_m"][0][1] * length * 1e9,
                    mutual_nh=sol["l_h_m"][0][1] * length * 1e6,
                )
                eps_pair = [sol["c_f_m"][i][i] / sol["c0_f_m"][i][i] for i in (0, 1)]
                td = length * sum(map(math.sqrt, eps_pair)) / (2 * 0.299792458)
                fast, slow = _mode_delays_ps(sol, length)
                spread = slow - fast
                if lossy:
                    for ix, width in enumerate((xs.width_mm, xs.partner_width_mm)):
                        impedance = math.sqrt(sol["l_h_m"][ix][ix] / sol["c_f_m"][ix][ix])
                        lines.append(
                            LineSpec(
                                0,
                                impedance,
                                max(1, eps_pair[ix]),
                                width,
                                xs.thickness(ix),
                                xs.er,
                                loss_tangent,
                                roughness,
                                xs.h_mm,
                                not xs.upper_h_mm,
                                roughness_model,
                                rq_um,
                            )
                        )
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
            knee = 0.5e12 / tr
            if lossy and not lines and far:
                lines.append(
                    LineSpec(
                        0,
                        math.sqrt(even * odd),
                        max(1, eps),
                        (a.width_mm + b.width_mm) / 2,
                        g.t_mm,
                        g.er,
                        loss_tangent,
                        roughness,
                        h,
                        not g.h2_mm,
                        roughness_model,
                        rq_um,
                    )
                )
            attenuation = _forward_loss(lines, length, knee, loss_cache) if lines else 1.0
            # Two separated modal ramps no longer increase their difference
            # once their separation exceeds a rise time. NEXT is local.
            far *= tr / max(tr, spread)
            extraction.update(
                fext_lossless_pct=abs(far),
                fext_attenuation=attenuation,
                knee_hz=knee,
                modal_skew_ps=spread,
            )
            far *= attenuation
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
                    v_aggressor_v=round(agg_v, 4),
                    v_aggressor_source=agg_v_source,
                    v_aggressor_basis=agg_v_basis,
                    next_mv=near * agg_v * 10.0,
                    fext_mv=abs(far) * agg_v * 10.0,
                    rise_ps=tr,
                    flight_ps=td,
                    next_pct=near,
                    fext_pct=abs(far),
                    signed_fext_pct=far,
                    warning=max(near, abs(far)) >= threshold_pct,
                )
            )
            # Project on *this* aggressor. Two disconnected parallel tracks on the
            # same net are not a shared corridor merely because their lengths agree.
            if a.net in mates:
                unit = neighbors.delta[j] / neighbors.length[j]
                lo, hi = sorted(float((p - neighbors.start[j]) @ unit) for p in (start, end))
                rates = sorted(loss_cache[line, knee] for line in lines)
                loss_pair = (rates[0], rates[-1]) if rates else (0.0, 0.0)
                corridors[j, a.layer, a.net].append(
                    (
                        rows[-1],
                        lo,
                        hi,
                        25 * (kl + kc),
                        50 * (kc - kl),
                        loss_pair,
                    )
                )

    for (j, layer, victim), pieces in corridors.items():
        partners = corridors.get((j, layer, mates[victim]), ())
        for row, lo, hi, *_ in pieces:
            delay = spread = near_sum = far_sum = atten_lo = atten_hi = 0.0
            for mate_row, left, right, near_coeff, far_coeff, losses in partners:
                overlap = min(hi, right) - max(lo, left)
                if overlap <= 1e-9:
                    continue
                fraction = overlap / (right - left)
                # Compose unsaturated contributions over the *same physical span*.
                # Applying the forward attenuation per CAD fragment changes FEXT.
                td = fraction * mate_row["flight_ps"]
                delay += td
                spread += fraction * mate_row["modal_skew_ps"]
                near_sum += near_coeff * td
                far_sum += far_coeff * td
                metres = fraction * mate_row["length_mm"] * 1e-3
                atten_lo += losses[0] * metres
                atten_hi += losses[1] * metres
            tr = row["rise_ps"]
            mate_next = (near_sum / delay) * min(1.0, 2 * delay / tr) if delay else 0.0
            delta = atten_hi - atten_lo
            loss = math.exp(-atten_lo) * (-math.expm1(-delta) / delta if delta else 1.0)
            mate_far = far_sum / max(tr, spread) * loss
            row["differential_next_pct"] = abs(row["next_pct"] - mate_next)
            row["common_next_pct"] = abs(row["next_pct"] + mate_next) / 2
            row["differential_fext_pct"] = abs(row["signed_fext_pct"] - mate_far)
            row["common_fext_pct"] = abs(row["signed_fext_pct"] + mate_far) / 2
    rows.sort(key=lambda r: -max(r["next_pct"], r["fext_pct"]))
    observed = {r["aggressor"] for r in rows}
    if rows:
        rep_v = rows[0]["v_aggressor_v"]
        rep_v_source = rows[0]["v_aggressor_source"]
        rep_v_basis = rows[0]["v_aggressor_basis"]
    elif v_aggressor_v is not None:
        rep_v = round(float(v_aggressor_v), 4)
        rep_v_source = "user"
        rep_v_basis = f"explicit v_aggressor_v={float(v_aggressor_v):g} V"
    else:
        rep_v = 3.3
        rep_v_source = "heuristic_default"
        rep_v_basis = "default 3.3 V CMOS swing (no coupled aggressor segments found)"
    return dict(
        assumptions=dict(
            profile=profile,
            rise_ps=rise_ps,
            threshold_pct=threshold_pct,
            refine=refine,
            excitation="aggressor_step",
            lossy=lossy,
            loss_tangent=loss_tangent,
            roughness=roughness,
            roughness_model=roughness_model,
            rq_um=rq_um,
            backend=backend,
            max_spacing_mm=max_spacing_mm,
            min_overlap_mm=min_overlap_mm,
            v_aggressor_v=rep_v,
            v_aggressor_source=rep_v_source,
            v_aggressor_basis=rep_v_basis,
        ),
        v_aggressor_v=rep_v,
        v_aggressor_source=rep_v_source,
        v_aggressor_basis=rep_v_basis,
        edges={
            n: dict(
                rise_ps=e,
                source=s,
                profile=p,
                **(
                    dict(
                        v_aggressor_v=round(swing_cache[n][0], 4),
                        v_aggressor_source=swing_cache[n][1],
                        v_aggressor_basis=swing_cache[n][2],
                    )
                    if n in swing_cache
                    else {}
                ),
            )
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

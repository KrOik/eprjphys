"""Load-pad driving point screening with spreading L, cavity C/tan_delta, and shunt crossovers."""

from __future__ import annotations

import math
from contextlib import nullcontext
from dataclasses import replace

import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.component_catalog import lookup_load_spec, make_provenance
from eprjphys.core.intent import ACTIVE_DEVICE_REF_RE as _ACTIVE_DEVICE_REF_RE
from eprjphys.core.intent import BoostSpec, PowerRailIntent
from eprjphys.core.units import EPS0 as _EPS0

from .decap_mounting import MountingCache, _active_mountings, extract_mountings
from .decap_ports import contacts
from .gnd_decap_helpers import (
    auto_detect_decaps,
    dielectric_between_layers,
)
from .gnd_return import (
    sheet_impedance_ohm_per_sq,
    via_partial_inductance_h,
)
from .mesh_geometry import board_layer_z_positions_mm
from .progressive_hooks import study_progress


def power_flow(rails, converters):
    """Fold output loads back to the input in reverse topological order."""
    by_net = {r.net: r for r in rails}
    pending = {s.output_net: s for s in converters}
    if len(pending) != len(converters):
        raise ValueError("Multiple switchers drive one rail")
    summary = []
    while pending:
        leaf = next((k for k in pending if all(s.input_net != k for s in pending.values())), None)
        if leaf is None:
            raise ValueError("Cycle in switching power tree")
        device = pending.pop(leaf)
        if leaf not in by_net or device.input_net not in by_net:
            raise ValueError("Converter needs defined input and output rails")
        out = by_net[leaf]
        src = by_net[device.input_net]
        vin = abs(src.nominal_voltage_v or 0)
        vout = abs(out.nominal_voltage_v or 0)
        if (
            not vin
            or not vout
            or out.max_current_a is None
            or (vout > vin) != isinstance(device, BoostSpec)
        ):
            raise ValueError(
                f"Check converter direction, voltage and output load at {device.refdes}"
            )
        eta = device.efficiency or 0.85
        watts = vout * out.max_current_a
        amps = watts / (eta * vin) + device.quiescent_current_a
        old = src.sink_currents.copy()
        remaining = [r for r in src.load_refs if r != device.refdes and r not in old]
        budget = max(0, (src.max_current_a or 0) - sum(old.values()))
        old.update({r: budget / len(remaining) for r in remaining})
        old[device.refdes] = amps
        unallocated = budget if not remaining and device.refdes not in src.load_refs else 0
        by_net[src.net] = replace(
            src,
            max_current_a=sum(old.values()) + unallocated,
            sink_currents=old,
            load_refs=sorted(old),
        )
        by_net[leaf] = replace(out, source_refs=[device.refdes])
        summary.append(
            dict(
                refdes=device.refdes,
                input_net=src.net,
                output_net=leaf,
                efficiency=eta,
                source="estimate" if device.efficiency is None else "board",
                input_current_a=amps,
                loss_w=vin * amps - watts,
            )
        )
    return list(by_net.values()), summary


def multirail_flow(rails, converters):
    calculated, summary = power_flow(
        [
            PowerRailIntent(
                r.net,
                r.voltage_v,
                r.current_a,
                list(r.source_refs),
                list(r.sink_refs),
                sink_currents=dict(r.sink_amps),
            )
            for r in rails
        ],
        converters,
    )
    return [
        replace(
            r,
            current_a=c.max_current_a,
            sink_refs=tuple(c.load_refs),
            source_refs=tuple(c.source_refs),
            sink_amps=tuple(c.sink_currents.items()),
        )
        for r, c in zip(rails, calculated, strict=True)
    ], summary


def _spreading_height(board, z, cap, fallback):
    """Weighted plane separation; coplanar landings lack a parallel-plate gap."""
    power = contacts(cap, "power")
    ground = contacts(cap, "ground")
    if not power or not ground:
        return fallback
    return sum(
        wi
        * wj
        * (dielectric_between_layers(board, p[0], g[0], z)[0] if p[0] != g[0] else fallback)
        for p, wi in power
        for g, wj in ground
    )


def _spreading(cap, pads, height, *, radius_mm: float = 0.2, targets_xy=None, cap_paths=None):
    """Energy distance from load contact(s) to weighted decap cavity landings.

    Polarizes the logarithmic parallel-plate sheet kernel. For one landing and
    ``radius_mm=0.2``, this reduces identically to the legacy point spreading formula.
    """
    paths = cap_paths or (
        contacts(cap, "power") or [(cap.power_contact or (cap.layer, cap.x_mm, cap.y_mm), 1.0)]
    )
    r0 = max(float(radius_mm), 0.05)

    def kernel(a, b):
        return 2e-7 * height * math.log1p(math.dist(a, b) / r0)

    self_term = 0.5 * sum(wi * wj * kernel(a[1:], b[1:]) for a, wi in paths for b, wj in paths)
    load_pts = targets_xy if targets_xy is not None else [(p.x_mm, p.y_mm) for p in pads]
    value = min(sum(w * kernel(a[1:], pt) for a, w in paths) for pt in load_pts)
    return max(0.0, value - self_term)


def _cap_cavity_entry(cap, z_map: dict[str, float]) -> tuple[list[tuple[tuple, float]], float, float]:
    """Identify which rail barrel(s) of *cap* pierce into the PWR-GND plane cavity.

    Returns ``(entry_contacts, contact_radius_mm, redundant_lower_barrel_h)`` so
    opposite-side (e.g. BottomLayer) decaps measure spreading from the ground barrel
    that actually crosses the PWR-GND core rather than the shallow power land, and so
    lower-barrel self-inductance already inside ``cap.mounting_esl_h`` is not double-counted
    on top of the parallel-plate cavity spreading kernel.
    """
    p_contacts = contacts(cap, "power")
    g_contacts = contacts(cap, "ground")
    m = cap.mounting or {}
    p_rows = m.get("power") or []
    g_rows = m.get("ground") or []
    if not p_contacts or not g_contacts or not p_rows or not g_rows:
        r_pad = 0.2
        fallback = p_contacts or [(cap.power_contact or (cap.layer, cap.x_mm, cap.y_mm), 1.0)]
        return fallback, r_pad, 0.0

    p_layer = p_contacts[0][0][0]
    g_layer = g_contacts[0][0][0]
    z0 = z_map.get(cap.layer, 0.0)
    zp = z_map.get(p_layer, z0)
    zg = z_map.get(g_layer, z0)
    dp = abs(zp - z0)
    dg = abs(zg - z0)
    gap_mm = abs(zp - zg)

    # Whichever barrel reaches the farther plane pierced the nearer plane into the cavity.
    if dg > dp + 1.0e-6:
        chosen = g_contacts
        rows = g_rows
    else:
        chosen = p_contacts
        rows = p_rows

    drills = [float(r.get("drill_mm", 0.3)) for r in rows]
    weights = [float(r.get("current_fraction", 1.0 / len(rows))) for r in rows]
    r_eff_mm = max(0.08, 0.5 * sum(d * w for d, w in zip(drills, weights, strict=False)))

    # Lower barrel segment inside the [z_near, z_far] cavity was integrated in free-space
    # by decap_mounting when plane_short is None; subtract only the free-space excess beyond
    # the local barrel entry so total loop L = L_upper + L_cavity_spreading is non-double-counted.
    redundant_h = 0.0
    # Check that z_near actually lies between z0 and z_far (same-direction piercing).
    if gap_mm > 0.05 and min(dp, dg) > 1.0e-6 and max(dp, dg) >= gap_mm - 1.0e-6 and (zp - z0) * (zg - z0) > 0:
        l_lower = sum(
            (w * w) * via_partial_inductance_h(d, gap_mm * 1.0e-3)
            for d, w in zip(drills, weights, strict=False)
        )
        # Keep physical entry self-inductance up to 1 cavity thickness so close spacing stays passive.
        l_cav_local = 2.0e-7 * (gap_mm * 1.0e-3) * math.log1p(gap_mm / max(r_eff_mm, 0.08))
        redundant_h = max(0.0, min(l_lower, 0.65 * l_cav_local))
    return chosen, r_eff_mm, redundant_h


def _plane_cavity_overlap(
    board,
    rail_net: str,
    gnd_net: str,
    z_map: dict[str, float],
    *,
    by_layer_net: dict[tuple[str, str], object] | None = None,
):
    """Parallel-plate capacitance, effective tan_delta, and gap between adjacent rail/gnd pours."""
    cu_layers = [ly.name for ly in board.copper_layers()]
    if len(cu_layers) < 2:
        return 0.0, 0.02, 0.0
    cache = by_layer_net if by_layer_net is not None else {}
    for net in (rail_net, gnd_net):
        for ly in cu_layers:
            if (ly, net) in cache:
                continue
            polys = []
            for p in board.polygons:
                if p.net == net and p.layer == ly and len(p.exterior_mm) >= 3:
                    poly = Polygon(p.exterior_mm, list(p.holes_mm or ()))
                    if not poly.is_valid:
                        poly = poly.buffer(0)
                    if not poly.is_empty and poly.area > 1.0e-6:
                        polys.append(poly)
            cache[ly, net] = unary_union(polys) if polys else None

    c_total = 0.0
    c_td_num = 0.0
    c_h_num = 0.0
    for i in range(len(cu_layers) - 1):
        la, lb = cu_layers[i], cu_layers[i + 1]
        h_m, er, td = dielectric_between_layers(board, la, lb, z_map)
        for p_ly, g_ly in ((la, lb), (lb, la)):
            gp = cache.get((p_ly, rail_net))
            gg = cache.get((g_ly, gnd_net))
            if gp is None or gg is None:
                continue
            ov_mm2 = float(gp.intersection(gg).area)
            if ov_mm2 <= 1.0e-6:
                continue
            c_pair = _EPS0 * er * (ov_mm2 * 1.0e-6) / max(h_m, 2.5e-5)
            c_total += c_pair
            c_td_num += c_pair * td
            c_h_num += c_pair * h_m
    if c_total <= 0.0:
        return 0.0, 0.02, 0.0
    return c_total, c_td_num / c_total, c_h_num / c_total


def _crossover_point(f: np.ndarray, y_shunt: np.ndarray, y_ref: np.ndarray) -> tuple[float | None, float | None]:
    """First frequency where ``|Z_shunt(f)| <= |Z_ref(f)|`` (i.e. ``|Y_shunt| >= |Y_ref|``)."""
    mag_s = np.abs(y_shunt)
    mag_r = np.abs(y_ref)
    if not np.any(mag_s > 0.0):
        return None, None
    diff = mag_s - mag_r
    crossings = np.flatnonzero((diff[:-1] < 0.0) & (diff[1:] >= 0.0))
    if not len(crossings):
        return None, None
    idx = int(crossings[0])
    d0, d1 = float(diff[idx]), float(diff[idx + 1])
    frac = -d0 / max(d1 - d0, 1.0e-30)
    lf0, lf1 = math.log(float(f[idx])), math.log(float(f[idx + 1]))
    f_cross = math.exp(lf0 + frac * (lf1 - lf0))
    z0 = 1.0 / max(float(mag_s[idx]), 1.0e-30)
    z1 = 1.0 / max(float(mag_s[idx + 1]), 1.0e-30)
    z_cross = math.exp(math.log(z0) + frac * (math.log(z1) - math.log(z0)))
    return float(f_cross), float(z_cross)


def _find_antiresonances(f: np.ndarray, complex_z: np.ndarray) -> list[dict[str, float]]:
    """Interior local maxima of ``|Z(f)|`` corresponding to parallel LC anti-resonances."""
    mag = np.abs(complex_z)
    if len(mag) < 3:
        return []
    peaks: list[dict[str, float]] = []
    for i in range(1, len(mag) - 1):
        # True parallel anti-resonance transitions from inductive (+Im) to capacitive (-Im)
        # or exhibits an interior local peak above adjacent valleys.
        if (
            mag[i] > mag[i - 1]
            and mag[i] >= mag[i + 1]
            and complex_z[i - 1].imag > 0.0
            and complex_z[i + 1].imag < complex_z[i - 1].imag
        ):
            f0 = float(f[i])
            z_pk = float(mag[i])
            # Estimate -3 dB bandwidth Q around the peak when bracketed, else loss-angle Q.
            target_3db = z_pk / math.sqrt(2.0)
            left = np.flatnonzero(mag[:i] <= target_3db)
            right = np.flatnonzero(mag[i + 1 :] <= target_3db)
            if len(left) and len(right):
                fl = float(f[left[-1]])
                fr = float(f[i + 1 + right[0]])
                q_est = f0 / max(fr - fl, 1.0e-9 * f0)
            else:
                q_est = z_pk / max(float(complex_z[i].real), 1.0e-9)
            peaks.append(
                dict(
                    freq_hz=f0,
                    z_ohm=z_pk,
                    q_factor=float(max(0.5, min(q_est, 1.0e4))),
                )
            )
    return peaks


def evaluate_pdn_targets(
    board,
    intent,
    *,
    ripple_pct=None,
    step_a=None,
    points=181,
    f_min_hz=1e3,
    f_max_hz=3e8,
    mask=None,
    source_r_ohm=None,
    source_l_nh=None,
    bga_loop_nh=None,
):
    if (
        not 0 < f_min_hz < f_max_hz
        or not 3 <= points <= 32769
        or (ripple_pct is not None and ripple_pct <= 0)
        or (step_a is not None and step_a <= 0)
        or (source_r_ohm is not None and source_r_ohm <= 0)
        or (source_l_nh is not None and source_l_nh < 0)
        or (bga_loop_nh is not None and (not math.isfinite(bga_loop_nh) or bga_loop_nh < 0))
    ):
        raise ValueError("Invalid PDN sweep or current/ripple budget")
    f = np.geomspace(f_min_hz, f_max_hz, points)
    w = 2.0 * np.pi * f
    s = 1j * w
    intent = intent.with_declared_loads()
    rails, flow = power_flow(intent.rails, [*intent.bucks, *intent.boosts])
    cu_stack = board.copper_layers()
    layers = [layer.name for layer in cu_stack]
    cu_t_mean = float(np.mean([ly.thickness_m for ly in cu_stack])) if cu_stack else 35.0e-6
    z_map = board_layer_z_positions_mm(board, 1.6)
    results = []
    warnings = []
    dnp = {c.refdes for c in board.components if c.dnp}
    comp_by_ref = {c.refdes: c for c in board.components}
    reg_by_out = {r.output_net: r for r in intent.regulators if r.output_net}
    load_prov_map = (
        intent.analysis.get("inference", {}).get("load_provenance", {})
        if isinstance(intent.analysis, dict) and isinstance(intent.analysis.get("inference"), dict)
        else {}
    )
    # Resolve the same load eligibility and warning order before extracting
    # mounting paths. Only a load with a target consumes its rail's decaps.
    targets = []
    needed = {}
    for rail in rails:
        gnd = rail.return_gnd_net or intent.primary_ground_net() or "GND"
        loads = [r for r in rail.load_refs if r not in dnp]
        valid = []
        for ref in loads:
            pads = [p for p in board.pads_on_net(rail.net) if p.refdes == ref]
            gnd_pads = [p for p in board.pads_on_net(gnd) if p.refdes == ref]
            load = next((x for x in intent.loads if x.net == rail.net and x.refdes == ref), None)
            ic_comp = comp_by_ref.get(ref)
            load_spec = lookup_load_spec(component=ic_comp) if ic_comp is not None else None

            delta = None
            step_prov = None
            if step_a is not None:
                delta = float(step_a)
                step_prov = make_provenance(delta, "user", "high", f"User step_a={delta:g} A")
            elif load and load.load_step:
                delta = float(load.load_step.step_a)
                lp = load_prov_map.get(f"{ref}.{rail.net}", {})
                step_prov = lp.get("step_a") or make_provenance(
                    delta, "power_tree_derived", "medium", f"Intent load_step={delta:g} A"
                )
            elif rail.sink_currents.get(ref):
                delta = float(rail.sink_currents[ref])
                step_prov = make_provenance(
                    delta,
                    "power_tree_derived",
                    "medium",
                    f"Rail sink_currents[{ref}]={delta:g} A",
                )
            elif rail.max_current_a:
                delta = float(rail.max_current_a) / len(loads)
                step_prov = make_provenance(
                    delta,
                    "power_tree_derived",
                    "low",
                    f"Equal share of rail max_current_a "
                    f"({rail.max_current_a:g} A / {len(loads)})",
                )
            elif load_spec is not None:
                if load_spec.params.get("step_di_a") is not None:
                    delta = float(load_spec.params["step_di_a"])
                    step_prov = load_spec.provenance(
                        "step_di_a",
                        value=delta,
                        basis=(
                            f"{load_spec.canonical_name} ({load_spec.datasheet_ref}): "
                            f"step_di={delta:g} A"
                        ),
                    )
                elif (
                    load_spec.params.get("i_typ_a") is not None
                    or load_spec.params.get("iq_operating_a") is not None
                ):
                    i_base = float(
                        load_spec.params.get("i_typ_a")
                        if load_spec.params.get("i_typ_a") is not None
                        else load_spec.params["iq_operating_a"]
                    )
                    delta = round(max(1e-4, 0.5 * i_base), 6)
                    step_prov = make_provenance(
                        delta,
                        "power_tree_derived",
                        load_spec.confidence,
                        f"{load_spec.canonical_name} ({load_spec.datasheet_ref}): "
                        f"50% of i_typ={i_base:g} A",
                    )
            elif rail.suggested_current_a and _ACTIVE_DEVICE_REF_RE.match(ref):
                delta = round(max(1e-4, 0.5 * float(rail.suggested_current_a) / len(loads)), 6)
                step_prov = make_provenance(
                    delta,
                    "power_tree_derived",
                    "low",
                    f"50% share of suggested rail current "
                    f"({rail.suggested_current_a:g} A / {len(loads)})",
                )

            if not pads or not delta or not rail.nominal_voltage_v:
                warnings.append(f"{rail.net}/{ref}: missing pads, step or voltage")
                continue

            if ripple_pct is not None:
                eff_ripple_pct = float(ripple_pct)
                rip_prov = make_provenance(
                    eff_ripple_pct, "user", "high", f"User ripple_pct={eff_ripple_pct:g}%"
                )
            elif load_spec is not None and load_spec.params.get("vtol_pct") is not None:
                eff_ripple_pct = float(load_spec.params["vtol_pct"])
                rip_prov = load_spec.provenance(
                    "vtol_pct",
                    value=eff_ripple_pct,
                    basis=(
                        f"{load_spec.canonical_name} ({load_spec.datasheet_ref}): "
                        f"Vtol=±{eff_ripple_pct:g}%"
                    ),
                )
            else:
                eff_ripple_pct = 5.0
                rip_prov = make_provenance(
                    eff_ripple_pct, "heuristic_default", "low", "Default 5% PDN ripple budget"
                )

            valid.append((ref, pads, gnd_pads, delta, eff_ripple_pct, step_prov, rip_prov))
        if valid:
            targets.append((rail, gnd, valid))
            needed.setdefault(gnd, set()).add(rail.net)

    active_cache = _active_mountings.get()
    mount_scope = (
        nullcontext()
        if (active_cache is not None and active_cache[0] is board)
        else MountingCache().scope(board)
    )
    ic_best_pairs: dict[tuple[str, str], tuple] = {}
    ic_mountings: dict[tuple[str, str], tuple] = {}
    if len(layers) >= 2:
        for rail, _gnd, valid in targets:
            for ref, pads, gnd_pads, *_ in valid:
                if not gnd_pads:
                    continue
                same_layer_pairs = [
                    (pp, gp)
                    for pp in pads[:4]
                    for gp in gnd_pads[:4]
                    if pp.layer == gp.layer
                ]
                if same_layer_pairs:
                    ic_best_pairs[rail.net, ref] = min(
                        same_layer_pairs,
                        key=lambda pair: math.hypot(
                            pair[0].x_mm - pair[1].x_mm, pair[0].y_mm - pair[1].y_mm
                        ),
                    )
    with mount_scope:
        caps = {
            gnd: auto_detect_decaps(board, gnd, layers, intent=intent, power_nets=nets)
            for gnd, nets in needed.items()
        }
        if ic_best_pairs:
            pair_keys = list(ic_best_pairs)
            pair_vals = [ic_best_pairs[k] for k in pair_keys]
            for k, m_res in zip(
                pair_keys, extract_mountings(board, z_map, pair_vals), strict=True
            ):
                ic_mountings[k] = m_res

    r_sheet_skin = np.array(
        [sheet_impedance_ohm_per_sq(float(freq), cu_t_mean, 0).real for freq in f],
        dtype=float,
    )
    r_sheet_dc = float(sheet_impedance_ohm_per_sq(0.0, cu_t_mean, 0).real)
    r_sheet_ac_extra = np.maximum(0.0, r_sheet_skin - r_sheet_dc)
    pour_overlap_cache: dict[tuple[str, str], object] = {}

    study_progress("mesh_ports", finish=True)
    count = sum(len(valid) for _, _, valid in targets)
    for rail, gnd, valid in targets:
        c_plane, td_plane, h_plane = _plane_cavity_overlap(
            board, rail.net, gnd, z_map, by_layer_net=pour_overlap_cache
        )
        rail_reg = reg_by_out.get(rail.net)
        if source_r_ohm is not None:
            eff_src_r = float(source_r_ohm)
            src_r_prov = make_provenance(
                eff_src_r, "user", "high", f"User source_r_ohm={eff_src_r:g} ohm"
            )
        elif rail_reg is not None and rail_reg.load_line_ohm > 0:
            eff_src_r = float(rail_reg.load_line_ohm)
            src_r_prov = make_provenance(
                eff_src_r,
                "power_tree_derived",
                "medium",
                f"Regulator {rail_reg.refdes} load_line_ohm",
            )
        elif (
            rail_reg is not None
            and rail_reg.phases
            and any(p.resistance_ohm > 0 for p in rail_reg.phases)
        ):
            phase_rs = [p.resistance_ohm for p in rail_reg.phases if p.resistance_ohm > 0]
            eff_src_r = max(1e-3, 1.0 / sum(1.0 / r for r in phase_rs))
            src_r_prov = make_provenance(
                eff_src_r,
                "power_tree_derived",
                "medium",
                f"Regulator {rail_reg.refdes} phase inductor DCR ({eff_src_r * 1e3:g} mOhm)",
            )
        else:
            eff_src_r = 0.01
            src_r_prov = make_provenance(
                eff_src_r, "heuristic_default", "low", "Default VRM output R (10 mOhm)"
            )

        if source_l_nh is not None:
            eff_src_l_nh = float(source_l_nh)
            src_l_prov = make_provenance(
                eff_src_l_nh, "user", "high", f"User source_l_nh={eff_src_l_nh:g} nH"
            )
        else:
            eff_src_l_nh = 1.0
            src_l_prov = make_provenance(
                eff_src_l_nh, "heuristic_default", "low", "Default VRM output L (1.0 nH)"
            )

        for ref, pads, gnd_pads, delta, eff_ripple_pct, step_prov, rip_prov in valid:
            study_progress("study_solve", f"目标阻抗 · {rail.net} / {ref}", len(results), count)
            target = abs(rail.nominal_voltage_v) * eff_ripple_pct / 100 / delta
            limit = np.full_like(f, target)
            if mask is not None:
                values = np.asarray(mask, float)
                if (
                    values.ndim != 2
                    or values.shape[1] != 2
                    or not len(values)
                    or np.any(values <= 0)
                    or np.any(np.diff(values[:, 0]) <= 0)
                ):
                    raise ValueError("Specify positive ascending [Hz, ohm] limits")
                limit = np.interp(np.log(f), np.log(values[:, 0]), values[:, 1])
            dielectric = [
                layer.thickness_m for layer in board.stackup if layer.kind == "dielectric"
            ]
            height = min(dielectric, default=0.0002)
            ic_comp = comp_by_ref.get(ref)
            ic_layer = ic_comp.layer if ic_comp is not None else pads[0].layer

            # Full 2-terminal IC physics activates whenever the load IC has ground return pads;
            # 1-pad abstract point probes preserve the exact closed-form calibration contract.
            two_terminal_ic = bool(gnd_pads)
            ic_mount_esl_h = 0.0
            ic_cavity_pts = [(p.x_mm, p.y_mm) for p in pads]
            ic_pad_r_mm = max(
                0.10,
                float(
                    np.mean([math.sqrt(max(p.width_mm * p.height_mm, 0.01) / math.pi) for p in pads])
                ),
            )
            if two_terminal_ic and len(layers) >= 2 and (rail.net, ref) in ic_mountings:
                pp_best, _gp_best = ic_best_pairs[rail.net, ref]
                ic_m = ic_mountings[rail.net, ref]
                ic_details = ic_m[4]
                if ic_m[0] > 0.0:
                    # Separate upper package-to-reference loop from lower cavity barrel.
                    p_c, g_c = ic_m[2], ic_m[3]
                    ic_mount_esl_h = float(ic_m[0])
                    if p_c and g_c:
                        zp = z_map.get(p_c[0], 0.0)
                        zg = z_map.get(g_c[0], 0.0)
                        z0 = z_map.get(pp_best.layer, 0.0)
                        gap_ic = abs(zp - zg)
                        if gap_ic > 0.05 and (zp - z0) * (zg - z0) > 0:
                            far_rows = (
                                ic_details.get("ground", [])
                                if abs(zg - z0) > abs(zp - z0)
                                else ic_details.get("power", [])
                            )
                            if far_rows:
                                ic_cavity_pts = [tuple(r["contact"][1:]) for r in far_rows]
                                d_ic = float(far_rows[0].get("drill_mm", 0.3))
                                w_ic = [float(r.get("current_fraction", 1.0)) for r in far_rows]
                                ic_pad_r_mm = max(0.08, 0.5 * d_ic)
                                l_ic_lower = sum(
                                    (wi * wi) * via_partial_inductance_h(d_ic, gap_ic * 1.0e-3)
                                    for wi in w_ic
                                )
                                ic_mount_esl_h = max(0.0, ic_mount_esl_h - l_ic_lower)

            def spread(
                x,
                y,
                pads=pads,
                height=height,
                ic_pad_r_mm=ic_pad_r_mm,
                two_terminal_ic=two_terminal_ic,
                ic_cavity_pts=ic_cavity_pts,
            ):
                r_ref = ic_pad_r_mm if two_terminal_ic else 0.2
                pts = ic_cavity_pts if two_terminal_ic else [(p.x_mm, p.y_mm) for p in pads]
                dist = min(math.hypot(x - px, y - py) for px, py in pts)
                return 2e-7 * height * math.log1p(dist / r_ref)

            src_h = h_plane if (two_terminal_ic and h_plane > 0.0) else height
            src = min(
                (
                    spread(p.x_mm, p.y_mm, height=src_h)
                    for p in board.pads_on_net(rail.net)
                    if p.refdes in rail.source_refs
                ),
                default=0.0,
            )
            y_source = 1.0 / (eff_src_r + s * (eff_src_l_nh * 1e-9 + src))
            y_same_side = np.zeros_like(s)
            y_opp_side = np.zeros_like(s)
            ranking = []
            for cap in caps[gnd]:
                if cap.power_net != rail.net:
                    continue
                is_same_side = bool(cap.layer == ic_layer)
                gap = _spreading_height(board, z_map, cap, height)
                if two_terminal_ic:
                    entry_paths, r_cap_mm, redundant_h = _cap_cavity_entry(cap, z_map)
                    r_eff = math.sqrt(ic_pad_r_mm * r_cap_mm)
                    extra = _spreading(
                        cap,
                        pads,
                        gap,
                        radius_mm=r_eff,
                        targets_xy=ic_cavity_pts,
                        cap_paths=entry_paths,
                    )
                    eff_cap_esl = max(0.15e-9, cap.esl_h - redundant_h)
                    loop = eff_cap_esl + extra
                    # Copper plane skin loss along the radial spreading squares.
                    n_sq_spread = extra / max(2.0e-7 * max(gap, 2.5e-5) * 2.0 * math.pi, 1.0e-12)
                    r_branch = cap.esr_ohm + n_sq_spread * r_sheet_ac_extra
                else:
                    extra = _spreading(cap, pads, gap)
                    loop = cap.esl_h + extra
                    r_branch = cap.esr_ohm
                y_cap = 1.0 / (r_branch + s * loop + 1.0 / (s * cap.capacitance_f))
                if is_same_side:
                    y_same_side = y_same_side + y_cap
                else:
                    y_opp_side = y_opp_side + y_cap
                ranking.append(
                    dict(
                        **cap.to_dict(),
                        same_side=is_same_side,
                        total_loop_nh=loop * 1e9,
                        spreading_nh=extra * 1e9,
                        spreading_gap_mm=gap * 1e3,
                        suggestion="move_closer"
                        if extra + cap.mounting_esl_h > loop * 0.5
                        else "check_bias_and_value",
                    )
                )
            ranking.sort(key=lambda r: r["total_loop_nh"])

            y_plane = np.zeros_like(s)
            if two_terminal_ic and c_plane > 0.0:
                y_diel = w * c_plane * (td_plane + 1j)
                # Include local plane entry spreading inductance & AC skin damping into the cavity capacitance.
                l_plane_entry = 2.0e-7 * max(h_plane, height) * 0.35
                z_plane = 0.25 * r_sheet_skin + s * l_plane_entry + 1.0 / y_diel
                y_plane = 1.0 / z_plane

            y_shunt_total = y_same_side + y_opp_side + y_plane
            admittance = y_source + y_shunt_total
            complex_z = 1.0 / admittance
            if two_terminal_ic and ic_mount_esl_h > 0.0:
                complex_z = complex_z + s * ic_mount_esl_h

            if bga_loop_nh:
                # Die sees the package in series with the complete board driving-point impedance.
                complex_z = complex_z + s * (bga_loop_nh * 1e-9)

            shunt_cross_hz, shunt_cross_ohm = _crossover_point(f, y_shunt_total, y_source)
            same_cross_hz, same_cross_ohm = _crossover_point(
                f, y_same_side, y_source + y_opp_side + y_plane
            )
            opp_cross_hz, opp_cross_ohm = _crossover_point(
                f, y_opp_side, y_source + y_same_side + y_plane
            )
            antires_peaks = _find_antiresonances(f, complex_z)

            z = abs(complex_z)
            ratio = z / limit
            changes = np.flatnonzero(np.diff(np.r_[False, ratio > 1, False])).reshape(-1, 2)
            bands = [
                dict(
                    start_hz=f[a],
                    end_hz=f[b - 1],
                    peak_hz=f[a + np.argmax(z[a:b])],
                    peak_ratio=float(max(ratio[a:b])),
                )
                for a, b in changes
            ]
            results.append(
                dict(
                    refdes=ref,
                    net=rail.net,
                    step_a=delta,
                    ripple_pct=eff_ripple_pct,
                    target_provenance=dict(
                        step_a=step_prov,
                        ripple_pct=rip_prov,
                        source_r_ohm=src_r_prov,
                        source_l_nh=src_l_prov,
                    ),
                    frequency_hz=f.tolist(),
                    z_ohm=z.tolist(),
                    z_ri_ohm=np.column_stack([complex_z.real, complex_z.imag]).tolist(),
                    target_ohm=limit.tolist(),
                    worst_ratio=float(max(ratio)),
                    violations=bands,
                    capacitors=ranking,
                    plane_capacitance_pf=round(c_plane * 1.0e12, 4),
                    ic_mounting_esl_nh=round(ic_mount_esl_h * 1.0e9, 4),
                    shunt_crossover_hz=shunt_cross_hz,
                    shunt_crossover_ohm=shunt_cross_ohm,
                    same_side_crossover_hz=same_cross_hz,
                    same_side_crossover_ohm=same_cross_ohm,
                    opposite_side_crossover_hz=opp_cross_hz,
                    opposite_side_crossover_ohm=opp_cross_ohm,
                    antiresonance_peaks=antires_peaks,
                    passed=not bands,
                    **tags("pdn", "estimate", "RLC spreading and lumped source"),
                )
            )
    return dict(
        ics=results,
        mounting_accuracy=tags("mounting_esl")["accuracy"],
        warnings=warnings,
        converters=flow,
        worst_ic_pdn_ratio=max((r["worst_ratio"] for r in results), default=None),
        **tags("pdn", "estimate", "Load pad RLC screening"),
    )

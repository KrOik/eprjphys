"""Load-pad driving point screening with spreading L and a per-load target mask."""

import math
from dataclasses import replace

import numpy as np

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.intent import BoostSpec, PowerRailIntent

from .decap_ports import contacts
from .gnd_return import _auto_detect_decaps, _dielectric_between_layers
from .mesh_25d import _board_layer_z_positions_mm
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
        * (_dielectric_between_layers(board, p[0], g[0], z)[0] if p[0] != g[0] else fallback)
        for p, wi in power
        for g, wj in ground
    )


def _spreading(cap, pads, height):
    """Energy distance from a load pad to the weighted power landings.

    Polarize the same logarithmic sheet kernel as the source connection.
    For one landing this reduces to the familiar point spreading inductance.
    """
    paths = contacts(cap, "power") or [(cap.power_contact or (cap.layer, cap.x_mm, cap.y_mm), 1.0)]

    def kernel(a, b):
        return 2e-7 * height * math.log1p(math.dist(a, b) / 0.2)

    self_term = 0.5 * sum(wi * wj * kernel(a[1:], b[1:]) for a, wi in paths for b, wj in paths)
    value = min(sum(w * kernel(a[1:], (p.x_mm, p.y_mm)) for a, w in paths) for p in pads)
    return max(0.0, value - self_term)


def evaluate_pdn_targets(
    board,
    intent,
    *,
    ripple_pct=5.0,
    step_a=None,
    points=181,
    f_min_hz=1e3,
    f_max_hz=3e8,
    mask=None,
    source_r_ohm=0.01,
    source_l_nh=1.0,
):
    if (
        not 0 < f_min_hz < f_max_hz
        or not 3 <= points <= 32769
        or ripple_pct <= 0
        or (step_a is not None and step_a <= 0)
        or source_r_ohm <= 0
        or source_l_nh < 0
    ):
        raise ValueError("Invalid PDN sweep or current/ripple budget")
    f = np.geomspace(f_min_hz, f_max_hz, points)
    s = 2j * np.pi * f
    intent = intent.with_declared_loads()
    rails, flow = power_flow(intent.rails, [*intent.bucks, *intent.boosts])
    layers = [layer.name for layer in board.copper_layers()]
    z_map = _board_layer_z_positions_mm(board, 1.6)
    results = []
    warnings = []
    dnp = {c.refdes for c in board.components if c.dnp}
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
            load = next((x for x in intent.loads if x.net == rail.net and x.refdes == ref), None)
            delta = (
                step_a
                or (load.load_step.step_a if load and load.load_step else None)
                or (rail.sink_currents.get(ref) or (rail.max_current_a or 0) / len(loads))
            )
            if not pads or not delta or not rail.nominal_voltage_v:
                warnings.append(f"{rail.net}/{ref}: missing pads, step or voltage")
                continue
            valid.append((ref, pads, delta))
        if valid:
            targets.append((rail, gnd, valid))
            needed.setdefault(gnd, set()).add(rail.net)

    caps = {
        gnd: _auto_detect_decaps(board, gnd, layers, intent=intent, power_nets=nets)
        for gnd, nets in needed.items()
    }
    study_progress("mesh_ports", finish=True)
    count = sum(len(valid) for _, _, valid in targets)
    for rail, gnd, valid in targets:
        for ref, pads, delta in valid:
            study_progress("study_solve", f"目标阻抗 · {rail.net} / {ref}", len(results), count)
            target = abs(rail.nominal_voltage_v) * ripple_pct / 100 / delta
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

            def spread(x, y, pads=pads, height=height):
                dist = min(math.hypot(x - p.x_mm, y - p.y_mm) for p in pads)
                return 2e-7 * height * math.log1p(dist / 0.2)

            src = min(
                (
                    spread(p.x_mm, p.y_mm)
                    for p in board.pads_on_net(rail.net)
                    if p.refdes in rail.source_refs
                ),
                default=0.0,
            )
            admittance = 1 / (source_r_ohm + s * (source_l_nh * 1e-9 + src))
            ranking = []
            for cap in caps[gnd]:
                if cap.power_net != rail.net:
                    continue
                gap = _spreading_height(board, z_map, cap, height)
                extra = _spreading(cap, pads, gap)
                loop = cap.esl_h + extra
                admittance += 1 / (cap.esr_ohm + s * loop + 1 / (s * cap.capacitance_f))
                ranking.append(
                    dict(
                        **cap.to_dict(),
                        total_loop_nh=loop * 1e9,
                        spreading_nh=extra * 1e9,
                        spreading_gap_mm=gap * 1e3,
                        suggestion="move_closer"
                        if extra + cap.mounting_esl_h > loop * 0.5
                        else "check_bias_and_value",
                    )
                )
            ranking.sort(key=lambda r: r["total_loop_nh"])
            complex_z = 1 / admittance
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
                    frequency_hz=f.tolist(),
                    z_ohm=z.tolist(),
                    z_ri_ohm=np.column_stack([complex_z.real, complex_z.imag]).tolist(),
                    target_ohm=limit.tolist(),
                    worst_ratio=float(max(ratio)),
                    violations=bands,
                    capacitors=ranking,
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

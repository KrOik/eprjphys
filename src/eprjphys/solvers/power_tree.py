"""Nonlinear multi-return power tree over Schur-reduced copper islands."""

from collections import defaultdict
from dataclasses import replace

import numpy as np

from eprjphys.core.intent import LoadGroupIntent, PhasePinSpec, PinGroup, RegulatorIntent
from eprjphys.core.ir import ThermalEdgeClamp, ViaPlatingRule
from eprjphys.core.power_components import is_external_power_entry_ref, supply_contacts
from eprjphys.core.spice_passive import DiodeModel, parse_spice

from .dc_ir_core import resolve_board_terminals
from .mesh_25d import BoardDiscretization
from .mesh_geometry import board_layer_z_positions_mm
from .pdn_network import _contact, _CopperBlock
from .thermal_25d import (
    ThermalLayerSpec,
    ThermalMaterialProps,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)


class DisconnectedLoadsError(ValueError):
    """Loads with missing pads or an island that has no device branch."""

    def __init__(self, failures):
        self.failures = failures
        super().__init__("DISCONNECTED " + "；".join(f["reason"] for f in failures))


def apply_materials(board, config):
    rules = [ViaPlatingRule(**r) for r in config.get("via_rules", [])]

    def apply(v):
        for r in rules:
            if v.hole_type == r.hole_type and r.drill_min_mm <= v.drill_mm < r.drill_max_mm:
                return replace(
                    v,
                    plating_m=r.plating_m,
                    fill_sigma_s_per_m=r.fill_sigma_s_per_m,
                    fill_k_w_per_mk=r.fill_k_w_per_mk,
                )
        return v

    return replace(
        board,
        vias=[apply(v) for v in board.vias],
        stackup=[replace(s, **config.get("layers", {}).get(s.name, {})) for s in board.stackup],
    )


def terminals(board, net, ref, pins=(), large=False):
    names = {str(p) if "." in str(p) else f"{ref}.{p}" for p in pins}
    refs = {s.split(".")[0] for s in names} or {ref}
    try:
        terms = resolve_board_terminals(board, net, source_refs=tuple(refs))[0]
    except ValueError as exc:
        raise ValueError(f"DISCONNECTED {net} {ref}: {exc}") from exc
    if names:
        terms = [t for t in terms if t.name in names]
    if not terms or names - {t.name for t in terms}:
        raise ValueError(f"DISCONNECTED {net} {ref} {sorted(names)}")
    if large:
        for i, t in enumerate(terms):
            x, y, w, h = t.region
            if w * h > 10:
                hole = next(p.drill_mm for p in board.pads if f"{p.refdes}.{p.pin}" == t.name)
                terms[i] = replace(t, region=(x, y, hole or w * 0.5, hole or h * 0.5))
    return terms


def tree_entries(board, intent, *, unconfirmed_current_a: float | None = None):
    regs = list(intent.regulators)
    loads = list(intent.loads)
    driven = {r.output_net for r in [*regs, *intent.series_links]}
    converter_inputs = {(r.input_net, r.refdes) for r in regs if r.input_net and r.kind != "source"}
    for rail in intent.rails:
        # Inferred rails mirror the v0.2 tree for older screens. Its inputs are
        # already in the branch equations; injecting them again doubles the load.
        if intent.auto_inferred and regs and loads and not rail.confirmed:
            continue
        g = rail.return_gnd_net or intent.primary_ground_net() or "GND"
        if rail.net not in driven and rail.source_refs and rail.nominal_voltage_v:
            regs.append(
                RegulatorIntent(
                    rail.source_refs[0],
                    rail.net,
                    rail.nominal_voltage_v,
                    output_ground_net=g,
                    confirmed=rail.confirmed,
                    phases=[PhasePinSpec(x) for x in rail.source_refs],
                )
            )
        if (rail.load_refs or rail.sink_currents) and not any(x.net == rail.net for x in loads):
            if (
                not rail.confirmed
                and not rail.sink_currents
                and all(
                    (rail.net, ref.partition(".")[0]) in converter_inputs
                    for ref in (*rail.load_refs, *rail.sink_weights)
                )
            ):
                continue
            total_current_a = rail.max_current_a
            if (
                total_current_a is None
                and not rail.confirmed
                and not rail.sink_currents
                and unconfirmed_current_a is not None
            ):
                total_current_a = unconfirmed_current_a
            _, terms, _ = resolve_board_terminals(
                board,
                rail.net,
                sink_refs=rail.load_refs,
                total_current_a=total_current_a,
                sink_currents=rail.sink_currents,
                sink_weights=rail.sink_weights,
            )
            groups = defaultdict(list)
            for term in terms:
                ref, pin = term.name.split(".", 1)
                # Discard the converter's inferred share after distribution so it
                # does not increase other loads on the same legacy rail.
                if (
                    not rail.confirmed
                    and (rail.net, ref) in converter_inputs
                    and ref not in rail.sink_currents
                    and term.name not in rail.sink_currents
                ):
                    continue
                groups[ref].append(PinGroup([pin], term.current_a))
            loads.extend(
                LoadGroupIntent(
                    ref, rail.net, ground_net=g, pin_groups=pins, confirmed=rail.confirmed
                )
                for ref, pins in groups.items()
            )
    return regs, loads


def diode_for(models, key):
    obj = models.get("diodes", {}).get(key)
    if obj is not None:
        return DiodeModel(**obj)
    return next(iter(parse_spice(models["spice"][key]).models.values()))


def solve_power_tree(board, intent, *, dx_mm=0.5, grid=None, ideal_return=False, **options):
    """Keep each physical ground independent. Only one gauge per isolated domain."""
    regs, loads = tree_entries(board, intent)
    if not regs or not loads:
        raise ValueError("Power tree needs regulators and loads")
    if grid is None:
        grid = BoardDiscretization(board, dx_mm, use_cut_cells=True)
    else:
        grid.check_board(board)
        dx_mm = grid.dx_mm
    ports = []
    registry = {}
    contacts = supply_contacts(board) if intent.auto_inferred else {}
    refs = set()
    tied = set()

    def port(net, ref, pins=(), ground=False):
        if ground and ideal_return:
            return -1
        pins = pins or contacts.get((ref, net), ())
        terms = terminals(board, net, ref, pins, options.get("large_pad_as_copper", False))
        key = net, tuple(t.name for t in terms)
        if key not in registry:
            registry[key] = len(ports)
            ports.append(_contact(grid.copper(net), net, terms))
        return registry[key]

    nominal = {r.output_net: r.voltage_v for r in regs}
    for _ in intent.series_links:
        for link in intent.series_links:
            if link.input_net in nominal:
                nominal[link.output_net] = nominal[link.input_net]
    branches = []
    devices = []
    for r in regs:
        g = port(r.output_ground_net, r.refdes, ground=True)
        if r.kind in {"source", "isolated"} and g >= 0:
            refs.add(ports[g].island)
            tied.add(g)
        phases = r.phases or [PhasePinSpec(r.refdes)]
        ids = []
        for p in phases:
            i = port(r.output_net, p.refdes, p.pins)
            tied.add(i)
            ids.append(len(branches))
            branches.append((i, g))
        sense = []
        if r.sense_pins or r.ground_sense_pins:
            sense.append(
                (
                    port(r.output_net, r.refdes, r.sense_pins)
                    if r.sense_pins
                    else branches[ids[0]][0],
                    port(r.output_ground_net, r.refdes, r.ground_sense_pins, True)
                    if r.ground_sense_pins
                    else g,
                )
            )
        for plus, minus in r.mesh_sense_points:
            sense.append(
                (
                    port(r.output_net, r.refdes, [plus]),
                    port(r.output_ground_net, r.refdes, [minus], True),
                )
            )
        inp = None
        if r.kind != "source":
            inp = len(branches)
            branches.append(
                (port(r.input_ground_net, r.refdes, ground=True), port(r.input_net, r.refdes))
            )
        devices.append((r, phases, ids, sense, inp))
    links = []
    for link in intent.series_links:
        diode = diode_for(intent.models, link.diode) if link.diode else None
        resistance = link.resistance_ohm
        if link.spice:
            z = parse_spice(intent.models["spice"][link.spice]).impedance([0.001])[0]
            if abs(z.imag) > 1e-3:
                raise ValueError(f"DISCONNECTED DC path {link.refdes}")
            resistance += z.real
        links.append((len(branches), link, diode, resistance))
        branches.append((port(link.output_net, link.refdes), port(link.input_net, link.refdes)))
    # An island containing only current sinks cannot satisfy KCL. Diagnose these
    # here, before a singular Schur system obscures which branch caused it.
    branch_islands = {ports[i].island for pair in branches for i in pair if i >= 0}
    sinks = []
    failures = []
    for load in loads:
        try:
            for group in load.pin_groups or [PinGroup([], load.current_a)]:
                path = "supply"
                pins = group.pins or contacts.get((load.refdes, load.net), ())
                terms = terminals(board, load.net, load.refdes, pins)
                for t in terms:
                    path = "supply"
                    i = port(load.net, load.refdes, [t.name])
                    if ports[i].island not in branch_islands:
                        raise ValueError(f"DISCONNECTED copper island at {t.name}")
                    path = "return"
                    g = port(load.ground_net, load.refdes, group.ground_pins, True)
                    if g >= 0 and ports[g].island not in branch_islands:
                        raise ValueError(f"DISCONNECTED copper island at {load.refdes}")
                    sinks.append((load, t.name, i, g, group.current_a / len(terms)))
        except ValueError as exc:
            detail = str(exc)
            if not detail.startswith("DISCONNECTED") and "does not overlap copper" not in detail:
                raise
            terminal_net = load.net if path == "supply" else load.ground_net
            side = "供电" if path == "supply" else "回流"
            reason = "当前网格未连通" if "copper" in detail else "未匹配到焊盘"
            failures.append(
                dict(
                    net=load.net,
                    refdes=load.refdes,
                    path=path,
                    terminal_net=terminal_net,
                    reason=f"{load.net} · {load.refdes} 的{side}端（{terminal_net}）{reason}",
                    detail=detail,
                )
            )
    if failures:
        raise DisconnectedLoadsError(failures)
    # Last row is an ideal external return only in exploratory mode.
    n, b = len(ports) + 1, len(branches)
    injection = np.zeros((n, b))
    fixed = np.zeros(n)
    for j, (i, k) in enumerate(branches):
        injection[i, j] += 1
        injection[k, j] -= 1
    for load, _, i, g, current in sinks:
        sign = np.sign(nominal[load.net])
        fixed[i] -= sign * current
        fixed[g] += sign * current
    groups = defaultdict(dict)
    for i, p in enumerate(ports):
        groups[p.net][i] = p
    blocks = {}
    for net, contacts in groups.items():
        if options.get("mesh_backend") == "tri_p1":
            from .fem_25d_tri import TriangleBlock

            blocks[net] = TriangleBlock(
                board, net, grid, contacts, refs, options.get("via_grading", 3)
            )
        else:
            blocks[net] = _CopperBlock(
                grid.copper(net), contacts, tied, refs, 5, options.get("solver", "auto")
            )
    floating = [island for block in blocks.values() for island in block.floating]
    gauges = np.zeros((n, len(floating)))
    for j, key in enumerate(floating):
        gauges[:-1, j] = [p.island == key for p in ports]
    shape = (len(board.copper_layers()), len(grid.y_coords_mm), len(grid.x_coords_mm))
    temperature = np.full(shape, intent.ambient_temp_c, float)
    thermal = None
    heat = np.zeros(shape)
    tree = {}
    for cycle in range(12):
        z = np.zeros((n, n))
        for block in blocks.values():
            z[np.ix_(block.ids, block.ids)] = block.reduce(temperature, np.eye(len(block.ids)))
        response = np.column_stack((z @ injection, gauges))
        bias = z @ fixed
        # Branch voltage is positive in the direction opposite the injected current.
        diff = np.asarray([response[i] - response[k] for i, k in branches])
        base = np.asarray([bias[i] - bias[k] for i, k in branches])
        size = b + len(floating)
        matrix = np.zeros((size, size))
        matrix[b:, :b] = gauges.T @ injection
        rhs = np.zeros(size)
        rhs[b:] = -gauges.T @ fixed
        x = np.zeros(size)
        for iteration in range(80):
            matrix[:b] = diff
            rhs[:b] = -base
            voltage = diff @ x + base
            for r, phases, ids, sense, inp in devices:
                for j, p in zip(ids, phases, strict=True):
                    matrix[j, j] += p.resistance_ohm
                    matrix[j, ids] += r.load_line_ohm
                    rhs[j] += r.voltage_v + p.offset_v
                if sense:
                    # Common feedback shifts every phase equally, preserving relative DCR.
                    j = ids[0]
                    adjust = (
                        np.mean([response[a] - response[c] for a, c in sense], axis=0) - matrix[j]
                    )
                    adjust[ids] += r.load_line_ohm
                    matrix[ids] += adjust
                    rhs[ids] += base[j] - np.mean([bias[a] - bias[c] for a, c in sense])
                if inp is not None:
                    matrix[inp] = 0
                    matrix[inp, inp] = 1
                    vin = nominal[r.input_net] if not iteration else -voltage[inp]
                    vin = np.sign(nominal[r.input_net]) * max(
                        abs(vin), 0.01 * abs(nominal[r.input_net])
                    )
                    eff = r.efficiency_pct
                    if r.efficiency_curve:
                        eff = np.interp(abs(x[ids].sum()), *np.array(sorted(r.efficiency_curve)).T)
                    if not 0 < eff <= 100:
                        raise ValueError("Invalid efficiency curve")
                    matrix[inp, ids] = (
                        -1
                        if r.kind == "ldo"
                        else -(voltage[ids] if iteration else r.voltage_v) / (vin * eff * 0.01)
                    )
                    rhs[inp] = r.quiescent_current_a * np.sign(vin)
            for j, _, diode, resistance in links:
                matrix[j, j] += resistance
                if diode and iteration:
                    vf, rd, _ = diode.point(x[j], intent.ambient_temp_c)
                    matrix[j, j] += rd
                    rhs[j] -= vf - rd * x[j]
            try:
                new = np.linalg.solve(matrix, rhs)
            except np.linalg.LinAlgError as exc:
                raise ValueError("DISCONNECTED power, return, sense or redundant supply") from exc
            if not np.all(np.isfinite(new)):
                raise ValueError("Nonfinite power-tree solution")
            if np.max(abs(x - new)) < 1e-9:
                x = new
                break
            x = new if iteration == 0 else 0.75 * new + 0.25 * x
        else:
            raise ValueError("VRM_OUT_OF_REGULATION: power iteration did not converge")
        v = response @ x + bias
        amps = injection @ x[:b] + fixed
        for key in refs:
            if abs(sum(amps[i] for i, p in enumerate(ports) if p.island == key)) > 1e-7:
                raise ValueError("DISCONNECTED return domain")
        voltage = diff @ x + base
        heat.fill(0)
        offsets = dict(zip(floating, x[b:], strict=True))
        fields = {}
        for net, block in blocks.items():
            field = block.recover(
                temperature, amps[block.ids], offsets, nominal.get(net, 0), False, []
            )
            fields[net] = field
            heat += field.joule_power_map_w

        def deposit(i, watts, heat=heat):
            p = ports[i]
            coords = grid.copper(p.net).copper_coords[p.cells]
            np.add.at(heat, tuple(coords.T), p.weights * watts)

        tree_confirmed = (
            all(x.confirmed for x in [*regs, *loads, *intent.series_links]) and not ideal_return
        )
        role_labels = {
            "source": "外部输入端口",
            "ldo": "线性稳压器 (LDO)",
            "switcher": "开关稳压器",
            "isolated": "隔离电源",
        }
        sources = []
        failed = set()
        for r, _, ids, _, inp in devices:
            vin = -voltage[inp] if inp is not None else None
            pout = voltage[ids] @ x[ids]
            loss = vin * x[inp] - pout if vin is not None else 0
            is_ext = r.kind == "source"
            reg_confirmed = bool(r.confirmed and tree_confirmed)
            has_reg_limits = bool(r.input_range_v or (r.kind == "ldo" and r.dropout_v > 0))
            if is_ext or has_reg_limits:
                missing_reg_params: list[str] = []
                missing_reg_hint = ""
            elif r.kind == "ldo":
                missing_reg_params = ["dropout_v", "input_range_v"]
                missing_reg_hint = "未配置 LDO 压差 (dropout_v) 或输入电压范围 (input_range_v)"
            else:
                missing_reg_params = ["input_range_v"]
                missing_reg_hint = "未配置输入电压范围 (input_range_v)"
            if vin is not None:
                if (r.input_range_v and not r.input_range_v[0] <= vin <= r.input_range_v[1]) or (
                    r.kind == "ldo" and abs(vin) < abs(r.voltage_v) + r.dropout_v
                ):
                    failed.add(r.output_net)
                deposit(branches[ids[0]][0], max(0, loss))
            sources.append(
                dict(
                    refdes=r.refdes,
                    net=r.output_net,
                    kind=r.kind,
                    role="external_input" if is_ext else "regulator",
                    role_label_zh=(
                        "等效供电边界"
                        if is_ext and not is_external_power_entry_ref(r.refdes)
                        else role_labels.get(r.kind, "稳压器")
                    ),
                    confirmed=reg_confirmed,
                    trial=not reg_confirmed,
                    regulation_applicable=not is_ext,
                    regulation_verified=bool(not is_ext and reg_confirmed and has_reg_limits),
                    missing_regulation_params=missing_reg_params,
                    missing_regulation_hint_zh=missing_reg_hint,
                    dropout_v=r.dropout_v if r.dropout_v > 0 else None,
                    input_range_v=list(r.input_range_v) if r.input_range_v is not None else None,
                    dc_accuracy_pct_or_v=r.dc_accuracy_pct_or_v,
                    loop_bandwidth_hz=r.loop_bandwidth_hz,
                    iout_max_a=r.iout_max_a,
                    field_provenance=dict(r.field_provenance) if r.field_provenance else {},
                    phase_currents_a=x[ids].tolist(),
                    input_voltage_v=vin,
                    input_current_a=x[inp] if vin is not None else None,
                    output_power_w=pout,
                    loss_w=loss,
                    phase_voltages_v=voltage[ids].tolist(),
                    imbalance_mv=np.ptp(voltage[ids]) * 1000,
                    current_spread_a=np.ptp(x[ids]),
                )
            )
        series = {}
        for j, link, _, _ in links:
            deposit(branches[j][0], -voltage[j] * x[j])
            series[link.refdes] = dict(current_a=x[j], drop_v=-voltage[j])
        for _ in range(len(branches)):
            failed.update(
                r.output_net for r in [*regs, *intent.series_links] if r.input_net in failed
            )
        for row in sources:
            if row["net"] in failed:
                row["status"] = "VRM_OUT_OF_REGULATION"
            elif row["kind"] == "source":
                row["status"] = "EXTERNAL_INPUT"
            elif not row["regulation_verified"]:
                row["status"] = "UNVERIFIED"
            else:
                row["status"] = "PASS"
        rows = []
        for load, name, i, g, current in sinks:
            target = nominal[load.net]
            actual = v[i] - v[g]
            delta = (actual - target) * 1e3
            sgn = -1.0 if target < 0 else 1.0
            mag_delta = sgn * delta
            rail = intent.get_rail(load.net)
            load_confirmed = bool(load.confirmed and tree_confirmed)
            if abs(delta) > (rail.max_ir_drop_mv if rail else 50):
                status = "FAIL"
            elif not load_confirmed:
                status = "UNVERIFIED"
            else:
                status = "PASS"
            rows.append(
                dict(
                    net=load.net,
                    refdes=load.refdes,
                    pin=name,
                    current_a=current,
                    voltage_v=actual,
                    nominal_v=target,
                    delta_mv=delta,
                    drop_mv=max(0.0, -mag_delta),
                    boost_mv=max(0.0, mag_delta),
                    confirmed=load_confirmed,
                    trial=not load_confirmed,
                    status="VRM_OUT_OF_REGULATION" if load.net in failed else status,
                )
            )
        tree = dict(
            regulators=sources,
            loads=rows,
            series=series,
            iterations=iteration + 1,
            copper_loss_w=sum(f.joule_power_map_w.sum() for f in fields.values()),
            ideal_return=ideal_return,
            confirmed=tree_confirmed,
        )
        if not options.get("thermal"):
            break
        props = dict(options["thermal"])
        props["edge_clamps"] = [ThermalEdgeClamp(**c) for c in props.get("edge_clamps", [])]
        materials = ThermalMaterialProps(**props).with_coatings(board)
        layers = board.copper_layers()
        zmap = board_layer_z_positions_mm(board)
        xx, yy = grid.x_coords_mm, grid.y_coords_mm
        fill = grid.board_copper_fill()
        thermal = solve_thermal_25d(
            [
                ThermalLayerSpec(s.name, s.thickness_m, fill[i], zmap[s.name])
                for i, s in enumerate(layers)
            ],
            xx,
            yy,
            dx_mm,
            dx_mm,
            joule_power_map_w=heat,
            thermal_vias=board.vias,
            heat_sources=extract_device_heat_sources_from_board(board, intent=intent),
            materials=materials,
            ambient_temp_c=intent.ambient_temp_c,
            initial_temp_c=temperature,
        )
        tree["thermal"] = dict(
            peak_c=thermal.peak_temp_c,
            clamp_heat_w=thermal.clamp_heat_w,
            heat_balance_error_w=thermal.heat_balance_error_w,
            iterations=cycle + 1,
        )
        if np.max(abs(temperature - thermal.temperature_c)) < 0.01:
            break
        temperature = thermal.temperature_c
    else:
        raise ValueError("Electrothermal feedback failed to converge")
    return tree, fields, temperature

"""Sequential, bounded spatial verification for a single isothermal supply net."""

import math
import time
from collections import Counter
from dataclasses import asdict

import numpy as np

from .dc_ir_core import CachedDCIRModel, resolve_board_terminals
from .dc_types import DisconnectedSinksError
from .field_verification import dc_bounds, dc_metrics
from .loop_ir import GroundReturnDisconnectedError, solve_loop_ir_from_board
from .mesh_25d import GridLimitError
from .multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    evaluate_refinement_series,
)
from .worker_runner import SolverWorkerError, check_solver_cancelled

RESIDUAL_LIMIT = 1e-8


def _difference(a, b, floor, rtol):
    scale = max(abs(a), abs(b))
    limit = max(floor, rtol * scale)
    return dict(
        delta=b - a,
        relative=(b - a) / scale if scale else None,
        limit=limit,
        within=abs(b - a) <= limit,
    )


def _trend(changes, floor, span=None):
    """Require two acceptable steps without material reversals or renewed growth."""
    if len(changes) < 2:
        return "unknown"
    signed = [c["delta"] for c in changes if abs(c["delta"]) > floor]
    if any(a * b < 0 for a, b in zip(signed, signed[1:], strict=False)):
        return "oscillating"
    prev, last = changes[-2:]
    if abs(last["delta"]) > abs(prev["delta"]) + floor:
        return "growing"
    if not (prev["within"] and last["within"]):
        return "outside"
    if span is not None and not span["within"]:
        return "drifting"
    return "stable"


def _partition(model, ports):
    # Component numbers depend on mesh traversal. Compare memberships instead.
    mesh = model.mesh
    groups = {}
    for term in ports:
        nodes, _ = mesh.resolve_terminal_nodes(mesh.layer_names.index(term.layer), term.region)
        if not len(nodes) or not np.all(model.active_copper_flags[nodes]):
            raise DisconnectedSinksError(f"{term.name} 含未接通的端口区域")
        for label in np.unique(mesh.labels[nodes]):
            groups.setdefault(int(label), []).append(("port", term.name))
    for i, via in enumerate(mesh.via_meta):
        for seg in via.segments:
            for layer, cells in ((seg.l_a, seg.u_cells), (seg.l_b, seg.v_cells)):
                for label in np.unique(mesh.labels[cells]):
                    groups.setdefault(int(label), []).append(("via", i, layer))
    return tuple(sorted(tuple(sorted(g)) for g in groups.values()))


def _sample(board, net, src, loads, pitch, bounds, temp, budget):
    # Use the same model as solve_dc_ir_from_board; retain only scalar evidence.
    model = CachedDCIRModel.from_board(
        board,
        net,
        src,
        loads,
        dx_mm=pitch,
        dy_mm=pitch,
        bounds_mm=bounds,
        max_grid_cells=budget,
        auto_coarsen=False,
        ignore_disconnected_sinks=False,
    )
    groups = _partition(model, src + loads)
    dc = model.solve_with_temperature(temp_c=temp)
    metrics = dc_metrics(dc)
    polarity = -1 if dc.reference_voltage_v < 0 else 1
    for name, voltage in dc.sink_voltages_v.items():
        metrics["port/" + name] = (polarity * (dc.reference_voltage_v - voltage) * 1e3, "mV", 0.01)
    vias = []

    def physical(via):
        return (
            via.net,
            via.x_mm,
            via.y_mm,
            via.start_layer,
            via.end_layer,
            via.drill_mm,
            via.pad_mm,
        )

    # The mesher can add a plated through-hole barrel not present in board.vias;
    # it must not silently omit a via explicitly present on the selected net.
    if Counter(physical(v) for v in board.vias if v.net == net) - Counter(
        physical(v) for v in dc.via_currents
    ):
        raise DisconnectedSinksError("网格缺少原设计中的过孔，不能比较")
    if len(dc.via_currents) != len(model.mesh.via_meta):
        raise DisconnectedSinksError("求解器缺少建模过孔，不能比较")
    for i, via in enumerate(dc.via_currents):
        expected = model.mesh.via_meta[i].via
        identity = ("via_id", "net", "x_mm", "y_mm", "start_layer", "end_layer")
        if any(getattr(via, k) != getattr(expected, k) for k in identity):
            raise DisconnectedSinksError("过孔身份与建模位置或层对不符")
        segments = tuple(sorted(via.segment_currents_a))
        vias.append(
            (
                via.via_id,
                via.x_mm,
                via.y_mm,
                via.start_layer,
                via.end_layer,
                via.connected,
                segments,
            )
        )
        if via.connected:
            metrics[f"via/{i}"] = (via.current_a, "A", 1e-6)
            # A stable largest barrel-segment current can hide a moving layer tap.
            if len(segments) > 1:
                for j, pair in enumerate(segments):
                    metrics[f"via/{i}/segment/{j}"] = (via.segment_currents_a[pair], "A", 1e-6)
    domain = tuple(map(float, dc_bounds(dc)))
    signature = (
        dc.layer_names,
        dc.layer_thicknesses_m,
        dc.layer_z_mm,
        groups,
        dc.island_count,
        model.mesh.n_comp,
        tuple(vias),
    )
    values = {k: float(v) for k, (v, _, _) in metrics.items()}
    balance = asdict(dc.balance) if dc.balance else None
    evidence = [*values.values(), dc.residual_norm, dc.total_current_a, dc.reference_voltage_v]
    if balance:
        evidence.extend(balance.values())
    if not all(map(math.isfinite, evidence)):
        raise ArithmeticError("非有限数值")
    if (
        dc.skipped_sinks
        or set(dc.sink_voltages_v) != {s.name for s in loads}
        or not math.isclose(
            dc.total_current_a, math.fsum(s.current_a for s in loads), rel_tol=1e-9, abs_tol=1e-12
        )
        or dc.reference_voltage_v != src[0].voltage_v
        or not math.isclose(dc.dx_mm, pitch)
        or not math.isclose(dc.dy_mm, pitch)
        or (bounds and not np.allclose(domain, bounds, rtol=0, atol=1e-8))
    ):
        raise DisconnectedSinksError("实际端口、参考电压、负载或网格边界与请求不符")
    row = dict(
        dx_mm=dc.dx_mm,
        grid_cells=int(dc.copper_mask.size),
        active_cells=int(dc.active_cell_count),
        islands=int(dc.island_count),
        residual=float(dc.residual_norm),
        balance=balance,
        solver=dc.solver_used,
        values=values,
        differences={},
    )
    return row, metrics, domain, signature


def _collect_via_records(dc, net, board_vias, role):
    vias = []
    metrics = {}

    def physical(via):
        return (
            via.net,
            via.x_mm,
            via.y_mm,
            via.start_layer,
            via.end_layer,
            via.drill_mm,
            via.pad_mm,
        )

    if Counter(physical(v) for v in board_vias if v.net == net) - Counter(
        physical(v) for v in dc.via_currents
    ):
        raise DisconnectedSinksError(f"网格缺少 {net} 原设计中的过孔，不能比较")
    prefix = f"via/{role}" if role else "via"
    for i, via in enumerate(dc.via_currents):
        segments = tuple(sorted(via.segment_currents_a))
        vias.append(
            (
                via.via_id,
                via.x_mm,
                via.y_mm,
                via.start_layer,
                via.end_layer,
                via.connected,
                segments,
                role,
                via.net,
            )
        )
        if via.connected:
            metrics[f"{prefix}/{i}"] = (via.current_a, "A", 1e-6)
            if len(segments) > 1:
                for j, pair in enumerate(segments):
                    metrics[f"{prefix}/{i}/segment/{j}"] = (via.segment_currents_a[pair], "A", 1e-6)
    return vias, metrics


def _sample_loop_gnd(board, net, src, loads, pitch, bounds, temp, budget, gnd_net=None):
    loop = solve_loop_ir_from_board(
        board,
        net,
        gnd_net=gnd_net,
        sources=src,
        sinks=loads,
        dx_mm=pitch,
        dy_mm=pitch,
        bounds_mm=bounds,
        temp_c=temp,
        max_grid_cells=budget,
        auto_coarsen=False,
        ignore_disconnected_sinks=False,
    )
    bp = tuple(map(float, dc_bounds(loop.power_result)))
    bg = tuple(map(float, dc_bounds(loop.gnd_result)))
    if bounds is None and not np.allclose(bp, bg, rtol=0, atol=1e-8):
        xmin = min(bp[0], bg[0])
        ymin = min(bp[1], bg[1])
        xmax = max(bp[2], bg[2])
        ymax = max(bp[3], bg[3])
        nx = max(1, int(math.ceil((xmax - xmin) / pitch - 1e-9)))
        ny = max(1, int(math.ceil((ymax - ymin) / pitch - 1e-9)))
        common_bounds = (xmin, ymin, xmin + nx * pitch, ymin + ny * pitch)
        loop = solve_loop_ir_from_board(
            board,
            net,
            gnd_net=loop.gnd_net,
            sources=src,
            sinks=loads,
            dx_mm=pitch,
            dy_mm=pitch,
            bounds_mm=common_bounds,
            temp_c=temp,
            max_grid_cells=budget,
            auto_coarsen=False,
            ignore_disconnected_sinks=False,
        )
        bp = tuple(map(float, dc_bounds(loop.power_result)))
        bg = tuple(map(float, dc_bounds(loop.gnd_result)))

    pwr = loop.power_result
    gnd = loop.gnd_result
    if not np.allclose(bp, bg, rtol=0, atol=1e-8):
        raise DisconnectedSinksError("电源与地网格边界不一致，无法同域比较")
    domain = bp
    metrics = {
        "max_ir_drop_mv": (loop.power_drop_mv, "mV", 0.01),
        "gnd_bounce_mv": (loop.gnd_bounce_mv, "mV", 0.01),
        "loop_drop_mv": (loop.loop_drop_mv, "mV", 0.01),
        "sink_avg_ir_drop_mv": (pwr.sink_avg_ir_drop_v * 1e3, "mV", 0.01),
        "sink_avg_loop_drop_mv": (loop.sink_avg_loop_drop_mv, "mV", 0.01),
        "joule_power_w": (loop.total_loop_joule_power_w, "W", 1e-9),
        "power_joule_power_w": (pwr.joule_power_w, "W", 1e-9),
        "gnd_joule_power_w": (gnd.joule_power_w, "W", 1e-9),
        "peak_current_density_a_per_mm2": (
            max(pwr.peak_current_density_a_per_mm2, gnd.peak_current_density_a_per_mm2),
            "A/mm²",
            0.01,
        ),
    }
    polarity_pwr = -1 if pwr.reference_voltage_v < 0 else 1
    for name, voltage in sorted(pwr.sink_voltages_v.items()):
        drop_mv = polarity_pwr * (pwr.reference_voltage_v - voltage) * 1e3
        metrics["port/pwr/" + name] = (drop_mv, "mV", 0.01)
    for name, voltage in sorted(gnd.sink_voltages_v.items()):
        metrics["port/gnd/" + name] = ((gnd.reference_voltage_v - voltage) * 1e3, "mV", 0.01)

    vias_pwr, m_pwr = _collect_via_records(pwr, net, board.vias, "pwr")
    vias_gnd, m_gnd = _collect_via_records(gnd, loop.gnd_net, board.vias, "gnd")
    metrics.update(m_pwr)
    metrics.update(m_gnd)
    vias = vias_pwr + vias_gnd

    expected_total = math.fsum(s.current_a for s in loads)
    if (
        pwr.skipped_sinks
        or gnd.skipped_sinks
        or set(pwr.sink_voltages_v) != {s.name for s in loads}
        or not gnd.sink_voltages_v
        or not math.isclose(pwr.total_current_a, expected_total, rel_tol=1e-9, abs_tol=1e-12)
        or not math.isclose(gnd.total_current_a, expected_total, rel_tol=1e-9, abs_tol=1e-12)
        or pwr.reference_voltage_v != src[0].voltage_v
        or not math.isfinite(gnd.reference_voltage_v)
        or not math.isclose(pwr.dx_mm, pitch)
        or not math.isclose(gnd.dx_mm, pitch)
        or (bounds and not np.allclose(domain, bounds, rtol=0, atol=1e-8))
    ):
        raise DisconnectedSinksError("双网端口、参考电压、负载或网格边界与请求不符")

    values = {k: float(v) for k, (v, _, _) in metrics.items()}
    pb = asdict(pwr.balance) if pwr.balance else None
    gb = asdict(gnd.balance) if gnd.balance else None
    if pb and gb:
        balance = dict(
            max_node_imbalance_a=max(pb["max_node_imbalance_a"], gb["max_node_imbalance_a"]),
            port_imbalance_a=max(pb["port_imbalance_a"], gb["port_imbalance_a"]),
            work_error_w=pb["work_error_w"] + gb["work_error_w"],
            power_map_error_w=pb["power_map_error_w"] + gb["power_map_error_w"],
            passed=bool(pb["passed"] and gb["passed"]),
        )
    else:
        balance = None

    residual = max(float(pwr.residual_norm), float(gnd.residual_norm))
    evidence = [
        *values.values(),
        residual,
        pwr.total_current_a,
        gnd.total_current_a,
        pwr.reference_voltage_v,
        gnd.reference_voltage_v,
    ]
    if balance:
        evidence.extend(balance.values())
    if not all(map(math.isfinite, evidence)):
        raise ArithmeticError("非有限数值")

    signature = (
        pwr.layer_names,
        pwr.layer_thicknesses_m,
        pwr.layer_z_mm,
        loop.gnd_net,
        tuple(sorted(pwr.sink_voltages_v)),
        tuple(sorted(gnd.sink_voltages_v)),
        pwr.island_count,
        gnd.island_count,
        tuple(vias),
    )
    row = dict(
        dx_mm=pwr.dx_mm,
        grid_cells=int(pwr.copper_mask.size),
        active_cells=int(pwr.active_cell_count),
        gnd_active_cells=int(gnd.active_cell_count),
        islands=int(pwr.island_count),
        gnd_islands=int(gnd.island_count),
        residual=residual,
        balance=balance,
        power_balance=pb,
        gnd_balance=gb,
        solver=pwr.solver_used,
        values=values,
        differences={},
        gnd_net=loop.gnd_net,
        reference_voltages_v={
            "power": float(pwr.reference_voltage_v),
            "gnd": float(gnd.reference_voltage_v),
        },
    )
    return row, metrics, domain, signature


def _attach_convergence(rows, criteria):
    if len(rows) < 3:
        return
    spacings = [r["dx_mm"] for r in rows]
    for key, rule in criteria.items():
        values = [r["values"][key] for r in rows]
        floor = max(float(rule["absolute_tolerance"]), 1e-12)
        ztol = min(1e-12, 1e-3 * float(rule["absolute_tolerance"]))
        conv = evaluate_refinement_series(
            spacings,
            values,
            expected_order=1.0,
            abs_floor=floor,
            zero_tol=ztol,
        )
        rule["convergence"] = {
            "observed_order": conv.observed_order,
            "richardson_extrapolated": conv.extrapolated_value,
            "gci_rel": conv.gci_rel,
            "gci_abs": conv.gci_abs,
            "status": conv.status,
            "converged": conv.converged,
            "safety_factor": conv.safety_factor,
            "notes": list(conv.notes),
        }


def _build_dc_provenance(rows, total_current_a, status, *, include_loop_gnd):
    if rows and all(r.get("balance") for r in rows):
        i_ref = max(float(total_current_a), 1e-12)
        kcl_err = max(
            max(r["balance"]["port_imbalance_a"], r["balance"]["max_node_imbalance_a"]) / i_ref
            for r in rows
        )
        p_ref = max(max(abs(r["values"].get("joule_power_w", 0.0)) for r in rows), 1e-12)
        e_err = max(
            max(r["balance"]["work_error_w"], r["balance"]["power_map_error_w"]) / p_ref
            for r in rows
        )
        max_res = max(float(r["residual"]) for r in rows)
        passed = all(r["balance"]["passed"] and r["residual"] <= RESIDUAL_LIMIT for r in rows)
        audit = ConservationAudit(
            checked=True,
            passed=passed,
            kcl_rel_error=float(kcl_err),
            energy_rel_error=float(e_err),
            max_interior_residual=float(max_res),
            tolerance=1e-6,
            notes=(
                "Discrete GCI uncertainty band measures mesh sensitivity, not physical accuracy.",
            ),
        )
    else:
        passed = False
        audit = ConservationAudit(
            checked=bool(rows),
            passed=False,
            tolerance=1e-6,
            notes=("Incomplete or missing conservation records across refinement levels.",),
        )

    confidence = (
        "verified"
        if status == "stable" and audit.passed
        else ("screen_only" if rows and audit.passed else "unverified")
    )
    return PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "2.5D_FVM_Electrostatic_Power_GND_Loop_IR"
            if include_loop_gnd
            else "2.5D_FVM_Electrostatic_DC_IR"
        ),
        material_basis="nominal_assumed",
        validity_bounds=(
            "isothermal_copper_tcr_linearized",
            "fixed_pad_dirichlet_neumann_ports",
            "discrete_gci_is_mesh_band_not_measured_accuracy",
        ),
        failure_conditions=(
            "non_asymptotic_or_oscillating_mesh_series",
            "disconnected_ports_or_unconnected_vias",
            "residual_or_conservation_failure",
        ),
        confidence_level=confidence,
        conservation=audit,
    ).to_dict()


def review_dc_grid(
    board,
    net,
    sources=None,
    sinks=None,
    *,
    dx_mm=0.5,
    temp_c=25.0,
    levels=3,
    max_grid_cells=500_000,
    relative_tolerance=0.05,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    **ports,
):
    """Resolve once, remesh h/2 at each step. Never mix studies or extrapolate accuracy."""
    if type(include_loop_gnd) is not bool:
        raise ValueError("include_loop_gnd 必须是布尔值")
    if type(levels) is not int or not 3 <= levels <= 6:
        raise ValueError("网格级数应为 3–6 的整数")
    if type(max_grid_cells) is not int or not 1 <= max_grid_cells <= 500_000:
        raise ValueError("单档网格预算应为 1–500000 的整数")
    for value, low, high, name in (
        (relative_tolerance, 0, 0.2, "相对容差"),
        (dx_mm, 0.05, 5, "起始步长 mm"),
        (temp_c, -100, 300, "铜温 °C"),
    ):
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"{name} 应在 {low}–{high} 之间")
    src, loads, _ = resolve_board_terminals(board, net, sources=sources, sinks=sinks, **ports)
    # The general solver may use the remaining valid pads of an incomplete
    # request. A convergence review must never certify that substituted load.
    source_components = {t.name.rsplit(".", 1)[0] for t in src}
    load_components = {t.name.rsplit(".", 1)[0] for t in loads}
    load_keys = load_components | {t.name for t in loads}
    if (
        set(ports.get("source_refs") or ()) - source_components
        or set(ports.get("sink_refs") or ()) - load_components
        or any(set(ports.get(k) or {}) - load_keys for k in ("sink_currents", "sink_weights"))
    ):
        raise ValueError("指定的电源、负载或引脚未在该网络上完整解析")
    if len(src) + len(loads) > 4096 or sum(v.net == net for v in board.vias) > 4096:
        raise ValueError("单网复核最多支持 4096 个端口和 4096 个过孔，请缩小分析范围")
    if not src or not loads or len({p.name for p in src + loads}) != len(src + loads):
        raise ValueError("需要非空、互异的供电和负载焊盘")
    if any(
        p.voltage_v is None or not math.isfinite(p.voltage_v) or p.voltage_v != src[0].voltage_v
        for p in src
    ):
        raise ValueError("仅支持同一参考电压")
    if any(p.current_a is None or p.current_a < 0 for p in loads):
        raise ValueError("负载电流必须为非负数")
    total = math.fsum(p.current_a for p in loads)
    if (
        not total > 0
        or not math.isfinite(total)
        or (
            ports.get("total_current_a") is not None
            and not math.isclose(total, ports["total_current_a"], rel_tol=1e-9)
        )
    ):
        raise ValueError("各负载电流之和必须等于正的铜路试算电流")
    rows, criteria = [], {}
    report = dict(
        status="unknown",
        reason="",
        requested_levels=levels,
        max_grid_cells=max_grid_cells,
        relative_tolerance=relative_tolerance,
        residual_limit=RESIDUAL_LIMIT,
        net=net,
        reference_voltage_v=src[0].voltage_v,
        temp_c=temp_c,
        total_current_a=total,
        include_loop_gnd=include_loop_gnd,
        source_pins=[p.name for p in src],
        load_pins_a={p.name: p.current_a for p in loads},
        levels=rows,
        metrics=criteria,
    )
    bounds = signature = None
    started = time.perf_counter()
    for i in range(levels):
        check_solver_cancelled()
        pitch = dx_mm / 2**i
        t0 = time.perf_counter()
        try:
            if include_loop_gnd:
                row, metrics, domain, topology = _sample_loop_gnd(
                    board, net, src, loads, pitch, bounds, temp_c, max_grid_cells, gnd_net=gnd_net
                )
            else:
                row, metrics, domain, topology = _sample(
                    board, net, src, loads, pitch, bounds, temp_c, max_grid_cells
                )
        except GridLimitError as exc:
            report.update(
                reason=f"需要 {exc.required_grid_cells} 个单元，超出预算", stop_dx_mm=pitch
            )
            if len(rows) >= 3:
                _attach_convergence(rows, criteria)
            break
        except (DisconnectedSinksError, GroundReturnDisconnectedError) as exc:
            report.update(status="incomparable", reason=str(exc), stop_dx_mm=pitch)
            break
        except SolverWorkerError:
            raise
        except RuntimeError:
            report.update(
                status="failed", reason="线性求解失败，请核对端口与网格", stop_dx_mm=pitch
            )
            break
        except (ValueError, ArithmeticError, np.linalg.LinAlgError, MemoryError) as exc:
            report.update(status="failed", reason=str(exc) or "内存不足", stop_dx_mm=pitch)
            break
        row["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        rows.append(row)
        if not i:
            bounds, signature = domain, topology
            report["bounds_mm"] = list(bounds)
            if include_loop_gnd:
                report["gnd_net"] = row["gnd_net"]
                report["reference_voltages_v"] = dict(row["reference_voltages_v"])
            report["vias"] = [
                {
                    "id": v[0],
                    "x_mm": v[1],
                    "y_mm": v[2],
                    "start_layer": v[3],
                    "end_layer": v[4],
                    "connected": v[5],
                    "segments": [list(pair) for pair in v[6]],
                    **({"role": v[7], "net": v[8]} if len(v) > 7 else {}),
                }
                for v in topology[-1]
            ]
            for name, (_, unit, floor) in metrics.items():
                criteria[name] = dict(unit=unit, absolute_tolerance=floor, status="unknown")
        elif signature != topology or metrics.keys() != criteria.keys():
            report.update(status="incomparable", reason="铜岛、端口连通分组、过孔或叠层发生变化")
            break
        if i and row["grid_cells"] != 4 * rows[-2]["grid_cells"]:
            report.update(status="incomparable", reason="实际网格单元数与同域两轴各细分两倍不符")
            break
        if any(not v[5] for v in topology[-1]):
            report.update(
                status="incomparable", reason="存在不可观测的未连通过孔，不能判定所有量稳定"
            )
            break
        if not row["balance"]:
            report.update(reason="缺少守恒记录")
            break
        if not row["balance"]["passed"] or row["residual"] > RESIDUAL_LIMIT:
            report.update(status="failed", reason="线性残差或守恒检查未通过")
            break
        if i:
            for key, b in row["values"].items():
                a = rows[-2]["values"][key]
                row["differences"][key] = _difference(
                    a, b, criteria[key]["absolute_tolerance"], relative_tolerance
                )
    else:
        for key, rule in criteria.items():
            values = [r["values"][key] for r in rows]
            lo, hi = min(values), max(values)
            rule["span"] = dict(
                minimum=lo,
                maximum=hi,
                **_difference(lo, hi, rule["absolute_tolerance"], relative_tolerance),
            )
            rule["status"] = _trend(
                [r["differences"][key] for r in rows[1:]], rule["absolute_tolerance"], rule["span"]
            )
        _attach_convergence(rows, criteria)
        stable = all(m["status"] == "stable" for m in criteria.values())
        report.update(
            status="stable" if stable else "unstable",
            reason="全部观测量通过空间复核" if stable else "部分观测量未收敛，见分项判定",
        )
    report["provenance"] = _build_dc_provenance(
        rows, total, report["status"], include_loop_gnd=include_loop_gnd
    )
    report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return report

"""Compose DC bias, reduced AC sweeps, coupled noise and tolerance budgets."""

import math
from copy import deepcopy

import numpy as np

from eprjphys.core.intent import (
    _ACTIVE_DEVICE_REF_RE,
    UNIT_CURRENT_A,
    LoadGroupIntent,
    LoadStep,
    PowerIntent,
    RegulatorIntent,
    draft_power_intent_from_board,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import get_telemetry_tracker

from .mesh_25d import BoardDiscretization
from .pdn_ac import mask_verdict, smith_target, sweep
from .pdn_transient import scope_filter
from .power_tree import apply_materials, solve_power_tree, tree_entries
from .switcher_noise import solve_crosstalk
from .tolerance_stack import limits, stack


def _track(stage):
    get_telemetry_tracker().track("solver." + stage, surface="solver")


def _draft(board, config):
    draft = draft_power_intent_from_board(board)
    net_refs = board.net_to_refs()
    candidates = [r for r in draft.rails if len(net_refs.get(r.net, [])) > 1]
    if not candidates and not config.get("net"):
        raise ValueError("Specify supply net, source and load refs")
    default_g = config.get("ground_net") or draft.primary_ground_net() or "GND"
    if config.get("load_ref"):
        net = config.get("net") or candidates[0].net
        refs = net_refs[net]
        rail = draft.get_rail(net)
        ref = config.get("source_ref") or (
            rail.source_refs[0] if rail and rail.source_refs else refs[0]
        )
        load = config["load_ref"]
        g = config.get("ground_net") or (rail.return_gnd_net if rail else None) or default_g
    else:
        nets = [config["net"]] if config.get("net") else [r.net for r in candidates]
        choices = []
        for net_idx, cand_net in enumerate(nets):
            refs = net_refs[cand_net]
            rail = draft.get_rail(cand_net)
            cand_g = (
                config.get("ground_net") or (rail.return_gnd_net if rail else None) or default_g
            )
            gnd_refs = set(net_refs.get(cand_g, ()))
            if config.get("source_ref"):
                srcs = [config["source_ref"]]
            elif rail and rail.source_refs:
                srcs = [s for s in rail.source_refs if s in refs] or [refs[0]]
            else:
                srcs = list(refs)
            for src_idx, cand_src in enumerate(srcs):
                load_pool = [p for p in refs if p != cand_src and not p.startswith("C")]
                for load_idx, cand_load in enumerate(load_pool):
                    both_gnd = int(cand_src in gnd_refs and cand_load in gnd_refs)
                    load_gnd = int(cand_load in gnd_refs)
                    src_gnd = int(cand_src in gnd_refs)
                    active_gnd = int(
                        both_gnd and _ACTIVE_DEVICE_REF_RE.match(cand_load) is not None
                    )
                    choices.append(
                        (
                            (
                                -both_gnd,
                                -load_gnd,
                                -src_gnd,
                                -active_gnd,
                                net_idx,
                                src_idx,
                                load_idx,
                            ),
                            cand_net,
                            cand_src,
                            cand_load,
                            rail,
                            cand_g,
                        )
                    )
        if not choices:
            raise ValueError("Select a load reference")
        _, net, ref, load, rail, g = min(choices, key=lambda item: item[0])
    if not load:
        raise ValueError("Select a load reference")
    nominal = config.get("voltage_v") or (rail.nominal_voltage_v if rail else None) or 3.3
    return PowerIntent(
        regulators=[RegulatorIntent(ref, net, nominal, output_ground_net=g)],
        loads=[
            LoadGroupIntent(
                load, net, config.get("current_a", 1.0), ground_net=g, load_step=LoadStep(0.5, 5)
            )
        ],
    )


def _path(intent, regs, net):
    links = []
    while incoming := [s for s in intent.series_links if s.output_net == net]:
        if len(incoming) > 1 or incoming[0] in links:
            raise ValueError("AC probe needs an unambiguous upstream series path")
        links.append(incoming[0])
        net = incoming[0].input_net
    reg = next((r for r in regs if r.output_net == net), None)
    if not reg:
        raise ValueError(f"DISCONNECTED no source for {net}")
    # Keep decoupling and series elements on sister branches in the same AC group.
    group = {reg.output_net}
    for _ in intent.series_links:
        for link in intent.series_links:
            if link.input_net in group:
                group.add(link.output_net)
    return reg, [link for link in intent.series_links if link.input_net in group]


def _ripple(noise, profile, config, load):
    data = config.get("ripple_mv")
    if isinstance(data, dict):
        data = data.get(load.refdes + "." + load.net)
    values = (
        None
        if data is None
        else {k: list(data[k] if isinstance(data, dict) else data) for k in ("full", "scope")}
    )
    for source in noise.get("sources", []):
        if source["ripple_net"] != load.net or source["ripple_ref"] != load.refdes:
            continue
        f = np.array(source["frequency_hz"])
        z = np.interp(
            f,
            profile["frequency_hz"],
            np.array(profile["resistance_ohm"]) + 1j * np.array(profile["reactance_ohm"]),
        )
        v = z * (np.array(source["coil_real_a"]) + 1j * np.array(source["coil_imag_a"]))
        if values is None:
            values = {"full": [], "scope": []}
        for key, wave in (("full", v), ("scope", v * scope_filter(f))):
            n = 8 * len(wave)
            values[key].append(np.max(abs(np.fft.irfft(np.r_[0, wave], n=n))) * n * 500)
    return values


def _input_probe(intent, cfg, inference, warnings):
    """Expose e.g. the LDO input as a preview load without also solving its children."""
    if any(x.confirmed for x in (*intent.regulators, *intent.loads, *intent.series_links)):
        return
    net, ref = cfg.get("net"), cfg.get("load_ref")
    flows = inference.get("load_flow_a") or {}
    if ref and not net:
        matches = [n for n, row in flows.items() if ref in row]
        if len(matches) == 1:
            net = cfg["net"] = matches[0]
    if not net or any(x.net == net and (not ref or x.refdes == ref) for x in intent.loads):
        return
    stages = [*intent.regulators, *intent.series_links]
    boundary = {x.refdes for x in stages if x.input_net == net}
    projected = {k: v for k, v in flows.get(net, {}).items() if k in boundary and v > 0}
    rail = intent.get_rail(net)
    if not projected or not rail or (ref and ref not in projected):
        return
    # Preserve the rest of the tree, including sister loads on the same rail.
    downstream = {x.output_net for x in stages if x.input_net == net}
    for _ in stages:
        downstream.update(x.output_net for x in stages if x.input_net in downstream)
    intent.regulators = [x for x in intent.regulators if x.output_net not in downstream]
    intent.series_links = [x for x in intent.series_links if x.output_net not in downstream]
    intent.loads = [x for x in intent.loads if x.net not in downstream]
    intent.rails = [x for x in intent.rails if x.net not in downstream]
    for item, amps in projected.items():
        intent.loads.append(
            LoadGroupIntent(
                item,
                net,
                amps,
                ground_net=rail.return_gnd_net or "GND",
                load_step=LoadStep(0.5 * amps, 5 * amps),
            )
        )
    warnings.append("输入探针使用草稿折算的下游电流及 50% 阶跃，未重复加载后级。")


def analyze(board, action, intent=None, config=None):
    if intent is None:
        auto = draft_power_intent_from_board(board)
        # Preserve explicit one-rail preview overrides and the legacy no-pin fallback.
        if (
            auto.regulators
            and (auto.loads or action == "crosstalk")
            and not (config or {}).get("source_ref")
        ):
            intent = auto
        else:
            intent = PowerIntent(models=auto.models)
    intent = deepcopy(intent)
    cfg = {**intent.analysis, **(config or {})}
    inferred = intent.auto_inferred and bool(
        intent.regulators and (intent.loads or action == "crosstalk")
    )
    inference = cfg.pop("inference", {}) if inferred else {}
    explicit_switch = bool((config or {}).get("switchers") or cfg.get("switch_net"))
    if cfg.get("switch_net") and not (config or {}).get("switchers"):
        cfg.pop("switchers", None)
    cfg.pop("intent", None)
    board = apply_materials(board, cfg)
    metrics = {}
    warnings = []
    result = dict(action=action, metrics=metrics, warnings=warnings, profiles=[], budgets=[])
    mode = "scope" if cfg.get("scope_20mhz") else "full"
    result["bandwidth"] = mode
    noise = {}
    if inferred:
        result["inference"] = inference
        cfg.setdefault("infer_supply_pins", True)
        warnings.append("自动推断的电源拓扑、负载与器件参数仅供初筛，请逐项核对。")
        if action == "crosstalk" and not cfg.get("switchers") and not explicit_switch:
            warnings.append("未识别到可追踪的开关节点，未以普通直流轨冒充开关源。")
            result.update(status="INCOMPLETE", noise=dict(preview=True, sources=[]))
            return result
        # A user-provided net or probe always outranks the suggested operating point.
        if not explicit_switch:
            cfg.setdefault("supply_nets", [rail.net for rail in intent.rails])
        if action != "crosstalk":
            if not cfg.get("net") and not cfg.get("load_ref"):
                probe = inference.get("primary_probe")
                if probe in ([load.net, load.refdes] for load in intent.loads):
                    cfg["net"], cfg["load_ref"] = probe
            else:
                _input_probe(intent, cfg, inference, warnings)
        for entry in intent.loads:
            if (
                cfg.get("net", entry.net) == entry.net
                and cfg.get("load_ref", entry.refdes) == entry.refdes
                and cfg.get("current_a") is not None
                and not entry.confirmed
            ):
                entry.current_a = float(cfg["current_a"])
        for reg in intent.regulators:
            if cfg.get("net") == reg.output_net and cfg.get("voltage_v") and not reg.confirmed:
                reg.voltage_v = float(cfg["voltage_v"])
    if action == "crosstalk" or (action == "margins" and cfg.get("switchers")):
        _track("switcher_noise")
        noise = result["noise"] = solve_crosstalk(board, cfg)
        if inferred and not explicit_switch:
            noise["preview"] = True
            if any(not source.get("hot_loops") for source in noise["sources"]):
                warnings.append("部分开关源未形成闭合铜路径，仅采用默认回路寄生参数预览。")
            if any(
                source.get("hot_loops") and not source.get("shared_return_resolved")
                for source in noise["sources"]
            ):
                warnings.append("部分回流铜路径未能在直流网格上解析，未计入其共地耦合。")
        margins = [
            v[state][mode]["margin_pct"]
            for item in noise["sources"]
            for v in item["victims"]
            for state in ("high", "low")
        ]
        if noise["preview"]:
            warnings.append(
                "开关源由电源树推断，请核对回路、频率及边沿参数。"
                if inferred and not explicit_switch
                else "采用示例开关参数，仅供预览。"
            )
        elif any(
            not item["victims"] or any(not v["connected"] for v in item["victims"])
            for item in noise["sources"]
        ):
            warnings.append("接收网络缺失或收发端没有连续的走线及过孔路径。")
        elif margins:
            metrics["switcher_victim_margin_pct"] = min(margins)
        if action == "crosstalk":
            result["status"] = (
                "INCOMPLETE" if not metrics else ("PASS" if min(margins) >= 0 else "FAIL")
            )
            return result
    if cfg.get("net"):
        # An unrelated draft rail must not poison an explicitly selected study.
        required = {cfg["net"]}
        for _ in range(len(intent.regulators) + len(intent.series_links)):
            required.update(
                r.input_net
                for r in [*intent.regulators, *intent.series_links]
                if r.output_net in required and r.input_net
            )
        # Include siblings powered by this tree. They change the upstream DC bias.
        for _ in range(len(intent.regulators) + len(intent.series_links)):
            required.update(
                r.output_net
                for r in [*intent.regulators, *intent.series_links]
                if r.input_net in required
            )
        intent.rails = [r for r in intent.rails if r.net in required]
        intent.loads = [r for r in intent.loads if r.net in required]
        intent.regulators = [r for r in intent.regulators if r.output_net in required]
        intent.series_links = [r for r in intent.series_links if r.output_net in required]
    legacy_preview = (
        not intent.regulators
        and not intent.loads
        and not intent.series_links
        and not any(r.confirmed for r in intent.rails)
    )
    refs = board.net_to_refs()
    if legacy_preview and intent.rails:
        if not cfg.get("net"):
            selected = []
            for rail in intent.rails:
                missing = set(rail.source_refs + rail.load_refs) - set(refs.get(rail.net, ()))
                if missing:
                    warnings.append(
                        f"草稿网络 {rail.net} 缺少焊盘 {', '.join(sorted(missing))}，已跳过。"
                    )
                elif (
                    not rail.source_refs
                    and not cfg.get("source_ref")
                    and (rail.load_refs or rail.sink_currents)
                ):
                    warnings.append(f"草稿网络 {rail.net} 未识别到供电端，已跳过。")
                else:
                    selected.append(rail)
            intent.rails = selected
        else:
            target_net = cfg.get("net")
            for rail in intent.rails:
                if target_net and rail.net != target_net:
                    continue
                if cfg.get("source_ref") and not rail.confirmed:
                    rail.source_refs = [cfg["source_ref"]]
                    if cfg["source_ref"] in rail.load_refs:
                        rail.load_refs = [r for r in rail.load_refs if r != cfg["source_ref"]]
                elif not rail.source_refs and cfg.get("source_ref"):
                    rail.source_refs = [cfg["source_ref"]]
                if cfg.get("load_ref") and not rail.confirmed:
                    req_load = cfg["load_ref"]
                    if req_load in refs.get(rail.net, ()):
                        rail.load_refs = [req_load]
                        if rail.sink_weights:
                            rail.sink_weights = {
                                k: v
                                for k, v in rail.sink_weights.items()
                                if k.split(".", 1)[0] == req_load
                            }
            if not cfg.get("source_ref"):
                intent.rails = [r for r in intent.rails if r.source_refs]
        for rail in intent.rails:
            g = cfg.get("ground_net") or rail.return_gnd_net or intent.primary_ground_net() or "GND"
            gnd_refs = set(refs.get(g, ()))
            if (
                not cfg.get("source_ref")
                and rail.role_source == "heuristic"
                and len(rail.source_refs) > 1
            ):
                grounded_srcs = [s for s in rail.source_refs if s in gnd_refs]
                rail.source_refs = [grounded_srcs[0] if grounded_srcs else rail.source_refs[0]]
            if not cfg.get("load_ref") and rail.load_refs:
                grounded_loads = [r for r in rail.load_refs if r in gnd_refs]
                if grounded_loads:
                    rail.load_refs = grounded_loads
                    if rail.sink_weights:
                        kept = set(grounded_loads)
                        rail.sink_weights = {
                            k: v for k, v in rail.sink_weights.items() if k.split(".", 1)[0] in kept
                        }
        if (
            not cfg.get("net")
            and not cfg.get("load_ref")
            and len(intent.rails) > 1
            and all(
                r.max_current_a is None and not r.sink_currents and not r.sink_weights
                for r in intent.rails
            )
        ):
            copper_nets = {p.net for p in board.polygons if p.net} | {
                t.net for t in board.traces if t.net
            }
            ranked_rails = []
            for rail_idx, rail in enumerate(intent.rails):
                if not rail.source_refs or not rail.load_refs:
                    continue
                g = (
                    cfg.get("ground_net")
                    or rail.return_gnd_net
                    or intent.primary_ground_net()
                    or "GND"
                )
                gnd_refs = set(refs.get(g, ()))
                src_gnd = int(any(s in gnd_refs for s in rail.source_refs))
                has_cu = int(rail.net in copper_nets and g in copper_nets)
                has_v = int(bool(rail.nominal_voltage_v))
                for load_idx, cand_load in enumerate(rail.load_refs):
                    load_gnd = int(cand_load in gnd_refs)
                    both_gnd = int(bool(src_gnd and load_gnd))
                    active = int(_ACTIVE_DEVICE_REF_RE.match(cand_load) is not None)
                    ranked_rails.append(
                        (
                            (
                                -has_cu,
                                -both_gnd,
                                -load_gnd,
                                -src_gnd,
                                -active,
                                -has_v,
                                rail_idx,
                                load_idx,
                            ),
                            rail,
                            cand_load,
                        )
                    )
            if ranked_rails:
                total_draft_rails = len(intent.rails)
                _, best_rail, best_load = min(ranked_rails, key=lambda item: item[0])
                best_rail.load_refs = [best_load]
                intent.rails = [best_rail]
                warnings.append(
                    f"未指定目标电源轨，从 {total_draft_rails} 条草稿电源轨中"
                    f"优选 {best_rail.net} ({best_load}) 预览；可通过 --net 指定。"
                )
    draft = not (intent.loads or any(r.load_refs or r.sink_currents for r in intent.rails))
    if draft:
        auto = _draft(board, cfg)
        auto.models = intent.models
        auto.c_at_bias = intent.c_at_bias
        intent = auto
        warnings.append("自动选择供电与负载，默认阶跃 0.5 A、斜率 5 A/µs。请核对后签核。")
    fallback_i = float(cfg.get("current_a") or UNIT_CURRENT_A)
    fallback_v = float(cfg.get("voltage_v") or 3.3)
    driven_nets = {r.output_net for r in [*intent.regulators, *intent.series_links]}
    loaded_nets = {x.net for x in intent.loads}
    for rail in intent.rails:
        if rail.confirmed or (inferred and rail.net in driven_nets):
            continue
        has_rail_loads = bool(rail.load_refs or rail.sink_currents) and rail.net not in loaded_nets
        if (
            rail.net not in driven_nets
            and rail.source_refs
            and has_rail_loads
            and not rail.nominal_voltage_v
        ):
            rail.nominal_voltage_v = fallback_v
            warnings.append(
                f"草稿电源轨 {rail.net} 未指定标称电压，"
                f"按预览电压 {fallback_v:g} V 试算；请核对后签核。"
            )
        if has_rail_loads and rail.max_current_a is None and not rail.sink_currents:
            warnings.append(
                f"草稿电源轨 {rail.net} 未指定负载电流，"
                f"按预览电流 {fallback_i:g} A 试算；请核对后签核。"
            )
    regs, loads = tree_entries(board, intent, unconfirmed_current_a=fallback_i)
    default_step_warned = False
    for load in loads:
        if cfg.get("step_a") is not None:
            load.load_step = LoadStep(cfg["step_a"], cfg.get("slew_a_per_us", 5))
        elif legacy_preview and load.load_step is None:
            load.load_step = LoadStep(0.5, 5)
            if not draft and not default_step_warned:
                warnings.append("未配置阶跃，使用 0.5 A、5 A/µs 预览。")
                default_step_warned = True
        for key in ("total_tolerance", "ac_tolerance", "dc_tolerance"):
            if key in cfg:
                setattr(load, key, cfg[key])
    for reg in regs:
        for key in ("loop_bandwidth_hz", "load_line_ohm", "dc_accuracy_pct_or_v"):
            if key in cfg:
                setattr(reg, key, cfg[key])
    intent.regulators = regs
    intent.loads = loads
    intent.rails = [r for r in intent.rails if r.net in {item.net for item in loads}]
    dx = float(cfg.get("dx_mm", 0.5))
    draft_preview = inferred and not any(
        obj.confirmed for obj in (*intent.regulators, *intent.loads, *intent.series_links)
    )
    if "dx_mm" not in cfg and (draft or legacy_preview or draft_preview):
        bbox = board.bounding_box_mm()
        if bbox is not None:
            area_mm2 = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
            n_cu = max(1, len(board.copper_layers()))
            if draft_preview:
                # A coarse 0.5 mm grid disconnects common MCU neck-downs. Respect the
                # explicit setting, and bound the automatic refinement on large boards.
                dx = max(0.2, round(math.sqrt(area_mm2 * n_cu / 100_000.0), 3))
            elif (area_mm2 / (dx * dx)) * n_cu > 10_000.0:
                dx = max(dx, round(math.sqrt(area_mm2 * n_cu / 10_000.0), 3))
    budget = current_performance_budget()
    grid_limit = budget.max_grid_cells if budget else 500_000
    while True:
        try:
            grid = BoardDiscretization(board, dx, grid_limit)
            break
        except ValueError:
            if "dx_mm" in cfg or dx > 10.0:
                raise
            dx = round(dx * 1.25, 4)
    solve_cfg = cfg if "dx_mm" in cfg else {**cfg, "dx_mm": dx}
    if inferred:
        result["inference"] = {**inference, "dx_mm": dx}
    _track("power_tree")
    try:
        dc, fields, temp = solve_power_tree(board, intent, grid=grid, **solve_cfg)
    except ValueError as exc:
        if (
            "spans disconnected copper" in str(exc).lower()
            and "dx_mm" not in cfg
            and dx > 0.25
        ):
            fine_dx = min(0.25, max(0.2, round(dx * 0.5, 4)))
            try:
                fine_grid = BoardDiscretization(board, fine_dx, grid_limit)
                fine_cfg = {**cfg, "dx_mm": fine_dx}
                dc, fields, temp = solve_power_tree(board, intent, grid=fine_grid, **fine_cfg)
                dx, grid, solve_cfg = fine_dx, fine_grid, fine_cfg
                if inferred:
                    result["inference"] = {**inference, "dx_mm": dx}
                exc = None
            except ValueError as fine_exc:
                exc = fine_exc
        if exc is not None:
            if not (
                draft or legacy_preview or (draft_preview and "ideal_return" not in cfg)
            ) or not ("disconnect" in str(exc).lower() or "return" in str(exc)):
                if "disconnect" in str(exc).lower() or "VRM_OUT_OF_REGULATION" in str(exc):
                    status = (
                        "VRM_OUT_OF_REGULATION"
                        if "VRM_OUT_OF_REGULATION" in str(exc)
                        else "DISCONNECTED"
                    )
                    warnings.append(str(exc))
                    result.update(
                        status=status,
                        dc=dict(
                            loads=[
                                dict(refdes=entry.refdes, net=entry.net, status=status)
                                for entry in loads
                            ],
                            regulators=[],
                        ),
                    )
                    return result
                raise
            try:
                dc, fields, temp = solve_power_tree(
                    board, intent, grid=grid, **{**solve_cfg, "ideal_return": True}
                )
                warnings.append("地回路断连，仅预览理想回流下的供电侧响应。")
                if inferred:
                    result["inference"]["return_diagnostic"] = str(exc)
            except ValueError as retry_exc:
                if (
                    "disconnect" in str(retry_exc).lower()
                    or "VRM_OUT_OF_REGULATION" in str(retry_exc)
                ):
                    status = (
                        "VRM_OUT_OF_REGULATION"
                        if "VRM_OUT_OF_REGULATION" in str(retry_exc)
                        else "DISCONNECTED"
                    )
                    warnings.append(str(retry_exc))
                    result.update(
                        status=status,
                        dc=dict(
                            loads=[
                                dict(refdes=entry.refdes, net=entry.net, status=status)
                                for entry in loads
                            ],
                            regulators=[],
                        ),
                    )
                    return result
                raise
    result["dc"] = dc
    confirmed = (
        all(x.confirmed for x in [*regs, *loads, *intent.series_links]) and not dc["ideal_return"]
    )
    if not confirmed:
        warnings.append("存在未确认输入或理想回流假设，禁止用于签核。")
    verdicts = []
    ac_disconnected = False
    for load in loads:
        if (cfg.get("load_ref") and cfg["load_ref"] != load.refdes) or (
            cfg.get("net") and cfg["net"] != load.net
        ):
            continue
        reg, links = _path(intent, regs, load.net)
        pins = [
            row for row in dc["loads"] if row["net"] == load.net and row["refdes"] == load.refdes
        ]
        delta = min(row["delta_mv"] for row in pins)
        upper = max(row["delta_mv"] for row in pins)
        valid = confirmed and all(row["status"] != "VRM_OUT_OF_REGULATION" for row in pins)
        _track("pdn_ac")
        try:
            profile = sweep(
                board,
                grid,
                load,
                reg,
                links,
                intent.models,
                dc,
                fields,
                temp,
                cfg,
                c_at_bias=intent.c_at_bias,
            )
        except ValueError as exc:
            if "disconnect" in str(exc).lower():
                warnings.append(str(exc))
                ac_disconnected = True
                if len(loads) == 1 or cfg.get("load_ref"):
                    result.update(status="DISCONNECTED")
                    return result
                continue
            raise
        profile.update(net=load.net, refdes=load.refdes, status="INCOMPLETE")
        result["profiles"].append(profile)
        mask = cfg.get("mask")
        accuracy = reg.accuracy_mv()
        total = limits(load.total_tolerance, reg.voltage_v)
        if load.load_step:
            _track("pdn_transient")
            if accuracy is not None and total:
                target, upper_f = smith_target(
                    [total[0], total[1] - (upper - delta)],
                    delta,
                    accuracy,
                    load.load_step.step_a,
                    load.load_step.slew_a_per_us,
                )
                if load.ac_tolerance is not None:
                    target = min(
                        target,
                        min(limits(load.ac_tolerance, reg.voltage_v))
                        * 0.001
                        / abs(load.load_step.step_a),
                    )
                profile.update(target_ohm=target, target_hz=upper_f)
                if not mask and target > 0:
                    mask = [[profile["frequency_hz"][0], target]]
                elif not mask:
                    profile["status"] = "FAIL"
            if profile["transient"]["samples_per_rise"] < 2:
                warnings.append("阶跃上升时间采样不足，请调整环路带宽或斜率。")
                valid = False
        if mask:
            profile.update(
                mask_verdict(
                    np.array(profile["frequency_hz"]),
                    np.array(profile["z_ohm"]),
                    mask,
                    reg.loop_bandwidth_hz,
                    cfg.get("mask_upper_hz"),
                )
            )
        if not valid:
            profile["invalid_input"] = True
            profile["status"] = "INCOMPLETE"
        if valid and profile.get("margin_db") is not None:
            metrics["pdn_worst_z_margin_db"] = min(
                metrics.get("pdn_worst_z_margin_db", np.inf), profile["margin_db"]
            )
        if valid and "transient" in profile:
            key = "pdn_transient_undershoot_mv"
            metrics[key] = max(metrics.get(key, 0), profile["transient"][mode]["undershoot_mv"])
        if action == "margins":
            _track("tolerance_stack")
            ripple = _ripple(noise, profile, cfg, load)
            budget = dict(net=load.net, refdes=load.refdes)
            for bw in ("full", "scope"):
                budget[bw] = stack(
                    load,
                    reg.voltage_v,
                    (delta, upper),
                    accuracy,
                    ripple[bw] if ripple else None,
                    profile.get("transient", {}).get(bw),
                    valid,
                )
            if draft_preview:
                # Do not fabricate a pass margin, a setpoint accuracy, or zero input ripple.
                budget["missing_inputs"] = [
                    name
                    for name, value in (
                        ("dc_accuracy_pct_or_v", accuracy),
                        ("ripple_mv", ripple),
                        ("total_tolerance", load.total_tolerance),
                        ("dc_tolerance", load.dc_tolerance),
                        ("ac_tolerance", load.ac_tolerance),
                    )
                    if value is None
                ]
            result["budgets"].append(budget)
            verdicts.append(budget[mode]["status"])
        else:
            verdicts.append(profile["status"])
    if not verdicts:
        if ac_disconnected:
            result.update(status="DISCONNECTED")
            return result
        raise ValueError("No matching load probe")
    # A missing probe must not be hidden by a valid one on a different rail.
    for key, field in (
        ("pdn_worst_z_margin_db", "margin_db"),
        ("pdn_transient_undershoot_mv", "transient"),
    ):
        if any(field not in p or p.get("invalid_input") for p in result["profiles"]):
            metrics.pop(key, None)
    if result["budgets"] and all(
        row["status"] != "INCOMPLETE" for b in result["budgets"] for row in b[mode]["rows"]
    ):
        metrics["tolerance_stack_worst_margin_mv"] = min(
            b[mode]["worst_margin_mv"] for b in result["budgets"]
        )
    if "FAIL" in verdicts or any(r["status"] == "VRM_OUT_OF_REGULATION" for r in dc["loads"]):
        result["status"] = "FAIL"
    else:
        result["status"] = "INCOMPLETE" if "INCOMPLETE" in verdicts else "PASS"
    return result

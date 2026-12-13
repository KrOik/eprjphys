"""Compose DC bias, reduced AC sweeps, coupled noise and tolerance budgets."""

from copy import deepcopy

import numpy as np

from eprjphys.core.intent import (
    LoadGroupIntent,
    LoadStep,
    PowerIntent,
    RegulatorIntent,
    draft_power_intent_from_board,
)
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
    candidates = [r for r in draft.rails if len(board.net_to_refs().get(r.net, [])) > 1]
    if not candidates and not config.get("net"):
        raise ValueError("Specify supply net, source and load refs")
    net = config.get("net") or candidates[0].net
    refs = board.net_to_refs()[net]
    rail = draft.get_rail(net)
    ref = config.get("source_ref") or (
        rail.source_refs[0] if rail and rail.source_refs else refs[0]
    )
    load = config.get("load_ref") or next(
        (p for p in refs if p != ref and not p.startswith("C")), None
    )
    if not load:
        raise ValueError("Select a load reference")
    nominal = config.get("voltage_v") or (rail.nominal_voltage_v if rail else None) or 3.3
    g = config.get("ground_net") or draft.primary_ground_net() or "GND"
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


def analyze(board, action, intent=None, config=None):
    intent = deepcopy(intent or PowerIntent())
    cfg = {**intent.analysis, **(config or {})}
    cfg.pop("intent", None)
    board = apply_materials(board, cfg)
    metrics = {}
    warnings = []
    result = dict(action=action, metrics=metrics, warnings=warnings, profiles=[], budgets=[])
    mode = "scope" if cfg.get("scope_20mhz") else "full"
    result["bandwidth"] = mode
    noise = {}
    if action == "crosstalk" or (action == "margins" and cfg.get("switchers")):
        _track("switcher_noise")
        noise = result["noise"] = solve_crosstalk(board, cfg)
        margins = [
            v[state][mode]["margin_pct"]
            for item in noise["sources"]
            for v in item["victims"]
            for state in ("high", "low")
        ]
        if noise["preview"]:
            warnings.append("采用示例开关参数，仅供预览。")
        elif any(
            not item["victims"] or any(not v["connected"] for v in item["victims"])
            for item in noise["sources"]
        ):
            warnings.append("接收网络缺失或收发端没有连续的走线及过孔路径，不能判定串扰裕量。")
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
    if legacy_preview and intent.rails and not cfg.get("net"):
        refs = board.net_to_refs()
        selected = []
        for rail in intent.rails:
            missing = set(rail.source_refs + rail.load_refs) - set(refs.get(rail.net, ()))
            if missing:
                warnings.append(
                    f"草稿网络 {rail.net} 缺少焊盘 {', '.join(sorted(missing))}，已跳过。"
                )
            else:
                selected.append(rail)
        intent.rails = selected
    draft = not (intent.loads or any(r.load_refs or r.sink_currents for r in intent.rails))
    if draft:
        auto = _draft(board, cfg)
        auto.models = intent.models
        auto.c_at_bias = intent.c_at_bias
        intent = auto
        warnings.append("自动选择供电与负载，默认阶跃 0.5 A、斜率 5 A/µs。请核对后签核。")
    regs, loads = tree_entries(board, intent)
    for load in loads:
        if legacy_preview and load.load_step is None:
            load.load_step = LoadStep(0.5, 5)
            if not draft:
                warnings.append("未配置阶跃，使用 0.5 A、5 A/µs 预览。")
        if cfg.get("step_a") is not None:
            load.load_step = LoadStep(cfg["step_a"], cfg.get("slew_a_per_us", 5))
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
    grid = BoardDiscretization(board, dx)
    _track("power_tree")
    try:
        dc, fields, temp = solve_power_tree(board, intent, grid=grid, **cfg)
    except ValueError as exc:
        if not (draft or legacy_preview) or not (
            "disconnect" in str(exc).lower() or "return" in str(exc)
        ):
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
        dc, fields, temp = solve_power_tree(
            board, intent, grid=grid, **{**cfg, "ideal_return": True}
        )
        warnings.append("地回路断连，仅预览理想回流下的供电侧响应。")
    result["dc"] = dc
    confirmed = (
        all(x.confirmed for x in [*regs, *loads, *intent.series_links]) and not dc["ideal_return"]
    )
    if not confirmed:
        warnings.append("存在未确认输入或理想回流假设，禁止用于签核。")
    verdicts = []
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
            result["budgets"].append(budget)
            verdicts.append(budget[mode]["status"])
        else:
            verdicts.append(profile["status"])
    if not verdicts:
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

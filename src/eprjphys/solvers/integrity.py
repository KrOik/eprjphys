"""Compose DC bias, reduced AC sweeps, coupled noise and tolerance budgets."""

import math
from copy import deepcopy
from dataclasses import replace

import numpy as np

from eprjphys.core.component_catalog import (
    lookup_load_spec,
    lookup_regulator_spec,
    make_provenance,
)
from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.intent import (
    ACTIVE_DEVICE_REF_RE as _ACTIVE_DEVICE_REF_RE,
)
from eprjphys.core.intent import (
    UNIT_CURRENT_A,
    LoadGroupIntent,
    LoadStep,
    PowerIntent,
    RegulatorIntent,
    draft_power_intent_from_board,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import get_telemetry_tracker

from .mesh_25d import BoardDiscretization, GridLimitError
from .pdn_ac import mask_verdict, smith_target, sweep
from .pdn_transient import scope_filter
from .power_tree import DisconnectedLoadsError, apply_materials, solve_power_tree, tree_entries
from .switcher_noise import _NoiseIndex, solve_crosstalk, suggest_victim_receivers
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


def _path(intent, regs, net, source_ref=None):
    links = []
    while incoming := [s for s in intent.series_links if s.output_net == net]:
        if len(incoming) > 1 or incoming[0] in links:
            raise ValueError("AC probe needs an unambiguous upstream series path")
        links.append(incoming[0])
        net = incoming[0].input_net
    reg = next((r for r in regs if r.output_net == net), None)
    if not reg:
        raise ValueError(f"DISCONNECTED no source for {net}")
    if source_ref and source_ref not in {item.refdes for item in (reg, *reg.phases, *links)}:
        raise ValueError(f"No matching source probe: {source_ref} on path driven by {reg.refdes}")
    # Keep decoupling and series elements on sister branches in the same AC group.
    group = {reg.output_net}
    for _ in intent.series_links:
        for link in intent.series_links:
            if link.input_net in group:
                group.add(link.output_net)
    return reg, [link for link in intent.series_links if link.input_net in group]


def _probe_matches(load, cfg):
    return (not cfg.get("load_ref") or cfg["load_ref"] == load.refdes) and (
        not cfg.get("net") or cfg["net"] == load.net
    )


def _solve_bias(board, intent, grid, options, draft_preview):
    """Keep connected sibling loads in the bias. Never drop a requested probe."""
    try:
        return solve_power_tree(board, intent, grid=grid, **options)
    except DisconnectedLoadsError as exc:
        if not draft_preview or not options.get("load_ref"):
            raise
        detached = {(item["net"], item["refdes"]) for item in exc.failures}
        kept = []
        for load in intent.loads:
            if (load.net, load.refdes) not in detached:
                kept.append(load)
            elif _probe_matches(load, options) or load.confirmed:
                raise
        if not any(_probe_matches(load, options) for load in kept):
            raise
        # Rebuild the port registry from scratch so a rejected island leaves no
        # floating gauge in the linear system. The discretized copper is reused.
        reduced = replace(intent, loads=kept)
        dc, fields, temperature = solve_power_tree(board, reduced, grid=grid, **options)
        dc["excluded_loads"] = exc.failures
        return dc, fields, temperature


def _bias_failure(result, exc):
    if "VRM_OUT_OF_REGULATION" in str(exc):
        status = "VRM_OUT_OF_REGULATION"
    elif "disconnect" in str(exc).lower():
        status = "DISCONNECTED"
    else:
        raise exc
    failures = getattr(exc, "failures", ())
    result["warnings"].append(
        "；".join(item["reason"] for item in failures) if failures else str(exc)
    )
    # A failed solve does not prove that every other load is disconnected.
    result.update(
        status=status,
        dc=dict(loads=[dict(item, status=status) for item in failures], regulators=[]),
    )
    return result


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


def _estimate_rail_ripple_mv(board, intent, net, reg, switchers):
    """Physics-derived output voltage ripple estimate (mV peak-to-peak) with provenance."""
    if reg is None:
        return None, None
    vout = abs(float(reg.voltage_v or 3.3))
    comp_by_ref = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    reg_comp = comp_by_ref.get(reg.refdes)
    reg_spec = lookup_regulator_spec(component=reg_comp) if reg_comp is not None else None

    if reg.kind == "ldo":
        noise_uv = reg_spec.params.get("noise_uv_rms") if reg_spec is not None else None
        if noise_uv is not None and float(noise_uv) > 0:
            ripple_mv = round(max(0.1, 6.6 * float(noise_uv) * 1e-3), 3)
            return ripple_mv, reg_spec.provenance(
                "noise_uv_rms",
                value=ripple_mv,
                basis=f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): "
                f"6.6 * {float(noise_uv):g} uVrms = {ripple_mv:g} mVpp",
            )
        ripple_mv = round(max(1.0, vout * 1.0), 3)
        return ripple_mv, make_provenance(
            ripple_mv,
            "power_tree_derived",
            "medium",
            f"LDO low-ripple estimate (~0.1% of {vout:g} V = {ripple_mv:g} mVpp)",
        )

    if reg.kind == "switcher":
        sw = next(
            (
                s
                for s in (switchers or ())
                if s.get("ripple_net") == net
                or (
                    s.get("vout_v") is not None
                    and abs(abs(float(s["vout_v"])) - vout) <= max(0.05 * vout, 0.1)
                )
            ),
            None,
        )
        vin_rail = intent.get_rail(reg.input_net) if reg.input_net else None
        vin = abs(
            float(
                (sw.get("vin_v") if sw else None)
                or (vin_rail.nominal_voltage_v if vin_rail and vin_rail.nominal_voltage_v else 0.0)
                or (2.0 * vout)
            )
        )
        raw_cat_fsw = reg_spec.params.get("fsw_khz") if reg_spec is not None else None
        if isinstance(raw_cat_fsw, (int, float)):
            cat_fsw_hz = float(raw_cat_fsw) * 1e3
        elif isinstance(raw_cat_fsw, (list, tuple)) and len(raw_cat_fsw) == 2:
            cat_fsw_hz = min(max(500.0, float(raw_cat_fsw[0])), float(raw_cat_fsw[1])) * 1e3
        else:
            cat_fsw_hz = None
        fsw = float((sw.get("frequency_hz") if sw else None) or cat_fsw_hz or 500e3)
        ind_h = float((sw.get("inductance_h") if sw else None) or 2.2e-6)
        topo = str((sw.get("topology") if sw else None) or ("boost" if vout > vin else "buck"))
        if vin <= 0 or vout <= 0 or fsw <= 0 or ind_h <= 0:
            return None, None
        if topo == "buck" and vin > vout:
            duty = vout / vin
            di_l = (vin - vout) * duty / (fsw * ind_h)
        elif topo == "boost" and vout > vin:
            duty = 1.0 - vin / vout
            di_l = vin * duty / (fsw * ind_h)
        else:
            duty = vout / (vin + vout)
            di_l = vin * duty / (fsw * ind_h)

        # Aggregate effective output capacitance and parallel ESR on the output rail.
        rail = intent.get_rail(net)
        cap_refs = set(rail.decoupling_cap_refs) if rail else set()
        if not cap_refs:
            cap_refs = {
                p.refdes
                for p in board.pads_on_net(net)
                if p.refdes and p.refdes.upper().startswith("C")
            }
        cap_models = intent.models.get("capacitors", {}) if isinstance(intent.models, dict) else {}
        c_eff_total = 0.0
        inv_esr_total = 0.0
        for cref in sorted(cap_refs):
            raw_spec = cap_models.get(cref)
            if not isinstance(raw_spec, dict):
                continue
            try:
                cspec = CapacitorModelSpec.from_dict(raw_spec)
                c_eff = float(cspec.derate(vout)["effective_f"])
            except Exception:
                c_eff = float(raw_spec.get("nominal_f") or 0.0)
            esr = max(float(raw_spec.get("esr_ohm") or 0.02), 1e-4)
            if c_eff > 0:
                c_eff_total += c_eff
                inv_esr_total += 1.0 / esr
        if c_eff_total <= 0:
            c_eff_total = 22e-6
            esr_eff = 0.02
            cap_note = "assumed 22 uF / 20 mOhm"
        else:
            esr_eff = 1.0 / max(inv_esr_total, 1e-6)
            cap_note = f"C_eff={c_eff_total * 1e6:.2g} uF, ESR={esr_eff * 1e3:.2g} mOhm"
        ripple_v = di_l * (esr_eff + 1.0 / (8.0 * fsw * c_eff_total))
        ripple_mv = round(max(0.5, ripple_v * 1000.0), 3)
        return ripple_mv, make_provenance(
            ripple_mv,
            "power_tree_derived",
            "medium" if cap_refs and sw else "low",
            f"ΔI_L={di_l:.3g} A * (ESR + 1/(8*fsw*C_eff)) @ fsw={fsw / 1e3:g} kHz, "
            f"L={ind_h * 1e6:g} uH, {cap_note}",
        )
    return None, None


def build_autofill_context(board, intent, cfg=None, *, _index=None):
    """Build per-field ``autofill_provenance`` and pre-classified ``victim_candidates``."""
    cfg = cfg or {}
    inference = (
        intent.analysis.get("inference", {})
        if isinstance(intent.analysis, dict) and isinstance(intent.analysis.get("inference"), dict)
        else {}
    )
    switchers = list(cfg.get("switchers") or intent.analysis.get("switchers") or [])
    load_prov_map = inference.get("load_provenance") or {}
    reg_prov_map = inference.get("regulator_provenance") or {}

    target_net = cfg.get("net")
    target_ref = cfg.get("load_ref")
    if not target_net and isinstance(inference.get("primary_probe"), (list, tuple)):
        probe = inference["primary_probe"]
        if len(probe) == 2:
            target_net, target_ref = probe[0], probe[1]
    if not target_net and intent.loads:
        target_net, target_ref = intent.loads[0].net, intent.loads[0].refdes
    elif not target_net and intent.rails:
        target_net = intent.rails[0].net

    load = next(
        (
            item
            for item in intent.loads
            if item.net == target_net and (not target_ref or item.refdes == target_ref)
        ),
        intent.loads[0] if intent.loads else None,
    )
    reg = next((r for r in intent.regulators if r.output_net == target_net), None)
    if reg is None and intent.regulators:
        reg = next((r for r in intent.regulators if r.kind != "source"), intent.regulators[0])

    comp_by_ref = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    load_spec = (
        lookup_load_spec(component=comp_by_ref[load.refdes])
        if load is not None and load.refdes in comp_by_ref
        else None
    )

    af: dict[str, dict] = {}
    lp = load_prov_map.get(f"{load.refdes}.{load.net}", {}) if load is not None else {}
    rp = (
        (reg.field_provenance if reg is not None and reg.field_provenance else None)
        or (reg_prov_map.get(reg.refdes, {}) if reg is not None else {})
    )

    # Step & slew
    if load is not None and load.load_step is not None:
        af["step_a"] = lp.get("step_a") or make_provenance(
            load.load_step.step_a,
            "power_tree_derived",
            "medium",
            f"Load {load.refdes} step current ({load.load_step.step_a:g} A)",
        )
        af["slew_a_per_us"] = lp.get("slew_a_per_us") or make_provenance(
            load.load_step.slew_a_per_us,
            "power_tree_derived",
            "medium",
            f"Load {load.refdes} slew rate ({load.load_step.slew_a_per_us:g} A/us)",
        )

    # Loop bandwidth & DC accuracy
    if reg is not None:
        if "loop_bandwidth_hz" in rp:
            af["loop_bandwidth_hz"] = rp["loop_bandwidth_hz"]
        elif reg.loop_bandwidth_hz:
            af["loop_bandwidth_hz"] = make_provenance(
                reg.loop_bandwidth_hz,
                "power_tree_derived" if reg.loop_bandwidth_hz != 1e5 else "heuristic_default",
                "medium" if reg.loop_bandwidth_hz != 1e5 else "low",
                f"Regulator {reg.refdes} loop bandwidth ({reg.loop_bandwidth_hz / 1e3:g} kHz)",
            )
        if "dc_accuracy_pct_or_v" in rp:
            af["dc_accuracy_pct_or_v"] = rp["dc_accuracy_pct_or_v"]
        elif reg.dc_accuracy_pct_or_v is not None:
            af["dc_accuracy_pct_or_v"] = make_provenance(
                reg.dc_accuracy_pct_or_v,
                "user" if reg.confirmed else "datasheet_catalog",
                "high",
                f"Regulator {reg.refdes} DC setpoint accuracy ({reg.dc_accuracy_pct_or_v})",
            )

    # Voltage tolerance budget (mV) from datasheet load vtol_pct or rail-voltage class
    rail = intent.get_rail(target_net) if target_net else None
    v_nom = abs(
        float(
            (reg.voltage_v if reg is not None and reg.voltage_v else 0.0)
            or (rail.nominal_voltage_v if rail and rail.nominal_voltage_v else 0.0)
            or 3.3
        )
    )
    vtol_pct = None
    vtol_prov = None
    if "vtol_pct" in lp and lp["vtol_pct"].get("value") is not None:
        vtol_pct = float(lp["vtol_pct"]["value"])
        vtol_prov = lp["vtol_pct"]
    elif load_spec is not None and load_spec.params.get("vtol_pct") is not None:
        vtol_pct = float(load_spec.params["vtol_pct"])
        vtol_prov = load_spec.provenance(
            "vtol_pct",
            value=vtol_pct,
            basis=f"{load_spec.canonical_name} ({load_spec.datasheet_ref}): Vtol=±{vtol_pct:g}%",
        )
    if vtol_pct is not None and vtol_pct > 0:
        tot_mv = round(v_nom * 1000.0 * vtol_pct / 100.0, 3)
        dc_mv = round(tot_mv * 0.6, 3)
        ac_mv = round(tot_mv * 0.4, 3)
        af["total_tolerance_pct"] = vtol_prov
        af["total_tolerance"] = make_provenance(
            tot_mv,
            vtol_prov["source"],
            vtol_prov["confidence"],
            f"{vtol_prov['basis']} -> ±{tot_mv:g} mV @ {v_nom:g} V",
        )
        af["dc_tolerance"] = make_provenance(
            dc_mv,
            "power_tree_derived",
            vtol_prov["confidence"],
            f"60% DC allocation of ±{vtol_pct:g}% total budget ({dc_mv:g} mV)",
        )
        af["ac_tolerance"] = make_provenance(
            ac_mv,
            "power_tree_derived",
            vtol_prov["confidence"],
            f"40% AC allocation of ±{vtol_pct:g}% total budget ({ac_mv:g} mV)",
        )
    else:
        default_pct = 3.0 if v_nom <= 1.5 else 5.0
        tot_mv = round(v_nom * 1000.0 * default_pct / 100.0, 3)
        dc_mv = round(tot_mv * 0.6, 3)
        ac_mv = round(tot_mv * 0.4, 3)
        af["total_tolerance_pct"] = make_provenance(
            default_pct,
            "heuristic_default",
            "low",
            f"Default rail tolerance class ±{default_pct:g}% for {v_nom:g} V rail",
        )
        af["total_tolerance"] = make_provenance(
            tot_mv, "heuristic_default", "low", f"±{default_pct:g}% of {v_nom:g} V ({tot_mv:g} mV)"
        )
        af["dc_tolerance"] = make_provenance(
            dc_mv, "heuristic_default", "low", f"60% DC budget ({dc_mv:g} mV)"
        )
        af["ac_tolerance"] = make_provenance(
            ac_mv, "heuristic_default", "low", f"40% AC budget ({ac_mv:g} mV)"
        )

    # Physics-derived ripple estimate
    ripple_mv, ripple_prov = _estimate_rail_ripple_mv(board, intent, target_net, reg, switchers)
    if ripple_mv is not None and ripple_prov is not None:
        af["ripple_mv"] = ripple_prov

    # Primary switcher provenance
    if switchers:
        sw0 = switchers[0]
        sw_fp = sw0.get("field_provenance") if isinstance(sw0, dict) else None
        if isinstance(sw_fp, dict):
            for k in (
                "frequency_hz",
                "rise_ns",
                "fall_ns",
                "inductance_h",
                "qrr_nc",
                "dead_ns",
                "topology",
            ):
                if k in sw_fp:
                    af[k] = sw_fp[k]

    rail_voltages = {
        r.net: float(r.nominal_voltage_v)
        for r in intent.rails
        if r.nominal_voltage_v is not None
    }
    for r in intent.regulators:
        if r.output_net and r.voltage_v:
            rail_voltages.setdefault(r.output_net, float(r.voltage_v))
    sw_nets = [s["net"] for s in switchers if isinstance(s, dict) and s.get("net")]
    if cfg.get("switch_net") and cfg["switch_net"] not in sw_nets:
        sw_nets.insert(0, cfg["switch_net"])
    supply_nets = tuple(
        sorted(
            set(cfg.get("supply_nets") or ())
            | {r.net for r in intent.rails}
            | {r.output_net for r in intent.regulators if r.output_net}
        )
    )
    victim_candidates = suggest_victim_receivers(
        board,
        sw_nets or None,
        scan_radius_mm=float(cfg.get("scan_radius_mm", 25.0)),
        top_k=int(cfg.get("top_k", 5)),
        supply_nets=supply_nets,
        _index=_index,
        rail_voltages=rail_voltages,
    )
    return af, victim_candidates


def autofill_preview(board, intent=None, config=None):
    """Return calibrated PI secondary panel auto-fill preview without running full EM solves."""
    if intent is None:
        intent = draft_power_intent_from_board(board)
    af_prov, victim_candidates = build_autofill_context(board, intent, config)
    compact = intent.to_compact_dict()
    return {
        "autofill_provenance": af_prov,
        "victim_candidates": victim_candidates,
        "regulators": compact.get("regulators", []),
        "loads": compact.get("loads", []),
        "series_links": compact.get("series_links", []),
        "switchers": list((intent.analysis or {}).get("switchers", [])),
    }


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
    noise_index = _NoiseIndex(board)
    autofill_prov, victim_candidates = build_autofill_context(
        board, intent, cfg, _index=noise_index
    )
    result = dict(
        action=action,
        metrics=metrics,
        warnings=warnings,
        profiles=[],
        budgets=[],
        autofill_provenance=autofill_prov,
        victim_candidates=victim_candidates,
    )
    mode = "scope" if cfg.get("scope_20mhz") else "full"
    result["bandwidth"] = mode
    noise = {}
    if inferred:
        result["inference"] = inference
        cfg.setdefault("infer_supply_pins", True)
        if action == "crosstalk" or any(
            not row.confirmed for row in (*intent.regulators, *intent.loads, *intent.series_links)
        ):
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
        if action == "margins" and not explicit_switch and cfg.get("net") and cfg.get("switchers"):
            # _ripple only applies spectra that name this output and load. Running
            # unrelated switching nodes can reject the request on a different
            # rail's loop or grid limit without contributing to the budget.
            cfg["switchers"] = [
                sw for sw in cfg["switchers"]
                if sw.get("ripple_net") == cfg["net"] and sw.get("ripple_ref")
                and (not cfg.get("load_ref") or sw["ripple_ref"] == cfg["load_ref"])
            ]
            if not cfg["switchers"]:
                warnings.append("没有与目标负载匹配的开关纹波模型，请核对输入的纹波峰值。")
    if action == "crosstalk" or (action == "margins" and cfg.get("switchers")):
        _track("switcher_noise")
        rail_voltages = {
            r.net: float(r.nominal_voltage_v)
            for r in intent.rails
            if r.nominal_voltage_v is not None
        }
        for r in intent.regulators:
            if r.output_net and r.voltage_v:
                rail_voltages.setdefault(r.output_net, float(r.voltage_v))
        noise_cfg = {**cfg, "rail_voltages": rail_voltages} if rail_voltages else cfg
        noise = result["noise"] = solve_crosstalk(board, noise_cfg, _index=noise_index)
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
    if cfg.get("load_ref") and not any(_probe_matches(load, cfg) for load in loads):
        raise ValueError("No matching load probe")
    default_step_warned = False
    for load in loads:
        if not _probe_matches(load, cfg):
            continue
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
    try:
        probe_paths = {
            net: _path(intent, regs, net, cfg.get("source_ref") if cfg.get("net") else None)
            for net in dict.fromkeys(load.net for load in loads if _probe_matches(load, cfg))
        }
    except ValueError as exc:
        return _bias_failure(result, exc)
    active_sources = {reg.output_net for reg, _ in probe_paths.values()}
    for reg in regs:
        if reg.output_net not in active_sources:
            continue
        for key in ("loop_bandwidth_hz", "load_line_ohm", "dc_accuracy_pct_or_v"):
            if key in cfg:
                setattr(reg, key, cfg[key])
    intent.regulators = regs
    intent.loads = loads
    intent.rails = [r for r in intent.rails if r.net in {item.net for item in loads}]
    dx = float(cfg.get("dx_mm", 0.5))
    draft_preview = inferred and not any(
        obj.confirmed
        for obj in (*intent.rails, *intent.regulators, *intent.loads, *intent.series_links)
    )
    if "dx_mm" not in cfg and (draft or legacy_preview or draft_preview):
        bbox = board.bounding_box_mm()
        if bbox is not None:
            area_mm2 = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
            n_cu = max(1, len(board.copper_layers()))
            if draft_preview:
                # Resolve MCU neck-downs while bounding the draft grid on large boards.
                dx = max(0.2, round(math.sqrt(area_mm2 * n_cu / 100_000.0), 3))
            elif (area_mm2 / (dx * dx)) * n_cu > 10_000.0:
                dx = max(dx, round(math.sqrt(area_mm2 * n_cu / 10_000.0), 3))
    budget = current_performance_budget()
    grid_limit = budget.max_grid_cells if budget else 500_000
    # Bias and AC must see the same physical copper. A centre-sampled mask can both
    # erase a narrow pour connection and join opposite sides of a sub-cell clearance.
    while True:
        try:
            grid = BoardDiscretization(board, dx, grid_limit, use_cut_cells=True)
            break
        except ValueError:
            if "dx_mm" in cfg or dx > 10.0:
                raise
            dx = round(dx * 1.25, 4)
    solve_cfg = cfg if "dx_mm" in cfg else {**cfg, "dx_mm": dx}
    if inferred:
        result["inference"] = {**inference, "dx_mm": dx, "auto_grid": "dx_mm" not in cfg}
    _track("power_tree")
    try:
        dc, fields, temp = _solve_bias(board, intent, grid, solve_cfg, draft_preview)
    except ValueError as exc:
        unresolved_copper = "spans disconnected copper" in str(exc).lower() or (
            isinstance(exc, DisconnectedLoadsError)
            and any("copper" in item["detail"] for item in exc.failures)
        )
        if unresolved_copper and "dx_mm" not in cfg and dx > 0.1:
            fine_dx = 0.1 if draft else min(0.25, max(0.1, round(dx * 0.5, 4)))
            try:
                fine_grid = BoardDiscretization(board, fine_dx, grid_limit, use_cut_cells=True)
                fine_cfg = {**cfg, "dx_mm": fine_dx}
                dc, fields, temp = _solve_bias(board, intent, fine_grid, fine_cfg, draft_preview)
                warnings.append(f"初始网格未解析铜路，已从 {dx:g} mm 细化至 {fine_dx:g} mm。")
                dx, grid, solve_cfg = fine_dx, fine_grid, fine_cfg
                if inferred:
                    result["inference"] = {**inference, "dx_mm": dx, "auto_grid": True}
                exc = None
            except GridLimitError:
                warnings.append("进一步细化将超过网格上限，请检查焊盘、走线、过孔及铜皮连通性。")
            except ValueError as fine_exc:
                exc = fine_exc
        if exc is not None:
            if (
                isinstance(exc, DisconnectedLoadsError)
                or not (draft or legacy_preview or draft_preview)
                or "ideal_return" in cfg
                or not ("disconnect" in str(exc).lower() or "return" in str(exc))
            ):
                return _bias_failure(result, exc)
            try:
                dc, fields, temp = _solve_bias(
                    board, intent, grid, {**solve_cfg, "ideal_return": True}, draft_preview
                )
                warnings.append("地回路断连，仅预览理想回流下的供电侧响应。")
                if inferred:
                    result["inference"]["return_diagnostic"] = str(exc)
            except ValueError as retry_exc:
                return _bias_failure(result, retry_exc)
    result["dc"] = dc
    excluded = dc.get("excluded_loads", [])
    if excluded:
        examples = "；".join(item["reason"] for item in excluded[:3])
        warnings.append(
            f"已排除 {len(excluded)} 个未连通的草稿旁支，直流偏置未计入其电流。{examples}。"
        )
        detached = {(item["net"], item["refdes"]) for item in excluded}
        loads = [item for item in loads if (item.net, item.refdes) not in detached]
    missing_limits = [
        row["refdes"] for row in dc["regulators"] if row.get("missing_regulation_params")
    ]
    confirmed = (
        all(x.confirmed for x in [*regs, *loads, *intent.series_links])
        and not dc["ideal_return"]
        and not excluded
        and not missing_limits
    )
    if not confirmed:
        reasons = []
        for label, rows in (("电源", regs), ("负载", loads), ("串联支路", intent.series_links)):
            pending = list(dict.fromkeys(row.refdes for row in rows if not row.confirmed))
            if pending:
                examples = "、".join(pending[:3])
                count = f" 等 {len(pending)} 项" if len(pending) > 3 else ""
                reasons.append(f"{label} {examples}{count}未确认")
        if dc["ideal_return"]:
            reasons.append("使用理想回流，未计入地网阻抗")
        if missing_limits:
            reasons.append("、".join(missing_limits[:3]) + " 缺少输入电压范围或压差参数")
        warnings.append("；".join(reasons) + "。仅供同工况下比较阻抗与阶跃响应，禁止用于签核。")
    verdicts = []
    ac_disconnected = False
    for load in loads:
        if not _probe_matches(load, cfg):
            continue
        reg, links = probe_paths[load.net]
        pins = [
            row for row in dc["loads"] if row["net"] == load.net and row["refdes"] == load.refdes
        ]
        delta = min(row["delta_mv"] for row in pins)
        upper = max(row["delta_mv"] for row in pins)
        sgn = -1.0 if reg.voltage_v < 0 else 1.0
        mag_deltas = [sgn * row["delta_mv"] for row in pins]
        mag_low = min(mag_deltas)
        mag_high = max(mag_deltas)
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
        profile.update(
            net=load.net,
            refdes=load.refdes,
            source_ref=reg.refdes,
            ground_net=load.ground_net,
            load_current_a=load.current_a,
            source_confirmed=reg.confirmed,
            load_confirmed=load.confirmed,
            status="INCOMPLETE",
        )
        result["profiles"].append(profile)
        mask = cfg.get("mask")
        accuracy = reg.accuracy_mv()
        total = limits(load.total_tolerance, reg.voltage_v)
        if load.load_step:
            profile.update(
                step_a=load.load_step.step_a, slew_a_per_us=load.load_step.slew_a_per_us
            )
            _track("pdn_transient")
            if accuracy is not None and total:
                target, upper_f = smith_target(
                    [total[0], total[1] - (mag_high - mag_low)],
                    mag_low,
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
            if profile["transient"].get("extrapolated"):
                warnings.append("阶跃所需频率超出扫频范围，请提高终止频率后再评估瞬态裕量。")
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
        if action == "zprofile":
            if not mask and "target_ohm" not in profile:
                profile["missing_inputs"] = [
                    name
                    for name, value in (
                        ("load_step", load.load_step),
                        ("dc_accuracy_pct_or_v", accuracy),
                        ("total_tolerance", total),
                    )
                    if value is None
                ]
            elif mask and profile.get("margin_db") is None:
                warnings.append("扫频与阻抗判定频段没有重叠，请核对环路带宽和扫频范围。")
        if not valid:
            profile["invalid_input"] = True
            profile["status"] = "INCOMPLETE"
        if valid and profile.get("margin_db") is not None:
            metrics["pdn_worst_z_margin_db"] = min(
                metrics.get("pdn_worst_z_margin_db", np.inf), profile["margin_db"]
            )
        if valid and "transient" in profile:
            key = "pdn_transient_undershoot_mv"
            under_field = "overshoot_mv" if reg.voltage_v < 0 else "undershoot_mv"
            metrics[key] = max(metrics.get(key, 0), profile["transient"][mode][under_field])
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
            if draft_preview or budget[mode]["status"] == "INCOMPLETE":
                # Do not fabricate a pass margin, a setpoint accuracy, or zero input ripple.
                budget["missing_inputs"] = [
                    name
                    for name, value in (
                        ("load_step", load.load_step),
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
    if ac_disconnected:
        warnings.append("部分负载的交流端口断连。其余曲线仅适用于各自的负载，不能代表整板。")
        metrics.clear()
        verdicts.append("INCOMPLETE")
    if "FAIL" in verdicts or any(r["status"] == "VRM_OUT_OF_REGULATION" for r in dc["loads"]):
        result["status"] = "FAIL"
    else:
        result["status"] = "INCOMPLETE" if "INCOMPLETE" in verdicts else "PASS"
    return result

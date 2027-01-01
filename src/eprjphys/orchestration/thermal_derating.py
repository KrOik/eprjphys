"""Device thermal derating, operating-point power scaling, and margin assessment."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.passive_fields import quantity
from eprjphys.core.power_components import signed_voltage_from_net_name
from eprjphys.core.thermal_packages import get_package_template
from eprjphys.core.thermal_power_priors import estimate_board_power
from eprjphys.demo import demo_thermal_reference

_NON_SEMICONDUCTOR_ROLES: frozenset[str] = frozenset({
    "resistor",
    "shunt",
    "capacitor",
    "inductor",
    "ferrite",
    "transformer",
    "fuse",
    "crystal",
    "connector",
    "switch",
    "testpoint",
    "mounting",
})
_CLOCKED_IC_ROLES: frozenset[str] = frozenset({"mcu", "ic"})
_CMOS_STATIC_POWER_FRACTION: float = 0.05

_DERATING_AMBIENT_GRID_C: tuple[float, ...] = (
    0.0,
    10.0,
    20.0,
    25.0,
    30.0,
    40.0,
    50.0,
    60.0,
    70.0,
    80.0,
    85.0,
    95.0,
    105.0,
    115.0,
    125.0,
)


def _actual_quantity(value: Any, unit: str) -> float | None:
    """Accept only an isolated number and unit, never a range or a 'max' line."""
    if value is None or not re.fullmatch(
        rf"\s*\+?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\s*(?:[munµμk]?{unit})?\s*",
        str(value), re.I,
    ):
        return None
    return quantity(value, unit, bare=True)


def _operating_loss(info: dict, current: float, raw: Mapping) -> tuple[float, str]:
    """Convert one explicitly supplied current into heat at this device only."""
    ref = info["ref"]
    model = info.get("current_model")
    if model == "ldo":
        vin, vout, iq = info["vin_v"], info["vout_v"], info["iq_a"]
        return (
            (vin - vout) * current + vin * iq,
            f"({vin:g} V − {vout:g} V) × {current:g} A + {vin:g} V × {iq * 1e6:g} µA",
        )
    if model == "load":
        volts = raw.get("operating_voltage_v")
        if volts is None:
            volts = info.get("operating_voltage_v")
        if volts is None:
            raise ValueError(f"{ref} 无法确认单一工作电压，请填写工作电压或实际总功耗")
        volts = _number(volts, f"{ref} 工作电压 (V)", 1e-9, 100000)
        return volts * current, f"{volts:g} V × {current:g} A"
    if model == "resistive":
        ohm = raw.get("resistance_ohm")
        if ohm is None:
            ohm = info.get("resistance_ohm")
        if ohm is None:
            raise ValueError(f"{ref} 缺少导通电阻，请填写实际电阻或自身耗散功率")
        ohm = _number(ohm, f"{ref} 导通电阻 (Ω)", 1e-12, 1e10)
        return current * current * ohm, f"({current:g} A RMS)² × {ohm:g} Ω（仅导通损耗）"
    raise ValueError(f"{ref} 不能仅凭负载电流计算自身损耗，请直接填写耗散功率")


def _selected_heat_inputs(board, by_ref: dict[str, dict], intent: PowerIntent | None) -> dict:
    """Select heat independently of DC, PI and any unconfirmed power-tree drafts.

    A saved choice (including zero) takes priority over load declarations,
    then actual operating attributes. The shipped exercise is the sole
    built-in example. A copy of its PCB uses that same explicit reference.
    """
    selected = {}
    connected = {(p.refdes, p.net) for p in board.pads if p.refdes and p.net}
    volts = {}
    if intent is not None:
        volts.update({r.net: abs(r.nominal_voltage_v) for r in intent.rails if r.nominal_voltage_v})
        volts.update({r.output_net: abs(r.voltage_v) for r in intent.regulators})
        for dev in intent.devices:
            if dev.refdes not in by_ref:
                continue
            power = dev.selected_dissipation_w
            if power is None:
                continue
            # Old editors wrote the preview next to its estimate. If the user
            # edited only the preview, its stale automatic provenance is invalid.
            edited = dev.estimated_dissipation_w is not None and not math.isclose(
                power, dev.estimated_dissipation_w, rel_tol=1e-6, abs_tol=1e-9
            )
            source = dev.effective_power_source or "user_manual"
            if source == "user" or (edited and source != "measured"):
                source = "user_manual"
            basis = dev.power_basis if not edited or source == "measured" else None
            confidence = "high" if source in {"user_manual", "measured"} else dev.power_confidence or "low"
            selected[dev.refdes] = (
                power, source, confidence, basis or f"已设置 {power:g} W",
            )

        # Only declared currents on the component's actual supply terminals
        # can be summed. Intermediate stages must never become V × I loads.
        loads = defaultdict(list)
        for load in intent.loads:
            if (
                load.refdes in by_ref and load.refdes not in selected
                and (load.refdes, load.net) in connected and load.confirmed
                and math.isfinite(load.current_a) and load.current_a >= 0
            ):
                loads[load.refdes].append(load)
        stage_refs = {s.refdes for s in (*intent.regulators, *intent.series_links)}
        stage_refs.update(p.refdes for r in intent.regulators for p in r.phases)
        for ref, branches in loads.items():
            info = by_ref[ref]
            if ref in stage_refs or info["current_model"] != "load":
                continue
            terms = []
            for branch in branches:
                v = volts.get(branch.net) or signed_voltage_from_net_name(branch.net)
                if not v:
                    break
                terms.append(_operating_loss(info, branch.current_a, {"operating_voltage_v": abs(v)}))
            if len(terms) == len(branches):
                selected[ref] = (
                    sum(w for w, _ in terms), "circuit_derived", "medium",
                    " + ".join(basis for _, basis in terms),
                )
                if len(branches) == 1:
                    info["operating_current_a"] = branches[0].current_a
                    info["operating_voltage_v"] = abs(v)

    for c in board.components:
        ref = c.refdes
        if ref not in by_ref or ref in selected:
            continue
        info = by_ref[ref]
        attrs = c.attributes
        watts = _actual_quantity(attrs.get("dissipation_w"), "W")
        if watts is not None:
            selected[ref] = watts, "board_attribute", "high", f"工程实际耗散 {watts:g} W"
            continue
        # A regulator's own supply current is not the load on its output.
        field = "operating_output_current_a" if info.get("current_model") == "ldo" else "operating_current_a"
        amps = _actual_quantity(attrs.get(field), "A")
        if amps is not None and info.get("current_model"):
            try:
                watts, basis = _operating_loss(info, amps, {})
            except ValueError:
                continue
            selected[ref] = watts, "circuit_derived", "medium", f"工程工作电流 · {basis}"
            info["operating_current_a"] = amps

    if selected:
        return selected
    reference = intent.analysis.get("thermal_reference") if intent else None
    if reference is None:
        reference = demo_thermal_reference(board)
    if not isinstance(reference, Mapping):
        return selected
    ref, net = reference.get("refdes"), reference.get("net")
    amps = reference.get("current_a")
    if (
        not isinstance(ref, str) or not isinstance(net, str) or (ref, net) not in connected
        or ref not in by_ref or by_ref[ref]["current_model"] != "load"
        or isinstance(amps, bool) or not isinstance(amps, (int, float))
        or not math.isfinite(amps) or amps <= 0
    ):
        return selected
    v = volts.get(net) or signed_voltage_from_net_name(net)
    if not v:
        return selected
    by_ref[ref]["operating_voltage_v"] = abs(v)
    refs = [ref]
    regulator = reference.get("regulator_refdes")
    if not regulator and intent and (rail := intent.get_rail(net)) and len(rail.source_refs) == 1:
        regulator = rail.source_refs[0]
    if (
        isinstance(regulator, str) and (regulator, net) in connected
        and by_ref.get(regulator, {}).get("current_model") == "ldo"
        and math.isclose(by_ref[regulator]["vout_v"], abs(v), abs_tol=1e-6)
    ):
        refs.append(regulator)
    for key in refs:
        watts, basis = _operating_loss(by_ref[key], amps, {})
        by_ref[key]["operating_current_a"] = amps
        selected[key] = (
            watts, "assumed_scenario", "low", f"{reference.get('note') or '参考工况'} · {basis}"
        )
    return selected


def _estimate_board_dissipations(
    board,
    by_ref: dict[str, dict],
    draft_intent: PowerIntent | None,
) -> tuple[dict[str, float], dict[str, str], dict[str, str], dict[str, str]]:
    """Return fresh, unconfirmed thermal suggestions independent of PI stress currents."""
    estimates = estimate_board_power(board, by_ref, draft_intent)
    return (
        {ref: est.typical_w for ref, est in estimates.items()},
        {ref: est.source for ref, est in estimates.items()},
        {ref: est.confidence for ref, est in estimates.items()},
        {ref: est.basis for ref, est in estimates.items()},
    )


def _build_device_derating(
    *,
    role: str,
    power_w: float,
    ambient_c: float,
    eval_temp_c: float,
    tj_max_c: float | None,
    theta_self_c_per_w: float,
) -> dict:
    """Compute in-situ thermal power derating & CMOS frequency / load-current derating curves."""
    r_self = max(float(theta_self_c_per_w), 1.0e-6)
    dt_total = float(eval_temp_c) - float(ambient_c)
    r_eff = dt_total / power_w if power_w > 0.0 else r_self
    dt_cross = max(0.0, dt_total - r_self * power_w)
    derating_mode = "frequency" if role in _CLOCKED_IC_ROLES else "current"

    if tj_max_c is None or not math.isfinite(tj_max_c) or tj_max_c <= 0.0 or power_w <= 0.0:
        return dict(
            derating_mode=derating_mode,
            theta_ja_self_c_per_w=round(r_self, 4),
            theta_ja_effective_c_per_w=round(r_eff, 4),
            cross_heating_rise_c=round(dt_cross, 4),
            max_power_at_ambient_w=None,
            max_ambient_at_power_c=None,
            derating_curve=[],
        )

    t_lim = float(tj_max_c)
    p_max_now = max(0.0, (t_lim - float(ambient_c) - dt_cross) / r_self)
    # Exact throttling onset ambient temperature where P_max(Ta_knee) == P_operating:
    t_a_knee = t_lim - dt_total

    ta_points = set(_DERATING_AMBIENT_GRID_C)
    if -40.0 <= ambient_c <= 150.0:
        ta_points.add(round(float(ambient_c), 2))
    if 0.0 <= t_a_knee <= 125.0:
        ta_points.add(round(float(t_a_knee), 2))

    curve = []
    for ta in sorted(ta_points):
        p_allow = max(0.0, (t_lim - ta - dt_cross) / r_self)
        p_ratio = p_allow / power_w if power_w > 0.0 else 0.0
        power_pct = min(100.0, max(0.0, p_ratio * 100.0))

        if derating_mode == "frequency":
            if p_ratio >= 1.0 - 1.0e-9:
                freq_pct = 100.0
            elif p_ratio <= _CMOS_STATIC_POWER_FRACTION:
                freq_pct = 0.0
            else:
                freq_pct = (
                    (p_ratio - _CMOS_STATIC_POWER_FRACTION)
                    / (1.0 - _CMOS_STATIC_POWER_FRACTION)
                    * 100.0
                )
            load_pct = power_pct
        else:
            freq_pct = None
            if p_ratio >= 1.0 - 1.0e-9:
                load_pct = 100.0
            elif role in {"mosfet", "load_switch", "shunt_resistor", "resistor"}:
                load_pct = min(100.0, math.sqrt(max(0.0, p_ratio)) * 100.0)
            elif role == "dcdc":
                load_pct = 0.0 if p_ratio <= 0.10 else min(100.0, ((p_ratio - 0.10) / 0.90) * 100.0)
            else:
                load_pct = power_pct

        curve.append(
            dict(
                ambient_c=round(float(ta), 2),
                max_power_w=round(float(p_allow), 5),
                power_derating_pct=round(float(power_pct), 2),
                freq_ratio_pct=round(float(freq_pct), 2) if freq_pct is not None else None,
                load_ratio_pct=round(float(load_pct), 2),
            )
        )

    return dict(
        derating_mode=derating_mode,
        theta_ja_self_c_per_w=round(r_self, 4),
        theta_ja_effective_c_per_w=round(r_eff, 4),
        cross_heating_rise_c=round(dt_cross, 4),
        max_power_at_ambient_w=round(float(p_max_now), 5),
        max_ambient_at_power_c=round(float(t_a_knee), 2),
        derating_curve=curve,
    )


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} 需在 {low} 到 {high} 之间")
    return float(value)


def _devices(board, raw):
    valid = {c.refdes for c in board.components if not c.dnp}
    layers = {layer.name for layer in board.copper_layers()}
    if not isinstance(raw, list) or len(raw) > len(valid):
        raise ValueError("发热器件列表无效")
    seen = set()
    devices = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("发热器件参数无效")
        ref = item.get("refdes")
        if not isinstance(ref, str) or ref not in valid or ref in seen:
            raise ValueError("存在重复、未装配或不属于当前 PCB 的发热器件")
        seen.add(ref)
        family = item.get("package_family")
        if family:
            try:
                family = get_package_template(family).package_family
            except (KeyError, AttributeError) as exc:
                raise ValueError(f"{ref} 封装族无效") from exc
        size = item.get("footprint_size_mm")
        if size is not None:
            if not isinstance(size, list) or len(size) != 2:
                raise ValueError(f"{ref} 封装尺寸无效")
            size = tuple(_number(dim, "外形尺寸", 0.001, 1000) for dim in size)
        options = {}
        for key in (
            "theta_ja_c_per_w",
            "theta_jb_c_per_w",
            "theta_jc_c_per_w",
            "theta_jc_bottom_c_per_w",
            "psi_jt_c_per_w",
            "psi_jb_c_per_w",
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            if item.get(key) is not None:
                options[key] = _number(item[key], key, 0.001, 10000)
        raw_ic_mode = item.get("interconnect_mode")
        if raw_ic_mode is not None:
            if raw_ic_mode not in ("auto", "legacy_2r"):
                raise ValueError(f"{ref} interconnect_mode 仅支持 auto 或 legacy_2r")
            options["interconnect_mode"] = raw_ic_mode
        raw_ic = item.get("interconnect")
        if raw_ic is not None:
            if not isinstance(raw_ic, Mapping):
                raise ValueError(f"{ref} interconnect 必须为对象")
            from pydantic import ValidationError as _PydanticValidationError

            from eprjphys.orchestration.thermal_schemas import InterconnectConfigInput

            try:
                ic_model = InterconnectConfigInput.model_validate(dict(raw_ic))
            except _PydanticValidationError as exc:
                raise ValueError(f"{ref} interconnect 参数无效: {exc}") from exc
            ic_clean = ic_model.model_dump(mode="json", exclude_none=True)
            if ic_clean:
                options["interconnect"] = ic_clean
        has_amps = item.get("operating_current_a") is not None
        has_output = item.get("output_current_a") is not None
        if has_amps and has_output:
            raise ValueError(f"{ref} 只能填一种工作电流")
        watts = item.get("dissipation_w")
        power = _number(
            0 if watts is None and (has_amps or has_output) else watts,
            f"{ref} 功耗 (W)",
            0,
            100000,
        )
        if not power and not has_amps and not has_output:
            raise ValueError(f"请为 {ref} 填写大于 0 的功耗")
        # Solver-only inputs are the enabled trial, not a saved power intent.
        # Keep confirmation and provenance on the raw rows for _assess_device.
        devices.append(
            DevicePowerIntent(
                refdes=ref,
                dissipation_w=power,
                package_family=family or None,
                footprint_size_mm=size,
                layer=item.get("layer") if item.get("layer") in layers else None,
                **options,
            )
        )
    return devices


def _board_thickness_mm(board) -> float:
    total_m = sum(
        max(float(layer.thickness_m), 0.0)
        for layer in board.stackup
        if layer.kind in {"copper", "dielectric", "solder_mask"}
    )
    has_diel = any(layer.kind == "dielectric" for layer in board.stackup)
    return max(total_m * 1.0e3, 0.2) if (has_diel and total_m > 0.0) else 1.6


def _apply_operating_point(devices, inputs, metadata):
    resolved = []
    for dev in devices:
        info = metadata[dev.refdes]
        raw = inputs[dev.refdes]
        current = raw.get("operating_current_a")
        if raw.get("output_current_a") is not None:
            if info.get("current_model") != "ldo":
                raise ValueError(f"{dev.refdes} 无法确认输入输出电压，请直接指定功耗")
            current = raw["output_current_a"]
        if current is not None:
            current = _number(current, "实际工作电流 (A)", 0, 100000)
            loss, _ = _operating_loss(info, current, raw)
            if loss <= 0:
                raise ValueError(f"{dev.refdes} 零功耗请取消启用")
            if raw.get("dissipation_w") is not None and not math.isclose(
                dev.dissipation_w, loss, rel_tol=1e-6, abs_tol=5e-7
            ):
                raise ValueError(f"{dev.refdes} 功耗与工作电流计算结果不一致，请只填写其中一项")
            dev = replace(dev, dissipation_w=_number(loss, f"{dev.refdes} 功耗 (W)", 0, 100000))
        # Design limits can tighten, but never relax, manufacturer limits.
        limits = [
            v
            for v in (dev.tj_max_c, info.get("tj_operating_max_c"), info.get("tj_abs_max_c"))
            if v is not None
        ]
        if limits and (dev.tj_max_c is not None or info.get("tj_operating_max_c") is not None):
            dev = replace(dev, tj_max_c=min(limits))
        if raw.get("use_package_model") and (
            not dev.package_family or dev.package_family == info.get("family")
        ):
            for field in ("theta_jb", "theta_jc"):
                key = field + "_c_per_w"
                if getattr(dev, key) is None and info.get(field + "_source") == "datasheet_catalog":
                    dev = replace(dev, **{key: info[field]})
        resolved.append(dev)
    return resolved


def _auto_thermal_fields(raw):
    # Older panel versions sent generated template values back as numbers.
    return raw.get("thermal_source") in (
        "datasheet_catalog", "package_template", "template_estimate"
    ) or "package template" in str(raw.get("thermal_model_source") or "").lower()


def _assess_device(row, info, raw, notes):
    keys = (
        "pd_max_w",
        "iout_max_a",
        "iout_abs_max_a",
        "tj_operating_max_c",
        "tj_abs_max_c",
        "rating_source",
        "rating_url",
        "theta_ja_datasheet",
        "vin_v",
        "vout_v",
        "iq_a",
        "temp_type",
        "operating_max_c",
        "abs_max_c",
        "fallback_reason",
        "evidence_sources",
        "adoption_conditions",
        "unknowns",
    )
    row.update({key: info.get(key) for key in keys})
    reasons = list(notes)
    violations = []
    current = raw.get("output_current_a")
    if current is None:
        current = raw.get("operating_current_a")
    actual_current = current
    if (
        current is None and info.get("vin_v") and info.get("vout_v") is not None
        and info["vin_v"] > info["vout_v"]
    ):
        current = max(
            0.0, (row["power_w"] - info["vin_v"] * info["iq_a"]) / (info["vin_v"] - info["vout_v"])
        )
    row["estimated_iout_a"] = current if info.get("role") == "ldo" else None
    row["output_current_a"] = raw.get("output_current_a")
    row["operating_current_a"] = actual_current
    row["operating_voltage_v"] = raw.get("operating_voltage_v")
    row["resistance_ohm"] = raw.get("resistance_ohm")
    auto_thermal = _auto_thermal_fields(raw)
    explicit = row["model_kind"] == "2r" and not auto_thermal and all(
        raw.get(k) is not None for k in ("theta_jb_c_per_w", "theta_jc_c_per_w")
    )
    user_manual_fields: list[str] = []
    # A preview wattage is also serialized for computed sources. Only a direct
    # wattage edit makes that number user-entered.
    power_source = "circuit_derived" if actual_current is not None else raw.get("power_source") or "user_manual"
    if power_source in ("user_manual", "user"):
        user_manual_fields.append("dissipation_w")
        power_source = "user_manual"
    if not auto_thermal and raw.get("theta_jb_c_per_w") is not None:
        user_manual_fields.append("theta_jb_c_per_w")
    if not auto_thermal and raw.get("theta_jc_c_per_w") is not None:
        user_manual_fields.append("theta_jc_c_per_w")
    if not auto_thermal and raw.get("tj_max_c") is not None:
        user_manual_fields.append("tj_max_c")
    row["user_manual_fields"] = user_manual_fields
    row["power_source"] = power_source
    row["power_confirmed"] = raw.get(
        "power_confirmed", power_source in {"user_manual", "measured"} or actual_current is not None
    )
    row["power_basis"] = raw.get("power_basis")
    row["power_confidence"] = raw.get("power_confidence")
    if actual_current is not None:
        _, row["power_basis"] = _operating_loss(info, float(actual_current), raw)
        if info.get("current_model") == "load" and row["operating_voltage_v"] is None:
            row["operating_voltage_v"] = info.get("operating_voltage_v")
        if info.get("current_model") == "resistive" and row["resistance_ohm"] is None:
            row["resistance_ohm"] = info.get("resistance_ohm")
    row["thermal_source"] = (
        "user" if explicit else ("package_template" if row["model_kind"] == "2r" else "surface")
    )
    if row["model_kind"] == "2r" and not explicit:
        origins = [info.get(f + "_source") for f in ("theta_jb", "theta_jc")]
        if (
            all(src == "datasheet_catalog" for src in origins)
            and raw.get("package_family", info["family"]) == info["family"]
        ):
            row["thermal_source"] = "datasheet_catalog"
    evidence = raw.get("thermal_model_source") or ""
    if not isinstance(evidence, str) or len(evidence) > 512:
        raise ValueError("热模型来源须为 512 字以内的文本")
    row["thermal_model_source"] = evidence.strip() if explicit else None
    row["pad_heat_only"] = row["heat_source_kind"] == "pad_flux"
    if row["pad_heat_only"]:
        # V2: pad_heat_only MUST keep junction_temp_c and margin_c strictly null
        row.update(
            thermal_source="pad_flux",
            estimated_iout_a=None,
            junction_temp_c=None,
            margin_c=None,
            over_temp=False,
            network_topology="surface",
            case_top_temp_c=None,
            heat_to_epad_w=None,
            heat_to_leads_w=None,
            heat_to_balls_inner_w=None,
            heat_to_balls_outer_w=None,
            psi_jt_implied_c_per_w=None,
            psi_jb_implied_c_per_w=None,
            psi_jt_spec_c_per_w=None,
            psi_jb_spec_c_per_w=None,
        )
        # A prescribed pad heat flux does not determine a load current, but
        # the explicitly supplied operating current still has a rating.
        current = actual_current
        reasons.append("按实际接触焊盘面积分配规定入板功率，仅校核板温")
    elif row["heat_source_kind"] == "component_area":
        row["thermal_source"] = "component_area"
        if raw.get("use_package_model"):
            reasons.append("缺少可靠的 θJB、θJC，已按器件区域均匀入板计算板温")
    if row["is_passive"] and info.get("role") in _NON_SEMICONDUCTOR_ROLES:
        # V3: non-semiconductor passives/connectors NEVER emit junction_temp_c or tj_max_c
        row["junction_temp_c"] = None
        row["tj_max_c"] = None
        row["tj_operating_max_c"] = None
        row["tj_abs_max_c"] = None
        row["network_topology"] = "surface"
        for mn_key in (
            "case_top_temp_c",
            "heat_to_epad_w",
            "heat_to_leads_w",
            "heat_to_balls_inner_w",
            "heat_to_balls_outer_w",
            "psi_jt_implied_c_per_w",
            "psi_jb_implied_c_per_w",
            "psi_jt_spec_c_per_w",
            "psi_jb_spec_c_per_w",
        ):
            row[mn_key] = None
    # Five-dimensional independent status on trial device row
    base_status = dict(info.get("status") or {})
    if power_source == "user_manual":
        base_status["power_status"] = "user_manual"
    elif power_source in ("assumed_scenario", "assumed_scenario_only"):
        base_status["power_status"] = "assumed_scenario_only"
    elif power_source in {"datasheet_catalog", "datasheet_operating_point"}:
        base_status["power_status"] = "datasheet_operating_point"
    else:
        base_status["power_status"] = "circuit_derived"
    if explicit:
        base_status["thermal_model_status"] = "user_manual"
    elif row["pad_heat_only"]:
        if base_status.get("thermal_model_status") not in ("theta_ja_only_no_2r", "passive_body_model"):
            base_status["thermal_model_status"] = "pad_heat_only"
    elif row["thermal_source"] == "component_area":
        if base_status.get("thermal_model_status") not in ("theta_ja_only_no_2r", "passive_body_model"):
            base_status["thermal_model_status"] = "component_area"
    elif row["thermal_source"] == "datasheet_catalog":
        base_status["thermal_model_status"] = "manufacturer_verified"
    elif row["thermal_source"] == "package_template":
        base_status["thermal_model_status"] = "template_estimate"
    if "tj_max_c" in user_manual_fields:
        base_status["temp_limit_status"] = "user_manual"
    base_status.setdefault("identity_status", "footprint_only_unknown_mpn")
    base_status.setdefault("temp_limit_status", "unknown")
    base_status["verification_status"] = "sanity_checked"
    row["status"] = base_status
    if row["junction_temp_c"] is None:
        row["temperature_kind"] = "board_only"
    elif row["thermal_source"] == "datasheet_catalog" or (explicit and row["thermal_model_source"]):
        row["temperature_kind"] = "junction_2r"
    else:
        row["temperature_kind"] = "junction_estimate"
    if explicit and not row["thermal_model_source"]:
        reasons.append("手动热阻缺少标定依据")
    if row["thermal_source"] == "package_template":
        reasons.append("封装热阻含通用模板值")
        if info.get("theta_ja_datasheet") is not None:
            reasons.append("手册 θJA 仅供对照，不可推算本板 θJB、θJC 或签核结温")
    if not row["rating_source"] and not row["is_passive"]:
        reasons.append("型号额定值待确认")
    if row["junction_temp_c"] is None and info.get("theta_ja_datasheet") is not None:
        reasons.append("手册 θJA 不能推算本板结温，仅显示板温")
    if row["over_temp"]:
        violations.append("超过设定温限")
    for actual, key, label, unit in (
        (row["power_w"], "pd_max_w", "允许耗散功率", "W"),
        (current, "iout_max_a", "额定输出电流", "A"),
        (current, "iout_abs_max_a", "绝对最大输出电流", "A"),
        (row["junction_temp_c"], "tj_operating_max_c", "工作结温", "°C"),
        (row["junction_temp_c"], "tj_abs_max_c", "绝对最大结温", "°C"),
    ):
        if actual is not None and row[key] is not None and actual > row[key] + 1e-9:
            violations.append(f"超过{label} {row[key]:g} {unit}")
    cap = row["pd_max_w"]
    if info.get("vin_v") and row["iout_max_a"] is not None:
        electrical = (info["vin_v"] - info["vout_v"]) * row["iout_max_a"] + info["vin_v"] * info[
            "iq_a"
        ]
        cap = min(cap, electrical) if cap is not None else electrical
    if cap is not None and row["max_power_at_ambient_w"] is not None:
        row["max_power_at_ambient_w"] = min(cap, row["max_power_at_ambient_w"])
        for point in row["derating_curve"]:
            if point["max_power_w"] > cap:
                point["max_power_w"] = cap
                point["power_derating_pct"] = round(100 * min(1.0, cap / row["power_w"]), 2)
                if info["role"] == "ldo":
                    point["load_ratio_pct"] = point["power_derating_pct"]
    row.update(review_reasons=reasons, rating_violations=violations, mesh_delta_c=None)

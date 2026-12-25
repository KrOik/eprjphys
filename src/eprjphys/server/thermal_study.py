"""Read-only thermal trials on the same PCB lattice as the power studies."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.core.component_catalog import (
    ComponentSpecMatch,
    match_component_spec,
)
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    draft_power_intent_from_board,
)
from eprjphys.core.ir import copper_layer_z_mm
from eprjphys.core.net_classification import (
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)
from eprjphys.core.passive_fields import resistance as _parse_resistance_ohm
from eprjphys.core.thermal_packages import (
    get_package_template,
    list_package_templates,
    resolve_component_thermal_spec,
)
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ThermalLayerSpec,
    _detect_epad_pad,
    _extract_stackup_layer_thermal_k,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    default_thermal_material_props,
    extract_board_end_heat_sinks,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
)

_ESD_TOKEN_RE = re.compile(
    r"USBLC6|SRV05|PRTR5V0|TPD[246]E|RCLAMP|UCLAMP|PESD|ESD|TVS|SMBJ|SMAJ|SMCJ|SMF\d|NUP[24]|IP4220|SP050",
    re.I,
)
_LED_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])LED(?:\d{3,4}|$|[^A-Z0-9])|WS2812|SK6812|发光二极管",
    re.I,
)
_CONNECTOR_META_RE = re.compile(
    r"(?:^|[\s_./-])(?:HDR|PIN[-_ ]?HEADER|CONN|USB[-_ ]?[ABC23]?|TYPE-?C|MICRO-?USB|MINI-?USB|"
    r"RJ45|FPC|FFC|B2B|SMA-?K|MICRO-?SD|TF-?CARD|SIM|XT30|XT60|DC-?\d+|BARREL)(?:$|[\s_./\d-])|"
    r"排针|排母|方针|连接器|插座|接口|卡座",
    re.I,
)
_MECH_SWITCH_META_RE = re.compile(
    r"(?:^|[\s_./-])(?:SW-?SMD|SW-?TH|KEY-?SMD|TACT|PUSH[-_ ]?BUTTON|TEST-?POINT|FIDUCIAL|"
    r"CRYSTAL|XTAL|OSC-?SMD|HC-?49|ANTENNA|BUZZER|MOUNT|HOLDER)(?:$|[\s_./\d-])|"
    r"轻触开关|按键|拨码开关|测试点|晶振|无源晶振|有源晶振|蜂鸣器|天线",
    re.I,
)
_CAP_FP_RE = re.compile(
    r"^(?:C\d{4}|CAP[-_]|CASE-[ABCD]\b|CP[-_]|ECAP)",
    re.I,
)
_LDO_TOKEN_RE = re.compile(
    r"AMS1117|LM1117|LD1117|TLV1117|NCP1117|ME62\d\d|XC62\d\d|HT7[35]\d\d|LP5907|LP2985|"
    r"TLV7\d+|TPS7[A0-9]\d+|MIC5[25]\d\d|MCP17\d\d|RT9013|RT9193|AP2112|AP73\d\d|CJ62\d\d|SPX3819",
    re.I,
)
_DCDC_TOKEN_RE = re.compile(
    r"TPS5[46]\d+|TPS6[123]\d+|TPS82\d+|MP1584|MP[23489]\d{3}|LM25[79]6|SY8\d+|JW5\d+|"
    r"MT2492|MT3608|XL[1246]\d{3}|SC8701|ME3116|ETA[1238]\d{3}|TLV62\d+|LMR[123]\d{4}|"
    r"AOZ\d{4}|RT8\d{3}|BUCK|BOOST",
    re.I,
)
_LOAD_SWITCH_TOKEN_RE = re.compile(
    r"SY6280|MT9700|TPS20\d\d|TPS229\d+|AP255\d|AP228\d|FPF2\d+|RT974\d|CH217",
    re.I,
)
_MOSFET_TOKEN_RE = re.compile(
    r"AGM6014|AO34\d\d|AO44\d\d|SI23\d\d|BSS138|2N7002|DMG\d+|CSD\d+|IRF\w+|FDN\d+|NCE\d+",
    re.I,
)
_MCU_TOKEN_RE = re.compile(
    r"STM32|GD32|CH32|AT32|APM32|CW32|HC32|MM32|RP2040|RP2350|ESP32|ESP8266|NRF5[23]|"
    r"LPC\d+|ATSAM|MSP430|RK35|XC7|ZYNQ",
    re.I,
)
_PWR_DIODE_FP_RE = re.compile(
    r"SOD[-_]?12[38]|DO[-_]?214|SMA|SMB|SMC|TO[-_]?252|TO[-_]?263|TO[-_]?277|DO[-_]?201|DO[-_]?41",
    re.I,
)
_PWR_DIODE_VAL_RE = re.compile(
    r"SS[1-5][2-9]|B581[7-9]|1N581|1N582|1N400|1N540|SK[2-5][2-9]|MBR|SBR|SR[1-5]\d|PMEG\d+",
    re.I,
)
_SIG_DIODE_TOKEN_RE = re.compile(
    r"1N4148|1N4448|BAV99|BAV70|BAT54|BAS16|SOD[-_]?(?:323|523|723|923)|SC[-_]?70|SOT[-_]?(?:323|363|563)",
    re.I,
)
_LARGE_RES_PKG_RE = re.compile(
    r"(?:^|[^0-9])(?:1210|1812|2010|2512|2725|2728|3920|4527)(?:$|[^0-9])"
)
# Case-sensitive 'm' prefix for milliohm so '1MΩ' (mega-ohm) is NEVER misread as milliohm.
_MILLIOHM_LITERAL_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:\d+(?:\.\d+)?)\s*m(?:ohm|OHM|Ohm|R|\u03a9)(?:$|[^A-Za-z0-9])"
)
_SHUNT_KEYWORD_RE = re.compile(r"SHUNT|SENSE|ALLOY|康铜|锰铜|采样电阻|分流电阻", re.I)

_PASSIVE_ROLES: frozenset[str] = frozenset(
    {"shunt_resistor", "resistor", "capacitor", "inductor", "fuse", "led", "connector", "other"}
)
_CLOCKED_IC_ROLES: frozenset[str] = frozenset({"mcu", "ic"})
_ROLE_LABELS_ZH: dict[str, str] = {
    "ldo": "LDO 稳压器",
    "dcdc": "DC-DC 开关电源",
    "load_switch": "负载开关 / 理想二极管",
    "regulator": "电源管理 / 稳压",
    "motor_driver": "电机 / 栅极驱动",
    "mosfet": "功率 MOSFET",
    "power_diode": "功率二极管",
    "shunt_resistor": "采样 / 功率电阻",
    "mcu": "主控 MCU / SoC",
    "ic": "功能芯片",
    "esd_protection": "ESD / TVS 防护",
    "led": "指示灯 LED",
    "connector": "连接器 / 接口",
    "oscillator": "晶振 / 时钟",
    "capacitor": "电容",
    "inductor": "电感 / 磁珠",
    "fuse": "保险丝",
    "resistor": "电阻",
    "signal_diode": "信号二极管",
    "test_point": "测试点",
    "other": "其他器件",
}
_FIXED_VOUT_RE = re.compile(
    r"(?:[-_ /]|C|S|B|D|T)(1\.2|1\.5|1\.8|2\.5|2\.85|3\.0|3\.3|5\.0|9\.0|12|15|24|33|18|25|50)\b",
    re.I,
)
_CMOS_STATIC_POWER_FRACTION: float = 0.15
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


_HEX_UUID_RE = re.compile(r"^[0-9a-f]{32}$", re.I)


def _is_clean_text(val: Any) -> bool:
    s = str(val or "").strip()
    return bool(
        s
        and not s.startswith("={")
        and not _HEX_UUID_RE.fullmatch(s)
        and s.upper() not in {"NONE", "NULL", "-"}
    )


def _resolve_pinout_for_board(
    board,
    pinout: Any = None,
    source_path: str | Path | None = None,
) -> Any:
    """Return *pinout* if given, else lazily extract schematic pinout from a `.epro2` path."""
    if pinout is not None:
        return pinout
    cand_path = source_path or getattr(board, "source_path", None)
    if cand_path is None:
        bname = str(getattr(board, "name", "") or "").strip()
        if bname.lower().endswith(".epro2"):
            cand_path = bname
    if not cand_path:
        return None
    try:
        p = Path(cand_path)
        if not p.is_file() or p.suffix.lower() != ".epro2":
            return None
        from eprjphys.adapters.jlc_schematic import extract_project_pinout

        return extract_project_pinout(p)
    except Exception:
        return None


def _merge_pinout_into_components(board, pinout: Any) -> Any:
    """Return *board* with schematic MPN/value/description merged onto components lacking them."""
    if pinout is None or not getattr(pinout, "components", None):
        return board
    sch_by_ref = {cp.designator: cp for cp in pinout.components if getattr(cp, "designator", "")}
    if not sch_by_ref:
        return board
    updated = []
    changed = False
    for c in board.components:
        scp = sch_by_ref.get(c.refdes)
        if scp is None:
            updated.append(c)
            continue
        dev = scp.device if isinstance(getattr(scp, "device", None), Mapping) else {}
        merged_attrs = {**dev, **(c.attributes or {})}
        if _is_clean_text(getattr(scp, "symbol", "")) and "symbol" not in merged_attrs:
            merged_attrs["symbol"] = str(scp.symbol).strip()
        eff_val = c.value
        if not _is_clean_text(eff_val):
            for cand in (
                dev.get("model"),
                dev.get("title"),
                dev.get("value"),
                getattr(scp, "value", ""),
                getattr(scp, "symbol", ""),
                dev.get("part_name"),
            ):
                if _is_clean_text(cand):
                    eff_val = str(cand).strip()
                    break
        eff_fp = c.footprint_name
        if not _is_clean_text(eff_fp):
            for cand in (dev.get("package"), getattr(scp, "footprint", "")):
                if _is_clean_text(cand):
                    eff_fp = str(cand).strip()
                    break
        updated.append(
            replace(
                c,
                value=eff_val,
                footprint_name=eff_fp,
                attributes=merged_attrs,
            )
        )
        changed = True
    return replace(board, components=updated) if changed else board


def _effective_component_value(comp) -> str:
    """Resolve human-readable part model/value when `.epro2` leaves `value` empty or `={...}`."""
    raw = (comp.value or "").strip()
    if _is_clean_text(raw):
        return raw
    attrs = getattr(comp, "attributes", None) or {}
    for key in (
        "Manufacturer Part",
        "MPN",
        "model",
        "Model",
        "title",
        "part_name",
        "Value",
        "value",
        "商品名称",
    ):
        cand = str(attrs.get(key) or "").strip()
        if _is_clean_text(cand):
            return cand
    return ""


def _is_shunt_resistor(ref_u: str, value: str, footprint: str, extra_meta: str = "") -> bool:
    if re.match(r"^R[-_]?S(?:H(?:UNT)?|ENSE|NS)\d*$", ref_u):
        return True
    full_text = f"{value} {footprint} {extra_meta}".strip()
    ohm = _parse_resistance_ohm(value)
    if ohm is None and extra_meta:
        ohm = _parse_resistance_ohm(extra_meta)
    if ohm is not None:
        if ohm <= 0.0:
            return False  # 0-ohm jumper
        if ohm <= 0.5:
            return True
        if ohm <= 1.0 and (
            _LARGE_RES_PKG_RE.search(full_text) or _SHUNT_KEYWORD_RE.search(full_text)
        ):
            return True
        return False
    if _MILLIOHM_LITERAL_RE.search(full_text):
        return True
    if _SHUNT_KEYWORD_RE.search(full_text):
        return True
    return False


def _role_from_catalog_spec(
    spec: ComponentSpecMatch,
) -> tuple[str, bool, bool] | None:
    """Map a datasheet-catalog match to `(role, is_passive_protection, is_heat_candidate)`."""
    cat = spec.category
    topo = (spec.topology or "").lower()
    eid = spec.entry_id.lower()
    if cat == "esd_tvs":
        if eid.startswith("fuse_"):
            return ("fuse", False, False)
        return ("esd_protection", True, False)
    if cat in {"passive_inductor", "passive_ferrite"}:
        return ("inductor", False, False)
    if cat == "passive_mlcc":
        return ("capacitor", False, False)
    if cat == "clock_osc":
        return ("oscillator", False, False)
    if cat == "ldo":
        return ("ldo", False, True)
    if cat == "power_regulator":
        return ("dcdc", False, True)
    if cat == "load_switch":
        return ("load_switch", False, True)
    if cat == "charger_pmic":
        if topo == "linear_charger":
            return ("ldo", False, True)
        if topo in {"buck", "boost_charger", "switch_charger_boost"}:
            return ("dcdc", False, True)
        return ("regulator", False, True)
    if cat == "motor_gate_driver":
        return ("motor_driver", False, True)
    if cat == "diode_mosfet":
        if topo in {"nmos", "pmos", "dual_mos"}:
            return ("mosfet", False, True)
        return ("power_diode", False, True)
    if cat in {"mcu_soc", "fpga"}:
        return ("mcu", False, True)
    if cat == "rf_wireless":
        return ("mcu", False, True) if eid.startswith("mcu_") else ("ic", False, True)
    if cat in {
        "usb_pd",
        "eth_phy",
        "usb_bridge",
        "transceiver",
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "memory",
    }:
        return ("ic", False, True)
    return None


def _classify_component_role(
    ref: str,
    value: str,
    footprint: str,
    family: str | None,
    pad_count: int,
    extra_meta: str = "",
    *,
    spec_match: ComponentSpecMatch | None = None,
) -> tuple[str, bool, bool]:
    """Return `(role, is_passive_protection, is_heat_candidate)` without breaking existing keys."""
    ref_u = ref.strip().upper()
    meta = f"{value} {footprint} {extra_meta}".strip()
    if re.match(r"^(?:TVS|ESD)\d*$", ref_u) or _ESD_TOKEN_RE.search(meta):
        return ("esd_protection", True, False)
    if re.match(r"^(?:TP|FID|MH|MP)\d*$", ref_u):
        return ("test_point", False, False)
    if re.match(r"^(?:USB|J|CN|CON|P|H|HDR|JP|SWD|XT|FPC|DC)\d*$", ref_u):
        return ("connector", False, False)
    if re.match(r"^(?:X|Y|XTAL)\d+$", ref_u):
        return ("oscillator", False, False)
    if re.match(r"^C\d+$", ref_u) or (
        _CAP_FP_RE.search(footprint)
        and not _LDO_TOKEN_RE.search(meta)
        and not _DCDC_TOKEN_RE.search(meta)
    ):
        return ("capacitor", False, False)
    if re.match(r"^(?:L|FB)\d+$", ref_u):
        return ("inductor", False, False)
    if re.match(r"^F\d+$", ref_u):
        return ("fuse", False, False)
    if re.match(r"^(?:R\d+|R[-_]?S(?:H(?:UNT)?|ENSE|NS)\d*|R_[A-Z0-9_]+)$", ref_u):
        if _is_shunt_resistor(ref_u, value, footprint, extra_meta):
            return ("shunt_resistor", False, True)
        return ("resistor", False, False)
    if re.match(r"^(?:LED|DS)\d*$", ref_u) or _LED_TOKEN_RE.search(meta):
        return ("led", False, False)
    # Guard against EasyEDA schematics where headers/USB jacks/switches were auto-numbered `U*`.
    if _CONNECTOR_META_RE.search(footprint) or (
        _CONNECTOR_META_RE.search(meta)
        and family is None
        and spec_match is None
        and not (
            _MCU_TOKEN_RE.search(meta) or _LDO_TOKEN_RE.search(meta) or _DCDC_TOKEN_RE.search(meta)
        )
    ):
        return ("connector", False, False)
    if _MECH_SWITCH_META_RE.search(meta) and family is None and spec_match is None:
        return ("other", False, False)

    # Consult unified datasheet catalog before duplicated regex heuristics.
    spec = spec_match
    if spec is None:
        spec = match_component_spec(
            refdes=ref,
            mpn=value,
            value=value,
            footprint=footprint,
            description=extra_meta,
        )
    if spec is not None:
        mapped = _role_from_catalog_spec(spec)
        if mapped is not None:
            return mapped

    if re.match(r"^D\d+$", ref_u):
        if pad_count >= 4 or (
            family in {"SOT-23-5", "SOT-23-6"} or "SOT-143" in footprint.upper()
        ):
            return ("esd_protection", True, False)
        if _SIG_DIODE_TOKEN_RE.search(meta) and not _PWR_DIODE_VAL_RE.search(meta):
            return ("signal_diode", False, False)
        if _PWR_DIODE_FP_RE.search(footprint) or _PWR_DIODE_VAL_RE.search(meta):
            return ("power_diode", False, True)
        return ("signal_diode", False, False)
    if re.match(r"^LDO\d*$", ref_u) or _LDO_TOKEN_RE.search(meta):
        return ("ldo", False, True)
    if re.match(r"^(?:DC-?DC|BUCK|BOOST|PMU|PMIC)\d*$", ref_u) or _DCDC_TOKEN_RE.search(meta):
        return ("dcdc", False, True)
    if _LOAD_SWITCH_TOKEN_RE.search(meta):
        return ("load_switch", False, True)
    if re.match(r"^(?:Q|MOS|VT)\d+$", ref_u) or (
        _MOSFET_TOKEN_RE.search(meta) and re.match(r"^(?:U|IC|Q|MOS|VT)\d+$", ref_u)
    ):
        return ("mosfet", False, True)
    if re.match(r"^(?:VR|REG|VREG)\d+$", ref_u):
        return ("regulator", False, True)
    if re.match(r"^(?:U|IC|MCU)\d+$", ref_u):
        if (
            _MCU_TOKEN_RE.search(meta)
            or pad_count >= 28
            or (family and family.startswith(("LQFP", "BGA", "FBGA", "FCBGA")))
        ):
            return ("mcu", False, True)
        return ("ic", False, True)
    return ("other", False, False)


def _component_catalog_index(board) -> dict[str, dict]:
    pads_by_ref: dict[str, list] = {}
    ground_net_names = {n for n, info in board.nets.items() if info.is_ground}
    inductor_nets: set[str] = set()
    for p in board.pads:
        if p.refdes:
            pads_by_ref.setdefault(p.refdes, []).append(p)
        if p.net and is_ground_like_net(p.net):
            ground_net_names.add(p.net)
        if p.net and p.refdes and re.match(r"^L\d+$", p.refdes.strip(), re.I):
            inductor_nets.add(p.net)

    out_rail_re = re.compile(r"(?:^|[_/-])(?:V?OUT|LOAD|TARG\w*)(?:[_/+-]|$|\d)", re.I)
    out: dict[str, dict] = {}
    for c in board.components:
        if not c.refdes or c.dnp:
            continue
        footprint = c.footprint_name or c.footprint
        ref_pads = pads_by_ref.get(c.refdes, [])
        pad_count = len(ref_pads)
        epad = _detect_epad_pad(ref_pads, c) if ref_pads else None
        eff_value = _effective_component_value(c)
        extra_meta = " ".join(
            str(c.attributes.get(k) or "")
            for k in ("Description", "description", "title", "商品名称", "part_name")
            if c.attributes.get(k)
        )
        spec = match_component_spec(
            component=c,
            value=eff_value,
            description=extra_meta,
        )
        resolved = resolve_component_thermal_spec(
            footprint,
            pad_count=pad_count or None,
            spec_match=spec,
            has_large_center_pad=epad is not None,
        )
        family = resolved.package_family if resolved is not None else None
        role, is_protection, is_candidate = _classify_component_role(
            c.refdes, eff_value, footprint, family, pad_count, extra_meta, spec_match=spec
        )
        comp_nets = {p.net for p in ref_pads if p.net}
        has_gnd = bool(comp_nets & ground_net_names)
        live_nets = sorted(comp_nets - ground_net_names)

        # Shunt protection diode / TVS wired directly across a DC power rail and GND (with no
        # switching inductor on that net) is reverse-biased in steady state (0 W).
        if (
            role == "power_diode"
            and pad_count == 2
            and has_gnd
            and len(live_nets) == 1
            and live_nets[0] not in inductor_nets
            and is_power_or_supply_net(live_nets[0])
        ):
            role, is_protection, is_candidate = ("esd_protection", True, False)
        elif role == "ic" and not eff_value and spec is None and has_gnd:
            if (
                family in {"SOT-89", "SOT-223", "TO-252", "TO-263", "TO-220"}
                and len(live_nets) == 2
                and not (set(live_nets) & inductor_nets)
                and all(is_power_or_supply_net(n) for n in live_nets)
            ):
                v0 = guess_voltage_from_net_name(live_nets[0])
                v1 = guess_voltage_from_net_name(live_nets[1])
                if v0 and v1 and v0 > 0 and v1 > 0 and abs(v0 - v1) >= 0.3:
                    role = "ldo"
            elif family in {"SOT-23-5", "SOT-23-6"}:
                pwr_pairs = [
                    (n, guess_voltage_from_net_name(n))
                    for n in live_nets
                    if is_power_or_supply_net(n)
                ]
                pwr_pairs = [(n, v) for n, v in pwr_pairs if v is not None and v > 0]
                if (
                    len(pwr_pairs) == 2
                    and abs(pwr_pairs[0][1] - pwr_pairs[1][1]) <= 0.15
                    and sum(bool(out_rail_re.search(n)) for n, _ in pwr_pairs) == 1
                ):
                    role = "load_switch"

        out[c.refdes] = dict(
            ref=c.refdes,
            value=eff_value,
            layer=c.layer,
            footprint=footprint,
            family=family,
            role=role,
            role_label_zh=_ROLE_LABELS_ZH.get(role, role),
            is_passive_protection=is_protection,
            is_heat_candidate=is_candidate,
            theta_ja=(
                round(float(resolved.theta_ja_c_per_w), 2)
                if resolved is not None and resolved.theta_ja_c_per_w is not None
                else None
            ),
            theta_jb=(
                round(float(resolved.theta_jb_c_per_w), 2)
                if resolved is not None and resolved.theta_jb_c_per_w is not None
                else None
            ),
            theta_jc=(
                round(float(resolved.theta_jc_top_c_per_w), 2)
                if resolved is not None and resolved.theta_jc_top_c_per_w is not None
                else None
            ),
            tj_max_c=(
                round(float(resolved.tj_max_c), 1)
                if resolved is not None and resolved.tj_max_c is not None
                else None
            ),
            thermal_source=resolved.source if resolved is not None else "heuristic_default",
            thermal_basis=resolved.basis if resolved is not None else "",
            part_family=spec.canonical_name if spec is not None else None,
            datasheet_ref=spec.datasheet_ref if spec is not None else None,
            _spec=spec,
        )
    return out


def _estimate_fixed_vout_from_text(text: str) -> float | None:
    m = _FIXED_VOUT_RE.search(text or "")
    if not m:
        return None
    tok = m.group(1)
    if tok in {"18", "25", "33", "50"}:
        return float(tok) / 10.0
    try:
        val = float(tok)
        return val if 0.5 <= val <= 48.0 else None
    except ValueError:
        return None


def _estimate_board_dissipations(
    board,
    by_ref: dict[str, dict],
    draft_intent: PowerIntent | None,
) -> tuple[dict[str, float], dict[str, str], dict[str, str], dict[str, str]]:
    """Compute realistic per-device dissipation (W) & provenance for all boards."""
    diss_w: dict[str, float] = {}
    p_source: dict[str, str] = {}
    p_conf: dict[str, str] = {}
    p_basis: dict[str, str] = {}

    # 1. Start from power_draft inference when resolved.
    rail_volts: dict[str, float] = {}
    load_flow_by_net: dict[str, float] = {}
    reg_eff_by_ref: dict[str, float] = {}
    if draft_intent is not None:
        for rail in draft_intent.rails:
            if rail.nominal_voltage_v is not None and rail.nominal_voltage_v != 0:
                rail_volts[rail.net] = abs(float(rail.nominal_voltage_v))
            if rail.max_current_a is not None and rail.max_current_a > 0:
                load_flow_by_net[rail.net] = max(
                    load_flow_by_net.get(rail.net, 0.0), float(rail.max_current_a)
                )
        for reg in getattr(draft_intent, "regulators", ()) or ():
            eff = getattr(reg, "efficiency_pct", None)
            if isinstance(eff, (int, float)) and 20.0 <= eff <= 100.0:
                reg_eff_by_ref[reg.refdes] = float(eff)
        inf = (
            draft_intent.analysis.get("inference", {})
            if isinstance(draft_intent.analysis, dict)
            else {}
        )
        if isinstance(inf, dict):
            raw_diss = inf.get("device_dissipation_w") or {}
            raw_basis = inf.get("device_power_basis") or {}
            for ref, pw in raw_diss.items():
                if isinstance(pw, (int, float)) and math.isfinite(float(pw)) and float(pw) > 0.0:
                    diss_w[ref] = float(pw)
                    p_source[ref] = "power_tree_derived"
                    entry = by_ref.get(ref)
                    p_conf[ref] = "high" if (entry and entry.get("_spec") is not None) else "medium"
                    p_basis[ref] = str(raw_basis.get(ref) or "power_tree_derived")
            raw_lf = inf.get("load_flow_a") or {}
            if isinstance(raw_lf, dict):
                for rnet, flow in raw_lf.items():
                    if isinstance(flow, (int, float)) and flow > 0:
                        load_flow_by_net[rnet] = max(load_flow_by_net.get(rnet, 0.0), float(flow))
                    elif isinstance(flow, dict):
                        tot = sum(
                            float(v) for v in flow.values() if isinstance(v, (int, float)) and v > 0
                        )
                        if tot > 0:
                            load_flow_by_net[rnet] = max(load_flow_by_net.get(rnet, 0.0), tot)

    # 2. Build pad->net and inductor-bridge maps for direct rail/catalog physics fallback.
    pads_by_ref: dict[str, list] = {}
    inductor_other_nets: dict[str, set[str]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
        if pad.net and pad.net not in rail_volts and not is_ground_like_net(pad.net):
            vg = guess_voltage_from_net_name(pad.net)
            if vg is not None and vg != 0.0:
                rail_volts[pad.net] = abs(float(vg))
    for net in board.nets:
        if net not in rail_volts and not is_ground_like_net(net):
            vg = guess_voltage_from_net_name(net)
            if vg is not None and vg != 0.0:
                rail_volts[net] = abs(float(vg))

    for ref, ref_pads in pads_by_ref.items():
        if re.match(r"^(?:L|FB)\d+$", ref, re.I):
            lnets = {p.net for p in ref_pads if p.net and not is_ground_like_net(p.net)}
            if len(lnets) == 2:
                a, b = tuple(lnets)
                inductor_other_nets.setdefault(a, set()).add(b)
                inductor_other_nets.setdefault(b, set()).add(a)

    # Track per-rail downstream catalog current for regulator dissipation estimation.
    rail_catalog_load_a: dict[str, float] = {}

    # 3. Pass A: Active load ICs matched in component_catalog (datasheet i_typ_a / iq_operating_a).
    for ref, entry in by_ref.items():
        if not entry.get("is_heat_candidate"):
            continue
        spec: ComponentSpecMatch | None = entry.get("_spec")
        if spec is None or spec.category in {"ldo", "power_regulator", "load_switch"}:
            continue
        if spec.category == "charger_pmic" and spec.topology != "bms_protection":
            continue
        i_typ = spec.params.get("i_typ_a")
        i_key = "I_typ"
        if not isinstance(i_typ, (int, float)) or i_typ <= 0:
            i_typ = spec.params.get("iq_operating_a")
            i_key = "Iq"
        if not isinstance(i_typ, (int, float)) or i_typ <= 0:
            continue
        i_a = float(i_typ)

        # Find operating rail voltage from connected pads.
        connected_nets = {
            p.net for p in pads_by_ref.get(ref, ()) if p.net and not is_ground_like_net(p.net)
        }
        v_candidates: list[tuple[str, float]] = []
        for n in sorted(connected_nets):
            if n in rail_volts:
                v_candidates.append((n, rail_volts[n]))
        vr = spec.params.get("vin_range_v")
        chosen_net = ""
        chosen_v: float | None = None
        if v_candidates:
            if isinstance(vr, (list, tuple)) and len(vr) == 2:
                lo, hi = abs(float(vr[0])), abs(float(vr[1]))
                in_rng = [
                    (n, v)
                    for n, v in v_candidates
                    if min(lo, hi) * 0.85 <= v <= max(lo, hi) * 1.15
                ]
                if in_rng:
                    chosen_net, chosen_v = in_rng[0]
            if chosen_v is None:
                chosen_net, chosen_v = min(v_candidates, key=lambda kv: kv[1])
        elif isinstance(vr, (list, tuple)) and len(vr) == 2:
            lo, hi = abs(float(vr[0])), abs(float(vr[1]))
            if abs(hi - lo) <= 1.2 and 0.8 <= 0.5 * (lo + hi) <= 24.0:
                chosen_v = round(0.5 * (lo + hi), 2)

        if chosen_net:
            rail_catalog_load_a[chosen_net] = rail_catalog_load_a.get(chosen_net, 0.0) + i_a
        if ref in diss_w or chosen_v is None or chosen_v <= 0.0:
            continue
        pw = chosen_v * i_a
        if pw > 0.0:
            diss_w[ref] = pw
            p_source[ref] = "datasheet_catalog"
            p_conf[ref] = "high" if chosen_net else "medium"
            rail_txt = f"{chosen_net}={chosen_v:g}V" if chosen_net else f"VDD={chosen_v:g}V"
            p_basis[ref] = (
                f"{spec.canonical_name} ({spec.datasheet_ref}): "
                f"{rail_txt} × {i_key}={i_a * 1e3:.3g}mA"
            )

    # 4. Pass B: Regulators (LDO, Buck/Boost/Buck-Boost, Load Switch) using rail voltages + load.
    for ref, entry in by_ref.items():
        if not entry.get("is_heat_candidate"):
            continue
        role = entry.get("role")
        if role not in {"ldo", "dcdc", "load_switch", "regulator"}:
            continue
        # Allow true regulator physics to override a generic `load_power:` sink fallback.
        if ref in diss_w and not p_basis.get(ref, "").startswith("load_power"):
            continue
        spec = entry.get("_spec")
        connected_nets = {
            p.net for p in pads_by_ref.get(ref, ()) if p.net and not is_ground_like_net(p.net)
        }
        # Follow series power inductors (L*) to discover switcher output rails.
        expanded_nets = set(connected_nets)
        for n in list(connected_nets):
            expanded_nets.update(inductor_other_nets.get(n, ()))

        rail_pairs = sorted(
            [(n, rail_volts[n]) for n in expanded_nets if n in rail_volts and rail_volts[n] > 0.0],
            key=lambda kv: kv[1],
        )
        topo = (spec.topology or "").lower() if spec is not None else ""
        name = spec.canonical_name if spec is not None else (entry.get("value") or ref)
        cite = (
            f"{name} ({spec.datasheet_ref})" if (spec is not None and spec.datasheet_ref) else name
        )
        iq_a = (
            float(spec.params["iq_operating_a"])
            if (spec is not None and isinstance(spec.params.get("iq_operating_a"), (int, float)))
            else 0.0
        )

        if role == "ldo":
            vin_v: float | None = None
            vout_v: float | None = None
            vout_net = ""
            if len(rail_pairs) >= 2 and rail_pairs[-1][1] > rail_pairs[0][1] + 0.05:
                vout_net, vout_v = rail_pairs[0]
                vin_v = rail_pairs[-1][1]
            elif len(rail_pairs) == 1:
                fixed_v = _estimate_fixed_vout_from_text(entry.get("value", ""))
                if fixed_v is not None and rail_pairs[0][1] > fixed_v + 0.05:
                    vin_v = rail_pairs[0][1]
                    vout_v = fixed_v
            if vin_v is not None and vout_v is not None and vin_v > vout_v:
                i_out = (
                    load_flow_by_net.get(vout_net)
                    or rail_catalog_load_a.get(vout_net)
                    or 0.0
                )
                pw = (vin_v - vout_v) * i_out + vin_v * iq_a
                if pw > 0.0:
                    diss_w[ref] = pw
                    p_source[ref] = "power_tree_derived" if i_out > 0.0 else "datasheet_catalog"
                    p_conf[ref] = "medium" if i_out > 0.0 else "low"
                    p_basis[ref] = (
                        f"{cite} LDO: ({vin_v:g}V - {vout_v:g}V) × {i_out:.3g}A"
                        + (f" + {vin_v:g}V × {iq_a * 1e3:.3g}mA Iq" if iq_a > 0 else "")
                    )
        elif role == "dcdc":
            is_boost = "boost" in topo and "buck" not in topo
            vin_v = None
            vout_v = None
            vout_net = ""
            if len(rail_pairs) >= 2:
                if is_boost:
                    vin_v = rail_pairs[0][1]
                    vout_net, vout_v = rail_pairs[-1]
                else:
                    vout_net, vout_v = rail_pairs[0]
                    vin_v = rail_pairs[-1][1]
            elif len(rail_pairs) == 1:
                vout_net, vout_v = rail_pairs[0]
                vin_v = vout_v
            if vout_v is not None and vout_v > 0.0:
                i_out = (
                    load_flow_by_net.get(vout_net)
                    or rail_catalog_load_a.get(vout_net)
                    or 0.0
                )
                eta_pct = reg_eff_by_ref.get(
                    ref,
                    85.0 if is_boost else (80.0 if topo == "isolated" else 90.0),
                )
                pw = vout_v * i_out * (100.0 / eta_pct - 1.0) + (vin_v or vout_v) * iq_a
                if pw > 0.0:
                    diss_w[ref] = pw
                    p_source[ref] = "power_tree_derived" if i_out > 0.0 else "datasheet_catalog"
                    p_conf[ref] = "medium" if i_out > 0.0 else "low"
                    p_basis[ref] = (
                        f"{cite} {topo or 'buck'}: Pout={vout_v * i_out:.3g}W @ eta={eta_pct:g}%"
                        + (f" + Iq({iq_a * 1e3:.3g}mA)" if iq_a > 0 else "")
                    )
        elif role == "load_switch" and spec is not None:
            rds = spec.params.get("rds_on_mohm")
            if isinstance(rds, (int, float)) and rds > 0 and rail_pairs:
                i_out = max(
                    (
                        load_flow_by_net.get(n, 0.0) or rail_catalog_load_a.get(n, 0.0)
                        for n, _ in rail_pairs
                    ),
                    default=0.0,
                )
                if i_out > 0.0:
                    pw = (i_out**2) * (float(rds) * 1.0e-3)
                    diss_w[ref] = pw
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"
                    p_basis[ref] = f"{cite}: I^2 × Rds(on) ({i_out:.3g}A, {float(rds):g}mΩ)"

    return diss_w, p_source, p_conf, p_basis


def thermal_catalog(
    board,
    *,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    source_path: str | Path | None = None,
):
    """Use human-readable footprint names, schematic pinout MPNs, thermal specs & power estimates."""
    eff_pinout = _resolve_pinout_for_board(board, pinout=pinout, source_path=source_path)
    eff_board = _merge_pinout_into_components(board, eff_pinout)

    draft_intent: PowerIntent | None = intent
    if draft_intent is None and eff_board.pads and eff_board.components:
        try:
            draft_intent = draft_power_intent_from_board(eff_board, pinout=eff_pinout)
        except Exception:
            draft_intent = None

    by_ref = _component_catalog_index(eff_board)
    est_diss, est_source, est_conf, est_basis = _estimate_board_dissipations(
        eff_board, by_ref, draft_intent
    )
    components = []
    for c in eff_board.components:
        if not c.refdes or c.dnp or c.refdes not in by_ref:
            continue
        entry = {k: v for k, v in by_ref[c.refdes].items() if not k.startswith("_")}
        est_w = est_diss.get(c.refdes)
        if est_w is not None and math.isfinite(float(est_w)) and float(est_w) > 0.0:
            entry["estimated_dissipation_w"] = round(float(est_w), 6)
            entry["power_source"] = est_source.get(c.refdes, "power_tree_derived")
            entry["power_confidence"] = est_conf.get(c.refdes, "medium")
            entry["power_basis"] = est_basis.get(c.refdes, "")
        else:
            entry["estimated_dissipation_w"] = None
            entry["power_source"] = None
            entry["power_confidence"] = None
            entry["power_basis"] = None
        components.append(entry)
    packages = [
        dict(
            family=p.package_family,
            jb=p.theta_jb_c_per_w,
            jc=p.theta_jc_top_c_per_w,
            limit=p.default_tj_max_c,
        )
        for p in list_package_templates()
    ]
    return dict(components=components, packages=packages)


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
                load_pct = (
                    0.0 if p_ratio <= 0.10 else min(100.0, ((p_ratio - 0.10) / 0.90) * 100.0)
                )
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
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            if item.get(key) is not None:
                options[key] = _number(item[key], key, 0.001, 10000)
        power = _number(item.get("dissipation_w"), f"{ref} 功耗 (W)", 0, 100000)
        if not power:
            raise ValueError(f"请为 {ref} 填写大于 0 的功耗")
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


def thermal_trial(board, data, get_grid, dc=None):
    """Map trial devices without updating the stored intent or the IR analysis."""
    for flag in ("radiation", "copper", "vias", "board_end_cooling"):
        if not isinstance(data.get(flag, True), bool):
            raise ValueError(f"{flag} 必须为布尔值")
    ambient = _number(data.get("ambient_temp_c", 25), "室温 (°C)", -40, 150)
    pitch = _number(data.get("dx_mm", 0.5), "网格 (mm)", 0.05, 5)
    emissivity = _number(data.get("emissivity", 0.85), "发射率", 0.0, 1.0)
    mode = data.get("convection", "horizontal")
    if mode not in ("horizontal", "vertical", "forced"):
        raise ValueError("未知对流边界")
    speed = _number(data.get("airflow"), "风速 (m/s)", 0.01, 50) if mode == "forced" else None
    airflow_side = data.get("airflow_side", "both")
    if airflow_side not in ("both", "top", "bottom"):
        raise ValueError("吹风面仅支持 both / top / bottom")
    char_len_raw = data.get("airflow_char_length_mm")
    char_len_m = (
        _number(char_len_raw, "风道特征长度 (mm)", 1.0, 2000.0) * 1.0e-3
        if mode == "forced" and char_len_raw is not None
        else None
    )
    h_top_raw = data.get("h_conv_top_w_per_m2k")
    h_bot_raw = data.get("h_conv_bottom_w_per_m2k")
    h_top_override = (
        _number(h_top_raw, "顶面换热系数 (W/m²·K)", 1.0, 2000.0)
        if mode == "forced" and h_top_raw is not None
        else None
    )
    h_bot_override = (
        _number(h_bot_raw, "底面换热系数 (W/m²·K)", 1.0, 2000.0)
        if mode == "forced" and h_bot_raw is not None
        else None
    )
    materials = replace(
        default_thermal_material_props(),
        use_temp_dependent_convection=mode != "forced",
        small_board_convection=True,
        convection_orientation="vertical" if mode == "vertical" else "horizontal",
        convection_char_length_m=char_len_m,
        airflow_m_per_s=speed,
        airflow_side=airflow_side if mode == "forced" else "both",
        forced_h_conv_top_override_w_per_m2k=h_top_override,
        forced_h_conv_bottom_override_w_per_m2k=h_bot_override,
        include_radiation=data.get("radiation", True),
        emissivity=emissivity,
    ).with_coatings(board)
    devices = _devices(board, data.get("devices", []))
    if not devices and not dc:
        raise ValueError("请启用至少一个热源或打开焦耳热")
    sources = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=devices))
    if len(sources) != len(devices):
        raise ValueError("部分器件无法定位到 PCB，请重新识别")
    grid = get_grid(pitch)
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    # One-way coupling. The selected rail contributes real cell losses at ambient.
    ir = None
    if dc:
        ir = solve_dc_ir_from_board(
            board,
            **dc,
            temp_c=ambient,
            dx_mm=dx,
            dy_mm=dx,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    fill = (
        compute_board_thermal_copper_fill(board, layer_names, xx, yy, dx, dx)
        if data.get("copper", True)
        else None
    )
    z = copper_layer_z_mm(board)
    layer_k = _extract_stackup_layer_thermal_k(board, layer_names, materials)
    layers = [
        ThermalLayerSpec(
            s.name,
            s.thickness_m,
            fill[i] if fill is not None else 0.0,
            z[s.name],
            k_cu_w_per_mk=layer_k.get(s.name, (None, None, None))[0],
            k_diel_xy_w_per_mk=layer_k.get(s.name, (None, None, None))[1],
            k_diel_z_w_per_mk=layer_k.get(s.name, (None, None, None))[2],
        )
        for i, s in enumerate(cu_layers)
    ]
    board_area_frac, edge_perim_m = compute_board_outline_and_edge(board, xx, yy, dx, dx)
    thermal_vias = extract_board_thermal_vias(board) if data.get("vias", True) else ()
    board_sinks = extract_board_end_heat_sinks(board) if data.get("board_end_cooling", True) else ()
    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=xx,
        y_coords_mm=yy,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=ambient,
        materials=materials,
        default_board_thickness_mm=_board_thickness_mm(board),
        thermal_vias=thermal_vias,
        heat_sources=sources,
        max_grid_cells=grid.max_grid_cells,
        board_area_fraction=board_area_frac,
        edge_perimeter_m=edge_perim_m if data.get("board_end_cooling", True) else None,
        board_sinks=board_sinks,
    )
    result = model.solve_with_joule(
        joule_power_map_w=ir.joule_power_map_w if ir else None,
        rad_tol_c=5.0e-4,
        rad_max_iter=32,
    )
    if not np.isfinite(result.temperature_c).all():
        raise ValueError("温度场无效，请核对边界和功耗")
    self_rth_map = model.compute_device_self_rth_c_per_w()
    comp_meta_by_ref = _component_catalog_index(board)
    source_map = {s.name: s for s in sources}
    rows = []
    for device in result.device_results:
        source = source_map[device.refdes]
        c_info = comp_meta_by_ref.get(device.refdes, {})
        role = c_info.get("role", "ic")
        is_passive = role in _PASSIVE_ROLES
        row = asdict(device)
        row.update(
            role=role,
            is_passive=is_passive,
            theta_jb=source.theta_jb_c_per_w,
            theta_jc=source.theta_jc_c_per_w,
            region=list(source.region),
        )
        # Without either a junction network or theta-JA, only Tb is known; preserve explicit
        # surface thermal limit margin when tj_max_c was explicitly configured.
        if device.model_kind == "surface" and not source.theta_ja_c_per_w:
            if source.tj_max_c is not None:
                row.update(
                    junction_temp_c=None,
                    margin_c=float(source.tj_max_c - device.board_temp_c),
                    over_temp=bool(device.board_temp_c > source.tj_max_c),
                )
            else:
                row.update(junction_temp_c=None, margin_c=None, over_temp=None)
        eval_temp_c = (
            float(row["junction_temp_c"])
            if row["junction_temp_c"] is not None
            else float(device.board_temp_c)
        )
        row.update(
            _build_device_derating(
                role=role,
                power_w=float(device.power_w),
                ambient_c=ambient,
                eval_temp_c=eval_temp_c,
                tj_max_c=source.tj_max_c,
                theta_self_c_per_w=self_rth_map.get(device.refdes, 1.0),
            )
        )
        rows.append(row)
    if len(rows) != len(devices):
        raise ValueError("热源未覆盖网格，请检查器件位置或使用更细的网格")

    # Separate active semiconductor Tj margins from passive thermal limits so passive ratings
    # never mask IC junction margins (and vice versa).
    junc_rows = [r for r in rows if r["junction_temp_c"] is not None]
    margin_rows = [r for r in rows if r["margin_c"] is not None]
    ic_margin_rows = [r for r in margin_rows if not r["is_passive"]]
    passive_margin_rows = [r for r in margin_rows if r["is_passive"]]

    max_junc_c = max((float(r["junction_temp_c"]) for r in junc_rows), default=None)
    worst_all = min(margin_rows, key=lambda r: float(r["margin_c"]), default=None)
    worst_ic = min(ic_margin_rows, key=lambda r: float(r["margin_c"]), default=None)
    worst_passive = min(passive_margin_rows, key=lambda r: float(r["margin_c"]), default=None)

    if np.any(board_area_frac > 0.0):
        min_temp_c = float(result.temperature_c[:, board_area_frac > 0.0].min())
    else:
        min_temp_c = float(result.temperature_c.min())

    device_power_w = math.fsum(s.power_w for s in sources)
    joule_power_w = float(ir.joule_power_map_w.sum()) if ir else 0.0

    # Bound transport independently of the solve. Only the exposed faces are displayed.
    fields = []
    for i in sorted({0, len(layers) - 1}):
        temp = result.temperature_c[i]
        fields.append(dict(layer=layers[i].name, temp_c=np.round(temp.ravel(), 4).tolist()))
    return dict(
        devices=rows,
        fields=fields,
        nx=len(xx),
        ny=len(yy),
        dx_mm=dx,
        origin_mm=[float(xx[0] - dx / 2), float(yy[0] - dx / 2)],
        peak_temp_c=result.peak_temp_c,
        min_temp_c=min_temp_c,
        max_junction_temp_c=max_junc_c,
        lowest_tj_margin_c=(
            float(worst_ic["margin_c"])
            if worst_ic is not None
            else (float(worst_all["margin_c"]) if worst_all is not None else None)
        ),
        lowest_tj_margin_refdes=(
            worst_ic["refdes"]
            if worst_ic is not None
            else (worst_all["refdes"] if worst_all is not None else None)
        ),
        lowest_ic_tj_margin_c=float(worst_ic["margin_c"]) if worst_ic is not None else None,
        lowest_ic_tj_margin_refdes=worst_ic["refdes"] if worst_ic is not None else None,
        lowest_passive_margin_c=(
            float(worst_passive["margin_c"]) if worst_passive is not None else None
        ),
        lowest_passive_margin_refdes=(
            worst_passive["refdes"] if worst_passive is not None else None
        ),
        device_power_w=device_power_w,
        joule_power_w=joule_power_w,
        total_thermal_power_w=device_power_w + joule_power_w,
        drop_mv=1000 * ir.max_ir_drop_v if ir else None,
        boundary_converged=result.boundary_converged,
        ambient_heat_w=result.ambient_heat_w,
        edge_heat_w=result.edge_heat_w,
        board_sink_heat_w=result.board_sink_heat_w,
        top_package_heat_w=result.top_package_heat_w,
        heat_balance_error_w=result.heat_balance_error_w,
        h_conv_top_w_per_m2k=round(result.mean_h_conv_top_w_per_m2k, 2),
        h_conv_bottom_w_per_m2k=round(result.mean_h_conv_bottom_w_per_m2k, 2),
    )

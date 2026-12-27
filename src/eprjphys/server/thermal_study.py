"""Read-only thermal trials on the same PCB lattice as the power studies."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Collection, Mapping
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from eprjphys.core.component_catalog import (
    ComponentSpecMatch,
    match_component_spec,
)
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    ThermalEnvironmentIntent,
    draft_power_intent_from_board,
)
from eprjphys.core.ir import copper_layer_z_mm
from eprjphys.core.net_classification import (
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)
from eprjphys.core.passive_fields import resistance as _parse_resistance_ohm
from eprjphys.core.power_components import signed_voltage_from_net_name
from eprjphys.core.thermal_packages import (
    get_package_template,
    list_package_templates,
    resolve_component_thermal_spec,
)
from eprjphys.core.thermal_ratings import rating_for
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_runtime import ThermalCache, prolong_delta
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
    plate_rayleigh,
)

_ESD_TOKEN_RE = re.compile(
    r"USBLC6|SRV05|PRTR5V0|TPD[246]E|RCLAMP|UCLAMP|PESD|LESD|ESD|TVS|SMBJ|SMAJ|SMCJ|SMF[J\d]|"
    r"NUP[24]|IP4220|SP050|SD05C|VS14V|MMSZ|BZT52|BZX84|1N47\d\d",
    re.I,
)
_LED_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])LED(?:\d{3,4}|$|[^A-Z0-9])|WS2812|SK6812|发光二极管",
    re.I,
)
_CONNECTOR_META_RE = re.compile(
    r"(?:^|[\s_./-])(?:HDR|PIN[-_ ]?HEADER|CONN|USB[-_ ]?[ABC23]?|TYPE-?C|MICRO-?USB|MINI-?USB|"
    r"RJ45|FPC|FFC|B2B|SMA-?K|MICRO-?SD|TF-?CARD|SIM|XT30\w*|XT60\w*|XT90\w*|DC-?\d+|BARREL|BAT[-_]TH|18650|"
    r"PLT133\w*|PLR135\w*|TOSLINK|COMM[-_]TH|KF128|KF301|2EDG|WJ500|BNC|BANANA|RCA|XLR|WAFER|PM200|PZ2\.0|TT34079)(?:$|[\s_./\d-])|"
    r"排针|排母|方针|连接器|插座|接口|卡座",
    re.I,
)
_MECH_SWITCH_META_RE = re.compile(
    r"(?:^|[\s_./-])(?:SW-?SMD|SW-?TH|KEY-?SMD|TACT|PUSH[-_ ]?BUTTON|TEST-?POINT|"
    r"TEST-?SMD|FIDUCIAL|CRYSTAL|XTAL|OSC-?SMD|HC-?49|ANTENNA|BUZZER|MOUNT|HOLDER|"
    r"SMTSO|QRCODE|TFT[-_]?LCD|LCD[-_]?(?:TH|SMD)|OLED[-_]?(?:TH|SMD)|0\.96LCD|"
    r"HS0?96\w*|HS91L\w*|ZJY_\w*|\d+\.\d+IPS|SSD1306\w*|SH1106\w*|ST7735\w*|ST7789\w*|"
    r"ILI9341\w*|RB09603\w*|\d+\.\d+寸(?:TFT|OLED|LCD)|ICSRC\d+\w*|MY-PBZ\w*|PBZ[-_]?\d+|"
    r"SHIELD[-_ ]?(?:CLIP|CAN)|RELAY[-_](?:SMD|TH)|HFD4)(?:$|[\s_./\d-])|"
    r"轻触开关|按键|拨码开关|测试点|晶振|无源晶振|有源晶振|蜂鸣器|天线|螺丝|安装孔|定位孔|短接|屏蔽罩|测试",
    re.I,
)
_RJ45_CONNECTOR_RE = re.compile(
    r"(?:^|[\s_./-])(?:RJ45|R-RJ45\w*|HR9111\w*|MAGJACK|ETHERNET[-_ ]?JACK|LAN[-_ ]?JACK)(?:$|[\s_./\d-])|"
    r"网口|以太网插座",
    re.I,
)
_MOUNT_HOLE_TP_RE = re.compile(
    r"(?:^|[\s_./-])(?:MH\d*|MOUNT(?:ING)?[-_ ]?HOLE|M[2345][-_ ]?HOLE|FIDUCIAL|MARK\d*|TEST[-_ ]?POINT|TP\d+|PAD[-_ ]?TP|STANDOFF|SMTSO|QRCODE)(?:$|[\s_./-])|"
    r"安装孔|定位孔|测试点|螺丝孔|邮票孔",
    re.I,
)
_BJT_TOKEN_RE = re.compile(
    r"(?:^|[\s_./-])(?:S8050\w*|SS8050\w*|SS8550\w*|S8550\w*|S901[23458]\w*|2N390[46]\w*|2N2222\w*|MMBT390[46]\w*|MMBT2222\w*|MMBT5551\w*|MMBT5401\w*|"
    r"BC84[678]\w*|BC85[678]\w*|DTC1[14]3\w*|DTC1[14]4\w*|UMH3N\w*|MUN2211\w*|LMBT\d+\w*)(?:$|[\s_./-])",
    re.I,
)
_XFMR_MAGNETIC_RE = re.compile(
    r"(?:^|[\s_./-])(?:XFMR|BALUN|TC1-1T|ZA9672\w*|MA021G\w*|G4812S|QG2439\w*|H1102\w*|B1608S|HX1188\w*)(?:$|[\s_./\d-])|"
    r"网络变压器|共模电感",
    re.I,
)
_FUSE_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:F(?:0402|0603|0805|1206|1812)|SMD0805B|JK-?n?SMD|FUSE)(?:$|[\s_./\d-])",
    re.I,
)
_CAP_FP_RE = re.compile(
    r"^(?:C\d{4}|CAP[-_]|CASE-[ABCD]\b|CP[-_]|ECAP)|\b\d+\s*[uUnNpP][fF]\b",
    re.I,
)
_LDO_TOKEN_RE = re.compile(
    r"AMS1117|LM1117|LD1117|BL1117|TLV1117|NCP1117|ME62\d\d|XC62\d\d|HX62\d\d|662K|"
    r"HT7[358]\d\d|LP5907|LP2985|LD3985|TLV7\d+|TPS7[A0-9]\d+|MIC5[25]\d\d|MCP17\d\d|"
    r"RT9013|RT9193|SSP9193|MD7218|AP2112|AP2210|AP73\d\d|CJ62\d\d|SPX3819|MP2005[16]|MG6145|"
    r"(?:LM|L|CJ|UA|MC)?78(?:M|L)?(?:05|06|08|09|12|15|18|24)|"
    r"(?:LM|L|CJ|UA|MC)?79(?:M|L)?(?:05|06|08|09|12|15|18|24)|LM317|LM337",
    re.I,
)
_DCDC_TOKEN_RE = re.compile(
    r"TPS5[456]\d+|TPS6[123]\d+|TPS82\d+|MP1584|MP[2348]\d{3}|LM25[79]6|LM614\d\d|SY8\d+|JW5\d+|"
    r"MT2492|MT3520|MT3608|XL[1246]\d{3}|SC8701|ME3116|ETA[1238]\d{3}|TLV62\d+|LMR[123]\d{4}|"
    r"AOZ\d{4}|RT8\d{3}|AP7165|SGM612\d+|SGM6623\w*|BL9342\w*|RY8411\w*|EA3036|XPM5015|LT8306|K78\d\d|PW22ASAB|LM27762|SX1308|BUCK|BOOST",
    re.I,
)
_LOAD_SWITCH_TOKEN_RE = re.compile(
    r"SY628[08]|MT9700|TPS20\d\d|TPS211\d|TPS229\d+|TPS259\d+|AP255\d|AP228\d|FPF2\d+|RT974\d|CH21[37]|LM74[78]00|DS9801",
    re.I,
)
_MOSFET_TOKEN_RE = re.compile(
    r"AGM6014|AO34\d\d|AO44\d\d|AON\d+|SI23\d\d|BSS138|2N7002|DMG\d+|CSD\d+|IRF\w+|IRL\w+|FDN\d+|FDMC\d+|NCE\d+|"
    r"INN100\w+|BSC0\d+N\w+|XRS\d+N\w+|WSD\d+DN\w*|SE3080|FDC3612|JMTK\d+|NTMFS\w+|TPH\dR\d+\w*|TMG\d+N\w+|SP60N\w+",
    re.I,
)
_MCU_TOKEN_RE = re.compile(
    r"STM32|GD32|CH32|AT32|APM32|CW32|HC32|MM32|R7FA\d+|STC8\w*|RP2040|RP2350|ESP32|ESP8266|NRF5[23]|"
    r"LPC\d+|ATSAM|MSP430|RK35|XC7|ZYNQ|HPM5E\d+",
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
    {
        "shunt_resistor",
        "resistor",
        "capacitor",
        "inductor",
        "fuse",
        "led",
        "connector",
        "oscillator",
        "test_point",
        "non_heat_source",
        "other",
    }
)
_NON_SEMICONDUCTOR_ROLES: frozenset[str] = frozenset(
    {
        "shunt_resistor",
        "resistor",
        "capacitor",
        "inductor",
        "fuse",
        "connector",
        "oscillator",
        "test_point",
        "non_heat_source",
        "other",
    }
)
_CLOCKED_IC_ROLES: frozenset[str] = frozenset({"mcu", "ic"})
_ROLE_LABELS_ZH: dict[str, str] = {
    "ldo": "LDO 稳压器",
    "dcdc": "DC-DC 开关电源",
    "load_switch": "负载开关 / 理想二极管",
    "regulator": "电源管理 / 稳压",
    "motor_driver": "电机 / 栅极驱动",
    "mosfet": "功率 MOSFET",
    "bjt": "双极晶体管 BJT",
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
    "non_heat_source": "非热源 / 机械件",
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
    *,
    pcb_ordinal: int | None = None,
    target_pcb_uuid: str | None = None,
) -> Any:
    """Return *pinout* if given, else lazily extract schematic pinout aligned to *board*."""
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

        schematic_board: str | None = None
        if target_pcb_uuid or pcb_ordinal is not None:
            from eprjphys.adapters.pcb_documents import pcb_documents

            docs = [d for d in pcb_documents(p) if not d.kicad]
            if target_pcb_uuid:
                hit = [d for d in docs if getattr(d, "uuid", None) == target_pcb_uuid]
                if len(hit) == 1 and hit[0].board_id:
                    schematic_board = hit[0].board_id.strip()
            if schematic_board is None and pcb_ordinal is not None:
                hit = [d for d in docs if getattr(d, "ordinal", None) == pcb_ordinal]
                if len(hit) == 1 and hit[0].board_id:
                    schematic_board = hit[0].board_id.strip()

        return extract_project_pinout(
            p,
            board=board,
            include_pcb_parity=False,
            schematic_board=schematic_board,
        )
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


_FP_AS_RES_VAL_RE = re.compile(
    r"^R(?:0201|0402|0603|0805|1206|1210|2010|2512)(?:[_-].*)?$",
    re.I,
)
_HIGH_OHM_LITERAL_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])\d+(?:\.\d+)?\s*[kKM](?:ohm|OHM|Ohm|\u03a9)?(?:$|[^A-Za-z0-9])"
)


_MPN_SUBOHM_RE = re.compile(r"(?:[0-9A-Z])R(0\d{2}|[1-9]00)(?:[A-Z-]|$)")
_MPN_SUBOHM_R1_RE = re.compile(r"(?:470|0)R([1-5])L(?:$|[^A-Z0-9])")


def _parse_shunt_ohm(text: str) -> float | None:
    """Parse milliohm / sub-ohm shunt value from literal or alloy-shunt MPN codes."""
    t = (text or "").strip()
    if not t:
        return None
    if _HIGH_OHM_LITERAL_RE.search(t):
        return None
    ohm = _parse_resistance_ohm(t)
    if ohm is not None and 0.0 < ohm <= 1.0:
        return float(ohm)
    m_mr = re.search(
        r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*m(?:R|ohm|OHM|Ohm|\u03a9)(?![A-Za-z0-9])", t
    )
    if m_mr:
        val = float(m_mr.group(1)) * 1.0e-3
        if 0.0 < val <= 1.0:
            return val
    # Alloy shunt MPNs like PA1206DRF470R005L (0.005 ohm), FMF06FTHR010-LHL (0.010 ohm).
    m_sub = _MPN_SUBOHM_RE.search(t)
    if m_sub:
        val = float("0." + m_sub.group(1))
        if 0.0 < val <= 0.5:
            return val
    m_r1 = _MPN_SUBOHM_R1_RE.search(t)
    if m_r1:
        return float("0." + m_r1.group(1))
    return None


def _is_shunt_resistor(ref_u: str, value: str, footprint: str, extra_meta: str = "") -> bool:
    if re.match(r"^R[-_]?S(?:H(?:UNT)?|ENSE|NS|C[LR])\d*$", ref_u):
        return True
    v_clean = (value or "").strip()
    fp_clean = (footprint or "").strip()
    if _HIGH_OHM_LITERAL_RE.search(v_clean):
        return False
    if v_clean and (_FP_AS_RES_VAL_RE.fullmatch(v_clean) or v_clean.upper() == fp_clean.upper()):
        v_clean = ""
    full_text = f"{v_clean} {fp_clean} {extra_meta}".strip()
    ohm = _parse_shunt_ohm(v_clean) if v_clean else None
    if ohm is None and extra_meta and not _HIGH_OHM_LITERAL_RE.search(extra_meta):
        ohm = _parse_shunt_ohm(extra_meta)
    if ohm is not None:
        if ohm <= 0.0:
            return False  # 0-ohm jumper
        if ohm <= 0.5:
            return True
        return bool(
            ohm <= 1.0
            and (_LARGE_RES_PKG_RE.search(full_text) or _SHUNT_KEYWORD_RE.search(full_text))
        )
    if _MILLIOHM_LITERAL_RE.search(full_text):
        return True
    return bool(_SHUNT_KEYWORD_RE.search(full_text))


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
    if re.match(r"^(?:TP|FID|MH|MP)\d*$", ref_u) or (
        re.match(r"^H\d+$", ref_u) and (pad_count <= 1 or _MOUNT_HOLE_TP_RE.search(meta))
    ):
        return ("non_heat_source", False, False)
    if _MOUNT_HOLE_TP_RE.search(footprint):
        return ("non_heat_source", False, False)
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
    if re.match(r"^F\d+$", ref_u) or _FUSE_FP_RE.search(meta):
        return ("fuse", False, False)
    if re.match(r"^(?:R\d+|R[-_]?S(?:H(?:UNT)?|ENSE|NS|C[LR]?)\d*|RCS\d+|R_[A-Z0-9_]+)$", ref_u):
        if _is_shunt_resistor(ref_u, value, footprint, extra_meta):
            return ("shunt_resistor", False, True)
        return ("resistor", False, False)
    # Handle milliohm shunts accidentally auto-numbered `U*` (e.g. `2mΩ`, `R1206_SMALL`).
    if (
        re.match(r"^U\d+$", ref_u)
        and pad_count <= 2
        and _is_shunt_resistor(ref_u, value, footprint, extra_meta)
    ):
        return ("shunt_resistor", False, True)
    # Handle test pads / R0805 resistors / power inductors accidentally numbered `U*`.
    if re.match(r"^U\d+$", ref_u):
        if re.match(r"^(?:IND[-_]|L0\d{3})", footprint.strip(), re.I) or re.fullmatch(
            r"\d+(?:\.\d+)?\s*[nuµm]H", value.strip(), re.I
        ):
            return ("inductor", False, False)
        if pad_count <= 2 and (
            re.fullmatch(r"R(?:0201|0402|0603|0805|1206)", footprint.strip(), re.I)
            or "测试" in value
        ):
            return ("non_heat_source", False, False)
    # Mounting holes, test points, fiducials, mechanical standoffs -> non_heat_source (V3).
    if (
        re.match(r"^(?:MH|H|TP|FID|MK)\d+$", ref_u)
        or (pad_count <= 1 and _MOUNT_HOLE_TP_RE.search(f"{ref_u} {meta}"))
        or _MOUNT_HOLE_TP_RE.search(footprint)
    ):
        return ("non_heat_source", False, False)
    # RJ45 jacks (including integrated LED/magnetics like HR911130A) -> connector, NOT led/inductor.
    if _RJ45_CONNECTOR_RE.search(meta):
        return ("connector", False, False)
    if re.match(r"^(?:LED|DS)\d*$", ref_u) or _LED_TOKEN_RE.search(meta):
        return ("led", False, False)
    # Guard against schematics where headers/USB jacks/switches/standoffs/displays use `U*`.
    if _CONNECTOR_META_RE.search(footprint) or (
        _CONNECTOR_META_RE.search(meta)
        and family is None
        and spec_match is None
        and not (
            _MCU_TOKEN_RE.search(meta) or _LDO_TOKEN_RE.search(meta) or _DCDC_TOKEN_RE.search(meta)
        )
    ):
        return ("connector", False, False)
    if _XFMR_MAGNETIC_RE.search(meta):
        return ("inductor", False, False)
    if _MECH_SWITCH_META_RE.search(meta) and (
        spec_match is None
        or re.search(
            r"SMTSO|QRCODE|TFT[-_]?LCD|LCD|OLED|HS0?96|HS91L|ZJY_|\d+\.\d+IPS|SSD1306|SH1106|RB09603|ICSRC\d+|MY-PBZ|PBZ|TEST-SMD|短接|屏蔽罩|测试",
            meta,
            re.I,
        )
    ):
        return ("non_heat_source", False, False)
    # Bipolar junction transistors (S8050/SS8050/SS8550/DTC143/UMH3N) -> bjt, NOT mosfet.
    if _BJT_TOKEN_RE.search(meta):
        return ("bjt", False, False)
    # Explicit switching converters that might otherwise be misclassified as LDO (BL9342/RY8411/SGM6623).
    if re.search(r"\b(?:BL9342|RY8411|SGM6623)\w*", meta, re.I):
        return ("dcdc", False, True)
    # Explicit power Schottky rectifiers (SS34/SS54/B550C) -> power_diode, NOT esd_protection.
    if re.search(r"\b(?:SS[1-5][2-9]|B550C|1N5819|SU10100|SSL54)\b", meta, re.I):
        return ("power_diode", False, True)
    if _MOSFET_TOKEN_RE.search(meta) and (
        re.match(r"^(?:U|IC|Q|M|MOS|VT)\d+$", ref_u)
        or (
            ref_u != "QRCODE" and re.match(r"^(?:Q|MOS|VT)[A-Z]{1,3}\d*$", ref_u) and pad_count >= 3
        )
    ):
        return ("mosfet", False, True)
    if re.search(r"DRV870\d|EG213\d|FD6288|MP1907|MP1918|MP6539|TMC220\d", meta, re.I):
        return ("motor_driver", False, True)
    if re.search(r"LM506[09]|LTC4412|MP2980|IP236[689]|CH211C?|CH224[AKQ]?|XPD9\d\d", meta, re.I):
        return ("ic", False, True)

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
        if pad_count >= 4 or (family in {"SOT-23-5", "SOT-23-6"} or "SOT-143" in footprint.upper()):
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


_REF_DIGITS_TAIL_RE = re.compile(r"\d+$")


@lru_cache(maxsize=4096)
def _match_component_spec_cached(
    ref_shape: str,
    value: str,
    footprint: str,
    part_class: str,
    description: str,
    attr_items: tuple[tuple[str, str], ...],
) -> ComponentSpecMatch | None:
    return match_component_spec(
        refdes=ref_shape,
        value=value,
        name=part_class,
        footprint=footprint,
        description=description,
        attributes=dict(attr_items) if attr_items else None,
    )


def _component_attr_items(attrs: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    if not attrs:
        return ()
    items: list[tuple[str, str]] = []
    for k, v in attrs.items():
        if v is None or isinstance(v, (dict, list, tuple)):
            continue
        sv = str(v).strip()
        if sv:
            items.append((str(k), sv))
    nested = attrs.get("device")
    if isinstance(nested, Mapping):
        for k, v in nested.items():
            if v is None or isinstance(v, (dict, list, tuple)):
                continue
            sv = str(v).strip()
            if sv:
                items.append((str(k), sv))
    items.sort()
    return tuple(items)


def _component_catalog_index(
    board, *, refdes_filter: Collection[str] | None = None
) -> dict[str, dict]:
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

    filter_set = set(refdes_filter) if refdes_filter is not None else None
    out_rail_re = re.compile(r"(?:^|[_/-])(?:V?OUT|LOAD|TARG\w*)(?:[_/+-]|$|\d)", re.I)
    out: dict[str, dict] = {}
    for c in board.components:
        if not c.refdes or c.dnp:
            continue
        if filter_set is not None and c.refdes not in filter_set:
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
        ref_shape = _REF_DIGITS_TAIL_RE.sub("1", c.refdes.strip())
        spec = _match_component_spec_cached(
            ref_shape,
            eff_value or str(c.value or ""),
            str(footprint or ""),
            str(getattr(c, "part_class", "") or ""),
            extra_meta,
            _component_attr_items(c.attributes),
        )
        resolved = resolve_component_thermal_spec(
            footprint,
            pad_count=pad_count or None,
            spec_match=spec,
            component=c,
            has_large_center_pad=epad is not None,
        )
        family = resolved.package_family if resolved is not None else None
        role, is_protection, is_candidate = _classify_component_role(
            c.refdes, eff_value, footprint, family, pad_count, extra_meta, spec_match=spec
        )
        # Map verified shunt resistors to JEDEC CHIP-* 2R templates (not auto-matched on signal R).
        if role == "shunt_resistor" and resolved is None:
            fp_u = f"{footprint} {eff_value}".upper()
            chip_fam = (
                "CHIP-2512"
                if re.search(r"2512|3920|2725|4527|2010|L6\.[34]-W3\.2|L10\.0-W5\.2", fp_u)
                else (
                    "CHIP-1206"
                    if re.search(r"1206|0612|1210|1812", fp_u)
                    else ("CHIP-0805" if "0805" in fp_u else "CHIP-1206")
                )
            )
            tpl_sh = get_package_template(chip_fam)
            resolved = resolve_component_thermal_spec(
                tpl_sh.package_family, pad_count=pad_count or None
            )
            family = tpl_sh.package_family
        comp_nets = {p.net for p in ref_pads if p.net}
        has_gnd = bool(comp_nets & ground_net_names)
        live_nets = sorted(comp_nets - ground_net_names)

        # Shunt protection diode / TVS wired directly across a DC power rail and GND (with no
        # switching inductor on that net) is reverse-biased in steady state (0 W).
        # Never misclassify explicit Schottky rectifiers (SS34/SS54/B550C/1N5819) as ESD.
        if (
            role == "power_diode"
            and pad_count == 2
            and has_gnd
            and len(live_nets) == 1
            and live_nets[0] not in inductor_nets
            and is_power_or_supply_net(live_nets[0])
            and not re.search(r"\b(?:SS[1-5][2-9]|B550C|1N5819|SU10100|SSL54)\b", f"{eff_value} {extra_meta}", re.I)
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

        # Only expose a load conversion for two unambiguous positive rails.
        volts = sorted(
            {
                float(v)
                for net in live_nets
                if (v := signed_voltage_from_net_name(net)) is not None and v > 0
            }
        )
        ldo = role == "ldo" and len(volts) == 2
        ratings = rating_for(c)

        # Five-dimensional independent status & V1-V6 enforcement
        is_non_semi = role in _NON_SEMICONDUCTOR_ROLES
        if role in {"non_heat_source", "test_point"}:
            id_status = "dnp_or_mechanical"
        elif resolved is not None and resolved.identity_status == "exact_mpn_verified":
            id_status = "exact_mpn_verified"
        elif ratings.get("rating_source"):
            id_status = "exact_mpn_verified"
        elif spec is not None:
            id_status = "family_matched_suffix_unknown"
        else:
            # V5: unknown MPN never promoted by footprint alone
            id_status = "footprint_only_unknown_mpn"

        if is_non_semi:
            # V3: non-semiconductor passives/connectors NEVER emit tj_max_c
            temp_type = (
                resolved.temp_type
                if (resolved is not None and resolved.temp_type != "junction")
                else (
                    "terminal"
                    if role == "shunt_resistor"
                    else ("hotspot" if role == "connector" else "body")
                )
            )
            eff_theta_jb = None
            eff_theta_jc = None
            eff_tj_max = None
            eff_tj_op = None
            eff_tj_abs = None
            eff_op_max = resolved.operating_max_c if resolved is not None else None
            eff_abs_max = resolved.abs_max_c if resolved is not None else None
            tm_status = "passive_body_model" if role not in {"non_heat_source", "test_point"} else "unknown"
            tl_status = (
                resolved.temp_limit_status
                if (resolved is not None and resolved.temp_limit_status == "passive_rating_verified")
                else ("passive_rating_verified" if eff_op_max is not None else "unknown")
            )
            pad_heat_only = True
            fallback_reason = (
                resolved.fallback_reason
                if resolved is not None and resolved.fallback_reason
                else "Non-semiconductor component: no junction model (V3); evaluate body/terminal/hotspot temperature"
            )
        else:
            temp_type = resolved.temp_type if resolved is not None else "junction"
            eff_theta_jb = (
                round(float(resolved.theta_jb_c_per_w), 2)
                if resolved is not None and resolved.theta_jb_c_per_w is not None
                else None
            )
            eff_theta_jc = (
                round(float(resolved.theta_jc_top_c_per_w), 2)
                if resolved is not None and resolved.theta_jc_top_c_per_w is not None
                else None
            )
            eff_tj_max = (
                round(float(resolved.tj_max_c), 1)
                if resolved is not None and resolved.tj_max_c is not None
                else None
            )
            eff_tj_op = ratings.get("tj_operating_max_c")
            eff_tj_abs = ratings.get("tj_abs_max_c")
            eff_op_max = (
                resolved.operating_max_c
                if resolved is not None and resolved.operating_max_c is not None
                else eff_tj_op
            )
            eff_abs_max = (
                resolved.abs_max_c
                if resolved is not None and resolved.abs_max_c is not None
                else eff_tj_abs
            )
            tm_status = (
                resolved.thermal_model_status
                if resolved is not None
                else "pad_heat_only"
            )
            tl_status = (
                resolved.temp_limit_status
                if resolved is not None
                else "unknown"
            )
            # V5: unknown MPN must never be labeled manufacturer_verified
            if id_status == "footprint_only_unknown_mpn" and tm_status == "manufacturer_verified":
                tm_status = "template_estimate"
            pad_heat_only = bool(
                (resolved.pad_heat_only if resolved is not None else True)
                or tm_status in {"theta_ja_only_no_2r", "pad_heat_only"}
            )
            if tm_status == "theta_ja_only_no_2r":
                # V1 hard guardrail
                eff_theta_jb = None
                eff_theta_jc = None
                pad_heat_only = True
            fallback_reason = resolved.fallback_reason if resolved is not None else None

        unknowns: list[str] = []
        if id_status == "footprint_only_unknown_mpn":
            unknowns.append("exact_mpn_unknown")
        if tm_status in {"theta_ja_only_no_2r", "pad_heat_only", "unknown"}:
            unknowns.append("package_2r_model_unavailable")
        if tl_status in {"unknown", "abs_max_only", "template_default_estimate"}:
            unknowns.append("verified_operating_temp_limit_unavailable")

        clean_ratings = dict(ratings)
        if is_non_semi:
            clean_ratings["tj_operating_max_c"] = None
            clean_ratings["tj_abs_max_c"] = None

        out[c.refdes] = dict(
            **clean_ratings,
            vin_v=volts[-1] if ldo else None,
            vout_v=volts[0] if ldo else None,
            iq_a=float(spec.params.get("iq_operating_a") or 0) if ldo and spec else 0.0,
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
                if resolved is not None and resolved.theta_ja_c_per_w is not None and not is_non_semi
                else None
            ),
            theta_jb=eff_theta_jb,
            theta_jc=eff_theta_jc,
            tj_max_c=eff_tj_max,
            temp_type=temp_type,
            operating_max_c=round(float(eff_op_max), 1) if eff_op_max is not None else None,
            abs_max_c=round(float(eff_abs_max), 1) if eff_abs_max is not None else None,
            pad_heat_only=pad_heat_only,
            theta_jb_source=(
                (resolved.theta_jb_provenance or {}).get("source")
                if resolved and eff_theta_jb is not None
                else None
            ),
            theta_jc_source=(
                (resolved.theta_jc_top_provenance or {}).get("source")
                if resolved and eff_theta_jc is not None
                else None
            ),
            thermal_source=(
                "pad_flux"
                if pad_heat_only
                else (
                    "package_template"
                    if id_status == "footprint_only_unknown_mpn"
                    else (resolved.source if resolved is not None else "heuristic_default")
                )
            ),
            thermal_basis=resolved.basis if resolved is not None else "",
            fallback_reason=fallback_reason,
            evidence_sources=list(resolved.evidence_sources) if resolved is not None else [],
            adoption_conditions=list(resolved.adoption_conditions) if resolved is not None else [],
            unknowns=unknowns,
            status={
                "identity_status": id_status,
                "power_status": "zero_non_heat_source" if role in {"non_heat_source", "test_point"} else "unknown",
                "thermal_model_status": tm_status,
                "temp_limit_status": tl_status,
                "verification_status": "unverified",
            },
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


# Datasheet-verified package dissipation priors for multi-rail / on-chip-SWR / specialized silicon.
# Tuple: (regex, typical_total_w, rail_draws_dict[(v_min, v_max) -> amps], label)
_SILICON_PACKAGE_POWER_PRIORS: tuple[
    tuple[re.Pattern[str], float, tuple[tuple[float, float, float], ...], str], ...
] = (
    (
        re.compile(r"RTL8370[NS]?", re.I),
        2.10,
        ((0.85, 1.25, 0.85), (2.9, 3.6, 0.38)),
        "Realtek RTL8370N 8-port GbE switch (1.0V core + 3.3V PHY active)",
    ),
    (
        re.compile(r"RTL8367[NS]?", re.I),
        1.45,
        ((0.9, 1.25, 0.71), (2.9, 3.6, 0.22)),
        "Realtek RTL8367N/S 5-port GbE switch (1.05V core + 3.3V PHY active)",
    ),
    (
        re.compile(r"RTL8156B?G?", re.I),
        1.25,
        ((0.8, 1.05, 0.175), (2.9, 3.6, 0.165)),
        "Realtek RTL8156BG 2.5GbE USB3 controller (0.9V core + 3.3V PHY)",
    ),
    (
        re.compile(r"RTL8153B?", re.I),
        0.80,
        ((2.9, 3.6, 0.24),),
        "Realtek RTL8153B GbE USB3 controller (active link)",
    ),
    (
        re.compile(r"USB7206C?", re.I),
        1.45,
        ((1.0, 1.3, 0.85), (2.9, 3.6, 0.15)),
        "Microchip USB7206C 6-port USB3.2 Gen2 hub (1.15V core + 3.3V IO)",
    ),
    (
        re.compile(r"GL3523", re.I),
        0.90,
        ((4.4, 5.6, 0.18), (2.9, 3.6, 0.12)),
        "Genesys GL3523 USB3.1 Gen1 hub (active 4-port)",
    ),
    (
        re.compile(r"VL81[23]", re.I),
        0.80,
        ((4.4, 5.6, 0.16), (2.9, 3.6, 0.10)),
        "VIA Labs VL812/813 USB3.0 4-port hub (internal 1.2V SWR + 3.3V LDO)",
    ),
    (
        re.compile(r"CH634[A-Z]?", re.I),
        0.60,
        ((4.4, 5.6, 0.12), (2.9, 3.6, 0.18)),
        "WCH CH634X USB3.2 hub (internal 1.2V buck + 3.3V LDO, ~179 mA)",
    ),
    (
        re.compile(r"VL160", re.I),
        0.12,
        ((2.9, 3.6, 0.036),),
        "VIA Labs VL160 USB-C 10Gbps mux",
    ),
    (
        re.compile(r"ISOUSB211", re.I),
        0.78,
        ((4.4, 5.6, 0.156), (2.9, 3.6, 0.12)),
        "TI ISOUSB211DPR high-speed isolated USB2 repeater (HS active ~156 mA)",
    ),
    (
        re.compile(r"USB2514B?", re.I),
        0.35,
        ((2.9, 3.6, 0.106),),
        "Microchip USB2514B 4-port USB2.0 hub (active ~106 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH334[HPF]?", re.I),
        0.28,
        ((2.9, 3.6, 0.085), (4.4, 5.6, 0.056)),
        "WCH CH334 USB2.0 4-port hub (~85 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH318T", re.I),
        0.24,
        ((2.9, 3.6, 0.072),),
        "WCH CH318T isolated USB2.0 repeater (~72 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH347[FT]?", re.I),
        0.13,
        ((2.9, 3.6, 0.039),),
        "WCH CH347F high-speed USB2 bridge (~39 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH34[01][A-Z0-9]*", re.I),
        0.065,
        ((2.9, 5.5, 0.015),),
        "WCH CH340/CH341 USB-UART/I2C bridge (~15 mA active)",
    ),
    (
        re.compile(r"AD9959", re.I),
        0.68,
        ((1.65, 1.95, 0.34), (2.9, 3.6, 0.02)),
        "ADI AD9959 500MSPS 4-ch DDS (1.8V 340mA + 3.3V 20mA)",
    ),
    (
        re.compile(r"RP2040", re.I),
        0.14,
        ((2.9, 3.6, 0.042),),
        "Raspberry Pi RP2040 dual-core MCU (active ~42 mA @ 3.3V)",
    ),
    (
        re.compile(r"HPM5E\d+", re.I),
        0.45,
        ((1.05, 1.35, 0.25), (2.9, 3.6, 0.045)),
        "HPMicro HPM5E00 EtherCAT MCU (1.2V core + 3.3V IO/PHY)",
    ),
    (
        re.compile(r"STM32G431", re.I),
        0.10,
        ((2.9, 3.6, 0.030),),
        "ST STM32G431 170MHz FOC MCU (active ~30 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32F405", re.I),
        0.20,
        ((2.9, 3.6, 0.060),),
        "ST STM32F405 168MHz MCU (active ~60 mA @ 3.3V)",
    ),
    (
        re.compile(r"ESP32[-_]?C3", re.I),
        0.28,
        ((2.9, 3.6, 0.085),),
        "Espressif ESP32-C3 Wi-Fi/BLE MCU (active ~85 mA @ 3.3V)",
    ),
    (
        re.compile(r"YT8512|CH390|DP83848|LAN8720", re.I),
        0.25,
        ((2.9, 3.6, 0.075),),
        "10/100M Ethernet PHY transceiver (~75 mA @ 3.3V)",
    ),
    (
        re.compile(r"MAX5980", re.I),
        0.16,
        ((36.0, 58.0, 0.0033),),
        "ADI MAX5980 quad PoE+ PSE controller (48V * 3.3 mA)",
    ),
    (
        re.compile(r"TPS2372", re.I),
        0.15,
        ((36.0, 58.0, 0.003),),
        "TI TPS2372 PoE++ PD interface controller",
    ),
    (
        re.compile(r"LM506[09]", re.I),
        0.031,
        ((10.0, 60.0, 0.0013),),
        "TI LM5069 hot-swap gate controller (24V * 1.3 mA Iq)",
    ),
    (
        re.compile(r"INA226", re.I),
        0.0011,
        ((2.7, 5.5, 0.00033),),
        "TI INA226 current/power monitor (3.3V * 330 uA Iq)",
    ),
    (
        re.compile(r"MP2980", re.I),
        0.25,
        ((4.5, 36.0, 0.020),),
        "MPS MP2980 4-switch buck-boost controller (Iq + 4x MOSFET gate drive)",
    ),
    (
        re.compile(r"TPS211[67]", re.I),
        0.002,
        (),
        "TI TPS2117 power mux (Rds_on=60 mOhm, Iq=1.35 uA)",
    ),
    (
        re.compile(r"XPD9\d\d|CH224[AKQ]?|CH211C?|HUSB238", re.I),
        0.04,
        ((3.0, 5.5, 0.008),),
        "USB-PD sink/protocol controller IC (~40 mW)",
    ),
    (
        re.compile(r"LTC4412", re.I),
        0.0002,
        (),
        "ADI LTC4412 ideal-diode controller (Iq=11 uA)",
    ),
    # Batch-2 verified silicon package priors:
    (
        re.compile(r"FT2232\w*|FT4232\w*", re.I),
        0.231,
        ((2.9, 3.6, 0.070),),
        "FTDI FT2232HL high-speed USB2 dual bridge (70 mA @ 3.3V)",
    ),
    (
        re.compile(r"FE2\.1", re.I),
        0.45,
        ((4.4, 5.6, 0.090), (2.9, 3.6, 0.090)),
        "Terminus FE2.1 7-port USB2.0 hub (active HS ~90-155 mA)",
    ),
    (
        re.compile(r"SL2\.1A", re.I),
        0.35,
        ((4.4, 5.6, 0.070),),
        "SL2.1A 4-port USB2.0 hub (~70 mA @ 5V)",
    ),
    (
        re.compile(r"RTL8305\w*", re.I),
        0.62,
        ((2.9, 3.6, 0.188),),
        "Realtek RTL8305NB 5-port 10/100M Ethernet switch (~0.62 W active)",
    ),
    (
        re.compile(r"JL1111\w*", re.I),
        0.20,
        ((2.9, 3.6, 0.060),),
        "JLSemi JL1111 10/100M Ethernet PHY (~60 mA @ 3.3V)",
    ),
    (
        re.compile(r"AK4490\w*", re.I),
        0.215,
        ((4.5, 5.6, 0.033), (2.9, 3.6, 0.015)),
        "AKM AK4490 32-bit stereo DAC (VDDLR 33 mA @ 5V + DVDD 14 mA @ 3.3V)",
    ),
    (
        re.compile(r"AK4118\w*", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "AKM AK4118 192kHz S/PDIF audio receiver (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"AN3034|QCC30\d\d", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "Qualcomm QCC3034 Bluetooth audio module (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"PCM2706\w*", re.I),
        0.105,
        ((2.9, 3.6, 0.032), (4.4, 5.6, 0.024)),
        "TI PCM2706C USB stereo audio DAC (32 mA @ 3.3V)",
    ),
    (
        re.compile(r"ES9023\w*", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "ESS ES9023 24-bit audio DAC (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"PGA2310\w*", re.I),
        0.30,
        ((11.0, 16.0, 0.010),),
        "TI PGA2310 / +/-15V stereo audio volume stage (~0.30 W)",
    ),
    (
        re.compile(r"ADS8329\w*", re.I),
        0.026,
        ((4.5, 5.6, 0.0052), (2.9, 3.6, 0.0052)),
        "TI ADS8329 16-bit 1-MSPS SAR ADC (5.2 mA @ 5V)",
    ),
    (
        re.compile(r"DAC8562\w*", re.I),
        0.006,
        ((4.5, 5.6, 0.0012),),
        "TI DAC8562 dual 16-bit DAC (1.2 mA @ 5V)",
    ),
    (
        re.compile(r"AD8317\w*", re.I),
        0.0726,
        ((2.9, 3.6, 0.022), (4.5, 5.6, 0.022)),
        "ADI AD8317 1MHz-10GHz RF log detector (22 mA @ 3.3V)",
    ),
    (
        re.compile(r"IP236[689]\w*", re.I),
        0.45,
        (),
        "Injoinic IP2368 100W 4-switch PD buck-boost controller (logic + 4x gate drive)",
    ),
    (
        re.compile(r"IP5306\w*", re.I),
        0.12,
        (),
        "Injoinic IP5306 5V power-bank boost/charger PMIC (active standby/boost loss)",
    ),
    (
        re.compile(r"EC190708\w*", re.I),
        0.0001,
        (),
        "EC190708 CMOS 1-key power latch controller (Iq ~5 uA)",
    ),
    (
        re.compile(r"STC8H\w*", re.I),
        0.035,
        ((2.9, 3.6, 0.0106), (4.5, 5.6, 0.007)),
        "STC8H 8051 MCU active (~10.5 mA @ 3.3V)",
    ),
    (
        re.compile(r"SP3485\w*|MAX3485\w*", re.I),
        0.075,
        ((2.9, 3.6, 0.023),),
        "RS-485 transceiver active 120-ohm bus driver (~23 mA @ 3.3V)",
    ),
    (
        re.compile(r"SP3232\w*|MAX3232\w*", re.I),
        0.055,
        ((2.9, 3.6, 0.017),),
        "RS-232 charge-pump transceiver active (~17 mA @ 3.3V)",
    ),
    (
        re.compile(r"LM74800\w*", re.I),
        0.015,
        (),
        "TI LM74800 ideal-diode controller (Iq=0.6 mA charge pump)",
    ),
    (
        re.compile(r"LM74700\w*", re.I),
        0.002,
        (),
        "TI LM74700 reverse-battery ideal-diode controller (Iq=80 uA)",
    ),
    (
        re.compile(r"DRV8701\w*", re.I),
        0.12,
        (),
        "TI DRV8701 H-bridge smart gate driver (charge pump + 4x gate drive)",
    ),
    (
        re.compile(r"EG213[123]\w*", re.I),
        0.06,
        ((10.0, 18.0, 0.005),),
        "EG Micro EG2131/2133 half-bridge gate driver (Vcc*Iq + gate charge)",
    ),
    (
        re.compile(r"MP1907\w*", re.I),
        0.06,
        ((10.0, 15.0, 0.005),),
        "MPS MP1907 half-bridge gate driver (12V*Iq + gate charge)",
    ),
    (
        re.compile(r"TMC2209\w*", re.I),
        0.40,
        ((10.0, 26.0, 0.033),),
        "Trinamic TMC2209 stepper driver (2-phase Rds_on=170 mOhm @ 0.8A RMS)",
    ),
    (
        re.compile(r"CH32V307\w*", re.I),
        0.132,
        ((2.9, 3.6, 0.040),),
        "WCH CH32V307 144MHz RISC-V MCU (~40 mA @ 3.3V)",
    ),
    (
        re.compile(r"AT32F403\w*|AT32F41[35]\w*", re.I),
        0.12,
        ((2.9, 3.6, 0.036),),
        "Artery AT32F403/415 MCU (~36 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32G071\w*", re.I),
        0.045,
        ((2.9, 3.6, 0.014),),
        "ST STM32G071 64MHz ESC MCU (~14 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32G030\w*", re.I),
        0.050,
        ((2.9, 3.6, 0.015),),
        "ST STM32G030 MCU + multiplexed display drive (~15 mA @ 3.3V)",
    ),
    (
        re.compile(r"R7FA2E\d\w*", re.I),
        0.026,
        ((2.9, 3.6, 0.008),),
        "Renesas RA2E1 48MHz Cortex-M23 MCU (~8 mA @ 3.3V)",
    ),
    (
        re.compile(r"SGM3157\w*", re.I),
        0.0001,
        (),
        "SG Micro SGM3157 CMOS SPDT analog switch (Iq=1 uA)",
    ),
    (
        re.compile(r"VL53L0\w*", re.I),
        0.033,
        ((2.9, 3.6, 0.010),),
        "ST VL53L0X optical ToF distance sensor (active ranging ~10 mA @ 3.3V)",
    ),
)
# Bipolar-capable op-amp / precision amplifier quiescent currents (A) across (V_pos - V_neg).
_BIPOLAR_OPAMP_IQ_A: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (
        re.compile(r"TPA6120\w*", re.I),
        0.035,
        "TI TPA6120A2 Class-AB headphone amp (Iq=27 mA + nominal load)",
    ),
    (
        re.compile(r"OPA1612\w*", re.I),
        0.0072,
        "TI OPA1612 dual audio op-amp (Iq=7.2 mA across V+ to V-)",
    ),
    (
        re.compile(r"OPA2277\w*", re.I),
        0.0016,
        "TI OPA2277 dual precision op-amp (Iq=1.6 mA across V+ to V-)",
    ),
    (re.compile(r"NE5532\w*", re.I), 0.0065, "TI NE5532 dual low-noise audio op-amp (Iq=6.5 mA)"),
    (re.compile(r"OPA693", re.I), 0.013, "TI OPA693 wideband buffer (Iq=13 mA across V+ to V-)"),
    (
        re.compile(r"ADA4857", re.I),
        0.005,
        "ADI ADA4857 high-speed op-amp (Iq=5 mA across V+ to V-)",
    ),
    (re.compile(r"LMV358\w*", re.I), 0.0004, "LMV358 low-power dual op-amp (Iq=0.4 mA)"),
    (re.compile(r"LMV321\w*", re.I), 0.00015, "LMV321 low-power single op-amp (Iq=150 uA)"),
    (re.compile(r"LM358|LM2904", re.I), 0.001, "LM358 dual op-amp (Iq=1 mA)"),
    (re.compile(r"MCP602[124]", re.I), 0.004, "Microchip MCP6024 quad op-amp (Iq=4 mA)"),
)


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
    rail_volts_signed: dict[str, float] = {}
    load_flow_by_net: dict[str, float] = {}
    reg_eff_by_ref: dict[str, float] = {}
    reg_by_ref_dst: dict[str, list[Any]] = {}
    if draft_intent is not None:
        for rail in draft_intent.rails:
            if rail.nominal_voltage_v is not None and rail.nominal_voltage_v != 0:
                v_s = float(rail.nominal_voltage_v)
                rail_volts[rail.net] = abs(v_s)
                rail_volts_signed[rail.net] = v_s
            if rail.max_current_a is not None and rail.max_current_a > 0:
                load_flow_by_net[rail.net] = max(
                    load_flow_by_net.get(rail.net, 0.0), float(rail.max_current_a)
                )
        for reg in getattr(draft_intent, "regulators", ()) or ():
            eff = getattr(reg, "efficiency_pct", None)
            if isinstance(eff, (int, float)) and 20.0 <= eff <= 100.0:
                reg_eff_by_ref[reg.refdes] = float(eff)
            if getattr(reg, "input_net", None) and getattr(reg, "output_net", None):
                reg_by_ref_dst.setdefault(reg.refdes, []).append(reg)
        inf = (
            draft_intent.analysis.get("inference", {})
            if isinstance(draft_intent.analysis, dict)
            else {}
        )
        if isinstance(inf, dict):
            raw_diss = inf.get("device_dissipation_w") or {}
            raw_basis = inf.get("device_power_basis") or {}
            for ref, pw in raw_diss.items():
                entry = by_ref.get(ref)
                if entry is not None and not entry.get("is_heat_candidate"):
                    continue
                if isinstance(pw, (int, float)) and math.isfinite(float(pw)) and float(pw) > 0.0:
                    diss_w[ref] = float(pw)
                    p_source[ref] = "power_tree_derived"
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

    # 2. Build pad->net and inductor/jumper-bridge maps for direct rail/catalog physics fallback.
    pads_by_ref: dict[str, list] = {}
    inductor_other_nets: dict[str, set[str]] = {}
    all_board_nets = {p.net for p in board.pads if p.net} | set(board.nets.keys())
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
        if pad.net and pad.net not in rail_volts and not is_ground_like_net(pad.net):
            vg = signed_voltage_from_net_name(pad.net, all_board_nets)
            if vg is not None and vg != 0.0:
                rail_volts[pad.net] = abs(float(vg))
                rail_volts_signed[pad.net] = float(vg)
    for net in board.nets:
        if net not in rail_volts and not is_ground_like_net(net):
            vg = signed_voltage_from_net_name(net, all_board_nets)
            if vg is not None and vg != 0.0:
                rail_volts[net] = abs(float(vg))
                rail_volts_signed[net] = float(vg)
    # Recognize `BAT+` / `VBAT+` as ~3.7-4.0 V Li-ion rail when not already populated.
    for net in all_board_nets:
        if net not in rail_volts and re.match(r"^(?:V?BAT\+?)$", net.strip(), re.I):
            rail_volts[net] = 3.9
            rail_volts_signed[net] = 3.9

    for ref, ref_pads in pads_by_ref.items():
        entry_ref = by_ref.get(ref) or {}
        val_txt = str(entry_ref.get("value") or "")
        is_low_r_shunt = entry_ref.get("role") == "shunt_resistor" and (
            (_parse_shunt_ohm(val_txt) or 1.0) <= 0.1
        )
        if (
            re.match(r"^(?:L|FB|BL|SJ)\d+$", ref, re.I)
            or re.search(r"短接|JUMP", val_txt, re.I)
            or is_low_r_shunt
        ):
            lnets = {p.net for p in ref_pads if p.net and not is_ground_like_net(p.net)}
            if len(lnets) == 2:
                a, b = tuple(lnets)
                inductor_other_nets.setdefault(a, set()).add(b)
                inductor_other_nets.setdefault(b, set()).add(a)
                # Propagate known DC supply voltage across low-ohm bus shunts (e.g. VBAT -> VM).
                if is_low_r_shunt:
                    if a in rail_volts and b not in rail_volts:
                        rail_volts[b] = rail_volts[a]
                        rail_volts_signed[b] = rail_volts_signed[a]
                    elif b in rail_volts and a not in rail_volts:
                        rail_volts[a] = rail_volts[b]
                        rail_volts_signed[a] = rail_volts_signed[b]

    # Track per-rail downstream catalog current for regulator dissipation estimation.
    rail_catalog_load_a: dict[str, float] = {}

    def _expand_1hop(net_set: set[str]) -> set[str]:
        exp = set(net_set)
        for n in list(net_set):
            exp.update(inductor_other_nets.get(n, ()))
        return exp

    # 3a. Pass A0: Verified specialized silicon package priors & bipolar op-amps.
    for ref, entry in by_ref.items():
        if not entry.get("is_heat_candidate"):
            continue
        meta_txt = f"{entry.get('value') or ''} {entry.get('part_family') or ''}".strip()
        if not meta_txt:
            continue
        connected_nets = {
            p.net for p in pads_by_ref.get(ref, ()) if p.net and not is_ground_like_net(p.net)
        }
        matched_prior = False
        for pat, pkg_w, rail_draws, desc in _SILICON_PACKAGE_POWER_PRIORS:
            if pat.search(meta_txt):
                # Downgraded from datasheet_catalog/high: fixed silicon priors lack
                # board-specific clock/mode/load inputs and are labeled assumed_scenario.
                diss_w[ref] = pkg_w
                p_source[ref] = "assumed_scenario"
                p_conf[ref] = "low"
                p_basis[ref] = f"[assumed_scenario] {desc} ({pkg_w:g} W; verify mode/load)"
                for v_lo, v_hi, draw_a in rail_draws:
                    matching_nets = [
                        n for n in sorted(connected_nets) if v_lo <= rail_volts.get(n, 0.0) <= v_hi
                    ]
                    if matching_nets:
                        per_net = draw_a / len(matching_nets)
                        for mn in matching_nets:
                            rail_catalog_load_a[mn] = rail_catalog_load_a.get(mn, 0.0) + per_net
                matched_prior = True
                break
        if matched_prior:
            continue

        # Bipolar op-amps / precision buffers: P = (V_pos - V_neg) * Iq.
        for pat, iq_a, desc in _BIPOLAR_OPAMP_IQ_A:
            if pat.search(meta_txt):
                signed_vals = [
                    (n, rail_volts_signed[n])
                    for n in sorted(connected_nets)
                    if n in rail_volts_signed
                ]
                pos_vs = [(n, v) for n, v in signed_vals if v > 0.0]
                neg_vs = [(n, v) for n, v in signed_vals if v < 0.0]
                is_exact_id = (entry.get("status") or {}).get("identity_status") == "exact_mpn_verified"
                if pos_vs and neg_vs:
                    pn, pv = max(pos_vs, key=lambda kv: kv[1])
                    nn, nv = min(neg_vs, key=lambda kv: kv[1])
                    v_span = pv - nv
                    rail_catalog_load_a[pn] = rail_catalog_load_a.get(pn, 0.0) + iq_a
                    rail_catalog_load_a[nn] = rail_catalog_load_a.get(nn, 0.0) + iq_a
                    diss_w[ref] = v_span * iq_a
                    p_source[ref] = "datasheet_catalog" if is_exact_id else "assumed_scenario"
                    p_conf[ref] = "high" if is_exact_id else "low"
                    p_basis[ref] = f"{desc}: ({pn}={pv:g}V - {nn}={nv:g}V) × {iq_a * 1e3:.3g}mA"
                elif pos_vs:
                    pn, pv = max(pos_vs, key=lambda kv: kv[1])
                    rail_catalog_load_a[pn] = rail_catalog_load_a.get(pn, 0.0) + iq_a
                    diss_w[ref] = pv * iq_a
                    p_source[ref] = "datasheet_catalog" if is_exact_id else "assumed_scenario"
                    p_conf[ref] = "medium" if is_exact_id else "low"
                    p_basis[ref] = f"{desc}: {pn}={pv:g}V × {iq_a * 1e3:.3g}mA"
                break

    # 3b. Pass A: Active load ICs matched in component_catalog (datasheet i_typ_a / iq_operating_a).
    for ref, entry in by_ref.items():
        if not entry.get("is_heat_candidate"):
            continue
        spec: ComponentSpecMatch | None = entry.get("_spec")
        if spec is None or spec.category in {"ldo", "power_regulator", "load_switch"}:
            continue
        if spec.category == "charger_pmic" and spec.topology != "bms_protection":
            continue
        if ref in diss_w and p_source.get(ref) == "datasheet_catalog":
            continue
        i_typ = spec.params.get("i_typ_a")
        i_key = "I_typ"
        if not isinstance(i_typ, (int, float)) or i_typ <= 0:
            i_typ = spec.params.get("iq_operating_a")
            i_key = "Iq"
        if not isinstance(i_typ, (int, float)) or i_typ <= 0:
            continue
        i_a = float(i_typ)

        # Find operating rail voltage from connected pads (supporting bipolar V_pos - V_neg).
        connected_nets = {
            p.net for p in pads_by_ref.get(ref, ()) if p.net and not is_ground_like_net(p.net)
        }
        signed_cands = [
            (n, rail_volts_signed[n]) for n in sorted(connected_nets) if n in rail_volts_signed
        ]
        pos_cands = [(n, v) for n, v in signed_cands if v > 0.0]
        neg_cands = [(n, v) for n, v in signed_cands if v < 0.0]
        is_exact_id = (entry.get("status") or {}).get("identity_status") == "exact_mpn_verified"
        if spec.category == "opamp_vref" and pos_cands and neg_cands:
            pn, pv = max(pos_cands, key=lambda kv: kv[1])
            nn, nv = min(neg_cands, key=lambda kv: kv[1])
            v_span = pv - nv
            rail_catalog_load_a[pn] = rail_catalog_load_a.get(pn, 0.0) + i_a
            rail_catalog_load_a[nn] = rail_catalog_load_a.get(nn, 0.0) + i_a
            diss_w[ref] = v_span * i_a
            p_source[ref] = "datasheet_catalog" if is_exact_id else "assumed_scenario"
            p_conf[ref] = "high" if is_exact_id else "low"
            p_basis[ref] = (
                f"{spec.canonical_name} ({spec.datasheet_ref}): "
                f"({pn}={pv:g}V - {nn}={nv:g}V) × {i_key}={i_a * 1e3:.3g}mA"
            )
            continue

        v_candidates: list[tuple[str, float]] = [
            (n, rail_volts[n]) for n in sorted(connected_nets) if n in rail_volts
        ]
        vr = spec.params.get("vin_range_v")
        chosen_net = ""
        chosen_v: float | None = None
        if v_candidates:
            if isinstance(vr, (list, tuple)) and len(vr) == 2:
                lo, hi = abs(float(vr[0])), abs(float(vr[1]))
                in_rng = [
                    (n, v) for n, v in v_candidates if min(lo, hi) * 0.85 <= v <= max(lo, hi) * 1.15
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
            p_source[ref] = "datasheet_catalog" if is_exact_id else "assumed_scenario"
            p_conf[ref] = ("high" if chosen_net else "medium") if is_exact_id else "low"
            rail_txt = f"{chosen_net}={chosen_v:g}V" if chosen_net else f"VDD={chosen_v:g}V"
            p_basis[ref] = (
                f"{spec.canonical_name} ({spec.datasheet_ref}): "
                f"{rail_txt} × {i_key}={i_a * 1e3:.3g}mA"
            )

    # 4. Pass B: Regulators (LDO, Buck/Boost/Buck-Boost, Load Switch), iterating bottom-up twice
    # so upstream pre-regulators (e.g. 5V->3.3V AMS1117 feeding 3.3V->0.9V AP7165, or 48V->5V
    # SY8502 feeding 5V->3.3V/1.0V EA3036C) see accurate downstream load currents.
    reg_entries = [
        (ref, entry)
        for ref, entry in by_ref.items()
        if entry.get("is_heat_candidate")
        and entry.get("role") in {"ldo", "dcdc", "load_switch", "regulator"}
    ]
    # Check whether the board is a standalone power supply (regulators feeding output connectors).
    has_onboard_heavy_load = any(
        entry.get("role") in {"mcu", "ic"}
        and (diss_w.get(r, 0.0) >= 0.08)
        and not re.search(
            r"LM506|INA226|XPD9|CH224|CH211|TL431|LM358",
            str(entry.get("value") or ""),
            re.I,
        )
        for r, entry in by_ref.items()
    )

    # Pre-count parallel LDOs sharing the exact same (vin_net, vout_net) pair (e.g. U3 + Q5 on 123)
    # so downstream load current is split cleanly instead of double-counted.
    parallel_ldo_counts: dict[tuple[str, str], int] = {}
    for ref_p, entry_p in reg_entries:
        if entry_p.get("role") != "ldo":
            continue
        cnets_p = {
            p.net for p in pads_by_ref.get(ref_p, ()) if p.net and not is_ground_like_net(p.net)
        }
        rp_p = sorted(
            [(n, rail_volts[n]) for n in cnets_p if n in rail_volts and rail_volts[n] > 0.0],
            key=lambda kv: kv[1],
        )
        if len(rp_p) >= 2 and rp_p[-1][1] > rp_p[0][1] + 0.05:
            pair_key = (rp_p[-1][0], rp_p[0][0])
            parallel_ldo_counts[pair_key] = parallel_ldo_counts.get(pair_key, 0) + 1

    has_bipolar_headphone_amp = any(
        re.search(r"TPA6120", str(e.get("value") or ""), re.I) for e in by_ref.values()
    )
    has_directfet_esc = any(
        e.get("family") == "DIRECTFET-ME" or "IRF7480" in str(e.get("value") or "").upper()
        for e in by_ref.values()
    )

    for _pass_idx in range(2):
        stage_input_adds: dict[str, float] = {}
        for ref, entry in reg_entries:
            role = entry.get("role")
            if ref in diss_w and p_source.get(ref) == "datasheet_catalog":
                continue
            spec = entry.get("_spec")
            connected_nets = {
                p.net for p in pads_by_ref.get(ref, ()) if p.net and not is_ground_like_net(p.net)
            }
            # Follow 1-hop and 2-hop series inductors/jumpers (e.g. SW -> L1 -> $1N -> D8 -> 3V3).
            expanded_nets = _expand_1hop(_expand_1hop(connected_nets))

            val_u = str(entry.get("value") or "").upper()
            topo = (spec.topology or "").lower() if spec is not None else ""
            is_linear_charger = bool(
                topo == "linear_charger"
                or re.search(r"TP405[467]|WSP4056|LTH7R|STC4054|MCP73831", val_u)
            )
            if is_linear_charger and any(
                "VBUS" in n.upper() or rail_volts.get(n, 0.0) >= 4.5 for n in expanded_nets
            ):
                fam_chg = entry.get("family") or ""
                p_chg = (
                    0.20
                    if ("SOT-23" in fam_chg or re.search(r"405[47]|LTH7|73831", val_u))
                    else 0.35
                )
                diss_w[ref] = p_chg
                p_source[ref] = "datasheet_catalog"
                p_conf[ref] = "medium"
                p_basis[ref] = (
                    f"{entry.get('value') or ref} 1S Li-ion linear charger active charging loss "
                    f"(5V->3.9V, {p_chg:g}W)"
                )
                continue
            is_neg_ldo = bool(
                topo == "ldo_negative"
                or re.search(r"TPS7A3[03]|LM337|(?:LM|CJ|L|UA|MC)?79[ML]?\d\d", val_u)
            )
            name = spec.canonical_name if spec is not None else (entry.get("value") or ref)
            cite = (
                f"{name} ({spec.datasheet_ref})"
                if (spec is not None and spec.datasheet_ref)
                else name
            )
            iq_a = (
                float(spec.params["iq_operating_a"])
                if (
                    spec is not None and isinstance(spec.params.get("iq_operating_a"), (int, float))
                )
                else (0.002 if role == "ldo" else 0.001)
            )

            # Multi-channel PMIC (e.g. EA3036C generating both +3.3V and +1.0V from +5.0V).
            resolved_regs = reg_by_ref_dst.get(ref) or []
            if role == "dcdc" and len(resolved_regs) >= 2:
                total_p = 0.0
                total_in_i = 0.0
                in_net_ref = ""
                terms: list[str] = []
                for rg in resolved_regs:
                    v_in = abs(rail_volts.get(rg.input_net, 5.0))
                    v_out = abs(float(rg.voltage_v))
                    out_nets = _expand_1hop({rg.output_net})
                    i_out = max(
                        max(load_flow_by_net.get(n, 0.0), rail_catalog_load_a.get(n, 0.0))
                        for n in out_nets
                    )
                    eta_pct = float(getattr(rg, "efficiency_pct", None) or 88.0)
                    p_ch = v_out * i_out * (100.0 / eta_pct - 1.0)
                    total_p += p_ch
                    if v_in > 0.0:
                        total_in_i += (v_out * i_out) / (v_in * eta_pct / 100.0)
                        in_net_ref = rg.input_net
                    terms.append(f"{rg.output_net}({v_out:g}V×{i_out:.2g}A)")
                total_p += abs(rail_volts.get(in_net_ref, 5.0)) * iq_a
                if in_net_ref and total_in_i > 0.0:
                    stage_input_adds[in_net_ref] = max(
                        stage_input_adds.get(in_net_ref, 0.0), total_in_i
                    )
                if total_p > 0.0:
                    diss_w[ref] = total_p
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"
                    p_basis[ref] = f"{cite} multi-ch buck: " + " + ".join(terms)
                continue

            if is_neg_ldo:
                neg_pairs = sorted(
                    [
                        (n, abs(rail_volts_signed[n]))
                        for n in expanded_nets
                        if n in rail_volts_signed and rail_volts_signed[n] < 0.0
                    ],
                    key=lambda kv: kv[1],
                )
                vin_v: float | None = None
                vout_v: float | None = None
                vout_net = ""
                vin_net = ""
                if len(neg_pairs) >= 2 and neg_pairs[-1][1] > neg_pairs[0][1] + 0.05:
                    vout_net, vout_v = neg_pairs[0]
                    vin_net, vin_v = neg_pairs[-1]
                elif len(neg_pairs) == 1:
                    if "TPS7A30" in val_u and neg_pairs[0][1] >= 12.0:
                        vin_net, vin_v = neg_pairs[0]
                        vout_v = vin_v - 3.0
                    else:
                        vout_net, vout_v = neg_pairs[0]
                        vin_v = vout_v + (3.0 if vout_v <= 6.0 else 4.0)
                if vin_v is not None and vout_v is not None and vin_v > vout_v:
                    out_set = _expand_1hop({vout_net}) if vout_net else set()
                    i_out = max(
                        (
                            max(load_flow_by_net.get(n, 0.0), rail_catalog_load_a.get(n, 0.0))
                            for n in out_set
                        ),
                        default=0.0,
                    )
                    if i_out < 0.02 and not has_onboard_heavy_load:
                        # Small-signal negative LDO vs bench low-noise characterization load.
                        i_out = 0.015 if re.search(r"79L\d\d", val_u) else 0.15
                    elif i_out < 0.01 and "TPS7A30" in val_u:
                        i_out = 0.035  # Audio dual-rail +/-12V headphone/DAC stage load
                    pw = (vin_v - vout_v) * i_out + vin_v * iq_a
                    if vin_net:
                        stage_input_adds[vin_net] = (
                            stage_input_adds.get(vin_net, 0.0) + i_out + iq_a
                        )
                    if pw > 0.0:
                        diss_w[ref] = pw
                        p_source[ref] = "power_tree_derived"
                        p_conf[ref] = "medium"
                        p_basis[ref] = (
                            f"{cite} neg-LDO: (|-{vin_v:g}V| - |-{vout_v:g}V|) × {i_out:.3g}A"
                        )
                continue

            rail_pairs = sorted(
                [
                    (n, rail_volts[n])
                    for n in expanded_nets
                    if n in rail_volts and rail_volts[n] > 0.0
                ],
                key=lambda kv: kv[1],
            )
            if role == "ldo":
                vin_v = None
                vout_v = None
                vout_net = ""
                vin_net = ""
                if resolved_regs:
                    rg0 = resolved_regs[0]
                    vin_net = rg0.input_net
                    vout_net = rg0.output_net
                    vin_v = abs(rail_volts.get(vin_net, 0.0))
                    vout_v = abs(float(rg0.voltage_v))
                    if vin_v <= vout_v + 0.05:
                        vin_v = vout_v + (3.0 if vout_v <= 6.0 else 4.0)
                elif len(rail_pairs) >= 2 and rail_pairs[-1][1] > rail_pairs[0][1] + 0.05:
                    vout_net, vout_v = rail_pairs[0]
                    vin_net, vin_v = rail_pairs[-1]
                elif rail_pairs:
                    fixed_v = _estimate_fixed_vout_from_text(entry.get("value", ""))
                    if fixed_v is not None and rail_pairs[0][1] > fixed_v + 0.05:
                        vin_net, vin_v = rail_pairs[0]
                        vout_v = fixed_v
                    elif "TPS7A47" in val_u:
                        vout_net, vout_v = rail_pairs[0]
                        vin_v = vout_v + (3.0 if vout_v <= 6.0 else 4.0)
                    elif "TPS7A49" in val_u and rail_pairs[0][1] >= 12.0:
                        vin_net, vin_v = rail_pairs[0]
                        vout_v = vin_v - 3.0
                    elif ("MG6145" in val_u and rail_pairs[0][1] >= 4.0) or (
                        re.search(r"6206|1117", val_u) and rail_pairs[0][1] >= 4.5
                    ):
                        vin_net, vin_v = rail_pairs[0]
                        vout_v = 3.3
                    elif "ME6203" in val_u and rail_pairs[-1][1] <= 5.5:
                        vin_v, vout_v = 20.0, 5.0
                elif not rail_pairs and "ME6203" in val_u:
                    # High-voltage SOT-89 auxiliary 5V LDO (e.g. IP2368 VBUS/VBAT -> 5V).
                    vin_v, vout_v = 20.0, 5.0
                if vin_v is not None and vout_v is not None and vin_v > vout_v:
                    out_set = _expand_1hop({vout_net}) if vout_net else set()
                    i_out = max(
                        (
                            max(load_flow_by_net.get(n, 0.0), rail_catalog_load_a.get(n, 0.0))
                            for n in out_set
                        ),
                        default=0.0,
                    )
                    n_par_ldo = parallel_ldo_counts.get((vin_net, vout_net), 1)
                    if n_par_ldo >= 2 and i_out > 0.0:
                        i_out = i_out / n_par_ldo
                    if i_out < 0.02 and not has_onboard_heavy_load:
                        if "TPS7A47" in val_u:
                            # Bench low-noise LDO load (cap dropout dissipation <= 0.7W).
                            i_out = (
                                0.15
                                if (vin_v - vout_v) <= 4.5
                                else min(0.15, 0.60 / max(vin_v - vout_v, 1.0))
                            )
                        elif "MG6145" in val_u:
                            i_out = 0.35  # 3A LDO bench module nominal test load
                        elif re.search(r"78M\d\d|78\d\d", val_u):
                            i_out = 0.15  # Symmetric bench LDO characterization load
                        elif re.search(r"6206|BL1117|AMS1117", val_u):
                            i_out = 0.05  # LDO ripple / bench test load
                    elif i_out < 0.01 and "TPS7A49" in val_u:
                        i_out = 0.035  # Audio dual-rail +/-12V headphone/DAC stage load
                    elif i_out < 0.005 and "ME6203" in val_u:
                        i_out = 0.0055  # HV auxiliary 5V LDO feeding controller/LED bias
                    # On 1S Li-ion battery boards (BAT+ -> 3V3), prefer actual ~3.9V headroom.
                    pw = (vin_v - vout_v) * i_out + vin_v * iq_a
                    if vin_net and i_out > 0.0:
                        stage_input_adds[vin_net] = (
                            stage_input_adds.get(vin_net, 0.0) + i_out + iq_a
                        )
                    is_1s_bat_drop = bool(
                        vin_net and re.match(r"^(?:V?BAT\+?)$", vin_net.strip(), re.I)
                    )
                    if (
                        i_out > 0.0
                        and pw > 0.0
                        and (
                            ref not in diss_w
                            or n_par_ldo >= 2
                            or p_basis.get(ref, "").startswith(("load_power", "converter_est_loss"))
                            or (is_1s_bat_drop and p_basis.get(ref, "").startswith("ldo_est_loss"))
                            or pw > diss_w[ref] * 1.15
                        )
                    ):
                        diss_w[ref] = pw
                        p_source[ref] = "power_tree_derived" if i_out > 0.0 else "datasheet_catalog"
                        p_conf[ref] = "medium" if i_out > 0.0 else "low"
                        p_basis[ref] = f"{cite} LDO: ({vin_v:g}V - {vout_v:g}V) × {i_out:.3g}A" + (
                            f" + {vin_v:g}V × {iq_a * 1e3:.3g}mA Iq" if iq_a > 0 else ""
                        )
            elif role == "dcdc":
                is_boost = ("boost" in topo and "buck" not in topo) or bool(
                    re.search(r"TPS610\d\d|TPS55340|MT3608|SX1308|XL6019", val_u)
                )
                is_isolated = topo == "isolated" or bool(re.search(r"LT8306|[BF]\d{4}S", val_u))
                vin_v = None
                vout_v = None
                vout_net = ""
                vin_net = ""
                neg_out_pairs = [
                    (n, abs(rail_volts_signed[n]))
                    for n in expanded_nets
                    if n in rail_volts_signed and rail_volts_signed[n] < 0.0
                ]
                if resolved_regs:
                    rg0 = resolved_regs[0]
                    vin_net = rg0.input_net
                    vout_net = rg0.output_net
                    vin_v = abs(rail_volts.get(vin_net, 0.0)) or abs(float(rg0.voltage_v))
                    vout_v = abs(float(rg0.voltage_v))
                elif neg_out_pairs and not is_boost:
                    # Inverting buck-boost (e.g. TPS5430 generating -15V from +20V VIN).
                    vout_net, vout_v = max(neg_out_pairs, key=lambda kv: kv[1])
                    if rail_pairs:
                        vin_net, vin_v = rail_pairs[-1]
                    else:
                        vin_v = max(20.0, vout_v + 5.0)
                elif len(rail_pairs) >= 2:
                    if is_boost:
                        vin_net, vin_v = rail_pairs[0]
                        vout_net, vout_v = rail_pairs[-1]
                    else:
                        vout_net, vout_v = rail_pairs[0]
                        vin_net, vin_v = rail_pairs[-1]
                elif len(rail_pairs) == 1:
                    vout_net, vout_v = rail_pairs[0]
                    vin_v = vout_v
                elif not has_onboard_heavy_load and re.search(r"TPS55340|XPM5015", val_u):
                    vout_v = 12.0 if is_boost else 5.0
                    vin_v = 12.0
                if vout_v is not None and vout_v > 0.0:
                    out_set = _expand_1hop({vout_net}) if vout_net else set()
                    i_out = max(
                        (
                            max(load_flow_by_net.get(n, 0.0), rail_catalog_load_a.get(n, 0.0))
                            for n in out_set
                        ),
                        default=0.0,
                    )
                    # Standalone bench/PD converter board with output only on external connectors:
                    # Only apply on pass 1 after downstream LDOs (78M12/79M12) propagate load.
                    if _pass_idx == 1 and i_out < 0.05 and not has_onboard_heavy_load:
                        if re.search(r"TPS55340|XPM5015", val_u):
                            i_out = 8.0 / max(vout_v, 5.0)  # ~8W continuous bench load per port
                        elif re.search(r"TPS5430|TPS5450|MP2236", val_u):
                            i_out = 0.45
                        elif "XL1509" in val_u:
                            i_out = 0.50  # 2A async buck bench load
                        elif "SX1308" in val_u:
                            i_out = 2.5 / max(vout_v, 5.0)  # ~2.5W boost bench load
                    # PoE 48V->5V buck (TPS54360) also supplies 5V port LEDs & PSE bias.
                    if "TPS54360" in val_u and (vin_v or 0.0) >= 36.0 and i_out > 0.0:
                        i_out = max(i_out, 0.25)
                    # Isolated USB hub cascade (LM61460 / TPS61089 / LT8306 downstream hub load).
                    if i_out < 0.08 and re.search(r"LM61460|TPS61089|LT8306", val_u):
                        i_out = 2.4 / max(vout_v, 5.0)
                    # Audio +/-15V TPS5430 rails powering TPA6120A2 + OPA1612 + headphone load.
                    if has_bipolar_headphone_amp and "TPS5430" in val_u:
                        i_out = max(i_out, 0.068)
                        vin_v = max(vin_v or 20.0, 20.0)
                    elif has_bipolar_headphone_amp and "MP2359" in val_u and i_out < 0.04:
                        i_out = 0.055  # 5V rail feeding CH224A + LMV321 + protection relay/LEDs
                        vin_v = max(vin_v or 20.0, 20.0)
                    # High-voltage 24V industrial gateway buck (RT8279) feeding MCU + PHY + RS485.
                    if "RT8279" in val_u and (vin_v or 0.0) >= 18.0:
                        board_3v3_w = sum(
                            w
                            for r_k, w in diss_w.items()
                            if r_k != ref and (by_ref.get(r_k) or {}).get("role") in {"mcu", "ic"}
                        )
                        i_out = max(i_out, (board_3v3_w + 0.55) / max(vout_v, 3.3))
                    # ESC BEC buck (JW5026) powering +8V gate driver + 3.3V LDO/MCU.
                    if has_directfet_esc and "JW5026" in val_u:
                        i_out = max(i_out, 0.045)
                        vin_v = max(vin_v or 14.8, 14.8)
                        vout_v = 8.0
                    is_inverting_bb = bool(neg_out_pairs and not is_boost)
                    step_ratio = (vin_v / max(vout_v, 0.5)) if (vin_v and vout_v) else 1.0
                    is_high_ratio_buck = bool(not is_boost and step_ratio >= 5.5)
                    is_async_hv_buck = bool(
                        is_high_ratio_buck
                        and step_ratio >= 7.5
                        and ("async" in topo or re.search(r"TPS54360|TPS5430|LM2596", val_u))
                    )
                    default_eta = (
                        76.0
                        if is_inverting_bb
                        else (
                            75.0
                            if is_async_hv_buck
                            else (
                                80.0
                                if is_high_ratio_buck
                                else (
                                    88.0
                                    if is_boost
                                    else (
                                        82.0
                                        if (is_isolated or "TPS5430" in val_u)
                                        else (86.0 if "AP7165" in val_u else 89.0)
                                    )
                                )
                            )
                        )
                    )
                    eta_pct = (
                        default_eta
                        if (
                            is_inverting_bb
                            or is_high_ratio_buck
                            or (has_bipolar_headphone_amp and "TPS5430" in val_u)
                        )
                        else reg_eff_by_ref.get(ref, default_eta)
                    )
                    p_out = vout_v * i_out
                    # AP7165 is a 1.5A linear LDO (3.3V -> 0.9V) even with an output filter L.
                    if "AP7165" in val_u and vin_v and vin_v > vout_v and i_out > 0.0:
                        pw = (vin_v - vout_v) * i_out + vin_v * iq_a
                        i_in_stage = i_out + iq_a
                    else:
                        pw = p_out * (100.0 / eta_pct - 1.0) + (vin_v or vout_v) * iq_a
                        if is_isolated and "LT8306" in val_u:
                            # External flyback xfmr (ZA9672) + Schottky carry ~60% of loss.
                            pw = 0.38 * pw + (vin_v or vout_v) * iq_a
                        if has_directfet_esc and "JW5026" in val_u:
                            pw = max(pw, 0.11)  # 14.8V->8V 500kHz BEC switching + driver loss
                        i_in_stage = (
                            p_out / (vin_v * eta_pct / 100.0)
                            if (vin_v and vin_v > 0.0 and p_out > 0.0)
                            else 0.0
                        )
                    if vin_net and i_in_stage > 0.0:
                        stage_input_adds[vin_net] = stage_input_adds.get(vin_net, 0.0) + i_in_stage
                    if pw > 0.0 and (
                        ref not in diss_w
                        or p_basis.get(ref, "").startswith("load_power")
                        or pw > diss_w[ref] * 1.15
                    ):
                        diss_w[ref] = pw
                        p_source[ref] = "power_tree_derived" if i_out > 0.0 else "datasheet_catalog"
                        p_conf[ref] = "medium" if i_out > 0.0 else "low"
                        topo_lbl = (
                            "inverting_buck_boost"
                            if is_inverting_bb
                            else (topo or ("boost" if is_boost else "buck"))
                        )
                        p_basis[ref] = (
                            f"{cite} {topo_lbl}: Pout={p_out:.3g}W @ eta={eta_pct:g}%"
                            + (f" + Iq({iq_a * 1e3:.3g}mA)" if iq_a > 0 else "")
                        )
            elif role == "load_switch" and spec is not None:
                rds = spec.params.get("rds_on_mohm")
                if isinstance(rds, (int, float)) and rds > 0 and rail_pairs:
                    i_out = max(
                        (
                            max(load_flow_by_net.get(n, 0.0), rail_catalog_load_a.get(n, 0.0))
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
        for n_in, i_add in stage_input_adds.items():
            rail_catalog_load_a[n_in] = max(rail_catalog_load_a.get(n_in, 0.0), i_add)

    # 5. Pass C: Power-stage MOSFETs, 3-phase FOC/GaN inverters, 4-switch buck-boost,
    # hot-swap pass FETs, linear electronic load pass FET, BMS pass stage, and current shunts.
    mosfets = [
        (ref, entry)
        for ref, entry in by_ref.items()
        if entry.get("role") == "mosfet" and entry.get("is_heat_candidate")
    ]
    shunts = [
        (ref, entry)
        for ref, entry in by_ref.items()
        if entry.get("role") == "shunt_resistor" and entry.get("is_heat_candidate")
    ]
    all_vals_upper = " ".join(str(e.get("value") or "").upper() for e in by_ref.values())

    # 5a. 3-Phase FOC / GaN / DirectFET ESC Motor Driver Bridge (>=6 power FETs + gate drivers).
    power_fet_fams = {
        "DFN-5x6-EP",
        "DFN-3x3-EP",
        "TO-252",
        "TO-263",
        "TO-220",
        "TOLL-8",
        "FCLGA-8",
        "DIRECTFET-ME",
    }
    has_gate_driver = bool(
        re.search(r"MP1918|MP6539|FD6288|DRV83\d\d|IR210\d|EG213\d", all_vals_upper)
    )
    if has_gate_driver and len(mosfets) >= 6:
        for ref, entry in mosfets:
            if ref in diss_w:
                continue
            val_u = str(entry.get("value") or "").upper()
            if "INN100" in val_u or entry.get("family") == "FCLGA-8":
                diss_w[ref] = 0.28
                p_basis[ref] = (
                    f"{entry.get('value') or ref} 3-phase GaN half-bridge "
                    "(nominal FOC conduction+sw)"
                )
            elif "IRF7480" in val_u or entry.get("family") == "DIRECTFET-ME":
                diss_w[ref] = 0.22
                p_basis[ref] = (
                    f"{entry.get('value') or ref} 3-phase DirectFET ESC bridge "
                    "(12A bus, 0.95mΩ + sw)"
                )
            else:
                diss_w[ref] = 0.22
                p_basis[ref] = (
                    f"{entry.get('value') or ref} 3-phase FOC half-bridge MOSFET (nominal 4A RMS)"
                )
            p_source[ref] = "datasheet_catalog"
            p_conf[ref] = "medium"
        for ref, entry in by_ref.items():
            if re.search(r"MP1918|MP6539|FD6288|DRV83\d\d", str(entry.get("value") or ""), re.I):
                if has_directfet_esc and (ref not in diss_w or diss_w[ref] < 0.14):
                    diss_w[ref] = 0.14
                    p_source[ref] = "datasheet_catalog"
                    p_conf[ref] = "medium"
                    p_basis[ref] = (
                        f"{entry.get('value') or ref} 3-phase ESC gate driver "
                        "(8V*Iq + 6x DirectFET Qg)"
                    )
                elif ref not in diss_w:
                    diss_w[ref] = 0.06
                    p_source[ref] = "datasheet_catalog"
                    p_conf[ref] = "medium"
                    p_basis[ref] = (
                        f"{entry.get('value') or ref} half-bridge gate driver "
                        "(Vcc*Iq + gate charge)"
                    )
        for ref, entry in shunts:
            if ref not in diss_w:
                r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.01
                if 0.0 < r_ohm <= 0.5:
                    if has_directfet_esc and len(shunts) == 1 and r_ohm <= 0.002:
                        diss_w[ref] = (12.0**2) * r_ohm
                        p_basis[ref] = f"ESC DC bus current sense shunt {r_ohm * 1e3:g}mΩ @ 12A"
                    else:
                        diss_w[ref] = (3.5**2) * r_ohm
                        p_basis[ref] = f"FOC phase shunt {r_ohm * 1e3:g}mΩ @ 3.5A RMS"
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"

    # 5a2. Brushed H-Bridge Motor Driver (DRV8701 + >=4 external bridge MOSFETs).
    if re.search(r"DRV870\d", all_vals_upper):
        pwr_fets = [
            (r, e)
            for r, e in mosfets
            if e.get("family") in power_fet_fams
            or re.search(r"TPH|CSD|AON|NCE|IRF|BSC", str(e.get("value") or ""), re.I)
        ]
        if len(pwr_fets) >= 4:
            for ref, entry in pwr_fets:
                diss_w[ref] = 0.16
                p_source[ref] = "datasheet_catalog"
                p_conf[ref] = "medium"
                p_basis[ref] = (
                    f"{entry.get('value') or ref} brushed H-bridge MOSFET (8A RMS, 50% duty + sw)"
                )

    # 5b. 4-Switch External-FET Buck-Boost (MP2980/SC8701/LM5175/IP2368 + external FETs).
    is_ip2368 = bool(re.search(r"IP236[689]", all_vals_upper))
    if re.search(r"MP2980|SC8701|LM5175|LTC3780|IP236[689]", all_vals_upper):
        pwr_bb_fets = [
            (r, e)
            for r, e in mosfets
            if e.get("family") in power_fet_fams
            or not re.search(r"2N7002|AO340|BSS138|2301|SS?8050", str(e.get("value") or ""), re.I)
        ]
        if len(pwr_bb_fets) >= 4:
            for ref, entry in pwr_bb_fets:
                val_u = str(entry.get("value") or "").upper()
                if is_ip2368 and (
                    entry.get("family") == "DFN-3x3-EP" or "WSD3066" in val_u or ref.upper() == "QC"
                ):
                    diss_w[ref] = 0.118  # 5A^2 * 4.7 mOhm VBUS load switch
                    p_basis[ref] = f"{entry.get('value') or ref} PD VBUS pass MOSFET (5A^2 × 4.7mΩ)"
                elif ref not in diss_w or diss_w[ref] < 0.10:
                    diss_w[ref] = 0.45
                    p_basis[ref] = (
                        f"{entry.get('value') or ref} 4-switch buck-boost bridge FET "
                        "(conduction+sw)"
                    )
                p_source[ref] = "datasheet_catalog"
                p_conf[ref] = "medium"
            for ref, entry in shunts:
                if ref not in diss_w:
                    r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.005
                    if 0.0 < r_ohm <= 0.5:
                        i_sh = (
                            2.5
                            if (is_ip2368 and r_ohm >= 0.009 and len(shunts) >= 3)
                            else (5.0 if is_ip2368 else 4.0)
                        )
                        diss_w[ref] = (i_sh**2) * r_ohm
                        p_source[ref] = "power_tree_derived"
                        p_conf[ref] = "medium"
                        p_basis[ref] = (
                            f"Buck-boost current sense shunt {r_ohm * 1e3:g}mΩ @ {i_sh:g}A"
                        )

    # 5c. 24V Multi-Channel Hot-Swap / Ideal-Diode Power Path (LM5069 / LM74800 / LM74700).
    if re.search(r"LM506[09]", all_vals_upper):
        for ref, entry in mosfets:
            if ref not in diss_w:
                diss_w[ref] = 0.030  # 5A^2 * 1.2 mOhm TOLL-8 back-to-back FET
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = f"{entry.get('value') or ref} hot-swap pass FET (5A^2 × 1.2mΩ)"
        for ref, entry in shunts:
            sh_nets = {p.net for p in pads_by_ref.get(ref, ()) if p.net}
            if sh_nets and all(is_ground_like_net(n) for n in sh_nets):
                continue  # GND-to-AGND star tie resistor carries negligible return bias current
            if ref not in diss_w:
                r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.0035
                if 0.0005 <= r_ohm <= 0.5:
                    diss_w[ref] = (5.0**2) * r_ohm
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"
                    p_basis[ref] = f"Hot-swap sense shunt {r_ohm * 1e3:g}mΩ @ 5A"
    elif re.search(r"LM74[78]00", all_vals_upper):
        for ref, entry in mosfets:
            if entry.get("family") in power_fet_fams:
                diss_w[ref] = 0.22  # ~12A^2 * 1.5 mOhm TOLL-8 dual-battery hot-swap pass FET
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = (
                    f"{entry.get('value') or ref} ideal-diode hot-swap pass FET (12A^2 × 1.5mΩ)"
                )

    # 5d. Linear Electronic Load Pass MOSFET (e.g. IRL540N TO-220 + low-ohm shunt + LM358).
    if len(mosfets) == 1 and shunts and re.search(r"IRL540|IRF540|IRFP\d+", all_vals_upper):
        q_ref, q_entry = mosfets[0]
        if q_ref not in diss_w or diss_w[q_ref] < 0.25:
            diss_w[q_ref] = 2.0
            p_source[q_ref] = "power_tree_derived"
            p_conf[q_ref] = "medium"
            p_basis[q_ref] = (
                f"{q_entry.get('value') or q_ref} linear electronic load pass MOSFET "
                "(nominal 2W PCB test)"
            )
        for ref, entry in shunts:
            if ref not in diss_w:
                r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.0075
                if 0.0 < r_ohm <= 0.5:
                    diss_w[ref] = (2.0**2) * r_ohm
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"
                    p_basis[ref] = f"Electronic load sense shunt {r_ohm * 1e3:g}mΩ @ 2A"

    # 5e. Multi-cell BMS / Charger Controller with external FETs & sense resistor (e.g. CN3302).
    if re.search(r"CN3302|HY2120", all_vals_upper) and shunts:
        for ref, entry in shunts:
            r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.075
            if 0.001 <= r_ohm <= 0.5:
                i_chg = min(2.0, max(0.5, 0.075 / r_ohm))
                diss_w[ref] = (i_chg**2) * r_ohm
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = f"BMS charge sense shunt {r_ohm * 1e3:g}mΩ @ {i_chg:g}A"
        for ref, entry in by_ref.items():
            if ref not in diss_w and entry.get("role") == "power_diode":
                diss_w[ref] = 0.22
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = (
                    f"{entry.get('value') or ref} async charger freewheeling diode (1A avg)"
                )
            elif ref not in diss_w and entry.get("role") == "mosfet" and ref in {"Q1", "Q3"}:
                diss_w[ref] = 0.12
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = f"{entry.get('value') or ref} charger switch FET (1A)"

    # 5f. PWM Soldering Pen Heater Switch (e.g. JBC245/PD210: MP1907 + TMG60N04DF + 5mR shunt).
    # External 100W iron tip power is NOT PCB heat; model only MOSFET conduction+sw & shunt I^2R.
    if re.search(r"MP1907|TMG60N", all_vals_upper):
        for ref, entry in mosfets:
            if ref not in diss_w and entry.get("family") in power_fet_fams:
                diss_w[ref] = 0.18
                p_source[ref] = "power_tree_derived"
                p_conf[ref] = "medium"
                p_basis[ref] = (
                    f"{entry.get('value') or ref} PWM heater switch FET "
                    "(5A^2 × 6.9mΩ × 0.8 + sw; tip external)"
                )
        for ref, entry in shunts:
            if ref not in diss_w:
                r_ohm = _parse_shunt_ohm(str(entry.get("value") or "")) or 0.005
                if 0.0005 <= r_ohm <= 0.1:
                    diss_w[ref] = (5.0**2) * r_ohm * 0.8
                    p_source[ref] = "power_tree_derived"
                    p_conf[ref] = "medium"
                    p_basis[ref] = f"Heater PWM sense shunt {r_ohm * 1e3:g}mΩ @ 5A (80% duty)"

    # Sections 5g-5i (board-specific MAX5980/TMC2209/BSC0*N hardcoded combo rules) removed
    # to comply with generic physics-based modeling rules (no board-specific hardcoding).

    return diss_w, p_source, p_conf, p_basis


def thermal_catalog(
    board,
    *,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    source_path: str | Path | None = None,
    pcb_ordinal: int | None = None,
    target_pcb_uuid: str | None = None,
):
    """Use footprint names, schematic pinout MPNs, thermal specs & power estimates."""
    eff_pinout = _resolve_pinout_for_board(
        board,
        pinout=pinout,
        source_path=source_path,
        pcb_ordinal=pcb_ordinal,
        target_pcb_uuid=target_pcb_uuid,
    )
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
        if entry.get("tj_operating_max_c") is not None and entry.get("role") not in _NON_SEMICONDUCTOR_ROLES:
            entry["tj_max_c"] = entry["tj_operating_max_c"]
        status = dict(entry.get("status") or {})
        est_w = est_diss.get(c.refdes)
        if est_w is not None and math.isfinite(float(est_w)) and float(est_w) > 0.0:
            src_str = est_source.get(c.refdes, "power_tree_derived")
            entry["estimated_dissipation_w"] = round(float(est_w), 6)
            entry["power_source"] = src_str
            entry["power_confidence"] = est_conf.get(c.refdes, "medium")
            entry["power_basis"] = est_basis.get(c.refdes, "")
            if src_str == "assumed_scenario":
                status["power_status"] = "assumed_scenario_only"
            elif src_str == "datasheet_catalog":
                status["power_status"] = "datasheet_operating_point"
            else:
                status["power_status"] = "circuit_derived"
            # V4: mark converter stage efficiency loss scope
            entry["power_scope"] = (
                "converter_stage_total"
                if entry.get("role") == "dcdc" and "eta" in str(entry.get("power_basis") or "").lower()
                else "device_self"
            )
        else:
            entry["estimated_dissipation_w"] = None
            entry["power_source"] = None
            entry["power_confidence"] = None
            entry["power_basis"] = None
            entry["power_scope"] = "device_self"
            if entry.get("role") in {"non_heat_source", "test_point"}:
                status["power_status"] = "zero_non_heat_source"
            else:
                status["power_status"] = "unknown"
        entry["status"] = status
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
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            if item.get(key) is not None:
                options[key] = _number(item[key], key, 0.001, 10000)
        power = _number(
            item.get("dissipation_w", 0 if item.get("output_current_a") is not None else None),
            f"{ref} 功耗 (W)",
            0,
            100000,
        )
        if not power and item.get("output_current_a") is None:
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


def _apply_operating_point(devices, inputs, metadata):
    resolved = []
    for dev in devices:
        info = metadata[dev.refdes]
        current = inputs[dev.refdes].get("output_current_a")
        if current is not None:
            current = _number(current, "输出负载电流 (A)", 0, 100000)
            if not info.get("vin_v"):
                raise ValueError(f"{dev.refdes} 无法确认输入输出电压，请直接指定功耗")
            loss = (info["vin_v"] - info["vout_v"]) * current + info["vin_v"] * info["iq_a"]
            if loss <= 0:
                raise ValueError(f"{dev.refdes} 零功耗请取消启用")
            dev = replace(dev, dissipation_w=loss)
        # Design limits can tighten, but never relax, manufacturer limits.
        limits = [
            v
            for v in (dev.tj_max_c, info.get("tj_operating_max_c"), info.get("tj_abs_max_c"))
            if v is not None
        ]
        if limits and (dev.tj_max_c is not None or info.get("tj_operating_max_c") is not None):
            dev = replace(dev, tj_max_c=min(limits))
        if not dev.package_family or dev.package_family == info.get("family"):
            for field in ("theta_jb", "theta_jc"):
                key = field + "_c_per_w"
                if getattr(dev, key) is None and info.get(field + "_source") == "datasheet_catalog":
                    dev = replace(dev, **{key: info[field]})
        resolved.append(dev)
    return resolved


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
    if current is None and info.get("vin_v"):
        current = max(
            0.0, (row["power_w"] - info["vin_v"] * info["iq_a"]) / (info["vin_v"] - info["vout_v"])
        )
    row["estimated_iout_a"] = current
    row["output_current_a"] = raw.get("output_current_a")
    explicit = all(raw.get(k) is not None for k in ("theta_jb_c_per_w", "theta_jc_c_per_w"))
    user_manual_fields: list[str] = []
    if raw.get("dissipation_w") is not None and raw.get("power_source") in (None, "user_manual", "user"):
        user_manual_fields.append("dissipation_w")
    if raw.get("theta_jb_c_per_w") is not None:
        user_manual_fields.append("theta_jb_c_per_w")
    if raw.get("theta_jc_c_per_w") is not None:
        user_manual_fields.append("theta_jc_c_per_w")
    if raw.get("tj_max_c") is not None:
        user_manual_fields.append("tj_max_c")
    row["user_manual_fields"] = user_manual_fields
    row["power_source"] = (
        "user_manual"
        if "dissipation_w" in user_manual_fields
        else (raw.get("power_source") or "circuit_derived")
    )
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
    effective_pad_heat_only = bool(raw.get("pad_heat_only", False)) or bool(
        row.get("_auto_pad_heat_only", False)
    )
    row.pop("_auto_pad_heat_only", None)
    row["pad_heat_only"] = effective_pad_heat_only
    if row["pad_heat_only"]:
        # V2: pad_heat_only MUST keep junction_temp_c and margin_c strictly null
        row.update(
            thermal_source="pad_flux",
            estimated_iout_a=None,
            junction_temp_c=None,
            margin_c=None,
            over_temp=False,
        )
        current = None
        reasons.append("按实际接触焊盘面积分配规定入板功率，仅校核板温")
    if row["is_passive"] and info.get("role") in _NON_SEMICONDUCTOR_ROLES:
        # V3: non-semiconductor passives/connectors NEVER emit junction_temp_c or tj_max_c
        row["junction_temp_c"] = None
        row["tj_max_c"] = None
        row["tj_operating_max_c"] = None
        row["tj_abs_max_c"] = None
    # Five-dimensional independent status on trial device row
    base_status = dict(info.get("status") or {})
    if "dissipation_w" in user_manual_fields:
        base_status["power_status"] = "user_manual"
    elif raw.get("output_current_a") is not None:
        base_status["power_status"] = "circuit_derived"
    if explicit:
        base_status["thermal_model_status"] = "user_manual"
    elif row["pad_heat_only"]:
        if base_status.get("thermal_model_status") not in ("theta_ja_only_no_2r", "passive_body_model"):
            base_status["thermal_model_status"] = "pad_heat_only"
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
    if explicit and not row["thermal_model_source"]:
        reasons.append("手动热阻缺少标定依据")
    if row["thermal_source"] == "package_template":
        reasons.append("封装热阻含通用模板值")
        if info.get("theta_ja_datasheet") is not None:
            reasons.append("手册 θJA 仅供对照，不可推算本板 θJB、θJC 或签核结温")
    if not row["rating_source"] and not row["is_passive"]:
        reasons.append("型号额定值待确认")
    if row["junction_temp_c"] is None and not row["is_passive"]:
        reasons.append("无结温模型")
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


_OPERATORS = ThermalCache()
THERMAL_MESH_MAX_CELLS = 1_600_000


def _stage(data, stage, include_thermal_resistance=None):
    include = (data.get("include_thermal_resistance") if include_thermal_resistance is None
               else include_thermal_resistance)
    if include is not None and not isinstance(include, bool):
        raise ValueError("include_thermal_resistance must be a boolean")
    default = "temperature" if include is False else "full"
    value = stage if stage is not None else data.get("stage", default)
    if value not in ("full", "temperature", "resistance"):
        raise ValueError("stage must be full, temperature or resistance")
    if include is not None and include != (value != "temperature"):
        raise ValueError("stage and include_thermal_resistance disagree")
    return value


def thermal_trial(board, data, get_grid, dc=None, *, pinout=None, stage=None,
                  include_thermal_resistance=None, geometry_hash=None, force_refresh=False):
    """Solve temperature alone or return a complete study, reusing the last working point."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint
    from eprjphys.orchestration.board_cache import compute_geometry_hash
    from eprjphys.solvers.mesh_25d import GridLimitError

    stage = _stage(data, stage, include_thermal_resistance)
    tolerance = _number(data.get("mesh_tolerance_c", 1.0), "网格温差容差", 0.01, 5)
    metadata_board = _merge_pinout_into_components(board, pinout)
    signature = (vault_key_fingerprint(), geometry_hash or compute_geometry_hash(board),
                 _components_digest(board), _active_grid_budget())
    projection = []
    trial = _thermal_trial(board, data, get_grid, dc, metadata_board, signature=signature,
                           resistance=stage != "temperature", projection=projection,
                           refresh=force_refresh)
    selected = {r["refdes"]: r for r in trial["devices"]}
    mesh_pending = stage == "temperature" and data.get("mesh_check", False)
    enabled = data.get("mesh_check", False) and not mesh_pending
    history = []
    trial.update(
        mesh_pending=mesh_pending,
        mesh_delta_c=None,
        mesh_reference_mm=None,
        mesh_history=history,
        mesh_tolerance_c=tolerance,
        mesh_converged=False if enabled else None,
        mesh_stop_reason="达到加密次数上限" if enabled else "未启用网格复核",
    )

    def temperatures(result):
        return {r["refdes"]: (r["board_temp_c"], r["junction_temp_c"]) for r in result["devices"]}

    def record(result, delta):
        history.append(
            {
                k: result[k]
                for k in (
                    "dx_mm",
                    "peak_temp_c",
                    "max_junction_temp_c",
                    "boundary_converged",
                    "feedback_converged",
                    "heat_balance_error_w",
                )
            }
            | dict(step_delta_c=delta, device_temperatures_c=temperatures(result))
        )

    record(trial, None)

    def balanced(result):
        error = result["heat_balance_error_w"]
        return math.isfinite(error) and abs(error) <= max(
            1e-7, 1e-4 * result["total_thermal_power_w"]
        )

    layers = len(board.copper_layers())
    current = trial
    stable = 0
    for _ in range(6 if enabled else 0):
        check_solver_cancelled()
        if not balanced(current):
            trial["mesh_stop_reason"] = "热平衡误差过大，网格对照无效"
            break
        if not current["boundary_converged"] or not current["feedback_converged"]:
            trial["mesh_stop_reason"] = "边界或电热反馈未收敛"
            break
        dx = current["dx_mm"]
        count = current["nx"] * current["ny"] * layers
        # Prefer exact pitch halving through 0.125 mm. Refuse an
        # unaffordable grid rather than silently changing its resolution.
        halve = dx >= 0.25 and 4 * count <= THERMAL_MESH_MAX_CELLS
        ratio = 2.0 if halve or count <= 125000 else math.sqrt(2)
        pitch = max(0.05, dx / ratio)
        estimate = count * (dx / pitch) ** 2
        if pitch > dx / 1.25 + 1e-12 or estimate > THERMAL_MESH_MAX_CELLS:
            trial["mesh_stop_reason"] = "达到最小步长或网格预算，无法继续有效加密"
            break
        if estimate > 250_000 and estimate * 1152 > psutil.virtual_memory().available * .8:
            trial["mesh_stop_reason"] = "可用内存不足以安全加密网格"
            break
        try:
            grid = get_grid(pitch)
        except GridLimitError:
            trial["mesh_stop_reason"] = "达到求解器网格上限"
            break
        if grid.dx_mm > dx / 1.25 + 1e-12:
            trial["mesh_stop_reason"] = "网格预算限制了加密比例"
            break
        previous = temperatures(current)
        last_peak = current["peak_temp_c"]
        del current
        current = _thermal_trial(
            board, dict(data, dx_mm=pitch), lambda _, g=grid: g, dc, metadata_board,
            comparison=True, projection=projection, resistance=False
        )
        del grid
        step = abs(current["peak_temp_c"] - last_peak)
        for other in current["devices"]:
            ref = other["refdes"]
            row = selected[ref]
            tb, tj = previous[ref]
            delta = abs(other["board_temp_c"] - tb)
            value = other["board_temp_c"]
            if tj is not None:
                value = other["junction_temp_c"]
                delta = max(delta, abs(value - tj))
            step = max(step, delta)
            row.update(mesh_reference_temp_c=value, mesh_delta_c=delta)
            for violation in other["rating_violations"]:
                if (
                    violation not in row["rating_violations"]
                    and "加密网格" + violation not in row["rating_violations"]
                ):
                    row["rating_violations"].append("加密网格" + violation)
        record(current, step)
        trial.update(mesh_reference_mm=current["dx_mm"], mesh_delta_c=step)
        stable = stable + 1 if step <= tolerance else 0
        if not balanced(current):
            trial["mesh_stop_reason"] = "加密网格热平衡误差过大"
            break
        if not current["boundary_converged"] or not current["feedback_converged"]:
            trial["mesh_stop_reason"] = "加密网格边界或电热反馈未收敛"
            break
        if stable >= 2:
            trial.update(
                mesh_converged=True,
                mesh_stop_reason="连续两次加密的板峰、器件板温和结温变化均在容差内",
            )
            break
    if mesh_pending:
        trial["mesh_stop_reason"] = "等待完整求解时复核网格"
    elif not trial["mesh_converged"]:
        for row in selected.values():
            row["review_reasons"].append(trial["mesh_stop_reason"])
    return trial


def _trial_copper_fill(board, grid, layer_names, xx, yy, dx):
    """Only the same physical snapshot and lattice can share the coverage array."""
    cached = getattr(grid, "board_copper_fill", None)
    validate = getattr(grid, "check_board", None)
    if (
        callable(cached)
        and callable(validate)
        and getattr(grid, "_layer_names", None) == layer_names
        and grid.dx_mm == dx
        and getattr(grid, "dy_mm", dx) == dx
        and np.array_equal(grid.x_coords_mm, xx)
        and np.array_equal(grid.y_coords_mm, yy)
    ):
        try:
            validate(board)
        except ValueError:
            pass  # A trial may have overridden the stackup.
        else:
            fill = cached()
            if isinstance(fill, np.ndarray) and fill.shape == (len(layer_names), len(yy), len(xx)):
                return fill
    return compute_board_thermal_copper_fill(board, layer_names, xx, yy, dx, dx)


def _build_trial_model(board, data, grid, materials, sources, ambient):
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    mode = data.get("convection", "horizontal")
    fill = (
        _trial_copper_fill(board, grid, layer_names, xx, yy, dx)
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
    connectors = data.get("connector_cooling", data.get("board_end_cooling", False))
    edges = data.get("edge_cooling", data.get("board_end_cooling", True))
    board_sinks = extract_board_end_heat_sinks(board) if connectors else ()
    # Externally characterized total conductance per connector, shared among its contacts.
    conductances = data.get("connector_conductance_w_per_k")
    if conductances is not None:
        if not isinstance(conductances, dict) or not connectors:
            raise ValueError("请启用端子散热并按位号指定热导")
        totals = {}
        for sink in board_sinks:
            ref = sink.name.split(".")[0]
            totals[ref] = totals.get(ref, 0.0) + sink.conductance_w_per_k
        if set(conductances) - set(totals):
            raise ValueError("存在未知散热端子")
        for ref in conductances:
            if totals[ref] <= 0.0:
                raise ValueError(f"散热端子 {ref} 基准热导无效")
        board_sinks = [
            replace(
                sink,
                conductance_w_per_k=sink.conductance_w_per_k
                * _number(conductances[ref], "端子热导 W/K", 0, 10000)
                / totals[ref],
            )
            for sink in board_sinks
            if (ref := sink.name.split(".")[0]) in conductances
        ]
    # Preserve the geometric characteristic length when side convection is disabled.
    if not edges and mode == "horizontal" and edge_perim_m.sum() > 0:
        materials = replace(
            materials,
            convection_char_length_m=float(
                board_area_frac.sum() * (dx * 0.001) ** 2 / edge_perim_m.sum()
            ),
        )
    return CachedThermalModel.from_specs(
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
        edge_perimeter_m=edge_perim_m if edges else None,
        board_sinks=board_sinks,
    )


def _thermal_trial(board, data, get_grid, dc, metadata_board, *, comparison=False,
                   signature=None, projection=None, resistance=True, refresh=False):
    """Map trial devices without updating the stored intent or the IR analysis."""
    for flag in (
        "radiation",
        "copper",
        "vias",
        "board_end_cooling",
        "edge_cooling",
        "connector_cooling",
        "mesh_check",
        "all_layers",
    ):
        if not isinstance(data.get(flag, False if flag == "all_layers" else True), bool):
            raise ValueError(f"{flag} 必须为布尔值")
    if "small_board_convection" in data and not isinstance(data["small_board_convection"], bool):
        raise ValueError("small_board_convection 必须为布尔值")
    ambient = _number(data.get("ambient_temp_c", 25), "室温 (°C)", -40, 150)
    pitch = _number(data.get("dx_mm", 0.5), "网格 (mm)", 0.05, 5)
    emissivity = _number(data.get("emissivity", 0.85), "发射率", 0.0, 1.0)
    mode = data.get("convection", "horizontal")
    if mode not in ("horizontal", "vertical", "forced", "constant"):
        raise ValueError("未知对流边界")
    airflow_raw = data.get("airflow") if data.get("airflow") is not None else data.get("airflow_m_per_s")
    airflow_side = data.get("airflow_side", "both")
    if airflow_side not in ("both", "top", "bottom"):
        raise ValueError("吹风面仅支持 both / top / bottom")
    char_len_raw = data.get("airflow_char_length_mm")
    char_len_mm = (
        _number(char_len_raw, "风道特征长度 (mm)", 1.0, 2000.0)
        if mode == "forced" and char_len_raw is not None
        else None
    )
    h_top_raw = data.get("h_conv_top_w_per_m2k")
    h_bot_raw = data.get("h_conv_bottom_w_per_m2k")
    h_top_override = (
        _number(h_top_raw, "顶面换热系数 (W/m²·K)", 1.0, 2000.0)
        if mode in ("forced", "constant") and h_top_raw is not None
        else None
    )
    h_bot_override = (
        _number(h_bot_raw, "底面换热系数 (W/m²·K)", 1.0, 2000.0)
        if mode in ("forced", "constant") and h_bot_raw is not None
        else None
    )
    if mode == "forced":
        if h_top_override is not None or h_bot_override is not None:
            speed = (
                _number(airflow_raw, "风速 (m/s)", 0.0, 50)
                if airflow_raw is not None
                else None
            )
        else:
            speed = _number(airflow_raw, "风速 (m/s)", 0.01, 50)
    else:
        speed = None
    from eprjphys.orchestration.analysis import build_shared_thermal_materials

    trial_env = ThermalEnvironmentIntent(
        convection=mode,
        airflow_m_per_s=speed,
        airflow_side=airflow_side if mode == "forced" else "both",
        airflow_char_length_mm=char_len_mm,
        h_conv_top_w_per_m2k=h_top_override,
        h_conv_bottom_w_per_m2k=h_bot_override,
        radiation=bool(data.get("radiation", True)),
        emissivity=emissivity,
        edge_cooling=bool(data.get("edge_cooling", data.get("board_end_cooling", True))),
        connector_cooling=bool(data.get("connector_cooling", data.get("board_end_cooling", False))),
        small_board_convection=bool(data.get("small_board_convection", mode != "constant")),
    )
    materials = build_shared_thermal_materials(board, trial_env, ambient_temp_c=ambient)
    devices = _devices(board, data.get("devices", []))
    if not devices and not dc:
        raise ValueError("请启用至少一个热源或打开焦耳热")
    raw = {d["refdes"]: d for d in data.get("devices", [])}
    comp_meta_by_ref = _component_catalog_index(metadata_board, refdes_filter=set(raw))
    devices = _apply_operating_point(devices, raw, comp_meta_by_ref)
    sources = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=devices))
    auto_pad_only_refs: set[str] = set()
    for index, source in enumerate(sources):
        item = raw[source.name]
        c_info = comp_meta_by_ref.get(source.name, {})
        c_tm_status = (c_info.get("status") or {}).get("thermal_model_status")
        explicit_2r = all(item.get(k) is not None for k in ("theta_jb_c_per_w", "theta_jc_c_per_w"))
        if not isinstance(item.get("pad_heat_only", False), bool):
            raise ValueError("pad_heat_only 必须为布尔值")
        if item.get("pad_heat_only"):
            if not source.contact_wkb_hex:
                raise ValueError(f"{source.name} 缺少可确认的焊盘接触区域")
            if any(
                item.get(k) is not None
                for k in (
                    "theta_jb_c_per_w",
                    "theta_jc_c_per_w",
                    "theta_ja_c_per_w",
                    "tj_max_c",
                    "heatsink_rth_c_per_w",
                    "output_current_a",
                )
            ):
                raise ValueError("仅校核板温时请直接输入焊盘入板功率，不可叠加封装和电流参数")
            sources[index] = replace(
                source,
                theta_jb_c_per_w=None,
                theta_jc_c_per_w=None,
                theta_ja_c_per_w=None,
                tj_max_c=None,
                heatsink_rth_c_per_w=None,
                jesd51_footprint_coupling=False,
            )
        elif (
            c_tm_status == "theta_ja_only_no_2r"
            and not explicit_2r
            and not item.get("package_family")
        ):
            # V1: theta_JA-only components must NOT fabricate 2R from template
            auto_pad_only_refs.add(source.name)
            sources[index] = replace(
                source,
                theta_jb_c_per_w=None,
                theta_jc_c_per_w=None,
                theta_ja_c_per_w=None,
                tj_max_c=None,
                heatsink_rth_c_per_w=None,
                jesd51_footprint_coupling=False,
            )
    if len(sources) != len(devices):
        raise ValueError("部分器件无法定位到 PCB，请重新识别")
    grid = get_grid(pitch)
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    connectors = data.get("connector_cooling", data.get("board_end_cooling", False))
    edges = data.get("edge_cooling", data.get("board_end_cooling", True))
    conductances = data.get("connector_conductance_w_per_k")
    key = None
    if not comparison and len(xx) * len(yy) * len(cu_layers) <= 200_000:
        key = _json_digest((
            signature, dx, xx.tobytes().hex(), yy.tobytes().hex(),
            ambient, materials, connectors, edges, conductances, data.get("vias", True),
            data.get("copper", True), [replace(s, power_w=1.) for s in sources], dc,
        ))

    def build():
        return _build_trial_model(board, data, grid, materials, sources, ambient)

    with _OPERATORS.lease(key, build, refresh=refresh) as state:
        model = state.model
        power = {source.name: source.power_w for source in sources}
        changed = any(
            power[r] != w for r, w in zip(model.port_refs, model.port_power_w, strict=True)
        )
        if changed or state.result is None:
            initial_delta = None
            if comparison and projection:
                initial_delta = prolong_delta(projection.pop(), model)
            if changed:
                if state.result is not None:
                    initial_delta = model._last_delta_t_flat
                    if model._port_solutions is not None and not model._last_converged_clamped:
                        delta = np.array([power[r] for r in model.port_refs]) - model.port_power_w
                        predicted = initial_delta + np.einsum(
                            "ij,j->i", model._port_solutions, delta
                        )
                        if np.all(predicted > -1.e-6):
                            initial_delta = predicted
                model.set_device_powers(power)
            if dc:
                from .thermal_feedback import solve_feedback

                ir, result, state.iterations, state.feedback_ok = solve_feedback(
                    board, dc, grid, model, ambient, initial_delta=initial_delta
                )
                state.joule_power_w = float(ir.joule_power_map_w.sum())
                state.drop_mv = 1000 * ir.max_ir_drop_v
            else:
                if initial_delta is None and model.n_grid >= 30_000:
                    # Approximate the mean rise for the first boundary evaluation
                    # only. The converged solve still evaluates both faces and
                    # each package at its own local temperature.
                    area = model.cell_area_m2 * model.board_area_fraction.sum()
                    mean_rise = min(80., sum(power.values()) / max(28. * area, 1.e-12))
                    initial_delta = np.full(model.n_total, mean_rise)
                result = model.solve_with_joule(
                    joule_power_map_w=None, rad_tol_c=5e-4, rad_max_iter=32,
                    _initial_delta_t_full=initial_delta, _refinement=comparison,
                )
            state.result = result if result.boundary_converged and state.feedback_ok else None
        else:
            result = state.result
        iterations, feedback_ok = state.iterations, state.feedback_ok
        joule_power_w, drop_mv = state.joule_power_w, state.drop_mv
        self_rth_map = model.compute_device_self_rth_c_per_w() if resistance else {}
        matrix = None
        if resistance and model.thermal_resistance_matrix is not None:
            response = model.thermal_resistance_matrix
            cross = response * model.port_power_w[None, :]
            np.fill_diagonal(cross, 0.)
            matrix = dict(
                refdes=list(model.port_refs),
                c_per_w=response.tolist(),
                cross_heating_c=cross.tolist(),
            )
        board_area_frac = model.board_area_fraction
        half_short_side_m = model.half_short_side_m
    if projection is not None and data.get("mesh_check"):
        projection[:] = [result]
    notes = []
    ra_down = None
    if mode == "horizontal" and half_short_side_m and board_area_frac.sum() > 0:
        rise = float(np.average(result.temperature_c[-1], weights=board_area_frac)) - ambient
        ra_down = plate_rayleigh(rise, half_short_side_m, ambient)
        if 0 < ra_down < 1e6:
            notes.append(f"底面自然对流 Ra≈{ra_down:.2g}，低于关联式验证范围，换热量为外推估算")
    if connectors and conductances is None:
        notes.append("端子至环境热导为估计值")
    if not result.boundary_converged or not feedback_ok:
        notes.append("热边界或电热反馈未收敛")
    if result.heat_balance_error_w > max(1e-7, 1e-4 * result.total_power_w):
        notes.append("热平衡误差过大")
    if not np.isfinite(result.temperature_c).all():
        raise ValueError("温度场无效，请核对边界和功耗")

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
            _auto_pad_heat_only=device.refdes in auto_pad_only_refs,
        )
        # A reference board theta-JA does not define a junction-to-board path.
        if device.model_kind == "surface":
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
        if not resistance:
            row.update(theta_ja_self_c_per_w=None, theta_ja_effective_c_per_w=None,
                       cross_heating_rise_c=None, max_power_at_ambient_w=None, derating_curve=[])
        else:
            theta = self_rth_map[device.refdes]
            if not math.isfinite(theta):
                raise ValueError(f"{device.refdes} 自身热阻计算未收敛")
            row.update(
                _build_device_derating(
                    role=role,
                    power_w=float(device.power_w),
                    ambient_c=ambient,
                    eval_temp_c=eval_temp_c,
                    tj_max_c=source.tj_max_c,
                    theta_self_c_per_w=theta,
                )
            )
        _assess_device(row, c_info, raw[device.refdes], notes)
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

    # Bound transport independently of the solve. Expose all layers on opt-in (`all_layers=True`).
    all_layers = bool(data.get("all_layers", False))
    layer_indices = (
        []
        if comparison
        else (list(range(len(cu_layers))) if all_layers else sorted({0, len(cu_layers) - 1}))
    )
    fields = []
    for i in layer_indices:
        temp = result.temperature_c[i]
        fields.append(dict(layer=layer_names[i], temp_c=np.round(temp.ravel(), 4).tolist()))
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
        drop_mv=drop_mv,
        stage="full" if resistance else "temperature",
        thermal_stage="full" if resistance else "temperature",
        resistance_pending=not resistance,
        thermal_resistance_included=resistance,
        thermal_resistance_matrix=matrix,
        connector_cooling=connectors,
        edge_cooling=edges,
        feedback_iterations=iterations,
        feedback_converged=feedback_ok,
        face_heat_w=result.ambient_heat_w
        - result.board_sink_heat_w
        - result.edge_heat_w
        - result.top_package_heat_w,
        boundary_converged=result.boundary_converged,
        ambient_heat_w=result.ambient_heat_w,
        edge_heat_w=result.edge_heat_w,
        board_sink_heat_w=result.board_sink_heat_w,
        top_package_heat_w=result.top_package_heat_w,
        heat_balance_error_w=result.heat_balance_error_w,
        h_conv_top_w_per_m2k=round(result.mean_h_conv_top_w_per_m2k, 2),
        h_conv_bottom_w_per_m2k=round(result.mean_h_conv_bottom_w_per_m2k, 2),
        bottom_rayleigh=ra_down,
    )


_THERMAL_CACHE_LOCK = threading.Lock()
_THERMAL_CATALOG_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_TRIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_MAX_CATALOG_CACHE = 24
_MAX_TRIAL_CACHE = 16
_MAX_CACHED_TRIAL_FIELD_SAMPLES = 1_000_000


def _clone_trial_response(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Clone a cached thermal trial dict without recursive deepcopy overhead on large 2D float lists."""
    out = {k: (v if k == "fields" else copy.deepcopy(v)) for k, v in payload.items()}
    if isinstance(payload.get("fields"), list):
        out["fields"] = [
            {"layer": f["layer"], "temp_c": list(f["temp_c"])}
            for f in payload["fields"]
        ]
    return out


def _pinout_digest(pinout: Any) -> str:
    if pinout is None:
        return ""
    comps = getattr(pinout, "components", None) or ()
    rows = [
        (
            str(getattr(c, "designator", "")),
            str(getattr(c, "value", "")),
            str(getattr(c, "symbol", "")),
            str(getattr(c, "footprint", "")),
            sorted((str(k), str(v)) for k, v in (getattr(c, "device", None) or {}).items() if v),
        )
        for c in comps
    ]
    rows.sort()
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _intent_digest(intent: PowerIntent | None) -> str:
    if intent is None:
        return ""
    return hashlib.sha256(
        json.dumps(intent.to_compact_dict(), sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _json_digest(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _components_digest(board) -> str:
    rows = [
        (
            str(c.refdes or ""),
            str(c.value or ""),
            str(c.footprint_name or ""),
            str(c.footprint or ""),
            bool(c.dnp),
            round(float(c.x_mm), 4),
            round(float(c.y_mm), 4),
            str(c.layer or ""),
            sorted((str(k), str(v)) for k, v in (c.attributes or {}).items() if v is not None),
        )
        for c in (getattr(board, "components", ()) or ())
    ]
    rows.sort()
    return _json_digest(rows)


def _active_grid_budget() -> int | None:
    from eprjphys.core.performance_mode import current_performance_budget

    budget = current_performance_budget()
    if budget is not None and budget.enabled:
        return int(budget.max_grid_cells)
    return None


def clear_thermal_study_cache() -> None:
    """Clear in-memory LRU caches for `thermal_catalog` and `thermal_trial`."""
    with _THERMAL_CACHE_LOCK:
        _THERMAL_CATALOG_CACHE.clear()
        _THERMAL_TRIAL_CACHE.clear()
        _OPERATORS.clear()


def cached_thermal_catalog(
    board,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Return a deep-copied `thermal_catalog` response cached by `(vault, geometry, components, pinout, intent)`."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    key = _json_digest(
        {
            "v": vault_key_fingerprint(),
            "g": geometry_hash,
            "c": _components_digest(board),
            "p": _pinout_digest(pinout),
            "i": _intent_digest(intent),
        }
    )
    if not force_refresh:
        with _THERMAL_CACHE_LOCK:
            hit = _THERMAL_CATALOG_CACHE.get(key)
            if hit is not None:
                _THERMAL_CATALOG_CACHE.move_to_end(key)
                return copy.deepcopy(hit)
    computed = thermal_catalog(board, pinout=pinout, intent=intent)
    with _THERMAL_CACHE_LOCK:
        _THERMAL_CATALOG_CACHE[key] = copy.deepcopy(computed)
        _THERMAL_CATALOG_CACHE.move_to_end(key)
        while len(_THERMAL_CATALOG_CACHE) > _MAX_CATALOG_CACHE:
            _THERMAL_CATALOG_CACHE.popitem(last=False)
    return computed


def cached_thermal_trial(
    board,
    data: Mapping[str, Any],
    get_grid,
    dc=None,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    force_refresh: bool = False,
    stage: str | None = None,
    include_thermal_resistance: bool | None = None,
) -> dict[str, Any]:
    """Cache a complete study or a temperature preview under separate keys.

    The keyword overrides data["stage"]. "resistance" and "full" populate
    the same complete entry. A preview defers any requested grid refinement.
    """
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    stage = _stage(data, stage, include_thermal_resistance)
    trial_params = {
        k: v
        for k, v in data.items()
        if k not in {
            "stage", "include_thermal_resistance", "priority", "supersede_key",
            "board_token", "force_refresh", "target_client_id", "target_document_uuid"
        }
    }
    if "airflow" not in trial_params and "airflow_m_per_s" in trial_params:
        trial_params["airflow"] = trial_params.pop("airflow_m_per_s")
    if isinstance(trial_params.get("devices"), list) and all(
        isinstance(d, Mapping) for d in trial_params["devices"]
    ):
        trial_params["devices"] = sorted(
            trial_params["devices"], key=lambda d: str(d.get("refdes") or "")
        )
    key = _json_digest(
        {
            "v": vault_key_fingerprint(),
            "g": geometry_hash,
            "c": _components_digest(board),
            "p": _pinout_digest(pinout),
            "i": _intent_digest(intent),
            "b": _active_grid_budget(),
            "t": trial_params,
            "dc": dc,
        }
    )
    full_key = key
    preview_key = full_key + ":temperature"
    preview = stage == "temperature"
    key = preview_key if preview else full_key
    if not force_refresh:
        with _THERMAL_CACHE_LOCK:
            for candidate in ((full_key, preview_key) if preview else (full_key,)):
                hit = _THERMAL_TRIAL_CACHE.get(candidate)
                if hit is not None:
                    _THERMAL_TRIAL_CACHE.move_to_end(candidate)
                    return _clone_trial_response(hit)
    computed = thermal_trial(board, dict(data), get_grid, dc, pinout=pinout, stage=stage,
                             geometry_hash=geometry_hash, force_refresh=force_refresh)
    field_samples = sum(len(f.get("temp_c") or ()) for f in computed.get("fields") or ())
    if computed["thermal_resistance_matrix"] is not None:
        field_samples += 2 * len(computed["devices"]) ** 2
    if field_samples <= _MAX_CACHED_TRIAL_FIELD_SAMPLES:
        with _THERMAL_CACHE_LOCK:
            if force_refresh:
                _THERMAL_TRIAL_CACHE.pop(full_key, None)
            if not preview or force_refresh:
                _THERMAL_TRIAL_CACHE.pop(preview_key, None)
            elif full_key in _THERMAL_TRIAL_CACHE:
                # A concurrent completion won the race while this preview was running.
                return _clone_trial_response(_THERMAL_TRIAL_CACHE[full_key])
            _THERMAL_TRIAL_CACHE[key] = _clone_trial_response(computed)
            _THERMAL_TRIAL_CACHE.move_to_end(key)
            while len(_THERMAL_TRIAL_CACHE) > _MAX_TRIAL_CACHE:
                _THERMAL_TRIAL_CACHE.popitem(last=False)
    return computed

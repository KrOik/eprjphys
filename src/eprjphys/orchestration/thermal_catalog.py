"""Pinout merging, component role classification, catalog indexing, and thermal_catalog."""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Mapping
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from eprjphys.core.component_catalog import ComponentSpecMatch, match_component_spec
from eprjphys.core.intent import (
    PowerIntent,
    draft_power_intent_from_board,
)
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
from eprjphys.core.thermal_power_priors import is_backup_rail
from eprjphys.core.thermal_ratings import rating_for
from eprjphys.demo import demo_thermal_reference
from eprjphys.orchestration.thermal_derating import (
    _actual_quantity,
    _estimate_board_dissipations,
    _selected_heat_inputs,
)
from eprjphys.solvers.thermal_25d import detect_epad_pad as _detect_epad_pad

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
    r"(?:^|[\s_./-])(?:MH\d*|MOUNT(?:ING)?[-_ ]?HOLE|M[2345][-_ ]?HOLE|FIDUCIAL|MARK\d*|"
    r"TEST[-_ ]?POINT|TP\d+|PAD[-_ ]?TP|STANDOFF|SMTSO|QRCODE)(?:$|[\s_./-])|"
    r"安装孔|定位孔|测试点|螺丝孔|邮票孔",
    re.I,
)
_BJT_TOKEN_RE = re.compile(
    r"(?:^|[\s_./-])(?:S8050\w*|SS8050\w*|SS8550\w*|S8550\w*|S901[23458]\w*|2N390[46]\w*|2N2222\w*|MMBT390[46]\w*|MMBT2222\w*|MMBT5551\w*|MMBT5401\w*|"
    r"BC84[678]\w*|BC85[678]\w*|DTC1[14]3\w*|DTC1[14]4\w*|UMH3N\w*|MUN2211\w*|LMBT\d+\w*)(?:$|[\s_./(-])",
    re.I,
)
_XFMR_MAGNETIC_RE = re.compile(
    r"(?:^|[\s_./-])(?:XFMR|BALUN|TC1-1T|ZA9672\w*|MA021G\w*|G4812S|QG2439\w*|H1102\w*|B1608S|HX1188\w*)(?:$|[\s_./\d-])|"
    r"网络变压器|共模电感|磁珠|FERRITE[\s_-]*BEAD|(?:^|[\s_./-])(?:BLM|MPZ|GZ)\d{2}",
    re.I,
)
_FUSE_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:F(?:0402|0603|0805|1206|1812)|SMD0805B|JK-?n?SMD|FUSE)(?:$|[\s_./\d-])"
    r"|(?:0603|0805|1206|1812)L\d{2,3}S?\w*|自恢复保险丝",
    re.I,
)
_CAP_FP_RE = re.compile(
    r"^(?:C\d{4}|CAP[-_]|CASE-[ABCD]\b|CP[-_]|ECAP)|\b\d+\s*[uUnNpP][fF]\b",
    re.I,
)
_LDO_TOKEN_RE = re.compile(
    r"AMS1117|LM1117|LD1117|BL1117|TLV1117|NCP1117|ME62\d\d|XC62\d\d|HX62\d\d|662K|"
    r"HT7[358]\d\d|LP5907|LP2985|LD3985|TLV7\d+|TPS7[A0-9]\d+|MIC5[25]\d\d|MCP17\d\d|"
    r"RT9013|RT9193|SGM2019|TP5108|SSP9193|MD7218|AP2112|AP2210|AP73\d\d|CJ62\d\d|SPX3819|MP2005[16]|MG6145|"
    r"(?:LM|L|CJ|UA|MC)?78(?:M|L)?(?:05|06|08|09|12|15|18|24)|"
    r"(?:LM|L|CJ|UA|MC)?79(?:M|L)?(?:05|06|08|09|12|15|18|24)|LM317|LM337",
    re.I,
)
_DCDC_TOKEN_RE = re.compile(
    r"TPS5[456]\d+|TPS6[123]\d+|TPS82\d+|MP1584|MP[2348]\d{3}|LM25[79]6|LM5164|LM614\d\d|SY8\d+|JW5\d+|"
    r"MT2492|MT3520|MT3608|RK860[-_][23]|TMI3112|SM8103|XL[1246]\d{3}|SC8701|ME3116|ETA[1238]\d{3}|TLV62\d+|LMR[123]\d{4}|"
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
_CMOS_STATIC_POWER_FRACTION: float = 0.15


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
    if re.match(r"^(?:L|FB|BL|BEAD)\d+$", ref_u):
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
    if re.search(r"散热器|HEAT[\s_-]*SINK", meta, re.I) and pad_count <= 2:
        return ("non_heat_source", False, False)
    # A high pin count is not evidence for a processor, and sourcing GPIO
    # reference voltages is not evidence for a converter.
    if re.search(r"\bRK35\d\d\S*", value, re.I):
        return ("mcu", False, True)
    if re.search(r"\bRK80[568][A-Z]?\b", value, re.I):
        return ("regulator", False, True)
    if re.search(r"\b(?:LPDDR[345]|DDR[345]|EMMC\d|ES83(?:88|11))", value, re.I):
        return ("ic", False, True)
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
    demo = demo_thermal_reference(board)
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
        vin = vout = iq = None
        if role == "ldo":
            vin = _actual_quantity(c.attributes.get("input_voltage"), "V")
            vout = _actual_quantity(c.attributes.get("output_voltage"), "V")
            iq = _actual_quantity(c.attributes.get("quiescent_current"), "A")
            if len(volts) == 2:
                if vin is None:
                    vin = volts[-1]
                if vout is None:
                    vout = volts[0]
        ldo = bool(vin and vout and vin > vout)
        ratings = rating_for(c)

        # Five-dimensional independent status & V1-V6 enforcement
        is_non_semi = role in _NON_SEMICONDUCTOR_ROLES
        if role in {"non_heat_source", "test_point"}:
            id_status = "dnp_or_mechanical"
        elif resolved is not None and resolved.identity_status == "exact_mpn_verified" or ratings.get("rating_source"):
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

        current_model = None
        resistance_ohm = None
        if ldo:
            current_model = "ldo"
        elif role in {"mcu", "ic"}:
            current_model = "load"
        elif role in {"mosfet", "load_switch", "inductor", "shunt_resistor", "resistor", "fuse"}:
            current_model = "resistive"
            if role in {"resistor", "shunt_resistor"}:
                resistance_ohm = _parse_resistance_ohm(eff_value)
            elif role in {"mosfet", "load_switch"}:
                resistance_ohm = _parse_resistance_ohm(c.attributes.get("rds_on", ""))
                if resistance_ohm is None and spec and spec.params.get("rds_on_mohm"):
                    resistance_ohm = 1e-3 * float(spec.params["rds_on_mohm"])
            else:
                resistance_ohm = _parse_resistance_ohm(c.attributes.get("dcr", ""))
        operating_voltage = _actual_quantity(c.attributes.get("operating_voltage_v"), "V")
        if operating_voltage is None and current_model == "load":
            # Backup and RTC pins do not turn a single main supply into a multi-rail load.
            main_volts = {
                v for n in live_nets
                if not is_backup_rail(n) and (v := signed_voltage_from_net_name(n))
            }
            if len(main_volts) == 1 and min(main_volts) > 0:
                operating_voltage = min(main_volts)
        if (
            operating_voltage is None and demo and c.refdes == demo.get("refdes")
            and demo.get("net") in live_nets
        ):
            # The teaching current is explicitly on the main supply. The RTC
            # backup pin does not make that reference voltage ambiguous.
            operating_voltage = signed_voltage_from_net_name(demo["net"])
        out[c.refdes] = dict(
            **clean_ratings,
            vin_v=vin if ldo else None,
            vout_v=vout if ldo else None,
            iq_a=iq if iq is not None else (
                float(spec.params.get("iq_operating_a") or 0) if ldo and spec else 0.0
            ),
            ref=c.refdes,
            value=eff_value,
            layer=c.layer,
            footprint=footprint,
            family=family,
            role=role,
            current_model=current_model,
            operating_voltage_v=operating_voltage if current_model == "load" else None,
            resistance_ohm=resistance_ohm if resistance_ohm and resistance_ohm > 0 else None,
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
            _extra_meta=extra_meta,
        )
    return out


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
    selected = _selected_heat_inputs(eff_board, by_ref, draft_intent)
    for ref, (watts, source, confidence, basis) in selected.items():
        est_diss[ref] = watts
        est_source[ref] = source
        est_conf[ref] = confidence
        est_basis[ref] = basis
    adopted = {
        dev.refdes for dev in intent.devices
        if dev.refdes in selected and dev.confirmed and dev.selected_dissipation_w is not None
    } if intent else set()
    components = []
    for c in eff_board.components:
        if not c.refdes or c.dnp or c.refdes not in by_ref:
            continue
        entry = {k: v for k, v in by_ref[c.refdes].items() if not k.startswith("_")}
        if entry.get("tj_operating_max_c") is not None and entry.get("role") not in _NON_SEMICONDUCTOR_ROLES:
            entry["tj_max_c"] = entry["tj_operating_max_c"]
        status = dict(entry.get("status") or {})
        est_w = est_diss.get(c.refdes)
        chosen = c.refdes in selected
        valid = est_w is not None and math.isfinite(est_w) and est_w > 0
        entry["auto_enable_heat"] = valid and (
            chosen if selected else entry["is_heat_candidate"] and est_w >= 0.002
        )
        entry["power_confirmed"] = chosen and (
            c.refdes in adopted or est_source[c.refdes] != "assumed_scenario"
        )
        entry["needs_power_input"] = est_w is None and entry["role"] in {
            "mcu", "ldo", "dcdc", "regulator", "motor_driver",
        }
        if chosen or valid:
            src_str = est_source.get(c.refdes, "power_tree_derived")
            entry["estimated_dissipation_w"] = float(est_w) if chosen else round(float(est_w), 6)
            if chosen and est_w > 0:
                entry["is_heat_candidate"] = True
            entry["power_source"] = src_str
            entry["power_confidence"] = est_conf.get(c.refdes, "medium")
            entry["power_basis"] = est_basis.get(c.refdes, "")
            if src_str == "user_manual":
                status["power_status"] = "user_manual"
            elif src_str == "assumed_scenario":
                status["power_status"] = "assumed_scenario_only"
            elif src_str == "datasheet_catalog":
                status["power_status"] = "datasheet_operating_point"
            else:
                status["power_status"] = "circuit_derived"
            # The efficiency model may already contain external magnetics.
            entry["power_scope"] = (
                "converter_stage_total"
                if entry.get("role") == "dcdc" and src_str == "power_tree_derived"
                and "Pcoil(" not in str(entry.get("power_basis") or "")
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


resolve_pinout_for_board = _resolve_pinout_for_board

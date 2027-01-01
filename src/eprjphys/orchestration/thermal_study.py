"""Read-only thermal trials on the same PCB lattice as the power studies."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import psutil
import shapely

from eprjphys.adapters.kicad_pcb import transform_kicad_model_vertices
from eprjphys.adapters.obj_mesh_loader import load_obj_mesh_snapshot
from eprjphys.adapters.step_mesh_loader import load_step_solids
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
from eprjphys.core.passive_fields import quantity
from eprjphys.core.passive_fields import resistance as _parse_resistance_ohm
from eprjphys.core.power_components import signed_voltage_from_net_name
from eprjphys.core.thermal_packages import (
    get_package_template,
    list_package_templates,
    resolve_component_thermal_spec,
)
from eprjphys.core.thermal_power_priors import estimate_board_power, is_backup_rail
from eprjphys.core.thermal_ratings import rating_for
from eprjphys.demo import demo_thermal_reference
from eprjphys.solvers.collision_3d import (
    BoardSurface3D,
    Solid3D,
    _signed_tetrahedral_volume,
    anchors_from_board,
    attribute_solids,
    check_solid_manifold,
    identify_board_solid,
    segment_solids,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_MAX_SOLID_VOXELS,
    SOLID_MATERIAL_PRESETS,
    AirGapSpec,
    Solid3DThermalSpec,
    SolidHeatPatch,
    SolidMaterialProps,
    ThermalInterfaceSpec,
    ThermalSolid3DSpec,
)
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ThermalLayerSpec,
    board_thermal_domain,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    extract_board_end_heat_sinks,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
    merge_interconnect_config,
    plate_rayleigh,
)
from eprjphys.solvers.thermal_25d import (
    detect_epad_pad as _detect_epad_pad,
)
from eprjphys.solvers.thermal_25d import (
    extract_stackup_layer_thermal_k as _extract_stackup_layer_thermal_k,
)
from eprjphys.solvers.thermal_runtime import ThermalCache, initial_board_rise, prolong_delta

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


_OPERATORS = ThermalCache()
THERMAL_MESH_MAX_CELLS = 1_600_000
_MIB = 1024 ** 2


class _ThermalMemoryLimit(ValueError):  # noqa: N818
    """A proposed lattice cannot fit in the current working memory."""


def _thermal_workspace(cells, copper):
    # Sparse branch/CSR assembly, simultaneous CG work vectors, multigrid
    # and split-foil geometry. This is a preflight estimate, not a hard RSS cap.
    return int(cells) * (1792 if copper else 1152)


def _check_thermal_workspace(cells, pitch, copper):
    if cells <= 250_000:
        return
    available = psutil.virtual_memory().available
    required = _thermal_workspace(cells, copper)
    if required > available * 0.8:
        suggestion = math.ceil(10 * pitch * math.sqrt(required / max(available * 0.8, 1))) / 10
        raise _ThermalMemoryLimit(
            f"热网格 {cells} 个单元，铜箔分区前预计至少 {cells} 个节点，"
            f"工作区估算 {math.ceil(required / _MIB)} MiB，当前可用 {available // _MIB} MiB。"
            f"请释放内存或将网格步长调至约 {suggestion:g} mm 后重试"
        )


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
                  include_thermal_resistance=None, geometry_hash=None, force_refresh=False,
                  intent: PowerIntent | None = None, scenario_key: str | None = None,
                  volume_key: str | None = None):
    """Solve temperature alone or return a complete study, reusing the last working point."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint
    from eprjphys.orchestration.board_cache import compute_geometry_hash
    from eprjphys.solvers.mesh_25d import GridLimitError

    stage = _stage(data, stage, include_thermal_resistance)
    tolerance = _number(data.get("mesh_tolerance_c", 1.0), "网格温差容差", 0.01, 5)
    metadata_board = _merge_pinout_into_components(board, pinout)
    geom_hash = geometry_hash or compute_geometry_hash(board)
    signature = (vault_key_fingerprint(), geom_hash,
                 _components_digest(board), _active_grid_budget())
    resolved_scenario_key = volume_key or scenario_key or compute_thermal_scenario_key(
        board,
        data,
        dc,
        geometry_hash=geom_hash,
        pinout=pinout,
        intent=intent,
    )
    projection = []
    trial = _thermal_trial(board, data, get_grid, dc, metadata_board, signature=signature,
                           resistance=stage != "temperature", projection=projection,
                           refresh=force_refresh, scenario_key=resolved_scenario_key)
    selected = {r["refdes"]: r for r in trial["devices"]}
    is_transient = data.get("mode", "steady") == "transient"
    mesh_pending = (not is_transient) and stage == "temperature" and data.get("mesh_check", False)
    enabled = (not is_transient) and data.get("mesh_check", False) and not mesh_pending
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
        try:
            _check_thermal_workspace(estimate, pitch, data.get("copper", True))
            grid = get_grid(pitch)
        except _ThermalMemoryLimit as exc:
            trial["mesh_stop_reason"] = str(exc)
            break
        except GridLimitError:
            trial["mesh_stop_reason"] = "达到求解器网格上限"
            break
        if grid.dx_mm > dx / 1.25 + 1e-12:
            trial["mesh_stop_reason"] = "网格预算限制了加密比例"
            break
        previous = temperatures(current)
        last_peak = current["peak_temp_c"]
        del current
        try:
            current = _thermal_trial(
                board, dict(data, dx_mm=pitch), lambda _, g=grid: g, dc, metadata_board,
                comparison=True, projection=projection, resistance=False
            )
        except _ThermalMemoryLimit as exc:
            trial["mesh_stop_reason"] = str(exc)
            break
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


_KICAD_VAR_RE = re.compile(r"\$\{([^}]+)\}")


def _coerce_material_override(raw: SolidMaterialProps | str | Mapping[str, Any]) -> SolidMaterialProps:
    if isinstance(raw, SolidMaterialProps):
        return raw
    if isinstance(raw, str):
        preset_key = raw.strip().lower()
        if preset_key not in SOLID_MATERIAL_PRESETS:
            raise ValueError(
                f"Unknown 3D solid material preset {raw!r}. "
                f"Available presets: {', '.join(sorted(SOLID_MATERIAL_PRESETS))}."
            )
        return SOLID_MATERIAL_PRESETS[preset_key]
    return SolidMaterialProps(
        name=str(raw.get("name", "custom")),
        k_w_per_mk=float(raw["k_w_per_mk"]),
        k_xy_w_per_mk=(
            float(raw["k_xy_w_per_mk"]) if raw.get("k_xy_w_per_mk") is not None else None
        ),
        k_z_w_per_mk=(
            float(raw["k_z_w_per_mk"]) if raw.get("k_z_w_per_mk") is not None else None
        ),
        rho_cp_j_per_m3k=float(raw.get("rho_cp_j_per_m3k", 2.4e6)),
        emissivity=float(raw.get("emissivity", 0.85)),
        is_die=bool(raw.get("is_die", False)),
    )


def _coerce_material_overrides(
    raw: Mapping[str, Any] | None,
) -> dict[str, SolidMaterialProps]:
    if not raw:
        return {}
    return {str(k): _coerce_material_override(v) for k, v in raw.items()}


def _coerce_interface_input(raw: Any) -> ThermalInterfaceSpec:
    if raw is None:
        return ThermalInterfaceSpec()
    if isinstance(raw, ThermalInterfaceSpec):
        return raw
    if isinstance(raw, Mapping):
        return ThermalInterfaceSpec.from_mm(
            thickness_mm=float(raw.get("thickness_mm", 0.0)),
            k_w_per_mk=float(raw.get("k_w_per_mk", 3.0)),
            contact_resistance_k_per_w=float(raw.get("contact_resistance_k_per_w", 0.0)),
            contact_resistance_m2k_per_w=float(raw.get("contact_resistance_m2k_per_w", 0.0)),
        )
    return ThermalInterfaceSpec.from_mm(
        thickness_mm=float(getattr(raw, "thickness_mm", 0.0)),
        k_w_per_mk=float(getattr(raw, "k_w_per_mk", 3.0)),
        contact_resistance_k_per_w=float(getattr(raw, "contact_resistance_k_per_w", 0.0)),
        contact_resistance_m2k_per_w=float(getattr(raw, "contact_resistance_m2k_per_w", 0.0)),
    )


def _parse_solids_3d(raw_solids: Any) -> tuple[ThermalSolid3DSpec, ...]:
    if not raw_solids:
        return ()
    out: list[ThermalSolid3DSpec] = []
    for item in raw_solids:
        if isinstance(item, ThermalSolid3DSpec):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            raise ValueError("solids_3d 条目必须为对象。")
        box = tuple(float(v) for v in item["box_mm"])
        if len(box) != 6:
            raise ValueError("solids_3d.box_mm 必须包含 6 个数值。")
        vs = item.get("voxel_size_mm")
        if isinstance(vs, (list, tuple)):
            voxel_size: float | tuple[float, float, float] | None = (
                float(vs[0]),
                float(vs[1]),
                float(vs[2]),
            )
        elif vs is not None:
            voxel_size = float(vs)
        else:
            voxel_size = None
        patches = tuple(
            p
            if isinstance(p, SolidHeatPatch)
            else SolidHeatPatch(
                name=str(p.get("name", f"patch_{p_i}")),
                box_mm=tuple(float(v) for v in p["box_mm"]),  # type: ignore[arg-type]
                power_w=float(p["power_w"]),
            )
            for p_i, p in enumerate(item.get("heat_patches") or ())
        )
        out.append(
            ThermalSolid3DSpec(
                name=str(item["name"]),
                box_mm=box,  # type: ignore[arg-type]
                k_w_per_mk=float(item.get("k_w_per_mk", 205.0)),
                k_xy_w_per_mk=(
                    float(item["k_xy_w_per_mk"])
                    if item.get("k_xy_w_per_mk") is not None
                    else None
                ),
                k_z_w_per_mk=(
                    float(item["k_z_w_per_mk"])
                    if item.get("k_z_w_per_mk") is not None
                    else None
                ),
                rho_cp_j_per_m3k=float(item.get("rho_cp_j_per_m3k", 2.43e6)),
                emissivity=float(item.get("emissivity", 0.85)),
                voxel_size_mm=voxel_size,
                amr_levels=int(item.get("amr_levels", 0)),
                max_voxels=(
                    int(item["max_voxels"]) if item.get("max_voxels") is not None else None
                ),
                attach_layer=item.get("attach_layer"),
                attach_junctions=tuple(str(r) for r in (item.get("attach_junctions") or ())),
                interface=_coerce_interface_input(item.get("interface")),
                h_conv_w_per_m2k=(
                    float(item["h_conv_w_per_m2k"])
                    if item.get("h_conv_w_per_m2k") is not None
                    else None
                ),
                adiabatic_faces=frozenset(item.get("adiabatic_faces") or ()),
                fixed_temp_faces={
                    str(k): float(v) for k, v in (item.get("fixed_temp_faces") or {}).items()
                },
                heat_patches=patches,
                contact_z_tolerance_mm=float(
                    item.get("contact_z_tolerance_mm", item.get("contact_tol_mm", 0.25))
                ),
            )
        )
    return tuple(out)


def _parse_air_gaps(raw_gaps: Any) -> tuple[AirGapSpec, ...]:
    if not raw_gaps:
        return ()
    out: list[AirGapSpec] = []
    for item in raw_gaps:
        if isinstance(item, AirGapSpec):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            raise ValueError("air_gaps 条目必须为对象。")
        out.append(
            AirGapSpec(
                solid_a=str(item["solid_a"]),
                solid_b=str(item["solid_b"]),
                max_gap_mm=float(item.get("max_gap_mm", 5.0)),
                k_air_w_per_mk=float(item.get("k_air_w_per_mk", 0.0262)),
                emissivity_a=float(item.get("emissivity_a", 0.85)),
                emissivity_b=float(item.get("emissivity_b", 0.85)),
                include_radiation=bool(item.get("include_radiation", True)),
            )
        )
    return tuple(out)




def _coerce_tim_spec(raw: Any) -> ThermalInterfaceSpec:
    return _coerce_interface_input(raw)


def _resolve_kicad_model_path(
    raw_path: str,
    *,
    board_dir: Path | None,
    search_dirs: Sequence[Path],
) -> Path | None:
    norm = raw_path.strip().replace("\\", "/")
    if not norm:
        return None
    env_map = dict(os.environ)
    if board_dir is not None:
        env_map["KIPRJMOD"] = str(board_dir)

    def _expand(match: re.Match[str]) -> str:
        var = match.group(1)
        return env_map.get(var, match.group(0))

    expanded = _KICAD_VAR_RE.sub(_expand, norm)
    stripped_var = _KICAD_VAR_RE.sub("", norm).lstrip("/")
    candidates: list[Path] = []
    if "${" not in expanded:
        p = Path(expanded).expanduser()
        if p.is_absolute():
            candidates.append(p)
        else:
            if board_dir is not None:
                candidates.append(board_dir / p)
            for sdir in search_dirs:
                candidates.append(sdir / p)
    if stripped_var:
        rel = Path(stripped_var)
        if board_dir is not None:
            candidates.append(board_dir / rel)
        for sdir in search_dirs:
            candidates.append(sdir / rel)
            if rel.name != str(rel):
                candidates.append(sdir / rel.name)

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if cand.suffix.lower() == ".wrl":
            for alt_ext in (".step", ".stp", ".STEP", ".STP"):
                alt = cand.with_suffix(alt_ext)
                if alt.is_file():
                    return alt
        if cand.is_file():
            return cand
    return None


def _file_source_fingerprint(source: Any) -> Any:
    if source is None:
        return None
    if isinstance(source, (bytes, bytearray, memoryview)):
        return ("bytes", hashlib.sha256(bytes(source)).hexdigest())
    if isinstance(source, (str, Path)):
        text = str(source).strip()
        if not text:
            return None
        p = Path(text).expanduser()
        try:
            resolved = p.resolve()
            st = resolved.stat()
            return ("file", str(resolved), int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            return ("path", text)
    return ("other", repr(source))


def _solid_3d_cache_fingerprint(board: Any, data: Mapping[str, Any]) -> Any:
    step_fp = _file_source_fingerprint(data.get("step_path"))
    obj_fp = _file_source_fingerprint(data.get("obj_path"))
    discover_kicad = bool(data.get("discover_kicad_models", False))
    raw_dirs = data.get("kicad_3dmodel_dirs") or ()
    norm_dirs = tuple(str(Path(d).expanduser()) for d in raw_dirs if str(d).strip())
    kicad_files_fp: list[Any] = []
    if discover_kicad:
        src_path = getattr(board, "source_path", None)
        board_dir = Path(src_path).parent if src_path else None
        search_dirs = tuple(Path(d).expanduser() for d in norm_dirs)
        for comp in getattr(board, "components", ()):
            if getattr(comp, "dnp", False):
                continue
            m3d = getattr(comp, "model_3d", None)
            if m3d is None or not getattr(m3d, "path", ""):
                continue
            resolved = _resolve_kicad_model_path(
                m3d.path, board_dir=board_dir, search_dirs=search_dirs
            )
            kicad_files_fp.append((
                comp.refdes,
                m3d.path,
                m3d.offset_mm,
                m3d.scale,
                m3d.rotate_deg,
                _file_source_fingerprint(resolved),
            ))

    mat_ov = _coerce_material_overrides(data.get("solid_3d_material_overrides"))
    mat_fp = tuple(
        (
            k,
            v.name,
            v.k_w_per_mk,
            v.k_xy_w_per_mk,
            v.k_z_w_per_mk,
            v.rho_cp_j_per_m3k,
            v.emissivity,
            v.is_die,
        )
        for k, v in sorted(mat_ov.items())
    )
    tim_val = data.get("solid_3d_tim")
    if tim_val is not None:
        t_spec = _coerce_tim_spec(tim_val)
        tim_fp: Any = (
            t_spec.t_tim_m,
            t_spec.k_tim_w_per_mk,
            t_spec.r_c1_m2k_per_w,
            t_spec.r_c2_m2k_per_w,
            t_spec.contact_resistance_k_per_w,
        )
    else:
        tim_fp = None

    direct_specs = data.get("solid_3d_specs") or ()
    specs_fp: list[Any] = []
    for sp in direct_specs:
        solids_fp = []
        for s in sp.solids:
            v_hash = hashlib.sha256(np.ascontiguousarray(s.vertices, dtype=np.float64).tobytes()).hexdigest()[:16]
            f_hash = hashlib.sha256(np.ascontiguousarray(s.faces, dtype=np.int64).tobytes()).hexdigest()[:16]
            solids_fp.append((
                s.name, s.refdes, s.material_tag, s.color_rgb,
                s.aabb_min, s.aabb_max, s.is_manifold, v_hash, f_hash,
            ))
        sp_mat_fp = tuple(
            (
                k,
                v.name,
                v.k_w_per_mk,
                v.k_xy_w_per_mk,
                v.k_z_w_per_mk,
                v.rho_cp_j_per_m3k,
                v.emissivity,
                v.is_die,
            )
            for k, v in sorted(sp.material_overrides.items())
        )
        sp_tim = _coerce_interface_input(sp.tim)
        specs_fp.append((
            sp.refdes,
            sp.power_w,
            sp.is_powered,
            (
                sp_tim.t_tim_m,
                sp_tim.k_tim_w_per_mk,
                sp_tim.r_c1_m2k_per_w,
                sp_tim.r_c2_m2k_per_w,
                sp_tim.contact_resistance_k_per_w,
            ),
            sp_mat_fp,
            sp.die_solid_names,
            sp.tj_max_c,
            sp.target_voxel_mm,
            sp.max_voxels,
            sp.adiabatic_exterior,
            sp.heat_injection_mode,
            tuple(solids_fp),
        ))

    bsurf = data.get("board_surface_3d")
    bsurf_fp = (
        (bsurf.top_z_mm, bsurf.bottom_z_mm, bsurf.aabb_min, bsurf.aabb_max)
        if bsurf is not None
        else None
    )

    if (
        step_fp is None
        and obj_fp is None
        and not discover_kicad
        and not norm_dirs
        and not mat_fp
        and tim_fp is None
        and not specs_fp
        and bsurf_fp is None
    ):
        return None
    return (
        step_fp,
        obj_fp,
        discover_kicad,
        norm_dirs,
        tuple(kicad_files_fp),
        mat_fp,
        tim_fp,
        tuple(specs_fp),
        bsurf_fp,
    )


def prepare_thermal_3d_solids(
    board: Any,
    *,
    step_source: Path | str | bytes | None = None,
    obj_source: Path | str | bytes | None = None,
    solids: list[Solid3D] | None = None,
    material_overrides: Mapping[str, SolidMaterialProps | str | Mapping[str, Any]] | None = None,
    tim: ThermalInterfaceSpec | Mapping[str, Any] | None = None,
    die_solid_names: tuple[str, ...] = (),
    identify_board: bool = True,
    discover_kicad_models: bool = False,
    kicad_3dmodel_dirs: Sequence[Path | str] | None = None,
    board_dir: Path | str | None = None,
) -> tuple[list[Solid3DThermalSpec], dict[str, list[Solid3D]], BoardSurface3D | None, list[str]]:
    """Load and attribute STEP, Wavefront OBJ, or KiCad footprint 3D solids for thermal FVM.

    Bridges :func:`segment_solids`, :func:`identify_board_solid`,
    :func:`attribute_solids`, and :func:`transform_kicad_model_vertices` into
    :class:`Solid3DThermalSpec` entries ready for :class:`CachedThermalModel`.
    """
    warnings: list[str] = []
    loaded_solids: list[Solid3D] = []
    if solids is not None:
        loaded_solids.extend(solids)
    if step_source is not None:
        step_res = load_step_solids(step_source)
        loaded_solids.extend(step_res.solids)
        warnings.extend(step_res.warnings)
    if obj_source is not None:
        mesh_snap = load_obj_mesh_snapshot(obj_source)
        warnings.extend(mesh_snap.warnings)
        loaded_solids.extend(segment_solids(mesh_snap))

    board_surface: BoardSurface3D | None = None
    mapped: dict[str, list[Solid3D]] = {}
    unmapped: list[tuple[Solid3D, float]] = []

    if loaded_solids:
        if identify_board:
            board_surface, component_solids = identify_board_solid(loaded_solids)
        else:
            board_surface, component_solids = None, list(loaded_solids)

        anchors = anchors_from_board(board)
        mapped, unmapped = attribute_solids(component_solids, anchors, board_surface)

    if discover_kicad_models:
        eff_board_dir: Path | None = None
        if board_dir is not None:
            eff_board_dir = Path(board_dir).expanduser()
        elif getattr(board, "source_path", None):
            eff_board_dir = Path(board.source_path).expanduser().parent
        search_dirs = tuple(
            Path(d).expanduser() for d in (kicad_3dmodel_dirs or ()) if str(d).strip()
        )
        if board_surface is not None:
            board_top_z_mm = float(board_surface.top_z_mm)
            board_bottom_z_mm = float(board_surface.bottom_z_mm)
        else:
            z_map = copper_layer_z_mm(board)
            if z_map:
                board_top_z_mm = float(max(z_map.values()))
                board_bottom_z_mm = float(min(z_map.values()))
            else:
                board_top_z_mm = 0.0
                board_bottom_z_mm = -float(_board_thickness_mm(board))

        next_solid_id = max(
            (s.solid_id for s in loaded_solids),
            default=-1,
        ) + 1
        for comp in getattr(board, "components", ()):
            if getattr(comp, "dnp", False):
                continue
            m3d = getattr(comp, "model_3d", None)
            if m3d is None or not getattr(m3d, "path", ""):
                continue
            if comp.refdes in mapped:
                continue
            resolved = _resolve_kicad_model_path(
                m3d.path,
                board_dir=eff_board_dir,
                search_dirs=search_dirs,
            )
            if resolved is None:
                warnings.append(
                    f"KiCad 3D model for {comp.refdes} not found: {m3d.path}"
                )
                continue
            ext = resolved.suffix.lower()
            comp_solids: list[Solid3D] = []
            if ext in {".step", ".stp"}:
                step_res = load_step_solids(resolved)
                comp_solids.extend(step_res.solids)
                warnings.extend(step_res.warnings)
            elif ext == ".obj":
                mesh_snap = load_obj_mesh_snapshot(resolved)
                warnings.extend(mesh_snap.warnings)
                comp_solids.extend(segment_solids(mesh_snap))
            else:
                warnings.append(
                    f"KiCad 3D model for {comp.refdes} has unsupported format ({ext or 'unknown'}): {resolved.name}"
                )
                continue

            transformed_list: list[Solid3D] = []
            for s in comp_solids:
                t_verts = transform_kicad_model_vertices(
                    s.vertices,
                    comp,
                    m3d,
                    board_top_z_mm=board_top_z_mm,
                    board_bottom_z_mm=board_bottom_z_mm,
                )
                if t_verts.size == 0:
                    continue
                t_faces = np.asarray(s.faces, dtype=np.int64)
                a_min = (
                    float(np.min(t_verts[:, 0])),
                    float(np.min(t_verts[:, 1])),
                    float(np.min(t_verts[:, 2])),
                )
                a_max = (
                    float(np.max(t_verts[:, 0])),
                    float(np.max(t_verts[:, 1])),
                    float(np.max(t_verts[:, 2])),
                )
                is_mf, _, _ = check_solid_manifold(t_verts, t_faces)
                transformed_list.append(
                    Solid3D(
                        solid_id=next_solid_id,
                        vertices=t_verts,
                        faces=t_faces,
                        aabb_min=a_min,
                        aabb_max=a_max,
                        xy_area_mm2=max(0.0, (a_max[0] - a_min[0]) * (a_max[1] - a_min[1])),
                        signed_volume_mm3=_signed_tetrahedral_volume(t_verts, t_faces),
                        name=s.name or m3d.title or comp.refdes,
                        color_rgb=s.color_rgb,
                        material_tag=s.material_tag,
                        refdes=comp.refdes,
                        is_manifold=is_mf,
                    )
                )
                next_solid_id += 1
            if transformed_list:
                mapped[comp.refdes] = transformed_list

    if not mapped and not unmapped:
        return [], {}, board_surface, warnings

    overrides = _coerce_material_overrides(material_overrides)
    eff_tim = _coerce_interface_input(tim)
    specs: list[Solid3DThermalSpec] = []
    for refdes in sorted(mapped):
        ref_solids = tuple(mapped[refdes])
        for s in ref_solids:
            s.refdes = refdes
        specs.append(
            Solid3DThermalSpec(
                solids=ref_solids,
                refdes=refdes,
                tim=eff_tim,
                material_overrides=overrides,
                die_solid_names=die_solid_names,
            )
        )
    # Include unattributed solids (e.g. shared heatsinks spanning multiple packages)
    # so they couple thermally to any attributed packages they touch.
    for idx, (u_solid, _score) in enumerate(unmapped):
        specs.append(
            Solid3DThermalSpec(
                solids=(u_solid,),
                refdes=u_solid.refdes or f"SOLID3D_UNMAPPED_{idx + 1}",
                tim=eff_tim,
                material_overrides=overrides,
            )
        )

    return specs, mapped, board_surface, warnings


def _build_trial_model(board, data, grid, materials, sources, ambient):
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    _check_thermal_workspace(len(xx) * len(yy) * len(layer_names), dx, data.get("copper", True))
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
            ref = sink.name.split(".", 1)[0]
            totals[ref] = totals.get(ref, 0.0) + sink.conductance_w_per_k
        if set(conductances) - set(totals):
            raise ValueError("存在未知散热端子")
        for ref in conductances:
            if totals[ref] <= 0.0:
                raise ValueError(f"散热端子 {ref} 基准热导无效")
        scaled_sinks = []
        for sink in board_sinks:
            ref = sink.name.split(".", 1)[0]
            if ref in conductances:
                g_target = _number(conductances[ref], "端子热导 W/K", 0, 10000)
                if g_target > 0.0:
                    scaled_sinks.append(
                        replace(
                            sink,
                            conductance_w_per_k=sink.conductance_w_per_k * g_target / totals[ref],
                        )
                    )
            else:
                scaled_sinks.append(sink)
        board_sinks = scaled_sinks
    from eprjphys.solvers.thermal_25d import parse_chassis_contact_specs

    chassis_contacts = parse_chassis_contact_specs(data.get("chassis_contacts"))
    # Preserve the geometric characteristic length when side convection is disabled.
    if not edges and mode == "horizontal" and edge_perim_m.sum() > 0:
        materials = replace(
            materials,
            convection_char_length_m=float(
                board_area_frac.sum() * (dx * 0.001) ** 2 / edge_perim_m.sum()
            ),
        )
    solids_3d = _parse_solids_3d(data.get("solids_3d"))
    air_gaps = _parse_air_gaps(data.get("air_gaps"))
    max_solid_voxels = int(data.get("max_solid_voxels") or DEFAULT_MAX_SOLID_VOXELS)
    solid_3d_specs = data.get("solid_3d_specs", ())
    board_surface_3d = data.get("board_surface_3d")
    prep_warnings: list[str] = []
    if not solid_3d_specs and (
        data.get("step_path")
        or data.get("obj_path")
        or data.get("discover_kicad_models")
    ):
        solid_3d_specs, _mapped, board_surface_3d, prep_warnings = prepare_thermal_3d_solids(
            board,
            step_source=data.get("step_path"),
            obj_source=data.get("obj_path"),
            material_overrides=data.get("solid_3d_material_overrides"),
            tim=data.get("solid_3d_tim"),
            discover_kicad_models=bool(data.get("discover_kicad_models", False)),
            kicad_3dmodel_dirs=data.get("kicad_3dmodel_dirs"),
        )
    has_parametric_hs = any(
        s.heatsink_fin_height_mm is not None or s.heatsink_fin_density_per_cm is not None
        for s in sources
    )
    if solids_3d or solid_3d_specs or has_parametric_hs:
        _check_thermal_workspace(
            len(xx) * len(yy) * len(layer_names) + max_solid_voxels,
            dx,
            data.get("copper", True),
        )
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
        edge_perimeter_m=edge_perim_m if edges else None,
        board_sinks=board_sinks,
        solids_3d=solids_3d,
        air_gaps=air_gaps,
        max_solid_voxels=max_solid_voxels,
        solid_3d_specs=solid_3d_specs,
        board_surface_3d=board_surface_3d,
        chassis_contacts=chassis_contacts,
    )
    model.solid_3d_prep_warnings = tuple(prep_warnings)
    if prep_warnings:
        model.solid_3d_warnings = tuple(prep_warnings) + tuple(model.solid_3d_warnings)
    return model


def _trial_heat_sources(board, devices, raw, metadata):
    """Select the requested model before any inferred package defaults are applied."""
    by_ref = {dev.refdes: dev for dev in devices}
    kinds, legs = {}, {}
    for ref, dev in by_ref.items():
        item, info = raw[ref], metadata[ref]
        for flag in ("pad_heat_only", "use_package_model"):
            if not isinstance(item.get(flag, False), bool):
                raise ValueError(f"{flag} 必须为布尔值")
        if item.get("pad_heat_only"):
            if item.get("use_package_model") or any(
                item.get(k) is not None
                for k in (
                    "theta_jb_c_per_w", "theta_jc_c_per_w", "theta_ja_c_per_w",
                    "theta_jc_bottom_c_per_w", "psi_jt_c_per_w", "psi_jb_c_per_w",
                    "interconnect", "interconnect_mode",
                    "tj_max_c", "heatsink_rth_c_per_w",
                    "heatsink_fin_height_mm", "heatsink_fin_density_per_cm",
                )
            ):
                raise ValueError("仅校核板温时焊盘入板功率不可叠加结温热阻、结温限制或散热器")
            kinds[ref] = "pad_flux"
            continue
        manual = not _auto_thermal_fields(item) and all(
            item.get(k) is not None for k in ("theta_jb_c_per_w", "theta_jc_c_per_w")
        )
        verified = (
            item.get("use_package_model")
            and (not dev.package_family or dev.package_family == info.get("family"))
            and all(
                info.get(k + "_source") == "datasheet_catalog" and (info.get(k) or 0) > 0
                for k in ("theta_jb", "theta_jc")
            )
        )
        if (manual or verified) and info.get("role") not in _NON_SEMICONDUCTOR_ROLES:
            kinds[ref] = "package_2r"
            legs[ref] = (
                (dev.theta_jb_c_per_w, dev.theta_jc_c_per_w)
                if manual else (info["theta_jb"], info["theta_jc"])
            )
        elif (
            dev.heatsink_rth_c_per_w is not None
            or item.get("heatsink_fin_height_mm") is not None
            or item.get("heatsink_fin_density_per_cm") is not None
        ):
            raise ValueError(f"{ref} 须提供 θJB 与 θJC 才能计算顶部散热器")
        else:
            kinds[ref] = "component_area"
    blocks = frozenset(ref for ref, kind in kinds.items() if kind == "component_area")
    sources = extract_device_heat_sources_from_board(
        board, intent=PowerIntent(devices=devices), component_area_refs=blocks
    )
    if len(sources) != len(devices):
        raise ValueError("部分器件无法定位到 PCB，请重新识别")
    domain = board_thermal_domain(board)
    areas = {}
    if domain is not None:
        shapely.prepare(domain)
    for i, source in enumerate(sources):
        ref = source.name
        kind = kinds[ref]
        if source.contact_wkb_hex:
            contact = shapely.from_wkb(source.contact_wkb_hex)
        elif kind == "pad_flux":
            raise ValueError(f"{ref} 缺少可确认的焊盘接触区域")
        else:
            cx, cy, width, height = source.region
            contact = shapely.box(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
        if domain is not None and not domain.covers(contact):
            contact = contact.intersection(domain)
        if contact.area <= 1e-12:
            raise ValueError(f"{ref} 热源与 PCB 区域无重叠，请检查器件位置和外形尺寸")
        areas[ref] = float(contact.area)
        jb, jc = legs.get(ref, (None, None))
        raw_item = raw[ref]
        hs_fp = raw_item.get("heatsink_footprint_mm")
        hs_fp_tuple = (
            (float(hs_fp[0]), float(hs_fp[1]))
            if isinstance(hs_fp, (list, tuple)) and len(hs_fp) == 2
            else None
        )
        dev = by_ref[ref]
        is_2r = kind == "package_2r"
        ic_mode = dev.interconnect_mode or raw[ref].get("interconnect_mode")
        if is_2r:
            if (
                ic_mode == "legacy_2r"
                or source.pad_groups is None
                or source.pad_groups.package_kind == "generic"
            ):
                jesd51_coupling = True
            else:
                jesd51_coupling = bool(source.jesd51_footprint_coupling)
            merged_ic = merge_interconnect_config(source.interconnect, dev.interconnect)
            rjc_bot = (
                dev.theta_jc_bottom_c_per_w
                if dev.theta_jc_bottom_c_per_w is not None
                else source.theta_jc_bottom_c_per_w
            )
            psi_jt = dev.psi_jt_c_per_w if dev.psi_jt_c_per_w is not None else source.psi_jt_c_per_w
            psi_jb = dev.psi_jb_c_per_w if dev.psi_jb_c_per_w is not None else source.psi_jb_c_per_w
            pad_groups = source.pad_groups
        else:
            jesd51_coupling = False
            merged_ic = None
            rjc_bot = psi_jt = psi_jb = None
            pad_groups = None
        sources[i] = replace(
            source,
            contact_wkb_hex=contact.wkb_hex,
            contact_clipped_to_board=domain is not None,
            theta_jb_c_per_w=jb,
            theta_jc_c_per_w=jc,
            theta_ja_c_per_w=None,
            theta_jc_bottom_c_per_w=rjc_bot,
            psi_jt_c_per_w=psi_jt,
            psi_jb_c_per_w=psi_jb,
            tj_max_c=None if kind == "pad_flux" else dev.tj_max_c,
            heatsink_rth_c_per_w=dev.heatsink_rth_c_per_w,
            heatsink_fin_height_mm=(
                float(raw_item["heatsink_fin_height_mm"])
                if raw_item.get("heatsink_fin_height_mm") is not None
                else source.heatsink_fin_height_mm
            ),
            heatsink_fin_density_per_cm=(
                float(raw_item["heatsink_fin_density_per_cm"])
                if raw_item.get("heatsink_fin_density_per_cm") is not None
                else source.heatsink_fin_density_per_cm
            ),
            heatsink_conductivity_w_per_mk=(
                float(raw_item["heatsink_conductivity_w_per_mk"])
                if raw_item.get("heatsink_conductivity_w_per_mk") is not None
                else source.heatsink_conductivity_w_per_mk
            ),
            heatsink_base_thickness_mm=(
                float(raw_item["heatsink_base_thickness_mm"])
                if raw_item.get("heatsink_base_thickness_mm") is not None
                else source.heatsink_base_thickness_mm
            ),
            heatsink_fin_thickness_mm=(
                float(raw_item["heatsink_fin_thickness_mm"])
                if raw_item.get("heatsink_fin_thickness_mm") is not None
                else source.heatsink_fin_thickness_mm
            ),
            heatsink_footprint_mm=(
                hs_fp_tuple if hs_fp_tuple is not None else source.heatsink_footprint_mm
            ),
            heatsink_h_conv_w_per_m2k=(
                float(raw_item["heatsink_h_conv_w_per_m2k"])
                if raw_item.get("heatsink_h_conv_w_per_m2k") is not None
                else source.heatsink_h_conv_w_per_m2k
            ),
            heatsink_rho_cp_j_per_m3k=(
                float(raw_item["heatsink_rho_cp_j_per_m3k"])
                if raw_item.get("heatsink_rho_cp_j_per_m3k") is not None
                else source.heatsink_rho_cp_j_per_m3k
            ),
            jesd51_footprint_coupling=jesd51_coupling,
            epad_region=source.epad_region if is_2r else None,
            pad_groups=pad_groups,
            interconnect=merged_ic,
            package_family=dev.package_family or metadata.get(ref, {}).get("family"),
        )
    return sources, kinds, areas


def _thermal_trial(board, data, get_grid, dc, metadata_board, *, comparison=False,
                   signature=None, projection=None, resistance=True, refresh=False,
                   scenario_key: str | None = None, volume_key: str | None = None):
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
        if not isinstance(data.get(flag, flag != "all_layers"), bool):
            raise ValueError(f"{flag} 必须为布尔值")
    if "small_board_convection" in data and not isinstance(data["small_board_convection"], bool):
        raise ValueError("small_board_convection 必须为布尔值")
    ambient = _number(data.get("ambient_temp_c", 25), "室温 (°C)", -40, 150)
    pitch = _number(data.get("dx_mm", 0.5), "网格 (mm)", 0.05, 5)
    emissivity = _number(data.get("emissivity", 0.85), "发射率", 0.0, 1.0)
    rad_sink_raw = data.get("radiation_sink_temp_c")
    radiation_sink_temp_c = (
        _number(rad_sink_raw, "辐射冷壁温度 (°C)", -270.0, 500.0)
        if rad_sink_raw is not None
        else None
    )
    mode = data.get("convection", "horizontal")
    if mode not in ("horizontal", "vertical", "forced", "constant", "vacuum"):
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
        _number(h_top_raw, "顶面换热系数 (W/m²·K)", 0.0, 2000.0)
        if mode in ("forced", "constant") and h_top_raw is not None
        else None
    )
    h_bot_override = (
        _number(h_bot_raw, "底面换热系数 (W/m²·K)", 0.0, 2000.0)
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
    from eprjphys.solvers.thermal_25d import parse_chassis_contact_specs, parse_edge_clamp_specs

    raw_clamps = data.get("edge_clamps") or []
    raw_chassis = data.get("chassis_contacts") or []
    # Validate clamp and chassis payloads up front before caching or solving.
    parse_edge_clamp_specs(raw_clamps)
    parse_chassis_contact_specs(raw_chassis)

    trial_env = ThermalEnvironmentIntent(
        convection=mode,
        airflow_m_per_s=speed,
        airflow_side=airflow_side if mode == "forced" else "both",
        airflow_char_length_mm=char_len_mm,
        h_conv_top_w_per_m2k=h_top_override,
        h_conv_bottom_w_per_m2k=h_bot_override,
        radiation=bool(data.get("radiation", True)),
        emissivity=emissivity,
        radiation_sink_temp_c=radiation_sink_temp_c,
        edge_cooling=bool(data.get("edge_cooling", data.get("board_end_cooling", True))),
        connector_cooling=bool(data.get("connector_cooling", data.get("board_end_cooling", False))),
        small_board_convection=bool(
            data.get("small_board_convection", mode not in ("constant", "vacuum"))
        ),
        edge_clamps=list(raw_clamps),
        chassis_contacts=list(raw_chassis),
    )
    materials = build_shared_thermal_materials(board, trial_env, ambient_temp_c=ambient)
    devices = _devices(board, data.get("devices", []))
    raw = {d["refdes"]: d for d in data.get("devices", [])}
    comp_meta_by_ref = _component_catalog_index(metadata_board, refdes_filter=set(raw))
    devices = _apply_operating_point(devices, raw, comp_meta_by_ref)
    if not devices and not dc:
        raise ValueError("请启用至少一个热源或打开焦耳热")
    sources, source_kinds, source_areas = _trial_heat_sources(board, devices, raw, comp_meta_by_ref)
    grid = get_grid(pitch)
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    connectors = data.get("connector_cooling", data.get("board_end_cooling", False))
    edges = data.get("edge_cooling", data.get("board_end_cooling", True))
    conductances = data.get("connector_conductance_w_per_k")
    solid_3d_fp = _solid_3d_cache_fingerprint(board, data)
    key = None
    canonical_dc = _canonical_dc_key(dc)
    if not comparison:
        key = _json_digest((
            signature, dx, xx.tobytes().hex(), yy.tobytes().hex(),
            ambient, materials, connectors, edges, conductances, raw_chassis,
            data.get("vias", True), data.get("copper", True),
            [replace(s, power_w=1.) for s in sources], canonical_dc,
            solid_3d_fp,
        ))

    def build():
        return _build_trial_model(board, data, grid, materials, sources, ambient)

    with _OPERATORS.lease(key, build, refresh=refresh) as state:
        model = state.model
        power = {source.name: source.power_w for source in sources}
        changed = any(
            power[r] != w
            for r, w in zip(model.port_refs, model.port_power_w, strict=True)
            if r in power
        )
        solve_mode = str(data.get("mode", "steady"))
        if solve_mode not in ("steady", "transient"):
            raise ValueError("mode 仅支持 steady 或 transient。")
        tr_res = None
        tr_opts = None
        if solve_mode == "transient":
            from eprjphys.orchestration.thermal_schemas import (
                PowerWaveformSpec,
                ThermalTransientOptions,
            )
            from eprjphys.solvers.thermal_25d import evaluate_power_waveform

            raw_tr = data.get("transient")
            if raw_tr is not None and not isinstance(raw_tr, Mapping):
                raise ValueError("transient 配置必须为对象。")
            tr_opts = ThermalTransientOptions.model_validate(dict(raw_tr) if raw_tr else {})
            if changed:
                model.set_device_powers(power)
                state.result = None

            init_temp_c: np.ndarray | float | None = ambient
            init_junc_temp_c: Mapping[str, float] | float | None = None
            joule_map_w: np.ndarray | None = None
            joule_ref_temp_c: np.ndarray | float | None = None
            iterations = 0
            feedback_ok = True
            joule_power_w = 0.0
            supply_joule_power_w = 0.0
            ground_joule_power_w = 0.0
            drop_mv = None
            joule_rails_summary: list[dict[str, Any]] = []
            return_net: str | None = None
            return_notes: tuple[str, ...] = ()

            if tr_opts.initial_state == "steady_preheat":
                if dc:
                    from .thermal_feedback import solve_feedback_rails

                    fb = solve_feedback_rails(board, dc, grid, model, ambient)
                    preheat_res = fb.result
                    iterations = fb.iterations
                    feedback_ok = fb.converged
                    joule_map_w = np.asarray(fb.total_joule_map_w, dtype=np.float64)
                    joule_ref_temp_c = preheat_res.temperature_c
                    joule_power_w = fb.joule_power_w
                    supply_joule_power_w = fb.supply_joule_power_w
                    ground_joule_power_w = fb.ground_joule_power_w
                    drop_mv = fb.drop_mv
                    joule_rails_summary = list(fb.rail_losses)
                    return_net = preheat_res.return_net
                    return_notes = tuple(preheat_res.return_notes)
                else:
                    init_delta = initial_board_rise(model, sum(power.values()))
                    preheat_res = model.solve_with_joule(
                        joule_power_map_w=None, rad_tol_c=5e-4, rad_max_iter=32,
                        _initial_delta_t_full=init_delta,
                    )
                init_temp_c = preheat_res.temperature_c
                init_junc_temp_c = {
                    dr.refdes: dr.junction_temp_c
                    for dr in preheat_res.device_results
                    if dr.junction_temp_c is not None
                }
            else:
                if tr_opts.initial_state == "scalar":
                    scalar_t0 = ambient if tr_opts.initial_temp_c is None else float(tr_opts.initial_temp_c)
                    init_temp_c = scalar_t0
                    init_junc_temp_c = scalar_t0
                if dc:
                    from eprjphys.solvers.dc_ir_25d import CachedDCIRModel
                    from eprjphys.solvers.loop_ir import build_return_model

                    from .thermal_feedback import _normalize_dc_specs

                    t_init_val = float(init_temp_c) if isinstance(init_temp_c, (int, float)) else ambient
                    return_nets: list[str] = []
                    return_notes_acc: list[str] = []
                    max_drop = 0.0
                    for raw_dc in _normalize_dc_specs(dc):
                        dc_copy = dict(raw_dc)
                        include_ground = bool(dc_copy.pop("include_loop_gnd", False))
                        ground_net = dc_copy.pop("gnd_net", None)
                        rail = CachedDCIRModel.from_board(
                            board,
                            **dc_copy,
                            dx_mm=grid.dx_mm,
                            dy_mm=grid.dx_mm,
                            max_grid_cells=grid.max_grid_cells,
                            discretization=grid,
                            ignore_disconnected_sinks=True,
                        )
                        temp_arr = np.full(rail.copper_mask.shape, t_init_val, dtype=float)
                        ir = rail.solve_with_temperature(temp_c=temp_arr)
                        rail_supply_w = float(ir.joule_power_map_w.sum())
                        rail_drop_mv = 1000.0 * float(ir.max_ir_drop_v)
                        max_drop = max(max_drop, rail_drop_mv)
                        rail_map = np.asarray(ir.joule_power_map_w, dtype=np.float64)
                        joule_map_w = rail_map if joule_map_w is None else joule_map_w + rail_map
                        supply_joule_power_w += rail_supply_w
                        rail_ground_w = 0.0
                        rail_ret_net: str | None = None
                        rail_ret_notes: tuple[str, ...] = ()
                        if include_ground:
                            path, ground = build_return_model(
                                board,
                                power=ir,
                                **dc_copy,
                                gnd_net=ground_net,
                                max_grid_cells=grid.max_grid_cells,
                            )
                            ground_ir = ground.solve_with_temperature(temp_c=temp_arr)
                            joule_map_w = joule_map_w + np.asarray(
                                ground_ir.joule_power_map_w, dtype=np.float64
                            )
                            rail_ground_w = float(ground_ir.joule_power_w)
                            ground_joule_power_w += rail_ground_w
                            rail_ret_net = path.net
                            if rail_ret_net and rail_ret_net not in return_nets:
                                return_nets.append(rail_ret_net)
                            rail_ret_notes = tuple(path.notes)
                            for note in rail_ret_notes:
                                if note not in return_notes_acc:
                                    return_notes_acc.append(note)
                        joule_rails_summary.append(
                            {
                                "net": str(dc_copy["net"]),
                                "current_a": float(dc_copy["total_current_a"]),
                                "supply_joule_power_w": rail_supply_w,
                                "ground_joule_power_w": rail_ground_w,
                                "joule_power_w": rail_supply_w + rail_ground_w,
                                "drop_mv": rail_drop_mv,
                                "include_loop_gnd": include_ground,
                                "return_net": rail_ret_net,
                                "ground_return_estimated": bool(rail_ret_notes),
                                "return_notes": list(rail_ret_notes),
                            }
                        )
                    if joule_map_w is not None and not np.isfinite(joule_map_w).all():
                        raise ValueError("焦耳热功率场无效，请核对边界和电流")
                    joule_ref_temp_c = t_init_val
                    joule_power_w = supply_joule_power_w + ground_joule_power_w
                    drop_mv = max_drop
                    if return_nets:
                        return_net = return_nets[0] if len(return_nets) == 1 else ", ".join(return_nets)
                        return_notes = tuple(return_notes_acc)

            default_wf = (
                tr_opts.waveform.model_dump(mode="json", exclude_none=True)
                if tr_opts.waveform is not None
                else None
            )
            device_waveforms: dict[str, dict[str, Any]] = {}
            junc_caps: dict[str, float] = {}
            for ref, dev_raw in raw.items():
                if dev_raw.get("waveform") is not None:
                    wf_spec = PowerWaveformSpec.model_validate(dev_raw["waveform"])
                    device_waveforms[ref] = wf_spec.model_dump(mode="json", exclude_none=True)
                elif default_wf is not None:
                    device_waveforms[ref] = default_wf
                if dev_raw.get("junction_capacitance_j_per_k") is not None:
                    junc_caps[ref] = float(dev_raw["junction_capacitance_j_per_k"])

            j_wf_spec = tr_opts.joule_waveform or tr_opts.waveform
            j_wf_dict = (
                j_wf_spec.model_dump(mode="json", exclude_none=True)
                if j_wf_spec is not None
                else None
            )
            joule_scale = (
                (lambda t_val, _wf=j_wf_dict: evaluate_power_waveform(_wf, t_val))
                if j_wf_dict is not None
                else 1.0
            )
            tr_res = model.solve_transient(
                duration_s=tr_opts.duration_s,
                dt_s=tr_opts.dt_s,
                n_steps=tr_opts.n_steps,
                time_grid_mode=tr_opts.time_grid_mode,
                joule_power_map_w=joule_map_w,
                device_waveforms=device_waveforms or None,
                joule_power_scale=joule_scale,
                joule_ref_temp_c=joule_ref_temp_c,
                initial_temp_c=init_temp_c,
                initial_junction_temp_c=init_junc_temp_c,
                junction_capacitance_j_per_k=junc_caps if junc_caps else None,
                use_default_junction_capacitance=tr_opts.use_default_junction_capacitance,
                rad_tol_c=1.0e-3,
                rad_max_iter=12,
                record_snapshots=tr_opts.max_snapshots > 0,
                max_snapshots=tr_opts.max_snapshots,
            )
            result = tr_res.final_result
            result.ground_joule_power_w = ground_joule_power_w
            result.return_net = return_net
            result.return_notes = return_notes
            all_converged = bool(np.all(tr_res.boundary_converged))
            step_tols = np.maximum(
                1.0e-7, 1.0e-4 * np.asarray(tr_res.total_power_w, dtype=np.float64)
            )
            step_errs = np.asarray(tr_res.heat_balance_error_w, dtype=np.float64)
            all_balanced = bool(
                np.all(np.isfinite(step_errs)) and np.all(np.abs(step_errs) <= step_tols)
            )
            max_bal_err = float(np.max(np.abs(step_errs))) if step_errs.size else 0.0
            self_rth_map = {}
            matrix = None
        else:
            if changed or state.result is None:
                initial_delta = None
                if comparison and projection:
                    initial_delta = prolong_delta(projection.pop(), model)
                if changed:
                    if state.result is not None:
                        initial_delta = model._last_delta_t_flat
                        if model._port_solutions is not None and not model._last_converged_clamped:
                            delta = np.array([power.get(r, 0.0) for r in model.port_refs]) - model.port_power_w
                            predicted = initial_delta + np.einsum(
                                "ij,j->i", model._port_solutions, delta
                            )
                            if np.all(predicted > -1.e-6):
                                initial_delta = predicted
                    model.set_device_powers(power)
                if dc:
                    from .thermal_feedback import solve_feedback_rails

                    fb = solve_feedback_rails(
                        board, dc, grid, model, ambient, initial_delta=initial_delta
                    )
                    result = fb.result
                    state.iterations = fb.iterations
                    state.feedback_ok = fb.converged
                    state.joule_power_w = fb.joule_power_w
                    state.supply_joule_power_w = fb.supply_joule_power_w
                    state.ground_joule_power_w = fb.ground_joule_power_w
                    state.drop_mv = fb.drop_mv
                    state.joule_rails_summary = fb.rail_losses
                else:
                    if initial_delta is None:
                        initial_delta = initial_board_rise(model, sum(power.values()))
                    result = model.solve_with_joule(
                        joule_power_map_w=None, rad_tol_c=5e-4, rad_max_iter=32,
                        _initial_delta_t_full=initial_delta, _refinement=comparison,
                    )
                state.result = result if result.boundary_converged and state.feedback_ok else None
            else:
                result = state.result
            iterations, feedback_ok = state.iterations, state.feedback_ok
            joule_power_w, drop_mv = state.joule_power_w, state.drop_mv
            supply_joule_power_w = state.supply_joule_power_w
            ground_joule_power_w = state.ground_joule_power_w
            joule_rails_summary = list(state.joule_rails_summary)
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
        solid_3d_prep_warnings = tuple(getattr(model, "solid_3d_prep_warnings", ()))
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
    boundary_converged = all_converged if tr_res is not None else bool(result.boundary_converged)
    if not boundary_converged or not feedback_ok:
        notes.append("热边界或电热反馈未收敛")
    if tr_res is not None:
        heat_balance_ok = all_balanced
    else:
        heat_balance_ok = (
            math.isfinite(result.heat_balance_error_w)
            and abs(result.heat_balance_error_w) <= max(1e-7, 1e-4 * result.total_power_w)
        )
    if not heat_balance_ok:
        notes.append("热平衡误差过大")
    if not np.isfinite(result.temperature_c).all():
        raise ValueError("温度场无效，请核对边界和功耗")

    source_map = {s.name: s for s in sources}
    rows = []
    for device in result.device_results:
        source = source_map.get(device.refdes)
        raw_device = raw.get(device.refdes)
        if source is None or raw_device is None:
            continue
        c_info = comp_meta_by_ref.get(device.refdes, {})
        role = c_info.get("role", "ic")
        is_passive = role in _PASSIVE_ROLES
        row = asdict(device)
        row.update(
            role=role,
            is_passive=is_passive,
            theta_jb=source.theta_jb_c_per_w,
            theta_jc=source.theta_jc_c_per_w,
            theta_jc_bottom=source.theta_jc_bottom_c_per_w,
            psi_jt=source.psi_jt_c_per_w,
            psi_jb=source.psi_jb_c_per_w,
            region=list(source.region),
            heat_source_kind=source_kinds[device.refdes],
            source_area_mm2=source_areas[device.refdes],
        )
        # A reference board theta-JA does not define a junction-to-board path.
        if device.model_kind == "surface":
            if is_passive and source.tj_max_c is not None:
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
        if not resistance or tr_res is not None:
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
                    tj_max_c=source.tj_max_c if row["junction_temp_c"] is not None or is_passive else None,
                    theta_self_c_per_w=theta,
                )
            )
        if tr_res is not None:
            ref = device.refdes
            peak_b = tr_res.device_peak_board_temp_c.get(ref, float(device.board_temp_c))
            peak_j = tr_res.device_peak_junction_temp_c.get(ref) if row["junction_temp_c"] is not None else None
            row["final_board_temp_c"] = float(device.board_temp_c)
            row["final_junction_temp_c"] = row["junction_temp_c"]
            row["peak_board_temp_c"] = float(peak_b)
            row["peak_junction_temp_c"] = float(peak_j) if peak_j is not None else None
            row["board_temp_c"] = float(peak_b)
            if peak_j is not None:
                row["junction_temp_c"] = float(peak_j)
                if source.tj_max_c is not None:
                    row["margin_c"] = float(source.tj_max_c - peak_j)
                    row["over_temp"] = bool(peak_j > source.tj_max_c)
            elif is_passive and source.tj_max_c is not None:
                row["margin_c"] = float(source.tj_max_c - peak_b)
                row["over_temp"] = bool(peak_b > source.tj_max_c)
            row["worst_margin_c"] = row["margin_c"]
            row["t_reach_tj_max_s"] = tr_res.device_t_reach_tj_max_s.get(ref)
        _assess_device(row, c_info, raw_device, notes)
        row["board_rise_c"] = row["board_temp_c"] - ambient
        row["junction_rise_c"] = (
            row["junction_temp_c"] - ambient if row["junction_temp_c"] is not None else None
        )
        if not (boundary_converged and feedback_ok and heat_balance_ok):
            row["status"]["verification_status"] = "unverified"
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
    worst_ic = min(ic_margin_rows, key=lambda r: float(r["margin_c"]), default=None)
    worst_passive = min(passive_margin_rows, key=lambda r: float(r["margin_c"]), default=None)

    if np.any(board_area_frac > 0.0):
        min_temp_c = float(result.temperature_c[:, board_area_frac > 0.0].min())
    else:
        min_temp_c = float(result.temperature_c.min())

    device_power_w = math.fsum(s.power_w for s in sources)

    # Bound transport independently of the solve. Expose all layers on opt-in (`all_layers=True`).
    all_layers = bool(data.get("all_layers", False))
    layer_z_mm = [float(z) for z in result.layer_z_mm]
    layer_indices = (
        []
        if comparison
        else (list(range(len(cu_layers))) if all_layers else sorted({0, len(cu_layers) - 1}))
    )
    fields = []
    displayed = result.peak_map_c if result.peak_map_c is not None else result.temperature_c
    origin_mm = [float(xx[0] - dx / 2), float(yy[0] - dx / 2)]
    solids_data = _extract_solid_volumes(result)
    geom_key = (
        str(signature[1])
        if isinstance(signature, tuple) and len(signature) >= 2 and signature[1]
        else ""
    )
    resolved_scenario_key = str(volume_key or scenario_key or "").strip()
    resolved_volume_key: str | None = resolved_scenario_key or None
    if not comparison and resolved_scenario_key:
        cached_snapshots: list[dict[str, Any]] | None = None
        if tr_res is not None and tr_res.snapshots:
            cached_snapshots = []
            for s_time, s_res in zip(tr_res.snapshot_times_s, tr_res.snapshots, strict=True):
                s_disp = s_res.peak_map_c if s_res.peak_map_c is not None else s_res.temperature_c
                cached_snapshots.append(
                    {
                        "time_s": float(s_time),
                        "temperature_c": np.asarray(s_disp, dtype=np.float32).copy(),
                        "solids": _extract_solid_volumes(s_res),
                    }
                )
        _store_spatial_volume(
            resolved_scenario_key,
            geometry_hash=geom_key,
            layer_names=tuple(layer_names),
            layer_z_mm=tuple(layer_z_mm),
            origin_mm=(origin_mm[0], origin_mm[1]),
            dx_mm=float(dx),
            nx=len(xx),
            ny=len(yy),
            temperature_c=np.asarray(displayed, dtype=np.float32).copy(),
            board_mask=(
                np.asarray(board_area_frac > 0.0, dtype=bool).copy()
                if np.any(board_area_frac > 0.0)
                else None
            ),
            ambient_temp_c=float(ambient),
            solids=solids_data,
            snapshots=cached_snapshots,
        )
    for i in layer_indices:
        temp = displayed[i]
        fields.append(
            dict(
                layer=layer_names[i],
                z_mm=layer_z_mm[i],
                temp_c=np.round(temp.ravel(), 4).tolist(),
            )
        )
    solid_results_payload = {
        s_name: dict(
            name=s_res.name,
            refdes=s_res.refdes or None,
            voxel_count=int(s_res.voxel_count),
            peak_temp_c=float(s_res.peak_temp_c),
            mean_temp_c=float(s_res.mean_temp_c),
            min_temp_c=float(s_res.min_temp_c),
            total_volume_m3=float(s_res.total_volume_m3),
            heat_capacity_j_per_k=float(s_res.heat_capacity_j_per_k),
            power_in_w=float(s_res.power_in_w),
            convection_heat_w=float(s_res.convection_heat_w),
            radiation_heat_w=float(s_res.radiation_heat_w),
            fixed_bc_heat_w=float(s_res.fixed_bc_heat_w),
            surface_area_scale=float(s_res.surface_area_scale),
            die_peak_temp_c=(
                float(s_res.die_peak_temp_c) if s_res.die_peak_temp_c is not None else None
            ),
            pcb_contact_temp_c=(
                float(s_res.pcb_contact_temp_c) if s_res.pcb_contact_temp_c is not None else None
            ),
            pcb_contact_area_mm2=float(s_res.pcb_contact_area_mm2),
            exterior_area_mm2=float(s_res.exterior_area_mm2),
            heat_to_board_w=float(s_res.heat_to_board_w),
            heat_to_ambient_w=float(s_res.heat_to_ambient_w),
            solid_names=list(s_res.solid_names),
            warnings=list(s_res.warnings),
        )
        for s_name, s_res in result.solid_results.items()
    }
    solid_patch_power_w = math.fsum(
        float(s_res.power_in_w)
        for s_res in result.solid_results.values()
        if not s_res.refdes
    )
    solid_3d_results_payload = []
    for sr in getattr(result, "solid_3d_results", ()):
        s_row = asdict(sr)
        s_row["solid_names"] = list(sr.solid_names)
        s_row["warnings"] = list(sr.warnings)
        solid_3d_results_payload.append(s_row)
    merged_solid_3d_warnings = list(
        dict.fromkeys([
            *solid_3d_prep_warnings,
            *getattr(result, "solid_3d_warnings", ()),
        ])
    )
    out_payload = dict(
        geometry_hash=geom_key,
        scenario_key=resolved_scenario_key,
        devices=rows,
        solid_3d_results=solid_3d_results_payload,
        solid_3d_warnings=merged_solid_3d_warnings,
        fields=fields,
        layer_names=list(layer_names),
        layer_z_mm=layer_z_mm,
        nx=len(xx),
        ny=len(yy),
        dx_mm=dx,
        origin_mm=origin_mm,
        ambient_temp_c=ambient,
        peak_rise_c=result.peak_temp_rise_c,
        solver_used=result.solver_used,
        grid_cells=model.n_grid,
        solver_nodes=model.n_total,
        estimated_workspace_mib=math.ceil(
            _thermal_workspace(model.n_grid, data.get("copper", True)) / _MIB
        ),
        boundary_iterations=result.radiation_iterations,
        linear_residual_norm=result.residual_norm,
        peak_temp_c=result.peak_temp_c,
        min_temp_c=min_temp_c,
        max_junction_temp_c=max_junc_c,
        lowest_tj_margin_c=float(worst_ic["margin_c"]) if worst_ic is not None else None,
        lowest_tj_margin_refdes=worst_ic["refdes"] if worst_ic is not None else None,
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
        ground_joule_power_w=ground_joule_power_w if dc else result.ground_joule_power_w,
        supply_joule_power_w=supply_joule_power_w if dc else (joule_power_w - result.ground_joule_power_w),
        joule_rails=joule_rails_summary,
        return_net=result.return_net,
        ground_return_estimated=bool(result.return_notes),
        return_notes=list(result.return_notes),
        total_thermal_power_w=device_power_w + joule_power_w + solid_patch_power_w,
        drop_mv=drop_mv,
        stage="full" if (resistance or tr_res is not None) else "temperature",
        thermal_stage="full" if (resistance or tr_res is not None) else "temperature",
        resistance_pending=not resistance and tr_res is None,
        thermal_resistance_included=resistance and tr_res is None,
        thermal_resistance_matrix=matrix,
        connector_cooling=connectors,
        edge_cooling=edges,
        feedback_iterations=iterations,
        feedback_converged=feedback_ok,
        face_heat_w=result.face_convection_heat_w + result.face_radiation_heat_w,
        face_convection_heat_w=result.face_convection_heat_w,
        face_radiation_heat_w=result.face_radiation_heat_w,
        boundary_converged=result.boundary_converged,
        ambient_heat_w=result.ambient_heat_w,
        edge_heat_w=result.edge_heat_w,
        board_sink_heat_w=result.board_sink_heat_w,
        chassis_heat_w=result.chassis_heat_w,
        clamp_heat_w=list(result.clamp_heat_w),
        clamp_total_heat_w=float(sum(result.clamp_heat_w)),
        radiation_sink_temp_c=radiation_sink_temp_c,
        top_package_heat_w=result.top_package_heat_w,
        solid_results=solid_results_payload,
        solid_convection_heat_w=float(result.solid_convection_heat_w),
        solid_radiation_heat_w=float(result.solid_radiation_heat_w),
        solid_fixed_bc_heat_w=float(result.solid_fixed_bc_heat_w),
        heat_balance_error_w=result.heat_balance_error_w,
        heat_balance_ok=heat_balance_ok,
        heat_balance_relative_error=(
            abs(result.heat_balance_error_w) / result.total_power_w
            if result.total_power_w > 0 else None
        ),
        h_conv_top_w_per_m2k=round(result.mean_h_conv_top_w_per_m2k, 2),
        h_conv_bottom_w_per_m2k=round(result.mean_h_conv_bottom_w_per_m2k, 2),
        bottom_rayleigh=ra_down,
    )
    if resolved_volume_key is not None:
        out_payload["volume_key"] = resolved_volume_key
    if solids_data and not comparison:
        out_payload["solid_voxels"] = _serialize_solid_voxels(solids_data)
    if tr_res is not None:
        peak_over_time = float(np.max(tr_res.peak_temp_c))
        snap_payloads = []
        snap_min = float("inf")
        snap_max = float("-inf")
        for s_time, s_res in zip(tr_res.snapshot_times_s, tr_res.snapshots, strict=True):
            s_disp = s_res.peak_map_c if s_res.peak_map_c is not None else s_res.temperature_c
            if np.any(board_area_frac > 0.0):
                s_min = float(s_res.temperature_c[:, board_area_frac > 0.0].min())
            else:
                s_min = float(s_res.temperature_c.min())
            snap_min = min(snap_min, s_min)
            snap_max = max(snap_max, float(s_res.peak_temp_c))
            s_fields = [
                dict(layer=layer_names[i], z_mm=layer_z_mm[i], temp_c=np.round(s_disp[i].ravel(), 4).tolist())
                for i in layer_indices
            ]
            s_solids = _extract_solid_volumes(s_res)
            snap_item = dict(
                time_s=float(s_time),
                peak_temp_c=float(s_res.peak_temp_c),
                min_temp_c=s_min,
                mean_temp_c=float(s_res.mean_temp_c),
                total_power_w=float(s_res.total_power_w),
                fields=s_fields,
            )
            if s_solids and not comparison:
                snap_item["solid_voxels"] = _serialize_solid_voxels(s_solids)
            snap_payloads.append(snap_item)
        if not math.isfinite(snap_min):
            snap_min = min_temp_c
        if not math.isfinite(snap_max):
            snap_max = peak_over_time
        out_payload["mode"] = "transient"
        out_payload["peak_temp_c"] = peak_over_time
        out_payload["peak_rise_c"] = peak_over_time - ambient
        out_payload["boundary_converged"] = all_converged
        out_payload["heat_balance_error_w"] = max_bal_err
        out_payload["heat_balance_ok"] = all_balanced
        out_payload["transient"] = dict(
            duration_s=float(tr_res.times_s[-1]),
            n_steps=int(len(tr_res.times_s) - 1),
            time_grid_mode=tr_opts.time_grid_mode if tr_opts is not None else "piecewise_uniform",
            initial_state=tr_opts.initial_state if tr_opts is not None else "ambient",
            times_s=[float(v) for v in tr_res.times_s],
            peak_temp_c=[float(v) for v in tr_res.peak_temp_c],
            peak_temp_rise_c=[float(v) for v in tr_res.peak_temp_rise_c],
            mean_temp_c=[float(v) for v in tr_res.mean_temp_c],
            total_power_w=[float(v) for v in tr_res.total_power_w],
            storage_heat_w=[float(v) for v in tr_res.storage_heat_w],
            heat_balance_error_w=[float(v) for v in tr_res.heat_balance_error_w],
            boundary_converged=[bool(v) for v in tr_res.boundary_converged],
            all_steps_converged=all_converged,
            all_steps_balanced=all_balanced,
            max_heat_balance_error_w=max_bal_err,
            total_heat_capacity_j_per_k=float(tr_res.total_heat_capacity_j_per_k),
            preconditioner_builds=int(tr_res.preconditioner_builds),
            device_junction_temps_c={
                ref: [float(v) for v in arr]
                for ref, arr in tr_res.device_junction_temps_c.items()
            },
            device_board_temps_c={
                ref: [float(v) for v in arr]
                for ref, arr in tr_res.device_board_temps_c.items()
            },
            device_powers_w={
                ref: [float(v) for v in arr]
                for ref, arr in tr_res.device_powers_w.items()
            },
            device_peak_junction_temp_c=dict(tr_res.device_peak_junction_temp_c),
            device_peak_board_temp_c=dict(tr_res.device_peak_board_temp_c),
            device_worst_margin_c=dict(tr_res.device_worst_margin_c),
            device_t_reach_tj_max_s=dict(tr_res.device_t_reach_tj_max_s),
            snapshot_scale_min_c=float(snap_min),
            snapshot_scale_max_c=float(snap_max),
            snapshots=snap_payloads,
        )
    return out_payload


_THERMAL_CACHE_LOCK = threading.Lock()
_THERMAL_CATALOG_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_TRIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_SPATIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_SPATIAL_LATEST_BY_GEOM: dict[str, str] = {}
_MAX_CATALOG_CACHE = 24
_MAX_TRIAL_CACHE = 16
_MAX_SPATIAL_CACHE_BYTES = 128 * 1024 * 1024  # 128 MiB ceiling for cached 3D/transient volumes
_MAX_CACHED_TRIAL_FIELD_SAMPLES = 1_000_000
MIN_SPATIAL_SAMPLES = 2
MAX_SPATIAL_SAMPLES = 512


def _extract_solid_volumes(res: Any) -> list[dict[str, Any]]:
    """Extract float32 3D solid voxel arrays from both solid_results and solid_3d_results."""
    solids: list[dict[str, Any]] = []
    solid_map = getattr(res, "solid_results", None)
    if isinstance(solid_map, Mapping):
        for name, sres in solid_map.items():
            centers = getattr(sres, "centers_mm", None)
            sizes = getattr(sres, "cell_sizes_mm", None)
            temps = getattr(sres, "temperatures_c", None)
            if centers is None or sizes is None or temps is None:
                continue
            c_arr = np.asarray(centers, dtype=np.float32)
            s_arr = np.asarray(sizes, dtype=np.float32)
            t_arr = np.asarray(temps, dtype=np.float32).ravel()
            if c_arr.ndim != 2 or c_arr.shape[1] != 3 or c_arr.shape[0] == 0 or t_arr.size != c_arr.shape[0]:
                continue
            half = 0.5 * s_arr
            aabb_min = np.min(c_arr - half, axis=0)
            aabb_max = np.max(c_arr + half, axis=0)
            solid_name = str(getattr(sres, "name", None) or name)
            solids.append(
                {
                    "solid_id": solid_name,
                    "name": solid_name,
                    "refdes": None,
                    "kind": "voxel_solid",
                    "centers_mm": c_arr.copy(),
                    "cell_sizes_mm": s_arr.copy(),
                    "temperatures_c": t_arr.copy(),
                    "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                    "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                    "peak_temp_c": float(getattr(sres, "peak_temp_c", float(np.max(t_arr)))),
                    "mean_temp_c": float(getattr(sres, "mean_temp_c", float(np.mean(t_arr)))),
                    "min_temp_c": float(getattr(sres, "min_temp_c", float(np.min(t_arr)))),
                }
            )
    mesh_list = getattr(res, "solid_3d_results", None)
    if isinstance(mesh_list, (list, tuple)):
        for idx, mres in enumerate(mesh_list):
            centers = getattr(mres, "centers_mm", None)
            sizes = getattr(mres, "cell_sizes_mm", None)
            temps = getattr(mres, "temperatures_c", None)
            if centers is None or sizes is None or temps is None:
                continue
            c_arr = np.asarray(centers, dtype=np.float32)
            s_arr = np.asarray(sizes, dtype=np.float32)
            t_arr = np.asarray(temps, dtype=np.float32).ravel()
            if c_arr.ndim != 2 or c_arr.shape[1] != 3 or c_arr.shape[0] == 0 or t_arr.size != c_arr.shape[0]:
                continue
            half = 0.5 * s_arr
            aabb_min = np.min(c_arr - half, axis=0)
            aabb_max = np.max(c_arr + half, axis=0)
            refdes = str(getattr(mres, "refdes", "") or f"SOLID3D_{idx + 1}")
            snames = tuple(str(n) for n in (getattr(mres, "solid_names", ()) or ()))
            solids.append(
                {
                    "solid_id": refdes,
                    "name": snames[0] if len(snames) == 1 else refdes,
                    "refdes": refdes,
                    "solid_names": snames,
                    "kind": "mesh_solid_3d",
                    "centers_mm": c_arr.copy(),
                    "cell_sizes_mm": s_arr.copy(),
                    "temperatures_c": t_arr.copy(),
                    "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                    "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                    "peak_temp_c": float(getattr(mres, "peak_temp_c", float(np.max(t_arr)))),
                    "mean_temp_c": float(getattr(mres, "mean_temp_c", float(np.mean(t_arr)))),
                    "min_temp_c": float(np.min(t_arr)),
                }
            )
    return solids


def _serialize_solid_voxels(solids: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize float32 3D solid voxel volumes into compact JSON-ready dicts."""
    out: list[dict[str, Any]] = []
    for s in solids:
        c_arr = np.asarray(s["centers_mm"], dtype=np.float32)
        s_arr = np.asarray(s["cell_sizes_mm"], dtype=np.float32)
        t_arr = np.asarray(s["temperatures_c"], dtype=np.float32).ravel()
        out.append(
            {
                "solid_id": s["solid_id"],
                "name": s["name"],
                "refdes": s.get("refdes"),
                "kind": s.get("kind", "voxel_solid"),
                "voxel_count": int(t_arr.size),
                "aabb_min_mm": [round(float(v), 4) for v in s["aabb_min_mm"]],
                "aabb_max_mm": [round(float(v), 4) for v in s["aabb_max_mm"]],
                "peak_temp_c": round(float(s["peak_temp_c"]), 2),
                "mean_temp_c": round(float(s["mean_temp_c"]), 2),
                "min_temp_c": round(float(s["min_temp_c"]), 2),
                "centers_mm": np.round(c_arr.ravel(), 4).tolist(),
                "cell_sizes_mm": np.round(s_arr.ravel(), 4).tolist(),
                "temperatures_c": np.round(t_arr, 2).tolist(),
            }
        )
    return out


def _deserialize_solid_voxels(raw_list: Any) -> list[dict[str, Any]]:
    """Reconstruct float32 3D solid voxel volumes from serialized dicts."""
    if not isinstance(raw_list, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        c_raw = item.get("centers_mm")
        s_raw = item.get("cell_sizes_mm")
        t_raw = item.get("temperatures_c")
        if c_raw is None or s_raw is None or t_raw is None:
            continue
        t_arr = np.asarray(t_raw, dtype=np.float32).ravel()
        n = int(t_arr.size)
        if n == 0:
            continue
        c_arr = np.asarray(c_raw, dtype=np.float32).reshape(n, 3)
        s_arr = np.asarray(s_raw, dtype=np.float32).reshape(n, 3)
        half = 0.5 * s_arr
        aabb_min = np.min(c_arr - half, axis=0)
        aabb_max = np.max(c_arr + half, axis=0)
        sid = str(item.get("solid_id") or item.get("name") or "solid")
        out.append(
            {
                "solid_id": sid,
                "name": str(item.get("name") or sid),
                "refdes": item.get("refdes"),
                "kind": str(item.get("kind") or "voxel_solid"),
                "centers_mm": c_arr,
                "cell_sizes_mm": s_arr,
                "temperatures_c": t_arr,
                "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                "peak_temp_c": float(item.get("peak_temp_c", float(np.max(t_arr)))),
                "mean_temp_c": float(item.get("mean_temp_c", float(np.mean(t_arr)))),
                "min_temp_c": float(item.get("min_temp_c", float(np.min(t_arr)))),
            }
        )
    return out


def _estimate_volume_bytes(entry: Mapping[str, Any]) -> int:
    """Estimate memory footprint in bytes for LRU ceiling enforcement."""
    total = 0
    temp = entry.get("temperature_c")
    if isinstance(temp, np.ndarray):
        total += int(temp.nbytes)
    mask = entry.get("board_mask")
    if isinstance(mask, np.ndarray):
        total += int(mask.nbytes)
    for solid in entry.get("solids") or ():
        for k in ("centers_mm", "cell_sizes_mm", "temperatures_c"):
            arr = solid.get(k)
            if isinstance(arr, np.ndarray):
                total += int(arr.nbytes)
    for snap in entry.get("snapshots") or ():
        stemp = snap.get("temperature_c")
        if isinstance(stemp, np.ndarray):
            total += int(stemp.nbytes)
        for solid in snap.get("solids") or ():
            for k in ("centers_mm", "cell_sizes_mm", "temperatures_c"):
                arr = solid.get(k)
                if isinstance(arr, np.ndarray):
                    total += int(arr.nbytes)
    return total


def _store_spatial_volume(
    scenario_key: str,
    *,
    geometry_hash: str = "",
    layer_names: tuple[str, ...],
    layer_z_mm: tuple[float, ...],
    origin_mm: tuple[float, float],
    dx_mm: float,
    nx: int,
    ny: int,
    temperature_c: np.ndarray,
    board_mask: np.ndarray | None = None,
    ambient_temp_c: float = 25.0,
    solids: list[dict[str, Any]] | None = None,
    snapshots: list[dict[str, Any]] | None = None,
) -> None:
    key = str(scenario_key or "").strip()
    if not key:
        return
    if temperature_c.ndim != 3 or temperature_c.size == 0 or nx <= 0 or ny <= 0 or dx_mm <= 0:
        return
    if int(temperature_c.size) > _MAX_CACHED_TRIAL_FIELD_SAMPLES * 4:
        return
    norm_solids: list[dict[str, Any]] = []
    for s in solids or ():
        norm_solids.append(
            {
                **s,
                "centers_mm": np.asarray(s["centers_mm"], dtype=np.float32),
                "cell_sizes_mm": np.asarray(s["cell_sizes_mm"], dtype=np.float32),
                "temperatures_c": np.asarray(s["temperatures_c"], dtype=np.float32).ravel(),
            }
        )
    norm_snapshots: list[dict[str, Any]] = []
    for snap in snapshots or ():
        s_solids = [
            {
                **ss,
                "centers_mm": np.asarray(ss["centers_mm"], dtype=np.float32),
                "cell_sizes_mm": np.asarray(ss["cell_sizes_mm"], dtype=np.float32),
                "temperatures_c": np.asarray(ss["temperatures_c"], dtype=np.float32).ravel(),
            }
            for ss in (snap.get("solids") or ())
        ]
        norm_snapshots.append(
            {
                "time_s": float(snap["time_s"]),
                "temperature_c": np.asarray(snap["temperature_c"], dtype=np.float32),
                "solids": s_solids,
            }
        )
    clean_geom = str(geometry_hash or "").strip()
    entry: dict[str, Any] = {
        "scenario_key": key,
        "volume_key": key,
        "geometry_hash": clean_geom,
        "layer_names": tuple(str(n) for n in layer_names),
        "layer_z_mm": tuple(float(z) for z in layer_z_mm),
        "origin_mm": (float(origin_mm[0]), float(origin_mm[1])),
        "dx_mm": float(dx_mm),
        "nx": int(nx),
        "ny": int(ny),
        "temperature_c": np.asarray(temperature_c, dtype=np.float32),
        "board_mask": np.asarray(board_mask, dtype=bool) if board_mask is not None else None,
        "ambient_temp_c": float(ambient_temp_c),
        "solids": norm_solids,
        "snapshots": norm_snapshots,
    }
    entry["_bytes"] = _estimate_volume_bytes(entry)
    with _THERMAL_CACHE_LOCK:
        _THERMAL_SPATIAL_CACHE[key] = entry
        _THERMAL_SPATIAL_CACHE.move_to_end(key)
        if clean_geom:
            _THERMAL_SPATIAL_LATEST_BY_GEOM[clean_geom] = key
        total_bytes = sum(int(v.get("_bytes", 0)) for v in _THERMAL_SPATIAL_CACHE.values())
        while len(_THERMAL_SPATIAL_CACHE) > _MAX_TRIAL_CACHE or (
            total_bytes > _MAX_SPATIAL_CACHE_BYTES and len(_THERMAL_SPATIAL_CACHE) > 1
        ):
            evicted_key, evicted_val = _THERMAL_SPATIAL_CACHE.popitem(last=False)
            total_bytes -= int(evicted_val.get("_bytes", 0))
            ev_geom = evicted_val.get("geometry_hash")
            if ev_geom and _THERMAL_SPATIAL_LATEST_BY_GEOM.get(ev_geom) == evicted_key:
                # Re-point to the newest remaining entry for this geometry if any.
                replacement = None
                for rk in reversed(_THERMAL_SPATIAL_CACHE):
                    if _THERMAL_SPATIAL_CACHE[rk].get("geometry_hash") == ev_geom:
                        replacement = rk
                        break
                if replacement is not None:
                    _THERMAL_SPATIAL_LATEST_BY_GEOM[ev_geom] = replacement
                else:
                    _THERMAL_SPATIAL_LATEST_BY_GEOM.pop(ev_geom, None)


def _volume_from_trial_payload(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build a spatial volume dict from a serialized thermal trial payload (e.g. from _THERMAL_TRIAL_CACHE)."""
    fields = payload.get("fields")
    nx = int(payload.get("nx") or 0)
    ny = int(payload.get("ny") or 0)
    dx_mm = float(payload.get("dx_mm") or 0.0)
    origin = payload.get("origin_mm")
    if (
        not isinstance(fields, list)
        or not fields
        or nx <= 0
        or ny <= 0
        or dx_mm <= 0
        or not isinstance(origin, (list, tuple))
        or len(origin) < 2
    ):
        return None
    top_z = payload.get("layer_z_mm")
    top_names = payload.get("layer_names")
    name_to_z: dict[str, float] = {}
    if isinstance(top_names, (list, tuple)) and isinstance(top_z, (list, tuple)):
        for n, z in zip(top_names, top_z, strict=False):
            if z is not None and math.isfinite(float(z)):
                name_to_z[str(n)] = float(z)
    layer_names: list[str] = []
    layer_z: list[float] = []
    grids: list[np.ndarray] = []
    for idx, f in enumerate(fields):
        if not isinstance(f, Mapping):
            continue
        raw = f.get("temp_c")
        if not isinstance(raw, (list, tuple)) or len(raw) != nx * ny:
            continue
        lname = str(f.get("layer") or f"Layer{idx + 1}")
        layer_names.append(lname)
        if f.get("z_mm") is not None and math.isfinite(float(f["z_mm"])):
            layer_z.append(float(f["z_mm"]))
        elif lname in name_to_z:
            layer_z.append(name_to_z[lname])
        elif isinstance(top_z, (list, tuple)) and idx < len(top_z) and top_z[idx] is not None:
            layer_z.append(float(top_z[idx]))
        else:
            layer_z.append(float(idx))
        grids.append(np.asarray(raw, dtype=np.float32).reshape(ny, nx))
    if not grids:
        return None
    raw_mask = payload.get("board_mask")
    mask_arr: np.ndarray | None = None
    if isinstance(raw_mask, np.ndarray) and raw_mask.shape == (ny, nx):
        mask_arr = np.asarray(raw_mask, dtype=bool)
    elif isinstance(raw_mask, (list, tuple)):
        try:
            cand = np.asarray(raw_mask, dtype=bool).reshape(ny, nx)
            mask_arr = cand
        except ValueError:
            mask_arr = None
    snapshots: list[dict[str, Any]] = []
    tr_block = payload.get("transient")
    if isinstance(tr_block, Mapping) and isinstance(tr_block.get("snapshots"), list):
        for snap in tr_block["snapshots"]:
            if not isinstance(snap, Mapping):
                continue
            s_fields = snap.get("fields")
            if not isinstance(s_fields, list) or not s_fields:
                continue
            s_grids: list[np.ndarray] = []
            for sf in s_fields:
                if not isinstance(sf, Mapping):
                    continue
                sraw = sf.get("temp_c")
                if isinstance(sraw, (list, tuple)) and len(sraw) == nx * ny:
                    s_grids.append(np.asarray(sraw, dtype=np.float32).reshape(ny, nx))
            if len(s_grids) == len(grids):
                snapshots.append(
                    {
                        "time_s": float(snap.get("time_s", 0.0)),
                        "temperature_c": np.stack(s_grids, axis=0),
                        "solids": _deserialize_solid_voxels(snap.get("solid_voxels")),
                    }
                )
    scen_val = str(payload.get("scenario_key") or payload.get("volume_key") or "").strip()
    vol_val = str(payload.get("volume_key") or payload.get("scenario_key") or "").strip()
    return {
        "scenario_key": scen_val,
        "volume_key": vol_val,
        "geometry_hash": str(payload.get("geometry_hash") or "").strip(),
        "layer_names": tuple(layer_names),
        "layer_z_mm": tuple(layer_z),
        "origin_mm": (float(origin[0]), float(origin[1])),
        "dx_mm": dx_mm,
        "nx": nx,
        "ny": ny,
        "temperature_c": np.stack(grids, axis=0),
        "board_mask": mask_arr,
        "ambient_temp_c": float(payload.get("ambient_temp_c", 25.0)),
        "solids": _deserialize_solid_voxels(payload.get("solid_voxels")),
        "snapshots": snapshots,
    }


def resolve_cached_thermal_volume(
    geometry_hash: str | None = None,
    *,
    volume_key: str | None = None,
    scenario_key: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the cached multilayer/3D thermal volume by exact volume/scenario key or strict geometry hash."""
    geom = str(geometry_hash or "").strip()
    if volume_key is not None or scenario_key is not None:
        vk = str(volume_key or "").strip() if volume_key is not None else None
        sk = str(scenario_key or "").strip() if scenario_key is not None else None
        if vk is not None and sk is not None and vk != sk:
            return None
        scen = vk if vk is not None else (sk or "")
        if not scen:
            return None
        with _THERMAL_CACHE_LOCK:
            hit = _THERMAL_SPATIAL_CACHE.get(scen)
            if hit is not None and (not geom or hit.get("geometry_hash") == geom):
                _THERMAL_SPATIAL_CACHE.move_to_end(scen)
                return hit
            # Fallback: inspect _THERMAL_TRIAL_CACHE (most recent first) for exact scenario/volume match.
            for key in reversed(_THERMAL_TRIAL_CACHE):
                vol = _volume_from_trial_payload(_THERMAL_TRIAL_CACHE[key])
                if (
                    vol is not None
                    and (vol["scenario_key"] == scen or vol["volume_key"] == scen)
                    and bool(vol["geometry_hash"])
                    and (not geom or vol["geometry_hash"] == geom)
                ):
                    return vol
        return None

    if not geom:
        return None
    with _THERMAL_CACHE_LOCK:
        latest_key = _THERMAL_SPATIAL_LATEST_BY_GEOM.get(geom)
        if latest_key and latest_key in _THERMAL_SPATIAL_CACHE:
            _THERMAL_SPATIAL_CACHE.move_to_end(latest_key)
            return _THERMAL_SPATIAL_CACHE[latest_key]
        hit = _THERMAL_SPATIAL_CACHE.get(geom)
        if hit is not None:
            _THERMAL_SPATIAL_CACHE.move_to_end(geom)
            return hit
        for key in reversed(_THERMAL_SPATIAL_CACHE):
            entry = _THERMAL_SPATIAL_CACHE[key]
            if entry.get("geometry_hash") == geom:
                _THERMAL_SPATIAL_CACHE.move_to_end(key)
                return entry
        # Fallback: inspect _THERMAL_TRIAL_CACHE (most recent first) for strict non-empty match.
        for key in reversed(_THERMAL_TRIAL_CACHE):
            vol = _volume_from_trial_payload(_THERMAL_TRIAL_CACHE[key])
            if vol is None or not vol["geometry_hash"]:
                continue
            if (
                vol["geometry_hash"] == geom
                or (vol["scenario_key"] and vol["scenario_key"] == geom)
                or (vol["volume_key"] and vol["volume_key"] == geom)
            ):
                return vol
    return None


def _bilinear_sample_grid(
    grid: np.ndarray,
    nx: int,
    ny: int,
    ox: float,
    oy: float,
    dx: float,
    x_mm: float,
    y_mm: float,
    board_mask: np.ndarray | None = None,
) -> float | None:
    """Bilinear interpolation on cell-centered thermal grid; returns None outside the board."""
    if not (math.isfinite(x_mm) and math.isfinite(y_mm)):
        return None
    if x_mm < ox or x_mm > ox + nx * dx or y_mm < oy or y_mm > oy + ny * dx:
        return None
    if board_mask is not None:
        ix_cell = min(nx - 1, max(0, int(math.floor((x_mm - ox) / dx))))
        iy_cell = min(ny - 1, max(0, int(math.floor((y_mm - oy) / dx))))
        if not bool(board_mask[iy_cell, ix_cell]):
            return None
    gx = (x_mm - ox) / dx - 0.5
    gy = (y_mm - oy) / dx - 0.5
    gx = min(float(nx - 1), max(0.0, gx))
    gy = min(float(ny - 1), max(0.0, gy))
    x0 = int(math.floor(gx))
    y0 = int(math.floor(gy))
    x1 = min(nx - 1, x0 + 1)
    y1 = min(ny - 1, y0 + 1)
    tx = gx - x0
    ty = gy - y0
    corners = (
        (float(grid[y0, x0]), (1.0 - tx) * (1.0 - ty)),
        (float(grid[y0, x1]), tx * (1.0 - ty)),
        (float(grid[y1, x0]), (1.0 - tx) * ty),
        (float(grid[y1, x1]), tx * ty),
    )
    w_sum = 0.0
    v_sum = 0.0
    for val, w in corners:
        if w > 0.0 and math.isfinite(val):
            v_sum += val * w
            w_sum += w
    if w_sum <= 0.0:
        return None
    return v_sum / w_sum


def _coerce_volume(volume_or_trial: Mapping[str, Any]) -> dict[str, Any]:
    if "temperature_c" in volume_or_trial and isinstance(volume_or_trial["temperature_c"], np.ndarray):
        return dict(volume_or_trial)
    vol = _volume_from_trial_payload(volume_or_trial)
    if vol is None:
        raise ValueError("缓存中缺少可用的多层温度场数据，请先运行热分析求解。")
    return vol


def _validate_n_samples(n_samples: int) -> int:
    if isinstance(n_samples, bool) or not isinstance(n_samples, int):
        raise ValueError(f"n_samples 必须为整数 ({MIN_SPATIAL_SAMPLES}~{MAX_SPATIAL_SAMPLES})")
    if n_samples < MIN_SPATIAL_SAMPLES or n_samples > MAX_SPATIAL_SAMPLES:
        raise ValueError(f"n_samples 需在 {MIN_SPATIAL_SAMPLES} ~ {MAX_SPATIAL_SAMPLES} 之间")
    return n_samples


def _round_temp(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), 2)


def _select_volume_frame(
    vol: Mapping[str, Any],
    *,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> tuple[np.ndarray, list[dict[str, Any]], dict[str, Any] | None]:
    """Select base or transient snapshot frame (with linear time interpolation when between snapshots)."""
    if time_s is not None and snapshot_index is not None:
        raise ValueError("不能同时指定 time_s 和 snapshot_index")
    base_temps = vol["temperature_c"]
    base_solids = list(vol.get("solids") or ())
    if time_s is None and snapshot_index is None:
        return base_temps, base_solids, None

    snapshots = vol.get("snapshots") or ()
    if not snapshots:
        raise ValueError("当前热分析结果不包含瞬态快照数据")

    if snapshot_index is not None:
        if isinstance(snapshot_index, bool) or not isinstance(snapshot_index, int):
            raise ValueError("snapshot_index 必须为整数")
        if snapshot_index < 0 or snapshot_index >= len(snapshots):
            raise ValueError(
                f"snapshot_index 超出范围: {snapshot_index} (有效范围 0~{len(snapshots) - 1})"
            )
        snap = snapshots[snapshot_index]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "time_s": round(float(snap["time_s"]), 6),
                "snapshot_index": snapshot_index,
                "time_interpolation": "exact",
            },
        )

    assert time_s is not None
    if isinstance(time_s, bool) or not math.isfinite(float(time_s)):
        raise ValueError("time_s 必须为有限数值")
    t_req = float(time_s)
    times = [float(s["time_s"]) for s in snapshots]
    if len(snapshots) == 1 or t_req <= times[0]:
        snap = snapshots[0]
        mode = "exact" if abs(t_req - times[0]) <= 1e-9 else "clamped"
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(times[0], 6),
                "snapshot_index": 0,
                "time_interpolation": mode,
            },
        )
    if t_req >= times[-1]:
        idx = len(snapshots) - 1
        snap = snapshots[idx]
        mode = "exact" if abs(t_req - times[-1]) <= 1e-9 else "clamped"
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(times[-1], 6),
                "snapshot_index": idx,
                "time_interpolation": mode,
            },
        )
    lo = 0
    for i in range(len(times) - 1):
        if times[i] <= t_req <= times[i + 1]:
            lo = i
            break
    hi = lo + 1
    t0, t1 = times[lo], times[hi]
    if abs(t_req - t0) <= 1e-9:
        snap = snapshots[lo]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(t0, 6),
                "snapshot_index": lo,
                "time_interpolation": "exact",
            },
        )
    if abs(t_req - t1) <= 1e-9:
        snap = snapshots[hi]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(t1, 6),
                "snapshot_index": hi,
                "time_interpolation": "exact",
            },
        )
    alpha = (t_req - t0) / max(1e-12, t1 - t0)
    s0, s1 = snapshots[lo], snapshots[hi]
    interp_temps = (
        (1.0 - alpha) * np.asarray(s0["temperature_c"], dtype=np.float64)
        + alpha * np.asarray(s1["temperature_c"], dtype=np.float64)
    ).astype(np.float32)
    solids0 = {s["solid_id"]: s for s in (s0.get("solids") or ())}
    solids1 = {s["solid_id"]: s for s in (s1.get("solids") or ())}
    interp_solids: list[dict[str, Any]] = []
    for sid, sd0 in solids0.items():
        sd1 = solids1.get(sid)
        if sd1 is not None and sd0["temperatures_c"].shape == sd1["temperatures_c"].shape:
            t_interp = (
                (1.0 - alpha) * sd0["temperatures_c"].astype(np.float64)
                + alpha * sd1["temperatures_c"].astype(np.float64)
            ).astype(np.float32)
            interp_solids.append(
                {
                    **sd0,
                    "temperatures_c": t_interp,
                    "peak_temp_c": float(np.max(t_interp)),
                    "mean_temp_c": float(np.mean(t_interp)),
                    "min_temp_c": float(np.min(t_interp)),
                }
            )
        else:
            interp_solids.append(sd0)
    return (
        interp_temps,
        interp_solids,
        {
            "requested_time_s": round(t_req, 6),
            "time_s": round(t_req, 6),
            "snapshot_indices": [lo, hi],
            "snapshot_times_s": [round(t0, 6), round(t1, 6)],
            "interpolation_weight": round(float(alpha), 4),
            "time_interpolation": "linear",
        },
    )


def _sample_solid_voxel(
    solids: list[dict[str, Any]],
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> dict[str, Any] | None:
    """Return voxel temperature and solid metadata if (x, y, z) falls inside a 3D solid voxel."""
    if not solids:
        return None
    tol = 1.0e-5
    best: tuple[float, dict[str, Any]] | None = None
    for s in solids:
        bmin = s["aabb_min_mm"]
        bmax = s["aabb_max_mm"]
        if (
            x_mm < bmin[0] - tol
            or x_mm > bmax[0] + tol
            or y_mm < bmin[1] - tol
            or y_mm > bmax[1] + tol
            or z_mm < bmin[2] - tol
            or z_mm > bmax[2] + tol
        ):
            continue
        centers = s["centers_mm"]
        half = 0.5 * s["cell_sizes_mm"] + tol
        dx = np.abs(centers[:, 0] - x_mm)
        dy = np.abs(centers[:, 1] - y_mm)
        dz = np.abs(centers[:, 2] - z_mm)
        hits = np.flatnonzero((dx <= half[:, 0]) & (dy <= half[:, 1]) & (dz <= half[:, 2]))
        if hits.size == 0:
            continue
        dist2 = dx[hits] ** 2 + dy[hits] ** 2 + dz[hits] ** 2
        local_idx = int(hits[int(np.argmin(dist2))])
        d2 = float(np.min(dist2))
        if best is None or d2 < best[0]:
            c = centers[local_idx]
            sz = s["cell_sizes_mm"][local_idx]
            best = (
                d2,
                {
                    "temp_c": float(s["temperatures_c"][local_idx]),
                    "solid_id": s["solid_id"],
                    "solid_name": s["name"],
                    "refdes": s.get("refdes"),
                    "voxel_index": local_idx,
                    "voxel_center_mm": [round(float(c[0]), 4), round(float(c[1]), 4), round(float(c[2]), 4)],
                    "voxel_size_mm": [round(float(sz[0]), 4), round(float(sz[1]), 4), round(float(sz[2]), 4)],
                },
            )
    return best[1] if best is not None else None


def _sample_board_at_z(
    vol: Mapping[str, Any],
    temps: np.ndarray,
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> tuple[float | None, dict[str, Any] | None]:
    """Sample PCB copper layers at arbitrary z_mm via exact layer hit or linear Z interpolation."""
    layer_z = [float(z) for z in vol["layer_z_mm"]]
    layer_names = vol["layer_names"]
    if not layer_z:
        return None, None
    order = sorted(range(len(layer_z)), key=lambda i: layer_z[i])
    z_lo_all = layer_z[order[0]]
    z_hi_all = layer_z[order[-1]]
    tol = 1.0e-4
    if z_mm < z_lo_all - tol or z_mm > z_hi_all + tol:
        return None, None
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    for idx in order:
        if abs(z_mm - layer_z[idx]) <= tol:
            val = _bilinear_sample_grid(temps[idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
            if val is None:
                return None, None
            return val, {
                "source": "pcb_layer",
                "interpolation": "exact",
                "layer": layer_names[idx],
                "z_mm": round(layer_z[idx], 4),
            }
    lo_idx = order[0]
    hi_idx = order[-1]
    for a, b in zip(order, order[1:], strict=False):
        if layer_z[a] <= z_mm <= layer_z[b]:
            lo_idx, hi_idx = a, b
            break
    t_lo = _bilinear_sample_grid(temps[lo_idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
    t_hi = _bilinear_sample_grid(temps[hi_idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
    if t_lo is None or t_hi is None:
        return None, None
    dz = max(1.0e-9, layer_z[hi_idx] - layer_z[lo_idx])
    alpha = (z_mm - layer_z[lo_idx]) / dz
    val = (1.0 - alpha) * t_lo + alpha * t_hi
    return val, {
        "source": "pcb_interlayer",
        "interpolation": "linear_z",
        "lower_layer": layer_names[lo_idx],
        "upper_layer": layer_names[hi_idx],
        "lower_z_mm": round(layer_z[lo_idx], 4),
        "upper_z_mm": round(layer_z[hi_idx], 4),
        "weight": round(float(alpha), 4),
    }


def _sample_point_3d(
    vol: Mapping[str, Any],
    temps: np.ndarray,
    solids: list[dict[str, Any]],
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> tuple[float | None, str, dict[str, Any] | None]:
    """Sample a 3D point checking coupled 3D solid voxels first, then PCB layers/interlayer Z."""
    solid_hit = _sample_solid_voxel(solids, x_mm, y_mm, z_mm)
    if solid_hit is not None:
        return float(solid_hit["temp_c"]), "solid_3d", solid_hit
    board_val, board_meta = _sample_board_at_z(vol, temps, x_mm, y_mm, z_mm)
    if board_val is not None and board_meta is not None:
        return float(board_val), str(board_meta["source"]), board_meta
    return None, "out_of_bounds", None


def _sample_solids_cross_section(
    solids: list[dict[str, Any]],
    xs: list[float],
    ys: list[float],
) -> list[dict[str, Any]]:
    """Sample 3D solid voxel slices along the vertical plane defined by (xs, ys)."""
    if not solids or not xs:
        return []
    x_min_seg, x_max_seg = min(xs), max(xs)
    y_min_seg, y_max_seg = min(ys), max(ys)
    out: list[dict[str, Any]] = []
    for s in solids:
        bmin = s["aabb_min_mm"]
        bmax = s["aabb_max_mm"]
        if (
            x_max_seg < bmin[0] - 1e-5
            or x_min_seg > bmax[0] + 1e-5
            or y_max_seg < bmin[1] - 1e-5
            or y_min_seg > bmax[1] + 1e-5
        ):
            continue
        z_levels = np.unique(np.round(s["centers_mm"][:, 2].astype(np.float64), 4))
        rows: list[dict[str, Any]] = []
        any_hit = False
        for zv in z_levels:
            z_f = float(zv)
            row_temps: list[float | None] = []
            row_hit = False
            for xk, yk in zip(xs, ys, strict=True):
                hit = _sample_solid_voxel([s], xk, yk, z_f)
                if hit is not None:
                    row_temps.append(_round_temp(hit["temp_c"]))
                    row_hit = True
                    any_hit = True
                else:
                    row_temps.append(None)
            if row_hit:
                rows.append({"z_mm": round(z_f, 4), "temp_c": row_temps})
        if any_hit:
            out.append(
                {
                    "solid_id": s["solid_id"],
                    "solid_name": s["name"],
                    "refdes": s.get("refdes"),
                    "z_min_mm": round(float(bmin[2]), 4),
                    "z_max_mm": round(float(bmax[2]), 4),
                    "rows": rows,
                }
            )
    return out


def thermal_probe_point(
    volume_or_trial: Mapping[str, Any],
    x_mm: float,
    y_mm: float,
    *,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample all solved copper layers (and optional 3D solid / arbitrary Z / transient frame) at (x, y)."""
    vol = _coerce_volume(volume_or_trial)
    x = float(x_mm)
    y = float(y_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    layers_out: list[dict[str, Any]] = []
    valid_temps: list[tuple[float, float]] = []
    for idx, lname in enumerate(vol["layer_names"]):
        lz_mm = float(vol["layer_z_mm"][idx])
        val = _bilinear_sample_grid(temps[idx], nx, ny, ox, oy, dx, x, y, mask)
        t_rounded = _round_temp(val)
        layers_out.append({"layer": lname, "z_mm": round(lz_mm, 4), "temp_c": t_rounded})
        if val is not None:
            valid_temps.append((lz_mm, val))
    in_bounds = len(valid_temps) > 0
    top_temp = _round_temp(valid_temps[0][1]) if in_bounds else None
    bottom_temp = _round_temp(valid_temps[-1][1]) if in_bounds else None
    delta_z: float | None = None
    grad_z: float | None = None
    if len(valid_temps) >= 2:
        dt = valid_temps[0][1] - valid_temps[-1][1]
        dz = abs(valid_temps[-1][0] - valid_temps[0][0])
        delta_z = round(dt, 2)
        if dz > 1e-6:
            grad_z = round(dt / dz, 2)
    out: dict[str, Any] = {
        "x_mm": round(x, 4),
        "y_mm": round(y, 4),
        "in_bounds": in_bounds,
        "layers": layers_out,
        "top_temp_c": top_temp,
        "bottom_temp_c": bottom_temp,
        "delta_z_c": delta_z,
        "grad_z_c_per_mm": grad_z,
    }
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        val_3d, source, meta = _sample_point_3d(vol, temps, solids, x, y, zf)
        out["z_mm"] = round(zf, 4)
        out["temp_c"] = _round_temp(val_3d)
        out["sample_source"] = source
        if val_3d is not None:
            out["in_bounds"] = True
        if source == "solid_3d" and meta is not None:
            out["solid"] = {k: v for k, v in meta.items() if k != "temp_c"}
        elif meta is not None:
            out["z_interpolation"] = meta
    return out


def _resolve_layer_index(layer_names: tuple[str, ...], layer: str | int | None) -> int:
    if layer is None or layer == "":
        return 0
    if isinstance(layer, int) and not isinstance(layer, bool):
        if 0 <= layer < len(layer_names):
            return layer
        raise ValueError(f"无效的铜层索引: {layer}")
    target = str(layer).strip()
    for idx, name in enumerate(layer_names):
        if name == target or name.lower() == target.lower():
            return idx
    raise ValueError(f"未找到铜层: {target}")


def thermal_line_profile(
    volume_or_trial: Mapping[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    layer: str | int | None = None,
    n_samples: int = 64,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample a 1D temperature profile along segment (x0, y0) -> (x1, y1) on one copper layer or at z_mm."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    length_mm = math.hypot(x1 - x0, y1 - y0)
    s_mm: list[float] = []
    temp_c: list[float | None] = []
    finite_vals: list[float] = []
    solid_ids_seen: set[str] = set()
    sources_list: list[str] = []
    z_interp_meta: dict[str, Any] | None = None

    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        for k in range(n):
            u = k / (n - 1)
            xk = x0 + (x1 - x0) * u
            yk = y0 + (y1 - y0) * u
            s_mm.append(round(length_mm * u, 3))
            val, src, meta = _sample_point_3d(vol, temps, solids, xk, yk, zf)
            temp_c.append(_round_temp(val))
            sources_list.append(src)
            if val is not None:
                finite_vals.append(val)
            if src == "solid_3d" and meta is not None:
                solid_ids_seen.add(str(meta["solid_id"]))
            elif z_interp_meta is None and meta is not None and src in ("pcb_layer", "pcb_interlayer"):
                z_interp_meta = meta
        layer_label = (
            str(z_interp_meta["layer"])
            if z_interp_meta is not None and z_interp_meta.get("layer")
            else f"z={round(zf, 4)}mm"
        )
        out: dict[str, Any] = {
            "x0_mm": round(x0, 4),
            "y0_mm": round(y0, 4),
            "x1_mm": round(x1, 4),
            "y1_mm": round(y1, 4),
            "length_mm": round(length_mm, 3),
            "n_samples": n,
            "layer": layer_label,
            "z_mm": round(zf, 4),
            "s_mm": s_mm,
            "temp_c": temp_c,
            "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
            "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
            "sample_sources": sources_list,
        }
        if solid_ids_seen:
            out["solid_ids"] = sorted(solid_ids_seen)
        if z_interp_meta is not None:
            out["z_interpolation"] = z_interp_meta
    else:
        layer_idx = _resolve_layer_index(vol["layer_names"], layer)
        grid = temps[layer_idx]
        for k in range(n):
            u = k / (n - 1)
            xk = x0 + (x1 - x0) * u
            yk = y0 + (y1 - y0) * u
            s_mm.append(round(length_mm * u, 3))
            val = _bilinear_sample_grid(grid, nx, ny, ox, oy, dx, xk, yk, mask)
            temp_c.append(_round_temp(val))
            if val is not None:
                finite_vals.append(val)
        out = {
            "x0_mm": round(x0, 4),
            "y0_mm": round(y0, 4),
            "x1_mm": round(x1, 4),
            "y1_mm": round(y1, 4),
            "length_mm": round(length_mm, 3),
            "n_samples": n,
            "layer": vol["layer_names"][layer_idx],
            "z_mm": round(float(vol["layer_z_mm"][layer_idx]), 4),
            "s_mm": s_mm,
            "temp_c": temp_c,
            "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
            "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
        }
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    return out


def thermal_cross_section(
    volume_or_trial: Mapping[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    n_samples: int = 32,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample a 2D T(s, z) cross-section slice along (x0, y0) -> (x1, y1) across all copper layers & 3D solids."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    length_mm = math.hypot(x1 - x0, y1 - y0)
    us = [k / (n - 1) for k in range(n)]
    xs = [x0 + (x1 - x0) * u for u in us]
    ys = [y0 + (y1 - y0) * u for u in us]
    s_mm = [round(length_mm * u, 3) for u in us]
    layers_out: list[dict[str, Any]] = []
    finite_vals: list[float] = []
    for idx, lname in enumerate(vol["layer_names"]):
        grid = temps[idx]
        row: list[float | None] = []
        for xk, yk in zip(xs, ys, strict=True):
            val = _bilinear_sample_grid(grid, nx, ny, ox, oy, dx, xk, yk, mask)
            row.append(_round_temp(val))
            if val is not None:
                finite_vals.append(val)
        layers_out.append(
            {
                "layer": lname,
                "z_mm": round(float(vol["layer_z_mm"][idx]), 4),
                "temp_c": row,
            }
        )
    solids_out = _sample_solids_cross_section(solids, xs, ys)
    for sd in solids_out:
        for srow in sd["rows"]:
            for tv in srow["temp_c"]:
                if tv is not None:
                    finite_vals.append(float(tv))
    out: dict[str, Any] = {
        "x0_mm": round(x0, 4),
        "y0_mm": round(y0, 4),
        "x1_mm": round(x1, 4),
        "y1_mm": round(y1, 4),
        "length_mm": round(length_mm, 3),
        "n_samples": n,
        "s_mm": s_mm,
        "layers": layers_out,
        "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
        "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
    }
    if solids_out:
        out["solids"] = solids_out
    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        z_temps: list[float | None] = []
        z_sources: list[str] = []
        z_solid_ids: set[str] = set()
        for xk, yk in zip(xs, ys, strict=True):
            val, src, meta = _sample_point_3d(vol, temps, solids, xk, yk, zf)
            z_temps.append(_round_temp(val))
            z_sources.append(src)
            if val is not None:
                finite_vals.append(val)
            if src == "solid_3d" and meta is not None:
                z_solid_ids.add(str(meta["solid_id"]))
        out["z_mm"] = round(zf, 4)
        out["z_slice"] = {
            "z_mm": round(zf, 4),
            "temp_c": z_temps,
            "sample_sources": z_sources,
            **({"solid_ids": sorted(z_solid_ids)} if z_solid_ids else {}),
        }
        out["min_temp_c"] = _round_temp(min(finite_vals)) if finite_vals else None
        out["max_temp_c"] = _round_temp(max(finite_vals)) if finite_vals else None
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    return out


def _clone_solid_voxels(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [
        {
            **{k: v for k, v in s.items() if k not in ("centers_mm", "cell_sizes_mm", "temperatures_c")},
            "centers_mm": list(s.get("centers_mm") or ()),
            "cell_sizes_mm": list(s.get("cell_sizes_mm") or ()),
            "temperatures_c": list(s.get("temperatures_c") or ()),
        }
        for s in raw
        if isinstance(s, Mapping)
    ]


def _clone_trial_response(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Clone a cached thermal trial dict without recursive deepcopy overhead on large 2D float lists."""
    out = {
        k: (v if k in ("fields", "transient", "solid_voxels") else copy.deepcopy(v))
        for k, v in payload.items()
    }
    if isinstance(payload.get("fields"), list):
        out["fields"] = [
            {
                "layer": f["layer"],
                **({"z_mm": float(f["z_mm"])} if "z_mm" in f and f["z_mm"] is not None else {}),
                "temp_c": list(f["temp_c"]),
            }
            for f in payload["fields"]
        ]
    if isinstance(payload.get("solid_voxels"), list):
        out["solid_voxels"] = _clone_solid_voxels(payload["solid_voxels"])
    if isinstance(payload.get("transient"), Mapping):
        tr_src = payload["transient"]
        tr_copy = {
            k: (v if k == "snapshots" else copy.deepcopy(v))
            for k, v in tr_src.items()
        }
        if isinstance(tr_src.get("snapshots"), list):
            tr_copy["snapshots"] = [
                {
                    **{sk: sv for sk, sv in snap.items() if sk not in ("fields", "solid_voxels")},
                    "fields": [
                        {
                            "layer": sf["layer"],
                            **({"z_mm": float(sf["z_mm"])} if "z_mm" in sf and sf["z_mm"] is not None else {}),
                            "temp_c": list(sf["temp_c"]),
                        }
                        for sf in (snap.get("fields") or ())
                    ],
                    **(
                        {"solid_voxels": _clone_solid_voxels(snap["solid_voxels"])}
                        if isinstance(snap.get("solid_voxels"), list)
                        else {}
                    ),
                }
                for snap in tr_src["snapshots"]
            ]
        out["transient"] = tr_copy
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
        _THERMAL_SPATIAL_CACHE.clear()
        _THERMAL_SPATIAL_LATEST_BY_GEOM.clear()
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


def _canonical_dc_key(dc: Any) -> Any:
    """Return an order-independent canonical representation of single- or multi-rail DC inputs."""
    if dc is None:
        return None
    if isinstance(dc, Mapping):
        return [dict(dc)]
    if isinstance(dc, (list, tuple)):
        return sorted(
            (dict(r) if isinstance(r, Mapping) else r for r in dc),
            key=lambda r: str(r.get("net") or "") if isinstance(r, Mapping) else str(r),
        )
    return dc


def compute_thermal_scenario_key(
    board,
    data: Mapping[str, Any] | None = None,
    dc=None,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
) -> str:
    """Compute one shared composite scenario digest for thermal trial and spatial caches."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    raw_data = data if data is not None else {}
    trial_params = {
        k: v
        for k, v in raw_data.items()
        if k not in {
            "stage", "include_thermal_resistance", "priority", "supersede_key",
            "board_token", "force_refresh", "target_client_id", "target_document_uuid",
            "response_detail",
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
    if isinstance(trial_params.get("joule_rails"), list) and all(
        isinstance(r, Mapping) for r in trial_params["joule_rails"]
    ):
        trial_params["joule_rails"] = sorted(
            trial_params["joule_rails"], key=lambda r: str(r.get("net") or "")
        )
    return _json_digest(
        {
            "v": vault_key_fingerprint(),
            "g": geometry_hash,
            "c": _components_digest(board),
            "p": _pinout_digest(pinout),
            "i": _intent_digest(intent),
            "b": _active_grid_budget(),
            "t": trial_params,
            "s3d": _solid_3d_cache_fingerprint(board, data),
            "dc": _canonical_dc_key(dc),
        }
    )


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
    stage = _stage(data, stage, include_thermal_resistance)
    scenario_key = compute_thermal_scenario_key(
        board,
        data,
        dc,
        geometry_hash=geometry_hash,
        pinout=pinout,
        intent=intent,
    )
    full_key = scenario_key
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
    computed = thermal_trial(
        board,
        dict(data),
        get_grid,
        dc,
        pinout=pinout,
        stage=stage,
        geometry_hash=geometry_hash,
        force_refresh=force_refresh,
        intent=intent,
        scenario_key=scenario_key,
    )
    field_samples = sum(len(f.get("temp_c") or ()) for f in computed.get("fields") or ())
    if isinstance(computed.get("transient"), Mapping):
        field_samples += sum(
            len(sf.get("temp_c") or ())
            for snap in (computed["transient"].get("snapshots") or ())
            for sf in (snap.get("fields") or ())
        )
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


resolve_pinout_for_board = _resolve_pinout_for_board

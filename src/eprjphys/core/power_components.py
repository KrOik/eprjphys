"""Power-stage recognition. Symbol functions describe pins; the PCB determines their nets."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any

from .component_catalog import (
    ComponentSpecMatch,
    make_provenance,
    match_component_spec,
)
from .ir import Component
from .net_classification import (
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
    supply_voltage_prior,
)
from .ota_registry import get_ota_compiled, get_ota_domain
from .passive_fields import ferrite_bead_fields, inductor_fields, quantity, resistance
from .topology_parts import inductor_terminals, ordered

# (typical VFB, nominal Hz or None for variable operation, topology).
# These are initializers, not recommended operating points or efficiency guarantees.
_CHIPS = {
    "MP1584": (0.8, None, "buck"),
    "MP2307": (0.925, 340e3, "buck"),
    "SY8113B": (0.6, 500e3, "buck"),
    "MT3608": (0.6, 1.2e6, "boost"),
    "TPS54331": (0.8, 570e3, "buck"),
    "TPS5430": (1.221, 500e3, "buck"),
    "TPS62160": (0.8, 2.25e6, "buck"),
    "LM2596": (1.23, 150e3, "buck"),
    "TPS61040": (1.233, None, "boost"),
    "TPS61023": (0.595, 1e6, "boost"),
    # Verified datasheet additions for high-frequency open-source / eval-board converters:
    "TPS82130": (0.8, 2.0e6, "buck"),  # TI SLVSBH9: 3A MicroSiP buck module, VFB=0.8V, 2MHz
    "MP8759": (0.6, 700e3, "buck"),  # MPS MP8759: 26V 8A sync buck, VREF=0.6V, 700kHz
    "SC8701": (1.22, None, "buck_boost"),  # Southchip SC8701: 4-sw buck-boost, VFB=1.22V
    "RY8310": (0.8, 1.4e6, "buck"),  # RYCHIP RY8310: sync buck, VFB=0.8V, 1.4MHz
    "SY8088": (0.6, 1.5e6, "buck"),  # Silergy SY8088: 1A sync buck, VREF=0.6V, 1.5MHz
    "SY8089": (0.6, 1.0e6, "buck"),  # Silergy SY8089/A: 2A sync buck, VREF=0.6V, 1.0MHz
    "TPS54302": (0.596, 400e3, "buck"),  # TI SLVSCD3: 28V 3A sync buck, VREF=0.596V, 400kHz
    "TPS563201": (0.768, 580e3, "buck"),  # TI SLVSD93: 17V 3A sync buck, VFB=0.768V, 580kHz
    "XL4015": (1.25, 180e3, "buck"),  # XLSEMI XL4015: 36V 5A async buck, VFB=1.25V, 180kHz
    "ETA3410": (0.6, 3.0e6, "buck"),  # ETA Solutions ETA3410: 2A sync buck, VFB=0.6V, 3MHz
    "JW5068": (0.6, 500e3, "buck"),  # JoulWatt JW5068A/C: sync buck, VFB=0.6V, 500kHz nominal
    "SGM61230": (0.603, 410e3, "buck"),  # SG Micro SGM61230: 28V 3A sync buck, VFB=0.603V, 410kHz
    "ME3116": (0.8, 550e3, "buck"),  # Microne ME3116: 40V 1A async buck, VFB=0.8V, 550kHz
    "SY8502": (1.2, None, "buck"),  # Silergy SY8502: 85V sync buck, VFB=1.2V, 200-500kHz prog
    "SM8103": (0.6, 500e3, "buck"),  # Silergy SM8103: 18V 3A sync buck, VFB=0.6V, 500kHz
    "TMI3112H": (0.6, 2.3e6, "buck"),  # TOLL TMI3112H: 2A sync buck, VFB=0.6V, 2.3MHz
    "TMI3112": (0.6, 1.0e6, "buck"),  # TOLL TMI3112: 2A sync buck, VFB=0.6V, 1.0MHz
    "TLV62569": (0.6, 1.5e6, "buck"),  # TI SLVSDF7: 5.5V 2A sync buck, VFB=0.6V, 1.5MHz
    "LM5164": (1.2, None, "buck"),  # TI SNVSBA1: 100V 1A sync buck, VFB=1.2V, prog up to 1MHz
    "SY7201": (0.2, 1.0e6, "boost"),  # Silergy SY7201: 30V 2A boost LED driver, VFB=0.2V, 1MHz
    # Datasheet-verified additions from 40-board calibration catalog:
    "TPS54360": (0.8, None, "buck"),  # TI SLVSBB4: 60V 3.5A async buck, VFB=0.8V, prog 100k-2.5MHz
    "LMR16006": (0.765, 700e3, "buck"),  # TI SNVSA24: 60V 0.6A async buck, VFB=0.765V, 700kHz (X)
    "SY8301": (0.6, 500e3, "buck"),  # Silergy SY8301: 40V 1A sync buck, VFB=0.6V, 500kHz
    "JW5026": (0.8, 500e3, "buck"),  # JoulWatt JW5026: 40V 1A sync buck, VFB=0.8V, 500kHz
    "JW5060": (0.6, 600e3, "buck"),  # JoulWatt JW5060T: 24V 6A sync buck, VFB=0.6V, 600kHz
    "MP4583": (0.8, 300e3, "buck"),  # MPS MP4583: 100V 0.8A sync buck, VFB=0.8V, 300kHz
    "ETA2807": (0.6, 1.4e6, "buck"),  # ETA Solutions ETA2807: 18V 2A sync buck, VFB=0.6V, 1.4MHz
    "MPM3632": (0.8, 2.2e6, "buck"),  # MPS MPM3632S: 18V 3A integrated-inductor buck module, 2.2MHz
    "SX1308": (0.6, 1.2e6, "boost"),  # Suosemi SX1308: 2A boost, VFB=0.6V, 1.2MHz
    "XL6019": (1.25, 180e3, "boost"),  # XLSEMI XL6019: 5A boost/buck-boost, VFB=1.25V, 180kHz
    "XL1509": (1.23, 150e3, "buck"),  # XLSEMI XL1509: 40V 2A async buck, VFB=1.23V, 150kHz
    "EA3036": (0.6, 1.5e6, "buck"),  # Everanalog EA3036C: 3-ch 2A sync buck PMIC, VFB=0.6V, 1.5MHz
    "AP7165": (0.8, 1.5e6, "buck"),  # Diodes AP7165: 1.2A sync buck, VFB=0.8V, 1.5MHz
    "MT3520": (0.6, 1.5e6, "buck"),  # Aerosemi MT3520B: 2A sync buck, VFB=0.6V, 1.5MHz
    "MP2236": (0.8, 600e3, "buck"),  # MPS MP2236: 18V 6A sync buck, VFB=0.8V, 600kHz
    "TPS5450": (1.221, 500e3, "buck"),  # TI TPS5450: 36V 5A async buck, VFB=1.221V, 500kHz
    "TPS55340": (1.229, 600e3, "boost"),  # TI TPS55340: 5A boost/SEPIC, VFB=1.229V, 600kHz
    "XPM5015": (0.8, 350e3, "buck"),  # XPM5015: sync buck, VFB=0.8V, 350kHz
    "LM61460": (1.0, 400e3, "buck"),  # TI LM61460: 36V 6A sync buck, VFB=1.0V, 400kHz
    "TPS61089": (1.212, 500e3, "boost"),  # TI TPS61089: 7A sync boost, VFB=1.212V, 500kHz
    "PW22ASAB": (0.8, 500e3, "buck"),  # Packaged DC/DC step-down module
    "TPS7A80": (0.8, None, "ldo"),  # TI TPS7A8001: 1A low-noise LDO, VFB=0.8V
    "LM27762": (1.2, 2.0e6, "ldo"),  # TI LM27762: dual +/- low-noise CP+LDO, VFB+=1.2V, VFB-=-1.22V
}
# Packaged power modules with integrated inductor (expose VIN/VOUT/FB/GND, no external SW pin).
_INTEGRATED_INDUCTOR_MODULES = {"TPS82130", "MPM3632", "PW22ASAB", "K7803", "K7805", "K7812"}
# Asynchronous bucks requiring an external catch diode (not internal synchronous low-side FET).
_ASYNC_BUCK_CHIPS = {
    "TPS54331",
    "TPS5430",
    "TPS5450",
    "TPS54360",
    "LMR16006",
    "MP1584",
    "LM2596",
    "XL4015",
    "XL1509",
    "ME3116",
}
_INPUT = re.compile(r"\+?(?:P?VIN|IN|VI|VLDOIN|VCCIN|V?INPUT|DCIN|VDC|VPORT)\d*[+-]?$")
_OUTPUT = re.compile(r"[+-]?(?:V?OUT|V?OUTPUT|VO|VISO|LDOOUT)\d*(?:TAB)?[+-]?$")
_SWITCH = re.compile(r"(?:SW|VSW|LX[A-D]?|PHASE|PH|SWITCH)\d*$")
_BUCK_INPUT = re.compile(r"(?:P?VCC|VDD)\d+$")
_BUCK_SENSE = re.compile(r"V(?:OUT|O)\d*(?:SNS|SENSE)\d*[+-]?$")
_FB = re.compile(r"(?:FB|VFB|FDBK|FEEDBACK|VSENSE|ADJ|ADJUST|VADJ|SENSEFB)\d*[+-]?$")
_GND = re.compile(
    r"(?:[APSDIO]?GND(?:IN|OUT|ISO|I|O)?\d*|VSS[AQS]?\d*|ADJGND|COM|RTN|"
    r"-(?:VIN|VOUT|VI|VO)|(?:VIN|VOUT|VI|VO)-)$"
)
_LOAD = re.compile(
    r"(?:(?:P\d+|USB|ADC|IO|SYS|CORE|PLL|ANA|DIG)?(?:[ADPS]|IO)?(?:VDD|VCC)|"
    r"VCORE|VBAT|VIN|AVIN|VIO|VREF|VSUPPLY|VDDIO|VUSB|VEE|AVEE|"
    r"3V3|5V0?|1V[01258]|2V5|V5|V3|[+-]?VS[+-]?|V[+-])"
    r"[A-Z0-9]*$"
)
_ISOLATED = re.compile(r"ISOLAT(?:ED|ION)|ISO(?:LATED)?DC|[BF]\d{4}S|MIE1W\d{4}|隔离电源|隔离型")
_LDO = re.compile(
    r"LDO|1117|(?:LM|L|CJ|UA|MC)?78(?:M|L)?\d\d|(?:LM|L|CJ|UA|MC)?79(?:M|L)?\d\d|"
    r"LM317|LM337|TPS7A\d\d|TPS763\d\d|MP2005[16]|MG6145|ME621[127]|ME620[369]|ME623\d|"
    r"XC6206|XC6210|HX6206|662K|HT78\d\d|LD3985|AP2210|AP2112|TP5108|TPRT9013|RT9013|RT9193|"
    r"SSP9193|MD7218|LP5907|LP2985|SGM2019|SGM2036|HE9073|BL9198|TLV757|TLV7\d\d|MIC52\d\d|K78\d\d|"
    r"线性稳压|低压差"
)
_POWER_SWITCH = re.compile(
    r"MT9700|SY628[08]|LPW5209|TPS255\d|TPS206\d|TPS211\d|TPS259\d+|"
    r"SGM255\d|SGM259\d|LM66100|MX16171|"
    r"CH21[37]K|AP2151|LM74[78]00|DS9801|"
    r"LOAD[-_ ]?SWITCH|CURRENT[-_ ]?LIMIT(?:ED)?[-_ ]?(?:POWER[-_ ]?)?SWITCH|"
    r"POWER[-_ ]?DISTRIBUTION[-_ ]?SWITCH|POWER[-_ ]?MUX|OR-?ING|IDEAL[-_ ]?DIODE|"
    r"限流开关|负载开关|配电开关|理想二极管"
)
_NON_CONVERTER_CATEGORIES: frozenset[str] = frozenset(
    {
        "passive_inductor",
        "passive_ferrite",
        "passive_mlcc",
        "motor_gate_driver",
        "mcu_soc",
        "fpga",
        "memory",
        "eth_phy",
        "rf_wireless",
        "usb_bridge",
        "transceiver",
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "clock_osc",
        "esd_tvs",
        "diode_mosfet",
    }
)
_EXCLUDE = re.compile(r"TVS|ESD|ZENER|稳压二极管|静电|瞬态抑制")
_OUT_RAIL_NAME_RE = re.compile(
    r"(?:^|[_/-])(?:V?OUT|LOAD|TARG\w*)(?:[_/+-]|$|\d)",
    re.I,
)
_PCB_ONLY_LDO_FP_RE = re.compile(
    r"SOT[-_]?89|SOT[-_]?223|TO[-_]?252|TO[-_]?263|TO[-_]?220|D2?PAK",
    re.I,
)
_PCB_ONLY_SW_FP_RE = re.compile(
    r"SOT[-_]?23[-_]?[56]|TSOT[-_]?23[-_]?[56]|(?:DFN|SON)[-_]?6\b",
    re.I,
)
_VOLTAGE_RANGE = re.compile(r"[~～]|\bto\b|(?:\d\s*(?:m?V|VDC)?\s*[-–—]\s*\d)", re.I)
_ISOLATED_CODE_RE = re.compile(r"(?<![A-Z0-9])[BF](\d{2})(\d{2})S(?:[-_ ]|$|[^A-Z0-9])")
_ISOLATED_VOLTAGE_CODES = {
    "03": 3.3,
    "05": 5.0,
    "09": 9.0,
    "12": 12.0,
    "15": 15.0,
    "24": 24.0,
    "48": 48.0,
}


def _effective_chips() -> dict[str, tuple[float, float | None, str]]:
    ota = get_ota_domain("power_chips").get("chips")
    if not ota:
        return _CHIPS
    merged = dict(_CHIPS)
    for name, spec in ota.items():
        merged[name] = (spec["vfb"], spec.get("fsw_hz"), spec["topology"])
    return merged


def _effective_integrated_modules() -> set[str]:
    ota = get_ota_domain("power_chips").get("integrated_inductor_modules")
    return _INTEGRATED_INDUCTOR_MODULES | set(ota) if ota else _INTEGRATED_INDUCTOR_MODULES


def _effective_async_buck_chips() -> set[str]:
    ota = get_ota_domain("power_chips").get("async_buck_chips")
    return _ASYNC_BUCK_CHIPS | set(ota) if ota else _ASYNC_BUCK_CHIPS


def _is_ldo_desc(desc: str) -> bool:
    if _LDO.search(desc):
        return True
    extra = get_ota_compiled("power_chips").get("ldo_patterns")
    return bool(extra and any(p.search(desc) for p in extra))


def _is_power_switch_desc(desc: str) -> bool:
    if _POWER_SWITCH.search(desc):
        return True
    extra = get_ota_compiled("power_chips").get("power_switch_patterns")
    return bool(extra and any(p.search(desc) for p in extra))


def normalized(pin):
    return re.sub(r"[\s_()]", "", pin.pin_name.upper()).split("/")[0]


def _channel(pin):
    # SW1_2 is the second land of SW1, distinct from channel SW12.
    match = re.search(r"(\d+)(?:_\d+)?$", pin.pin_name.split("/")[0].strip())
    return match.group(1) if match else ""


def _switch_inputs(live, sw, inputs):
    """Prefer matching VINn/VCCn over common bias pins such as VDC."""
    channels = {_channel(p) for p in live if p.net == sw and _SWITCH.fullmatch(normalized(p))} - {
        ""
    }
    supplies = [
        p for p in live if _BUCK_INPUT.fullmatch(normalized(p)) or _INPUT.fullmatch(normalized(p))
    ]
    matched = ordered(p.net for p in supplies if _channel(p) in channels)
    if matched or inputs:
        return matched or inputs
    common = ordered(p.net for p in live if normalized(p) in {"VDD", "VCC", "AVIN", "PVCC"})
    return common or ordered(p.net for p in supplies)


def buck_sense_only(part, net):
    """Only use on a converter whose switch feeds this very rail through a coil."""
    names = [normalized(p) for p in part.pins if p.net == net]
    return bool(names) and all(
        _OUTPUT.fullmatch(n) or _FB.fullmatch(n) or _BUCK_SENSE.fullmatch(n) for n in names
    )


def stage_contacts(part, pads, role):
    """Resolve strapped controls separately from explicitly named parallel terminals."""
    if len(pads) <= 1:
        return list(pads)
    pattern = {"input": _INPUT, "output": _OUTPUT, "ground": _GND}[role]
    names = {pin.pin_number: normalized(pin) for pin in part.pins}
    found = [p for p in pads if pattern.fullmatch(names.get(p.pin, ""))]
    # Keep unlabelled terminal groups ambiguous instead of guessing the split.
    if not found or len({p.pin for p in found}) != len(found):
        return []
    for p in pads:
        label = names.get(p.pin, "")
        if p not in found and not re.fullmatch(
            r"(?:EN|ENABLE|CE|SS|SSCTRL|MODE|PG|SENSE|VSENSE|FB|EP|EPAD|PAD|DAP|EXPOSEDPAD|THERMALPAD)\d*",
            label,
        ):
            return []
    return sorted(found, key=lambda p: p.pin)


def text(part):
    return " ".join((part.ref, part.model, part.value, part.symbol, *part.device.values())).upper()


def nets(part):
    return {p.net for p in part.pins if p.net}


def supply_contacts(board):
    """Select current-carrying terminals only when mixed functions share a copper net.

    A tied CE/EN pin or a Kelvin FB connection is not a parallel power contact.
    Missing functions retain the original all-pads behaviour.
    """
    parts = {c.refdes: c for c in board.components if c.pin_functions}
    groups = defaultdict(dict)
    for pad in board.pads:
        if pad.refdes in parts and pad.pin:
            name = parts[pad.refdes].pin_functions.get(pad.pin, "")
            groups[pad.refdes, pad.net][pad.pin] = re.sub(r"[\s_()]", "", name.upper()).split("/")[
                0
            ]
    result = {}
    for key, functions in groups.items():
        if len(functions) < 2:
            continue
        matched = [
            pin
            for pin, name in functions.items()
            if any(pattern.fullmatch(name) for pattern in (_INPUT, _OUTPUT, _SWITCH, _GND, _LOAD))
            or name in {"VBUS", "D", "S"}
        ]
        if matched and len(matched) < len(functions):
            result[key] = ordered(matched)
    return result


def physical_parts(board, parts):
    """Reject schematic-only conductors, DNP and stale layout mismatches for simulation."""
    if board is None:
        return parts
    pads = defaultdict(dict)
    for pad in board.pads:
        if pad.refdes and pad.pin and not is_unassigned_net_name(pad.net):
            pads[pad.refdes][pad.pin] = pad.net
    result = {}
    for ref, part in parts.items():
        if ref not in pads or (part.placement and part.placement.dnp):
            continue
        fixed = []
        for pin in part.pins:
            if pin.no_connect:
                continue
            numbers = (
                (pin.pin_number,)
                if pin.pin_number in pads[ref]
                else re.findall(r"[A-Za-z]+\d+", pin.pin_number)
            )
            fixed.extend(
                replace(pin, pin_number=k, net=pads[ref][k]) for k in numbers if k in pads[ref]
            )
        if fixed:
            result[ref] = replace(part, pins=tuple(fixed))

    # Sanitize corrupted schematic symbol templates where >=3 non-connector components share
    # leaked connector/op-amp pin-1 & pin-2 names (e.g. 'GND(A1+B12)'/'VBUS(A4+B9)' or 'A11'/'S').
    sig_refs: dict[tuple[str, str], list[str]] = defaultdict(list)
    for ref, part in result.items():
        if part.kind == "connector" or len(part.pins) < 2:
            continue
        by_num = {p.pin_number: (p.pin_name or "").strip() for p in part.pins}
        n1, n2 = by_num.get("1", ""), by_num.get("2", "")
        if (
            n1
            and n2
            and not n1.isdigit()
            and not n2.isdigit()
            and (
                "(" in n1
                or "(" in n2
                or re.match(r"^[AB]\d+$", n1, re.I)
                or any(
                    (p.pin_name or "").strip().upper() in {"INB+", "RX-", "SSTXP1"}
                    for p in part.pins
                )
            )
        ):
            sig_refs[(n1.upper(), n2.upper())].append(ref)
    corrupted_sigs = {sig for sig, refs in sig_refs.items() if len(refs) >= 3}
    if corrupted_sigs:
        for ref, part in list(result.items()):
            by_num = {p.pin_number: (p.pin_name or "").strip().upper() for p in part.pins}
            if (by_num.get("1", ""), by_num.get("2", "")) in corrupted_sigs and not (
                part.kind == "connector" and part.ref.upper().startswith("USB")
            ):
                result[ref] = replace(
                    part,
                    pins=tuple(
                        replace(p, pin_name="", electrical_type="unspecified") for p in part.pins
                    ),
                )
    return result


_SIGNAL_LIKE_NOT_GND_RE = re.compile(
    r"#|(?:^|[_/])(?:CLK|SCL|SDA|MOSI|MISO|TX\w*|RX\w*|DP\d*|DM\d*|SSTX\w*|SSRX\w*|"
    r"PWM\w*|EN\w*|PWREN\w*|OVCUR\w*|RST\w*|RESET\w*|MOTOR_\w+|LO\d+|HO\d+|"
    r"PA\d+|PB\d+|PC\d+|PD\d+|PE\d+|PF\d+|GPIO\d+|NET[A-Z]+\d+_\d+)$",
    re.I,
)


_PLAUSIBLE_RETURN_NET_RE = re.compile(
    r"^(?:[APSDIO]?GND\w*|GND\w*|VSS\w*|VEE|AVSS|DVSS|COM\d*|RTN\d*|RET\w*|RETURN\w*|"
    r"PB-|PBM|BAT-|B-|0V|NEG_?GND|ISO_?(?:GND|RET|RTN)\w*|PGND\w*|AGND\w*|DGND\w*|SGND\w*|CGND\w*)$",
    re.I,
)


_NEG_SUPPLY_STEM_RE = re.compile(
    r"^(?:[ADPS]?V(?:SS|EE))[-_]?(\d+(?:\.\d+)?)V?$",
    re.I,
)
_HYPHEN_VOLT_SPLIT_RE = re.compile(r"^([A-Z][A-Z0-9_]*)-(\d+(?:\.\d+)?V\d*)$", re.I)


def signed_voltage_from_net_name(
    net: str,
    peer_nets: set[str] | frozenset[str] | tuple[str, ...] = (),
) -> float | None:
    """Wrapper over ``guess_voltage_from_net_name`` preserving negative supply signs.

    Correctly signs negative supply names such as ``AVSS-12.0V``, ``VEE-15V``, and
    ``VCC-15.0V`` (when paired with a ``VCC+15.0V`` positive twin) without mis-signing
    hyphenated positive rail names like ``VDD-3.3V`` or ``VBUS-5V``.
    """
    raw = (net or "").strip()
    if not raw:
        return None
    leaf = raw.rsplit("/", 1)[-1].strip()
    v = guess_voltage_from_net_name(leaf)
    if v is None:
        return None
    if v < 0.0:
        return v
    if _NEG_SUPPLY_STEM_RE.match(leaf):
        return -abs(v)
    m = _HYPHEN_VOLT_SPLIT_RE.match(leaf)
    if m and peer_nets:
        plus_twin = f"{m.group(1)}+{m.group(2)}".upper()
        if any((p or "").rsplit("/", 1)[-1].strip().upper() == plus_twin for p in peer_nets):
            return -abs(v)
    return v


def ground_nets(parts, board):
    all_net_names = {n for part in parts.values() for n in nets(part)}
    if board is not None:
        all_net_names.update(board.nets.keys())
    named_grounds = {
        n
        for part in parts.values()
        for n in nets(part)
        if (is_ground_like_net(n) or re.search(r"(?:^|[_/])(?:[APD]?GND|VSS)\d*$", n, re.I))
        and signed_voltage_from_net_name(n, all_net_names) is None
    }
    if board is not None:
        named_grounds.update(
            n
            for n, v in board.nets.items()
            if v.is_ground and signed_voltage_from_net_name(n, all_net_names) is None
        )
    grounds = set(named_grounds)
    has_real_gnd = bool(named_grounds)
    for part in parts.values():
        for pin in part.pins:
            net = pin.net
            if not net or net in grounds:
                continue
            if not _GND.fullmatch(normalized(pin)):
                continue
            if signed_voltage_from_net_name(net, all_net_names) is not None:
                continue
            if not is_ground_like_net(net):
                if is_power_or_supply_net(net) or _SIGNAL_LIKE_NOT_GND_RE.search(net):
                    continue
                if has_real_gnd and not _PLAUSIBLE_RETURN_NET_RE.match(net.strip()):
                    continue
            grounds.add(net)
    return grounds


def supply_pin(pin):
    return (
        _LOAD.fullmatch(normalized(pin))
        or re.search(r"_(?:[AD]?VDDQ?|VCC)(?:_\d+|_CKE?)?$", pin.pin_name, re.I)
        or pin.electrical_type in {"power", "power_in"}
    )


def voltage(part, key):
    raw = str(part.device.get(key, "") or "").strip()
    if not raw or _VOLTAGE_RANGE.search(raw):
        return None
    v = quantity(raw, "V(?:DC)?", bare=True)
    if v and 0.05 <= abs(v) <= 500:
        return v
    return None


def parse_isolated_module_voltages(desc: str) -> tuple[float, float] | None:
    """Decode Vin/Vout from Mornsun-style B/FxxxxS codes (e.g. F2403S -> 24V -> 3.3V)."""
    m = _ISOLATED_CODE_RE.search(desc.upper())
    if not m:
        return None
    ota_codes = get_ota_domain("power_chips").get("isolated_voltage_codes")
    codes = {**_ISOLATED_VOLTAGE_CODES, **ota_codes} if ota_codes else _ISOLATED_VOLTAGE_CODES
    vin = codes.get(m[1])
    vout = codes.get(m[2])
    if vin is not None and vout is not None:
        return vin, vout
    return None


def parse_fixed_ldo_voltage(desc: str) -> float | None:
    """Extract fixed output voltage from common LDO / linear regulator part suffixes."""
    upper = desc.upper()
    if m := re.search(
        r"(?:1117|LM2596\w{0,2}|XL1509)[-_ ](?:ADJ[-_ ])?(\d\.\d|12|5)(?!\d)",
        upper,
    ):
        return float(m[1])
    if m := re.search(
        r"(?:AP2112K?|LP5907\w{0,5}|SGM20(?:19|36)\w{0,3}|"
        r"TPRT9013|RT9013\w{0,2}|BL9198\w{0,3})[-_ ](\d\.\d)(?!\d)",
        upper,
    ):
        return float(m[1])
    if m := re.search(
        r"(?:TP5108\w{0,6}|TPRT9013|RT9013|MP2005[16]\w{0,3}|BL9198\w{0,3}|SGM20(?:19|36)|AP2112K?)"
        r"[-_ ](\d{2})(?![\d.])",
        upper,
    ):
        code = int(m[1])
        if 8 <= code <= 55:
            return code / 10
    if m := re.search(
        r"(?:ME621[127][A-Z]|ME620[69][A-Z]|XC6206[A-Z]|XC6210[A-Z]|"
        r"TLV757|HE9073[A-Z]?|TPS763)(\d{2})",
        upper,
    ):
        code = int(m[1])
        if 8 <= code <= 55:
            return code / 10
    if m := re.search(
        r"(?<![A-Z0-9])K78(03|05|09|12|15)(?:M|MT)?[-_ ]",
        upper,
    ):
        code = m[1]
        return 3.3 if code == "03" else float(int(code))
    if m := re.search(
        r"(?<![A-Z0-9])(?:LM|L|CJ|UA|MC)?78(?:M|L)?(05|06|08|09|12|15|18|24)(?!\d)",
        upper,
    ):
        return float(int(m[1]))
    if m := re.search(
        r"(?<![A-Z0-9])(?:LM|L|CJ|UA|MC)?79(?:M|L)?(05|06|08|09|12|15|18|24)(?!\d)",
        upper,
    ):
        return -float(int(m[1]))
    return None


def _part_to_component(part) -> Component:
    comp = part.placement or Component(part.ref, "", "", 0.0, 0.0)
    attrs = {**part.device, **comp.attributes}
    if part.model and not any(k.lower() in {"mpn", "model", "manufacturerpart"} for k in attrs):
        attrs["model"] = part.model
    return replace(
        comp,
        value=comp.value or part.value,
        footprint_name=comp.footprint_name or part.footprint,
        attributes=attrs,
    )


_REGULATOR_CATALOG_CATS: frozenset[str] = frozenset(
    {"ldo", "power_regulator", "load_switch", "charger_pmic", "usb_pd"}
)
_REF_TAIL_DIGITS_RE = re.compile(r"\d+$")
_CONVERTER_ALLOWED_KINDS: frozenset[str] = frozenset(
    {"power_converter", "power_switch", "transceiver_ic", "mcu_soc", "active_discrete"}
)


def _part_device_cache_tuple(device: dict[str, Any] | None) -> tuple[tuple[str, str], ...]:
    if not device:
        return ()
    items: list[tuple[str, str]] = []
    for k, v in device.items():
        if v is None or isinstance(v, (dict, list, tuple)):
            continue
        sv = str(v).strip()
        if sv:
            items.append((str(k), sv))
    items.sort()
    return tuple(items)


@lru_cache(maxsize=4096)
def _match_part_catalog_cached(
    ref_shape: str,
    value: str,
    model: str,
    symbol: str,
    footprint: str,
    device_items: tuple[tuple[str, str], ...],
) -> ComponentSpecMatch | None:
    return match_component_spec(
        refdes=ref_shape,
        value=value,
        mpn=model,
        name=symbol,
        footprint=footprint,
        attributes=dict(device_items) if device_items else None,
    )


def match_part_catalog_spec(part) -> ComponentSpecMatch | None:
    """Match a fused ``Part`` against ``component_catalog`` (memoized by part signature)."""
    ref = str(part.ref or "").strip()
    ref_shape = _REF_TAIL_DIGITS_RE.sub("1", ref) if ref else ""
    return _match_part_catalog_cached(
        ref_shape,
        str(part.value or ""),
        str(part.model or ""),
        str(part.symbol or ""),
        str(part.footprint or ""),
        _part_device_cache_tuple(part.device),
    )


def lookup_part_regulator_spec(
    part, *, spec: ComponentSpecMatch | None = None
) -> ComponentSpecMatch | None:
    """Return a datasheet-verified regulator / power-switch / charger / PoE spec if matched."""
    matched = spec if spec is not None else match_part_catalog_spec(part)
    if matched is None:
        return None
    if matched.category in _REGULATOR_CATALOG_CATS or "source" in matched.roles:
        return matched
    return None


_CONTROLLER_ONLY_RE = re.compile(
    r"(?<![A-Z0-9])(?:LM506[09]|LTC4412|TPS249\d|ADM127\d|MP2980|IP236[689]|CH211C?|CH224[AKQ]?|"
    r"XPD9\d\d|HUSB238|IP2721|HY2120|HY2213|IP3005|"
    r"FT2232\w*|FT4232\w*|FT232H\w*|FE2\.1|FE1\.1|RTL83\d\d\w*|RTL815\d\w*|GL35\d\d|VL81\d|"
    r"CH334\w*|CH634\w*|USB7206\w*|SL2\.1A|"
    r"DRV870\d\w*|EG213\d\w*|FD6288\w*|MP1907\w*|MP1918\w*|MP6539\w*|TMC220\d\w*|"
    r"TPA6120\w*|OPA\d+\w*|NE5532\w*|LMV321\w*|LMV358\w*|AD8429\w*|AD8510\w*|AD8011\w*|AD8317\w*|"
    r"AK4490\w*|AK4118\w*|PCM2706\w*|ES9023\w*|DAC8562\w*|ADS8329\w*|GP8630\w*|REF3[05]\d\d\w*|TL43[12]\w*|"
    r"AN3034|QCC30\d\d|RK35\d\d\w*|STM32\w*|GD32\w*|CH32\w*|AT32\w*|CW32\w*|RP2040|ESP32\w*|HPM5E\w*|R7FA\w*)",
    re.I,
)


def _is_explicitly_non_converter(part, spec: ComponentSpecMatch | None = None) -> bool:
    """Guard against misclassifying PoE magnetics, gate drivers, opamps, MCUs, etc. as DC/DC."""
    if part.kind in {"inductor_bead", "resistor", "capacitor", "mechanical", "test_point"}:
        return True
    if _CONTROLLER_ONLY_RE.search(text(part)):
        return True
    matched = spec if spec is not None else match_part_catalog_spec(part)
    if matched is None:
        return False
    return matched.category in _NON_CONVERTER_CATEGORIES and "source" not in matched.roles


_EXTERNAL_ENTRY_REF = re.compile(
    r"^(?:(?:USB|P|J|CN|CON|DC|PWR|BAT|BT|FPC)\d+|XT(?:30|60|90)(?:[_-]?\d+)?)$",
    re.I,
)


def is_external_power_entry_ref(refdes: str) -> bool:
    """Return True when a reference designator denotes an external board power entry port."""
    return bool(_EXTERNAL_ENTRY_REF.match(str(refdes or "").strip()))


def is_power_switch_part(part, *, spec: ComponentSpecMatch | None = None) -> bool:
    """Return True if part is a current-limit / load / ideal-diode power switch."""
    if part.kind == "power_switch":
        return True
    reg_spec = spec if spec is not None else lookup_part_regulator_spec(part)
    if reg_spec is not None:
        if reg_spec.category == "load_switch" or reg_spec.topology in {
            "load_switch",
            "ideal_diode",
        }:
            return True
        # Explicit LDO / buck / boost / charger in catalog is never a load switch.
        if reg_spec.category in {"ldo", "power_regulator"}:
            return False
    return _is_power_switch_desc(text(part))


def read_amps(part, key):
    v = quantity(part.device.get(key, ""), "A", bare=True)
    return v if v is not None and 0 <= v <= 1000 else None


def _chip(part):
    description = text(part)
    chips = _effective_chips()
    # A prefix followed by another digit denotes a different family member.
    return next((k for k in chips if re.search(rf"{k}(?!\d)", description)), None)


def other(part, net):
    if part.kind == "inductor_bead":
        pins = inductor_terminals(part.pins)
        if len(pins) != 2:
            return None
        pair = {p.net for p in pins if p.net}
    else:
        pair = nets(part)
    if net in pair and len(pair) == 2:
        return next(iter(pair - {net}))
    return None


def resistor(part):
    return resistance(part.device.get("resistance") or part.device.get("value") or part.value)


def diode_ends(part):
    """Return (anode, cathode) only from explicit polarity, not a guess from pin order."""
    if not part.ref.upper().startswith("D") or _EXCLUDE.search(text(part)):
        return None
    anode = next((p.net for p in part.pins if normalized(p) in {"A", "ANODE", "+"}), None)
    cathode = next((p.net for p in part.pins if normalized(p) in {"C", "K", "CATHODE", "-"}), None)
    if anode and cathode and anode != cathode:
        return anode, cathode
    return None


def series_model_with_provenance(part) -> tuple[str, float, float, dict[str, Any]] | None:
    """Resolve series-link ``(kind, ohm, esl_h, field_provenance)`` via catalog & passives."""
    if len(part.pins) != 2 or len(nets(part)) != 2:
        return None
    sd = get_ota_domain("power_chips").get("series_defaults") or {}
    part_txt = text(part)
    if re.match(r"^(?:SJ|JP|NT)\d+", part.ref, re.I) or re.search(
        r"短接|JUMPER|\bJUMP\b|NET[-_ ]?TIE", part_txt, re.I
    ):
        ohm = 0.002
        esl = 0.2e-9
        return (
            "shunt",
            ohm,
            esl,
            {
                "resistance_ohm": make_provenance(
                    ohm, "board_attribute", "medium", "Solder jumper / net-tie bridge (2 mOhm)"
                ),
                "esl_h": make_provenance(
                    esl, "heuristic_default", "low", "Default solder jumper ESL (0.2 nH)"
                ),
            },
        )
    if part.kind == "resistor" or re.match(r"(?:RS|SHUNT)\d", part.ref, re.I):
        ohm = resistor(part)
        if ohm is not None and ohm <= 1:
            esl = sd.get("shunt", {}).get("esl_h", 0.3e-9)
            prov = {
                "resistance_ohm": make_provenance(
                    ohm,
                    "board_attribute",
                    "high",
                    f"Parsed shunt resistor value ({ohm:g} ohm)",
                ),
                "esl_h": make_provenance(
                    esl,
                    "heuristic_default",
                    "low",
                    f"Default shunt body ESL ({esl * 1e9:g} nH)",
                ),
            }
            return "shunt", ohm, esl, prov
    if part.kind in {"inductor_bead", "fuse"}:
        comp = _part_to_component(part)
        dcr_attr = resistance(part.device.get("dcr", ""))
        kind = "fuse" if part.kind == "fuse" else "bead"
        esl_attr = quantity(part.device.get("esl", ""), "H", bare=True)
        dcr_val: float | None = dcr_attr
        dcr_prov: dict[str, Any] | None = (
            make_provenance(
                dcr_attr,
                "board_attribute",
                "high",
                f"Board DCR attribute ({dcr_attr:g} ohm)",
            )
            if dcr_attr is not None
            else None
        )
        esl_val: float | None = esl_attr if (esl_attr is not None and 0 < esl_attr < 1) else None
        esl_prov: dict[str, Any] | None = (
            make_provenance(
                esl_val,
                "board_attribute",
                "high",
                f"Board ESL attribute ({esl_val * 1e9:g} nH)",
            )
            if esl_val is not None
            else None
        )

        if kind == "bead":
            fb = ferrite_bead_fields(comp)
            if fb is not None:
                if dcr_val is None and fb.dcr_ohm is not None:
                    dcr_val = fb.dcr_ohm
                    dcr_prov = make_provenance(
                        dcr_val,
                        fb.source,
                        fb.confidence,
                        f"{fb.basis}: DCR={dcr_val * 1e3:g} mOhm",
                    )
                if esl_val is None and fb.esl_nh is not None and fb.esl_nh > 0:
                    esl_val = fb.esl_nh * 1e-9
                    esl_prov = make_provenance(
                        esl_val,
                        fb.source,
                        fb.confidence,
                        f"{fb.basis}: L_eff={fb.esl_nh:g} nH",
                    )
            else:
                ind = inductor_fields(comp)
                if ind is not None:
                    if dcr_val is None and ind.dcr_ohm is not None:
                        dcr_val = ind.dcr_ohm
                        dcr_prov = make_provenance(
                            dcr_val,
                            ind.source,
                            ind.confidence,
                            f"{ind.basis}: DCR={dcr_val * 1e3:g} mOhm",
                        )
                    if esl_val is None and ind.inductance_h is not None and ind.inductance_h > 0:
                        esl_val = ind.inductance_h
                        esl_prov = make_provenance(
                            esl_val,
                            ind.source,
                            ind.confidence,
                            f"{ind.basis}: L={ind.inductance_h * 1e6:g} uH",
                        )
        else:
            cat = match_part_catalog_spec(part)
            if cat is not None:
                dcr_mohm = cat.params.get("dcr_mohm")
                rds_mohm = cat.params.get("rds_on_mohm")
                r_mohm = dcr_mohm if dcr_mohm is not None else rds_mohm
                if dcr_val is None and r_mohm is not None:
                    dcr_val = float(r_mohm) * 1e-3
                    dcr_prov = cat.provenance(
                        "dcr_mohm" if dcr_mohm is not None else "rds_on_mohm",
                        value=dcr_val,
                        basis=(
                            f"{cat.canonical_name} ({cat.datasheet_ref}): R={float(r_mohm):g} mOhm"
                        ),
                    )

        if (
            esl_val is None
            and (m := re.search(r"([\d.]+)\s*(?:Ω|ohms?)\s*@\s*([\d.]+)\s*MHz", text(part), re.I))
            and m[1].count(".") <= 1
            and m[2].count(".") <= 1
        ):
            z, f = quantity(m[1], "Ω", bare=True), quantity(m[2], "Hz", bare=True)
            if z and f and 0 < z <= 1e5 and 0.01 <= f <= 1e5:
                esl_val = z / (6.283185307179586 * f * 1e6)
                esl_prov = make_provenance(
                    esl_val,
                    "board_attribute",
                    "medium",
                    f"Derived from {z:g} ohm @ {f:g} MHz",
                )
        if esl_val is None:
            default_esl = 0.5e-9 if kind == "fuse" else 2e-9
            esl_val = sd.get(kind, {}).get("esl_h", default_esl)
            esl_prov = make_provenance(
                esl_val,
                "heuristic_default",
                "low",
                f"Default {kind} ESL ({esl_val * 1e9:g} nH)",
            )
        if dcr_val is None:
            dcr_val = sd.get(kind, {}).get("dcr_ohm", 0.05)
            dcr_prov = make_provenance(
                dcr_val,
                "heuristic_default",
                "low",
                f"Default {kind} DCR ({dcr_val * 1e3:g} mOhm)",
            )
        return kind, dcr_val, esl_val, {"resistance_ohm": dcr_prov, "esl_h": esl_prov}
    if (
        part.kind == "diode_esd"
        and part.ref.upper().startswith("D")
        and not _EXCLUDE.search(text(part))
    ):
        cat = match_part_catalog_spec(part)
        r_val = sd.get("diode", {}).get("dcr_ohm", 0.0)
        r_prov = make_provenance(
            r_val,
            "heuristic_default",
            "low",
            "Series diode modeled via junction I-V (Rs=0.05 ohm)",
        )
        if cat is not None:
            rds_mohm = cat.params.get("rds_on_mohm")
            dcr_ohm = cat.params.get("dcr_ohm")
            if dcr_ohm is not None:
                r_val = float(dcr_ohm)
                r_prov = cat.provenance("dcr_ohm", value=r_val)
            elif rds_mohm is not None:
                r_val = float(rds_mohm) * 1e-3
                r_prov = cat.provenance(
                    "rds_on_mohm",
                    value=r_val,
                    basis=(
                        f"{cat.canonical_name} ({cat.datasheet_ref}): Rs={float(rds_mohm):g} mOhm"
                    ),
                )
        esl_val = sd.get("diode", {}).get("esl_h", 0.6e-9)
        esl_prov = make_provenance(
            esl_val,
            "heuristic_default",
            "low",
            f"Default diode package ESL ({esl_val * 1e9:g} nH)",
        )
        return "diode", r_val, esl_val, {"resistance_ohm": r_prov, "esl_h": esl_prov}
    return None


def series_model(part):
    """A component must look like a *series* element and also be on a viable supply path."""
    res = series_model_with_provenance(part)
    if res is None:
        return None
    kind, ohm, esl, _ = res
    return kind, ohm, esl


@dataclass(frozen=True)
class Converter:
    ref: str
    src: str
    dst: str
    kind: str
    ground_in: str
    ground_out: str
    switch: str = ""
    coil: str = ""
    rectifier: str = ""
    high_side: str = ""
    low_side: str = ""
    inverting: bool = False

    @property
    def terminal(self):
        if self.kind == "buck":
            return self.coil or self.ref
        if self.kind == "boost" and self.rectifier:
            return self.rectifier
        return self.ref


def _returns(part, grounds):
    domain = ordered(nets(part) & grounds)
    if not domain:
        return "", ""
    if len(domain) == 1:
        return domain[0], domain[0]

    def named(aliases):
        return next((p.net for p in part.pins if p.net in domain and normalized(p) in aliases), "")

    gi = named({"GNDIN", "IGND", "GND1", "GNDI", "VIN-", "-VIN", "-VI", "VI-"})
    go = named({"GNDOUT", "OGND", "GNDO", "GND2", "GNDISO", "-VO", "-VOUT", "VOUT-", "VO-"})
    if (gi or go or _ISOLATED.search(text(part))) and len(domain) == 2:
        gi = gi or next((n for n in domain if n != go and n.upper() in {"GND", "GND1"}), "")
        gi = gi or next(n for n in domain if n != go)
        return gi, go or next(n for n in domain if n != gi)
    pgnd = named({"PGND", "GND"}) or next((n for n in domain if n.upper() == "GND"), domain[0])
    return pgnd, pgnd


def _is_power_coil(comp, sw_net: str, grounds: set[str], *, allow_ground_far: bool = False) -> bool:
    if comp.kind != "inductor_bead":
        return False
    far = other(comp, sw_net)
    if not far:
        return False
    if not allow_ground_far and far in grounds:
        return False
    return not (comp.ref.upper().startswith("FB") or re.search(r"磁珠|FERRITE|\bBLM\d", text(comp)))


def _primary_ground(grounds: set[str]) -> str:
    if not grounds:
        return ""
    for g in ordered(grounds):
        if g.upper() == "GND":
            return g
    return ordered(grounds)[0]


def identify_converter(part, attached, grounds):
    """Distinguish a buck's output inductor from a boost's *input* inductor."""
    if part.kind not in _CONVERTER_ALLOWED_KINDS:
        return None
    raw_spec = match_part_catalog_spec(part)
    if _is_explicitly_non_converter(part, raw_spec):
        return None
    reg_spec = lookup_part_regulator_spec(part, spec=raw_spec)
    if part.kind == "active_discrete" and reg_spec is None:
        return None
    # USB-PD sink protocol controllers (e.g. CH224Q) negotiate VBUS on the USB port
    # rather than forming a series voltage conversion stage.
    if reg_spec is not None and reg_spec.topology in {"usb_pd_sink", "bms_protection"}:
        return None

    description = text(part)
    chips = _effective_chips()
    chip = _chip(part)
    spec_topo = reg_spec.topology if reg_spec is not None else None
    spec_is_ldo = reg_spec is not None and (
        reg_spec.category == "ldo" or spec_topo in {"ldo", "ldo_negative", "linear_charger"}
    )
    spec_is_isolated = reg_spec is not None and spec_topo in {"isolated", "poe_pd"}
    spec_is_switcher = reg_spec is not None and spec_topo in {
        "buck",
        "buck_async",
        "buck_module",
        "boost",
        "buck_boost",
        "switch_charger_boost",
        "boost_charger",
    }
    spec_is_module = spec_topo == "buck_module"
    spec_is_async = spec_topo == "buck_async"
    gi, go = _returns(part, grounds)
    live = [p for p in part.pins if p.net and p.net not in grounds]

    def ports(pattern):
        return ordered(p.net for p in live if pattern.fullmatch(normalized(p)))

    inputs, outputs, switches = ports(_INPUT), ports(_OUTPUT), ports(_SWITCH)
    if len(switches) == 1:
        inputs = _switch_inputs(live, switches[0], inputs)
    is_switch = is_power_switch_part(part, spec=reg_spec)
    # Ideal diode / OR-ing controllers often name terminals ANODE/CATHODE (A/C).
    if is_switch and not inputs:
        inputs = ordered(p.net for p in live if normalized(p) in {"A", "ANODE", "SOURCE", "S"})
    if is_switch and not outputs:
        outputs = ordered(
            p.net for p in live if normalized(p) in {"C", "CATHODE", "K", "DRAIN", "D"}
        )
    # Linear/boost battery chargers (TP4056, CN3302, IP5303) expose BAT/VBAT as output.
    if reg_spec is not None and reg_spec.category == "charger_pmic":
        if not inputs:
            inputs = ordered(p.net for p in live if normalized(p) in {"VCC", "VBUS", "VIN", "VDD"})
        if not outputs:
            outputs = ordered(
                p.net
                for p in live
                if normalized(p) in {"BAT", "VBAT", "VSYS", "SYS", "VOUT"} and p.net not in inputs
            )
    # PoE PSE/PD controllers (MAX5980, TPS2372) use VDD/VPORT/RTN/OUT pins.
    if reg_spec is not None and spec_topo in {"poe_pd", "poe_pse"}:
        if not inputs:
            inputs = ordered(
                p.net for p in live if normalized(p) in {"VDD", "VPORT", "VPORTP", "VIN", "AGND"}
            )
        if not outputs:
            outputs = ordered(
                p.net
                for p in live
                if normalized(p) in {"OUT", "VOUT", "OUT1", "RTN", "APD"} and p.net not in inputs
            )

    hint = (
        chip
        or reg_spec
        or part.converter
        or _is_ldo_desc(description)
        or _ISOLATED.search(description)
        or is_switch
    )
    # Unnamed-pin / sanitized-pin PCB-only inference for switchers, LDOs, and load switches.
    if (
        not (inputs and (switches or outputs))
        and gi
        and live
        and all(not p.pin_name or p.pin_name.isdigit() for p in part.pins)
    ):
        fp_u = (
            (part.placement.footprint_name if part.placement else "") or part.footprint or ""
        ).upper()
        live_nets = ordered(p.net for p in live)
        sw_coils = [
            (n, c)
            for n in live_nets
            for c in attached[n]
            if _is_power_coil(c, n, grounds, allow_ground_far=False)
        ]
        if len(sw_coils) == 1 and (chip or spec_is_switcher):
            sw_n, coil_c = sw_coils[0]
            far_n = other(coil_c, sw_n)
            vin_cands = [
                n
                for n in live_nets
                if n not in {sw_n, far_n}
                and (is_power_or_supply_net(n) or n.upper().startswith("VH"))
            ]
            if len(vin_cands) == 1 and far_n and far_n != vin_cands[0]:
                return Converter(
                    part.ref,
                    vin_cands[0],
                    far_n,
                    "buck",
                    gi,
                    go,
                    sw_n,
                    coil_c.ref,
                    "",
                    part.ref,
                    "" if (chip in _effective_async_buck_chips() or spec_is_async) else part.ref,
                )
        if not sw_coils:
            is_sot25_ldo = bool(
                (_is_ldo_desc(description) or spec_is_ldo)
                and re.search(r"SOT[-_]?23[-_]?5|SOT[-_]?25", fp_u)
            )
            if (
                len(live_nets) == 2
                and re.match(r"^(?:U|VR|REG|VREG|LDO|IC)\d+$", part.ref, re.I)
                and (_PCB_ONLY_LDO_FP_RE.search(fp_u) or is_sot25_ldo)
                and all(is_power_or_supply_net(n) for n in live_nets)
            ):
                v0 = guess_voltage_from_net_name(live_nets[0])
                v1 = guess_voltage_from_net_name(live_nets[1])
                if v0 and v1 and v0 > 0 and v1 > 0 and abs(v0 - v1) >= 0.3:
                    src_n, dst_n = (
                        (live_nets[0], live_nets[1]) if v0 > v1 else (live_nets[1], live_nets[0])
                    )
                    return Converter(part.ref, src_n, dst_n, "ldo", gi, go)
            if (
                4 <= len(part.pins) <= 7
                and re.match(r"^(?:U|IC|SW)\d+$", part.ref, re.I)
                and (_PCB_ONLY_SW_FP_RE.search(fp_u) or is_switch)
            ):
                pwr_pairs = [
                    (n, guess_voltage_from_net_name(n))
                    for n in live_nets
                    if is_power_or_supply_net(n)
                ]
                pwr_pairs = [(n, v) for n, v in pwr_pairs if v is not None and v > 0]
                if len(pwr_pairs) == 2 and abs(pwr_pairs[0][1] - pwr_pairs[1][1]) <= 0.15:
                    out_flags = [bool(_OUT_RAIL_NAME_RE.search(n)) for n, _ in pwr_pairs]
                    if sum(out_flags) == 1:
                        dst_n = pwr_pairs[1][0] if out_flags[1] else pwr_pairs[0][0]
                        src_n = pwr_pairs[0][0] if out_flags[1] else pwr_pairs[1][0]
                        return Converter(part.ref, src_n, dst_n, "power_switch", gi, go)
    if not hint and not (inputs and (switches or outputs)):
        return None
    if not inputs:
        inputs = ordered(p.net for p in live if normalized(p) in {"VDD", "VCC", "AVIN"})
    if not switches and (
        chip
        or spec_is_switcher
        or "BUCK" in description
        or "BOOST" in description
        or (
            len(outputs) == 1
            and bool(ports(_FB))
            and outputs[0].startswith("$")
            and any(
                _is_power_coil(c, outputs[0], grounds, allow_ground_far=False)
                for c in attached[outputs[0]]
            )
        )
    ):
        switches = ordered(
            p.net for p in live if re.search(r"(?:^|[/_])(?:SW|LX|PH)\d*(?:$|_)", p.net, re.I)
        )
        # Buck/boost ICs like LM2596 and XL1509 name their switch node pin OUTPUT/OUT.
        if not switches and not spec_is_module and chip not in _effective_integrated_modules():
            if chip == "LM2596":
                switches = outputs or ordered(p.net for p in live if normalized(p) == "OUTPUT")
            elif (
                outputs
                and len(outputs) == 1
                and any(
                    _is_power_coil(c, outputs[0], grounds, allow_ground_far=True)
                    for c in attached[outputs[0]]
                )
            ):
                switches = outputs
                outputs = ()
        # Auto-generated SW net names ($1N...) between a known switcher IC and power inductor L*.
        if (
            not switches
            and not spec_is_module
            and chip not in _effective_integrated_modules()
            and (chip or spec_is_switcher)
        ):
            fb_nets = set(ports(_FB))
            excluded_nets = set(inputs) | set(outputs) | fb_nets | grounds
            sw_cands = ordered(
                p.net
                for p in live
                if p.net not in excluded_nets
                and any(
                    _is_power_coil(c, p.net, grounds, allow_ground_far=True)
                    for c in attached[p.net]
                )
            )
            if len(sw_cands) == 1:
                switches = sw_cands
    if not inputs and hint:
        supplies = ordered(
            p.net
            for p in live
            if is_power_or_supply_net(p.net) and p.net not in {*outputs, *switches}
        )
        if len(supplies) == 1:
            inputs = supplies
        elif len(supplies) == 2 and (_is_ldo_desc(description) or spec_is_ldo):
            ranked = sorted(supplies, key=lambda n: abs(guess_voltage_from_net_name(n) or 0))
            if abs(guess_voltage_from_net_name(ranked[1]) or 0) > abs(
                guess_voltage_from_net_name(ranked[0]) or 0
            ):
                inputs, outputs = (ranked[1],), (ranked[0],)

    # Inverting buck-boost topology (e.g. TPS5430 generating -15V / -6V5):
    # IC GND/PowerPAD pins sit on the negative output rail while the inductor returns to board GND.
    if len(inputs) == 1 and not gi and len(switches) == 1:
        sw = switches[0]
        inv_coils = [
            c for c in attached[sw] if _is_power_coil(c, sw, grounds, allow_ground_far=True)
        ]
        inv_gnd_coils = [c for c in inv_coils if other(c, sw) in grounds]
        gnd_pin_nets = ordered(
            p.net
            for p in part.pins
            if p.net
            and p.net not in grounds
            and p.net != inputs[0]
            and _GND.fullmatch(normalized(p))
        )
        if len(inv_gnd_coils) == 1 and len(gnd_pin_nets) == 1:
            coil = inv_gnd_coils[0]
            board_gnd = other(coil, sw)
            dst_neg = gnd_pin_nets[0]
            diodes = [
                c
                for c in attached[sw]
                if c.kind == "diode_esd"
                and c.ref.upper().startswith("D")
                and not _EXCLUDE.search(text(c))
            ]
            rect = next((c.ref for c in diodes if dst_neg in nets(c)), "")
            return Converter(
                part.ref,
                inputs[0],
                dst_neg,
                "buck_boost",
                board_gnd,
                board_gnd,
                sw,
                coil.ref,
                rect,
                part.ref,
                rect
                or ("" if (chip in _effective_async_buck_chips() or spec_is_async) else part.ref),
                inverting=True,
            )

    # 3-terminal floating linear regulators (LM317 / LM337): INPUT, OUTPUT, ADJ, no GND pin.
    if (
        len(inputs) == 1
        and not gi
        and len(outputs) == 1
        and (_is_ldo_desc(description) or spec_is_ldo)
    ):
        fb_nets = ports(_FB)
        ref_gnd = ""
        if len(fb_nets) == 1:
            for c in attached[fb_nets[0]]:
                if c.kind == "resistor":
                    arm = other(c, fb_nets[0])
                    if arm in grounds:
                        ref_gnd = arm
                        break
        ref_gnd = ref_gnd or _primary_ground(grounds)
        if ref_gnd:
            gi = go = ref_gnd

    if len(inputs) != 1 or not gi:
        return None
    src = inputs[0]
    if len(switches) > 1:
        return None
    if switches:
        sw = switches[0]
        if sw == src or gi != go:
            return None
        coils = [c for c in attached[sw] if _is_power_coil(c, sw, grounds, allow_ground_far=False)]
        if len(coils) != 1:
            return None
        coil = coils[0]
        far = other(coil, sw)
        diodes = [
            c
            for c in attached[sw]
            if c.kind == "diode_esd"
            and c.ref.upper().startswith("D")
            and not _EXCLUDE.search(text(c))
        ]
        mos = [c for c in attached[sw] if c.ref.upper().startswith("Q")]
        chip_topo = (
            chips[chip][2]
            if chip
            else (
                "boost"
                if spec_topo in {"boost", "boost_charger"}
                else (
                    "buck_boost"
                    if spec_topo == "buck_boost"
                    else ("buck" if spec_topo in {"buck", "buck_async", "buck_module"} else None)
                )
            )
        )
        if far == src:
            rects = [
                c
                for c in (*diodes, *mos)
                if any(
                    n != sw
                    and n != src
                    and n not in grounds
                    and (not diode_ends(c) or diode_ends(c) == (sw, n))
                    and (
                        n in outputs or is_power_or_supply_net(n) or (other(c, sw) and not outputs)
                    )
                    for n in nets(c)
                )
            ]
            if len(rects) > 1 or chip_topo == "buck":
                return None
            rect = rects[0] if rects else None
            dsts = ordered(n for n in outputs if n not in {sw, src})
            if not dsts and rect:
                dsts = ordered(
                    n
                    for n in nets(rect) - {sw, src} - grounds
                    if is_power_or_supply_net(n) or len(nets(rect)) == 2
                )
            if len(dsts) != 1 or (rect and dsts[0] not in nets(rect)):
                return None
            if not rect and (chip in {"TPS61040", "MT3608", "SX1308"} or diodes):
                return None
            low = next((c.ref for c in mos if gi in nets(c)), part.ref)
            return Converter(
                part.ref,
                src,
                dsts[0],
                "boost",
                gi,
                go,
                sw,
                coil.ref,
                rect.ref if rect else "",
                low_side=low,
            )
        if outputs and far not in outputs and sw not in outputs:
            return None
        if chip_topo == "boost":
            return None
        rect = next(
            (
                c.ref
                for c in diodes
                if gi in nets(c) and (not diode_ends(c) or diode_ends(c) == (gi, sw))
            ),
            "",
        )
        high = next((c.ref for c in mos if src in nets(c)), part.ref)
        low = next((c.ref for c in mos if gi in nets(c)), rect or part.ref)
        # A missing external catch diode is not evidence of an internal synchronous FET.
        if low == part.ref and (
            chip in _effective_async_buck_chips()
            or spec_is_async
            or any(gi in nets(c) for c in diodes)
        ):
            low = ""
        topology = "buck_boost" if chip_topo == "buck_boost" else "buck"
        return Converter(part.ref, src, far, topology, gi, go, sw, coil.ref, rect, high, low)
    if len(outputs) != 1 or src == outputs[0]:
        return None
    if gi != go:
        return Converter(part.ref, src, outputs[0], "isolated", gi, go)
    if is_switch:
        return Converter(part.ref, src, outputs[0], "power_switch", gi, go)
    if spec_is_ldo:
        return Converter(part.ref, src, outputs[0], "ldo", gi, go)
    if spec_is_isolated:
        return Converter(part.ref, src, outputs[0], "isolated", gi, go)
    if spec_topo in {"boost_charger", "switch_charger_boost"}:
        return Converter(
            part.ref,
            src,
            outputs[0],
            "boost" if spec_topo == "boost_charger" else "buck_boost",
            gi,
            go,
        )
    if spec_topo == "poe_pse":
        return Converter(part.ref, src, outputs[0], "power_switch", gi, go)
    if chip or spec_is_module:
        if spec_is_module or (chip and chip in _effective_integrated_modules()):
            topo = chips[chip][2] if chip else "buck"
            return Converter(part.ref, src, outputs[0], topo, gi, go)
        return None
    if _ISOLATED.search(description):
        return None
    # A packaged DC/DC module can expose only its input and output ports.
    # Do not invent internal switches or magnetic coupling for such a module.
    down = re.search("BUCK|STEP[- ]?DOWN|降压", description)
    up = re.search("BOOST|STEP[- ]?UP|升压", description)
    if down or up:
        if down and up:
            return None
        return Converter(part.ref, src, outputs[0], "buck" if down else "boost", gi, go)
    if re.search(r"DC[-/ ]?DC|PMIC|SWITCHING|开关电源", description):
        return None
    if not hint and not ports(_FB):
        return None
    return Converter(part.ref, src, outputs[0], "ldo", gi, go)


def identify_converters(part, attached, grounds) -> list[Converter]:
    """Identify one or multiple converter/mux channels on a single IC package."""
    if part.kind not in _CONVERTER_ALLOWED_KINDS:
        return []
    single = identify_converter(part, attached, grounds)
    if single is not None:
        return [single]
    raw_spec = match_part_catalog_spec(part)
    if _is_explicitly_non_converter(part, raw_spec):
        return []
    reg_spec = lookup_part_regulator_spec(part, spec=raw_spec)
    if part.kind == "active_discrete" and reg_spec is None:
        return []
    if reg_spec is not None and reg_spec.topology in {"usb_pd_sink", "bms_protection"}:
        return []

    gi, go = _returns(part, grounds)
    if not gi:
        return []
    live = [p for p in part.pins if p.net and p.net not in grounds]
    is_switch = is_power_switch_part(part, spec=reg_spec)
    inputs = ordered(p.net for p in live if _INPUT.fullmatch(normalized(p)))
    outputs = ordered(p.net for p in live if _OUTPUT.fullmatch(normalized(p)))
    switches = ordered(p.net for p in live if _SWITCH.fullmatch(normalized(p)))

    # 1. Dual-input / multi-input power mux (e.g. TPS2117 VIN1, VIN2 -> VOUT).
    if is_switch and len(inputs) >= 2 and len(outputs) == 1:
        dst = outputs[0]
        return [
            Converter(part.ref, inp, dst, "power_switch", gi, go) for inp in inputs if inp != dst
        ]

    # 2. PMICs can expose a bias VDC alongside the real VCCn/SWn or VINn/LXn
    # pairs. Keep every physical phase, deduplicating only repeated switch lands.
    if switches and gi == go:
        stages_out: list[Converter] = []
        for sw in switches:
            sources = _switch_inputs(live, sw, inputs)
            if len(sources) != 1 or sw in sources:
                continue
            ch_vin = sources[0]
            coils = [c for c in attached[sw] if _is_power_coil(c, sw, grounds)]
            if len(switches) == 1 and len(coils) <= 1:
                # Respect single-channel boost, flyback and output mismatch guards.
                continue
            destinations = {other(c, sw) for c in coils}
            if len(destinations) != 1:
                continue
            far = destinations.pop()
            if far == ch_vin or far in switches:
                continue
            stages_out.extend(
                Converter(part.ref, ch_vin, far, "buck", gi, go, sw, c.ref, "", part.ref, part.ref)
                for c in coils
            )
        if stages_out:
            return stages_out

    # 3. Dual +/- output regulator (e.g. LM27762 with IN -> OUT+ and OUT-).
    if (
        len(inputs) == 1
        and len(outputs) == 2
        and (_chip(part) == "LM27762" or reg_spec is not None)
    ):
        src = inputs[0]
        dual_stages: list[Converter] = []
        for out_n in outputs:
            if out_n == src:
                continue
            out_pins = [p for p in live if p.net == out_n and _OUTPUT.fullmatch(normalized(p))]
            is_neg_ch = any((p.pin_name or "").strip().endswith("-") for p in out_pins)
            dual_stages.append(
                Converter(part.ref, src, out_n, "buck_boost" if is_neg_ch else "ldo", gi, go)
            )
        return dual_stages

    # 4. Primary-side sensing isolated flyback driving external transformer
    # (e.g. LT8306 -> ZA9672BED -> SS56).
    if len(inputs) == 1 and len(switches) == 1 and len(grounds) >= 2:
        sw = switches[0]
        src = inputs[0]
        sec_grounds = [g for g in ordered(grounds) if g != gi]
        for xfmr in attached[sw]:
            if xfmr.ref == part.ref or len(nets(xfmr)) < 3:
                continue
            xfmr_nets = nets(xfmr)
            sec_gnds = [g for g in sec_grounds if g in xfmr_nets]
            if len(sec_gnds) != 1:
                continue
            sec_gnd = sec_gnds[0]
            for w_net in ordered(xfmr_nets - {sw, src} - grounds):
                for rect in attached[w_net]:
                    if (
                        rect.kind == "diode_esd"
                        and rect.ref.upper().startswith("D")
                        and not _EXCLUDE.search(text(rect))
                    ):
                        sec_out = other(rect, w_net)
                        if sec_out and sec_out not in grounds and is_power_or_supply_net(sec_out):
                            return [
                                Converter(
                                    part.ref,
                                    src,
                                    sec_out,
                                    "isolated",
                                    gi,
                                    sec_gnd,
                                    sw,
                                    xfmr.ref,
                                    rect.ref,
                                )
                            ]
    return []


def _sensed_output_targets(stage, attached) -> set[str]:
    """Return `{stage.dst}` plus any rail 1 hop past a series bead / 0-ohm jumper."""
    targets = {stage.dst}
    for c in attached[stage.dst]:
        if series_model(c) is not None:
            far = other(c, stage.dst)
            if far and far != stage.ground_out and far != stage.src:
                targets.add(far)
    return targets


def _select_stage_fb_nets(part, stage, attached) -> list[str]:
    fb_pins = [p for p in part.pins if p.net and _FB.fullmatch(normalized(p))]
    if len(fb_pins) <= 1:
        return ordered(p.net for p in fb_pins)
    # Match channel index (e.g. LX1 -> FB1, LX2 -> FB2) or polarity (OUT+ -> FB+, OUT- -> FB-).
    if stage.switch:
        sw_pins = [
            p for p in part.pins if p.net == stage.switch and _SWITCH.fullmatch(normalized(p))
        ]
        for sp in sw_pins:
            if ch := _channel(sp):
                ch_fbs = ordered(p.net for p in fb_pins if _channel(p) == ch)
                if len(ch_fbs) == 1:
                    return ch_fbs
    out_pins = [p for p in part.pins if p.net == stage.dst and _OUTPUT.fullmatch(normalized(p))]
    for op in out_pins:
        raw_nm = (op.pin_name or "").strip()
        if raw_nm.endswith("+") or raw_nm.endswith("-"):
            pol = raw_nm[-1]
            pol_fbs = ordered(p.net for p in fb_pins if (p.pin_name or "").strip().endswith(pol))
            if len(pol_fbs) == 1:
                return pol_fbs
    # Disambiguate by checking which FB net's resistor divider connects to
    # stage.dst (or 1-hop post-filter).
    valid_targets = _sensed_output_targets(stage, attached)
    matching_fbs: list[str] = []
    for fb_net in ordered(p.net for p in fb_pins):
        arm_nets = {
            other(c, fb_net) for c in attached[fb_net] if c.kind == "resistor" and other(c, fb_net)
        }
        if stage.ground_out in arm_nets and (arm_nets & valid_targets):
            matching_fbs.append(fb_net)
    return matching_fbs if len(matching_fbs) == 1 else []


def _tps7a47_anyout_voltage(part, stage, attached) -> tuple[float, str, str] | None:
    """Decode TI TPS7A4700/4701 ANY-OUT programmable strap pins (1.4 V base + grounded weights)."""
    if "TPS7A47" not in text(part).upper():
        return None
    weights = {
        "0P1V": 0.1,
        "0P2V": 0.2,
        "0P4V": 0.4,
        "0P8V": 0.8,
        "1P6V": 1.6,
        "3P2V": 3.2,
        "6P4V": 6.4,
        "6P4V1": 6.4,
        "6P4V2": 6.4,
    }
    strap_pins = [p for p in part.pins if normalized(p) in weights]
    if not strap_pins:
        return None
    grounded_straps: list[str] = []
    has_ungrounded_switch = False
    total = 1.4
    for p in strap_pins:
        nm = normalized(p)
        w = weights[nm]
        if not p.net:
            continue
        if p.net == stage.ground_out:
            total += w
            grounded_straps.append(nm)
            continue
        is_strapped_low = False
        for c in attached[p.net]:
            if c.ref == part.ref:
                continue
            if c.kind == "resistor":
                r = resistor(c)
                if r is not None and r <= 10.0 and other(c, p.net) == stage.ground_out:
                    is_strapped_low = True
                    break
            else:
                has_ungrounded_switch = True
        if is_strapped_low:
            total += w
            grounded_straps.append(nm)
    if grounded_straps:
        v_out = round(min(total, 20.5), 4)
        return v_out, "high", f"TPS7A47 ANY-OUT straps ({'+'.join(grounded_straps)} -> {v_out:g} V)"
    if has_ungrounded_switch:
        vin_guess = guess_voltage_from_net_name(stage.src)
        nom = 5.0 if (vin_guess is None or vin_guess >= 5.5) else (3.3 if vin_guess >= 3.8 else 1.4)
        return nom, "low", f"TPS7A47 ANY-OUT DIP-switch configurable (nominal {nom:g} V)"
    return 1.4, "medium", "TPS7A47 ANY-OUT all straps open (1.4 V base)"


def _divider(part, stage, attached):
    fbs = _select_stage_fb_nets(part, stage, attached)
    if len(fbs) != 1:
        return None
    fb = fbs[0]
    valid_targets = _sensed_output_targets(stage, attached)
    if fb in valid_targets or fb == stage.ground_out:
        return None
    # Never choose an arbitrary divider arm among alternative fitted resistors.
    arms = defaultdict(list)
    for c in attached[fb]:
        if c.kind != "resistor":
            continue
        r = resistor(c)
        if not r or r > 100e6:
            return None
        arms[other(c, fb)].append((c.ref, r))
    if stage.ground_out not in arms or len(arms) != 2:
        return None
    sensed_targets = [n for n in arms if n in valid_targets]
    if len(sensed_targets) != 1:
        return None
    sensed_dst = sensed_targets[0]

    def parallel(rows):
        return 1 / sum(1 / r for _, r in rows)

    high, low = arms[sensed_dst], arms[stage.ground_out]
    return parallel(high) / parallel(low), "+".join(x for x, _ in high), "+".join(x for x, _ in low)


def output_voltage(part, stage, attached):
    explicit = voltage(part, "output_voltage")
    chips = _effective_chips()
    chip = _chip(part)
    reg_spec = lookup_part_regulator_spec(part)
    catalog_vfb = (
        float(reg_spec.params["vfb_v"])
        if reg_spec is not None and isinstance(reg_spec.params.get("vfb_v"), (int, float))
        else None
    )
    ref = voltage(part, "feedback_voltage") or (chips[chip][0] if chip else None) or catalog_vfb
    if chip == "LM27762":
        out_pins = [p for p in part.pins if p.net == stage.dst and _OUTPUT.fullmatch(normalized(p))]
        if any((p.pin_name or "").strip().endswith("-") for p in out_pins):
            ref = -1.22
    sensed_targets = _sensed_output_targets(stage, attached)
    peer_nets = set(attached.keys())
    by_name = signed_voltage_from_net_name(stage.dst, peer_nets)
    if by_name is None:
        named_post = [
            signed_voltage_from_net_name(t, peer_nets)
            for t in sorted(sensed_targets - {stage.dst})
            if signed_voltage_from_net_name(t, peer_nets) is not None
        ]
        if len(named_post) == 1:
            by_name = named_post[0]
    desc = text(part)
    fixed_ldo = parse_fixed_ldo_voltage(desc)
    is_neg_stage = bool(
        stage.inverting
        or (reg_spec is not None and reg_spec.topology == "ldo_negative")
        or (fixed_ldo is not None and fixed_ldo < 0.0)
        or (by_name is not None and by_name < 0.0)
    )
    divider = _divider(part, stage, attached)
    if explicit:
        v_exp = -abs(explicit) if is_neg_stage else explicit
        return v_exp, "high", "output_voltage field"
    if not by_name and (anyout := _tps7a47_anyout_voltage(part, stage, attached)):
        return anyout
    if ref and divider:
        ratio, high, low = divider
        fb_pin_names = {normalized(p) for p in part.pins if p.net and _FB.fullmatch(normalized(p))}
        is_adj_vout_ref = bool(
            stage.kind == "ldo"
            and (
                (reg_spec is not None and reg_spec.entry_id in {"ldo_lm317", "ldo_lm337"})
                or (
                    re.search(r"LM317|LM337|1117", desc, re.I)
                    and bool(fb_pin_names & {"ADJ", "ADJUST"})
                )
            )
        )
        is_inv_buck_boost = (
            stage.kind == "buck_boost"
            and ref > 0
            and (
                stage.inverting
                or (by_name is not None and by_name < 0)
                or stage.dst.strip().startswith("-")
            )
        )
        label = chip or (reg_spec.canonical_name if reg_spec else "field")
        if is_inv_buck_boost:
            # Inverting buck-boost: divider top arm goes to GND, bottom arm goes to -VOUT.
            inv_ratio = 1.0 / ratio if ratio > 0 else 0.0
            value = round(-ref * (1 + inv_ratio), 8)
            note = f"Inverting FB: -{label} {ref:g} V * (1 + {low}/{high}) = {value:g} V"
        elif is_adj_vout_ref:
            # 3-terminal ADJ LDO (LM317/LM337/1117-ADJ): Vref across OUT-ADJ -> Vref*(1+Rgnd/Rout).
            inv_ratio = 1.0 / ratio if ratio > 0 else 0.0
            value = round(ref * (1 + inv_ratio), 8)
            note = f"ADJ: {label} {ref:g} V * (1 + {low}/{high}) = {value:g} V"
        else:
            value = round(ref * (1 + ratio), 8)
            note = f"FB: {label} {ref:g} V * (1 + {high}/{low}) = {value:g} V"
        if 0.1 <= abs(value) <= 500:
            if by_name and abs(value - by_name) > abs(by_name) * 0.07:
                return value, "low", f"{note}; conflicting net label {by_name:g} V"
            return value, "high", note
    if stage.kind == "isolated" and (iso := parse_isolated_module_voltages(desc)):
        return iso[1], "medium", f"isolated module code ({iso[0]:g}V -> {iso[1]:g}V)"
    if fixed_ldo is not None:
        return fixed_ldo, "medium", "fixed-output part suffix"
    if reg_spec is not None and isinstance(reg_spec.params.get("vout_v"), (int, float)):
        v_cat = float(reg_spec.params["vout_v"])
        if 0.1 <= abs(v_cat) <= 500:
            v_cat = -abs(v_cat) if is_neg_stage else v_cat
            return (
                v_cat,
                reg_spec.confidence,
                f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): fixed Vout={v_cat:g} V",
            )
    if by_name:
        v_out = -abs(by_name) if is_neg_stage else by_name
        return v_out, "medium", "output rail label"
    if not is_neg_stage and (prior := supply_voltage_prior(stage.dst)):
        return prior, "low", f"Supply voltage prior for {stage.dst}, verify operating point"
    if divider:
        return None, "low", "unknown feedback reference; check divider"
    return None, "low", "missing VOUT or unambiguous feedback divider"


def converter_catalog_details(part) -> dict[str, Any]:
    """Return datasheet-verified electrical details and provenance for a power converter/switch."""
    chips = _effective_chips()
    chip = _chip(part)
    reg_spec = lookup_part_regulator_spec(part)
    params = reg_spec.params if reg_spec is not None else {}

    out: dict[str, Any] = {
        "spec": reg_spec,
        "chip": chip,
        "is_negative": bool(reg_spec and reg_spec.topology == "ldo_negative"),
        "is_async_buck": bool(
            (chip and chip in _effective_async_buck_chips())
            or (reg_spec and reg_spec.topology == "buck_async")
        ),
    }

    # Switching frequency
    freq_attr = quantity(part.device.get("switching_frequency", ""), "Hz", bare=True)
    if freq_attr and 100 <= freq_attr <= 1e9:
        out["fsw_hz"] = float(freq_attr)
        out["fsw_provenance"] = make_provenance(
            float(freq_attr),
            "board_attribute",
            "high",
            f"Board switching_frequency field ({freq_attr / 1e3:g} kHz)",
        )
    elif params.get("fsw_khz") is not None:
        raw_fsw = params["fsw_khz"]
        if isinstance(raw_fsw, (int, float)):
            fsw = float(raw_fsw) * 1e3
            out["fsw_hz"] = fsw
            out["fsw_provenance"] = reg_spec.provenance(
                "fsw_khz",
                value=fsw,
                basis=(
                    f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): "
                    f"f_sw={float(raw_fsw):g} kHz"
                ),
            )
        elif isinstance(raw_fsw, (list, tuple)) and len(raw_fsw) == 2:
            lo_khz, hi_khz = float(raw_fsw[0]), float(raw_fsw[1])
            nom_khz = round(min(max(500.0, lo_khz), hi_khz), 1)
            fsw = nom_khz * 1e3
            out["fsw_hz"] = fsw
            out["fsw_provenance"] = make_provenance(
                fsw,
                "power_tree_derived",
                "low",
                f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): programmable f_sw="
                f"{lo_khz:g}~{hi_khz:g} kHz (nominal {nom_khz:g} kHz; verify RT resistor)",
            )
        else:
            out["fsw_hz"] = 500e3
            out["fsw_provenance"] = make_provenance(
                500e3,
                "heuristic_default",
                "low",
                "Default switching frequency (500 kHz); verify datasheet / RT resistor",
            )
    elif chip and chips[chip][1]:
        fsw = float(chips[chip][1])
        out["fsw_hz"] = fsw
        out["fsw_provenance"] = make_provenance(
            fsw,
            "datasheet_catalog",
            "high",
            f"{chip}: nominal f_sw={fsw / 1e3:g} kHz",
        )
    else:
        out["fsw_hz"] = 500e3
        out["fsw_provenance"] = make_provenance(
            500e3,
            "heuristic_default",
            "low",
            "Default switching frequency (500 kHz); verify datasheet / RT resistor",
        )

    # Efficiency (explicit field only; catalog omits fabricated fixed efficiency unless verified)
    eff_attr = quantity(part.device.get("efficiency", ""), "%", bare=True)
    if eff_attr and 0 < eff_attr <= 1 and "%" not in str(part.device.get("efficiency", "")):
        eff_attr *= 100
    if eff_attr and 0 < eff_attr <= 100:
        out["efficiency_pct"] = float(eff_attr)
        out["efficiency_provenance"] = make_provenance(
            float(eff_attr),
            "board_attribute",
            "high",
            f"Board efficiency field ({eff_attr:g}%)",
        )
    elif params.get("efficiency_pct") is not None:
        eff_cat = float(params["efficiency_pct"])
        out["efficiency_pct"] = eff_cat
        out["efficiency_provenance"] = reg_spec.provenance("efficiency_pct", value=eff_cat)

    if reg_spec is not None:
        if params.get("dropout_v") is not None:
            dv = float(params["dropout_v"])
            out["dropout_v"] = dv
            out["dropout_provenance"] = reg_spec.provenance(
                "dropout_v",
                value=dv,
                basis=f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): dropout={dv:g} V",
            )
        vin_range = params.get("vin_range_v")
        if isinstance(vin_range, (list, tuple)) and len(vin_range) == 2:
            lo, hi = float(vin_range[0]), float(vin_range[1])
            if lo < hi:
                out["input_range_v"] = [lo, hi]
                out["input_range_provenance"] = reg_spec.provenance(
                    "vin_range_v",
                    value=[lo, hi],
                    basis=(
                        f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): Vin={lo:g}~{hi:g} V"
                    ),
                )
        if params.get("iq_operating_a") is not None:
            iq_val = float(params["iq_operating_a"])
            out["quiescent_current_a"] = iq_val
            out["iq_provenance"] = reg_spec.provenance(
                "iq_operating_a",
                value=iq_val,
                basis=(
                    f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): Iq={iq_val * 1e3:g} mA"
                ),
            )
        if params.get("vtol_pct") is not None:
            vtol = float(params["vtol_pct"])
            acc_str = f"{vtol:g}%"
            out["dc_accuracy_pct_or_v"] = acc_str
            out["dc_accuracy_provenance"] = reg_spec.provenance(
                "vtol_pct",
                value=acc_str,
                basis=(
                    f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): "
                    f"output accuracy ±{vtol:g}%"
                ),
            )
        if params.get("iout_max_a") is not None:
            imax = float(params["iout_max_a"])
            out["iout_max_a"] = imax
            out["iout_max_provenance"] = reg_spec.provenance(
                "iout_max_a",
                value=imax,
                basis=(
                    f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): Iout_max={imax:g} A"
                ),
            )
        if params.get("rds_on_mohm") is not None:
            rds = float(params["rds_on_mohm"]) * 1e-3
            out["rds_on_ohm"] = rds
            out["rds_on_provenance"] = reg_spec.provenance(
                "rds_on_mohm",
                value=rds,
                basis=(
                    f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): "
                    f"Rds(on)={float(params['rds_on_mohm']):g} mOhm"
                ),
            )
        if params.get("noise_uv_rms") is not None:
            out["noise_uv_rms"] = float(params["noise_uv_rms"])
        if params.get("psrr_db") is not None:
            out["psrr_db"] = float(params["psrr_db"])
        if params.get("tr_ns") is not None:
            out["tr_ns"] = float(params["tr_ns"])
            out["tr_provenance"] = reg_spec.provenance("tr_ns", value=float(params["tr_ns"]))
        if params.get("loop_bandwidth_hz") is not None:
            bw = float(params["loop_bandwidth_hz"])
            out["loop_bandwidth_hz"] = bw
            out["loop_bandwidth_provenance"] = reg_spec.provenance("loop_bandwidth_hz", value=bw)
    return out


def converter_defaults(part):
    details = converter_catalog_details(part)
    return details.get("efficiency_pct"), details["fsw_hz"]

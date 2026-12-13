"""Resolve physical pin connectivity and component roles before graph traversal."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace

from .device_fields import device_attributes
from .ir import BoardGeometry, Component
from .net_classification import is_ground_like_net, is_power_or_supply_net, is_unassigned_net_name
from .pinout import PinRecord, ProjectPinNetlist, is_auto_named_net, natural_sort_key

PASSIVES = {
    "R": "resistor",
    "RN": "resistor",
    "RA": "resistor",
    "RP": "resistor",
    "C": "capacitor",
    "L": "inductor_bead",
    "FB": "inductor_bead",
    "F": "fuse",
    "FU": "fuse",
    "PTC": "fuse",
    "D": "diode_esd",
    "TVS": "diode_esd",
    "ESD": "diode_esd",
    "ZD": "diode_esd",
    "CM": "cm_choke",
    "CMC": "cm_choke",
    "TP": "test_point",
}
ROLES = {
    "connector": "外部接口",
    "power_converter": "电源转换",
    "power_switch": "电源开关",
    "clock_source": "时钟源",
    "mcu_soc": "主控 / 逻辑",
    "transceiver_ic": "接口芯片",
    "active_discrete": "分立器件",
    "passive_hub": "连接节点",
}
SUPPLY_INPUT = re.compile(r"(?:P?VIN|IN|VLDOIN|VCCIN|VINPUT|VI)\d*$", re.I)
SUPPLY_OUTPUT = re.compile(r"(?:V?OUT|VOUTPUT|\+?VO|REFOUT|SW|LX|PHASE)\d*$", re.I)
SWITCHING = re.compile(r"(?:SW|LX|PHASE)\d*$", re.I)
_CLOCK = re.compile(
    r"(?:OSC(?:\d+)?(?:_?(?:IN|OUT)|\d*)|XTAL|XIN|XOUT|HSE|LSE|"
    r"(?:^|[_/])(?:REF|SYS|M|B|LR|PIX|EXT)?CLK|CLOCK)",
    re.I,
)
_BUS = re.compile(
    r"(USB|USART|UART|SPI|I2C|(?<![A-Z])CAN|ETH|GMAC|RGMII|RMII|MIPI|SDIO|I2S|HDMI|TMDS|"
    r"DDR|PCIE|JTAG|SWD|SWCLK|SDMMC|LVDS|QSPI)(\d*)",
    re.I,
)
_USB_LANE = re.compile(r"(?:^|[_./-])(?:HS|U)?D_?(?:[+\-PMN]|PLUS|MINUS)\d*(?:$|[_./-])", re.I)
_DISPLAYPORT = re.compile(r"(?:^|[_./-])(?:E?DP)\d*_(?:AUX|TX|RX|HPD|LANE)", re.I)
_SUPER_SPEED = re.compile(r"(?:^|[_./-])(?:SS[TR]X|SBU)\d*", re.I)


def ordered(values: Iterable[str]) -> tuple[str, ...]:
    # Natural sort alone ties e.g. R1 and R01. Never let set hash order break ties.
    return tuple(sorted(set(values), key=lambda v: (natural_sort_key(v), v)))


def _clean(*values: str) -> str:
    return next(
        (
            v
            for v in values
            if v
            and not v.startswith(("=", "{"))
            and not re.fullmatch(r"[a-fA-F0-9]{16}(?:[a-fA-F0-9]{16})?(?:\.\d+)?", v)
        ),
        "",
    )


@dataclass(frozen=True, slots=True)
class Part:
    ref: str
    kind: str
    pins: tuple[PinRecord, ...]
    symbol: str
    value: str
    footprint: str
    placement: Component | None
    model: str
    device: dict[str, str]

    @property
    def converter(self) -> bool:
        return self.kind in ("power_converter", "power_switch")

    def channels(self) -> Iterator[tuple[str, str]]:
        """Pair physical pins *before* discarding NCs. A choke has opposing windings."""
        if len(self.pins) == 2:
            pairs = [self.pins]
        elif self.kind in ("resistor", "cm_choke", "inductor_bead"):
            if self.kind == "resistor" and not re.search("ISOLATED|OPPOSITE", self.symbol, re.I):
                pairs = zip(self.pins[::2], self.pins[1::2], strict=False)
            else:
                half = len(self.pins) // 2
                pairs = zip(self.pins[:half], reversed(self.pins[-half:]), strict=False)
        else:
            return
        for a, b in pairs:
            if a.net and b.net and a.net != b.net:
                yield a.net, b.net


def _role(ref: str, pins: tuple[PinRecord, ...], description: str) -> str:
    prefix = re.split(r"\d", ref.upper(), maxsplit=1)[0]
    if len(pins) == 1 or re.search("测试点|TEST[ _-]?POINT", description):
        return "test_point"
    if re.search(r"USBLC|RCLAMP|TVS|ESD\d|ESD[ _-]|静电保护|静电防护", description):
        return "diode_esd"
    if prefix in PASSIVES:
        return PASSIVES[prefix]
    if prefix in {
        "H",
        "J",
        "CN",
        "CON",
        "USB",
        "P",
        "FPC",
        "BAT",
        "BT",
        "DC",
        "RJ",
        "HDMI",
        "PWR",
    } or re.search(r"(?:^|[ :])(?:CONN|USB|HDMI|RJ45|FPC|HDR|TYPE-C|PZ254)[-_ ]", description):
        return "connector"
    if prefix in {"X", "Y", "OSC", "XTAL"} or re.search(
        "CRYSTAL|振荡器|晶振|CLOCK GENERATOR", description
    ):
        return "clock_source"
    names = {p.pin_name.upper() for p in pins}
    if (
        prefix in {"LDO", "VR", "REG", "PMIC"}
        or (
            any(SUPPLY_INPUT.fullmatch(n) for n in names)
            and any(SUPPLY_OUTPUT.fullmatch(n) for n in names)
            and (
                {"VIN", "PVIN", "VLDOIN", "FB", "LX", "SW"} & names
                or any(
                    is_power_or_supply_net(p.net) and SUPPLY_OUTPUT.fullmatch(p.pin_name)
                    for p in pins
                )
            )
        )
        or re.search(r"\b(?:LDO|BUCK|BOOST|PMIC|AMS1117|LM78\d+)", description)
    ):
        return "power_switch" if {"ST", "OC", "FAULT", "FLAG"} & names else "power_converter"
    if prefix in {"Q", "LED", "SW", "K", "KEY", "BZ", "S"}:
        return "active_discrete"
    if len(pins) >= 32 or re.search(r"MCU|STM32|GD32|FPGA|ESP32|SOC\b", description):
        return "mcu_soc"
    if prefix in {"U", "IC", "OP", "A"} or len(pins) >= 4:
        return "transceiver_ic"
    return "passive_hub"


def fuse_parts(pinout: ProjectPinNetlist, board: BoardGeometry | None) -> dict[str, Part]:
    components = {c.designator: c for c in pinout.components}
    physical = {c.refdes: c for c in board.components} if board else {}
    pads = defaultdict(dict)
    if board:
        for pad in board.pads:
            if pad.refdes and pad.pin and (pad.net or pad.pin not in pads[pad.refdes]):
                pads[pad.refdes][pad.pin] = pad.net
    parts = {}
    for ref in ordered(components.keys() | pads.keys()):
        sch = components.get(ref)
        pcb = physical.get(ref)
        original = sch.pins if sch else ()
        if (
            not pcb
            and ref not in pads
            and (
                is_ground_like_net(ref)
                or is_power_or_supply_net(ref)
                or (board and original and all(p.pin_name.lower() == "pin1" for p in original))
            )
        ):
            continue
        footprint = _clean(
            pcb.footprint_name if pcb else "",
            sch.footprint if sch else "",
            pcb.footprint if pcb else "",
        )
        symbol = _clean(sch.symbol if sch else "")
        device = sch.device if sch else {}
        properties = device_attributes(pcb.attributes) if pcb else {}
        if any(
            device.get(k) and properties.get(k) and device[k] != properties[k]
            for k in ("supplier_part", "model")
        ):
            device = {}
        device = {**device, **properties}
        raw_value = _clean(pcb.value if pcb else "", sch.value if sch else "")
        model = _clean(device.get("model"), device.get("title"), symbol, raw_value)
        if not device.get("model"):
            model = re.sub(r"_C\d+(?:_\d+)?$|\.1$", "", model, flags=re.I)
        value = _clean(raw_value, device.get("value"), model, device.get("package"), footprint)
        by_number = {p.pin_number: p for p in original}
        mapped = set()
        same_nets = {p.net for p in original if p.net} == set(filter(None, pads[ref].values()))
        for number, pin in list(by_number.items()):
            # Merged Type-C pads can be exported as A4B9 or as two physical pads.
            split = re.findall(r"[A-Za-z]+\d+", number)
            keys = split if len(split) > 1 and number not in pads[ref] else [number]
            candidates = ordered(pads[ref][key] for key in keys if pads[ref].get(key))
            net = pin.net
            if len(candidates) == 1:
                mapped.update(keys)
                # A live, explicitly named host signal may be newer than the layout.
                if (
                    pinout.source_kind != "jlc_eda_netlist"
                    or same_nets
                    or not net
                    or is_auto_named_net(net)
                    or is_ground_like_net(candidates[0])
                ):
                    net = candidates[0]
            if is_unassigned_net_name(net) or pin.no_connect:
                net = ""
            by_number[number] = replace(
                pin,
                net=net,
                pin_name=pcb.pin_functions.get(number) or pin.pin_name if pcb else pin.pin_name,
                electrical_type=(
                    pcb.pin_types.get(number) or pin.electrical_type if pcb else pin.electrical_type
                ),
            )
        for number, net in pads[ref].items():
            if number not in by_number and number not in mapped:
                by_number[number] = PinRecord(
                    ref,
                    number,
                    net="" if is_unassigned_net_name(net) else net,
                    pin_name=pcb.pin_functions.get(number, "") if pcb else "",
                    electrical_type=pcb.pin_types.get(number, "unspecified")
                    if pcb
                    else "unspecified",
                )
        pins = tuple(by_number[n] for n in ordered(by_number))
        kind = _role(ref, pins, f"{symbol} {value} {model} {footprint}".upper())
        if kind in {"mcu_soc", "transceiver_ic", "power_converter", "power_switch"} and model:
            value = model
        parts[ref] = Part(ref, kind, pins, symbol or model, value, footprint, pcb, model, device)
    return parts


def named_bus(*names: str) -> str:
    """Prefer an explicit protocol on either end over generic TX/RX pin names."""
    for name in names:
        text = name.upper()
        if _DISPLAYPORT.search(text):
            return "DisplayPort"
        if match := _BUS.search(text):
            prefix, channel = match.groups()
            return {"USART": "UART", "TMDS": "HDMI", "SWCLK": "SWD"}.get(prefix, prefix) + channel
    return ""


def bus_group(net: str, name: str, mates: dict[str, str]) -> str:
    if group := named_bus(net, name):
        return group
    for text in (net.upper(), name.upper()):
        if _USB_LANE.search(text):
            return "USB"
        if re.search(r"\b(?:MOSI|MISO|SCK)\b|_(?:MOSI|MISO|SCK)$", text):
            return "SPI"
        if re.fullmatch(r"S[DC][AL]\d*", text):
            return "I2C"
        if re.fullmatch(r"[TR]XD?\d*", text):
            return "UART"
    if net in mates:
        return "DIFF:" + re.sub(r"(_(?:D?[PNM]|POS|NEG|H|L)|[+-]|D[PM]|[PN])$", "", net, flags=re.I)
    return ""


def signal_groups(label: str, nets: tuple[str, ...], mates: dict[str, str]) -> tuple[str, ...]:
    """Filter keys for complete data connections, independent of the bounded path list."""
    if label.startswith("DIFF:"):
        return ("差分对",)
    if label == "GPIO":
        return (label,)
    family = re.sub(r"\d+$", "", label)
    if label in {"USB SS", "USB-C SBU"}:
        return ("USB", label)
    keys = [family] if family == "DisplayPort" or _BUS.fullmatch(label) else []
    if keys and family != label:
        keys.append(label)
    if family == "USB" and any(_USB_LANE.search(net) for net in nets):
        keys.append("D+/D-")
    if any(mates.get(net) in nets for net in nets):
        keys.append("差分对")
    return tuple(keys) or ("其他信号",)


def signal_bus(a: str, b: str, left: str, right: str) -> str:
    """Keep USB 2 lanes separate from Type-C sidebands and SuperSpeed lanes."""
    explicit = named_bus(a, b)
    if (not explicit or explicit.startswith("USB")) and (
        _SUPER_SPEED.search(a) or _SUPER_SPEED.search(b)
    ):
        return "USB-C SBU" if "SBU" in (a + b).upper() else "USB SS"
    if explicit:
        return explicit
    if _USB_LANE.search(a) or _USB_LANE.search(b):
        return "USB"
    return left or right


def clock_signal(net: str, name: str) -> bool:
    return bool(
        _CLOCK.search(net)
        or re.fullmatch(r"(?:REF|SYS|M)?CLK_?(?:IN|OUT)\d*", name, re.I)
        or (is_auto_named_net(net) and _CLOCK.search(name))
    )


def signal_direction(part: Part, pin: PinRecord) -> str:
    name = pin.pin_name.upper()
    if part.kind == "clock_source":
        return "output"
    if part.kind == "connector":
        return "bidirectional"
    if re.search(r"(?:OUT(?:PUT)?|TXD?|OPO[PN]|VO|MOSI|SCLK|SCK)\d*$", name):
        return "output"
    if re.search(r"(?:IN(?:PUT)?|RXD?|OPI[PN]|CAT|MISO)\d*$", name):
        return "input"
    if re.fullmatch(r"(?:UD[+-]|D[PNM]\d*|SDA|SCL|P[A-Z]\d+.*|IO\w+)", name):
        return "bidirectional"
    if pin.electrical_type in {"output", "open_collector", "open_emitter"}:
        return "output"
    # V3 symbol libraries often default every single pin to 'input'.
    if pin.electrical_type == "input" and not all(p.electrical_type == "input" for p in part.pins):
        return "input"
    return "passive" if pin.electrical_type == "passive" else "bidirectional"


# Short functional names are separate from electrical graph roles and ordering codes.
# The JLCPCB Part Class attribute is an assembly tier, not a device function.
_FUNCTIONS = (
    (r"USB.{0,10}(?:转串口|转UART|UART|SERIAL)|CH34[01]|CP210\d|FT232", "USB 转串口"),
    (r"USB.{0,12}隔离|CH31[57]|ADUM316", "USB 隔离控制"),
    (r"USB.{0,8}(?:集线器|HUB)", "USB 集线器"),
    (r"光耦|光电耦合|OPTOCOUPLER|6N13[567]|PC817", "光耦"),
    (r"数字隔离|DIGITAL ISOLATOR", "数字隔离器"),
    (r"理想二极管|IDEAL DIODE", "理想二极管"),
    (r"隔离.{0,15}(?:电源|DC/DC)|ISOLATED DC", "隔离电源"),
    (r"升降压|BUCK.BOOST", "升降压转换器"),
    (r"降压|BUCK|STEP.DOWN", "降压转换器"),
    (r"升压|BOOST|STEP.UP", "升压转换器"),
    (r"线性稳压|低压差|LDO", "LDO 稳压器"),
    (r"DDR.{0,4}终端|TPS51200", "DDR 终端稳压器"),
    (r"电源管理芯片|PMIC|RK80[5689]", "电源管理"),
    (r"FPGA|可编程门阵列|\bGW[125]\w*-|XC[67][ASZK]", "FPGA"),
    (r"SDRAM|LPDDR|DDR[2345]|MT4[01][A-Z]", "DDR 存储器"),
    (r"EEPROM|AT24C", "EEPROM"),
    (r"微控制器|单片机|CORTEX.M|MCU|(?:GD|STM|ESP|CH)32|ATMEGA", "微控制器"),
    (r"FLASH|闪存|W25[QN]|GD25[QL]", "闪存"),
    (r"应用处理器|微处理器|\bSOC\b|RK35\d\d", "SoC 处理器"),
    (r"以太网|ETHERNET|RTL82\d", "以太网接口"),
    (r"CAN.{0,4}(?:收发|TRANSCEIVER)", "CAN 收发器"),
    (r"RS.?485|MAX485", "RS-485 收发器"),
    (r"运算放大器|OP.AMP", "运算放大器"),
    (r"电平转换|LEVEL SHIFT", "电平转换"),
    (r"音频编解码|AUDIO CODEC", "音频编解码"),
    (r"充电管理|BATTERY CHARGER", "充电管理"),
)


def device_category(part: Part) -> tuple[str, str]:
    """Return a concise category and its evidence, keeping inferred labels explicit."""
    info = part.device
    identity = " ".join((part.model, part.footprint, info.get("part_name", ""))).upper()
    if part.kind == "connector":
        for token, label in [
            (r"TYPE.?C|USB.C", "USB-C 接口"),
            (r"TYPE.?A|USB.A", "USB-A 接口"),
            ("HDMI", "HDMI 接口"),
            ("RJ45", "网口"),
            ("FPC", "FPC 接口"),
            ("HDR-F|排母", "排母"),
            ("HDR|PZ254|排针", "排针"),
        ]:
            if re.search(token, identity):
                return label, "attributes"
    if part.kind == "clock_source":
        active = any(p.pin_name.upper() in {"VDD", "VCC", "OUTPUT"} for p in part.pins)
        return ("有源晶振" if active else "晶振"), "pinout"
    if part.kind == "active_discrete":
        if part.ref.upper().startswith("LED"):
            return "指示灯", "pinout"
        if part.ref.upper().startswith(("SW", "KEY")):
            return "开关 / 按键", "pinout"
    if part.kind in {"power_converter", "power_switch", "mcu_soc", "transceiver_ic"}:
        for key, text in [
            ("catalog", info.get("category", "")),
            ("attributes", info.get("part_name", "")),
            ("model", part.model),
            ("attributes", info.get("description", "")),
        ]:
            if not text:
                continue
            for pattern, label in _FUNCTIONS:
                if re.search(pattern, text, re.I):
                    return label, key
            if key == "catalog" and len(text) <= 16 and text not in {"其他", "其它", "IC"}:
                return text, key
        names = {p.pin_name.upper() for p in part.pins}
        if {"AN", "CAT", "VO"} <= names:
            return "光耦", "pinout"
        if part.ref.upper().startswith("LDO"):
            return "LDO 稳压器", "pinout"
        if {"LX", "SW"} & names and part.converter:
            return "开关稳压器", "pinout"
    if info.get("category") and len(info["category"]) <= 16:
        return info["category"], "catalog"
    return ROLES[part.kind], "role"

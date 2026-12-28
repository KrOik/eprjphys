"""Resolve physical pin connectivity and component roles before graph traversal."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace

from .component_catalog import ComponentSpecMatch, match_component_spec
from .device_fields import device_attributes
from .device_fields import display_field as _clean
from .ir import BoardGeometry, Component
from .net_classification import is_ground_like_net, is_power_or_supply_net, is_unassigned_net_name
from .ota_registry import get_ota_compiled, get_ota_domain
from .pinout import PinRecord, ProjectPinNetlist, is_auto_named_net, natural_sort_key

PASSIVES = {
    "R": "resistor",
    "RN": "resistor",
    "RA": "resistor",
    "RP": "resistor",
    "NTC": "resistor",
    "RT": "resistor",
    "C": "capacitor",
    "CX": "capacitor",
    "L": "inductor_bead",
    "FB": "inductor_bead",
    "BL": "inductor_bead",
    "F": "fuse",
    "FU": "fuse",
    "FH": "fuse",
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
SUPPLY_INPUT = re.compile(r"(?:P?V_?IN|IN|VLDOIN|VCCIN|VINPUT|VI)_?\d*$", re.I)
SUPPLY_OUTPUT = re.compile(
    r"(?:V?_?OUT|VOUTPUT|\+?VO|REFOUT|SW|LX[A-D]?|PHASE|[ABCDNP]?LDO(?:OUT)?|BUCK\d+_SW)(?:_?\d+)?(?:_\d+)?$",
    re.I,
)
SWITCHING = re.compile(r"(?:SW|LX[A-D]?|PHASE|BUCK\d+_SW)(?:_?\d+)?(?:_\d+)?$", re.I)
_LED = re.compile(
    r"(?<![A-Z])LED[-_]?(?:SMD|TH|0[2468]0[1235]|1206)|WS2812|NCD0[68]0[35]|XL-1[06]\d\d",
    re.I,
)
_LED_PREFIXES = {"LED", "LEDPWR", "LEDSTATUS"}
_CLOCK = re.compile(
    r"(?:OSC(?:\d+)?(?:_?(?:IN|OUT)|\d*)|XTAL|XIN|XOUT|HSE|LSE|"
    r"(?:^|[_/-])(?:REF|SYS|M|B|LR|PIX|EXT)?CLK(?!REQ)|CLOCK)",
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
_CONTROL_NET = re.compile(
    r"(?:^|[_./-])(?:EN(?:ABLE)?|PWREN|PWR_EN|CTRL|CTL|PG(?:OOD)?|N?RSTN?|RESETN?|"
    r"CLKREQN?|DRVVBUS|VBUS(?:DET|_DET|_SENSE)|IRQ|INT|FAULT|ON|OFF|PWM)\d*#?(?=$|[_./-])"
    r"|(?:^|[_./-])(?:SAR)?ADC\d*(?:[_./-]|$)|(?:^|[_./-]|P\d+)LED(?:\d+|[_./-]|$)",
    re.I,
)
_GPIO_MUX = re.compile(r"^(?:P[A-Z]\d+|P\d+[.]\d+|GPIO\d+|IO\d+)\D", re.I)
_UART_LANE = re.compile(r"(?:^[TR]XD?\d*|(?:^|[_./-])U[TR]XD?\d*)$", re.I)
_I2C_LANE = re.compile(r"(?:^|[_./-])(?:IIC|TWI)(\d*)[_-](?:SDA|SCL|SCK)$", re.I)
_SD_LANE = re.compile(r"(?:^|[_./-])SDC?(\d*)[_-](?:CLK|CMD|D(?:AT)?[0-7])$", re.I)


def ordered(values: Iterable[str]) -> tuple[str, ...]:
    # Natural sort alone ties e.g. R1 and R01. Never let set hash order break ties.
    return tuple(sorted(set(values), key=lambda v: (natural_sort_key(v), v)))


_INDUCTOR_PACKAGE = re.compile(
    r"(?<![A-Z0-9])(?:IND[-_]?SMD|PWR[-_]IND|L[-_]SMD|MHCHL|FTC2520|GPSR|"
    r"WPN\d+|XAL\d+|XFL\d+|CDRH|SWPA|BLM1[58]|BLM21|L_?0[468]0[235]\b|L1206\b)",
    re.I,
)
_INDUCTANCE = re.compile(r"\s*\d+(?:\.\d+)?\s*[nuµμm]H\s*", re.I)
_SHIELD = re.compile(r"(?:SHIELD|SHLD|SH|CASE|NC)_?\d*", re.I)


def inductor_terminals(pins: tuple[PinRecord, ...]) -> tuple[PinRecord, ...]:
    """Allow explicit shield/NC lands, never collapse arbitrary IC pins by net."""
    return tuple(
        p for p in pins if not p.no_connect and not _SHIELD.fullmatch(p.pin_name.strip())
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
        terminals = inductor_terminals(self.pins) if self.kind == "inductor_bead" else self.pins
        if len(terminals) == 2:
            pairs = [terminals]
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


_MECHANICAL_RE = re.compile(
    r"铜柱|散热器|散热片|定位孔|安装孔|螺丝|螺柱|"
    r"\b(?:STANDOFF|MOUNT(?:ING)?(?:_?HOLE)?|FIDUCIAL|HEATSINK|HEAT_?SINK|SPACER|SCREW)\b|"
    r"(?:^|[ _-])M[2-6]\s*[*×xX]\s*\d",
    re.I,
)
_CONNECTOR_PREFIXES = {
    "H",
    "J",
    "CN",
    "CNT",
    "CON",
    "USB",
    "USBC",
    "P",
    "FPC",
    "BAT",
    "BT",
    "DC",
    "RJ",
    "HDMI",
    "PWR",
    "CARD",
    "TF",
    "AUDIO",
    "JK",
    "RF",
    "LCD",
    "IPSLCD",
    "OLED",
    "ANT",
}
_CONNECTOR_RE = re.compile(
    r"(?:^|[ :])(?:CONN|USB|HDMI|RJ45|FPC|HDR|TYPE-?C|PZ254)[-_ ]|"
    r"TF-?PUSH|TF-?SMD|SIM-?SMD|PJ-?393|PJ-?327|AUDIO-?SMD|"
    r"DC-?005|DC-?044|DC-?IN-(?:TH|SMD)|KH-?BNC|\bBNC\d*|IPEX|U\.FL-?R-?SMT|"
    r"WAFER|TFT|OLED|ANT-?SMD|PCI-?SMD|KH-?TYPE-?C",
    re.I,
)
_DISCRETE_PREFIXES = {
    "Q",
    "M",
    "LED",
    "LEDPWR",
    "LEDSTATUS",
    "SW",
    "K",
    "KEY",
    "BZ",
    "BUZZER",
    "MIC",
    "S",
}
_POWER_SWITCH_RE = re.compile(
    r"\b(?:MT9700|SY6280|LPW520\d|TPS255\d|SGM255\d|SGM259\d)",
    re.I,
)


def designator_prefix(ref: str) -> str:
    """Return normalized alphabetic designator prefix, stripping trailing '?' and digits."""
    head = re.split(r"[\d?]", ref.strip().upper(), maxsplit=1)[0]
    return head.rstrip("_ -?")


def is_mechanical_part(ref: str, description: str) -> bool:
    """Detect standoffs, heatsinks, fiducials, and unannotated mounting pads."""
    prefix = designator_prefix(ref)
    if prefix in {"FID", "MH", "MOUNT", "HOLE", "STANDOFF", "HS", "MECH"}:
        return True
    if prefix == "PAD" and not re.search(r"CONN|HDR|USB|UART|SPI|I2C", description):
        return True
    return bool(_MECHANICAL_RE.search(description))


def _passive_or_discrete_from_features(
    pins: tuple[PinRecord, ...], description: str, *, has_inductance: bool = False
) -> str | None:
    """Identify passives/discretes by footprint or part features before IC fallbacks."""
    if re.search(r"\bNFM\d{2}[A-Z]{2}|三端滤波电容|穿心电容|FEEDTHROUGH CAP", description):
        return "capacitor"
    n = len(pins)
    if (
        has_inductance
        or _INDUCTOR_PACKAGE.search(description)
        or _INDUCTANCE.fullmatch(description)
    ) and len(inductor_terminals(pins)) == 2:
        return "inductor_bead"
    if n <= 4:
        if re.search(r"CAP-?TH|CAP-?SMD|\bC0[2468]0[1235]\b", description):
            return "capacitor"
        if re.search(r"FUSE-?(?:SMD|TH)|\bF(?:1206|1812|0805|0603)\b", description):
            return "fuse"
        if re.search(r"SMAJ|SMBJ|SMFJ|BAT54|PSUR\d|SM712", description):
            return "diode_esd"
    if n <= 2 and re.search(r"\bR0[2468]0[1235]\b|\bR1206\b", description):
        return "resistor"
    if n <= 8:
        if _LED.search(description):
            return "active_discrete"
        if re.search(
            r"SW-?(?:SMD|TH)|KEY-?(?:SMD|TH)|MIC-?(?:SMD|TH)|BUZ-?(?:SMD|TH)", description
        ):
            return "active_discrete"
    return None


def _role_from_catalog(
    spec: ComponentSpecMatch, ref: str, pins: tuple[PinRecord, ...]
) -> str | None:
    """Map a datasheet-verified catalog match to a valid topology electrical role."""
    cat = spec.category
    topo = (spec.topology or "").lower()
    if cat == "ldo":
        return "power_converter"
    if cat == "power_regulator":
        return "power_converter"
    if cat == "load_switch":
        return "power_switch"
    if cat == "charger_pmic":
        if topo == "bms_protection":
            return "transceiver_ic"
        return "power_converter"
    if cat == "usb_pd":
        return "power_converter" if "source" in spec.roles else "transceiver_ic"
    if cat == "mcu_soc" or cat == "fpga":
        return "mcu_soc"
    if cat == "rf_wireless":
        return "mcu_soc" if spec.entry_id.startswith("mcu_") else "transceiver_ic"
    if cat == "clock_osc":
        return "clock_source"
    if cat == "esd_tvs":
        return "fuse" if spec.entry_id.startswith("fuse_") else "diode_esd"
    if cat == "passive_inductor":
        # Guard PoE/Ethernet magnetics (e.g. G4812S) from DC/DC misclassification.
        if topo == "eth_magnetics":
            return "cm_choke"
        return "inductor_bead" if len(inductor_terminals(pins)) == 2 else None
    if cat == "passive_ferrite":
        if topo == "common_mode_choke":
            return "cm_choke"
        return "inductor_bead" if len(inductor_terminals(pins)) == 2 else None
    if cat == "passive_mlcc":
        return "capacitor"
    if cat == "diode_mosfet":
        prefix = designator_prefix(ref)
        if prefix in {"D", "TVS", "ESD", "ZD"} and topo not in {"nmos", "pmos", "dual_mos"}:
            return "diode_esd"
        return "active_discrete"
    if cat in {
        "motor_gate_driver",
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "memory",
        "eth_phy",
        "usb_bridge",
        "transceiver",
    }:
        # Guard gate/motor drivers (e.g. MP1907) from power_converter misclassification.
        return "transceiver_ic"
    return None


def _category_from_catalog(spec: ComponentSpecMatch) -> str | None:
    """Return a concise Chinese functional category label grounded in the datasheet catalog."""
    cat = spec.category
    topo = (spec.topology or "").lower()
    eid = spec.entry_id.lower()
    if cat == "ldo":
        return "LDO 稳压器"
    if cat == "power_regulator":
        if topo == "isolated":
            return "隔离电源"
        if topo == "buck_boost":
            return "升降压转换器"
        if topo == "boost":
            return "升压转换器"
        if topo == "charge_pump":
            return "电荷泵"
        return "降压转换器"
    if cat == "load_switch":
        return "理想二极管" if topo == "ideal_diode" else "限流开关"
    if cat == "charger_pmic":
        if topo in {"poe_pse", "poe_pd"}:
            return "PoE 电源管理"
        if topo == "bms_protection":
            return "电池保护 / BMS"
        if topo == "buck":
            return "降压转换器"
        if topo in {"boost_charger", "switch_charger_boost"}:
            return "开关充电管理"
        return "充电管理"
    if cat == "usb_pd":
        return "USB PD 控制器"
    if cat == "motor_gate_driver":
        if "half_bridge" in topo:
            return "半桥驱动"
        if "three_phase" in topo:
            return "三相电机驱动"
        if "h_bridge" in topo:
            return "H 桥电机驱动"
        return "电机 / 栅极驱动"
    if cat == "analog_adc_dac":
        return "模数转换器 (ADC)" if eid.startswith("adc_") else "数模转换器 (DAC)"
    if cat == "opamp_vref":
        if eid.startswith("vref_"):
            return "电压基准"
        if "ina" in eid or "ad8429" in eid:
            return "仪表放大器"
        return "运算放大器"
    if cat == "sensor":
        return "电流检测" if eid.startswith("csa_") else "传感器"
    if cat == "audio":
        return "音频 DAC / 接收"
    if cat == "rf_wireless":
        return "微控制器" if eid.startswith("mcu_") else "射频 / 检波器"
    if cat == "memory":
        if "25q" in eid:
            return "闪存"
        if "24c" in eid:
            return "EEPROM"
        return "存储器"
    if cat == "eth_phy":
        return "以太网接口"
    if cat == "usb_bridge":
        if "ch340" in eid or "ch341" in eid:
            return "USB 转串口"
        if any(k in eid for k in ("vl822", "sl21a", "ch334", "ch634")):
            return "USB 集线器"
        return "USB 接口 / 开关"
    if cat == "transceiver":
        if "485" in eid:
            return "RS-485 收发器"
        if any(k in eid for k in ("tja", "hvd")):
            return "CAN 收发器"
        return "RS-232 / 收发器"
    if cat == "clock_osc":
        return "晶振"
    if cat == "mcu_soc":
        if eid.startswith("sup_"):
            return "复位监控"
        if eid.startswith("logic_"):
            return "逻辑门 / 缓冲器"
        return "微控制器"
    if cat == "passive_inductor" and topo == "eth_magnetics":
        return "以太网变压器"
    if cat == "diode_mosfet":
        return "MOSFET" if topo in {"nmos", "pmos", "dual_mos"} else "二极管"
    if cat == "esd_tvs":
        return "保险丝" if eid.startswith("fuse_") else "ESD / TVS 防护"
    return None


def _role(
    ref: str, pins: tuple[PinRecord, ...], description: str, *, has_inductance: bool = False
) -> str:
    prefix = designator_prefix(ref)
    ota = get_ota_domain("topology_parts")
    passives = {**PASSIVES, **ota["passives"]} if ota.get("passives") else PASSIVES
    conn_prefixes = (
        _CONNECTOR_PREFIXES | set(ota["connector_prefixes"])
        if ota.get("connector_prefixes")
        else _CONNECTOR_PREFIXES
    )
    disc_prefixes = (
        _DISCRETE_PREFIXES | set(ota["discrete_prefixes"])
        if ota.get("discrete_prefixes")
        else _DISCRETE_PREFIXES
    )
    if is_mechanical_part(ref, description):
        return "mechanical"
    if len(pins) == 1 or re.search("测试点|TEST[ _-]?POINT", description):
        return "test_point"
    if re.search(
        r"USBLC|RCLAMP|TVS|ESD\d|ESD[ _-]|0402ESDA|SRV05|PESD|SM712|静电保护|静电防护",
        description,
    ):
        return "diode_esd"
    if prefix == "E" and re.search(r"ESD|TVS|D0[246]0[123]", description):
        return "diode_esd"
    if prefix == "D" and len(pins) <= 8 and _LED.search(description):
        return "active_discrete"
    if len(pins) == 2 and prefix.partition("_")[0] in passives:
        return passives[prefix.partition("_")[0]]
    # Consult datasheet-verified catalog before generic prefix/pin heuristics so parts like
    # 662K (LDO on Q*/U*), MP1907 (gate driver, not buck), and G4812S (PoE magnetics, not DC/DC)
    # are classified accurately.
    if prefix not in conn_prefixes:
        cat_spec = match_component_spec(
            refdes=ref,
            mpn=description,
            value=description,
            description=description,
        )
        if cat_spec is not None:
            cat_role = _role_from_catalog(cat_spec, ref, pins)
            if cat_role is not None:
                return cat_role
    if prefix in passives:
        return passives[prefix]
    if prefix in conn_prefixes or _CONNECTOR_RE.search(description):
        return "connector"
    if prefix in {"X", "Y", "OSC", "XTAL"} or re.search(
        r"CRYSTAL|振荡器|晶振|CLOCK GENERATOR|OSC-?SMD", description
    ):
        return "clock_source"
    if prefix in disc_prefixes:
        return "active_discrete"
    if featured := _passive_or_discrete_from_features(
        pins, description, has_inductance=has_inductance
    ):
        return featured
    names = {p.pin_name.upper() for p in pins}
    if _POWER_SWITCH_RE.search(description):
        return "power_switch"
    if any(re.fullmatch(r"[ABCDNP]?LDO\d+", n) for n in names) and any(
        re.fullmatch(r"[ABCDNP]?LDOIN|VIN[A-Z0-9_]*|P?VCC\d*|BUCK\d+_SW", n) for n in names
    ):
        return "power_converter"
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
        or re.search(
            r"\b(?:LDO|BUCK|BOOST|PMIC|(?:AMS|LD|LM|AZ|AP)1117|(?:HT|ME|XC)62\d\d|HT75\d\d|LM78\d+|TP5108|TPRT9013|LP5907|XC6210|"
            r"TPS82130|MP8759|SC8701|F\d{4}S)",
            description,
        )
    ):
        return "power_switch" if {"ST", "OC", "FAULT", "FLAG"} & names else "power_converter"
    if re.search(r"MCU|STM32|GD32|AT32|FPGA|ESP32|SOC\b", description):
        return "mcu_soc"
    if len(pins) >= 32:
        # A large package alone is weak evidence for a controller.
        if re.search(
            r"LPDDR|SDRAM|EMMC|MT4[01][A-Z]|K4E[68]E|RTL82\d|AP62\d\d|FE[12]\.1|FT2232", description
        ):
            return "transceiver_ic"
        return "mcu_soc"
    if prefix in {"U", "IC", "OP", "A"} or len(pins) >= 4:
        return "transceiver_ic"
    return "passive_hub"


def _match_renumbered_parts(components, pads):
    """Reconcile orphaned references only on a unique full pin map in both directions."""

    def signature(ref, pins):
        if designator_prefix(ref) not in {"U", "IC"} or len(pins) < 4:
            return None
        names = {
            net
            for net in pins.values()
            if net
            and not is_auto_named_net(net)
            and not is_ground_like_net(net)
            and not is_power_or_supply_net(net)
        }
        if len(names) < 4:
            return None
        return (
            designator_prefix(ref),
            tuple(sorted((n, None if is_auto_named_net(v) else v) for n, v in pins.items())),
        )

    schematic, physical = defaultdict(list), defaultdict(list)
    for ref in components.keys() - pads.keys():
        pins = {p.pin_number: p.net for p in components[ref].pins}
        if key := signature(ref, pins):
            schematic[key].append(ref)
    for ref in pads.keys() - components.keys():
        if key := signature(ref, pads[ref]):
            physical[key].append(ref)
    for key, refs in schematic.items():
        if len(refs) == len(physical[key]) == 1:
            new = physical[key][0]
            old = components.pop(refs[0])
            components[new] = replace(
                old, designator=new, pins=tuple(replace(p, designator=new) for p in old.pins)
            )


def fuse_parts(pinout: ProjectPinNetlist, board: BoardGeometry | None) -> dict[str, Part]:
    components = {c.designator: c for c in pinout.components}
    physical = {c.refdes: c for c in board.components} if board else {}
    pads = defaultdict(dict)
    if board:
        for pad in board.pads:
            if pad.refdes and pad.pin and (pad.net or pad.pin not in pads[pad.refdes]):
                pads[pad.refdes][pad.pin] = pad.net
        if pinout.source_kind == "jlc_epro2_schematic":
            _match_renumbered_parts(components, pads)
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
        # Match whole fields only. A model number containing NH/UH is not a value.
        kind = _role(
            ref,
            pins,
            f"{symbol} {value} {model} {footprint}".upper(),
            has_inductance=any(
                _INDUCTANCE.fullmatch(v)
                for v in (value, device.get("inductance", ""), device.get("value", ""))
            ),
        )
        if kind in {"mcu_soc", "transceiver_ic", "power_converter", "power_switch"} and model:
            value = model
        parts[ref] = Part(ref, kind, pins, symbol or model, value, footprint, pcb, model, device)
    return parts


def control_net(net: str) -> bool:
    """Detect function names even when the logic voltage is appended."""
    return not is_auto_named_net(net) and bool(_CONTROL_NET.search(net))


def is_indicator(part: Part) -> bool:
    return part.kind == "active_discrete" and (
        designator_prefix(part.ref) in _LED_PREFIXES
        or bool(_LED.search(" ".join((part.model, part.footprint, part.symbol, part.value))))
    )


def named_bus(*names: str) -> str:
    """Prefer an explicit protocol on either end over generic TX/RX pin names."""
    for name in names:
        text = name.upper()
        if is_auto_named_net(text) or control_net(text):
            continue
        if _DISPLAYPORT.search(text):
            return "DisplayPort"
        if match := _I2C_LANE.search(text):
            return "I2C" + match[1]
        if match := _SD_LANE.search(text):
            return "SDMMC" + match[1]
        if re.fullmatch(r"P\d+MDI[A-D][PN]", text):
            return "ETH"
        if match := _BUS.search(text):
            prefix, channel = match.groups()
            return {"USART": "UART", "TMDS": "HDMI", "SWCLK": "SWD"}.get(prefix, prefix) + channel
    return ""


def bus_group(net: str, name: str, mates: dict[str, str]) -> str:
    if control_net(net):
        return ""
    # A pin library lists *possible* functions. A GPIO alias or another
    # function after a slash is not evidence that the peripheral is in use.
    if re.fullmatch(r"S?D(?:Q[MS]?|QS[PN])\d+", net, re.I):
        return "DDR"
    if re.search(r"(?:^|[_./-])(?:DC|RES|CSN?)\d*#?(?=$|[_./-])", net, re.I):
        return named_bus(net)
    if _GPIO_MUX.match(name) or "/" in name:
        # A named TX/RX lane corroborates one mux function, not every
        # occurrence of TX/RX in a list of alternate peripherals.
        lane = re.search(r"(?:^|[_./-])([TR]X)D?\d*$", net, re.I)
        if lane and not named_bus(net) and re.search(r"US?ART\d*[_-]?" + lane[1], name, re.I):
            return "UART"
        candidates = (net,)
    else:
        candidates = (net, name)
    for candidate in candidates:
        if is_auto_named_net(candidate):
            continue
        text = candidate.upper()
        if group := named_bus(text):
            return group
        if _USB_LANE.search(text) and (
            candidate == net or is_auto_named_net(net) or re.search("USB|OTG", text)
        ):
            return "USB"
        if re.search(r"\b(?:MOSI|MISO)\b|_(?:MOSI|MISO|SCK)$", text):
            return "SPI"
        if re.search(r"(?:^|[_./-])(?:SDA|SCL)\d*$", text):
            return "I2C"
        if _UART_LANE.search(text):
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
    if is_auto_named_net(a):
        a = ""
    if is_auto_named_net(b):
        b = ""
    explicit = named_bus(a, b)
    if not explicit and (control_net(a) or control_net(b)):
        return ""
    if (not explicit or explicit.startswith("USB")) and (
        _SUPER_SPEED.search(a) or _SUPER_SPEED.search(b)
    ):
        return "USB-C SBU" if "SBU" in (a + b).upper() else "USB SS"
    if explicit:
        return explicit
    # DP_n/DN_n between Ethernet magnetics and a jack are not USB lanes.
    if left == right == "ETH":
        return "ETH"
    if _USB_LANE.search(a) or _USB_LANE.search(b):
        return "USB"
    return left or right


def clock_signal(net: str, name: str) -> bool:
    if control_net(net):
        return False
    return bool(
        (not is_auto_named_net(net) and _CLOCK.search(net))
        or re.fullmatch(r"(?:REF|SYS|M)?CLK_?(?:IN|OUT)\d*", name, re.I)
        or (
            is_auto_named_net(net)
            and "/" not in name
            and not _GPIO_MUX.match(name)
            and _CLOCK.search(name)
        )
    )


def signal_direction(part: Part, pin: PinRecord) -> str:
    name = pin.pin_name.upper()
    if is_indicator(part):
        return "output" if name in {"DO", "DOUT", "SDO"} else "input"
    if name in {"TXD", "RXD"} and {"CANH", "CANL"} <= {p.pin_name.upper() for p in part.pins}:
        return "input" if name == "TXD" else "output"
    if part.kind == "clock_source":
        return "output"
    if part.kind == "connector":
        return "bidirectional"
    if "/" in name or _GPIO_MUX.match(name):
        name = next((s for s in name.split("/") if s and s in pin.net.upper().split("/")), "")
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
    (r"USB.{0,8}(?:集线器|HUB)|FE[12]\.1|GL850|SL2\.1", "USB 集线器"),
    (r"USB.?PD|FUSB302|CH224|TPS6598|LDR602", "USB PD 控制器"),
    (r"光耦|光电耦合|OPTOCOUPLER|6N13[567]|PC817", "光耦"),
    (r"数字隔离|DIGITAL ISOLATOR", "数字隔离器"),
    (r"理想二极管|IDEAL DIODE|LM66200|LM74700", "理想二极管"),
    (
        r"限流开关|负载开关|LOAD SWITCH|MT9700|SY6280|LPW520\d|TPS255\d|SGM255\d|SGM259\d",
        "限流开关",
    ),
    (r"隔离.{0,15}(?:电源|DC/DC)|ISOLATED DC|\b[BF]\d{4}S", "隔离电源"),
    (r"升降压|BUCK.BOOST|SC8701|SC8815|TPS630\d\d", "升降压转换器"),
    (
        r"降压|BUCK|STEP.DOWN|TPS82130|MP8759|XL7005|EA3036|SY808[89]|SY8113|"
        r"TPS543\d\d|TPS563\d\d|RY8310|ETA3410|JW5068",
        "降压转换器",
    ),
    (r"升压|BOOST|STEP.UP", "升压转换器"),
    (r"XD7660|ICL7660|MAX7660", "电荷泵"),
    (
        r"线性稳压|低压差|LDO|TP5108|TPRT9013|RT9013|LP5907|XC6210|XC6206|"
        r"AMS1117|ME621[12]|SGM2019|SGM2036|TLV757|TMI6050|HE9073|BL9198",
        "LDO 稳压器",
    ),
    (r"电压基准|REF30\d\d|TL431|LM4040", "电压基准"),
    (r"DDR.{0,4}终端|TPS51200", "DDR 终端稳压器"),
    (r"电源管理芯片|PMIC|RK80[5689]|AXP\d{3}|TPS2372", "电源管理"),
    (r"复位监控|MAX809|MAX810|IMP809|SGM809", "复位监控"),
    (r"FPGA|可编程门阵列|\bGW[125]\w*-|XC[67][ASZK]", "FPGA"),
    (r"SDRAM|LPDDR|DDR[2345]|MT4[01][A-Z]|K4E[68]E", "DDR 存储器"),
    (r"EMMC|KLM[48A]G\d", "eMMC 存储器"),
    (r"EEPROM|AT24C", "EEPROM"),
    (
        r"微控制器|单片机|CORTEX.M|MCU|(?:GD|STM|ESP|CH|AT)32|CH5[789]\d|"
        r"ATMEGA|STC89C|STC8[AFGH]|AC6328|NRF52",
        "微控制器",
    ),
    (r"FLASH|闪存|W25[QN]|GD25[QL]", "闪存"),
    (r"应用处理器|微处理器|\bSOC\b|RK35\d\d|ALLWINNER", "SoC 处理器"),
    (r"以太网|ETHERNET|RTL82\d|RTL837\d", "以太网接口"),
    (r"AP62\d\d|VG6328|ESP-?12", "无线通信模块"),
    (r"CAN.{0,4}(?:收发|TRANSCEIVER)|TJA10[45]\d|SN65HVD23\d", "CAN 收发器"),
    (r"RS.?485|MAX485", "RS-485 收发器"),
    (r"音频编解码|AUDIO CODEC|ES838[89]|WM8978|WM8960|TLV320", "音频编解码"),
    (r"音频功放|HT6872|NS4150|PAM8403|TPA311\d|MAX98357|CS8508", "音频功放"),
    (r"电流检测|INA226|INA219|INA240|INA180|INA199|ACS712", "电流检测"),
    (r"MCP472[58]|DAC\d{4}", "数模转换器"),
    (r"EG3112|EG2104|IR2104|FD6288|MX16171|DRV83\d\d", "半桥驱动"),
    (
        r"运算放大器|OP.AMP|GS8558|LM358|LM324|LM321|TL07[24]|OPA192|OPA2\d{3}|"
        r"RS6334|LM393|LMV331",
        "运算放大器",
    ),
    (r"电平转换|LEVEL SHIFT|SN74AVC\d+T\d+|TXS010|TXB010", "电平转换"),
    (r"74LVC|74HC|74HCT|SN74|CD74|GS4157", "逻辑门 / 缓冲器"),
    (
        r"传感器|SHT40|SHT3[01]|MPU6050|QMI8658|BMP280|BME280|MT6835|IRM-?V838",
        "传感器",
    ),
    (r"BM8563|HYM8563|PCF8563|DS1302|DS3231", "实时时钟"),
    (r"PI6C557", "时钟缓冲器"),
    (r"AGM6014|FDC3612|AO34\d\d|SI23\d\d|IRF\d{3,4}", "MOSFET"),
    (r"充电管理|BATTERY CHARGER", "充电管理"),
)

_MOSFET_MODEL_RE = re.compile(
    r"AO34\d\d|SI23\d\d|2N7002|2SK3018|WNM\d{4}|WPM\d{4}|NTZD\d+|AGM6014|FDC3612|"
    r"AP30P30|CJ23\d\d|SK23\d\d|NCE\d{4}|WSD\d+|CJAC\d+|IRF\d{3,4}|BSN20|MOSFET",
    re.I,
)
_BJT_MODEL_RE = re.compile(
    r"MMBT\d{4}|MMDT\d{4}|S8050|SS8050|MMS8050|S8550|SS8550|FMMT\d+|2N390[46]|2N2222|BC8[45]\d",
    re.I,
)


def device_category(part: Part) -> tuple[str, str]:
    """Return a concise category and its evidence, keeping inferred labels explicit."""
    info = part.device
    identity = " ".join((part.model, part.footprint, info.get("part_name", ""))).upper()
    prefix = designator_prefix(part.ref)
    if part.kind == "mechanical":
        return "机械件", "role"
    if part.kind == "connector":
        for token, label in [
            (r"TYPE.?C|USB.C|KH-?TYPE-?C|MC-312D-C", "USB-C 接口"),
            (r"TYPE.?A|USB.A", "USB-A 接口"),
            ("HDMI", "HDMI 接口"),
            ("RJ45", "网口"),
            ("FPC", "FPC 接口"),
            (r"TF-?PUSH|TF-?SMD|TF-?01A|TF-?15", "TF 卡座"),
            (r"SIM-?SMD|SMN-304", "SIM 卡座"),
            (r"PJ-?393|PJ-?327|AUDIO-?SMD", "音频接口"),
            (r"TFT|OLED|LCD", "显示屏接口"),
            (r"BAT-?TH|BAT-?SMD|MY-2032|MY-1220", "电池座"),
            (r"DC-?005|DC-?044|DC-?007|DC-?IN-|XT30|MR30", "电源接口"),
            (r"BNC|IPEX|SMA-?KE|U\.FL", "射频接口"),
            (r"ANT-?SMD|ANT3216", "天线"),
            ("HDR-F|排母", "排母"),
            (r"HDR|PZ254|排针|2\.54-1\*", "排针"),
            (
                r"WAFER|GH1\.25|GH125|SH1\.0|MX1\.25|PH2\.0|XH2\.54|X(?:1251|8821|9821|6521)|"
                r"HC-?1\.25|HC-?GH|FX8-|PCI-?SMD|APCI|CONN-(?:SMD|TH)|焊接座|M2510V|1\.25-4P",
                "接插件",
            ),
        ]:
            if re.search(token, identity):
                return label, "attributes"
        if prefix in {"CARD", "TF"}:
            return "TF 卡座", "pinout"
        if prefix == "AUDIO":
            return "音频接口", "pinout"
        if prefix == "RF":
            return "射频接口", "pinout"
        if prefix == "ANT":
            return "天线", "pinout"
        if prefix in {"LCD", "IPSLCD", "OLED"}:
            return "显示屏接口", "pinout"
        if prefix in {"BAT", "BT"}:
            return "电池座", "pinout"
        if prefix == "DC":
            return "电源接口", "pinout"
        if prefix == "USBC":
            return "USB-C 接口", "pinout"
    if part.kind == "clock_source":
        active = any(p.pin_name.upper() in {"VDD", "VCC", "OUTPUT"} for p in part.pins)
        return ("有源晶振" if active else "晶振"), "pinout"
    if part.kind == "active_discrete":
        if "WS2812" in identity:
            return "可寻址 RGB LED", "model"
        if is_indicator(part) or _LED.search(identity):
            return "指示灯", "pinout"
        if prefix in {"SW", "KEY", "K"} or re.search(
            r"SW-?(?:SMD|TH)|KEY-?(?:SMD|TH)|EC11", identity
        ):
            return "开关 / 按键", "pinout"
        if prefix == "MIC" or re.search(r"MIC-?(?:SMD|TH)", identity):
            return "麦克风", "pinout"
        if prefix in {"BZ", "BUZZER"} or re.search(r"BUZ-?(?:SMD|TH)", identity):
            return "蜂鸣器", "pinout"
        if prefix == "M" or _MOSFET_MODEL_RE.search(identity):
            return "MOSFET", "model" if _MOSFET_MODEL_RE.search(identity) else "pinout"
        if _BJT_MODEL_RE.search(identity):
            return "三极管", "model"
    if part.kind in {"power_converter", "power_switch", "mcu_soc", "transceiver_ic", "cm_choke"}:
        ota_funcs = get_ota_compiled("topology_parts").get("functions") or ()
        bom_cat = info.get("category", "")
        if bom_cat:
            for pat, label in ota_funcs:
                if pat.search(bom_cat):
                    return label, "catalog"
            for pattern, label in _FUNCTIONS:
                if re.search(pattern, bom_cat, re.I):
                    return label, "catalog"
        cat_spec = match_component_spec(
            refdes=part.ref,
            mpn=part.model,
            value=part.value,
            name=part.symbol,
            footprint=part.footprint,
            description=" ".join(
                str(info.get(k) or "") for k in ("part_name", "description") if info.get(k)
            ),
            attributes=info,
        )
        if cat_spec is not None:
            cat_label = _category_from_catalog(cat_spec)
            if cat_label:
                return cat_label, "datasheet_catalog"
        if bom_cat and len(bom_cat) <= 16 and bom_cat not in {"其他", "其它", "IC"}:
            return bom_cat, "catalog"
        for key, text in [
            ("model", part.model),
            ("attributes", info.get("part_name", "")),
            ("attributes", info.get("description", "")),
            ("attributes", part.footprint),
        ]:
            if not text:
                continue
            for pat, label in ota_funcs:
                if pat.search(text):
                    return label, key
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
    ota_roles = get_ota_domain("topology_parts").get("roles")
    roles = {**ROLES, **ota_roles} if ota_roles else ROLES
    return roles.get(part.kind, part.kind), "role"

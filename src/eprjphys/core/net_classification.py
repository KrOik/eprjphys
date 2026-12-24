"""Shared PCB net identity, signal selection and netlist diagnostics."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from .ir import BoardGeometry
from .ota_registry import get_ota_compiled

_UNASSIGNED = re.compile(r"no[ _]*net|unconnected-.*", re.I)
_GROUND = re.compile(r"^(?:[ADPS]?GND\w*|VSS\w*|COM)$", re.I)
_SUPPLY = re.compile(
    r"(?:^|[_/.-])(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)"
    r"|P\d+V\d*)|^USB\d*[_-]IN$",
    re.I,
)
_POLAR_POWER_STEM = re.compile(
    r"^(?:V_?)?(?:BATT?|PACK|CELL|PWR|POWER|DC|HV|LV|BUS|LOAD|CHG|CHARGE|DISCHG|"
    r"PV|SOLAR|SUPPLY|RAIL|MAIN|SYS|AC|MAINS|MOTOR|MOT|COIL|HEATER|FAN|"
    r"IN|OUT|VIN|VOUT|VBUS|VBAT|VSYS)(?:\d+|_[A-Z0-9]+)?$",
    re.I,
)
_POLAR_POWER_SIGNAL_GUARD = re.compile(
    r"(?:^|[_.-])(?:CLK|CLOCK|DATA|DQS|DQ\d+|TX\d*|RX\d*|USB|LVDS|MIPI|PCIE|"
    r"HDMI|ETH|SERDES|DIFF|LANE\d*|CSI|DSI|DP|DM)(?:$|[_.-])",
    re.I,
)
_INDICATOR = re.compile(
    r"LED|(?:^|[_/-])BL\d*(?:[+-]|$|[_/-])|^P(?:ORT)?\d+[_-]L[_-][GYRO]\d*[+-]?$",
    re.I,
)
_SIDE = re.compile(
    r"(?:^|[_./ -])(?:SCL|SDA|I2C|DDC|CEC|HPD(?:IN|OUT)?|UART|TXD|RXD|PWM|KEY|BTN|"
    r"SELF_?BOOT|N?BOOT|STRAP|"
    r"N?RST|RESET|POR|PERST|PDN|PWRDN|SHDN|STBY|INT|IRQ|ALERT|FAULT|PG(?:OOD)?|WP|DET|PRSNT)"
    r"\d*N?(?:$|[_./ -])",
    re.I,
)
_CONTROL = re.compile(r"(?:^|[_./ -])(?:OE|EN|CSN?|CLKREQ)\d*(?:$|[_./ -])", re.I)
_SENSE = re.compile(
    r"(?:^|[_./-])(?:(?:I[ABCS]|CS|SENSE)_?[+-]|SNS_?[PN+-]\d*|CS[PN]\d+)$",
    re.I,
)
_ANALOG_AUDIO = re.compile(
    r"(?:^|[_./ -])(?:"
    r"MIC\d*(?:_?[PN+-]|_?(?:IN|BIAS|GND))?"
    r"|SPK\d*(?:_?[PN+-]|_[LR]\d*[PN+-]?)?"
    r"|LINE_?IN\d*(?:_[LR])?[PN+-]?"
    r"|LINE_?OUT\d*(?:_[LR])?[PN+-]?"
    r"|LOUT\d*[PN+-]"
    r"|LPA\d*[PN+-]"
    r"|HP_?[LR]\d*[PN+-]?"
    r"|EAR\d*[PN+-]"
    r"|OP[IO][PN]"
    r")(?:$|[_./ -])",
    re.I,
)
_CRYSTAL = re.compile(
    r"(?:^|[_./ -])(?:XTAL\d*(?:_?[PNIO]|_?(?:IN|OUT))?|X(?:IN|OUT)\d*|OSC\d*_?(?:IN|OUT))"
    r"(?:$|[_./ -])",
    re.I,
)
_DEBUG_LOW_SPEED = re.compile(
    r"(?:^|[_./ -])(?:SWD?_?CLK|SWD?_?DIO|SWD?_?IO|SWO|"
    r"JTAG(?:_?(?:TCK|TMS|TDI|TDO|TRST))?|JTCK|JTMS|JTDI|JTDO|N?TRST)(?:$|[_./ -])",
    re.I,
)
_GPIO_PIN_SEG = re.compile(r"^(?:P[A-Z]\d{1,2}|P\d+[_.]\d+|GPIO\d+|IO\d+)$", re.I)
_CONFIG_OR_CONTROL_SEG_RE = re.compile(
    r"(?:"
    r"(?:^|[_./ -])(?:SELF_?BOOT\w*|N?BOOT\d*\w*|STRAP\w*|CFG\w*)"
    r"|\w*BOOT[01]\w*"
    r"|(?:^|[_./ -])(?:N?RST\w*|RESET\w*|POR\w*|PERST\w*)"
    r"|\w*(?:NRST|RESET|_RST|RST_N|RSTN)\w*"
    r"|(?:^|[_./ -])(?:SWD?_?CLK|SWD?_?DIO|SWD?_?IO|SWO|SWD\d*"
    r"|JTAG\w*|JTCK|JTMS|JTDI|JTDO|N?TRST)"
    r"|(?:^|[_./ -])(?:EN|ENABLE|OE|CSN?|NSS|CLKREQ|PGOOD|PG|PWRGD|PWR_?OK"
    r"|SHDN|STBY|PDN|PWRDN|FAULT|ALERT|INT|IRQ|WP|DET|PRSNT|SUSPEND|WAKE(?:UP)?)\d*N?"
    r"|(?:^|[_./ -])(?:KEY|BTN|BUTTON)\w*"
    r"|\w*[_.-](?:KEY|BTN|BUTTON|EN|RST|RESET|PGOOD)\d*N?"
    r")(?:$|[_./ -])",
    re.I,
)
_SWITCHING_NODE_NON_POWER_TOKENS_RE = re.compile(
    r"(?:"
    r"BOOT|RST|RESET|SWD|SWCLK|SWDIO|SWO|JTAG|KEY|BTN|BUTTON|LED|TEST|^TP\d+|_TP\d+|"
    r"MODE|SEL|CFG|STRAP|PGOOD|PWRGD|PWR_?OK|FAULT|ALERT|SDA|SCL|UART|TXD|RXD|USB|PHY|"
    r"(?:^|[_./ -])(?:EN|ENABLE|PG|OE|CSN?|NSS|INT|IRQ|DET|PRSNT"
    r"|WAKE|SLEEP|USER|DIP|LIMIT)(?:$|[_./ -])"
    r")",
    re.I,
)
_SWITCHING_POWER_NODE_SEG_RE = re.compile(
    r"(?:^|[_.-])(?:V?SW|LX|PH|PHASE)\d*(?:$|[_.-])",
    re.I,
)
# USB is also a prefix for power, strap, indicator and port-control signals.
# Require a lane/bus function, including compact labels like USB1DM and USB_N.
_USB_LANE = re.compile(
    r"(?:^|[_./ -])USB(?:C|FS|HS|SS|OTG|\d)*(?:[_./ -](?:OTG|FS|HS|SS|PHY|DEV|HOST|ULPI))*"
    r"[_./ -]?(?:D_?(?:[PMN+\-]|PLUS|MINUS|ATA\d+|\d+)|[PN+\-]|(?:SS)?[RT]X\d*[_-]?[PN+\-]?)"
    r"\d*(?:$|[_./ -])",
    re.I,
)
_USB_PIN_DATA = re.compile(
    r"^(?:USB(?:C|FS|HS|OTG|\d)*[_-]?(?:(?:OTG|FS|HS)[_-]?)*)?U?D_?(?:[PMN+\-]|PLUS|MINUS)\d*$",
    re.I,
)
_USB_AUX = re.compile(
    r"(?:^|[_./ -])(?:PULL_?UP|PULL_?DOWN|PU|PD|DISCONNECT|CONNECT|RE?[_-]?ENUM|"
    r"SUSPEND|WAKE(?:UP)?|VBUS|ENABLE|OVERCURRENT|SENSE)(?:N|#)?(?:$|[_./ -])",
    re.I,
)
_USB_PIN_CONTROL = re.compile(
    r"^(?:USB\d*[_-]?)?(?:(?:RE?[_-]?)?ENUM(?:ERATE)?|DISCONNECT|CONNECT|PULLUP|"
    r"VBUS(?:[_-]?(?:DET|SENSE|EN))?|ID|CC[12]|SBU[12]|ENABLE|EN|RESET|RST|"
    r"SUSPEND|WAKE(?:UP)?|OVERCURRENT|OC|DET)(?:[_-]?N|#)?$",
    re.I,
)
_FAST = re.compile(
    r"CLK|CLOCK|DQS|DQ\d|MIPI|PCIE|HDMI|ETH|RGMII|SGMII|GMAC|SDIO|SDMMC|EMMC|"
    r"SPI|MDIO|SERDES|LVDS|EDP|DDR|RMII|(?:^|[_/.-])(?:CSI|DSI|UD[PMN+-]|D[PMN]|TX[PN]|RX[PN])"
    r"(?:$|[_/.\d-])|_P$|[+-]$",
    re.I,
)
_POLARITY = re.compile(r"(?=([PN+-])\d*(?:_[A-Z0-9]+)?$)", re.I)


_VOLT_V_FRAC_RE = re.compile(r"(?<![0-9])(\d+)V(\d+)(?![0-9])", re.I)
_VOLT_DEC_V_RE = re.compile(r"(?<![0-9])(\d+\.\d+)V(?![A-Z0-9])", re.I)
_VOLT_INT_V_RE = re.compile(r"(?<![0-9])(\d+)V(?![A-Z0-9])", re.I)

# Canonical named rails (consulted only when no explicit numeric voltage is present).
_NAMED_RAIL_VOLTAGES: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"(?<![A-Z0-9])VBUS(?![A-Z])", re.I), 5.0),
    (re.compile(r"(?<![A-Z0-9])(?:V_?BATT?|BATT?)(?![A-Z])", re.I), 3.7),
    (re.compile(r"(?<![A-Z0-9])V(?:CC|DD)_?IO(?![A-Z])", re.I), 3.3),
)


def _ota_net_patterns(bucket: str) -> tuple[re.Pattern[str], ...]:
    np = get_ota_compiled("interfaces_and_nets").get("net_patterns")
    return np.get(bucket, ()) if np else ()


def _match_any(patterns: tuple[re.Pattern[str], ...], text: str) -> bool:
    return bool(patterns and any(p.search(text) for p in patterns))


def guess_voltage_from_net_name(net: str) -> float | None:
    upper = net.upper()
    for pattern, is_v_frac in (
        (_VOLT_V_FRAC_RE, True),
        (_VOLT_DEC_V_RE, False),
        (_VOLT_INT_V_RE, False),
    ):
        match = pattern.search(upper)
        if not match:
            continue
        try:
            if is_v_frac:
                val = float(f"{match.group(1)}.{match.group(2)}")
            else:
                val = float(match.group(1))
        except ValueError:
            continue
        return (-val if upper.startswith("-") else val) if 0.3 <= val <= 100.0 else None
    ota_named = get_ota_compiled("interfaces_and_nets").get("named_rail_voltages") or ()
    for pattern, volts in ota_named:
        if pattern.search(upper):
            return volts
    for pattern, volts in _NAMED_RAIL_VOLTAGES:
        if pattern.search(upper):
            return volts
    return None


def _leaf(name: str) -> str:
    # KiCad paths start with "/", while JLC uses "/" between aliases.
    return name.rsplit("/", 1)[-1] if name.startswith("/") else name


def split_compound_net_segments(name: str) -> tuple[str, ...]:
    """Split pin-mux compound net names like ``PB11/UD+`` or ``PA14/SWCLK`` into segments.

    KiCad hierarchical paths (leading ``/``) are reduced to their leaf name first;
    non-leading ``/`` aliases (EasyEDA/JLC pin-mux style) are split into trimmed parts.
    """
    leaf = _leaf((name or "").strip()).strip()
    if not leaf:
        return ()
    if "/" not in leaf:
        return (leaf,)
    parts = tuple(seg.strip() for seg in leaf.split("/") if seg.strip())
    return parts or (leaf,)


def is_gpio_pin_segment(segment: str) -> bool:
    """Return True for bare MCU GPIO pin designators such as ``PA14`` or ``PB11``."""
    return bool(_GPIO_PIN_SEG.fullmatch(segment.strip()))


def is_unassigned_net_name(name: str | None) -> bool:
    leaf = _leaf((name or "").strip()).strip()
    return not leaf or bool(_UNASSIGNED.fullmatch(leaf))


def are_same_assigned_net(net_a: str | None, net_b: str | None) -> bool:
    return net_a == net_b and not is_unassigned_net_name(net_a)


def require_assigned_net(net: str | None) -> None:
    if is_unassigned_net_name(net):
        raise ValueError(
            f"Target net must be an assigned PCB net name (got {net!r}); "
            "unassigned copper traces/pads cannot be merged into one electrical net."
        )


def is_ground_like_net(name: str) -> bool:
    segs = split_compound_net_segments(name)
    ota_gnd = _ota_net_patterns("ground")
    return bool(segs) and all(_GROUND.match(seg) or _match_any(ota_gnd, seg) for seg in segs)


def is_power_or_supply_net(name: str) -> bool:
    leaf = _leaf(name)
    ota_sup = _ota_net_patterns("supply")
    if _SUPPLY.search(leaf) or _match_any(ota_sup, leaf):
        return True
    return any(
        _SUPPLY.search(seg) or _match_any(ota_sup, seg)
        for seg in split_compound_net_segments(name)
    )


def is_polar_power_bus_net(name: str) -> bool:
    """Return True for leaf-start-anchored polarity-suffixed power buses (e.g. BAT+, OUT-, PACK+)."""
    leaf = _leaf((name or "").strip()).strip()
    if not leaf:
        return False
    segs = split_compound_net_segments(name)
    candidates = (
        (leaf, *(seg for seg in segs if not is_gpio_pin_segment(seg)))
        if len(segs) > 1
        else (leaf,)
    )
    for cand in candidates:
        match = re.fullmatch(r"(.+?)([+-])(\d*)", cand)
        if not match:
            continue
        stem = match.group(1)
        if _POLAR_POWER_STEM.fullmatch(stem) and not _POLAR_POWER_SIGNAL_GUARD.search(stem):
            return True
    return False


def is_config_or_control_net(name: str) -> bool:
    """Return True for boot/strap, reset, debug, enable/PGOOD, button, or control nets.

    Checks control/boot/reset/PGOOD tokens before supply-rail patterns so rail-tagged
    control signals like ``3V3_EN``, ``3V3_PGOOD``, ``5V_RST_N``, ``VBUS_DET``, and
    ``VDD_BOOT0`` are properly recognized as control nets rather than DC supply rails.
    """
    if is_unassigned_net_name(name) or is_ground_like_net(name):
        return False
    leaf = _leaf(name).strip()
    segs = split_compound_net_segments(name)
    non_gpio_segs = tuple(s for s in segs if not is_gpio_pin_segment(s))
    candidates = (leaf, *(non_gpio_segs or segs)) if len(segs) > 1 else (leaf,)
    ota_ctrl = _ota_net_patterns("control")
    ota_dbg = _ota_net_patterns("debug_low_speed")
    for cand in candidates:
        if (
            _CONFIG_OR_CONTROL_SEG_RE.search(cand)
            or _SIDE.search(cand)
            or _CONTROL.search(cand)
            or _DEBUG_LOW_SPEED.search(cand)
            or _INDICATOR.search(cand)
            or _match_any(ota_ctrl, cand)
            or _match_any(ota_dbg, cand)
        ):
            return True
    return False


def is_switching_power_node_name(name: str) -> bool:
    """Return True only for genuine high-di/dt switching converter phase nodes (SW/LX/PH).

    Supports rail-tagged switching nodes such as ``SW_3V3``, ``VSW_3V3``, ``LX_5V``,
    ``PH_1V8``, ``SW_5V0``, and ``BUCK_3V3_SW``, while excluding DC supply rails and
    config/boot/reset/debug/button/control nets (``SELF_BOOT0``, ``3V3_EN``, ``SW_BTN``, etc.).
    """
    if (
        is_unassigned_net_name(name)
        or is_ground_like_net(name)
        or is_config_or_control_net(name)
    ):
        return False
    leaf = _leaf(name).strip()
    segs = split_compound_net_segments(name)
    candidates = tuple(s for s in segs if not is_gpio_pin_segment(s)) or (leaf,)
    if any(_SWITCHING_NODE_NON_POWER_TOKENS_RE.search(c) for c in (leaf, *candidates)):
        return False
    return any(bool(_SWITCHING_POWER_NODE_SEG_RE.search(c.strip())) for c in candidates)


def _is_debug_low_speed(name: str) -> bool:
    leaf = _leaf(name)
    ota_dbg = _ota_net_patterns("debug_low_speed")
    if _DEBUG_LOW_SPEED.search(leaf) or _match_any(ota_dbg, leaf):
        return True
    return any(
        _DEBUG_LOW_SPEED.search(seg) or _match_any(ota_dbg, seg)
        for seg in split_compound_net_segments(name)
    )


def _is_non_high_speed_core(name: str, *, has_complementary_mate: bool = False) -> bool:
    """Exclusion checks that apply even if a net carries a stale ``is_high_speed`` flag."""
    if (
        is_unassigned_net_name(name)
        or is_ground_like_net(name)
        or is_power_or_supply_net(name)
        or is_polar_power_bus_net(name)
    ):
        return True
    leaf = _leaf(name)
    segs = split_compound_net_segments(name)
    candidates = (leaf, *segs) if len(segs) > 1 else (leaf,)
    ota_audio = _ota_net_patterns("analog_audio")
    ota_xtal = _ota_net_patterns("crystal")
    ota_ctrl = _ota_net_patterns("control")
    ota_fast = _ota_net_patterns("fast")
    for cand in candidates:
        if _INDICATOR.search(cand) or _SENSE.search(cand):
            return True
        if (
            _ANALOG_AUDIO.search(cand)
            or _match_any(ota_audio, cand)
            or _CRYSTAL.search(cand)
            or _match_any(ota_xtal, cand)
        ):
            return True
        if _SIDE.search(cand) and not re.search(
            r"(?:GMII|RMII|GMAC)\d*[_-][RT]XD\d*$", cand, re.I
        ):
            return True
    if not has_complementary_mate:
        if any(_CONTROL.search(cand) or _match_any(ota_ctrl, cand) for cand in candidates):
            return True
        if leaf.upper().endswith("_N") and not any(
            _FAST.search(cand) or "USB" in cand.upper() or _match_any(ota_fast, cand)
            for cand in candidates
        ):
            return True
    return False


def is_non_high_speed_net(name: str, *, has_complementary_mate: bool = False) -> bool:
    if _is_non_high_speed_core(name, has_complementary_mate=has_complementary_mate):
        return True
    return _is_debug_low_speed(name)


def _has_complementary_mate(name: str, board_net_names: Collection[str]) -> bool:
    flip = {"P": "N", "N": "P", "p": "n", "n": "p", "+": "-", "-": "+"}
    for match in _POLARITY.finditer(name):
        i = match.start()
        if name[:i] + flip[name[i]] + name[i + 1 :] in board_net_names:
            return True
    # Pin-mux compound names (e.g. PB11/UD+ paired with PB10/UD-): check segment mates.
    segs = split_compound_net_segments(name)
    if len(segs) > 1:
        wanted: set[str] = set()
        for seg in segs:
            if is_gpio_pin_segment(seg):
                continue
            for match in _POLARITY.finditer(seg):
                i = match.start()
                wanted.add((seg[:i] + flip[seg[i]] + seg[i + 1 :]).upper())
        if wanted:
            for other in board_net_names:
                if other == name:
                    continue
                other_segs = split_compound_net_segments(other)
                if len(other_segs) > 1 and any(s.upper() in wanted for s in other_segs):
                    return True
    return False


def classify_high_speed_net_name(
    name: str, *, board_net_names: Collection[str] | None = None, marked: bool = False
) -> bool:
    if is_unassigned_net_name(name):
        return False
    mate = _has_complementary_mate(name, board_net_names) if board_net_names else False
    if _is_non_high_speed_core(name, has_complementary_mate=mate):
        return False
    if _is_debug_low_speed(name) and not marked:
        return False
    leaf = _leaf(name)
    segs = split_compound_net_segments(name)
    ota_fast = _ota_net_patterns("fast")
    if not marked and not mate and "USB" in leaf.upper() and _USB_AUX.search(leaf):
        return False
    return (
        marked
        or mate
        or bool(_USB_LANE.search(leaf))
        or bool(_FAST.search(leaf))
        or _match_any(ota_fast, leaf)
        or any(bool(_FAST.search(s)) or _match_any(ota_fast, s) for s in segs)
    )


def signal_pin_roles(board: BoardGeometry) -> dict[str, str]:
    """Index unambiguous USB functions by physical pad, once per board scan."""
    parts = {c.refdes: c.pin_functions for c in board.components if c.pin_functions}
    if not parts:
        return {}
    data, controls = set(), set()
    for pad in board.pads:
        if pad.refdes not in parts or not pad.net or (pad.drill_mm and not pad.plated):
            continue
        label = parts[pad.refdes].get(pad.pin, "").strip()
        if not label:
            continue
        # A GPIO with a USB alternate function alone cannot establish the
        # selected mux mode. Keep it as corroboration for USB-labelled nets.
        aliases = split_compound_net_segments(label)
        usb = "USB" in pad.net.upper()
        if len(aliases) > 1 and not usb:
            continue
        if any(
            _USB_PIN_DATA.fullmatch(a) or (_USB_LANE.search(a) and not _USB_AUX.search(a))
            for a in aliases
        ):
            data.add(pad.net)
        elif usb and any(_USB_PIN_CONTROL.fullmatch(a) or _USB_AUX.search(a) for a in aliases):
            controls.add(pad.net)
    # Never suppress a lane when the available pin evidence conflicts.
    return {**dict.fromkeys(controls, "usb_control"), **dict.fromkeys(data, "usb_data")}


def is_high_speed_net(
    net_name: str,
    board: BoardGeometry | None = None,
    *,
    pin_roles: dict[str, str] | None = None,
    board_net_names: Collection[str] | None = None,
) -> bool:
    """Board-aware signal selection shared by geometry and electrical checks."""
    if board is None:
        return classify_high_speed_net_name(net_name)
    info = board.nets.get(net_name)
    if info and (info.is_ground or info.is_power):
        return False
    explicit = bool(info and info.is_high_speed and not info.high_speed_inferred)
    roles = signal_pin_roles(board) if pin_roles is None else pin_roles
    role = roles.get(net_name)
    if role == "usb_control" and not explicit:
        return False
    return classify_high_speed_net_name(
        net_name,
        board_net_names=board.nets.keys() if board_net_names is None else board_net_names,
        marked=explicit or role == "usb_data",
    )


def board_high_speed_nets(board: BoardGeometry, names: Collection[str]) -> set[str]:
    roles = signal_pin_roles(board)
    candidates = set(names)
    known = candidates | board.nets.keys()
    return {
        n
        for n in candidates
        if is_high_speed_net(n, board, pin_roles=roles, board_net_names=known)
    }


@dataclass(frozen=True, slots=True)
class UnassignedCopperSummary:
    total_traces: int
    unassigned_traces: int
    unassigned_pads: int
    named_signal_traces: int

    @property
    def unassigned_trace_ratio(self) -> float:
        return self.unassigned_traces / self.total_traces if self.total_traces else 0.0

    @property
    def is_mostly_unassigned(self) -> bool:
        return (self.unassigned_traces >= 20 and self.unassigned_trace_ratio >= 0.25) or (
            self.unassigned_traces >= 10 and not self.named_signal_traces
        )

    @property
    def warning(self) -> str:
        return (
            f"网表同步提示：{self.unassigned_traces}/{self.total_traces} 段走线"
            f"（{self.unassigned_trace_ratio:.1%}）和 {self.unassigned_pads} 个焊盘未分配网络名。"
            "网表可能尚未同步。未命名走线不会合并为同一网络，已跳过信号检查。"
            "已命名的电源与地仍可计算。请从原理图更新 PCB 或为目标走线指定网络名。"
        )


def summarize_unassigned_copper(board: BoardGeometry) -> UnassignedCopperSummary:
    unassigned = signals = 0
    for trace in board.traces:
        name = trace.net
        if is_unassigned_net_name(name):
            unassigned += 1
            continue
        info = board.nets.get(name)
        if info and (info.is_ground or info.is_power):
            continue
        if not is_ground_like_net(name) and not is_power_or_supply_net(name):
            signals += 1
    return UnassignedCopperSummary(
        len(board.traces),
        unassigned,
        sum(is_unassigned_net_name(p.net) for p in board.pads),
        signals,
    )

"""Shared PCB net identity, signal selection and netlist diagnostics."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from .ir import BoardGeometry

_UNASSIGNED = re.compile(r"no[ _]*net|unconnected-.*", re.I)
_GROUND = re.compile(r"^(?:[ADPS]?GND\w*|VSS\w*|COM)$", re.I)
_SUPPLY = re.compile(
    r"(?:^|[_/.-])(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)"
    r"|P\d+V\d*)|^USB\d*[_-]IN$",
    re.I,
)
_INDICATOR = re.compile(
    r"LED|(?:^|[_/-])BL\d*(?:[+-]|$|[_/-])|^P(?:ORT)?\d+[_-]L[_-][GYRO]\d*[+-]?$",
    re.I,
)
_SIDE = re.compile(
    r"(?:^|[_./ -])(?:SCL|SDA|I2C|DDC|CEC|HPD(?:IN|OUT)?|UART|TXD|RXD|PWM|KEY|BTN|BOOT|"
    r"N?RST|RESET|POR|PERST|PDN|PWRDN|SHDN|STBY|INT|IRQ|ALERT|FAULT|PG(?:OOD)?|WP|DET|PRSNT)"
    r"\d*N?(?:$|[_./ -])",
    re.I,
)
_CONTROL = re.compile(r"(?:^|[_./ -])(?:OE|EN|CSN?|CLKREQ)\d*(?:$|[_./ -])", re.I)
_SENSE = re.compile(r"(?:^|[_./-])(?:I[ABCS]|CS|SENSE)_?[+-]$", re.I)
_FAST = re.compile(
    r"CLK|CLOCK|DQS|DQ\d|MIPI|PCIE|HDMI|USB|ETH|RGMII|SGMII|GMAC|SDIO|SDMMC|"
    r"SPI|MDIO|SERDES|LVDS|EDP|DDR|RMII|(?:^|[_/.-])(?:CSI|DSI|D[PMN]|TX[PN]|RX[PN])"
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
    for pattern, volts in _NAMED_RAIL_VOLTAGES:
        if pattern.search(upper):
            return volts
    return None


def _leaf(name: str) -> str:
    # KiCad paths start with "/", while JLC uses "/" between aliases.
    return name.rsplit("/", 1)[-1] if name.startswith("/") else name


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
    return bool(_GROUND.match(_leaf(name)))


def is_power_or_supply_net(name: str) -> bool:
    leaf = _leaf(name)
    return bool(_SUPPLY.search(leaf))


def is_non_high_speed_net(name: str, *, has_complementary_mate: bool = False) -> bool:
    if is_unassigned_net_name(name) or is_ground_like_net(name) or is_power_or_supply_net(name):
        return True
    leaf = _leaf(name)
    if _INDICATOR.search(leaf) or _SENSE.search(leaf):
        return True
    if _SIDE.search(leaf) and not re.search(r"(?:GMII|RMII|GMAC)\d*[_-][RT]XD\d*$", leaf, re.I):
        return True
    return not has_complementary_mate and bool(
        _CONTROL.search(leaf) or (leaf.upper().endswith("_N") and not _FAST.search(leaf))
    )


def classify_high_speed_net_name(
    name: str, *, board_net_names: Collection[str] | None = None, marked: bool = False
) -> bool:
    if is_unassigned_net_name(name):
        return False
    mate = False
    if board_net_names:
        for match in _POLARITY.finditer(name):
            i = match.start()
            other = {"P": "N", "N": "P", "p": "n", "n": "p", "+": "-", "-": "+"}[name[i]]
            if name[:i] + other + name[i + 1 :] in board_net_names:
                mate = True
                break
    if is_non_high_speed_net(name, has_complementary_mate=mate):
        return False
    return marked or mate or bool(_FAST.search(_leaf(name)))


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

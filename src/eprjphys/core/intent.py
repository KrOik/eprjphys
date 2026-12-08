"""Structured power-intent.yaml schema and netlist-based draft generator."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

_POWER_NET_RE = re.compile(
    r"^(?:V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE)|[+-]?\d+(?:[._V]\d*)?V\d*|P\d+V\d*)",
    re.I,
)
_GND_NET_RE = re.compile(r"^(?:A|D|P)?GND\w*$|^VSS\w*$|^COM$", re.I)
_SOURCE_REF_RE = re.compile(r"^(?:U|J|CN|CON|P|L|Q)\d+", re.I)


@dataclass(slots=True)
class PowerRailIntent:
    net: str
    nominal_voltage_v: float | None = None
    max_current_a: float | None = None
    source_refs: list[str] = field(default_factory=list)
    load_refs: list[str] = field(default_factory=list)
    max_ir_drop_mv: float = 50.0
    confirmed: bool = False
    note: str = "Auto-drafted from netlist; verify voltage, current, and source/load roles."


@dataclass(slots=True)
class DevicePowerIntent:
    refdes: str
    dissipation_w: float | None = None
    theta_ja_c_per_w: float | None = None
    confirmed: bool = False
    note: str = "Optional package dissipation for coupled electro-thermal estimation."


@dataclass(slots=True)
class PowerIntent:
    schema_version: str = "0.1"
    ambient_temp_c: float = 25.0
    ground_nets: list[str] = field(default_factory=list)
    rails: list[PowerRailIntent] = field(default_factory=list)
    devices: list[DevicePowerIntent] = field(default_factory=list)

    def unconfirmed_count(self) -> int:
        return sum(1 for r in self.rails if not r.confirmed) + sum(
            1 for d in self.devices if not d.confirmed
        )


def _guess_voltage_from_net_name(net: str) -> float | None:
    match = re.search(r"(\d+)[V_.](\d+)?", net.upper())
    if not match:
        return None
    whole = match.group(1)
    frac = match.group(2)
    try:
        return float(f"{whole}.{frac}") if frac else float(whole)
    except ValueError:
        return None


def draft_power_intent_from_netlist(
    net_to_refs: dict[str, list[str]],
    ambient_temp_c: float = 25.0,
) -> PowerIntent:
    """Draft an editable power-intent structure from a net-to-refdes mapping.

    Every inferred rail stays `confirmed=False` until reviewed by an engineer.
    """
    ground_nets: list[str] = []
    rails: list[PowerRailIntent] = []

    for net in sorted(net_to_refs):
        refs = sorted(set(net_to_refs[net]))
        if _GND_NET_RE.match(net):
            ground_nets.append(net)
            continue
        if _POWER_NET_RE.match(net):
            source_candidates = [r for r in refs if _SOURCE_REF_RE.match(r)][:2]
            load_candidates = [r for r in refs if r not in source_candidates]
            rails.append(
                PowerRailIntent(
                    net=net,
                    nominal_voltage_v=_guess_voltage_from_net_name(net),
                    max_current_a=None,
                    source_refs=source_candidates,
                    load_refs=load_candidates,
                    confirmed=False,
                )
            )

    return PowerIntent(
        ambient_temp_c=ambient_temp_c,
        ground_nets=ground_nets,
        rails=rails,
        devices=[],
    )


def dump_power_intent(intent: PowerIntent, path: Path) -> None:
    """Serialize PowerIntent to human-readable YAML."""
    payload: dict[str, Any] = asdict(intent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def load_power_intent(path: Path) -> PowerIntent:
    """Load PowerIntent from a YAML file."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rails = [PowerRailIntent(**item) for item in raw.get("rails", [])]
    devices = [DevicePowerIntent(**item) for item in raw.get("devices", [])]
    return PowerIntent(
        schema_version=str(raw.get("schema_version", "0.1")),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        ground_nets=list(raw.get("ground_nets", [])),
        rails=rails,
        devices=devices,
    )

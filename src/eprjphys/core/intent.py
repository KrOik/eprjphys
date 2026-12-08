"""Structured power-intent.yaml schema and netlist/board draft generators."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import yaml

from eprjphys.core.payload import (
    PREC_A,
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    dumps_canonical_yaml,
    quantize_float,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from eprjphys.core.ir import BoardGeometry

_GND_NET_RE = re.compile(
    r"^(?:[ADP]?GND(?:_|\b|$)\w*|GND\w*|VSS\w*|COM)$",
    re.I,
)
_POWER_NET_RE = re.compile(
    r"^(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)\w*"
    r"|P\d+V\d*\w*"
    r"|SYS_\d+V\w*)",
    re.I,
)
_SOURCE_REF_RE = re.compile(r"^(?:U|J|CN|CON|P|L|FB|Q)\d+", re.I)
_CAP_REF_RE = re.compile(r"^C\d+", re.I)

# Priority for ranking suspected power sources: connectors -> inductors/FETs -> regulators/ICs.
_SOURCE_PRIORITY: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^(?:J|CN|CON|P)\d+", re.I), 0),
    (re.compile(r"^(?:L|FB|Q)\d+", re.I), 1),
    (re.compile(r"^U\d+", re.I), 2),
)

_VOLT_V_FRAC_RE = re.compile(r"(?<![0-9])(\d+)V(\d+)(?![0-9])", re.I)
_VOLT_DEC_V_RE = re.compile(r"(?<![0-9])(\d+\.\d+)V(?![A-Z0-9])", re.I)
_VOLT_INT_V_RE = re.compile(r"(?<![0-9])(\d+)V(?![A-Z0-9])", re.I)

_DEFAULT_RAIL_NOTE = "Auto-drafted from netlist; verify voltage, current, and source/load roles."
_AUTO_DRAFT_RAIL_NOTE_RE = re.compile(
    r"^Auto-drafted(?: \(\d+ decoupling cap\(s\) detected\)| from netlist); "
    r"verify voltage, current, and source/load roles\.$"
)
_DEFAULT_DEVICE_NOTE = "Optional package dissipation for coupled electro-thermal estimation."
_DEFAULT_MAX_IR_DROP_MV = 50.0


@dataclass(slots=True)
class PowerRailIntent:
    net: str
    nominal_voltage_v: float | None = None
    max_current_a: float | None = None
    source_refs: list[str] = field(default_factory=list)
    load_refs: list[str] = field(default_factory=list)
    max_ir_drop_mv: float = _DEFAULT_MAX_IR_DROP_MV
    confirmed: bool = False
    note: str = _DEFAULT_RAIL_NOTE
    decoupling_cap_refs: list[str] = field(default_factory=list)

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a canonical, compact dict omitting null/empty/boilerplate defaults."""
        out: dict[str, Any] = {"net": self.net}
        if self.nominal_voltage_v is not None:
            v = quantize_float(self.nominal_voltage_v, PREC_V)
            if v is not None:
                out["nominal_voltage_v"] = v
        if self.max_current_a is not None:
            i = quantize_float(self.max_current_a, PREC_A)
            if i is not None:
                out["max_current_a"] = i
        if self.source_refs:
            out["source_refs"] = sorted(dict.fromkeys(self.source_refs), key=_source_sort_key)
        if self.load_refs:
            out["load_refs"] = sorted(dict.fromkeys(self.load_refs))
        if self.decoupling_cap_refs:
            out["decoupling_cap_refs"] = sorted(dict.fromkeys(self.decoupling_cap_refs))
        drop_q = quantize_float(self.max_ir_drop_mv, PREC_MV)
        if drop_q is not None and drop_q != _DEFAULT_MAX_IR_DROP_MV:
            out["max_ir_drop_mv"] = drop_q
        if self.confirmed:
            out["confirmed"] = True
        note_clean = self.note.strip()
        if note_clean and (include_notes or not _AUTO_DRAFT_RAIL_NOTE_RE.match(note_clean)):
            out["note"] = note_clean
        return out


@dataclass(slots=True)
class DevicePowerIntent:
    refdes: str
    dissipation_w: float | None = None
    theta_ja_c_per_w: float | None = None
    confirmed: bool = False
    note: str = _DEFAULT_DEVICE_NOTE

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a canonical, compact dict omitting null/empty/boilerplate defaults."""
        out: dict[str, Any] = {"refdes": self.refdes}
        if self.dissipation_w is not None:
            p = quantize_float(self.dissipation_w, PREC_W)
            if p is not None:
                out["dissipation_w"] = p
        if self.theta_ja_c_per_w is not None:
            rth = quantize_float(self.theta_ja_c_per_w, PREC_TEMP_C)
            if rth is not None:
                out["theta_ja_c_per_w"] = rth
        if self.confirmed:
            out["confirmed"] = True
        note_clean = self.note.strip()
        if note_clean and (include_notes or note_clean != _DEFAULT_DEVICE_NOTE):
            out["note"] = note_clean
        return out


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

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a deterministic, compact dict suitable for canonical YAML/JSON."""
        out: dict[str, Any] = {
            "schema_version": self.schema_version,
            "ambient_temp_c": quantize_float(self.ambient_temp_c, PREC_TEMP_C) or 0.0,
        }
        if self.ground_nets:
            out["ground_nets"] = sorted(dict.fromkeys(self.ground_nets))
        if self.rails:
            out["rails"] = [
                r.to_compact_dict(include_notes=include_notes)
                for r in sorted(self.rails, key=lambda item: item.net)
            ]
        if self.devices:
            out["devices"] = [
                d.to_compact_dict(include_notes=include_notes)
                for d in sorted(self.devices, key=lambda item: item.refdes)
            ]
        return out


def is_ground_net_name(net: str) -> bool:
    """Return True if a net name matches common ground rail conventions."""
    return bool(_GND_NET_RE.match(net.strip()))


def is_power_net_name(net: str) -> bool:
    """Return True if a net name matches common DC power rail conventions."""
    cleaned = net.strip()
    if not cleaned or is_ground_net_name(cleaned):
        return False
    return bool(_POWER_NET_RE.match(cleaned))


def _guess_voltage_from_net_name(net: str) -> float | None:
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
        if 0.3 <= val <= 100.0:
            return val
    return None


def _source_sort_key(ref: str) -> tuple[int, str]:
    for pat, rank in _SOURCE_PRIORITY:
        if pat.match(ref):
            return (rank, ref)
    return (99, ref)


def draft_power_intent_from_netlist(
    net_to_refs: dict[str, list[str]],
    ambient_temp_c: float = 25.0,
) -> PowerIntent:
    """Draft an editable power-intent structure from a net-to-refdes mapping.

    Classifies ground nets, DC power rails, decoupling capacitors (`C*` bridged
    to ground), and suspected source (`U`/`J`/`L`/`Q`) vs load designators.
    Every inferred rail stays `confirmed=False` until reviewed by an engineer.
    """
    ground_nets: list[str] = []
    ground_refs: set[str] = set()

    for net in sorted(net_to_refs):
        if is_ground_net_name(net):
            ground_nets.append(net)
            ground_refs.update(net_to_refs[net])

    rails: list[PowerRailIntent] = []
    for net in sorted(net_to_refs):
        if is_ground_net_name(net):
            continue
        if not is_power_net_name(net):
            continue

        refs = sorted(set(net_to_refs[net]))
        decoupling_caps = [r for r in refs if _CAP_REF_RE.match(r) and r in ground_refs]
        decoupling_set = set(decoupling_caps)
        non_cap_refs = [r for r in refs if r not in decoupling_set]

        source_pool = sorted(
            (r for r in non_cap_refs if _SOURCE_REF_RE.match(r)),
            key=_source_sort_key,
        )
        source_candidates = source_pool[:2]
        source_set = set(source_candidates)
        load_candidates = [r for r in non_cap_refs if r not in source_set]

        note = "Auto-drafted from netlist; verify voltage, current, and source/load roles."
        if decoupling_caps:
            note = (
                f"Auto-drafted ({len(decoupling_caps)} decoupling cap(s) detected); "
                "verify voltage, current, and source/load roles."
            )

        rails.append(
            PowerRailIntent(
                net=net,
                nominal_voltage_v=_guess_voltage_from_net_name(net),
                max_current_a=None,
                source_refs=source_candidates,
                load_refs=load_candidates,
                confirmed=False,
                note=note,
                decoupling_cap_refs=decoupling_caps,
            )
        )

    return PowerIntent(
        ambient_temp_c=ambient_temp_c,
        ground_nets=ground_nets,
        rails=rails,
        devices=[],
    )


def draft_power_intent_from_board(
    board: BoardGeometry,
    ambient_temp_c: float = 25.0,
) -> PowerIntent:
    """Draft an editable `PowerIntent` directly from a parsed `BoardGeometry`.

    Reuses `draft_power_intent_from_netlist` over `board.net_to_refs()` while
    also retaining power/ground nets that exist in pours, traces, vias, or
    `board.nets` even if no component pads were attached. Every drafted rail
    and device strictly remains `confirmed=False`.
    """
    net_to_refs: dict[str, list[str]] = board.net_to_refs()

    # Ensure power/ground nets present in board geometry are not dropped when padless.
    known_nets: set[str] = set(board.nets.keys())
    known_nets.update(p.net for p in board.polygons if p.net)
    known_nets.update(t.net for t in board.traces if t.net)
    known_nets.update(v.net for v in board.vias if v.net)
    for net in sorted(known_nets):
        if net not in net_to_refs and (is_ground_net_name(net) or is_power_net_name(net)):
            net_to_refs[net] = []

    intent = draft_power_intent_from_netlist(net_to_refs, ambient_temp_c=ambient_temp_c)

    # Guarantee the unconfirmed invariant on all auto-drafted entries.
    for rail in intent.rails:
        rail.confirmed = False
    for dev in intent.devices:
        dev.confirmed = False
    return intent


def dump_power_intent(
    intent: PowerIntent,
    path: Path,
    *,
    include_notes: bool = False,
) -> None:
    """Serialize PowerIntent to compact, deterministic UTF-8 YAML (LF newlines)."""
    payload: dict[str, Any] = intent.to_compact_dict(include_notes=include_notes)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        dumps_canonical_yaml(payload),
        encoding="utf-8",
        newline="\n",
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


def pick_default_rail(
    board: BoardGeometry,
    intent: PowerIntent | Sequence[PowerRailIntent] | None = None,
) -> tuple[str, list[str], list[str], float, float]:
    """Select the best analyzable power rail with both copper geometry and >=2 unique pad refs.

    Pure shared helper matching `cli.main._pick_default_rail` so both CLI and
    HTTP/MCP layers can select the default rail without cross-layer imports.
    """
    if intent is None:
        rails: Sequence[PowerRailIntent] = draft_power_intent_from_board(board).rails
    elif isinstance(intent, PowerIntent):
        rails = intent.rails
    else:
        rails = intent

    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}

    for rail in rails:
        if rail.net not in copper_nets:
            continue
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes))
        if len(pad_refs) < 2:
            continue
        sources = [r for r in rail.source_refs if r in pad_refs] or [pad_refs[0]]
        sinks = [r for r in rail.load_refs if r in pad_refs and r not in sources]
        if not sinks:
            sinks = [r for r in pad_refs if r not in sources]
        if sources and sinks:
            return (
                rail.net,
                sources,
                sinks,
                float(rail.nominal_voltage_v if rail.nominal_voltage_v is not None else 3.3),
                float(rail.max_current_a if rail.max_current_a is not None else 1.0),
            )

    # Fallback: any net with copper and >=2 unique pad refs
    for net_name in sorted(copper_nets):
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes))
        if len(pad_refs) >= 2:
            return net_name, [pad_refs[0]], pad_refs[1:], 3.3, 1.0

    raise ValueError(
        "Could not auto-select a power net with copper geometry and at least two pad references. "
        "Pass --net, --source-refs, and --sink-refs explicitly."
    )

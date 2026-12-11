"""Structured power-intent.yaml schema and netlist/board draft generators."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import yaml

from eprjphys.core.payload import (
    PREC_A,
    PREC_MM,
    PREC_MV,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    dumps_canonical_yaml,
    quantize_float,
)
from eprjphys.core.thermal_packages import (
    estimate_power_dissipation_note,
    match_package_template,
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
_CONNECTOR_REF_PREFIX = r"(?:J|CN|CON|P|USB|FPC|DC|PWR|BAT|BT|XT)"
_INDUCTOR_FET_REF_PREFIX = r"(?:L|FB|Q)"
_REGULATOR_IC_REF_PREFIX = r"(?:U|VR|REG|IC)"
_SOURCE_REF_RE = re.compile(
    rf"^(?:{_CONNECTOR_REF_PREFIX}|{_INDUCTOR_FET_REF_PREFIX}|{_REGULATOR_IC_REF_PREFIX})\d+",
    re.I,
)
_CAP_REF_RE = re.compile(r"^C\d+", re.I)
_ACTIVE_DEVICE_REF_RE = re.compile(r"^(?:U|VR|REG|IC|Q)\d+", re.I)
_MOSFET_REF_RE = re.compile(r"^Q\d+", re.I)
_REGULATOR_ONLY_REF_RE = re.compile(r"^(?:VR|REG)\d+", re.I)
# Mechanical / test / fiducial / net-tie designators never carry a DC load.
_MECHANICAL_OR_TEST_REF_RE = re.compile(r"^(?:TP|MH|FID|PAD|MP|NT)\d*$|^H\d+$", re.I)

# Priority for ranking suspected power sources: connectors -> inductors/FETs -> regulators/ICs.
_SOURCE_PRIORITY: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(rf"^{_CONNECTOR_REF_PREFIX}\d+", re.I), 0),
    (re.compile(rf"^{_INDUCTOR_FET_REF_PREFIX}\d+", re.I), 1),
    (re.compile(rf"^{_REGULATOR_IC_REF_PREFIX}\d+", re.I), 2),
)

_VOLT_V_FRAC_RE = re.compile(r"(?<![0-9])(\d+)V(\d+)(?![0-9])", re.I)
_VOLT_DEC_V_RE = re.compile(r"(?<![0-9])(\d+\.\d+)V(?![A-Z0-9])", re.I)
_VOLT_INT_V_RE = re.compile(r"(?<![0-9])(\d+)V(?![A-Z0-9])", re.I)

# Canonical named rails (consulted only when no explicit numeric voltage is present).
_NAMED_RAIL_VOLTAGES: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"(?<![A-Z0-9])VBUS(?![A-Z])", re.I), 5.0),
    (re.compile(r"(?<![A-Z0-9])(?:V_?BATT?|BATT?)(?![A-Z])", re.I), 3.7),
    (re.compile(r"(?<![A-Z0-9])V(?:CC|DD)_?IO(?![A-Z])", re.I), 3.3),
)

_DEFAULT_RAIL_NOTE = "Auto-drafted from netlist; verify voltage, current, and source/load roles."
_NO_ACTIVE_LOAD_NOTE = (
    "No active DC load ref found; load_refs fall back to passive/mechanical refs ({refs}). "
    "Set load_refs/sink_currents explicitly before trusting IR-drop results."
)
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
    sink_currents: dict[str, float] = field(default_factory=dict)
    sink_weights: dict[str, float] = field(default_factory=dict)
    return_gnd_net: str | None = None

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
        if self.sink_currents:
            sc: dict[str, float] = {}
            for key in sorted(self.sink_currents):
                val_q = quantize_float(self.sink_currents[key], PREC_A)
                if val_q is not None:
                    sc[str(key)] = val_q
            if sc:
                out["sink_currents"] = sc
        if self.sink_weights:
            sw: dict[str, float] = {}
            for key in sorted(self.sink_weights):
                val_q = quantize_float(self.sink_weights[key], PREC_RATIO)
                if val_q is not None:
                    sw[str(key)] = val_q
            if sw:
                out["sink_weights"] = sw
        if self.return_gnd_net and self.return_gnd_net.strip():
            out["return_gnd_net"] = self.return_gnd_net.strip()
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
    layer: str | None = None
    footprint_size_mm: tuple[float, float] | None = None
    package_family: str | None = None
    theta_jb_c_per_w: float | None = None
    theta_jc_c_per_w: float | None = None
    heatsink_rth_c_per_w: float | None = None
    tj_max_c: float | None = None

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
        if self.package_family and self.package_family.strip():
            out["package_family"] = self.package_family.strip()
        if self.theta_jb_c_per_w is not None:
            rjb = quantize_float(self.theta_jb_c_per_w, PREC_TEMP_C)
            if rjb is not None:
                out["theta_jb_c_per_w"] = rjb
        if self.theta_jc_c_per_w is not None:
            rjc = quantize_float(self.theta_jc_c_per_w, PREC_TEMP_C)
            if rjc is not None:
                out["theta_jc_c_per_w"] = rjc
        if self.heatsink_rth_c_per_w is not None:
            rhs = quantize_float(self.heatsink_rth_c_per_w, PREC_TEMP_C)
            if rhs is not None:
                out["heatsink_rth_c_per_w"] = rhs
        if self.tj_max_c is not None:
            tjm = quantize_float(self.tj_max_c, PREC_TEMP_C)
            if tjm is not None:
                out["tj_max_c"] = tjm
        if self.layer and self.layer.strip():
            out["layer"] = self.layer.strip()
        if self.footprint_size_mm is not None and len(self.footprint_size_mm) == 2:
            fw = quantize_float(self.footprint_size_mm[0], PREC_MM)
            fh = quantize_float(self.footprint_size_mm[1], PREC_MM)
            if fw is not None and fh is not None and fw > 0.0 and fh > 0.0:
                out["footprint_size_mm"] = [fw, fh]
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
    stackup_preset: str | None = None

    def unconfirmed_count(self) -> int:
        return sum(1 for r in self.rails if not r.confirmed) + sum(
            1 for d in self.devices if not d.confirmed
        )

    def get_rail(self, net: str) -> PowerRailIntent | None:
        """Return the PowerRailIntent matching *net*, or None if not found."""
        for rail in self.rails:
            if rail.net == net:
                return rail
        return None

    def device_powers_dict(self) -> dict[str, float]:
        """Return `{refdes: dissipation_w}` for all devices with positive dissipation."""
        out: dict[str, float] = {}
        for dev in self.devices:
            if dev.dissipation_w is not None and float(dev.dissipation_w) > 0.0:
                out[dev.refdes] = float(dev.dissipation_w)
        return out

    def primary_ground_net(self) -> str | None:
        """Return the primary ground net name (preferring exact 'GND'), or None."""
        if not self.ground_nets:
            return None
        for g in self.ground_nets:
            if g.strip().upper() == "GND":
                return g
        return self.ground_nets[0]

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a deterministic, compact dict suitable for canonical YAML/JSON."""
        out: dict[str, Any] = {
            "schema_version": self.schema_version,
            "ambient_temp_c": quantize_float(self.ambient_temp_c, PREC_TEMP_C) or 0.0,
        }
        if self.stackup_preset and self.stackup_preset.strip():
            out["stackup_preset"] = self.stackup_preset.strip()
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
        return val if 0.3 <= val <= 100.0 else None
    for pattern, volts in _NAMED_RAIL_VOLTAGES:
        if pattern.search(upper):
            return volts
    return None


def _is_passive_or_mechanical_ref(ref: str) -> bool:
    """Return True for capacitors and mechanical/test pads that never act as DC loads."""
    return bool(_CAP_REF_RE.match(ref) or _MECHANICAL_OR_TEST_REF_RE.match(ref))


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
    to any ground net), and suspected sources ranked connectors
    (`J`/`CN`/`USB`/`FPC`/`DC`/`PWR`/`BAT`/...) -> `L`/`FB`/`Q` -> `U`/`VR`/`REG`/`IC`.
    Capacitors and mechanical/test pads (`TP`/`MH`/`FID`/`PAD`/`H`) are kept out
    of `load_refs` whenever an active load ref exists on the rail; otherwise they
    remain as a fallback with an explanatory note so the rail stays diagnosable.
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
        remaining = [r for r in non_cap_refs if r not in source_set]
        active_loads = [r for r in remaining if not _is_passive_or_mechanical_ref(r)]
        passive_loads = [r for r in remaining if _is_passive_or_mechanical_ref(r)]

        note = _DEFAULT_RAIL_NOTE
        if decoupling_caps:
            note = (
                f"Auto-drafted ({len(decoupling_caps)} decoupling cap(s) detected); "
                "verify voltage, current, and source/load roles."
            )
        if active_loads:
            load_candidates = active_loads
        else:
            # Keep passive/mechanical refs only as a diagnosable fallback.
            load_candidates = passive_loads
            if passive_loads:
                note = _NO_ACTIVE_LOAD_NOTE.format(refs=", ".join(passive_loads))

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

    # Auto-draft candidate power/active devices attached to power rails with matched 2R templates.
    power_attached_refs: set[str] = set()
    for rail in intent.rails:
        power_attached_refs.update(rail.source_refs)
        power_attached_refs.update(rail.load_refs)
        power_attached_refs.update(net_to_refs.get(rail.net, ()))

    pads_by_ref: dict[str, list[tuple[float, float]]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(
                (float(pad.width_mm), float(pad.height_mm))
            )

    comp_by_ref = {c.refdes: c for c in board.components if c.refdes}
    drafted_devices: list[DevicePowerIntent] = []
    for ref in sorted(power_attached_refs):
        if not _ACTIVE_DEVICE_REF_RE.match(ref):
            continue
        comp = comp_by_ref.get(ref)
        if comp is None or not comp.footprint.strip():
            continue
        ref_pads = pads_by_ref.get(ref, [])
        pad_count = len(ref_pads) if ref_pads else None
        has_large_center = False
        if len(ref_pads) >= 5:
            areas = sorted(w * h for w, h in ref_pads)
            median_area = areas[len(areas) // 2]
            if median_area > 0.0 and areas[-1] >= max(1.0, 2.5 * median_area):
                has_large_center = True
        tmpl = match_package_template(
            comp.footprint,
            pad_count=pad_count,
            has_large_center_pad=has_large_center,
        )
        if tmpl is None:
            continue
        if _MOSFET_REF_RE.match(ref):
            role = "mosfet"
        elif _REGULATOR_ONLY_REF_RE.match(ref):
            role = "ldo"
        else:
            role = "generic"
        drafted_devices.append(
            DevicePowerIntent(
                refdes=ref,
                dissipation_w=None,
                theta_ja_c_per_w=tmpl.theta_ja_ref_c_per_w,
                confirmed=False,
                note=estimate_power_dissipation_note(role=role, package_family=tmpl.package_family),
                layer=comp.layer or None,
                footprint_size_mm=tmpl.body_size_mm,
                package_family=tmpl.package_family,
                theta_jb_c_per_w=tmpl.theta_jb_c_per_w,
                theta_jc_c_per_w=tmpl.theta_jc_top_c_per_w,
                tj_max_c=tmpl.default_tj_max_c,
            )
        )
    intent.devices = drafted_devices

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


def _parse_rail_intent(item: dict[str, Any]) -> PowerRailIntent:
    data = dict(item)
    # Tolerate legacy/alias field names cleanly.
    if "load_currents" in data and "sink_currents" not in data:
        data["sink_currents"] = data.pop("load_currents")
    else:
        data.pop("load_currents", None)
    if "load_weights" in data and "sink_weights" not in data:
        data["sink_weights"] = data.pop("load_weights")
    else:
        data.pop("load_weights", None)
    if "sink_refs" in data and "load_refs" not in data:
        data["load_refs"] = data.pop("sink_refs")
    else:
        data.pop("sink_refs", None)

    raw_sc = data.get("sink_currents")
    if isinstance(raw_sc, dict):
        data["sink_currents"] = {str(k): float(v) for k, v in raw_sc.items() if v is not None}
    elif raw_sc is None:
        data["sink_currents"] = {}

    raw_sw = data.get("sink_weights")
    if isinstance(raw_sw, dict):
        data["sink_weights"] = {str(k): float(v) for k, v in raw_sw.items() if v is not None}
    elif raw_sw is None:
        data["sink_weights"] = {}

    return PowerRailIntent(**data)


def _parse_device_intent(item: dict[str, Any]) -> DevicePowerIntent:
    data = dict(item)
    raw_fp = data.get("footprint_size_mm")
    if isinstance(raw_fp, (list, tuple)) and len(raw_fp) == 2:
        data["footprint_size_mm"] = (float(raw_fp[0]), float(raw_fp[1]))
    elif raw_fp is not None:
        data["footprint_size_mm"] = None
    raw_pkg = data.get("package_family")
    if isinstance(raw_pkg, str):
        data["package_family"] = raw_pkg.strip() or None
    for float_key in (
        "dissipation_w",
        "theta_ja_c_per_w",
        "theta_jb_c_per_w",
        "theta_jc_c_per_w",
        "heatsink_rth_c_per_w",
        "tj_max_c",
    ):
        val = data.get(float_key)
        if val is not None:
            data[float_key] = float(val)
    return DevicePowerIntent(**data)


def load_power_intent(path: Path) -> PowerIntent:
    """Load PowerIntent from a YAML file."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rails = [_parse_rail_intent(item) for item in raw.get("rails", [])]
    devices = [_parse_device_intent(item) for item in raw.get("devices", [])]
    raw_preset = raw.get("stackup_preset")
    stackup_preset = (
        str(raw_preset).strip() if isinstance(raw_preset, str) and raw_preset.strip() else None
    )
    return PowerIntent(
        schema_version=str(raw.get("schema_version", "0.1")),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        ground_nets=list(raw.get("ground_nets", [])),
        rails=rails,
        devices=devices,
        stackup_preset=stackup_preset,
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

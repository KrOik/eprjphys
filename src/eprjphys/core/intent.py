"""Structured power-intent.yaml schema and netlist/board draft generators."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import yaml

from eprjphys.core.net_classification import (
    guess_voltage_from_net_name as _guess_voltage_from_net_name,
)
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
    from eprjphys.core.pinout import ProjectPinNetlist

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
DEFAULT_MAX_IR_DROP_MV = 50.0
UNIT_CURRENT_A = 1.0


@dataclass(slots=True)
class PowerRailIntent:
    net: str
    nominal_voltage_v: float | None = None
    max_current_a: float | None = None
    source_refs: list[str] = field(default_factory=list)
    load_refs: list[str] = field(default_factory=list)
    max_ir_drop_mv: float = DEFAULT_MAX_IR_DROP_MV
    confirmed: bool = False
    note: str = _DEFAULT_RAIL_NOTE
    decoupling_cap_refs: list[str] = field(default_factory=list)
    sink_currents: dict[str, float] = field(default_factory=dict)
    sink_weights: dict[str, float] = field(default_factory=dict)
    return_gnd_net: str | None = None
    role_source: str = "intent"
    voltage_inferred: bool = False
    budget_explicit: bool = False
    optional_load_refs: list[str] = field(default_factory=list)

    @property
    def has_drop_budget(self) -> bool:
        return self.budget_explicit or self.max_ir_drop_mv != DEFAULT_MAX_IR_DROP_MV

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
        if drop_q is not None and self.has_drop_budget:
            out["max_ir_drop_mv"] = drop_q
        if self.role_source != "intent":
            out["role_source"] = self.role_source
        if self.voltage_inferred:
            out["voltage_inferred"] = True
        if self.optional_load_refs:
            out["optional_load_refs"] = sorted(set(self.optional_load_refs))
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
class PhasePinSpec:
    refdes: str
    pins: list[str] = field(default_factory=list)
    resistance_ohm: float = 0
    offset_v: float = 0


_REGULATOR_KIND_ALIASES: dict[str, Literal["source", "ldo", "switcher", "isolated"]] = {
    "buck": "switcher",
    "boost": "switcher",
    "buck-boost": "switcher",
    "buck_boost": "switcher",
    "dcdc": "switcher",
    "dc-dc": "switcher",
    "switching": "switcher",
}


def normalize_regulator_kind(kind: str | None) -> str:
    """Normalize UI/user regulator kind aliases ('buck'/'boost' -> 'switcher')."""
    if kind is None:
        return ""
    cleaned = str(kind).strip().lower()
    return _REGULATOR_KIND_ALIASES.get(cleaned, cleaned)


@dataclass(slots=True)
class RegulatorIntent:
    refdes: str
    output_net: str
    voltage_v: float
    kind: Literal["source", "ldo", "switcher", "isolated"] = "source"
    input_net: str | None = None
    input_ground_net: str = "GND"
    output_ground_net: str = "GND"
    efficiency_pct: float = 100
    efficiency_curve: list[list[float]] = field(default_factory=list)
    quiescent_current_a: float = 0
    dropout_v: float = 0
    input_range_v: list[float] | None = None
    dc_accuracy_pct_or_v: str | float | None = None
    load_line_ohm: float = 0
    loop_bandwidth_hz: float = 1e5
    sense_pins: list[str] = field(default_factory=list)
    ground_sense_pins: list[str] = field(default_factory=list)
    mesh_sense_points: list[list[str]] = field(default_factory=list)
    phases: list[PhasePinSpec] = field(default_factory=list)
    confirmed: bool = False

    def __post_init__(self):
        self.kind = normalize_regulator_kind(self.kind)  # type: ignore[assignment]
        self.phases = [PhasePinSpec(**p) if isinstance(p, dict) else p for p in self.phases]
        if self.kind not in ("source", "ldo", "switcher", "isolated") or not self.voltage_v:
            raise ValueError("Invalid regulator kind or voltage")
        if self.kind != "source" and not self.input_net:
            raise ValueError("Converter requires input_net")
        if not 0 < self.efficiency_pct <= 100 or self.load_line_ohm < 0:
            raise ValueError("Check efficiency and load line")
        if self.loop_bandwidth_hz <= 0 or min(self.quiescent_current_a, self.dropout_v) < 0:
            raise ValueError("Invalid loop bandwidth, quiescent current or dropout")
        if any(p.resistance_ohm < 0 for p in self.phases):
            raise ValueError("Phase resistance must be nonnegative")
        if self.input_range_v is not None and (
            len(self.input_range_v) != 2 or self.input_range_v[0] >= self.input_range_v[1]
        ):
            raise ValueError("Expected increasing input voltage limits")
        if any(
            len(p) != 2 or not 0 < p[1] <= 100 or p[0] < 0 for p in self.efficiency_curve
        ) or any(
            a[0] >= b[0]
            for a, b in zip(self.efficiency_curve, self.efficiency_curve[1:], strict=False)
        ):
            raise ValueError("Expected increasing currents and efficiencies in (0, 100]")
        if (
            self.kind not in {"source", "isolated"}
            and self.input_ground_net != self.output_ground_net
        ):
            raise ValueError("Independent returns require an isolated converter")

    def accuracy_mv(self):
        value = self.dc_accuracy_pct_or_v
        if value is None:
            return None
        if str(value).endswith("%"):
            mv = abs(self.voltage_v) * float(value[:-1]) * 10
        else:
            mv = float(str(value).rstrip("Vv")) * 1000
        if not 0 <= mv < float("inf"):
            raise ValueError("DC accuracy must be a nonnegative finite magnitude")
        return mv


@dataclass(slots=True)
class PinGroup:
    pins: list[str]
    current_a: float
    ground_pins: list[str] = field(default_factory=list)


@dataclass(slots=True)
class LoadStep:
    step_a: float
    slew_a_per_us: float

    def __post_init__(self):
        if not self.step_a or self.slew_a_per_us <= 0:
            raise ValueError("Specify a nonzero load step and positive slew rate")


@dataclass(slots=True)
class LoadGroupIntent:
    refdes: str
    net: str
    current_a: float = 0
    ground_net: str = "GND"
    pin_groups: list[PinGroup] = field(default_factory=list)
    total_tolerance: float | list[float] | str | None = None
    dc_tolerance: float | list[float] | str | None = None
    ac_tolerance: float | list[float] | str | None = None
    load_step: LoadStep | None = None
    confirmed: bool = False

    def __post_init__(self):
        self.pin_groups = [PinGroup(**p) if isinstance(p, dict) else p for p in self.pin_groups]
        if isinstance(self.load_step, dict):
            self.load_step = LoadStep(**self.load_step)
        if self.pin_groups:
            self.current_a = sum(p.current_a for p in self.pin_groups)
        if self.current_a < 0 or any(p.current_a < 0 for p in self.pin_groups):
            raise ValueError("Specify positive load magnitudes, including on negative rails")


def split_load_across_nets(load: LoadGroupIntent, weights: dict[str, float]):
    total = sum(weights.values())
    if total <= 0 or min(weights.values()) < 0:
        raise ValueError("Need positive total load weight")
    return [
        replace(
            load,
            net=net,
            current_a=load.current_a * w / total,
            pin_groups=[replace(g, current_a=g.current_a * w / total) for g in load.pin_groups],
            load_step=replace(load.load_step, step_a=load.load_step.step_a * w / total)
            if load.load_step
            else None,
        )
        for net, w in weights.items()
        if w > 0
    ]


@dataclass(slots=True)
class SeriesLinkIntent:
    refdes: str
    input_net: str
    output_net: str
    resistance_ohm: float = 0
    esl_h: float = 0
    spice: str | None = None
    diode: str | None = None
    confirmed: bool = False

    def __post_init__(self):
        if self.input_net == self.output_net or min(self.resistance_ohm, self.esl_h) < 0:
            raise ValueError("A series link needs distinct nets and passive impedances")

    @classmethod
    def from_dict(cls, raw: SeriesLinkIntent | Mapping[str, Any]) -> SeriesLinkIntent:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError(f"Expected SeriesLinkIntent or mapping, got {type(raw).__name__}")
        refdes = str(raw.get("refdes") or "").strip()
        input_net_raw = raw.get("input_net")
        if input_net_raw is None or not str(input_net_raw).strip():
            input_net_raw = raw.get("net_a")
        output_net_raw = raw.get("output_net")
        if output_net_raw is None or not str(output_net_raw).strip():
            output_net_raw = raw.get("net_b")
        input_net = str(input_net_raw or "").strip()
        output_net = str(output_net_raw or "").strip()

        if raw.get("resistance_ohm") is not None:
            resistance_ohm = float(raw["resistance_ohm"])
        elif raw.get("dcr_ohm") is not None:
            resistance_ohm = float(raw["dcr_ohm"])
        elif raw.get("r_mohm") is not None:
            resistance_ohm = float(raw["r_mohm"]) * 1e-3
        else:
            resistance_ohm = 0.0

        if raw.get("esl_h") is not None:
            esl_h = float(raw["esl_h"])
        elif raw.get("esl_nh") is not None:
            esl_h = float(raw["esl_nh"]) * 1e-9
        else:
            esl_h = 0.0

        return cls(
            refdes=refdes,
            input_net=input_net,
            output_net=output_net,
            resistance_ohm=resistance_ohm,
            esl_h=esl_h,
            spice=raw.get("spice"),
            diode=raw.get("diode"),
            confirmed=bool(raw.get("confirmed", False)),
        )


@dataclass(slots=True)
class BuckSpec:
    refdes: str
    input_net: str
    output_net: str
    efficiency: float | None = None
    quiescent_current_a: float = 0.0

    def __post_init__(self):
        if self.efficiency is not None and not 0 < self.efficiency <= 1:
            raise ValueError("Efficiency must be in (0, 1]")
        if self.quiescent_current_a < 0 or self.input_net == self.output_net:
            raise ValueError("Invalid switching regulator")


@dataclass(slots=True)
class BoostSpec(BuckSpec):
    pass


@dataclass(slots=True)
class PowerIntent:
    schema_version: str = "0.2"
    ambient_temp_c: float = 25.0
    ground_nets: list[str] = field(default_factory=list)
    rails: list[PowerRailIntent] = field(default_factory=list)
    devices: list[DevicePowerIntent] = field(default_factory=list)
    stackup_preset: str | None = None

    regulators: list[RegulatorIntent] = field(default_factory=list)
    loads: list[LoadGroupIntent] = field(default_factory=list)
    series_links: list[SeriesLinkIntent] = field(default_factory=list)
    models: dict[str, Any] = field(default_factory=dict)
    analysis: dict[str, Any] = field(default_factory=dict)
    provenance: list[str] = field(default_factory=list)
    dismissed_items: dict[str, str] = field(default_factory=dict)
    c_at_bias: dict[str, float] = field(default_factory=dict)
    bucks: list[BuckSpec] = field(default_factory=list)
    boosts: list[BoostSpec] = field(default_factory=list)

    @property
    def auto_inferred(self) -> bool:
        """True only for an offline draft, not for ordinary v0.1/v0.2 user declarations."""
        inference = self.analysis.get("inference")
        return isinstance(inference, dict) and inference.get("method") == "auto_power_v1"

    def unconfirmed_count(self) -> int:
        return sum(
            1
            for r in (*self.rails, *self.regulators, *self.loads, *self.series_links)
            if not r.confirmed
        ) + sum(1 for d in self.devices if not d.confirmed)

    def get_rail(self, net: str) -> PowerRailIntent | None:
        """Return the PowerRailIntent matching *net*, or None if not found."""
        for rail in self.rails:
            if rail.net == net:
                return rail
        return None

    def with_declared_loads(self) -> PowerIntent:
        """Project source and load declarations into a rail view for PDN studies."""
        if not (self.regulators or self.loads):
            return self
        rails = {r.net: r for r in self.rails}
        for source in self.regulators:
            net = source.output_net
            rail = rails.get(net, PowerRailIntent(net))
            rails[net] = replace(
                rail,
                nominal_voltage_v=rail.nominal_voltage_v or source.voltage_v,
                source_refs=rail.source_refs or [source.refdes],
                return_gnd_net=rail.return_gnd_net or source.output_ground_net,
            )
        currents: dict[str, dict[str, float]] = {}
        for load in self.loads:
            sinks = currents.setdefault(load.net, {})
            sinks[load.refdes] = sinks.get(load.refdes, 0.0) + load.current_a
        for net, sinks in currents.items():
            rail = rails.get(net, PowerRailIntent(net))
            declared = {**sinks, **rail.sink_currents}
            rails[net] = replace(
                rail,
                max_current_a=rail.max_current_a or sum(declared.values()),
                load_refs=sorted(set(rail.load_refs) | set(declared)),
                sink_currents=declared,
            )
        if self.auto_inferred:
            # Reflected converter and series currents are a projection, not independent sinks.
            for net, flow in self.analysis["inference"].get("load_flow_a", {}).items():
                rail = rails.get(net)
                if rail is not None and not rail.confirmed:
                    sinks = {**flow, **rail.sink_currents}
                    rails[net] = replace(
                        rail, max_current_a=sum(sinks.values()) or None, sink_currents=sinks
                    )
        bucks = list(self.bucks)
        boosts = list(self.boosts)
        explicit_outputs = {c.output_net for c in (*bucks, *boosts)}
        switchers = [
            s
            for s in self.regulators
            if s.kind == "switcher"
            and s.input_net
            and s.input_net != s.output_net
            and s.output_net not in explicit_outputs
            and s.input_net in rails
            and s.output_net in rails
        ]
        if switchers:
            loaded = {n for n, r in rails.items() if r.max_current_a is not None}
            loaded |= {c.input_net for c in (*bucks, *boosts)}
            changed = True
            while changed:
                changed = False
                for s in switchers:
                    if s.output_net in loaded and s.input_net not in loaded:
                        loaded.add(s.input_net)
                        changed = True
            seen_outputs = set(explicit_outputs)
            for s in switchers:
                if s.output_net not in loaded or s.output_net in seen_outputs:
                    continue
                vin = abs(rails[s.input_net].nominal_voltage_v or 0.0)
                vout = abs(rails[s.output_net].nominal_voltage_v or 0.0)
                if not vin or not vout or vin == vout:
                    continue
                spec_cls = BoostSpec if vout > vin else BuckSpec
                spec = spec_cls(
                    refdes=s.refdes,
                    input_net=s.input_net,
                    output_net=s.output_net,
                    efficiency=s.efficiency_pct / 100.0,
                    quiescent_current_a=s.quiescent_current_a,
                )
                (boosts if vout > vin else bucks).append(spec)
                seen_outputs.add(s.output_net)
        return replace(self, rails=list(rails.values()), bucks=bucks, boosts=boosts)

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
        for key in ("regulators", "loads", "series_links", "bucks", "boosts"):
            if entries := getattr(self, key):
                out[key] = [
                    {k: v for k, v in asdict(e).items() if v is not None and v != []}
                    for e in entries
                ]
        for key in ("models", "analysis", "provenance", "dismissed_items", "c_at_bias"):
            if data := getattr(self, key):
                out[key] = data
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

        voltage = _guess_voltage_from_net_name(net)
        rails.append(
            PowerRailIntent(
                net=net,
                nominal_voltage_v=voltage,
                max_current_a=None,
                source_refs=source_candidates,
                load_refs=load_candidates,
                role_source="heuristic",
                voltage_inferred=voltage is not None,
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


def _attach_power_tree(intent, board, parts):
    from .power_draft import infer_power

    plan = infer_power(board, parts)
    existing = {r.net: r for r in intent.rails}
    for row in plan.rails:
        net = row["net"]
        previous = existing.get(net)
        if previous and previous.role_source in {"schematic", "pcb_topology"}:
            row["role_source"] = previous.role_source
        existing[net] = PowerRailIntent(**row)
    intent.rails = [existing[n] for n in sorted(existing)]
    intent.ground_nets = sorted(set(intent.ground_nets) | set(plan.ground_nets))
    intent.regulators = [RegulatorIntent(**r) for r in plan.regulators]
    intent.loads = [LoadGroupIntent(**r) for r in plan.loads]
    intent.series_links = [SeriesLinkIntent.from_dict(r) for r in plan.series_links]
    intent.analysis = plan.analysis
    intent.models = plan.models
    intent.provenance = plan.provenance
    return intent


def draft_power_intent_from_pinout(pinout: ProjectPinNetlist) -> PowerIntent:
    """Draft from a named schematic, without pretending to know physical copper routes."""
    from .topology_parts import fuse_parts

    parts = fuse_parts(pinout, None)
    mapping = {}
    for part in parts.values():
        for pin in part.pins:
            if pin.net and not pin.no_connect:
                mapping.setdefault(pin.net, []).append(part.ref)
    return _attach_power_tree(draft_power_intent_from_netlist(mapping), None, parts)


def draft_power_intent_from_board(
    board: BoardGeometry,
    ambient_temp_c: float = 25.0,
    *,
    pinout: ProjectPinNetlist | None = None,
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
    if board.pads:
        from .topology import refine_draft_boundaries

        parts = refine_draft_boundaries(board, intent, pinout)
        _attach_power_tree(intent, board, parts)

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


def dumps_power_intent_yaml(
    intent: PowerIntent,
    *,
    include_notes: bool = False,
) -> str:
    """Serialize PowerIntent to compact, deterministic UTF-8 YAML text (LF newlines)."""
    payload: dict[str, Any] = intent.to_compact_dict(include_notes=include_notes)
    return dumps_canonical_yaml(payload)


def dump_power_intent(
    intent: PowerIntent,
    path: Path,
    *,
    include_notes: bool = False,
) -> None:
    """Serialize PowerIntent to compact, deterministic UTF-8 YAML (LF newlines)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        dumps_power_intent_yaml(intent, include_notes=include_notes),
        encoding="utf-8",
        newline="\n",
    )


def _parse_rail_intent(item: dict[str, Any]) -> PowerRailIntent:
    data = dict(item)
    data["confirmed"] = data.get("confirmed") is True
    data.setdefault("budget_explicit", data.get("max_ir_drop_mv") is not None)
    if data.get("max_ir_drop_mv") is None:
        data.pop("max_ir_drop_mv", None)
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
    data["confirmed"] = data.get("confirmed") is True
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


def _parse_regulator_intent(item: dict[str, Any]) -> RegulatorIntent:
    data = dict(item)
    if "kind" in data:
        raw_kind = data["kind"]
        if isinstance(raw_kind, str) and not raw_kind.strip():
            data["kind"] = "switcher" if data.get("input_net") else "source"
        else:
            data["kind"] = normalize_regulator_kind(raw_kind)
    data["confirmed"] = data.get("confirmed") is True
    for float_key in (
        "voltage_v",
        "efficiency_pct",
        "quiescent_current_a",
        "dropout_v",
        "load_line_ohm",
        "loop_bandwidth_hz",
    ):
        if float_key in data and data[float_key] is not None:
            data[float_key] = float(data[float_key])
    return RegulatorIntent(**data)


def load_power_intent(path: Path) -> PowerIntent:
    """Load PowerIntent from a YAML file."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return power_intent_from_dict(raw)


def power_intent_from_dict(raw: dict[str, Any]) -> PowerIntent:
    rails = [_parse_rail_intent(item) for item in (raw.get("rails") or [])]
    devices = [_parse_device_intent(item) for item in (raw.get("devices") or [])]
    raw_preset = raw.get("stackup_preset")
    stackup_preset = (
        str(raw_preset).strip() if isinstance(raw_preset, str) and raw_preset.strip() else None
    )
    raw_dismissed = raw.get("dismissed_items") or {}
    raw_c_at_bias = raw.get("c_at_bias") or {}
    raw_models = dict(raw.get("models") or {})
    if isinstance(raw_models.get("capacitors"), Mapping):
        from .component_models import normalize_capacitor_model_dict

        norm_caps: dict[str, Any] = {}
        for cap_key, cap_val in raw_models["capacitors"].items():
            if isinstance(cap_val, Mapping):
                norm_caps[str(cap_key)] = normalize_capacitor_model_dict(cap_val)
            else:
                norm_caps[str(cap_key)] = cap_val
        raw_models["capacitors"] = norm_caps
    return PowerIntent(
        schema_version=str(raw.get("schema_version") or "0.1"),
        ambient_temp_c=float(
            25.0 if raw.get("ambient_temp_c") is None else raw.get("ambient_temp_c", 25.0)
        ),
        ground_nets=list(raw.get("ground_nets") or []),
        rails=rails,
        devices=devices,
        stackup_preset=stackup_preset,
        regulators=[_parse_regulator_intent(i) for i in (raw.get("regulators") or [])],
        loads=[LoadGroupIntent(**i) for i in (raw.get("loads") or [])],
        series_links=[SeriesLinkIntent.from_dict(i) for i in (raw.get("series_links") or [])],
        models=raw_models,
        analysis=dict(raw.get("analysis") or {}),
        provenance=list(raw.get("provenance") or []),
        dismissed_items={str(k): str(v) for k, v in raw_dismissed.items()},
        c_at_bias={str(k): float(v) for k, v in raw_c_at_bias.items() if v is not None},
        bucks=[BuckSpec(**i) for i in (raw.get("bucks") or [])],
        boosts=[BoostSpec(**i) for i in (raw.get("boosts") or [])],
    )


parse_power_intent_dict = power_intent_from_dict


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
                float(rail.max_current_a if rail.max_current_a is not None else UNIT_CURRENT_A),
            )

    # Fallback: any net with copper and >=2 unique pad refs
    for net_name in sorted(copper_nets):
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes))
        if len(pad_refs) >= 2:
            return net_name, [pad_refs[0]], pad_refs[1:], 3.3, UNIT_CURRENT_A

    raise ValueError(
        "Could not auto-select a power net with copper geometry and at least two pad references. "
        "Pass --net, --source-refs, and --sink-refs explicitly."
    )

"""GND noise aggressor, victim, and port identification helpers."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np
from shapely.geometry import Point

from eprjphys.core.component_catalog import ComponentSpecMatch, match_component_spec
from eprjphys.core.intent import (
    PowerIntent,
    draft_power_intent_from_board,
    is_ground_net_name,
)
from eprjphys.core.interface_profiles import (
    match_interface_profile,
    match_interface_profile_for_component,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, TraceSegment
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    guess_voltage_from_net_name,
    is_config_or_control_net,
    is_ground_like_net,
    is_switching_power_node_name,
    is_unassigned_net_name,
    require_assigned_net,
)
from eprjphys.core.pinout import ProjectPinNetlist, natural_sort_key
from eprjphys.solvers.gnd_decap_helpers import (
    _CAP_REF_RE,
    _IND_FP_RE,
    _IND_VAL_RE,
    _MAGNETICS_HINT_RE,
    _MOSFET_REF_RE,
    ConfidenceLevel,
    DecapElement,
    _comp_fp_val_text,
    _enrich_components_with_pinout,
    _is_capacitor_component,
    _is_dc_supply_rail_net,
    _is_mechanical_component,
    _is_passive_by_footprint,
    _is_phase_node_name,
    _mount_decaps,
    auto_detect_decaps,
    is_connector_component,
)
from eprjphys.solvers.mesh_geometry import pad_copper_layer, to_polygon_geom

__all__ = [
    "AggressorKind",
    "DEFAULT_MAX_AC_CELLS",
    "GndNoiseIdentification",
    "GndPortCache",
    "GndReturnScanConfig",
    "NoiseAggressorSpec",
    "NoiseVictimSpec",
    "VictimKind",
    "WaveformMode",
    "WaveformSource",
    "auto_identify_gnd_noise_setup",
    "parse_resistance_ohms",
]


DEFAULT_MAX_AC_CELLS: int = 30_000


AggressorKind = Literal["switching_power", "high_speed_io", "transient_load", "custom"]


VictimKind = Literal["analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom"]


WaveformMode = Literal["trapezoid", "unit_ac", "single_tone"]


WaveformSource = Literal[
    "datasheet_catalog",
    "interface_profile",
    "power_tree_derived",
    "intent",
    "heuristic_default",
    "user",
]


_CLASS_D_HINT_RE = re.compile(
    r"\b(?:TPA311\d|TPA312\d|PAM8403|PAM8610|MAX98357|HT6872|NS4150|CS8508|CLASS[-_ ]?D)\b",
    re.I,
)


_RELAY_SOLENOID_HINT_RE = re.compile(
    r"\b(?:ULN2003|ULN2803|DRV8801|DRV103|RELAY|SOLENOID|COIL_DRV)\b",
    re.I,
)


_ACTIVE_CLOCK_DRV_RE = re.compile(
    r"\b(?:SI5351|SI534\d|PI6C557|CDCLVC\d+|LMK0\d+|NB3N\d+|ICS5\d+|TCXO|XO_?OSC|OSC_?ACTIVE)\b",
    re.I,
)


_FREQ_TEXT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(k|M|G)\s*Hz", re.I)


_ANALOG_HINT_RE = re.compile(
    r"(?:ADC|DAC|VREF|AREF|AIN\d*|AOUT\d*|OPAMP|OPA|INA|AMP|LNA|MIC|AUDIO|SPK|LINE_?IN|"
    r"HP_[LR]|LOUT|LPA|CODEC|SENSE|SNS|THERM|NTC|RTD|AGND|AVCC|AVDD|VSSA|VDDA|COMP|SENSOR|IMU|AFE)",
    re.I,
)


_CLOCK_PLL_RE = re.compile(
    r"(?:XTAL|OSC|PLL|CLK_?IN|HSE|LSE|TCXO|VCXO|MCO|REFCLK|SYNTH|VCO)",
    re.I,
)


_ACTIVE_REF_RE = re.compile(
    r"^(?:U|IC|VR|REG|MCU|CPU|SOC|PHY|FPGA|AR|OP|Q|M|MOS|VT)(?:\d+|\?)",
    re.I,
)


_THERMISTOR_REF_RE = re.compile(r"^(?:NTC|RT|TH|RTD)(?:\d+|\?)", re.I)


_VICTIM_ACTIVE_RE = re.compile(
    r"^(?:U|IC|VR|REG|MCU|CPU|SOC|PHY|FPGA|AR|OP)(?:\d+|\?)",
    re.I,
)


_TESTPOINT_REF_RE = re.compile(r"^(?:TP|TEST|PROBE|MP)(?:\d+|\?|$)", re.I)


_TESTPOINT_DESC_RE = re.compile(r"TEST[_\- ]?POINT|测试点|探针点|\bTP\d+\b", re.I)


_RESISTOR_REF_RE = re.compile(r"^R(?:N|P|A)?(?:\d+|\?|$)", re.I)


_DIODE_ESD_REF_RE = re.compile(r"^(?:D|VD|ZD|DZ|TVS|ESD|VR_ESD)(?:\d+|\?|$)", re.I)


_LOAD_SWITCH_HINT_RE = re.compile(
    r"(?:MT9700|SY6280|TPS20\d{2}|AP21[45]1|AP228\d|MIC20\d{2}|SGM25\d{2}|CH217)",
    re.I,
)


_POWER_INDUCTOR_REF_RE = re.compile(r"^L(?:\d+|\?|$)", re.I)


_FERRITE_BEAD_REF_RE = re.compile(r"^(?:FB|BL|BEAD)(?:\d+|\?|$)", re.I)


_TACTILE_SWITCH_REF_RE = re.compile(r"^(?:SW|KEY|BTN|K|S|RLY|RELAY)(?:\d+|\?|$)", re.I)


_LED_REF_RE = re.compile(r"^(?:LED|DS)(?:\d+|\?|$)", re.I)


_LETTERED_MOSFET_REF_RE = re.compile(r"^Q[A-Z]{1,4}\d*$", re.I)


_MOSFET_FP_RE = re.compile(
    r"(?:PDFN|DFN-?5|SO-?8FL|TO-?252|TO-?263|TO-?220|TOLL|DIRECTFET|SOT-?23|MOS|POWERPAK|LFPAK|D2?PAK)",
    re.I,
)


_IC_REF_RE = re.compile(r"^(?:U|IC|VR|REG)(?:\d+|\?)", re.I)


_LDO_REF_RE = re.compile(r"^LDO(?:\d+|\?|$)", re.I)


_LDO_HINT_RE = re.compile(
    r"(?:(?:^|[^A-Z0-9])LDO(?:$|[^A-Z0-9]|\d)|AMS1117|LM1117|TLV1117|NCP1117|AZ1117|XC6206|ME6211|"
    r"RT9013|RT9193|AP2112|AP73\d{2}|MIC52\d{2}|LP2985|LP5907|TLV7\d{2}|TPS7\d{2,4}|HT73\d{2}|78M?05|78L05)",
    re.I,
)


_SWITCHER_PART_HINT_RE = re.compile(
    r"(?:(?:^|[^A-Z0-9])(?:BUCK|BOOST|SWITCHER)(?:$|[^A-Z0-9]|\d)|DC[-_/]?DC|TPS5\d+|TPS6\d+|"
    r"LM2596|LM2576|LM267\d|MP1\d{3}|MP2\d{3}|SY8\d{3}|JW5\d{3}|MT2492|MT3608|TLV62\d+|AOZ\d+|"
    r"XL1509|XL40\d+|ETA\d+|SCT2\d+|RT82\d+|SX1308|IP2368|降压|升压|升降压|开关稳压|开关电源)",
    re.I,
)


_XTAL_REF_RE = re.compile(r"^(?:Y|X)(?:\d+|\?)", re.I)


_ANALOG_DIFF_NET_RE = re.compile(
    r"(?:^|[_.\-])(?:ADC_?IN|DAC[LR]|AIN\d*|AOUT\d*|ISNS\d*|VSNS\d*|MIC\d*|SPK\d*|"
    r"LINE_?[LR]|OUT_?[LR]|TS\d*|BAD|BT|VREF|AREF|SHUNT)(?:[_.\-]?[PN\d]|[+-])?$",
    re.I,
)


_NET_TIE_REF_RE = re.compile(r"^(?:NT|JP|R)(?:\d+|\?)", re.I)


_JUMPER_FUSE_REF_RE = re.compile(r"^(?:NT|JP|F|PTC)(?:\d+|\?|$)", re.I)


_RES_VALUE_RE = re.compile(
    r"^\s*(?:"
    r"(\d+(?:\.\d+)?)\s*(m|k|meg|M)?\s*(?:r|R|Ω|ω|ohm|ohms)?|"
    r"(\d+)\s*(r|R|k|K|m|M)\s*(\d+)"
    r")\s*$"
)


def _is_mosfet_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for numbered (Q1/M1) or lettered (QLB/QLT/QRB/QRT) power transistors."""
    r = ref.strip()
    if _MOSFET_REF_RE.match(r):
        return True
    if _LETTERED_MOSFET_REF_RE.match(r) and comp is not None:
        fp = str(comp.footprint_name or comp.footprint or "").strip()
        return bool(fp and _MOSFET_FP_RE.search(fp))
    return False


def _is_testpoint_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for test points (TP*, TEST*, PROBE*) which are passive probe pads."""
    if _TESTPOINT_REF_RE.match(ref.strip()):
        return True
    if comp is None:
        return False
    desc = " ".join(
        str(getattr(comp, attr, "") or "")
        for attr in ("value", "footprint", "footprint_name", "part_class")
    )
    return bool(desc and _TESTPOINT_DESC_RE.search(desc))


def _is_ldo_component(
    ref: str,
    comp: Component | None = None,
    ldo_refs: set[str] | None = None,
    spec: ComponentSpecMatch | None = None,
    *,
    spec_resolved: bool = False,
) -> bool:
    """Return True for linear regulators (LDOs) which do not inject high-di/dt inductor ripple."""
    if ldo_refs and ref in ldo_refs:
        return True
    if _LDO_REF_RE.match(ref.strip()):
        return True
    if comp is None:
        return False
    eff_spec = spec if spec_resolved else match_component_spec(component=comp)
    if eff_spec is not None:
        if eff_spec.category == "ldo" or (eff_spec.topology or "").lower() in {
            "ldo",
            "ldo_negative",
            "linear_charger",
        }:
            return True
        if eff_spec.category in {"power_regulator", "motor_gate_driver", "charger_pmic"}:
            return False
    desc = " ".join(
        str(getattr(comp, attr, "") or "")
        for attr in ("value", "footprint", "footprint_name", "part_class")
    )
    return bool(desc and _LDO_HINT_RE.search(desc))


def parse_resistance_ohms(value_text: str) -> float | None:
    """Parse a resistor value string (e.g. ``'10k'``, ``'10kΩ'``, ``'4k7'``) into Ohms."""
    text = (value_text or "").strip()
    if not text:
        return None
    m = _RES_VALUE_RE.match(text)
    if not m:
        return None
    scale_map = {"m": 1.0e-3, "k": 1.0e3, "meg": 1.0e6}
    if m.group(1) is not None:
        num = float(m.group(1))
        raw_prefix = m.group(2) or ""
        if raw_prefix == "M" or raw_prefix.lower() == "meg":
            mult = 1.0e6
        elif raw_prefix.lower() in scale_map:
            mult = scale_map[raw_prefix.lower()]
        else:
            mult = 1.0
        return num * mult
    whole = m.group(3) or "0"
    sep = m.group(4) or "R"
    frac = m.group(5) or "0"
    val = float(f"{whole}.{frac}")
    if sep in ("k", "K"):
        return val * 1.0e3
    if sep == "M":
        return val * 1.0e6
    if sep == "m":
        return val * 1.0e-3
    return val


def _confidence_level_from_score(score: float) -> ConfidenceLevel:
    if score >= 0.85:
        return "high"
    if score >= 0.70:
        return "medium"
    return "low"


@dataclass(slots=True)
class NoiseAggressorSpec:
    """One noise-current injection port on copper GND."""

    port_id: str
    label: str
    kind: AggressorKind
    layer: str
    x_mm: float
    y_mm: float
    refdes: str = ""
    pin: str = ""
    associated_net: str = ""
    enabled: bool = True
    waveform: WaveformMode = "trapezoid"
    current_peak_a: float = 0.5
    fundamental_hz: float = 1.0e6
    rise_time_ns: float = 5.0
    duty_cycle: float = 0.5
    confidence: float = 0.85
    confidence_level: ConfidenceLevel | None = None
    waveform_assumed: bool = False
    waveform_source: WaveformSource = "user"
    waveform_confidence: ConfidenceLevel | None = None
    waveform_basis: str = ""
    part_family: str = ""
    datasheet_ref: str = ""
    aggressor_class: str = ""
    reason: str = ""
    trace_path_mm: tuple[tuple[float, float], ...] = ()
    trace_layer: str = ""

    def resolved_confidence_level(self) -> ConfidenceLevel:
        if self.confidence_level in ("high", "medium", "low"):
            return self.confidence_level
        return _confidence_level_from_score(self.confidence)

    def resolved_waveform_confidence(self) -> ConfidenceLevel:
        if self.waveform_confidence in ("high", "medium", "low"):
            return self.waveform_confidence
        if self.waveform_source in ("user", "intent", "datasheet_catalog", "interface_profile"):
            return "high"
        if self.waveform_source == "power_tree_derived":
            return "medium"
        return "low"

    def to_agg_meta(self) -> dict[str, Any]:
        return {
            "confidence_level": self.resolved_confidence_level(),
            "waveform_assumed": bool(self.waveform_assumed),
            "waveform_source": self.waveform_source,
            "waveform_confidence": self.resolved_waveform_confidence(),
            "waveform_basis": self.waveform_basis,
            "part_family": self.part_family,
            "datasheet_ref": self.datasheet_ref,
            "aggressor_class": self.aggressor_class,
        }

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "port_id": self.port_id,
            "label": self.label,
            "kind": self.kind,
            "layer": self.layer,
            "x_mm": round(self.x_mm, 3),
            "y_mm": round(self.y_mm, 3),
            "refdes": self.refdes,
            "pin": self.pin,
            "associated_net": self.associated_net,
            "enabled": bool(self.enabled),
            "waveform": self.waveform,
            "current_peak_a": round(self.current_peak_a, 4),
            "fundamental_mhz": round(self.fundamental_hz * 1.0e-6, 4),
            "rise_time_ns": round(self.rise_time_ns, 3),
            "duty_cycle": round(self.duty_cycle, 3),
            "confidence": round(self.confidence, 2),
            "reason": self.reason,
        }
        if self.trace_path_mm:
            out["trace_layer"] = self.trace_layer
            out["trace_path_mm"] = [[round(x, 3), round(y, 3)] for x, y in self.trace_path_mm]
        return out


@dataclass(slots=True)
class NoiseVictimSpec:
    """One sensitive GND observation probe (victim pin or board location)."""

    port_id: str
    label: str
    kind: VictimKind
    layer: str
    x_mm: float
    y_mm: float
    refdes: str = ""
    pin: str = ""
    associated_net: str = ""
    enabled: bool = True
    noise_budget_mv: float = 15.0
    confidence: float = 0.85
    reason: str = ""
    victim_source: str = "heuristic_default"
    victim_confidence: ConfidenceLevel | None = None
    victim_basis: str = ""
    part_family: str = ""
    datasheet_ref: str = ""

    def resolved_victim_confidence(self) -> ConfidenceLevel:
        if self.victim_confidence in ("high", "medium", "low"):
            return self.victim_confidence
        return _confidence_level_from_score(self.confidence)

    def to_vic_meta(self) -> dict[str, Any]:
        return {
            "victim_source": self.victim_source,
            "victim_confidence": self.resolved_victim_confidence(),
            "victim_basis": self.victim_basis,
            "part_family": self.part_family,
            "datasheet_ref": self.datasheet_ref,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "port_id": self.port_id,
            "label": self.label,
            "kind": self.kind,
            "layer": self.layer,
            "x_mm": round(self.x_mm, 3),
            "y_mm": round(self.y_mm, 3),
            "refdes": self.refdes,
            "pin": self.pin,
            "associated_net": self.associated_net,
            "enabled": bool(self.enabled),
            "noise_budget_mv": round(self.noise_budget_mv, 2),
            "confidence": round(self.confidence, 2),
            "reason": self.reason,
        }


@dataclass(slots=True)
class GndNoiseIdentification:
    """Auto-identified GND copper topology, decoupling caps, aggressors, and victims."""

    board_name: str
    primary_gnd_net: str
    gnd_nets: list[str]
    gnd_copper_layers: list[dict[str, Any]]
    reference_anchor: dict[str, Any]
    aggressors: list[NoiseAggressorSpec]
    victims: list[NoiseVictimSpec]
    decaps: list[DecapElement]
    gnd_pads_catalog: list[dict[str, Any]]
    gnd_via_count: int = 0
    notes: list[str] = field(default_factory=list)
    split_ground_domains: list[dict[str, Any]] = field(default_factory=list)
    _ui_preview: bool = field(default=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        agg_dicts = [
            {**a.to_dict(), **a.to_agg_meta()} if self._ui_preview else a.to_dict()
            for a in self.aggressors
        ]
        vic_dicts = [
            {**v.to_dict(), **v.to_vic_meta()} if self._ui_preview else v.to_dict()
            for v in self.victims
        ]
        return {
            "board_name": self.board_name,
            "primary_gnd_net": self.primary_gnd_net,
            "gnd_nets": list(self.gnd_nets),
            "split_ground_domains": list(self.split_ground_domains),
            "gnd_copper_layers": list(self.gnd_copper_layers),
            "reference_anchor": dict(self.reference_anchor),
            "aggressors": agg_dicts,
            "aggressor_meta": {a.port_id: a.to_agg_meta() for a in self.aggressors},
            "victims": vic_dicts,
            "victim_meta": {v.port_id: v.to_vic_meta() for v in self.victims},
            "decaps": [d.to_dict() for d in self.decaps],
            "gnd_pads_catalog": list(self.gnd_pads_catalog),
            "gnd_via_count": self.gnd_via_count,
            "notes": list(self.notes),
        }


@dataclass(slots=True)
class GndReturnScanConfig:
    """Configuration for 2.5D copper GND return and noise coupling scan."""

    gnd_net: str | None = None
    f_min_hz: float = 1.0e4
    f_max_hz: float = 3.0e8
    n_points: int = 33
    include_dc: bool = True
    dx_mm: float = 1.5
    ambient_temp_c: float = 25.0
    include_skin_effect: bool = True
    include_inductance: bool = True
    include_plane_capacitance: bool = True
    include_decaps: bool = True
    include_trace_mutual: bool = True
    subtract_foreign_via_antipads: bool = True
    antipad_clearance_mm: float = 0.1
    default_board_thickness_mm: float = 1.6
    max_ac_cells: int = DEFAULT_MAX_AC_CELLS
    cursor_freq_hz: float | None = None
    aggressors: list[NoiseAggressorSpec] | None = None
    victims: list[NoiseVictimSpec] | None = None
    decaps: list[DecapElement] | None = None
    reference_point: tuple[str, float, float] | None = None
    sweep_solver: Literal["auto", "direct", "krylov"] = "auto"
    max_refinement_points: int = 8


_GROUND_ALIAS_RE = re.compile(
    r"(?:(?:^|[_.\-])(?:[ADPSCEFHI]?GND|GND[A-Z]?|VSS[A-Z]?|RTN|RETURN|0V|EARTH|CHASSIS)"
    r"(?:\d+|_[A-Z0-9]+)*$)|^(?:COM\d*|PE)$",
    re.I,
)


_PACK_NEGATIVE_RE = re.compile(r"^(?:P|B|PB|BAT|BATT|PACK|CELL)\d*-$", re.I)


def _is_plausible_ground_net(board: BoardGeometry, net: str) -> bool:
    """Reject signal nets that an auto-drafted intent mislabels as ``ground_nets``.

    Drafted power intents can list Hall, encoder, current-sense, USB data or SMBus nets
    as grounds. Meshing those as a return plane creates spurious multi-ground domains.
    """
    if not net or is_unassigned_net_name(net):
        return False
    info = board.nets.get(net)
    if info is not None and info.is_ground:
        return True
    if is_ground_net_name(net) or is_ground_like_net(net):
        return True
    return bool(_GROUND_ALIAS_RE.search(net) or _PACK_NEGATIVE_RE.match(net))


def _detect_gnd_nets(board: BoardGeometry, intent: PowerIntent | None = None) -> list[str]:
    """Return sorted GND net names that have copper or pads on *board*."""
    copper_nets = (
        {p.net for p in board.polygons if p.net}
        | {t.net for t in board.traces if t.net}
        | {p.net for p in board.pads if p.net}
    )
    found: set[str] = set()
    if intent is not None:
        for g in intent.ground_nets:
            if g and g in copper_nets and _is_plausible_ground_net(board, g):
                found.add(g)
    for n, info in board.nets.items():
        if info.is_ground and n in copper_nets:
            found.add(n)
    for n in copper_nets:
        if is_ground_net_name(n):
            found.add(n)

    poly_cnt: dict[str, int] = {}
    pad_cnt: dict[str, int] = {}
    for p in board.polygons:
        poly_cnt[p.net] = poly_cnt.get(p.net, 0) + 1
    for p in board.pads:
        pad_cnt[p.net] = pad_cnt.get(p.net, 0) + 1

    def _rank(name: str) -> tuple[int, int, int, str]:
        exact = 0 if name.strip().upper() == "GND" else 1
        return (exact, -poly_cnt.get(name, 0), -pad_cnt.get(name, 0), name)

    return sorted((n for n in found if not is_unassigned_net_name(n)), key=_rank)


def _collect_trace_polyline(
    traces: Sequence[TraceSegment],
    net: str,
    anchor_xy: tuple[float, float],
    max_segments: int = 24,
) -> tuple[str, tuple[tuple[float, float], ...]]:
    """Extract an ordered polyline for *net* starting closest to *anchor_xy* (including via hops)."""
    segs = [t for t in traces if t.net == net]
    if not segs:
        return "", ()
    # Pick the dominant layer carrying the longest trace length for this net.
    len_by_layer: dict[str, float] = {}
    for s in segs:
        d = math.hypot(s.end_mm[0] - s.start_mm[0], s.end_mm[1] - s.start_mm[1])
        len_by_layer[s.layer] = len_by_layer.get(s.layer, 0.0) + d
    best_layer = max(len_by_layer.items(), key=lambda kv: (kv[1], kv[0]))[0]

    # Greedy chain across all copper layers of this net so via layer-transitions stay continuous.
    def _seg_dist(s: TraceSegment) -> tuple[float, int]:
        d0 = math.hypot(s.start_mm[0] - anchor_xy[0], s.start_mm[1] - anchor_xy[1])
        d1 = math.hypot(s.end_mm[0] - anchor_xy[0], s.end_mm[1] - anchor_xy[1])
        return (min(d0, d1), 0 if s.layer == best_layer else 1)

    remaining = list(segs)
    remaining.sort(key=_seg_dist)
    first = remaining.pop(0)
    d0 = math.hypot(first.start_mm[0] - anchor_xy[0], first.start_mm[1] - anchor_xy[1])
    d1 = math.hypot(first.end_mm[0] - anchor_xy[0], first.end_mm[1] - anchor_xy[1])
    pts: list[tuple[float, float]] = (
        [first.start_mm, first.end_mm] if d0 <= d1 else [first.end_mm, first.start_mm]
    )

    while remaining and len(pts) < max_segments + 1:
        tail = pts[-1]
        best_idx = -1
        best_dist = 0.65  # connect within 0.65 mm tolerance (including signal via transitions)
        flip = False
        for idx, s in enumerate(remaining):
            ds = math.hypot(s.start_mm[0] - tail[0], s.start_mm[1] - tail[1])
            de = math.hypot(s.end_mm[0] - tail[0], s.end_mm[1] - tail[1])
            if ds < best_dist:
                best_dist = ds
                best_idx = idx
                flip = False
            if de < best_dist:
                best_dist = de
                best_idx = idx
                flip = True
        if best_idx < 0:
            break
        nxt = remaining.pop(best_idx)
        nxt_pt = nxt.start_mm if flip else nxt.end_mm
        if math.hypot(nxt_pt[0] - pts[-1][0], nxt_pt[1] - pts[-1][1]) > 1.0e-4:
            pts.append(nxt_pt)

    return best_layer, tuple((float(p[0]), float(p[1])) for p in pts)


def _classify_gnd_domain(net: str, primary_gnd: str) -> str:
    up = (net or "").strip().upper()
    if net == primary_gnd:
        return "primary"
    if re.search(r"(?:^|[_-])(?:AGND|GNDA|VSSA|AVSS)(?:$|[_\d-])", up):
        return "analog"
    if re.search(r"(?:^|[_-])(?:PGND|GNDP|PWR_?GND|POWER_?GND)(?:$|[_\d-])", up):
        return "power"
    if re.search(r"(?:^|[_-])(?:DGND|GNDD|VSSD|DVSS)(?:$|[_\d-])", up):
        return "digital"
    if re.search(r"(?:^|[_-])(?:SGND|FGND|CGND|CHASSIS|EARTH|SHIELD|PE)(?:$|[_\d-])", up):
        return "shield"
    return "secondary"


def _detect_split_ground_domains(
    board: BoardGeometry,
    primary_gnd: str,
    gnd_nets: Sequence[str],
    pads_by_ref: Mapping[str, Sequence[Pad]],
    comp_map: Mapping[str, Component],
) -> list[dict[str, Any]]:
    """Summarize all ground nets on the board and detect net-tie/jumper/bead bridges."""
    gnd_set = set(gnd_nets)
    bridges_by_net: dict[str, list[str]] = {n: [] for n in gnd_nets}
    for ref, rpads in pads_by_ref.items():
        comp = comp_map.get(ref)
        if comp is not None and comp.dnp:
            continue
        if not (
            _NET_TIE_REF_RE.match(ref)
            or _FERRITE_BEAD_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
        ):
            continue
        if _RESISTOR_REF_RE.match(ref) and comp is not None:
            ohms = parse_resistance_ohms(comp.value)
            if ohms is not None and ohms > 5.0:
                continue
        r_gnds = sorted({p.net for p in rpads if p.net in gnd_set})
        if len(r_gnds) >= 2 and primary_gnd in r_gnds:
            for other in r_gnds:
                if other != primary_gnd and ref not in bridges_by_net[other]:
                    bridges_by_net[other].append(ref)

    domains: list[dict[str, Any]] = []
    for n in gnd_nets:
        pad_cnt = sum(1 for p in board.pads if p.net == n)
        poly_cnt = sum(1 for p in board.polygons if p.net == n)
        domains.append(
            {
                "net": n,
                "domain": _classify_gnd_domain(n, primary_gnd),
                "is_primary": n == primary_gnd,
                "pad_count": pad_cnt,
                "polygon_count": poly_cnt,
                "bridge_refs": sorted(bridges_by_net.get(n, ()), key=natural_sort_key),
            }
        )
    return domains


def _parse_fsw_hz(raw_fsw_khz: Any) -> tuple[float | None, str]:
    if isinstance(raw_fsw_khz, (int, float)) and raw_fsw_khz > 0:
        f_hz = float(raw_fsw_khz) * 1.0e3
        return f_hz, f"{float(raw_fsw_khz):g} kHz"
    if isinstance(raw_fsw_khz, (list, tuple)) and len(raw_fsw_khz) == 2:
        lo, hi = float(raw_fsw_khz[0]), float(raw_fsw_khz[1])
        if lo > 0 and hi > 0:
            f_khz = math.sqrt(lo * hi)
            return f_khz * 1.0e3, f"{f_khz:.0f} kHz (datasheet range {lo:g}-{hi:g} kHz)"
    return None, ""


def _parse_freq_hz_from_text(text: str) -> float | None:
    m = _FREQ_TEXT_RE.search(text or "")
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    scale = {"k": 1.0e3, "m": 1.0e6, "g": 1.0e9}.get(unit, 1.0)
    f_hz = val * scale
    return f_hz if 1.0e3 <= f_hz <= 5.0e9 else None


def _is_true_catalog_victim(spec: ComponentSpecMatch | None) -> bool:
    """Return True only when a catalog match is genuinely a sensitive victim (not an aggressor-only IC)."""
    if spec is None:
        return False
    if "victim" in spec.roles:
        return True
    return "aggressor" not in spec.roles and spec.category in {
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "clock_osc",
    }


def _victim_spec_profile(spec: ComponentSpecMatch) -> tuple[VictimKind, float, float, str]:
    """Return ``(kind, noise_budget_mv, confidence, category_zh)`` for a catalog victim."""
    cat = spec.category
    eid = spec.entry_id.lower()
    if cat == "clock_osc":
        return "clock_pll", 15.0, 0.92, "晶振/时钟参考"
    if cat == "analog_adc_dac":
        return "analog_ref", 2.0, 0.96, "精密 ADC/DAC"
    if cat == "opamp_vref":
        if eid.startswith("vref_"):
            return "analog_ref", 2.0, 0.96, "精密电压基准"
        noise_nv = spec.params.get("noise_nv_rt_hz")
        if isinstance(noise_nv, (int, float)) and noise_nv <= 2.5:
            return "analog_ref", 3.0, 0.95, "低噪声仪表/精密运放"
        return "analog_ref", 5.0, 0.94, "精密运放"
    if cat == "rf_wireless":
        return "analog_ref", 3.0, 0.95, "射频检波/前端"
    if cat == "audio":
        return "analog_ref", 3.0, 0.94, "音频 DAC/接收"
    if cat == "sensor":
        if eid.startswith("csa_"):
            return "analog_ref", 5.0, 0.94, "电流检测放大器"
        return "analog_ref", 5.0, 0.91, "模拟/惯性/磁传感器"
    return "analog_ref", 10.0, 0.90, "模拟敏感器件"


def auto_identify_gnd_noise_setup(
    board: BoardGeometry,
    *,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    max_aggressors: int = 8,
    max_victims: int = 8,
    default_board_thickness_mm: float = 1.6,
    deferred_pairs: list | None = None,
    extract_mountings_fn: Any = None,
) -> GndNoiseIdentification:
    """Deterministically identify copper GND topology, decaps, aggressors, and victims."""
    if gnd_net is not None:
        require_assigned_net(gnd_net)
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    layer_names = tuple(ly.name for ly in copper_layers)

    eff_intent = (
        intent if intent is not None else draft_power_intent_from_board(board, pinout=pinout)
    )
    gnd_nets = _detect_gnd_nets(board, eff_intent)
    if not gnd_nets:
        raise ValueError(f"No ground net found on board {board.name!r}.")

    primary_gnd = gnd_net if (gnd_net and gnd_net in gnd_nets) else gnd_nets[0]
    notes: list[str] = []
    if gnd_net and gnd_net not in gnd_nets:
        notes.append(f"Requested ground net {gnd_net!r} not found; using {primary_gnd!r}.")

    # Per-layer copper area & via summary on primary_gnd.
    gnd_vias = [v for v in board.vias if v.net == primary_gnd]
    layer_summaries: list[dict[str, Any]] = []
    traces_by_net: dict[str, list[TraceSegment]] = {}
    for trace in board.traces:
        traces_by_net.setdefault(trace.net, []).append(trace)
    for ly in copper_layers:
        polys = board.polygons_on_layer(ly.name, net=primary_gnd)
        traces = [t for t in traces_by_net.get(primary_gnd, ()) if t.layer == ly.name]
        area_mm2 = 0.0
        hole_count = 0
        for p in polys:
            g = to_polygon_geom(p)
            area_mm2 += float(g.area)
            hole_count += len(p.holes_mm)
        for t in traces:
            area_mm2 += math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1]) * max(
                t.width_mm, 0.0
            )
        layer_summaries.append(
            {
                "layer": ly.name,
                "thickness_um": round(ly.thickness_m * 1.0e6, 1),
                "polygon_count": len(polys),
                "trace_count": len(traces),
                "antipad_holes": hole_count,
                "copper_area_mm2": round(area_mm2, 2),
            }
        )

    decaps = auto_detect_decaps(
        board,
        primary_gnd,
        layer_names,
        default_board_thickness_mm,
        eff_intent,
        deferred_pairs,
        pinout=pinout,
        extract_mountings_fn=extract_mountings_fn,
    )
    comp_map: dict[str, Component] = _enrich_components_with_pinout(board.components, pinout)
    pin_names_by_ref: dict[str, set[str]] = {}
    if pinout is not None:
        for cp in pinout.components:
            pin_names_by_ref[cp.designator] = {
                f"{pr.pin_name} {pr.net}".strip() for pr in cp.pins if pr.pin_name or pr.net
            }

    pads_by_ref: dict[str, list[Pad]] = {}
    gnd_pads_by_ref: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if not pad.refdes:
            continue
        pads_by_ref.setdefault(pad.refdes, []).append(pad)
        if pad.net == primary_gnd:
            gnd_pads_by_ref.setdefault(pad.refdes, []).append(pad)

    # Compact catalog of selectable GND pads for manual UI injection / probe addition.
    gnd_pads_catalog: list[dict[str, Any]] = []
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        for pad in sorted(gnd_pads_by_ref[ref], key=lambda p: natural_sort_key(p.pin)):
            gnd_pads_catalog.append(
                {
                    "refdes": pad.refdes,
                    "pin": pad.pin,
                    "label": f"{pad.refdes}.{pad.pin}",
                    "layer": pad_copper_layer(pad, layer_names),
                    "x_mm": round(float(pad.x_mm), 3),
                    "y_mm": round(float(pad.y_mm), 3),
                }
            )
            if len(gnd_pads_catalog) >= 160:
                break
        if len(gnd_pads_catalog) >= 160:
            break

    # Identify reference anchor (VRM / power input connector GND pad) & user intent hints.
    has_explicit_intent = intent is not None
    source_refs_ordered: list[str] = []
    load_refs_set: set[str] = set()
    confirmed_load_refs: set[str] = set()
    rail_current_by_ref: dict[str, float] = {}
    rail_voltage_by_net: dict[str, float] = {}
    draft_regulators_by_ref: dict[str, Any] = {}
    draft_switchers_by_net: dict[str, Any] = {}
    ldo_intent_refs: set[str] = set()
    switcher_intent_refs: set[str] = set()
    load_steps_by_ref: dict[str, Any] = {}
    for reg in getattr(eff_intent, "regulators", ()) or ():
        draft_regulators_by_ref[reg.refdes] = reg
        r_kind = str(getattr(reg, "kind", "") or "").lower()
        if r_kind == "ldo":
            ldo_intent_refs.add(reg.refdes)
        elif r_kind == "switcher" and has_explicit_intent and getattr(reg, "confirmed", False):
            switcher_intent_refs.add(reg.refdes)
    for sw_obj in getattr(eff_intent, "switchers", ()) or ():
        sw_net = getattr(sw_obj, "net", "")
        if sw_net:
            draft_switchers_by_net[sw_net] = sw_obj
    inf_dict = (
        eff_intent.analysis.get("inference", {})
        if isinstance(eff_intent.analysis, dict)
        else {}
    )
    if isinstance(inf_dict, dict):
        raw_lf = inf_dict.get("load_flow_a") or {}
        if isinstance(raw_lf, dict):
            for _rnet, flow in raw_lf.items():
                if isinstance(flow, dict):
                    for lref, lcur in flow.items():
                        if isinstance(lcur, (int, float)) and lcur > 0:
                            rail_current_by_ref[lref] = max(
                                rail_current_by_ref.get(lref, 0.0), float(lcur)
                            )
    for pad in board.pads:
        if pad.net and pad.net not in rail_voltage_by_net and not is_ground_like_net(pad.net):
            vg = guess_voltage_from_net_name(pad.net)
            if vg is not None and vg != 0.0:
                rail_voltage_by_net[pad.net] = abs(float(vg))
    for n_key in board.nets:
        if n_key not in rail_voltage_by_net and not is_ground_like_net(n_key):
            vg = guess_voltage_from_net_name(n_key)
            if vg is not None and vg != 0.0:
                rail_voltage_by_net[n_key] = abs(float(vg))
    for rail in eff_intent.rails:
        if rail.nominal_voltage_v is not None and rail.nominal_voltage_v != 0:
            rail_voltage_by_net[rail.net] = abs(float(rail.nominal_voltage_v))
    intent_loads = (
        getattr(eff_intent, "load_groups", None)
        or getattr(eff_intent, "loads", None)
        or ()
    )
    for lg in intent_loads:
        if getattr(lg, "refdes", ""):
            lg_confirmed = bool(has_explicit_intent and getattr(lg, "confirmed", False))
            if lg_confirmed:
                confirmed_load_refs.add(lg.refdes)
            if getattr(lg, "current_a", None):
                rail_current_by_ref[lg.refdes] = max(
                    rail_current_by_ref.get(lg.refdes, 0.0), float(lg.current_a)
                )
            if lg_confirmed and getattr(lg, "load_step", None) is not None:
                load_steps_by_ref[lg.refdes] = lg.load_step
    auto_role_sources = {"auto_draft", "heuristic", "pcb_topology", "auto_power", "schematic"}
    is_auto_provenance = bool(getattr(eff_intent, "provenance", None))
    for rail in eff_intent.rails:
        if is_config_or_control_net(rail.net) or is_switching_power_node_name(rail.net):
            continue
        i_rail = float(rail.max_current_a) if rail.max_current_a else 1.0
        rail_is_user_confirmed = bool(
            has_explicit_intent
            and (
                rail.confirmed
                or (
                    not is_auto_provenance
                    and rail.role_source not in auto_role_sources
                    and bool(rail.sink_currents)
                )
            )
        )
        for sr in rail.source_refs:
            if sr not in source_refs_ordered:
                source_refs_ordered.append(sr)
            rail_current_by_ref[sr] = max(rail_current_by_ref.get(sr, 0.0), i_rail)
        for lr in rail.load_refs:
            load_refs_set.add(lr)
            if rail_is_user_confirmed:
                confirmed_load_refs.add(lr)
            rail_current_by_ref[lr] = max(
                rail_current_by_ref.get(lr, 0.0),
                float(rail.sink_currents.get(lr, i_rail / max(len(rail.load_refs), 1))),
            )

    gnd_polys = [
        to_polygon_geom(p)
        for p in board.polygons
        if p.net == primary_gnd and not to_polygon_geom(p).is_empty
    ]

    def _pad_on_gnd_pour(pad: Pad) -> bool:
        if not gnd_polys:
            return True
        pt = Point(pad.x_mm, pad.y_mm).buffer(max(0.25, 0.5 * min(pad.width_mm, pad.height_mm)))
        return any(g.intersects(pt) for g in gnd_polys)

    def _pick_pour_pad(refs_seq: Sequence[str]) -> Pad | None:
        fallback: Pad | None = None
        for r_key in refs_seq:
            for cand in gnd_pads_by_ref.get(r_key, ()):
                if fallback is None:
                    fallback = cand
                if _pad_on_gnd_pour(cand):
                    return cand
        return fallback

    # Detect split ground domains (AGND / PGND / DGND / SGND) & bridges before choosing ref_anchor
    # so secondary domains (e.g. AGND bridged via 0-ohm R3 or bead L7) anchor at their star-ground bridge!
    split_ground_domains = _detect_split_ground_domains(
        board, primary_gnd, gnd_nets, pads_by_ref, comp_map
    )
    primary_bridge_refs: list[str] = []
    for dom in split_ground_domains:
        if not dom.get("is_primary"):
            for br in dom.get("bridge_refs", ()):
                if br in gnd_pads_by_ref and br not in primary_bridge_refs:
                    primary_bridge_refs.append(br)
    is_secondary_gnd_domain = bool(len(gnd_nets) > 1 and primary_gnd != gnd_nets[0])

    ref_anchor_pad: Pad | None = _pick_pour_pad(
        [
            sr
            for sr in source_refs_ordered
            if is_connector_component(sr, comp_map.get(sr)) and sr in gnd_pads_by_ref
        ]
    )
    if ref_anchor_pad is None and is_secondary_gnd_domain and primary_bridge_refs:
        ref_anchor_pad = _pick_pour_pad(primary_bridge_refs)
    if ref_anchor_pad is None:
        ref_anchor_pad = _pick_pour_pad(
            [
                sr
                for sr in source_refs_ordered
                if sr in gnd_pads_by_ref
                and not _is_passive_by_footprint(sr, comp_map.get(sr))
            ]
        )
    if ref_anchor_pad is None:
        conn_refs = [
            r
            for r in sorted(gnd_pads_by_ref, key=natural_sort_key)
            if is_connector_component(r, comp_map.get(r))
        ]
        ref_anchor_pad = _pick_pour_pad(conn_refs)
    if ref_anchor_pad is None and primary_bridge_refs:
        ref_anchor_pad = _pick_pour_pad(primary_bridge_refs)
    if ref_anchor_pad is None and gnd_pads_by_ref:
        ref_anchor_pad = _pick_pour_pad(sorted(gnd_pads_by_ref, key=natural_sort_key))

    # Compute actual GND copper bounding box (independent of possibly offset board outline).
    gnd_xs: list[float] = []
    gnd_ys: list[float] = []
    for p in board.polygons:
        if p.net == primary_gnd:
            g = to_polygon_geom(p)
            if not g.is_empty:
                gx0, gy0, gx1, gy1 = g.bounds
                gnd_xs.extend((gx0, gx1))
                gnd_ys.extend((gy0, gy1))
    for t in board.traces:
        if t.net == primary_gnd:
            gnd_xs.extend((t.start_mm[0], t.end_mm[0]))
            gnd_ys.extend((t.start_mm[1], t.end_mm[1]))
    for p in board.pads:
        if p.net == primary_gnd:
            gnd_xs.append(p.x_mm)
            gnd_ys.append(p.y_mm)
    gnd_bb = (
        (min(gnd_xs), min(gnd_ys), max(gnd_xs), max(gnd_ys))
        if gnd_xs
        else (board.bounding_box_mm() or (0.0, 0.0, 20.0, 20.0))
    )

    def _pad_anchor(pad: Pad) -> dict[str, Any]:
        return {
            "label": f"{pad.refdes}.{pad.pin} (0V 参考地)",
            "refdes": pad.refdes,
            "pin": pad.pin,
            "layer": pad_copper_layer(pad, layer_names),
            "x_mm": round(float(pad.x_mm), 3),
            "y_mm": round(float(pad.y_mm), 3),
        }

    if ref_anchor_pad is not None:
        ref_anchor = _pad_anchor(ref_anchor_pad)
    else:
        dom_layer = max(layer_summaries, key=lambda s: float(s["copper_area_mm2"]))["layer"]
        ref_anchor = {
            "label": "板边 GND 参考点 (0V)",
            "refdes": "",
            "pin": "",
            "layer": dom_layer,
            "x_mm": round(float(gnd_bb[0] + 0.12 * (gnd_bb[2] - gnd_bb[0])), 3),
            "y_mm": round(float(0.5 * (gnd_bb[1] + gnd_bb[3])), 3),
        }

    # --- Score & classify Aggressors and Victims ---
    aggressors: list[NoiseAggressorSpec] = []
    victims: list[NoiseVictimSpec] = []
    used_agg_refs: set[str] = set()
    used_vic_refs: set[str] = set()

    def _component_meta_text(ref: str) -> str:
        c = comp_map.get(ref)
        nets_str = " ".join(sorted({p.net for p in pads_by_ref.get(ref, ()) if p.net}))
        pin_str = " ".join(sorted(pin_names_by_ref.get(ref, ())))
        if c is not None:
            attrs = getattr(c, "attributes", None) or {}
            attr_str = " ".join(
                str(attrs.get(k) or "")
                for k in ("model", "title", "part_name", "description", "Manufacturer Part", "MPN")
                if attrs.get(k)
            )
            c_str = f"{c.value} {c.part_class} {c.footprint_name or c.footprint} {attr_str}"
        else:
            c_str = ""
        return f"{ref} {c_str} {nets_str} {pin_str}"

    def _best_gnd_pad(ref: str) -> Pad | None:
        gpads = gnd_pads_by_ref.get(ref, [])
        if not gpads:
            return None
        # Choose pad closest to the component centroid for stable representative return port.
        cx = float(np.mean([p.x_mm for p in gpads]))
        cy = float(np.mean([p.y_mm for p in gpads]))
        return min(
            gpads, key=lambda p: ((p.x_mm - cx) ** 2 + (p.y_mm - cy) ** 2, natural_sort_key(p.pin))
        )

    def _is_excluded_passive_or_probe(ref: str) -> bool:
        comp = comp_map.get(ref)
        if comp is not None and comp.dnp:
            return True
        if (
            _is_mechanical_component(ref, comp)
            or _is_testpoint_component(ref, comp)
            or _is_passive_by_footprint(ref, comp)
        ):
            return True
        if (
            _is_capacitor_component(ref, comp)
            or _CAP_REF_RE.match(ref)
            or _DIODE_ESD_REF_RE.match(ref)
            or _TACTILE_SWITCH_REF_RE.match(ref)
            or _LED_REF_RE.match(ref)
            or _FERRITE_BEAD_REF_RE.match(ref)
            or _JUMPER_FUSE_REF_RE.match(ref)
            or _THERMISTOR_REF_RE.match(ref)
        ):
            return True
        # Pull-up / pull-down / series damping / config resistors (e.g. R1 = 10 kOhm on
        # SELF_BOOT0) and general passive resistors are never active noise drivers.
        return bool(_RESISTOR_REF_RE.match(ref))

    def _is_passive_load_switch(ref: str, comp: Component | None) -> bool:
        if ref in switcher_intent_refs or ref in confirmed_load_refs:
            return False
        meta = _component_meta_text(ref)
        if _LOAD_SWITCH_HINT_RE.search(meta):
            return True
        # SOT-23-5 USB power distribution switch bridging +5V/+3V3 -> OUT_+5V/OUT_+3V3 with no inductor.
        fp_txt = (comp.footprint_name or comp.footprint) if comp is not None else ""
        if re.search(r"SOT-?23-?5", fp_txt, re.I):
            rnets = {p.net for p in pads_by_ref.get(ref, ()) if p.net and p.net != primary_gnd}
            has_out_rail = any(re.match(r"^OUT[_-]?\+?\d", n, re.I) for n in rnets)
            if has_out_rail and not any(n in inductor_refs_by_net for n in rnets):
                return True
        return False

    # Pre-cache component catalog matches ONCE per candidate active/clock component
    # (skip obvious passive R/C/L/FB/D/J/CN/TP/H/SW/LED to avoid 5x redundant regex scans).
    _REG_CATS = frozenset({"power_regulator", "ldo", "charger_pmic", "load_switch", "usb_pd"})
    _AGG_CATS = frozenset(
        {
            "power_regulator",
            "motor_gate_driver",
            "eth_phy",
            "usb_bridge",
            "transceiver",
            "clock_osc",
            "diode_mosfet",
            "charger_pmic",
        }
    )
    _VIC_CATS = frozenset(
        {"analog_adc_dac", "opamp_vref", "sensor", "audio", "rf_wireless", "clock_osc"}
    )
    _LOAD_CATS = frozenset(
        {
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
            "motor_gate_driver",
        }
    )
    catalog_spec_by_ref: dict[str, ComponentSpecMatch | None] = {}
    for ref, comp in comp_map.items():
        if comp.dnp or _is_excluded_passive_or_probe(ref) or is_connector_component(ref, comp):
            continue
        catalog_spec_by_ref[ref] = match_component_spec(component=comp)

    def _cached_reg_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and (s.category in _REG_CATS or "source" in s.roles):
            return s
        return None

    def _cached_agg_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and ("aggressor" in s.roles or "clock" in s.roles or s.category in _AGG_CATS):
            return s
        return None

    def _cached_vic_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and ("victim" in s.roles or s.category in _VIC_CATS):
            return s
        return None

    def _cached_load_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and ("load" in s.roles or s.category in _LOAD_CATS):
            return s
        return None

    # Map 2-terminal power inductors (L* or IND-SMD U* inductors like U2=4.7uH) and their connected
    # non-ground nets for topology verification. Exclude multi-pin Ethernet magnetics / transformers
    # (e.g. 350 uH PoE magnetics carrying 8+ TX/RX/MDI nets).
    sw_pin_nets: set[str] = set()
    if pinout is not None:
        for cp in pinout.components:
            if not _IC_REF_RE.match(cp.designator or ""):
                continue
            for pr in cp.pins:
                if pr.net and pr.pin_name and _is_phase_node_name(str(pr.pin_name)):
                    sw_pin_nets.add(pr.net)
    refs_by_net: dict[str, set[str]] = {}
    for pad in board.pads:
        if pad.refdes and pad.net:
            refs_by_net.setdefault(pad.net, set()).add(pad.refdes)

    def _is_power_inductor_part(l_ref: str, l_comp: Component | None) -> bool:
        if (l_comp is not None and l_comp.dnp) or _is_mechanical_component(l_ref, l_comp):
            return False
        if _POWER_INDUCTOR_REF_RE.match(l_ref):
            return True
        if l_comp is None:
            return False
        fp = str(l_comp.footprint_name or l_comp.footprint or "").strip()
        val = str(l_comp.value or "").strip()
        return bool(
            (_IND_FP_RE.search(fp) or (val and _IND_VAL_RE.match(val)))
            and not _MAGNETICS_HINT_RE.search(_comp_fp_val_text(l_comp))
        )

    def _has_switch_evidence(net: str) -> bool:
        # A real phase node is driven by a switch: a named SW/LX/PH node, a switcher pin,
        # a MOSFET drain/source, or an IC with its asynchronous catch diode. An RF matching
        # inductor to GND on an IC output has none of these.
        if _is_phase_node_name(net) or net in sw_pin_nets:
            return True
        on_net = refs_by_net.get(net, set())
        if any(_is_mosfet_component(r, comp_map.get(r)) for r in on_net):
            return True
        has_diode = any(_DIODE_ESD_REF_RE.match(r) for r in on_net)
        return has_diode and any(_IC_REF_RE.match(r) for r in on_net)

    _MAGNETIC_SIG_NET_RE = re.compile(r"(?:^|[_.\-])(?:MDI|TX\d|RX\d|RJ45|ETH)", re.I)
    inductor_refs_by_net: dict[str, list[str]] = {}
    inductor_other_nets: dict[str, set[str]] = {}
    inductor_bridges_supply: set[str] = set()
    for l_ref in sorted(pads_by_ref, key=natural_sort_key):
        l_comp = comp_map.get(l_ref)
        if not _is_power_inductor_part(l_ref, l_comp):
            continue
        l_pads = pads_by_ref[l_ref]
        # Power switching inductors have 2 terminals (at most 4 mechanical/parallel pads & <=2 non-GND nets).
        # Multi-winding Ethernet/PoE magnetics (8-24 pins carrying TX/RX/MDI pairs) are NOT buck inductors!
        if len(l_pads) > 4:
            continue
        l_nets = [
            p.net
            for p in l_pads
            if p.net and not is_unassigned_net_name(p.net) and p.net not in gnd_nets
        ]
        uniq_l_nets = sorted(set(l_nets))
        if len(uniq_l_nets) > 2 or any(_MAGNETIC_SIG_NET_RE.search(n) for n in uniq_l_nets):
            continue
        touches_gnd = any(p.net in gnd_nets for p in l_pads)
        has_supply_side = any(_is_dc_supply_rail_net(board, n, eff_intent) for n in uniq_l_nets)
        switched_sides = [
            n
            for n in uniq_l_nets
            if not _is_dc_supply_rail_net(board, n, eff_intent)
            and not is_config_or_control_net(n)
            and _has_switch_evidence(n)
        ]
        for n in uniq_l_nets:
            inductor_refs_by_net.setdefault(n, []).append(l_ref)
            for other_n in uniq_l_nets:
                if other_n != n:
                    inductor_other_nets.setdefault(n, set()).add(other_n)
            if (
                has_supply_side
                and not _is_dc_supply_rail_net(board, n, eff_intent)
                and not is_config_or_control_net(n)
            ):
                inductor_bridges_supply.add(n)
        # Inverting buck-boost (inductor from PH to GND) and four-switch buck-boost
        # (inductor between two switched nodes) have no supply-side inductor terminal.
        if not has_supply_side and switched_sides and (touches_gnd or len(uniq_l_nets) >= 2):
            inductor_bridges_supply.update(switched_sides)

    other_gnd_set = set(gnd_nets) - {primary_gnd}

    def _belongs_to_other_gnd_domain(rpads: Sequence[Pad]) -> bool:
        """True when a part is referenced to a different ground domain (e.g. isolated GND_H/AGND)."""
        rnets = {p.net for p in rpads if p.net}
        return bool((rnets & other_gnd_set) and primary_gnd not in rnets)

    # Low-ohm current-sense shunts bridging a switcher / low-side MOSFET source to primary_gnd.
    primary_shunt_nets: set[str] = set()
    shunt_gnd_pads_by_net: dict[str, list[Pad]] = {}
    for r_ref, r_pads in pads_by_ref.items():
        if not _RESISTOR_REF_RE.match(r_ref) or len(r_pads) != 2:
            continue
        r_comp = comp_map.get(r_ref)
        ohms = parse_resistance_ohms(r_comp.value) if r_comp is not None else None
        if ohms is not None and ohms > 0.2:
            continue
        pg_pads = [p for p in r_pads if p.net == primary_gnd]
        if len(pg_pads) != 1:
            continue
        other_n = next((p.net for p in r_pads if p.net != primary_gnd), "")
        if not other_n or other_n in gnd_nets or is_unassigned_net_name(other_n):
            continue
        if ohms is not None or sum(
            1 for r in refs_by_net.get(other_n, ()) if _is_mosfet_component(r, comp_map.get(r))
        ) >= 2:
            primary_shunt_nets.add(other_n)
            shunt_gnd_pads_by_net.setdefault(other_n, []).append(pg_pads[0])

    def _find_nearest_gnd_pad(
        rpads: Sequence[Pad],
        *,
        preferred_nets: Sequence[str] = (),
        exclude_anchor: bool = True,
    ) -> Pad | None:
        cx = float(np.mean([p.x_mm for p in rpads]))
        cy = float(np.mean([p.y_mm for p in rpads]))
        anchor_ref = ref_anchor.get("refdes") if exclude_anchor else None
        anchor_pin = ref_anchor.get("pin") if exclude_anchor else None

        def _is_anchor(p: Pad) -> bool:
            return bool(anchor_ref and p.refdes == anchor_ref and p.pin == anchor_pin)

        # Prefer a connected low-ohm shunt resistor's primary_gnd pad first.
        shunt_cands = [
            p
            for n in preferred_nets
            for p in shunt_gnd_pads_by_net.get(n, ())
            if not _is_anchor(p)
        ]
        if shunt_cands:
            return min(shunt_cands, key=lambda p: (p.x_mm - cx) ** 2 + (p.y_mm - cy) ** 2)

        all_gpads = [
            p
            for r_key, plist in gnd_pads_by_ref.items()
            if not _is_testpoint_component(r_key, comp_map.get(r_key))
            and not _is_mechanical_component(r_key, comp_map.get(r_key))
            for p in plist
            if not _is_anchor(p)
        ]
        if not all_gpads:
            all_gpads = [
                p
                for r_key, plist in gnd_pads_by_ref.items()
                if not _is_testpoint_component(r_key, comp_map.get(r_key))
                for p in plist
            ]
        if not all_gpads:
            return None
        return min(all_gpads, key=lambda p: (p.x_mm - cx) ** 2 + (p.y_mm - cy) ** 2)

    # 1. Switching power aggressors (verified SW/LX/PH or catalog switcher + power inductor L*).
    low_conf_sw_candidates: list[NoiseAggressorSpec] = []
    verified_sw_candidates: list[tuple[tuple[int, int, str], NoiseAggressorSpec]] = []
    for ref in sorted(pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        full_spec = catalog_spec_by_ref.get(ref)
        if (
            _is_excluded_passive_or_probe(ref)
            or is_connector_component(ref, comp)
            or _XTAL_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_ldo_component(ref, comp, ldo_intent_refs, full_spec, spec_resolved=True)
        ):
            continue
        reg_spec = _cached_reg_spec(ref)
        agg_spec = _cached_agg_spec(ref)
        if full_spec is not None and (
            full_spec.category in {"ldo", "load_switch", "motor_gate_driver", "passive_inductor"}
            or (full_spec.topology or "").lower()
            in {
                "ldo",
                "ldo_negative",
                "linear_charger",
                "poe_pse",
                "poe_pd",
                "bms_protection",
                "eth_magnetics",
            }
        ):
            continue
        is_catalog_switcher = bool(
            reg_spec is not None
            and reg_spec.category in {"power_regulator", "charger_pmic"}
            and (reg_spec.topology or "buck").lower()
            in {"buck", "boost", "buck_boost", "isolated", "boost_charger", "switch_charger_boost"}
        )
        is_mosfet_here = _is_mosfet_component(ref, comp)
        is_active_sw_candidate_part = bool(
            is_mosfet_here or _IC_REF_RE.match(ref) or is_catalog_switcher
        )
        if not is_active_sw_candidate_part and ref not in switcher_intent_refs:
            continue
        rpads = pads_by_ref[ref]
        ref_nets = [p.net for p in rpads if p.net and not is_unassigned_net_name(p.net)]
        sw_named_nets = [n for n in ref_nets if _is_phase_node_name(n)]
        inductor_phase_nets = [
            n
            for n in ref_nets
            if (
                n in inductor_bridges_supply
                or (
                    is_catalog_switcher
                    and n in inductor_refs_by_net
                    and n not in gnd_nets
                    and not _is_dc_supply_rail_net(board, n, eff_intent)
                )
            )
            and not is_config_or_control_net(n)
        ]
        meta = _component_meta_text(ref)
        comp_attrs = (getattr(comp, "attributes", None) or {}) if comp is not None else {}
        attr_fsw_raw = str(comp_attrs.get("switching_frequency") or "")
        has_switcher_part_hint = bool(
            ref in switcher_intent_refs
            or is_catalog_switcher
            or _SWITCHER_PART_HINT_RE.search(meta)
            or bool(_parse_freq_hz_from_text(attr_fsw_raw))
        )
        # Pinout pin names (e.g. pin named SW / LX / PH on an auto-named $1N... net with L*).
        has_sw_pin_name = any(
            _is_phase_node_name(tok)
            for entry in pin_names_by_ref.get(ref, ())
            for tok in entry.split()
        )
        # SOT-23-6 / ESOP / QFN buck IC bridging a supply rail and an auto-named inductor node with FB pin.
        has_fb_and_ind = bool(
            _IC_REF_RE.match(ref)
            and any(re.search(r"(?:^|[_.\-])FB(?:$|[_.\-\d])", n, re.I) for n in ref_nets)
            and any(n in inductor_bridges_supply for n in ref_nets)
        )
        verified_phase_nets = [
            n
            for n in dict.fromkeys([*sw_named_nets, *inductor_phase_nets])
            if (
                n in inductor_refs_by_net
                and (
                    n in sw_named_nets
                    or has_switcher_part_hint
                    or has_sw_pin_name
                    or has_fb_and_ind
                    or is_mosfet_here
                )
            )
            or (n in sw_named_nets and (has_switcher_part_hint or ref in switcher_intent_refs))
        ]
        is_verified_switcher = (
            bool(verified_phase_nets)
            or ref in switcher_intent_refs
            or (is_catalog_switcher and any(n in inductor_refs_by_net for n in ref_nets))
        )
        is_unverified_sw_name_only = bool(sw_named_nets) and not is_verified_switcher
        if not is_verified_switcher and not is_unverified_sw_name_only:
            continue

        gpad = _best_gnd_pad(ref)
        has_direct_gnd = gpad is not None
        has_shunt_gnd = bool(set(ref_nets) & primary_shunt_nets)
        if gpad is None:
            if not is_verified_switcher or _belongs_to_other_gnd_domain(rpads):
                continue
            # Do not cross galvanic isolation when the paired inductor's nets only sit on another GND.
            ind_refs_here = {
                lr
                for n in (verified_phase_nets or sw_named_nets)
                for lr in inductor_refs_by_net.get(n, ())
            }
            ind_gnd_nets = {
                p.net
                for lr in ind_refs_here
                for p in pads_by_ref.get(lr, ())
                if p.net in gnd_nets
            }
            if ind_gnd_nets and primary_gnd not in ind_gnd_nets:
                continue
            gpad = _find_nearest_gnd_pad(rpads, preferred_nets=ref_nets)
            if gpad is None:
                continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 1:
            continue

        assoc_net = (
            verified_phase_nets[0]
            if verified_phase_nets
            else (
                sw_named_nets[0]
                if sw_named_nets
                else next(
                    (n for n in ref_nets if n in inductor_refs_by_net),
                    next(
                        (n for n in ref_nets if _is_dc_supply_rail_net(board, n, eff_intent)),
                        primary_gnd,
                    ),
                )
            )
        )
        t_layer, t_path = _collect_trace_polyline(
            traces_by_net.get(assoc_net, ()), assoc_net, (gpad.x_mm, gpad.y_mm)
        )

        sw_spec = (
            reg_spec
            if is_catalog_switcher
            else (
                agg_spec
                if agg_spec and agg_spec.category in {"power_regulator", "charger_pmic"}
                else None
            )
        )
        topo = (sw_spec.topology or "buck").lower() if sw_spec is not None else "buck"
        draft_reg = draft_regulators_by_ref.get(ref)
        draft_sw = draft_switchers_by_net.get(assoc_net)

        vin_v: float | None = None
        vout_v: float | None = None
        if draft_sw is not None:
            if getattr(draft_sw, "vin_v", None):
                vin_v = abs(float(draft_sw.vin_v))
            if getattr(draft_sw, "vout_v", None):
                vout_v = abs(float(draft_sw.vout_v))
        if draft_reg is not None:
            in_net = getattr(draft_reg, "input_net", None)
            out_net = getattr(draft_reg, "output_net", None)
            if vin_v is None and in_net and in_net in rail_voltage_by_net:
                vin_v = rail_voltage_by_net[in_net]
            if vout_v is None and getattr(draft_reg, "voltage_v", None):
                vout_v = abs(float(draft_reg.voltage_v))
            elif vout_v is None and out_net and out_net in rail_voltage_by_net:
                vout_v = rail_voltage_by_net[out_net]
        if vin_v is None or vout_v is None:
            ind_other = inductor_other_nets.get(assoc_net, set())
            ind_vs = [rail_voltage_by_net[n] for n in ind_other if n in rail_voltage_by_net]
            ref_vs = [
                rail_voltage_by_net[n]
                for n in ref_nets
                if n in rail_voltage_by_net and n not in ind_other
            ]
            all_vs = sorted(set([*ind_vs, *ref_vs]))
            is_boost_topo = "boost" in topo and "buck" not in topo
            if is_boost_topo:
                # For a boost converter, the inductor connects to Vin (input side) -> SW -> Vout.
                if len(all_vs) >= 2:
                    if vin_v is None:
                        vin_v = all_vs[0]
                    if vout_v is None:
                        vout_v = all_vs[-1]
                else:
                    if vin_v is None and ind_vs:
                        vin_v = min(ind_vs)
                    if vout_v is None and ref_vs:
                        vout_v = max(ref_vs)
            else:
                if vout_v is None and ind_vs:
                    vout_v = ind_vs[0]
                if vin_v is None and ref_vs:
                    vin_v = max(ref_vs)
                elif vin_v is None and vout_v is not None and len(ind_vs) >= 2:
                    vin_v = max(ind_vs)

        duty_from_rails = False
        duty_note = "default"
        duty = 0.45
        if vin_v is not None and vout_v is not None and vin_v > 0.0 and vout_v > 0.0:
            if "buck_boost" in topo:
                duty = min(0.95, max(0.05, vout_v / (vin_v + vout_v)))
                duty_note = f"buck-boost {vin_v:g}V->{vout_v:g}V"
                duty_from_rails = True
            elif "boost" in topo or vout_v > vin_v * 1.05:
                duty = min(0.95, max(0.05, 1.0 - vin_v / vout_v))
                duty_note = f"boost 1-{vin_v:g}/{vout_v:g}V"
                duty_from_rails = True
            else:
                duty = min(0.95, max(0.05, vout_v / vin_v))
                duty_note = f"buck {vout_v:g}/{vin_v:g}V"
                duty_from_rails = True

        fsw_hz = 1.0e6
        fsw_note = ""
        fsw_from_catalog = False
        attr_fsw_hz = _parse_freq_hz_from_text(attr_fsw_raw)
        if sw_spec is not None and "fsw_khz" in sw_spec.params:
            parsed_f, fsw_note = _parse_fsw_hz(sw_spec.params["fsw_khz"])
            if parsed_f is not None:
                fsw_hz = parsed_f
                fsw_from_catalog = True
        elif attr_fsw_hz is not None and 1.0e4 <= attr_fsw_hz <= 1.0e7:
            fsw_hz = attr_fsw_hz
            fsw_note = f"{fsw_hz * 1e-3:g} kHz (board_attribute)"
        elif re.search(r"\bIP2368\b", meta, re.I):
            fsw_hz = 250.0e3
            fsw_note = "250 kHz (IP2368 4-switch buck-boost)"
        elif draft_sw is not None and getattr(draft_sw, "frequency_hz", None):
            fsw_hz = float(draft_sw.frequency_hz)
            fsw_note = f"{fsw_hz * 1e-3:g} kHz (power_draft)"

        tr_ns = 5.0
        if sw_spec is not None and isinstance(sw_spec.params.get("tr_ns"), (int, float)):
            tr_ns = float(sw_spec.params["tr_ns"])
        elif draft_sw is not None and getattr(draft_sw, "rise_ns", None):
            tr_ns = float(draft_sw.rise_ns)
        elif fsw_from_catalog:
            tr_ns = round(min(25.0, max(3.0, 0.005 / max(fsw_hz, 1.0e4) * 1.0e9)), 1)

        i_from_flow = rail_current_by_ref.get(ref)
        if i_from_flow is not None and i_from_flow > 0:
            i_est = max(0.25, min(5.0, float(i_from_flow)))
            i_note = f"load_flow {i_est:.3g}A"
        elif sw_spec is not None and isinstance(sw_spec.params.get("iout_max_a"), (int, float)):
            imax = float(sw_spec.params["iout_max_a"])
            i_est = max(0.25, min(5.0, 0.5 * imax))
            i_note = f"50% of Iout_max={imax:g}A"
        else:
            i_est = 0.8
            i_note = "default 0.8A"

        vin_in_spec = True
        if sw_spec is not None and vin_v is not None:
            vin_rng = sw_spec.params.get("vin_range_v")
            if isinstance(vin_rng, (list, tuple)) and len(vin_rng) >= 2:
                vin_in_spec = (float(vin_rng[0]) - 0.1) <= vin_v <= (float(vin_rng[1]) + 0.1)

        wf_from_intent = bool(ref in switcher_intent_refs and has_explicit_intent)
        if wf_from_intent:
            wf_source: WaveformSource = "user"
            wf_conf: ConfidenceLevel = "high"
            wf_assumed = False
            wf_basis = f"confirmed intent switcher ({ref}): f_sw={fsw_hz*1e-3:g} kHz, D={duty:.2f}"
        elif sw_spec is not None and (fsw_from_catalog or "iout_max_a" in sw_spec.params):
            wf_source = "datasheet_catalog"
            wf_conf = sw_spec.confidence if vin_in_spec else "medium"  # type: ignore[assignment]
            wf_assumed = not vin_in_spec
            wf_basis = (
                f"{sw_spec.canonical_name} ({sw_spec.datasheet_ref}): "
                f"f_sw={fsw_note or f'{fsw_hz*1e-3:g} kHz'}, t_r={tr_ns:g} ns, "
                f"D={duty:.2f} ({duty_note}), I_pk={i_est:.3g} A ({i_note})"
            )
        elif duty_from_rails or (draft_sw is not None and getattr(draft_sw, "frequency_hz", None)):
            wf_source = "power_tree_derived"
            wf_conf = "medium"
            wf_assumed = False
            wf_basis = (
                f"power tree ({ref}): f_sw={fsw_hz*1e-3:g} kHz, D={duty:.2f} ({duty_note}), "
                f"I_pk={i_est:.3g} A"
            )
        else:
            wf_source = "heuristic_default"
            wf_conf = "low"
            wf_assumed = True
            wf_basis = "heuristic default switcher (1 MHz, 5 ns, D=0.45)"

        if is_verified_switcher:
            paired_l = inductor_refs_by_net.get(assoc_net, ())
            l_note = f"（配对电感 {'/'.join(paired_l)}）" if paired_l else ""
            port_pin = gpad.pin if gpad.refdes == ref else f"{gpad.refdes}.{gpad.pin}"
            is_fet = is_mosfet_here
            # Rank best representative per switching phase net:
            # 0: IC with direct GND pad, 1: low-side FET with direct/shunt GND,
            # 2: IC with borrowed GND pad (e.g. inverting buck-boost), 3: high-side FET.
            if not is_fet and has_direct_gnd:
                sw_prio = 0
            elif is_fet and (has_direct_gnd or has_shunt_gnd):
                sw_prio = 1
            elif not is_fet:
                sw_prio = 2
            else:
                sw_prio = 3
            verified_sw_candidates.append(
                (
                    (sw_prio, 0 if sw_spec is not None else 1, ref),
                    NoiseAggressorSpec(
                        port_id=f"agg_sw_{ref}",
                        label=f"{ref} 开关电源地回路",
                        kind="switching_power",
                        layer=pad_copper_layer(gpad, layer_names),
                        x_mm=float(gpad.x_mm),
                        y_mm=float(gpad.y_mm),
                        refdes=ref,
                        pin=port_pin,
                        associated_net=assoc_net,
                        enabled=True,
                        waveform="trapezoid",
                        current_peak_a=round(i_est, 3),
                        fundamental_hz=round(fsw_hz, 1),
                        rise_time_ns=round(tr_ns, 3),
                        duty_cycle=round(duty, 3),
                        confidence=0.94 if (paired_l or sw_spec is not None) else 0.88,
                        confidence_level="high",
                        waveform_assumed=wf_assumed,
                        waveform_source=wf_source,
                        waveform_confidence=wf_conf,
                        waveform_basis=wf_basis,
                        part_family=sw_spec.canonical_name if sw_spec is not None else "",
                        datasheet_ref=sw_spec.datasheet_ref if sw_spec is not None else "",
                        aggressor_class="dc_dc_switcher",
                        reason=f"默认识别 · {assoc_net}{l_note}",
                        trace_path_mm=t_path,
                        trace_layer=t_layer,
                    ),
                )
            )
        else:
            port_pin = gpad.pin if gpad.refdes == ref else f"{gpad.refdes}.{gpad.pin}"
            low_conf_sw_candidates.append(
                NoiseAggressorSpec(
                    port_id=f"agg_cand_sw_{ref}",
                    label=f"{ref} 瞬态负载 ({assoc_net})",
                    kind="transient_load",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=ref,
                    pin=port_pin,
                    associated_net=assoc_net,
                    enabled=False,
                    waveform="trapezoid",
                    current_peak_a=round(i_est, 3),
                    fundamental_hz=round(fsw_hz, 1),
                    rise_time_ns=round(tr_ns, 3),
                    duty_cycle=round(duty, 3),
                    confidence=0.48,
                    confidence_level="low",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    waveform_confidence="low",
                    waveform_basis="unverified SW-named candidate (no paired inductor or switcher IC)",
                    reason=f"候选 · {assoc_net}",
                    trace_path_mm=t_path,
                    trace_layer=t_layer,
                )
            )

    # Deduplicate verified switchers per switching phase node (e.g. Q1/Q2 on SWA and Q3/Q5/U1
    # on SWB of a 4-switch buck-boost) and cap default-enabled switchers at <= 3.
    best_by_phase: dict[str, tuple[tuple[int, int, str], NoiseAggressorSpec]] = {}
    for rank_key, spec in verified_sw_candidates:
        prev = best_by_phase.get(spec.associated_net)
        if prev is None or rank_key < prev[0]:
            best_by_phase[spec.associated_net] = (rank_key, spec)
    for rank_key, spec in sorted(best_by_phase.values(), key=lambda item: (item[0][0], natural_sort_key(item[1].refdes))):
        spec.enabled = sum(1 for a in aggressors if a.enabled) < 3
        aggressors.append(spec)
        used_agg_refs.add(spec.refdes)

    # 1b. New aggressor classes: motor/H-bridge/gate drivers, Class-D audio, relay/solenoid drivers,
    #     and active clock oscillators/buffers (passive quartz crystals stay victims!).
    for ref in sorted(pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_agg_refs
            or _is_excluded_passive_or_probe(ref)
            or is_connector_component(ref, comp)
            or _POWER_INDUCTOR_REF_RE.match(ref)
        ):
            continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 1:
            continue
        rpads = pads_by_ref[ref]
        ref_nets = [p.net for p in rpads if p.net and not is_unassigned_net_name(p.net)]
        agg_spec = _cached_agg_spec(ref)
        meta = _component_meta_text(ref)

        if agg_spec is not None and agg_spec.category == "motor_gate_driver":
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                if _belongs_to_other_gnd_domain(rpads):
                    continue
                gpad = _find_nearest_gnd_pad(rpads, preferred_nets=ref_nets)
            if gpad is None:
                continue
            topo = (agg_spec.topology or "").lower()
            is_gate = "half_bridge" in topo
            i_pk = float(agg_spec.params.get("iout_max_a") or 1.0)
            tr_ns = float(agg_spec.params.get("tr_ns") or 20.0)
            f_pwm_hz, f_pwm_note = _parse_fsw_hz(agg_spec.params.get("fsw_khz"))
            if f_pwm_hz is None:
                f_pwm_hz = 100.0e3 if is_gate else 50.0e3
                f_pwm_note = f"{f_pwm_hz * 1e-3:g} kHz typical PWM"
            assoc = next(
                (
                    n
                    for n in ref_nets
                    if n not in gnd_nets and not _is_dc_supply_rail_net(board, n, eff_intent)
                ),
                next(
                    (n for n in ref_nets if _is_dc_supply_rail_net(board, n, eff_intent)),
                    primary_gnd,
                ),
            )
            t_layer, t_path = _collect_trace_polyline(
                traces_by_net.get(assoc, ()), assoc, (gpad.x_mm, gpad.y_mm)
            )
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_drv_{ref}",
                    label=f"{ref} {agg_spec.canonical_name} {'栅极驱动' if is_gate else '电机驱动'}地回路",
                    kind="switching_power",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=ref,
                    pin=gpad.pin if gpad.refdes == ref else f"{gpad.refdes}.{gpad.pin}",
                    associated_net=assoc,
                    enabled=sum(1 for a in aggressors if a.enabled) < 3,
                    waveform="trapezoid",
                    current_peak_a=round(i_pk, 3),
                    fundamental_hz=round(f_pwm_hz, 1),
                    rise_time_ns=round(tr_ns, 3),
                    duty_cycle=0.5,
                    confidence=0.92,
                    confidence_level="high",
                    waveform_assumed=False,
                    waveform_source="datasheet_catalog",
                    waveform_confidence=agg_spec.confidence,  # type: ignore[assignment]
                    waveform_basis=(
                        f"{agg_spec.canonical_name} ({agg_spec.datasheet_ref}): "
                        f"I_pk={i_pk:g} A, t_r={tr_ns:g} ns, f_pwm={f_pwm_note}"
                    ),
                    part_family=agg_spec.canonical_name,
                    datasheet_ref=agg_spec.datasheet_ref,
                    aggressor_class="gate_driver" if is_gate else "motor_driver",
                    reason=f"手册识别 · {agg_spec.canonical_name} ({assoc})",
                    trace_path_mm=t_path,
                    trace_layer=t_layer,
                )
            )
            used_agg_refs.add(ref)
            continue

        if _IC_REF_RE.match(ref) and _CLASS_D_HINT_RE.search(meta):
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            assoc = next(
                (n for n in ref_nets if re.search(r"SPK|OUT|PWM|VO", n, re.I)),
                next(
                    (n for n in ref_nets if _is_dc_supply_rail_net(board, n, eff_intent)),
                    primary_gnd,
                ),
            )
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_aud_{ref}",
                    label=f"{ref} Class-D 音频功放地回路",
                    kind="switching_power",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=ref,
                    pin=gpad.pin if gpad.refdes == ref else f"{gpad.refdes}.{gpad.pin}",
                    associated_net=assoc,
                    enabled=sum(1 for a in aggressors if a.enabled) < 3,
                    waveform="trapezoid",
                    current_peak_a=0.8,
                    fundamental_hz=400.0e3,
                    rise_time_ns=15.0,
                    duty_cycle=0.5,
                    confidence=0.84,
                    confidence_level="medium",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    waveform_confidence="low",
                    waveform_basis="Class-D PWM carrier estimate (400 kHz, 15 ns, 0.8 A)",
                    aggressor_class="class_d_audio",
                    reason=f"Class-D 功放 · {assoc}",
                )
            )
            used_agg_refs.add(ref)
            continue

        if (_IC_REF_RE.match(ref) or _MOSFET_REF_RE.match(ref)) and _RELAY_SOLENOID_HINT_RE.search(
            meta
        ):
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            assoc = next(
                (n for n in ref_nets if re.search(r"RELAY|SOLENOID|COIL", n, re.I)),
                primary_gnd,
            )
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_rly_{ref}",
                    label=f"{ref} 继电器/电磁阀驱动回流",
                    kind="transient_load",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=ref,
                    pin=gpad.pin if gpad.refdes == ref else f"{gpad.refdes}.{gpad.pin}",
                    associated_net=assoc,
                    enabled=sum(1 for a in aggressors if a.enabled) < 3,
                    waveform="trapezoid",
                    current_peak_a=0.5,
                    fundamental_hz=10.0e3,
                    rise_time_ns=50.0,
                    duty_cycle=0.5,
                    confidence=0.80,
                    confidence_level="medium",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    waveform_confidence="low",
                    waveform_basis="Relay/solenoid driver transient estimate (0.5 A, 10 kHz, 50 ns)",
                    aggressor_class="relay_solenoid_driver",
                    reason=f"继电器/感性驱动 · {assoc}",
                )
            )
            used_agg_refs.add(ref)
            continue

        has_supply_pad = any(_is_dc_supply_rail_net(board, n, eff_intent) for n in ref_nets)
        is_passive_xtal = bool(
            agg_spec is not None
            and agg_spec.category == "clock_osc"
            and "CRYSTAL" in agg_spec.canonical_name.upper()
            and not has_supply_pad
        )
        is_active_clk = bool(
            not is_passive_xtal
            and has_supply_pad
            and (
                _ACTIVE_CLOCK_DRV_RE.search(meta)
                or (
                    _XTAL_REF_RE.match(ref)
                    and any(_CLOCK_PLL_RE.search(n) or "CLK" in n.upper() for n in ref_nets)
                )
            )
        )
        if is_active_clk:
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            clk_net = next(
                (
                    n
                    for n in ref_nets
                    if ("CLK" in n.upper() or _CLOCK_PLL_RE.search(n))
                    and not _is_dc_supply_rail_net(board, n, eff_intent)
                ),
                next(
                    (
                        n
                        for n in ref_nets
                        if n not in gnd_nets and not _is_dc_supply_rail_net(board, n, eff_intent)
                    ),
                    primary_gnd,
                ),
            )
            f_clk = _parse_freq_hz_from_text(meta)
            f_hz = f_clk if f_clk is not None else 25.0e6
            t_layer, t_path = _collect_trace_polyline(
                traces_by_net.get(clk_net, ()), clk_net, (gpad.x_mm, gpad.y_mm)
            )
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_clk_{ref}",
                    label=f"{ref} 有源时钟/缓冲器回流 ({clk_net})",
                    kind="high_speed_io",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=clk_net,
                    enabled=sum(1 for a in aggressors if a.enabled) < 3,
                    waveform="trapezoid",
                    current_peak_a=0.025,
                    fundamental_hz=round(f_hz, 1),
                    rise_time_ns=1.5,
                    duty_cycle=0.5,
                    confidence=0.86 if f_clk is not None else 0.78,
                    confidence_level="high" if f_clk is not None else "medium",
                    waveform_assumed=f_clk is None,
                    waveform_source="interface_profile" if f_clk is not None else "heuristic_default",
                    waveform_confidence="medium" if f_clk is not None else "low",
                    waveform_basis=(
                        f"Active clock oscillator/buffer ({f_hz * 1e-6:g} MHz, t_r=1.5 ns, 25 mA)"
                    ),
                    aggressor_class="clock_driver",
                    reason=f"有源时钟源 · {clk_net}",
                    trace_path_mm=t_path,
                    trace_layer=t_layer,
                )
            )
            used_agg_refs.add(ref)

    # 1c. Discrete half-bridge phase nodes (3-phase FOC / H-bridge / GaN inverters). Two
    #     transistors share an unloaded midpoint: one also reaches a DC rail, the other
    #     primary_gnd or a low-ohm shunt to primary_gnd. The commutated load current returns
    #     through primary_gnd (never teleporting a half-bridge on another ground domain).
    shunt_nets: set[str] = set(primary_shunt_nets)
    driver_fsw_hz: float | None = None
    for d_ref, d_comp in comp_map.items():
        d_spec = catalog_spec_by_ref.get(d_ref)
        if d_spec is not None and d_spec.category == "motor_gate_driver":
            parsed_pwm, _ = _parse_fsw_hz(d_spec.params.get("fsw_khz"))
            if parsed_pwm is not None:
                driver_fsw_hz = parsed_pwm
                break
    fet_nets: dict[str, set[str]] = {}
    for q_ref, q_pads in pads_by_ref.items():
        q_comp = comp_map.get(q_ref)
        if not _is_mosfet_component(q_ref, q_comp) or (q_comp is not None and q_comp.dnp):
            continue
        fet_nets[q_ref] = {p.net for p in q_pads if p.net and not is_unassigned_net_name(p.net)}
    used_phase_nets = {a.associated_net for a in aggressors if a.kind == "switching_power"}
    phase_candidates: dict[str, tuple[str, str]] = {}
    for q_hi, nets_hi in fet_nets.items():
        if not any(_is_dc_supply_rail_net(board, n, eff_intent) for n in nets_hi):
            continue
        for q_lo, nets_lo in fet_nets.items():
            if q_lo == q_hi or not (nets_lo & ({primary_gnd} | shunt_nets)):
                continue
            if any(_is_dc_supply_rail_net(board, n, eff_intent) for n in nets_lo):
                continue
            for mid in sorted(nets_hi & nets_lo):
                if (
                    mid in gnd_nets
                    or mid in shunt_nets
                    or mid in used_phase_nets
                    or mid in inductor_refs_by_net
                    or _is_dc_supply_rail_net(board, mid, eff_intent)
                    or is_config_or_control_net(mid)
                ):
                    continue
                phase_candidates.setdefault(mid, (q_hi, q_lo))
    for mid, (q_hi, q_lo) in sorted(phase_candidates.items()):
        lo_pads = pads_by_ref.get(q_lo, ())
        if _belongs_to_other_gnd_domain(lo_pads):
            continue
        gpad = _best_gnd_pad(q_lo)
        if gpad is None:
            gpad = (
                _find_nearest_gnd_pad(lo_pads, preferred_nets=sorted(fet_nets[q_lo] & shunt_nets))
                if lo_pads
                else None
            )
        if gpad is None:
            continue
        i_phase = max(0.5, min(10.0, float(rail_current_by_ref.get(q_hi) or 2.0)))
        f_pwm = driver_fsw_hz or 20.0e3
        t_layer, t_path = _collect_trace_polyline(
            traces_by_net.get(mid, ()), mid, (gpad.x_mm, gpad.y_mm)
        )
        aggressors.append(
            NoiseAggressorSpec(
                port_id=f"agg_hb_{q_lo}",
                label=f"{q_hi}/{q_lo} 半桥相节点 ({mid}) 地回路",
                kind="switching_power",
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=q_lo,
                pin=gpad.pin if gpad.refdes == q_lo else f"{gpad.refdes}.{gpad.pin}",
                associated_net=mid,
                enabled=sum(1 for a in aggressors if a.enabled) < 3,
                waveform="trapezoid",
                current_peak_a=round(i_phase, 3),
                fundamental_hz=round(f_pwm, 1),
                rise_time_ns=20.0,
                duty_cycle=0.5,
                confidence=0.86,
                confidence_level="high",
                waveform_assumed=driver_fsw_hz is None,
                waveform_source="datasheet_catalog" if driver_fsw_hz else "heuristic_default",
                waveform_confidence="medium" if driver_fsw_hz else "low",
                waveform_basis=(
                    f"discrete half-bridge {q_hi}/{q_lo}: I_pk={i_phase:.3g} A, "
                    f"f_pwm={f_pwm * 1e-3:g} kHz, t_r=20 ns"
                ),
                aggressor_class="half_bridge_phase",
                reason=f"半桥相节点 · {mid}",
                trace_path_mm=t_path,
                trace_layer=t_layer,
            )
        )
        used_agg_refs.add(q_lo)
        used_agg_refs.add(q_hi)

    # 2. High-speed / interface PHY & clock driver aggressors.
    fast_nets = board_high_speed_nets(
        board, {p.net for p in board.pads if p.net and not is_config_or_control_net(p.net)}
    )
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_agg_refs
            or _is_excluded_passive_or_probe(ref)
            or is_connector_component(ref, comp)
            or _is_mosfet_component(ref, comp)
            or _POWER_INDUCTOR_REF_RE.match(ref)
        ):
            continue
        comp_spec = catalog_spec_by_ref.get(ref)
        rpads = pads_by_ref.get(ref, ())
        hs_nets = sorted(
            {
                p.net
                for p in rpads
                if p.net in fast_nets
                and not is_config_or_control_net(p.net)
                and not _ANALOG_DIFF_NET_RE.search(p.net)
            }
        )
        is_catalog_phy = bool(
            comp_spec is not None and comp_spec.category in {"eth_phy", "usb_bridge", "transceiver"}
        )
        if not hs_nets and not is_catalog_phy:
            continue
        # Magnetics, RJ45 jacks, ESD arrays and common-mode chokes sit on the same
        # differential nets but are passive. Only a driver injects the edge current.
        if not (_ACTIVE_REF_RE.match(ref) or is_catalog_phy):
            continue
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        if hs_nets:
            hs_net = hs_nets[0]
        else:
            sig_nets = sorted(
                {
                    p.net
                    for p in rpads
                    if p.net
                    and p.net not in gnd_nets
                    and not _is_dc_supply_rail_net(board, p.net, eff_intent)
                    and not is_config_or_control_net(p.net)
                }
            )
            if not sig_nets:
                continue
            hs_net = sig_nets[0]

        cls = board.net_class(hs_net)
        dev_text = f"{comp.value} {comp.part_class}" if comp is not None else ""
        prof = match_interface_profile(hs_net, getattr(cls, "name", "") if cls else "", dev_text)
        if prof is None and comp is not None:
            prof = match_interface_profile_for_component(comp)

        hs_info = board.nets.get(hs_net)
        hs_explicit = bool(hs_info and hs_info.is_high_speed and not hs_info.high_speed_inferred)
        hs_conf = (
            0.90
            if (prof is not None and (hs_explicit or is_catalog_phy))
            else (0.88 if (hs_explicit or len(hs_nets) >= 2) else 0.78)
        )
        hs_level: ConfidenceLevel = "high" if hs_conf >= 0.85 else "medium"
        t_layer, t_path = _collect_trace_polyline(
            traces_by_net.get(hs_net, ()), hs_net, (gpad.x_mm, gpad.y_mm)
        )

        if prof is not None:
            f_hs_hz = max(1.0e4, min(5.0e9, float(prof.rate_gbps) * 5.0e8))
            tr_hs_ns = max(0.05, float(prof.rise_ps) / 1000.0)
            i_hs_a = max(
                0.005,
                min(0.25, float(prof.swing_mv) / (2.0 * max(float(prof.tx_ohm), 10.0) * 1000.0)),
            )
            hs_wf_source: WaveformSource = "interface_profile"
            hs_wf_assumed = not (is_catalog_phy or hs_explicit)
            hs_wf_conf: ConfidenceLevel = "high" if (is_catalog_phy or hs_explicit) else "medium"
            hs_wf_basis = (
                f"{prof.standard} ({prof.name}): f_0={f_hs_hz * 1e-6:g} MHz, "
                f"t_r={tr_hs_ns:g} ns, I_pk={i_hs_a * 1e3:.1f} mA "
                f"({prof.swing_mv:g} mV / 2·{prof.tx_ohm:g} Ω)"
            )
        else:
            f_hs_hz = 25.0e6
            tr_hs_ns = 1.0
            i_hs_a = 0.05
            hs_wf_source = "heuristic_default"
            hs_wf_assumed = True
            hs_wf_conf = "low"
            hs_wf_basis = "heuristic default HS IO (50 mA, 25 MHz, 1.0 ns)"

        enabled_cnt = sum(1 for a in aggressors if a.enabled)
        aggressors.append(
            NoiseAggressorSpec(
                port_id=f"agg_hs_{ref}",
                label=f"{ref} 高速信号回流 ({hs_net})",
                kind="high_speed_io",
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=hs_net,
                enabled=enabled_cnt < 3,
                waveform="trapezoid",
                current_peak_a=round(i_hs_a, 4),
                fundamental_hz=round(f_hs_hz, 1),
                rise_time_ns=round(tr_hs_ns, 3),
                duty_cycle=0.5,
                confidence=hs_conf,
                confidence_level=hs_level,
                waveform_assumed=hs_wf_assumed,
                waveform_source=hs_wf_source,
                waveform_confidence=hs_wf_conf,
                waveform_basis=hs_wf_basis,
                part_family=comp_spec.canonical_name if comp_spec is not None else "",
                datasheet_ref=comp_spec.datasheet_ref if comp_spec is not None else "",
                aggressor_class="high_speed_io",
                reason=f"高速信号 · {hs_net}" + (f" ({prof.name})" if prof else ""),
                trace_path_mm=t_path,
                trace_layer=t_layer,
            )
        )
        used_agg_refs.add(ref)

    # Append unverified switching-named candidates (low-confidence & unchecked) if unused.
    for cand in low_conf_sw_candidates:
        if cand.refdes and cand.refdes not in used_agg_refs:
            aggressors.append(cand)
            used_agg_refs.add(cand.refdes)

    # 3. Digital / active load transient aggressors.
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        full_spec = catalog_spec_by_ref.get(ref)
        if (
            ref in used_agg_refs
            or _is_excluded_passive_or_probe(ref)
            or is_connector_component(ref, comp)
            or _XTAL_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_ldo_component(ref, comp, ldo_intent_refs, full_spec, spec_resolved=True)
            or _is_passive_load_switch(ref, comp)
        ):
            continue
        if ref not in load_refs_set and not _IC_REF_RE.match(ref):
            continue
        load_spec = _cached_load_spec(ref)
        # Jumpers, headers and passive parts listed as rail loads draw no switched current.
        if not (
            _ACTIVE_REF_RE.match(ref)
            or ref in confirmed_load_refs
            or ref in load_steps_by_ref
            or load_spec is not None
        ):
            continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 1:
            continue
        meta = _component_meta_text(ref)
        vic_spec = _cached_vic_spec(ref)
        if (_is_true_catalog_victim(vic_spec) or _ANALOG_HINT_RE.search(meta)) and (
            len(aggressors) > 0 or len(gnd_pads_by_ref) > 2
        ):
            # Prefer treating sensitive analog/RF/ADC/sensor ICs as victims unless no other pads exist.
            continue
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        load_step = load_steps_by_ref.get(ref)
        user_backed = ref in confirmed_load_refs or load_step is not None
        ld_part_family = ""
        ld_datasheet_ref = ""
        ld_f_hz = 5.0e6

        if load_step is not None and abs(load_step.step_a) > 0 and load_step.slew_a_per_us > 0:
            i_est = abs(float(load_step.step_a))
            tr_ns = i_est / float(load_step.slew_a_per_us) * 1.0e3
            ld_wf_source: WaveformSource = "user"
            ld_wf_assumed = False
            ld_wf_conf: ConfidenceLevel = "high"
            ld_wf_basis = f"confirmed intent load_step ({ref}): {i_est:g} A, t_r={tr_ns:g} ns"
        elif load_spec is not None and any(
            isinstance(load_spec.params.get(k), (int, float)) and float(load_spec.params[k]) > 0
            for k in ("step_di_a", "i_typ_a", "i_max_a")
        ):
            if (
                isinstance(load_spec.params.get("step_di_a"), (int, float))
                and load_spec.params["step_di_a"] > 0
            ):
                i_est = float(load_spec.params["step_di_a"])
                i_key = "step_di_a"
            elif (
                isinstance(load_spec.params.get("i_typ_a"), (int, float))
                and load_spec.params["i_typ_a"] > 0
            ):
                i_est = float(load_spec.params["i_typ_a"])
                i_key = "i_typ_a"
            else:
                i_est = 0.5 * float(load_spec.params["i_max_a"])
                i_key = "0.5*i_max_a"
            i_est = max(0.005, min(5.0, i_est))
            if isinstance(load_spec.params.get("tr_ns"), (int, float)):
                tr_ns = max(0.1, float(load_spec.params["tr_ns"]))
            else:
                tr_ns = (
                    1.5
                    if load_spec.category in {"mcu_soc", "fpga", "rf_wireless", "eth_phy"}
                    else 2.5
                )
            ld_f_hz = (
                10.0e6
                if load_spec.category in {"mcu_soc", "fpga", "rf_wireless", "eth_phy"}
                else 5.0e6
            )
            ld_wf_source = "datasheet_catalog"
            ld_wf_assumed = False
            ld_wf_conf = load_spec.confidence  # type: ignore[assignment]
            ld_part_family = load_spec.canonical_name
            ld_datasheet_ref = load_spec.datasheet_ref
            ld_wf_basis = (
                f"{load_spec.canonical_name} ({load_spec.datasheet_ref}): "
                f"I_pk={i_est * 1e3:.1f} mA ({i_key}), f_act={ld_f_hz * 1e-6:g} MHz, t_r={tr_ns:g} ns"
            )
        else:
            i_est = max(0.15, min(3.0, rail_current_by_ref.get(ref, 0.35)))
            tr_ns = 2.0
            ld_wf_source = "heuristic_default"
            ld_wf_assumed = True
            ld_wf_conf = "low"
            ld_wf_basis = f"heuristic default transient load ({i_est:.3g} A, 5 MHz, 2.0 ns)"

        pwr_net = next(
            (
                p.net
                for p in pads_by_ref.get(ref, ())
                if _is_dc_supply_rail_net(board, p.net, eff_intent)
            ),
            primary_gnd,
        )
        enabled_cnt = sum(1 for a in aggressors if a.enabled)
        if user_backed:
            ld_conf = 0.78
            ld_level: ConfidenceLevel = "medium"
            ld_enabled = enabled_cnt < 2
            ld_label = f"{ref} 数字负载瞬态地回流"
            ld_reason = f"功耗意图 · 电源 {pwr_net}"
        elif ld_wf_source == "datasheet_catalog":
            ld_conf = 0.80
            ld_level = "medium"
            ld_enabled = enabled_cnt < 2
            ld_label = f"{ref} {ld_part_family} 负载瞬态地回流"
            ld_reason = f"手册识别 · {ld_part_family} · 电源 {pwr_net}"
        elif ref in source_refs_ordered and ref not in load_refs_set:
            ld_conf = 0.46
            ld_level = "low"
            ld_enabled = False
            ld_label = f"{ref} 供电瞬态"
            ld_reason = f"候选 · 电源 {pwr_net}"
        else:
            ld_conf = 0.56
            ld_level = "low"
            ld_enabled = False
            ld_label = f"{ref} 数字负载瞬态"
            ld_reason = f"候选 · 电源 {pwr_net}"
        aggressors.append(
            NoiseAggressorSpec(
                port_id=f"agg_ld_{ref}",
                label=ld_label,
                kind="transient_load",
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=pwr_net,
                enabled=ld_enabled,
                waveform="trapezoid",
                current_peak_a=round(i_est, 4),
                fundamental_hz=round(ld_f_hz, 1),
                rise_time_ns=round(tr_ns, 3),
                duty_cycle=0.5,
                confidence=ld_conf,
                confidence_level=ld_level,
                waveform_assumed=ld_wf_assumed,
                waveform_source=ld_wf_source,
                waveform_confidence=ld_wf_conf,
                waveform_basis=ld_wf_basis,
                part_family=ld_part_family,
                datasheet_ref=ld_datasheet_ref,
                aggressor_class="transient_load",
                reason=ld_reason,
            )
        )
        used_agg_refs.add(ref)

    # Fallback low-confidence candidate if none detected (prefer non-TP pad on the same
    # copper polygon as ref_anchor so fragmented shield/chassis domains stay KCL-connected).
    if not aggressors:
        ax, ay = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])
        anchor_pt = Point(ax, ay).buffer(0.35)
        ref_polys = [g for g in gnd_polys if g.intersects(anchor_pt)]
        # Expand ref_polys across any gnd_vias that physically stitch layers of this island,
        # so multi-layer planes stay connected while isolated corner islands (e.g. chassis
        # mounting rings) never jump to an unconnected corner.
        connected_ref_polys = list(ref_polys)
        if connected_ref_polys and gnd_vias and len(gnd_polys) > len(connected_ref_polys):
            via_pts = [Point(v.x_mm, v.y_mm).buffer(max(0.25, 0.5 * v.pad_mm)) for v in gnd_vias]
            changed = True
            while changed:
                changed = False
                for g in gnd_polys:
                    if any(g is cur for cur in connected_ref_polys):
                        continue
                    if any(
                        g.intersects(vp) and any(cur.intersects(vp) for cur in connected_ref_polys)
                        for vp in via_pts
                    ):
                        connected_ref_polys.append(g)
                        changed = True
        # Prefer an active IC (even analog/LDO on analog-only boards like LCR/milliohm meters)
        # before falling back to a synthetic copper injection point; NEVER pick a passive C*/R*/L*/D*!
        def _reserve_sensitive_probe(ref: str) -> bool:
            # Without a supply pin, assuming a load here would consume the sense pad.
            if not _is_true_catalog_victim(_cached_vic_spec(ref)) and not (
                _VICTIM_ACTIVE_RE.match(ref) and _ANALOG_HINT_RE.search(_component_meta_text(ref))
            ):
                return False
            return not any(
                _is_dc_supply_rail_net(board, pad.net, eff_intent)
                for pad in pads_by_ref.get(ref, ())
            )

        active_ic_gpads = [
            p
            for r_key, plist in gnd_pads_by_ref.items()
            if _ACTIVE_REF_RE.match(r_key)
            and not _is_excluded_passive_or_probe(r_key)
            and not is_connector_component(r_key, comp_map.get(r_key))
            and not _reserve_sensitive_probe(r_key)
            for p in plist
            if math.hypot(p.x_mm - ax, p.y_mm - ay) > 1.5
            and (
                not connected_ref_polys
                or any(
                    g.intersects(
                        Point(p.x_mm, p.y_mm).buffer(max(0.25, 0.5 * min(p.width_mm, p.height_mm)))
                    )
                    for g in connected_ref_polys
                )
            )
        ]
        if active_ic_gpads:
            far_pad = max(active_ic_gpads, key=lambda p: (p.x_mm - ax) ** 2 + (p.y_mm - ay) ** 2)
            pwr_net_fb = next(
                (
                    p.net
                    for p in pads_by_ref.get(far_pad.refdes, ())
                    if _is_dc_supply_rail_net(board, p.net, eff_intent)
                ),
                primary_gnd,
            )
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_ld_{far_pad.refdes}",
                    label=f"{far_pad.refdes} 负载瞬态地回流",
                    kind="transient_load",
                    layer=pad_copper_layer(far_pad, layer_names),
                    x_mm=float(far_pad.x_mm),
                    y_mm=float(far_pad.y_mm),
                    refdes=far_pad.refdes,
                    pin=far_pad.pin,
                    associated_net=pwr_net_fb,
                    enabled=False,
                    waveform="trapezoid",
                    current_peak_a=0.15,
                    fundamental_hz=1.0e6,
                    rise_time_ns=5.0,
                    duty_cycle=0.5,
                    confidence=0.52,
                    confidence_level="low",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    waveform_basis="fallback active IC load transient (0.15 A, 1 MHz, 5 ns)",
                    aggressor_class="transient_load",
                    reason=f"候选 · 远端芯片 ({pwr_net_fb})",
                )
            )
            used_agg_refs.add(far_pad.refdes)
        else:
            dom_layer = (
                str(ref_anchor.get("layer") or "")
                if ref_polys
                else max(layer_summaries, key=lambda s: float(s["copper_area_mm2"]))["layer"]
            )
            if ref_polys:
                target_poly = max(ref_polys, key=lambda g: g.area)
                rp_bb = target_poly.bounds
                ext_pts = list(getattr(target_poly, "exterior", target_poly).coords) if hasattr(target_poly, "exterior") else []
                if ext_pts:
                    cx_p, cy_p = target_poly.centroid.x, target_poly.centroid.y
                    far_v = max(ext_pts, key=lambda pt: (pt[0] - ax) ** 2 + (pt[1] - ay) ** 2)
                    # Step slightly inward toward centroid so the point sits inside the copper pour.
                    fx = float(far_v[0] * 0.8 + cx_p * 0.2)
                    fy = float(far_v[1] * 0.8 + cy_p * 0.2)
                else:
                    fx, fy = float(rp_bb[2]), float(rp_bb[3])
            else:
                # Pick far corner of GND copper bounding box opposite the 0V reference anchor.
                cand_pts = [
                    (
                        gnd_bb[0] + 0.15 * (gnd_bb[2] - gnd_bb[0]),
                        gnd_bb[1] + 0.25 * (gnd_bb[3] - gnd_bb[1]),
                    ),
                    (
                        gnd_bb[0] + 0.85 * (gnd_bb[2] - gnd_bb[0]),
                        gnd_bb[1] + 0.75 * (gnd_bb[3] - gnd_bb[1]),
                    ),
                    (
                        gnd_bb[0] + 0.85 * (gnd_bb[2] - gnd_bb[0]),
                        gnd_bb[1] + 0.25 * (gnd_bb[3] - gnd_bb[1]),
                    ),
                    (
                        gnd_bb[0] + 0.15 * (gnd_bb[2] - gnd_bb[0]),
                        gnd_bb[1] + 0.75 * (gnd_bb[3] - gnd_bb[1]),
                    ),
                ]
                fx, fy = max(cand_pts, key=lambda pt: (pt[0] - ax) ** 2 + (pt[1] - ay) ** 2)
            aggressors.append(
                NoiseAggressorSpec(
                    port_id="agg_auto_pt",
                    label="铜皮远端注入点",
                    kind="custom",
                    layer=dom_layer,
                    x_mm=float(fx),
                    y_mm=float(fy),
                    associated_net=primary_gnd,
                    enabled=False,
                    waveform="trapezoid",
                    current_peak_a=0.5,
                    fundamental_hz=1.0e6,
                    rise_time_ns=5.0,
                    duty_cycle=0.5,
                    confidence=0.40,
                    confidence_level="low",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    reason="候选 · 铜皮远端",
                )
            )

    # Keep a usable primary port even on boards without verified switchers.
    # The waveform and confidence stay heuristic when using a fallback.
    if not any(a.enabled for a in aggressors):
        best = max(
            aggressors,
            key=lambda a: (
                a.kind == "transient_load",
                a.confidence,
                math.hypot(a.x_mm - ref_anchor["x_mm"], a.y_mm - ref_anchor["y_mm"]),
            ),
        )
        best.enabled = True
    aggressors.sort(key=lambda a: not a.enabled)
    aggressors = aggressors[: max(1, max_aggressors)]

    # A draft rail source can also be the only enabled high-speed driver.
    # Moving that driver behind disabled candidates cannot separate its port
    # from the fixed 0 V node. Resolve the reference before placing probes.
    active_refs = {a.refdes for a in aggressors if a.enabled}
    if ref_anchor_pad is not None and any(
        a.enabled
        and (
            (a.refdes == ref_anchor_pad.refdes and a.pin == ref_anchor_pad.pin)
            or math.hypot(a.x_mm - ref_anchor["x_mm"], a.y_mm - ref_anchor["y_mm"]) < 0.8
        )
        for a in aggressors
    ):
        driven_nets = {a.associated_net for a in aggressors if a.enabled and a.associated_net}
        connectors = sorted(
            (
                ref
                for ref in gnd_pads_by_ref
                if is_connector_component(ref, comp_map.get(ref))
            ),
            key=lambda ref: (
                not any(p.net in driven_nets for p in pads_by_ref[ref]),
                not any(
                    re.search(r"(?:^|_)(?:VIN|VBUS|IN)(?:_|$)", p.net or "", re.I)
                    for p in pads_by_ref[ref]
                ),
                not any(_is_dc_supply_rail_net(board, p.net, eff_intent) for p in pads_by_ref[ref]),
                natural_sort_key(ref),
            ),
        )
        rebound_ref = False
        for ref in [*primary_bridge_refs, *source_refs_ordered, *connectors]:
            if ref in active_refs or ref not in gnd_pads_by_ref:
                continue
            cand_pad = _pick_pour_pad([ref]) or gnd_pads_by_ref[ref][0]
            if any(
                a.enabled and math.hypot(a.x_mm - cand_pad.x_mm, a.y_mm - cand_pad.y_mm) < 0.8
                for a in aggressors
            ):
                continue
            ref_anchor = _pad_anchor(cand_pad)
            notes.append(
                f"{ref_anchor_pad.refdes}.{ref_anchor_pad.pin} 与注入源重合，"
                f"自动参考地改用 {ref_anchor['label']}。"
            )
            rebound_ref = True
            break
        if not rebound_ref:
            # Secondary ground domains (e.g. AGND with only one IC + bypass caps + star bridge)
            # fall back to the farthest distinct GND pad on the same ground net.
            active_xy = [(a.x_mm, a.y_mm) for a in aggressors if a.enabled]
            other_gpads = [
                p
                for r_key, plist in gnd_pads_by_ref.items()
                if r_key not in active_refs
                and not _is_mechanical_component(r_key, comp_map.get(r_key))
                for p in plist
                if min((math.hypot(p.x_mm - x, p.y_mm - y) for x, y in active_xy), default=99.0)
                > 1.0
            ]
            if other_gpads:
                far_ref = max(
                    other_gpads,
                    key=lambda p: (
                        _pad_on_gnd_pour(p),
                        min((math.hypot(p.x_mm - x, p.y_mm - y) for x, y in active_xy), default=0.0),
                    ),
                )
                ref_anchor = _pad_anchor(far_ref)
                notes.append(
                    f"{ref_anchor_pad.refdes}.{ref_anchor_pad.pin} 与注入源重合，"
                    f"自动参考地改用 {ref_anchor['label']}。"
                )

    # --- Victims / Sensitive Probes ---
    # 0. Datasheet-catalog verified sensitive victims (precision ADC/DAC, Audio, CSA/OpAmp, VREF, RF, Sensor, Xtal).
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or is_connector_component(ref, comp)
            or comp is None
        ):
            continue
        vic_spec = _cached_vic_spec(ref)
        if not _is_true_catalog_victim(vic_spec):
            continue
        assert vic_spec is not None
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        v_kind, v_budget_mv, v_conf, cat_zh = _victim_spec_profile(vic_spec)
        prefix_id = "vic_clk" if v_kind == "clock_pll" else "vic_ana"
        victims.append(
            NoiseVictimSpec(
                port_id=f"{prefix_id}_{ref}",
                label=f"{ref} {vic_spec.canonical_name} ({cat_zh})",
                kind=v_kind,
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=primary_gnd,
                enabled=True,
                noise_budget_mv=v_budget_mv,
                confidence=v_conf,
                reason=(
                    f"手册识别 {vic_spec.canonical_name}（{cat_zh}），"
                    f"建议地弹预算 {v_budget_mv:g} mV。"
                ),
                victim_source="datasheet_catalog",
                victim_confidence=vic_spec.confidence,  # type: ignore[assignment]
                victim_basis=(
                    f"{vic_spec.canonical_name} ({vic_spec.datasheet_ref}): "
                    f"{vic_spec.category} ground-noise budget {v_budget_mv:g} mV"
                ),
                part_family=vic_spec.canonical_name,
                datasheet_ref=vic_spec.datasheet_ref,
            )
        )
        used_vic_refs.add(ref)

    # 1. Analog / VREF / ADC / Sensor references (active silicon only; passive NTC thermistors excluded).
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_vic_refs
            or _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or is_connector_component(ref, comp)
        ):
            continue
        meta = _component_meta_text(ref)
        if _ANALOG_HINT_RE.search(meta) and _VICTIM_ACTIVE_RE.match(ref):
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_ana_{ref}",
                    label=f"{ref} 模拟/基准敏感地",
                    kind="analog_ref",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=10.0,
                    confidence=0.92,
                    reason=f"识别到模拟/基准特征（{ref}），对公共地阻抗噪声敏感（预算 10 mV）。",
                    victim_source="heuristic_default",
                    victim_confidence="medium",
                    victim_basis=f"analog net/part hint on {ref} (general analog budget 10 mV)",
                )
            )
            used_vic_refs.add(ref)

    # 2. Clock / Crystal / PLL references.
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_vic_refs
            or _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or (is_connector_component(ref, comp) and not _XTAL_REF_RE.match(ref))
        ):
            continue
        meta = _component_meta_text(ref)
        if _XTAL_REF_RE.match(ref) or _CLOCK_PLL_RE.search(meta):
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_clk_{ref}",
                    label=f"{ref} 时钟/晶振参考地",
                    kind="clock_pll",
                    layer=pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=15.0,
                    confidence=0.88,
                    reason=f"时钟/晶振参考地 {ref} 易受地弹调制引入相位抖动（预算 15 mV）。",
                    victim_source="heuristic_default",
                    victim_confidence="medium",
                    victim_basis=f"clock/crystal hint on {ref} (clock jitter budget 15 mV)",
                )
            )
            used_vic_refs.add(ref)

    # 3. Secondary active ICs first, then board-edge IO / connector common-mode reference pins.
    ic_victim_refs = []
    conn_victim_refs = []
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_vic_refs
            or _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
        ):
            continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 2:
            continue
        # Prefer distinct components from active aggressors as victims when others exist.
        if ref in used_agg_refs and len(gnd_pads_by_ref) > len(used_agg_refs) + 1:
            continue
        if is_connector_component(ref, comp):
            conn_victim_refs.append(ref)
        elif _IC_REF_RE.match(ref):
            ic_victim_refs.append(ref)

    for ref in ic_victim_refs:
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        victims.append(
            NoiseVictimSpec(
                port_id=f"vic_ic_{ref}",
                label=f"{ref} 芯片参考地",
                kind="digital_ref",
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=primary_gnd,
                enabled=len(victims) < 3,
                noise_budget_mv=30.0,
                confidence=0.72,
                reason=f"芯片 {ref} 参考地引脚观测点（数字噪声容限 30 mV）。",
                victim_source="heuristic_default",
                victim_confidence="low",
                victim_basis=f"digital IC {ref} reference ground budget 30 mV",
            )
        )
        used_vic_refs.add(ref)

    for ref in conn_victim_refs:
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        victims.append(
            NoiseVictimSpec(
                port_id=f"vic_io_{ref}",
                label=f"{ref} 接口共模参考地",
                kind="connector_cm",
                layer=pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=primary_gnd,
                enabled=len(victims) < 4,
                noise_budget_mv=20.0,
                confidence=0.80,
                reason=(
                    f"外部接口连接器 {ref} 参考地电位抬升会直接驱动线缆共模辐射（预算 20 mV）。"
                ),
                victim_source="heuristic_default",
                victim_confidence="medium",
                victim_basis=f"external connector {ref} common-mode budget 20 mV",
            )
        )
        used_vic_refs.add(ref)

    # Prefer independent probes to measuring the injection pad itself.
    victims = [
        v for v in victims
        if not any(
            a.enabled and a.layer == v.layer
            and math.hypot(a.x_mm - v.x_mm, a.y_mm - v.y_mm) < 1e-3
            for a in aggressors
        )
    ]

    # Ensure victims do not sit directly on the 0V Dirichlet anchor pad (where V == 0 identically).
    ax_ref, ay_ref = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])
    victims = [v for v in victims if math.hypot(v.x_mm - ax_ref, v.y_mm - ay_ref) > 0.8]

    # Ensure at least one victim exists (pick a distinct non-passive GND pad or board midpoint).
    if not victims:
        primary_agg = aggressors[0]
        ax, ay = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])

        def _fallback_rank(p: Pad) -> tuple[int, float]:
            # Prefer an independent IC reference, then a cable connector; passives are excluded.
            ref_p = p.refdes or ""
            comp_p = comp_map.get(ref_p)
            if _VICTIM_ACTIVE_RE.match(ref_p) and not is_connector_component(ref_p, comp_p):
                tier = 0
            elif is_connector_component(ref_p, comp_p):
                tier = 1
            else:
                tier = 2
            return tier, -math.hypot(p.x_mm - primary_agg.x_mm, p.y_mm - primary_agg.y_mm)

        all_gpads = [p for plist in gnd_pads_by_ref.values() for p in plist]
        cand_pads = sorted(
            (
                p
                for p in all_gpads
                if math.hypot(p.x_mm - primary_agg.x_mm, p.y_mm - primary_agg.y_mm) > 1.0
                and math.hypot(p.x_mm - ax, p.y_mm - ay) > 0.5
                and p.refdes != primary_agg.refdes
                and not _is_excluded_passive_or_probe(p.refdes)
                and not _POWER_INDUCTOR_REF_RE.match(p.refdes)
            ),
            key=_fallback_rank,
        )
        if cand_pads:
            vpad = cand_pads[0]
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_obs_{vpad.refdes}_{vpad.pin}",
                    label=f"{vpad.refdes}.{vpad.pin} 观测点",
                    kind="digital_ref",
                    layer=pad_copper_layer(vpad, layer_names),
                    x_mm=float(vpad.x_mm),
                    y_mm=float(vpad.y_mm),
                    refdes=vpad.refdes,
                    pin=vpad.pin,
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=25.0,
                    confidence=0.65,
                    reason="默认选取独立 GND 焊盘作为跨端耦合观测点。",
                )
            )
        else:
            dom_layer = max(layer_summaries, key=lambda s: float(s["copper_area_mm2"]))["layer"]
            victims.append(
                NoiseVictimSpec(
                    port_id="vic_obs_mid",
                    label="铜皮中段地弹观测点",
                    kind="digital_ref",
                    layer=dom_layer,
                    x_mm=float(0.5 * (primary_agg.x_mm + ax)),
                    y_mm=float(
                        min(
                            gnd_bb[3] - 0.1 * max(gnd_bb[3] - gnd_bb[1], 1.0),
                            max(
                                gnd_bb[1] + 0.1 * max(gnd_bb[3] - gnd_bb[1], 1.0),
                                0.5 * (primary_agg.y_mm + ay) + 0.15 * (gnd_bb[3] - gnd_bb[1]),
                            ),
                        )
                    ),
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=25.0,
                    confidence=0.55,
                    reason="在主地铜层自动布置空间观测探针。",
                )
            )

    victims = victims[: max(1, max_victims)]
    if not any(v.enabled for v in victims):
        victims[0].enabled = True

    if len(gnd_nets) > 1:
        bridge_notes = [
            f"{d['net']}({d['domain']}"
            + (f", 桥接 {'/'.join(d['bridge_refs'])}" if d["bridge_refs"] else ", 未检出桥接")
            + ")"
            for d in split_ground_domains
            if not d["is_primary"]
        ]
        notes.append(
            f"检测到分地网络：{', '.join(bridge_notes)}，当前以主地 {primary_gnd} 为核心求解。"
        )
    if not decaps:
        notes.append("未识别到跨接电源与地的去耦电容 (C*)，将仅使用层间平面分布电容建模高频腔体。")
    if not gnd_vias and len(copper_layers) > 1:
        notes.append("主地网络未检测到层间缝合地过孔，各铜层高频仅靠层间分布电容耦合。")

    return GndNoiseIdentification(
        board_name=board.name,
        primary_gnd_net=primary_gnd,
        gnd_nets=gnd_nets,
        gnd_copper_layers=layer_summaries,
        reference_anchor=ref_anchor,
        aggressors=aggressors,
        victims=victims,
        decaps=decaps,
        gnd_pads_catalog=gnd_pads_catalog,
        gnd_via_count=len(gnd_vias),
        notes=notes,
        split_ground_domains=split_ground_domains,
    )


class GndPortCache:
    """Owned by a single inspected board. Preview needn't wait for mounting extraction."""

    def __init__(self):
        self._lock = threading.Lock()
        self._mount_lock = threading.Lock()
        self._key = self._requested = self._base = self._complete = None
        self._pairs = []

    def identify(
        self,
        board,
        *,
        gnd_net,
        intent,
        pinout=None,
        default_board_thickness_mm=1.6,
        preview=False,
        extract_mountings_fn: Any = None,
    ):
        key = (id(board), repr(intent), repr(pinout), default_board_thickness_mm)
        with self._lock:
            if key != self._key or gnd_net not in (self._requested, self._base.primary_gnd_net):
                pairs = []
                base = auto_identify_gnd_noise_setup(
                    board,
                    gnd_net=gnd_net,
                    intent=intent,
                    pinout=pinout,
                    default_board_thickness_mm=default_board_thickness_mm,
                    deferred_pairs=pairs,
                    extract_mountings_fn=extract_mountings_fn,
                )
                self._key, self._requested = key, gnd_net
                self._base, self._pairs, self._complete = base, pairs, None
            base, pairs = self._base, self._pairs
            if preview or not pairs:
                out = deepcopy(self._complete or base)
                if preview:
                    out._ui_preview = True
                return out
        # Never publish an incomplete or cancelled extraction. The solver can
        # mutate its own copy of ports without affecting another sweep.
        with self._mount_lock:
            with self._lock:
                if self._base is base and self._complete:
                    return deepcopy(self._complete)
            caps = _mount_decaps(
                board,
                default_board_thickness_mm,
                base.decaps,
                pairs,
                extract_mountings_fn=extract_mountings_fn,
            )
            result = replace(base, decaps=caps)
            with self._lock:
                if self._base is base:
                    self._complete = result
            return deepcopy(result)

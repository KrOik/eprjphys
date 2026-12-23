"""2.5D copper GND return-current, plane-resonance, and noise-coupling solver (DC ~ 300 MHz).

Models multi-layer copper GND planes, traces, antipad cutouts, vertical stitching vias,
inter-layer dielectric capacitance (with loss tangent), decoupling capacitor RLC loops,
and adjacent signal-trace mutual-inductance return attraction in the frequency domain:

- Parallel edge stacks use the inverse of the finite-slab internal impedance plus
  the adjacent-gap partial inductance matrix. Opposing sheet currents enclose each gap
  once. Unpaired edges retain the local return-height estimate. At DC the model
  reduces to the copper graph of :func:`eprjphys.solvers.dc_ir_25d.solve_dc_ir_from_board`.
- Vertical stitching vias: skin-corrected barrel resistance + Goldfarb-Pucel partial
  inductance ``Z_via(f) = R_via(f) + j * omega * L_via``.
- Inter-layer dielectric & decoupling loops (DC ~ 300 MHz): distributed parallel-plate
  capacitance ``Y_c(f) = omega * C_cell * (tan_delta + j)`` and auto-detected ``C*``
  decoupling branches ``Y_cap(f) = 1 / (ESR + j * omega * ESL + 1 / (j * omega * C))``
  bridging a specific supply to GND, including the estimated mounting loop.

Provides deterministic auto-identification of noise aggressors, sensitive victims, and
decoupling capacitors; multi-aggressor frequency sweeps (residual-controlled Krylov projection);
periodic phase-preserving bounce synthesis, independent local image-port trials,
slew-rate sweeps and 2D frequency-cursor field snapshots.
"""

from __future__ import annotations

import base64
import math
import re
import threading
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix
from scipy.sparse.linalg import LinearOperator, gmres
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.intent import (
    PowerIntent,
    draft_power_intent_from_board,
    is_ground_net_name,
    is_power_net_name,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    is_config_or_control_net,
    is_ground_like_net,
    is_switching_power_node_name,
    is_unassigned_net_name,
    require_assigned_net,
)
from eprjphys.core.ota_registry import get_ota_compiled
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.pinout import ProjectPinNetlist, natural_sort_key
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.topology_parts import is_mechanical_part
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.analytical import copper_resistivity, via_barrel_resistance_ohm
from eprjphys.solvers.dc_ir_core import (
    _pad_copper_layer,
    _to_polygon_geom,
    build_board_layer_specs,
)
from eprjphys.solvers.decap_mounting import extract_mountings
from eprjphys.solvers.decap_ports import DecapPorts, contacts
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    LayerCopperSpec,
    _board_layer_z_positions_mm,
    _CachedViaMeta,
)
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor, shared_complex_rows, sweep_threads
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.return_crossing import ImageNetwork, solve_image_ports
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    _is_ground_net,
    scan_return_geometry,
)
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern, ScaledLU, peak_samples
from eprjphys.solvers.return_planes import EPS_0 as EPS_0
from eprjphys.solvers.return_planes import MU_0, PlaneStack, SheetCoupling, build_planes, is_power
from eprjphys.solvers.return_waveform import bounce_sweep, reconstruct_bounce
from eprjphys.solvers.worker_runner import current_cancel

DEFAULT_ER: float = 4.4
DEFAULT_TAN_DELTA: float = 0.02
DEFAULT_CAVITY_H_MM: float = 0.25
DEFAULT_MAX_AC_CELLS: int = 30_000
MAX_SNAPSHOT_DIM: int = 128

AggressorKind = Literal["switching_power", "high_speed_io", "transient_load", "custom"]
VictimKind = Literal["analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom"]
WaveformMode = Literal["trapezoid", "unit_ac", "single_tone"]
ConfidenceLevel = Literal["high", "medium", "low"]
WaveformSource = Literal["heuristic_default", "intent", "user"]

_ANALOG_HINT_RE = re.compile(
    r"(?:ADC|DAC|VREF|AREF|AIN\d*|AOUT\d*|OPAMP|OPA|INA|AMP|LNA|MIC|AUDIO|SPK|LINE_?IN|"
    r"HP_[LR]|LOUT|LPA|CODEC|SENSE|SNS|THERM|NTC|RTD|AGND|AVCC|AVDD|VSSA|VDDA|COMP|SENSOR|IMU|AFE)",
    re.I,
)
_CLOCK_PLL_RE = re.compile(
    r"(?:XTAL|OSC|PLL|CLK_?IN|HSE|LSE|TCXO|VCXO|MCO|REFCLK|SYNTH|VCO)",
    re.I,
)
_CONNECTOR_REF_RE = re.compile(
    r"^(?:J|CN|CON|P|USB|FPC|HDR|X|CARD|TF|AUDIO|JK|RF|LCD|IPSLCD|ANT)(?:\d+|\?)",
    re.I,
)
_TESTPOINT_REF_RE = re.compile(r"^(?:TP|TEST|PROBE|MP)(?:\d+|\?|$)", re.I)
_TESTPOINT_DESC_RE = re.compile(r"TEST[_\- ]?POINT|测试点|探针点|\bTP\d+\b", re.I)
_RESISTOR_REF_RE = re.compile(r"^R(?:N|P|A)?(?:\d+|\?|$)", re.I)
_POWER_INDUCTOR_REF_RE = re.compile(r"^L(?:\d+|\?|$)", re.I)
_FERRITE_BEAD_REF_RE = re.compile(r"^(?:FB|BL|BEAD)(?:\d+|\?|$)", re.I)
_TACTILE_SWITCH_REF_RE = re.compile(r"^(?:SW|KEY|BTN|K|S)(?:\d+|\?|$)", re.I)
_LED_REF_RE = re.compile(r"^(?:LED|DS)(?:\d+|\?|$)", re.I)
_INDUCTOR_REF_RE = re.compile(r"^(?:L|FB|BL)(?:\d+|\?)", re.I)
_MOSFET_REF_RE = re.compile(r"^(?:Q|M)(?:\d+|\?)", re.I)
_IC_REF_RE = re.compile(r"^(?:U|IC|VR|REG)(?:\d+|\?)", re.I)
_LDO_REF_RE = re.compile(r"^LDO(?:\d+|\?|$)", re.I)
_LDO_HINT_RE = re.compile(
    r"(?:(?:^|[^A-Z0-9])LDO(?:$|[^A-Z0-9]|\d)|AMS1117|LM1117|TLV1117|NCP1117|AZ1117|XC6206|ME6211|"
    r"RT9013|RT9193|AP2112|AP73\d{2}|MIC52\d{2}|LP2985|LP5907|TLV7\d{2}|TPS7\d{2,4}|HT73\d{2}|78M?05|78L05)",
    re.I,
)
_SWITCHER_PART_HINT_RE = re.compile(
    r"(?:(?:^|[^A-Z0-9])(?:BUCK|BOOST|SWITCHER)(?:$|[^A-Z0-9]|\d)|DC[-_/]?DC|TPS5\d+|TPS6\d+|"
    r"LM2596|LM2576|LM267\d|MP1\d{3}|MP2\d{3}|SY8\d{3}|JW5\d{3}|MT2492|TLV62\d+|AOZ\d+|XL1509|XL40\d+|ETA\d+|SCT2\d+)",
    re.I,
)
_XTAL_REF_RE = re.compile(r"^(?:Y|X)(?:\d+|\?)", re.I)
_CAP_REF_RE = re.compile(r"^C(?:X)?(?:\d+|\?)", re.I)
_NET_TIE_REF_RE = re.compile(r"^(?:NT|JP|R)(?:\d+|\?)", re.I)
_JUMPER_FUSE_REF_RE = re.compile(r"^(?:NT|JP|F|PTC)(?:\d+|\?|$)", re.I)
_RES_VALUE_RE = re.compile(
    r"^\s*(?:"
    r"(\d+(?:\.\d+)?)\s*(m|k|meg|M)?\s*(?:r|R|Ω|ω|ohm|ohms)?|"
    r"(\d+)\s*(r|R|k|K|m|M)\s*(\d+)"
    r")\s*$"
)
_MECHANICAL_REF_RE = re.compile(
    r"^(?:H|MH|FID|PAD|SH|SHIELD|MECH|MTG)(?:\d+|\?|$)|铜柱|安装孔|螺柱|STANDOFF|MOUNT|FIDUCIAL|M\d+\*",
    re.I,
)
_MECHANICAL_DESC_RE = re.compile(
    r"铜柱|安装孔|螺柱|STANDOFF|MOUNT(?:ING)?[_\- ]?HOLE|FIDUCIAL|M\d+\*\d+",
    re.I,
)


def _is_mechanical_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for mounting holes, standoffs, fiducials, or mechanical pads."""
    desc = (
        " ".join(
            str(getattr(comp, attr, "") or "")
            for attr in ("value", "footprint", "footprint_name", "part_class")
        )
        if comp is not None
        else ""
    )
    if is_mechanical_part(ref, desc):
        return True
    if _MECHANICAL_REF_RE.search(ref.strip()):
        return True
    return bool(desc and _MECHANICAL_DESC_RE.search(desc))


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
    ref: str, comp: Component | None = None, ldo_refs: set[str] | None = None
) -> bool:
    """Return True for linear regulators (LDOs) which do not inject high-di/dt inductor ripple."""
    if ldo_refs and ref in ldo_refs:
        return True
    if _LDO_REF_RE.match(ref.strip()):
        return True
    if comp is None:
        return False
    desc = " ".join(
        str(getattr(comp, attr, "") or "")
        for attr in ("value", "footprint", "footprint_name", "part_class")
    )
    return bool(desc and _LDO_HINT_RE.search(desc))


def _is_dc_supply_rail_net(
    board: BoardGeometry,
    net: str | None,
    intent: PowerIntent | None = None,
) -> bool:
    """Return True if *net* is a genuine DC supply rail (excluding control & switching nodes)."""
    if (
        not net
        or is_unassigned_net_name(net)
        or is_ground_like_net(net)
        or is_ground_net_name(net)
        or is_config_or_control_net(net)
        or is_switching_power_node_name(net)
    ):
        return False
    return bool(
        is_power(board, net)
        or is_power_net_name(net)
        or (intent is not None and intent.get_rail(net) is not None)
    )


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

_CAP_VALUE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)?\s*f?\b|(\d+)\s*(p|n|u|µ|μ)\s*(\d+)",
    re.I,
)
_PACKAGE_RL_DEFAULTS: tuple[tuple[re.Pattern[str], float, float, float], ...] = (
    # (pattern, default_esl_nh, default_esr_ohm, fallback_cap_f)
    (re.compile(r"0201", re.I), 0.35, 0.06, 100.0e-9),
    (re.compile(r"0402", re.I), 0.50, 0.035, 100.0e-9),
    (re.compile(r"0603", re.I), 0.75, 0.025, 100.0e-9),
    (re.compile(r"0805", re.I), 1.05, 0.020, 1.0e-6),
    (re.compile(r"1206|1210", re.I), 1.45, 0.015, 10.0e-6),
    (re.compile(r"EIA|TANT|ELEC|ALUM|CAP_?D|SMD_?C", re.I), 2.50, 0.080, 22.0e-6),
)


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DecapElement:
    """Auto-detected or custom decoupling capacitor bridging power cavity to GND."""

    refdes: str
    power_net: str
    gnd_net: str
    layer: str
    x_mm: float
    y_mm: float
    capacitance_f: float
    esl_h: float
    esr_ohm: float
    value_text: str = ""
    footprint: str = ""
    mounting_esl_h: float = 0.0
    mounting_area_mm2: float = 0.0
    power_contact: tuple[str, float, float] | None = None
    ground_contact: tuple[str, float, float] | None = None
    derating: dict | None = field(default=None, hash=False)
    mounting: dict | None = field(default=None, hash=False)

    @property
    def srf_hz(self) -> float:
        if self.capacitance_f <= 0.0 or self.esl_h <= 0.0:
            return 0.0
        return 1.0 / (2.0 * math.pi * math.sqrt(self.esl_h * self.capacitance_f))

    def to_dict(self) -> dict[str, Any]:
        return {
            "refdes": self.refdes,
            "power_net": self.power_net,
            "gnd_net": self.gnd_net,
            "layer": self.layer,
            "x_mm": round(self.x_mm, 3),
            "y_mm": round(self.y_mm, 3),
            "capacitance_nf": round(self.capacitance_f * 1.0e9, 4),
            "esl_nh": round(self.esl_h * 1.0e9, 6),
            "derating": self.derating,
            "package_esl_nh": round((self.esl_h - self.mounting_esl_h) * 1e9, 6),
            "mounting_esl_nh": round(self.mounting_esl_h * 1e9, 6),
            "mounting": self.mounting,
            "mounting_area_mm2": round(self.mounting_area_mm2, 6),
            "power_contact": self.power_contact,
            "ground_contact": self.ground_contact,
            "esr_mohm": round(self.esr_ohm * 1.0e3, 2),
            "srf_mhz": round(self.srf_hz * 1.0e-6, 3),
            "value": self.value_text,
            "footprint": self.footprint,
        }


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
    reason: str = ""
    trace_path_mm: tuple[tuple[float, float], ...] = ()
    trace_layer: str = ""

    def resolved_confidence_level(self) -> ConfidenceLevel:
        if self.confidence_level in ("high", "medium", "low"):
            return self.confidence_level
        return _confidence_level_from_score(self.confidence)

    def to_agg_meta(self) -> dict[str, Any]:
        return {
            "confidence_level": self.resolved_confidence_level(),
            "waveform_assumed": bool(self.waveform_assumed),
            "waveform_source": self.waveform_source,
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
    notes: list[str] = field(default_factory=list)
    _ui_preview: bool = field(default=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        agg_dicts = [
            {**a.to_dict(), **a.to_agg_meta()} if self._ui_preview else a.to_dict()
            for a in self.aggressors
        ]
        return {
            "board_name": self.board_name,
            "primary_gnd_net": self.primary_gnd_net,
            "gnd_nets": list(self.gnd_nets),
            "gnd_copper_layers": list(self.gnd_copper_layers),
            "reference_anchor": dict(self.reference_anchor),
            "aggressors": agg_dicts,
            "aggressor_meta": {a.port_id: a.to_agg_meta() for a in self.aggressors},
            "victims": [v.to_dict() for v in self.victims],
            "decaps": [d.to_dict() for d in self.decaps],
            "gnd_pads_catalog": list(self.gnd_pads_catalog),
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


@dataclass(slots=True)
class GndReturnScanResult:
    """Complete 2.5D GND return-path frequency, noise, and spatial scan payload."""

    board_name: str
    gnd_net: str
    layer_names: tuple[str, ...]
    dx_mm: float
    dy_mm: float
    active_gnd_cells: int
    active_cavity_cells: int
    frequencies_hz: list[float]
    aggressors: list[NoiseAggressorSpec]
    victims: list[NoiseVictimSpec]
    decaps: list[DecapElement]
    reference_anchor: dict[str, Any]
    summary: dict[str, Any]
    markers: dict[str, Any]
    layer_share_curves: dict[str, Any]
    impedance_component_curves: dict[str, Any]
    transfer_z_curves: dict[str, Any]
    noise_curves: dict[str, Any]
    tr_sweep_curves: dict[str, Any]
    spatial_profile_curves: dict[str, Any]
    coupling_matrix: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    field_snapshots: dict[str, Any]
    time_domain: dict[str, Any] = field(default_factory=dict)
    local_returns: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "board_name": self.board_name,
            "gnd_net": self.gnd_net,
            "layer_names": list(self.layer_names),
            "grid": {
                "dx_mm": round(self.dx_mm, 4),
                "dy_mm": round(self.dy_mm, 4),
                "active_gnd_cells": int(self.active_gnd_cells),
                "active_cavity_cells": int(self.active_cavity_cells),
            },
            "frequencies_hz": list(self.frequencies_hz),
            "aggressors": [a.to_dict() for a in self.aggressors],
            "aggressor_meta": {a.port_id: a.to_agg_meta() for a in self.aggressors},
            "victims": [v.to_dict() for v in self.victims],
            "decaps": [d.to_dict() for d in self.decaps],
            "reference_anchor": dict(self.reference_anchor),
            "summary": dict(self.summary),
            "markers": dict(self.markers),
            "curves": {
                "layer_share": self.layer_share_curves,
                "impedance_components": self.impedance_component_curves,
                "transfer_z": self.transfer_z_curves,
                "noise_spectrum": self.noise_curves,
                "tr_sweep": self.tr_sweep_curves,
                "spatial_profile": self.spatial_profile_curves,
            },
            "coupling_matrix": list(self.coupling_matrix),
            "findings": list(self.findings),
            "field_snapshots": self.field_snapshots,
            "time_domain": self.time_domain,
            "local_returns": self.local_returns,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Analytic physics primitives (verified against closed-form formulas)
# ---------------------------------------------------------------------------


def skin_depth_m(freq_hz: float, temp_c: float = 25.0) -> float:
    """Copper electromagnetic skin depth (m) at *freq_hz* and *temp_c*."""
    if freq_hz <= 0.0:
        return math.inf
    rho = copper_resistivity(temp_c)
    return math.sqrt(rho / (math.pi * freq_hz * MU_0))


def sheet_impedance_ohm_per_sq(
    freq_hz: float,
    thickness_m: float,
    h_eff_m: float,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> complex:
    """Complex sheet impedance (Ohm/sq) for a copper plane of thickness *thickness_m*.

    Uses the exact 1D finite-slab skin-effect surface impedance:
    ``Z_int(f) = (rho / t) * ((1 + j) u / tanh((1 + j) u))`` with ``u = t / delta(f)``,
    plus parallel-plate external cavity inductance ``j * omega * mu_0 * h_eff_m``.
    At ``freq_hz == 0`` this equals ``rho / t + 0j`` identically.
    """
    t = max(float(thickness_m), 1.0e-7)
    rho = copper_resistivity(temp_c)
    r_dc = rho / t
    if freq_hz <= 0.0:
        return complex(r_dc, 0.0)

    omega = 2.0 * math.pi * freq_hz
    if include_skin_effect:
        delta = math.sqrt(rho / (math.pi * freq_hz * MU_0))
        u = t / max(delta, 1.0e-12)
        if u < 1.0e-4:
            z_int = complex(r_dc, omega * MU_0 * t / 3.0)
        elif u > 25.0:
            r_s = rho / delta
            z_int = complex(r_s, r_s)
        else:
            gamma_t = complex(u, u)
            z_int = r_dc * (gamma_t / np.tanh(gamma_t))
        if not include_inductance:
            z_int = complex(z_int.real, 0.0)
    else:
        z_int = complex(r_dc, 0.0)

    l_ext = MU_0 * max(float(h_eff_m), 0.0) if include_inductance else 0.0
    return complex(z_int.real, z_int.imag + omega * l_ext)


def via_partial_inductance_h(drill_mm: float, barrel_length_m: float) -> float:
    """Goldfarb-Pucel cylindrical via barrel partial inductance (H)."""
    r_m = max(mm_to_m(max(drill_mm, 0.05)) * 0.5, 1.0e-5)
    h_m = max(float(barrel_length_m), 1.0e-5)
    hyp = math.hypot(r_m, h_m)
    val = (MU_0 / (2.0 * math.pi)) * (h_m * math.log((h_m + hyp) / r_m) + 1.5 * (r_m - hyp))
    return max(val, 1.0e-12)


def via_impedance_ohm(
    freq_hz: float,
    drill_mm: float,
    barrel_length_m: float,
    plating_m: float = 20.0e-6,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> complex:
    """Complex via segment impedance ``R_via(f) + j * omega * L_via``."""
    r_dc = via_barrel_resistance_ohm(
        drill_diam_m=mm_to_m(max(drill_mm, 0.05)),
        plating_thickness_m=max(plating_m, 1.0e-6),
        barrel_length_m=max(barrel_length_m, 1.0e-5),
        temp_c=temp_c,
    )
    if freq_hz <= 0.0:
        return complex(r_dc, 0.0)

    r_ac = r_dc
    if include_skin_effect:
        delta = skin_depth_m(freq_hz, temp_c=temp_c)
        u = max(plating_m, 1.0e-6) / max(delta, 1.0e-12)
        if u > 25.0:
            r_ac = r_dc * u
        elif u >= 1.0e-3:
            gamma_t = complex(u, u)
            r_ac = r_dc * float(np.real(gamma_t / np.tanh(gamma_t)))

    x_l = 0.0
    if include_inductance:
        l_via = via_partial_inductance_h(drill_mm, barrel_length_m)
        x_l = 2.0 * math.pi * freq_hz * l_via
    return complex(r_ac, x_l)


def decap_admittance_s(decap: DecapElement, freq_hz: float) -> complex:
    """Series RLC admittance ``1 / (ESR + j*omega*ESL + 1/(j*omega*C))`` of a decoupling cap."""
    if freq_hz <= 0.0 or decap.capacitance_f <= 0.0:
        return 0.0j
    omega = 2.0 * math.pi * freq_hz
    z = complex(
        max(decap.esr_ohm, 1.0e-4),
        omega * max(decap.esl_h, 0.0) - 1.0 / (omega * decap.capacitance_f),
    )
    return 1.0 / z


def noise_spectrum_current_a(aggressor: NoiseAggressorSpec, freq_hz: float) -> float:
    """Analytical spectral current amplitude envelope (A) injected by *aggressor* at *freq_hz*.

    - ``unit_ac``: flat ``current_peak_a`` (default 1.0 A) for direct transfer-Z probing.
    - ``single_tone``: narrow Lorentzian peak centered at ``fundamental_hz``.
    - ``trapezoid``: smooth doubly-asymptotic trapezoidal switching pulse envelope
      ``I_env(f) = 2 * I_peak * D / (sqrt(1 + (f / f_1)^2) * sqrt(1 + (f / f_2)^2))``
      with corners ``f_1 = 1 / (pi * tau)`` and ``f_2 = 1 / (pi * t_r)``,
      representing the classic -20 dB/dec then -40 dB/dec EMI/PI spectral bound.
    """
    amp = max(float(aggressor.current_peak_a), 0.0)
    if amp <= 0.0:
        return 0.0
    if aggressor.waveform == "unit_ac":
        return amp
    if freq_hz <= 0.0:
        if aggressor.waveform == "single_tone":
            return 0.0
        return amp * max(0.05, min(0.95, float(aggressor.duty_cycle)))

    f0 = max(float(aggressor.fundamental_hz), 1.0e3)
    if aggressor.waveform == "single_tone":
        rel = (freq_hz - f0) / max(0.08 * f0, 1.0e3)
        return amp / math.sqrt(1.0 + rel * rel)

    duty = max(0.05, min(0.95, float(aggressor.duty_cycle)))
    tau = duty / f0
    t_r = max(float(aggressor.rise_time_ns), 0.05) * 1.0e-9
    f1 = 1.0 / (math.pi * max(tau, 1.0e-12))
    f2 = 1.0 / (math.pi * max(t_r, 1.0e-12))
    # DC/low-frequency plateau transitions cleanly at f1 (-20 dB/dec) and f2 (-40 dB/dec).
    low_freq_scale = min(1.0, freq_hz / (0.25 * f0)) if freq_hz < 0.25 * f0 else 1.0
    env = (
        2.0
        * amp
        * duty
        / (math.sqrt(1.0 + (freq_hz / f1) ** 2) * math.sqrt(1.0 + (freq_hz / f2) ** 2))
    )
    return max(env * (0.35 + 0.65 * low_freq_scale), 0.0)


# ---------------------------------------------------------------------------
# Capacitance / stackup / auto-identification helpers
# ---------------------------------------------------------------------------


def parse_capacitance_farads(value_text: str, footprint: str = "") -> tuple[float, float, float]:
    """Parse ``(C_f, ESL_h, ESR_ohm)`` from component value string and footprint."""
    esl_nh, esr_ohm, fallback_c = 0.8, 0.025, 100.0e-9
    fp_text = footprint or ""
    ota_pkg_rl = get_ota_compiled("passive_models").get("gnd_package_rl", ())
    for pat, p_esl, p_esr, p_c in (*ota_pkg_rl, *_PACKAGE_RL_DEFAULTS):
        if pat.search(fp_text):
            esl_nh, esr_ohm, fallback_c = p_esl, p_esr, p_c
            break

    text = (value_text or "").strip()
    if text:
        m = _CAP_VALUE_RE.search(text)
        if m:
            unit_scale = {
                "p": 1.0e-12,
                "n": 1.0e-9,
                "u": 1.0e-6,
                "µ": 1.0e-6,
                "μ": 1.0e-6,
                "m": 1.0e-3,
            }
            if m.group(1) is not None:
                num = float(m.group(1))
                prefix = (m.group(2) or "").lower()
                if prefix in unit_scale:
                    c_val = num * unit_scale[prefix]
                elif "f" in text.lower():
                    c_val = num
                else:
                    c_val = fallback_c
            else:
                whole = m.group(3) or "0"
                prefix = (m.group(4) or "n").lower()
                frac = m.group(5) or "0"
                c_val = float(f"{whole}.{frac}") * unit_scale.get(prefix, 1.0e-9)
            if 1.0e-13 <= c_val <= 1.0:
                # Adjust typical ESR slightly by capacitance class (ceramic vs bulk).
                if c_val <= 10.0e-9:
                    esr_ohm = max(esr_ohm, 0.04)
                elif c_val >= 10.0e-6:
                    esr_ohm = min(max(esr_ohm, 0.015), 0.12)
                return c_val, esl_nh * 1.0e-9, esr_ohm

    return fallback_c, esl_nh * 1.0e-9, esr_ohm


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
            if g and g in copper_nets:
                found.add(g)
    for n, info in board.nets.items():
        if info.is_ground and n in copper_nets:
            found.add(n)
    for n in copper_nets:
        if is_ground_net_name(n):
            found.add(n)

    def _rank(name: str) -> tuple[int, int, int, str]:
        exact = 0 if name.strip().upper() == "GND" else 1
        poly_cnt = sum(1 for p in board.polygons if p.net == name)
        pad_cnt = sum(1 for p in board.pads if p.net == name)
        return (exact, -poly_cnt, -pad_cnt, name)

    return sorted((n for n in found if not is_unassigned_net_name(n)), key=_rank)


def _dielectric_between_layers(
    board: BoardGeometry,
    layer_a: str,
    layer_b: str,
    z_map_mm: Mapping[str, float],
) -> tuple[float, float, float]:
    """Return ``(thickness_m, er, tan_delta)`` between two copper layers."""
    ordered = board.ordered_stackup()
    idx_a = next((i for i, ly in enumerate(ordered) if ly.name == layer_a), None)
    idx_b = next((i for i, ly in enumerate(ordered) if ly.name == layer_b), None)
    if idx_a is not None and idx_b is not None and idx_a != idx_b:
        lo, hi = (idx_a, idx_b) if idx_a < idx_b else (idx_b, idx_a)
        diels = [ly for ly in ordered[lo + 1 : hi] if ly.kind != "copper" and ly.thickness_m > 0.0]
        if diels:
            tot_t = sum(d.thickness_m for d in diels)
            # Series capacitance effective permittivity: tot_t / sum(t_i / er_i).
            inv_er = sum(d.thickness_m / (d.permittivity or DEFAULT_ER) for d in diels)
            eff_er = tot_t / max(inv_er, 1.0e-12)
            eff_td = sum(
                d.thickness_m
                / (d.permittivity or DEFAULT_ER)
                * (DEFAULT_TAN_DELTA if d.loss_tangent is None else d.loss_tangent)
                for d in diels
            ) / max(inv_er, 1.0e-12)
            return tot_t, eff_er, eff_td

    dz_mm = abs(z_map_mm.get(layer_a, 0.0) - z_map_mm.get(layer_b, 0.0))
    t_m = mm_to_m(dz_mm) if dz_mm > 0.01 else mm_to_m(DEFAULT_CAVITY_H_MM)
    return max(t_m, 2.5e-5), DEFAULT_ER, DEFAULT_TAN_DELTA


def _layer_effective_return_heights_m(
    board: BoardGeometry,
    copper_layers: Sequence[StackupLayer],
    z_map_mm: Mapping[str, float],
) -> dict[str, float]:
    """Estimate per-layer effective sheet-inductance height ``h_eff`` (m).

    Inner planes closest to adjacent signal/power cavities have smaller ``h_eff`` (lower
    sheet inductance), whereas outer layers over thick cores have larger ``h_eff``.
    """
    names = [ly.name for ly in copper_layers]
    heights: dict[str, float] = {}
    for i, name in enumerate(names):
        neighbor_dists: list[float] = []
        if i - 1 >= 0:
            t_m, _, _ = _dielectric_between_layers(board, name, names[i - 1], z_map_mm)
            neighbor_dists.append(t_m)
        if i + 1 < len(names):
            t_m, _, _ = _dielectric_between_layers(board, name, names[i + 1], z_map_mm)
            neighbor_dists.append(t_m)
        if not neighbor_dists:
            heights[name] = mm_to_m(0.8)
        elif len(neighbor_dists) == 1:
            heights[name] = max(neighbor_dists[0], 5.0e-5)
        else:
            # Parallel upper/lower cavities reduce effective sheet inductance.
            h_par = 1.0 / (
                1.0 / max(neighbor_dists[0], 5.0e-5) + 1.0 / max(neighbor_dists[1], 5.0e-5)
            )
            heights[name] = max(h_par, 3.5e-5)
    return heights


def _collect_trace_polyline(
    traces: Sequence[TraceSegment],
    net: str,
    anchor_xy: tuple[float, float],
    max_segments: int = 24,
) -> tuple[str, tuple[tuple[float, float], ...]]:
    """Extract an ordered polyline for *net* starting closest to *anchor_xy*."""
    segs = [t for t in traces if t.net == net]
    if not segs:
        return "", ()
    # Pick the dominant layer carrying the longest trace length for this net.
    len_by_layer: dict[str, float] = {}
    for s in segs:
        d = math.hypot(s.end_mm[0] - s.start_mm[0], s.end_mm[1] - s.start_mm[1])
        len_by_layer[s.layer] = len_by_layer.get(s.layer, 0.0) + d
    best_layer = max(len_by_layer.items(), key=lambda kv: (kv[1], kv[0]))[0]
    layer_segs = [s for s in segs if s.layer == best_layer]
    if not layer_segs:
        return "", ()

    # Greedy chain starting from endpoint closest to anchor_xy.
    def _seg_dist(s: TraceSegment) -> float:
        d0 = math.hypot(s.start_mm[0] - anchor_xy[0], s.start_mm[1] - anchor_xy[1])
        d1 = math.hypot(s.end_mm[0] - anchor_xy[0], s.end_mm[1] - anchor_xy[1])
        return min(d0, d1)

    remaining = list(layer_segs)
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
        best_dist = 0.6  # connect within 0.6 mm tolerance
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
        pts.append(nxt.start_mm if flip else nxt.end_mm)

    return best_layer, tuple((float(p[0]), float(p[1])) for p in pts)


def _auto_detect_decaps(
    board: BoardGeometry,
    gnd_net: str,
    copper_layer_names: Sequence[str],
    default_board_thickness_mm: float = 1.6,
    intent: PowerIntent | None = None,
    deferred_pairs: list | None = None,
    *,
    power_nets: set[str] | None = None,
) -> list[DecapElement]:
    """Identify decoupling capacitors ``C*`` bridging a power net and *gnd_net*."""
    comp_map: dict[str, Component] = {c.refdes: c for c in board.components if c.refdes}
    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    pad_pairs = []
    decaps: list[DecapElement] = []
    if intent is not None:
        intent = intent.with_declared_loads()
    for ref in sorted(pads_by_ref, key=natural_sort_key):
        if _is_mechanical_component(ref, comp_map.get(ref)) or not _CAP_REF_RE.match(ref):
            continue
        ref_pads = pads_by_ref[ref]
        gnd_pads = [p for p in ref_pads if p.net == gnd_net]
        pwr_pads = [
            p
            for p in ref_pads
            if p.net and p.net != gnd_net and _is_dc_supply_rail_net(board, p.net, intent)
        ]
        if not gnd_pads or not pwr_pads:
            continue
        # Filter after resolving the original first power pad. A multi-pad
        # part must not silently change rails when a subset is requested.
        if power_nets is not None and pwr_pads[0].net not in power_nets:
            continue
        gpad = gnd_pads[0]
        comp = comp_map.get(ref)
        if comp and comp.dnp:
            continue
        val_txt = comp.value if comp is not None else ""
        fp_txt = (comp.footprint_name or comp.footprint) if comp is not None else ""
        c_f, esl_h, esr_ohm = parse_capacitance_farads(val_txt, fp_txt)
        derating = None
        if comp and intent:
            from eprjphys.core.capacitor_derating import resolve_capacitor_derating

            rail = intent.get_rail(pwr_pads[0].net)
            bias = (rail.nominal_voltage_v if rail else None) or 0.0
            model_spec = (intent.models or {}).get("capacitors", {}).get(ref)
            if isinstance(model_spec, dict):
                esl_h = float(model_spec.get("esl_h", esl_h))
                esr_ohm = float(model_spec.get("esr_ohm", esr_ohm))
            elif model_spec is not None:
                esl_h = float(getattr(model_spec, "esl_h", esl_h))
                esr_ohm = float(getattr(model_spec, "esr_ohm", esr_ohm))
            derating = resolve_capacitor_derating(
                comp,
                c_f,
                bias,
                temperature_c=intent.ambient_temp_c,
                model_spec=model_spec,
                c_at_bias=intent.c_at_bias.get(ref),
            )
            c_f = derating["effective_f"]
        pad_pairs.append((pwr_pads[0], gpad))
        decaps.append(
            DecapElement(
                refdes=ref,
                power_net=pwr_pads[0].net,
                gnd_net=gnd_net,
                layer=_pad_copper_layer(gpad, copper_layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                capacitance_f=c_f,
                esl_h=esl_h,
                derating=derating,
                esr_ohm=esr_ohm,
                value_text=val_txt,
                footprint=fp_txt,
            )
        )
    if not pad_pairs:
        return []
    if deferred_pairs is not None:
        deferred_pairs.extend(pad_pairs)
        return decaps
    return _mount_decaps(board, default_board_thickness_mm, decaps, pad_pairs)


def _mount_decaps(board, thickness, decaps, pad_pairs):
    z = _board_layer_z_positions_mm(board, thickness)
    tracker = current_progressive_tracker()
    if tracker:
        tracker.update_subprogress("mesh_ports", 0.0, f"提取 {len(pad_pairs)} 个去耦电容的安装路径")

    def progress(done, total):
        check_solver_cancelled()
        if tracker:
            tracker.update_subprogress(
                "mesh_ports", 0.5 * done / total, f"去耦电容安装路径 {done}/{total}"
            )

    return [
        replace(
            cap,
            esl_h=cap.esl_h + delta,
            mounting_esl_h=delta,
            mounting_area_mm2=area,
            power_contact=pc,
            ground_contact=gc,
            mounting=details,
        )
        for cap, (delta, area, pc, gc, details) in zip(
            decaps, extract_mountings(board, z, pad_pairs, progress=progress), strict=True
        )
    ]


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
) -> GndNoiseIdentification:
    """Deterministically identify copper GND topology, decaps, aggressors, and victims."""
    if gnd_net is not None:
        require_assigned_net(gnd_net)
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    layer_names = tuple(ly.name for ly in copper_layers)

    eff_intent = intent if intent is not None else draft_power_intent_from_board(board)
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
            g = _to_polygon_geom(p)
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

    decaps = _auto_detect_decaps(
        board, primary_gnd, layer_names, default_board_thickness_mm, eff_intent, deferred_pairs
    )
    comp_map: dict[str, Component] = {c.refdes: c for c in board.components if c.refdes}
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
                    "layer": _pad_copper_layer(pad, layer_names),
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
    ldo_intent_refs: set[str] = set()
    switcher_intent_refs: set[str] = set()
    load_steps_by_ref: dict[str, Any] = {}
    for reg in getattr(eff_intent, "regulators", ()) or ():
        r_kind = str(getattr(reg, "kind", "") or "").lower()
        if r_kind == "ldo":
            ldo_intent_refs.add(reg.refdes)
        elif r_kind == "switcher" and has_explicit_intent and getattr(reg, "confirmed", False):
            switcher_intent_refs.add(reg.refdes)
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

    ref_anchor_pad: Pad | None = None
    for sr in source_refs_ordered:
        if _CONNECTOR_REF_RE.match(sr) and sr in gnd_pads_by_ref:
            ref_anchor_pad = gnd_pads_by_ref[sr][0]
            break
    if ref_anchor_pad is None:
        for sr in source_refs_ordered:
            if sr in gnd_pads_by_ref:
                ref_anchor_pad = gnd_pads_by_ref[sr][0]
                break
    if ref_anchor_pad is None:
        conn_refs = [
            r for r in sorted(gnd_pads_by_ref, key=natural_sort_key) if _CONNECTOR_REF_RE.match(r)
        ]
        if conn_refs:
            ref_anchor_pad = gnd_pads_by_ref[conn_refs[0]][0]
    if ref_anchor_pad is None and gnd_pads_by_ref:
        first_ref = sorted(gnd_pads_by_ref, key=natural_sort_key)[0]
        ref_anchor_pad = gnd_pads_by_ref[first_ref][0]

    # Compute actual GND copper bounding box (independent of possibly offset board outline).
    gnd_xs: list[float] = []
    gnd_ys: list[float] = []
    for p in board.polygons:
        if p.net == primary_gnd:
            g = _to_polygon_geom(p)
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

    if ref_anchor_pad is not None:
        ref_anchor: dict[str, Any] = {
            "label": f"{ref_anchor_pad.refdes}.{ref_anchor_pad.pin} (0V 参考地)",
            "refdes": ref_anchor_pad.refdes,
            "pin": ref_anchor_pad.pin,
            "layer": _pad_copper_layer(ref_anchor_pad, layer_names),
            "x_mm": round(float(ref_anchor_pad.x_mm), 3),
            "y_mm": round(float(ref_anchor_pad.y_mm), 3),
        }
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
        c_str = f"{c.value} {c.part_class} {c.footprint}" if c is not None else ""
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
        if _is_mechanical_component(ref, comp) or _is_testpoint_component(ref, comp):
            return True
        if (
            _CAP_REF_RE.match(ref)
            or _TACTILE_SWITCH_REF_RE.match(ref)
            or _LED_REF_RE.match(ref)
            or _FERRITE_BEAD_REF_RE.match(ref)
            or _JUMPER_FUSE_REF_RE.match(ref)
        ):
            return True
        # Pull-up / pull-down / series damping / config resistors (e.g. R1 = 10 kOhm on
        # SELF_BOOT0) and general passive resistors are never active noise drivers.
        return bool(_RESISTOR_REF_RE.match(ref))

    # Map power inductors (L*) and their connected non-ground nets for topology verification.
    inductor_refs_by_net: dict[str, list[str]] = {}
    inductor_bridges_supply: set[str] = set()
    for l_ref in sorted(pads_by_ref, key=natural_sort_key):
        l_comp = comp_map.get(l_ref)
        if (
            not _POWER_INDUCTOR_REF_RE.match(l_ref)
            or (l_comp is not None and l_comp.dnp)
            or _is_mechanical_component(l_ref, l_comp)
        ):
            continue
        l_nets = [
            p.net
            for p in pads_by_ref[l_ref]
            if p.net and not is_unassigned_net_name(p.net) and p.net not in gnd_nets
        ]
        has_supply_side = any(_is_dc_supply_rail_net(board, n, eff_intent) for n in l_nets)
        for n in sorted(set(l_nets)):
            inductor_refs_by_net.setdefault(n, []).append(l_ref)
            if (
                has_supply_side
                and not _is_dc_supply_rail_net(board, n, eff_intent)
                and not is_config_or_control_net(n)
            ):
                inductor_bridges_supply.add(n)

    # 1. Switching power aggressors (verified SW/LX/PH + power inductor + switching IC/FET).
    low_conf_sw_candidates: list[NoiseAggressorSpec] = []
    for ref in sorted(pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            _is_excluded_passive_or_probe(ref)
            or _CONNECTOR_REF_RE.match(ref)
            or _XTAL_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_ldo_component(ref, comp, ldo_intent_refs)
        ):
            continue
        is_active_sw_candidate_part = bool(_MOSFET_REF_RE.match(ref) or _IC_REF_RE.match(ref))
        if not is_active_sw_candidate_part and ref not in switcher_intent_refs:
            continue
        rpads = pads_by_ref[ref]
        ref_nets = [p.net for p in rpads if p.net and not is_unassigned_net_name(p.net)]
        sw_named_nets = [n for n in ref_nets if is_switching_power_node_name(n)]
        inductor_phase_nets = [
            n
            for n in ref_nets
            if n in inductor_bridges_supply and not is_config_or_control_net(n)
        ]
        meta = _component_meta_text(ref)
        has_switcher_part_hint = bool(
            ref in switcher_intent_refs or _SWITCHER_PART_HINT_RE.search(meta)
        )
        # Pinout pin names (e.g. pin named SW / LX / PH on an auto-named $1N... net with L*).
        has_sw_pin_name = any(
            is_switching_power_node_name(tok)
            for entry in pin_names_by_ref.get(ref, ())
            for tok in entry.split()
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
                    or bool(_MOSFET_REF_RE.match(ref))
                )
            )
            or (n in sw_named_nets and (has_switcher_part_hint or ref in switcher_intent_refs))
        ]
        is_verified_switcher = bool(verified_phase_nets) or ref in switcher_intent_refs
        is_unverified_sw_name_only = bool(sw_named_nets) and not is_verified_switcher
        if not is_verified_switcher and not is_unverified_sw_name_only:
            continue

        gpad = _best_gnd_pad(ref)
        if gpad is None:
            if not is_verified_switcher:
                continue
            # Find nearest GND pad (e.g. high-side FET Q1 returning at nearby cap/IC).
            cx = float(np.mean([p.x_mm for p in rpads]))
            cy = float(np.mean([p.y_mm for p in rpads]))
            all_gpads = [
                p
                for r_key, plist in gnd_pads_by_ref.items()
                if not _is_testpoint_component(r_key, comp_map.get(r_key))
                for p in plist
            ]
            if not all_gpads:
                continue
            gpad = min(all_gpads, key=lambda p: (p.x_mm - cx) ** 2 + (p.y_mm - cy) ** 2)
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 1:
            continue

        assoc_net = (
            verified_phase_nets[0]
            if verified_phase_nets
            else (
                sw_named_nets[0]
                if sw_named_nets
                else next(
                    (n for n in ref_nets if _is_dc_supply_rail_net(board, n, eff_intent)),
                    primary_gnd,
                )
            )
        )
        t_layer, t_path = _collect_trace_polyline(
            traces_by_net.get(assoc_net, ()), assoc_net, (gpad.x_mm, gpad.y_mm)
        )
        i_est = max(0.25, min(5.0, rail_current_by_ref.get(ref, 0.8)))
        wf_from_intent = bool(ref in switcher_intent_refs and has_explicit_intent)
        if is_verified_switcher:
            paired_l = inductor_refs_by_net.get(assoc_net, ())
            l_note = f"（配对电感 {'/'.join(paired_l)}）" if paired_l else ""
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_sw_{ref}",
                    label=f"{ref} 开关电源地回路",
                    kind="switching_power",
                    layer=_pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=assoc_net,
                    enabled=True,
                    waveform="trapezoid",
                    current_peak_a=round(i_est, 3),
                    fundamental_hz=1.0e6,
                    rise_time_ns=5.0,
                    duty_cycle=0.45,
                    confidence=0.94 if paired_l else 0.88,
                    confidence_level="high",
                    waveform_assumed=not wf_from_intent,
                    waveform_source="intent" if wf_from_intent else "heuristic_default",
                    reason=(
                        f"高置信度：检测到开关相位节点 {assoc_net}{l_note}，"
                        f"在 {gpad.refdes}.{gpad.pin} 注入高频开关回流纹波。"
                    ),
                    trace_path_mm=t_path,
                    trace_layer=t_layer,
                )
            )
            used_agg_refs.add(ref)
        else:
            # Do NOT claim verified "开关电源地回路" or auto-check when no inductor+IC pair exists!
            low_conf_sw_candidates.append(
                NoiseAggressorSpec(
                    port_id=f"agg_cand_sw_{ref}",
                    label=f"{ref} 疑似开关节点候选 ({assoc_net})",
                    kind="transient_load",
                    layer=_pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=assoc_net,
                    enabled=False,
                    waveform="trapezoid",
                    current_peak_a=round(i_est, 3),
                    fundamental_hz=1.0e6,
                    rise_time_ns=5.0,
                    duty_cycle=0.45,
                    confidence=0.48,
                    confidence_level="low",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    reason=(
                        f"低置信度候选：网络 {assoc_net} 含开关近似命名，但未检测到配套功率电感 L* "
                        "或已确认的开关稳压拓扑，默认不勾选（请核对原理图后按需启用）。"
                    ),
                    trace_path_mm=t_path,
                    trace_layer=t_layer,
                )
            )

    # 2. High-speed / clock driver aggressors (active ICs connected to verified high-speed nets).
    fast_nets = board_high_speed_nets(
        board, {p.net for p in board.pads if p.net and not is_config_or_control_net(p.net)}
    )
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        if (
            ref in used_agg_refs
            or _is_excluded_passive_or_probe(ref)
            or _CONNECTOR_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
        ):
            continue
        rpads = pads_by_ref.get(ref, ())
        hs_nets = sorted(
            {
                p.net
                for p in rpads
                if p.net in fast_nets and not is_config_or_control_net(p.net)
            }
        )
        if not hs_nets:
            continue
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        hs_net = hs_nets[0]
        hs_info = board.nets.get(hs_net)
        hs_explicit = bool(hs_info and hs_info.is_high_speed and not hs_info.high_speed_inferred)
        hs_conf = 0.88 if (hs_explicit or len(hs_nets) >= 2) else 0.78
        hs_level: ConfidenceLevel = "high" if hs_conf >= 0.85 else "medium"
        t_layer, t_path = _collect_trace_polyline(
            traces_by_net.get(hs_net, ()), hs_net, (gpad.x_mm, gpad.y_mm)
        )
        enabled_cnt = sum(1 for a in aggressors if a.enabled)
        aggressors.append(
            NoiseAggressorSpec(
                port_id=f"agg_hs_{ref}",
                label=f"{ref} 高速信号回流 ({hs_net})",
                kind="high_speed_io",
                layer=_pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=hs_net,
                enabled=enabled_cnt < 3,
                waveform="trapezoid",
                current_peak_a=0.05,
                fundamental_hz=25.0e6,
                rise_time_ns=1.0,
                duty_cycle=0.5,
                confidence=hs_conf,
                confidence_level=hs_level,
                waveform_assumed=True,
                waveform_source="heuristic_default",
                reason=f"器件 {ref} 驱动高速/时钟网络 {hs_net}，其镜像回流沿参考铜层收拢。",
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
        if (
            ref in used_agg_refs
            or _is_excluded_passive_or_probe(ref)
            or _CONNECTOR_REF_RE.match(ref)
            or _XTAL_REF_RE.match(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_ldo_component(ref, comp, ldo_intent_refs)
        ):
            continue
        if ref not in load_refs_set and not _IC_REF_RE.match(ref):
            continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 1:
            continue
        meta = _component_meta_text(ref)
        if _ANALOG_HINT_RE.search(meta) and len(aggressors) > 0:
            # Prefer treating analog ICs as victims unless no other aggressor exists.
            continue
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        load_step = load_steps_by_ref.get(ref)
        user_backed = ref in confirmed_load_refs or load_step is not None
        i_est = (
            max(0.01, float(load_step.step_a))
            if load_step is not None and getattr(load_step, "step_a", 0) > 0
            else max(0.15, min(3.0, rail_current_by_ref.get(ref, 0.35)))
        )
        tr_ns = (
            max(0.1, float(load_step.rise_time_s) * 1.0e9)
            if load_step is not None and getattr(load_step, "rise_time_s", 0) > 0
            else 2.0
        )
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
            ld_reason = (
                f"依据功耗意图识别动态负载器件 {ref}（电源 {pwr_net}），"
                f"在 {gpad.refdes}.{gpad.pin} 注入瞬态地电流。"
            )
        elif ref in source_refs_ordered and ref not in load_refs_set:
            ld_conf = 0.46
            ld_level = "low"
            ld_enabled = False
            ld_label = f"{ref} 供电/稳压瞬态候选"
            ld_reason = (
                f"低置信度候选：器件 {ref} 为电源 {pwr_net} 源端，但未检测到配套功率电感 L* "
                "与开关相位节点，默认不勾选（请核对原理图后按需启用）。"
            )
        else:
            ld_conf = 0.56
            ld_level = "low"
            ld_enabled = False
            ld_label = f"{ref} 数字负载瞬态候选"
            ld_reason = (
                f"低置信度候选：器件 {ref}（电源 {pwr_net}）未检测到已验证的开关电感回路"
                "或显式功耗意图，仅作为数字负载瞬态候选列出（默认不勾选，请核对后按需启用）。"
            )
        aggressors.append(
            NoiseAggressorSpec(
                port_id=f"agg_ld_{ref}",
                label=ld_label,
                kind="transient_load",
                layer=_pad_copper_layer(gpad, layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                refdes=gpad.refdes,
                pin=gpad.pin,
                associated_net=pwr_net,
                enabled=ld_enabled,
                waveform="trapezoid",
                current_peak_a=round(i_est, 3),
                fundamental_hz=5.0e6,
                rise_time_ns=round(tr_ns, 3),
                duty_cycle=0.5,
                confidence=ld_conf,
                confidence_level=ld_level,
                waveform_assumed=load_step is None,
                waveform_source="intent" if load_step is not None else "heuristic_default",
                reason=ld_reason,
            )
        )
        used_agg_refs.add(ref)

    # Fallback low-confidence candidate if none detected (prefer non-TP pad away from anchor).
    if not aggressors:
        ax, ay = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])
        non_tp_gpads = [
            p
            for r_key, plist in gnd_pads_by_ref.items()
            if not _is_testpoint_component(r_key, comp_map.get(r_key))
            and not _is_mechanical_component(r_key, comp_map.get(r_key))
            for p in plist
            if math.hypot(p.x_mm - ax, p.y_mm - ay) > 1.5
        ]
        all_gpads = non_tp_gpads or [
            p
            for plist in gnd_pads_by_ref.values()
            for p in plist
            if math.hypot(p.x_mm - ax, p.y_mm - ay) > 1.5
        ]
        if all_gpads:
            far_pad = max(all_gpads, key=lambda p: (p.x_mm - ax) ** 2 + (p.y_mm - ay) ** 2)
            aggressors.append(
                NoiseAggressorSpec(
                    port_id=f"agg_auto_{far_pad.refdes}_{far_pad.pin}",
                    label=f"{far_pad.refdes}.{far_pad.pin} 远端候选注入点",
                    kind="transient_load",
                    layer=_pad_copper_layer(far_pad, layer_names),
                    x_mm=float(far_pad.x_mm),
                    y_mm=float(far_pad.y_mm),
                    refdes=far_pad.refdes,
                    pin=far_pad.pin,
                    associated_net=primary_gnd,
                    enabled=False,
                    waveform="trapezoid",
                    current_peak_a=0.5,
                    fundamental_hz=1.0e6,
                    rise_time_ns=5.0,
                    duty_cycle=0.5,
                    confidence=0.45,
                    confidence_level="low",
                    waveform_assumed=True,
                    waveform_source="heuristic_default",
                    reason=(
                        "低置信度候选：未匹配到已验证的开关电感+开关芯片回路或高速驱动标识，"
                        "仅选取距参考地最远 GND 焊盘作为候选端口（默认不勾选）。"
                    ),
                )
            )
        else:
            dom_layer = max(layer_summaries, key=lambda s: float(s["copper_area_mm2"]))["layer"]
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
                    label="铜皮远端候选激励点",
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
                    reason=(
                        "低置信度候选：全板未识别到开关电感回路或高速驱动芯片，"
                        "在主地铜层远端布置手动试算候选点（默认不勾选）。"
                    ),
                )
            )

    # --- Victims / Sensitive Probes ---
    # 1. Analog / VREF / ADC / Sensor references.
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        if _CAP_REF_RE.match(ref) or _is_mechanical_component(ref, comp_map.get(ref)):
            continue
        meta = _component_meta_text(ref)
        if _ANALOG_HINT_RE.search(meta):
            gpad = _best_gnd_pad(ref)
            if gpad is None:
                continue
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_ana_{ref}",
                    label=f"{ref} 模拟/基准敏感地",
                    kind="analog_ref",
                    layer=_pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=10.0,
                    confidence=0.92,
                    reason=f"识别到模拟/基准特征（{ref}），对公共地阻抗噪声敏感（预算 10 mV）。",
                )
            )
            used_vic_refs.add(ref)

    # 2. Clock / Crystal / PLL references.
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        if (
            ref in used_vic_refs
            or _CAP_REF_RE.match(ref)
            or _is_mechanical_component(ref, comp_map.get(ref))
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
                    layer=_pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=primary_gnd,
                    enabled=True,
                    noise_budget_mv=15.0,
                    confidence=0.88,
                    reason=f"时钟/晶振参考地 {ref} 易受地弹调制引入相位抖动（预算 15 mV）。",
                )
            )
            used_vic_refs.add(ref)

    # 3. Board-edge IO / Connector common-mode reference pins & secondary ICs.
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        if (
            ref in used_vic_refs
            or _CAP_REF_RE.match(ref)
            or _is_mechanical_component(ref, comp_map.get(ref))
        ):
            continue
        if ref == ref_anchor.get("refdes") and len(gnd_pads_by_ref) > 2:
            continue
        # Prefer distinct components from active aggressors as victims when others exist.
        if ref in used_agg_refs and len(gnd_pads_by_ref) > len(used_agg_refs) + 1:
            continue
        gpad = _best_gnd_pad(ref)
        if gpad is None:
            continue
        if _CONNECTOR_REF_RE.match(ref):
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_io_{ref}",
                    label=f"{ref} 接口共模参考地",
                    kind="connector_cm",
                    layer=_pad_copper_layer(gpad, layer_names),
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
                )
            )
            used_vic_refs.add(ref)
        elif _IC_REF_RE.match(ref):
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_ic_{ref}",
                    label=f"{ref} 芯片参考地",
                    kind="digital_ref",
                    layer=_pad_copper_layer(gpad, layer_names),
                    x_mm=float(gpad.x_mm),
                    y_mm=float(gpad.y_mm),
                    refdes=gpad.refdes,
                    pin=gpad.pin,
                    associated_net=primary_gnd,
                    enabled=len(victims) < 3,
                    noise_budget_mv=30.0,
                    confidence=0.72,
                    reason=f"芯片 {ref} 参考地引脚观测点（数字噪声容限 30 mV）。",
                )
            )
            used_vic_refs.add(ref)

    # Ensure primary aggressor is not colocated with the 0V reference anchor or sole victim.
    if aggressors and ref_anchor.get("refdes"):
        ref_des = str(ref_anchor["refdes"])
        non_ref_aggs = [a for a in aggressors if a.refdes != ref_des]
        if non_ref_aggs:
            aggressors = non_ref_aggs + [a for a in aggressors if a.refdes == ref_des]
    if victims and aggressors:
        agg0_ref = aggressors[0].refdes
        non_same_vics = [v for v in victims if v.refdes != agg0_ref or not agg0_ref]
        if non_same_vics:
            victims = non_same_vics + [v for v in victims if v.refdes == agg0_ref and agg0_ref]

    # Ensure victims do not sit directly on the 0V Dirichlet anchor pad (where V == 0 identically).
    ax_ref, ay_ref = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])
    victims = [v for v in victims if math.hypot(v.x_mm - ax_ref, v.y_mm - ay_ref) > 0.8]

    # Ensure at least one victim exists (pick a distinct GND pad or board midpoint).
    if not victims:
        primary_agg = aggressors[0]
        ax, ay = float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])
        all_gpads = [p for plist in gnd_pads_by_ref.values() for p in plist]
        cand_pads = [
            p
            for p in all_gpads
            if math.hypot(p.x_mm - primary_agg.x_mm, p.y_mm - primary_agg.y_mm) > 1.0
            and math.hypot(p.x_mm - ax, p.y_mm - ay) > 0.5
        ]
        if cand_pads:
            vpad = cand_pads[0]
            victims.append(
                NoiseVictimSpec(
                    port_id=f"vic_obs_{vpad.refdes}_{vpad.pin}",
                    label=f"{vpad.refdes}.{vpad.pin} 观测点",
                    kind="digital_ref",
                    layer=_pad_copper_layer(vpad, layer_names),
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

    aggressors = aggressors[: max(1, max_aggressors)]
    victims = victims[: max(1, max_victims)]
    # Low-confidence candidates must NEVER be auto-checked by default! Only enable a top
    # high/medium-confidence aggressor if all high/medium entries somehow started disabled.
    if not any(a.enabled for a in aggressors):
        for a in aggressors:
            if a.resolved_confidence_level() != "low":
                a.enabled = True
                break
    if not any(v.enabled for v in victims):
        victims[0].enabled = True

    if len(gnd_nets) > 1:
        notes.append(
            f"检测到多个地网络：{', '.join(gnd_nets)}，当前以主地 {primary_gnd} 为核心求解。"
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
        notes=notes,
    )


class GndPortCache:
    """Owned by a single inspected board. Preview needn't wait for mounting extraction."""

    def __init__(self):
        self._lock = threading.Lock()
        self._mount_lock = threading.Lock()
        self._key = self._requested = self._base = self._complete = None
        self._pairs = []

    def identify(
        self, board, *, gnd_net, intent, pinout=None, default_board_thickness_mm=1.6, preview=False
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
            caps = _mount_decaps(board, default_board_thickness_mm, base.decaps, pairs)
            result = replace(base, decaps=caps)
            with self._lock:
                if self._base is base:
                    self._complete = result
            return deepcopy(result)


# ---------------------------------------------------------------------------
# Internal mesh & sparse template builder
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _GndMesh:
    layer_names: tuple[str, ...]
    layer_thicknesses_m: tuple[float, ...]
    layer_z_mm: tuple[float, ...]
    layer_h_eff_m: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    copper_mask: np.ndarray  # (L, ny, nx) bool
    conductance_scale: np.ndarray  # (L, ny, nx) float64
    active_mask: np.ndarray  # (L, ny, nx) bool
    node_id: np.ndarray  # (L, ny, nx) int32, -1 if inactive
    n_gnd_nodes: int
    # Horizontal edges within GND layers: (u, v, layer_idx, geom_factor, dir_axis)
    h_u: np.ndarray
    h_v: np.ndarray
    h_layer: np.ndarray
    h_geom: np.ndarray  # (dy/dx or dx/dy) * harmonic_scale
    h_axis: np.ndarray  # 0 = x-edge, 1 = y-edge
    # Vertical GND stitching vias: (u, v, drill_mm, barrel_len_m, plating_m)
    via_weight: np.ndarray  # distributed contact fractions sum to one per barrel segment
    via_count: int
    via_meta: tuple[_CachedViaMeta, ...]
    dc_labels: np.ndarray
    via_u: np.ndarray
    via_v: np.ndarray
    via_drill_mm: np.ndarray
    via_len_m: np.ndarray
    via_plating_m: np.ndarray
    planes: PlaneStack
    coupling: SheetCoupling
    ac_u: np.ndarray
    ac_v: np.ndarray
    ac_layer: np.ndarray
    ac_geom: np.ndarray
    has_cavity: bool
    n_cav_nodes: int
    ideal_rails: tuple[str, ...]
    # Decoupling cap links between GND node and cavity node
    decap_u: np.ndarray
    decap_v: np.ndarray
    decap_specs: tuple[DecapElement, ...]
    decap_ports: DecapPorts
    # Reference Dirichlet nodes (0 V)
    ref_gnd_nodes: np.ndarray
    ref_cav_nodes: np.ndarray
    # Cell lookup helpers for spatial snapshots
    active_coords: np.ndarray  # (n_gnd_nodes, 3) -> (l, r, c)
    dielectric_gaps: tuple[tuple[float, float, float], ...]
    density_map: csr_matrix | None = None


def _nearest_active_node(
    active_mask: np.ndarray,
    node_id: np.ndarray,
    layer_names: Sequence[str],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    layer: str,
    x_mm: float,
    y_mm: float,
) -> tuple[int, int, int, int] | None:
    """Return ``(node_idx, l_idx, r, c)`` for active GND cell nearest ``(layer, x_mm, y_mm)``."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    c0 = int(np.clip(np.argmin(np.abs(x_coords_mm - x_mm)), 0, nx - 1))
    r0 = int(np.clip(np.argmin(np.abs(y_coords_mm - y_mm)), 0, ny - 1))

    l_candidates: list[int] = []
    if layer in layer_names:
        l_candidates.append(layer_names.index(layer))
    for i in range(len(layer_names)):
        if i not in l_candidates:
            l_candidates.append(i)

    # Fast hit on exact cell.
    for li in l_candidates:
        if active_mask[li, r0, c0]:
            return int(node_id[li, r0, c0]), li, r0, c0

    # Nearest active cell on preferred layer, else any active layer.
    for li in l_candidates:
        ys, xs = np.nonzero(active_mask[li])
        if len(xs) == 0:
            continue
        d2 = (x_coords_mm[xs] - x_mm) ** 2 + (y_coords_mm[ys] - y_mm) ** 2
        best = int(np.argmin(d2))
        r_b, c_b = int(ys[best]), int(xs[best])
        return int(node_id[li, r_b, c_b]), li, r_b, c_b
    return None


def _decap_pair(
    cap, active_mask, node_id, layer_names, x_coords, y_coords, z_map_mm, planes,
    n_gnd_nodes, ideal,
):
    """Project a routed mounting pair using the same law during remesh and port edits."""
    layer_z_mm = [z_map_mm[name] for name in layer_names]
    gl, gx, gy = cap.ground_contact or (cap.layer, cap.x_mm, cap.y_mm)
    hit = _nearest_active_node(
        active_mask, node_id, layer_names, x_coords, y_coords, gl, gx, gy
    )
    if hit is None:
        return None
    pl, px, py = cap.power_contact or (cap.layer, cap.x_mm, cap.y_mm)
    ri = planes.rails.index(cap.power_net) + 1 if cap.power_net in planes.rails else -1
    li, rr, cc = np.nonzero(planes.rail_id == ri)
    if len(li):
        distance = (
            (x_coords[cc] - px) ** 2
            + (y_coords[rr] - py) ** 2
            + (np.asarray(layer_z_mm)[li] - z_map_mm.get(pl, 0.0)) ** 2
        )
        if cap.power_contact and pl in layer_names:
            distance[li != layer_names.index(pl)] = np.inf
        nearest = int(np.argmin(distance))
        if not math.isfinite(distance[nearest]):
            return None
        port = int(planes.nodes[li[nearest], rr[nearest], cc[nearest]])
    else:
        # No exported plane for this rail. Keep an explicit ideal supply terminal,
        # without inventing a copper sheet or capacitance across the board.
        port = ideal.setdefault(
            cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal)
        )
    return hit[0], port


def _pad_hole_geom(pad: Pad) -> BaseGeometry | None:
    """Return the physical drill/slot polygon for *pad*, preserving oblong slot orientation."""
    if len(pad.drill_outline_mm) >= 3:
        g = _to_polygon_geom(pad.drill_outline_mm)
        if not g.is_empty:
            return g
    if pad.drill_mm > 0.0:
        return Point(pad.x_mm, pad.y_mm).buffer(0.5 * pad.drill_mm, quad_segs=16)
    return None


def _pad_copper_geom(pad: Pad) -> BaseGeometry | None:
    """Return the exact copper silhouette polygon for *pad*."""
    if pad.copper_polygons:
        parts = [_to_polygon_geom(cp) for cp in pad.copper_polygons]
        parts = [g for g in parts if not g.is_empty]
        if parts:
            return unary_union(parts) if len(parts) > 1 else parts[0]
    if pad.width_mm > 0.0 and pad.height_mm > 0.0:
        g = _to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
        if not g.is_empty:
            return g
    return None


def _apply_gnd_hole_and_slot_geometry(
    board: BoardGeometry,
    gnd_net: str,
    layer_specs: Sequence[LayerCopperSpec],
    net_vias: Sequence[Any],
    *,
    subtract_foreign_antipads: bool,
    antipad_clearance_mm: float,
) -> list[LayerCopperSpec]:
    """Refine GND layer specs for oblong/slotted pads, NPTH/foreign holes, and board cutouts.

    Fixes three rasterization artifacts around slotted/oblong mounting holes:
    1. Strips redundant oversized circular pad disks that ``build_board_layer_specs`` appends for
       synthetic ``is_tht_pad`` vias (where ``via.pad_mm = max(w, h)`` bleeds outside oblong pads).
    2. Subtracts exact routed/slotted drill outlines (``pad.drill_outline_mm``) and board cutouts
       (``board.outline.cutouts_mm``) across all layers instead of leaving uncarved copper inside
       milled slots or approximating foreign slots as circular antipads.
    3. Preserves copper annular rings and plated vertical barrel connectivity for same-net GND
       slotted pads by carving only the physical slot opening (zero clearance).
    """
    n_layers = len(layer_specs)
    if n_layers == 0:
        return list(layer_specs)

    layer_idx_map = {spec.name: i for i, spec in enumerate(layer_specs)}
    clearance = max(float(antipad_clearance_mm), 0.0)

    # Identify spurious circular disks added for synthetic is_tht_pad vias whose pad copper is
    # already represented accurately by pad.copper_polygons / pad bbox.
    gnd_tht_pad_xy = [
        (p.x_mm, p.y_mm)
        for p in board.pads
        if p.net == gnd_net and (p.drill_mm > 0.0 or len(p.drill_outline_mm) >= 3)
    ]
    spurious_tht_disks: set[tuple[float, float, float]] = set()
    for via in net_vias:
        if (
            getattr(via, "is_tht_pad", False)
            and via.pad_mm > 0.0
            and any(
                abs(via.x_mm - px) < 0.05 and abs(via.y_mm - py) < 0.05
                for px, py in gnd_tht_pad_xy
            )
        ):
            spurious_tht_disks.add((via.x_mm, via.y_mm, 0.5 * via.pad_mm))

    per_layer_voids: list[list[BaseGeometry]] = [[] for _ in range(n_layers)]

    # 1. Board outline internal cutouts pierce all copper layers.
    if board.outline is not None:
        for ring in board.outline.cutouts_mm:
            if len(ring) >= 3:
                g = _to_polygon_geom(ring)
                if not g.is_empty:
                    for voids in per_layer_voids:
                        voids.append(g)

    # 2. Foreign vias (regular vias, plus any standalone foreign is_tht_pad without a Pad record).
    foreign_pad_xy = [
        (p.x_mm, p.y_mm)
        for p in board.pads
        if p.net != gnd_net and (p.drill_mm > 0.0 or len(p.drill_outline_mm) >= 3)
    ]
    if subtract_foreign_antipads:
        for fvia in board.vias:
            if fvia.net == gnd_net:
                continue
            if getattr(fvia, "is_tht_pad", False) and any(
                abs(fvia.x_mm - px) < 0.05 and abs(fvia.y_mm - py) < 0.05
                for px, py in foreign_pad_xy
            ):
                # Handled below with exact oblong/slotted pad & drill geometry.
                continue
            if fvia.start_layer in layer_idx_map and fvia.end_layer in layer_idx_map:
                lo = min(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                hi = max(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                r_ap = max(0.5 * fvia.pad_mm, 0.5 * fvia.drill_mm) + clearance
                if r_ap > 0.0:
                    ap = Point(fvia.x_mm, fvia.y_mm).buffer(r_ap, quad_segs=12)
                    for l_i in range(lo, hi + 1):
                        per_layer_voids[l_i].append(ap)

    # 3. Drilled / slotted pads: NPTH, unassigned, foreign-net, and same-net physical slot openings.
    for pad in board.pads:
        hole_geom = _pad_hole_geom(pad)
        if hole_geom is None or hole_geom.is_empty:
            continue

        is_unassigned = not pad.net or is_unassigned_net_name(pad.net)
        if not pad.plated or is_unassigned:
            void_geom = (
                hole_geom.buffer(clearance, quad_segs=12)
                if (subtract_foreign_antipads and clearance > 0.0)
                else hole_geom
            )
            for voids in per_layer_voids:
                voids.append(void_geom)
        elif pad.net != gnd_net:
            if subtract_foreign_antipads:
                pad_geom = _pad_copper_geom(pad)
                outer_base = (
                    unary_union([pad_geom, hole_geom]) if pad_geom is not None else hole_geom
                )
                outer_void = (
                    outer_base.buffer(clearance, quad_segs=12) if clearance > 0.0 else outer_base
                )
                inner_void = (
                    hole_geom.buffer(clearance, quad_segs=12) if clearance > 0.0 else hole_geom
                )
                for l_i in range(n_layers):
                    if l_i in (0, n_layers - 1):
                        per_layer_voids[l_i].append(outer_void)
                    else:
                        per_layer_voids[l_i].append(inner_void)
        else:
            # Same-net plated THT/slotted pad: carve only the physical milled/drilled hole interior
            # (zero clearance) so the copper annular ring and plated barrel stay intact.
            has_annular_ring = len(pad.drill_outline_mm) >= 3 or (
                pad.width_mm > pad.drill_mm + 1.0e-3 and pad.height_mm > pad.drill_mm + 1.0e-3
            )
            if has_annular_ring:
                for voids in per_layer_voids:
                    voids.append(hole_geom)

    refined: list[LayerCopperSpec] = []
    for l_i, spec in enumerate(layer_specs):
        polys = (
            [p for p in spec.polygons if not (isinstance(p, tuple) and p in spurious_tht_disks)]
            if spurious_tht_disks
            else list(spec.polygons)
        )
        antipads = list(spec.antipads)
        if per_layer_voids[l_i]:
            antipads.extend(per_layer_voids[l_i])
        refined.append(
            LayerCopperSpec(
                name=spec.name,
                thickness_m=spec.thickness_m,
                polygons=polys,
                traces=spec.traces,
                antipads=antipads,
                z_mm=spec.z_mm,
                copper_mask=spec.copper_mask,
                tcr_per_c=spec.tcr_per_c,
            )
        )
    return refined


def _native_gnd_copper(board, gnd_net, cfg, factor):
    """Build the AC-native hole, slot and antipad raster on its own bounds."""
    layer_specs, net_vias = build_board_layer_specs(
        board,
        gnd_net,
        subtract_foreign_via_antipads=False,
        antipad_clearance_mm=cfg.antipad_clearance_mm,
        default_board_thickness_mm=cfg.default_board_thickness_mm,
    )
    layer_specs = _apply_gnd_hole_and_slot_geometry(
        board,
        gnd_net,
        layer_specs,
        net_vias,
        subtract_foreign_antipads=cfg.subtract_foreign_via_antipads,
        antipad_clearance_mm=cfg.antipad_clearance_mm,
    )
    # Determine bounding box from actual GND copper features (polys, traces, vias, pads).
    # Never rely solely on board.outline because some EDA exports offset or mirror outline Y.
    xs_bb: list[float] = []
    ys_bb: list[float] = []
    for sp in layer_specs:
        for p in sp.polygons:
            g = _to_polygon_geom(p)
            if not g.is_empty:
                gx0, gy0, gx1, gy1 = g.bounds
                xs_bb.extend((gx0, gx1))
                ys_bb.extend((gy0, gy1))
        for tr in sp.traces:
            if isinstance(tr, TraceSegment):
                hw = 0.5 * max(tr.width_mm, 0.0)
                xs_bb.extend(
                    (
                        tr.start_mm[0] - hw,
                        tr.start_mm[0] + hw,
                        tr.end_mm[0] - hw,
                        tr.end_mm[0] + hw,
                    )
                )
                ys_bb.extend(
                    (
                        tr.start_mm[1] - hw,
                        tr.start_mm[1] + hw,
                        tr.end_mm[1] - hw,
                        tr.end_mm[1] + hw,
                    )
                )
    for via in net_vias:
        r_v = 0.5 * max(via.pad_mm, via.drill_mm, 0.2)
        xs_bb.extend((via.x_mm - r_v, via.x_mm + r_v))
        ys_bb.extend((via.y_mm - r_v, via.y_mm + r_v))
    if not xs_bb:
        bb = board.bounding_box_mm()
        if bb is None:
            raise ValueError("BoardGeometry has no outline or copper geometry.")
        x0, y0, x1, y1 = bb
    else:
        x0, y0, x1, y1 = min(xs_bb), min(ys_bb), max(xs_bb), max(ys_bb)
    span_x = max(x1 - x0, 1.0)
    span_y = max(y1 - y0, 1.0)

    dx = max(float(cfg.dx_mm), 0.1)
    est_cells = factor * (span_x / dx + 2.0) * (span_y / dx + 2.0)
    if est_cells > cfg.max_ac_cells:
        scale = math.sqrt(est_cells / float(cfg.max_ac_cells))
        dx = round(dx * scale, 3)

    bounds = (x0 - dx, y0 - dx, x1 + dx, y1 + dx)
    return CopperMesh.from_specs(
        layer_specs,
        net_vias,
        dx_mm=dx,
        dy_mm=dx,
        bounds_mm=bounds,
        default_board_thickness_mm=cfg.default_board_thickness_mm,
        max_grid_cells=(cfg.max_ac_cells // factor) * factor,
        auto_coarsen=True,
    )


def _build_gnd_mesh(
    board: BoardGeometry,
    gnd_net: str,
    decaps: Sequence[DecapElement],
    ref_anchor: Mapping[str, Any],
    cfg: GndReturnScanConfig,
    discretization: BoardDiscretization | None = None,
) -> _GndMesh:
    """Rasterize copper GND layers, vias, and opposing AC return cavity into FVM stencils."""
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")

    n_layers = len(copper_layers)
    factor = n_layers  # at most one conductor per (layer,row,column)
    if cfg.max_ac_cells < factor:
        raise ValueError("max_ac_cells must allow at least one cell per layer.")
    if discretization is None:
        copper = _native_gnd_copper(board, gnd_net, cfg, factor)
    elif isinstance(discretization, CachedDiscretization):
        discretization.check_board(board)
        if (cfg.dx_mm, cfg.max_ac_cells) != (
            discretization.requested_dx_mm, discretization.max_grid_cells
        ):
            raise ValueError("Incompatible AC grid budget or spacing.")
        key = (
            "return",
            gnd_net,
            cfg.subtract_foreign_via_antipads,
            cfg.antipad_clearance_mm,
            cfg.default_board_thickness_mm,
        )
        copper = discretization.native_mesh(
            key, lambda: _native_gnd_copper(board, gnd_net, cfg, factor)
        )
    else:
        discretization.check_board(board)
        if (
            not cfg.subtract_foreign_via_antipads
            or cfg.antipad_clearance_mm != 0.1
            or cfg.default_board_thickness_mm != 1.6
        ):
            raise ValueError("Incompatible geometry overrides for shared discretization.")
        if (
            len(discretization.x_coords_mm) * len(discretization.y_coords_mm) * factor
            > cfg.max_ac_cells
        ):
            raise ValueError("Shared lattice exceeds max_ac_cells. Use a coarser snapshot.")
        copper = discretization.copper(gnd_net)

    layer_names, layer_z_mm = copper.layer_names, copper.layer_z_mm
    layer_thicknesses_m = tuple(map(float, copper.thicknesses_m))
    z_map_mm = dict(zip(layer_names, layer_z_mm, strict=True))
    h_eff_map = _layer_effective_return_heights_m(board, copper_layers, z_map_mm)
    layer_h_eff_m = tuple(float(h_eff_map[n]) for n in layer_names)
    x_coords, y_coords, dx, dy = copper.x_coords_mm, copper.y_coords_mm, copper.dx_mm, copper.dy_mm
    copper_mask = copper.copper_mask
    conductance_scale = copper.conductance_scale
    if conductance_scale is None:
        conductance_scale = np.ones(copper_mask.shape, dtype=np.float64)

    # Never create a DC connection to a floating pad. AC displacement currents
    # and explicit decaps can still couple the disconnected conductors.
    active_mask, node_id = copper_mask, copper.cell_id
    active_coords = copper.copper_coords
    n_gnd_nodes = len(active_coords)
    h_u = np.concatenate((copper.u_x, copper.u_y))
    h_v = np.concatenate((copper.v_x, copper.v_y))
    h_layer = active_coords[h_u, 0]
    h_geom = np.concatenate((copper.geom_x, copper.geom_y)) / copper.thicknesses_m[h_layer]
    h_axis = (np.arange(len(h_u)) >= len(copper.u_x)).astype(np.int8)
    via_u, via_v = copper.u_via, copper.v_via
    via_drill_mm = np.empty(len(via_u))
    via_len_m = np.empty(len(via_u))
    via_plating_m = np.empty(len(via_u))
    via_weight = np.empty(len(via_u))
    for meta in copper.via_meta:
        for segment in meta.segments:
            sl = slice(segment.edge_start, segment.edge_end)
            via_drill_mm[sl] = meta.via.drill_mm
            via_len_m[sl] = segment.seg_len_m
            via_plating_m[sl] = meta.via.plating_m
            via_weight[sl] = 1.0 / len(segment.u_cells)

    gaps = [
        _dielectric_between_layers(board, a, b, z_map_mm)
        for a, b in zip(layer_names[:-1], layer_names[1:], strict=True)
    ]
    trace_layers = frozenset(
        (c.power_net, contact[0])
        for c in decaps
        for contact, _ in contacts(c, "power")
        if any(
            p.get("landing") == "trace" and p["contact"] == contact for p in c.mounting["power"]
        )
    )
    tracker = current_progressive_tracker()

    def plane_progress(i, total):
        check_solver_cancelled()
        if tracker:
            tracker.update_subprogress(
                "mesh_ports", 0.63 + 0.25 * i / total, f"构建电源平面 {i + 1}/{total}"
            )

    planes = build_planes(
        board,
        copper,
        gnd_net,
        gaps,
        enabled=cfg.include_plane_capacitance or cfg.include_decaps,
        capacitance=cfg.include_plane_capacitance,
        trace_layers=trace_layers,
        progress=plane_progress,
        clearance_mm=cfg.antipad_clearance_mm if cfg.subtract_foreign_via_antipads else None,
    )
    if tracker:
        tracker.update_subprogress("mesh_ports", 0.88, "计算层间耦合并映射去耦电容")
    ac_u, ac_v = np.r_[h_u, planes.h_u], np.r_[h_v, planes.h_v]
    coords = np.vstack((active_coords, planes.coords))
    ac_geom = np.r_[h_geom, planes.h_geom]
    coupling = SheetCoupling.build(coords, ac_u, ac_v, ac_geom, [h for h, _, _ in gaps])
    bound_decaps, du, dv = [], [], []
    ideal = {}
    rail_nodes = {}

    # Bound the displacement introduced by rasterization. A missing contact
    # is preferable to a jumper across a split to a distant, same-net island.
    contact_radius_sq = (math.hypot(dx, dy) + 0.3) ** 2

    def ground_port(cap, contact):
        if contact is None:
            return None
        gl, gx, gy = contact
        strict = bool(cap.ground_contact or cap.mounting is not None)
        if strict and gl in layer_names:
            layer = layer_names.index(gl)
            # A hit at the same XY on a different layer is not a contact.
            rr, cc = np.nonzero(active_mask[layer])
            if len(rr):
                d2 = (x_coords[cc] - gx) ** 2 + (y_coords[rr] - gy) ** 2
                nearest = np.argmin(d2)
                if d2[nearest] <= contact_radius_sq:
                    return int(node_id[layer, rr[nearest], cc[nearest]])
            return None
        if strict:
            return None
        hit = _nearest_active_node(
            active_mask, node_id, layer_names, x_coords, y_coords, gl, gx, gy
        )
        return hit[0] if hit is not None else None

    def power_port(cap, contact):
        if cap.power_net not in rail_nodes:
            ri = planes.rails.index(cap.power_net) + 1 if cap.power_net in planes.rails else -1
            rail_nodes[cap.power_net] = np.nonzero(planes.rail_id == ri)
        li, rr, cc = rail_nodes[cap.power_net]
        if not len(li):
            if (cap.mounting or {}).get("power_status") == "disconnected_copper":
                return None
            # No exported plane for this rail. Keep an explicit ideal supply
            # terminal without inventing a sheet or parallel plate capacitance.
            return ideal.setdefault(cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal))
        if contact is None:
            return None
        pl, px, py = contact
        strict = bool(cap.power_contact or cap.mounting is not None)
        if strict and pl not in layer_names:
            return None
        distance = (
            (x_coords[cc] - px) ** 2
            + (y_coords[rr] - py) ** 2
            + (np.asarray(layer_z_mm)[li] - z_map_mm.get(pl, 0.0)) ** 2
        )
        if strict and pl in layer_names:
            distance[li != layer_names.index(pl)] = np.inf
        nearest = int(np.argmin(distance))
        if not math.isfinite(distance[nearest]) or (
            strict and distance[nearest] > contact_radius_sq
        ):
            return None
        return int(planes.nodes[li[nearest], rr[nearest], cc[nearest]])

    if cfg.include_decaps:
        for cap in decaps:
            if cap.gnd_net != gnd_net:
                continue
            default = None if cap.mounting is not None else (cap.layer, cap.x_mm, cap.y_mm)
            g_contact = (
                cap.ground_contact
                or (cap.mounting or {}).get("ground_contact")
                or default
            )
            ground = ground_port(cap, g_contact)
            if ground is None:
                continue
            p_contact = (
                cap.power_contact
                or (cap.mounting or {}).get("power_contact")
                or default
            )
            port = power_port(cap, p_contact)
            if port is None:
                continue
            du.append(ground)
            dv.append(port)
            bound_decaps.append(cap)
    n_cav_nodes = len(planes.coords) + len(ideal)
    decap_ports = DecapPorts.build(
        bound_decaps, du, dv, copper, planes, n_gnd_nodes + n_cav_nodes, ground_port, power_port
    )

    # Resolve reference 0V Dirichlet anchor on GND (and corresponding cavity node).
    ref_layer = str(ref_anchor.get("layer", layer_names[0]))
    ref_x = float(ref_anchor.get("x_mm", x_coords[0]))
    ref_y = float(ref_anchor.get("y_mm", y_coords[0]))
    ref_hit = _nearest_active_node(
        active_mask, node_id, layer_names, x_coords, y_coords, ref_layer, ref_x, ref_y
    )
    if ref_hit is None:
        raise ValueError("Failed to anchor 0V reference node on active GND copper.")
    ref_gnd_idx, ref_li, ref_r, ref_c = ref_hit

    # Only physical references are fixed. ReturnPattern handles floating components.
    ref_gnd_nodes = np.array([ref_gnd_idx], dtype=np.int32)
    anchors = list(ideal.values())
    for rail in planes.rails:
        port = planes.port(ref_li, ref_r, ref_c, rail)
        if port >= 0:
            anchors.append(port)
    ref_cav_nodes = np.array(anchors, dtype=np.int32)

    return _GndMesh(
        layer_names=layer_names,
        layer_thicknesses_m=layer_thicknesses_m,
        layer_z_mm=layer_z_mm,
        layer_h_eff_m=layer_h_eff_m,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx,
        dy_mm=dy,
        copper_mask=copper_mask,
        conductance_scale=conductance_scale,
        active_mask=active_mask,
        node_id=node_id,
        n_gnd_nodes=n_gnd_nodes,
        h_u=h_u,
        h_v=h_v,
        h_layer=h_layer,
        h_geom=h_geom,
        h_axis=h_axis,
        via_weight=via_weight,
        via_meta=copper.via_meta,
        via_count=sum(bool(item.segments) for item in copper.via_meta),
        dc_labels=copper.labels,
        via_u=via_u,
        via_v=via_v,
        via_drill_mm=via_drill_mm,
        via_len_m=via_len_m,
        via_plating_m=via_plating_m,
        planes=planes,
        coupling=coupling,
        dielectric_gaps=tuple(gaps),
        ac_u=ac_u,
        ac_v=ac_v,
        ac_layer=coords[ac_u, 0],
        ac_geom=ac_geom,
        n_cav_nodes=n_cav_nodes,
        has_cavity=n_cav_nodes > 0,
        ideal_rails=tuple(ideal),
        decap_u=np.asarray(du, int),
        decap_v=np.asarray(dv, int),
        decap_specs=tuple(bound_decaps),
        decap_ports=decap_ports,
        ref_gnd_nodes=ref_gnd_nodes,
        ref_cav_nodes=ref_cav_nodes,
        active_coords=active_coords,
    )


def _build_trace_mutual_stencils(
    mesh: _GndMesh,
    aggressors: Sequence[NoiseAggressorSpec],
    *,
    all_edge_layers: np.ndarray | None = None,
) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Pre-compute KCL-conserving edge mutual-inductance stencils for trace-coupled aggressors.

    For an aggressor carrying an associated signal trace path ``Gamma``, returns
    ``(edge_indices, sign_array, l_mut_per_edge_h, layer_idx_array)`` so at frequency ``omega``,
    the longitudinal mutual EMF ``E_m = j * omega * l_mut * I`` pulls return current directly
    under the projected trace corridor on the nearest GND copper layer.
    """
    if len(mesh.h_u) == 0:
        return [
            (
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.float64),
                np.zeros(0, dtype=np.float64),
                np.zeros(0, dtype=np.int32),
            )
            for _ in aggressors
        ]

    # Pre-compute horizontal edge midpoints and unit direction vectors on GND layers.
    u_rc = mesh.active_coords[mesh.h_u]
    v_rc = mesh.active_coords[mesh.h_v]
    ex0 = mesh.x_coords_mm[u_rc[:, 2]]
    ey0 = mesh.y_coords_mm[u_rc[:, 1]]
    ex1 = mesh.x_coords_mm[v_rc[:, 2]]
    ey1 = mesh.y_coords_mm[v_rc[:, 1]]
    emx = 0.5 * (ex0 + ex1)
    emy = 0.5 * (ey0 + ey1)
    edx = ex1 - ex0
    edy = ey1 - ey0
    elen = np.hypot(edx, edy)
    eux = np.where(elen > 1.0e-12, edx / np.maximum(elen, 1.0e-12), 0.0)
    euy = np.where(elen > 1.0e-12, edy / np.maximum(elen, 1.0e-12), 0.0)

    out: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    n_layers = len(mesh.layer_names)
    for agg in aggressors:
        if len(agg.trace_path_mm) < 2:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue

        # Target reference GND layer closest in Z to agg.trace_layer (or agg.layer).
        src_layer = agg.trace_layer if agg.trace_layer in mesh.layer_names else agg.layer
        src_li = mesh.layer_names.index(src_layer) if src_layer in mesh.layer_names else 0
        # Pick active GND layer closest to src_li (prefer adjacent copper layer).
        active_layers = [li for li in range(n_layers) if np.any(mesh.active_mask[li])]
        edge_layers = mesh.h_layer if all_edge_layers is None else all_edge_layers
        adjacent = [
            li for li in active_layers if abs(li - src_li) == 1 and np.any(edge_layers == li)
        ]
        active_layers = adjacent or active_layers
        ref_li = min(
            active_layers,
            key=lambda li: (
                abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li])
                + (0.05 if li == src_li and len(active_layers) > 1 else 0.0),
                li,
            ),
        )
        h_mm = max(abs(mesh.layer_z_mm[ref_li] - mesh.layer_z_mm[src_li]), 0.15)
        corridor_mm = max(1.5 * mesh.dx_mm, 2.0 * h_mm)

        # Accumulate mutual coupling weight on edges of ref_li within corridor of trace segments.
        layer_edge_mask = mesh.h_layer == ref_li
        layer_eids = np.nonzero(layer_edge_mask)[0]
        if len(layer_eids) == 0:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue

        mx_l = emx[layer_eids]
        my_l = emy[layer_eids]
        ux_l = eux[layer_eids]
        uy_l = euy[layer_eids]

        mut_l_edge = np.zeros(len(layer_eids), dtype=np.float64)
        for p0, p1 in zip(agg.trace_path_mm[:-1], agg.trace_path_mm[1:], strict=False):
            sx, sy = p1[0] - p0[0], p1[1] - p0[1]
            slen = math.hypot(sx, sy)
            if slen < 1.0e-6:
                continue
            tx, ty = sx / slen, sy / slen
            # Project edge midpoints onto trace segment [p0, p1].
            px = mx_l - p0[0]
            py = my_l - p0[1]
            proj = px * tx + py * ty
            in_span = (proj >= -0.5 * mesh.dx_mm) & (proj <= slen + 0.5 * mesh.dx_mm)
            if not np.any(in_span):
                continue
            perp = np.abs(px[in_span] * (-ty) + py[in_span] * tx)
            close = perp <= corridor_mm
            if not np.any(close):
                continue
            idxs = np.nonzero(in_span)[0][close]
            # Exact image-return Lorentzian kernel h^2 / (h^2 + r^2) projected along trace tangent.
            r_perp = perp[close]
            kernel = (h_mm * h_mm) / (h_mm * h_mm + r_perp * r_perp)
            align = -(ux_l[idxs] * tx + uy_l[idxs] * ty)  # Return flows opposite to forward trace!
            # Mutual inductance density scaled by sheet inductance per cell.
            l_sq = MU_0 * mesh.layer_h_eff_m[ref_li]
            mut_l_edge[idxs] += 0.65 * l_sq * kernel * align

        nz = np.abs(mut_l_edge) > 1.0e-15
        sel_eids = layer_eids[nz]
        sel_lmut = mut_l_edge[nz]
        out.append(
            (
                sel_eids.astype(np.int32),
                np.sign(sel_lmut),
                np.abs(sel_lmut),
                np.full(len(sel_eids), ref_li, dtype=np.int32),
            )
        )
    return out


@dataclass(slots=True)
class _FrequencySystem:
    matrix: csc_matrix
    rhs: np.ndarray
    fixed: np.ndarray
    y_h: tuple[np.ndarray, np.ndarray]
    y_via: np.ndarray
    y_decap: np.ndarray
    y_gc: np.ndarray
    weights: np.ndarray


def _via_impedance_ohm_vec(
    freq_hz: float,
    drill_mm: np.ndarray,
    barrel_length_m: np.ndarray,
    plating_m: np.ndarray,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> np.ndarray:
    """Vectorized complex via segment impedance matching :func:`via_impedance_ohm`."""
    n = len(drill_mm)
    if n == 0:
        return np.zeros(0, dtype=np.complex128)
    d_m = np.maximum(drill_mm, 0.05) * 1.0e-3
    p_m = np.maximum(plating_m, 1.0e-6)
    h_m = np.maximum(barrel_length_m, 1.0e-5)
    outer_r = d_m * 0.5
    inner_r = np.maximum(outer_r - p_m, 0.0)
    cross_section = math.pi * (outer_r * outer_r - inner_r * inner_r)
    rho = copper_resistivity(temp_c)
    r_dc = rho * h_m / cross_section
    if freq_hz <= 0.0:
        return r_dc.astype(np.complex128)

    r_ac = r_dc.copy()
    if include_skin_effect:
        delta = skin_depth_m(freq_hz, temp_c=temp_c)
        u = p_m / max(delta, 1.0e-12)
        hi = u > 25.0
        mid = (~hi) & (u >= 1.0e-3)
        if np.any(hi):
            r_ac[hi] = r_dc[hi] * u[hi]
        if np.any(mid):
            gamma_t = u[mid] * (1.0 + 1.0j)
            r_ac[mid] = r_dc[mid] * np.real(gamma_t / np.tanh(gamma_t))

    if include_inductance:
        r_m = np.maximum(outer_r, 1.0e-5)
        hyp = np.hypot(r_m, h_m)
        l_via = np.maximum(
            (MU_0 / (2.0 * math.pi)) * (h_m * np.log((h_m + hyp) / r_m) + 1.5 * (r_m - hyp)),
            1.0e-12,
        )
        x_l = (2.0 * math.pi * freq_hz) * l_via
    else:
        x_l = np.zeros(n, dtype=np.float64)
    return r_ac + 1.0j * x_l


def _build_frequency_pattern(
    mesh: _GndMesh,
    cfg: GndReturnScanConfig,
    *,
    use_cav: bool,
    include_ac_caps: bool,
) -> ReturnPattern:
    """Build a reusable fixed CSC sparsity pattern for all frequencies sharing this topology."""
    n_tot = mesh.n_gnd_nodes + (mesh.n_cav_nodes if use_cav else 0)
    p = mesh.planes
    eu, ev = (mesh.ac_u, mesh.ac_v) if use_cav else (mesh.h_u, mesh.h_v)
    eu, ev = np.r_[eu, mesh.via_u], np.r_[ev, mesh.via_v]
    if include_ac_caps:
        eu = np.r_[eu, p.via_u, p.cap_u, mesh.decap_ports.u]
        ev = np.r_[ev, p.via_v, p.cap_v, mesh.decap_ports.v]
        if cfg.include_inductance:
            eu = np.r_[eu, mesh.coupling.stamp_u]
            ev = np.r_[ev, mesh.coupling.stamp_v]

    dir_nodes = (
        np.concatenate([mesh.ref_gnd_nodes, mesh.ref_cav_nodes])
        if (use_cav and len(mesh.ref_cav_nodes) > 0)
        else mesh.ref_gnd_nodes
    )
    dir_mask = np.zeros(n_tot, dtype=bool)
    dir_mask[dir_nodes] = True
    conductors = len(mesh.h_u) + len(mesh.via_u)
    caps = np.empty(0, dtype=bool)
    if include_ac_caps:
        conductors += len(p.h_u) + len(p.via_u)
        enabled = np.asarray([c.capacitance_f > 0 for c in mesh.decap_specs], bool)
        caps = np.r_[p.cap_f > 0, enabled[mesh.decap_ports.owner]]
    return ReturnPattern(n_tot, eu, ev, dir_mask, conductors, caps)


def _sheet_admittances(mesh, freq_hz, cfg, layer, geom, coupling):
    internal = np.array(
        [
            sheet_impedance_ohm_per_sq(
                freq_hz,
                t,
                0.0,
                temp_c=cfg.ambient_temp_c,
                include_skin_effect=cfg.include_skin_effect,
                include_inductance=cfg.include_inductance,
            )
            for t in mesh.layer_thicknesses_m
        ]
    )
    omega = 2 * math.pi * freq_hz
    z = internal.copy()
    mutual = np.empty(0, complex)
    if cfg.include_inductance and omega:
        z += 1j * omega * MU_0 * np.array(mesh.layer_h_eff_m)
    diag = geom * (1.0 / z)[layer]
    if cfg.include_inductance and omega:
        mutual = coupling.admittance(omega, internal, layer, diag)
    return diag, mutual


def _copper_admittances(
    mesh: _GndMesh, freq_hz: float, cfg: GndReturnScanConfig
) -> tuple[tuple[np.ndarray, np.ndarray], np.ndarray]:
    layer, geom = (mesh.ac_layer, mesh.ac_geom) if freq_hz else (mesh.h_layer, mesh.h_geom)
    y_h = _sheet_admittances(mesh, freq_hz, cfg, layer, geom, mesh.coupling)

    # Vertical stitching via admittances (vectorized).
    if len(mesh.via_u) > 0:
        z_via = _via_impedance_ohm_vec(
            freq_hz,
            mesh.via_drill_mm,
            mesh.via_len_m,
            mesh.via_plating_m,
            temp_c=cfg.ambient_temp_c,
            include_skin_effect=cfg.include_skin_effect,
            include_inductance=cfg.include_inductance,
        )
        y_via = mesh.via_weight / z_via
    else:
        y_via = np.zeros(0, dtype=np.complex128)

    return y_h, y_via


def _horizontal_currents(
    mesh: _GndMesh,
    voltage: np.ndarray,
    y_h: tuple[np.ndarray, np.ndarray],
    freq_hz: float,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
) -> np.ndarray:
    """Recover physical currents including the mutual EMF, also for Woodbury previews."""
    u, v = (mesh.ac_u, mesh.ac_v) if freq_hz else (mesh.h_u, mesh.h_v)
    drop = voltage[u] - voltage[v]
    if cfg.include_trace_mutual and cfg.include_inductance and freq_hz > 0.0:
        for m in range(voltage.shape[1]):
            eids, signs, lmut_abs, _ = trace_stencils[m]
            drop[eids, m] -= 2j * math.pi * freq_hz * signs * lmut_abs
    return mesh.coupling.currents(*y_h, drop)[: len(mesh.h_u)]


def _power_via_admittances(p: PlaneStack, freq_hz: float, cfg: GndReturnScanConfig):
    """Use the same split-contact weights for assembly and current attribution."""
    d, length, plating, weight = p.via_params
    return weight / _via_impedance_ohm_vec(
        freq_hz,
        d,
        length,
        plating,
        temp_c=cfg.ambient_temp_c,
        include_skin_effect=cfg.include_skin_effect,
        include_inductance=cfg.include_inductance,
    )


def _frequency_system(
    mesh: _GndMesh,
    freq_hz: float,
    agg_gnd_nodes: np.ndarray,
    agg_cav_nodes: np.ndarray,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
    *,
    pattern: ReturnPattern | None = None,
) -> _FrequencySystem:
    n_agg = len(agg_gnd_nodes)
    use_cav = mesh.has_cavity and freq_hz > 0.0
    include_ac_caps = freq_hz > 0.0
    n_tot = mesh.n_gnd_nodes + (mesh.n_cav_nodes if use_cav else 0)
    omega = 2.0 * math.pi * max(freq_hz, 0.0)

    if pattern is None:
        pattern = _build_frequency_pattern(
            mesh, cfg, use_cav=use_cav, include_ac_caps=include_ac_caps
        )

    y_h, y_via = _copper_admittances(mesh, freq_hz, cfg)

    diag, mutual = y_h
    parts = [diag, y_via]
    y_gc = y_decap = np.empty(0, complex)
    if include_ac_caps:
        p = mesh.planes
        y_pvia = _power_via_admittances(p, freq_hz, cfg)
        y_gc = omega * p.cap_f * (p.loss + 1j)
        y_decap = np.array(
            [decap_admittance_s(cap, freq_hz) for cap in mesh.decap_specs], dtype=complex
        )
        # Four two-node stamps per off-diagonal pair implement B_i Y_ij B_j^T + transpose.
        parts.extend(
            [y_pvia, y_gc, mesh.decap_ports.admittances(y_decap), -mutual, -mutual, mutual, mutual]
        )
    ey = np.concatenate(parts)
    matrix = pattern.assemble(ey)
    dir_mask = pattern.fixed

    # Build multi-column unit-current RHS B (shape: n_tot x n_agg).
    rhs = np.zeros((n_tot, n_agg), dtype=np.complex128)
    for m in range(n_agg):
        g_idx = int(agg_gnd_nodes[m])
        if not dir_mask[g_idx]:
            rhs[g_idx, m] += 1.0
        if use_cav:
            c_idx = int(agg_cav_nodes[m])
            if 0 <= c_idx < n_tot and not dir_mask[c_idx]:
                rhs[c_idx, m] -= 1.0

    if (
        cfg.include_trace_mutual
        and cfg.include_inductance
        and omega
        and n_agg
        and any(len(stencil[0]) for stencil in trace_stencils)
    ):
        emf = np.zeros((len(diag), n_agg), complex)
        for m, (eids, signs, lmut_abs, _) in enumerate(trace_stencils):
            emf[eids, m] = 1j * omega * signs * lmut_abs
        if np.any(emf):
            norton = mesh.coupling.currents(diag, mutual, emf)
            np.add.at(rhs, mesh.ac_u, norton)
            np.add.at(rhs, mesh.ac_v, -norton)
            rhs[dir_mask] = 0

    return _FrequencySystem(matrix, rhs, dir_mask, y_h, y_via, y_decap, y_gc, ey)


def evaluate_crossings(
    board: BoardGeometry,
    crossings: Sequence[BoardReturnPathCrossing],
    frequency_hz: float,
    *,
    dx_mm: float = 0.5,
    probe: tuple[str, float, float] | None = None,
    cfg: GndReturnScanConfig | None = None,
    mesh: _GndMesh | None = None,
    gnd: str | None = None,
) -> list[dict]:
    """One AC factorization per batch, independent Woodbury updates for each suggested via."""
    if not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise ValueError("Local return analysis requires a positive finite frequency.")
    if not crossings:
        return []
    freq = frequency_hz
    out = [{"frequency_hz": freq, "status": "geometry_only"} for _ in crossings]
    gnd = (
        gnd
        or (cfg.gnd_net if cfg else None)
        or next(
            (c.stitching_net for c in crossings if _is_ground_net(c.stitching_net, board)),
            next((p.net for p in board.polygons if _is_ground_net(p.net, board)), None),
        )
    )
    if not gnd:
        return [dict(r, reason="no_ground_net") for r in out]
    cfg = cfg or GndReturnScanConfig(gnd_net=gnd, dx_mm=dx_mm, max_ac_cells=6500)
    try:
        if mesh is None:
            names = [layer.name for layer in board.copper_layers()]
            caps = (
                cfg.decaps
                if cfg.decaps is not None
                else _auto_detect_decaps(board, gnd, names, cfg.default_board_thickness_mm)
            )
            ref = {}
            if cfg.reference_point:
                layer, x, y = cfg.reference_point
                ref = dict(layer=layer, x_mm=x, y_mm=y)
            mesh = _build_gnd_mesh(board, gnd, caps, ref, cfg)
        # Keep supply planes floating here. An ideal supply at the board edge would
        # introduce an artificial return path between a power reference and GND.
        mesh = replace(mesh, ref_cav_nodes=np.empty(0, int))
        pat = _build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
        empty = np.empty(0, int)
        sys = _frequency_system(mesh, freq, empty, empty, [], cfg, pattern=pat)
        factor = ScaledLU(pat.project(sys.matrix, sys.weights))
    except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
        return [dict(r, reason=str(exc)) for r in out]

    def solve(rhs):
        fixed_rhs = rhs.copy()
        fixed_rhs[sys.fixed] = 0
        x = factor.solve(pat.restrict(fixed_rhs))
        voltage, local = pat.recover(x)
        residual = pat.residual(sys.matrix, sys.weights, fixed_rhs, voltage, local)
        if not np.isfinite(voltage).all() or residual > 1e-7:
            raise ValueError("unbalanced_local_source")
        return voltage

    def via_z(drill, length, plating):
        return via_impedance_ohm(
            freq,
            drill,
            length,
            plating,
            temp_c=cfg.ambient_temp_c,
            include_skin_effect=cfg.include_skin_effect,
            include_inductance=cfg.include_inductance,
        )

    network = ImageNetwork(mesh, gnd, freq, pat.floating, solve, via_z)
    return solve_image_ports(board, crossings, network, probe)


def _assemble_and_solve_frequency(
    mesh: _GndMesh,
    freq_hz: float,
    agg_gnd_nodes: np.ndarray,
    agg_cav_nodes: np.ndarray,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
    *,
    pattern: ReturnPattern | None = None,
    sweep: KrylovSweep | _BandSweep | None = None,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    float,
    float,
]:
    """Assemble complex nodal admittance ``Y(omega)`` and solve all aggressors at *freq_hz*.

    Returns:
        ``(v_gnd, v_cav, i_h_edges, i_vias, i_decaps, i_plane_c, residual, leakage)``. Arrays have
        trailing dimension ``n_aggressors`` (1 A unit excitation per aggressor column).
    """
    n_agg = len(agg_gnd_nodes)
    use_cav = mesh.has_cavity and freq_hz > 0.0
    if sweep is not None and freq_hz == 0 and sweep.pattern.modes is None:
        # Conductive DC is exactly the GND block of the real AC seed. Build
        # and check that system only once, with unloaded auxiliary conductors.
        y_h, y_via = _copper_admittances(mesh, 0, cfg)
        y_decap = y_gc = np.empty(0, complex)
        seed_weights = np.r_[y_h[0].real, y_via.real]
        p = mesh.planes
        if len(p.h_u) or len(p.via_u):
            sheet, _ = _sheet_admittances(mesh, 0, cfg, mesh.ac_layer, mesh.ac_geom, mesh.coupling)
            d, length, plating, weight = p.via_params
            barrel = weight / _via_impedance_ohm_vec(
                0, d, length, plating, temp_c=cfg.ambient_temp_c
            )
            seed_weights = np.r_[sheet.real, y_via.real, barrel.real]
        rhs = np.zeros((mesh.n_gnd_nodes, n_agg))
        rhs[agg_gnd_nodes, np.arange(n_agg)] = ~sweep.pattern.fixed[agg_gnd_nodes]
        sol, residual = sweep.solve_dc(seed_weights, rhs)
        local = sol
    else:
        if pattern is None:
            pattern = _build_frequency_pattern(
                mesh, cfg, use_cav=use_cav, include_ac_caps=freq_hz > 0
            )
        system = _frequency_system(
            mesh, freq_hz, agg_gnd_nodes, agg_cav_nodes, trace_stencils, cfg, pattern=pattern
        )
        y_h, y_via, y_decap, y_gc = system.y_h, system.y_via, system.y_decap, system.y_gc
        matrix, rhs, weights = system.matrix, system.rhs, system.weights
        if sweep is not None and freq_hz > 0:
            sol, local, residual = sweep.solve(matrix, rhs, weights, freq_hz)
        else:
            a, b = pattern.project(matrix, weights), pattern.restrict(rhs)
            if freq_hz == 0:
                x = ScaledLU(a.real).solve(b.real).astype(complex)
            else:
                x = ScaledLU(a).solve(b)
            sol, local = pattern.recover(x)
            residual = pattern.residual(matrix, weights, rhs, sol, local)

    v_gnd = sol[: mesh.n_gnd_nodes, :]
    v_cav = sol[mesh.n_gnd_nodes :, :] if use_cav else np.zeros((0, n_agg), dtype=np.complex128)

    # Recover branch currents (A per 1 A injected) for layer share & via/decap diagnostics.
    i_h = _horizontal_currents(mesh, local, y_h, freq_hz, trace_stencils, cfg)
    i_vias = (
        (local[mesh.via_u, :] - local[mesh.via_v, :]) * y_via[:, None]
        if len(mesh.via_u) > 0
        else np.zeros((0, n_agg), dtype=np.complex128)
    )
    i_decaps = (
        (mesh.decap_ports.incidence @ sol) * y_decap[:, None]
        if (use_cav and len(mesh.decap_u) > 0 and len(y_decap) > 0)
        else np.zeros((0, n_agg), dtype=np.complex128)
    )
    i_plane_c = (
        (sol[mesh.planes.cap_u] - sol[mesh.planes.cap_v]) * y_gc[:, None]
        if freq_hz
        else np.empty((0, n_agg), complex)
    )
    leakage = 0.0
    if not np.isfinite(residual) or not np.isfinite(sol).all():
        raise ValueError("Nonfinite return solution.")
    return v_gnd, v_cav, i_h, i_vias, i_decaps, i_plane_c, residual, leakage


# ---------------------------------------------------------------------------
# Field map downsampling & spatial profile helpers
# ---------------------------------------------------------------------------


def _cell_current_density(mesh: _GndMesh, i_h_col: np.ndarray) -> np.ndarray:
    """Average signed complex edge densities at cell centres before taking magnitudes."""
    if mesh.density_map is None:
        # The same endpoint areas and averaging counts apply to every frame.
        n = mesh.n_gnd_nodes
        offset = mesh.h_axis.astype(np.int64) * n
        rows = np.r_[offset + mesh.h_u, offset + mesh.h_v]
        cols = np.tile(np.arange(len(mesh.h_u)), 2)
        width = np.where(mesh.h_axis == 0, mesh.dy_mm, mesh.dx_mm)
        thickness = np.asarray(mesh.layer_thicknesses_m)[mesh.h_layer] * 1e3
        area = np.maximum(width * thickness, 1e-9)
        weights = 1.0 / (area[cols] * np.bincount(rows)[rows])
        mesh.density_map = csr_matrix(
            (weights.astype(complex), (rows, cols)), shape=(2 * n, len(mesh.h_u))
        )
    return (mesh.density_map @ i_h_col).reshape(2, mesh.n_gnd_nodes)


def _compute_2d_fields_for_freq(
    mesh: _GndMesh,
    v_gnd_col: np.ndarray,
    i_h_col: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Materialize dense fields only where spatial profiles or maps need them."""
    shape = mesh.active_mask.shape
    v_mag_mv = np.full(shape, np.nan)
    v_mag_mv[mesh.active_mask] = np.abs(v_gnd_col) * 1.0e3
    density = _cell_current_density(mesh, i_h_col)
    jx, jy = np.zeros((2, *shape), dtype=np.complex128)
    jx[mesh.active_mask], jy[mesh.active_mask] = density
    j_mag = np.where(mesh.active_mask, np.hypot(np.abs(jx), np.abs(jy)), np.nan)
    return v_mag_mv, j_mag, jx, jy


def _field_grid(
    mesh: _GndMesh, cfg: GndReturnScanConfig, candidates: tuple[_CachedViaMeta, ...] = ()
) -> dict[str, Any]:
    """Shared native grid. Sparse cell indices are row-major, with y increasing upwards."""
    return {
        "encoding": "base64-f32le",
        "channels": ["v_mv", "jx_re", "jx_im", "jy_re", "jy_im"],
        "nx": len(mesh.x_coords_mm),
        "ny": len(mesh.y_coords_mm),
        "origin_mm": [
            float(mesh.x_coords_mm[0] - mesh.dx_mm / 2),
            float(mesh.y_coords_mm[0] - mesh.dy_mm / 2),
        ],
        "dx_mm": mesh.dx_mm,
        "dy_mm": mesh.dy_mm,
        "antipad_mm": cfg.antipad_clearance_mm if cfg.subtract_foreign_via_antipads else None,
        "cells": {
            name: np.flatnonzero(mesh.active_mask[i]).tolist()
            for i, name in enumerate(mesh.layer_names)
        },
        "via_segments": [
            {
                "id": i,
                "x_mm": meta.via.x_mm,
                "y_mm": meta.via.y_mm,
                "from_layer": mesh.layer_names[seg.l_a],
                "to_layer": mesh.layer_names[seg.l_b],
                "candidate": i >= len(mesh.via_meta),
            }
            for i, meta in enumerate((*mesh.via_meta, *candidates))
            for seg in meta.segments
        ],
    }


def _pack_field_frame(
    mesh: _GndMesh,
    fields: tuple[np.ndarray, np.ndarray | None, np.ndarray, np.ndarray],
    via_currents: np.ndarray,
    candidates: tuple[_CachedViaMeta, ...] = (),
    added_currents: np.ndarray | None = None,
) -> dict[str, Any]:
    """Pack one 1 A excitation. Sum complex contacts per barrel segment before projection."""
    v, _, jx, jy = fields
    # Copper cell IDs are row-major within each layer. In the scan most
    # frames only need this packed order and never need a full board array.
    if v.ndim == 3:
        v, jx, jy = (a[mesh.active_mask] for a in (v, jx, jy))
    data = np.empty((len(v), 5), dtype="<f4")
    data[:, 0] = v
    data[:, 1], data[:, 2] = jx.real, jx.imag
    data[:, 3], data[:, 4] = jy.real, jy.imag
    layers = {}
    start = 0
    for i, name in enumerate(mesh.layer_names):
        end = start + np.count_nonzero(mesh.active_mask[i])
        layers[name] = base64.b64encode(data[start:end].ravel()).decode("ascii")
        start = end
    segments = [
        np.sum(current[seg.edge_start : seg.edge_end]) if current is not None else 0j
        for metas, current in ((mesh.via_meta, via_currents), (candidates, added_currents))
        for meta in metas
        for seg in meta.segments
    ]
    return {
        "layers": layers,
        "via_a": base64.b64encode(np.asarray(segments, dtype="<c8").tobytes()).decode("ascii"),
    }


def _downsample_grid_2d(
    arr: np.ndarray, max_dim: int = MAX_SNAPSHOT_DIM
) -> tuple[list[list[float | None]], int]:
    ny, nx = arr.shape
    step = max(1, int(math.ceil(max(ny, nx) / float(max_dim))))
    sub = arr[::step, ::step]
    rows = np.round(sub, 4).astype(object)
    rows[~np.isfinite(sub)] = None
    return rows.tolist(), step


def _extract_flow_vectors(
    mesh: _GndMesh,
    j_mag_layer: np.ndarray,
    jx_layer: np.ndarray,
    jy_layer: np.ndarray,
    max_vectors: int = 80,
) -> list[dict[str, float]]:
    """Sample representative return-current flow arrows on one copper layer."""
    ny, nx = j_mag_layer.shape
    valid = np.isfinite(j_mag_layer) & (j_mag_layer > 0.0)
    if not np.any(valid):
        return []
    peak_j = float(np.nanmax(j_mag_layer))
    if peak_j <= 1.0e-12:
        return []
    stride = max(1, int(math.ceil(math.sqrt(max(ny * nx, 1) / float(max_vectors)))))
    vecs: list[dict[str, float]] = []
    for r in range(stride // 2, ny, stride):
        for c in range(stride // 2, nx, stride):
            jm = float(j_mag_layer[r, c])
            if not math.isfinite(jm) or jm < 0.06 * peak_j:
                continue
            # Legacy static arrows use a common projection for both components.
            x, y = jx_layer[r, c], jy_layer[r, c]
            if abs(x.real) + abs(y.real) >= abs(x.imag) + abs(y.imag):
                vx, vy = float(x.real), float(y.real)
            else:
                vx, vy = float(x.imag), float(y.imag)
            norm = math.hypot(vx, vy)
            if norm <= 1.0e-12:
                continue
            vecs.append(
                {
                    "x_mm": round(float(mesh.x_coords_mm[c]), 2),
                    "y_mm": round(float(mesh.y_coords_mm[r]), 2),
                    "ux": round(vx / norm, 3),
                    "uy": round(vy / norm, 3),
                    "mag": round(jm, 3),
                }
            )
    vecs.sort(key=lambda item: -item["mag"])
    return vecs[:max_vectors]


def _sample_spatial_profile(
    mesh: _GndMesh,
    v_mag_mv: np.ndarray,
    j_mag: np.ndarray,
    path_pts_mm: Sequence[tuple[float, float]],
    n_samples: int = 44,
) -> tuple[list[float], list[float], list[float]]:
    """Sample ``(dist_mm, v_mv, j_a_mm2)`` along *path_pts_mm* (max across active GND layers)."""
    line = LineString(path_pts_mm)
    total_len = float(line.length)
    if total_len <= 1.0e-6:
        return [0.0], [0.0], [0.0]

    v_env = np.nanmax(np.where(np.isfinite(v_mag_mv), v_mag_mv, -1.0), axis=0)
    j_env = np.nanmax(np.where(np.isfinite(j_mag), j_mag, -1.0), axis=0)
    ny, nx = v_env.shape

    dists: list[float] = []
    vs: list[float] = []
    js: list[float] = []
    for k in range(n_samples):
        frac = k / float(max(n_samples - 1, 1))
        pt = line.interpolate(frac, normalized=True)
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        vv = float(v_env[r, c])
        jv = float(j_env[r, c])
        dists.append(round(frac * total_len, 3))
        vs.append(round(max(vv, 0.0), 4))
        js.append(round(max(jv, 0.0), 4))
    return dists, vs, js


# ---------------------------------------------------------------------------
# Main public solver entry point
# ---------------------------------------------------------------------------


def build_frequency_grid(
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 3.0e8,
    n_points: int = 33,
    *,
    include_dc: bool = True,
    extra_freqs_hz: Sequence[float] = (),
) -> list[float]:
    """Generate sorted frequency grid (DC + log-spaced AC points + optional resonance points)."""
    lo = max(float(f_min_hz), 1e-12)
    hi = float(f_max_hz)
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        raise ValueError("Expected a finite increasing AC frequency range.")
    n_ac = max(4, int(n_points) - (1 if include_dc else 0))
    ac_grid = np.geomspace(lo, hi, n_ac)
    freqs: list[float] = [0.0] if include_dc else []
    freqs.extend(float(f) for f in ac_grid)
    for ef in extra_freqs_hz:
        if lo <= float(ef) <= hi:
            freqs.append(float(ef))
    # Keep the exact cursor, SRFs and both endpoints even across narrow bands.
    return sorted(set(freqs))


@dataclass(slots=True)
class _ScanSetup:
    cfg: GndReturnScanConfig
    ident: GndNoiseIdentification
    aggressors: list[NoiseAggressorSpec]
    victims: list[NoiseVictimSpec]
    ref_anchor: dict[str, Any]
    mesh: _GndMesh
    agg_gnd_nodes: np.ndarray
    agg_cav_nodes: np.ndarray
    vic_gnd_nodes: np.ndarray
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]


def _prepare_scan(
    board: BoardGeometry,
    config: GndReturnScanConfig | None = None,
    *,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    discretization: BoardDiscretization | None = None,
    port_cache: GndPortCache | None = None,
) -> _ScanSetup:
    cfg = deepcopy(config) if config is not None else GndReturnScanConfig()
    identify = port_cache.identify if port_cache else auto_identify_gnd_noise_setup
    ident = identify(
        board,
        gnd_net=cfg.gnd_net,
        intent=intent,
        pinout=pinout,
        default_board_thickness_mm=cfg.default_board_thickness_mm,
    )
    if tracker := current_progressive_tracker():
        tracker.update_subprogress("mesh_ports", 0.5, "构建地回流网格与过孔连接")
    gnd_net = ident.primary_gnd_net

    aggressors = list(cfg.aggressors) if cfg.aggressors is not None else list(ident.aggressors)
    victims = list(cfg.victims) if cfg.victims is not None else list(ident.victims)
    decaps = list(cfg.decaps) if cfg.decaps is not None else list(ident.decaps)

    active_aggs = [a for a in aggressors if a.enabled]
    if not active_aggs:
        if aggressors:
            aggressors[0] = replace(aggressors[0], enabled=True)
            active_aggs = [aggressors[0]]
        else:
            raise ValueError("At least one aggressor port is required for GND return scan.")

    active_vics = [v for v in victims if v.enabled]
    if not active_vics and victims:
        victims[0].enabled = True
        active_vics = [victims[0]]

    ref_anchor = dict(ident.reference_anchor)
    if cfg.reference_point is not None:
        ref_anchor = {
            "label": "自定义参考地 (0V)",
            "refdes": "",
            "pin": "",
            "layer": cfg.reference_point[0],
            "x_mm": round(float(cfg.reference_point[1]), 3),
            "y_mm": round(float(cfg.reference_point[2]), 3),
        }

    mesh = _build_gnd_mesh(board, gnd_net, decaps, ref_anchor, cfg, discretization)

    # Map aggressor & victim ports onto active GND (and cavity) mesh nodes.
    agg_gnd_nodes_l: list[int] = []
    agg_cav_nodes_l: list[int] = []
    for agg in active_aggs:
        hit = _nearest_active_node(
            mesh.active_mask,
            mesh.node_id,
            mesh.layer_names,
            mesh.x_coords_mm,
            mesh.y_coords_mm,
            agg.layer,
            agg.x_mm,
            agg.y_mm,
        )
        if hit is None:
            raise ValueError(f"Could not bind aggressor {agg.port_id!r} to active GND copper.")
        g_idx, li, r_a, c_a = hit
        agg_gnd_nodes_l.append(g_idx)
        # Do not return a named supply excitation through an unrelated rail.
        power = agg.associated_net
        if _is_dc_supply_rail_net(board, power) and power not in mesh.planes.rails:
            agg_cav_nodes_l.append(-1)
        else:
            agg_cav_nodes_l.append(mesh.planes.port(li, r_a, c_a, power))
    agg_gnd_nodes = np.array(agg_gnd_nodes_l, dtype=np.int32)
    agg_cav_nodes = np.array(agg_cav_nodes_l, dtype=np.int32)

    vic_gnd_nodes_l: list[int] = []
    for vic in active_vics:
        hit = _nearest_active_node(
            mesh.active_mask,
            mesh.node_id,
            mesh.layer_names,
            mesh.x_coords_mm,
            mesh.y_coords_mm,
            vic.layer,
            vic.x_mm,
            vic.y_mm,
        )
        if hit is None:
            raise ValueError(f"Could not bind victim {vic.port_id!r} to active GND copper.")
        vic_gnd_nodes_l.append(hit[0])
    vic_gnd_nodes = np.array(vic_gnd_nodes_l, dtype=np.int32)

    if tracker:
        tracker.update_subprogress("mesh_ports", 0.96, "映射激励端口与走线互感")
    trace_stencils = _build_trace_mutual_stencils(mesh, active_aggs)

    return _ScanSetup(
        cfg,
        ident,
        aggressors,
        victims,
        ref_anchor,
        mesh,
        agg_gnd_nodes,
        agg_cav_nodes,
        vic_gnd_nodes,
        trace_stencils,
    )


class _BandSweep:
    """A frequency-local LU preconditioner; never share mutable SuperLU state.

    A change in capacitance or skin depth can make a neighbour a poor
    preconditioner. Bound each attempt to one short GMRES cycle, check every
    physical RHS, then refactor the *current* system on any failure.
    """

    def __init__(self, pattern):
        self.pattern = pattern
        self.factor = self.previous = None
        self.anchors = []
        self.fallbacks = []
        self.reused = 0

    def solve(self, matrix, rhs, weights, freq):
        pat = self.pattern
        a, b = pat.project(matrix, weights), pat.restrict(rhs)
        if self.factor is not None:
            pre = LinearOperator(a.shape, matvec=self.factor.solve, dtype=a.dtype)
            x = np.empty_like(b)
            for j in range(b.shape[1]):
                x[:, j], info = gmres(
                    a, b[:, j], M=pre, x0=self.previous[:, j],
                    rtol=2e-12, atol=1e-14, restart=8, maxiter=1,
                )
                if info < 0:
                    break
            else:
                # Positive info only means the one-cycle iteration budget was
                # spent. The global 2-norm grows with the lattice. Refine close
                # candidates once, then require the *physical* KCL for every RHS.
                defect = b - a @ x
                if np.max(np.abs(defect)) < 1e-9:
                    x += self.factor.solve(defect)
                    sol, local = pat.recover(x)
                    residual = pat.residual(matrix, weights, rhs, sol, local)
                    if np.isfinite(sol).all() and residual < 5e-13:
                        self.previous = x
                        self.reused += 1
                        return sol, local, residual
            self.fallbacks.append(freq)
        self.factor = ScaledLU(a)
        self.anchors.append(freq)
        self.previous = self.factor.solve(b)
        sol, local = pat.recover(self.previous)
        return sol, local, pat.residual(matrix, weights, rhs, sol, local)


@dataclass(slots=True)
class _FrequencyPoint:
    voltage: np.ndarray
    horizontal: np.ndarray
    vias: np.ndarray
    z_loop: np.ndarray
    z_gnd: np.ndarray
    z_transfer: np.ndarray
    decap_share: float
    plane_share: float
    residual: float
    leakage: float


def _frequency_point(state, freq, sweep):
    mesh, cfg, agg_gnd, agg_cav, victims, stencils, ac_pattern = state
    values = _assemble_and_solve_frequency(
        mesh, freq, agg_gnd, agg_cav, stencils, cfg,
        pattern=ac_pattern if freq else None, sweep=sweep,
    )
    voltage, cavity, horizontal, vias, decaps, plane, residual, leakage = values
    # Retain only the fields for the primary excitation, plus the projected
    # port matrices. Never return a view pinning a multi-RHS solution.
    ports = np.arange(len(agg_gnd))
    z_gnd = voltage[agg_gnd, ports]
    z_loop = z_gnd.copy()
    if mesh.has_cavity and freq > 0:
        coupled = agg_cav >= mesh.n_gnd_nodes
        z_loop[coupled] -= cavity[agg_cav[coupled] - mesh.n_gnd_nodes, ports[coupled]]
    return _FrequencyPoint(
        voltage[:, 0].copy(), horizontal[:, 0].copy(), vias[:, 0].copy(),
        z_loop, z_gnd, voltage[victims, :],
        min(100.0, 100.0 * float(np.sum(np.abs(decaps[:, 0])))),
        min(100.0, 100.0 * float(np.sum(np.abs(plane[:, 0])))),
        residual, leakage,
    )


def _solve_frequency_band(state, frequencies, *, rows=None):
    # Explicit "direct" is the reproducible reference, including in parallel.
    use_gmres = state[1].sweep_solver == "auto" and state[-1] is not None
    sweep = _BandSweep(state[-1]) if use_gmres else None
    points = []
    for index, f in enumerate(frequencies):
        check_solver_cancelled()
        point = _frequency_point(state, f, sweep if f else None)
        if rows is not None:
            # Keep only small port matrices and diagnostics in the reply.
            np.concatenate(
                (point.voltage, point.horizontal, point.vias), out=rows[index]
            )
            point.voltage = point.horizontal = point.vias = np.empty(0, complex)
        points.append(point)
    if sweep is None:
        return points, [], [], 0
    return points, sweep.anchors, sweep.fallbacks, sweep.reused


def _write_frequency_band(args, batch):
    state, layout = args
    rows = layout.writer(batch[0][0], len(batch))
    return _solve_frequency_band(state, (f for _, f in batch), rows=rows)


def _run_serial_sweep_worker(args, payload, emit=None):
    """Run stateful Krylov/serial sweep (with adaptive refinement) in a killable worker."""
    state, layout = args
    frequencies_hz, n_f, use_krylov = payload
    frequencies_hz = list(frequencies_hz)
    n_agg = len(state[2])
    rows = layout.writer(0, n_f) if layout is not None else None
    sweep = KrylovSweep(state[-1]) if (use_krylov and state[-1] is not None) else None
    points = []
    z_self_loop = np.zeros((n_f, n_agg), dtype=np.complex128)
    worst_residual = 0.0
    fi = 0
    while fi < len(frequencies_hz):
        pending = frequencies_hz[fi:]
        for freq in pending:
            check_solver_cancelled()
            if emit is not None:
                emit(("start", fi, freq))
            point = _frequency_point(state, freq, sweep)
            z_self_loop[fi] = point.z_loop
            worst_residual = max(worst_residual, point.residual)
            if rows is not None:
                np.concatenate(
                    (point.voltage, point.horizontal, point.vias), out=rows[fi]
                )
                point.voltage = point.horizontal = point.vias = np.empty(0, complex)
            points.append(point)
            fi += 1
            if emit is not None:
                emit(("point", freq, point, fi, len(frequencies_hz)))
        check_solver_cancelled()
        if fi < n_f and worst_residual <= 1e-7:
            frequencies_hz.extend(peak_samples(frequencies_hz, z_self_loop[:fi], n_f - fi))
        if emit is not None:
            emit(("flush", n_f if fi < len(frequencies_hz) else fi))
    return (
        frequencies_hz,
        points,
        sweep.max_rank if sweep else 0,
        list(sweep.anchors) if sweep else [],
        list(sweep.fallbacks) if sweep else [],
        sweep.reduced if sweep else 0,
    )


def _dispatch_frequency_bands(executor, state, frequencies, *, on_band=None):
    mesh = state[0]
    n = state[-1].n if state[-1] is not None else mesh.n_gnd_nodes
    work_size = n * len(frequencies)
    if executor.plan(len(frequencies), work_size).backend != "process":
        return executor.map_batches(
            _solve_frequency_band, state, frequencies, work_size=work_size,
            on_batch_done=on_band,
        )
    nv = mesh.n_gnd_nodes
    nh = nv + len(mesh.h_u)

    def notify(indexed, result):
        # Only inspect the completed port data in the pipe, not shared field
        # rows: they remain off limits until every worker has succeeded.
        on_band([f for _, f in indexed], result)

    with shared_complex_rows(len(frequencies), nh + len(mesh.via_u)) as (layout, rows):
        bands = executor.map_batches(
            _write_frequency_band, (state, layout), enumerate(frequencies), work_size=work_size,
            on_batch_done=notify if on_band is not None else None,
        )
        points = (point for band, *_ in bands for point in band)
        for point, row in zip(points, rows, strict=True):
            point.voltage, point.horizontal, point.vias = row[:nv], row[nv:nh], row[nh:]
        return bands


def _emit_immutable_delta(
    tracker: Any, item_key: str, patch: Mapping[str, Any], **kwargs: Any
) -> int:
    try:
        return tracker.emit_delta(item_key, patch, immutable=True, **kwargs)
    except TypeError:
        return tracker.emit_delta(item_key, patch, **kwargs)


def _estimate_superlu_worker_mb(unknowns: int, n_agg: int) -> int:
    """Estimate per-worker RSS (MiB) for complex128 2.5D SuperLU factorization.

    Sparse 2D/2.5D planar systems experience ``O(N^1.25)``-scale L/U fill-in
    under COLAMD with complex128 entries and panel workspace (~730 MiB at 20k
    unknowns and ~1,080 MiB at 30k unknowns, plus multi-RHS buffers).
    """
    n = max(1, int(unknowns))
    n_rhs = max(1, int(n_agg))
    fill_bytes = int(2200.0 * (float(n) ** 1.25))
    linear_bytes = n * (1536 + 160 * n_rhs)
    return 192 + (fill_bytes + linear_bytes) // (1024 * 1024)


def _parallel_direct_max_workers(budget: Any | None) -> int:
    """Cap concurrent complex128 SuperLU direct workers (<=4 normal, <=6 perf)."""
    return 6 if budget is not None else 4


class _ScanProgress:
    """Keep port values only. Krylov anchors, worker bands and peak probes may
    arrive out of order: sort within a patch, never change the solver's order.
    """

    def __init__(self, tracker, mesh, net, frequencies):
        self.tracker = tracker
        self.done = 0
        self.pending: list[tuple[float, complex, float]] = []
        _emit_immutable_delta(
            tracker,
            "mesh_ports",
            {
                "gnd_net": net,
                "active_gnd_cells": mesh.n_gnd_nodes,
                "active_cavity_cells": len(mesh.planes.coords),
                "dx_mm": mesh.dx_mm, "dy_mm": mesh.dy_mm,
                "frequencies_hz": list(frequencies),
            },
            stage_id="mesh_ports", mark_stage_done=True,
        )
        tracker.update_subprogress("freq_batch", 0.0, "准备频域矩阵")
        record_progress_hook("mesh_ports", mesh.n_gnd_nodes)

    def add(self, freq, point):
        peak = float(np.max(np.abs(point.z_transfer), initial=0.0))
        self.pending.append((float(freq), point.z_loop[0], peak))
        self.done += 1

    def flush(self, total):
        if not self.pending:
            return
        ordered = sorted(self.pending, key=lambda row: row[0])
        self.pending.clear()
        z = np.array([row[1] for row in ordered])

        # Match the published impedance component curve precision and convention.
        def mohms(values):
            return [round(float(v * 1e3), 4) for v in values]

        self.tracker.update_subprogress(
            "freq_batch", self.done / total, f"已完成 {self.done}/{total} 个频点",
            self.done, total,
        )
        _emit_immutable_delta(
            self.tracker,
            "freq_batch",
            {
                "frequencies_hz": [row[0] for row in ordered],
                "z_self_loop_mohm": mohms(np.abs(z)),
                "r_eff_mohm": mohms(np.maximum(z.real, 0.0)),
                "xl_mohm": mohms(np.maximum(z.imag, 0.0)),
                "xc_mohm": mohms(np.maximum(-z.imag, 0.0)),
                "peak_transfer_mohm": mohms(row[2] for row in ordered),
                "completed_freqs": self.done, "total_freqs": total,
            },
        )


@sweep_threads.limit()
def solve_gnd_return_noise_scan(
    board: BoardGeometry,
    config: GndReturnScanConfig | None = None,
    *,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    discretization: BoardDiscretization | None = None,
    port_cache: GndPortCache | None = None,
) -> GndReturnScanResult:
    """Run full 2.5D ``R(f) + j*omega*L + j*omega*C`` copper GND return and noise coupling scan."""
    tracker = current_progressive_tracker()
    check_solver_cancelled()
    if tracker is not None:
        tracker.update_subprogress("mesh_ports", 0.0, "识别端口与去耦电容")
    setup = _prepare_scan(
        board, config, intent=intent, pinout=pinout, discretization=discretization,
        port_cache=port_cache,
    )
    cfg, ident, mesh = setup.cfg, setup.ident, setup.mesh
    ref_anchor, gnd_net = setup.ref_anchor, ident.primary_gnd_net
    aggressors, victims = setup.aggressors, setup.victims
    active_aggs = [a for a in aggressors if a.enabled]
    active_vics = [v for v in victims if v.enabled]
    agg_gnd_nodes, agg_cav_nodes = setup.agg_gnd_nodes, setup.agg_cav_nodes
    vic_gnd_nodes, trace_stencils = setup.vic_gnd_nodes, setup.trace_stencils
    # Enrich frequency sweep grid with exact analytical decap SRFs (capped to <= 6 extra points)
    # so series resonance dips are never missed between coarse log grid steps.
    srf_extras: list[float] = []
    if cfg.include_decaps:
        for cap in mesh.decap_specs:
            f_srf = cap.srf_hz
            if cfg.f_min_hz <= f_srf <= cfg.f_max_hz:
                srf_extras.append(f_srf)
    srf_extras = sorted(set(srf_extras))[:6]
    if cfg.cursor_freq_hz is not None and cfg.cursor_freq_hz > 0.0:
        srf_extras.append(float(cfg.cursor_freq_hz))

    ref_label = mesh.dc_labels[mesh.ref_gnd_nodes[0]]
    floating = mesh.dc_labels != ref_label
    unreferenced = [
        a.port_id for a, node in zip(active_aggs, agg_gnd_nodes, strict=True) if floating[node]
    ]
    floating_victims = [
        v.port_id for v, node in zip(active_vics, vic_gnd_nodes, strict=True) if floating[node]
    ]
    dc_valid = not unreferenced and not floating_victims
    frequencies_hz = build_frequency_grid(
        cfg.f_min_hz,
        cfg.f_max_hz,
        cfg.n_points,
        include_dc=cfg.include_dc and dc_valid,
        extra_freqs_hz=srf_extras,
    )
    if cfg.sweep_solver not in ("auto", "direct", "krylov"):
        raise ValueError("Unknown sweep_solver.")
    if not 0 <= cfg.max_refinement_points <= 32:
        raise ValueError("Expected 0 to 32 refinement points.")
    original_count = len(frequencies_hz)
    n_f = original_count + cfg.max_refinement_points
    check_solver_cancelled()
    progress = _ScanProgress(tracker, mesh, gnd_net, frequencies_hz) if tracker else None
    n_agg = len(active_aggs)
    n_vic = len(active_vics)
    n_layers = len(mesh.layer_names)

    # Storage across frequencies.
    z_self_loop = np.zeros((n_f, n_agg), dtype=np.complex128)
    z_self_gnd = np.zeros((n_f, n_agg), dtype=np.complex128)
    z_transfer_gnd = np.zeros((n_f, n_vic, n_agg), dtype=np.complex128)

    layer_share_pct = np.zeros((n_f, n_layers), dtype=np.float64)
    via_share_pct = np.zeros(n_f, dtype=np.float64)
    decap_share_pct = np.zeros(n_f, dtype=np.float64)
    plane_cap_share_pct = np.zeros(n_f, dtype=np.float64)

    # Retain only the primary excitation, never the full multi-port solve arrays.
    primary_v_cols: list[np.ndarray] = []
    primary_ih_cols: list[np.ndarray] = []
    primary_via_cols: list[np.ndarray] = []

    # Build fixed sparsity patterns once and reuse across all 33~45 frequency points.
    ac_pattern = (
        _build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
        if any(f > 0.0 for f in frequencies_hz)
        else None
    )
    unknowns = ac_pattern.n if ac_pattern is not None else mesh.n_gnd_nodes
    worker_mb = _estimate_superlu_worker_mb(unknowns, n_agg)
    field_width = mesh.n_gnd_nodes + len(mesh.h_u) + len(mesh.via_u)
    shared_mb = (1024 * unknowns + 16 * n_f * field_width) // (1024 * 1024)
    perf_budget = current_performance_budget()
    executor = ParallelSweepExecutor(
        thread_threshold=500 * original_count,
        max_workers=_parallel_direct_max_workers(perf_budget),
        worker_memory_mb=worker_mb,
        shared_memory_mb=shared_mb,
        max_blas_threads=1,
        uniform_cost=True,
    )
    plan = executor.plan(original_count, unknowns * original_count)
    # Multiple independent complex RHS consume the bounded Galerkin basis
    # quickly. On broad bands a failed projection then pays for both the
    # reduction and a fresh LU. Factor once per point for the entire RHS block
    # when independent workers are available. Keep narrow-band LU reuse.
    ac_min = min((f for f in frequencies_hz if f > 0), default=0)
    narrow_band = ac_min > 0 and max(frequencies_hz) <= 1.25 * ac_min
    parallel_direct = (
        cfg.sweep_solver == "auto"
        and not narrow_band
        and n_agg >= 4
        and unknowns >= 2_000
        and plan.backend == "process"
        and plan.workers > 1
    )
    prefer_krylov = (
        ac_pattern is not None
        and (
            cfg.sweep_solver == "krylov"
            or (
                cfg.sweep_solver == "auto"
                and not parallel_direct
                and original_count >= 7
                and (
                    (ac_pattern.n >= 2_000 and not narrow_band)
                    or (plan.workers == 1 and ac_pattern.n >= 512)
                )
            )
        )
    )
    parallel = (
        not prefer_krylov
        and cfg.sweep_solver != "krylov"
        and (executor.budget is not None or plan.backend == "process")
        and plan.backend != "serial"
    )
    use_krylov = (
        not parallel
        and ac_pattern is not None
        and (
            prefer_krylov
            or (cfg.sweep_solver == "auto" and ac_pattern.n >= 512 and original_count >= 7)
        )
    )
    sweep = None
    if use_krylov:
        # Enrich first at widely separated frequencies, then reuse across the interior.
        ac = [f for f in frequencies_hz if f > 0]
        anchors = [ac[0], ac[len(ac) // 2], ac[-1]]
        frequencies_hz = ([0.0] if frequencies_hz[0] == 0 else []) + list(
            dict.fromkeys(anchors + ac)
        )
    band_config = replace(cfg, sweep_solver="direct") if parallel_direct else cfg
    state = (
        mesh, band_config, agg_gnd_nodes, agg_cav_nodes, vic_gnd_nodes, trace_stencils, ac_pattern
    )
    anchors_used, fallbacks, reused = [], [], 0
    krylov_rank, reduced_points = 0, 0
    worst_residual = worst_leakage = 0.0
    fi = 0

    def _record_point(idx, point):
        nonlocal worst_residual, worst_leakage
        worst_residual = max(worst_residual, point.residual)
        worst_leakage = max(worst_leakage, point.leakage)
        primary_v_cols.append(point.voltage)
        primary_ih_cols.append(point.horizontal)
        primary_via_cols.append(point.vias)
        z_self_loop[idx], z_self_gnd[idx] = point.z_loop, point.z_gnd
        z_transfer_gnd[idx] = point.z_transfer
        if len(mesh.h_u):
            sums = np.bincount(
                mesh.h_layer, weights=np.abs(point.horizontal), minlength=n_layers
            ).astype(np.float64)
            total = float(np.sum(sums))
            if total > 1.0e-18:
                layer_share_pct[idx] = 100.0 * (sums / total)
        via_share_pct[idx] = min(100.0, 100.0 * float(np.sum(np.abs(point.vias))))
        decap_share_pct[idx] = point.decap_share
        plane_cap_share_pct[idx] = point.plane_share

    # Adaptive refinement appends new points; dispatch only those, never the
    # original grid twice. Each band and the parent preserve the input order.
    def report_band(freqs, band):
        for freq, point in zip(freqs, band[0], strict=True):
            progress.add(freq, point)
        if progress.done < len(frequencies_hz):
            progress.flush(n_f)

    def serial_points(freqs):
        for freq in freqs:
            check_solver_cancelled()
            if tracker:
                tracker.update_subprogress(
                    "freq_batch",
                    fi / n_f,
                    f"正在求解第 {fi + 1} 个频点 · {_format_freq_label(freq)}",
                )
            yield _frequency_point(state, freq, sweep)

    killable_serial = (
        not parallel and (current_cancel.get() is not None or executor.timeout_s is not None)
    )
    if killable_serial:
        nv = mesh.n_gnd_nodes
        nh = nv + len(mesh.h_u)

        def on_stream(event):
            kind = event[0]
            if kind == "start":
                _, idx, freq = event
                if tracker:
                    tracker.update_subprogress(
                        "freq_batch",
                        idx / n_f,
                        f"正在求解第 {idx + 1} 个频点 · {_format_freq_label(freq)}",
                    )
            elif kind == "point":
                _, freq, point, done_count, total_now = event
                if progress is not None:
                    progress.add(freq, point)
                    if len(progress.pending) >= 2 and done_count < total_now:
                        progress.flush(n_f)
            elif kind == "flush":
                _, denom = event
                if progress is not None:
                    progress.flush(denom)

        with shared_complex_rows(n_f, nh + len(mesh.via_u)) as (layout, rows):
            (
                frequencies_hz,
                solved_points,
                krylov_rank,
                anchors_used,
                fallbacks,
                reduced_points,
            ) = executor.run_streaming(
                _run_serial_sweep_worker,
                (state, layout),
                (frequencies_hz, n_f, use_krylov),
                on_progress=on_stream,
            )
            for idx, point in enumerate(solved_points):
                row = rows[idx]
                point.voltage, point.horizontal, point.vias = row[:nv], row[nv:nh], row[nh:]
                _record_point(idx, point)
            fi = len(solved_points)
    else:
        if use_krylov:
            sweep = KrylovSweep(ac_pattern)
        while fi < len(frequencies_hz):
            pending = frequencies_hz[fi:]
            if parallel:
                bands = _dispatch_frequency_bands(
                    executor, state, pending, on_band=report_band if progress is not None else None,
                )
                for _, anchors, failed, hits in bands:
                    anchors_used.extend(anchors)
                    fallbacks.extend(failed)
                    reused += hits
                points = (point for band, *_ in bands for point in band)
            else:
                points = serial_points(pending)

            for point in points:
                _record_point(fi, point)
                if progress is not None and not parallel:
                    progress.add(frequencies_hz[fi], point)
                    if len(progress.pending) >= 2 and fi + 1 < len(frequencies_hz):
                        progress.flush(n_f)
                fi += 1
            check_solver_cancelled()
            if fi < n_f and worst_residual <= 1e-7:
                frequencies_hz.extend(peak_samples(frequencies_hz, z_self_loop[:fi], n_f - fi))
            # Until refinement stops the only safe denominator is the upper bound.
            # Report the actual count on the final band, even if no peak was added.
            if progress is not None:
                progress.flush(n_f if fi < len(frequencies_hz) else fi)
        if sweep is not None:
            krylov_rank = sweep.max_rank
            anchors_used = list(sweep.anchors)
            fallbacks = list(sweep.fallbacks)
            reduced_points = sweep.reduced

    if tracker is not None:
        tracker.finish_stage("freq_batch")
        tracker.start_stage("gnd_scan_full")
        record_progress_hook("freq_batch", fi)
    check_solver_cancelled()

    order = np.argsort(frequencies_hz)
    n_f = len(order)
    frequencies_hz = [frequencies_hz[i] for i in order]
    z_self_loop, z_self_gnd = z_self_loop[order], z_self_gnd[order]
    z_transfer_gnd = z_transfer_gnd[order]
    layer_share_pct, via_share_pct = layer_share_pct[order], via_share_pct[order]
    decap_share_pct, plane_cap_share_pct = decap_share_pct[order], plane_cap_share_pct[order]
    primary_v_cols = [primary_v_cols[i] for i in order]
    primary_ih_cols = [primary_ih_cols[i] for i in order]
    primary_via_cols = [primary_via_cols[i] for i in order]

    # --- Extract Impedance Components & Characteristic Resonance Markers ---
    z0 = z_self_loop[:, 0]
    r_eff_mohm = np.maximum(np.real(z0), 0.0) * 1.0e3
    x_im_mohm = np.imag(z0) * 1.0e3
    xl_mohm = np.maximum(x_im_mohm, 0.0)
    xc_mohm = np.maximum(-x_im_mohm, 0.0)
    z_mag_mohm = np.abs(z0) * 1.0e3

    # Interpolate the first inductive crossing. A capacitive reactance is not an RL crossing.
    z0_gnd = z_self_gnd[:, 0]
    rl_cross_idx: int | None = None
    for fi in range(n_f):
        if frequencies_hz[fi] <= 0.0:
            continue
        if z0_gnd[fi].imag >= max(z0_gnd[fi].real, 1.0e-12):
            rl_cross_idx = fi
            break
    rl_crossover_hz = None
    if rl_cross_idx is not None and rl_cross_idx > 0:
        j = rl_cross_idx
        d = z0_gnd.imag - z0_gnd.real
        if d[j - 1] < 0 <= d[j]:
            lo = frequencies_hz[j - 1]
            hi = frequencies_hz[j]
            rl_crossover_hz = float(lo - d[j - 1] * (hi - lo) / (d[j] - d[j - 1]))
    if rl_cross_idx is None:
        rl_cross_idx = n_f // 2  # display sample only

    # Find decoupling series self-resonance dip (local minimum of |Z_loop| above 100 kHz).
    srf_idx: int | None = None
    ac_indices = [i for i, f in enumerate(frequencies_hz) if f >= 1.0e5]
    if len(ac_indices) >= 3 and (cfg.include_decaps and len(mesh.decap_specs) > 0):
        best_dip_val = math.inf
        for k in range(1, len(ac_indices) - 1):
            i_prev, i_cur, i_next = ac_indices[k - 1], ac_indices[k], ac_indices[k + 1]
            if (
                z_mag_mohm[i_cur] <= z_mag_mohm[i_prev]
                and z_mag_mohm[i_cur] <= z_mag_mohm[i_next]
                and z_mag_mohm[i_cur] < best_dip_val
            ):
                best_dip_val = float(z_mag_mohm[i_cur])
                srf_idx = i_cur

    # Find highest impedance peak (parallel anti-resonance or high-frequency peak).
    peak_idx = int(np.argmax(z_mag_mohm))
    # Prefer true local maximum (anti-resonance) if one exists above 1 MHz.
    anti_idx: int | None = None
    hi_indices = [i for i, f in enumerate(frequencies_hz) if f >= 5.0e5]
    if len(hi_indices) >= 3:
        best_pk = -1.0
        for k in range(1, len(hi_indices) - 1):
            i_prev, i_cur, i_next = hi_indices[k - 1], hi_indices[k], hi_indices[k + 1]
            if (
                z_mag_mohm[i_cur] > z_mag_mohm[i_prev]
                and z_mag_mohm[i_cur] >= z_mag_mohm[i_next]
                and z_mag_mohm[i_cur] > best_pk
            ):
                best_pk = float(z_mag_mohm[i_cur])
                anti_idx = i_cur
    res_peak_idx = anti_idx if anti_idx is not None else peak_idx
    res_peak_hz = float(frequencies_hz[res_peak_idx])

    # --- Curve Group 3: Noise Injection Spectrum & Victim Coupling + t_r Parameter Sweep ---
    inj_current_a = np.zeros((n_f, n_agg), dtype=np.float64)
    for m, agg in enumerate(active_aggs):
        for fi, freq in enumerate(frequencies_hz):
            inj_current_a[fi, m] = noise_spectrum_current_a(agg, freq)

    # Victim noise voltage spectrum (mV): RSS across active aggressors + per-pair breakdown.
    vic_noise_mv = np.zeros((n_f, n_vic), dtype=np.float64)
    pair_noise_mv = np.zeros((n_f, n_vic, n_agg), dtype=np.float64)
    for j in range(n_vic):
        for m in range(n_agg):
            pair_noise_mv[:, j, m] = np.abs(z_transfer_gnd[:, j, m]) * inj_current_a[:, m] * 1.0e3
        vic_noise_mv[:, j] = np.sqrt(np.sum(pair_noise_mv[:, j, :] ** 2, axis=1))

    balance_passed = worst_residual <= 1e-7 and worst_leakage <= 1e-4
    tr_grid_ns = [0.25, 0.5, 1.0, 2.0, 3.5, 5.0, 10.0, 20.0, 50.0]
    time_domain, tr_peaks = bounce_sweep(
        frequencies_hz, z_transfer_gnd, active_aggs, active_vics, tr_grid_ns, balance_passed
    )
    waves = {(w["aggressor_id"], w["victim_id"]): w for w in time_domain["waveforms"]}
    # Coupling matrix (all active Aggressor x Victim pairs ranked worst-first).
    coupling_matrix: list[dict[str, Any]] = []
    for j, vic in enumerate(active_vics):
        for m, agg in enumerate(active_aggs):
            z_ji_mohm = np.abs(z_transfer_gnd[:, j, m]) * 1.0e3
            z_dc_mohm = float(z_ji_mohm[0])
            z_pk_i = int(np.argmax(z_ji_mohm))
            v_pk_i = int(np.argmax(pair_noise_mv[:, j, m]))
            spectral_peak = float(pair_noise_mv[v_pk_i, j, m])
            wave = waves.get((agg.port_id, vic.port_id))
            peak_v_mv = wave["peak_abs_mv"] if wave else spectral_peak
            ratio = peak_v_mv / max(vic.noise_budget_mv, 1.0e-3)
            severity = "error" if ratio >= 1.5 else ("warn" if ratio >= 1.0 else "ok")
            coupling_matrix.append(
                {
                    "aggressor_id": agg.port_id,
                    "aggressor_label": agg.label,
                    "victim_id": vic.port_id,
                    "victim_label": vic.label,
                    "victim_kind": vic.kind,
                    "z_dc_mohm": round(z_dc_mohm, 3) if frequencies_hz[0] == 0 else None,
                    "z_peak_mohm": round(float(z_ji_mohm[z_pk_i]), 3),
                    "z_peak_freq_mhz": round(float(frequencies_hz[z_pk_i]) * 1.0e-6, 3),
                    "peak_noise_mv": float(peak_v_mv),
                    "peak_method": "periodic_irfft" if wave else "spectral_envelope",
                    "peak_time_ns": wave["peak_time_ns"] if wave else None,
                    "peak_to_peak_mv": wave["peak_to_peak_mv"] if wave else None,
                    "spectral_peak_mv": spectral_peak,
                    "spectral_peak_freq_mhz": frequencies_hz[v_pk_i] * 1e-6,
                    "peak_noise_freq_mhz": None if wave else frequencies_hz[v_pk_i] * 1e-6,
                    "budget_mv": round(vic.noise_budget_mv, 2),
                    "severity_level": severity,
                }
            )
    coupling_matrix.sort(key=lambda row: (-float(row["peak_noise_mv"]), -float(row["z_peak_mohm"])))

    # Independent sources: compare their actual time peaks, without assuming phase locking.
    tr_series: list[dict[str, Any]] = []
    for j, vic in enumerate(active_vics):
        vals_tr = [round(float(x), 5) for x in tr_peaks[:, j]]
        if not waves:
            vals_tr = [round(float(np.max(vic_noise_mv[:, j])), 5)] * len(tr_grid_ns)
        tr_series.append(
            {
                "id": vic.port_id,
                "label": vic.label,
                "unit": "mV",
                "values": vals_tr,
                "budget_mv": round(vic.noise_budget_mv, 2),
            }
        )

    # --- Select Key Field Snapshot Indices & Spatial Profile Curves ---
    cursor_idx = res_peak_idx
    if cfg.cursor_freq_hz is not None:
        cursor_idx = int(np.argmin([abs(f - float(cfg.cursor_freq_hz)) for f in frequencies_hz]))

    snapshot_indices = sorted(
        {
            0,
            rl_cross_idx,
            res_peak_idx,
            cursor_idx,
            *([] if srf_idx is None else [srf_idx]),
            n_f - 1,
        }
    )

    # Spatial profile path: primary aggressor trace if present, else aggressor -> worst victim.
    worst_vic = (
        next(
            (
                v
                for v in active_vics
                if coupling_matrix and v.port_id == coupling_matrix[0]["victim_id"]
            ),
            active_vics[0],
        )
        if active_vics
        else None
    )
    if len(active_aggs[0].trace_path_mm) >= 2:
        profile_path = list(active_aggs[0].trace_path_mm)
        profile_label = f"沿高速/开关走线 {active_aggs[0].associated_net} 投影路径"
    elif (
        worst_vic is not None
        and math.hypot(worst_vic.x_mm - active_aggs[0].x_mm, worst_vic.y_mm - active_aggs[0].y_mm)
        > 0.5
    ):
        profile_path = [
            (active_aggs[0].x_mm, active_aggs[0].y_mm),
            (worst_vic.x_mm, worst_vic.y_mm),
        ]
        profile_label = f"{active_aggs[0].label} → {worst_vic.label}"
    else:
        profile_path = [
            (active_aggs[0].x_mm, active_aggs[0].y_mm),
            (float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])),
        ]
        profile_label = f"{active_aggs[0].label} → 参考地"

    snapshots_by_key: dict[str, Any] = {}
    profile_v_series: list[dict[str, Any]] = []
    profile_j_series: list[dict[str, Any]] = []
    profile_dists_mm: list[float] = []

    profile_pick = [0, rl_cross_idx, res_peak_idx]
    # Keep unique order while preserving up to 3 representative curves.
    profile_pick_unique: list[int] = []
    for idx in profile_pick:
        if idx not in profile_pick_unique:
            profile_pick_unique.append(idx)

    frames = []
    for fi in range(n_f):
        if fi in snapshot_indices:
            fields = _compute_2d_fields_for_freq(mesh, primary_v_cols[fi], primary_ih_cols[fi])
        else:
            jx, jy = _cell_current_density(mesh, primary_ih_cols[fi])
            fields = (np.abs(primary_v_cols[fi]) * 1e3, None, jx, jy)
        frames.append(_pack_field_frame(mesh, fields, primary_via_cols[fi]))
        if fi not in snapshot_indices:
            continue
        freq_val = float(frequencies_hz[fi])
        v_mv_3d, j_3d, jx_3d, jy_3d = fields
        layers_snap: dict[str, Any] = {}
        snap_step = 1
        for li, lname in enumerate(mesh.layer_names):
            v_grid, step_v = _downsample_grid_2d(v_mv_3d[li])
            j_grid, _ = _downsample_grid_2d(j_3d[li])
            snap_step = step_v
            v_fin = v_mv_3d[li][np.isfinite(v_mv_3d[li])]
            j_fin = j_3d[li][np.isfinite(j_3d[li])]
            layers_snap[lname] = {
                "v_mv": v_grid,
                "j_a_mm2": j_grid,
                "v_max_mv": round(float(np.max(v_fin)), 4) if len(v_fin) else 0.0,
                "j_max_a_mm2": round(float(np.max(j_fin)), 4) if len(j_fin) else 0.0,
                "vectors": _extract_flow_vectors(mesh, j_3d[li], jx_3d[li], jy_3d[li]),
            }

        snap_key = str(fi)
        snapshots_by_key[snap_key] = {
            "freq_index": fi,
            "freq_hz": freq_val,
            "freq_label": _format_freq_label(freq_val),
            "step": snap_step,
            "layers": layers_snap,
        }

        if fi in profile_pick_unique:
            dists, pv, pj = _sample_spatial_profile(mesh, v_mv_3d, j_3d, profile_path)
            profile_dists_mm = dists
            tag = (
                "DC (0 Hz)"
                if freq_val == 0.0
                else (
                    f"阻感交越 ({_format_freq_label(freq_val)})"
                    if fi == rl_cross_idx
                    else f"谐振/高频 ({_format_freq_label(freq_val)})"
                )
            )
            profile_v_series.append(
                {"id": f"prof_v_{fi}", "label": tag, "freq_hz": freq_val, "values": pv}
            )
            profile_j_series.append(
                {"id": f"prof_j_{fi}", "label": tag, "freq_hz": freq_val, "values": pj}
            )

    # --- Structured Engineering Findings ---
    findings: list[dict[str, Any]] = []
    for row in coupling_matrix:
        if row["severity_level"] != "ok":
            vic_obj = next((v for v in active_vics if v.port_id == row["victim_id"]), None)
            location = (
                f"t = {row['peak_time_ns']:.3f} ns"
                if row["peak_time_ns"] is not None
                else _format_freq_label(row["peak_noise_freq_mhz"] * 1e6)
            )
            findings.append(
                {
                    "rule_code": "GND_NOISE_BOUNCE",
                    "severity_level": row["severity_level"],
                    "title": f"{row['victim_label']} 感应地弹偏高 ({row['peak_noise_mv']:.1f} mV)",
                    "measured": (f"{row['peak_noise_mv']:.2f} mV @ {location}"),
                    "limit": f"≤ {row['budget_mv']:g} mV",
                    "aggressor_id": row["aggressor_id"],
                    "victim_id": row["victim_id"],
                    "x_mm": round(vic_obj.x_mm, 3) if vic_obj else 0.0,
                    "y_mm": round(vic_obj.y_mm, 3) if vic_obj else 0.0,
                    "layer": vic_obj.layer if vic_obj else mesh.layer_names[0],
                    "explanation": (
                        f"「{row['aggressor_label']}」经地铜皮公共阻抗耦合至"
                        f"「{row['victim_label']}」，峰值 |Z21| 为 {row['z_peak_mohm']:.1f} mΩ。"
                    ),
                    "fix_suggestion": (
                        "建议在攻击源与敏感端之间补充 GND 缝合过孔、检查并弥合下方"
                        "地平面缝隙，并在攻击源就近增加低 ESL 退耦电容。"
                    ),
                }
            )
    if anti_idx is not None and float(z_mag_mohm[anti_idx]) > max(
        3.0 * float(z_mag_mohm[0]), 250.0
    ):
        findings.append(
            {
                "rule_code": "GND_PLANE_ANTIRESONANCE",
                "severity_level": "warn",
                "title": (
                    f"地平面反谐振峰 ({_format_freq_label(res_peak_hz)} · "
                    f"{z_mag_mohm[anti_idx]:.1f} mΩ)"
                ),
                "measured": f"{z_mag_mohm[anti_idx]:.1f} mΩ @ {_format_freq_label(res_peak_hz)}",
                "limit": "建议平滑抑制高 Q 阻抗尖峰",
                "x_mm": round(active_aggs[0].x_mm, 3),
                "y_mm": round(active_aggs[0].y_mm, 3),
                "layer": active_aggs[0].layer,
                "explanation": (
                    "去耦电容寄生电感与层间分布电容形成并联反谐振，导致局部地阻抗在该频点显著抬升。"
                ),
                "fix_suggestion": (
                    "组合不同容值（如 100 nF + 10 nF + 1 nF）小封装电容并在热点处加密缝合地过孔。"
                ),
            }
        )

    # --- Assemble 4 Structured Curve Payloads ---
    layer_share_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "回流电流分流占比",
        "y_unit": "%",
        "frequencies_hz": list(frequencies_hz),
        "layer_series": [
            {
                "id": f"layer_{lname}",
                "label": f"{lname} 铜层回流",
                "layer": lname,
                "values": [round(float(v), 2) for v in layer_share_pct[:, li]],
            }
            for li, lname in enumerate(mesh.layer_names)
        ],
        "shunt_series": [
            {
                "id": "via_vertical",
                "label": "缝合过孔跨层分流",
                "values": [round(float(v), 2) for v in via_share_pct],
            },
            {
                "id": "decap_shunt",
                "label": "去耦电容回流分流",
                "values": [round(float(v), 2) for v in decap_share_pct],
            },
            {
                "id": "plane_cap_shunt",
                "label": "层间分布电容位移流",
                "values": [round(float(v), 2) for v in plane_cap_share_pct],
            },
        ],
    }

    impedance_component_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "等效阻抗分量",
        "y_unit": "mΩ",
        "y_scale": "log",
        "aggressor_id": active_aggs[0].port_id,
        "frequencies_hz": list(frequencies_hz),
        "series": [
            {
                "id": "z_mag",
                "label": "|Z_eff(f)| 总阻抗",
                "values": [round(float(v), 4) for v in z_mag_mohm],
            },
            {
                "id": "r_eff",
                "label": "R_eff(f) 电阻分量",
                "values": [round(float(v), 4) for v in r_eff_mohm],
            },
            {
                "id": "xl_eff",
                "label": "ωL_eff(f) 感抗分量",
                "values": [round(float(v), 4) for v in xl_mohm],
            },
            {
                "id": "xc_eff",
                "label": "(ωC_eff)⁻¹ 容抗分量",
                "values": [round(float(v), 4) for v in xc_mohm],
            },
        ],
    }

    transfer_z_series: list[dict[str, Any]] = [
        {
            "id": f"z11_{active_aggs[0].port_id}",
            "label": f"自阻抗 |Z11| ({active_aggs[0].label})",
            "kind": "self",
            "values_mohm": [round(float(v), 4) for v in z_mag_mohm],
            "phase_deg": [round(float(math.degrees(np.angle(c))), 2) for c in z0],
        }
    ]
    for j, vic in enumerate(active_vics):
        zj = z_transfer_gnd[:, j, 0]
        transfer_z_series.append(
            {
                "id": f"z21_{vic.port_id}",
                "label": f"转移阻抗 |Z21| → {vic.label}",
                "kind": "transfer",
                "victim_id": vic.port_id,
                "values_mohm": [round(float(abs(c) * 1.0e3), 4) for c in zj],
                "phase_deg": [round(float(math.degrees(np.angle(c))), 2) for c in zj],
            }
        )

    transfer_z_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "端口阻抗幅值",
        "y_unit": "mΩ",
        "y_scale": "log",
        "frequencies_hz": list(frequencies_hz),
        "series": transfer_z_series,
        "complex_pairs": [
            {
                "aggressor_id": agg.port_id,
                "victim_id": vic.port_id,
                "real_mohm": (z_transfer_gnd[:, j, m].real * 1e3).tolist(),
                "imag_mohm": (z_transfer_gnd[:, j, m].imag * 1e3).tolist(),
            }
            for j, vic in enumerate(active_vics)
            for m, agg in enumerate(active_aggs)
        ],
    }

    noise_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "感应地弹噪声",
        "y_unit": "mV",
        "frequencies_hz": list(frequencies_hz),
        "injected_envelope_ma": [
            {
                "id": agg.port_id,
                "label": f"注入谱 {agg.label}",
                "values": [round(float(v * 1.0e3), 3) for v in inj_current_a[:, m]],
            }
            for m, agg in enumerate(active_aggs)
        ],
        "victim_series_mv": [
            {
                "id": vic.port_id,
                "label": vic.label,
                "budget_mv": round(vic.noise_budget_mv, 2),
                "values": [float(v) for v in vic_noise_mv[:, j]],
            }
            for j, vic in enumerate(active_vics)
        ],
    }

    tr_sweep_curves = {
        "x_label": "噪声脉冲上升时间 t_r",
        "x_unit": "ns",
        "x_scale": "log",
        "y_label": "敏感端峰值地弹",
        "y_unit": "mV",
        "tr_ns": tr_grid_ns,
        "series": tr_series,
    }

    spatial_profile_curves = {
        "path_label": profile_label,
        "path_points_mm": [[round(p[0], 3), round(p[1], 3)] for p in profile_path],
        "x_label": "沿路径距离",
        "x_unit": "mm",
        "distances_mm": profile_dists_mm,
        "voltage_mv_series": profile_v_series,
        "current_density_series": profile_j_series,
    }

    peak_transfer_mohm = (
        max(float(row["z_peak_mohm"]) for row in coupling_matrix) if coupling_matrix else 0.0
    )
    peak_victim_mv = (
        max(float(row["peak_noise_mv"]) for row in coupling_matrix) if coupling_matrix else 0.0
    )
    worst_victim_label = coupling_matrix[0]["victim_label"] if coupling_matrix else ""
    if not balance_passed:
        # Incompatible floating injections remain visible in the physical KCL audit.
        findings.clear()
        coupling_matrix.clear()
        findings.append(
            {
                "severity_level": "warn",
                "rule_code": "GND_NUMERICAL_BALANCE",
                "title": "回流解受数值残差或人工泄漏支路影响",
                "measured": (
                    f"KCL 残差 {worst_residual * 1e6:.3g} µA，"
                    f"人工泄漏 {worst_leakage * 1e6:.3g} µA（注入 1 A）"
                ),
                "limit": "KCL 残差 ≤ 0.1 µA，人工泄漏 ≤ 100 µA（注入 1 A）",
                "explanation": "电压和电流图仅供排查连通性，已停用本次扫描的峰值排名。",
                "fix_suggestion": "请核对参考点与实际连接。",
            }
        )
    if not dc_valid:
        findings.append(
            {
                "severity_level": "warn",
                "rule_code": "GND_FLOATING_PORT",
                "title": "端口与参考地之间缺少直流通路",
                "measured": f"{len(unreferenced)} 个激励端口，{len(floating_victims)} 个受扰端口",
                "limit": "0 个直流悬空端口",
                "explanation": "所选端口与参考地不在同一导电连通分量内，已跳过直流指标。",
                "fix_suggestion": "请核对焊盘、过孔、参考地与网格连通性。",
            }
        )
    health_level = (
        "error"
        if any(f.get("severity_level") == "error" for f in findings)
        else ("warn" if findings else "ok")
    )

    summary = {
        "gnd_net": gnd_net,
        "active_aggressors": n_agg,
        "active_victims": n_vic,
        "decap_count": len(mesh.decap_specs),
        "unbound_decaps": sorted(
            {c.refdes for c in (ident.decaps if cfg.decaps is None else cfg.decaps)}
            - {c.refdes for c in mesh.decap_specs}
        ) if cfg.include_decaps else [],
        "distributed_decaps": int(np.count_nonzero(np.diff(mesh.decap_ports.incidence.indptr) > 2)),
        "mounting_resolved": sum(
            (cap.mounting or {}).get("method") == "coupled_copper" for cap in mesh.decap_specs
        ),
        "stitching_via_count": mesh.via_count,
        "cavity_pairs": mesh.planes.pairs,
        "cavity_accuracy": tags("plane_cavity")["accuracy"],
        "mounting_accuracy": tags("mounting_esl")["accuracy"],
        "ideal_supply_rails": list(mesh.ideal_rails),
        "balance_passed": balance_passed,
        "max_kcl_residual_a": worst_residual,
        "max_leakage_a_per_amp": worst_leakage,
        "sweep_solver": "krylov" if use_krylov else "gmres" if reused else "direct",
        "sweep_backend": plan.backend if parallel else "serial",
        "sweep_workers": plan.workers if parallel else 1,
        "gmres_reused_points": reused,
        "krylov_rank": krylov_rank,
        "anchor_frequencies_hz": anchors_used,
        "direct_fallback_hz": fallbacks,
        "reduced_points": reduced_points,
        "refinement_points": n_f - original_count,
        "ac_floating_components": ac_pattern.gauges if ac_pattern else 0,
        "dc_component_count": int(np.max(mesh.dc_labels)) + 1,
        "floating_aggressors": unreferenced,
        "floating_victims": floating_victims,
        "z_dc_self_mohm": round(float(z_mag_mohm[0]), 3) if frequencies_hz[0] == 0 else None,
        "z_peak_self_mohm": round(float(z_mag_mohm[res_peak_idx]), 3),
        "gnd_rl_crossover_mhz": round(rl_crossover_hz * 1.0e-6, 6) if rl_crossover_hz else None,
        "gnd_peak_resonance_mhz": round(res_peak_hz * 1.0e-6, 3),
        "gnd_srf_mhz": round(float(frequencies_hz[srf_idx]) * 1.0e-6, 3)
        if srf_idx is not None
        else None,
        "peak_gnd_transfer_z_mohm": round(peak_transfer_mohm, 3),
        "peak_victim_gnd_noise_mv": float(peak_victim_mv),
        "peak_time_domain_mv": max((w["peak_abs_mv"] for w in waves.values()), default=None),
        "worst_victim_label": worst_victim_label,
        "health_level": health_level,
        "findings_count": len(findings),
    }

    markers = {
        "rl_crossover_hz": rl_crossover_hz,
        "rl_crossover_index": int(rl_cross_idx) if rl_crossover_hz else None,
        "srf_hz": float(frequencies_hz[srf_idx]) if srf_idx is not None else None,
        "srf_index": int(srf_idx) if srf_idx is not None else None,
        "antiresonance_hz": res_peak_hz if anti_idx is not None else None,
        "antiresonance_index": anti_idx,
        "default_cursor_index": int(cursor_idx),
        "default_cursor_hz": float(frequencies_hz[cursor_idx]),
    }

    if not balance_passed:
        for key in (
            "z_peak_self_mohm",
            "gnd_rl_crossover_mhz",
            "gnd_peak_resonance_mhz",
            "gnd_srf_mhz",
            "peak_gnd_transfer_z_mohm",
            "peak_victim_gnd_noise_mv",
        ):
            summary[key] = None
        summary["worst_victim_label"] = ""
        for key in markers:
            if not key.startswith("default_cursor"):
                markers[key] = None
    from eprjphys.solvers.return_sites import trial_sites

    field_snapshots = {
        "trial_vias": trial_sites(board, mesh, gnd_net),
        "diagnostic_only": not balance_passed,
        "bounds_mm": [
            round(float(mesh.x_coords_mm[0] - 0.5 * mesh.dx_mm), 3),
            round(float(mesh.y_coords_mm[0] - 0.5 * mesh.dy_mm), 3),
            round(float(mesh.x_coords_mm[-1] + 0.5 * mesh.dx_mm), 3),
            round(float(mesh.y_coords_mm[-1] + 0.5 * mesh.dy_mm), 3),
        ],
        "layer_names": list(mesh.layer_names),
        "available_indices": [int(i) for i in snapshot_indices],
        "snapshots": snapshots_by_key,
        "grid": _field_grid(mesh, cfg),
        "frames": frames,
    }

    local_returns = []
    if balance_passed and (board.traces or board.vias):
        active_nets = {
            a.associated_net
            for a in active_aggs
            if a.associated_net
            and a.associated_net != gnd_net
            and not is_config_or_control_net(a.associated_net)
            and not _is_dc_supply_rail_net(board, a.associated_net)
        }
        high_speed = board_high_speed_nets(
            board, {item.net for group in (board.traces, board.vias) for item in group}
        )
        geometry = scan_return_geometry(board, sorted(active_nets | high_speed))
        selected = geometry.crossings[:12]
        # Local 1 A probes are independent of the driver/supply ports used for Z21.
        local_freq = frequencies_hz[cursor_idx] or next(f for f in frequencies_hz if f > 0)
        local = evaluate_crossings(board, selected, local_freq, cfg=cfg, mesh=mesh, gnd=gnd_net)
        local_returns = [
            dict(
                net=c.net,
                kind=c.kind.value,
                layer=c.layer,
                suggested_stitching_via_mm=(
                    list(c.suggested_stitching_via_mm) if row["status"] == "compared" else None
                ),
                **row,
            )
            for c, row in zip(selected, local, strict=True)
        ]
    return GndReturnScanResult(
        local_returns=local_returns,
        board_name=board.name,
        gnd_net=gnd_net,
        layer_names=mesh.layer_names,
        dx_mm=mesh.dx_mm,
        dy_mm=mesh.dy_mm,
        active_gnd_cells=mesh.n_gnd_nodes,
        active_cavity_cells=len(mesh.planes.coords),
        frequencies_hz=frequencies_hz,
        aggressors=aggressors,
        victims=victims,
        decaps=list(mesh.decap_specs),
        reference_anchor=ref_anchor,
        summary=summary,
        markers=markers,
        layer_share_curves=layer_share_curves,
        impedance_component_curves=impedance_component_curves,
        transfer_z_curves=transfer_z_curves,
        noise_curves=noise_curves,
        time_domain=time_domain,
        tr_sweep_curves=tr_sweep_curves,
        spatial_profile_curves=spatial_profile_curves,
        coupling_matrix=coupling_matrix,
        findings=findings,
        field_snapshots=field_snapshots,
        notes=list(ident.notes)
        + (["部分电源网未导出平面，去耦电容接至理想交流电源端。"] if mesh.ideal_rails else []),
    )


def _parse_aggressor_dict(raw: Mapping[str, Any], idx: int) -> NoiseAggressorSpec:
    kind_raw = str(raw.get("kind") or "custom").strip().lower()
    kind: AggressorKind = (
        kind_raw
        if kind_raw in ("switching_power", "high_speed_io", "transient_load", "custom")
        else "custom"
    )  # type: ignore[assignment]
    wf_raw = str(raw.get("waveform") or "trapezoid").strip().lower()
    waveform: WaveformMode = (
        wf_raw if wf_raw in ("trapezoid", "unit_ac", "single_tone") else "trapezoid"
    )  # type: ignore[assignment]
    f_hz = raw.get("fundamental_hz")
    if f_hz is None and raw.get("fundamental_mhz") is not None:
        f_hz = float(raw["fundamental_mhz"]) * 1.0e6
    raw_trace = raw.get("trace_path_mm")
    t_path: list[tuple[float, float]] = []
    if isinstance(raw_trace, Sequence) and not isinstance(raw_trace, (str, bytes)):
        for pt in raw_trace:
            if isinstance(pt, Sequence) and len(pt) >= 2:
                t_path.append((float(pt[0]), float(pt[1])))
    conf_val = float(raw.get("confidence", 1.0))
    conf_lvl_raw = str(raw.get("confidence_level") or "").strip().lower()
    conf_lvl: ConfidenceLevel = (
        conf_lvl_raw
        if conf_lvl_raw in ("high", "medium", "low")
        else _confidence_level_from_score(conf_val)
    )  # type: ignore[assignment]
    wf_src_raw = str(raw.get("waveform_source") or "").strip().lower()
    wf_assumed = bool(raw.get("waveform_assumed", wf_src_raw == "heuristic_default"))
    wf_source: WaveformSource = (
        wf_src_raw
        if wf_src_raw in ("heuristic_default", "intent", "user")
        else ("heuristic_default" if wf_assumed else "user")
    )  # type: ignore[assignment]
    return NoiseAggressorSpec(
        port_id=str(raw.get("port_id") or f"agg_custom_{idx}"),
        label=str(raw.get("label") or raw.get("port_id") or f"自定义注入源 {idx + 1}"),
        kind=kind,
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        refdes=str(raw.get("refdes") or ""),
        pin=str(raw.get("pin") or ""),
        associated_net=str(raw.get("associated_net") or ""),
        enabled=bool(raw.get("enabled", True)),
        waveform=waveform,
        current_peak_a=max(0.0, float(raw.get("current_peak_a", 0.5))),
        fundamental_hz=max(1.0e3, float(f_hz if f_hz is not None else 1.0e6)),
        rise_time_ns=max(0.05, float(raw.get("rise_time_ns", 5.0))),
        duty_cycle=min(0.95, max(0.05, float(raw.get("duty_cycle", 0.5)))),
        confidence=conf_val,
        confidence_level=conf_lvl,
        waveform_assumed=wf_assumed,
        waveform_source=wf_source,
        reason=str(raw.get("reason") or "手动注入端口"),
        trace_path_mm=tuple(t_path),
        trace_layer=str(raw.get("trace_layer") or ""),
    )


def _parse_victim_dict(raw: Mapping[str, Any], idx: int) -> NoiseVictimSpec:
    kind_raw = str(raw.get("kind") or "custom").strip().lower()
    kind: VictimKind = (
        kind_raw
        if kind_raw in ("analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom")
        else "custom"
    )  # type: ignore[assignment]
    return NoiseVictimSpec(
        port_id=str(raw.get("port_id") or f"vic_custom_{idx}"),
        label=str(raw.get("label") or raw.get("port_id") or f"自定义敏感端 {idx + 1}"),
        kind=kind,
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        refdes=str(raw.get("refdes") or ""),
        pin=str(raw.get("pin") or ""),
        associated_net=str(raw.get("associated_net") or ""),
        enabled=bool(raw.get("enabled", True)),
        noise_budget_mv=max(0.1, float(raw.get("noise_budget_mv", 15.0))),
        confidence=float(raw.get("confidence", 1.0)),
        reason=str(raw.get("reason") or "手动观测端口"),
    )


def _parse_decap_dict(raw: Mapping[str, Any], idx: int) -> DecapElement:
    c_f = raw.get("capacitance_f")
    if c_f is None:
        c_f = float(raw.get("capacitance_nf", 100.0)) * 1.0e-9
    esl_h = raw.get("esl_h")
    if esl_h is None:
        esl_h = float(raw.get("esl_nh", 0.75)) * 1.0e-9
    esr_ohm = raw.get("esr_ohm")
    if esr_ohm is None:
        esr_ohm = float(raw.get("esr_mohm", 25.0)) * 1.0e-3

    def contact(key):
        item = raw.get(key)
        if isinstance(item, (tuple, list)) and len(item) == 3:
            return str(item[0]), float(item[1]), float(item[2])
        return None

    return DecapElement(
        mounting=raw["mounting"] if isinstance(raw.get("mounting"), dict) else None,
        power_contact=contact("power_contact"),
        ground_contact=contact("ground_contact"),
        mounting_esl_h=max(0.0, min(float(esl_h), float(raw.get("mounting_esl_nh", 0.0)) * 1e-9)),
        mounting_area_mm2=max(0.0, float(raw.get("mounting_area_mm2", 0.0))),
        refdes=str(raw.get("refdes") or f"C_EXT_{idx + 1}"),
        power_net=str(raw.get("power_net") or "PWR"),
        gnd_net=str(raw.get("gnd_net") or "GND"),
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        capacitance_f=max(1.0e-13, float(c_f)),
        esl_h=max(0.0, float(esl_h)),
        esr_ohm=max(1.0e-4, float(esr_ohm)),
        value_text=str(raw.get("value") or ""),
        footprint=str(raw.get("footprint") or ""),
    )


def parse_gnd_scan_config(raw: Mapping[str, Any] | None) -> GndReturnScanConfig:
    """Parse a JSON/dict payload into a validated :class:`GndReturnScanConfig`."""
    budget = current_performance_budget()
    if not raw:
        if budget is not None:
            return GndReturnScanConfig(max_ac_cells=max(30_000, int(budget.max_ac_cells)))
        return GndReturnScanConfig()

    f_min = raw.get("f_min_hz")
    if f_min is None and raw.get("f_min_khz") is not None:
        f_min = float(raw["f_min_khz"]) * 1.0e3
    f_max = raw.get("f_max_hz")
    if f_max is None and raw.get("f_max_mhz") is not None:
        f_max = float(raw["f_max_mhz"]) * 1.0e6

    dx_val = float(raw.get("dx_mm", 1.5))
    max_cells_cap = max(30_000, int(budget.max_ac_cells)) if budget is not None else 30_000
    raw_max_cells = raw.get("max_ac_cells")
    if raw_max_cells is None:
        max_cells = max_cells_cap if budget is not None else DEFAULT_MAX_AC_CELLS
    else:
        max_cells = int(raw_max_cells)
    solver = str(raw.get("sweep_solver", "auto"))
    if solver == "iterative":
        solver = "krylov"
    if solver not in ("auto", "direct", "krylov"):
        raise ValueError("Unknown sweep_solver.")

    aggs: list[NoiseAggressorSpec] | None = None
    raw_agg_meta = raw.get("aggressor_meta")
    agg_meta_map = raw_agg_meta if isinstance(raw_agg_meta, Mapping) else {}
    if isinstance(raw.get("aggressors"), Sequence) and not isinstance(
        raw["aggressors"], (str, bytes)
    ):
        aggs = []
        for i, item in enumerate(raw["aggressors"]):
            if not isinstance(item, Mapping):
                continue
            pid = str(item.get("port_id") or f"agg_custom_{i}")
            extra_meta = agg_meta_map.get(pid)
            merged_item = (
                {**extra_meta, **item} if isinstance(extra_meta, Mapping) else item
            )
            aggs.append(_parse_aggressor_dict(merged_item, i))

    vics: list[NoiseVictimSpec] | None = None
    if isinstance(raw.get("victims"), Sequence) and not isinstance(raw["victims"], (str, bytes)):
        vics = [
            _parse_victim_dict(item, i)
            for i, item in enumerate(raw["victims"])
            if isinstance(item, Mapping)
        ]

    dcaps: list[DecapElement] | None = None
    if isinstance(raw.get("decaps"), Sequence) and not isinstance(raw["decaps"], (str, bytes)):
        dcaps = [
            _parse_decap_dict(item, i)
            for i, item in enumerate(raw["decaps"])
            if isinstance(item, Mapping)
        ]

    ref_pt: tuple[str, float, float] | None = None
    raw_ref = raw.get("reference_point")
    if (
        isinstance(raw_ref, Mapping)
        and raw_ref.get("x_mm") is not None
        and raw_ref.get("y_mm") is not None
    ):
        ref_pt = (
            str(raw_ref.get("layer") or "TopLayer"),
            float(raw_ref["x_mm"]),
            float(raw_ref["y_mm"]),
        )

    raw_gnd = raw.get("gnd_net")
    gnd_net = str(raw_gnd).strip() if isinstance(raw_gnd, str) and raw_gnd.strip() else None

    raw_cur = raw.get("cursor_freq_hz")
    cursor_hz = float(raw_cur) if raw_cur is not None else None

    return GndReturnScanConfig(
        gnd_net=gnd_net,
        f_min_hz=max(1e-12, float(f_min if f_min is not None else 1.0e4)),
        f_max_hz=min(1.0e9, max(1e-12, float(f_max if f_max is not None else 3.0e8))),
        n_points=min(81, max(7, int(raw.get("n_points", 33)))),
        include_dc=bool(raw.get("include_dc", True)),
        dx_mm=min(5.0, max(0.1, dx_val)),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        include_skin_effect=bool(raw.get("include_skin_effect", True)),
        include_inductance=bool(raw.get("include_inductance", True)),
        include_plane_capacitance=bool(raw.get("include_plane_capacitance", True)),
        include_decaps=bool(raw.get("include_decaps", True)),
        include_trace_mutual=bool(raw.get("include_trace_mutual", True)),
        subtract_foreign_via_antipads=bool(raw.get("subtract_foreign_via_antipads", True)),
        antipad_clearance_mm=max(0.0, float(raw.get("antipad_clearance_mm", 0.1))),
        default_board_thickness_mm=max(0.2, float(raw.get("default_board_thickness_mm", 1.6))),
        max_ac_cells=min(max_cells_cap, max(500, max_cells)),
        sweep_solver=solver,
        max_refinement_points=min(32, max(0, int(raw.get("max_refinement_points", 8)))),
        cursor_freq_hz=cursor_hz,
        aggressors=aggs,
        victims=vics,
        decaps=dcaps,
        reference_point=ref_pt,
    )


def _format_freq_label(freq_hz: float) -> str:
    if freq_hz <= 0.0:
        return "DC"
    if freq_hz < 1:
        return f"{freq_hz:.3g} Hz"
    if freq_hz >= 1.0e9:
        return f"{freq_hz * 1.0e-9:.2f} GHz"
    if freq_hz >= 1.0e6:
        return f"{freq_hz * 1.0e-6:.2f} MHz"
    if freq_hz >= 1.0e3:
        return f"{freq_hz * 1.0e-3:.1f} kHz"
    return f"{freq_hz:.0f} Hz"


__all__ = [
    "AggressorKind",
    "ConfidenceLevel",
    "DecapElement",
    "GndNoiseIdentification",
    "GndReturnScanConfig",
    "GndReturnScanResult",
    "NoiseAggressorSpec",
    "NoiseVictimSpec",
    "VictimKind",
    "WaveformMode",
    "WaveformSource",
    "auto_identify_gnd_noise_setup",
    "build_frequency_grid",
    "decap_admittance_s",
    "evaluate_crossings",
    "noise_spectrum_current_a",
    "parse_capacitance_farads",
    "parse_resistance_ohms",
    "reconstruct_bounce",
    "parse_gnd_scan_config",
    "sheet_impedance_ohm_per_sq",
    "skin_depth_m",
    "solve_gnd_return_noise_scan",
    "via_impedance_ohm",
    "via_partial_inductance_h",
]

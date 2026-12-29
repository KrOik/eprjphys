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
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import LinearOperator, gmres
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.capacitor_derating import is_non_mlcc_dielectric, resolve_capacitor_derating
from eprjphys.core.component_catalog import (
    ComponentSpecMatch,
    lookup_passive_spec,
    match_component_spec,
)
from eprjphys.core.intent import (
    PowerIntent,
    draft_power_intent_from_board,
    is_ground_net_name,
    is_power_net_name,
)
from eprjphys.core.interface_profiles import (
    match_interface_profile,
    match_interface_profile_for_component,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    guess_voltage_from_net_name,
    is_config_or_control_net,
    is_ground_like_net,
    is_switching_power_node_name,
    is_unassigned_net_name,
    require_assigned_net,
)
from eprjphys.core.ota_registry import get_ota_compiled
from eprjphys.core.passive_fields import (
    PACKAGE_CAP_RL,
    capacitor_fields,
    package_cap_rl,
)
from eprjphys.core.passive_fields import (
    _size as _passive_cap_package_size,
)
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
from eprjphys.solvers.return_waveform import (
    bounce_sweep,
    derating_grid_hz,
    frequency_derating_sweep,
    reconstruct_bounce,
)
from eprjphys.solvers.worker_runner import current_cancel, current_deadline

DEFAULT_ER: float = 4.4
DEFAULT_TAN_DELTA: float = 0.02
DEFAULT_CAVITY_H_MM: float = 0.25
DEFAULT_MAX_AC_CELLS: int = 30_000
GND_SCAN_MIN_DX_MM = 0.1
GND_SCAN_MAX_DX_MM = 5.0
GND_SCAN_MIN_HZ = 1.0e-12
GND_SCAN_MAX_HZ = 1.0e9
MAX_SNAPSHOT_DIM: int = 128

AggressorKind = Literal["switching_power", "high_speed_io", "transient_load", "custom"]
VictimKind = Literal["analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom"]
WaveformMode = Literal["trapezoid", "unit_ac", "single_tone"]
ConfidenceLevel = Literal["high", "medium", "low"]
WaveformSource = Literal[
    "datasheet_catalog",
    "interface_profile",
    "power_tree_derived",
    "intent",
    "heuristic_default",
    "user",
]
_VALID_WAVEFORM_SOURCES: frozenset[str] = frozenset(
    {
        "datasheet_catalog",
        "interface_profile",
        "power_tree_derived",
        "intent",
        "heuristic_default",
        "user",
    }
)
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
_CONNECTOR_REF_RE = re.compile(
    r"^(?:J|CN|CON|CONN|P|USB(?:[-_]?[A-Z])?|TYPE[-_]?C|FPC|FFC|HDR|X|CARD|TF|SD|AUDIO|JK|RF|LCD|IPSLCD|ANT|"
    r"RJ|LAN|ETH|SFP|HDMI|DCJ|DC|PWR|XT|BAT|BT|TB|TERM|RCA|BNC|SMA|XLR)(?:\d+|\?|$)",
    re.I,
)
# Active silicon (ICs, regulators, transistors) that can draw switched current or drive edges.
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
_INDUCTOR_REF_RE = re.compile(r"^(?:L|FB|BL)(?:\d+|\?)", re.I)
_MOSFET_REF_RE = re.compile(r"^(?:Q|M)(?:\d+|\?)", re.I)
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
_CAP_REF_RE = re.compile(r"^C(?:X)?(?:\d+|\?)", re.I)
_LETTERED_CAP_REF_RE = re.compile(r"^C[A-Z]{1,4}\d+$", re.I)
_CAP_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:C_?(?:0201|0402|0603|0805|1206|1210|1812|2220)|CAP-(?:TH|SMD|D\d)|"
    r"SMD-?D\d|CASE-[A-E]|EIA-\d{4})(?:$|[_.\-])",
    re.I,
)
_PASSIVE_RES_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:R_?(?:0201|0402|0603|0805|1206|1210|2010|2512)|RES-ADJ|RK097\w*|POT(?:ENTIOMETER)?)(?:$|[_.\-])",
    re.I,
)
_PASSIVE_DIODE_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:SOD-?(?:123|323|523|882|923)(?:F|FL|W|HE|X)?|DO-?214(?:A[ABC]?|B|C)?|"
    r"SM[ABCF](?:F|FL|FJ)?|SMAJ\d+(?:\.\d+)?[A-Z]*|SMBJ\d+(?:\.\d+)?[A-Z]*|"
    r"SMCJ\d+(?:\.\d+)?[A-Z]*|SMF\d+(?:\.\d+)?[A-Z]*|TVS|ESD)(?:$|[_.\-])",
    re.I,
)
_PASSIVE_LED_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:LED(?:0402|0603|0805|1206|-SMD|-TH)\w*|WS2812\w*)(?:$|[_.\-])",
    re.I,
)
_PASSIVE_SWITCH_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:SW-(?:SMD|TH)|KEY-(?:SMD|TH)|TACT|BUTTON|RELAY|继电器)(?:$|[_.\-])",
    re.I,
)
_PASSIVE_SHIELD_MECH_FP_RE = re.compile(
    r"(?:ICSRC6508|MY-PBZ|SHIELD|屏蔽罩|弹片|螺钉孔|螺丝|M\d+(?:\.\d+)?螺丝)",
    re.I,
)
_CONNECTOR_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:CONN-(?:TH|SMD)|HDR-(?:TH|SMD|F|M)|PIN-?HDR|USB-[AC]-?(?:TH|SMD)|"
    r"TYPE-?C-(?:SMD|TH|\d+P)|XT30\w*|XT60\w*|DC-IN-(?:TH|SMD)|WAFER|KF128\w*|KF301\w*|"
    r"2EDG\w*|PZ254\w*|XH-?\d|XH2\.54|GH1\.25|RJ45-(?:TH|SMD)|FPC-(?:SMD|TH)|ANT-(?:TH|SMD)|"
    r"SMA-(?:SMD|TH)|BNC\d*|RCA|XLR|IDC-(?:TH|SMD)|TF-SMD|BAT-SMD|AUDIO-(?:SMD|TH)|"
    r"SSD1306|OLED|\d+\.\d+寸?TFT|TFT-?LCD)(?:$|[_.\-])",
    re.I,
)
_IND_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:IND-(?:SMD|TH)|L(?:0402|0603|0805|1206))(?:$|[_.\-])", re.I
)
_IND_VAL_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*[nuµμm]H\b", re.I)
_MAGNETICS_HINT_RE = re.compile(
    r"(?:QG2439|HR911105|H1102|HX1188|XFMR|MAGNETIC|变压器|网络变压器)", re.I
)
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
_MECHANICAL_REF_RE = re.compile(
    r"^(?:H|MH|FID|PAD|SH|SHIELD|MECH|MTG)(?:\d+|\?|$)|铜柱|安装孔|螺柱|STANDOFF|MOUNT|FIDUCIAL|M\d+\*",
    re.I,
)
_MECHANICAL_DESC_RE = re.compile(
    r"铜柱|安装孔|螺柱|STANDOFF|MOUNT(?:ING)?[_\- ]?HOLE|FIDUCIAL|"
    r"M\d+\*\d+|螺钉孔|螺丝|屏蔽罩|ICSRC6508",
    re.I,
)
# Four-switch buck-boost (SWA/SWB, LXA/LXB) and lettered three-phase nodes (PHA/PHB/PHC).
# SWC/SWD are debug clock/data, never phase nodes.
_LETTERED_PHASE_RE = re.compile(
    r"(?:^|[_.\-])(?:V?SW[AB]|LX[AB]|PH[ABC]|PHASE[_.\-]?[ABCUVW0-9]+|"
    r"M\d*_[UVW]OUT|MOT(?:OR)?[_.\-]?[ABCUVW0-9]+|SH[_.\-]?[ABC12]\w*)\d*(?:$|[_.\-])|"
    r"^(?:OUT[12]|[UVW])(?:$|[_.\-])",
    re.I,
)


def _comp_fp_val_text(comp: Component | None) -> str:
    if comp is None:
        return ""
    attrs = getattr(comp, "attributes", None) or {}
    return " ".join(
        str(x)
        for x in (
            comp.value,
            comp.footprint_name or comp.footprint,
            comp.part_class,
            attrs.get("model"),
            attrs.get("title"),
            attrs.get("part_name"),
        )
        if x
    )


def _is_passive_by_footprint(ref: str, comp: Component | None) -> bool:
    """Return True when footprint/value proves part is passive, diode, LED, switch, or magnetics."""
    if comp is None:
        return False
    fp = str(comp.footprint_name or comp.footprint or "").strip()
    val = str(comp.value or "").strip()
    desc = _comp_fp_val_text(comp)
    if fp and (
        _PASSIVE_RES_FP_RE.search(fp)
        or _PASSIVE_DIODE_FP_RE.search(fp)
        or _PASSIVE_LED_FP_RE.search(fp)
        or _PASSIVE_SWITCH_FP_RE.search(fp)
        or _PASSIVE_SHIELD_MECH_FP_RE.search(fp)
        or _IND_FP_RE.search(fp)
    ):
        return True
    if desc and (_PASSIVE_SHIELD_MECH_FP_RE.search(desc) or _MAGNETICS_HINT_RE.search(desc)):
        return True
    return bool(val and _IND_VAL_RE.match(val) and not _MOSFET_REF_RE.match(ref))


def _is_connector_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for external connectors/jacks/headers/displays, even when named ``U*``."""
    if _is_passive_by_footprint(ref, comp):
        return False
    if _CONNECTOR_REF_RE.match(ref.strip()):
        return True
    if comp is None:
        return False
    fp = str(comp.footprint_name or comp.footprint or "").strip()
    return bool(fp and _CONNECTOR_FP_RE.search(fp))


def _is_mosfet_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for numbered (Q1/M1) or lettered (QLB/QLT/QRB/QRT) power transistors."""
    r = ref.strip()
    if _MOSFET_REF_RE.match(r):
        return True
    if _LETTERED_MOSFET_REF_RE.match(r) and comp is not None:
        fp = str(comp.footprint_name or comp.footprint or "").strip()
        return bool(fp and _MOSFET_FP_RE.search(fp))
    return False


_RES_VAL_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:[kKmM]?[Ω]|OHM|K|M|R)\s*$",
    re.I,
)
_CAP_VAL_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:[pnuµμm]F?)\b",
    re.I,
)


def _is_capacitor_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for decoupling cap refdes (C1, CX1, CL1, CR1, CVC4), excluding non-caps."""
    r = ref.strip()
    if _CONNECTOR_REF_RE.match(r):
        return False
    fp = str(comp.footprint_name or comp.footprint or "").strip() if comp is not None else ""
    val = str(comp.value or "").strip() if comp is not None else ""
    if comp is not None:
        # Reject unambiguous non-capacitor footprints (allow R0402/R0603 on numbered C* since
        # many EDA libraries reuse 2-pad SMD resistor footprints for MLCC capacitors).
        if fp and (
            _PASSIVE_DIODE_FP_RE.search(fp)
            or _PASSIVE_LED_FP_RE.search(fp)
            or _PASSIVE_SWITCH_FP_RE.search(fp)
            or _PASSIVE_SHIELD_MECH_FP_RE.search(fp)
            or _IND_FP_RE.search(fp)
            or _CONNECTOR_FP_RE.search(fp)
        ):
            return False
        if val and (_RES_VAL_RE.match(val) or _IND_VAL_RE.match(val)):
            return False
    if _CAP_REF_RE.match(r):
        return True
    if _LETTERED_CAP_REF_RE.match(r) and comp is not None:
        if fp and _CAP_FP_RE.search(fp):
            return True
        if val and _CAP_VAL_RE.match(val) and not (fp and _PASSIVE_RES_FP_RE.search(fp)):
            return True
    return False


def _is_phase_node_name(name: str) -> bool:
    """Switching converter phase node, including lettered four-switch / three-phase names."""
    if not name or is_unassigned_net_name(name) or is_config_or_control_net(name):
        return False
    return bool(is_switching_power_node_name(name) or _LETTERED_PHASE_RE.search(name))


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


# Bootstrap (BOOT/BST/VB_A/HO/LO) and AC-coupled high-speed serial nets (USB3/PCIe/SGMII/MDI)
# must never be treated as DC supply rails for decap detection or cavity planes.
_NON_SUPPLY_CAP_NET_RE = re.compile(
    r"(?:^|[_.\-])(?:"
    r"V?BOOT\d*|V?BST\d*|CBOOT\d*|CBST\d*|BS|"
    r"VB[_.\-]?[ABC123]|VS[_.\-]?[ABC123]|HO[_.\-]?[ABC123]?|LO[_.\-]?[ABC123]?|"
    r"GH[_.\-]?[ABC123]?|GL[_.\-]?[ABC123]?|"
    r"U3[TR]X\w*|SSTX\w*|SSRX\w*|SGMII\w*|PCIE\w*|MDI\w*|"
    r"(?:TX|RX)\d*[_]?[PN]|(?:TX|RX)\d*[+-]"
    r")(?:$|[_.\-\d+-])",
    re.I,
)


def _is_dc_supply_rail_net(
    board: BoardGeometry,
    net: str | None,
    intent: PowerIntent | None = None,
) -> bool:
    """Return True if *net* is a genuine DC supply rail (excluding control, phase, boot)."""
    if (
        not net
        or is_unassigned_net_name(net)
        or is_ground_like_net(net)
        or is_ground_net_name(net)
        or is_config_or_control_net(net)
        or _is_phase_node_name(net)
        or _NON_SUPPLY_CAP_NET_RE.search(net)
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
_BULK_CAP_PACKAGES: frozenset[str] = frozenset(k for k in PACKAGE_CAP_RL if not k.isdigit())
_FALLBACK_CAP_BY_PACKAGE: dict[str, float] = {
    "0201": 100.0e-9,
    "0402": 100.0e-9,
    "0603": 100.0e-9,
    "0805": 1.0e-6,
    "1206": 10.0e-6,
    "1210": 10.0e-6,
    "1812": 10.0e-6,
    "2220": 22.0e-6,
}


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
    nominal_f: float | None = None
    dielectric: str = "unknown"
    decap_source: str = "package_template"
    decap_confidence: ConfidenceLevel = "medium"
    decap_basis: str = ""

    @property
    def srf_hz(self) -> float:
        if self.capacitance_f <= 0.0 or self.esl_h <= 0.0:
            return 0.0
        return 1.0 / (2.0 * math.pi * math.sqrt(self.esl_h * self.capacitance_f))

    def to_dict(self) -> dict[str, Any]:
        nom_f = self.nominal_f if self.nominal_f is not None else self.capacitance_f
        return {
            "refdes": self.refdes,
            "power_net": self.power_net,
            "gnd_net": self.gnd_net,
            "layer": self.layer,
            "x_mm": round(self.x_mm, 3),
            "y_mm": round(self.y_mm, 3),
            "capacitance_nf": round(self.capacitance_f * 1.0e9, 4),
            "nominal_nf": round(nom_f * 1.0e9, 4),
            "derated_nf": round(self.capacitance_f * 1.0e9, 4),
            "dielectric": self.dielectric,
            "decap_source": self.decap_source,
            "decap_confidence": self.decap_confidence,
            "decap_basis": self.decap_basis,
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
            "victim_meta": {v.port_id: v.to_vic_meta() for v in self.victims},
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
        rel = (freq_hz - f0) / max(0.04 * f0, 5.0e2)
        return amp / (1.0 + rel * rel)

    duty = max(0.05, min(0.95, float(aggressor.duty_cycle)))
    tau = duty / f0
    t_r = max(float(aggressor.rise_time_ns), 0.05) * 1.0e-9
    f1 = 1.0 / (math.pi * max(tau, 1.0e-12))
    f2 = 1.0 / (math.pi * max(t_r, 1.0e-12))
    # Periodic switching has zero discrete AC harmonics strictly below fundamental f0.
    low_freq_scale = (freq_hz / f0) ** 2 if freq_hz < f0 else 1.0
    env = (
        2.0
        * amp
        * duty
        / (math.sqrt(1.0 + (freq_hz / f1) ** 2) * math.sqrt(1.0 + (freq_hz / f2) ** 2))
    )
    return max(env * low_freq_scale, 0.0)


# ---------------------------------------------------------------------------
# Capacitance / stackup / auto-identification helpers
# ---------------------------------------------------------------------------


def parse_capacitance_farads(value_text: str, footprint: str = "") -> tuple[float, float, float]:
    """Parse ``(C_f, body_ESL_h, ESR_ohm)`` using unified ``passive_fields.PACKAGE_CAP_RL``.

    ESL represents component BODY inductance only; PCB mounting ESL is extracted
    separately by ``decap_mounting.py`` and added in ``_mount_decaps`` without double-counting.
    """
    fp_text = footprint or ""
    pkg = _passive_cap_package_size(fp_text)
    if pkg is None and re.search(r"EIA|TANT|ELEC|ALUM|CAP_?D|SMD_?C", fp_text, re.I):
        pkg = "CASE-B" if re.search(r"TANT|EIA", fp_text, re.I) else "SMD-D6.3"

    esl_nh, esr_mohm = package_cap_rl(pkg or "")
    if pkg == "0402":
        # Preserve calibrated 0402 fallback contract (0.50 nH, 35 mOhm) verified by
        # accuracy_catalog / test_gnd_return_solver when no MPN or datasheet override exists.
        esl_nh, esr_mohm = 0.50, 35.0
    esr_ohm = esr_mohm * 1.0e-3
    fallback_c = (
        _FALLBACK_CAP_BY_PACKAGE.get(pkg, 22.0e-6 if pkg in _BULK_CAP_PACKAGES else 100.0e-9)
        if pkg
        else 100.0e-9
    )

    ota_pkg_rl = get_ota_compiled("passive_models").get("gnd_package_rl", ())
    for pat, p_esl, p_esr, p_c in ota_pkg_rl:
        if pat.search(fp_text):
            esl_nh, esr_ohm, fallback_c = p_esl, p_esr, p_c
            break

    is_bulk = bool(pkg and pkg in _BULK_CAP_PACKAGES)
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
                if not is_bulk and c_val <= 10.0e-9:
                    esr_ohm = max(esr_ohm, 0.035)
                return c_val, esl_nh * 1.0e-9, esr_ohm

    return fallback_c, esl_nh * 1.0e-9, esr_ohm


_GROUND_ALIAS_RE = re.compile(
    r"(?:(?:^|[_.\-])(?:[ADPSCEFHI]?GND|GND[A-Z]?|VSS[A-Z]?|RTN|RETURN|0V|EARTH|CHASSIS)"
    r"(?:\d+|_[A-Z0-9]+)*$)|^(?:COM\d*|PE)$",
    re.I,
)
# Battery / pack negative terminals act as the return domain of BMS and charger boards.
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

    Inner planes closest to adjacent reference/power planes have smaller ``h_eff`` (lower
    sheet inductance). A signal-only layer with zero plane polygons does not shield wide-area
    slot-detour currents on a single unbacked ground plane.
    """
    names = [ly.name for ly in copper_layers]
    poly_area: dict[str, float] = {n: 0.0 for n in names}
    for p in board.polygons:
        if p.layer in poly_area:
            g = _to_polygon_geom(p)
            if not g.is_empty:
                poly_area[p.layer] += float(g.area)
    max_area = max(poly_area.values(), default=0.0)
    is_plane = {n: (max_area <= 0.0 or poly_area[n] >= 0.05 * max_area) for n in names}
    unbacked_h_m = mm_to_m(max(0.8, min(6.0, math.sqrt(max(max_area, 16.0)) / (2.0 * math.pi))))

    heights: dict[str, float] = {}
    for i, name in enumerate(names):
        neighbor_dists: list[float] = []
        for j in range(i - 1, -1, -1):
            if is_plane[names[j]]:
                t_m, _, _ = _dielectric_between_layers(board, name, names[j], z_map_mm)
                neighbor_dists.append(t_m)
                break
        for j in range(i + 1, len(names)):
            if is_plane[names[j]]:
                t_m, _, _ = _dielectric_between_layers(board, name, names[j], z_map_mm)
                neighbor_dists.append(t_m)
                break
        if not neighbor_dists:
            heights[name] = unbacked_h_m
        elif len(neighbor_dists) == 1:
            heights[name] = max(neighbor_dists[0], 5.0e-5)
        else:
            # Parallel upper/lower plane cavities reduce effective sheet inductance.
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
    """Extract an ordered polyline for *net* starting closest to *anchor_xy* (with via hops)."""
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


_HEX_UUID_RE = re.compile(r"^[0-9a-f]{32}$", re.I)


def _is_clean_part_text(text: Any) -> bool:
    s = str(text or "").strip()
    return bool(
        s
        and not s.startswith("={")
        and not _HEX_UUID_RE.fullmatch(s)
        and s.upper() not in {"NONE", "NULL", "-"}
    )


def _enrich_components_with_pinout(
    components: Sequence[Component],
    pinout: ProjectPinNetlist | None,
) -> dict[str, Component]:
    """Build refdes -> Component map enriched with schematic MPN/value/description from *pinout*."""
    comp_map: dict[str, Component] = {c.refdes: c for c in components if c.refdes}
    if pinout is None:
        return comp_map
    sch_by_ref = {cp.designator: cp for cp in pinout.components if cp.designator}
    if not sch_by_ref:
        return comp_map
    enriched: dict[str, Component] = {}
    for ref, comp in comp_map.items():
        scp = sch_by_ref.get(ref)
        if scp is None:
            enriched[ref] = comp
            continue
        dev = scp.device if isinstance(scp.device, Mapping) else {}
        merged_attrs = {**dev, **(comp.attributes or {})}
        if _is_clean_part_text(scp.symbol) and "symbol" not in merged_attrs:
            merged_attrs["symbol"] = str(scp.symbol).strip()
        eff_val = comp.value
        if not _is_clean_part_text(eff_val):
            for cand in (
                dev.get("model"),
                dev.get("title"),
                dev.get("value"),
                scp.value,
                scp.symbol,
                dev.get("part_name"),
            ):
                if _is_clean_part_text(cand):
                    eff_val = str(cand).strip()
                    break
        eff_fp = comp.footprint_name
        if not _is_clean_part_text(eff_fp):
            for cand in (dev.get("package"), scp.footprint):
                if _is_clean_part_text(cand):
                    eff_fp = str(cand).strip()
                    break
        enriched[ref] = replace(
            comp,
            value=eff_val,
            footprint_name=eff_fp,
            attributes=merged_attrs,
        )
    return enriched


def _auto_detect_decaps(
    board: BoardGeometry,
    gnd_net: str,
    copper_layer_names: Sequence[str],
    default_board_thickness_mm: float = 1.6,
    intent: PowerIntent | None = None,
    deferred_pairs: list | None = None,
    *,
    power_nets: set[str] | None = None,
    pinout: ProjectPinNetlist | None = None,
) -> list[DecapElement]:
    """Identify decoupling capacitors ``C*`` bridging a power net and *gnd_net*."""
    comp_map: dict[str, Component] = _enrich_components_with_pinout(board.components, pinout)
    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    pad_pairs = []
    decaps: list[DecapElement] = []
    if intent is not None:
        intent = intent.with_declared_loads()
    for ref in sorted(pads_by_ref, key=natural_sort_key):
        if _is_mechanical_component(ref, comp_map.get(ref)) or not _is_capacitor_component(
            ref, comp_map.get(ref)
        ):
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
        nominal_f, body_esl_h, esr_ohm = parse_capacitance_farads(val_txt, fp_txt)
        dielectric = "unknown"
        decap_source = "package_template"
        decap_conf: ConfidenceLevel = "medium"
        decap_basis = f"package {fp_txt or 'SMD'} body RL"

        rail = intent.get_rail(pwr_pads[0].net) if intent is not None else None
        bias_v = (
            abs(float(rail.nominal_voltage_v))
            if (rail is not None and rail.nominal_voltage_v is not None)
            else abs(float(guess_voltage_from_net_name(pwr_pads[0].net) or 0.0))
        )
        temp_c = float(intent.ambient_temp_c) if intent is not None else 25.0
        model_spec = (intent.models or {}).get("capacitors", {}).get(ref) if intent else None

        if comp is not None:
            cap_f = capacitor_fields(comp)
            if cap_f.nominal is not None and cap_f.nominal > 0:
                nominal_f = float(cap_f.nominal)
            if cap_f.dielectric and cap_f.dielectric != "unknown":
                dielectric = cap_f.dielectric
            cap_model = cap_f.model(bias_v=bias_v)
            if cap_model is not None:
                if cap_model.get("dielectric") and cap_model["dielectric"] != "unknown":
                    dielectric = str(cap_model["dielectric"])
                if cap_f.esl is not None:
                    body_esl_h = float(cap_f.esl)
                elif is_non_mlcc_dielectric(dielectric):
                    body_esl_h = float(cap_model["esl_h"])
                if cap_f.esr is not None:
                    esr_ohm = float(cap_f.esr)
                elif is_non_mlcc_dielectric(dielectric):
                    esr_ohm = float(cap_model["esr_ohm"])
                if cap_f.package:
                    decap_basis = f"passive_fields {cap_f.package} ({dielectric})"
                    if cap_f.rated is not None and cap_f.dielectric != "unknown":
                        decap_source = "board_attribute"
                        decap_conf = "high"
            # Datasheet catalog passive override (e.g. TAJB476K010RNJ, GRM/CL exact entries)
            pspec = lookup_passive_spec(component=comp)
            if pspec is not None and pspec.category == "passive_mlcc":
                if isinstance(pspec.params.get("esr_mohm"), (int, float)):
                    esr_ohm = float(pspec.params["esr_mohm"]) * 1.0e-3
                if isinstance(pspec.params.get("dielectric"), str):
                    dielectric = str(pspec.params["dielectric"]).upper()
                decap_source = "datasheet_catalog"
                decap_conf = pspec.confidence  # type: ignore[assignment]
                decap_basis = f"{pspec.canonical_name} ({pspec.datasheet_ref})"

        is_user_model_spec = bool(
            model_spec is not None
            and intent is not None
            and not getattr(intent, "auto_inferred", False)
        )
        if isinstance(model_spec, dict):
            spec_nom = model_spec.get("nominal_f") or model_spec.get("capacitance_f")
            if isinstance(spec_nom, (int, float)) and spec_nom > 0:
                nominal_f = float(spec_nom)
            body_esl_h = float(model_spec.get("esl_h", body_esl_h))
            esr_ohm = float(model_spec.get("esr_ohm", esr_ohm))
            if is_user_model_spec:
                decap_source = "user"
                decap_conf = "high"
                decap_basis = f"explicit capacitor model override ({ref})"
        elif model_spec is not None:
            spec_nom = getattr(model_spec, "nominal_f", None) or getattr(
                model_spec, "capacitance_f", None
            )
            if isinstance(spec_nom, (int, float)) and spec_nom > 0:
                nominal_f = float(spec_nom)
            body_esl_h = float(getattr(model_spec, "esl_h", body_esl_h))
            esr_ohm = float(getattr(model_spec, "esr_ohm", esr_ohm))
            if is_user_model_spec:
                decap_source = "user"
                decap_conf = "high"
                decap_basis = f"explicit capacitor model override ({ref})"

        derating = None
        c_eff = nominal_f
        if comp is not None and (intent is not None or bias_v > 0.0):
            derating = resolve_capacitor_derating(
                comp,
                nominal_f,
                bias_v,
                temperature_c=temp_c,
                model_spec=model_spec,
                c_at_bias=intent.c_at_bias.get(ref) if intent is not None else None,
            )
            if derating.get("dielectric") and dielectric == "unknown":
                dielectric = str(derating["dielectric"])
            der_nom = derating.get("nominal_f")
            if isinstance(der_nom, (int, float)) and der_nom > 0:
                nominal_f = float(der_nom)
            c_eff = float(derating["effective_f"])
            # DC bias & temperature derating never increases effective capacitance above nominal.
            if c_eff > nominal_f + 1.0e-15:
                factor = derating.get("factor")
                if isinstance(factor, (int, float)) and 0.0 < float(factor) <= 1.0:
                    nominal_f = max(nominal_f, c_eff / float(factor))
                else:
                    nominal_f = max(nominal_f, c_eff)

        pad_pairs.append((pwr_pads[0], gpad))
        decaps.append(
            DecapElement(
                refdes=ref,
                power_net=pwr_pads[0].net,
                gnd_net=gnd_net,
                layer=_pad_copper_layer(gpad, copper_layer_names),
                x_mm=float(gpad.x_mm),
                y_mm=float(gpad.y_mm),
                capacitance_f=c_eff,
                esl_h=body_esl_h,
                derating=derating,
                esr_ohm=esr_ohm,
                value_text=val_txt,
                footprint=fp_txt,
                nominal_f=nominal_f,
                dielectric=dielectric,
                decap_source=decap_source,
                decap_confidence=decap_conf,
                decap_basis=decap_basis,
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
    """Return True only when a catalog match is a sensitive victim (not aggressor-only IC)."""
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
        board,
        primary_gnd,
        layer_names,
        default_board_thickness_mm,
        eff_intent,
        deferred_pairs,
        pinout=pinout,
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
        eff_intent.analysis.get("inference", {}) if isinstance(eff_intent.analysis, dict) else {}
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
        getattr(eff_intent, "load_groups", None) or getattr(eff_intent, "loads", None) or ()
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
        _to_polygon_geom(p)
        for p in board.polygons
        if p.net == primary_gnd and not _to_polygon_geom(p).is_empty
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
    # so secondary domains (e.g. AGND bridged via 0-ohm R3 or bead L7)
    # anchor at their star-ground bridge!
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
            if _is_connector_component(sr, comp_map.get(sr)) and sr in gnd_pads_by_ref
        ]
    )
    if ref_anchor_pad is None and is_secondary_gnd_domain and primary_bridge_refs:
        ref_anchor_pad = _pick_pour_pad(primary_bridge_refs)
    if ref_anchor_pad is None:
        ref_anchor_pad = _pick_pour_pad(
            [
                sr
                for sr in source_refs_ordered
                if sr in gnd_pads_by_ref and not _is_passive_by_footprint(sr, comp_map.get(sr))
            ]
        )
    if ref_anchor_pad is None:
        conn_refs = [
            r
            for r in sorted(gnd_pads_by_ref, key=natural_sort_key)
            if _is_connector_component(r, comp_map.get(r))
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

    def _pad_anchor(pad: Pad) -> dict[str, Any]:
        return {
            "label": f"{pad.refdes}.{pad.pin} (0V 参考地)",
            "refdes": pad.refdes,
            "pin": pad.pin,
            "layer": _pad_copper_layer(pad, layer_names),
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
        # SOT-23-5 USB power distribution switch bridging +5V/+3V3 -> OUT_+5V/OUT_+3V3
        # with no inductor.
        fp_txt = (comp.footprint_name or comp.footprint) if comp is not None else ""
        if re.search(r"SOT-?23-?5", fp_txt, re.I):
            rnets = {p.net for p in pads_by_ref.get(ref, ()) if p.net and p.net != primary_gnd}
            has_out_rail = any(re.match(r"^OUT[_-]?\+?\d", n, re.I) for n in rnets)
            if has_out_rail and not any(n in inductor_refs_by_net for n in rnets):
                return True
        return False

    # Pre-cache component catalog matches ONCE per candidate active/clock component
    # (skip obvious passive R/C/L/FB/D/J/CN/TP/H/SW/LED to avoid 5x redundant regex scans).
    reg_cats = frozenset({"power_regulator", "ldo", "charger_pmic", "load_switch", "usb_pd"})
    agg_cats = frozenset(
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
    vic_cats = frozenset(
        {"analog_adc_dac", "opamp_vref", "sensor", "audio", "rf_wireless", "clock_osc"}
    )
    load_cats = frozenset(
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
        if comp.dnp or _is_excluded_passive_or_probe(ref) or _is_connector_component(ref, comp):
            continue
        catalog_spec_by_ref[ref] = match_component_spec(component=comp)

    def _cached_reg_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and (s.category in reg_cats or "source" in s.roles):
            return s
        return None

    def _cached_agg_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and (
            "aggressor" in s.roles or "clock" in s.roles or s.category in agg_cats
        ):
            return s
        return None

    def _cached_vic_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and ("victim" in s.roles or s.category in vic_cats):
            return s
        return None

    def _cached_load_spec(ref: str) -> ComponentSpecMatch | None:
        s = catalog_spec_by_ref.get(ref)
        if s is not None and ("load" in s.roles or s.category in load_cats):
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

    magnetic_sig_net_re = re.compile(r"(?:^|[_.\-])(?:MDI|TX\d|RX\d|RJ45|ETH)", re.I)
    inductor_refs_by_net: dict[str, list[str]] = {}
    inductor_other_nets: dict[str, set[str]] = {}
    inductor_bridges_supply: set[str] = set()
    for l_ref in sorted(pads_by_ref, key=natural_sort_key):
        l_comp = comp_map.get(l_ref)
        if not _is_power_inductor_part(l_ref, l_comp):
            continue
        l_pads = pads_by_ref[l_ref]
        # Power switching inductors have 2 terminals (at most 4 mechanical/parallel pads
        # & <=2 non-GND nets). Multi-winding Ethernet/PoE magnetics (8-24 pins carrying
        # TX/RX/MDI pairs) are NOT buck inductors!
        if len(l_pads) > 4:
            continue
        l_nets = [
            p.net
            for p in l_pads
            if p.net and not is_unassigned_net_name(p.net) and p.net not in gnd_nets
        ]
        uniq_l_nets = sorted(set(l_nets))
        if len(uniq_l_nets) > 2 or any(magnetic_sig_net_re.search(n) for n in uniq_l_nets):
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
        """True when a part is referenced to a different ground domain (e.g. GND_H/AGND)."""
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
        if (
            ohms is not None
            or sum(
                1 for r in refs_by_net.get(other_n, ()) if _is_mosfet_component(r, comp_map.get(r))
            )
            >= 2
        ):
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
            p for n in preferred_nets for p in shunt_gnd_pads_by_net.get(n, ()) if not _is_anchor(p)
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
            or _is_connector_component(ref, comp)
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
        # SOT-23-6 / ESOP / QFN buck IC bridging a supply rail and an auto-named
        # inductor node with FB pin.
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
            # Do not cross galvanic isolation when the paired inductor's nets
            # only sit on another GND.
            ind_refs_here = {
                lr
                for n in (verified_phase_nets or sw_named_nets)
                for lr in inductor_refs_by_net.get(n, ())
            }
            ind_gnd_nets = {
                p.net for lr in ind_refs_here for p in pads_by_ref.get(lr, ()) if p.net in gnd_nets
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
            wf_basis = (
                f"confirmed intent switcher ({ref}): f_sw={fsw_hz * 1e-3:g} kHz, D={duty:.2f}"
            )
        elif sw_spec is not None and (fsw_from_catalog or "iout_max_a" in sw_spec.params):
            wf_source = "datasheet_catalog"
            wf_conf = sw_spec.confidence if vin_in_spec else "medium"  # type: ignore[assignment]
            wf_assumed = not vin_in_spec
            wf_basis = (
                f"{sw_spec.canonical_name} ({sw_spec.datasheet_ref}): "
                f"f_sw={fsw_note or f'{fsw_hz * 1e-3:g} kHz'}, t_r={tr_ns:g} ns, "
                f"D={duty:.2f} ({duty_note}), I_pk={i_est:.3g} A ({i_note})"
            )
        elif duty_from_rails or (draft_sw is not None and getattr(draft_sw, "frequency_hz", None)):
            wf_source = "power_tree_derived"
            wf_conf = "medium"
            wf_assumed = False
            wf_basis = (
                f"power tree ({ref}): f_sw={fsw_hz * 1e-3:g} kHz, D={duty:.2f} ({duty_note}), "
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
                        layer=_pad_copper_layer(gpad, layer_names),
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
                    layer=_pad_copper_layer(gpad, layer_names),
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
                    waveform_basis=(
                        "unverified SW-named candidate (no paired inductor or switcher IC)"
                    ),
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
    for _rank_key, spec in sorted(
        best_by_phase.values(), key=lambda item: (item[0][0], natural_sort_key(item[1].refdes))
    ):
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
            or _is_connector_component(ref, comp)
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
                    label=(
                        f"{ref} {agg_spec.canonical_name} "
                        f"{'栅极驱动' if is_gate else '电机驱动'}地回路"
                    ),
                    kind="switching_power",
                    layer=_pad_copper_layer(gpad, layer_names),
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
                    layer=_pad_copper_layer(gpad, layer_names),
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
                    layer=_pad_copper_layer(gpad, layer_names),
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
                    waveform_basis=(
                        "Relay/solenoid driver transient estimate (0.5 A, 10 kHz, 50 ns)"
                    ),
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
                    layer=_pad_copper_layer(gpad, layer_names),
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
                    waveform_source="interface_profile"
                    if f_clk is not None
                    else "heuristic_default",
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
    for d_ref, _d_comp in comp_map.items():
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
                layer=_pad_copper_layer(gpad, layer_names),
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
            or _is_connector_component(ref, comp)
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
                layer=_pad_copper_layer(gpad, layer_names),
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
            or _is_connector_component(ref, comp)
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
            # Prefer treating sensitive analog/RF/ADC/sensor ICs as victims
            # unless no other pads exist.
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
                f"I_pk={i_est * 1e3:.1f} mA ({i_key}), "
                f"f_act={ld_f_hz * 1e-6:g} MHz, t_r={tr_ns:g} ns"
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
                layer=_pad_copper_layer(gpad, layer_names),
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
        # before falling back to a synthetic copper injection point;
        # NEVER pick a passive C*/R*/L*/D*!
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
            and not _is_connector_component(r_key, comp_map.get(r_key))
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
                    layer=_pad_copper_layer(far_pad, layer_names),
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
                ext_pts = (
                    list(getattr(target_poly, "exterior", target_poly).coords)
                    if hasattr(target_poly, "exterior")
                    else []
                )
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
            (ref for ref in gnd_pads_by_ref if _is_connector_component(ref, comp_map.get(ref))),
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
                        min(
                            (math.hypot(p.x_mm - x, p.y_mm - y) for x, y in active_xy), default=0.0
                        ),
                    ),
                )
                ref_anchor = _pad_anchor(far_ref)
                notes.append(
                    f"{ref_anchor_pad.refdes}.{ref_anchor_pad.pin} 与注入源重合，"
                    f"自动参考地改用 {ref_anchor['label']}。"
                )

    # --- Victims / Sensitive Probes ---
    # 0. Datasheet-catalog verified sensitive victims
    # (precision ADC/DAC, Audio, CSA/OpAmp, VREF, RF, Sensor, Xtal).
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_connector_component(ref, comp)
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
                layer=_pad_copper_layer(gpad, layer_names),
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

    # 1. Analog / VREF / ADC / Sensor references (active silicon only;
    # passive NTC thermistors excluded).
    for ref in sorted(gnd_pads_by_ref, key=natural_sort_key):
        comp = comp_map.get(ref)
        if (
            ref in used_vic_refs
            or _is_excluded_passive_or_probe(ref)
            or _POWER_INDUCTOR_REF_RE.match(ref)
            or _is_connector_component(ref, comp)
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
            or (_is_connector_component(ref, comp) and not _XTAL_REF_RE.match(ref))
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
        if _is_connector_component(ref, comp):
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
                victim_source="heuristic_default",
                victim_confidence="medium",
                victim_basis=f"external connector {ref} common-mode budget 20 mV",
            )
        )
        used_vic_refs.add(ref)

    # Prefer independent probes to measuring the injection pad itself.
    victims = [
        v
        for v in victims
        if not any(
            a.enabled and a.layer == v.layer and math.hypot(a.x_mm - v.x_mm, a.y_mm - v.y_mm) < 1e-3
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
            if _VICTIM_ACTIVE_RE.match(ref_p) and not _is_connector_component(ref_p, comp_p):
                tier = 0
            elif _is_connector_component(ref_p, comp_p):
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
class _ViaTransfer:
    """Frequency-independent mapping from contact edges to dielectric gaps."""

    contacts: list[tuple[np.ndarray, np.ndarray]]
    segment_ids: np.ndarray
    gap_ids: np.ndarray
    direction: np.ndarray
    plane_pair: np.ndarray
    n_gaps: int

    @classmethod
    def build(cls, via_meta, active_mask):
        counts = np.count_nonzero(active_mask, axis=(1, 2))
        planes = counts >= max(16, int(0.05 * counts.max()))
        multi = np.count_nonzero(planes) >= 2
        segments = [seg for meta in via_meta for seg in meta.segments]
        groups: dict[int, list[int]] = {}
        ids, gaps, signs, pairs = [], [], [], []
        for i, seg in enumerate(segments):
            groups.setdefault(seg.edge_end - seg.edge_start, []).append(i)
            lo, hi = sorted((seg.l_a, seg.l_b))
            for gap in range(lo, hi):
                ids.append(i)
                gaps.append(gap)
                signs.append(1 if seg.l_a < seg.l_b else -1)
                pairs.append(not multi or (planes[lo] and planes[hi]))
        # Keep each segment's original contact order and np.sum reduction.
        contacts = []
        for width, group in groups.items():
            starts = np.array([segments[i].edge_start for i in group])
            contacts.append((np.asarray(group), starts[:, None] + np.arange(width)))
        return cls(
            contacts,
            np.asarray(ids, int),
            np.asarray(gaps, int),
            np.asarray(signs, float),
            np.asarray(pairs, bool),
            max(1, len(counts) - 1),
        )

    def transfer(self, currents):
        segments = np.empty(sum(len(group) for group, _ in self.contacts), complex)
        for group, edges in self.contacts:
            segments[group] = np.sum(currents[edges], axis=1)
        signed = self.direction * segments[self.segment_ids]
        magnitudes = np.abs(signed)
        # Preserve barrel order within each gap, including reverse and blind vias.
        keep = self.plane_pair
        absolute = np.bincount(self.gap_ids[keep], magnitudes[keep], minlength=self.n_gaps)
        if absolute.max() <= 1e-12:
            keep = slice(None)
            absolute = np.bincount(self.gap_ids, magnitudes, minlength=self.n_gaps)
        net = np.zeros(self.n_gaps, complex)
        np.add.at(net, self.gap_ids[keep], signed[keep])
        return float(np.max(np.abs(net))), float(np.max(np.maximum(np.abs(net), 0.5 * absolute)))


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
    via_transfer: _ViaTransfer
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
    agg_port_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))
    agg_ret_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))
    vic_ref_gnd_nodes: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.int32))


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
    cap,
    active_mask,
    node_id,
    layer_names,
    x_coords,
    y_coords,
    z_map_mm,
    planes,
    n_gnd_nodes,
    ideal,
):
    """Project a routed mounting pair using the same law during remesh and port edits."""
    layer_z_mm = [z_map_mm[name] for name in layer_names]
    gl, gx, gy = cap.ground_contact or (cap.layer, cap.x_mm, cap.y_mm)
    hit = _nearest_active_node(active_mask, node_id, layer_names, x_coords, y_coords, gl, gx, gy)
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
        port = ideal.setdefault(cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal))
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
                abs(via.x_mm - px) < 0.05 and abs(via.y_mm - py) < 0.05 for px, py in gnd_tht_pad_xy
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
            discretization.requested_dx_mm,
            discretization.max_grid_cells,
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
        if any(p.get("landing") == "trace" and p["contact"] == contact for p in c.mounting["power"])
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
    ideal: dict[str, int] = {}
    ideal_frozen = False
    rail_nodes = {}

    # Bound the displacement introduced by rasterization. A missing contact
    # is preferable to a jumper across a split to a distant, same-net island.
    contact_radius_sq = (math.hypot(dx, dy) + 0.3) ** 2
    gnd_layer_rc = {li: np.nonzero(active_mask[li]) for li in range(len(layer_names))}

    # Lazily verify whether a power contact that lost its coarse-grid cell to co-planar GND
    # actually lands on real power-net copper (trace or pour) on that layer.
    rail_copper_cache: dict[tuple[str, str], list[BaseGeometry]] = {}

    def _has_real_rail_copper_at(net: str, layer_name: str, px: float, py: float) -> bool:
        key = (net, layer_name)
        geoms = rail_copper_cache.get(key)
        if geoms is None:
            geoms = []
            for p in board.polygons:
                if p.net == net and p.layer == layer_name:
                    g = _to_polygon_geom(p)
                    if not g.is_empty:
                        geoms.append(g)
            for t in board.traces:
                if t.net == net and t.layer == layer_name:
                    geoms.append(
                        LineString([t.start_mm, t.end_mm]).buffer(
                            max(0.5 * float(t.width_mm), 0.1), cap_style=1, quad_segs=4
                        )
                    )
            rail_copper_cache[key] = geoms
        if not geoms:
            return False
        pt = Point(px, py).buffer(0.25, quad_segs=4)
        return any(g.intersects(pt) for g in geoms)

    def _occluded_by_coplanar_gnd(layer_name: str, px: float, py: float) -> bool:
        if layer_name not in layer_names:
            return False
        li = layer_names.index(layer_name)
        c_idx = int(np.clip(np.argmin(np.abs(x_coords - px)), 0, len(x_coords) - 1))
        r_idx = int(np.clip(np.argmin(np.abs(y_coords - py)), 0, len(y_coords) - 1))
        return bool(copper_mask[li, r_idx, c_idx])

    def ground_port(cap, contact):
        if contact is None:
            return None
        gl, gx, gy = contact
        strict = bool(cap.ground_contact or cap.mounting is not None)
        if strict and gl in layer_names:
            layer = layer_names.index(gl)
            # A hit at the same XY on a different layer is not a contact.
            rr, cc = gnd_layer_rc[layer]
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
            if ideal_frozen:
                return ideal.get(cap.power_net)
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
            # On 2-layer / co-planar split boards, a narrow power trace or pour island can share a
            # coarse raster cell with adjacent GND copper (~copper_mask wipes out planes.rail_id).
            # When mounting verified continuity (not disconnected_copper/no_landing) AND real
            # power-net copper exists at (pl, px, py) under a GND-occluded cell, bind to the
            # rail's AC supply terminal instead of silently deleting the decoupling capacitor.
            mt = cap.mounting or {}
            p_stat = mt.get("power_status")
            if (
                p_stat in {"ok", "limited", "outside_search", "unsupported_pad_layer"}
                and _occluded_by_coplanar_gnd(pl, px, py)
                and _has_real_rail_copper_at(cap.power_net, pl, px, py)
            ):
                if ideal_frozen:
                    return ideal.get(cap.power_net)
                return ideal.setdefault(
                    cap.power_net, n_gnd_nodes + len(planes.coords) + len(ideal)
                )
            return None
        return int(planes.nodes[li[nearest], rr[nearest], cc[nearest]])

    # A mounting search that only ran out of window (``outside_search``) or met a through-hole
    # pad (``unsupported_pad_layer``) never proves the capacitor is disconnected. Fall back
    # to the soldered pad itself within the same bounded contact radius. A proven open
    # (``disconnected_copper``/``no_landing``) stays unbound.
    unresolved = {"outside_search", "unsupported_pad_layer", "limited", "ok"}
    cap_pads: dict[tuple[str, str], list[Pad]] = {}
    if cfg.include_decaps and decaps:
        cap_refs = {c.refdes for c in decaps}
        for pad in board.pads:
            if pad.refdes in cap_refs:
                cap_pads.setdefault((pad.refdes, pad.net), []).append(pad)

    def pad_fallback(cap, net, resolve):
        mt = cap.mounting or {}
        if (
            mt.get("method") != "package_only"
            or mt.get("power_status") not in unresolved
            or mt.get("ground_status") not in unresolved
        ):
            return None
        for pad in cap_pads.get((cap.refdes, net), ()):
            p_layer = _pad_copper_layer(pad, layer_names)
            # A plated barrel touches every copper layer it spans.
            layers = layer_names if pad.drill_mm > 0.0 or p_layer not in layer_names else (p_layer,)
            for name in layers:
                hit = resolve(cap, (name, float(pad.x_mm), float(pad.y_mm)))
                if hit is not None:
                    return hit
        return None

    if cfg.include_decaps:
        for cap in decaps:
            if cap.gnd_net != gnd_net:
                continue
            default = None if cap.mounting is not None else (cap.layer, cap.x_mm, cap.y_mm)
            g_contact = cap.ground_contact or (cap.mounting or {}).get("ground_contact") or default
            ground = ground_port(cap, g_contact)
            if ground is None and g_contact is None:
                ground = pad_fallback(cap, cap.gnd_net, ground_port)
            if ground is None:
                continue
            p_contact = cap.power_contact or (cap.mounting or {}).get("power_contact") or default
            port = power_port(cap, p_contact)
            if port is None and p_contact is None:
                port = pad_fallback(cap, cap.power_net, power_port)
            if port is None:
                continue
            du.append(ground)
            dv.append(port)
            bound_decaps.append(cap)
    ideal_frozen = True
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
    antipad_radius_cells = max(1, int(math.ceil(1.15 / max(min(dx, dy), 0.1))))
    ref_refdes = str(ref_anchor.get("refdes", "") or "").strip()
    anchors = list(ideal.values())
    for rail in planes.rails:
        # Only a DC supply is an AC short to the source reference. A switching node or a
        # control pour that happens to lie under the anchor stays a floating conductor.
        if not _is_dc_supply_rail_net(board, rail) or _is_phase_node_name(rail):
            continue
        port = planes.port(ref_li, ref_r, ref_c, rail, max_radius_cells=antipad_radius_cells)
        if port < 0 and ref_refdes:
            for p in board.pads:
                if p.refdes == ref_refdes and p.net == rail:
                    pl_name = _pad_copper_layer(p, layer_names)
                    p_li = layer_names.index(pl_name) if pl_name in layer_names else ref_li
                    p_c = int(np.clip(np.argmin(np.abs(x_coords - p.x_mm)), 0, len(x_coords) - 1))
                    p_r = int(np.clip(np.argmin(np.abs(y_coords - p.y_mm)), 0, len(y_coords) - 1))
                    port = planes.port(p_li, p_r, p_c, rail, max_radius_cells=antipad_radius_cells)
                    if port >= 0:
                        break
        if port >= 0:
            anchors.append(port)
    ref_cav_nodes = np.array(sorted(set(anchors)), dtype=np.int32)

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
        via_transfer=_ViaTransfer.build(copper.via_meta, active_mask),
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
    is_x_all = u_rc[:, 2] != v_rc[:, 2]
    dw_all_mm = np.where(is_x_all, mesh.dy_mm, mesh.dx_mm)
    ds_all_mm = np.where(is_x_all, mesh.dx_mm, mesh.dy_mm)
    h_arr_m = np.asarray(mesh.layer_h_eff_m, float)
    l_edge_gnd = MU_0 * h_arr_m[mesh.h_layer]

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

        # Orient polyline starting from the endpoint nearest (agg.x_mm, agg.y_mm) so the
        # ground return image current flows away from the +1 A GND injection port.
        pts = list(agg.trace_path_mm)
        if math.hypot(pts[-1][0] - agg.x_mm, pts[-1][1] - agg.y_mm) < math.hypot(
            pts[0][0] - agg.x_mm, pts[0][1] - agg.y_mm
        ):
            pts = pts[::-1]

        # Target reference GND layer closest in Z to agg.trace_layer (or agg.layer).
        src_layer = agg.trace_layer if agg.trace_layer in mesh.layer_names else agg.layer
        src_li = mesh.layer_names.index(src_layer) if src_layer in mesh.layer_names else 0
        active_layers = [li for li in range(n_layers) if np.any(mesh.active_mask[li])]
        edge_layers = mesh.h_layer if all_edge_layers is None else all_edge_layers
        adjacent = [
            li for li in active_layers if abs(li - src_li) == 1 and np.any(edge_layers == li)
        ]
        cand_layers = adjacent or active_layers
        if not cand_layers:
            out.append(
                (
                    np.zeros(0, dtype=np.int32),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.float64),
                    np.zeros(0, dtype=np.int32),
                )
            )
            continue
        ref_li = min(
            cand_layers,
            key=lambda li: (
                abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li])
                + (0.05 if li == src_li and len(cand_layers) > 1 else 0.0),
                li,
            ),
        )
        layer_eids = np.nonzero(mesh.h_layer == ref_li)[0]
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

        h_mm = max(abs(mesh.layer_z_mm[ref_li] - mesh.layer_z_mm[src_li]), 0.12)
        corridor_mm = max(3.0 * max(mesh.dx_mm, mesh.dy_mm), 6.0 * h_mm)
        mx_l = emx[layer_eids]
        my_l = emy[layer_eids]
        ux_l = eux[layer_eids]
        uy_l = euy[layer_eids]
        dw_l = dw_all_mm[layer_eids]
        ds_l = ds_all_mm[layer_eids]

        i_img_gnd = np.zeros(len(mesh.h_u), dtype=np.float64)
        i_local = np.zeros(len(layer_eids), dtype=np.float64)
        for p0, p1 in zip(pts[:-1], pts[1:], strict=False):
            sx, sy = p1[0] - p0[0], p1[1] - p0[1]
            slen = math.hypot(sx, sy)
            if slen < 1.0e-6:
                continue
            tx, ty = sx / slen, sy / slen
            px = mx_l - p0[0]
            py = my_l - p0[1]
            proj = px * tx + py * ty
            overlap = np.clip(
                (np.minimum(proj + 0.5 * ds_l, slen) - np.maximum(proj - 0.5 * ds_l, 0.0))
                / np.maximum(ds_l, 1.0e-9),
                0.0,
                1.0,
            )
            in_span = overlap > 1.0e-6
            if not np.any(in_span):
                continue
            perp = np.abs(px[in_span] * (-ty) + py[in_span] * tx)
            close = perp <= corridor_mm
            if not np.any(close):
                continue
            idxs = np.nonzero(in_span)[0][close]
            r_perp = perp[close]
            hw = 0.5 * dw_l[idxs]
            # Exact cell-integrated Poisson image distribution (sums transversely to 1.0 A).
            w_trans = (np.arctan((r_perp + hw) / h_mm) - np.arctan((r_perp - hw) / h_mm)) / math.pi
            norm_corr = (
                2.0 * math.atan((corridor_mm + 0.5 * float(np.mean(dw_l[idxs]))) / h_mm) / math.pi
            )
            w_trans = w_trans / max(norm_corr, 0.5)
            align = -(ux_l[idxs] * tx + uy_l[idxs] * ty)
            i_local[idxs] += overlap[idxs] * w_trans * align
        i_img_gnd[layer_eids] = i_local
        # When ref_li has a split/slot opening over a secondary GND plane (e.g. 4L stitched split),
        # high-speed trace flux penetrates through the void onto the secondary GND plane.
        if agg.kind == "high_speed_io" and all_edge_layers is None:
            backup_layers = [
                li for li in active_layers if li != ref_li and np.any(edge_layers == li)
            ]
            if backup_layers:
                b_li = min(
                    backup_layers,
                    key=lambda li: (abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li]), li),
                )
                b_eids = np.nonzero(mesh.h_layer == b_li)[0]
                if len(b_eids):
                    u_b, v_b = u_rc[b_eids], v_rc[b_eids]
                    in_void = (~mesh.active_mask[ref_li, u_b[:, 1], u_b[:, 2]]) | (
                        ~mesh.active_mask[ref_li, v_b[:, 1], v_b[:, 2]]
                    )
                    b_eids = b_eids[in_void]
                if len(b_eids):
                    hb_mm = max(abs(mesh.layer_z_mm[b_li] - mesh.layer_z_mm[src_li]), 0.12)
                    cb_mm = max(3.0 * max(mesh.dx_mm, mesh.dy_mm), 6.0 * hb_mm)
                    mxb, myb = emx[b_eids], emy[b_eids]
                    uxb, uyb = eux[b_eids], euy[b_eids]
                    dwb, dsb = dw_all_mm[b_eids], ds_all_mm[b_eids]
                    ib_loc = np.zeros(len(b_eids), dtype=np.float64)
                    for p0, p1 in zip(pts[:-1], pts[1:], strict=False):
                        sx, sy = p1[0] - p0[0], p1[1] - p0[1]
                        slen = math.hypot(sx, sy)
                        if slen < 1.0e-6:
                            continue
                        tx, ty = sx / slen, sy / slen
                        px, py = mxb - p0[0], myb - p0[1]
                        proj = px * tx + py * ty
                        ov = np.clip(
                            (np.minimum(proj + 0.5 * dsb, slen) - np.maximum(proj - 0.5 * dsb, 0.0))
                            / np.maximum(dsb, 1.0e-9),
                            0.0,
                            1.0,
                        )
                        sp_m = ov > 1.0e-6
                        if not np.any(sp_m):
                            continue
                        perp = np.abs(px[sp_m] * (-ty) + py[sp_m] * tx)
                        cl_m = perp <= cb_mm
                        if not np.any(cl_m):
                            continue
                        b_idxs = np.nonzero(sp_m)[0][cl_m]
                        rp = perp[cl_m]
                        hwb = 0.5 * dwb[b_idxs]
                        wt = (
                            np.arctan((rp + hwb) / hb_mm) - np.arctan((rp - hwb) / hb_mm)
                        ) / math.pi
                        nc = (
                            2.0
                            * math.atan((cb_mm + 0.5 * float(np.mean(dwb[b_idxs]))) / hb_mm)
                            / math.pi
                        )
                        ib_loc[b_idxs] += (
                            ov[b_idxs]
                            * (wt / max(nc, 0.5))
                            * (-(uxb[b_idxs] * tx + uyb[b_idxs] * ty))
                        )
                    i_img_gnd[b_eids] += ib_loc

        l_mut_gnd = i_img_gnd * l_edge_gnd
        if (
            agg.kind == "high_speed_io"
            and all_edge_layers is None
            and hasattr(mesh, "coupling")
            and mesh.coupling is not None
            and len(mesh.coupling.groups) > 0
            and len(mesh.ac_geom) >= len(mesh.h_u)
        ):
            n_gnd_e = len(mesh.h_u)
            i_ac = np.zeros(len(mesh.ac_geom), dtype=np.float64)
            i_ac[:n_gnd_e] = i_img_gnd
            l_mut_ac = np.zeros(len(mesh.ac_geom), dtype=np.float64)
            l_mut_ac[:n_gnd_e] = l_mut_gnd
            for edges, widths, _cross, inductance in mesh.coupling.groups:
                i_s = i_ac[edges]
                if not np.any(i_s):
                    continue
                w_inv_sqrt = 1.0 / np.sqrt(np.maximum(widths, 1.0e-12))
                flux = ((i_s * w_inv_sqrt) @ inductance.T) * w_inv_sqrt
                l_mut_ac[edges] = flux
            l_mut_gnd = l_mut_ac[:n_gnd_e]
        nz = np.abs(l_mut_gnd) > 1.0e-16
        sel_eids = np.nonzero(nz)[0].astype(np.int32)
        sel_lmut = l_mut_gnd[sel_eids]
        out.append(
            (
                sel_eids,
                np.sign(sel_lmut),
                np.abs(sel_lmut),
                mesh.h_layer[sel_eids].astype(np.int32),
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
    mutual = np.empty(0, complex)
    if not (cfg.include_inductance and omega) or len(geom) == 0:
        return geom * (1.0 / internal)[layer], mutual

    # Full-width plane cells (frac == 1) preserve exact parallel-plate sheet inductance
    # mu0 * h_eff / geom. Sub-cell narrow traces / boundary slivers (frac < 1) keep exact
    # resistive scaling internal / geom while capping inductance by Wheeler microstrip
    # fringing so thin slivers never blow up by 1 / w_eff.
    dx_m = float(mesh.dx_mm) * 1.0e-3
    dy_m = float(mesh.dy_mm) * 1.0e-3
    if getattr(coupling, "is_x", None) is not None and len(coupling.is_x) == len(geom):
        is_x = coupling.is_x
    elif len(geom) == len(mesh.h_axis):
        is_x = mesh.h_axis == 0
    else:
        is_x = np.ones(len(geom), dtype=bool)
    dw_m = np.where(is_x, dy_m, dx_m)
    ds_m = np.where(is_x, dx_m, dy_m)
    aspect = dw_m / np.maximum(ds_m, 1.0e-12)
    frac = np.clip(geom / np.maximum(aspect, 1.0e-12), 1.0e-6, 1.0)
    if np.all(frac >= 0.999999):
        z = internal + 1j * omega * MU_0 * np.array(mesh.layer_h_eff_m)
        diag = geom * (1.0 / z)[layer]
        mutual = coupling.admittance(omega, internal, layer, diag)
        return diag, mutual

    h_arr = np.asarray(mesh.layer_h_eff_m, float)
    t_arr = np.asarray(mesh.layer_thicknesses_m, float)
    h_e = h_arr[layer]
    t_e = np.maximum(t_arr[layer], 1.0e-6)
    z_int_edge = internal[layer] / np.maximum(geom, 1.0e-12)
    w_eff_t = frac * dw_m + (t_e / math.pi) * (1.0 + np.log(1.0 + 2.0 * h_e / t_e))
    l_wheeler = (
        ds_m * (MU_0 / (2.0 * math.pi)) * np.log(8.0 * h_e / w_eff_t + w_eff_t / (4.0 * h_e))
    )
    l_pp = MU_0 * h_e / np.maximum(geom, 1.0e-12)
    l_edge = np.where(frac < 0.999999, np.minimum(l_pp, l_wheeler), l_pp)
    diag = 1.0 / (z_int_edge + 1j * omega * l_edge)
    inductive_geom = np.where(frac < 0.999999, MU_0 * h_e / np.maximum(l_edge, 1.0e-18), geom)
    mutual = coupling.admittance(omega, internal, layer, diag, inductive_geom=inductive_geom)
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
    has_ret_map = (
        len(mesh.agg_ret_gnd_nodes) == n_agg
        and len(mesh.agg_port_gnd_nodes) == n_agg
        and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd_nodes)
    )
    for m in range(n_agg):
        g_idx = int(agg_gnd_nodes[m])
        if not dir_mask[g_idx]:
            rhs[g_idx, m] += 1.0
        if has_ret_map and int(mesh.agg_ret_gnd_nodes[m]) >= 0:
            r_idx = int(mesh.agg_ret_gnd_nodes[m])
            if 0 <= r_idx < mesh.n_gnd_nodes and not dir_mask[r_idx]:
                rhs[r_idx, m] -= 1.0
        elif use_cav:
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
        if (
            len(mesh.agg_ret_gnd_nodes) == n_agg
            and len(mesh.agg_port_gnd_nodes) == n_agg
            and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd_nodes)
        ):
            for m in range(n_agg):
                r_idx = int(mesh.agg_ret_gnd_nodes[m])
                if 0 <= r_idx < mesh.n_gnd_nodes and not sweep.pattern.fixed[r_idx]:
                    rhs[r_idx, m] -= 1.0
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


def _via_segment_sums(
    metas: Sequence[_CachedViaMeta],
    currents: np.ndarray | None,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> np.ndarray:
    """Sum each barrel locally; a large upstream current must not erase a small via."""
    if bounds is None:
        starts_l = [seg.edge_start for meta in metas for seg in meta.segments]
        if not starts_l:
            return np.empty(0, dtype="<c8")
        starts = np.asarray(starts_l, dtype=np.intp)
        ends = np.asarray([seg.edge_end for meta in metas for seg in meta.segments], dtype=np.intp)
    else:
        starts, ends = bounds
        if len(starts) == 0:
            return np.empty(0, dtype="<c8")
    if currents is None or len(currents) == 0:
        return np.zeros(len(starts), dtype="<c8")
    if np.all(ends > starts) and np.array_equal(ends[:-1], starts[1:]):
        summed = np.add.reduceat(
            currents[starts[0] : ends[-1]], starts - starts[0], dtype=np.complex128
        )
    else:
        # Empty, overlapping or noncontiguous contact ranges retain independent sums.
        summed = [
            np.sum(currents[i:j], dtype=np.complex128) for i, j in zip(starts, ends, strict=True)
        ]
    return np.asarray(summed, dtype="<c8")


def _pack_field_frame(
    mesh: _GndMesh,
    fields: tuple[np.ndarray, np.ndarray | None, np.ndarray, np.ndarray],
    via_currents: np.ndarray,
    candidates: tuple[_CachedViaMeta, ...] = (),
    added_currents: np.ndarray | None = None,
    *,
    layer_counts: Sequence[int] | None = None,
    via_bounds: tuple[np.ndarray, np.ndarray] | None = None,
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
        cnt = (
            layer_counts[i]
            if layer_counts is not None
            else int(np.count_nonzero(mesh.active_mask[i]))
        )
        end = start + cnt
        layers[name] = base64.b64encode(data[start:end].ravel()).decode("ascii")
        start = end
    base_segs = _via_segment_sums(mesh.via_meta, via_currents, via_bounds)
    if candidates:
        cand_segs = _via_segment_sums(candidates, added_currents)
        seg_arr = np.concatenate((base_segs, cand_segs)) if len(base_segs) else cand_segs
    else:
        seg_arr = base_segs
    return {
        "layers": layers,
        "via_a": base64.b64encode(seg_arr.tobytes()).decode("ascii"),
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


def _resolve_reference_gnd_layer(mesh: _GndMesh, trace_layer: str) -> int:
    """Resolve the active GND copper layer adjacent/closest in Z to *trace_layer*."""
    n_layers = len(mesh.layer_names)
    active_layers = [li for li in range(n_layers) if np.any(mesh.active_mask[li])]
    if not active_layers:
        return 0
    if trace_layer not in mesh.layer_names:
        return active_layers[0]
    src_li = mesh.layer_names.index(trace_layer)
    adjacent = [li for li in active_layers if abs(li - src_li) == 1]
    cand = adjacent or active_layers
    return min(
        cand,
        key=lambda li: (
            abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li])
            + (0.05 if li == src_li and len(cand) > 1 else 0.0),
            li,
        ),
    )


def _bilinear_copper_sample(
    arr_2d: np.ndarray,
    mask_2d: np.ndarray,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    x_mm: float,
    y_mm: float,
):
    """Within-copper bilinear sample on one layer; returns ``None`` inside voids/splits."""
    ny, nx = mask_2d.shape
    c_near = int(np.clip(np.argmin(np.abs(x_coords_mm - x_mm)), 0, nx - 1))
    r_near = int(np.clip(np.argmin(np.abs(y_coords_mm - y_mm)), 0, ny - 1))
    if not mask_2d[r_near, c_near]:
        return None
    c1 = int(np.searchsorted(x_coords_mm, x_mm))
    r1 = int(np.searchsorted(y_coords_mm, y_mm))
    c0 = max(0, min(nx - 1, c1 - 1))
    c1 = max(0, min(nx - 1, c1))
    r0 = max(0, min(ny - 1, r1 - 1))
    r1 = max(0, min(ny - 1, r1))
    tx = (
        (x_mm - x_coords_mm[c0]) / max(x_coords_mm[c1] - x_coords_mm[c0], 1.0e-9)
        if c1 > c0
        else 0.0
    )
    ty = (
        (y_mm - y_coords_mm[r0]) / max(y_coords_mm[r1] - y_coords_mm[r0], 1.0e-9)
        if r1 > r0
        else 0.0
    )
    tx = min(1.0, max(0.0, float(tx)))
    ty = min(1.0, max(0.0, float(ty)))
    acc = 0.0j if np.iscomplexobj(arr_2d) else 0.0
    w_tot = 0.0
    for rr, wy in ((r0, 1.0 - ty), (r1, ty)):
        for cc, wx in ((c0, 1.0 - tx), (c1, tx)):
            w = wx * wy
            if w > 0.0 and mask_2d[rr, cc]:
                val = arr_2d[rr, cc]
                if np.isfinite(val):
                    acc = acc + w * val
                    w_tot += w
    if w_tot > 1.0e-12:
        return acc / w_tot
    val_n = arr_2d[r_near, c_near]
    return val_n if np.isfinite(val_n) else None


def _trace_path_has_gnd_span(
    mesh: _GndMesh,
    path_pts_mm: Sequence[tuple[float, float]],
    trace_layer: str | None,
) -> bool:
    """True when *path_pts_mm* spans >= 2 distinct active GND cells and >= 2 grid pitches."""
    if len(path_pts_mm) < 2:
        return False
    line = LineString(path_pts_mm)
    min_len = max(2.0 * min(mesh.dx_mm, mesh.dy_mm), 1.5)
    if float(line.length) < min_len:
        return False
    ref_li = (
        _resolve_reference_gnd_layer(mesh, trace_layer)
        if trace_layer and trace_layer in mesh.layer_names
        else -1
    )
    mask_2d = mesh.active_mask[ref_li] if ref_li >= 0 else np.any(mesh.active_mask, axis=0)
    ny, nx = mask_2d.shape
    cells: set[tuple[int, int]] = set()
    for k in range(16):
        pt = line.interpolate(k / 15.0, normalized=True)
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        if mask_2d[r, c]:
            cells.add((r, c))
            if len(cells) >= 2:
                return True
    return False


def _sample_spatial_profile(
    mesh: _GndMesh,
    v_mag_mv: np.ndarray,
    j_mag: np.ndarray,
    path_pts_mm: Sequence[tuple[float, float]],
    n_samples: int = 44,
    *,
    v_complex_col: np.ndarray | None = None,
    trace_layer: str | None = None,
    driver_ref_v: complex | None = None,
) -> tuple[list[float], list[float], list[float]]:
    """Sample ``(dist_mm, v_mv, j_a_mm2)`` along *path_pts_mm* on the adjacent reference plane."""
    line = LineString(path_pts_mm)
    total_len = float(line.length)
    if total_len <= 1.0e-6:
        return [0.0], [0.0], [0.0]

    use_ref_layer = bool(trace_layer and trace_layer in mesh.layer_names)
    ref_li = _resolve_reference_gnd_layer(mesh, trace_layer or "") if use_ref_layer else -1

    v_complex_3d: np.ndarray | None = None
    if v_complex_col is not None and len(v_complex_col) == mesh.n_gnd_nodes:
        v_complex_3d = np.full(mesh.active_mask.shape, np.nan + 0.0j, dtype=np.complex128)
        v_complex_3d[mesh.active_mask] = v_complex_col

    v_env = np.nanmax(np.where(np.isfinite(v_mag_mv), v_mag_mv, -1.0), axis=0)
    j_env = np.nanmax(np.where(np.isfinite(j_mag), j_mag, -1.0), axis=0)
    ny, nx = v_env.shape

    dists: list[float] = []
    raw_v: list[complex | float | None] = []
    js: list[float] = []
    env_raw_v: list[float | None] = []
    env_js: list[float] = []
    for k in range(n_samples):
        frac = k / float(max(n_samples - 1, 1))
        pt = line.interpolate(frac, normalized=True)
        dists.append(round(frac * total_len, 3))
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        vv_env = float(v_env[r, c])
        jv_env = float(j_env[r, c])
        env_raw_v.append(vv_env if vv_env >= 0.0 else None)
        env_js.append(round(max(jv_env, 0.0), 4))
        if ref_li >= 0:
            if v_complex_3d is not None:
                sv = _bilinear_copper_sample(
                    v_complex_3d[ref_li],
                    mesh.active_mask[ref_li],
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    pt.x,
                    pt.y,
                )
            else:
                sv = _bilinear_copper_sample(
                    v_mag_mv[ref_li],
                    mesh.active_mask[ref_li],
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    pt.x,
                    pt.y,
                )
            sj = _bilinear_copper_sample(
                j_mag[ref_li],
                mesh.active_mask[ref_li],
                mesh.x_coords_mm,
                mesh.y_coords_mm,
                pt.x,
                pt.y,
            )
            raw_v.append(sv)
            # Zero current density on the missing reference plane inside a split/antipad gap.
            js.append(round(max(float(sj), 0.0), 4) if sj is not None else 0.0)
        else:
            raw_v.append(vv_env if vv_env >= 0.0 else None)
            js.append(round(max(jv_env, 0.0), 4))

    if v_complex_3d is not None and ref_li >= 0:
        valid_idx = [i for i, x in enumerate(raw_v) if x is not None]
        distinct_vals = {
            (round(complex(raw_v[i]).real, 9), round(complex(raw_v[i]).imag, 9)) for i in valid_idx
        }
        if len(valid_idx) >= 2 and len(distinct_vals) >= 2:
            # Reference ground-bounce potential along route to driver local GND
            # (first copper sample).
            ref_v = driver_ref_v
            if ref_v is None:
                ref_v = complex(raw_v[valid_idx[0]])  # type: ignore[arg-type]
            # Across any split/void gap on ref_li, bridge electric scalar potential linearly between
            # the two split lips (preserving the true slot-dipole voltage step
            # instead of fake 0 mV!).
            filled: list[complex] = [0.0j] * len(raw_v)
            for i in valid_idx:
                filled[i] = complex(raw_v[i])  # type: ignore[arg-type]
            for i in range(valid_idx[0]):
                filled[i] = filled[valid_idx[0]]
            for i in range(valid_idx[-1] + 1, len(raw_v)):
                filled[i] = filled[valid_idx[-1]]
            for a_i, b_i in zip(valid_idx[:-1], valid_idx[1:], strict=False):
                if b_i > a_i + 1:
                    s_a, s_b = dists[a_i], dists[b_i]
                    span = max(s_b - s_a, 1.0e-9)
                    for m_i in range(a_i + 1, b_i):
                        alpha = (dists[m_i] - s_a) / span
                        filled[m_i] = (1.0 - alpha) * filled[a_i] + alpha * filled[b_i]
            vs = [round(float(abs(val - ref_v) * 1.0e3), 4) for val in filled]
            return dists, vs, js
        # Adjacent layer had zero/single-cell copper along this path;
        # fall back to active GND envelope.
        raw_v = list(env_raw_v)
        js = env_js

    # Real magnitude fallback (interpolate across interior None gaps instead of clamping to 0).
    valid_idx_f = [i for i, x in enumerate(raw_v) if x is not None]
    if not valid_idx_f:
        raw_v = list(env_raw_v)
        js = env_js
        valid_idx_f = [i for i, x in enumerate(raw_v) if x is not None]
    if not valid_idx_f:
        return dists, [0.0] * len(raw_v), js
    filled_f = [0.0] * len(raw_v)
    for i in valid_idx_f:
        filled_f[i] = max(float(raw_v[i]), 0.0)  # type: ignore[arg-type]
    for i in range(valid_idx_f[0]):
        filled_f[i] = filled_f[valid_idx_f[0]]
    for i in range(valid_idx_f[-1] + 1, len(raw_v)):
        filled_f[i] = filled_f[valid_idx_f[-1]]
    for a_i, b_i in zip(valid_idx_f[:-1], valid_idx_f[1:], strict=False):
        if b_i > a_i + 1:
            s_a, s_b = dists[a_i], dists[b_i]
            span = max(s_b - s_a, 1.0e-9)
            for m_i in range(a_i + 1, b_i):
                alpha = (dists[m_i] - s_a) / span
                filled_f[m_i] = (1.0 - alpha) * filled_f[a_i] + alpha * filled_f[b_i]
    return dists, [round(v, 4) for v in filled_f], js


def _detect_reference_gap_spans_mm(
    mesh: _GndMesh,
    path_pts_mm: Sequence[tuple[float, float]],
    trace_layer: str | None,
    n_probe: int = 176,
) -> tuple[str, list[list[float]]]:
    """Identify reference GND layer and split/antipad gap intervals `[s0_mm, s1_mm]`."""
    if not trace_layer or trace_layer not in mesh.layer_names or len(path_pts_mm) < 2:
        return "", []
    line = LineString(path_pts_mm)
    total_len = float(line.length)
    if total_len <= 1.0e-6:
        return "", []
    ref_li = _resolve_reference_gnd_layer(mesh, trace_layer)
    mask_2d = mesh.active_mask[ref_li]
    ny, nx = mask_2d.shape
    spans: list[list[float]] = []
    gap_start: float | None = None
    for k in range(n_probe):
        frac = k / float(max(n_probe - 1, 1))
        s_mm = frac * total_len
        pt = line.interpolate(frac, normalized=True)
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        on_cu = bool(mask_2d[r, c])
        if not on_cu and gap_start is None:
            gap_start = s_mm
        elif on_cu and gap_start is not None:
            spans.append([round(gap_start, 3), round(s_mm, 3)])
            gap_start = None
    if gap_start is not None:
        spans.append([round(gap_start, 3), round(total_len, 3)])
    return mesh.layer_names[ref_li], spans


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
    precomputed_ident: GndNoiseIdentification | None = None,
) -> _ScanSetup:
    cfg = deepcopy(config) if config is not None else GndReturnScanConfig()
    if precomputed_ident is not None:
        ident = replace(precomputed_ident, notes=list(precomputed_ident.notes))
    else:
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

    aggressors = [
        replace(a) for a in (cfg.aggressors if cfg.aggressors is not None else ident.aggressors)
    ]
    victims = [replace(v) for v in (cfg.victims if cfg.victims is not None else ident.victims)]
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
    antipad_radius_cells = max(1, int(math.ceil(1.15 / max(min(mesh.dx_mm, mesh.dy_mm), 0.1))))

    port_gnd_pads: dict[str, list[Pad]] = {}
    for pad in board.pads:
        if pad.refdes and pad.net == gnd_net:
            port_gnd_pads.setdefault(pad.refdes, []).append(pad)

    # If the auto-selected 0V reference pad happened to land on a tiny disconnected pour
    # stub at the current raster pitch while the dominant ground plane holds the enabled
    # aggressors, re-anchor onto a GND pad on the dominant component so the entire board
    # does not unnecessarily remesh or lose DC reference.
    if cfg.reference_point is None and len(mesh.dc_labels) > 0:
        dc_counts = np.bincount(mesh.dc_labels)
        cur_ref_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
        dom_label = int(np.argmax(dc_counts))
        if (
            len(dc_counts) > 1
            and cur_ref_label != dom_label
            and dc_counts[cur_ref_label] < 0.25 * dc_counts[dom_label]
            and dc_counts[dom_label] >= 0.5 * mesh.n_gnd_nodes
        ):
            raw_agg_hits = [
                _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    a.layer,
                    a.x_mm,
                    a.y_mm,
                )
                for a in active_aggs
            ]
            agg_node_set = {h[0] for h in raw_agg_hits if h is not None}
            agg_on_dom = sum(
                1 for h in raw_agg_hits if h is not None and int(mesh.dc_labels[h[0]]) == dom_label
            )
            agg_on_cur = sum(
                1
                for h in raw_agg_hits
                if h is not None and int(mesh.dc_labels[h[0]]) == cur_ref_label
            )
            if agg_on_dom > agg_on_cur:
                agg_ref_set = {a.refdes for a in active_aggs if a.refdes}
                comp_by_ref = {c.refdes: c for c in board.components if c.refdes}
                orig_refdes = str(ref_anchor.get("refdes", "") or "").strip()
                ax0, ay0 = active_aggs[0].x_mm, active_aggs[0].y_mm
                best_reanchor: tuple[int, float, Pad, tuple[int, int, int, int], str] | None = None
                for pad in board.pads:
                    if pad.net != gnd_net or not pad.refdes:
                        continue
                    pl_name = _pad_copper_layer(pad, mesh.layer_names)
                    cand = _nearest_active_node(
                        mesh.active_mask,
                        mesh.node_id,
                        mesh.layer_names,
                        mesh.x_coords_mm,
                        mesh.y_coords_mm,
                        pl_name,
                        pad.x_mm,
                        pad.y_mm,
                    )
                    if (
                        cand is None
                        or int(mesh.dc_labels[cand[0]]) != dom_label
                        or cand[0] in agg_node_set
                    ):
                        continue
                    c_obj = comp_by_ref.get(pad.refdes)
                    if pad.refdes == orig_refdes:
                        tier = 0
                    elif (
                        _is_connector_component(pad.refdes, c_obj) and pad.refdes not in agg_ref_set
                    ):
                        tier = 1
                    elif pad.refdes not in agg_ref_set:
                        tier = 2
                    else:
                        tier = 3
                    # Prefer same refdes / connector, then farthest from primary
                    # aggressor for clean 0V ref
                    dist = math.hypot(pad.x_mm - ax0, pad.y_mm - ay0)
                    score = (tier, -dist)
                    if best_reanchor is None or score < (best_reanchor[0], best_reanchor[1]):
                        best_reanchor = (tier, -dist, pad, cand, pl_name)
                if best_reanchor is not None:
                    _, _, r_pad, (new_ref_idx, new_ref_li, new_ref_r, new_ref_c), new_pl = (
                        best_reanchor
                    )
                    mesh.ref_gnd_nodes = np.array([new_ref_idx], dtype=np.int32)
                    ref_anchor = {
                        "label": f"{r_pad.refdes}.{r_pad.pin} ({gnd_net} 0V 参考)",
                        "refdes": r_pad.refdes,
                        "pin": r_pad.pin,
                        "layer": new_pl,
                        "x_mm": round(float(r_pad.x_mm), 3),
                        "y_mm": round(float(r_pad.y_mm), 3),
                    }
                    # Recompute cavity rail anchors around the updated 0V reference node.
                    n_ideal_start = mesh.n_gnd_nodes + len(mesh.planes.coords)
                    new_anchors = list(range(n_ideal_start, n_ideal_start + len(mesh.ideal_rails)))
                    for rail in mesh.planes.rails:
                        if not _is_dc_supply_rail_net(board, rail) or _is_phase_node_name(rail):
                            continue
                        port = mesh.planes.port(
                            new_ref_li,
                            new_ref_r,
                            new_ref_c,
                            rail,
                            max_radius_cells=antipad_radius_cells,
                        )
                        if port < 0 and r_pad.refdes:
                            for p in board.pads:
                                if p.refdes == r_pad.refdes and p.net == rail:
                                    p_ln = _pad_copper_layer(p, mesh.layer_names)
                                    p_li = (
                                        mesh.layer_names.index(p_ln)
                                        if p_ln in mesh.layer_names
                                        else new_ref_li
                                    )
                                    p_c = int(
                                        np.clip(
                                            np.argmin(np.abs(mesh.x_coords_mm - p.x_mm)),
                                            0,
                                            len(mesh.x_coords_mm) - 1,
                                        )
                                    )
                                    p_r = int(
                                        np.clip(
                                            np.argmin(np.abs(mesh.y_coords_mm - p.y_mm)),
                                            0,
                                            len(mesh.y_coords_mm) - 1,
                                        )
                                    )
                                    port = mesh.planes.port(
                                        p_li, p_r, p_c, rail, max_radius_cells=antipad_radius_cells
                                    )
                                    if port >= 0:
                                        break
                        if port >= 0:
                            new_anchors.append(port)
                    mesh.ref_cav_nodes = np.array(sorted(set(new_anchors)), dtype=np.int32)

    # Map aggressor & victim ports onto active GND (and cavity) mesh nodes.
    # Validate power-cavity binding per electrical CONNECTED COMPONENT of mesh.planes (not just
    # by rail name), so an unanchored 1-cell raster fragment with ~0.05 pF and zero decaps never
    # receives -1 A and produces a 300 GOhm 1/(omega*C) open-circuit artifact.
    n_plane = len(mesh.planes.coords)
    cav_comp_labels: np.ndarray | None = None
    valid_cav_comps: set[int] = set()
    if n_plane > 0:
        pu = np.r_[mesh.planes.h_u, mesh.planes.via_u] - mesh.n_gnd_nodes
        pv = np.r_[mesh.planes.h_v, mesh.planes.via_v] - mesh.n_gnd_nodes
        p_graph = csr_matrix((np.ones(len(pu), dtype=np.int8), (pu, pv)), shape=(n_plane, n_plane))
        _, cav_comp_labels = connected_components(p_graph, directed=False, return_labels=True)
        for cid in mesh.ref_cav_nodes:
            local = int(cid) - mesh.n_gnd_nodes
            if 0 <= local < n_plane:
                valid_cav_comps.add(int(cav_comp_labels[local]))
        for dv_node in mesh.decap_v:
            local = int(dv_node) - mesh.n_gnd_nodes
            if 0 <= local < n_plane:
                valid_cav_comps.add(int(cav_comp_labels[local]))
        if len(mesh.planes.cap_f) > 0:
            lu = mesh.planes.cap_u - mesh.n_gnd_nodes
            lv = mesh.planes.cap_v - mesh.n_gnd_nodes
            pf = mesh.planes.cap_f * 1.0e12
            n_comp = int(np.max(cav_comp_labels)) + 1
            cap_pf_comp = np.zeros(n_comp, dtype=np.float64)
            mu = (lu >= 0) & (lu < n_plane)
            if np.any(mu):
                np.add.at(cap_pf_comp, cav_comp_labels[lu[mu]], pf[mu])
            mv = (lv >= 0) & (lv < n_plane)
            if np.any(mv):
                same = (
                    mu
                    & mv
                    & (
                        cav_comp_labels[np.clip(lu, 0, n_plane - 1)]
                        == cav_comp_labels[np.clip(lv, 0, n_plane - 1)]
                    )
                )
                mv_add = mv & ~same
                if np.any(mv_add):
                    np.add.at(cap_pf_comp, cav_comp_labels[lv[mv_add]], pf[mv_add])
            valid_cav_comps.update(int(c) for c in np.flatnonzero(cap_pf_comp >= 20.0))

    agg_gnd_nodes_l: list[int] = []
    agg_cav_nodes_l: list[int] = []
    agg_ret_nodes_l: list[int] = []
    agg_rcv_refs: list[str] = []

    # A port whose snapped cell sits on a DC-floating island (an exposed pad or pin whose
    # thermal spokes the raster cannot resolve) would report a capacitive 1/(jwC) impedance
    # instead of the copper return path. Prefer another GND pin of the same part on the
    # referenced copper, then referenced copper on the same layer touching the pad outline.
    ref_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
    cell_diag_mm = math.hypot(mesh.dx_mm, mesh.dy_mm)

    def _referenced_hit(port, hit):
        if hit is None or int(mesh.dc_labels[hit[0]]) == ref_label:
            return hit
        best = None
        for pad in port_gnd_pads.get(port.refdes or "", ()):
            p_layer = _pad_copper_layer(pad, mesh.layer_names)
            cand = _nearest_active_node(
                mesh.active_mask,
                mesh.node_id,
                mesh.layer_names,
                mesh.x_coords_mm,
                mesh.y_coords_mm,
                p_layer,
                pad.x_mm,
                pad.y_mm,
            )
            if (
                cand is None
                or int(mesh.dc_labels[cand[0]]) != ref_label
                or cand[0] in mesh.ref_gnd_nodes
            ):
                continue
            dist = math.hypot(pad.x_mm - port.x_mm, pad.y_mm - port.y_mm)
            if best is None or dist < best[0]:
                best = (dist, cand, pad, p_layer)
        if best is not None:
            _, cand, pad, p_layer = best
            port.x_mm, port.y_mm, port.pin, port.layer = (
                float(pad.x_mm),
                float(pad.y_mm),
                pad.pin,
                p_layer,
            )
            return cand
        pad_ref = port.refdes or ""
        if pad_ref not in port_gnd_pads and port.pin and "." in str(port.pin):
            pad_ref = str(port.pin).split(".", 1)[0]
        own = [
            p
            for p in port_gnd_pads.get(pad_ref, ())
            if math.hypot(p.x_mm - port.x_mm, p.y_mm - port.y_mm) < 1e-3
        ]
        if not own:
            # A free-standing probe or a user coordinate has no outline to extend.
            return hit
        snap_radius_mm = 0.5 * math.hypot(own[0].width_mm, own[0].height_mm) + cell_diag_mm
        ll, rr, cc = np.nonzero(mesh.active_mask)
        ids = mesh.node_id[ll, rr, cc]
        keep = (mesh.dc_labels[ids] == ref_label) & ~np.isin(ids, mesh.ref_gnd_nodes)
        if not np.any(keep):
            return hit
        ll, rr, cc, ids = ll[keep], rr[keep], cc[keep], ids[keep]
        d2 = (mesh.x_coords_mm[cc] - port.x_mm) ** 2 + (mesh.y_coords_mm[rr] - port.y_mm) ** 2
        # Only the pad's own layer: an unresolved spoke joins the surrounding pour. Moving a
        # port to another layer without a via would invent a connection that does not exist.
        same = ll == hit[1]
        if np.any(same):
            k = int(np.flatnonzero(same)[np.argmin(d2[same])])
            if d2[k] <= snap_radius_mm**2:
                return int(ids[k]), int(ll[k]), int(rr[k]), int(cc[k])
        return hit

    def _find_valid_same_rail_cav(layer_i: int, row_i: int, col_i: int, r_id: int) -> int:
        if cav_comp_labels is None or r_id <= 0 or not valid_cav_comps:
            return -1
        ny_p, nx_p = mesh.planes.rail_id.shape[1:]
        r0 = max(0, row_i - antipad_radius_cells)
        r1 = min(ny_p, row_i + antipad_radius_cells + 1)
        c0 = max(0, col_i - antipad_radius_cells)
        c1 = min(nx_p, col_i + antipad_radius_cells + 1)
        sub_rid = mesh.planes.rail_id[:, r0:r1, c0:c1]
        sub_nodes = mesh.planes.nodes[:, r0:r1, c0:c1]
        ll, rr, cc = np.nonzero(sub_rid == r_id)
        if not len(ll):
            return -1
        best_score: tuple[int, int] | None = None
        best_node = -1
        for k in range(len(ll)):
            node = int(sub_nodes[ll[k], rr[k], cc[k]])
            local = node - mesh.n_gnd_nodes
            if 0 <= local < n_plane and int(cav_comp_labels[local]) in valid_cav_comps:
                dr = int(r0 + rr[k]) - row_i
                dc = int(c0 + cc[k]) - col_i
                dist2 = dr * dr + dc * dc
                if dist2 <= antipad_radius_cells * antipad_radius_cells:
                    sc = (dist2, abs(int(ll[k]) - layer_i))
                    if best_score is None or sc < best_score:
                        best_score = sc
                        best_node = node
        return best_node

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
        hit = _referenced_hit(agg, hit)
        if hit is None:
            raise ValueError(f"Could not bind aggressor {agg.port_id!r} to active GND copper.")
        g_idx, li, r_a, c_a = hit
        # Fixed rows discard the unit-current RHS. Distinct pad coordinates
        # can still snap to the same cell, including in ReturnStudy previews.
        if g_idx in mesh.ref_gnd_nodes:
            raise ValueError(
                f"注入源 {agg.port_id} 与参考地 {ref_anchor['label']} 落在同一网格节点，"
                "无法计算回流阻抗。请更换注入点或参考地，若两点相邻可细化网格。"
            )
        agg_gnd_nodes_l.append(g_idx)
        # Never return a high-speed IO signal or non-supply net through an unrelated power rail.
        power = agg.associated_net
        if (
            agg.kind == "high_speed_io"
            or power
            and (not _is_dc_supply_rail_net(board, power, intent) or power not in mesh.planes.rails)
        ):
            cav_idx = -1
        else:
            cav_idx = mesh.planes.port(li, r_a, c_a, power, max_radius_cells=antipad_radius_cells)
            if (
                cav_comp_labels is not None
                and mesh.n_gnd_nodes <= cav_idx < mesh.n_gnd_nodes + n_plane
            ):
                local = cav_idx - mesh.n_gnd_nodes
                if int(cav_comp_labels[local]) not in valid_cav_comps:
                    c_pos = tuple(mesh.planes.coords[local])
                    r_id = int(mesh.planes.rail_id[c_pos])
                    cav_idx = _find_valid_same_rail_cav(li, r_a, c_a, r_id)
        agg_cav_nodes_l.append(cav_idx)

        # Resolve balanced signal-loop receiver GND node for routed high-speed signals.
        ret_idx = -1
        rcv_ref = ""
        if agg.kind == "high_speed_io" and len(agg.trace_path_mm) >= 2 and cav_idx < 0:
            pts_tr = list(agg.trace_path_mm)
            if math.hypot(pts_tr[-1][0] - agg.x_mm, pts_tr[-1][1] - agg.y_mm) < math.hypot(
                pts_tr[0][0] - agg.x_mm, pts_tr[0][1] - agg.y_mm
            ):
                pts_tr = pts_tr[::-1]
            rx, ry = float(pts_tr[-1][0]), float(pts_tr[-1][1])
            best_gpad: Pad | None = None
            if agg.associated_net:
                cand_refs = {
                    p.refdes
                    for p in board.pads
                    if p.refdes
                    and p.refdes != agg.refdes
                    and p.net == agg.associated_net
                    and math.hypot(p.x_mm - rx, p.y_mm - ry) <= 4.0
                }
                if cand_refs:
                    cand_gpads = [
                        p for p in board.pads if p.refdes in cand_refs and p.net == gnd_net
                    ]
                    if cand_gpads:
                        best_gpad = min(
                            cand_gpads, key=lambda p: (p.x_mm - rx) ** 2 + (p.y_mm - ry) ** 2
                        )
                        rcv_ref = best_gpad.refdes
            if best_gpad is not None:
                r_hit = _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    _pad_copper_layer(best_gpad, mesh.layer_names),
                    best_gpad.x_mm,
                    best_gpad.y_mm,
                )
            else:
                r_hit = _nearest_active_node(
                    mesh.active_mask,
                    mesh.node_id,
                    mesh.layer_names,
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    agg.trace_layer if agg.trace_layer in mesh.layer_names else agg.layer,
                    rx,
                    ry,
                )
            if (
                r_hit is not None
                and r_hit[0] != g_idx
                and mesh.dc_labels[r_hit[0]] == mesh.dc_labels[g_idx]
            ):
                ret_idx = int(r_hit[0])
        agg_ret_nodes_l.append(ret_idx)
        agg_rcv_refs.append(rcv_ref)

    agg_gnd_nodes = np.array(agg_gnd_nodes_l, dtype=np.int32)
    agg_cav_nodes = np.array(agg_cav_nodes_l, dtype=np.int32)
    mesh.agg_port_gnd_nodes = agg_gnd_nodes.copy()
    mesh.agg_ret_gnd_nodes = np.array(agg_ret_nodes_l, dtype=np.int32)
    # When all active excitations are balanced signal loops (zero power-cavity injection),
    # do not short supply planes to GND at an arbitrary reference_point corner.
    if (
        len(agg_ret_nodes_l) > 0
        and all(r >= 0 for r in agg_ret_nodes_l)
        and np.all(agg_cav_nodes < mesh.n_gnd_nodes)
    ):
        mesh.ref_cav_nodes = np.empty(0, dtype=np.int32)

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
        hit = _referenced_hit(vic, hit)
        if hit is None:
            raise ValueError(f"Could not bind victim {vic.port_id!r} to active GND copper.")
        vic_gnd_nodes_l.append(hit[0])
    # A probe on a copper island with no DC path to the reference is a separate return
    # domain. Its bounce relative to this GND is undefined at DC; keep it out of the
    # comparison rather than discarding the DC point of every other port.
    floating_probe = [int(mesh.dc_labels[node]) != ref_label for node in vic_gnd_nodes_l]
    if any(floating_probe) and not all(floating_probe):
        dropped = [v.port_id for v, f in zip(active_vics, floating_probe, strict=True) if f]
        for vic, flag in zip(active_vics, floating_probe, strict=True):
            if flag:
                vic.enabled = False
        vic_gnd_nodes_l = [n for n, f in zip(vic_gnd_nodes_l, floating_probe, strict=True) if not f]
        active_vics = [v for v, f in zip(active_vics, floating_probe, strict=True) if not f]
        ident.notes.append(
            f"敏感端 {', '.join(dropped)} 所在地铜与参考地无直流连接"
            "（独立地岛），已停用其地弹比较。"
        )
    vic_gnd_nodes = np.array(vic_gnd_nodes_l, dtype=np.int32)

    # For each (victim j, aggressor m), store driver reference node g_m when victim j IS the
    # signal receiver of balanced loop m (else -1 => zero-mean island gauge).
    vic_ref_mat = np.full((len(active_vics), len(active_aggs)), -1, dtype=np.int32)
    for m, _agg in enumerate(active_aggs):
        r_idx = agg_ret_nodes_l[m]
        if r_idx < 0:
            continue
        for j, vic in enumerate(active_vics):
            if vic_gnd_nodes_l[j] == r_idx or (
                vic.refdes and agg_rcv_refs[m] and vic.refdes == agg_rcv_refs[m]
            ):
                vic_ref_mat[j, m] = agg_gnd_nodes_l[m]
    mesh.vic_ref_gnd_nodes = vic_ref_mat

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
        self._consecutive_misses = 0
        self._last_anchor_freq = 0.0
        self._direct_run = 0

    def solve(self, matrix, rhs, weights, freq):
        pat = self.pattern
        a, b = pat.project(matrix, weights), pat.restrict(rhs)
        wide_step = (
            self._last_anchor_freq > 0.0
            and freq > 0.0
            and max(freq / self._last_anchor_freq, self._last_anchor_freq / freq) > 1.12
        )
        # Back off on difficult jumps, but periodically retry after anchoring.
        # Otherwise three misses forever disable recycling on later, smooth bands.
        backoff = self._consecutive_misses >= 2 and (wide_step or self._consecutive_misses >= 3)
        try_gmres = (
            self.factor is not None
            and self.previous.shape == b.shape
            and (not backoff or self._direct_run >= 4)
        )
        if try_gmres:
            self._direct_run = 0
            pre = LinearOperator(a.shape, matvec=self.factor.solve, dtype=a.dtype)
            x = np.empty_like(b)
            for j in range(b.shape[1]):
                x[:, j], info = gmres(
                    a,
                    b[:, j],
                    M=pre,
                    x0=self.previous[:, j],
                    rtol=2e-12,
                    atol=1e-14,
                    restart=8,
                    maxiter=1,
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
                        self._consecutive_misses = 0
                        return sol, local, residual
            self.fallbacks.append(freq)
            self._consecutive_misses += 1
        self._direct_run += 1
        self.factor = ScaledLU(a)
        self._last_anchor_freq = float(freq)
        self.anchors.append(freq)
        self.previous = self.factor.solve(b)
        sol, local = pat.recover(self.previous)
        residual = pat.residual(matrix, weights, rhs, sol, local)
        if not np.isfinite(residual) or not np.isfinite(sol).all():
            raise ArithmeticError("Non-finite return sweep LU result")
        # Keep direct-solve diagnostics for genuinely unbalanced floating loads.
        # An approximate (GMRES) result never crosses the 5e-13 A gate above.
        if residual >= 5e-13:
            trial = self.previous + self.factor.solve(b - a @ self.previous)
            voltage, local_trial = pat.recover(trial)
            refined = pat.residual(matrix, weights, rhs, voltage, local_trial)
            if np.isfinite(voltage).all() and refined < residual:
                self.previous = trial
                return voltage, local_trial, refined
        return sol, local, residual


@dataclass(slots=True)
class _FrequencyPoint:
    voltage: np.ndarray
    horizontal: np.ndarray
    vias: np.ndarray
    z_loop: np.ndarray
    z_gnd: np.ndarray
    z_transfer: np.ndarray
    via_share: float
    decap_share: float
    plane_share: float
    residual: float
    leakage: float


def _compute_shunt_and_via_shares(
    mesh: _GndMesh,
    vias_col: np.ndarray,
    decaps_col: np.ndarray,
    plane_col: np.ndarray,
    horiz_col: np.ndarray | None = None,
) -> tuple[float, float, float]:
    """Compute KCL-consistent (via_share_pct, decap_share_pct, plane_cap_share_pct) in [0, 100]."""
    n_gnd = mesh.n_gnd_nodes
    # 1. Signed net return current through discrete decaps (GND -> Power) & plane capacitance.
    i_decap_net = complex(np.sum(decaps_col)) if len(decaps_col) else 0.0j
    i_plane_g2p = 0.0j
    i_plane_g2g = 0.0j
    if len(plane_col) and len(mesh.planes.cap_u) == len(plane_col):
        cu, cv = mesh.planes.cap_u, mesh.planes.cap_v
        g_to_p = (cu < n_gnd) & (cv >= n_gnd)
        p_to_g = (cu >= n_gnd) & (cv < n_gnd)
        g_to_g = (cu < n_gnd) & (cv < n_gnd)
        if np.any(g_to_p) or np.any(p_to_g):
            i_plane_g2p = complex(np.sum(plane_col[g_to_p]) - np.sum(plane_col[p_to_g]))
        if np.any(g_to_g):
            i_plane_g2g = complex(np.sum(plane_col[g_to_g]))

    i_decap_mag = abs(i_decap_net)
    i_plane_mag = abs(i_plane_g2p) if abs(i_plane_g2p) >= abs(i_plane_g2g) else abs(i_plane_g2g)
    i_shunt_net = i_decap_net + (i_plane_g2p if abs(i_plane_g2p) > 0 else i_plane_g2g)
    i_cond_mag = abs(1.0 - i_shunt_net)
    denom_shunt = max(1.0, i_cond_mag + i_decap_mag + i_plane_mag)
    decap_pct = min(100.0, 100.0 * i_decap_mag / denom_shunt)
    plane_pct = min(100.0, 100.0 * i_plane_mag / denom_shunt)

    # 2. Vertical stitching via return transfer: sum complex contact edges per barrel segment first,
    # exclude pure SMD pad breakout stubs onto plane-less outer layers when plane-to-plane gaps
    # exist, and take one-way vertical transfer across dielectric gaps (avoiding series &
    # down+up 300% clamping).
    via_pct = 0.0
    if len(vias_col) and mesh.via_meta:
        n_layers = len(mesh.layer_names)
        net_cross, one_way = mesh.via_transfer.transfer(vias_col)
        # Bound round-trip zig-zag hops across many stitching vias so multi-hop horizontal currents
        # cannot artificially sum above the off-dominant-layer horizontal return share
        # + net cross-layer transfer.
        if horiz_col is not None and len(horiz_col) == len(mesh.h_u) and len(mesh.h_u) > 0:
            edge_l = np.where(mesh.h_axis == 0, mesh.dx_mm, mesh.dy_mm)
            l_sums = np.bincount(
                mesh.h_layer, weights=np.abs(horiz_col) * edge_l, minlength=n_layers
            )
            tot_h = float(np.sum(l_sums))
            if tot_h > 1.0e-15:
                off_dom_frac = 1.0 - float(np.max(l_sums)) / tot_h
                one_way = min(one_way, max(net_cross, off_dom_frac * i_cond_mag))
        via_pct = min(100.0, 100.0 * one_way / denom_shunt)

    return via_pct, decap_pct, plane_pct


def _frequency_point(state, freq, sweep):
    mesh, cfg, agg_gnd, agg_cav, victims, stencils, ac_pattern = state
    values = _assemble_and_solve_frequency(
        mesh,
        freq,
        agg_gnd,
        agg_cav,
        stencils,
        cfg,
        pattern=ac_pattern if freq else None,
        sweep=sweep,
    )
    voltage, cavity, horizontal, vias, decaps, plane, residual, leakage = values
    # Retain only the fields for the primary excitation, plus the projected
    # port matrices. Never return a view pinning a multi-RHS solution.
    n_agg = len(agg_gnd)
    ports = np.arange(n_agg)
    z_gnd = voltage[agg_gnd, ports].copy()
    z_loop = z_gnd.copy()
    if mesh.has_cavity and freq > 0:
        coupled = agg_cav >= mesh.n_gnd_nodes
        z_loop[coupled] -= cavity[agg_cav[coupled] - mesh.n_gnd_nodes, ports[coupled]]
    z_transfer = voltage[victims, :].copy()

    # Gauge-invariant re-referencing for balanced signal-loop aggressors (and floating islands)
    # so arbitrary global reference_point corners never corrupt 2-terminal loop Z or victim bounce.
    v_primary = voltage[:, 0].copy()
    has_ret_map = (
        len(mesh.agg_ret_gnd_nodes) == n_agg
        and len(mesh.agg_port_gnd_nodes) == n_agg
        and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd)
    )
    ref_dc_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
    for m in range(n_agg):
        g_idx = int(agg_gnd[m])
        isl_label = int(mesh.dc_labels[g_idx])
        isl_mask = mesh.dc_labels == isl_label
        isl_mean = complex(np.mean(voltage[isl_mask, m])) if np.any(isl_mask) else 0.0j
        r_idx = int(mesh.agg_ret_gnd_nodes[m]) if has_ret_map else -1
        if r_idx >= 0:
            v_ret = voltage[r_idx, m]
            z_gnd[m] = voltage[g_idx, m] - v_ret
            z_loop[m] = z_gnd[m]
            for j, v_idx in enumerate(victims):
                ref_node = (
                    int(mesh.vic_ref_gnd_nodes[j, m])
                    if mesh.vic_ref_gnd_nodes.shape == (len(victims), n_agg)
                    else -1
                )
                if ref_node >= 0:
                    z_transfer[j, m] = voltage[v_idx, m] - voltage[ref_node, m]
                elif int(mesh.dc_labels[v_idx]) == isl_label:
                    z_transfer[j, m] = voltage[v_idx, m] - isl_mean
            if m == 0 and np.any(isl_mask):
                v_primary[isl_mask] -= isl_mean
        elif isl_label != ref_dc_label and np.any(isl_mask):
            # Disconnected floating island (e.g. unreferenced pad): remove common-mode island drift.
            z_gnd[m] = voltage[g_idx, m] - isl_mean
            if not (mesh.has_cavity and freq > 0 and agg_cav[m] >= mesh.n_gnd_nodes):
                z_loop[m] = z_gnd[m]
            for j, v_idx in enumerate(victims):
                if int(mesh.dc_labels[v_idx]) == isl_label:
                    z_transfer[j, m] = voltage[v_idx, m] - isl_mean
            if m == 0:
                v_primary[isl_mask] -= isl_mean

    via_sh, decap_sh, plane_sh = _compute_shunt_and_via_shares(
        mesh,
        vias[:, 0],
        decaps[:, 0] if decaps.ndim == 2 and decaps.shape[1] > 0 else np.empty(0, complex),
        plane[:, 0] if plane.ndim == 2 and plane.shape[1] > 0 else np.empty(0, complex),
        horiz_col=horizontal[:, 0],
    )
    return _FrequencyPoint(
        v_primary,
        horizontal[:, 0].copy(),
        vias[:, 0].copy(),
        z_loop,
        z_gnd,
        z_transfer,
        via_sh,
        decap_sh,
        plane_sh,
        residual,
        leakage,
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
            np.concatenate((point.voltage, point.horizontal, point.vias), out=rows[index])
            point.voltage = point.horizontal = point.vias = np.empty(0, complex)
        points.append(point)
    if sweep is None:
        return points, [], [], 0
    return points, sweep.anchors, sweep.fallbacks, sweep.reused


def _write_frequency_band(args, batch):
    state, layout = args
    rows = layout.writer(batch[0][0], len(batch))
    return _solve_frequency_band(state, (f for _, f in batch), rows=rows)


def _ordered_sweep(state, frequencies, sweep, start, *, direct_threads=0):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    for i, freq in enumerate(frequencies):
        check_solver_cancelled()
        fallback = sweep is not None and sweep.direct_only
        if (direct_threads > 1 or fallback) and len(frequencies) - i >= 2:
            # Direct solves share only the immutable pattern. Merge diagnostics in order.
            workers = min(direct_threads or 4, len(frequencies) - i)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for j in range(i, len(frequencies), workers):
                    batch = frequencies[j : j + workers]
                    jobs = [
                        pool.submit(copy_context().run, _frequency_point, state, f, None)
                        for f in batch
                    ]
                    for f, job in zip(batch, jobs, strict=True):
                        check_solver_cancelled()
                        start(f)
                        point = job.result()
                        if sweep is not None and f > 0:
                            sweep.fallbacks.append(f)
                        yield f, point
            return
        start(freq)
        yield freq, _frequency_point(state, freq, sweep)


def _run_serial_sweep_worker(args, payload, emit=None):
    """Run stateful Krylov/serial sweep (with adaptive refinement) in a killable worker."""
    state, layout = args
    frequencies_hz, n_f, use_krylov, direct_threads = payload
    frequencies_hz = list(frequencies_hz)
    n_agg = len(state[2])
    rows = layout.writer(0, n_f) if layout is not None else None
    sweep = KrylovSweep(state[-1]) if (use_krylov and state[-1] is not None) else None
    points = []
    z_self_loop = np.zeros((n_f, n_agg), dtype=np.complex128)
    worst_residual = 0.0
    fi = 0

    def start(freq):
        if emit is not None:
            emit(("start", fi, freq))

    while fi < len(frequencies_hz):
        pending = frequencies_hz[fi:]
        for freq, point in _ordered_sweep(
            state, pending, sweep, start, direct_threads=direct_threads
        ):
            z_self_loop[fi] = point.z_loop
            worst_residual = max(worst_residual, point.residual)
            if rows is not None:
                np.concatenate((point.voltage, point.horizontal, point.vias), out=rows[fi])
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
    plan = executor.plan(len(frequencies), work_size)
    if plan.backend != "process":
        return executor.map_batches(
            _solve_frequency_band,
            state,
            frequencies,
            work_size=work_size,
            on_batch_done=on_band,
        )
    nv = mesh.n_gnd_nodes
    nh = nv + len(mesh.h_u)

    def notify(indexed, result):
        # Only inspect the completed port data in the pipe, not shared field
        # rows: they remain off limits until every worker has succeeded.
        on_band([f for _, f in indexed], result)

    # Long multiport direct sweeps otherwise show no new samples until a
    # worker has solved its entire band. Keep stateful GMRES bands intact.
    chunks = 1
    if on_band is not None and state[1].sweep_solver == "direct" and n >= 2500:
        chunks = math.ceil(len(frequencies) / (2 * plan.workers))
    with shared_complex_rows(len(frequencies), nh + len(mesh.via_u)) as (layout, rows):
        bands = executor.map_batches(
            _write_frequency_band,
            (state, layout),
            enumerate(frequencies),
            work_size=work_size,
            on_batch_done=notify if on_band is not None else None,
            chunks_per_worker=chunks,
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
                "dx_mm": mesh.dx_mm,
                "dy_mm": mesh.dy_mm,
                "frequencies_hz": list(frequencies),
            },
            stage_id="mesh_ports",
            mark_stage_done=True,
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
            "freq_batch",
            self.done / total,
            f"已完成 {self.done}/{total} 个频点",
            self.done,
            total,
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
                "completed_freqs": self.done,
                "total_freqs": total,
            },
        )


def _impedance_peaks(
    frequencies_hz: Sequence[float], loop_ohm: np.ndarray
) -> tuple[int, int | None]:
    """Return the largest AC sample and any independently supported parallel resonance.

    Endpoints and low-frequency capacitive roll-off count for the measured
    band maximum. A resonance additionally needs an interior local maximum
    bracketed by inductive and capacitive reactance at adjacent AC samples.
    Never compare neighbors of a filtered curve across abandoned samples.
    """
    magnitude = np.abs(loop_ohm)
    ac = [i for i, f in enumerate(frequencies_hz) if f > 0]
    peak = max(ac, key=lambda i: (magnitude[i], i))
    candidates = (
        i
        for i in ac[1:-1]
        if magnitude[i] > max(magnitude[i - 1], magnitude[i + 1])
        and loop_ohm[i - 1].imag > 0 > loop_ohm[i + 1].imag
    )
    return peak, max(candidates, key=lambda i: magnitude[i], default=None)


@sweep_threads.limit()
def solve_gnd_return_noise_scan(
    board: BoardGeometry,
    config: GndReturnScanConfig | None = None,
    *,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    discretization: BoardDiscretization | None = None,
    port_cache: GndPortCache | None = None,
    return_geometry=None,
) -> GndReturnScanResult:
    """Run full 2.5D ``R(f) + j*omega*L + j*omega*C`` copper GND return and noise coupling scan."""
    tracker = current_progressive_tracker()
    check_solver_cancelled()
    if tracker is not None:
        tracker.update_subprogress("mesh_ports", 0.0, "识别端口与去耦电容")
    setup = _prepare_scan(
        board,
        config,
        intent=intent,
        pinout=pinout,
        discretization=discretization,
        port_cache=port_cache,
    )
    # An injection pad whose spokes vanish at a coarse pitch reports a capacitive island
    # instead of its copper return. Refine once before falling back to "no DC path".
    if discretization is None and setup.cfg.dx_mm > 0.6:
        m0 = setup.mesh
        ref0 = m0.dc_labels[m0.ref_gnd_nodes[0]]
        if any(m0.dc_labels[n] != ref0 for n in setup.agg_gnd_nodes):
            base_cfg = config if config is not None else GndReturnScanConfig()
            finer_cfg = replace(base_cfg, dx_mm=max(0.5, 0.5 * setup.cfg.dx_mm))
            try:
                finer = _prepare_scan(
                    board,
                    finer_cfg,
                    intent=intent,
                    pinout=pinout,
                    port_cache=port_cache,
                    precomputed_ident=setup.ident,
                )
            except ValueError:
                finer = None
            if finer is not None:
                m1 = finer.mesh
                ref1 = m1.dc_labels[m1.ref_gnd_nodes[0]]
                if all(m1.dc_labels[n] == ref1 for n in finer.agg_gnd_nodes):
                    finer.ident.notes.append(
                        f"注入端口在 {m0.dx_mm:g} mm 网格下为孤立地岛，已自动细化至 "
                        f"{m1.dx_mm:g} mm 以解析焊盘连接。"
                    )
                    setup = finer
    # If an auto-identified secondary aggressor still sits on an unresolved coarse-grid island
    # while primary aggressor(s) are referenced, deactivate the floating secondary source rather
    # than discarding DC metrics for the entire board (explicit user aggressors are never dropped).
    if config is None or config.aggressors is None:
        m_cur = setup.mesh
        ref_cur = m_cur.dc_labels[m_cur.ref_gnd_nodes[0]]
        enabled_aggs = [a for a in setup.aggressors if a.enabled]
        float_flags = [int(m_cur.dc_labels[n]) != int(ref_cur) for n in setup.agg_gnd_nodes]
        if any(float_flags) and not all(float_flags):
            keep_idx = [i for i, fl in enumerate(float_flags) if not fl]
            dropped_ids = [a.port_id for a, fl in zip(enabled_aggs, float_flags, strict=True) if fl]
            for a, fl in zip(enabled_aggs, float_flags, strict=True):
                if fl:
                    a.enabled = False
            setup = replace(
                setup,
                agg_gnd_nodes=setup.agg_gnd_nodes[keep_idx],
                agg_cav_nodes=setup.agg_cav_nodes[keep_idx],
                trace_stencils=[setup.trace_stencils[i] for i in keep_idx],
            )
            m_cur.agg_port_gnd_nodes = m_cur.agg_port_gnd_nodes[keep_idx]
            m_cur.agg_ret_gnd_nodes = m_cur.agg_ret_gnd_nodes[keep_idx]
            if m_cur.vic_ref_gnd_nodes.ndim == 2 and m_cur.vic_ref_gnd_nodes.shape[1] == len(
                float_flags
            ):
                m_cur.vic_ref_gnd_nodes = m_cur.vic_ref_gnd_nodes[:, keep_idx]
            setup.ident.notes.append(
                f"已自动跳过在当前网格下与参考地不连通的次级注入端：{', '.join(dropped_ids)}。"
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
    n_modes = (
        ac_pattern.modes.shape[1]
        if (ac_pattern is not None and ac_pattern.modes is not None)
        else 0
    )
    hard_stop = (
        executor.timeout_s is not None
        or current_cancel.get() is not None
        or current_deadline.get() is not None
    )
    parallel_direct = (
        cfg.sweep_solver == "auto"
        and not narrow_band
        and unknowns >= 2_000
        and plan.workers > 1
        and (
            (plan.backend == "process" and n_agg >= 4)
            or (
                unknowns >= 2_500
                and (n_agg >= 3 or n_modes >= 8)
                and (plan.backend == "process" or (plan.backend == "thread" and not hard_stop))
            )
        )
    )
    prefer_krylov = ac_pattern is not None and (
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
    parallel = (
        not prefer_krylov
        and cfg.sweep_solver != "krylov"
        and (parallel_direct or executor.budget is not None or plan.backend == "process")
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
    # A large floating multiport grid keeps up to six complex LU seeds for
    # projection. On a broad sweep in a single worker, use the existing direct
    # batches up front instead of retaining those factors alongside the batch.
    # Keep explicit Krylov, narrow bands and small grids unchanged.
    direct_threads = 0
    if (
        use_krylov
        and cfg.sweep_solver == "auto"
        and not narrow_band
        and unknowns >= 20_000
        and n_agg >= 3
        and n_modes > 0
    ):
        use_krylov = False
        direct_threads = min(4, executor.cpu_threads)
    if use_krylov:
        # Enrich first at widely separated frequencies, then reuse across the interior.
        ac = [f for f in frequencies_hz if f > 0]
        anchors = [ac[0], ac[len(ac) // 2], ac[-1]]
        frequencies_hz = ([0.0] if frequencies_hz[0] == 0 else []) + list(
            dict.fromkeys(anchors + ac)
        )
    band_config = replace(cfg, sweep_solver="direct") if parallel_direct else cfg
    state = (
        mesh,
        band_config,
        agg_gnd_nodes,
        agg_cav_nodes,
        vic_gnd_nodes,
        trace_stencils,
        ac_pattern,
    )
    anchors_used, fallbacks, reused = [], [], 0
    krylov_rank, reduced_points = 0, 0
    worst_residual = worst_leakage = 0.0
    fi = 0

    h_edge_len_mm = (
        np.where(mesh.h_axis == 0, mesh.dx_mm, mesh.dy_mm).astype(np.float64)
        if len(mesh.h_u)
        else np.empty(0, dtype=np.float64)
    )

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
                mesh.h_layer,
                weights=np.abs(point.horizontal) * h_edge_len_mm,
                minlength=n_layers,
            ).astype(np.float64)
            total = float(np.sum(sums))
            if total > 1.0e-18:
                layer_share_pct[idx] = 100.0 * (sums / total)
        via_share_pct[idx] = point.via_share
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
        def start(freq):
            check_solver_cancelled()
            if tracker:
                tracker.update_subprogress(
                    "freq_batch",
                    fi / n_f,
                    f"正在求解第 {fi + 1} 个频点 · {_format_freq_label(freq)}",
                )

        for _, point in _ordered_sweep(state, freqs, sweep, start, direct_threads=direct_threads):
            yield point

    killable_serial = not parallel and (
        current_cancel.get() is not None or executor.timeout_s is not None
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
                (frequencies_hz, n_f, use_krylov, direct_threads),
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
                    executor,
                    state,
                    pending,
                    on_band=report_band if progress is not None else None,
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

    # A cursor target always exists for a complete AC scan, even with no resonance.
    ac_only_indices = [i for i, f in enumerate(frequencies_hz) if f > 0.0]
    peak_idx, anti_idx = _impedance_peaks(frequencies_hz, z0)
    res_peak_idx = anti_idx if anti_idx is not None else peak_idx
    res_peak_hz = float(frequencies_hz[res_peak_idx])
    band_peak_self_mohm = float(z_mag_mohm[peak_idx])

    # Detect decap -> plane-capacitance shunt crossover above f_SRF (where plane displacement
    # share overtakes discrete decap return share).
    shunt_cross_idx: int | None = None
    shunt_crossover_hz: float | None = None
    shunt_crossover_mohm: float | None = None
    start_sh = srf_idx if srf_idx is not None else (ac_only_indices[0] if ac_only_indices else 0)
    if cfg.include_decaps and cfg.include_plane_capacitance and len(mesh.decap_specs) > 0:
        diff_sh = plane_cap_share_pct - decap_share_pct
        for fi in range(max(1, start_sh + 1), n_f):
            if frequencies_hz[fi] <= 0.0:
                continue
            if diff_sh[fi - 1] < 0.0 <= diff_sh[fi] and (
                plane_cap_share_pct[fi] > 1.0 or decap_share_pct[fi - 1] > 1.0
            ):
                shunt_cross_idx = fi
                lo_f, hi_f = frequencies_hz[fi - 1], frequencies_hz[fi]
                denom_d = float(diff_sh[fi] - diff_sh[fi - 1])
                frac_d = float(-diff_sh[fi - 1] / denom_d) if abs(denom_d) > 1.0e-12 else 0.5
                if lo_f > 0.0 and hi_f > lo_f:
                    shunt_crossover_hz = float(
                        10.0 ** (math.log10(lo_f) + frac_d * (math.log10(hi_f) - math.log10(lo_f)))
                    )
                else:
                    shunt_crossover_hz = float(lo_f + frac_d * (hi_f - lo_f))
                shunt_crossover_mohm = float(
                    z_mag_mohm[fi - 1] + frac_d * (z_mag_mohm[fi] - z_mag_mohm[fi - 1])
                )
                break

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
    fsw_grid_hz = derating_grid_hz(
        frequencies_hz, active_aggs, float(cfg.f_min_hz), float(cfg.f_max_hz) * 0.5
    )
    freq_derating = frequency_derating_sweep(
        frequencies_hz, z_transfer_gnd, active_aggs, active_vics, fsw_grid_hz, balance_passed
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
            peak_idx,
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
    profile_trace_layer: str | None = None
    trace_pts_candidate: list[tuple[float, float]] | None = None
    trace_layer_candidate: str | None = None
    if len(active_aggs[0].trace_path_mm) >= 2:
        pts_prof = list(active_aggs[0].trace_path_mm)
        if math.hypot(
            pts_prof[-1][0] - active_aggs[0].x_mm, pts_prof[-1][1] - active_aggs[0].y_mm
        ) < math.hypot(pts_prof[0][0] - active_aggs[0].x_mm, pts_prof[0][1] - active_aggs[0].y_mm):
            pts_prof = pts_prof[::-1]
        cand_layer = active_aggs[0].trace_layer or active_aggs[0].layer
        if _trace_path_has_gnd_span(mesh, pts_prof, cand_layer):
            trace_pts_candidate = pts_prof
            trace_layer_candidate = cand_layer

    if trace_pts_candidate is not None:
        profile_path = trace_pts_candidate
        profile_trace_layer = trace_layer_candidate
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

    profile_ref_layer, profile_gap_spans_mm = _detect_reference_gap_spans_mm(
        mesh, profile_path, profile_trace_layer
    )

    snapshots_by_key: dict[str, Any] = {}
    profile_v_series: list[dict[str, Any]] = []
    profile_j_series: list[dict[str, Any]] = []
    profile_dists_mm: list[float] = []

    hf_prof_idx = res_peak_idx if res_peak_idx not in (0, rl_cross_idx) else (n_f - 1)
    profile_pick = [0, rl_cross_idx, hf_prof_idx]
    # Keep unique order while ensuring 3 distinct representative curves when n_f >= 3.
    profile_pick_unique: list[int] = []
    for idx in profile_pick:
        if 0 <= idx < n_f and idx not in profile_pick_unique:
            profile_pick_unique.append(idx)
    if len(profile_pick_unique) < min(3, n_f):
        for cand_fi in (n_f - 1, n_f // 2, 1):
            if 0 <= cand_fi < n_f and cand_fi not in profile_pick_unique:
                profile_pick_unique.append(cand_fi)
            if len(profile_pick_unique) >= min(3, n_f):
                break
    profile_pick_unique.sort()
    for p_fi in profile_pick_unique:
        if p_fi not in snapshot_indices:
            snapshot_indices.append(p_fi)
    snapshot_indices.sort()

    frames = []
    frame_layer_counts = tuple(
        int(np.count_nonzero(mesh.active_mask[i])) for i in range(len(mesh.layer_names))
    )
    frame_via_bounds = (
        np.asarray(
            [seg.edge_start for meta in mesh.via_meta for seg in meta.segments], dtype=np.intp
        ),
        np.asarray(
            [seg.edge_end for meta in mesh.via_meta for seg in meta.segments], dtype=np.intp
        ),
    )
    snapshot_set = set(snapshot_indices)
    for fi in range(n_f):
        if fi in snapshot_set:
            fields = _compute_2d_fields_for_freq(mesh, primary_v_cols[fi], primary_ih_cols[fi])
        else:
            jx, jy = _cell_current_density(mesh, primary_ih_cols[fi])
            fields = (np.abs(primary_v_cols[fi]) * 1e3, None, jx, jy)
        frames.append(
            _pack_field_frame(
                mesh,
                fields,
                primary_via_cols[fi],
                layer_counts=frame_layer_counts,
                via_bounds=frame_via_bounds,
            )
        )
        if fi not in snapshot_set:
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
            dists, pv, pj = _sample_spatial_profile(
                mesh,
                v_mv_3d,
                j_3d,
                profile_path,
                v_complex_col=primary_v_cols[fi] if profile_trace_layer is not None else None,
                trace_layer=profile_trace_layer,
            )
            profile_dists_mm = dists
            if freq_val == 0.0:
                tag = "DC (0 Hz)"
            else:
                kind = "扫频样点"
                if fi == anti_idx and balance_passed:
                    kind = "反谐振峰"
                elif fi == peak_idx and balance_passed:
                    kind = "阻抗峰值"
                elif fi == rl_cross_idx and rl_crossover_hz is not None and balance_passed:
                    kind = "阻感交越"
                tag = f"{kind} ({_format_freq_label(freq_val)})"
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
    if (
        balance_passed
        and anti_idx is not None
        and float(z_mag_mohm[anti_idx]) > max(3.0 * float(z_mag_mohm[0]), 250.0)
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
                    "阻抗幅值出现局部峰值，邻近采样点的电抗由感性转为容性。"
                    "请加密该频段，核对回路电感、去耦支路和层间电容的影响。"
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
        "freq_derating": freq_derating,
    }

    spatial_profile_curves = {
        "path_label": profile_label,
        "path_points_mm": [[round(p[0], 3), round(p[1], 3)] for p in profile_path],
        "reference_layer": profile_ref_layer,
        "gap_spans_mm": profile_gap_spans_mm,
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

    # Per-via return current sharing breakdown at DC, crossover, and resonance/cursor frequencies.
    via_return_shares: list[dict[str, Any]] = []
    if mesh.via_meta and primary_via_cols:
        sample_f_idxs = sorted({0, int(rl_cross_idx), int(cursor_idx), n_f - 1})
        per_via_mags = np.zeros((len(sample_f_idxs), len(mesh.via_meta)), dtype=np.float64)
        for s_k, f_idx in enumerate(sample_f_idxs):
            v_col = primary_via_cols[f_idx]
            for v_i, meta in enumerate(mesh.via_meta):
                seg_mags = [
                    abs(complex(np.sum(v_col[seg.edge_start : seg.edge_end])))
                    for seg in meta.segments
                ]
                per_via_mags[s_k, v_i] = max(seg_mags, default=0.0)
        totals_s = np.maximum(np.sum(per_via_mags, axis=1), 1.0e-15)
        dc_col_idx = 0
        hf_col_idx = len(sample_f_idxs) - 1
        for v_i, meta in enumerate(mesh.via_meta):
            if not meta.segments:
                continue
            via_return_shares.append(
                {
                    "via_id": meta.via.via_id,
                    "x_mm": round(float(meta.via.x_mm), 3),
                    "y_mm": round(float(meta.via.y_mm), 3),
                    "drill_mm": round(float(meta.via.drill_mm), 3),
                    "dc_current_a": round(float(per_via_mags[dc_col_idx, v_i]), 5),
                    "dc_share_pct": round(
                        float(100.0 * per_via_mags[dc_col_idx, v_i] / totals_s[dc_col_idx]), 2
                    ),
                    "hf_current_a": round(float(per_via_mags[hf_col_idx, v_i]), 5),
                    "hf_share_pct": round(
                        float(100.0 * per_via_mags[hf_col_idx, v_i] / totals_s[hf_col_idx]), 2
                    ),
                }
            )
        via_return_shares.sort(key=lambda item: (-item["hf_share_pct"], -item["dc_share_pct"]))

    summary = {
        "gnd_net": gnd_net,
        "active_aggressors": n_agg,
        "active_victims": n_vic,
        "decap_count": len(mesh.decap_specs),
        "unbound_decaps": sorted(
            {c.refdes for c in (ident.decaps if cfg.decaps is None else cfg.decaps)}
            - {c.refdes for c in mesh.decap_specs}
        )
        if cfg.include_decaps
        else [],
        "distributed_decaps": int(np.count_nonzero(np.diff(mesh.decap_ports.incidence.indptr) > 2)),
        "mounting_resolved": sum(
            (cap.mounting or {}).get("method") == "coupled_copper" for cap in mesh.decap_specs
        ),
        "stitching_via_count": mesh.via_count,
        "via_return_shares": via_return_shares[:24],
        "cavity_pairs": mesh.planes.pairs,
        "cavity_accuracy": tags("plane_cavity")["accuracy"],
        "mounting_accuracy": tags("mounting_esl")["accuracy"],
        "ideal_supply_rails": list(mesh.ideal_rails),
        "balance_passed": balance_passed,
        "max_kcl_residual_a": worst_residual,
        "max_leakage_a_per_amp": worst_leakage,
        "sweep_solver": "krylov" if use_krylov else "gmres" if reused else "direct",
        "sweep_backend": plan.backend if parallel else "thread" if direct_threads > 1 else "serial",
        "sweep_workers": plan.workers if parallel else max(1, direct_threads),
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
        "z_peak_self_mohm": round(band_peak_self_mohm, 3),
        "gnd_rl_crossover_mhz": round(rl_crossover_hz * 1.0e-6, 6) if rl_crossover_hz else None,
        "gnd_shunt_crossover_mhz": round(shunt_crossover_hz * 1.0e-6, 4)
        if shunt_crossover_hz is not None
        else None,
        "gnd_impedance_peak_mhz": float(frequencies_hz[peak_idx]) * 1.0e-6,
        "gnd_peak_resonance_mhz": res_peak_hz * 1.0e-6 if anti_idx is not None else None,
        "z_antiresonance_mohm": float(z_mag_mohm[anti_idx]) if anti_idx is not None else None,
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
        "shunt_crossover_hz": shunt_crossover_hz,
        "shunt_crossover_index": int(shunt_cross_idx) if shunt_cross_idx is not None else None,
        "shunt_crossover_mohm": round(shunt_crossover_mohm, 3)
        if shunt_crossover_mohm is not None
        else None,
        "antiresonance_hz": res_peak_hz if anti_idx is not None else None,
        "antiresonance_index": anti_idx,
        "impedance_peak_hz": float(frequencies_hz[peak_idx]),
        "impedance_peak_index": int(peak_idx),
        "default_cursor_index": int(cursor_idx),
        "default_cursor_hz": float(frequencies_hz[cursor_idx]),
    }

    if not balance_passed:
        for key in (
            "z_peak_self_mohm",
            "gnd_rl_crossover_mhz",
            "gnd_impedance_peak_mhz",
            "gnd_peak_resonance_mhz",
            "z_antiresonance_mohm",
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
        if tracker is not None:
            tracker.update_subprogress("gnd_scan_full", 0.4, "检查跨分割与换层回流路径")
        # Local 1 A probes are independent of the driver/supply ports used for Z21.
        geometry = return_geometry
        if geometry is None:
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
            local_freq = frequencies_hz[cursor_idx] or next(f for f in frequencies_hz if f > 0)
        elif frequencies_hz[-1] >= 1.0e6:
            target_lf = min(100.0e6, float(frequencies_hz[-1]))
            ac_fs = [f for f in frequencies_hz if f > 0.0]
            local_freq = min(ac_fs, key=lambda f: abs(f - target_lf))
        else:
            local_freq = frequencies_hz[cursor_idx] or next(f for f in frequencies_hz if f > 0)
        selected = geometry.crossings[:12]
        check_solver_cancelled()
        if tracker is not None:
            tracker.update_subprogress("gnd_scan_full", 0.85, "核对局部回流阻抗")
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
        if wf_src_raw in _VALID_WAVEFORM_SOURCES
        else ("heuristic_default" if wf_assumed else "user")
    )  # type: ignore[assignment]
    wf_conf_raw = str(raw.get("waveform_confidence") or "").strip().lower()
    wf_conf: ConfidenceLevel | None = (
        wf_conf_raw if wf_conf_raw in ("high", "medium", "low") else None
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
        waveform_confidence=wf_conf,
        waveform_basis=str(raw.get("waveform_basis") or ""),
        part_family=str(raw.get("part_family") or ""),
        datasheet_ref=str(raw.get("datasheet_ref") or ""),
        aggressor_class=str(raw.get("aggressor_class") or ""),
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
    vic_conf_raw = str(raw.get("victim_confidence") or "").strip().lower()
    vic_conf: ConfidenceLevel | None = (
        vic_conf_raw if vic_conf_raw in ("high", "medium", "low") else None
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
        victim_source=str(raw.get("victim_source") or "user"),
        victim_confidence=vic_conf,
        victim_basis=str(raw.get("victim_basis") or ""),
        part_family=str(raw.get("part_family") or ""),
        datasheet_ref=str(raw.get("datasheet_ref") or ""),
    )


def _parse_decap_dict(raw: Mapping[str, Any], idx: int) -> DecapElement:
    c_f = raw.get("capacitance_f")
    if c_f is None:
        c_f = float(raw.get("capacitance_nf", 100.0)) * 1.0e-9
    nom_f = raw.get("nominal_f")
    if nom_f is None and raw.get("nominal_nf") is not None:
        nom_f = float(raw["nominal_nf"]) * 1.0e-9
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

    dc_conf_raw = str(raw.get("decap_confidence") or "medium").strip().lower()
    dc_conf: ConfidenceLevel = dc_conf_raw if dc_conf_raw in ("high", "medium", "low") else "medium"  # type: ignore[assignment]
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
        nominal_f=float(nom_f) if nom_f is not None else None,
        dielectric=str(raw.get("dielectric") or "unknown"),
        decap_source=str(raw.get("decap_source") or "user"),
        decap_confidence=dc_conf,
        decap_basis=str(raw.get("decap_basis") or ""),
    )


def parse_gnd_scan_config(
    raw: Mapping[str, Any] | None, *, strict_bounds: bool = False
) -> GndReturnScanConfig:
    """Parse a sweep config. Strict request callers reject values outside the scan bounds."""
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

    f_min_hz = float(f_min if f_min is not None else 1.0e4)
    f_max_hz = float(f_max if f_max is not None else 3.0e8)
    dx_val = float(raw.get("dx_mm", 1.5))
    if strict_bounds:
        if not GND_SCAN_MIN_HZ <= f_min_hz <= GND_SCAN_MAX_HZ:
            raise ValueError("f_min_hz must be between 1e-12 Hz and 1 GHz.")
        if not GND_SCAN_MIN_HZ <= f_max_hz <= GND_SCAN_MAX_HZ:
            raise ValueError("f_max_hz must be between 1e-12 Hz and 1 GHz.")
        if f_max_hz <= f_min_hz:
            raise ValueError("f_max_hz must be greater than f_min_hz.")
        if not GND_SCAN_MIN_DX_MM <= dx_val <= GND_SCAN_MAX_DX_MM:
            raise ValueError("dx_mm must be between 0.1 mm and 5 mm.")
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
            merged_item = {**extra_meta, **item} if isinstance(extra_meta, Mapping) else item
            aggs.append(_parse_aggressor_dict(merged_item, i))

    vics: list[NoiseVictimSpec] | None = None
    raw_vic_meta = raw.get("victim_meta")
    vic_meta_map = raw_vic_meta if isinstance(raw_vic_meta, Mapping) else {}
    if isinstance(raw.get("victims"), Sequence) and not isinstance(raw["victims"], (str, bytes)):
        vics = []
        for i, item in enumerate(raw["victims"]):
            if not isinstance(item, Mapping):
                continue
            vid = str(item.get("port_id") or f"vic_custom_{i}")
            extra_vmeta = vic_meta_map.get(vid)
            merged_vitem = {**extra_vmeta, **item} if isinstance(extra_vmeta, Mapping) else item
            vics.append(_parse_victim_dict(merged_vitem, i))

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
        f_min_hz=max(GND_SCAN_MIN_HZ, f_min_hz),
        f_max_hz=min(GND_SCAN_MAX_HZ, max(GND_SCAN_MIN_HZ, f_max_hz)),
        n_points=min(81, max(7, int(raw.get("n_points", 33)))),
        include_dc=bool(raw.get("include_dc", True)),
        dx_mm=min(GND_SCAN_MAX_DX_MM, max(GND_SCAN_MIN_DX_MM, dx_val)),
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

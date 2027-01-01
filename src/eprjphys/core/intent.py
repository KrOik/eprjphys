"""Structured power-intent.yaml schema and netlist/board draft generators."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import yaml

from eprjphys.core.component_catalog import (
    lookup_regulator_spec,
    lookup_thermal_spec,
    make_provenance,
    match_component_spec,
)
from eprjphys.core.component_models import (
    LoadGroupIntent as LoadGroupIntent,
)
from eprjphys.core.component_models import (
    LoadStep as LoadStep,
)
from eprjphys.core.component_models import (
    PinGroup as PinGroup,
)
from eprjphys.core.component_models import (
    normalize_capacitor_model_dict,
)
from eprjphys.core.net_classification import (
    guess_voltage_from_net_name as _guess_voltage_from_net_name,  # noqa: F401
)
from eprjphys.core.net_classification import (
    is_ground_net as _is_ground_net,
)
from eprjphys.core.net_classification import (
    is_power_or_supply_net as _is_power_or_supply_net,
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
from eprjphys.core.power_components import (
    signed_voltage_from_net_name as _signed_voltage_from_net_name,
)
from eprjphys.core.thermal_packages import (
    estimate_power_dissipation_note,
    resolve_component_thermal_spec,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from eprjphys.core.ir import BoardGeometry
    from eprjphys.core.pinout import ProjectPinNetlist

_POWER_NET_RE = re.compile(
    r"^(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)\w*"
    r"|P\d+V\d*\w*"
    r"|SYS_\d+V\w*)",
    re.I,
)
_CONNECTOR_REF_PREFIX = r"(?:J|CN|CON|P|USB|FPC|DC|PWR|BAT|BT|XT)"
_INDUCTOR_FET_REF_PREFIX = r"(?:L|FB|Q)"
_REGULATOR_IC_REF_PREFIX = r"(?:U|VR|REG|VREG|LDO|BUCK|BOOST|DCDC|PMU|PMIC|IC)"
_SOURCE_REF_RE = re.compile(
    rf"^(?:{_CONNECTOR_REF_PREFIX}|{_INDUCTOR_FET_REF_PREFIX}|{_REGULATOR_IC_REF_PREFIX})\d+",
    re.I,
)
_CAP_REF_RE = re.compile(r"^C\d+", re.I)
ACTIVE_DEVICE_REF_RE = re.compile(
    r"^(?:U|VR|REG|VREG|LDO|BUCK|BOOST|DCDC|PMU|PMIC|IC|Q|MOS|VT)\d+",
    re.I,
)
_ACTIVE_DEVICE_REF_RE = ACTIVE_DEVICE_REF_RE
_MOSFET_REF_RE = re.compile(r"^(?:Q|MOS|VT)\d+", re.I)
_REGULATOR_ONLY_REF_RE = re.compile(
    r"^(?:VR|REG|VREG|LDO|BUCK|BOOST|DCDC|PMU|PMIC)\d+",
    re.I,
)
_NON_THERMAL_IC_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:HDR|PIN[-_ ]?HEADER|CONN|USB|TYPE-?C|RJ45|FPC|FFC|B2B|SW-?SMD|KEY-?SMD|"
    r"TACT|LED\d*|BUZZER|ANTENNA|CRYSTAL|XTAL|TEST-?POINT|FIDUCIAL)(?:$|[\s_./\d-])|"
    r"排针|排母|连接器|按键|轻触开关|发光二极管|蜂鸣器|天线|晶振",
    re.I,
)
_JLC_FOOTPRINT_UUID_RE = re.compile(r"^[0-9a-f]{32}$", re.I)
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

    supply_limit_a: float | None = None
    load_limits_a: dict[str, float] = field(default_factory=dict)
    suggested_current_a: float | None = None
    field_provenance: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        def limit(value):
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError("Expected a positive finite current limit")
            return float(value)

        if self.supply_limit_a is not None:
            self.supply_limit_a = limit(self.supply_limit_a)
        if self.suggested_current_a is not None:
            if (
                isinstance(self.suggested_current_a, bool)
                or not math.isfinite(float(self.suggested_current_a))
                or float(self.suggested_current_a) < 0
            ):
                raise ValueError("Expected a nonnegative finite suggested current")
            self.suggested_current_a = float(self.suggested_current_a)
        if not isinstance(self.load_limits_a, Mapping):
            raise ValueError("Expected load_limits_a keyed by load reference")
        self.load_limits_a = {str(k): limit(v) for k, v in self.load_limits_a.items()}
        if self.field_provenance is None:
            self.field_provenance = {}
        elif isinstance(self.field_provenance, Mapping):
            self.field_provenance = dict(self.field_provenance)

    def _matches_inferred_provenance(
        self,
        field_name: str,
        value: float | None,
        *,
        inferred_sources: frozenset[str],
    ) -> bool:
        if value is None:
            return False
        prov = self.field_provenance.get(field_name)
        if not isinstance(prov, Mapping) or prov.get("source") not in inferred_sources:
            return False
        raw = prov.get("value")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return False
        return math.isclose(float(value), float(raw), rel_tol=1e-6, abs_tol=1e-6)

    @property
    def has_drop_budget(self) -> bool:
        if self.budget_explicit:
            return True
        if self.max_ir_drop_mv == DEFAULT_MAX_IR_DROP_MV:
            return False
        return not self._matches_inferred_provenance(
            "max_ir_drop_mv",
            self.max_ir_drop_mv,
            inferred_sources=frozenset({"power_tree_derived", "heuristic_default"}),
        )

    @property
    def declared_supply_limit_a(self) -> float | None:
        """Return supply_limit_a only when user-declared/confirmed, not an unconfirmed prior."""
        if self.supply_limit_a is None:
            return None
        if self.confirmed:
            return self.supply_limit_a
        if self._matches_inferred_provenance(
            "supply_limit_a",
            self.supply_limit_a,
            inferred_sources=frozenset(
                {
                    "datasheet_catalog",
                    "power_tree_derived",
                    "interface_profile",
                    "heuristic_default",
                    "board_attribute",
                }
            ),
        ):
            return None
        return self.supply_limit_a

    @property
    def stress_current_a(self) -> float | None:
        """Only currents explicitly designated as copper tests have this meaning."""
        prov = self.field_provenance.get("max_current_a")
        if not isinstance(prov, Mapping) or prov.get("purpose") != "copper_stress":
            return None
        return self.max_current_a if self.max_current_a == prov.get("value") else None

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a canonical, compact dict omitting null/empty/boilerplate defaults."""
        out: dict[str, Any] = {"net": self.net}
        if self.nominal_voltage_v is not None:
            v = quantize_float(self.nominal_voltage_v, PREC_V)
            if v is not None:
                out["nominal_voltage_v"] = v
        if self.supply_limit_a is not None:
            out["supply_limit_a"] = self.supply_limit_a
        if self.load_limits_a:
            out["load_limits_a"] = dict(sorted(self.load_limits_a.items()))
        if self.max_current_a is not None:
            i = quantize_float(self.max_current_a, PREC_A)
            if i is not None:
                out["max_current_a"] = i
        if self.suggested_current_a is not None and self.suggested_current_a > 0:
            si = quantize_float(self.suggested_current_a, PREC_A)
            if si is not None:
                out["suggested_current_a"] = si
        if self.field_provenance:
            out["field_provenance"] = dict(self.field_provenance)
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
    theta_jc_bottom_c_per_w: float | None = None
    psi_jt_c_per_w: float | None = None
    psi_jb_c_per_w: float | None = None
    interconnect_mode: Literal["auto", "legacy_2r"] | None = None
    interconnect: dict[str, Any] | None = None
    heatsink_rth_c_per_w: float | None = None
    heatsink_fin_density_per_cm: float | None = None
    heatsink_conductivity_w_per_mk: float | None = None
    heatsink_fin_height_mm: float | None = None
    tj_max_c: float | None = None
    estimated_dissipation_w: float | None = None
    power_source: str | None = None
    power_confidence: str | None = None
    power_basis: str | None = None
    thermal_source: str | None = None
    thermal_basis: str | None = None
    field_provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def effective_power_source(self) -> str | None:
        """Recover sources from older intent writers that only saved field provenance."""
        if self.power_source:
            return self.power_source
        if isinstance(self.field_provenance, Mapping):
            for key in ("dissipation_w", "estimated_dissipation_w"):
                meta = self.field_provenance.get(key)
                if isinstance(meta, Mapping) and meta.get("source"):
                    return str(meta["source"])
        return None

    @property
    def selected_dissipation_w(self) -> float | None:
        """Return an actual choice, including explicit zero, never an untouched draft."""
        value = self.dissipation_w
        if value is None:
            return None
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{self.refdes} 的实际功耗必须是非负有限数值")
        source = self.effective_power_source
        if source in {"user", "user_manual", "measured"}:
            return value
        # Old panels bulk-confirmed the current page including untouched
        # estimates. Accepting a suggestion now removes the preview field
        # and retains its original source with an explicit confirmation.
        if self.estimated_dissipation_w is not None:
            return None if math.isclose(
                value, self.estimated_dissipation_w, rel_tol=1e-6, abs_tol=1e-9
            ) else value
        # Older hand-written intents only contained dissipation_w. Imported
        # automatic estimates may have lost their optional estimated_* field.
        return value if self.confirmed or not source else None

    def to_compact_dict(self, *, include_notes: bool = False) -> dict[str, Any]:
        """Return a canonical, compact dict omitting null/empty/boilerplate defaults."""
        out: dict[str, Any] = {"refdes": self.refdes}
        if self.dissipation_w is not None:
            p = quantize_float(self.dissipation_w, PREC_W)
            if p is not None:
                out["dissipation_w"] = p
        if self.estimated_dissipation_w is not None:
            ep = quantize_float(self.estimated_dissipation_w, PREC_W)
            if ep is not None:
                out["estimated_dissipation_w"] = ep
        if self.power_source and self.power_source.strip():
            out["power_source"] = self.power_source.strip()
        if self.power_confidence and self.power_confidence.strip():
            out["power_confidence"] = self.power_confidence.strip()
        if self.power_basis and self.power_basis.strip():
            out["power_basis"] = self.power_basis.strip()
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
        if self.theta_jc_bottom_c_per_w is not None:
            rjcb = quantize_float(self.theta_jc_bottom_c_per_w, PREC_TEMP_C)
            if rjcb is not None:
                out["theta_jc_bottom_c_per_w"] = rjcb
        if self.psi_jt_c_per_w is not None:
            pjt = quantize_float(self.psi_jt_c_per_w, PREC_TEMP_C)
            if pjt is not None:
                out["psi_jt_c_per_w"] = pjt
        if self.psi_jb_c_per_w is not None:
            pjb = quantize_float(self.psi_jb_c_per_w, PREC_TEMP_C)
            if pjb is not None:
                out["psi_jb_c_per_w"] = pjb
        if self.interconnect_mode in ("auto", "legacy_2r"):
            out["interconnect_mode"] = self.interconnect_mode
        if isinstance(self.interconnect, Mapping) and self.interconnect:
            clean_ic = {k: v for k, v in self.interconnect.items() if v is not None}
            if clean_ic:
                out["interconnect"] = clean_ic
        if self.heatsink_rth_c_per_w is not None:
            rhs = quantize_float(self.heatsink_rth_c_per_w, PREC_TEMP_C)
            if rhs is not None:
                out["heatsink_rth_c_per_w"] = rhs
        if self.heatsink_fin_density_per_cm is not None:
            out["heatsink_fin_density_per_cm"] = round(float(self.heatsink_fin_density_per_cm), 4)
        if self.heatsink_conductivity_w_per_mk is not None:
            out["heatsink_conductivity_w_per_mk"] = round(
                float(self.heatsink_conductivity_w_per_mk), 4
            )
        if self.heatsink_fin_height_mm is not None:
            out["heatsink_fin_height_mm"] = quantize_float(self.heatsink_fin_height_mm, PREC_MM)
        if self.tj_max_c is not None:
            tjm = quantize_float(self.tj_max_c, PREC_TEMP_C)
            if tjm is not None:
                out["tj_max_c"] = tjm
        if self.thermal_source and self.thermal_source.strip():
            out["thermal_source"] = self.thermal_source.strip()
        if self.thermal_basis and self.thermal_basis.strip():
            out["thermal_basis"] = self.thermal_basis.strip()
        if self.layer and self.layer.strip():
            out["layer"] = self.layer.strip()
        if self.footprint_size_mm is not None and len(self.footprint_size_mm) == 2:
            fw = quantize_float(self.footprint_size_mm[0], PREC_MM)
            fh = quantize_float(self.footprint_size_mm[1], PREC_MM)
            if fw is not None and fh is not None and fw > 0.0 and fh > 0.0:
                out["footprint_size_mm"] = [fw, fh]
        if self.field_provenance:
            out["field_provenance"] = dict(self.field_provenance)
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
    iout_max_a: float | None = None
    field_provenance: dict[str, Any] = field(default_factory=dict)
    confirmed: bool = False

    def __post_init__(self):
        self.kind = normalize_regulator_kind(self.kind)  # type: ignore[assignment]
        self.phases = [PhasePinSpec(**p) if isinstance(p, dict) else p for p in self.phases]
        if self.iout_max_a is not None:
            if (
                isinstance(self.iout_max_a, bool)
                or not math.isfinite(float(self.iout_max_a))
                or float(self.iout_max_a) <= 0
            ):
                raise ValueError("Expected a positive finite iout_max_a")
            self.iout_max_a = float(self.iout_max_a)
        if self.field_provenance is None:
            self.field_provenance = {}
        elif isinstance(self.field_provenance, Mapping):
            self.field_provenance = dict(self.field_provenance)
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
    field_provenance: dict[str, Any] = field(default_factory=dict)
    confirmed: bool = False

    def __post_init__(self):
        if self.input_net == self.output_net or min(self.resistance_ohm, self.esl_h) < 0:
            raise ValueError("A series link needs distinct nets and passive impedances")
        if self.field_provenance is None:
            self.field_provenance = {}
        elif isinstance(self.field_provenance, Mapping):
            self.field_provenance = dict(self.field_provenance)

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

        raw_fp = raw.get("field_provenance")
        return cls(
            refdes=refdes,
            input_net=input_net,
            output_net=output_net,
            resistance_ohm=resistance_ohm,
            esl_h=esl_h,
            spice=raw.get("spice"),
            diode=raw.get("diode"),
            field_provenance=dict(raw_fp) if isinstance(raw_fp, Mapping) else {},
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
class ThermalEnvironmentIntent:
    """Shared thermal boundary condition specification for coupled rail & board thermal solves."""

    convection: Literal["horizontal", "vertical", "forced", "constant", "vacuum"] = "horizontal"
    airflow_m_per_s: float | None = None
    airflow_side: Literal["both", "top", "bottom"] = "both"
    airflow_char_length_mm: float | None = None
    h_conv_top_w_per_m2k: float | None = None
    h_conv_bottom_w_per_m2k: float | None = None
    radiation: bool = True
    emissivity: float = 0.85
    radiation_sink_temp_c: float | None = None
    edge_cooling: bool = True
    connector_cooling: bool = False
    connector_conductance_w_per_k: dict[str, float] = field(default_factory=dict)
    small_board_convection: bool = True
    edge_clamps: list[dict[str, Any]] = field(default_factory=list)
    chassis_contacts: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        mode = str(self.convection or "horizontal").strip().lower()
        if mode not in {"horizontal", "vertical", "forced", "constant", "vacuum"}:
            raise ValueError(f"Unsupported thermal_env.convection {self.convection!r}")
        self.convection = mode  # type: ignore[assignment]
        side = str(self.airflow_side or "both").strip().lower()
        if side not in {"both", "top", "bottom"}:
            raise ValueError(f"Unsupported thermal_env.airflow_side {self.airflow_side!r}")
        self.airflow_side = side  # type: ignore[assignment]
        if self.airflow_m_per_s is not None:
            val = float(self.airflow_m_per_s)
            if isinstance(self.airflow_m_per_s, bool) or not math.isfinite(val) or val < 0.0:
                raise ValueError("thermal_env.airflow_m_per_s must be nonnegative finite")
            self.airflow_m_per_s = val
        if self.airflow_char_length_mm is not None:
            fv = float(self.airflow_char_length_mm)
            if isinstance(self.airflow_char_length_mm, bool) or not math.isfinite(fv) or fv <= 0.0:
                raise ValueError("thermal_env.airflow_char_length_mm must be positive finite")
            self.airflow_char_length_mm = fv
        for nonneg_attr in (
            "h_conv_top_w_per_m2k",
            "h_conv_bottom_w_per_m2k",
        ):
            raw_v = getattr(self, nonneg_attr)
            if raw_v is not None:
                fv = float(raw_v)
                if isinstance(raw_v, bool) or not math.isfinite(fv) or fv < 0.0:
                    raise ValueError(f"thermal_env.{nonneg_attr} must be nonnegative finite")
                setattr(self, nonneg_attr, fv)
        em = float(self.emissivity)
        if isinstance(self.emissivity, bool) or not math.isfinite(em) or not (0.0 <= em <= 1.0):
            raise ValueError("thermal_env.emissivity must be within [0, 1]")
        self.emissivity = em
        if self.radiation_sink_temp_c is not None:
            tr = float(self.radiation_sink_temp_c)
            if (
                isinstance(self.radiation_sink_temp_c, bool)
                or not math.isfinite(tr)
                or tr < -270.0
            ):
                raise ValueError("thermal_env.radiation_sink_temp_c must be finite and >= -270.0 C")
            self.radiation_sink_temp_c = tr
        self.radiation = bool(self.radiation)
        self.edge_cooling = bool(self.edge_cooling)
        self.connector_cooling = bool(self.connector_cooling)
        self.small_board_convection = bool(self.small_board_convection)
        if self.connector_conductance_w_per_k is None:
            self.connector_conductance_w_per_k = {}
        elif isinstance(self.connector_conductance_w_per_k, Mapping):
            cleaned: dict[str, float] = {}
            for k, v in self.connector_conductance_w_per_k.items():
                if v is None:
                    continue
                fv = float(v)
                if isinstance(v, bool) or not math.isfinite(fv) or fv < 0.0:
                    raise ValueError("connector_conductance_w_per_k values must be nonnegative")
                cleaned[str(k).strip()] = fv
            self.connector_conductance_w_per_k = cleaned
        else:
            raise ValueError("connector_conductance_w_per_k must be a mapping")
        if self.edge_clamps is None:
            self.edge_clamps = []
        elif isinstance(self.edge_clamps, (list, tuple)):
            self.edge_clamps = [dict(c) if isinstance(c, Mapping) else c for c in self.edge_clamps]
        else:
            raise ValueError("thermal_env.edge_clamps must be a list")
        if self.chassis_contacts is None:
            self.chassis_contacts = []
        elif isinstance(self.chassis_contacts, (list, tuple)):
            self.chassis_contacts = [
                dict(c) if isinstance(c, Mapping) else c for c in self.chassis_contacts
            ]
        else:
            raise ValueError("thermal_env.chassis_contacts must be a list")

    @classmethod
    def from_dict(
        cls, raw: ThermalEnvironmentIntent | Mapping[str, Any] | None
    ) -> ThermalEnvironmentIntent | None:
        if raw is None:
            return None
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError(
                f"Expected ThermalEnvironmentIntent or mapping, got {type(raw).__name__}"
            )
        data: dict[str, Any] = {}
        if raw.get("convection") is not None:
            data["convection"] = raw["convection"]
        airflow = (
            raw.get("airflow_m_per_s")
            if raw.get("airflow_m_per_s") is not None
            else raw.get("airflow")
        )
        if airflow is not None:
            data["airflow_m_per_s"] = airflow
        for key in (
            "airflow_side",
            "airflow_char_length_mm",
            "h_conv_top_w_per_m2k",
            "h_conv_bottom_w_per_m2k",
            "radiation",
            "emissivity",
            "radiation_sink_temp_c",
            "edge_cooling",
            "connector_cooling",
            "connector_conductance_w_per_k",
            "small_board_convection",
            "edge_clamps",
            "chassis_contacts",
        ):
            if key in raw and raw[key] is not None:
                data[key] = raw[key]
        return cls(**data)

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "convection": self.convection,
            "airflow_side": self.airflow_side,
            "radiation": self.radiation,
            "emissivity": quantize_float(self.emissivity, PREC_RATIO)
            if self.emissivity != 0.0
            else 0.0,
            "edge_cooling": self.edge_cooling,
            "connector_cooling": self.connector_cooling,
            "small_board_convection": self.small_board_convection,
        }
        if self.radiation_sink_temp_c is not None:
            out["radiation_sink_temp_c"] = round(float(self.radiation_sink_temp_c), 3)
        if self.airflow_m_per_s is not None:
            out["airflow_m_per_s"] = round(float(self.airflow_m_per_s), 4)
        if self.airflow_char_length_mm is not None:
            out["airflow_char_length_mm"] = quantize_float(self.airflow_char_length_mm, PREC_MM)
        if self.h_conv_top_w_per_m2k is not None:
            out["h_conv_top_w_per_m2k"] = round(float(self.h_conv_top_w_per_m2k), 4)
        if self.h_conv_bottom_w_per_m2k is not None:
            out["h_conv_bottom_w_per_m2k"] = round(float(self.h_conv_bottom_w_per_m2k), 4)
        if self.connector_conductance_w_per_k:
            out["connector_conductance_w_per_k"] = {
                k: round(float(v), 6)
                for k, v in sorted(self.connector_conductance_w_per_k.items())
            }
        if self.edge_clamps:
            out["edge_clamps"] = list(self.edge_clamps)
        if self.chassis_contacts:
            out["chassis_contacts"] = list(self.chassis_contacts)
        return out


@dataclass(slots=True)
class PowerIntent:
    schema_version: str = "0.2"
    ambient_temp_c: float = 25.0
    ground_nets: list[str] = field(default_factory=list)
    rails: list[PowerRailIntent] = field(default_factory=list)
    devices: list[DevicePowerIntent] = field(default_factory=list)
    stackup_preset: str | None = None
    thermal_env: ThermalEnvironmentIntent | None = None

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

    def is_operating_load(self, load: LoadGroupIntent) -> bool:
        """An automatic suggestion is not evidence of the actual operating load."""
        if load.confirmed or not self.auto_inferred:
            return True
        provenance = self.analysis["inference"].get("load_provenance")
        if not isinstance(provenance, Mapping):
            return False
        record = provenance.get(f"{load.refdes}.{load.net}")
        item = record.get("current_a") if isinstance(record, Mapping) else None
        if not isinstance(item, Mapping):
            return False
        # A generic "Supply Current" board attribute is sometimes a rating.
        # Thermal analysis reads actual operating attributes separately.
        if item.get("source") in {"user", "user_manual", "measured"}:
            return True
        estimate = item.get("value")
        return isinstance(estimate, (int, float)) and not math.isclose(
            load.current_a, estimate, rel_tol=1e-6, abs_tol=1e-7
        )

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
        """Return selected positive heat sources without activating automatic suggestions."""
        out: dict[str, float] = {}
        for dev in self.devices:
            power = dev.selected_dissipation_w
            if not dev.refdes or power is None:
                continue
            if power > 0:
                out[dev.refdes] = float(power)
            else:
                out.pop(dev.refdes, None)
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
        if self.thermal_env is not None:
            out["thermal_env"] = self.thermal_env.to_compact_dict()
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
        load_prov_map = (
            self.analysis.get("inference", {}).get("load_provenance", {})
            if isinstance(self.analysis, Mapping)
            and isinstance(self.analysis.get("inference"), Mapping)
            else {}
        )
        for key in ("regulators", "loads", "series_links", "bucks", "boosts"):
            if entries := getattr(self, key):
                rows = []
                for e in entries:
                    row_d = {
                        k: v for k, v in asdict(e).items() if v is not None and v != [] and v != {}
                    }
                    if key == "loads" and isinstance(load_prov_map, Mapping):
                        lp = load_prov_map.get(f"{e.refdes}.{e.net}")
                        if lp:
                            row_d["field_provenance"] = dict(lp)
                    rows.append(row_d)
                out[key] = rows
        for key in ("models", "analysis", "provenance", "dismissed_items", "c_at_bias"):
            if data := getattr(self, key):
                out[key] = data
        return out


_POWER_CONTROL_SIGNAL_RE = re.compile(
    r"(?:^|[_/-])(?:EN|ENABLE|ENB|PWREN|DET|SENSE|SEN|PG|PGOOD|POK|FAULT|NFAULT|"
    r"OC|OCB|OVCUR|FLAG|RST|RESET|STAT|CHRG|STDBY|BOOT|BST|SW|LX|PH|FB|ADJ|COMP|"
    r"SS|ILIM|UVLO|OVLO|ISET|TRIM)\d*#?$",
    re.I,
)


def is_ground_net_name(net: str) -> bool:
    """Return True if a net name matches common ground rail conventions."""
    return _is_ground_net(net)


def is_power_net_name(net: str) -> bool:
    """Return True if a net name matches common DC power rail conventions."""
    cleaned = net.strip()
    if not cleaned or cleaned.startswith("$") or is_ground_net_name(cleaned):
        return False
    if _POWER_CONTROL_SIGNAL_RE.search(cleaned):
        return False
    if _POWER_NET_RE.match(cleaned) or _is_power_or_supply_net(cleaned):
        return True
    return bool(
        re.match(
            r"^(?:[AD]?V(?:EE|SS)[-_]?\d|\-V(?:OUT|IN|CC|DD|EE)?\w*|[AD]?VEE\w*)$",
            cleaned,
            re.I,
        )
    )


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

    all_net_names = set(net_to_refs.keys())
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

        voltage = _signed_voltage_from_net_name(net, all_net_names)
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


def _parse_load_intent(item: Mapping[str, Any]) -> LoadGroupIntent:
    data = {k: v for k, v in item.items() if k != "field_provenance"}
    return LoadGroupIntent(**data)


def _derive_rail_ir_budget_mv(
    rail: PowerRailIntent,
    load_prov_map: Mapping[str, Any] | None = None,
) -> tuple[float, dict[str, Any]] | None:
    """Derive a calibrated DC IR-drop budget (mV) from rail voltage and catalog load ``vtol_pct``.

    Returns ``(budget_mv, provenance)`` or ``None`` when ``nominal_voltage_v`` is unknown.
    Never overrides an explicit user budget (``rail.budget_explicit``).
    """
    if rail.budget_explicit or rail.nominal_voltage_v is None:
        return None
    v = abs(float(rail.nominal_voltage_v))
    if not math.isfinite(v) or v <= 0.0:
        return None

    # 1. Datasheet-calibrated budget from tightest connected load's vtol_pct (50% DC IR share).
    best_vtol: tuple[float, dict[str, Any]] | None = None
    if isinstance(load_prov_map, Mapping):
        prefix_suffix = f".{rail.net}"
        for key, prov_row in load_prov_map.items():
            if not isinstance(key, str) or not key.endswith(prefix_suffix):
                continue
            if not isinstance(prov_row, Mapping):
                continue
            vt_entry = prov_row.get("vtol_pct")
            if isinstance(vt_entry, Mapping) and vt_entry.get("value") is not None:
                vt = float(vt_entry["value"])
                if 0.1 <= vt <= 50.0 and (best_vtol is None or vt < best_vtol[0]):
                    best_vtol = (vt, dict(vt_entry))
    if best_vtol is not None:
        vtol_pct, vt_prov = best_vtol
        dc_pct = 0.5 * vtol_pct
        budget_mv = round(max(5.0, min(500.0, v * 1000.0 * dc_pct / 100.0)), 1)
        return budget_mv, make_provenance(
            budget_mv,
            "datasheet_catalog",
            str(vt_prov.get("confidence") or "medium"),
            f"50% DC IR share of {vt_prov.get('basis', f'Vtol ±{vtol_pct:g}%')} "
            f"-> {budget_mv:g} mV @ {v:g} V",
        )

    # 2. Voltage-class PDN DC IR budget (2.0% <2.5V, 2.5% 2.5..6V, 3.0% >6V, clamped 5..500 mV).
    if v < 2.5:
        pct = 2.0
    elif v <= 6.0:
        pct = 2.5
    else:
        pct = 3.0
    budget_mv = round(max(5.0, min(500.0, v * 1000.0 * pct / 100.0)), 1)
    return budget_mv, make_provenance(
        budget_mv,
        "power_tree_derived",
        "medium" if not rail.voltage_inferred else "low",
        f"Voltage-class DC IR drop budget ({pct:g}% of {v:g} V = {budget_mv:g} mV)",
    )


def _apply_calibrated_rail_ir_budgets(intent: PowerIntent) -> None:
    """Populate calibrated ``max_ir_drop_mv`` and provenance on unconfirmed drafted rails."""
    inference = intent.analysis.get("inference", {}) if isinstance(intent.analysis, Mapping) else {}
    load_prov_map = (
        inference.get("load_provenance", {}) if isinstance(inference, Mapping) else {}
    )
    for rail in intent.rails:
        if rail.confirmed or rail.budget_explicit:
            continue
        derived = _derive_rail_ir_budget_mv(rail, load_prov_map)
        if derived is None:
            continue
        budget_mv, prov = derived
        rail.max_ir_drop_mv = budget_mv
        rail.field_provenance["max_ir_drop_mv"] = prov


_PURE_LOAD_CATEGORIES: frozenset[str] = frozenset(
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


def _attach_power_tree(intent, board, parts):
    from .power_draft import infer_power, populate_rail_role_defaults

    plan = infer_power(board, parts)
    existing = {r.net: r for r in intent.rails}
    for row in plan.rails:
        net = row["net"]
        previous = existing.get(net)
        if previous and previous.role_source in {"schematic", "pcb_topology"}:
            row["role_source"] = previous.role_source
        existing[net] = PowerRailIntent(**row)

    comp_by_ref = (
        {c.refdes: c for c in board.components if c.refdes and not c.dnp}
        if board is not None
        else {}
    )
    for net, rail in list(existing.items()):
        if rail.role_source == "heuristic" and len(rail.source_refs) > 1 and comp_by_ref:
            kept_sources: list[str] = []
            demoted_loads: list[str] = []
            for s_ref in rail.source_refs:
                comp = comp_by_ref.get(s_ref)
                spec = (
                    match_component_spec(
                        refdes=comp.refdes,
                        value=comp.value,
                        footprint=comp.footprint_name or comp.footprint,
                        attributes=comp.attributes,
                    )
                    if comp is not None
                    else None
                )
                if (
                    spec is not None
                    and spec.category in _PURE_LOAD_CATEGORIES
                    and lookup_regulator_spec(component=comp) is None
                ):
                    demoted_loads.append(s_ref)
                else:
                    kept_sources.append(s_ref)
            if kept_sources and demoted_loads:
                existing[net] = replace(
                    rail,
                    source_refs=kept_sources,
                    load_refs=sorted(set(rail.load_refs) | set(demoted_loads)),
                )

    # Multi-cell ESC/BLDC boards: never leave `VBAT` at 3.7V (1S default) when onboard rails or
    # 3-phase bridge components prove a multi-cell pack (e.g. +8V/+12V BEC or 40-100V ESC FETs).
    if board is not None:
        max_pos_rail = max(
            (
                float(r.nominal_voltage_v)
                for r in existing.values()
                if r.nominal_voltage_v is not None and float(r.nominal_voltage_v) > 0.0
            ),
            default=0.0,
        )
        has_motor_bridge = any(
            re.search(
                r"FD6288|EG213\d|DRV83\d\d|DRV870\d|IRF7480|AON7544|NCE6050",
                str(c.value or ""),
                re.I,
            )
            for c in board.components
        )
        for net, rail in list(existing.items()):
            if (
                re.match(r"^V_?BATT?$", net.strip(), re.I)
                and rail.voltage_inferred
                and rail.nominal_voltage_v is not None
                and abs(float(rail.nominal_voltage_v) - 3.7) < 0.05
                and (max_pos_rail >= 7.5 or has_motor_bridge)
            ):
                new_vbat = 14.8 if max_pos_rail < 14.0 else max(24.0, round(max_pos_rail + 4.0, 1))
                existing[net] = replace(rail, nominal_voltage_v=new_vbat)

    intent.rails = [existing[n] for n in sorted(existing)]
    clean_grounds = {g for g in intent.ground_nets if is_ground_net_name(g)}
    intent.ground_nets = sorted(clean_grounds | set(plan.ground_nets))
    intent.regulators = [RegulatorIntent(**r) for r in plan.regulators]
    intent.loads = [_parse_load_intent(r) for r in plan.loads]
    intent.series_links = [SeriesLinkIntent.from_dict(r) for r in plan.series_links]
    intent.analysis = plan.analysis
    intent.models = plan.models
    intent.provenance = plan.provenance
    populate_rail_role_defaults(intent, board, parts)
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
    else:
        from .power_draft import populate_rail_role_defaults

        populate_rail_role_defaults(intent, board, None)
    _apply_calibrated_rail_ir_budgets(intent)

    # Auto-draft candidate power/active devices attached to power rails with matched 2R templates.
    inference = intent.analysis.get("inference", {}) if isinstance(intent.analysis, dict) else {}
    inferred_diss: dict[str, float] = (
        inference.get("device_dissipation_w", {}) if isinstance(inference, dict) else {}
    )
    inferred_basis: dict[str, str] = (
        inference.get("device_power_basis", {}) if isinstance(inference, dict) else {}
    )
    reg_kinds_by_ref = {
        r.refdes: r.kind for r in intent.regulators if r.refdes and r.kind != "source"
    }

    power_attached_refs: set[str] = set(inferred_diss.keys())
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

    comp_by_ref = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    load_prov_map = (
        inference.get("load_provenance", {}) if isinstance(inference, Mapping) else {}
    )
    drafted_devices: list[DevicePowerIntent] = []
    for ref in sorted(power_attached_refs):
        if not (_ACTIVE_DEVICE_REF_RE.match(ref) or ref in inferred_diss):
            continue
        comp = comp_by_ref.get(ref)
        if comp is None:
            continue
        # Never pass a raw 32-char JLC hex UUID as footprint name (Bug #2 fix).
        raw_fp_candidates = (
            comp.footprint_name,
            comp.footprint,
            comp.attributes.get("package", ""),
            comp.attributes.get("Package", ""),
        )
        fp_str = ""
        for cand in raw_fp_candidates:
            s = str(cand or "").strip()
            if s and not _JLC_FOOTPRINT_UUID_RE.fullmatch(s):
                fp_str = s
                break
        spec_match = lookup_thermal_spec(component=comp)
        if not fp_str and spec_match is None:
            continue
        comp_meta = " ".join(
            s
            for s in (
                comp.value,
                fp_str,
                comp.attributes.get("model", ""),
                comp.attributes.get("part_name", ""),
                comp.attributes.get("title", ""),
            )
            if s
        )
        if _NON_THERMAL_IC_FP_RE.search(comp_meta) and ref not in inferred_diss:
            continue
        ref_pads = pads_by_ref.get(ref, [])
        pad_count = len(ref_pads) if ref_pads else None
        has_large_center = False
        if len(ref_pads) >= 5:
            areas = sorted(w * h for w, h in ref_pads)
            median_area = areas[len(areas) // 2]
            if median_area > 0.0 and areas[-1] >= max(1.0, 2.5 * median_area):
                has_large_center = True
        resolved_th = resolve_component_thermal_spec(
            fp_str,
            component=comp,
            pad_count=pad_count,
            spec_match=spec_match,
            has_large_center_pad=has_large_center,
        )
        if resolved_th is None:
            continue
        reg_kind = reg_kinds_by_ref.get(ref)
        if reg_kind == "ldo":
            role = "ldo"
        elif reg_kind in {"switcher", "isolated"}:
            role = "buck"
        elif _MOSFET_REF_RE.match(ref):
            role = "mosfet"
        elif _REGULATOR_ONLY_REF_RE.match(ref):
            role = "buck" if re.match(r"^(?:BUCK|BOOST|DCDC|PMU|PMIC)", ref, re.I) else "ldo"
        else:
            role = "generic"
        raw_diss = inferred_diss.get(ref)
        diss_w = (
            float(raw_diss)
            if (raw_diss is not None and math.isfinite(float(raw_diss)) and float(raw_diss) > 0.0)
            else None
        )
        pkg_family = resolved_th.package_family or "custom"
        base_note = estimate_power_dissipation_note(role=role, package_family=pkg_family)
        basis_str = inferred_basis.get(ref)
        note = f"Auto-estimated ({basis_str}); {base_note}" if basis_str else base_note
        dev_prov: dict[str, Any] = {}
        if resolved_th.theta_ja_provenance is not None:
            dev_prov["theta_ja_c_per_w"] = resolved_th.theta_ja_provenance
        if resolved_th.theta_jb_provenance is not None:
            dev_prov["theta_jb_c_per_w"] = resolved_th.theta_jb_provenance
        if resolved_th.theta_jc_top_provenance is not None:
            dev_prov["theta_jc_c_per_w"] = resolved_th.theta_jc_top_provenance
        if resolved_th.tj_max_provenance is not None:
            dev_prov["tj_max_c"] = resolved_th.tj_max_provenance
        power_src: str | None = None
        power_conf: str | None = None
        if diss_w is not None:
            has_cat_load = any(
                k.startswith(f"{ref}.")
                and isinstance(v, Mapping)
                and v.get("current_a", {}).get("source") in {"datasheet_catalog", "board_attribute"}
                for k, v in load_prov_map.items()
            )
            power_src = "power_tree_derived"
            power_conf = "medium" if (has_cat_load or reg_kind in {"ldo", "switcher"}) else "low"
            dev_prov["estimated_dissipation_w"] = make_provenance(
                diss_w,
                power_src,
                power_conf,
                basis_str or f"Power-tree physics dissipation estimate ({diss_w:g} W)",
            )
        drafted_devices.append(
            DevicePowerIntent(
                refdes=ref,
                dissipation_w=diss_w,
                estimated_dissipation_w=diss_w,
                power_source=power_src,
                power_confidence=power_conf,
                power_basis=basis_str,
                theta_ja_c_per_w=resolved_th.theta_ja_c_per_w,
                thermal_source=resolved_th.source,
                thermal_basis=resolved_th.basis,
                confirmed=False,
                note=note,
                layer=comp.layer or None,
                footprint_size_mm=resolved_th.body_size_mm,
                package_family=resolved_th.package_family,
                theta_jb_c_per_w=resolved_th.theta_jb_c_per_w,
                theta_jc_c_per_w=resolved_th.theta_jc_top_c_per_w,
                tj_max_c=resolved_th.tj_max_c,
                field_provenance=dev_prov,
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
    raw_tms = data.pop("thermal_model_source", None)
    if isinstance(raw_tms, str) and raw_tms.strip():
        if not (isinstance(data.get("thermal_basis"), str) and data["thermal_basis"].strip()):
            data["thermal_basis"] = raw_tms.strip()
        if not (isinstance(data.get("thermal_source"), str) and data["thermal_source"].strip()):
            data["thermal_source"] = "user"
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
        "estimated_dissipation_w",
        "theta_ja_c_per_w",
        "theta_jb_c_per_w",
        "theta_jc_c_per_w",
        "heatsink_rth_c_per_w",
        "heatsink_fin_density_per_cm",
        "heatsink_conductivity_w_per_mk",
        "heatsink_fin_height_mm",
        "tj_max_c",
    ):
        val = data.get(float_key)
        if val is not None:
            data[float_key] = float(val)
    if "field_provenance" in data and not isinstance(data["field_provenance"], Mapping):
        data["field_provenance"] = {}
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
        "iout_max_a",
    ):
        if float_key in data and data[float_key] is not None:
            data[float_key] = float(data[float_key])
    if "field_provenance" in data and not isinstance(data["field_provenance"], Mapping):
        data["field_provenance"] = {}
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
        thermal_env=ThermalEnvironmentIntent.from_dict(raw.get("thermal_env")),
        regulators=[_parse_regulator_intent(i) for i in (raw.get("regulators") or [])],
        loads=[_parse_load_intent(i) for i in (raw.get("loads") or [])],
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

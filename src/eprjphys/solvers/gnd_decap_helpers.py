"""Shared public decoupling-capacitor detection, component classification, and stackup dielectric helpers."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from eprjphys.core.capacitor_derating import is_non_mlcc_dielectric, resolve_capacitor_derating
from eprjphys.core.component_catalog import lookup_passive_spec
from eprjphys.core.intent import PowerIntent, is_ground_net_name, is_power_net_name
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.core.net_classification import (
    guess_voltage_from_net_name,
    is_config_or_control_net,
    is_ground_like_net,
    is_switching_power_node_name,
    is_unassigned_net_name,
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
from eprjphys.core.pinout import ProjectPinNetlist, natural_sort_key
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.topology_parts import is_mechanical_part
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.decap_mounting import extract_mountings
from eprjphys.solvers.mesh_geometry import (
    board_layer_z_positions_mm,
    pad_copper_layer,
    to_polygon_geom,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_planes import is_power

__all__ = [
    "ConfidenceLevel",
    "DEFAULT_CAVITY_H_MM",
    "DEFAULT_ER",
    "DEFAULT_TAN_DELTA",
    "DecapElement",
    "auto_detect_decaps",
    "dielectric_between_layers",
    "is_connector_component",
    "layer_effective_return_heights_m",
    "parse_capacitance_farads",
]


DEFAULT_ER: float = 4.4


DEFAULT_TAN_DELTA: float = 0.02


DEFAULT_CAVITY_H_MM: float = 0.25


ConfidenceLevel = Literal["high", "medium", "low"]


_CONNECTOR_REF_RE = re.compile(
    r"^(?:J|CN|CON|CONN|P|USB(?:[-_]?[A-Z])?|TYPE[-_]?C|FPC|FFC|HDR|X|CARD|TF|SD|AUDIO|JK|RF|LCD|IPSLCD|ANT|"
    r"RJ|LAN|ETH|SFP|HDMI|DCJ|DC|PWR|XT|BAT|BT|TB|TERM|RCA|BNC|SMA|XLR)(?:\d+|\?|$)",
    re.I,
)


_MOSFET_REF_RE = re.compile(r"^(?:Q|M)(?:\d+|\?)", re.I)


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


_IND_FP_RE = re.compile(r"(?:^|[_.\-])(?:IND-(?:SMD|TH)|L(?:0402|0603|0805|1206))(?:$|[_.\-])", re.I)


_IND_VAL_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*[nuµμm]H\b", re.I)


_MAGNETICS_HINT_RE = re.compile(r"(?:QG2439|HR911105|H1102|HX1188|XFMR|MAGNETIC|变压器|网络变压器)", re.I)


_MECHANICAL_REF_RE = re.compile(
    r"^(?:H|MH|FID|PAD|SH|SHIELD|MECH|MTG)(?:\d+|\?|$)|铜柱|安装孔|螺柱|STANDOFF|MOUNT|FIDUCIAL|M\d+\*",
    re.I,
)


_MECHANICAL_DESC_RE = re.compile(
    r"铜柱|安装孔|螺柱|STANDOFF|MOUNT(?:ING)?[_\- ]?HOLE|FIDUCIAL|M\d+\*\d+|螺钉孔|螺丝|屏蔽罩|ICSRC6508",
    re.I,
)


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
    """Return True when a component's footprint/value proves it is a passive/diode/LED/switch/shield/magnetics."""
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
    if val and _IND_VAL_RE.match(val) and not _MOSFET_REF_RE.match(ref):
        return True
    return False


def is_connector_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for external connectors/jacks/headers/displays, even when named ``U*``."""
    if _is_passive_by_footprint(ref, comp):
        return False
    if _CONNECTOR_REF_RE.match(ref.strip()):
        return True
    if comp is None:
        return False
    fp = str(comp.footprint_name or comp.footprint or "").strip()
    return bool(fp and _CONNECTOR_FP_RE.search(fp))


_RES_VAL_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:[kKmM]?[Ω]|OHM|K|M|R)\s*$",
    re.I,
)


_CAP_VAL_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:[pnuµμm]F?)\b",
    re.I,
)


def _is_capacitor_component(ref: str, comp: Component | None = None) -> bool:
    """Return True for decoupling capacitor refdes (C1, CX1, CL1, CR1, CVC4) excluding resistors/connectors."""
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
    """Return True if *net* is a genuine DC supply rail (excluding control, phase, boot & serial)."""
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


_CAP_VALUE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)?\s*f?\b|(\d+)\s*(p|n|u|µ|μ)\s*(\d+)",
    re.I,
)


_BULK_CAP_PACKAGES: frozenset[str] = frozenset(
    k for k in PACKAGE_CAP_RL if not k.isdigit()
)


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


def dielectric_between_layers(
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


def layer_effective_return_heights_m(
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
            g = to_polygon_geom(p)
            if not g.is_empty:
                poly_area[p.layer] += float(g.area)
    max_area = max(poly_area.values(), default=0.0)
    is_plane = {
        n: (max_area <= 0.0 or poly_area[n] >= 0.05 * max_area)
        for n in names
    }
    unbacked_h_m = mm_to_m(
        max(0.8, min(6.0, math.sqrt(max(max_area, 16.0)) / (2.0 * math.pi)))
    )

    heights: dict[str, float] = {}
    for i, name in enumerate(names):
        neighbor_dists: list[float] = []
        for j in range(i - 1, -1, -1):
            if is_plane[names[j]]:
                t_m, _, _ = dielectric_between_layers(board, name, names[j], z_map_mm)
                neighbor_dists.append(t_m)
                break
        for j in range(i + 1, len(names)):
            if is_plane[names[j]]:
                t_m, _, _ = dielectric_between_layers(board, name, names[j], z_map_mm)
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


def auto_detect_decaps(
    board: BoardGeometry,
    gnd_net: str,
    copper_layer_names: Sequence[str],
    default_board_thickness_mm: float = 1.6,
    intent: PowerIntent | None = None,
    deferred_pairs: list | None = None,
    *,
    power_nets: set[str] | None = None,
    pinout: ProjectPinNetlist | None = None,
    extract_mountings_fn: Any = None,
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
                layer=pad_copper_layer(gpad, copper_layer_names),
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
    return _mount_decaps(
        board,
        default_board_thickness_mm,
        decaps,
        pad_pairs,
        extract_mountings_fn=extract_mountings_fn,
    )


def _mount_decaps(board, thickness, decaps, pad_pairs, *, extract_mountings_fn: Any = None):
    z = board_layer_z_positions_mm(board, thickness)
    tracker = current_progressive_tracker()
    if tracker:
        tracker.update_subprogress("mesh_ports", 0.0, f"提取 {len(pad_pairs)} 个去耦电容的安装路径")

    def progress(done, total):
        check_solver_cancelled()
        if tracker:
            tracker.update_subprogress(
                "mesh_ports", 0.5 * done / total, f"去耦电容安装路径 {done}/{total}"
            )

    mount_fn = extract_mountings if extract_mountings_fn is None else extract_mountings_fn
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
            decaps, mount_fn(board, z, pad_pairs, progress=progress), strict=True
        )
    ]

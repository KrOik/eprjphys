"""Real-world MLCC DC-bias, temperature derating, SRF shift, and board capacitor audit.

Uses smooth empirical Class I/II capacitance retention curves (strictly labeled
``model_basis="empirical"``, ``confidence_level="screen_only"``); replace nominal class
curves with manufacturer part-specific DC-bias curves for final PDN signoff.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.gnd_return import parse_capacitance_farads
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

DielectricClass = Literal["C0G", "NP0", "X7R", "X5R", "X6S", "Y5V"]

PACKAGE_ESL_H: dict[str, float] = {
    "0201": 0.25e-9,
    "0402": 0.40e-9,
    "0603": 0.60e-9,
    "0805": 0.85e-9,
    "1206": 1.05e-9,
    "1210": 1.25e-9,
}

# Empirical DC-bias retention parameters: floor + (1 - floor) / (1 + (u / u0)^p).
_BIAS_PARAMS: dict[str, tuple[float, float, float]] = {
    "X7R": (0.18, 0.72, 2.0),
    "X5R": (0.12, 0.56, 2.0),
    "X6S": (0.10, 0.48, 2.1),
    "Y5V": (0.06, 0.28, 2.2),
}

# Package thin-dielectric penalty multiplier on normalized bias u = |V_dc| / V_rated.
_PACKAGE_BIAS_SCALE: dict[str, float] = {
    "0201": 1.30,
    "0402": 1.18,
    "0603": 1.00,
    "0805": 0.88,
    "1206": 0.78,
    "1210": 0.70,
}

_PKG_RE = re.compile(r"(0201|0402|0603|0805|1206|1210)")
_DIEL_RE = re.compile(r"\b(C0G|NP0|X7R|X5R|X6S|Y5V)\b", re.IGNORECASE)
_VOLT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*V\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class MlccSpec:
    """Multilayer ceramic capacitor nominal and parasitic parameters."""

    refdes: str
    nominal_c_f: float
    rated_v: float
    dielectric: DielectricClass = "X7R"
    package: str = "0603"
    esr_ohm: float | None = None
    esl_h: float | None = None

    def __post_init__(self) -> None:
        validate_positive_finite(self.nominal_c_f, f"{self.refdes}.nominal_c_f")
        validate_positive_finite(self.rated_v, f"{self.refdes}.rated_v")
        d = str(self.dielectric).upper()
        if d not in ("C0G", "NP0", "X7R", "X5R", "X6S", "Y5V"):
            raise ValueError(f"Unsupported MLCC dielectric class: {self.dielectric!r}")
        if self.esr_ohm is not None and (not math.isfinite(self.esr_ohm) or self.esr_ohm < 0.0):
            raise ValueError(f"{self.refdes}.esr_ohm must be finite and >= 0")
        if self.esl_h is not None and (not math.isfinite(self.esl_h) or self.esl_h < 0.0):
            raise ValueError(f"{self.refdes}.esl_h must be finite and >= 0")

    @property
    def effective_esl_h(self) -> float:
        if self.esl_h is not None:
            return float(self.esl_h)
        return PACKAGE_ESL_H.get(self.package, 0.60e-9)

    @property
    def effective_esr_ohm(self) -> float:
        if self.esr_ohm is not None:
            return float(self.esr_ohm)
        return 0.015 if self.nominal_c_f >= 1.0e-6 else 0.05


def mlcc_dc_bias_factor(
    v_dc_v: float,
    rated_v: float,
    *,
    dielectric: str = "X7R",
    package: str = "0603",
) -> float:
    """Return empirical DC-bias capacitance retention C(V_dc) / C(0) in (0, 1]."""
    validate_positive_finite(rated_v, "rated_v")
    v_abs = abs(float(v_dc_v))
    if not math.isfinite(v_abs):
        raise ValueError("v_dc_v must be finite")
    d = dielectric.upper()
    if d in ("C0G", "NP0"):
        return 1.0
    if d not in _BIAS_PARAMS:
        raise ValueError(f"Unsupported MLCC dielectric class: {dielectric!r}")
    floor, u0, power = _BIAS_PARAMS[d]
    pkg_scale = _PACKAGE_BIAS_SCALE.get(package, 1.0)
    u = (v_abs / rated_v) * pkg_scale
    if u <= 0.0:
        return 1.0
    return float(floor + (1.0 - floor) / (1.0 + (u / u0) ** power))


def mlcc_temp_factor(temp_c: float, *, dielectric: str = "X7R") -> float:
    """Return empirical temperature capacitance multiplier centered at 25 C."""
    tc = float(temp_c)
    if not (math.isfinite(tc) and -55.0 <= tc <= 150.0):
        raise ValueError("temp_c must be finite and in [-55, 150] C")
    d = dielectric.upper()
    dt = tc - 25.0
    if d in ("C0G", "NP0"):
        return float(1.0 + 30.0e-6 * dt)
    if d == "X7R":
        # Smooth quadratic drop respecting +/-15% over [-55, 125] C.
        return float(max(0.82, 1.0 - 1.3e-5 * (dt * dt)))
    if d == "X5R":
        # Within +/-15% over [-55, 85] C; steeper rolloff past 85 C.
        base = 1.0 - 2.2e-5 * (dt * dt)
        extra = 0.004 * max(0.0, tc - 85.0)
        return float(max(0.55, base - extra))
    if d == "X6S":
        return float(max(0.75, 1.0 - 1.9e-5 * (dt * dt)))
    if d == "Y5V":
        # Peaks near 20-25 C; sharp loss toward -30 C and +85 C.
        return float(max(0.18, math.exp(-((dt / 45.0) ** 2))))
    raise ValueError(f"Unsupported MLCC dielectric class: {dielectric!r}")


def evaluate_mlcc_operating_point(
    spec: MlccSpec,
    *,
    v_dc_v: float,
    temp_c: float = 25.0,
    max_voltage_ratio: float = 0.8,
) -> dict[str, Any]:
    """Evaluate derated capacitance, SRF shift, and voltage-rating margins for an MLCC."""
    validate_positive_finite(max_voltage_ratio, "max_voltage_ratio")
    f_bias = mlcc_dc_bias_factor(
        v_dc_v, spec.rated_v, dielectric=spec.dielectric, package=spec.package
    )
    f_temp = mlcc_temp_factor(temp_c, dielectric=spec.dielectric)
    c_eff = spec.nominal_c_f * f_bias * f_temp
    esl = spec.effective_esl_h
    esr = spec.effective_esr_ohm
    srf_nom = (
        1.0 / (2.0 * math.pi * math.sqrt(esl * spec.nominal_c_f)) if esl > 0.0 else float("inf")
    )
    srf_eff = 1.0 / (2.0 * math.pi * math.sqrt(esl * c_eff)) if esl > 0.0 else float("inf")
    v_ratio = abs(float(v_dc_v)) / spec.rated_v
    over_rated = v_ratio > 1.0 + 1.0e-12
    exceeds_derating = v_ratio > max_voltage_ratio + 1.0e-12

    provenance = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="EIA_Class_II_DC_Bias_and_Temperature_Derating_plus_Series_RLC_SRF",
        material_basis="nominal_assumed",
        validity_bounds=(
            f"dielectric={spec.dielectric}, package={spec.package}, rated_v={spec.rated_v}",
            "Class-level empirical rolloff; substitute vendor DC-bias curve for final signoff",
        ),
        failure_conditions=(
            "Part-specific ceramic formulation deviating from generic class curve",
            "AC ripple self-heating or aging over operating lifetime",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "refdes": spec.refdes,
        "dielectric": spec.dielectric,
        "package": spec.package,
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "passed": bool(not over_rated and not exceeds_derating),
        "nominal_c_f": float(spec.nominal_c_f),
        "effective_c_f": float(c_eff),
        "dc_bias_factor": float(f_bias),
        "temp_factor": float(f_temp),
        "retention_pct": float(f_bias * f_temp * 100.0),
        "esr_ohm": float(esr),
        "esl_h": float(esl),
        "srf_nominal_hz": float(srf_nom),
        "srf_effective_hz": float(srf_eff),
        "v_dc_v": float(v_dc_v),
        "rated_v": float(spec.rated_v),
        "voltage_ratio": float(v_ratio),
        "over_rated_voltage": bool(over_rated),
        "exceeds_derating_limit": bool(exceeds_derating),
        "provenance": provenance,
    }


def mlcc_impedance_curve(
    spec: MlccSpec,
    f_hz: Sequence[float] | np.ndarray,
    *,
    v_dc_v: float = 0.0,
    temp_c: float = 25.0,
) -> dict[str, Any]:
    """Return nominal and derated complex impedance curves Z(f) for an MLCC."""
    f = np.asarray(f_hz, dtype=float)
    if f.ndim != 1 or f.size < 1 or np.any(f <= 0.0) or np.any(~np.isfinite(f)):
        raise ValueError("f_hz must be a non-empty 1D array of positive finite frequencies")
    op = evaluate_mlcc_operating_point(spec, v_dc_v=v_dc_v, temp_c=temp_c)
    omega = 2.0 * math.pi * f
    esr = op["esr_ohm"]
    esl = op["esl_h"]
    z_nom = esr + 1j * omega * esl + 1.0 / (1j * omega * spec.nominal_c_f)
    z_eff = esr + 1j * omega * esl + 1.0 / (1j * omega * op["effective_c_f"])
    passivity_ok = bool(np.all(z_eff.real >= -1.0e-12))
    return {
        "f_hz": f,
        "z_nominal": z_nom,
        "z_effective": z_eff,
        "passivity_ok": passivity_ok,
        "operating_point": op,
    }


def _infer_package(footprint: str, attrs: Mapping[str, str]) -> tuple[str, bool]:
    blob = " ".join([footprint, attrs.get("package", ""), attrs.get("part_name", "")])
    m = _PKG_RE.search(blob)
    if m:
        return m.group(1), False
    return "0603", True


def _infer_dielectric(
    attrs: Mapping[str, str], default_dielectric: DielectricClass
) -> tuple[DielectricClass, bool]:
    blob = " ".join(
        [attrs.get("description", ""), attrs.get("part_name", ""), attrs.get("model", "")]
    )
    m = _DIEL_RE.search(blob)
    if m:
        return m.group(1).upper(), False  # type: ignore[return-value]
    return default_dielectric, True


def _infer_rated_v(attrs: Mapping[str, str], default_rated_v: float) -> tuple[float, bool]:
    blob = " ".join([attrs.get("description", ""), attrs.get("part_name", "")])
    m = _VOLT_RE.search(blob)
    if m:
        val = float(m.group(1))
        if 1.0 <= val <= 5000.0:
            return val, False
    return float(default_rated_v), True


def board_mlcc_derating_audit(
    board: Any,
    rail_voltages_v: Mapping[str, float],
    *,
    temp_c: float = 65.0,
    default_dielectric: DielectricClass = "X7R",
    default_rated_v: float = 16.0,
    max_voltage_ratio: float = 0.8,
) -> dict[str, Any]:
    """Audit DC-bias & temperature capacitance loss across real board rail capacitors."""
    if not rail_voltages_v:
        raise ValueError("rail_voltages_v must be non-empty")

    pads_by_ref: dict[str, set[str]] = {}
    for pad in getattr(board, "pads", ()) or ():
        ref = str(getattr(pad, "refdes", "") or "").strip()
        net = str(getattr(pad, "net", "") or "").strip()
        if ref and net:
            pads_by_ref.setdefault(ref, set()).add(net)

    items: list[dict[str, Any]] = []
    by_rail: dict[str, dict[str, float]] = {
        net: {"nominal_c_f": 0.0, "effective_c_f": 0.0, "cap_count": 0.0}
        for net in rail_voltages_v
    }
    flagged_count = 0

    for comp in getattr(board, "components", ()) or ():
        if bool(getattr(comp, "dnp", False)):
            continue
        ref = str(getattr(comp, "refdes", "") or "").strip()
        if not ref.upper().startswith("C"):
            continue
        nets = pads_by_ref.get(ref, set())
        rail_hits = [n for n in nets if n in rail_voltages_v]
        if not rail_hits:
            continue
        rail = rail_hits[0]
        v_rail = float(rail_voltages_v[rail])
        val_txt = str(getattr(comp, "value", "") or "")
        fp_txt = str(getattr(comp, "footprint_name", "") or "")
        attrs = dict(getattr(comp, "attributes", {}) or {})
        c_nom, esl_est, esr_est = parse_capacitance_farads(val_txt, fp_txt)
        if not (c_nom and c_nom > 0.0):
            continue
        pkg, pkg_assumed = _infer_package(fp_txt, attrs)
        diel, diel_assumed = _infer_dielectric(attrs, default_dielectric)
        rv, rv_assumed = _infer_rated_v(attrs, default_rated_v)
        spec = MlccSpec(
            refdes=ref,
            nominal_c_f=float(c_nom),
            rated_v=rv,
            dielectric=diel,
            package=pkg,
            esr_ohm=float(esr_est),
            esl_h=float(esl_est),
        )
        op = evaluate_mlcc_operating_point(
            spec, v_dc_v=v_rail, temp_c=temp_c, max_voltage_ratio=max_voltage_ratio
        )
        op["rail_net"] = rail
        op["assumed_fields"] = [
            name
            for name, flag in (
                ("package", pkg_assumed),
                ("dielectric", diel_assumed),
                ("rated_v", rv_assumed),
            )
            if flag
        ]
        items.append(op)
        by_rail[rail]["nominal_c_f"] += float(c_nom)
        by_rail[rail]["effective_c_f"] += float(op["effective_c_f"])
        by_rail[rail]["cap_count"] += 1.0
        if not op["passed"]:
            flagged_count += 1

    rail_summary: dict[str, dict[str, Any]] = {}
    for rail, acc in by_rail.items():
        nom_uf = acc["nominal_c_f"] * 1.0e6
        eff_uf = acc["effective_c_f"] * 1.0e6
        loss_pct = ((nom_uf - eff_uf) / nom_uf * 100.0) if nom_uf > 0.0 else 0.0
        rail_summary[rail] = {
            "cap_count": int(acc["cap_count"]),
            "nominal_total_uf": nom_uf,
            "effective_total_uf": eff_uf,
            "total_loss_pct": loss_pct,
        }

    return {
        "board_name": str(getattr(board, "name", "")),
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "temp_c": float(temp_c),
        "cap_count": len(items),
        "flagged_count": flagged_count,
        "passed": flagged_count == 0,
        "rail_summary": rail_summary,
        "capacitors": items,
        "provenance": PhysicsProvenance(
            model_basis="empirical",
            governing_equation="Board_MLCC_DC_Bias_and_Temperature_Derating_Audit",
            material_basis="nominal_assumed",
            validity_bounds=(
                f"temp_c={temp_c} C, max_voltage_ratio={max_voltage_ratio}",
                "Missing dielectric/voltage rating falls back to explicit defaults (screen_only)",
            ),
            failure_conditions=(
                "Actual BOM capacitors using different dielectric class or voltage rating",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


def evaluate_derated_pdn_bank(
    specs: Sequence[MlccSpec],
    f_hz: Sequence[float] | np.ndarray,
    *,
    v_dc_v: float,
    temp_c: float = 65.0,
) -> dict[str, Any]:
    """Compare parallel decap bank impedance Z(f) at nominal vs biased/hot operating points."""
    if not specs:
        raise ValueError("specs must be non-empty")
    f = np.asarray(f_hz, dtype=float)
    y_nom = np.zeros(f.size, dtype=complex)
    y_eff = np.zeros(f.size, dtype=complex)
    for sp in specs:
        c = mlcc_impedance_curve(sp, f, v_dc_v=v_dc_v, temp_c=temp_c)
        y_nom += 1.0 / c["z_nominal"]
        y_eff += 1.0 / c["z_effective"]
    z_nom = 1.0 / y_nom
    z_eff = 1.0 / y_eff
    z_nom_mag = np.abs(z_nom)
    z_eff_mag = np.abs(z_eff)
    max_nom = float(np.max(z_nom_mag))
    max_eff = float(np.max(z_eff_mag))
    f_peak_nom = float(f[int(np.argmax(z_nom_mag))])
    f_peak_eff = float(f[int(np.argmax(z_eff_mag))])
    worst_inc_pct = float(np.max((z_eff_mag - z_nom_mag) / np.maximum(z_nom_mag, 1.0e-30)) * 100.0)
    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "cap_count": len(specs),
        "v_dc_v": float(v_dc_v),
        "temp_c": float(temp_c),
        "max_z_nominal_ohm": max_nom,
        "max_z_derated_ohm": max_eff,
        "worst_z_increase_pct": worst_inc_pct,
        "peak_freq_nominal_hz": f_peak_nom,
        "peak_freq_derated_hz": f_peak_eff,
        "anti_resonance_shift_hz": float(f_peak_eff - f_peak_nom),
        "passivity_ok": bool(np.all(z_eff.real >= -1.0e-12)),
        "f_hz": f.tolist(),
        "z_nominal_mag_ohm": z_nom_mag.tolist(),
        "z_derated_mag_ohm": z_eff_mag.tolist(),
    }


def board_pdn_derated_bank_study(
    board: Any,
    rail_net: str,
    rail_voltage_v: float,
    *,
    temp_c: float = 75.0,
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 3.0e8,
    n_points: int = 100,
    default_dielectric: DielectricClass = "X7R",
    default_rated_v: float = 16.0,
) -> dict[str, Any]:
    """Extract real board capacitors on ``rail_net`` and compare nominal vs derated bank Z(f)."""
    audit = board_mlcc_derating_audit(
        board,
        {rail_net: rail_voltage_v},
        temp_c=temp_c,
        default_dielectric=default_dielectric,
        default_rated_v=default_rated_v,
    )
    specs = [
        MlccSpec(
            refdes=item["refdes"],
            nominal_c_f=item["nominal_c_f"],
            rated_v=item["rated_v"],
            dielectric=item["dielectric"],
            package=item["package"],
            esr_ohm=item["esr_ohm"],
            esl_h=item["esl_h"],
        )
        for item in audit["capacitors"]
    ]
    if not specs:
        raise ValueError(f"No capacitors found connected to rail {rail_net!r}")
    f_hz = np.geomspace(f_min_hz, f_max_hz, max(16, int(n_points)))
    bank = evaluate_derated_pdn_bank(specs, f_hz, v_dc_v=rail_voltage_v, temp_c=temp_c)
    bank["board_name"] = str(getattr(board, "name", ""))
    bank["rail_net"] = rail_net
    bank["rail_summary"] = audit["rail_summary"].get(rail_net, {})
    bank["provenance"] = audit["provenance"]
    return bank


__all__ = [
    "MlccSpec",
    "board_mlcc_derating_audit",
    "board_pdn_derated_bank_study",
    "evaluate_derated_pdn_bank",
    "evaluate_mlcc_operating_point",
    "mlcc_dc_bias_factor",
    "mlcc_impedance_curve",
    "mlcc_temp_factor",
]

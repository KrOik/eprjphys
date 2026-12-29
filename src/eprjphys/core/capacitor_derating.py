"""Package-level MLCC estimates. A measured c_at_bias (farads) takes precedence."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from .ir import Component
from .ota_registry import get_ota_domain
from .passive_fields import (
    NON_MLCC_DIELECTRICS,
    _assumed_mlcc_rating_v,
    assumed_rating,
    bias_factor,
    capacitor_fields,
)

_NON_MLCC_ALIASES: frozenset[str] = NON_MLCC_DIELECTRICS | frozenset(
    {"ALUMINUM", "ELECTROLYTIC", "SOLID_POLYMER", "POSCAP", "OSCON"}
)


def is_non_mlcc_dielectric(dielectric: str | None) -> bool:
    """Return True for dielectrics with zero Class-II MLCC DC-bias capacitance collapse."""
    if not dielectric:
        return False
    norm = str(dielectric).strip().upper().replace("-", "_")
    return norm in _NON_MLCC_ALIASES

# (t_min_c, t_max_c, cold_ratio, hot_ratio, freq_decay_per_decade)
_DEFAULT_DIELECTRICS: dict[str, tuple[float, float, float, float, float]] = {
    "C0G": (-55.0, 125.0, 1.0, 1.0, 0.0),
    "X7R": (-55.0, 125.0, 0.90, 0.85, 0.015),
    "X5R": (-55.0, 85.0, 0.90, 0.85, 0.020),
    "X6S": (-55.0, 105.0, 0.85, 0.78, 0.022),
    "Y5V": (-30.0, 85.0, 0.40, 0.18, 0.035),
}


def capacitor_properties(comp: Component):
    cap = capacitor_fields(comp)
    return cap.dielectric, cap.rated, cap.package


_MLCC_CHIP_PACKAGES: frozenset[str] = frozenset(
    {"0201", "0402", "0603", "0805", "1206", "1210", "1812", "2220"}
)


def infer_mlcc_dielectric(kind: str, size: str, nominal_f: float) -> tuple[str, str]:
    """Infer realistic Class-I/Class-II MLCC dielectric when BOM omits dielectric code."""
    norm = (kind or "unknown").strip().upper().replace("NP0", "C0G").replace("NPO", "C0G")
    if norm and norm != "UNKNOWN":
        return norm, "board"
    if size not in _MLCC_CHIP_PACKAGES or nominal_f <= 0.0 or nominal_f > 100.0e-6:
        return "unknown", "unknown"
    if nominal_f <= 1.0e-9:
        return "C0G", "inferred"
    if (
        (size in {"0201", "0402"} and nominal_f >= 4.7e-7)
        or (size == "0603" and nominal_f >= 2.2e-6)
        or (size == "0805" and nominal_f >= 10.0e-6)
        or nominal_f >= 22.0e-6
    ):
        return "X5R", "inferred"
    return "X7R", "inferred"


def assumed_mlcc_rating(bias_v: float, nominal_f: float, size: str) -> float:
    """Industry-standard voltage rating floor for SMD MLCC packages when BOM omits rating."""
    if size not in _MLCC_CHIP_PACKAGES or nominal_f <= 0.0 or nominal_f > 100.0e-6:
        return assumed_rating(bias_v)
    return _assumed_mlcc_rating_v(bias_v, nominal_f, size)


def temperature_factor(kind: str, temperature_c: float = 25.0) -> tuple[float, bool]:
    """Return ``(c_ratio_vs_25c, outside_temperature_rating)`` for an MLCC dielectric."""
    key = (kind or "unknown").strip().upper().replace("NP0", "C0G").replace("NPO", "C0G")
    ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
    if key in ota_diels:
        sp = ota_diels[key]
        lo, hi, cold, hot = (
            float(sp["t_min_c"]),
            float(sp["t_max_c"]),
            float(sp["cold_ratio"]),
            float(sp["hot_ratio"]),
        )
    elif key in _DEFAULT_DIELECTRICS:
        lo, hi, cold, hot, _ = _DEFAULT_DIELECTRICS[key]
    else:
        return 1.0, False
    ratio = float(np.interp(float(temperature_c), [lo, 25.0, hi], [cold, 1.0, hot]))
    return ratio, not (lo <= float(temperature_c) <= hi)


def capacitor_frequency_curve(
    effective_f: float,
    esl_h: float,
    esr_ohm: float,
    freqs_hz,
    *,
    dielectric: str = "X7R",
) -> dict:
    """Evaluate MLCC impedance and apparent/intrinsic capacitance vs frequency."""
    f = np.asarray(freqs_hz, dtype=float)
    finite_parts = all(math.isfinite(v) for v in (effective_f, esl_h, esr_ohm))
    if not finite_parts or not np.all(np.isfinite(f)):
        raise ValueError("Capacitance, frequencies and parasitics must be finite")
    if effective_f <= 0 or esl_h < 0 or esr_ohm < 0 or np.any(f <= 0):
        raise ValueError("Specify positive capacitance/frequencies and nonnegative ESR/ESL")
    key = (dielectric or "unknown").strip().upper().replace("NP0", "C0G").replace("NPO", "C0G")
    decay = _DEFAULT_DIELECTRICS.get(key, (0.0, 0.0, 1.0, 1.0, 0.0))[4]
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            decades_above_1khz = np.maximum(0.0, np.log10(f) - 3.0)
            c_intrinsic = effective_f * np.maximum(0.5, 1.0 - decay * decades_above_1khz)
            w = 2.0 * np.pi * f
            reactance = w * esl_h - (1.0 / w) / c_intrinsic
            impedance = np.hypot(esr_ohm, reactance)
            c_apparent = np.divide(
                -1.0 / w, reactance, out=np.zeros_like(reactance), where=reactance < 0.0
            )
    except FloatingPointError as exc:
        raise ValueError("Capacitor frequency curve exceeds the numeric range") from exc
    srf_hz = (0.5 / math.pi) / math.sqrt(effective_f) / math.sqrt(esl_h) if esl_h else None
    if srf_hz is not None and not math.isfinite(srf_hz):
        raise ValueError("Resonance frequency exceeds the numeric range")
    return dict(
        frequency_hz=f.tolist(),
        intrinsic_c_f=c_intrinsic.tolist(),
        apparent_c_f=c_apparent.tolist(),
        impedance_ohm=impedance.tolist(),
        reactance_ohm=reactance.tolist(),
        srf_hz=srf_hz,
    )


def derate_capacitor(
    comp,
    nominal_f,
    voltage_v,
    c_at_bias=None,
    *,
    temperature_c: float = 25.0,
):
    raw_kind, rating, size = capacitor_properties(comp)
    kind, dielectric_source = infer_mlcc_dielectric(raw_kind, size, float(nominal_f))
    bias = abs(float(voltage_v))
    rated = rating or assumed_mlcc_rating(bias, float(nominal_f), size)
    bias_frac = (
        1.0
        if is_non_mlcc_dielectric(kind)
        else (bias_factor(kind, size, bias / rated) if rated > 0 else 1.0)
    )
    temp_frac, over_temp = temperature_factor(kind, temperature_c)
    if c_at_bias is not None:
        effective = float(c_at_bias) * temp_frac
    else:
        effective = float(nominal_f) * bias_frac * temp_frac
    if nominal_f <= 0 or effective <= 0 or not math.isfinite(effective):
        raise ValueError("Capacitance must be finite and positive")
    overvolt = bias > rated
    return dict(
        nominal_f=nominal_f,
        effective_f=effective,
        rated_voltage_v=rated,
        package=size,
        dielectric=kind,
        dielectric_source=dielectric_source,
        rating_source="board" if rating else "assumption",
        source="datasheet" if c_at_bias is not None else "estimate",
        factors=dict(bias=bias_frac, temperature=temp_frac),
        overvoltage=overvolt,
        over_temperature=over_temp,
        outside_rating=bool(overvolt or over_temp),
    )


def _derate_non_mlcc_spec(spec, voltage_v: float, temperature_c: float) -> dict:
    """Derate a non-MLCC capacitor spec (AL_ELEC/TANTALUM/POLYMER/FILM) with 1.0 DC bias."""
    tol = {"J": 0.05, "K": 0.1, "M": 0.2}.get(spec.tolerance, spec.tolerance)
    if str(tol).endswith("%"):
        tol = float(str(tol)[:-1]) / 100.0
    tol_f = float(tol)
    if spec.rated_v is not None and spec.rated_v <= 0:
        raise ValueError("Rated voltage must be positive")
    if spec.nominal_f <= 0 or not 0 <= tol_f < 1 or min(spec.esl_h, spec.esr_ohm) < 0:
        raise ValueError("Invalid capacitor rating or tolerance")
    bias_ratio = abs(voltage_v) / spec.rated_v if spec.rated_v else 0.0
    factors = dict(bias=1.0, temperature=1.0, age=1.0, tolerance=1.0 - tol_f)
    effective = float(spec.nominal_f) * factors["tolerance"]
    if effective <= 0 or not math.isfinite(effective):
        raise ValueError("Derating outside model range")
    srf_hz = (
        1.0 / (2.0 * math.pi * math.sqrt(effective * spec.esl_h)) if spec.esl_h else None
    )
    overvolt = bool(spec.rated_v is not None and bias_ratio > 1.0)
    outside = bool(overvolt or not -55.0 <= temperature_c <= 125.0)
    return dict(
        nominal_f=float(spec.nominal_f),
        effective_f=effective,
        factors=factors,
        voltage_v=voltage_v,
        temperature_c=temperature_c,
        outside_rating=outside,
        overvoltage=overvolt,
        dielectric=spec.dielectric,
        rated_voltage_v=spec.rated_v,
        rating_source="board" if spec.rated_v is not None else "assumption",
        srf_hz=srf_hz,
        source="model",
    )


def resolve_capacitor_derating(
    comp: Component | None,
    nominal_f: float,
    voltage_v: float,
    *,
    temperature_c: float = 25.0,
    model_spec=None,
    c_at_bias: float | None = None,
):
    """Single-source capacitor derating resolution shared by AC PDN and target-impedance studies.

    Priority:
    1. Explicit ``models.capacitors`` entry (4D :class:`CapacitorModelSpec`).
    2. Explicit ``c_at_bias`` override (datasheet / measured value at bias).
    3. Board component attributes + package-size bias & temperature estimate.
    """
    if model_spec is not None:
        from .component_models import CapacitorModelSpec

        spec = CapacitorModelSpec.from_dict(model_spec)
        explicit_rating = None
        pkg = ""
        if comp is not None:
            _, explicit_rating, pkg = capacitor_properties(comp)
            if (
                abs(float(voltage_v)) > 0.0
                and spec.rated_v is not None
                and explicit_rating is None
                and math.isclose(
                    spec.rated_v,
                    assumed_mlcc_rating(0.0, float(spec.nominal_f), pkg),
                    rel_tol=1e-6,
                )
            ):
                upgraded = assumed_mlcc_rating(abs(float(voltage_v)), float(spec.nominal_f), pkg)
                if upgraded > spec.rated_v:
                    spec = replace(spec, rated_v=upgraded)
        rating_src = (
            "board"
            if (explicit_rating is not None or (comp is None and spec.rated_v is not None))
            else "assumption"
        )
        if is_non_mlcc_dielectric(spec.dielectric) and spec.dielectric.upper() not in {
            "C0G",
            "NP0",
        }:
            out = _derate_non_mlcc_spec(spec, voltage_v, temperature_c)
            out["rating_source"] = rating_src
            return out
        out = spec.derate(voltage_v, temperature_c, package=pkg)
        out.setdefault("nominal_f", float(spec.nominal_f))
        out.setdefault("source", "model")
        out.setdefault("overvoltage", bool(out.get("outside_rating")))
        out.setdefault("dielectric", spec.dielectric)
        out.setdefault("rated_voltage_v", spec.rated_v)
        out.setdefault("rating_source", rating_src)
        return out
    if comp is not None:
        out = derate_capacitor(
            comp,
            nominal_f,
            voltage_v,
            c_at_bias=c_at_bias,
            temperature_c=temperature_c,
        )
        out.setdefault("voltage_v", voltage_v)
        out.setdefault("temperature_c", temperature_c)
        out.setdefault(
            "outside_rating",
            bool(out.get("overvoltage") or out.get("over_temperature")),
        )
        return out
    effective = float(c_at_bias) if c_at_bias is not None else float(nominal_f)
    if nominal_f <= 0 or effective <= 0 or not math.isfinite(effective):
        raise ValueError("Capacitance must be finite and positive")
    return dict(
        nominal_f=nominal_f,
        effective_f=effective,
        voltage_v=voltage_v,
        temperature_c=temperature_c,
        source="datasheet" if c_at_bias is not None else "estimate",
        outside_rating=False,
        overvoltage=False,
    )

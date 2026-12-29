"""Portable part libraries. Default MLCC curves are estimates, not vendor limits."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from .ir import Component
from .ota_registry import get_ota_domain
from .passive_fields import _assumed_mlcc_rating_v, bias_factor, capacitor_fields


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


# Lower temperature, upper temperature, cold/hot C ratio, aging % per decade
_DIELECTRICS = {
    "C0G": (-55, 125, 1, 1, 0),
    "X7R": (-55, 125, 0.90, 0.85, 2),
    "X5R": (-55, 85, 0.90, 0.85, 2),
    "X6S": (-55, 105, 0.85, 0.78, 2.5),
    "Y5V": (-30, 85, 0.40, 0.18, 5),
}


@dataclass
class PartLoadModel:
    name: str
    loads: list[LoadGroupIntent]

    def __post_init__(self):
        self.loads = [LoadGroupIntent(**x) if isinstance(x, dict) else x for x in self.loads]


@dataclass
class CapacitorModelSpec:
    nominal_f: float
    rated_v: float | None = None
    dielectric: str = "C0G"
    tolerance: float | str = 0
    esr_ohm: float = 0.01
    esl_h: float = 0.5e-9
    bias_curve: list[list[float]] = field(default_factory=list)
    temperature_curve: list[list[float]] = field(default_factory=list)
    aging_pct_decade: float | None = None
    hours: float = 1
    kappa_rated: float | None = None
    spice: str | None = None
    part: str | None = None

    @classmethod
    def from_dict(cls, raw: "CapacitorModelSpec | Mapping[str, Any]") -> "CapacitorModelSpec":
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError(f"Expected CapacitorModelSpec or mapping, got {type(raw).__name__}")
        return cls(**normalize_capacitor_model_dict(raw))

    def derate(
        self,
        voltage_v: float,
        temperature_c: float = 25,
        *,
        package: str = "",
    ) -> dict:
        key = self.dielectric.upper().replace("NP0", "C0G").replace("NPO", "C0G")
        ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
        if key in ota_diels:
            sp = ota_diels[key]
            lo, hi, cold, hot, rate = (
                sp["t_min_c"],
                sp["t_max_c"],
                sp["cold_ratio"],
                sp["hot_ratio"],
                sp["aging_pct_decade"],
            )
        elif key in _DIELECTRICS:
            lo, hi, cold, hot, rate = _DIELECTRICS[key]
        else:
            raise ValueError(f"Unknown capacitor dielectric {key}")
        tol = {"J": 0.05, "K": 0.1, "M": 0.2}.get(self.tolerance, self.tolerance)
        if str(tol).endswith("%"):
            tol = float(tol[:-1]) / 100
        if self.rated_v is not None and self.rated_v <= 0:
            raise ValueError("Rated voltage must be positive")
        if self.nominal_f <= 0 or not 0 <= float(tol) < 1 or min(self.esl_h, self.esr_ohm) < 0:
            raise ValueError("Invalid capacitor rating or tolerance")
        if (
            self.bias_curve or (self.kappa_rated is not None and self.kappa_rated != 1)
        ) and not self.rated_v:
            raise ValueError("Bias curve requires rated_v")
        pkg = package
        if not pkg and self.part:
            pkg = capacitor_fields(
                Component("C", "", "T", 0.0, 0.0, attributes={"MPN": self.part})
            ).package
        eff_rated = self.rated_v
        if (
            eff_rated is None
            and abs(voltage_v) > 0
            and key != "C0G"
            and not self.bias_curve
            and self.kappa_rated is None
        ):
            eff_rated = _assumed_mlcc_rating_v(abs(float(voltage_v)), float(self.nominal_f), pkg)
        bias = abs(voltage_v) / eff_rated if eff_rated else 0

        def factor(curve, x):
            a, b = np.asarray(sorted(curve), float).T
            return float(np.interp(x, a, b))

        if self.bias_curve:
            bias_fac = factor(self.bias_curve, bias)
        elif self.kappa_rated is not None:
            bias_fac = factor([(0, 1), (1, self.kappa_rated)], bias)
        elif key == "C0G" or bias <= 0:
            bias_fac = 1.0
        else:
            bias_fac = float(bias_factor(key, pkg, bias))

        aging = rate if self.aging_pct_decade is None else self.aging_pct_decade
        factors = dict(
            bias=bias_fac,
            temperature=factor(
                self.temperature_curve or [(lo, cold), (25, 1), (hi, hot)], temperature_c
            ),
            age=1 - aging * 0.01 * np.log10(max(1, self.hours)),
            tolerance=1 - float(tol),
        )
        if min(factors.values()) <= 0:
            raise ValueError("Derating outside model range")
        value = self.nominal_f * np.prod(list(factors.values()))
        raw_bias = abs(voltage_v) / self.rated_v if self.rated_v else 0
        return dict(
            effective_f=value,
            factors=factors,
            voltage_v=voltage_v,
            temperature_c=temperature_c,
            outside_rating=raw_bias > 1 or not lo <= temperature_c <= hi,
            srf_hz=1 / (2 * np.pi * np.sqrt(value * self.esl_h)) if self.esl_h else None,
        )


_CAP_SPEC_FIELDS: frozenset[str] = frozenset(f.name for f in fields(CapacitorModelSpec))
_CAP_NON_NULL_DEFAULTS: frozenset[str] = frozenset(
    {
        "dielectric",
        "tolerance",
        "esr_ohm",
        "esl_h",
        "bias_curve",
        "temperature_curve",
        "hours",
    }
)


def normalize_capacitor_model_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a capacitor model mapping into canonical `CapacitorModelSpec` kwargs.

    Accepts unit aliases (`c_nf`/`c_uf`/`c_pf`, `esr_mohm`, `esl_nh`), preserves an
    optional `part` string label, and unpacks nested `part`/`model_spec` dicts written
    by joint-optimization BOM suggestions.
    """
    merged: dict[str, Any] = {}
    nested_part_label: str | None = None
    for nested_key in ("model_spec", "part"):
        nested = raw.get(nested_key)
        if isinstance(nested, Mapping):
            for k, v in nested.items():
                if v is not None:
                    merged[k] = v
            for label_key in ("part", "mpn", "value"):
                cand = nested.get(label_key)
                if isinstance(cand, str) and cand.strip():
                    nested_part_label = cand.strip()
                    break

    for k, v in raw.items():
        if k in ("model_spec", "part") and isinstance(v, Mapping):
            continue
        if v is not None or k not in merged:
            merged[k] = v

    if merged.get("nominal_f") is None:
        if merged.get("c_nf") is not None:
            merged["nominal_f"] = float(merged["c_nf"]) * 1e-9
        elif merged.get("c_uf") is not None:
            merged["nominal_f"] = float(merged["c_uf"]) * 1e-6
        elif merged.get("c_pf") is not None:
            merged["nominal_f"] = float(merged["c_pf"]) * 1e-12
    if merged.get("esr_ohm") is None and merged.get("esr_mohm") is not None:
        merged["esr_ohm"] = float(merged["esr_mohm"]) * 1e-3
    if merged.get("esl_h") is None and merged.get("esl_nh") is not None:
        merged["esl_h"] = float(merged["esl_nh"]) * 1e-9

    raw_part = merged.get("part")
    if isinstance(raw_part, str) and raw_part.strip():
        merged["part"] = raw_part.strip()
    elif nested_part_label:
        merged["part"] = nested_part_label
    elif isinstance(merged.get("mpn"), str) and merged["mpn"].strip():
        merged["part"] = merged["mpn"].strip()
    else:
        merged.pop("part", None)

    out: dict[str, Any] = {}
    for k, v in merged.items():
        if k not in _CAP_SPEC_FIELDS:
            continue
        if v is None and k in _CAP_NON_NULL_DEFAULTS:
            continue
        out[k] = v
    return out


def save_library(path: Path, loads: list[PartLoadModel], capacitors: dict[str, CapacitorModelSpec]):
    data = dict(
        parts=[asdict(x) for x in loads], capacitors={k: asdict(v) for k, v in capacitors.items()}
    )
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def load_library(path: Path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return (
        [PartLoadModel(**x) for x in data.get("parts", [])],
        {k: CapacitorModelSpec.from_dict(v) for k, v in data.get("capacitors", {}).items()},
    )


def estimate_esl_h(pitch_mm, width_mm, height_mm=0.3):
    if min(pitch_mm, width_mm, height_mm) <= 0:
        raise ValueError("Positive package dimensions required")
    return 2e-10 * pitch_mm * (np.log1p(2 * pitch_mm / (width_mm + height_mm)) + 0.5)


def bead_inductance_h(z_ohm, f_hz, dcr_ohm=0):
    if not z_ohm >= dcr_ohm >= 0 or f_hz <= 0:
        raise ValueError("Invalid bead data")
    return np.sqrt(z_ohm**2 - dcr_ohm**2) / (2 * np.pi * f_hz)

"""Portable part libraries. Default MLCC curves are estimates, not vendor limits."""

from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import yaml

from .intent import LoadGroupIntent
from .ota_registry import get_ota_domain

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
    kappa_rated: float = 1
    spice: str | None = None

    def derate(self, voltage_v: float, temperature_c: float = 25) -> dict:
        key = self.dielectric.upper().replace("NP0", "C0G")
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
        if (self.bias_curve or self.kappa_rated != 1) and not self.rated_v:
            raise ValueError("Bias curve requires rated_v")
        bias = abs(voltage_v) / self.rated_v if self.rated_v else 0

        def factor(curve, x):
            a, b = np.asarray(sorted(curve), float).T
            return float(np.interp(x, a, b))

        aging = rate if self.aging_pct_decade is None else self.aging_pct_decade
        factors = dict(
            bias=factor(self.bias_curve or [(0, 1), (1, self.kappa_rated)], bias),
            temperature=factor(
                self.temperature_curve or [(lo, cold), (25, 1), (hi, hot)], temperature_c
            ),
            age=1 - aging * 0.01 * np.log10(max(1, self.hours)),
            tolerance=1 - float(tol),
        )
        if min(factors.values()) <= 0:
            raise ValueError("Derating outside model range")
        value = self.nominal_f * np.prod(list(factors.values()))
        return dict(
            effective_f=value,
            factors=factors,
            voltage_v=voltage_v,
            temperature_c=temperature_c,
            outside_rating=bias > 1 or not lo <= temperature_c <= hi,
            srf_hz=1 / (2 * np.pi * np.sqrt(value * self.esl_h)) if self.esl_h else None,
        )


def save_library(path: Path, loads: list[PartLoadModel], capacitors: dict[str, CapacitorModelSpec]):
    data = dict(
        parts=[asdict(x) for x in loads], capacitors={k: asdict(v) for k, v in capacitors.items()}
    )
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def load_library(path: Path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return (
        [PartLoadModel(**x) for x in data.get("parts", [])],
        {k: CapacitorModelSpec(**v) for k, v in data.get("capacitors", {}).items()},
    )


def estimate_esl_h(pitch_mm, width_mm, height_mm=0.3):
    if min(pitch_mm, width_mm, height_mm) <= 0:
        raise ValueError("Positive package dimensions required")
    return 2e-10 * pitch_mm * (np.log1p(2 * pitch_mm / (width_mm + height_mm)) + 0.5)


def bead_inductance_h(z_ohm, f_hz, dcr_ohm=0):
    if not z_ohm >= dcr_ohm >= 0 or f_hz <= 0:
        raise ValueError("Invalid bead data")
    return np.sqrt(z_ohm**2 - dcr_ohm**2) / (2 * np.pi * f_hz)

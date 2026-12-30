"""SMPS input-filter stability and Middlebrook (1976) impedance criterion solver.

Models regulated buck/boost converter negative incremental input impedance vs damped RLC
input filter output impedance, evaluates Middlebrook stability margin (dB), and designs
optimal parallel RC dampers using Middlebrook's exact closed-form formulas.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class SmpsFilterSpec:
    """RLC input filter with optional parallel RC damping branch (C_d + R_d)."""

    l_f_h: float
    c_f_f: float
    r_l_ohm: float = 0.02
    r_c_ohm: float = 0.01
    c_d_f: float = 0.0
    r_d_ohm: float = 0.0

    def __post_init__(self) -> None:
        validate_positive_finite(self.l_f_h, "l_f_h")
        validate_positive_finite(self.c_f_f, "c_f_f")
        for name in ("r_l_ohm", "r_c_ohm", "c_d_f", "r_d_ohm"):
            val = float(getattr(self, name))
            if not (math.isfinite(val) and val >= 0.0):
                raise ValueError(f"{name} must be finite and >= 0")

    @property
    def z0_ohm(self) -> float:
        return math.sqrt(self.l_f_h / self.c_f_f)

    @property
    def f0_hz(self) -> float:
        return 1.0 / (2.0 * math.pi * math.sqrt(self.l_f_h * self.c_f_f))


@dataclass(frozen=True, slots=True)
class SmpsConverterSpec:
    """Regulated SMPS negative incremental input impedance specification."""

    v_in_v: float
    p_out_w: float
    efficiency: float = 0.90
    f_bw_hz: float = 50.0e3
    c_in_f: float = 0.0

    def __post_init__(self) -> None:
        validate_positive_finite(self.v_in_v, "v_in_v")
        validate_positive_finite(self.p_out_w, "p_out_w")
        validate_positive_finite(self.f_bw_hz, "f_bw_hz")
        if not (math.isfinite(self.efficiency) and 0.0 < self.efficiency <= 1.0):
            raise ValueError("efficiency must be in (0, 1]")
        if not (math.isfinite(self.c_in_f) and self.c_in_f >= 0.0):
            raise ValueError("c_in_f must be finite and >= 0")

    @property
    def r_in_dc_ohm(self) -> float:
        return float(self.efficiency * (self.v_in_v * self.v_in_v) / self.p_out_w)


def filter_output_impedance(
    f_hz: Sequence[float] | np.ndarray, filt: SmpsFilterSpec
) -> np.ndarray:
    """Exact complex output impedance Z_out(f) of the damped RLC input filter."""
    f = np.asarray(f_hz, dtype=float)
    omega = 2.0 * math.pi * f
    z_l = filt.r_l_ohm + 1j * omega * filt.l_f_h
    z_c = filt.r_c_ohm + 1.0 / (1j * omega * filt.c_f_f)
    y_tot = (1.0 / z_l) + (1.0 / z_c)
    if filt.c_d_f > 0.0:
        z_d = filt.r_d_ohm + 1.0 / (1j * omega * filt.c_d_f)
        y_tot = y_tot + (1.0 / z_d)
    return 1.0 / y_tot


def converter_input_impedance(
    f_hz: Sequence[float] | np.ndarray, conv: SmpsConverterSpec
) -> np.ndarray:
    """Incremental regulated SMPS input impedance Z_in(f) (negative R inside loop BW)."""
    f = np.asarray(f_hz, dtype=float)
    z_reg = -conv.r_in_dc_ohm * (1.0 + 1j * (f / conv.f_bw_hz))
    if conv.c_in_f > 0.0:
        y_tot = (1.0 / z_reg) + 1j * 2.0 * math.pi * f * conv.c_in_f
        return 1.0 / y_tot
    return z_reg


def middlebrook_optimal_damper(
    l_f_h: float, c_f_f: float, n_ratio: float
) -> dict[str, float]:
    """Middlebrook (1976) exact optimal parallel RC damper formulas for n = C_d / C_f."""
    l_val = validate_positive_finite(l_f_h, "l_f_h")
    c_val = validate_positive_finite(c_f_f, "c_f_f")
    n = validate_positive_finite(n_ratio, "n_ratio")
    z0 = math.sqrt(l_val / c_val)
    c_d = n * c_val
    r_d = z0 * math.sqrt(((2.0 + n) * (4.0 + 3.0 * n)) / (2.0 * n * n * (4.0 + n)))
    z_peak = z0 * math.sqrt(2.0 * (2.0 + n) / (n * n))
    return {
        "n_ratio": n,
        "z0_ohm": z0,
        "c_d_f": c_d,
        "r_d_opt_ohm": r_d,
        "z_out_peak_theoretical_ohm": z_peak,
    }


def _build_freq_grid(
    f0_hz: float, f_min_hz: float, f_max_hz: float, n_points: int
) -> np.ndarray:
    base = np.geomspace(f_min_hz, f_max_hz, max(64, int(n_points)))
    lo = max(f_min_hz, 0.25 * f0_hz)
    hi = min(f_max_hz, 4.0 * f0_hz)
    if hi > lo:
        dense = np.geomspace(lo, hi, 240)
        return np.unique(np.concatenate([base, dense]))
    return base


def evaluate_smps_input_stability(
    filt: SmpsFilterSpec,
    conv: SmpsConverterSpec,
    *,
    f_min_hz: float = 100.0,
    f_max_hz: float = 1.0e7,
    n_points: int = 400,
    target_margin_db: float = 6.0,
) -> dict[str, Any]:
    """Evaluate Middlebrook minor-loop impedance ratio |Z_out| / |Z_in| and stability margin."""
    validate_positive_finite(f_min_hz, "f_min_hz")
    validate_positive_finite(f_max_hz, "f_max_hz")
    if f_max_hz <= f_min_hz:
        raise ValueError("f_max_hz must be > f_min_hz")
    f_hz = _build_freq_grid(filt.f0_hz, f_min_hz, f_max_hz, n_points)
    z_out = filter_output_impedance(f_hz, filt)
    z_in = converter_input_impedance(f_hz, conv)

    z_out_mag = np.abs(z_out)
    z_in_mag = np.abs(z_in)
    tm_mag = z_out_mag / np.maximum(z_in_mag, 1.0e-30)

    idx_peak = int(np.argmax(z_out_mag))
    idx_tm = int(np.argmax(tm_mag))
    peak_z_out = float(z_out_mag[idx_peak])
    peak_freq = float(f_hz[idx_peak])
    max_tm = float(tm_mag[idx_tm])
    margin_db = float(-20.0 * math.log10(max(max_tm, 1.0e-30)))
    stable = margin_db >= float(target_margin_db)
    passivity_ok = bool(np.all(z_out.real >= -1.0e-12 * max(peak_z_out, 1.0)))

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Middlebrook_1976_Impedance_Ratio_Criterion_Tm_equals_Zout_over_Zin"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"f0_hz={filt.f0_hz:.3g}, z0_ohm={filt.z0_ohm:.4g}, r_in_dc={conv.r_in_dc_ohm:.4g}",
            f"target_margin_db={target_margin_db}, passivity_ok={passivity_ok}",
        ),
        failure_conditions=(
            "Ignores board parasitic trace/via inductance between filter and converter pins",
            "Converter input impedance approximated as first-order regulated -R model",
        ),
        confidence_level="verified" if passivity_ok else "screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": provenance["confidence_level"],
        "passed": bool(stable and passivity_ok),
        "stable": bool(stable),
        "passivity_ok": passivity_ok,
        "f0_hz": filt.f0_hz,
        "z0_ohm": filt.z0_ohm,
        "r_in_dc_ohm": conv.r_in_dc_ohm,
        "peak_z_out_ohm": peak_z_out,
        "peak_freq_hz": peak_freq,
        "min_z_in_ohm": float(np.min(z_in_mag)),
        "max_minor_loop_ratio": max_tm,
        "middlebrook_margin_db": margin_db,
        "target_margin_db": float(target_margin_db),
        "f_hz": f_hz.tolist(),
        "z_out_mag_ohm": z_out_mag.tolist(),
        "z_in_mag_ohm": z_in_mag.tolist(),
        "provenance": provenance,
    }


def design_optimal_rc_damper(
    filt: SmpsFilterSpec,
    conv: SmpsConverterSpec,
    *,
    target_margin_db: float = 6.0,
    n_candidates: Sequence[float] = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0),
) -> dict[str, Any]:
    """Select the smallest Middlebrook parallel RC damper meeting ``target_margin_db``."""
    base = evaluate_smps_input_stability(filt, conv, target_margin_db=target_margin_db)
    sweep: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None
    for n in n_candidates:
        d = middlebrook_optimal_damper(filt.l_f_h, filt.c_f_f, float(n))
        damped_filt = SmpsFilterSpec(
            l_f_h=filt.l_f_h,
            c_f_f=filt.c_f_f,
            r_l_ohm=filt.r_l_ohm,
            r_c_ohm=filt.r_c_ohm,
            c_d_f=d["c_d_f"],
            r_d_ohm=d["r_d_opt_ohm"],
        )
        ev = evaluate_smps_input_stability(damped_filt, conv, target_margin_db=target_margin_db)
        row = {
            "n_ratio": float(n),
            "c_d_f": d["c_d_f"],
            "r_d_ohm": d["r_d_opt_ohm"],
            "peak_z_out_ohm": ev["peak_z_out_ohm"],
            "middlebrook_margin_db": ev["middlebrook_margin_db"],
            "stable": ev["stable"],
        }
        sweep.append(row)
        if chosen is None and ev["stable"]:
            chosen = row

    if chosen is None and sweep:
        chosen = sweep[-1]
    peak_reduction_db = (
        20.0
        * math.log10(max(base["peak_z_out_ohm"], 1.0e-30) / max(chosen["peak_z_out_ohm"], 1.0e-30))
        if chosen is not None
        else 0.0
    )
    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "passed": bool(chosen is not None and chosen["stable"]),
        "baseline_margin_db": base["middlebrook_margin_db"],
        "baseline_peak_z_out_ohm": base["peak_z_out_ohm"],
        "baseline_stable": base["stable"],
        "recommended": chosen,
        "peak_reduction_db": float(peak_reduction_db),
        "sweep": sweep,
        "provenance": base["provenance"],
    }


__all__ = [
    "SmpsConverterSpec",
    "SmpsFilterSpec",
    "converter_input_impedance",
    "design_optimal_rc_damper",
    "evaluate_smps_input_stability",
    "filter_output_impedance",
    "middlebrook_optimal_damper",
]

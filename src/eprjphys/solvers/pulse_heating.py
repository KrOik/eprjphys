"""Dedicated pulse-current transient heating, FR4 Tg, and copper melting screening solver.

Provides two complementary physics regimes without applying steady-state IPC-2152
35 A / 17.5 A / 100 C correlation caps:

1. **Adiabatic Onderdonk bound**: Exact integration of nonlinear copper resistivity
   ``rho(T) = CU_RHO_20C * (1 + CU_ALPHA_20C * (T - 20))`` (5.084x increase from
   25 C to 1084.62 C) for traces, corridor necks, and plated via barrels.
2. **Coupled nonlinear rho(T) copper-substrate transient diffusion solver**:
   Backward Euler implicit thermal diffusion with separate copper and FR4 thermal
   nodes, per-step nonlinear ``rho(T)`` Joule heating updates, and discrete energy
   conservation verification for microsecond-to-second pulses.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.core.stackup_presets import (
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
)
from eprjphys.core.units import (
    CU_ALPHA_20C,
    CU_DENSITY_KG_PER_M3,
    CU_MELTING_TEMP_C,
    CU_RHO_20C,
    CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3,
    FR4_DEFAULT_TG_C,
    FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    mm_to_m,
)
from eprjphys.solvers.analytical import (
    CU_LIQUID_RHO_MELT,
    copper_fusion_action_limits_a2s,
    copper_resistivity,
    copper_sensible_enthalpy_j_per_m3,
    onderdonk_action_integral_a2s,
    onderdonk_final_temp_c,
    onderdonk_melting_current_a,
    onderdonk_time_to_temp_s,
)
from eprjphys.solvers.via_check import via_barrel_area_m2

PulseRegime = Literal["safe", "tg_exceeded", "melt_risk"]
PulseVerdict = Literal["pass", "fail"]
ConductorKind = Literal["trace", "via", "conductor"]

_DEFAULT_CONVECTION_H_W_PER_M2K: float = 10.0
_DEFAULT_BOARD_THICKNESS_M: float = 1.6e-3


def _finite_positive(value: float, name: str) -> float:
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{name} must be finite and positive, got {value!r}.")
    return val


def _finite_non_negative(value: float, name: str) -> float:
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{name} must be finite and non-negative, got {value!r}.")
    return val


def _json_safe_float(value: float | None, ndigits: int = 6) -> float | None:
    if value is None:
        return None
    if not math.isfinite(value):
        return None
    return round(float(value), ndigits)


def classify_pulse_regime(
    peak_temp_c: float,
    *,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
) -> PulseRegime:
    """Classify peak copper temperature into ``safe``, ``tg_exceeded``, or ``melt_risk``."""
    if peak_temp_c >= melt_temp_c:
        return "melt_risk"
    if peak_temp_c >= tg_temp_c:
        return "tg_exceeded"
    return "safe"


def _regime_verdict(
    regime: PulseRegime,
    *,
    peak_temp_c: float,
    ambient_temp_c: float,
    target_rise_c: float | None = None,
) -> PulseVerdict:
    if regime != "safe":
        return "fail"
    if target_rise_c is not None and (peak_temp_c - ambient_temp_c) >= target_rise_c:
        return "fail"
    return "pass"


@dataclass(frozen=True, slots=True)
class PulseWaveform:
    """Pulse current specification: rectangular, piecewise-linear I(t), pulse train, or explicit I^2*t."""

    kind: Literal["rectangular", "pwl", "action_integral", "pulse_train"]
    current_a: float | None = None
    duration_s: float | None = None
    samples: tuple[tuple[float, float], ...] = ()
    action_integral_a2s: float | None = None
    pulse_width_s: float | None = None
    period_s: float | None = None
    n_pulses: int = 1

    @classmethod
    def rectangular(cls, current_a: float, duration_s: float) -> PulseWaveform:
        """Create a rectangular pulse of amplitude ``current_a`` [A] and duration ``duration_s`` [s]."""
        i_a = _finite_positive(current_a, "current_a")
        t_s = _finite_positive(duration_s, "duration_s")
        return cls(
            kind="rectangular",
            current_a=i_a,
            duration_s=t_s,
            action_integral_a2s=i_a * i_a * t_s,
        )

    @classmethod
    def pulse_train(
        cls,
        current_a: float,
        pulse_width_s: float,
        period_s: float | None = None,
        n_pulses: int = 1,
        *,
        duty_cycle: float | None = None,
    ) -> PulseWaveform:
        """Create a repetitive rectangular pulse train with on-time heating and off-time cooling.

        Specify either ``period_s`` or ``duty_cycle`` (in ``(0, 1]``), plus ``n_pulses >= 1``.
        """
        i_a = _finite_positive(current_a, "current_a")
        pw = _finite_positive(pulse_width_s, "pulse_width_s")
        if isinstance(n_pulses, bool) or not isinstance(n_pulses, int) or n_pulses < 1:
            raise ValueError(f"n_pulses must be an integer >= 1, got {n_pulses!r}.")
        if period_s is not None and duty_cycle is not None:
            raise ValueError("Specify either period_s or duty_cycle, not both.")
        if period_s is None and duty_cycle is None:
            raise ValueError("pulse_train requires either period_s or duty_cycle.")
        if duty_cycle is not None:
            dc = float(duty_cycle)
            if not math.isfinite(dc) or dc <= 0.0 or dc > 1.0:
                raise ValueError(f"duty_cycle must be finite in (0, 1], got {duty_cycle!r}.")
            per = pw / dc
        else:
            assert period_s is not None
            per = _finite_positive(period_s, "period_s")
        if pw > per * (1.0 + 1.0e-12):
            raise ValueError(
                f"pulse_width_s ({pw}) must be <= period_s ({per})."
            )
        pw = min(pw, per)
        total_duration_s = float(n_pulses * per)
        total_i2t = float(n_pulses * i_a * i_a * pw)
        return cls(
            kind="pulse_train",
            current_a=i_a,
            duration_s=total_duration_s,
            action_integral_a2s=total_i2t,
            pulse_width_s=pw,
            period_s=per,
            n_pulses=n_pulses,
        )

    @classmethod
    def piecewise_linear(cls, samples: Sequence[tuple[float, float]]) -> PulseWaveform:
        """Create a piecewise-linear current waveform from ``(time_s, current_a)`` pairs."""
        if len(samples) < 2:
            raise ValueError("Piecewise-linear waveform requires at least 2 (time_s, current_a) points.")
        pts: list[tuple[float, float]] = []
        prev_t = -math.inf
        for raw_t, raw_i in samples:
            t_val = float(raw_t)
            i_val = float(raw_i)
            if not math.isfinite(t_val) or not math.isfinite(i_val):
                raise ValueError(f"Waveform sample ({raw_t!r}, {raw_i!r}) must be finite.")
            if t_val <= prev_t:
                raise ValueError("Piecewise-linear waveform times must be strictly increasing.")
            pts.append((t_val, i_val))
            prev_t = t_val
        duration_s = pts[-1][0] - pts[0][0]
        if duration_s <= 0.0:
            raise ValueError("Piecewise-linear waveform duration must be positive.")
        i2t = _pwl_action_integral_a2s(pts)
        peak_i = max(abs(i_val) for _, i_val in pts)
        return cls(
            kind="pwl",
            current_a=peak_i,
            duration_s=duration_s,
            samples=tuple(pts),
            action_integral_a2s=i2t,
        )

    @classmethod
    def from_action_integral(
        cls,
        action_integral_a2s: float,
        *,
        duration_s: float | None = None,
    ) -> PulseWaveform:
        """Create an explicit fuse let-through ``I^2*t`` [A^2*s] pulse specification."""
        i2t = _finite_non_negative(action_integral_a2s, "action_integral_a2s")
        t_s = _finite_positive(duration_s, "duration_s") if duration_s is not None else None
        eq_i = math.sqrt(i2t / t_s) if (t_s is not None and i2t > 0.0) else (0.0 if t_s is not None else None)
        return cls(
            kind="action_integral",
            current_a=eq_i,
            duration_s=t_s,
            action_integral_a2s=i2t,
        )


def _waveform_has_off_time_cooling(waveform: PulseWaveform) -> bool:
    """Return True when *waveform* is a multi-pulse train or PWL waveform with off-time cooling."""
    if waveform.kind == "pulse_train":
        if waveform.n_pulses > 1:
            return True
        return bool(
            waveform.pulse_width_s is not None
            and waveform.period_s is not None
            and waveform.pulse_width_s < waveform.period_s
        )
    if waveform.kind == "pwl" and len(waveform.samples) >= 2:
        peak_i = max(abs(i_val) for _, i_val in waveform.samples)
        if peak_i <= 0.0:
            return False
        thresh = 1.0e-6 * peak_i
        seen_nonzero = False
        for (_, i0), (_, i1) in zip(waveform.samples[:-1], waveform.samples[1:], strict=True):
            if max(abs(i0), abs(i1)) > thresh:
                seen_nonzero = True
            elif seen_nonzero:
                return True
    return False


def _segment_action_integral(dt: float, i0: float, i1: float) -> float:
    """Exact integral of (i0 + (i1 - i0) * u / dt)^2 du over [0, dt]."""
    return (dt / 3.0) * (i0 * i0 + i0 * i1 + i1 * i1)


def _pwl_action_integral_a2s(samples: Sequence[tuple[float, float]]) -> float:
    total = 0.0
    for (t0, i0), (t1, i1) in zip(samples[:-1], samples[1:], strict=True):
        total += _segment_action_integral(t1 - t0, i0, i1)
    return float(total)


def waveform_action_integral_a2s(waveform: PulseWaveform) -> float:
    """Return the exact action integral ``integral(I(t)^2 dt)`` [A^2*s] of *waveform*."""
    if waveform.action_integral_a2s is not None:
        return float(waveform.action_integral_a2s)
    if waveform.kind == "rectangular":
        assert waveform.current_a is not None and waveform.duration_s is not None
        return float(waveform.current_a * waveform.current_a * waveform.duration_s)
    if waveform.kind == "pulse_train":
        assert waveform.current_a is not None and waveform.pulse_width_s is not None
        return float(waveform.n_pulses * waveform.current_a * waveform.current_a * waveform.pulse_width_s)
    if waveform.kind == "pwl":
        return _pwl_action_integral_a2s(waveform.samples)
    raise ValueError(f"Unsupported waveform kind: {waveform.kind!r}")


def waveform_current_at(waveform: PulseWaveform, time_s: float) -> float:
    """Evaluate instantaneous current ``I(t)`` [A] at *time_s* relative to waveform start."""
    if waveform.kind == "rectangular":
        assert waveform.current_a is not None and waveform.duration_s is not None
        if 0.0 <= time_s <= waveform.duration_s:
            return float(waveform.current_a)
        return 0.0
    if waveform.kind == "pulse_train":
        assert (
            waveform.current_a is not None
            and waveform.pulse_width_s is not None
            and waveform.period_s is not None
            and waveform.duration_s is not None
        )
        if time_s < 0.0 or time_s > waveform.duration_s:
            return 0.0
        cycle_idx = int(time_s // waveform.period_s)
        if cycle_idx >= waveform.n_pulses:
            return 0.0
        t_in_cycle = time_s - cycle_idx * waveform.period_s
        if t_in_cycle <= waveform.pulse_width_s:
            return float(waveform.current_a)
        return 0.0
    if waveform.kind == "action_integral":
        if waveform.current_a is None or waveform.duration_s is None:
            raise ValueError("Instantaneous current requires duration_s for action_integral waveforms.")
        if 0.0 <= time_s <= waveform.duration_s:
            return float(waveform.current_a)
        return 0.0
    pts = waveform.samples
    t_abs = pts[0][0] + time_s
    if t_abs <= pts[0][0]:
        return float(pts[0][1])
    if t_abs >= pts[-1][0]:
        return float(pts[-1][1])
    lo = 0
    hi = len(pts) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if pts[mid][0] <= t_abs:
            lo = mid
        else:
            hi = mid
    t0, i0 = pts[lo]
    t1, i1 = pts[hi]
    frac = (t_abs - t0) / (t1 - t0)
    return float(i0 + frac * (i1 - i0))


def _waveform_interval_action(waveform: PulseWaveform, t_start_s: float, t_end_s: float) -> float:
    """Exact ``integral_{t_start}^{t_end} I(t)^2 dt`` on a sub-interval relative to waveform start."""
    dt = t_end_s - t_start_s
    if dt <= 0.0:
        return 0.0
    if waveform.kind in ("rectangular", "action_integral"):
        assert waveform.current_a is not None
        return float(waveform.current_a * waveform.current_a * dt)
    if waveform.kind == "pulse_train":
        assert (
            waveform.current_a is not None
            and waveform.pulse_width_s is not None
            and waveform.period_s is not None
        )
        per = waveform.period_s
        pw = waveform.pulse_width_s
        k_start = max(0, int(math.floor(t_start_s / per)))
        k_end = min(waveform.n_pulses - 1, int(math.floor(t_end_s / per)))
        on_overlap = 0.0
        for k in range(k_start, k_end + 1):
            on_a = k * per
            on_b = on_a + pw
            seg_a = max(t_start_s, on_a)
            seg_b = min(t_end_s, on_b)
            if seg_b > seg_a:
                on_overlap += seg_b - seg_a
        return float(waveform.current_a * waveform.current_a * on_overlap)
    pts = waveform.samples
    t_origin = pts[0][0]
    a_abs = t_origin + t_start_s
    b_abs = t_origin + t_end_s
    total = 0.0
    for (t0, i0), (t1, i1) in zip(pts[:-1], pts[1:], strict=True):
        if t1 <= a_abs or t0 >= b_abs:
            continue
        seg_a = max(t0, a_abs)
        seg_b = min(t1, b_abs)
        if seg_b <= seg_a:
            continue
        inv_len = 1.0 / (t1 - t0)
        ia = i0 + (i1 - i0) * (seg_a - t0) * inv_len
        ib = i0 + (i1 - i0) * (seg_b - t0) * inv_len
        total += _segment_action_integral(seg_b - seg_a, ia, ib)
    return float(total)


def waveform_time_to_action_s(waveform: PulseWaveform, target_action_a2s: float) -> float | None:
    """Find the time [s] from pulse start when cumulative ``integral(I^2 dt)`` reaches *target_action_a2s*.

    For rectangular waveforms, returns ``target_action_a2s / I^2`` (which may exceed
    ``duration_s`` to indicate the constant-current time-to-threshold).
    For piecewise-linear and pulse-train waveforms, returns the exact crossing time within
    the waveform or ``None`` if the waveform never accumulates *target_action_a2s*.
    """
    target = _finite_non_negative(target_action_a2s, "target_action_a2s")
    if target == 0.0:
        return 0.0
    if waveform.kind == "rectangular":
        assert waveform.current_a is not None
        return float(target / (waveform.current_a * waveform.current_a))
    if waveform.kind == "pulse_train":
        assert (
            waveform.current_a is not None
            and waveform.pulse_width_s is not None
            and waveform.period_s is not None
        )
        i_sq = waveform.current_a * waveform.current_a
        i2t_per_pulse = i_sq * waveform.pulse_width_s
        total_i2t = waveform.n_pulses * i2t_per_pulse
        if target > total_i2t:
            return None
        full_pulses = int(target // i2t_per_pulse)
        rem = target - full_pulses * i2t_per_pulse
        if rem <= 1.0e-15 * total_i2t and full_pulses > 0:
            return float((full_pulses - 1) * waveform.period_s + waveform.pulse_width_s)
        return float(full_pulses * waveform.period_s + rem / i_sq)
    if waveform.kind == "action_integral":
        if waveform.current_a is not None and waveform.current_a > 0.0:
            return float(target / (waveform.current_a * waveform.current_a))
        return None
    pts = waveform.samples
    t_origin = pts[0][0]
    acc = 0.0
    for (t0, i0), (t1, i1) in zip(pts[:-1], pts[1:], strict=True):
        seg_dt = t1 - t0
        seg_i2t = _segment_action_integral(seg_dt, i0, i1)
        if acc + seg_i2t >= target:
            rem = target - acc
            if seg_i2t <= 0.0:
                return float(t0 - t_origin)
            lo = 0.0
            hi = seg_dt
            slope = (i1 - i0) / seg_dt
            for _ in range(60):
                mid = 0.5 * (lo + hi)
                i_mid = i0 + slope * mid
                val = _segment_action_integral(mid, i0, i_mid)
                if val < rem:
                    lo = mid
                else:
                    hi = mid
            return float((t0 - t_origin) + 0.5 * (lo + hi))
        acc += seg_i2t
    return None


@dataclass(frozen=True, slots=True)
class AdiabaticPulseResult:
    """Adiabatic Onderdonk pulse-heating screening result."""

    conductor_kind: ConductorKind
    area_m2: float
    action_integral_a2s: float
    ambient_temp_c: float
    peak_temp_c: float
    temp_rise_c: float
    tg_temp_c: float
    melt_temp_c: float
    tg_margin_c: float
    melt_margin_c: float
    tg_action_limit_a2s: float
    melt_action_limit_a2s: float
    tg_action_margin_a2s: float
    melt_action_margin_a2s: float
    time_to_tg_s: float | None
    time_to_melt_s: float | None
    melting_current_a: float | None
    regime: PulseRegime
    verdict: PulseVerdict
    duration_s: float | None = None
    target_rise_c: float | None = None
    melt_onset_action_limit_a2s: float | None = None
    melt_complete_action_limit_a2s: float | None = None
    melt_complete_action_limit_solid_rho_a2s: float | None = None
    melt_complete_action_limit_liquid_rho_a2s: float | None = None
    melt_onset_fusing_current_a: float | None = None
    melt_complete_fusing_current_a: float | None = None
    fusion_plateau_assumptions: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": "adiabatic_onderdonk_nonlinear_rho_t",
            "area_mm2": _json_safe_float(self.area_m2 * 1.0e6, 6),
            "action_integral_a2s": _json_safe_float(self.action_integral_a2s, 6),
            "peak_temp_c": _json_safe_float(self.peak_temp_c, 4),
            "temp_rise_c": _json_safe_float(self.temp_rise_c, 4),
            "overflow": not math.isfinite(self.peak_temp_c),
            "tg_margin_c": _json_safe_float(self.tg_margin_c, 4),
            "melt_margin_c": _json_safe_float(self.melt_margin_c, 4),
            "tg_action_limit_a2s": _json_safe_float(self.tg_action_limit_a2s, 6),
            "melt_action_limit_a2s": _json_safe_float(self.melt_action_limit_a2s, 6),
            "melt_onset_action_limit_a2s": _json_safe_float(self.melt_onset_action_limit_a2s, 6),
            "melt_complete_action_limit_a2s": _json_safe_float(
                self.melt_complete_action_limit_a2s, 6
            ),
            "melt_complete_action_limit_solid_rho_a2s": _json_safe_float(
                self.melt_complete_action_limit_solid_rho_a2s, 6
            ),
            "melt_complete_action_limit_liquid_rho_a2s": _json_safe_float(
                self.melt_complete_action_limit_liquid_rho_a2s, 6
            ),
            "tg_action_margin_a2s": _json_safe_float(self.tg_action_margin_a2s, 6),
            "melt_action_margin_a2s": _json_safe_float(self.melt_action_margin_a2s, 6),
            "time_to_tg_s": _json_safe_float(self.time_to_tg_s, 9),
            "time_to_melt_s": _json_safe_float(self.time_to_melt_s, 9),
            "melting_current_a": _json_safe_float(self.melting_current_a, 4),
            "melt_onset_fusing_current_a": _json_safe_float(self.melt_onset_fusing_current_a, 4),
            "melt_complete_fusing_current_a": _json_safe_float(
                self.melt_complete_fusing_current_a, 4
            ),
            "regime": self.regime,
            "verdict": self.verdict,
        }
        if self.fusion_plateau_assumptions is not None:
            payload["fusion_plateau_assumptions"] = self.fusion_plateau_assumptions
        return payload


@dataclass(frozen=True, slots=True)
class CoupledTransientPulseResult:
    """Coupled nonlinear rho(T) copper-substrate transient diffusion result."""

    conductor_kind: ConductorKind
    model: str
    boundary_assumptions: str
    duration_s: float
    ambient_temp_c: float
    peak_temp_c: float
    temp_rise_c: float
    final_temp_c: float
    tg_temp_c: float
    melt_temp_c: float
    tg_margin_c: float
    melt_margin_c: float
    time_to_tg_s: float | None
    time_to_melt_s: float | None
    regime: PulseRegime
    verdict: PulseVerdict
    n_steps: int
    n_nodes: int
    joule_energy_j_per_m: float
    stored_copper_energy_j_per_m: float
    stored_fr4_energy_j_per_m: float
    convected_energy_j_per_m: float
    energy_balance_rel_error: float
    adiabatic_peak_temp_c: float
    valley_temp_c: float | None = None
    pulse_to_tg: int | None = None
    pulse_to_melt: int | None = None
    peak_temps_per_pulse_c: tuple[float, ...] = ()
    valley_temps_per_pulse_c: tuple[float, ...] = ()
    melt_onset_action_limit_a2s: float | None = None
    melt_complete_action_limit_a2s: float | None = None
    melt_complete_action_limit_solid_rho_a2s: float | None = None
    melt_complete_action_limit_liquid_rho_a2s: float | None = None
    melt_onset_fusing_current_a: float | None = None
    melt_complete_fusing_current_a: float | None = None
    fusion_plateau_assumptions: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "boundary_assumptions": self.boundary_assumptions,
            "duration_s": _json_safe_float(self.duration_s, 9),
            "peak_temp_c": _json_safe_float(self.peak_temp_c, 4),
            "temp_rise_c": _json_safe_float(self.temp_rise_c, 4),
            "final_temp_c": _json_safe_float(self.final_temp_c, 4),
            "tg_margin_c": _json_safe_float(self.tg_margin_c, 4),
            "melt_margin_c": _json_safe_float(self.melt_margin_c, 4),
            "time_to_tg_s": _json_safe_float(self.time_to_tg_s, 9),
            "time_to_melt_s": _json_safe_float(self.time_to_melt_s, 9),
            "regime": self.regime,
            "verdict": self.verdict,
            "n_steps": self.n_steps,
            "n_nodes": self.n_nodes,
            "energy_balance_rel_error": _json_safe_float(self.energy_balance_rel_error, 12),
            "melt_onset_action_limit_a2s": _json_safe_float(self.melt_onset_action_limit_a2s, 6),
            "melt_complete_action_limit_a2s": _json_safe_float(
                self.melt_complete_action_limit_a2s, 6
            ),
            "melt_complete_action_limit_solid_rho_a2s": _json_safe_float(
                self.melt_complete_action_limit_solid_rho_a2s, 6
            ),
            "melt_complete_action_limit_liquid_rho_a2s": _json_safe_float(
                self.melt_complete_action_limit_liquid_rho_a2s, 6
            ),
            "melt_onset_fusing_current_a": _json_safe_float(self.melt_onset_fusing_current_a, 4),
            "melt_complete_fusing_current_a": _json_safe_float(
                self.melt_complete_fusing_current_a, 4
            ),
        }
        if self.valley_temp_c is not None:
            payload["valley_temp_c"] = _json_safe_float(self.valley_temp_c, 4)
        if self.pulse_to_tg is not None:
            payload["pulse_to_tg"] = self.pulse_to_tg
        if self.pulse_to_melt is not None:
            payload["pulse_to_melt"] = self.pulse_to_melt
        if self.fusion_plateau_assumptions is not None:
            payload["fusion_plateau_assumptions"] = self.fusion_plateau_assumptions
        return payload


@dataclass(frozen=True, slots=True)
class PulseScreeningReport:
    """Combined adiabatic + optional coupled transient pulse screening result."""

    conductor_kind: ConductorKind
    waveform_kind: str
    area_m2: float
    action_integral_a2s: float
    ambient_temp_c: float
    tg_temp_c: float
    melt_temp_c: float
    adiabatic: AdiabaticPulseResult
    coupled_transient: CoupledTransientPulseResult | None
    regime: PulseRegime
    verdict: PulseVerdict
    current_a: float | None = None
    duration_s: float | None = None
    width_mm: float | None = None
    copper_um: float | None = None
    internal: bool | None = None
    drill_mm: float | None = None
    plating_um: float | None = None
    neck_hint_mm: list[float] | None = None
    pulse_width_s: float | None = None
    period_s: float | None = None
    n_pulses: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "conductor_kind": self.conductor_kind,
            "waveform_kind": self.waveform_kind,
            "area_mm2": _json_safe_float(self.area_m2 * 1.0e6, 6),
            "action_integral_a2s": _json_safe_float(self.action_integral_a2s, 6),
            "current_a": _json_safe_float(self.current_a, 4),
            "duration_s": _json_safe_float(self.duration_s, 9),
            "ambient_temp_c": _json_safe_float(self.ambient_temp_c, 3),
            "tg_temp_c": _json_safe_float(self.tg_temp_c, 3),
            "melt_temp_c": _json_safe_float(self.melt_temp_c, 3),
            "regime": self.regime,
            "verdict": self.verdict,
            "status": self.verdict,
            "adiabatic": self.adiabatic.to_dict(),
        }
        if self.pulse_width_s is not None:
            payload["pulse_width_s"] = _json_safe_float(self.pulse_width_s, 9)
        if self.period_s is not None:
            payload["period_s"] = _json_safe_float(self.period_s, 9)
        if self.n_pulses is not None and self.n_pulses > 1:
            payload["n_pulses"] = self.n_pulses
        if self.width_mm is not None:
            payload["width_mm"] = _json_safe_float(self.width_mm, 5)
        if self.copper_um is not None:
            payload["copper_um"] = _json_safe_float(self.copper_um, 4)
        if self.internal is not None:
            payload["internal"] = self.internal
        if self.drill_mm is not None:
            payload["drill_mm"] = _json_safe_float(self.drill_mm, 4)
        if self.plating_um is not None:
            payload["plating_um"] = _json_safe_float(self.plating_um, 4)
        if self.neck_hint_mm is not None:
            payload["neck_hint_mm"] = self.neck_hint_mm
        if self.coupled_transient is not None:
            payload["coupled_transient"] = self.coupled_transient.to_dict()
        return payload


def screen_conductor_adiabatic(
    area_m2: float,
    waveform: PulseWaveform,
    *,
    conductor_kind: ConductorKind = "conductor",
    ambient_temp_c: float = 25.0,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
    target_rise_c: float | None = None,
    rho_cp_cu_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> AdiabaticPulseResult:
    """Screen a copper cross-section using the exact adiabatic Onderdonk equation."""
    area = _finite_positive(area_m2, "area_m2")
    if not math.isfinite(ambient_temp_c):
        raise ValueError(f"ambient_temp_c must be finite, got {ambient_temp_c!r}.")
    if not math.isfinite(tg_temp_c) or not math.isfinite(melt_temp_c):
        raise ValueError("tg_temp_c and melt_temp_c must be finite.")
    if melt_temp_c <= ambient_temp_c:
        raise ValueError("melt_temp_c must exceed ambient_temp_c.")
    if target_rise_c is not None:
        target_rise_c = _finite_positive(target_rise_c, "target_rise_c")

    i2t = waveform_action_integral_a2s(waveform)
    peak_temp_c = onderdonk_final_temp_c(
        area,
        i2t,
        temp_initial_c=ambient_temp_c,
        rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
    )
    temp_rise_c = peak_temp_c - ambient_temp_c

    if tg_temp_c > ambient_temp_c:
        tg_i2t_limit = onderdonk_action_integral_a2s(
            area,
            tg_temp_c,
            temp_initial_c=ambient_temp_c,
            rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
        )
    else:
        tg_i2t_limit = 0.0

    melt_i2t_limit = onderdonk_action_integral_a2s(
        area,
        melt_temp_c,
        temp_initial_c=ambient_temp_c,
        rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
    )
    fusion_limits = copper_fusion_action_limits_a2s(
        area,
        temp_initial_c=ambient_temp_c,
        temp_melt_c=melt_temp_c,
    )

    if waveform.kind == "rectangular" and waveform.current_a is not None:
        t_to_tg = (
            onderdonk_time_to_temp_s(
                area,
                waveform.current_a,
                tg_temp_c,
                temp_initial_c=ambient_temp_c,
                rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
            )
            if tg_temp_c > ambient_temp_c
            else 0.0
        )
        t_to_melt = onderdonk_time_to_temp_s(
            area,
            waveform.current_a,
            melt_temp_c,
            temp_initial_c=ambient_temp_c,
            rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
        )
    else:
        t_to_tg = waveform_time_to_action_s(waveform, tg_i2t_limit)
        t_to_melt = waveform_time_to_action_s(waveform, melt_i2t_limit)

    fusing_duration_s: float | None = waveform.duration_s
    if waveform.kind == "pulse_train" and waveform.pulse_width_s is not None:
        fusing_duration_s = waveform.pulse_width_s * waveform.n_pulses

    i_melt = (
        onderdonk_melting_current_a(
            area,
            fusing_duration_s,
            temp_initial_c=ambient_temp_c,
            temp_melt_c=melt_temp_c,
            rho_cp_j_per_m3k=rho_cp_cu_j_per_m3k,
        )
        if fusing_duration_s is not None
        else None
    )
    i_melt_onset = (
        float(math.sqrt(fusion_limits.melt_onset_action_limit_a2s / fusing_duration_s))
        if fusing_duration_s is not None
        else None
    )
    i_melt_complete = (
        float(math.sqrt(fusion_limits.melt_complete_action_limit_a2s / fusing_duration_s))
        if fusing_duration_s is not None
        else None
    )

    regime = classify_pulse_regime(peak_temp_c, tg_temp_c=tg_temp_c, melt_temp_c=melt_temp_c)
    verdict = _regime_verdict(
        regime,
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        target_rise_c=target_rise_c,
    )

    return AdiabaticPulseResult(
        conductor_kind=conductor_kind,
        area_m2=area,
        action_integral_a2s=i2t,
        ambient_temp_c=ambient_temp_c,
        peak_temp_c=peak_temp_c,
        temp_rise_c=temp_rise_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        tg_margin_c=tg_temp_c - peak_temp_c,
        melt_margin_c=melt_temp_c - peak_temp_c,
        tg_action_limit_a2s=tg_i2t_limit,
        melt_action_limit_a2s=melt_i2t_limit,
        tg_action_margin_a2s=tg_i2t_limit - i2t,
        melt_action_margin_a2s=melt_i2t_limit - i2t,
        time_to_tg_s=t_to_tg,
        time_to_melt_s=t_to_melt,
        melting_current_a=i_melt,
        regime=regime,
        verdict=verdict,
        duration_s=waveform.duration_s,
        target_rise_c=target_rise_c,
        melt_onset_action_limit_a2s=fusion_limits.melt_onset_action_limit_a2s,
        melt_complete_action_limit_a2s=fusion_limits.melt_complete_action_limit_a2s,
        melt_complete_action_limit_solid_rho_a2s=fusion_limits.melt_complete_action_limit_solid_rho_a2s,
        melt_complete_action_limit_liquid_rho_a2s=fusion_limits.melt_complete_action_limit_liquid_rho_a2s,
        melt_onset_fusing_current_a=i_melt_onset,
        melt_complete_fusing_current_a=i_melt_complete,
        fusion_plateau_assumptions=fusion_limits.plateau_assumptions,
    )


def _graded_cell_widths(total_length: float, first_cell: float, n_cells: int) -> np.ndarray:
    """Create *n_cells* geometrically graded cell widths summing exactly to *total_length*."""
    if n_cells <= 1:
        return np.array([total_length], dtype=np.float64)
    first = min(first_cell, total_length / n_cells)
    if abs(first * n_cells - total_length) <= 1.0e-12 * total_length:
        return np.full(n_cells, total_length / n_cells, dtype=np.float64)
    # Solve first * (r^n - 1) / (r - 1) = total_length for r > 1 via bisection.
    lo = 1.0 + 1.0e-9
    hi = 4.0
    while first * (hi**n_cells - 1.0) / (hi - 1.0) < total_length:
        hi *= 2.0
    for _ in range(64):
        mid = 0.5 * (lo + hi)
        if first * (mid**n_cells - 1.0) / (mid - 1.0) < total_length:
            lo = mid
        else:
            hi = mid
    r = 0.5 * (lo + hi)
    widths = first * (r ** np.arange(n_cells, dtype=np.float64))
    widths *= total_length / float(widths.sum())
    return widths


def _build_time_grid(
    waveform: PulseWaveform,
    adiabatic_rise_c: float,
    min_steps: int = 80,
    max_steps: int = 400,
) -> np.ndarray:
    """Construct a time grid covering [0, duration_s] including PWL and pulse-train breakpoints."""
    assert waveform.duration_s is not None
    duration_s = waveform.duration_s
    if waveform.kind == "pulse_train":
        assert waveform.pulse_width_s is not None and waveform.period_s is not None
        pw = waveform.pulse_width_s
        per = waveform.period_s
        n_pulses = waveform.n_pulses
        off_s = per - pw
        # Use uniform dt_on across all ON intervals and uniform dt_off across all OFF intervals
        # so LU factorizations cached by dt are reused across every pulse in the train.
        per_pulse_rise = (
            adiabatic_rise_c / max(n_pulses, 1)
            if math.isfinite(adiabatic_rise_c) and adiabatic_rise_c > 0.0
            else 200.0
        )
        steps_on = max(4, min(8, int(math.ceil(per_pulse_rise * CU_ALPHA_20C * 12.0))))
        steps_off = 5 if off_s > 1.0e-12 * per else 0
        dt_on = pw / steps_on
        dt_off = off_s / steps_off if steps_off > 0 else 0.0
        pts: list[float] = [0.0]
        for k in range(n_pulses):
            t0 = k * per
            for j in range(1, steps_on + 1):
                pts.append(t0 + j * dt_on)
            for j in range(1, steps_off + 1):
                pts.append(t0 + pw + j * dt_off)
        return np.asarray(pts, dtype=np.float64)

    # Choose enough steps so nonlinear rho(T) growth per step stays small.
    if math.isfinite(adiabatic_rise_c) and adiabatic_rise_c > 0.0:
        rho_growth_steps = int(math.ceil(adiabatic_rise_c * CU_ALPHA_20C * 40.0))
    else:
        rho_growth_steps = max_steps
    n_steps = max(min_steps, min(max_steps, rho_growth_steps))
    base_times = np.linspace(0.0, duration_s, n_steps + 1, dtype=np.float64)
    if waveform.kind == "pwl" and waveform.samples:
        t0 = waveform.samples[0][0]
        bp = np.array([t - t0 for t, _ in waveform.samples], dtype=np.float64)
        merged = np.unique(np.concatenate((base_times, bp)))
        return merged
    return base_times


def _cu_sensible_enthalpy_vec(
    temps_c: np.ndarray,
    h_ref_j_per_m3: float,
    cv_scale: float = 1.0,
) -> np.ndarray:
    """Vectorized copper sensible volumetric enthalpy relative to *h_ref_j_per_m3* [J/m^3]."""
    # Exact NIST Shomate antiderivative vectorized in NumPy for fast per-step evaluation.
    t_min = float(temps_c.min())
    t_max = float(temps_c.max())
    if t_min >= -50.0 and t_max <= CU_MELTING_TEMP_C:
        ts = (temps_c + 273.15) * 1.0e-3
        ts2 = ts * ts
        h_abs = (CU_DENSITY_KG_PER_M3 / 0.063546 * 1000.0) * (
            17.72891 * ts
            + 14.04935 * ts2
            - (31.25289 / 3.0) * (ts2 * ts)
            + 3.4931075 * (ts2 * ts2)
            - 0.068611 / ts
        )
        return cv_scale * (h_abs - h_ref_j_per_m3)
    t_clamped = np.clip(temps_c, -50.0, CU_MELTING_TEMP_C)
    ts = (t_clamped + 273.15) * 1.0e-3
    ts2 = ts * ts
    h_abs = (CU_DENSITY_KG_PER_M3 / 0.063546 * 1000.0) * (
        17.72891 * ts
        + 14.04935 * ts2
        - (31.25289 / 3.0) * (ts2 * ts)
        + 3.4931075 * (ts2 * ts2)
        - 0.068611 / ts
    )
    if t_max > CU_MELTING_TEMP_C:
        h_abs = np.where(
            temps_c > CU_MELTING_TEMP_C,
            h_abs + (CU_DENSITY_KG_PER_M3 * 523.6551394358277) * (temps_c - CU_MELTING_TEMP_C),
            h_abs,
        )
    if t_min < -50.0:
        h_abs = np.where(
            temps_c < -50.0,
            h_abs + (CU_DENSITY_KG_PER_M3 * 365.4175721469171) * (temps_c + 50.0),
            h_abs,
        )
    return cv_scale * (h_abs - h_ref_j_per_m3)


def _apply_cu_k_defect_flux(
    out_rhs: np.ndarray,
    t_vec: np.ndarray,
    t_cu_eval: np.ndarray,
    cu_edge_fast: Sequence[tuple[int, int, int, int, float, float, float]],
    k_cu_ref: float,
    sign: float = -1.0,
) -> None:
    """Add ``sign * (K(T) - K_ref) @ T`` in-place for copper-bearing edges (zero column sum)."""
    if not cu_edge_fast:
        return
    drop_frac = (385.0 - 330.0) / 385.0
    inv_span = 1.0 / (CU_MELTING_TEMP_C - 25.0)
    k_min = k_cu_ref * (330.0 / 385.0)
    k_max = k_cu_ref * 1.05
    for a, b, pa, pb, r_cu_base, r_other, g_base in cu_edge_fast:
        if pa >= 0 and pb >= 0:
            t_edge = 0.5 * (float(t_cu_eval[pa]) + float(t_cu_eval[pb]))
        elif pa >= 0:
            t_edge = float(t_cu_eval[pa])
        else:
            t_edge = float(t_cu_eval[pb])
        k_eff = k_cu_ref * (1.0 - drop_frac * (t_edge - 25.0) * inv_span)
        if k_eff < k_min:
            k_eff = k_min
        elif k_eff > k_max:
            k_eff = k_max
        g_eff = 1.0 / (r_cu_base * (k_cu_ref / k_eff) + r_other)
        dg = g_eff - g_base
        if dg != 0.0:
            q = sign * dg * (float(t_vec[a]) - float(t_vec[b]))
            out_rhs[a] += q
            out_rhs[b] -= q


def _integrate_nonlinear_backward_euler(
    *,
    cap_vec: np.ndarray,
    k_diff: sparse.csc_matrix,
    k_conv_diag: np.ndarray,
    cu_mask: np.ndarray,
    cu_areas_solved: np.ndarray,
    full_cu_area_m2: float,
    waveform: PulseWaveform,
    ambient_temp_c: float,
    tg_temp_c: float,
    melt_temp_c: float,
    adiabatic_rise_c: float,
    symmetry_multiplier: float,
    min_steps: int = 80,
    initial_temp_vec: np.ndarray | None = None,
    use_temp_dependent_cu: bool = True,
    k_cu_ref_w_per_mk: float = COPPER_THERMAL_K_W_PER_MK,
    cu_edge_specs: Sequence[tuple[int, int, float, float]] = (),
    rho_cp_cu_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> dict[str, Any]:
    """Advance coupled copper-FR4 system with Backward Euler + Picard midpoint rho(T), c_p(T), k(T), and fusion.

    Discrete energy conservation holds to machine precision on every step:
        sum(H_cu^{n+1} - H_cu^n) + sum(C_fr4 * (T^{n+1} - T^n)) + dt * sum(k_conv * (T^{n+1} - T_amb))
            = dt * sum(P_cu(T_mid))
    """
    n_nodes = int(cap_vec.shape[0])
    times = _build_time_grid(waveform, adiabatic_rise_c, min_steps=min_steps)
    n_steps = int(times.shape[0] - 1)

    if initial_temp_vec is not None:
        t_init = np.asarray(initial_temp_vec, dtype=np.float64)
        if t_init.shape != (n_nodes,) or not np.all(np.isfinite(t_init)):
            raise ValueError(
                f"initial_temp_vec must be a finite 1D array of length {n_nodes}."
            )
        t_vec = t_init.copy()
    else:
        t_vec = np.full(n_nodes, ambient_temp_c, dtype=np.float64)

    cu_indices = np.nonzero(cu_mask)[0]
    fr4_mask = ~cu_mask
    n_cu = int(cu_indices.shape[0])
    cu_pos = {int(idx): pos for pos, idx in enumerate(cu_indices)}
    cu_edge_fast: list[tuple[int, int, int, int, float, float, float]] = [
        (
            a,
            b,
            cu_pos.get(a, -1),
            cu_pos.get(b, -1),
            r_cu_base,
            r_other,
            1.0 / (r_cu_base + r_other),
        )
        for a, b, r_cu_base, r_other in cu_edge_specs
        if a in cu_pos or b in cu_pos
    ]

    # Scale NIST Shomate c_p(T) only if a custom constant rho_cp_cu was requested.
    cv_scale = (
        1.0
        if abs(rho_cp_cu_j_per_m3k - CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K)
        <= 1.0e-9 * CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K
        else rho_cp_cu_j_per_m3k / (CU_DENSITY_KG_PER_M3 * 385.08347913704597)
    )
    h_ref_j_per_m3 = float(
        _cu_sensible_enthalpy_vec(np.array([ambient_temp_c], dtype=np.float64), 0.0, 1.0)[0]
    )
    h_cu_melt = (
        cv_scale * copper_sensible_enthalpy_j_per_m3(melt_temp_c, ambient_temp_c)
        if use_temp_dependent_cu
        else rho_cp_cu_j_per_m3k * (melt_temp_c - ambient_temp_c)
    )
    cv_cu_melt = (
        cv_scale
        * (
            copper_sensible_enthalpy_j_per_m3(melt_temp_c + 1.0, melt_temp_c)
        )
        if use_temp_dependent_cu
        else rho_cp_cu_j_per_m3k
    )
    rho_solid_melt = copper_resistivity(melt_temp_c)
    latent_frac = np.zeros(n_cu, dtype=np.float64)
    init_cu_enthalpy = (
        float(
            np.sum(
                cu_areas_solved
                * _cu_sensible_enthalpy_vec(t_vec[cu_indices], h_ref_j_per_m3, cv_scale)
            )
        )
        if use_temp_dependent_cu
        else float(np.sum(cap_vec[cu_indices] * (t_vec[cu_indices] - ambient_temp_c)))
    )
    init_fr4_energy = float(np.sum(cap_vec[fr4_mask] * (t_vec[fr4_mask] - ambient_temp_c)))

    peak_cu_temp = float(np.max(t_vec[cu_indices]))
    time_to_tg_s: float | None = 0.0 if peak_cu_temp >= tg_temp_c else None
    time_to_melt_s: float | None = 0.0 if peak_cu_temp >= melt_temp_c else None

    is_pulse_train = (
        waveform.kind == "pulse_train"
        and waveform.period_s is not None
        and waveform.pulse_width_s is not None
    )
    peak_temps_per_pulse: list[float] = []
    valley_temps_per_pulse: list[float] = []

    inv_area_sq = 1.0 / (full_cu_area_m2 * full_cu_area_m2)
    joule_energy_solved = 0.0
    conv_energy_solved = 0.0

    # Cache LU factorizations by 9-sig-fig dt key so floating-point subtraction drift
    # across repetitive pulses (e.g. t_b - t_a near 0.5 s) still hits the cache.
    lu_cache: dict[str, Any] = {}
    conv_mat = sparse.diags(k_conv_diag, format="csc")
    k_total = (k_diff + conv_mat).tocsc()

    for step_idx in range(n_steps):
        t_a = float(times[step_idx])
        t_b = float(times[step_idx + 1])
        dt = t_b - t_a
        if dt <= 0.0:
            continue

        dt_key = f"{dt:.9g}"
        lu = lu_cache.get(dt_key)
        if lu is None:
            mat = (sparse.diags(cap_vec / dt, format="csc") + k_total).tocsc()
            lu = splu(mat)
            lu_cache[dt_key] = lu

        step_i2t = _waveform_interval_action(waveform, t_a, t_b)
        j_sq_avg = (step_i2t / dt) * inv_area_sq

        base_rhs = (cap_vec / dt) * t_vec + k_conv_diag * ambient_temp_c
        h_cu_prev = (
            _cu_sensible_enthalpy_vec(t_vec[cu_indices], h_ref_j_per_m3, cv_scale)
            if use_temp_dependent_cu
            else rho_cp_cu_j_per_m3k * (t_vec[cu_indices] - ambient_temp_c)
        )

        # Picard iteration with midpoint rho(T), Shomate c_p(T) enthalpy defect, and k(T) defect.
        t_next = t_vec.copy()
        p_cu_step = np.zeros_like(cu_areas_solved)
        high_t = float(np.max(t_vec[cu_indices])) > 350.0 or bool(np.any(latent_frac > 0.0))
        if use_temp_dependent_cu:
            if is_pulse_train:
                max_picard = 16 if high_t else 6
                picard_tol = 1.0e-8 if j_sq_avg == 0.0 else 1.0e-9
            else:
                max_picard = 20 if high_t else 12
                picard_tol = 1.0e-11
        else:
            max_picard = 4
            picard_tol = 1.0e-9
        for _ in range(max_picard):
            t_mid_cu = 0.5 * (t_vec[cu_indices] + t_next[cu_indices])
            if j_sq_avg > 0.0:
                rho_mid = CU_RHO_20C * (1.0 + CU_ALPHA_20C * (t_mid_cu - 20.0))
                if use_temp_dependent_cu and np.any(latent_frac >= 1.0):
                    rho_mid = np.where(latent_frac >= 1.0, CU_LIQUID_RHO_MELT, rho_mid)
                p_cu_step = cu_areas_solved * (rho_mid * j_sq_avg)
            else:
                p_cu_step = np.zeros_like(cu_areas_solved)
            rhs = base_rhs.copy()
            rhs[cu_indices] += p_cu_step
            if use_temp_dependent_cu:
                h_cu_cand = _cu_sensible_enthalpy_vec(
                    t_next[cu_indices], h_ref_j_per_m3, cv_scale
                )
                dh_nl = cu_areas_solved * (h_cu_cand - h_cu_prev) - cap_vec[cu_indices] * (
                    t_next[cu_indices] - t_vec[cu_indices]
                )
                rhs[cu_indices] -= dh_nl / dt
                if cu_edge_fast:
                    _apply_cu_k_defect_flux(
                        rhs, t_next, t_mid_cu, cu_edge_fast, k_cu_ref_w_per_mk, sign=-1.0
                    )
            t_candidate = lu.solve(rhs)
            if float(np.max(np.abs(t_candidate - t_next))) <= picard_tol * max(
                1.0, float(np.max(np.abs(t_candidate)))
            ):
                t_next = t_candidate
                break
            t_next = t_candidate

        # Check for isothermal copper fusion plateau when any copper node reaches melt_temp_c
        # before absorbing CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3.
        in_plateau = (
            use_temp_dependent_cu
            and bool(
                np.any(
                    ((t_next[cu_indices] >= melt_temp_c) & (latent_frac < 1.0))
                    | ((latent_frac > 0.0) & (latent_frac < 1.0))
                )
            )
        )
        conv_energy_step: float
        if in_plateau:
            pin_local = ((t_next[cu_indices] >= melt_temp_c) & (latent_frac < 1.0)) | (
                (latent_frac > 0.0) & (latent_frac < 1.0)
            )
            pin_nodes = cu_indices[pin_local]
            free_mask = np.ones(n_nodes, dtype=bool)
            free_mask[pin_nodes] = False
            free_nodes = np.nonzero(free_mask)[0]

            # Solve non-plateau nodes with plateau copper nodes pinned at melt_temp_c.
            t_next = t_vec.copy()
            t_next[pin_nodes] = melt_temp_c
            mat_full = (sparse.diags(cap_vec / dt, format="csc") + k_total).tocsc()
            mat_ff = mat_full[free_nodes, :][:, free_nodes].tocsc()
            mat_fp = mat_full[free_nodes, :][:, pin_nodes]
            lu_ff = splu(mat_ff)
            t_pin_vec = np.full(pin_nodes.shape[0], melt_temp_c, dtype=np.float64)
            base_rhs_ff = base_rhs[free_nodes] - mat_fp @ t_pin_vec
            free_cu_local = np.nonzero(~pin_local)[0]
            free_node_pos = {int(node_id): idx for idx, node_id in enumerate(free_nodes)}
            free_cu_in_ff = np.array(
                [free_node_pos[int(cu_indices[loc_i])] for loc_i in free_cu_local],
                dtype=np.int64,
            )

            for _ in range(10):
                t_mid_cu = 0.5 * (t_vec[cu_indices] + t_next[cu_indices])
                dk_flux = np.zeros(n_nodes, dtype=np.float64)
                if cu_edge_fast:
                    _apply_cu_k_defect_flux(
                        dk_flux, t_next, t_mid_cu, cu_edge_fast, k_cu_ref_w_per_mk, sign=1.0
                    )
                rhs_ff = base_rhs_ff - dk_flux[free_nodes]
                if free_cu_local.size > 0:
                    h_cu_cand = _cu_sensible_enthalpy_vec(
                        t_next[cu_indices[free_cu_local]], h_ref_j_per_m3, cv_scale
                    )
                    dh_nl_free = cu_areas_solved[free_cu_local] * (
                        h_cu_cand - h_cu_prev[free_cu_local]
                    ) - cap_vec[cu_indices[free_cu_local]] * (
                        t_next[cu_indices[free_cu_local]] - t_vec[cu_indices[free_cu_local]]
                    )
                    rho_free = np.where(
                        latent_frac[free_cu_local] >= 1.0,
                        CU_LIQUID_RHO_MELT,
                        CU_RHO_20C * (1.0 + CU_ALPHA_20C * (t_mid_cu[free_cu_local] - 20.0)),
                    )
                    p_free = cu_areas_solved[free_cu_local] * (rho_free * j_sq_avg)
                    rhs_ff[free_cu_in_ff] += p_free - dh_nl_free / dt
                t_free_cand = lu_ff.solve(rhs_ff)
                if float(np.max(np.abs(t_free_cand - t_next[free_nodes]))) <= 1.0e-10 * max(
                    1.0, float(np.max(np.abs(t_free_cand)))
                ):
                    t_next[free_nodes] = t_free_cand
                    break
                t_next[free_nodes] = t_free_cand

            # Update latent heat fraction and plateau resistivity on pinned copper nodes.
            t_mid_cu = 0.5 * (t_vec[cu_indices] + t_next[cu_indices])
            dk_flux = np.zeros(n_nodes, dtype=np.float64)
            if cu_edge_fast:
                _apply_cu_k_defect_flux(
                    dk_flux, t_next, t_mid_cu, cu_edge_fast, k_cu_ref_w_per_mk, sign=1.0
                )
            q_cond_all = (k_diff @ t_next) + dk_flux
            q_conv_all = k_conv_diag * (t_next - ambient_temp_c)
            conv_energy_step = dt * float(np.sum(q_conv_all))

            latent_next = latent_frac.copy()
            p_cu_step = np.zeros_like(cu_areas_solved)
            for loc_i in range(n_cu):
                node_i = int(cu_indices[loc_i])
                area_i = float(cu_areas_solved[loc_i])
                if not pin_local[loc_i]:
                    rho_i = (
                        CU_LIQUID_RHO_MELT
                        if latent_frac[loc_i] >= 1.0
                        else CU_RHO_20C * (1.0 + CU_ALPHA_20C * (float(t_mid_cu[loc_i]) - 20.0))
                    )
                    p_cu_step[loc_i] = area_i * rho_i * j_sq_avg
                    continue
                q_loss_e = dt * (float(q_cond_all[node_i]) + float(q_conv_all[node_i]))
                de_sens = area_i * (h_cu_melt - float(h_cu_prev[loc_i]))
                cap_lat = area_i * CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3
                f_prev = float(latent_frac[loc_i])
                f_cand = f_prev
                for _ in range(4):
                    f_mid = 0.5 * (f_prev + f_cand)
                    rho_plat = rho_solid_melt + f_mid * (CU_LIQUID_RHO_MELT - rho_solid_melt)
                    p_i = area_i * rho_plat * j_sq_avg
                    de_lat = dt * p_i - q_loss_e - de_sens
                    f_raw = f_prev + de_lat / cap_lat
                    f_cand = min(max(f_raw, 0.0), 1.0)
                f_mid = 0.5 * (f_prev + f_cand)
                rho_plat = rho_solid_melt + f_mid * (CU_LIQUID_RHO_MELT - rho_solid_melt)
                p_cu_step[loc_i] = area_i * rho_plat * j_sq_avg
                de_lat = dt * float(p_cu_step[loc_i]) - q_loss_e - de_sens
                f_raw = f_prev + de_lat / cap_lat
                if f_raw > 1.0:
                    excess_e = (f_raw - 1.0) * cap_lat
                    latent_next[loc_i] = 1.0
                    t_next[node_i] = melt_temp_c + excess_e / (area_i * cv_cu_melt)
                elif f_raw < 0.0:
                    deficit_e = f_raw * cap_lat
                    latent_next[loc_i] = 0.0
                    t_next[node_i] = melt_temp_c + deficit_e / (area_i * cv_cu_melt)
                else:
                    latent_next[loc_i] = f_raw
                    t_next[node_i] = melt_temp_c
            latent_frac = latent_next
        else:
            if not use_temp_dependent_cu:
                # Finalize exact Joule power consistent with the converged t_next.
                t_mid_cu = 0.5 * (t_vec[cu_indices] + t_next[cu_indices])
                rho_mid = CU_RHO_20C * (1.0 + CU_ALPHA_20C * (t_mid_cu - 20.0))
                p_cu_step = cu_areas_solved * (rho_mid * j_sq_avg)
                rhs = base_rhs.copy()
                rhs[cu_indices] += p_cu_step
                t_next = lu.solve(rhs)
            conv_energy_step = dt * float(np.sum(k_conv_diag * (t_next - ambient_temp_c)))

        prev_max_cu = float(np.max(t_vec[cu_indices]))
        curr_max_cu = float(np.max(t_next[cu_indices]))
        if curr_max_cu > peak_cu_temp:
            peak_cu_temp = curr_max_cu

        if time_to_tg_s is None and curr_max_cu >= tg_temp_c:
            denom = curr_max_cu - prev_max_cu
            frac = (tg_temp_c - prev_max_cu) / denom if denom > 0.0 else 1.0
            time_to_tg_s = t_a + max(0.0, min(1.0, frac)) * dt

        if time_to_melt_s is None and curr_max_cu >= melt_temp_c:
            denom = curr_max_cu - prev_max_cu
            frac = (melt_temp_c - prev_max_cu) / denom if denom > 0.0 else 1.0
            time_to_melt_s = t_a + max(0.0, min(1.0, frac)) * dt

        if is_pulse_train:
            assert waveform.period_s is not None and waveform.pulse_width_s is not None
            per = waveform.period_s
            pw = waveform.pulse_width_s
            k_cycle = (
                int(round(t_a / per))
                if abs(t_a - round(t_a / per) * per) < 1.0e-12 * per
                else int(math.floor(t_a / per))
            )
            if k_cycle < waveform.n_pulses:
                t_on_end = k_cycle * per + pw
                t_off_end = (k_cycle + 1) * per
                if abs(t_b - t_on_end) <= 1.0e-9 * max(per, 1.0e-12):
                    peak_temps_per_pulse.append(curr_max_cu)
                if abs(t_b - t_off_end) <= 1.0e-9 * max(per, 1.0e-12):
                    valley_temps_per_pulse.append(curr_max_cu)

        joule_energy_solved += dt * float(np.sum(p_cu_step))
        conv_energy_solved += conv_energy_step
        t_vec = t_next

    if use_temp_dependent_cu:
        final_cu_enthalpy = float(
            np.sum(
                cu_areas_solved
                * (
                    _cu_sensible_enthalpy_vec(t_vec[cu_indices], h_ref_j_per_m3, cv_scale)
                    + latent_frac * CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3
                )
            )
        )
    else:
        final_cu_enthalpy = float(np.sum(cap_vec[cu_indices] * (t_vec[cu_indices] - ambient_temp_c)))

    final_fr4_energy = float(np.sum(cap_vec[fr4_mask] * (t_vec[fr4_mask] - ambient_temp_c)))
    stored_cu = final_cu_enthalpy - init_cu_enthalpy
    stored_fr4 = final_fr4_energy - init_fr4_energy
    final_cu_temp = float(np.max(t_vec[cu_indices]))

    total_accounted = stored_cu + stored_fr4 + conv_energy_solved
    denom_e = max(abs(joule_energy_solved), abs(total_accounted), 1.0e-30)
    energy_rel_err = abs(joule_energy_solved - total_accounted) / denom_e

    pulse_to_tg: int | None = None
    pulse_to_melt: int | None = None
    valley_temp_c: float | None = None
    if is_pulse_train:
        assert waveform.period_s is not None
        if time_to_tg_s is not None:
            pulse_to_tg = min(waveform.n_pulses, int(time_to_tg_s // waveform.period_s) + 1)
        if time_to_melt_s is not None:
            pulse_to_melt = min(waveform.n_pulses, int(time_to_melt_s // waveform.period_s) + 1)
        if valley_temps_per_pulse:
            valley_temp_c = float(valley_temps_per_pulse[-1])

    return {
        "peak_temp_c": peak_cu_temp,
        "final_temp_c": final_cu_temp,
        "valley_temp_c": valley_temp_c,
        "pulse_to_tg": pulse_to_tg,
        "pulse_to_melt": pulse_to_melt,
        "peak_temps_per_pulse_c": tuple(peak_temps_per_pulse),
        "valley_temps_per_pulse_c": tuple(valley_temps_per_pulse),
        "final_temp_vec": t_vec.copy(),
        "time_to_tg_s": time_to_tg_s,
        "time_to_melt_s": time_to_melt_s,
        "n_steps": n_steps,
        "n_nodes": n_nodes,
        "joule_energy_j_per_m": joule_energy_solved * symmetry_multiplier,
        "stored_copper_energy_j_per_m": stored_cu * symmetry_multiplier,
        "stored_fr4_energy_j_per_m": stored_fr4 * symmetry_multiplier,
        "convected_energy_j_per_m": conv_energy_solved * symmetry_multiplier,
        "energy_balance_rel_error": energy_rel_err,
    }


def solve_coupled_trace_transient(
    width_m: float,
    thickness_m: float,
    waveform: PulseWaveform,
    *,
    internal: bool = False,
    ambient_temp_c: float = 25.0,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
    target_rise_c: float | None = None,
    board_thickness_m: float = _DEFAULT_BOARD_THICKNESS_M,
    h_conv_w_per_m2k: float = _DEFAULT_CONVECTION_H_W_PER_M2K,
    k_cu_w_per_mk: float = COPPER_THERMAL_K_W_PER_MK,
    k_fr4_xy_w_per_mk: float = FR4_THERMAL_K_XY_W_PER_MK,
    k_fr4_z_w_per_mk: float = FR4_THERMAL_K_Z_W_PER_MK,
    rho_cp_cu_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> CoupledTransientPulseResult:
    """2D symmetric (y, z) coupled nonlinear rho(T) copper-FR4 transient diffusion solver.

    Models separate copper and FR4 thermal nodes (never lumping FR4 thermal mass into
    copper cells), anisotropic FR4 conduction, natural convection on exposed board faces,
    and per-step nonlinear ``rho(T)`` Joule heating.
    """
    w_m = _finite_positive(width_m, "width_m")
    t_cu = _finite_positive(thickness_m, "thickness_m")
    if waveform.duration_s is None:
        raise ValueError("Coupled transient solver requires a waveform with duration_s.")
    duration_s = waveform.duration_s
    board_h = _finite_positive(board_thickness_m, "board_thickness_m")
    h_conv = _finite_non_negative(h_conv_w_per_m2k, "h_conv_w_per_m2k")

    area_m2 = w_m * t_cu
    adiabatic = screen_conductor_adiabatic(
        area_m2,
        waveform,
        conductor_kind="trace",
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        target_rise_c=target_rise_c,
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
    )

    # Symmetry: lateral y=0 symmetry always (2x); inner traces also have z=0 midplane symmetry (4x).
    symmetry_mult = 4.0 if internal else 2.0
    t_cu_eff = 0.5 * t_cu if internal else t_cu
    h_fr4_eff = 0.5 * board_h if internal else board_h

    alpha_z = k_fr4_z_w_per_mk / rho_cp_fr4_j_per_m3k
    alpha_xy = k_fr4_xy_w_per_mk / rho_cp_fr4_j_per_m3k
    l_diff_z = math.sqrt(alpha_z * duration_s)
    l_diff_xy = math.sqrt(alpha_xy * duration_s)

    ny_cu = 3
    ny_lat = 10
    nz_fr4 = 16

    w_half = 0.5 * w_m
    dy_cu = np.full(ny_cu, w_half / ny_cu, dtype=np.float64)
    lat_extent = min(max(4.5 * l_diff_xy, 2.0 * w_m, 0.5e-3), 15.0e-3)
    dy_first = min(max(0.25 * l_diff_xy, 1.0e-6), w_half / ny_cu, 50.0e-6)
    dy_lat = _graded_cell_widths(lat_extent, dy_first, ny_lat)
    dy_all = np.concatenate((dy_cu, dy_lat))
    ny_tot = int(dy_all.shape[0])

    dz_first = min(max(0.25 * l_diff_z, 0.5e-6), t_cu_eff, 50.0e-6)
    dz_fr4 = _graded_cell_widths(h_fr4_eff, dz_first, nz_fr4)

    # Node indexing:
    # 0 .. ny_cu - 1: copper nodes
    # ny_cu + j * ny_tot + i: FR4 node at vertical row j (0..nz_fr4-1), column i (0..ny_tot-1)
    n_fr4 = nz_fr4 * ny_tot
    n_nodes = ny_cu + n_fr4

    def fr4_idx(j: int, i: int) -> int:
        return ny_cu + j * ny_tot + i

    cap_vec = np.zeros(n_nodes, dtype=np.float64)
    cu_mask = np.zeros(n_nodes, dtype=bool)
    cu_mask[:ny_cu] = True
    cu_areas = dy_cu * t_cu_eff
    cap_vec[:ny_cu] = rho_cp_cu_j_per_m3k * cu_areas

    for j in range(nz_fr4):
        row_start = ny_cu + j * ny_tot
        cap_vec[row_start : row_start + ny_tot] = rho_cp_fr4_j_per_m3k * dy_all * dz_fr4[j]

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n_nodes, dtype=np.float64)

    def add_conductance(a: int, b: int, g: float) -> None:
        if g <= 0.0:
            return
        rows.extend((a, b))
        cols.extend((b, a))
        vals.extend((-g, -g))
        diag[a] += g
        diag[b] += g

    cu_edge_specs: list[tuple[int, int, float, float]] = []

    # Copper-to-copper lateral conduction
    for i in range(ny_cu - 1):
        r_th = (0.5 * dy_cu[i] + 0.5 * dy_cu[i + 1]) / (k_cu_w_per_mk * t_cu_eff)
        add_conductance(i, i + 1, 1.0 / r_th)
        cu_edge_specs.append((i, i + 1, r_th, 0.0))

    # Copper-to-FR4 vertical interface conduction (j = 0, i < ny_cu)
    for i in range(ny_cu):
        r_cu_part = (0.5 * t_cu_eff / k_cu_w_per_mk) / dy_cu[i]
        r_fr4_part = (0.5 * dz_fr4[0] / k_fr4_z_w_per_mk) / dy_cu[i]
        add_conductance(i, fr4_idx(0, i), 1.0 / (r_cu_part + r_fr4_part))
        cu_edge_specs.append((i, fr4_idx(0, i), r_cu_part, r_fr4_part))

    # FR4-to-FR4 lateral conduction
    for j in range(nz_fr4):
        dz_j = dz_fr4[j]
        for i in range(ny_tot - 1):
            r_th = (0.5 * dy_all[i] + 0.5 * dy_all[i + 1]) / (k_fr4_xy_w_per_mk * dz_j)
            add_conductance(fr4_idx(j, i), fr4_idx(j, i + 1), 1.0 / r_th)

    # FR4-to-FR4 vertical conduction
    for j in range(nz_fr4 - 1):
        r_per_m = (0.5 * dz_fr4[j] + 0.5 * dz_fr4[j + 1]) / k_fr4_z_w_per_mk
        for i in range(ny_tot):
            add_conductance(fr4_idx(j, i), fr4_idx(j + 1, i), dy_all[i] / r_per_m)

    idx_d = np.arange(n_nodes, dtype=np.int64)
    k_diff = sparse.coo_matrix(
        (
            np.concatenate((np.asarray(vals, dtype=np.float64), diag)),
            (
                np.concatenate((np.asarray(rows, dtype=np.int64), idx_d)),
                np.concatenate((np.asarray(cols, dtype=np.int64), idx_d)),
            ),
        ),
        shape=(n_nodes, n_nodes),
    ).tocsc()

    k_conv_diag = np.zeros(n_nodes, dtype=np.float64)
    if h_conv > 0.0:
        if not internal:
            # Exposed top surface of outer copper trace and outer FR4 beside trace
            k_conv_diag[:ny_cu] += h_conv * dy_cu
            for i in range(ny_cu, ny_tot):
                k_conv_diag[fr4_idx(0, i)] += h_conv * dy_all[i]
        # Exposed bottom surface of board (for both outer and symmetric inner half-slab)
        for i in range(ny_tot):
            k_conv_diag[fr4_idx(nz_fr4 - 1, i)] += h_conv * dy_all[i]

    sim = _integrate_nonlinear_backward_euler(
        cap_vec=cap_vec,
        k_diff=k_diff,
        k_conv_diag=k_conv_diag,
        cu_mask=cu_mask,
        cu_areas_solved=cu_areas,
        full_cu_area_m2=area_m2,
        waveform=waveform,
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        adiabatic_rise_c=adiabatic.temp_rise_c,
        symmetry_multiplier=symmetry_mult,
        k_cu_ref_w_per_mk=k_cu_w_per_mk,
        cu_edge_specs=cu_edge_specs,
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
    )

    peak_temp_c = float(sim["peak_temp_c"])
    # Physical invariant: coupled copper-substrate diffusion cannot exceed adiabatic upper bound.
    if math.isfinite(adiabatic.peak_temp_c) and peak_temp_c > adiabatic.peak_temp_c:
        # Guard against microscopic numerical roundoff (<1e-6) only; raise if genuinely violated.
        if peak_temp_c > adiabatic.peak_temp_c * (1.0 + 1.0e-5) + 1.0e-6:
            raise RuntimeError(
                f"Coupled peak temperature ({peak_temp_c:.4f} C) exceeded adiabatic bound "
                f"({adiabatic.peak_temp_c:.4f} C)."
            )
        peak_temp_c = adiabatic.peak_temp_c

    regime = classify_pulse_regime(peak_temp_c, tg_temp_c=tg_temp_c, melt_temp_c=melt_temp_c)
    verdict = _regime_verdict(
        regime,
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        target_rise_c=target_rise_c,
    )

    layer_desc = "embedded inner-layer" if internal else "outer-layer"
    assumptions = (
        f"2D cross-section ({layer_desc} copper on FR4, h_board={board_h * 1e3:.2f} mm, "
        f"k_fr4_xy={k_fr4_xy_w_per_mk:.2f}, k_fr4_z={k_fr4_z_w_per_mk:.2f} W/(m*K), "
        f"h_conv={h_conv:.1f} W/(m^2*K), separate Cu/FR4 heat capacities, nonlinear rho(T), "
        "NIST Shomate c_p(T), k_cu(T), and latent heat of fusion plateau); "
        "no axial pad/plane heat sinking credit."
    )

    return CoupledTransientPulseResult(
        conductor_kind="trace",
        model="coupled_2d_cross_section_backward_euler_nonlinear_rho_t",
        boundary_assumptions=assumptions,
        duration_s=duration_s,
        ambient_temp_c=ambient_temp_c,
        peak_temp_c=peak_temp_c,
        temp_rise_c=peak_temp_c - ambient_temp_c,
        final_temp_c=float(sim["final_temp_c"]),
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        tg_margin_c=tg_temp_c - peak_temp_c,
        melt_margin_c=melt_temp_c - peak_temp_c,
        time_to_tg_s=sim["time_to_tg_s"],
        time_to_melt_s=sim["time_to_melt_s"],
        regime=regime,
        verdict=verdict,
        n_steps=int(sim["n_steps"]),
        n_nodes=int(sim["n_nodes"]),
        joule_energy_j_per_m=float(sim["joule_energy_j_per_m"]),
        stored_copper_energy_j_per_m=float(sim["stored_copper_energy_j_per_m"]),
        stored_fr4_energy_j_per_m=float(sim["stored_fr4_energy_j_per_m"]),
        convected_energy_j_per_m=float(sim["convected_energy_j_per_m"]),
        energy_balance_rel_error=float(sim["energy_balance_rel_error"]),
        adiabatic_peak_temp_c=adiabatic.peak_temp_c,
        valley_temp_c=sim["valley_temp_c"],
        pulse_to_tg=sim["pulse_to_tg"],
        pulse_to_melt=sim["pulse_to_melt"],
        peak_temps_per_pulse_c=sim["peak_temps_per_pulse_c"],
        valley_temps_per_pulse_c=sim["valley_temps_per_pulse_c"],
        melt_onset_action_limit_a2s=adiabatic.melt_onset_action_limit_a2s,
        melt_complete_action_limit_a2s=adiabatic.melt_complete_action_limit_a2s,
        melt_complete_action_limit_solid_rho_a2s=adiabatic.melt_complete_action_limit_solid_rho_a2s,
        melt_complete_action_limit_liquid_rho_a2s=adiabatic.melt_complete_action_limit_liquid_rho_a2s,
        melt_onset_fusing_current_a=adiabatic.melt_onset_fusing_current_a,
        melt_complete_fusing_current_a=adiabatic.melt_complete_fusing_current_a,
        fusion_plateau_assumptions=adiabatic.fusion_plateau_assumptions,
    )


def solve_coupled_via_transient(
    drill_diam_m: float,
    plating_thickness_m: float,
    waveform: PulseWaveform,
    *,
    ambient_temp_c: float = 25.0,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
    target_rise_c: float | None = None,
    k_cu_w_per_mk: float = COPPER_THERMAL_K_W_PER_MK,
    k_fr4_xy_w_per_mk: float = FR4_THERMAL_K_XY_W_PER_MK,
    rho_cp_cu_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> CoupledTransientPulseResult:
    """1D axisymmetric cylindrical radial (r) coupled nonlinear rho(T) via-FR4 diffusion solver."""
    drill_m = _finite_positive(drill_diam_m, "drill_diam_m")
    plating_m = _finite_positive(plating_thickness_m, "plating_thickness_m")
    if waveform.duration_s is None:
        raise ValueError("Coupled transient solver requires a waveform with duration_s.")
    duration_s = waveform.duration_s

    area_m2 = via_barrel_area_m2(drill_m, plating_m)
    adiabatic = screen_conductor_adiabatic(
        area_m2,
        waveform,
        conductor_kind="via",
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        target_rise_c=target_rise_c,
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
    )

    r_out = 0.5 * drill_m
    r_in = max(r_out - plating_m, 0.0)
    alpha_xy = k_fr4_xy_w_per_mk / rho_cp_fr4_j_per_m3k
    l_diff_r = math.sqrt(alpha_xy * duration_s)

    n_fr4 = 24
    radial_extent = min(max(5.0 * l_diff_r, 3.0 * drill_m, 0.5e-3), 15.0e-3)
    dr_first = min(max(0.25 * l_diff_r, 0.5e-6), plating_m, 50.0e-6)
    dr_fr4 = _graded_cell_widths(radial_extent, dr_first, n_fr4)

    n_nodes = 1 + n_fr4
    cap_vec = np.zeros(n_nodes, dtype=np.float64)
    cu_mask = np.zeros(n_nodes, dtype=bool)
    cu_mask[0] = True
    cap_vec[0] = rho_cp_cu_j_per_m3k * area_m2

    r_edges = np.empty(n_fr4 + 1, dtype=np.float64)
    r_edges[0] = r_out
    r_edges[1:] = r_out + np.cumsum(dr_fr4)
    r_centers = 0.5 * (r_edges[:-1] + r_edges[1:])
    fr4_areas = math.pi * (r_edges[1:] ** 2 - r_edges[:-1] ** 2)
    cap_vec[1:] = rho_cp_fr4_j_per_m3k * fr4_areas

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n_nodes, dtype=np.float64)

    def add_conductance(a: int, b: int, g: float) -> None:
        if g <= 0.0:
            return
        rows.extend((a, b))
        cols.extend((b, a))
        vals.extend((-g, -g))
        diag[a] += g
        diag[b] += g

    # Cylindrical thermal resistance between copper barrel midpoint and first FR4 annulus midpoint
    r_cu_mid = max(0.5 * (r_in + r_out), 1.0e-9)
    r_cu_half = math.log(r_out / r_cu_mid) / (2.0 * math.pi * k_cu_w_per_mk)
    r_fr4_half = math.log(r_centers[0] / r_out) / (2.0 * math.pi * k_fr4_xy_w_per_mk)
    add_conductance(0, 1, 1.0 / (r_cu_half + r_fr4_half))
    cu_edge_specs = [(0, 1, r_cu_half, r_fr4_half)]

    # FR4 radial annuli conduction
    for j in range(n_fr4 - 1):
        r_th = math.log(r_centers[j + 1] / r_centers[j]) / (2.0 * math.pi * k_fr4_xy_w_per_mk)
        add_conductance(1 + j, 2 + j, 1.0 / r_th)

    idx_d = np.arange(n_nodes, dtype=np.int64)
    k_diff = sparse.coo_matrix(
        (
            np.concatenate((np.asarray(vals, dtype=np.float64), diag)),
            (
                np.concatenate((np.asarray(rows, dtype=np.int64), idx_d)),
                np.concatenate((np.asarray(cols, dtype=np.int64), idx_d)),
            ),
        ),
        shape=(n_nodes, n_nodes),
    ).tocsc()

    k_conv_diag = np.zeros(n_nodes, dtype=np.float64)

    sim = _integrate_nonlinear_backward_euler(
        cap_vec=cap_vec,
        k_diff=k_diff,
        k_conv_diag=k_conv_diag,
        cu_mask=cu_mask,
        cu_areas_solved=np.array([area_m2], dtype=np.float64),
        full_cu_area_m2=area_m2,
        waveform=waveform,
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        adiabatic_rise_c=adiabatic.temp_rise_c,
        symmetry_multiplier=1.0,
        k_cu_ref_w_per_mk=k_cu_w_per_mk,
        cu_edge_specs=cu_edge_specs,
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
    )

    peak_temp_c = float(sim["peak_temp_c"])
    if math.isfinite(adiabatic.peak_temp_c) and peak_temp_c > adiabatic.peak_temp_c:
        if peak_temp_c > adiabatic.peak_temp_c * (1.0 + 1.0e-5) + 1.0e-6:
            raise RuntimeError(
                f"Coupled via peak temperature ({peak_temp_c:.4f} C) exceeded adiabatic bound "
                f"({adiabatic.peak_temp_c:.4f} C)."
            )
        peak_temp_c = adiabatic.peak_temp_c

    regime = classify_pulse_regime(peak_temp_c, tg_temp_c=tg_temp_c, melt_temp_c=melt_temp_c)
    verdict = _regime_verdict(
        regime,
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        target_rise_c=target_rise_c,
    )

    assumptions = (
        f"1D axisymmetric radial via barrel in FR4 (drill={drill_m * 1e3:.3f} mm, "
        f"plating={plating_m * 1e6:.1f} um, k_fr4_xy={k_fr4_xy_w_per_mk:.2f} W/(m*K), "
        "adiabatic bore, separate Cu/FR4 heat capacities, nonlinear rho(T), "
        "NIST Shomate c_p(T), k_cu(T), and latent heat of fusion plateau); "
        "no axial pad/plane heat sinking credit."
    )

    return CoupledTransientPulseResult(
        conductor_kind="via",
        model="coupled_1d_radial_via_backward_euler_nonlinear_rho_t",
        boundary_assumptions=assumptions,
        duration_s=duration_s,
        ambient_temp_c=ambient_temp_c,
        peak_temp_c=peak_temp_c,
        temp_rise_c=peak_temp_c - ambient_temp_c,
        final_temp_c=float(sim["final_temp_c"]),
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        tg_margin_c=tg_temp_c - peak_temp_c,
        melt_margin_c=melt_temp_c - peak_temp_c,
        time_to_tg_s=sim["time_to_tg_s"],
        time_to_melt_s=sim["time_to_melt_s"],
        regime=regime,
        verdict=verdict,
        n_steps=int(sim["n_steps"]),
        n_nodes=int(sim["n_nodes"]),
        joule_energy_j_per_m=float(sim["joule_energy_j_per_m"]),
        stored_copper_energy_j_per_m=float(sim["stored_copper_energy_j_per_m"]),
        stored_fr4_energy_j_per_m=float(sim["stored_fr4_energy_j_per_m"]),
        convected_energy_j_per_m=float(sim["convected_energy_j_per_m"]),
        energy_balance_rel_error=float(sim["energy_balance_rel_error"]),
        adiabatic_peak_temp_c=adiabatic.peak_temp_c,
        valley_temp_c=sim["valley_temp_c"],
        pulse_to_tg=sim["pulse_to_tg"],
        pulse_to_melt=sim["pulse_to_melt"],
        peak_temps_per_pulse_c=sim["peak_temps_per_pulse_c"],
        valley_temps_per_pulse_c=sim["valley_temps_per_pulse_c"],
        melt_onset_action_limit_a2s=adiabatic.melt_onset_action_limit_a2s,
        melt_complete_action_limit_a2s=adiabatic.melt_complete_action_limit_a2s,
        melt_complete_action_limit_solid_rho_a2s=adiabatic.melt_complete_action_limit_solid_rho_a2s,
        melt_complete_action_limit_liquid_rho_a2s=adiabatic.melt_complete_action_limit_liquid_rho_a2s,
        melt_onset_fusing_current_a=adiabatic.melt_onset_fusing_current_a,
        melt_complete_fusing_current_a=adiabatic.melt_complete_fusing_current_a,
        fusion_plateau_assumptions=adiabatic.fusion_plateau_assumptions,
    )


def screen_trace_pulse(
    width_mm: float,
    copper_um: float,
    waveform: PulseWaveform,
    *,
    internal: bool = False,
    ambient_temp_c: float = 25.0,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
    target_rise_c: float | None = None,
    include_coupled: bool = True,
    board_thickness_m: float = _DEFAULT_BOARD_THICKNESS_M,
    neck_hint_mm: list[float] | None = None,
) -> PulseScreeningReport:
    """Screen a PCB trace or corridor neck for pulse heating, FR4 Tg, and copper melting."""
    w_mm = _finite_positive(width_mm, "width_mm")
    t_um = _finite_positive(copper_um, "copper_um")
    w_m = mm_to_m(w_mm)
    t_m = t_um * 1.0e-6
    area_m2 = w_m * t_m

    adiabatic = screen_conductor_adiabatic(
        area_m2,
        waveform,
        conductor_kind="trace",
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        target_rise_c=target_rise_c,
    )

    coupled: CoupledTransientPulseResult | None = None
    if include_coupled and waveform.duration_s is not None:
        coupled = solve_coupled_trace_transient(
            w_m,
            t_m,
            waveform,
            internal=internal,
            ambient_temp_c=ambient_temp_c,
            tg_temp_c=tg_temp_c,
            melt_temp_c=melt_temp_c,
            target_rise_c=target_rise_c,
            board_thickness_m=board_thickness_m,
        )

    use_coupled_verdict = coupled is not None and _waveform_has_off_time_cooling(waveform)
    top_regime = coupled.regime if use_coupled_verdict and coupled is not None else adiabatic.regime
    top_verdict = coupled.verdict if use_coupled_verdict and coupled is not None else adiabatic.verdict

    return PulseScreeningReport(
        conductor_kind="trace",
        waveform_kind=waveform.kind,
        area_m2=area_m2,
        action_integral_a2s=adiabatic.action_integral_a2s,
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        adiabatic=adiabatic,
        coupled_transient=coupled,
        regime=top_regime,
        verdict=top_verdict,
        current_a=waveform.current_a,
        duration_s=waveform.duration_s,
        width_mm=w_mm,
        copper_um=t_um,
        internal=internal,
        neck_hint_mm=neck_hint_mm,
        pulse_width_s=waveform.pulse_width_s,
        period_s=waveform.period_s,
        n_pulses=waveform.n_pulses if waveform.kind == "pulse_train" else None,
    )


def screen_via_pulse(
    drill_mm: float,
    plating_um: float,
    waveform: PulseWaveform,
    *,
    ambient_temp_c: float = 25.0,
    tg_temp_c: float = FR4_DEFAULT_TG_C,
    melt_temp_c: float = CU_MELTING_TEMP_C,
    target_rise_c: float | None = None,
    include_coupled: bool = True,
) -> PulseScreeningReport:
    """Screen a plated via barrel for pulse heating, FR4 Tg, and copper melting."""
    d_mm = _finite_positive(drill_mm, "drill_mm")
    p_um = _finite_positive(plating_um, "plating_um")
    d_m = mm_to_m(d_mm)
    p_m = p_um * 1.0e-6
    area_m2 = via_barrel_area_m2(d_m, p_m)

    adiabatic = screen_conductor_adiabatic(
        area_m2,
        waveform,
        conductor_kind="via",
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        target_rise_c=target_rise_c,
    )

    coupled: CoupledTransientPulseResult | None = None
    if include_coupled and waveform.duration_s is not None:
        coupled = solve_coupled_via_transient(
            d_m,
            p_m,
            waveform,
            ambient_temp_c=ambient_temp_c,
            tg_temp_c=tg_temp_c,
            melt_temp_c=melt_temp_c,
            target_rise_c=target_rise_c,
        )

    use_coupled_verdict = coupled is not None and _waveform_has_off_time_cooling(waveform)
    top_regime = coupled.regime if use_coupled_verdict and coupled is not None else adiabatic.regime
    top_verdict = coupled.verdict if use_coupled_verdict and coupled is not None else adiabatic.verdict

    return PulseScreeningReport(
        conductor_kind="via",
        waveform_kind=waveform.kind,
        area_m2=area_m2,
        action_integral_a2s=adiabatic.action_integral_a2s,
        ambient_temp_c=ambient_temp_c,
        tg_temp_c=tg_temp_c,
        melt_temp_c=melt_temp_c,
        adiabatic=adiabatic,
        coupled_transient=coupled,
        regime=top_regime,
        verdict=top_verdict,
        current_a=waveform.current_a,
        duration_s=waveform.duration_s,
        drill_mm=d_mm,
        plating_um=p_um,
        pulse_width_s=waveform.pulse_width_s,
        period_s=waveform.period_s,
        n_pulses=waveform.n_pulses if waveform.kind == "pulse_train" else None,
    )


__all__ = [
    "AdiabaticPulseResult",
    "ConductorKind",
    "CoupledTransientPulseResult",
    "PulseRegime",
    "PulseScreeningReport",
    "PulseVerdict",
    "PulseWaveform",
    "classify_pulse_regime",
    "copper_resistivity",
    "screen_conductor_adiabatic",
    "screen_trace_pulse",
    "screen_via_pulse",
    "solve_coupled_trace_transient",
    "solve_coupled_via_transient",
    "waveform_action_integral_a2s",
    "waveform_current_at",
    "waveform_time_to_action_s",
]

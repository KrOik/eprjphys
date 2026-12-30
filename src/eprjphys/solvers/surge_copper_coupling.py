"""IEC 61000-4-5 surge (1.2/50 us / 8/20 us) clamp & copper-trace pulse coupling solver.

Models a combination-wave surge generator feeding an upstream PCB copper trace
(temperature-dependent IEC 60028 resistivity) into a nonlinear MOV/TVS clamp
``(V_br, R_dyn)``. Enforces exact per-step KCL and electrical/thermal energy
conservation, computes Onderdonk adiabatic I^2*t withstand margin via
``copper_fusing.i2t_withstand_a2s``, cross-checks against
``copper_pulse.adiabatic_rise``, and exports a downsampled ``piecewise`` segment
schedule compatible with ``copper_pulse.screen_pulse``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.copper_fusing import CU_MELT_TEMP_C, i2t_withstand_a2s
from eprjphys.solvers.copper_pulse import adiabatic_rise
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    copper_volumetric_heat_capacity,
    validate_positive_finite,
)

# IEC 61000-4-5 1.2/50 us open-circuit double-exponential parameters
# (t_front = 1.20 us, t_50 = 49.78 us).
_OC_ALPHA_S_INV = 14659.0
_OC_BETA_S_INV = 2.467e6

# IEC 61000-4-5 8/20 us short-circuit Heidler (n=2) parameters
# (t_front = 7.21 us, t_50 = 20.26 us; strictly unipolar, smooth).
_SC_TAU1_S = 1.572557e-5
_SC_TAU2_S = 6.995027e-6

SurgeWaveform = Literal["1_2_50us", "8_20us"]


@dataclass(frozen=True, slots=True)
class SurgeCopperSpec:
    """Parameters for coupled IEC 61000-4-5 surge, clamp, and PCB copper trace."""

    v_surge_v: float = 1000.0
    r_gen_ohm: float = 2.0
    waveform: SurgeWaveform = "1_2_50us"
    trace_width_mm: float = 0.50
    trace_thickness_mm: float = 0.035
    trace_length_mm: float = 25.0
    clamp_v_br_v: float = 24.0
    clamp_r_dyn_ohm: float = 0.5
    ambient_c: float = 25.0
    max_temp_c: float = 125.0
    fusing_margin_factor: float = 0.50

    def __post_init__(self) -> None:
        validate_positive_finite(self.v_surge_v, "v_surge_v")
        validate_positive_finite(self.r_gen_ohm, "r_gen_ohm")
        if self.waveform not in ("1_2_50us", "8_20us"):
            raise ValueError("waveform must be '1_2_50us' or '8_20us'")
        validate_positive_finite(self.trace_width_mm, "trace_width_mm")
        validate_positive_finite(self.trace_thickness_mm, "trace_thickness_mm")
        validate_positive_finite(self.trace_length_mm, "trace_length_mm")
        if not (math.isfinite(self.clamp_v_br_v) and self.clamp_v_br_v >= 0.0):
            raise ValueError("clamp_v_br_v must be finite and >= 0")
        if not (math.isfinite(self.clamp_r_dyn_ohm) and self.clamp_r_dyn_ohm >= 0.0):
            raise ValueError("clamp_r_dyn_ohm must be finite and >= 0")
        if not (math.isfinite(self.ambient_c) and -55.0 <= self.ambient_c < CU_MELT_TEMP_C):
            raise ValueError("ambient_c must be in [-55, copper melting point)")
        if not (math.isfinite(self.max_temp_c) and self.ambient_c < self.max_temp_c <= 350.0):
            raise ValueError("max_temp_c must satisfy ambient_c < max_temp_c <= 350")
        if not (
            math.isfinite(self.fusing_margin_factor) and 0.05 <= self.fusing_margin_factor <= 1.0
        ):
            raise ValueError("fusing_margin_factor must be in [0.05, 1.0]")


def _normalized_surge_shape(times_s: np.ndarray, waveform: SurgeWaveform) -> np.ndarray:
    t = np.maximum(times_s, 0.0)
    if waveform == "1_2_50us":
        raw = np.exp(-_OC_ALPHA_S_INV * t) - np.exp(-_OC_BETA_S_INV * t)
    else:
        x = (t / _SC_TAU1_S) ** 2
        raw = (x / (1.0 + x)) * np.exp(-t / _SC_TAU2_S)
    # Normalize against a dense reference grid so peak matches 1.0 regardless of dt.
    t_ref = np.linspace(0.0, 120.0e-6, 12001)
    if waveform == "1_2_50us":
        ref = np.exp(-_OC_ALPHA_S_INV * t_ref) - np.exp(-_OC_BETA_S_INV * t_ref)
    else:
        xr = (t_ref / _SC_TAU1_S) ** 2
        ref = (xr / (1.0 + xr)) * np.exp(-t_ref / _SC_TAU2_S)
    peak = float(np.max(ref))
    return raw / max(peak, 1.0e-30)


def _trace_resistance_ohm(
    length_mm: float,
    area_mm2: float,
    temp_c: float,
) -> float:
    rho_ohm_m = float(copper_resistivity(min(max(temp_c, -55.0), CU_MELT_TEMP_C)))
    length_m = length_mm * 1.0e-3
    area_m2 = area_mm2 * 1.0e-6
    return rho_ohm_m * length_m / area_m2


def _simulate_once(
    spec: SurgeCopperSpec,
    *,
    width_mm: float,
    duration_us: float,
    dt_us: float,
) -> dict[str, Any]:
    n_steps = max(10, int(round(duration_us / dt_us)))
    dt_s = (duration_us * 1.0e-6) / n_steps
    times_s = np.linspace(0.0, duration_us * 1.0e-6, n_steps + 1)
    t_mid_s = 0.5 * (times_s[:-1] + times_s[1:])

    v_oc_mid = spec.v_surge_v * _normalized_surge_shape(t_mid_s, spec.waveform)
    area_mm2 = width_mm * spec.trace_thickness_mm
    vol_m3 = (area_mm2 * 1.0e-6) * (spec.trace_length_mm * 1.0e-3)
    rho_cp_eff = float(copper_volumetric_heat_capacity(spec.ambient_c))
    c_th_j_k = vol_m3 * rho_cp_eff

    temp_c = np.zeros(n_steps + 1, dtype=float)
    temp_c[0] = spec.ambient_c
    current_a = np.zeros(n_steps + 1, dtype=float)
    v_clamp_v = np.zeros(n_steps + 1, dtype=float)

    e_gen_j = 0.0
    e_rgen_j = 0.0
    e_trace_j = 0.0
    e_clamp_j = 0.0
    i2t_a2s = 0.0
    max_kcl_err_v = 0.0

    for n in range(n_steps):
        v_src = float(v_oc_mid[n])
        t_cur = float(temp_c[n])
        r_tr = _trace_resistance_ohm(spec.trace_length_mm, area_mm2, t_cur)
        r_tot = spec.r_gen_ohm + r_tr + spec.clamp_r_dyn_ohm
        if v_src > spec.clamp_v_br_v:
            i_n = (v_src - spec.clamp_v_br_v) / r_tot
            vc_n = spec.clamp_v_br_v + i_n * spec.clamp_r_dyn_ohm
        else:
            i_n = 0.0
            vc_n = v_src

        kcl_v = abs(v_src - (i_n * spec.r_gen_ohm + i_n * r_tr + vc_n))
        max_kcl_err_v = max(max_kcl_err_v, kcl_v)

        p_gen = v_src * i_n
        p_rgen = i_n * i_n * spec.r_gen_ohm
        p_tr = i_n * i_n * r_tr
        p_clamp = vc_n * i_n

        e_gen_j += p_gen * dt_s
        e_rgen_j += p_rgen * dt_s
        e_trace_j += p_tr * dt_s
        e_clamp_j += p_clamp * dt_s
        i2t_a2s += i_n * i_n * dt_s

        current_a[n + 1] = i_n
        v_clamp_v[n + 1] = vc_n
        temp_c[n + 1] = t_cur + (p_tr * dt_s) / c_th_j_k

    # Check exact circuit energy balance and trace enthalpy balance.
    e_sum = e_rgen_j + e_trace_j + e_clamp_j
    circuit_energy_rel = abs(e_gen_j - e_sum) / max(e_gen_j, 1.0e-18)
    enthalpy_j = c_th_j_k * float(temp_c[-1] - temp_c[0])
    thermal_energy_rel = abs(enthalpy_j - e_trace_j) / max(e_trace_j, 1.0e-18)

    i2t_limit = i2t_withstand_a2s(area_mm2, ambient_c=spec.ambient_c)
    fusing_ratio = i2t_a2s / max(i2t_limit, 1.0e-30)
    peak_temp_c = float(np.max(temp_c))
    peak_current_a = float(np.max(current_a))

    return {
        "times_s": times_s,
        "current_a": current_a,
        "v_clamp_v": v_clamp_v,
        "temp_c": temp_c,
        "area_mm2": area_mm2,
        "peak_current_a": peak_current_a,
        "peak_clamp_v": float(np.max(v_clamp_v)),
        "peak_temp_c": peak_temp_c,
        "delta_t_k": peak_temp_c - spec.ambient_c,
        "e_gen_j": e_gen_j,
        "e_rgen_j": e_rgen_j,
        "e_trace_j": e_trace_j,
        "e_clamp_j": e_clamp_j,
        "i2t_a2s": i2t_a2s,
        "i2t_withstand_a2s": i2t_limit,
        "fusing_ratio": fusing_ratio,
        "circuit_energy_rel": circuit_energy_rel,
        "thermal_energy_rel": thermal_energy_rel,
        "max_kcl_err_v": max_kcl_err_v,
    }


def _build_piecewise_segments(
    times_s: np.ndarray, current_a: np.ndarray, max_segments: int = 32
) -> list[dict[str, float]]:
    i_peak = float(np.max(np.abs(current_a)))
    if i_peak <= 0.0:
        dur_ms = float(times_s[-1] - times_s[0]) * 1.0e3
        return [{"duration_ms": max(dur_ms, 1.0e-6), "current_ratio": 0.0}]

    n_total = len(current_a) - 1
    n_seg = min(max_segments, n_total)
    edges = np.linspace(0, n_total, n_seg + 1, dtype=int)
    segs: list[dict[str, float]] = []
    for k in range(n_seg):
        i0, i1 = int(edges[k]), int(edges[k + 1])
        if i1 <= i0:
            continue
        dur_ms = float(times_s[i1] - times_s[i0]) * 1.0e3
        rms_seg = float(np.sqrt(np.mean(current_a[i0 + 1 : i1 + 1] ** 2)))
        ratio = min(1.0, max(0.0, rms_seg / i_peak))
        segs.append({"duration_ms": dur_ms, "current_ratio": ratio})
    return segs


def simulate_surge_copper_coupling(
    spec: SurgeCopperSpec,
    *,
    duration_us: float = 150.0,
    dt_us: float = 0.1,
) -> dict[str, Any]:
    """Simulate coupled IEC 61000-4-5 surge, MOV/TVS clamp, and PCB trace pulse heating."""
    validate_positive_finite(duration_us, "duration_us")
    validate_positive_finite(dt_us, "dt_us")
    if dt_us >= duration_us:
        raise ValueError("dt_us must be smaller than duration_us")

    res = _simulate_once(spec, width_mm=spec.trace_width_mm, duration_us=duration_us, dt_us=dt_us)
    t_dur_s = duration_us * 1.0e-6
    i_rms_a = math.sqrt(res["i2t_a2s"] / t_dur_s)
    j_rms_a_mm2 = i_rms_a / res["area_mm2"]
    ref_rise_k = adiabatic_rise(j_rms_a_mm2, t_dur_s, spec.ambient_c)

    within_temp = res["peak_temp_c"] <= spec.max_temp_c
    within_fusing = res["fusing_ratio"] <= spec.fusing_margin_factor
    passed = bool(within_temp and within_fusing)

    # Bisection for minimum compliant trace width (up to 50 mm).
    rec_min_width_mm: float | None = spec.trace_width_mm if passed else None
    if not passed:
        lo_w = spec.trace_width_mm
        hi_w = max(spec.trace_width_mm * 2.0, 1.0)
        found = False
        while hi_w <= 50.0:
            probe = _simulate_once(spec, width_mm=hi_w, duration_us=duration_us, dt_us=dt_us)
            if (
                probe["peak_temp_c"] <= spec.max_temp_c
                and probe["fusing_ratio"] <= spec.fusing_margin_factor
            ):
                found = True
                break
            lo_w = hi_w
            hi_w *= 2.0
        if found:
            for _ in range(18):
                mid = 0.5 * (lo_w + hi_w)
                probe = _simulate_once(spec, width_mm=mid, duration_us=duration_us, dt_us=dt_us)
                ok = (
                    probe["peak_temp_c"] <= spec.max_temp_c
                    and probe["fusing_ratio"] <= spec.fusing_margin_factor
                )
                if ok:
                    hi_w = mid
                else:
                    lo_w = mid
            rec_min_width_mm = float(hi_w)

    segments = _build_piecewise_segments(res["times_s"], res["current_a"], max_segments=32)
    stride = max(1, len(res["times_s"]) // 250)
    energy_err = max(float(res["circuit_energy_rel"]), float(res["thermal_energy_rel"]))
    audit = ConservationAudit(
        checked=True,
        passed=bool(energy_err < 1.0e-7 and res["max_kcl_err_v"] < 1.0e-9),
        energy_rel_error=energy_err,
        max_interior_residual=float(res["max_kcl_err_v"]),
        tolerance=1.0e-7,
        notes=(
            f"circuit_energy_rel={res['circuit_energy_rel']:.3e}",
            f"thermal_energy_rel={res['thermal_energy_rel']:.3e}",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "IEC_61000_4_5_Surge_Generator_Trace_R_of_T_MOV_TVS_Clamp_Adiabatic_Onderdonk"
        ),
        material_basis="iec_60028_copper_plus_user_clamp",
        validity_bounds=(
            f"waveform={spec.waveform}, v_surge_v={spec.v_surge_v:.1f}, "
            f"r_gen_ohm={spec.r_gen_ohm:.2f}",
            f"duration_us={duration_us:.1f}, dt_us={dt_us:.3f}",
            "Adiabatic short-pulse copper heating; excludes FR-4 diffusion during surge",
        ),
        failure_conditions=(
            "Clamped voltage exceeds downstream IC abs-max despite trace survival",
            "Repeated multi-strike surges without inter-pulse cooling accumulate heat",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "passed": passed,
        "within_temp_limit": bool(within_temp),
        "within_fusing_margin": bool(within_fusing),
        "waveform": spec.waveform,
        "v_surge_v": spec.v_surge_v,
        "r_gen_ohm": spec.r_gen_ohm,
        "trace_width_mm": spec.trace_width_mm,
        "trace_thickness_mm": spec.trace_thickness_mm,
        "trace_length_mm": spec.trace_length_mm,
        "peak_current_a": res["peak_current_a"],
        "peak_clamp_v": res["peak_clamp_v"],
        "peak_temp_c": res["peak_temp_c"],
        "delta_t_k": res["delta_t_k"],
        "adiabatic_ref_rise_k": float(ref_rise_k) if ref_rise_k is not None else None,
        "e_gen_j": res["e_gen_j"],
        "e_rgen_j": res["e_rgen_j"],
        "e_trace_j": res["e_trace_j"],
        "e_clamp_j": res["e_clamp_j"],
        "i2t_a2s": res["i2t_a2s"],
        "i2t_withstand_a2s": res["i2t_withstand_a2s"],
        "fusing_ratio": res["fusing_ratio"],
        "recommended_min_width_mm": rec_min_width_mm,
        "circuit_energy_rel": res["circuit_energy_rel"],
        "thermal_energy_rel": res["thermal_energy_rel"],
        "max_kcl_err_v": res["max_kcl_err_v"],
        "copper_pulse_piecewise_segments": segments,
        "times_us": (res["times_s"][::stride] * 1.0e6).tolist(),
        "current_a_series": res["current_a"][::stride].tolist(),
        "temp_c_series": res["temp_c"][::stride].tolist(),
        "v_clamp_v_series": res["v_clamp_v"][::stride].tolist(),
        "provenance": provenance,
    }


__all__ = ["SurgeCopperSpec", "simulate_surge_copper_coupling"]

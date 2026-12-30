"""High-speed SerDes equalization (Tx FFE, Rx CTLE, Rx DFE) and PDA eye-margin solver.

Uses the ``+jwt`` convention of ``eprjphys.solvers.si_line_rlgc`` and exact discrete-time
circular-padded rectangular UI pulse convolution (zero Gibbs ripple on flat channels).
Supports Peak Distortion Analysis (PDA) worst-case NRZ eye height, joint FFE/CTLE/DFE
optimization, and thermal-corner equalization margin erosion analysis.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite
from eprjphys.solvers.si_line_rlgc import LineSpec, line_abcd, scattering


@dataclass(frozen=True, slots=True)
class CtleSpec:
    """Continuous-Time Linear Equalizer (1-zero, 2-pole) transfer specification."""

    dc_gain_db: float = 0.0
    f_zero_hz: float = 2.0e9
    f_pole1_hz: float = 4.0e9
    f_pole2_hz: float = 12.0e9

    def __post_init__(self) -> None:
        if not math.isfinite(self.dc_gain_db):
            raise ValueError("dc_gain_db must be finite")
        validate_positive_finite(self.f_zero_hz, "f_zero_hz")
        validate_positive_finite(self.f_pole1_hz, "f_pole1_hz")
        validate_positive_finite(self.f_pole2_hz, "f_pole2_hz")


@dataclass(frozen=True, slots=True)
class FfeSpec:
    """3-tap Tx Feed-Forward Equalizer with normalized peak-swing constraint."""

    c_pre: float = 0.0
    c_main: float = 1.0
    c_post: float = 0.0

    def __post_init__(self) -> None:
        if not all(math.isfinite(x) for x in (self.c_pre, self.c_main, self.c_post)):
            raise ValueError("FFE taps must be finite")
        if self.c_main <= 0.0:
            raise ValueError("c_main must be > 0")
        if abs(self.c_pre) + abs(self.c_main) + abs(self.c_post) > 1.0 + 1.0e-12:
            raise ValueError("Sum of |FFE taps| must be <= 1.0 (peak swing constraint)")


@dataclass(frozen=True, slots=True)
class DfeSpec:
    """Decision-Feedback Equalizer post-cursor tap count and amplitude clamp limits (V)."""

    n_taps: int = 1
    tap_limits_v: tuple[float, ...] = (0.15,)

    def __post_init__(self) -> None:
        if type(self.n_taps) is not int or self.n_taps < 0:
            raise ValueError("n_taps must be an int >= 0")
        if self.n_taps > 0:
            if not self.tap_limits_v:
                raise ValueError("tap_limits_v must be non-empty when n_taps > 0")
            for lim in self.tap_limits_v:
                validate_positive_finite(lim, "tap_limit_v")

    def limit_for_tap(self, idx_zero_based: int) -> float:
        if idx_zero_based < len(self.tap_limits_v):
            return float(self.tap_limits_v[idx_zero_based])
        return float(self.tap_limits_v[-1])


def ctle_transfer(f_hz: Sequence[float] | np.ndarray, spec: CtleSpec) -> np.ndarray:
    """Evaluate exact complex CTLE transfer function H(j*2*pi*f)."""
    f = np.asarray(f_hz, dtype=float)
    g0 = 10.0 ** (float(spec.dc_gain_db) / 20.0)
    num = 1.0 + 1j * (f / float(spec.f_zero_hz))
    den = (1.0 + 1j * (f / float(spec.f_pole1_hz))) * (1.0 + 1j * (f / float(spec.f_pole2_hz)))
    return g0 * (num / den)


def ctle_peaking_db(spec: CtleSpec, *, f_max_hz: float | None = None) -> float:
    """Compute effective peaking gain (max dB minus DC gain dB)."""
    hi = max(spec.f_pole2_hz * 5.0, f_max_hz or 0.0, spec.f_zero_hz * 10.0)
    f = np.geomspace(min(spec.f_zero_hz, spec.f_pole1_hz) * 1.0e-3, hi, 512)
    mag_db = 20.0 * np.log10(np.maximum(np.abs(ctle_transfer(f, spec)), 1.0e-30))
    return float(np.max(mag_db) - spec.dc_gain_db)


def ffe_transfer(
    f_hz: Sequence[float] | np.ndarray,
    spec: FfeSpec,
    bit_rate_hz: float,
) -> np.ndarray:
    """Evaluate exact 3-tap discrete-time Tx FFE transfer function under +jwt convention."""
    br = validate_positive_finite(bit_rate_hz, "bit_rate_hz")
    f = np.asarray(f_hz, dtype=float)
    t_ui = 1.0 / br
    w_tb = 2.0 * math.pi * f * t_ui
    return (
        float(spec.c_pre) * np.exp(1j * w_tb)
        + float(spec.c_main)
        + float(spec.c_post) * np.exp(-1j * w_tb)
    )


def _interpolate_channel(
    f_src: np.ndarray, h_src: np.ndarray, f_grid: np.ndarray
) -> np.ndarray:
    """Interpolate complex H(f) onto uniform non-negative FFT grid with cosine taper."""
    order = np.argsort(f_src)
    fs = f_src[order]
    hs = h_src[order]
    re = np.interp(f_grid, fs, hs.real, left=hs.real[0], right=hs.real[-1])
    im = np.interp(f_grid, fs, hs.imag, left=hs.imag[0], right=hs.imag[-1])
    out = re + 1j * im
    f_hi = float(fs[-1])
    if f_grid[-1] > f_hi and f_hi > 0.0:
        # Smooth cosine taper to zero past measured/simulated bandwidth only when non-flat.
        flat_like = bool(np.allclose(hs, hs[0], rtol=1.0e-9, atol=1.0e-12))
        if not flat_like:
            above = f_grid > f_hi
            span = max(float(f_grid[-1]) - f_hi, f_hi * 0.25)
            u = np.clip((f_grid[above] - f_hi) / span, 0.0, 1.0)
            taper = 0.5 * (1.0 + np.cos(math.pi * u))
            out[above] *= taper
    return out


def compute_pulse_response(
    f_hz: Sequence[float] | np.ndarray,
    h_total: Sequence[complex] | np.ndarray,
    *,
    bit_rate_hz: float,
    v_swing_v: float = 1.0,
    samples_per_ui: int = 16,
    n_ui: int = 64,
    n_pre_ui: int = 4,
    n_post_ui: int = 16,
) -> dict[str, Any]:
    """Compute exact symbol-spaced single-bit pulse response via padded discrete FFT."""
    br = validate_positive_finite(bit_rate_hz, "bit_rate_hz")
    swing = validate_positive_finite(v_swing_v, "v_swing_v")
    if type(samples_per_ui) is not int or samples_per_ui < 4:
        raise ValueError("samples_per_ui must be an int >= 4")
    if type(n_ui) is not int or n_ui < (n_pre_ui + n_post_ui + 8):
        raise ValueError("n_ui must exceed n_pre_ui + n_post_ui + 8")

    f_arr = np.asarray(f_hz, dtype=float)
    h_arr = np.asarray(h_total, dtype=complex)
    if f_arr.ndim != 1 or h_arr.shape != f_arr.shape or f_arr.size < 2:
        raise ValueError("f_hz and h_total must be matching 1D arrays with >= 2 points")

    n_fft = n_ui * samples_per_ui
    t_ui = 1.0 / br
    dt = t_ui / samples_per_ui
    f_grid = np.fft.rfftfreq(n_fft, d=dt)
    h_grid = _interpolate_channel(f_arr, h_arr, f_grid)

    # Exact rectangular UI pulse placed away from boundaries to avoid wrap-around.
    pulse_in = np.zeros(n_fft, dtype=float)
    start_idx = (n_ui // 4) * samples_per_ui
    pulse_in[start_idx : start_idx + samples_per_ui] = swing
    p_rx = np.fft.irfft(np.fft.rfft(pulse_in) * h_grid, n=n_fft)

    # Center on the plateau peak (handles exact flat-top pulses symmetrically).
    abs_p = np.abs(p_rx)
    peak_val = float(np.max(abs_p))
    if peak_val > 0.0:
        near_peak = np.flatnonzero(abs_p >= (1.0 - 1.0e-9) * peak_val)
        k0 = int(near_peak[len(near_peak) // 2])
    else:
        k0 = start_idx + samples_per_ui // 2

    offsets = list(range(-n_pre_ui, n_post_ui + 1))
    cursors = np.array(
        [float(p_rx[(k0 + m * samples_per_ui) % n_fft]) for m in offsets],
        dtype=float,
    )
    return {
        "offsets_ui": offsets,
        "cursors_v": cursors,
        "main_cursor_idx": n_pre_ui,
        "main_cursor_v": float(cursors[n_pre_ui]),
        "time_s": (np.arange(n_fft, dtype=float) - k0) * dt,
        "waveform_v": p_rx,
        "bit_rate_hz": br,
        "dt_s": dt,
    }


def _apply_dfe_and_pda(
    cursors_v: np.ndarray,
    main_idx: int,
    *,
    v_swing_v: float,
    dfe: DfeSpec | None,
) -> dict[str, Any]:
    res = cursors_v.copy()
    dfe_taps: list[float] = []
    dfe_saturated: list[bool] = []
    if dfe is not None and dfe.n_taps > 0:
        for k in range(1, dfe.n_taps + 1):
            idx = main_idx + k
            if idx >= res.size:
                break
            raw_tap = float(res[idx])
            lim = dfe.limit_for_tap(k - 1)
            clamped = max(-lim, min(lim, raw_tap))
            sat = abs(raw_tap) > lim + 1.0e-12
            res[idx] = raw_tap - clamped
            dfe_taps.append(clamped)
            dfe_saturated.append(sat)

    main_v = float(res[main_idx])
    pre_isi = float(np.sum(np.abs(res[:main_idx])))
    post_isi = float(np.sum(np.abs(res[main_idx + 1 :])))
    total_isi = pre_isi + post_isi
    pda_margin_v = main_v - total_isi
    eye_open_v = max(0.0, pda_margin_v)
    return {
        "main_cursor_v": main_v,
        "pre_cursor_isi_v": pre_isi,
        "post_cursor_isi_v": post_isi,
        "residual_isi_v": total_isi,
        "pda_margin_v": pda_margin_v,
        "eye_open_v": eye_open_v,
        "eye_opening_ratio": float(eye_open_v / max(v_swing_v, 1.0e-30)),
        "dfe_taps_v": dfe_taps,
        "dfe_saturated": dfe_saturated,
        "residual_cursors_v": [float(x) for x in res],
    }


def evaluate_equalized_channel(
    f_hz: Sequence[float] | np.ndarray,
    h_channel: Sequence[complex] | np.ndarray,
    *,
    bit_rate_hz: float,
    v_swing_v: float = 1.0,
    ffe: FfeSpec | None = None,
    ctle: CtleSpec | None = None,
    dfe: DfeSpec | None = None,
    n_pre_ui: int = 4,
    n_post_ui: int = 16,
    samples_per_ui: int = 16,
    n_ui: int = 64,
) -> dict[str, Any]:
    """Evaluate raw and FFE/CTLE/DFE-equalized NRZ worst-case PDA eye height."""
    f_arr = np.asarray(f_hz, dtype=float)
    h_raw = np.asarray(h_channel, dtype=complex)
    h_eq = h_raw.copy()
    if ffe is not None:
        h_eq = h_eq * ffe_transfer(f_arr, ffe, bit_rate_hz)
    if ctle is not None:
        h_eq = h_eq * ctle_transfer(f_arr, ctle)

    pulse_raw = compute_pulse_response(
        f_arr,
        h_raw,
        bit_rate_hz=bit_rate_hz,
        v_swing_v=v_swing_v,
        samples_per_ui=samples_per_ui,
        n_ui=n_ui,
        n_pre_ui=n_pre_ui,
        n_post_ui=n_post_ui,
    )
    pulse_eq = compute_pulse_response(
        f_arr,
        h_eq,
        bit_rate_hz=bit_rate_hz,
        v_swing_v=v_swing_v,
        samples_per_ui=samples_per_ui,
        n_ui=n_ui,
        n_pre_ui=n_pre_ui,
        n_post_ui=n_post_ui,
    )
    raw_metrics = _apply_dfe_and_pda(
        pulse_raw["cursors_v"], pulse_raw["main_cursor_idx"], v_swing_v=v_swing_v, dfe=None
    )
    eq_metrics = _apply_dfe_and_pda(
        pulse_eq["cursors_v"], pulse_eq["main_cursor_idx"], v_swing_v=v_swing_v, dfe=dfe
    )

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="LTI_Pulse_Response_FFT_plus_PDA_WorstCase_NRZ_Eye",
        material_basis="user_override",
        validity_bounds=(
            f"bit_rate_gbps={bit_rate_hz * 1e-9:.3g}, samples_per_ui={samples_per_ui}",
            "Worst-case Peak Distortion Analysis (PDA) assumes linear time-invariant channel",
        ),
        failure_conditions=(
            "Nonlinear driver saturation or DFE error propagation under burst errors",
            "Severe bandwidth truncation causing Gibbs ringing on un-tapered spectrum",
        ),
        confidence_level="verified",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "passed": bool(eq_metrics["eye_open_v"] > 0.0),
        "bit_rate_hz": float(bit_rate_hz),
        "v_swing_v": float(v_swing_v),
        "raw": raw_metrics,
        "equalized": eq_metrics,
        "eye_gain_v": float(eq_metrics["eye_open_v"] - raw_metrics["eye_open_v"]),
        "pda_margin_gain_v": float(eq_metrics["pda_margin_v"] - raw_metrics["pda_margin_v"]),
        "offsets_ui": pulse_eq["offsets_ui"],
        "raw_cursors_v": [float(x) for x in pulse_raw["cursors_v"]],
        "eq_cursors_v": [float(x) for x in pulse_eq["cursors_v"]],
        "ffe": (
            {"c_pre": ffe.c_pre, "c_main": ffe.c_main, "c_post": ffe.c_post}
            if ffe is not None
            else None
        ),
        "ctle": (
            {
                "dc_gain_db": ctle.dc_gain_db,
                "f_zero_hz": ctle.f_zero_hz,
                "f_pole1_hz": ctle.f_pole1_hz,
                "f_pole2_hz": ctle.f_pole2_hz,
                "peaking_db": ctle_peaking_db(ctle),
            }
            if ctle is not None
            else None
        ),
        "provenance": provenance,
    }


def _make_peaking_ctle(peak_db: float, f_nyq_hz: float) -> CtleSpec:
    p_db = max(0.0, float(peak_db))
    f_p1 = float(f_nyq_hz)
    f_p2 = 2.0 * f_p1
    f_z = f_p1 / (10.0 ** (p_db / 20.0))
    return CtleSpec(dc_gain_db=-p_db, f_zero_hz=f_z, f_pole1_hz=f_p1, f_pole2_hz=f_p2)


def optimize_channel_equalization(
    f_hz: Sequence[float] | np.ndarray,
    h_channel: Sequence[complex] | np.ndarray,
    *,
    bit_rate_hz: float,
    v_swing_v: float = 1.0,
    ctle_peaking_db_grid: Sequence[float] = (0.0, 3.0, 6.0, 9.0),
    ffe_pre_grid: Sequence[float] = (0.0, -0.05, -0.10),
    ffe_post_grid: Sequence[float] = (0.0, -0.10, -0.20, -0.30),
    dfe: DfeSpec | None = None,
    n_pre_ui: int = 4,
    n_post_ui: int = 16,
) -> dict[str, Any]:
    """Grid-search Tx FFE + Rx CTLE + DFE settings maximizing worst-case PDA eye margin."""
    f_nyq = 0.5 * validate_positive_finite(bit_rate_hz, "bit_rate_hz")
    baseline = evaluate_equalized_channel(
        f_hz,
        h_channel,
        bit_rate_hz=bit_rate_hz,
        v_swing_v=v_swing_v,
        n_pre_ui=n_pre_ui,
        n_post_ui=n_post_ui,
    )
    candidates: list[tuple[float, dict[str, Any], FfeSpec, CtleSpec | None]] = []
    for peak_db in ctle_peaking_db_grid:
        ctle = None if peak_db <= 0.0 else _make_peaking_ctle(peak_db, f_nyq)
        for c_pre in ffe_pre_grid:
            for c_post in ffe_post_grid:
                c_main = 1.0 - abs(float(c_pre)) - abs(float(c_post))
                if c_main <= 0.1:
                    continue
                ffe = FfeSpec(c_pre=float(c_pre), c_main=c_main, c_post=float(c_post))
                ev = evaluate_equalized_channel(
                    f_hz,
                    h_channel,
                    bit_rate_hz=bit_rate_hz,
                    v_swing_v=v_swing_v,
                    ffe=ffe,
                    ctle=ctle,
                    dfe=dfe,
                    n_pre_ui=n_pre_ui,
                    n_post_ui=n_post_ui,
                )
                margin = float(ev["equalized"]["pda_margin_v"])
                candidates.append(
                    (
                        margin,
                        {
                            "ctle_peaking_db": float(peak_db),
                            "ffe_pre": float(c_pre),
                            "ffe_main": c_main,
                            "ffe_post": float(c_post),
                            "pda_margin_v": margin,
                            "eye_open_v": float(ev["equalized"]["eye_open_v"]),
                            "main_cursor_v": float(ev["equalized"]["main_cursor_v"]),
                            "residual_isi_v": float(ev["equalized"]["residual_isi_v"]),
                        },
                        ffe,
                        ctle,
                    )
                )

    if not candidates:
        raise ValueError("No valid FFE/CTLE candidate combinations")
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_row, best_ffe, best_ctle = candidates[0]
    best_eval = evaluate_equalized_channel(
        f_hz,
        h_channel,
        bit_rate_hz=bit_rate_hz,
        v_swing_v=v_swing_v,
        ffe=best_ffe,
        ctle=best_ctle,
        dfe=dfe,
        n_pre_ui=n_pre_ui,
        n_post_ui=n_post_ui,
    )
    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "passed": bool(best_eval["equalized"]["eye_open_v"] > 0.0),
        "bit_rate_hz": float(bit_rate_hz),
        "baseline_eye_open_v": float(baseline["raw"]["eye_open_v"]),
        "baseline_pda_margin_v": float(baseline["raw"]["pda_margin_v"]),
        "best_eye_open_v": float(best_eval["equalized"]["eye_open_v"]),
        "best_pda_margin_v": float(best_eval["equalized"]["pda_margin_v"]),
        "eye_gain_v": float(
            best_eval["equalized"]["eye_open_v"] - baseline["raw"]["eye_open_v"]
        ),
        "pda_margin_gain_v": float(
            best_eval["equalized"]["pda_margin_v"] - baseline["raw"]["pda_margin_v"]
        ),
        "best": best_row,
        "best_evaluation": best_eval,
        "top_candidates": [row for _, row, _, _ in candidates[:8]],
        "provenance": best_eval["provenance"],
    }


def evaluate_thermal_equalization_corners(
    line_spec: LineSpec,
    *,
    bit_rate_hz: float,
    temps_c: Sequence[float] = (25.0, 85.0, 105.0),
    tan_delta_slope_per_k: float = 0.0015,
    v_swing_v: float = 1.0,
    dfe: DfeSpec | None = None,
    n_freq: int = 256,
) -> dict[str, Any]:
    """Evaluate fixed-EQ (cold-tuned) vs re-tuned EQ eye margin across temperature corners."""
    br = validate_positive_finite(bit_rate_hz, "bit_rate_hz")
    if not temps_c:
        raise ValueError("temps_c must be non-empty")
    ordered_temps = [float(t) for t in temps_c]
    f_hz = np.linspace(0.0, 2.5 * br, max(64, int(n_freq)))

    def _s21_for_temp(tc: float) -> np.ndarray:
        td = max(0.0, min(0.12, line_spec.tan_delta * (1.0 + tan_delta_slope_per_k * (tc - 25.0))))
        spec_t = replace(line_spec, temp_c=tc, tan_delta=td)
        s_mat = scattering(line_abcd(f_hz, spec_t), ref=spec_t.z0_ohm)
        return s_mat[:, 1, 0]

    cold_t = min(ordered_temps)
    cold_s21 = _s21_for_temp(cold_t)
    cold_opt = optimize_channel_equalization(
        f_hz, cold_s21, bit_rate_hz=br, v_swing_v=v_swing_v, dfe=dfe
    )
    f_nyq = 0.5 * br
    cold_best = cold_opt["best"]
    fixed_ffe = FfeSpec(
        c_pre=cold_best["ffe_pre"], c_main=cold_best["ffe_main"], c_post=cold_best["ffe_post"]
    )
    fixed_ctle = (
        None
        if cold_best["ctle_peaking_db"] <= 0.0
        else _make_peaking_ctle(cold_best["ctle_peaking_db"], f_nyq)
    )

    corners: list[dict[str, Any]] = []
    for tc in ordered_temps:
        s21_t = _s21_for_temp(tc)
        ev_fixed = evaluate_equalized_channel(
            f_hz,
            s21_t,
            bit_rate_hz=br,
            v_swing_v=v_swing_v,
            ffe=fixed_ffe,
            ctle=fixed_ctle,
            dfe=dfe,
        )
        opt_t = optimize_channel_equalization(
            f_hz, s21_t, bit_rate_hz=br, v_swing_v=v_swing_v, dfe=dfe
        )
        corners.append(
            {
                "temp_c": tc,
                "raw_pda_margin_v": float(ev_fixed["raw"]["pda_margin_v"]),
                "raw_eye_open_v": float(ev_fixed["raw"]["eye_open_v"]),
                "fixed_eq_pda_margin_v": float(ev_fixed["equalized"]["pda_margin_v"]),
                "fixed_eq_eye_open_v": float(ev_fixed["equalized"]["eye_open_v"]),
                "retuned_eq_pda_margin_v": float(opt_t["best_pda_margin_v"]),
                "retuned_eq_eye_open_v": float(opt_t["best_eye_open_v"]),
                "retuned_best": opt_t["best"],
            }
        )

    cold_margin = corners[0]["fixed_eq_pda_margin_v"]
    hot_margin = corners[-1]["fixed_eq_pda_margin_v"]
    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "passed": all(c["fixed_eq_eye_open_v"] > 0.0 for c in corners),
        "bit_rate_hz": br,
        "length_mm": float(line_spec.length_mm),
        "cold_anchor_temp_c": cold_t,
        "fixed_eq_margin_erosion_v": float(cold_margin - hot_margin),
        "corners": corners,
        "provenance": cold_opt["provenance"],
    }


__all__ = [
    "CtleSpec",
    "DfeSpec",
    "FfeSpec",
    "compute_pulse_response",
    "ctle_peaking_db",
    "ctle_transfer",
    "evaluate_equalized_channel",
    "evaluate_thermal_equalization_corners",
    "ffe_transfer",
    "optimize_channel_equalization",
]

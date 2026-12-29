"""Band-limited periodic ground bounce from complex transfer impedance."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from eprjphys.solvers.gnd_return import NoiseAggressorSpec, NoiseVictimSpec

_MAX_HARMONICS = 8192


class BounceSpectrum:
    """Uniform harmonic samples of all victim responses for one independent excitation."""

    def __init__(self, frequencies_hz, z_ohm, source: NoiseAggressorSpec):
        f = np.asarray(frequencies_hz, float)
        z = np.asarray(z_ohm, complex)
        if (
            len(f) < 2
            or z.shape[0] != len(f)
            or not np.isfinite(f).all()
            or not np.isfinite(z).all()
            or f[0] < 0
            or np.any(np.diff(f) <= 0)
        ):
            raise ValueError(
                "Expected finite complex transfer data on an increasing frequency grid."
            )
        self.source = source
        self.f0 = float(source.fundamental_hz)
        self.reason = ""
        if source.waveform not in ("trapezoid", "single_tone"):
            self.reason = "unit_ac_probe"
            return
        if not math.isfinite(self.f0) or self.f0 <= 0:
            raise ValueError("Switching frequency must be positive and finite.")
        self.dc = f[0] == 0 and source.waveform == "trapezoid"
        self.duty = min(0.95, max(0.05, float(source.duty_cycle)))
        self.period_ns = 1e9 / self.f0
        if not f[0] <= self.f0 <= f[-1]:
            self.reason = "fundamental_out_of_band"
        if self.reason:
            return
        tone = source.waveform == "single_tone"
        count = 1 if tone else min(_MAX_HARMONICS, int(f[-1] / self.f0))
        self.capped = not tone and count < int(f[-1] / self.f0)
        # At least 8 points per shortest period, no imaginary Nyquist term.
        self.n = 1 << (max(256, 8 * count) - 1).bit_length()
        self.k = np.arange(count + 1)
        target = self.f0 * self.k
        self.time_ns = np.arange(self.n) * self.period_ns / self.n
        # Cartesian interpolation is continuous across phase wraps. No extrapolated DC.
        self.z_mv = (
            np.column_stack([np.interp(target, f, col) for col in z.reshape(len(f), -1).T]) * 1e3
        )
        self.z_mv[0] = self.z_mv[0].real if self.dc else 0
        if count >= 4:
            # Lanczos sigma-factor sinc(k / (N + 1)) suppresses Wilbraham-Gibbs
            # overshoot on L*di/dt step discontinuities (<0.7% vs +8.9%) while
            # keeping low-order harmonics flat (sigma_0 = 1).
            window = np.sinc(self.k / (count + 1))
            self.z_mv *= window[:, None]

    def samples(self, rise_ns: float) -> np.ndarray:
        """Real periodic response, t=0 at the start of the rising ramp (tone at cosine peak)."""
        amp = max(float(self.source.current_peak_a), 0.0)
        if self.source.waveform == "single_tone":
            coeff = np.array([0.0, amp / 2])
        else:
            # Rectangular pulse * unit-area box produces equal rise/fall ramps.
            tr = min(max(rise_ns, 0.0) / self.period_ns, self.duty, 1 - self.duty)
            coeff = (
                amp
                * self.duty
                * np.sinc(self.k * self.duty)
                * np.sinc(self.k * tr)
                * np.exp(-1j * np.pi * self.k * (self.duty + tr))
            )
        return np.fft.irfft(self.z_mv * coeff[:, None], n=self.n, axis=0, norm="forward")

    def waveforms(self, victims: Sequence[NoiseVictimSpec], samples) -> list[dict]:
        out = []
        for victim, values in zip(victims, samples.T, strict=True):
            peak = int(np.argmax(np.abs(values)))
            # Bound the serialized payload, retaining both extrema in every bucket.
            ids = np.arange(self.n)
            if self.n > 1024:
                blocks = values.reshape(512, -1)
                start = np.arange(len(blocks)) * blocks.shape[1]
                ids = np.unique(
                    np.r_[0, start + blocks.argmin(1), start + blocks.argmax(1), self.n - 1]
                )
            out.append(
                {
                    "aggressor_id": self.source.port_id,
                    "victim_id": victim.port_id,
                    "label": f"{self.source.label} → {victim.label}",
                    "waveform": self.source.waveform,
                    "period_ns": self.period_ns,
                    "dt_ns": self.period_ns / self.n,
                    "display_decimated": self.n > 1024,
                    "fft_samples": self.n,
                    "harmonics": len(self.k) - 1,
                    "bandwidth_hz": float(self.k[-1] * self.f0),
                    "harmonic_limit_reached": self.capped,
                    "includes_dc": bool(self.dc),
                    "rise_time_ns": min(
                        max(0.0, self.source.rise_time_ns),
                        self.period_ns * min(self.duty, 1 - self.duty),
                    )
                    if self.source.waveform == "trapezoid"
                    else None,
                    "peak_abs_mv": float(abs(values[peak])),
                    "peak_time_ns": float(self.time_ns[peak]),
                    "min_mv": float(values.min()),
                    "max_mv": float(values.max()),
                    "peak_to_peak_mv": float(np.ptp(values)),
                    "time_ns": self.time_ns[ids].tolist(),
                    "v_bounce_mv": values[ids].tolist(),
                }
            )
        return out


def reconstruct_bounce(
    frequencies_hz: Sequence[float], z21_ohm: Sequence[complex], aggressor: NoiseAggressorSpec
) -> tuple[np.ndarray, np.ndarray]:
    """Full uniform (time_ns, signed voltage_mv) for a single transfer pair."""
    response = BounceSpectrum(frequencies_hz, z21_ohm, aggressor)
    if response.reason:
        raise ValueError(response.reason)
    return response.time_ns, response.samples(aggressor.rise_time_ns)[:, 0]


def bounce_sweep(freqs, transfer, aggressors, victims, tr_grid, enabled):
    """Rank independent port pairs. Do not assume coherence between unrelated clocks."""
    payload = {
        "method": "windowed_periodic_irfft",
        "waveforms": [],
        "skipped": [],
        "valid": bool(enabled),
    }
    sweep = np.zeros((len(tr_grid), len(victims)))
    if not enabled or not victims:
        return payload, sweep
    for m, agg in enumerate(aggressors):
        response = BounceSpectrum(freqs, transfer[:, :, m], agg)
        if response.reason:
            payload["skipped"].append({"aggressor_id": agg.port_id, "reason": response.reason})
            continue
        samples = response.samples(agg.rise_time_ns)
        payload["waveforms"].extend(response.waveforms(victims, samples))
        for i, tr in enumerate(tr_grid):
            peak = np.max(np.abs(response.samples(tr)), axis=0)
            sweep[i] = np.maximum(sweep[i], peak)
    return payload, sweep


_FIXED_RATE_KINDS = frozenset({"high_speed_io"})


def derating_grid_hz(freqs, aggressors, f_lo_hz, f_hi_hz, points=13):
    """Log grid around the adjustable sources' nominal f_sw, clipped to the solved band.

    A 20 kHz FOC PWM or a 2 MHz buck must sit inside its own derating sweep; a fixed
    100 kHz floor used to push low-frequency PWM nominal points off the curve.
    """
    f_arr = np.asarray(freqs, float)
    pos = f_arr[f_arr > 0]
    if len(pos) < 2:
        return []
    band_lo = max(float(f_lo_hz), float(pos[0]))
    band_hi = min(float(f_hi_hz), float(pos[-1]))
    nominal = sorted(
        float(a.fundamental_hz)
        for a in _swept(aggressors)
        if math.isfinite(a.fundamental_hz) and band_lo <= a.fundamental_hz <= band_hi
    )
    if nominal:
        lo = max(band_lo, nominal[0] / 8.0)
        hi = min(band_hi, nominal[-1] * 8.0)
    else:
        lo, hi = max(band_lo, 1.0e5), band_hi
    if not hi > lo * 1.01:
        lo, hi = band_lo, band_hi
    if not hi > lo:
        return []
    grid = set(np.geomspace(lo, hi, points).tolist())
    grid.update(f for f in nominal if lo <= f <= hi)
    return sorted(grid)


def _swept(aggressors):
    periodic = [a for a in aggressors if a.waveform in ("trapezoid", "single_tone")]
    # Interface data rates are fixed by the standard. Only converter, PWM, load and
    # custom clocks have an adjustable operating frequency to derate.
    adjustable = [a for a in periodic if a.kind not in _FIXED_RATE_KINDS]
    return adjustable or periodic


def frequency_derating_sweep(freqs, transfer, aggressors, victims, fsw_grid_hz, enabled):
    """Compute victim peak ground-bounce vs operating switching/clock frequency (降频曲线).

    Each adjustable source (converter, PWM bridge, load, custom clock) is swept over the
    trial operating frequencies ``f_sw`` holding its peak current, duty cycle and edge time.
    Fixed-rate interface drivers stay at their nominal waveform. Sources are independent,
    so a victim's peak is the largest single-source peak, as in the t_r sweep. Each
    victim's maximum safe operating frequency ``max_safe_fsw_mhz`` is reported against its
    noise budget ``noise_budget_mv``.
    """
    from dataclasses import replace

    f_arr = np.asarray(freqs, float)
    grid = [
        float(f_sw)
        for f_sw in fsw_grid_hz
        if math.isfinite(f_sw)
        and f_sw > 0.0
        and len(f_arr) >= 2
        and max(f_arr[0], 1.0) <= f_sw <= f_arr[-1]
    ]
    swept = _swept(aggressors)
    if not grid or not enabled or not victims or not swept:
        return {
            "valid": False,
            "fsw_hz": grid,
            "fsw_mhz": [round(x * 1e-6, 6) for x in grid],
            "series": [],
        }

    index = {id(a): m for m, a in enumerate(aggressors)}
    swept_set = {id(a) for a in swept}
    held = np.zeros(len(victims), dtype=float)
    held_ids = []
    for m, agg in enumerate(aggressors):
        if id(agg) in swept_set or agg.waveform not in ("trapezoid", "single_tone"):
            continue
        resp = BounceSpectrum(f_arr, transfer[:, :, m], agg)
        if resp.reason:
            continue
        held = np.maximum(held, np.max(np.abs(resp.samples(agg.rise_time_ns)), axis=0))
        held_ids.append(agg.port_id)

    peaks = np.tile(held, (len(grid), 1))
    swept_ids = []
    for agg in swept:
        m = index[id(agg)]
        hit = False
        for i, f_sw in enumerate(grid):
            trial_agg = replace(agg, fundamental_hz=f_sw)
            resp = BounceSpectrum(f_arr, transfer[:, :, m], trial_agg)
            if resp.reason:
                continue
            hit = True
            pk = np.max(np.abs(resp.samples(trial_agg.rise_time_ns)), axis=0)
            peaks[i] = np.maximum(peaks[i], pk)
        if hit:
            swept_ids.append(agg.port_id)

    if not swept_ids or not np.isfinite(peaks).all():
        return {
            "valid": False,
            "fsw_hz": grid,
            "fsw_mhz": [round(x * 1e-6, 6) for x in grid],
            "series": [],
        }

    nominal_fsw_hz = max(
        (float(a.fundamental_hz) for a in swept if a.port_id in swept_ids and a.fundamental_hz > 0),
        default=grid[0],
    )
    series = []
    for j, vic in enumerate(victims):
        vals = peaks[:, j]
        budget = max(float(vic.noise_budget_mv), 1e-3)
        if float(np.max(vals)) <= budget:
            safe_hz: float | None = grid[-1]
            derating_needed = False
        elif float(vals[0]) > budget:
            safe_hz = None
            derating_needed = True
        else:
            derating_needed = True
            # Highest operating frequency before exceeding budget
            # (first upward crossing or last safe point).
            safe_hz = grid[0]
            for k in range(len(grid) - 1):
                y0, y1 = float(vals[k]), float(vals[k + 1])
                if y0 <= budget < y1:
                    frac = (budget - y0) / max(y1 - y0, 1e-12)
                    log_f = math.log10(grid[k]) + frac * (
                        math.log10(grid[k + 1]) - math.log10(grid[k])
                    )
                    safe_hz = 10.0**log_f
                    break
                if y1 <= budget:
                    safe_hz = grid[k + 1]
        nom_val = float(np.interp(nominal_fsw_hz, grid, vals))
        safe_current_ratio = min(1.0, budget / max(nom_val, 1e-9))
        series.append(
            {
                "id": vic.port_id,
                "label": vic.label,
                "unit": "mV",
                "values": [round(float(v), 5) for v in vals],
                "budget_mv": round(float(vic.noise_budget_mv), 2),
                "nominal_fsw_mhz": round(nominal_fsw_hz * 1e-6, 4),
                "nominal_noise_mv": round(nom_val, 4),
                "max_safe_fsw_mhz": round(safe_hz * 1e-6, 4) if safe_hz is not None else None,
                "derating_required": bool(derating_needed and nom_val > budget),
                "safe_current_scale": round(safe_current_ratio, 4),
            }
        )
    return {
        "valid": True,
        "x_label": "开关/时钟工作频率 f_sw",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "敏感端峰值地弹 (降频包络)",
        "y_unit": "mV",
        "fsw_hz": grid,
        "fsw_mhz": [round(x * 1e-6, 6) for x in grid],
        "swept_aggressor_ids": swept_ids,
        "held_aggressor_ids": held_ids,
        "nominal_fsw_mhz": round(nominal_fsw_hz * 1e-6, 6),
        "series": series,
    }

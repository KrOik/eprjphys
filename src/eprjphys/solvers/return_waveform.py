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
        if count >= 8:
            window = 0.5 + 0.5 * np.cos(np.pi * np.clip((self.k / count - 0.85) / 0.15, 0, 1))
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

"""Time-Domain Reflectometry (TDR) impedance profile synthesizer.

Cascades exact 2-port ABCD matrices for cascaded transmission-line segments and
lumped parasitic discontinuities (``series_l``, ``shunt_c``, ``series_r``),
computes the input reflection spectrum ``S11(f)``, applies a Gaussian step-edge
filter of specified 10%-90% rise time, and transforms via ``irfft`` + cumulative
integration to obtain the reflected step waveform ``rho(t)`` and apparent TDR
impedance profile ``Z_TDR(t)``.

Lossless cascades are exact and tagged ``verified``; segments with non-zero
frequency-linear attenuation are tagged ``screen_only`` because Kramers-Kronig
phase dispersion is not enforced.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_DB_PER_NP = 8.685889638065035
_GAUSS_10_90_FACTOR = 2.5631031310892007


@dataclass(frozen=True)
class ChannelSegment:
    """Single element in a cascaded 2-port PCB channel model."""

    kind: Literal["tline", "series_l", "shunt_c", "series_r"]
    label: str = ""
    z0_ohm: float = 50.0
    delay_ps: float = 100.0
    loss_db_per_ghz: float = 0.0
    value_nh: float = 0.0
    value_pf: float = 0.0
    value_ohm: float = 0.0


def _validate_segments(segments: Sequence[ChannelSegment]) -> tuple[float, bool]:
    if not segments:
        raise ValueError("segments must not be empty")
    total_delay_ps = 0.0
    has_loss = False
    for seg in segments:
        if seg.kind == "tline":
            if seg.z0_ohm <= 0.0 or not math.isfinite(seg.z0_ohm):
                raise ValueError("tline z0_ohm must be positive and finite")
            if seg.delay_ps < 0.0 or not math.isfinite(seg.delay_ps):
                raise ValueError("tline delay_ps must be non-negative and finite")
            if seg.loss_db_per_ghz < 0.0 or not math.isfinite(seg.loss_db_per_ghz):
                raise ValueError("tline loss_db_per_ghz must be non-negative and finite")
            total_delay_ps += seg.delay_ps
            if seg.loss_db_per_ghz > 0.0:
                has_loss = True
        elif seg.kind == "series_l":
            if seg.value_nh < 0.0 or not math.isfinite(seg.value_nh):
                raise ValueError("series_l value_nh must be non-negative and finite")
        elif seg.kind == "shunt_c":
            if seg.value_pf < 0.0 or not math.isfinite(seg.value_pf):
                raise ValueError("shunt_c value_pf must be non-negative and finite")
        elif seg.kind == "series_r":
            if seg.value_ohm < 0.0 or not math.isfinite(seg.value_ohm):
                raise ValueError("series_r value_ohm must be non-negative and finite")
            if seg.value_ohm > 0.0:
                has_loss = True
        else:
            raise ValueError(f"Unsupported segment kind: {seg.kind!r}")
    return total_delay_ps, has_loss


def _classify_discontinuities(
    t_ps: np.ndarray,
    z_tdr: np.ndarray,
    z_ref_ohm: float,
    max_t_ps: float,
    threshold_ohm: float = 2.0,
) -> list[dict[str, Any]]:
    mask = t_ps <= max_t_ps
    t_win = t_ps[mask]
    z_win = z_tdr[mask]
    if z_win.size < 3:
        return []
    dev = z_win - z_ref_ohm
    events: list[dict[str, Any]] = []
    in_evt = False
    start_idx = 0
    for idx in range(z_win.size):
        above = abs(float(dev[idx])) >= threshold_ohm
        if above and not in_evt:
            in_evt = True
            start_idx = idx
        elif (not above or idx == z_win.size - 1) and in_evt:
            end_idx = idx if not above else idx + 1
            seg_dev = dev[start_idx:end_idx]
            local_i = start_idx + int(np.argmax(np.abs(seg_dev)))
            peak_z = float(z_win[local_i])
            delta_z = peak_z - z_ref_ohm
            width_ps = float(t_win[end_idx - 1] - t_win[start_idx])
            if delta_z > 0.0:
                kind = "impedance_plateau" if width_ps > 120.0 else "inductive_peak"
            else:
                kind = "low_z_dip" if width_ps > 120.0 else "capacitive_dip"
            events.append(
                {
                    "kind": kind,
                    "t_peak_ps": float(t_win[local_i]),
                    "t_start_ps": float(t_win[start_idx]),
                    "t_end_ps": float(t_win[end_idx - 1]),
                    "width_ps": width_ps,
                    "z_peak_ohm": peak_z,
                    "delta_z_ohm": delta_z,
                }
            )
            in_evt = False
    return events


def synthesize_tdr_profile(
    segments: Sequence[ChannelSegment],
    *,
    z_ref_ohm: float = 50.0,
    rise_time_ps: float = 35.0,
    n_samples: int = 2048,
    f_max_ghz: float = 40.0,
    load_ohm: float = 50.0,
    max_output_points: int = 400,
) -> dict[str, Any]:
    """Synthesize apparent TDR impedance ``Z_TDR(t)`` for a cascaded channel."""
    if z_ref_ohm <= 0.0 or not math.isfinite(z_ref_ohm):
        raise ValueError("z_ref_ohm must be positive and finite")
    if rise_time_ps <= 0.0 or not math.isfinite(rise_time_ps):
        raise ValueError("rise_time_ps must be positive and finite")
    if f_max_ghz <= 0.0 or not math.isfinite(f_max_ghz):
        raise ValueError("f_max_ghz must be positive and finite")
    if load_ohm < 0.0:
        raise ValueError("load_ohm must be non-negative (use math.inf for open)")
    if n_samples < 64 or n_samples % 2 != 0:
        raise ValueError("n_samples must be an even integer >= 64")

    total_delay_ps, has_loss = _validate_segments(segments)
    round_trip_ps = 2.0 * total_delay_ps
    sigma_t_s = (rise_time_ps * 1e-12) / _GAUSS_10_90_FACTOR
    t_offset_s = 5.0 * sigma_t_s
    t_offset_ps = t_offset_s * 1e12

    dt_s = 1.0 / (2.0 * f_max_ghz * 1e9)
    min_window_s = max(2.2 * round_trip_ps * 1e-12 + 12.0 * sigma_t_s, 1.0e-9)
    eff_samples = n_samples
    while eff_samples * dt_s < min_window_s and eff_samples < 32768:
        eff_samples *= 2

    freqs = np.fft.rfftfreq(eff_samples, d=dt_s)
    omega = 2.0 * math.pi * freqs

    # Vectorized 2x2 ABCD cascade across all frequency bins.
    n_f = freqs.size
    a = np.ones(n_f, dtype=np.complex128)
    b = np.zeros(n_f, dtype=np.complex128)
    c = np.zeros(n_f, dtype=np.complex128)
    d = np.ones(n_f, dtype=np.complex128)

    for seg in segments:
        if seg.kind == "tline":
            alpha_np = (seg.loss_db_per_ghz * (freqs * 1e-9)) / _DB_PER_NP
            gamma_l = alpha_np + 1j * omega * (seg.delay_ps * 1e-12)
            ch = np.cosh(gamma_l)
            sh = np.sinh(gamma_l)
            sa, sb, sc, sd = ch, seg.z0_ohm * sh, sh / seg.z0_ohm, ch
        elif seg.kind == "series_l":
            sa = np.ones(n_f, dtype=np.complex128)
            sb = 1j * omega * (seg.value_nh * 1e-9)
            sc = np.zeros(n_f, dtype=np.complex128)
            sd = sa
        elif seg.kind == "shunt_c":
            sa = np.ones(n_f, dtype=np.complex128)
            sb = np.zeros(n_f, dtype=np.complex128)
            sc = 1j * omega * (seg.value_pf * 1e-12)
            sd = sa
        else:  # series_r
            sa = np.ones(n_f, dtype=np.complex128)
            sb = np.full(n_f, seg.value_ohm, dtype=np.complex128)
            sc = np.zeros(n_f, dtype=np.complex128)
            sd = sa

        na = a * sa + b * sc
        nb = a * sb + b * sd
        nc = c * sa + d * sc
        nd = c * sb + d * sd
        a, b, c, d = na, nb, nc, nd

    if math.isinf(load_ohm):
        s11 = (a - z_ref_ohm * c) / (a + z_ref_ohm * c)
    else:
        z_in_num = a * load_ohm + b
        z_in_den = c * load_ohm + d
        s11 = (z_in_num - z_ref_ohm * z_in_den) / (z_in_num + z_ref_ohm * z_in_den)

    max_s11_mag = float(np.max(np.abs(s11)))
    passive = max_s11_mag <= 1.0 + 1e-9

    # Gaussian-filtered reflected impulse response integrated to step rho(t).
    h_gauss = np.exp(-2.0 * (math.pi * freqs * sigma_t_s) ** 2)
    phase_shift = np.exp(-1j * omega * t_offset_s)
    impulse = np.fft.irfft(s11 * h_gauss * phase_shift, n=eff_samples)
    rho = np.cumsum(impulse)
    rho_clamped = np.clip(rho, -0.999, 0.999)
    z_tdr = z_ref_ohm * (1.0 + rho_clamped) / (1.0 - rho_clamped)

    # Shift time origin to the 50% incident step edge.
    t_ps = np.arange(eff_samples, dtype=np.float64) * (dt_s * 1e12) - t_offset_ps
    plot_end_ps = max(round_trip_ps + 4.0 * rise_time_ps + 120.0, 400.0)
    win_mask = (t_ps >= -3.0 * rise_time_ps) & (t_ps <= plot_end_ps)
    t_win = t_ps[win_mask]
    z_win = z_tdr[win_mask]
    rho_win = rho[win_mask]

    # Classify discontinuities inside the channel round-trip span (plus rise-time pad).
    audit_mask = (t_ps >= 0.0) & (t_ps <= round_trip_ps + 3.0 * rise_time_ps + 40.0)
    discontinuities = _classify_discontinuities(
        t_ps[audit_mask],
        z_tdr[audit_mask],
        z_ref_ohm,
        max_t_ps=round_trip_ps + 3.0 * rise_time_ps + 40.0,
    )

    step = max(1, int(math.ceil(t_win.size / max_output_points)))
    t_out = [float(v) for v in t_win[::step]]
    z_out = [float(v) for v in z_win[::step]]
    rho_out = [float(v) for v in rho_win[::step]]

    z_min = float(np.min(z_win)) if z_win.size else z_ref_ohm
    z_max = float(np.max(z_win)) if z_win.size else z_ref_ohm
    conf = "verified" if (passive and not has_loss) else "screen_only"

    prov = PhysicsProvenance(
        model_basis="analytical" if not has_loss else "empirical",
        governing_equation="Exact_2Port_ABCD_Cascade_S11_GaussianStep_IRFFT_TDR",
        material_basis="user_channel_segments",
        validity_bounds=(
            f"max_|S11|={max_s11_mag:.12f}, passive={passive}, n_samples={eff_samples}",
            f"round_trip_ps={round_trip_ps:.2f}, time_window_ns={eff_samples * dt_s * 1e9:.2f}",
        ),
        failure_conditions=(
            "Linear-frequency attenuation omits Kramers-Kronig phase dispersion",
            "Ideal Gaussian step omits probe launch parasitics and bandwidth ringing",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(passive),
        "max_s11_mag": max_s11_mag,
    }

    return {
        "model_basis": "analytical" if not has_loss else "empirical",
        "confidence_level": conf,
        "passive": passive,
        "max_s11_mag": max_s11_mag,
        "z_ref_ohm": float(z_ref_ohm),
        "load_ohm": float(load_ohm) if math.isfinite(load_ohm) else None,
        "rise_time_ps": float(rise_time_ps),
        "total_delay_ps": float(total_delay_ps),
        "round_trip_ps": float(round_trip_ps),
        "time_window_ns": float(eff_samples * dt_s * 1e9),
        "n_samples": eff_samples,
        "z_min_ohm": z_min,
        "z_max_ohm": z_max,
        "max_abs_rho": float(np.max(np.abs(rho_win))) if rho_win.size else 0.0,
        "discontinuities": discontinuities,
        "times_ps": t_out,
        "z_tdr_ohm": z_out,
        "rho_t": rho_out,
        "provenance": prov,
    }

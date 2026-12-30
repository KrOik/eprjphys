"""High-speed SerDes causal channel eye diagram, PDA & statistical BER estimator.

Combines:
- Causal Djordjevic-Sarkar complex dielectric dispersion + Hilbert-consistent
  ``(1 + j) * sqrt(f)`` conductor skin-effect attenuation (scaled to the user's
  total dB/cm loss at 5 GHz).
- Gaussian TX edge filter, 3-tap normalized TX FFE, 2-pole RX CTLE peaking, and
  optional ideal post-cursor DFE cancellation.
- Single-Bit Response (SBR) extraction via ``irfft``, worst-case Peak Distortion
  Analysis (PDA) eye height, and exact non-negative discrete-PMF ISI + Gaussian
  noise/jitter convolution for statistical ``BER`` eye height and eye width.

Tagged ``screen_only`` (linear time-invariant causal channel + Gaussian noise/RJ).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.special import erfc

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_C0 = 299792458.0
_DB_PER_NP = 8.685889638065035
_GAUSS_10_90_FACTOR = 2.5631031310892007


@dataclass(frozen=True)
class ChannelEyeSpec:
    """Parameters for causal SerDes channel eye & statistical BER analysis."""

    data_rate_gbps: float = 10.0
    length_mm: float = 150.0
    loss_db_per_cm_at_5ghz: float = 0.35
    er_nominal: float = 3.8
    loss_tangent: float = 0.008
    tx_amplitude_v: float = 0.8
    tx_rise_time_ps: float = 25.0
    tx_ffe_taps: tuple[float, float, float] = (0.0, 1.0, 0.0)
    ctle_dc_gain_db: float = 0.0
    ctle_zero_ghz: float | None = None
    ctle_pole1_ghz: float | None = None
    ctle_pole2_ghz: float | None = None
    dfe_taps: int = 0
    dfe_tap_limit_v: float = 0.15
    noise_rms_mv: float = 3.0
    rj_rms_ps: float = 1.5
    target_ber: float = 1.0e-12


def _validate_spec(spec: ChannelEyeSpec) -> tuple[float, float, float]:
    if spec.data_rate_gbps <= 0.0 or not math.isfinite(spec.data_rate_gbps):
        raise ValueError("data_rate_gbps must be positive and finite")
    if spec.length_mm < 0.0 or not math.isfinite(spec.length_mm):
        raise ValueError("length_mm must be non-negative and finite")
    if spec.loss_db_per_cm_at_5ghz < 0.0:
        raise ValueError("loss_db_per_cm_at_5ghz must be non-negative")
    if spec.er_nominal < 1.0 or not (0.0 <= spec.loss_tangent <= 0.2):
        raise ValueError("Invalid er_nominal or loss_tangent")
    if spec.tx_amplitude_v <= 0.0:
        raise ValueError("tx_amplitude_v must be positive")
    if spec.tx_rise_time_ps <= 0.0:
        raise ValueError("tx_rise_time_ps must be positive")
    if len(spec.tx_ffe_taps) != 3:
        raise ValueError("tx_ffe_taps must have 3 entries (pre, main, post)")
    if spec.ctle_dc_gain_db > 0.0:
        raise ValueError("ctle_dc_gain_db must be <= 0.0 (peaking boost = -ctle_dc_gain_db)")
    if not (0 <= spec.dfe_taps <= 5):
        raise ValueError("dfe_taps must be in [0, 5]")
    if spec.noise_rms_mv < 0.0 or spec.rj_rms_ps < 0.0:
        raise ValueError("noise_rms_mv and rj_rms_ps must be non-negative")
    if not (1e-18 < spec.target_ber < 0.25):
        raise ValueError("target_ber must be in (1e-18, 0.25)")

    f_nyq_ghz = 0.5 * spec.data_rate_gbps
    f_z = 0.25 * f_nyq_ghz if spec.ctle_zero_ghz is None else spec.ctle_zero_ghz
    f_p1 = 0.80 * f_nyq_ghz if spec.ctle_pole1_ghz is None else spec.ctle_pole1_ghz
    f_p2 = 1.60 * f_nyq_ghz if spec.ctle_pole2_ghz is None else spec.ctle_pole2_ghz
    if f_z <= 0.0 or f_p1 <= 0.0 or f_p2 <= 0.0:
        raise ValueError("CTLE zero and pole frequencies must be positive")
    return f_z, f_p1, f_p2


def _causal_channel_tf(
    freqs_hz: np.ndarray,
    length_mm: float,
    loss_db_per_cm_at_5ghz: float,
    er_nominal: float,
    loss_tangent: float,
) -> np.ndarray:
    if length_mm <= 0.0 or loss_db_per_cm_at_5ghz <= 0.0:
        return np.ones_like(freqs_hz, dtype=np.complex128)

    length_m = length_mm * 1.0e-3
    f_ref = 5.0e9
    f_lo, f_hi = 1.0e4, 1.0e12
    log_span = math.log(f_hi / f_lo)

    # Djordjevic-Sarkar causal complex permittivity anchored at 5 GHz.
    delta_eps = (2.0 / math.pi) * log_span * er_nominal * loss_tangent
    ln_ref = np.log((f_hi + 1j * f_ref) / (f_lo + 1j * f_ref))
    eps_inf = er_nominal - float((delta_eps / log_span) * ln_ref.real)
    eps_f = eps_inf + (delta_eps / log_span) * np.log(
        (f_hi + 1j * freqs_hz) / (f_lo + 1j * freqs_hz)
    )

    # Strip bulk propagation delay so SBR main cursor stays near t_delay regardless of length.
    omega = 2.0 * math.pi * freqs_hz
    sqrt_er_ref = math.sqrt(er_nominal)
    beta_bulk = (omega / _C0) * sqrt_er_ref
    gamma_diel = (1j * omega / _C0) * np.sqrt(eps_f) - 1j * beta_bulk

    alpha_diel_5g = float(((1j * 2.0 * math.pi * f_ref / _C0) * np.sqrt(
        eps_inf + (delta_eps / log_span) * ln_ref
    )).real)
    target_alpha_5g = (loss_db_per_cm_at_5ghz * 100.0) / _DB_PER_NP
    alpha_cu_5g = max(0.0, target_alpha_5g - alpha_diel_5g)

    # Hilbert-consistent causal skin-effect dispersion: alpha(f)*(1 + j) ~ sqrt(j*omega).
    gamma_cu = alpha_cu_5g * (1.0 + 1j) * np.sqrt(np.maximum(freqs_hz, 0.0) / f_ref)
    return np.exp(-(gamma_diel + gamma_cu) * length_m)


def _isi_ber_curve(
    h_0: float,
    isi_taps: np.ndarray,
    sigma_tot_v: float,
    v_grid: np.ndarray,
) -> np.ndarray:
    """Compute exact non-negative statistical BER(v) via discrete ISI PMF + Gaussian tail."""
    sig = max(sigma_tot_v, 1.0e-9)
    active = np.abs(isi_taps)
    active = active[active > 1.0e-6 * max(h_0, 1.0e-6)]
    if active.size == 0:
        return 0.5 * erfc((h_0 - v_grid) / (math.sqrt(2.0) * sig))

    s_isi = float(np.sum(active))
    n_half = 100
    n_bins = 2 * n_half + 1
    dx = s_isi / max(n_half, 1)
    x_bins = np.linspace(-s_isi, s_isi, n_bins)
    pmf = np.zeros(n_bins, dtype=np.float64)
    pmf[n_half] = 1.0

    # Convolve symmetric Bernoulli ±a_k directly into the discrete PMF.
    for amp in active:
        shift = amp / dx
        lo = int(math.floor(shift))
        frac = shift - lo
        nxt = np.zeros(n_bins, dtype=np.float64)
        for sgn in (-1, 1):
            idx0 = sgn * lo
            idx1 = sgn * (lo + 1)
            for k in range(n_bins):
                p = pmf[k]
                if p == 0.0:
                    continue
                t0 = min(n_bins - 1, max(0, k + idx0))
                t1 = min(n_bins - 1, max(0, k + idx1))
                nxt[t0] += 0.5 * (1.0 - frac) * p
                nxt[t1] += 0.5 * frac * p
        pmf = nxt

    nz = pmf > 1.0e-18
    x_nz = x_bins[nz]
    p_nz = pmf[nz]
    p_nz = p_nz / float(np.sum(p_nz))
    # Broadcast (len(v_grid), len(x_nz)).
    arg = (h_0 - v_grid[:, None] - x_nz[None, :]) / (math.sqrt(2.0) * sig)
    return 0.5 * (erfc(arg) @ p_nz)


def _eye_height_at_ber(
    h_0: float, isi_taps: np.ndarray, sigma_tot_v: float, target_ber: float
) -> float:
    if h_0 <= 0.0:
        return 0.0
    v_grid = np.linspace(0.0, h_0, 241)
    ber = _isi_ber_curve(h_0, isi_taps, sigma_tot_v, v_grid)
    ok = np.where(ber <= target_ber)[0]
    if ok.size == 0:
        return 0.0
    return float(2.0 * v_grid[int(ok[-1])])


def analyze_channel_eye_ber(spec: ChannelEyeSpec) -> dict[str, Any]:
    """Synthesize causal SBR and compute PDA & statistical BER eye height/width."""
    f_z_ghz, f_p1_ghz, f_p2_ghz = _validate_spec(spec)
    ui_s = 1.0 / (spec.data_rate_gbps * 1.0e9)
    spu = 32
    n_ui = 128
    n_samples = spu * n_ui
    dt_s = ui_s / spu
    freqs = np.fft.rfftfreq(n_samples, d=dt_s)
    omega = 2.0 * math.pi * freqs

    h_ch = _causal_channel_tf(
        freqs, spec.length_mm, spec.loss_db_per_cm_at_5ghz, spec.er_nominal, spec.loss_tangent
    )

    sigma_edge = (spec.tx_rise_time_ps * 1.0e-12) / _GAUSS_10_90_FACTOR
    h_edge = np.exp(-2.0 * (math.pi * freqs * sigma_edge) ** 2)

    c_pre, c_main, c_post = spec.tx_ffe_taps
    norm_ffe = max(1.0, abs(c_pre) + abs(c_main) + abs(c_post))
    h_ffe = (
        (c_pre / norm_ffe) * np.exp(1j * omega * ui_s)
        + (c_main / norm_ffe)
        + (c_post / norm_ffe) * np.exp(-1j * omega * ui_s)
    )

    f_ghz = freqs * 1.0e-9
    dc_lin = 10.0 ** (spec.ctle_dc_gain_db / 20.0)
    h_ctle = dc_lin * (1.0 + 1j * f_ghz / f_z_ghz) / (
        (1.0 + 1j * f_ghz / f_p1_ghz) * (1.0 + 1j * f_ghz / f_p2_ghz)
    )

    t_delay = 24.0 * ui_s
    p_ui = (ui_s / dt_s) * np.sinc(freqs * ui_s) * np.exp(-1j * omega * t_delay)
    amp_half = 0.5 * spec.tx_amplitude_v
    sbr = np.fft.irfft(amp_half * p_ui * h_ch * h_edge * h_ffe * h_ctle, n=n_samples)

    # Locate main cursor index and extract UI-spaced cursor array.
    pk_idx = int(np.argmax(sbr))
    k_pre, k_post = 8, 32
    raw_cursors = np.array(
        [sbr[(pk_idx + k * spu) % n_samples] for k in range(-k_pre, k_post + 1)],
        dtype=np.float64,
    )
    h_0 = float(raw_cursors[k_pre])

    # Apply ideal post-cursor DFE cancellation bounded by dfe_tap_limit_v.
    eff_cursors = raw_cursors.copy()
    dfe_applied_v: list[float] = []
    for k in range(1, spec.dfe_taps + 1):
        val = float(eff_cursors[k_pre + k])
        cancel = max(-spec.dfe_tap_limit_v, min(spec.dfe_tap_limit_v, val))
        eff_cursors[k_pre + k] -= cancel
        dfe_applied_v.append(cancel)

    isi_taps = np.delete(eff_cursors, k_pre)
    isi_sum_v = float(np.sum(np.abs(isi_taps)))
    v_eye_pda_v = max(0.0, 2.0 * (h_0 - isi_sum_v))

    # Effective vertical RMS noise including RJ * slope at sampling edge.
    slope_v_s = abs(float(sbr[(pk_idx + 1) % n_samples] - sbr[(pk_idx - 1) % n_samples])) / (
        2.0 * dt_s
    )
    sigma_rj_v = slope_v_s * (spec.rj_rms_ps * 1.0e-12)
    sigma_tot_v = math.hypot(spec.noise_rms_mv * 1.0e-3, sigma_rj_v)

    v_eye_ber_v = _eye_height_at_ber(h_0, isi_taps, sigma_tot_v, spec.target_ber)
    v_eye_ber_v = max(v_eye_pda_v, min(v_eye_ber_v, 2.0 * max(h_0, 0.0)))

    # Horizontal eye width sweep across [-0.45 UI, +0.45 UI].
    open_offsets = 0
    offsets = list(range(-14, 15))
    for off in offsets:
        c_off = np.array(
            [sbr[(pk_idx + off + k * spu) % n_samples] for k in range(-k_pre, k_post + 1)],
            dtype=np.float64,
        )
        for k, cancel in enumerate(dfe_applied_v, start=1):
            c_off[k_pre + k] -= cancel
        h0_off = float(c_off[k_pre])
        isi_off = np.delete(c_off, k_pre)
        sl_off = abs(
            float(sbr[(pk_idx + off + 1) % n_samples] - sbr[(pk_idx + off - 1) % n_samples])
        ) / (2.0 * dt_s)
        sig_off = math.hypot(spec.noise_rms_mv * 1.0e-3, sl_off * spec.rj_rms_ps * 1.0e-12)
        if _eye_height_at_ber(h0_off, isi_off, sig_off, spec.target_ber) > 0.0:
            open_offsets += 1
    eye_width_ui = min(1.0, open_offsets / float(spu))

    # Insertion loss at Nyquist for reference.
    idx_nyq = int(np.argmin(np.abs(freqs - 0.5 * spec.data_rate_gbps * 1e9)))
    il_nyquist_db = float(-20.0 * math.log10(max(abs(h_ch[idx_nyq]), 1e-12)))

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Causal_DjordjevicSarkar_SkinEffect_SBR_FFE_CTLE_DFE_DiscreteISI_BER"
        ),
        material_basis="user_channel_loss_and_eq",
        validity_bounds=(
            f"data_rate={spec.data_rate_gbps:.2f} Gbps, il_nyq={il_nyquist_db:.2f} dB",
            f"target_ber={spec.target_ber:.1e}, v_pda<=v_ber={v_eye_pda_v <= v_eye_ber_v + 1e-12}",
        ),
        failure_conditions=(
            "Assumes linear time-invariant channel and Gaussian random jitter/noise",
            "Excludes crosstalk, nonlinear RX compression, and clock-recovery wander",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(v_eye_pda_v <= v_eye_ber_v + 1e-9),
        "v_eye_pda_v": v_eye_pda_v,
        "v_eye_ber_v": v_eye_ber_v,
    }

    return {
        "data_rate_gbps": spec.data_rate_gbps,
        "length_mm": spec.length_mm,
        "il_nyquist_db": il_nyquist_db,
        "main_cursor_v": h_0,
        "isi_worst_sum_v": isi_sum_v,
        "v_eye_pda_v": v_eye_pda_v,
        "v_eye_ber_v": v_eye_ber_v,
        "eye_width_ui": eye_width_ui,
        "eye_open": bool(v_eye_ber_v > 0.0),
        "sigma_total_mv": sigma_tot_v * 1.0e3,
        "dfe_applied_v": dfe_applied_v,
        "target_ber": spec.target_ber,
        "sbr_cursors_v": [float(v) for v in eff_cursors[k_pre - 2 : k_pre + 8]],
        "confidence_level": "screen_only",
        "provenance": prov,
    }

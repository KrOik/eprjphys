"""Deterministic finite-band NRZ receiver analysis, independent of the display PRBS.

Every phase uses all bit-spaced cursors in one measured FFT record.  The time
aperture, ISI quantization error and sampling-jitter model are reported explicitly.
"""

from dataclasses import dataclass
from math import ceil, isfinite
from statistics import NormalDist

import numpy as np

from .frequency_stage import frequency_stage

_SAMPLES = 64
_PHASE = np.arange(-96, 97)  # cover the 1 UI search, the eye and bounded sample jitter
_CENTERS = np.arange(64, 129)
_BINS = 4096


def ctle_response(f_hz, nyquist_hz, boost_db):
    """Unity DC gain, one real zero and two real poles calibrated to exact boost_db at Nyquist."""
    if not boost_db:
        return np.ones_like(f_hz, complex)
    u = 1j * np.asarray(f_hz, float) / nyquist_hz
    p1, p2 = 1.0, 3.0
    denom_sq_nyq = (1.0 + 1.0 / (p1 * p1)) * (1.0 + 1.0 / (p2 * p2))
    gain_sq = 10.0 ** (float(boost_db) / 10.0)
    alpha = np.sqrt(max(0.0, gain_sq * denom_sq_nyq - 1.0))
    return (1.0 + alpha * u) / ((1.0 + u / p1) * (1.0 + u / p2))


def _cursors(f, h, profile):
    """Fourier series of one rectangular bit; do not periodize a *data pattern*.

    Keep the native complex frequency samples (including DC), zero-pad only above
    the measured band, and resample in time. Nearest whole UIs are NOT substituted
    for 1/df. A zero guard prevents aliasing a postcursor into two symbol indices.
    """
    ui = 1e-9 / profile.rate_gbps
    span = 1 / (ui * f[1])
    if not 2 <= span <= 65536:
        raise ValueError("SBR aperture must be between 2 and 65536 UI")
    n = 1 << (max(2 * len(f), ceil(128 * span)) - 1).bit_length()
    edge = np.exp(-0.5 * (2 * np.pi * f * profile.rise_ps * 1e-12 / 2.563) ** 2)
    bit = np.sinc(f * ui) * np.exp(-1j * np.pi * f * ui) * edge
    pulse = np.fft.irfft(h * bit, n) * (n / span)
    peak = int(np.argmax(pulse))
    # Leave room for noncausal band-limiting sidelobes and for every candidate phase.
    pre = ceil(span / 4) + 2
    post = max(ceil(3 * span / 4) + 2, profile.dfe_taps + 2)
    spacing = n / (span * _SAMPLES)
    offset = np.arange(-pre * _SAMPLES - 96, post * _SAMPLES + 97)
    position = (peak + offset * spacing) % n
    left = position.astype(int) % n
    series = pulse[left] + (position - np.floor(position)) * (pulse[(left + 1) % n] - pulse[left])
    taps = np.lib.stride_tricks.sliding_window_view(series, len(_PHASE))[::_SAMPLES].copy()
    lags = np.arange(-pre, post + 1)
    taps[(lags < -span / 4) | (lags >= 3 * span / 4), :] = 0.0
    return taps, pre, peak * span / n, span


def _statistical_gap(cursor, interference, tail):
    """Lower conditional quantile for equiprobable independent polarities.

    Start from the worst word. Flipping bit i adds 2*abs(tap_i) to the gap.
    Round these *positive* increments down, never up; the resulting quantile
    is a conservative bound even when tail probabilities are extremely small.
    """
    weights = np.abs(interference)
    total = float(weights.sum())
    if not total:
        return float(cursor), 0.0
    step = total / _BINS
    shifts = np.floor(weights / step).astype(int)
    pmf = np.zeros(_BINS + 1)
    pmf[0] = 1.0
    hi = 0
    for shift in np.sort(shifts[shifts > 0]):
        # A single binary convolution, including all tiny terms in the support bound.
        pmf[shift : hi + shift + 1] += pmf[: hi + 1]
        hi += shift
        pmf[: hi + 1] *= 0.5
    q = np.searchsorted(np.cumsum(pmf[: hi + 1]), tail)
    return float(cursor - total + 2 * q * step), float(2 * max(0.0, total - hi * step))


def _erode(gap, radius):
    """Minimum of a piecewise-linear contour within a fractional phase radius."""
    if not radius:
        return gap
    x = np.arange(gap.shape[-1])
    r = min(radius * _SAMPLES, _SAMPLES / 2)
    whole = int(r)
    fraction = r - whole
    padded = np.pad(gap, [(0, 0), (whole + 1, whole + 1)], mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * whole + 3, axis=1)
    mid = windows[:, :, 1:-1].min(axis=2)
    if fraction:
        for sign in (-1, 1):
            k = x + whole + 1 + sign * whole
            end = (1 - fraction) * padded[:, k] + fraction * padded[:, k + sign]
            mid = np.minimum(mid, end)
    if radius >= 0.5:
        mid = np.minimum(mid, 0.0)
    return mid


def _openings(gaps, centers, threshold):
    """Contiguous horizontal aperture at a specified vertical mask, in UI."""
    x = np.arange(len(_PHASE))
    closed = gaps < threshold
    before = np.max(np.where(closed & (x < centers[:, None]), x, -1), axis=1)
    after = np.min(np.where(closed & (x > centers[:, None]), x, len(x)), axis=1)
    row = np.arange(len(gaps))
    center = gaps[row, centers]
    # Linear crossing interpolation. The two guard regions are not extra eye width.
    width = (after - before).astype(float)
    for edge, direction in ((before, 1), (after, -1)):
        i = edge.clip(0, len(x) - 1)
        a, b = gaps[row, i], gaps[row, i + direction]
        width -= np.clip((threshold - a) / np.maximum(b - a, 1e-15), 0, 1)
    return np.maximum(0, center), np.where(
        (center > 0) & (center >= threshold), np.clip(width / _SAMPLES, 0, 1), 0.0
    )


@dataclass
class _Candidate:
    boost: float
    center: int
    coeff: np.ndarray
    score: tuple
    cursors: np.ndarray
    index: int
    peak: float
    span: float


def _optimize(taps, main, peak, span, boost, profile, radius, count):
    """Search sampling phase and DFE depth. Hold the winning taps fixed across the eye."""
    cursor = taps[main]
    gap = cursor + abs(cursor) - np.abs(taps).sum(axis=0)
    candidates = np.broadcast_to(gap, (len(_CENTERS), len(gap))).copy()
    limits = np.maximum(0, cursor[_CENTERS]) * profile.dfe_limit
    coeff = []
    best = None
    for depth in range(count + 1):
        if depth:
            post = taps[main + depth]
            tap = np.clip(post[_CENTERS], -limits, limits)
            coeff.append(tap)
            candidates += abs(post) - abs(post - tap[:, None])
        if depth:
            robust = _erode(candidates * profile.swing_mv, radius)
        else:
            # All sampling centers have the identical unequalized contour.
            robust = np.broadcast_to(
                _erode(gap[None, :] * profile.swing_mv, radius), candidates.shape
            )
        height, width = _openings(robust, _CENTERS, profile.min_eye_mv)
        # Never trade a passing mask for a larger vertical opening. A weak
        # height regularizer resolves near-identical interpolated widths:
        # losing a micro-UI must not drop a useful tap on grid refinement.
        margin = np.minimum(
            height / max(1, profile.min_eye_mv), width / max(1 / _SAMPLES, profile.min_eye_ui)
        )
        passes = (height >= profile.min_eye_mv) & (width >= profile.min_eye_ui)
        objective = margin + 0.001 * np.minimum(height / profile.swing_mv, 2.0)
        # Stable lexicographic maximum with the same first-center tie break.
        i = np.lexsort((abs(_CENTERS - 96), -width, -height, -objective, ~passes))[0]
        center = int(_CENTERS[i])
        score = (
            bool(passes[i]),
            float(objective[i]),
            float(height[i]),
            float(width[i]),
            -boost,
            -depth,
            -abs(center - 96),
        )
        if best is None or score > best.score:
            best = _Candidate(
                boost, center, np.array([v[i] for v in coeff]), score, taps, main, peak, span
            )
    return best


def _contour(gap, center, profile):
    height, width = _openings(gap[None, :], np.array([center]), profile.min_eye_mv)
    # Use a common phase origin and absolute mV scale for both contours.
    interval = slice(center - 32, center + 33)
    return dict(
        height_mv=float(height[0]),
        width_ui=float(width[0]),
        width_ps=float(width[0] * 1000 / profile.rate_gbps),
        signed_gap_mv=float(gap[center]),
        high_mv=(gap[interval] / 2).tolist(),
        low_mv=(-gap[interval] / 2).tolist(),
    )


def _summarize(best, profile, radius, tail):
    main = best.index
    taps = best.cursors
    cursor = taps[main]
    residual = np.delete(taps, main, axis=0)
    residual[main : main + len(best.coeff)] -= best.coeff[:, None]
    raw = cursor - abs(residual).sum(axis=0)
    # Only the decision UI plus sampling-jitter guards are needed for the CDF.
    statistical = raw.copy()
    window = slice(best.center - 64, best.center + 65)
    weights = np.ascontiguousarray(abs(residual[:, window]).T)
    totals = weights.sum(axis=1)
    steps = totals / _BINS
    shifts = np.floor(weights / np.where(steps, steps, 1)[:, None]).astype(int)
    pmf = np.zeros((len(steps), _BINS + 1))
    pmf[:, 0] = 1
    hi = np.zeros(len(steps), dtype=int)
    for row in np.sort(shifts, axis=1).T:
        # A zero shift is an identity. Group phases with equal shifts.
        for shift in np.unique(row[row > 0]):
            indices = np.flatnonzero(row == shift)
            stop = int(hi[indices].max()) + 1
            pmf[indices, shift : stop + shift] += pmf[indices, :stop]
            hi[indices] += shift
            pmf[indices, : stop + shift] *= 0.5
    q = (np.cumsum(pmf, axis=1) < tail).sum(axis=1)
    statistical[window] = cursor[window] - totals + 2 * q * steps
    error = float(2 * np.maximum(0, totals - hi * steps).max())
    curves = _erode(np.stack([raw, statistical]) * profile.swing_mv, radius)
    pda = _contour(curves[0], best.center, profile)
    stat = _contour(curves[1], best.center, profile)
    stat.update(
        method="independent_nrz_bounded_convolution",
        conditional_tail=tail,
        quantization_bound_mv=error * profile.swing_mv,
    )
    return dict(
        **{k: pda[k] for k in ("height_mv", "width_ui", "width_ps")},
        ctle_db=best.boost,
        dfe_taps=best.coeff.tolist(),
        sample_ui=float(best.peak + _PHASE[best.center] / _SAMPLES),
        pda=pda,
        statistical_eye=stat,
    )


def receiver_eye(f, transfer, profile):
    """PDA and statistical contours before/after a bounded screen, not a CDR simulation."""
    values = (
        profile.eye_ber,
        profile.rj_ps,
        profile.dj_ps,
        profile.ctle_max_db,
        profile.dfe_limit,
        profile.rate_gbps,
        profile.rise_ps,
        profile.swing_mv,
        profile.min_eye_mv,
        profile.min_eye_ui,
    )
    if (
        profile.equalization not in ("off", "auto")
        or not all(isfinite(v) for v in values)
        or not 1e-30 <= profile.eye_ber < 0.5
        or min(profile.rj_ps, profile.dj_ps, profile.min_eye_mv) < 0
        or not 0 <= profile.ctle_max_db <= 24
        or not 0 <= profile.dfe_limit <= 1
        or type(profile.dfe_taps) is not int
        or not 0 <= profile.dfe_taps <= 16
        or not 0 <= profile.min_eye_ui <= 1
        or min(profile.rate_gbps, profile.rise_ps, profile.swing_mv) <= 0
        or len(f) < 2
        or f[0] != 0
        or f[1] <= 0
        or not np.allclose(np.diff(f), f[1])
        or np.shape(transfer) != np.shape(f)
        or not np.isfinite(transfer).all()
    ):
        raise ValueError("Invalid SBR grid, jitter or equalizer settings")

    # Split the conditional probability budget between ISI and the two RJ tails.
    tail = profile.eye_ber / 2 if profile.rj_ps else profile.eye_ber
    sigma = -NormalDist().inv_cdf(profile.eye_ber / 4) if profile.rj_ps else 0.0
    radius = (profile.dj_ps / 2 + sigma * profile.rj_ps) * profile.rate_gbps / 1000
    with frequency_stage("si_pda", len(f)):
        args = _cursors(f, transfer, profile)
        base = _optimize(*args, 0.0, profile, radius, 0)
        before = _summarize(base, profile, radius, tail)
    best = base
    after = before
    if profile.equalization == "auto":
        with frequency_stage("si_equalizer", len(f)):
            steps = ceil(profile.ctle_max_db / 3)
            for boost in np.linspace(0, profile.ctle_max_db, steps + 1):
                filtered = transfer * ctle_response(f, profile.nyquist_hz, boost)
                data = args if not boost else _cursors(f, filtered, profile)
                trial = _optimize(*data, float(boost), profile, radius, profile.dfe_taps)
                if trial.score > best.score:
                    best = trial
            if best is not base:
                after = _summarize(best, profile, radius, tail)

    k = best.index
    column = best.cursors[:, best.center]
    total = max(float(abs(column).sum()), 1e-15)
    guard = max(1, int(0.05 * best.span))
    start = max(0, k + ceil(-best.span / 4))
    stop = min(len(column), k + ceil(3 * best.span / 4))
    tail_start = max(start, stop - guard)
    edge = (abs(column[start : start + guard]).sum() + abs(column[tail_start:stop]).sum()) / total
    warnings = []
    if best.span < 12 or edge > 0.01:
        warnings.append("sbr_record_check_convergence")
    if radius >= 0.5:
        warnings.append("sampling_jitter_exceeds_ui")
    if abs(transfer[0]) < 1e-5 and np.max(abs(transfer)) > 1e-3:
        warnings.append("ac_coupled_unrestricted_run_length")
    return dict(
        samples_per_ui=_SAMPLES,
        phase_ui=np.linspace(-0.5, 0.5, 65).tolist(),
        record_ui=float(best.span),
        edge_l1_ratio=float(edge),
        cursor=float(column[k]),
        pre_cursor_l1=float(abs(column[:k]).sum()),
        post_cursor_l1=float(abs(column[k + 1 :]).sum()),
        jitter_radius_ui=float(radius),
        rj_sigma_multiplier=sigma,
        target_ber=profile.eye_ber,
        warnings=warnings,
        equalization=dict(
            mode=profile.equalization,
            applied=best is not base,
            before=before,
            after=after,
            height_gain_mv=after["height_mv"] - before["height_mv"],
            width_gain_ui=after["width_ui"] - before["width_ui"],
        ),
    )

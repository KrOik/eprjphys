"""Closed-loop load-step response using periodic, band-limited convolution."""

import numpy as np


def scope_filter(f_hz):
    return 1 / (1 + 1j * np.asarray(f_hz) / 20e6)


def closed_loop(f, z, bandwidth_hz, phase_margin_deg=60, load_line_ohm=0):
    if bandwidth_hz <= 0 or not 0 < phase_margin_deg < 90 or load_line_ohm < 0:
        raise ValueError("Invalid loop compensation")
    # Integral feedback with a high-frequency pole, unity gain at crossover.
    s = 1j * np.asarray(f) / bandwidth_hz
    angle = np.deg2rad(90 - phase_margin_deg)
    inverse_loop = s * (1 + s * np.tan(angle)) * np.cos(angle)
    return (z * inverse_loop + load_line_ohm) / (1 + inverse_loop)


def step_response(f, z, step_a, slew_a_per_us, bandwidth_hz, phase_margin_deg=60, load_line_ohm=0):
    if min(abs(step_a), slew_a_per_us, bandwidth_hz) <= 0:
        raise ValueError("Step, slew rate and bandwidth must be nonzero")
    rise = abs(step_a) / slew_a_per_us * 1e-6
    hold = max(2 / bandwidth_hz, 2 * rise)
    period = 2 * (hold + rise)
    sample_rate = max(4 / rise, 2 * f[-1])
    if period * sample_rate <= 524288:
        n = int(2 ** np.ceil(np.log2(max(period * sample_rate, 4096))))
        time = np.arange(n) * period / n
        current = step_a * (
            np.clip((time - hold * 0.5) / rise, 0, 1)
            - np.clip((time - 1.5 * hold - rise) / rise, 0, 1)
        )
        freq = np.fft.rfftfreq(n, period / n)
        spectrum = np.fft.rfft(current) * _transfer(
            freq, f, z, bandwidth_hz, phase_margin_deg, load_line_ohm
        )
        waves = [np.fft.irfft(spec) for spec in (spectrum, spectrum * scope_filter(freq))]
        samples_per_rise = rise * n / period
    else:
        time, current, waves, samples_per_rise = _multirate_step(
            f, z, step_a, rise, hold, period, bandwidth_hz, phase_margin_deg, load_line_ohm
        )
    # Timestamp peak samples themselves; a short spike must survive output thinning.
    n = len(time)
    ids = [np.arange(0, n, max(n // 2048, 1)), [n - 1]]
    blocks = np.array_split(np.arange(n), 512)
    for wave in waves:
        for func in (np.argmax, np.argmin):
            ids.append([block[func(wave[block])] for block in blocks])
    keep = np.unique(np.concatenate(ids))
    data = dict(
        time_us=(time[keep] * 1e6).tolist(),
        current_a=current[keep].tolist(),
        rise_s=rise,
        extrapolated=bool(1 / (np.pi * rise) > f[-1]),
        samples_per_rise=samples_per_rise,
    )
    for tag, wave in zip(("full", "scope"), waves, strict=True):
        data[tag] = dict(
            voltage_mv=wave[keep].tolist(),
            undershoot_mv=max(0.0, -wave.min()),
            overshoot_mv=max(0.0, wave.max()),
        )
    return data


def _transfer(freq, f, z, bandwidth_hz, phase_margin_deg, load_line_ohm):
    # Preserve ESL above the sweep, but do not extrapolate a constant phase to DC.
    interp = np.interp(freq, f, z.real) + 1j * freq * np.interp(freq, f, z.imag / f)
    return -1000 * closed_loop(freq, interp, bandwidth_hz, phase_margin_deg, load_line_ohm)


def _lowpass(freq, fs):
    # Smooth complementary windows: pass to fs/8, stop at fs/4, below Nyquist.
    x = np.clip(8 * freq / fs - 1, 0, 1)
    return (1 + np.cos(np.pi * x)) / 2


def _multirate_step(f, z, step_a, rise, hold, period, bw, pm, load_line):
    """Long-period low band + successively shorter, local high-band edge responses.

    Split the *transfer function*, not two independent peak estimates. All
    bands are summed at common physical timestamps before reporting extrema.
    A windowed high-pass step is local: DC belongs only to the long-period FFT.
    """
    n = 65536
    fs = n / period
    desired = max(16 / rise, 4 * f[-1])
    events = (hold / 2, 1.5 * hold + rise)
    freq = np.fft.rfftfreq(n, 1 / fs)
    w = 2 * np.pi * freq[1:]
    # Two ramps of equal and opposite slope, separated by half the period.
    spec = np.full(len(freq), step_a / 2, dtype=complex)
    spec[1:] = (
        step_a
        / period
        * np.exp(-1j * w * (events[0] + rise / 2))
        * np.sinc(freq[1:] * rise)
        * (-np.expm1(-1j * w * period / 2))
        / (1j * w)
    )
    spec *= n * _lowpass(freq, fs) * _transfer(freq, f, z, bw, pm, load_line)
    base_time = np.arange(n + 1) / fs
    base = [np.fft.irfft(x) for x in (spec, spec * scope_filter(freq))]
    stamps = [base_time[:-1]]
    bands = []
    while fs < desired:
        fast = min(16 * fs, desired)
        freq = np.fft.rfftfreq(n, 1 / fast)
        hi = 1.0 if fast == desired else _lowpass(freq, fast)
        filt = (hi - _lowpass(freq, fs)) * _transfer(freq, f, z, bw, pm, load_line)
        w = 2 * np.pi * freq[1:]
        spec = np.zeros(len(freq), dtype=complex)
        if rise <= n / fast / 8:
            # Isolated ramped step. Pair the nearby corners analytically,
            # avoiding cancellation even when neither fits on the slow grid.
            spec[1:] = step_a * np.exp(-1j * w * rise / 2) * np.sinc(freq[1:] * rise) / (1j * w)
            corners = ((events[0], 1), (events[1], -1))
        else:
            # For a long ramp only its two slope changes have high frequencies.
            spec[1:] = -step_a / (rise * w * w)
            corners = (
                (events[0], 1),
                (events[0] + rise, -1),
                (events[1], -1),
                (events[1] + rise, 1),
            )
        spec *= fast * filt
        local = (np.arange(n) - n // 2) / fast
        pulse = [np.fft.fftshift(np.fft.irfft(y)) for y in (spec, spec * scope_filter(freq))]
        for start, sign in corners:
            t = start + local
            # At the rare first partial octave, supports can straddle t=0.
            stamps.append(t % period)
            bands.append((start, sign, local, pulse))
        fs = fast

    time = np.unique(np.concatenate(stamps))
    waves = [np.interp(time, base_time, np.r_[y, y[0]]) for y in base]
    for start, sign, local, pulse in bands:
        for shift in (-period, 0.0, period):
            a, b = np.searchsorted(
                time, (start + shift + local[0], start + shift + local[-1]), side="left"
            )
            if b <= a:
                continue
            t = time[a:b] - (start + shift)
            for wave, y in zip(waves, pulse, strict=True):
                wave[a:b] += sign * np.interp(t, local, y)
    current = step_a * (
        np.clip((time - events[0]) / rise, 0, 1) - np.clip((time - events[1]) / rise, 0, 1)
    )
    return time, current, waves, rise * fs

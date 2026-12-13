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
    n = int(2 ** np.ceil(np.log2(np.clip(period * max(4 / rise, 2 * f[-1]), 4096, 524288))))
    time = np.arange(n) * period / n
    pulse = np.clip((time - hold * 0.5) / rise, 0, 1) - np.clip(
        (time - 1.5 * hold - rise) / rise, 0, 1
    )
    current = step_a * pulse
    freq = np.fft.rfftfreq(n, period / n)
    # Preserve series ESL above the sweep and avoid extrapolating a constant phase to DC.
    interp = np.interp(freq, f, z.real) + 1j * freq * np.interp(freq, f, z.imag / f)
    spectrum = (
        -1000
        * np.fft.rfft(current)
        * closed_loop(freq, interp, bandwidth_hz, phase_margin_deg, load_line_ohm)
    )
    waves = [np.fft.irfft(spec) for spec in (spectrum, spectrum * scope_filter(freq))]
    # Keep local extrema of both signals even when the rise is very short.
    ids = [np.arange(0, n, max(n // 2048, 1))]
    for wave in waves:
        chunks = wave.reshape(512, -1)
        for func in (np.argmax, np.argmin):
            ids.append(func(chunks, axis=1) + np.arange(len(chunks)) * chunks.shape[1])
    keep = np.unique(np.concatenate(ids))
    data = dict(
        time_us=(time[keep] * 1e6).tolist(),
        current_a=current[keep].tolist(),
        rise_s=rise,
        extrapolated=bool(1 / (np.pi * rise) > f[-1]),
        samples_per_rise=rise * n / period,
    )
    for tag, wave in zip(("full", "scope"), waves, strict=True):
        data[tag] = dict(
            voltage_mv=wave[keep].tolist(),
            undershoot_mv=max(0.0, -wave.min()),
            overshoot_mv=max(0.0, wave.max()),
        )
    return data

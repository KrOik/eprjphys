"""Frequency-domain channel, matched-load TDR, and linear NRZ eye."""

from dataclasses import asdict, dataclass, replace

import numpy as np

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.interface_profiles import GENERIC
from eprjphys.core.touchstone import parse_touchstone

from .frequency_stage import frequency_stage
from .si_eye import receiver_eye
from .si_line_rlgc import (
    MIX,
    cascade,
    distributed,
    line_abcd,
    modal_network,
    scattering,
    series,
    series_shunt,
    shunt,
)
from .si_via_ladder import plate_impedance


def chain_abcd(f, elements, sections=None):
    """Tree Schur reduction. Each tap stamps its driving-point admittance at its junction."""
    s = 2j * np.pi * f

    def line_matrix(line):
        # Same frequency samples and cross-section, independent of length.
        # Preserve every segment and the order of matrix multiplication.
        if sections is None:
            return line_abcd(f, line)
        key = replace(line, length_mm=0)
        if key not in sections:
            if len(sections) >= 64:
                sections.clear()
            sections[key] = series_shunt(f, line)
        return distributed(*sections[key], line.length_mm * 0.001)

    result = np.broadcast_to(np.eye(2), (len(f), 2, 2))
    for kind, p in elements:
        if kind == "line":
            m = line_matrix(p)
        elif kind in ("tap", "stub"):
            branch = chain_abcd(f, p, sections) if kind == "tap" else line_matrix(p)
            m = shunt(branch[:, 1, 0] / branch[:, 0, 0])
        elif kind == "cap":
            m = shunt(s * p)
        elif kind == "plate":
            m = series(plate_impedance(f, *p))
        elif kind == "res":
            m = series(p)
        elif kind == "ind":
            m = series(s * p)
        elif kind == "block":
            m = series(1 / (s * p + 1e-25))
        else:
            raise ValueError(f"Unsupported primitive {kind}")
        result = result @ m
    return result


def external_network(f, item, n, ref):
    if item.get("touchstone"):
        freq, s = parse_touchstone(item["touchstone"], n, scattering_ref=ref)
        if s.shape[-1] != n:
            raise ValueError("Connector port count mismatch")
        if f[-1] > freq[-1] * 1.00001:
            raise ValueError("Touchstone does not cover analysis bandwidth")
        return np.array([np.interp(f, freq, col) for col in s.reshape(len(s), -1).T]).T.reshape(
            len(f), n, n
        )
    loss = float(item.get("loss_db", 0))
    delay = float(item.get("delay_ps", 0))
    if min(loss, delay) < 0:
        raise ValueError("Cable loss and delay must be nonnegative")
    h = 10 ** (-loss / 20) * np.exp(-2j * np.pi * f * delay * 1e-12)
    return np.roll(np.eye(n), n // 2, axis=1) * h[:, None, None]


def lane_scattering(f, lane, ref=50.0, connector_ends=()):
    sections = {}
    if lane.sections is not None:
        with frequency_stage("si_mixed_mode", len(f)):
            result = None
            for section in lane.sections:
                modes = [scattering(chain_abcd(f, m, sections), ref) for m in section.chains]
                stage = modal_network(*modes, basis=section.basis)
                result = stage if result is None else cascade(result, stage)
            if result is None:
                raise ValueError("Empty coupled path")
    else:
        # Legacy hand-built odd/even networks may still supply a matched skew tail.
        modes = [scattering(chain_abcd(f, m, sections), ref) for m in lane.modes]
        result = modes[0]
        if len(modes) == 2:
            result = modal_network(*modes)
            # Matched output tail accounts for unequal pair lengths and mode conversion.
            phase = np.ones((len(f), 4), complex)
            phase[:, 3 if lane.skew_ps >= 0 else 2] = np.exp(
                -2j * np.pi * f * abs(lane.skew_ps) * 1e-12
            )
            result = phase[:, :, None] * result * phase[:, None, :]
    for end in connector_ends:
        ext = external_network(f, end, result.shape[-1], ref)
        result = cascade(ext, result) if end.get("side") == "input" else cascade(result, ext)
    return result


def terminated_transfer(f, matrix, ref, profile):
    """Batched port MNA in mixed coordinates, including reflected common-mode waves.

    Currents enter the network. Enforce (I-S)V = Zref (I+S)I and
    V + Zterm I = Vsource at all ports without inverting singular DC Y or Z.
    """
    n = matrix.shape[-1]
    eye = np.eye(n)
    term = np.full((len(f), n), profile.tx_ohm, dtype=complex)
    term[:, n // 2 :] = 1 / (1 / profile.rx_ohm + 2j * np.pi * f[:, None] * profile.rx_pf * 1e-12)
    system = np.empty((len(f), 2 * n, 2 * n), complex)
    system[:, :n, :n] = eye - matrix
    system[:, :n, n:] = -ref * (eye + matrix)
    system[:, n:, :n] = eye
    system[:, n:, n:] = term[:, :, None] * eye
    source = np.zeros((len(f), 2 * n, 1), complex)
    source[:, n, 0] = 2
    return np.linalg.solve(system, source)[:, n // 2, 0]


def prbs7():
    state = 127
    bits = []
    for _ in range(127):
        bits.append(state & 1)
        state = ((state << 1) & 127) | (((state >> 6) ^ (state >> 5)) & 1)
    return np.array(bits)


def db(x):
    return 20 * np.log10(np.maximum(abs(x), 1e-15))


def _eye(f, transfer, profile):
    samples = 64
    ui = 1e-9 / profile.rate_gbps
    bits = prbs7()
    pattern = np.repeat(bits - 0.5, samples)
    freq = np.fft.rfftfreq(len(pattern), ui / samples)
    response = np.interp(freq, f, transfer, right=0)
    rise = np.exp(-0.5 * (2 * np.pi * freq * profile.rise_ps * 1e-12 / 2.563) ** 2)
    # Circular pulse superposition over one exact PRBS period. No zero-padding transient.
    y = np.fft.irfft(np.fft.rfft(pattern) * response * rise) * profile.swing_mv
    traces = y.reshape(127, samples)
    # Recover whole-UI flight time by correlating against the actual PRBS.
    # Sorting on received amplitude would hide bit errors in closed eyes.
    correlations = np.fft.ifft(
        np.conj(np.fft.fft(bits - bits.mean()))[:, None] * np.fft.fft(traces, axis=0), axis=0
    ).real
    lag, _ = np.unravel_index(correlations.argmax(), correlations.shape)
    hi = np.roll(bits, lag).astype(bool)
    opening = traces[hi].min(axis=0) - traces[~hi].max(axis=0)
    center = int(opening.argmax())
    centered = np.roll(y, samples // 2 - center).reshape(127, samples)
    floor = centered[hi].min(axis=0)
    ceiling = centered[~hi].max(axis=0)
    gap = floor - ceiling
    threshold = profile.min_eye_mv
    left = np.where(gap[:32] < threshold)[0]
    right = np.where(gap[32:] < threshold)[0]
    width = (32 + (right[0] if len(right) else 32) - (1 + left[-1] if len(left) else 0)) / samples
    if gap[32] < threshold:
        width = 0
    return dict(
        height_mv=float(max(0, gap[32])),
        width_ui=float(width),
        width_ps=float(width * ui * 1e12),
        high_mv=floor.tolist(),
        low_mv=ceiling.tolist(),
        traces_mv=centered[:24].tolist(),
    )


def _time(f, reflection, transfer, profile, ref, flight, block_f=None, pair=False):
    # The positive launch delay contains the Gaussian edge within the FFT record.
    sigma = profile.rise_ps * 1e-12 / 2.563
    launch = 6 * sigma
    win = np.exp(-0.5 * (2 * np.pi * f * sigma) ** 2 - 2j * np.pi * f * launch)
    n = 8 * (len(f) - 1)
    t = np.arange(n) / (n * f[1])

    def impulse(h, tau=None):
        if not tau or tau * f[1] < 0.025:
            return np.fft.irfft(h * win, n)
        # De-embed a sub-bin AC-coupling pole before the periodic transform.
        # Restore its long exponential tail via a causal zero-state recurrence.
        hp = 2j * np.pi * f[1:] * tau
        base = h.copy()
        base[1:] *= (1 + hp) / hp
        base[0] = base[1].real
        x = np.fft.irfft(base * win, n)
        pole = np.exp(-t[1] / tau)
        weight = np.exp(-t / tau)
        return (1 + pole) / 2 * weight * np.cumsum(np.diff(x, prepend=0) / weight)

    if block_f:
        rho = np.cumsum(
            impulse(np.ones_like(reflection))
            - impulse(1 - reflection, 2 * ref * block_f / (2 if pair else 1))
        )
    else:
        rho = np.cumsum(impulse(reflection))
    through = impulse(transfer, block_f * (profile.tx_ohm + profile.rx_ohm) if block_f else None)
    peak = max(abs(through).max(), 1e-15)
    precursor = float(np.max(abs(through[t < flight]), initial=0) / peak)
    step = np.cumsum(through)
    z = ref * (1 + rho) / np.maximum(1 - rho, 1e-8)
    keep = np.flatnonzero(t < min(t[-1] / 2, max(4 * flight + 3 * launch, 20 * sigma, 2e-9)))
    keep = keep[:: max(1, len(keep) // 600)]
    return dict(
        time_ps=(t[keep] * 1e12).tolist(),
        rho=rho[keep].tolist(),
        z_ohm=z[keep].tolist(),
        step=step[keep].tolist(),
        launch_ps=launch * 1e12,
        flight_ps=flight * 1e12,
        precursor_ratio=precursor,
    )


def _band_peak(f, value, nyquist):
    """Worst signed magnitude in the screening band, including both endpoints."""
    upper = min(f[-1], nyquist)
    lower = max(f[0], 0.1 * nyquist)
    if lower > upper:
        return None, None
    grid = np.r_[lower, f[(f > lower) & (f < upper)], upper]
    magnitudes = np.interp(grid, f, abs(value))
    i = int(magnitudes.argmax())
    return float(db(magnitudes[i])), float(grid[i])


def conversion_budget(f, mixed, profile):
    """Sxyij: first mode/port is response, second is stimulus."""
    nyquist = profile.nyquist_hz
    summary = dict(
        order=["d1", "c1", "d2", "c2"],
        **tags("mixed_mode", "estimate", "Power-normalized mixed S parameters"),
        band_hz=[max(0.1 * nyquist, f[0]), min(nyquist, f[-1])],
        nyquist_covered=bool(f[0] <= nyquist <= f[-1]),
        sdd21_db=(
            float(np.interp(nyquist, f, db(mixed[:, 2, 0]))) if f[0] <= nyquist <= f[-1] else None
        ),
        sdd11_db=_band_peak(f, mixed[:, 0, 0], nyquist)[0],
    )
    for key, row, col, limit in (
        ("scd21", 3, 0, profile.max_scd21_db),
        ("sdc21", 2, 1, profile.max_sdc21_db),
    ):
        if not np.isfinite(limit):
            raise ValueError("Mode-conversion budgets must be finite")
        peak, freq = _band_peak(f, mixed[:, row, col], nyquist)
        summary[key + "_db"] = peak
        summary[key + "_peak_hz"] = freq
        summary["max_" + key + "_db"] = limit
        summary[key + "_pass"] = bool(peak <= limit) if summary["nyquist_covered"] else None
    return summary


def _trace_impedance(lane, pair):
    if lane.sections is None:
        return [p.z0_ohm * (2 if pair else 1) for k, p in lane.modes[0] if k == "line"]
    values = []
    for section in lane.sections:
        if section.basis is None:
            # Without a shared cross-section, screen each leg against Zdiff / 2.
            values.extend(2 * p.z0_ohm for leg in section.chains for k, p in leg if k == "line")
        elif section.chains[0][0][0] == "line":
            z = [leg[0][1].z0_ohm for leg in section.chains]
            weights = (section.basis @ np.array([1.0, -1.0])) ** 2
            values.append(float(weights @ z))
    return values


@dataclass(slots=True)
class ChannelResponse:
    """Committed, lane-specific state on one exact frequency grid."""

    profile: object
    matrix: np.ndarray
    transfer: np.ndarray
    result: dict


def _receiver_params(p):
    # The eye masks also drive optimizer ranking and contour crossings.
    return (
        p.rate_gbps,
        p.rise_ps,
        p.swing_mv,
        p.min_eye_mv,
        p.min_eye_ui,
        p.eye_ber,
        p.rj_ps,
        p.dj_ps,
        p.equalization,
        p.ctle_max_db,
        p.dfe_taps,
        p.dfe_limit,
    )


def analyze_channel(
    lane,
    profile=GENERIC,
    *,
    points=1025,
    f_max_hz=None,
    ref=50.0,
    connector_ends=(),
    spectrum=True,
    _previous=None,
    _keep=False,
    _receiver=None,
    _array_spectrum=False,
):
    if profile.rate_gbps <= 0 or profile.rise_ps <= 0:
        raise ValueError("Rate and rise time must be positive")
    nyquist = profile.nyquist_hz
    limit = f_max_hz or max(5 * nyquist, 1.5e12 / profile.rise_ps)
    if (
        not 33 <= points <= 32769
        or not nyquist <= limit <= 1e12
        or not np.isfinite(ref)
        or ref <= 0
    ):
        raise ValueError("Check spectrum bounds and reference impedance")
    f = np.linspace(0, limit, points)
    # The caller checks route, reference, connectors and grid options. A profile
    # may independently change the grid, even when points did not change.
    old = _previous
    if old is not None and (
        old.profile.rate_gbps != profile.rate_gbps or old.profile.rise_ps != profile.rise_ps
    ):
        old = None
    if old is None:
        s = lane_scattering(f, lane, ref, connector_ends)
        m = MIX @ s @ MIX.T if s.shape[-1] == 4 else s
        singular = float(np.linalg.svd(s, compute_uv=False).max())
    else:
        m = old.matrix
        singular = old.result["max_singular_value"]
    pair = m.shape[-1] == 4
    two = m[:, ::2, ::2] if pair else m
    a, c = two[:, 0, 0], two[:, 1, 0]
    flight = min(sum(p.delay_s for k, p in chain if k == "line") for chain in lane.modes)
    same_load = old is not None and all(
        getattr(old.profile, k) == getattr(profile, k) for k in ("tx_ohm", "rx_ohm", "rx_pf")
    )
    if same_load:
        h, time = old.transfer, old.result["tdr"]
    else:
        h = terminated_transfer(f, m, ref, profile)
        inverse_cap = sum(1 / p for k, p in lane.modes[0] if k == "block")
        time = _time(
            f,
            a,
            h,
            profile,
            ref * (2 if pair else 1),
            flight,
            1 / inverse_cap if inverse_cap else None,
            pair,
        )
    if _receiver is not None and _receiver[0] is not None:
        eye = _receiver[0]
    elif same_load and (old.profile.min_eye_mv, old.profile.swing_mv) == (
        profile.min_eye_mv,
        profile.swing_mv,
    ):
        eye = old.result["eye"]
    else:
        eye = _eye(f, h, profile)
    if same_load and _receiver_params(profile) == _receiver_params(old.profile):
        sbr, equalization = old.result["sbr"], old.result["equalization"]
    else:
        sbr = _receiver[1] if _receiver is not None else receiver_eye(f, h, profile)
        equalization = sbr.pop("equalization")
    decision = equalization["after"]
    screened = decision if profile.equalization == "auto" else eye
    il = old.result["insertion_loss_db"] if old else -float(np.interp(nyquist, f, db(c)))
    rl = old.result["return_loss_db"] if old else -_band_peak(f, a, nyquist)[0]
    tests = dict(
        insertion_loss=il <= profile.max_loss_db,
        return_loss=rl >= profile.min_return_db,
        skew=abs(lane.skew_ps) <= profile.max_skew_ps,
        eye_height=screened["height_mv"] >= profile.min_eye_mv,
        eye_width=screened["width_ui"] >= profile.min_eye_ui,
        passive=singular <= 1 + 1e-9,
        causal_screen=time["precursor_ratio"] < 0.01,
    )
    target = profile.target_zdiff_ohm if pair else profile.target_z0_ohm
    trace_z = _trace_impedance(lane, pair)
    if target and trace_z:
        tests["impedance"] = all(
            abs(z - target) <= target * profile.tolerance_pct / 100 for z in trace_z
        )
    warnings = [*lane.warnings, *sbr["warnings"]]
    if profile.rj_ps or profile.dj_ps:
        tests["jitter_eye_height"] = decision["height_mv"] >= profile.min_eye_mv
        tests["jitter_eye_width"] = decision["width_ui"] >= profile.min_eye_ui
    if pair:
        mixed = conversion_budget(f, m, profile)
        mixed["coupled_sections"] = sum(s.basis is not None for s in lane.sections or [])
        mixed["physical_sections"] = sum(s.basis is None for s in lane.sections or [])
        mixed["differential_ref_ohm"] = 2 * ref
        mixed["common_ref_ohm"] = ref / 2
        tests.update(scd21=mixed["scd21_pass"], sdc21=mixed["sdc21_pass"])
        if not tests["scd21"]:
            warnings.append("emi_common_mode_conversion")
        if not tests["sdc21"]:
            warnings.append("differential_mode_distortion")
    if not target or not trace_z:
        warnings.append("no_impedance_target_or_traces")
    if flight * 4 + profile.rise_ps * 4e-12 >= 1 / f[1]:
        warnings.append("increase_frequency_points")
    if profile == GENERIC:
        warnings.append("assumed_profile")
    verdict = "FAIL" if not all(tests.values()) else "WARN" if warnings else "PASS"
    result = dict(
        nets=lane.nets,
        profile=asdict(profile),
        nyquist_hz=nyquist,
        skew_ps=lane.skew_ps,
        insertion_loss_db=il,
        return_loss_db=rl,
        max_singular_value=singular,
        tests=tests,
        trace_impedance_ohm=[min(trace_z), max(trace_z)] if trace_z else None,
        verdict=verdict,
        warnings=warnings,
        tdr=time,
        eye=eye,
        sbr=sbr,
        equalization=equalization,
        eye_screen="pda" if profile.equalization == "auto" else "prbs7",
        route=lane.route,
        vias=lane.vias,
        **tags("linear_channel", "estimate", profile.standard, "Linear screening budgets"),
    )
    if pair:
        result.update(mixed_mode=mixed, partner_route=lane.partner_route)
    if spectrum:

        def ri(x):
            values = np.column_stack([x.real, x.imag])
            return values if _array_spectrum else values.tolist()

        data = dict(frequency_hz=f if _array_spectrum else f.tolist(), h=ri(h))
        if pair:
            for i, out in enumerate("dcdc"):
                for j, stim in enumerate("dcdc"):
                    key = f"s{out}{stim}{1 + i // 2}{1 + j // 2}"
                    data[key] = ri(m[:, i, j])
        else:
            data.update(s11=ri(a), s21=ri(c))
        result["spectrum"] = data
    if _keep:
        return ChannelResponse(profile, m, np.ascontiguousarray(h), result)
    return result

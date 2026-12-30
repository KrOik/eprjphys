"""Multi-harmonic nonsinusoidal AC copper loss solver (analytical 1D & 2D MQS FEM).

Computes exact analytical Fourier harmonic spectra for power-electronics waveforms
(triangular ripple, trapezoidal switched pulse, square, sine, or custom spectrum),
verifies Parseval RMS energy conservation, evaluates frequency-dependent AC resistance
across harmonics ``k * f_sw`` (via exact 1D skin-effect or real 2D MQS eddy-current FEM
from ``foil_ac_2d``), and returns total loss ``P_total``, effective factor ``F_eff``,
and per-harmonic loss contributions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

MU0 = 4.0e-7 * math.pi
RHO_CU_20C = 1.7241e-8
ALPHA_CU_PER_K = 0.00393

WaveformKind = Literal["triangular", "trapezoidal", "square", "sine", "custom"]
FoilMode = Literal["analytical_1d", "fem_2d"]


def _sinc_pi(x: float) -> float:
    """Normalized sinc(x) = sin(pi * x) / (pi * x)."""
    if abs(x) < 1.0e-12:
        return 1.0
    return math.sin(math.pi * x) / (math.pi * x)


def compute_waveform_harmonics(
    waveform: WaveformKind,
    *,
    i_dc_a: float = 0.0,
    i_peak_a: float = 1.0,
    f_sw_hz: float = 500.0e3,
    duty_cycle: float = 0.5,
    rise_frac: float = 0.02,
    n_harmonics: int = 15,
    custom_harmonics: Sequence[tuple[int, float]] | None = None,
) -> dict[str, Any]:
    """Return exact Fourier RMS harmonic spectrum and Parseval energy-capture check."""
    if waveform != "custom":
        validate_positive_finite(f_sw_hz, "f_sw_hz")
    if not (math.isfinite(i_dc_a) and math.isfinite(i_peak_a) and i_peak_a >= 0.0):
        raise ValueError("i_dc_a must be finite and i_peak_a must be finite >= 0")
    if not (0.0 < duty_cycle < 1.0):
        raise ValueError("duty_cycle must be strictly in (0, 1)")
    if not (0.0 <= rise_frac < 0.5 * min(duty_cycle, 1.0 - duty_cycle)):
        raise ValueError("rise_frac must be in [0, 0.5 * min(D, 1 - D))")
    k_max = max(0, int(n_harmonics))

    harmonics: list[dict[str, float]] = []
    if waveform == "sine":
        # i(t) = i_dc + i_peak * sin(2*pi*f*t)
        i_rms_exact = math.sqrt(i_dc_a * i_dc_a + 0.5 * i_peak_a * i_peak_a)
        dc_eff = i_dc_a
        if i_peak_a > 0.0 and k_max >= 1:
            harmonics.append(
                {"order": 1.0, "freq_hz": float(f_sw_hz), "i_rms_a": i_peak_a / math.sqrt(2.0)}
            )
    elif waveform == "triangular":
        # Asymmetric CCM inductor current centered at i_dc with peak-to-peak = 2 * i_peak.
        # Exact analytical RMS of zero-mean triangle is i_peak / sqrt(3).
        d = float(duty_cycle)
        i_rms_exact = math.sqrt(i_dc_a * i_dc_a + (i_peak_a * i_peak_a) / 3.0)
        dc_eff = i_dc_a
        for k in range(1, k_max + 1):
            # |c_k| = (i_peak / (pi^2 * k^2 * D * (1 - D))) * |sin(pi * k * D)|
            c_mag = (
                i_peak_a
                * abs(math.sin(math.pi * k * d))
                / (math.pi * math.pi * k * k * d * (1.0 - d))
            )
            # Single-sided RMS = sqrt(2) * |c_k|
            harmonics.append(
                {
                    "order": float(k),
                    "freq_hz": float(k * f_sw_hz),
                    "i_rms_a": math.sqrt(2.0) * c_mag,
                }
            )
    elif waveform == "square":
        # Unipolar rectangular pulse of amplitude i_peak and duty D, plus optional i_dc.
        d = float(duty_cycle)
        dc_eff = i_dc_a + i_peak_a * d
        i_rms_exact = math.sqrt(
            i_dc_a * i_dc_a + 2.0 * i_dc_a * i_peak_a * d + i_peak_a * i_peak_a * d
        )
        for k in range(1, k_max + 1):
            # Single-sided RMS = sqrt(2) * i_peak * D * |sinc(k * D)|
            i_k_rms = math.sqrt(2.0) * i_peak_a * d * abs(_sinc_pi(k * d))
            harmonics.append(
                {"order": float(k), "freq_hz": float(k * f_sw_hz), "i_rms_a": i_k_rms}
            )
    elif waveform == "trapezoidal":
        # Symmetric unipolar trapezoid of amplitude i_peak, flat-top + ramp half-height width D,
        # equal linear rise/fall fraction tr = rise_frac, plus optional i_dc.
        d = float(duty_cycle)
        tr = float(rise_frac)
        dc_eff = i_dc_a + i_peak_a * d
        # Exact mean square of unipolar trapezoid: i_peak^2 * (d - tr/3).
        mean_sq_pulse = i_peak_a * i_peak_a * max(0.0, d - tr / 3.0)
        i_rms_exact = math.sqrt(
            i_dc_a * i_dc_a + 2.0 * i_dc_a * i_peak_a * d + mean_sq_pulse
        )
        for k in range(1, k_max + 1):
            # Exact Fourier magnitude of trapezoid = i_peak * D * |sinc(k*D)| * |sinc(k*tr)|.
            i_k_rms = (
                math.sqrt(2.0)
                * i_peak_a
                * d
                * abs(_sinc_pi(k * d))
                * abs(_sinc_pi(k * tr))
            )
            harmonics.append(
                {"order": float(k), "freq_hz": float(k * f_sw_hz), "i_rms_a": i_k_rms}
            )
    elif waveform == "custom":
        if custom_harmonics is None:
            raise ValueError("custom_harmonics must be provided when waveform='custom'")
        dc_eff = i_dc_a
        ac_sq = 0.0
        for order, irms in custom_harmonics:
            if order < 1 or not math.isfinite(irms) or irms < 0.0:
                raise ValueError("custom_harmonics entries must have order >= 1 and i_rms >= 0")
            harmonics.append(
                {"order": float(order), "freq_hz": float(order * f_sw_hz), "i_rms_a": float(irms)}
            )
            ac_sq += float(irms) * float(irms)
        i_rms_exact = math.sqrt(dc_eff * dc_eff + ac_sq)
    else:
        raise ValueError(f"Unsupported waveform: {waveform!r}")

    i_rms_sq_trunc = dc_eff * dc_eff + sum(h["i_rms_a"] ** 2 for h in harmonics)
    i_rms_sq_exact = i_rms_exact * i_rms_exact
    capture_pct = (
        100.0 if i_rms_sq_exact <= 1.0e-30 else (i_rms_sq_trunc / i_rms_sq_exact) * 100.0
    )
    return {
        "waveform": waveform,
        "f_sw_hz": float(f_sw_hz),
        "duty_cycle": float(duty_cycle),
        "i_dc_eff_a": float(dc_eff),
        "i_rms_exact_a": float(i_rms_exact),
        "i_rms_truncated_a": float(math.sqrt(i_rms_sq_trunc)),
        "energy_capture_pct": float(capture_pct),
        "harmonics": harmonics,
    }


def _dowell_1d_rac_ratio(thickness_m: float, freq_hz: float, rho_ohm_m: float) -> float:
    """Exact 1D wide-foil single-sided (anti-symmetric return) AC/DC resistance ratio."""
    if freq_hz <= 0.0 or thickness_m <= 0.0:
        return 1.0
    delta = math.sqrt(rho_ohm_m / (math.pi * freq_hz * MU0))
    xi = thickness_m / delta
    if xi < 1.0e-4:
        return 1.0 + (4.0 / 45.0) * (xi**4)
    # Re[(1 + j) xi * coth((1 + j) xi)] = xi * (sinh(2xi) + sin(2xi)) / (cosh(2xi) - cos(2xi))
    if xi > 20.0:
        return float(xi)
    num = math.sinh(2.0 * xi) + math.sin(2.0 * xi)
    den = math.cosh(2.0 * xi) - math.cos(2.0 * xi)
    return float(xi * num / max(den, 1.0e-30))


def evaluate_harmonic_ac_copper_loss(
    waveform: WaveformKind,
    *,
    width_mm: float = 2.0,
    thickness_um: float = 70.0,
    gap_um: float = 200.0,
    i_dc_a: float = 0.0,
    i_peak_a: float = 1.0,
    f_sw_hz: float = 500.0e3,
    duty_cycle: float = 0.5,
    rise_frac: float = 0.02,
    n_harmonics: int = 15,
    temp_c: float = 25.0,
    foil_mode: FoilMode = "analytical_1d",
    cells_per_skin: float = 3.0,
    custom_harmonics: Sequence[tuple[int, float]] | None = None,
) -> dict[str, Any]:
    """Evaluate total multi-harmonic AC copper loss and effective ``F_eff = P_total / P_dc``."""
    w_m = validate_positive_finite(width_mm, "width_mm") * 1.0e-3
    t_m = validate_positive_finite(thickness_um, "thickness_um") * 1.0e-6
    validate_positive_finite(gap_um, "gap_um")
    rho = RHO_CU_20C * max(0.1, 1.0 + ALPHA_CU_PER_K * (float(temp_c) - 20.0))
    r_dc_ohm_m = rho / (w_m * t_m)

    spec = compute_waveform_harmonics(
        waveform,
        i_dc_a=i_dc_a,
        i_peak_a=i_peak_a,
        f_sw_hz=f_sw_hz,
        duty_cycle=duty_cycle,
        rise_frac=rise_frac,
        n_harmonics=n_harmonics,
        custom_harmonics=custom_harmonics,
    )

    p_dc_component = (spec["i_dc_eff_a"] ** 2) * r_dc_ohm_m
    p_total_dc_ref = (spec["i_rms_exact_a"] ** 2) * r_dc_ohm_m

    conductors_2d: tuple[Conductor2D, Conductor2D] | None = None
    if foil_mode == "fem_2d":
        t_mm = thickness_um * 1.0e-3
        g_mm = gap_um * 1.0e-3
        half_t_mm = 0.5 * t_mm
        zc_top_mm = 0.5 * g_mm + half_t_mm
        conductors_2d = (
            Conductor2D(
                name="hot",
                x_min_mm=-0.5 * width_mm,
                x_max_mm=0.5 * width_mm,
                z_min_mm=zc_top_mm - half_t_mm,
                z_max_mm=zc_top_mm + half_t_mm,
                role="signal",
                current_rms_a=1.0 + 0.0j,
                rho_ohm_m=rho,
            ),
            Conductor2D(
                name="return",
                x_min_mm=-0.5 * width_mm,
                x_max_mm=0.5 * width_mm,
                z_min_mm=-zc_top_mm - half_t_mm,
                z_max_mm=-zc_top_mm + half_t_mm,
                role="return",
                current_rms_a=-1.0 + 0.0j,
                rho_ohm_m=rho,
            ),
        )
    elif foil_mode != "analytical_1d":
        raise ValueError(f"Unsupported foil_mode: {foil_mode!r}")

    p_ac_sum = 0.0
    breakdown: list[dict[str, float]] = []
    for h in spec["harmonics"]:
        i_k = h["i_rms_a"]
        f_k = h["freq_hz"]
        if i_k <= 1.0e-15:
            rac_ratio = 1.0
            r_ac_k = r_dc_ohm_m
            p_k = 0.0
        elif foil_mode == "analytical_1d":
            rac_ratio = _dowell_1d_rac_ratio(t_m, f_k, rho)
            r_ac_k = r_dc_ohm_m * rac_ratio
            p_k = (i_k * i_k) * r_ac_k
        else:
            assert conductors_2d is not None
            res2d = solve_2d_eddy_cross_section(
                conductors_2d,
                frequency_hz=f_k,
                currents_rms_a=[1.0 + 0.0j, -1.0 + 0.0j],
                temp_c=temp_c,
                roughness_model="smooth",
                cells_per_skin=cells_per_skin,
                include_z_matrix=False,
                include_proximity_breakdown=False,
            )
            # Single conductor loss at 1 A RMS gives exact R_ac(f_k) [Ohm/m].
            r_ac_k = float(res2d["conductors"][0]["loss_w_m"])
            rac_ratio = r_ac_k / max(r_dc_ohm_m, 1.0e-30)
            p_k = (i_k * i_k) * r_ac_k
        p_ac_sum += p_k
        breakdown.append(
            {
                "order": h["order"],
                "freq_hz": f_k,
                "i_rms_a": i_k,
                "r_ac_ohm_m": float(r_ac_k),
                "rac_over_rdc": float(rac_ratio),
                "loss_w_m": float(p_k),
            }
        )

    p_total = p_dc_component + p_ac_sum
    # Compare truncated harmonic sum against truncated DC reference for clean F_eff >= 1.0.
    p_dc_trunc_ref = (spec["i_rms_truncated_a"] ** 2) * r_dc_ohm_m
    f_eff = (p_total / p_dc_trunc_ref) if p_dc_trunc_ref > 1.0e-30 else 1.0

    # For Parseval residual reporting, also add uncaptured high-order RMS tail at R_dc.
    tail_sq = max(0.0, spec["i_rms_exact_a"] ** 2 - spec["i_rms_truncated_a"] ** 2)
    p_total_with_tail = p_total + tail_sq * r_dc_ohm_m

    provenance = PhysicsProvenance(
        model_basis="numerical" if foil_mode == "fem_2d" else "analytical",
        governing_equation=(
            "Fourier_Harmonic_Superposition_over_2D_MQS_FEM"
            if foil_mode == "fem_2d"
            else "Fourier_Harmonic_Superposition_over_1D_Wide_Foil_Skin_Effect"
        ),
        material_basis="nominal_assumed",
        validity_bounds=(
            f"waveform={waveform}, foil_mode={foil_mode}, n_harmonics={n_harmonics}",
            f"parseval_energy_capture={spec['energy_capture_pct']:.3f}%",
        ),
        failure_conditions=(
            "Linear superposition ignores temperature feedback inside individual harmonics",
            "1D wide-foil mode omits edge crowding when width < 20 * (thickness + gap)",
        ),
        confidence_level="verified" if spec["energy_capture_pct"] >= 99.0 else "screen_only",
    ).to_dict()

    return {
        "waveform": waveform,
        "foil_mode": foil_mode,
        "model_basis": provenance["model_basis"],
        "confidence_level": provenance["confidence_level"],
        "r_dc_ohm_m": float(r_dc_ohm_m),
        "i_dc_eff_a": spec["i_dc_eff_a"],
        "i_rms_exact_a": spec["i_rms_exact_a"],
        "i_rms_truncated_a": spec["i_rms_truncated_a"],
        "energy_capture_pct": spec["energy_capture_pct"],
        "p_dc_loss_w_m": float(p_dc_component),
        "p_ac_loss_w_m": float(p_ac_sum),
        "p_total_w_m": float(p_total),
        "p_total_with_tail_w_m": float(p_total_with_tail),
        "p_dc_ref_exact_w_m": float(p_total_dc_ref),
        "f_eff": float(f_eff),
        "harmonics": breakdown,
        "provenance": provenance,
    }


__all__ = ["compute_waveform_harmonics", "evaluate_harmonic_ac_copper_loss"]

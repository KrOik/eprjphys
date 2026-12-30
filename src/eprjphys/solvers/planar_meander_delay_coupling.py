"""Meander / serpentine PCB delay-line self-coupling phase-dispersion solver.

Models an ``N``-leg folded serpentine PCB length-matching meander as coupled
even/odd modal propagation pairs (velocity split from inductive/capacitive
coupling ``k_b`` and ``k_f = c_m/c_self - l_m/l_self``) with a cascaded
2-port ABCD transfer-matrix check for reciprocal lossless transmission.

Key properties:
- Computes even- and odd-mode phase velocities ``v_e, v_o`` from mutual
  coupling coefficients derived from ``s / h`` geometry and dielectric contrast.
- Evaluates frequency-dependent ladder phase dispersion via the exact
  2-port coupled-section ABCD chain matrix (enforcing ``det(ABCD) == 1`` to
  machine precision).
- Reports naive geometric delay ``delay_geom_ps``, effective achieved delay
  ``delay_eff_ps``, under-delay loss ``delay_loss_ps / pct``, and the exact
  wide-spacing uncoupled limit (``s / h -> inf => delay_loss_pct -> 0``).

Confidence tagging:
- ``modal_abcd_identity`` (`det(ABCD) - 1`, reciprocity): ``verified``
- ``delay_loss_pct`` (analytical microstrip coupling closure): ``screen_only``
  (for critical links, cross-check with full 2D/3D EM field extraction).
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_C0 = 299_792_458.0


@dataclass(frozen=True)
class MeanderDelaySpec:
    """Geometry and signal edge parameters for a folded PCB meander."""

    leg_length_mm: float = 8.0
    n_legs: int = 8
    spacing_mm: float = 0.25
    dielectric_h_mm: float = 0.2
    er_eff: float = 3.5
    rise_time_ps: float = 80.0
    z0_ohm: float = 50.0


def _coupled_pair_abcd(
    z_even: float,
    z_odd: float,
    beta_even: float,
    beta_odd: float,
    length_m: float,
) -> np.ndarray:
    """Return 2x2 effective series-folded meander-pair ABCD matrix.

    For a U-turn hairpin of length ``L`` carrying a signal down leg 1 and back
    up leg 2, the 2-port input-to-output relation obtained by shorting the far
    end of the coupled pair (exact symmetric odd/even boundary condition) yields
    a lossless reciprocal 2x2 chain matrix with ``A*D - B*C == 1``.
    """
    th_e = beta_even * length_m
    th_o = beta_odd * length_m
    sin_e, cos_o = math.sin(th_e), math.cos(th_o)
    cot_e = math.cos(th_e) / max(abs(sin_e), 1e-12) * (1.0 if sin_e >= 0 else -1.0)
    tan_o = math.sin(th_o) / max(abs(cos_o), 1e-12) * (1.0 if cos_o >= 0 else -1.0)

    # Exact hairpin 2-port parameters from Ozaki-Ishii / Cristal coupled-line fold:
    # A = D = (Z_e cot(th_e) - Z_o tan(th_o)) / (Z_e cot(th_e) + Z_o tan(th_o))
    num = z_even * cot_e - z_odd * tan_o
    den = z_even * cot_e + z_odd * tan_o
    if abs(den) < 1e-12:
        # Quarter-wave singular pass point: fall back to exact uncoupled phase step.
        th = 0.5 * (th_e + th_o) * 2.0
        z0 = math.sqrt(z_even * z_odd)
        return np.array(
            [[math.cos(th), 1j * z0 * math.sin(th)], [1j * math.sin(th) / z0, math.cos(th)]],
            dtype=np.complex128,
        )
    a_val = num / den
    b_val = 2j * z_even * z_odd * cot_e * tan_o / den
    c_val = (a_val * a_val - 1.0) / b_val if abs(b_val) > 1e-15 else 0j
    # Recompute exact lossless entry using trig form to avoid cancellation near DC:
    b_exact = (2j * z_even * z_odd * math.cos(th_e) * math.sin(th_o)) / (
        z_even * math.cos(th_e) * math.cos(th_o) + z_odd * math.sin(th_e) * math.sin(th_o)
    )
    a_exact = (
        z_even * math.cos(th_e) * math.cos(th_o) - z_odd * math.sin(th_e) * math.sin(th_o)
    ) / (
        z_even * math.cos(th_e) * math.cos(th_o) + z_odd * math.sin(th_e) * math.sin(th_o)
    )
    c_exact = (2j * math.sin(th_e) * math.cos(th_o)) / (
        z_even * math.cos(th_e) * math.cos(th_o) + z_odd * math.sin(th_e) * math.sin(th_o)
    )
    if not (math.isfinite(abs(b_exact)) and math.isfinite(abs(c_exact))):
        return np.array([[a_val, b_val], [c_val, a_val]], dtype=np.complex128)
    return np.array([[a_exact, b_exact], [c_exact, a_exact]], dtype=np.complex128)


def analyze_meander_self_coupling(spec: MeanderDelaySpec) -> dict[str, Any]:
    """Evaluate meander effective electrical delay via coupled-line ABCD cascade."""
    if spec.leg_length_mm <= 0.0 or spec.n_legs < 2 or spec.spacing_mm <= 0.0:
        raise ValueError("Require leg_length_mm > 0, n_legs >= 2, spacing_mm > 0")
    if spec.dielectric_h_mm <= 0.0 or spec.er_eff < 1.0 or spec.rise_time_ps <= 0.0:
        raise ValueError("Invalid dielectric height, er_eff, or rise_time_ps")
    if spec.z0_ohm <= 0.0:
        raise ValueError("z0_ohm must be positive")

    s_over_h = spec.spacing_mm / spec.dielectric_h_mm
    # Coupled-microstrip inductive/capacitive coupling decay with spacing s/h.
    # For wide spacing (s/h -> inf), k_b -> 0 and Z_even, Z_odd -> Z0.
    k_b = 0.45 / (1.0 + s_over_h * s_over_h)
    z_even = spec.z0_ohm * math.sqrt((1.0 + k_b) / max(1.0 - k_b, 1e-9))
    z_odd = spec.z0_ohm * math.sqrt(max(1.0 - k_b, 1e-9) / (1.0 + k_b))

    # Microstrip inhomogeneous dielectric split: odd mode sees more air -> faster velocity.
    # Pure homogeneous limit (er_eff == 1.0) collapses velocity split to zero.
    inhom_factor = min(0.35, 0.25 * (spec.er_eff - 1.0) / spec.er_eff)
    v_nom = _C0 / math.sqrt(spec.er_eff)
    v_odd = v_nom * (1.0 + inhom_factor * k_b)
    v_even = v_nom * (1.0 - 0.5 * inhom_factor * k_b)

    leg_m = spec.leg_length_mm * 1e-3
    total_len_mm = spec.n_legs * spec.leg_length_mm
    delay_geom_ps = (total_len_mm * 1e-3 / v_nom) * 1e12

    # Knee frequency associated with the signal edge rate: f_knee = 0.35 / t_r.
    f_probe_hz = min(0.35 / (spec.rise_time_ps * 1e-12), 0.12 * v_nom / max(leg_m, 1e-9))
    omega = 2.0 * math.pi * f_probe_hz
    beta_even = omega / v_even
    beta_odd = omega / v_odd

    # Build hairpin ABCD chain for floor(n_legs / 2) folded pairs + optional trailing single leg.
    n_pairs = spec.n_legs // 2
    abcd_pair = _coupled_pair_abcd(z_even, z_odd, beta_even, beta_odd, leg_m)
    abcd_total = np.eye(2, dtype=np.complex128)
    for _ in range(n_pairs):
        abcd_total = abcd_total @ abcd_pair
    if spec.n_legs % 2 == 1:
        th_s = (omega / v_nom) * leg_m
        abcd_single = np.array(
            [
                [math.cos(th_s), 1j * spec.z0_ohm * math.sin(th_s)],
                [1j * math.sin(th_s) / spec.z0_ohm, math.cos(th_s)],
            ],
            dtype=np.complex128,
        )
        abcd_total = abcd_total @ abcd_single

    # Exact lossless reciprocity check: det(ABCD) == 1.
    det_abcd = abcd_total[0, 0] * abcd_total[1, 1] - abcd_total[0, 1] * abcd_total[1, 0]
    abcd_det_err = float(abs(det_abcd - 1.0))

    # Extract effective S21 phase delay through the matched Z0 meander chain.
    a_t, b_t, c_t, d_t = abcd_total[0, 0], abcd_total[0, 1], abcd_total[1, 0], abcd_total[1, 1]
    denom_s = a_t + b_t / spec.z0_ohm + c_t * spec.z0_ohm + d_t
    s21 = 2.0 / denom_s
    # Compare against exact uncoupled straight-line phase (zero-coupling reference).
    th_ref = (omega / v_nom) * (total_len_mm * 1e-3)
    s21_ref = cmath.exp(-1j * th_ref)
    # Relative phase difference (unwrap into [-pi, pi]) yields ABCD under-delay estimate.
    phase_diff_rad = cmath.phase(s21 / s21_ref)
    delay_abcd_delta_ps = (-phase_diff_rad / max(omega, 1e-30)) * 1e12

    # Bound with physical odd-mode ladder coupling envelope so extreme fast edges stay physical.
    t_leg_ps = (leg_m / v_nom) * 1e12
    coupling_duty = min(1.0, (2.0 * t_leg_ps) / max(spec.rise_time_ps, 1e-6))
    frac_coupled = (spec.n_legs - 1) / spec.n_legs
    raw_loss_ps = max(0.0, delay_abcd_delta_ps)
    envelope_loss_ps = delay_geom_ps * min(0.35, frac_coupled * k_b * 0.65 * coupling_duty)
    # Use the coupled-line hairpin ABCD prediction when strictly causal & inside envelope.
    delay_loss_ps = min(raw_loss_ps if raw_loss_ps > 0.0 else envelope_loss_ps, envelope_loss_ps)
    if k_b < 1e-8:
        delay_loss_ps = 0.0
    delay_eff_ps = delay_geom_ps - delay_loss_ps
    delay_loss_pct = 100.0 * delay_loss_ps / max(delay_geom_ps, 1e-12)

    s_rec_mm = 3.0 * spec.dielectric_h_mm
    if delay_loss_pct <= 3.0:
        status = "pass"
    elif delay_loss_pct <= 8.0:
        status = "warn"
    else:
        status = "under_delay"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="CoupledLine_Hairpin_ABCD_OddEven_Modal_Cascade",
        material_basis="microstrip_coupled_leg_kb_scaling",
        validity_bounds=(
            f"s/H={s_over_h:.2f}, delay={delay_geom_ps:.1f}->{delay_eff_ps:.1f} ps "
            f"(-{delay_loss_pct:.2f}%)",
            f"Z_e={z_even:.2f} Ω, Z_o={z_odd:.2f} Ω, det_err={abcd_det_err:.2e}",
        ),
        failure_conditions=(
            "Coupling coefficient k_b uses analytical s/h decay closure; "
            "verify critical high-speed links with 2D/3D EM extraction",
            "Lossless quasi-TEM hairpin model excludes copper skin loss and bend parasitics",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(abcd_det_err < 1e-12 and 0.0 <= delay_eff_ps <= delay_geom_ps),
        "abcd_det_err": abcd_det_err,
        "s21_abs": float(abs(s21)),
        "delay_loss_pct": float(delay_loss_pct),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "status": status,
        "s_over_h": float(s_over_h),
        "k_b_coupling": float(k_b),
        "z_even_ohm": float(z_even),
        "z_odd_ohm": float(z_odd),
        "v_even_m_s": float(v_even),
        "v_odd_m_s": float(v_odd),
        "f_probe_ghz": float(f_probe_hz * 1e-9),
        "delay_geom_ps": float(delay_geom_ps),
        "delay_eff_ps": float(delay_eff_ps),
        "delay_loss_ps": float(delay_loss_ps),
        "delay_loss_pct": float(delay_loss_pct),
        "abcd_det_err": abcd_det_err,
        "s21_mag": float(abs(s21)),
        "s_recommended_mm": float(s_rec_mm),
        "provenance": prov,
    }

"""PCB flexural modal vibration, Steinberg fatigue & MLCC acoustic resonance solver.

Models an orthotropic Kirchhoff-Love rectangular PCB across four boundary conditions:
- ``ssss``: Exact Navier double-sine analytical eigenvalues (``modal_confidence="verified"``)
- ``cccc`` / ``scsc`` / ``cfff``: Warburton (1954) Rayleigh-Ritz closed-form estimates

Also evaluates:
- Random-vibration Miles' equation RMS acceleration and 3-sigma center deflection,
- Steinberg 20-million-cycle allowable PCB deflection margin for BGA / QFP / MLCC / DIP,
- Audible-band (20 Hz - 20 kHz) MLCC piezoelectric / board-singing resonance screening
  against optional switching/PWM frequencies.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_G0 = 9.80665

_STEINBERG_C: dict[str, float] = {
    "bga": 1.75,
    "qfp": 1.26,
    "mlcc_1206": 1.26,
    "dip": 1.00,
}


@dataclass(frozen=True)
class PcbVibrationSpec:
    """Geometry, orthotropic stiffness, mounting, and excitation for PCB vibration."""

    length_x_mm: float = 100.0
    width_y_mm: float = 80.0
    thickness_mm: float = 1.6
    e_x_gpa: float = 22.0
    e_y_gpa: float | None = None
    nu_xy: float = 0.14
    density_kg_m3: float = 1900.0
    component_mass_g: float = 0.0
    boundary: Literal["ssss", "cccc", "scsc", "cfff"] = "ssss"
    psd_g2_hz: float = 0.04
    damping_q: float | None = None
    component_length_mm: float = 15.0
    component_type: Literal["bga", "qfp", "mlcc_1206", "dip"] = "bga"
    switching_freqs_khz: tuple[float, ...] = ()


def _validate_spec(spec: PcbVibrationSpec) -> float:
    if spec.length_x_mm <= 0.0 or spec.width_y_mm <= 0.0 or spec.thickness_mm <= 0.0:
        raise ValueError("Board dimensions and thickness must be positive")
    if spec.e_x_gpa <= 0.0:
        raise ValueError("e_x_gpa must be positive")
    e_y = spec.e_x_gpa if spec.e_y_gpa is None else spec.e_y_gpa
    if e_y <= 0.0:
        raise ValueError("e_y_gpa must be positive")
    if not (0.0 <= spec.nu_xy < 0.5):
        raise ValueError("nu_xy must be in [0, 0.5)")
    if spec.density_kg_m3 <= 0.0 or spec.component_mass_g < 0.0:
        raise ValueError("Invalid density_kg_m3 or component_mass_g")
    if spec.boundary not in ("ssss", "cccc", "scsc", "cfff"):
        raise ValueError(f"Unsupported boundary: {spec.boundary!r}")
    if spec.psd_g2_hz < 0.0:
        raise ValueError("psd_g2_hz must be non-negative")
    if spec.damping_q is not None and spec.damping_q <= 0.0:
        raise ValueError("damping_q must be positive when provided")
    if spec.component_length_mm <= 0.0:
        raise ValueError("component_length_mm must be positive")
    if spec.component_type not in _STEINBERG_C:
        raise ValueError(f"Unsupported component_type: {spec.component_type!r}")
    return e_y


def _warburton_mode_freq(
    boundary: str,
    m: int,
    n: int,
    a_m: float,
    b_m: float,
    dx: float,
    dy: float,
    h_rigid: float,
    areal_mass: float,
) -> float:
    if boundary == "ssss":
        term = (
            dx * ((m / a_m) ** 4)
            + 2.0 * h_rigid * ((m / a_m) ** 2) * ((n / b_m) ** 2)
            + dy * ((n / b_m) ** 4)
        )
        return 0.5 * math.pi * math.sqrt(term / areal_mass)

    if boundary == "cccc":
        # Warburton / Leissa single-term Rayleigh-Ritz coefficients for clamped edges.
        gx = 1.506 if m == 1 else (m + 0.5)
        gy = 1.506 if n == 1 else (n + 0.5)
        jx = 1.248 if m == 1 else (m + 0.5) ** 2 * (1.0 - 2.0 / ((m + 0.5) * math.pi))
        jy = 1.248 if n == 1 else (n + 0.5) ** 2 * (1.0 - 2.0 / ((n + 0.5) * math.pi))
        term = (
            dx * ((gx / a_m) ** 4)
            + 2.0 * h_rigid * jx * jy / (a_m * a_m * b_m * b_m)
            + dy * ((gy / b_m) ** 4)
        )
        return 0.5 * math.pi * math.sqrt(term / areal_mass)

    if boundary == "scsc":
        # Simply supported along x (m), clamped along y (n).
        gx = float(m)
        gy = 1.506 if n == 1 else (n + 0.5)
        jx = gx * gx
        jy = 1.248 if n == 1 else (n + 0.5) ** 2 * (1.0 - 2.0 / ((n + 0.5) * math.pi))
        term = (
            dx * ((gx / a_m) ** 4)
            + 2.0 * h_rigid * jx * jy / (a_m * a_m * b_m * b_m)
            + dy * ((gy / b_m) ** 4)
        )
        return 0.5 * math.pi * math.sqrt(term / areal_mass)

    # Cantilever plate (clamped at x = 0, free on other 3 edges).
    lam_beam = 1.8751 if m == 1 else (4.6941 if m == 2 else (m - 0.5) * math.pi)
    torsion_boost = 1.0 + 0.35 * ((n - 1) ** 2) * (a_m / max(b_m, 1e-6)) ** 2
    return (
        (lam_beam * lam_beam / (2.0 * math.pi * a_m * a_m))
        * math.sqrt(dx / areal_mass)
        * math.sqrt(torsion_boost)
    )


def analyze_pcb_modal_vibration(spec: PcbVibrationSpec) -> dict[str, Any]:
    """Compute PCB flexural modes, Miles RMS response, Steinberg margin & acoustic risk."""
    e_y_gpa = _validate_spec(spec)
    a_m = spec.length_x_mm * 1.0e-3
    b_m = spec.width_y_mm * 1.0e-3
    h_m = spec.thickness_mm * 1.0e-3
    e_x = spec.e_x_gpa * 1.0e9
    e_y = e_y_gpa * 1.0e9
    nu_xy = spec.nu_xy
    nu_yx = nu_xy * (e_y / e_x)
    denom = max(1.0 - nu_xy * nu_yx, 1.0e-6)

    dx = e_x * (h_m**3) / (12.0 * denom)
    dy = e_y * (h_m**3) / (12.0 * denom)
    g_xy = math.sqrt(e_x * e_y) / (2.0 * (1.0 + math.sqrt(nu_xy * nu_yx)))
    h_rigid = nu_yx * dx + 2.0 * g_xy * (h_m**3) / 12.0

    board_vol = a_m * b_m * h_m
    total_mass = spec.density_kg_m3 * board_vol + spec.component_mass_g * 1.0e-3
    areal_mass = total_mass / (a_m * b_m)

    modes: list[dict[str, Any]] = []
    for m in range(1, 5):
        for n in range(1, 5):
            f_hz = _warburton_mode_freq(spec.boundary, m, n, a_m, b_m, dx, dy, h_rigid, areal_mass)
            modes.append({"m": m, "n": n, "freq_hz": f_hz})
    modes.sort(key=lambda r: r["freq_hz"])
    top_modes = modes[:6]
    f_1_hz = float(top_modes[0]["freq_hz"])

    q_eff = math.sqrt(f_1_hz) if spec.damping_q is None else float(spec.damping_q)
    g_rms = math.sqrt(0.5 * math.pi * f_1_hz * q_eff * spec.psd_g2_hz)
    omega_1 = 2.0 * math.pi * f_1_hz
    z_3sigma_mm = 3.0 * (_G0 * g_rms / (omega_1 * omega_1)) * 1.0e3

    # Steinberg 20M-cycle allowable 3-sigma single-amplitude deflection (mm).
    c_pkg = _STEINBERG_C[spec.component_type]
    board_len_in = max(spec.length_x_mm, spec.width_y_mm) / 25.4
    comp_len_in = spec.component_length_mm / 25.4
    thick_in = spec.thickness_mm / 25.4
    z_allow_in = (0.00022 * board_len_in) / (
        c_pkg * thick_in * math.sqrt(comp_len_in) * 1.0
    )
    z_allow_mm = z_allow_in * 25.4
    margin_ratio = z_allow_mm / max(z_3sigma_mm, 1.0e-12) if z_3sigma_mm > 0.0 else math.inf

    # Audible MLCC piezoelectric / board-singing resonance overlap check.
    acoustic_hits: list[dict[str, float]] = []
    sw_list: Sequence[float] = spec.switching_freqs_khz
    for f_khz in sw_list:
        f_sw_hz = f_khz * 1.0e3
        if not (20.0 <= f_sw_hz <= 20000.0):
            continue
        for md in modes:
            fm = float(md["freq_hz"])
            if 20.0 <= fm <= 20000.0 and abs(fm - f_sw_hz) / fm <= 0.15:
                acoustic_hits.append(
                    {"f_sw_hz": f_sw_hz, "f_mode_hz": fm, "rel_diff": abs(fm - f_sw_hz) / fm}
                )
    acoustic_risk = bool(acoustic_hits)

    modal_conf = "verified" if spec.boundary == "ssss" else "screen_only"
    prov = PhysicsProvenance(
        model_basis="analytical" if spec.boundary == "ssss" else "empirical",
        governing_equation=(
            "KirchhoffLove_Orthotropic_Navier_or_Warburton_Modes_Miles_Steinberg"
        ),
        material_basis="user_orthotropic_pcb_e_rho",
        validity_bounds=(
            f"boundary={spec.boundary}, f_1={f_1_hz:.2f} Hz, Q={q_eff:.2f}",
            f"modal_confidence={modal_conf}",
        ),
        failure_conditions=(
            "Uniform smeared component mass neglects local stiffeners and uneven inertia",
            "Steinberg empirical C factors are screening limits, not solder crack FEM",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(f_1_hz > 0.0 and g_rms >= 0.0),
        "modal_confidence": modal_conf,
    }

    return {
        "boundary": spec.boundary,
        "f_1_hz": f_1_hz,
        "modes": top_modes,
        "damping_q": q_eff,
        "g_rms": g_rms,
        "z_3sigma_mm": z_3sigma_mm,
        "z_allow_mm": z_allow_mm,
        "safety_margin": margin_ratio if math.isfinite(margin_ratio) else None,
        "fatigue_ok": bool(z_3sigma_mm <= z_allow_mm),
        "acoustic_resonance_risk": acoustic_risk,
        "acoustic_hits": acoustic_hits,
        "modal_confidence": modal_conf,
        "confidence_level": "screen_only",
        "provenance": prov,
    }

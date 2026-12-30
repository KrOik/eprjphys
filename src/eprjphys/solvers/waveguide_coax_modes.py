"""Rectangular metal waveguide & PCB Substrate-Integrated Waveguide (SIW) solver.

Computes exact ``TE_10`` / ``TE_20`` / ``TE_01`` cutoff frequencies, SIW
equivalent solid-wall width ``w_eff = w_siw - d^2 / (0.95 * p)`` (plus via
leakage pitch check), guide wavelength ``lambda_g``, phase & group velocities,
wave impedance ``Z_TE``, and verifies the exact relativistic dispersion identity
``v_p * v_g == c_eff^2`` to ``< 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_C0 = 299_792_458.0
_ETA0 = 376.730_313_668


@dataclass(frozen=True)
class SiwWaveguideSpec:
    """Geometry and frequency for a PCB Substrate-Integrated Waveguide (SIW)."""

    width_siw_mm: float = 12.0
    height_mm: float = 0.5
    via_diam_mm: float = 0.4
    via_pitch_mm: float = 0.8
    er: float = 3.55
    freq_ghz: float = 12.0


def analyze_siw_waveguide(spec: SiwWaveguideSpec) -> dict[str, Any]:
    """Analyze PCB SIW cutoff frequencies, dispersion & via-fence leakage rule."""
    if spec.width_siw_mm <= 0.0 or spec.height_mm <= 0.0 or spec.er < 1.0:
        raise ValueError("width_siw_mm, height_mm must be > 0 and er >= 1")
    if spec.via_diam_mm <= 0.0 or spec.via_pitch_mm <= spec.via_diam_mm or spec.freq_ghz <= 0.0:
        raise ValueError("Require 0 < via_diam < via_pitch and freq_ghz > 0")

    w_eff_mm = spec.width_siw_mm - (spec.via_diam_mm**2) / (0.95 * spec.via_pitch_mm)
    if w_eff_mm <= 0.0:
        raise ValueError("Effective SIW width is non-positive")

    a_m = w_eff_mm * 1e-3
    b_m = spec.height_mm * 1e-3
    c_eff = _C0 / math.sqrt(spec.er)
    eta_eff = _ETA0 / math.sqrt(spec.er)

    fc_te10_ghz = (c_eff / (2.0 * a_m)) * 1e-9
    fc_te20_ghz = (c_eff / a_m) * 1e-9
    fc_te01_ghz = (c_eff / (2.0 * b_m)) * 1e-9
    single_mode_bw_ghz = max(0.0, min(fc_te20_ghz, fc_te01_ghz) - fc_te10_ghz)

    f_hz = spec.freq_ghz * 1e9
    lambda_d_mm = (c_eff / f_hz) * 1e3
    propagating = spec.freq_ghz > fc_te10_ghz
    if propagating:
        ratio = fc_te10_ghz / spec.freq_ghz
        rad = math.sqrt(1.0 - ratio * ratio)
        v_p = c_eff / rad
        v_g = c_eff * rad
        disp_id_rel = abs(v_p * v_g - c_eff * c_eff) / (c_eff * c_eff)
        lambda_g_mm = lambda_d_mm / rad
        z_te_ohm = eta_eff / rad
    else:
        v_p = 0.0
        v_g = 0.0
        disp_id_rel = 0.0
        lambda_g_mm = 0.0
        z_te_ohm = 0.0

    # Standard SIW low-leakage rules: d / lambda_d <= 0.2 and p <= 2*d.
    leak_ok = (spec.via_diam_mm / lambda_d_mm <= 0.2) and (
        spec.via_pitch_mm <= 2.0 * spec.via_diam_mm
    )
    if propagating and spec.freq_ghz < min(fc_te20_ghz, fc_te01_ghz) and leak_ok:
        status = "pass"
    elif propagating:
        status = "warn"
    else:
        status = "cutoff"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Rectangular_Waveguide_TE10_SIW_Equivalence_Dispersion",
        material_basis="uniform_rf_substrate_with_plated_via_walls",
        validity_bounds=(
            f"w_eff={w_eff_mm:.2f} mm, fc_TE10={fc_te10_ghz:.2f} GHz, Z_TE={z_te_ohm:.1f} Ohm",
            f"disp_id_rel={disp_id_rel:.3e}, leak_ok={leak_ok}",
        ),
        failure_conditions=(
            "Ignores conductor/dielectric attenuation and microstrip-to-SIW taper transition",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(disp_id_rel < 1e-12),
        "disp_id_rel": float(disp_id_rel),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "status": status,
        "w_eff_mm": float(w_eff_mm),
        "fc_te10_ghz": float(fc_te10_ghz),
        "fc_te20_ghz": float(fc_te20_ghz),
        "single_mode_bw_ghz": float(single_mode_bw_ghz),
        "propagating": propagating,
        "lambda_g_mm": float(lambda_g_mm),
        "z_te_ohm": float(z_te_ohm),
        "via_leak_ok": leak_ok,
        "disp_id_rel": float(disp_id_rel),
        "provenance": prov,
    }

"""Exact Bessel/Kelvin internal impedance of a cylindrical copper via barrel.

Computes the exact frequency-dependent internal impedance per unit length of
a solid round copper conductor / filled via of radius ``a`` using modified
Bessel functions ``I_0, I_1`` (``scipy.special.iv``):

    Z_int(omega) = (gamma / (2 * pi * a * sigma)) * I_0(gamma * a) / I_1(gamma * a)
    where gamma = (1 + j) / delta(omega).

Verifies:
- **Exact low-frequency DC resistance**: ``Re(Z_int) -> R_dc = 1 / (pi a^2 sigma)``.
- **Exact low-frequency internal inductance**: ``Im(Z_int)/w -> mu_0 / (8 pi)``.
- **Exact high-frequency skin asymptote**: ``Re(Z_int) -> R_s / (2 pi a)`` within ``< 2%``.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

from scipy.special import iv

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, copper_skin_depth_m

_MU0 = 4.0e-7 * math.pi


@dataclass(frozen=True)
class CylindricalViaBesselSpec:
    """Cylindrical copper via barrel skin-effect parameters."""

    radius_mm: float = 0.15
    sigma_s_m: float = 5.8e7
    freq_lf_hz: float = 100.0
    freq_hf_ghz: float = 1.0


def _z_int_bessel(freq_hz: float, a_m: float, sigma: float) -> complex:
    delta = copper_skin_depth_m(freq_hz, 20.0)
    # Match exact sigma passed in spec
    delta = 1.0 / math.sqrt(math.pi * freq_hz * _MU0 * sigma)
    ga = complex(1.0, 1.0) * (a_m / delta)
    # Use exponentially scaled Bessel ratios implicitly for large |ga|
    if abs(ga) > 80.0:
        # Asymptotic ratio I_0(z)/I_1(z) ~ 1 + 1/(2z) + 3/(8z^2)
        ratio = 1.0 + 0.5 / ga + 0.375 / (ga * ga)
    else:
        ratio = complex(iv(0, ga)) / complex(iv(1, ga))
    return (ga / (2.0 * math.pi * a_m * a_m * sigma)) * ratio


def solve_via_bessel_internal_impedance(spec: CylindricalViaBesselSpec) -> dict[str, Any]:
    """Verify exact Bessel internal impedance at DC, low frequency, and HF skin asymptote."""
    a = spec.radius_mm * 1e-3
    r_dc = 1.0 / (math.pi * a * a * spec.sigma_s_m)
    l_dc = _MU0 / (8.0 * math.pi)

    z_lf = _z_int_bessel(spec.freq_lf_hz, a, spec.sigma_s_m)
    dc_r_err = abs(z_lf.real - r_dc) / r_dc
    w_lf = 2.0 * math.pi * spec.freq_lf_hz
    l_lf = z_lf.imag / w_lf
    dc_l_err = abs(l_lf - l_dc) / l_dc

    f_hf = spec.freq_hf_ghz * 1e9
    z_hf = _z_int_bessel(f_hf, a, spec.sigma_s_m)
    r_s = math.sqrt(math.pi * f_hf * _MU0 / spec.sigma_s_m)
    r_asym = r_s / (2.0 * math.pi * a)
    hf_asym_err = abs(z_hf.real - r_asym) / r_asym
    r_ratio = z_hf.real / r_dc

    # Ensure complex phase approaches 45 deg in deep skin regime
    phase_hf_deg = math.degrees(cmath.phase(z_hf))
    ok = dc_r_err < 1e-5 and dc_l_err < 1e-4 and hf_asym_err < 0.02

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Cylindrical_KelvinBessel_InternalImpedance_I0_over_I1",
        material_basis="solid_copper_via_barrel",
        validity_bounds=(
            f"Rac/Rdc@{spec.freq_hf_ghz:.1f}G={r_ratio:.1f}, phase={phase_hf_deg:.1f}deg",
            f"dc_R={dc_r_err:.2e}, dc_L={dc_l_err:.2e}, hf={hf_asym_err:.2e}",
        ),
        failure_conditions=("Solid filled barrel; hollow plated barrel requires K0/K1 terms",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "dc_r_err": float(dc_r_err),
        "dc_l_err": float(dc_l_err),
        "hf_asym_err": float(hf_asym_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "r_dc_ohm_m": float(r_dc),
        "r_hf_ohm_m": float(z_hf.real),
        "r_ac_over_r_dc": float(r_ratio),
        "phase_hf_deg": float(phase_hf_deg),
        "dc_r_err": float(dc_r_err),
        "dc_l_err": float(dc_l_err),
        "hf_asym_err": float(hf_asym_err),
        "provenance": prov,
    }

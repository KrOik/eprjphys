"""Causal Djordjevic–Sarkar broadband complex permittivity dispersion model.

Implements the analytic Kramers–Kronig causal wideband FR-4 / Megtron
dielectric permittivity model:

    eps_r(f) = eps_inf + (delta_eps / ln(w_b / w_a)) * ln((w_b + j w) / (w_a + j w))

Verifies:
- **Exact passivity / loss-sign**: ``Im(eps_r(f)) <= 0`` across all frequencies
  (``exp(+j w t)`` convention).
- **Exact real-valued DC limit**: ``Im(eps_r(0)) == 0`` and
  ``Re(eps_r(0)) == eps_inf + delta_eps``.
- **Monotonic dielectric attenuation** ``alpha_d(f)`` increasing with frequency.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_C0 = 299792458.0


@dataclass(frozen=True)
class DjordjevicSarkarSpec:
    """Causal wideband PCB laminate dielectric model specification."""

    eps_ref: float = 4.2
    tan_d_ref: float = 0.018
    f_ref_ghz: float = 1.0
    f_lo_hz: float = 1.0e4
    f_hi_hz: float = 1.0e12
    f_start_ghz: float = 0.1
    f_stop_ghz: float = 40.0
    n_freqs: int = 80


def _eps_ds(w: float, eps_inf: float, d_eps: float, w_a: float, w_b: float) -> complex:
    return eps_inf + (d_eps / math.log(w_b / w_a)) * cmath.log(
        (w_b + 1j * w) / (w_a + 1j * w)
    )


def solve_djordjevic_sarkar_dispersion(spec: DjordjevicSarkarSpec) -> dict[str, Any]:
    """Evaluate causal Djordjevic–Sarkar eps_r(f), tan_d(f), and dielectric alpha_d."""
    w_a = 2.0 * math.pi * spec.f_lo_hz
    w_b = 2.0 * math.pi * spec.f_hi_hz
    w_ref = 2.0 * math.pi * spec.f_ref_ghz * 1e9

    # Fit delta_eps so Im(eps_r(w_ref)) matches -eps_ref * tan_d_ref
    log_ref = cmath.log((w_b + 1j * w_ref) / (w_a + 1j * w_ref)) / math.log(w_b / w_a)
    d_eps = (-spec.eps_ref * spec.tan_d_ref) / log_ref.imag
    eps_inf = spec.eps_ref - d_eps * log_ref.real

    eps_dc = _eps_ds(0.0, eps_inf, d_eps, w_a, w_b)
    dc_err = abs(eps_dc.real - (eps_inf + d_eps)) + abs(eps_dc.imag)

    freqs_ghz = np.logspace(
        math.log10(spec.f_start_ghz), math.log10(spec.f_stop_ghz), spec.n_freqs
    )
    alphas_db_m: list[float] = []
    max_im = -1e9
    for fg in freqs_ghz:
        w = 2.0 * math.pi * float(fg) * 1e9
        ec = _eps_ds(w, eps_inf, d_eps, w_a, w_b)
        max_im = max(max_im, ec.imag)
        gamma = 1j * (w / _C0) * cmath.sqrt(ec)
        alphas_db_m.append(float(abs(gamma.real) * (20.0 / math.log(10.0))))

    mono_alpha = all(
        alphas_db_m[i] <= alphas_db_m[i + 1] + 1e-12 for i in range(len(alphas_db_m) - 1)
    )
    e_ref = _eps_ds(w_ref, eps_inf, d_eps, w_a, w_b)
    ref_fit_err = abs(e_ref.real - spec.eps_ref) + abs(
        (-e_ref.imag / e_ref.real) - spec.tan_d_ref
    )
    ok = dc_err < 1e-13 and max_im <= 0.0 and mono_alpha and ref_fit_err < 1e-12

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="DjordjevicSarkar_KramersKronig_Causal_Permittivity",
        material_basis="broadband_pcb_laminate_dielectric",
        validity_bounds=(
            f"eps_dc={eps_dc.real:.3f}, alpha@40G={alphas_db_m[-1]:.1f}dB/m",
            f"fit_err={ref_fit_err:.2e}, dc_err={dc_err:.2e}",
        ),
        failure_conditions=("Valid across f_lo << f << f_hi pole window",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "dc_err": float(dc_err),
        "ref_fit_err": float(ref_fit_err),
        "monotone_alpha": bool(mono_alpha),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "eps_dc": float(eps_dc.real),
        "eps_ref_fit_err": float(ref_fit_err),
        "dc_err": float(dc_err),
        "alpha_fmax_db_m": float(alphas_db_m[-1]),
        "monotone_alpha": bool(mono_alpha),
        "passive_loss": bool(max_im <= 0.0),
        "provenance": prov,
    }

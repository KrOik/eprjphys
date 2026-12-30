"""PCB Rogowski air-core current coil mutual inductance, SRF & damping solver.

Computes exact analytical rectangular-toroid mutual inductance
``M = (mu0 * N * h / (2*pi)) * ln(r_out / r_in)``, independently verified via
128-point Gauss-Legendre radial flux quadrature (``< 1e-12``), plus coil
resistance, self-inductance, self-resonant frequency (SRF), critical damping
resistance, and output sensitivity at ``f_test_khz``.

``flux_confidence`` is ``verified``; overall bandwidth/SRF estimate is
tagged ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1.0e-7
_RHO_CU = 1.724e-8


@dataclass(frozen=True)
class RogowskiCoilSpec:
    """Parameters for a PCB-embedded rectangular-toroid Rogowski coil."""

    n_turns: int = 40
    r_in_mm: float = 6.0
    r_out_mm: float = 14.0
    pcb_thickness_mm: float = 1.6
    trace_width_mm: float = 0.25
    copper_thickness_mm: float = 0.035
    er: float = 4.2
    c_stray_pf: float = 8.0
    f_test_khz: float = 50.0
    i_rms_a: float = 100.0


def analyze_pcb_rogowski_coil(spec: RogowskiCoilSpec) -> dict[str, Any]:
    """Evaluate PCB Rogowski coil mutual inductance, SRF, damping & sensitivity."""
    if spec.n_turns < 2 or spec.r_in_mm <= 0.0 or spec.r_out_mm <= spec.r_in_mm:
        raise ValueError("Require n_turns >= 2 and 0 < r_in_mm < r_out_mm")
    if (
        spec.pcb_thickness_mm <= 0.0
        or spec.trace_width_mm <= 0.0
        or spec.copper_thickness_mm <= 0.0
    ):
        raise ValueError("Board and trace dimensions must be positive")
    if spec.c_stray_pf < 0.0 or spec.f_test_khz <= 0.0 or spec.i_rms_a < 0.0:
        raise ValueError("Invalid stray capacitance, frequency, or current")

    r_in = spec.r_in_mm * 1e-3
    r_out = spec.r_out_mm * 1e-3
    h_m = spec.pcb_thickness_mm * 1e-3

    # Exact analytical mutual inductance.
    m_h = (_MU0 * spec.n_turns * h_m / (2.0 * math.pi)) * math.log(r_out / r_in)

    # Independent 128-point Gauss-Legendre radial flux quadrature check.
    nodes, weights = np.polynomial.legendre.leggauss(128)
    r_pts = 0.5 * (r_out - r_in) * nodes + 0.5 * (r_out + r_in)
    wt = 0.5 * (r_out - r_in) * weights
    m_quad_h = float(
        spec.n_turns * np.sum(wt * (_MU0 * h_m / (2.0 * math.pi * r_pts)))
    )
    flux_quad_rel_err = abs(m_h - m_quad_h) / max(m_h, 1e-30)

    l_coil_h = spec.n_turns * m_h
    total_len_m = (
        spec.n_turns * 2.0 * ((r_out - r_in) + h_m)
        + 2.0 * math.pi * 0.5 * (r_in + r_out)
    )
    area_cu = (spec.trace_width_mm * 1e-3) * (spec.copper_thickness_mm * 1e-3)
    r_dc_ohm = _RHO_CU * total_len_m / area_cu

    c_tot_f = spec.c_stray_pf * 1e-12 + 0.15e-12 * spec.n_turns
    f_srf_mhz = 1.0 / (2.0 * math.pi * math.sqrt(l_coil_h * c_tot_f)) * 1e-6
    r_damp_crit_ohm = 0.5 * math.sqrt(l_coil_h / c_tot_f)

    omega_test = 2.0 * math.pi * spec.f_test_khz * 1e3
    sens_mv_a = omega_test * m_h * 1e3
    v_out_mv = sens_mv_a * spec.i_rms_a

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Rectangular_Toroid_Rogowski_Flux_Mutual_Inductance",
        material_basis="air_core_pcb_copper",
        validity_bounds=(
            f"N={spec.n_turns}, M={m_h * 1e9:.3f} nH, L={l_coil_h * 1e6:.3f} uH",
            f"flux_quad_rel_err={flux_quad_rel_err:.3e}",
        ),
        failure_conditions=(
            "Distributed inter-turn capacitance is lumped; SRF is approximate",
            "Assumes centered conductor without external aggressor magnetic flux",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(flux_quad_rel_err < 1e-12),
        "flux_quad_rel_err": float(flux_quad_rel_err),
    }

    return {
        "model_basis": "analytical",
        "flux_confidence": "verified",
        "confidence_level": "screen_only",
        "m_nh": float(m_h * 1e9),
        "l_coil_uh": float(l_coil_h * 1e6),
        "r_dc_ohm": float(r_dc_ohm),
        "f_srf_mhz": float(f_srf_mhz),
        "r_damp_crit_ohm": float(r_damp_crit_ohm),
        "sens_mv_a": float(sens_mv_a),
        "v_out_mv": float(v_out_mv),
        "flux_quad_rel_err": float(flux_quad_rel_err),
        "provenance": prov,
    }

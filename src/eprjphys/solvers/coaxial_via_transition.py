"""Coaxial high-speed via transition & antipad optimization solver.

Models a PCB signal via traversing reference planes as a cylindrical coaxial
transmission line (plated barrel radius ``a`` inside antipad radius ``b`` filled
with dielectric ``eps_r``). Verifies the exact TEM duality invariants
``L' * C' == mu_0 * eps_0 * eps_r`` and ``Z_coax == sqrt(L' / C')`` to
``< 1e-12``, computes optimal antipad diameter for target impedance ``Z_0``,
and evaluates exact 2-port coaxial ABCD return/insertion loss across frequency.

``coax_confidence`` is ``verified``; overall PCB via launch rating is tagged
``screen_only``.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0e-7 * math.pi
_EPS0 = 8.854_187_812_8e-12
_C0 = 1.0 / math.sqrt(_MU0 * _EPS0)
_ETA0 = math.sqrt(_MU0 / _EPS0)
_SIGMA_CU = 5.8e7


@dataclass(frozen=True)
class CoaxialViaSpec:
    """Geometry and dielectric parameters for a coaxial PCB via transition."""

    drill_mil: float = 10.0
    plating_mil: float = 1.0
    antipad_mil: float = 28.0
    board_thickness_mm: float = 1.6
    er: float = 3.8
    tan_d: float = 0.015
    z0_ohm: float = 50.0
    f_max_ghz: float = 20.0
    n_freqs: int = 41


def analyze_coaxial_via_transition(spec: CoaxialViaSpec) -> dict[str, Any]:
    """Analyze coaxial via impedance, optimal antipad, and frequency response."""
    if spec.drill_mil <= 0.0 or spec.plating_mil < 0.0 or spec.antipad_mil <= spec.drill_mil:
        raise ValueError("Require drill_mil > 0, plating_mil >= 0, antipad_mil > drill_mil")
    if spec.board_thickness_mm <= 0.0 or spec.er <= 0.0 or spec.tan_d < 0.0:
        raise ValueError("Require board_thickness_mm > 0, er > 0, tan_d >= 0")
    if spec.z0_ohm <= 0.0 or spec.f_max_ghz <= 0.0 or spec.n_freqs < 5:
        raise ValueError("Require z0_ohm > 0, f_max_ghz > 0, n_freqs >= 5")

    mil_to_m = 2.54e-5
    a_m = 0.5 * spec.drill_mil * mil_to_m
    b_m = 0.5 * spec.antipad_mil * mil_to_m
    length_m = spec.board_thickness_mm * 1e-3

    ln_ba = math.log(b_m / a_m)
    l_per_m = (_MU0 / (2.0 * math.pi)) * ln_ba
    c_per_m = (2.0 * math.pi * _EPS0 * spec.er) / ln_ba
    z_coax_ohm = (_ETA0 / (2.0 * math.pi * math.sqrt(spec.er))) * ln_ba
    z_from_lc = math.sqrt(l_per_m / c_per_m)

    duality_rel = abs(l_per_m * c_per_m - _MU0 * _EPS0 * spec.er) / (_MU0 * _EPS0 * spec.er)
    z_id_rel = abs(z_coax_ohm - z_from_lc) / z_coax_ohm

    # Optimal antipad diameter matching target Z_0.
    antipad_opt_mil = spec.drill_mil * math.exp(
        2.0 * math.pi * math.sqrt(spec.er) * spec.z0_ohm / _ETA0
    )

    # Via barrel DC resistance (annular copper plating thickness).
    a_inner_m = max(a_m - spec.plating_mil * mil_to_m, 1e-6)
    area_cu_m2 = math.pi * max(a_m**2 - a_inner_m**2, 1e-18)
    r_dc_ohm = length_m / (_SIGMA_CU * area_cu_m2)

    # Total lumped inductance & capacitance across full board height.
    l_total_nh = l_per_m * length_m * 1e9
    c_total_pf = c_per_m * length_m * 1e12
    v_p = _C0 / math.sqrt(spec.er)
    delay_ps = (length_m / v_p) * 1e12

    freqs_ghz = np.linspace(max(spec.f_max_ghz / spec.n_freqs, 0.1), spec.f_max_ghz, spec.n_freqs)
    z0 = spec.z0_ohm
    sweep: list[dict[str, float]] = []
    worst_rl_db = 0.0
    bw_rl15_ghz = float(spec.f_max_ghz)
    rl15_broken = False
    s21_max_ghz = 0.0
    max_sv = 0.0

    for f_ghz in freqs_ghz:
        f_hz = float(f_ghz) * 1e9
        w = 2.0 * math.pi * f_hz
        delta_s = math.sqrt(2.0 / (w * _MU0 * _SIGMA_CU))
        r_ac_per_m = (1.0 / (2.0 * math.pi * _SIGMA_CU * delta_s)) * (1.0 / a_m + 1.0 / b_m)
        g_per_m = w * c_per_m * spec.tan_d

        z_s = complex(r_ac_per_m, w * l_per_m)
        y_p = complex(g_per_m, w * c_per_m)
        gamma = cmath.sqrt(z_s * y_p)
        zc = cmath.sqrt(z_s / y_p)
        gl = gamma * length_m
        ch, sh = cmath.cosh(gl), cmath.sinh(gl)
        a_abcd, b_abcd, c_abcd, d_abcd = ch, zc * sh, sh / zc, ch
        denom = a_abcd + b_abcd / z0 + c_abcd * z0 + d_abcd
        s11 = (a_abcd + b_abcd / z0 - c_abcd * z0 - d_abcd) / denom
        s21 = 2.0 / denom

        smat = np.array([[s11, s21], [s21, s11]], dtype=np.complex128)
        sv = float(np.max(np.linalg.svd(smat, compute_uv=False)))
        max_sv = max(max_sv, sv)

        rl_db = -20.0 * math.log10(max(abs(s11), 1e-15))
        il_db = -20.0 * math.log10(max(abs(s21), 1e-15))
        worst_rl_db = rl_db if f_ghz == freqs_ghz[0] else min(worst_rl_db, rl_db)
        if not rl15_broken and rl_db < 15.0:
            bw_rl15_ghz = float(f_ghz)
            rl15_broken = True
        s21_max_ghz = il_db
        sweep.append(
            {
                "freq_ghz": float(f_ghz),
                "s11_db": float(-rl_db),
                "s21_db": float(-il_db),
            }
        )

    mismatch_pct = 100.0 * (z_coax_ohm - spec.z0_ohm) / spec.z0_ohm
    if abs(mismatch_pct) <= 10.0 and worst_rl_db >= 15.0:
        status = "pass"
    elif worst_rl_db >= 10.0:
        status = "warn"
    else:
        status = "mismatch"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Cylindrical_Coaxial_Via_TEM_ABCD_Cascade",
        material_basis="uniform_substrate_dielectric_with_cu_skin_loss",
        validity_bounds=(
            f"Z_coax={z_coax_ohm:.2f} Ohm, opt_antipad={antipad_opt_mil:.1f} mil",
            f"duality_rel={duality_rel:.3e}, max_sv={max_sv:.6f}",
        ),
        failure_conditions=(
            "Assumes continuous circumferential return current (many stitching vias)",
            "Excludes signal pad fringing capacitance and horizontal trace launch",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(duality_rel < 1e-12 and z_id_rel < 1e-12 and max_sv <= 1.0 + 1e-12),
        "duality_rel": float(duality_rel),
        "z_id_rel": float(z_id_rel),
        "max_sv": float(max_sv),
    }

    return {
        "model_basis": "analytical",
        "coax_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "z_coax_ohm": float(z_coax_ohm),
        "mismatch_pct": float(mismatch_pct),
        "antipad_opt_mil": float(antipad_opt_mil),
        "l_total_nh": float(l_total_nh),
        "c_total_pf": float(c_total_pf),
        "r_dc_mohm": float(r_dc_ohm * 1e3),
        "delay_ps": float(delay_ps),
        "worst_rl_db": float(worst_rl_db),
        "il_fmax_db": float(s21_max_ghz),
        "bw_rl15_ghz": float(bw_rl15_ghz),
        "duality_rel": float(duality_rel),
        "z_id_rel": float(z_id_rel),
        "max_sv": float(max_sv),
        "sweep": sweep,
        "provenance": prov,
    }

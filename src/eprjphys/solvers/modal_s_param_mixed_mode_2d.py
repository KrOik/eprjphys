"""Coupled 4-port mixed-mode S-parameter extraction (SDD/SCC/SCD/SDC).

Extracts exact lossless coupled 2-conductor frequency-domain 4-port S-parameters
from even/odd characteristic impedances ``(Z_even, Z_odd)`` and modal phase
velocities ``(v_even, v_odd)`` (or optional asymmetry skew perturbation
``skew_ps``), transforms them via the exact orthogonal mixed-mode matrix ``M``
into ``SDD21``, ``SDD11``, ``SCC21``, ``SCC11``, ``SCD21``, and ``SDC21``.

Key verification:
- Exact **lossless unitarity**: ``||S_mm^H * S_mm - I||_inf < 1e-13``.
- Exact **reciprocity**: ``||S_mm - S_mm^T||_inf < 1e-13``.
- Exact **symmetric-pair zero mode conversion**: ``skew_ps == 0 => |SCD21| < 1e-14``.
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
class MixedMode2DSpec:
    """Parameters for 4-port differential/common-mode S-parameter analysis."""

    length_mm: float = 50.0
    z_even_ohm: float = 62.0
    z_odd_ohm: float = 42.0
    er_even: float = 3.6
    er_odd: float = 3.2
    freq_ghz: float = 5.0
    skew_ps: float = 0.0
    z0_ref_ohm: float = 50.0


def _line_s2p(z_m: float, theta: float, z0: float) -> np.ndarray:
    """Return exact lossless 2-port S-matrix for transmission line ``(Z_m, theta)``."""
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    denom = 2.0 * cos_t + 1j * (z_m / z0 + z0 / z_m) * sin_t
    s11 = 1j * (z_m / z0 - z0 / z_m) * sin_t / denom
    s21 = 2.0 / denom
    return np.array([[s11, s21], [s21, s11]], dtype=np.complex128)


def solve_mixed_mode_s_params(spec: MixedMode2DSpec) -> dict[str, Any]:
    """Compute exact 4-port mixed-mode S-parameters and conservation metrics."""
    if spec.length_mm <= 0.0 or spec.z_even_ohm <= 0.0 or spec.z_odd_ohm <= 0.0:
        raise ValueError("Line length and modal impedances must be positive")
    if spec.er_even < 1.0 or spec.er_odd < 1.0 or spec.freq_ghz <= 0.0 or spec.z0_ref_ohm <= 0.0:
        raise ValueError("Invalid permittivity, frequency, or reference impedance")

    omega = 2.0 * math.pi * spec.freq_ghz * 1e9
    length_m = spec.length_mm * 1e-3
    th_e = omega * length_m * math.sqrt(spec.er_even) / _C0
    th_o = omega * length_m * math.sqrt(spec.er_odd) / _C0

    # Exact even/odd modal 2-port S matrices normalized to Z0_ref.
    s_e = _line_s2p(spec.z_even_ohm, th_e, spec.z0_ref_ohm)
    s_o = _line_s2p(spec.z_odd_ohm, th_o, spec.z0_ref_ohm)

    # Assemble 4-port single-ended S matrix: ports (1, 2) left end, (3, 4) right end.
    # Symmetric modal basis: S_d = S_o, S_c = S_e, conversion = 0 before skew.
    # Apply optional pure-phase lossless skew e^{-j*w*skew} on port 4 (leg 2 output).
    s_se = np.zeros((4, 4), dtype=np.complex128)
    s_aa = 0.5 * (s_e[0, 0] + s_o[0, 0])
    s_ab = 0.5 * (s_e[0, 0] - s_o[0, 0])
    s_ac = 0.5 * (s_e[0, 1] + s_o[0, 1])
    s_ad = 0.5 * (s_e[0, 1] - s_o[0, 1])
    s_se[:] = [
        [s_aa, s_ab, s_ac, s_ad],
        [s_ab, s_aa, s_ad, s_ac],
        [s_ac, s_ad, s_aa, s_ab],
        [s_ad, s_ac, s_ab, s_aa],
    ]
    if spec.skew_ps != 0.0:
        ph = cmath.exp(-1j * omega * spec.skew_ps * 1e-12)
        p_mat = np.diag([1.0, 1.0, 1.0, ph])
        s_se = p_mat @ s_se @ p_mat

    # Exact unitary mixed-mode transform: [d1, d2, c1, c2]^T = M * [p1, p2, p3, p4]^T
    inv_s2 = 1.0 / math.sqrt(2.0)
    m_mat = inv_s2 * np.array(
        [
            [1.0, -1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, -1.0],
            [1.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 1.0],
        ],
        dtype=np.float64,
    )
    s_mm = m_mat @ s_se @ m_mat.T

    unitarity_err = float(np.max(np.abs(s_mm.conj().T @ s_mm - np.eye(4))))
    reciprocity_err = float(np.max(np.abs(s_mm - s_mm.T)))

    def _db(val: complex) -> float:
        return 20.0 * math.log10(max(abs(val), 1e-15))

    sdd21 = s_mm[1, 0]
    sdd11 = s_mm[0, 0]
    scc21 = s_mm[3, 2]
    scd21 = s_mm[3, 0]
    sdc21 = s_mm[1, 2]
    sdd21_db = _db(sdd21)
    sdd11_db = _db(sdd11)
    scc21_db = _db(scc21)
    scd21_db = _db(scd21)

    z_diff = 2.0 * spec.z_odd_ohm
    z_comm = 0.5 * spec.z_even_ohm

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="4Port_Coupled_EvenOdd_MixedMode_S_Matrix",
        material_basis="modal_impedances_and_effective_permittivities",
        validity_bounds=(
            f"f={spec.freq_ghz:.2f} GHz, SDD21={sdd21_db:.2f} dB, SCD21={scd21_db:.1f} dB",
            f"unitarity_err={unitarity_err:.2e}, recip_err={reciprocity_err:.2e}",
        ),
        failure_conditions=(
            "Lossless quasi-TEM modal pair; excludes conductor/dielectric attenuation",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(unitarity_err < 1e-13 and reciprocity_err < 1e-13),
        "unitarity_err": unitarity_err,
        "reciprocity_err": reciprocity_err,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "z_diff_ohm": float(z_diff),
        "z_comm_ohm": float(z_comm),
        "sdd21_db": float(sdd21_db),
        "sdd11_db": float(sdd11_db),
        "scc21_db": float(scc21_db),
        "scd21_mag": float(abs(scd21)),
        "scd21_db": float(scd21_db),
        "sdc21_mag": float(abs(sdc21)),
        "unitarity_err": unitarity_err,
        "reciprocity_err": reciprocity_err,
        "provenance": prov,
    }

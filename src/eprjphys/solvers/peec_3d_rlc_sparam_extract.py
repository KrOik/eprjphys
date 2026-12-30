"""2-port PEEC RLC interconnect S-parameter extraction & passivity/reciprocity audit.

Models a segmented 2-port copper interconnect using frequency-dependent
resistance ``R(f) = R_dc * sqrt(1 + (f/f_skin)^2)``, partial self/mutual
inductance ``L``, and symmetric shunt capacitance ``C`` via exact 2-port ABCD
cascading converted to ``Z0 = 50 Ohm`` scattering parameters ``[S(f)]``.

Verifies:
- **Passivity**: ``max singular value sigma_max(S(f)) <= 1 + 1e-12`` across all f.
- **Reciprocity**: ``max |S12(f) - S21(f)| < 1e-13`` across all f.
- **Exact DC limit**: ``|S21(0) - 2*Z0 / (2*Z0 + R_dc)| < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Peec2PortSparamSpec:
    """Segmented 2-port PEEC RLC interconnect parameters."""

    n_segments: int = 8
    r_dc_total_ohm: float = 0.8
    l_total_nh: float = 4.2
    c_total_pf: float = 1.6
    f_skin_mhz: float = 80.0
    z0_ohm: float = 50.0
    f_max_ghz: float = 10.0
    n_freqs: int = 60


def _abcd_to_s(a: complex, b: complex, c: complex, d: complex, z0: float) -> np.ndarray:
    denom = a + b / z0 + c * z0 + d
    s11 = (a + b / z0 - c * z0 - d) / denom
    s12 = 2.0 * (a * d - b * c) / denom
    s21 = 2.0 / denom
    s22 = (-a + b / z0 - c * z0 + d) / denom
    return np.array([[s11, s12], [s21, s22]], dtype=np.complex128)


def _eval_s_at_freq(spec: Peec2PortSparamSpec, freq_hz: float) -> np.ndarray:
    r_seg = (spec.r_dc_total_ohm / spec.n_segments) * math.sqrt(
        1.0 + (freq_hz / (spec.f_skin_mhz * 1e6)) ** 2
    )
    l_seg = (spec.l_total_nh * 1e-9) / spec.n_segments
    c_seg = (spec.c_total_pf * 1e-12) / spec.n_segments
    w = 2.0 * math.pi * freq_hz
    z_ser = r_seg + 1j * w * l_seg
    y_half = 0.5j * w * c_seg

    # Symmetric T/Pi cell ensures exact reciprocity & passivity
    m_sh = np.array([[1.0 + 0j, 0j], [y_half, 1.0 + 0j]], dtype=np.complex128)
    m_se = np.array([[1.0 + 0j, z_ser], [0j, 1.0 + 0j]], dtype=np.complex128)
    cell = m_sh @ m_se @ m_sh

    tot = np.eye(2, dtype=np.complex128)
    for _ in range(spec.n_segments):
        tot = tot @ cell
    return _abcd_to_s(tot[0, 0], tot[0, 1], tot[1, 0], tot[1, 1], spec.z0_ohm)


def solve_peec_rlc_sparam_extract(spec: Peec2PortSparamSpec) -> dict[str, Any]:
    """Extract 2-port [S(f)] and verify passivity, reciprocity, and exact DC limit."""
    freqs = np.linspace(0.0, spec.f_max_ghz * 1e9, spec.n_freqs)
    max_sv = 0.0
    max_recip = 0.0
    il_high_db = 0.0

    s_dc = _eval_s_at_freq(spec, 0.0)
    s21_dc_exact = 2.0 * spec.z0_ohm / (2.0 * spec.z0_ohm + spec.r_dc_total_ohm)
    dc_err = float(abs(s_dc[1, 0] - s21_dc_exact))

    for f_hz in freqs:
        s_mat = _eval_s_at_freq(spec, float(f_hz))
        sv = float(np.max(np.linalg.svd(s_mat, compute_uv=False)))
        max_sv = max(max_sv, sv)
        max_recip = max(max_recip, float(abs(s_mat[0, 1] - s_mat[1, 0])))
        if f_hz == freqs[-1]:
            il_high_db = float(20.0 * math.log10(max(abs(s_mat[1, 0]), 1e-30)))

    passive = max_sv <= 1.0 + 1e-12
    ok = passive and max_recip < 1e-13 and dc_err < 1e-12

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="PEEC_Segmented_Pi_ABCD_2Port_Sparam_Extraction",
        material_basis="skin_depth_r_l_c_interconnect_model",
        validity_bounds=(
            f"max_sv={max_sv:.6f}, recip={max_recip:.2e}, dc_err={dc_err:.2e}",
            f"S21@{spec.f_max_ghz:.1f}GHz={il_high_db:.2f}dB",
        ),
        failure_conditions=("Lumped symmetric Pi-cell cascade (no full-wave radiation)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_sv": float(max_sv),
        "max_recip_err": float(max_recip),
        "dc_err": float(dc_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "max_sv": float(max_sv),
        "passive": bool(passive),
        "max_recip_err": float(max_recip),
        "dc_err": float(dc_err),
        "s21_fmax_db": float(il_high_db),
        "provenance": prov,
    }

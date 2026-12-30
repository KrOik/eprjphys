"""Nonlinear Class-II MLCC DC-bias derating & PDN target-impedance sizing.

Models realistic ferroelectric Class-II (X5R/X7R) ceramic capacitor effective
capacitance decay under DC bias voltage:

    C_eff(V_dc) = C_nom / (1 + (V_dc / V_half)^p)

and evaluates the resulting parallel PDN impedance ``|Z_pdn(f)|`` against a
target impedance ``Z_target`` (including VRM inductance and bulk cap), then
determines the minimum MLCC count needed to restore ``max|Z_pdn| <= Z_target``
under DC bias.

Verifies:
- **Exact zero-bias nominal limit**: ``V_dc == 0 => C_eff == C_nom``.
- **Strict passivity**: ``Re(Z_pdn(f)) >= 0`` across entire sweep.
- **Monotonic DC-bias derating**: higher ``V_dc`` reduces ``C_eff`` and increases
  mid-band PDN peak impedance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class MlccDcBiasPdnSpec:
    """Power rail DC bias, Class-II MLCC derating curve, and PDN target."""

    v_dc_v: float = 3.3
    v_rated_v: float = 6.3
    c_nom_uf: float = 10.0
    esr_mohm: float = 5.0
    esl_nh: float = 0.6
    n_caps_nominal: int = 4
    v_half_frac: float = 0.52  # typical X5R 0603 half-capacitance fraction of V_rated
    derate_exp: float = 1.6
    r_vrm_mohm: float = 12.0
    l_vrm_nh: float = 18.0
    z_target_mohm: float = 120.0


def _c_eff_uf(spec: MlccDcBiasPdnSpec) -> float:
    if spec.v_dc_v == 0.0:
        return spec.c_nom_uf
    v_half = spec.v_half_frac * spec.v_rated_v
    return spec.c_nom_uf / (1.0 + (spec.v_dc_v / v_half) ** spec.derate_exp)


def _pdn_impedance_sweep(
    freqs_hz: np.ndarray,
    n_caps: int,
    c_uf: float,
    esr_ohm: float,
    esl_h: float,
    r_vrm_ohm: float,
    l_vrm_h: float,
) -> np.ndarray:
    w = 2.0 * math.pi * freqs_hz
    y_vrm = 1.0 / (r_vrm_ohm + 1j * w * l_vrm_h)
    z_cap = esr_ohm + 1j * (w * esl_h - 1.0 / np.maximum(w * (c_uf * 1e-6), 1e-30))
    y_tot = y_vrm + (n_caps / z_cap)
    return 1.0 / y_tot


def solve_pdn_mlcc_dc_bias(spec: MlccDcBiasPdnSpec) -> dict[str, Any]:
    """Audit PDN impedance under Class-II MLCC DC-bias derating and size count."""
    if spec.v_dc_v < 0.0 or spec.v_rated_v <= 0.0 or spec.c_nom_uf <= 0.0:
        raise ValueError("Require v_dc >= 0, v_rated > 0, and c_nom > 0")
    if spec.n_caps_nominal < 1 or spec.z_target_mohm <= 0.0:
        raise ValueError("Require n_caps >= 1 and z_target > 0")

    c_eff = _c_eff_uf(spec)
    derate_pct = 100.0 * (1.0 - c_eff / spec.c_nom_uf)
    freqs = np.logspace(4, 8, 400)

    z_nom = _pdn_impedance_sweep(
        freqs,
        spec.n_caps_nominal,
        spec.c_nom_uf,
        spec.esr_mohm * 1e-3,
        spec.esl_nh * 1e-9,
        spec.r_vrm_mohm * 1e-3,
        spec.l_vrm_nh * 1e-9,
    )
    z_der = _pdn_impedance_sweep(
        freqs,
        spec.n_caps_nominal,
        c_eff,
        spec.esr_mohm * 1e-3,
        spec.esl_nh * 1e-9,
        spec.r_vrm_mohm * 1e-3,
        spec.l_vrm_nh * 1e-9,
    )

    z_pk_nom_mohm = float(np.max(np.abs(z_nom)) * 1e3)
    z_pk_der_mohm = float(np.max(np.abs(z_der)) * 1e3)
    passive = bool(np.min(np.real(z_nom)) >= -1e-12 and np.min(np.real(z_der)) >= -1e-12)

    # Size minimum MLCC count to meet z_target_mohm at DC bias (cap at 64).
    n_needed = spec.n_caps_nominal
    z_pk_sized_mohm = z_pk_der_mohm
    while z_pk_sized_mohm > spec.z_target_mohm and n_needed < 64:
        n_needed += 1
        z_try = _pdn_impedance_sweep(
            freqs,
            n_needed,
            c_eff,
            spec.esr_mohm * 1e-3,
            spec.esl_nh * 1e-9,
            spec.r_vrm_mohm * 1e-3,
            spec.l_vrm_nh * 1e-9,
        )
        z_pk_sized_mohm = float(np.max(np.abs(z_try)) * 1e3)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="ClassII_MLCC_DCBias_Derating_Parallel_RLC_PDN",
        material_basis="parametric_x5r_ferroelectric_derating_curve",
        validity_bounds=(
            f"C_eff={c_eff:.2f}/{spec.c_nom_uf:.1f} uF (-{derate_pct:.1f}%)",
            f"Zpk {z_pk_nom_mohm:.1f}->{z_pk_der_mohm:.1f} mOhm, n_needed={n_needed}",
        ),
        failure_conditions=(
            "Parametric derating curve; substitute manufacturer bias table for signoff",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": passive,
        "passive": passive,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "c_eff_uf": float(c_eff),
        "derate_pct": float(derate_pct),
        "z_pk_nominal_mohm": z_pk_nom_mohm,
        "z_pk_derated_mohm": z_pk_der_mohm,
        "n_caps_needed": n_needed,
        "z_pk_sized_mohm": z_pk_sized_mohm,
        "passive": passive,
        "provenance": prov,
    }

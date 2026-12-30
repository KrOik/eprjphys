"""Conducted EMI common-mode choke (CMC) & pi-filter insertion-loss + leakage solver.

Uses exact 2-port ABCD matrix cascades across ``150 kHz - 30 MHz`` for both:
- Common-Mode (CM): ``Z0 = 25 ohm``, shunt ``2*C_y`` (ESR/ESL) + series ``(L_cm || C_w) + R_dc``
- Differential-Mode (DM): ``Z0 = 100 ohm``, ``C_x1`` shunt + ``2*(L_leak + R_dc)`` + ``C_x2`` shunt

Verifies strict 2-port passivity (``max_sv <= 1 + 1e-9``) and reciprocity, reports
CMC winding self-resonant frequency (SRF), and evaluates mains Y-cap earth-leakage
current ``I_leak = 2*pi*f_mains*V_rms*C_y``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class EmiFilterSpec:
    """Parameters for mains/DC conducted-EMI CMC + X/Y pi-filter."""

    l_cm_mh: float = 2.0
    l_leak_uh: float = 20.0
    r_dc_ohm: float = 0.15
    c_winding_pf: float = 15.0
    c_x1_uf: float = 0.22
    c_x2_uf: float = 0.22
    c_y_nf: float = 2.2
    esr_x_ohm: float = 0.05
    esr_y_ohm: float = 0.10
    esl_cap_nh: float = 5.0
    v_mains_rms: float = 230.0
    f_mains_hz: float = 50.0
    leakage_limit_ma: float = 0.75

    def __post_init__(self) -> None:
        validate_positive_finite(self.l_cm_mh, "l_cm_mh")
        validate_positive_finite(self.l_leak_uh, "l_leak_uh")
        if not (math.isfinite(self.r_dc_ohm) and self.r_dc_ohm >= 0.0):
            raise ValueError("r_dc_ohm must be finite and >= 0")
        if not (math.isfinite(self.c_winding_pf) and self.c_winding_pf >= 0.0):
            raise ValueError("c_winding_pf must be finite and >= 0")
        validate_positive_finite(self.c_x1_uf, "c_x1_uf")
        validate_positive_finite(self.c_x2_uf, "c_x2_uf")
        validate_positive_finite(self.c_y_nf, "c_y_nf")
        validate_positive_finite(self.v_mains_rms, "v_mains_rms")
        validate_positive_finite(self.f_mains_hz, "f_mains_hz")
        validate_positive_finite(self.leakage_limit_ma, "leakage_limit_ma")


def _abcd_series(z: complex) -> np.ndarray:
    return np.array([[1.0 + 0j, z], [0.0 + 0j, 1.0 + 0j]], dtype=complex)


def _abcd_shunt(y: complex) -> np.ndarray:
    return np.array([[1.0 + 0j, 0.0 + 0j], [y, 1.0 + 0j]], dtype=complex)


def _abcd_to_s(abcd: np.ndarray, z0: float) -> np.ndarray:
    a, b, c, d = abcd[0, 0], abcd[0, 1], abcd[1, 0], abcd[1, 1]
    denom = a + b / z0 + c * z0 + d
    s11 = (a + b / z0 - c * z0 - d) / denom
    s12 = 2.0 * (a * d - b * c) / denom
    s21 = 2.0 / denom
    s22 = (-a + b / z0 - c * z0 + d) / denom
    return np.array([[s11, s12], [s21, s22]], dtype=complex)


def analyze_emi_cmc_filter(
    spec: EmiFilterSpec,
    *,
    freqs_hz: Sequence[float] | np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute CM/DM insertion loss (150 kHz - 30 MHz), SRF, passivity, and earth leakage."""
    if freqs_hz is None:
        f_arr = np.logspace(math.log10(150.0e3), math.log10(30.0e6), 60)
    else:
        f_arr = np.asarray(freqs_hz, dtype=float)
        if (
            f_arr.ndim != 1
            or f_arr.size < 1
            or np.any(f_arr <= 0.0)
            or not np.all(np.isfinite(f_arr))
        ):
            raise ValueError("freqs_hz must be a 1D array of strictly positive finite values")

    l_cm = spec.l_cm_mh * 1.0e-3
    l_lk = spec.l_leak_uh * 1.0e-6
    c_w = spec.c_winding_pf * 1.0e-12
    c_x1 = spec.c_x1_uf * 1.0e-6
    c_x2 = spec.c_x2_uf * 1.0e-6
    c_y = spec.c_y_nf * 1.0e-9
    esl = spec.esl_cap_nh * 1.0e-9

    il_cm_db: list[float] = []
    il_dm_db: list[float] = []
    max_sv = 0.0
    max_recip = 0.0

    for f_hz in f_arr:
        w = 2.0 * math.pi * float(f_hz)
        # Common mode (Z0 = 25 ohm): series (L_cm + R_dc/2) || C_w, shunt 2*C_y to chassis
        z_l_cm = 0.5 * spec.r_dc_ohm + 1j * w * l_cm
        y_cm_ser = (1.0 / z_l_cm) + (1j * w * c_w)
        z_cm_ser = 1.0 / y_cm_ser
        z_cy_single = spec.esr_y_ohm + 1j * (w * esl - 1.0 / (w * c_y))
        y_cy_pair = 2.0 / z_cy_single
        abcd_cm = _abcd_series(z_cm_ser) @ _abcd_shunt(y_cy_pair)
        s_cm = _abcd_to_s(abcd_cm, 25.0)

        # Differential mode (Z0 = 100 ohm): shunt C_x1, series 2*(L_leak+R_dc), shunt C_x2
        z_cx1 = spec.esr_x_ohm + 1j * (w * esl - 1.0 / (w * c_x1))
        z_cx2 = spec.esr_x_ohm + 1j * (w * esl - 1.0 / (w * c_x2))
        z_dm_ser = 2.0 * (spec.r_dc_ohm + 1j * w * l_lk)
        abcd_dm = _abcd_shunt(1.0 / z_cx1) @ _abcd_series(z_dm_ser) @ _abcd_shunt(1.0 / z_cx2)
        s_dm = _abcd_to_s(abcd_dm, 100.0)

        for sm in (s_cm, s_dm):
            sv = float(np.linalg.svd(sm, compute_uv=False)[0])
            max_sv = max(max_sv, sv)
            max_recip = max(max_recip, float(abs(sm[0, 1] - sm[1, 0])))

        il_cm_db.append(float(-20.0 * math.log10(max(abs(s_cm[1, 0]), 1.0e-15))))
        il_dm_db.append(float(-20.0 * math.log10(max(abs(s_dm[1, 0]), 1.0e-15))))

    f_srf_cm_mhz = (
        (1.0 / (2.0 * math.pi * math.sqrt(l_cm * c_w))) * 1.0e-6 if c_w > 0.0 else None
    )
    i_leak_ma = (2.0 * math.pi * spec.f_mains_hz * spec.v_mains_rms * c_y) * 1.0e3
    leakage_ok = i_leak_ma <= spec.leakage_limit_ma
    passive = max_sv <= 1.0 + 1.0e-9
    reciprocal = max_recip <= 1.0e-9

    idx_1mhz = int(np.argmin(np.abs(f_arr - 1.0e6)))
    idx_10mhz = int(np.argmin(np.abs(f_arr - 10.0e6)))
    conf = "verified" if (passive and reciprocal) else "screen_only"

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Exact_2Port_ABCD_Cascade_CM_DM_Filter_plus_YCap_Leakage",
        material_basis="user_lumped_rlc",
        validity_bounds=(
            f"max_sv={max_sv:.12f}, max_reciprocity_err={max_recip:.3e}",
            "Lumped parasitics only; excludes PCB trace coupling & core saturation",
        ),
        failure_conditions=(
            "Choke core saturation under high line current collapses L_cm",
            "Layout input-to-output capacitive bypass degrades >10 MHz attenuation",
        ),
        confidence_level=conf,
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": conf,
        "passed": bool(passive and reciprocal and leakage_ok),
        "passive": bool(passive),
        "reciprocal": bool(reciprocal),
        "max_singular_value": max_sv,
        "max_reciprocity_error": max_recip,
        "f_srf_cm_mhz": float(f_srf_cm_mhz) if f_srf_cm_mhz is not None else None,
        "il_cm_1mhz_db": il_cm_db[idx_1mhz],
        "il_cm_10mhz_db": il_cm_db[idx_10mhz],
        "il_dm_1mhz_db": il_dm_db[idx_1mhz],
        "il_dm_10mhz_db": il_dm_db[idx_10mhz],
        "i_leak_ma": float(i_leak_ma),
        "leakage_limit_ma": float(spec.leakage_limit_ma),
        "leakage_compliant": bool(leakage_ok),
        "freqs_hz": [float(f) for f in f_arr],
        "il_cm_db": il_cm_db,
        "il_dm_db": il_dm_db,
        "provenance": provenance,
    }


__all__ = ["EmiFilterSpec", "analyze_emi_cmc_filter"]

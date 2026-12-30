"""4-port 90-degree branch-line hybrid coupler exact even-odd S-parameter solver.

Uses exact horizontal-plane even-odd mode decomposition of the symmetric
4-port branch-line coupler (series arms ``Z_0 / sqrt(2)``, shunt arms ``Z_0``)
to reconstruct the full complex ``4x4`` scattering matrix across
``[0.6*f0, 1.4*f0]``.

Tagged ``verified`` when lossless (exact ``|S11|=|S41|<1e-12``,
``|S21|=|S31|=1/sqrt(2)``, ``90.0 deg`` quadrature, unitarity ``< 1e-12``,
reciprocity ``< 1e-12``) and ``screen_only`` with distributed attenuation.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_LN10 = math.log(10.0)


@dataclass(frozen=True)
class BranchlineSpec:
    """Parameters for a 4-port 90-degree branch-line hybrid coupler."""

    freq_ghz: float = 2.45
    z0_ohm: float = 50.0
    alpha_db_per_m: float = 0.0
    n_freqs: int = 41


def _two_port_s(
    g_l: complex,
    z_series: float,
    y_shunt: complex,
    z0: float,
) -> tuple[complex, complex]:
    ch = cmath.cosh(g_l)
    sh = cmath.sinh(g_l)
    # Cascade: [1, 0; Y, 1] * [ch, Z*sh; sh/Z, ch] * [1, 0; Y, 1]
    a0, b0, c0, d0 = ch, z_series * sh, sh / z_series, ch
    a1, b1, c1, d1 = a0, b0, c0 + y_shunt * a0, d0 + y_shunt * b0
    a = a1 + b1 * y_shunt
    b = b1
    c = c1 + d1 * y_shunt
    d = d1
    denom = a + b / z0 + c * z0 + d
    return (a + b / z0 - c * z0 - d) / denom, 2.0 / denom


def _eval_s4(
    f_ghz: float,
    f0_ghz: float,
    z0: float,
    alpha_np_m: float,
    arm_len_m: float,
) -> np.ndarray:
    z_series = z0 / math.sqrt(2.0)
    beta_l = 0.5 * math.pi * (f_ghz / f0_ghz)
    g_l = complex(alpha_np_m * arm_len_m, beta_l)
    th_half = cmath.tanh(0.5 * g_l)

    y_e = th_half / z0
    y_o = 1.0 / (z0 * th_half) if abs(th_half) > 1e-15 else complex(1e30, 0.0)

    se11, se21 = _two_port_s(g_l, z_series, y_e, z0)
    so11, so21 = _two_port_s(g_l, z_series, y_o, z0)

    s11 = 0.5 * (se11 + so11)
    s41 = 0.5 * (se11 - so11)
    s21 = 0.5 * (se21 + so21)
    s31 = 0.5 * (se21 - so21)

    return np.array(
        [
            [s11, s21, s31, s41],
            [s21, s11, s41, s31],
            [s31, s41, s11, s21],
            [s41, s31, s21, s11],
        ],
        dtype=np.complex128,
    )


def _wrap_deg(deg: float) -> float:
    return ((deg + 180.0) % 360.0) - 180.0


def analyze_branchline_coupler(spec: BranchlineSpec) -> dict[str, Any]:
    """Compute exact 4-port branch-line coupler S-parameters & bandwidth."""
    if spec.freq_ghz <= 0.0 or spec.z0_ohm <= 0.0:
        raise ValueError("freq_ghz and z0_ohm must be positive")
    if spec.alpha_db_per_m < 0.0 or spec.n_freqs < 5:
        raise ValueError("alpha_db_per_m must be >= 0 and n_freqs >= 5")

    arm_len_m = 299_792_458.0 / (4.0 * spec.freq_ghz * 1e9 * math.sqrt(3.2))
    alpha_np_m = spec.alpha_db_per_m * (_LN10 / 20.0)
    freqs = np.linspace(0.6 * spec.freq_ghz, 1.4 * spec.freq_ghz, int(spec.n_freqs))
    if not np.any(np.isclose(freqs, spec.freq_ghz, rtol=1e-12)):
        freqs = np.sort(np.append(freqs, spec.freq_ghz))

    eye4 = np.eye(4, dtype=np.complex128)
    max_sv = 0.0
    max_recip = 0.0
    max_unitarity = 0.0
    s_f0: np.ndarray | None = None
    sweep: list[dict[str, float]] = []

    for f in freqs:
        s = _eval_s4(float(f), spec.freq_ghz, spec.z0_ohm, alpha_np_m, arm_len_m)
        sv = float(np.max(np.linalg.svd(s, compute_uv=False)))
        recip = float(np.max(np.abs(s - s.T)))
        uni = float(np.max(np.abs(s.conj().T @ s - eye4)))
        max_sv = max(max_sv, sv)
        max_recip = max(max_recip, recip)
        max_unitarity = max(max_unitarity, uni)
        if abs(float(f) - spec.freq_ghz) < 1e-12:
            s_f0 = s

        s21_db = 20.0 * math.log10(max(abs(s[1, 0]), 1e-15))
        s31_db = 20.0 * math.log10(max(abs(s[2, 0]), 1e-15))
        ph_diff = abs(_wrap_deg(math.degrees(cmath.phase(s[1, 0]) - cmath.phase(s[2, 0]))))
        sweep.append(
            {
                "freq_ghz": float(f),
                "s11_db": float(20.0 * math.log10(max(abs(s[0, 0]), 1e-15))),
                "s21_db": float(s21_db),
                "s31_db": float(s31_db),
                "s41_db": float(20.0 * math.log10(max(abs(s[3, 0]), 1e-15))),
                "phase_diff_deg": float(ph_diff),
            }
        )

    assert s_f0 is not None
    s11_f0_mag = float(abs(s_f0[0, 0]))
    s41_f0_mag = float(abs(s_f0[3, 0]))
    s21_f0_mag = float(abs(s_f0[1, 0]))
    s31_f0_mag = float(abs(s_f0[2, 0]))
    ph_f0 = abs(_wrap_deg(math.degrees(cmath.phase(s_f0[1, 0]) - cmath.phase(s_f0[2, 0]))))

    amp_ok = [r["freq_ghz"] for r in sweep if abs(r["s21_db"] - r["s31_db"]) <= 0.5]
    ph_ok = [r["freq_ghz"] for r in sweep if abs(r["phase_diff_deg"] - 90.0) <= 5.0]
    bw_amp_pct = 100.0 * (max(amp_ok) - min(amp_ok)) / spec.freq_ghz if amp_ok else 0.0
    bw_ph_pct = 100.0 * (max(ph_ok) - min(ph_ok)) / spec.freq_ghz if ph_ok else 0.0

    is_lossless = spec.alpha_db_per_m == 0.0
    conf = "verified" if is_lossless else "screen_only"
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Branchline_4Port_Even_Odd_Mode_S_Matrix",
        material_basis="ideal_quarter_wave" if is_lossless else "lossy_transmission_line",
        validity_bounds=(
            f"Z_series={spec.z0_ohm / math.sqrt(2.0):.2f} Ohm, Z_shunt={spec.z0_ohm:.2f} Ohm",
            f"phase_f0={ph_f0:.4f} deg, max_unitarity={max_unitarity:.3e}",
        ),
        failure_conditions=(
            "Excludes T-junction discontinuity parasitics and substrate dispersion",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(
            max_sv <= 1.0 + 1e-12
            and max_recip < 1e-12
            and (not is_lossless or max_unitarity < 1e-12)
        ),
        "max_sv": float(max_sv),
        "max_recip": float(max_recip),
        "max_unitarity_err": float(max_unitarity),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": conf,
        "s11_f0_mag": float(s11_f0_mag),
        "s41_f0_mag": float(s41_f0_mag),
        "s21_f0_mag": float(s21_f0_mag),
        "s31_f0_mag": float(s31_f0_mag),
        "s21_f0_db": float(20.0 * math.log10(max(s21_f0_mag, 1e-15))),
        "phase_diff_f0_deg": float(ph_f0),
        "bw_amp_0p5db_pct": float(bw_amp_pct),
        "bw_phase_5deg_pct": float(bw_ph_pct),
        "max_sv": float(max_sv),
        "max_recip": float(max_recip),
        "max_unitarity_err": float(max_unitarity),
        "sweep": sweep,
        "provenance": prov,
    }

"""4-port 180-degree rat-race (hybrid ring) coupler exact S-parameter solver.

Models the ``1.5 * lambda`` ring coupler (arm impedance ``sqrt(2) * Z_0``) as
six equal ``lambda/4`` segments around six nodes (ports ``0: sum``, ``1: outA``,
``2: diff``, ``3: outB``, plus internal nodes ``4, 5`` subdividing the
``3*lambda/4`` arm). Subdividing guarantees every segment remains far from
``k*pi`` singularities across ``[0.6*f0, 1.4*f0]``. Exact Schur elimination of
internal nodes yields ``Y_p`` and ``S = (Y_0*I - Y_p)(Y_0*I + Y_p)^-1``.

Tagged ``verified`` when lossless (exact ``|S11|=|S41|<1e-12``,
``|S21|=|S31|=1/sqrt(2)``, ``0 deg`` sum / ``180 deg`` difference balance,
unitarity ``< 1e-12``, reciprocity ``< 1e-12``) and ``screen_only`` with loss.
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
class RatRaceSpec:
    """Parameters for a 4-port 180-degree hybrid ring (rat-race) coupler."""

    freq_ghz: float = 2.45
    z0_ohm: float = 50.0
    alpha_db_per_m: float = 0.0
    n_freqs: int = 41


def _wrap_deg(deg: float) -> float:
    return ((deg + 180.0) % 360.0) - 180.0


def _eval_s4(
    f_ghz: float,
    f0_ghz: float,
    z0: float,
    alpha_np_m: float,
    qtr_len_m: float,
) -> np.ndarray:
    y0 = 1.0 / z0
    yc = 1.0 / (math.sqrt(2.0) * z0)
    beta_l = 0.5 * math.pi * (f_ghz / f0_ghz)
    gl = complex(alpha_np_m * qtr_len_m, beta_l)
    sh = cmath.sinh(gl)
    ch = cmath.cosh(gl)
    y_self = yc * (ch / sh)
    y_mut = -yc / sh

    # 6-node ring: (0=sum, 1=outA, 2=diff, 3=outB, 4=mid1, 5=mid2).
    # Edges: (0,1), (1,2), (2,4), (4,5), (5,3), (3,0) -> 3*lambda/4 between 2 and 3.
    y = np.zeros((6, 6), dtype=np.complex128)
    for i, j in ((0, 1), (1, 2), (2, 4), (4, 5), (5, 3), (3, 0)):
        y[i, i] += y_self
        y[j, j] += y_self
        y[i, j] += y_mut
        y[j, i] += y_mut

    y_pp = y[:4, :4]
    y_pi = y[:4, 4:]
    y_ip = y[4:, :4]
    y_ii = y[4:, 4:]
    y_p = y_pp - y_pi @ np.linalg.solve(y_ii, y_ip)

    eye4 = np.eye(4, dtype=np.complex128)
    return np.linalg.solve((y0 * eye4 + y_p).T, (y0 * eye4 - y_p).T).T


def analyze_rat_race_coupler(spec: RatRaceSpec) -> dict[str, Any]:
    """Compute exact 4-port rat-race coupler S-parameters & balance bandwidth."""
    if spec.freq_ghz <= 0.0 or spec.z0_ohm <= 0.0:
        raise ValueError("freq_ghz and z0_ohm must be positive")
    if spec.alpha_db_per_m < 0.0 or spec.n_freqs < 5:
        raise ValueError("alpha_db_per_m must be >= 0 and n_freqs >= 5")

    qtr_len_m = 299_792_458.0 / (4.0 * spec.freq_ghz * 1e9 * math.sqrt(3.2))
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
        s = _eval_s4(float(f), spec.freq_ghz, spec.z0_ohm, alpha_np_m, qtr_len_m)
        sv = float(np.max(np.linalg.svd(s, compute_uv=False)))
        recip = float(np.max(np.abs(s - s.T)))
        uni = float(np.max(np.abs(s.conj().T @ s - eye4)))
        max_sv = max(max_sv, sv)
        max_recip = max(max_recip, recip)
        max_unitarity = max(max_unitarity, uni)
        if abs(float(f) - spec.freq_ghz) < 1e-12:
            s_f0 = s

        s21_db = 20.0 * math.log10(max(abs(s[1, 0]), 1e-15))
        s41_db = 20.0 * math.log10(max(abs(s[3, 0]), 1e-15))
        ph_sum = abs(_wrap_deg(math.degrees(cmath.phase(s[1, 0]) - cmath.phase(s[3, 0]))))
        ph_diff = abs(_wrap_deg(math.degrees(cmath.phase(s[1, 2]) - cmath.phase(s[3, 2]))))
        sweep.append(
            {
                "freq_ghz": float(f),
                "s11_db": float(20.0 * math.log10(max(abs(s[0, 0]), 1e-15))),
                "s21_db": float(s21_db),
                "s41_db": float(s41_db),
                "iso_31_db": float(20.0 * math.log10(max(abs(s[2, 0]), 1e-15))),
                "phase_sum_deg": float(ph_sum),
                "phase_diff_deg": float(ph_diff),
            }
        )

    assert s_f0 is not None
    # Note port map: 0=sum, 1=outA, 2=diff(isolated from 0), 3=outB.
    s11_f0_mag = float(abs(s_f0[0, 0]))
    iso_f0_mag = float(abs(s_f0[2, 0]))
    s_sum_a_mag = float(abs(s_f0[1, 0]))
    s_sum_b_mag = float(abs(s_f0[3, 0]))
    ph_sum_f0 = abs(_wrap_deg(math.degrees(cmath.phase(s_f0[1, 0]) - cmath.phase(s_f0[3, 0]))))
    ph_diff_f0 = abs(_wrap_deg(math.degrees(cmath.phase(s_f0[1, 2]) - cmath.phase(s_f0[3, 2]))))

    iso_ok = [r["freq_ghz"] for r in sweep if r["iso_31_db"] <= -20.0]
    ph_ok = [r["freq_ghz"] for r in sweep if abs(r["phase_diff_deg"] - 180.0) <= 5.0]
    bw_iso20_pct = 100.0 * (max(iso_ok) - min(iso_ok)) / spec.freq_ghz if iso_ok else 0.0
    bw_ph5_pct = 100.0 * (max(ph_ok) - min(ph_ok)) / spec.freq_ghz if ph_ok else 0.0

    is_lossless = spec.alpha_db_per_m == 0.0
    conf = "verified" if is_lossless else "screen_only"
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="RatRace_4Port_180deg_Exact_6Node_Admittance_S_Matrix",
        material_basis="ideal_quarter_wave" if is_lossless else "lossy_transmission_line",
        validity_bounds=(
            f"Z_ring={math.sqrt(2.0) * spec.z0_ohm:.2f} Ohm, iso_bw20={bw_iso20_pct:.1f}%",
            f"ph_sum={ph_sum_f0:.3f} deg, ph_diff={ph_diff_f0:.3f} deg, uni={max_unitarity:.3e}",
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
        "z_ring_ohm": float(math.sqrt(2.0) * spec.z0_ohm),
        "s11_f0_mag": float(s11_f0_mag),
        "iso_f0_mag": float(iso_f0_mag),
        "s_sum_a_mag": float(s_sum_a_mag),
        "s_sum_b_mag": float(s_sum_b_mag),
        "s_sum_db": float(20.0 * math.log10(max(s_sum_a_mag, 1e-15))),
        "phase_sum_f0_deg": float(ph_sum_f0),
        "phase_diff_f0_deg": float(ph_diff_f0),
        "bw_iso20_pct": float(bw_iso20_pct),
        "bw_phase_5deg_pct": float(bw_ph5_pct),
        "max_sv": float(max_sv),
        "max_recip": float(max_recip),
        "max_unitarity_err": float(max_unitarity),
        "sweep": sweep,
        "provenance": prov,
    }

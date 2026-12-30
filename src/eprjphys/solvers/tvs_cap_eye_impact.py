"""High-speed ESD TVS diode parasitic capacitance & eye-bandwidth impact solver.

Models an ESD protection diode (shunt capacitance ``C_j``) on a matched
high-speed line (``Z_0``) as an exact lossless 2-port ABCD network, computes
``-3 dB`` bandwidth, Nyquist insertion loss & return loss, TDR capacitive dip
for a given edge rise time ``t_r``, and recommends maximum allowable ``C_j``
for a target insertion-loss budget at Nyquist.

Verifies exact lossless passivity ``|S11|^2 + |S21|^2 == 1`` to ``< 1e-12``.
``abcd_confidence`` is ``verified``; system eye rating is tagged ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class TvsEyeSpec:
    """Parameters for high-speed serial link ESD TVS capacitive loading."""

    data_rate_gbps: float = 10.0
    z0_ohm: float = 50.0
    c_tvs_pf: float = 0.35
    rise_time_ps: float = 35.0
    il_budget_db: float = 0.5
    n_tvs: int = 1


def _shunt_cap_s(f_hz: float, c_tot_f: float, z0: float) -> tuple[complex, complex]:
    w = 2.0 * math.pi * f_hz
    yc = complex(0.0, w * c_tot_f)
    # ABCD = [1, 0; yc, 1]
    denom = 2.0 + yc * z0
    s11 = (-yc * z0) / denom
    s21 = 2.0 / denom
    return s11, s21


def analyze_tvs_cap_eye_impact(spec: TvsEyeSpec) -> dict[str, Any]:
    """Evaluate TVS diode capacitance loading on high-speed channel BW & TDR."""
    if spec.data_rate_gbps <= 0.0 or spec.z0_ohm <= 0.0 or spec.c_tvs_pf <= 0.0:
        raise ValueError("data_rate_gbps, z0_ohm, and c_tvs_pf must be positive")
    if spec.rise_time_ps <= 0.0 or spec.il_budget_db <= 0.0 or spec.n_tvs < 1:
        raise ValueError("rise_time_ps, il_budget_db must be > 0 and n_tvs >= 1")

    c_tot_f = spec.n_tvs * spec.c_tvs_pf * 1e-12
    z0 = spec.z0_ohm
    f_nyq_hz = 0.5 * spec.data_rate_gbps * 1e9

    # Exact -3 dB pole: |S21|^2 = 1 / (1 + (w * C * Z0 / 2)^2) = 0.5 => w*C*Z0/2 = 1.
    f_3db_ghz = (1.0 / (math.pi * z0 * c_tot_f)) * 1e-9

    s11_nyq, s21_nyq = _shunt_cap_s(f_nyq_hz, c_tot_f, z0)
    il_nyq_db = -20.0 * math.log10(max(abs(s21_nyq), 1e-15))
    rl_nyq_db = -20.0 * math.log10(max(abs(s11_nyq), 1e-15))

    # Passivity error across sweep [0.1, 2.0] * f_nyq.
    freqs = np.linspace(0.1 * f_nyq_hz, 2.0 * f_nyq_hz, 21)
    max_pass_err = 0.0
    for f in freqs:
        s11, s21 = _shunt_cap_s(float(f), c_tot_f, z0)
        max_pass_err = max(max_pass_err, abs(abs(s11) ** 2 + abs(s21) ** 2 - 1.0))

    # TDR capacitive impedance dip estimate: Gamma_pk ~= -Z0 * C / (2 * t_r).
    t_r_s = spec.rise_time_ps * 1e-12
    tau_rc = 0.5 * z0 * c_tot_f
    gamma_tdr_pk = -min(0.95, tau_rc / max(t_r_s, 1e-15))
    z_dip_ohm = z0 * (1.0 + gamma_tdr_pk) / max(1.0 - gamma_tdr_pk, 1e-9)

    # Maximum allowable total C for il_budget_db at Nyquist.
    # 1 + (pi * f_nyq * Z0 * C)^2 = 10^(il_budget_db / 10)
    c_max_f = math.sqrt(max(10.0 ** (spec.il_budget_db / 10.0) - 1.0, 0.0)) / (
        math.pi * f_nyq_hz * z0
    )
    c_max_per_tvs_pf = (c_max_f / spec.n_tvs) * 1e12

    if il_nyq_db <= spec.il_budget_db and rl_nyq_db >= 15.0:
        status = "pass"
    elif il_nyq_db <= spec.il_budget_db * 1.5 and rl_nyq_db >= 10.0:
        status = "warn"
    else:
        status = "cap_excess"

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Shunt_Capacitive_TVS_Exact_2Port_ABCD",
        material_basis="ideal_lumped_diode_junction_capacitance",
        validity_bounds=(
            f"f_3dB={f_3db_ghz:.2f} GHz, IL@Nyq={il_nyq_db:.3f} dB, Cmax={c_max_per_tvs_pf:.3f} pF",
            f"max_pass_err={max_pass_err:.3e}",
        ),
        failure_conditions=(
            "Excludes package lead inductance (can partially peak/compensate C_j)",
            "Excludes dynamic voltage-dependent C_j(V) nonlinearity",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_pass_err < 1e-12),
        "max_pass_err": float(max_pass_err),
    }

    return {
        "model_basis": "analytical",
        "abcd_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "f_nyq_ghz": float(f_nyq_hz * 1e-9),
        "f_3db_ghz": float(f_3db_ghz),
        "il_nyq_db": float(il_nyq_db),
        "rl_nyq_db": float(rl_nyq_db),
        "z_tdr_dip_ohm": float(z_dip_ohm),
        "gamma_tdr_pk": float(gamma_tdr_pk),
        "c_max_per_tvs_pf": float(c_max_per_tvs_pf),
        "max_pass_err": float(max_pass_err),
        "provenance": prov,
    }

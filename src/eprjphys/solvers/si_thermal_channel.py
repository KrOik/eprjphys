"""Temperature-corner causal high-speed channel loss and nonlinear IBIS eye closure."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from eprjphys.solvers.ibis_transient import solve_ibis_prbs_eye
from eprjphys.solvers.multiphysics_core import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    ConservationAudit,
    PhysicsProvenance,
    copper_resistivity,
)
from eprjphys.solvers.si_line_rlgc import LineSpec, line_abcd, scattering


def solve_channel_thermal_corners(
    line_spec: LineSpec,
    f_hz: Sequence[float] | np.ndarray,
    *,
    temps_c: Sequence[float] = (25.0, 65.0, 85.0, 105.0),
    tan_delta_temp_coeff_per_k: float = 0.0015,
    ibis_driver: Any | None = None,
    bit_rate_gbps: float = 1.0,
    n_bits: int = 36,
    warmup_bits: int = 6,
    samples_per_ui: int = 24,
    w_rise: Any = None,
    w_fall: Any = None,
) -> dict[str, Any]:
    """Evaluate causal insertion/return loss and optional nonlinear PRBS eye across temperatures."""
    f = np.asarray(f_hz, dtype=float)
    if f.ndim != 1 or f.size < 2 or np.any(~np.isfinite(f)) or np.any(f <= 0.0):
        raise ValueError("f_hz must be a 1D array of strictly positive finite frequencies")
    if not temps_c:
        raise ValueError("temps_c must be non-empty")
    if not math.isfinite(float(tan_delta_temp_coeff_per_k)) or tan_delta_temp_coeff_per_k < 0.0:
        raise ValueError("tan_delta_temp_coeff_per_k must be finite and >= 0")

    rho_20 = copper_resistivity(20.0)
    corner_rows: list[dict[str, Any]] = []
    max_sv_all = 0.0
    for t_raw in temps_c:
        t_c = float(t_raw)
        if not (CU_MIN_TEMP_C <= t_c <= CU_MAX_TEMP_C):
            raise ValueError(
                f"Temperature {t_c} C outside IEC 60028 [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
            )
        tan_d_t = min(
            0.12,
            max(
                0.0,
                line_spec.tan_delta * (1.0 + float(tan_delta_temp_coeff_per_k) * (t_c - 20.0)),
            ),
        )
        spec_t = replace(line_spec, temp_c=t_c, tan_delta=tan_d_t)
        s_mat = scattering(line_abcd(f, spec_t), ref=spec_t.z0_ohm)
        max_sv = float(np.max([np.linalg.svd(m, compute_uv=False)[0] for m in s_mat]))
        max_sv_all = max(max_sv_all, max_sv)
        s21 = np.abs(s_mat[:, 1, 0])
        s11 = np.abs(s_mat[:, 0, 0])
        il_db = 20.0 * np.log10(np.maximum(s21, 1.0e-12))
        rl_db = 20.0 * np.log10(np.maximum(s11, 1.0e-12))

        row: dict[str, Any] = {
            "temp_c": t_c,
            "copper_rho_scale": float(copper_resistivity(t_c) / rho_20),
            "tan_delta_effective": float(tan_d_t),
            "il_db": il_db.tolist(),
            "rl_db": rl_db.tolist(),
            "il_at_fmax_db": float(il_db[-1]),
            "max_passivity_sv": max_sv,
        }
        if ibis_driver is not None:
            eye = solve_ibis_prbs_eye(
                ibis_driver,
                bit_rate_gbps=bit_rate_gbps,
                n_bits=n_bits,
                warmup_bits=warmup_bits,
                z0_ohm=spec_t.z0_ohm,
                delay_s=spec_t.delay_s,
                load_ohm=spec_t.z0_ohm,
                line_model="lossy_causal",
                line_spec=spec_t,
                samples_per_ui=samples_per_ui,
                w_rise=w_rise,
                w_fall=w_fall,
            )
            row["eye_height_v"] = float(eye["eye_height_v"])
            row["eye_width_ui"] = float(eye["eye_width_ui"])
            row["eye_open"] = bool(eye["eye_open"])
        corner_rows.append(row)

    base_il = float(corner_rows[0]["il_at_fmax_db"])
    hot_il = float(corner_rows[-1]["il_at_fmax_db"])
    eye_deg_pct: float | None = None
    if ibis_driver is not None and float(corner_rows[0]["eye_height_v"]) > 1.0e-9:
        eh0 = float(corner_rows[0]["eye_height_v"])
        eh1 = float(corner_rows[-1]["eye_height_v"])
        eye_deg_pct = (eh0 - eh1) / eh0 * 100.0

    passive = bool(max_sv_all <= 1.0 + 1.0e-10)
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Causal_DjordjevicSarkar_TCR_TransmissionLine_Thermal_Corners",
        material_basis="nominal_assumed",
        validity_bounds=(
            f"temps_c={[r['temp_c'] for r in corner_rows]}",
            f"tan_delta_temp_coeff_per_k={tan_delta_temp_coeff_per_k}",
        ),
        failure_conditions=(
            "Linear tan_delta(T) approximation; glass-transition Tg shifts steeply above ~130 C",
        ),
        confidence_level="verified" if passive else "unverified",
        conservation=ConservationAudit(
            checked=True,
            passed=passive,
            max_interior_residual=max(0.0, max_sv_all - 1.0),
            tolerance=1.0e-10,
            notes=(f"max_passivity_sv={max_sv_all:.12f}",),
        ),
    ).to_dict()

    return {
        "frequency_hz": f.tolist(),
        "delta_il_fmax_db": float(hot_il - base_il),
        "eye_height_degradation_pct": eye_deg_pct,
        "max_passivity_sv": max_sv_all,
        "corners": corner_rows,
        "provenance": provenance,
    }


__all__ = ["solve_channel_thermal_corners"]

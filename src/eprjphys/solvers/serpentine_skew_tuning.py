"""Serpentine / trombone length-tuning delay speed-up & return-loss solver.

Reuses ``mtl_coupled_bus.build_microstrip_bus_rlgc`` and
``mtl_coupled_bus.solve_mtl_sparameters`` for ``n_legs`` parallel meander legs and
applies exact multiport Kirchhoff scattering-parameter folding at every internal
U-turn junction to obtain the coupled 2-port serpentine response ``S_2port(f)``.

Quantifies coupling-induced group-delay speed-up relative to ideal geometric length
delay, delay efficiency (%), return loss, insertion loss, passivity, and reciprocity.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from eprjphys.solvers.mtl_coupled_bus import (
    build_microstrip_bus_rlgc,
    solve_mtl_sparameters,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299_792_458.0


def _fold_serpentine_2port(s_full: np.ndarray, n_legs: int) -> np.ndarray:
    """Fold a 2*n_legs-port parallel-line S-matrix into a 2-port meander line."""
    ext_in = 0
    ext_out = (n_legs - 1) if (n_legs % 2 == 0) else (2 * n_legs - 1)
    ext = [ext_in, ext_out]

    pairs: list[tuple[int, int]] = []
    for k in range(n_legs - 1):
        if k % 2 == 0:
            pairs.append((n_legs + k, n_legs + k + 1))
        else:
            pairs.append((k, k + 1))

    internal: list[int] = []
    for u, v in pairs:
        internal.extend((u, v))
    idx_map = {port: pos for pos, port in enumerate(internal)}
    n_int = len(internal)
    p_mat = np.zeros((n_int, n_int), dtype=complex)
    for u, v in pairs:
        iu, iv = idx_map[u], idx_map[v]
        p_mat[iu, iv] = 1.0
        p_mat[iv, iu] = 1.0

    s_ee = s_full[np.ix_(ext, ext)]
    s_ei = s_full[np.ix_(ext, internal)]
    s_ie = s_full[np.ix_(internal, ext)]
    s_ii = s_full[np.ix_(internal, internal)]

    eye_i = np.eye(n_int, dtype=complex)
    x = np.linalg.solve(eye_i - s_ii @ p_mat, s_ie)
    return s_ee + s_ei @ (p_mat @ x)


def analyze_serpentine_delay(
    *,
    n_legs: int = 4,
    leg_length_mm: float = 10.0,
    width_mm: float = 0.15,
    spacing_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er: float = 4.3,
    tan_d: float = 0.02,
    z0_ohm: float = 50.0,
    freqs_ghz: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Sweep a folded parallel-leg serpentine meander and measure delay speed-up."""
    if n_legs < 2 or n_legs > 12:
        raise ValueError("n_legs must be in 2..12")
    leg_m = validate_positive_finite(leg_length_mm, "leg_length_mm") * 1.0e-3
    validate_positive_finite(width_mm, "width_mm")
    validate_positive_finite(spacing_mm, "spacing_mm")
    validate_positive_finite(height_mm, "height_mm")
    validate_positive_finite(thickness_mm, "thickness_mm")
    validate_positive_finite(er, "er")
    validate_positive_finite(z0_ohm, "z0_ohm")

    if freqs_ghz is None:
        f_arr = np.linspace(0.05e9, 4.0e9, 80)
    else:
        f_arr = np.asarray(freqs_ghz, dtype=float) * 1.0e9
        if (
            f_arr.ndim != 1
            or f_arr.size < 2
            or np.any(f_arr < 0.0)
            or not np.all(np.isfinite(f_arr))
        ):
            raise ValueError("freqs_ghz must be a 1D sequence with >= 2 finite non-negative points")

    s11_db: list[float] = []
    s21_db: list[float] = []
    s21_vals: list[complex] = []
    max_sv = 0.0
    max_recip = 0.0
    er_eff_last = float(er)

    for f_hz in f_arr:
        r_m, l_m, g_m, c_m, er_eff = build_microstrip_bus_rlgc(
            n_legs,
            width_mm=width_mm,
            spacing_mm=spacing_mm,
            height_mm=height_mm,
            thickness_mm=thickness_mm,
            er=er,
            tan_d=tan_d,
            freq_hz=float(f_hz),
        )
        sol = solve_mtl_sparameters(
            r_m, l_m, g_m, c_m, length_m=leg_m, freq_hz=float(f_hz), z0_ohm=z0_ohm
        )
        s2 = _fold_serpentine_2port(sol["s_matrix"], n_legs)
        er_eff_last = er_eff
        sv = float(np.linalg.svd(s2, compute_uv=False)[0])
        max_sv = max(max_sv, sv)
        max_recip = max(max_recip, float(abs(s2[0, 1] - s2[1, 0])))
        s11_db.append(float(20.0 * math.log10(max(abs(s2[0, 0]), 1.0e-15))))
        s21_db.append(float(20.0 * math.log10(max(abs(s2[1, 0]), 1.0e-15))))
        s21_vals.append(complex(s2[1, 0]))

    omega = 2.0 * math.pi * f_arr
    phase_unwrap = np.unwrap(np.angle(np.asarray(s21_vals, dtype=complex)))
    tau_g_s = -np.gradient(phase_unwrap, omega)
    total_len_m = float(n_legs) * leg_m
    tau_geom_ps = (total_len_m * math.sqrt(er_eff_last) / C0_M_S) * 1.0e12
    # Evaluate low-to-mid band median group delay to avoid single-point resonance spikes.
    lo_band = slice(1, max(2, len(tau_g_s) // 4))
    eff_delay_ps = float(np.median(tau_g_s[lo_band]) * 1.0e12)
    speedup_ps = float(tau_geom_ps - eff_delay_ps)
    delay_efficiency_pct = float(100.0 * eff_delay_ps / max(tau_geom_ps, 1.0e-12))

    passive = max_sv <= 1.0 + 1.0e-9
    reciprocal = max_recip <= 1.0e-9

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Coupled_MTL_Expm_with_Exact_Multiport_Kirchhoff_Serpentine_Folding"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"n_legs={n_legs}, leg_length_mm={leg_length_mm}, spacing_mm={spacing_mm}",
            f"max_sv={max_sv:.12f}, max_reciprocity_err={max_recip:.3e}",
            "Ideal zero-length U-turn bends and image-method microstrip RLGC (screen_only)",
        ),
        failure_conditions=(
            "Sharp mitered bend capacitance and non-TEM radiation at >10 GHz not modeled",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "n_legs": int(n_legs),
        "leg_length_mm": float(leg_length_mm),
        "total_length_mm": float(total_len_m * 1.0e3),
        "spacing_mm": float(spacing_mm),
        "er_eff": er_eff_last,
        "geometric_delay_ps": float(tau_geom_ps),
        "effective_group_delay_ps": eff_delay_ps,
        "delay_speedup_ps": speedup_ps,
        "delay_efficiency_pct": delay_efficiency_pct,
        "worst_return_loss_db": float(max(s11_db)),
        "min_insertion_loss_db": float(min(s21_db)),
        "max_singular_value": max_sv,
        "max_reciprocity_error": max_recip,
        "passive": bool(passive),
        "reciprocal": bool(reciprocal),
        "freqs_ghz": (f_arr * 1.0e-9).tolist(),
        "s11_db": s11_db,
        "s21_db": s21_db,
        "group_delay_ps_series": (tau_g_s * 1.0e12).tolist(),
        "provenance": provenance,
    }


__all__ = ["analyze_serpentine_delay"]

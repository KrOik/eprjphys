"""Differential-pair mixed-mode S-parameter & mode-conversion (S_cd21 / S_dc21) EMI solver.

Builds the exact 4-port coupled transmission line S-matrix from modal (diff/common) propagation
constants, cascades leg-P skew delay and optional shunt capacitance mismatch, applies the unitary
mixed-mode transformation S_mm = M S_se M^T, and verifies passivity (sigma_max <= 1) and
reciprocity (||S_mm - S_mm^T|| -> 0).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)
from eprjphys.solvers.si_line_rlgc import C0, LineSpec, series_shunt

# Unitary mixed-mode transformation matrix ordering: [d1, d2, c1, c2] from [P1, N1, P2, N2].
_M_MM = (1.0 / math.sqrt(2.0)) * np.array(
    [
        [1.0, -1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, -1.0],
        [1.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 1.0],
    ],
    dtype=float,
)


def _modal_2port_s(
    gamma_l: np.ndarray,
    z_m: float,
    z0_ref: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return exact reciprocal symmetric 2-port (S11, S21) for a uniform mode line."""
    ch = np.cosh(gamma_l)
    sh = np.sinh(gamma_l)
    ratio = z_m / z0_ref
    inv_ratio = z0_ref / z_m
    denom = 2.0 * ch + (ratio + inv_ratio) * sh
    s11 = ((ratio - inv_ratio) * sh) / denom
    s21 = 2.0 / denom
    return s11, s21


def _cascade_output_leg_p(
    s_se: np.ndarray,
    s_leg_11: np.ndarray,
    s_leg_21: np.ndarray,
    s_leg_22: np.ndarray,
) -> np.ndarray:
    """Connect a reciprocal 2-port network (s_leg) in series with output port 2 (P_out)."""
    # Exact Redheffer star-product retaining ports [0, 1, 3] and attaching leg at port 2.
    f_n = s_se.shape[0]
    out = np.zeros_like(s_se)
    keep = (0, 1, 3)
    for idx in range(f_n):
        sm = s_se[idx]
        s22 = sm[2, 2]
        denom = 1.0 - s22 * s_leg_11[idx]
        inv_d = 1.0 / denom
        # Retained-to-retained
        for a in keep:
            for b in keep:
                out[idx, a, b] = sm[a, b] + sm[a, 2] * s_leg_11[idx] * inv_d * sm[2, b]
        # Retained-to-new port 2
        for a in keep:
            val = sm[a, 2] * inv_d * s_leg_21[idx]
            out[idx, a, 2] = val
            out[idx, 2, a] = val
        # New port 2 reflection
        out[idx, 2, 2] = s_leg_22[idx] + s_leg_21[idx] * s22 * inv_d * s_leg_21[idx]
    return out


def _db(mag: np.ndarray, floor: float = 1.0e-12) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(mag, floor))


def solve_diff_mode_conversion(
    f_hz: Sequence[float] | np.ndarray,
    *,
    z_diff_ohm: float = 100.0,
    z_comm_ohm: float = 25.0,
    length_mm: float = 50.0,
    eps_eff_diff: float = 3.2,
    eps_eff_comm: float = 3.4,
    skew_ps: float = 0.0,
    cap_mismatch_ff: float = 0.0,
    loss_line_spec: LineSpec | None = None,
    z_ref_ohm: float = 50.0,
    s_cd21_limit_db: float = -20.0,
    f_nyquist_hz: float | None = None,
) -> dict[str, Any]:
    """Compute exact 4-port mixed-mode S-parameters and skew/mismatch mode conversion."""
    f = np.asarray(f_hz, dtype=float)
    if f.ndim != 1 or f.size < 1 or np.any(~np.isfinite(f)) or np.any(f <= 0.0):
        raise ValueError("f_hz must be a 1D array of strictly positive finite frequencies")
    z_d_pair = validate_positive_finite(z_diff_ohm, "z_diff_ohm")
    z_c_pair = validate_positive_finite(z_comm_ohm, "z_comm_ohm")
    len_m = validate_positive_finite(length_mm, "length_mm") * 1.0e-3
    eps_d = validate_positive_finite(eps_eff_diff, "eps_eff_diff")
    eps_c = validate_positive_finite(eps_eff_comm, "eps_eff_comm")
    z0_ref = validate_positive_finite(z_ref_ohm, "z_ref_ohm")
    if not math.isfinite(float(skew_ps)):
        raise ValueError("skew_ps must be finite")
    if not math.isfinite(float(cap_mismatch_ff)) or float(cap_mismatch_ff) < 0.0:
        raise ValueError("cap_mismatch_ff must be finite and >= 0")

    s = 2j * math.pi * f
    # Modal impedances in single-ended 4-port frame: Z_odd = Z_diff/2, Z_even = 2*Z_comm.
    z_odd = 0.5 * z_d_pair
    z_even = 2.0 * z_c_pair

    if loss_line_spec is not None:
        z_ser, y_sh = series_shunt(f, loss_line_spec)
        alpha = np.real(np.sqrt(z_ser * y_sh))
    else:
        alpha = np.zeros_like(f)

    gamma_odd_l = (alpha + s * math.sqrt(eps_d) / C0) * len_m
    gamma_even_l = (alpha + s * math.sqrt(eps_c) / C0) * len_m

    s11_o, s21_o = _modal_2port_s(gamma_odd_l, z_odd, z0_ref)
    s11_e, s21_e = _modal_2port_s(gamma_even_l, z_even, z0_ref)

    # Assemble base symmetric 4-port single-ended S-matrix [P1, N1, P2, N2].
    s_se = np.zeros((f.size, 4, 4), dtype=complex)
    s_self = 0.5 * (s11_e + s11_o)
    s_near = 0.5 * (s11_e - s11_o)
    s_thru = 0.5 * (s21_e + s21_o)
    s_far = 0.5 * (s21_e - s21_o)

    for i in range(4):
        s_se[:, i, i] = s_self
    s_se[:, 0, 1] = s_se[:, 1, 0] = s_near
    s_se[:, 2, 3] = s_se[:, 3, 2] = s_near
    s_se[:, 0, 2] = s_se[:, 2, 0] = s_thru
    s_se[:, 1, 3] = s_se[:, 3, 1] = s_thru
    s_se[:, 0, 3] = s_se[:, 3, 0] = s_far
    s_se[:, 1, 2] = s_se[:, 2, 1] = s_far

    # Cascade exact phase delay skew on leg P output (port 2).
    skew_s = abs(float(skew_ps)) * 1.0e-12
    if skew_s > 0.0:
        phase = np.exp(-s * skew_s)
        zeros = np.zeros_like(phase)
        s_se = _cascade_output_leg_p(s_se, zeros, phase, zeros)

    # Cascade optional single-leg shunt capacitance mismatch on leg P output (port 2).
    c_mis_f = float(cap_mismatch_ff) * 1.0e-15
    if c_mis_f > 0.0:
        y_c = s * c_mis_f
        denom_c = 2.0 + y_c * z0_ref
        sc11 = (-y_c * z0_ref) / denom_c
        sc21 = 2.0 / denom_c
        s_se = _cascade_output_leg_p(s_se, sc11, sc21, sc11)

    # Unitary mixed-mode transformation S_mm = M S_se M^T (order: [d1, d2, c1, c2]).
    s_mm = np.einsum("ij,fjk,lk->fil", _M_MM, s_se, _M_MM)

    s_dd11 = s_mm[:, 0, 0]
    s_dd21 = s_mm[:, 1, 0]
    s_cc21 = s_mm[:, 3, 2]
    s_cd21 = s_mm[:, 3, 0]
    s_dc21 = s_mm[:, 1, 2]

    max_sv = float(np.max([np.linalg.svd(mat, compute_uv=False)[0] for mat in s_mm]))
    max_recip = float(np.max(np.abs(s_mm - np.swapaxes(s_mm, 1, 2))))
    s_cd21_mag = np.abs(s_cd21)
    max_cd21_db = float(_db(np.array([np.max(s_cd21_mag)]))[0])
    max_cd21_idx = int(np.argmax(s_cd21_mag))

    f_nyq = float(f_nyquist_hz) if f_nyquist_hz is not None else float(f[-1])
    lin_lim = min(1.0, 10.0 ** (float(s_cd21_limit_db) / 20.0))
    max_allowed_skew_ps = (math.asin(lin_lim) / (math.pi * f_nyq)) * 1.0e12

    passive = bool(max_sv <= 1.0 + 1.0e-10)
    reciprocal = bool(max_recip <= 1.0e-11)
    audit = ConservationAudit(
        checked=True,
        passed=bool(passive and reciprocal),
        max_interior_residual=max(0.0, max_sv - 1.0, max_recip),
        tolerance=1.0e-10,
        notes=(f"max_sv={max_sv:.12f}", f"max_reciprocity_err={max_recip:.3e}"),
    )
    provenance = PhysicsProvenance(
        model_basis="analytical" if loss_line_spec is None else "numerical",
        governing_equation="4Port_MixedMode_TransmissionLine_S_cd21_S_dc21",
        material_basis="user_override",
        validity_bounds=(
            f"Zdiff={z_d_pair:.3g} Ohm, Zcomm={z_c_pair:.3g} Ohm, L={length_mm:.3g} mm",
            f"skew_ps={skew_ps:.3g}, cap_mismatch_ff={cap_mismatch_ff:.3g}",
        ),
        failure_conditions=(
            "Assumes uniform coupled cross-section along length_mm",
            "Radiated EMI field conversion requires 3D antenna/enclosure transfer factor",
        ),
        confidence_level="verified" if audit.passed else "unverified",
        conservation=audit,
    ).to_dict()

    return {
        "frequency_hz": f.tolist(),
        "s_dd11_db": _db(np.abs(s_dd11)).tolist(),
        "s_dd21_db": _db(np.abs(s_dd21)).tolist(),
        "s_cc21_db": _db(np.abs(s_cc21)).tolist(),
        "s_cd21_db": _db(s_cd21_mag).tolist(),
        "s_dc21_db": _db(np.abs(s_dc21)).tolist(),
        "s_cd21_mag": s_cd21_mag.tolist(),
        "s_dd21_mag": np.abs(s_dd21).tolist(),
        "max_s_cd21_db": max_cd21_db,
        "worst_freq_hz": float(f[max_cd21_idx]),
        "s_cd21_limit_db": float(s_cd21_limit_db),
        "exceeds_limit": bool(max_cd21_db > float(s_cd21_limit_db)),
        "skew_ps": float(skew_ps),
        "cap_mismatch_ff": float(cap_mismatch_ff),
        "max_allowed_skew_ps": float(max_allowed_skew_ps),
        "max_passivity_sv": max_sv,
        "max_reciprocity_err": max_recip,
        "provenance": provenance,
    }


def board_diff_pair_mode_conversion(
    board: BoardGeometry,
    pos_net: str,
    neg_net: str,
    *,
    f_min_hz: float = 1.0e8,
    f_max_hz: float = 1.0e10,
    n_points: int = 100,
    s_cd21_limit_db: float = -20.0,
    f_nyquist_hz: float | None = None,
) -> dict[str, Any]:
    """Extract routed differential pair length skew and compute S_cd21/S_dc21 EMI risk."""
    from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry

    p_segs = board.traces_on_net(pos_net)
    n_segs = board.traces_on_net(neg_net)
    if not p_segs or not n_segs:
        raise ValueError(f"Both {pos_net!r} and {neg_net!r} must have routed traces")

    len_p_mm = float(sum(t.path_length_mm for t in p_segs))
    len_n_mm = float(sum(t.path_length_mm for t in n_segs))
    avg_len_mm = 0.5 * (len_p_mm + len_n_mm)
    delta_len_mm = abs(len_p_mm - len_n_mm)

    rep = max(p_segs, key=lambda t: t.path_length_mm)
    geom = _resolve_layer_transmission_geometry(board, rep.layer)
    eps_eff = max(1.0, float(geom.er) * (0.75 if not geom.h2_mm else 1.0))
    v_prop_mm_ps = (C0 / math.sqrt(eps_eff)) * 1.0e3 * 1.0e-12
    skew_ps = delta_len_mm / v_prop_mm_ps

    f_hz = np.linspace(float(f_min_hz), float(f_max_hz), max(2, int(n_points)))
    line_spec = LineSpec(
        length_mm=avg_len_mm,
        z0_ohm=50.0,
        eps_eff=eps_eff,
        width_mm=float(rep.width_mm),
        t_mm=float(geom.t_mm),
        er=float(geom.er),
        h_mm=float(geom.h_mm),
        microstrip=not bool(geom.h2_mm),
    )
    res = solve_diff_mode_conversion(
        f_hz,
        z_diff_ohm=100.0,
        z_comm_ohm=25.0,
        length_mm=avg_len_mm,
        eps_eff_diff=eps_eff,
        eps_eff_comm=eps_eff,
        skew_ps=skew_ps,
        loss_line_spec=line_spec,
        s_cd21_limit_db=s_cd21_limit_db,
        f_nyquist_hz=f_nyquist_hz,
    )
    return {
        **res,
        "pos_net": pos_net,
        "neg_net": neg_net,
        "layer": rep.layer,
        "pos_length_mm": len_p_mm,
        "neg_length_mm": len_n_mm,
        "delta_length_mm": delta_len_mm,
    }


__all__ = [
    "board_diff_pair_mode_conversion",
    "solve_diff_mode_conversion",
]

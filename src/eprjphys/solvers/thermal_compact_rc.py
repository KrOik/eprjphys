"""Compact thermal RC network fitting, exact Foster-to-Cauer synthesis, and SPICE export.

Implements:
- ``foster_to_cauer_ladder``: Exact symmetric Lanczos tridiagonalization (with full
  Modified Gram-Schmidt reorthogonalization) + Cholesky continued-fraction extraction
  converting any strictly positive Foster RC network to its equivalent grounded Cauer ladder.
- ``fit_foster_rc_from_step``: Non-negative least-squares (NNLS) step-response extraction
  of log-spaced RC stages from transient thermal impedance curves Z_th(t).
- ``simulate_compact_thermal_profile``: Exact piecewise-constant exponential recurrence.
- ``export_thermal_spice_subckt``: Standard ``.SUBCKT`` / ``.ENDS`` netlist generation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.optimize import nnls

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class FosterStage:
    """Single parallel RC branch of a Foster thermal impedance network."""

    r_k_w: float
    c_j_k: float

    def __post_init__(self) -> None:
        validate_positive_finite(self.r_k_w, "r_k_w")
        validate_positive_finite(self.c_j_k, "c_j_k")

    @property
    def tau_s(self) -> float:
        return float(self.r_k_w * self.c_j_k)


@dataclass(frozen=True, slots=True)
class CauerStage:
    """Single grounded-shunt-C / series-R rung of a physical Cauer thermal ladder."""

    c_j_k: float
    r_k_w: float

    def __post_init__(self) -> None:
        validate_positive_finite(self.c_j_k, "c_j_k")
        validate_positive_finite(self.r_k_w, "r_k_w")


def foster_impedance(
    s: np.ndarray | Sequence[complex], stages: Sequence[FosterStage]
) -> np.ndarray:
    """Evaluate complex Foster thermal impedance Z(s) = sum_k R_k / (1 + s * R_k * C_k)."""
    if not stages:
        raise ValueError("stages must be non-empty")
    s_arr = np.asarray(s, dtype=complex)
    z = np.zeros_like(s_arr, dtype=complex)
    for st in stages:
        z = z + st.r_k_w / (1.0 + s_arr * st.tau_s)
    return z


def cauer_impedance(
    s: np.ndarray | Sequence[complex], stages: Sequence[CauerStage]
) -> np.ndarray:
    """Evaluate complex Cauer ladder impedance Z(s) from bottom-up continued fraction."""
    if not stages:
        raise ValueError("stages must be non-empty")
    s_arr = np.asarray(s, dtype=complex)
    z = np.full_like(s_arr, stages[-1].r_k_w, dtype=complex)
    z = 1.0 / (s_arr * stages[-1].c_j_k + 1.0 / z)
    for k in range(len(stages) - 2, -1, -1):
        z = stages[k].r_k_w + z
        z = 1.0 / (s_arr * stages[k].c_j_k + 1.0 / z)
    return z


def _merge_near_duplicate_foster(
    stages: Sequence[FosterStage], rel_tol: float = 1.0e-6
) -> list[FosterStage]:
    """Merge Foster branches sharing identical or near-identical time constants."""
    ordered = sorted(stages, key=lambda st: st.tau_s)
    merged: list[FosterStage] = []
    for st in ordered:
        if not merged:
            merged.append(st)
            continue
        prev = merged[-1]
        if abs(st.tau_s - prev.tau_s) / max(prev.tau_s, 1.0e-30) <= rel_tol:
            r_sum = prev.r_k_w + st.r_k_w
            # Exact residue additivity for identical pole: 1/C_new = 1/C_1 + 1/C_2.
            inv_c = (1.0 / prev.c_j_k) + (1.0 / st.c_j_k)
            c_new = 1.0 / inv_c
            merged[-1] = FosterStage(r_k_w=r_sum, c_j_k=c_new)
        else:
            merged.append(st)
    return merged


def foster_to_cauer_ladder(
    stages: Sequence[FosterStage],
) -> tuple[list[CauerStage], dict[str, float]]:
    """Convert a Foster RC network into its exact equivalent grounded Cauer ladder.

    Uses symmetric Lanczos tridiagonalization with full Modified Gram-Schmidt
    reorthogonalization on ``Lambda = diag(1 / tau_k)`` with ``v_k = 1 / sqrt(C_k)``,
    followed by lower-bidiagonal Cholesky factorization ``T = L L^T``.
    """
    if not stages:
        raise ValueError("stages must be non-empty")
    clean = _merge_near_duplicate_foster(stages)
    n = len(clean)
    lam = np.array([1.0 / st.tau_s for st in clean], dtype=float)
    v = np.array([1.0 / math.sqrt(st.c_j_k) for st in clean], dtype=float)

    v_norm_sq = float(np.dot(v, v))
    if not (math.isfinite(v_norm_sq) and v_norm_sq > 0.0):
        raise ValueError("Invalid Foster capacitance vector")

    # Symmetric Lanczos with full MGS reorthogonalization -> T = Q^T diag(lam) Q.
    q_cols: list[np.ndarray] = [v / math.sqrt(v_norm_sq)]
    alphas = np.zeros(n, dtype=float)
    betas = np.zeros(max(0, n - 1), dtype=float)

    for j in range(n):
        w = lam * q_cols[j]
        if j > 0:
            w = w - betas[j - 1] * q_cols[j - 1]
        alpha_j = float(np.dot(q_cols[j], w))
        alphas[j] = alpha_j
        w = w - alpha_j * q_cols[j]
        # Full two-pass Modified Gram-Schmidt reorthogonalization for machine precision.
        for _ in range(2):
            for prev_q in q_cols:
                w = w - float(np.dot(prev_q, w)) * prev_q
        if j < n - 1:
            beta_j = float(np.linalg.norm(w))
            if beta_j <= 1.0e-15 * max(float(np.max(lam)), 1.0):
                # Deflation: truncate invariant subspace cleanly.
                n_eff = j + 1
                alphas = alphas[:n_eff]
                betas = betas[: max(0, n_eff - 1)]
                n = n_eff
                break
            betas[j] = beta_j
            q_cols.append(w / beta_j)

    t_mat = np.diag(alphas)
    if n > 1:
        t_mat = t_mat + np.diag(betas, k=1) + np.diag(betas, k=-1)

    chol = np.linalg.cholesky(t_mat)
    cauer: list[CauerStage] = []
    c_i = 1.0 / v_norm_sq
    r_i = 1.0 / (c_i * float(chol[0, 0] ** 2))
    cauer.append(CauerStage(c_j_k=c_i, r_k_w=r_i))
    for i in range(1, n):
        c_i = 1.0 / (r_i * float(chol[i, i - 1] ** 2))
        r_i = 1.0 / (c_i * float(chol[i, i] ** 2))
        cauer.append(CauerStage(c_j_k=c_i, r_k_w=r_i))

    # Independent frequency-domain and DC-resistance verification.
    taus = [st.tau_s for st in clean]
    w_min = 1.0e-2 / max(taus)
    w_max = 1.0e2 / min(taus)
    s_grid = 1j * np.geomspace(w_min, w_max, 96)
    z_f = foster_impedance(s_grid, clean)
    z_c = cauer_impedance(s_grid, cauer)
    max_freq_rel_err = float(
        np.max(np.abs(z_f - z_c) / np.maximum(np.abs(z_f), 1.0e-30))
    )
    r_dc_f = sum(st.r_k_w for st in clean)
    r_dc_c = sum(st.r_k_w for st in cauer)
    dc_rel_err = abs(r_dc_f - r_dc_c) / max(r_dc_f, 1.0e-30)

    return cauer, {
        "max_freq_rel_err": max_freq_rel_err,
        "dc_resistance_rel_err": float(dc_rel_err),
        "r_dc_foster_k_w": float(r_dc_f),
        "r_dc_cauer_k_w": float(r_dc_c),
        "n_stages": float(len(cauer)),
    }


def fit_foster_rc_from_step(
    times_s: Sequence[float] | np.ndarray,
    z_th_k_w: Sequence[float] | np.ndarray,
    *,
    n_stages: int = 5,
    tau_min_s: float | None = None,
    tau_max_s: float | None = None,
) -> dict[str, Any]:
    """Fit a positive Foster RC model to a transient thermal step curve Z_th(t)."""
    if type(n_stages) is not int or n_stages < 1:
        raise ValueError("n_stages must be an int >= 1")
    t = np.asarray(times_s, dtype=float)
    z = np.asarray(z_th_k_w, dtype=float)
    if t.ndim != 1 or z.shape != t.shape or t.size < 3:
        raise ValueError("times_s and z_th_k_w must be matching 1D arrays with >= 3 samples")
    if np.any(~np.isfinite(t)) or np.any(~np.isfinite(z)):
        raise ValueError("times_s and z_th_k_w must be finite")

    pos_mask = t > 0.0
    t_pos = t[pos_mask]
    z_pos = np.maximum(z[pos_mask], 0.0)
    if t_pos.size < 2:
        raise ValueError("Need at least 2 samples with times_s > 0")

    t_lo = float(np.min(t_pos)) if tau_min_s is None else float(tau_min_s)
    t_hi = float(np.max(t_pos)) if tau_max_s is None else float(tau_max_s)
    validate_positive_finite(t_lo, "tau_min_s")
    validate_positive_finite(t_hi, "tau_max_s")
    if t_hi <= t_lo:
        t_hi = t_lo * 10.0

    # Dense log-spaced dictionary -> NNLS -> cluster nearby active poles -> refit NNLS.
    n_dict = max(48, 10 * n_stages)
    tau_dict = np.geomspace(t_lo * 0.2, t_hi * 2.5, n_dict)
    basis_dense = 1.0 - np.exp(-t_pos[:, None] / tau_dict[None, :])
    r_dense, _ = nnls(basis_dense, z_pos)

    active_idx = np.flatnonzero(r_dense > 1.0e-12 * max(float(np.max(z_pos)), 1.0))
    if active_idx.size == 0:
        raise ValueError("Step response is identically zero; cannot fit RC stages")

    # Group contiguous active dictionary indices into distinct poles (weighted geom mean).
    clusters: list[tuple[float, float]] = []
    cur: list[int] = [int(active_idx[0])]
    for idx in active_idx[1:]:
        if int(idx) == cur[-1] + 1:
            cur.append(int(idx))
        else:
            w = r_dense[cur]
            w_sum = float(np.sum(w))
            tau_c = float(math.exp(np.dot(w, np.log(tau_dict[cur])) / w_sum))
            clusters.append((w_sum, tau_c))
            cur = [int(idx)]
    w = r_dense[cur]
    w_sum = float(np.sum(w))
    tau_c = float(math.exp(np.dot(w, np.log(tau_dict[cur])) / w_sum))
    clusters.append((w_sum, tau_c))

    # Retain up to n_stages strongest distinct poles, then refit R_k >= 0 via NNLS.
    clusters.sort(key=lambda pair: pair[0], reverse=True)
    chosen_taus = np.array(sorted(pair[1] for pair in clusters[:n_stages]), dtype=float)
    basis_sel = 1.0 - np.exp(-t_pos[:, None] / chosen_taus[None, :])
    r_sel, _ = nnls(basis_sel, z_pos)

    stages: list[FosterStage] = []
    for r_k, tau_k in zip(r_sel, chosen_taus, strict=True):
        if r_k > 1.0e-12 * max(float(np.max(z_pos)), 1.0):
            stages.append(FosterStage(r_k_w=float(r_k), c_j_k=float(tau_k / r_k)))

    z_fit = np.zeros_like(z, dtype=float)
    for st in stages:
        z_fit = z_fit + st.r_k_w * (1.0 - np.exp(-np.maximum(t, 0.0) / st.tau_s))
    err = z_fit - z
    rmse = float(math.sqrt(float(np.mean(err * err))))
    max_abs = float(np.max(np.abs(err)))
    scale = max(float(np.max(np.abs(z))), 1.0e-12)
    rel_rmse = rmse / scale

    return {
        "stages": stages,
        "z_fit_k_w": z_fit.tolist(),
        "rmse_k_w": rmse,
        "max_abs_err_k_w": max_abs,
        "rel_rmse": float(rel_rmse),
        "r_th_dc_k_w": float(sum(st.r_k_w for st in stages)),
    }


def simulate_compact_thermal_profile(
    stages: Sequence[FosterStage],
    times_s: Sequence[float] | np.ndarray,
    power_w: Sequence[float] | np.ndarray | float,
    *,
    ambient_c: float = 25.0,
) -> dict[str, Any]:
    """Exact piecewise-constant exponential simulation of a Foster RC thermal model."""
    if not stages:
        raise ValueError("stages must be non-empty")
    t = np.asarray(times_s, dtype=float)
    if t.ndim != 1 or t.size < 2 or np.any(np.diff(t) < 0.0):
        raise ValueError("times_s must be a non-decreasing 1D array with >= 2 samples")
    if np.ndim(power_w) == 0:
        p = np.full(t.size, float(power_w), dtype=float)
    else:
        p = np.asarray(power_w, dtype=float)
        if p.shape != t.shape:
            raise ValueError("power_w must be a scalar or match times_s shape")

    n_st = len(stages)
    r_vec = np.array([st.r_k_w for st in stages], dtype=float)
    tau_vec = np.array([st.tau_s for st in stages], dtype=float)
    state = np.zeros(n_st, dtype=float)
    dt_out = np.zeros(t.size, dtype=float)
    for i in range(1, t.size):
        dt = float(t[i] - t[i - 1])
        if dt > 0.0:
            decay = np.exp(-dt / tau_vec)
            state = state * decay + r_vec * float(p[i - 1]) * (1.0 - decay)
        dt_out[i] = float(np.sum(state))

    temps = float(ambient_c) + dt_out
    return {
        "times_s": t.tolist(),
        "delta_t_k": dt_out.tolist(),
        "temp_c": temps.tolist(),
        "peak_delta_t_k": float(np.max(dt_out)),
        "peak_temp_c": float(np.max(temps)),
        "final_temp_c": float(temps[-1]),
    }


def export_thermal_spice_subckt(
    stages: Sequence[FosterStage] | Sequence[CauerStage],
    *,
    subckt_name: str = "EPRJPHYS_THERMAL",
    topology: Literal["foster", "cauer"] = "cauer",
) -> str:
    """Export a SPICE-compatible thermal RC subcircuit (1 V == 1 K, 1 A == 1 W)."""
    if not stages:
        raise ValueError("stages must be non-empty")
    clean_name = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in subckt_name.strip())
    if not clean_name:
        clean_name = "EPRJPHYS_THERMAL"
    lines = [
        f"* EprjPhys {topology.upper()} thermal RC compact model (1V=1K, 1A=1W)",
        f".SUBCKT {clean_name} junction ambient",
    ]
    if topology == "foster":
        for idx, st in enumerate(stages, start=1):
            n_a = "junction" if idx == 1 else f"n{idx - 1}"
            n_b = "ambient" if idx == len(stages) else f"n{idx}"
            lines.append(f"R{idx} {n_a} {n_b} {st.r_k_w:.8g}")
            lines.append(f"C{idx} {n_a} {n_b} {st.c_j_k:.8g}")
    elif topology == "cauer":
        for idx, st in enumerate(stages, start=1):
            n_a = "junction" if idx == 1 else f"n{idx - 1}"
            n_b = "ambient" if idx == len(stages) else f"n{idx}"
            lines.append(f"C{idx} {n_a} ambient {st.c_j_k:.8g}")
            lines.append(f"R{idx} {n_a} {n_b} {st.r_k_w:.8g}")
    else:
        raise ValueError("topology must be 'foster' or 'cauer'")
    lines.append(f".ENDS {clean_name}")
    return "\n".join(lines) + "\n"


def extract_thermal_compact_model_from_step(
    times_s: Sequence[float] | np.ndarray,
    z_th_k_w: Sequence[float] | np.ndarray,
    *,
    n_stages: int = 5,
    subckt_name: str = "EPRJPHYS_THERMAL",
) -> dict[str, Any]:
    """Fit Foster RC from Z_th(t), synthesize exact Cauer ladder, and export SPICE netlists."""
    fit = fit_foster_rc_from_step(times_s, z_th_k_w, n_stages=n_stages)
    foster_stages: list[FosterStage] = fit["stages"]
    cauer_stages, equiv = foster_to_cauer_ladder(foster_stages)
    ok = (
        fit["rel_rmse"] < 0.02
        and equiv["max_freq_rel_err"] < 1.0e-9
        and equiv["dc_resistance_rel_err"] < 1.0e-9
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="NNLS_Foster_Step_Fit_plus_Exact_Lanczos_Cauer_Continued_Fraction",
        material_basis="user_override",
        validity_bounds=(
            f"n_stages={len(foster_stages)}, rel_rmse={fit['rel_rmse']:.3e}",
            f"cauer_freq_rel_err={equiv['max_freq_rel_err']:.3e}",
        ),
        failure_conditions=(
            "Non-monotonic or strongly nonlinear temperature-dependent step curve",
            "Insufficient time-decade coverage causing ill-conditioned pole clustering",
        ),
        confidence_level="verified" if ok else "screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "verified" if ok else "screen_only",
        "passed": bool(ok),
        "r_th_dc_k_w": fit["r_th_dc_k_w"],
        "rmse_k_w": fit["rmse_k_w"],
        "max_abs_err_k_w": fit["max_abs_err_k_w"],
        "rel_rmse": fit["rel_rmse"],
        "foster_stages": [
            {"r_k_w": s.r_k_w, "c_j_k": s.c_j_k, "tau_s": s.tau_s} for s in foster_stages
        ],
        "cauer_stages": [{"c_j_k": s.c_j_k, "r_k_w": s.r_k_w} for s in cauer_stages],
        "foster_cauer_check": equiv,
        "spice_foster": export_thermal_spice_subckt(
            foster_stages, subckt_name=f"{subckt_name}_FOSTER", topology="foster"
        ),
        "spice_cauer": export_thermal_spice_subckt(
            cauer_stages, subckt_name=f"{subckt_name}_CAUER", topology="cauer"
        ),
        "provenance": provenance,
    }


def extract_thermal_volume_compact_rc(
    *,
    bounds_mm: tuple[float, float, float, float],
    layers: Sequence[Any],
    source_mm: Any,
    cooling: Any,
    power_step_w: float = 1.0,
    duration_s: float = 10.0,
    dt_s: float = 0.25,
    refinement: int = 1,
    n_stages: int = 4,
    time_scheme: Literal["crank_nicolson", "backward_euler"] = "crank_nicolson",
    subckt_name: str = "EPRJPHYS_3D_FVM",
    node: Literal["source_surface", "peak"] = "source_surface",
) -> dict[str, Any]:
    """Run a real 3D transient FVM unit-step solve and synthesize Foster/Cauer RC + SPICE."""
    from eprjphys.solvers.thermal_volume import solve_coupon_transient

    p_step = validate_positive_finite(power_step_w, "power_step_w")
    fvm = solve_coupon_transient(
        bounds_mm=bounds_mm,
        layers=tuple(layers),
        source_mm=source_mm,
        power_w=p_step,
        cooling=cooling,
        refinement=refinement,
        duration_s=duration_s,
        dt_s=dt_s,
        time_scheme=time_scheme,
        waveform="step",
    )
    t_arr = np.asarray(fvm["times_s"], dtype=float)
    series_key = "source_surface_c_series" if node == "source_surface" else "peak_temp_c_series"
    t_amb = float(getattr(cooling, "ambient_c", 25.0))
    z_th = (np.asarray(fvm[series_key], dtype=float) - t_amb) / p_step
    compact = extract_thermal_compact_model_from_step(
        t_arr, z_th, n_stages=n_stages, subckt_name=subckt_name
    )
    # Cross-check step energy conservation propagated from 3D FVM.
    compact["source_node"] = node
    compact["fvm_energy_rel"] = float(fvm["energy_rel"])
    compact["fvm_final_temp_c"] = float(fvm[series_key][-1])
    compact["fvm_times_s"] = fvm["times_s"]
    compact["fvm_z_th_k_w"] = z_th.tolist()
    compact["passed"] = bool(compact["passed"] and fvm["energy_rel"] < 1.0e-4)
    return compact


def board_extract_thermal_compact_rc(
    board: Any,
    *,
    refdes: str,
    power_w: float = 0.5,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    refinement: int = 1,
    n_stages: int = 4,
    lateral_bc: Literal["adiabatic", "robin_25d", "dirichlet_25d"] = "robin_25d",
    lateral_coupling: Literal["transient_25d", "steady_scaled_25d"] = "transient_25d",
    assume_nominal_materials: bool = True,
    include_vias: bool = True,
    subckt_name: str | None = None,
) -> dict[str, Any]:
    """Run real-board 3D ROI transient FVM step solve and extract Foster/Cauer RC + SPICE."""
    from eprjphys.solvers.thermal_volume import board_roi_thermal_3d_transient

    p_step = validate_positive_finite(power_w, "power_w")
    eff_side_mm = float(side_mm)
    comp_pads = [
        p
        for p in (getattr(board, "pads", ()) or ())
        if getattr(p, "refdes", "") == refdes and not getattr(p, "is_placeholder", False)
    ]
    if comp_pads:
        xs = [float(p.x_mm) for p in comp_pads]
        ys = [float(p.y_mm) for p in comp_pads]
        pad_span = max(max(xs) - min(xs), max(ys) - min(ys))
        eff_side_mm = max(eff_side_mm, pad_span + 4.0)
    roi = board_roi_thermal_3d_transient(
        board,
        refdes=refdes,
        power_w=p_step,
        side_mm=eff_side_mm,
        ambient_c=ambient_c,
        lateral_bc=lateral_bc,
        lateral_coupling=lateral_coupling,
        refinement=refinement,
        assume_nominal_materials=assume_nominal_materials,
        include_vias=include_vias,
        duration_s=duration_s,
        dt_s=dt_s,
        waveform="step",
    )
    t_arr = np.asarray(roi["times_s"], dtype=float)
    z_th = (np.asarray(roi["peak_temp_c_series"], dtype=float) - float(ambient_c)) / p_step
    name = subckt_name or f"EPRJPHYS_{refdes}"
    compact = extract_thermal_compact_model_from_step(
        t_arr, z_th, n_stages=n_stages, subckt_name=name
    )
    compact["refdes"] = refdes
    compact["vias_in_roi"] = int(roi.get("vias_in_roi", 0))
    compact["cells"] = int(roi.get("cells", 0))
    compact["lateral_bc"] = lateral_bc
    compact["fvm_energy_rel"] = float(roi["energy_rel"])
    compact["fvm_final_peak_c"] = float(roi["peak_temp_c_series"][-1])
    compact["fvm_times_s"] = roi["times_s"]
    compact["fvm_z_th_k_w"] = z_th.tolist()
    compact["confidence_level"] = "screen_only"
    compact["provenance"]["confidence_level"] = "screen_only"
    compact["passed"] = bool(
        roi["energy_rel"] < 1.0e-3
        and compact["rel_rmse"] < 0.05
        and compact["foster_cauer_check"]["max_freq_rel_err"] < 1.0e-9
    )
    return compact


__all__ = [
    "CauerStage",
    "FosterStage",
    "board_extract_thermal_compact_rc",
    "cauer_impedance",
    "export_thermal_spice_subckt",
    "extract_thermal_compact_model_from_step",
    "extract_thermal_volume_compact_rc",
    "fit_foster_rc_from_step",
    "foster_impedance",
    "foster_to_cauer_ladder",
    "simulate_compact_thermal_profile",
]

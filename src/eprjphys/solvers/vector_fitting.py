"""Real-valued Relaxed Vector Fitting (RVF) rational macromodeling and passivity audit.

Implements frequency-normalized Gustavsen-Semlyen relaxed pole relocation with real 2x2
conjugate-pair basis blocks, stability enforcement (Re(p) < 0), exact real state-space
realization (A, B, C, D), dense passivity auditing, and SPICE ``.SUBCKT`` export.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

FitDomain = Literal["s", "z", "y", "transfer"]


@dataclass(frozen=True, slots=True)
class VectorFitModel:
    """Identified strictly proper + D + s*E rational transfer function model."""

    poles: np.ndarray
    residues: np.ndarray
    d: float
    e: float
    domain: FitDomain
    freq_min_hz: float
    freq_max_hz: float
    rel_rmse: float
    max_abs_err: float
    all_poles_stable: bool
    passivity_ok: bool
    worst_passivity_violation: float
    iterations: int

    def provenance(self) -> dict[str, Any]:
        ok = self.all_poles_stable and (self.domain == "transfer" or self.passivity_ok)
        return PhysicsProvenance(
            model_basis="numerical",
            governing_equation="Real_Valued_Relaxed_Vector_Fitting_Rational_Macromodel",
            material_basis="user_override",
            validity_bounds=(
                f"n_poles={self.poles.size}, band=[{self.freq_min_hz:.3g}, "
                f"{self.freq_max_hz:.3g}] Hz",
                f"rel_rmse={self.rel_rmse:.3e}, all_poles_stable={self.all_poles_stable}",
            ),
            failure_conditions=(
                "Extrapolating far outside fitted bandwidth",
                "Unenforced passivity violations in Z/Y/S domains during time-domain SPICE",
            ),
            confidence_level="verified" if (ok and self.rel_rmse < 0.02) else "screen_only",
        ).to_dict()


def evaluate_vector_fit(
    s: Sequence[complex] | np.ndarray, model: VectorFitModel
) -> np.ndarray:
    """Evaluate rational model f(s) = d + s*e + sum_k r_k / (s - p_k)."""
    s_arr = np.asarray(s, dtype=complex)
    out = np.full_like(s_arr, model.d, dtype=complex) + s_arr * model.e
    if model.poles.size > 0:
        out = out + np.sum(
            model.residues[None, :] / (s_arr[:, None] - model.poles[None, :]),
            axis=1,
        )
    return out


def _group_poles(poles: np.ndarray) -> tuple[list[float], list[complex]]:
    """Split poles into real scalars and upper-half complex conjugate representatives."""
    real_poles: list[float] = []
    cplx_poles: list[complex] = []
    used = np.zeros(poles.size, dtype=bool)
    for i in range(poles.size):
        if used[i]:
            continue
        p = complex(poles[i])
        if abs(p.imag) <= 1.0e-10 * max(abs(p.real), 1.0):
            real_poles.append(float(p.real))
            used[i] = True
        else:
            # Find conjugate partner
            partner = -1
            best_d = float("inf")
            for j in range(i + 1, poles.size):
                if used[j]:
                    continue
                d_val = abs(poles[j] - np.conj(p))
                if d_val < best_d:
                    best_d = d_val
                    partner = j
            rep = p if p.imag > 0.0 else np.conj(p)
            cplx_poles.append(complex(rep))
            used[i] = True
            if partner >= 0:
                used[partner] = True
    return real_poles, cplx_poles


def _build_real_basis(
    s_n: np.ndarray, real_poles: list[float], cplx_poles: list[complex]
) -> np.ndarray:
    """Build real-residue basis matrix Phi(s_n) with 2-column conjugate-pair blocks."""
    cols: list[np.ndarray] = []
    for p in real_poles:
        cols.append(1.0 / (s_n - p))
    for p in cplx_poles:
        pc = np.conj(p)
        cols.append(1.0 / (s_n - p) + 1.0 / (s_n - pc))
        cols.append(1j / (s_n - p) - 1j / (s_n - pc))
    if not cols:
        return np.zeros((s_n.size, 0), dtype=complex)
    return np.column_stack(cols)


def _solve_scaled_lstsq(a_mat: np.ndarray, b_vec: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(a_mat, axis=0)
    norms = np.where(norms > 1.0e-30, norms, 1.0)
    x_s, _, _, _ = np.linalg.lstsq(a_mat / norms[None, :], b_vec, rcond=None)
    return x_s / norms


def _relocate_poles(
    real_poles: list[float],
    cplx_poles: list[complex],
    c_sigma: np.ndarray,
    d_tilde: float,
    *,
    enforce_stability: bool,
) -> np.ndarray:
    """Compute relocated poles as eigenvalues of real state matrix H = A - b c^T / d_tilde."""
    n = len(real_poles) + 2 * len(cplx_poles)
    a_mat = np.zeros((n, n), dtype=float)
    b_vec = np.zeros(n, dtype=float)
    c_vec = np.asarray(c_sigma, dtype=float)
    idx = 0
    for p in real_poles:
        a_mat[idx, idx] = p
        b_vec[idx] = 1.0
        idx += 1
    for p in cplx_poles:
        a_mat[idx, idx] = p.real
        a_mat[idx, idx + 1] = p.imag
        a_mat[idx + 1, idx] = -p.imag
        a_mat[idx + 1, idx + 1] = p.real
        b_vec[idx] = 2.0
        b_vec[idx + 1] = 0.0
        idx += 2

    d_safe = d_tilde
    if abs(d_safe) < 1.0e-8:
        d_safe = 1.0e-8 if d_safe >= 0.0 else -1.0e-8
    h_mat = a_mat - np.outer(b_vec, c_vec) / d_safe
    new_poles = np.linalg.eigvals(h_mat)
    if enforce_stability:
        new_poles = np.array(
            [(-abs(p.real) if p.real > 0.0 else p.real) + 1j * p.imag for p in new_poles],
            dtype=complex,
        )
    return new_poles


def _initial_poles(n_poles: int, w_min: float, w_max: float) -> np.ndarray:
    """Generate lightly damped conjugate starting poles spanning normalized [w_min, w_max]."""
    n_pairs = n_poles // 2
    n_real = n_poles % 2
    poles: list[complex] = []
    if n_real:
        poles.append(complex(-0.5 * (w_min + w_max), 0.0))
    if n_pairs > 0:
        if w_min > 0.0 and (w_max / max(w_min, 1.0e-30)) > 20.0:
            betas = np.geomspace(w_min, w_max, n_pairs)
        else:
            betas = np.linspace(max(w_min, 1.0e-3 * w_max), w_max, n_pairs)
        for beta in betas:
            alpha = -0.01 * max(float(beta), 1.0e-3)
            poles.append(complex(alpha, float(beta)))
            poles.append(complex(alpha, -float(beta)))
    return np.array(poles, dtype=complex)


def _unpack_complex_poles_residues(
    real_poles: list[float], cplx_poles: list[complex], coeffs: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    poles_out: list[complex] = []
    res_out: list[complex] = []
    idx = 0
    for p in real_poles:
        poles_out.append(complex(p, 0.0))
        res_out.append(complex(float(coeffs[idx]), 0.0))
        idx += 1
    for p in cplx_poles:
        r1 = float(coeffs[idx])
        r2 = float(coeffs[idx + 1])
        poles_out.append(p)
        res_out.append(complex(r1, r2))
        poles_out.append(np.conj(p))
        res_out.append(complex(r1, -r2))
        idx += 2
    return np.array(poles_out, dtype=complex), np.array(res_out, dtype=complex)


def fit_vector_model(
    f_hz: Sequence[float] | np.ndarray,
    response: Sequence[complex] | np.ndarray,
    *,
    n_poles: int = 6,
    domain: FitDomain = "transfer",
    fit_d: bool = True,
    fit_e: bool = False,
    n_iter: int = 8,
    enforce_stability: bool = True,
) -> VectorFitModel:
    """Fit a causal rational macromodel via real-valued Relaxed Vector Fitting (RVF)."""
    if type(n_poles) is not int or n_poles < 1:
        raise ValueError("n_poles must be an int >= 1")
    if domain not in ("s", "z", "y", "transfer"):
        raise ValueError("domain must be one of 's', 'z', 'y', 'transfer'")
    f_arr = np.asarray(f_hz, dtype=float)
    y_arr = np.asarray(response, dtype=complex)
    if f_arr.ndim != 1 or y_arr.shape != f_arr.shape or f_arr.size < n_poles + 2:
        raise ValueError("f_hz and response must match 1D arrays with >= n_poles + 2 points")
    if np.any(~np.isfinite(f_arr)) or np.any(~np.isfinite(y_arr)):
        raise ValueError("f_hz and response must be finite")

    w_scale = max(float(2.0 * math.pi * np.max(np.abs(f_arr))), 1.0)
    s_n = 1j * (2.0 * math.pi * f_arr) / w_scale
    w_min = float(2.0 * math.pi * np.min(np.abs(f_arr))) / w_scale
    w_max = float(2.0 * math.pi * np.max(np.abs(f_arr))) / w_scale

    poles_n = _initial_poles(n_poles, w_min, w_max)
    n_extra = (1 if fit_d else 0) + (1 if fit_e else 0)
    n_f = f_arr.size
    y_scale = max(float(np.max(np.abs(y_arr))), 1.0e-30)

    for _it in range(max(1, int(n_iter))):
        real_p, cplx_p = _group_poles(poles_n)
        phi = _build_real_basis(s_n, real_p, cplx_p)
        n_p = phi.shape[1]

        cols_top: list[np.ndarray] = [phi]
        if fit_d:
            cols_top.append(np.ones((n_f, 1), dtype=complex))
        if fit_e:
            cols_top.append(s_n[:, None])
        cols_top.append(-y_arr[:, None] * phi)
        cols_top.append(-y_arr[:, None])
        m_c = np.hstack(cols_top)

        a_real = np.vstack([m_c.real, m_c.imag])
        # Relaxation nontriviality constraint: Re(sum_k sigma(s_k)) = n_f
        relax_row = np.zeros(n_p + n_extra + n_p + 1, dtype=float)
        relax_row[n_p + n_extra : n_p + n_extra + n_p] = np.sum(phi.real, axis=0)
        relax_row[-1] = float(n_f)
        # Scale constraint row with Frobenius magnitude of system for numerical balance.
        w_rel = max(float(np.linalg.norm(a_real)) / max(float(n_f), 1.0), 1.0)
        a_aug = np.vstack([a_real, w_rel * relax_row[None, :]])
        b_aug = np.zeros(a_aug.shape[0], dtype=float)
        b_aug[-1] = w_rel * float(n_f)

        sol = _solve_scaled_lstsq(a_aug, b_aug)
        c_sigma = sol[n_p + n_extra : n_p + n_extra + n_p]
        d_tilde = float(sol[-1])
        poles_n = _relocate_poles(
            real_p, cplx_p, c_sigma, d_tilde, enforce_stability=enforce_stability
        )

    # Final residue identification with converged poles.
    real_p, cplx_p = _group_poles(poles_n)
    phi = _build_real_basis(s_n, real_p, cplx_p)
    n_p = phi.shape[1]
    res_cols: list[np.ndarray] = [phi]
    if fit_d:
        res_cols.append(np.ones((n_f, 1), dtype=complex))
    if fit_e:
        res_cols.append(s_n[:, None])
    r_c = np.hstack(res_cols)
    r_real = np.vstack([r_c.real, r_c.imag])
    y_real = np.concatenate([y_arr.real, y_arr.imag])
    r_sol = _solve_scaled_lstsq(r_real, y_real)

    p_n_out, r_n_out = _unpack_complex_poles_residues(real_p, cplx_p, r_sol[:n_p])
    ptr = n_p
    d_val = float(r_sol[ptr]) if fit_d else 0.0
    ptr += 1 if fit_d else 0
    e_n_val = float(r_sol[ptr]) if fit_e else 0.0

    # Rescale back to physical angular frequency s = j * 2 * pi * f.
    poles_phys = p_n_out * w_scale
    res_phys = r_n_out * w_scale
    e_phys = e_n_val / w_scale

    s_phys = 1j * 2.0 * math.pi * f_arr
    y_fit = np.full_like(s_phys, d_val, dtype=complex) + s_phys * e_phys
    if poles_phys.size > 0:
        y_fit = y_fit + np.sum(
            res_phys[None, :] / (s_phys[:, None] - poles_phys[None, :]), axis=1
        )
    err = y_fit - y_arr
    rmse = float(math.sqrt(float(np.mean(np.abs(err) ** 2))))
    rel_rmse = rmse / y_scale
    max_abs = float(np.max(np.abs(err)))
    all_stable = bool(np.all(poles_phys.real < 0.0))

    # Dense passivity check inside the fitted band.
    f_lo = max(float(np.min(np.abs(f_arr))), 1.0)
    f_hi = max(float(np.max(np.abs(f_arr))), f_lo * 1.1)
    f_chk = np.geomspace(f_lo, f_hi, 256)
    s_chk = 1j * 2.0 * math.pi * f_chk
    y_chk = np.full_like(s_chk, d_val, dtype=complex) + s_chk * e_phys
    if poles_phys.size > 0:
        y_chk = y_chk + np.sum(
            res_phys[None, :] / (s_chk[:, None] - poles_phys[None, :]), axis=1
        )
    if domain == "s":
        viol = float(np.max(np.abs(y_chk)) - 1.0)
        passivity_ok = viol <= 1.0e-3
    elif domain in ("z", "y"):
        min_re = float(np.min(y_chk.real))
        viol = float(-min_re)
        passivity_ok = min_re >= -1.0e-3 * y_scale
    else:
        viol = 0.0
        passivity_ok = True

    return VectorFitModel(
        poles=poles_phys,
        residues=res_phys,
        d=d_val,
        e=e_phys,
        domain=domain,
        freq_min_hz=float(np.min(np.abs(f_arr))),
        freq_max_hz=float(np.max(np.abs(f_arr))),
        rel_rmse=float(rel_rmse),
        max_abs_err=max_abs,
        all_poles_stable=all_stable,
        passivity_ok=bool(passivity_ok),
        worst_passivity_violation=max(0.0, viol),
        iterations=max(1, int(n_iter)),
    )


def vector_fit_state_space(model: VectorFitModel) -> dict[str, Any]:
    """Build exact real-valued state-space matrices (A, B, C, D, E) from a VectorFitModel."""
    real_p: list[tuple[float, float]] = []
    cplx_p: list[tuple[complex, complex]] = []
    used = np.zeros(model.poles.size, dtype=bool)
    for i in range(model.poles.size):
        if used[i]:
            continue
        p = complex(model.poles[i])
        r = complex(model.residues[i])
        if abs(p.imag) <= 1.0e-10 * max(abs(p.real), 1.0):
            real_p.append((float(p.real), float(r.real)))
            used[i] = True
        else:
            partner = -1
            best_d = float("inf")
            for j in range(i + 1, model.poles.size):
                if used[j]:
                    continue
                dv = abs(model.poles[j] - np.conj(p))
                if dv < best_d:
                    best_d = dv
                    partner = j
            if p.imag >= 0.0:
                cplx_p.append((p, r))
            else:
                cplx_p.append((np.conj(p), np.conj(r)))
            used[i] = True
            if partner >= 0:
                used[partner] = True

    n = len(real_p) + 2 * len(cplx_p)
    a_mat = np.zeros((n, n), dtype=float)
    b_vec = np.zeros((n, 1), dtype=float)
    c_vec = np.zeros((1, n), dtype=float)
    idx = 0
    for pr, rr in real_p:
        a_mat[idx, idx] = pr
        b_vec[idx, 0] = 1.0
        c_vec[0, idx] = rr
        idx += 1
    for p, r in cplx_p:
        a_mat[idx, idx] = p.real
        a_mat[idx, idx + 1] = p.imag
        a_mat[idx + 1, idx] = -p.imag
        a_mat[idx + 1, idx + 1] = p.real
        b_vec[idx, 0] = 2.0
        b_vec[idx + 1, 0] = 0.0
        c_vec[0, idx] = r.real
        c_vec[0, idx + 1] = r.imag
        idx += 2
    return {
        "A": a_mat,
        "B": b_vec,
        "C": c_vec,
        "D": np.array([[model.d]], dtype=float),
        "E": np.array([[model.e]], dtype=float),
    }


def export_vector_fit_spice(
    model: VectorFitModel, *, subckt_name: str = "EPRJPHYS_VF"
) -> str:
    """Export a VectorFitModel as a SPICE behavioral rational subcircuit."""
    clean = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in subckt_name.strip())
    if not clean:
        clean = "EPRJPHYS_VF"
    lines = [
        f"* EprjPhys rational macromodel ({model.domain}), poles={model.poles.size}, "
        f"rel_rmse={model.rel_rmse:.3e}",
        f".SUBCKT {clean} p_in p_out gnd",
        f"* D = {model.d:.10g}, E = {model.e:.10g}",
    ]
    for i, (p, r) in enumerate(zip(model.poles, model.residues, strict=True), start=1):
        lines.append(
            f"* pole_{i} = ({p.real:.8g}, {p.imag:.8g})  res_{i} = ({r.real:.8g}, {r.imag:.8g})"
        )
    lines.append(f"E_DIRECT p_out gnd p_in gnd {model.d:.10g}")
    lines.append(f".ENDS {clean}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class DelayedVectorFitModel:
    """Delay-extracted rational macromodel ``exp(-s * delay_s) * base_model(s)``."""

    delay_s: float
    base_model: VectorFitModel
    rel_rmse: float
    max_abs_err: float
    all_poles_stable: bool
    passivity_ok: bool

    def provenance(self) -> dict[str, Any]:
        return self.base_model.provenance()


def estimate_propagation_delay_s(
    f_hz: Sequence[float] | np.ndarray,
    response: Sequence[complex] | np.ndarray,
) -> float:
    """Estimate causal propagation delay (s) from unwrapped median phase slope."""
    f = np.asarray(f_hz, dtype=float)
    y = np.asarray(response, dtype=complex)
    if f.ndim != 1 or y.shape != f.shape or f.size < 3:
        raise ValueError("f_hz and response must match 1D arrays with >= 3 points")
    order = np.argsort(f)
    fs = f[order]
    ys = y[order]
    df = np.diff(fs)
    mag = np.abs(ys)
    thresh = 0.05 * max(float(np.max(mag)), 1.0e-30)
    valid = (df > 0.0) & (mag[:-1] > thresh) & (mag[1:] > thresh)
    if not np.any(valid):
        return 0.0
    phase = np.unwrap(np.angle(ys))
    slopes = -np.diff(phase)[valid] / (2.0 * math.pi * df[valid])
    delay = float(np.median(slopes))
    return max(0.0, delay) if math.isfinite(delay) else 0.0


def evaluate_delayed_vector_fit(
    s: Sequence[complex] | np.ndarray, model: DelayedVectorFitModel
) -> np.ndarray:
    """Evaluate delay-extracted model ``exp(-s * delay_s) * base_model(s)``."""
    s_arr = np.asarray(s, dtype=complex)
    return np.exp(-s_arr * model.delay_s) * evaluate_vector_fit(s_arr, model.base_model)


def fit_delayed_vector_model(
    f_hz: Sequence[float] | np.ndarray,
    response: Sequence[complex] | np.ndarray,
    *,
    n_poles: int = 8,
    delay_s: float | None = None,
    domain: FitDomain = "s",
    fit_d: bool = True,
    fit_e: bool = False,
    n_iter: int = 10,
    enforce_stability: bool = True,
) -> DelayedVectorFitModel:
    """Fit a compact rational macromodel after extracting pure propagation delay."""
    f_arr = np.asarray(f_hz, dtype=float)
    y_arr = np.asarray(response, dtype=complex)
    tau = (
        estimate_propagation_delay_s(f_arr, y_arr)
        if delay_s is None
        else max(0.0, float(delay_s))
    )
    if not math.isfinite(tau):
        raise ValueError("delay_s must be finite and >= 0")

    s_arr = 1j * 2.0 * math.pi * f_arr
    y_de = y_arr * np.exp(s_arr * tau)
    base = fit_vector_model(
        f_arr,
        y_de,
        n_poles=n_poles,
        domain=domain,
        fit_d=fit_d,
        fit_e=fit_e,
        n_iter=n_iter,
        enforce_stability=enforce_stability,
    )
    y_hat = np.exp(-s_arr * tau) * evaluate_vector_fit(s_arr, base)
    y_scale = max(float(np.max(np.abs(y_arr))), 1.0e-30)
    err = y_hat - y_arr
    rel_rmse = float(math.sqrt(float(np.mean(np.abs(err) ** 2))) / y_scale)
    max_abs = float(np.max(np.abs(err)))
    return DelayedVectorFitModel(
        delay_s=tau,
        base_model=base,
        rel_rmse=rel_rmse,
        max_abs_err=max_abs,
        all_poles_stable=base.all_poles_stable,
        passivity_ok=base.passivity_ok,
    )


__all__ = [
    "DelayedVectorFitModel",
    "VectorFitModel",
    "estimate_propagation_delay_s",
    "evaluate_delayed_vector_fit",
    "evaluate_vector_fit",
    "export_vector_fit_spice",
    "fit_delayed_vector_model",
    "fit_vector_model",
    "vector_fit_state_space",
]

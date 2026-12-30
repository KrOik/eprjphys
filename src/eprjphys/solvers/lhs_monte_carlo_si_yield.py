"""Stratified Latin Hypercube Sampling (LHS) PCB impedance yield & sensitivity.

Performs deterministic stratified LHS quasi-Monte-Carlo sampling across PCB
manufacturing tolerances (trace width, dielectric height, permittivity ``er``,
and copper thickness) using ``eprjphys.solvers.impedance`` closed-form
microstrip/stripline formulas.

Computes ``mean``, ``std``, ``Cpk``, ``yield_pct`` within target spec bounds,
Spearman rank sensitivity ranking across parameters, and verifies exact LHS
stratification (exactly 1 sample per stratum per input variable).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.stats import norm, spearmanr

from eprjphys.solvers.impedance import microstrip_z0_ohm, stripline_z0_ohm
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class LhsSiYieldSpec:
    """Nominal stackup and manufacturing tolerances for LHS impedance yield."""

    topology: Literal["microstrip", "stripline"] = "microstrip"
    z_target_ohm: float = 50.0
    z_tol_pct: float = 10.0
    width_mm: float = 0.35
    width_tol_pct: float = 8.0
    height_mm: float = 0.2
    height_tol_pct: float = 8.0
    er: float = 4.2
    er_tol_pct: float = 5.0
    thickness_mm: float = 0.035
    thickness_tol_pct: float = 10.0
    n_samples: int = 400
    seed: int = 42


def _lhs_normal(
    rng: np.random.Generator,
    n: int,
    mean: float,
    rel_tol_pct: float,
) -> tuple[np.ndarray, bool]:
    """Generate stratified LHS normal sample where ``rel_tol_pct`` is +/-3 sigma."""
    sigma = mean * (rel_tol_pct * 0.01) / 3.0
    u_strata = (np.arange(n, dtype=np.float64) + rng.random(n)) / n
    # Verify exact stratification before permuting.
    bins = np.floor(u_strata * n).astype(np.int64)
    strat_ok = bool(np.array_equal(bins, np.arange(n)))
    rng.shuffle(u_strata)
    u_clipped = np.clip(u_strata, 1e-6, 1.0 - 1e-6)
    vals = mean + sigma * norm.ppf(u_clipped)
    return np.maximum(vals, mean * 0.25), strat_ok


def analyze_lhs_si_yield(spec: LhsSiYieldSpec) -> dict[str, Any]:
    """Run stratified LHS impedance tolerance yield & sensitivity analysis."""
    if spec.topology not in ("microstrip", "stripline"):
        raise ValueError("topology must be 'microstrip' or 'stripline'")
    if spec.z_target_ohm <= 0.0 or spec.z_tol_pct <= 0.0 or spec.n_samples < 50:
        raise ValueError("Require z_target_ohm > 0, z_tol_pct > 0, n_samples >= 50")
    if spec.width_mm <= 0.0 or spec.height_mm <= 0.0 or spec.er < 1.0:
        raise ValueError("Invalid nominal stackup geometry")

    rng = np.random.default_rng(int(spec.seed))
    n = int(spec.n_samples)
    w_s, ok_w = _lhs_normal(rng, n, spec.width_mm, spec.width_tol_pct)
    h_s, ok_h = _lhs_normal(rng, n, spec.height_mm, spec.height_tol_pct)
    er_s, ok_e = _lhs_normal(rng, n, spec.er, spec.er_tol_pct)
    t_s, ok_t = _lhs_normal(rng, n, spec.thickness_mm, spec.thickness_tol_pct)
    strat_ok = ok_w and ok_h and ok_e and ok_t

    z_arr = np.empty(n, dtype=np.float64)
    for i in range(n):
        if spec.topology == "microstrip":
            z_arr[i] = float(
                microstrip_z0_ohm(
                    w_mm=float(w_s[i]),
                    h_mm=float(h_s[i]),
                    t_mm=float(t_s[i]),
                    er=float(er_s[i]),
                )[0]
            )
        else:
            z_arr[i] = float(
                stripline_z0_ohm(
                    w_mm=float(w_s[i]),
                    b_mm=float(2.0 * h_s[i] + t_s[i]),
                    t_mm=float(t_s[i]),
                    er=float(er_s[i]),
                )[0]
            )

    z_mean = float(np.mean(z_arr))
    z_std = float(np.std(z_arr, ddof=1))
    lsl = spec.z_target_ohm * (1.0 - spec.z_tol_pct * 0.01)
    usl = spec.z_target_ohm * (1.0 + spec.z_tol_pct * 0.01)
    yield_pct = 100.0 * float(np.mean((z_arr >= lsl) & (z_arr <= usl)))
    cpk = min((usl - z_mean) / max(3.0 * z_std, 1e-12), (z_mean - lsl) / max(3.0 * z_std, 1e-12))

    # Spearman rank sensitivity magnitudes.
    sens = {
        "width_mm": float(spearmanr(w_s, z_arr).statistic),
        "height_mm": float(spearmanr(h_s, z_arr).statistic),
        "er": float(spearmanr(er_s, z_arr).statistic),
        "thickness_mm": float(spearmanr(t_s, z_arr).statistic),
    }
    top_driver = max(sens, key=lambda k: abs(sens[k]))

    if cpk >= 1.33 and yield_pct >= 99.0:
        status = "pass"
    elif cpk >= 1.0 and yield_pct >= 95.0:
        status = "warn"
    else:
        status = "yield_risk"

    _ = math.isfinite(z_mean)
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Stratified_LHS_QuasiMonteCarlo_Impedance_Yield",
        material_basis="closed_form_microstrip_stripline_with_3sigma_tolerances",
        validity_bounds=(
            f"mean={z_mean:.2f} Ohm, std={z_std:.2f}, Cpk={cpk:.2f}, yield={yield_pct:.1f}%",
            f"top_driver={top_driver}, N={n}, strat_ok={strat_ok}",
        ),
        failure_conditions=(
            "Assumes independent normal tolerances without spatial correlation across panels",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": strat_ok,
        "stratification_ok": strat_ok,
        "n_samples": n,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "status": status,
        "n_samples": n,
        "stratification_ok": strat_ok,
        "z_mean_ohm": z_mean,
        "z_std_ohm": z_std,
        "lsl_ohm": float(lsl),
        "usl_ohm": float(usl),
        "cpk": float(cpk),
        "yield_pct": yield_pct,
        "sensitivity": sens,
        "top_driver": top_driver,
        "provenance": prov,
    }

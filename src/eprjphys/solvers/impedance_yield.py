"""Controlled-impedance fabrication tolerance Monte-Carlo yield and sensitivity analyzer.

Reuses the repository's closed-form Hammerstad-Jensen microstrip, LPI-coated microstrip,
Wheeler/Wadell stripline, and edge-coupled differential impedance models to evaluate
statistical spread, Cp/Cpk process capability, yield within target tolerance bands,
central finite-difference elasticities, and variance contributions across manufacturing
variations (trace width, spacing, dielectric thickness, Er, and copper thickness).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.impedance import (
    coated_microstrip_z0_ohm,
    edge_coupled_diff_impedance,
    microstrip_z0_ohm,
    stripline_z0_ohm,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

ImpedanceTopology = Literal[
    "microstrip",
    "coated_microstrip",
    "stripline",
    "diff_microstrip",
    "diff_coated_microstrip",
    "diff_stripline",
]


@dataclass(frozen=True, slots=True)
class ImpedanceFabSpec:
    """Nominal cross-section and 3-sigma manufacturing tolerances for impedance yield."""

    topology: ImpedanceTopology
    target_ohm: float
    tolerance_pct: float = 10.0
    w_mm: float = 0.2
    h_mm: float = 0.1
    t_mm: float = 0.035
    er: float = 4.2
    s_mm: float = 0.15
    # 3-sigma manufacturing tolerances (all >= 0)
    w_tol_mm: float = 0.015
    h_tol_pct: float = 10.0
    t_tol_pct: float = 10.0
    er_tol_pct: float = 4.0
    s_tol_mm: float = 0.015
    etch_factor: float | None = None

    def __post_init__(self) -> None:
        validate_positive_finite(self.target_ohm, "target_ohm")
        validate_positive_finite(self.tolerance_pct, "tolerance_pct")
        validate_positive_finite(self.w_mm, "w_mm")
        validate_positive_finite(self.h_mm, "h_mm")
        validate_positive_finite(self.er, "er")
        if self.er < 1.0:
            raise ValueError("er must be >= 1.0")
        if not (math.isfinite(self.t_mm) and self.t_mm >= 0.0):
            raise ValueError("t_mm must be finite and >= 0")
        is_diff = self.topology.startswith("diff_")
        if is_diff:
            validate_positive_finite(self.s_mm, "s_mm")
        for name in ("w_tol_mm", "h_tol_pct", "t_tol_pct", "er_tol_pct", "s_tol_mm"):
            val = float(getattr(self, name))
            if not (math.isfinite(val) and val >= 0.0):
                raise ValueError(f"{name} must be finite and >= 0")
        if self.topology not in (
            "microstrip",
            "coated_microstrip",
            "stripline",
            "diff_microstrip",
            "diff_coated_microstrip",
            "diff_stripline",
        ):
            raise ValueError(f"Unsupported impedance topology: {self.topology!r}")


def _eval_single(
    topology: ImpedanceTopology,
    w_mm: float,
    h_mm: float,
    t_mm: float,
    er: float,
    s_mm: float,
    etch_factor: float | None,
) -> float:
    if topology == "microstrip":
        z0, _ = microstrip_z0_ohm(w_mm, h_mm, t_mm, er, etch_factor=etch_factor)
        return float(z0)
    if topology == "coated_microstrip":
        if etch_factor is not None:
            z0, _ = coated_microstrip_z0_ohm(w_mm, h_mm, t_mm, er, etch_factor=etch_factor)
        else:
            z0, _ = coated_microstrip_z0_ohm(w_mm, h_mm, t_mm, er)
        return float(z0)
    if topology == "stripline":
        b_mm = 2.0 * h_mm + t_mm
        z0, _ = stripline_z0_ohm(w_mm, b_mm, t_mm, er, etch_factor=etch_factor)
        return float(z0)
    if topology == "diff_microstrip":
        _, _, z_diff, _ = edge_coupled_diff_impedance(
            w_mm, s_mm, h_mm, t_mm, er, topology="microstrip", etch_factor=etch_factor
        )
        return float(z_diff)
    if topology == "diff_coated_microstrip":
        _, _, z_diff, _ = edge_coupled_diff_impedance(
            w_mm, s_mm, h_mm, t_mm, er, topology="coated_microstrip", etch_factor=etch_factor
        )
        return float(z_diff)
    if topology == "diff_stripline":
        b_mm = 2.0 * h_mm + t_mm
        _, _, z_diff, _ = edge_coupled_diff_impedance(
            w_mm, s_mm, h_mm, t_mm, er, topology="stripline", b_mm=b_mm, etch_factor=etch_factor
        )
        return float(z_diff)
    raise ValueError(f"Unsupported impedance topology: {topology!r}")


def evaluate_impedance_yield(
    spec: ImpedanceFabSpec,
    *,
    n_samples: int = 2000,
    seed: int = 42,
    n_bins: int = 20,
) -> dict[str, Any]:
    """Run seeded Monte-Carlo yield and sensitivity analysis for controlled impedance."""
    n = max(100, min(20000, int(n_samples)))
    bins = max(5, min(60, int(n_bins)))
    is_diff = spec.topology.startswith("diff_")

    z_nom = _eval_single(
        spec.topology, spec.w_mm, spec.h_mm, spec.t_mm, spec.er, spec.s_mm, spec.etch_factor
    )
    lsl = spec.target_ohm * (1.0 - spec.tolerance_pct / 100.0)
    usl = spec.target_ohm * (1.0 + spec.tolerance_pct / 100.0)

    # 1-sigma from 3-sigma tolerances.
    sig_w = spec.w_tol_mm / 3.0
    sig_h = (spec.h_mm * spec.h_tol_pct / 100.0) / 3.0
    sig_t = (spec.t_mm * spec.t_tol_pct / 100.0) / 3.0
    sig_er = (spec.er * spec.er_tol_pct / 100.0) / 3.0
    sig_s = (spec.s_tol_mm / 3.0) if is_diff else 0.0

    rng = np.random.default_rng(int(seed))
    ws = np.clip(rng.normal(spec.w_mm, sig_w, n), max(0.01, 0.25 * spec.w_mm), 4.0 * spec.w_mm)
    hs = np.clip(rng.normal(spec.h_mm, sig_h, n), max(0.01, 0.25 * spec.h_mm), 4.0 * spec.h_mm)
    ts = np.clip(
        rng.normal(spec.t_mm, sig_t, n),
        0.0 if spec.t_mm == 0.0 else max(0.002, 0.25 * spec.t_mm),
        max(0.002, 4.0 * spec.t_mm),
    )
    ers = np.clip(rng.normal(spec.er, sig_er, n), 1.0, 20.0)
    ss = (
        np.clip(rng.normal(spec.s_mm, sig_s, n), max(0.01, 0.25 * spec.s_mm), 4.0 * spec.s_mm)
        if is_diff
        else np.full(n, spec.s_mm)
    )

    zs = np.array(
        [
            _eval_single(
                spec.topology,
                float(ws[i]),
                float(hs[i]),
                float(ts[i]),
                float(ers[i]),
                float(ss[i]),
                spec.etch_factor,
            )
            for i in range(n)
        ],
        dtype=float,
    )

    if n <= 1 or bool(np.all(zs == zs[0])):
        z_mean = float(zs[0])
        z_std = 0.0
    else:
        z_mean = float(np.mean(zs))
        z_std = float(np.std(zs, ddof=1))
    p5, p50, p95 = (float(x) for x in np.percentile(zs, [5.0, 50.0, 95.0]))
    in_spec = (zs >= lsl) & (zs <= usl)
    yield_pct = float(np.mean(in_spec) * 100.0)

    if z_std > 1.0e-12:
        cp = float((usl - lsl) / (6.0 * z_std))
        cpk = float(min((usl - z_mean) / (3.0 * z_std), (z_mean - lsl) / (3.0 * z_std)))
    else:
        inside_nom = lsl <= z_mean <= usl
        cp = float("inf") if inside_nom else 0.0
        cpk = float("inf") if inside_nom else 0.0

    # Central finite-difference normalized elasticities (dZ/Z) / (dp/p).
    rel_step = 0.01
    param_defs: list[tuple[str, float, np.ndarray, float]] = [
        ("w_mm", spec.w_mm, ws, sig_w),
        ("h_mm", spec.h_mm, hs, sig_h),
        ("t_mm", spec.t_mm, ts, sig_t),
        ("er", spec.er, ers, sig_er),
    ]
    if is_diff:
        param_defs.append(("s_mm", spec.s_mm, ss, sig_s))

    elasticities: dict[str, float] = {}
    for pname, pnom, _, _ in param_defs:
        if pnom <= 0.0:
            elasticities[pname] = 0.0
            continue
        dp = max(pnom * rel_step, 1.0e-6)
        if pname == "er" and pnom - dp < 1.0:
            dp = 0.5 * max(pnom - 1.0, 1.0e-4)
        vals_p = {
            "w_mm": spec.w_mm,
            "h_mm": spec.h_mm,
            "t_mm": spec.t_mm,
            "er": spec.er,
            "s_mm": spec.s_mm,
        }
        vals_m = dict(vals_p)
        vals_p[pname] = pnom + dp
        vals_m[pname] = max(1.0e-6 if pname != "er" else 1.0, pnom - dp)
        zp = _eval_single(
            spec.topology,
            vals_p["w_mm"], vals_p["h_mm"], vals_p["t_mm"], vals_p["er"], vals_p["s_mm"],
            spec.etch_factor,
        )
        zm = _eval_single(
            spec.topology,
            vals_m["w_mm"], vals_m["h_mm"], vals_m["t_mm"], vals_m["er"], vals_m["s_mm"],
            spec.etch_factor,
        )
        dz_dp = (zp - zm) / (vals_p[pname] - vals_m[pname])
        elasticities[pname] = float((dz_dp * pnom) / max(z_nom, 1.0e-12))

    # Standardized OLS regression variance contributions (sum ~ 100%).
    active_cols: list[tuple[str, np.ndarray]] = []
    for pname, _, arr, sig in param_defs:
        sd = float(np.std(arr))
        if sig > 0.0 and sd > 1.0e-15:
            active_cols.append((pname, (arr - float(np.mean(arr))) / sd))

    var_contrib: dict[str, float] = {pname: 0.0 for pname, _, _, _ in param_defs}
    r2_fit = 1.0
    dominant_param = "none"
    if z_std > 1.0e-12 and active_cols:
        x_mat = np.column_stack([col for _, col in active_cols])
        y_std = (zs - z_mean) / z_std
        betas, _, _, _ = np.linalg.lstsq(x_mat, y_std, rcond=None)
        y_hat = x_mat @ betas
        ss_res = float(np.sum((y_std - y_hat) ** 2))
        ss_tot = float(np.sum(y_std**2))
        r2_fit = float(max(0.0, 1.0 - ss_res / max(ss_tot, 1.0e-30)))
        weights = betas**2
        w_sum = float(np.sum(weights))
        if w_sum > 0.0:
            for (pname, _), wt in zip(active_cols, weights, strict=True):
                var_contrib[pname] = float(wt / w_sum * 100.0)
            dominant_param = max(var_contrib, key=lambda k: var_contrib[k])

    counts, edges = np.histogram(zs, bins=bins)
    hist_rows = [
        {
            "bin_lo_ohm": float(edges[i]),
            "bin_hi_ohm": float(edges[i + 1]),
            "bin_center_ohm": float(0.5 * (edges[i] + edges[i + 1])),
            "count": int(counts[i]),
        }
        for i in range(bins)
    ]

    return {
        "topology": spec.topology,
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "n_samples": n,
        "seed": int(seed),
        "target_ohm": spec.target_ohm,
        "tolerance_pct": spec.tolerance_pct,
        "lsl_ohm": float(lsl),
        "usl_ohm": float(usl),
        "z_nominal_ohm": float(z_nom),
        "z_mean_ohm": z_mean,
        "z_std_ohm": z_std,
        "z_p5_ohm": p5,
        "z_p50_ohm": p50,
        "z_p95_ohm": p95,
        "z_min_ohm": float(np.min(zs)),
        "z_max_ohm": float(np.max(zs)),
        "cp": None if math.isinf(cp) else cp,
        "cpk": None if math.isinf(cpk) else cpk,
        "yield_pct": yield_pct,
        "passed": bool(yield_pct >= 99.73),
        "elasticities": elasticities,
        "variance_contributions_pct": var_contrib,
        "dominant_parameter": dominant_param,
        "r2_fit": r2_fit,
        "histogram": hist_rows,
        "provenance": PhysicsProvenance(
            model_basis="numerical",
            governing_equation="Monte_Carlo_Propagation_over_Closed_Form_Transmission_Line",
            material_basis="user_override",
            validity_bounds=(
                f"topology={spec.topology}, n_samples={n}, seed={seed}",
                "Independent Gaussian 3-sigma tolerances; ignores spatial glass-weave correlation",
            ),
            failure_conditions=(
                "Strong correlation between laminate press-out h and effective Er",
                "Extreme frequency dispersion or copper surface roughness not modeled in DC-TLine",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


__all__ = ["ImpedanceFabSpec", "evaluate_impedance_yield"]

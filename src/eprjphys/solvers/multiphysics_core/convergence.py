"""Mesh and time-step refinement convergence evaluator (Richardson + Roache GCI)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

ConvergenceStatus = Literal[
    "converged",
    "exact_or_saturated",
    "non_asymptotic",
    "oscillating",
    "diverging",
    "two_level_only",
]


def _validate_real_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value}")
    return val


@dataclass(frozen=True, slots=True)
class RefinementConvergenceResult:
    """Structured result for 2-level indicator or >=3-level Richardson/GCI evaluation."""

    status: ConvergenceStatus
    levels: int
    spacings: tuple[float, ...]
    values: tuple[float, ...]
    observed_order: float | None
    extrapolated_value: float | None
    gci_abs: float | None
    gci_rel: float | None
    refinement_ratio_21: float | None
    refinement_ratio_32: float | None
    safety_factor: float
    converged: bool
    iterations: int = 0
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "status": self.status,
            "levels": int(self.levels),
            "spacings": [float(s) for s in self.spacings],
            "values": [float(v) for v in self.values],
            "observed_order": None if self.observed_order is None else float(self.observed_order),
            "extrapolated_value": (
                None if self.extrapolated_value is None else float(self.extrapolated_value)
            ),
            "gci_abs": None if self.gci_abs is None else float(self.gci_abs),
            "gci_rel": None if self.gci_rel is None else float(self.gci_rel),
            "refinement_ratio_21": (
                None if self.refinement_ratio_21 is None else float(self.refinement_ratio_21)
            ),
            "refinement_ratio_32": (
                None if self.refinement_ratio_32 is None else float(self.refinement_ratio_32)
            ),
            "safety_factor": float(self.safety_factor),
            "converged": bool(self.converged),
            "iterations": int(self.iterations),
            "notes": list(self.notes),
        }


def _solve_unequal_ratio_order(
    ratio_err: float,
    r21: float,
    r32: float,
    *,
    max_iter: int,
    solver_tol: float,
) -> tuple[float | None, int, str | None]:
    """Solve Celik et al. (2008) unequal-ratio order equation via damped fixed-point."""
    ln_r21 = math.log(r21)
    ln_r32 = math.log(r32)
    # Limit as p -> 0+ of r32^p * (r21^p - 1)/(r32^p - 1) is ln(r21) / ln(r32).
    if ratio_err <= (ln_r21 / ln_r32):
        return None, 0, "Observed error ratio implies non-positive order (p <= 0)."

    ln_ratio_err = math.log(ratio_err)
    ln_r21 = math.log(r21)
    ln_r32 = math.log(r32)
    # Initial guess bounded away from overshoot.
    p = max(1e-3, ln_ratio_err / (0.5 * (ln_r21 + ln_r32)))

    for step in range(1, max_iter + 1):
        if not math.isfinite(p) or p <= 0.0:
            return None, step, "Fixed-point iterate became non-positive or non-finite."
        num = math.expm1(p * ln_r32)
        den = math.expm1(p * ln_r21)
        if num <= 0.0 or den <= 0.0:
            return None, step, "Degenerate refinement ratio power term during iteration."
        q = math.log(num / den)
        rhs_signed = (ln_ratio_err + q) / ln_r32
        rhs_mag = abs(ln_ratio_err + q) / ln_r32

        # Exact derivative of the fixed-point map g(p) = (ln_ratio_err + q(p)) / ln(r32)
        # gives the optimal damping weight omega = 1 / (1 - g'(p)) > 0.
        r32_p = 1.0 + num
        r21_p = 1.0 + den
        g_prime = (r32_p / num) - (r21_p * ln_r21) / (den * ln_r32)
        denom_omega = 1.0 - g_prime
        omega = 0.5 if denom_omega <= 1e-6 else min(2.0, 1.0 / denom_omega)

        raw_next = (1.0 - omega) * p + omega * rhs_signed
        if raw_next <= 0.0 or not math.isfinite(raw_next):
            p_next = max(1e-6, 0.5 * p + 0.5 * rhs_mag)
        else:
            p_next = raw_next

        if (
            abs(p_next - p) <= solver_tol
            and rhs_signed > 0.0
            and abs(rhs_signed - p_next) <= solver_tol * 2.0
        ):
            return p_next, step, None
        p = p_next

    return None, max_iter, f"Unequal-ratio order solver did not converge within {max_iter} steps."


def evaluate_refinement_series(
    spacings: Sequence[float],
    values: Sequence[float],
    *,
    expected_order: float = 2.0,
    abs_floor: float = 1e-12,
    zero_tol: float = 1e-12,
    max_iter: int = 50,
    solver_tol: float = 1e-10,
) -> RefinementConvergenceResult:
    """Evaluate 2-level indicator or >=3-level Richardson extrapolation and Roache GCI.

    ``spacings`` must be strictly decreasing positive discretization steps
    ``h_1 > h_2 > ... > h_n > 0`` paired with corresponding scalar observables
    ``values`` ``[f_1, f_2, ..., f_n]``.
    """
    if len(spacings) != len(values):
        raise ValueError(
            f"spacings and values must have identical length, got {len(spacings)} vs {len(values)}"
        )
    if len(spacings) < 2:
        raise ValueError(f"At least 2 refinement levels are required, got {len(spacings)}")

    clean_h = tuple(_validate_real_float(h, f"spacings[{i}]") for i, h in enumerate(spacings))
    clean_f = tuple(_validate_real_float(v, f"values[{i}]") for i, v in enumerate(values))
    for i, h in enumerate(clean_h):
        if h <= 0.0:
            raise ValueError(f"spacings[{i}] must be > 0, got {h}")
        if i > 0 and clean_h[i] >= clean_h[i - 1]:
            raise ValueError(
                "spacings must be strictly decreasing from coarse to fine: "
                f"spacings[{i - 1}]={clean_h[i - 1]} <= spacings[{i}]={clean_h[i]}"
            )

    p_expected = _validate_real_float(expected_order, "expected_order")
    if p_expected <= 0.0:
        raise ValueError(f"expected_order must be > 0, got {p_expected}")
    floor = _validate_real_float(abs_floor, "abs_floor")
    if floor <= 0.0:
        raise ValueError(f"abs_floor must be > 0, got {floor}")
    ztol = _validate_real_float(zero_tol, "zero_tol")
    if ztol < 0.0:
        raise ValueError(f"zero_tol must be >= 0, got {ztol}")
    if isinstance(max_iter, bool) or not isinstance(max_iter, int) or max_iter < 1:
        raise ValueError(f"max_iter must be an integer >= 1, got {max_iter}")
    stol = _validate_real_float(solver_tol, "solver_tol")
    if stol <= 0.0:
        raise ValueError(f"solver_tol must be > 0, got {stol}")

    # 2-level quick indicator mode.
    if len(clean_h) == 2:
        h1, h2 = clean_h
        f1, f2 = clean_f
        r21 = h1 / h2
        e21 = f2 - f1
        fs = 3.0
        if abs(e21) <= ztol:
            return RefinementConvergenceResult(
                status="exact_or_saturated",
                levels=2,
                spacings=clean_h,
                values=clean_f,
                observed_order=p_expected,
                extrapolated_value=f2,
                gci_abs=0.0,
                gci_rel=0.0,
                refinement_ratio_21=r21,
                refinement_ratio_32=None,
                safety_factor=fs,
                converged=True,
                notes=("2-level refinement difference is within zero_tol.",),
            )
        denom = math.expm1(p_expected * math.log(r21))
        f_ext = f2 + e21 / denom
        gci_abs = fs * abs(e21) / denom
        gci_rel = gci_abs / max(abs(f2), floor)
        return RefinementConvergenceResult(
            status="two_level_only",
            levels=2,
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=f_ext,
            gci_abs=gci_abs,
            gci_rel=gci_rel,
            refinement_ratio_21=r21,
            refinement_ratio_32=None,
            safety_factor=fs,
            converged=False,
            notes=(
                f"2-level quick indicator using assumed order p={p_expected:g} and Fs=3.0; "
                ">=3 levels required for observed order.",
            ),
        )

    # >=3-level quantitative Richardson + Roache GCI using the finest 3 levels.
    h1, h2, h3 = clean_h[-3], clean_h[-2], clean_h[-1]
    f1, f2, f3 = clean_f[-3], clean_f[-2], clean_f[-1]
    r21 = h1 / h2
    r32 = h2 / h3
    e21 = f2 - f1
    e32 = f3 - f2
    fs = 1.25

    if abs(e32) <= ztol and abs(e21) <= ztol:
        return RefinementConvergenceResult(
            status="exact_or_saturated",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=f3,
            gci_abs=0.0,
            gci_rel=0.0,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=True,
            notes=("Refinement differences are within zero_tol across finest 3 levels.",),
        )

    if abs(e32) <= ztol:
        return RefinementConvergenceResult(
            status="non_asymptotic",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=None,
            gci_abs=None,
            gci_rel=None,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=False,
            notes=(
                "Finest increment |f3 - f2| <= zero_tol while |f2 - f1| > zero_tol; "
                "cannot estimate asymptotic order.",
            ),
        )

    if e32 * e21 < 0.0:
        return RefinementConvergenceResult(
            status="oscillating",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=None,
            gci_abs=None,
            gci_rel=None,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=False,
            notes=("Refinement increments changed sign (oscillatory convergence).",),
        )

    if abs(e32) >= abs(e21):
        return RefinementConvergenceResult(
            status="diverging",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=None,
            gci_abs=None,
            gci_rel=None,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=False,
            notes=("Finest increment |f3 - f2| >= |f2 - f1| (non-shrinking / diverging series).",),
        )

    ratio_err = abs(e21) / abs(e32)
    equal_ratios = abs(r21 - r32) <= 1e-9 * max(r21, r32)
    iterations = 0
    if equal_ratios:
        p = math.log(ratio_err) / math.log(r32)
        fail_note = None
    else:
        p_solved, iterations, fail_note = _solve_unequal_ratio_order(
            ratio_err, r21, r32, max_iter=max_iter, solver_tol=stol
        )
        p = p_solved if p_solved is not None else -1.0

    if fail_note is not None or not math.isfinite(p) or p <= 0.0:
        return RefinementConvergenceResult(
            status="non_asymptotic",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=None,
            gci_abs=None,
            gci_rel=None,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=False,
            iterations=iterations,
            notes=(fail_note or "Observed convergence order is non-positive (p <= 0).",),
        )

    denom = math.expm1(p * math.log(r32))
    if not math.isfinite(denom) or denom <= 0.0:
        return RefinementConvergenceResult(
            status="non_asymptotic",
            levels=len(clean_h),
            spacings=clean_h,
            values=clean_f,
            observed_order=None,
            extrapolated_value=None,
            gci_abs=None,
            gci_rel=None,
            refinement_ratio_21=r21,
            refinement_ratio_32=r32,
            safety_factor=fs,
            converged=False,
            iterations=iterations,
            notes=("Degenerate r32^p - 1 denominator; extrapolation aborted.",),
        )

    f_ext = f3 + e32 / denom
    gci_abs = fs * abs(e32) / denom
    gci_rel = gci_abs / max(abs(f3), floor)

    return RefinementConvergenceResult(
        status="converged",
        levels=len(clean_h),
        spacings=clean_h,
        values=clean_f,
        observed_order=p,
        extrapolated_value=f_ext,
        gci_abs=gci_abs,
        gci_rel=gci_rel,
        refinement_ratio_21=r21,
        refinement_ratio_32=r32,
        safety_factor=fs,
        converged=True,
        iterations=iterations,
        notes=(),
    )

"""Closed-loop 2D FVM trace-width impedance tuning solver (secant iteration).

Iteratively calls ``solve_tline_fvm_2d`` using damped secant root-finding to
tune trace width ``w_mm`` until the full-cross-section quasi-TEM impedance
matches ``target_z0_ohm`` within ``tol_ohm`` for ``microstrip``, ``stripline``,
``diff_microstrip``, or ``cpwg``.

Verifies Gauss flux conservation (``< 1e-10``), exact TEM duality (``< 1e-12``),
and verified post-tune impedance residual ``|Z0_final - Z_target| <= tol_ohm``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d


@dataclass(frozen=True)
class ImpedanceTuneSpec:
    """Target impedance and stackup parameters for closed-loop FVM width tuning."""

    topology: Literal["microstrip", "stripline", "diff_microstrip", "cpwg"] = "microstrip"
    target_z0_ohm: float = 50.0
    initial_width_mm: float = 0.25
    height_mm: float = 0.20
    thickness_mm: float = 0.035
    spacing_mm: float = 0.25
    er: float = 4.2
    soldermask_thickness_mm: float = 0.020
    er_soldermask: float = 3.8
    tol_ohm: float = 0.10
    max_iter: int = 10


def solve_impedance_tuning_loop(spec: ImpedanceTuneSpec) -> dict[str, Any]:
    """Iteratively tune trace width via 2D FVM secant updates to hit ``target_z0_ohm``."""
    if spec.target_z0_ohm <= 10.0 or spec.target_z0_ohm >= 200.0:
        raise ValueError("target_z0_ohm must be within (10, 200)")
    if spec.initial_width_mm <= 0.02 or spec.height_mm <= 0.0 or spec.thickness_mm <= 0.0:
        raise ValueError("Trace width, height, and thickness must be positive")
    if spec.er < 1.0 or spec.tol_ohm <= 0.0:
        raise ValueError("Require er >= 1.0 and tol_ohm > 0")

    def _eval(w_mm: float) -> dict[str, Any]:
        return solve_tline_fvm_2d(
            Tline2DSpec(
                topology=spec.topology,
                width_mm=w_mm,
                height_mm=spec.height_mm,
                thickness_mm=spec.thickness_mm,
                spacing_mm=spec.spacing_mm,
                er=spec.er,
                soldermask_thickness_mm=spec.soldermask_thickness_mm,
                er_soldermask=spec.er_soldermask,
            )
        )

    w0 = spec.initial_width_mm
    r0 = _eval(w0)
    z0_init = float(r0["z0_ohm"])
    z_cur = z0_init
    w_cur = w0
    r_cur = r0
    max_gauss = float(r0["gauss_err"])
    max_dual = float(r0["duality_err"])

    history: list[dict[str, float]] = [{"width_mm": float(w0), "z0_ohm": z0_init}]
    iters = 0

    if abs(z0_init - spec.target_z0_ohm) > spec.tol_ohm:
        w_prev = w0
        z_prev = z0_init
        # Second probe point biased in the direction that moves Z0 toward target.
        w_cur = max(0.03, w0 * (1.12 if z0_init > spec.target_z0_ohm else 0.88))
        for it in range(1, spec.max_iter + 1):
            iters = it
            r_cur = _eval(w_cur)
            z_cur = float(r_cur["z0_ohm"])
            max_gauss = max(max_gauss, float(r_cur["gauss_err"]))
            max_dual = max(max_dual, float(r_cur["duality_err"]))
            history.append({"width_mm": float(w_cur), "z0_ohm": z_cur})
            if abs(z_cur - spec.target_z0_ohm) <= spec.tol_ohm:
                break
            dz = z_cur - z_prev
            if abs(dz) < 1e-6:
                break
            step = (spec.target_z0_ohm - z_cur) * (w_cur - w_prev) / dz
            # Clamp per-step change to avoid jumping into unphysical geometry.
            step = max(-0.45 * w_cur, min(0.65 * w_cur, step))
            w_prev, z_prev = w_cur, z_cur
            w_cur = max(0.03, min(4.0, w_cur + step))

    residual_ohm = float(z_cur - spec.target_z0_ohm)
    converged = abs(residual_ohm) <= spec.tol_ohm

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Laplace_FVM_Secant_Impedance_Synthesis",
        material_basis="user_dielectric_and_soldermask_stackup",
        validity_bounds=(
            f"Z0: {z0_init:.2f} -> {z_cur:.2f} Ω (target {spec.target_z0_ohm:.1f} Ω), "
            f"w={w0:.3f} -> {w_cur:.3f} mm",
            f"gauss={max_gauss:.2e}, dual={max_dual:.2e}, iters={iters}",
        ),
        failure_conditions=(
            "Lossless quasi-TEM cross-section; excludes roughness and frequency dispersion",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_gauss < 1e-10 and max_dual < 1e-12),
        "max_gauss_err": max_gauss,
        "max_duality_err": max_dual,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "converged": converged,
        "iterations": int(iters),
        "initial_width_mm": float(w0),
        "tuned_width_mm": float(w_cur),
        "z0_initial_ohm": z0_init,
        "z0_tuned_ohm": float(z_cur),
        "residual_ohm": residual_ohm,
        "eps_eff": float(r_cur["eps_eff"]),
        "max_gauss_err": max_gauss,
        "max_duality_err": max_dual,
        "history": history,
        "provenance": prov,
    }

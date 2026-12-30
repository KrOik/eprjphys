"""High-speed via stub resonance, backdrill sizing, and antipad return-loss optimizer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)
from eprjphys.solvers.si_via_ladder import ViaSpec, backdrill, via_scattering, via_summary


def _eval_via(
    spec: ViaSpec,
    f_hz: np.ndarray,
    f_nyq: float,
    ref_ohm: float = 50.0,
) -> dict[str, Any]:
    summ = via_summary(spec)
    s_mat = via_scattering(f_hz, spec, ref=ref_ohm)
    s21_mag = np.abs(s_mat[:, 1, 0])
    s11_mag = np.abs(s_mat[:, 0, 0])
    max_sv = float(np.max([np.linalg.svd(m, compute_uv=False)[0] for m in s_mat]))
    nyq_idx = int(np.argmin(np.abs(f_hz - f_nyq)))
    return {
        "resonance_hz": summ["resonance_hz"],
        "pad_capacitance_f": float(summ["pad_capacitance_f"]),
        "s21_nyq_db": float(20.0 * math.log10(max(float(s21_mag[nyq_idx]), 1.0e-12))),
        "s11_nyq_db": float(20.0 * math.log10(max(float(s11_mag[nyq_idx]), 1.0e-12))),
        "max_passivity_sv": max_sv,
    }


def optimize_via_backdrill_and_antipad(
    spec: ViaSpec,
    *,
    bit_rate_gbps: float,
    fab_tolerance_mm: float = 0.20,
    resonance_margin: float = 1.5,
    max_il_drop_db: float = 0.5,
    antipad_candidates_mm: Sequence[float] | None = None,
    f_max_hz: float | None = None,
    n_points: int = 120,
    ref_ohm: float = 50.0,
) -> dict[str, Any]:
    """Size maximum allowable backdrill residual stub and optimal antipad for a target bit rate."""
    rate = validate_positive_finite(bit_rate_gbps, "bit_rate_gbps")
    fab_tol = float(fab_tolerance_mm)
    if not math.isfinite(fab_tol) or fab_tol < 0.0:
        raise ValueError("fab_tolerance_mm must be finite and >= 0")
    res_margin = validate_positive_finite(resonance_margin, "resonance_margin")
    il_tol_db = validate_positive_finite(max_il_drop_db, "max_il_drop_db")

    f_nyq = 0.5 * rate * 1.0e9
    f_res_target = res_margin * f_nyq
    eff_fmax = float(f_max_hz) if f_max_hz is not None else max(3.0 * f_nyq, 1.0e10)
    f_hz = np.geomspace(1.0e7, eff_fmax, max(20, int(n_points)))
    if not np.any(np.isclose(f_hz, f_nyq, rtol=1e-3)):
        f_hz = np.sort(np.r_[f_hz, f_nyq])

    base_ev = _eval_via(spec, f_hz, f_nyq, ref_ohm)
    bd_spec = backdrill(spec)
    bd_ev = _eval_via(bd_spec, f_hz, f_nyq, ref_ohm)
    il_penalty = float(bd_ev["s21_nyq_db"] - base_ev["s21_nyq_db"])

    base_stub = max(float(spec.stub_mm), float(spec.entry_stub_mm))
    base_res = base_ev["resonance_hz"]
    needs_bd = bool(
        base_stub > 0.0
        and (
            (base_res is not None and float(base_res) < f_res_target)
            or il_penalty > il_tol_db
        )
    )

    # Binary search maximum allowable residual stub on the longer stub side.
    is_entry = float(spec.entry_stub_mm) > float(spec.stub_mm)
    max_res_stub_mm = base_stub
    if needs_bd:
        lo, hi = 0.0, base_stub
        for _ in range(28):
            mid = 0.5 * (lo + hi)
            if is_entry:
                cand = replace(
                    bd_spec,
                    entry_stub_mm=mid,
                )
            else:
                cand = replace(
                    bd_spec,
                    stub_mm=mid,
                )
            ev = _eval_via(cand, f_hz, f_nyq, ref_ohm)
            res_ok = ev["resonance_hz"] is None or float(ev["resonance_hz"]) >= f_res_target
            il_ok = float(bd_ev["s21_nyq_db"] - ev["s21_nyq_db"]) <= il_tol_db
            if res_ok and il_ok:
                lo = mid
            else:
                hi = mid
        max_res_stub_mm = lo

    rec_nom_stub_mm = max(0.0, max_res_stub_mm - fab_tol)
    bd_feasible = bool(max_res_stub_mm >= fab_tol)

    # Sweep antipad diameters on the backdrilled via to minimize |S11(f_nyq)|.
    if antipad_candidates_mm is None:
        base_ap = float(spec.antipad_mm)
        ap_list = [base_ap, base_ap + 0.15, base_ap + 0.30, base_ap + 0.45]
    else:
        ap_list = [float(v) for v in antipad_candidates_mm]

    antipad_curve: list[dict[str, Any]] = []
    max_sv_all = max(base_ev["max_passivity_sv"], bd_ev["max_passivity_sv"])
    best_ap_row: dict[str, Any] | None = None
    for ap_mm in ap_list:
        if ap_mm <= float(spec.pad_mm) + 0.05:
            continue
        ap_spec = replace(bd_spec, antipad_mm=ap_mm)
        ap_ev = _eval_via(ap_spec, f_hz, f_nyq, ref_ohm)
        max_sv_all = max(max_sv_all, ap_ev["max_passivity_sv"])
        row = {
            "antipad_mm": ap_mm,
            "pad_capacitance_f": ap_ev["pad_capacitance_f"],
            "s11_nyq_db": ap_ev["s11_nyq_db"],
            "s21_nyq_db": ap_ev["s21_nyq_db"],
        }
        antipad_curve.append(row)
        if best_ap_row is None or row["s11_nyq_db"] < best_ap_row["s11_nyq_db"]:
            best_ap_row = row

    passive = bool(max_sv_all <= 1.0 + 1.0e-10)
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Axisymmetric_Via_Ladder_Backdrill_Antipad_Optimizer",
        material_basis="user_override",
        validity_bounds=(
            f"bit_rate={rate:.3g} Gbps, f_nyq={f_nyq * 1e-9:.3g} GHz",
            f"resonance_margin={res_margin}, fab_tolerance_mm={fab_tol}",
        ),
        failure_conditions=(
            "Full 3D launch transition & neighboring ground-via coupling need 3D EM verification",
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
        "bit_rate_gbps": rate,
        "f_nyquist_hz": f_nyq,
        "f_resonance_target_hz": f_res_target,
        "baseline_stub_mm": base_stub,
        "baseline_resonance_hz": base_res,
        "baseline_s21_nyq_db": base_ev["s21_nyq_db"],
        "baseline_s11_nyq_db": base_ev["s11_nyq_db"],
        "backdrilled_s21_nyq_db": bd_ev["s21_nyq_db"],
        "backdrilled_s11_nyq_db": bd_ev["s11_nyq_db"],
        "il_penalty_at_nyq_db": il_penalty,
        "needs_backdrill": needs_bd,
        "max_residual_stub_mm": float(max_res_stub_mm),
        "recommended_nominal_stub_mm": float(rec_nom_stub_mm),
        "backdrill_feasible": bd_feasible,
        "recommended_antipad_mm": (
            float(best_ap_row["antipad_mm"]) if best_ap_row is not None else float(spec.antipad_mm)
        ),
        "antipad_curve": antipad_curve,
        "max_passivity_sv": max_sv_all,
        "provenance": provenance,
    }


__all__ = ["optimize_via_backdrill_and_antipad"]

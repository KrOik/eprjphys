"""Electro-thermal switching/conduction loss estimator for synchronous DC-DC stages.

Computes high-side/low-side MOSFET conduction, switching overlap, C_oss, gate-drive,
dead-time body-diode, reverse-recovery, and inductor DCR/AC-ripple losses with
self-consistent junction-temperature fixed-point coupling (detecting thermal runaway)
and switching-frequency efficiency optimization.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

ALPHA_CU_PER_K = 0.00393


@dataclass(frozen=True, slots=True)
class MosfetSpec:
    """Power MOSFET electrical and thermal parameters."""

    name: str
    rds_on_25c_ohm: float
    qg_c: float = 15.0e-9
    c_oss_f: float = 200.0e-12
    q_rr_c: float = 0.0
    v_body_diode_v: float = 0.7
    t_rise_s: float = 10.0e-9
    t_fall_s: float = 10.0e-9
    temp_coeff_per_k: float = 0.0040
    r_th_ja_k_w: float = 40.0
    tj_max_c: float = 150.0

    def __post_init__(self) -> None:
        validate_positive_finite(self.rds_on_25c_ohm, f"{self.name}.rds_on_25c_ohm")
        validate_positive_finite(self.r_th_ja_k_w, f"{self.name}.r_th_ja_k_w")
        for attr in ("qg_c", "c_oss_f", "q_rr_c", "v_body_diode_v", "t_rise_s", "t_fall_s"):
            v = float(getattr(self, attr))
            if not (math.isfinite(v) and v >= 0.0):
                raise ValueError(f"{self.name}.{attr} must be finite and >= 0")
        if not (math.isfinite(self.temp_coeff_per_k) and self.temp_coeff_per_k >= 0.0):
            raise ValueError(f"{self.name}.temp_coeff_per_k must be finite and >= 0")

    def rds_on_at_temp(self, temp_c: float) -> float:
        return float(self.rds_on_25c_ohm * max(0.1, 1.0 + self.temp_coeff_per_k * (temp_c - 25.0)))


@dataclass(frozen=True, slots=True)
class SyncBuckSpec:
    """Synchronous buck converter stage specification."""

    v_in_v: float
    v_out_v: float
    i_out_a: float
    f_sw_hz: float
    inductance_h: float
    dcr_25c_ohm: float = 0.015
    v_gs_v: float = 5.0
    t_dead_s: float = 20.0e-9
    ambient_c: float = 25.0
    l_r_th_ja_k_w: float = 35.0
    l_temp_max_c: float = 125.0
    core_loss_w: float = 0.0

    def __post_init__(self) -> None:
        validate_positive_finite(self.v_in_v, "v_in_v")
        validate_positive_finite(self.v_out_v, "v_out_v")
        validate_positive_finite(self.i_out_a, "i_out_a")
        validate_positive_finite(self.f_sw_hz, "f_sw_hz")
        validate_positive_finite(self.inductance_h, "inductance_h")
        validate_positive_finite(self.l_r_th_ja_k_w, "l_r_th_ja_k_w")
        if self.v_out_v >= self.v_in_v:
            raise ValueError("Synchronous buck requires v_out_v < v_in_v")
        for attr in ("dcr_25c_ohm", "v_gs_v", "t_dead_s", "core_loss_w"):
            v = float(getattr(self, attr))
            if not (math.isfinite(v) and v >= 0.0):
                raise ValueError(f"{attr} must be finite and >= 0")


def evaluate_sync_buck_losses(
    stage: SyncBuckSpec,
    hs_fet: MosfetSpec,
    ls_fet: MosfetSpec | None = None,
    *,
    max_iter: int = 80,
    tol_k: float = 1.0e-4,
) -> dict[str, Any]:
    """Solve coupled electro-thermal losses and junction temperatures for a sync buck stage."""
    ls = ls_fet if ls_fet is not None else hs_fet
    duty = stage.v_out_v / stage.v_in_v
    p_out = stage.v_out_v * stage.i_out_a
    di_l = (stage.v_in_v - stage.v_out_v) * duty / (stage.inductance_h * stage.f_sw_hz)
    i_l_rms_sq = stage.i_out_a * stage.i_out_a + (di_l * di_l) / 12.0
    i_hs_rms_sq = duty * i_l_rms_sq
    i_ls_rms_sq = (1.0 - duty) * i_l_rms_sq

    # Temperature-independent switching & gate terms.
    p_sw_hs = (
        0.5 * stage.v_in_v * stage.i_out_a * (hs_fet.t_rise_s + hs_fet.t_fall_s) * stage.f_sw_hz
    )
    p_oss_hs = 0.5 * hs_fet.c_oss_f * stage.v_in_v * stage.v_in_v * stage.f_sw_hz
    p_oss_ls = 0.5 * ls.c_oss_f * stage.v_in_v * stage.v_in_v * stage.f_sw_hz
    p_g_hs = hs_fet.qg_c * stage.v_gs_v * stage.f_sw_hz
    p_g_ls = ls.qg_c * stage.v_gs_v * stage.f_sw_hz
    p_dt_ls = 2.0 * ls.v_body_diode_v * stage.i_out_a * stage.t_dead_s * stage.f_sw_hz
    p_rr_ls = ls.q_rr_c * stage.v_in_v * stage.f_sw_hz

    tj_hs = stage.ambient_c
    tj_ls = stage.ambient_c
    t_ind = stage.ambient_c
    converged = False
    thermal_runaway = False
    iters = 0

    p_cond_hs = p_cond_ls = p_ind_cu = 0.0
    for it in range(1, max(1, int(max_iter)) + 1):
        iters = it
        r_hs = hs_fet.rds_on_at_temp(tj_hs)
        r_ls = ls.rds_on_at_temp(tj_ls)
        r_ind = stage.dcr_25c_ohm * max(0.1, 1.0 + ALPHA_CU_PER_K * (t_ind - 25.0))

        p_cond_hs = i_hs_rms_sq * r_hs
        p_cond_ls = i_ls_rms_sq * r_ls
        p_ind_cu = i_l_rms_sq * r_ind

        p_hs_tot = p_cond_hs + p_sw_hs + p_oss_hs + p_g_hs
        p_ls_tot = p_cond_ls + p_oss_ls + p_g_ls + p_dt_ls + p_rr_ls
        p_ind_tot = p_ind_cu + stage.core_loss_w

        next_hs = stage.ambient_c + p_hs_tot * hs_fet.r_th_ja_k_w
        next_ls = stage.ambient_c + p_ls_tot * ls.r_th_ja_k_w
        next_ind = stage.ambient_c + p_ind_tot * stage.l_r_th_ja_k_w

        # Closed-form check for runaway (> 600 C) or non-finite growth.
        if (
            not (math.isfinite(next_hs) and math.isfinite(next_ls) and math.isfinite(next_ind))
            or max(next_hs, next_ls, next_ind) > 600.0
        ):
            thermal_runaway = True
            tj_hs, tj_ls, t_ind = next_hs, next_ls, next_ind
            break

        delta = max(abs(next_hs - tj_hs), abs(next_ls - tj_ls), abs(next_ind - t_ind))
        tj_hs, tj_ls, t_ind = next_hs, next_ls, next_ind
        if delta < tol_k:
            converged = True
            break

    # Detect positive-feedback linear denominator violation for HS/LS/L.
    denom_hs = (
        1.0 - i_hs_rms_sq * hs_fet.rds_on_25c_ohm * hs_fet.temp_coeff_per_k * hs_fet.r_th_ja_k_w
    )
    denom_ls = 1.0 - i_ls_rms_sq * ls.rds_on_25c_ohm * ls.temp_coeff_per_k * ls.r_th_ja_k_w
    denom_l = 1.0 - i_l_rms_sq * stage.dcr_25c_ohm * ALPHA_CU_PER_K * stage.l_r_th_ja_k_w
    if denom_hs <= 0.0 or denom_ls <= 0.0 or denom_l <= 0.0:
        thermal_runaway = True
        converged = False

    p_hs_total = p_cond_hs + p_sw_hs + p_oss_hs + p_g_hs
    p_ls_total = p_cond_ls + p_oss_ls + p_g_ls + p_dt_ls + p_rr_ls
    p_ind_total = p_ind_cu + stage.core_loss_w
    p_total_loss = p_hs_total + p_ls_total + p_ind_total
    efficiency = p_out / (p_out + p_total_loss) if (p_out + p_total_loss) > 0.0 else 0.0

    over_temp = (
        thermal_runaway
        or tj_hs > hs_fet.tj_max_c
        or tj_ls > ls.tj_max_c
        or t_ind > stage.l_temp_max_c
    )

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "converged": bool(converged),
        "thermal_runaway": bool(thermal_runaway),
        "iterations": iters,
        "duty_cycle": float(duty),
        "inductor_ripple_a": float(di_l),
        "ripple_ratio_pct": float(di_l / stage.i_out_a * 100.0),
        "p_out_w": float(p_out),
        "p_total_loss_w": float(p_total_loss),
        "efficiency_pct": float(efficiency * 100.0),
        "hs_fet": {
            "name": hs_fet.name,
            "p_cond_w": float(p_cond_hs),
            "p_sw_w": float(p_sw_hs),
            "p_oss_w": float(p_oss_hs),
            "p_gate_w": float(p_g_hs),
            "p_total_w": float(p_hs_total),
            "tj_c": float(tj_hs),
            "tj_max_c": hs_fet.tj_max_c,
            "over_temp": bool(tj_hs > hs_fet.tj_max_c),
        },
        "ls_fet": {
            "name": ls.name,
            "p_cond_w": float(p_cond_ls),
            "p_oss_w": float(p_oss_ls),
            "p_gate_w": float(p_g_ls),
            "p_deadtime_w": float(p_dt_ls),
            "p_rr_w": float(p_rr_ls),
            "p_total_w": float(p_ls_total),
            "tj_c": float(tj_ls),
            "tj_max_c": ls.tj_max_c,
            "over_temp": bool(tj_ls > ls.tj_max_c),
        },
        "inductor": {
            "p_cu_w": float(p_ind_cu),
            "p_core_w": float(stage.core_loss_w),
            "p_total_w": float(p_ind_total),
            "temp_c": float(t_ind),
            "temp_max_c": stage.l_temp_max_c,
            "over_temp": bool(t_ind > stage.l_temp_max_c),
        },
        "passed": bool(converged and not over_temp),
        "provenance": PhysicsProvenance(
            model_basis="analytical",
            governing_equation=(
                "Synchronous_Buck_Piecewise_Loss_Model_with_ElectroThermal_Fixed_Point"
            ),
            material_basis="user_override",
            validity_bounds=(
                f"D={duty:.3f}, f_sw={stage.f_sw_hz / 1e3:.1f} kHz, CCM assumed",
                "Core loss defaults to 0 unless explicitly supplied via core_loss_w",
            ),
            failure_conditions=(
                "Discontinuous conduction mode (DCM) at light loads",
                "Unmodeled parasitic ringing, PCB copper spreading, or nonlinear Qg/Coss curves",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


def sweep_switching_frequency(
    stage: SyncBuckSpec,
    hs_fet: MosfetSpec,
    ls_fet: MosfetSpec | None = None,
    *,
    f_sw_candidates_hz: Sequence[float] = (
        100.0e3, 200.0e3, 300.0e3, 500.0e3, 750.0e3, 1.0e6, 1.5e6, 2.0e6
    ),
) -> dict[str, Any]:
    """Sweep switching frequency to locate peak converter efficiency and safe thermal band."""
    if not f_sw_candidates_hz:
        raise ValueError("f_sw_candidates_hz must be non-empty")
    rows: list[dict[str, Any]] = []
    best_row: dict[str, Any] | None = None
    for f_hz in f_sw_candidates_hz:
        cand_stage = SyncBuckSpec(
            v_in_v=stage.v_in_v,
            v_out_v=stage.v_out_v,
            i_out_a=stage.i_out_a,
            f_sw_hz=float(f_hz),
            inductance_h=stage.inductance_h,
            dcr_25c_ohm=stage.dcr_25c_ohm,
            v_gs_v=stage.v_gs_v,
            t_dead_s=stage.t_dead_s,
            ambient_c=stage.ambient_c,
            l_r_th_ja_k_w=stage.l_r_th_ja_k_w,
            l_temp_max_c=stage.l_temp_max_c,
            core_loss_w=stage.core_loss_w,
        )
        res = evaluate_sync_buck_losses(cand_stage, hs_fet, ls_fet)
        row = {
            "f_sw_hz": float(f_hz),
            "efficiency_pct": res["efficiency_pct"],
            "p_total_loss_w": res["p_total_loss_w"],
            "ripple_ratio_pct": res["ripple_ratio_pct"],
            "tj_hs_c": res["hs_fet"]["tj_c"],
            "tj_ls_c": res["ls_fet"]["tj_c"],
            "t_ind_c": res["inductor"]["temp_c"],
            "passed": res["passed"],
        }
        rows.append(row)
        if best_row is None or (
            row["passed"] and not best_row["passed"]
        ) or (
            row["passed"] == best_row["passed"]
            and row["efficiency_pct"] > best_row["efficiency_pct"]
        ):
            best_row = row
    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "optimal": best_row,
        "sweep": rows,
    }


__all__ = [
    "MosfetSpec",
    "SyncBuckSpec",
    "evaluate_sync_buck_losses",
    "sweep_switching_frequency",
]

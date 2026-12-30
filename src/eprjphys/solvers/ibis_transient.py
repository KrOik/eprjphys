"""Time-domain nonlinear IBIS 7.2 switching and transmission-line reflection solver.

Solves the coupled nonlinear driver die (K_u(t)*[Pullup] + K_d(t)*[Pulldown] + clamps + C_comp),
package parasitics (R_pkg, L_pkg, C_pkg), series termination, transmission line (lossless Bergeron
method of characteristics or distributed lossy RLGC implicit-trapezoidal ladder), and nonlinear
receiver clamps using damped Newton-Raphson at every time step.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.optimize import nnls

from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.solvers.ibis_parser import (
    VALID_CORNERS,
    CornerName,
    IbisDocument,
    IbisModelSpec,
    WaveformTable,
)
from eprjphys.solvers.ibis_static import (
    _eval_model_tables,
    _extract_lane_dc_metrics,
    _resolve_doc_or_model,
    _resolve_model_arg,
    _resolve_package_rlc,
    _validate_real_nonneg,
    solve_ibis_dc_operating_point,
)
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    evaluate_refinement_series,
)
from eprjphys.solvers.si_line_rlgc import RHO as _SI_RHO
from eprjphys.solvers.si_line_rlgc import LineSpec, series_shunt
from eprjphys.solvers.si_route import Lane, build_lane

EdgeKind = Literal["rising", "falling"]
LineModelKind = Literal["bergeron", "rlgc", "lossy_causal"]
VictimModeKind = Literal["quiet_low", "quiet_high", "differential"]
ExtractionMode = Literal["dual_waveform", "single_waveform", "ramp_fallback"]


def synthesize_foster_skin_network(
    line_spec: LineSpec,
    *,
    n_branches: int = 6,
    f_min_hz: float = 1.0e5,
    f_max_hz: float = 5.0e9,
    n_freq: int = 40,
    f_knee_hz: float = 5.0e8,
) -> dict[str, Any]:
    """Fit a provably passive parallel-RL Foster skin-effect ladder via NNLS.

    Samples ``si_line_rlgc.series_shunt(f, line_spec)`` and fits the excess
    frequency-dependent resistance ``R_ac(f) - R_dc`` using non-negative least
    squares against ``sum_k R_k * (w/w_k)^2 / (1 + (w/w_k)^2)`` so every
    ``R_k >= 0`` and ``L_k = R_k / w_k >= 0`` (guaranteed passive).
    """
    if n_branches < 1 or n_branches > 12:
        raise ValueError("n_branches must be in 1..12")
    freqs = np.logspace(math.log10(f_min_hz), math.log10(f_max_hz), n_freq)
    omega = 2.0 * math.pi * freqs
    z_per_m, y_per_m = series_shunt(freqs, line_spec)
    r0_per_m = _SI_RHO * 1.0e6 / (line_spec.width_mm * line_spec.t_mm)
    r_excess = np.maximum(np.asarray(z_per_m.real, dtype=float) - r0_per_m, 0.0)

    corner_freqs = np.logspace(math.log10(5.0e5), math.log10(5.0e9), n_branches)
    omega_k = 2.0 * math.pi * corner_freqs
    ratio_sq = (omega[:, None] / omega_k[None, :]) ** 2
    design = ratio_sq / (1.0 + ratio_sq)
    r_per_m, _ = nnls(design, r_excess)
    r_fit = design @ r_per_m
    fit_rel_err = float(
        np.linalg.norm(r_fit - r_excess) / max(float(np.linalg.norm(r_excess)), 1.0e-12)
    )

    length_m = line_spec.length_mm * 1.0e-3
    r_branches = r_per_m * length_m
    l_branches = np.where(r_per_m > 0.0, r_branches / omega_k, 0.0)
    _, y_knee = series_shunt(np.array([float(f_knee_hz)]), line_spec)
    g_diel_eff = max(0.0, float(np.real(y_knee[0])) * length_m)

    return {
        "r_dc_total_ohm": float(r0_per_m * length_m),
        "r_branches_ohm": r_branches.tolist(),
        "l_branches_h": l_branches.tolist(),
        "corner_freqs_hz": corner_freqs.tolist(),
        "g_diel_eff_s": float(g_diel_eff),
        "fit_rel_err": fit_rel_err,
        "passive": bool(np.all(r_branches >= 0.0) and np.all(l_branches >= 0.0)),
    }


@dataclass(frozen=True, slots=True)
class SwitchingWeights:
    """Time-domain pull-up/pull-down turn-on weights K_u(t), K_d(t) in [0, 1]."""

    times_s: np.ndarray
    k_pullup: np.ndarray
    k_pulldown: np.ndarray
    edge: EdgeKind
    corner: CornerName
    extraction_mode: ExtractionMode
    fixture_reproduction_max_err_v: float
    warnings: tuple[str, ...] = ()

    def evaluate(self, t_s: float) -> tuple[float, float]:
        """Linearly interpolate (K_u(t), K_d(t)) with steady endpoint clamping."""
        ts = self.times_s
        if t_s <= float(ts[0]):
            return float(self.k_pullup[0]), float(self.k_pulldown[0])
        if t_s >= float(ts[-1]):
            return float(self.k_pullup[-1]), float(self.k_pulldown[-1])
        return (
            float(np.interp(t_s, ts, self.k_pullup)),
            float(np.interp(t_s, ts, self.k_pulldown)),
        )


def _solve_fixture_node_voltage(
    driver: IbisModelSpec,
    corner: CornerName,
    *,
    k_u: float,
    k_d: float,
    r_fixture: float,
    v_fixture: float,
    c_comp: float,
    dv_dt: float,
    v_guess: float,
) -> float:
    """Solve K_u*I_pu(V) + K_d*I_pd(V) + I_clamps(V) + C_comp*dv_dt + (V-V_f)/R_f = 0."""
    v = float(v_guess)
    g_fix = 1.0 / r_fixture
    for _ in range(40):
        i_pu, g_pu, _ = (
            _eval_model_tables(driver, ("[Pullup]",), corner, v)
            if (driver.pullup is not None and k_u != 0.0)
            else (0.0, 0.0, {})
        )
        i_pd, g_pd, _ = (
            _eval_model_tables(driver, ("[Pulldown]",), corner, v)
            if (driver.pulldown is not None and k_d != 0.0)
            else (0.0, 0.0, {})
        )
        i_cl, g_cl, _ = _eval_model_tables(
            driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v
        )
        res = k_u * i_pu + k_d * i_pd + i_cl + c_comp * dv_dt + (v - v_fixture) * g_fix
        if abs(res) <= 1e-13:
            return v
        jac = max(k_u * g_pu + k_d * g_pd + g_cl + g_fix, 1e-12)
        step = max(min(res / jac, 2.0), -2.0)
        v -= step
        if abs(step) <= 1e-13:
            return v
    return v


def _simulate_fixture_forward(
    driver: IbisModelSpec,
    corner: CornerName,
    times_s: np.ndarray,
    k_u: np.ndarray,
    k_d: np.ndarray,
    r_fixture: float,
    v_fixture: float,
    c_comp: float,
    v_init: float,
) -> np.ndarray:
    """Forward-simulate V(t) into a resistive test fixture using implicit trapezoidal rule."""
    n = len(times_s)
    v_out = np.empty(n, dtype=float)
    v_out[0] = float(v_init)
    g_fix = 1.0 / r_fixture
    for idx in range(1, n):
        dt = float(times_s[idx] - times_s[idx - 1])
        if dt <= 0.0:
            v_out[idx] = v_out[idx - 1]
            continue
        v_prev = v_out[idx - 1]
        ku_p, kd_p = float(k_u[idx - 1]), float(k_d[idx - 1])
        ku_c, kd_c = float(k_u[idx]), float(k_d[idx])
        i_pu_p, _, _ = (
            _eval_model_tables(driver, ("[Pullup]",), corner, v_prev)
            if (driver.pullup is not None and ku_p != 0.0)
            else (0.0, 0.0, {})
        )
        i_pd_p, _, _ = (
            _eval_model_tables(driver, ("[Pulldown]",), corner, v_prev)
            if (driver.pulldown is not None and kd_p != 0.0)
            else (0.0, 0.0, {})
        )
        i_cl_p, _, _ = _eval_model_tables(
            driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v_prev
        )
        i_tot_p = ku_p * i_pu_p + kd_p * i_pd_p + i_cl_p + (v_prev - v_fixture) * g_fix
        g_c = 2.0 * c_comp / dt
        v_cur = v_prev
        for _ in range(40):
            i_pu, g_pu, _ = (
                _eval_model_tables(driver, ("[Pullup]",), corner, v_cur)
                if (driver.pullup is not None and ku_c != 0.0)
                else (0.0, 0.0, {})
            )
            i_pd, g_pd, _ = (
                _eval_model_tables(driver, ("[Pulldown]",), corner, v_cur)
                if (driver.pulldown is not None and kd_c != 0.0)
                else (0.0, 0.0, {})
            )
            i_cl, g_cl, _ = _eval_model_tables(
                driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v_cur
            )
            i_tot_c = ku_c * i_pu + kd_c * i_pd + i_cl + (v_cur - v_fixture) * g_fix
            res = g_c * (v_cur - v_prev) + i_tot_c + i_tot_p
            if abs(res) <= 1e-13:
                break
            jac = max(g_c + ku_c * g_pu + kd_c * g_pd + g_cl + g_fix, 1e-12)
            step = max(min(res / jac, 2.0), -2.0)
            v_cur -= step
            if abs(step) <= 1e-13:
                break
        v_out[idx] = v_cur
    return v_out


def _select_distinct_waveforms(
    waveforms: Sequence[WaveformTable], corner: CornerName
) -> list[WaveformTable]:
    if len(waveforms) <= 1:
        return list(waveforms)
    first = waveforms[0]
    vf0 = first.v_fixture.for_corner(corner)
    rf0 = first.r_fixture_ohm
    best_second: WaveformTable | None = None
    best_score = -1.0
    for wf in waveforms[1:]:
        vf = wf.v_fixture.for_corner(corner)
        rf = wf.r_fixture_ohm
        score = abs(vf - vf0) + 0.05 * abs(rf - rf0)
        if score > best_score:
            best_score = score
            best_second = wf
    if best_second is not None and best_score > 1e-4:
        return [first, best_second]
    return [first]


def _pick_end_weights(
    model_type: str, edge: EdgeKind
) -> tuple[tuple[float, float], tuple[float, float]]:
    if model_type in ("Open_drain", "I/O_open_drain"):
        # No pull-up rail.
        return ((0.0, 1.0), (0.0, 0.0)) if edge == "rising" else ((0.0, 0.0), (0.0, 1.0))
    if model_type in ("Open_source", "I/O_open_source"):
        # No pull-down rail.
        return ((0.0, 0.0), (1.0, 0.0)) if edge == "rising" else ((1.0, 0.0), (0.0, 0.0))
    if edge == "rising":
        return (0.0, 1.0), (1.0, 0.0)
    return (1.0, 0.0), (0.0, 1.0)


def extract_ibis_switching_weights(
    driver: IbisModelSpec,
    edge: EdgeKind,
    corner: CornerName = "typ",
    *,
    n_samples: int = 121,
) -> SwitchingWeights:
    """Extract time-domain (K_u(t), K_d(t)) switching weights from V-T tables or [Ramp]."""
    if edge not in ("rising", "falling"):
        raise ValueError(f"edge must be 'rising' or 'falling', got {edge!r}")
    if corner not in VALID_CORNERS:
        raise ValueError(f"Invalid corner {corner!r}; expected one of {VALID_CORNERS}")
    if n_samples < 17:
        raise ValueError("n_samples must be >= 17")

    raw_wfs = driver.rising_waveforms if edge == "rising" else driver.falling_waveforms
    selected = _select_distinct_waveforms(raw_wfs, corner)
    c_comp = float(driver.effective_c_comp_f(corner) or 0.0)
    (ku_start, kd_start), (ku_end, kd_end) = _pick_end_weights(driver.model_type, edge)
    warnings: list[str] = []

    if len(selected) >= 2 and driver.pullup is not None and driver.pulldown is not None:
        wf1, wf2 = selected[0], selected[1]
        t_start = max(float(wf1.times_s[0]), float(wf2.times_s[0]))
        t_end = min(float(wf1.times_s[-1]), float(wf2.times_s[-1]))
        if t_end <= t_start:
            t_start = min(float(wf1.times_s[0]), float(wf2.times_s[0]))
            t_end = max(float(wf1.times_s[-1]), float(wf2.times_s[-1]))
        ts = np.linspace(t_start, t_end, n_samples)
        v1 = np.interp(ts, np.asarray(wf1.times_s, float), np.asarray(wf1.voltages(corner), float))
        v2 = np.interp(ts, np.asarray(wf2.times_s, float), np.asarray(wf2.voltages(corner), float))
        dv1 = np.gradient(v1, ts, edge_order=1)
        dv2 = np.gradient(v2, ts, edge_order=1)
        rf1, vf1 = float(wf1.r_fixture_ohm), float(wf1.v_fixture.for_corner(corner))
        rf2, vf2 = float(wf2.r_fixture_ohm), float(wf2.v_fixture.for_corner(corner))

        ku = np.empty(n_samples, dtype=float)
        kd = np.empty(n_samples, dtype=float)
        prev_k = np.array([ku_start, kd_start], dtype=float)
        for idx in range(n_samples):
            if idx == 0:
                ku[idx], kd[idx] = ku_start, kd_start
                continue
            if idx == n_samples - 1:
                ku[idx], kd[idx] = ku_end, kd_end
                continue
            i_pu1, _, _ = _eval_model_tables(driver, ("[Pullup]",), corner, float(v1[idx]))
            i_pd1, _, _ = _eval_model_tables(driver, ("[Pulldown]",), corner, float(v1[idx]))
            i_cl1, _, _ = _eval_model_tables(
                driver, ("[POWER Clamp]", "[GND Clamp]"), corner, float(v1[idx])
            )
            b1 = (vf1 - float(v1[idx])) / rf1 - i_cl1 - c_comp * float(dv1[idx])

            i_pu2, _, _ = _eval_model_tables(driver, ("[Pullup]",), corner, float(v2[idx]))
            i_pd2, _, _ = _eval_model_tables(driver, ("[Pulldown]",), corner, float(v2[idx]))
            i_cl2, _, _ = _eval_model_tables(
                driver, ("[POWER Clamp]", "[GND Clamp]"), corner, float(v2[idx])
            )
            b2 = (vf2 - float(v2[idx])) / rf2 - i_cl2 - c_comp * float(dv2[idx])

            mat = np.array([[i_pu1, i_pd1], [i_pu2, i_pd2]], dtype=float)
            rhs = np.array([b1, b2], dtype=float)
            det = mat[0, 0] * mat[1, 1] - mat[0, 1] * mat[1, 0]
            scale = max(float(np.linalg.norm(mat, ord="fro")), 1e-12)
            if abs(det) >= 1e-10 * scale * scale:
                sol = np.linalg.solve(mat, rhs)
            else:
                # Regularize toward previous switching state when rows are nearly collinear.
                lam = 1e-6 * scale * scale
                sol = np.linalg.solve(mat.T @ mat + lam * np.eye(2), mat.T @ rhs + lam * prev_k)
            sol = np.clip(sol, 0.0, 1.0)
            ku[idx], kd[idx] = float(sol[0]), float(sol[1])
            prev_k = sol

        v1_sim = _simulate_fixture_forward(driver, corner, ts, ku, kd, rf1, vf1, c_comp, v1[0])
        v2_sim = _simulate_fixture_forward(driver, corner, ts, ku, kd, rf2, vf2, c_comp, v2[0])
        err1 = float(np.max(np.abs(v1_sim - v1)))
        err2 = float(np.max(np.abs(v2_sim - v2)))
        return SwitchingWeights(
            times_s=ts,
            k_pullup=ku,
            k_pulldown=kd,
            edge=edge,
            corner=corner,
            extraction_mode="dual_waveform",
            fixture_reproduction_max_err_v=max(err1, err2),
            warnings=tuple(warnings),
        )

    if len(selected) >= 1:
        wf = selected[0]
        ts = np.asarray(wf.times_s, dtype=float)
        if ts[0] != 0.0:
            ts = ts - ts[0]
        vs = np.asarray(wf.voltages(corner), dtype=float)
        dvs = np.gradient(vs, ts, edge_order=1)
        rf, vf = float(wf.r_fixture_ohm), float(wf.v_fixture.for_corner(corner))
        ku = np.empty(len(ts), dtype=float)
        kd = np.empty(len(ts), dtype=float)
        is_od = driver.model_type in ("Open_drain", "I/O_open_drain")
        is_os = driver.model_type in ("Open_source", "I/O_open_source")
        for idx in range(len(ts)):
            if idx == 0:
                ku[idx], kd[idx] = ku_start, kd_start
                continue
            if idx == len(ts) - 1:
                ku[idx], kd[idx] = ku_end, kd_end
                continue
            i_pu, _, _ = (
                _eval_model_tables(driver, ("[Pullup]",), corner, float(vs[idx]))
                if driver.pullup is not None and not is_od
                else (0.0, 0.0, {})
            )
            i_pd, _, _ = (
                _eval_model_tables(driver, ("[Pulldown]",), corner, float(vs[idx]))
                if driver.pulldown is not None and not is_os
                else (0.0, 0.0, {})
            )
            i_cl, _, _ = _eval_model_tables(
                driver, ("[POWER Clamp]", "[GND Clamp]"), corner, float(vs[idx])
            )
            b = (vf - float(vs[idx])) / rf - i_cl - c_comp * float(dvs[idx])
            if is_od:
                val = b / i_pd if abs(i_pd) > 1e-12 else kd_end
                ku[idx], kd[idx] = 0.0, float(np.clip(val, 0.0, 1.0))
            elif is_os:
                val = b / i_pu if abs(i_pu) > 1e-12 else ku_end
                ku[idx], kd[idx] = float(np.clip(val, 0.0, 1.0)), 0.0
            else:
                denom = i_pu - i_pd
                if abs(denom) > 1e-12:
                    ku_val = float(np.clip((b - i_pd) / denom, 0.0, 1.0))
                else:
                    ku_val = ku_end
                ku[idx], kd[idx] = ku_val, 1.0 - ku_val
        v_sim = _simulate_fixture_forward(driver, corner, ts, ku, kd, rf, vf, c_comp, vs[0])
        err = float(np.max(np.abs(v_sim - vs)))
        warnings.append("single_waveform_complementary_switching_assumed")
        return SwitchingWeights(
            times_s=ts,
            k_pullup=ku,
            k_pulldown=kd,
            edge=edge,
            corner=corner,
            extraction_mode="single_waveform",
            fixture_reproduction_max_err_v=err,
            warnings=tuple(warnings),
        )

    # [Ramp] fallback: smooth sin^2 transition matching 20%-80% dV/dt.
    if driver.ramp is None:
        raise ValueError(
            f"IBIS model {driver.name!r} lacks [Rising/Falling Waveform] and [Ramp] data"
        )
    dt_20_80 = float(driver.ramp.dt_s(corner, edge))
    if dt_20_80 <= 0.0:
        raise ValueError(f"IBIS [Ramp] dt for {edge} must be > 0")
    # For s(u) = sin^2(pi/2 * u), u_80 - u_20 = 2/pi * (asin(sqrt(0.8)) - asin(sqrt(0.2))) = 0.4097
    t_total = dt_20_80 / 0.409665529398
    ts = np.linspace(0.0, t_total, n_samples)
    u = ts / t_total
    s = np.sin(0.5 * math.pi * u) ** 2
    ku = ku_start + (ku_end - ku_start) * s
    kd = kd_start + (kd_end - kd_start) * s
    warnings.append("ramp_fallback_no_vt_waveform_tables")
    return SwitchingWeights(
        times_s=ts,
        k_pullup=ku,
        k_pulldown=kd,
        edge=edge,
        corner=corner,
        extraction_mode="ramp_fallback",
        fixture_reproduction_max_err_v=0.0,
        warnings=tuple(warnings),
    )


def _compute_waveform_metrics(
    times_s: np.ndarray,
    v_rx: np.ndarray,
    v_init: float,
    v_final: float,
    edge: EdgeKind,
    *,
    z0_ohm: float,
    r_out_ohm: float | None,
    series_r_ohm: float,
) -> dict[str, Any]:
    swing = v_final - v_init
    abs_swing = abs(swing)
    v_max = float(np.max(v_rx))
    v_min = float(np.min(v_rx))

    if abs_swing < 1e-6:
        overshoot_v = 0.0
        undershoot_v = 0.0
        overshoot_pct = 0.0
        undershoot_pct = 0.0
        ringback_v = 0.0
        is_monotonic = True
        t_20_80_ns: float | None = None
        t_10_90_ns: float | None = None
    else:
        if edge == "rising":
            overshoot_v = max(0.0, v_max - max(v_init, v_final))
            undershoot_v = max(0.0, min(v_init, v_final) - v_min)
        else:
            overshoot_v = max(0.0, min(v_init, v_final) - v_min)
            undershoot_v = max(0.0, v_max - max(v_init, v_final))
        overshoot_pct = 100.0 * overshoot_v / abs_swing
        undershoot_pct = 100.0 * undershoot_v / abs_swing

        def _cross_time(frac: float) -> float | None:
            target = v_init + frac * swing
            diff = (v_rx - target) * (1.0 if swing > 0.0 else -1.0)
            hits = np.flatnonzero(diff >= 0.0)
            if hits.size == 0:
                return None
            idx = int(hits[0])
            if idx == 0:
                return float(times_s[0])
            d0, d1 = float(diff[idx - 1]), float(diff[idx])
            if d1 == d0:
                return float(times_s[idx])
            frac_seg = max(0.0, min(1.0, -d0 / (d1 - d0)))
            return float(times_s[idx - 1] + frac_seg * (times_s[idx] - times_s[idx - 1]))

        t10, t20, t80, t90 = (
            _cross_time(0.1),
            _cross_time(0.2),
            _cross_time(0.8),
            _cross_time(0.9),
        )
        t_20_80_ns = (t80 - t20) * 1e9 if (t20 is not None and t80 is not None) else None
        t_10_90_ns = (t90 - t10) * 1e9 if (t10 is not None and t90 is not None) else None

        # Ringback: maximum reversal toward v_init after first crossing 90% of transition.
        if t90 is not None:
            post = v_rx[times_s >= t90]
            if post.size > 1:
                if edge == "rising":
                    peak_idx = int(np.argmax(post))
                    ringback_v = max(0.0, float(v_final - np.min(post[peak_idx:])))
                else:
                    peak_idx = int(np.argmin(post))
                    ringback_v = max(0.0, float(np.max(post[peak_idx:]) - v_final))
            else:
                ringback_v = 0.0
        else:
            ringback_v = 0.0

        # Monotonicity across 15%-85% transition band.
        lo_band = v_init + 0.15 * swing
        hi_band = v_init + 0.85 * swing
        if swing > 0.0:
            in_band = np.diff(v_rx[(v_rx >= lo_band) & (v_rx <= hi_band)])
            is_monotonic = bool(np.all(in_band >= -1e-3 * abs_swing)) if in_band.size else True
        else:
            in_band = np.diff(v_rx[(v_rx <= lo_band) & (v_rx >= hi_band)])
            is_monotonic = bool(np.all(in_band <= 1e-3 * abs_swing)) if in_band.size else True

    max_pct = max(overshoot_pct, undershoot_pct)
    if max_pct > 25.0 or (not is_monotonic and ringback_v > 0.2 * abs_swing):
        risk_level = "fail"
    elif max_pct > 15.0 or not is_monotonic:
        risk_level = "warn"
    else:
        risk_level = "ok"

    recommended_series_r: float | None = None
    if risk_level != "ok" and r_out_ohm is not None and (r_out_ohm < z0_ohm or series_r_ohm == 0.0):
        recommended_series_r = float(max(0.0, z0_ohm - r_out_ohm))

    return {
        "v_steady_initial_v": float(v_init),
        "v_steady_final_v": float(v_final),
        "v_peak_max_v": v_max,
        "v_peak_min_v": v_min,
        "overshoot_v": float(overshoot_v),
        "undershoot_v": float(undershoot_v),
        "overshoot_pct": float(overshoot_pct),
        "undershoot_pct": float(undershoot_pct),
        "transition_20_80_ns": t_20_80_ns,
        "transition_10_90_ns": t_10_90_ns,
        "ringback_v": float(ringback_v),
        "is_monotonic": is_monotonic,
        "risk_level": risk_level,
        "recommended_series_r_ohm": recommended_series_r,
    }


def _interp_history(buf: np.ndarray, idx_float: float) -> float:
    if idx_float <= 0.0:
        return float(buf[0])
    i0 = int(math.floor(idx_float))
    frac = idx_float - i0
    if i0 + 1 >= len(buf) or frac <= 1e-12:
        return float(buf[min(i0, len(buf) - 1)])
    return float(buf[i0] + frac * (buf[i0 + 1] - buf[i0]))


def solve_ibis_transient(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    edge: EdgeKind = "rising",
    corner: CornerName = "typ",
    z0_ohm: float = 50.0,
    delay_s: float = 0.5e-9,
    line_r_dc_ohm: float = 0.0,
    line_g_s: float = 0.0,
    series_r_ohm: float = 0.0,
    load_ohm: float = 1e6,
    load_v: float = 0.0,
    r_pkg_ohm: float = 0.0,
    l_pkg_h: float = 0.0,
    c_pkg_f: float = 0.0,
    c_comp_override_f: float | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    model_name: str | None = None,
    line_model: LineModelKind = "bergeron",
    line_spec: LineSpec | None = None,
    rlgc_sections: int | None = None,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    t_pre_s: float | None = None,
    switching_weights: SwitchingWeights | None = None,
    max_newton_iter: int = 40,
    kcl_tol_a: float = 1e-11,
    _weight_eval: Any = None,
    _init_state_override: Literal["low", "high"] | None = None,
    _raw_output: bool = False,
    _f_knee_override_hz: float | None = None,
) -> dict[str, Any]:
    """Run nonlinear time-domain IBIS switching + transmission-line reflection simulation."""
    if edge not in ("rising", "falling"):
        raise ValueError(f"edge must be 'rising' or 'falling', got {edge!r}")
    if corner not in VALID_CORNERS:
        raise ValueError(f"Invalid corner {corner!r}; expected one of {VALID_CORNERS}")
    if line_model not in ("bergeron", "rlgc", "lossy_causal"):
        raise ValueError(
            f"line_model must be 'bergeron', 'rlgc', or 'lossy_causal', got {line_model!r}"
        )

    z0 = _validate_real_nonneg(z0_ohm, "z0_ohm")
    if z0 <= 0.0:
        raise ValueError("z0_ohm must be > 0")
    t_d = _validate_real_nonneg(delay_s, "delay_s")
    r_line = _validate_real_nonneg(line_r_dc_ohm, "line_r_dc_ohm")
    g_line = _validate_real_nonneg(line_g_s, "line_g_s")
    r_ser_ext = _validate_real_nonneg(series_r_ohm, "series_r_ohm")
    load_r = _validate_real_nonneg(load_ohm, "load_ohm", allow_inf=True)
    if load_r == 0.0:
        raise ValueError("load_ohm must be > 0 (or inf)")
    if not math.isfinite(float(load_v)):
        raise ValueError("load_v must be finite")
    v_load = float(load_v)
    r_pkg = _validate_real_nonneg(r_pkg_ohm, "r_pkg_ohm")
    l_pkg = _validate_real_nonneg(l_pkg_h, "l_pkg_h")
    c_pkg = _validate_real_nonneg(c_pkg_f, "c_pkg_f")

    driver = _resolve_model_arg(driver_model, model_name)
    rx_spec = (
        _resolve_model_arg(receiver_model, receiver_model_name)
        if receiver_model is not None
        else None
    )
    c_comp = (
        _validate_real_nonneg(c_comp_override_f, "c_comp_override_f")
        if c_comp_override_f is not None
        else float(driver.effective_c_comp_f(corner) or 0.0)
    )
    rx_c_comp = float(rx_spec.effective_c_comp_f(corner) or 0.0) if rx_spec is not None else 0.0

    weights = (
        switching_weights
        if switching_weights is not None
        else (
            extract_ibis_switching_weights(driver, edge, corner)
            if _weight_eval is None
            else None
        )
    )
    t_edge = (
        max(float(weights.times_s[-1] - weights.times_s[0]), 1e-12)
        if weights is not None
        else 0.2e-9
    )
    eff_t_pre = (
        _validate_real_nonneg(t_pre_s, "t_pre_s")
        if t_pre_s is not None
        else (0.0 if _weight_eval is not None else min(0.2e-9, max(0.05e-9, 0.2 * t_edge)))
    )
    eff_t_stop = (
        _validate_real_nonneg(t_stop_s, "t_stop_s")
        if t_stop_s is not None
        else eff_t_pre + max(6.0 * t_d, 2.5 * t_edge, 4.0e-9)
    )
    if eff_t_stop <= eff_t_pre:
        raise ValueError("t_stop_s must exceed t_pre_s")

    if dt_s is not None:
        dt = _validate_real_nonneg(dt_s, "dt_s")
        if dt <= 0.0:
            raise ValueError("dt_s must be > 0")
    else:
        dt_edge = t_edge / 25.0
        dt_td = t_d / 16.0 if t_d > 0.0 else dt_edge
        dt = max(1e-13, min(dt_edge, dt_td, 25e-12))

    # Bergeron causal history requires dt <= t_d / 2 when delay is nonzero.
    if line_model == "bergeron" and t_d > 0.0 and dt > 0.5 * t_d:
        dt = 0.5 * t_d

    n_steps = int(math.ceil(eff_t_stop / dt))
    step_cap = 40000 if _raw_output else 20000
    if n_steps > step_cap:
        raise ValueError(
            f"Transient step count {n_steps} exceeds limit {step_cap}; "
            "increase dt_s or reduce t_stop_s"
        )
    times_s = np.arange(n_steps + 1, dtype=float) * dt

    # Synthesize passive Foster RL skin-effect network when requested.
    foster_info: dict[str, Any] | None = None
    if line_model == "lossy_causal":
        if line_spec is None:
            est_len_mm = max(1.0, t_d * 2.99792458e8 / math.sqrt(3.2) * 1.0e3)
            eff_w_mm = 0.2
            eff_t_mm = (
                (_SI_RHO * (est_len_mm * 1.0e-3) / (r_line * eff_w_mm * 1.0e-3)) * 1.0e3
                if r_line > 1.0e-9
                else 0.035
            )
            eff_t_mm = max(0.005, min(0.5, eff_t_mm))
            eff_spec = LineSpec(
                length_mm=est_len_mm,
                z0_ohm=z0,
                eps_eff=3.2,
                width_mm=eff_w_mm,
                t_mm=eff_t_mm,
            )
        else:
            eff_spec = line_spec
        foster_info = synthesize_foster_skin_network(
            eff_spec,
            f_knee_hz=(
                float(_f_knee_override_hz)
                if _f_knee_override_hz is not None
                else max(1.0e7, min(5.0e9, 0.4 / max(t_edge, 1.0e-11)))
            ),
        )
        if r_line == 0.0:
            r_line = float(foster_info["r_dc_total_ohm"])
        if g_line == 0.0:
            g_line = float(foster_info["g_diel_eff_s"])

    # Compute exact initial and final DC operating points.
    dc_r_ser = r_pkg + r_ser_ext + (r_line if line_model in ("rlgc", "lossy_causal") else 0.0)
    dc_op = solve_ibis_dc_operating_point(
        driver,
        corner=corner,
        load_ohm=load_r,
        load_v=v_load,
        series_r_ohm=dc_r_ser,
        receiver_clamp_model=rx_spec,
    )
    init_state = (
        _init_state_override
        if _init_state_override is not None
        else ("low" if edge == "rising" else "high")
    )
    final_state = "high" if init_state == "low" else "low"
    v_pad_init = float(dc_op["states"][init_state]["pad_v"])
    v_rx_init = float(dc_op["states"][init_state]["rx_v"])
    v_rx_final = float(dc_op["states"][final_state]["rx_v"])
    i_dc_init = float(dc_op["states"][init_state]["line_current_a"])
    r_out_final = dc_op["states"][final_state]["r_out_ohm"]

    r_ser = r_pkg + r_ser_ext
    has_ser_branch = (r_ser > 0.0) or (l_pkg > 0.0) or (c_pkg > 0.0)
    g_load = 0.0 if math.isinf(load_r) else 1.0 / load_r
    rx_clamp_keys: tuple[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"], ...] = (
        "[POWER Clamp]",
        "[GND Clamp]",
    )

    # Set up node indices.
    is_ladder = line_model in ("rlgc", "lossy_causal")
    n_seg = 0
    if is_ladder:
        if t_d <= 0.0:
            n_seg = 1
        elif rlgc_sections is not None:
            n_seg = max(1, min(64, int(rlgc_sections)))
        else:
            n_seg = max(8, min(64, int(math.ceil(16.0 * t_d / max(t_edge, 0.05e-9)))))

    # Nodes: [pad, (tx), (internal RLGC nodes...), rx]
    idx_pad = 0
    idx_tx = 1 if has_ser_branch else 0
    if line_model == "bergeron":
        idx_rx = idx_tx + (1 if t_d > 0.0 else 0)
        n_nodes = idx_rx + 1
    else:
        idx_rx = idx_tx + n_seg
        n_nodes = idx_rx + 1

    # Initialize state vector and line histories at steady DC equilibrium.
    v_node = np.empty(n_nodes, dtype=float)
    v_node[idx_pad] = v_pad_init
    if has_ser_branch:
        v_node[idx_tx] = v_pad_init - r_ser * i_dc_init
    if is_ladder:
        for s_i in range(n_seg + 1):
            frac = s_i / max(n_seg, 1)
            v_node[idx_tx + s_i] = v_node[idx_tx] * (1.0 - frac) + v_rx_init * frac
    else:
        v_node[idx_rx] = v_rx_init

    i_l_pkg = i_dc_init
    v_pad_hist = np.empty(n_steps + 1, dtype=float)
    v_tx_hist = np.empty(n_steps + 1, dtype=float)
    v_rx_hist = np.empty(n_steps + 1, dtype=float)
    i_rx_clamp_hist = np.empty(n_steps + 1, dtype=float)
    v_pad_hist[0] = v_node[idx_pad]
    v_tx_hist[0] = v_node[idx_tx]
    v_rx_hist[0] = v_node[idx_rx]
    i_rx_cl0, _, _ = (
        _eval_model_tables(rx_spec, rx_clamp_keys, corner, v_rx_init)
        if rx_spec is not None
        else (0.0, 0.0, {})
    )
    i_rx_clamp_hist[0] = i_rx_cl0

    # Line model companion buffers.
    i_line_tx_hist = np.zeros(n_steps + 1, dtype=float)
    i_line_rx_hist = np.zeros(n_steps + 1, dtype=float)
    i_line_tx_hist[0] = i_dc_init
    i_line_rx_hist[0] = -i_dc_init
    g_z0 = 1.0 / z0
    delay_steps = t_d / dt if t_d > 0.0 else 0.0

    # RLGC / causal Foster RL per-segment constants (implicit trapezoidal rule).
    if is_ladder:
        r_seg = r_line / n_seg
        l_seg = (z0 * t_d) / n_seg
        c_seg = (t_d / z0) / n_seg
        g_seg = g_line / n_seg
        c_node = np.zeros(n_nodes, dtype=float)
        g_shunt = np.zeros(n_nodes, dtype=float)
        for s_i in range(n_seg):
            c_node[idx_tx + s_i] += 0.5 * c_seg
            c_node[idx_tx + s_i + 1] += 0.5 * c_seg
            g_shunt[idx_tx + s_i] += 0.5 * g_seg
            g_shunt[idx_tx + s_i + 1] += 0.5 * g_seg
        i_l_seg = np.full(n_seg, i_dc_init, dtype=float)
        v_ext_seg = np.zeros(n_seg, dtype=float)
        if foster_info is not None:
            r_br = np.asarray(foster_info["r_branches_ohm"], dtype=float) / n_seg
            l_br = np.asarray(foster_info["l_branches_h"], dtype=float) / n_seg
            active_br = r_br > 0.0
            r_br = r_br[active_br]
            l_br = l_br[active_br]
            g_l_br = dt / (2.0 * l_br) if l_br.size else np.zeros(0, dtype=float)
            r_eq_br = 1.0 / (1.0 / r_br + g_l_br) if l_br.size else np.zeros(0, dtype=float)
            r_ext_eq = 2.0 * l_seg / dt
            r_tot_seg = r_seg + r_ext_eq + float(np.sum(r_eq_br))
            g_l_seg = 1.0 / r_tot_seg if r_tot_seg > 0.0 else 1e9
            v_br = np.zeros((n_seg, len(r_br)), dtype=float)
            i_l_br = np.full((n_seg, len(r_br)), i_dc_init, dtype=float)
        else:
            r_ext_eq = 2.0 * l_seg / dt
            g_l_br = np.zeros(0, dtype=float)
            r_eq_br = np.zeros(0, dtype=float)
            v_br = np.zeros((n_seg, 0), dtype=float)
            i_l_br = np.zeros((n_seg, 0), dtype=float)
            g_l_seg = 1.0 / (r_seg + r_ext_eq) if (r_seg > 0.0 or l_seg > 0.0) else 1e9
    else:
        r_seg = l_seg = c_seg = g_seg = g_l_seg = r_ext_eq = 0.0
        c_node = np.zeros(n_nodes, dtype=float)
        g_shunt = np.zeros(n_nodes, dtype=float)
        i_l_seg = np.zeros(0, dtype=float)
        v_ext_seg = np.zeros(0, dtype=float)
        g_l_br = np.zeros(0, dtype=float)
        r_eq_br = np.zeros(0, dtype=float)
        v_br = np.zeros((0, 0), dtype=float)
        i_l_br = np.zeros((0, 0), dtype=float)

    g_c_pad = 2.0 * c_comp / dt
    g_c_pkg = 2.0 * c_pkg / dt
    g_c_rx = 2.0 * rx_c_comp / dt
    g_l_pkg = (
        1.0 / (r_ser + 2.0 * l_pkg / dt)
        if (has_ser_branch and (r_ser > 0 or l_pkg > 0))
        else 1e9
    )

    i_c_pad_prev = 0.0
    i_c_pkg_prev = 0.0
    i_c_rx_prev = 0.0
    i_c_seg_prev = np.zeros(n_nodes, dtype=float)
    max_kcl_res = 0.0
    total_newton_iters = 0
    is_od = driver.model_type in ("Open_drain", "I/O_open_drain")
    is_os = driver.model_type in ("Open_source", "I/O_open_source")
    # Warn that Bergeron treats line as lossless.
    lossless_warn = line_model == "bergeron" and r_line > 0.0

    def _drv_iv(v_p: float, ku_v: float, kd_v: float) -> tuple[float, float]:
        tot_i = 0.0
        tot_g = 0.0
        if driver.pullup is not None and not is_od and ku_v != 0.0:
            ip, gp, _ = _eval_model_tables(driver, ("[Pullup]",), corner, v_p)
            tot_i += ku_v * ip
            tot_g += ku_v * gp
        if driver.pulldown is not None and not is_os and kd_v != 0.0:
            idn, gdn, _ = _eval_model_tables(driver, ("[Pulldown]",), corner, v_p)
            tot_i += kd_v * idn
            tot_g += kd_v * gdn
        icl, gcl, _ = _eval_model_tables(
            driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v_p
        )
        return tot_i + icl, tot_g + gcl

    for step in range(1, n_steps + 1):
        t_cur = float(times_s[step])
        if _weight_eval is not None:
            ku_c, kd_c = _weight_eval(t_cur - eff_t_pre)
        else:
            assert weights is not None
            ku_c, kd_c = weights.evaluate(t_cur - eff_t_pre)
        v_prev = v_node.copy()

        # Precompute companion history currents for this step.
        i_h_pkg = 0.0
        if has_ser_branch:
            i_h_pkg = g_l_pkg * (
                (2.0 * l_pkg / dt - r_ser) * i_l_pkg + (v_prev[idx_pad] - v_prev[idx_tx])
            )
        if line_model == "bergeron" and t_d > 0.0:
            lag_idx = step - delay_steps
            v_far_lag = _interp_history(v_rx_hist[:step], lag_idx)
            i_far_lag = _interp_history(i_line_rx_hist[:step], lag_idx)
            v_near_lag = _interp_history(v_tx_hist[:step], lag_idx)
            i_near_lag = _interp_history(i_line_tx_hist[:step], lag_idx)
            i_h_tx = g_z0 * v_far_lag + i_far_lag
            i_h_rx = g_z0 * v_near_lag + i_near_lag
        else:
            i_h_tx = i_h_rx = 0.0

        if is_ladder:
            if foster_info is not None and r_eq_br.size:
                i_h_br = g_l_br[None, :] * v_br + i_l_br
                v_h_foster = np.sum(r_eq_br[None, :] * i_h_br, axis=1)
                i_h_seg = g_l_seg * (v_ext_seg + r_ext_eq * i_l_seg + v_h_foster)
            else:
                i_h_br = np.zeros((n_seg, 0), dtype=float)
                i_h_seg = g_l_seg * (
                    (r_ext_eq - r_seg) * i_l_seg
                    + (v_prev[idx_tx:idx_rx] - v_prev[idx_tx + 1 : idx_rx + 1])
                )
            g_c_seg_vec = 2.0 * c_node / dt
        else:
            i_h_br = np.zeros((0, 0), dtype=float)
            i_h_seg = np.zeros(0, dtype=float)
            g_c_seg_vec = np.zeros(n_nodes, dtype=float)

        v_cur = v_prev.copy()
        res_norm = math.inf
        for _it in range(max_newton_iter):
            total_newton_iters += 1
            f_vec = np.zeros(n_nodes, dtype=float)
            jac = np.zeros((n_nodes, n_nodes), dtype=float)

            # Driver die pad nonlinear I-V + C_comp trapezoidal companion.
            i_d, g_d = _drv_iv(float(v_cur[idx_pad]), ku_c, kd_c)
            f_vec[idx_pad] += i_d + g_c_pad * (v_cur[idx_pad] - v_prev[idx_pad]) - i_c_pad_prev
            jac[idx_pad, idx_pad] += g_d + g_c_pad

            # Package series (R_pkg + R_ser_ext + L_pkg) & shunt C_pkg.
            if has_ser_branch:
                i_b = g_l_pkg * (v_cur[idx_pad] - v_cur[idx_tx]) + i_h_pkg
                f_vec[idx_pad] += i_b
                f_vec[idx_tx] -= i_b
                jac[idx_pad, idx_pad] += g_l_pkg
                jac[idx_pad, idx_tx] -= g_l_pkg
                jac[idx_tx, idx_pad] -= g_l_pkg
                jac[idx_tx, idx_tx] += g_l_pkg

                f_vec[idx_tx] += g_c_pkg * (v_cur[idx_tx] - v_prev[idx_tx]) - i_c_pkg_prev
                jac[idx_tx, idx_tx] += g_c_pkg

            # Transmission line stamp.
            if line_model == "bergeron":
                if t_d > 0.0:
                    i_lt = g_z0 * v_cur[idx_tx] - i_h_tx
                    i_lr = g_z0 * v_cur[idx_rx] - i_h_rx
                    f_vec[idx_tx] += i_lt
                    jac[idx_tx, idx_tx] += g_z0
                    f_vec[idx_rx] += i_lr
                    jac[idx_rx, idx_rx] += g_z0
            else:
                for s_i in range(n_seg):
                    na = idx_tx + s_i
                    nb = na + 1
                    iseg = g_l_seg * (v_cur[na] - v_cur[nb]) + float(i_h_seg[s_i])
                    f_vec[na] += iseg
                    f_vec[nb] -= iseg
                    jac[na, na] += g_l_seg
                    jac[na, nb] -= g_l_seg
                    jac[nb, na] -= g_l_seg
                    jac[nb, nb] += g_l_seg
                for nd in range(idx_tx, idx_rx + 1):
                    gc_n = float(g_c_seg_vec[nd])
                    f_vec[nd] += (
                        gc_n * (v_cur[nd] - v_prev[nd])
                        - float(i_c_seg_prev[nd])
                        + float(g_shunt[nd]) * v_cur[nd]
                    )
                    jac[nd, nd] += gc_n + float(g_shunt[nd])

            # Receiver load + C_comp + nonlinear clamps.
            f_vec[idx_rx] += (
                (v_cur[idx_rx] - v_load) * g_load
                + g_c_rx * (v_cur[idx_rx] - v_prev[idx_rx])
                - i_c_rx_prev
            )
            jac[idx_rx, idx_rx] += g_load + g_c_rx
            if rx_spec is not None:
                i_rc, g_rc, _ = _eval_model_tables(
                    rx_spec, rx_clamp_keys, corner, float(v_cur[idx_rx])
                )
                f_vec[idx_rx] += i_rc
                jac[idx_rx, idx_rx] += g_rc

            res_norm = float(np.max(np.abs(f_vec)))
            if res_norm <= kcl_tol_a:
                break
            dv = np.linalg.solve(jac, -f_vec)
            # Backtracking damping if Newton step increases residual strongly.
            step_scale = 1.0
            max_dv = float(np.max(np.abs(dv)))
            if max_dv > 2.5:
                step_scale = 2.5 / max_dv
            v_cur = v_cur + step_scale * dv
            if float(np.max(np.abs(step_scale * dv))) <= 1e-14 and res_norm <= 1e-9:
                break

        max_kcl_res = max(max_kcl_res, res_norm)

        # Update trapezoidal companion states.
        i_c_pad_prev = g_c_pad * (float(v_cur[idx_pad]) - float(v_prev[idx_pad])) - i_c_pad_prev
        if has_ser_branch:
            i_l_pkg = g_l_pkg * (float(v_cur[idx_pad]) - float(v_cur[idx_tx])) + i_h_pkg
            i_c_pkg_prev = g_c_pkg * (float(v_cur[idx_tx]) - float(v_prev[idx_tx])) - i_c_pkg_prev
        i_c_rx_prev = g_c_rx * (float(v_cur[idx_rx]) - float(v_prev[idx_rx])) - i_c_rx_prev

        if line_model == "bergeron" and t_d > 0.0:
            i_line_tx_hist[step] = g_z0 * float(v_cur[idx_tx]) - i_h_tx
            i_line_rx_hist[step] = g_z0 * float(v_cur[idx_rx]) - i_h_rx
        elif is_ladder:
            i_seg_new = g_l_seg * (v_cur[idx_tx:idx_rx] - v_cur[idx_tx + 1 : idx_rx + 1]) + i_h_seg
            if foster_info is not None and r_eq_br.size:
                v_br_new = r_eq_br[None, :] * (i_seg_new[:, None] - i_h_br)
                i_l_br = g_l_br[None, :] * (v_br_new + v_br) + i_l_br
                v_br = v_br_new
                v_ext_seg = r_ext_eq * (i_seg_new - i_l_seg) - v_ext_seg
            i_l_seg = i_seg_new
            i_c_seg_prev = g_c_seg_vec * (v_cur - v_prev) - i_c_seg_prev

        v_node = v_cur
        v_pad_hist[step] = float(v_cur[idx_pad])
        v_tx_hist[step] = float(v_cur[idx_tx])
        v_rx_hist[step] = float(v_cur[idx_rx])
        if rx_spec is not None:
            i_rc, _, _ = _eval_model_tables(rx_spec, rx_clamp_keys, corner, float(v_cur[idx_rx]))
            i_rx_clamp_hist[step] = float(i_rc)
        else:
            i_rx_clamp_hist[step] = 0.0

    metrics = _compute_waveform_metrics(
        times_s,
        v_rx_hist,
        v_rx_init,
        v_rx_final,
        edge,
        z0_ohm=z0,
        r_out_ohm=r_out_final,
        series_r_ohm=r_ser_ext,
    )
    peak_rx_clamp_ma = float(np.max(np.abs(i_rx_clamp_hist)) * 1e3)
    i_ref = max(
        float(np.max(np.abs(i_line_tx_hist))),
        abs(dc_op["i_oh_a"]),
        abs(dc_op["i_ol_a"]),
        1e-6,
    )
    kcl_rel = max_kcl_res / i_ref
    kcl_passed = bool(max_kcl_res <= 1e-9 or kcl_rel <= 1e-8)

    if _raw_output:
        return {
            "times_s": times_s,
            "v_pad_v": v_pad_hist,
            "v_tx_v": v_tx_hist,
            "v_rx_v": v_rx_hist,
            "i_rx_clamp_a": i_rx_clamp_hist,
            "v_oh_dc_v": float(dc_op["v_rx_oh_v"]),
            "v_ol_dc_v": float(dc_op["v_rx_ol_v"]),
            "max_kcl_residual_a": float(max_kcl_res),
            "kcl_rel_error": float(kcl_rel),
            "kcl_passed": kcl_passed,
            "dt_s": float(dt),
            "n_steps": n_steps,
            "foster_skin": foster_info,
            "model": driver.name,
            "model_type": driver.model_type,
            "r_line_ohm": float(r_line),
            "lossless_warn": lossless_warn,
        }

    warnings = list(weights.warnings) if weights is not None else []
    if lossless_warn:
        warnings.append("bergeron_ignores_line_r_dc_use_rlgc_for_lossy_line")

    # Downsample output waveform cleanly for compact JSON transport (<= 401 points).
    stride = max(1, int(math.ceil((len(times_s) - 1) / 400)))
    idx_out = list(range(0, len(times_s), stride))
    if idx_out[-1] != len(times_s) - 1:
        idx_out.append(len(times_s) - 1)

    confidence: Literal["verified", "screen_only", "unverified"]
    if not kcl_passed:
        confidence = "unverified"
    elif weights.extraction_mode == "dual_waveform" and not lossless_warn:
        confidence = "verified"
    else:
        confidence = "screen_only"

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "IBIS_7_2_Nonlinear_Switching_Bergeron_MOC"
            if line_model == "bergeron"
            else (
                "IBIS_7_2_Nonlinear_Switching_Causal_Foster_RLGC"
                if line_model == "lossy_causal"
                else "IBIS_7_2_Nonlinear_Switching_RLGC_Trapezoidal"
            )
        ),
        material_basis="user_override",
        validity_bounds=(
            f"edge={edge}, corner={corner}, extraction={weights.extraction_mode}",
            f"line_model={line_model}, Z0={z0:.3g} Ohm, delay={t_d * 1e9:.3g} ns",
            "Nonlinear driver/clamp I-V solved by damped Newton-Raphson with trapezoidal rule",
        ),
        failure_conditions=(
            "Skin-effect dispersion excluded in bergeron/rlgc (use lossy_causal)"
            if line_model != "lossy_causal"
            else "Foster RL fit valid up to ~5 GHz; coupled crosstalk uses coupled solver",
            "Single-waveform or [Ramp] fallback lacks independent cross-rail switching data",
            "Coupled crosstalk lines require multi-conductor modal solver",
        ),
        confidence_level=confidence,
        conservation=ConservationAudit(
            checked=True,
            passed=kcl_passed,
            kcl_rel_error=float(kcl_rel),
            tolerance=1e-8,
            notes=(
                f"Max nodal KCL residual = {max_kcl_res:.3e} A over {n_steps} steps.",
                f"Fixture reproduction max error = {weights.fixture_reproduction_max_err_v:.3e} V.",
            ),
        ),
    )

    return seal_structured_dict(
        {
            "model": driver.name,
            "model_type": driver.model_type,
            "edge": edge,
            "corner": corner,
            "line_model": line_model,
            "rlgc_sections": n_seg if is_ladder else None,
            "foster_skin": foster_info,
            "extraction_mode": weights.extraction_mode,
            "fixture_reproduction_max_err_v": float(weights.fixture_reproduction_max_err_v),
            "z0_ohm": float(z0),
            "delay_ns": float(t_d * 1e9),
            "line_r_dc_ohm": float(r_line),
            "series_r_ohm": float(r_ser_ext),
            "r_pkg_ohm": float(r_pkg),
            "l_pkg_nh": float(l_pkg * 1e9),
            "c_pkg_pf": float(c_pkg * 1e12),
            "c_comp_pf": float(c_comp * 1e12),
            "dt_ps": float(dt * 1e12),
            "n_steps": n_steps,
            "newton_iters_total": total_newton_iters,
            "max_kcl_residual_a": float(max_kcl_res),
            "peak_rx_clamp_ma": peak_rx_clamp_ma,
            "v_oh_dc_v": float(dc_op["v_rx_oh_v"]),
            "v_ol_dc_v": float(dc_op["v_rx_ol_v"]),
            "metrics": metrics,
            "times_ns": [float(times_s[i] * 1e9) for i in idx_out],
            "v_pad_v": [float(v_pad_hist[i]) for i in idx_out],
            "v_tx_v": [float(v_tx_hist[i]) for i in idx_out],
            "v_rx_v": [float(v_rx_hist[i]) for i in idx_out],
            "i_rx_clamp_ma": [float(i_rx_clamp_hist[i] * 1e3) for i in idx_out],
            "warnings": warnings,
            "provenance": provenance.to_dict(),
        },
        build_payload(surface="cli"),
    )


def _extract_lane_line_params(lane: Lane, temp_c: float) -> dict[str, Any]:
    dc = _extract_lane_dc_metrics(lane, temp_c)
    total_delay = float(dc["trace_delay_s"])
    weighted_z0_num = 0.0
    line_parts: list[LineSpec] = []
    for kind, part in lane.modes[0]:
        if kind == "line":
            weighted_z0_num += float(part.z0_ohm) * float(part.delay_s)
            line_parts.append(part)
    z0_eff = weighted_z0_num / total_delay if total_delay > 0.0 else 50.0
    composite_spec: LineSpec | None = None
    if line_parts:
        tot_len = sum(p.length_mm for p in line_parts)
        if tot_len > 0.0:
            rep = max(line_parts, key=lambda p: p.length_mm)
            composite_spec = LineSpec(
                length_mm=tot_len,
                z0_ohm=z0_eff,
                eps_eff=rep.eps_eff,
                width_mm=rep.width_mm,
                t_mm=rep.t_mm,
                er=rep.er,
                tan_delta=rep.tan_delta,
                roughness=rep.roughness,
                h_mm=rep.h_mm,
                microstrip=rep.microstrip,
                roughness_model=rep.roughness_model,
                rq_um=rep.rq_um,
            )
    return {
        "z0_ohm": float(z0_eff),
        "delay_s": total_delay,
        "r_trace_ohm": float(dc["r_trace_ohm"]),
        "r_series_resistor_ohm": float(dc["r_series_resistor_ohm"]),
        "r_dc_path_ohm": float(dc["r_dc_path_ohm"]),
        "total_length_mm": float(dc["total_length_mm"]),
        "line_spec": composite_spec,
    }


def solve_board_ibis_transient(
    board: Any,
    net: str,
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    edge: EdgeKind = "rising",
    corner: CornerName = "typ",
    line_model: LineModelKind = "bergeron",
    series_r_ohm: float = 0.0,
    load_ohm: float = 1e6,
    load_v: float = 0.0,
    include_package: bool = True,
    temp_c: float = 20.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    time_step_check: bool = False,
    lane: Lane | None = None,
) -> dict[str, Any]:
    """Run nonlinear time-domain IBIS switching & reflection on an extracted PCB net."""
    extracted_lane = build_lane(board, net) if lane is None else lane
    lp = _extract_lane_line_params(extracted_lane, temp_c)
    driver_spec, comp_spec, pin_entry, resolve_notes = _resolve_doc_or_model(
        driver_model,
        model_name=model_name,
        component_name=component_name,
        pin_name=pin_name,
        signal_name=net,
    )
    rx_spec = None
    if receiver_model is not None:
        rx_spec, _, _, _ = _resolve_doc_or_model(receiver_model, model_name=receiver_model_name)

    r_pkg, l_pkg, c_pkg, pkg_fb = (
        _resolve_package_rlc(comp_spec, pin_entry, corner)
        if include_package
        else (0.0, 0.0, 0.0, [])
    )
    weights = extract_ibis_switching_weights(driver_spec, edge, corner)
    eff_series_r = float(series_r_ohm) + lp["r_series_resistor_ohm"]
    res = solve_ibis_transient(
        driver_spec,
        edge=edge,
        corner=corner,
        z0_ohm=lp["z0_ohm"],
        delay_s=lp["delay_s"],
        line_r_dc_ohm=lp["r_trace_ohm"],
        series_r_ohm=eff_series_r,
        load_ohm=load_ohm,
        load_v=load_v,
        r_pkg_ohm=r_pkg,
        l_pkg_h=l_pkg,
        c_pkg_f=c_pkg,
        receiver_model=rx_spec,
        line_model=line_model,
        line_spec=lp["line_spec"],
        dt_s=dt_s,
        t_stop_s=t_stop_s,
        switching_weights=weights,
    )

    ts_conv: dict[str, Any] | None = None
    if time_step_check:
        base_dt = float(res["dt_ps"]) * 1e-12
        base_stop = float(res["times_ns"][-1]) * 1e-9
        dts = [base_dt, 0.5 * base_dt, 0.25 * base_dt]
        peaks = [float(res["metrics"]["v_peak_max_v"])]
        for sub_dt in dts[1:]:
            sub_res = solve_ibis_transient(
                driver_spec,
                edge=edge,
                corner=corner,
                z0_ohm=lp["z0_ohm"],
                delay_s=lp["delay_s"],
                line_r_dc_ohm=lp["r_trace_ohm"],
                series_r_ohm=eff_series_r,
                load_ohm=load_ohm,
                load_v=load_v,
                r_pkg_ohm=r_pkg,
                l_pkg_h=l_pkg,
                c_pkg_f=c_pkg,
                receiver_model=rx_spec,
                line_model=line_model,
                dt_s=sub_dt,
                t_stop_s=base_stop,
                switching_weights=weights,
            )
            peaks.append(float(sub_res["metrics"]["v_peak_max_v"]))
        ts_conv = evaluate_refinement_series(dts, peaks, expected_order=2.0).to_dict()

    warnings = list(dict.fromkeys([*res["warnings"], *extracted_lane.warnings, *resolve_notes]))
    for fb in pkg_fb:
        warnings.append(f"corner_fallback:{fb}")

    return seal_structured_dict(
        {
            **res,
            "net": net,
            "component": None if comp_spec is None else comp_spec.name,
            "pin": None if pin_entry is None else pin_entry.pin,
            "receiver_model": None if rx_spec is None else rx_spec.name,
            "lane_params": {k: v for k, v in lp.items() if k != "line_spec"},
            "route": list(extracted_lane.route),
            "vias": list(extracted_lane.vias),
            "time_step_check": ts_conv,
            "warnings": warnings,
        },
        build_payload(surface="cli"),
    )


def solve_ibis_coupled_transient(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    edge: EdgeKind = "rising",
    victim_mode: VictimModeKind = "quiet_low",
    corner: CornerName = "typ",
    z0_even_ohm: float = 60.0,
    z0_odd_ohm: float = 40.0,
    delay_even_s: float = 0.5e-9,
    delay_odd_s: float = 0.5e-9,
    agg_series_r_ohm: float = 0.0,
    vic_series_r_ohm: float = 0.0,
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    model_name: str | None = None,
    receiver_model_name: str | None = None,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    t_pre_s: float | None = None,
    switching_weights: SwitchingWeights | None = None,
    victim_switching_weights: SwitchingWeights | None = None,
    max_newton_iter: int = 40,
    kcl_tol_a: float = 1e-11,
) -> dict[str, Any]:
    """Modal Bergeron 2-line coupled nonlinear IBIS crosstalk solver (NEXT / FEXT / diff)."""
    if edge not in ("rising", "falling"):
        raise ValueError(f"edge must be 'rising' or 'falling', got {edge!r}")
    if victim_mode not in ("quiet_low", "quiet_high", "differential"):
        raise ValueError(f"Invalid victim_mode {victim_mode!r}")
    if corner not in VALID_CORNERS:
        raise ValueError(f"Invalid corner {corner!r}")
    ze = _validate_real_nonneg(z0_even_ohm, "z0_even_ohm")
    zo = _validate_real_nonneg(z0_odd_ohm, "z0_odd_ohm")
    if ze <= 0.0 or zo <= 0.0:
        raise ValueError("z0_even_ohm and z0_odd_ohm must be > 0")
    tde = _validate_real_nonneg(delay_even_s, "delay_even_s")
    tdo = _validate_real_nonneg(delay_odd_s, "delay_odd_s")
    r_agg = _validate_real_nonneg(agg_series_r_ohm, "agg_series_r_ohm")
    r_vic = _validate_real_nonneg(vic_series_r_ohm, "vic_series_r_ohm")
    load_r = _validate_real_nonneg(load_ohm, "load_ohm", allow_inf=True)
    if load_r == 0.0:
        raise ValueError("load_ohm must be > 0 (or inf)")

    driver = _resolve_model_arg(driver_model, model_name)
    rx_spec = (
        _resolve_model_arg(receiver_model, receiver_model_name)
        if receiver_model is not None
        else None
    )
    c_comp = float(driver.effective_c_comp_f(corner) or 0.0)
    rx_c_comp = float(rx_spec.effective_c_comp_f(corner) or 0.0) if rx_spec is not None else 0.0

    w_agg = (
        switching_weights
        if switching_weights is not None
        else extract_ibis_switching_weights(driver, edge, corner)
    )
    opp_edge: EdgeKind = "falling" if edge == "rising" else "rising"
    w_vic = (
        victim_switching_weights
        if victim_switching_weights is not None
        else (
            extract_ibis_switching_weights(driver, opp_edge, corner)
            if victim_mode == "differential"
            else None
        )
    )

    t_edge = max(float(w_agg.times_s[-1] - w_agg.times_s[0]), 1.0e-12)
    t_d_max = max(tde, tdo)
    t_d_min = min(tde, tdo)
    eff_t_pre = (
        _validate_real_nonneg(t_pre_s, "t_pre_s")
        if t_pre_s is not None
        else min(0.2e-9, max(0.05e-9, 0.2 * t_edge))
    )
    eff_t_stop = (
        _validate_real_nonneg(t_stop_s, "t_stop_s")
        if t_stop_s is not None
        else eff_t_pre + max(6.0 * t_d_max, 2.5 * t_edge, 4.0e-9)
    )
    if dt_s is not None:
        dt = _validate_real_nonneg(dt_s, "dt_s")
    else:
        dt = max(1.0e-13, min(t_edge / 25.0, (t_d_min / 16.0 if t_d_min > 0 else 25e-12), 25e-12))
    if t_d_min > 0.0 and dt > 0.5 * t_d_min:
        dt = 0.5 * t_d_min

    n_steps = int(math.ceil(eff_t_stop / dt))
    if n_steps > 20000:
        raise ValueError(f"Coupled transient step count {n_steps} exceeds limit 20000")
    times_s = np.arange(n_steps + 1, dtype=float) * dt

    # DC equilibrium per line (no DC coupling between the two transmission lines).
    dc_agg = solve_ibis_dc_operating_point(
        driver, corner=corner, load_ohm=load_r, load_v=load_v, series_r_ohm=r_agg,
        receiver_clamp_model=rx_spec,
    )
    dc_vic = solve_ibis_dc_operating_point(
        driver, corner=corner, load_ohm=load_r, load_v=load_v, series_r_ohm=r_vic,
        receiver_clamp_model=rx_spec,
    )
    agg_init_st = "low" if edge == "rising" else "high"
    if victim_mode == "quiet_low":
        vic_init_st = "low"
    elif victim_mode == "quiet_high":
        vic_init_st = "high"
    else:
        vic_init_st = "high" if edge == "rising" else "low"

    # Exact node indices: collapse pad==tx whenever series R == 0 (no ill-conditioned penalty g).
    idx_pad1 = 0
    idx_tx1 = 1 if r_agg > 0.0 else 0
    idx_rx1 = idx_tx1 + 1
    idx_pad2 = idx_rx1 + 1
    idx_tx2 = idx_pad2 + (1 if r_vic > 0.0 else 0)
    idx_rx2 = idx_tx2 + 1
    n_nodes = idx_rx2 + 1

    g_ser1 = 1.0 / r_agg if r_agg > 0.0 else 0.0
    g_ser2 = 1.0 / r_vic if r_vic > 0.0 else 0.0
    g_load = 0.0 if math.isinf(load_r) else 1.0 / load_r
    g_e, g_o = 1.0 / ze, 1.0 / zo
    g_self = 0.5 * (g_e + g_o)
    g_mut = 0.5 * (g_e - g_o)
    g_c_pad = 2.0 * c_comp / dt
    g_c_rx = 2.0 * rx_c_comp / dt
    rx_clamp_keys: tuple[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"], ...] = (
        "[POWER Clamp]",
        "[GND Clamp]",
    )
    is_od = driver.model_type in ("Open_drain", "I/O_open_drain")
    is_os = driver.model_type in ("Open_source", "I/O_open_source")

    def _drv_iv(v_p: float, ku_v: float, kd_v: float) -> tuple[float, float]:
        tot_i = 0.0
        tot_g = 0.0
        if driver.pullup is not None and not is_od and ku_v != 0.0:
            ip, gp, _ = _eval_model_tables(driver, ("[Pullup]",), corner, v_p)
            tot_i += ku_v * ip
            tot_g += ku_v * gp
        if driver.pulldown is not None and not is_os and kd_v != 0.0:
            idn, gdn, _ = _eval_model_tables(driver, ("[Pulldown]",), corner, v_p)
            tot_i += kd_v * idn
            tot_g += kd_v * gdn
        icl, gcl, _ = _eval_model_tables(driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v_p)
        return tot_i + icl, tot_g + gcl

    v_node = np.zeros(n_nodes, dtype=float)
    v_node[idx_pad1] = float(dc_agg["states"][agg_init_st]["pad_v"])
    v_node[idx_tx1] = float(dc_agg["states"][agg_init_st]["rx_v"])
    v_node[idx_rx1] = float(dc_agg["states"][agg_init_st]["rx_v"])
    v_node[idx_pad2] = float(dc_vic["states"][vic_init_st]["pad_v"])
    v_node[idx_tx2] = float(dc_vic["states"][vic_init_st]["rx_v"])
    v_node[idx_rx2] = float(dc_vic["states"][vic_init_st]["rx_v"])
    i1_init = float(dc_agg["states"][agg_init_st]["line_current_a"])
    i2_init = float(dc_vic["states"][vic_init_st]["line_current_a"])

    ve_tx_h = np.full(n_steps + 1, 0.5 * (v_node[idx_tx1] + v_node[idx_tx2]), dtype=float)
    vo_tx_h = np.full(n_steps + 1, 0.5 * (v_node[idx_tx1] - v_node[idx_tx2]), dtype=float)
    ve_rx_h = np.full(n_steps + 1, 0.5 * (v_node[idx_rx1] + v_node[idx_rx2]), dtype=float)
    vo_rx_h = np.full(n_steps + 1, 0.5 * (v_node[idx_rx1] - v_node[idx_rx2]), dtype=float)
    ie_tx_h = np.full(n_steps + 1, 0.5 * (i1_init + i2_init), dtype=float)
    io_tx_h = np.full(n_steps + 1, 0.5 * (i1_init - i2_init), dtype=float)
    ie_rx_h = -ie_tx_h.copy()
    io_rx_h = -io_tx_h.copy()

    v_agg_tx = np.empty(n_steps + 1, dtype=float)
    v_agg_rx = np.empty(n_steps + 1, dtype=float)
    v_vic_tx = np.empty(n_steps + 1, dtype=float)
    v_vic_rx = np.empty(n_steps + 1, dtype=float)
    v_agg_tx[0], v_agg_rx[0] = v_node[idx_tx1], v_node[idx_rx1]
    v_vic_tx[0], v_vic_rx[0] = v_node[idx_tx2], v_node[idx_rx2]

    i_cp1 = i_cp2 = i_cr1 = i_cr2 = 0.0
    lag_e = tde / dt if tde > 0.0 else 0.0
    lag_o = tdo / dt if tdo > 0.0 else 0.0
    max_kcl_res = 0.0

    for step in range(1, n_steps + 1):
        t_cur = float(times_s[step])
        ku1, kd1 = w_agg.evaluate(t_cur - eff_t_pre)
        if victim_mode == "quiet_low":
            ku2, kd2 = 0.0, 1.0
        elif victim_mode == "quiet_high":
            ku2, kd2 = 1.0, 0.0
        else:
            assert w_vic is not None
            ku2, kd2 = w_vic.evaluate(t_cur - eff_t_pre)

        v_prev = v_node.copy()
        ihe_tx = g_e * _interp_history(ve_rx_h[:step], step - lag_e) + _interp_history(
            ie_rx_h[:step], step - lag_e
        )
        iho_tx = g_o * _interp_history(vo_rx_h[:step], step - lag_o) + _interp_history(
            io_rx_h[:step], step - lag_o
        )
        ihe_rx = g_e * _interp_history(ve_tx_h[:step], step - lag_e) + _interp_history(
            ie_tx_h[:step], step - lag_e
        )
        iho_rx = g_o * _interp_history(vo_tx_h[:step], step - lag_o) + _interp_history(
            io_tx_h[:step], step - lag_o
        )
        ih1_tx, ih2_tx = ihe_tx + iho_tx, ihe_tx - iho_tx
        ih1_rx, ih2_rx = ihe_rx + iho_rx, ihe_rx - iho_rx

        v_cur = v_prev.copy()
        res_norm = math.inf
        for _it in range(max_newton_iter):
            f = np.zeros(n_nodes, dtype=float)
            jac = np.zeros((n_nodes, n_nodes), dtype=float)

            # Driver 1 & optional series resistor.
            id1, gd1 = _drv_iv(float(v_cur[idx_pad1]), ku1, kd1)
            f[idx_pad1] += id1 + g_c_pad * (v_cur[idx_pad1] - v_prev[idx_pad1]) - i_cp1
            jac[idx_pad1, idx_pad1] += gd1 + g_c_pad
            if g_ser1 > 0.0:
                ib1 = g_ser1 * (v_cur[idx_pad1] - v_cur[idx_tx1])
                f[idx_pad1] += ib1
                f[idx_tx1] -= ib1
                jac[idx_pad1, idx_pad1] += g_ser1
                jac[idx_pad1, idx_tx1] -= g_ser1
                jac[idx_tx1, idx_pad1] -= g_ser1
                jac[idx_tx1, idx_tx1] += g_ser1

            # Driver 2 & optional series resistor.
            id2, gd2 = _drv_iv(float(v_cur[idx_pad2]), ku2, kd2)
            f[idx_pad2] += id2 + g_c_pad * (v_cur[idx_pad2] - v_prev[idx_pad2]) - i_cp2
            jac[idx_pad2, idx_pad2] += gd2 + g_c_pad
            if g_ser2 > 0.0:
                ib2 = g_ser2 * (v_cur[idx_pad2] - v_cur[idx_tx2])
                f[idx_pad2] += ib2
                f[idx_tx2] -= ib2
                jac[idx_pad2, idx_pad2] += g_ser2
                jac[idx_pad2, idx_tx2] -= g_ser2
                jac[idx_tx2, idx_pad2] -= g_ser2
                jac[idx_tx2, idx_tx2] += g_ser2

            # Coupled Modal Bergeron stamps at TX and RX.
            f[idx_tx1] += g_self * v_cur[idx_tx1] + g_mut * v_cur[idx_tx2] - ih1_tx
            f[idx_tx2] += g_mut * v_cur[idx_tx1] + g_self * v_cur[idx_tx2] - ih2_tx
            jac[idx_tx1, idx_tx1] += g_self
            jac[idx_tx1, idx_tx2] += g_mut
            jac[idx_tx2, idx_tx1] += g_mut
            jac[idx_tx2, idx_tx2] += g_self

            f[idx_rx1] += g_self * v_cur[idx_rx1] + g_mut * v_cur[idx_rx2] - ih1_rx
            f[idx_rx2] += g_mut * v_cur[idx_rx1] + g_self * v_cur[idx_rx2] - ih2_rx
            jac[idx_rx1, idx_rx1] += g_self
            jac[idx_rx1, idx_rx2] += g_mut
            jac[idx_rx2, idx_rx1] += g_mut
            jac[idx_rx2, idx_rx2] += g_self

            # Receiver terminations + C_comp + optional clamps.
            for r_idx, i_cr_prev in ((idx_rx1, i_cr1), (idx_rx2, i_cr2)):
                f[r_idx] += (
                    (v_cur[r_idx] - load_v) * g_load
                    + g_c_rx * (v_cur[r_idx] - v_prev[r_idx])
                    - i_cr_prev
                )
                jac[r_idx, r_idx] += g_load + g_c_rx
                if rx_spec is not None:
                    irc, grc, _ = _eval_model_tables(
                        rx_spec, rx_clamp_keys, corner, float(v_cur[r_idx])
                    )
                    f[r_idx] += irc
                    jac[r_idx, r_idx] += grc

            res_norm = float(np.max(np.abs(f)))
            if res_norm <= kcl_tol_a:
                break
            dv = np.linalg.solve(jac, -f)
            max_dv = float(np.max(np.abs(dv)))
            scale = min(1.0, 2.5 / max_dv) if max_dv > 0.0 else 1.0
            v_cur = v_cur + scale * dv

        max_kcl_res = max(max_kcl_res, res_norm)
        i_cp1 = g_c_pad * (float(v_cur[idx_pad1]) - float(v_prev[idx_pad1])) - i_cp1
        i_cp2 = g_c_pad * (float(v_cur[idx_pad2]) - float(v_prev[idx_pad2])) - i_cp2
        i_cr1 = g_c_rx * (float(v_cur[idx_rx1]) - float(v_prev[idx_rx1])) - i_cr1
        i_cr2 = g_c_rx * (float(v_cur[idx_rx2]) - float(v_prev[idx_rx2])) - i_cr2

        ve_tx_n = 0.5 * (v_cur[idx_tx1] + v_cur[idx_tx2])
        vo_tx_n = 0.5 * (v_cur[idx_tx1] - v_cur[idx_tx2])
        ve_rx_n = 0.5 * (v_cur[idx_rx1] + v_cur[idx_rx2])
        vo_rx_n = 0.5 * (v_cur[idx_rx1] - v_cur[idx_rx2])
        ve_tx_h[step], vo_tx_h[step] = ve_tx_n, vo_tx_n
        ve_rx_h[step], vo_rx_h[step] = ve_rx_n, vo_rx_n
        ie_tx_h[step] = g_e * ve_tx_n - ihe_tx
        io_tx_h[step] = g_o * vo_tx_n - iho_tx
        ie_rx_h[step] = g_e * ve_rx_n - ihe_rx
        io_rx_h[step] = g_o * vo_rx_n - iho_rx

        v_node = v_cur
        v_agg_tx[step], v_agg_rx[step] = float(v_cur[idx_tx1]), float(v_cur[idx_rx1])
        v_vic_tx[step], v_vic_rx[step] = float(v_cur[idx_tx2]), float(v_cur[idx_rx2])

    agg_swing = max(float(np.max(v_agg_rx) - np.min(v_agg_rx)), 1.0e-6)
    next_peak = float(np.max(np.abs(v_vic_tx - v_vic_tx[0])))
    fext_peak = float(np.max(np.abs(v_vic_rx - v_vic_rx[0])))
    v_diff_rx = v_agg_rx - v_vic_rx
    diff_swing = float(np.max(v_diff_rx) - np.min(v_diff_rx))
    kcl_rel = max_kcl_res / max(float(np.max(np.abs(ie_tx_h))), 1.0e-6)

    stride = max(1, int(math.ceil((len(times_s) - 1) / 400)))
    idx_out = list(range(0, len(times_s), stride))
    if idx_out[-1] != len(times_s) - 1:
        idx_out.append(len(times_s) - 1)

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="IBIS_7_2_Coupled_2Line_Modal_Bergeron_MOC",
        material_basis="user_override",
        validity_bounds=(
            f"Z0e={ze:.3g} Ohm, Z0o={zo:.3g} Ohm, tde={tde*1e9:.3g} ns, tdo={tdo*1e9:.3g} ns",
            f"victim_mode={victim_mode}, corner={corner}, edge={edge}",
        ),
        failure_conditions=(
            "Lossless symmetric coupled pair assumption (no frequency-dependent attenuation)",
            "Asymmetric couplings (>2 lines) require multi-conductor modal solver",
        ),
        confidence_level="verified" if max_kcl_res < 1e-9 else "unverified",
        conservation=ConservationAudit(
            checked=True,
            passed=bool(max_kcl_res < 1e-9),
            kcl_rel_error=float(kcl_rel),
            tolerance=1e-9,
        ),
    )

    return seal_structured_dict(
        {
            "model": driver.name,
            "edge": edge,
            "victim_mode": victim_mode,
            "corner": corner,
            "z0_even_ohm": float(ze),
            "z0_odd_ohm": float(zo),
            "delay_even_ns": float(tde * 1e9),
            "delay_odd_ns": float(tdo * 1e9),
            "next_peak_v": next_peak,
            "fext_peak_v": fext_peak,
            "next_pct": 100.0 * next_peak / agg_swing,
            "fext_pct": 100.0 * fext_peak / agg_swing,
            "diff_swing_v": diff_swing,
            "max_kcl_residual_a": float(max_kcl_res),
            "dt_ps": float(dt * 1e12),
            "n_steps": n_steps,
            "times_ns": [float(times_s[i] * 1e9) for i in idx_out],
            "v_agg_tx_v": [float(v_agg_tx[i]) for i in idx_out],
            "v_agg_rx_v": [float(v_agg_rx[i]) for i in idx_out],
            "v_vic_tx_v": [float(v_vic_tx[i]) for i in idx_out],
            "v_vic_rx_v": [float(v_vic_rx[i]) for i in idx_out],
            "provenance": provenance.to_dict(),
        },
        build_payload(surface="cli"),
    )


_PRBS_TAPS: dict[int, tuple[int, int]] = {
    5: (5, 3),
    7: (7, 6),
    9: (9, 5),
    11: (11, 9),
}


def generate_prbs_bits(
    order: int = 7,
    length: int = 63,
    *,
    seed: int = 0x7F,
) -> str:
    """Generate a deterministic maximal-length PRBS bit string of 0/1 characters."""
    if order not in _PRBS_TAPS:
        raise ValueError(f"Unsupported PRBS order {order}; expected one of {sorted(_PRBS_TAPS)}")
    if length < 2:
        raise ValueError("length must be >= 2")
    mask = (1 << order) - 1
    state = int(seed) & mask
    if state == 0:
        raise ValueError("PRBS seed must be non-zero")
    tap_a, tap_b = _PRBS_TAPS[order]
    out: list[str] = []
    for _ in range(length):
        out.append("1" if (state & 1) else "0")
        fb = ((state >> (order - tap_a)) ^ (state >> (order - tap_b))) & 1
        state = ((state >> 1) | (fb << (order - 1))) & mask
    return "".join(out)


class BitStreamSchedule:
    """Continuous (K_u(t), K_d(t)) switching schedule driven by a binary bit sequence."""

    def __init__(
        self,
        bits: str,
        ui_s: float,
        w_rise: SwitchingWeights,
        w_fall: SwitchingWeights,
    ) -> None:
        if len(bits) < 2 or any(ch not in ("0", "1") for ch in bits):
            raise ValueError("bits must contain at least 2 characters of '0' or '1'")
        if ui_s <= 0.0:
            raise ValueError("ui_s must be > 0")
        self.bits = bits
        self.ui_s = float(ui_s)
        self.w_rise = w_rise
        self.w_fall = w_fall
        self._init_is_high = bits[0] == "1"
        self._t_starts: list[float] = []
        self._is_rise: list[bool] = []
        for idx in range(1, len(bits)):
            if bits[idx] != bits[idx - 1]:
                self._t_starts.append(idx * self.ui_s)
                self._is_rise.append(bits[idx] == "1")

    def evaluate(self, t_s: float) -> tuple[float, float]:
        if not self._t_starts or t_s < self._t_starts[0]:
            return (1.0, 0.0) if self._init_is_high else (0.0, 1.0)
        pos = bisect.bisect_right(self._t_starts, t_s) - 1
        t_rel = t_s - self._t_starts[pos]
        if self._is_rise[pos]:
            return self.w_rise.evaluate(t_rel)
        return self.w_fall.evaluate(t_rel)


def solve_ibis_prbs_eye(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    bit_rate_gbps: float,
    bits: str | None = None,
    prbs_order: int = 7,
    n_bits: int = 63,
    warmup_bits: int = 7,
    corner: CornerName = "typ",
    z0_ohm: float = 50.0,
    delay_s: float = 0.5e-9,
    line_r_dc_ohm: float = 0.0,
    line_g_s: float = 0.0,
    series_r_ohm: float = 0.0,
    load_ohm: float = 1e6,
    load_v: float = 0.0,
    r_pkg_ohm: float = 0.0,
    l_pkg_h: float = 0.0,
    c_pkg_f: float = 0.0,
    c_comp_override_f: float | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    model_name: str | None = None,
    line_model: LineModelKind = "bergeron",
    line_spec: LineSpec | None = None,
    rlgc_sections: int | None = None,
    samples_per_ui: int = 32,
    v_threshold_v: float | None = None,
    max_eye_traces: int = 32,
    w_rise: SwitchingWeights | None = None,
    w_fall: SwitchingWeights | None = None,
) -> dict[str, Any]:
    """Simulate a nonlinear IBIS PRBS bit stream and extract eye-diagram metrics."""
    rate = _validate_real_nonneg(bit_rate_gbps, "bit_rate_gbps")
    if rate <= 0.0:
        raise ValueError("bit_rate_gbps must be > 0")
    if type(samples_per_ui) is not int or samples_per_ui < 8 or samples_per_ui > 128:
        raise ValueError("samples_per_ui must be an int in 8..128")
    if bits is None:
        if n_bits <= warmup_bits + 4:
            raise ValueError("n_bits must exceed warmup_bits + 4")
        bit_seq = generate_prbs_bits(prbs_order, n_bits)
    else:
        bit_seq = bits.strip()
        if len(bit_seq) <= warmup_bits + 4 or any(c not in ("0", "1") for c in bit_seq):
            raise ValueError("bits must be a 0/1 string longer than warmup_bits + 4")

    driver = _resolve_model_arg(driver_model, model_name)
    wr = w_rise if w_rise is not None else extract_ibis_switching_weights(driver, "rising", corner)
    wf = w_fall if w_fall is not None else extract_ibis_switching_weights(driver, "falling", corner)
    ui_s = 1.0e-9 / rate
    sched = BitStreamSchedule(bit_seq, ui_s, wr, wf)

    t_edge_min = max(
        min(float(wr.times_s[-1] - wr.times_s[0]), float(wf.times_s[-1] - wf.times_s[0])),
        1.0e-12,
    )
    target_dt = min(ui_s / samples_per_ui, max(t_edge_min / 8.0, 2.0e-12))
    if line_model == "bergeron" and delay_s > 0.0:
        target_dt = min(target_dt, 0.5 * delay_s)
    sub_per_sample = max(1, int(math.ceil((ui_s / samples_per_ui) / target_dt)))
    steps_per_ui = samples_per_ui * sub_per_sample
    dt = ui_s / steps_per_ui
    t_stop = len(bit_seq) * ui_s + max(delay_s, 0.0)

    raw = solve_ibis_transient(
        driver,
        edge="rising",
        corner=corner,
        z0_ohm=z0_ohm,
        delay_s=delay_s,
        line_r_dc_ohm=line_r_dc_ohm,
        line_g_s=line_g_s,
        series_r_ohm=series_r_ohm,
        load_ohm=load_ohm,
        load_v=load_v,
        r_pkg_ohm=r_pkg_ohm,
        l_pkg_h=l_pkg_h,
        c_pkg_f=c_pkg_f,
        c_comp_override_f=c_comp_override_f,
        receiver_model=receiver_model,
        receiver_model_name=receiver_model_name,
        line_model=line_model,
        line_spec=line_spec,
        rlgc_sections=rlgc_sections,
        dt_s=dt,
        t_stop_s=t_stop,
        t_pre_s=0.0,
        _weight_eval=sched.evaluate,
        _init_state_override="high" if bit_seq[0] == "1" else "low",
        _raw_output=True,
        _f_knee_override_hz=max(1.0e7, min(5.0e9, 0.5 / ui_s)),
    )
    times_s = np.asarray(raw["times_s"], dtype=float)
    v_rx = np.asarray(raw["v_rx_v"], dtype=float)
    v_hi_dc = float(raw["v_oh_dc_v"])
    v_lo_dc = float(raw["v_ol_dc_v"])
    v_swing = max(v_hi_dc - v_lo_dc, 1.0e-6)
    v_thr = 0.5 * (v_hi_dc + v_lo_dc) if v_threshold_v is None else float(v_threshold_v)

    # Align UI folding start to actual TX-to-RX delay (propagation + mean mid-edge offset).
    t_eval_start = delay_s + warmup_bits * ui_s
    i_start = int(np.searchsorted(times_s, t_eval_start, side="left"))
    t_post = times_s[i_start:]
    v_post = v_rx[i_start:]

    # Collect threshold crossings for DCD, jitter, and eye-centering.
    cross_times: list[float] = []
    cross_rising: list[bool] = []
    for k in range(len(v_post) - 1):
        va, vb = float(v_post[k]), float(v_post[k + 1])
        if (va < v_thr <= vb) or (va > v_thr >= vb):
            frac = (v_thr - va) / (vb - va) if vb != va else 0.0
            cross_times.append(float(t_post[k] + frac * (t_post[k + 1] - t_post[k])))
            cross_rising.append(vb > va)

    # Duty-cycle distortion: mean high-pulse duration minus integer UI count.
    dcd_errors_s: list[float] = []
    last_rise_t: float | None = None
    for tc, is_r in zip(cross_times, cross_rising, strict=True):
        if is_r:
            last_rise_t = tc
        elif last_rise_t is not None:
            dur = tc - last_rise_t
            n_ones = max(1, round(dur / ui_s))
            if abs(dur - n_ones * ui_s) < 0.45 * ui_s:
                dcd_errors_s.append((dur - n_ones * ui_s) / n_ones)
            last_rise_t = None
    dcd_ps = float(np.mean(dcd_errors_s) * 1.0e12) if dcd_errors_s else 0.0

    # Estimate mean crossing phase modulo UI so the folded eye opens around 0.5 UI.
    if cross_times:
        angles = np.array([2.0 * math.pi * ((tc - delay_s) % ui_s) / ui_s for tc in cross_times])
        mean_ang = math.atan2(float(np.mean(np.sin(angles))), float(np.mean(np.cos(angles))))
        edge_phase = (mean_ang / (2.0 * math.pi)) % 1.0
    else:
        edge_phase = 0.0

    # Build folded 1-UI traces starting at edge_phase (crossing sits at edges 0 & 1).
    n_ui_eval = len(bit_seq) - warmup_bits
    folded_traces: list[np.ndarray] = []
    folded_bits: list[str] = []
    t_fold0 = delay_s + edge_phase * ui_s
    for b_idx in range(warmup_bits, len(bit_seq)):
        t_ui0 = t_fold0 + b_idx * ui_s
        if t_ui0 + ui_s > float(times_s[-1]):
            break
        ph_t = t_ui0 + np.linspace(0.0, ui_s, samples_per_ui + 1)
        folded_traces.append(np.interp(ph_t, times_s, v_rx))
        folded_bits.append(bit_seq[b_idx])

    if not folded_traces:
        raise ValueError("Insufficient simulation duration to fold any post-warmup UI traces")

    tr_mat = np.vstack(folded_traces)
    bit_arr = np.array([1 if b == "1" else 0 for b in folded_bits], dtype=int)
    hi_rows = tr_mat[bit_arr == 1]
    lo_rows = tr_mat[bit_arr == 0]
    if hi_rows.size and lo_rows.size:
        openings = np.min(hi_rows, axis=0) - np.max(lo_rows, axis=0)
        max_open = float(np.max(openings))
        plateau = np.flatnonzero(openings >= max_open - 1.0e-6 * v_swing)
        best_col = int(plateau[len(plateau) // 2])
        eye_height_signed = max_open
    else:
        best_col = samples_per_ui // 2
        eye_height_signed = 0.0
    best_phase_ui = best_col / samples_per_ui
    eye_height_v = max(0.0, eye_height_signed)

    # Eye width and peak-to-peak jitter relative to the folded edge cluster centered at 0 / 1 UI.
    if len(cross_times) >= 2:
        edge_offsets = [
            (((tc - t_fold0) / ui_s) + 0.5) % 1.0 - 0.5 for tc in cross_times
        ]
        jitter_pp_ui = max(edge_offsets) - min(edge_offsets)
        eye_width_ui = max(0.0, 1.0 - jitter_pp_ui)
    else:
        eye_width_ui = 0.0
        jitter_pp_ui = 0.0

    # Clamp overshoot/undershoot relative to DC rail swing.
    v_overshoot_v = float(max(0.0, float(np.max(v_post)) - v_hi_dc))
    v_undershoot_v = float(max(0.0, v_lo_dc - float(np.min(v_post))))
    eye_open = bool(eye_height_signed > 0.0 and eye_width_ui > 0.0)
    kcl_passed = bool(raw["kcl_passed"])

    n_plot = min(max_eye_traces, len(folded_traces))
    plot_idx = np.linspace(0, len(folded_traces) - 1, n_plot, dtype=int) if n_plot > 0 else []
    phase_ui_grid = np.linspace(0.0, 1.0, samples_per_ui + 1).tolist()

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            f"IBIS_7_2_Nonlinear_PRBS_Eye_{line_model}"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"bit_rate={rate:.4g} Gbps, n_bits={len(bit_seq)}, "
            f"warmup={warmup_bits}, UI={ui_s * 1e12:.3g} ps",
            f"line_model={line_model}, Z0={z0_ohm:.3g} Ohm, delay={delay_s*1e9:.3g} ns",
            f"evaluated_uis={n_ui_eval}, folded_uis={len(folded_traces)}",
        ),
        failure_conditions=(
            "Deterministic PRBS-N only (random jitter and supply noise not injected)",
            "Skin-effect dispersion excluded in bergeron/rlgc (use lossy_causal)"
            if line_model != "lossy_causal"
            else "Foster RL fit valid up to ~5 GHz",
        ),
        confidence_level="verified" if kcl_passed else "unverified",
        conservation=ConservationAudit(
            checked=True,
            passed=kcl_passed,
            kcl_rel_error=float(raw["kcl_rel_error"]),
            tolerance=1e-8,
            notes=(f"max_kcl_residual_a={raw['max_kcl_residual_a']:.3e}",),
        ),
    )

    return seal_structured_dict(
        {
            "model": raw["model"],
            "bit_rate_gbps": float(rate),
            "ui_ps": float(ui_s * 1.0e12),
            "n_bits": len(bit_seq),
            "warmup_bits": warmup_bits,
            "folded_uis": len(folded_traces),
            "corner": corner,
            "line_model": line_model,
            "v_oh_dc_v": v_hi_dc,
            "v_ol_dc_v": v_lo_dc,
            "dc_swing_v": v_swing,
            "v_threshold_v": v_thr,
            "eye_open": eye_open,
            "eye_height_v": eye_height_v,
            "eye_height_signed_v": eye_height_signed,
            "eye_width_ui": float(eye_width_ui),
            "eye_width_ps": float(eye_width_ui * ui_s * 1.0e12),
            "best_sample_phase_ui": float(best_phase_ui),
            "peak_to_peak_jitter_ps": float(jitter_pp_ui * ui_s * 1.0e12),
            "duty_cycle_distortion_ps": dcd_ps,
            "v_overshoot_v": v_overshoot_v,
            "v_undershoot_v": v_undershoot_v,
            "max_kcl_residual_a": float(raw["max_kcl_residual_a"]),
            "foster_skin": raw["foster_skin"],
            "eye_phase_ui": phase_ui_grid,
            "eye_traces_v": [np.round(folded_traces[int(i)], 5).tolist() for i in plot_idx],
            "provenance": provenance.to_dict(),
        },
        build_payload(surface="cli"),
    )


def solve_board_ibis_prbs_eye(
    board: Any,
    net: str,
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    bit_rate_gbps: float,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    bits: str | None = None,
    prbs_order: int = 7,
    n_bits: int = 63,
    warmup_bits: int = 7,
    corner: CornerName = "typ",
    line_model: LineModelKind = "lossy_causal",
    series_r_ohm: float = 0.0,
    load_ohm: float = 1e6,
    load_v: float = 0.0,
    include_package: bool = True,
    temp_c: float = 20.0,
    samples_per_ui: int = 32,
    lane: Lane | None = None,
) -> dict[str, Any]:
    """Run nonlinear IBIS PRBS eye-diagram simulation on an extracted PCB net."""
    extracted_lane = build_lane(board, net) if lane is None else lane
    lp = _extract_lane_line_params(extracted_lane, temp_c)
    driver_spec, comp_spec, pin_entry, _notes = _resolve_doc_or_model(
        driver_model,
        model_name=model_name,
        component_name=component_name,
        pin_name=pin_name,
        signal_name=net,
    )
    rx_spec = None
    if receiver_model is not None:
        rx_spec, _, _, _ = _resolve_doc_or_model(receiver_model, model_name=receiver_model_name)
    r_pkg, l_pkg, c_pkg, _pkg_fb = (
        _resolve_package_rlc(comp_spec, pin_entry, corner)
        if include_package
        else (0.0, 0.0, 0.0, [])
    )
    res = solve_ibis_prbs_eye(
        driver_spec,
        bit_rate_gbps=bit_rate_gbps,
        bits=bits,
        prbs_order=prbs_order,
        n_bits=n_bits,
        warmup_bits=warmup_bits,
        corner=corner,
        z0_ohm=lp["z0_ohm"],
        delay_s=lp["delay_s"],
        line_r_dc_ohm=lp["r_trace_ohm"],
        series_r_ohm=float(series_r_ohm) + lp["r_series_resistor_ohm"],
        load_ohm=load_ohm,
        load_v=load_v,
        r_pkg_ohm=r_pkg,
        l_pkg_h=l_pkg,
        c_pkg_f=c_pkg,
        receiver_model=rx_spec,
        line_model=line_model,
        line_spec=lp["line_spec"],
        samples_per_ui=samples_per_ui,
    )
    return seal_structured_dict(
        {
            **res,
            "net": net,
            "lane_params": {k: v for k, v in lp.items() if k != "line_spec"},
        },
        build_payload(surface="cli"),
    )


def solve_board_ibis_coupled_transient(
    board: Any,
    aggressor_net: str,
    victim_net: str,
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    model_name: str | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    victim_mode: Literal["quiet_low", "quiet_high", "differential"] = "quiet_low",
    edge: EdgeKind = "rising",
    corner: CornerName = "typ",
    series_r_agg_ohm: float = 0.0,
    series_r_vic_ohm: float = 0.0,
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    temp_c: float = 20.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    max_spacing_mm: float = 3.0,
    min_overlap_mm: float = 0.5,
) -> dict[str, Any]:
    """Extract parallel coupled PCB pair (Z0e/Z0o/tde/tdo) and run nonlinear IBIS crosstalk."""
    from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry
    from eprjphys.solvers.si_crosstalk import _overlap
    from eprjphys.solvers.xs_field_2d import CrossSection2D, solve_cross_section

    if aggressor_net == victim_net:
        raise ValueError("aggressor_net and victim_net must be distinct nets")
    agg_segs = board.traces_on_net(aggressor_net)
    vic_segs = board.traces_on_net(victim_net)
    if not agg_segs or not vic_segs:
        raise ValueError(
            f"Both aggressor {aggressor_net!r} and victim {victim_net!r} must have routed traces"
        )

    best: tuple[float, float, Any, Any] | None = None
    for a in agg_segs:
        for b in vic_segs:
            if a.layer != b.layer:
                continue
            ov = _overlap(a, b)
            if ov is None:
                continue
            ov_len, gap_mm = float(ov[0]), float(ov[1])
            if ov_len < min_overlap_mm or gap_mm > max_spacing_mm:
                continue
            if best is None or ov_len > best[0]:
                best = (ov_len, gap_mm, a, b)

    if best is None:
        raise ValueError(
            f"No parallel coupled overlap found between {aggressor_net!r} and {victim_net!r} "
            f"(min_overlap_mm={min_overlap_mm}, max_spacing_mm={max_spacing_mm})"
        )

    ov_len_mm, gap_mm, seg_a, seg_b = best
    geom = _resolve_layer_transmission_geometry(board, seg_a.layer)
    h_mm = float(geom.h_mm)
    xs = CrossSection2D(
        width_mm=float(seg_a.width_mm),
        h_mm=h_mm,
        t_mm=float(geom.t_mm),
        er=float(geom.er),
        gap_mm=max(gap_mm, 0.01),
        partner_width_mm=float(seg_b.width_mm),
        upper_h_mm=float(geom.h2_mm) if geom.h2_mm else None,
    )
    sol = solve_cross_section(xs, resolution=5)
    l_mat = np.asarray(sol["l_h_m"], dtype=float)
    c_mat = np.asarray(sol["c_f_m"], dtype=float)
    l_self = 0.5 * (float(l_mat[0, 0]) + float(l_mat[1, 1]))
    c_self = 0.5 * (float(c_mat[0, 0]) + float(c_mat[1, 1]))
    l_mut = float(l_mat[0, 1])
    c_mut = float(c_mat[0, 1])  # Negative in Maxwell capacitance matrix.
    l_e, l_o = max(l_self + l_mut, 1e-12), max(l_self - l_mut, 1e-12)
    c_e, c_o = max(c_self + c_mut, 1e-15), max(c_self - c_mut, 1e-15)
    z0_even = math.sqrt(l_e / c_e)
    z0_odd = math.sqrt(l_o / c_o)
    len_m = ov_len_mm * 1.0e-3
    td_even = len_m * math.sqrt(l_e * c_e)
    td_odd = len_m * math.sqrt(l_o * c_o)

    driver_spec, _comp, _pin, _notes = _resolve_doc_or_model(
        driver_model, model_name=model_name, signal_name=aggressor_net
    )
    rx_spec = None
    if receiver_model is not None:
        rx_spec, _, _, _ = _resolve_doc_or_model(receiver_model, model_name=receiver_model_name)

    res = solve_ibis_coupled_transient(
        driver_spec,
        z0_even_ohm=z0_even,
        z0_odd_ohm=z0_odd,
        delay_even_s=td_even,
        delay_odd_s=td_odd,
        edge=edge,
        victim_mode=victim_mode,
        corner=corner,
        agg_series_r_ohm=series_r_agg_ohm,
        vic_series_r_ohm=series_r_vic_ohm,
        load_ohm=load_ohm,
        load_v=load_v,
        receiver_model=rx_spec,
        dt_s=dt_s,
        t_stop_s=t_stop_s,
    )
    return seal_structured_dict(
        {
            **res,
            "aggressor_net": aggressor_net,
            "victim_net": victim_net,
            "layer": seg_a.layer,
            "overlap_length_mm": ov_len_mm,
            "min_gap_mm": gap_mm,
            "temp_c": float(temp_c),
        },
        build_payload(surface="cli"),
    )


__all__ = [
    "BitStreamSchedule",
    "SwitchingWeights",
    "extract_ibis_switching_weights",
    "generate_prbs_bits",
    "solve_board_ibis_coupled_transient",
    "solve_board_ibis_prbs_eye",
    "solve_board_ibis_transient",
    "solve_ibis_coupled_transient",
    "solve_ibis_prbs_eye",
    "solve_ibis_transient",
    "synthesize_foster_skin_network",
]

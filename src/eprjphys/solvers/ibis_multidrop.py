"""Nonlinear IBIS multi-drop T-branch and daisy-chain fly-by transient solver.

Reuses the exact nonlinear IBIS I-V table evaluator and switching-weight extractor from
``ibis_transient`` / ``ibis_static`` and solves lossless Bergeron characteristic
traveling-wave networks for:
- ``solve_ibis_tbranch_transient``: driver + trunk -> central star/T junction -> M branches
  each terminated with ``(R_term to V_term) || C_load``.
- ``solve_ibis_flyby_transient``: driver -> Daisy-chain fly-by bus with intermediate shunt
  ``C_load || R_term`` taps.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.ibis_parser import IbisDocument, IbisModelSpec
from eprjphys.solvers.ibis_static import _eval_model_tables, solve_ibis_dc_operating_point
from eprjphys.solvers.ibis_transient import (
    CornerName,
    EdgeKind,
    _compute_waveform_metrics,
    _interp_history,
    _resolve_model_arg,
    extract_ibis_switching_weights,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class TLineBranch:
    """Lossless characteristic transmission-line segment."""

    name: str
    z0_ohm: float = 50.0
    delay_s: float = 0.25e-9

    def __post_init__(self) -> None:
        validate_positive_finite(self.z0_ohm, f"{self.name}.z0_ohm")
        if not (math.isfinite(self.delay_s) and self.delay_s > 0.0):
            raise ValueError(f"{self.name}.delay_s must be finite and > 0")


@dataclass(frozen=True, slots=True)
class DropReceiver:
    """Receiver termination and pin capacitance at a multi-drop tap or branch end."""

    name: str
    r_term_ohm: float = 1.0e6
    v_term_v: float = 0.0
    c_load_pf: float = 2.0

    def __post_init__(self) -> None:
        if not (math.isfinite(self.r_term_ohm) or math.isinf(self.r_term_ohm)):
            raise ValueError(f"{self.name}.r_term_ohm must be > 0 or inf")
        if self.r_term_ohm <= 0.0:
            raise ValueError(f"{self.name}.r_term_ohm must be > 0")
        if not math.isfinite(self.v_term_v):
            raise ValueError(f"{self.name}.v_term_v must be finite")
        if not (math.isfinite(self.c_load_pf) and self.c_load_pf >= 0.0):
            raise ValueError(f"{self.name}.c_load_pf must be finite and >= 0")

    @property
    def g_term_s(self) -> float:
        return 0.0 if math.isinf(self.r_term_ohm) else 1.0 / self.r_term_ohm

    @property
    def c_load_f(self) -> float:
        return self.c_load_pf * 1.0e-12


def _eval_driver_iv_and_g(
    driver: IbisModelSpec,
    corner: CornerName,
    v_pad: float,
    ku: float,
    kd: float,
) -> tuple[float, float]:
    """Return total nonlinear IBIS current leaving pad toward load (A) and dI/dV (S)."""
    # Note: IBIS convention has I_pullup/I_pulldown/I_clamp positive INTO device pad.
    i_pu, g_pu, _ = _eval_model_tables(driver, ("[Pullup]",), corner, v_pad)
    i_pd, g_pd, _ = _eval_model_tables(driver, ("[Pulldown]",), corner, v_pad)
    i_cl, g_cl, _ = _eval_model_tables(
        driver, ("[POWER Clamp]", "[GND Clamp]"), corner, v_pad
    )
    i_into = ku * i_pu + kd * i_pd + i_cl
    g_into = ku * g_pu + kd * g_pd + g_cl
    return float(i_into), float(g_into)


def _solve_driver_node(
    driver: IbisModelSpec,
    corner: CornerName,
    ku: float,
    kd: float,
    c_comp_f: float,
    dt_s: float,
    v_prev: float,
    v_thev: float,
    r_thev_ohm: float,
    *,
    max_iter: int = 30,
) -> tuple[float, float]:
    """Solve nonlinear IBIS driver pad KCL via damped Newton iteration.

    Returns ``(v_pad, i_leaving_pad_a)``.
    """
    g_thev = 1.0 / r_thev_ohm
    g_c = c_comp_f / dt_s
    v = v_prev
    for _ in range(max_iter):
        i_into, g_into = _eval_driver_iv_and_g(driver, corner, v, ku, kd)
        # KCL: i_into(v) + c_comp*(v - v_prev)/dt + (v - v_thev)/r_thev = 0
        res = i_into + g_c * (v - v_prev) + g_thev * (v - v_thev)
        jac = g_into + g_c + g_thev
        if abs(res) < 1.0e-11:
            break
        if abs(jac) < 1.0e-18:
            break
        step = max(-1.5, min(1.5, -res / jac))
        v += step
    i_leave = (v - v_thev) * g_thev
    return float(v), float(i_leave)


def solve_ibis_tbranch_transient(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    trunk: TLineBranch,
    branches: Sequence[tuple[TLineBranch, DropReceiver]],
    edge: EdgeKind = "rising",
    corner: CornerName = "typ",
    series_r_ohm: float = 0.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Simulate a nonlinear IBIS driver into a trunk splitting into M T/star branches."""
    if not branches:
        raise ValueError("branches must contain at least one (TLineBranch, DropReceiver) pair")
    if not (math.isfinite(series_r_ohm) and series_r_ohm >= 0.0):
        raise ValueError("series_r_ohm must be finite and >= 0")

    driver = _resolve_model_arg(driver_model, model_name)
    weights = extract_ibis_switching_weights(driver, edge, corner)
    c_comp = float(driver.effective_c_comp_f(corner) or 0.0)
    t_edge = max(float(weights.times_s[-1] - weights.times_s[0]), 0.05e-9)

    min_delay = min([trunk.delay_s] + [b.delay_s for b, _ in branches])
    max_total_delay = trunk.delay_s + max(b.delay_s for b, _ in branches)
    dt = (
        float(dt_s)
        if dt_s is not None
        else max(1.0e-12, min(t_edge / 20.0, min_delay / 10.0))
    )
    t_stop = (
        float(t_stop_s)
        if t_stop_s is not None
        else (t_edge + 6.0 * max_total_delay + 1.0e-9)
    )
    n_steps = int(math.ceil(t_stop / dt))
    if n_steps > 20000:
        raise ValueError(f"Step count {n_steps} exceeds 20000; increase dt_s or reduce t_stop_s")
    times = np.arange(n_steps + 1, dtype=float) * dt

    # Parallel DC load equivalent for initial/final operating points.
    g_eq = sum(rx.g_term_s for _, rx in branches)
    if g_eq > 0.0:
        v_eq = sum(rx.g_term_s * rx.v_term_v for _, rx in branches) / g_eq
        r_eq = 1.0 / g_eq
    else:
        v_eq = 0.0
        r_eq = float("inf")
    dc_op = solve_ibis_dc_operating_point(
        driver, corner=corner, load_ohm=r_eq, load_v=v_eq, series_r_ohm=series_r_ohm
    )
    init_state = "low" if edge == "rising" else "high"
    final_state = "high" if init_state == "low" else "low"
    v_drv_init = float(dc_op["states"][init_state]["pad_v"])
    v_junc_init = float(dc_op["states"][init_state]["rx_v"])
    v_rx_final = float(dc_op["states"][final_state]["rx_v"])
    i_dc_init = float(dc_op["states"][init_state]["line_current_a"])

    m = len(branches)
    # Traveling-wave history buffers: B(t) = V(t) + Z0 * I_into_line(t)
    # Trunk: index 0 = driver end, index 1 = junction end
    b_trk_drv_to_j = np.full(n_steps + 1, v_junc_init + trunk.z0_ohm * i_dc_init, dtype=float)
    b_trk_j_to_drv = np.full(n_steps + 1, v_junc_init - trunk.z0_ohm * i_dc_init, dtype=float)

    b_br_j_to_rx: list[np.ndarray] = []
    b_br_rx_to_j: list[np.ndarray] = []
    v_rx_hist: list[np.ndarray] = []
    for br, rx in branches:
        i_br_dc = (v_junc_init - rx.v_term_v) * rx.g_term_s
        b_br_j_to_rx.append(np.full(n_steps + 1, v_junc_init + br.z0_ohm * i_br_dc, dtype=float))
        b_br_rx_to_j.append(np.full(n_steps + 1, v_junc_init - br.z0_ohm * i_br_dc, dtype=float))
        v_rx_hist.append(np.full(n_steps + 1, v_junc_init, dtype=float))

    v_drv_hist = np.full(n_steps + 1, v_drv_init, dtype=float)
    v_junc_hist = np.full(n_steps + 1, v_junc_init, dtype=float)

    lag_trk = trunk.delay_s / dt
    lags_br = [b.delay_s / dt for b, _ in branches]
    g_junc_tot = (1.0 / trunk.z0_ohm) + sum(1.0 / b.z0_ohm for b, _ in branches)
    r_drv_thev = series_r_ohm + trunk.z0_ohm

    for k in range(1, n_steps + 1):
        t_now = float(times[k])
        ku_now, kd_now = weights.evaluate(t_now)

        # 1. Driver node (nonlinear IBIS + C_comp + R_series + trunk Z0)
        v_inc_drv = _interp_history(b_trk_j_to_drv, k - lag_trk)
        v_drv, i_drv_to_trk = _solve_driver_node(
            driver, corner, ku_now, kd_now, c_comp, dt, v_drv_hist[k - 1], v_inc_drv, r_drv_thev
        )
        v_drv_hist[k] = v_drv
        v_trk_drv = v_drv - series_r_ohm * i_drv_to_trk
        b_trk_drv_to_j[k] = v_trk_drv + trunk.z0_ohm * i_drv_to_trk

        # 2. Central star/T junction node (exact linear Bergeron KCL)
        v_inc_j_trk = _interp_history(b_trk_drv_to_j, k - lag_trk)
        num = v_inc_j_trk / trunk.z0_ohm
        v_inc_j_brs: list[float] = []
        for idx, (br, _) in enumerate(branches):
            vb = _interp_history(b_br_rx_to_j[idx], k - lags_br[idx])
            v_inc_j_brs.append(vb)
            num += vb / br.z0_ohm
        v_j = num / g_junc_tot
        v_junc_hist[k] = v_j
        i_j_to_trk = (v_j - v_inc_j_trk) / trunk.z0_ohm
        b_trk_j_to_drv[k] = v_j + trunk.z0_ohm * i_j_to_trk

        for idx, (br, _) in enumerate(branches):
            i_j_to_br = (v_j - v_inc_j_brs[idx]) / br.z0_ohm
            b_br_j_to_rx[idx][k] = v_j + br.z0_ohm * i_j_to_br

        # 3. Each branch receiver node (R_term to V_term || C_load)
        for idx, (br, rx) in enumerate(branches):
            v_inc_rx = _interp_history(b_br_j_to_rx[idx], k - lags_br[idx])
            g_line = 1.0 / br.z0_ohm
            g_cap = rx.c_load_f / dt
            v_rx = (
                g_line * v_inc_rx + rx.g_term_s * rx.v_term_v + g_cap * v_rx_hist[idx][k - 1]
            ) / (g_line + rx.g_term_s + g_cap)
            v_rx_hist[idx][k] = v_rx
            i_rx_to_br = (v_rx - v_inc_rx) * g_line
            b_br_rx_to_j[idx][k] = v_rx + br.z0_ohm * i_rx_to_br

    stride = max(1, times.size // 400)
    branch_results: list[dict[str, Any]] = []
    for idx, (br, rx) in enumerate(branches):
        metrics = _compute_waveform_metrics(
            times,
            v_rx_hist[idx],
            v_junc_init,
            v_rx_final,
            edge,
            z0_ohm=br.z0_ohm,
            r_out_ohm=None,
            series_r_ohm=series_r_ohm,
        )
        branch_results.append(
            {
                "name": rx.name,
                "branch_name": br.name,
                "metrics": metrics,
                "v_rx_v": v_rx_hist[idx][::stride].tolist(),
            }
        )

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Lossless_Bergeron_MultiDrop_TBranch_Nonlinear_IBIS",
        material_basis="user_override",
        validity_bounds=(
            f"n_branches={m}, dt_s={dt:.3e}, series_r_ohm={series_r_ohm}",
            "Lossless trunk and branch segments with exact KCL junction reflection",
        ),
        failure_conditions=(
            "High-loss dispersive FR-4 lines above ~5 GHz (use RLGC/Foster RL for skin loss)",
            "Mutual crosstalk between tightly coupled parallel stubs",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "topology": "t_branch",
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "edge": edge,
        "corner": corner,
        "dt_s": dt,
        "times_s": times[::stride].tolist(),
        "v_driver_v": v_drv_hist[::stride].tolist(),
        "v_junction_v": v_junc_hist[::stride].tolist(),
        "branches": branch_results,
        "provenance": provenance,
    }


def solve_ibis_flyby_transient(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    segments: Sequence[TLineBranch],
    drops: Sequence[DropReceiver],
    edge: EdgeKind = "rising",
    corner: CornerName = "typ",
    series_r_ohm: float = 0.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Simulate a nonlinear IBIS driver driving a daisy-chain fly-by bus."""
    if not segments or len(segments) != len(drops):
        raise ValueError("segments and drops must be non-empty and have equal length")
    if not (math.isfinite(series_r_ohm) and series_r_ohm >= 0.0):
        raise ValueError("series_r_ohm must be finite and >= 0")

    driver = _resolve_model_arg(driver_model, model_name)
    weights = extract_ibis_switching_weights(driver, edge, corner)
    c_comp = float(driver.effective_c_comp_f(corner) or 0.0)
    t_edge = max(float(weights.times_s[-1] - weights.times_s[0]), 0.05e-9)

    n_seg = len(segments)
    min_delay = min(s.delay_s for s in segments)
    tot_delay = sum(s.delay_s for s in segments)
    dt = (
        float(dt_s)
        if dt_s is not None
        else max(1.0e-12, min(t_edge / 20.0, min_delay / 10.0))
    )
    t_stop = (
        float(t_stop_s) if t_stop_s is not None else (t_edge + 6.0 * tot_delay + 1.0e-9)
    )
    n_steps = int(math.ceil(t_stop / dt))
    if n_steps > 20000:
        raise ValueError(f"Step count {n_steps} exceeds 20000; increase dt_s or reduce t_stop_s")
    times = np.arange(n_steps + 1, dtype=float) * dt

    g_eq = sum(rx.g_term_s for rx in drops)
    if g_eq > 0.0:
        v_eq = sum(rx.g_term_s * rx.v_term_v for rx in drops) / g_eq
        r_eq = 1.0 / g_eq
    else:
        v_eq = 0.0
        r_eq = float("inf")
    dc_op = solve_ibis_dc_operating_point(
        driver, corner=corner, load_ohm=r_eq, load_v=v_eq, series_r_ohm=series_r_ohm
    )
    init_state = "low" if edge == "rising" else "high"
    final_state = "high" if init_state == "low" else "low"
    v_drv_init = float(dc_op["states"][init_state]["pad_v"])
    v_bus_init = float(dc_op["states"][init_state]["rx_v"])
    v_rx_final = float(dc_op["states"][final_state]["rx_v"])

    # Compute DC steady-state segment currents (tail-to-head cumulative sum).
    i_seg_dc = np.zeros(n_seg, dtype=float)
    acc_i = 0.0
    for idx in range(n_seg - 1, -1, -1):
        acc_i += (v_bus_init - drops[idx].v_term_v) * drops[idx].g_term_s
        i_seg_dc[idx] = acc_i

    b_fwd = [
        np.full(n_steps + 1, v_bus_init + segments[idx].z0_ohm * i_seg_dc[idx], dtype=float)
        for idx in range(n_seg)
    ]
    b_rev = [
        np.full(n_steps + 1, v_bus_init - segments[idx].z0_ohm * i_seg_dc[idx], dtype=float)
        for idx in range(n_seg)
    ]
    v_drv_hist = np.full(n_steps + 1, v_drv_init, dtype=float)
    v_drops = [np.full(n_steps + 1, v_bus_init, dtype=float) for _ in range(n_seg)]

    lags = [s.delay_s / dt for s in segments]
    r_drv_thev = series_r_ohm + segments[0].z0_ohm

    for k in range(1, n_steps + 1):
        t_now = float(times[k])
        ku_now, kd_now = weights.evaluate(t_now)

        # 1. Driver node
        v_inc_drv = _interp_history(b_rev[0], k - lags[0])
        v_drv, i_drv = _solve_driver_node(
            driver, corner, ku_now, kd_now, c_comp, dt, v_drv_hist[k - 1], v_inc_drv, r_drv_thev
        )
        v_drv_hist[k] = v_drv
        v_tx = v_drv - series_r_ohm * i_drv
        b_fwd[0][k] = v_tx + segments[0].z0_ohm * i_drv

        # 2. Fly-by intermediate taps & final receiver node
        for idx in range(n_seg):
            seg_l = segments[idx]
            rx = drops[idx]
            g_l = 1.0 / seg_l.z0_ohm
            v_inc_l = _interp_history(b_fwd[idx], k - lags[idx])
            g_cap = rx.c_load_f / dt
            num = g_l * v_inc_l + rx.g_term_s * rx.v_term_v + g_cap * v_drops[idx][k - 1]
            den = g_l + rx.g_term_s + g_cap
            has_next = idx + 1 < n_seg
            if has_next:
                seg_r = segments[idx + 1]
                g_r = 1.0 / seg_r.z0_ohm
                v_inc_r = _interp_history(b_rev[idx + 1], k - lags[idx + 1])
                num += g_r * v_inc_r
                den += g_r
            v_k = num / den
            v_drops[idx][k] = v_k
            # Update reverse wave on left segment
            i_to_l = (v_k - v_inc_l) * g_l
            b_rev[idx][k] = v_k + seg_l.z0_ohm * i_to_l
            # Update forward wave on right segment
            if has_next:
                seg_r = segments[idx + 1]
                i_to_r = (v_k - v_inc_r) / seg_r.z0_ohm
                b_fwd[idx + 1][k] = v_k + seg_r.z0_ohm * i_to_r

    stride = max(1, times.size // 400)
    drop_results: list[dict[str, Any]] = []
    for idx, rx in enumerate(drops):
        metrics = _compute_waveform_metrics(
            times,
            v_drops[idx],
            v_bus_init,
            v_rx_final,
            edge,
            z0_ohm=segments[idx].z0_ohm,
            r_out_ohm=None,
            series_r_ohm=series_r_ohm,
        )
        drop_results.append(
            {
                "name": rx.name,
                "metrics": metrics,
                "v_rx_v": v_drops[idx][::stride].tolist(),
            }
        )

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Lossless_Bergeron_FlyBy_DaisyChain_Nonlinear_IBIS",
        material_basis="user_override",
        validity_bounds=(
            f"n_drops={n_seg}, dt_s={dt:.3e}, series_r_ohm={series_r_ohm}",
            "Lossless daisy-chain segments with lumped shunt C_load || R_term at each drop",
        ),
        failure_conditions=(
            "Stub inductance between bus trunk and receiver bond pad not modeled",
            "High-frequency dielectric/skin attenuation excluded",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "topology": "fly_by",
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "edge": edge,
        "corner": corner,
        "dt_s": dt,
        "times_s": times[::stride].tolist(),
        "v_driver_v": v_drv_hist[::stride].tolist(),
        "drops": drop_results,
        "provenance": provenance,
    }


__all__ = [
    "DropReceiver",
    "TLineBranch",
    "solve_ibis_flyby_transient",
    "solve_ibis_tbranch_transient",
]

"""Power-aware IBIS Simultaneous Switching Noise (SSN) & rail-bounce solver.

Models ``n_aggressors`` identical simultaneously switching IBIS drivers plus one
quiet victim driver sharing lumped package/PCB supply-rail parasitics
``(R_vdd, L_vdd, R_gnd, L_gnd)`` and on-package decoupling capacitance ``C_pkg``.

At every Backward Euler time step, the 4-node nonlinear system
``[v_dd_die, v_ss_die, v_aggr_pad, v_victim_pad]`` is solved with a damped Newton
iteration and exact analytical Jacobian. Driver ``[Pullup]``, ``[Pulldown]``,
``[POWER Clamp]``, and ``[GND Clamp]`` tables are evaluated relative to the dynamic
die rails ``(v_ss_die(t), v_dd_die(t))`` so rail droop and ground bounce naturally
self-limit switching current and inject noise onto the quiet victim output.
"""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.ibis_parser import IbisDocument, IbisModelSpec
from eprjphys.solvers.ibis_static import _eval_iv_table
from eprjphys.solvers.ibis_transient import (
    CornerName,
    EdgeKind,
    _resolve_model_arg,
    extract_ibis_switching_weights,
)
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)


def _eval_power_aware_driver(
    model: IbisModelSpec,
    corner: CornerName,
    v_dd_die: float,
    v_ss_die: float,
    v_pad: float,
    ku: float,
    kd: float,
) -> tuple[float, float, float, float, float, float]:
    """Return power-aware currents (into-pad A) and partial derivatives w.r.t. rails/pad.

    Returns ``(i_upper, i_lower, diu_dvdd, diu_dvpad, dil_dvss, dil_dvpad)`` where
    ``i_upper`` is the sum of ``ku * I_pullup + I_power_clamp`` (flows out of ``v_dd_die``
    when negative) and ``i_lower`` is ``kd * I_pulldown + I_gnd_clamp`` (flows into
    ``v_ss_die`` when positive).
    """
    i_upper = 0.0
    diu_dvdd = 0.0
    diu_dvpad = 0.0
    if model.pullup is not None and ku != 0.0:
        i_pu, g_pu = _eval_iv_table(model.pullup, corner, v_dd_die - v_pad, upper_branch=True)
        i_upper += ku * i_pu
        diu_dvdd += ku * g_pu
        diu_dvpad -= ku * g_pu
    if model.power_clamp is not None:
        i_pc, g_pc = _eval_iv_table(
            model.power_clamp, corner, v_dd_die - v_pad, upper_branch=True
        )
        i_upper += i_pc
        diu_dvdd += g_pc
        diu_dvpad -= g_pc

    i_lower = 0.0
    dil_dvss = 0.0
    dil_dvpad = 0.0
    if model.pulldown is not None and kd != 0.0:
        i_pd, g_pd = _eval_iv_table(model.pulldown, corner, v_pad - v_ss_die, upper_branch=False)
        i_lower += kd * i_pd
        dil_dvss -= kd * g_pd
        dil_dvpad += kd * g_pd
    if model.gnd_clamp is not None:
        i_gc, g_gc = _eval_iv_table(model.gnd_clamp, corner, v_pad - v_ss_die, upper_branch=False)
        i_lower += i_gc
        dil_dvss -= g_gc
        dil_dvpad += g_gc

    return i_upper, i_lower, diu_dvdd, diu_dvpad, dil_dvss, dil_dvpad


def _solve_newton_step(
    *,
    driver: IbisModelSpec,
    corner: CornerName,
    n_aggr: int,
    ku_a: float,
    kd_a: float,
    ku_v: float,
    kd_v: float,
    v_dd_nom: float,
    r_vdd: float,
    l_vdd: float,
    r_gnd: float,
    l_gnd: float,
    c_pkg: float,
    c_load: float,
    g_load: float,
    v_term: float,
    dt: float,
    i_vdd_prev: float,
    i_gnd_prev: float,
    v_dd_prev: float,
    v_ss_prev: float,
    v_a_prev: float,
    v_v_prev: float,
    x_init: np.ndarray,
    is_dc: bool = False,
) -> tuple[np.ndarray, float, float, float]:
    """Solve 4x4 nonlinear KCL at one step via damped Newton; returns (x, i_vdd, i_gnd, res)."""
    ideal_vdd = r_vdd == 0.0 and (is_dc or l_vdd == 0.0)
    ideal_gnd = r_gnd == 0.0 and (is_dc or l_gnd == 0.0)

    if is_dc:
        g_vdd = 0.0 if ideal_vdd else 1.0 / r_vdd
        g_gnd = 0.0 if ideal_gnd else 1.0 / r_gnd
        g_cp = 0.0
        g_cl = 0.0
        i_vdd_hist = 0.0
        i_gnd_hist = 0.0
    else:
        g_vdd = 0.0 if ideal_vdd else 1.0 / (r_vdd + l_vdd / dt)
        g_gnd = 0.0 if ideal_gnd else 1.0 / (r_gnd + l_gnd / dt)
        g_cp = c_pkg / dt
        g_cl = c_load / dt
        i_vdd_hist = 0.0 if ideal_vdd else g_vdd * (l_vdd / dt) * i_vdd_prev
        i_gnd_hist = 0.0 if ideal_gnd else g_gnd * (l_gnd / dt) * i_gnd_prev

    v_diff_prev = v_dd_prev - v_ss_prev
    x = x_init.copy()
    if ideal_vdd:
        x[0] = v_dd_nom
    if ideal_gnd:
        x[1] = 0.0

    def eval_res_jac(vec: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
        v_dd, v_ss, v_a, v_v = float(vec[0]), float(vec[1]), float(vec[2]), float(vec[3])
        iu_a, il_a, diu_dd_a, diu_pa, dil_ss_a, dil_pa = _eval_power_aware_driver(
            driver, corner, v_dd, v_ss, v_a, ku_a, kd_a
        )
        iu_v, il_v, diu_dd_v, diu_pv, dil_ss_v, dil_pv = _eval_power_aware_driver(
            driver, corner, v_dd, v_ss, v_v, ku_v, kd_v
        )
        i_cp = g_cp * ((v_dd - v_ss) - v_diff_prev)
        i_vdd = (
            -(n_aggr * iu_a + iu_v) + i_cp
            if ideal_vdd
            else g_vdd * (v_dd_nom - v_dd) + i_vdd_hist
        )
        i_gnd = (
            (n_aggr * il_a + il_v) + i_cp
            if ideal_gnd
            else g_gnd * v_ss + i_gnd_hist
        )

        f = np.zeros(4, dtype=float)
        jac = np.zeros((4, 4), dtype=float)

        # Row 0: die VDD node KCL
        if ideal_vdd:
            f[0] = v_dd - v_dd_nom
            jac[0, 0] = 1.0
        else:
            f[0] = i_vdd - i_cp + n_aggr * iu_a + iu_v
            jac[0, 0] = -g_vdd - g_cp + n_aggr * diu_dd_a + diu_dd_v
            jac[0, 1] = g_cp
            jac[0, 2] = n_aggr * diu_pa
            jac[0, 3] = diu_pv

        # Row 1: die GND (VSS) node KCL
        if ideal_gnd:
            f[1] = v_ss
            jac[1, 1] = 1.0
        else:
            f[1] = i_cp + n_aggr * il_a + il_v - i_gnd
            jac[1, 0] = g_cp
            jac[1, 1] = -g_cp + n_aggr * dil_ss_a + dil_ss_v - g_gnd
            jac[1, 2] = n_aggr * dil_pa
            jac[1, 3] = dil_pv

        # Row 2: aggressor pad KCL
        f[2] = iu_a + il_a + g_load * (v_a - v_term) + g_cl * (v_a - v_a_prev)
        jac[2, 0] = diu_dd_a
        jac[2, 1] = dil_ss_a
        jac[2, 2] = diu_pa + dil_pa + g_load + g_cl

        # Row 3: quiet victim pad KCL
        f[3] = iu_v + il_v + g_load * (v_v - v_term) + g_cl * (v_v - v_v_prev)
        jac[3, 0] = diu_dd_v
        jac[3, 1] = dil_ss_v
        jac[3, 3] = diu_pv + dil_pv + g_load + g_cl

        return f, jac, float(i_vdd), float(i_gnd)

    res_norm = float("inf")
    i_vdd_out = 0.0
    i_gnd_out = 0.0
    for _ in range(40):
        f, jac, i_vdd_out, i_gnd_out = eval_res_jac(x)
        res_norm = float(np.max(np.abs(f)))
        if res_norm < 1.0e-12:
            break
        # Regularize slightly if singular in high-impedance clamps
        try:
            dx = np.linalg.solve(jac, -f)
        except np.linalg.LinAlgError:
            dx = np.linalg.lstsq(jac, -f, rcond=None)[0]
        # Backtracking line search for robust convergence on stiff nonlinear tables.
        step = 1.0
        for _ls in range(12):
            cand = x + step * dx
            if ideal_vdd:
                cand[0] = v_dd_nom
            if ideal_gnd:
                cand[1] = 0.0
            f_c, _, _, _ = eval_res_jac(cand)
            if float(np.max(np.abs(f_c))) < res_norm:
                x = cand
                break
            step *= 0.5
        else:
            x = x + step * dx
    f, _, i_vdd_out, i_gnd_out = eval_res_jac(x)
    res_norm = float(np.max(np.abs(f)))
    return x, i_vdd_out, i_gnd_out, res_norm


def simulate_ibis_ssn_bounce(
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    n_aggressors: int = 4,
    edge: EdgeKind = "falling",
    victim_state: Literal["low", "high"] = "low",
    corner: CornerName = "typ",
    r_vdd_ohm: float = 0.05,
    l_vdd_nh: float = 1.5,
    r_gnd_ohm: float = 0.05,
    l_gnd_nh: float = 1.5,
    c_pkg_nf: float = 0.2,
    r_load_ohm: float = 50.0,
    v_term_v: float = 0.0,
    c_load_pf: float = 5.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Simulate power-aware simultaneous switching noise (SSN) and quiet-victim glitch."""
    if n_aggressors < 1 or n_aggressors > 64:
        raise ValueError("n_aggressors must be in 1..64")
    if victim_state not in ("low", "high"):
        raise ValueError("victim_state must be 'low' or 'high'")
    for name, val in (
        ("r_vdd_ohm", r_vdd_ohm),
        ("l_vdd_nh", l_vdd_nh),
        ("r_gnd_ohm", r_gnd_ohm),
        ("l_gnd_nh", l_gnd_nh),
        ("c_pkg_nf", c_pkg_nf),
        ("c_load_pf", c_load_pf),
    ):
        if not (math.isfinite(val) and val >= 0.0):
            raise ValueError(f"{name} must be finite and >= 0")
    validate_positive_finite(r_load_ohm, "r_load_ohm")
    if not math.isfinite(v_term_v):
        raise ValueError("v_term_v must be finite")

    driver = _resolve_model_arg(driver_model, model_name)
    weights = extract_ibis_switching_weights(driver, edge, corner)
    v_dd_nom = float(driver.reference_voltage("[Pullup]", corner))
    c_comp_f = float(driver.effective_c_comp_f(corner) or 0.0)
    c_tot_load = (float(c_load_pf) * 1.0e-12) + c_comp_f
    g_load = 1.0 / float(r_load_ohm)
    l_vdd = float(l_vdd_nh) * 1.0e-9
    l_gnd = float(l_gnd_nh) * 1.0e-9
    c_pkg = float(c_pkg_nf) * 1.0e-9

    t_edge = max(float(weights.times_s[-1] - weights.times_s[0]), 0.1e-9)
    dt = float(dt_s) if dt_s is not None else max(1.0e-12, t_edge / 40.0)
    t_stop = float(t_stop_s) if t_stop_s is not None else (3.5 * t_edge + 2.0e-9)
    n_steps = int(math.ceil(t_stop / dt))
    if n_steps > 10000:
        raise ValueError(f"Step count {n_steps} exceeds 10000; increase dt_s or reduce t_stop_s")
    times = np.arange(n_steps + 1, dtype=float) * dt

    ku0, kd0 = weights.evaluate(0.0)
    ku_v, kd_v = (1.0, 0.0) if victim_state == "high" else (0.0, 1.0)
    x_guess = np.array([v_dd_nom, 0.0, v_dd_nom * ku0, v_dd_nom * ku_v], dtype=float)

    x_dc, i_vdd_dc, i_gnd_dc, res_dc = _solve_newton_step(
        driver=driver,
        corner=corner,
        n_aggr=n_aggressors,
        ku_a=ku0,
        kd_a=kd0,
        ku_v=ku_v,
        kd_v=kd_v,
        v_dd_nom=v_dd_nom,
        r_vdd=float(r_vdd_ohm),
        l_vdd=l_vdd,
        r_gnd=float(r_gnd_ohm),
        l_gnd=l_gnd,
        c_pkg=c_pkg,
        c_load=c_tot_load,
        g_load=g_load,
        v_term=float(v_term_v),
        dt=dt,
        i_vdd_prev=0.0,
        i_gnd_prev=0.0,
        v_dd_prev=v_dd_nom,
        v_ss_prev=0.0,
        v_a_prev=v_dd_nom * ku0,
        v_v_prev=v_dd_nom * ku_v,
        x_init=x_guess,
        is_dc=True,
    )

    v_dd_hist = np.zeros(n_steps + 1, dtype=float)
    v_ss_hist = np.zeros(n_steps + 1, dtype=float)
    v_a_hist = np.zeros(n_steps + 1, dtype=float)
    v_v_hist = np.zeros(n_steps + 1, dtype=float)
    i_vdd_hist = np.zeros(n_steps + 1, dtype=float)
    i_gnd_hist = np.zeros(n_steps + 1, dtype=float)

    v_dd_hist[0], v_ss_hist[0], v_a_hist[0], v_v_hist[0] = x_dc
    i_vdd_hist[0] = i_vdd_dc
    i_gnd_hist[0] = i_gnd_dc
    max_kcl = res_dc

    x_cur = x_dc.copy()
    i_vdd_cur = i_vdd_dc
    i_gnd_cur = i_gnd_dc

    for n in range(1, n_steps + 1):
        ku_n, kd_n = weights.evaluate(float(times[n]))
        x_cur, i_vdd_cur, i_gnd_cur, r_n = _solve_newton_step(
            driver=driver,
            corner=corner,
            n_aggr=n_aggressors,
            ku_a=ku_n,
            kd_a=kd_n,
            ku_v=ku_v,
            kd_v=kd_v,
            v_dd_nom=v_dd_nom,
            r_vdd=float(r_vdd_ohm),
            l_vdd=l_vdd,
            r_gnd=float(r_gnd_ohm),
            l_gnd=l_gnd,
            c_pkg=c_pkg,
            c_load=c_tot_load,
            g_load=g_load,
            v_term=float(v_term_v),
            dt=dt,
            i_vdd_prev=i_vdd_cur,
            i_gnd_prev=i_gnd_cur,
            v_dd_prev=v_dd_hist[n - 1],
            v_ss_prev=v_ss_hist[n - 1],
            v_a_prev=v_a_hist[n - 1],
            v_v_prev=v_v_hist[n - 1],
            x_init=x_cur,
            is_dc=False,
        )
        v_dd_hist[n], v_ss_hist[n], v_a_hist[n], v_v_hist[n] = x_cur
        i_vdd_hist[n] = i_vdd_cur
        i_gnd_hist[n] = i_gnd_cur
        max_kcl = max(max_kcl, r_n)

    max_gnd_bounce_v = float(np.max(np.abs(v_ss_hist)))
    max_vdd_droop_v = float(np.max(v_dd_nom - v_dd_hist))
    quiet_victim_peak_glitch_v = float(np.max(np.abs(v_v_hist - v_v_hist[0])))
    peak_total_rail_current_a = float(max(np.max(np.abs(i_vdd_hist)), np.max(np.abs(i_gnd_hist))))
    stride = max(1, (n_steps + 1) // 250)

    audit = ConservationAudit(
        checked=True,
        passed=bool(max_kcl < 1.0e-9),
        kcl_rel_error=float(max_kcl),
        max_interior_residual=float(max_kcl),
        tolerance=1.0e-9,
        notes=(f"n_aggressors={n_aggressors}, victim_state={victim_state}",),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Power_Aware_IBIS_4Node_Backward_Euler_Damped_Newton_Rail_Bounce"
        ),
        material_basis="user_ibis_plus_lumped_pkg_rlc",
        validity_bounds=(
            f"n_aggressors={n_aggressors}, edge={edge}, corner={corner}",
            f"R_gnd={r_gnd_ohm} ohm, L_gnd={l_gnd_nh} nH, C_pkg={c_pkg_nf} nF",
            "Lumped package-PDN rail model without board transmission-line coupling",
        ),
        failure_conditions=(
            "Extreme rail collapse driving IBIS tables far outside tabulated voltage range",
            "Multi-tap PCB return-path plane resonance not captured in single lumped RLC",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "n_aggressors": int(n_aggressors),
        "edge": edge,
        "victim_state": victim_state,
        "corner": corner,
        "v_dd_nom_v": v_dd_nom,
        "max_gnd_bounce_v": max_gnd_bounce_v,
        "max_vdd_droop_v": max_vdd_droop_v,
        "quiet_victim_peak_glitch_v": quiet_victim_peak_glitch_v,
        "peak_total_rail_current_a": peak_total_rail_current_a,
        "max_kcl_residual_a": float(max_kcl),
        "times_ns": (times[::stride] * 1.0e9).tolist(),
        "v_dd_die_v": v_dd_hist[::stride].tolist(),
        "v_gnd_die_v": v_ss_hist[::stride].tolist(),
        "v_aggr_pad_v": v_a_hist[::stride].tolist(),
        "v_victim_pad_v": v_v_hist[::stride].tolist(),
        "provenance": provenance,
    }


__all__ = ["simulate_ibis_ssn_bounce"]

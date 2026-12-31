"""Real-board 3D transient anisotropic PCB voxelizer (Backward Euler / CN + SSOR-PCG).

Supports explicit component/region heat sources, ``step`` / ``pulse`` /
``cooling`` / ``piecewise`` waveforms, arbitrary ``t_init_c``, both
``backward_euler`` and ``crank_nicolson`` time integration (matching actual
solver and provenance), per-step convergence & cancellation checks, exact
discrete transient energy balance (including stored thermal energy), and
time-step halving verification.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse

from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    VALID_TIME_SCHEMES,
    VALID_WAVEFORMS,
    build_case_spec,
    build_net_aware_3d_masks,
    build_thermal_voxel_conductances,
    compute_hotspot_summary,
    compute_stackup_z_geometry,
    compute_thermal_voxel_capacitance,
    enforce_memory_budget,
    extract_comparison_regions,
    normalize_copper_stackup,
    resolve_board_input,
    validate_and_rasterize_heat_sources,
    _require_finite_real,
    _require_nonneg_finite,
    _require_positive_finite,
)
from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    assemble_structured_3d_fvm_conductance,
    pcg_solve,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def _waveform_interval_scales(
    waveform: str,
    t_end_s: float,
    n_steps: int,
    *,
    duty_cycle: float | None = None,
    t_on_s: float | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
) -> list[float]:
    wf = str(waveform).strip().lower()
    if wf not in VALID_WAVEFORMS:
        raise InputValidationError(
            f"Unsupported waveform {waveform!r}; expected one of {sorted(VALID_WAVEFORMS)}",
            error_code="INVALID_WAVEFORM",
        )
    dt = t_end_s / n_steps

    if wf == "step":
        return [1.0] * n_steps
    if wf == "cooling":
        return [0.0] * n_steps

    if wf == "pulse":
        if t_on_s is not None:
            ton = _require_nonneg_finite(t_on_s, "t_on_s", error_code="INVALID_WAVEFORM")
            if ton > t_end_s + 1e-12:
                raise InputValidationError(
                    f"t_on_s ({ton}) cannot exceed t_end_s ({t_end_s})",
                    error_code="INVALID_WAVEFORM",
                )
        elif duty_cycle is not None:
            dc = _require_nonneg_finite(duty_cycle, "duty_cycle", error_code="INVALID_WAVEFORM")
            if dc > 1.0:
                raise InputValidationError(
                    f"duty_cycle must be in [0, 1], got {dc}",
                    error_code="INVALID_WAVEFORM",
                )
            ton = dc * t_end_s
        else:
            ton = 0.5 * t_end_s

        scales: list[float] = []
        for k in range(n_steps):
            ta = k * dt
            tb = (k + 1) * dt
            ov = max(0.0, min(tb, ton) - max(ta, 0.0))
            scales.append(ov / dt)
        return scales

    # piecewise
    if not segments or isinstance(segments, (str, bytes, Mapping)):
        raise InputValidationError(
            "piecewise waveform requires a non-empty list of {t_start_s, t_end_s, scale} segments",
            error_code="INVALID_WAVEFORM",
        )
    parsed_segs: list[tuple[float, float, float]] = []
    for idx, seg in enumerate(segments):
        if not isinstance(seg, Mapping):
            raise InputValidationError(
                f"segments[{idx}] must be a dict",
                error_code="INVALID_WAVEFORM",
            )
        sa = _require_nonneg_finite(seg.get("t_start_s"), f"segments[{idx}].t_start_s", error_code="INVALID_WAVEFORM")
        sb = _require_nonneg_finite(seg.get("t_end_s"), f"segments[{idx}].t_end_s", error_code="INVALID_WAVEFORM")
        sc = _require_nonneg_finite(seg.get("scale"), f"segments[{idx}].scale", error_code="INVALID_WAVEFORM")
        if sb <= sa:
            raise InputValidationError(
                f"segments[{idx}] requires t_end_s > t_start_s",
                error_code="INVALID_WAVEFORM",
            )
        parsed_segs.append((sa, sb, sc))

    scales_pw: list[float] = []
    for k in range(n_steps):
        ta = k * dt
        tb = (k + 1) * dt
        acc = 0.0
        for sa, sb, sc in parsed_segs:
            ov = max(0.0, min(tb, sb) - max(ta, sa))
            acc += sc * ov
        scales_pw.append(acc / dt)
    return scales_pw


def solve_board_voxel_3d_transient(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
    power_w: float = 3.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
    h_conv_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    t_amb_c: float = 25.0,
    t_init_c: float | None = None,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    rho_cp_cu: float = 3.45e6,
    rho_cp_fr4: float = 1.8e6,
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    waveform: str = "step",
    duty_cycle: float | None = None,
    t_on_s: float | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
    time_scheme: str = "backward_euler",
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
    energy_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    time_step_check: bool = False,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Run real-board 3D transient thermal simulation with pours/holes/vias."""
    t_start = time.perf_counter()
    check_solver_cancelled()

    wf = str(waveform).strip().lower()
    scheme = str(time_scheme).strip().lower()
    if scheme not in VALID_TIME_SCHEMES:
        raise InputValidationError(
            f"Unsupported time_scheme {time_scheme!r}; expected one of {sorted(VALID_TIME_SCHEMES)}",
            error_code="INVALID_TIME_SCHEME",
        )
    if isinstance(n_steps, bool) or not isinstance(n_steps, int) or n_steps < 1:
        raise InputValidationError(
            f"n_steps must be an integer >= 1, got {n_steps!r}",
            error_code="INVALID_TIME_STEPS",
        )
    t_end_val = _require_positive_finite(t_end_s, "t_end_s", error_code="INVALID_TIME_END")
    h_top = _require_nonneg_finite(
        h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k, "h_top_w_m2k"
    )
    h_bot = _require_nonneg_finite(
        h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k, "h_bot_w_m2k"
    )
    t_amb = _require_finite_real(t_amb_c, "t_amb_c")
    t_init = t_amb if t_init_c is None else _require_finite_real(t_init_c, "t_init_c")
    k_cu_val = _require_positive_finite(k_cu, "k_cu")
    k_xy_val = _require_positive_finite(k_fr4_xy, "k_fr4_xy")
    k_z_val = _require_positive_finite(k_fr4_z, "k_fr4_z")
    rcp_cu_val = _require_positive_finite(rho_cp_cu, "rho_cp_cu")
    rcp_fr4_val = _require_positive_finite(rho_cp_fr4, "rho_cp_fr4")
    cu_scale = _require_positive_finite(copper_thickness_scale, "copper_thickness_scale")
    lin_tol = _require_positive_finite(linear_tol, "linear_tol")

    interval_scales = _waveform_interval_scales(
        wf,
        t_end_val,
        n_steps,
        duty_cycle=duty_cycle,
        t_on_s=t_on_s,
        segments=segments,
    )

    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "t_end_s": t_end_val,
        "n_steps": n_steps,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "t_amb_c": t_amb,
        "t_init_c": t_init,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "rho_cp_cu": rcp_cu_val,
        "rho_cp_fr4": rcp_fr4_val,
        "copper_thickness_scale": cu_scale,
        "waveform": wf,
        "time_scheme": scheme,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    t0 = time.perf_counter()
    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    cu_layers, x0, y0, lx_mm, ly_mm, lz_mm = normalize_copper_stackup(board)
    nz = len(cu_layers)
    t_load = time.perf_counter() - t0

    nx_eff, ny_eff, budget_warnings = enforce_memory_budget(
        nx,
        ny,
        nz,
        workflow="transient_thermal",
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        n_steps=n_steps,
    )

    t1 = time.perf_counter()
    masks = build_net_aware_3d_masks(board, cu_layers, x0, y0, lx_mm, ly_mm, nx_eff, ny_eff)
    cu_mask = masks.cu_mask
    via_mask = masks.via_mask
    cu_frac = float(np.mean(cu_mask))
    t_vox = time.perf_counter() - t1

    hs_res = validate_and_rasterize_heat_sources(
        board,
        cu_layers,
        x0,
        y0,
        lx_mm,
        ly_mm,
        nx_eff,
        ny_eff,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        power_w=power_w,
        demo_synthetic=demo_synthetic,
        allow_empty=(wf == "cooling"),
    )
    warnings = list(dict.fromkeys([*budget_warnings, *masks.warnings, *hs_res.warnings]))

    dx = (lx_mm * 1e-3) / nx_eff
    dy = (ly_mm * 1e-3) / ny_eff
    z_geom = compute_stackup_z_geometry(
        board, cu_layers, lz_mm, copper_thickness_scale=cu_scale
    )
    g_x, g_y, g_z, g_top, g_bot, _, _ = build_thermal_voxel_conductances(
        masks,
        z_geom,
        dx,
        dy,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        h_top=h_top,
        h_bot=h_bot,
    )
    c_arr = compute_thermal_voxel_capacitance(
        masks,
        z_geom,
        dx,
        dy,
        rho_cp_cu=rcp_cu_val,
        rho_cp_fr4=rcp_fr4_val,
    )

    n = nx_eff * ny_eff * nz
    idx_grid = np.arange(n, dtype=np.int64).reshape((nz, ny_eff, nx_eff))
    g_mat = assemble_structured_3d_fvm_conductance(
        g_x, g_y, g_z, g_top=g_top, g_bot=g_bot
    )
    top_ids = idx_grid[nz - 1, :, :].ravel()
    bot_ids = idx_grid[0, :, :].ravel()

    q_base = hs_res.rhs_3d.ravel()
    p_base = float(np.sum(q_base))
    dt = t_end_val / n_steps
    c_vec = c_arr.ravel()
    c_mat = sparse.diags(c_vec, 0, format="csc")

    if scheme == "backward_euler":
        lhs = (c_mat + dt * g_mat).tocsc()
        lhs_rannacher = None
        rhs_prev_op = None
        rannacher_steps = 0
    else:
        lhs = (c_mat + 0.5 * dt * g_mat).tocsc()
        lhs_rannacher = (c_mat + 0.5 * dt * g_mat).tocsc()
        rhs_prev_op = (c_mat - 0.5 * dt * g_mat).tocsc()
        # Rannacher (1984) startup: replace initial steps with 2 Backward Euler
        # half-steps of dt/2 to damp stiff Nyquist oscillations on step/initial jumps.
        rannacher_steps = 2 if n_steps >= 4 else 1

    temp0 = np.full(n, t_init - t_amb, dtype=np.float64)
    temp = temp0.copy()
    e_conv = 0.0
    e_in = 0.0
    t_curve_c: list[float] = []
    z_th_curve: list[float] = []
    times_s: list[float] = []
    total_iters = 0
    max_pcg_res = 0.0
    all_steps_converged = True

    def _q_conv(theta_vec: np.ndarray) -> float:
        return float(
            np.sum(g_top.ravel() * theta_vec[top_ids])
            + np.sum(g_bot.ravel() * theta_vec[bot_ids])
        )

    t_solve0 = time.perf_counter()
    for step_idx in range(n_steps):
        check_solver_cancelled()
        scale_k = interval_scales[step_idx]
        q_step = scale_k * q_base
        if scheme == "backward_euler":
            rhs = c_vec * temp + dt * q_step
            sr = pcg_solve(lhs, rhs, tol=lin_tol, max_iter=linear_max_iter, precond="ssor")
            total_iters += sr.iterations
            max_pcg_res = max(max_pcg_res, float(sr.rel_residual))
            if not sr.converged:
                all_steps_converged = False
            temp_next = sr.x
            e_conv += dt * _q_conv(temp_next)
            e_in += dt * scale_k * p_base
            temp = temp_next
        elif step_idx < rannacher_steps:
            assert lhs_rannacher is not None
            dt_half = 0.5 * dt
            for _ in range(2):
                rhs = c_vec * temp + dt_half * q_step
                sr = pcg_solve(lhs_rannacher, rhs, tol=lin_tol, max_iter=linear_max_iter, precond="ssor")
                total_iters += sr.iterations
                max_pcg_res = max(max_pcg_res, float(sr.rel_residual))
                if not sr.converged:
                    all_steps_converged = False
                temp = sr.x
                e_conv += dt_half * _q_conv(temp)
                e_in += dt_half * scale_k * p_base
        else:
            assert rhs_prev_op is not None
            rhs = rhs_prev_op @ temp + dt * q_step
            sr = pcg_solve(lhs, rhs, tol=lin_tol, max_iter=linear_max_iter, precond="ssor")
            total_iters += sr.iterations
            max_pcg_res = max(max_pcg_res, float(sr.rel_residual))
            if not sr.converged:
                all_steps_converged = False
            temp_next = sr.x
            e_conv += 0.5 * dt * (_q_conv(temp) + _q_conv(temp_next))
            e_in += dt * scale_k * p_base
            temp = temp_next

        pk = float(np.max(temp))
        t_curve_c.append(t_amb + pk)
        z_th_curve.append((pk / p_base) if p_base > 0.0 else 0.0)
        times_s.append((step_idx + 1) * dt)
    t_solve = time.perf_counter() - t_solve0

    e_stored = float(np.dot(c_vec, temp - temp0))
    energy_denom = max(abs(e_in), abs(e_stored), abs(e_conv), 1e-30)
    if e_in == 0.0 and e_stored == 0.0 and e_conv == 0.0:
        energy_err_rel = 0.0
    else:
        energy_err_rel = float(abs((e_stored + e_conv) - e_in) / energy_denom)

    # Monotonicity is physically meaningful for step heating from <= t_amb or pure cooling from >= t_amb
    if wf == "step" and t_init <= t_amb + 1e-12:
        monotone = all(t_curve_c[i] <= t_curve_c[i + 1] + 1e-9 for i in range(len(t_curve_c) - 1))
        monotone_ok = monotone
    elif wf == "cooling" and p_base == 0.0 and t_init >= t_amb - 1e-12:
        monotone = all(t_curve_c[i] >= t_curve_c[i + 1] - 1e-9 for i in range(len(t_curve_c) - 1))
        monotone_ok = monotone
    else:
        monotone = all(t_curve_c[i] <= t_curve_c[i + 1] + 1e-9 for i in range(len(t_curve_c) - 1))
        monotone_ok = True

    if not all_steps_converged:
        warnings.append("linear_solver_non_converged")

    ok = bool(all_steps_converged and energy_err_rel < energy_rel_tol and monotone_ok)

    dt_3d_end = temp.reshape((nz, ny_eff, nx_eff))
    peak_voxel, hotspot_mm, hotspot_region = compute_hotspot_summary(
        dt_3d_end, board, cu_layers, x0, y0, lx_mm, ly_mm, lz_mm, z_geom=z_geom
    )

    if not ok:
        conf_level = "unverified"
    elif hs_res.source_mode == "demo_synthetic" or "low_precision_opt_in_applied" in warnings:
        conf_level = "screen_only"
    else:
        conf_level = "verified"

    case_spec = build_case_spec(
        workflow="transient_thermal",
        board=board,
        board_meta=board_meta,
        cu_layers=cu_layers,
        x0=x0,
        y0=y0,
        lx_mm=lx_mm,
        ly_mm=ly_mm,
        nx=nx_eff,
        ny=ny_eff,
        nz=nz,
        heat_sources=hs_res.heat_sources_resolved,
        t_amb_c=t_amb,
        t_init_c=t_init,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
        k_cu=k_cu_val,
        k_fr4_xy=k_xy_val,
        k_fr4_z=k_z_val,
        rho_cp_cu=rcp_cu_val,
        rho_cp_fr4=rcp_fr4_val,
        copper_thickness_scale=cu_scale,
        material_basis=material_basis,
        waveform_kind=wf,
        t_end_s=t_end_val,
        n_steps=n_steps,
        t_on_s=t_on_s,
        duty_cycle=duty_cycle,
        segments=None if segments is None else [dict(s) for s in segments],
        time_scheme=scheme,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        linear_tol=lin_tol,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        comparison_regions=comparison_regions,
    ).to_dict()

    applied_params = {
        "nx": nx_eff,
        "ny": ny_eff,
        "nz": nz,
        "total_power_w": hs_res.total_power_w,
        "t_end_s": t_end_val,
        "n_steps": n_steps,
        "dt_s": dt,
        "waveform": wf,
        "time_scheme": scheme,
        "t_amb_c": t_amb,
        "t_init_c": t_init,
        "h_top_w_m2k": h_top,
        "h_bot_w_m2k": h_bot,
        "k_cu": k_cu_val,
        "k_fr4_xy": k_xy_val,
        "k_fr4_z": k_z_val,
        "rho_cp_cu": rcp_cu_val,
        "rho_cp_fr4": rcp_fr4_val,
        "copper_thickness_scale": cu_scale,
        "source_mode": hs_res.source_mode,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    gov_eq = (
        "3D_RealBoard_Transient_Voxel_BackwardEuler_SSOR_PCG"
        if scheme == "backward_euler"
        else "3D_RealBoard_Transient_Voxel_CrankNicolson_SSOR_PCG"
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=gov_eq,
        material_basis=material_basis,
        validity_bounds=(
            f"grid={nx_eff}x{ny_eff}x{nz}, scheme={scheme}, waveform={wf}",
            f"T_end={t_curve_c[-1]:.1f} C, Zth={z_th_curve[-1]:.2f} K/W, E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "Homogenized layer-voxel transient thermal model; omits radiation and package Tj",
        ),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "converged": bool(all_steps_converged),
        "energy_err_rel": float(energy_err_rel),
        "monotone": bool(monotone),
        "e_stored_j": float(e_stored),
        "e_conv_j": float(e_conv),
        "e_in_j": float(e_in),
    }

    out: dict[str, Any] = {
        "board": board_meta["filename"],
        "grid": [nx_eff, ny_eff, nz],
        "cu_voxel_fraction": cu_frac,
        "mapped_components": hs_res.mapped_components,
        "source_mode": hs_res.source_mode,
        "heat_sources": hs_res.heat_sources_resolved,
        "heat_source_footprint_mm2": hs_res.heat_source_footprint_mm2,
        "applied_source_area_mm2": hs_res.applied_source_area_mm2,
        "requested_power_w": hs_res.requested_power_w,
        "mapped_power_w": hs_res.mapped_power_w,
        "unmapped_power_w": hs_res.unmapped_power_w,
        "total_power_w": hs_res.total_power_w,
        "waveform": wf,
        "time_scheme": scheme,
        "times_s": times_s,
        "t_end_max_c": float(t_curve_c[-1]),
        "z_th_end_k_w": float(z_th_curve[-1]),
        "t_curve_c": t_curve_c,
        "z_th_curve_k_w": z_th_curve,
        "e_stored_j": float(e_stored),
        "e_conv_j": float(e_conv),
        "e_in_j": float(e_in),
        "energy_err_rel": energy_err_rel,
        "monotone": bool(monotone),
        "converged": bool(all_steps_converged),
        "pcg_res": float(max_pcg_res),
        "avg_pcg_iters": float(total_iters / n_steps),
        "peak_voxel": peak_voxel,
        "hotspot_mm": hotspot_mm,
        "hotspot_region": hotspot_region,
        "warnings": warnings,
        "stage_timings_s": {
            "load_and_stackup": round(t_load, 6),
            "voxel_masks": round(t_vox, 6),
            "time_integration": round(t_solve, 6),
            "total": round(time.perf_counter() - t_start, 6),
        },
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": case_spec,
        "provenance": prov,
    }
    if comparison_regions is not None:
        out["regions"] = extract_comparison_regions(
            comparison_regions,
            cu_layers,
            x0,
            y0,
            lx_mm,
            ly_mm,
            nx_eff,
            ny_eff,
            dt_3d=dt_3d_end,
        )

    if time_step_check:
        out["time_step_halving"] = check_transient_time_step_halving(
            board_path,
            nx=nx_eff,
            ny=ny_eff,
            power_w=power_w,
            t_end_s=t_end_val,
            n_steps=n_steps,
            h_conv_w_m2k=h_conv_w_m2k,
            h_top_w_m2k=h_top,
            h_bot_w_m2k=h_bot,
            t_amb_c=t_amb,
            t_init_c=t_init,
            k_cu=k_cu_val,
            k_fr4_xy=k_xy_val,
            k_fr4_z=k_z_val,
            rho_cp_cu=rcp_cu_val,
            rho_cp_fr4=rcp_fr4_val,
            copper_thickness_scale=cu_scale,
            component_powers_w=component_powers_w,
            heat_sources=heat_sources,
            demo_synthetic=demo_synthetic,
            waveform=wf,
            duty_cycle=duty_cycle,
            t_on_s=t_on_s,
            segments=segments,
            time_scheme=scheme,
            linear_tol=lin_tol,
            linear_max_iter=linear_max_iter,
            energy_rel_tol=energy_rel_tol,
            memory_budget_mb=memory_budget_mb,
            low_precision_opt_in=low_precision_opt_in,
            comparison_regions=comparison_regions,
            board_sha256=board_meta["file_sha256"],
            board_filename=board_meta["filename"],
            board_index=board_index,
            coarse_result=out,
        )

    return out


def check_transient_time_step_halving(
    board_path: str | Path | Any,
    *,
    nx: int = 16,
    ny: int = 16,
    power_w: float = 3.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
    coarse_result: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Compare transient solution at dt = t_end_s / n_steps against dt/2 (2 * n_steps)."""
    c_res = coarse_result or solve_board_voxel_3d_transient(
        board_path,
        nx=nx,
        ny=ny,
        power_w=power_w,
        t_end_s=t_end_s,
        n_steps=n_steps,
        time_step_check=False,
        **kwargs,
    )
    f_res = solve_board_voxel_3d_transient(
        board_path,
        nx=nx,
        ny=ny,
        power_w=power_w,
        t_end_s=t_end_s,
        n_steps=2 * n_steps,
        time_step_check=False,
        **kwargs,
    )
    t_amb = float(c_res["applied_params"]["t_amb_c"])
    c_peak = max(c_res["t_curve_c"])
    f_peak = max(f_res["t_curve_c"])
    peak_diff = abs(f_peak - c_peak)
    final_diff = abs(f_res["t_end_max_c"] - c_res["t_end_max_c"])
    rel_diff = final_diff / max(abs(f_res["t_end_max_c"] - t_amb), 1e-12)
    return {
        "n_steps_coarse": int(n_steps),
        "n_steps_fine": int(2 * n_steps),
        "dt_s": float(t_end_s / n_steps),
        "dt_half_s": float(t_end_s / (2 * n_steps)),
        "coarse_t_end_c": float(c_res["t_end_max_c"]),
        "fine_t_end_c": float(f_res["t_end_max_c"]),
        "peak_temp_diff_c": float(peak_diff),
        "final_temp_diff_c": float(final_diff),
        "rel_diff": float(rel_diff),
        "coarse_energy_err_rel": float(c_res["energy_err_rel"]),
        "fine_energy_err_rel": float(f_res["energy_err_rel"]),
        "both_converged": bool(c_res["converged"] and f_res["converged"]),
    }

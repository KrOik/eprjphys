"""Bounded transient board studies (Backward Euler & Crank-Nicolson + Rannacher).

The caller owns geometry and power resolution.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from eprjphys.solvers.dc_ir_25d import CachedDCIRModel
from eprjphys.solvers.loop_ir import build_return_model
from eprjphys.solvers.multiphysics_core.contracts import ConservationAudit, PhysicsProvenance
from eprjphys.solvers.multiphysics_core.convergence import evaluate_refinement_series


def _validate_real_range(value: Any, name: str, low: float, high: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not (low <= value <= high):
        raise ValueError(f"{name} 需在 {low} 到 {high} 之间")
    return float(value)


def time_grid(spec: Mapping[str, Any]) -> list[float]:
    """End each phase exactly at its event, even when dt does not divide it."""
    if not isinstance(spec, Mapping):
        raise ValueError("瞬态需指定波形与时间参数 (s)")
    waveform = spec.get("waveform", "pulse")
    if waveform == "pwm":
        if set(spec) != {"waveform", "period_s", "duty_cycle", "cycles", "dt_s"}:
            raise ValueError("PWM 瞬态需指定 period_s、duty_cycle、cycles 和 dt_s")
        period_s = _validate_real_range(spec["period_s"], "period_s", 0.001, 86400.0)
        duty_cycle = float(spec["duty_cycle"])
        if (
            type(spec["duty_cycle"]) not in (int, float)
            or not math.isfinite(duty_cycle)
            or not (0.0 < duty_cycle <= 1.0)
        ):
            raise ValueError("duty_cycle 需在 (0, 1] 之间")
        cycles = spec["cycles"]
        if type(cycles) is not int or not (1 <= cycles <= 120):
            raise ValueError("cycles 需为 1 到 120 之间的整数")
        dt = _validate_real_range(spec["dt_s"], "dt_s", 0.001, 86400.0)
        on_len = period_s * duty_cycle
        off_len = period_s - on_len
        if on_len < 1.0e-6 or (0.0 < off_len < 1.0e-6):
            raise ValueError("PWM 导通与关断相位均需不少于 1e-6 s")
        times = [0.0]
        for c_idx in range(cycles):
            t_start = c_idx * period_s
            for seg_start, length in ((t_start, on_len), (t_start + on_len, off_len)):
                if length <= 1.0e-12:
                    continue
                count = math.ceil(length / dt - 1e-12)
                if count + len(times) > 121:
                    raise ValueError("瞬态最多 120 步，请增大时间步长或减少周期数")
                times.extend(seg_start + i * dt for i in range(1, count))
                times.append(seg_start + length)
        return times

    allowed_pulse = {"heat_s", "cool_s", "dt_s"}
    if waveform != "pulse" or (set(spec) - {"waveform"}) != allowed_pulse:
        raise ValueError("瞬态需指定 heat_s、cool_s 和 dt_s (s)")
    heat = _validate_real_range(spec["heat_s"], "heat_s", 0.001, 86400.0)
    cool = _validate_real_range(spec["cool_s"], "cool_s", 0.0, 86400.0)
    dt = _validate_real_range(spec["dt_s"], "dt_s", 0.001, 86400.0)
    if 0 < cool < 0.001:
        raise ValueError("冷却时间为 0 或至少 0.001 s")
    times = [0.0]
    for length in (heat, cool):
        count = math.ceil(length / dt - 1e-12)
        if count + len(times) > 121:
            raise ValueError("瞬态最多 120 步，请增大时间步长或缩短时长")
        if length:
            start = times[-1]
            times.extend(start + i * dt for i in range(1, count))
            times.append(start + length)
    return times


def _pwm_power_scale(period_s: float, duty_cycle: float) -> Callable[[float], float]:
    on_s = period_s * duty_cycle

    def _scale(t: float) -> float:
        if t <= 0.0 or duty_cycle >= 1.0 - 1.0e-12:
            return 1.0
        t_ratio = t / period_s
        cycle_idx = max(0, math.ceil(t_ratio - 4.0 * math.ulp(max(t_ratio, 1.0))) - 1)
        phase = t - cycle_idx * period_s
        return 1.0 if phase <= on_s + 4.0 * math.ulp(max(t, period_s)) else 0.0

    return _scale


def _parse_junction_capacitance(raw: Any) -> float | dict[str, float]:
    if raw is None:
        return 0.0
    if isinstance(raw, Mapping):
        out: dict[str, float] = {}
        for k, v in raw.items():
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0.0:
                raise ValueError(f"器件 {k!r} 的结热容必须为非负有限数 (J/K)")
            out[str(k)] = float(v)
        return out
    if type(raw) not in (int, float) or not math.isfinite(raw) or raw < 0.0:
        raise ValueError("junction_capacitance_j_per_k 必须为非负有限数 (J/K)")
    return float(raw)


def playback(data, build, grid, layers, ambient, sources, dc, *, board=None):
    if data.get("mesh_check"):
        raise ValueError(
            "瞬态不支持自适应网格复核，请关闭网格复核（可使用 time_step_check 复核时间步长）"
        )
    time_scheme = data.get("time_scheme", "backward_euler")
    if time_scheme not in ("backward_euler", "crank_nicolson"):
        raise ValueError("time_scheme 仅支持 'backward_euler' 或 'crank_nicolson'")
    time_step_check = data.get("time_step_check", False)
    if not isinstance(time_step_check, bool):
        raise ValueError("time_step_check 必须为布尔值")
    estimate_pkg_capacitance = data.get("estimate_pkg_capacitance", False)
    if not isinstance(estimate_pkg_capacitance, bool):
        raise ValueError("estimate_pkg_capacitance 必须为布尔值")
    junc_cap = _parse_junction_capacitance(data.get("junction_capacitance_j_per_k", 0.0))

    if dc is not None and board is None:
        raise ValueError("瞬态焦耳热耦合需要提供板级几何对象 (board)")

    if (
        isinstance(ambient, bool)
        or not isinstance(ambient, (int, float))
        or not math.isfinite(ambient)
        or ambient <= -273.15
    ):
        raise ValueError("ambient 必须为绝对零度以上的有限实数 (°C)")
    spec = data["transient"]
    times = time_grid(spec)
    watts = math.fsum(s.power_w for s in sources)
    if dc is None:
        if not math.isfinite(watts) or watts <= 0:
            raise ValueError("请指定正的器件耗散功率 (W)")
    else:
        if not math.isfinite(watts) or watts < 0:
            raise ValueError("器件耗散功率必须为非负有限数 (W)")

    nx, ny = len(grid.x_coords_mm), len(grid.y_coords_mm)
    if nx * ny * len(layers) * len(times) > 2_000_000:
        raise ValueError("瞬态场超过 200 万采样点，请增大步长或使用较粗网格")

    if spec.get("waveform") == "pwm":
        active_on_s = float(spec["period_s"]) * float(spec["duty_cycle"]) * int(spec["cycles"])
        power_scale_fn = _pwm_power_scale(float(spec["period_s"]), float(spec["duty_cycle"]))
    else:
        heat = float(spec["heat_s"])
        active_on_s = heat

        def power_scale_fn(t: float, h: float = heat) -> float:
            return float(t <= h)

    model = build()

    rail: CachedDCIRModel | None = None
    extra_dc_models: tuple[CachedDCIRModel, ...] = ()
    return_net: str | None = None
    if dc is not None:
        dc_cfg = dict(dc)
        include_ground = bool(dc_cfg.pop("include_loop_gnd", False))
        ground_net = dc_cfg.pop("gnd_net", None)
        rail = CachedDCIRModel.from_board(
            board,
            **dc_cfg,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            max_grid_cells=grid.max_grid_cells,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
        if include_ground:
            ir0 = rail.solve_with_temperature(temp_c=ambient)
            path, ground = build_return_model(
                board,
                power=ir0,
                **dc_cfg,
                gnd_net=ground_net,
                max_grid_cells=grid.max_grid_cells,
            )
            return_net = path.net
            extra_dc_models = (ground,)

    trajectory = model.solve_transient(
        time_points_s=times,
        power_scale=power_scale_fn,
        junction_capacitance_j_per_k=junc_cap,
        estimate_pkg_capacitance=estimate_pkg_capacitance,
        time_scheme=time_scheme,
        dc_model=rail,
        extra_dc_models=extra_dc_models,
        max_et_iter=6,
        et_tol_c=0.05,
        record_snapshots=True,
        top_n_hotspots=0,
        rad_max_iter=32,
        rad_tol_c=1e-5,
    )
    if (
        len(trajectory.snapshots) != len(times) - 1
        or not np.isfinite(trajectory.peak_temp_c).all()
        or not np.isfinite(trajectory.total_power_w).all()
    ):
        raise ValueError("温度或功率序列不完整")
    frames = []
    residual_j = 0.0
    # Integrate the actual RHS, C*dT/dt, and boundary fluxes independently.
    # Ambient already includes face, edge, sink and package flux; don't add them twice.
    energy: dict[str, list[float]] = {k: [0.0] for k in ("input_j", "stored_j", "rejected_j")}
    if dc is not None:
        energy["joule_j"] = [0.0]
        energy["ground_joule_j"] = [0.0]
    for i, step in enumerate(trajectory.snapshots, 1):
        if not step.boundary_converged:
            raise ValueError(f"{times[i]:g} s 热边界未收敛，请缩短时间步长并检查功耗")
        dt = times[i] - times[i - 1]
        residual_j += step.heat_balance_error_w * dt
        boundary_w = step.ambient_heat_w + math.fsum(step.clamp_heat_w)
        step_pairs: list[tuple[str, float]] = [
            ("input_j", step.total_power_w),
            ("stored_j", step.storage_heat_w),
            ("rejected_j", boundary_w),
        ]
        if dc is not None:
            step_pairs.append(("joule_j", step.joule_power_w))
            step_pairs.append(("ground_joule_j", step.ground_joule_power_w))
        for key, power in step_pairs:
            if not math.isfinite(power):
                raise ValueError(f"{times[i]:g} s 热收支存在非有限值")
            energy[key].append(energy[key][-1] + dt * power)
        field = step.peak_map_c if step.peak_map_c is not None else step.temperature_c
        if not np.isfinite(field).all():
            raise ValueError(f"{times[i]:g} s 温度场无效")
        frames.append(
            [
                dict(layer=name, temp_c=arr.ravel().round(5).tolist())
                for name, arr in zip(layers, field, strict=True)
            ]
        )

    expected_dev_j = watts * active_on_s
    total_in_j = energy["input_j"][-1]
    tolerance_j = max(1e-7, total_in_j * 0.001)
    if not math.isfinite(residual_j) or residual_j > tolerance_j:
        raise ValueError("瞬态能量收支误差过大，请核对热源或减小时间步长")
    if dc is None and not math.isclose(total_in_j, expected_dev_j, rel_tol=1e-8, abs_tol=1e-12):
        raise ValueError("瞬态能量收支误差过大，请核对热源或减小时间步长")

    time_step_report: dict[str, Any] = {"checked": False}
    if time_step_check:
        times_half = [times[0]]
        for idx in range(1, len(times)):
            times_half.append(0.5 * (times[idx - 1] + times[idx]))
            times_half.append(times[idx])
        fine_traj = model.solve_transient(
            time_points_s=times_half,
            power_scale=power_scale_fn,
            junction_capacitance_j_per_k=junc_cap,
            estimate_pkg_capacitance=estimate_pkg_capacitance,
            time_scheme=time_scheme,
            dc_model=rail,
            extra_dc_models=extra_dc_models,
            max_et_iter=6,
            et_tol_c=0.05,
            record_snapshots=False,
            top_n_hotspots=0,
            rad_max_iter=32,
            rad_tol_c=1e-5,
        )
        dt_nom = float(spec["dt_s"])
        peak_coarse = float(trajectory.peak_temp_c[-1])
        peak_fine = float(fine_traj.peak_temp_c[-1])
        max_traj_diff = float(np.max(np.abs(fine_traj.peak_temp_c[::2] - trajectory.peak_temp_c)))
        conv = evaluate_refinement_series(
            [dt_nom, 0.5 * dt_nom],
            [peak_coarse, peak_fine],
            expected_order=2.0 if time_scheme == "crank_nicolson" else 1.0,
        )
        time_step_report = {
            "checked": True,
            "dt_s": dt_nom,
            "dt_half_s": 0.5 * dt_nom,
            "time_scheme": time_scheme,
            "peak_temp_coarse_c": peak_coarse,
            "peak_temp_fine_c": peak_fine,
            "max_traj_diff_c": max_traj_diff,
            "step_delta_c": abs(peak_fine - peak_coarse),
            "convergence": conv.to_dict(),
        }

    frames.insert(0, [dict(layer=name, temp_c=[ambient] * (nx * ny)) for name in layers])
    devices = []
    for source in sources:
        values = trajectory.device_board_temps_c.get(source.name)
        if values is None or not np.isfinite(values).all():
            raise ValueError("器件板温序列不完整")
        row: dict[str, Any] = dict(
            refdes=source.name, dissipation_w=source.power_w, board_temp_c=values.tolist()
        )
        j_vals = trajectory.device_junction_temps_c.get(source.name)
        if j_vals is not None and np.isfinite(j_vals).all():
            row["junction_temp_c"] = j_vals.tolist()
        devices.append(row)

    rel_energy_err = abs(
        total_in_j - (energy["stored_j"][-1] + energy["rejected_j"][-1])
    ) / max(total_in_j, 1.0e-12)
    has_pkg_cap = bool(
        estimate_pkg_capacitance
        or (isinstance(junc_cap, Mapping) and any(v > 0.0 for v in junc_cap.values()))
        or (isinstance(junc_cap, (int, float)) and junc_cap > 0.0)
    )
    pkg_cap_basis = (
        "empirical"
        if estimate_pkg_capacitance
        else ("explicit" if has_pkg_cap else "none")
    )
    notes: list[str] = []
    if estimate_pkg_capacitance:
        notes.append("Package junction capacitance estimated empirically from package body area.")
    if dc is not None:
        notes.append(
            "Electro-thermal Joule coupling updated per time step with "
            "temperature-dependent copper conductivity."
        )

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "2.5D_FVM_ElectroThermal_Transient_PDE"
            if dc is not None
            else "2.5D_FVM_Transient_Thermal_PDE"
        ),
        material_basis="nominal_assumed",
        validity_bounds=(
            "PCB thickness << lateral dimensions (2.5D laminate approximation)",
            "Copper IEC 60028 resistivity valid within [-55, 250] C",
            f"Time integration scheme: {time_scheme}",
        ),
        failure_conditions=(
            "Nonlinear radiation/convection boundary fails to converge",
            "Thermal runaway beyond laminate or copper safe limits",
            "Strong 3D through-thickness gradients beneath micro-pads",
        ),
        confidence_level=(
            "verified"
            if (time_step_check and not estimate_pkg_capacitance and rel_energy_err <= 1.0e-4)
            else "screen_only"
        ),
        conservation=ConservationAudit(
            checked=True,
            passed=rel_energy_err <= 1.0e-4,
            energy_rel_error=rel_energy_err,
            tolerance=1.0e-4,
            notes=tuple(notes),
        ),
    ).to_dict()

    dx = grid.dx_mm
    assumptions_parts = ["初温为环境温度"]
    assumptions_parts.append("PWM 周期激励" if spec.get("waveform") == "pwm" else "器件同步通断")
    assumptions_parts.append("含电热耦合焦耳热" if dc is not None else "不含焦耳热")
    if pkg_cap_basis == "empirical":
        assumptions_parts.append("封装热容为经验估算")
    elif pkg_cap_basis == "explicit":
        assumptions_parts.append("含显式封装热容")
    else:
        assumptions_parts.append("不含封装热容")
    assumptions_parts.append("仅供瞬态热评估")

    out = dict(
        stage="transient",
        transient=dict(spec),
        time_scheme=time_scheme,
        times_s=times,
        fields=frames,
        devices=devices,
        ambient_temp_c=ambient,
        nx=nx,
        ny=ny,
        dx_mm=dx,
        origin_mm=[float(a[0] - dx / 2) for a in (grid.x_coords_mm, grid.y_coords_mm)],
        peak_temp_c=trajectory.peak_temp_c.tolist(),
        total_power_w=trajectory.total_power_w.tolist(),
        input_energy_j=total_in_j if dc is not None else expected_dev_j,
        energy=energy,
        integrated_abs_balance_error_j=residual_j,
        time_step_check=time_step_report,
        pkg_capacitance_basis=pkg_cap_basis,
        provenance=provenance,
        assumptions="，".join(assumptions_parts) + "。",
    )
    if dc is not None:
        out["joule_energy_j"] = energy["joule_j"][-1]
        out["ground_joule_energy_j"] = energy["ground_joule_j"][-1]
        out["return_net"] = return_net
    return out

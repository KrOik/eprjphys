"""Cached spatial thermal volume storage, bilinear sampling, point probes, line profiles, and cross-sections."""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

import numpy as np

_THERMAL_CACHE_LOCK = threading.Lock()
_THERMAL_CATALOG_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_TRIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_SPATIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_MAX_CATALOG_CACHE = 24
_MAX_TRIAL_CACHE = 16
_MAX_CACHED_TRIAL_FIELD_SAMPLES = 1_000_000
MIN_SPATIAL_SAMPLES = 2
MAX_SPATIAL_SAMPLES = 512


def _store_spatial_volume(
    scenario_key: str,
    *,
    geometry_hash: str = "",
    layer_names: tuple[str, ...],
    layer_z_mm: tuple[float, ...],
    origin_mm: tuple[float, float],
    dx_mm: float,
    nx: int,
    ny: int,
    temperature_c: np.ndarray,
    board_mask: np.ndarray | None = None,
    ambient_temp_c: float = 25.0,
) -> None:
    key = str(scenario_key or "").strip()
    if not key:
        return
    if temperature_c.ndim != 3 or temperature_c.size == 0 or nx <= 0 or ny <= 0 or dx_mm <= 0:
        return
    if int(temperature_c.size) > _MAX_CACHED_TRIAL_FIELD_SAMPLES * 4:
        return
    entry = {
        "scenario_key": key,
        "geometry_hash": str(geometry_hash or "").strip(),
        "layer_names": tuple(str(n) for n in layer_names),
        "layer_z_mm": tuple(float(z) for z in layer_z_mm),
        "origin_mm": (float(origin_mm[0]), float(origin_mm[1])),
        "dx_mm": float(dx_mm),
        "nx": int(nx),
        "ny": int(ny),
        "temperature_c": temperature_c,
        "board_mask": board_mask,
        "ambient_temp_c": float(ambient_temp_c),
    }
    with _THERMAL_CACHE_LOCK:
        _THERMAL_SPATIAL_CACHE[key] = entry
        _THERMAL_SPATIAL_CACHE.move_to_end(key)
        while len(_THERMAL_SPATIAL_CACHE) > _MAX_TRIAL_CACHE:
            _THERMAL_SPATIAL_CACHE.popitem(last=False)


def _volume_from_trial_payload(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build a spatial volume dict from a serialized thermal trial payload (e.g. from _THERMAL_TRIAL_CACHE)."""
    fields = payload.get("fields")
    nx = int(payload.get("nx") or 0)
    ny = int(payload.get("ny") or 0)
    dx_mm = float(payload.get("dx_mm") or 0.0)
    origin = payload.get("origin_mm")
    if (
        not isinstance(fields, list)
        or not fields
        or nx <= 0
        or ny <= 0
        or dx_mm <= 0
        or not isinstance(origin, (list, tuple))
        or len(origin) < 2
    ):
        return None
    top_z = payload.get("layer_z_mm")
    top_names = payload.get("layer_names")
    name_to_z: dict[str, float] = {}
    if isinstance(top_names, (list, tuple)) and isinstance(top_z, (list, tuple)):
        for n, z in zip(top_names, top_z, strict=False):
            if z is not None and math.isfinite(float(z)):
                name_to_z[str(n)] = float(z)
    layer_names: list[str] = []
    layer_z: list[float] = []
    grids: list[np.ndarray] = []
    for idx, f in enumerate(fields):
        if not isinstance(f, Mapping):
            continue
        raw = f.get("temp_c")
        if not isinstance(raw, (list, tuple)) or len(raw) != nx * ny:
            continue
        lname = str(f.get("layer") or f"Layer{idx + 1}")
        layer_names.append(lname)
        if f.get("z_mm") is not None and math.isfinite(float(f["z_mm"])):
            layer_z.append(float(f["z_mm"]))
        elif lname in name_to_z:
            layer_z.append(name_to_z[lname])
        elif isinstance(top_z, (list, tuple)) and idx < len(top_z) and top_z[idx] is not None:
            layer_z.append(float(top_z[idx]))
        else:
            layer_z.append(float(idx))
        grids.append(np.asarray(raw, dtype=np.float64).reshape(ny, nx))
    if not grids:
        return None
    return {
        "scenario_key": str(payload.get("scenario_key") or "").strip(),
        "geometry_hash": str(payload.get("geometry_hash") or "").strip(),
        "layer_names": tuple(layer_names),
        "layer_z_mm": tuple(layer_z),
        "origin_mm": (float(origin[0]), float(origin[1])),
        "dx_mm": dx_mm,
        "nx": nx,
        "ny": ny,
        "temperature_c": np.stack(grids, axis=0),
        "board_mask": None,
        "ambient_temp_c": float(payload.get("ambient_temp_c", 25.0)),
    }


def resolve_cached_thermal_volume(
    geometry_hash: str | None = None,
    *,
    scenario_key: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the cached multilayer thermal volume by exact scenario key or strict geometry hash."""
    geom = str(geometry_hash or "").strip()
    if scenario_key is not None:
        scen = str(scenario_key or "").strip()
        if not scen:
            return None
        with _THERMAL_CACHE_LOCK:
            hit = _THERMAL_SPATIAL_CACHE.get(scen)
            if hit is not None and (not geom or hit.get("geometry_hash") == geom):
                _THERMAL_SPATIAL_CACHE.move_to_end(scen)
                return hit
            # Fallback: inspect _THERMAL_TRIAL_CACHE (most recent first) for exact scenario match.
            for key in reversed(_THERMAL_TRIAL_CACHE):
                vol = _volume_from_trial_payload(_THERMAL_TRIAL_CACHE[key])
                if (
                    vol is not None
                    and vol["scenario_key"] == scen
                    and bool(vol["geometry_hash"])
                    and (not geom or vol["geometry_hash"] == geom)
                ):
                    return vol
        return None

    if not geom:
        return None
    with _THERMAL_CACHE_LOCK:
        hit = _THERMAL_SPATIAL_CACHE.get(geom)
        if hit is not None:
            _THERMAL_SPATIAL_CACHE.move_to_end(geom)
            return hit
        for key in reversed(_THERMAL_SPATIAL_CACHE):
            entry = _THERMAL_SPATIAL_CACHE[key]
            if entry.get("geometry_hash") == geom:
                _THERMAL_SPATIAL_CACHE.move_to_end(key)
                return entry
        # Fallback: inspect _THERMAL_TRIAL_CACHE (most recent first) for strict non-empty match.
        for key in reversed(_THERMAL_TRIAL_CACHE):
            vol = _volume_from_trial_payload(_THERMAL_TRIAL_CACHE[key])
            if vol is None or not vol["geometry_hash"]:
                continue
            if vol["geometry_hash"] == geom or (vol["scenario_key"] and vol["scenario_key"] == geom):
                return vol
    return None


def _bilinear_sample_grid(
    grid: np.ndarray,
    nx: int,
    ny: int,
    ox: float,
    oy: float,
    dx: float,
    x_mm: float,
    y_mm: float,
    board_mask: np.ndarray | None = None,
) -> float | None:
    """Bilinear interpolation on cell-centered thermal grid; returns None outside the board."""
    if not (math.isfinite(x_mm) and math.isfinite(y_mm)):
        return None
    if x_mm < ox or x_mm > ox + nx * dx or y_mm < oy or y_mm > oy + ny * dx:
        return None
    if board_mask is not None:
        ix_cell = min(nx - 1, max(0, int(math.floor((x_mm - ox) / dx))))
        iy_cell = min(ny - 1, max(0, int(math.floor((y_mm - oy) / dx))))
        if not bool(board_mask[iy_cell, ix_cell]):
            return None
    gx = (x_mm - ox) / dx - 0.5
    gy = (y_mm - oy) / dx - 0.5
    gx = min(float(nx - 1), max(0.0, gx))
    gy = min(float(ny - 1), max(0.0, gy))
    x0 = int(math.floor(gx))
    y0 = int(math.floor(gy))
    x1 = min(nx - 1, x0 + 1)
    y1 = min(ny - 1, y0 + 1)
    tx = gx - x0
    ty = gy - y0
    corners = (
        (float(grid[y0, x0]), (1.0 - tx) * (1.0 - ty)),
        (float(grid[y0, x1]), tx * (1.0 - ty)),
        (float(grid[y1, x0]), (1.0 - tx) * ty),
        (float(grid[y1, x1]), tx * ty),
    )
    w_sum = 0.0
    v_sum = 0.0
    for val, w in corners:
        if w > 0.0 and math.isfinite(val):
            v_sum += val * w
            w_sum += w
    if w_sum <= 0.0:
        return None
    return v_sum / w_sum


def _coerce_volume(volume_or_trial: Mapping[str, Any]) -> dict[str, Any]:
    if "temperature_c" in volume_or_trial and isinstance(volume_or_trial["temperature_c"], np.ndarray):
        return dict(volume_or_trial)
    vol = _volume_from_trial_payload(volume_or_trial)
    if vol is None:
        raise ValueError("缓存中缺少可用的多层温度场数据，请先运行热分析求解。")
    return vol


def _validate_n_samples(n_samples: int) -> int:
    if isinstance(n_samples, bool) or not isinstance(n_samples, int):
        raise ValueError(f"n_samples 必须为整数 ({MIN_SPATIAL_SAMPLES}~{MAX_SPATIAL_SAMPLES})")
    if n_samples < MIN_SPATIAL_SAMPLES or n_samples > MAX_SPATIAL_SAMPLES:
        raise ValueError(f"n_samples 需在 {MIN_SPATIAL_SAMPLES} ~ {MAX_SPATIAL_SAMPLES} 之间")
    return n_samples


def _round_temp(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), 2)


def thermal_probe_point(
    volume_or_trial: Mapping[str, Any],
    x_mm: float,
    y_mm: float,
) -> dict[str, Any]:
    """Sample all solved copper layers at (x_mm, y_mm) with bilinear interpolation."""
    vol = _coerce_volume(volume_or_trial)
    x = float(x_mm)
    y = float(y_mm)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    temps = vol["temperature_c"]
    mask = vol.get("board_mask")
    layers_out: list[dict[str, Any]] = []
    valid_temps: list[tuple[float, float]] = []
    for idx, lname in enumerate(vol["layer_names"]):
        z_mm = float(vol["layer_z_mm"][idx])
        val = _bilinear_sample_grid(temps[idx], nx, ny, ox, oy, dx, x, y, mask)
        t_rounded = _round_temp(val)
        layers_out.append({"layer": lname, "z_mm": round(z_mm, 4), "temp_c": t_rounded})
        if val is not None:
            valid_temps.append((z_mm, val))
    in_bounds = len(valid_temps) > 0
    top_temp = _round_temp(valid_temps[0][1]) if in_bounds else None
    bottom_temp = _round_temp(valid_temps[-1][1]) if in_bounds else None
    delta_z: float | None = None
    grad_z: float | None = None
    if len(valid_temps) >= 2:
        dt = valid_temps[0][1] - valid_temps[-1][1]
        dz = abs(valid_temps[-1][0] - valid_temps[0][0])
        delta_z = round(dt, 2)
        if dz > 1e-6:
            grad_z = round(dt / dz, 2)
    return {
        "x_mm": round(x, 4),
        "y_mm": round(y, 4),
        "in_bounds": in_bounds,
        "layers": layers_out,
        "top_temp_c": top_temp,
        "bottom_temp_c": bottom_temp,
        "delta_z_c": delta_z,
        "grad_z_c_per_mm": grad_z,
    }


def _resolve_layer_index(layer_names: tuple[str, ...], layer: str | int | None) -> int:
    if layer is None or layer == "":
        return 0
    if isinstance(layer, int) and not isinstance(layer, bool):
        if 0 <= layer < len(layer_names):
            return layer
        raise ValueError(f"无效的铜层索引: {layer}")
    target = str(layer).strip()
    for idx, name in enumerate(layer_names):
        if name == target or name.lower() == target.lower():
            return idx
    raise ValueError(f"未找到铜层: {target}")


def thermal_line_profile(
    volume_or_trial: Mapping[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    layer: str | int | None = None,
    n_samples: int = 64,
) -> dict[str, Any]:
    """Sample a 1D temperature profile along segment (x0, y0) -> (x1, y1) on one copper layer."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    layer_idx = _resolve_layer_index(vol["layer_names"], layer)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    grid = vol["temperature_c"][layer_idx]
    mask = vol.get("board_mask")
    length_mm = math.hypot(x1 - x0, y1 - y0)
    s_mm: list[float] = []
    temp_c: list[float | None] = []
    finite_vals: list[float] = []
    for k in range(n):
        u = k / (n - 1)
        xk = x0 + (x1 - x0) * u
        yk = y0 + (y1 - y0) * u
        s_mm.append(round(length_mm * u, 3))
        val = _bilinear_sample_grid(grid, nx, ny, ox, oy, dx, xk, yk, mask)
        temp_c.append(_round_temp(val))
        if val is not None:
            finite_vals.append(val)
    return {
        "x0_mm": round(x0, 4),
        "y0_mm": round(y0, 4),
        "x1_mm": round(x1, 4),
        "y1_mm": round(y1, 4),
        "length_mm": round(length_mm, 3),
        "n_samples": n,
        "layer": vol["layer_names"][layer_idx],
        "z_mm": round(float(vol["layer_z_mm"][layer_idx]), 4),
        "s_mm": s_mm,
        "temp_c": temp_c,
        "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
        "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
    }


def thermal_cross_section(
    volume_or_trial: Mapping[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    n_samples: int = 32,
) -> dict[str, Any]:
    """Sample a 2D T(s, z) cross-section slice along (x0, y0) -> (x1, y1) across all copper layers."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    temps = vol["temperature_c"]
    mask = vol.get("board_mask")
    length_mm = math.hypot(x1 - x0, y1 - y0)
    us = [k / (n - 1) for k in range(n)]
    xs = [x0 + (x1 - x0) * u for u in us]
    ys = [y0 + (y1 - y0) * u for u in us]
    s_mm = [round(length_mm * u, 3) for u in us]
    layers_out: list[dict[str, Any]] = []
    finite_vals: list[float] = []
    for idx, lname in enumerate(vol["layer_names"]):
        grid = temps[idx]
        row: list[float | None] = []
        for xk, yk in zip(xs, ys, strict=True):
            val = _bilinear_sample_grid(grid, nx, ny, ox, oy, dx, xk, yk, mask)
            row.append(_round_temp(val))
            if val is not None:
                finite_vals.append(val)
        layers_out.append(
            {
                "layer": lname,
                "z_mm": round(float(vol["layer_z_mm"][idx]), 4),
                "temp_c": row,
            }
        )
    return {
        "x0_mm": round(x0, 4),
        "y0_mm": round(y0, 4),
        "x1_mm": round(x1, 4),
        "y1_mm": round(y1, 4),
        "length_mm": round(length_mm, 3),
        "n_samples": n,
        "s_mm": s_mm,
        "layers": layers_out,
        "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
        "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
    }


def _attach_trial_transient_payload(
    out_payload: dict[str, Any],
    *,
    tr_res: Any,
    tr_opts: Any,
    board_area_frac: np.ndarray,
    layer_names: list[str] | tuple[str, ...],
    layer_indices: list[int],
    ambient: float,
    min_temp_c: float,
    all_converged: bool,
    all_balanced: bool,
    max_bal_err: float,
) -> None:
    """Populate transient time-series and snapshot fields on a trial response payload."""
    peak_over_time = float(np.max(tr_res.peak_temp_c))
    snap_payloads = []
    snap_min = float("inf")
    snap_max = float("-inf")
    for s_time, s_res in zip(tr_res.snapshot_times_s, tr_res.snapshots, strict=True):
        s_disp = s_res.peak_map_c if s_res.peak_map_c is not None else s_res.temperature_c
        if np.any(board_area_frac > 0.0):
            s_min = float(s_res.temperature_c[:, board_area_frac > 0.0].min())
        else:
            s_min = float(s_res.temperature_c.min())
        snap_min = min(snap_min, s_min)
        snap_max = max(snap_max, float(s_res.peak_temp_c))
        s_fields = [
            dict(layer=layer_names[i], temp_c=np.round(s_disp[i].ravel(), 4).tolist())
            for i in layer_indices
        ]
        snap_payloads.append(
            dict(
                time_s=float(s_time),
                peak_temp_c=float(s_res.peak_temp_c),
                min_temp_c=s_min,
                mean_temp_c=float(s_res.mean_temp_c),
                total_power_w=float(s_res.total_power_w),
                fields=s_fields,
            )
        )
    if not math.isfinite(snap_min):
        snap_min = min_temp_c
    if not math.isfinite(snap_max):
        snap_max = peak_over_time
    out_payload["mode"] = "transient"
    out_payload["peak_temp_c"] = peak_over_time
    out_payload["peak_rise_c"] = peak_over_time - ambient
    out_payload["boundary_converged"] = all_converged
    out_payload["heat_balance_error_w"] = max_bal_err
    out_payload["heat_balance_ok"] = all_balanced
    out_payload["transient"] = dict(
        duration_s=float(tr_res.times_s[-1]),
        n_steps=int(len(tr_res.times_s) - 1),
        time_grid_mode=tr_opts.time_grid_mode if tr_opts is not None else "piecewise_uniform",
        initial_state=tr_opts.initial_state if tr_opts is not None else "ambient",
        times_s=[float(v) for v in tr_res.times_s],
        peak_temp_c=[float(v) for v in tr_res.peak_temp_c],
        peak_temp_rise_c=[float(v) for v in tr_res.peak_temp_rise_c],
        mean_temp_c=[float(v) for v in tr_res.mean_temp_c],
        total_power_w=[float(v) for v in tr_res.total_power_w],
        storage_heat_w=[float(v) for v in tr_res.storage_heat_w],
        heat_balance_error_w=[float(v) for v in tr_res.heat_balance_error_w],
        boundary_converged=[bool(v) for v in tr_res.boundary_converged],
        all_steps_converged=all_converged,
        all_steps_balanced=all_balanced,
        max_heat_balance_error_w=max_bal_err,
        total_heat_capacity_j_per_k=float(tr_res.total_heat_capacity_j_per_k),
        preconditioner_builds=int(tr_res.preconditioner_builds),
        device_junction_temps_c={
            ref: [float(v) for v in arr]
            for ref, arr in tr_res.device_junction_temps_c.items()
        },
        device_board_temps_c={
            ref: [float(v) for v in arr]
            for ref, arr in tr_res.device_board_temps_c.items()
        },
        device_powers_w={
            ref: [float(v) for v in arr]
            for ref, arr in tr_res.device_powers_w.items()
        },
        device_peak_junction_temp_c=dict(tr_res.device_peak_junction_temp_c),
        device_peak_board_temp_c=dict(tr_res.device_peak_board_temp_c),
        device_worst_margin_c=dict(tr_res.device_worst_margin_c),
        device_t_reach_tj_max_s=dict(tr_res.device_t_reach_tj_max_s),
        snapshot_scale_min_c=float(snap_min),
        snapshot_scale_max_c=float(snap_max),
        snapshots=snap_payloads,
    )

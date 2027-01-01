"""2D field downsampling, heatmap/impedance serialization, and GND frame selection."""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import PREC_GRID, PREC_MM, PREC_RATIO, quantize_float
from eprjphys.report.summary import layer_display_name
from eprjphys.solvers.dc_ir_25d import DcIr25DResult
from eprjphys.solvers.impedance import (
    BoardImpedanceReport,
    DiffPairCheck,
    ImpedanceTraceCheck,
    scan_board_impedance,
)
from eprjphys.solvers.thermal_25d import CoupledElectroThermal25DResult

from .cache import CachedBoardEntry, _ImpedanceCache
from .common import (
    _IMPEDANCE_PREC_OHM,
    _IMPEDANCE_PREC_PS,
    CACHE_ITEM_CAP,
    DEFAULT_IMPEDANCE_ER,
    DEFAULT_IMPEDANCE_TOL_PCT,
    DEFAULT_MAX_SKEW_PS,
    DEFAULT_SE_TARGET_OHM,
    MAX_HEATMAP_DIM,
    _mm_to_mil,
    _q0,
    _zoom_box_mil,
)


def _downsample_grid_2d(
    grid: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    max_dim: int = MAX_HEATMAP_DIM,
) -> tuple[np.ndarray, float, float, int, int]:
    """Vectorized block-max downsample to `<= max_dim` per axis with exact extent preservation."""
    ny, nx = grid.shape
    sy = max(1, math.ceil(ny / max_dim))
    sx = max(1, math.ceil(nx / max_dim))
    if sy == 1 and sx == 1:
        return grid, float(dx_mm), float(dy_mm), 1, 1

    true_w = float(nx) * float(dx_mm)
    true_h = float(ny) * float(dy_mm)

    if ny % sy == 0 and nx % sx == 0:
        out_ny = ny // sy
        out_nx = nx // sx
        blocks = grid.reshape(out_ny, sy, out_nx, sx).transpose(0, 2, 1, 3)
        blocks_flat = blocks.reshape(out_ny, out_nx, sy * sx)
        finite = np.isfinite(blocks_flat)
        has_valid = np.any(finite, axis=2)
        safe = np.where(finite, blocks_flat, -np.inf)
        out = np.where(has_valid, np.max(safe, axis=2), np.nan)
        return out, float(dx_mm) * sx, float(dy_mm) * sy, sx, sy

    # Non-divisible axes: partition [0, ny) and [0, nx) evenly via floor(linspace)
    # so out_nx * dx_ds == true_w and out_ny * dy_ds == true_h with zero coordinate drift.
    out_ny = min(max_dim, ny) if sy > 1 else ny
    out_nx = min(max_dim, nx) if sx > 1 else nx
    y_starts = np.floor(np.linspace(0, ny, out_ny + 1)).astype(int)[:-1]
    x_starts = np.floor(np.linspace(0, nx, out_nx + 1)).astype(int)[:-1]

    safe = np.where(np.isfinite(grid), grid, -np.inf)
    row_max = np.maximum.reduceat(safe, y_starts, axis=0)
    block_max = np.maximum.reduceat(row_max, x_starts, axis=1)
    out = np.where(np.isfinite(block_max), block_max, np.nan)
    return out, true_w / float(out_nx), true_h / float(out_ny), sx, sy


def _downsample_grid_2d_mean(
    grid: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    max_dim: int = MAX_HEATMAP_DIM,
) -> tuple[np.ndarray, float, float, int, int]:
    """Vectorized block-mean downsample to `<= max_dim` per axis for signed vector fields."""
    ny, nx = grid.shape
    sy = max(1, math.ceil(ny / max_dim))
    sx = max(1, math.ceil(nx / max_dim))
    if sy == 1 and sx == 1:
        return grid, float(dx_mm), float(dy_mm), 1, 1

    true_w = float(nx) * float(dx_mm)
    true_h = float(ny) * float(dy_mm)

    if ny % sy == 0 and nx % sx == 0:
        out_ny = ny // sy
        out_nx = nx // sx
        blocks = grid.reshape(out_ny, sy, out_nx, sx).transpose(0, 2, 1, 3)
        blocks_flat = blocks.reshape(out_ny, out_nx, sy * sx)
        finite = np.isfinite(blocks_flat)
        counts = np.sum(finite, axis=2)
        totals = np.sum(np.where(finite, blocks_flat, 0.0), axis=2)
        out = np.where(counts > 0, totals / np.maximum(counts, 1), np.nan)
        return out, float(dx_mm) * sx, float(dy_mm) * sy, sx, sy

    out_ny = min(max_dim, ny) if sy > 1 else ny
    out_nx = min(max_dim, nx) if sx > 1 else nx
    y_starts = np.floor(np.linspace(0, ny, out_ny + 1)).astype(int)[:-1]
    x_starts = np.floor(np.linspace(0, nx, out_nx + 1)).astype(int)[:-1]

    finite = np.isfinite(grid)
    safe = np.where(finite, grid, 0.0)
    row_sum = np.add.reduceat(safe, y_starts, axis=0)
    block_sum = np.add.reduceat(row_sum, x_starts, axis=1)
    row_cnt = np.add.reduceat(finite.astype(np.int64), y_starts, axis=0)
    block_cnt = np.add.reduceat(row_cnt, x_starts, axis=1)
    out = np.where(block_cnt > 0, block_sum / np.maximum(block_cnt, 1), np.nan)
    return out, true_w / float(out_nx), true_h / float(out_ny), sx, sy


def _flatten_grid_rounded(grid: np.ndarray) -> list[float | None]:
    if grid.ndim != 2 or grid.size == 0:
        return []
    flat = np.asarray(grid, dtype=np.float64).ravel()
    fin = np.isfinite(flat)
    tol = 0.5 * (10.0 ** (-PREC_GRID))
    safe = np.where(fin, flat, 0.0)
    rounded = np.round(safe, PREC_GRID)
    rounded[np.abs(safe) < tol] = 0.0
    rounded += 0.0
    if bool(np.all(fin)):
        return rounded.tolist()
    boxed = rounded.astype(object)
    boxed[~fin] = None
    return boxed.tolist()


def _json_grid_to_ndarray(raw: Any) -> np.ndarray:
    """Convert a JSON nested list (with None for NaN) to a float64 ndarray."""
    return np.asarray(raw, dtype=np.float64)


def _drop_fields(values: list[float | None]) -> dict[str, Any]:
    """Count displayed cells, including zero drops; never report an empty layer as 0 mV."""
    return {
        "drop_mv": values,
        "active_cells": len(values) - values.count(None),
        "max_layer_drop_mv": max((v for v in values if v is not None), default=None),
    }


def _analysis_primary_layer(
    entry: CachedBoardEntry, net: str, heatmaps: Sequence[Mapping[str, Any]]
) -> str | None:
    if not heatmaps:
        return None
    profile = entry.net_layer_profiles.get(net)
    if profile and any(
        hm["layer"] == profile.primary_layer and hm["active_cells"] for hm in heatmaps
    ):
        return profile.primary_layer
    # A geometric main layer may be absent or electrically disconnected.
    return max(heatmaps, key=lambda hm: hm["active_cells"])["layer"]


def _build_heatmaps_payload(
    ir_res: DcIr25DResult,
    coupled_res: CoupledElectroThermal25DResult | None,
    *,
    coupled_requested: bool = False,
) -> list[dict[str, Any]]:
    x0 = float(ir_res.x_coords_mm[0]) - 0.5 * float(ir_res.dx_mm)
    y0 = float(ir_res.y_coords_mm[0]) - 0.5 * float(ir_res.dy_mm)
    thermal_by_layer: dict[str, np.ndarray] = {}
    layer_z_by_layer: dict[str, float] = {}
    if coupled_res is not None:
        th = coupled_res.thermal_result
        z_coords = getattr(th, "layer_z_mm", ()) or ()
        for idx, lname in enumerate(th.layer_names):
            thermal_by_layer[lname] = th.temperature_c[idx]
            if idx < len(z_coords) and math.isfinite(float(z_coords[idx])):
                layer_z_by_layer[lname] = float(z_coords[idx])

    jx_all = getattr(ir_res, "current_density_x_a_per_mm2", None)
    if jx_all is None:
        jx_all = getattr(ir_res, "Jx", None)
    jy_all = getattr(ir_res, "current_density_y_a_per_mm2", None)
    if jy_all is None:
        jy_all = getattr(ir_res, "Jy", None)

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_res.layer_names):
        v_map = ir_res.voltage_v[idx]
        orig_ny, orig_nx = v_map.shape
        true_w = float(orig_nx) * float(ir_res.dx_mm)
        true_h = float(orig_ny) * float(ir_res.dy_mm)
        drop_mv = (ir_res.reference_voltage_v - v_map) * 1.0e3
        j_map = ir_res.current_density_a_per_mm2[idx]

        drop_ds, dx_ds, dy_ds, sx, sy = _downsample_grid_2d(drop_mv, ir_res.dx_mm, ir_res.dy_mm)
        j_ds, _, _, _, _ = _downsample_grid_2d(j_map, ir_res.dx_mm, ir_res.dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        vector_fields: dict[str, list[float | None]] = {}
        if jx_all is not None and jy_all is not None and idx < len(jx_all) and idx < len(jy_all):
            jx_ds, _, _, _, _ = _downsample_grid_2d_mean(
                np.asarray(jx_all[idx], dtype=np.float64), ir_res.dx_mm, ir_res.dy_mm
            )
            jy_ds, _, _, _, _ = _downsample_grid_2d_mean(
                np.asarray(jy_all[idx], dtype=np.float64), ir_res.dx_mm, ir_res.dy_mm
            )
            if jx_ds.shape == (ny_ds, nx_ds) and jy_ds.shape == (ny_ds, nx_ds):
                vector_fields["jx_a_mm2"] = _flatten_grid_rounded(jx_ds)
                vector_fields["jy_a_mm2"] = _flatten_grid_rounded(jy_ds)

        temp_flat: list[float | None] | None = None
        temp_null_reason: str | None = None
        if lname in thermal_by_layer:
            t_ds, _, _, _, _ = _downsample_grid_2d(
                thermal_by_layer[lname], ir_res.dx_mm, ir_res.dy_mm
            )
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)
            else:
                temp_null_reason = (
                    f"温度场网格尺寸 ({t_ds.shape[1]}x{t_ds.shape[0]}) 与压降场 "
                    f"({nx_ds}x{ny_ds}) 不一致，无法叠加显示。"
                )
        elif coupled_requested or coupled_res is not None:
            temp_null_reason = f"该层 ({layer_display_name(lname)}) 未生成稳态温度场数据。"
        else:
            temp_null_reason = "未勾选「同时评估温升」，勾选后重新检查即可查看温度场。"

        heatmaps.append(
            {
                "layer": lname,
                "layer_display": layer_display_name(lname),
                "layer_z_mm": (
                    _q0(layer_z_by_layer[lname], 6) if lname in layer_z_by_layer else None
                ),
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "orig_shape": [int(orig_nx), int(orig_ny)],
                "downsample": [int(sx), int(sy)],
                "origin_mm": [_q0(x0, PREC_MM), _q0(y0, PREC_MM)],
                "extent_mm": [_q0(true_w, 4), _q0(true_h, 4)],
                "dx_mm": _q0(dx_ds, 4),
                "dy_mm": _q0(dy_ds, 4),
                "dx_mm_effective": _q0(ir_res.dx_mm, 4),
                **_drop_fields(_flatten_grid_rounded(drop_ds)),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                **vector_fields,
                "temp_c": temp_flat,
                "temp_c_null_reason": temp_null_reason,
            }
        )
    return heatmaps


def _build_heatmaps_payload_from_dicts(
    ir_dict: Mapping[str, Any],
    thermal_dict: Mapping[str, Any] | None,
    *,
    coupled_requested: bool = False,
) -> list[dict[str, Any]]:
    x_coords = ir_dict.get("x_coords_mm")
    y_coords = ir_dict.get("y_coords_mm")
    voltage_raw = ir_dict.get("voltage_v")
    j_raw = ir_dict.get("current_density_a_per_mm2")
    if not x_coords or not y_coords or voltage_raw is None or j_raw is None:
        return []

    dx_mm = float(ir_dict["dx_mm"])
    dy_mm = float(ir_dict["dy_mm"])
    ref_v = float(ir_dict["reference_voltage_v"])
    x0 = float(x_coords[0]) - 0.5 * dx_mm
    y0 = float(y_coords[0]) - 0.5 * dy_mm

    voltage_arr = _json_grid_to_ndarray(voltage_raw)
    j_arr = _json_grid_to_ndarray(j_raw)
    jx_raw = ir_dict.get("current_density_x_a_per_mm2")
    if jx_raw is None:
        jx_raw = ir_dict.get("jx_a_mm2")
    jy_raw = ir_dict.get("current_density_y_a_per_mm2")
    if jy_raw is None:
        jy_raw = ir_dict.get("jy_a_mm2")
    jx_arr = _json_grid_to_ndarray(jx_raw) if jx_raw is not None else None
    jy_arr = _json_grid_to_ndarray(jy_raw) if jy_raw is not None else None

    thermal_by_layer: dict[str, np.ndarray] = {}
    layer_z_by_layer: dict[str, float] = {}
    if thermal_dict is not None and thermal_dict.get("temperature_c") is not None:
        temp_arr = _json_grid_to_ndarray(thermal_dict["temperature_c"])
        z_coords = thermal_dict.get("layer_z_mm") or ()
        for idx, lname in enumerate(thermal_dict.get("layer_names", ())):
            lname_key = str(lname)
            thermal_by_layer[lname_key] = temp_arr[idx]
            if idx < len(z_coords) and z_coords[idx] is not None and math.isfinite(float(z_coords[idx])):
                layer_z_by_layer[lname_key] = float(z_coords[idx])

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_dict.get("layer_names", ())):
        lname_str = str(lname)
        v_map = voltage_arr[idx]
        orig_ny, orig_nx = v_map.shape
        true_w = float(orig_nx) * dx_mm
        true_h = float(orig_ny) * dy_mm
        drop_mv = (ref_v - v_map) * 1.0e3
        j_map = j_arr[idx]

        drop_ds, dx_ds, dy_ds, sx, sy = _downsample_grid_2d(drop_mv, dx_mm, dy_mm)
        j_ds, _, _, _, _ = _downsample_grid_2d(j_map, dx_mm, dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        vector_fields: dict[str, list[float | None]] = {}
        if jx_arr is not None and jy_arr is not None and idx < len(jx_arr) and idx < len(jy_arr):
            jx_ds, _, _, _, _ = _downsample_grid_2d_mean(jx_arr[idx], dx_mm, dy_mm)
            jy_ds, _, _, _, _ = _downsample_grid_2d_mean(jy_arr[idx], dx_mm, dy_mm)
            if jx_ds.shape == (ny_ds, nx_ds) and jy_ds.shape == (ny_ds, nx_ds):
                vector_fields["jx_a_mm2"] = _flatten_grid_rounded(jx_ds)
                vector_fields["jy_a_mm2"] = _flatten_grid_rounded(jy_ds)

        temp_flat: list[float | None] | None = None
        temp_null_reason: str | None = None
        if lname_str in thermal_by_layer:
            t_ds, _, _, _, _ = _downsample_grid_2d(thermal_by_layer[lname_str], dx_mm, dy_mm)
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)
            else:
                temp_null_reason = (
                    f"温度场网格尺寸 ({t_ds.shape[1]}x{t_ds.shape[0]}) 与压降场 "
                    f"({nx_ds}x{ny_ds}) 不一致，无法叠加显示。"
                )
        elif coupled_requested or thermal_dict is not None:
            temp_null_reason = f"该层 ({layer_display_name(lname_str)}) 未生成稳态温度场数据。"
        else:
            temp_null_reason = "未勾选「同时评估温升」，勾选后重新检查即可查看温度场。"

        heatmaps.append(
            {
                "layer": lname_str,
                "layer_display": layer_display_name(lname_str),
                "layer_z_mm": (
                    _q0(layer_z_by_layer[lname_str], 6) if lname_str in layer_z_by_layer else None
                ),
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "orig_shape": [int(orig_nx), int(orig_ny)],
                "downsample": [int(sx), int(sy)],
                "origin_mm": [_q0(x0, PREC_MM), _q0(y0, PREC_MM)],
                "extent_mm": [_q0(true_w, 4), _q0(true_h, 4)],
                "dx_mm": _q0(dx_ds, 4),
                "dy_mm": _q0(dy_ds, 4),
                "dx_mm_effective": _q0(dx_mm, 4),
                **_drop_fields(_flatten_grid_rounded(drop_ds)),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                **vector_fields,
                "temp_c": temp_flat,
                "temp_c_null_reason": temp_null_reason,
            }
        )
    return heatmaps


def _serialize_se_impedance_check(check: ImpedanceTraceCheck) -> dict[str, Any]:
    wx, wy = float(check.worst_point_mm[0]), float(check.worst_point_mm[1])
    return {
        "net": check.net,
        "layer": check.layer,
        "layer_display": layer_display_name(check.layer),
        "topology": check.topology,
        "width_mm": _q0(check.width_mm, PREC_MM),
        "dielectric_h_mm": _q0(check.dielectric_h_mm, PREC_MM),
        "copper_thickness_um": _q0(check.copper_thickness_um, 2),
        "er": _q0(check.er, 3),
        "z0_ohm": _q0(check.z0_ohm, _IMPEDANCE_PREC_OHM),
        "target_z0_ohm": _q0(check.target_z0_ohm, _IMPEDANCE_PREC_OHM),
        "deviation_pct": _q0(check.deviation_pct, 3),
        "eps_eff": _q0(check.eps_eff, 4),
        "length_mm": _q0(check.length_mm, PREC_MM),
        "delay_ps": _q0(check.delay_ps, _IMPEDANCE_PREC_PS),
        "passed": bool(check.passed),
        "max_step_ohm": _q0(check.max_step_ohm, _IMPEDANCE_PREC_OHM),
        "worst_point_mm": [_q0(wx, PREC_MM), _q0(wy, PREC_MM)],
        "worst_point_mil": [_mm_to_mil(wx), _mm_to_mil(wy)],
        "zoom_box_mil": _zoom_box_mil(wx, wy),
        "note": check.note,
        "suggested_width_mm": quantize_float(check.suggested_width_mm, PREC_MM),
        **check.model,
        "fab_band": check.fab_band,
        "fix_suggestion": check.fix_suggestion,
        "rule_code": (
            "SI_Z0_DEVIATION"
            if abs(float(check.deviation_pct)) > DEFAULT_IMPEDANCE_TOL_PCT
            else "SI_Z0_STEP"
        ),
    }


def _serialize_diff_pair_check(check: DiffPairCheck) -> dict[str, Any]:
    wx, wy = float(check.worst_point_mm[0]), float(check.worst_point_mm[1])
    return {
        "pair_name": check.pair_name,
        **check.model,
        "fab_band": check.fab_band,
        "pos_net": check.pos_net,
        "neg_net": check.neg_net,
        "layer": check.layer,
        "layer_display": layer_display_name(check.layer),
        "topology": check.topology,
        "width_mm": _q0(check.width_mm, PREC_MM),
        "gap_mm": quantize_float(check.gap_mm, PREC_MM),
        "z_even_ohm": _q0(check.z_even_ohm, _IMPEDANCE_PREC_OHM),
        "z_odd_ohm": _q0(check.z_odd_ohm, _IMPEDANCE_PREC_OHM),
        "z_diff_ohm": _q0(check.z_diff_ohm, _IMPEDANCE_PREC_OHM),
        "target_z_diff_ohm": _q0(check.target_z_diff_ohm, _IMPEDANCE_PREC_OHM),
        "deviation_pct": _q0(check.deviation_pct, 3),
        "pos_length_mm": _q0(check.pos_length_mm, PREC_MM),
        "neg_length_mm": _q0(check.neg_length_mm, PREC_MM),
        "length_skew_mm": _q0(check.length_skew_mm, PREC_MM),
        "delay_skew_ps": _q0(check.delay_skew_ps, _IMPEDANCE_PREC_PS),
        "max_skew_ps": _q0(check.max_skew_ps, _IMPEDANCE_PREC_PS),
        "coupled_ratio": _q0(check.coupled_ratio, PREC_RATIO),
        "passed": bool(check.passed),
        "worst_point_mm": [_q0(wx, PREC_MM), _q0(wy, PREC_MM)],
        "worst_point_mil": [_mm_to_mil(wx), _mm_to_mil(wy)],
        "zoom_box_mil": _zoom_box_mil(wx, wy),
        "note": check.note,
        "suggested_width_mm": quantize_float(check.suggested_width_mm, PREC_MM),
        "fix_suggestion": check.fix_suggestion,
        "rule_code": _diff_rule_code(check),
    }


def _diff_rule_code(check: DiffPairCheck) -> str:
    if abs(float(check.deviation_pct)) > DEFAULT_IMPEDANCE_TOL_PCT:
        return "SI_DIFF_IMPEDANCE"
    if float(check.delay_skew_ps) > float(check.max_skew_ps):
        return "SI_DIFF_SKEW"
    if float(check.coupled_ratio) < 0.7:
        return "SI_DIFF_COUPLING"
    return "SI_DIFF_IMPEDANCE"


def _serialize_impedance_summary(
    report: BoardImpedanceReport,
    *,
    top_n: int | None = None,
) -> dict[str, Any]:
    se_items = report.single_ended_checks if top_n is None else report.single_ended_checks[:top_n]
    dp_items = report.diff_pair_checks if top_n is None else report.diff_pair_checks[:top_n]
    return {
        "passed": bool(report.passed),
        "violations_count": int(report.violations_count),
        "scanned_nets_count": len(report.scanned_nets),
        "stackup_inferred_er": _q0(report.stackup_inferred_er, 3),
        "single_ended_checks": [_serialize_se_impedance_check(c) for c in se_items],
        "diff_pair_checks": [_serialize_diff_pair_check(c) for c in dp_items],
        "note": report.note,
    }


def _is_default_impedance_params(
    *,
    nets: list[str] | None,
    default_er: float,
    se_target_ohm: float,
    tolerance_pct: float,
    max_skew_ps: float,
) -> bool:
    return (
        nets is None
        and math.isclose(default_er, DEFAULT_IMPEDANCE_ER, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(se_target_ohm, DEFAULT_SE_TARGET_OHM, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(tolerance_pct, DEFAULT_IMPEDANCE_TOL_PCT, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(max_skew_ps, DEFAULT_MAX_SKEW_PS, rel_tol=0.0, abs_tol=1e-9)
    )


def _impedance_cache_key(
    geometry_hash: str, *, nets=None, default_er=DEFAULT_IMPEDANCE_ER,
    se_target_ohm=DEFAULT_SE_TARGET_OHM, dp_target_ohm=None, dp_override_protocol=False,
    tolerance_pct=DEFAULT_IMPEDANCE_TOL_PCT, max_skew_ps=DEFAULT_MAX_SKEW_PS,
    include_soldermask=True, detect_cpwg=True, top_n=CACHE_ITEM_CAP,
) -> str:
    # None selects automatic high-speed detection; [] explicitly selects no nets.
    options = {
        "nets": None if nets is None else sorted({n for n in nets if n}),
        "default_er": float(default_er),
        "se_target_ohm": float(se_target_ohm),
        "dp_target_ohm": None if dp_target_ohm is None else float(dp_target_ohm),
        "dp_override_protocol": bool(dp_override_protocol),
        "tolerance_pct": float(tolerance_pct),
        "max_skew_ps": float(max_skew_ps) or 0.0,
        "include_soldermask": bool(include_soldermask),
        "detect_cpwg": bool(detect_cpwg),
        "capacity": max(CACHE_ITEM_CAP, top_n),
    }
    # Keep the original geometry prefix for board-wide invalidation, including
    # when the caller has already appended a stackup preset fingerprint.
    return f"{geometry_hash}:imp-v2:{canonical_json_fingerprint(options)}"


def _limit_impedance_report(report: BoardImpedanceReport, top_n: int) -> BoardImpedanceReport:
    """Slice a request's view only. Keep full-scan violation counts and ranking."""
    se, dp = report.single_ended_checks, report.diff_pair_checks
    extra_se, extra_dp = max(0, len(se) - top_n), max(0, len(dp) - top_n)
    if not (extra_se or extra_dp):
        return report
    note = report.note
    omitted = re.search(r"(?:^|；)另有 (\d+) 条单端线、(\d+) 对差分线未列出$", note)
    if omitted:
        extra_se += int(omitted[1])
        extra_dp += int(omitted[2])
        note = note[:omitted.start()]
    suffix = f"另有 {extra_se} 条单端线、{extra_dp} 对差分线未列出"
    return replace(
        report, single_ended_checks=se[:top_n], diff_pair_checks=dp[:top_n],
        note=f"{note}；{suffix}" if note else suffix,
    )


def _scan_board_impedance_cached(
    board: BoardGeometry,
    geometry_hash: str,
    *,
    impedance_cache: _ImpedanceCache | None = None,
    nets: list[str] | None = None,
    default_er: float = DEFAULT_IMPEDANCE_ER,
    se_target_ohm: float = DEFAULT_SE_TARGET_OHM,
    dp_target_ohm: float | None = None,
    dp_override_protocol: bool = False,
    tolerance_pct: float = DEFAULT_IMPEDANCE_TOL_PCT,
    max_skew_ps: float = DEFAULT_MAX_SKEW_PS,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    top_n: int = CACHE_ITEM_CAP,
    force_refresh: bool = False,
    schedule=None,
) -> tuple[BoardImpedanceReport, bool]:
    cache_key = _impedance_cache_key(
        geometry_hash, nets=nets, default_er=default_er, se_target_ohm=se_target_ohm,
        dp_target_ohm=dp_target_ohm, dp_override_protocol=dp_override_protocol,
        tolerance_pct=tolerance_pct, max_skew_ps=max_skew_ps,
        include_soldermask=include_soldermask, detect_cpwg=detect_cpwg, top_n=top_n,
    )
    if impedance_cache is not None and not force_refresh:
        cached = impedance_cache.get(cache_key)
        if cached is not None:
            return _limit_impedance_report(cached, top_n), True

    imp_kwargs: dict[str, Any] = {
        "nets": nets,
        "default_er": default_er,
        "se_target_ohm": se_target_ohm,
        "tolerance_pct": tolerance_pct,
        "max_skew_ps": max_skew_ps,
        "top_n": max(CACHE_ITEM_CAP, top_n) if impedance_cache is not None else top_n,
    }
    sig_params = inspect.signature(scan_board_impedance).parameters
    if dp_target_ohm is not None and "dp_target_ohm" in sig_params:
        imp_kwargs["dp_target_ohm"] = float(dp_target_ohm)
    if "dp_override_protocol" in sig_params:
        imp_kwargs["dp_override_protocol"] = bool(dp_override_protocol)
    if "include_soldermask" in sig_params:
        imp_kwargs["include_soldermask"] = bool(include_soldermask)
    if "detect_cpwg" in sig_params:
        imp_kwargs["detect_cpwg"] = bool(detect_cpwg)

    def solve():
        # Another queued request can have populated this key during admission.
        if schedule and impedance_cache is not None and not force_refresh:
            cached = impedance_cache.get(cache_key)
            if cached is not None:
                return _limit_impedance_report(cached, top_n), True
        report = scan_board_impedance(board, **imp_kwargs)
        if impedance_cache is not None:
            impedance_cache.put(cache_key, report)
        return _limit_impedance_report(report, top_n), False

    return schedule(solve) if schedule else solve()


def _select_default_gnd_frame_index(
    payload: Mapping[str, Any],
    frequencies_hz: Sequence[float],
    n_frames: int,
    *,
    cursor_freq_hz: float | None = None,
) -> int:
    """Pick the single GND frame kept inline so initial render needs zero extra round-trips."""
    if n_frames <= 1:
        return 0
    if cursor_freq_hz is not None and math.isfinite(cursor_freq_hz) and frequencies_hz:
        target = float(cursor_freq_hz)
        limit = min(len(frequencies_hz), n_frames)
        return min(range(limit), key=lambda i: abs(float(frequencies_hz[i]) - target))

    markers = payload.get("markers")
    if isinstance(markers, Mapping):
        raw_idx = markers.get("default_cursor_index")
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < n_frames:
            return raw_idx

    target_hz: float | None = None
    summary = payload.get("summary")
    if isinstance(summary, Mapping):
        cross_hz = summary.get("crossover_freq_hz")
        if isinstance(cross_hz, (int, float)) and math.isfinite(cross_hz) and cross_hz > 0:
            target_hz = float(cross_hz)
        else:
            cross_mhz = summary.get("gnd_rl_crossover_mhz")
            if isinstance(cross_mhz, (int, float)) and math.isfinite(cross_mhz) and cross_mhz > 0:
                target_hz = float(cross_mhz) * 1.0e6
    if target_hz is None and isinstance(markers, Mapping):
        rl_hz = markers.get("rl_crossover_hz")
        if isinstance(rl_hz, (int, float)) and math.isfinite(rl_hz) and rl_hz > 0:
            target_hz = float(rl_hz)
    if target_hz is not None and frequencies_hz:
        limit = min(len(frequencies_hz), n_frames)
        return min(range(limit), key=lambda i: abs(float(frequencies_hz[i]) - target_hz))
    return n_frames // 2

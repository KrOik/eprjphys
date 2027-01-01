"""Cached spatial thermal volume storage, bilinear sampling, point probes, line profiles, and cross-sections."""

from __future__ import annotations

import math
import sys
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

import numpy as np

_THERMAL_CACHE_LOCK = threading.Lock()
_THERMAL_CATALOG_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_TRIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_SPATIAL_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_THERMAL_SPATIAL_LATEST_BY_GEOM: dict[str, str] = {}
_MAX_CATALOG_CACHE = 24
_MAX_TRIAL_CACHE = 16
_MAX_SPATIAL_CACHE_BYTES = 128 * 1024 * 1024  # 128 MiB ceiling for cached 3D/transient volumes
_MAX_CACHED_TRIAL_FIELD_SAMPLES = 1_000_000
MIN_SPATIAL_SAMPLES = 2
MAX_SPATIAL_SAMPLES = 512


def _extract_solid_volumes(res: Any) -> list[dict[str, Any]]:
    """Extract float32 3D solid voxel arrays from both solid_results and solid_3d_results."""
    solids: list[dict[str, Any]] = []
    solid_map = getattr(res, "solid_results", None)
    if isinstance(solid_map, Mapping):
        for name, sres in solid_map.items():
            centers = getattr(sres, "centers_mm", None)
            sizes = getattr(sres, "cell_sizes_mm", None)
            temps = getattr(sres, "temperatures_c", None)
            if centers is None or sizes is None or temps is None:
                continue
            c_arr = np.asarray(centers, dtype=np.float32)
            s_arr = np.asarray(sizes, dtype=np.float32)
            t_arr = np.asarray(temps, dtype=np.float32).ravel()
            if c_arr.ndim != 2 or c_arr.shape[1] != 3 or c_arr.shape[0] == 0 or t_arr.size != c_arr.shape[0]:
                continue
            half = 0.5 * s_arr
            aabb_min = np.min(c_arr - half, axis=0)
            aabb_max = np.max(c_arr + half, axis=0)
            solid_name = str(getattr(sres, "name", None) or name)
            solids.append(
                {
                    "solid_id": solid_name,
                    "name": solid_name,
                    "refdes": None,
                    "kind": "voxel_solid",
                    "centers_mm": c_arr.copy(),
                    "cell_sizes_mm": s_arr.copy(),
                    "temperatures_c": t_arr.copy(),
                    "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                    "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                    "peak_temp_c": float(getattr(sres, "peak_temp_c", float(np.max(t_arr)))),
                    "mean_temp_c": float(getattr(sres, "mean_temp_c", float(np.mean(t_arr)))),
                    "min_temp_c": float(getattr(sres, "min_temp_c", float(np.min(t_arr)))),
                }
            )
    mesh_list = getattr(res, "solid_3d_results", None)
    if isinstance(mesh_list, (list, tuple)):
        seen_ids = {s["solid_id"] for s in solids}
        for idx, mres in enumerate(mesh_list):
            refdes = str(getattr(mres, "refdes", "") or f"SOLID3D_{idx + 1}")
            if refdes in seen_ids:
                continue
            centers = getattr(mres, "centers_mm", None)
            sizes = getattr(mres, "cell_sizes_mm", None)
            temps = getattr(mres, "temperatures_c", None)
            if centers is None or sizes is None or temps is None:
                continue
            c_arr = np.asarray(centers, dtype=np.float32)
            s_arr = np.asarray(sizes, dtype=np.float32)
            t_arr = np.asarray(temps, dtype=np.float32).ravel()
            if c_arr.ndim != 2 or c_arr.shape[1] != 3 or c_arr.shape[0] == 0 or t_arr.size != c_arr.shape[0]:
                continue
            half = 0.5 * s_arr
            aabb_min = np.min(c_arr - half, axis=0)
            aabb_max = np.max(c_arr + half, axis=0)
            snames = tuple(str(n) for n in (getattr(mres, "solid_names", ()) or ()))
            solids.append(
                {
                    "solid_id": refdes,
                    "name": snames[0] if len(snames) == 1 else refdes,
                    "refdes": refdes,
                    "solid_names": snames,
                    "kind": "mesh_solid_3d",
                    "centers_mm": c_arr.copy(),
                    "cell_sizes_mm": s_arr.copy(),
                    "temperatures_c": t_arr.copy(),
                    "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                    "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                    "peak_temp_c": float(getattr(mres, "peak_temp_c", float(np.max(t_arr)))),
                    "mean_temp_c": float(getattr(mres, "mean_temp_c", float(np.mean(t_arr)))),
                    "min_temp_c": float(np.min(t_arr)),
                }
            )
    return solids


def _serialize_solid_voxels(solids: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize float32 3D solid voxel volumes into compact JSON-ready dicts."""
    out: list[dict[str, Any]] = []
    for s in solids:
        c_arr = np.asarray(s["centers_mm"], dtype=np.float32)
        s_arr = np.asarray(s["cell_sizes_mm"], dtype=np.float32)
        t_arr = np.asarray(s["temperatures_c"], dtype=np.float32).ravel()
        out.append(
            {
                "solid_id": s["solid_id"],
                "name": s["name"],
                "refdes": s.get("refdes"),
                "kind": s.get("kind", "voxel_solid"),
                "voxel_count": int(t_arr.size),
                "aabb_min_mm": [round(float(v), 4) for v in s["aabb_min_mm"]],
                "aabb_max_mm": [round(float(v), 4) for v in s["aabb_max_mm"]],
                "peak_temp_c": round(float(s["peak_temp_c"]), 2),
                "mean_temp_c": round(float(s["mean_temp_c"]), 2),
                "min_temp_c": round(float(s["min_temp_c"]), 2),
                "centers_mm": np.round(c_arr.ravel(), 4).tolist(),
                "cell_sizes_mm": np.round(s_arr.ravel(), 4).tolist(),
                "temperatures_c": np.round(t_arr, 2).tolist(),
            }
        )
    return out


def _deserialize_solid_voxels(raw_list: Any) -> list[dict[str, Any]]:
    """Reconstruct float32 3D solid voxel volumes from serialized dicts."""
    if not isinstance(raw_list, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        c_raw = item.get("centers_mm")
        s_raw = item.get("cell_sizes_mm")
        t_raw = item.get("temperatures_c")
        if c_raw is None or s_raw is None or t_raw is None:
            continue
        t_arr = np.asarray(t_raw, dtype=np.float32).ravel()
        n = int(t_arr.size)
        if n == 0:
            continue
        c_arr = np.asarray(c_raw, dtype=np.float32).reshape(n, 3)
        s_arr = np.asarray(s_raw, dtype=np.float32).reshape(n, 3)
        half = 0.5 * s_arr
        aabb_min = np.min(c_arr - half, axis=0)
        aabb_max = np.max(c_arr + half, axis=0)
        sid = str(item.get("solid_id") or item.get("name") or "solid")
        out.append(
            {
                "solid_id": sid,
                "name": str(item.get("name") or sid),
                "refdes": item.get("refdes"),
                "kind": str(item.get("kind") or "voxel_solid"),
                "centers_mm": c_arr,
                "cell_sizes_mm": s_arr,
                "temperatures_c": t_arr,
                "aabb_min_mm": (float(aabb_min[0]), float(aabb_min[1]), float(aabb_min[2])),
                "aabb_max_mm": (float(aabb_max[0]), float(aabb_max[1]), float(aabb_max[2])),
                "peak_temp_c": float(item.get("peak_temp_c", float(np.max(t_arr)))),
                "mean_temp_c": float(item.get("mean_temp_c", float(np.mean(t_arr)))),
                "min_temp_c": float(item.get("min_temp_c", float(np.min(t_arr)))),
            }
        )
    return out


def _estimate_volume_bytes(entry: Mapping[str, Any]) -> int:
    """Estimate memory footprint in bytes for LRU ceiling enforcement."""
    total = 0
    temp = entry.get("temperature_c")
    if isinstance(temp, np.ndarray):
        total += int(temp.nbytes)
    mask = entry.get("board_mask")
    if isinstance(mask, np.ndarray):
        total += int(mask.nbytes)
    for solid in entry.get("solids") or ():
        for k in ("centers_mm", "cell_sizes_mm", "temperatures_c"):
            arr = solid.get(k)
            if isinstance(arr, np.ndarray):
                total += int(arr.nbytes)
    for snap in entry.get("snapshots") or ():
        stemp = snap.get("temperature_c")
        if isinstance(stemp, np.ndarray):
            total += int(stemp.nbytes)
        for solid in snap.get("solids") or ():
            for k in ("centers_mm", "cell_sizes_mm", "temperatures_c"):
                arr = solid.get(k)
                if isinstance(arr, np.ndarray):
                    total += int(arr.nbytes)
    return total


def _build_cached_snapshots(tr_res: Any) -> list[dict[str, Any]] | None:
    """Extract float32 transient snapshot frames and 3D solids for spatial cache storage."""
    if tr_res is None or not tr_res.snapshots:
        return None
    cached_snapshots: list[dict[str, Any]] = []
    for s_time, s_res in zip(tr_res.snapshot_times_s, tr_res.snapshots, strict=True):
        s_disp = s_res.peak_map_c if s_res.peak_map_c is not None else s_res.temperature_c
        cached_snapshots.append(
            {
                "time_s": float(s_time),
                "temperature_c": np.asarray(s_disp, dtype=np.float32).copy(),
                "solids": _extract_solid_volumes(s_res),
            }
        )
    return cached_snapshots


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
    solids: list[dict[str, Any]] | None = None,
    snapshots: list[dict[str, Any]] | None = None,
) -> None:
    key = str(scenario_key or "").strip()
    if not key:
        return
    if temperature_c.ndim != 3 or temperature_c.size == 0 or nx <= 0 or ny <= 0 or dx_mm <= 0:
        return
    if int(temperature_c.size) > _MAX_CACHED_TRIAL_FIELD_SAMPLES * 4:
        return
    norm_solids: list[dict[str, Any]] = []
    for s in solids or ():
        norm_solids.append(
            {
                **s,
                "centers_mm": np.asarray(s["centers_mm"], dtype=np.float32),
                "cell_sizes_mm": np.asarray(s["cell_sizes_mm"], dtype=np.float32),
                "temperatures_c": np.asarray(s["temperatures_c"], dtype=np.float32).ravel(),
            }
        )
    norm_snapshots: list[dict[str, Any]] = []
    for snap in snapshots or ():
        s_solids = [
            {
                **ss,
                "centers_mm": np.asarray(ss["centers_mm"], dtype=np.float32),
                "cell_sizes_mm": np.asarray(ss["cell_sizes_mm"], dtype=np.float32),
                "temperatures_c": np.asarray(ss["temperatures_c"], dtype=np.float32).ravel(),
            }
            for ss in (snap.get("solids") or ())
        ]
        norm_snapshots.append(
            {
                "time_s": float(snap["time_s"]),
                "temperature_c": np.asarray(snap["temperature_c"], dtype=np.float32),
                "solids": s_solids,
            }
        )
    clean_geom = str(geometry_hash or "").strip()
    entry: dict[str, Any] = {
        "scenario_key": key,
        "volume_key": key,
        "geometry_hash": clean_geom,
        "layer_names": tuple(str(n) for n in layer_names),
        "layer_z_mm": tuple(float(z) for z in layer_z_mm),
        "origin_mm": (float(origin_mm[0]), float(origin_mm[1])),
        "dx_mm": float(dx_mm),
        "nx": int(nx),
        "ny": int(ny),
        "temperature_c": np.asarray(temperature_c, dtype=np.float32),
        "board_mask": np.asarray(board_mask, dtype=bool) if board_mask is not None else None,
        "ambient_temp_c": float(ambient_temp_c),
        "solids": norm_solids,
        "snapshots": norm_snapshots,
    }
    entry["_bytes"] = _estimate_volume_bytes(entry)
    facade = sys.modules.get("eprjphys.orchestration.thermal_study")
    max_entries = int(getattr(facade, "_MAX_TRIAL_CACHE", _MAX_TRIAL_CACHE)) if facade is not None else _MAX_TRIAL_CACHE
    max_bytes = (
        int(getattr(facade, "_MAX_SPATIAL_CACHE_BYTES", _MAX_SPATIAL_CACHE_BYTES))
        if facade is not None
        else _MAX_SPATIAL_CACHE_BYTES
    )
    with _THERMAL_CACHE_LOCK:
        _THERMAL_SPATIAL_CACHE[key] = entry
        _THERMAL_SPATIAL_CACHE.move_to_end(key)
        if clean_geom:
            _THERMAL_SPATIAL_LATEST_BY_GEOM[clean_geom] = key
        total_bytes = sum(int(v.get("_bytes", 0)) for v in _THERMAL_SPATIAL_CACHE.values())
        while len(_THERMAL_SPATIAL_CACHE) > max_entries or (
            total_bytes > max_bytes and len(_THERMAL_SPATIAL_CACHE) > 1
        ):
            evicted_key, evicted_val = _THERMAL_SPATIAL_CACHE.popitem(last=False)
            total_bytes -= int(evicted_val.get("_bytes", 0))
            ev_geom = evicted_val.get("geometry_hash")
            if ev_geom and _THERMAL_SPATIAL_LATEST_BY_GEOM.get(ev_geom) == evicted_key:
                # Re-point to the newest remaining entry for this geometry if any.
                replacement = None
                for rk in reversed(_THERMAL_SPATIAL_CACHE):
                    if _THERMAL_SPATIAL_CACHE[rk].get("geometry_hash") == ev_geom:
                        replacement = rk
                        break
                if replacement is not None:
                    _THERMAL_SPATIAL_LATEST_BY_GEOM[ev_geom] = replacement
                else:
                    _THERMAL_SPATIAL_LATEST_BY_GEOM.pop(ev_geom, None)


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
        grids.append(np.asarray(raw, dtype=np.float32).reshape(ny, nx))
    if not grids:
        return None
    raw_mask = payload.get("board_mask")
    mask_arr: np.ndarray | None = None
    if isinstance(raw_mask, np.ndarray) and raw_mask.shape == (ny, nx):
        mask_arr = np.asarray(raw_mask, dtype=bool)
    elif isinstance(raw_mask, (list, tuple)):
        try:
            cand = np.asarray(raw_mask, dtype=bool).reshape(ny, nx)
            mask_arr = cand
        except ValueError:
            mask_arr = None
    snapshots: list[dict[str, Any]] = []
    tr_block = payload.get("transient")
    if isinstance(tr_block, Mapping) and isinstance(tr_block.get("snapshots"), list):
        for snap in tr_block["snapshots"]:
            if not isinstance(snap, Mapping):
                continue
            s_fields = snap.get("fields")
            if not isinstance(s_fields, list) or not s_fields:
                continue
            s_grids: list[np.ndarray] = []
            for sf in s_fields:
                if not isinstance(sf, Mapping):
                    continue
                sraw = sf.get("temp_c")
                if isinstance(sraw, (list, tuple)) and len(sraw) == nx * ny:
                    s_grids.append(np.asarray(sraw, dtype=np.float32).reshape(ny, nx))
            if len(s_grids) == len(grids):
                snapshots.append(
                    {
                        "time_s": float(snap.get("time_s", 0.0)),
                        "temperature_c": np.stack(s_grids, axis=0),
                        "solids": _deserialize_solid_voxels(snap.get("solid_voxels")),
                    }
                )
    scen_val = str(payload.get("scenario_key") or payload.get("volume_key") or "").strip()
    vol_val = str(payload.get("volume_key") or payload.get("scenario_key") or "").strip()
    return {
        "scenario_key": scen_val,
        "volume_key": vol_val,
        "geometry_hash": str(payload.get("geometry_hash") or "").strip(),
        "layer_names": tuple(layer_names),
        "layer_z_mm": tuple(layer_z),
        "origin_mm": (float(origin[0]), float(origin[1])),
        "dx_mm": dx_mm,
        "nx": nx,
        "ny": ny,
        "temperature_c": np.stack(grids, axis=0),
        "board_mask": mask_arr,
        "ambient_temp_c": float(payload.get("ambient_temp_c", 25.0)),
        "solids": _deserialize_solid_voxels(payload.get("solid_voxels")),
        "snapshots": snapshots,
    }


def resolve_cached_thermal_volume(
    geometry_hash: str | None = None,
    *,
    volume_key: str | None = None,
    scenario_key: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the cached multilayer/3D thermal volume by exact volume/scenario key or strict geometry hash."""
    geom = str(geometry_hash or "").strip()
    if volume_key is not None or scenario_key is not None:
        vk = str(volume_key or "").strip() if volume_key is not None else None
        sk = str(scenario_key or "").strip() if scenario_key is not None else None
        if vk is not None and sk is not None and vk != sk:
            return None
        scen = vk if vk is not None else (sk or "")
        if not scen:
            return None
        with _THERMAL_CACHE_LOCK:
            hit = _THERMAL_SPATIAL_CACHE.get(scen)
            if hit is not None and (not geom or hit.get("geometry_hash") == geom):
                _THERMAL_SPATIAL_CACHE.move_to_end(scen)
                return hit
            # Fallback: inspect _THERMAL_TRIAL_CACHE (most recent first) for exact scenario/volume match.
            for key in reversed(_THERMAL_TRIAL_CACHE):
                vol = _volume_from_trial_payload(_THERMAL_TRIAL_CACHE[key])
                if (
                    vol is not None
                    and (vol["scenario_key"] == scen or vol["volume_key"] == scen)
                    and bool(vol["geometry_hash"])
                    and (not geom or vol["geometry_hash"] == geom)
                ):
                    return vol
        return None

    if not geom:
        return None
    with _THERMAL_CACHE_LOCK:
        latest_key = _THERMAL_SPATIAL_LATEST_BY_GEOM.get(geom)
        if latest_key and latest_key in _THERMAL_SPATIAL_CACHE:
            _THERMAL_SPATIAL_CACHE.move_to_end(latest_key)
            return _THERMAL_SPATIAL_CACHE[latest_key]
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
            if (
                vol["geometry_hash"] == geom
                or (vol["scenario_key"] and vol["scenario_key"] == geom)
                or (vol["volume_key"] and vol["volume_key"] == geom)
            ):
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


def _select_volume_frame(
    vol: Mapping[str, Any],
    *,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> tuple[np.ndarray, list[dict[str, Any]], dict[str, Any] | None]:
    """Select base or transient snapshot frame (with linear time interpolation when between snapshots)."""
    if time_s is not None and snapshot_index is not None:
        raise ValueError("不能同时指定 time_s 和 snapshot_index")
    base_temps = vol["temperature_c"]
    base_solids = list(vol.get("solids") or ())
    if time_s is None and snapshot_index is None:
        return base_temps, base_solids, None

    snapshots = vol.get("snapshots") or ()
    if not snapshots:
        raise ValueError("当前热分析结果不包含瞬态快照数据")

    if snapshot_index is not None:
        if isinstance(snapshot_index, bool) or not isinstance(snapshot_index, int):
            raise ValueError("snapshot_index 必须为整数")
        if snapshot_index < 0 or snapshot_index >= len(snapshots):
            raise ValueError(
                f"snapshot_index 超出范围: {snapshot_index} (有效范围 0~{len(snapshots) - 1})"
            )
        snap = snapshots[snapshot_index]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "time_s": round(float(snap["time_s"]), 6),
                "snapshot_index": snapshot_index,
                "time_interpolation": "exact",
            },
        )

    assert time_s is not None
    if isinstance(time_s, bool) or not math.isfinite(float(time_s)):
        raise ValueError("time_s 必须为有限数值")
    t_req = float(time_s)
    times = [float(s["time_s"]) for s in snapshots]
    if len(snapshots) == 1 or t_req <= times[0]:
        snap = snapshots[0]
        mode = "exact" if abs(t_req - times[0]) <= 1e-9 else "clamped"
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(times[0], 6),
                "snapshot_index": 0,
                "time_interpolation": mode,
            },
        )
    if t_req >= times[-1]:
        idx = len(snapshots) - 1
        snap = snapshots[idx]
        mode = "exact" if abs(t_req - times[-1]) <= 1e-9 else "clamped"
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(times[-1], 6),
                "snapshot_index": idx,
                "time_interpolation": mode,
            },
        )
    lo = 0
    for i in range(len(times) - 1):
        if times[i] <= t_req <= times[i + 1]:
            lo = i
            break
    hi = lo + 1
    t0, t1 = times[lo], times[hi]
    if abs(t_req - t0) <= 1e-9:
        snap = snapshots[lo]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(t0, 6),
                "snapshot_index": lo,
                "time_interpolation": "exact",
            },
        )
    if abs(t_req - t1) <= 1e-9:
        snap = snapshots[hi]
        return (
            snap["temperature_c"],
            list(snap.get("solids") or ()),
            {
                "requested_time_s": round(t_req, 6),
                "time_s": round(t1, 6),
                "snapshot_index": hi,
                "time_interpolation": "exact",
            },
        )
    alpha = (t_req - t0) / max(1e-12, t1 - t0)
    s0, s1 = snapshots[lo], snapshots[hi]
    interp_temps = (
        (1.0 - alpha) * np.asarray(s0["temperature_c"], dtype=np.float64)
        + alpha * np.asarray(s1["temperature_c"], dtype=np.float64)
    ).astype(np.float32)
    solids0 = {s["solid_id"]: s for s in (s0.get("solids") or ())}
    solids1 = {s["solid_id"]: s for s in (s1.get("solids") or ())}
    interp_solids: list[dict[str, Any]] = []
    for sid, sd0 in solids0.items():
        sd1 = solids1.get(sid)
        if sd1 is not None and sd0["temperatures_c"].shape == sd1["temperatures_c"].shape:
            t_interp = (
                (1.0 - alpha) * sd0["temperatures_c"].astype(np.float64)
                + alpha * sd1["temperatures_c"].astype(np.float64)
            ).astype(np.float32)
            interp_solids.append(
                {
                    **sd0,
                    "temperatures_c": t_interp,
                    "peak_temp_c": float(np.max(t_interp)),
                    "mean_temp_c": float(np.mean(t_interp)),
                    "min_temp_c": float(np.min(t_interp)),
                }
            )
        else:
            interp_solids.append(sd0)
    return (
        interp_temps,
        interp_solids,
        {
            "requested_time_s": round(t_req, 6),
            "time_s": round(t_req, 6),
            "snapshot_indices": [lo, hi],
            "snapshot_times_s": [round(t0, 6), round(t1, 6)],
            "interpolation_weight": round(float(alpha), 4),
            "time_interpolation": "linear",
        },
    )


def _sample_solid_voxel(
    solids: list[dict[str, Any]],
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> dict[str, Any] | None:
    """Return voxel temperature and solid metadata if (x, y, z) falls inside a 3D solid voxel."""
    if not solids:
        return None
    tol = 1.0e-5
    best: tuple[float, dict[str, Any]] | None = None
    for s in solids:
        bmin = s["aabb_min_mm"]
        bmax = s["aabb_max_mm"]
        if (
            x_mm < bmin[0] - tol
            or x_mm > bmax[0] + tol
            or y_mm < bmin[1] - tol
            or y_mm > bmax[1] + tol
            or z_mm < bmin[2] - tol
            or z_mm > bmax[2] + tol
        ):
            continue
        centers = s["centers_mm"]
        half = 0.5 * s["cell_sizes_mm"] + tol
        dx = np.abs(centers[:, 0] - x_mm)
        dy = np.abs(centers[:, 1] - y_mm)
        dz = np.abs(centers[:, 2] - z_mm)
        hits = np.flatnonzero((dx <= half[:, 0]) & (dy <= half[:, 1]) & (dz <= half[:, 2]))
        if hits.size == 0:
            continue
        dist2 = dx[hits] ** 2 + dy[hits] ** 2 + dz[hits] ** 2
        local_idx = int(hits[int(np.argmin(dist2))])
        d2 = float(np.min(dist2))
        if best is None or d2 < best[0]:
            c = centers[local_idx]
            sz = s["cell_sizes_mm"][local_idx]
            best = (
                d2,
                {
                    "temp_c": float(s["temperatures_c"][local_idx]),
                    "solid_id": s["solid_id"],
                    "solid_name": s["name"],
                    "refdes": s.get("refdes"),
                    "voxel_index": local_idx,
                    "voxel_center_mm": [round(float(c[0]), 4), round(float(c[1]), 4), round(float(c[2]), 4)],
                    "voxel_size_mm": [round(float(sz[0]), 4), round(float(sz[1]), 4), round(float(sz[2]), 4)],
                },
            )
    return best[1] if best is not None else None


def _sample_board_at_z(
    vol: Mapping[str, Any],
    temps: np.ndarray,
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> tuple[float | None, dict[str, Any] | None]:
    """Sample PCB copper layers at arbitrary z_mm via exact layer hit or linear Z interpolation."""
    layer_z = [float(z) for z in vol["layer_z_mm"]]
    layer_names = vol["layer_names"]
    if not layer_z:
        return None, None
    order = sorted(range(len(layer_z)), key=lambda i: layer_z[i])
    z_lo_all = layer_z[order[0]]
    z_hi_all = layer_z[order[-1]]
    tol = 1.0e-4
    if z_mm < z_lo_all - tol or z_mm > z_hi_all + tol:
        return None, None
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    for idx in order:
        if abs(z_mm - layer_z[idx]) <= tol:
            val = _bilinear_sample_grid(temps[idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
            if val is None:
                return None, None
            return val, {
                "source": "pcb_layer",
                "interpolation": "exact",
                "layer": layer_names[idx],
                "z_mm": round(layer_z[idx], 4),
            }
    lo_idx = order[0]
    hi_idx = order[-1]
    for a, b in zip(order, order[1:], strict=False):
        if layer_z[a] <= z_mm <= layer_z[b]:
            lo_idx, hi_idx = a, b
            break
    t_lo = _bilinear_sample_grid(temps[lo_idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
    t_hi = _bilinear_sample_grid(temps[hi_idx], nx, ny, ox, oy, dx, x_mm, y_mm, mask)
    if t_lo is None or t_hi is None:
        return None, None
    dz = max(1.0e-9, layer_z[hi_idx] - layer_z[lo_idx])
    alpha = (z_mm - layer_z[lo_idx]) / dz
    val = (1.0 - alpha) * t_lo + alpha * t_hi
    return val, {
        "source": "pcb_interlayer",
        "interpolation": "linear_z",
        "lower_layer": layer_names[lo_idx],
        "upper_layer": layer_names[hi_idx],
        "lower_z_mm": round(layer_z[lo_idx], 4),
        "upper_z_mm": round(layer_z[hi_idx], 4),
        "weight": round(float(alpha), 4),
    }


def _sample_point_3d(
    vol: Mapping[str, Any],
    temps: np.ndarray,
    solids: list[dict[str, Any]],
    x_mm: float,
    y_mm: float,
    z_mm: float,
) -> tuple[float | None, str, dict[str, Any] | None]:
    """Sample a 3D point checking coupled 3D solid voxels first, then PCB layers/interlayer Z."""
    solid_hit = _sample_solid_voxel(solids, x_mm, y_mm, z_mm)
    if solid_hit is not None:
        return float(solid_hit["temp_c"]), "solid_3d", solid_hit
    board_val, board_meta = _sample_board_at_z(vol, temps, x_mm, y_mm, z_mm)
    if board_val is not None and board_meta is not None:
        return float(board_val), str(board_meta["source"]), board_meta
    return None, "out_of_bounds", None


def _sample_solids_cross_section(
    solids: list[dict[str, Any]],
    xs: list[float],
    ys: list[float],
) -> list[dict[str, Any]]:
    """Sample 3D solid voxel slices along the vertical plane defined by (xs, ys)."""
    if not solids or not xs:
        return []
    x_min_seg, x_max_seg = min(xs), max(xs)
    y_min_seg, y_max_seg = min(ys), max(ys)
    out: list[dict[str, Any]] = []
    for s in solids:
        bmin = s["aabb_min_mm"]
        bmax = s["aabb_max_mm"]
        if (
            x_max_seg < bmin[0] - 1e-5
            or x_min_seg > bmax[0] + 1e-5
            or y_max_seg < bmin[1] - 1e-5
            or y_min_seg > bmax[1] + 1e-5
        ):
            continue
        z_levels = np.unique(np.round(s["centers_mm"][:, 2].astype(np.float64), 4))
        rows: list[dict[str, Any]] = []
        any_hit = False
        for zv in z_levels:
            z_f = float(zv)
            row_temps: list[float | None] = []
            row_hit = False
            for xk, yk in zip(xs, ys, strict=True):
                hit = _sample_solid_voxel([s], xk, yk, z_f)
                if hit is not None:
                    row_temps.append(_round_temp(hit["temp_c"]))
                    row_hit = True
                    any_hit = True
                else:
                    row_temps.append(None)
            if row_hit:
                rows.append({"z_mm": round(z_f, 4), "temp_c": row_temps})
        if any_hit:
            out.append(
                {
                    "solid_id": s["solid_id"],
                    "solid_name": s["name"],
                    "refdes": s.get("refdes"),
                    "z_min_mm": round(float(bmin[2]), 4),
                    "z_max_mm": round(float(bmax[2]), 4),
                    "rows": rows,
                }
            )
    return out


def thermal_probe_point(
    volume_or_trial: Mapping[str, Any],
    x_mm: float,
    y_mm: float,
    *,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample all solved copper layers (and optional 3D solid / arbitrary Z / transient frame) at (x, y)."""
    vol = _coerce_volume(volume_or_trial)
    x = float(x_mm)
    y = float(y_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    layers_out: list[dict[str, Any]] = []
    valid_temps: list[tuple[float, float]] = []
    for idx, lname in enumerate(vol["layer_names"]):
        lz_mm = float(vol["layer_z_mm"][idx])
        val = _bilinear_sample_grid(temps[idx], nx, ny, ox, oy, dx, x, y, mask)
        t_rounded = _round_temp(val)
        layers_out.append({"layer": lname, "z_mm": round(lz_mm, 4), "temp_c": t_rounded})
        if val is not None:
            valid_temps.append((lz_mm, val))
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
    out: dict[str, Any] = {
        "x_mm": round(x, 4),
        "y_mm": round(y, 4),
        "in_bounds": in_bounds,
        "layers": layers_out,
        "top_temp_c": top_temp,
        "bottom_temp_c": bottom_temp,
        "delta_z_c": delta_z,
        "grad_z_c_per_mm": grad_z,
    }
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        val_3d, source, meta = _sample_point_3d(vol, temps, solids, x, y, zf)
        out["z_mm"] = round(zf, 4)
        out["temp_c"] = _round_temp(val_3d)
        out["sample_source"] = source
        if val_3d is not None:
            out["in_bounds"] = True
        if source == "solid_3d" and meta is not None:
            out["solid"] = {k: v for k, v in meta.items() if k != "temp_c"}
        elif meta is not None:
            out["z_interpolation"] = meta
    return out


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
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample a 1D temperature profile along segment (x0, y0) -> (x1, y1) on one copper layer or at z_mm."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
    mask = vol.get("board_mask")
    length_mm = math.hypot(x1 - x0, y1 - y0)
    s_mm: list[float] = []
    temp_c: list[float | None] = []
    finite_vals: list[float] = []
    solid_ids_seen: set[str] = set()
    sources_list: list[str] = []
    z_interp_meta: dict[str, Any] | None = None

    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        for k in range(n):
            u = k / (n - 1)
            xk = x0 + (x1 - x0) * u
            yk = y0 + (y1 - y0) * u
            s_mm.append(round(length_mm * u, 3))
            val, src, meta = _sample_point_3d(vol, temps, solids, xk, yk, zf)
            temp_c.append(_round_temp(val))
            sources_list.append(src)
            if val is not None:
                finite_vals.append(val)
            if src == "solid_3d" and meta is not None:
                solid_ids_seen.add(str(meta["solid_id"]))
            elif z_interp_meta is None and meta is not None and src in ("pcb_layer", "pcb_interlayer"):
                z_interp_meta = meta
        layer_label = (
            str(z_interp_meta["layer"])
            if z_interp_meta is not None and z_interp_meta.get("layer")
            else f"z={round(zf, 4)}mm"
        )
        out: dict[str, Any] = {
            "x0_mm": round(x0, 4),
            "y0_mm": round(y0, 4),
            "x1_mm": round(x1, 4),
            "y1_mm": round(y1, 4),
            "length_mm": round(length_mm, 3),
            "n_samples": n,
            "layer": layer_label,
            "z_mm": round(zf, 4),
            "s_mm": s_mm,
            "temp_c": temp_c,
            "min_temp_c": _round_temp(min(finite_vals)) if finite_vals else None,
            "max_temp_c": _round_temp(max(finite_vals)) if finite_vals else None,
            "sample_sources": sources_list,
        }
        if solid_ids_seen:
            out["solid_ids"] = sorted(solid_ids_seen)
        if z_interp_meta is not None:
            out["z_interpolation"] = z_interp_meta
    else:
        layer_idx = _resolve_layer_index(vol["layer_names"], layer)
        grid = temps[layer_idx]
        for k in range(n):
            u = k / (n - 1)
            xk = x0 + (x1 - x0) * u
            yk = y0 + (y1 - y0) * u
            s_mm.append(round(length_mm * u, 3))
            val = _bilinear_sample_grid(grid, nx, ny, ox, oy, dx, xk, yk, mask)
            temp_c.append(_round_temp(val))
            if val is not None:
                finite_vals.append(val)
        out = {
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
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    return out


def thermal_cross_section(
    volume_or_trial: Mapping[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    *,
    n_samples: int = 32,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    """Sample a 2D T(s, z) cross-section slice along (x0, y0) -> (x1, y1) across all copper layers & 3D solids."""
    vol = _coerce_volume(volume_or_trial)
    n = _validate_n_samples(n_samples)
    x0, y0, x1, y1 = float(x0_mm), float(y0_mm), float(x1_mm), float(y1_mm)
    temps, solids, time_meta = _select_volume_frame(vol, time_s=time_s, snapshot_index=snapshot_index)
    ox, oy = vol["origin_mm"]
    dx = vol["dx_mm"]
    nx = vol["nx"]
    ny = vol["ny"]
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
    solids_out = _sample_solids_cross_section(solids, xs, ys)
    for sd in solids_out:
        for srow in sd["rows"]:
            for tv in srow["temp_c"]:
                if tv is not None:
                    finite_vals.append(float(tv))
    out: dict[str, Any] = {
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
    if solids_out:
        out["solids"] = solids_out
    if z_mm is not None:
        if isinstance(z_mm, bool) or not math.isfinite(float(z_mm)):
            raise ValueError("z_mm 必须为有限数值")
        zf = float(z_mm)
        z_temps: list[float | None] = []
        z_sources: list[str] = []
        z_solid_ids: set[str] = set()
        for xk, yk in zip(xs, ys, strict=True):
            val, src, meta = _sample_point_3d(vol, temps, solids, xk, yk, zf)
            z_temps.append(_round_temp(val))
            z_sources.append(src)
            if val is not None:
                finite_vals.append(val)
            if src == "solid_3d" and meta is not None:
                z_solid_ids.add(str(meta["solid_id"]))
        out["z_mm"] = round(zf, 4)
        out["z_slice"] = {
            "z_mm": round(zf, 4),
            "temp_c": z_temps,
            "sample_sources": z_sources,
            **({"solid_ids": sorted(z_solid_ids)} if z_solid_ids else {}),
        }
        out["min_temp_c"] = _round_temp(min(finite_vals)) if finite_vals else None
        out["max_temp_c"] = _round_temp(max(finite_vals)) if finite_vals else None
    if vol.get("volume_key"):
        out["volume_key"] = vol["volume_key"]
    if time_meta is not None:
        out.update(time_meta)
    return out


def _attach_trial_transient_payload(
    out_payload: dict[str, Any],
    *,
    tr_res: Any,
    tr_opts: Any,
    board_area_frac: np.ndarray,
    layer_names: list[str] | tuple[str, ...],
    layer_z_mm: list[float] | tuple[float, ...],
    layer_indices: list[int],
    ambient: float,
    min_temp_c: float,
    all_converged: bool,
    all_balanced: bool,
    max_bal_err: float,
    comparison: bool = False,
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
            dict(
                layer=layer_names[i],
                z_mm=layer_z_mm[i],
                temp_c=np.round(s_disp[i].ravel(), 4).tolist(),
            )
            for i in layer_indices
        ]
        s_solids = _extract_solid_volumes(s_res)
        snap_item = dict(
            time_s=float(s_time),
            peak_temp_c=float(s_res.peak_temp_c),
            min_temp_c=s_min,
            mean_temp_c=float(s_res.mean_temp_c),
            total_power_w=float(s_res.total_power_w),
            fields=s_fields,
        )
        if s_solids and not comparison:
            snap_item["solid_voxels"] = _serialize_solid_voxels(s_solids)
        snap_payloads.append(snap_item)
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

"""Canonical-digest cache keys, response cloning, and LRU caching for thermal catalog and trials."""

from __future__ import annotations

import copy
import sys
from collections.abc import Mapping
from typing import Any

from eprjphys.core.intent import PowerIntent
from eprjphys.core.payload import canonical_digest
from eprjphys.orchestration.thermal_catalog import thermal_catalog as _default_thermal_catalog
from eprjphys.orchestration.thermal_spatial import (
    _MAX_CACHED_TRIAL_FIELD_SAMPLES,
    _MAX_CATALOG_CACHE,
    _MAX_TRIAL_CACHE,
    _THERMAL_CACHE_LOCK,
    _THERMAL_CATALOG_CACHE,
    _THERMAL_SPATIAL_CACHE,
    _THERMAL_SPATIAL_LATEST_BY_GEOM,
    _THERMAL_TRIAL_CACHE,
)
from eprjphys.orchestration.thermal_trial_runner import (
    _OPERATORS,
    _stage,
)
from eprjphys.orchestration.thermal_trial_runner import (
    thermal_trial as _default_thermal_trial,
)


def _clone_solid_voxels(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [
        {
            **{k: v for k, v in s.items() if k not in ("centers_mm", "cell_sizes_mm", "temperatures_c")},
            "centers_mm": list(s.get("centers_mm") or ()),
            "cell_sizes_mm": list(s.get("cell_sizes_mm") or ()),
            "temperatures_c": list(s.get("temperatures_c") or ()),
        }
        for s in raw
        if isinstance(s, Mapping)
    ]


def _clone_trial_response(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Clone a cached thermal trial dict without recursive deepcopy overhead on large 2D float lists."""
    out = {
        k: (v if k in ("fields", "transient", "solid_voxels") else copy.deepcopy(v))
        for k, v in payload.items()
    }
    if isinstance(payload.get("fields"), list):
        out["fields"] = [
            {
                "layer": f["layer"],
                **({"z_mm": float(f["z_mm"])} if "z_mm" in f and f["z_mm"] is not None else {}),
                "temp_c": list(f["temp_c"]),
            }
            for f in payload["fields"]
        ]
    if isinstance(payload.get("solid_voxels"), list):
        out["solid_voxels"] = _clone_solid_voxels(payload["solid_voxels"])
    if isinstance(payload.get("transient"), Mapping):
        tr_src = payload["transient"]
        tr_copy = {
            k: (v if k == "snapshots" else copy.deepcopy(v))
            for k, v in tr_src.items()
        }
        if isinstance(tr_src.get("snapshots"), list):
            tr_copy["snapshots"] = [
                {
                    **{sk: sv for sk, sv in snap.items() if sk not in ("fields", "solid_voxels")},
                    "fields": [
                        {
                            "layer": sf["layer"],
                            **({"z_mm": float(sf["z_mm"])} if "z_mm" in sf and sf["z_mm"] is not None else {}),
                            "temp_c": list(sf["temp_c"]),
                        }
                        for sf in (snap.get("fields") or ())
                    ],
                    **(
                        {"solid_voxels": _clone_solid_voxels(snap["solid_voxels"])}
                        if isinstance(snap.get("solid_voxels"), list)
                        else {}
                    ),
                }
                for snap in tr_src["snapshots"]
            ]
        out["transient"] = tr_copy
    return out


def _coerce_digestable(obj: Any) -> Any:
    """Convert exotic non-JSON leaves to strings while preserving canonical container structure."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Mapping):
        return {str(k): _coerce_digestable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_coerce_digestable(x) for x in obj]
    if isinstance(obj, (set, frozenset)):
        return [_coerce_digestable(x) for x in obj]
    return str(obj)


def _json_digest(obj: Any) -> str:
    """Return a 64-hex-character canonical SHA-256 digest of `obj`."""
    try:
        return canonical_digest(obj, length=64)
    except TypeError:
        return canonical_digest(_coerce_digestable(obj), length=64)


def _pinout_digest(pinout: Any) -> str:
    if pinout is None:
        return ""
    comps = getattr(pinout, "components", None) or ()
    rows = [
        (
            str(getattr(c, "designator", "")),
            str(getattr(c, "value", "")),
            str(getattr(c, "symbol", "")),
            str(getattr(c, "footprint", "")),
            sorted((str(k), str(v)) for k, v in (getattr(c, "device", None) or {}).items() if v),
        )
        for c in comps
    ]
    rows.sort()
    return _json_digest(rows)


def _intent_digest(intent: PowerIntent | None) -> str:
    if intent is None:
        return ""
    return _json_digest(intent.to_compact_dict())


def _components_digest(board) -> str:
    rows = [
        (
            str(c.refdes or ""),
            str(c.value or ""),
            str(c.footprint_name or ""),
            str(c.footprint or ""),
            bool(c.dnp),
            round(float(c.x_mm), 4),
            round(float(c.y_mm), 4),
            str(c.layer or ""),
            sorted((str(k), str(v)) for k, v in (c.attributes or {}).items() if v is not None),
        )
        for c in (getattr(board, "components", ()) or ())
    ]
    rows.sort()
    return _json_digest(rows)


def _active_grid_budget() -> int | None:
    from eprjphys.core.performance_mode import current_performance_budget

    budget = current_performance_budget()
    if budget is not None and budget.enabled:
        return int(budget.max_grid_cells)
    return None


def clear_thermal_study_cache() -> None:
    """Clear in-memory LRU caches for `thermal_catalog` and `thermal_trial`."""
    with _THERMAL_CACHE_LOCK:
        _THERMAL_CATALOG_CACHE.clear()
        _THERMAL_TRIAL_CACHE.clear()
        _THERMAL_SPATIAL_CACHE.clear()
        _THERMAL_SPATIAL_LATEST_BY_GEOM.clear()
        _OPERATORS.clear()


def _resolve_facade_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("eprjphys.orchestration.thermal_study")
    if facade is not None:
        fn = getattr(facade, name, None)
        if fn is not None:
            return fn
    return default


def cached_thermal_catalog(
    board,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Return a deep-copied `thermal_catalog` response cached by `(vault, geometry, components, pinout, intent)`."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    key = _json_digest(
        {
            "v": vault_key_fingerprint(),
            "g": geometry_hash,
            "c": _components_digest(board),
            "p": _pinout_digest(pinout),
            "i": _intent_digest(intent),
        }
    )
    if not force_refresh:
        with _THERMAL_CACHE_LOCK:
            hit = _THERMAL_CATALOG_CACHE.get(key)
            if hit is not None:
                _THERMAL_CATALOG_CACHE.move_to_end(key)
                return copy.deepcopy(hit)
    catalog_fn = _resolve_facade_attr("thermal_catalog", _default_thermal_catalog)
    computed = catalog_fn(board, pinout=pinout, intent=intent)
    with _THERMAL_CACHE_LOCK:
        _THERMAL_CATALOG_CACHE[key] = copy.deepcopy(computed)
        _THERMAL_CATALOG_CACHE.move_to_end(key)
        while len(_THERMAL_CATALOG_CACHE) > _MAX_CATALOG_CACHE:
            _THERMAL_CATALOG_CACHE.popitem(last=False)
    return computed


def _canonical_dc_key(dc: Any) -> Any:
    """Return an order-independent canonical representation of single- or multi-rail DC inputs."""
    if dc is None:
        return None
    if isinstance(dc, Mapping):
        return [dict(dc)]
    if isinstance(dc, (list, tuple)):
        return sorted(
            (dict(r) if isinstance(r, Mapping) else r for r in dc),
            key=lambda r: str(r.get("net") or "") if isinstance(r, Mapping) else str(r),
        )
    return dc


def compute_thermal_scenario_key(
    board,
    data: Mapping[str, Any] | None = None,
    dc=None,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
) -> str:
    """Compute one shared composite scenario digest for thermal trial and spatial caches."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    raw_data = data if data is not None else {}
    trial_params = {
        k: v
        for k, v in raw_data.items()
        if k not in {
            "stage", "include_thermal_resistance", "priority", "supersede_key",
            "board_token", "force_refresh", "target_client_id", "target_document_uuid",
            "response_detail",
        }
    }
    if "airflow" not in trial_params and "airflow_m_per_s" in trial_params:
        trial_params["airflow"] = trial_params.pop("airflow_m_per_s")
    if isinstance(trial_params.get("devices"), list) and all(
        isinstance(d, Mapping) for d in trial_params["devices"]
    ):
        trial_params["devices"] = sorted(
            trial_params["devices"], key=lambda d: str(d.get("refdes") or "")
        )
    if isinstance(trial_params.get("joule_rails"), list) and all(
        isinstance(r, Mapping) for r in trial_params["joule_rails"]
    ):
        trial_params["joule_rails"] = sorted(
            trial_params["joule_rails"], key=lambda r: str(r.get("net") or "")
        )
    return _json_digest(
        {
            "v": vault_key_fingerprint(),
            "g": geometry_hash,
            "c": _components_digest(board),
            "p": _pinout_digest(pinout),
            "i": _intent_digest(intent),
            "b": _active_grid_budget(),
            "t": trial_params,
            "dc": _canonical_dc_key(dc),
        }
    )


def cached_thermal_trial(
    board,
    data: Mapping[str, Any],
    get_grid,
    dc=None,
    *,
    geometry_hash: str,
    pinout: Any = None,
    intent: PowerIntent | None = None,
    force_refresh: bool = False,
    stage: str | None = None,
    include_thermal_resistance: bool | None = None,
) -> dict[str, Any]:
    """Cache a complete study or a temperature preview under separate keys.

    The keyword overrides data["stage"]. "resistance" and "full" populate
    the same complete entry. A preview defers any requested grid refinement.
    """
    stage = _stage(data, stage, include_thermal_resistance)
    scenario_key = compute_thermal_scenario_key(
        board,
        data,
        dc,
        geometry_hash=geometry_hash,
        pinout=pinout,
        intent=intent,
    )
    full_key = scenario_key
    preview_key = full_key + ":temperature"
    preview = stage == "temperature"
    key = preview_key if preview else full_key
    if not force_refresh:
        with _THERMAL_CACHE_LOCK:
            for candidate in ((full_key, preview_key) if preview else (full_key,)):
                hit = _THERMAL_TRIAL_CACHE.get(candidate)
                if hit is not None:
                    _THERMAL_TRIAL_CACHE.move_to_end(candidate)
                    return _clone_trial_response(hit)
    trial_fn = _resolve_facade_attr("thermal_trial", _default_thermal_trial)
    computed = trial_fn(
        board,
        dict(data),
        get_grid,
        dc,
        pinout=pinout,
        stage=stage,
        geometry_hash=geometry_hash,
        force_refresh=force_refresh,
        intent=intent,
        scenario_key=scenario_key,
    )
    field_samples = sum(len(f.get("temp_c") or ()) for f in computed.get("fields") or ())
    if isinstance(computed.get("transient"), Mapping):
        field_samples += sum(
            len(sf.get("temp_c") or ())
            for snap in (computed["transient"].get("snapshots") or ())
            for sf in (snap.get("fields") or ())
        )
    if computed["thermal_resistance_matrix"] is not None:
        field_samples += 2 * len(computed["devices"]) ** 2
    if field_samples <= _MAX_CACHED_TRIAL_FIELD_SAMPLES:
        with _THERMAL_CACHE_LOCK:
            if force_refresh:
                _THERMAL_TRIAL_CACHE.pop(full_key, None)
            if not preview or force_refresh:
                _THERMAL_TRIAL_CACHE.pop(preview_key, None)
            elif full_key in _THERMAL_TRIAL_CACHE:
                # A concurrent completion won the race while this preview was running.
                return _clone_trial_response(_THERMAL_TRIAL_CACHE[full_key])
            _THERMAL_TRIAL_CACHE[key] = _clone_trial_response(computed)
            _THERMAL_TRIAL_CACHE.move_to_end(key)
            while len(_THERMAL_TRIAL_CACHE) > _MAX_TRIAL_CACHE:
                _THERMAL_TRIAL_CACHE.popitem(last=False)
    return computed


def _trial_copper_fill(board, grid, layer_names, xx, yy, dx):
    """Only the same physical snapshot and lattice can share the coverage array."""
    import numpy as np

    from eprjphys.solvers.thermal_25d import compute_board_thermal_copper_fill

    cached = getattr(grid, "board_copper_fill", None)
    validate = getattr(grid, "check_board", None)
    if (
        callable(cached)
        and callable(validate)
        and getattr(grid, "_layer_names", None) == layer_names
        and grid.dx_mm == dx
        and getattr(grid, "dy_mm", dx) == dx
        and np.array_equal(grid.x_coords_mm, xx)
        and np.array_equal(grid.y_coords_mm, yy)
    ):
        try:
            validate(board)
        except ValueError:
            pass  # A trial may have overridden the stackup.
        else:
            fill = cached()
            if isinstance(fill, np.ndarray) and fill.shape == (len(layer_names), len(yy), len(xx)):
                return fill
    return compute_board_thermal_copper_fill(board, layer_names, xx, yy, dx, dx)

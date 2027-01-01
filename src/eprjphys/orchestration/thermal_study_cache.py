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
    _MAX_CATALOG_CACHE,
    _THERMAL_CACHE_LOCK,
    _THERMAL_CATALOG_CACHE,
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

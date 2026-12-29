"""Ground-return scan with its result cache."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, solver_cache_inputs
from eprjphys.core.payload import canonical_digest
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.orchestration.board_cache import compute_geometry_hash, load_board_cached
from eprjphys.orchestration.common import _write_json_result
from eprjphys.orchestration.intent_io import _resolve_file_intent
from eprjphys.result_cache import DEFAULT_CACHE_DIR, ResultCachePool
from eprjphys.solvers.gnd_return import (
    GndNoiseIdentification,
    GndPortCache,
    GndReturnScanConfig,
    GndReturnScanResult,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_geometry import BoardReturnPathReport

_GND_RETURN_SCAN_CACHE = ResultCachePool("gnd_return", max_entries=24, schema_version=6)


def identify_board_gnd_noise(
    board_or_path: BoardGeometry | Path | str,
    *,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | str | None = None,
    pinout: Any = None,
    surface: str = "cli",
    port_cache: GndPortCache | None = None,
    preview: bool = False,
    _geometry_hash: str = "",
) -> dict[str, Any]:
    """Auto-identify copper GND topology, decaps, aggressors, and victims on a board."""
    board = (
        board_or_path
        if isinstance(board_or_path, BoardGeometry)
        else load_board_cached(Path(board_or_path))
    )
    eff_intent = _resolve_file_intent(board_or_path, intent, intent_path)
    ident: GndNoiseIdentification = (port_cache or GndPortCache()).identify(
        board, gnd_net=gnd_net, intent=eff_intent, pinout=pinout, preview=preview
    )
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    out = ident.to_dict()
    out["geometry_hash"] = _geometry_hash or compute_geometry_hash(board)
    if preview:
        out["mounting_deferred"] = any(d.mounting is None for d in ident.decaps)
    return seal_structured_dict(out, build_payload(surface=surface))


def clear_gnd_scan_cache(
    geometry_hash: str | None = None, *, cache_dir: Path | str | None = DEFAULT_CACHE_DIR
) -> int:
    """Invalidate this vault's GND fields on both tiers, including after a restart."""
    return _GND_RETURN_SCAN_CACHE.invalidate(geometry_hash, cache_dir=cache_dir)


def _gnd_scan_cache_key(
    board: BoardGeometry,
    config: GndReturnScanConfig | Mapping[str, Any] | None,
    eff_intent: PowerIntent | None,
    pinout: Any,
    discretization: BoardDiscretization | None,
    geometry_hash: str = "",
) -> tuple[GndReturnScanConfig, str, str]:
    """Use the same physical fingerprint for a progress preflight and a complete solve."""
    scan_cfg = (
        config
        if isinstance(config, GndReturnScanConfig)
        else parse_gnd_scan_config(config if isinstance(config, Mapping) else None)
    )
    geom_hash = geometry_hash or compute_geometry_hash(board)
    budget = current_performance_budget()
    lattice = None
    if discretization is not None:
        discretization.check_board(board)
        if not isinstance(discretization, CachedDiscretization):
            lattice = (
                discretization.bounds_mm, discretization.dx_mm, discretization.use_cut_cells
            )
    # Hash the complete dataclass, not the rounded display fields of each
    # port. Also distinguish BOM/derating changes that do not move copper.
    cfg_fingerprint = canonical_digest(
        {
            "config": scan_cfg,
            "trial_rules": board.design_rules,
            "board_inputs": solver_cache_inputs(board),
            "intent": eff_intent,
            "pinout": pinout,
            "lattice": lattice,
            "sweep_cpu_threads": budget.cpu_threads if budget else None,
        },
        length=64,
    )
    cache_key = canonical_digest(
        [_GND_RETURN_SCAN_CACHE.schema_version, geom_hash, cfg_fingerprint], length=64
    )
    return scan_cfg, geom_hash, cache_key


def _seal_gnd_scan(
    board: BoardGeometry,
    payload: dict[str, Any],
    geom_hash: str,
    surface: str,
    source: str,
) -> dict[str, Any]:
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    # Neither paths, parser warnings nor the surface seal belong to the shared field.
    payload = seal_structured_dict(payload, build_payload(surface=surface))
    payload.update(
        geometry_hash=geom_hash,
        board_name=board.name,
        cache_hit=source != "computed",
        cache_source=source,
    )
    if board.parse_warnings:
        payload["parse_warnings"] = list(board.parse_warnings)
    return payload


def get_cached_gnd_noise_scan(
    board: BoardGeometry,
    *,
    config: GndReturnScanConfig | Mapping[str, Any] | None = None,
    intent: PowerIntent | None = None,
    pinout: Any = None,
    discretization: BoardDiscretization | None = None,
    cache_dir: Path | str | None = DEFAULT_CACHE_DIR,
    ttl_seconds: float | None = None,
    surface: str = "cli",
    _geometry_hash: str = "",
) -> dict[str, Any] | None:
    """Probe the completed memory/disk cache without starting a solve or emitting progress."""
    check_solver_cancelled()
    _, geom_hash, cache_key = _gnd_scan_cache_key(
        board, config, intent, pinout, discretization, _geometry_hash
    )
    payload, source = _GND_RETURN_SCAN_CACHE.peek(
        cache_key, cache_dir=cache_dir, ttl_seconds=ttl_seconds
    )
    return None if payload is None else _seal_gnd_scan(board, payload, geom_hash, surface, source)


def run_gnd_noise_scan(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    config: GndReturnScanConfig | Mapping[str, Any] | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | str | None = None,
    pinout: Any = None,
    force_refresh: bool = False,
    cache_dir: Path | str | None = DEFAULT_CACHE_DIR,
    ttl_seconds: float | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "cli",
    port_cache: GndPortCache | None = None,
    return_geometry: BoardReturnPathReport | None = None,
    _geometry_hash: str = "",
) -> dict[str, Any]:
    """Scan GND return current with vault-scoped LRU, optional EPV1 storage, and progress hooks."""
    tracker = current_progressive_tracker()
    check_solver_cancelled()

    if (
        out_json is not None
        and not isinstance(board_or_path, BoardGeometry)
        and Path(board_or_path).resolve() == out_json.resolve()
    ):
        raise ValueError("Choose an output distinct from the board")
    board = (
        board_or_path
        if isinstance(board_or_path, BoardGeometry)
        else load_board_cached(Path(board_or_path))
    )
    eff_intent = _resolve_file_intent(board_or_path, intent, intent_path)

    scan_cfg, geom_hash, cache_key = _gnd_scan_cache_key(
        board, config, eff_intent, pinout, discretization, _geometry_hash
    )

    def solve() -> dict[str, Any]:
        # The active context reaches the solver directly. Only its complete,
        # successful result enters this cache, never the request's replay log.
        result: GndReturnScanResult = solve_gnd_return_noise_scan(
            board,
            scan_cfg,
            intent=eff_intent,
            pinout=pinout,
            discretization=discretization,
            port_cache=port_cache,
            return_geometry=return_geometry,
        )
        check_solver_cancelled()
        field = result.to_dict()
        field.pop("board_name", None)
        return field

    payload, source = _GND_RETURN_SCAN_CACHE.get_or_compute(
        cache_key,
        geom_hash,
        solve,
        force_refresh=force_refresh,
        cache_dir=cache_dir,
        ttl_seconds=ttl_seconds,
    )
    if source != "computed" and tracker is not None:
        tracker.skip_stage("mesh_ports", "已复用地回流扫描结果")
        tracker.skip_stage("freq_batch", "已复用地回流扫描结果")
        tracker.start_stage("gnd_scan_full")

    payload = _seal_gnd_scan(board, payload, geom_hash, surface, source)
    return _write_json_result(payload, out_json, pretty=pretty)

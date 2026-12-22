"""Transport-agnostic services for `kit`, `engine`, and `telemetry` domains.

Provides:
- `run_kit_preflight` / `run_doctor`
- `run_kit_calibrate` / `run_bench`
- `apply_session_toolset_action` (session-scoped dynamic toolset management for `kit_tools`)
- `run_engine_metrics`
- `run_telemetry_summary` / `run_telemetry_privacy`
"""

import contextlib
import importlib
import importlib.util
import inspect
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

import eprjphys.mcp.project_cache as project_cache
from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.core.payload import (
    PREC_MV,
    PREC_PCT,
    PREC_TEMP_C,
    compact_value,
    quantize_float,
)
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStore
from eprjphys.mcp.middleware import McpToolError
from eprjphys.naming import CANONICAL_TOOLSETS, match_commands
from eprjphys.server.build_info import get_abi_fingerprint, get_build_info
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal


def _get_pipeline() -> Any | None:
    """Return `eprjphys.pipeline` when available, or None in minimal environments."""
    try:
        return importlib.import_module("eprjphys.pipeline")
    except ImportError:
        return None


def _call_supported(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` forwarding only keyword arguments accepted by its signature."""
    sig = inspect.signature(fn)
    accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if accepts_varkw:
        filtered = {k: v for k, v in kwargs.items() if v is not None or k in sig.parameters}
        return fn(*args, **filtered)
    allowed = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(*args, **filtered)


def resolve_runtime_handles(runtime: McpRuntimeContext | None) -> HandleStore:
    """Return the lifespan-scoped `HandleStore` on `runtime` (zero module globals)."""
    if runtime is None:
        return HandleStore()
    existing = getattr(runtime, "handles", None)
    if isinstance(existing, HandleStore):
        return existing
    fallback = getattr(runtime.artifacts, "_instance_handle_store", None)
    if isinstance(fallback, HandleStore):
        return fallback
    created = HandleStore()
    runtime.artifacts._instance_handle_store = created  # type: ignore[attr-defined]
    return created


def run_doctor() -> dict[str, Any]:
    """Inspect Python solver dependencies and optional `lceda-pro` CLI installation."""
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_doctor"):
        return dict(pipe.run_doctor())
    optional_pkgs = ("scikit_fem", "skfem", "pyamg", "pyclipper")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    cli = inspect_lceda_cli()
    cli_block = compact_value(
        {
            "available": cli.available,
            "version": cli.version_text,
            "meets_minimum": cli.meets_minimum,
            "status": cli.note,
        },
        keep_keys=frozenset({"available", "meets_minimum", "status"}),
    )
    return {
        "version": __version__,
        "packages": {
            "numpy": installed["numpy"],
            "pyamg": installed["pyamg"],
            "pyclipper": installed["pyclipper"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
        },
        "lceda_cli": cli_block,
    }


def run_kit_preflight() -> dict[str, Any]:
    """Execute `eprjphys_kit_doctor` solver and CLI availability check."""
    return {"ok": True, **run_doctor()}


def run_bench(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM & calibration benchmarks."""
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_bench"):
        return dict(_call_supported(pipe.run_bench, reference_json=reference_json))
    nx, ny = 51, 5
    length_mm, width_mm, current_a = 50.0, 2.0, 3.0
    dx_m = mm_to_m(length_mm) / (nx - 1)
    dy_m = mm_to_m(width_mm) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)
    et = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a,
        r_theta_c_per_w=25.0,
        ambient_temp_c=25.0,
    )

    rel_err_pct = abs(fvm.sink_avg_ir_drop_v - exact.voltage_drop_v) / exact.voltage_drop_v * 100.0
    return {
        "benchmark": "1oz_straight_trace_50mm_x_2mm_3A",
        "analytical_ir_drop_mv": quantize_float(exact.voltage_drop_v * 1e3, PREC_MV),
        "fvm_ir_drop_mv": quantize_float(fvm.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "relative_error_pct": quantize_float(rel_err_pct, PREC_PCT),
        "electro_thermal_converged": et.converged,
        "electro_thermal_iterations": et.iterations,
        "steady_temp_c": quantize_float(et.steady_temp_c, PREC_TEMP_C),
    }


def run_kit_calibrate(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Execute `eprjphys_kit_benchmark` analytical-vs-FVM self-calibration."""
    return {"ok": True, **run_bench(reference_json=reference_json)}


def apply_session_toolset_action(
    runtime: McpRuntimeContext,
    request_ctx: Any,
    *,
    action: str = "list",
    query: str | None = None,
    toolsets: Sequence[str] = (),
) -> dict[str, Any]:
    """Validate the whole request against this server before changing its session."""
    catalog = runtime.catalog
    if catalog is None:
        raise RuntimeError("The MCP server has no registered catalog.")
    grouped = catalog.permitted_toolsets(runtime)
    if query is not None and action != "list":
        raise McpToolError("query is only valid for list.", error_code="INVALID_ARGUMENT")
    requested = {name.strip().lower() for name in toolsets if name.strip()}
    if action not in {"list", "enable", "disable", "reset"}:
        raise McpToolError(f"Unsupported action {action!r}.", error_code="INVALID_ARGUMENT")
    if action in {"enable", "disable"} and not requested:
        raise McpToolError("Provide at least one toolset name.", error_code="INVALID_ARGUMENT")
    if action in {"list", "reset"} and toolsets:
        raise McpToolError(f"{action} takes no toolset names.", error_code="INVALID_ARGUMENT")
    if action != "list" and not runtime.dynamic_toolsets:
        raise McpToolError(
            "This static profile already exposes all permitted tools.",
            error_code="DYNAMIC_TOOLSETS_DISABLED",
            recovery_hints=["Connect to /mcp/dynamic or use --dynamic-toolsets."],
        )
    if "unsafe" in requested and not runtime.enable_unsafe:
        raise McpToolError(
            "Toolset 'unsafe' requires explicit server authorization with --enable-unsafe.",
            error_code="UNSAFE_TOOLSET_DISABLED",
        )
    unknown = sorted(requested.difference(grouped))
    if unknown:
        raise McpToolError(
            f"Unknown or unavailable toolsets: {', '.join(unknown)}.",
            error_code="UNKNOWN_TOOLSET",
            details={"unknown_toolsets": unknown, "available_toolsets": sorted(grouped)},
        )
    if action == "disable" and "core" in requested:
        raise McpToolError("Core discovery is always enabled.", error_code="INVALID_ARGUMENT")

    if runtime.dynamic_toolsets:
        session = runtime.get_session_state(request_ctx)
        before, after = session.update_toolsets(action, requested)
        before = before.intersection(grouped)
        after = after.intersection(grouped)
    else:
        before = after = frozenset(grouped)

    def visible_names(enabled: frozenset[str]) -> set[str]:
        return {
            tool.name
            for tools in grouped.values()
            for tool in tools
            if catalog.is_active(tool, enabled)
        }

    visible = visible_names(after)
    result: dict[str, Any] = {
        "ok": True,
        "action": action,
        "profile": runtime.profile,
        "dynamic_toolsets": runtime.dynamic_toolsets,
        "enable_unsafe": runtime.enable_unsafe,
        "newly_enabled": sorted(after - before),
        "newly_disabled": sorted(before - after),
        "visible_tool_count": len(visible),
        "list_changed": before != after and visible_names(before) != visible,
    }
    if query and query.strip():
        allowed = {tool.name: tool for tools in grouped.values() for tool in tools}
        matches = match_commands(query.strip(), allowed.keys())
        selected = (allowed[name] for name in matches if name in allowed)
        result["matches"] = [
            {
                "name": tool.name,
                "toolset": tool.meta.toolset,
                "enabled": tool.meta.toolset in after,
                "visible": tool.name in visible,
                "description": tool.description,
                "input_schema_uri": f"eprjphys://schemas/{tool.name}/input",
                "read_only": bool(tool.meta.annotations.read_only_hint),
                "destructive": bool(tool.meta.annotations.destructive_hint),
            }
            for tool in selected
        ]
        return result

    result["enabled_toolsets"] = sorted(after)
    if action == "list":
        result["toolsets"] = [
            {
                "toolset": name,
                "description": CANONICAL_TOOLSETS.get(name, name),
                "enabled": name in after,
                "tools": sorted(tool.name for tool in tools),
                "always_visible": sorted(
                    tool.name for tool in tools if catalog.is_active(tool, frozenset({"core"}))
                ),
            }
            for name, tools in sorted(grouped.items())
        ]
    return result


def _snapshot_bridge(bridge: Any) -> dict[str, Any] | None:
    if bridge is None:
        return None
    snap: dict[str, Any] = {
        "draining": bool(getattr(bridge, "draining", False)),
        "online_peer_count": 0,
        "active_client_id": None,
        "lease_term": 0,
    }
    lease_mgr = getattr(bridge, "lease_manager", None)
    if lease_mgr is not None:
        with contextlib.suppress(Exception):
            if hasattr(lease_mgr, "evict_expired"):
                lease_mgr.evict_expired()
            if hasattr(lease_mgr, "status"):
                st = lease_mgr.status()
                peers = st.get("peers")
                if isinstance(peers, list):
                    snap["online_peer_count"] = len(peers)
                snap["active_client_id"] = st.get("active_client_id")
                snap["lease_term"] = st.get("lease_term", 0)
    scheduler = getattr(bridge, "scheduler", None)
    if scheduler is not None and hasattr(scheduler, "snapshot"):
        with contextlib.suppress(Exception):
            snap["scheduler"] = scheduler.snapshot()
    board_cache = getattr(bridge, "board_cache", None)
    if board_cache is not None and hasattr(board_cache, "workbench_entries"):
        with contextlib.suppress(Exception):
            snap["cached_board_count"] = len(list(board_cache.workbench_entries()))
    return snap


def run_engine_metrics(
    runtime: McpRuntimeContext,
    *,
    session_id: str | None = None,
    limit: int = 20,
    include_timings: bool = True,
    request_ctx: Any = None,
) -> dict[str, Any]:
    """Build zero-PII runtime metrics, artifact/handle store stats, build ABI, and bridge state."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError(f"Parameter 'limit' must be an integer between 1 and 200, got {limit!r}.")
    session_state = (
        runtime.get_session_state(session_id)
        if session_id and session_id.strip()
        else runtime.get_session_state(request_ctx)
    )
    raw_metrics = runtime.metrics.snapshot()
    tools_map = raw_metrics.get("tools")
    if isinstance(tools_map, Mapping):
        limited_items = list(tools_map.items())[:limit]
        if not include_timings:
            trimmed_tools = {
                name: {
                    k: v
                    for k, v in stats.items()
                    if k not in {"latency_histogram", "duration_ms_sum"}
                }
                for name, stats in limited_items
                if isinstance(stats, Mapping)
            }
        else:
            trimmed_tools = dict(limited_items)
        metrics_out = {**raw_metrics, "tools": trimmed_tools}
    else:
        metrics_out = dict(raw_metrics)

    handles = resolve_runtime_handles(runtime)
    proj_cache_stats: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        proj_cache_stats = dict(project_cache.cache_info())

    build_info = get_build_info()
    abi_fp = get_abi_fingerprint()
    bridge_snap = _snapshot_bridge(runtime.bridge_server)

    return {
        "ok": True,
        "session_id": session_state.session_id,
        "profile": runtime.profile,
        "dynamic_toolsets": runtime.dynamic_toolsets,
        "enable_unsafe": runtime.enable_unsafe,
        "build": build_info,
        "abi_fingerprint": abi_fp,
        "metrics": metrics_out,
        "artifact_store": runtime.artifacts.stats(),
        "handle_store": handles.stats(),
        "project_cache": proj_cache_stats,
        "bridge_attached": runtime.bridge_server is not None,
        "bridge": bridge_snap,
    }


def _resolve_telemetry_tracker(runtime: McpRuntimeContext | None = None) -> Any:
    if runtime is not None:
        if runtime.telemetry_tracker is not None and hasattr(runtime.telemetry_tracker, "summary"):
            return runtime.telemetry_tracker
        bridge = runtime.bridge_server
        if bridge is not None:
            cand = getattr(bridge, "telemetry_tracker", None) or getattr(bridge, "telemetry", None)
            if cand is not None and hasattr(cand, "summary"):
                return cand
    return get_telemetry_tracker()


def run_telemetry_summary(runtime: McpRuntimeContext | None = None) -> dict[str, Any]:
    """Return local zero-PII telemetry rollup and spool status."""
    tracker = _resolve_telemetry_tracker(runtime)
    return {"ok": True, **tracker.summary()}


def run_telemetry_privacy(
    *,
    enabled: bool | None = None,
    provider: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    flush_interval_s: float | None = None,
    batch_size: int | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Inspect or update telemetry consent and remote exporter configuration."""
    tracker = _resolve_telemetry_tracker(runtime)
    has_updates = any(
        val is not None
        for val in (enabled, provider, endpoint, api_key, flush_interval_s, batch_size)
    )
    if has_updates:
        privacy = tracker.set_privacy(
            enabled=enabled,
            provider=provider,
            endpoint=endpoint,
            api_key=api_key,
            flush_interval_s=flush_interval_s,
            batch_size=batch_size,
            require_https_non_loopback=True,
        )
    else:
        privacy = tracker.get_privacy_state()
    return {
        "ok": True,
        "updated": has_updates,
        "privacy": privacy,
        **privacy,
    }


__all__ = [
    "apply_session_toolset_action",
    "resolve_runtime_handles",
    "run_bench",
    "run_doctor",
    "run_engine_metrics",
    "run_kit_calibrate",
    "run_kit_preflight",
    "run_telemetry_privacy",
    "run_telemetry_summary",
]

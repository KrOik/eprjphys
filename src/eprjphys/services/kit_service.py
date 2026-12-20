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
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    McpRuntimeContext,
    McpSessionState,
)
from eprjphys.mcp.handle_store import HandleStore
from eprjphys.mcp.middleware import McpToolError
from eprjphys.mcp.toolsets import CANONICAL_TOOLSETS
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
    """Execute `eprjphys_kit_preflight` solver and CLI availability check."""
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
    """Execute `eprjphys_kit_calibrate` analytical-vs-FVM self-calibration."""
    return {"ok": True, **run_bench(reference_json=reference_json)}


def permitted_toolset_descriptions(runtime: McpRuntimeContext) -> dict[str, str]:
    """Return canonical toolset names and descriptions permitted by `runtime` flags."""
    if runtime.profile == PCB_PROBES_PROFILE:
        allowed_keys = {"core", "board", "power"}
        return {k: v for k, v in CANONICAL_TOOLSETS.items() if k in allowed_keys}
    return {
        k: v
        for k, v in CANONICAL_TOOLSETS.items()
        if k != "unsafe" or runtime.enable_unsafe
    }


def _disable_session_toolsets(session_state: McpSessionState, targets: Sequence[str]) -> list[str]:
    disable_fn = getattr(session_state, "disable_toolsets", None)
    filtered = [str(t).strip().lower() for t in targets if str(t).strip().lower() != "core"]
    if callable(disable_fn):
        return list(disable_fn(filtered))
    removed: list[str] = []
    lock = getattr(session_state, "_lock", None)
    backing = getattr(session_state, "_enabled_toolsets", None)
    if lock is not None and isinstance(backing, set):
        with lock:
            for item in filtered:
                if item in backing:
                    backing.remove(item)
                    removed.append(item)
            backing.add("core")
    return removed


def _reset_session_toolsets(
    session_state: McpSessionState,
    initial_toolsets: Sequence[str],
) -> bool:
    reset_fn = getattr(session_state, "reset_toolsets", None)
    baseline = {str(t).strip().lower() for t in initial_toolsets if str(t).strip()} | {"core"}
    if callable(reset_fn):
        before = set(session_state.enabled_toolsets)
        reset_fn(baseline)
        return set(session_state.enabled_toolsets) != before
    lock = getattr(session_state, "_lock", None)
    backing = getattr(session_state, "_enabled_toolsets", None)
    if lock is not None and isinstance(backing, set):
        with lock:
            if backing == baseline:
                return False
            backing.clear()
            backing.update(baseline)
            return True
    return False


def apply_session_toolset_action(
    runtime: McpRuntimeContext,
    request_ctx: Any,
    *,
    action: str = "list_domains",
    domains: Sequence[str] | None = None,
    toolsets: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Inspect, enable, disable, or reset per-session toolsets on `runtime`."""
    norm_action = (action or "list_domains").strip().lower()
    if norm_action == "list":
        norm_action = "list_domains"
    if norm_action not in {"list_domains", "enable", "disable", "reset"}:
        raise McpToolError(
            f"Unsupported action {action!r}; expected 'list_domains', 'enable', 'disable', "
            "or 'reset'.",
            error_code="INVALID_ARGUMENT",
        )

    permitted = permitted_toolset_descriptions(runtime)
    combined_raw = [*(domains or ()), *(toolsets or ())]
    requested = list(
        dict.fromkeys(str(d).strip().lower() for d in combined_raw if str(d).strip())
    )

    if "unsafe" in requested and not runtime.enable_unsafe:
        raise McpToolError(
            "Toolset 'unsafe' cannot be enabled unless the server was started with "
            "`--enable-unsafe`.",
            error_code="UNSAFE_TOOLSET_DISABLED",
            recovery_hints=[
                "Restart the MCP server with `--enable-unsafe` only when raw live-EDA access is "
                "explicitly authorized.",
            ],
        )

    unknown = [name for name in requested if name not in permitted]
    if unknown:
        raise McpToolError(
            f"Unknown or unavailable toolset domain(s): {', '.join(unknown)}.",
            error_code="UNKNOWN_TOOLSET",
            recovery_hints=[
                f"Available toolsets for profile '{runtime.profile}': "
                f"{', '.join(sorted(permitted.keys()))}.",
            ],
            details={
                "unknown_toolsets": unknown,
                "available_domains": sorted(permitted.keys()),
            },
        )

    if norm_action in {"enable", "disable"} and not requested:
        raise McpToolError(
            f"Provide at least one domain/toolset name when action={norm_action!r}.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Call `eprjphys_kit_tools` with `action='list_domains'` to view valid names.",
            ],
        )

    session_state = runtime.get_session_state(request_ctx)
    before = set(session_state.enabled_toolsets) | {"core"}
    newly_enabled: list[str] = []
    newly_disabled: list[str] = []

    if norm_action == "enable":
        newly_enabled = session_state.enable_toolsets(requested)
    elif norm_action == "disable":
        newly_disabled = _disable_session_toolsets(session_state, requested)
    elif norm_action == "reset":
        _reset_session_toolsets(session_state, runtime.initial_dynamic_toolsets)

    after = set(session_state.enabled_toolsets) | {"core"}
    changed = after != before
    effective_enabled = (
        sorted(ts for ts in after if ts in permitted)
        if runtime.dynamic_toolsets
        else sorted(permitted.keys())
    )

    return {
        "ok": True,
        "action": norm_action,
        "session_id": session_state.session_id,
        "profile": runtime.profile,
        "dynamic_toolsets": runtime.dynamic_toolsets,
        "enable_unsafe": runtime.enable_unsafe,
        "available_domains": dict(sorted(permitted.items())),
        "enabled_domains": effective_enabled,
        "enabled_toolsets": effective_enabled,
        "newly_enabled": newly_enabled,
        "newly_disabled": newly_disabled,
        "list_changed": changed,
    }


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
    session_state = (
        runtime.get_session_state(session_id)
        if session_id and session_id.strip()
        else runtime.get_session_state(request_ctx)
    )
    raw_metrics = runtime.metrics.snapshot()
    tools_map = raw_metrics.get("tools")
    if isinstance(tools_map, Mapping):
        limited_items = list(tools_map.items())[: max(1, int(limit))]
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
    "permitted_toolset_descriptions",
    "resolve_runtime_handles",
    "run_bench",
    "run_doctor",
    "run_engine_metrics",
    "run_kit_calibrate",
    "run_kit_preflight",
    "run_telemetry_privacy",
    "run_telemetry_summary",
]

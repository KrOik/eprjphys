"""Transport-agnostic services for `kit`, `engine`, and `telemetry` domains.

Provides:
- `run_kit_preflight` / `run_doctor`
- `run_kit_calibrate` / `run_bench`
- `list_tools` (read-only tool discovery for `kit_tools`)
- `run_engine_metrics`
- `run_telemetry_summary` / `run_telemetry_privacy`
"""

import contextlib
import importlib
import importlib.util
import inspect
import time
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

import eprjphys.orchestration.project_cache as project_cache
from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.core.build_info import get_abi_fingerprint, get_build_info
from eprjphys.core.payload import (
    PREC_MV,
    PREC_PCT,
    PREC_TEMP_C,
    compact_value,
    quantize_float,
)
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.naming import CANONICAL_TOOLSETS, match_commands
from eprjphys.orchestration.handle_store import HandleStore
from eprjphys.report.browser_runtime import inspect_browser_runtime
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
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


def run_doctor(*, verify_browser: bool = False) -> dict[str, Any]:
    """Inspect solver dependencies, optional browser renderer, and `lceda-pro` CLI."""
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_doctor"):
        return dict(_call_supported(pipe.run_doctor, verify_browser=verify_browser))
    optional_pkgs = ("scikit_fem", "skfem", "pyamg", "pyclipper")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    browser = inspect_browser_runtime(verify_launch=verify_browser)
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
            "playwright": browser.package_installed,
            "pyamg": installed["pyamg"],
            "pyclipper": installed["pyclipper"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
        },
        "lceda_cli": cli_block,
        "browser_render": browser.to_doctor_dict(),
    }


@lru_cache(maxsize=4)
def _doctor_probe(probe, verify_browser, period):
    return probe(verify_browser=verify_browser)


def run_kit_preflight(*, verify_browser: bool = False) -> dict[str, Any]:
    """Execute `eprjphys_kit_doctor` solver, browser, and CLI availability check."""
    report = _doctor_probe(run_doctor, verify_browser, int(time.monotonic() // 30))
    return {"ok": True, **deepcopy(report)}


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


def list_tools(runtime: McpRuntimeContext, *, query: str | None = None) -> dict[str, Any]:
    """Search only permitted targets, without changing the catalog."""
    catalog = runtime.catalog
    if catalog is None:
        raise RuntimeError("The MCP server has no registered catalog.")
    grouped = catalog.permitted_toolsets(runtime)
    adapters = set(catalog.dispatch_tools)
    visible = {tool.name for tool in catalog.visible_tools(runtime)} | adapters
    result: dict[str, Any] = {
        "ok": True,
        "action": "list",
        "profile": runtime.profile,
        "dynamic_toolsets": runtime.dynamic_toolsets,
        "enable_unsafe": runtime.enable_unsafe,
        "visible_tool_count": len(visible),
    }
    if query and query.strip():
        allowed = {tool.name: tool for tools in grouped.values() for tool in tools}
        matches = match_commands(query.strip(), allowed.keys())
        result["matches"] = []
        for name in matches:
            tool = allowed[name]
            match: dict[str, Any] = {
                "name": tool.name,
                "toolset": tool.meta.toolset,
                "visible": tool.name in visible,
                "description": tool.description,
                "input_schema_uri": f"eprjphys://schemas/{tool.name}/input",
                "read_only": bool(tool.meta.annotations.read_only_hint),
                "destructive": bool(tool.meta.annotations.destructive_hint),
            }
            if via := catalog.call_via(tool):
                match["call_via"] = via
                if len(matches) == 1:
                    match["input_schema"] = tool.public_input_schema(runtime.profile)
            result["matches"].append(match)
        return result

    result["toolsets"] = []
    for name, tools in sorted(grouped.items()):
        names = {tool.name for tool in tools}
        if name == "core":
            names.update(adapters)
        result["toolsets"].append(
            {
                "toolset": name,
                "description": CANONICAL_TOOLSETS.get(name, name),
                "tools": sorted(names),
                "always_visible": sorted(names & visible),
            }
        )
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
    "list_tools",
    "resolve_runtime_handles",
    "run_bench",
    "run_doctor",
    "run_engine_metrics",
    "run_kit_calibrate",
    "run_kit_preflight",
    "run_telemetry_privacy",
    "run_telemetry_summary",
]

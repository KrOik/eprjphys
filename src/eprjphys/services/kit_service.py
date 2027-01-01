"""Transport-agnostic services for `kit`, `engine`, and `telemetry` domains.

Provides:
- `run_kit_preflight` / `run_doctor`
- `run_kit_calibrate` / `run_bench`
- `list_tools` (read-only tool discovery for `kit_tools`)
- `run_engine_metrics`
- `run_telemetry_summary` / `run_telemetry_privacy`
"""

import contextlib
import re
import time
import unicodedata
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import eprjphys.orchestration.project_cache as project_cache
from eprjphys import pipeline
from eprjphys.core.build_info import get_abi_fingerprint, get_build_info
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.naming import CANONICAL_TOOLSETS, match_commands
from eprjphys.orchestration.handle_store import HandleStore
from eprjphys.services.board_selector import get_runtime_handle_store
from eprjphys.services.pipeline_dispatch import call_supported
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)


def resolve_runtime_handles(runtime: McpRuntimeContext | None) -> HandleStore:
    """Return the lifespan-scoped `HandleStore` on `runtime` (zero module globals)."""
    return get_runtime_handle_store(runtime)


def run_doctor(*, verify_browser: bool = False) -> dict[str, Any]:
    """Inspect solver dependencies, optional browser renderer, and `lceda-pro` CLI."""
    return dict(call_supported(pipeline.run_doctor, verify_browser=verify_browser))


@lru_cache(maxsize=4)
def _doctor_probe(probe, verify_browser, period):
    return probe(verify_browser=verify_browser)


def run_kit_preflight(*, verify_browser: bool = False) -> dict[str, Any]:
    """Execute `eprjphys_kit_doctor` solver, browser, and CLI availability check."""
    report = _doctor_probe(run_doctor, verify_browser, int(time.monotonic() // 30))
    return {"ok": True, **deepcopy(report)}


def run_bench(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM & calibration benchmarks."""
    return dict(call_supported(pipeline.run_bench, reference_json=reference_json))


def run_kit_calibrate(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Execute `eprjphys_kit_benchmark` analytical-vs-FVM self-calibration."""
    return {"ok": True, **run_bench(reference_json=reference_json)}


def _exact_query_tokens(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", unicodedata.normalize("NFKC", value).lower())


def list_tools(
    runtime: McpRuntimeContext,
    *,
    query: str | None = None,
    limit: int = 8,
    offset: int = 0,
) -> dict[str, Any]:
    """Search only permitted targets, without changing the catalog."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 25:
        raise ValueError(f"Parameter 'limit' must be an integer between 1 and 25, got {limit!r}.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"Parameter 'offset' must be a non-negative integer, got {offset!r}.")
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
        query_text = query.strip()
        query_norm = " ".join(_exact_query_tokens(query_text))
        for adapter_name, adapter_tool in catalog.dispatch_tools.items():
            adapter_tokens = _exact_query_tokens(adapter_name)
            if query_norm in (" ".join(adapter_tokens), " ".join(adapter_tokens[1:])):
                annotations = adapter_tool.annotations
                adapter_match: dict[str, Any] = {
                    "name": adapter_tool.name,
                    "toolset": "core",
                    "visible": adapter_tool.name in visible,
                    "description": adapter_tool.description or "",
                    "input_schema_uri": f"eprjphys://schemas/{adapter_tool.name}/input",
                    "read_only": bool(annotations and annotations.read_only_hint),
                    "destructive": bool(annotations and annotations.destructive_hint),
                }
                result["matches"] = [adapter_match] if offset == 0 else []
                result["total_matches"] = 1
                result["truncated"] = False
                result["next_offset"] = None
                return result

        allowed = {tool.name: tool for tools in grouped.values() for tool in tools}
        all_matches = match_commands(query_text, allowed.keys(), limit=None)
        total_matches = len(all_matches)
        page = all_matches[offset : offset + limit]
        truncated = (offset + len(page)) < total_matches
        result["matches"] = []
        result["total_matches"] = total_matches
        result["truncated"] = truncated
        result["next_offset"] = (offset + len(page)) if truncated else None
        for name in page:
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
                if len(page) == 1 and total_matches == 1:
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

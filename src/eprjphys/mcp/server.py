"""MCP tool definitions, protocol runtime, and JSON-RPC 2.0 dispatcher for EprjPhys.

Exposes compact, canonical Top-N summaries with clean architecture boundaries:
- Depends ONLY on lower layers (`core`, `adapters`, `solvers`, `patching`,
  `report`, `server`, and sibling `mcp.*` modules).
- NEVER imports `eprjphys.cli`.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import math
import os
import tempfile
import threading
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli, load_jlc_board
from eprjphys.adapters.lceda_cli import LcedaCliClient, LcedaCliError
from eprjphys.core.envelope import canonical_json_fingerprint, make_error_envelope
from eprjphys.core.intent import (
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    load_power_intent,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.observability import (
    ExecutionHistory,
    TimingCollector,
    activate_timing_collector,
    reset_timing_collector,
)
from eprjphys.core.payload import (
    PREC_A,
    PREC_J,
    PREC_MM,
    PREC_MOHM,
    PREC_MV,
    PREC_PCT,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    compact_value,
    crossing_sort_key,
    dumps_canonical,
    hotspot_sort_key,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.mcp.design_plan import DesignPlanError, DesignPlanRunner, PlanRunState
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.registry import (
    ApiInvokePolicy,
    PolicyViolationError,
    ToolArgumentError,
    ToolDefinition,
    ToolDefinitionRegistry,
)
from eprjphys.mcp.response_store import ResponseStore
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    write_interactive_html_report,
)
from eprjphys.report.timing_diff import aggregate_timing_records
from eprjphys.server.broker_lease import routing_context
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, solve_dc_ir_from_board
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.plugin_contract import (
    PluginError,
    get_default_solver_registry,
    serialize_solver_result,
)
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents
from eprjphys.solvers.worker_runner import SolverWorkerError, get_default_solver_runner

DEFAULT_PROTOCOL_VERSION: str = "2024-11-05"
COMPACT_RESULT_THRESHOLD_BYTES: int = 16_384
MAX_RECENT_TIMINGS: int = 64

JSONRPC_INVALID_REQUEST: int = -32600
JSONRPC_METHOD_NOT_FOUND: int = -32601
JSONRPC_INVALID_PARAMS: int = -32602
JSONRPC_INTERNAL_ERROR: int = -32603

_MCP_INSTRUCTIONS: str = (
    "Use high-level eprjphys_* semantic tools. When a compact response returns a "
    "result_ref, inspect slices with eprjphys_result_read. Reuse short board_ref "
    "(c_*) and patch_ref (p_*) handles instead of repeating verbose parameters."
)


def _freeze(obj: Any) -> Any:
    """Recursively freeze dicts/lists into immutable canonical mappings and tuples."""
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _freeze(obj[k]) for k in sorted(obj.keys(), key=str)})
    if isinstance(obj, (list, tuple)):
        return tuple(_freeze(item) for item in obj)
    return obj


def _unfreeze(obj: Any) -> Any:
    """Return a fresh plain JSON-native deep copy of a frozen manifest structure."""
    if isinstance(obj, Mapping):
        return {str(k): _unfreeze(obj[k]) for k in sorted(obj.keys(), key=str)}
    if isinstance(obj, tuple):
        return [_unfreeze(item) for item in obj]
    return obj


_COMMON_ANALYSIS_PROPS: dict[str, Any] = {
    "board_path": {"type": "string"},
    "board_ref": {"type": "string"},
    "coupled": {"default": False, "type": "boolean"},
    "current_a": {"type": "number"},
    "dx_mm": {"default": 0.5, "type": "number"},
    "intent_path": {"type": "string"},
    "net": {"type": "string"},
    "sink_refs": {"items": {"type": "string"}, "type": "array"},
    "skip_return_path": {"default": False, "type": "boolean"},
    "source_refs": {"items": {"type": "string"}, "type": "array"},
    "top_n": {"default": 10, "type": "integer"},
    "voltage_v": {"type": "number"},
}

# Backward-compatible 7-tool legacy manifest (exact 7 core tools, deep-frozen).
_RAW_TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "name": "eprjphys_doctor",
        "description": "Check solver stack and lceda-pro CLI floor.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {},
            "type": "object",
        },
    },
    {
        "name": "eprjphys_self_benchmark",
        "description": "Run 1 oz trace analytical vs FVM electro-thermal check.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {},
            "type": "object",
        },
    },
    {
        "name": "eprjphys_validate",
        "description": "Validate JLC .eprj3/.epro2/.epcb2 geometry and stackup.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "with_cli": {"default": False, "type": "boolean"},
            },
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_draft_intent",
        "description": "Draft unconfirmed power-intent.yaml from board or netlist JSON.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "input_path": {"type": "string"},
                "output_yaml": {"type": "string"},
            },
            "required": ["input_path", "output_yaml"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_analyze",
        "description": "Run 2.5D IR-Drop, via, thermal, and return-path scan (Top-N JSON).",
        "input_schema": {
            "additionalProperties": False,
            "properties": dict(_COMMON_ANALYSIS_PROPS),
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_propose_patch",
        "description": "Propose Shapely-verified additive patches (dry_run=true default).",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                **_COMMON_ANALYSIS_PROPS,
                "dry_run": {"default": True, "type": "boolean"},
                "patch_ref": {"type": "string"},
            },
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_report",
        "description": "Render offline HTML heatmap report; return KPIs and path.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                **_COMMON_ANALYSIS_PROPS,
                "output_html": {"type": "string"},
                "patch_ref": {"type": "string"},
            },
            "required": ["board_path", "output_html"],
            "type": "object",
        },
    },
)

TOOL_MANIFEST: tuple[Mapping[str, Any], ...] = _freeze(_RAW_TOOL_MANIFEST)


def get_tool_manifest() -> list[dict[str, Any]]:
    """Return a fresh, canonical JSON-native deep copy of `TOOL_MANIFEST`."""
    return list(_unfreeze(TOOL_MANIFEST))


def dumps_tool_manifest(*, pretty: bool = False) -> str:
    """Serialize `TOOL_MANIFEST` to byte-stable canonical JSON for MCP `tools/list`."""
    return dumps_canonical(TOOL_MANIFEST, pretty=pretty)


_LEGACY_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "eprjphys_doctor",
        "eprjphys_self_benchmark",
        "eprjphys_validate",
        "eprjphys_analyze",
    }
)

_EXTRA_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        name="eprjphys_result_read",
        description=(
            "Read a paginated slice, safe dot/bracket path, or substring search from a stored "
            "result_ref (res_<10hex>)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "result_ref": {"type": "string", "minLength": 1},
                "path": {"type": "string"},
                "search": {"type": "string"},
                "offset": {"type": "integer", "default": 0, "minimum": 0},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 12000},
            },
            "required": ["result_ref"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=False,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_handle_resolve",
        description=(
            "Resolve a short opaque board_ref (c_<10hex>) or patch_ref (p_<10hex>) handle to "
            "its bound metadata, key, and fingerprint."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "handle": {"type": "string", "minLength": 1},
                "expected_prefix": {"type": "string"},
                "expected_fingerprint": {"type": "string"},
            },
            "required": ["handle"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_plan_run",
        description=(
            "Compile and execute a declarative multi-step DAG design plan with write-ahead "
            "JSONL journaling."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "plan": {"type": "object"},
                "log_path": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["plan"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_plan_resume",
        description=(
            "Safely resume an incomplete DAG plan run from its JSONL journal (replays only "
            "retry_safe failed/blocked steps; never auto-replays uncertain writes)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "log_path": {"type": "string", "minLength": 1},
            },
            "required": ["log_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_diagnostics",
        description=(
            "Return zero-PII recent ExecutionHistory ring buffer, TimingCollector aggregate, "
            "and ResponseStore / HandleStore statistics."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "default": "default"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "include_timings": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_raw_solver_invoke",
        description=(
            "Opt-in raw escape hatch: invoke a registered solver plugin action directly "
            "(hidden unless expose_raw=True; guarded by ApiInvokePolicy)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "plugin_id": {"type": "string", "minLength": 1},
                "action": {"type": "string", "minLength": 1},
                "payload": {"type": "object"},
                "isolated": {"type": "boolean", "default": False},
                "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 15000},
                "include_fields": {"type": "boolean", "default": False},
            },
            "required": ["plugin_id", "action"],
            "additionalProperties": False,
        },
        raw=True,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_raw_api_invoke",
        description=(
            "Opt-in raw escape hatch: evaluate and invoke a policy-checked raw EDA API call "
            "(blocks protected copper/placement/rule/layer mutations; hidden unless "
            "expose_raw=True)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "api_path": {"type": "string", "minLength": 1},
                "args": {"type": "array"},
                "kwargs": {"type": "object"},
            },
            "required": ["api_path"],
            "additionalProperties": False,
        },
        raw=True,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
)

_PLAN_DENIED_RECURSIVE_TOOLS: frozenset[str] = frozenset(
    {"eprjphys_plan_run", "eprjphys_plan_resume"}
)


def build_tool_registry() -> ToolDefinitionRegistry:
    """Build the canonical EprjPhys progressive MCP tool registry."""
    registry = ToolDefinitionRegistry()
    registry.register_from_manifest(get_tool_manifest(), read_only_names=_LEGACY_READ_ONLY_TOOLS)
    registry.register_many(_EXTRA_TOOL_DEFINITIONS)
    return registry


_RESPONSE_STORE = ResponseStore()
_HANDLE_STORE = HandleStore()
_EXECUTION_HISTORY = ExecutionHistory()
_API_POLICY = ApiInvokePolicy()
_REGISTRY = build_tool_registry()
_PLAN_RUNNER = DesignPlanRunner(
    read_only_tools=frozenset(
        name
        for name in _REGISTRY.exposed_tool_names(expose_raw=True)
        if (tool := _REGISTRY.get(name, expose_raw=True)) is not None and tool.read_only
    )
)
_TIMING_LOCK = threading.Lock()
_RECENT_TIMINGS: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_TIMINGS)


def get_tool_registry() -> ToolDefinitionRegistry:
    return _REGISTRY


def get_response_store() -> ResponseStore:
    return _RESPONSE_STORE


def get_handle_store() -> HandleStore:
    return _HANDLE_STORE


def get_execution_history() -> ExecutionHistory:
    return _EXECUTION_HISTORY


def get_api_invoke_policy() -> ApiInvokePolicy:
    return _API_POLICY


def get_plan_runner() -> DesignPlanRunner:
    return _PLAN_RUNNER


def reset_runtime_stores() -> None:
    """Clear in-memory response, handle, history, and timing caches (for tests)."""
    _RESPONSE_STORE.clear()
    _HANDLE_STORE.clear()
    _EXECUTION_HISTORY.clear()
    with _TIMING_LOCK:
        _RECENT_TIMINGS.clear()


@dataclass(slots=True)
class BoardAnalysisBundle:
    """Combined deterministic physics outputs for one board & target rail."""

    board: BoardGeometry
    target_net: str
    source_refs: list[str]
    sink_refs: list[str]
    voltage_v: float
    current_a: float
    ir_result: DcIr25DResult
    coupled_result: CoupledElectroThermal25DResult | None
    via_report: ViaCheckReport
    return_path_report: BoardReturnPathReport | None


def resolve_epcb2_file(board_path: Path) -> Path | None:
    if board_path.is_file() and board_path.suffix.lower() == ".epcb2":
        return board_path
    if board_path.is_dir():
        matches = sorted(board_path.rglob("*.epcb2"))
        if matches:
            return matches[0]
    return None


def resolve_rail_inputs(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
) -> tuple[str, list[str], list[str], float, float]:
    intent = (
        load_power_intent(intent_path)
        if intent_path is not None
        else draft_power_intent_from_board(board)
    )
    if net is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = pick_default_rail(board, intent)
    else:
        target_net = net
        matching = next((r for r in intent.rails if r.net == net), None)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs]
            if matching is not None
            else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        if not auto_snk and len(auto_src) >= 2:
            primary_src = auto_src[:1]
            auto_snk = list(
                dict.fromkeys([*auto_src[1:], *(r for r in pad_refs if r not in primary_src)])
            )
            auto_src = primary_src
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    final_src = source_refs if source_refs else auto_src
    final_snk = sink_refs if sink_refs else auto_snk
    if not final_src or not final_snk:
        raise ValueError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk})."
        )
    return (
        target_net,
        list(final_src),
        list(final_snk),
        float(voltage_v if voltage_v is not None else auto_v),
        float(current_a if current_a is not None else auto_i),
    )


def run_board_analysis(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
) -> BoardAnalysisBundle:
    board = load_jlc_board(board_path)
    target_net, srcs, snks, v_src, i_tot = resolve_rail_inputs(
        board,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
    )

    coupled_res: CoupledElectroThermal25DResult | None = None
    auto_ignore_disconnected = not bool(sink_refs)
    if coupled:
        coupled_res = solve_coupled_electro_thermal_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=v_src,
            total_current_a=i_tot,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=auto_ignore_disconnected,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        ir_res = solve_dc_ir_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=v_src,
            total_current_a=i_tot,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=auto_ignore_disconnected,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=top_n,
        )

    rp_rep = None if skip_return_path else scan_board_return_paths(board)
    return BoardAnalysisBundle(
        board=board,
        target_net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        voltage_v=v_src,
        current_a=i_tot,
        ir_result=ir_res,
        coupled_result=coupled_res,
        via_report=via_rep,
        return_path_report=rp_rep,
    )


def generate_patches_for_bundle(bundle: BoardAnalysisBundle) -> PatchGenerationResult:
    ir_hs = [
        IrDropHotspot(
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in bundle.ir_result.hotspots
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=bundle.target_net,
            )
            for h in bundle.coupled_result.thermal_result.hotspots
        ]
        if bundle.coupled_result is not None
        else []
    )
    ov_vias = [
        OverloadedViaSpec(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
        )
        for v in bundle.via_report.top_overloaded
        if v.status in {"WARNING", "OVERLOAD"}
    ]
    rp_crossings = (
        bundle.return_path_report.crossings if bundle.return_path_report is not None else ()
    )
    return generate_additive_patches(
        bundle.board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_vias,
        return_path_crossings=rp_crossings,
    )


def bundle_to_compact_dict(
    bundle: BoardAnalysisBundle,
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    ir = bundle.ir_result
    dx_q = quantize_float(ir.dx_mm, PREC_MM)
    dy_q = quantize_float(ir.dy_mm, PREC_MM)

    kept_hotspots, hotspots_omitted = truncate_top_n(
        ir.hotspots,
        top_n,
        sort_key=hotspot_sort_key,
    )
    hotspot_items = [
        {
            "layer": h.layer,
            "x_mm": quantize_float(h.x_mm, PREC_MM),
            "y_mm": quantize_float(h.y_mm, PREC_MM),
            "current_density_a_per_mm2": quantize_float(h.current_density_a_per_mm2, PREC_J),
            "ir_drop_mv": quantize_float(h.ir_drop_mv, PREC_MV),
        }
        for h in kept_hotspots
    ]

    non_ok_vias = [v for v in bundle.via_report.top_overloaded if v.status != "OK"]
    kept_vias, vias_omitted = truncate_top_n(
        non_ok_vias,
        top_n,
        sort_key=via_sort_key,
    )
    via_items: list[dict[str, Any]] = []
    for v in kept_vias:
        v_item: dict[str, Any] = {
            "via_id": v.via_id,
            "x_mm": quantize_float(v.x_mm, PREC_MM),
            "y_mm": quantize_float(v.y_mm, PREC_MM),
            "current_a": quantize_float(v.abs_current_a, PREC_A),
            "utilization": quantize_float(v.utilization, PREC_RATIO),
            "status": v.status,
        }
        if v.recommended_additional_vias > 0:
            v_item["add_vias"] = int(v.recommended_additional_vias)
        via_items.append(v_item)

    via_block: dict[str, Any] = {
        "passed": bundle.via_report.passed,
        "total_vias": bundle.via_report.total_vias,
        "overloaded_count": bundle.via_report.overloaded_count,
        "warning_count": bundle.via_report.warning_count,
        "max_utilization": quantize_float(bundle.via_report.max_utilization, PREC_RATIO),
        "top_overloaded": via_items,
    }
    if vias_omitted > 0:
        via_block["top_overloaded_omitted"] = vias_omitted
    via_compact = compact_value(
        via_block,
        omit_defaults={
            "total_vias": 0,
            "overloaded_count": 0,
            "warning_count": 0,
            "max_utilization": 0.0,
        },
        keep_keys=frozenset({"passed"}),
    )

    data: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "source_refs": sorted(bundle.source_refs),
        "sink_refs": sorted(bundle.sink_refs),
        "voltage_v": quantize_float(bundle.voltage_v, PREC_V),
        "total_current_a": quantize_float(ir.total_current_a, PREC_A),
        "dx_mm": dx_q,
        "solver_used": ir.solver_used,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "sink_avg_ir_drop_mv": quantize_float(ir.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "joule_power_w": quantize_float(ir.joule_power_w, PREC_W),
        "peak_current_density_a_per_mm2": quantize_float(
            ir.peak_current_density_a_per_mm2, PREC_J
        ),
        "active_cell_count": ir.active_cell_count,
        "island_count": ir.island_count,
        "island_cell_count": ir.island_cell_count,
        "skipped_sinks": sorted(ir.skipped_sinks),
        "top_hotspots": hotspot_items,
        "via_check": via_compact,
    }
    if dy_q != dx_q:
        data["dy_mm"] = dy_q
    if hotspots_omitted > 0:
        data["top_hotspots_omitted"] = hotspots_omitted

    # Gate residual_norm to suppress BLAS/solver ULP jitter when nominally converged.
    et_unconverged = bundle.coupled_result is not None and not bundle.coupled_result.converged
    res_val = float(ir.residual_norm)
    if et_unconverged or not math.isfinite(res_val) or abs(res_val) >= 1e-6:
        data["residual_norm"] = quantize_float(res_val, 6)

    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        kept_th, th_omitted = truncate_top_n(
            cr.thermal_result.hotspots,
            top_n,
            sort_key=thermal_hotspot_sort_key,
        )
        et_block: dict[str, Any] = {
            "converged": cr.converged,
            "thermal_runaway_risk": cr.thermal_runaway_risk,
            "iterations": cr.iterations,
            "ambient_temp_c": quantize_float(cr.ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": quantize_float(cr.peak_temp_c, PREC_TEMP_C),
            "peak_temp_rise_c": quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C),
            "top_thermal_hotspots": [
                {
                    "layer": h.layer,
                    "x_mm": quantize_float(h.x_mm, PREC_MM),
                    "y_mm": quantize_float(h.y_mm, PREC_MM),
                    "temperature_c": quantize_float(h.temperature_c, PREC_TEMP_C),
                    "temp_rise_c": quantize_float(h.temp_rise_c, PREC_TEMP_C),
                }
                for h in kept_th
            ],
        }
        if th_omitted > 0:
            et_block["top_thermal_hotspots_omitted"] = th_omitted
        data["electro_thermal"] = compact_value(
            et_block,
            omit_defaults={"thermal_runaway_risk": False, "ambient_temp_c": 25.0},
            keep_keys=frozenset({"converged", "iterations", "peak_temp_c", "peak_temp_rise_c"}),
        )

    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        kept_cr, cr_omitted = truncate_top_n(
            rp.crossings,
            top_n,
            sort_key=crossing_sort_key,
        )
        rp_block: dict[str, Any] = {
            "scanned_nets": len(rp.scanned_nets),
            "total_crossings": len(rp.crossings),
            "passed": rp.passed,
            "top_crossings": [
                {
                    "net": c.net,
                    "layer": c.layer,
                    "ref_layer": c.ref_layer,
                    "kind": c.kind.value,
                    "length_mm": quantize_float(c.length_mm, PREC_MM),
                    "suggested_stitching_via_mm": [
                        quantize_float(c.suggested_stitching_via_mm[0], PREC_MM),
                        quantize_float(c.suggested_stitching_via_mm[1], PREC_MM),
                    ],
                }
                for c in kept_cr
            ],
        }
        if cr_omitted > 0:
            rp_block["top_crossings_omitted"] = cr_omitted
        data["return_path"] = compact_value(
            rp_block,
            omit_defaults={"scanned_nets": 0},
            keep_keys=frozenset({"passed", "total_crossings"}),
        )

    return compact_value(
        data,
        omit_defaults={"island_count": 0, "island_cell_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "max_ir_drop_mv",
                "sink_avg_ir_drop_mv",
                "effective_resistance_mohm",
                "joule_power_w",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_check",
                "electro_thermal",
                "return_path",
                "passed",
                "total_crossings",
                "converged",
            }
        ),
        float_decimals=6,
    )


def build_html_report_data(
    bundle: BoardAnalysisBundle,
    patch_result: PatchGenerationResult | None = None,
    *,
    after_bundle: BoardAnalysisBundle | None = None,
    ambient_temp_c: float = 25.0,
) -> HtmlReportData:
    ir = bundle.ir_result
    x_min = float(ir.x_coords_mm[0] - 0.5 * ir.dx_mm)
    x_max = float(ir.x_coords_mm[-1] + 0.5 * ir.dx_mm)
    y_min = float(ir.y_coords_mm[0] - 0.5 * ir.dy_mm)
    y_max = float(ir.y_coords_mm[-1] + 0.5 * ir.dy_mm)

    layers: list[LayerFieldMap] = []
    for idx, layer_name in enumerate(ir.layer_names):
        mask = ir.active_mask[idx]
        ir_drop_mv = np.where(mask, (ir.reference_voltage_v - ir.voltage_v[idx]) * 1e3, np.nan)
        j_map = np.where(mask, ir.current_density_a_per_mm2[idx], np.nan)
        t_rise = (
            bundle.coupled_result.thermal_result.temp_rise_c[idx]
            if bundle.coupled_result is not None
            else None
        )
        layers.append(
            LayerFieldMap(
                layer=layer_name,
                x_min_mm=x_min,
                x_max_mm=x_max,
                y_min_mm=y_min,
                y_max_mm=y_max,
                ir_drop_mv=ir_drop_mv,
                current_density_a_per_mm2=j_map,
                temp_rise_c=t_rise,
            )
        )

    hotspots: list[HotspotEntry] = [
        HotspotEntry(
            rank=h.rank,
            category="Current Density",
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            value=h.current_density_a_per_mm2,
            unit="A/mm^2",
            note=f"IR drop {h.ir_drop_mv:.2f} mV",
        )
        for h in ir.hotspots
    ]
    if bundle.coupled_result is not None:
        for th in bundle.coupled_result.thermal_result.hotspots:
            hotspots.append(
                HotspotEntry(
                    rank=th.rank,
                    category="Thermal",
                    net=bundle.target_net,
                    layer=th.layer,
                    x_mm=th.x_mm,
                    y_mm=th.y_mm,
                    value=th.temp_rise_c,
                    unit="C",
                    note=f"Peak {th.temperature_c:.1f} C",
                )
            )

    via_rows = [
        ViaTableRow(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            temp_rise_c=v.estimated_temp_rise_c,
            status="overloaded" if v.status == "OVERLOAD" else v.status.lower(),
            recommendation=v.recommendation,
        )
        for v in bundle.via_report.top_overloaded
    ]

    rp_overlays = (
        [
            ReturnPathOverlay(
                net=c.net,
                layer=c.layer,
                ref_layer=c.ref_layer,
                kind=c.kind.value,
                start_mm=c.start_mm,
                end_mm=c.end_mm,
                length_mm=c.length_mm,
                suggested_stitching_via_mm=c.suggested_stitching_via_mm,
                severity_score=c.severity_score,
                note=c.note,
            )
            for c in bundle.return_path_report.crossings[:50]
        ]
        if bundle.return_path_report is not None
        else []
    )

    comparison: BeforeAfterComparison | None = None
    if patch_result is not None and after_bundle is not None:
        patch_entries = [
            PatchStatusEntry(
                patch_id=p.patch_id,
                kind=p.kind.value,
                net=p.net,
                layer=p.layer,
                status="applied",
                new_drc_errors=0,
                summary=p.rationale,
            )
            for p in patch_result.patches
        ]
        before_peak_t = (
            bundle.coupled_result.peak_temp_c if bundle.coupled_result is not None else None
        )
        after_peak_t = (
            after_bundle.coupled_result.peak_temp_c
            if after_bundle.coupled_result is not None
            else None
        )
        before_rp_cnt = (
            len(bundle.return_path_report.crossings)
            if bundle.return_path_report is not None
            else 0
        )
        after_rp_cnt = (
            len(after_bundle.return_path_report.crossings)
            if after_bundle.return_path_report is not None
            else 0
        )
        comparison = BeforeAfterComparison(
            before_max_ir_drop_mv=ir.max_ir_drop_v * 1e3,
            after_max_ir_drop_mv=after_bundle.ir_result.max_ir_drop_v * 1e3,
            before_peak_temp_c=before_peak_t,
            after_peak_temp_c=after_peak_t,
            before_peak_j_a_per_mm2=ir.peak_current_density_a_per_mm2,
            after_peak_j_a_per_mm2=after_bundle.ir_result.peak_current_density_a_per_mm2,
            before_return_crossings=before_rp_cnt,
            after_return_crossings=after_rp_cnt,
            patch_entries=patch_entries,
            downgrade_advice=list(patch_result.downgrade_advice),
        )

    return HtmlReportData(
        board_name=bundle.board.name,
        layers=layers,
        hotspots=hotspots,
        overloaded_vias=via_rows,
        return_path_overlays=rp_overlays,
        comparison=comparison,
        ambient_temp_c=ambient_temp_c,
    )


def run_doctor() -> dict[str, Any]:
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


def run_bench() -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM benchmark."""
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


def run_draft_intent(input_path: Path, output_yaml: Path) -> dict[str, Any]:
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        net_map = json.loads(input_path.read_text(encoding="utf-8"))
        if not isinstance(net_map, dict):
            raise ValueError("Netlist JSON must map net names to lists of component designators.")
        intent = draft_power_intent_from_netlist(net_map)
        source_kind = "netlist_json"
    else:
        board = load_jlc_board(input_path)
        intent = draft_power_intent_from_board(board)
        source_kind = "jlc_board"

    dump_power_intent(intent, output_yaml)
    return compact_value(
        {
            "source_kind": source_kind,
            "output": normalize_path_str(output_yaml),
            "rails_drafted": len(intent.rails),
            "ground_nets": sorted(intent.ground_nets),
            "unconfirmed_count": intent.unconfirmed_count(),
        },
        keep_keys=frozenset({"source_kind", "output", "rails_drafted", "unconfirmed_count"}),
    )


def run_validate(board_path: Path, *, with_cli: bool = False) -> dict[str, Any]:
    board = load_jlc_board(board_path)
    bbox = board.bounding_box_mm()
    result: dict[str, Any] = {
        "board_name": board.name,
        "valid_parse": True,
        "copper_layers": len(board.copper_layers()),
        "total_stackup_layers": len(board.stackup),
        "nets": len(board.nets),
        "traces": len(board.traces),
        "vias": len(board.vias),
        "polygons": len(board.polygons),
        "pads": len(board.pads),
        "components": len(board.components),
        "keepouts": len(board.keepouts),
        "bounding_box_mm": (
            [quantize_float(v, PREC_MM) for v in bbox] if bbox is not None else None
        ),
    }
    epcb2 = resolve_epcb2_file(board_path)
    if with_cli and epcb2 is not None:
        client = LcedaCliClient()
        try:
            fmt = client.validate_format(epcb2, max_problems=10)
            result["cli_format_validation"] = fmt.to_compact_dict(top_n=10)
        except LcedaCliError as exc:
            result["cli_format_validation"] = {
                "ok": False,
                "error": sanitize_error_text(str(exc)),
            }
    return compact_value(
        result,
        omit_defaults={
            "traces": 0,
            "vias": 0,
            "polygons": 0,
            "pads": 0,
            "components": 0,
            "keepouts": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "valid_parse",
                "copper_layers",
                "total_stackup_layers",
                "nets",
                "cli_format_validation",
                "ok",
            }
        ),
        float_decimals=PREC_MM,
    )


def run_analyze(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
    )
    summary = bundle_to_compact_dict(bundle, top_n=top_n)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(out_json)
    return summary


def run_report(
    board_path: Path,
    output_html: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
    )
    patch_res = generate_patches_for_bundle(bundle)
    report_data = build_html_report_data(
        bundle,
        patch_result=patch_res,
        ambient_temp_c=ambient_temp_c,
    )
    written = write_interactive_html_report(report_data, output_html)
    ir = bundle.ir_result
    compact: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "peak_current_density_a_per_mm2": quantize_float(
            ir.peak_current_density_a_per_mm2, PREC_J
        ),
        "active_cell_count": ir.active_cell_count,
        "via_passed": bundle.via_report.passed,
        "via_overloaded_count": bundle.via_report.overloaded_count,
        "proposed_patches": len(patch_res.patches),
        "downgrade_advice_count": len(patch_res.downgrade_advice),
        "output_html": normalize_path_str(written),
    }
    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        compact["electro_thermal_converged"] = cr.converged
        compact["peak_temp_c"] = quantize_float(cr.peak_temp_c, PREC_TEMP_C)
        compact["peak_temp_rise_c"] = quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C)
    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        compact["return_path_passed"] = rp.passed
        compact["return_path_crossings"] = len(rp.crossings)
    return compact_value(
        compact,
        omit_defaults={
            "via_overloaded_count": 0,
            "downgrade_advice_count": 0,
            "return_path_crossings": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "max_ir_drop_mv",
                "effective_resistance_mohm",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_passed",
                "proposed_patches",
                "output_html",
                "electro_thermal_converged",
                "return_path_passed",
            }
        ),
        float_decimals=4,
    )


def run_patch(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
    apply: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
    )
    patch_res = generate_patches_for_bundle(bundle)
    kept_patches, patches_omitted = truncate_top_n(
        patch_res.patches,
        top_n,
        sort_key=lambda p: (p.kind.value, p.net, p.layer, p.patch_id),
    )
    kept_downgrades, downgrades_omitted = truncate_top_n(
        patch_res.downgrade_advice,
        top_n,
        sort_key=lambda d: (
            d.kind.value,
            d.net,
            d.layer,
            quantize_float(d.x_mm, PREC_MM) or 0.0,
            quantize_float(d.y_mm, PREC_MM) or 0.0,
            d.candidate_id,
        ),
    )
    result: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "dry_run": not apply,
        "applied": False,
        "apply_status": "dry_run_only" if not apply else "not_applied",
        "proposed_count": len(patch_res.patches),
        "downgrade_count": len(patch_res.downgrade_advice),
        "patches": [p.to_compact_dict() for p in kept_patches],
        "downgrade_advice": [d.to_compact_dict() for d in kept_downgrades],
    }
    if patches_omitted > 0:
        result["patches_omitted"] = patches_omitted
    if downgrades_omitted > 0:
        result["downgrade_omitted"] = downgrades_omitted

    if apply:
        cli_status = inspect_lceda_cli()
        epcb2 = resolve_epcb2_file(board_path)
        result["applied"] = False
        if not cli_status.available or not cli_status.meets_minimum:
            result["apply_status"] = "blocked_cli_unavailable"
            result["apply_note"] = cli_status.note
        elif epcb2 is None:
            result["apply_status"] = "blocked_non_epcb2_input"
            result["apply_note"] = "requires_epcb2_input"
        else:
            result["apply_status"] = "not_applied_preview_only"
            result["apply_note"] = (
                f"preview_only:lceda-pro {cli_status.version_text} on {epcb2.name}"
            )

    result = compact_value(
        result,
        omit_defaults={"downgrade_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "dry_run",
                "applied",
                "apply_status",
                "proposed_count",
            }
        ),
        float_decimals=PREC_MM,
    )

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(result, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        result["out_json"] = normalize_path_str(out_json)
    return result


def plan_run_state_to_dict(state: PlanRunState) -> dict[str, Any]:
    """Serialize a `PlanRunState` into a compact JSON-compatible dictionary."""
    return {
        "ok": state.status == "completed",
        "run_id": state.run_id,
        "plan_id": state.plan_id,
        "plan_hash": state.plan_hash,
        "status": state.status,
        "target_document_uuid": state.target_document_uuid,
        "waves": [list(w) for w in state.waves],
        "order": list(state.order),
        "log_path": state.log_path,
        "created_at": state.created_at,
        "updated_at": state.updated_at,
        "version": state.version,
        "steps": {
            sid: {
                "step_id": rec.step_id,
                "tool": rec.tool,
                "status": rec.status,
                "read_only": rec.read_only,
                "retry_safe": rec.retry_safe,
                "error": rec.error,
                "error_code": rec.error_code,
                "result": rec.result,
                "started_at": rec.started_at,
                "finished_at": rec.finished_at,
            }
            for sid, rec in state.steps.items()
        },
    }


def _validate_output_path(
    raw_path: Any,
    *,
    allowed_suffixes: tuple[str, ...],
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output file path against traversal, .git writes, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output path must be a non-empty string.")
    candidate = Path(raw_path)
    safe_raw = sanitize_error_text(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output path: {safe_raw!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"MCP output path {safe_raw!r} must have one of extensions {allowed_suffixes}."
        )
    if ".git" in resolved.parts:
        raise ValueError(f"Writing inside .git directory is forbidden: {safe_raw!r}")

    if allowed_roots is None:
        env_root = os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
        if env_root:
            roots = (Path(env_root).resolve(),)
        else:
            roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
    else:
        roots = tuple(r.resolve() for r in allowed_roots)

    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError("MCP output path is outside allowed output roots.")
    return resolved


def _require_str_arg(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Missing or invalid required string argument: {key!r}")
    return val


def _mint_board_handle(
    board_path: Path,
    *,
    board_name: str,
    target_net: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> str:
    resolved_str = str(board_path.resolve())
    key: dict[str, Any] = {"kind": "board", "board_path": resolved_str}
    payload: dict[str, Any] = {"board_path": resolved_str}
    if target_net is not None:
        key["net"] = target_net
        payload["net"] = target_net
    meta = {"board_name": board_name}
    if metadata:
        meta.update(metadata)
    fp = canonical_json_fingerprint({"board_path": resolved_str, "board_name": board_name})
    return _HANDLE_STORE.register(
        key,
        prefix="c",
        payload=payload,
        fingerprint=fp,
        metadata=meta,
    )


def _mint_patch_handles(
    board_path: Path,
    patches: list[dict[str, Any]],
) -> list[str]:
    resolved_str = str(board_path.resolve())
    refs: list[str] = []
    for item in patches:
        patch_id = str(item.get("patch_id", ""))
        patch_net = item.get("net")
        payload: dict[str, Any] = {"board_path": resolved_str}
        if isinstance(patch_net, str) and patch_net:
            payload["net"] = patch_net
        fp = canonical_json_fingerprint(item)
        p_ref = _HANDLE_STORE.register(
            {"kind": "patch", "board_path": resolved_str, "patch_id": patch_id},
            prefix="p",
            payload=payload,
            fingerprint=fp,
            metadata={
                "patch_id": patch_id,
                "kind": item.get("kind"),
                "layer": item.get("layer"),
                "params": copy.deepcopy(item.get("params", {})),
                "rationale": item.get("rationale"),
            },
        )
        item["patch_ref"] = p_ref
        refs.append(p_ref)
    return refs


def _expand_handle_args(
    tool_name: str,
    raw_args: dict[str, Any],
    *,
    expose_raw: bool,
) -> dict[str, Any]:
    """Expand short `board_ref` (`c_*`) and `patch_ref` (`p_*`) handles before schema validation."""
    tool = _REGISTRY.get(tool_name, expose_raw=expose_raw)
    if tool is None:
        return dict(raw_args)

    allowed_props = set((tool.input_schema.get("properties") or {}).keys())
    expanded = dict(raw_args)
    user_keys = set(raw_args.keys())

    if "board_ref" in expanded and expanded["board_ref"] is not None:
        expanded = _HANDLE_STORE.expand(
            expanded,
            handle_field="board_ref",
            expected_prefix="c",
        )
    if "patch_ref" in expanded and expanded["patch_ref"] is not None:
        expanded = _HANDLE_STORE.expand(
            expanded,
            handle_field="patch_ref",
            expected_prefix="p",
        )

    # Drop any handle-injected keys that the target tool schema does not accept
    # (e.g. a rail-scoped board_ref passed into eprjphys_validate), while keeping
    # all user-supplied keys intact so schema validation still rejects bad input.
    for key in list(expanded.keys()):
        if key not in user_keys and key not in allowed_props:
            expanded.pop(key, None)
    return expanded


def _make_structured_error(
    exc: BaseException,
    *,
    tool_name: str,
) -> dict[str, Any]:
    if isinstance(exc, ToolArgumentError):
        err_type = "KeyError" if exc.code == "UNKNOWN_TOOL" else "ValueError"
        next_action = exc.hint or (
            "Check tool name via tools/list and verify required arguments match the schema."
        )
        env = make_error_envelope(
            exc.code,
            exc.message,
            retry_safe=False,
            phase="validation",
            next_action=next_action,
            details=exc.details or ({"field": exc.field} if exc.field else None),
            executed=False,
        )
        env["error_type"] = err_type
        return env

    if isinstance(exc, PolicyViolationError):
        env = make_error_envelope(
            exc.code,
            exc.message,
            retry_safe=False,
            phase="policy",
            next_action=f"Use semantic tool '{exc.recommended_tool}' instead of raw API calls.",
            details={
                "api_path": exc.api_path,
                "recommended_tool": exc.recommended_tool,
                "forbidden_fields": list(exc.forbidden_fields),
                **exc.details,
            },
            executed=False,
        )
        env["error_type"] = type(exc).__name__
        env["recommended_tool"] = exc.recommended_tool
        return env

    if isinstance(exc, HandleStoreError):
        env = make_error_envelope(
            exc.code,
            exc.message,
            retry_safe=False,
            phase="handle_resolution",
            next_action=(
                "Re-run eprjphys_validate, eprjphys_analyze, or eprjphys_propose_patch "
                "to obtain a fresh handle."
            ),
            details={"handle": exc.handle, **exc.details},
            executed=False,
        )
        env["error_type"] = type(exc).__name__
        return env

    if isinstance(exc, DesignPlanError):
        env = make_error_envelope(
            exc.error_code,
            str(exc),
            retry_safe=False,
            phase="plan",
            next_action="Inspect the plan definition or JSONL run log before retrying.",
            executed=False,
        )
        env["error_type"] = type(exc).__name__
        return env

    if isinstance(exc, SolverWorkerError):
        env = make_error_envelope(
            exc.error_code,
            str(exc),
            retry_safe=exc.error_code in {"SOLVER_WORKER_TIMEOUT", "SOLVER_WORKER_BUSY"},
            phase="solver_worker",
            next_action="Inspect solver payload/grid size or retry with a larger timeout.",
            details=exc.details,
        )
        env["error_type"] = type(exc).__name__
        return env

    if isinstance(exc, PluginError):
        env = make_error_envelope(
            "SOLVER_PLUGIN_ERROR",
            str(exc),
            retry_safe=False,
            phase="solver_plugin",
            next_action="Verify plugin_id, action, and payload against registered solver plugins.",
        )
        env["error_type"] = type(exc).__name__
        return env

    if isinstance(exc, FileNotFoundError):
        env = make_error_envelope(
            "FILE_NOT_FOUND",
            sanitize_error_text(str(exc)),
            retry_safe=False,
            phase="input",
            next_action="Verify the input file or board directory path exists.",
            executed=False,
        )
        env["error_type"] = "FileNotFoundError"
        return env

    if isinstance(exc, ValueError):
        env = make_error_envelope(
            "INVALID_ARGUMENT",
            sanitize_error_text(str(exc)),
            retry_safe=False,
            phase="validation",
            next_action=f"Fix invalid arguments for '{tool_name}' and retry.",
            executed=False,
        )
        env["error_type"] = "ValueError"
        return env

    env = make_error_envelope(
        "INTERNAL_ERROR",
        sanitize_error_text(str(exc)),
        retry_safe=False,
        phase="execution",
        next_action="Inspect eprjphys_diagnostics for recent execution context before retrying.",
    )
    env["error_type"] = type(exc).__name__
    return env


def _compact_if_oversized(
    tool_name: str,
    payload: dict[str, Any],
    *,
    response_detail: str,
    compact_threshold_bytes: int,
) -> dict[str, Any]:
    if (
        tool_name == "eprjphys_result_read"
        or response_detail == "full"
        or payload.get("ok") is not True
    ):
        return payload

    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) <= compact_threshold_bytes:
        return payload

    ref = _RESPONSE_STORE.save(payload, tool_name=tool_name)
    if ref is None:
        return payload

    summary: dict[str, Any] = {"ok": True}
    scalar_preview_keys = (
        "board_name",
        "target_net",
        "board_ref",
        "patch_ref",
        "max_ir_drop_mv",
        "sink_avg_ir_drop_mv",
        "effective_resistance_mohm",
        "active_cell_count",
        "proposed_count",
        "downgrade_count",
        "dry_run",
        "applied",
        "apply_status",
        "output_html",
        "run_id",
        "plan_id",
        "status",
    )
    for key in scalar_preview_keys:
        if key in payload:
            summary[key] = payload[key]

    summary["truncated"] = True
    summary["result_ref"] = ref
    summary["stored_chars"] = len(serialized)
    summary["available_keys"] = sorted(payload.keys())
    summary["next_action"] = (
        f"Payload exceeded {compact_threshold_bytes} bytes; call "
        f"eprjphys_result_read(result_ref='{ref}', path=..., search=..., offset=0, limit=50) "
        "to inspect details, or re-run with response_detail='full'."
    )
    return summary


def _execute_validated_tool(
    name: str,
    validated_args: dict[str, Any],
    *,
    allowed_output_roots: tuple[Path, ...] | None,
    expose_raw: bool,
    session_id: str,
) -> dict[str, Any]:
    if name == "eprjphys_doctor":
        return {"ok": True, **run_doctor()}

    if name == "eprjphys_self_benchmark":
        return {"ok": True, **run_bench()}

    if name == "eprjphys_validate":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_validate(board_path, with_cli=bool(validated_args.get("with_cli", False)))
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_draft_intent":
        in_path = Path(_require_str_arg(validated_args, "input_path"))
        out_yaml = _validate_output_path(
            validated_args.get("output_yaml"),
            allowed_suffixes=(".yaml", ".yml"),
            allowed_roots=allowed_output_roots,
        )
        return {"ok": True, **run_draft_intent(in_path, out_yaml)}

    if name == "eprjphys_analyze":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_analyze(
            board_path,
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            top_n=int(validated_args.get("top_n", 10)),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net"),
            metadata={
                "source_refs": out.get("source_refs", []),
                "sink_refs": out.get("sink_refs", []),
            },
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_propose_patch":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        dry_run = bool(validated_args.get("dry_run", True))
        out = run_patch(
            board_path,
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            top_n=int(validated_args.get("top_n", 10)),
            apply=not dry_run,
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net"),
        )
        patch_refs = _mint_patch_handles(board_path, out.get("patches", []))
        res: dict[str, Any] = {
            "ok": True,
            **out,
            "board_ref": board_ref,
            "patch_refs": patch_refs,
        }
        if patch_refs:
            res["patch_ref"] = patch_refs[0]
        return res

    if name == "eprjphys_report":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out_html = _validate_output_path(
            validated_args.get("output_html"),
            allowed_suffixes=(".html", ".htm"),
            allowed_roots=allowed_output_roots,
        )
        out = run_report(
            board_path,
            out_html,
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            top_n=int(validated_args.get("top_n", 10)),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net"),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_result_read":
        res = _RESPONSE_STORE.read(
            str(validated_args["result_ref"]),
            path=validated_args.get("path"),
            search=validated_args.get("search"),
            offset=int(validated_args.get("offset", 0)),
            limit=int(validated_args.get("limit", 50)),
        )
        if res.get("ok") is False:
            err_code = str(res.get("error_code") or "RESULT_READ_ERROR")
            err_msg = str(res.get("error") or "Failed to read stored result.")
            env = make_error_envelope(
                err_code,
                err_msg,
                retry_safe=False,
                phase="result_read",
                next_action=(
                    "Verify result_ref/path/search parameters or re-run the producing tool."
                ),
                details={k: v for k, v in res.items() if k not in {"ok", "error", "error_code"}},
                executed=False,
            )
            env["error_type"] = "ValueError"
            return env
        return res

    if name == "eprjphys_handle_resolve":
        record = _HANDLE_STORE.resolve(
            str(validated_args["handle"]),
            expected_prefix=validated_args.get("expected_prefix"),
            expected_fingerprint=validated_args.get("expected_fingerprint"),
        )
        return {
            "ok": True,
            "handle": record.handle,
            "prefix": record.prefix,
            "key": record.key,
            "payload": record.payload,
            "fingerprint": record.fingerprint,
            "metadata": record.metadata,
        }

    if name == "eprjphys_plan_run":
        plan_obj = validated_args["plan"]
        raw_log = validated_args.get("log_path")
        validated_log = (
            _validate_output_path(
                raw_log,
                allowed_suffixes=(".jsonl", ".log", ".json"),
                allowed_roots=allowed_output_roots,
            )
            if raw_log is not None
            else None
        )

        def _plan_executor(step_tool: str, step_args: dict[str, Any]) -> dict[str, Any]:
            if step_tool in _PLAN_DENIED_RECURSIVE_TOOLS:
                raise DesignPlanError(
                    f"Recursive plan tool '{step_tool}' is forbidden inside a plan.",
                    error_code="PLAN_TOOL_DENIED",
                )
            return dispatch_tool(
                step_tool,
                step_args,
                allowed_output_roots=allowed_output_roots,
                expose_raw=False,
                session_id=session_id,
            )

        state = _PLAN_RUNNER.run(
            plan_obj,
            _plan_executor,
            log_path=validated_log,
            run_id=validated_args.get("run_id"),
        )
        return plan_run_state_to_dict(state)

    if name == "eprjphys_plan_resume":
        log_path = Path(_require_str_arg(validated_args, "log_path"))

        def _resume_executor(step_tool: str, step_args: dict[str, Any]) -> dict[str, Any]:
            if step_tool in _PLAN_DENIED_RECURSIVE_TOOLS:
                raise DesignPlanError(
                    f"Recursive plan tool '{step_tool}' is forbidden inside a plan.",
                    error_code="PLAN_TOOL_DENIED",
                )
            return dispatch_tool(
                step_tool,
                step_args,
                allowed_output_roots=allowed_output_roots,
                expose_raw=False,
                session_id=session_id,
            )

        state = _PLAN_RUNNER.resume_run(log_path, _resume_executor)
        return plan_run_state_to_dict(state)

    if name == "eprjphys_diagnostics":
        target_session = str(validated_args.get("session_id", "default"))
        limit = int(validated_args.get("limit", 20))
        include_timings = bool(validated_args.get("include_timings", True))
        with _TIMING_LOCK:
            timings_copy = list(_RECENT_TIMINGS)
        return {
            "ok": True,
            "session_id": target_session,
            "history": _EXECUTION_HISTORY.snapshot(target_session, newest_first=True)[:limit],
            "sessions": _EXECUTION_HISTORY.sessions(),
            "timing_summary": (
                aggregate_timing_records(timings_copy) if include_timings else None
            ),
            "recent_timings_count": len(timings_copy),
            "response_store": _RESPONSE_STORE.stats(),
            "handle_store": _HANDLE_STORE.stats(),
        }

    if name == "eprjphys_raw_solver_invoke":
        plugin_id = str(validated_args["plugin_id"])
        action = str(validated_args["action"])
        payload = validated_args.get("payload") or {}
        _API_POLICY.enforce(f"solver.{plugin_id}.{action}", kwargs=payload)
        include_fields = bool(validated_args.get("include_fields", False))
        if bool(validated_args.get("isolated", False)):
            runner = get_default_solver_runner()
            result_data = runner.run(
                plugin_id,
                action,
                payload,
                timeout_ms=validated_args.get("timeout_ms"),
                include_fields=include_fields,
            )
            return {
                "ok": True,
                "plugin_id": plugin_id,
                "action": action,
                "isolated": True,
                "result": result_data,
            }
        raw_res = get_default_solver_registry().execute(plugin_id, action, payload)
        return {
            "ok": True,
            "plugin_id": plugin_id,
            "action": action,
            "isolated": False,
            "result": serialize_solver_result(raw_res, include_fields=include_fields),
        }

    if name == "eprjphys_raw_api_invoke":
        api_path = str(validated_args["api_path"])
        call_args = validated_args.get("args")
        call_kwargs = validated_args.get("kwargs")
        decision = _API_POLICY.enforce(api_path, args=call_args, kwargs=call_kwargs)
        return {
            "ok": True,
            "policy_allowed": decision.allowed,
            "api_path": api_path,
            "args": list(call_args) if isinstance(call_args, list) else [],
            "kwargs": dict(call_kwargs) if isinstance(call_kwargs, dict) else {},
            "note": (
                "Raw API call passed ApiInvokePolicy guardrails; live EDA execution requires "
                "an active JLC EDA Pro bridge peer."
            ),
        }

    raise ToolArgumentError(
        f"Unknown EprjPhys MCP tool: {name}",
        code="UNKNOWN_TOOL",
        field_name="name",
    )


def dispatch_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
    expose_raw: bool = False,
    session_id: str = "default",
    compact_threshold_bytes: int = COMPACT_RESULT_THRESHOLD_BYTES,
) -> dict[str, Any]:
    """Dispatch coarse-grained tool calls with schema, handle, policy, and envelope guards."""
    raw_args = arguments if isinstance(arguments, dict) else {}
    req_id = f"mcp-{uuid.uuid4().hex[:12]}"
    collector = TimingCollector(request_id=req_id, path=f"mcp/{name}")
    token = activate_timing_collector(collector)
    _EXECUTION_HISTORY.start(name, request_id=req_id, session_id=session_id, args=raw_args)

    result: dict[str, Any] | None = None
    caught_exc: BaseException | None = None
    try:
        with collector.span(name):
            # Pre-check unknown/raw tool before handle expansion.
            if not _REGISTRY.is_tool_allowed(name, expose_raw=expose_raw):
                _REGISTRY.validate_arguments(name, raw_args, expose_raw=expose_raw)

            expanded_args = _expand_handle_args(name, raw_args, expose_raw=expose_raw)
            validated_args = _REGISTRY.validate_arguments(
                name,
                expanded_args,
                expose_raw=expose_raw,
            )
            response_detail = str(validated_args.get("response_detail", "compact"))
            target_client_id = validated_args.get("target_client_id")
            target_document_uuid = validated_args.get("target_document_uuid")

            ctx_mgr = (
                routing_context(
                    target_client_id=target_client_id,
                    target_document_uuid=target_document_uuid,
                )
                if (target_client_id is not None or target_document_uuid is not None)
                else contextlib.nullcontext()
            )
            with ctx_mgr:
                raw_result = _execute_validated_tool(
                    name,
                    validated_args,
                    allowed_output_roots=allowed_output_roots,
                    expose_raw=expose_raw,
                    session_id=session_id,
                )

            result = _compact_if_oversized(
                name,
                raw_result,
                response_detail=response_detail,
                compact_threshold_bytes=compact_threshold_bytes,
            )
            return result
    except Exception as exc:
        caught_exc = exc
        result = _make_structured_error(exc, tool_name=name)
        return result
    finally:
        reset_timing_collector(token)
        failed = caught_exc is not None or (
            isinstance(result, Mapping) and result.get("ok") is False
        )
        sealed = collector.seal(status="failed" if failed else "completed")
        with _TIMING_LOCK:
            _RECENT_TIMINGS.append(sealed)
        _EXECUTION_HISTORY.finish(
            req_id,
            session_id=session_id,
            state="failed" if failed else "completed",
            result=result,
            error=caught_exc,
        )


def dispatch_tool_json(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
    expose_raw: bool = False,
    session_id: str = "default",
    compact_threshold_bytes: int = COMPACT_RESULT_THRESHOLD_BYTES,
    pretty: bool = False,
) -> str:
    """Dispatch an MCP tool call and return canonical compact JSON."""
    payload = dispatch_tool(
        name,
        arguments,
        allowed_output_roots=allowed_output_roots,
        expose_raw=expose_raw,
        session_id=session_id,
        compact_threshold_bytes=compact_threshold_bytes,
    )
    return dumps_canonical(payload, pretty=pretty)


def _jsonrpc_error_response(
    req_id: Any,
    code: int,
    message: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": message}
    if data is not None:
        err["data"] = data
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": err,
    }


def handle_jsonrpc_request(
    message: dict[str, Any],
    expose_raw: bool = False,
) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request (matching the BridgeServer contract)."""
    if not isinstance(message, dict):
        return _jsonrpc_error_response(
            None,
            JSONRPC_INVALID_REQUEST,
            "Invalid JSON-RPC request: expected JSON object.",
            data={"executed": False, "error_code": "INVALID_REQUEST"},
        )

    has_id = "id" in message
    req_id = message.get("id")
    method = message.get("method")
    params = message.get("params")

    if not isinstance(method, str) or not method.strip():
        if not has_id:
            return None
        return _jsonrpc_error_response(
            req_id,
            JSONRPC_INVALID_REQUEST,
            "Invalid JSON-RPC request: missing string 'method'.",
            data={"executed": False, "error_code": "INVALID_REQUEST"},
        )

    if method == "notifications/initialized" or (
        method.startswith("notifications/") and not has_id
    ):
        return None

    if method == "initialize":
        proto = (
            str(params["protocolVersion"])
            if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str)
            else DEFAULT_PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "eprjphys", "version": __version__},
                "instructions": _MCP_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": _REGISTRY.list_tools(
                    expose_raw=expose_raw,
                    schema_key="inputSchema",
                )
            },
        }

    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error_response(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "tools/call requires an object 'params' payload.",
                data={"executed": False, "error_code": "INVALID_ARGUMENT"},
            )
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error_response(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "tools/call requires a non-empty string 'params.name'.",
                data={"executed": False, "error_code": "INVALID_ARGUMENT", "field": "name"},
            )
        raw_arguments = params.get("arguments")
        if raw_arguments is not None and not isinstance(raw_arguments, dict):
            return _jsonrpc_error_response(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "tools/call 'params.arguments' must be a JSON object when provided.",
                data={"executed": False, "error_code": "INVALID_ARGUMENT", "field": "arguments"},
            )

        # Pre-dispatch validation for tool visibility / schema errors -> JSON-RPC -32602.
        try:
            if not _REGISTRY.is_tool_allowed(tool_name, expose_raw=expose_raw):
                _REGISTRY.validate_arguments(tool_name, raw_arguments, expose_raw=expose_raw)
            expanded_check = _expand_handle_args(
                tool_name,
                raw_arguments or {},
                expose_raw=expose_raw,
            )
            _REGISTRY.validate_arguments(tool_name, expanded_check, expose_raw=expose_raw)
        except ToolArgumentError as exc:
            return _jsonrpc_error_response(
                req_id,
                JSONRPC_INVALID_PARAMS,
                exc.message,
                data={
                    "executed": False,
                    "error_code": exc.code,
                    **({"field": exc.field} if exc.field else {}),
                    **({"hint": exc.hint} if exc.hint else {}),
                    **({"details": exc.details} if exc.details else {}),
                },
            )
        except HandleStoreError:
            # Handle errors return structured MCP tool error envelopes below.
            pass

        result = dispatch_tool(
            tool_name,
            raw_arguments or {},
            expose_raw=expose_raw,
        )
        if not has_id:
            return None
        is_error = not bool(result.get("ok", True))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": dumps_canonical(result),
                    }
                ],
                "structuredContent": result,
                "isError": is_error,
            },
        }

    if not has_id:
        return None
    return _jsonrpc_error_response(
        req_id,
        JSONRPC_METHOD_NOT_FOUND,
        f"Method not found: {method}",
        data={"executed": False, "error_code": "METHOD_NOT_FOUND"},
    )


__all__ = [
    "COMPACT_RESULT_THRESHOLD_BYTES",
    "DEFAULT_PROTOCOL_VERSION",
    "TOOL_MANIFEST",
    "BoardAnalysisBundle",
    "build_html_report_data",
    "build_tool_registry",
    "bundle_to_compact_dict",
    "dispatch_tool",
    "dispatch_tool_json",
    "dumps_tool_manifest",
    "generate_patches_for_bundle",
    "get_api_invoke_policy",
    "get_execution_history",
    "get_handle_store",
    "get_plan_runner",
    "get_response_store",
    "get_tool_manifest",
    "get_tool_registry",
    "handle_jsonrpc_request",
    "plan_run_state_to_dict",
    "reset_runtime_stores",
    "resolve_epcb2_file",
    "resolve_rail_inputs",
    "run_analyze",
    "run_bench",
    "run_board_analysis",
    "run_doctor",
    "run_draft_intent",
    "run_patch",
    "run_report",
    "run_validate",
]

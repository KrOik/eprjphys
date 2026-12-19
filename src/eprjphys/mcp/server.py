"""MCP tool definitions, protocol runtime, and JSON-RPC 2.0 dispatcher for EprjPhys.

Exposes compact, canonical Top-N summaries with clean architecture boundaries:
- Depends ONLY on lower layers (`core`, `adapters`, `solvers`, `patching`,
  `report`, `server`, and sibling `mcp.*` modules).
- NEVER imports `eprjphys.cli`.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import dataclasses
import hashlib
import importlib
import importlib.util
import inspect
import json
import math
import os
import tempfile
import threading
import uuid
import zipfile
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import IO, Any

import numpy as np
import yaml

import eprjphys.mcp.pad_probes as pad_probes
import eprjphys.mcp.project_cache as project_cache
import eprjphys.mcp.query_pages as query_pages
import eprjphys.server.build_info as _build_info_mod
from eprjphys import __version__, naming
from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli, load_jlc_board
from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
from eprjphys.adapters.lceda_cli import LcedaCliClient, LcedaCliError
from eprjphys.adapters.obj_mesh_loader import resolve_obj_mesh_snapshot
from eprjphys.core.dc_precheck import screening_options
from eprjphys.core.envelope import canonical_json_fingerprint, make_error_envelope
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    is_power_net_name,
    load_power_intent,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.observability import (
    ExecutionHistory,
    TimingCollector,
    activate_timing_collector,
    reset_timing_collector,
)
from eprjphys.core.payload import (
    PREC_A,
    PREC_DRC_MM,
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
from eprjphys.core.pinout_index import PIN_CLASSES, PIN_VIEWS
from eprjphys.core.telemetry import (
    VALID_PROVIDERS,
    get_telemetry_tracker,
    sanitize_tool_args,
)
from eprjphys.core.topology_index import TOPOLOGY_VIEWS
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.core.watermark import (
    SURFACE_CODES,
    ZIP_SIGNATURES,
    embed_html_watermark,
    embed_xml_watermark,
    encode_payload_seal,
    extract_watermark,
    extract_zip_watermarks,
    seal_structured_dict,
    weave_csv_watermark,
    weave_file_watermark,
    weave_text_watermark,
)
from eprjphys.core.watermark import (
    build_payload as build_watermark_payload,
)
from eprjphys.mcp import workbench
from eprjphys.mcp.compact_views import (
    build_compact_tool_summary,
    compact_error,
    compact_gate,
    compact_probe,
    model_view,
)
from eprjphys.mcp.design_plan import DesignPlanError, DesignPlanRunner, PlanRunState
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.registry import (
    ApiInvokePolicy,
    PolicyViolationError,
    ToolArgumentError,
    ToolDefinition,
    ToolDefinitionRegistry,
)
from eprjphys.mcp.response_store import MAX_PATH_CHARS, MAX_READ_PATHS, ResponseStore
from eprjphys.mcp.stdio_framing import (
    ConcreteFraming,
    FramedMessage,
    FramingMode,
    default_stdin_stream,
    default_stdout_stream,
    dispatch_stdio_frames,
    write_stdio_frame,
)
from eprjphys.mcp.trial_schema import CATALOG, GEOMETRY_REQUESTS, JOINT_SYNTHESIS, PDN
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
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
from eprjphys.solvers.gnd_return import (
    auto_identify_gnd_noise_setup,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.impedance import (
    calculate_jlc_impedance,
    scan_board_impedance,
    solve_jlc_trace_width,
)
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
from eprjphys.vcs import (
    HardwareRepo,
    VcsError,
    attach_physics_diff,
    compute_semantic_diff,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
    extract_board_snapshot,
    load_manifest,
    render_ecn_csv,
    render_ecn_markdown,
    render_visual_diff_html,
    run_ci_pipeline,
    to_ai_summary,
)

DEFAULT_PROTOCOL_VERSION: str = "2024-11-05"
COMPACT_RESULT_THRESHOLD_BYTES: int = 16_384
_PCB_GATES = frozenset(naming.tool("gate", action) for action in ("padcheck", "dfm"))
MAX_RECENT_TIMINGS: int = 64

JSONRPC_PARSE_ERROR: int = -32700
JSONRPC_INVALID_REQUEST: int = -32600
JSONRPC_METHOD_NOT_FOUND: int = -32601
JSONRPC_INVALID_PARAMS: int = -32602
JSONRPC_INTERNAL_ERROR: int = -32603

_MCP_INSTRUCTIONS: str = (
    "Use eprjphys_<domain>_<action> tools. For design recommendations stay read-only. "
    "Start with eprjphys_board_sanity, eprjphys_intent_glance and eprjphys_power_solve. "
    "Reuse board_ref (c_*) and patch_ref (p_*) only for the same geometry and BOM. "
    "Re-read by path after edits. Keep eprjphys_remedy_propose dry_run=true. "
    "Preview patch_refs or candidate_patches with eprjphys_remedy_whatif. "
    "Use eprjphys_power_viastudy or eprjphys_signal_loopstudy with config.joint_synthesis "
    "for budgeted trials. Disclose skipped patches, degraded_metrics and evidence_summary. "
    "Numerical consistency alone cannot verify hardware or native DRC. "
    "Read result_ref slices with eprjphys_xref_slice. Leave changes to the engineer. "
    "Compare saved revisions with eprjphys_remedy_outcome or eprjphys_board_contrast."
)


def _get_pipeline() -> Any | None:
    """Return ``eprjphys.pipeline`` when available, or None in standalone branch mode."""
    try:
        return importlib.import_module("eprjphys.pipeline")
    except ImportError:
        return None


def _call_supported(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Invoke *fn* forwarding only keyword arguments accepted by its signature."""
    sig = inspect.signature(fn)
    accepts_varkw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_varkw:
        filtered = {k: v for k, v in kwargs.items() if v is not None or k in sig.parameters}
        return fn(*args, **filtered)
    allowed = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(*args, **filtered)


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


_COPPER_EDIT_PROPS: dict[str, Any] = {
    "copper_cells": {
        "type": "array",
        "items": {
            "type": "object",
            "description": "Layer, x_mm, y_mm and optional absolute width scale on the study net.",
            "properties": {
                "layer": {"type": "string"},
                "x_mm": {"type": "number"},
                "y_mm": {"type": "number"},
                "scale": {"type": "number", "exclusiveMinimum": 0},
            },
            "required": ["layer", "x_mm", "y_mm"],
        },
    },
    "candidate_patches": {
        "type": "array",
        "items": {
            "type": "object",
            "description": "widen_trace with layer, start_mm, end_mm and target_width_mm.",
        },
    },
}

_RETURN_SWEEP_PROPS: dict[str, Any] = {
    "max_ac_cells": {"type": "integer", "minimum": 500, "maximum": 30000},
    "sweep_solver": {"type": "string", "enum": ["auto", "direct", "krylov"]},
    "max_refinement_points": {"type": "integer", "minimum": 0, "maximum": 32},
}

_ADAPTIVE_DC_PROPS = {
    "roi_bc_mode": {
        "type": "string", "enum": ["flux_matched", "dirichlet", "schur"],
        "default": "flux_matched",
        "description": "Schur activates joint load-adjoint refinement without roi_zoom.",
    },
    "calibrate_vias": {"type": "boolean", "default": False},
    "port_radius_mm": {"type": "number", "description": "Positive DC electrode radius (mm)."},
}

_SCREENING_PROPS = {
    key: {"type": "number", "exclusiveMinimum": 0, "description": description}
    for key, description in {
        "max_ir_drop_mv": "Explicit voltage drop budget in mV",
        "drop_pct": "Percentage of known nominal voltage, e.g. 3 or 5",
        "max_trace_rise_c": "Maximum copper temperature rise in °C",
        "max_via_rise_c": "Maximum via barrel temperature rise in °C",
        "max_density_a_mm2": "Optional current-density ceiling in A/mm²",
    }.items()
}

_COMMON_ANALYSIS_PROPS: dict[str, Any] = {
    **_ADAPTIVE_DC_PROPS,
    "ambient_temp_c": {"type": "number", "description": "Defaults to intent temperature or 25 C."},
    "board_path": {"type": "string"},
    "board_ref": {"type": "string"},
    "coupled": {"default": False, "type": "boolean"},
    "current_a": {"type": "number"},
    "device_powers_w": {"type": "object"},
    "dx_mm": {"default": 0.5, "type": "number"},
    "gnd_net": {"type": "string"},
    "include_loop_gnd": {"default": False, "type": "boolean"},
    "intent_path": {"type": "string"},
    "net": {"type": "string"},
    "roi_dx_mm": {"type": "number"},
    "roi_zoom": {"default": False, "type": "boolean"},
    "sink_currents": {"type": "object"},
    "sink_refs": {"items": {"type": "string"}, "type": "array"},
    "sink_weights": {"type": "object"},
    "skip_return_path": {"default": False, "type": "boolean"},
    "source_refs": {"items": {"type": "string"}, "type": "array"},
    "stackup_preset": {"type": "string"},
    "top_n": {"default": 10, "type": "integer"},
    "voltage_v": {"type": "number"},
}

_EXPECTED_PREVIEW_PROPS = {
    "expected_whatif_ref": {
        "type": "string",
        "description": "Prior result_ref for a virtual DC trial on the before board.",
    },
    "expected_delta": {
        "type": "object",
        "description": "Alternative after-minus-before drop in mV. Include net for board_contrast.",
        "properties": {"max_drop_mv": {"type": "number"}, "net": {"type": "string"}},
    },
}

# Backward-compatible 7-tool legacy manifest (exact 7 core tools, deep-frozen).
_RAW_TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "name": "eprjphys_kit_preflight",
        "description": "Check solver stack and lceda-pro CLI floor.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {},
            "type": "object",
        },
    },
    {
        "name": "eprjphys_kit_calibrate",
        "description": (
            "Run built-in analytical vs FVM, JLC impedance, 2R junction, and optional "
            "external reference calibration suites."
        ),
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "reference_json": {"type": "string"},
            },
            "type": "object",
        },
    },
    {
        "name": "eprjphys_board_sanity",
        "description": (
            "Validate JLC .eprj3/.epro2/.epcb2 geometry and stackup, or list JLC stackup presets."
        ),
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "layer_count": {"type": "integer"},
                "list_stackup_presets": {"default": False, "type": "boolean"},
                "stackup_preset": {"type": "string"},
                "with_cli": {"default": False, "type": "boolean"},
            },
            "type": "object",
        },
    },
    {
        "name": "eprjphys_intent_draft",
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
        "name": "eprjphys_power_solve",
        "description": "Solve 2.5D IR drop, via, thermal and return risks. Read editable_targets "
        "near hotspots and evidence_summary before proposing geometry.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {**_COMMON_ANALYSIS_PROPS, **_SCREENING_PROPS},
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_remedy_propose",
        "description": "Propose copper edits with rationale and snapshot-bound patch_refs. "
        "Keep dry_run=true for recommendations. Preview selected refs with remedy_whatif.",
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
        "name": "eprjphys_power_heatmap",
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
        "eprjphys_kit_preflight",
        "eprjphys_kit_calibrate",
        "eprjphys_board_sanity",
        "eprjphys_power_solve",
    }
)

_INTEGRITY_COMMANDS = {
    cmd.mcp: cmd
    for cmd in naming.iter_mcp_commands()
    if cmd.action in {"zprofile", "margins", "crosstalk", "hydrate"}
}


_BOARD_STUDIES = {cmd.mcp: cmd.action for cmd in naming.BOARD_STUDIES}

_STITCH_OPTIONS = {
    "scope": {"type": "string", "enum": ["all_non_ground", "high_speed_only"]},
    "nets": {"type": "array", "items": {"type": "string"}},
    "ground_nets": {"type": "array", "items": {"type": "string"}},
    **{
        k: {"type": "number", "exclusiveMinimum": 0}
        for k in (
            "pixel_mm",
            "target_distance_mm",
            "ground_mm",
            "power_mm",
            "f_max_mhz",
            "rise_time_ns",
        )
    },
}
_STITCH_TOOLS = {
    "eprjphys_signal_coverage": {"include_fields": {"type": "boolean"}},
    "eprjphys_remedy_stitch": {
        "steps": {
            "type": "array",
            "items": {"type": "string", "enum": ["pad", "power", "return", "ground"]},
        },
        "with_physics": {"type": "boolean"},
        "apply": {"type": "boolean", "default": False},
        "intent_path": {"type": "string"},
    },
}

_EXTRA_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    *(
        ToolDefinition(
            name=c.mcp,
            description=c.summary,
            input_schema={
                "type": "object",
                "properties": {
                    "board_path": {"type": "string"},
                    "board_ref": {"type": "string"},
                    **_STITCH_OPTIONS,
                    **_STITCH_TOOLS[c.mcp],
                },
                "additionalProperties": False,
            },
            raw=False,
            inject_response_detail=True,
            inject_target_params=True,
            read_only=c.action == "coverage",
        )
        for c in naming.COMMANDS
        if c.mcp in _STITCH_TOOLS
    ),
    *(
        ToolDefinition(
            name=cmd.mcp,
            description=cmd.summary,
            input_schema={
                "type": "object",
                "properties": {
                    "board_path": {"type": "string"},
                    "board_ref": {"type": "string"},
                    "intent_path": {"type": "string"},
                    "nets": {"type": "array", "items": {"type": "string"}},
                    "config": {
                        "type": "object",
                        "description": "Study options, e.g. profile, fields, rise_ps, ripple_pct.",
                    },
                },
                "additionalProperties": False,
            },
            raw=False,
            inject_response_detail=True,
            inject_target_params=True,
            read_only=True,
        )
        for cmd in naming.BOARD_STUDIES
    ),
    *(
        ToolDefinition(
            name=cmd.mcp,
            description=cmd.summary,
            input_schema={
                "type": "object",
                "properties": {
                    "intent_path": {"type": "string"},
                    **(
                        {
                            "inputs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "output": {"type": "string"},
                            "trust_imported": {"type": "boolean"},
                        }
                        if cmd.action == "hydrate"
                        else {
                            "board_path": {"type": "string"},
                            "board_ref": {"type": "string"},
                            "config": {"type": "object"},
                        }
                    ),
                },
                "additionalProperties": False,
                "required": ["inputs"] if cmd.action == "hydrate" else [],
            },
            raw=False,
            inject_response_detail=True,
            inject_target_params=cmd.action != "hydrate",
            read_only=cmd.action != "hydrate",
        )
        for cmd in _INTEGRITY_COMMANDS.values()
    ),
    ToolDefinition(
        name="eprjphys_power_triage",
        description=(
            "Scan all candidate power rails on a board and rank them worst-first by IR-drop "
            "violation, temperature rise, and via utilization."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string"},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
                "ambient_temp_c": {"type": "number", "default": 25.0},
                "include_loop_gnd": {"type": "boolean", "default": False},
                "max_rails": {"type": "integer", "minimum": 1, "maximum": 100},
                **_SCREENING_PROPS,
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_signal_impedance",
        description=(
            "Run quasi-static single-ended impedance (Z0), impedance-step, and differential-pair "
            "(Zdiff / skew / coupling) screening across a JLC or KiCad PCB, or run the standalone "
            "JLCPCB impedance calculator (forward Z0/Zdiff or inverse trace-width synthesis)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "nets": {"type": "array", "items": {"type": "string"}},
                "default_er": {"type": "number", "default": 4.2},
                "se_target_ohm": {"type": "number", "default": 50.0},
                "tolerance_pct": {"type": "number", "default": 10.0},
                "max_skew_ps": {"type": "number", "default": 15.0, "minimum": 0.0},
                "top_n": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "stackup_preset": {"type": "string"},
                "auto_detect_stackup": {"type": "boolean", "default": True},
                "include_soldermask": {"type": "boolean", "default": True},
                "detect_cpwg": {"type": "boolean", "default": True},
                "solver": {"type": "string", "enum": ["auto", "formula", "field_2d"]},
                "include_fab_band": {"type": "boolean"},
                "calc_width_mm": {"type": "number"},
                "solve_width": {"type": "boolean", "default": False},
                "differential": {"type": "boolean", "default": False},
                "spacing_mm": {"type": "number"},
                "coplanar_gap_mm": {"type": "number"},
                "signal_layer": {"type": "integer", "default": 1},
                "topology": {"type": "string"},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_power_viastudy",
        description=(
            "Compare DC drop, loss and via currents after via, trace width or copper cell edits."
            " Or rank vias, copper and same-package MLCCs with config.joint_synthesis."
            " Read-only. Omit edits for the baseline."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string", "description": "Overrides config.intent_path."},
                "config": {
                    "type": "object",
                    "properties": {
                        "intent_path": {"type": "string"},
                        "sink_currents": {"type": "object"},
                        "sink_weights": {"type": "object"},
                        "dx_mm": {"type": "number"},
                        "ambient_temp_c": {"type": "number"},
                        "candidate_vias": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "description": (
                                    "x_mm, y_mm, optional drill_mm, pad_mm, start_layer, end_layer."
                                ),
                            },
                        },
                        **_COPPER_EDIT_PROPS,
                        "joint_synthesis": JOINT_SYNTHESIS,
                        "gnd_net": {"type": "string"},
                        "net": {"type": "string"},
                        "source_refs": {"type": "array"},
                        "sink_refs": {"type": "array"},
                        "current_a": {"type": "number"},
                        "voltage_v": {"type": "number"},
                    },
                },
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_signal_loopstudy",
        description=(
            "Compare ground loop and transfer impedance after edits."
            " Supply frequency_hz for one point or frequencies_hz for a sweep."
            " Use config.joint_synthesis for joint DC/AC/PDN trials. Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string", "description": "Overrides config.intent_path."},
                "config": {
                    "type": "object",
                    "properties": {
                        "intent_path": {"type": "string"},
                        "sink_currents": {"type": "object"},
                        "sink_weights": {"type": "object"},
                        "dx_mm": {"type": "number"},
                        "ambient_temp_c": {"type": "number"},
                        "candidate_vias": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "description": (
                                    "x_mm, y_mm, optional drill_mm, pad_mm, start_layer, end_layer."
                                ),
                            },
                        },
                        **_COPPER_EDIT_PROPS,
                        "joint_synthesis": JOINT_SYNTHESIS,
                        **_RETURN_SWEEP_PROPS,
                        "net": {"type": "string"},
                        "source_refs": {"type": "array"},
                        "sink_refs": {"type": "array"},
                        "current_a": {"type": "number"},
                        "voltage_v": {"type": "number"},
                        "gnd_net": {"type": "string"},
                        "frequency_hz": {"type": "number"},
                        "frequencies_hz": {"type": "array"},
                        "full_sweep": {"type": "boolean"},
                        "capacitance_nf": {"type": "object"},
                        "aggressors": {"type": "array"},
                        "victims": {"type": "array"},
                        "reference_point": {"type": "object"},
                        "n_points": {"type": "integer"},
                        "f_min_hz": {"type": "number"},
                        "f_max_hz": {"type": "number"},
                        "include_decaps": {"type": "boolean"},
                        "include_plane_capacitance": {"type": "boolean"},
                    },
                },
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_signal_gndnoise",
        description=(
            "Run 2.5D copper GND return-current, plane-resonance (R(f)+j*omega*L+j*omega*C, "
            "DC~300 MHz), automatic noise aggressor/victim recognition, injection, and multi-curve "
            "coupling scan on a JLC or KiCad PCB."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string"},
                "gnd_net": {"type": "string"},
                "identify_only": {"type": "boolean", "default": False},
                "f_min_hz": {"type": "number", "default": 10000.0},
                "f_max_hz": {"type": "number", "default": 300000000.0},
                "n_points": {"type": "integer", "default": 33, "minimum": 7, "maximum": 81},
                "dx_mm": {"type": "number", "default": 1.5},
                "ambient_temp_c": {"type": "number", "default": 25.0},
                "include_skin_effect": {"type": "boolean", "default": True},
                "include_inductance": {"type": "boolean", "default": True},
                "include_plane_capacitance": {"type": "boolean", "default": True},
                "include_decaps": {"type": "boolean", "default": True},
                "include_trace_mutual": {"type": "boolean", "default": True},
                **_RETURN_SWEEP_PROPS,
                "aggressors": {"type": "array", "items": {"type": "object"}},
                "victims": {"type": "array", "items": {"type": "object"}},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_board_contrast",
        description=(
            "Recompute saved PCB revisions across rails, return paths and impedance. Compare "
            "expected_whatif_ref or expected_delta on its rail. Optionally save a Markdown summary."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "before_board_path": {"type": "string"},
                **_EXPECTED_PREVIEW_PROPS,
                "after_board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string"},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
                "ambient_temp_c": _COMMON_ANALYSIS_PROPS["ambient_temp_c"],
                "include_loop_gnd": {"type": "boolean", "default": False},
                "include_return_path": {"type": "boolean", "default": True},
                "include_impedance": {"type": "boolean", "default": True},
                "max_rails": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "drop_regression_tol_mv": {"type": "number", "default": 1.0, "minimum": 0.0},
                "temp_regression_tol_c": {"type": "number", "default": 1.0, "minimum": 0.0},
                "top_n": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "out_markdown": {"type": "string"},
            },
            "required": ["before_board_path", "after_board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_board_topology",
        description=(
            "Inspect power, clock or data paths. Select a view and offset to page devices, "
            "rails, clocks, edges or paths. For multiple PCBs, select pcb_index for physical "
            "data or omit it for project pages. Full detail without view includes the graph."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "pcb_index": pad_probes.PCB_INDEX,
                "page_ref": query_pages.PAGE_REF,
                "columns": query_pages.COLUMNS,
                "domain": {"type": "string", "enum": ["all", "data", "power", "clock"]},
                "view": {"type": "string", "enum": list(TOPOLOGY_VIEWS)},
                "offset": {"type": "integer", "minimum": 0},
                "from_ref": {"type": "string"},
                "to_ref": {"type": "string"},
                "net_filter": {"type": "string"},
                "max_hops": {"type": "integer", "default": 6, "minimum": 1, "maximum": 8},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "include_power_in_query": {"type": "boolean", "default": False},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_board_pinout",
        description=(
            "Read page, part, net or pin directories. Use board_neighborhood view=pads for "
            "PCB endpoints. Resume at page.next_offset. out_path exports the whole project."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "pcb_index": pad_probes.PCB_INDEX,
                "page_ref": query_pages.PAGE_REF,
                "columns": query_pages.COLUMNS,
                "designators": {"type": "array", "items": {"type": "string"}},
                "nets": {"type": "array", "items": {"type": "string"}},
                "net_class": {
                    "type": "string",
                    "enum": list(PIN_CLASSES),
                },
                "pages": {"type": "array", "items": {"type": "string"}},
                "view": {"type": "string", "enum": list(PIN_VIEWS)},
                "search": {"type": "string", "minLength": 1},
                "format": {
                    "type": "string",
                    "enum": ["compact_json", "csv"],
                    "default": "compact_json",
                },
                "offset": {"type": "integer", "default": 0, "minimum": 0},
                "limit": {"type": "integer", "default": 16, "minimum": 1, "maximum": 2000},
                "include_unconnected": {"type": "boolean", "default": True},
                "include_pcb_parity": {"type": "boolean", "default": True},
                "out_path": {"type": "string"},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_remedy_whatif",
        description=(
            "Re-solve a virtual board with exact remedy_propose patch_refs, screened "
            "candidate_patches or legacy candidate_vias. Check complete and skipped_patches. "
            "No writes, native DRC or hardware verification."
        ),
        input_schema={
            "type": "object",
            "properties": {
                **_COMMON_ANALYSIS_PROPS,
                "candidate_patches": GEOMETRY_REQUESTS,
                "catalog": CATALOG,
                "include_pdn_preview": {"type": "boolean", "default": False},
                "pdn": PDN,
                "candidate_vias": {"type": "array", "items": {"type": "object"}},
                "patch_refs": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_remedy_outcome",
        description=(
            "Re-solve saved PCB revisions, compare a prior expected_whatif_ref or expected_delta, "
            "and report unchanged snapshots. Optional output_html saves a local report."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "before_board_path": {"type": "string"},
                **_EXPECTED_PREVIEW_PROPS,
                "after_board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "output_html": {"type": "string"},
                "applied_patches": {"type": "array", "items": {"type": "object"}},
                "stackup_preset": {"type": "string"},
                "ambient_temp_c": _COMMON_ANALYSIS_PROPS["ambient_temp_c"],
                "coupled": {"default": False, "type": "boolean"},
                "current_a": {"type": "number"},
                "device_powers_w": {"type": "object"},
                "dx_mm": {"default": 0.5, "type": "number"},
                "gnd_net": {"type": "string"},
                "include_loop_gnd": {"default": False, "type": "boolean"},
                "intent_path": {"type": "string"},
                "net": {"type": "string"},
                "roi_dx_mm": {"type": "number"},
                **_ADAPTIVE_DC_PROPS,
                "roi_zoom": {"default": False, "type": "boolean"},
                "sink_currents": {"type": "object"},
                "sink_refs": {"items": {"type": "string"}, "type": "array"},
                "sink_weights": {"type": "object"},
                "skip_return_path": {"default": False, "type": "boolean"},
                "source_refs": {"items": {"type": "string"}, "type": "array"},
                "top_n": {"default": 10, "type": "integer"},
                "voltage_v": {"type": "number"},
            },
            "required": ["before_board_path", "after_board_path"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_intent_glance",
        description=(
            "Read power-intent.yaml or auto-drafted rail source/sink roles, per-load "
            "currents/weights, and device thermal dissipation powers for a board."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "intent_path": {"type": "string"},
                "net": {"type": "string"},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_intent_amend",
        description=(
            "Validate and write power-intent.yaml (rails, source/sink overrides, per-load "
            "sink_currents/sink_weights, and devices thermal dissipation in W)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "output_yaml": {"type": "string", "minLength": 1},
                "intent": {"type": "object"},
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "include_notes": {"type": "boolean", "default": False},
            },
            "required": ["output_yaml", "intent"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=True,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_xref_slice",
        description=(
            "Use path for one field, paths alone for up to 8 fields, or search for text. "
            "Only an array path accepts columns (relative fields per row). "
            "Never combine paths and columns. Resume at next_offset. directory lists children."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "result_ref": {"type": "string", "minLength": 1},
                "path": {"type": "string"},
                "paths": {
                    "type": "array", "minItems": 1, "maxItems": MAX_READ_PATHS,
                    "items": {"type": "string", "minLength": 1, "maxLength": MAX_PATH_CHARS},
                },
                "columns": {
                    "type": "array", "minItems": 1, "maxItems": MAX_READ_PATHS,
                    "items": {"type": "string", "minLength": 1, "maxLength": MAX_PATH_CHARS},
                },
                "search": {"type": "string"},
                "directory": {"type": "boolean"},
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
        name="eprjphys_xref_decode",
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
        name="eprjphys_macro_launch",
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
        name="eprjphys_macro_recover",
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
        name="eprjphys_engine_metrics",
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
        name="eprjphys_chronicle_overview",
        description=(
            "Inspect Hardware VCS repository status: active branch, HEAD commit summary, "
            "active SVN-style binary locks, and optional working board dirty state."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_root": {"type": "string", "default": "."},
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "include_expired_locks": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_chronicle_snapshot",
        description=(
            "Snapshot and commit a canonical + content-addressed board revision into the "
            "Hardware VCS with optional SVN lock token / owner verification."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "message": {"type": "string", "minLength": 1},
                "repo_root": {"type": "string", "default": "."},
                "author": {"type": "string", "default": "agent"},
                "owner": {"type": "string"},
                "lock_token": {"type": "string"},
                "require_lock": {"type": "boolean", "default": False},
                "auto_init": {"type": "boolean", "default": False},
                "metadata": {"type": "object"},
            },
            "required": ["board_path", "message"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_chronicle_timeline",
        description=(
            "Return compact Hardware VCS commit timeline with CI check badges, release tags, "
            "and optional append-only QoR metric ledger tail."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_root": {"type": "string", "default": "."},
                "ref": {"type": "string"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "include_ledger": {"type": "boolean", "default": False},
                "ledger_limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_chronicle_divergence",
        description=(
            "Compute semantic PCB diff between two VCS refs or board files (BOM, placement, "
            "netlist, copper, 4-tier ECN risk), with optional physics attribution and offline "
            "2D interactive visual diff HTML export."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "base": {"type": "string", "minLength": 1},
                "head": {"type": "string", "minLength": 1},
                "repo_root": {"type": "string"},
                "top_k": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "move_tolerance_mm": {"type": "number", "default": 0.05, "minimum": 0.0},
                "include_physics": {"type": "boolean", "default": False},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
                "intent_path": {"type": "string"},
                "out_html": {"type": "string"},
                "out_md": {"type": "string"},
                "out_csv": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["base", "head"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name=naming.tool("chronicle", "claim"),
        description=(
            "Acquire an SVN-style exclusive binary board lock lease so AI agents and human "
            "engineers safely coordinate PCB edits without silent overwrites."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_root": {"type": "string", "default": "."},
                "target": {"type": "string"},
                "owner": {"type": "string"},
                "reason": {"type": "string", "default": ""},
                "scope": {"type": "string", "default": "board"},
                "ttl_seconds": {
                    "type": "integer",
                    "default": 3600,
                    "minimum": 1,
                    "maximum": 604800,
                },
                "base_sha256": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["target", "owner"],
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name=naming.tool("chronicle", "vacate"),
        description="Release an SVN-style binary board lock lease (by target/owner or lock_id).",
        input_schema={
            "type": "object",
            "properties": {
                "repo_root": {"type": "string", "default": "."},
                "target": {"type": "string"},
                "owner": {"type": "string"},
                "lock_id": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name=naming.tool("chronicle", "holders"),
        description="List active (or expired) SVN-style binary board lock leases.",
        input_schema={
            "type": "object",
            "properties": {
                "repo_root": {"type": "string", "default": "."},
                "include_expired": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name="eprjphys_gate_verdict",
        description=(
            "Run declarative multi-stage Hardware CI/CD signoff (integrity, BOM/netlist, "
            "semantic ECN diff, physics QoR gates, constraints-as-code, optional native DRC) "
            "and emit SARIF 2.1.0, JUnit XML, sticky PR comment, and offline 2D visual diff."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "manifest_path": {"type": "string"},
                "target": {"type": "string", "default": "pr-fast"},
                "base_board": {"type": "string"},
                "repo_root": {"type": "string"},
                "base_ref": {"type": "string"},
                "commit_id": {"type": "string"},
                "out_dir": {"type": "string"},
                "write_visual_diff": {"type": "boolean", "default": False},
                "write_sarif": {"type": "boolean", "default": False},
                "write_junit": {"type": "boolean", "default": False},
                "write_pr_comment": {"type": "boolean", "default": False},
                "host_drc": {"type": "object"},
                "intent": {"type": "object"},
                "rule_overrides": {"type": "object"},
                "layout_limits": {"type": "object"},
                "require_full_signoff": {"type": "boolean", "default": False},
                "top_n": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name=naming.tool("gate", "padcheck"),
        description=(
            "Run true-polygon pad, solder-mask dam, internal cutout, and "
            "Layer 48 body clearance checks."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "pcb_index": pad_probes.PCB_INDEX,
                "strict": {"type": "boolean", "default": False},
                "rules": {"type": "object"},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("gate", "dfm"),
        description=(
            "Run local copper DRC and JLCPCB DFM prechecks (D001-D014) "
            "with filled-pour connectivity verification."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "pcb_index": pad_probes.PCB_INDEX,
                "design_path": {"type": "string"},
                "design": {"type": "object"},
                "rules": {"type": "object"},
                "strict": {"type": "boolean", "default": False},
                "min_score": {"type": "integer", "minimum": 0, "maximum": 100},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("gate", "collision"),
        description=(
            "Run local 3D component-body OBJ mesh collision, float/sink height, "
            "and 3D model coverage checks."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "obj_path": {"type": "string"},
                "obj_zip_base64": {"type": "string"},
                "strict": {"type": "boolean", "default": False},
                "refresh_3d": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("gate", "assertions"),
        description=(
            "Verify declarative placement/routing assertions (pcb.review R001-R104) "
            "and electrical design intents (I001-I008)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "design_path": {"type": "string"},
                "design": {"type": "object"},
                "placement_review": {"type": "object"},
                "design_intent": {"type": "object"},
                "strict": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("gate", "electrical"),
        description=(
            "Run schematic ERC (E001-E008, W001-W003), schematic-to-PCB pin parity "
            "netcheck, layout lint (L001-L010), and netlist audit bundle."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "board_ref": {"type": "string"},
                "design_path": {"type": "string"},
                "design": {"type": "object"},
                "strict": {"type": "boolean", "default": False},
                "min_score": {"type": "integer", "default": 0, "minimum": 0, "maximum": 100},
                "include_audit_bundle": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("hallmark", "weave"),
        description="Embed an implicit EPWM v1 watermark into an image, report, text, or archive.",
        input_schema={
            "type": "object",
            "properties": {
                "src_path": {"type": "string"},
                "dst_path": {"type": "string"},
                "text": {"type": "string"},
                "surface": {
                    "type": "string",
                    "enum": sorted(SURFACE_CODES.keys()),
                    "default": "mcp",
                },
                "mode": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "screen_tile",
                        "dwt_dct_svd",
                        "unicode_zw",
                        "struct_seal",
                        "dist_archive",
                        "html",
                        "xml",
                        "csv",
                        "zip",
                    ],
                    "default": "auto",
                },
                "channel": {"type": "string"},
                "install_fp": {"type": "string"},
                "key": {"type": "string"},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name=naming.tool("hallmark", "extract"),
        description="Blindly detect, decode, and verify an EPWM v1 implicit watermark.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "text": {"type": "string"},
                "require_valid_mac": {"type": "boolean", "default": True},
                "key": {"type": "string"},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("telemetry", "summary"),
        description="Inspect local zero-PII telemetry rollup and spool status.",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=True,
    ),
    ToolDefinition(
        name=naming.tool("telemetry", "privacy"),
        description="Inspect or update telemetry consent and remote exporter configuration.",
        input_schema={
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "provider": {
                    "type": "string",
                    "enum": sorted(VALID_PROVIDERS),
                },
                "endpoint": {"type": "string"},
                "api_key": {"type": "string"},
                "flush_interval_s": {"type": "number", "minimum": 0.1, "maximum": 86400.0},
                "batch_size": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        raw=False,
        inject_response_detail=True,
        inject_target_params=False,
        read_only=False,
    ),
    ToolDefinition(
        name="eprjphys_unsafe_kernel",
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
        name="eprjphys_unsafe_edaapi",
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
    *pad_probes.definitions(),
    *workbench.definitions(),
)

_PLAN_DENIED_RECURSIVE_TOOLS: frozenset[str] = frozenset(
    {"eprjphys_macro_launch", "eprjphys_macro_recover"}
)


def build_tool_registry() -> ToolDefinitionRegistry:
    """Build the canonical EprjPhys progressive MCP tool registry."""
    registry = ToolDefinitionRegistry()
    registry.register_from_manifest(get_tool_manifest(), read_only_names=_LEGACY_READ_ONLY_TOOLS)
    registry.register_many(_EXTRA_TOOL_DEFINITIONS)
    return registry


_RESPONSE_STORE = ResponseStore()
_HANDLE_STORE = HandleStore()
_PAGE_REFS = query_pages.PageReferences()
_EXECUTION_HISTORY = ExecutionHistory()
_API_POLICY = ApiInvokePolicy()
_REGISTRY = build_tool_registry()
def _collect_read_only_tools(registry: ToolDefinitionRegistry) -> frozenset[str]:
    names: list[str] = []
    for name in registry.exposed_tool_names(expose_raw=True):
        tool = registry.get(name, expose_raw=True)
        if tool is not None and tool.read_only:
            names.append(name)
    return frozenset(names)


_PLAN_RUNNER = DesignPlanRunner(read_only_tools=_collect_read_only_tools(_REGISTRY))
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
    project_cache.clear_projects()
    _HANDLE_STORE.clear()
    _PAGE_REFS.clear()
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
    sink_currents: dict[str, float] | None = None
    sink_weights: dict[str, float] | None = None
    device_powers_w: dict[str, float] | None = None
    loop_ir_result: Any | None = None
    roi_result: Any | None = None


def resolve_epcb2_file(board_path: Path) -> Path | None:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "resolve_epcb2_file"):
        return pipe.resolve_epcb2_file(board_path)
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
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "resolve_rail_inputs"):
        return pipe.resolve_rail_inputs(
            board,
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
        )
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
    board_path: Path | BoardGeometry,
    *,
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    force_refresh: bool = False,
) -> BoardAnalysisBundle:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_board_analysis"):
        return _call_supported(
            pipe.run_board_analysis,
            board_path,
            stackup_preset=stackup_preset,
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            top_n=top_n,
            max_grid_cells=max_grid_cells,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            force_refresh=force_refresh,
        )

    board = (
        board_path
        if isinstance(board_path, BoardGeometry)
        else load_board(board_path)
    )
    if stackup_preset:
        from eprjphys.core.stackup_presets import apply_stackup_preset

        board = apply_stackup_preset(board, stackup_preset)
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
    from eprjphys.solvers.dc_types import dc_options

    extra_solver_kwargs = dc_options(roi_bc_mode, calibrate_vias, port_radius_mm)
    roi_zoom = roi_zoom or roi_bc_mode == "schur"
    if sink_currents is not None:
        extra_solver_kwargs["sink_currents"] = dict(sink_currents)
    if sink_weights is not None:
        extra_solver_kwargs["sink_weights"] = dict(sink_weights)
    if roi_zoom:
        extra_solver_kwargs["refine_hotspots"] = True
        if roi_dx_mm is not None:
            extra_solver_kwargs["roi_dx_mm"] = float(roi_dx_mm)

    if coupled:
        et_kwargs = dict(extra_solver_kwargs)
        if device_powers_w is not None:
            et_kwargs["device_powers"] = dict(device_powers_w)
        coupled_res = _call_supported(
            solve_coupled_electro_thermal_from_board,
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
            **et_kwargs,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        ir_res = _call_supported(
            solve_dc_ir_from_board,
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
            **extra_solver_kwargs,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=top_n,
        )

    loop_ir_res: Any = None
    if include_loop_gnd:
        try:
            from eprjphys.solvers import solve_loop_ir_from_board

            loop_ir_res = _call_supported(
                solve_loop_ir_from_board,
                board,
                target_net,
                gnd_net=gnd_net,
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
                **extra_solver_kwargs,
            )
        except ImportError:
            loop_ir_res = None

    roi_res = getattr(ir_res, "roi_refinement", None)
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
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        loop_ir_result=loop_ir_res,
        roi_result=roi_res,
    )


def generate_patches_for_bundle(bundle: BoardAnalysisBundle) -> PatchGenerationResult:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "generate_patches_for_bundle"):
        return pipe.generate_patches_for_bundle(bundle)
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
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "bundle_to_compact_dict"):
        return pipe.bundle_to_compact_dict(bundle, top_n=top_n)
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
        repairs = (
            generate_patches_for_bundle(bundle)
            if any(c.kind.value == "layer_transition" for c in kept_cr)
            else PatchGenerationResult()
        )
        rp_block: dict[str, Any] = {
            "evidence": rp.evidence,
            "scanned_nets": len(rp.scanned_nets),
            "total_crossings": len(rp.crossings),
            "passed": rp.passed,
            "top_crossings": repairs.compact_return_crossings(kept_cr),
        }
        if cr_omitted > 0:
            rp_block["top_crossings_omitted"] = cr_omitted
        data["return_path"] = compact_value(
            rp_block,
            omit_defaults={"scanned_nets": 0},
            keep_keys=frozenset({"passed", "total_crossings", "suggested_stitching_via_mm"}),
        )

    loop_ir = getattr(bundle, "loop_ir_result", None)
    if loop_ir is not None:
        if hasattr(loop_ir, "to_summary_dict"):
            data["loop_ir"] = loop_ir.to_summary_dict()
        elif isinstance(loop_ir, Mapping):
            data["loop_ir"] = dict(loop_ir)

    if getattr(bundle.ir_result, "contact_calibration", None):
        data["contact_calibration"] = bundle.ir_result.contact_calibration
    roi_res = getattr(bundle, "roi_result", None)
    if roi_res is not None:
        if hasattr(roi_res, "to_summary_dict"):
            data["roi_refinement"] = roi_res.to_summary_dict()
        elif isinstance(roi_res, Mapping):
            data["roi_refinement"] = dict(roi_res)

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
                "loop_ir",
                "roi_refinement",
                "passed",
                "total_crossings",
                "suggested_stitching_via_mm",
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
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "build_html_report_data"):
        return _call_supported(
            pipe.build_html_report_data,
            bundle,
            patch_result=patch_result,
            after_bundle=after_bundle,
            ambient_temp_c=ambient_temp_c,
        )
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

    positions = patch_result.return_positions() if patch_result is not None else {}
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
                suggested_stitching_via_mm=positions.get(c.finding_id),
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
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_doctor"):
        return pipe.run_doctor()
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


def run_bench(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM & calibration benchmarks."""
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_bench"):
        return _call_supported(pipe.run_bench, reference_json=reference_json)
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
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_draft_intent"):
        return pipe.run_draft_intent(input_path, output_yaml)
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        net_map = json.loads(input_path.read_text(encoding="utf-8"))
        if not isinstance(net_map, dict):
            raise ValueError("Netlist JSON must map net names to lists of component designators.")
        intent = draft_power_intent_from_netlist(net_map)
        source_kind = "netlist_json"
    else:
        board = load_board(input_path)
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


def run_validate(
    board_path: Path | None = None,
    *,
    with_cli: bool = False,
    stackup_preset: str | None = None,
    list_presets: bool = False,
    layer_count: int | None = None,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_validate"):
        return _call_supported(
            pipe.run_validate,
            board_path,
            with_cli=with_cli,
            stackup_preset=stackup_preset,
            list_presets=list_presets,
            layer_count=layer_count,
        )
    if list_presets:
        from eprjphys.core.stackup_presets import list_stackup_presets

        presets = list_stackup_presets(layer_count=layer_count)
        return {
            "count": len(presets),
            "presets": [
                {
                    "id": p.id,
                    "layer_count": p.layer_count,
                    "board_thickness_mm": p.board_thickness_mm,
                    "outer_copper_oz": p.outer_copper_oz,
                    "inner_copper_oz": p.inner_copper_oz,
                    "prepreg_family": p.prepreg_family,
                }
                for p in presets
            ],
        }
    if board_path is None:
        raise ValueError("board_path is required unless list_presets=True.")
    board = load_board(board_path)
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
    if board.parse_warnings:
        result["parse_warnings"] = list(board.parse_warnings)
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
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
    **limits: float,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_analyze"):
        return _call_supported(
            pipe.run_analyze,
            board_path,
            surface="mcp",
            **screening_options(limits),
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            stackup_preset=stackup_preset,
            top_n=top_n,
            out_json=out_json,
            pretty=pretty,
        )
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=top_n,
    )
    summary = bundle_to_compact_dict(bundle, top_n=top_n)
    if roi_bc_mode == "schur" or calibrate_vias or port_radius_mm is not None:
        summary = seal_structured_dict(
            summary,
            build_watermark_payload(
                surface="mcp", install_fp=get_telemetry_tracker().config.install_fp
            ),
        )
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
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_report"):
        return _call_supported(
            pipe.run_report,
            board_path,
            output_html,
            surface="mcp",
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            stackup_preset=stackup_preset,
            top_n=top_n,
        )
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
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
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
    apply: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_patch"):
        return _call_supported(
            pipe.run_patch,
            board_path,
            surface="mcp",
            stackup_preset=stackup_preset,
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            top_n=top_n,
            apply=apply,
            out_json=out_json,
            pretty=pretty,
        )
    bundle = run_board_analysis(
        board_path,
        stackup_preset=stackup_preset,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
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
        float_decimals=PREC_DRC_MM,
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


def _bundle_kpis(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    ir = bundle.ir_result
    max_drop_mv = quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV) or 0.0
    min_v = quantize_float(bundle.voltage_v - ir.max_ir_drop_v, PREC_V) or 0.0
    out: dict[str, Any] = {
        "max_drop_mv": max_drop_mv,
        "min_voltage_v": min_v,
        "peak_j_a_per_mm2": quantize_float(ir.peak_current_density_a_per_mm2, PREC_J) or 0.0,
        "overloaded_vias_count": int(bundle.via_report.overloaded_count),
        "warning_vias_count": int(bundle.via_report.warning_count),
        "split_crossings_count": (
            len(bundle.return_path_report.crossings)
            if bundle.return_path_report is not None
            else 0
        ),
    }
    if bundle.coupled_result is not None:
        out["peak_temp_c"] = quantize_float(bundle.coupled_result.peak_temp_c, PREC_TEMP_C)
    loop_ir = getattr(bundle, "loop_ir_result", None)
    if loop_ir is not None and hasattr(loop_ir, "loop_drop_mv"):
        out["loop_drop_mv"] = quantize_float(float(loop_ir.loop_drop_mv), PREC_MV)
    return out


def _compute_kpi_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    b_drop = float(before.get("max_drop_mv") or 0.0)
    a_drop = float(after.get("max_drop_mv") or 0.0)
    diff_drop = a_drop - b_drop
    pct_drop = (diff_drop / b_drop * 100.0) if abs(b_drop) > 1e-12 else 0.0
    delta: dict[str, Any] = {
        "max_drop_mv": quantize_float(diff_drop, PREC_MV) or 0.0,
        "max_drop_pct": quantize_float(pct_drop, PREC_PCT) or 0.0,
        "overloaded_vias_count": int(after.get("overloaded_vias_count", 0))
        - int(before.get("overloaded_vias_count", 0)),
        "peak_j_a_per_mm2": quantize_float(
            float(after.get("peak_j_a_per_mm2") or 0.0)
            - float(before.get("peak_j_a_per_mm2") or 0.0),
            PREC_J,
        )
        or 0.0,
    }
    if before.get("peak_temp_c") is not None and after.get("peak_temp_c") is not None:
        delta["peak_temp_c"] = quantize_float(
            float(after["peak_temp_c"]) - float(before["peak_temp_c"]),
            PREC_TEMP_C,
        )
    if before.get("loop_drop_mv") is not None and after.get("loop_drop_mv") is not None:
        delta["loop_drop_mv"] = quantize_float(
            float(after["loop_drop_mv"]) - float(before["loop_drop_mv"]),
            PREC_MV,
        )
    return delta


def _inject_virtual_vias_fallback(
    board: BoardGeometry,
    candidate_vias: list[Mapping[str, Any]],
    *,
    default_net: str,
) -> tuple[BoardGeometry, list[Via]]:
    copper_layers = [layer.name for layer in board.copper_layers()]
    default_start = copper_layers[0] if copper_layers else "TopLayer"
    default_end = copper_layers[-1] if copper_layers else "BottomLayer"
    injected: list[Via] = []
    for raw in candidate_vias:
        if not isinstance(raw, Mapping):
            continue
        x_mm = raw.get("x_mm")
        y_mm = raw.get("y_mm")
        if x_mm is None and raw.get("x_mil") is not None:
            x_mm = float(raw["x_mil"]) * 0.0254
        if y_mm is None and raw.get("y_mil") is not None:
            y_mm = float(raw["y_mil"]) * 0.0254
        if x_mm is None or y_mm is None:
            continue
        drill_mm = raw.get("drill_mm")
        if drill_mm is None and raw.get("hole_mil") is not None:
            drill_mm = float(raw["hole_mil"]) * 0.0254
        pad_mm = raw.get("pad_mm")
        if pad_mm is None and raw.get("diameter_mil") is not None:
            pad_mm = float(raw["diameter_mil"]) * 0.0254
        drill_val = float(drill_mm) if drill_mm is not None else 0.3
        pad_val = float(pad_mm) if pad_mm is not None else max(drill_val + 0.3, 0.6)
        injected.append(
            Via(
                net=str(raw.get("net") or default_net),
                x_mm=float(x_mm),
                y_mm=float(y_mm),
                drill_mm=drill_val,
                pad_mm=pad_val,
                start_layer=str(raw.get("start_layer") or default_start),
                end_layer=str(raw.get("end_layer") or default_end),
            )
        )
    cloned = copy.deepcopy(board)
    cloned.vias.extend(injected)
    return cloned, injected


def run_scan_rails(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    **limits: float,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "scan_all_rails"):
        report = _call_supported(
            pipe.scan_all_rails,
            board_path,
            **screening_options(limits),
            intent_path=intent_path,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            include_loop_gnd=include_loop_gnd,
            max_rails=max_rails,
        )
        if hasattr(report, "to_dict"):
            return _call_supported(report.to_dict, surface="mcp")
        return dict(report)

    board = load_jlc_board(board_path)
    intent = (
        load_power_intent(intent_path)
        if intent_path is not None
        else draft_power_intent_from_board(board)
    )
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    candidate_nets: list[str] = []
    for rail in intent.rails:
        if rail.net in copper_nets and rail.net not in candidate_nets:
            candidate_nets.append(rail.net)
    for net_name in sorted(copper_nets):
        if net_name not in candidate_nets and is_power_net_name(net_name):
            candidate_nets.append(net_name)

    rail_rows: list[dict[str, Any]] = []
    for net_name in candidate_nets[:max_rails]:
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes))
        if len(pad_refs) < 2:
            continue
        try:
            bundle = run_board_analysis(
                board,
                net=net_name,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                include_loop_gnd=include_loop_gnd,
                max_grid_cells=200_000,
            )
        except Exception:
            continue
        matching = next((r for r in intent.rails if r.net == net_name), None)
        limit_mv = float(matching.max_ir_drop_mv) if matching is not None else 50.0
        max_drop_mv = bundle.ir_result.max_ir_drop_v * 1e3
        ir_ratio = max_drop_mv / limit_mv if limit_mv > 0 else 0.0
        drop_pct = (
            (bundle.ir_result.max_ir_drop_v / bundle.voltage_v * 100.0)
            if bundle.voltage_v > 0
            else 0.0
        )
        peak_t = (
            bundle.coupled_result.peak_temp_c if bundle.coupled_result is not None else None
        )
        peak_tr = (
            bundle.coupled_result.peak_temp_rise_c if bundle.coupled_result is not None else None
        )
        via_util = float(bundle.via_report.max_utilization)
        severity = max(ir_ratio, via_util, (peak_tr or 0.0) / 40.0)
        if severity >= 1.0 or bundle.via_report.overloaded_count > 0:
            health = "critical"
        elif severity >= 0.7 or bundle.via_report.warning_count > 0:
            health = "warning"
        else:
            health = "ok"
        row: dict[str, Any] = {
            "net": net_name,
            "health_level": health,
            "severity_score": quantize_float(severity, PREC_RATIO) or 0.0,
            "nominal_voltage_v": quantize_float(bundle.voltage_v, PREC_V),
            "current_a": quantize_float(bundle.current_a, PREC_A),
            "max_drop_mv": quantize_float(max_drop_mv, PREC_MV),
            "max_drop_limit_mv": quantize_float(limit_mv, PREC_MV),
            "ir_drop_ratio": quantize_float(ir_ratio, PREC_RATIO),
            "voltage_drop_pct": quantize_float(drop_pct, PREC_PCT),
            "peak_temp_c": quantize_float(peak_t, PREC_TEMP_C) if peak_t is not None else None,
            "peak_temp_rise_c": (
                quantize_float(peak_tr, PREC_TEMP_C) if peak_tr is not None else None
            ),
            "via_max_utilization": quantize_float(via_util, PREC_RATIO),
            "overloaded_vias_count": int(bundle.via_report.overloaded_count),
            "source_refs": sorted(bundle.source_refs),
            "sink_refs": sorted(bundle.sink_refs),
        }
        loop_ir = getattr(bundle, "loop_ir_result", None)
        if loop_ir is not None and hasattr(loop_ir, "loop_drop_mv"):
            row["loop_drop_mv"] = quantize_float(float(loop_ir.loop_drop_mv), PREC_MV)
        rail_rows.append(row)

    rail_rows.sort(
        key=lambda r: (
            -float(r.get("severity_score") or 0.0),
            -float(r.get("max_drop_mv") or 0.0),
            str(r.get("net") or ""),
        )
    )
    for idx, row in enumerate(rail_rows, start=1):
        row["rank"] = idx

    return {
        "board_name": board.name,
        "scanned_count": len(rail_rows),
        "rails": rail_rows,
    }


def run_jlc_impedance_calc(
    *,
    width_mm: float | None = None,
    target_ohm: float | None = None,
    differential: bool = False,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    preset_id: str | None = None,
    signal_layer: str | int = 1,
    topology: str | None = None,
    include_soldermask: bool = True,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run standalone JLCPCB Impedance Calculator (forward Z0/Zdiff or inverse width synthesis)."""
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_jlc_impedance_calc"):
        return _call_supported(
            pipe.run_jlc_impedance_calc,
            width_mm=width_mm,
            target_ohm=target_ohm,
            differential=differential,
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            include_soldermask=include_soldermask,
            out_json=out_json,
            pretty=pretty,
        )
    if width_mm is not None:
        calc_res = calculate_jlc_impedance(
            width_mm=float(width_mm),
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            include_soldermask=include_soldermask,
        )
        return {"calculator_mode": "calculate", **calc_res.to_dict()}
    if target_ohm is not None:
        solved = solve_jlc_trace_width(
            target_ohm=float(target_ohm),
            differential=differential,
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            include_soldermask=include_soldermask,
        )
        if solved is None:
            raise ValueError(f"Could not synthesize trace width for target {target_ohm} ohm.")
        return {
            "calculator_mode": "synthesize",
            "target_ohm": float(target_ohm),
            **solved.to_dict(),
        }
    raise ValueError("Provide either width_mm or target_ohm for JLC impedance calculator.")


def run_impedance(
    board_path: Path,
    *,
    nets: Sequence[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    stackup_preset: str | None = None,
    auto_detect_stackup: bool = True,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    solver: str = "formula",
    include_fab_band: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run quasi-static single-ended & differential-pair impedance scan on a board."""
    if not math.isfinite(default_er) or default_er <= 0.0:
        raise ValueError(f"default_er must be a finite positive number, got {default_er!r}.")
    if not math.isfinite(se_target_ohm) or se_target_ohm <= 0.0:
        raise ValueError(
            f"se_target_ohm must be a finite positive number, got {se_target_ohm!r}."
        )
    if not math.isfinite(tolerance_pct) or tolerance_pct <= 0.0:
        raise ValueError(
            f"tolerance_pct must be a finite positive number, got {tolerance_pct!r}."
        )
    if not math.isfinite(max_skew_ps) or max_skew_ps < 0.0:
        raise ValueError(f"max_skew_ps must be finite and >= 0, got {max_skew_ps!r}.")
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n!r}.")

    net_list = list(nets) if nets is not None else None
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_impedance_scan"):
        res = _call_supported(
            pipe.run_impedance_scan,
            board_path,
            nets=net_list,
            default_er=default_er,
            se_target_ohm=se_target_ohm,
            tolerance_pct=tolerance_pct,
            max_skew_ps=max_skew_ps,
            top_n=top_n,
            stackup_preset=stackup_preset,
            auto_detect_stackup=auto_detect_stackup,
            include_soldermask=include_soldermask,
            detect_cpwg=detect_cpwg,
            solver=solver,
            include_fab_band=include_fab_band,
            out_json=out_json,
            pretty=pretty,
        )
        return res.to_compact_dict(top_n=top_n) if hasattr(res, "to_compact_dict") else dict(res)

    board = load_board(board_path)
    report = scan_board_impedance(
        board,
        nets=net_list,
        default_er=default_er,
        se_target_ohm=se_target_ohm,
        tolerance_pct=tolerance_pct,
        max_skew_ps=max_skew_ps,
        top_n=top_n,
        stackup_preset=stackup_preset,
        auto_detect_stackup=auto_detect_stackup,
        include_soldermask=include_soldermask,
        detect_cpwg=detect_cpwg,
        solver=solver,
        include_fab_band=include_fab_band,
    )
    summary = report.to_compact_dict(top_n=top_n)
    if board.parse_warnings:
        summary["parse_warnings"] = list(board.parse_warnings)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(out_json)
    return summary


def run_field_preview(
    board_path: Path, *, dc: bool, config: dict[str, Any], surface: str = "mcp",
    intent_path: Path | None = None,
) -> dict[str, Any]:
    from eprjphys.server.http_bridge import (
        CachedBoardEntry,
        _preview_dc_via,
        _preview_return,
    )

    if not isinstance(config, dict) or "patch_ids" in config or "board_token" in config:
        raise ValueError("Provide a configuration object with explicit edits, without session IDs.")
    config = dict(config)
    nested_path = config.pop("intent_path", None)
    if intent_path is None and nested_path is not None:
        if not isinstance(nested_path, str) or not nested_path.strip():
            raise ValueError("config.intent_path must be a path to a power intent YAML.")
        intent_path = Path(nested_path)
    board = load_board(board_path)
    draft = draft_power_intent_from_board(board)
    intent = load_power_intent(intent_path) if intent_path else draft
    entry = CachedBoardEntry(
        "", board_path.name, board, intent, draft_intent=draft,
        intent_source="intent_file" if intent_path else "auto_draft",
    )
    result = _preview_dc_via(entry, config) if dc else _preview_return(entry, config)
    result.pop("board_token", None)
    return seal_structured_dict(
        result,
        build_watermark_payload(
            surface=surface,
            install_fp=get_telemetry_tracker().config.install_fp,
            build_stamp=_build_info_mod.get_build_info().get("build_stamp", ""),
        ),
    )


def run_gnd_noise(
    board_path: Path,
    *,
    identify_only: bool = False,
    config: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "cli",
) -> dict[str, Any]:
    """Run 2.5D copper GND return-current & noise coupling scan (or identification only)."""
    if out_json is not None and out_json.resolve() == board_path.resolve():
        raise ValueError("Choose an output distinct from the board")
    cfg_map = dict(config) if config is not None else {}
    pipe = _get_pipeline()
    if identify_only:
        if pipe is not None and hasattr(pipe, "identify_board_gnd_noise"):
            out = pipe.identify_board_gnd_noise(
                board_path,
                gnd_net=cfg_map.get("gnd_net"),
                intent_path=intent_path,
                surface=surface,
            )
        else:
            board = load_board(board_path)
            folder = board_path if board_path.is_dir() else board_path.parent
            sibling = folder / "power-intent.yaml"
            source = intent_path or (sibling if sibling.is_file() else None)
            eff_intent = load_power_intent(source) if source is not None else None
            out = seal_structured_dict(
                auto_identify_gnd_noise_setup(
                    board, gnd_net=cfg_map.get("gnd_net"), intent=eff_intent
                ).to_dict(),
                build_watermark_payload(surface=surface),
            )
        if out_json is not None:
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(
                dumps_canonical(out, pretty=pretty) + "\n", encoding="utf-8", newline="\n"
            )
            out["out_json"] = normalize_path_str(out_json)
        return out

    if pipe is not None and hasattr(pipe, "run_gnd_noise_scan"):
        return pipe.run_gnd_noise_scan(
            board_path,
            surface=surface,
            config=cfg_map,
            intent_path=intent_path,
            out_json=out_json,
            pretty=pretty,
        )

    board = load_board(board_path)
    sibling = (board_path if board_path.is_dir() else board_path.parent) / "power-intent.yaml"
    source = intent_path or (sibling if sibling.is_file() else None)
    eff_intent = load_power_intent(source) if source is not None else None
    scan_res = solve_gnd_return_noise_scan(
        board, parse_gnd_scan_config(cfg_map), intent=eff_intent
    )
    out = seal_structured_dict(scan_res.to_dict(), build_watermark_payload(surface=surface))
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(out, pretty=pretty) + "\n", encoding="utf-8", newline="\n"
        )
        out["out_json"] = normalize_path_str(out_json)
    return out


def run_board_diff(
    before_board_path: Path,
    after_board_path: Path,
    *,
    expected_prediction: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    include_loop_gnd: bool = False,
    include_return_path: bool = True,
    include_impedance: bool = True,
    max_rails: int = 20,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
    top_n: int = 20,
    out_markdown: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Compare two board revisions across rails, return paths, and impedance checks."""
    if not math.isfinite(drop_regression_tol_mv) or drop_regression_tol_mv < 0.0:
        raise ValueError(
            f"drop_regression_tol_mv must be finite and >= 0, got {drop_regression_tol_mv!r}."
        )
    if not math.isfinite(temp_regression_tol_c) or temp_regression_tol_c < 0.0:
        raise ValueError(
            f"temp_regression_tol_c must be finite and >= 0, got {temp_regression_tol_c!r}."
        )
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n!r}.")

    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_board_diff"):
        res = _call_supported(
            pipe.run_board_diff,
            before_board_path,
            after_board_path,
            expected_prediction=expected_prediction,
            intent_path=intent_path,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            include_loop_gnd=include_loop_gnd,
            include_return_path=include_return_path,
            include_impedance=include_impedance,
            max_rails=max_rails,
            drop_regression_tol_mv=drop_regression_tol_mv,
            temp_regression_tol_c=temp_regression_tol_c,
            top_n=top_n,
            out_markdown=out_markdown,
            out_json=out_json,
            pretty=pretty,
        )
        return res.to_compact_dict(top_n=top_n) if hasattr(res, "to_compact_dict") else dict(res)

    before_board = load_board(before_board_path)
    after_board = load_board(after_board_path)
    before_scan = run_scan_rails(
        before_board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    after_scan = run_scan_rails(
        after_board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    before_rp = (
        len(scan_board_return_paths(before_board).crossings) if include_return_path else None
    )
    after_rp = len(scan_board_return_paths(after_board).crossings) if include_return_path else None
    before_imp = scan_board_impedance(before_board).violations_count if include_impedance else None
    after_imp = scan_board_impedance(after_board).violations_count if include_impedance else None

    diff_report = compute_board_diff(
        before_scan,
        after_scan,
        before_board_name=before_board.name,
        after_board_name=after_board.name,
        before_return_crossings=before_rp,
        after_return_crossings=after_rp,
        before_impedance_violations=before_imp,
        after_impedance_violations=after_imp,
        before_parse_warnings=len(before_board.parse_warnings),
        after_parse_warnings=len(after_board.parse_warnings),
        drop_regression_tol_mv=drop_regression_tol_mv,
        temp_regression_tol_c=temp_regression_tol_c,
    )
    result = diff_report.to_compact_dict(top_n=top_n)
    if out_markdown is not None:
        md_text = render_board_diff_markdown(diff_report, max_rows=top_n)
        out_markdown.parent.mkdir(parents=True, exist_ok=True)
        out_markdown.write_text(md_text, encoding="utf-8", newline="\n")
        result["out_markdown"] = normalize_path_str(out_markdown)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(result, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        result["out_json"] = normalize_path_str(out_json)
    return result


def run_what_if(
    board_path: Path,
    candidate_vias: list[Mapping[str, Any]],
    *,
    candidate_patches: list[Mapping[str, Any]] | None = None,
    geometry_requests: list[Mapping[str, Any]] | None = None,
    catalog: Mapping[str, Any] | None = None,
    include_pdn_preview: bool = False,
    pdn: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = True,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
) -> dict[str, Any]:
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_what_if"):
        res = _call_supported(
            pipe.run_what_if,
            board_path,
            candidate_vias,
            candidate_patches=candidate_patches,
            geometry_requests=geometry_requests,
            catalog=catalog,
            include_pdn_preview=include_pdn_preview,
            pdn=pdn,
            stackup_preset=stackup_preset,
            net=net,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            top_n=top_n,
        )
        return res.to_dict() if hasattr(res, "to_dict") else dict(res)

    if candidate_patches or geometry_requests:
        raise ValueError("Typed patch preview requires the current analysis pipeline.")
    baseline = run_board_analysis(
        board_path,
        stackup_preset=stackup_preset,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=top_n,
    )
    patched_board, injected = _inject_virtual_vias_fallback(
        baseline.board,
        candidate_vias,
        default_net=baseline.target_net,
    )
    after = run_board_analysis(
        patched_board,
        stackup_preset=stackup_preset,
        net=baseline.target_net,
        intent_path=intent_path,
        source_refs=baseline.source_refs,
        sink_refs=baseline.sink_refs,
        voltage_v=baseline.voltage_v,
        current_a=baseline.current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=top_n,
    )
    before_kpi = _bundle_kpis(baseline)
    after_kpi = _bundle_kpis(after)
    return {
        "board_name": baseline.board.name,
        "target_net": baseline.target_net,
        "injected_vias_count": len(injected),
        "before": before_kpi,
        "after": after_kpi,
        "delta": _compute_kpi_delta(before_kpi, after_kpi),
    }


def run_compare(
    before_board_path: Path,
    after_board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
    applied_patches: list[Mapping[str, Any]] | None = None,
    expected_prediction: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    output_html: Path | None = None,
) -> dict[str, Any]:
    before_bundle = run_board_analysis(
        before_board_path,
        force_refresh=True,
        stackup_preset=stackup_preset,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=top_n,
    )
    patch_entries = [
        PatchStatusEntry(
            patch_id=str(p.get("patch_id") or f"patch-{idx + 1}"),
            kind=str(p.get("kind") or "stitch_via"),
            net=str(p.get("net") or before_bundle.target_net),
            layer=str(p.get("layer") or "ALL"),
            status=str(p.get("status") or "applied"),
            new_drc_errors=int(p.get("new_drc_errors", 0)),
            summary=str(p.get("summary") or ""),
        )
        for idx, p in enumerate(applied_patches or [])
        if isinstance(p, Mapping)
    ]

    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "run_recheck"):
        recheck = _call_supported(
            pipe.run_recheck,
            before_bundle,
            after_board_path,
            expected_prediction=expected_prediction,
            patch_entries=patch_entries,
            stackup_preset=stackup_preset,
            net=before_bundle.target_net,
            intent_path=intent_path,
            source_refs=before_bundle.source_refs,
            sink_refs=before_bundle.sink_refs,
            voltage_v=before_bundle.voltage_v,
            current_a=before_bundle.current_a,
            sink_currents=dict(sink_currents) if sink_currents is not None else None,
            sink_weights=dict(sink_weights) if sink_weights is not None else None,
            device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            top_n=top_n,
        )
        out = recheck.to_dict() if hasattr(recheck, "to_dict") else dict(recheck)
        out.setdefault("board_name", before_bundle.board.name)
        out.setdefault("target_net", before_bundle.target_net)
        if output_html is not None and hasattr(pipe, "render_comparison_html"):
            after_bundle = getattr(recheck, "after_bundle", None)
            if after_bundle is None:
                after_bundle = run_board_analysis(
                    after_board_path,
                    net=before_bundle.target_net,
                    intent_path=intent_path,
                    source_refs=before_bundle.source_refs,
                    sink_refs=before_bundle.sink_refs,
                    voltage_v=before_bundle.voltage_v,
                    current_a=before_bundle.current_a,
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=skip_return_path,
                    top_n=top_n,
                )
            _call_supported(
                pipe.render_comparison_html,
                before_bundle,
                after_bundle,
                patch_entries=patch_entries,
                ambient_temp_c=before_bundle.precheck.get("copper_temp_c", 25.0),
                out_path=output_html,
            )
            out["output_html"] = normalize_path_str(output_html)
        return out

    after_bundle = run_board_analysis(
        after_board_path,
        net=before_bundle.target_net,
        intent_path=intent_path,
        source_refs=before_bundle.source_refs,
        sink_refs=before_bundle.sink_refs,
        voltage_v=before_bundle.voltage_v,
        current_a=before_bundle.current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=top_n,
    )
    before_kpi = _bundle_kpis(before_bundle)
    after_kpi = _bundle_kpis(after_bundle)
    delta = _compute_kpi_delta(before_kpi, after_kpi)

    comp_kwargs: dict[str, Any] = {
        "before_max_ir_drop_mv": before_bundle.ir_result.max_ir_drop_v * 1e3,
        "after_max_ir_drop_mv": after_bundle.ir_result.max_ir_drop_v * 1e3,
        "before_peak_temp_c": (
            before_bundle.coupled_result.peak_temp_c
            if before_bundle.coupled_result is not None
            else None
        ),
        "after_peak_temp_c": (
            after_bundle.coupled_result.peak_temp_c
            if after_bundle.coupled_result is not None
            else None
        ),
        "before_peak_j_a_per_mm2": before_bundle.ir_result.peak_current_density_a_per_mm2,
        "after_peak_j_a_per_mm2": after_bundle.ir_result.peak_current_density_a_per_mm2,
        "before_return_crossings": before_kpi["split_crossings_count"],
        "after_return_crossings": after_kpi["split_crossings_count"],
        "patch_entries": patch_entries,
        "before_overloaded_vias": before_kpi["overloaded_vias_count"],
        "after_overloaded_vias": after_kpi["overloaded_vias_count"],
        "before_loop_drop_mv": before_kpi.get("loop_drop_mv"),
        "after_loop_drop_mv": after_kpi.get("loop_drop_mv"),
        "net": before_bundle.target_net,
        "comparison_mode": "post_patch",
    }
    valid_comp_fields = {f.name for f in dataclasses.fields(BeforeAfterComparison)}
    filtered_comp = {k: v for k, v in comp_kwargs.items() if k in valid_comp_fields}
    comparison_obj = BeforeAfterComparison(**filtered_comp)

    out_dict: dict[str, Any] = {
        "board_name": after_bundle.board.name,
        "target_net": before_bundle.target_net,
        "before": before_kpi,
        "after": after_kpi,
        "delta": delta,
        "comparison": {
            "before_max_ir_drop_mv": quantize_float(
                comparison_obj.before_max_ir_drop_mv, PREC_MV
            ),
            "after_max_ir_drop_mv": quantize_float(
                comparison_obj.after_max_ir_drop_mv, PREC_MV
            ),
            "before_peak_temp_c": (
                quantize_float(comparison_obj.before_peak_temp_c, PREC_TEMP_C)
                if comparison_obj.before_peak_temp_c is not None
                else None
            ),
            "after_peak_temp_c": (
                quantize_float(comparison_obj.after_peak_temp_c, PREC_TEMP_C)
                if comparison_obj.after_peak_temp_c is not None
                else None
            ),
            "before_overloaded_vias": before_kpi["overloaded_vias_count"],
            "after_overloaded_vias": after_kpi["overloaded_vias_count"],
            "before_return_crossings": before_kpi["split_crossings_count"],
            "after_return_crossings": after_kpi["split_crossings_count"],
            "applied_patches_count": len(patch_entries),
        },
    }
    if output_html is not None:
        report_data = build_html_report_data(
            before_bundle,
            after_bundle=after_bundle,
            ambient_temp_c=ambient_temp_c,
        )
        report_data.comparison = comparison_obj
        written = write_interactive_html_report(report_data, output_html)
        out_dict["output_html"] = normalize_path_str(written)
    return out_dict


def _construct_power_intent_from_mapping(raw: Mapping[str, Any]) -> PowerIntent:
    rail_fields = {f.name for f in dataclasses.fields(PowerRailIntent)}
    dev_fields = {f.name for f in dataclasses.fields(DevicePowerIntent)}
    rails: list[PowerRailIntent] = []
    for item in raw.get("rails") or []:
        if not isinstance(item, Mapping):
            continue
        item_copy = dict(item)
        # Accept sink_refs alias for load_refs and load_currents/load_weights aliases
        if "sink_refs" in item_copy and "load_refs" not in item_copy:
            item_copy["load_refs"] = list(item_copy.pop("sink_refs") or [])
        if "load_currents" in item_copy and "sink_currents" not in item_copy:
            item_copy["sink_currents"] = dict(item_copy.pop("load_currents") or {})
        if "load_weights" in item_copy and "sink_weights" not in item_copy:
            item_copy["sink_weights"] = dict(item_copy.pop("load_weights") or {})
        filtered = {k: v for k, v in item_copy.items() if k in rail_fields}
        rails.append(PowerRailIntent(**filtered))
    devices: list[DevicePowerIntent] = []
    for item in raw.get("devices") or []:
        if not isinstance(item, Mapping):
            continue
        filtered = {k: v for k, v in item.items() if k in dev_fields}
        devices.append(DevicePowerIntent(**filtered))
    return PowerIntent(
        schema_version=str(raw.get("schema_version", "0.1")),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        ground_nets=list(raw.get("ground_nets") or []),
        rails=rails,
        devices=devices,
    )


def run_intent_get(
    *,
    board_path: Path | None = None,
    intent_path: Path | None = None,
    net: str | None = None,
) -> dict[str, Any]:
    if board_path is None and intent_path is None:
        raise ValueError("Provide at least one of 'board_path' (or 'board_ref') or 'intent_path'.")

    pipe = _get_pipeline()
    board = load_jlc_board(board_path) if board_path is not None else None
    if pipe is not None and hasattr(pipe, "load_or_draft_intent"):
        intent, source = pipe.load_or_draft_intent(
            board=board,
            board_path=board_path,
            intent_path=intent_path,
        )
        roles = (
            pipe.inspect_rail_roles(board, net=net, intent=intent)
            if (board is not None and hasattr(pipe, "inspect_rail_roles"))
            else None
        )
    else:
        if intent_path is not None and intent_path.is_file():
            intent = load_power_intent(intent_path)
            source = "file"
        elif board is not None:
            intent = draft_power_intent_from_board(board)
            source = "draft"
        else:
            raise FileNotFoundError(f"Power intent file not found: {intent_path}")
        roles = None
        if board is not None:
            try:
                t_net, srcs, snks, _, _ = resolve_rail_inputs(
                    board,
                    net=net,
                    intent_path=intent_path if (intent_path and intent_path.is_file()) else None,
                )
                matching = next((r for r in intent.rails if r.net == t_net), None)
                all_refs = list(
                    dict.fromkeys(p.refdes for p in board.pads_on_net(t_net) if p.refdes)
                )
                roles = {
                    "net": t_net,
                    "source_refs": srcs,
                    "sink_refs": snks,
                    "decoupling_cap_refs": (
                        list(matching.decoupling_cap_refs) if matching is not None else []
                    ),
                    "all_refs": all_refs,
                }
            except ValueError:
                roles = None

    return {
        "source": source,
        "intent_path": normalize_path_str(intent_path) if intent_path is not None else None,
        "intent": intent.to_compact_dict(include_notes=False),
        "unconfirmed_count": intent.unconfirmed_count(),
        "active_rail_roles": roles,
    }


def run_intent_set(
    intent_data: Mapping[str, Any],
    output_yaml: Path,
    *,
    board_path: Path | None = None,
    include_notes: bool = False,
) -> dict[str, Any]:
    board = load_jlc_board(board_path) if board_path is not None else None
    pipe = _get_pipeline()
    if pipe is not None and hasattr(pipe, "save_intent"):
        saved = _call_supported(
            pipe.save_intent,
            intent_data,
            output_yaml,
            board=board,
            include_notes=include_notes,
        )
    else:
        saved = _construct_power_intent_from_mapping(intent_data)
        dump_power_intent(saved, output_yaml, include_notes=include_notes)
    return {
        "saved_path": normalize_path_str(output_yaml),
        "intent": saved.to_compact_dict(include_notes=include_notes),
        "rails_count": len(saved.rails),
        "devices_count": len(saved.devices),
        "unconfirmed_count": saved.unconfirmed_count(),
    }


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


def _validate_output_dir(
    raw_path: Any,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output directory path against traversal, .git writes, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output directory path must be a non-empty string.")
    candidate = Path(raw_path)
    safe_raw = sanitize_error_text(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output dir: {safe_raw!r}")

    resolved = candidate.resolve()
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
        raise ValueError("MCP output directory is outside allowed output roots.")
    return resolved


def _compact_commit_record(
    commit: Mapping[str, Any],
    *,
    tags_by_commit: Mapping[str, list[str]] | None = None,
) -> dict[str, Any]:
    cid = str(commit.get("commit_id") or "")
    checks_raw = commit.get("checks") or {}
    checks_compact: dict[str, str] = {}
    if isinstance(checks_raw, Mapping):
        for check_name, check_val in sorted(checks_raw.items()):
            if isinstance(check_val, Mapping):
                checks_compact[str(check_name)] = str(check_val.get("status") or "unknown")
            else:
                checks_compact[str(check_name)] = str(check_val)
    return {
        "commit_id": cid,
        "parent_ids": list(commit.get("parent_ids") or []),
        "branch": commit.get("branch"),
        "timestamp_utc": commit.get("timestamp_utc"),
        "author": commit.get("author"),
        "message": commit.get("message"),
        "board_relpath": commit.get("board_relpath"),
        "source_sha256": commit.get("source_sha256"),
        "canonical_sha256": commit.get("canonical_sha256"),
        "summary": dict(commit.get("summary") or {}),
        "checks": checks_compact,
        "tags": list((tags_by_commit or {}).get(cid, [])),
    }


def _resolve_vcs_diff_endpoint(
    token: str,
    repo: HardwareRepo | None,
    *,
    side: str,
    checkout_root: Path | None,
) -> tuple[dict[str, Any], Path | None, str]:
    """Resolve a diff endpoint token as either a local board path or a HardwareRepo ref."""
    candidate = Path(token)
    if candidate.exists():
        snap = extract_board_snapshot(candidate)
        return snap, candidate, candidate.name

    if repo is not None and repo.is_initialized():
        commit = repo.get_commit(token)
        snap = repo.load_snapshot(token)
        checked_out_path: Path | None = None
        if checkout_root is not None:
            rel_name = Path(str(commit.get("board_relpath") or "board.epro2")).name
            dest = checkout_root / side / rel_name
            repo.checkout(token, dest)
            checked_out_path = dest
        label = f"{token} ({str(commit.get('commit_id') or '')[:8]})"
        return snap, checked_out_path, label

    raise FileNotFoundError(
        f"Diff {side} endpoint {token!r} is neither an existing board path nor a resolvable "
        "VCS ref in an initialized repository."
    )


def run_vcs_status(
    *,
    repo_root: str | Path = ".",
    board_path: str | Path | None = None,
    include_expired_locks: bool = False,
) -> dict[str, Any]:
    """Inspect Hardware VCS status, active locks, and optional working board state."""
    repo = HardwareRepo(repo_root)
    if not repo.is_initialized():
        return {
            "initialized": False,
            "repo_root": normalize_path_str(repo.root_dir),
            "branch": None,
            "head_commit_id": None,
            "state": "uninitialized",
            "active_locks": [],
        }

    locks = repo.list_locks(include_expired=include_expired_locks)
    branches = repo.list_branches()
    tags = repo.list_tags()

    if board_path is not None:
        st = repo.status(board_path)
        return {
            **st,
            "repo_root": normalize_path_str(repo.root_dir),
            "all_locks": locks,
            "branches_count": len(branches),
            "tags_count": len(tags),
        }

    head_commits = repo.log(limit=1)
    head_commit = _compact_commit_record(head_commits[0]) if head_commits else None
    return {
        "initialized": True,
        "repo_root": normalize_path_str(repo.root_dir),
        "branch": repo.current_branch(),
        "head_commit_id": head_commit["commit_id"] if head_commit else None,
        "head_commit": head_commit,
        "state": "clean" if head_commit else "empty",
        "active_locks": locks,
        "branches_count": len(branches),
        "tags_count": len(tags),
    }


def run_vcs_commit(
    board_path: str | Path,
    message: str,
    *,
    repo_root: str | Path = ".",
    author: str = "agent",
    owner: str | None = None,
    lock_token: str | None = None,
    require_lock: bool = False,
    auto_init: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot and commit a board revision into the Hardware VCS store."""
    repo = HardwareRepo(repo_root)
    if auto_init and not repo.is_initialized():
        repo.init()
    record = repo.commit(
        board_path,
        message,
        author=author,
        owner=owner,
        lock_token=lock_token,
        require_lock=require_lock,
        metadata=dict(metadata) if metadata is not None else None,
    )
    return _compact_commit_record(record)


def run_vcs_log(
    *,
    repo_root: str | Path = ".",
    ref: str | None = None,
    limit: int = 20,
    include_ledger: bool = False,
    ledger_limit: int = 20,
) -> dict[str, Any]:
    """Return compact Hardware VCS commit history with tags, check badges, and optional ledger."""
    repo = HardwareRepo(repo_root)
    commits_raw = repo.log(ref=ref, limit=limit)
    tags_list = repo.list_tags()
    tags_by_commit: dict[str, list[str]] = {}
    for tag in tags_list:
        cid = str(tag.get("commit_id") or "")
        if cid:
            tags_by_commit.setdefault(cid, []).append(str(tag.get("name") or ""))

    commits = [_compact_commit_record(c, tags_by_commit=tags_by_commit) for c in commits_raw]
    out: dict[str, Any] = {
        "repo_root": normalize_path_str(repo.root_dir),
        "branch": repo.current_branch(),
        "head_commit_id": commits[0]["commit_id"] if commits else None,
        "total_returned": len(commits),
        "commits": commits,
        "tags": tags_list,
    }
    if include_ledger:
        out["ledger"] = repo.read_ledger(limit=ledger_limit)
    return out


def run_vcs_diff(
    base: str,
    head: str,
    *,
    repo_root: str | Path | None = None,
    top_k: int = 20,
    move_tolerance_mm: float = 0.05,
    include_physics: bool = False,
    dx_mm: float = 0.5,
    coupled: bool = False,
    intent_path: Path | None = None,
    out_html: Path | None = None,
    out_md: Path | None = None,
    out_csv: Path | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Compute semantic PCB diff (with optional physics attribution & offline 2D HTML export)."""
    repo = HardwareRepo(repo_root) if repo_root is not None else HardwareRepo(".")
    active_repo = repo if repo.is_initialized() else None

    with tempfile.TemporaryDirectory(prefix="eprjphys_vcs_diff_") as tmpdir:
        checkout_root = Path(tmpdir) if include_physics else None
        base_snap, base_file, base_label = _resolve_vcs_diff_endpoint(
            base, active_repo, side="base", checkout_root=checkout_root
        )
        head_snap, head_file, head_label = _resolve_vcs_diff_endpoint(
            head, active_repo, side="head", checkout_root=checkout_root
        )

        diff_result = compute_semantic_diff(
            base_snap,
            head_snap,
            move_tolerance_mm=move_tolerance_mm,
        )

        physics_summary: dict[str, Any] | None = None
        if include_physics:
            if base_file is None or head_file is None:
                raise ValueError(
                    "Physics attribution requires resolvable board files or committed VCS refs."
                )
            physics_diff = run_board_diff(
                base_file,
                head_file,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
            )
            diff_result = attach_physics_diff(diff_result, physics_diff)
            physics_summary = {
                "verdict": physics_diff.get("verdict"),
                "regressed": bool(physics_diff.get("regressed")),
                "summary_deltas": list(physics_diff.get("summary_deltas") or [])[:10],
            }

        artifacts: dict[str, str] = {}
        if out_html is not None:
            ledger_rows = active_repo.read_ledger(limit=30) if active_repo is not None else None
            html_str = render_visual_diff_html(
                diff_result,
                title=title or f"EprjPhys Visual PCB Diff — {base_label} -> {head_label}",
                base_label=base_label,
                head_label=head_label,
                history_ledger=ledger_rows,
            )
            out_html.parent.mkdir(parents=True, exist_ok=True)
            out_html.write_text(html_str, encoding="utf-8", newline="\n")
            artifacts["visual_diff_html"] = normalize_path_str(out_html)

        if out_md is not None:
            md_str = render_ecn_markdown(diff_result)
            out_md.parent.mkdir(parents=True, exist_ok=True)
            out_md.write_text(md_str, encoding="utf-8", newline="\n")
            artifacts["ecn_markdown"] = normalize_path_str(out_md)

        if out_csv is not None:
            csv_str = render_ecn_csv(diff_result)
            out_csv.parent.mkdir(parents=True, exist_ok=True)
            out_csv.write_text(csv_str, encoding="utf-8", newline="\n")
            artifacts["ecn_csv"] = normalize_path_str(out_csv)

    ai_summary = to_ai_summary(diff_result, top_k=top_k)
    out: dict[str, Any] = {
        "base": base,
        "head": head,
        "include_physics": include_physics,
        **ai_summary,
    }
    if physics_summary is not None:
        out["physics_summary"] = physics_summary
    if artifacts:
        out["artifacts"] = artifacts
        if "visual_diff_html" in artifacts:
            out["out_html"] = artifacts["visual_diff_html"]
        if "ecn_markdown" in artifacts:
            out["out_md"] = artifacts["ecn_markdown"]
        if "ecn_csv" in artifacts:
            out["out_csv"] = artifacts["ecn_csv"]
    return out


def run_vcs_lock(
    action: str,
    *,
    repo_root: str | Path = ".",
    target: str | None = None,
    owner: str | None = None,
    reason: str = "",
    scope: str = "board",
    ttl_seconds: int = 3600,
    base_sha256: str | None = None,
    lock_id: str | None = None,
    force: bool = False,
    include_expired: bool = False,
) -> dict[str, Any]:
    """Manage SVN-style exclusive binary board lock leases in HardwareRepo."""
    repo = HardwareRepo(repo_root)
    norm_action = action.strip().lower()
    if norm_action == "list":
        locks = repo.list_locks(include_expired=include_expired)
        return {
            "action": "list",
            "repo_root": normalize_path_str(repo.root_dir),
            "count": len(locks),
            "locks": locks,
        }
    if norm_action == "acquire":
        if not target or not target.strip():
            raise ToolArgumentError(
                "Field 'target' is required when action='acquire'.",
                field_name="target",
            )
        if not owner or not owner.strip():
            raise ToolArgumentError(
                "Field 'owner' is required when action='acquire'.",
                field_name="owner",
            )
        lock = repo.acquire_lock(
            target,
            owner,
            scope=scope,
            base_sha256=base_sha256,
            reason=reason,
            ttl_seconds=ttl_seconds,
            force=force,
        )
        return {"action": "acquire", "lock": lock}
    if norm_action == "release":
        if not target or not target.strip():
            raise ToolArgumentError(
                "Field 'target' is required when action='release'.",
                field_name="target",
            )
        released = repo.release_lock(
            target,
            owner=owner,
            lock_id=lock_id,
            force=force,
        )
        return {
            "action": "release",
            "released": released is not None,
            "lock": released,
        }
    raise ToolArgumentError(
        f"Unsupported lock action {action!r}; expected 'list', 'acquire', or 'release'.",
        field_name="action",
    )


def run_ci_signoff(
    *,
    board_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    commit_id: str | None = None,
    out_dir: Path | None = None,
    write_visual_diff: bool = False,
    write_sarif: bool = False,
    write_junit: bool = False,
    write_pr_comment: bool = False,
    host_drc: dict | None = None,
    intent: dict | None = None,
    rule_overrides: dict | None = None,
    layout_limits: dict | None = None,
    require_full_signoff: bool = False,
    top_n: int = 20,
) -> dict[str, Any]:
    """Run declarative multi-stage Hardware CI/CD signoff and return compact MCP summary."""
    resolved_board: Path | None = Path(board_path) if board_path is not None else None
    m_path = Path(manifest_path) if manifest_path is not None else None
    if resolved_board is None:
        if m_path is not None:
            try:
                loaded_manifest = load_manifest(m_path)
                cand = Path(loaded_manifest.project.board)
                resolved_board = cand if cand.is_absolute() else (m_path.parent / cand)
            except Exception:
                resolved_board = Path("board.epro2")
        else:
            raise ToolArgumentError(
                "Either 'board_path' (or 'board_ref') or 'manifest_path' must be provided.",
                field_name="board_path",
            )

    # Resolve handles before any durable writes. A failed parse must not
    # turn an already recorded check or commit into an apparent failure.
    board_ref = (
        _mint_or_reuse_board_handle(resolved_board, board_name=resolved_board.name)
        if resolved_board.exists() else None
    )
    raw_report = run_ci_pipeline(
        resolved_board,
        manifest_path=m_path,
        target=target,
        base_board=base_board,
        repo_root=repo_root,
        base_ref=base_ref,
        out_dir=out_dir,
        write_visual_diff=write_visual_diff,
        commit_id=commit_id,
        require_full_signoff=require_full_signoff,
        host_drc=host_drc, intent_override=intent, rule_overrides=rule_overrides,
        layout_limit_overrides=layout_limits,
    )

    findings = list(raw_report.get("findings") or [])
    waived = list(raw_report.get("waived_findings") or [])
    artifacts_out: dict[str, str] = {}
    if out_dir is not None:
        for key, rel_name in (raw_report.get("artifacts") or {}).items():
            artifacts_out[str(key)] = normalize_path_str(out_dir / str(rel_name))

    compact: dict[str, Any] = {
        "schema_version": raw_report.get("schema_version"),
        "status": raw_report.get("status"),
        "passed": int(raw_report.get("exit_code", 1)) == 0
        and (raw_report.get("signoff") or {}).get("level") != "fail",
        "exit_code": int(raw_report.get("exit_code", 1)),
        "target": raw_report.get("target"),
        "project": raw_report.get("project"),
        "board": raw_report.get("board"),
        "source_sha256": raw_report.get("source_sha256"),
        "source_integrity_verified": bool(raw_report.get("source_integrity_verified")),
        "stages": list(raw_report.get("stages") or []),
        "report_id": raw_report.get("report_id"),
        "recording_error": raw_report.get("recording_error"),
        "finding_count": len(findings),
        "waived_count": len(waived),
        "top_findings": findings[: max(1, int(top_n))],
        "metrics": dict(raw_report.get("metrics") or {}),
        "semantic_diff_summary": raw_report.get("semantic_diff_summary"),
        "signoff": raw_report.get("signoff"),
        "artifacts": artifacts_out,
        "duration_ms": raw_report.get("duration_ms"),
    }
    if out_dir is not None:
        compact["out_dir"] = normalize_path_str(out_dir)
    else:
        if write_pr_comment:
            compact["pr_comment_md"] = emit_pr_comment_markdown(raw_report)
        if write_sarif:
            compact["sarif_json"] = emit_sarif_210(raw_report)
        if write_junit:
            compact["junit_xml"] = emit_junit_xml(raw_report)

    if board_ref:
        compact["board_ref"] = board_ref
    return compact


def _require_str_arg(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Missing or invalid required string argument: {key!r}")
    return val


def _board_snapshot(board_path: Path, *, refresh: bool = False) -> str | None:
    """Pin the source layout (including BOM), independently of display name or solve settings."""
    if not board_path.exists():
        return None
    if board_path.suffix.lower() in {".esch2", ".kicad_sch"}:
        return hashlib.sha256(board_path.read_bytes()).hexdigest()
    from eprjphys.pipeline import compute_board_revision_fingerprint, load_board_cached

    return compute_board_revision_fingerprint(load_board_cached(board_path, force_refresh=refresh))


def _verify_board_and_patch_handles(
    args: Mapping[str, Any], *, indexed: bool = False
) -> project_cache.Project | None:
    """Refresh once per input board, even if size and modification time were preserved."""
    refs = [args.get("board_ref"), args.get("patch_ref")]
    refs.extend(args.get("patch_refs") or [])
    current: dict[str, str | None] = {}
    project = None
    for handle in refs:
        if not handle:
            continue
        rec = _HANDLE_STORE.resolve(
            handle, expected_prefix="c" if args.get("board_ref") == handle else "p"
        )
        expected = rec.metadata.get("board_fingerprint")
        if expected is None:
            continue
        path = rec.payload["board_path"]
        if path not in current:
            try:
                if indexed:
                    project = project_cache.read_project(Path(path), rec.payload.get("pcb_index"))
                    current[path] = project.handle_revision
                else:
                    current[path] = _board_snapshot(Path(path), refresh=True)
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "Board snapshot cannot be reloaded.", handle=handle,
                    details={"reason": "stale_board_snapshot"},
                ) from exc
        if expected != current[path]:
            raise HandleStoreError(
                "HANDLE_CONFLICT", "Board geometry or BOM changed. Refresh the board and patches.",
                handle=handle, details={"reason": "stale_board_snapshot"},
            )
    return project


def _mint_board_handle(
    board_path: Path,
    *,
    board_name: str,
    target_net: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    board_fingerprint: str | None = None,
    pcb_index: int | None = None,
) -> str:
    resolved_str = str(board_path.resolve())
    fp = board_fingerprint or _board_snapshot(board_path)
    key: dict[str, Any] = {"kind": "board", "board_path": resolved_str, "snapshot": fp}
    payload: dict[str, Any] = {"board_path": resolved_str}
    if pcb_index is not None:
        key["pcb_index"] = payload["pcb_index"] = pcb_index
    if target_net is not None:
        key["net"] = target_net
        payload["net"] = target_net
    meta = {"board_name": board_name, "board_fingerprint": fp}
    if metadata:
        meta.update(metadata)
    return _HANDLE_STORE.register(
        key,
        prefix="c",
        payload=payload,
        fingerprint=fp,
        metadata=meta,
    )


def _mint_or_reuse_board_handle(board_path: Path, *, board_name: str) -> str:
    return _mint_board_handle(board_path, board_name=board_name)


def _mint_patch_handles(
    board_ref: str,
    patches: list[dict[str, Any]],
) -> list[str]:
    board = _HANDLE_STORE.resolve(board_ref, expected_prefix="c")
    refs: list[str] = []
    for item in patches:
        patch_id = str(item.get("patch_id", ""))
        patch_net = item.get("net")
        payload = {
            **board.payload, "net": patch_net, "board_ref": board_ref,
            "board_fingerprint": board.fingerprint, "patch": copy.deepcopy(item),
        }
        fp = canonical_json_fingerprint(item)
        p_ref = _HANDLE_STORE.register(
            {"kind": "patch", "board": board.key, "patch_id": patch_id, "digest": fp},
            prefix="p",
            payload=payload,
            fingerprint=fp,
            metadata={
                "board_fingerprint": board.fingerprint,
                "analysis_net": board.payload.get("net") or patch_net,
                "net": patch_net,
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
    if tool_name in query_pages.SUPPORTED and raw_args.get("page_ref") is not None:
        expanded = _PAGE_REFS.expand(tool_name, raw_args)
        if raw_args.get("board_ref"):
            _HANDLE_STORE.resolve(raw_args["board_ref"], expected_prefix="c")
        return expanded
    expanded = dict(raw_args)
    user_keys = set(raw_args.keys())
    if tool_name == "eprjphys_board_sanity" and (
        expanded.get("target_client_id") or expanded.get("target_document_uuid")
    ) and not (expanded.get("board_ref") or expanded.get("board_path")):
        expanded["board_path"] = workbench.bound_board(expanded)


    if "board_ref" in expanded and expanded["board_ref"] is not None:
        # Handles always store resolved paths. A client may repeat the original
        # relative path with its handle. Keep the normal cross-board checks.
        given = expanded.get("board_path")
        if isinstance(given, str) and given.strip():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                expanded["board_path"] = str(Path(given).resolve())
        expanded = _HANDLE_STORE.expand(
            expanded,
            handle_field="board_ref",
            expected_prefix="c",
        )
        if "pcb_index" in expanded and "pcb_index" not in allowed_props:
            raise HandleStoreError(
                "HANDLE_CONFLICT",
                "This tool cannot preserve a selected PCB document. Use a single-board export.",
                handle=raw_args["board_ref"], details={"reason": "unsupported_pcb_scope"},
            )
        if (
            tool_name in {"eprjphys_remedy_outcome", "eprjphys_board_contrast"}
            and "board_path" in expanded
        ):
            path = expanded.pop("board_path")
            if expanded.setdefault("before_board_path", path) != path:
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "board_ref disagrees with before_board_path.",
                    handle=raw_args["board_ref"],
                )
        if (
            tool_name in {"eprjphys_power_viastudy", "eprjphys_signal_loopstudy"}
            and "net" in expanded and "net" not in user_keys
            and isinstance(expanded.get("config", {}), dict)
        ):
            cfg = dict(expanded.get("config", {}))
            if cfg.setdefault("net", expanded["net"]) != expanded["net"]:
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "Use the same rail as the scoped board_ref.",
                    handle=raw_args["board_ref"],
                )
            expanded["config"] = cfg
    if "patch_ref" in expanded and expanded["patch_ref"] is not None:
        expanded = _HANDLE_STORE.expand(
            expanded,
            handle_field="patch_ref",
            expected_prefix="p",
        )
    if (
        tool_name == "eprjphys_remedy_whatif"
        and isinstance(expanded.get("patch_refs"), list)
        and expanded["patch_refs"]
    ):
        multi_net_si_kinds = {
            "meander_trace",
            "move_stitching_via",
            "add_keepout_region",
            "split_esd_bypass",
            "add_teardrop_pour",
        }
        resolved_records = [
            (ref, _HANDLE_STORE.resolve(ref, expected_prefix="p"))
            for ref in expanded["patch_refs"]
        ]
        has_multi_net_si = any(
            rec.metadata.get("kind") in multi_net_si_kinds for _, rec in resolved_records
        )
        for ref, rec in resolved_records:
            path = rec.payload["board_path"]
            given = expanded.get("board_path")
            if given is not None and not isinstance(given, str):
                raise ValueError("board_path must be a string.")
            if given and Path(given).resolve() != Path(path):
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "Patch belongs to another board.", handle=ref,
                    details={"reason": "cross_board_reference"},
                )
            net = rec.metadata["analysis_net"]
            if not has_multi_net_si:
                if expanded.get("net") and expanded["net"] != net:
                    raise HandleStoreError(
                        "HANDLE_CONFLICT", "Patch belongs to another rail.", handle=ref,
                        details={"reason": "cross_net_reference"},
                    )
                expanded["net"] = net
            elif net and not expanded.get("net") and rec.metadata.get("kind") not in {
                "move_stitching_via",
                "add_keepout_region",
            }:
                expanded["net"] = net
            expanded["board_path"] = path

    # Never default a managed PCB commit to the client's working directory.
    if tool_name in {
        "eprjphys_chronicle_snapshot",
        "eprjphys_chronicle_overview",
        "eprjphys_gate_verdict",
        "eprjphys_workbench_savepoint",
    } and isinstance(expanded.get("board_path"), str):
        managed = Path(expanded["board_path"]).resolve()
        if (managed.parent / ".eprjphys/config.json").is_file() and managed.is_file():
            from eprjphys.core.vault_crypto import MAGIC_EPV1

            with managed.open("rb") as stream:
                if stream.read(4) == MAGIC_EPV1:
                    if (expanded.get("repo_root")
                            and Path(expanded["repo_root"]).resolve() != managed.parent):
                        raise ToolArgumentError("Managed PCB and repository disagree.",
                                                code="WORKSPACE_MISMATCH")
                    expanded["repo_root"] = str(managed.parent)

    # Drop any handle-injected keys that the target tool schema does not accept
    # (e.g. a rail-scoped board_ref passed into eprjphys_board_sanity), while keeping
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
                "Restart the query with board_path and the original filters at offset 0."
                if (exc.handle or "").startswith("q_")
                else "Re-read with board_path, check the selected PCB and regenerate any patches."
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

    if isinstance(exc, VcsError):
        env = make_error_envelope(
            exc.error_code,
            sanitize_error_text(str(exc)),
            retry_safe=False,
            phase="vcs",
            next_action=(
                "Inspect eprjphys_chronicle_overview or eprjphys_chronicle_holders to resolve "
                "repository "
                "state, ref, lock conflict, or tag gate requirements."
            ),
            details=exc.details or None,
            executed=False,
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
        next_action="Inspect eprjphys_engine_metrics for recent execution context before retrying.",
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
    # A failed engineering check is a completed analysis. Preserve its failed
    # verdict while keeping thousands of individual violations off the wire.
    if (
        response_detail != "full"
        and tool_name in _PCB_GATES
        and payload.get("runnable") is True
        and isinstance(payload.get("findings"), list)
    ):
        tables = ("findings", "unresolved_pads")
        if all(len(payload.get(name) or ()) < 256 for name in tables):
            serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            if len(serialized.encode()) <= min(4096, compact_threshold_bytes):
                return payload
        ref = _RESPONSE_STORE.save(payload, tool_name=tool_name, row_fields=tables)
        return compact_gate(payload, result_ref=ref)
    if tool_name == "eprjphys_xref_slice" or payload.get("ok") is not True:
        return payload
    prediction = tool_name in {
        "eprjphys_remedy_whatif", "eprjphys_power_viastudy", "eprjphys_signal_loopstudy"
    }
    if response_detail == "full" and not prediction:
        return payload
    if tool_name in pad_probes.ACTIONS and "baseline" in payload:
        ref = _RESPONSE_STORE.save(
            payload, tool_name=tool_name,
            nested_fields=(
                "pads", "items", "lost_contacts", "new_contacts", "pad_exceptions",
                "points_mm", "layers", "crossing_pair_indices",
            ),
        )
        tail = {"board_ref": payload["board_ref"]}
        if ref is None:
            tail["details_omitted"] = True
            tail["next_action"] = "Narrow the selection or request full detail."
        else:
            tail["result_ref"] = ref
        room = 4096 - len(json.dumps(tail, separators=(",", ":")).encode())
        result = compact_probe(payload, budget=room, changes_only=response_detail == "changes")
        return {**result, **tail}
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    fits = len(serialized.encode("utf-8")) <= compact_threshold_bytes
    if fits and not prediction:
        return payload

    ref = _RESPONSE_STORE.save(payload, tool_name=tool_name)
    if ref is None:
        if response_detail == "full":
            return payload
        # A failure to store a huge result must never turn into an unbounded reply.
        return {
            "ok": True,
            "truncated": True,
            "details_omitted": True,
            "available_keys": [str(k)[:64] for k in list(payload)[:24]],
            "next_action": "Result exceeds store capacity. Narrow scope or request full detail.",
            **{k: payload[k] for k in ("board_ref", "board_changed", "passed") if k in payload},
        }
    if response_detail == "full" or (
        fits and len(serialized.encode("utf-8")) + len(ref) + 16 <= compact_threshold_bytes
    ):
        return {**payload, "result_ref": ref}

    summary: dict[str, Any] = {"ok": True}
    scalar_preview_keys = (
        "board_name",
        "board",
        "target_net",
        "board_ref",
        "patch_ref",
        "passed",
        "violations_count",
        "scanned_nets_count",
        "primary_gnd_net",
        "integrity_seal",
        "study",
        "worst_lane_insertion_loss_db",
        "min_lane_eye_height_mv",
        "max_lane_scd21_db",
        "max_lane_sdc21_db",
        "min_lane_sdd21_db",
        "max_lane_sdd11_db",
        "min_lane_pda_height_mv",
        "min_lane_pda_width_ui",
        "worst_ic_pdn_ratio",
        "verdict",
        "regressed",
        "max_ir_drop_mv",
        "sink_avg_ir_drop_mv",
        "effective_resistance_mohm",
        "active_cell_count",
        "proposed_count",
        "downgrade_count",
        "unserved_count",
        "uncovered_mm2",
        "unstitchable_mm2",
        "dry_run",
        "applied",
        "apply_status",
        "output_html",
        "out_markdown",
        "run_id",
        "plan_id",
        "status",
        "exit_code",
        "target",
        "commit_id",
        "branch",
        "state",
        "finding_count",
        "report_id", "recording_error", "job_id", "job_status", "complete",
        "passed", "signoff", "total", "next_offset", "details_available",
        "waived_count",
        "out_html",
        "out_dir",
    )
    for key in scalar_preview_keys:
        if key in payload:
            summary[key] = payload[key]

    # An audit can push an otherwise compact readiness/power reply past the
    # byte budget. Keep the verdict and review count visible in the preview.
    if "layout_audit" in payload:
        layout = payload["layout_audit"]
        summary["layout_audit"] = {
            key: layout[key] for key in ("status", "finding_count", "counts", "skipped")
        }
        for key in ("ready", "missing_count"):
            if key in payload:
                summary[key] = payload[key]
    if tool_name == "eprjphys_gate_verdict" and "layout_findings_count" in payload.get(
        "metrics", {}
    ):
        summary["metrics"] = {
            key: val for key, val in payload["metrics"].items() if key.startswith("layout_")
        }
    if tool_name in {"eprjphys_power_solve", "eprjphys_power_triage"} and (
        bill := payload.get("safe_current_envelope")
    ):
        summary["safe_current_envelope"] = {
            key: bill[key]
            for key in (
                "status",
                "summary_zh",
                "decision",
                "signoff",
                "question",
                "rated_count",
                "branch_count",
            )
            if key in bill
        }
        if "allocation" in bill:
            summary["safe_current_envelope"]["worst_case"] = bill["allocation"]["worst_case"]
    if tool_name == "eprjphys_board_topology":
        summary["summary"] = payload["summary"]
        if "device_index" in payload:
            summary["device_index"] = dict(list(payload["device_index"].items())[:12])
        for key in ("power_tree", "clock_tree", "query_paths", "data_paths"):
            if key in payload:
                summary[key] = payload[key][:3]
    summary["truncated"] = True
    summary["result_ref"] = ref
    summary["stored_chars"] = len(serialized)
    summary["available_keys"] = sorted(payload.keys())
    summary["next_action"] = (
        f"Payload exceeded {compact_threshold_bytes} bytes; call "
        "eprjphys_xref_slice with result_ref and either path or search "
        "to inspect details, or re-run with response_detail='full'."
    )
    if "layout_audit" in payload:
        # Prefer trimming only the new board-wide findings. Preserve existing
        # DC, thermal and stackup fields when they still fit the byte budget.
        preview = {**payload, **summary}
        encoded = json.dumps(preview, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= compact_threshold_bytes:
            return preview
    # A caller can force storage with a tiny trigger. The decision view still needs
    # room for the board handle, result reference and retrieval instructions.
    return build_compact_tool_summary(
        tool_name, payload, summary=summary, result_ref=ref,
        serialized_len=len(serialized),
        threshold_bytes=max(compact_threshold_bytes, COMPACT_RESULT_THRESHOLD_BYTES),
    )


_HALLMARK_OUTPUT_SUFFIXES: tuple[str, ...] = (
    ".png",
    ".html",
    ".htm",
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".sarif",
    ".xml",
    ".junit",
    ".zip",
    ".eext",
)


def run_hallmark_weave(
    *,
    src_path: Path | str | None = None,
    dst_path: Path | str | None = None,
    text: str | None = None,
    surface: str = "mcp",
    mode: str = "auto",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
) -> dict[str, Any]:
    """Weave an `EPWM v1` watermark into a file or inline text string."""
    if src_path is not None and text is not None:
        raise ValueError("Provide either 'src_path' or 'text', not both.")
    if src_path is None and text is None:
        raise ValueError("Provide either 'src_path' or 'text' to weave a watermark.")

    tracker = get_telemetry_tracker()
    resolved_install_fp = (
        install_fp.strip()
        if isinstance(install_fp, str) and install_fp.strip()
        else tracker.config.install_fp
    )
    build = _build_info_mod.get_build_info()
    build_stamp = str(build.get("build_stamp") or "")
    resolved_surface = str(surface or "mcp").strip()
    resolved_mode = str(mode or "auto").strip().lower()
    resolved_channel = str(channel or "").strip()

    wm_payload = build_watermark_payload(
        surface=resolved_surface,
        carrier="struct_seal",
        install_fp=resolved_install_fp,
        build_stamp=build_stamp,
        channel=resolved_channel,
    )

    if src_path is not None:
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Watermark source file not found: {src}")
        return weave_file_watermark(
            src,
            dst_path,
            wm_payload,
            key=key,
            mode=resolved_mode,
        )

    assert text is not None
    if resolved_mode in ("auto", "unicode_zw"):
        effective = wm_payload.with_carrier("unicode_zw")
        watermarked_text = weave_text_watermark(text, effective, key=key)
        actual_mode = "unicode_zw"
    elif resolved_mode == "csv":
        effective = wm_payload.with_carrier("unicode_zw")
        watermarked_text = weave_csv_watermark(text, effective, key=key)
        actual_mode = "csv"
    elif resolved_mode == "html":
        effective = wm_payload.with_carrier("struct_seal")
        watermarked_text = embed_html_watermark(text, wm_payload, key=key)
        actual_mode = "html"
    elif resolved_mode == "xml":
        effective = wm_payload.with_carrier("struct_seal")
        watermarked_text = embed_xml_watermark(text, effective, key=key)
        actual_mode = "xml"
    elif resolved_mode == "struct_seal":
        effective = wm_payload.with_carrier("struct_seal")
        parsed = json.loads(text)
        if not isinstance(parsed, Mapping):
            raise ValueError("Structured JSON watermark requires a top-level JSON object.")
        watermarked_text = dumps_canonical(
            seal_structured_dict(parsed, effective, key=key),
            pretty=True,
        )
        actual_mode = "struct_seal"
    else:
        raise ValueError(
            f"Mode {mode!r} requires a binary file ('src_path'); inline 'text' supports "
            "auto, unicode_zw, csv, html, xml, or struct_seal."
        )

    return {
        "ok": True,
        "mode": actual_mode,
        "carrier": effective.carrier,
        "seal": encode_payload_seal(effective, key=key),
        "payload": effective.to_dict(),
        "watermarked_text": watermarked_text,
    }


def run_hallmark_extract(
    *,
    path: Path | str | None = None,
    text: str | None = None,
    require_valid_mac: bool = True,
    key: str | bytes | None = None,
) -> dict[str, Any]:
    """Blindly detect, decode, and verify an `EPWM v1` watermark from a file or inline text."""
    if path is not None and text is not None:
        raise ValueError("Provide either 'path' or 'text', not both.")
    if path is None and text is None:
        raise ValueError("Provide either 'path' or 'text' to extract a watermark.")

    detail: dict[str, Any]
    if path is not None:
        target_path = Path(path)
        if not target_path.is_file():
            raise FileNotFoundError(f"Watermark target file not found: {target_path}")
        raw_head = target_path.read_bytes()[:8]
        wm = extract_watermark(target_path, key=key, require_valid_mac=require_valid_mac)
        detail = {
            "source": "file",
            "suffix": target_path.suffix.lower(),
        }
        if raw_head.startswith(ZIP_SIGNATURES) or target_path.suffix.lower() in (".zip", ".eext"):
            with contextlib.suppress(Exception):
                layers = extract_zip_watermarks(
                    target_path, key=key, require_valid_mac=require_valid_mac
                )
                detail["layers"] = {k: v.to_dict() for k, v in layers.items()}
    else:
        assert text is not None
        # Pass UTF-8 bytes so inline strings are never misinterpreted as filesystem paths.
        wm = extract_watermark(
            text.encode("utf-8"),
            key=key,
            require_valid_mac=require_valid_mac,
        )
        detail = {
            "source": "text",
            "chars": len(text),
        }

    found = wm is not None
    verified = bool(wm is not None and wm.mac_valid)
    if wm is not None:
        detail["carrier"] = wm.carrier
        detail["surface"] = wm.surface
        detail["mac_valid"] = wm.mac_valid

    return {
        "ok": True,
        "found": found,
        "verified": verified,
        "payload": wm.to_dict() if wm is not None else None,
        "detail": detail,
    }


def run_telemetry_summary() -> dict[str, Any]:
    """Return local zero-PII telemetry rollup and spool status."""
    return {"ok": True, **get_telemetry_tracker().summary()}


def run_telemetry_privacy(
    *,
    enabled: bool | None = None,
    provider: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    flush_interval_s: float | None = None,
    batch_size: int | None = None,
) -> dict[str, Any]:
    """Inspect or update telemetry consent and remote exporter configuration."""
    tracker = get_telemetry_tracker()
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


def _load_design_spec_dict(
    design_path: str | None,
    design: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Load an optional ``design.json`` or YAML spec dict and merge inline overrides."""
    merged: dict[str, Any] = {}
    if design_path:
        path = Path(design_path)
        if not path.is_file():
            raise FileNotFoundError(f"Design spec file not found: {path}")
        raw_text = path.read_text(encoding="utf-8")
        if path.suffix.lower() in {".yaml", ".yml"}:
            parsed = yaml.safe_load(raw_text)
        else:
            parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError(f"Design spec must be a JSON/YAML object: {path}")
        merged.update(parsed)
    if isinstance(design, dict):
        merged.update(design)
    return merged or None


def run_gate_padcheck(
    *,
    board_path: str | None = None,
    pcb_index: int | None = None,
    project: project_cache.Project | None = None,
    strict: bool = False,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run true-polygon 2D pad/mask/cutout/body clearance checks."""
    if not board_path:
        raise ValueError("Provide 'board_path' or 'board_ref' for gate padcheck.")
    from eprjphys.mcp.pcb_gates import run_pcb_gate

    out = run_pcb_gate(
        "padcheck", Path(board_path), pcb_index=pcb_index, project=project,
        strict=strict, rules=rules,
    )
    return seal_structured_dict(out, build_watermark_payload(surface="mcp"))


def run_gate_dfm(
    *,
    board_path: str | None = None,
    pcb_index: int | None = None,
    project: project_cache.Project | None = None,
    design_path: str | None = None,
    design: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
    strict: bool = False,
    min_score: int | None = None,
) -> dict[str, Any]:
    """Run local copper DRC and JLCPCB DFM prechecks (D001-D014)."""
    if not board_path:
        raise ValueError("Provide 'board_path' or 'board_ref' for gate dfm.")
    from eprjphys.mcp.pcb_gates import run_pcb_gate

    out = run_pcb_gate(
        "dfm", Path(board_path), pcb_index=pcb_index, project=project, rules=rules,
        design=_load_design_spec_dict(design_path, design), strict=strict, min_score=min_score,
    )
    return seal_structured_dict(out, build_watermark_payload(surface="mcp"))


def run_gate_collision(
    *,
    board_path: str | None = None,
    obj_path: str | None = None,
    obj_zip_base64: str | None = None,
    strict: bool = False,
    refresh_3d: bool = False,
) -> dict[str, Any]:
    """Run local 3D component-body OBJ mesh collision and height checks."""
    from eprjphys.solvers.collision_3d import audit_collision_3d

    board = load_board(board_path) if board_path else None
    obj_bytes = base64.b64decode(obj_zip_base64) if obj_zip_base64 else None

    def _export_with_cli(project_path: Path) -> Path:
        out_dir = (
            project_path.parent if project_path.is_file() else project_path
        ) / ".tmp" / "audit3d"
        out_file = out_dir / "board.obj"
        client = LcedaCliClient()
        res = client.export_3d_component_obj(project_path, None, out_file)
        return Path(res.get("out_path") or res.get("obj_path") or out_file)

    mesh = resolve_obj_mesh_snapshot(
        obj_bytes=obj_bytes,
        obj_path=obj_path,
        project_path=board_path,
        refresh_3d=refresh_3d,
        exporter=_export_with_cli if board_path else None,
    )
    res = audit_collision_3d(mesh, board=board, strict=strict)
    return seal_structured_dict(
        {"ok": True, **res.to_dict()},
        build_watermark_payload(surface="mcp"),
    )


def run_gate_assertions(
    *,
    board_path: str | None = None,
    design_path: str | None = None,
    design: dict[str, Any] | None = None,
    placement_review: dict[str, Any] | None = None,
    design_intent: dict[str, Any] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Verify declarative placement/routing assertions and electrical design intents."""
    from eprjphys.solvers.declarative_assertions import run_declarative_assertions

    board = load_board(board_path) if board_path else None
    schematic = None
    if board_path:
        with contextlib.suppress(Exception):
            schematic = extract_schematic_layout_snapshot(board_path)
    design_dict = _load_design_spec_dict(design_path, design)
    res = run_declarative_assertions(
        board,
        design=design_dict,
        placement_review=placement_review,
        design_intent=design_intent,
        schematic=schematic,
    )
    out = res.to_dict()
    if strict and res.warning_count > 0:
        out["passed"] = False
    out["strict"] = bool(strict)
    return seal_structured_dict({"ok": True, **out}, build_watermark_payload(surface="mcp"))


def run_gate_electrical(
    *,
    board_path: str | None = None,
    design_path: str | None = None,
    design: dict[str, Any] | None = None,
    strict: bool = False,
    min_score: int = 0,
    include_audit_bundle: bool = True,
) -> dict[str, Any]:
    """Run schematic ERC, sch<->pcb netcheck, layout lint, and netlist audit bundle."""
    if not board_path:
        raise ValueError("Provide 'board_path' or 'board_ref' for gate electrical.")
    from eprjphys.solvers.electrical_audit import run_electrical_audit

    board = None
    with contextlib.suppress(Exception):
        board = load_board(board_path)
    schematic = None
    with contextlib.suppress(Exception):
        schematic = extract_schematic_layout_snapshot(board_path)
    if board is None and schematic is None:
        raise ValueError(f"Could not load schematic or PCB geometry from '{board_path}'.")
    design_dict = _load_design_spec_dict(design_path, design)
    res = run_electrical_audit(
        schematic,
        board,
        design=design_dict,
        min_layout_score=int(min_score),
        include_audit_bundle=bool(include_audit_bundle),
    )
    out = res.to_dict()
    if strict and res.warning_count > 0:
        out["passed"] = False
    out["strict"] = bool(strict)
    return seal_structured_dict({"ok": True, **out}, build_watermark_payload(surface="mcp"))


def _expected_prediction(args):
    ref = args.get("expected_whatif_ref")
    if ref is None:
        return args.get("expected_delta")
    if "expected_delta" in args:
        raise ValueError("Use expected_whatif_ref or expected_delta, not both.")
    stored = _RESPONSE_STORE.read(ref, limit=256)
    if not stored.get("ok"):
        raise HandleStoreError(
            stored["error_code"], stored["error"], handle=ref,
            details={"reason": "unavailable_prediction"},
        )
    prediction = stored["value"]
    if not isinstance(prediction, dict) or prediction.get("mode") not in {
        "virtual_preview", "joint_synthesis", "dc_via_study"
    }:
        raise ValueError("Use a remedy_whatif or field study result with DC drop metrics.")
    return prediction


def _execute_validated_tool(
    name: str,
    validated_args: dict[str, Any],
    *,
    allowed_output_roots: tuple[Path, ...] | None,
    expose_raw: bool,
    session_id: str,
    project: project_cache.Project | None = None,
) -> dict[str, Any]:
    if name in workbench.ACTIONS:
        return workbench.execute(name, validated_args)

    if name == "eprjphys_kit_preflight":
        return {"ok": True, **run_doctor()}

    if name == "eprjphys_kit_calibrate":
        return {"ok": True, **run_bench(reference_json=validated_args.get("reference_json"))}

    if name == "eprjphys_board_sanity":
        if bool(validated_args.get("list_stackup_presets", False)):
            out = run_validate(
                None,
                list_presets=True,
                layer_count=validated_args.get("layer_count"),
            )
            return {"ok": True, **out}
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_validate(
            board_path,
            with_cli=bool(validated_args.get("with_cli", False)),
            stackup_preset=validated_args.get("stackup_preset"),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name in pad_probes.ACTIONS:
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        after_ref = validated_args.get("after_board_ref")
        detail = validated_args.get("response_detail", "compact")
        if detail == "changes" and not (
            after_ref or validated_args.get("after_board_path") or validated_args.get("moves")
        ):
            raise ToolArgumentError(
                "A single saved board has no delta. Omit response_detail for absolute values.",
                field_name="response_detail",
                hint="Compare in one call with board_ref and after_board_ref or after_board_path. "
                "Omit response_detail for both readings and deltas."
                + (" Use moves for a trial." if name == "eprjphys_board_neighborhood" else ""),
            )
        after_project = None
        if after_ref is not None:
            if "after_board_path" in validated_args or "after_pcb_index" in validated_args:
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "Use after_board_ref alone for the second board.",
                    handle=after_ref, details={"reason": "multiple_after_selectors"},
                )
            after_project = _verify_board_and_patch_handles({"board_ref": after_ref}, indexed=True)
            if after_project is None:
                raise HandleStoreError(
                    "HANDLE_CONFLICT", "Select the second PCB again.", handle=after_ref,
                )
        pcb_index = validated_args.get("pcb_index")
        project = project.select(pcb_index) if project else project_cache.read_project(
            board_path, pcb_index
        )
        options = {
            key: value for key, value in validated_args.items()
            if key not in {"board_path", "board_ref", "after_board_ref", "response_detail"}
        }
        if after_project is not None:
            options["after_board_path"] = str(after_project.path)
        out = pad_probes.run_probe(
            pad_probes.ACTIONS[name], board_path, options,
            project=project, after_project=after_project, detail=detail,
        )
        if out["evaluation_kind"] != "pcb_documents":
            out["board_ref"] = _mint_board_handle(
                board_path, board_name=project.board.name,
                board_fingerprint=project.handle_revision, **project.scope,
            )
        return _PAGE_REFS.attach(name, validated_args, project, out)

    if name == "eprjphys_board_topology":
        from eprjphys.core.topology_index import select_topology, topology_response

        board_path = Path(_require_str_arg(validated_args, "board_path"))
        params = {k: validated_args[k] for k in (
            "domain", "from_ref", "to_ref", "net_filter", "max_hops", "limit",
            "include_power_in_query",
        ) if k in validated_args}
        pcb_index = validated_args.get("pcb_index")
        project = project.select(pcb_index) if project else project_cache.read_project(
            board_path, pcb_index
        )
        graph, board = project.topology
        view = validated_args.get("view")
        topo = select_topology(graph, view=view, **params)
        result = topology_response(
            topo, view=view, offset=validated_args.get("offset", 0),
            columns=validated_args.get("columns"),
            limit=validated_args.get("limit", 20),
            queried=bool(params.get("from_ref") or params.get("to_ref")),
            full=validated_args.get("response_detail") == "full",
        )
        result.update(project.topology_scope)
        if result.get("topology_scope") == "project_pages":
            # Keep the existing archive handle shared with board.sanity. No geometry
            # from this compatibility read is passed to the page graph.
            try:
                board = project.board
            except (ValueError, FileNotFoundError):
                board = None
        if board is not None:
            result["board_ref"] = _mint_board_handle(
                board_path, board_name=board.name,
                board_fingerprint=project.handle_revision, **project.scope,
            )
        return _PAGE_REFS.attach(name, validated_args, project, {"ok": True, **result})

    if name == "eprjphys_board_pinout":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        if "columns" in validated_args and "out_path" in validated_args:
            raise ValueError("out_path exports the entire project. Use columns without out_path.")
        out_path = _validate_output_path(
            validated_args.get("out_path"),
            allowed_suffixes=(".json", ".csv"),
            allowed_roots=allowed_output_roots,
        ) if "out_path" in validated_args else None
        pcb_index = validated_args.get("pcb_index")
        project = project.select(pcb_index) if project else project_cache.read_project(
            board_path, pcb_index
        )
        index = project.pinout(validated_args.get("include_pcb_parity", True))
        netlist = index.netlist
        sliced = index.query(
            **{k: validated_args[k] for k in (
                "view", "columns", "designators", "nets", "net_class", "pages", "offset", "limit",
                "search", "include_unconnected",
            ) if k in validated_args},
            fmt=validated_args.get("format", "compact_json"),
            full=validated_args.get("response_detail") == "full",
        )
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if out_path.suffix.lower() == ".csv":
                out_path.write_text(netlist.to_csv(), encoding="utf-8")
            else:
                out_path.write_text(
                    dumps_canonical(netlist.to_canonical_dict(), pretty=True) + "\n",
                    encoding="utf-8",
                )
            sliced["exported_path"] = str(out_path)
            sliced["project_digest"]["content_hash"] = netlist.content_hash
        return _PAGE_REFS.attach(name, validated_args, project, {"ok": True, **sliced})

    if name == "eprjphys_intent_draft":
        in_path = Path(_require_str_arg(validated_args, "input_path"))
        out_yaml = _validate_output_path(
            validated_args.get("output_yaml"),
            allowed_suffixes=(".yaml", ".yml"),
            allowed_roots=allowed_output_roots,
        )
        return {"ok": True, **run_draft_intent(in_path, out_yaml)}

    if name == "eprjphys_power_solve":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_analyze(
            board_path,
            **screening_options(validated_args),
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            sink_currents=validated_args.get("sink_currents"),
            sink_weights=validated_args.get("sink_weights"),
            device_powers_w=validated_args.get("device_powers_w"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=validated_args.get("ambient_temp_c"),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            gnd_net=validated_args.get("gnd_net"),
            roi_zoom=bool(validated_args.get("roi_zoom", False)),
            roi_bc_mode=validated_args.get("roi_bc_mode", "flux_matched"),
            calibrate_vias=bool(validated_args.get("calibrate_vias", False)),
            port_radius_mm=validated_args.get("port_radius_mm"),
            roi_dx_mm=validated_args.get("roi_dx_mm"),
            stackup_preset=validated_args.get("stackup_preset"),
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

    if name == "eprjphys_remedy_propose":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        dry_run = bool(validated_args.get("dry_run", True))
        out = run_patch(
            board_path,
            stackup_preset=validated_args.get("stackup_preset"),
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            sink_currents=validated_args.get("sink_currents"),
            sink_weights=validated_args.get("sink_weights"),
            device_powers_w=validated_args.get("device_powers_w"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=validated_args.get("ambient_temp_c"),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            gnd_net=validated_args.get("gnd_net"),
            roi_zoom=bool(validated_args.get("roi_zoom", False)),
            roi_bc_mode=validated_args.get("roi_bc_mode", "flux_matched"),
            calibrate_vias=bool(validated_args.get("calibrate_vias", False)),
            port_radius_mm=validated_args.get("port_radius_mm"),
            roi_dx_mm=validated_args.get("roi_dx_mm"),
            top_n=int(validated_args.get("top_n", 10)),
            apply=not dry_run,
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net"),
        )
        patch_refs = _mint_patch_handles(board_ref, out.get("patches", []))
        res: dict[str, Any] = {
            "ok": True,
            **out,
            "board_ref": board_ref,
            "patch_refs": patch_refs,
        }
        if patch_refs:
            res["patch_ref"] = patch_refs[0]
        return res

    if name == "eprjphys_power_heatmap":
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
            sink_currents=validated_args.get("sink_currents"),
            sink_weights=validated_args.get("sink_weights"),
            device_powers_w=validated_args.get("device_powers_w"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=float(validated_args.get("ambient_temp_c", 25.0)),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            gnd_net=validated_args.get("gnd_net"),
            roi_zoom=bool(validated_args.get("roi_zoom", False)),
            roi_bc_mode=validated_args.get("roi_bc_mode", "flux_matched"),
            calibrate_vias=bool(validated_args.get("calibrate_vias", False)),
            port_radius_mm=validated_args.get("port_radius_mm"),
            roi_dx_mm=validated_args.get("roi_dx_mm"),
            top_n=int(validated_args.get("top_n", 10)),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net"),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_power_triage":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_scan_rails(
            board_path,
            **screening_options(validated_args),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=float(validated_args.get("ambient_temp_c", 25.0)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            max_rails=validated_args.get("max_rails"),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name in _STITCH_TOOLS:
        from eprjphys.pipeline import run_remedy_stitch, run_signal_coverage

        board_path = Path(_require_str_arg(validated_args, "board_path"))
        options = {
            k: validated_args[k]
            for k in {**_STITCH_OPTIONS, **_STITCH_TOOLS[name]}
            if k in validated_args
        }
        run = run_signal_coverage if name == "eprjphys_signal_coverage" else run_remedy_stitch
        out = run(board_path, surface="mcp", **options)
        out["board_ref"] = _mint_or_reuse_board_handle(board_path, board_name=out["board"])
        return out

    if name in _BOARD_STUDIES:
        from eprjphys.server.board_studies import file_study

        board_path = Path(_require_str_arg(validated_args, "board_path"))
        config = dict(validated_args.get("config") or {})
        if "nets" in validated_args:
            config["nets"] = validated_args["nets"]
        out = file_study(
            board_path,
            action=_BOARD_STUDIES[name],
            config=config,
            intent_path=validated_args.get("intent_path"),
        )
        out["board_ref"] = _mint_or_reuse_board_handle(board_path, board_name=out["board"])
        return out

    if name == "eprjphys_signal_impedance":
        calc_width = validated_args.get("calc_width_mm")
        solve_width = bool(validated_args.get("solve_width", False))
        if calc_width is not None or solve_width:
            out = run_jlc_impedance_calc(
                width_mm=float(calc_width) if calc_width is not None else None,
                target_ohm=(
                    float(validated_args.get("se_target_ohm", 50.0)) if solve_width else None
                ),
                differential=bool(validated_args.get("differential", False)),
                spacing_mm=validated_args.get("spacing_mm"),
                coplanar_gap_mm=validated_args.get("coplanar_gap_mm"),
                preset_id=validated_args.get("stackup_preset"),
                signal_layer=int(validated_args.get("signal_layer", 1)),
                topology=validated_args.get("topology"),
                include_soldermask=bool(validated_args.get("include_soldermask", True)),
            )
            return {"ok": True, **out}
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_impedance(
            board_path,
            nets=validated_args.get("nets"),
            default_er=float(validated_args.get("default_er", 4.2)),
            se_target_ohm=float(validated_args.get("se_target_ohm", 50.0)),
            tolerance_pct=float(validated_args.get("tolerance_pct", 10.0)),
            max_skew_ps=float(validated_args.get("max_skew_ps", 15.0)),
            top_n=int(validated_args.get("top_n", 20)),
            stackup_preset=validated_args.get("stackup_preset"),
            auto_detect_stackup=bool(validated_args.get("auto_detect_stackup", True)),
            include_soldermask=bool(validated_args.get("include_soldermask", True)),
            detect_cpwg=bool(validated_args.get("detect_cpwg", True)),
            solver=validated_args.get("solver", "formula"),
            include_fab_band=bool(validated_args.get("include_fab_band", False)),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name") or out.get("board") or board_path.name),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name in {"eprjphys_power_viastudy", "eprjphys_signal_loopstudy"}:
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        out = run_field_preview(
            board_path,
            dc=name == "eprjphys_power_viastudy",
            config=validated_args.get("config", {}),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
        )
        return {
            **out,
            "board_ref": _mint_or_reuse_board_handle(board_path, board_name=board_path.name),
        }

    if name in _INTEGRITY_COMMANDS:
        from eprjphys.pipeline import run_hydrate, run_integrity

        action = _INTEGRITY_COMMANDS[name].action
        intent_path = validated_args.get("intent_path")
        if action == "hydrate":
            output = validated_args.get("output")
            if output:
                output = _validate_output_path(
                    output, allowed_suffixes=(".yaml", ".yml"), allowed_roots=allowed_output_roots
                )
            return run_hydrate(
                validated_args["inputs"],
                output,
                intent_path=intent_path,
                trust_imported=validated_args.get("trust_imported", False),
            )
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        result = run_integrity(
            board_path, action, intent_path=intent_path, config=validated_args.get("config")
        )
        result["board_ref"] = _mint_or_reuse_board_handle(board_path, board_name=board_path.name)
        return result

    if name == "eprjphys_signal_gndnoise":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        identify_only = bool(validated_args.get("identify_only", False))
        intent_path = (
            Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
        )
        scan_cfg = {
            k: v
            for k, v in validated_args.items()
            if k not in {"board_path", "board_ref", "identify_only", "intent_path"}
            and v is not None
        }
        out = run_gnd_noise(
            board_path,
            identify_only=identify_only,
            intent_path=intent_path,
            surface="mcp",
            config=scan_cfg,
        )
        board_ref = _mint_or_reuse_board_handle(
            board_path,
            board_name=str(out.get("board_name") or board_path.name),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_board_contrast":
        before_path = Path(_require_str_arg(validated_args, "before_board_path"))
        after_path = Path(_require_str_arg(validated_args, "after_board_path"))
        raw_out_md = validated_args.get("out_markdown")
        validated_md = (
            _validate_output_path(
                raw_out_md,
                allowed_suffixes=(".md", ".markdown"),
                allowed_roots=allowed_output_roots,
            )
            if raw_out_md is not None
            else None
        )
        out = run_board_diff(
            before_path,
            after_path,
            expected_prediction=_expected_prediction(validated_args),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=validated_args.get("ambient_temp_c"),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            include_return_path=bool(validated_args.get("include_return_path", True)),
            include_impedance=bool(validated_args.get("include_impedance", True)),
            max_rails=int(validated_args.get("max_rails", 20)),
            drop_regression_tol_mv=float(validated_args.get("drop_regression_tol_mv", 1.0)),
            temp_regression_tol_c=float(validated_args.get("temp_regression_tol_c", 1.0)),
            top_n=int(validated_args.get("top_n", 20)),
            out_markdown=validated_md,
        )
        return {"ok": True, **out, "mode": "board_comparison"}

    if name == "eprjphys_remedy_whatif":
        board_path = Path(_require_str_arg(validated_args, "board_path"))
        vias: list[Mapping[str, Any]] = list(validated_args.get("candidate_vias") or [])
        patches: list[Mapping[str, Any]] = []
        for p_ref in validated_args.get("patch_refs") or []:
            rec = _HANDLE_STORE.resolve(str(p_ref), expected_prefix="p")
            patches.append(rec.payload["patch"])
        requests = validated_args.get("candidate_patches") or []
        if not (vias or patches or requests):
            raise ValueError("Provide patch_refs, candidate_patches or candidate_vias to preview.")
        if any(via.get("kind") == "fit_mlcc" for via in vias):
            raise ValueError("Use candidate_patches or patch_refs for MLCCs.")
        out = run_what_if(
            board_path,
            vias,
            candidate_patches=patches,
            geometry_requests=requests,
            catalog=validated_args.get("catalog"),
            include_pdn_preview=bool(
                validated_args.get("include_pdn_preview") or "pdn" in validated_args
            ),
            pdn=validated_args.get("pdn"),
            stackup_preset=validated_args.get("stackup_preset"),
            net=validated_args.get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            sink_currents=validated_args.get("sink_currents"),
            sink_weights=validated_args.get("sink_weights"),
            device_powers_w=validated_args.get("device_powers_w"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=validated_args.get("ambient_temp_c"),
            skip_return_path=bool(validated_args.get("skip_return_path", True)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            gnd_net=validated_args.get("gnd_net"),
            roi_zoom=bool(validated_args.get("roi_zoom", False)),
            roi_bc_mode=validated_args.get("roi_bc_mode", "flux_matched"),
            calibrate_vias=bool(validated_args.get("calibrate_vias", False)),
            port_radius_mm=validated_args.get("port_radius_mm"),
            roi_dx_mm=validated_args.get("roi_dx_mm"),
            top_n=int(validated_args.get("top_n", 10)),
        )
        board_ref = _mint_board_handle(
            board_path,
            board_name=str(out.get("board_name", board_path.name)),
            target_net=out.get("target_net") or out.get("net"),
        )
        return seal_structured_dict(
            {"ok": True, **out, "board_ref": board_ref, "mode": "virtual_preview"},
            build_watermark_payload(surface="mcp"),
        )

    if name == "eprjphys_remedy_outcome":
        before_path = Path(_require_str_arg(validated_args, "before_board_path"))
        after_path = Path(_require_str_arg(validated_args, "after_board_path"))
        raw_out_html = validated_args.get("output_html")
        validated_html = (
            _validate_output_path(
                raw_out_html,
                allowed_suffixes=(".html", ".htm"),
                allowed_roots=allowed_output_roots,
            )
            if raw_out_html is not None
            else None
        )
        prediction = _expected_prediction(validated_args)
        out = run_compare(
            before_path,
            after_path,
            stackup_preset=validated_args.get("stackup_preset"),
            expected_prediction=prediction,
            net=validated_args.get("net") or (prediction or {}).get("net"),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            source_refs=validated_args.get("source_refs"),
            sink_refs=validated_args.get("sink_refs"),
            voltage_v=validated_args.get("voltage_v"),
            current_a=validated_args.get("current_a"),
            sink_currents=validated_args.get("sink_currents"),
            sink_weights=validated_args.get("sink_weights"),
            device_powers_w=validated_args.get("device_powers_w"),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            ambient_temp_c=validated_args.get("ambient_temp_c"),
            skip_return_path=bool(validated_args.get("skip_return_path", False)),
            include_loop_gnd=bool(validated_args.get("include_loop_gnd", False)),
            gnd_net=validated_args.get("gnd_net"),
            roi_zoom=bool(validated_args.get("roi_zoom", False)),
            roi_bc_mode=validated_args.get("roi_bc_mode", "flux_matched"),
            calibrate_vias=bool(validated_args.get("calibrate_vias", False)),
            port_radius_mm=validated_args.get("port_radius_mm"),
            roi_dx_mm=validated_args.get("roi_dx_mm"),
            top_n=int(validated_args.get("top_n", 10)),
            applied_patches=validated_args.get("applied_patches"),
            output_html=validated_html,
        )
        return {"ok": True, **out, "mode": "board_comparison"}

    if name == "eprjphys_intent_glance":
        b_path = Path(validated_args["board_path"]) if validated_args.get("board_path") else None
        i_path = Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
        out = run_intent_get(
            board_path=b_path,
            intent_path=i_path,
            net=validated_args.get("net"),
        )
        return {"ok": True, **out}

    if name == "eprjphys_intent_amend":
        out_yaml = _validate_output_path(
            validated_args.get("output_yaml"),
            allowed_suffixes=(".yaml", ".yml"),
            allowed_roots=allowed_output_roots,
        )
        b_path = Path(validated_args["board_path"]) if validated_args.get("board_path") else None
        out = run_intent_set(
            validated_args["intent"],
            out_yaml,
            board_path=b_path,
            include_notes=bool(validated_args.get("include_notes", False)),
        )
        return {"ok": True, **out}

    if name == "eprjphys_xref_slice":
        res = _RESPONSE_STORE.read(
            str(validated_args["result_ref"]),
            path=validated_args.get("path"),
            paths=validated_args.get("paths"),
            columns=validated_args.get("columns"),
            search=validated_args.get("search"),
            offset=int(validated_args.get("offset", 0)),
            limit=int(validated_args.get("limit", 50)),
            directory=validated_args.get("directory", False),
            budget=4096,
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
                    "Check result_ref, path, paths, columns or search, or retry the producing tool."
                ),
                details={k: v for k, v in res.items() if k not in {"ok", "error", "error_code"}},
                executed=False,
            )
            env["error_type"] = "ValueError"
            return compact_error(env)
        return res

    if name == "eprjphys_xref_decode":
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

    if name == "eprjphys_macro_launch":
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
            if naming.canonical_mcp_name(step_tool) in _PLAN_DENIED_RECURSIVE_TOOLS:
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

    if name == "eprjphys_macro_recover":
        log_path = Path(_require_str_arg(validated_args, "log_path"))

        def _resume_executor(step_tool: str, step_args: dict[str, Any]) -> dict[str, Any]:
            if naming.canonical_mcp_name(step_tool) in _PLAN_DENIED_RECURSIVE_TOOLS:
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

    if name == "eprjphys_engine_metrics":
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
            "project_cache": project_cache.cache_info(),
        }

    if name == "eprjphys_chronicle_overview":
        b_path = Path(validated_args["board_path"]) if validated_args.get("board_path") else None
        out = run_vcs_status(
            repo_root=str(validated_args.get("repo_root", ".")),
            board_path=b_path,
            include_expired_locks=bool(validated_args.get("include_expired_locks", False)),
        )
        if b_path is not None and b_path.exists():
            out["board_ref"] = _mint_or_reuse_board_handle(b_path, board_name=b_path.stem)
        return {"ok": True, **out}

    if name == "eprjphys_chronicle_snapshot":
        b_path = Path(_require_str_arg(validated_args, "board_path"))
        board_ref = _mint_or_reuse_board_handle(b_path, board_name=b_path.name)
        out = run_vcs_commit(
            b_path,
            _require_str_arg(validated_args, "message"),
            repo_root=str(validated_args.get("repo_root", ".")),
            author=str(validated_args.get("author", "agent")),
            owner=validated_args.get("owner"),
            lock_token=validated_args.get("lock_token"),
            require_lock=bool(validated_args.get("require_lock", False)),
            auto_init=bool(validated_args.get("auto_init", False)),
            metadata=validated_args.get("metadata"),
        )
        return {"ok": True, **out, "board_ref": board_ref}

    if name == "eprjphys_chronicle_timeline":
        out = run_vcs_log(
            repo_root=str(validated_args.get("repo_root", ".")),
            ref=validated_args.get("ref"),
            limit=int(validated_args.get("limit", 20)),
            include_ledger=bool(validated_args.get("include_ledger", False)),
            ledger_limit=int(validated_args.get("ledger_limit", 20)),
        )
        return {"ok": True, **out}

    if name == "eprjphys_chronicle_divergence":
        raw_out_html = validated_args.get("out_html")
        validated_html = (
            _validate_output_path(
                raw_out_html,
                allowed_suffixes=(".html", ".htm"),
                allowed_roots=allowed_output_roots,
            )
            if raw_out_html is not None
            else None
        )
        raw_out_md = validated_args.get("out_md")
        validated_md = (
            _validate_output_path(
                raw_out_md,
                allowed_suffixes=(".md", ".markdown"),
                allowed_roots=allowed_output_roots,
            )
            if raw_out_md is not None
            else None
        )
        raw_out_csv = validated_args.get("out_csv")
        validated_csv = (
            _validate_output_path(
                raw_out_csv,
                allowed_suffixes=(".csv",),
                allowed_roots=allowed_output_roots,
            )
            if raw_out_csv is not None
            else None
        )
        out = run_vcs_diff(
            _require_str_arg(validated_args, "base"),
            _require_str_arg(validated_args, "head"),
            repo_root=validated_args.get("repo_root"),
            top_k=int(validated_args.get("top_k", 20)),
            move_tolerance_mm=float(validated_args.get("move_tolerance_mm", 0.05)),
            include_physics=bool(validated_args.get("include_physics", False)),
            dx_mm=float(validated_args.get("dx_mm", 0.5)),
            coupled=bool(validated_args.get("coupled", False)),
            intent_path=(
                Path(validated_args["intent_path"]) if validated_args.get("intent_path") else None
            ),
            out_html=validated_html,
            out_md=validated_md,
            out_csv=validated_csv,
            title=validated_args.get("title"),
        )
        return {"ok": True, **out}

    if name in naming.LOCK_TOOL_ACTIONS:
        out = run_vcs_lock(
            naming.LOCK_TOOL_ACTIONS[name],
            repo_root=str(validated_args.get("repo_root", ".")),
            target=validated_args.get("target"),
            owner=validated_args.get("owner"),
            reason=str(validated_args.get("reason", "")),
            scope=str(validated_args.get("scope", "board")),
            ttl_seconds=int(validated_args.get("ttl_seconds", 3600)),
            base_sha256=validated_args.get("base_sha256"),
            lock_id=validated_args.get("lock_id"),
            force=bool(validated_args.get("force", False)),
            include_expired=bool(validated_args.get("include_expired", False)),
        )
        return {"ok": True, **out}

    if name == "eprjphys_gate_verdict":
        raw_out_dir = validated_args.get("out_dir")
        validated_dir = (
            _validate_output_dir(raw_out_dir, allowed_roots=allowed_output_roots)
            if raw_out_dir is not None
            else None
        )
        out = run_ci_signoff(
            board_path=validated_args.get("board_path"),
            manifest_path=validated_args.get("manifest_path"),
            target=str(validated_args.get("target", "pr-fast")),
            base_board=validated_args.get("base_board"),
            repo_root=validated_args.get("repo_root"),
            base_ref=validated_args.get("base_ref"),
            commit_id=validated_args.get("commit_id"),
            out_dir=validated_dir,
            write_visual_diff=bool(validated_args.get("write_visual_diff", False)),
            write_sarif=bool(validated_args.get("write_sarif", False)),
            write_junit=bool(validated_args.get("write_junit", False)),
            write_pr_comment=bool(validated_args.get("write_pr_comment", False)),
            host_drc=validated_args.get("host_drc"), intent=validated_args.get("intent"),
            rule_overrides=validated_args.get("rule_overrides"),
            layout_limits=validated_args.get("layout_limits"),
            require_full_signoff=bool(validated_args.get("require_full_signoff", False)),
            top_n=int(validated_args.get("top_n", 20)),
        )
        return {"ok": True, **out}

    if name == naming.tool("gate", "padcheck"):
        return run_gate_padcheck(
            board_path=validated_args.get("board_path"),
            pcb_index=validated_args.get("pcb_index"),
            project=project,
            strict=bool(validated_args.get("strict", False)),
            rules=validated_args.get("rules"),
        )

    if name == naming.tool("gate", "dfm"):
        return run_gate_dfm(
            board_path=validated_args.get("board_path"),
            pcb_index=validated_args.get("pcb_index"),
            project=project,
            design_path=validated_args.get("design_path"),
            design=validated_args.get("design"),
            rules=validated_args.get("rules"),
            strict=bool(validated_args.get("strict", False)),
            min_score=validated_args.get("min_score"),
        )

    if name == naming.tool("gate", "collision"):
        return run_gate_collision(
            board_path=validated_args.get("board_path"),
            obj_path=validated_args.get("obj_path"),
            obj_zip_base64=validated_args.get("obj_zip_base64"),
            strict=bool(validated_args.get("strict", False)),
            refresh_3d=bool(validated_args.get("refresh_3d", False)),
        )

    if name == naming.tool("gate", "assertions"):
        return run_gate_assertions(
            board_path=validated_args.get("board_path"),
            design_path=validated_args.get("design_path"),
            design=validated_args.get("design"),
            placement_review=validated_args.get("placement_review"),
            design_intent=validated_args.get("design_intent"),
            strict=bool(validated_args.get("strict", False)),
        )

    if name == naming.tool("gate", "electrical"):
        return run_gate_electrical(
            board_path=validated_args.get("board_path"),
            design_path=validated_args.get("design_path"),
            design=validated_args.get("design"),
            strict=bool(validated_args.get("strict", False)),
            min_score=int(validated_args.get("min_score", 0)),
            include_audit_bundle=bool(validated_args.get("include_audit_bundle", True)),
        )

    if name == naming.tool("hallmark", "weave"):
        raw_src = validated_args.get("src_path")
        raw_dst = validated_args.get("dst_path")
        raw_text = validated_args.get("text")
        validated_dst: Path | None = None
        if raw_src is not None:
            dst_candidate = raw_dst if raw_dst is not None else raw_src
            validated_dst = _validate_output_path(
                dst_candidate,
                allowed_suffixes=_HALLMARK_OUTPUT_SUFFIXES,
                allowed_roots=allowed_output_roots,
            )
        return run_hallmark_weave(
            src_path=Path(raw_src) if raw_src is not None else None,
            dst_path=validated_dst,
            text=raw_text,
            surface=str(validated_args.get("surface", "mcp")),
            mode=str(validated_args.get("mode", "auto")),
            channel=str(validated_args.get("channel") or ""),
            install_fp=validated_args.get("install_fp"),
            key=validated_args.get("key"),
        )

    if name == naming.tool("hallmark", "extract"):
        raw_path = validated_args.get("path")
        raw_text = validated_args.get("text")
        return run_hallmark_extract(
            path=Path(raw_path) if raw_path is not None else None,
            text=raw_text,
            require_valid_mac=bool(validated_args.get("require_valid_mac", True)),
            key=validated_args.get("key"),
        )

    if name == naming.tool("telemetry", "summary"):
        return run_telemetry_summary()

    if name == naming.tool("telemetry", "privacy"):
        return run_telemetry_privacy(
            enabled=validated_args.get("enabled"),
            provider=validated_args.get("provider"),
            endpoint=validated_args.get("endpoint"),
            api_key=validated_args.get("api_key"),
            flush_interval_s=validated_args.get("flush_interval_s"),
            batch_size=validated_args.get("batch_size"),
        )

    if name == "eprjphys_unsafe_kernel":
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

    if name == "eprjphys_unsafe_edaapi":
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


def _mark_legacy_alias(
    result: dict[str, Any], legacy_name: str | None, canonical: str
) -> dict[str, Any]:
    """Annotate results produced through a deprecated legacy tool name."""
    if legacy_name is not None and isinstance(result, dict):
        result["deprecated_alias"] = {"used": legacy_name, "canonical": canonical}
    return result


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
    name, raw_args, legacy_name = naming.resolve_mcp_alias(name, arguments)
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
            if name in query_pages.SUPPORTED and raw_args.get("page_ref") is not None:
                project = _PAGE_REFS.verify(raw_args["page_ref"])
            else:
                project = _verify_board_and_patch_handles(
                    raw_args,
                    indexed=(
                        name in pad_probes.ACTIONS or name in query_pages.SUPPORTED
                        or name in _PCB_GATES
                    ),
                )
            if (
                name in {"eprjphys_board_sanity", "eprjphys_power_solve",
                         "eprjphys_remedy_whatif", "eprjphys_remedy_propose",
                         "eprjphys_remedy_meander",
                         "eprjphys_power_viastudy", "eprjphys_signal_loopstudy"}
                and raw_args.get("board_path") and not raw_args.get("board_ref")
                and not raw_args.get("patch_refs")
                and Path(raw_args["board_path"]).exists()
            ):
                from eprjphys.pipeline import invalidate_board_cache

                invalidate_board_cache(raw_args["board_path"])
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
                    project=project,
                )

            if raw_args.get("page_ref") and response_detail != "full":
                raw_result = _PAGE_REFS.continuation(raw_result)
            if raw_result.get("board_ref") and name in {
                "eprjphys_board_sanity", "eprjphys_power_solve", "eprjphys_remedy_propose",
                "eprjphys_remedy_whatif", "eprjphys_remedy_meander",
                "eprjphys_power_viastudy", "eprjphys_signal_loopstudy",
            }:
                rec = _HANDLE_STORE.resolve(raw_result["board_ref"], expected_prefix="c")
                raw_result["board_fingerprint"] = rec.fingerprint
            result = _compact_if_oversized(
                name,
                raw_result,
                response_detail=response_detail,
                compact_threshold_bytes=compact_threshold_bytes,
            )
            return _mark_legacy_alias(result, legacy_name, name)
    except Exception as exc:
        caught_exc = exc
        result = compact_error(_make_structured_error(exc, tool_name=name))
        return _mark_legacy_alias(result, legacy_name, name)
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
        with contextlib.suppress(Exception):
            err_code: str | None = None
            if isinstance(result, Mapping) and isinstance(result.get("error_code"), str):
                err_code = str(result["error_code"])
            elif caught_exc is not None:
                raw_code = getattr(caught_exc, "error_code", None) or getattr(
                    caught_exc, "code", None
                )
                err_code = (
                    str(raw_code)
                    if isinstance(raw_code, str) and raw_code
                    else type(caught_exc).__name__
                )
            duration_ms = sealed.get("total_elapsed_ms")
            get_telemetry_tracker().track(
                "mcp.tool_call",
                surface="mcp",
                properties={
                    "tool": name,
                    "legacy_alias_used": legacy_name is not None,
                    "ok": not failed,
                    "args_summary": sanitize_tool_args(raw_args),
                },
                duration_ms=(
                    float(duration_ms) if isinstance(duration_ms, (int, float)) else None
                ),
                status="error" if failed else "ok",
                error_code=err_code if failed else None,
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
    if data is not None:
        bounded = compact_error({**data, "message": message})
        message = bounded.pop("message")
        data = bounded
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
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
    session_id: str = "default",
    compact_threshold_bytes: int = COMPACT_RESULT_THRESHOLD_BYTES,
    profile: str = "standard",
) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request (matching both BridgeServer and stdio server)."""
    if not isinstance(message, dict):
        return _jsonrpc_error_response(
            None,
            JSONRPC_INVALID_REQUEST,
            "Invalid JSON-RPC request: expected JSON object.",
            data={"executed": False, "error_code": "INVALID_REQUEST"},
        )

    has_id = "id" in message
    req_id = message.get("id")
    if profile not in {"standard", pad_probes.PROFILE}:
        if not has_id:
            return None
        return _jsonrpc_error_response(
            req_id,
            JSONRPC_INVALID_PARAMS,
            "Unknown MCP profile.",
            data={"executed": False, "error_code": "UNKNOWN_PROFILE"},
        )
    if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
        if not has_id:
            return None
        return _jsonrpc_error_response(
            req_id,
            JSONRPC_INVALID_REQUEST,
            f"Unsupported JSON-RPC version: {message.get('jsonrpc')!r} (expected '2.0').",
            data={"executed": False, "error_code": "INVALID_REQUEST"},
        )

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
                "instructions": (
                    pad_probes.PROFILE_GUIDE if profile == pad_probes.PROFILE else _MCP_INSTRUCTIONS
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        tools = _REGISTRY.list_tools(
            expose_raw=expose_raw,
            schema_key="inputSchema",
            include=pad_probes.PROFILE_TOOLS if profile == pad_probes.PROFILE else None,
        )
        if profile == pad_probes.PROFILE:
            for tool in tools:
                for field in pad_probes.PROFILE_EXCLUDED_FIELDS:
                    tool["inputSchema"]["properties"].pop(field, None)
                if tool["name"] == "eprjphys_board_pinout":
                    tool["description"] = (
                        "Browse sheets by path or a selected PCB by board_ref. Sheet and PCB "
                        "nets can differ. Choose terminals with board_neighborhood view=pads."
                    )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools},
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
        check_name, check_args, _legacy = naming.resolve_mcp_alias(tool_name, raw_arguments)
        if profile == pad_probes.PROFILE and not pad_probes.profile_allows(check_name, check_args):
            return _jsonrpc_error_response(
                req_id, JSONRPC_INVALID_PARAMS,
                "Unavailable in the read-only pcb-probes profile. See tools/list.",
                data={"executed": False, "error_code": "PROFILE_RESTRICTED"},
            )
        try:
            if not _REGISTRY.is_tool_allowed(check_name, expose_raw=expose_raw):
                _REGISTRY.validate_arguments(check_name, check_args, expose_raw=expose_raw)
            expanded_check = _expand_handle_args(
                check_name,
                check_args,
                expose_raw=expose_raw,
            )
            _REGISTRY.validate_arguments(check_name, expanded_check, expose_raw=expose_raw)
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
            allowed_output_roots=allowed_output_roots,
            expose_raw=expose_raw,
            session_id=session_id,
            compact_threshold_bytes=compact_threshold_bytes,
        )
        if not has_id:
            return None
        is_error = not bool(result.get("ok", True))
        detail = (raw_arguments or {}).get("response_detail")
        if not is_error and detail != "full":
            result = model_view(result)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": dumps_canonical(result, sort_keys=False),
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


def run_stdio_server(
    *,
    stdin: IO[bytes] | IO[str] | None = None,
    stdout: IO[bytes] | IO[str] | None = None,
    expose_raw: bool = False,
    allowed_output_roots: tuple[Path, ...] | None = None,
    session_id: str = "stdio",
    compact_threshold_bytes: int = COMPACT_RESULT_THRESHOLD_BYTES,
    max_workers: int = 8,
    framing: FramingMode = "auto",
    profile: str = "standard",
) -> int:
    """Run the standalone JSON-RPC 2.0 MCP server directly over stdio.

    Supports both newline-delimited JSON-RPC (NDJSON) and ``Content-Length``
    framed MCP stdio automatically (``framing="auto"``), replying in the same
    framing format as each incoming request. Dispatches requests concurrently
    so slow ``tools/call`` runs do not block ``ping`` or ``tools/list``.
    """
    if profile not in {"standard", pad_probes.PROFILE}:
        raise ValueError("Unknown MCP profile.")
    in_stream: IO[bytes] | IO[str] = default_stdin_stream() if stdin is None else stdin
    out_stream: IO[bytes] | IO[str] = default_stdout_stream() if stdout is None else stdout
    write_lock = threading.Lock()

    def _reply_framing(detected: ConcreteFraming) -> ConcreteFraming:
        if framing == "auto":
            return detected
        return framing

    def _handle_frame(frame: FramedMessage) -> None:
        resp: dict[str, Any] | None
        if frame.error_message is not None:
            resp = _jsonrpc_error_response(
                None,
                JSONRPC_PARSE_ERROR,
                frame.error_message,
                data={"executed": False, "error_code": "PARSE_ERROR"},
            )
        elif frame.raw_text is None:
            return
        else:
            try:
                decoded = json.loads(frame.raw_text)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_error_response(
                    None,
                    JSONRPC_PARSE_ERROR,
                    f"Parse error: {exc.msg}",
                    data={"executed": False, "error_code": "PARSE_ERROR"},
                )
            else:
                try:
                    from eprjphys.core.vault_crypto import local_client_scope

                    with local_client_scope():
                        resp = handle_jsonrpc_request(
                            decoded,
                            expose_raw=expose_raw,
                            allowed_output_roots=allowed_output_roots,
                            session_id=session_id,
                            compact_threshold_bytes=compact_threshold_bytes,
                            profile=profile,
                        )
                except Exception as exc:
                    req_id = decoded.get("id") if isinstance(decoded, dict) else None
                    resp = _jsonrpc_error_response(
                        req_id,
                        JSONRPC_INTERNAL_ERROR,
                        f"Internal server error: {sanitize_error_text(str(exc))}",
                        data={"executed": False, "error_code": "INTERNAL_ERROR"},
                    )

        if resp is None:
            return
        with write_lock:
            write_stdio_frame(
                out_stream,
                resp,
                framing=_reply_framing(frame.framing),
            )

    dispatch_stdio_frames(
        in_stream,
        _handle_frame,
        framing=framing,
        max_workers=max_workers,
        thread_name_prefix="eprjphys-mcp-stdio",
    )

    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m eprjphys.mcp.server``."""
    parser = argparse.ArgumentParser(
        prog="python -m eprjphys.mcp.server",
        description="Run the standalone EprjPhys JSON-RPC 2.0 MCP server over stdio.",
    )
    parser.add_argument(
        "--expose-raw",
        action="store_true",
        help="Expose opt-in raw escape-hatch tools (hidden by default).",
    )
    parser.add_argument(
        "--framing",
        choices=("auto", "ndjson", "content-length"),
        default="auto",
        help="Stdio framing mode (default: auto-detect NDJSON or Content-Length).",
    )
    parser.add_argument(
        "--profile", choices=("standard", pad_probes.PROFILE), default="standard",
        help="Use pcb-probes for a minimal read-only PCB measurement tool list.",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=8,
        help="Concurrent JSON-RPC request worker threads (default: 8).",
    )
    parser.add_argument(
        "--session-id",
        type=str,
        default="stdio",
        help="Session identifier recorded in diagnostics history (default: stdio).",
    )
    args = parser.parse_args(argv)
    return run_stdio_server(
        expose_raw=bool(args.expose_raw),
        max_workers=int(args.max_workers),
        session_id=str(args.session_id),
        framing=args.framing,
        profile=args.profile,
    )


__all__ = [
    "COMPACT_RESULT_THRESHOLD_BYTES",
    "DEFAULT_PROTOCOL_VERSION",
    "JSONRPC_INTERNAL_ERROR",
    "JSONRPC_INVALID_PARAMS",
    "JSONRPC_INVALID_REQUEST",
    "JSONRPC_METHOD_NOT_FOUND",
    "JSONRPC_PARSE_ERROR",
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
    "main",
    "plan_run_state_to_dict",
    "reset_runtime_stores",
    "resolve_epcb2_file",
    "resolve_rail_inputs",
    "run_analyze",
    "run_bench",
    "run_board_analysis",
    "run_board_diff",
    "run_ci_signoff",
    "run_compare",
    "run_doctor",
    "run_draft_intent",
    "run_hallmark_extract",
    "run_hallmark_weave",
    "run_impedance",
    "run_intent_get",
    "run_intent_set",
    "run_patch",
    "run_report",
    "run_scan_rails",
    "run_stdio_server",
    "run_telemetry_privacy",
    "run_telemetry_summary",
    "run_validate",
    "run_vcs_commit",
    "run_vcs_diff",
    "run_vcs_lock",
    "run_vcs_log",
    "run_vcs_status",
    "run_what_if",
]


if __name__ == "__main__":
    raise SystemExit(main())

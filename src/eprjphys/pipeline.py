# ruff: noqa: F401
"""Unified orchestration and service layer for EprjPhys (CLI, HTTP Bridge, and MCP).

Clean-architecture dependency rule:
- Imports ONLY lower domain layers: `core`, `adapters`, `solvers`, `patching`, `report`.
- NEVER imports `eprjphys.server`, `eprjphys.mcp`, or `eprjphys.cli`.

The implementation lives in `eprjphys.orchestration`, one module per stage. This module
keeps every name that callers have been able to import from here.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import hashlib
import importlib.util
import inspect
import json
import math
import struct
import sys
import threading
import time
import types
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from eprjphys import __version__
from eprjphys.adapters import load_board
from eprjphys.adapters.base import BoardAdapter
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter,
    LcedaCliClient,
    LcedaCliError,
    TransactionalPatchResult,
)
from eprjphys.adapters.topology import complete_rail_roles, draft_project_intent
from eprjphys.core.dc_precheck import (
    DCPrecheck,
    EnvelopePolicy,
    EnvelopeSpec,
    dc_grid,
    dc_reference,
    envelope_spec,
    most_valuable_question,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.evidence import (
    compare_metrics,
    evidence_summary,
    parameter_sources,
    prediction_vs_actual,
    rail_origins,
)
from eprjphys.core.intent import (
    DEFAULT_MAX_IR_DROP_MV,
    UNIT_CURRENT_A,
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    is_ground_net_name,
    load_power_intent,
    pick_default_rail,
)
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Via,
    layout_cache_inputs,
    solver_cache_inputs,
)
from eprjphys.core.net_classification import (
    require_assigned_net,
    signal_pin_roles,
    summarize_unassigned_copper,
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
    canonical_digest,
    compact_value,
    crossing_sort_key,
    dumps_canonical,
    dumps_canonical_yaml,
    hotspot_sort_key,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.stackup_presets import (
    apply_stackup_preset,
    detect_stackup_preset,
    list_stackup_presets,
)
from eprjphys.core.units import MIL_TO_MM, mm_to_m, oz_to_m
from eprjphys.orchestration.analysis import (
    BoardAnalysisBundle,
    _build_device_heat_sources,
    _build_weighted_sink_terminals,
    _call_with_supported_kwargs,
    _detect_ground_net,
    _extract_loop_drop_mv,
    _find_optional_solver_fn,
    _prepare_envelope_board,
    _run_loop_ir_if_requested,
    _run_roi_refinement_if_requested,
    _serialize_optional_solver_result,
    analyze_board,
    extract_loop_drop_mv,
    run_board_analysis,
    serialize_optional_solver_result,
)
from eprjphys.orchestration.board_cache import (
    _BOARD_GEOMETRY_CACHE,
    _PACK_5Q,
    _RING_PACKERS,
    BoardGeometryCache,
    _ensure_board,
    _feed_canonical_hash,
    _iq_scaled,
    _path_signature,
    _revision_comparison,
    _revision_digest,
    _revision_parts,
    _ring_bytes_5,
    compute_board_revision_fingerprint,
    compute_geometry_hash,
    get_board_cache,
    invalidate_board_cache,
    load_board_cached,
    resolve_epcb2_file,
)
from eprjphys.orchestration.commands import (
    list_stackup_presets_summary,
    run_analyze,
    run_bench,
    run_doctor,
    run_draft_intent,
    run_impedance_scan,
    run_jlc_impedance_calc,
    run_layout_audit,
    run_patch,
    run_report,
    run_validate,
)
from eprjphys.orchestration.common import _clean_float_map, _q0, _round_pt, _seal_pipeline_dict
from eprjphys.orchestration.comparison import (
    _bundle_metrics_dict,
    _coerce_patch_status_entries,
    _comparison_origin,
    _compute_delta_metrics,
    _trial_conditions,
    _trial_values,
    build_before_after_comparison,
    bundle_metrics_dict,
    comparison_to_dict,
)
from eprjphys.orchestration.gnd_scan import (
    _GND_RETURN_SCAN_CACHE,
    _gnd_scan_cache_key,
    _seal_gnd_scan,
    clear_gnd_scan_cache,
    get_cached_gnd_noise_scan,
    identify_board_gnd_noise,
    run_gnd_noise_scan,
)
from eprjphys.orchestration.integrity import (
    _merge_missing_autofill,
    preview_autofill,
    preview_hydrate,
    run_hydrate,
    run_integrity,
)
from eprjphys.orchestration.intent_io import (
    _device_field_names,
    _extract_intent_extras,
    _load_intent_source,
    _rail_field_names,
    _read_yaml_extra_rail_fields,
    _resolve_file_intent,
    _safe_load_power_intent,
    inspect_rail_roles,
    intent_from_dict,
    intent_to_dict,
    load_or_draft_intent,
    resolve_rail_inputs,
    resolve_rail_inputs_with_provenance,
    safe_load_power_intent,
    save_intent,
)
from eprjphys.orchestration.patch_apply import (
    apply_patches_transactionally,
    build_recommended_rules,
    generate_patches_for_bundle,
)
from eprjphys.orchestration.rail_scan import (
    RailScanItem,
    RailScanReport,
    run_board_diff,
    scan_all_rails,
)
from eprjphys.orchestration.recheck import RecheckResult, render_comparison_html, run_recheck
from eprjphys.orchestration.stitching import (
    _stitch_metrics,
    _stitch_outputs,
    _stitch_payload,
    run_remedy_stitch,
    run_signal_coverage,
)
from eprjphys.orchestration.summaries import (
    _adaptive_summary,
    build_html_report_data,
    bundle_to_compact_dict,
)
from eprjphys.orchestration.what_if import (
    WhatIfResult,
    _coerce_what_if_patch,
    _default_via_span,
    inject_virtual_vias,
    run_what_if,
)
from eprjphys.patching.gate import GateOutcome, PatchGate
from eprjphys.patching.generator import (
    DowngradedRecommendation,
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.line_edits import LINE_KINDS, is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.patching.virtual_apply import VirtualPatchSummary, apply_patches_to_geometry
from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    DeviceJunctionTableRow,
    DiffPairTableRow,
    HotspotEntry,
    HtmlReportData,
    ImpedanceTableRow,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    render_interactive_html_report,
    write_interactive_html_report,
)
from eprjphys.result_cache import DEFAULT_CACHE_DIR, ResultCachePool
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.benchmark_reference import (
    evaluate_calibration_suite,
    load_reference_bundle_json,
    run_2r_junction_calibration,
    run_jlc_impedance_calibration,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.dc_types import dc_options
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.gnd_return import (
    GndNoiseIdentification,
    GndPortCache,
    GndReturnScanConfig,
    GndReturnScanResult,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.impedance import (
    BoardImpedanceReport,
    calculate_jlc_impedance,
    scan_board_impedance,
    solve_jlc_trace_width,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.safe_current_envelope import envelope_health, solve_safe_current_envelope
from eprjphys.solvers.stitch_progress import advance as stitch_advance
from eprjphys.solvers.stitch_progress import complete as stitch_complete
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    HeatSourceSpec,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents
from eprjphys.solvers.worker_runner import SolverWorkerError

_STAGES = (
    "common",
    "board_cache",
    "intent_io",
    "analysis",
    "comparison",
    "patch_apply",
    "summaries",
    "what_if",
    "recheck",
    "rail_scan",
    "commands",
    "gnd_scan",
    "integrity",
    "stitching",
)


class _PipelineModule(types.ModuleType):
    """Forward attribute replacement to the stage modules that use the name.

    Callers have long been able to replace a step with
    `setattr(eprjphys.pipeline, name, value)`. The stages bind their own references, so a
    replacement here must reach them too.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for stage in _STAGES:
            module = sys.modules[f"eprjphys.orchestration.{stage}"]
            if name in vars(module) and not name.startswith("__"):
                setattr(module, name, value)


sys.modules[__name__].__class__ = _PipelineModule

__all__ = [
    "BoardAnalysisBundle",
    "BoardGeometryCache",
    "RailScanItem",
    "RailScanReport",
    "RecheckResult",
    "WhatIfResult",
    "analyze_board",
    "apply_patches_transactionally",
    "build_before_after_comparison",
    "build_html_report_data",
    "bundle_metrics_dict",
    "bundle_to_compact_dict",
    "clear_gnd_scan_cache",
    "comparison_to_dict",
    "compute_geometry_hash",
    "extract_loop_drop_mv",
    "generate_patches_for_bundle",
    "get_board_cache",
    "get_cached_gnd_noise_scan",
    "identify_board_gnd_noise",
    "inject_virtual_vias",
    "inspect_rail_roles",
    "intent_from_dict",
    "intent_to_dict",
    "invalidate_board_cache",
    "layout_cache_inputs",
    "load_board_cached",
    "load_or_draft_intent",
    "render_comparison_html",
    "resolve_epcb2_file",
    "resolve_rail_inputs",
    "run_analyze",
    "run_bench",
    "run_board_analysis",
    "run_board_diff",
    "run_doctor",
    "run_draft_intent",
    "run_gnd_noise_scan",
    "run_impedance_scan",
    "run_patch",
    "run_recheck",
    "run_report",
    "run_validate",
    "run_what_if",
    "safe_load_power_intent",
    "save_intent",
    "scan_all_rails",
    "serialize_optional_solver_result",
    "solver_cache_inputs",
]

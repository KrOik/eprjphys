"""Unified orchestration and service layer for EprjPhys (CLI, HTTP Bridge, and MCP).

Clean-architecture dependency rule:
- Imports ONLY lower domain layers: `core`, `adapters`, `solvers`, `patching`, `report`.
- NEVER imports `eprjphys.server`, `eprjphys.mcp`, or `eprjphys.cli`.

The implementation lives in `eprjphys.orchestration`, one module per stage. This module
keeps every name that callers have been able to import from here.
"""

from __future__ import annotations

import sys
import types
from typing import Any

from eprjphys import __version__ as __version__
from eprjphys.adapters import load_board as load_board
from eprjphys.adapters.base import BoardAdapter as BoardAdapter
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli as inspect_lceda_cli
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter as LcedaCliAdapter,
)
from eprjphys.adapters.lceda_cli import (
    LcedaCliClient as LcedaCliClient,
)
from eprjphys.adapters.lceda_cli import (
    LcedaCliError as LcedaCliError,
)
from eprjphys.adapters.lceda_cli import (
    TransactionalPatchResult as TransactionalPatchResult,
)
from eprjphys.adapters.topology import (
    complete_rail_roles as complete_rail_roles,
)
from eprjphys.adapters.topology import (
    draft_project_intent as draft_project_intent,
)
from eprjphys.core.dc_precheck import (
    DCPrecheck as DCPrecheck,
)
from eprjphys.core.dc_precheck import (
    EnvelopePolicy as EnvelopePolicy,
)
from eprjphys.core.dc_precheck import (
    EnvelopeSpec as EnvelopeSpec,
)
from eprjphys.core.dc_precheck import (
    dc_grid as dc_grid,
)
from eprjphys.core.dc_precheck import (
    dc_reference as dc_reference,
)
from eprjphys.core.dc_precheck import (
    envelope_spec as envelope_spec,
)
from eprjphys.core.dc_precheck import (
    most_valuable_question as most_valuable_question,
)
from eprjphys.core.dc_precheck import (
    nominal_loads as nominal_loads,
)
from eprjphys.core.dc_precheck import (
    resolve_precheck as resolve_precheck,
)
from eprjphys.core.dc_precheck import (
    screening_options as screening_options,
)
from eprjphys.core.evidence import (
    compare_metrics as compare_metrics,
)
from eprjphys.core.evidence import (
    evidence_summary as evidence_summary,
)
from eprjphys.core.evidence import (
    parameter_sources as parameter_sources,
)
from eprjphys.core.evidence import (
    prediction_vs_actual as prediction_vs_actual,
)
from eprjphys.core.evidence import (
    rail_origins as rail_origins,
)
from eprjphys.core.intent import (
    DEFAULT_MAX_IR_DROP_MV as DEFAULT_MAX_IR_DROP_MV,
)
from eprjphys.core.intent import (
    UNIT_CURRENT_A as UNIT_CURRENT_A,
)
from eprjphys.core.intent import (
    DevicePowerIntent as DevicePowerIntent,
)
from eprjphys.core.intent import (
    PowerIntent as PowerIntent,
)
from eprjphys.core.intent import (
    PowerRailIntent as PowerRailIntent,
)
from eprjphys.core.intent import (
    draft_power_intent_from_board as draft_power_intent_from_board,
)
from eprjphys.core.intent import (
    draft_power_intent_from_netlist as draft_power_intent_from_netlist,
)
from eprjphys.core.intent import (
    dump_power_intent as dump_power_intent,
)
from eprjphys.core.intent import (
    is_ground_net_name as is_ground_net_name,
)
from eprjphys.core.intent import (
    load_power_intent as load_power_intent,
)
from eprjphys.core.intent import (
    pick_default_rail as pick_default_rail,
)
from eprjphys.core.ir import (
    BoardGeometry as BoardGeometry,
)
from eprjphys.core.ir import (
    CopperPolygon as CopperPolygon,
)
from eprjphys.core.ir import (
    Via as Via,
)
from eprjphys.core.ir import (
    layout_cache_inputs,
    solver_cache_inputs,
)
from eprjphys.core.net_classification import (
    require_assigned_net as require_assigned_net,
)
from eprjphys.core.net_classification import (
    signal_pin_roles as signal_pin_roles,
)
from eprjphys.core.net_classification import (
    summarize_unassigned_copper as summarize_unassigned_copper,
)
from eprjphys.core.payload import (
    PREC_A as PREC_A,
)
from eprjphys.core.payload import (
    PREC_DRC_MM as PREC_DRC_MM,
)
from eprjphys.core.payload import (
    PREC_J as PREC_J,
)
from eprjphys.core.payload import (
    PREC_MM as PREC_MM,
)
from eprjphys.core.payload import (
    PREC_MOHM as PREC_MOHM,
)
from eprjphys.core.payload import (
    PREC_MV as PREC_MV,
)
from eprjphys.core.payload import (
    PREC_PCT as PREC_PCT,
)
from eprjphys.core.payload import (
    PREC_RATIO as PREC_RATIO,
)
from eprjphys.core.payload import (
    PREC_TEMP_C as PREC_TEMP_C,
)
from eprjphys.core.payload import (
    PREC_V as PREC_V,
)
from eprjphys.core.payload import (
    PREC_W as PREC_W,
)
from eprjphys.core.payload import (
    canonical_digest as canonical_digest,
)
from eprjphys.core.payload import (
    compact_value as compact_value,
)
from eprjphys.core.payload import (
    crossing_sort_key as crossing_sort_key,
)
from eprjphys.core.payload import (
    dumps_canonical as dumps_canonical,
)
from eprjphys.core.payload import (
    dumps_canonical_yaml as dumps_canonical_yaml,
)
from eprjphys.core.payload import (
    hotspot_sort_key as hotspot_sort_key,
)
from eprjphys.core.payload import (
    normalize_path_str as normalize_path_str,
)
from eprjphys.core.payload import (
    quantize_float as quantize_float,
)
from eprjphys.core.payload import (
    sanitize_error_text as sanitize_error_text,
)
from eprjphys.core.payload import (
    thermal_hotspot_sort_key as thermal_hotspot_sort_key,
)
from eprjphys.core.payload import (
    truncate_top_n as truncate_top_n,
)
from eprjphys.core.payload import (
    via_sort_key as via_sort_key,
)
from eprjphys.core.performance_mode import (
    current_performance_budget as current_performance_budget,
)
from eprjphys.core.progressive import (
    current_progressive_tracker as current_progressive_tracker,
)
from eprjphys.core.stackup_presets import (
    apply_stackup_preset as apply_stackup_preset,
)
from eprjphys.core.stackup_presets import (
    detect_stackup_preset as detect_stackup_preset,
)
from eprjphys.core.stackup_presets import (
    list_stackup_presets as list_stackup_presets,
)
from eprjphys.core.units import MIL_TO_MM as MIL_TO_MM
from eprjphys.core.units import mm_to_m as mm_to_m
from eprjphys.core.units import oz_to_m as oz_to_m
from eprjphys.orchestration.analysis import (
    BoardAnalysisBundle,
    analyze_board,
    extract_loop_drop_mv,
    run_board_analysis,
    serialize_optional_solver_result,
)
from eprjphys.orchestration.board_cache import (
    BoardGeometryCache,
    compute_geometry_hash,
    get_board_cache,
    invalidate_board_cache,
    load_board_cached,
    resolve_epcb2_file,
)
from eprjphys.orchestration.board_cache import (
    compute_board_revision_fingerprint as compute_board_revision_fingerprint,
)
from eprjphys.orchestration.commands import (
    list_stackup_presets_summary as list_stackup_presets_summary,
)
from eprjphys.orchestration.commands import (
    run_analyze,
    run_bench,
    run_doctor,
    run_draft_intent,
    run_impedance_scan,
    run_patch,
    run_report,
    run_validate,
)
from eprjphys.orchestration.commands import (
    run_jlc_impedance_calc as run_jlc_impedance_calc,
)
from eprjphys.orchestration.commands import (
    run_layout_audit as run_layout_audit,
)
from eprjphys.orchestration.comparison import (
    build_before_after_comparison,
    bundle_metrics_dict,
    comparison_to_dict,
)
from eprjphys.orchestration.gnd_scan import (
    _GND_RETURN_SCAN_CACHE as _GND_RETURN_SCAN_CACHE,
)
from eprjphys.orchestration.gnd_scan import (
    clear_gnd_scan_cache,
    get_cached_gnd_noise_scan,
    identify_board_gnd_noise,
    run_gnd_noise_scan,
)
from eprjphys.orchestration.integrity import (
    preview_autofill as preview_autofill,
)
from eprjphys.orchestration.integrity import (
    preview_hydrate as preview_hydrate,
)
from eprjphys.orchestration.integrity import (
    run_hydrate as run_hydrate,
)
from eprjphys.orchestration.integrity import (
    run_integrity as run_integrity,
)
from eprjphys.orchestration.intent_io import (
    _read_yaml_extra_rail_fields as _read_yaml_extra_rail_fields,
)
from eprjphys.orchestration.intent_io import (
    inspect_rail_roles,
    intent_from_dict,
    intent_to_dict,
    load_or_draft_intent,
    resolve_rail_inputs,
    safe_load_power_intent,
    save_intent,
)
from eprjphys.orchestration.intent_io import (
    resolve_rail_inputs_with_provenance as resolve_rail_inputs_with_provenance,
)
from eprjphys.orchestration.patch_apply import (
    apply_patches_transactionally,
    generate_patches_for_bundle,
)
from eprjphys.orchestration.patch_apply import (
    build_recommended_rules as build_recommended_rules,
)
from eprjphys.orchestration.rail_scan import (
    RailScanItem,
    RailScanReport,
    run_board_diff,
    scan_all_rails,
)
from eprjphys.orchestration.recheck import RecheckResult, render_comparison_html, run_recheck
from eprjphys.orchestration.stitching import (
    run_remedy_stitch as run_remedy_stitch,
)
from eprjphys.orchestration.stitching import (
    run_signal_coverage as run_signal_coverage,
)
from eprjphys.orchestration.summaries import (
    build_html_report_data,
    bundle_to_compact_dict,
)
from eprjphys.orchestration.what_if import (
    WhatIfResult,
    inject_virtual_vias,
    run_what_if,
)
from eprjphys.orchestration.what_if import (
    _coerce_what_if_patch as _coerce_what_if_patch,
)
from eprjphys.patching.gate import GateOutcome as GateOutcome
from eprjphys.patching.gate import PatchGate as PatchGate
from eprjphys.patching.generator import (
    DowngradedRecommendation as DowngradedRecommendation,
)
from eprjphys.patching.generator import (
    IrDropHotspot as IrDropHotspot,
)
from eprjphys.patching.generator import (
    OverloadedViaSpec as OverloadedViaSpec,
)
from eprjphys.patching.generator import (
    PatchConstraints as PatchConstraints,
)
from eprjphys.patching.generator import (
    PatchGenerationResult as PatchGenerationResult,
)
from eprjphys.patching.generator import (
    generate_additive_patches as generate_additive_patches,
)
from eprjphys.patching.line_edits import LINE_KINDS as LINE_KINDS
from eprjphys.patching.line_edits import is_line_plan as is_line_plan
from eprjphys.patching.models import AdditivePatch as AdditivePatch
from eprjphys.patching.models import PatchKind as PatchKind
from eprjphys.patching.models import widening_disabled as widening_disabled
from eprjphys.patching.virtual_apply import (
    VirtualPatchSummary as VirtualPatchSummary,
)
from eprjphys.patching.virtual_apply import (
    apply_patches_to_geometry as apply_patches_to_geometry,
)
from eprjphys.report.board_diff import compute_board_diff as compute_board_diff
from eprjphys.report.board_diff import (
    render_board_diff_markdown as render_board_diff_markdown,
)
from eprjphys.report.html_report import (
    BeforeAfterComparison as BeforeAfterComparison,
)
from eprjphys.report.html_report import (
    DeviceJunctionTableRow as DeviceJunctionTableRow,
)
from eprjphys.report.html_report import (
    DiffPairTableRow as DiffPairTableRow,
)
from eprjphys.report.html_report import (
    HotspotEntry as HotspotEntry,
)
from eprjphys.report.html_report import (
    HtmlReportData as HtmlReportData,
)
from eprjphys.report.html_report import (
    ImpedanceTableRow as ImpedanceTableRow,
)
from eprjphys.report.html_report import (
    LayerFieldMap as LayerFieldMap,
)
from eprjphys.report.html_report import (
    PatchStatusEntry as PatchStatusEntry,
)
from eprjphys.report.html_report import (
    ReturnPathOverlay as ReturnPathOverlay,
)
from eprjphys.report.html_report import (
    ViaTableRow as ViaTableRow,
)
from eprjphys.report.html_report import (
    render_interactive_html_report as render_interactive_html_report,
)
from eprjphys.report.html_report import (
    write_interactive_html_report as write_interactive_html_report,
)
from eprjphys.result_cache import DEFAULT_CACHE_DIR as DEFAULT_CACHE_DIR
from eprjphys.result_cache import ResultCachePool as ResultCachePool
from eprjphys.solvers.analytical import trace_ir_drop_and_power as trace_ir_drop_and_power
from eprjphys.solvers.benchmark_reference import (
    evaluate_calibration_suite as evaluate_calibration_suite,
)
from eprjphys.solvers.benchmark_reference import (
    load_reference_bundle_json as load_reference_bundle_json,
)
from eprjphys.solvers.benchmark_reference import (
    run_2r_junction_calibration as run_2r_junction_calibration,
)
from eprjphys.solvers.benchmark_reference import (
    run_jlc_impedance_calibration as run_jlc_impedance_calibration,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid as solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import DcIr25DResult as DcIr25DResult
from eprjphys.solvers.dc_ir_25d import TerminalSpec as TerminalSpec
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board as solve_dc_ir_from_board
from eprjphys.solvers.dc_types import dc_options as dc_options
from eprjphys.solvers.electro_thermal import (
    solve_coupled_electro_thermal as solve_coupled_electro_thermal,
)
from eprjphys.solvers.gnd_return import (
    GndNoiseIdentification as GndNoiseIdentification,
)
from eprjphys.solvers.gnd_return import (
    GndPortCache as GndPortCache,
)
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig as GndReturnScanConfig,
)
from eprjphys.solvers.gnd_return import (
    GndReturnScanResult as GndReturnScanResult,
)
from eprjphys.solvers.gnd_return import (
    parse_gnd_scan_config as parse_gnd_scan_config,
)
from eprjphys.solvers.gnd_return import (
    solve_gnd_return_noise_scan as solve_gnd_return_noise_scan,
)
from eprjphys.solvers.impedance import (
    BoardImpedanceReport as BoardImpedanceReport,
)
from eprjphys.solvers.impedance import (
    calculate_jlc_impedance as calculate_jlc_impedance,
)
from eprjphys.solvers.impedance import (
    scan_board_impedance as scan_board_impedance,
)
from eprjphys.solvers.impedance import (
    solve_jlc_trace_width as solve_jlc_trace_width,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization as BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization as CachedDiscretization
from eprjphys.solvers.progressive_hooks import (
    check_solver_cancelled as check_solver_cancelled,
)
from eprjphys.solvers.progressive_hooks import (
    record_progress_hook as record_progress_hook,
)
from eprjphys.solvers.return_path import BoardReturnPathReport as BoardReturnPathReport
from eprjphys.solvers.return_path import (
    scan_board_return_paths as scan_board_return_paths,
)
from eprjphys.solvers.safe_current_envelope import envelope_health as envelope_health
from eprjphys.solvers.safe_current_envelope import (
    solve_safe_current_envelope as solve_safe_current_envelope,
)
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult as CoupledElectroThermal25DResult,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec as HeatSourceSpec,
)
from eprjphys.solvers.thermal_25d import (
    solve_coupled_electro_thermal_from_board as solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport as ViaCheckReport
from eprjphys.solvers.via_check import check_via_currents as check_via_currents
from eprjphys.solvers.worker_runner import SolverWorkerError as SolverWorkerError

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

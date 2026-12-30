# ruff: noqa: F401
"""Zero-dependency local CORS/PNA HTTP bridge for JLC EDA Pro 4.1+ extensions.

Backward-compatible facade re-exporting the modular `eprjphys.server.bridge`
subpackage. All existing imports, `server/__init__.py` lazy exports, and test
monkeypatches targeting `eprjphys.server.http_bridge` remain fully supported.
"""

from __future__ import annotations

import atexit
import base64
import binascii
import contextlib
import contextvars
import copy
import getpass
import hashlib
import importlib.util
import inspect
import io
import json
import math
import os
import pickle
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import uuid
import weakref
import zipfile
from collections import OrderedDict, deque
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import numpy as np
import yaml

import eprjphys.pipeline as _pipeline
import eprjphys.server.build_info as _build_info_mod
from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.adapters.jlc_schematic import (
    extract_pinout_from_eda_netlist,
    extract_project_pinout,
    extract_schematic_layout_snapshot,
    with_pcb_parity,
)
from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.adapters.lceda_cli import LcedaCliClient
from eprjphys.adapters.obj_mesh_loader import (
    ObjMeshExportRequiredError,
    resolve_obj_mesh_snapshot,
)
from eprjphys.adapters.topology import complete_rail_roles
from eprjphys.core.atomic_io import (  # noqa: F401
    atomic_write_bytes as _atomic_write_bytes,
)
from eprjphys.core.atomic_io import (  # noqa: F401
    atomic_write_json as _atomic_write_json,
)
from eprjphys.core.dc_precheck import (
    DCPrecheck,
    EnvelopePolicy,
    dc_reference,
    envelope_spec,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.envelope import (
    EnvelopeError,
    canonical_json_fingerprint,
    make_error_envelope,
    pack_envelope,
    sanitize_error_details,
    unpack_envelope,
)
from eprjphys.core.intent import (
    DEFAULT_MAX_IR_DROP_MV,
    UNIT_CURRENT_A,
    PowerIntent,
    draft_power_intent_from_board,
    is_ground_net_name,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.net_layers import NetLayerProfile, compute_board_net_layer_profiles
from eprjphys.core.observability import (
    ExecutionHistory,
    TimingCollector,
    activate_timing_collector,
    reset_timing_collector,
)
from eprjphys.core.ota_registry import (
    OtaValidationError,
    export_frontend_catalogs,
    get_active_ota_snapshot,
    get_ota_registry,
)
from eprjphys.core.payload import (
    PREC_A,
    PREC_GRID,
    PREC_J,
    PREC_MIL,
    PREC_MM,
    PREC_MV,
    PREC_PCT,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    dumps_canonical,
    quantize_float,
    sanitize_error_text,
)
from eprjphys.core.performance_mode import (
    PERFORMANCE_MODE_RATIO,
    PerformanceBudget,
    assess_large_project,
    compute_performance_budget,
    current_performance_budget,
    performance_budget_scope,
)
from eprjphys.core.pinout import (
    PinRecord,
    ProjectPinNetlist,
    build_project_pin_netlist,
    slice_pinout,
)
from eprjphys.core.schematic_ir import BBox, Component3DAnchor
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.telemetry import TelemetryTracker, bucket_count, get_telemetry_tracker
from eprjphys.core.topology import BoardTopology, extract_board_topology, topology_view
from eprjphys.core.units import MIL_TO_MM
from eprjphys.core.vault_crypto import (
    EphemeralSecretBox,
    HostVaultBinding,
    VaultDecryptionError,
    blind_cache_id,
    current_vault_key,
    hkdf_sha256,
    open_bytes,
    process_vault_key,
    seal_bytes,
    vault_key_fingerprint,
    vault_key_scope,
)
from eprjphys.core.watermark import (
    build_frontend_watermark_spec,
    seal_structured_dict,
)
from eprjphys.core.watermark import (
    build_payload as build_watermark_payload,
)
from eprjphys.demo import (
    DEMO_BOARD_FILENAME,
    DEMO_PCB_UUID,
    DEMO_PROJECT_KEY_SEED,
    DEMO_PROJECT_NAME,
    demo_board_bytes,
    demo_intent_text,
)
from eprjphys.naming import PCB_MCP_PATH, PCB_PROFILE
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.line_edits import LINE_KINDS, ROUTED_KINDS, is_line_plan, parse_routes
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.pipeline import (
    BoardAnalysisBundle,
    RailScanItem,
    RailScanReport,
    clear_gnd_scan_cache,
    compute_geometry_hash,
    generate_patches_for_bundle,
    identify_board_gnd_noise,
    inspect_rail_roles,
    intent_from_dict,
    intent_to_dict,
    layout_cache_inputs,
    load_or_draft_intent,
    render_comparison_html,
    run_board_analysis,
    run_board_diff,
    run_gnd_noise_scan,
    run_layout_audit,
    run_recheck,
    run_what_if,
    save_intent,
    scan_all_rails,
)
from eprjphys.pipeline import (  # noqa: F401
    bundle_metrics_dict as _bundle_metrics_dict,
)
from eprjphys.pipeline import (  # noqa: F401
    extract_loop_drop_mv as _extract_loop_drop_mv,
)
from eprjphys.pipeline import (  # noqa: F401
    safe_load_power_intent as _safe_load_power_intent,
)
from eprjphys.pipeline import (  # noqa: F401
    serialize_optional_solver_result as _serialize_optional_solver_result,
)
from eprjphys.report.board_view import build_pcb_scene
from eprjphys.report.rule_catalog import (
    IR_DROP_ERROR_PCT,
    IR_DROP_WARN_PCT,
    TEMP_ERROR_C,
    TEMP_RISE_ERROR_C,
    TEMP_RISE_WARN_C,
    TEMP_WARN_C,
    rule_catalog_as_dict,
    rule_limit_text,
    rule_why,
)
from eprjphys.report.summary import (
    SEVERITY_RANK,
    build_overall_assessment,
    describe_downgraded,
    describe_hotspot,
    describe_patch,
    describe_return_path,
    describe_via,
    grade_ir_drop,
    grade_temperature,
    layer_display_name,
    make_finding_id,
    translate_bridge_error,
)
from eprjphys.server.bridge import BRIDGE_SUBMODULES
from eprjphys.server.bridge.analysis import (
    _analysis_cache_record,
    _analysis_conditions,
    _analysis_revision,
    _AnalysisStream,
    _analyze_cached_board,
    _analyze_cached_board_with_headers,
    _build_analysis_cache_key,
    _build_provenance,
    _cached_gnd_scan,
    _compute_full_analysis_payload,
    _dc_plan,
    _dc_port_radius,
    _dc_scan_grid_key,
    _extract_phase3_request_options,
    _materialize_analysis_response,
    _parse_device_powers_from_req,
    _parse_optional_float_map,
    _provenance_source,
    _screening_context,
    _screening_limits,
    _working_revision,
)
from eprjphys.server.bridge.cache import (
    _ANALYSIS_DISK_COND,
    _ANALYSIS_DISK_INFLIGHT,
    _ANALYSIS_DISK_QUEUE,
    _ANALYSIS_DISK_THREAD,
    AnalysisCache,
    BoardCache,
    CachedBoardEntry,
    SolverDiskCache,
    _analysis_disk_worker_loop,
    _AuditCache,
    _cache_points,
    _deferred_layout_audit_stub,
    _enqueue_analysis_disk_write,
    _flush_analysis_disk_writes,
    _ImpedanceCache,
    _LayoutAuditCache,
    _replace_encrypted_cache,
    _restore_crossing,
    _restore_trace,
    _ReturnPathCache,
    _write_analysis_disk_file,
    resolve_cache_ttl_seconds,
)
from eprjphys.server.bridge.common import (
    _ALLOWED_ORIGIN_HOST_SUFFIXES,
    _BOARD_BOX,
    _CORS_ALLOW_HEADERS,
    _CORS_EXPOSE_HEADERS,
    _GATE_CHECK_ROUTES,
    _GND_FRAME_CACHE_MAX_SCANS,
    _GND_LAZY_FRAME_STRIP_KEYS,
    _IMPEDANCE_PREC_OHM,
    _IMPEDANCE_PREC_PS,
    _LOOPBACK_ORIGIN_HOSTS,
    _MCP_PATHS,
    _NATIVE_VIA_PATCH_KINDS,
    _VCS_CI_ROUTES,
    ALLOWED_EXTENSIONS,
    ALLOWED_ORIGINS_ENV,
    CACHE_ITEM_CAP,
    CACHE_SCHEMA_VERSION,
    DEFAULT_HOST,
    DEFAULT_IMPEDANCE_ER,
    DEFAULT_IMPEDANCE_TOL_PCT,
    DEFAULT_IMPEDANCE_TOP_N,
    DEFAULT_MAX_SKEW_PS,
    DEFAULT_PORT,
    DEFAULT_SE_TARGET_OHM,
    DEFAULT_ZOOM_HALF_SPAN_MIL,
    MAX_AMBIENT_TEMP_C,
    MAX_BODY_BYTES,
    MAX_CURRENT_A,
    MAX_DX_MM,
    MAX_HEATMAP_DIM,
    MAX_RECENT_TIMINGS,
    MAX_TOP_N,
    MAX_VOLTAGE_V,
    MIN_AMBIENT_TEMP_C,
    MIN_DX_MM,
    MIN_TOP_N,
    MM_TO_MIL,
    OTA_ROOT_ENV,
    VAULT_ACCESS_HINT,
    WORKSPACES_DIR_ENV,
    BoardTokenNotFoundError,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    VaultAccessDeniedError,
    _augment_peer_dict,
    _board_bbox_list,
    _coordinator_error_http_status,
    _default_disk_cache_dir,
    _extra_allowed_origins,
    _fast_dumps_canonical,
    _KeyLock,
    _lease_error_http_status,
    _mm_to_mil,
    _parse_bounded_int,
    _parse_finite_float,
    _parse_performance_mode_params,
    _parse_point_2d_mm,
    _project_readonly,
    _q0,
    _resolve_performance_mode,
    _round_pt,
    _sanitize_upload_filename,
    _solver_stack_status,
    _stamp_performance_metadata,
    _ttl_seconds,
    _vcs_opt_dict,
    _vcs_opt_str,
    _vcs_opt_str_list,
    _vcs_require_str,
    _vcs_resolve_path,
    _worker_error_http_status,
    _zoom_box_mil,
    has_non_simple_bridge_headers,
    is_null_origin_explicitly_allowed,
    is_opaque_null_origin,
    is_origin_allowed,
    load_or_create_local_vault_key,
)
from eprjphys.server.bridge.findings import (
    _FINDING_GUIDANCE_KEYS,
    _FINDING_PATCH_KINDS,
    _FINDING_PATCH_RADIUS_MM,
    _HOTSPOT_MERGE_RADIUS_MM,
    _LINE_KEYS,
    _append_manual_layout_findings,
    _audit_geometry_key,
    _bridge_constraints,
    _build_findings_list,
    _build_rule_thresholds,
    _call_with_thresholds,
    _compute_what_if_delta_metrics,
    _constraints_from_rule_overrides,
    _dedupe_findings_by_fix,
    _enrich_layout_findings_mil,
    _extract_layout_limit_overrides,
    _format_patches_payload,
    _generate_bridge_patches,
    _get_layout_limits_catalog,
    _guidance_fields,
    _hotspot_trace_key,
    _is_widen_patch_dict,
    _layout_input_hash,
    _link_findings_to_patches,
    _merge_nearby_hotspots,
    _parse_candidate_patch_dict,
    _patch_anchor_points,
    _patch_distance_mm,
    _rail_drop_finding,
    _rail_drop_insert_index,
    _return_feed_page,
    _return_feed_rows,
    _return_violations,
    _run_layout_audit_with_overrides,
)
from eprjphys.server.bridge.handler import _BridgeRequestHandler
from eprjphys.server.bridge.heatmaps import (
    _analysis_primary_layer,
    _build_heatmaps_payload,
    _build_heatmaps_payload_from_dicts,
    _diff_rule_code,
    _downsample_grid_2d,
    _drop_fields,
    _flatten_grid_rounded,
    _is_default_impedance_params,
    _json_grid_to_ndarray,
    _scan_board_impedance_cached,
    _select_default_gnd_frame_index,
    _serialize_diff_pair_check,
    _serialize_impedance_summary,
    _serialize_se_impedance_check,
)
from eprjphys.server.bridge.inspect import (
    _build_rails_payload,
    _inspect_board_bytes,
    _resolve_cached_rail_inputs,
    _unanalysable_reason,
)
from eprjphys.server.bridge.server import BridgeServer, create_bridge_server, run_bridge_server
from eprjphys.server.bridge.studies import (
    _build_what_if_model_scope,
    _format_pin_with_layer_zh,
    _parse_study_via_specs,
    _preview_dc_via,
    _preview_joint,
    _preview_return,
    _raise_explained_dc_preview_disconnect,
    _study_board,
    _study_copper_edits,
    _translate_dc_preview_rebuild_zh,
)
from eprjphys.server.bridge.vcs_helpers import (
    _vcs_compute_diff_bundle,
    _vcs_diff_provenance,
    _vcs_discover_intent_path,
    _vcs_discover_manifest_path,
    _vcs_ref_revision,
    _vcs_safe_checkout_name,
)
from eprjphys.server.bridge.worker import (
    _LARGE_BOARD_WORKER,
    _large_board_worker_blas_threads,
    _large_board_worker_creationflags,
    _large_board_worker_loop,
    _LargeBoardWorker,
    _outer_pool_max_workers,
    _pipe_read_exact,
    _subproc_extract_pinout,
)
from eprjphys.server.bridge.worker_analysis import (
    _analyze_cached_board_via_worker,
    _reconstruct_return_path_crossings,
    _reconstruct_via_currents,
)
from eprjphys.server.bridge.workspace import (
    _DEFERRED_BASELINE_MARKER,
    _GIT_REV_CACHE,
    _GIT_REV_CACHE_LOCK,
    _MANAGED_WORKSPACE_LOCK,
    _VOLATILE_PROJECT_JSON_KEYS,
    _WORKSPACE_NAME,
    _canonical_upload_digest,
    _default_owner_identity,
    _ensure_managed_baseline,
    _export_demo_board_copy,
    _fast_detect_git_revision,
    _has_git_ancestor,
    _has_managed_history,
    _load_intent_into_entry,
    _managed_dirs,
    _managed_project_key,
    _managed_workspaces_root,
    _matches_managed_upload,
    _prune_expired_managed_workspaces,
    _record_repair_trends,
    _remove_managed_workspace,
    _scope_intent_review,
    _snapshot_managed_repair,
    _strip_volatile_project_json,
    _sync_managed_workspace,
    _workspace_seed,
    _write_managed_file,
)
from eprjphys.server.broker_lease import BrokerLeaseManager, LeaseRoutingError, routing_context
from eprjphys.server.build_info import detect_git_revision, get_abi_fingerprint, get_build_info
from eprjphys.server.coordinator import CoordinatorError, RequestCoordinator
from eprjphys.server.daemon import (
    DAEMON_SERVICE_NAME,
    build_status_payload,
    validate_drain_request,
    validate_stop_request,
)
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.server.lifecycle import Lifecycle
from eprjphys.server.managed import Runtime, service
from eprjphys.server.ota import OTA_RESPONSE_HEADERS, OtaBundleStore, is_loopback_host
from eprjphys.server.ota_catalogs import (
    OTA_SYNC_URL_ENV,
    OtaCatalogStore,
    OtaCatalogStoreError,
    OtaRemoteSyncClient,
    OtaRemoteSyncConfig,
    verify_ota_pack_signature,
)
from eprjphys.server.ota_scheduler import (
    HostLoadProbe,
    OtaAutoUpdateConfig,
    OtaAutoUpdateScheduler,
)
from eprjphys.server.progressive_jobs import (
    ProgressiveJob,
    ProgressiveJobRegistry,
    job_stages,
    progressive_tracker_scope,
)
from eprjphys.server.release_trust import BuildTrustResult, get_runtime_build_trust
from eprjphys.server.result_pages import ResultPages
from importlib import import_module

_LAZY_EXPORTS = {
    "ChannelCache": "eprjphys.solvers.board_studies",
    "audit_collision_3d": "eprjphys.solvers.collision_3d",
    "run_copper_dfm": "eprjphys.solvers.copper_dfm",
    "CopperCellEdit": "eprjphys.solvers.copper_preview",
    "CachedDCIRModel": "eprjphys.solvers.dc_ir_25d",
    "DcIr25DResult": "eprjphys.solvers.dc_ir_25d",
    "ViaCurrentResult": "eprjphys.solvers.dc_ir_25d",
    "ViaSpec": "eprjphys.solvers.dc_ir_25d",
    "MountingCache": "eprjphys.solvers.decap_mounting",
    "run_declarative_assertions": "eprjphys.solvers.declarative_assertions",
    "run_electrical_audit": "eprjphys.solvers.electrical_audit",
    "RebuildRequiredError": "eprjphys.solvers.field_operator",
    "DcViaStudy": "eprjphys.solvers.field_whatif",
    "ReturnStudy": "eprjphys.solvers.field_whatif",
    "evaluate_whatif_local_roi": "eprjphys.solvers.field_whatif",
    "GndPortCache": "eprjphys.solvers.gnd_return",
    "parse_gnd_scan_config": "eprjphys.solvers.gnd_return",
    "BoardImpedanceReport": "eprjphys.solvers.impedance",
    "DiffPairCheck": "eprjphys.solvers.impedance",
    "ImpedanceTraceCheck": "eprjphys.solvers.impedance",
    "scan_board_impedance": "eprjphys.solvers.impedance",
    "LayoutCache": "eprjphys.solvers.layout_review",
    "CachedDiscretization": "eprjphys.solvers.operator_cache",
    "run_padcheck": "eprjphys.solvers.padcheck_2d",
    "board_geometry_to_dict": "eprjphys.solvers.plugin_contract",
    "BoardReturnPathCrossing": "eprjphys.solvers.return_path",
    "BoardReturnPathReport": "eprjphys.solvers.return_path",
    "ReturnPathCheckResult": "eprjphys.solvers.return_path",
    "ReturnPathIssueKind": "eprjphys.solvers.return_path",
    "SplitCrossing": "eprjphys.solvers.return_path",
    "scan_board_return_paths": "eprjphys.solvers.return_path",
    "AntipadVia": "eprjphys.solvers.return_voids",
    "envelope_health": "eprjphys.solvers.safe_current_envelope",
    "solve_safe_current_envelope": "eprjphys.solvers.safe_current_envelope",
    "CoupledElectroThermal25DResult": "eprjphys.solvers.thermal_25d",
    "solve_coupled_electro_thermal_from_board": "eprjphys.solvers.thermal_25d",
    "check_via_currents": "eprjphys.solvers.via_check",
    "PreparedBoard": "eprjphys.solvers.worker_frame",
    "SolverWorkerError": "eprjphys.solvers.worker_runner",
    "TerminableSolverRunner": "eprjphys.solvers.worker_runner",
    "current_cancel": "eprjphys.solvers.worker_runner",
    "current_deadline": "eprjphys.solvers.worker_runner",
    "validate_worker_timeout_ms": "eprjphys.solvers.worker_runner",
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        value = getattr(import_module(_LAZY_EXPORTS[name]), name)
        globals()[name] = value
        return value
    raise AttributeError(name)

from eprjphys.vcs.archive import extract_board_snapshot, materialized_board_path, read_board_bytes
from eprjphys.vcs.ci_runner import (
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
    run_ci_pipeline,
)
from eprjphys.vcs.lifecycle import (
    acknowledge_restore,
    capture_source,
    editor_source,
    guard_upload,
    read_fence,
    rebuilt_copper_summary,
    same_pcb_source,
    stable_pcb_headers,
    verified_reexport,
    workspace_lock,
)
from eprjphys.vcs.manifest import (
    default_manifest,
    generate_ci_workflow_templates,
    generate_starter_manifest,
    load_manifest,
    parse_manifest_dict,
    save_manifest,
    validate_manifest,
)
from eprjphys.vcs.metric_catalog import catalog_as_dict, conditions_hash
from eprjphys.vcs.semantic_diff import attach_physics_diff, compute_semantic_diff
from eprjphys.vcs.store import (
    HardwareRepo,
    IntegrityError,
    LockConflictError,
    ProtectedBranchError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)
from eprjphys.vcs.visual_diff import render_visual_diff_html

# Canonical telemetry & watermark contract routes/events exposed by the bridge.
TELEMETRY_INGEST_ROUTE: str = "/api/v1/telemetry/ingest"
TELEMETRY_CONFIG_ROUTE: str = "/api/v1/telemetry/config"
TELEMETRY_SUMMARY_ROUTE: str = "/api/v1/telemetry/summary"
TELEMETRY_REQUEST_EVENT: str = "bridge.request"
_TELEMETRY_WATERMARK_BUILDER = build_frontend_watermark_spec


class _HttpBridgeModule(types.ModuleType):
    """Forward monkeypatches on `eprjphys.server.http_bridge` to bridge submodules."""

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name.startswith("__"):
            return
        for sub in BRIDGE_SUBMODULES:
            module = sys.modules.get(f"eprjphys.server.bridge.{sub}")
            if module is not None and name in vars(module):
                setattr(module, name, value)


sys.modules[__name__].__class__ = _HttpBridgeModule

__all__ = [
    "ALLOWED_EXTENSIONS",
    "ALLOWED_ORIGINS_ENV",
    "AnalysisCache",
    "BoardCache",
    "BoardTokenNotFoundError",
    "BridgeServer",
    "BridgeValidationError",
    "CACHE_SCHEMA_VERSION",
    "CachedBoardEntry",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "LargeProjectConfirmRequiredError",
    "MAX_BODY_BYTES",
    "OTA_ROOT_ENV",
    "TELEMETRY_CONFIG_ROUTE",
    "TELEMETRY_INGEST_ROUTE",
    "TELEMETRY_REQUEST_EVENT",
    "TELEMETRY_SUMMARY_ROUTE",
    "VAULT_ACCESS_HINT",
    "VaultAccessDeniedError",
    "WORKSPACES_DIR_ENV",
    "create_bridge_server",
    "is_origin_allowed",
    "run_bridge_server",
]

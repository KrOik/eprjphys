"""Zero-dependency local CORS/PNA HTTP bridge for JLC EDA Pro 4.1+ extensions.

Binds by default to `127.0.0.1:49620` using Python stdlib `ThreadingHTTPServer`,
caches parsed `BoardGeometry` instances by SHA-256 `board_token` (plus canonical
`geometry_hash` independent of ZIP timestamps), caches per-board return-path scans
and solver analysis results across memory LRU + optional encrypted disk cache,
and integrates:
- Core analysis endpoints (`/health`, `/api/v1/inspect`, `/api/v1/analyze`,
  `/api/v1/cache/clear`).
- Daemon lifecycle endpoints (`GET /status`, `POST /control/stop`, `GET /health`).
- Multi-page broker lease & session endpoints (`/api/v1/sessions*`).
- Loopback-only OTA bundle distribution (`/ota/manifest`, `/ota/bundles/<sha>.js`).
- Optional JSON-RPC 2.0 MCP endpoints (`POST /mcp` and `/mcp/pcb-probes`) via `mcp_handler`.
- Local Hardware VCS, 2D Visual PCB Diff, and CI/CD Signoff endpoints
  (`/api/v1/vcs/*`, `/api/v1/ci/*`).
- Transparent `envelope_json` framing, zero-PII `ExecutionHistory` & `TimingCollector`
  diagnostics (`GET /api/v1/diagnostics`), `RequestCoordinator`, and optional
  terminable solver worker isolation (`TerminableSolverRunner`).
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
from typing import TYPE_CHECKING, Any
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
from eprjphys.core.telemetry import (
    TelemetryTracker,
    bucket_count,
    get_telemetry_tracker,
)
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
    _bundle_metrics_dict,
    _extract_loop_drop_mv,
    _safe_load_power_intent,
    _serialize_optional_solver_result,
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
from eprjphys.server.broker_lease import (
    BrokerLeaseManager,
    LeaseRoutingError,
    routing_context,
)
from eprjphys.server.build_info import detect_git_revision, get_abi_fingerprint, get_build_info
from eprjphys.server.coordinator import CoordinatorError, RequestCoordinator
from eprjphys.server.daemon import (
    DAEMON_SERVICE_NAME,
    build_status_payload,
    validate_drain_request,
    validate_stop_request,
)
from eprjphys.server.ota import (
    OTA_RESPONSE_HEADERS,
    OtaBundleStore,
    is_loopback_host,
)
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
from eprjphys.server.release_trust import BuildTrustResult, get_runtime_build_trust
from eprjphys.solvers.board_studies import ChannelCache
from eprjphys.solvers.collision_3d import audit_collision_3d
from eprjphys.solvers.copper_dfm import run_copper_dfm
from eprjphys.solvers.copper_preview import CopperCellEdit
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    DcIr25DResult,
    ViaCurrentResult,
    ViaSpec,
)
from eprjphys.solvers.decap_mounting import MountingCache
from eprjphys.solvers.declarative_assertions import run_declarative_assertions
from eprjphys.solvers.electrical_audit import run_electrical_audit
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.field_whatif import (
    DcViaStudy,
    ReturnStudy,
    evaluate_whatif_local_roi,
)
from eprjphys.solvers.gnd_return import GndPortCache, parse_gnd_scan_config
from eprjphys.solvers.impedance import (
    BoardImpedanceReport,
    DiffPairCheck,
    ImpedanceTraceCheck,
    scan_board_impedance,
)
from eprjphys.solvers.layout_review import LayoutCache
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.padcheck_2d import run_padcheck
from eprjphys.solvers.plugin_contract import board_geometry_to_dict
from eprjphys.solvers.return_path import (
    BoardReturnPathCrossing,
    BoardReturnPathReport,
    ReturnPathCheckResult,
    ReturnPathIssueKind,
    SplitCrossing,
    scan_board_return_paths,
)
from eprjphys.solvers.return_voids import AntipadVia
from eprjphys.solvers.safe_current_envelope import envelope_health, solve_safe_current_envelope
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import check_via_currents
from eprjphys.solvers.worker_frame import PreparedBoard
from eprjphys.solvers.worker_runner import (
    SolverWorkerError,
    TerminableSolverRunner,
    current_cancel,
    current_deadline,
    validate_worker_timeout_ms,
)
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
from eprjphys.vcs.semantic_diff import (
    attach_physics_diff,
    compute_semantic_diff,
)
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
    _atomic_write_bytes,
    _atomic_write_json,
)
from eprjphys.vcs.visual_diff import render_visual_diff_html

from .jobs import JobRejectedError, Scheduler
from .lifecycle import Lifecycle
from .managed import Runtime, service
from .progressive_jobs import (
    HAS_PROGRESSIVE_CORE,
    ProgressiveJob,
    ProgressiveJobRegistry,
    job_stages,
    progressive_tracker_scope,
)
from .result_pages import ResultPages

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from eprjphys.core.ir import BoardGeometry

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 49620
MAX_BODY_BYTES: int = 256 * 1024 * 1024  # 256 MiB
ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {".epro2", ".eprj3", ".epcb2", ".epru", ".kicad_pcb"}
)
MM_TO_MIL: float = 1.0 / MIL_TO_MM  # 39.37007874015748
DEFAULT_ZOOM_HALF_SPAN_MIL: float = 120.0
MAX_HEATMAP_DIM: int = 128
MAX_RECENT_TIMINGS: int = 64

OTA_ROOT_ENV: str = "EPRJPHYS_OTA_ROOT"
WORKSPACES_DIR_ENV: str = "EPRJPHYS_WORKSPACES_DIR"
ALLOWED_ORIGINS_ENV: str = "EPRJPHYS_ALLOWED_ORIGINS"

# Browser origins that may call the bridge. Requests without an ``Origin`` header (CLI, MCP
# proxy, curl, same-origin) are always allowed; any other web page is refused so a site the
# user happens to visit cannot drive the engine or write files through it.
_ALLOWED_ORIGIN_HOST_SUFFIXES: tuple[str, ...] = ("lceda.cn", "easyeda.com", "jlceda.cn")
_LOOPBACK_ORIGIN_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})


def _extra_allowed_origins() -> frozenset[str]:
    raw = os.environ.get(ALLOWED_ORIGINS_ENV, "")
    return frozenset(item.strip().rstrip("/").lower() for item in raw.split(",") if item.strip())


def is_origin_allowed(origin: str | None) -> bool:
    """Return True if a request carrying ``Origin: <origin>`` may use the bridge."""
    if origin is None:
        return True
    value = origin.strip()
    if not value:
        return True
    lowered = value.rstrip("/").lower()
    # Sandboxed / file-backed host iframes send the opaque origin "null".
    if lowered == "null":
        return True
    if lowered in _extra_allowed_origins():
        return True
    try:
        parsed = urlparse(lowered)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        # Non-web origins (desktop-app custom protocols, file-backed views) cannot be forged
        # by an ordinary web page, so they are not a drive-by risk.
        return bool(parsed.scheme)
    if (
        not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.path or parsed.params or parsed.query or parsed.fragment
    ):
        return False
    host = parsed.hostname
    if host in _LOOPBACK_ORIGIN_HOSTS:
        return True
    if parsed.scheme != "https":
        return False
    return any(host == sfx or host.endswith("." + sfx) for sfx in _ALLOWED_ORIGIN_HOST_SUFFIXES)


_CORS_ALLOW_HEADERS: str = (
    "Content-Type, X-Filename, X-Force-Refresh, X-EprjPhys-Client-Id, X-EprjPhys-Build-Stamp, "
    "X-EprjPhys-Document-Uuid, X-EprjPhys-Expose-Raw, X-EprjPhys-Envelope, "
    "X-EprjPhys-Target-Client-Id, X-EprjPhys-Target-Document-Uuid, X-Request-Id, "
    "X-EprjPhys-Vault-Key, X-EprjPhys-Host-Eda-Version, X-EprjPhys-Instance-Id"
)
_CORS_EXPOSE_HEADERS: str = (
    "X-EprjPhys-Elapsed-Ms, X-EprjPhys-Compute-Ms, X-EprjPhys-Cache-Age-S, X-EprjPhys-Computed-At"
)

MIN_DX_MM: float = 0.05
MAX_DX_MM: float = 5.0
MIN_TOP_N: int = 1
MAX_TOP_N: int = 200
MAX_VOLTAGE_V: float = 1000.0
MAX_CURRENT_A: float = 1000.0
MIN_AMBIENT_TEMP_C: float = -50.0
MAX_AMBIENT_TEMP_C: float = 200.0
CACHE_ITEM_CAP: int = 200
# Earlier audits and analysis payloads could place thermal vias outside the
# board outline or off same-net copper before board-edge and landing checks.
CACHE_SCHEMA_VERSION: str = f"{__version__}:bridge_v12"

DEFAULT_IMPEDANCE_ER: float = 4.2
DEFAULT_SE_TARGET_OHM: float = 50.0
DEFAULT_IMPEDANCE_TOL_PCT: float = 10.0
DEFAULT_MAX_SKEW_PS: float = 15.0
DEFAULT_IMPEDANCE_TOP_N: int = 20
_IMPEDANCE_PREC_OHM: int = 3
_IMPEDANCE_PREC_PS: int = 3

_NATIVE_VIA_PATCH_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
    }
)

_GATE_CHECK_ROUTES: frozenset[str] = frozenset(
    {
        "/api/v1/gate/padcheck",
        "/api/v1/gate/dfm",
        "/api/v1/gate/collision",
        "/api/v1/gate/assertions",
        "/api/v1/gate/electrical",
    }
)

_VCS_CI_ROUTES: frozenset[str] = frozenset(
    {
        "/api/v1/vcs/init",
        "/api/v1/vcs/status",
        "/api/v1/vcs/log",
        "/api/v1/vcs/commit",
        "/api/v1/vcs/branches",
        "/api/v1/vcs/tags",
        "/api/v1/vcs/checkout",
        "/api/v1/vcs/revision",
        "/api/v1/vcs/locks",
        "/api/v1/vcs/diff",
        "/api/v1/vcs/visual-diff",
        "/api/v1/vcs/ledger",
        "/api/v1/ci/run",
        "/api/v1/ci/templates",
        "/api/v1/ci/manifest/read",
        "/api/v1/ci/manifest/save",
    }
)


class BoardTokenNotFoundError(KeyError):
    """Raised when an unknown or LRU-evicted board_token is requested."""


class LargeProjectConfirmRequiredError(Exception):
    """Raised when a large-project solve requires explicit user confirmation."""

    def __init__(
        self,
        large_project: dict[str, Any],
        host_perf_profile: dict[str, Any],
    ) -> None:
        super().__init__("Large project requires explicit performance-mode confirmation.")
        self.large_project = large_project
        self.host_perf_profile = host_perf_profile


def _project_readonly(path: str, data: Mapping[str, Any]) -> bool:
    if path == "/api/v1/ci/run":
        return not (data.get("out_dir") or data.get("write_visual_diff"))
    if path == "/api/v1/vcs/visual-diff":
        return not data.get("out_path")
    if path in {"/api/v1/vcs/branches", "/api/v1/vcs/tags", "/api/v1/vcs/locks"}:
        return data.get("action", "list") == "list"
    if path == "/api/v1/vcs/ledger":
        return data.get("action", "ledger") in ("ledger", "experiments")
    return path in {
        "/api/v1/vcs/status", "/api/v1/vcs/log", "/api/v1/vcs/diff", "/api/v1/ci/manifest/read"
    }


def _parse_performance_mode_params(data: Mapping[str, Any]) -> tuple[bool, float]:
    perf_enabled = bool(data.get("performance_mode", False))
    raw_ratio = data.get("resource_budget_ratio", PERFORMANCE_MODE_RATIO)
    try:
        ratio = float(raw_ratio)
        if not math.isfinite(ratio):
            ratio = PERFORMANCE_MODE_RATIO
    except (TypeError, ValueError):
        ratio = PERFORMANCE_MODE_RATIO
    ratio = min(PERFORMANCE_MODE_RATIO, max(0.5, ratio))
    return perf_enabled, ratio


def _resolve_performance_mode(
    data: Mapping[str, Any],
    board: BoardGeometry | None = None,
    *,
    dx_mm: float = 0.5,
) -> tuple[bool, float]:
    perf_enabled, perf_ratio = _parse_performance_mode_params(data)
    if (
        bool(data.get("require_large_project_confirm", False))
        and not perf_enabled
        and board is not None
    ):
        bbox_list = _board_bbox_list(board)
        assessment = assess_large_project(board, bbox_mm=bbox_list, dx_mm=dx_mm)
        if assessment.is_large:
            profile = compute_performance_budget(
                PERFORMANCE_MODE_RATIO, enabled=True
            ).to_public_dict()
            raise LargeProjectConfirmRequiredError(assessment.to_dict(), profile)
    return perf_enabled, perf_ratio


def _stamp_performance_metadata(
    payload: dict[str, Any],
    perf_budget: PerformanceBudget | None,
) -> None:
    if perf_budget is None or not perf_budget.enabled:
        return
    budget_dict = perf_budget.to_public_dict()
    payload["performance_mode"] = True
    payload["performance_budget"] = budget_dict
    summary = payload.get("summary")
    if isinstance(summary, dict):
        summary["performance_mode"] = True


class BridgeValidationError(ValueError):
    """Client input validation error with optional friendly Chinese metadata."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_PARAM",
        user_title: str | None = None,
        user_message: str | None = None,
        hints: list[str] | None = None,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.user_title = user_title
        self.user_message = user_message
        self.hints = hints
        self.recoverable = recoverable


class _KeyLock:
    """Weak-referenceable lock wrapper for per-cache-key single-flight deduplication."""

    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.Lock()


_BOARD_BOX = EphemeralSecretBox()


VAULT_ACCESS_HINT = (
    "Vault access denied. Use the same X-EprjPhys-Vault-Key as the original request "
    "(omit it for the local vault), or inspect the board again in the current vault."
)


class VaultAccessDeniedError(PermissionError):
    def __init__(self) -> None:
        super().__init__(VAULT_ACCESS_HINT)


@dataclass(slots=True)
class CachedBoardEntry:
    board_token: str
    filename: str
    board: BoardGeometry
    intent: PowerIntent
    geometry_hash: str = ""
    _sealed_raw: bytes | None = field(default=None, repr=False)
    vault_fingerprint: str = field(default_factory=vault_key_fingerprint)
    last_access: float = field(default_factory=time.monotonic)
    analysis_history: list[dict] = field(default_factory=list)

    @property
    def raw_bytes(self) -> bytes | None:
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        return (
            _BOARD_BOX.open(self._sealed_raw, aad=self.board_token.encode())
            if self._sealed_raw
            else None
        )

    project_uuid: str | None = None
    document_uuid: str | None = None
    workspace_error: str | None = None
    workspace_error_detail: str | None = None
    project_name: str | None = None
    workspace_seed: str | None = None
    managed_workspace_root: str | None = None
    managed_board_path: str | None = None
    managed_source_sha256: str | None = None
    pending_board_path: str | None = None
    extra_rail_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    intent_path: str | None = None
    draft_intent: PowerIntent | None = None
    intent_source: str = "auto_draft"
    last_bundles: dict[str, BoardAnalysisBundle] = field(default_factory=dict)
    last_patches: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    discretizations: OrderedDict[tuple[float, int], CachedDiscretization] = field(
        default_factory=OrderedDict, repr=False
    )
    _grid_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    grid_hits: int = 0
    grid_misses: int = 0
    dc_via_studies: dict[str, DcViaStudy] = field(default_factory=dict)
    return_studies: dict[str, ReturnStudy] = field(default_factory=dict)
    study_lock: threading.Lock = field(default_factory=threading.Lock)
    stitch_previews: OrderedDict = field(default_factory=OrderedDict, repr=False)
    stitch_fields: OrderedDict = field(default_factory=OrderedDict, repr=False)
    rail_solves: OrderedDict[str, tuple[BoardAnalysisBundle, list[dict[str, Any]]]] = field(
        default_factory=OrderedDict, repr=False
    )
    rp_violations_cache: OrderedDict[str, list[dict[str, Any]]] = field(
        default_factory=OrderedDict, repr=False
    )
    impedance_summary_cache: OrderedDict[str, dict[str, Any]] = field(
        default_factory=OrderedDict, repr=False
    )
    rail_scan_cache: OrderedDict[str, dict[str, Any]] = field(
        default_factory=OrderedDict, repr=False
    )
    last_inspect_payload: dict[str, Any] | None = field(default=None, repr=False)
    last_analysis_payload: dict[str, Any] | None = field(default=None, repr=False)
    last_rp_crossings: list[dict[str, Any]] = field(default_factory=list, repr=False)
    _rail_cache_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _rail_epoch: float = field(default_factory=time.monotonic, repr=False)
    port_cache: GndPortCache = field(default_factory=GndPortCache, repr=False)
    mountings: MountingCache = field(default_factory=MountingCache, repr=False)
    channels: ChannelCache = field(default_factory=ChannelCache, repr=False)
    layout_review: LayoutCache = field(default_factory=LayoutCache, repr=False)
    _scene_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _scene: dict | None = field(default=None, repr=False)
    _pins_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _pins: ProjectPinNetlist | None = field(default=None, repr=False)
    _parity_pins: ProjectPinNetlist | None = field(default=None, repr=False)
    _live_pins: tuple | None = field(default=None, repr=False)
    source_sha256: str = field(default="", repr=False)

    def live_pins(self, project, netlist):
        """Share the latest EDA netlist across topology queries and pin exports."""
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        key = project, hashlib.sha256(json.dumps(netlist, sort_keys=True).encode()).digest()
        with self._pins_lock:
            if not self._live_pins or self._live_pins[0] != key:
                self._live_pins = key, extract_pinout_from_eda_netlist(
                    netlist, project_name=project
                )
            return self._live_pins[1]

    def pcb_scene(self):
        with self._scene_lock:
            if self._scene is None:
                self._scene = build_pcb_scene(self.board)
            return self._scene

    def archive_pins(self, project: str, *, parity: bool = False) -> ProjectPinNetlist:
        # Only the sealed upload belongs to this immutable snapshot. Managed
        # files may change on disk, and live EDA netlists are separate inputs.
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        if self._sealed_raw is None:
            source = Path(self.managed_board_path) if self.managed_board_path else b""
            return extract_project_pinout(
                source, filename=self.filename, project_name=project,
                include_pcb_parity=parity, board=self.board,
            )
        with self._pins_lock:
            if self._pins is None or self._pins.project_name != project:
                self._pins = extract_project_pinout(
                    self.raw_bytes, filename=self.filename, project_name=project,
                    include_pcb_parity=False, board=self.board,
                )
                self._parity_pins = None
            if not parity:
                return self._pins
            if self._parity_pins is None:
                self._parity_pins = with_pcb_parity(self._pins, self.board)
            return self._parity_pins

    def expire_rail_results(self, ttl: float) -> None:
        # Bound the lifetime of in-process intermediate results as well; a
        # freshly missed AnalysisCache must not serve expired rail sub-solves.
        with self._rail_cache_lock:
            now = time.monotonic()
            if now - self._rail_epoch >= ttl:
                self.rail_solves.clear()
                self.impedance_summary_cache.clear()
                self.rp_violations_cache.clear()
                self.last_rp_crossings = []
                self._rail_epoch = now

    _net_layer_profiles: dict[str, NetLayerProfile] | None = field(
        default=None, init=False, repr=False
    )

    @property
    def net_layer_profiles(self) -> dict[str, NetLayerProfile]:
        """Share the geometry-only pass across inspect, rail switches and worker results."""
        with self._rail_cache_lock:
            if self._net_layer_profiles is None:
                self._net_layer_profiles = compute_board_net_layer_profiles(self.board)
            return self._net_layer_profiles

    def get_discretization(
        self, dx_mm: float, max_grid_cells: int = 500_000, *, preset: str | None = None
    ) -> CachedDiscretization:
        """Look up by requested pitch and effective cap, never by pitch alone."""
        key = float(dx_mm), int(max_grid_cells)
        board = apply_stackup_preset(self.board, preset) if preset else self.board
        with self._grid_lock:
            grid = self.discretizations.get(key)
            if grid is not None:
                try:
                    grid.check_board(board)
                except ValueError:
                    # A changed stack-up or board invalidates the entire graph family.
                    del self.discretizations[key]
                else:
                    self.grid_hits += 1
                    self.discretizations.move_to_end(key)
                    return grid
            self.grid_misses += 1
            grid = CachedDiscretization(board, *key)
            self.discretizations[key] = grid
            while len(self.discretizations) > 3:
                self.discretizations.popitem(last=False)
            return grid

    def power_grid(self, dx_mm: float, limit: int = 500_000, *, intent=None):
        budget = current_performance_budget()
        if budget is not None:
            limit = max(limit, budget.max_grid_cells)
        preset = (intent or self.intent).stackup_preset
        return self.get_discretization(dx_mm, limit, preset=preset)

    def clear_operators(self) -> int:
        self.port_cache = GndPortCache()
        self.mountings = MountingCache()
        self.channels = ChannelCache()
        self.layout_review = LayoutCache()
        with self._scene_lock:
            self._scene = None
        with self._pins_lock:
            self._pins = self._parity_pins = self._live_pins = None
        # Match the study -> grid lock order used by the interactive previews.
        # Drop references; a running solve still owns its immutable snapshot.
        with self._rail_cache_lock:
            self.rail_solves.clear()
            self._net_layer_profiles = None
            self.rail_scan_cache.clear()
            self.rp_violations_cache.clear()
            self.last_rp_crossings = []
            self.impedance_summary_cache.clear()
        with self.study_lock, self._grid_lock:
            self.dc_via_studies.clear()
            self.return_studies.clear()
            count = len(self.discretizations)
            self.discretizations.clear()
            return count


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _round_pt(pt: tuple[float, float]) -> list[float]:
    return [_q0(pt[0], 5), _q0(pt[1], 5)]


class BoardCache:
    """Thread-safe in-memory LRU cache of parsed boards keyed by SHA-256 token."""

    def __init__(self, max_entries: int = 8) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, CachedBoardEntry] = OrderedDict()
        self._saved_intents: dict[
            tuple[str, str], tuple[PowerIntent, dict[str, dict[str, Any]], str | None]
        ] = {}

    def remember_saved_intent(
        self,
        seed: str | None,
        intent: PowerIntent,
        extra_rail_fields: Mapping[str, Mapping[str, Any]] | None,
        intent_path: str | None,
    ) -> None:
        if not seed:
            return
        copied_extra = {str(k): dict(v) for k, v in (extra_rail_fields or {}).items()}
        with self._lock:
            self._saved_intents[(vault_key_fingerprint(), seed)] = (
                intent,
                copied_extra,
                intent_path,
            )

    def get_saved_intent(
        self, seed: str | None
    ) -> tuple[PowerIntent, dict[str, dict[str, Any]], str | None] | None:
        if not seed:
            return None
        with self._lock:
            saved = self._saved_intents.get((vault_key_fingerprint(), seed))
            if saved is None:
                return None
            return saved[0], {k: dict(v) for k, v in saved[1].items()}, saved[2]

    def get(self, token: str) -> CachedBoardEntry | None:
        with self._lock:
            entry = self._entries.get(token)
            if entry and entry.vault_fingerprint != vault_key_fingerprint():
                raise VaultAccessDeniedError()
            if entry is not None:
                entry.last_access = time.monotonic()
                self._entries.move_to_end(token)
            return entry

    def latest(
        self,
        *,
        board_token: str | None = None,
        document_uuid: str | None = None,
        project_uuid: str | None = None,
    ) -> CachedBoardEntry | None:
        """Return the matching or most recently accessed cached board for this vault."""
        owner = vault_key_fingerprint()
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry.vault_fingerprint != owner:
                    continue
                if board_token and entry.board_token != board_token:
                    continue
                if document_uuid and entry.document_uuid != document_uuid:
                    continue
                if project_uuid and entry.project_uuid != project_uuid:
                    continue
                entry.last_access = time.monotonic()
                if board_token:
                    self._entries.move_to_end(board_token)
                return entry
            return None

    def workbench_entries(self):
        owner = vault_key_fingerprint()
        with self._lock:
            return [entry for entry in reversed(self._entries.values())
                    if entry.vault_fingerprint == owner and entry.last_inspect_payload]

    def put(self, entry: CachedBoardEntry) -> None:
        with self._lock:
            replaced = self._entries.get(entry.board_token)
            self._entries[entry.board_token] = entry
            self._entries.move_to_end(entry.board_token)
            if len(self._entries) > self._max_entries:
                _, replaced = self._entries.popitem(last=False)
        if replaced is not None and replaced is not entry:
            replaced.clear_operators()

    def clear(
        self,
        *,
        board_token: str | None = None,
        geometry_hash: str | None = None,
    ) -> int:
        with self._lock:
            removed = []
            for tok in list(self._entries):
                entry = self._entries[tok]
                if entry.vault_fingerprint != vault_key_fingerprint():
                    continue
                if (
                    (board_token is None and geometry_hash is None)
                    or tok == board_token
                    or (geometry_hash is not None and entry.geometry_hash == geometry_hash)
                ):
                    removed.append(self._entries.pop(tok))
            if board_token is None and geometry_hash is None:
                owner = vault_key_fingerprint()
                for key in list(self._saved_intents):
                    if key[0] == owner:
                        del self._saved_intents[key]
        for entry in removed:
            entry.clear_operators()
        return len(removed)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class _AuditCache:
    """Store only solver data, never Python objects, spatial indexes or executable pickles."""

    _namespace: str
    _capacity = 16

    def __init__(
        self,
        max_entries: int | None = None,
        *,
        cache_dir: Path | str | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        self._ttl = resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        self._cache = SolverDiskCache(
            self._namespace,
            max_entries=self._capacity if max_entries is None else max(1, int(max_entries)),
            cache_dir=cache_dir,
            ttl_seconds=self._ttl,
            schema_version=CACHE_SCHEMA_VERSION,
        )

    def clear(self, geometry_hash: str | None = None) -> int:
        return self._cache.clear(geometry_hash=geometry_hash)

    def flush(self, timeout: float = 10.0) -> bool:
        return self._cache.flush(timeout=timeout)

    def stats(self) -> dict[str, Any]:
        return self._cache.stats()

    def __len__(self) -> int:
        return self.stats()["entries"]


def _cache_points(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    """Restore typed coordinates/tuples from a JSON wire record without mutating the LRU."""
    return {**row, **{k: tuple(row[k]) for k in keys}}


def _restore_crossing(row: dict[str, Any]) -> BoardReturnPathCrossing:
    values = _cache_points(
        row, "start_mm", "end_mm", "suggested_stitching_via_mm", "reference_layers_checked"
    )
    values["kind"] = ReturnPathIssueKind(values["kind"])
    values["antipad_vias"] = tuple(AntipadVia(**v) for v in row.get("antipad_vias", ()))
    return BoardReturnPathCrossing(**values)


def _restore_trace(row: dict[str, Any]) -> ReturnPathCheckResult:
    splits = [
        SplitCrossing(**_cache_points(c, "start_mm", "end_mm", "suggested_stitching_via_mm"))
        for c in row["crossings"]
    ]
    return ReturnPathCheckResult(**{**row, "crossings": splits})


class _ReturnPathCache(_AuditCache):
    _namespace = "return_path"

    def get(self, geometry_hash: str) -> BoardReturnPathReport | None:
        data, _ = self._cache.get(geometry_hash)
        if data is None:
            return None
        try:
            return BoardReturnPathReport(
                board_name=data["board_name"],
                scanned_nets=data["scanned_nets"],
                screened_via_escapes=int(data.get("screened_via_escapes", 0)),
                trace_results=[_restore_trace(t) for t in data["trace_results"]],
                crossings=[_restore_crossing(c) for c in data["crossings"]],
                layer_transitions=[_restore_crossing(c) for c in data["layer_transitions"]],
                reference_layer_map={k: tuple(v) for k, v in data["reference_layer_map"].items()},
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def put(self, geometry_hash: str, report: BoardReturnPathReport) -> None:
        # via_audit is an InitVar: its live board/GEOS indexes are neither portable
        # nor needed by the report. Patch verification rebuilds those on demand.
        self._cache.put(
            geometry_hash, asdict(report), geometry_hash=geometry_hash.partition(":")[0]
        )


class _ImpedanceCache(_AuditCache):
    _namespace = "impedance"

    def get(self, geometry_hash: str) -> BoardImpedanceReport | None:
        data, _ = self._cache.get(geometry_hash)
        if data is None:
            return None
        try:
            data["single_ended_checks"] = [
                ImpedanceTraceCheck(**_cache_points(c, "worst_point_mm"))
                for c in data["single_ended_checks"]
            ]
            data["diff_pair_checks"] = [
                DiffPairCheck(**_cache_points(c, "worst_point_mm"))
                for c in data["diff_pair_checks"]
            ]
            return BoardImpedanceReport(**data)
        except (KeyError, TypeError, ValueError):
            return None

    def put(self, geometry_hash: str, report: BoardImpedanceReport) -> None:
        self._cache.put(
            geometry_hash, asdict(report), geometry_hash=geometry_hash.partition(":")[0]
        )


def _deferred_layout_audit_stub() -> dict[str, Any]:
    return {
        "finding_count": 0,
        "findings": [],
        "omitted": 0,
        "decoupling_loops": [],
        "loops_omitted": 0,
        "skipped": {},
        "checked": {},
        "deferred": True,
    }


class _LayoutAuditCache(_AuditCache):
    _namespace = "layout_audit"
    _capacity = 32

    @staticmethod
    def _key(geometry_hash: str, layout_input_hash: str, overrides_fp: str) -> str:
        return canonical_json_fingerprint([geometry_hash, layout_input_hash, overrides_fp])

    def get(
        self,
        geometry_hash: str,
        layout_input_hash: str,
        overrides_fp: str = "",
    ) -> dict[str, Any] | None:
        data, _ = self._cache.get(self._key(geometry_hash, layout_input_hash, overrides_fp))
        return data

    def put(
        self,
        geometry_hash: str,
        layout_input_hash: str,
        overrides_fp: str,
        report: dict[str, Any],
    ) -> None:
        self._cache.put(
            self._key(geometry_hash, layout_input_hash, overrides_fp),
            report,
            geometry_hash=geometry_hash,
        )


def _fast_dumps_canonical(payload: Any) -> str:
    """Fast C-path equivalent to `dumps_canonical` with exact fallback on non-standard values."""
    try:
        raw = json.dumps(
            payload,
            separators=(",", ":"),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        if "-0.0" not in raw:
            return raw
    except (TypeError, ValueError):
        pass
    return dumps_canonical(payload)


_ANALYSIS_DISK_COND = threading.Condition()
_ANALYSIS_DISK_QUEUE: queue.Queue[
    tuple[Path, Path, str, dict[str, Any], bytes, AnalysisCache] | None
] = queue.Queue()
_ANALYSIS_DISK_INFLIGHT: dict[Path, int] = {}
_ANALYSIS_DISK_THREAD: threading.Thread | None = None


def _replace_encrypted_cache(path: Path, sealed: bytes) -> None:
    tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_bytes(sealed)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _write_analysis_disk_file(
    disk_path: Path,
    cache_key: str,
    entry: dict[str, Any],
    vault_key: bytes,
) -> bool:
    try:
        index = seal_bytes(
            vault_key,
            cache_key.encode().ljust(64),
            aad=disk_path.stem.encode(),
            context=b"cache-index",
        )
        data = seal_bytes(
            vault_key,
            _fast_dumps_canonical(entry).encode(),
            aad=cache_key.encode(),
            context=b"analysis-cache",
        )
        _replace_encrypted_cache(disk_path, index + data)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _analysis_disk_worker_loop() -> None:
    while True:
        item = _ANALYSIS_DISK_QUEUE.get()
        if item is None:
            return
        dir_key, disk_path, cache_key, entry, vault_key, cache_obj = item
        try:
            with vault_key_scope(vault_key):
                if cache_obj._write_disk_file(disk_path, cache_key, entry, vault_key):
                    with cache_obj._lock:
                        cache_obj._prune_disk_locked()
        finally:
            with _ANALYSIS_DISK_COND:
                rem = _ANALYSIS_DISK_INFLIGHT.get(dir_key, 1) - 1
                if rem <= 0:
                    _ANALYSIS_DISK_INFLIGHT.pop(dir_key, None)
                else:
                    _ANALYSIS_DISK_INFLIGHT[dir_key] = rem
                _ANALYSIS_DISK_COND.notify_all()


def _enqueue_analysis_disk_write(
    cache_obj: AnalysisCache,
    disk_path: Path,
    cache_key: str,
    entry: dict[str, Any],
    vault_key: bytes,
) -> None:
    global _ANALYSIS_DISK_THREAD
    with contextlib.suppress(OSError):
        dir_key = disk_path.parent.resolve()
        with _ANALYSIS_DISK_COND:
            _ANALYSIS_DISK_INFLIGHT[dir_key] = _ANALYSIS_DISK_INFLIGHT.get(dir_key, 0) + 1
            if _ANALYSIS_DISK_THREAD is None or not _ANALYSIS_DISK_THREAD.is_alive():
                _ANALYSIS_DISK_THREAD = threading.Thread(
                    target=_analysis_disk_worker_loop,
                    name="eprjphys-analysis-disk-writer",
                    daemon=True,
                )
                _ANALYSIS_DISK_THREAD.start()
        _ANALYSIS_DISK_QUEUE.put((dir_key, disk_path, cache_key, entry, vault_key, cache_obj))


def _flush_analysis_disk_writes(cache_dir: Path | None = None, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    dir_key: Path | None = None
    if cache_dir is not None:
        with contextlib.suppress(OSError):
            dir_key = cache_dir.resolve()
    with _ANALYSIS_DISK_COND:
        while True:
            busy = (
                bool(_ANALYSIS_DISK_INFLIGHT)
                if dir_key is None
                else (_ANALYSIS_DISK_INFLIGHT.get(dir_key, 0) > 0)
            )
            if not busy:
                return True
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _ANALYSIS_DISK_COND.wait(timeout=rem)


def _ttl_seconds(name: str) -> float:
    try:
        hours = float(os.getenv(name, "168"))
        if 0 <= hours < float("inf"):
            return hours * 3600
    except ValueError:
        pass
    return 168 * 3600


class AnalysisCache:
    """Thread-safe two-tier solver result cache. A hit never renews the original TTL."""

    _write_disk_file = staticmethod(_write_analysis_disk_file)

    def __init__(
        self,
        *,
        max_entries: int = 32,
        cache_dir: Path | str | None = None,
        max_disk_entries: int = 64,
        ttl_seconds: float | None = None,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._ttl = resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        if not math.isfinite(self._ttl) or self._ttl < 0:
            raise ValueError("ttl_seconds must be finite and non-negative.")
        self._max_disk_entries = max(1, int(max_disk_entries))
        self._cache_dir: Path | None = Path(cache_dir) if cache_dir is not None else None
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._mutation_lock = threading.Lock()
        self._hits: int = 0
        self._misses: int = 0
        self._memory_hits: int = 0
        self._disk_hits: int = 0

        if self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                self._prune_disk_locked()
            except OSError:
                self._cache_dir = None

    @staticmethod
    def _is_safe_key(cache_key: str) -> bool:
        return 0 < len(cache_key) <= 64 and all(ch in "0123456789abcdef" for ch in cache_key)

    def _disk_path(self, cache_key: str) -> Path | None:
        if self._cache_dir is None or not self._is_safe_key(cache_key):
            return None
        return self._cache_dir / (blind_cache_id(current_vault_key(), cache_key) + ".enc")

    def _owns_path(self, path: Path) -> bool:
        # Local and remote listeners may share the same directory, but not a TTL.
        try:
            with path.open("rb") as stream:
                open_bytes(
                    current_vault_key(),
                    stream.read(124),
                    aad=path.stem.encode(),
                    context=b"cache-index",
                )
            return True
        except (OSError, ValueError):
            return False

    def _prune_disk_locked(self) -> None:
        if self._cache_dir is None or not self._ttl:
            return
        try:
            for legacy in self._cache_dir.glob("*.json"):
                # Only remove files produced by the legacy cache, even in a shared directory.
                if re.fullmatch(r"[0-9a-f]{64}", legacy.stem):
                    legacy.unlink(missing_ok=True)
            files = sorted(
                (p for p in self._cache_dir.glob("*.enc") if re.fullmatch(r"[0-9a-f]{64}", p.stem)),
                key=lambda p: p.stat().st_mtime,
            )
            cutoff = time.time() - self._ttl
            if len(files) <= self._max_disk_entries:
                files = [p for p in files if p.stat().st_mtime <= cutoff]
            owned = [p for p in files if self._owns_path(p)]
            excess = len(owned) - self._max_disk_entries
            for i, old_file in enumerate(owned):
                if i >= excess and old_file.stat().st_mtime > cutoff:
                    break
                old_file.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _read_disk(path: Path, expected: str | None = None) -> dict[str, Any]:
        # A separately sealed logical key lets selective clear authenticate the
        # payload after a restart without persisting an unblinded index.
        # Index contains a padded 64-character digest plus the EPV1 overhead.
        data = path.read_bytes()
        key = current_vault_key()
        logical = (
            open_bytes(key, data[:124], aad=path.stem.encode(), context=b"cache-index")
            .decode()
            .rstrip()
        )
        if expected is not None and expected != logical:
            raise VaultDecryptionError("Wrong cache entry")
        return json.loads(
            open_bytes(key, data[124:], aad=logical.encode(), context=b"analysis-cache")
        )

    def _remember(self, key: str, timestamp: float, entry: dict[str, Any]) -> None:
        self._entries[key] = (timestamp, entry)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def _get_memory(self, scoped: str) -> dict[str, Any] | None:
        record = self._entries.get(scoped)
        if record is None:
            return None
        if time.time() - record[0] >= self._ttl:
            del self._entries[scoped]
            return None
        self._entries.move_to_end(scoped)
        self._hits += 1
        self._memory_hits += 1
        return record[1]

    def get(self, cache_key: str, *, record_miss: bool = True) -> tuple[dict[str, Any] | None, str]:
        scoped = vault_key_fingerprint() + ":" + cache_key
        with self._lock:
            entry = self._get_memory(scoped)
            if entry is not None:
                return entry, "memory"

        self.flush()
        with self._lock:
            entry = self._get_memory(scoped)
            if entry is not None:
                return entry, "memory"

            disk_path = self._disk_path(cache_key) if self._ttl else None
            if disk_path is not None and disk_path.is_file():
                try:
                    mtime = disk_path.stat().st_mtime
                    if time.time() - mtime >= self._ttl:
                        raise ValueError("Expired cache entry")
                    loaded = self._read_disk(disk_path, cache_key)
                    if (
                        isinstance(loaded, dict)
                        and loaded.get("schema_version") == CACHE_SCHEMA_VERSION
                        and loaded.get("cache_key") == cache_key
                        and isinstance(loaded.get("payload"), dict)
                    ):
                        born = min(mtime, float(loaded.get("cached_ts", mtime)))
                        if time.time() - born >= self._ttl:
                            raise ValueError("Expired cache entry")
                        self._remember(scoped, born, loaded)
                        self._hits += 1
                        self._disk_hits += 1
                        return loaded, "disk"
                except (OSError, ValueError, KeyError, TypeError):
                    with contextlib.suppress(OSError):
                        disk_path.unlink(missing_ok=True)

            if record_miss:
                self._misses += 1
            return None, "computed"

    def put(self, cache_key: str, entry: dict[str, Any]) -> None:
        if not self._ttl:
            return
        scoped = vault_key_fingerprint() + ":" + cache_key
        # Phase 1 is safe to persist: skip_board_audits participates in the cache key.
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        perf = payload.get("performance_mode")
        if isinstance(perf, Mapping):
            perf = perf.get("active") or perf.get("enabled")
        heatmaps = payload.get("heatmaps")
        async_disk = bool(perf) or (isinstance(heatmaps, Sequence) and len(heatmaps) >= 6)
        with self._mutation_lock, self._lock:
            self._remember(scoped, float(entry.get("cached_ts", time.time())), entry)
            disk_path = self._disk_path(cache_key)
            if disk_path is not None:
                key = current_vault_key()
                if async_disk:
                    _enqueue_analysis_disk_write(self, disk_path, cache_key, entry, key)
                elif self._write_disk_file(disk_path, cache_key, entry, key):
                    self._prune_disk_locked()

    def flush(self, timeout: float = 10.0) -> bool:
        return self._cache_dir is None or _flush_analysis_disk_writes(self._cache_dir, timeout)

    def clear(
        self,
        *,
        geometry_hash: str | None = None,
        board_token: str | None = None,
    ) -> int:
        with self._mutation_lock:
            # Do not allow a queued Phase 1 write to resurrect a cleared result.
            while not self.flush():
                pass
            return self._clear_after_flush(geometry_hash, board_token)

    def _clear_after_flush(self, geometry_hash: str | None, board_token: str | None) -> int:
        def matches(item):
            return (
                (geometry_hash is None and board_token is None)
                or (geometry_hash is not None and item.get("geometry_hash") == geometry_hash)
                or (board_token is not None and item.get("board_token") == board_token)
            )

        removed = set()
        prefix = vault_key_fingerprint() + ":"
        with self._lock:
            for key, (_, item) in list(self._entries.items()):
                if key.startswith(prefix) and matches(item):
                    del self._entries[key]
                    removed.add(key[len(prefix) :])
            if self._cache_dir is not None:
                self._prune_disk_locked()
                for path in self._cache_dir.glob("*.enc"):
                    try:
                        item = self._read_disk(path)
                        if matches(item):
                            path.unlink(missing_ok=True)
                            removed.add(item["cache_key"])
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
        return len(removed)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "memory_hits": self._memory_hits,
                "disk_hits": self._disk_hits,
                "entries": len(self._entries),
                "disk_enabled": self._cache_dir is not None,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


# Standalone bridge builds may precede the core/cache modules. Keep the same
# 32-byte key and EPV1 wire format so merging them does not invalidate prior work.
try:
    from eprjphys.core.vault_crypto import load_or_create_local_vault_key
except ImportError:

    def load_or_create_local_vault_key(path: Path | str | None = None) -> bytes:
        selected = path or os.getenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", "").strip()
        if selected:
            target = Path(selected).expanduser()
        else:
            base = Path.home() / ".config"
            if os.name == "nt":
                base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            target = base / "eprjphys" / "local_vault.key"
        if not target.exists():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(os.urandom(32))
                    stream.flush()
                    os.fsync(stream.fileno())
                # Atomic publication without overwriting a concurrent creator.
                with contextlib.suppress(FileExistsError):
                    os.link(tmp, target)
            finally:
                Path(tmp).unlink(missing_ok=True)
        if target.is_symlink() or not target.is_file():
            raise ValueError("Invalid local vault key path.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(target, flags), "rb") as stream:
            key = stream.read(33)
            if len(key) != 32:
                raise ValueError("Invalid local vault key length.")
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
        return key


try:
    from eprjphys.server.solver_disk_cache import SolverDiskCache, resolve_cache_ttl_seconds
except ModuleNotFoundError as exc:
    if exc.name != "eprjphys.server.solver_disk_cache":
        raise

    def resolve_cache_ttl_seconds(
        is_loopback: bool, env_name: str = "EPRJPHYS_CACHE_TTL_HOURS"
    ) -> float:
        with contextlib.suppress(ValueError):
            seconds = float(os.getenv(env_name, "")) * 3600
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        return (720.0 if is_loopback else 24.0) * 3600

    class SolverDiskCache(AnalysisCache):
        """Compatibility adapter reusing the bridge LRU, expiry, atomic writer and clear."""

        def __init__(
            self,
            namespace: str,
            *,
            max_entries: int = 32,
            cache_dir=None,
            max_disk_entries: int = 64,
            ttl_seconds=None,
            schema_version=1,
        ) -> None:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
                raise ValueError("Invalid cache namespace.")
            self._schema = schema_version
            self._domain = json.dumps([namespace, schema_version], separators=(",", ":"))
            super().__init__(
                max_entries=max_entries,
                cache_dir=Path(cache_dir) / namespace if cache_dir is not None else None,
                max_disk_entries=max_disk_entries,
                ttl_seconds=ttl_seconds,
            )

        def _prefix(self) -> str:
            return blind_cache_id(current_vault_key(), "solver-cache:" + self._domain)[:24]

        def _owns_path(self, path: Path) -> bool:
            return path.stem.startswith(self._prefix())

        def _disk_path(self, cache_key: str) -> Path | None:
            if self._cache_dir is None:
                return None
            suffix = blind_cache_id(current_vault_key(), self._domain + ":" + cache_key)[:40]
            return self._cache_dir / (self._prefix() + suffix + ".enc")

        def _write_disk_file(self, path, cache_key, entry, vault_key) -> bool:
            stored = {
                "cache_key": cache_key,
                "schema_version": self._schema,
                "geometry_hash": entry["geometry_hash"],
                "board_token": entry["board_token"],
                "created_at": entry["cached_ts"],
                "entry": entry["payload"],
            }
            try:
                _replace_encrypted_cache(
                    path,
                    seal_bytes(
                        vault_key,
                        _fast_dumps_canonical(stored).encode(),
                        aad=path.stem.encode(),
                        context=b"solver-disk-cache/v1",
                    ),
                )
                return True
            except (OSError, ValueError, TypeError):
                return False

        def _read_disk(self, path: Path, expected: str | None = None) -> dict[str, Any]:
            data = json.loads(
                open_bytes(
                    current_vault_key(),
                    path.read_bytes(),
                    aad=path.stem.encode(),
                    context=b"solver-disk-cache/v1",
                )
            )
            if (
                not isinstance(data, dict)
                or data["schema_version"] != self._schema
                or (expected is not None and data["cache_key"] != expected)
                or path != self._disk_path(data["cache_key"])
            ):
                raise VaultDecryptionError("Wrong solver cache entry")
            return {
                "schema_version": CACHE_SCHEMA_VERSION,
                "cache_key": data["cache_key"],
                "geometry_hash": data["geometry_hash"],
                "board_token": data["board_token"],
                "cached_ts": data["created_at"],
                "payload": data["entry"],
            }

        def get(self, cache_key, *, record_miss=True):
            record, source = super().get(cache_key, record_miss=record_miss)
            return (copy.deepcopy(record["payload"]) if record is not None else None), source

        def put(self, cache_key, entry, *, geometry_hash=None, board_token=None):
            super().put(
                cache_key,
                {
                    "cache_key": cache_key,
                    "schema_version": CACHE_SCHEMA_VERSION,
                    "geometry_hash": geometry_hash or entry.get("geometry_hash"),
                    "board_token": board_token or entry.get("board_token"),
                    "payload": copy.deepcopy(entry),
                    "cached_ts": time.time(),
                },
            )


def _default_disk_cache_dir() -> Path:
    candidate = Path.home() / ".cache" / "eprjphys" / "bridge_cache"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        return Path(tempfile.gettempdir()) / "eprjphys_bridge_cache"


def _mm_to_mil(val_mm: float) -> float:
    return _q0(float(val_mm) * MM_TO_MIL, PREC_MIL)


def _zoom_box_mil(
    x_mm: float,
    y_mm: float,
    half_span_mil: float = DEFAULT_ZOOM_HALF_SPAN_MIL,
) -> list[float]:
    """Return `[left, right, top, bottom]` in mils around `(x_mm, y_mm)`."""
    xm = float(x_mm) * MM_TO_MIL
    ym = float(y_mm) * MM_TO_MIL
    return [
        _q0(xm - half_span_mil, PREC_MIL),
        _q0(xm + half_span_mil, PREC_MIL),
        _q0(ym + half_span_mil, PREC_MIL),
        _q0(ym - half_span_mil, PREC_MIL),
    ]


def _parse_finite_float(
    raw: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    exclusive_min: bool = False,
) -> float:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be a finite number.")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be a valid number.") from exc
    if not math.isfinite(val):
        raise BridgeValidationError(f"Parameter '{name}' must be finite (not NaN/Infinity).")
    if min_val is not None:
        if exclusive_min and val <= min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be > {min_val}.")
        if not exclusive_min and val < min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be >= {min_val}.")
    if max_val is not None and val > max_val:
        raise BridgeValidationError(f"Parameter '{name}' must be <= {max_val}.")
    return val


def _parse_bounded_int(raw: Any, name: str, *, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    if isinstance(raw, float) and (not math.isfinite(raw) or not raw.is_integer()):
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.") from exc
    if val < min_val or val > max_val:
        raise BridgeValidationError(f"Parameter '{name}' must be between {min_val} and {max_val}.")
    return val


def _sanitize_upload_filename(raw_name: Any) -> str:
    """Strip path components and enforce allowed JLC EDA file extensions."""
    if raw_name is not None and not isinstance(raw_name, str):
        raise BridgeValidationError(
            "Uploaded filename must be a string.",
            error_code="INVALID_FILE",
        )
    candidate = (raw_name or "").strip().replace("\\", "/")
    basename = Path(candidate).name if candidate else "board.epro2"
    if basename in {"", ".", ".."}:
        raise BridgeValidationError("Uploaded filename is invalid.", error_code="INVALID_FILE")
    suffix = Path(basename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise BridgeValidationError(
            f"Unsupported file extension '{suffix or '<none>'}'; expected {allowed}.",
            error_code="INVALID_FILE",
        )
    # Allow only safe ASCII/word/dot/dash/space characters inside temp directory.
    safe_stem = "".join(ch if (ch.isalnum() or ch in "._- ") else "_" for ch in Path(basename).stem)
    safe_stem = safe_stem.strip(" .") or "board"
    return f"{safe_stem}{suffix}"


def _solver_stack_status() -> dict[str, bool]:
    pkgs = ("numpy", "scipy", "shapely", "yaml", "pyamg", "skfem", "scikit_fem", "pyclipper")
    found = {name: importlib.util.find_spec(name) is not None for name in pkgs}
    return {
        "numpy": found["numpy"],
        "scipy": found["scipy"],
        "shapely": found["shapely"],
        "pyyaml": found["yaml"],
        "pyamg": found["pyamg"],
        "scikit_fem": found["skfem"] or found["scikit_fem"],
        "pyclipper": found["pyclipper"],
    }


def _board_bbox_list(board: BoardGeometry) -> list[float]:
    bbox = board.bounding_box_mm()
    if bbox is None:
        return [0.0, 0.0, 0.0, 0.0]
    return [_q0(v, PREC_MM) for v in bbox]


def _unanalysable_reason(has_copper: bool, unique_ref_count: int) -> str | None:
    if not has_copper:
        return "该网络暂无有效走线或覆铜"
    if unique_ref_count < 2:
        return "元件不足，无法形成回路（至少需要 2 个不同器件焊盘）"
    return None


def _build_rails_payload(
    board: BoardGeometry,
    intent: PowerIntent,
    *,
    profiles: Mapping[str, NetLayerProfile] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Build rail choices with `analyzable`, default flags, and best default rail net."""
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    pads_by_net: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.net:
            pads_by_net.setdefault(pad.net, []).append(pad)
    rails_out: list[dict[str, Any]] = []
    seen_nets: set[str] = set()
    inference = (
        intent.analysis.get("inference", {})
        if isinstance(getattr(intent, "analysis", None), Mapping)
        and isinstance(intent.analysis.get("inference"), Mapping)
        else {}
    )
    inf_v_prov = (
        inference.get("voltage_provenance")
        if isinstance(inference.get("voltage_provenance"), Mapping)
        else {}
    )
    inf_c_prov = (
        inference.get("current_provenance")
        if isinstance(inference.get("current_provenance"), Mapping)
        else {}
    )
    inf_role_defaults = (
        inference.get("role_defaults")
        if isinstance(inference.get("role_defaults"), Mapping)
        else {}
    )

    for rail in sorted(intent.rails, key=lambda item: item.net):
        seen_nets.add(rail.net)
        net_pads = pads_by_net.get(rail.net, ())
        pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
        has_copper = rail.net in copper_nets
        analyzable = has_copper and (len(pad_refs) >= 2)
        src_refs = [r for r in rail.source_refs if r in pad_refs] or (
            pad_refs[:1] if pad_refs else []
        )
        load_refs = [r for r in rail.load_refs if r in pad_refs and r not in src_refs]
        if not load_refs:
            load_refs = [r for r in pad_refs if r not in src_refs]
        if not load_refs and len(src_refs) >= 2:
            load_refs = src_refs[1:]
            src_refs = src_refs[:1]
        v_is_default = rail.nominal_voltage_v is None
        i_is_default = rail.max_current_a is None
        sugg_i = getattr(rail, "suggested_current_a", None)
        raw_fp = getattr(rail, "field_provenance", None)
        rail_fp = dict(raw_fp) if isinstance(raw_fp, Mapping) else {}
        voltage_prov = rail_fp.get("nominal_voltage_v") or inf_v_prov.get(rail.net)
        current_prov = (
            rail_fp.get("suggested_current_a")
            or rail_fp.get("supply_limit_a")
            or inf_c_prov.get(rail.net)
        )
        rail_entry: dict[str, Any] = {
            "net": rail.net,
            "source_refs": sorted(dict.fromkeys(src_refs)),
            "load_refs": sorted(dict.fromkeys(load_refs)),
            "nominal_voltage_v": (
                _q0(rail.nominal_voltage_v, PREC_V) if not v_is_default else 3.3
            ),
            "max_current_a": (_q0(rail.max_current_a, PREC_A) if not i_is_default else None),
            "suggested_current_a": (_q0(sugg_i, PREC_A) if sugg_i is not None else None),
            "current_state": "unknown"
            if i_is_default
            else ("confirmed" if rail.confirmed else "trial"),
            "role_source": rail.role_source,
            "supply_limit_a": rail.supply_limit_a,
            "load_limits_a": rail.load_limits_a,
            "decoupling_cap_refs": list(rail.decoupling_cap_refs),
            "optional_load_refs": list(rail.optional_load_refs),
            "voltage_inferred": rail.voltage_inferred,
            "confirmed": rail.confirmed,
            "voltage_is_default": v_is_default,
            "current_is_default": i_is_default,
            "field_provenance": rail_fp,
            "pad_count": len(net_pads),
            "analyzable": analyzable,
            "unanalysable_reason": _unanalysable_reason(has_copper, len(pad_refs)),
        }
        if voltage_prov is not None:
            rail_entry["voltage_provenance"] = voltage_prov
        if current_prov is not None:
            rail_entry["current_provenance"] = current_prov
        if rail.net in inf_role_defaults:
            rail_entry["role_defaults"] = inf_role_defaults[rail.net]
        rails_out.append(rail_entry)

    # Ensure analyzable copper nets are still selectable even if not named like power rails.
    if not any(item["analyzable"] for item in rails_out):
        for net_name in sorted(copper_nets):
            if net_name in seen_nets:
                continue
            net_pads = pads_by_net.get(net_name, ())
            pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
            if len(pad_refs) >= 2:
                rails_out.append(
                    {
                        "net": net_name,
                        "source_refs": [pad_refs[0]],
                        "load_refs": pad_refs[1:],
                        "nominal_voltage_v": 3.3,
                        "max_current_a": None,
                        "current_state": "unknown",
                        "role_source": "heuristic",
                        "confirmed": False,
                        "voltage_is_default": True,
                        "current_is_default": True,
                        "pad_count": len(net_pads),
                        "analyzable": True,
                        "unanalysable_reason": None,
                    }
                )

    if profiles is None:
        profiles = compute_board_net_layer_profiles(board)
    for item in rails_out:
        profile = profiles.get(item["net"], NetLayerProfile())
        primary = profile.primary_layer
        item["primary_layer"] = primary
        item["primary_layer_display"] = layer_display_name(primary) if primary else None
        item["layer_count"] = profile.layer_count
        item["layer_stats"] = [
            {
                "layer": row.layer,
                "layer_display": layer_display_name(row.layer),
                "pour_area_mm2": _q0(row.pour_area_mm2, 6),
                "trace_count": row.trace_count,
                "trace_length_mm": _q0(row.trace_length_mm, 6),
                "trace_area_mm2": _q0(row.trace_area_mm2, 6),
                "pad_count": row.pad_count,
                "pad_area_mm2": _q0(row.pad_area_mm2, 6),
            }
            for row in profile.layer_stats
        ]

    default_rail: str | None = None
    try:
        picked_net, *_ = pick_default_rail(board, intent)
        default_rail = picked_net
    except ValueError:
        first_ok = next((r["net"] for r in rails_out if r["analyzable"]), None)
        default_rail = first_ok or (rails_out[0]["net"] if rails_out else None)

    return rails_out, default_rail


def _downsample_grid_2d(
    grid: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    max_dim: int = MAX_HEATMAP_DIM,
) -> tuple[np.ndarray, float, float, int, int]:
    """Vectorized block-max downsample to `<= max_dim` per axis with exact extent preservation."""
    ny, nx = grid.shape
    sy = max(1, math.ceil(ny / max_dim))
    sx = max(1, math.ceil(nx / max_dim))
    if sy == 1 and sx == 1:
        return grid, float(dx_mm), float(dy_mm), 1, 1

    true_w = float(nx) * float(dx_mm)
    true_h = float(ny) * float(dy_mm)

    if ny % sy == 0 and nx % sx == 0:
        out_ny = ny // sy
        out_nx = nx // sx
        blocks = grid.reshape(out_ny, sy, out_nx, sx).transpose(0, 2, 1, 3)
        blocks_flat = blocks.reshape(out_ny, out_nx, sy * sx)
        finite = np.isfinite(blocks_flat)
        has_valid = np.any(finite, axis=2)
        safe = np.where(finite, blocks_flat, -np.inf)
        out = np.where(has_valid, np.max(safe, axis=2), np.nan)
        return out, float(dx_mm) * sx, float(dy_mm) * sy, sx, sy

    # Non-divisible axes: partition [0, ny) and [0, nx) evenly via floor(linspace)
    # so out_nx * dx_ds == true_w and out_ny * dy_ds == true_h with zero coordinate drift.
    out_ny = min(max_dim, ny) if sy > 1 else ny
    out_nx = min(max_dim, nx) if sx > 1 else nx
    y_starts = np.floor(np.linspace(0, ny, out_ny + 1)).astype(int)[:-1]
    x_starts = np.floor(np.linspace(0, nx, out_nx + 1)).astype(int)[:-1]

    safe = np.where(np.isfinite(grid), grid, -np.inf)
    row_max = np.maximum.reduceat(safe, y_starts, axis=0)
    block_max = np.maximum.reduceat(row_max, x_starts, axis=1)
    out = np.where(np.isfinite(block_max), block_max, np.nan)
    return out, true_w / float(out_nx), true_h / float(out_ny), sx, sy


def _flatten_grid_rounded(grid: np.ndarray) -> list[float | None]:
    if grid.ndim != 2 or grid.size == 0:
        return []
    flat = np.asarray(grid, dtype=np.float64).ravel()
    fin = np.isfinite(flat)
    tol = 0.5 * (10.0 ** (-PREC_GRID))
    safe = np.where(fin, flat, 0.0)
    rounded = np.round(safe, PREC_GRID)
    rounded[np.abs(safe) < tol] = 0.0
    rounded += 0.0
    if bool(np.all(fin)):
        return rounded.tolist()
    boxed = rounded.astype(object)
    boxed[~fin] = None
    return boxed.tolist()


def _json_grid_to_ndarray(raw: Any) -> np.ndarray:
    """Convert a JSON nested list (with None for NaN) to a float64 ndarray."""
    return np.asarray(raw, dtype=np.float64)


def _drop_fields(values: list[float | None]) -> dict[str, Any]:
    """Count displayed cells, including zero drops; never report an empty layer as 0 mV."""
    return {
        "drop_mv": values,
        "active_cells": len(values) - values.count(None),
        "max_layer_drop_mv": max((v for v in values if v is not None), default=None),
    }


def _analysis_primary_layer(
    entry: CachedBoardEntry, net: str, heatmaps: Sequence[Mapping[str, Any]]
) -> str | None:
    if not heatmaps:
        return None
    profile = entry.net_layer_profiles.get(net)
    if profile and any(
        hm["layer"] == profile.primary_layer and hm["active_cells"] for hm in heatmaps
    ):
        return profile.primary_layer
    # A geometric main layer may be absent or electrically disconnected.
    return max(heatmaps, key=lambda hm: hm["active_cells"])["layer"]


def _build_heatmaps_payload(
    ir_res: DcIr25DResult,
    coupled_res: CoupledElectroThermal25DResult | None,
    *,
    coupled_requested: bool = False,
) -> list[dict[str, Any]]:
    x0 = float(ir_res.x_coords_mm[0]) - 0.5 * float(ir_res.dx_mm)
    y0 = float(ir_res.y_coords_mm[0]) - 0.5 * float(ir_res.dy_mm)
    thermal_by_layer: dict[str, np.ndarray] = {}
    if coupled_res is not None:
        th = coupled_res.thermal_result
        for idx, lname in enumerate(th.layer_names):
            thermal_by_layer[lname] = th.temperature_c[idx]

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_res.layer_names):
        v_map = ir_res.voltage_v[idx]
        orig_ny, orig_nx = v_map.shape
        true_w = float(orig_nx) * float(ir_res.dx_mm)
        true_h = float(orig_ny) * float(ir_res.dy_mm)
        drop_mv = (ir_res.reference_voltage_v - v_map) * 1.0e3
        j_map = ir_res.current_density_a_per_mm2[idx]

        drop_ds, dx_ds, dy_ds, sx, sy = _downsample_grid_2d(drop_mv, ir_res.dx_mm, ir_res.dy_mm)
        j_ds, _, _, _, _ = _downsample_grid_2d(j_map, ir_res.dx_mm, ir_res.dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        temp_flat: list[float | None] | None = None
        temp_null_reason: str | None = None
        if lname in thermal_by_layer:
            t_ds, _, _, _, _ = _downsample_grid_2d(
                thermal_by_layer[lname], ir_res.dx_mm, ir_res.dy_mm
            )
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)
            else:
                temp_null_reason = (
                    f"温度场网格尺寸 ({t_ds.shape[1]}x{t_ds.shape[0]}) 与压降场 "
                    f"({nx_ds}x{ny_ds}) 不一致，无法叠加显示。"
                )
        elif coupled_requested or coupled_res is not None:
            temp_null_reason = f"该层 ({layer_display_name(lname)}) 未生成稳态温度场数据。"
        else:
            temp_null_reason = "未勾选「同时评估温升」，勾选后重新检查即可查看温度场。"

        heatmaps.append(
            {
                "layer": lname,
                "layer_display": layer_display_name(lname),
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "orig_shape": [int(orig_nx), int(orig_ny)],
                "downsample": [int(sx), int(sy)],
                "origin_mm": [_q0(x0, PREC_MM), _q0(y0, PREC_MM)],
                "extent_mm": [_q0(true_w, 4), _q0(true_h, 4)],
                "dx_mm": _q0(dx_ds, 4),
                "dy_mm": _q0(dy_ds, 4),
                "dx_mm_effective": _q0(ir_res.dx_mm, 4),
                **_drop_fields(_flatten_grid_rounded(drop_ds)),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                "temp_c": temp_flat,
                "temp_c_null_reason": temp_null_reason,
            }
        )
    return heatmaps


def _build_heatmaps_payload_from_dicts(
    ir_dict: Mapping[str, Any],
    thermal_dict: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    x_coords = ir_dict.get("x_coords_mm")
    y_coords = ir_dict.get("y_coords_mm")
    voltage_raw = ir_dict.get("voltage_v")
    j_raw = ir_dict.get("current_density_a_per_mm2")
    if not x_coords or not y_coords or voltage_raw is None or j_raw is None:
        return []

    dx_mm = float(ir_dict["dx_mm"])
    dy_mm = float(ir_dict["dy_mm"])
    ref_v = float(ir_dict["reference_voltage_v"])
    x0 = float(x_coords[0]) - 0.5 * dx_mm
    y0 = float(y_coords[0]) - 0.5 * dy_mm

    voltage_arr = _json_grid_to_ndarray(voltage_raw)
    j_arr = _json_grid_to_ndarray(j_raw)

    thermal_by_layer: dict[str, np.ndarray] = {}
    if thermal_dict is not None and thermal_dict.get("temperature_c") is not None:
        temp_arr = _json_grid_to_ndarray(thermal_dict["temperature_c"])
        for idx, lname in enumerate(thermal_dict.get("layer_names", ())):
            thermal_by_layer[str(lname)] = temp_arr[idx]

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_dict.get("layer_names", ())):
        lname_str = str(lname)
        v_map = voltage_arr[idx]
        drop_mv = (ref_v - v_map) * 1.0e3
        j_map = j_arr[idx]

        drop_ds, dx_ds, dy_ds, _, _ = _downsample_grid_2d(drop_mv, dx_mm, dy_mm)
        j_ds, _, _, _, _ = _downsample_grid_2d(j_map, dx_mm, dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        temp_flat: list[float | None] | None = None
        if lname_str in thermal_by_layer:
            t_ds, _, _, _, _ = _downsample_grid_2d(thermal_by_layer[lname_str], dx_mm, dy_mm)
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)

        heatmaps.append(
            {
                "layer": lname_str,
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "origin_mm": [round(x0, 3), round(y0, 3)],
                "dx_mm": round(float(dx_ds), 4),
                "dy_mm": round(float(dy_ds), 4),
                **_drop_fields(_flatten_grid_rounded(drop_ds)),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                "temp_c": temp_flat,
            }
        )
    return heatmaps


def _serialize_se_impedance_check(check: ImpedanceTraceCheck) -> dict[str, Any]:
    wx, wy = float(check.worst_point_mm[0]), float(check.worst_point_mm[1])
    return {
        "net": check.net,
        "layer": check.layer,
        "layer_display": layer_display_name(check.layer),
        "topology": check.topology,
        "width_mm": _q0(check.width_mm, PREC_MM),
        "dielectric_h_mm": _q0(check.dielectric_h_mm, PREC_MM),
        "copper_thickness_um": _q0(check.copper_thickness_um, 2),
        "er": _q0(check.er, 3),
        "z0_ohm": _q0(check.z0_ohm, _IMPEDANCE_PREC_OHM),
        "target_z0_ohm": _q0(check.target_z0_ohm, _IMPEDANCE_PREC_OHM),
        "deviation_pct": _q0(check.deviation_pct, 3),
        "eps_eff": _q0(check.eps_eff, 4),
        "length_mm": _q0(check.length_mm, PREC_MM),
        "delay_ps": _q0(check.delay_ps, _IMPEDANCE_PREC_PS),
        "passed": bool(check.passed),
        "max_step_ohm": _q0(check.max_step_ohm, _IMPEDANCE_PREC_OHM),
        "worst_point_mm": [_q0(wx, PREC_MM), _q0(wy, PREC_MM)],
        "worst_point_mil": [_mm_to_mil(wx), _mm_to_mil(wy)],
        "zoom_box_mil": _zoom_box_mil(wx, wy),
        "note": check.note,
        "suggested_width_mm": quantize_float(check.suggested_width_mm, PREC_MM),
        **check.model,
        "fab_band": check.fab_band,
        "fix_suggestion": check.fix_suggestion,
        "rule_code": (
            "SI_Z0_DEVIATION"
            if abs(float(check.deviation_pct)) > DEFAULT_IMPEDANCE_TOL_PCT
            else "SI_Z0_STEP"
        ),
    }


def _serialize_diff_pair_check(check: DiffPairCheck) -> dict[str, Any]:
    wx, wy = float(check.worst_point_mm[0]), float(check.worst_point_mm[1])
    return {
        "pair_name": check.pair_name,
        **check.model,
        "fab_band": check.fab_band,
        "pos_net": check.pos_net,
        "neg_net": check.neg_net,
        "layer": check.layer,
        "layer_display": layer_display_name(check.layer),
        "topology": check.topology,
        "width_mm": _q0(check.width_mm, PREC_MM),
        "gap_mm": quantize_float(check.gap_mm, PREC_MM),
        "z_even_ohm": _q0(check.z_even_ohm, _IMPEDANCE_PREC_OHM),
        "z_odd_ohm": _q0(check.z_odd_ohm, _IMPEDANCE_PREC_OHM),
        "z_diff_ohm": _q0(check.z_diff_ohm, _IMPEDANCE_PREC_OHM),
        "target_z_diff_ohm": _q0(check.target_z_diff_ohm, _IMPEDANCE_PREC_OHM),
        "deviation_pct": _q0(check.deviation_pct, 3),
        "pos_length_mm": _q0(check.pos_length_mm, PREC_MM),
        "neg_length_mm": _q0(check.neg_length_mm, PREC_MM),
        "length_skew_mm": _q0(check.length_skew_mm, PREC_MM),
        "delay_skew_ps": _q0(check.delay_skew_ps, _IMPEDANCE_PREC_PS),
        "max_skew_ps": _q0(check.max_skew_ps, _IMPEDANCE_PREC_PS),
        "coupled_ratio": _q0(check.coupled_ratio, PREC_RATIO),
        "passed": bool(check.passed),
        "worst_point_mm": [_q0(wx, PREC_MM), _q0(wy, PREC_MM)],
        "worst_point_mil": [_mm_to_mil(wx), _mm_to_mil(wy)],
        "zoom_box_mil": _zoom_box_mil(wx, wy),
        "note": check.note,
        "suggested_width_mm": quantize_float(check.suggested_width_mm, PREC_MM),
        "fix_suggestion": check.fix_suggestion,
        "rule_code": _diff_rule_code(check),
    }


def _diff_rule_code(check: DiffPairCheck) -> str:
    if abs(float(check.deviation_pct)) > DEFAULT_IMPEDANCE_TOL_PCT:
        return "SI_DIFF_IMPEDANCE"
    if float(check.delay_skew_ps) > float(check.max_skew_ps):
        return "SI_DIFF_SKEW"
    if float(check.coupled_ratio) < 0.7:
        return "SI_DIFF_COUPLING"
    return "SI_DIFF_IMPEDANCE"


def _serialize_impedance_summary(
    report: BoardImpedanceReport,
    *,
    top_n: int | None = None,
) -> dict[str, Any]:
    se_items = report.single_ended_checks if top_n is None else report.single_ended_checks[:top_n]
    dp_items = report.diff_pair_checks if top_n is None else report.diff_pair_checks[:top_n]
    return {
        "passed": bool(report.passed),
        "violations_count": int(report.violations_count),
        "scanned_nets_count": len(report.scanned_nets),
        "stackup_inferred_er": _q0(report.stackup_inferred_er, 3),
        "single_ended_checks": [_serialize_se_impedance_check(c) for c in se_items],
        "diff_pair_checks": [_serialize_diff_pair_check(c) for c in dp_items],
        "note": report.note,
    }


def _is_default_impedance_params(
    *,
    nets: list[str] | None,
    default_er: float,
    se_target_ohm: float,
    tolerance_pct: float,
    max_skew_ps: float,
) -> bool:
    return (
        nets is None
        and math.isclose(default_er, DEFAULT_IMPEDANCE_ER, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(se_target_ohm, DEFAULT_SE_TARGET_OHM, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(tolerance_pct, DEFAULT_IMPEDANCE_TOL_PCT, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(max_skew_ps, DEFAULT_MAX_SKEW_PS, rel_tol=0.0, abs_tol=1e-9)
    )


def _scan_board_impedance_cached(
    board: BoardGeometry,
    geometry_hash: str,
    *,
    impedance_cache: _ImpedanceCache | None = None,
    nets: list[str] | None = None,
    default_er: float = DEFAULT_IMPEDANCE_ER,
    se_target_ohm: float = DEFAULT_SE_TARGET_OHM,
    dp_target_ohm: float | None = None,
    dp_override_protocol: bool = False,
    tolerance_pct: float = DEFAULT_IMPEDANCE_TOL_PCT,
    max_skew_ps: float = DEFAULT_MAX_SKEW_PS,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    top_n: int = CACHE_ITEM_CAP,
    force_refresh: bool = False,
    schedule=None,
) -> tuple[BoardImpedanceReport, bool]:
    use_cache = (
        impedance_cache is not None
        and dp_target_ohm is None
        and not dp_override_protocol
        and include_soldermask
        and detect_cpwg
        and _is_default_impedance_params(
            nets=nets,
            default_er=default_er,
            se_target_ohm=se_target_ohm,
            tolerance_pct=tolerance_pct,
            max_skew_ps=max_skew_ps,
        )
    )
    if use_cache and not force_refresh:
        assert impedance_cache is not None
        cached = impedance_cache.get(geometry_hash)
        if cached is not None:
            return cached, True

    imp_kwargs: dict[str, Any] = {
        "nets": nets,
        "default_er": default_er,
        "se_target_ohm": se_target_ohm,
        "tolerance_pct": tolerance_pct,
        "max_skew_ps": max_skew_ps,
        "top_n": CACHE_ITEM_CAP if use_cache else top_n,
    }
    sig_params = inspect.signature(scan_board_impedance).parameters
    if dp_target_ohm is not None and "dp_target_ohm" in sig_params:
        imp_kwargs["dp_target_ohm"] = float(dp_target_ohm)
    if "dp_override_protocol" in sig_params:
        imp_kwargs["dp_override_protocol"] = bool(dp_override_protocol)
    if "include_soldermask" in sig_params:
        imp_kwargs["include_soldermask"] = bool(include_soldermask)
    if "detect_cpwg" in sig_params:
        imp_kwargs["detect_cpwg"] = bool(detect_cpwg)

    def solve():
        report = scan_board_impedance(board, **imp_kwargs)
        if use_cache:
            assert impedance_cache is not None
            impedance_cache.put(geometry_hash, report)
        return report, False

    return schedule(solve) if schedule else solve()


def _default_owner_identity() -> str:
    """Derive a clean default collaborator handle from the local OS user."""
    raw_user = ""
    with contextlib.suppress(Exception):
        raw_user = (getpass.getuser() or "").strip()
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in raw_user).strip("._-")
    return f"human:{safe or 'engineer'}"


def _managed_workspaces_root() -> Path:
    env_override = (os.environ.get(WORKSPACES_DIR_ENV) or "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".eprjphys" / "workspaces").resolve()


def _write_managed_file(target: Path, data: bytes) -> None:
    _atomic_write_bytes(target, seal_bytes(
        current_vault_key(), data, aad=target.name.encode(), context=b"managed-board"
    ))


def _export_demo_board_copy(raw_bytes: bytes) -> str | None:
    """Copy the built-in demo board next to the managed workspaces for EDA import."""
    target = _managed_workspaces_root().parent / "demo" / DEMO_BOARD_FILENAME
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not (target.is_file() and target.read_bytes() == raw_bytes):
            tmp_file = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                tmp_file.write_bytes(raw_bytes)
                os.replace(tmp_file, target)
            finally:
                with contextlib.suppress(OSError):
                    if tmp_file.exists():
                        tmp_file.unlink()
    except OSError:
        return None
    return str(target)


_MANAGED_WORKSPACE_LOCK = workspace_lock
_WORKSPACE_NAME = re.compile(r"[\w-]+-[0-9a-f]{10}-[0-9a-f]{12}")


def _managed_dirs():
    root = _managed_workspaces_root()
    if not root.is_dir():
        return
    for path in root.glob("*"):
        if not _WORKSPACE_NAME.fullmatch(path.name) or not path.is_dir() or path.is_symlink():
            continue
        try:
            if path.resolve() != path:
                continue
            cfg = json.loads((path / ".eprjphys/config.json").read_text(encoding="utf8"))
            owner = cfg.get("key_fingerprint")
            if (
                cfg.get("encryption") == "epv1"
                and isinstance(owner, str)
                and path.name.endswith("-" + owner[:12])
            ):
                yield path, owner
        except (OSError, ValueError, AttributeError):
            continue


def _has_managed_history(path: Path) -> bool:
    """Only an empty, disposable workspace can be reclaimed as cache."""
    vcs = path / ".eprjphys"
    try:
        return (
            any((vcs / name).exists() for name in (
                "editor-restore.json", "transactions", "editor-sources", _DEFERRED_BASELINE_MARKER
            ))
            or any((vcs / "commits").iterdir())
            or any((vcs / "objects" / "sha256").iterdir())
            or any((vcs / "refs" / kind).is_dir() and any((vcs / "refs" / kind).iterdir())
                   for kind in ("heads", "tags"))
            or (vcs / "ledger.jsonl").stat().st_size > 0
            or any(item != vcs for item in path.iterdir())
        )
    except OSError:
        return True


def _remove_managed_workspace(path: Path) -> None:
    # A short-lived Git probe can hold the directory open on Windows.
    for delay in (0.03, 0.1, 0.3, 0.8):
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 145}:
                raise
            time.sleep(delay)
    shutil.rmtree(path)


def _prune_expired_managed_workspaces(ttl_seconds: float, active: set[str] | None = None) -> int:
    removed = 0
    with _MANAGED_WORKSPACE_LOCK:
        for path, _ in _managed_dirs():
            with contextlib.suppress(OSError):
                if (
                    str(path) not in (active or ())
                    and time.time() - path.stat().st_mtime >= ttl_seconds
                    and not _has_managed_history(path)
                ):
                    _remove_managed_workspace(path)
                    removed += 1
    return removed


def _workspace_seed(
    safe_name: str,
    project_uuid: str | None,
    document_uuid: str | None,
    project_name: str | None,
) -> str:
    if document_uuid:
        return json.dumps([project_uuid, document_uuid])
    if project_uuid:
        return project_uuid
    return json.dumps([project_name, safe_name])


def _managed_project_key(seed: str, display_name: str, document_uuid: str | None) -> str:
    key_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]
    slug = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "-"
        for ch in display_name.lower()
    )
    slug = "-".join(part for part in slug.split("-") if part)[:32] or "project"
    prefix = "project" if document_uuid else slug
    return f"{prefix}-{key_hash}-{vault_key_fingerprint()[:12]}"


_DEFERRED_BASELINE_MARKER: str = "deferred_baseline.json"


def _sync_managed_workspace(
    raw_bytes: bytes,
    safe_name: str,
    *,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    project_name: str | None = None,
    intent_text: str | None = None,
    defer_baseline_commit: bool = False,
    restore_transaction_id: str | None = None,
    accepted_copper: str | None = None,
    editor_text: str | None = None,
) -> dict[str, Any]:
    """Materialize an uploaded EDA board into a deterministic local project workspace.

    ``intent_text`` seeds ``power-intent.yaml`` when the workspace has none yet (used by the
    built-in demo board); an existing sidecar is never overwritten so user edits survive.
    """
    seed = _workspace_seed(safe_name, project_uuid, document_uuid, project_name)
    display_name = (project_name or "").strip() or Path(safe_name).stem or "project"
    project_key = _managed_project_key(seed, display_name, document_uuid)
    with _MANAGED_WORKSPACE_LOCK:
        history = []
        try:
            ws_dir = _managed_workspaces_root() / project_key
            ws_dir.mkdir(parents=True, exist_ok=True)
            if ws_dir.resolve() != ws_dir:
                raise ValueError("Invalid workspace directory")
            repo = HardwareRepo(ws_dir, vault_key=current_vault_key())
            if repo.vcs_dir.is_symlink() or repo.vcs_dir.resolve() != repo.vcs_dir:
                raise ValueError("Invalid managed history directory")
            if repo.vcs_dir.exists() and not repo.is_initialized() and _has_managed_history(ws_dir):
                raise ValueError("Managed history is incomplete. Preserve it before recovery.")
            repo.init(encrypted=True)
            marker_file = repo.vcs_dir / _DEFERRED_BASELINE_MARKER
            history = repo.log(limit=1)
            deferred = {}
            if not history and marker_file.is_file():
                deferred = json.loads(marker_file.read_bytes())
                if not isinstance(deferred, dict):
                    raise ValueError("Invalid deferred baseline")
            tracked = history[0]["board_relpath"] if history else deferred.get("board_filename")
            if document_uuid and tracked:
                # A document can be renamed in EDA. Its original relative path is also EPV1 AAD.
                if (_sanitize_upload_filename(tracked) != tracked
                        or Path(tracked).suffix.lower() != Path(safe_name).suffix.lower()):
                    raise ValueError("Managed document format changed")
                safe_name = tracked
            board_file = ws_dir / safe_name
            if board_file.is_symlink():
                raise ValueError("Invalid managed board path")
            clean_txid = (
                restore_transaction_id.strip()
                if isinstance(restore_transaction_id, str) and restore_transaction_id.strip()
                else None
            )
            restored = guard_upload(
                repo,
                board_file,
                raw_bytes,
                _canonical_upload_digest,
                transaction_id=clean_txid,
                accepted_copper=accepted_copper,
                document_uuid=document_uuid,
                source=editor_text,
            )
            existing = None
            if board_file.is_file():
                existing = open_bytes(
                    current_vault_key(), board_file.read_bytes(), aad=board_file.name.encode(),
                    context=b"managed-board",
                )
            if deferred:
                first_blob = deferred.get("editor_source_blob")
                changed_source = (
                    first_blob and editor_text
                    and first_blob != hashlib.sha256(editor_text.encode()).hexdigest()
                )
                if existing != raw_bytes or changed_source:
                    # Preserve the first export before accepting a replacement.
                    _ensure_managed_baseline(ws_dir, board_path=board_file)
                    history = repo.log(limit=1)
                    if not history:
                        raise ValueError("Cannot preserve deferred baseline")
            # getDocumentFile repacks the ZIP on each read. Keep a clean HEAD's
            # authenticated bytes when only timestamps/preview and session fields
            # changed, so a read cannot manufacture a dirty workspace or backup.
            keep_existing = restored
            if (not restored and document_uuid and history and existing and existing != raw_bytes
                    and hashlib.sha256(existing).hexdigest() == history[0]["source_sha256"]):
                exported = _canonical_upload_digest(raw_bytes, vcs_document_uuid=document_uuid)
                if (verified_reexport(repo, history[0], exported)
                        or exported == _canonical_upload_digest(
                            existing, vcs_document_uuid=document_uuid
                        )):
                    prior = repo.editor_blob(history[0]["source_sha256"], working=True)
                    keep_existing = not prior or not editor_text or same_pcb_source(
                        repo.get_blob(prior).decode(), editor_text
                    )
            stored_bytes = existing if keep_existing else raw_bytes
            if existing != stored_bytes:
                _write_managed_file(board_file, stored_bytes)
            source_blob = None
            if editor_text:
                source_blob = capture_source(
                    repo, board_file, editor_text,
                    canonical_digest=_canonical_upload_digest(raw_bytes),
                )
            os.utime(ws_dir, None)

            intent_file = ws_dir / "power-intent.yaml"
            if intent_text is not None and not intent_file.is_file():
                _write_managed_file(intent_file, intent_text.encode())
            intent_path = str(intent_file) if intent_file.is_file() else None
            if not history:
                if defer_baseline_commit:
                    _atomic_write_json(marker_file, {
                        "board_filename": safe_name,
                        "editor_source_blob": source_blob or deferred.get("editor_source_blob"),
                    })
                else:
                    with contextlib.suppress(OSError):
                        marker_file.unlink(missing_ok=True)
                    owner = _default_owner_identity()
                    repo.commit(
                        board_file,
                        f"自动基线：首次读取 {Path(safe_name).stem}",
                        author=owner,
                    )
            else:
                with contextlib.suppress(OSError):
                    marker_file.unlink(missing_ok=True)
            if restored:
                acknowledge_restore(
                    repo,
                    editor_blob=source_blob if accepted_copper else None,
                    export_digest=_canonical_upload_digest(
                        raw_bytes, vcs_document_uuid=document_uuid
                    ).hex(),
                )
            ws_out: dict[str, Any] = {
                "repo_root": str(ws_dir),
                "board_path": str(board_file),
                "project_key": project_key,
                "project_name": display_name,
                "intent_path": intent_path,
                "vcs_initialized": True,
                "managed": True,
                "source_sha256": hashlib.sha256(stored_bytes).hexdigest(),
                "editor_source_saved": bool(source_blob),
            }
            if restored:
                ws_out["fence_cleared"] = True
            return ws_out
        except (OSError, VcsError, ValueError, KeyError) as exc:
            recovery = {}
            if isinstance(exc, VaultDecryptionError) and history:
                # A damaged working copy must not hide independently authenticated commits.
                recovery["history_workspace"] = {
                    "repo_root": str(ws_dir), "board_path": str(board_file),
                    "project_key": project_key, "project_name": display_name,
                    "managed": True, "history_only": True,
                }
            return {
                **recovery,
                "workspace_error": (
                    "历史版本已恢复，编辑器仍是其他版本。请重新同步目标版本。"
                    if "EDITOR_SYNC_PENDING" in str(exc)
                    else "托管文件认证失败，已保留原文件。请核对本机密钥或从历史版本另存副本。"
                    if isinstance(exc, VaultDecryptionError)
                    else "自动准备版本库失败，请检查托管目录的写入权限。"
                ),
                "workspace_error_detail": str(exc),
                **({"pending_workspace": {
                    "repo_root": str(ws_dir), "board_path": str(board_file),
                    "project_key": project_key, "project_name": display_name, "managed": True,
                }} if "EDITOR_SYNC_PENDING" in str(exc)
                    and (read_fence(repo) or {}).get("board") == safe_name else {}),
            }


def _ensure_managed_baseline(
    repo_root: str | Path | None,
    *,
    board_path: str | Path | None = None,
) -> None:
    """Lazily materialize a deferred initial baseline commit when VCS/CI accesses the repo."""
    if not repo_root:
        return
    with contextlib.suppress(OSError, ValueError):
        ws_dir = Path(repo_root).resolve()
        marker_file = ws_dir / ".eprjphys" / _DEFERRED_BASELINE_MARKER
        if not marker_file.is_file():
            return
    with _MANAGED_WORKSPACE_LOCK:
        if not marker_file.is_file():
            return
        board_filename: str | None = None
        with contextlib.suppress(OSError, ValueError, TypeError):
            meta = json.loads(marker_file.read_text(encoding="utf-8"))
            if isinstance(meta, Mapping) and isinstance(meta.get("board_filename"), str):
                board_filename = meta["board_filename"]
        with contextlib.suppress(OSError, VcsError, ValueError, KeyError):
            repo = HardwareRepo(ws_dir, vault_key=current_vault_key())
            if not repo.is_initialized():
                return
            if repo.log(limit=1):
                with contextlib.suppress(OSError):
                    marker_file.unlink(missing_ok=True)
                return
            if board_filename and _sanitize_upload_filename(board_filename) != board_filename:
                return
            candidate = (ws_dir / board_filename) if board_filename else None
            if candidate is None or not candidate.is_file():
                candidate = Path(board_path) if board_path else None
            if (not candidate or candidate.is_symlink() or not candidate.is_file()
                    or candidate.resolve().parent != ws_dir):
                return
            owner = _default_owner_identity()
            repo.commit(
                candidate,
                f"自动基线：首次读取 {Path(candidate.name).stem}",
                author=owner,
            )
            with contextlib.suppress(OSError):
                marker_file.unlink(missing_ok=True)


def _snapshot_managed_repair(
    entry: CachedBoardEntry,
    before_entry: CachedBoardEntry,
    applied_patches: list[Mapping[str, Any]],
    comparison: Mapping[str, Any],
    provenance: Mapping[str, Any],
    *,
    owner: str | None = None,
    lock_token: str | None = None,
) -> dict[str, Any] | None:
    if not entry.managed_workspace_root or not entry.managed_board_path:
        return None
    board_file = Path(entry.managed_board_path)
    repo = HardwareRepo(entry.managed_workspace_root)
    via_count = sum(
        p.get("kind")
        in {PatchKind.ADD_CURRENT_VIA, PatchKind.ADD_STITCHING_VIA, PatchKind.ADD_THERMAL_VIA}
        for p in applied_patches
    )
    message = f"一键修复：+{via_count} 过孔" if via_count else "一键修复：加宽走线"
    with _MANAGED_WORKSPACE_LOCK:
        if read_board_bytes(board_file) != entry.raw_bytes:
            raise ValueError("托管板文件已更新，请重新读取 PCB。")
        history = repo.log(limit=2)
        if not history:
            marker_file = (
                Path(entry.managed_workspace_root) / ".eprjphys" / _DEFERRED_BASELINE_MARKER
            )
            with contextlib.suppress(OSError):
                marker_file.unlink(missing_ok=True)
            base_owner = _default_owner_identity()
            before_raw = before_entry.raw_bytes if before_entry._sealed_raw else None
            if before_raw and entry.raw_bytes and before_raw != entry.raw_bytes:
                _write_managed_file(board_file, before_raw)
                repo.commit(
                    board_file,
                    f"自动基线：首次读取 {Path(before_entry.filename).stem}",
                    author=base_owner,
                )
                _write_managed_file(board_file, entry.raw_bytes)
            else:
                repo.commit(
                    board_file,
                    f"自动基线：首次读取 {Path(entry.filename).stem}",
                    author=base_owner,
                )
            history = repo.log(limit=2)
        head = history[0]
        before_sha = hashlib.sha256(before_entry.raw_bytes or b"").hexdigest()
        board_status = repo.status(board_file)
        if board_status["state"] == "clean":
            if head.get("metadata", {}).get("repair_before_sha256") != before_sha:
                return None
            repair = head
            baseline = history[1] if len(history) > 1 else None
        else:
            baseline = head
            active_locks = board_status.get("active_locks") or []
            commit_owner = (owner or "").strip() or None
            commit_token = (lock_token or "").strip() or None
            if commit_owner is None and active_locks:
                commit_owner = str(active_locks[0].get("owner") or "").strip() or None
                if commit_token is None:
                    commit_token = str(active_locks[0].get("lock_id") or "").strip() or None
            commit_author = commit_owner or _default_owner_identity()
            repair = repo.commit(
                board_file,
                message,
                author=commit_author,
                owner=commit_owner,
                lock_token=commit_token,
                metadata={"repair_before_sha256": before_sha},
            )
        revisions = [(repair, comparison["after"])]
        if baseline and baseline.get("source_sha256") == before_sha:
            revisions.insert(0, (baseline, comparison["before"]))
        _record_repair_trends(repo, revisions, provenance)
        return repair


def _record_repair_trends(
    repo: HardwareRepo,
    revisions: list[tuple[dict[str, Any], Mapping[str, Any]]],
    provenance: Mapping[str, Any],
) -> None:
    cond_hash = provenance.get("conditions_hash")
    keys = {
        "max_drop_mv": "worst_ir_drop_mv",
        "peak_temp_rise_c": "worst_temp_rise_c",
        "peak_temp_c": "worst_peak_temp_c",
        "peak_j_a_per_mm2": "peak_j_a_per_mm2",
        "overloaded_vias_count": "overloaded_vias_count",
        "split_crossings_count": "split_crossings_count",
    }
    for revision, summary in revisions:
        commit_id = revision["commit_id"]
        if any(
            row.get("conditions_hash") == cond_hash and row.get("target") == "物理预检"
            for row in repo.read_ledger(commit_id=commit_id)
        ):
            continue
        repo.append_ledger(
            {
                "commit_id": commit_id,
                "branch": revision.get("branch"),
                "target": "物理预检",
                "scope": "net",
                "net": provenance.get("net"),
                "conditions_hash": cond_hash,
                "metrics": {
                    key: summary[src] for src, key in keys.items() if summary.get(src) is not None
                },
            }
        )


def _scope_intent_review(
    previous: PowerIntent,
    updated: PowerIntent,
    net: str | None,
    device: str | None,
) -> None:
    # Bulk saves from older clients stamp every row confirmed. Only a named
    # target can acquire that state. Keep other approvals for identical inputs.
    def unchanged(old: Any, new: Any) -> bool:
        if old is None or not old.confirmed:
            return False
        a, b = asdict(old), asdict(new)
        for key in ("note", "confirmed", "budget_explicit"):
            a.pop(key, None)
            b.pop(key, None)
        return a == b

    for rail in updated.rails:
        old = previous.get_rail(rail.net)
        if rail.net != net:
            rail.confirmed = rail.confirmed and unchanged(old, rail)
        if old and old.nominal_voltage_v != rail.nominal_voltage_v:
            rail.voltage_inferred = False
        if old and (
            set(rail.source_refs) != set(old.source_refs)
            or set(rail.load_refs) != set(old.load_refs)
        ):
            rail.role_source = "intent"
            assigned = set(rail.source_refs + rail.load_refs)
            rail.optional_load_refs = [r for r in rail.optional_load_refs if r not in assigned]
    old_devices = {d.refdes: d for d in previous.devices}
    for item in updated.devices:
        if item.refdes != device:
            item.confirmed = item.confirmed and unchanged(old_devices.get(item.refdes), item)


def _load_intent_into_entry(entry: CachedBoardEntry, intent_path: Path) -> None:
    intent_obj, extra_fields = _safe_load_power_intent(intent_path)
    entry.intent_source = "intent_file"
    entry.intent = (
        complete_rail_roles(intent_obj, entry.draft_intent) if entry.draft_intent else intent_obj
    )
    entry.extra_rail_fields = extra_fields
    entry.intent_path = str(intent_path)


_GIT_REV_CACHE_LOCK = threading.Lock()
_GIT_REV_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


def _has_git_ancestor(path: str | Path) -> bool:
    with contextlib.suppress(OSError, ValueError):
        p = Path(path).resolve()
        cur = p if p.is_dir() else p.parent
        for d in (cur, *cur.parents):
            if (d / ".git").exists():
                return True
    return False


def _fast_detect_git_revision(path: str | Path | None) -> dict[str, Any] | None:
    if not path:
        return None
    if not _has_git_ancestor(path):
        return None
    try:
        p = Path(path).resolve()
        key = str(p if p.is_dir() else p.parent)
    except (OSError, ValueError):
        return detect_git_revision(path)
    now = time.monotonic()
    with _GIT_REV_CACHE_LOCK:
        hit = _GIT_REV_CACHE.get(key)
        if hit is not None and (now - hit[0]) < 60.0:
            return dict(hit[1]) if hit[1] is not None else None
    rev = detect_git_revision(path)
    with _GIT_REV_CACHE_LOCK:
        if len(_GIT_REV_CACHE) > 32:
            _GIT_REV_CACHE.clear()
        _GIT_REV_CACHE[key] = (now, dict(rev) if isinstance(rev, Mapping) else None)
    return rev


def _pipe_read_exact(stream: Any, nbytes: int) -> bytes:
    buf = bytearray()
    while len(buf) < nbytes:
        chunk = stream.read(nbytes - len(buf))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
    return bytes(buf)


def _subproc_extract_pinout(raw_bytes: bytes, safe_name: str, project_name=None) -> Any:
    with contextlib.suppress(ValueError, KeyError, OSError, zipfile.BadZipFile):
        return extract_project_pinout(
            raw_bytes,
            filename=safe_name,
            project_name=project_name,
            include_pcb_parity=False,
        )
    return None


def _large_board_worker_blas_threads(cpu_count: int | None = None) -> int:
    """Cap BLAS threads inside the isolated large-board helper subprocess."""
    cores = os.cpu_count() if cpu_count is None else cpu_count
    return min(2, max(1, (cores or 4) // 4))


def _large_board_worker_creationflags() -> int:
    """Spawn the large-board helper hidden and below-normal priority on Windows."""
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000
    )


def _outer_pool_max_workers(cpu_count: int | None = None) -> int:
    """Conservatively cap outer ThreadPoolExecutor fan-out above nested solver pools."""
    cores = os.cpu_count() if cpu_count is None else cpu_count
    return min(4, max(1, (cores or 4) // 4))


def _large_board_worker_loop() -> None:
    """Isolated single-worker subprocess loop for GIL-free large-board tasks."""
    blas_cap = _large_board_worker_blas_threads()
    for env_key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        existing = os.environ.get(env_key, "").strip()
        if not (existing.isdigit() and 1 <= int(existing) <= blas_cap):
            os.environ[env_key] = str(blas_cap)
    proto_in = sys.stdin.buffer
    proto_out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    try:
        while True:
            hdr = _pipe_read_exact(proto_in, 8)
            if len(hdr) < 8:
                break
            nbytes = int.from_bytes(hdr, "little")
            raw = _pipe_read_exact(proto_in, nbytes)
            if len(raw) < nbytes:
                break
            try:
                op, args = pickle.loads(raw)
                if op == "pinout":
                    res = _subproc_extract_pinout(*args)
                elif op == "layout_audit":
                    board, intent, top_n, overrides, perf_enabled, perf_ratio = args
                    review = LayoutCache()
                    with (
                        performance_budget_scope(perf_enabled, ratio=perf_ratio),
                        review.scope(board),
                    ):
                        res = _run_layout_audit_with_overrides(
                            board,
                            intent,
                            top_n=top_n,
                            layout_limit_overrides=overrides,
                        )
                    # Ship measurements, never a second copy of the input board.
                    res = (res, review.snapshot[1:] if review.snapshot else None)
                else:
                    raise ValueError(f"Unsupported worker operation: {op}")
                reply = pickle.dumps((True, res), protocol=5)
            except Exception as exc:
                reply = pickle.dumps((False, f"{type(exc).__name__}: {exc}"), protocol=5)
            proto_out.write(len(reply).to_bytes(8, "little"))
            proto_out.write(reply)
    finally:
        with contextlib.suppress(OSError):
            proto_out.close()


class _LargeBoardWorker:
    """Lazy persistent helper subprocess to overlap Python-bound work across a second GIL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._queue: queue.Queue[tuple[str, tuple[Any, ...], Future[Any]] | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def _ensure_thread_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run_loop,
                name="eprjphys-large-board-ipc",
                daemon=True,
            )
            self._thread.start()

    def _ensure_proc_locked(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        env = dict(os.environ)
        blas_cap = _large_board_worker_blas_threads()
        for env_key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            existing = env.get(env_key, "").strip()
            if not (existing.isdigit() and 1 <= int(existing) <= blas_cap):
                env[env_key] = str(blas_cap)
        py_path = os.pathsep.join(p for p in sys.path if p)
        if py_path:
            env["PYTHONPATH"] = (
                f"{py_path}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else py_path
            )
        self._proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-c",
                "from eprjphys.server.http_bridge import _large_board_worker_loop; "
                "_large_board_worker_loop()",
            ],
            creationflags=_large_board_worker_creationflags(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        return self._proc

    def _kill_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            with contextlib.suppress(OSError):
                if proc.stdin is not None:
                    proc.stdin.close()
            with contextlib.suppress(OSError):
                if proc.poll() is None:
                    proc.terminate()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=0.5)
                    if proc.poll() is None:
                        proc.kill()
            with contextlib.suppress(OSError):
                if proc.stdout is not None:
                    proc.stdout.close()

    def _call_sync(
        self,
        op: str,
        args: tuple[Any, ...],
        cancel_event: threading.Event | None = None,
        deadline: float | None = None,
    ) -> Any:
        frame = pickle.dumps((op, args), protocol=5)
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                raise SolverWorkerError("Cancelled", error_code="CANCELLED")
            if deadline is not None and time.monotonic() >= deadline:
                raise SolverWorkerError(
                    "Large-board worker timed out", error_code="SOLVER_WORKER_TIMEOUT"
                )
            proc = self._ensure_proc_locked()
            assert proc.stdin is not None and proc.stdout is not None
            done = threading.Event()
            aborted: list[str] = []

            def _watch() -> None:
                while not done.wait(0.05):
                    if cancel_event is not None and cancel_event.is_set():
                        aborted.append("CANCELLED")
                        with contextlib.suppress(OSError):
                            if proc.poll() is None:
                                proc.kill()
                        return
                    if deadline is not None and time.monotonic() >= deadline:
                        aborted.append("SOLVER_WORKER_TIMEOUT")
                        with contextlib.suppress(OSError):
                            if proc.poll() is None:
                                proc.kill()
                        return

            watcher: threading.Thread | None = None
            if cancel_event is not None or deadline is not None:
                watcher = threading.Thread(target=_watch, daemon=True)
                watcher.start()
            try:
                proc.stdin.write(len(frame).to_bytes(8, "little"))
                proc.stdin.write(frame)
                proc.stdin.flush()
                hdr = _pipe_read_exact(proc.stdout, 8)
                if len(hdr) < 8:
                    raise EOFError("Large-board worker closed pipe")
                nbytes = int.from_bytes(hdr, "little")
                raw = _pipe_read_exact(proc.stdout, nbytes)
                if len(raw) < nbytes:
                    raise EOFError("Truncated reply from large-board worker")
            except Exception:
                done.set()
                self._kill_proc_locked()
                if aborted:
                    code = aborted[0]
                    raise SolverWorkerError(
                        "Large-board worker aborted", error_code=code
                    ) from None
                raise
            finally:
                done.set()
                if watcher is not None:
                    watcher.join(timeout=0.2)
        ok, payload = pickle.loads(raw)
        if not ok:
            raise RuntimeError(str(payload))
        return payload

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            op, args, fut, cancel_event, deadline = item
            if fut.cancelled():
                continue
            try:
                fut.set_result(self._call_sync(op, args, cancel_event, deadline))
            except BaseException as exc:
                fut.set_exception(exc)

    def submit(self, op: str, *args: Any) -> Future[Any]:
        fut: Future[Any] = Future()
        cancel_event = current_cancel.get()
        deadline = current_deadline.get()
        with self._lock:
            self._ensure_thread_locked()
        self._queue.put((op, args, fut, cancel_event, deadline))
        return fut

    def shutdown(self) -> None:
        with self._lock:
            self._kill_proc_locked()


_LARGE_BOARD_WORKER = _LargeBoardWorker()
atexit.register(_LARGE_BOARD_WORKER.shutdown)


_VOLATILE_PROJECT_JSON_KEYS: frozenset[str] = frozenset(
    {
        "updateTime",
        "modifyTime",
        "update_time",
        "modify_time",
        "lastModified",
        "exportTime",
        "timestamp",
    }
)


def _strip_volatile_project_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_volatile_project_json(v)
            for k, v in obj.items()
            if k not in _VOLATILE_PROJECT_JSON_KEYS
        }
    if isinstance(obj, list):
        return [_strip_volatile_project_json(item) for item in obj]
    return obj


def _canonical_upload_digest(raw_bytes: bytes, *, vcs_document_uuid: str | None = None) -> bytes:
    """Return a deterministic SHA-256 digest of uploaded board bytes.

    For ZIP-based archives (``.epro2``, ``.epcb2``, ``.epru``), hashes the sorted
    ``(member_name, member_bytes)`` pairs — skipping preview thumbnails and
    volatile timestamps inside ``project.json`` — so re-exporting an unchanged
    board with new ZIP/save timestamps still produces the exact same
    ``board_token`` and hits ``BoardCache`` + ``AnalysisCache``.
    Only managed VCS comparisons omit the active PCB's generated preview and
    session fields. Cache keys and restore verification keep the original data.
    """
    pcb_id = (vcs_document_uuid or "").strip().lower()
    if raw_bytes[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                h = hashlib.sha256(b"zip-v1\0")
                for info in sorted(zf.infolist(), key=lambda item: item.filename):
                    if info.is_dir():
                        continue
                    norm_name = info.filename.replace("\\", "/").lstrip("/")
                    if norm_name.lower().startswith("thumbnail/"):
                        continue
                    if pcb_id and norm_name.lower() == f"image/{pcb_id}.webp":
                        continue
                    name_bytes = info.filename.encode("utf-8", errors="replace")
                    data = zf.read(info.filename)
                    if pcb_id and norm_name.lower().endswith((".epru", ".epcb2")):
                        data = stable_pcb_headers(data, pcb_id)
                    if norm_name.lower() == "project.json" or norm_name.lower().endswith(
                        "/project.json"
                    ):
                        with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError):
                            parsed = json.loads(data.decode("utf-8"))
                            if isinstance(parsed, dict):
                                data = json.dumps(
                                    _strip_volatile_project_json(parsed),
                                    sort_keys=True,
                                    separators=(",", ":"),
                                    ensure_ascii=False,
                                ).encode("utf-8")
                    h.update(len(name_bytes).to_bytes(4, "big"))
                    h.update(name_bytes)
                    h.update(len(data).to_bytes(8, "big"))
                    h.update(data)
                return h.digest()
        except (zipfile.BadZipFile, OSError, RuntimeError, KeyError, ValueError):
            pass
    return hashlib.sha256(raw_bytes).digest()


def _matches_managed_upload(entry: CachedBoardEntry, data: bytes) -> bool:
    """Compare the authenticated file with the binding established by the last verified sync."""
    expected = getattr(entry, "managed_source_sha256", None)
    if expected:
        return hashlib.sha256(data).hexdigest() == expected
    raw = entry.raw_bytes
    return bool(raw and _canonical_upload_digest(raw) == _canonical_upload_digest(data))


def _inspect_board_bytes(
    cache: BoardCache,
    raw_bytes: bytes,
    raw_filename: Any,
    *,
    force_refresh: bool = False,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    project_name: str | None = None,
    intent_text: str | None = None,
    defer_baseline: bool = False,
    verify_document: bool = False,
    restore_transaction_id: str | None = None,
    accepted_copper: str | None = None,
    editor_text: str | None = None,
) -> dict[str, Any]:
    if not raw_bytes:
        raise BridgeValidationError("Uploaded board payload is empty.", error_code="INVALID_FILE")
    safe_name = _sanitize_upload_filename(raw_filename)
    safe_suffix = Path(safe_name).suffix.lower()
    early_fut_pins: Future[Any] | None = None
    if (
        (force_refresh or len(cache) == 0)
        and safe_suffix in {".epro2", ".eprj3"}
        and len(raw_bytes) >= 1_500_000
    ):
        with contextlib.suppress(Exception):
            early_fut_pins = _LARGE_BOARD_WORKER.submit(
                "pinout", raw_bytes, safe_name, project_name
            )
    if document_uuid == DEMO_PCB_UUID:
        intent_text = demo_intent_text()
    seed = _workspace_seed(safe_name, project_uuid, document_uuid, project_name)
    token_hash = hashlib.sha256(seed.encode("utf-8") + b"\0")
    token_hash.update(vault_key_fingerprint().encode())
    token_hash.update(_canonical_upload_digest(raw_bytes))
    board_token = token_hash.hexdigest()

    if verify_document:
        from eprjphys.adapters.pcb_documents import pcb_documents

        with tempfile.TemporaryDirectory(prefix="eprjphys_verify_") as folder:
            source = Path(folder) / safe_name
            source.write_bytes(raw_bytes)
            docs = pcb_documents(source)
        if len(docs) != 1 or not document_uuid or docs[0].document_uuid != document_uuid:
            raise BridgeValidationError("Expected a single PCB matching document_uuid.",
                                        error_code="TARGET_DOCUMENT_MISMATCH")

    entry = None if force_refresh else cache.get(board_token)
    cache_hit = entry is not None
    pre_bbox_list: list[float] | None = None
    pre_large_assessment: Any = None
    pre_workspace_info: dict[str, Any] | None = None
    if entry is None:
        with tempfile.TemporaryDirectory(prefix="eprjphys_bridge_") as tmpdir:
            tmp_path = Path(tmpdir) / safe_name
            tmp_path.write_bytes(raw_bytes)
            is_kicad = safe_suffix == ".kicad_pcb"
            fut_pins: Future[Any] | None = early_fut_pins
            if (
                fut_pins is None
                and not is_kicad
                and safe_suffix in {".epro2", ".eprj3"}
                and len(raw_bytes) >= 1_500_000
            ):
                with contextlib.suppress(Exception):
                    fut_pins = _LARGE_BOARD_WORKER.submit(
                        "pinout", raw_bytes, safe_name, project_name
                    )
            try:
                board = load_kicad_board(tmp_path) if is_kicad else load_jlc_board(tmp_path)
            except (
                zipfile.BadZipFile,
                KeyError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                FileNotFoundError,
            ) as exc:
                eda_label = "KiCad" if is_kicad else "JLC EDA"
                raise BridgeValidationError(
                    f"Failed to parse uploaded {eda_label} file '{safe_name}': {exc}",
                    error_code="INVALID_FILE",
                ) from exc
            except ValueError as exc:
                if is_kicad:
                    raise BridgeValidationError(
                        f"Failed to parse uploaded KiCad file '{safe_name}': {exc}",
                        error_code="INVALID_FILE",
                    ) from exc
                raise

            pins = None
            if fut_pins is not None:
                with contextlib.suppress(Exception):
                    pins = fut_pins.result(timeout=15.0)
            if pins is None and safe_suffix in {".epro2", ".eprj3"}:
                with contextlib.suppress(ValueError, KeyError, OSError, zipfile.BadZipFile):
                    pins = extract_project_pinout(
                        tmp_path, board=board, project_name=project_name, include_pcb_parity=False
                    )
            intent = draft_power_intent_from_board(board, pinout=pins)
            geometry_hash = compute_geometry_hash(board)
            sealed_raw = _BOARD_BOX.seal(raw_bytes, aad=board_token.encode())

        carried = cache.get_saved_intent(seed)
        if carried is not None:
            saved_intent, saved_extra, saved_path = carried
            effective_intent = complete_rail_roles(saved_intent, intent)
        else:
            effective_intent = intent
            saved_extra = {}
            saved_path = None
        entry = CachedBoardEntry(
            board_token=board_token,
            filename=safe_name,
            board=board,
            intent=effective_intent,
            draft_intent=intent,
            geometry_hash=geometry_hash,
            _sealed_raw=sealed_raw,
            _pins=pins,
            source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            project_uuid=project_uuid,
            document_uuid=document_uuid,
            project_name=project_name,
            workspace_seed=seed,
            extra_rail_fields=saved_extra,
            intent_path=saved_path,
            intent_source="intent_file" if saved_path else "manual" if carried else "auto_draft",
        )
        cache.put(entry)
        if force_refresh:
            if return_path_cache is not None:
                return_path_cache.clear(geometry_hash)
            if impedance_cache is not None:
                impedance_cache.clear(geometry_hash)
            if layout_audit_cache is not None:
                layout_audit_cache.clear(geometry_hash)
    else:
        carried = cache.get_saved_intent(seed)
        if not entry.geometry_hash:
            entry.geometry_hash = compute_geometry_hash(entry.board)
        # A cache hit can have different ZIP bytes. Keep the exact latest export for VCS.
        source_sha = hashlib.sha256(raw_bytes).hexdigest()
        if entry._sealed_raw is None or entry.source_sha256 != source_sha:
            entry._sealed_raw = _BOARD_BOX.seal(raw_bytes, aad=board_token.encode())
            entry.source_sha256 = source_sha
        entry.filename = safe_name
        if project_uuid:
            entry.project_uuid = project_uuid
        if project_name:
            entry.project_name = project_name
        if not entry.workspace_seed:
            entry.workspace_seed = seed

    board = entry.board
    bbox_list = pre_bbox_list if pre_bbox_list is not None else _board_bbox_list(board)
    large_assessment = (
        pre_large_assessment
        if pre_large_assessment is not None
        else assess_large_project(board, bbox_mm=bbox_list, dx_mm=0.5)
    )
    workspace_info = (
        pre_workspace_info
        if pre_workspace_info is not None
        else _sync_managed_workspace(
            raw_bytes,
            safe_name,
            project_uuid=project_uuid or entry.project_uuid,
            document_uuid=document_uuid,
            project_name=project_name or entry.project_name,
            intent_text=intent_text,
            defer_baseline_commit=defer_baseline or bool(large_assessment.is_large),
            restore_transaction_id=restore_transaction_id,
            accepted_copper=accepted_copper,
            editor_text=editor_text,
        )
    )
    entry.pending_board_path = workspace_info.get("pending_workspace", {}).get("board_path")
    entry.managed_source_sha256 = workspace_info.get("source_sha256")
    entry.workspace_error = workspace_info.get("workspace_error")
    entry.workspace_error_detail = workspace_info.get("workspace_error_detail")
    if entry.workspace_error:
        entry.managed_workspace_root = None
        entry.managed_board_path = None
    else:
        entry.managed_workspace_root = workspace_info["repo_root"]
        entry.managed_board_path = workspace_info["board_path"]
        if carried is None and entry.intent_path is None and workspace_info.get("intent_path"):
            entry.intent_path = workspace_info["intent_path"]
            _load_intent_into_entry(entry, Path(entry.intent_path))
    if carried is None and intent_text is not None and entry.intent_path is None:
        # Workspace unavailable (read-only home, …): still apply the shipped intent in memory.
        with tempfile.TemporaryDirectory(prefix="eprjphys_intent_") as tmpdir:
            tmp_intent = Path(tmpdir) / "power-intent.yaml"
            tmp_intent.write_text(intent_text, encoding="utf-8")
            _load_intent_into_entry(entry, tmp_intent)
        entry.intent_path = None

    rails_payload, default_rail = _build_rails_payload(
        board, entry.intent, profiles=entry.net_layer_profiles
    )
    layers = [layer.name for layer in board.copper_layers()]
    large_project = large_assessment.to_dict()
    host_budget = compute_performance_budget(PERFORMANCE_MODE_RATIO, enabled=True)
    host_perf_profile = host_budget.to_public_dict()
    payload: dict[str, Any] = {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": entry.geometry_hash,
        "cache_hit": cache_hit,
        "filename": entry.filename,
        "parse_warnings": list(board.parse_warnings),
        "board_summary": {
            "board_name": board.name,
            "net_names": sorted(key for key in board.nets if key),
            "component_refs": sorted({c.refdes for c in board.components if c.refdes}),
            "layers": layers,
            "layer_displays": [layer_display_name(name) for name in layers],
            "bbox_mm": bbox_list,
            "counts": {
                "copper_layers": len(layers),
                "nets": len(board.nets),
                "traces": len(board.traces),
                "vias": len(board.vias),
                "polygons": len(board.polygons),
                "pads": len(board.pads),
                "keepouts": len(board.keepouts),
            },
            "large_project": large_project,
            "host_perf_profile": host_perf_profile,
        },
        "rails": rails_payload,
        "default_rail": default_rail,
    }
    unassigned_by_net: dict[str, bool] = {}
    unassigned_traces = 0
    for tr in board.traces:
        flag = unassigned_by_net.get(tr.net)
        if flag is None:
            flag = is_unassigned_net_name(tr.net)
            unassigned_by_net[tr.net] = flag
        if flag:
            unassigned_traces += 1
    if unassigned_traces:
        payload["board_summary"]["counts"]["unassigned_traces"] = unassigned_traces
    if entry.workspace_error:
        payload["workspace_error"] = entry.workspace_error
        payload["workspace_error_detail"] = entry.workspace_error_detail
        if workspace_info.get("history_workspace"):
            payload["history_workspace"] = workspace_info["history_workspace"]
        if entry.pending_board_path:
            payload["pending_workspace"] = workspace_info["pending_workspace"]
    else:
        payload["workspace"] = workspace_info
        if workspace_info.get("editor_source_saved"):
            payload["editor_source_saved"] = True
    if large_assessment.is_large and not cache_hit:
        with contextlib.suppress(Exception):
            entry.get_discretization(
                0.5,
                max(500_000, host_budget.max_grid_cells),
                preset=entry.intent.stackup_preset,
            )
    git_rev = (
        _fast_detect_git_revision(entry.managed_board_path) if entry.managed_board_path else None
    )
    if git_rev is None and entry.managed_workspace_root:
        git_rev = _fast_detect_git_revision(entry.managed_workspace_root)
    if git_rev is None and not large_assessment.is_large:
        git_rev = _fast_detect_git_revision(Path.cwd())
    if git_rev is not None:
        payload["git_revision"] = git_rev
    entry.last_inspect_payload = dict(payload)
    return payload


def _resolve_cached_rail_inputs(
    entry: CachedBoardEntry,
    req: dict[str, Any],
) -> tuple[str, list[str], list[str], float, float]:
    board = entry.board
    intent = entry.intent
    net_raw = req.get("net")
    if net_raw is not None and not isinstance(net_raw, str):
        raise BridgeValidationError("Parameter 'net' must be a string.")
    if net_raw is not None and is_unassigned_net_name(net_raw):
        raise BridgeValidationError("Parameter 'net' must be an assigned PCB net name.")
    net_str = net_raw.strip() if net_raw is not None else None

    if net_str is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = pick_default_rail(
            board, intent if intent.rails else entry.draft_intent
        )
    else:
        target_net = net_str
        matching = intent.get_rail(net_str)
        if matching is None and entry.draft_intent:
            matching = entry.draft_intent.get_rail(net_str)
        pad_refs = sorted(dict.fromkeys(p.refdes for p in board.pads_on_net(net_str) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs] if matching is not None else []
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
            else UNIT_CURRENT_A
        )

    valid_net_refs = sorted(
        dict.fromkeys(p.refdes for p in board.pads_on_net(target_net) if p.refdes)
    )
    valid_ref_set = set(valid_net_refs)

    req_src = req.get("source_refs")
    req_snk = req.get("sink_refs")
    if req_src is not None and not isinstance(req_src, list):
        raise BridgeValidationError("Parameter 'source_refs' must be a list of designators.")
    if req_snk is not None and not isinstance(req_snk, list):
        raise BridgeValidationError("Parameter 'sink_refs' must be a list of designators.")

    srcs = [str(s).strip() for s in req_src if str(s).strip()] if isinstance(req_src, list) else []
    snks = [str(s).strip() for s in req_snk if str(s).strip()] if isinstance(req_snk, list) else []

    if srcs:
        missing_src = [r for r in srcs if r not in valid_ref_set]
        if missing_src:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"source_refs {missing_src} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的供电端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_src)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择供电端，或留空交由系统自动识别"],
            )
    if snks:
        missing_snk = [r for r in snks if r not in valid_ref_set]
        if missing_snk:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"sink_refs {missing_snk} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的负载端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_snk)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择负载端，或留空交由系统自动识别"],
            )

    final_src = sorted(dict.fromkeys(srcs or auto_src))
    final_snk = sorted(dict.fromkeys(snks or auto_snk))
    overlap_refs = sorted(set(final_src) & set(final_snk))
    if overlap_refs:
        raise BridgeValidationError(
            f"source_refs and sink_refs overlap on net '{target_net}': {overlap_refs}",
            error_code="INVALID_PARAM",
            user_title="供电端与负载端器件重复",
            user_message=f"器件 {', '.join(overlap_refs)} 不能同时作为供电端和负载端。",
            hints=["请将供电端和负载端分别指定为不同的器件编号"],
        )

    if not final_src or not final_snk:
        raise BridgeValidationError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk}).",
            error_code="NO_ANALYZABLE_RAIL",
        )

    v_raw = req.get("voltage_v")
    i_raw = req.get("current_a")
    voltage_v = (
        _parse_finite_float(
            v_raw, "voltage_v", min_val=0.0, max_val=MAX_VOLTAGE_V, exclusive_min=True
        )
        if v_raw is not None
        else float(auto_v)
    )
    current_a = (
        _parse_finite_float(
            i_raw, "current_a", min_val=0.0, max_val=MAX_CURRENT_A, exclusive_min=True
        )
        if i_raw is not None
        else float(auto_i)
    )
    return target_net, final_src, final_snk, voltage_v, current_a


_LINE_KEYS = (
    "routes_mm", "clearances_mm", "segment_count", "target_width_mm",
    "neck_width_mm", "original_width_mm", "max_offset_mm", "start_mm", "end_mm",
)


def _format_patches_payload(patch_res: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    patches_payload = []
    for p in patch_res.patches:
        native_ok = p.kind in _NATIVE_VIA_PATCH_KINDS
        widen_extra: dict[str, Any] = {}
        if native_ok:
            px_mm = float(p.params["x_mm"])
            py_mm = float(p.params["y_mm"])
            drill_mm = float(p.params.get("drill_mm", 0.3))
            pad_mm = float(p.params.get("pad_mm", max(drill_mm * 2.0, 0.5)))
            hole_mil = max(round(drill_mm * MM_TO_MIL, 2), 4.0)
            diameter_mil = max(round(pad_mm * MM_TO_MIL, 2), round(hole_mil + 4.0, 2))
            if diameter_mil <= hole_mil:
                diameter_mil = round(hole_mil + 4.0, 2)
        else:
            start = p.params.get("start_mm", (0.0, 0.0))
            end = p.params.get("end_mm", (0.0, 0.0))
            sx_mm, sy_mm = float(start[0]), float(start[1])
            ex_mm, ey_mm = float(end[0]), float(end[1])
            px_mm = 0.5 * (sx_mm + ex_mm)
            py_mm = 0.5 * (sy_mm + ey_mm)
            hole_mil = None
            diameter_mil = None
            if p.kind in LINE_KINDS:
                raw_cur_w = p.params.get("original_width_mm")
                if raw_cur_w is None:
                    raw_cur_w = p.params.get("current_width_mm")
                raw_tgt_w = p.params.get("target_width_mm")
                if raw_tgt_w is None:
                    raw_tgt_w = p.params.get("new_width_mm")
                if raw_tgt_w is None:
                    raw_tgt_w = p.params.get("width_mm")
                cur_w_mm = _q0(float(raw_cur_w), PREC_MM) if raw_cur_w is not None else None
                tgt_w_mm = _q0(float(raw_tgt_w), PREC_MM) if raw_tgt_w is not None else None
                tgt_w_mil = _mm_to_mil(float(raw_tgt_w)) if raw_tgt_w is not None else None
                raw_segs = p.params.get("segments_mm")
                segs_mm: list[list[list[float]]] = []
                segs_mil: list[list[list[float]]] = []
                if isinstance(raw_segs, (list, tuple)) and raw_segs:
                    for seg in raw_segs:
                        if isinstance(seg, (list, tuple)) and len(seg) >= 2:
                            s0, s1 = seg[0], seg[1]
                            if len(s0) >= 2 and len(s1) >= 2:
                                ax, ay = float(s0[0]), float(s0[1])
                                bx, by = float(s1[0]), float(s1[1])
                                segs_mm.append(
                                    [
                                        [_q0(ax, PREC_MM), _q0(ay, PREC_MM)],
                                        [_q0(bx, PREC_MM), _q0(by, PREC_MM)],
                                    ]
                                )
                                segs_mil.append(
                                    [
                                        [_mm_to_mil(ax), _mm_to_mil(ay)],
                                        [_mm_to_mil(bx), _mm_to_mil(by)],
                                    ]
                                )
                if not segs_mm:
                    segs_mm = [
                        [
                            [_q0(sx_mm, PREC_MM), _q0(sy_mm, PREC_MM)],
                            [_q0(ex_mm, PREC_MM), _q0(ey_mm, PREC_MM)],
                        ]
                    ]
                    segs_mil = [
                        [
                            [_mm_to_mil(sx_mm), _mm_to_mil(sy_mm)],
                            [_mm_to_mil(ex_mm), _mm_to_mil(ey_mm)],
                        ]
                    ]
                widen_extra = {
                    "start_mm": [_q0(sx_mm, PREC_MM), _q0(sy_mm, PREC_MM)],
                    "end_mm": [_q0(ex_mm, PREC_MM), _q0(ey_mm, PREC_MM)],
                    "start_mil": [_mm_to_mil(sx_mm), _mm_to_mil(sy_mm)],
                    "end_mil": [_mm_to_mil(ex_mm), _mm_to_mil(ey_mm)],
                    "segments_mm": segs_mm,
                    "segments_mil": segs_mil,
                    "segment_count": len(segs_mm),
                    "current_width_mm": cur_w_mm,
                    "target_width_mm": tgt_w_mm,
                    "target_width_mil": tgt_w_mil,
                }

        pdesc = describe_patch(
            kind=p.kind.value,
            net=p.net,
            layer=p.layer,
            x_mm=px_mm,
            y_mm=py_mm,
            native_supported=native_ok,
            params=dict(p.params),
        )
        patch_entry: dict[str, Any] = {
            "patch_id": p.patch_id,
            "kind": p.kind.value,
            "kind_label": pdesc["kind_label"],
            "net": p.net,
            "layer": p.layer,
            "layer_display": pdesc["layer_display"],
            "start_layer": p.params.get("start_layer"),
            "end_layer": p.params.get("end_layer"),
            "description": pdesc["explanation"],
            "rationale_raw": p.rationale or "",
            "title": pdesc["title"],
            "action_text": pdesc["action_text"],
            "signal_net": p.params.get("signal_net"),
            "explanation": pdesc["explanation"],
            "fix_suggestion": pdesc["fix_suggestion"],
            "x_mm": _q0(px_mm, PREC_MM),
            "y_mm": _q0(py_mm, PREC_MM),
            "x_mil": _mm_to_mil(px_mm),
            "y_mil": _mm_to_mil(py_mm),
            "hole_mil": hole_mil,
            "diameter_mil": diameter_mil,
            "zoom_box_mil": _zoom_box_mil(px_mm, py_mm),
            "native_supported": native_ok,
            "rc_score": p.params.get("rc_score"),
            "dual_layer_copper": p.params.get("dual_layer_copper"),
            "est_loop_inductance_nh": p.params.get("est_loop_inductance_nh"),
            "est_r_reduction_pct": p.params.get("est_r_reduction_pct"),
        }
        if p.kind == PatchKind.ADD_STITCHING_VIA:
            # Preserve the same snapped geometry for what-if, selection and native writes.
            patch_entry.update(
                resolved_finding_ids=list(p.params.get("resolved_finding_ids", ())),
                x_mm=px_mm, y_mm=py_mm, drill_mm=drill_mm, pad_mm=pad_mm,
                hole_mil=drill_mm * MM_TO_MIL, diameter_mil=pad_mm * MM_TO_MIL,
            )
        if widen_extra:
            patch_entry.update(widen_extra)
        if is_line_plan(p):
            # The iframe's native writer is via-only. Pass the exact geometry
            # to the simulator, never reinterpret a shove as a centered width.
            patch_entry.update({k: p.params[k] for k in _LINE_KEYS if k in p.params})
        patches_payload.append(patch_entry)

    downgraded_payload = []
    for d in patch_res.downgrade_advice:
        ddesc = describe_downgraded(
            kind=d.kind.value,
            net=d.net,
            layer=d.layer,
            x_mm=float(d.x_mm),
            y_mm=float(d.y_mm),
            blocking_reason=d.blocking_reason,
        )
        downgraded_payload.append(
            {
                "candidate_id": d.candidate_id,
                "kind": d.kind.value,
                "kind_label": ddesc["kind_label"],
                "net": d.net,
                "layer": d.layer,
                "layer_display": ddesc["layer_display"],
                "x_mm": _q0(d.x_mm, PREC_MM),
                "y_mm": _q0(d.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(d.x_mm),
                "y_mil": _mm_to_mil(d.y_mm),
                "zoom_box_mil": _zoom_box_mil(d.x_mm, d.y_mm),
                "blocking_reason": d.blocking_reason,
                "blocking_reason_label": ddesc["blocking_reason_label"],
                "advice": ddesc["fix_suggestion"],
                "advice_raw": d.advice,
                "title": ddesc["title"],
                "explanation": ddesc["explanation"],
                "fix_suggestion": ddesc["fix_suggestion"],
            }
        )
    return patches_payload, downgraded_payload


def _parse_optional_float_map(raw: Any, name: str) -> dict[str, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BridgeValidationError(
            f"Parameter '{name}' must be an object mapping refdes to float."
        )
    out: dict[str, float] = {}
    for key, val in raw.items():
        ref = str(key).strip()
        if not ref or val is None:
            continue
        fv = _parse_finite_float(val, f"{name}.{ref}", min_val=0.0)
        out[ref] = fv
    return out


def _parse_device_powers_from_req(req: Mapping[str, Any]) -> dict[str, float] | None:
    raw_map = req.get("device_powers_w")
    raw_list = req.get("devices")
    if raw_map is None and raw_list is None:
        return None
    powers: dict[str, float] = {}
    if raw_map is not None:
        parsed = _parse_optional_float_map(raw_map, "device_powers_w")
        if parsed:
            powers.update(parsed)
    if raw_list is not None:
        if not isinstance(raw_list, list):
            raise BridgeValidationError("Parameter 'devices' must be a list of device objects.")
        for item in raw_list:
            if not isinstance(item, Mapping):
                continue
            ref = str(item.get("refdes") or "").strip()
            p_raw = item.get("dissipation_w")
            if p_raw is None:
                p_raw = item.get("power_w")
            if ref and p_raw is not None:
                powers[ref] = _parse_finite_float(p_raw, f"devices.{ref}", min_val=0.0)
    return powers


def _dc_port_radius(req: Mapping[str, Any]) -> float | None:
    value = req.get("port_radius_mm")
    if value is None:
        return None
    return _parse_finite_float(value, "port_radius_mm", min_val=0.02, max_val=5.0)


def _extract_phase3_request_options(
    entry: CachedBoardEntry,
    req: Mapping[str, Any],
    target_net: str,
) -> dict[str, Any]:
    """Extract & merge optional per-load currents/weights, device powers, loop GND, and ROI."""
    req_sc = _parse_optional_float_map(req.get("sink_currents"), "sink_currents")
    raw_sw = (
        req.get("sink_weights") if req.get("sink_weights") is not None else req.get("load_weights")
    )
    req_sw = _parse_optional_float_map(raw_sw, "sink_weights")
    req_dev = _parse_device_powers_from_req(req)

    # Merge cached per-board intent extras when request did not override them.
    extra = entry.extra_rail_fields.get(target_net) or {}
    rail = entry.intent.get_rail(target_net)
    if req_sc is None:
        req_sc = extra.get("sink_currents") or (rail.sink_currents if rail else None)
    if req_sw is None:
        req_sw = extra.get("sink_weights") or (rail.sink_weights if rail else None)

    if req_dev is None and entry.intent.devices:
        intent_devs = {
            d.refdes: float(d.dissipation_w)
            for d in entry.intent.devices
            if d.refdes and d.dissipation_w is not None and d.dissipation_w > 0.0
        }
        if intent_devs:
            req_dev = intent_devs

    include_loop_gnd = bool(req.get("include_loop_gnd", False))
    gnd_raw = req.get("gnd_net")
    if gnd_raw is not None and not isinstance(gnd_raw, str):
        raise BridgeValidationError("Parameter 'gnd_net' must be a string.")
    gnd_net = gnd_raw.strip() if isinstance(gnd_raw, str) and gnd_raw.strip() else None
    if gnd_net is None and extra.get("return_gnd_net"):
        gnd_net = str(extra["return_gnd_net"])

    roi_bc_raw = req.get("roi_bc_mode")
    if roi_bc_raw is None or (isinstance(roi_bc_raw, str) and not roi_bc_raw.strip()):
        roi_bc_mode = "flux_matched"
    elif isinstance(roi_bc_raw, str) and roi_bc_raw.strip() in {"flux_matched", "schur"}:
        roi_bc_mode = roi_bc_raw.strip()
    else:
        raise BridgeValidationError(
            "Parameter 'roi_bc_mode' must be 'flux_matched' or 'schur'."
        )
    roi_zoom = bool(req.get("roi_zoom", False)) or roi_bc_mode == "schur"
    calibrate_vias = bool(req.get("calibrate_vias", False))
    port_radius_mm = _dc_port_radius(req)
    roi_dx_raw = req.get("roi_dx_mm")
    roi_dx_mm = (
        _parse_finite_float(roi_dx_raw, "roi_dx_mm", min_val=0.01, max_val=MAX_DX_MM)
        if roi_dx_raw is not None
        else None
    )
    return {
        "sink_currents": req_sc or None,
        "sink_weights": req_sw or None,
        "device_powers_w": req_dev or None,
        "include_loop_gnd": include_loop_gnd,
        "gnd_net": gnd_net,
        "roi_zoom": roi_zoom,
        "roi_bc_mode": roi_bc_mode,
        "calibrate_vias": calibrate_vias,
        "port_radius_mm": port_radius_mm,
        "roi_dx_mm": roi_dx_mm,
    }


def _dc_scan_grid_key(board, dx_mm, limit):
    """Caps above the complete copper envelope cannot coarsen a DC rail."""
    from eprjphys.solvers.mesh_25d import _board_extent_mm

    left, bottom, right, top = _board_extent_mm(board)
    # Custom land polygons can extend beyond the nominal pad dimensions.
    for pad in board.pads:
        for polygon in pad.copper_polygons:
            for x, y in polygon.exterior_mm:
                left, right = min(left, x), max(right, x)
                bottom, top = min(bottom, y), max(top, y)
    nx = math.ceil((right - left) / dx_mm) + 2
    ny = math.ceil((top - bottom) / dx_mm) + 2
    return min(limit, nx * ny * len(board.copper_layers()))


def _screening_limits(req: Mapping[str, Any]) -> dict[str, float]:
    try:
        return screening_options(req)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_PARAM") from exc


def _screening_context(entry: CachedBoardEntry, req: Mapping[str, Any], net: str) -> dict[str, Any]:
    rail = entry.intent.get_rail(net)
    if rail is None and entry.draft_intent:
        rail = entry.draft_intent.get_rail(net)
    limits = dict(_screening_limits(req))
    rules = req.get("rule_overrides")
    if isinstance(rules, Mapping):
        if "max_density_a_mm2" not in limits and rules.get("j_error_a_mm2") is not None:
            with contextlib.suppress(TypeError, ValueError):
                val = float(rules["j_error_a_mm2"])
                if math.isfinite(val) and val > 0.0:
                    limits["max_density_a_mm2"] = val
        if "max_via_rise_c" not in limits and rules.get("via_target_temp_rise_c") is not None:
            with contextlib.suppress(TypeError, ValueError):
                val = float(rules["via_target_temp_rise_c"])
                if math.isfinite(val) and val > 0.0:
                    limits["max_via_rise_c"] = val
    policy = EnvelopePolicy.from_options(
        entry.intent.analysis.get("safe_current_envelope") or {}, limits
    )
    return {
        "version": 2,
        "supply_limit_a": rail.supply_limit_a if rail else None,
        "load_limits_a": rail.load_limits_a if rail else {},
        "policy": asdict(policy),
        "optional_load_refs": list(rail.optional_load_refs) if rail else [],
        "return_gnd_net": rail.return_gnd_net if rail else None,
        "nominal_currents": nominal_loads(entry.intent.analysis, net),
    }


def _dc_plan(
    entry: CachedBoardEntry,
    req: Mapping[str, Any],
    target_net: str,
    voltage_v: float,
    current_a: float,
    temp_c: float,
    options: Mapping[str, Any],
    srcs: list[str],
    snks: list[str],
) -> DCPrecheck:
    rules = req.get("rule_overrides")
    rail = entry.intent.get_rail(target_net)
    if rail is None and entry.draft_intent:
        rail = entry.draft_intent.get_rail(target_net)
    try:
        return resolve_precheck(
            rail,
            voltage_v=voltage_v,
            current_a=current_a if req.get("current_a") is not None else None,
            sink_currents=options["sink_currents"],
            sink_weights=options["sink_weights"],
            temp_c=temp_c,
            voltage_override=req.get("voltage_v") is not None,
            source_refs=srcs,
            sink_refs=snks,
            sink_override=bool(req.get("sink_refs")),
            source_override=bool(req.get("source_refs")),
            loads_override=any(
                req.get(k) is not None for k in ("sink_currents", "sink_weights", "load_weights")
            ),
            mode=req.get("analysis_mode", "auto"),
            budget_mv=req.get("max_ir_drop_mv"),
            warn_pct=req.get("drop_pct") or (
                rules.get("drop_warn_pct") if isinstance(rules, dict) else None
            ),
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_PARAM") from exc


def _audit_geometry_key(geometry_hash: str, intent: PowerIntent) -> str:
    if not intent.stackup_preset:
        return geometry_hash
    return f"{geometry_hash}:{canonical_json_fingerprint(intent.stackup_preset)}"


def _layout_input_hash(board, intent) -> str:
    """Physical copper alone cannot distinguish a fitted cap from a DNP.

    Do not persist component fields or project metadata in the cache key.
    """
    context = {
        "layout": layout_cache_inputs(board),
        "components": [
            [
                c.refdes,
                c.layer,
                c.x_mm,
                c.y_mm,
                c.value,
                c.part_class,
                c.footprint,
                c.footprint_name,
                c.attributes,
                c.dnp,
                c.pin_functions,
                c.pin_types,
            ]
            for c in sorted(board.components, key=lambda c: c.refdes)
        ],
        "stackup": intent.stackup_preset,
        "grounds": sorted(intent.ground_nets),
        "rails": [
            [r.net, r.return_gnd_net, r.max_current_a, sorted(r.source_refs), sorted(r.load_refs)]
            for r in intent.rails
        ],
        "caps": intent.models.get("capacitors"),
    }
    return hashlib.sha256(json.dumps(context, sort_keys=True, default=str).encode()).hexdigest()


def _build_analysis_cache_key(
    *,
    geometry_hash: str,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    explicit_sinks: bool,
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    context: Mapping[str, Any] | None = None,
    performance_mode: bool = False,
    skip_board_audits: bool = False,
) -> str:
    """Canonical SHA-256 cache key for `/api/v1/analyze` (intentionally excludes `top_n`)."""
    canonical: dict[str, Any] = {
        "schema": CACHE_SCHEMA_VERSION,
        "trace_widening": not widening_disabled(PatchKind.WIDEN_TRACE),
        "dc_reference": 2,
        "context": context,
        "geometry_hash": geometry_hash,
        "net": target_net,
        "source_refs": sorted(srcs),
        "sink_refs": sorted(snks),
        "explicit_sinks": bool(explicit_sinks),
        "voltage_v": round(float(voltage_v), 6),
        "current_a": round(float(current_a), 6),
        "dx_mm": round(float(dx_mm), 6),
        "coupled": bool(coupled),
        "skip_return_path": bool(skip_return_path),
        "ambient_temp_c": round(float(ambient_temp_c), 4),
    }
    if sink_currents:
        canonical["sink_currents"] = {
            k: round(float(v), 6) for k, v in sorted(sink_currents.items())
        }
    if sink_weights:
        canonical["sink_weights"] = {k: round(float(v), 6) for k, v in sorted(sink_weights.items())}
    if device_powers_w:
        canonical["device_powers_w"] = {
            k: round(float(v), 6) for k, v in sorted(device_powers_w.items())
        }
    if include_loop_gnd:
        canonical["include_loop_gnd"] = True
        if gnd_net:
            canonical["gnd_net"] = gnd_net
    if roi_zoom:
        canonical["roi_zoom"] = True
        if roi_dx_mm is not None:
            canonical["roi_dx_mm"] = round(float(roi_dx_mm), 6)
    if roi_bc_mode != "flux_matched":
        canonical["roi_bc_mode"] = roi_bc_mode
    if calibrate_vias:
        canonical["calibrate_vias"] = True
    if port_radius_mm is not None:
        canonical["port_radius_mm"] = round(float(port_radius_mm), 6)
    if performance_mode:
        canonical["performance_mode"] = True
    if skip_board_audits:
        canonical["skip_board_audits"] = True
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


_FINDING_GUIDANCE_KEYS: tuple[str, ...] = (
    "rule_code",
    "headline",
    "measured",
    "limit",
    "unit",
    "measured_text",
    "limit_text",
    "why",
    "fix_steps",
)


def _guidance_fields(desc: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the structured plain-language guidance fields produced by ``describe_*``."""
    out: dict[str, Any] = {}
    for key in _FINDING_GUIDANCE_KEYS:
        if key in desc:
            val = desc[key]
            out[key] = list(val) if isinstance(val, list) else val
    return out


# Patch kinds that can fix each finding category, and the max distance (mm) between the
# finding location and a patch for the patch to count as "this finding's fix".
_FINDING_PATCH_KINDS: dict[str, frozenset[str]] = {
    "via": frozenset({"add_current_via"}),
    "ir_drop": frozenset({*LINE_KINDS, "add_current_via"}),
    "thermal": frozenset({"add_thermal_via", "add_current_via", *LINE_KINDS}),
}
_FINDING_PATCH_RADIUS_MM: dict[str, float] = {
    "via": 3.0,
    "ir_drop": 4.0,
    "thermal": 5.0,
}


def _patch_anchor_points(patch: Mapping[str, Any]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    with contextlib.suppress(TypeError, ValueError):
        pts.append((float(patch["x_mm"]), float(patch["y_mm"])))
    for key in ("start_mm", "end_mm"):
        val = patch.get(key)
        if isinstance(val, (list, tuple)) and len(val) == 2:
            with contextlib.suppress(TypeError, ValueError):
                pts.append((float(val[0]), float(val[1])))
    return pts


def _patch_distance_mm(patch: Mapping[str, Any], fx: float, fy: float) -> float | None:
    """Distance from a finding to a patch: to the whole segment for widen patches."""
    seg = [patch.get("start_mm"), patch.get("end_mm")]
    if all(isinstance(v, (list, tuple)) and len(v) == 2 for v in seg):
        with contextlib.suppress(TypeError, ValueError):
            (x0, y0), (x1, y1) = ((float(v[0]), float(v[1])) for v in seg)  # type: ignore[index]
            dx, dy = x1 - x0, y1 - y0
            len2 = dx * dx + dy * dy
            u = (
                0.0
                if len2 <= 1e-12
                else max(0.0, min(1.0, ((fx - x0) * dx + (fy - y0) * dy) / len2))
            )
            return math.hypot(x0 + u * dx - fx, y0 + u * dy - fy)
    pts = _patch_anchor_points(patch)
    if not pts:
        return None
    return min(math.hypot(px - fx, py - fy) for px, py in pts)


def _link_findings_to_patches(
    findings: list[dict[str, Any]],
    patches: list[dict[str, Any]],
) -> None:
    """Attach nearby fixing patches to each finding and turn vague advice into numbers.

    Return-path fixes have already been attached by the planner using the
    exact finding ID. Only power and thermal findings use a distance heuristic.
    """
    for f in findings:
        cat = str(f.get("category") or "")
        kinds = _FINDING_PATCH_KINDS.get(cat)
        if not kinds:
            f.setdefault("fix_patch_ids", [])
            continue
        try:
            fx, fy = float(f["x_mm"]), float(f["y_mm"])
        except (KeyError, TypeError, ValueError):
            f.setdefault("fix_patch_ids", [])
            continue
        radius = _FINDING_PATCH_RADIUS_MM.get(cat, 4.0)
        if f.get("fix_radius_mm") == 0.0:
            radius = math.inf
        f_net = str(f.get("net") or "")
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for idx, patch in enumerate(patches):
            if str(patch.get("kind")) not in kinds:
                continue
            p_net = str(patch.get("net") or "")
            if p_net != f_net:
                continue
            dist = _patch_distance_mm(patch, fx, fy)
            if dist is None:
                continue
            if dist <= radius:
                scored.append((dist, idx, patch))
        scored.sort(key=lambda item: (item[0], item[1]))
        linked = [item[2] for item in scored]
        if f.get("fix_radius_mm") == 0.0:
            linked = sorted(
                (p for p in linked if p.get("kind") in LINE_KINDS),
                key=lambda p: (float(p.get("current_width_mm") or 99.0), str(p.get("patch_id"))),
            )
        f["fix_patch_ids"] = [str(p["patch_id"]) for p in linked if p.get("patch_id")]
        f["fix_native"] = any(bool(p.get("native_supported")) for p in linked)
        actions = [str(p["action_text"]) for p in linked if p.get("action_text")]
        if not actions:
            continue
        steps = [str(s) for s in (f.get("fix_steps") or [])]
        widen = [str(p["action_text"]) for p in linked if p.get("kind") in LINE_KINDS]
        vias = [p for p in linked if p.get("kind") not in LINE_KINDS]
        via_text = ""
        if vias:
            native_suffix = (
                "（插件已算好位置，可一键放置）"
                if any(bool(p.get("native_supported")) for p in vias)
                else ""
            )
            if len(vias) == 1:
                via_text = str(vias[0]["action_text"]) + native_suffix
            else:
                first = vias[0]
                kind_label = str(first.get("kind_label") or "过孔")
                via_text = (
                    f"在 ({float(first['x_mm']):.1f}, {float(first['y_mm']):.1f}) mm 附近"
                    f"共放 {len(vias)} 个{kind_label}{native_suffix}"
                )
        lead = ([widen[0]] if widen else []) + ([via_text] if via_text else [])
        if cat == "via":
            # The generic "add N vias" step would contradict the concrete placement.
            rest = [s for s in steps if s.startswith("或点")]
        elif widen:
            # A concrete target width supersedes the generic "定位…加宽" step.
            rest = [s for s in steps if s not in lead and not s.startswith("定位到")]
        else:
            rest = [s for s in steps if s not in lead]
        f["fix_steps"] = (lead + rest)[:3]
        if widen:
            f["fix_suggestion"] = widen[0] + "。" + str(f.get("fix_suggestion") or "")


_HOTSPOT_MERGE_RADIUS_MM: float = 6.0


def _hotspot_trace_key(
    h: Mapping[str, Any], traces: Sequence[TraceSegment] | None
) -> tuple[str, int] | None:
    """Index of the (same-layer) trace segment a hotspot lies on, if any."""
    if not traces:
        return None
    try:
        hx, hy = float(h["x_mm"]), float(h["y_mm"])
    except (KeyError, TypeError, ValueError):
        return None
    layer = str(h.get("layer") or "")
    best: tuple[float, int] | None = None
    for idx, t in enumerate(traces):
        if t.layer != layer:
            continue
        (x0, y0), (x1, y1) = t.start_mm, t.end_mm
        dx, dy = x1 - x0, y1 - y0
        seg_len2 = dx * dx + dy * dy
        u = (
            0.0
            if seg_len2 <= 1e-12
            else max(0.0, min(1.0, ((hx - x0) * dx + (hy - y0) * dy) / seg_len2))
        )
        px, py = x0 + u * dx, y0 + u * dy
        dist = math.hypot(hx - px, hy - py)
        if dist <= max(0.5 * t.width_mm + 0.6, 0.8) and (best is None or dist < best[0]):
            best = (dist, idx)
    return (layer, best[1]) if best is not None else None


def _merge_nearby_hotspots(
    hotspots: list[dict[str, Any]],
    traces: Sequence[TraceSegment] | None = None,
    *,
    merge_radius_mm: float = _HOTSPOT_MERGE_RADIUS_MM,
    include_ok: bool = False,
) -> list[dict[str, Any]]:
    """Collapse hotspots on the same trace segment (or within a few mm) into the worst one.

    The solver reports the top-N grid cells, which often line up along one narrow trace.
    Showing five near-identical rows for one bottleneck confuses novice users, so keep the
    first (worst-ranked) hotspot of each cluster and record how many were merged.
    """
    radius = float(merge_radius_mm)
    kept: list[dict[str, Any]] = []
    by_trace: dict[tuple[str, int], dict[str, Any]] = {}
    for h in hotspots:
        if not include_ok and h.get("severity_level") == "ok":
            continue
        if radius <= 0.0:
            item = dict(h)
            item.setdefault("merged_count", 1)
            kept.append(item)
            continue
        try:
            hx, hy = float(h["x_mm"]), float(h["y_mm"])
        except (KeyError, TypeError, ValueError):
            kept.append(dict(h))
            continue
        tkey = _hotspot_trace_key(h, traces)
        host = by_trace.get(tkey) if tkey is not None else None
        for k in [] if host is not None else kept:
            if k.get("layer") != h.get("layer"):
                continue
            with contextlib.suppress(KeyError, TypeError, ValueError):
                if math.hypot(float(k["x_mm"]) - hx, float(k["y_mm"]) - hy) <= radius:
                    host = k
                    break
        if host is None:
            item = dict(h)
            item["merged_count"] = int(h.get("merged_count", 1))
            kept.append(item)
            if tkey is not None:
                by_trace[tkey] = item
        else:
            count = int(host.get("merged_count", 1)) + int(h.get("merged_count", 1))
            if SEVERITY_RANK.get(h.get("severity_level", "ok"), 2) < SEVERITY_RANK.get(
                host.get("severity_level", "ok"), 2
            ):
                # A worse member represents the cluster: take over its texts and location
                # so the headline, numbers and severity stay consistent.
                host.clear()
                host.update(h)
            host["merged_count"] = count
    return kept


def _rail_drop_insert_index(findings: list[dict[str, Any]], item: Mapping[str, Any]) -> int:
    rank = SEVERITY_RANK.get(str(item.get("severity_level")), 2)
    for idx, f in enumerate(findings):
        if SEVERITY_RANK.get(str(f.get("severity_level")), 2) > rank:
            return idx
    return len(findings)


def _build_rule_thresholds(rule_overrides: Mapping[str, Any] | None) -> Any | None:
    if not isinstance(rule_overrides, Mapping) or not rule_overrides:
        return None
    try:
        from eprjphys.report.rule_catalog import RuleThresholds
    except ImportError:
        return None
    if hasattr(RuleThresholds, "from_overrides"):
        return RuleThresholds.from_overrides(rule_overrides)
    valid_names = {f.name for f in dataclass_fields(RuleThresholds)}
    kwargs: dict[str, Any] = {}
    for k, v in rule_overrides.items():
        if k in valid_names and v is not None:
            with contextlib.suppress(TypeError, ValueError):
                fval = float(v)
                if math.isfinite(fval):
                    kwargs[k] = fval
    return RuleThresholds(**kwargs) if kwargs else None


def _call_with_thresholds(fn: Any, *args: Any, thresholds: Any | None = None, **kwargs: Any) -> Any:
    if thresholds is not None and "thresholds" in inspect.signature(fn).parameters:
        kwargs["thresholds"] = thresholds
    return fn(*args, **kwargs)


def _extract_layout_limit_overrides(req: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = req.get("layout_limits")
    if isinstance(raw, Mapping) and raw:
        return dict(raw)
    rules = req.get("rule_overrides")
    if isinstance(rules, Mapping):
        nested = rules.get("layout_limits")
        if isinstance(nested, Mapping) and nested:
            return dict(nested)
    return None


def _run_layout_audit_with_overrides(
    board: BoardGeometry,
    intent: PowerIntent | None = None,
    *,
    top_n: int | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not layout_limit_overrides:
        return run_layout_audit(board, intent, top_n=top_n)
    from eprjphys.report.summary import layout_summary
    from eprjphys.solvers.layout_pitfalls import audit_layout

    sig_params = inspect.signature(audit_layout).parameters
    if "layout_limits" in sig_params:
        from eprjphys.core.layout_limits import resolve_layout_limits

        resolved = resolve_layout_limits(layout_limit_overrides)
        return layout_summary(
            audit_layout(board, intent, layout_limits=resolved),
            top_n=top_n,
            layout_limits=resolved,
        )
    if "layout_limit_overrides" in sig_params:
        return layout_summary(
            audit_layout(board, intent, layout_limit_overrides=layout_limit_overrides), top_n=top_n
        )
    return run_layout_audit(board, intent, top_n=top_n)


def _get_layout_limits_catalog() -> list[dict[str, Any]]:
    try:
        from eprjphys.core.layout_limits import serialize_layout_limits_catalog

        return list(serialize_layout_limits_catalog())
    except ImportError:
        from eprjphys.core.layout_limits import LAYOUT_LIMITS

        return [
            {
                "id": key,
                "default_value": float(lim.value),
                "default_enabled": bool(lim.enabled),
                "value": float(lim.value),
                "enabled": bool(lim.enabled),
                "unit": lim.unit,
                "minimum": bool(lim.minimum),
                "title_zh": key,
                "category_zh": "版图审查",
            }
            for key, lim in LAYOUT_LIMITS.items()
        ]


def _rail_drop_finding(
    *,
    target_net: str,
    voltage_v: float,
    max_drop_mv: float,
    sink_voltages_v: Mapping[str, float],
    reference_voltage_v: float,
    board: BoardGeometry,
    findings: list[dict[str, Any]],
    thresholds: Any | None = None,
) -> dict[str, Any] | None:
    """One rail-level finding for the end-to-end voltage drop at the worst load.

    Hotspots are ranked by local current density, so a long thin trace that stays below
    the density limit but accumulates a >5 % drop at the load would otherwise not be named
    as a voltage problem. Anchor the finding at the worst load pad so "定位" jumps there.
    """
    drop_sev, drop_pct = _call_with_thresholds(
        grade_ir_drop, max_drop_mv, voltage_v, thresholds=thresholds
    )
    if drop_sev == "ok":
        return None
    if any(
        f.get("rule_code") == "PHY_IR_DROP"
        and SEVERITY_RANK.get(str(f.get("severity_level")), 2) <= SEVERITY_RANK[drop_sev]
        for f in findings
    ):
        return None
    worst_ref = ""
    worst_v = None
    for ref, v in sorted(sink_voltages_v.items()):
        if worst_v is None or float(v) < worst_v:
            worst_ref, worst_v = str(ref), float(v)
    pads = [p for p in board.pads_on_net(target_net) if p.refdes == worst_ref] if worst_ref else []
    if pads:
        x_mm = sum(p.x_mm for p in pads) / len(pads)
        y_mm = sum(p.y_mm for p in pads) / len(pads)
        layer = pads[0].layer
    else:
        hot = next((f for f in findings if f.get("category") == "ir_drop"), None)
        if hot is None:
            return None
        x_mm, y_mm, layer = float(hot["x_mm"]), float(hot["y_mm"]), str(hot.get("layer") or "")
    at_load = f"到 {worst_ref} " if worst_ref else "到负载端"
    load_v = (
        float(worst_v) if worst_v is not None else float(reference_voltage_v) - max_drop_mv / 1000.0
    )
    headline = f"{target_net} 供电不足：{at_load}电压只剩 {load_v:.3f} V（掉了 {drop_pct:.1f}%）"
    sev_word = "严重" if drop_sev == "error" else "警告"
    return {
        "id": make_finding_id("ir_drop", target_net, layer, x_mm, y_mm, "rail"),
        "category": "ir_drop",
        "rule": "电源压降/载流",
        "rule_code": "PHY_IR_DROP",
        "severity_level": drop_sev,
        "title": f"电源压降{sev_word}（{target_net}）",
        "headline": headline,
        "net": target_net,
        "layer": layer,
        "layer_display": layer_display_name(layer),
        "measured": round(drop_pct, 3),
        "limit": IR_DROP_ERROR_PCT if drop_sev == "error" else IR_DROP_WARN_PCT,
        "unit": "%",
        "measured_text": (
            f"总压降 {max_drop_mv:.0f} mV，占 {voltage_v:g} V 电源的 {drop_pct:.1f}%"
        ),
        "limit_text": rule_limit_text("PHY_IR_DROP"),
        "why": rule_why("PHY_IR_DROP"),
        "explanation": (
            f"从供电端到 {worst_ref or '负载'} 的整条 {target_net} 路径上累计压降 "
            f"{max_drop_mv:.1f} mV，占电源电压的 {drop_pct:.2f}%。"
        ),
        "fix_suggestion": f"加宽 {target_net} 供电路径上最细的一段走线，或改用铺铜连接。",
        "fix_steps": [
            f"加宽 {target_net} 供电路径上最细的那段走线（见下方各条走线问题里的目标线宽）",
            f"或把 {target_net} 改用整块铺铜从供电端连到 {worst_ref or '负载'}",
            "换层处多打几个过孔，减少过孔电阻",
        ],
        "x_mm": _q0(x_mm, PREC_MM),
        "y_mm": _q0(y_mm, PREC_MM),
        "x_mil": _mm_to_mil(x_mm),
        "y_mil": _mm_to_mil(y_mm),
        "zoom_box_mil": _zoom_box_mil(x_mm, y_mm),
        "fix_radius_mm": 0.0,
    }


def _dedupe_findings_by_fix(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop lower-priority IR findings whose first concrete fix duplicates an earlier one.

    After patch linking, several hotspot clusters along the same bottleneck trace end up
    recommending the very same "widen this trace" action. One row per action is clearer.
    The surviving finding counts how many duplicates it absorbed.
    """
    seen: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for f in findings:
        if f.get("category") != "ir_drop" or not f.get("fix_patch_ids"):
            out.append(f)
            continue
        steps = f.get("fix_steps") or []
        key = f"{f.get('net')}|{steps[0] if steps else ''}"
        host = seen.get(key)
        if host is None:
            seen[key] = f
            out.append(f)
            continue
        host["merged_count"] = int(host.get("merged_count", 1)) + int(f.get("merged_count", 1))
    return out


def _build_findings_list(
    *,
    target_net: str,
    voltage_v: float,
    ambient_temp_c: float,
    hotspots: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    splits: list[dict[str, Any]],
    coupled_res: CoupledElectroThermal25DResult | None,
    traces: Sequence[TraceSegment] | None = None,
    thresholds: Any | None = None,
) -> list[dict[str, Any]]:
    """Build a unified, DRC-style prioritized list of actionable PCB findings."""
    findings: list[dict[str, Any]] = []

    if coupled_res is not None:
        th = coupled_res.thermal_result
        t_sev = _call_with_thresholds(
            grade_temperature,
            th.peak_temp_c,
            ambient_temp_c,
            thresholds=thresholds,
            thermal_runaway_risk=coupled_res.thermal_runaway_risk,
        )
        if coupled_res.thermal_runaway_risk or t_sev != "ok":
            top_th = th.hotspots[0] if th.hotspots else None
            tx = float(top_th.x_mm) if top_th is not None else 0.0
            ty = float(top_th.y_mm) if top_th is not None else 0.0
            tlayer = (
                top_th.layer
                if top_th is not None
                else (th.layer_names[0] if th.layer_names else "")
            )
            tlayer_cn = layer_display_name(tlayer)
            # Match grade_temperature, including cases where only the rise trips the rule.
            rise = float(th.peak_temp_c) - float(ambient_temp_c)
            error = t_sev == "error"
            absolute_limit = TEMP_ERROR_C if error else TEMP_WARN_C
            rise_limit = TEMP_RISE_ERROR_C if error else TEMP_RISE_WARN_C
            if thresholds is not None:
                absolute_limit = thresholds.temp_error_c if error else thresholds.temp_warn_c
                rise_limit = thresholds.temp_rise_error_c if error else thresholds.temp_rise_warn_c
            by_rise = th.peak_temp_c < absolute_limit and rise >= rise_limit
            if coupled_res.thermal_runaway_risk:
                title = f"存在热失控风险（峰值 {th.peak_temp_c:.1f}°C）"
                explanation = (
                    f"网络 {target_net} 在电热耦合迭代中温升持续发散或超过安全上限"
                    f"（峰值 {th.peak_temp_c:.1f}°C，温升 +{rise:.1f} K），"
                    "铜阻随温度升高引发恶性发热循环。"
                )
                fix = (
                    "请立即核对工作电流是否超出预期，"
                    "并大幅加宽主干铜皮、增厚铜箔或并联多颗载流/散热过孔。"
                )
            else:
                title = f"局部温升偏高（{th.peak_temp_c:.1f}°C / +{rise:.1f} K）"
                explanation = (
                    f"网络 {target_net} 在{tlayer_cn} ({tx:.2f}, {ty:.2f}) mm 附近稳态温度约 "
                    f"{th.peak_temp_c:.1f}°C"
                    f"（相对环境 {ambient_temp_c:.0f}°C 温升 +{rise:.1f} K）。"
                )
                fix = "建议在高温区域扩大散热铺铜并增加散热过孔，将热量导通到其他铜层。"
            sev_th = "error" if coupled_res.thermal_runaway_risk else t_sev
            if coupled_res.thermal_runaway_risk:
                headline = f"{target_net} 有热失控风险：越热电阻越大、越大越热"
            else:
                headline = f"{target_net} 附近会热到约 {th.peak_temp_c:.0f} °C"
            pos_txt = f"({tx:.1f}, {ty:.1f}) mm"
            th_steps = [
                f"在{tlayer_cn} {pos_txt} 附近扩大 {target_net} 铺铜面积，帮助散热",
                "在发热区域加几个散热过孔，把热量导到其他铜层",
                "核对面板里填写的工作电流是否偏大",
            ]
            findings.append(
                {
                    "id": make_finding_id("thermal", target_net, tlayer, tx, ty),
                    "category": "thermal",
                    "rule": "温升检查",
                    "rule_code": "PHY_TEMP",
                    "headline": headline,
                    "measured": round(rise if by_rise else float(th.peak_temp_c), 2),
                    "limit": rise_limit if by_rise else absolute_limit,
                    "unit": "K" if by_rise else "°C",
                    "measured_text": (
                        f"最高约 {th.peak_temp_c:.2f} °C"
                        f"（比环境 {ambient_temp_c:.0f} °C 高 {rise:.2f} K）"
                    ),
                    "limit_text": _call_with_thresholds(
                        rule_limit_text, "PHY_TEMP", thresholds=thresholds
                    ),
                    "why": rule_why("PHY_TEMP"),
                    "fix_steps": th_steps,
                    "severity_level": sev_th,
                    "title": title,
                    "net": target_net,
                    "layer": tlayer,
                    "layer_display": tlayer_cn,
                    "explanation": explanation,
                    "fix_suggestion": fix,
                    "x_mm": _q0(tx, PREC_MM),
                    "y_mm": _q0(ty, PREC_MM),
                    "x_mil": _mm_to_mil(tx),
                    "y_mil": _mm_to_mil(ty),
                    "zoom_box_mil": _zoom_box_mil(tx, ty),
                }
            )

    for v in vias:
        if v["status"] not in {"OVERLOAD", "WARNING"}:
            continue
        findings.append(
            {
                "id": make_finding_id(
                    "via", v["net"], v["start_layer"], v["x_mm"], v["y_mm"], v["via_id"]
                ),
                "category": "via",
                "rule": "过孔载流",
                "severity_level": v["severity_level"],
                "title": v["title"],
                "net": v["net"],
                "layer": f"{v['start_layer']}->{v['end_layer']}",
                "layer_display": v["layer_display"],
                "explanation": v["explanation"],
                "fix_suggestion": v["fix_suggestion"],
                "x_mm": v["x_mm"],
                "y_mm": v["y_mm"],
                "x_mil": v["x_mil"],
                "y_mil": v["y_mil"],
                "zoom_box_mil": v["zoom_box_mil"],
                **_guidance_fields(v),
            }
        )

    hotspot_merge_radius = (
        float(thresholds.hotspot_merge_radius_mm)
        if thresholds is not None and hasattr(thresholds, "hotspot_merge_radius_mm")
        else _HOTSPOT_MERGE_RADIUS_MM
    )
    for h in _merge_nearby_hotspots(hotspots, traces, merge_radius_mm=hotspot_merge_radius):
        findings.append(
            {
                "id": make_finding_id("ir_drop", target_net, h["layer"], h["x_mm"], h["y_mm"]),
                "category": "ir_drop",
                "rule": "电源压降/载流",
                "severity_level": h["severity_level"],
                "title": h["title"],
                "net": target_net,
                "layer": h["layer"],
                "layer_display": h["layer_display"],
                "explanation": h["explanation"],
                "fix_suggestion": h["fix_suggestion"],
                "x_mm": h["x_mm"],
                "y_mm": h["y_mm"],
                "x_mil": h["x_mil"],
                "y_mil": h["y_mil"],
                "zoom_box_mil": h["zoom_box_mil"],
                **_guidance_fields(h),
                "merged_count": int(h.get("merged_count", 1)),
            }
        )

    for sp in splits:
        findings.append(
            {
                "id": sp["id"],
                "fix_patch_ids": sp["fix_patch_ids"],
                "fix_native": sp["fix_native"],
                "category": "return_path",
                "rule": "地平面回流",
                "kind": sp.get("kind"),
                "kind_label": sp.get("kind_label"),
                "ref_layer": sp.get("ref_layer"),
                "length_mm": sp.get("length_mm"),
                "severity_level": sp["severity_level"],
                "title": sp["title"],
                "net": sp["net"],
                "layer": sp["layer"],
                "layer_display": sp["layer_display"],
                "explanation": sp["explanation"],
                "fix_suggestion": sp["fix_suggestion"],
                "x_mm": sp["x_mm"],
                "y_mm": sp["y_mm"],
                "x_mil": sp["x_mil"],
                "y_mil": sp["y_mil"],
                "zoom_box_mil": sp["zoom_box_mil"],
                "merged_count": int(sp.get("merged_count", 1)),
                **_guidance_fields(sp),
            }
        )

    cat_order = {"thermal": 0, "via": 1, "ir_drop": 2, "return_path": 3}
    findings.sort(
        key=lambda item: (
            SEVERITY_RANK.get(item["severity_level"], 2),
            cat_order.get(item["category"], 9),
            str(item.get("net", "")),
            str(item.get("layer", "")),
            float(item.get("x_mm", 0.0)),
            float(item.get("y_mm", 0.0)),
            str(item.get("id", "")),
        )
    )
    return findings


def _return_violations(
    crossings: Sequence[BoardReturnPathCrossing],
    patch_res: PatchGenerationResult,
    *,
    thresholds: Any | None = None,
) -> list[dict[str, Any]]:
    fixes = patch_res.return_fixes()
    rp_payload = []
    for cr in crossings:
        mx = 0.5 * (cr.start_mm[0] + cr.end_mm[0])
        my = 0.5 * (cr.start_mm[1] + cr.end_mm[1])
        patch = fixes.get(cr.finding_id)
        stitch_pt = (patch.params["x_mm"], patch.params["y_mm"]) if patch else None
        merged_count = int(getattr(cr, "merged_count", 1) or 1)
        rdesc = _call_with_thresholds(
            describe_return_path,
            net=cr.net,
            layer=cr.layer,
            ref_layer=cr.ref_layer,
            kind=cr.kind.value,
            length_mm=float(cr.length_mm),
            severity_score=float(cr.severity_score),
            stitching_net=cr.stitching_net,
            stitch_xy_mm=stitch_pt,
            distance_mm=cr.max_transition_via_dist_mm,
            merged_count=merged_count,
            thresholds=thresholds,
        )
        rp_payload.append(
            {
                "id": cr.finding_id,
                "fix_patch_ids": [patch.patch_id] if patch else [],
                "fix_native": bool(patch),
                "net": cr.net,
                "layer": cr.layer,
                "layer_display": rdesc["layer_display"],
                "ref_layer": cr.ref_layer,
                "ref_layer_display": rdesc["ref_layer_display"],
                "kind": cr.kind.value,
                "kind_label": rdesc["kind_label"],
                "length_mm": _q0(cr.length_mm, PREC_MM),
                "merged_count": merged_count,
                "antipad_vias": [asdict(v) for v in cr.antipad_vias],
                "stitching_net": cr.stitching_net or "GND",
                "severity": _q0(cr.severity_score, 3),
                "severity_level": rdesc["severity_level"],
                "x_mm": _q0(mx, PREC_MM),
                "y_mm": _q0(my, PREC_MM),
                "x_mil": _mm_to_mil(mx),
                "y_mil": _mm_to_mil(my),
                "zoom_box_mil": _zoom_box_mil(mx, my),
                "stitch_via_mil": (
                    {
                        "x_mil": _mm_to_mil(stitch_pt[0]),
                        "y_mil": _mm_to_mil(stitch_pt[1]),
                    }
                    if stitch_pt is not None
                    else None
                ),
                "message": rdesc["explanation"],
                "note_raw": cr.note,
                "title": rdesc["title"],
                "explanation": rdesc["explanation"],
                "fix_suggestion": rdesc["fix_suggestion"],
                **_guidance_fields(rdesc),
            }
        )
    return rp_payload


def _return_feed_rows(entry: CachedBoardEntry, cache: _ReturnPathCache) -> list[dict[str, Any]]:
    """Restore the rest of a sliced analysis from its board-wide audit on first use."""
    with entry._rail_cache_lock:
        last = entry.last_analysis_payload or {}
        rows = entry.last_rp_crossings or last.get("return_path_violations") or []
    total = (last.get("summary") or {}).get("split_crossings_count", 0)
    if len(rows) >= total or not entry.geometry_hash:
        return rows
    key = _audit_geometry_key(entry.geometry_hash, entry.intent)
    audit = cache.get(key + (":perf" if last.get("performance_mode") else ""))
    if (
        not audit
        or len(audit.crossings) != total
        or any(
            row.get("id") != crossing.finding_id
            for row, crossing in zip(rows, audit.crossings, strict=False)
        )
    ):
        return rows
    fixes = PatchGenerationResult(
        [
            AdditivePatch(p["patch_id"], PatchKind.ADD_STITCHING_VIA, p["net"], p["layer"], p)
            for p in last.get("patches", [])
            if p.get("resolved_finding_ids")
        ]
    )
    restored = rows + _return_violations(audit.crossings[len(rows) :], fixes)
    with entry._rail_cache_lock:
        if last is entry.last_analysis_payload:
            entry.last_rp_crossings = restored
    return restored


def _return_feed_page(rows, query, offset, limit):
    """Build filter choices before narrowing the result, then page the matches."""

    def param(key):
        return (query.get(key) or [""])[0]

    net, kind, term = param("net"), param("kind"), param("q").strip().casefold()
    if param("hide_passed") == "1":
        rows = [
            r
            for r in rows
            if str(r.get("severity_level", "")).lower() not in {"ok", "pass", "info", "low"}
        ]
    result = {}
    if param("facets") == "1":
        result["nets"] = sorted({r["net"] for r in rows if r.get("net")})
        result["kinds"] = {
            r["kind"]: r.get("kind_label") or r["kind"] for r in rows if r.get("kind")
        }
    if net:
        rows = [r for r in rows if r.get("net") == net]
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    if term:
        fields = ("net", "layer", "layer_display", "ref_layer", "ref_layer_display", "message")
        rows = [r for r in rows if any(term in str(r.get(k) or "").casefold() for k in fields)]
    page = rows[offset : offset + limit]
    return dict(
        result,
        total=len(rows),
        offset=offset,
        limit=limit,
        has_more=offset + len(page) < len(rows),
        items=page,
    )


def _enrich_layout_findings_mil(layout: dict[str, Any]) -> dict[str, Any]:
    rows = layout.get("findings")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and "zoom_box_mil" not in row:
                x, y = row["x_mm"], row["y_mm"]
                row["x_mil"] = _mm_to_mil(x)
                row["y_mil"] = _mm_to_mil(y)
                row["zoom_box_mil"] = _zoom_box_mil(x, y)
    return layout


def _append_manual_layout_findings(findings: list[dict], layout: dict) -> None:
    """Board-wide advisories have a zoom target but never a native DC patch."""
    for row in layout["findings"]:
        if "zoom_box_mil" in row:
            findings.append(dict(row))
        else:
            x, y = row["x_mm"], row["y_mm"]
            findings.append(
                {
                    **row,
                    "x_mil": _mm_to_mil(x),
                    "y_mil": _mm_to_mil(y),
                    "zoom_box_mil": _zoom_box_mil(x, y),
                }
            )
    findings.sort(key=lambda row: SEVERITY_RANK.get(row.get("severity_level"), 2))


def _cached_gnd_scan(entry, cfg, budget, *, cache_options=None):
    """Non-computing probe of the pipeline's field LRU, for a CachedDiscretization.

    Mirror the public config and assembly fingerprint rather than keying on the
    POST body (which also contains transport flags and omits resolved defaults).
    Always reseal locally: never reuse another surface's watermark.
    """
    board = entry.board
    probe = getattr(_pipeline, "get_cached_gnd_noise_scan", None)
    if probe is not None:
        hit = probe(
            board,
            config=cfg,
            intent=entry.intent,
            pinout=entry._pins,
            surface="ext_ui",
            _geometry_hash=entry.geometry_hash,
            **(cache_options or {}),
        )
        return hit if hit is not None and hit.get("board_name") == board.name else None

    # Legacy pipeline: no public non-computing probe yet.
    options = {field.name: getattr(cfg, field.name) for field in dataclass_fields(cfg)}
    for name in ("aggressors", "victims"):
        if options[name] is not None:
            options[name] = [item.to_dict() for item in options[name]]
    for name in ("decaps", "reference_point"):
        if options[name] is not None:
            options[name] = list(options[name])
    options.update(
        components=[
            (c.refdes, c.value, c.footprint, c.footprint_name, c.dnp, c.attributes)
            for c in board.components
        ],
        clearance=getattr(board.design_rules, "min_clearance_mm", None),
        intent=entry.intent,
        pinout=None,
        lattice=None,
        sweep_cpu_threads=budget.cpu_threads if budget else None,
    )
    fingerprint = hashlib.sha256(dumps_canonical(options).encode()).hexdigest()[:16]
    key = f"{entry.geometry_hash}:{fingerprint}"
    with _pipeline._GND_RETURN_CACHE_LOCK:
        hit = _pipeline._GND_RETURN_SCAN_CACHE.get(key)
        if hit is None or hit.get("board_name") != board.name:
            return None
        _pipeline._GND_RETURN_SCAN_CACHE.move_to_end(key)
        payload = dict(hit)
    payload["cache_hit"] = True
    if board.parse_warnings:
        payload["parse_warnings"] = list(board.parse_warnings)
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui"))


def _scan_rails_compat(
    job: ProgressiveJob,
    board: BoardGeometry,
    *,
    discretization: CachedDiscretization,
    intent: PowerIntent,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    max_grid_cells: int = 200_000,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
) -> RailScanReport:
    """Compatibility with the pre-callback pipeline: same scoring and skip policy."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None:
        if max_grid_cells == 200_000:
            max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
        if max_rails == 20 and _perf_budget.max_rails is None:
            max_rails = None
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    copper_nets.update(v.net for v in board.vias if v.net)
    candidate_nets: list[str] = []
    seen: set[str] = set()

    for rail in sorted(intent.rails, key=lambda item: item.net):
        if rail.net in copper_nets and rail.net not in seen:
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(rail.net)
                seen.add(rail.net)

    # Fallback if no power-named nets were analyzable: include non-ground copper nets with >=2 refs.
    if not candidate_nets:
        for net_name in sorted(copper_nets):
            if net_name in seen or is_ground_net_name(net_name):
                continue
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(net_name)
                seen.add(net_name)

    options = screening_options(
        {
            "max_ir_drop_mv": max_ir_drop_mv,
            "drop_pct": drop_pct,
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        }
    )
    items: list[RailScanItem] = []
    skipped: list[str] = []
    skipped_envelopes = []

    scan_count = len(candidate_nets) if max_rails is None else max(1, int(max_rails))
    for rail in intent.rails:
        if rail.net not in seen:
            skipped_envelopes.append(
                {
                    "net": rail.net,
                    "status": "unrated",
                    "reason": "missing_copper"
                    if rail.net not in copper_nets
                    else "missing_terminals",
                }
            )
    for net_name in candidate_nets[scan_count:]:
        skipped_envelopes.append({"net": net_name, "status": "omitted", "reason": "max_rails"})

    def _scan_one_rail(net_name: str) -> tuple[str, Any]:
        job.check()
        matching = next((r for r in intent.rails if r.net == net_name), None)
        limit_mv = (
            float(matching.max_ir_drop_mv)
            if (matching is not None and matching.max_ir_drop_mv > 0.0)
            else DEFAULT_MAX_IR_DROP_MV
        )
        try:
            bundle = run_board_analysis(
                board,
                discretization=discretization,
                net=net_name,
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=5,
                max_grid_cells=max_grid_cells,
                include_loop_gnd=include_loop_gnd,
                **options,
            )
        except Exception:
            job.check()
            # A disconnected legacy aggregate must not hide a valid independent
            # connector. Preserve every unrated terminal and the legacy skipped list.
            if matching and matching.source_refs:
                fallback = resolve_precheck(
                    matching,
                    voltage_v=matching.nominal_voltage_v or 3.3,
                    current_a=None,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    temp_c=ambient_temp_c,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    budget_mv=max_ir_drop_mv,
                    warn_pct=drop_pct,
                )
                physical = (
                    apply_stackup_preset(board, intent.stackup_preset)
                    if intent.stackup_preset
                    else board
                )
                req = envelope_spec(
                    physical,
                    matching,
                    fallback,
                    net=net_name,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    nominal_currents=nominal_loads(intent.analysis, net_name),
                    policy=EnvelopePolicy.from_options(
                        intent.analysis.get("safe_current_envelope") or {}, options
                    ),
                    dx_mm=dx_mm,
                    max_grid_cells=max_grid_cells,
                    include_loop_gnd=include_loop_gnd,
                )
                return ("skip", (net_name, solve_safe_current_envelope(physical, req)))
            return (
                "skip",
                (net_name, {"net": net_name, "status": "unrated", "reason": "missing_roles"}),
            )

        limit_mv = float(bundle.precheck.get("budget_mv", limit_mv))
        max_drop_mv = float(bundle.ir_result.max_ir_drop_v) * 1.0e3
        ir_ratio = max_drop_mv / max(limit_mv, 1e-6)
        v_drop_pct = (max_drop_mv / max(abs(bundle.voltage_v) * 1e3, 1e-6)) * 100.0
        peak_t = (
            float(bundle.coupled_result.peak_temp_c) if bundle.coupled_result is not None else None
        )
        peak_tr = (
            float(bundle.coupled_result.peak_temp_rise_c)
            if bundle.coupled_result is not None
            else None
        )
        via_util = float(bundle.via_report.max_utilization)
        ov_count = int(bundle.via_report.overloaded_count)
        loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)

        # Severity scoring: IR-drop violation ratio + temp rise + via overload/utilization.
        temp_term = max(0.0, (peak_tr or 0.0) / 30.0)
        via_term = via_util + 0.5 * ov_count
        severity = ir_ratio * 2.0 + temp_term * 1.5 + via_term

        if ir_ratio >= 1.0 or ov_count > 0 or (peak_tr is not None and peak_tr >= 40.0):
            health = "error"
        elif ir_ratio >= 0.6 or via_util >= 0.8 or (peak_tr is not None and peak_tr >= 20.0):
            health = "warn"
        else:
            health = "ok"

        return (
            "ok",
            RailScanItem(
                rank=0,
                net=net_name,
                health_level=envelope_health(health, bundle.safe_current_envelope),
                severity_score=severity,
                nominal_voltage_v=bundle.voltage_v,
                current_a=bundle.current_a,
                max_drop_mv=max_drop_mv,
                max_drop_limit_mv=limit_mv,
                ir_drop_ratio=ir_ratio,
                voltage_drop_pct=v_drop_pct,
                peak_temp_c=peak_t,
                peak_temp_rise_c=peak_tr,
                via_max_utilization=via_util,
                overloaded_vias_count=ov_count,
                source_refs=sorted(bundle.source_refs),
                sink_refs=sorted(bundle.sink_refs),
                loop_drop_mv=loop_mv,
                precheck=bundle.precheck,
                safe_current_envelope=bundle.safe_current_envelope,
            ),
        )

    targets = candidate_nets[:scan_count]
    total = len(targets)
    job.publish(
        "rails_init",
        {
            "board_name": board.name,
            "nets": targets,
            "total_rails": total,
            "skipped_envelopes": list(skipped_envelopes),
        },
        immutable=True,
    )
    job.start("rail_scan")
    completed = {}

    def _deliver(index, result):
        job.check()
        completed[index] = result
        kind, payload = result
        counts = {"done_rails": len(completed), "total_rails": total}
        if kind == "ok":
            job.emit("rail_item", {"rail": payload.to_dict(), **counts}, immutable=True)
        else:
            job.emit("rail_skipped", {"skipped_envelope": payload[1], **counts}, immutable=True)
        job.tracker.update_subprogress(
            "rail_scan",
            len(completed) / total,
            f"已扫描 {len(completed)}/{total} 路电源",
            done_units=len(completed),
            total_units=total,
        )

    rail_workers = min(
        total,
        _perf_budget.cpu_threads if _perf_budget is not None else 1,
        _outer_pool_max_workers(),
    )
    if _perf_budget is not None and total > 1 and rail_workers > 1:
        with ThreadPoolExecutor(max_workers=rail_workers) as pool:
            futures = {
                pool.submit(contextvars.copy_context().run, _scan_one_rail, net): i
                for i, net in enumerate(targets)
            }
            for future in as_completed(futures):
                _deliver(futures[future], future.result())
    else:
        for i, net in enumerate(targets):
            _deliver(i, _scan_one_rail(net))
    job.tracker.finish_stage("rail_scan")
    # Restore candidate order for skipped rows, independent of completion order.
    rail_results = [completed[i] for i in range(total)]
    for kind, payload in rail_results:
        if kind == "ok":
            items.append(payload)
        else:
            net_name, env_entry = payload
            skipped.append(net_name)
            skipped_envelopes.append(env_entry)

    health_rank = {"error": 0, "warn": 1, "ok": 2}
    items.sort(
        key=lambda r: (
            health_rank.get(r.health_level, 2),
            -round(r.severity_score, 4),
            -round(r.max_drop_mv, 4),
            r.net,
        )
    )
    for idx, item in enumerate(items, start=1):
        item.rank = idx

    return RailScanReport(
        board_name=board.name,
        rails=items,
        skipped_rails=skipped,
        skipped_envelopes=skipped_envelopes,
    )


class _AnalysisStream:
    """A delta is a top-level replacement except for a shallow summary merge."""

    _FIELDS = {
        "grid_roles": (
            "board_token",
            "geometry_hash",
            "parse_warnings",
            "bbox_mm",
            "layers",
            "roles",
        ),
        "dc_ir_vias": (
            "heatmaps",
            "hotspots",
            "overloaded_vias",
            "findings",
            "contact_calibration",
        ),
        "thermal_coupled": (
            "heatmaps",
            "hotspots",
            "overloaded_vias",
            "findings",
            "contact_calibration",
        ),
        "loop_and_roi": ("loop_ir", "roi_refinement"),
        "rail_patches": ("patches", "downgraded", "findings"),
        "return_path": ("return_path_violations", "patches", "downgraded", "findings"),
        "impedance": ("impedance",),
        "layout_audit": ("layout_audit", "findings"),
    }
    _ENVELOPE = ("safe_current_envelope", "health_basis", "overall_summary")
    _LOOP = ("loop_drop_mv", "gnd_bounce_mv", "power_drop_mv")

    def __init__(self, job: ProgressiveJob, top_n: int, *, entry: CachedBoardEntry):
        self.job = job
        self.top_n = top_n
        self.entry = entry
        self.sent: set[str] = set()
        self.summary: dict[str, Any] = {}
        self.stages = tuple(row["id"] for row in job.tracker.snapshot_progress()["stages"])
        self.finished: set[str] = set()

    def begin(self, name):
        self.job.start(name)

    def publish(self, name, payload, *, full=False):
        """Use the synchronous materializer for every public top_n projection."""
        self.job.check()
        if full:
            payload, _ = _materialize_analysis_response(
                {"payload": payload, "cache_key": ""},
                top_n=self.top_n,
                request_t0=time.perf_counter(),
                cache_hit=False,
                cache_source="computed",
                entry=self.entry,
                seal=False,
            )
        fields = self._FIELDS.get(name, ())
        patch = {k: payload[k] for k in fields if k in payload}
        raw = payload.get("summary", {})
        if name == "safe_current_envelope":
            summary = {k: raw[k] for k in self._ENVELOPE if k in raw}
        elif name == "loop_and_roi":
            summary = {k: raw[k] for k in self._LOOP if k in raw}
        elif name in ("grid_roles", "impedance"):
            summary = {}
        else:
            summary = {
                k: v
                for k, v in raw.items()
                if (k not in self.summary or v != self.summary[k])
                and (k not in self._LOOP or "loop_and_roi" in self.finished)
                and not (name == "dc_ir_vias" and k in self._ENVELOPE)
            }
        if name == "dc_ir_vias" and "thermal_coupled" in self.stages:
            patch["heatmaps"] = [
                {**layer, "temp_c": None, "temp_c_null_reason": "正在迭代温升场…"}
                for layer in patch["heatmaps"]
            ]
        self.sent.update(patch)
        if summary:
            patch["summary"] = summary
            self.summary.update(summary)
        self.job.publish(name, patch, immutable=True)
        self.finished.add(name)

    def finish(self, payload):
        # Cache races and isolated workers return a single synchronous result.
        # Project that result only onto stages not already emitted by the solver.
        for name in self.stages:
            if name not in self.finished:
                self.publish(name, payload)
        metadata = {k: v for k, v in payload.items() if k not in self.sent and k != "summary"}
        changed = {
            k: v
            for k, v in payload["summary"].items()
            if k not in self.summary or self.summary[k] != v
        }
        if changed:
            metadata["summary"] = changed
        return metadata


def _compute_full_analysis_payload(
    entry: CachedBoardEntry,
    *,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
    force_refresh: bool,
    return_path_cache: _ReturnPathCache | None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    skip_board_audits: bool = False,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    rule_overrides: dict[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    dc_plan: DCPrecheck | None = None,
    envelope_policy: Mapping[str, float] | None = None,
    stream: _AnalysisStream | None = None,
) -> tuple[dict[str, Any], float]:
    """Run 2.5D solvers via `eprjphys.pipeline` and build the full cached payload."""
    t0 = time.perf_counter()
    if skip_board_audits:
        skip_return_path = True
    board = entry.board
    geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
    entry.geometry_hash = geometry_hash

    perf_budget = current_performance_budget()
    thresholds = _build_rule_thresholds(rule_overrides)
    perf_active = bool(perf_budget is not None and perf_budget.enabled)
    rp_merge_radius_mm = (
        max(0.0, float(thresholds.return_path_merge_radius_mm))
        if thresholds is not None and hasattr(thresholds, "return_path_merge_radius_mm")
        else 3.0
    )
    audit_key = _audit_geometry_key(geometry_hash, entry.intent)
    rp_merge_tag = f":m{rp_merge_radius_mm:.2f}" if abs(rp_merge_radius_mm - 3.0) > 1e-6 else ""
    rp_cache_key = (f"{audit_key}:perf" if perf_active else audit_key) + rp_merge_tag
    rp_cached: BoardReturnPathReport | None = None
    if not skip_return_path and return_path_cache is not None and not force_refresh:
        rp_cached = return_path_cache.get(rp_cache_key)

    eff_board = (
        apply_stackup_preset(board, entry.intent.stackup_preset)
        if entry.intent.stackup_preset
        else board
    )

    imp_overrides: dict[str, Any] = {}
    if not skip_return_path and isinstance(rule_overrides, Mapping):
        for k in (
            "default_er",
            "se_target_ohm",
            "dp_target_ohm",
            "dp_override_protocol",
            "tolerance_pct",
            "max_skew_ps",
            "include_soldermask",
            "detect_cpwg",
        ):
            if rule_overrides.get(k) is not None:
                imp_overrides[k] = rule_overrides[k]

    layout_hash = ""
    overrides_fp = ""
    cached_layout: dict[str, Any] | None = None
    if not skip_board_audits:
        layout_hash = _layout_input_hash(eff_board, entry.intent)
        overrides_fp = canonical_json_fingerprint(dict(layout_limit_overrides or {}))
        if layout_audit_cache is not None and not force_refresh:
            cached_layout = layout_audit_cache.get(geometry_hash, layout_hash, overrides_fp)

    rail_solve_key = _build_analysis_cache_key(
        context={
            "rail_only": True,
            "screening": _screening_context(entry, {}, target_net),
            "precheck": dc_plan.inputs() if dc_plan is not None else None,
            "policy": dict(envelope_policy or {}),
            "stackup": entry.intent.stackup_preset,
        },
        geometry_hash=geometry_hash,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        explicit_sinks=True,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=True,
        ambient_temp_c=ambient_temp_c,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        performance_mode=perf_active,
        skip_board_audits=True,
    )

    cached_rail_pair: tuple[BoardAnalysisBundle, list[dict[str, Any]]] | None = None
    if not force_refresh:
        with entry._rail_cache_lock:
            hit_pair = entry.rail_solves.get(rail_solve_key)
            if hit_pair is not None:
                entry.rail_solves.move_to_end(rail_solve_key)
                cloned_bundle = replace(hit_pair[0], return_path_report=None)
                cloned_bundle._envelope = hit_pair[0]._envelope
                cached_rail_pair = (cloned_bundle, hit_pair[1])

    fut_layout: Future[Any] | None = None
    if (
        not skip_board_audits
        and cached_layout is None
        and (force_refresh or not entry.layout_review.has_board(eff_board))
        and stream is None
        and (len(eff_board.traces) + len(eff_board.vias) >= 10_000)
    ):
        with contextlib.suppress(Exception):
            fut_layout = _LARGE_BOARD_WORKER.submit(
                "layout_audit",
                eff_board,
                entry.intent,
                CACHE_ITEM_CAP,
                dict(layout_limit_overrides) if layout_limit_overrides else None,
                perf_active,
                perf_budget.ratio if perf_budget is not None else PERFORMANCE_MODE_RATIO,
            )

    def _run_rp_only() -> BoardReturnPathReport:
        if rp_cached is not None:
            return rp_cached
        computed_rp = scan_board_return_paths(eff_board, merge_radius_mm=rp_merge_radius_mm)
        if return_path_cache is not None:
            return_path_cache.put(rp_cache_key, computed_rp)
        return computed_rp

    def _run_impedance_only() -> dict[str, Any]:
        imp_summary_key = f"{audit_key}:{canonical_json_fingerprint(imp_overrides)}"
        if not force_refresh:
            with entry._rail_cache_lock:
                imp_hit = entry.impedance_summary_cache.get(imp_summary_key)
                if imp_hit is not None:
                    entry.impedance_summary_cache.move_to_end(imp_summary_key)
                    return copy.deepcopy(imp_hit)
        imp_rep, _ = _scan_board_impedance_cached(
            eff_board,
            audit_key,
            impedance_cache=impedance_cache,
            force_refresh=force_refresh,
            **imp_overrides,
        )
        serialized_imp = _serialize_impedance_summary(imp_rep)
        with entry._rail_cache_lock:
            entry.impedance_summary_cache[imp_summary_key] = copy.deepcopy(serialized_imp)
            while len(entry.impedance_summary_cache) > 8:
                entry.impedance_summary_cache.popitem(last=False)
        return serialized_imp

    def _run_layout_task() -> dict[str, Any]:
        if cached_layout is not None:
            return cached_layout
        computed_layout: dict[str, Any] | None = None
        if fut_layout is not None:
            with contextlib.suppress(Exception):
                res_layout = fut_layout.result()
                if isinstance(res_layout, tuple):
                    res_layout, measurements = res_layout
                    if measurements:
                        entry.layout_review.snapshot = (eff_board, *measurements)
                if isinstance(res_layout, dict):
                    computed_layout = res_layout
        if computed_layout is None:
            review = LayoutCache() if force_refresh else entry.layout_review
            with review.scope(eff_board), entry.mountings.inputs.scope(eff_board):
                computed_layout = _run_layout_audit_with_overrides(
                    eff_board,
                    entry.intent,
                    top_n=CACHE_ITEM_CAP,
                    layout_limit_overrides=layout_limit_overrides,
                )
        _enrich_layout_findings_mil(computed_layout)
        if layout_audit_cache is not None:
            layout_audit_cache.put(geometry_hash, layout_hash, overrides_fp, computed_layout)
        return computed_layout

    impedance_payload: dict[str, Any] | None = None
    layout = _deferred_layout_audit_stub()
    if stream is not None:
        stream.begin("grid_roles")
    grid = entry.power_grid(dx_mm) if stream is not None or cached_rail_pair is None else None
    roles_payload = inspect_rail_roles(
        board,
        net=target_net,
        intent=entry.intent,
        extra_rail_fields=entry.extra_rail_fields,
    )
    if stream is not None:
        stream.publish(
            "grid_roles",
            {
                "board_token": entry.board_token,
                "geometry_hash": geometry_hash,
                "bbox_mm": _board_bbox_list(board),
                "layers": [layer.name for layer in board.copper_layers()],
                "roles": roles_payload,
                "parse_warnings": list(board.parse_warnings),
            },
        )
        stream.begin("dc_ir_vias")

    def _solve(with_thermal, *, preview=False):
        return run_board_analysis(
            board,
            discretization=grid,
            net=target_net,
            intent=entry.intent,
            dc_plan=dc_plan,
            **(envelope_policy or {}),
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            device_powers_w=device_powers_w,
            dx_mm=dx_mm,
            coupled=with_thermal,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=True,
            top_n=CACHE_ITEM_CAP,
            include_loop_gnd=include_loop_gnd and not preview,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
        )

    def _dc_fields(bundle):
        ir_res = bundle.ir_result
        via_rep = bundle.via_report
        if isinstance(rule_overrides, Mapping) and any(
            rule_overrides.get(k) is not None
            for k in ("via_target_temp_rise_c", "via_warn_util_pct", "via_error_util_pct")
        ):
            vc_params = inspect.signature(check_via_currents).parameters
            vc_kwargs: dict[str, Any] = {}
            if (
                rule_overrides.get("via_target_temp_rise_c") is not None
                and "target_temp_rise_c" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_target_temp_rise_c"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["target_temp_rise_c"] = val
            if (
                rule_overrides.get("via_warn_util_pct") is not None
                and "warn_utilization_ratio" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_warn_util_pct"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["warn_utilization_ratio"] = val / 100.0
            if (
                rule_overrides.get("via_error_util_pct") is not None
                and "error_utilization_ratio" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_error_util_pct"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["error_utilization_ratio"] = val / 100.0
            if vc_kwargs:
                via_rep = check_via_currents(ir_res.via_currents, **vc_kwargs)
                bundle.via_report = via_rep

        via_pad_lookup = {
            (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir_res.via_currents
        }
        flagged_vias = [v for v in via_rep.assessments if v.status in {"WARNING", "OVERLOAD"}]

        hotspots_payload = []
        for h in ir_res.hotspots[:CACHE_ITEM_CAP]:
            desc = _call_with_thresholds(
                describe_hotspot,
                net=target_net,
                layer=h.layer,
                x_mm=float(h.x_mm),
                y_mm=float(h.y_mm),
                current_density_a_mm2=float(h.current_density_a_per_mm2),
                drop_mv=float(h.ir_drop_mv),
                nominal_voltage_v=voltage_v,
                thresholds=thresholds,
            )
            hotspots_payload.append(
                {
                    "rank": h.rank,
                    "layer": h.layer,
                    "layer_display": desc["layer_display"],
                    "x_mm": _q0(h.x_mm, PREC_MM),
                    "y_mm": _q0(h.y_mm, PREC_MM),
                    "x_mil": _mm_to_mil(h.x_mm),
                    "y_mil": _mm_to_mil(h.y_mm),
                    "zoom_box_mil": _zoom_box_mil(h.x_mm, h.y_mm),
                    "current_density_a_mm2": _q0(h.current_density_a_per_mm2, PREC_J),
                    "drop_mv": _q0(h.ir_drop_mv, PREC_MV),
                    "voltage_drop_pct": desc["voltage_drop_pct"],
                    "severity_level": desc["severity_level"],
                    "title": desc["title"],
                    "explanation": desc["explanation"],
                    "fix_suggestion": desc["fix_suggestion"],
                    **_guidance_fields(desc),
                }
            )

        hotspot_merge_radius_mm = (
            max(0.0, float(thresholds.hotspot_merge_radius_mm))
            if thresholds is not None and hasattr(thresholds, "hotspot_merge_radius_mm")
            else _HOTSPOT_MERGE_RADIUS_MM
        )
        hotspots_payload = _merge_nearby_hotspots(
            hotspots_payload,
            [t for t in board.traces if t.net == target_net],
            merge_radius_mm=hotspot_merge_radius_mm,
            include_ok=True,
        )

        # Preserve all assessments before projecting to the requested top_n.
        vias_source = flagged_vias if flagged_vias else via_rep.assessments
        vias_payload = []
        for v in vias_source[:CACHE_ITEM_CAP]:
            pad_mm = via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0)
            via_net = v.net or target_net
            vdesc = _call_with_thresholds(
                describe_via,
                via_id=v.via_id,
                net=via_net,
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                current_a=float(v.abs_current_a),
                rated_current_a=float(v.rated_current_a),
                utilization=float(v.utilization),
                status=v.status,
                estimated_temp_rise_c=float(v.estimated_temp_rise_c),
                recommended_additional_vias=int(v.recommended_additional_vias),
                drill_mm=float(v.drill_mm),
                thresholds=thresholds,
            )
            vias_payload.append(
                {
                    "via_id": v.via_id,
                    "net": via_net,
                    "start_layer": v.start_layer,
                    "end_layer": v.end_layer,
                    "layer_display": vdesc["layer_display"],
                    "x_mm": _q0(v.x_mm, PREC_MM),
                    "y_mm": _q0(v.y_mm, PREC_MM),
                    "x_mil": _mm_to_mil(v.x_mm),
                    "y_mil": _mm_to_mil(v.y_mm),
                    "zoom_box_mil": _zoom_box_mil(v.x_mm, v.y_mm),
                    "current_a": _q0(v.abs_current_a, PREC_A),
                    "max_current_a": _q0(v.rated_current_a, PREC_A),
                    "utilization": _q0(v.utilization, 3),
                    "drill_mm": _q0(v.drill_mm, PREC_MM),
                    "pad_mm": _q0(pad_mm, PREC_MM),
                    "status": v.status,
                    "severity_level": vdesc["severity_level"],
                    "estimated_temp_rise_c": _q0(v.estimated_temp_rise_c, PREC_TEMP_C),
                    "temp_rise_model": v.temp_rise_model,
                    "recommended_additional_vias": int(v.recommended_additional_vias),
                    "title": vdesc["title"],
                    "explanation": vdesc["explanation"],
                    "fix_suggestion": vdesc["fix_suggestion"],
                    **_guidance_fields(vdesc),
                }
            )
        return hotspots_payload, vias_payload

    def _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res=None):
        ir_res = bundle.ir_result
        coupled_res = bundle.coupled_result
        via_rep = bundle.via_report
        rp_rep = bundle.return_path_report
        hotspots_payload, vias_payload = fields
        if rp_rep is not None:
            rp_fixes = patch_res.return_fixes()
            rp_err_tag = (
                f":e{float(thresholds.return_path_error_score):.2f}"
                if thresholds is not None and hasattr(thresholds, "return_path_error_score")
                else ""
            )
            rp_viol_key = f"{rp_cache_key}{rp_err_tag}:" + canonical_json_fingerprint(
                {
                    fid: [
                        p.patch_id,
                        round(float(p.params["x_mm"]), 4),
                        round(float(p.params["y_mm"]), 4),
                    ]
                    for fid, p in sorted(rp_fixes.items())
                }
            )
            rp_payload_cached: list[dict[str, Any]] | None = None
            if not force_refresh:
                with entry._rail_cache_lock:
                    rp_hit = entry.rp_violations_cache.get(rp_viol_key)
                    if rp_hit is not None:
                        entry.rp_violations_cache.move_to_end(rp_viol_key)
                        rp_payload_cached = [dict(row) for row in rp_hit]
            if rp_payload_cached is not None:
                rp_payload = rp_payload_cached
            else:
                all_rp_rows = _return_violations(
                    rp_rep.crossings, patch_res, thresholds=thresholds
                )
                rp_payload = all_rp_rows[:CACHE_ITEM_CAP]
                with entry._rail_cache_lock:
                    entry.last_rp_crossings = all_rp_rows
                    entry.rp_violations_cache[rp_viol_key] = [dict(row) for row in rp_payload]
                    while len(entry.rp_violations_cache) > 8:
                        entry.rp_violations_cache.popitem(last=False)
            if rp_payload_cached is not None and (
                len(entry.last_rp_crossings) != len(rp_rep.crossings)
                or entry.last_rp_crossings[:CACHE_ITEM_CAP] != rp_payload
            ):
                all_rp_rows = _return_violations(
                    rp_rep.crossings, patch_res, thresholds=thresholds
                )
                with entry._rail_cache_lock:
                    entry.last_rp_crossings = all_rp_rows
        else:
            rp_payload = []
        patches_payload, downgraded_payload = (
            _format_patches_payload(patch_res) if patch_res is not None else ([], [])
        )

        max_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
        min_voltage_v = float(ir_res.reference_voltage_v - ir_res.max_ir_drop_v)
        peak_temp_c = (
            quantize_float(coupled_res.thermal_result.peak_temp_c, PREC_TEMP_C)
            if coupled_res is not None
            else None
        )
        peak_temp_rise_c = (
            quantize_float(coupled_res.peak_temp_rise_c, PREC_TEMP_C)
            if coupled_res is not None
            else None
        )
        actual_dx_mm = _q0(ir_res.dx_mm, 4)
        auto_coarsened = actual_dx_mm > (dx_mm * 1.01)
        thermal_runaway_risk = (
            bool(coupled_res.thermal_runaway_risk) if coupled_res is not None else False
        )
        coupled_converged = bool(coupled_res.converged) if coupled_res is not None else None
        split_total = int(rp_rep.total_crossings) if rp_rep is not None else 0

        overall = _call_with_thresholds(
            build_overall_assessment,
            net=target_net,
            voltage_v=voltage_v,
            max_drop_mv=max_drop_mv,
            peak_j_a_per_mm2=float(ir_res.peak_current_density_a_per_mm2),
            peak_temp_c=peak_temp_c,
            ambient_temp_c=ambient_temp_c,
            overloaded_vias_count=int(via_rep.overloaded_count),
            warning_vias_count=int(via_rep.warning_count),
            split_crossings_count=split_total,
            proposed_patches_count=len(patches_payload),
            island_count=int(ir_res.island_count),
            thermal_runaway_risk=thermal_runaway_risk,
            auto_coarsened=auto_coarsened,
            actual_dx_mm=actual_dx_mm,
            thresholds=thresholds,
        )

        findings_payload = _build_findings_list(
            target_net=target_net,
            voltage_v=voltage_v,
            ambient_temp_c=ambient_temp_c,
            hotspots=hotspots_payload,
            vias=vias_payload,
            splits=rp_payload,
            coupled_res=coupled_res,
            traces=[t for t in board.traces if t.net == target_net],
            thresholds=thresholds,
        )
        rail_drop = _rail_drop_finding(
            target_net=target_net,
            voltage_v=voltage_v,
            max_drop_mv=max_drop_mv,
            sink_voltages_v=dict(getattr(ir_res, "sink_voltages_v", {}) or {}),
            reference_voltage_v=float(ir_res.reference_voltage_v),
            board=board,
            findings=findings_payload,
            thresholds=thresholds,
        )
        if rail_drop is not None:
            findings_payload.insert(_rail_drop_insert_index(findings_payload, rail_drop), rail_drop)
        _link_findings_to_patches(findings_payload, patches_payload)
        findings_payload = _dedupe_findings_by_fix(findings_payload)
        if layout["finding_count"]:
            count = layout["finding_count"]
            if overall["health_level"] == "ok":
                overall["health_level"] = "warn"
                overall["overall_summary"] = f"网络 {target_net} 最大压降 {max_drop_mv:.2f} mV。"
            overall["overall_summary"] += f"全板另有 {count} 处布线需要复核。"
            overall["top_actions"] = (
                overall["top_actions"] + [layout["findings"][0]["fix_suggestion"]]
            )[:5]
            _append_manual_layout_findings(findings_payload, layout)
        for f in findings_payload:
            n = int(f.get("merged_count", 1))
            if n > 1 and f.get("category") != "return_path" and f.get("measured_text"):
                f["measured_text"] = f"{f['measured_text']}（沿这段线共有 {n} 处类似热点，已合并）"

        normalized = bundle.precheck.get("mode") == "normalized"
        loop_ir_payload = _serialize_optional_solver_result(bundle.loop_ir_result)
        roi_payload = _serialize_optional_solver_result(bundle.roi_result)
        summary_dict: dict[str, Any] = {
            "net": target_net,
            "primary_layer": _analysis_primary_layer(entry, target_net, heatmaps_payload),
            "precheck": bundle.precheck,
            "safe_current_envelope": safe_current,
            "health_basis": "unit_current_trial" if normalized else "operating",
            "source_refs": sorted(srcs),
            "sink_refs": sorted(snks),
            "voltage_v": _q0(voltage_v, PREC_V),
            "current_a": _q0(current_a, PREC_A),
            "max_drop_mv": _q0(max_drop_mv, PREC_MV),
            "voltage_drop_pct": overall["voltage_drop_pct"],
            "min_voltage_v": _q0(min_voltage_v, 5),
            "peak_j_a_per_mm2": _q0(ir_res.peak_current_density_a_per_mm2, PREC_J),
            "ambient_temp_c": _q0(ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": peak_temp_c,
            "peak_temp_rise_c": peak_temp_rise_c,
            "actual_dx_mm": actual_dx_mm,
            "auto_coarsened": auto_coarsened,
            "island_count": int(ir_res.island_count),
            "thermal_runaway_risk": thermal_runaway_risk,
            "coupled_converged": coupled_converged,
            "layout_findings_count": layout["finding_count"],
            "health_level": envelope_health(overall["health_level"], safe_current or {}),
            "overall_summary": (
                safe_current["summary_zh"]
                if safe_current and (
                    normalized
                    or safe_current.get("decision") in {"exceeds", "allocation_sensitive"}
                )
                else overall["overall_summary"]
            ),
            "top_actions": overall["top_actions"],
            "solver_backend": ir_res.solver_used,
            "overloaded_vias_count": int(via_rep.overloaded_count),
            "warning_vias_count": int(via_rep.warning_count),
            "total_vias_count": int(via_rep.total_vias),
            "split_crossings_count": split_total,
            "screened_via_escapes": rp_rep.screened_via_escapes if rp_rep else 0,
            "proposed_patches_count": len(patches_payload),
            "skipped_sinks": sorted(ir_res.skipped_sinks),
            "cache_hit": False,
            "worker_isolated": False,
        }
        if skip_board_audits:
            summary_dict["board_audits_deferred"] = True
        if loop_ir_payload is not None:
            loop_mv = _extract_loop_drop_mv(loop_ir_payload)
            if loop_mv is not None:
                summary_dict["loop_drop_mv"] = _q0(loop_mv, PREC_MV)
            if loop_ir_payload.get("gnd_bounce_mv") is not None:
                summary_dict["gnd_bounce_mv"] = _q0(
                    float(loop_ir_payload["gnd_bounce_mv"]), PREC_MV
                )
            if loop_ir_payload.get("power_drop_mv") is not None:
                summary_dict["power_drop_mv"] = _q0(
                    float(loop_ir_payload["power_drop_mv"]), PREC_MV
                )

        from eprjphys.core.accuracy_catalog import tags

        full_payload = {
            "ok": True,
            "models": {"via": tags("via_dc"), "temperature": tags("thermal"), "pdn": tags("pdn")},
            "board_token": entry.board_token,
            "geometry_hash": geometry_hash,
            "parse_warnings": list(board.parse_warnings),
            "summary": summary_dict,
            "roles": roles_payload,
            "loop_ir": loop_ir_payload,
            "roi_refinement": roi_payload,
            "contact_calibration": getattr(ir_res, "contact_calibration", None),
            "impedance": impedance_payload,
            "bbox_mm": _board_bbox_list(board),
            "layers": [layer.name for layer in board.copper_layers()],
            "hotspots": hotspots_payload,
            "overloaded_vias": vias_payload,
            "return_path_violations": rp_payload,
            "patches": patches_payload,
            "downgraded": downgraded_payload,
            "findings": findings_payload,
            "layout_audit": layout,
            "heatmaps": heatmaps_payload,
        }
        _stamp_performance_metadata(full_payload, perf_budget)
        return full_payload

    # The cold hook runs synchronously, before the thermal matrix is assembled.
    # Keep only the envelope (not a second full field) after the preview.
    early_request = early_envelope = None

    def _emit_dc(cold, fields, maps):
        nonlocal early_request, early_envelope
        first = _snapshot(cold, fields, maps, {})
        stream.publish("dc_ir_vias", first, full=True)
        stream.begin("safe_current_envelope")
        early_request = cold.envelope_request
        early_envelope = cold.safe_current_envelope
        summary = first["summary"]
        summary["health_level"] = envelope_health(summary["health_level"], early_envelope)
        if early_envelope and (
            summary["health_basis"] == "unit_current_trial"
            or early_envelope.get("decision") in {"exceeds", "allocation_sensitive"}
        ):
            summary["overall_summary"] = early_envelope["summary_zh"]
        summary["safe_current_envelope"] = early_envelope
        stream.publish("safe_current_envelope", first)
        if coupled:
            stream.begin("thermal_coupled")

    def _on_cold(ir_cold):
        if "dc_ir_vias" in stream.finished:
            return
        stream.job.check()
        preview = BoardAnalysisBundle(
            board=eff_board,
            target_net=target_net,
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=voltage_v,
            current_a=current_a,
            ir_result=ir_cold,
            coupled_result=None,
            return_path_report=None,
            via_report=check_via_currents(
                ir_cold.via_currents,
                ambient_temp_c=ambient_temp_c,
                top_n=CACHE_ITEM_CAP,
            ),
            precheck=dc_plan.result(dc_reference(ir_cold), coupled=True),
            envelope_request=envelope_spec(
                eff_board,
                entry.intent.get_rail(target_net),
                dc_plan,
                net=target_net,
                source_refs=srcs,
                sink_refs=snks,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                dx_mm=dx_mm,
                include_loop_gnd=include_loop_gnd,
                gnd_net=gnd_net,
                nominal_currents=nominal_loads(entry.intent.analysis, target_net),
                policy=EnvelopePolicy.from_options(
                    entry.intent.analysis.get("safe_current_envelope") or {},
                    envelope_policy or {},
                ),
                max_grid_cells=12_000
                if perf_active and len(board.copper_layers()) >= 6
                else 500_000,
            ),
        )
        _emit_dc(preview, _dc_fields(preview), _build_heatmaps_payload(ir_cold, None))

    heatmaps_payload_opt = None
    with contextlib.ExitStack() as handlers:
        if stream is not None and coupled:
            supports_hook = (
                "on_cold_dc"
                in inspect.signature(solve_coupled_electro_thermal_from_board).parameters
            )
            if supports_hook and cached_rail_pair is None:
                handlers.callback(stream.job.tracker.register_callback("cold_dc", _on_cold))
            else:
                # Independent bridge builds lack a thermal hook. Reuse the same
                # CachedDiscretization, without running a redundant loop solve.
                _on_cold(_solve(False, preview=True).ir_result)
        if cached_rail_pair is not None:
            bundle, heatmaps_payload_opt = cached_rail_pair
        else:
            bundle = _solve(coupled)
    if stream is not None:
        stream.job.check()
    elif not skip_return_path:
        bundle.return_path_report = _run_rp_only()
        impedance_payload = _run_impedance_only()
    fields = _dc_fields(bundle)
    heatmaps_payload = (
        heatmaps_payload_opt
        if heatmaps_payload_opt is not None
        else _build_heatmaps_payload(
            bundle.ir_result, bundle.coupled_result, coupled_requested=coupled
        )
    )
    if stream is not None and "dc_ir_vias" not in stream.finished:
        _emit_dc(bundle, fields, heatmaps_payload)
    if early_envelope is not None and bundle.envelope_request == early_request:
        bundle._envelope = early_envelope
    safe_current = bundle.safe_current_envelope
    if stream is not None:
        if coupled or include_loop_gnd or roi_zoom:
            solved = _snapshot(bundle, fields, heatmaps_payload, safe_current)
            if coupled:
                stream.publish("thermal_coupled", solved, full=True)
            if include_loop_gnd or roi_zoom:
                stream.begin("loop_and_roi")
                stream.publish("loop_and_roi", solved, full=True)
        stream.begin("rail_patches")

    patch_res = _generate_bridge_patches(entry, bundle, rule_overrides=rule_overrides)
    if stream is None:
        if not skip_board_audits:
            layout = _run_layout_task()
        full_payload = _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res)
    else:
        full_payload = _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res)
        stream.publish("rail_patches", full_payload, full=True)
        audits = {}
        if not skip_return_path:
            audits.update(return_path=_run_rp_only, impedance=_run_impedance_only)
        if not skip_board_audits:
            audits["layout_audit"] = _run_layout_task

        def _audit(stage, fn):
            stream.begin(stage)
            return fn()

        if audits:
            # Each audit needs a distinct context copy, in particular for the
            # vault-keyed cache and performance budget. Only this thread merges.
            workers = max(
                1,
                min(
                    len(audits),
                    perf_budget.cpu_threads if perf_active else 3,
                    _outer_pool_max_workers(),
                ),
            )
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="board-audit") as pool:
                futures = {
                    pool.submit(contextvars.copy_context().run, _audit, stage, fn): stage
                    for stage, fn in audits.items()
                }
                for future in as_completed(futures):
                    stream.job.check()
                    stage = futures[future]
                    if stage == "return_path":
                        bundle.return_path_report = future.result()
                        patch_res = _generate_bridge_patches(
                            entry, bundle, rule_overrides=rule_overrides
                        )
                    elif stage == "impedance":
                        impedance_payload = future.result()
                    else:
                        layout = future.result()
                    full_payload = _snapshot(
                        bundle, fields, heatmaps_payload, safe_current, patch_res
                    )
                    stream.publish(stage, full_payload, full=True)
        stream.job.check()

    if cached_rail_pair is None:
        stored_b = replace(bundle, return_path_report=None)
        stored_b._envelope = bundle._envelope
        with entry._rail_cache_lock:
            entry.rail_solves[rail_solve_key] = (stored_b, heatmaps_payload)
            while len(entry.rail_solves) > 8:
                entry.rail_solves.popitem(last=False)
    entry.last_bundles[target_net] = bundle
    entry.last_patches[target_net] = full_payload["patches"]
    return full_payload, round((time.perf_counter() - t0) * 1000.0, 2)


def _provenance_source(cache_source: str) -> str:
    """Map an `AnalysisCache.get()` status to the public provenance `source` vocabulary."""
    return {"memory": "cache_memory", "disk": "cache_disk"}.get(str(cache_source), "solved")


def _build_provenance(
    *,
    scope: str,
    net: str | None,
    revision: Mapping[str, Any] | None,
    conditions: Mapping[str, Any],
    geometry_hash: str | None,
    computed_at: str | None,
    source: str,
    include_computed_at: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    """Uniform provenance block so every physics number can show scope/rev/conditions/source."""
    rev = dict(revision) if revision else {"kind": "working", "sha": None, "dirty": None}
    cond = {str(k): v for k, v in conditions.items() if v is not None}
    ts: str | None = (computed_at or datetime.now(UTC).isoformat()) if include_computed_at else None
    prov: dict[str, Any] = {
        "scope": scope,
        "net": net,
        "revision": rev,
        "conditions": cond,
        "conditions_hash": conditions_hash(cond),
        "geometry_hash": geometry_hash or None,
        "computed_at": ts,
        "source": source,
    }
    prov.update(extra)
    return prov


def _working_revision(
    repo_root: str | None,
    board_path: str | None,
    *,
    canonical_sha256: str | None = None,
) -> dict[str, Any]:
    """Best-effort `{kind: working, sha: HEAD, dirty}` for a working-copy board.

    Never raises; unknown fields stay ``None`` (e.g. a live board without a repo).
    """
    rev: dict[str, Any] = {"kind": "working", "sha": None, "dirty": None}
    if not repo_root:
        return rev
    with contextlib.suppress(Exception):
        repo = HardwareRepo(repo_root)
        if not repo.is_initialized():
            return rev
        head: dict[str, Any] | None = None
        with contextlib.suppress(RefNotFoundError):
            head = repo.get_commit("HEAD")
        if head is None:
            rev["dirty"] = True
            return rev
        rev["sha"] = head.get("commit_id") or repo.resolve_ref("HEAD")
        if canonical_sha256:
            rev["dirty"] = canonical_sha256 != head.get("canonical_sha256")
        elif board_path:
            board_p = _vcs_resolve_path(board_path, repo.root_dir)
            if board_p.exists():
                rev["dirty"] = repo.status(board_p).get("state") != "clean"
    return rev


def _analysis_conditions(
    *,
    current_a: float,
    voltage_v: float,
    ambient_c: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    srcs: Sequence[str] | None = None,
    snks: Sequence[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    cond: dict[str, Any] = {
        "current_a": round(float(current_a), 6),
        "voltage_v": round(float(voltage_v), 6),
        "ambient_c": round(float(ambient_c), 4),
        "dx_mm": round(float(dx_mm), 6),
        "coupled": bool(coupled),
        "skip_return_path": bool(skip_return_path),
    }
    if srcs:
        cond["sources"] = sorted(str(s) for s in srcs)
    if snks:
        cond["sinks"] = sorted(str(s) for s in snks)
    for k, v in (extra or {}).items():
        if v is not None and v != {} and v != []:
            cond[str(k)] = v
    return cond


def _analysis_revision(req: Mapping[str, Any]) -> dict[str, Any]:
    repo_root = req.get("repo_root")
    board_path = req.get("board_path")
    return _working_revision(
        repo_root if isinstance(repo_root, str) else None,
        board_path if isinstance(board_path, str) else None,
    )


def _materialize_analysis_response(
    cache_entry: dict[str, Any],
    *,
    top_n: int,
    request_t0: float,
    cache_hit: bool,
    cache_source: str,
    entry: CachedBoardEntry,
    include_timing: bool = False,
    seal: bool = True,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Slice a cached full payload to `top_n` and isolate volatile timings into HTTP headers."""
    full = cache_entry["payload"]
    full_hotspots: list[dict[str, Any]] = full["hotspots"]
    full_vias: list[dict[str, Any]] = full["overloaded_vias"]
    full_splits: list[dict[str, Any]] = full["return_path_violations"]
    full_findings: list[dict[str, Any]] = full["findings"]

    hotspots = full_hotspots[:top_n]
    vias = full_vias[:top_n]
    splits = full_splits[:top_n]
    findings = full_findings[: max(top_n * 3, 20)]
    raw_layout = full.get("layout_audit")
    layout = copy.deepcopy(raw_layout) if isinstance(raw_layout, dict) else {}
    if layout:
        for key, omitted in (("findings", "omitted"), ("decoupling_loops", "loops_omitted")):
            items = list(layout.get(key) or ())
            layout[key] = items[:top_n]
            layout[omitted] = int(layout.get(omitted, 0)) + (len(items) - len(layout[key]))

    elapsed_ms = _q0((time.perf_counter() - request_t0) * 1000.0, 2)
    compute_ms = _q0(float(cache_entry.get("compute_elapsed_ms", 0.0)), 2)
    cached_ts = float(cache_entry.get("cached_ts", time.time()))
    age_s = 0.0 if not cache_hit else _q0(max(0.0, time.time() - cached_ts), 2)

    summary = dict(full["summary"])
    heatmaps = full["heatmaps"]
    if "primary_layer" not in summary:
        # A v9 disk hit may predate these additive view fields. Reuse its solution
        # and upgrade only the response, never a shared cached object.
        heatmaps = [{**hm, **_drop_fields(hm["drop_mv"])} for hm in heatmaps]
        summary["primary_layer"] = _analysis_primary_layer(entry, summary["net"], heatmaps)
    summary.pop("elapsed_ms", None)
    summary["cache_hit"] = bool(cache_hit)
    summary["counts"] = {
        "hotspots": {"total": len(full_hotspots), "shown": len(hotspots)},
        "vias": {"total": len(full_vias), "shown": len(vias)},
        "splits": {"total": int(summary["split_crossings_count"]), "shown": len(splits)},
    }

    cache_meta: dict[str, Any] = {
        "hit": bool(cache_hit),
        "source": cache_source,
        "cache_key": str(cache_entry["cache_key"])[:16],
    }
    if include_timing:
        summary["elapsed_ms"] = elapsed_ms
        cache_meta["cached_at"] = str(cache_entry["cached_at"])
        cache_meta["age_s"] = age_s
        cache_meta["compute_elapsed_ms"] = compute_ms

    timing_headers = {
        "X-EprjPhys-Elapsed-Ms": f"{elapsed_ms:.2f}",
        "X-EprjPhys-Compute-Ms": f"{compute_ms:.2f}",
        "X-EprjPhys-Cache-Age-S": f"{age_s:.2f}",
    }

    raw_imp = full.get("impedance")
    impedance_out: dict[str, Any] | None = None
    if isinstance(raw_imp, Mapping):
        impedance_out = dict(raw_imp)
        se_full = raw_imp.get("single_ended_checks")
        dp_full = raw_imp.get("diff_pair_checks")
        impedance_out["single_ended_checks"] = (
            list(se_full[:top_n]) if isinstance(se_full, list) else []
        )
        impedance_out["diff_pair_checks"] = (
            list(dp_full[:top_n]) if isinstance(dp_full, list) else []
        )

    payload = {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": full["geometry_hash"],
        "parse_warnings": list(full.get("parse_warnings") or []),
        "cache": cache_meta,
        "summary": summary,
        "roles": full.get("roles"),
        "loop_ir": full.get("loop_ir"),
        "roi_refinement": full.get("roi_refinement"),
        "contact_calibration": full.get("contact_calibration"),
        "impedance": impedance_out,
        "bbox_mm": full["bbox_mm"],
        "layers": full["layers"],
        "hotspots": hotspots,
        "overloaded_vias": vias,
        "return_path_violations": splits,
        "patches": full["patches"],
        "downgraded": full["downgraded"],
        "findings": findings,
        "heatmaps": heatmaps,
        "layout_audit": layout,
    }
    if full.get("performance_mode"):
        payload["performance_mode"] = True
    if "performance_budget" in full:
        payload["performance_budget"] = full["performance_budget"]
    with entry._rail_cache_lock:
        if full_splits and (
            len(entry.last_rp_crossings) != summary["split_crossings_count"]
            or entry.last_rp_crossings[:len(full_splits)] != full_splits
        ):
            entry.last_rp_crossings = full_splits
        entry.last_analysis_payload = dict(payload)
        entry.analysis_history.append({
            "time": time.time(), "summary": dict(summary),
            "geometry_hash": entry.geometry_hash,
            "analysis_key": payload.get("analysis_key"),
        })
        del entry.analysis_history[:-50]
    if not seal:
        return payload, timing_headers
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui")), timing_headers


def _constraints_from_rule_overrides(
    rule_overrides: dict[str, Any] | None,
    *,
    base_kwargs: Mapping[str, Any] | None = None,
) -> PatchConstraints | None:
    kwargs: dict[str, Any] = dict(base_kwargs or {})
    if isinstance(rule_overrides, Mapping) and rule_overrides:
        valid_fields = {f.name for f in dataclass_fields(PatchConstraints)}
        float_mapping = {
            "clearance_mm": "clearance_mm",
            "antipad_clearance_mm": "antipad_clearance_mm",
            "board_edge_clearance_mm": "board_edge_clearance_mm",
            "hole_clearance_mm": "hole_clearance_mm",
            "stitch_via_drill_mm": "stitching_via_drill_mm",
            "stitch_via_pad_mm": "stitching_via_pad_mm",
            "current_via_drill_mm": "current_via_drill_mm",
            "current_via_pad_mm": "current_via_pad_mm",
            "thermal_via_drill_mm": "thermal_via_drill_mm",
            "thermal_via_pad_mm": "thermal_via_pad_mm",
            "min_trace_width_mm": "min_trace_width_mm",
            "max_trace_width_mm": "max_trace_width_mm",
            "default_trace_width_mm": "default_trace_width_mm",
            "widen_factor": "widen_factor",
            "min_thermal_via_rise_c": "min_thermal_via_rise_c",
            "j_error_a_mm2": "j_error_a_mm2",
            "via_target_temp_rise_c": "via_target_temp_rise_c",
        }
        for src_k, dst_k in float_mapping.items():
            if dst_k not in valid_fields:
                continue
            val = rule_overrides.get(src_k)
            if val is not None:
                try:
                    fval = float(val)
                    if math.isfinite(fval) and fval > 0.0:
                        kwargs[dst_k] = fval
                except (TypeError, ValueError):
                    pass
        if (
            "max_patches_per_kind" in valid_fields
            and rule_overrides.get("max_patches_per_kind") is not None
        ):
            with contextlib.suppress(TypeError, ValueError):
                ival = int(rule_overrides["max_patches_per_kind"])
                if ival > 0:
                    kwargs["max_patches_per_kind"] = ival
    return PatchConstraints(**kwargs) if kwargs else None


def _bridge_constraints(
    entry: CachedBoardEntry, rule_overrides: dict[str, Any] | None
) -> PatchConstraints | None:
    is_demo = entry.project_uuid == DEMO_PROJECT_KEY_SEED or entry.document_uuid == DEMO_PCB_UUID
    demo_defaults = (
        {
            "max_trace_width_mm": 2.0,
            "stitching_via_drill_mm": 0.32,
            "stitching_via_pad_mm": 0.65,
        }
        if is_demo
        else None
    )
    return _constraints_from_rule_overrides(rule_overrides, base_kwargs=demo_defaults)


def _generate_bridge_patches(
    entry: CachedBoardEntry,
    bundle: BoardAnalysisBundle,
    rule_overrides: dict[str, Any] | None = None,
) -> PatchGenerationResult:
    constraints = _bridge_constraints(entry, rule_overrides)
    if constraints is not None:
        return generate_patches_for_bundle(bundle, constraints=constraints)
    return generate_patches_for_bundle(bundle)


def _analysis_cache_record(entry, cache_key, payload, elapsed_ms):
    now = time.time()
    return {
        "schema_version": CACHE_SCHEMA_VERSION,
        "cache_key": cache_key,
        "geometry_hash": entry.geometry_hash,
        "board_token": entry.board_token,
        "cached_at": datetime.fromtimestamp(now, tz=UTC).isoformat(),
        "cached_ts": now,
        "compute_elapsed_ms": elapsed_ms,
        "payload": payload,
    }


def _analyze_cached_board_with_headers(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
    seal: bool = True,
    probe_only: bool = False,
    stream: _AnalysisStream | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    t0 = time.perf_counter()
    token_raw = req.get("board_token")
    if token_raw is not None and not isinstance(token_raw, str):
        raise BridgeValidationError("Parameter 'board_token' must be a string.")
    token = (token_raw or "").strip()
    if not token:
        raise BridgeValidationError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = _parse_finite_float(
        req.get("dx_mm", 0.5),
        "dx_mm",
        min_val=MIN_DX_MM,
        max_val=MAX_DX_MM,
    )
    coupled = bool(req.get("coupled", False))
    skip_board_audits = bool(req.get("skip_board_audits", False))
    skip_return_path = bool(req.get("skip_return_path", False)) or skip_board_audits
    top_n = _parse_bounded_int(
        req.get("top_n", 10),
        "top_n",
        min_val=MIN_TOP_N,
        max_val=MAX_TOP_N,
    )
    ambient_temp_c = _parse_finite_float(
        req.get("ambient_temp_c", entry.intent.ambient_temp_c),
        "ambient_temp_c",
        min_val=MIN_AMBIENT_TEMP_C,
        max_val=MAX_AMBIENT_TEMP_C,
    )
    force_refresh = bool(req.get("force_refresh", False))
    include_timing = bool(req.get("include_timing", False))
    explicit_sinks = isinstance(req.get("sink_refs"), list) and len(req["sink_refs"]) > 0
    p3 = _extract_phase3_request_options(entry, req, target_net)
    plan = _dc_plan(entry, req, target_net, voltage_v, current_a, ambient_temp_c, p3, srcs, snks)
    current_a = plan.excitation_a

    geometry_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
    entry.geometry_hash = geometry_hash

    screening = _screening_context(entry, req, target_net)
    layout_limit_overrides = _extract_layout_limit_overrides(req)
    active_perf_budget = current_performance_budget()
    perf_mode_active = bool(req.get("performance_mode", False)) or (
        active_perf_budget is not None and active_perf_budget.enabled
    )
    cache_key = _build_analysis_cache_key(
        context={
            "precheck": plan.inputs(),
            "layout_v1": (
                None if skip_board_audits else _layout_input_hash(entry.board, entry.intent)
            ),
            "layout_limits": layout_limit_overrides,
            "safe_current_envelope": screening,
            "stackup": entry.intent.stackup_preset,
            "rules": req.get("rule_overrides"),
            "board_rules": asdict(entry.board.design_rules) if entry.board.design_rules else None,
            "patch_constraints": asdict(
                _bridge_constraints(entry, req.get("rule_overrides")) or PatchConstraints()
            ),
        },
        geometry_hash=geometry_hash,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        explicit_sinks=explicit_sinks,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=skip_return_path,
        ambient_temp_c=ambient_temp_c,
        sink_currents=p3["sink_currents"],
        sink_weights=p3["sink_weights"],
        device_powers_w=p3["device_powers_w"],
        include_loop_gnd=p3["include_loop_gnd"],
        gnd_net=p3["gnd_net"],
        roi_zoom=p3["roi_zoom"],
        roi_bc_mode=p3["roi_bc_mode"],
        calibrate_vias=p3["calibrate_vias"],
        port_radius_mm=p3["port_radius_mm"],
        roi_dx_mm=p3["roi_dx_mm"],
        performance_mode=perf_mode_active,
        skip_board_audits=skip_board_audits,
    )

    prov_conditions = _analysis_conditions(
        current_a=current_a,
        voltage_v=voltage_v,
        ambient_c=ambient_temp_c,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=skip_return_path,
        srcs=srcs,
        snks=snks,
        extra={
            "precheck": plan.inputs(),
            "safe_current_envelope": screening,
            "sink_currents": p3["sink_currents"],
            "sink_weights": p3["sink_weights"],
            "device_powers_w": p3["device_powers_w"],
            "include_loop_gnd": p3["include_loop_gnd"] or None,
            "roi_zoom": p3["roi_zoom"] or None,
            "roi_bc_mode": p3["roi_bc_mode"] if p3["roi_bc_mode"] != "flux_matched" else None,
            "calibrate_vias": p3["calibrate_vias"] or None,
            "port_radius_mm": p3["port_radius_mm"],
            "roi_dx_mm": p3["roi_dx_mm"],
            "skip_board_audits": True if skip_board_audits else None,
        },
    )
    prov_revision = _analysis_revision(req)

    def _with_provenance(
        result: tuple[dict[str, Any], dict[str, str]],
        record: Mapping[str, Any],
        cache_source: str,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        payload_out, headers_out = result
        computed_iso = str(record.get("cached_at") or "") or datetime.now(UTC).isoformat()
        headers_out["X-EprjPhys-Computed-At"] = computed_iso
        payload_out["provenance"] = _build_provenance(
            scope="net",
            net=target_net,
            revision=prov_revision,
            conditions=prov_conditions,
            geometry_hash=geometry_hash,
            computed_at=computed_iso,
            source=_provenance_source(cache_source),
            include_computed_at=include_timing,
        )
        return payload_out, headers_out

    if analysis_cache is not None and not force_refresh:
        cached_entry, source = analysis_cache.get(cache_key, record_miss=False)
        if cached_entry is not None:
            return _with_provenance(
                _materialize_analysis_response(
                    cached_entry,
                    top_n=top_n,
                    request_t0=t0,
                    cache_hit=True,
                    cache_source=source,
                    entry=entry,
                    include_timing=include_timing,
                    seal=seal,
                ),
                cached_entry,
                source,
            )

    if probe_only:
        return {}, {}

    key_lock = key_lock_getter(cache_key) if key_lock_getter is not None else threading.Lock()
    with key_lock:
        if analysis_cache is not None and not force_refresh:
            cached_entry, source = analysis_cache.get(cache_key)
            if cached_entry is not None:
                return _with_provenance(
                    _materialize_analysis_response(
                        cached_entry,
                        top_n=top_n,
                        request_t0=t0,
                        cache_hit=True,
                        cache_source=source,
                        entry=entry,
                        include_timing=include_timing,
                        seal=seal,
                    ),
                    cached_entry,
                    source,
                )

        if solve_semaphore is not None:
            solve_semaphore.acquire()
        try:
            if analysis_cache is not None:
                entry.expire_rail_results(analysis_cache._ttl)
            full_payload, compute_elapsed_ms = _compute_full_analysis_payload(
                entry,
                stream=stream,
                dc_plan=plan,
                envelope_policy=screening["policy"],
                target_net=target_net,
                srcs=srcs,
                snks=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                dx_mm=dx_mm,
                coupled=coupled,
                skip_return_path=skip_return_path,
                ambient_temp_c=ambient_temp_c,
                force_refresh=force_refresh,
                return_path_cache=return_path_cache,
                impedance_cache=impedance_cache,
                layout_audit_cache=layout_audit_cache,
                skip_board_audits=skip_board_audits,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
                rule_overrides=req.get("rule_overrides")
                if isinstance(req.get("rule_overrides"), dict)
                else None,
                layout_limit_overrides=layout_limit_overrides,
            )
        finally:
            if solve_semaphore is not None:
                solve_semaphore.release()

        if stream is not None:
            stream.job.check()
        cache_record = _analysis_cache_record(entry, cache_key, full_payload, compute_elapsed_ms)
        if analysis_cache is not None:
            analysis_cache.put(cache_key, cache_record)

    return _with_provenance(
        _materialize_analysis_response(
            cache_record,
            top_n=top_n,
            request_t0=t0,
            cache_hit=False,
            cache_source="computed",
            entry=entry,
            include_timing=include_timing,
            seal=seal,
        ),
        cache_record,
        "computed",
    )


def _analyze_cached_board(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
) -> dict[str, Any]:
    payload, _ = _analyze_cached_board_with_headers(
        cache,
        req,
        analysis_cache=analysis_cache,
        return_path_cache=return_path_cache,
        impedance_cache=impedance_cache,
        layout_audit_cache=layout_audit_cache,
        solve_semaphore=solve_semaphore,
        key_lock_getter=key_lock_getter,
    )
    return payload


def _reconstruct_via_currents(raw_vias: list[dict[str, Any]]) -> list[ViaCurrentResult]:
    out: list[ViaCurrentResult] = []
    for item in raw_vias:
        seg_raw = item.get("segment_currents_a") or {}
        seg_map: dict[tuple[str, str], float] = {}
        if isinstance(seg_raw, dict):
            for key, val in seg_raw.items():
                if "->" in str(key):
                    left, right = str(key).split("->", 1)
                else:
                    left = right = str(key)
                seg_map[(left, right)] = float(val)
        out.append(
            ViaCurrentResult(
                via_id=str(item["via_id"]),
                net=str(item["net"]),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                start_layer=str(item["start_layer"]),
                end_layer=str(item["end_layer"]),
                drill_mm=float(item["drill_mm"]),
                pad_mm=float(item["pad_mm"]),
                plating_m=float(item["plating_m"]),
                barrel_length_m=float(item["barrel_length_m"]),
                resistance_ohm=float(item["resistance_ohm"]),
                current_a=float(item["current_a"]),
                joule_power_w=float(item["joule_power_w"]),
                connected=bool(item.get("connected", True)),
                segment_currents_a=seg_map,
            )
        )
    return out


def _reconstruct_return_path_crossings(
    raw_crossings: list[dict[str, Any]],
) -> list[BoardReturnPathCrossing]:
    out: list[BoardReturnPathCrossing] = []
    for cr in raw_crossings:
        kind_raw = str(cr.get("kind", ReturnPathIssueKind.SPLIT_CROSSING.value))
        try:
            kind = ReturnPathIssueKind(kind_raw)
        except ValueError:
            kind = ReturnPathIssueKind.SPLIT_CROSSING
        start = cr["start_mm"]
        end = cr["end_mm"]
        stitch = cr.get("suggested_stitching_via_mm") or [
            0.5 * (float(start[0]) + float(end[0])),
            0.5 * (float(start[1]) + float(end[1])),
        ]
        out.append(
            BoardReturnPathCrossing(
                net=str(cr["net"]),
                layer=str(cr["layer"]),
                ref_layer=str(cr["ref_layer"]),
                kind=kind,
                start_mm=(float(start[0]), float(start[1])),
                end_mm=(float(end[0]), float(end[1])),
                length_mm=float(cr.get("length_mm", 0.0)),
                trace_width_mm=float(cr.get("trace_width_mm", 0.0)),
                severity_score=float(cr.get("severity_score", 0.0)),
                suggested_stitching_via_mm=(float(stitch[0]), float(stitch[1])),
                stitching_net=str(cr.get("stitching_net", "GND")),
                reference_layers_checked=tuple(
                    str(layer) for layer in cr.get("reference_layers_checked", ())
                ),
                note=str(cr.get("note", "")),
                merged_count=int(cr.get("merged_count", 1)),
                antipad_vias=tuple(AntipadVia(**v) for v in cr.get("antipad_vias", ())),
                max_transition_via_dist_mm=float(cr.get("max_transition_via_dist_mm", 2.5)),
            )
        )
    return out


def _analyze_cached_board_via_worker(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    solver_runner: TerminableSolverRunner,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
) -> dict[str, Any]:
    """Run `/api/v1/analyze` through the isolated `TerminableSolverRunner`."""
    t0 = time.perf_counter()
    token = str(req.get("board_token") or "").strip()
    if not token:
        raise ValueError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = float(req.get("dx_mm", 0.5))
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive.")
    coupled = bool(req.get("coupled", False))
    skip_board_audits = bool(req.get("skip_board_audits", False))
    skip_return_path = bool(req.get("skip_return_path", False)) or skip_board_audits
    top_n = max(1, int(req.get("top_n", 10)))
    ambient_temp_c = float(req.get("ambient_temp_c", entry.intent.ambient_temp_c))
    options = _extract_phase3_request_options(entry, req, target_net)
    plan = _dc_plan(
        entry, req, target_net, voltage_v, current_a, ambient_temp_c, options, srcs, snks
    )
    current_a = plan.excitation_a
    screening = _screening_context(entry, req, target_net)
    worker_timeout_raw = req.get("worker_timeout_ms")
    worker_timeout_ms = None if worker_timeout_raw is None else worker_timeout_raw
    perf_budget = current_performance_budget()
    if perf_budget is not None and perf_budget.enabled and worker_timeout_ms is None:
        worker_timeout_ms = perf_budget.worker_timeout_ms

    board = entry.board
    if entry.intent.stackup_preset:
        board = apply_stackup_preset(board, entry.intent.stackup_preset)
    board_dict = PreparedBoard(board_geometry_to_dict(board))

    solver_payload: dict[str, Any] = {
        "board": board_dict,
        "sink_currents": plan.scaled_currents(options["sink_currents"]),
        "sink_weights": options["sink_weights"],
        "net": target_net,
        "source_refs": srcs,
        "sink_refs": snks,
        "v_source": voltage_v,
        "total_current_a": current_a,
        "dx_mm": dx_mm,
        "dy_mm": dx_mm,
        "top_n_hotspots": top_n,
        "auto_coarsen": True,
        "ignore_disconnected_sinks": not bool(req.get("strict_connectivity", False)),
    }
    if perf_budget is not None and perf_budget.enabled:
        solver_payload["max_grid_cells"] = perf_budget.max_grid_cells

    thermal_dict: dict[str, Any] | None = None
    if coupled:
        solver_payload["ambient_temp_c"] = ambient_temp_c
        coupled_dict = solver_runner.run(
            "thermal_25d",
            "solve_coupled_from_board",
            solver_payload,
            timeout_ms=worker_timeout_ms,
            include_fields=True,
        )
        ir_dict = coupled_dict["final_ir_result"]
        thermal_dict = coupled_dict["thermal_result"]
        via_rep_dict = coupled_dict["via_check"]
        via_top_overloaded = list(via_rep_dict.get("top_overloaded", ()))
        overloaded_vias_count = int(via_rep_dict.get("overloaded_count", 0))
        peak_temp_c = (
            round(float(thermal_dict["peak_temp_c"]), 3)
            if thermal_dict.get("peak_temp_c") is not None
            else None
        )
    else:
        solver_payload["temp_c"] = ambient_temp_c
        ir_dict = solver_runner.run(
            "dc_ir_25d",
            "solve_from_board",
            solver_payload,
            timeout_ms=worker_timeout_ms,
            include_fields=True,
        )
        via_objs = _reconstruct_via_currents(list(ir_dict.get("via_currents", ())))
        via_rep = check_via_currents(via_objs, ambient_temp_c=ambient_temp_c, top_n=top_n)
        via_top_overloaded = [asdict(v) for v in via_rep.top_overloaded]
        overloaded_vias_count = int(via_rep.overloaded_count)
        peak_temp_c = None

    rail = entry.intent.get_rail(target_net)
    if not rail and entry.draft_intent:
        rail = entry.draft_intent.get_rail(target_net)
    spec = envelope_spec(
        board,
        rail,
        plan,
        net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        sink_currents=options["sink_currents"],
        sink_weights=options["sink_weights"],
        policy=EnvelopePolicy(**screening["policy"]),
        dx_mm=dx_mm,
        nominal_currents=screening["nominal_currents"],
        include_loop_gnd=options["include_loop_gnd"],
        gnd_net=options["gnd_net"],
    )
    safe_current = solver_runner.run(
        "dc_ir_25d",
        "safe_current_envelope",
        {"board": board_dict, "spec": asdict(spec)},
        timeout_ms=worker_timeout_ms,
        include_fields=False,
    )
    rp_dict: dict[str, Any] | None = None
    rp_crossings_objs: list[BoardReturnPathCrossing] = []
    if not skip_return_path:
        rp_dict = solver_runner.run(
            "return_path",
            "scan_board",
            {"board": board_dict},
            timeout_ms=worker_timeout_ms,
        )
        rp_crossings_objs = _reconstruct_return_path_crossings(
            list(rp_dict.get("crossings", ()))
        )

    ir_hs = [
        IrDropHotspot(
            net=target_net,
            layer=str(h["layer"]),
            x_mm=float(h["x_mm"]),
            y_mm=float(h["y_mm"]),
            current_density_a_per_mm2=float(h["current_density_a_per_mm2"]),
            ir_drop_mv=float(h["ir_drop_mv"]),
        )
        for h in ir_dict.get("hotspots", ())
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=str(h["layer"]),
                x_mm=float(h["x_mm"]),
                y_mm=float(h["y_mm"]),
                temp_c=float(h["temperature_c"]),
                temp_rise_c=float(h["temp_rise_c"]),
                net=target_net,
            )
            for h in thermal_dict.get("hotspots", ())
            if float(h.get("temp_rise_c", 0.0)) >= 5.0
        ]
        if thermal_dict is not None
        else []
    )
    via_pad_lookup = {
        (round(float(v["x_mm"]), 3), round(float(v["y_mm"]), 3)): float(v["pad_mm"])
        for v in ir_dict.get("via_currents", ())
    }
    ov_specs = [
        OverloadedViaSpec(
            net=str(v.get("net") or target_net),
            x_mm=float(v["x_mm"]),
            y_mm=float(v["y_mm"]),
            start_layer=str(v["start_layer"]),
            end_layer=str(v["end_layer"]),
            current_a=float(v["abs_current_a"]),
            utilization_ratio=float(v["utilization"]),
            drill_mm=float(v["drill_mm"]),
            pad_mm=max(
                via_pad_lookup.get(
                    (round(float(v["x_mm"]), 3), round(float(v["y_mm"]), 3)),
                    float(v["drill_mm"]) * 2.0,
                ),
                float(v["drill_mm"]) + 0.25,
            ),
        )
        for v in via_top_overloaded
        if v.get("status") in {"WARNING", "OVERLOAD"}
    ]
    patch_res = generate_additive_patches(
        board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_specs,
        return_path_crossings=rp_crossings_objs,
        constraints=_bridge_constraints(entry, req.get("rule_overrides")),
    )

    hotspots_payload = [
        {
            "rank": int(h["rank"]),
            "layer": str(h["layer"]),
            "x_mm": round(float(h["x_mm"]), 3),
            "y_mm": round(float(h["y_mm"]), 3),
            "x_mil": _mm_to_mil(float(h["x_mm"])),
            "y_mil": _mm_to_mil(float(h["y_mm"])),
            "zoom_box_mil": _zoom_box_mil(float(h["x_mm"]), float(h["y_mm"])),
            "current_density_a_mm2": round(float(h["current_density_a_per_mm2"]), 3),
            "drop_mv": round(float(h["ir_drop_mv"]), 3),
            "reason": (
                f"Peak |J|={float(h['current_density_a_per_mm2']):.1f} A/mm^2, "
                f"IR drop={float(h['ir_drop_mv']):.2f} mV on {h['layer']}"
            ),
        }
        for h in list(ir_dict.get("hotspots", ()))[:top_n]
    ]

    vias_payload = []
    for v in via_top_overloaded[:top_n]:
        vx, vy = float(v["x_mm"]), float(v["y_mm"])
        drill_mm = float(v["drill_mm"])
        pad_mm = via_pad_lookup.get((round(vx, 3), round(vy, 3)), drill_mm * 2.0)
        vias_payload.append(
            {
                "via_id": str(v["via_id"]),
                "net": str(v.get("net") or target_net),
                "x_mm": round(vx, 3),
                "y_mm": round(vy, 3),
                "x_mil": _mm_to_mil(vx),
                "y_mil": _mm_to_mil(vy),
                "zoom_box_mil": _zoom_box_mil(vx, vy),
                "current_a": round(float(v["abs_current_a"]), 4),
                "max_current_a": round(float(v["rated_current_a"]), 4),
                "utilization": round(float(v["utilization"]), 3),
                "drill_mm": round(drill_mm, 3),
                "pad_mm": round(pad_mm, 3),
            }
        )

    rp_rows = _return_violations(rp_crossings_objs, patch_res)
    rp_payload = rp_rows[:top_n]
    if not skip_return_path:
        with entry._rail_cache_lock:
            entry.last_rp_crossings = rp_rows
    patches_payload, downgraded_payload = _format_patches_payload(patch_res)

    impedance_payload: dict[str, Any] | None = None
    if not skip_return_path:
        geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
        entry.geometry_hash = geometry_hash
        imp_rep, _ = _scan_board_impedance_cached(
            board,
            _audit_geometry_key(geometry_hash, entry.intent),
            impedance_cache=impedance_cache,
            force_refresh=bool(req.get("force_refresh", False)),
        )
        impedance_payload = _serialize_impedance_summary(imp_rep, top_n=top_n)

    max_ir_drop_v = float(ir_dict.get("max_ir_drop_v") or 0.0)
    ref_v = float(ir_dict.get("reference_voltage_v") or voltage_v)
    max_drop_mv = max_ir_drop_v * 1.0e3
    min_voltage_v = ref_v - max_ir_drop_v
    if skip_board_audits:
        layout = _deferred_layout_audit_stub()
    else:
        geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
        entry.geometry_hash = geometry_hash
        layout_limit_overrides = _extract_layout_limit_overrides(req)
        layout_hash = _layout_input_hash(board, entry.intent)
        overrides_fp = canonical_json_fingerprint(dict(layout_limit_overrides or {}))
        force_refresh_worker = bool(req.get("force_refresh", False))
        full_layout = (
            layout_audit_cache.get(geometry_hash, layout_hash, overrides_fp)
            if (layout_audit_cache is not None and not force_refresh_worker)
            else None
        )
        if full_layout is None:
            review = LayoutCache() if force_refresh_worker else entry.layout_review
            with review.scope(board), entry.mountings.inputs.scope(board):
                full_layout = _run_layout_audit_with_overrides(
                    board,
                    entry.intent,
                    top_n=CACHE_ITEM_CAP,
                    layout_limit_overrides=layout_limit_overrides,
                )
            if layout_audit_cache is not None:
                layout_audit_cache.put(geometry_hash, layout_hash, overrides_fp, full_layout)
        layout = copy.deepcopy(full_layout)
        for key, omitted in (("findings", "omitted"), ("decoupling_loops", "loops_omitted")):
            items = list(layout.get(key) or ())
            layout[key] = items[:top_n]
            layout[omitted] = int(layout.get(omitted, 0)) + (len(items) - len(layout[key]))
    findings: list[dict] = []
    if layout["finding_count"]:
        _append_manual_layout_findings(findings, layout)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    heatmaps = _build_heatmaps_payload_from_dicts(ir_dict, thermal_dict)
    worker_summary: dict[str, Any] = {
        "net": target_net,
        "primary_layer": _analysis_primary_layer(entry, target_net, heatmaps),
        "safe_current_envelope": safe_current,
        "health_basis": "unit_current_trial" if plan.mode == "normalized" else "operating",
        "overall_summary": safe_current["summary_zh"],
        **({"health_level": envelope_health("ok", safe_current)}
           if safe_current.get("decision") in {"exceeds", "allocation_sensitive"} else {}),
        "precheck": plan.result(
            coupled_dict.get("cold_dc") if coupled else ir_dict.get("dc_reference"),
            coupled=coupled,
        ),
        "voltage_v": round(voltage_v, 4),
        "current_a": round(current_a, 4),
        "max_drop_mv": round(max_drop_mv, 3),
        "min_voltage_v": round(min_voltage_v, 5),
        "peak_j_a_per_mm2": round(
            float(ir_dict.get("peak_current_density_a_per_mm2") or 0.0), 3
        ),
        "peak_temp_c": peak_temp_c,
        "solver_backend": str(ir_dict.get("solver_used") or "worker"),
        "overloaded_vias_count": overloaded_vias_count,
        "split_crossings_count": int(rp_dict.get("total_crossings", 0)) if rp_dict else 0,
        "screened_via_escapes": int(rp_dict.get("screened_via_escapes", 0)) if rp_dict else 0,
        "proposed_patches_count": len(patches_payload),
        "skipped_sinks": list(ir_dict.get("skipped_sinks", ())),
        "elapsed_ms": elapsed_ms,
        "worker_isolated": True,
        "layout_findings_count": layout["finding_count"],
        "source_refs": srcs,
        "sink_refs": snks,
    }
    if skip_board_audits:
        worker_summary["board_audits_deferred"] = True

    payload = {
        "ok": True,
        "layout_audit": layout,
        "findings": findings,
        "parse_warnings": list(board.parse_warnings),
        "summary": worker_summary,
        "impedance": impedance_payload,
        "bbox_mm": _board_bbox_list(board),
        "layers": [layer.name for layer in board.copper_layers()],
        "hotspots": hotspots_payload,
        "overloaded_vias": vias_payload,
        "return_path_violations": rp_payload,
        "patches": patches_payload,
        "downgraded": downgraded_payload,
        "heatmaps": heatmaps,
        "provenance": _build_provenance(
            scope="net",
            net=target_net,
            revision=_analysis_revision(req),
            conditions=_analysis_conditions(
                current_a=current_a,
                voltage_v=voltage_v,
                ambient_c=ambient_temp_c,
                dx_mm=dx_mm,
                coupled=coupled,
                skip_return_path=skip_return_path,
                srcs=srcs,
                snks=snks,
                extra={
                    "precheck": plan.inputs(),
                    "safe_current_envelope": screening,
                    "sink_currents": options["sink_currents"],
                    "sink_weights": options["sink_weights"],
                    "skip_board_audits": True if skip_board_audits else None,
                },
            ),
            geometry_hash=entry.geometry_hash or compute_geometry_hash(board),
            computed_at=None,
            source="solved",
        ),
    }
    _stamp_performance_metadata(payload, perf_budget)
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui"))


def _lease_error_http_status(code: str) -> int:
    if code == "BRIDGE_OFFLINE":
        return int(HTTPStatus.SERVICE_UNAVAILABLE)
    if code == "TARGET_CLIENT_NOT_FOUND":
        return int(HTTPStatus.NOT_FOUND)
    return int(HTTPStatus.CONFLICT)


def _worker_error_http_status(code: str) -> int:
    if code == "SOLVER_WORKER_TIMEOUT":
        return int(HTTPStatus.GATEWAY_TIMEOUT)
    if code == "SOLVER_WORKER_BUSY":
        return int(HTTPStatus.SERVICE_UNAVAILABLE)
    if code in {"INVALID_WORKER_TIMEOUT", "SOLVER_WORKER_INVALID_INPUT"}:
        return int(HTTPStatus.BAD_REQUEST)
    if code in {"SOLVER_INPUT_SIZE_LIMIT", "SOLVER_RESULT_SIZE_LIMIT"}:
        return int(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    return int(HTTPStatus.INTERNAL_SERVER_ERROR)


def _coordinator_error_http_status(code: str) -> int:
    if code in {"RATE_LIMITED", "QUEUE_FULL"}:
        return int(HTTPStatus.TOO_MANY_REQUESTS)
    return int(HTTPStatus.SERVICE_UNAVAILABLE)


def _parse_point_2d_mm(raw: Any, name: str, *, scale: float = 1.0) -> tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        x = _parse_finite_float(raw[0], f"{name}[0]") * scale
        y = _parse_finite_float(raw[1], f"{name}[1]") * scale
        return (x, y)
    if isinstance(raw, Mapping):
        rx = raw.get("x_mm") if scale == 1.0 else raw.get("x_mil")
        ry = raw.get("y_mm") if scale == 1.0 else raw.get("y_mil")
        if rx is None:
            rx = raw.get("x")
        if ry is None:
            ry = raw.get("y")
        x = _parse_finite_float(rx, f"{name}.x") * scale
        y = _parse_finite_float(ry, f"{name}.y") * scale
        return (x, y)
    raise BridgeValidationError(f"Parameter '{name}' must be a [x, y] coordinate pair.")


def _is_widen_patch_dict(item: Mapping[str, Any]) -> bool:
    raw_kind = str(item.get("kind") or "").strip().lower()
    if raw_kind:
        return raw_kind in LINE_KINDS
    nested = item.get("params") if isinstance(item.get("params"), Mapping) else {}
    widen_keys = (
        "target_width_mm",
        "target_width_mil",
        "new_width_mm",
        "line_width_mil",
        "start_mm",
        "end_mm",
        "start_mil",
        "end_mil",
    )
    return any(k in item or k in nested for k in widen_keys)


def _parse_candidate_patch_dict(
    item: Mapping[str, Any],
    *,
    default_net: str,
    default_layer: str,
    index: int,
) -> AdditivePatch:
    nested = item.get("params")
    if nested is not None and not isinstance(nested, Mapping):
        raise BridgeValidationError(f"candidate_patches[{index}].params must be an object.")
    merged: dict[str, Any] = dict(nested) if isinstance(nested, Mapping) else {}
    for k, v in item.items():
        if k != "params" and v is not None:
            merged[k] = v

    raw_kind = str(item.get("kind") or "").strip().lower()
    if not raw_kind:
        kind = PatchKind.WIDEN_TRACE if _is_widen_patch_dict(item) else PatchKind.ADD_CURRENT_VIA
    else:
        try:
            kind = PatchKind(raw_kind)
        except ValueError as exc:
            raise BridgeValidationError(
                f"Unsupported patch kind '{raw_kind}' at candidate_patches[{index}]."
            ) from exc

    if widening_disabled(kind):
        raise BridgeValidationError(
            f"Unsupported patch kind '{kind}' at candidate_patches[{index}]."
        )

    patch_id = str(item.get("patch_id") or f"cand_{index}").strip() or f"cand_{index}"
    net = str(item.get("net") or default_net).strip() or default_net
    layer = str(item.get("layer") or default_layer).strip() or default_layer
    params: dict[str, Any] = {}

    if kind in ROUTED_KINDS or "routes_mm" in merged:
        params = {k: merged[k] for k in _LINE_KEYS if k in merged}
        patch = AdditivePatch(patch_id, kind, net, layer, params)
        try:
            parse_routes(patch)
        except ValueError as exc:
            raise BridgeValidationError(
                f"Invalid LINE ledger at candidate_patches[{index}]: {exc}"
            ) from exc
        return patch

    if kind == PatchKind.WIDEN_TRACE:
        if merged.get("start_mm") is not None:
            params["start_mm"] = _parse_point_2d_mm(
                merged["start_mm"], f"candidate_patches[{index}].start_mm"
            )
        elif merged.get("start_mil") is not None:
            params["start_mm"] = _parse_point_2d_mm(
                merged["start_mil"], f"candidate_patches[{index}].start_mil", scale=MIL_TO_MM
            )
        if merged.get("end_mm") is not None:
            params["end_mm"] = _parse_point_2d_mm(
                merged["end_mm"], f"candidate_patches[{index}].end_mm"
            )
        elif merged.get("end_mil") is not None:
            params["end_mm"] = _parse_point_2d_mm(
                merged["end_mil"], f"candidate_patches[{index}].end_mil", scale=MIL_TO_MM
            )
        if merged.get("x_mm") is not None and merged.get("y_mm") is not None:
            params["x_mm"] = _parse_finite_float(merged["x_mm"], f"candidate_patches[{index}].x_mm")
            params["y_mm"] = _parse_finite_float(merged["y_mm"], f"candidate_patches[{index}].y_mm")
        elif merged.get("x_mil") is not None and merged.get("y_mil") is not None:
            x_mil = _parse_finite_float(merged["x_mil"], f"candidate_patches[{index}].x_mil")
            y_mil = _parse_finite_float(merged["y_mil"], f"candidate_patches[{index}].y_mil")
            params["x_mm"] = x_mil * MIL_TO_MM
            params["y_mm"] = y_mil * MIL_TO_MM

        target_width_mm: float | None = None
        for key in ("new_width_mm", "target_width_mm", "width_mm"):
            if merged.get(key) is not None:
                target_width_mm = _parse_finite_float(
                    merged[key],
                    f"candidate_patches[{index}].{key}",
                    min_val=0.0,
                    exclusive_min=True,
                )
                break
        if target_width_mm is None:
            for key in ("target_width_mil", "line_width_mil"):
                if merged.get(key) is not None:
                    target_width_mm = (
                        _parse_finite_float(
                            merged[key],
                            f"candidate_patches[{index}].{key}",
                            min_val=0.0,
                            exclusive_min=True,
                        )
                        * MIL_TO_MM
                    )
                    break
        if target_width_mm is None:
            raise BridgeValidationError(
                f"widen_trace patch at candidate_patches[{index}] requires a positive "
                "'target_width_mm' (or 'target_width_mil' / 'width_mm')."
            )
        params["target_width_mm"] = target_width_mm
        if not (
            ("start_mm" in params and "end_mm" in params) or ("x_mm" in params and "y_mm" in params)
        ):
            raise BridgeValidationError(
                f"widen_trace patch at candidate_patches[{index}] requires "
                "(start_mm, end_mm) or (x_mm, y_mm)."
            )
    else:
        if merged.get("x_mm") is not None and merged.get("y_mm") is not None:
            params["x_mm"] = _parse_finite_float(merged["x_mm"], f"candidate_patches[{index}].x_mm")
            params["y_mm"] = _parse_finite_float(merged["y_mm"], f"candidate_patches[{index}].y_mm")
        elif merged.get("x_mil") is not None and merged.get("y_mil") is not None:
            x_mil = _parse_finite_float(merged["x_mil"], f"candidate_patches[{index}].x_mil")
            y_mil = _parse_finite_float(merged["y_mil"], f"candidate_patches[{index}].y_mil")
            params["x_mm"] = x_mil * MIL_TO_MM
            params["y_mm"] = y_mil * MIL_TO_MM
        else:
            raise BridgeValidationError(
                f"Via patch at candidate_patches[{index}] requires (x_mm, y_mm) or (x_mil, y_mil)."
            )
        if merged.get("drill_mm") is not None:
            drill_mm = _parse_finite_float(
                merged["drill_mm"],
                f"candidate_patches[{index}].drill_mm",
                min_val=0.0,
                exclusive_min=True,
            )
        elif merged.get("hole_mil") is not None:
            drill_mm = (
                _parse_finite_float(
                    merged["hole_mil"],
                    f"candidate_patches[{index}].hole_mil",
                    min_val=0.0,
                    exclusive_min=True,
                )
                * MIL_TO_MM
            )
        else:
            drill_mm = 0.3
        if merged.get("pad_mm") is not None:
            pad_mm = _parse_finite_float(
                merged["pad_mm"],
                f"candidate_patches[{index}].pad_mm",
                min_val=0.0,
                exclusive_min=True,
            )
        elif merged.get("diameter_mil") is not None:
            pad_mm = (
                _parse_finite_float(
                    merged["diameter_mil"],
                    f"candidate_patches[{index}].diameter_mil",
                    min_val=0.0,
                    exclusive_min=True,
                )
                * MIL_TO_MM
            )
        else:
            pad_mm = max(drill_mm * 2.0, 0.5)
        params["drill_mm"] = drill_mm
        params["pad_mm"] = pad_mm
        if isinstance(merged.get("start_layer"), str) and merged["start_layer"].strip():
            params["start_layer"] = merged["start_layer"].strip()
        if isinstance(merged.get("end_layer"), str) and merged["end_layer"].strip():
            params["end_layer"] = merged["end_layer"].strip()

    return AdditivePatch(patch_id=patch_id, kind=kind, net=net, layer=layer, params=params)


def _compute_what_if_delta_metrics(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    b_drop = float(before.get("max_drop_mv", 0.0) or 0.0)
    a_drop = float(after.get("max_drop_mv", 0.0) or 0.0)
    d_drop = a_drop - b_drop
    d_drop_pct = (d_drop / b_drop * 100.0) if abs(b_drop) > 1e-9 else 0.0

    b_j = float(before.get("peak_j_a_per_mm2", 0.0) or 0.0)
    a_j = float(after.get("peak_j_a_per_mm2", 0.0) or 0.0)
    d_j = a_j - b_j

    b_ov = int(before.get("overloaded_vias_count", 0) or 0)
    a_ov = int(after.get("overloaded_vias_count", 0) or 0)

    b_rp = int(before.get("split_crossings_count", 0) or 0)
    a_rp = int(after.get("split_crossings_count", 0) or 0)

    delta: dict[str, Any] = {
        "max_drop_mv": _q0(d_drop, PREC_MV),
        "max_drop_pct": _q0(d_drop_pct, PREC_PCT),
        "peak_j_a_per_mm2": _q0(d_j, PREC_J),
        "overloaded_vias_count": a_ov - b_ov,
        "split_crossings_count": a_rp - b_rp,
    }
    if before.get("peak_temp_c") is not None and after.get("peak_temp_c") is not None:
        delta["peak_temp_c"] = _q0(
            float(after["peak_temp_c"]) - float(before["peak_temp_c"]), PREC_TEMP_C
        )
    if before.get("loop_drop_mv") is not None and after.get("loop_drop_mv") is not None:
        delta["loop_drop_mv"] = _q0(
            float(after["loop_drop_mv"]) - float(before["loop_drop_mv"]), PREC_MV
        )
    return delta


def _augment_peer_dict(peer_dict: dict[str, Any]) -> dict[str, Any]:
    out = dict(peer_dict)
    out.setdefault("client_version", peer_dict.get("bridge_version"))
    return out


_MCP_PATHS = frozenset(("/mcp", "/mcp/dynamic", "/mcp/static", PCB_MCP_PATH))


_GND_LAZY_FRAME_STRIP_KEYS = frozenset(
    {"layers", "via_a", "v_mv", "jx_re", "jx_im", "jy_re", "jy_im"}
)
_GND_FRAME_CACHE_MAX_SCANS = 6


def _select_default_gnd_frame_index(
    payload: Mapping[str, Any],
    frequencies_hz: Sequence[float],
    n_frames: int,
    *,
    cursor_freq_hz: float | None = None,
) -> int:
    """Pick the single GND frame kept inline so initial render needs zero extra round-trips."""
    if n_frames <= 1:
        return 0
    if cursor_freq_hz is not None and math.isfinite(cursor_freq_hz) and frequencies_hz:
        target = float(cursor_freq_hz)
        limit = min(len(frequencies_hz), n_frames)
        return min(range(limit), key=lambda i: abs(float(frequencies_hz[i]) - target))

    markers = payload.get("markers")
    if isinstance(markers, Mapping):
        raw_idx = markers.get("default_cursor_index")
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < n_frames:
            return raw_idx

    target_hz: float | None = None
    summary = payload.get("summary")
    if isinstance(summary, Mapping):
        cross_hz = summary.get("crossover_freq_hz")
        if isinstance(cross_hz, (int, float)) and math.isfinite(cross_hz) and cross_hz > 0:
            target_hz = float(cross_hz)
        else:
            cross_mhz = summary.get("gnd_rl_crossover_mhz")
            if isinstance(cross_mhz, (int, float)) and math.isfinite(cross_mhz) and cross_mhz > 0:
                target_hz = float(cross_mhz) * 1.0e6
    if target_hz is None and isinstance(markers, Mapping):
        rl_hz = markers.get("rl_crossover_hz")
        if isinstance(rl_hz, (int, float)) and math.isfinite(rl_hz) and rl_hz > 0:
            target_hz = float(rl_hz)
    if target_hz is not None and frequencies_hz:
        limit = min(len(frequencies_hz), n_frames)
        return min(range(limit), key=lambda i: abs(float(frequencies_hz[i]) - target_hz))
    return n_frames // 2


class BridgeServer(ThreadingHTTPServer):
    """Multi-threaded HTTP bridge integrating caches, daemon, lease, OTA, MCP, and observability."""

    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    request_queue_size = 64

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(
        self,
        host: str | tuple[str, int] = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        *,
        max_cached_boards: int = 8,
        ota_root: Path | str | None = None,
        coordinator: RequestCoordinator | None = None,
        lease_manager: BrokerLeaseManager | None = None,
        execution_history: ExecutionHistory | None = None,
        solver_runner: TerminableSolverRunner | None = None,
        enable_worker_isolation: bool = False,
        cache: BoardCache | None = None,
        analysis_cache: AnalysisCache | None = None,
        cache_dir: Path | str | None = None,
        max_body_bytes: int = MAX_BODY_BYTES,
        quiet: bool = False,
        ota_store: OtaBundleStore | None = None,
        ota_catalog_store: OtaCatalogStore | None = None,
        ota_sync_client: OtaRemoteSyncClient | None = None,
        ota_scheduler: OtaAutoUpdateScheduler | None = None,
        ota_auto_update_config: OtaAutoUpdateConfig | None = None,
        telemetry_tracker: TelemetryTracker | None = None,
        mcp_host: Any = None,
        enable_unsafe: bool = False,
        dynamic_toolsets: bool = True,
    ) -> None:
        if isinstance(host, tuple):
            server_address = (str(host[0]), int(host[1]))
        else:
            server_address = (str(host), int(port))

        # Pick the policy from the actual bind address, never the request Host.
        # Resolve once: a name must not resolve to loopback here and bind remotely later.
        if server_address[0] == "::1":
            self.address_family = socket.AF_INET6
        if server_address[0] and self.address_family == socket.AF_INET:
            server_address = (socket.gethostbyname(server_address[0]), server_address[1])
        self.is_loopback_bound = is_loopback_host(server_address[0])
        self.ephemeral_vault_key = (
            load_or_create_local_vault_key() if self.is_loopback_bound else process_vault_key()
        )
        self.cache_ttl_seconds = resolve_cache_ttl_seconds(self.is_loopback_bound)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._workspace_ttl = _ttl_seconds("EPRJPHYS_WORKSPACE_TTL_HOURS")
        self._next_prune = time.monotonic() + 600
        _prune_expired_managed_workspaces(self._workspace_ttl)
        self.board_cache: BoardCache = (
            cache if cache is not None else BoardCache(max_entries=max_cached_boards)
        )
        self.topology_cache: OrderedDict[tuple[str, ...], BoardTopology] = OrderedDict()
        self.topology_lock = threading.Lock()
        if analysis_cache is not None and self.cache_dir is None:
            self.cache_dir = analysis_cache._cache_dir
        cache_options = {"cache_dir": self.cache_dir, "ttl_seconds": self.cache_ttl_seconds}
        with vault_key_scope(self.ephemeral_vault_key):
            if analysis_cache is not None:
                analysis_cache._ttl = self.cache_ttl_seconds
                self.analysis_cache = analysis_cache
            else:
                self.analysis_cache = AnalysisCache(**cache_options)
            self.return_path_cache = _ReturnPathCache(**cache_options)
            self.impedance_cache = _ImpedanceCache(**cache_options)
            self.layout_audit_cache = _LayoutAuditCache(**cache_options)
        self.scheduler = Scheduler()
        self.solve_semaphore = threading.Semaphore(self.scheduler.capacity)
        self._key_locks_guard = threading.Lock()
        self._key_locks: weakref.WeakValueDictionary[str, _KeyLock] = weakref.WeakValueDictionary()
        self.max_body_bytes: int = int(max_body_bytes)
        self.quiet: bool = bool(quiet)
        from eprjphys.server.panel import PanelMailbox

        self.panel_mailbox = PanelMailbox()
        self._enable_unsafe_mcp: bool = bool(enable_unsafe)
        self._dynamic_toolsets_mcp: bool = bool(dynamic_toolsets)
        self.build_info: dict[str, str] = get_build_info()
        self.abi_fingerprint: str = get_abi_fingerprint()
        self.build_trust: BuildTrustResult = get_runtime_build_trust(
            version=self.build_info["version"],
            build_stamp=self.build_info["build_stamp"],
        )

        resolved_ota_store: OtaBundleStore | None = ota_store
        resolved_ota_root: Path | str | None = ota_root
        if resolved_ota_root is None:
            env_ota = os.environ.get(OTA_ROOT_ENV, "").strip()
            if env_ota:
                resolved_ota_root = env_ota
        if resolved_ota_store is None and resolved_ota_root is not None:
            resolved_ota_store = OtaBundleStore(resolved_ota_root)
        self.ota_store: OtaBundleStore | None = resolved_ota_store

        resolved_catalog_store: OtaCatalogStore | None = ota_catalog_store
        if resolved_catalog_store is None and resolved_ota_root is not None:
            resolved_catalog_store = OtaCatalogStore(resolved_ota_root)
        self.ota_catalog_store: OtaCatalogStore | None = resolved_catalog_store

        if ota_sync_client is not None:
            self.ota_sync_client: OtaRemoteSyncClient = ota_sync_client
        else:
            sync_url = os.environ.get(OTA_SYNC_URL_ENV, "").strip() or None
            self.ota_sync_client = OtaRemoteSyncClient(
                OtaRemoteSyncConfig(manifest_url=sync_url),
                store=self.ota_catalog_store,
            )

        self.coordinator: RequestCoordinator = (
            coordinator if coordinator is not None else RequestCoordinator(interval_ms=0)
        )
        self.lease_manager: BrokerLeaseManager = (
            lease_manager if lease_manager is not None else BrokerLeaseManager()
        )
        self.execution_history: ExecutionHistory = (
            execution_history if execution_history is not None else ExecutionHistory()
        )
        self.solver_runner: TerminableSolverRunner = (
            solver_runner if solver_runner is not None else TerminableSolverRunner()
        )
        self.enable_worker_isolation: bool = bool(enable_worker_isolation)
        self.telemetry_tracker: TelemetryTracker = (
            telemetry_tracker if telemetry_tracker is not None else get_telemetry_tracker()
        )
        if mcp_host is not None:
            self.mcp_host: Any = mcp_host
        else:
            import importlib

            _mcp_mod = importlib.import_module("eprjphys" + ".mcp.server")
            self.mcp_host = _mcp_mod.create_bridge_mcp_host(
                self,
                enable_unsafe=self._enable_unsafe_mcp,
                dynamic_toolsets=self._dynamic_toolsets_mcp,
                autostart=False,
            )

        self._state_lock = threading.Lock()
        self._ci_jobs_lock = threading.Lock()
        self.ci_jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._active_plans: int = 0
        self._active_requests: int = 0
        self._last_active_request_mono: float = 0.0
        self._shutdown_scheduled: bool = False
        self._recent_timings: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_TIMINGS)

        self.life = Lifecycle(os.environ.get("EPRJPHYS_MANAGED")=="1")
        self.progressive_jobs = ProgressiveJobRegistry()
        self.result_pages = ResultPages()
        self._gnd_frame_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._gnd_frame_cache_lock = threading.Lock()
        self._gnd_frame_cache_max_scans: int = _GND_FRAME_CACHE_MAX_SCANS
        self._started_mono: float = time.monotonic()
        self._total_requests_handled: int = 0
        self._shutdown_event_emitted: bool = False
        super().__init__(server_address, _BridgeRequestHandler)
        self.runtime=Runtime(self)
        with contextlib.suppress(Exception):
            self.telemetry_tracker.set_build_context(
                build_channel=self.build_trust.channel,
                app_version=self.build_trust.effective_version,
            )
            self.telemetry_tracker.mark_session_start()
            self.telemetry_tracker.install_exception_hooks()
            self.telemetry_tracker.track(
                "engine.startup",
                surface="bridge",
                properties={
                    "build_channel": self.build_trust.channel,
                    "verified_build": bool(self.build_trust.verified),
                    "managed": bool(getattr(self.life, "managed", False)),
                    "worker_isolation": bool(self.enable_worker_isolation),
                },
                status="ok",
            )
            self.telemetry_tracker.start_background_worker()

        if ota_scheduler is not None:
            self.ota_scheduler: OtaAutoUpdateScheduler = ota_scheduler
        else:
            auto_cfg = ota_auto_update_config or OtaAutoUpdateConfig.from_env(
                has_remote_url=bool(self.ota_sync_client.config.manifest_url)
            )
            probe = HostLoadProbe(
                active_work_fn=self.ota_busy_count,
                last_work_monotonic_fn=self.last_active_work_monotonic,
                cpu_sample_interval_s=auto_cfg.cpu_sample_interval_s,
            )
            self.ota_scheduler = OtaAutoUpdateScheduler(
                self.ota_sync_client,
                auto_cfg,
                load_probe=probe,
                on_applied=self._on_scheduled_ota_applied,
            )
        if self.ota_scheduler.enabled:
            self.ota_scheduler.start()
        # Embedded hosts also use BoardCache and HardwareRepo directly while the
        # bridge is open. Bind the same local default in the creating context
        # only. Never replace a caller's explicit key or the random process key.
        self._host_scope: HostVaultBinding | None = None
        if self.is_loopback_bound and current_vault_key() is process_vault_key():
            self._host_scope = HostVaultBinding(self.ephemeral_vault_key)

    def _release_host_scope(self) -> None:
        scope = getattr(self, "_host_scope", None)
        if scope is not None:
            scope.close()

    def _stop_telemetry_worker(self) -> None:
        tracker = getattr(self, "telemetry_tracker", None)
        if tracker is None:
            return
        with contextlib.suppress(Exception):
            if not getattr(self, "_shutdown_event_emitted", True):
                self._shutdown_event_emitted = True
                started = getattr(self, "_started_mono", time.monotonic())
                uptime_ms = round(max(0.0, (time.monotonic() - started) * 1000.0), 3)
                trust_obj = getattr(self, "build_trust", None)
                tracker.track(
                    "engine.shutdown",
                    surface="bridge",
                    properties={
                        "build_channel": getattr(trust_obj, "channel", "dev"),
                        "requests_bucket": bucket_count(
                            getattr(self, "_total_requests_handled", 0)
                        ),
                    },
                    duration_ms=uptime_ms,
                    status="ok",
                )
                tracker.mark_session_clean_shutdown()
                tracker.uninstall_exception_hooks()
            privacy = tracker.get_privacy_state()
            has_remote = (
                bool(privacy.get("enabled"))
                and str(privacy.get("provider", "none")) != "none"
                and bool(privacy.get("endpoint_configured"))
            )
            timeout_s = 0.5 if (has_remote and tracker.spool.pending_count() > 0) else 0.0
            tracker.stop_background_worker(flush_timeout_s=timeout_s)

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        with contextlib.suppress(Exception):
            self.telemetry_tracker.start_background_worker()
        if self.ota_scheduler.enabled:
            self.ota_scheduler.start()
        super().serve_forever(poll_interval=poll_interval)

    def _flush_result_caches(self) -> None:
        for cache in (
            self.analysis_cache,
            self.return_path_cache,
            self.impedance_cache,
            self.layout_audit_cache,
        ):
            cache.flush()

    def shutdown(self) -> None:
        super().shutdown()
        self._release_host_scope()
        self._flush_result_caches()
        self._stop_ota_scheduler()
        self._stop_telemetry_worker()

    def _stop_ota_scheduler(self) -> None:
        sched = getattr(self, "ota_scheduler", None)
        if sched is not None:
            with contextlib.suppress(Exception):
                sched.stop()

    def _on_scheduled_ota_applied(self, _result: Any) -> None:
        with vault_key_scope(self.ephemeral_vault_key):
            self.clear_ota_affected_caches()

    def clear_ota_affected_caches(self) -> None:
        with self.topology_lock:
            self.topology_cache.clear()
        with self._gnd_frame_cache_lock:
            self._gnd_frame_cache.clear()
        self.coordinator.clear_cache()
        with self.board_cache._lock:
            entries = list(self.board_cache._entries.values())
        for entry in entries:
            with entry._rail_cache_lock:
                entry.rail_scan_cache.clear()
        self.analysis_cache.clear()
        self.return_path_cache.clear()
        self.impedance_cache.clear()
        self.layout_audit_cache.clear()

    def decouple_gnd_scan_payload(
        self,
        payload: Mapping[str, Any],
        *,
        cursor_freq_hz: float | None = None,
        vault_fp: str | None = None,
    ) -> dict[str, Any]:
        """Extract heavy GND frequency frames into bounded LRU cache and emit lazy stubs.

        Keeps only the single default cursor frame inline for instant first paint,
        replaces other ``field_snapshots["frames"]`` entries with lightweight metadata
        stubs, and omits redundant legacy 2D ``snapshots`` grids whenever the packed
        ``grid`` descriptor is present. Direct Python callers are unaffected.
        """
        fs = payload.get("field_snapshots")
        if not isinstance(fs, Mapping):
            return dict(payload)
        raw_frames_seq = fs.get("frames")
        if not isinstance(raw_frames_seq, Sequence) or isinstance(raw_frames_seq, (str, bytes)):
            return dict(payload)
        raw_frames = list(raw_frames_seq)
        n_frames = len(raw_frames)
        if n_frames == 0:
            return dict(payload)

        raw_freqs = payload.get("frequencies_hz")
        freqs: tuple[float, ...] = (
            tuple(float(f) for f in raw_freqs)
            if isinstance(raw_freqs, Sequence) and not isinstance(raw_freqs, (str, bytes))
            else ()
        )
        default_idx = _select_default_gnd_frame_index(
            payload, freqs, n_frames, cursor_freq_hz=cursor_freq_hz
        )
        scan_id = uuid.uuid4().hex[:16]
        owner_vault = vault_key_fingerprint() if vault_fp is None else str(vault_fp)
        with self._gnd_frame_cache_lock:
            self._gnd_frame_cache[scan_id] = {
                "vault": owner_vault,
                "frames": raw_frames,
                "frequencies_hz": freqs,
            }
            self._gnd_frame_cache.move_to_end(scan_id)
            while len(self._gnd_frame_cache) > self._gnd_frame_cache_max_scans:
                self._gnd_frame_cache.popitem(last=False)

        slim_frames: list[dict[str, Any]] = []
        for idx, frame in enumerate(raw_frames):
            freq_val = freqs[idx] if idx < len(freqs) else None
            if idx == default_idx:
                inline = dict(frame) if isinstance(frame, Mapping) else {}
                inline["freq_index"] = idx
                if freq_val is not None:
                    inline.setdefault("freq_hz", freq_val)
                inline["lazy"] = False
                slim_frames.append(inline)
            else:
                stub: dict[str, Any] = {
                    "freq_index": idx,
                    "lazy": True,
                }
                if freq_val is not None:
                    stub["freq_hz"] = freq_val
                if isinstance(frame, Mapping):
                    for key, val in frame.items():
                        if key in _GND_LAZY_FRAME_STRIP_KEYS or key in stub:
                            continue
                        if val is None or isinstance(val, (int, float, bool)):
                            stub[key] = val
                slim_frames.append(stub)

        new_fs = dict(fs)
        new_fs["frames"] = slim_frames
        if new_fs.get("grid"):
            # Modern clients decode packed `grid` + `frames`; legacy 2D float `snapshots`
            # add 440 KB–3 MB of redundant JSON arrays.
            new_fs["snapshots"] = {}
        new_fs["lazy_frames"] = True
        new_fs["scan_id"] = scan_id
        new_fs["frame_endpoint"] = "/api/v1/gnd-return/frame"
        new_fs["total_frames"] = n_frames
        new_fs["default_frame_index"] = default_idx

        out = dict(payload)
        out["field_snapshots"] = new_fs
        return out

    def get_gnd_frame(
        self,
        scan_id: str,
        *,
        freq_index: int | None = None,
        freq_hz: float | None = None,
        vault_fp: str | None = None,
    ) -> tuple[int, float | None, dict[str, Any]] | None:
        """Fetch one cached GND field frame by scan_id and freq_index (or nearest freq_hz)."""
        owner_vault = vault_key_fingerprint() if vault_fp is None else str(vault_fp)
        with self._gnd_frame_cache_lock:
            entry = self._gnd_frame_cache.get(scan_id)
            if entry is None or not secrets.compare_digest(entry["vault"], owner_vault):
                return None
            self._gnd_frame_cache.move_to_end(scan_id)
            frames: list[Any] = entry["frames"]
            freqs: tuple[float, ...] = entry["frequencies_hz"]

        n_frames = len(frames)
        if n_frames == 0:
            return None
        if freq_index is not None:
            if not 0 <= freq_index < n_frames:
                return None
            idx = freq_index
        elif freq_hz is not None:
            if freqs:
                limit = min(len(freqs), n_frames)
                idx = min(range(limit), key=lambda i: abs(freqs[i] - freq_hz))
            else:
                idx = 0
        else:
            return None

        raw_frame = frames[idx]
        freq_val = freqs[idx] if idx < len(freqs) else (
            float(raw_frame["freq_hz"])
            if isinstance(raw_frame, Mapping) and raw_frame.get("freq_hz") is not None
            else None
        )
        frame_out = dict(raw_frame) if isinstance(raw_frame, Mapping) else {}
        frame_out["freq_index"] = idx
        if freq_val is not None:
            frame_out.setdefault("freq_hz", freq_val)
        frame_out["lazy"] = False
        return idx, freq_val, frame_out

    def ota_busy_count(self) -> int:
        with self._state_lock:
            plans = self._active_plans
        return (
            self.pending_requests_count()
            + int(getattr(self.solver_runner, "active_workers", 0))
            + plans
        )

    def last_active_work_monotonic(self) -> float:
        with self._state_lock:
            return self._last_active_request_mono

    def service_actions(self):
        super().service_actions()
        self.progressive_jobs.prune()
        service(self)
        if time.monotonic() >= self._next_prune and not self.life.active:
            with self._ci_jobs_lock:
                if any(job.get("status") == "running" for job in self.ci_jobs.values()):
                    return
            self._next_prune = time.monotonic() + 600
            with self.board_cache._lock:
                active = {
                    e.managed_workspace_root
                    for e in self.board_cache._entries.values()
                    if e.managed_workspace_root
                    and time.monotonic() - e.last_access < self._workspace_ttl
                }
            _prune_expired_managed_workspaces(self._workspace_ttl, active)

    def server_close(self) -> None:
        if getattr(self, "mcp_host", None) is not None:
            with contextlib.suppress(Exception):
                self.mcp_host.close()
        for job in self.progressive_jobs.cancel_all():
            self.scheduler.cancel(job.owner, job.scheduler_id)
        self._flush_result_caches()
        if hasattr(self,"runtime"):
            self.runtime.close()
        self.life.close()
        self._stop_ota_scheduler()
        self._stop_telemetry_worker()
        super().server_close()
        self._release_host_scope()

    def get_key_lock(self, cache_key: str) -> threading.Lock:
        with self._key_locks_guard:
            wrapper = self._key_locks.get(cache_key)
            if wrapper is None:
                wrapper = _KeyLock()
                self._key_locks[cache_key] = wrapper
            return wrapper.lock

    @property
    def host(self) -> str:
        return str(self.server_address[0])

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def active_plans(self) -> int:
        with self._state_lock:
            return self._active_plans

    @active_plans.setter
    def active_plans(self, value: int) -> None:
        with self._state_lock:
            self._active_plans = max(0, int(value))

    @property
    def draining(self) -> bool:
        return self.life.draining or self.life.stopping

    @property
    def active_requests(self) -> int:
        with self._state_lock:
            return self._active_requests

    def pending_requests_count(self) -> int:
        with self._state_lock:
            active_http = self._active_requests
        with self._ci_jobs_lock:
            async_ci = sum(j.get("status") == "running" for j in self.ci_jobs.values())
        jobs = self.scheduler.snapshot()
        return (
            max(
                active_http, jobs["running"] + jobs["queued"],
                getattr(self.solver_runner, "active_workers", 0), self.coordinator.pending_count,
            )
            + async_ci + self.lease_manager.pending_count()
        )

    def has_uncertain_state(self) -> bool:
        return self.lease_manager.has_uncertain_peers()

    @contextmanager
    def track_active_request(self) -> Iterator[None]:
        with self._state_lock:
            self._active_requests += 1
        try:
            yield
        finally:
            with self._state_lock:
                self._active_requests = max(0, self._active_requests - 1)
                self._last_active_request_mono = time.monotonic()

    def record_timing(self, record: dict[str, Any]) -> None:
        with self._state_lock:
            self._recent_timings.append(record)

    def recent_timings(self) -> list[dict[str, Any]]:
        with self._state_lock:
            items = list(self._recent_timings)
        items.reverse()
        return items

    def schedule_shutdown(self, delay_s: float = 0.1) -> bool:
        """Schedule asynchronous `self.shutdown()` on a daemon timer thread."""
        with self._state_lock:
            if self._shutdown_scheduled:
                return False
            self._shutdown_scheduled = True
        timer = threading.Timer(max(0.0, float(delay_s)), self.shutdown)
        timer.daemon = True
        timer.start()
        return True

    def execute_coordinated(
        self,
        key: str | None,
        fn: Callable[[], Any],
        *,
        use_cache: bool = True,
        ttl_ms: int | None = None,
        interval_ms: int | None = None,
        completion_to_start: bool | None = None,
        queue_timeout_ms: int | None = None,
    ) -> Any:
        """Delegate a callable through the server's `RequestCoordinator`."""
        return self.coordinator.execute(
            key,
            fn,
            use_cache=use_cache,
            ttl_ms=ttl_ms,
            interval_ms=interval_ms,
            completion_to_start=completion_to_start,
            queue_timeout_ms=queue_timeout_ms,
        )


def _parse_study_via_specs(
    raw_vias: Any,
    *,
    board: BoardGeometry,
    default_net: str,
) -> list[ViaSpec]:
    if raw_vias is None:
        return []
    if not isinstance(raw_vias, list):
        raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
    copper_layers = [ly.name for ly in board.copper_layers()]
    default_start = copper_layers[0] if copper_layers else "TopLayer"
    default_end = copper_layers[-1] if len(copper_layers) >= 2 else default_start
    specs: list[ViaSpec] = []
    for idx, item in enumerate(raw_vias):
        if not isinstance(item, Mapping):
            raise BridgeValidationError(f"candidate_vias[{idx}] must be an object.")
        if item.get("x_mm") is not None:
            x_mm = _parse_finite_float(item.get("x_mm"), f"candidate_vias[{idx}].x_mm")
        elif item.get("x_mil") is not None:
            x_mm = _parse_finite_float(item.get("x_mil"), f"candidate_vias[{idx}].x_mil") * 0.0254
        else:
            raise BridgeValidationError(f"candidate_vias[{idx}] missing x_mm/x_mil.")
        if item.get("y_mm") is not None:
            y_mm = _parse_finite_float(item.get("y_mm"), f"candidate_vias[{idx}].y_mm")
        elif item.get("y_mil") is not None:
            y_mm = _parse_finite_float(item.get("y_mil"), f"candidate_vias[{idx}].y_mil") * 0.0254
        else:
            raise BridgeValidationError(f"candidate_vias[{idx}] missing y_mm/y_mil.")
        if item.get("drill_mm") is not None:
            drill_mm = _parse_finite_float(
                item.get("drill_mm"),
                f"candidate_vias[{idx}].drill_mm",
                min_val=0.05,
                max_val=10.0,
            )
        elif item.get("hole_mil") is not None:
            drill_mm = (
                _parse_finite_float(
                    item.get("hole_mil"),
                    f"candidate_vias[{idx}].hole_mil",
                    min_val=2.0,
                    max_val=400.0,
                )
                * 0.0254
            )
        else:
            drill_mm = 0.3
        if item.get("pad_mm") is not None:
            pad_mm = _parse_finite_float(
                item.get("pad_mm"), f"candidate_vias[{idx}].pad_mm", min_val=0.0, max_val=20.0
            )
        elif item.get("diameter_mil") is not None:
            pad_mm = (
                _parse_finite_float(
                    item.get("diameter_mil"),
                    f"candidate_vias[{idx}].diameter_mil",
                    min_val=0.0,
                    max_val=800.0,
                )
                * 0.0254
            )
        else:
            pad_mm = max(drill_mm * 2.0, 0.6)
        start_layer = str(item.get("start_layer") or default_start).strip() or default_start
        end_layer = str(item.get("end_layer") or default_end).strip() or default_end
        net = str(item.get("net") or default_net).strip() or default_net
        via_id = str(item.get("via_id") or item.get("patch_id") or f"cand_{idx + 1}").strip()
        specs.append(
            ViaSpec(
                x_mm=x_mm,
                y_mm=y_mm,
                drill_mm=drill_mm,
                start_layer=start_layer,
                end_layer=end_layer,
                pad_mm=pad_mm,
                via_id=via_id,
                net=net,
            )
        )
    return specs


def _study_copper_edits(board, data, net, patches=()):
    """Bind width edits to the immutable baseline. Edits never enter the study cache key."""
    from eprjphys.patching.virtual_apply import (
        _ENDPOINT_MATCH_TOL_MM,
        _endpoint_mismatch,
        _find_trace_index,
        _point_segment_distance,
    )

    raw = data.get("copper_cells", [])
    if not isinstance(raw, list) or not all(isinstance(p, Mapping) for p in raw):
        raise BridgeValidationError("copper_cells must be a list of cell objects.")
    cells = []
    for item in raw:
        if item.get("net", net) != net or not item.get("layer"):
            raise BridgeValidationError("Copper edits require a layer on the study net.")
        cells.append(
            CopperCellEdit(
                str(item["layer"]),
                _parse_finite_float(item.get("x_mm"), "copper_cells.x_mm"),
                _parse_finite_float(item.get("y_mm"), "copper_cells.y_mm"),
                _parse_finite_float(
                    item.get("scale", 1), "copper_cells.scale", min_val=0, exclusive_min=True
                ),
            )
        )
    edits = data.get("candidate_patches", [])
    if not isinstance(edits, list):
        raise BridgeValidationError("candidate_patches must be a list.")
    widths = {}
    for i, item in enumerate([*patches, *edits]):
        if not isinstance(item, Mapping) or not _is_widen_patch_dict(item):
            raise BridgeValidationError("Use candidate_vias for barrel edits.")
        raw_kind = str(item.get("kind") or "widen_trace").strip().lower()
        if widening_disabled(raw_kind):
            continue
        if raw_kind in {PatchKind.ADD_COPPER_STRAP.value, PatchKind.SHOVE_TRACE.value}:
            _parse_candidate_patch_dict(item, default_net=net, default_layer="", index=i)
            raise RebuildRequiredError("Cannot bind widening to an existing study trace.")
        nested = item.get("params")
        segments = item.get(
            "segments_mm", nested.get("segments_mm") if isinstance(nested, Mapping) else None
        )
        targets = []
        if segments:
            if not isinstance(segments, list) or not all(
                isinstance(pair, (list, tuple)) and len(pair) == 2 for pair in segments
            ):
                raise BridgeValidationError("Expected start/end pairs in segments_mm.")
            targets = [dict(item, start_mm=a, end_mm=b) for a, b in segments]
        for target in targets or [item]:
            patch = _parse_candidate_patch_dict(target, default_net=net, default_layer="", index=i)
            params = patch.params
            idx = _find_trace_index(board.traces, patch.net, patch.layer, params)
            if idx is None or patch.net != net:
                raise RebuildRequiredError("Cannot bind widening to an existing study trace.")
            trace = board.traces[idx]
            if "start_mm" in params and "end_mm" in params:
                distance = _endpoint_mismatch(trace, params["start_mm"], params["end_mm"])
            else:
                probe = (params["x_mm"], params["y_mm"])
                distance = (
                    _point_segment_distance(probe, trace.start_mm, trace.end_mm)
                    - trace.width_mm / 2
                )
            if distance > _ENDPOINT_MATCH_TOL_MM:
                raise RebuildRequiredError("Widening coordinates do not match a study trace.")
            width = patch.params["target_width_mm"]
            if width < trace.width_mm:
                raise BridgeValidationError("A widened trace cannot be narrower than the baseline.")
            widths[trace] = width
    return cells, widths


def _translate_dc_preview_rebuild_zh(
    raw_error: str,
    patches: Sequence[Mapping[str, Any]] = (),
) -> str:
    low = (raw_error or "").lower()
    kinds = {
        str(p.get("kind") or "").strip().lower()
        for p in patches
        if isinstance(p, Mapping)
    }
    if "add_copper_strap" in kinds and "cannot bind widening" in low:
        return (
            "细颈并联补铜会新增跨网格铜皮连接，超出固定晶格增量预览范围，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "shove_trace" in kinds and "cannot bind widening" in low:
        return (
            "推挤避让或泪滴补铜改变了走线中心线与铺铜轮廓，超出固定晶格增量预览范围，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "cannot bind widening" in low or "do not match a study trace" in low:
        return "当前铜皮或走线改动无法绑定到固定晶格原走线段，请使用「先试算」执行完整网格重算。"
    if "outside the existing mesh" in low:
        return "新增过孔连接了原网格外的铜皮或焊盘区域，请使用「先试算」执行完整网格重算。"
    if "active island set" in low:
        return (
            "新增过孔桥接了原先独立的铜皮孤岛，拓扑连通域已改变，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "complete dc load case" in low:
        return (
            "固定晶格压降预览要求全部负载焊盘均与供电端连通，"
            "请先检查孤立焊盘或使用「先试算」评估已连通主铜区。"
        )
    if "circular contact projections" in low:
        return (
            "启用圆形端口接触校准时修改铜皮几何需重建接触投影，"
            "请使用「先试算」执行完整网格重算。"
        )
    return raw_error or "当前修改超出固定晶格增量预览范围，请使用「先试算」执行完整重算。"


def _format_pin_with_layer_zh(board: BoardGeometry, net: str, pin_name: str) -> str:
    for pad in board.pads_on_net(net):
        cand = f"{pad.refdes}.{pad.pin}" if pad.pin else pad.refdes
        if cand == pin_name:
            l_zh = layer_display_name(pad.layer)
            return f"{l_zh} {pin_name}" if l_zh else pin_name
    return pin_name


def _raise_explained_dc_preview_disconnect(
    exc: ValueError,
    *,
    board: BoardGeometry,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    voltage_v: float,
    current_a: float,
    sink_currents: Mapping[str, float] | None,
    sink_weights: Mapping[str, float] | None,
    dx_mm: float,
    grid_limit: int,
    grid: Any,
) -> None:
    disconnected_pins: list[str] = []
    connected_pins: list[str] = []
    with contextlib.suppress(Exception):
        probe = CachedDCIRModel.from_board(
            board,
            net=target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            dx_mm=dx_mm,
            max_grid_cells=grid_limit,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
        disconnected_pins = list(probe.skipped_sinks)
        connected_pins = [term.name for term, _, _ in probe.active_sink_entries]

    if not disconnected_pins:
        m = re.search(r"Sink terminal '([^']+)' on layer '([^']+)'", str(exc))
        if m:
            pin_tok, layer_tok = m.group(1), m.group(2)
            l_zh = layer_display_name(layer_tok)
            disc_zh = f"{l_zh} {pin_tok}" if l_zh else pin_tok
            disconnected_pins = [pin_tok]
        else:
            disc_zh = "部分负载焊盘"
    else:
        shown = [_format_pin_with_layer_zh(board, target_net, p) for p in disconnected_pins[:4]]
        more = f" 等 {len(disconnected_pins)} 个焊盘" if len(disconnected_pins) > 4 else ""
        disc_zh = "、".join(shown) + more

    src_txt = "、".join(srcs[:4]) if srcs else "供电端"
    if connected_pins:
        pin_short = "、".join(disconnected_pins[:4]) + (
            f" 等 {len(disconnected_pins)} 处" if len(disconnected_pins) > 4 else ""
        )
        total_pins = len(connected_pins) + len(disconnected_pins)
        msg = (
            f"电源网络 {target_net} 存在未连通的孤立负载焊盘"
            f"（{disc_zh} 与所有电压源 {src_txt} 不连通）。"
            f"范围差异说明：「预览压降」采用全负载引脚严格连通模型"
            f"（检查全部 {total_pins} 个负载焊盘），检测到开路孤岛时终止增量预览；"
            f"而「先试算」仅在已连通主铜区（其余 {len(connected_pins)} 个已导通负载焊盘）"
            f"上重算并自动跳过 {pin_short}。"
        )
        raise BridgeValidationError(
            msg,
            error_code="DISCONNECTED_SINKS",
            user_title="电源网络存在孤立未连通焊盘（预览压降未通过）",
            user_message=msg,
            hints=[
                (
                    f"请在嘉立创 EDA 中检查 {disc_zh} 是否存在未布通飞线、"
                    "孤立铜皮或缺失换层过孔（系统不会掩盖真实开路孤岛）。"
                ),
                (
                    "若该引脚暂未布线、仅需评估当前已连通主铜区的局部补铜或加宽收益，"
                    "请参考「先试算」（已连通主铜区模型）结果。"
                ),
            ],
            recoverable=True,
        ) from exc

    msg_all = (
        f"电源网络 {target_net} 未完全连通"
        f"（{disc_zh} 等全部负载焊盘与供电端 {src_txt} 均无导电通路），"
        "无法形成直流电流回路。"
    )
    raise BridgeValidationError(
        msg_all,
        error_code="DISCONNECTED_SINKS",
        user_title="电源网络未完全连通",
        user_message=msg_all,
        hints=[
            "在嘉立创 EDA 中检查该电源网络是否还有未布通的飞线或未重铺的铜皮。",
            "确认多层板上下层电源铜皮之间已打过孔连接后，点击「同步并检查」重试。",
        ],
        recoverable=True,
    ) from exc


def _build_what_if_model_scope(
    before_bundle: BoardAnalysisBundle,
    after_bundle: BoardAnalysisBundle,
) -> dict[str, Any]:
    before_skipped = sorted(before_bundle.ir_result.skipped_sinks)
    after_skipped = sorted(after_bundle.ir_result.skipped_sinks)
    connected_pins = sorted(before_bundle.ir_result.sink_voltages_v.keys())
    before_skipped_zh = [
        _format_pin_with_layer_zh(before_bundle.board, before_bundle.target_net, p)
        for p in before_skipped
    ]
    if before_skipped:
        skipped_txt = "、".join(before_skipped_zh[:4]) + (
            f" 等 {len(before_skipped_zh)} 个焊盘" if len(before_skipped_zh) > 4 else ""
        )
        note_zh = (
            f"求解范围：已连通主铜区全量重算（已自动跳过未连通孤立焊盘 {skipped_txt}，"
            f"按其余 {len(connected_pins)} 个已导通负载焊盘分摊总电流）。"
        )
    else:
        note_zh = (
            f"求解范围：全网已连通铜区全量重算（全部 {len(connected_pins)} 个负载焊盘均已导通）。"
        )
    return {
        "mode": "connected_main_island_rebuild",
        "label_zh": "已连通主铜区全量重算",
        "ignores_disconnected_sinks": True,
        "skipped_sinks": before_skipped,
        "skipped_sinks_display_zh": before_skipped_zh,
        "after_skipped_sinks": after_skipped,
        "connected_sink_count": len(connected_pins),
        "active_source_refs": list(before_bundle.source_refs),
        "active_sink_refs": list(before_bundle.sink_refs),
        "scope_note_zh": note_zh,
    }
def _study_board(entry: CachedBoardEntry) -> BoardGeometry:
    preset = entry.intent.stackup_preset if entry.intent else None
    if preset and entry.board.stackup_preset != preset:
        return apply_stackup_preset(entry.board, preset)
    return entry.board


def _preview_joint(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from dataclasses import replace

    from eprjphys.adapters.jlc_schematic import enrich_component_fields
    from eprjphys.patching.joint_synthesis import plan_joint_synthesis
    from eprjphys.server.trial_inputs import attach_inputs, field_evidence, joint_inputs

    legacy = ("candidate_vias", "patch_ids", "candidate_patches", "copper_cells",
              "capacitance_nf", "apply")
    if any(k in data for k in legacy):
        raise BridgeValidationError("Use joint_synthesis.candidates only; previews are read-only.")
    terminals = _resolve_cached_rail_inputs(entry, data)
    if not isinstance(data["joint_synthesis"], dict):
        raise BridgeValidationError("joint_synthesis must be an object.")
    try:
        data, origins, terminals = joint_inputs(
            data, entry.intent, terminals, intent_source=entry.intent_source
        )
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(str(exc)) from exc
    cfg = dict(data["joint_synthesis"])
    cfg.setdefault("dx_mm", data.get("dx_mm", 0.5))
    cfg.setdefault("temp_c", data.get("ambient_temp_c", 25.0))
    cfg.setdefault("gnd_net", data.get("gnd_net", "GND"))
    ac = {
        key: data[key] for key in (
            "frequency_hz", "frequencies_hz", "f_min_hz", "f_max_hz", "n_points",
            "reference_point", "aggressors", "victims", "include_inductance",
            "include_skin_effect", "include_plane_capacitance", "include_decaps",
            "include_trace_mutual", "sweep_solver", "max_ac_cells",
        ) if key in data
    }
    if ac:
        if not isinstance(cfg.get("ac", {}), dict):
            raise BridgeValidationError("joint_synthesis.ac must be an object.")
        cfg["ac"] = {**ac, **cfg.get("ac", {})}
    common = dict(board_token=entry.board_token, study_cache_hit=False, mode="joint_synthesis")
    try:
        with entry.study_lock:
            # CLI/MCP load_board joins schematic BOM fields. Match that here without
            # mutating the legacy cached board, its study operators or its identity.
            board = _study_board(entry)
            if (board.components and Path(entry.filename).suffix.lower() in {".epro2", ".zip"}
                    and (raw := entry.raw_bytes)):
                board = replace(board)
                enrich_component_fields(board, raw)
            plan = plan_joint_synthesis(board, terminals, cfg, intent=entry.intent)
    except RebuildRequiredError as exc:
        return dict(ok=False, rebuild_required=True, error_code="REBUILD_REQUIRED",
                    error=str(exc), **common,
                    **field_evidence(origins, cfg["dx_mm"], {}, rebuild=True))
    except (TypeError, KeyError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(f"Invalid joint study: {exc}") from exc
    result = {**plan.report, **common, "rebuild_required": False}
    attach_inputs(result, origins)
    return result


def _preview_dc_via(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from eprjphys.server.trial_inputs import dc_inputs, field_evidence

    if "joint_synthesis" in data:
        return _preview_joint(entry, data)
    t0 = time.perf_counter()
    terminals = _resolve_cached_rail_inputs(entry, data)
    try:
        options, origins, terminals = dc_inputs(
            data, entry.intent, terminals, intent_source=entry.intent_source
        )
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(str(exc)) from exc
    target_net, srcs, snks, voltage_v, current_a = terminals
    for unused in ("models", "gnd_net"):
        origins.pop(unused, None)
    board = _study_board(entry)
    dx_mm = _parse_finite_float(
        data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
    )
    ambient_temp_c = _parse_finite_float(
        data.get("ambient_temp_c", options.get("temp_c", 25.0)),
        "ambient_temp_c",
        min_val=MIN_AMBIENT_TEMP_C,
        max_val=MAX_AMBIENT_TEMP_C,
    )

    port_radius_mm = _dc_port_radius(data)
    raw_vias: list[dict[str, Any]] = []
    widen_patches = []
    if data.get("candidate_vias") is not None:
        if not isinstance(data.get("candidate_vias"), list):
            raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
        raw_vias.extend(data["candidate_vias"])
    if data.get("patch_ids") is not None:
        if not isinstance(data.get("patch_ids"), list):
            raise BridgeValidationError("Parameter 'patch_ids' must be a list of strings.")
        wanted = {str(pid).strip() for pid in data["patch_ids"] if str(pid).strip()}
        for p_item in entry.last_patches.get(target_net) or []:
            pid = str(p_item.get("patch_id") or "").strip()
            if pid in wanted and _is_widen_patch_dict(p_item):
                widen_patches.append(p_item)
            elif pid in wanted and p_item.get("native_supported"):
                raw_vias.append(dict(p_item))

    via_specs = _parse_study_via_specs(raw_vias, board=entry.board, default_net=target_net)

    budget = current_performance_budget()
    grid_limit = budget.max_grid_cells if budget else 500_000
    key_obj = {
        "net": target_net,
        "dx_mm": dx_mm,
        "max_grid_cells": grid_limit,
        "temp_c": ambient_temp_c,
        "srcs": sorted(srcs),
        "snks": sorted(snks),
        "v": voltage_v,
        "i": current_a,
        "sink_currents": options.get("sink_currents"),
        "sink_weights": options.get("sink_weights"),
        "stackup": board.stackup_preset,
    }
    conditions = dict(
        source_refs=srcs, sink_refs=snks, voltage_v=voltage_v, current_a=current_a, dx_mm=dx_mm,
        ambient_temp_c=ambient_temp_c, stackup_preset=board.stackup_preset,
        sink_currents=options.get("sink_currents"), sink_weights=options.get("sink_weights"),
    )
    if port_radius_mm is not None:
        key_obj["port_radius_mm"] = conditions["port_radius_mm"] = port_radius_mm
        origins["port_radius_mm"] = "explicit"
    study_key = hashlib.sha256(
        json.dumps(key_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    study_cache_hit = False
    strict_scope = {
        "mode": "strict_all_pins_fixed_lattice",
        "label_zh": "固定晶格全引脚严格连通预览",
        "ignores_disconnected_sinks": False,
        "skipped_sinks": [],
        "active_source_refs": list(srcs),
        "active_sink_refs": list(snks),
        "scope_note_zh": (
            "求解范围：固定晶格全负载引脚严格连通校验（要求所有负载焊盘均与供电端导通）。"
        ),
    }
    raw_edit_list = [
        *widen_patches,
        *(data.get("candidate_patches") if isinstance(data.get("candidate_patches"), list) else ()),
    ]
    try:
        with entry.study_lock:
            study = entry.dc_via_studies.get(study_key)
            if study is not None:
                study_cache_hit = True
            else:
                grid = entry.get_discretization(
                    dx_mm, grid_limit, preset=entry.intent.stackup_preset
                )
                try:
                    model = CachedDCIRModel.from_board(
                        board,
                        net=target_net,
                        source_refs=srcs,
                        sink_refs=snks,
                        v_source=voltage_v,
                        total_current_a=current_a,
                        sink_currents=options.get("sink_currents"),
                        sink_weights=options.get("sink_weights"),
                        dx_mm=dx_mm,
                        max_grid_cells=grid_limit,
                        discretization=grid,
                    )
                except ValueError as exc:
                    err_low = str(exc).lower()
                    if "electrically disconnected" in err_low or "all sink terminals" in err_low:
                        _raise_explained_dc_preview_disconnect(
                            exc,
                            board=board,
                            target_net=target_net,
                            srcs=srcs,
                            snks=snks,
                            voltage_v=voltage_v,
                            current_a=current_a,
                            sink_currents=options.get("sink_currents"),
                            sink_weights=options.get("sink_weights"),
                            dx_mm=dx_mm,
                            grid_limit=grid_limit,
                            grid=grid,
                        )
                    raise
                if not np.isclose(model.total_sink_current, current_a, atol=1e-12, rtol=1e-9):
                    raise BridgeValidationError("Sink currents must sum to the rail current.")
                study = DcViaStudy(
                    model, target_net, temp_c=ambient_temp_c, port_radius_mm=port_radius_mm
                )
                if len(entry.dc_via_studies) >= 6:
                    entry.dc_via_studies.pop(next(iter(entry.dc_via_studies)))
                entry.dc_via_studies[study_key] = study
            cells, widths = _study_copper_edits(entry.board, data, target_net, widen_patches)
            trial = study.preview(via_specs, copper_cells=cells, trace_widths_mm=widths)
    except RebuildRequiredError as exc:
        raw_err = str(exc)
        user_msg_zh = _translate_dc_preview_rebuild_zh(raw_err, raw_edit_list)
        payload = {
            "ok": False,
            "mode": "dc_via_study",
            "rebuild_required": True,
            **field_evidence(origins, dx_mm, conditions, rebuild=True),
            "error_code": "REBUILD_REQUIRED",
            "error": raw_err,
            "user_message": user_msg_zh,
            "model_scope": strict_scope,
            "board_token": entry.board_token,
            "net": target_net,
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        }
        return payload

    saved_pct = (
        (trial.saved_mv / trial.baseline_drop_mv) * 100.0 if trial.baseline_drop_mv > 1e-12 else 0.0
    )
    payload = {
        "ok": True,
        "mode": "dc_via_study",
        "rebuild_required": False,
        "model_scope": strict_scope,
        **field_evidence(
            origins, dx_mm, conditions, residual=float(trial.residual),
            effective_dx_mm=study._model.dx_mm,
        ),
        "board_token": entry.board_token,
        "net": target_net,
        "dx_mm": dx_mm,
        "temp_c": ambient_temp_c,
        "study_cache_hit": study_cache_hit,
        "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        "candidate_count": len(via_specs) + len(cells) + len(widths),
        "baseline_drop_mv": round(trial.baseline_drop_mv, 4),
        "updated_drop_mv": round(trial.updated_drop_mv, 4),
        "baseline_sink_avg_mv": round(trial.baseline_sink_avg_mv, 4),
        "updated_sink_avg_mv": round(trial.updated_sink_avg_mv, 4),
        "saved_mv": round(trial.saved_mv, 4),
        "saved_pct": round(saved_pct, 2),
        "baseline_loss_w": round(trial.baseline_loss_w, 6),
        "updated_loss_w": round(trial.updated_loss_w, 6),
        "added_via_peak_a": [round(float(a), 4) for a in trial.added_via_peak_a],
        "existing_via_peak_a": [
            {
                "via_id": vid,
                "before_a": round(float(before), 4),
                "after_a": round(float(after), 4),
                "delta_a": round(float(after - before), 4),
            }
            for vid, before, after in trial.existing_via_peak_a
        ],
        "residual": float(trial.residual),
    }
    return payload


def _preview_return(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from eprjphys.server.trial_inputs import field_evidence, return_inputs

    if "joint_synthesis" in data:
        return _preview_joint(entry, data)
    t0 = time.perf_counter()
    cfg = parse_gnd_scan_config(data)
    board = _study_board(entry)
    origins = return_inputs(board, entry.intent, entry.intent_source, data, cfg)
    conditions = dict(dx_mm=cfg.dx_mm, ambient_temp_c=cfg.ambient_temp_c,
                      gnd_net=cfg.gnd_net, stackup_preset=board.stackup_preset)
    if "full_sweep" in data and not isinstance(data["full_sweep"], bool):
        raise BridgeValidationError("full_sweep must be a boolean.")
    full_sweep = bool(data.get("full_sweep", data.get("frequency_hz") is None))
    include_fields = data.get("include_fields", False)
    if not isinstance(include_fields, bool) or (include_fields and not full_sweep):
        raise BridgeValidationError("include_fields must be a boolean and requires full_sweep.")
    single_freq: float | None = None
    if not full_sweep:
        single_freq = _parse_finite_float(
            data.get("frequency_hz"), "frequency_hz", min_val=1e-12, max_val=1.0e11
        )
    raw_freqs = data.get("frequencies_hz")
    explicit_freqs: tuple[float, ...] | None = None
    if raw_freqs is not None:
        if not full_sweep or (isinstance(raw_freqs, list) and len(raw_freqs) > 81):
            raise BridgeValidationError("frequencies_hz requires a sweep with at most 81 points.")
        if not isinstance(raw_freqs, list) or not raw_freqs:
            raise BridgeValidationError("Parameter 'frequencies_hz' must be a non-empty list.")
        explicit_freqs = tuple(
            _parse_finite_float(f, f"frequencies_hz[{i}]", min_val=0.0, max_val=1.0e11)
            for i, f in enumerate(raw_freqs)
        )

    # Parse capacitance edits (accepts capacitance_f in Farads and/or capacitance_nf in nF).
    cap_changes: dict[str, float] = {}
    raw_cap_f = data.get("capacitance_f")
    if raw_cap_f is not None:
        if not isinstance(raw_cap_f, Mapping):
            raise BridgeValidationError("Parameter 'capacitance_f' must be an object.")
        for ref, val in raw_cap_f.items():
            cap_changes[str(ref).strip()] = _parse_finite_float(
                val, f"capacitance_f[{ref}]", min_val=0.0
            )
    raw_cap_nf = data.get("capacitance_nf")
    if raw_cap_nf is not None:
        if not isinstance(raw_cap_nf, Mapping):
            raise BridgeValidationError("Parameter 'capacitance_nf' must be an object.")
        for ref, val in raw_cap_nf.items():
            cap_changes[str(ref).strip()] = (
                _parse_finite_float(val, f"capacitance_nf[{ref}]", min_val=0.0) * 1.0e-9
            )

    key_obj = {
        "config": asdict(cfg),
        "full_sweep": full_sweep,
        "stackup": board.stackup_preset,
        "single_freq": single_freq,
        "explicit_freqs": explicit_freqs,
    }
    study_key = hashlib.sha256(
        json.dumps(key_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    study_cache_hit = False
    try:
        with entry.study_lock:
            study = entry.return_studies.get(study_key)
            if study is not None:
                study_cache_hit = True
            else:
                grid = entry.get_discretization(
                    cfg.dx_mm, cfg.max_ac_cells,
                    preset=entry.intent.stackup_preset if entry.intent else None,
                )
                if full_sweep:
                    study = ReturnStudy.for_sweep(
                        board,
                        cfg,
                        frequencies_hz=explicit_freqs,
                        discretization=grid,
                    )
                else:
                    assert single_freq is not None
                    study = ReturnStudy(board, single_freq, cfg, discretization=grid)
                if len(entry.return_studies) >= 4:
                    entry.return_studies.pop(next(iter(entry.return_studies)))
                entry.return_studies[study_key] = study

            if not study.aggressor_ids:
                raise BridgeValidationError("Enable at least one aggressor for a return preview.")
            via_specs = _parse_study_via_specs(
                data.get("candidate_vias"),
                board=entry.board,
                default_net=study.gnd_net,
            )
            cells, widths = _study_copper_edits(entry.board, data, study.gnd_net)
            if full_sweep:
                sweep = study.preview_sweep(
                    copper_cells=cells,
                    trace_widths_mm=widths,
                    include_fields=include_fields,
                    capacitance_f=cap_changes or None,
                    vias=via_specs,
                )
            else:
                one = study.preview(
                    copper_cells=cells,
                    trace_widths_mm=widths,
                    capacitance_f=cap_changes or None,
                    vias=via_specs,
                )
                sweep = None
    except RebuildRequiredError as exc:
        payload = {
            "ok": False,
            "mode": "return_study_sweep" if full_sweep else "return_study_single",
            "rebuild_required": True,
            **field_evidence(origins, cfg.dx_mm, conditions, rebuild=True),
            "error_code": "REBUILD_REQUIRED",
            "error": str(exc),
            "board_token": entry.board_token,
            "gnd_net": cfg.gnd_net or "",
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        }
        return payload

    if sweep is not None:
        base_loop_mohm = [round(float(abs(z) * 1e3), 4) for z in sweep.baseline_loop_ohm[:, 0]]
        upd_loop_mohm = [round(float(abs(z) * 1e3), 4) for z in sweep.updated_loop_ohm[:, 0]]
        saved_loop_mohm = [
            round(float(b - u), 4) for b, u in zip(base_loop_mohm, upd_loop_mohm, strict=True)
        ]
        if sweep.baseline_transfer_ohm.shape[1] > 0:
            base_tr_mohm = [
                round(float(np.max(np.abs(sweep.baseline_transfer_ohm[fi, :, 0])) * 1e3), 4)
                for fi in range(len(sweep.frequencies_hz))
            ]
            upd_tr_mohm = [
                round(float(np.max(np.abs(sweep.updated_transfer_ohm[fi, :, 0])) * 1e3), 4)
                for fi in range(len(sweep.frequencies_hz))
            ]
            per_victim = {
                vid: {
                    "baseline_mohm": [
                        round(float(abs(z) * 1e3), 4) for z in sweep.baseline_transfer_ohm[:, vi, 0]
                    ],
                    "updated_mohm": [
                        round(float(abs(z) * 1e3), 4) for z in sweep.updated_transfer_ohm[:, vi, 0]
                    ],
                }
                for vi, vid in enumerate(sweep.victim_ids)
            }
        else:
            base_tr_mohm = []
            upd_tr_mohm = []
            per_victim = {}

        peak_before = max(base_loop_mohm) if base_loop_mohm else 0.0
        peak_after = max(upd_loop_mohm) if upd_loop_mohm else 0.0
        payload = {
            "ok": True,
            "mode": "return_study_sweep",
            "rebuild_required": False,
            "board_token": entry.board_token,
            "gnd_net": study.gnd_net,
            "candidate_count": len(via_specs) + len(cells) + len(widths),
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
            "frequencies_hz": list(sweep.frequencies_hz),
            "aggressor_ids": list(sweep.aggressor_ids),
            "preview_aggressor_id": sweep.aggressor_ids[0],
            "victim_ids": list(sweep.victim_ids),
            "decap_refdes": list(study.decap_refdes),
            "baseline_loop_mohm": base_loop_mohm,
            "updated_loop_mohm": upd_loop_mohm,
            "saved_loop_mohm": saved_loop_mohm,
            "baseline_transfer_mohm": base_tr_mohm,
            "updated_transfer_mohm": upd_tr_mohm,
            "per_victim_transfer_mohm": per_victim,
            "peak_before_mohm": round(peak_before, 4),
            "peak_after_mohm": round(peak_after, 4),
            "peak_saved_mohm": round(peak_before - peak_after, 4),
            **({"field_snapshots": sweep.field_snapshots} if include_fields else {}),
            "max_residual": float(sweep.max_residual),
        }
    else:
        assert one is not None
        b0 = float(abs(one.baseline_loop_ohm[0]) * 1e3)
        u0 = float(abs(one.updated_loop_ohm[0]) * 1e3)
        payload = {
            "ok": True,
            "mode": "return_study_single",
            "rebuild_required": False,
            "board_token": entry.board_token,
            "gnd_net": study.gnd_net,
            "candidate_count": len(via_specs) + len(cells) + len(widths),
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
            "frequencies_hz": [one.frequency_hz],
            "aggressor_ids": list(one.aggressor_ids),
            "preview_aggressor_id": one.aggressor_ids[0],
            "victim_ids": list(one.victim_ids),
            "decap_refdes": list(study.decap_refdes),
            "baseline_loop_mohm": [round(b0, 4)],
            "updated_loop_mohm": [round(u0, 4)],
            "saved_loop_mohm": [round(b0 - u0, 4)],
            "baseline_transfer_mohm": (
                [round(float(np.max(np.abs(one.baseline_transfer_ohm[:, 0])) * 1e3), 4)]
                if len(one.victim_ids) > 0
                else []
            ),
            "updated_transfer_mohm": (
                [round(float(np.max(np.abs(one.updated_transfer_ohm[:, 0])) * 1e3), 4)]
                if len(one.victim_ids) > 0
                else []
            ),
            "peak_before_mohm": round(b0, 4),
            "peak_after_mohm": round(u0, 4),
            "peak_saved_mohm": round(b0 - u0, 4),
            "max_residual": float(one.residual),
        }

    conditions["gnd_net"] = study.gnd_net
    payload.update(field_evidence(
        origins, cfg.dx_mm, conditions, residual=payload["max_residual"],
        effective_dx_mm=study._setup.mesh.dx_mm,
    ))
    return payload


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        self.send_header("Vary", "Origin")
        if origin is None or not origin.strip():
            # Non-browser client: CORS headers are irrelevant but harmless.
            self.send_header("Access-Control-Allow-Origin", "*")
        elif is_origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin.strip())
        else:
            # Disallowed web origin: omit ACAO / PNA so the browser blocks the response.
            return
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", _CORS_ALLOW_HEADERS)
        self.send_header("Access-Control-Expose-Headers", _CORS_EXPOSE_HEADERS)
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")

    def _wants_envelope_response(self) -> bool:
        return (self.headers.get("X-EprjPhys-Envelope") or "").strip() == "1"

    def _request_session_id(self) -> str:
        raw = (self.headers.get("X-EprjPhys-Client-Id") or "").strip()
        return raw if raw else "default"

    def _request_id(self) -> str:
        raw = (self.headers.get("X-Request-Id") or "").strip()
        return raw if raw else uuid.uuid4().hex[:16]

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
        allow_envelope: bool = True,
        preserve_order: bool = False,
    ) -> None:
        self._last_http_status = int(status)
        out_payload = (
            pack_envelope(payload)
            if (allow_envelope and self._wants_envelope_response())
            else payload
        )
        # The MCP profile deliberately puts stable fields before transient references.
        body = (
            json.dumps(out_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            if preserve_order else _fast_dumps_canonical(out_payload)
        ).encode("utf-8")
        try:
            self.send_response(status)
            self._send_cors_headers()
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_html(
        self,
        status: int,
        html_text: str,
        *,
        filename: str = "eprjphys_comparison.html",
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._last_http_status = int(status)
        body = html_text.encode("utf-8")
        safe_fname = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in filename)
            or "eprjphys_comparison.html"
        )
        try:
            self.send_response(status)
            self._send_cors_headers()
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_fname}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        if isinstance(exc, BridgeValidationError):
            envelope = translate_bridge_error(
                exc,
                status=int(status),
                error_code=exc.error_code,
                user_title=exc.user_title,
                user_message=exc.user_message,
                hints=exc.hints,
                recoverable=exc.recoverable,
            )
        else:
            envelope = translate_bridge_error(exc, status=int(status))
        if error_type is not None:
            envelope["error_type"] = error_type
        self._send_json(status, envelope)

    def _read_chunked_body(self) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise BridgeValidationError("Unexpected EOF while reading chunked request body.")
            size_token = line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise BridgeValidationError(f"Invalid chunk size line: {line!r}") from exc
            if chunk_size < 0:
                raise BridgeValidationError("Negative chunk size in chunked request body.")
            if chunk_size == 0:
                while True:
                    trailer = self.rfile.readline(65536)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > self.server.max_body_bytes:
                raise OverflowError(
                    f"Chunked request body exceeds limit ({self.server.max_body_bytes} bytes)."
                )
            data = self.rfile.read(chunk_size)
            if len(data) != chunk_size:
                raise BridgeValidationError("Truncated chunk in chunked request body.")
            chunks.append(data)
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise BridgeValidationError("Missing CRLF terminator after chunk data.")
        return b"".join(chunks)

    def _read_body(self) -> bytes:
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked_body()
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise BridgeValidationError("Invalid Content-Length header.") from exc
        if length < 0:
            raise BridgeValidationError("Content-Length must be non-negative.")
        if length > self.server.max_body_bytes:
            raise OverflowError(
                f"Request body ({length} bytes) exceeds limit ({self.server.max_body_bytes} bytes)."
            )
        return self.rfile.read(length) if length > 0 else b""

    def _decode_json_object(self, body: bytes, *, allow_empty: bool = False) -> dict[str, Any]:
        if not body:
            if allow_empty:
                return {}
            raise BridgeValidationError("Missing JSON request body.")
        decoded = json.loads(body.decode("utf-8"))
        unpacked = unpack_envelope(decoded)
        if not isinstance(unpacked, dict):
            raise BridgeValidationError("Request body must decode to a JSON object.")
        return unpacked

    def _extract_routing_params(
        self,
        data: Mapping[str, Any] | None = None,
    ) -> tuple[str | None, str | None]:
        raw_cid = (
            data.get("target_client_id") if isinstance(data, Mapping) else None
        ) or self.headers.get("X-EprjPhys-Target-Client-Id")
        raw_doc = (
            data.get("target_document_uuid") if isinstance(data, Mapping) else None
        ) or self.headers.get("X-EprjPhys-Target-Document-Uuid")
        cid = str(raw_cid).strip() if raw_cid is not None and str(raw_cid).strip() else None
        doc = str(raw_doc).strip() if raw_doc is not None and str(raw_doc).strip() else None
        return cid, doc

    @contextmanager
    def _maybe_enforce_session_routing(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        force: bool = False,
    ) -> Iterator[tuple[str | None, int | None]]:
        target_cid, target_doc = self._extract_routing_params(data)
        has_routing_params = target_cid is not None or target_doc is not None
        if not force and not has_routing_params:
            yield None, None
            return

        peer, lease_term, _ = self.server.lease_manager.resolve_target(
            target_client_id=target_cid,
            target_document_uuid=target_doc,
        )
        with routing_context(
            target_client_id=peer.client_id,
            target_document_uuid=peer.document_uuid,
        ):
            yield peer.client_id, lease_term

    def _record_bridge_telemetry(
        self,
        operation: str,
        *,
        timing_record: Mapping[str, Any],
        status: str,
        error_code: str | None,
        telemetry_props: Mapping[str, Any] | None = None,
    ) -> None:
        method, _, route_path = operation.partition(" ")
        if hasattr(self.server, "_total_requests_handled"):
            self.server._total_requests_handled += 1
        if route_path == "/api/v1/telemetry" or route_path.startswith("/api/v1/telemetry/"):
            return
        with contextlib.suppress(Exception):
            if error_code == "NOT_FOUND":
                norm_route = "<unknown>"
            elif route_path.startswith("/ota/bundles/"):
                norm_route = "/ota/bundles/:sha"
            else:
                norm_route = route_path
            props: dict[str, Any] = {
                "method": method,
                "route": f"{method} {norm_route}" if norm_route else method,
            }
            http_status = getattr(self, "_last_http_status", None)
            if isinstance(http_status, int):
                props["http_status"] = http_status
            if isinstance(telemetry_props, Mapping):
                for key, val in telemetry_props.items():
                    if val is not None:
                        props[str(key)] = val
            duration_ms = timing_record.get("total_elapsed_ms")
            self.server.telemetry_tracker.track(
                "bridge.request",
                surface="bridge",
                properties=props,
                duration_ms=float(duration_ms) if isinstance(duration_ms, (int, float)) else None,
                status="ok" if status == "completed" else "error",
                error_code=error_code if status != "completed" else None,
            )

    def _record_observability(
        self,
        operation: str,
        *,
        req_id: str,
        session_id: str,
        args_summary: Mapping[str, Any] | None,
        collector: TimingCollector,
        status: str = "completed",
        result: Any = None,
        error: BaseException | None = None,
        error_code: str | None = None,
        telemetry_props: Mapping[str, Any] | None = None,
    ) -> None:
        timing_record = collector.seal(status=status)
        self.server.record_timing(timing_record)
        self.server.execution_history.finish(
            req_id,
            session_id=session_id,
            state=status,
            result=result,
            error=error,
            error_code=error_code,
        )
        self._record_bridge_telemetry(
            operation,
            timing_record=timing_record,
            status=status,
            error_code=error_code,
            telemetry_props=telemetry_props,
        )
        _ = args_summary

    def _reject_disallowed_host(self) -> bool:
        """Send 403 when a loopback-bound bridge receives a non-loopback ``Host`` header."""
        if not getattr(self.server, "is_loopback_bound", False):
            return False
        host_values = self.headers.get_all("Host")
        if not host_values:
            return False
        if len(host_values) == 1 and is_loopback_host(host_values[0]):
            return False
        bad_host = host_values[0] if len(host_values) == 1 else ", ".join(host_values)
        payload = {
            "ok": False,
            "error_code": "HOST_FORBIDDEN",
            "error": (
                f"Requests with Host header {bad_host!r} are not allowed on a loopback-bound "
                "EprjPhys bridge. Only loopback Host headers (127.0.0.1, localhost, [::1]) "
                "are accepted."
            ),
        }
        body = dumps_canonical(payload).encode("utf-8")
        try:
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Vary", "Origin, Host")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def _reject_disallowed_origin(self) -> bool:
        """Send 403 and return True when the request's browser ``Origin`` is not allowed."""
        values = self.headers.get_all("Origin") or []
        origin = self.headers.get("Origin")
        if len(values) <= 1 and is_origin_allowed(origin):
            return False
        payload = {
            "ok": False,
            "error_code": "ORIGIN_FORBIDDEN",
            "error": (
                f"Requests from web origin {origin!r} are not allowed. Only the JLC EDA "
                "extension, loopback pages, and non-browser clients may use the local engine. "
                f"To allow another origin, set {ALLOWED_ORIGINS_ENV}=<origin>[,<origin>...] "
                "before starting the engine."
            ),
        }
        body = dumps_canonical(payload).encode("utf-8")
        try:
            self.send_response(HTTPStatus.FORBIDDEN)
            self.send_header("Vary", "Origin")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._reject_disallowed_host():
            return
        if self._reject_disallowed_origin():
            return
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def end_headers(self) -> None:
        # OTA responses already supply their own no-store and nosniff headers.
        pending = getattr(self, "_headers_buffer", ())
        headers = {line.partition(b":")[0].lower() for line in pending}
        if b"cache-control" not in headers:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, private")
        if b"x-content-type-options" not in headers:
            self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def _resolve_request_vault_key(self) -> bytes:
        values = self.headers.get_all("X-EprjPhys-Vault-Key")
        if not values:
            return self.server.ephemeral_vault_key
        if len(values) != 1 or not re.fullmatch("[0-9a-fA-F]{64}", values[0]):
            raise BridgeValidationError(
                "Supply one X-EprjPhys-Vault-Key with exactly 64 hexadecimal characters "
                "or omit it to use the local vault.",
                error_code="INVALID_VAULT_KEY",
            )
        return hkdf_sha256(bytes.fromhex(values[0]), salt=b"eprjphys/v1", info=b"bridge-vault")[:32]

    def _with_vault(self, handler) -> None:
        instances = self.headers.get_all("X-EprjPhys-Instance-Id")
        if instances and instances != [self.server.life.instance]:
            self.close_connection = True
            self._send_json(
                409,
                {
                    "ok": False,
                    "error_code": "DAEMON_INSTANCE_CHANGED",
                    "error": "Daemon instance changed. Reconnect to the local engine.",
                },
            )
            return
        try:
            key = self._resolve_request_vault_key()
        except BridgeValidationError as exc:
            self.close_connection = True
            self._send_error_json(400, exc)
            return
        with vault_key_scope(key):
            handler()

    def do_GET(self) -> None:  # noqa: N802
        self._with_vault(self._serve_get)

    def _serve_get(self) -> None:
        raw_path = urlparse(self.path).path.rstrip("/") or "/"
        if (
            raw_path != "/ota/manifest"
            and not raw_path.startswith(("/ota/", "/api/v1/vcs/", "/api/v1/ci/"))
            and self._reject_disallowed_host()
        ):
            return
        if self._reject_disallowed_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"GET {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"GET {path}",
            request_id=req_id,
            session_id=session_id,
            args={"query_keys": sorted(query.keys())} if query else None,
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        self._last_http_status: int | None = None
        try:
            if path == "/health":
                payload = self._build_health_payload()
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/status":
                payload = self._build_daemon_status_payload()
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/telemetry/config":
                obs_result = self._handle_telemetry_config_get()
                return

            if path == "/api/v1/telemetry/summary":
                obs_result = self._handle_telemetry_summary_get()
                return

            if path == "/api/v1/sessions":
                self.server.lease_manager.evict_expired()
                lease_snap = self._sessions_status_payload()
                obs_result = {"ok": True, "peer_count": lease_snap["peer_count"]}
                self._send_json(HTTPStatus.OK, lease_snap)
                return

            if path == "/api/v1/jobs/progress":
                obs_result = self._handle_job_progress(
                    query.get("job_id", [""])[0], since_seq=query.get("since_seq", ["0"])[0]
                )
                return

            if path == "/api/v1/gnd-return/frame":
                obs_result = self._handle_gnd_return_frame(query)
                return

            if path == "/api/v1/jobs/list":
                payload = self._build_jobs_list_payload()
                obs_result = {
                    "ok": True,
                    "running": payload["running"],
                    "queued": payload["queued"],
                }
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/diagnostics":
                req_sid = query.get("session_id", [None])[0]
                payload = self._build_diagnostics_payload(session_id=req_sid)
                obs_result = {"ok": True}
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/board/scene":
                obs_result = self._handle_board_scene_get(query)
                return

            if path == "/api/v1/ci/progress":
                obs_result = self._handle_ci_progress_get(query)
                return

            if path in {"/api/v1/intent", "/api/intent"}:
                obs_result = self._handle_intent_get(query)
                return

            if path == "/api/v1/metrics/catalog":
                rule_catalog = rule_catalog_as_dict()
                catalog_payload: dict[str, Any] = {
                    "ok": True,
                    **catalog_as_dict(),
                    "rules": rule_catalog["rules"],
                    "rule_aliases": rule_catalog["aliases"],
                }
                obs_result = {"ok": True, "count": len(catalog_payload["metrics"])}
                self._send_json(HTTPStatus.OK, catalog_payload)
                return

            if path == "/api/v1/session/restore":
                req_tok = (query.get("board_token") or [""])[0].strip() or None
                req_doc = (query.get("document_uuid") or [""])[0].strip() or None
                req_proj = (query.get("project_uuid") or [""])[0].strip() or None
                entry = self.server.board_cache.latest(
                    board_token=req_tok,
                    document_uuid=req_doc,
                    project_uuid=req_proj,
                )
                if entry is None or entry.last_inspect_payload is None:
                    resp_s: dict[str, Any] = {
                        "ok": True,
                        "found": False,
                        "cached_boards": len(self.server.board_cache),
                        "cached_analyses": len(self.server.analysis_cache),
                    }
                    obs_result = {"ok": True, "found": False}
                    self._send_json(HTTPStatus.OK, resp_s)
                    return
                inspect_copy = dict(entry.last_inspect_payload)
                inspect_copy["cache_hit"] = True
                inspect_copy["cached_boards"] = len(self.server.board_cache)
                inspect_copy["cached_analyses"] = len(self.server.analysis_cache)
                resp_s = {
                    "ok": True,
                    "found": True,
                    "board_token": entry.board_token,
                    "document_uuid": entry.document_uuid,
                    "project_uuid": entry.project_uuid,
                    "filename": entry.filename,
                    "inspect": inspect_copy,
                    "analysis": entry.last_analysis_payload,
                    "intent": intent_to_dict(
                        entry.intent, extra_rail_fields=entry.extra_rail_fields
                    ),
                    "intent_source": (
                        "file"
                        if entry.intent_path
                        else ("memory" if entry.extra_rail_fields else "draft")
                    ),
                    "intent_path": entry.intent_path,
                    "cached_boards": len(self.server.board_cache),
                    "cached_analyses": len(self.server.analysis_cache),
                }
                obs_result = {"ok": True, "found": True, "board_token": entry.board_token}
                self._send_json(HTTPStatus.OK, resp_s)
                return

            if path == "/api/v1/stackup/presets":
                from eprjphys.pipeline import list_stackup_presets_summary

                raw_layers = (query.get("layer_count") or [""])[0].strip()
                lc = int(raw_layers) if raw_layers.isdigit() else None
                summary = list_stackup_presets_summary(layer_count=lc)
                presets_out = []
                for p in summary.get("presets") or []:
                    pid = str(p.get("id") or "")
                    lc_p = p.get("layer_count")
                    th_p = p.get("board_thickness_mm")
                    oc_p = p.get("outer_copper_oz")
                    ic_p = p.get("inner_copper_oz")
                    pp_p = p.get("prepreg_family") or ""
                    vendor_p = p.get("vendor") or ""
                    parts = [f"{lc_p}层" if lc_p else "", f"{th_p}mm" if th_p else ""]
                    if oc_p:
                        parts.append(f"外{oc_p}oz" + (f"/内{ic_p}oz" if ic_p else ""))
                    if pp_p:
                        parts.append(str(pp_p))
                    label = " · ".join(x for x in parts if x)
                    if vendor_p:
                        label = f"{vendor_p} {label}" if label else str(vendor_p)
                    presets_out.append({**p, "label": label or pid})
                resp_p = {"ok": True, "count": len(presets_out), "presets": presets_out}
                obs_result = {"ok": True, "count": len(presets_out)}
                self._send_json(HTTPStatus.OK, resp_p)
                return

            if path == "/api/v1/intent/presets":
                from eprjphys.core.intent_presets import get_intent_presets_payload

                raw_cat = (query.get("category") or [""])[0].strip() or None
                try:
                    payload_ip = get_intent_presets_payload(category=raw_cat)
                except ValueError as exc:
                    raise BridgeValidationError(str(exc), error_code="INVALID_CATEGORY") from exc
                resp_ip = {"ok": True, **payload_ip}
                obs_result = {"ok": True, "counts": payload_ip["counts"]}
                self._send_json(HTTPStatus.OK, resp_ip)
                return

            if path == "/api/v1/return-violations":
                req_tok = (query.get("board_token") or [""])[0].strip()
                if not req_tok:
                    raise BridgeValidationError("Missing required query parameter 'board_token'.")
                entry = self.server.board_cache.get(req_tok)
                if entry is None:
                    raise BoardTokenNotFoundError(req_tok)
                try:
                    offset = max(0, int((query.get("offset") or ["0"])[0]))
                except ValueError:
                    offset = 0
                try:
                    limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
                except ValueError:
                    limit = 50
                rows = _return_feed_rows(entry, self.server.return_path_cache)
                resp_rv = {
                    "ok": True,
                    "board_token": entry.board_token,
                    "available": len(rows),
                    **_return_feed_page(rows, query, offset, limit),
                }
                obs_result = {"ok": True, "total": resp_rv["total"], "shown": len(resp_rv["items"])}
                self._send_json(HTTPStatus.OK, resp_rv)
                return

            if path == "/api/v1/ota/catalogs":
                obs_result = self._handle_ota_catalogs_get()
                return

            if path == "/api/v1/ota/status":
                obs_result = self._handle_ota_status_get()
                return

            if path == "/ota/manifest" or path.startswith("/ota/"):
                ota_status = self._handle_ota("GET")
                if ota_status >= 400:
                    obs_status = "failed"
                    obs_error_code = f"HTTP_{ota_status}"
                else:
                    obs_result = {"ok": True}
                return

            if path in _MCP_PATHS and self.server.mcp_host is not None:
                if not self.headers.get("Mcp-Session-Id") and self._reject_draining():
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                    self,
                    profile=profile,
                )
                return

            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except (VaultAccessDeniedError, VaultDecryptionError) as exc:
            obs_status, obs_error, obs_error_code = "failed", exc, "VAULT_ACCESS_DENIED"
            self._send_json(
                403,
                {
                    "ok": False,
                    "error_code": obs_error_code,
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
        except BoardTokenNotFoundError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BOARD_TOKEN_NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except (BridgeValidationError, ValueError) as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BAD_REQUEST"
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._record_observability(
                f"GET {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
            )
            reset_timing_collector(token)

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/")
        life = self.server.life
        control = (
            path.startswith("/api/v1/jobs/")
            or path in (
                "/api/v1/sessions/heartbeat", "/api/v1/sessions/disconnect",
                "/api/v1/sessions/complete",
            )
            or path in ("/api/v1/lifecycle/heartbeat", "/api/v1/lifecycle/release")
            or path in _MCP_PATHS
            or path in ("/control/stop", "/control/drain")
        )
        with life.lock:
            admitted = not life.stopping and (not life.draining or control)
            if admitted:
                life.active += 1
        if not admitted:
            self._reject_draining()
            return
        try:
            self._with_vault(self._serve_post)
        finally:
            with life.lock:
                life.active -= 1

    def _serve_post(self) -> None:
        raw_path = urlparse(self.path).path.rstrip("/") or "/"
        if (
            raw_path != "/ota/manifest"
            and not raw_path.startswith(("/ota/", "/api/v1/vcs/", "/api/v1/ci/"))
            and self._reject_disallowed_host()
        ):
            with contextlib.suppress(Exception):
                self._read_body()
            return
        # /control/stop and /control/drain enforce stricter rules (any Origin -> CSRF_FORBIDDEN).
        if raw_path not in ("/control/stop", "/control/drain") and (
            self._reject_disallowed_origin()
        ):
            # Drain the body so the connection stays well-formed for the client.
            with contextlib.suppress(Exception):
                self._read_body()
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"POST {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"POST {path}",
            request_id=req_id,
            session_id=session_id,
            args={"content_type": (self.headers.get("Content-Type") or "").split(";")[0].strip()},
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        telemetry_props: dict[str, Any] = {}
        self._last_http_status = None
        try:
            if path == "/ota/manifest" or path.startswith("/ota/"):
                ota_status = self._handle_ota("POST")
                if ota_status >= 400:
                    obs_status = "failed"
                    obs_error_code = f"HTTP_{ota_status}"
                return

            if path in ("/control/drain", "/control/stop") and (
                not is_loopback_host(self.client_address[0])
                or len(self.headers.get_all("X-EprjPhys-Control") or []) != 1
            ):
                self.close_connection = True
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error_code": "CSRF_FORBIDDEN",
                        "error": "Expected a local peer and one X-EprjPhys-Control header.",
                    },
                )
                return

            if path == "/control/drain":
                self._read_body()
                status_code, payload = validate_drain_request(self.headers)
                if status_code == int(HTTPStatus.OK):
                    with self.server.life.lock:
                        self.server.life.draining = True
                    if self.server.mcp_host is not None:
                        self.server.mcp_host.begin_drain()
                    payload = {
                        **payload,
                        "active_requests": self.server.active_requests,
                        "active_plans": self.server.active_plans,
                    }
                obs_result = payload
                if status_code >= 400:
                    obs_status = "failed"
                    obs_error_code = str(payload.get("error_code") or f"HTTP_{status_code}")
                self._send_json(status_code, payload, allow_envelope=False)
                return

            if path == "/control/stop":
                self._read_body()
                life = self.server.life
                with life.lock:
                    status_code, payload = validate_stop_request(
                        self.headers,
                        active_plans=self.server.active_plans,
                        pending_requests=self.server.pending_requests_count()
                        + max(0, life.active - 1),
                        has_uncertain=self.server.has_uncertain_state(),
                    )
                    if status_code == int(HTTPStatus.OK):
                        life.stopping = True
                        self.server.schedule_shutdown(delay_s=0.1)
                obs_result = payload
                if status_code >= 400:
                    obs_status = "failed"
                    obs_error_code = str(payload.get("error_code") or f"HTTP_{status_code}")
                self._send_json(status_code, payload, allow_envelope=False)
                return

            body = self._read_body()

            def schedule_read(owner, label, fn, lane="interactive"):
                # Some handlers are scheduled before their own solve scope.
                # Admit them with the same budget as progressive and cached reads.
                enabled, ratio = _parse_performance_mode_params(self._decode_json_object(body))
                with performance_budget_scope(enabled, ratio=ratio):
                    return self.server.scheduler.run(owner, label, fn, lane)

            if path == "/api/v1/jobs/progress/cancel":
                if not is_loopback_host(self.client_address[0]):
                    self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
                    return
                data = self._decode_json_object(body)
                obs_result = self._handle_job_progress(data.get("job_id"), cancel=True)
                return

            if path.startswith(("/api/v1/lifecycle/", "/api/v1/jobs/")):
                if not is_loopback_host(self.client_address[0]) or session_id == "default":
                    self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
                    return
                data = self._decode_json_object(body, allow_empty=True)
                if path == "/api/v1/jobs/cancel":
                    jid = data.get("id")
                    if not isinstance(jid, str) or not jid:
                        raise BridgeValidationError("Missing job id")
                    cancelled = self.server.scheduler.cancel(session_id, jid, force=True)
                    if cancelled:
                        self.server.progressive_jobs.cancel_by_scheduler_id(
                            jid, vault_key_fingerprint()
                        )
                    self._send_json(200, {"ok": cancelled})
                    return
                if path in {
                    "/api/v1/lifecycle/register",
                    "/api/v1/lifecycle/heartbeat",
                    "/api/v1/lifecycle/release",
                }:
                    release = path.endswith("/release")
                    self.server.life.touch(
                        session_id,
                        str(data.get("kind", "eda")),
                        (self.client_address[1], self.server.server_address[1]),
                        release,
                    )
                    if release:
                        self.server.scheduler.cancel(session_id)
                elif path == "/api/v1/jobs/list":
                    self._send_json(200, self._build_jobs_list_payload())
                    return
                else:
                    self._send_json(404, {"ok": False})
                    return
                self._send_json(200, {"ok": True, **self._runtime_snapshot()})
                return

            if path == "/api/v1/telemetry/ingest":
                obs_result = self._handle_telemetry_ingest(body)
                if obs_result.get("ok") is False:
                    obs_status = "failed"
                    obs_error_code = str(obs_result.get("error_code") or "TELEMETRY_INVALID_BATCH")
                return

            if path == "/api/v1/telemetry/config":
                obs_result = self._handle_telemetry_config_post(body)
                return

            if path in _MCP_PATHS:
                if self._should_reject_mcp_post_while_draining(body):
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                if self.server.mcp_host is None:
                    obs_status = "failed"
                    obs_error_code = "MCP_HOST_UNAVAILABLE"
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {
                            "ok": False,
                            "error_code": "MCP_HOST_UNAVAILABLE",
                            "error": "MCP Streamable HTTP host is not attached.",
                        },
                        allow_envelope=False,
                    )
                    return
                with self.server.track_active_request():
                    obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                        self,
                        body=body,
                        profile=profile,
                    )
                return

            if path == "/api/v1/inspect":
                with self.server.track_active_request(), collector.span("inspect_board"):
                    payload = self._handle_inspect(body)
                    obs_result = {
                        "ok": True,
                        "board_token_prefix": str(payload.get("board_token", ""))[:12],
                    }
                    counts = (payload.get("board_summary") or {}).get("counts") or {}
                    telemetry_props = {
                        "layers_bucket": bucket_count(counts.get("copper_layers")),
                        "nets_bucket": bucket_count(counts.get("nets")),
                        "pads_bucket": bucket_count(counts.get("pads")),
                        "vias_bucket": bucket_count(counts.get("vias")),
                        "traces_bucket": bucket_count(counts.get("traces")),
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path == "/api/v1/topology/extract":
                with self.server.track_active_request(), collector.span("topology_extract"):
                    counts, hit = self._handle_topology_extract(body)
                    obs_result = {"ok": True, "cache_hit": hit}
                    telemetry_props = {
                        "nodes_bucket": bucket_count(counts["core_nodes"]),
                        "edges_bucket": bucket_count(counts["edges"]),
                        "paths_bucket": bucket_count(counts["data_paths"]),
                        "cache_hit": hit,
                    }
                return

            if path == "/api/v1/pinout/extract":
                with self.server.track_active_request(), collector.span("pinout_extract"):
                    payload = self._handle_pinout_extract(body, query)
                    obs_result = {
                        "ok": True,
                        "pinout_ref": payload.get("project_digest", {}).get("pinout_ref"),
                    }
                    telemetry_props = {
                        "pins_bucket": bucket_count(payload.get("total_pins")),
                    }
                return

            if path == "/api/v1/board/thermal":
                with self.server.track_active_request(), collector.span("thermal_trial"):
                    payload = schedule_read(session_id, "thermal", lambda: self._handle_thermal(body))
                    obs_result = {"ok": True}
                    self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/v1/analyze":
                with self.server.track_active_request(), collector.span("analyze_board"):
                    payload = self._handle_analyze(body)
                    summary_obj = payload.get("summary") or {}
                    obs_result = {
                        "ok": True,
                        "net": summary_obj.get("net"),
                        "worker_isolated": summary_obj.get("worker_isolated"),
                    }
                    telemetry_props = {
                        "layers_bucket": bucket_count(len(payload.get("layers") or ())),
                        "findings_bucket": bucket_count(len(payload.get("findings") or ())),
                        "patches_bucket": bucket_count(len(payload.get("patches") or ())),
                        "worker_isolated": bool(summary_obj.get("worker_isolated", False)),
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path in {"/api/v1/what-if", "/api/what-if"}:
                with self.server.track_active_request(), collector.span("what_if"):
                    payload = schedule_read(
                        session_id, "what_if", lambda: self._handle_what_if(body), "interactive"
                    )
                    obs_result = {
                        "ok": True,
                        "net": payload.get("net"),
                        "injected_vias_count": payload.get("injected_vias_count"),
                        "applied_patches_count": payload.get("applied_patches_count"),
                        "widened_traces_count": payload.get("widened_traces_count"),
                    }
                    telemetry_props = {
                        "injected_vias_bucket": bucket_count(payload.get("injected_vias_count")),
                        "applied_patches_bucket": bucket_count(
                            payload.get("applied_patches_count")
                        ),
                        "widened_traces_bucket": bucket_count(payload.get("widened_traces_count")),
                    }
                return

            from eprjphys.naming import BOARD_STUDIES

            if path == "/api/v1/results/page":
                self._handle_result_page(self._decode_json_object(body))
                obs_result = {"ok": True}
                return

            studies = {f"/api/v1/{cmd.domain}/{cmd.study}": cmd.study for cmd in BOARD_STUDIES}
            studies["/api/v1/signal/channel"] = "channel"
            if path in studies:
                action = studies[path]
                with self.server.track_active_request(), collector.span(action):
                    self._handle_board_study(body, action)
                    obs_result = {"ok": True}
                return

            if path in {"/api/v1/impedance", "/api/impedance"}:
                with self.server.track_active_request(), collector.span("scan_impedance"):
                    payload = self._handle_impedance(body)
                    obs_result = {
                        "ok": True,
                        "scanned_nets_count": payload.get("scanned_nets_count"),
                        "violations_count": payload.get("violations_count"),
                    }
                    telemetry_props = {
                        "scanned_nets_bucket": bucket_count(payload.get("scanned_nets_count")),
                        "violations_bucket": bucket_count(payload.get("violations_count")),
                    }
                return

            if path == "/api/v1/gnd-return/identify":
                with self.server.track_active_request(), collector.span("gnd_return_identify"):
                    payload = schedule_read(
                        session_id,
                        "gnd_return_identify",
                        lambda: self._handle_gnd_return_identify(body),
                        "interactive",
                    )
                    obs_result = {
                        "ok": True,
                        "gnd_net": payload.get("primary_gnd_net"),
                        "aggressors_count": len(payload.get("aggressors", ())),
                        "victims_count": len(payload.get("victims", ())),
                    }
                    telemetry_props = {
                        "aggressors_bucket": bucket_count(len(payload.get("aggressors", ()))),
                        "victims_bucket": bucket_count(len(payload.get("victims", ()))),
                    }
                return

            if path == "/api/v1/integrity":
                with self.server.track_active_request(), collector.span("integrity"):
                    schedule_read(
                        session_id, "integrity", lambda: self._handle_integrity(body), "interactive"
                    )
                    obs_result = {"ok": True}
                return

            if path == "/api/v1/stitch/map":
                self._handle_stitch_map(self._decode_json_object(body))
                obs_result = {"ok": True}
                return

            if path in {
                "/api/v1/stitch/coverage",
                "/api/v1/stitch/plan",
                "/api/v1/stitch/evaluate",
            }:
                action = path.rsplit("/", 1)[1]
                stage = "stitch_" + action
                data = self._decode_json_object(body)
                with self.server.track_active_request(), collector.span(stage):
                    if data.get("progressive") is True:
                        telemetry_props = self._handle_stitch(data, action)
                    else:
                        telemetry_props = schedule_read(
                            session_id,
                            stage,
                            lambda: self._handle_stitch(data, action),
                            "interactive",
                        )
                    obs_result = {"ok": True, **telemetry_props}
                return

            if path == "/api/v1/gnd-return/scan":
                with self.server.track_active_request(), collector.span("gnd_return_scan"):
                    data = self._decode_json_object(body)
                    payload = self._handle_gnd_return_scan(data)
                    obs_result = {
                        "ok": True,
                        "gnd_net": payload.get("gnd_net"),
                        "cache_hit": payload.get("cache_hit"),
                    }
                    telemetry_props = {
                        "cache_hit": bool(payload.get("cache_hit", False)),
                    }
                return

            if path in {"/api/v1/study/dc-via/preview", "/api/v1/study/return/preview"}:
                dc = path == "/api/v1/study/dc-via/preview"
                stage = "dc_via_study_preview" if dc else "return_study_preview"
                with self.server.track_active_request(), collector.span(stage):
                    payload = schedule_read(
                        session_id, stage, lambda: self._handle_study_preview(body, dc=dc),
                        "interactive",
                    )
                    if not payload["ok"]:
                        obs_status = "failed"
                        obs_error_code = payload["error_code"]
                    telemetry_props = {
                        "study_cache_hit": bool(payload["study_cache_hit"]),
                        "rebuild_required": bool(payload["rebuild_required"]),
                        "candidates_bucket": bucket_count(payload.get("candidate_count", 0)),
                        "frequencies_bucket": bucket_count(len(payload.get("frequencies_hz", []))),
                    }
                    obs_result = {"ok": payload["ok"], **telemetry_props}
                return

            if path in {"/api/v1/recheck", "/api/recheck"}:
                with self.server.track_active_request(), collector.span("recheck_board"):
                    payload = schedule_read(
                        session_id, "recheck", lambda: self._handle_recheck(body), "interactive"
                    )
                    obs_result = {
                        "ok": True,
                        "board_token_prefix": str(payload.get("board_token", ""))[:12],
                    }
                return

            if path in {"/api/v1/report/comparison", "/api/report/comparison"}:
                with self.server.track_active_request(), collector.span("comparison_report"):
                    obs_result = schedule_read(
                        session_id,
                        "对比报告",
                        lambda: self._handle_report_comparison(body),
                        "normal",
                    )
                return

            if path in {"/api/v1/scan-rails", "/api/scan-rails"}:
                with self.server.track_active_request(), collector.span("scan_rails"):
                    data = self._decode_json_object(body)
                    if data.get("progressive") is True:
                        payload = self._handle_scan_rails(data)
                    else:
                        payload = schedule_read(
                            session_id, "scan_rails", lambda: self._handle_scan_rails(data),
                            "interactive",
                        )
                    obs_result = {
                        "ok": True,
                        "scanned_count": payload.get("scanned_count"),
                    }
                    telemetry_props = {
                        "scanned_rails_bucket": bucket_count(payload.get("scanned_count", 0)),
                    }
                return

            if path in {"/api/v1/intent", "/api/intent"}:
                obs_result = self._handle_intent_post(body)
                return

            if path == "/api/v1/cache/clear":
                obs_result = self.server.scheduler.run(
                    session_id, "清除缓存", lambda: self._handle_cache_clear(body), "write"
                )
                return

            if path == "/api/v1/ota/apply":
                obs_result = self._handle_ota_catalog_apply(body)
                return

            if path == "/api/v1/ota/rollback":
                obs_result = self._handle_ota_catalog_rollback()
                return

            if path == "/api/v1/ota/sync":
                obs_result = self._handle_ota_catalog_sync(body)
                return

            if path == "/api/v1/sessions/register":
                obs_result = self._handle_session_register(body)
                return

            if path == "/api/v1/sessions/heartbeat":
                obs_result = self._handle_session_heartbeat(body)
                return

            if path == "/api/v1/sessions/context":
                obs_result = self._handle_session_context(body)
                return

            if path == "/api/v1/sessions/disconnect":
                obs_result = self._handle_session_disconnect(body)
                return

            if path == "/api/v1/sessions/dispatch":
                obs_result = self._handle_session_dispatch(body)
                return

            if path == "/api/v1/sessions/complete":
                obs_result = self._handle_session_complete(body)
                return

            if path in _GATE_CHECK_ROUTES:
                stage = "gate_" + path.rsplit("/", 1)[-1]
                if stage in {"gate_padcheck", "gate_dfm"}:
                    request = self._decode_json_object(body)
                    if request.get("progressive") is True:
                        from eprjphys.solvers.gate_progress import gate_stages

                        gate = stage[5:]
                        with self._maybe_enforce_session_routing(request):
                            self._start_progressive(
                                "gate/" + gate, gate_stages(gate),
                                lambda job: self._geometry_gate(gate, request, job),
                            )
                        obs_result = {"ok": True, "progressive": True}
                        return
                with self.server.track_active_request(), collector.span(stage):
                    obs_status, obs_result, telemetry_props, obs_error_code = (
                        schedule_read(
                            session_id,
                            stage,
                            lambda: self._dispatch_gate_check(path, body),
                            "interactive",
                        )
                    )
                return

            if path in _VCS_CI_ROUTES:
                data = self._decode_json_object(body, allow_empty=True)
                enabled, ratio = _parse_performance_mode_params(data)
                read = _project_readonly(path, data)
                with performance_budget_scope(enabled, ratio=ratio):
                    obs_status, obs_result, obs_error, obs_error_code = self.server.scheduler.run(
                        session_id,
                        "签核" if path == "/api/v1/ci/run" else "读取工程" if read else "工程事务",
                        lambda: self._dispatch_vcs_or_ci(path, body, collector),
                        "interactive" if read else "write",
                    )
                return

            if path in _MCP_PATHS and self.server.mcp_host is not None:
                if not self.headers.get("Mcp-Session-Id") and self._reject_draining():
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                    self,
                    profile=profile,
                )
                return

            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except JobRejectedError as exc:
            obs_status = "failed"
            obs_error_code = str(exc)
            self._send_json(
                409,
                {
                    "ok": False,
                    "error_code": str(exc),
                    "error": str(exc),
                    "user_title": "本地引擎正忙",
                    "user_message": "当前已有计算或工程事务正在执行，请稍候片刻再重试。",
                    "hints": ["可在底部引擎状态面板中查看或取消正在进行的任务。"],
                    "technical_detail": sanitize_error_text(str(exc), max_chars=400),
                },
            )
        except LargeProjectConfirmRequiredError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "LARGE_PROJECT_CONFIRM_REQUIRED"
            self._send_large_project_confirm_required(exc)
        except OverflowError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "PAYLOAD_TOO_LARGE"
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
        except (VaultAccessDeniedError, VaultDecryptionError) as exc:
            obs_status, obs_error, obs_error_code = "failed", exc, "VAULT_ACCESS_DENIED"
            self._send_json(
                403,
                {
                    "ok": False,
                    "error_code": obs_error_code,
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
        except BoardTokenNotFoundError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BOARD_TOKEN_NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except EnvelopeError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            env = make_error_envelope(
                exc.error_code,
                sanitize_error_text(exc.detail_message, max_chars=400),
                retry_safe=False,
                phase="request_decode",
                next_action="Send valid JSON inside envelope_json or send a plain JSON object.",
            )
            env["error_type"] = "EnvelopeError"
            env["user_title"] = "请求数据格式异常"
            env["user_message"] = "插件发送的数据格式未能被本地引擎识别，请重试或重新同步当前 PCB。"
            env["hints"] = ["点击「同步并检查」重新读取当前 PCB 工程后再试。"]
            env["technical_detail"] = sanitize_error_text(exc.detail_message, max_chars=800)
            self._send_json(HTTPStatus.BAD_REQUEST, env)
        except LeaseRoutingError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.code
            payload = exc.to_dict()
            payload["error_type"] = "LeaseRoutingError"
            payload.setdefault("user_title", "工程会话切换中")
            payload.setdefault(
                "user_message",
                "当前本地引擎正在处理其他窗口或工程会话，请稍后重试。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_lease_error_http_status(exc.code), payload)
        except CoordinatorError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            payload = exc.to_envelope()
            payload["error_type"] = "CoordinatorError"
            payload.setdefault("user_title", "本地求解调度异常")
            payload.setdefault(
                "user_message",
                "本地计算调度未能在预期内完成，请稍后重试或降低检查精度。",
            )
            payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
            self._send_json(_coordinator_error_http_status(exc.error_code), payload)
        except SolverWorkerError as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = exc.error_code
            env = make_error_envelope(
                exc.error_code,
                sanitize_error_text(str(exc), max_chars=400),
                retry_safe=exc.error_code in {"SOLVER_WORKER_BUSY", "SOLVER_WORKER_TIMEOUT"},
                phase="solver_worker",
                next_action=(
                    "Reduce grid resolution (increase dx_mm) or increase worker_timeout_ms."
                ),
                details=exc.details or None,
            )
            env["error_type"] = "SolverWorkerError"
            if exc.error_code == "SOLVER_WORKER_TIMEOUT":
                env["user_title"] = "本地计算超时"
                env["user_message"] = "当前板卡求解耗时超出限制，已自动中止以防卡顿。"
                env["hints"] = [
                    "可在「高级」选项中将检查精度调整为「标准 (0.5 mm)」或「快速 (1.0 mm)」。",
                    "也可以先取消「同时评估温升」或「热点区域精算」后重试。",
                ]
            elif exc.error_code == "SOLVER_WORKER_BUSY":
                env["user_title"] = "求解进程正忙"
                env["user_message"] = "本地求解引擎正在处理前一个计算任务，请稍候再试。"
                env["hints"] = ["等待当前任务完成后重试，或在引擎面板取消旧任务。"]
            else:
                env["user_title"] = "本地求解计算异常"
                env["user_message"] = "本地求解进程在计算过程中异常退出，请调整精度后重试。"
                env["hints"] = [
                    "尝试将检查精度切换为「快速 (1.0 mm)」后重新检查。",
                    "如持续复现，可展开下方技术详情协助排查。",
                ]
            env["technical_detail"] = sanitize_error_text(str(exc), max_chars=800)
            self._send_json(_worker_error_http_status(exc.error_code), env)
        except (
            BridgeValidationError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
            binascii.Error,
            zipfile.BadZipFile,
        ) as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "BAD_REQUEST"
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            obs_error_code = "INTERNAL_SERVER_ERROR"
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._record_observability(
                f"POST {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
                telemetry_props=telemetry_props,
            )
            reset_timing_collector(token)

    def _build_telemetry_config_payload(
        self,
        *,
        privacy: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        tracker = self.server.telemetry_tracker
        privacy_state = dict(privacy) if privacy is not None else tracker.get_privacy_state()
        build = self.server.build_info
        dist_seal_fn = getattr(_build_info_mod, "get_distribution_seal", None)
        dist_seal = dist_seal_fn() if callable(dist_seal_fn) else None
        wm_payload = build_watermark_payload(
            surface="ext_ui",
            carrier="screen_tile",
            install_fp=tracker.config.install_fp,
            build_stamp=str(build.get("build_stamp") or ""),
        )
        wm_spec = build_frontend_watermark_spec(wm_payload)
        payload: dict[str, Any] = {
            "ok": True,
            "privacy": privacy_state,
            "watermark_spec": wm_spec,
        }
        if isinstance(dist_seal, str) and dist_seal.strip():
            payload["distribution_seal"] = dist_seal.strip()
        return payload

    def _handle_telemetry_config_get(self) -> dict[str, Any]:
        payload = self._build_telemetry_config_payload()
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True}

    def _handle_telemetry_config_post(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        enabled: bool | None = None
        if "enabled" in data and data["enabled"] is not None:
            if not isinstance(data["enabled"], bool):
                raise BridgeValidationError("Parameter 'enabled' must be a boolean.")
            enabled = data["enabled"]
        provider: str | None = None
        if "provider" in data and data["provider"] is not None:
            if not isinstance(data["provider"], str):
                raise BridgeValidationError("Parameter 'provider' must be a string.")
            provider = data["provider"]
        endpoint: str | None = None
        if "endpoint" in data and data["endpoint"] is not None:
            if not isinstance(data["endpoint"], str):
                raise BridgeValidationError("Parameter 'endpoint' must be a string.")
            endpoint = data["endpoint"]
        api_key: str | None = None
        if "api_key" in data and data["api_key"] is not None:
            if not isinstance(data["api_key"], str):
                raise BridgeValidationError("Parameter 'api_key' must be a string.")
            api_key = data["api_key"]
        flush_interval_s: float | None = None
        if "flush_interval_s" in data and data["flush_interval_s"] is not None:
            flush_interval_s = _parse_finite_float(
                data["flush_interval_s"],
                "flush_interval_s",
                min_val=0.1,
                max_val=86400.0,
            )
        batch_size: int | None = None
        if "batch_size" in data and data["batch_size"] is not None:
            batch_size = _parse_bounded_int(
                data["batch_size"],
                "batch_size",
                min_val=1,
                max_val=200,
            )
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin == "null" and (
            provider is not None or endpoint is not None or api_key is not None
        ):
            payload = {
                "ok": False,
                "error_code": "ORIGIN_FORBIDDEN",
                "error": (
                    "Opaque 'null' origins may not modify telemetry provider, endpoint, or API key."
                ),
            }
            self._send_json(HTTPStatus.FORBIDDEN, payload)
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        privacy = self.server.telemetry_tracker.set_privacy(
            enabled=enabled,
            provider=provider,
            endpoint=endpoint,
            api_key=api_key,
            flush_interval_s=flush_interval_s,
            batch_size=batch_size,
            require_https_non_loopback=True,
        )
        payload = self._build_telemetry_config_payload(privacy=privacy)
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "enabled": privacy.get("enabled"),
            "provider": privacy.get("provider"),
        }

    def _handle_telemetry_summary_get(self) -> dict[str, Any]:
        payload = {"ok": True, **self.server.telemetry_tracker.summary()}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True}

    def _capture_host_eda_header(self, extra_version: Any = None) -> None:
        raw_ver = extra_version or self.headers.get("X-EprjPhys-Host-Eda-Version")
        if isinstance(raw_ver, str) and raw_ver.strip():
            with contextlib.suppress(Exception):
                self.server.telemetry_tracker.set_host_context(host_eda_version=raw_ver)

    def _handle_telemetry_ingest(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        self._capture_host_eda_header(data.get("host_eda_version"))
        raw_surface = data.get("surface")
        surface = (
            raw_surface.strip()
            if isinstance(raw_surface, str) and raw_surface.strip()
            else "ext_ui"
        )
        if "events" in data:
            result = self.server.telemetry_tracker.ingest_batch(data["events"], surface=surface)
        elif "event" in data or "name" in data:
            result = self.server.telemetry_tracker.ingest_batch([data], surface=surface)
        else:
            raise BridgeValidationError(
                "Telemetry ingest requires an 'events' list or a single event object with 'event'.",
                error_code="TELEMETRY_INVALID_BATCH",
            )
        status = HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_REQUEST
        self._send_json(status, result)
        return result

    def _runtime_snapshot(self):
        snap = {
            **self.server.life.snapshot(),
            "instance_binding": True,
            "draining": self.server.draining,
            "vault_mode": "header" if self.headers.get("X-EprjPhys-Vault-Key") else "local",
            "jobs": self.server.scheduler.snapshot(self._request_session_id()),
            "update_state": self.server.runtime.state(),
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
        }
        if self.server.mcp_host is not None:
            with contextlib.suppress(Exception):
                snap["tools_fingerprint"] = self.server.mcp_host.tool_catalog_sha256
        return snap

    def _build_jobs_list_payload(self) -> dict[str, Any]:
        snapshot = self._runtime_snapshot()
        jobs_snap = snapshot["jobs"]
        return {
            "ok": True,
            **snapshot,
            "queued": jobs_snap["queued"],
            "running": jobs_snap["running"],
            "items": jobs_snap["items"],
            "recent": jobs_snap["recent"],
        }

    def _build_health_payload(self) -> dict[str, Any]:
        self._capture_host_eda_header()
        build = self.server.build_info
        trust = self.server.build_trust
        return {
            "ok": True,
            "service": DAEMON_SERVICE_NAME,
            **self._runtime_snapshot(),
            "version": trust.effective_version,
            "base_version": trust.base_version,
            "build_stamp": trust.effective_build_stamp,
            "git_commit": build["git_commit"],
            "is_dev": trust.is_dev,
            "build_channel": trust.channel,
            "build_trust": trust.to_dict(),
            "default_owner": _default_owner_identity(),
            "solver_stack": _solver_stack_status(),
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
            "cache_stats": self.server.analysis_cache.stats(),
            "lease": self.server.lease_manager.status(),
            "ota_enabled": self.server.ota_store is not None,
            "ota_catalog_enabled": True,
            "ota_catalog_revision": get_active_ota_snapshot().manifest.revision,
        }

    def _should_reject_mcp_post_while_draining(self, body: bytes) -> bool:
        """Reject new /mcp work during drain while letting active sessions finish validation."""
        if not self.server.draining:
            return False
        if self.headers.get("Mcp-Session-Id"):
            with contextlib.suppress(Exception):
                rpc = json.loads(body.decode("utf-8"))
                if isinstance(rpc, dict):
                    method = str(rpc.get("method") or "")
                    if method == "tools/list" or method.startswith("notifications/"):
                        return False
        return self._reject_draining()

    def _reject_draining(self) -> bool:
        """Return True and send 503 Retry-After: 1 when the daemon is draining for rollover."""
        if not self.server.draining:
            return False
        self.close_connection = True
        self._send_json(
            HTTPStatus.SERVICE_UNAVAILABLE,
            {
                "ok": False,
                "error_code": "DAEMON_DRAINING",
                "draining": True,
                "error": "Daemon is draining in-flight requests for rollover; retry shortly.",
            },
            extra_headers={"Retry-After": "1"},
            allow_envelope=False,
        )
        return True

    def do_DELETE(self) -> None:  # noqa: N802
        self._with_vault(self._serve_delete)

    def _serve_delete(self) -> None:
        if self._reject_disallowed_host():
            return
        if self._reject_disallowed_origin():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        req_id = self._request_id()
        session_id = self._request_session_id()
        collector = TimingCollector(request_id=req_id, path=f"DELETE {path}")
        token = activate_timing_collector(collector)
        self.server.execution_history.start(
            f"DELETE {path}",
            request_id=req_id,
            session_id=session_id,
            args=None,
        )
        obs_status = "completed"
        obs_result: Any = None
        obs_error: BaseException | None = None
        obs_error_code: str | None = None
        self._last_http_status = None
        try:
            if path in _MCP_PATHS and self.server.mcp_host is not None:
                if self.server.draining and not self.headers.get(
                    "Mcp-Session-Id"
                ):
                    self._reject_draining()
                    obs_status = "failed"
                    obs_error_code = "DAEMON_DRAINING"
                    return
                profile = PCB_PROFILE if path == PCB_MCP_PATH else None
                obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                    self,
                    body=b"",
                    profile=profile,
                )
                return
            obs_status = "failed"
            obs_error_code = "NOT_FOUND"
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except Exception as exc:
            obs_status = "failed"
            obs_error = exc
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
        finally:
            self._record_observability(
                f"DELETE {path}",
                req_id=req_id,
                session_id=session_id,
                args_summary=None,
                collector=collector,
                status=obs_status,
                result=obs_result,
                error=obs_error,
                error_code=obs_error_code,
            )
            reset_timing_collector(token)

    def _build_daemon_status_payload(self) -> dict[str, Any]:
        build = self.server.build_info
        trust = self.server.build_trust
        lease_status = self.server.lease_manager.status()
        peers = [_augment_peer_dict(p) for p in lease_status["peers"]]
        mcp_host = self.server.mcp_host
        catalog_sha = mcp_host.tool_catalog_sha256 if mcp_host is not None else ""
        proto_versions = (
            mcp_host.protocol_versions
            if mcp_host is not None
            else ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]
        )
        return build_status_payload(
            host=self.server.host,
            port=self.server.port,
            version=trust.effective_version,
            extra={
                **self._runtime_snapshot(),
                "base_version": trust.base_version,
                "build_stamp": trust.effective_build_stamp,
                "git_commit": build["git_commit"],
                "abi_fingerprint": self.server.abi_fingerprint,
                "tool_catalog_sha256": catalog_sha,
                "mcp_protocol_versions": proto_versions,
                "active_requests": self.server.active_requests,
                "is_dev": trust.is_dev,
                "build_channel": trust.channel,
                "build_trust": trust.to_dict(),
                "active_plans": self.server.active_plans,
                "pending_requests": self.server.pending_requests_count(),
                "has_uncertain": self.server.has_uncertain_state(),
                "peer_count": lease_status["peer_count"],
                "active_client_id": lease_status["active_client_id"],
                "lease_term": lease_status["lease_term"],
                "peers": peers,
                "ota_enabled": self.server.ota_store is not None,
                "ota_catalog_enabled": True,
                "ota_catalog_revision": get_active_ota_snapshot().manifest.revision,
                "mcp_enabled": mcp_host is not None,
                "enable_unsafe": self.server._enable_unsafe_mcp,
                "dynamic_toolsets": self.server._dynamic_toolsets_mcp,
                "dynamic_toolsets_available": getattr(mcp_host, "dynamic_server", None) is not None,
                "static_toolsets_available": getattr(mcp_host, "static_server", None) is not None,
                "pcb_probes_available": getattr(mcp_host, "probes_server", None) is not None,
            },
        )

    def _sessions_status_payload(self) -> dict[str, Any]:
        snap = self.server.lease_manager.status()
        snap["peers"] = [_augment_peer_dict(p) for p in snap["peers"]]
        return {"ok": True, **snap}

    def _build_diagnostics_payload(self, *, session_id: str | None = None) -> dict[str, Any]:
        build = self.server.build_info
        hist = self.server.execution_history
        sessions = hist.sessions()
        if session_id:
            history = hist.snapshot(session_id)
            history_by_session = {session_id: history}
        else:
            history_by_session = {sid: hist.snapshot(sid) for sid in sessions}
            merged: list[dict[str, Any]] = []
            for sid in reversed(sessions):
                merged.extend(history_by_session[sid])
            history = merged[:50]

        trust = self.server.build_trust
        return {
            "ok": True,
            "service": DAEMON_SERVICE_NAME,
            **self._runtime_snapshot(),
            "version": trust.effective_version,
            "base_version": trust.base_version,
            "build_stamp": trust.effective_build_stamp,
            "git_commit": build["git_commit"],
            "is_dev": trust.is_dev,
            "build_channel": trust.channel,
            "build_trust": trust.to_dict(),
            "cached_boards": len(self.server.board_cache),
            "sessions": sessions,
            "history": history,
            "history_by_session": history_by_session,
            "timings": self.server.recent_timings(),
            "lease": self.server.lease_manager.status(),
            "coordinator": {
                "pending_count": self.server.coordinator.pending_count,
                "cache_size": self.server.coordinator.cache_size,
                "cooldown_remaining_ms": self.server.coordinator.cooldown_remaining_ms(),
            },
            "worker": {
                "enabled_by_default": self.server.enable_worker_isolation,
                "active_workers": self.server.solver_runner.active_workers,
                "max_workers": self.server.solver_runner.max_workers,
            },
        }

    def _handle_ota(self, method: str) -> int:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        if not host_values:
            host_header = None
        elif len(host_values) == 1:
            host_header = host_values[0]
        else:
            host_header = ", ".join(host_values)
        store = self.server.ota_store
        if store is not None:
            resp = store.handle_http_request(
                method,
                self.path,
                client_host=client_host,
                host_header=host_header,
            )
            self._last_http_status = int(resp.status)
            self.send_response(resp.status)
            self._send_cors_headers()
            for key, val in resp.headers.items():
                self.send_header(key, val)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            self.wfile.write(resp.body)
            return resp.status

        if (client_host is not None and not is_loopback_host(client_host)) or (
            host_header is not None and not is_loopback_host(host_header)
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error": "OTA endpoints are restricted to loopback clients.",
                    "error_type": "OtaLoopbackRequiredError",
                },
                extra_headers=OTA_RESPONSE_HEADERS,
                allow_envelope=False,
            )
            return int(HTTPStatus.FORBIDDEN)

        if method.upper() != "GET":
            headers = dict(OTA_RESPONSE_HEADERS)
            headers["Allow"] = "GET"
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {
                    "ok": False,
                    "error": "Method not allowed; OTA endpoints accept GET only.",
                    "error_type": "MethodNotAllowedError",
                },
                extra_headers=headers,
                allow_envelope=False,
            )
            return int(HTTPStatus.METHOD_NOT_ALLOWED)

        self._send_json(
            HTTPStatus.NOT_FOUND,
            {
                "ok": False,
                "error": "OTA bundle store is not configured on this bridge server.",
                "error_type": "OtaNotConfiguredError",
            },
            extra_headers=OTA_RESPONSE_HEADERS,
            allow_envelope=False,
        )
        return int(HTTPStatus.NOT_FOUND)

    def _clear_ota_affected_caches(self) -> None:
        self.server.clear_ota_affected_caches()

    def _check_ota_loopback(self) -> bool:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        host_header = ", ".join(host_values) if host_values else None
        if (client_host is not None and not is_loopback_host(client_host)) or (
            host_header is not None and not is_loopback_host(host_header)
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error_code": "OTA_LOOPBACK_REQUIRED",
                    "error": "OTA catalog endpoints are restricted to loopback clients.",
                },
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return False
        return True

    def _handle_ota_catalogs_get(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        snap = get_active_ota_snapshot()
        exported = export_frontend_catalogs()
        payload: dict[str, Any] = {
            "ok": True,
            "active": snap.is_active,
            "revision": snap.manifest.revision,
            "manifest": snap.manifest.to_dict(),
            "sha256": snap.sha256,
            "catalogs": exported["catalogs"],
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": snap.manifest.revision}

    def _handle_ota_status_get(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        store = self.server.ota_catalog_store
        if store is not None:
            status_body = store.status()
        else:
            reg_status = get_ota_registry().status()
            status_body = {
                "store_enabled": False,
                "rollback_available": reg_status.get("history_depth", 0) > 0,
                **reg_status,
            }
        payload: dict[str, Any] = {
            "ok": True,
            "ota_catalog_enabled": True,
            "ota_catalog_revision": status_body.get("manifest", {}).get("revision", "0"),
            **status_body,
            "remote_sync": self.server.ota_sync_client.config.to_public_dict(),
            "auto_update": self.server.ota_scheduler.status(),
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": payload["ota_catalog_revision"]}

    def _handle_ota_catalog_apply(self, body: bytes) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        data = self._decode_json_object(body)
        if "pack" in data and isinstance(data["pack"], dict):
            pack = data["pack"]
            signature = data.get("signature")
            key_id = data.get("key_id")
            require_sig = data.get("require_signature")
        else:
            pack = data
            signature = data.get("signature")
            key_id = data.get("key_id")
            require_sig = data.get("require_signature")
        if signature is not None and not isinstance(signature, str):
            raise BridgeValidationError("Parameter 'signature' must be a string.")
        if key_id is not None and not isinstance(key_id, str):
            raise BridgeValidationError("Parameter 'key_id' must be a string.")
        if require_sig is not None and not isinstance(require_sig, bool):
            raise BridgeValidationError("Parameter 'require_signature' must be a boolean.")

        store = self.server.ota_catalog_store
        try:
            if store is not None:
                snap = store.apply_pack(
                    pack,
                    signature=signature,
                    key_id=key_id,
                    source="http_api",
                    require_signature=require_sig,
                )
                persisted = True
            else:
                if (
                    require_sig or (isinstance(signature, str) and signature.strip())
                ) and not verify_ota_pack_signature(pack, signature):
                    raise OtaCatalogStoreError(
                        "OTA_SIGNATURE_INVALID",
                        "OTA knowledge pack failed Ed25519 signature verification.",
                    )
                snap = get_ota_registry().apply(pack, source="http_api")
                persisted = False
        except OtaCatalogStoreError as exc:
            status = (
                HTTPStatus.FORBIDDEN
                if exc.code == "OTA_SIGNATURE_INVALID"
                else HTTPStatus.BAD_REQUEST
            )
            self._send_json(
                status,
                {"ok": False, "error_code": exc.code, "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}
        except OtaValidationError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error_code": "OTA_VALIDATION_FAILED", "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": "OTA_VALIDATION_FAILED"}

        self._clear_ota_affected_caches()
        payload = {
            "ok": True,
            "active": snap.is_active,
            "persisted": persisted,
            "revision": snap.manifest.revision,
            "manifest": snap.manifest.to_dict(),
            "sha256": snap.sha256,
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": snap.manifest.revision}

    def _handle_ota_catalog_rollback(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        store = self.server.ota_catalog_store
        try:
            snap = store.rollback() if store is not None else get_ota_registry().rollback()
        except OtaCatalogStoreError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error_code": exc.code, "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}

        self._clear_ota_affected_caches()
        active_snap = get_active_ota_snapshot()
        payload = {
            "ok": True,
            "rolled_back": snap is not None,
            "active": active_snap.is_active,
            "revision": active_snap.manifest.revision,
            "manifest": active_snap.manifest.to_dict(),
            "sha256": active_snap.sha256,
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {
            "ok": True,
            "rolled_back": snap is not None,
            "revision": active_snap.manifest.revision,
        }

    def _handle_ota_catalog_sync(self, body: bytes) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        data = self._decode_json_object(body, allow_empty=True)
        url_override = data.get("url")
        if url_override is not None and not isinstance(url_override, str):
            raise BridgeValidationError("Parameter 'url' must be a string.")
        dry_run = bool(data.get("dry_run", False))
        try:
            result = self.server.ota_sync_client.sync(url_override=url_override, dry_run=dry_run)
        except OtaCatalogStoreError as exc:
            status = (
                HTTPStatus.FORBIDDEN
                if exc.code in {"OTA_SIGNATURE_INVALID", "OTA_SYNC_HTTPS_REQUIRED"}
                else HTTPStatus.BAD_REQUEST
            )
            self._send_json(
                status,
                {"ok": False, "error_code": exc.code, "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}

        if result.get("ok") and result.get("status") == "applied":
            self._clear_ota_affected_caches()
        self._send_json(HTTPStatus.OK, result, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": bool(result.get("ok")), "status": result.get("status")}

    def _handle_session_register(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        doc_uuid = data.get("document_uuid")
        if doc_uuid is None:
            doc_uuid = self.headers.get("X-EprjPhys-Document-Uuid")
        doc_type = data.get("document_type")
        build_stamp = data.get("build_stamp")
        if build_stamp is None:
            build_stamp = self.headers.get("X-EprjPhys-Build-Stamp")
        client_version = data.get("client_version") or data.get("bridge_version")
        is_ready = bool(data.get("is_ready", True))
        metadata = data.get("metadata")
        meta_dict = dict(metadata) if isinstance(metadata, Mapping) else {}
        if client_version is not None:
            meta_dict["client_version"] = str(client_version)

        peer, broadcast = self.server.lease_manager.register_peer(
            client_id,
            document_uuid=str(doc_uuid) if doc_uuid is not None else None,
            document_type=str(doc_type) if doc_type is not None else None,
            is_ready=is_ready,
            build_stamp=str(build_stamp) if build_stamp is not None else None,
            bridge_version=str(client_version) if client_version is not None else None,
            metadata=meta_dict or None,
        )
        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "role": peer.role,
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
            "broadcast": asdict(broadcast) if broadcast is not None else None,
            "status": self.server.lease_manager.status(),
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id, "role": peer.role}

    def _handle_session_heartbeat(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        doc_uuid = data.get("document_uuid")
        doc_type = data.get("document_type")
        is_ready = data.get("is_ready")
        peer = self.server.lease_manager.heartbeat(
            client_id,
            document_uuid=str(doc_uuid) if doc_uuid is not None else None,
            document_type=str(doc_type) if doc_type is not None else None,
            is_ready=bool(is_ready) if is_ready is not None else None,
        )
        if data.get("pong"):
            peer = self.server.lease_manager.record_pong(client_id)

        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
        }
        if data.get("workbench_protocol") == 1:
            payload["workbench_command"] = self.server.panel_mailbox.poll(peer, data)
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id}

    def _handle_session_context(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        peer = self.server.lease_manager.update_peer_context(
            client_id,
            document_uuid=(
                str(data["document_uuid"]) if data.get("document_uuid") is not None else None
            ),
            document_type=(
                str(data["document_type"]) if data.get("document_type") is not None else None
            ),
            is_ready=bool(data["is_ready"]) if data.get("is_ready") is not None else None,
            background_job=(
                str(data["background_job"]) if data.get("background_job") is not None else None
            ),
            clear_background_job=bool(data.get("clear_background_job", False)),
        )
        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id}

    def _handle_session_disconnect(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        reason = str(data.get("reason") or "peer_disconnected")
        cancelled, broadcast = self.server.lease_manager.disconnect_peer(client_id, reason=reason)
        payload = {
            "ok": True,
            "disconnected": client_id,
            "cancelled_requests": [req.request_id for req in cancelled],
            "broadcast": asdict(broadcast) if broadcast is not None else None,
            "status": self.server.lease_manager.status(),
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "disconnected": client_id}

    def _handle_session_dispatch(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        request_id = str(data.get("request_id") or f"disp-{uuid.uuid4().hex[:12]}").strip()
        target_cid, target_doc = self._extract_routing_params(data)
        require_ready = bool(data.get("require_ready", True))
        allow_concurrent = bool(data.get("allow_concurrent", False))
        hold_lease = bool(data.get("hold_lease", False))

        dispatch = self.server.lease_manager.begin_request(
            request_id,
            target_client_id=target_cid,
            target_document_uuid=target_doc,
            require_ready=require_ready,
            allow_concurrent=allow_concurrent,
        )
        if not hold_lease:
            self.server.lease_manager.complete_request(
                dispatch.request_id,
                client_id=dispatch.client_id,
                lease_term=dispatch.lease_term,
                result={"dispatched": True},
            )

        payload = {
            "ok": True,
            "request_id": dispatch.request_id,
            "client_id": dispatch.client_id,
            "lease_term": dispatch.lease_term,
            "role": dispatch.role,
            "document_uuid": dispatch.document_uuid,
            "promoted": dispatch.promoted,
            "pending": hold_lease,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": dispatch.client_id, "lease_term": dispatch.lease_term}

    def _handle_session_complete(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        request_id = str(data.get("request_id") or "").strip()
        if not request_id:
            raise ValueError("Missing required field 'request_id'.")

        if data.get("mark_uncertain"):
            marked = self.server.lease_manager.mark_uncertain(request_id)
            payload = {"ok": True, "request_id": request_id, "marked_uncertain": marked}
            self._send_json(HTTPStatus.OK, payload)
            return payload

        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")
        if "lease_term" not in data:
            raise ValueError("Missing required field 'lease_term'.")
        lease_term = int(data["lease_term"])

        outcome = self.server.lease_manager.complete_request(
            request_id,
            client_id=client_id,
            lease_term=lease_term,
            result=data.get("result"),
        )
        payload = {
            "ok": outcome.accepted,
            "accepted": outcome.accepted,
            "request_id": outcome.request_id,
            "client_id": outcome.client_id,
            "lease_term": outcome.lease_term,
            "reason": outcome.reason,
            "cleared_uncertain": outcome.cleared_uncertain,
        }
        self._send_json(HTTPStatus.OK if outcome.accepted else HTTPStatus.CONFLICT, payload)
        return payload

    def _handle_inspect(self, body: bytes) -> dict[str, Any]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        header_refresh = (self.headers.get("X-Force-Refresh") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        routing_data: Mapping[str, Any] | None = None
        project_uuid: str | None = None
        raw_doc_uuid = (self.headers.get("X-EprjPhys-Document-Uuid") or "").strip()
        document_uuid: str | None = raw_doc_uuid or None
        project_name: str | None = None
        if ctype == "application/json":
            data = self._decode_json_object(body)
            routing_data = data
            sample = data.get("sample")
            if sample is not None:
                if sample != "builtin":
                    raise BridgeValidationError(
                        "Parameter 'sample' only accepts 'builtin'.",
                        error_code="INVALID_FILE",
                    )
                raw_bytes = demo_board_bytes()
                payload = _inspect_board_bytes(
                    self.server.board_cache,
                    raw_bytes,
                    "eprjphys_demo.epro2",
                    force_refresh=bool(data.get("force_refresh", header_refresh)),
                    return_path_cache=self.server.return_path_cache,
                    impedance_cache=self.server.impedance_cache,
                    layout_audit_cache=self.server.layout_audit_cache,
                    project_uuid=DEMO_PROJECT_KEY_SEED,
                    project_name=DEMO_PROJECT_NAME,
                    intent_text=demo_intent_text(),
                )
                payload["sample"] = {
                    "kind": "builtin",
                    "display_name": DEMO_PROJECT_NAME,
                    "export_filename": DEMO_BOARD_FILENAME,
                    "export_path": _export_demo_board_copy(raw_bytes),
                }
                payload["cached_boards"] = len(self.server.board_cache)
                payload["cached_analyses"] = len(self.server.analysis_cache)
                self._send_json(HTTPStatus.OK, payload)
                return payload
            raw_b64 = data.get("content_base64")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                raise BridgeValidationError(
                    "Missing required string field 'content_base64'.",
                    error_code="INVALID_FILE",
                )
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            cleaned_b64 = "".join(raw_b64.split())
            raw_bytes = base64.b64decode(cleaned_b64, validate=True)
            filename = (
                data.get("filename") if "filename" in data else self.headers.get("X-Filename")
            )
            force_refresh = bool(data.get("force_refresh", header_refresh))
            if isinstance(data.get("project_uuid"), str) and data["project_uuid"].strip():
                project_uuid = data["project_uuid"].strip()
            if isinstance(data.get("document_uuid"), str) and data["document_uuid"].strip():
                document_uuid = data["document_uuid"].strip()
            if isinstance(data.get("project_name"), str) and data["project_name"].strip():
                project_name = data["project_name"].strip()
        else:
            raw_bytes = body
            filename = self.headers.get("X-Filename") or "board.epro2"
            force_refresh = header_refresh

        restore_txid_raw = (routing_data or {}).get("restore_transaction_id")
        restore_txid = (
            restore_txid_raw.strip()
            if isinstance(restore_txid_raw, str) and restore_txid_raw.strip()
            else None
        )
        source = (routing_data or {}).get("editor_source")
        if not (document_uuid and project_uuid and isinstance(source, str)
                and source.strip() and is_loopback_host(self.client_address[0])):
            source = None
        with self._maybe_enforce_session_routing(routing_data):
            payload = _inspect_board_bytes(
                self.server.board_cache,
                raw_bytes,
                filename,
                force_refresh=force_refresh,
                defer_baseline=bool(routing_data and routing_data.get("defer_baseline")),
                return_path_cache=self.server.return_path_cache,
                impedance_cache=self.server.impedance_cache,
                layout_audit_cache=self.server.layout_audit_cache,
                project_uuid=project_uuid,
                document_uuid=document_uuid,
                project_name=project_name,
                restore_transaction_id=restore_txid,
                accepted_copper=(routing_data or {}).get("accepted_copper"),
                editor_text=source,
            )
        payload["cached_boards"] = len(self.server.board_cache)
        payload["cached_analyses"] = len(self.server.analysis_cache)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_board_scene_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        board_token = (query.get("board_token", [None])[0] or "").strip()
        if not board_token:
            raise BridgeValidationError("Missing required query parameter 'board_token'.")
        entry = self.server.board_cache.get(board_token)
        if entry is None:
            raise BoardTokenNotFoundError(
                f"Unknown or expired board_token: {board_token}. Call /api/v1/inspect first."
            )
        scene = entry.pcb_scene()
        payload: dict[str, Any] = {
            "ok": True,
            "board_token": entry.board_token,
            "scene": scene,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "board_token_prefix": entry.board_token[:12]}

    def _handle_topology_extract(self, body: bytes) -> tuple[dict[str, int], bool]:
        from eprjphys.adapters.topology import (
            merge_device_attributes,
            topology_sources,
            uploaded_sources,
        )
        from eprjphys.report.topology_report import (
            render_topology_csv,
            render_topology_markdown,
            render_topology_sealed_json,
        )

        data = self._decode_json_object(body)
        for key in ("board_token", "content_base64", "project_name", "filename", "domain",
                    "from_ref", "to_ref", "net_filter", "export_format"):
            if key in data and not isinstance(data[key], str):
                raise BridgeValidationError(f"Parameter '{key}' must be a string.")
        for key in ("include_power_in_query", "pass_series", "query_only"):
            if key in data and not isinstance(data[key], bool):
                raise BridgeValidationError(f"Parameter '{key}' must be a boolean.")
        hops = _parse_bounded_int(data.get("max_hops", 6), "max_hops", min_val=1, max_val=8)
        limit = _parse_bounded_int(data.get("limit", 20), "limit", min_val=1, max_val=200)
        token = data.get("board_token", "").strip()
        entry = self.server.board_cache.get(token) if token else None
        if token and entry is None:
            raise BoardTokenNotFoundError("Expired board_token. Call /api/v1/inspect first.")
        raw = None
        filename = entry.filename if entry else data.get("filename", "board.epro2")
        project = data.get("project_name") or (entry and entry.project_name) or Path(filename).stem
        board = entry.board if entry else None
        intent = entry.intent if entry else None
        if not entry and data.get("content_base64"):
            encoded = data["content_base64"].strip()
            if encoded.startswith("data:"):
                encoded = encoded.partition(",")[2]
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            if Path(filename).suffix.lower() not in {".esch2", ".json", ".eprj3"}:
                filename = _sanitize_upload_filename(filename)
        live = data.get("eda_netlist")
        if live is not None and not isinstance(live, (Mapping, str)):
            raise BridgeValidationError("Expected an EDA netlist object or JSON string.")
        pins = None
        if live:
            pins = (
                entry.live_pins(project, live)
                if entry
                else extract_pinout_from_eda_netlist(live, project_name=project)
            )
        if pins and not pins.components:
            pins = None
        if not (entry or raw or pins):
            raise BridgeValidationError("Provide board_token, content_base64 or eda_netlist.")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        # A token covers the original archive bytes. Live netlists and changed intent
        # invalidate the snapshot independently, without reparsing the PCB on each query.
        key = (
            vault_key_fingerprint(),
            token or hashlib.sha256(raw or b"").hexdigest(),
            filename,
            project,
            pins.content_hash if pins else "archive",
            hashlib.sha256(repr(intent).encode()).hexdigest(),
        )
        cache = self.server.topology_cache
        with self.server.topology_lock:
            snapshot = cache.get(key)
            if snapshot:
                cache.move_to_end(key)
        hit = snapshot is not None
        with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
            if snapshot is None:
                if raw:
                    archive, board = uploaded_sources(raw, filename)
                    pins = merge_device_attributes(pins, archive)
                    if board is not None:
                        self._resolve_performance_mode(data, board)
                if entry:
                    if (
                        Path(filename).suffix.lower()
                        in {".epro2", ".eprj3", ".zip", ".epru", ".epcb2"}
                        and (entry._sealed_raw is not None or entry.managed_board_path)
                    ):
                        if entry._sealed_raw is not None:
                            archive, board = uploaded_sources(
                                entry.raw_bytes, filename, document_uuid=entry.document_uuid,
                                cached_board=board,
                            )
                        else:
                            archive, board = topology_sources(
                                Path(entry.managed_board_path), document_uuid=entry.document_uuid,
                                cached_board=board,
                            )
                        archive = replace(archive, project_name=project)
                    else:
                        archive = entry.archive_pins(project)
                    pins = merge_device_attributes(pins, archive)
                if not pins or not pins.components:
                    raise BridgeValidationError("No component pins in this project.")
                snapshot = extract_board_topology(pins, board, intent)
                with self.server.topology_lock:
                    cache[key] = snapshot
                    if len(cache) > 8:
                        cache.popitem(last=False)

            topo = topology_view(
                snapshot, domain=data.get("domain", "all"), from_ref=data.get("from_ref", ""),
                to_ref=data.get("to_ref", ""), net_filter=data.get("net_filter", ""),
                max_hops=hops, limit=limit, pass_series=data.get("pass_series", True),
                include_power_in_query=data.get("include_power_in_query", False),
            )
            fmt = data.get("export_format")
            if fmt:
                renderers = {"md": render_topology_markdown, "csv": render_topology_csv,
                             "json": render_topology_sealed_json}
                if fmt not in renderers:
                    raise BridgeValidationError("Unsupported export format.")
                result = {"report": renderers[fmt](topo, surface="ext_ui")}
            elif data.get("query_only"):
                result = {"query_paths": [asdict(p) for p in topo.query_paths],
                          "content_hash": topo.content_hash}
            else:
                result = topo.to_canonical_dict()
        resp_payload: dict[str, Any] = {"ok": True, "cache_hit": hit, **result}
        _stamp_performance_metadata(resp_payload, perf_budget)
        self._send_json(HTTPStatus.OK, resp_payload)
        return topo.summary, hit

    def _handle_pinout_extract(
        self,
        body: bytes,
        query: dict[str, list[str]],
    ) -> dict[str, Any]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data: dict[str, Any] = {}
        raw_binary: bytes | None = None
        if ctype == "application/json":
            data = self._decode_json_object(body)
        elif body:
            raw_binary = body
            # Allow query-string slicing overrides for raw binary uploads
            for key in ("filename", "project_name", "net_class", "format"):
                val = query.get(key, [None])[0]
                if val is not None:
                    data[key] = val
            for key in ("designators", "nets", "pages"):
                val = query.get(key, [None])[0]
                if val is not None:
                    data[key] = [item.strip() for item in val.split(",") if item.strip()]
            if "offset" in query:
                data["offset"] = int(query["offset"][0])
            if "limit" in query:
                data["limit"] = int(query["limit"][0])
        else:
            raise BridgeValidationError(
                "Missing request body for /api/v1/pinout/extract.",
                error_code="INVALID_PARAM",
            )

        def _parse_str_seq(raw_val: Any, field_name: str) -> list[str] | None:
            if raw_val is None:
                return None
            if isinstance(raw_val, str):
                items = [s.strip() for s in raw_val.split(",") if s.strip()]
                return items or None
            if isinstance(raw_val, list):
                out: list[str] = []
                for item in raw_val:
                    if not isinstance(item, str):
                        raise BridgeValidationError(
                            f"Each item in '{field_name}' must be a string."
                        )
                    cleaned = item.strip()
                    if cleaned:
                        out.append(cleaned)
                return out or None
            raise BridgeValidationError(
                f"Parameter '{field_name}' must be a list of strings or comma-separated string."
            )

        project_name_raw = data.get("project_name")
        project_name = (
            project_name_raw.strip()
            if isinstance(project_name_raw, str) and project_name_raw.strip()
            else None
        )
        filename_raw = (
            data.get("filename") if "filename" in data else self.headers.get("X-Filename")
        )
        filename = (
            filename_raw.strip() if isinstance(filename_raw, str) and filename_raw.strip() else None
        )
        include_pcb_parity = bool(data.get("include_pcb_parity", True))
        include_unconnected = bool(data.get("include_unconnected", True))
        include_csv_full = bool(data.get("include_csv_full", False))

        designators = _parse_str_seq(data.get("designators"), "designators")
        nets = _parse_str_seq(data.get("nets"), "nets")
        pages = _parse_str_seq(data.get("pages"), "pages")
        net_class_raw = data.get("net_class")
        if net_class_raw is not None and not isinstance(net_class_raw, str):
            raise BridgeValidationError("Parameter 'net_class' must be a string.")
        net_class = (
            net_class_raw.strip()
            if isinstance(net_class_raw, str) and net_class_raw.strip()
            else None
        )
        fmt_raw = str(data.get("format") or "compact_json").strip().lower()
        fmt_val = "csv" if fmt_raw == "csv" else "compact_json"
        offset = (
            _parse_bounded_int(data["offset"], "offset", min_val=0, max_val=1_000_000)
            if data.get("offset") is not None
            else 0
        )
        limit = (
            _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=2000)
            if data.get("limit") is not None
            else 200
        )

        eda_netlist = data.get("eda_netlist")
        board_token_raw = data.get("board_token")
        content_b64 = data.get("content_base64")

        if eda_netlist is not None:
            if not isinstance(eda_netlist, (Mapping, str)):
                raise BridgeValidationError(
                    "Parameter 'eda_netlist' must be a JSON object or JSON string."
                )
            entry = (
                self.server.board_cache.get(board_token_raw.strip())
                if isinstance(board_token_raw, str) and board_token_raw.strip()
                else None
            )
            if entry:
                project = project_name or entry.project_name or Path(entry.filename).stem
                netlist = entry.live_pins(project, eda_netlist)
            else:
                netlist = extract_pinout_from_eda_netlist(
                    eda_netlist,
                    project_name=project_name or (Path(filename).stem if filename else "project"),
                )
        elif isinstance(board_token_raw, str) and board_token_raw.strip():
            tok = board_token_raw.strip()
            entry = self.server.board_cache.get(tok)
            if entry is None:
                raise BoardTokenNotFoundError(
                    f"Unknown or expired board_token: {tok}. Call /api/v1/inspect first."
                )
            resolved_proj = (
                project_name
                or entry.project_name
                or (Path(entry.filename).stem if entry.filename else "project")
            )
            if entry._sealed_raw is not None:
                netlist = entry.archive_pins(resolved_proj, parity=include_pcb_parity)
            elif entry.managed_board_path and Path(entry.managed_board_path).is_file():
                netlist = extract_project_pinout(
                    Path(entry.managed_board_path),
                    filename=entry.filename,
                    project_name=resolved_proj,
                    include_pcb_parity=include_pcb_parity,
                )
            else:
                comp_lookup = {c.refdes: c for c in entry.board.components}
                pad_pins: list[PinRecord] = []
                for pad in entry.board.pads:
                    if not pad.refdes or not pad.pin:
                        continue
                    comp = comp_lookup.get(pad.refdes)
                    pad_pins.append(
                        PinRecord(
                            designator=pad.refdes,
                            pin_number=pad.pin,
                            net=pad.net or "",
                            footprint=comp.footprint if comp else "",
                            value=comp.value if comp else "",
                        )
                    )
                netlist = build_project_pin_netlist(
                    pad_pins,
                    project_name=resolved_proj,
                    source_kind="pcb_pad_fallback",
                )
        elif isinstance(content_b64, str) and content_b64.strip():
            raw_b64 = content_b64
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            cleaned_b64 = "".join(raw_b64.split())
            try:
                decoded = base64.b64decode(cleaned_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise BridgeValidationError(
                    f"Invalid base64 payload in 'content_base64': {exc}",
                    error_code="INVALID_FILE",
                ) from exc
            netlist = extract_project_pinout(
                decoded,
                filename=filename or "board.epro2",
                project_name=project_name,
                include_pcb_parity=include_pcb_parity,
            )
        elif raw_binary is not None:
            netlist = extract_project_pinout(
                raw_binary,
                filename=filename or "board.epro2",
                project_name=project_name,
                include_pcb_parity=include_pcb_parity,
            )
        else:
            raise BridgeValidationError(
                "Provide one of 'eda_netlist', 'board_token', 'content_base64', or raw binary body."
            )

        sliced = slice_pinout(
            netlist,
            designators=designators,
            nets=nets,
            net_class=net_class,
            pages=pages,
            offset=offset,
            limit=limit,
            fmt=fmt_val,
            include_unconnected=include_unconnected,
        )
        payload: dict[str, Any] = {"ok": True, **sliced}
        if include_csv_full:
            payload["csv_full"] = netlist.to_csv()
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_ci_progress_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        if not self._check_vcs_loopback():
            return {"ok": False}
        job_id = (query.get("job_id", [None])[0] or "").strip()
        if not job_id:
            raise BridgeValidationError("Missing required query parameter 'job_id'.")
        with self.server._ci_jobs_lock:
            job = self.server.ci_jobs.get(job_id)
            if job is None or job.get("vault") != vault_key_fingerprint():
                self._send_error_json(
                    HTTPStatus.NOT_FOUND,
                    f"Unknown or expired CI job_id: {job_id}",
                    "NotFound",
                )
                return {"ok": False, "job_id": job_id}
            snapshot: dict[str, Any] = {
                "ok": True,
                "job_id": job["job_id"],
                "status": job["status"],
                # Preserve nested partial stages/findings/metrics as well as elapsed_ms and eta_ms.
                "progress": copy.deepcopy(job["progress"]),
                "report": job["report"],
                "provenance": job["provenance"],
                "error": job["error"],
            }
            if job.get("emitters") is not None:
                snapshot["emitters"] = job["emitters"]
        self._send_json(HTTPStatus.OK, snapshot)
        return {"ok": True, "job_id": job_id, "status": snapshot["status"]}

    def _start_progressive(self, kind, stages, compute):
        """Run a request in its own vault/budget context, not on the response socket."""
        server = self.server
        registry = server.progressive_jobs
        job = registry.create_job(kind, vault_key_fingerprint(), stages, threading.Event())
        job.owner = self._request_session_id()
        initial = job.tracker.snapshot_progress()
        initial["state"] = "running"
        labels = {
            "analyze": "物理分析",
            "scan-rails": "扫描电源轨",
            "gnd-return/scan": "扫描地回流",
            "stitch/coverage": "缝合覆盖检查",
            "stitch/plan": "规划缝合孔",
            "stitch/evaluate": "评估缝合方案",
            "gate/padcheck": "焊盘检查",
            "gate/dfm": "可制造性检查",
        }

        def execute():
            with job.lock:
                job.check()
                job.status = "running"
            with progressive_tracker_scope(job.tracker):
                final_meta = compute(job)
                registry.finish(job.job_id, final_meta, immutable=True)

        def run():
            # The POST collector is finalized as soon as the acknowledgement goes out.
            collector = TimingCollector(request_id=uuid.uuid4().hex, path=f"JOB {kind}")
            token = activate_timing_collector(collector)
            try:
                with server.track_active_request():
                    server.scheduler.run(
                        job.owner,
                        stages[-1].label_zh if kind.startswith("study/") else labels[kind],
                        execute,
                        "interactive",
                        job_id=job.scheduler_id,
                        cancel_event=job.cancel_event,
                    )
            except Exception as exc:
                # A cancelled task can unwind after its terminal entry has expired.
                with contextlib.suppress(KeyError):
                    if job.cancel_event.is_set() or str(exc) == "CANCELLED":
                        registry.cancel(job.job_id, job.vault)
                    else:
                        code = getattr(exc, "error_code", None)
                        if isinstance(exc, JobRejectedError):
                            code = str(exc)
                        elif isinstance(exc, BoardTokenNotFoundError):
                            code = "BOARD_TOKEN_NOT_FOUND"
                        # Keep synchronous error details and the runner's nested error.code.
                        error = translate_bridge_error(
                            exc, error_code=code, user_message=getattr(exc, "user_message", None)
                        )
                        error["code"] = error["error_code"]
                        registry.fail(job.job_id, error, immutable=True)
            finally:
                reset_timing_collector(token)

        context = contextvars.copy_context()
        thread = threading.Thread(
            target=context.run, args=(run,), daemon=True, name=f"progressive-{kind}"
        )
        try:
            thread.start()
        except RuntimeError:
            registry.fail(job.job_id, {"error_code": "THREAD_START_FAILED"})
            raise
        payload = dict(
            ok=True,
            progressive_job=True,
            job_id=job.job_id,
            kind=kind,
            status="running",
            seq=0,
            progress=initial,
        )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_job_progress(self, job_id, *, since_seq="0", cancel=False):
        if not isinstance(job_id, str) or not job_id.strip():
            raise BridgeValidationError("Missing job_id.")
        if not re.fullmatch(r"[0-9]{1,19}", since_seq):
            raise BridgeValidationError("Invalid since_seq.")
        registry = self.server.progressive_jobs
        try:
            if cancel:
                job = registry.cancel(job_id, vault_key_fingerprint())
                if job.status == "cancelled":
                    self.server.scheduler.cancel(job.owner, job.scheduler_id)
                payload = {"ok": True, "job_id": job_id, "status": job.status}
            else:
                payload = registry.poll(
                    job_id, vault_key_fingerprint(), int(since_seq), copy_payload=False
                )
        except KeyError:
            self._send_json(404, {"ok": False, "error_code": "JOB_NOT_FOUND"})
            return {"ok": False}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "status": payload["status"]}

    def _analysis_stage_hits(self, entry, data, dx_mm, budget):
        hits = set()
        cap = max(500_000, budget.max_grid_cells) if budget else 500_000
        with entry._grid_lock:
            if (dx_mm, cap) in entry.discretizations:
                hits.add("grid_roles")
        if data.get("force_refresh") or data.get("skip_board_audits"):
            return hits
        geometry = entry.geometry_hash
        rp_key = f"{geometry}:perf" if budget else geometry
        if self.server.return_path_cache.get(rp_key) is not None:
            hits.add("return_path")
        if not data.get("rule_overrides") and self.server.impedance_cache.get(geometry) is not None:
            hits.add("impedance")
        board = entry.board
        if entry.intent.stackup_preset:
            board = apply_stackup_preset(board, entry.intent.stackup_preset)
        limits = _extract_layout_limit_overrides(data) or {}
        if (
            self.server.layout_audit_cache.get(
                geometry,
                _layout_input_hash(board, entry.intent),
                canonical_json_fingerprint(limits),
            )
            is not None
        ):
            hits.add("layout_audit")
        return hits

    def _handle_analyze(self, body: bytes) -> dict[str, Any]:
        if not body:
            raise BridgeValidationError("Missing JSON request body for /api/v1/analyze.")
        data = self._decode_json_object(body)
        use_worker = bool(data.get("use_worker", self.server.enable_worker_isolation))
        coalesce = bool(data.get("coalesce", False))
        use_cache = bool(data.get("use_cache", False))
        cached_board = self.server.board_cache.get(str(data.get("board_token", "")))
        try:
            dx_for_gate = float(data.get("dx_mm", 0.5))
            if not math.isfinite(dx_for_gate) or dx_for_gate <= 0.0:
                dx_for_gate = 0.5
        except (TypeError, ValueError):
            dx_for_gate = 0.5
        perf_enabled, perf_ratio = self._resolve_performance_mode(
            data,
            cached_board.board if cached_board is not None else None,
            dx_mm=dx_for_gate,
        )

        def _run_analysis(*, probe=False, stream=None, worker_preview=False):
            if use_worker and not probe:
                worker_data = (
                    {**data, "coupled": False, "skip_board_audits": True}
                    if worker_preview
                    else data
                )
                return (
                    _analyze_cached_board_via_worker(
                        self.server.board_cache,
                        worker_data,
                        solver_runner=self.server.solver_runner,
                        impedance_cache=self.server.impedance_cache,
                        layout_audit_cache=self.server.layout_audit_cache,
                    ),
                    {},
                )
            return _analyze_cached_board_with_headers(
                self.server.board_cache,
                data,
                analysis_cache=None if use_worker else self.server.analysis_cache,
                probe_only=probe,
                stream=stream,
                return_path_cache=self.server.return_path_cache,
                impedance_cache=self.server.impedance_cache,
                layout_audit_cache=self.server.layout_audit_cache,
                solve_semaphore=self.server.solve_semaphore,
                key_lock_getter=self.server.get_key_lock,
                seal=False,
            )

        coord_key: str | None = None
        if coalesce or use_cache:
            key_spec = {
                k: v
                for k, v in data.items()
                if k not in {"coalesce", "use_cache", "target_client_id", "target_document_uuid"}
            }
            key_spec["use_worker"] = use_worker
            key_spec["performance_mode"] = perf_enabled
            if cached_board is not None:
                key_spec["resolved_intent"] = cached_board.intent.to_compact_dict()
                key_spec["layout_v1"] = _layout_input_hash(cached_board.board, cached_board.intent)
            coord_key = f"analyze:{vault_key_fingerprint()}:{canonical_json_fingerprint(key_spec)}"

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            progressive = data.get("progressive") is True
            if progressive and use_worker and data.get("worker_timeout_ms") is not None:
                validate_worker_timeout_ms(data["worker_timeout_ms"], **(
                    {"max_timeout_ms": perf_budget.worker_timeout_ms} if perf_budget else {}
                ))
            # Resolve completed results before taking a queue slot or solve permit.
            payload, timing_headers = {}, {}
            if progressive or (not use_worker and not data.get("force_refresh")):
                payload, timing_headers = _run_analysis(probe=True)
            if progressive:
                entry = self._require_cached_entry(data.get("board_token"))
                if use_worker:
                    # Isolated workers return a different, already sliced schema.
                    # Never supply a worker response from a non-isolated solve.
                    worker_inputs = {
                        "isolated": CACHE_SCHEMA_VERSION,
                        "geometry_hash": entry.geometry_hash,
                        "intent": entry.intent,
                        "draft": entry.draft_intent,
                        "extras": entry.extra_rail_fields,
                        "grid_limit": perf_budget.max_grid_cells if perf_budget else None,
                        "request": {
                            k: v
                            for k, v in data.items()
                            if k
                            not in {
                                "force_refresh",
                                "coalesce",
                                "use_cache",
                                "worker_timeout_ms",
                                "target_client_id",
                                "target_document_uuid",
                            }
                        },
                    }
                    worker_key = hashlib.sha256(dumps_canonical(worker_inputs).encode()).hexdigest()
                    if not data.get("force_refresh"):
                        hit, source = self.server.analysis_cache.get(worker_key)
                        if hit is not None:
                            payload = dict(hit["payload"])
                            payload["cache"] = dict(
                                hit=True, source=source, cache_key=worker_key[:16]
                            )
                            payload["summary"] = dict(payload["summary"], cache_hit=True)
                            payload["provenance"] = dict(
                                payload["provenance"],
                                source=_provenance_source(source),
                                revision=_analysis_revision(data),
                            )
                if not payload:
                    stages = job_stages(
                        "analyze",
                        entry.board,
                        dx_mm=dx_for_gate,
                        budget=perf_budget,
                        cache_hits=self._analysis_stage_hits(entry, data, dx_for_gate, perf_budget),
                        coupled=bool(data.get("coupled")),
                        include_loop_gnd=bool(data.get("include_loop_gnd")),
                        roi_zoom=bool(data.get("roi_zoom"))
                        or str(data.get("roi_bc_mode")).strip() == "schur",
                        skip_return_path=bool(data.get("skip_return_path")),
                        skip_board_audits=bool(data.get("skip_board_audits")),
                    )

                    def _compute(job):
                        stream = _AnalysisStream(job, int(data.get("top_n", 10)), entry=entry)
                        if use_worker:
                            # Never silently downgrade an isolated solve to in-process.
                            with self.server.solve_semaphore:
                                stream.begin("grid_roles")
                                if data.get("coupled"):
                                    cold, _ = _run_analysis(worker_preview=True)
                                    # Only the preview suppressed board audits. A
                                    # shallow summary merge cannot later delete keys.
                                    if not data.get("skip_board_audits"):
                                        cold["summary"].pop("board_audits_deferred", None)
                                    for name in (
                                        "grid_roles",
                                        "dc_ir_vias",
                                        "safe_current_envelope",
                                    ):
                                        stream.publish(name, cold)
                                    stream.begin("thermal_coupled")
                                result, _ = _run_analysis()
                            job.check()
                            self.server.analysis_cache.put(
                                worker_key,
                                _analysis_cache_record(
                                    entry, worker_key, dict(result), result["summary"]["elapsed_ms"]
                                ),
                            )
                        else:
                            result, _ = _run_analysis(stream=stream)
                        result["cached_boards"] = len(self.server.board_cache)
                        result["cached_analyses"] = len(self.server.analysis_cache)
                        _stamp_performance_metadata(result, perf_budget)
                        return stream.finish(self._seal_power_result(result))

                    return self._start_progressive("analyze", stages, _compute)
                payload["status"] = "done"
            elif not payload:
                payload, timing_headers = self.server.scheduler.run(
                    self._request_session_id(),
                    "物理分析",
                    lambda: self.server.coordinator.execute(
                        coord_key,
                        _run_analysis,
                        # The main solver already has a TTL-aware result cache. Replaying
                        # whole HTTP responses would reset the TTL and stale their source.
                        use_cache=use_worker and use_cache and not data.get("force_refresh", False),
                        ttl_ms=int(min(self.server.cache_ttl_seconds, 1e12) * 1000),
                    ),
                    "interactive",
                    coord_key
                    or blind_cache_id(current_vault_key(), hashlib.sha256(body).hexdigest()),
                )
        payload["cached_boards"] = len(self.server.board_cache)
        payload["cached_analyses"] = len(self.server.analysis_cache)
        _stamp_performance_metadata(payload, perf_budget)
        payload = self._seal_power_result(payload)
        self._send_json(HTTPStatus.OK, payload, extra_headers=timing_headers or None)
        return payload

    def _seal_power_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        return seal_structured_dict(
            payload,
            build_watermark_payload(
                surface="ext_ui",
                install_fp=self.server.telemetry_tracker.config.install_fp,
                build_stamp=self.server.build_info.get("build_stamp", ""),
            ),
        )

    def _solver_cache_options(self, fn, *, clear=False, force_refresh=False) -> dict[str, Any]:
        """Forward only supported keywords; a solver TypeError is not a signature probe."""
        options = {"cache_dir": self.server.cache_dir}
        if not clear:
            options["ttl_seconds"] = self.server.cache_ttl_seconds
            options["force_refresh"] = force_refresh
        parameters = inspect.signature(fn).parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
            return options
        return {k: v for k, v in options.items() if k in parameters}

    def _handle_cache_clear(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)

        board_token = data.get("board_token")
        geometry_hash = data.get("geometry_hash")
        clear_boards = bool(data.get("clear_boards", False))

        if board_token is not None and not isinstance(board_token, str):
            raise BridgeValidationError("Parameter 'board_token' must be a string.")
        if geometry_hash is not None and not isinstance(geometry_hash, str):
            raise BridgeValidationError("Parameter 'geometry_hash' must be a string.")

        tok_clean = (
            board_token.strip() if isinstance(board_token, str) and board_token.strip() else None
        )
        gh_clean = (
            geometry_hash.strip()
            if isinstance(geometry_hash, str) and geometry_hash.strip()
            else None
        )

        if (
            data.get("clear_workspaces") is True
            and not tok_clean
            and (board_token is not None or geometry_hash is not None)
        ):
            raise BridgeValidationError("Workspace removal requires board_token or no filter")
        entry = self.server.board_cache.get(tok_clean) if tok_clean else None
        if gh_clean is None and entry is not None and entry.geometry_hash:
            gh_clean = entry.geometry_hash

        if tok_clean or not gh_clean:
            self.server.result_pages.clear(vault_key_fingerprint(), tok_clean)
        with self.server.topology_lock:
            for key in list(self.server.topology_cache):
                if key[0] == vault_key_fingerprint() and (not tok_clean or key[1] == tok_clean):
                    del self.server.topology_cache[key]
        cleared_workspaces = 0
        preserved_workspaces = 0
        if data.get("clear_workspaces") is True:
            with _MANAGED_WORKSPACE_LOCK:
                for path, owner in _managed_dirs():
                    if owner == vault_key_fingerprint() and (
                        not tok_clean or (entry and str(path) == entry.managed_workspace_root)
                    ):
                        if _has_managed_history(path):
                            preserved_workspaces += 1
                            continue
                        _remove_managed_workspace(path)
                        cleared_workspaces += 1
        self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
        cleared_analyses = self.server.analysis_cache.clear(
            geometry_hash=gh_clean,
            board_token=tok_clean,
        )
        if tok_clean is None and gh_clean is None:
            cleared_rp = self.server.return_path_cache.clear()
            cleared_imp = self.server.impedance_cache.clear()
            cleared_layout = self.server.layout_audit_cache.clear()
        elif gh_clean is not None:
            cleared_rp = self.server.return_path_cache.clear(gh_clean)
            cleared_imp = self.server.impedance_cache.clear(gh_clean)
            cleared_layout = self.server.layout_audit_cache.clear(gh_clean)
        else:
            cleared_rp = 0
            cleared_imp = 0
            # An unknown token must not evict unrelated boards.
            cleared_layout = 0

        cleared_boards = 0
        if clear_boards:
            cleared_boards = self.server.board_cache.clear(
                board_token=tok_clean,
                geometry_hash=gh_clean,
            )
        else:
            # Never hold the global board lock while waiting on a running preview.
            matching = []
            with self.server.board_cache._lock:
                for b_entry in self.server.board_cache._entries.values():
                    if b_entry.vault_fingerprint != vault_key_fingerprint():
                        continue
                    if tok_clean is not None and b_entry.board_token != tok_clean:
                        continue
                    if gh_clean is not None and b_entry.geometry_hash != gh_clean:
                        continue
                    matching.append(b_entry)
            for b_entry in matching:
                b_entry.clear_operators()
        if gh_clean is not None or tok_clean is None:
            import eprjphys.server.board_studies as board_studies

            clear_gnd_scan_cache(
                gh_clean, **self._solver_cache_options(clear_gnd_scan_cache, clear=True)
            )
            clear_studies = getattr(board_studies, "clear_board_study_cache", None)
            if clear_studies is not None:
                clear_studies(gh_clean, **self._solver_cache_options(clear_studies, clear=True))

        payload = {
            "ok": True,
            "cleared_analyses": cleared_analyses,
            "cleared_workspaces": cleared_workspaces,
            "preserved_workspaces": preserved_workspaces,
            "cleared_boards": cleared_boards,
            "cleared_return_paths": cleared_rp,
            "cleared_impedance": cleared_imp,
            "cleared_layout_audits": cleared_layout,
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
        }
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _send_large_project_confirm_required(
        self, exc: LargeProjectConfirmRequiredError
    ) -> None:
        self._send_json(
            HTTPStatus.CONFLICT,
            {
                "ok": False,
                "error_code": "LARGE_PROJECT_CONFIRM_REQUIRED",
                "user_title": "大型工程需二次确认",
                "user_message": "当前为大型工程，请确认开启性能模式或暂缓求解。",
                "large_project": exc.large_project,
                "host_perf_profile": exc.host_perf_profile,
            },
        )

    def _resolve_performance_mode(
        self,
        data: Mapping[str, Any],
        board: BoardGeometry | None = None,
        *,
        dx_mm: float = 0.5,
    ) -> tuple[bool, float]:
        return _resolve_performance_mode(data, board, dx_mm=dx_mm)

    def _require_cached_entry(
        self, token_raw: Any, *, field_name: str = "board_token"
    ) -> CachedBoardEntry:
        if token_raw is not None and not isinstance(token_raw, str):
            raise BridgeValidationError(f"Parameter '{field_name}' must be a string.")
        token = (token_raw or "").strip()
        if not token:
            raise BridgeValidationError(f"Missing required field '{field_name}'.")
        entry = self.server.board_cache.get(token)
        if entry is None:
            raise BoardTokenNotFoundError(
                f"Unknown or evicted {field_name} '{token}'. Re-run /api/v1/inspect."
            )
        return entry

    def _decode_base64_board_entry(
        self, data: Mapping[str, Any], before: CachedBoardEntry | None
    ) -> CachedBoardEntry:
        raw_b64 = data.get("content_base64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise BridgeValidationError(
                "Missing required 'board_token' or 'content_base64'.",
                error_code="INVALID_FILE",
            )
        if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        raw_bytes = base64.b64decode("".join(raw_b64.split()), validate=True)
        filename = data.get("filename") or self.headers.get("X-Filename") or "board.epro2"
        inspected = _inspect_board_bytes(
            self.server.board_cache,
            raw_bytes,
            filename,
            force_refresh=True,
            project_uuid=_vcs_opt_str(data, "project_uuid")
            or (before.project_uuid if before else None),
            document_uuid=_vcs_opt_str(data, "document_uuid")
            or (before.document_uuid if before else None),
            project_name=_vcs_opt_str(data, "project_name")
            or (before.project_name if before else None),
            return_path_cache=self.server.return_path_cache,
            impedance_cache=self.server.impedance_cache,
            layout_audit_cache=self.server.layout_audit_cache,
        )
        return self._require_cached_entry(inspected["board_token"])

    def _handle_result_page(self, data):
        token = _vcs_opt_str(data, "board_token")
        if token:
            self._require_cached_entry(token)
        kind = _vcs_opt_str(data, "kind")
        key = _vcs_opt_str(data, "page_id")
        index = data.get("index")
        if kind not in {"channel", "padcheck", "dfm"} or not key or type(index) is not int:
            raise BridgeValidationError("Invalid result page.")
        with self._maybe_enforce_session_routing(data):
            try:
                page = self.server.result_pages.read(
                    vault_key_fingerprint(),
                    token,
                    kind,
                    key,
                    index,
                    session=self._request_session_id(),
                )
            except (KeyError, IndexError) as exc:
                raise BridgeValidationError("结果页已过期或不存在，请重新运行检查。") from exc
        self._send_json(
            HTTPStatus.OK,
            self._seal_gate_payload(
                dict(ok=True, kind=kind, board_token=token, page_id=key, index=index, items=page)
            ),
        )

    def _handle_thermal(self, body):
        from .thermal_study import thermal_catalog, thermal_trial

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        with self._maybe_enforce_session_routing(data), self.server.solve_semaphore:
            if data.get("catalog") is True:
                cat_kwargs: dict[str, Any] = {}
                if (
                    entry._pins is not None
                    and "pinout" in inspect.signature(thermal_catalog).parameters
                ):
                    cat_kwargs["pinout"] = entry._pins
                return dict(
                    ok=True,
                    board_token=entry.board_token,
                    **thermal_catalog(board, **cat_kwargs),
                )
            dc = None
            if data.get("joule") is True:
                if not data.get("net") or data.get("current_a") is None:
                    raise BridgeValidationError("计入焦耳热需要指定网络和实际负载电流。")
                net, sources, sinks, voltage, current = _resolve_cached_rail_inputs(entry, data)
                opts = _extract_phase3_request_options(entry, data, net)
                dc = dict(net=net, source_refs=sources, sink_refs=sinks, v_source=voltage,
                          total_current_a=current, sink_currents=opts["sink_currents"],
                          sink_weights=opts["sink_weights"])
            try:
                result = thermal_trial(board, data, entry.power_grid, dc)
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            return dict(ok=True, board_token=entry.board_token, **result)

    def _handle_board_study(self, body, action):
        from eprjphys.solvers.board_studies import study_stages

        from .board_studies import study_payload

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)
        cfg = data.get("config", data)
        if cfg is data:
            cfg = {k: v for k, v in data.items() if k not in {"progressive", "lazy_lanes"}}
        args = (entry.board, entry.intent, action, cfg, "ext_ui")
        options = self._solver_cache_options(
            study_payload, force_refresh=bool(data.get("force_refresh", False))
        )

        if action in {"channel", "waveform"} and data.get("lazy_lanes") is True:

            def summarize(result):
                return self.server.result_pages.channel(
                    vault_key_fingerprint(),
                    entry.board_token,
                    result,
                    session=self._request_session_id(),
                )

            options["project"] = summarize

        def solve(job=None):
            def schedule(resolve, key=None):
                def run():
                    semaphore = self.server.solve_semaphore
                    while not semaphore.acquire(timeout=0.1):
                        if job:
                            job.check()
                    try:
                        if job:
                            job.start(stages[0].id)
                        with (
                            entry.mountings.scope(entry.board),
                            entry.channels.scope(entry.board),
                            entry.layout_review.scope(entry.board),
                        ):
                            return resolve()
                    finally:
                        semaphore.release()

                # A progressive request already owns a scheduler slot. Re-entering
                # the queue here can deadlock when only one slot is available.
                if job:
                    return run()
                return self.server.scheduler.run(
                    self._request_session_id(), action, run, "interactive", key=key
                )

            try:
                if "schedule" in inspect.signature(study_payload).parameters:
                    result = study_payload(
                        *args, schedule=schedule, geometry_hash=entry.geometry_hash, **options
                    )
                else:
                    result = schedule(lambda: study_payload(*args, **options))
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            if job:
                job.check()
            resp = dict(result, board_token=entry.board_token)
            _stamp_performance_metadata(resp, perf_budget)
            return resp

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            if data.get("progressive") is True and action != "readiness":
                stages = study_stages(action)
                return self._start_progressive("study/" + action, stages, solve)
            resp = solve()
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_impedance(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        rules = (
            data.get("rule_overrides")
            if isinstance(data.get("rule_overrides"), Mapping)
            else {}
        )

        raw_nets = data.get("nets")
        nets: list[str] | None = None
        if raw_nets is not None:
            if not isinstance(raw_nets, list):
                raise BridgeValidationError("Parameter 'nets' must be a list of net names.")
            nets = []
            for item in raw_nets:
                if not isinstance(item, str):
                    raise BridgeValidationError("Each entry in 'nets' must be a string.")
                cleaned = item.strip()
                if cleaned:
                    nets.append(cleaned)

        default_er = _parse_finite_float(
            data.get("default_er", rules.get("default_er", DEFAULT_IMPEDANCE_ER)),
            "default_er",
            min_val=1.0,
            max_val=100.0,
        )
        se_target_ohm = _parse_finite_float(
            data.get("se_target_ohm", rules.get("se_target_ohm", DEFAULT_SE_TARGET_OHM)),
            "se_target_ohm",
            min_val=0.0,
            max_val=1000.0,
            exclusive_min=True,
        )
        raw_dp_target = data.get("dp_target_ohm", rules.get("dp_target_ohm"))
        dp_target_ohm = (
            _parse_finite_float(
                raw_dp_target,
                "dp_target_ohm",
                min_val=0.0,
                max_val=1000.0,
                exclusive_min=True,
            )
            if raw_dp_target is not None
            else None
        )
        dp_override_protocol = bool(
            data.get("dp_override_protocol", rules.get("dp_override_protocol", False))
        )
        tolerance_pct = _parse_finite_float(
            data.get("tolerance_pct", rules.get("tolerance_pct", DEFAULT_IMPEDANCE_TOL_PCT)),
            "tolerance_pct",
            min_val=0.0,
            max_val=100.0,
            exclusive_min=True,
        )
        max_skew_ps = _parse_finite_float(
            data.get("max_skew_ps", rules.get("max_skew_ps", DEFAULT_MAX_SKEW_PS)),
            "max_skew_ps",
            min_val=0.0,
            max_val=100_000.0,
        )
        include_soldermask = bool(
            data.get("include_soldermask", rules.get("include_soldermask", True))
        )
        detect_cpwg = bool(data.get("detect_cpwg", rules.get("detect_cpwg", True)))
        top_n = _parse_bounded_int(
            data.get("top_n", DEFAULT_IMPEDANCE_TOP_N),
            "top_n",
            min_val=MIN_TOP_N,
            max_val=MAX_TOP_N,
        )
        force_refresh = bool(data.get("force_refresh", False))

        geometry_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
        entry.geometry_hash = geometry_hash
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            report, cache_hit = _scan_board_impedance_cached(
                entry.board,
                geometry_hash,
                impedance_cache=self.server.impedance_cache,
                nets=nets,
                default_er=default_er,
                se_target_ohm=se_target_ohm,
                dp_target_ohm=dp_target_ohm,
                dp_override_protocol=dp_override_protocol,
                tolerance_pct=tolerance_pct,
                max_skew_ps=max_skew_ps,
                include_soldermask=include_soldermask,
                detect_cpwg=detect_cpwg,
                top_n=top_n,
                force_refresh=force_refresh,
                schedule=lambda solve: self.server.scheduler.run(
                    self._request_session_id(), "impedance", solve, "interactive"
                ),
            )

        summary = _serialize_impedance_summary(report, top_n=top_n)
        payload = {
            "ok": True,
            "board_token": entry.board_token,
            "geometry_hash": geometry_hash,
            "board_name": report.board_name,
            "cache_hit": cache_hit,
            **summary,
        }
        _stamp_performance_metadata(payload, perf_budget)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_gnd_return_identify(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        raw_gnd = data.get("gnd_net")
        gnd_net = str(raw_gnd).strip() if isinstance(raw_gnd, str) and raw_gnd.strip() else None

        enabled, ratio = self._resolve_performance_mode(data, entry.board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(enabled, ratio=ratio),
            entry.mountings.scope(entry.board),
        ):
            ident = identify_board_gnd_noise(
                entry.board,
                surface="ext_ui",
                gnd_net=gnd_net,
                intent=entry.intent,
                pinout=entry._pins,
                preview=data.get("preview") is True,
                port_cache=entry.port_cache,
                _geometry_hash=entry.geometry_hash,
            )

        payload = {
            "ok": True,
            "board_token": entry.board_token,
            **ident,
        }
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_integrity(self, body):
        from eprjphys.pipeline import preview_autofill, preview_hydrate, run_integrity

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        action = data.get("action")
        files = data.get("files")
        is_autofill = action == "autofill" or (
            action == "hydrate" and (files is None or files == [])
        )
        is_hydrate = action == "hydrate" and not is_autofill
        perf_enabled, perf_ratio = (
            (False, PERFORMANCE_MODE_RATIO)
            if (is_hydrate or is_autofill)
            else self._resolve_performance_mode(data, entry.board)
        )
        with (
            self._maybe_enforce_session_routing(data),
            self.server.solve_semaphore,
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            if is_autofill:
                result = preview_autofill(
                    entry.board,
                    intent=entry.intent,
                    edits=data.get("intent"),
                    config=data.get("config"),
                    pinout=entry._pins,
                    draft_intent=entry.draft_intent,
                )
            elif is_hydrate:
                result = preview_hydrate(files, entry.intent, data.get("intent"))
            else:
                result = run_integrity(
                    entry.board, action, intent=entry.intent, config=data.get("config")
                )
        result["board_token"] = entry.board_token
        if isinstance(result, dict):
            _stamp_performance_metadata(result, perf_budget)
        self._send_json(HTTPStatus.OK, result)
        return result

    def _handle_stitch_map(self, data):
        import base64
        import zlib

        entry = self._require_cached_entry(data.get("board_token"))
        index = data.get("index")
        with entry.study_lock:
            maps = entry.stitch_fields.get(str(data.get("map_id"))) or ()
        if type(index) is not int or not 0 <= index < len(maps):
            raise BridgeValidationError("覆盖图已失效，请重新检查覆盖。")
        raw = zlib.decompress(maps[index])
        self._send_json(HTTPStatus.OK, dict(ok=True, data=base64.b64encode(raw).decode("ascii")))

    def _handle_stitch(self, data, action):
        import zlib

        from eprjphys.pipeline import run_remedy_stitch, run_signal_coverage
        from eprjphys.solvers.stitch_progress import stitch_stages

        entry = self._require_cached_entry(data.get("board_token"))
        plan = action == "plan"
        review = action == "evaluate"
        allowed = {
            "pixel_mm",
            "ground_mm",
            "power_mm",
            "target_distance_mm",
            "f_max_mhz",
            "rise_time_ns",
            "nets",
            "ground_nets",
            "scope",
        }
        allowed.update(
            {"steps", "with_physics", "power_scope", "use_hotspots"}
            if plan
            else {"include_fields", "coverage_scope"}
        )
        options = {k: data[k] for k in allowed if data.get(k) is not None}
        rule_overrides = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), Mapping) else None
        )
        if plan and rule_overrides:
            stitch_float_map = {
                "min_via_drill_mm": "min_via_drill_mm",
                "min_via_pad_mm": "min_via_pad_mm",
                "clearance_mm": "clearance_mm",
                "hole_clearance_mm": "hole_clearance_mm",
                "stitch_via_drill_mm": "default_via_drill_mm",
                "stitch_via_pad_mm": "default_via_pad_mm",
                "default_via_drill_mm": "default_via_drill_mm",
                "default_via_pad_mm": "default_via_pad_mm",
                "default_trace_width_mm": "default_trace_width_mm",
                "min_trace_width_mm": "min_trace_width_mm",
                "max_trace_width_mm": "max_trace_width_mm",
                "j_error_a_mm2": "j_error_a_mm2",
                "via_target_temp_rise_c": "via_target_temp_rise_c",
            }
            for src_k, dst_k in stitch_float_map.items():
                raw_v = rule_overrides.get(src_k)
                if raw_v is not None and dst_k not in options:
                    with contextlib.suppress(TypeError, ValueError):
                        fv = float(raw_v)
                        if math.isfinite(fv) and fv > 0.0:
                            options[dst_k] = fv
            if rule_overrides.get("via_warn_util_pct") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    fv = float(rule_overrides["via_warn_util_pct"])
                    if math.isfinite(fv) and fv > 0.0:
                        options["via_warn_utilization"] = fv / 100.0
            if rule_overrides.get("max_patches_per_kind") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    iv = int(rule_overrides["max_patches_per_kind"])
                    if iv > 0:
                        options["max_patches_per_kind"] = iv
        if data.get("apply"):
            raise ValueError("Write through the native extension command group")
        for key in ("nets", "ground_nets"):
            if key in options and (
                not isinstance(options[key], list)
                or not all(isinstance(n, str) for n in options[key])
            ):
                raise BridgeValidationError(f"Expected an array of names for {key}")
        steps = options.get("steps", ("pad", "power", "return", "ground"))
        if review:
            with entry.study_lock:
                snapshot = entry.stitch_previews.get(str(data.get("preview_id")))
            if snapshot is None:
                raise BridgeValidationError("方案已失效，请重新规划。")
            steps = [step for step, _ in snapshot.batches]
            options = dict(with_physics=True, review_preview=snapshot)
        if not isinstance(steps, (str, list, tuple)):
            raise BridgeValidationError("Invalid stitching steps")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)
        progressive = data.get("progressive") is True

        def solve(job=None):
            fields, previews = [], []

            def store_map(raw):
                fields.append(zlib.compress(raw, level=1))
                return {"index": len(fields) - 1}

            semaphore = self.server.solve_semaphore
            while not semaphore.acquire(timeout=0.1):
                if job:
                    job.check()
            try:
                if job:
                    job.check()
                if plan or review:
                    result = run_remedy_stitch(
                        entry.board,
                        surface="ext_ui",
                        intent=entry.intent,
                        capture_preview=previews.append if plan else None,
                        **options,
                    )
                else:
                    result = run_signal_coverage(
                        entry.board,
                        surface="ext_ui",
                        store_map=store_map if data.get("lazy_maps") is True else None,
                        **options,
                    )
                if job:
                    job.check()
                payload = {"board_token": entry.board_token, **result}
                with entry.study_lock:
                    for name, cache, value in (
                        ("map_id", entry.stitch_fields, fields),
                        ("preview_id", entry.stitch_previews, previews[0] if previews else None),
                    ):
                        if value:
                            token = uuid.uuid4().hex
                            cache[token] = value
                            payload[name] = token
                            while len(cache) > (2 if name == "map_id" else 4):
                                cache.popitem(last=False)
                _stamp_performance_metadata(payload, perf_budget)
                return payload
            finally:
                semaphore.release()

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            if progressive:
                specs = stitch_stages(
                    action,
                    steps,
                    options.get("with_physics"),
                    options.get("use_hotspots"),
                    options.get("coverage_scope", "all"),
                )
                self._start_progressive("stitch/" + action, specs, solve)
                return {"progressive": True}
            payload = solve()
        self._send_json(HTTPStatus.OK, payload)
        return dict(
            layers_bucket=bucket_count(len(entry.board.copper_layers())),
            vias_bucket=bucket_count(len(entry.board.vias)),
            steps_mask=payload.get("steps_mask", 0),
        )

    def _handle_gnd_return_scan(self, data: dict[str, Any]) -> dict[str, Any]:
        entry = self._require_cached_entry(data.get("board_token"))
        force_refresh = bool(data.get("force_refresh", False))
        progressive = data.get("progressive") is True
        # Use the actual GND lattice pitch for the large-project confirmation.
        dx_for_gate = 0.5
        if progressive:
            dx_for_gate = _parse_finite_float(data.get("dx_mm", 1.5), "dx_mm", min_val=1e-12)
            dx_for_gate = min(5.0, max(0.1, dx_for_gate))
        perf_enabled, perf_ratio = self._resolve_performance_mode(
            data, entry.board, dx_mm=dx_for_gate
        )

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            try:
                cfg = parse_gnd_scan_config(data)
            except (TypeError, OverflowError, ValueError) as exc:
                raise BridgeValidationError(str(exc)) from exc

            def _response(result):
                payload = {"ok": True, "board_token": entry.board_token, **result}
                _stamp_performance_metadata(payload, perf_budget)
                return self.server.decouple_gnd_scan_payload(
                    payload, cursor_freq_hz=cfg.cursor_freq_hz
                )

            def _solve(job=None):
                with self.server.solve_semaphore, entry.mountings.scope(entry.board):
                    if job is not None:
                        job.start("mesh_ports", "读取地回流网格与端口")
                    grid = entry.get_discretization(cfg.dx_mm, cfg.max_ac_cells)
                    if job is not None:
                        job.check()
                    if job is not None and not HAS_PROGRESSIVE_CORE:
                        job.tracker.finish_stage("mesh_ports")
                        job.start("freq_batch", f"正在求解地回流频响（{cfg.n_points} 个频点）")
                    result = run_gnd_noise_scan(
                        entry.board,
                        port_cache=entry.port_cache,
                        _geometry_hash=entry.geometry_hash,
                        discretization=grid,
                        surface="ext_ui",
                        config=cfg,
                        intent=entry.intent,
                        pinout=entry._pins,
                        **self._solver_cache_options(
                            run_gnd_noise_scan, force_refresh=force_refresh
                        ),
                    )
                payload = _response(result)
                if job is not None:
                    if not HAS_PROGRESSIVE_CORE:
                        job.tracker.finish_stage("freq_batch")
                    job.start("gnd_scan_full")
                    job.publish("gnd_scan_full", payload, immutable=True)
                    return {}
                return payload

            if progressive:
                for key in ("f_min_hz", "f_max_hz", "f_min_khz", "f_max_mhz"):
                    if data.get(key) is not None:
                        _parse_finite_float(data[key], key, min_val=1e-12)
                if cfg.f_max_hz <= cfg.f_min_hz or not math.isfinite(cfg.ambient_temp_c):
                    raise BridgeValidationError("Invalid frequency range or temperature.")
                if cfg.aggressors is not None and not cfg.aggressors:
                    raise BridgeValidationError("At least one aggressor port is required.")
                for key in ("antipad_clearance_mm", "cursor_freq_hz", "default_board_thickness_mm"):
                    if data.get(key) is not None:
                        _parse_finite_float(data[key], key, min_val=0.0)
            probe_fn = getattr(_pipeline, "get_cached_gnd_noise_scan", None)
            probe_opts = self._solver_cache_options(probe_fn) if probe_fn is not None else None
            cached = (
                None
                if force_refresh
                else _cached_gnd_scan(entry, cfg, perf_budget, cache_options=probe_opts)
            )
            if cached is not None:
                payload = _response(cached)
                if progressive:
                    payload["status"] = "done"
            elif progressive:
                with entry._grid_lock:
                    warm = (cfg.dx_mm, cfg.max_ac_cells) in entry.discretizations
                stages = job_stages(
                    "gnd-return/scan",
                    entry.board,
                    dx_mm=cfg.dx_mm,
                    budget=perf_budget,
                    n_points=cfg.n_points,
                    cache_hits={"mesh_ports"} if warm else set(),
                )
                return self._start_progressive("gnd-return/scan", stages, _solve)
            else:
                payload = self.server.scheduler.run(
                    self._request_session_id(), "gnd_return_scan", _solve, "interactive"
                )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_gnd_return_frame(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        scan_id = (query.get("scan_id") or [""])[0].strip()
        if not scan_id:
            raise BridgeValidationError("Missing scan_id.")

        raw_idx = (query.get("freq_index") or [""])[0].strip()
        raw_hz = (query.get("freq_hz") or [""])[0].strip()
        freq_index: int | None = None
        freq_hz: float | None = None
        if raw_idx:
            if not re.fullmatch(r"-?[0-9]{1,9}", raw_idx):
                raise BridgeValidationError("Invalid freq_index.")
            freq_index = int(raw_idx)
        elif raw_hz:
            try:
                freq_hz = float(raw_hz)
            except ValueError as exc:
                raise BridgeValidationError("Invalid freq_hz.") from exc
            if not math.isfinite(freq_hz) or freq_hz < 0.0:
                raise BridgeValidationError("Invalid freq_hz.")
        else:
            raise BridgeValidationError("Provide freq_index or freq_hz.")

        resolved = self.server.get_gnd_frame(
            scan_id, freq_index=freq_index, freq_hz=freq_hz
        )
        if resolved is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {
                    "ok": False,
                    "error_code": "GND_FRAME_NOT_FOUND",
                    "error": "Ground return frame not found or scan cache evicted.",
                },
            )
            return {"ok": False, "scan_id": scan_id}

        idx, freq_val, frame_out = resolved
        resp: dict[str, Any] = {
            "ok": True,
            "scan_id": scan_id,
            "freq_index": idx,
            "frame": frame_out,
        }
        if freq_val is not None:
            resp["freq_hz"] = freq_val
        self._send_json(HTTPStatus.OK, resp)
        return {"ok": True, "scan_id": scan_id, "freq_index": idx}

    def _handle_study_preview(self, body: bytes, *, dc: bool) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)
        with (
            self._maybe_enforce_session_routing(data),
            self.server.solve_semaphore,
            entry.mountings.scope(entry.board),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            result = _preview_dc_via(entry, data) if dc else _preview_return(entry, data)
        if isinstance(result, dict):
            _stamp_performance_metadata(result, perf_budget)
        payload = seal_structured_dict(
            result,
            build_watermark_payload(
                surface="ext_ui",
                install_fp=self.server.telemetry_tracker.config.install_fp,
                build_stamp=self.server.build_info.get("build_stamp", ""),
            ),
        )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_what_if(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, data)
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", 25.0),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        top_n = _parse_bounded_int(
            data.get("top_n", 10), "top_n", min_val=MIN_TOP_N, max_val=MAX_TOP_N
        )
        p3 = _extract_phase3_request_options(entry, data, target_net)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board, dx_mm=dx_mm)

        candidate_vias: list[dict[str, Any]] = []
        raw_patch_items: list[dict[str, Any]] = []
        seen_patch_ids: set[str] = set()

        raw_vias = data.get("candidate_vias")
        if raw_vias is not None:
            if not isinstance(raw_vias, list):
                raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
            for item in raw_vias:
                if isinstance(item, Mapping):
                    pid = str(item.get("patch_id") or "").strip()
                    if pid:
                        if pid in seen_patch_ids:
                            continue
                        seen_patch_ids.add(pid)
                    item_dict = dict(item)
                    if _is_widen_patch_dict(item_dict):
                        raw_patch_items.append(item_dict)
                    else:
                        candidate_vias.append(item_dict)
                else:
                    raise BridgeValidationError("Each entry in 'candidate_vias' must be an object.")

        raw_candidate_patches = data.get("candidate_patches")
        if raw_candidate_patches is not None:
            if not isinstance(raw_candidate_patches, list):
                raise BridgeValidationError("Parameter 'candidate_patches' must be a list.")
            for item in raw_candidate_patches:
                if isinstance(item, Mapping):
                    pid = str(item.get("patch_id") or "").strip()
                    if pid:
                        if pid in seen_patch_ids:
                            continue
                        seen_patch_ids.add(pid)
                    raw_patch_items.append(dict(item))
                else:
                    raise BridgeValidationError(
                        "Each entry in 'candidate_patches' must be an object."
                    )

        raw_patch_ids = data.get("patch_ids")
        if raw_patch_ids is not None:
            if not isinstance(raw_patch_ids, list):
                raise BridgeValidationError("Parameter 'patch_ids' must be a list of strings.")
            wanted_ids = {
                str(pid).strip()
                for pid in raw_patch_ids
                if str(pid).strip() and str(pid).strip() not in seen_patch_ids
            }
            known_patches = entry.last_patches.get(target_net) or []
            for p_item in known_patches:
                pid = str(p_item.get("patch_id") or "").strip()
                if pid not in wanted_ids or pid in seen_patch_ids:
                    continue
                if p_item.get("kind") in LINE_KINDS:
                    seen_patch_ids.add(pid)
                    raw_patch_items.append(dict(p_item))
                elif p_item.get("native_supported"):
                    seen_patch_ids.add(pid)
                    candidate_vias.append(dict(p_item))

        # Stitching vias only change return-path results: scan them when such a patch is tried
        # so "先试算" can show the crossing count dropping.
        check_return_path = bool(
            data.get(
                "include_return_path",
                any(
                    str(item.get("kind") or "") == PatchKind.ADD_STITCHING_VIA.value
                    for item in candidate_vias
                ),
            )
        )
        if raw_patch_items or check_return_path:
            copper_layers = entry.board.copper_layers()
            default_layer = copper_layers[0].name if copper_layers else "TopLayer"
            combined_dicts = [*candidate_vias, *raw_patch_items]
            virtual_patches = [
                _parse_candidate_patch_dict(
                    item,
                    default_net=target_net,
                    default_layer=default_layer,
                    index=idx,
                )
                for idx, item in enumerate(combined_dicts)
            ]
            with (
                self._maybe_enforce_session_routing(data),
                self.server.solve_semaphore,
                performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            ):
                before_bundle = run_board_analysis(
                    entry.board,
                    discretization=entry.power_grid(dx_mm),
                    net=target_net,
                    intent=entry.intent,
                    source_refs=srcs,
                    sink_refs=snks,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    sink_currents=p3["sink_currents"],
                    sink_weights=p3["sink_weights"],
                    device_powers_w=p3["device_powers_w"],
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=not check_return_path,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                )
                patched_board, vsummary = apply_patches_to_geometry(entry.board, virtual_patches)
                injected_vias = list(patched_board.vias[len(entry.board.vias) :])
                after_bundle = run_board_analysis(
                    patched_board,
                    net=before_bundle.target_net,
                    intent=entry.intent,
                    source_refs=before_bundle.source_refs,
                    sink_refs=before_bundle.sink_refs,
                    voltage_v=before_bundle.voltage_v,
                    current_a=before_bundle.current_a,
                    sink_currents=before_bundle.sink_currents,
                    sink_weights=before_bundle.sink_weights,
                    device_powers_w=before_bundle.device_powers_w,
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=not check_return_path,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                )

            before_m = _bundle_metrics_dict(before_bundle)
            after_m = _bundle_metrics_dict(after_bundle)
            delta_m = _compute_what_if_delta_metrics(before_m, after_m)
            wf_rules = (
                data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
            )
            after_patch_res = _generate_bridge_patches(entry, after_bundle, rule_overrides=wf_rules)
            after_patches, _ = _format_patches_payload(after_patch_res)

            local_roi = evaluate_whatif_local_roi(
                before_bundle.ir_result,
                after_bundle.ir_result,
                virtual_patches,
                applied_patch_ids=vsummary.applied_patch_ids,
                before_coupled=before_bundle.coupled_result,
                after_coupled=after_bundle.coupled_result,
            )
            model_scope = _build_what_if_model_scope(before_bundle, after_bundle)

            payload: dict[str, Any] = {
                "ok": True,
                "board_token": entry.board_token,
                "board_name": entry.board.name,
                "net": before_bundle.target_net,
                "injected_vias_count": len(injected_vias),
                "injected_vias": [
                    {
                        "net": v.net,
                        "x_mm": _q0(v.x_mm, PREC_MM),
                        "y_mm": _q0(v.y_mm, PREC_MM),
                        "drill_mm": _q0(v.drill_mm, PREC_MM),
                        "pad_mm": _q0(v.pad_mm, PREC_MM),
                        "start_layer": v.start_layer,
                        "end_layer": v.end_layer,
                    }
                    for v in injected_vias
                ],
                "applied_patches_count": len(vsummary.applied_patch_ids),
                "widened_traces_count": int(vsummary.widened_traces),
                "applied_patch_ids": list(vsummary.applied_patch_ids),
                "skipped_patches": [
                    {"patch_id": pid, "reason": reason} for pid, reason in vsummary.skipped_patches
                ],
                "before": before_m,
                "after": after_m,
                "delta": delta_m,
                "local_roi": local_roi,
                "model_scope": model_scope,
                "patches": after_patches,
            }
            if bool(data.get("include_heatmaps", False)):
                payload["heatmaps"] = _build_heatmaps_payload(
                    after_bundle.ir_result,
                    after_bundle.coupled_result,
                    coupled_requested=coupled,
                )
            _stamp_performance_metadata(payload, perf_budget)
            self._send_json(HTTPStatus.OK, payload)
            return payload

        with (
            self._maybe_enforce_session_routing(data),
            self.server.solve_semaphore,
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            wf = run_what_if(
                entry.board,
                candidate_vias,
                discretization=entry.power_grid(dx_mm),
                net=target_net,
                intent=entry.intent,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=top_n,
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
            )

        wf_rules = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
        )
        after_patch_res = _generate_bridge_patches(entry, wf.after_bundle, rule_overrides=wf_rules)
        after_patches, _ = _format_patches_payload(after_patch_res)

        via_roi_inputs: list[ Any ] = []
        if candidate_vias and len(candidate_vias) == len(wf.injected_vias):
            for raw_cv, inj_v in zip(candidate_vias, wf.injected_vias, strict=False):
                merged_cv = dict(raw_cv)
                merged_cv.setdefault("x_mm", inj_v.x_mm)
                merged_cv.setdefault("y_mm", inj_v.y_mm)
                merged_cv.setdefault("drill_mm", inj_v.drill_mm)
                merged_cv.setdefault("pad_mm", inj_v.pad_mm)
                merged_cv.setdefault("start_layer", inj_v.start_layer)
                merged_cv.setdefault("end_layer", inj_v.end_layer)
                via_roi_inputs.append(merged_cv)
        else:
            via_roi_inputs = list(candidate_vias or wf.injected_vias)

        local_roi_via = evaluate_whatif_local_roi(
            wf.before_bundle.ir_result,
            wf.after_bundle.ir_result,
            via_roi_inputs,
            before_coupled=wf.before_bundle.coupled_result,
            after_coupled=wf.after_bundle.coupled_result,
        )
        model_scope_via = _build_what_if_model_scope(wf.before_bundle, wf.after_bundle)

        payload = {
            "ok": True,
            "board_token": entry.board_token,
            **wf.to_dict(),
            "applied_patches_count": len(wf.injected_vias),
            "widened_traces_count": 0,
            "local_roi": local_roi_via,
            "model_scope": model_scope_via,
            "patches": after_patches,
        }
        if bool(data.get("include_heatmaps", False)):
            payload["heatmaps"] = _build_heatmaps_payload(
                wf.after_bundle.ir_result,
                wf.after_bundle.coupled_result,
                coupled_requested=coupled,
            )
        _stamp_performance_metadata(payload, perf_budget)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_recheck(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        before_tok = _vcs_opt_str(data, "before_board_token")
        before_entry = (
            self._require_cached_entry(before_tok, field_name="before_board_token")
            if before_tok
            else None
        )
        if data.get("content_base64"):
            after_entry = self._decode_base64_board_entry(data, before_entry)
        else:
            after_entry = self._require_cached_entry(data.get("board_token"))

        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(
            after_entry, data
        )
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        skip_return_path = bool(data.get("skip_return_path", False))
        top_n = _parse_bounded_int(
            data.get("top_n", 10), "top_n", min_val=MIN_TOP_N, max_val=MAX_TOP_N
        )
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", 25.0),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        p3 = _extract_phase3_request_options(after_entry, data, target_net)
        perf_enabled, perf_ratio = self._resolve_performance_mode(
            data, after_entry.board, dx_mm=dx_mm
        )

        with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
            before_obj: BoardAnalysisBundle | Mapping[str, Any] | None = None
            if before_entry is not None:
                before_obj = before_entry.last_bundles.get(target_net)
                if before_obj is None:
                    before_obj = run_board_analysis(
                        before_entry.board,
                        net=target_net,
                        intent=before_entry.intent,
                        source_refs=srcs,
                        sink_refs=snks,
                        voltage_v=voltage_v,
                        current_a=current_a,
                        sink_currents=p3["sink_currents"],
                        sink_weights=p3["sink_weights"],
                        device_powers_w=p3["device_powers_w"],
                        dx_mm=dx_mm,
                        coupled=coupled,
                        ambient_temp_c=ambient_temp_c,
                        skip_return_path=skip_return_path,
                        top_n=top_n,
                        include_loop_gnd=p3["include_loop_gnd"],
                        gnd_net=p3["gnd_net"],
                        roi_zoom=p3["roi_zoom"],
                        roi_bc_mode=p3["roi_bc_mode"],
                        calibrate_vias=p3["calibrate_vias"],
                        port_radius_mm=p3["port_radius_mm"],
                        roi_dx_mm=p3["roi_dx_mm"],
                    )
            elif isinstance(data.get("before_summary"), Mapping):
                before_obj = data["before_summary"]
            else:
                prev_bundle = after_entry.last_bundles.get(target_net)
                if prev_bundle is not None:
                    before_obj = prev_bundle

            applied_patches = data.get("applied_patches") or []
            if not isinstance(applied_patches, list):
                raise BridgeValidationError("Parameter 'applied_patches' must be a list.")

            # Clear stale analysis cache for the updated board token so re-check always recomputes.
            self.server.analysis_cache.clear(
                geometry_hash=after_entry.geometry_hash,
                board_token=after_entry.board_token,
            )
            analyze_req = dict(data)
            analyze_req["board_token"] = after_entry.board_token
            analyze_req["force_refresh"] = True

            with self._maybe_enforce_session_routing(data):
                analysis_payload, timing_headers = _analyze_cached_board_with_headers(
                    self.server.board_cache,
                    analyze_req,
                    analysis_cache=self.server.analysis_cache,
                    return_path_cache=self.server.return_path_cache,
                    impedance_cache=self.server.impedance_cache,
                    layout_audit_cache=self.server.layout_audit_cache,
                    solve_semaphore=self.server.solve_semaphore,
                    key_lock_getter=self.server.get_key_lock,
                )

            after_bundle = after_entry.last_bundles.get(target_net)
            if after_bundle is None:
                raise BridgeValidationError("Failed to compute updated analysis bundle.")
            if before_obj is None:
                before_obj = after_bundle

            recheck = run_recheck(
                before_obj,
                after_bundle.board,
                after_bundle=after_bundle,
                patch_entries=applied_patches,
            )

        payload = {
            "ok": True,
            "board_token": after_entry.board_token,
            "geometry_hash": after_entry.geometry_hash,
            **recheck.to_dict(),
            "analysis": analysis_payload,
        }
        _stamp_performance_metadata(payload, perf_budget)
        if after_entry.workspace_error:
            payload["workspace_error"] = after_entry.workspace_error
            payload["workspace_error_detail"] = after_entry.workspace_error_detail
        elif (
            before_entry is not None
            and data.get("content_base64")
            and before_entry.managed_workspace_root == after_entry.managed_workspace_root
            and before_entry.geometry_hash != after_entry.geometry_hash
        ):
            successful = [
                p
                for p in applied_patches
                if isinstance(p, Mapping)
                and p.get("status") == "applied"
                and p.get("new_drc_errors") == 0
            ]
            if successful:
                try:
                    payload["workspace_snapshot"] = _snapshot_managed_repair(
                        after_entry,
                        before_entry,
                        successful,
                        payload,
                        analysis_payload.get("provenance") or {},
                        owner=_vcs_opt_str(data, "owner") or _vcs_opt_str(data, "author"),
                        lock_token=_vcs_opt_str(data, "lock_token"),
                    )
                except (OSError, VcsError, ValueError, KeyError) as exc:
                    payload["workspace_error"] = (
                        "复检已完成，修复快照保存失败。请检查版本库后重试。"
                    )
                    payload["workspace_error_detail"] = str(exc)
        self._send_json(HTTPStatus.OK, payload, extra_headers=timing_headers or None)
        return payload

    def _handle_report_comparison(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        after_tok = data.get("after_board_token") or data.get("board_token")
        after_entry = self._require_cached_entry(after_tok, field_name="board_token")
        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(
            after_entry, data
        )
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", 25.0),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        p3 = _extract_phase3_request_options(after_entry, data, target_net)
        applied_patches = data.get("applied_patches") or []
        comparison_mode = str(data.get("comparison_mode") or "post_patch")
        fmt = str(data.get("format") or "html").strip().lower()

        after_bundle = after_entry.last_bundles.get(target_net)
        if after_bundle is None or bool(data.get("force_refresh", False)):
            after_bundle = run_board_analysis(
                after_entry.board,
                net=target_net,
                intent=after_entry.intent,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=bool(data.get("skip_return_path", False)),
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
            )
            after_entry.last_bundles[target_net] = after_bundle

        before_obj: BoardAnalysisBundle | Mapping[str, Any]
        before_tok = data.get("before_board_token")
        if isinstance(before_tok, str) and before_tok.strip():
            before_entry = self._require_cached_entry(before_tok, field_name="before_board_token")
            found_b = before_entry.last_bundles.get(target_net)
            if found_b is None:
                found_b = run_board_analysis(
                    before_entry.board,
                    net=target_net,
                    intent=before_entry.intent,
                    source_refs=srcs,
                    sink_refs=snks,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    sink_currents=p3["sink_currents"],
                    sink_weights=p3["sink_weights"],
                    device_powers_w=p3["device_powers_w"],
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=bool(data.get("skip_return_path", False)),
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                )
            before_obj = found_b
        elif isinstance(data.get("before_summary"), Mapping):
            before_obj = data["before_summary"]
        else:
            before_obj = _bundle_metrics_dict(after_bundle)

        cmp_rules = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
        )
        patch_res = _generate_bridge_patches(after_entry, after_bundle, rule_overrides=cmp_rules)
        html_doc = render_comparison_html(
            before_obj,
            after_bundle,
            patch_result=patch_res,
            patch_entries=applied_patches,
            ambient_temp_c=ambient_temp_c,
            comparison_mode=comparison_mode,
        )
        safe_net = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in target_net) or "rail"
        )
        filename = f"eprjphys_comparison_{safe_net}.html"

        if fmt == "json":
            payload = {"ok": True, "filename": filename, "html": html_doc}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "filename": filename, "format": "json"}

        self._send_html(HTTPStatus.OK, html_doc, filename=filename)
        return {"ok": True, "filename": filename, "format": "html"}

    def _handle_scan_rails(self, data: dict[str, Any]) -> dict[str, Any]:
        entry = self._require_cached_entry(data.get("board_token"))
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", 25.0),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        include_loop_gnd = bool(data.get("include_loop_gnd", False))
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board, dx_mm=dx_mm)
        raw_max_rails = data.get("max_rails")
        max_rails = (
            _parse_bounded_int(raw_max_rails, "max_rails", min_val=1, max_val=100)
            if raw_max_rails is not None
            else None
        )
        intent_path_raw = data.get("intent_path")
        intent_path = (
            Path(intent_path_raw)
            if isinstance(intent_path_raw, str) and intent_path_raw.strip()
            else None
        )

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            intent = entry.intent
            if intent_path is not None:
                intent, _ = load_or_draft_intent(entry.board, intent_path=intent_path)
            options = dict(
                **_screening_limits(data),
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                include_loop_gnd=include_loop_gnd,
                max_rails=max_rails,
            )

            # The board entry is vault-local, and is discarded on replacement.
            # Key the resolved intent (not just its path) and physical grid cap.
            cap = max(200_000, perf_budget.max_grid_cells) if perf_budget else 200_000
            scan_inputs = {k: v for k, v in options.items() if k != "intent_path"}
            if intent_path is not None:
                # Legacy files can contain per-load extras outside the intent dataclass.
                scan_inputs["extras"] = _pipeline._read_yaml_extra_rail_fields(intent_path)
            # Available RAM varies between polls. Only distinguish budgets
            # that can actually change the pitch of a power-only DC solve.
            grid_key = cap
            if perf_budget and not coupled and not include_loop_gnd:
                grid_key = _dc_scan_grid_key(entry.board, dx_mm, cap)
            scan_inputs.update(
                geometry=entry.geometry_hash,
                max_grid_cells=grid_key,
                threads=perf_budget.cpu_threads if perf_budget else None,
            )
            scan_key = hashlib.sha256(dumps_canonical(scan_inputs).encode()).hexdigest()

            def _response(result):
                payload = {"ok": True, "board_token": entry.board_token, **result}
                _stamp_performance_metadata(payload, perf_budget)
                return self._seal_power_result(payload)

            def _solve(job=None):
                with self.server.solve_semaphore:
                    if job is not None:
                        job.start("rails_init")
                    grid = entry.power_grid(dx_mm, 200_000, intent=intent)
                    if job is not None:
                        job.check()
                    if (
                        job is None
                        or "on_rail_done" in inspect.signature(scan_all_rails).parameters
                    ):
                        # Newer pipeline builds publish directly to the scoped tracker.
                        report = scan_all_rails(entry.board, discretization=grid, **options)
                    else:
                        report = _scan_rails_compat(
                            job, entry.board, discretization=grid, **options
                        )
                result = report.to_dict()
                payload = _response(result)
                if job is not None:
                    job.emit("rails_full", payload, immutable=True)
                    job.check()
                with entry._rail_cache_lock:
                    entry.rail_scan_cache[scan_key] = result
                    entry.rail_scan_cache.move_to_end(scan_key)
                    while len(entry.rail_scan_cache) > 4:
                        entry.rail_scan_cache.popitem(last=False)
                return {} if job is not None else payload

            progressive = data.get("progressive") is True
            if not data.get("force_refresh"):
                with entry._rail_cache_lock:
                    hit = entry.rail_scan_cache.get(scan_key)
                    if hit is not None:
                        entry.rail_scan_cache.move_to_end(scan_key)
                if hit is not None:
                    cached = {**hit, "cache_hit": True}
                    if progressive:
                        cached["status"] = "done"
                    payload = _response(cached)
                    self._send_json(HTTPStatus.OK, payload)
                    return payload
            if progressive:
                count = len(intent.rails)
                if max_rails is not None:
                    count = min(count, max_rails)
                with entry._grid_lock:
                    hits = {"rails_init"} if (dx_mm, cap) in entry.discretizations else set()
                stages = job_stages(
                    "scan-rails",
                    entry.board,
                    dx_mm=dx_mm,
                    budget=perf_budget,
                    cache_hits=hits,
                    coupled=coupled,
                    include_loop_gnd=include_loop_gnd,
                    rail_count=max(1, count),
                )
                return self._start_progressive("scan-rails", stages, _solve)
            payload = _solve()
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_intent_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        token = (query.get("board_token", [""])[0] or "").strip()
        net = (query.get("net", [""])[0] or "").strip() or None
        raw_path = (query.get("intent_path", [""])[0] or "").strip() or None
        reset_draft = (query.get("reset", [""])[0] or "").strip().lower() in {"1", "true", "yes"}

        entry = self._require_cached_entry(token) if token else None
        intent_path = (
            None
            if reset_draft
            else (
                Path(raw_path)
                if raw_path
                else (Path(entry.intent_path) if (entry is not None and entry.intent_path) else None)
            )
        )

        extra_fields: dict[str, dict[str, Any]] = {}
        if reset_draft and entry is not None:
            intent_obj = (
                copy.deepcopy(entry.draft_intent)
                if entry.draft_intent is not None
                else draft_project_intent(entry.board)
            )
            entry.intent = intent_obj
            entry.intent_source = "draft"
            entry.extra_rail_fields = {}
            entry.intent_path = None
            source = "draft"
            self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
            entry.last_bundles.clear()
            entry.last_patches.clear()
            self.server.analysis_cache.clear(
                geometry_hash=entry.geometry_hash,
                board_token=entry.board_token,
            )
        elif intent_path is not None and intent_path.is_file():
            intent_obj, extra_fields = _safe_load_power_intent(intent_path)
            source = "file"
            if entry is not None:
                if entry.draft_intent:
                    intent_obj = complete_rail_roles(intent_obj, entry.draft_intent)
                entry.intent = intent_obj
                entry.intent_source = "intent_file"
                entry.extra_rail_fields = extra_fields
                entry.intent_path = str(intent_path)
        elif entry is not None:
            intent_obj = entry.intent
            extra_fields = entry.extra_rail_fields
            is_user_saved = bool(
                entry.intent_source in {"manual", "intent_file"}
                or entry.intent_path
                or extra_fields
            )
            source = "memory" if is_user_saved else "draft"
        else:
            intent_obj = PowerIntent()
            source = "empty"

        roles = (
            inspect_rail_roles(
                entry.board,
                net=net,
                intent=intent_obj,
                extra_rail_fields=extra_fields,
            )
            if entry is not None
            else None
        )
        from eprjphys.core.intent import dumps_power_intent_yaml

        payload = {
            "ok": True,
            "source": source,
            "intent_path": str(intent_path) if intent_path is not None else None,
            "intent": intent_to_dict(intent_obj, extra_rail_fields=extra_fields),
            "yaml_text": dumps_power_intent_yaml(intent_obj),
            "active_rail_roles": roles,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "source": source}

    def _handle_intent_post(self, body: bytes) -> dict[str, Any]:
        from eprjphys.core.intent import dumps_power_intent_yaml

        data = self._decode_json_object(body)
        raw_tok = data.get("board_token")
        entry = self._require_cached_entry(raw_tok) if raw_tok else None
        net = data.get("net")
        net_str = net.strip() if isinstance(net, str) and net.strip() else None

        raw_yaml_text = data.get("yaml_text")
        intent_data = data.get("intent")
        is_yaml_mode = isinstance(raw_yaml_text, str) and (
            str(data.get("mode") or "").strip().lower() == "yaml"
            or not isinstance(intent_data, Mapping)
        )
        if is_yaml_mode:
            assert isinstance(raw_yaml_text, str)
            try:
                loaded_yaml = yaml.safe_load(raw_yaml_text)
            except yaml.YAMLError as exc:
                raise BridgeValidationError(
                    f"Invalid power-intent YAML: {exc}", error_code="INVALID_PARAM"
                ) from exc
            if not isinstance(loaded_yaml, Mapping):
                raise BridgeValidationError(
                    "Power-intent YAML must be a mapping.", error_code="INVALID_PARAM"
                )
            new_intent, extra_fields = intent_from_dict(loaded_yaml, base_intent=None)
        else:
            if not isinstance(intent_data, Mapping):
                raise BridgeValidationError("Missing required JSON object field 'intent'.")
            base_intent = entry.intent if entry is not None else None
            new_intent, extra_fields = intent_from_dict(intent_data, base_intent=base_intent)

        raw_path = data.get("intent_path")
        if raw_path is not None and not isinstance(raw_path, str):
            raise BridgeValidationError("Parameter 'intent_path' must be a string.")
        path_str = raw_path.strip() if isinstance(raw_path, str) and raw_path.strip() else None
        if "save_to_disk" in data:
            save_to_disk = bool(data.get("save_to_disk"))
        elif "save" in data:
            save_to_disk = bool(data.get("save"))
        else:
            save_to_disk = path_str is not None

        if entry is not None:
            _scope_intent_review(entry.intent, new_intent, net_str, data.get("confirm_device"))
            if entry.draft_intent:
                new_intent = complete_rail_roles(new_intent, entry.draft_intent)

        if save_to_disk and not path_str:
            repo_root_str = _vcs_opt_str(data, "repo_root")
            board_path_str = _vcs_opt_str(data, "board_path")
            if repo_root_str:
                path_str = str(Path(repo_root_str).resolve() / "power-intent.yaml")
            elif board_path_str:
                path_str = str(Path(board_path_str).resolve().parent / "power-intent.yaml")
            elif entry is not None and entry.intent_path:
                path_str = entry.intent_path
            elif entry is not None and entry.managed_workspace_root:
                path_str = str(Path(entry.managed_workspace_root) / "power-intent.yaml")

        saved_path: str | None = None
        if save_to_disk and path_str:
            target_path = Path(path_str)
            board = entry.board if entry is not None else None
            if target_path.resolve().is_relative_to(_managed_workspaces_root()):
                repo = HardwareRepo(target_path.resolve().parent)
                if (
                    not repo.is_initialized()
                    or repo._encryption_key() is None
                    or target_path.name != "power-intent.yaml"
                ):
                    raise VaultAccessDeniedError()
                if is_yaml_mode and isinstance(raw_yaml_text, str):
                    text_out = (
                        raw_yaml_text if raw_yaml_text.endswith("\n") else raw_yaml_text + "\n"
                    )
                    _write_managed_file(target_path, text_out.encode("utf-8"))
                else:
                    with tempfile.TemporaryDirectory() as folder:
                        tmp = Path(folder) / target_path.name
                        save_intent(new_intent, tmp, board=board)
                        _write_managed_file(target_path, tmp.read_bytes())
            else:
                if is_yaml_mode and isinstance(raw_yaml_text, str):
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    text_out = (
                        raw_yaml_text if raw_yaml_text.endswith("\n") else raw_yaml_text + "\n"
                    )
                    target_path.write_text(text_out, encoding="utf-8", newline="\n")
                else:
                    save_intent(new_intent, target_path, board=board)
            saved_path = str(target_path)

        if entry is not None:
            entry.intent = new_intent
            entry.intent_source = "intent_file" if saved_path else "manual"
            entry.extra_rail_fields = extra_fields
            if saved_path is not None:
                entry.intent_path = saved_path
            self.server.board_cache.remember_saved_intent(
                entry.workspace_seed,
                new_intent,
                extra_fields,
                entry.intent_path,
            )
            # Invalidate cached analyses so updated roles/currents/powers take effect.
            self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
            entry.last_bundles.clear()
            entry.last_patches.clear()
            self.server.analysis_cache.clear(
                geometry_hash=entry.geometry_hash,
                board_token=entry.board_token,
            )

        roles = (
            inspect_rail_roles(
                entry.board,
                net=net_str,
                intent=new_intent,
                extra_rail_fields=extra_fields,
            )
            if entry is not None
            else None
        )
        out_yaml = (
            raw_yaml_text
            if is_yaml_mode and isinstance(raw_yaml_text, str)
            else dumps_power_intent_yaml(new_intent)
        )
        payload = {
            "ok": True,
            "saved_path": saved_path,
            "intent": intent_to_dict(new_intent, extra_rail_fields=extra_fields),
            "yaml_text": out_yaml,
            "active_rail_roles": roles,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "saved_to_disk": saved_path is not None}

    # ------------------------------------------------------------------
    # Hardware VCS, 2D Visual Diff & CI/CD Signoff (`/api/v1/vcs/*`, `/api/v1/ci/*`)
    # ------------------------------------------------------------------

    def _send_vcs_error(
        self,
        status: int,
        *,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        safe_message = sanitize_error_text(message)
        safe_details = sanitize_error_details(details) if isinstance(details, Mapping) else {}
        payload: dict[str, Any] = {
            "ok": False,
            "error": {
                "code": code,
                "message": safe_message,
                "details": safe_details,
            },
            "error_code": code,
            "message": safe_message,
        }
        self._send_json(status, payload)

    def _check_vcs_loopback(self) -> bool:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        host_invalid = bool(
            host_values and (len(host_values) != 1 or not is_loopback_host(host_values[0]))
        )
        if (client_host is not None and not is_loopback_host(client_host)) or host_invalid:
            self._send_vcs_error(
                HTTPStatus.FORBIDDEN,
                code="loopback_required",
                message="VCS and CI endpoints are restricted to loopback clients.",
            )
            return False
        return True

    def _dispatch_vcs_or_ci(
        self,
        path: str,
        body: bytes,
        collector: TimingCollector,
    ) -> tuple[str, Any, BaseException | None, str | None]:
        if not self._check_vcs_loopback():
            return "failed", {"ok": False}, None, "loopback_required"

        try:
            with self.server.track_active_request(), collector.span(path.lstrip("/")):
                if body:
                    with contextlib.suppress(Exception):
                        peek = self._decode_json_object(body, allow_empty=True)
                        peek_root = _vcs_opt_str(peek, "repo_root")
                        peek_board = _vcs_opt_str(peek, "board_path")
                        if peek_root:
                            _ensure_managed_baseline(peek_root, board_path=peek_board)
                        else:
                            self._resolve_board_token_fallback(peek)
                if path == "/api/v1/vcs/init":
                    return "completed", self._handle_vcs_init(body), None, None
                if path == "/api/v1/vcs/status":
                    return "completed", self._handle_vcs_status(body), None, None
                if path == "/api/v1/vcs/log":
                    return "completed", self._handle_vcs_log(body), None, None
                if path == "/api/v1/vcs/commit":
                    return "completed", self._handle_vcs_commit(body), None, None
                if path == "/api/v1/vcs/branches":
                    return "completed", self._handle_vcs_branches(body), None, None
                if path == "/api/v1/vcs/tags":
                    return "completed", self._handle_vcs_tags(body), None, None
                if path == "/api/v1/vcs/revision":
                    return "completed", self._handle_vcs_revision(body), None, None
                if path == "/api/v1/vcs/checkout":
                    return "completed", self._handle_vcs_checkout(body), None, None
                if path == "/api/v1/vcs/locks":
                    return "completed", self._handle_vcs_locks(body), None, None
                if path == "/api/v1/vcs/diff":
                    return "completed", self._handle_vcs_diff(body), None, None
                if path == "/api/v1/vcs/visual-diff":
                    return "completed", self._handle_vcs_visual_diff(body), None, None
                if path == "/api/v1/vcs/ledger":
                    return "completed", self._handle_vcs_ledger(body), None, None
                if path == "/api/v1/ci/run":
                    return "completed", self._handle_ci_run(body), None, None
                if path == "/api/v1/ci/templates":
                    return "completed", self._handle_ci_templates(body), None, None
                if path == "/api/v1/ci/manifest/read":
                    return "completed", self._handle_ci_manifest_read(body), None, None
                if path == "/api/v1/ci/manifest/save":
                    return "completed", self._handle_ci_manifest_save(body), None, None
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="not_found",
                message=f"Unknown endpoint: {path}",
            )
            return "failed", None, None, "not_found"
        except LockConflictError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="lock_conflict",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "lock_conflict"
        except LargeProjectConfirmRequiredError as exc:
            self._send_large_project_confirm_required(exc)
            return "failed", None, exc, "LARGE_PROJECT_CONFIRM_REQUIRED"
        except StaleBaseError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="stale_base",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "stale_base"
        except TagGateError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="tag_gate_failed",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "tag_gate_failed"
        except ProtectedBranchError as exc:
            self._send_vcs_error(
                HTTPStatus.FORBIDDEN,
                code="VCS_PROTECTED_BRANCH",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "VCS_PROTECTED_BRANCH"
        except RepoNotInitializedError as exc:
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code="not_initialized",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "not_initialized"
        except RefNotFoundError as exc:
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="ref_not_found",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "ref_not_found"
        except IntegrityError as exc:
            self._send_vcs_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                code="integrity_error",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "integrity_error"
        except VaultAccessDeniedError as exc:
            self._send_vcs_error(403, code="VAULT_ACCESS_DENIED", message=VAULT_ACCESS_HINT)
            return "failed", None, exc, "VAULT_ACCESS_DENIED"
        except VaultDecryptionError as exc:
            self._send_vcs_error(403, code="VCS_VAULT_LOCKED", message="Vault locked")
            return "failed", None, exc, "VCS_VAULT_LOCKED"
        except VcsError as exc:
            if exc.error_code == "VCS_VAULT_LOCKED":
                self._send_vcs_error(403, code=exc.error_code, message=str(exc))
                return "failed", None, exc, exc.error_code
            raw_code = exc.error_code.lower()
            if exc.error_code in {"VCS_BRANCH_EXISTS", "VCS_TAG_EXISTS"}:
                code = raw_code.removeprefix("vcs_")
                status = HTTPStatus.CONFLICT
            elif exc.error_code == "VCS_EXP_NOT_FOUND":
                code = "exp_not_found"
                status = HTTPStatus.NOT_FOUND
            else:
                code = raw_code
                status = HTTPStatus.BAD_REQUEST
            self._send_vcs_error(status, code=code, message=str(exc), details=exc.details)
            return "failed", None, exc, code
        except FileNotFoundError as exc:
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="file_not_found",
                message=str(exc),
            )
            return "failed", None, exc, "file_not_found"
        except EnvelopeError as exc:
            code = exc.error_code.lower()
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code=code,
                message=exc.detail_message,
            )
            return "failed", None, exc, code
        except (
            BridgeValidationError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
            zipfile.BadZipFile,
        ) as exc:
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code="bad_request",
                message=str(exc),
            )
            return "failed", None, exc, "bad_request"
        except Exception as exc:
            self._send_vcs_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                code="internal_error",
                message=str(exc),
            )
            return "failed", None, exc, "internal_error"

    def _seal_gate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return seal_structured_dict(
            payload,
            build_watermark_payload(
                surface="ext_ui",
                install_fp=self.server.telemetry_tracker.config.install_fp,
                build_stamp=self.server.build_info.get("build_stamp", ""),
            ),
        )

    @staticmethod
    def _slice_gate_findings(
        payload: dict[str, Any], data: Mapping[str, Any]
    ) -> dict[str, Any]:
        findings = payload.get("findings")
        if not isinstance(findings, list):
            return payload
        summary_only = bool(data.get("summary_only", False))
        raw_limit = data.get("max_findings", data.get("findings_limit"))
        raw_offset = data.get("findings_offset", 0)
        if not summary_only and raw_limit is None and not raw_offset:
            return payload
        total = len(findings)
        offset = max(0, int(raw_offset or 0))
        if summary_only:
            limit = 0
        elif raw_limit is not None:
            limit = max(0, int(raw_limit))
        else:
            limit = max(0, total - offset)
        sliced = findings[offset : offset + limit]
        out = dict(payload)
        out["findings"] = sliced
        out["findings_slice"] = {
            "total": total,
            "offset": offset,
            "limit": limit,
            "returned": len(sliced),
            "truncated": (offset + len(sliced)) < total,
        }
        return out

    def _resolve_gate_board(
        self,
        data: Mapping[str, Any],
        *,
        required: bool = True,
    ) -> tuple[BoardGeometry | None, Path | None, str | None, CachedBoardEntry | None]:
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = Path(repo_root).resolve() if repo_root else None

        token_raw = _vcs_opt_str(data, "board_token")
        board_ref = _vcs_opt_str(data, "board_ref")
        if not token_raw and board_ref and self.server.board_cache.get(board_ref) is not None:
            token_raw = board_ref

        if token_raw:
            entry = self._require_cached_entry(token_raw)
            _, fb_board = self._resolve_board_token_fallback({"board_token": token_raw})
            resolved_p = Path(fb_board) if fb_board and Path(fb_board).exists() else None
            return entry.board, resolved_p, entry.board_token, entry

        raw_path = (
            _vcs_opt_str(data, "board_path")
            or _vcs_opt_str(data, "project_path")
            or board_ref
        )
        if not raw_path:
            if required:
                raise BridgeValidationError(
                    "Missing required 'board_token', 'board_path', or 'project_path'."
                )
            return None, None, None, None

        board_p = _vcs_resolve_path(raw_path, base_root)
        if not board_p.exists():
            raise FileNotFoundError(f"Board or project path does not exist: {board_p}")
        is_kicad = board_p.suffix.lower() == ".kicad_pcb"
        board = load_kicad_board(board_p) if is_kicad else load_jlc_board(board_p)
        return board, board_p, None, None

    @staticmethod
    def _resolve_gate_design(
        data: Mapping[str, Any], *, base_root: Path | None = None
    ) -> dict[str, Any] | None:
        raw_design = data.get("design")
        if isinstance(raw_design, Mapping):
            return dict(raw_design)
        design_path_raw = _vcs_opt_str(data, "design_path")
        if not design_path_raw:
            return None
        design_p = _vcs_resolve_path(design_path_raw, base_root)
        if not design_p.is_file():
            raise FileNotFoundError(f"Design JSON file does not exist: {design_p}")
        parsed = json.loads(design_p.read_text(encoding="utf-8"))
        if not isinstance(parsed, Mapping):
            raise BridgeValidationError("Design JSON root must be an object.")
        return dict(parsed)

    @staticmethod
    def _parse_eda_component_anchors(raw_components: Sequence[Any]) -> list[Component3DAnchor]:
        anchors: list[Component3DAnchor] = []
        for item in raw_components:
            if not isinstance(item, Mapping):
                continue
            refdes = str(item.get("refdes") or item.get("designator") or "").strip()
            if not refdes:
                continue
            layer = str(item.get("layer") or item.get("side") or "top")
            x_mm = float(item.get("x_mm", item.get("x", 0.0)) or 0.0)
            y_mm = float(item.get("y_mm", item.get("y", 0.0)) or 0.0)
            angle_deg = float(item.get("angle_deg", item.get("rotation", 0.0)) or 0.0)
            model_uuid = str(
                item.get("model_uuid")
                or item.get("model_3d_uuid")
                or item.get("model3dUuid")
                or ""
            ).strip()
            model_title = str(
                item.get("model_title")
                or item.get("model_3d_title")
                or item.get("model3dTitle")
                or ""
            ).strip()
            exported = bool(item.get("exported", True))
            raw_pads = item.get("pad_boxes_mm") or item.get("padBoxes") or item.get("pads") or ()
            pad_boxes: list[BBox] = []
            if isinstance(raw_pads, Sequence) and not isinstance(raw_pads, (str, bytes)):
                for pad in raw_pads:
                    if isinstance(pad, Sequence) and not isinstance(pad, (str, bytes)):
                        if len(pad) >= 4:
                            pad_boxes.append(
                                (float(pad[0]), float(pad[1]), float(pad[2]), float(pad[3]))
                            )
                    elif isinstance(pad, Mapping):
                        if all(k in pad for k in ("min_x", "min_y", "max_x", "max_y")):
                            pad_boxes.append(
                                (
                                    float(pad["min_x"]),
                                    float(pad["min_y"]),
                                    float(pad["max_x"]),
                                    float(pad["max_y"]),
                                )
                            )
                        else:
                            px = float(pad.get("x_mm", pad.get("x", x_mm)) or 0.0)
                            py = float(pad.get("y_mm", pad.get("y", y_mm)) or 0.0)
                            pw = abs(float(pad.get("width_mm", pad.get("width", 0.0)) or 0.0))
                            ph = abs(float(pad.get("height_mm", pad.get("height", 0.0)) or 0.0))
                            pad_boxes.append(
                                (px - 0.5 * pw, py - 0.5 * ph, px + 0.5 * pw, py + 0.5 * ph)
                            )
            anchors.append(
                Component3DAnchor(
                    refdes=refdes,
                    layer=layer,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    angle_deg=angle_deg,
                    pad_boxes_mm=tuple(pad_boxes),
                    model_uuid=model_uuid,
                    model_title=model_title,
                    exported=exported,
                )
            )
        return anchors

    def _dispatch_gate_check(
        self, path: str, body: bytes
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any], str | None]:
        data = self._decode_json_object(body)
        if path in {"/api/v1/gate/padcheck", "/api/v1/gate/dfm"}:
            gate = path.rsplit("/", 1)[1]
            with self._maybe_enforce_session_routing(data):
                payload = self._geometry_gate(gate, data)
            self._send_json(HTTPStatus.OK, payload)
            total = payload.get("findings_slice", {}).get("total", len(payload.get("findings", [])))
            props = dict(
                gate=gate,
                strict=bool(data.get("strict", False)),
                passed=payload["passed"],
                findings_bucket=bucket_count(total),
            )
            return "ok", {"ok": True, **props}, props, None
        if path == "/api/v1/gate/collision":
            return self._handle_gate_collision(data)
        if path == "/api/v1/gate/assertions":
            return self._handle_gate_assertions(data)
        if path == "/api/v1/gate/electrical":
            return self._handle_gate_electrical(data)
        raise BridgeValidationError(f"Unknown gate endpoint: {path}")

    def _geometry_gate(self, gate, data, job=None):
        if job:
            job.start("gate_model")
        board, board_p, token, _ = self._resolve_gate_board(data, required=True)
        strict = bool(data.get("strict", False))
        rules = _vcs_opt_dict(data, "rules")
        if job:
            job.check()
        if gate == "padcheck":
            result = run_padcheck(board, strict=strict, rules=rules)
        else:
            design = self._resolve_gate_design(data, base_root=board_p.parent if board_p else None)
            rules = rules or _vcs_opt_dict(data, "dfm_rules")
            min_score = int(data["min_score"]) if data.get("min_score") is not None else None
            result = run_copper_dfm(board, rules=rules, design=design, strict=strict)
            if min_score is not None:
                summary = dict(result.get("summary") or {})
                score = int(summary.get("score", 100))
                summary.update(min_score=min_score, score_passed=score >= min_score)
                result = {**result, "summary": summary}
                if score < min_score:
                    result.update(ok=False, verdict="fail")
        if job:
            job.check()
        raw = {**result, "ok": True, "passed": bool(result.get("ok", False))}
        if token:
            raw["board_token"] = token
        if data.get("paged") is True and not data.get("summary_only"):
            rows = result.get("findings", [])
            size = 100
            if len(rows) > size:
                key = self.server.result_pages.save(
                    vault_key_fingerprint(),
                    token,
                    gate,
                    (rows[i : i + size] for i in range(0, len(rows), size)),
                    session=self._request_session_id(),
                )
                if key:
                    raw.update(page_id=key, page_size=size)
                    data = dict(data, max_findings=size, findings_offset=0)
        return self._seal_gate_payload(self._slice_gate_findings(raw, data))

    def _handle_gate_collision(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any], str | None]:
        strict = bool(data.get("strict", False))
        refresh_3d = bool(data.get("refresh_3d", False))
        use_cli_export = bool(data.get("use_cli_export", refresh_3d))
        pcb_title = _vcs_opt_str(data, "pcb_title")

        obj_bytes: bytes | None = None
        raw_b64 = _vcs_opt_str(data, "obj_zip_base64") or _vcs_opt_str(data, "obj_base64")
        if raw_b64:
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            obj_bytes = base64.b64decode("".join(raw_b64.split()), validate=True)
        else:
            raw_text = data.get("obj_text")
            if isinstance(raw_text, str) and raw_text.strip():
                obj_bytes = raw_text.encode("utf-8")

        raw_eda_comps = data.get("eda_components")
        has_inline_anchors = isinstance(raw_eda_comps, Sequence) and not isinstance(
            raw_eda_comps, (str, bytes)
        )
        need_board = (
            obj_bytes is None
            and not has_inline_anchors
            and not _vcs_opt_str(data, "obj_path")
        )
        board, board_p, token, _ = self._resolve_gate_board(data, required=need_board)

        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        obj_path_raw = _vcs_opt_str(data, "obj_path")
        obj_path = _vcs_resolve_path(obj_path_raw, base_root) if obj_path_raw else None

        project_path_raw = _vcs_opt_str(data, "project_path") or _vcs_opt_str(data, "board_path")
        project_path = (
            _vcs_resolve_path(project_path_raw, base_root) if project_path_raw else board_p
        )

        exported_components: list[Any] = []

        def _cli_exporter(proj: Path) -> Path:
            root_dir = proj.parent if proj.is_file() else proj
            out_obj = root_dir / ".tmp" / "audit3d" / "board.obj"
            client = LcedaCliClient()
            exp_res = client.export_3d_component_obj(proj, pcb_title, out_obj)
            comps = exp_res.get("components")
            if isinstance(comps, list):
                exported_components.extend(comps)
            return out_obj

        try:
            mesh = resolve_obj_mesh_snapshot(
                obj_bytes=obj_bytes,
                obj_path=obj_path,
                project_path=project_path,
                refresh_3d=refresh_3d,
                exporter=_cli_exporter if (use_cli_export and project_path is not None) else None,
            )
        except ObjMeshExportRequiredError as exc:
            err_payload = {
                "ok": False,
                "error_code": "OBJ_EXPORT_REQUIRED",
                "message": sanitize_error_text(str(exc), max_chars=400),
            }
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, err_payload)
            tprops = {"gate": "collision", "strict": strict, "verdict_status": "export_required"}
            return "failed", err_payload, tprops, "OBJ_EXPORT_REQUIRED"

        anchors: list[Component3DAnchor] | None = None
        if has_inline_anchors:
            anchors = self._parse_eda_component_anchors(raw_eda_comps)
        elif exported_components:
            anchors = self._parse_eda_component_anchors(exported_components)

        with self._maybe_enforce_session_routing(data):
            result = audit_collision_3d(mesh, anchors=anchors, board=board, strict=strict)

        raw_payload: dict[str, Any] = {
            "ok": True,
            "mesh_source": mesh.source,
            "vertex_count": mesh.vertex_count,
            "face_count": mesh.face_count,
            **result.to_dict(),
        }
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(self._slice_gate_findings(raw_payload, data))
        self._send_json(HTTPStatus.OK, payload)
        tprops = {
            "gate": "collision",
            "strict": strict,
            "verdict_status": result.verdict_status,
            "passed": result.passed,
            "solids_bucket": bucket_count(result.solids_count),
            "findings_bucket": bucket_count(len(result.findings)),
        }
        return "ok", {"ok": True, **tprops}, tprops, None

    def _handle_gate_assertions(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any], dict[str, Any], str | None]:
        board, board_p, token, entry = self._resolve_gate_board(data, required=False)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        design = self._resolve_gate_design(data, base_root=base_root)
        placement_review = _vcs_opt_dict(data, "placement_review")
        design_intent = _vcs_opt_dict(data, "design_intent")

        if board is None and design is None and placement_review is None and design_intent is None:
            raise BridgeValidationError(
                "Provide at least one of 'board_token', 'board_path', 'design', "
                "'design_path', 'placement_review', or 'design_intent'."
            )

        schematic = None
        if board_p is not None and board_p.exists():
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_p)
        elif entry is not None and entry._sealed_raw:
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(
                    entry.raw_bytes, filename=entry.filename
                )

        with self._maybe_enforce_session_routing(data):
            result = run_declarative_assertions(
                board=board,
                design=design,
                placement_review=placement_review,
                design_intent=design_intent,
                schematic=schematic,
            )
        raw_payload: dict[str, Any] = {"ok": True, **result.to_dict()}
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(self._slice_gate_findings(raw_payload, data))
        self._send_json(HTTPStatus.OK, payload)
        tprops = {
            "gate": "assertions",
            "passed": result.passed,
            "findings_bucket": bucket_count(len(result.findings)),
            "skipped_bucket": bucket_count(len(result.skipped)),
        }
        return "ok", {"ok": True, **tprops}, tprops, None

    def _handle_gate_electrical(
        self, data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any], dict[str, Any], str | None]:
        board, board_p, token, entry = self._resolve_gate_board(data, required=False)
        repo_root = _vcs_opt_str(data, "repo_root")
        base_root = (
            Path(repo_root).resolve() if repo_root else (board_p.parent if board_p else None)
        )
        design = self._resolve_gate_design(data, base_root=base_root)

        schematic = None
        sch_path_raw = (
            _vcs_opt_str(data, "schematic_path")
            or _vcs_opt_str(data, "project_path")
            or _vcs_opt_str(data, "board_path")
        )
        if sch_path_raw:
            sch_p = _vcs_resolve_path(sch_path_raw, base_root)
            if sch_p.exists():
                with contextlib.suppress(Exception):
                    schematic = extract_schematic_layout_snapshot(sch_p)
        elif board_p is not None and board_p.exists():
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_p)
        elif entry is not None and entry._sealed_raw:
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(
                    entry.raw_bytes, filename=entry.filename
                )

        if schematic is None and board is None and design is None:
            raise BridgeValidationError(
                "Provide at least one of 'board_token', 'board_path', 'project_path', "
                "'schematic_path', 'design', or 'design_path'."
            )

        min_score_raw = data.get("min_layout_score", data.get("min_score", 0))
        min_layout_score = int(min_score_raw or 0)
        include_audit_bundle = bool(data.get("include_audit_bundle", True))

        with self._maybe_enforce_session_routing(data):
            result = run_electrical_audit(
                schematic=schematic,
                board=board,
                design=design,
                min_layout_score=min_layout_score,
                include_audit_bundle=include_audit_bundle,
            )
        res_dict = result.to_dict()
        raw_payload: dict[str, Any] = {"ok": True, **res_dict}
        if token:
            raw_payload["board_token"] = token
        payload = self._seal_gate_payload(raw_payload)
        self._send_json(HTTPStatus.OK, payload)
        summary = res_dict.get("summary") or {}
        tprops = {
            "gate": "electrical",
            "passed": result.passed,
            "include_audit_bundle": include_audit_bundle,
            "errors_bucket": bucket_count(summary.get("errors", 0)),
            "warnings_bucket": bucket_count(summary.get("warnings", 0)),
        }
        return "ok", {"ok": True, **tprops}, tprops, None

    def _resolve_board_token_fallback(
        self, data: Mapping[str, Any]
    ) -> tuple[str | None, str | None]:
        """Resolve (managed_workspace_root, managed_board_path) from an optional board_token."""
        token = _vcs_opt_str(data, "board_token")
        if not token:
            return None, None
        entry = self.server.board_cache.get(token)
        if entry is None:
            return None, None
        if entry.workspace_error:
            # Status, log and diff requests must not replay a rejected upload.
            return None, None
        if entry.managed_board_path and Path(entry.managed_board_path).is_file():
            _ensure_managed_baseline(
                entry.managed_workspace_root, board_path=entry.managed_board_path
            )
            return entry.managed_workspace_root, entry.managed_board_path
        if entry._sealed_raw:
            ws = _sync_managed_workspace(
                entry.raw_bytes,
                entry.filename,
                project_uuid=entry.project_uuid,
                document_uuid=entry.document_uuid,
                project_name=entry.project_name,
            )
            if "workspace_error" not in ws:
                entry.managed_workspace_root = ws["repo_root"]
                entry.managed_board_path = ws["board_path"]
                _ensure_managed_baseline(
                    entry.managed_workspace_root, board_path=entry.managed_board_path
                )
                return entry.managed_workspace_root, entry.managed_board_path
        return entry.managed_workspace_root, entry.managed_board_path

    def _apply_diff_board_token_fallback(self, data: dict[str, Any]) -> dict[str, Any]:
        """Fill missing repo_root / workdir board path from board_token when present."""
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        if fb_root is None and fb_board is None:
            return data
        out = dict(data)
        if not _vcs_opt_str(out, "repo_root") and fb_root:
            out["repo_root"] = fb_root
        base_root = Path(out["repo_root"]).resolve() if _vcs_opt_str(out, "repo_root") else None
        if fb_board:
            for ref_key, path_key in (("base_ref", "base_path"), ("head_ref", "head_path")):
                if _vcs_opt_str(out, ref_key):
                    continue
                raw_p = _vcs_opt_str(out, path_key)
                if raw_p is None:
                    out[path_key] = fb_board
                else:
                    resolved = _vcs_resolve_path(raw_p, base_root)
                    if not resolved.is_file():
                        out[path_key] = fb_board
        return out

    def _handle_vcs_init(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, _ = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        default_branch = _vcs_opt_str(data, "default_branch", "main") or "main"
        repo = HardwareRepo(repo_root)
        info = repo.init(default_branch=default_branch)
        payload = {
            "ok": True,
            "repo": {**info, "repo_root": str(repo.root_dir)},
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "created": info.get("created"), "branch": info.get("branch")}

    def _build_manifest_summary(
        self,
        repo_root: str | Path | None,
        *,
        board_path: str | Path | None = None,
        manifest_path: str | None = None,
    ) -> dict[str, Any]:
        base_root = Path(repo_root).resolve() if repo_root else None
        cand = _vcs_discover_manifest_path(manifest_path, base_root)
        if cand is None and board_path:
            bp = Path(board_path).resolve()
            for name in ("eprjphys.yaml", "eprjphys.yml"):
                c = bp.parent / name
                if c.is_file():
                    cand = c
                    break
        if cand is not None and cand.is_file():
            with contextlib.suppress(Exception):
                m = load_manifest(cand)
                return {
                    "exists": True,
                    "path": str(cand),
                    "targets": {name: cfg.to_dict() for name, cfg in m.targets.items()},
                    "gates": m.gates.to_dict(),
                    "protected_branches": list(m.project.protected_branches),
                }
        dm = default_manifest()
        return {
            "exists": False,
            "path": str(cand) if cand is not None else None,
            "targets": {name: cfg.to_dict() for name, cfg in dm.targets.items()},
            "gates": dm.gates.to_dict(),
            "protected_branches": list(dm.project.protected_branches),
        }

    def _handle_vcs_status(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        board_path_raw = _vcs_opt_str(data, "board_path")
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        include_git = bool(data.get("include_git", False))
        repo = HardwareRepo(repo_root)
        manifest_summary = self._build_manifest_summary(
            repo.root_dir,
            board_path=board_path_raw or fb_board,
            manifest_path=manifest_path_raw,
        )

        if not repo.is_initialized():
            payload: dict[str, Any] = {
                "ok": True,
                "initialized": False,
                "branch": None,
                "head_commit": None,
                "board_status": None,
                "locks": [],
                "branches": [],
                "tags": [],
            }
            if manifest_summary.get("exists"):
                payload["manifest_summary"] = manifest_summary
            if include_git:
                payload["git_revision"] = detect_git_revision(repo_root)
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "initialized": False}

        branch = repo.current_branch()
        head_commit: dict[str, Any] | None = None
        with contextlib.suppress(RefNotFoundError):
            head_commit = repo.get_commit("HEAD")

        board_status: dict[str, Any] | None = None
        if board_path_raw is not None:
            board_p = _vcs_resolve_path(board_path_raw, repo.root_dir)
            if not board_p.exists() and fb_board and Path(fb_board).is_file():
                board_p = Path(fb_board)
            if not board_p.exists():
                raise FileNotFoundError(f"Board path does not exist: {board_path_raw}")
            board_status = repo.status(board_p)
        elif fb_board and Path(fb_board).is_file():
            board_status = repo.status(Path(fb_board))

        locks = repo.list_locks(include_expired=False)
        branches = repo.list_branches()
        tags = repo.list_tags()

        pending_fence = read_fence(repo)
        payload = {
            "ok": True,
            "initialized": True,
            "branch": branch,
            "head_commit": head_commit,
            "board_status": board_status,
            "editor_pending": bool(pending_fence),
            "locks": locks,
            "branches": branches,
            "tags": tags,
            "manifest_summary": manifest_summary,
        }
        if pending_fence:
            payload["pending_fence"] = {
                "board": pending_fence.get("board"),
                "transaction_id": pending_fence.get("transaction_id"),
                "from_sha": pending_fence.get("from_sha"),
                "to_sha": pending_fence.get("to_sha"),
            }
        if include_git:
            payload["git_revision"] = detect_git_revision(repo_root)
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "initialized": True,
            "branch": branch,
            "lock_count": len(locks),
        }

    def _handle_vcs_log(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        ref = _vcs_opt_str(data, "ref")
        limit = (
            _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=500)
            if data.get("limit") is not None
            else 50
        )
        repo = HardwareRepo(repo_root)
        commits = repo.log(ref=ref, limit=limit)
        branch = repo.current_branch()
        payload = {
            "ok": True,
            "branch": branch,
            "commits": commits,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "branch": branch, "commit_count": len(commits)}

    def _handle_vcs_commit(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        if not board_path_raw:
            board_path_raw = _vcs_require_str(data, "board_path")
        message = _vcs_require_str(data, "message")
        author = _vcs_opt_str(data, "author", "engineer") or "engineer"
        owner = _vcs_opt_str(data, "owner")
        lock_token = _vcs_opt_str(data, "lock_token")
        require_lock = bool(data.get("require_lock", False))
        metadata = _vcs_opt_dict(data, "metadata")

        repo = HardwareRepo(repo_root)
        board_p = _vcs_resolve_path(board_path_raw, repo.root_dir)
        if not board_p.exists() and fb_board and Path(fb_board).is_file():
            board_p = Path(fb_board)
        token = _vcs_opt_str(data, "board_token")
        expected = _vcs_opt_str(data, "expected_source")
        with workspace_lock:
            if read_fence(repo):
                raise VcsError(
                    "工作区已恢复，请先完成画布同步再提交。",
                    error_code="EDITOR_SYNC_PENDING",
                )
            if token and repo.is_initialized() and repo._encryption_key():
                entry = self.server.board_cache.get(token)
                if (not entry or not entry.managed_board_path
                        or Path(entry.managed_board_path).resolve() != board_p.resolve()
                        or not _matches_managed_upload(entry, read_board_bytes(board_p))):
                    raise ValueError("画布或工作区已变化，请重新同步后提交。")
                expected = expected or entry.managed_source_sha256
            commit = repo.commit(
                board_p,
                message,
                author=author,
                owner=owner,
                lock_token=lock_token,
                require_lock=require_lock,
                metadata=metadata,
                expected_source=expected,
            )
        payload = {"ok": True, "commit": commit}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "commit_id": commit.get("commit_id")}

    def _handle_vcs_branches(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(repo_root)

        result: dict[str, Any] | None = None
        if action == "list":
            pass
        elif action == "create":
            name = _vcs_require_str(data, "name")
            start_ref = _vcs_opt_str(data, "start_ref")
            force = bool(data.get("force", False))
            result = repo.create_branch(name, start_ref=start_ref, force=force)
        elif action == "switch":
            name = _vcs_require_str(data, "name")
            result = repo.switch_branch(name)
        elif action == "delete":
            name = _vcs_require_str(data, "name")
            result = repo.delete_branch(name)
        else:
            raise BridgeValidationError(
                f"Invalid branch action '{action}'; "
                "expected 'list', 'create', 'switch', or 'delete'."
            )

        branches = repo.list_branches()
        current_branch = repo.current_branch()
        payload: dict[str, Any] = {
            "ok": True,
            "current_branch": current_branch,
            "branches": branches,
        }
        if result is not None:
            payload["result"] = result
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "current_branch": current_branch}

    def _handle_vcs_tags(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(repo_root)

        tag: dict[str, Any] | None = None
        if action == "list":
            pass
        elif action == "create":
            name = _vcs_require_str(data, "name")
            ref = _vcs_opt_str(data, "ref", "HEAD") or "HEAD"
            require_checks_passed = bool(data.get("require_checks_passed", False))
            required_checks = _vcs_opt_str_list(data, "required_checks")
            waiver = _vcs_opt_dict(data, "waiver")
            tag = repo.create_tag(
                name,
                ref=ref,
                require_checks_passed=require_checks_passed,
                required_checks=required_checks,
                waiver=waiver,
            )
        else:
            raise BridgeValidationError(
                f"Invalid tag action '{action}'; expected 'list' or 'create'."
            )

        tags = repo.list_tags()
        payload: dict[str, Any] = {
            "ok": True,
            "tags": tags,
        }
        if tag is not None:
            payload["tag"] = tag
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "tag_count": len(tags)}

    def _handle_vcs_revision(self, body: bytes) -> dict[str, Any]:
        """Export a verified copy or restore the same tracked PCB via the transaction gate."""
        from eprjphys.vcs.savepoint import savepoint

        data = self._decode_json_object(body)
        repo = HardwareRepo(_vcs_require_str(data, "repo_root"))
        action = _vcs_require_str(data, "action")
        target = repo.get_commit(_vcs_require_str(data, "ref"))
        cid = target["commit_id"]
        name = Path(target["board_relpath"]).name
        if action == "copy":
            raw = repo.get_blob(target["raw_blob"])
            if target["summary"]["raw_kind"] == "directory_zip":
                name += ".zip"
            elif hashlib.sha256(raw).hexdigest() != target["source_sha256"]:
                raise ValueError("历史文件校验失败。")
            self._send_json(HTTPStatus.OK, {
                "ok": True, "filename": f"{Path(name).stem}-{cid[:8]}{Path(name).suffix}",
                "content_base64": base64.b64encode(raw).decode("ascii"),
            })
            return {"ok": True, "commit_id": cid}

        preview = action == "preview_copper"
        if not preview and (action not in ("restore", "overwrite", "resume")
                            or data.get("confirmed") is not True):
            raise ValueError("请确认要恢复的版本。")
        force_editor_sync = action == "resume" and data.get("force_editor_sync") is True
        if ((action == "overwrite" or force_editor_sync)
                and data.get("overwrite_confirmed") is not True):
            raise ValueError("覆盖工作区需要再次确认。")
        board = _vcs_resolve_path(_vcs_require_str(data, "board_path"), repo.root_dir)
        if (board.is_symlink() or not board.is_file()
                or not board.resolve().is_relative_to(repo.root_dir)
                or repo.config_file.parent in board.resolve().parents):
            raise ValueError("请选择仓库内的 PCB 文件。")
        board = board.resolve()
        status = repo.status(board)
        head = _vcs_require_str(data, "expected_head")
        if head != status["head_commit_id"] or status["branch"] != _vcs_require_str(data, "branch"):
            raise ValueError("分支或最新版本已变化，请刷新后重试。")
        if (target["summary"]["raw_kind"] != "file"
                or target["board_relpath"] != status["board_relpath"]
                or repo.get_commit(head)["board_relpath"] != status["board_relpath"]):
            raise ValueError("只能恢复同一 PCB 文件的历史版本。")
        managed = bool(repo._encryption_key())
        pending = read_fence(repo)
        if pending and action != "resume" and not preview:
            raise ValueError("上次恢复尚未同步至编辑器，请先继续同步。")
        if (action == "resume" or preview) and (
            not pending or cid != head or pending["board"] != name
            or pending["to_sha"] != target["source_sha256"]
            or status["source_sha256"] != pending["to_sha"]
        ):
            raise ValueError("待同步的版本已变化，请刷新。")

        response = {"ok": True, "commit_id": cid}
        if preview:
            project = _vcs_require_str(data, "project_uuid")
            document = _vcs_require_str(data, "document_uuid")
            seed = _workspace_seed(name, project, document, None)
            key = _managed_project_key(seed, name, document)
            tx = _vcs_require_str(data, "restore_transaction_id")
            if (not managed or board != _managed_workspaces_root() / key / name
                    or tx != pending["transaction_id"] or not pending.get("to_editor_blob")):
                raise ValueError("覆铜核对的工程或恢复目标已变化。")
            summary = rebuilt_copper_summary(
                repo.get_blob(pending["to_editor_blob"]).decode(),
                _vcs_require_str(data, "editor_source"),
            )
            self._send_json(HTTPStatus.OK, {**response, "transaction_id": tx, "copper": summary})
            return response
        if managed:
            token = (_vcs_opt_str(data, "board_token") if force_editor_sync
                     else _vcs_require_str(data, "board_token"))
            entry = self.server.board_cache.get(token) if token else None
            if entry is None:
                if not force_editor_sync or not pending:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                req_proj = _vcs_opt_str(data, "project_uuid")
                req_doc = _vcs_opt_str(data, "document_uuid")
                if not req_proj or not req_doc:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                entry = self.server.board_cache.latest(
                    project_uuid=req_proj,
                    document_uuid=req_doc,
                )
                token = entry.board_token if entry else None
            if entry is None:
                # A restart drops board tokens, but not the verified pending revision.
                # Re-bind only a confirmed resume to its exact vault/project/document.
                seed = _workspace_seed(name, req_proj, req_doc, None)
                key = _managed_project_key(seed, name, req_doc)
                if board != _managed_workspaces_root() / key / name:
                    raise ValueError("当前编辑器与目标板卡不匹配。")
                project_uuid, document_uuid = req_proj, req_doc
            else:
                bound = entry.managed_board_path or (entry.pending_board_path if pending else None)
                if not bound or Path(bound).resolve() != board:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                if not pending and not _matches_managed_upload(entry, read_board_bytes(board)):
                    raise ValueError("画布与工作区内容不一致，请重新同步。")
                project_uuid, document_uuid = entry.project_uuid, entry.document_uuid
            if document_uuid:
                if (not project_uuid or project_uuid != data.get("project_uuid")
                        or document_uuid != data.get("document_uuid")):
                    raise ValueError("当前编辑器与目标板卡不匹配。")
                try:
                    board_bytes = read_board_bytes(board)
                    target_raw = repo.get_blob(target["raw_blob"])
                    expected_sha = pending["from_sha"] if pending else status["source_sha256"]
                    expected_raw = (
                        repo.get_blob(expected_sha)
                        if pending and repo.has_blob(expected_sha)
                        else (None if pending else board_bytes)
                    )
                    expected_digest = (
                        _canonical_upload_digest(expected_raw) if expected_raw is not None else None
                    )
                    target_digest = _canonical_upload_digest(target_raw)
                    expected_blob = (
                        pending.get("from_editor_blob") if pending
                        else repo.editor_blob(expected_sha, working=True)
                    )
                    try:
                        resolved_expected_source = editor_source(
                            repo,
                            expected_sha,
                            canonical_digest=expected_digest,
                            raw_bytes=expected_raw,
                            document_uuid=document_uuid,
                            blob=expected_blob,
                        )
                    except (FileNotFoundError, ValueError):
                        if not force_editor_sync:
                            raise
                        resolved_expected_source = ""
                    editor_payload = dict(
                        action="restore", board_token=token, project_uuid=project_uuid,
                        document_uuid=document_uuid,
                        expected_source=resolved_expected_source,
                        restore_source=editor_source(
                            repo,
                            target["source_sha256"],
                            canonical_digest=target_digest,
                            raw_bytes=target_raw,
                            document_uuid=document_uuid,
                            blob=target.get("editor_source_blob"),
                        ),
                    )
                    if force_editor_sync:
                        editor_payload["force"] = True
                    response["editor"] = editor_payload
                except (FileNotFoundError, ValueError) as exc:
                    raise ValueError("缺少编辑器源码，请先同步当前 PCB 或另存历史副本。") from exc
            else:
                response.update(filename=name, content_base64=base64.b64encode(
                    repo.get_blob(target["raw_blob"])
                ).decode("ascii"))

        if pending and "editor" in response:
            response["editor"]["transaction_id"] = pending["transaction_id"]
        if action != "resume":
            if status["source_sha256"] != _vcs_require_str(data, "expected_source"):
                raise ValueError("工作区内容已变化，请刷新后重试。")

            def stage_editor_request(repo, board, fence):
                # The panel writes only after this response. Keep the fence until re-export.
                if (fence["from_sha"] != status["source_sha256"]
                        or fence["to_sha"] != target["source_sha256"]):
                    raise ValueError("恢复内容已变化。")
                response["editor"]["transaction_id"] = fence["transaction_id"]

            req_owner = _vcs_opt_str(data, "owner") or "human:engineer"
            result = savepoint(dict(
                action="revert", repo_root=repo.root_dir, board_path=board, ref=cid,
                expected_head=head, expected_branch=status["branch"],
                expected_source=status["source_sha256"],
                snapshot_before_restore=action == "overwrite",
                document_uuid=data.get("document_uuid"),
                author=req_owner,
                owner=req_owner,
                revalidate=bool(data.get("revalidate", False)),
                editor_restore=stage_editor_request if "editor" in response else None,
            ))
            if not result.get("commit_id") or result.get("restored_from") != cid:
                raise ValueError(result.get("error") or "恢复失败，请刷新版本记录。")
            if result.get("editor_error"):
                raise ValueError(result["editor_error"])
            response.update(commit_id=result["commit_id"], backup_id=result.get("backup_id"),
                            revalidation=result.get("revalidation"))
        self._send_json(HTTPStatus.OK, response)
        return {"ok": True, "commit_id": response["commit_id"]}

    def _handle_vcs_checkout(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        ref = _vcs_require_str(data, "ref")
        output_path_raw = _vcs_require_str(data, "output_path")
        repo = HardwareRepo(repo_root)

        raw_out = Path(output_path_raw)
        if ".." in raw_out.parts:
            raise BridgeValidationError(
                f"Path traversal ('..') is forbidden in checkout 'output_path': {output_path_raw!r}"
            )
        if not raw_out.is_absolute():
            out_p = (repo.root_dir / raw_out).resolve()
            if not out_p.is_relative_to(repo.root_dir):
                raise BridgeValidationError(
                    "Relative checkout 'output_path' must stay inside 'repo_root'."
                )
        else:
            out_p = raw_out.resolve()
        if any(part.casefold() in {".git", ".eprjphys"} for part in out_p.parts):
            raise BridgeValidationError(
                "Checkout 'output_path' cannot target .git or .eprjphys metadata directories."
            )

        checkout = repo.checkout(ref, out_p)
        payload = {"ok": True, "checkout": checkout}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "commit_id": checkout.get("commit_id")}

    def _handle_vcs_locks(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(repo_root)

        lock_result: dict[str, Any] | None = None
        include_lock = False
        if action == "list":
            include_expired = bool(data.get("include_expired", False))
            locks = repo.list_locks(include_expired=include_expired)
        elif action == "acquire":
            target = _vcs_require_str(data, "target")
            owner = _vcs_require_str(data, "owner")
            scope = _vcs_opt_str(data, "scope", "board") or "board"
            base_sha256 = _vcs_opt_str(data, "base_sha256")
            reason = _vcs_opt_str(data, "reason", "") or ""
            ttl_seconds = (
                _parse_bounded_int(
                    data["ttl_seconds"], "ttl_seconds", min_val=1, max_val=86400 * 30
                )
                if data.get("ttl_seconds") is not None
                else 3600
            )
            force = bool(data.get("force", False))
            lock_result = repo.acquire_lock(
                target,
                owner,
                scope=scope,
                base_sha256=base_sha256,
                reason=reason,
                ttl_seconds=ttl_seconds,
                force=force,
            )
            include_lock = True
            locks = repo.list_locks(include_expired=False)
        elif action == "release":
            target = _vcs_opt_str(data, "target")
            owner = _vcs_opt_str(data, "owner")
            lock_id = _vcs_opt_str(data, "lock_id")
            force = bool(data.get("force", False))
            if target is None and lock_id is not None:
                matched = next(
                    (
                        item
                        for item in repo.list_locks(include_expired=True)
                        if item.get("lock_id") == lock_id
                    ),
                    None,
                )
                if matched is not None and matched.get("target"):
                    lock_result = repo.release_lock(
                        str(matched["target"]),
                        owner=owner,
                        lock_id=lock_id,
                        force=force,
                    )
                else:
                    lock_result = None
            else:
                req_target = _vcs_require_str(data, "target")
                lock_result = repo.release_lock(
                    req_target,
                    owner=owner,
                    lock_id=lock_id,
                    force=force,
                )
            include_lock = True
            locks = repo.list_locks(include_expired=False)
        else:
            raise BridgeValidationError(
                f"Invalid lock action '{action}'; expected 'list', 'acquire', or 'release'."
            )

        payload: dict[str, Any] = {
            "ok": True,
            "locks": locks,
        }
        if include_lock:
            payload["lock"] = lock_result
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "lock_count": len(locks)}

    def _handle_vcs_diff(self, body: bytes) -> dict[str, Any]:
        data = self._apply_diff_board_token_fallback(self._decode_json_object(body))
        include_geometry = bool(data.get("include_geometry", False))
        top_k: int | None = None
        if data.get("top_k") is not None:
            top_k = _parse_bounded_int(data["top_k"], "top_k", min_val=1, max_val=5000)

        active_intent_obj: PowerIntent | None = None
        if isinstance(data.get("intent"), Mapping):
            active_intent_obj, _ = intent_from_dict(data["intent"])
        else:
            tok = _vcs_opt_str(data, "board_token")
            if tok:
                cached_entry = self.server.board_cache.get(tok)
                if cached_entry is not None:
                    active_intent_obj = cached_entry.intent

        diff_conditions: dict[str, Any] = {}
        diff_result, _ = _vcs_compute_diff_bundle(
            data,
            solve_semaphore=self.server.solve_semaphore,
            conditions_out=diff_conditions,
            intent_override=active_intent_obj,
        )

        ecn_items = list(diff_result.get("ecn_items") or [])
        physics_attr = list(diff_result.get("physics_attribution") or [])
        if top_k is not None:
            ecn_items = ecn_items[:top_k]
            physics_attr = physics_attr[:top_k]

        payload: dict[str, Any] = {
            "ok": True,
            "summary": diff_result["summary"],
            "ecn_items": ecn_items,
            "bom_diff": diff_result["bom_diff"],
            "placement_diff": diff_result["placement_diff"],
            "netlist_diff": diff_result["netlist_diff"],
            "stackup_diff": diff_result["stackup_diff"],
            "layer_diff": diff_result["layer_diff"],
            "physics_attribution": physics_attr,
            "base_meta": diff_result["base_meta"],
            "head_meta": diff_result["head_meta"],
        }
        if diff_result.get("physics_verdict") is not None:
            payload["physics_verdict"] = diff_result["physics_verdict"]
        if include_geometry:
            payload["base_geometry"] = diff_result["base_geometry"]
            payload["head_geometry"] = diff_result["head_geometry"]
        payload["provenance"] = _vcs_diff_provenance(data, diff_result, diff_conditions)

        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "total_changes": diff_result["summary"].get("total_changes"),
            "include_geometry": include_geometry,
        }

    def _handle_vcs_visual_diff(self, body: bytes) -> dict[str, Any]:
        data = self._apply_diff_board_token_fallback(self._decode_json_object(body))
        repo_root = _vcs_opt_str(data, "repo_root")
        base_ref = _vcs_opt_str(data, "base_ref")
        head_ref = _vcs_opt_str(data, "head_ref")
        base_path = _vcs_opt_str(data, "base_path")
        head_path = _vcs_opt_str(data, "head_path")

        vdiff_conditions: dict[str, Any] = {}
        diff_result, history_ledger = _vcs_compute_diff_bundle(
            data,
            solve_semaphore=self.server.solve_semaphore,
            conditions_out=vdiff_conditions,
        )

        base_label = (
            _vcs_opt_str(data, "base_label")
            or base_ref
            or (Path(base_path).name if base_path else "Base")
        )
        head_label = (
            _vcs_opt_str(data, "head_label")
            or head_ref
            or (Path(head_path).name if head_path else "Head")
        )
        title = (
            _vcs_opt_str(data, "title")
            or f"EprjPhys Visual PCB Diff ({base_label} -> {head_label})"
        )

        html_text = render_visual_diff_html(
            diff_result,
            title=title,
            base_label=base_label,
            head_label=head_label,
            history_ledger=history_ledger,
        )
        html_bytes = len(html_text.encode("utf-8"))

        out_path_raw = _vcs_opt_str(data, "out_path")
        written_out_path: str | None = None
        if out_path_raw is not None:
            raw_out = Path(out_path_raw)
            if ".." in raw_out.parts:
                raise BridgeValidationError(
                    "Path traversal ('..') is forbidden in visual-diff 'out_path': "
                    f"{out_path_raw!r}"
                )
            if not raw_out.is_absolute():
                if repo_root is None:
                    raise BridgeValidationError(
                        "Relative visual-diff 'out_path' requires 'repo_root'."
                    )
                base_dir = Path(repo_root).resolve()
                out_p = (base_dir / raw_out).resolve()
                if not out_p.is_relative_to(base_dir):
                    raise BridgeValidationError(
                        "Relative visual-diff 'out_path' must stay inside 'repo_root'."
                    )
            else:
                out_p = raw_out.resolve()
            if out_p.suffix.lower() not in {".html", ".htm"}:
                raise BridgeValidationError(
                    "Visual-diff 'out_path' must use a '.html' or '.htm' extension."
                )
            if any(part.casefold() in {".git", ".eprjphys"} for part in out_p.parts):
                raise BridgeValidationError(
                    "Visual-diff 'out_path' cannot target .git or .eprjphys metadata directories."
                )
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(html_text, encoding="utf-8", newline="\n")
            written_out_path = str(out_p)

        if data.get("return_html") is not None:
            return_html = bool(data["return_html"])
        else:
            return_html = out_path_raw is None

        payload: dict[str, Any] = {
            "ok": True,
            "summary": diff_result["summary"],
            "out_path": written_out_path,
            "html_bytes": html_bytes,
            "provenance": _vcs_diff_provenance(data, diff_result, vdiff_conditions),
        }
        if return_html:
            payload["html"] = html_text

        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "html_bytes": html_bytes,
            "wrote_file": written_out_path is not None,
        }

    def _handle_vcs_ledger(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        action = (_vcs_opt_str(data, "action", "ledger") or "ledger").lower()
        repo = HardwareRepo(repo_root)

        if action == "ledger":
            branch = _vcs_opt_str(data, "branch")
            commit_id = _vcs_opt_str(data, "commit_id")
            limit = (
                _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=1000)
                if data.get("limit") is not None
                else 100
            )
            ledger = repo.read_ledger(branch=branch, commit_id=commit_id, limit=limit)
            payload: dict[str, Any] = {"ok": True, "ledger": ledger}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "count": len(ledger)}

        if action == "experiments":
            experiments = repo.list_experiments()
            payload = {"ok": True, "experiments": experiments}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "count": len(experiments)}

        if action == "record_experiment":
            name = _vcs_require_str(data, "name")
            base_ref = _vcs_opt_str(data, "base_ref", "HEAD") or "HEAD"
            params = _vcs_opt_dict(data, "params") or {}
            metrics = _vcs_opt_dict(data, "metrics") or {}
            notes = _vcs_opt_str(data, "notes", "") or ""
            experiment = repo.record_experiment(
                name,
                base_ref,
                params,
                metrics,
                notes=notes,
            )
            experiments = repo.list_experiments()
            payload = {
                "ok": True,
                "experiment": experiment,
                "experiments": experiments,
            }
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "exp_id": experiment.get("exp_id")}

        raise BridgeValidationError(
            f"Invalid ledger action '{action}'; expected 'ledger', 'experiments', or "
            "'record_experiment'."
        )

    def _handle_ci_run(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        if not board_path_raw:
            board_path_raw = _vcs_require_str(data, "board_path")
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        intent_override: Any | None = None
        raw_intent_field = data.get("intent")
        if isinstance(raw_intent_field, Mapping):
            intent_override = raw_intent_field
            intent_raw = _vcs_opt_str(data, "power_intent") or _vcs_opt_str(data, "intent_path")
        else:
            intent_raw = (
                _vcs_opt_str(data, "intent")
                or _vcs_opt_str(data, "power_intent")
                or _vcs_opt_str(data, "intent_path")
            )
            if intent_raw is None:
                tok = _vcs_opt_str(data, "board_token")
                if tok:
                    cached_entry = self.server.board_cache.get(tok)
                    if cached_entry is not None:
                        intent_override = cached_entry.intent
        rule_overrides = _vcs_opt_dict(data, "rule_overrides")
        layout_limit_overrides = _vcs_opt_dict(data, "layout_limits")
        if layout_limit_overrides is None and isinstance(rule_overrides, Mapping):
            nested_ll = rule_overrides.get("layout_limits")
            if isinstance(nested_ll, Mapping):
                layout_limit_overrides = dict(nested_ll)
        target = _vcs_opt_str(data, "target", "pr-fast") or "pr-fast"
        base_board_raw = _vcs_opt_str(data, "base_board")
        base_ref = _vcs_opt_str(data, "base_ref")
        commit_id = _vcs_opt_str(data, "commit_id")
        out_dir_raw = _vcs_opt_str(data, "out_dir")
        write_visual_diff = bool(data.get("write_visual_diff", False))
        include_emitters = bool(data.get("include_emitters", False))
        require_full_signoff = bool(data.get("require_full_signoff", False))
        async_job = bool(data.get("async_job", False))
        host_drc = _vcs_opt_dict(data, "host_drc")

        base_root = Path(repo_root).resolve() if repo_root is not None else None
        board_p = _vcs_resolve_path(board_path_raw, base_root)
        if not board_p.exists() and fb_board and Path(fb_board).is_file():
            board_p = Path(fb_board)
        manifest_p = _vcs_discover_manifest_path(manifest_path_raw, base_root)
        manifest_obj = None
        if intent_raw is not None:
            resolved_intent = _vcs_resolve_path(intent_raw, base_root)
            if manifest_p is not None and manifest_p.is_file():
                with contextlib.suppress(Exception):
                    manifest_obj = load_manifest(manifest_p)
                    manifest_obj.project.intent = str(resolved_intent)
            elif manifest_p is None:
                manifest_obj = default_manifest(board_path=board_p.name)
                manifest_obj.project.intent = str(resolved_intent)
        elif base_root is not None:
            fallback_intent = base_root / "power-intent.yaml"
            if fallback_intent.is_file():
                if manifest_p is None:
                    manifest_obj = default_manifest(board_path=board_p.name)
                    manifest_obj.project.intent = str(fallback_intent)
                elif manifest_p.is_file():
                    with contextlib.suppress(Exception):
                        loaded_m = load_manifest(manifest_p)
                        if not loaded_m.project.intent:
                            loaded_m.project.intent = str(fallback_intent)
                            manifest_obj = loaded_m

        base_p = (
            _vcs_resolve_path(base_board_raw, base_root) if base_board_raw is not None else None
        )
        out_p: Path | None = None
        if out_dir_raw is not None:
            out_p = Path(out_dir_raw)
            if not out_p.is_absolute() and base_root is not None:
                out_p = base_root / out_p

        ci_board_for_gate: BoardGeometry | None = None
        inspected_board = None
        ci_tok = _vcs_opt_str(data, "board_token")
        if ci_tok:
            ci_cached = self.server.board_cache.get(ci_tok)
            if ci_cached is not None:
                ci_board_for_gate = ci_cached.board
                if (
                    ci_cached.source_sha256
                    and board_p.suffix.lower() in {".epro2", ".eprj3"}
                    and board_p.suffix.lower() == Path(ci_cached.filename).suffix.lower()
                ):
                    inspected_board = ci_cached.source_sha256, ci_cached.board
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, ci_board_for_gate)

        if async_job:
            job_id = f"ci_{uuid.uuid4().hex[:12]}"
            initial_progress: dict[str, Any] = {
                "state": "queued",
                "current_stage_index": 0,
                "total_stages": 0,
                "current_stage": "",
                "current_stage_id": "",
                "completed_stages": 0,
                "percent": 0,
                "stages": [],
            }
            job_entry: dict[str, Any] = {
                "vault": vault_key_fingerprint(),
                "job_id": job_id,
                "status": "running",
                "progress": dict(initial_progress),
                "report": None,
                "provenance": None,
                "emitters": None,
                "error": None,
            }
            server_ref = self.server
            with server_ref._ci_jobs_lock:
                server_ref.ci_jobs[job_id] = job_entry
                server_ref.ci_jobs.move_to_end(job_id)
                while len(server_ref.ci_jobs) > 64:
                    server_ref.ci_jobs.popitem(last=False)

            def _on_progress(prog: dict[str, Any]) -> None:
                with server_ref._ci_jobs_lock:
                    job_entry["progress"] = copy.deepcopy(prog)

            def _run_async_ci() -> None:
                try:
                    with server_ref.solve_semaphore:
                        report_async = run_ci_pipeline(
                            board_p,
                            _inspected_board=inspected_board,
                            manifest_path=manifest_p,
                            manifest=manifest_obj,
                            target=target,
                            base_board=base_p,
                            repo_root=repo_root,
                            base_ref=base_ref,
                            out_dir=out_p,
                            write_visual_diff=write_visual_diff,
                            commit_id=commit_id,
                            require_full_signoff=require_full_signoff,
                            on_progress=_on_progress,
                            host_drc=host_drc,
                            intent_override=intent_override,
                            rule_overrides=rule_overrides,
                            layout_limit_overrides=layout_limit_overrides,
                        )
                    if commit_id is not None:
                        ci_rev_async: dict[str, Any] = {
                            "kind": "commit",
                            "sha": commit_id,
                            "dirty": None,
                        }
                    else:
                        ci_rev_async = _working_revision(repo_root, str(board_p))
                    prov_async = _build_provenance(
                        scope="board",
                        net=None,
                        revision=ci_rev_async,
                        conditions=dict(report_async.get("conditions") or {}),
                        geometry_hash=str(report_async.get("source_sha256") or "") or None,
                        computed_at=None,
                        source="solved",
                        geometry_hash_kind="source_sha256",
                    )
                    emitters_async = (
                        {
                            "sarif_json": emit_sarif_210(report_async),
                            "junit_xml": emit_junit_xml(report_async),
                            "pr_comment_md": emit_pr_comment_markdown(report_async),
                        }
                        if include_emitters
                        else None
                    )
                    with server_ref._ci_jobs_lock:
                        job_entry["status"] = "done"
                        job_entry["report"] = report_async
                        job_entry["provenance"] = prov_async
                        job_entry["emitters"] = emitters_async
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"]["state"] = "done"
                            job_entry["progress"]["percent"] = 100
                except Exception as exc:
                    with server_ref._ci_jobs_lock:
                        job_entry["status"] = "error"
                        job_entry["error"] = sanitize_error_text(str(exc))
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"]["state"] = "error"

            async_owner = self._request_session_id()

            def _queued_ci() -> None:
                try:
                    lane = "write" if out_p or write_visual_diff else "background"
                    server_ref.scheduler.run(async_owner, "签核", _run_async_ci, lane)
                except JobRejectedError as exc:
                    with server_ref._ci_jobs_lock:
                        job_entry.update(status="error", error=str(exc))

            with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
                worker = threading.Thread(
                    target=contextvars.copy_context().run,
                    args=(_queued_ci,),
                    name=f"eprjphys-{job_id}",
                    daemon=True,
                )
                worker.start()
            async_payload: dict[str, Any] = {
                "ok": True,
                "job_id": job_id,
                "status": "running",
                "progress": initial_progress,
            }
            _stamp_performance_metadata(async_payload, perf_budget)
            self._send_json(HTTPStatus.OK, async_payload)
            return {
                "ok": True,
                "target": target,
                "job_id": job_id,
                "status": "running",
            }

        with (
            self.server.solve_semaphore,
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            report = run_ci_pipeline(
                board_p,
                _inspected_board=inspected_board,
                manifest_path=manifest_p,
                manifest=manifest_obj,
                target=target,
                base_board=base_p,
                repo_root=repo_root,
                base_ref=base_ref,
                out_dir=out_p,
                write_visual_diff=write_visual_diff,
                commit_id=commit_id,
                require_full_signoff=require_full_signoff,
                host_drc=host_drc,
                intent_override=intent_override,
                rule_overrides=rule_overrides,
                layout_limit_overrides=layout_limit_overrides,
            )

        if commit_id is not None:
            ci_revision: dict[str, Any] = {"kind": "commit", "sha": commit_id, "dirty": None}
        else:
            ci_revision = _working_revision(repo_root, str(board_p))
        payload: dict[str, Any] = {
            "ok": True,
            "report": report,
            "provenance": _build_provenance(
                scope="board",
                net=None,
                revision=ci_revision,
                conditions=dict(report.get("conditions") or {}),
                geometry_hash=str(report.get("source_sha256") or "") or None,
                computed_at=None,
                source="solved",
                geometry_hash_kind="source_sha256",
            ),
        }
        _stamp_performance_metadata(payload, perf_budget)
        if include_emitters:
            payload["emitters"] = {
                "sarif_json": emit_sarif_210(report),
                "junit_xml": emit_junit_xml(report),
                "pr_comment_md": emit_pr_comment_markdown(report),
            }
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "target": target,
            "status": report.get("status"),
            "exit_code": report.get("exit_code"),
        }

    def _resolve_manifest_io_path(
        self,
        data: Mapping[str, Any],
        *,
        for_save: bool,
    ) -> tuple[Path | None, Path | None, str]:
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        repo_root_raw = _vcs_opt_str(data, "repo_root") or fb_root
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        base_root = Path(repo_root_raw).resolve() if repo_root_raw else None
        board_name = Path(board_path_raw).name if board_path_raw else "board.epro2"

        if manifest_path_raw is not None:
            raw_p = Path(manifest_path_raw)
            resolved = (
                (base_root / raw_p).resolve()
                if (not raw_p.is_absolute() and base_root is not None)
                else raw_p.resolve()
            )
            if for_save:
                if resolved.suffix.lower() not in {".yaml", ".yml"}:
                    raise BridgeValidationError(
                        "Manifest path must end with .yaml or .yml.",
                        error_code="MANIFEST_INVALID",
                    )
                if base_root is not None and not resolved.is_relative_to(base_root):
                    raise BridgeValidationError(
                        "Manifest path must not escape repo_root.",
                        error_code="MANIFEST_INVALID",
                    )
            return resolved, base_root, board_name

        if base_root is not None:
            for fname in ("eprjphys.yaml", "eprjphys.yml"):
                cand = base_root / fname
                if cand.is_file():
                    return cand, base_root, board_name
            return base_root / "eprjphys.yaml", base_root, board_name

        if board_path_raw:
            bp_parent = Path(board_path_raw).resolve().parent
            for fname in ("eprjphys.yaml", "eprjphys.yml"):
                cand = bp_parent / fname
                if cand.is_file():
                    return cand, base_root, board_name
            return bp_parent / "eprjphys.yaml", base_root, board_name

        return None, base_root, board_name

    def _handle_ci_manifest_read(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        target_path, _, board_name = self._resolve_manifest_io_path(data, for_save=False)
        catalog = _get_layout_limits_catalog()

        if target_path is not None and target_path.is_file():
            raw_text = target_path.read_text(encoding="utf-8")
            manifest_dict: dict[str, Any] | None = None
            val_errors: list[str] = []
            try:
                loaded = yaml.safe_load(raw_text)
                if not isinstance(loaded, Mapping):
                    val_errors = ["Manifest root document must be a YAML mapping."]
                else:
                    parsed = parse_manifest_dict(loaded)
                    val_errors = validate_manifest(parsed)
                    manifest_dict = parsed.to_dict()
            except Exception as exc:
                val_errors = [str(exc)]
            payload: dict[str, Any] = {
                "ok": True,
                "exists": True,
                "path": str(target_path),
                "manifest": manifest_dict,
                "yaml_text": raw_text,
                "validation_errors": val_errors,
                "layout_limits_catalog": catalog,
            }
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "exists": True, "valid": not val_errors}

        project_name = _vcs_opt_str(data, "project_name") or Path(board_name).stem
        dm = default_manifest(board_path=board_name, project_name=project_name)
        starter_yaml = generate_starter_manifest(
            board_path=board_name, project_name=dm.project.name
        )
        payload = {
            "ok": True,
            "exists": False,
            "path": str(target_path) if target_path is not None else None,
            "manifest": dm.to_dict(),
            "yaml_text": starter_yaml,
            "validation_errors": [],
            "layout_limits_catalog": catalog,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "exists": False, "valid": True}

    def _handle_ci_manifest_save(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        try:
            target_path, _, _ = self._resolve_manifest_io_path(data, for_save=True)
        except BridgeValidationError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "error": {
                        "code": "MANIFEST_INVALID",
                        "message": sanitize_error_text(str(exc)),
                        "details": {"validation_errors": [sanitize_error_text(str(exc))]},
                    },
                    "error_code": "MANIFEST_INVALID",
                    "message": sanitize_error_text(str(exc)),
                    "validation_errors": [sanitize_error_text(str(exc))],
                },
            )
            return {"ok": False, "error_code": "MANIFEST_INVALID"}

        if target_path is None:
            msg = "Unable to resolve target path for eprjphys.yaml."
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "error": {
                        "code": "MANIFEST_INVALID",
                        "message": msg,
                        "details": {"validation_errors": [msg]},
                    },
                    "error_code": "MANIFEST_INVALID",
                    "message": msg,
                    "validation_errors": [msg],
                },
            )
            return {"ok": False, "error_code": "MANIFEST_INVALID"}

        mode = str(
            data.get("mode") or ("yaml" if data.get("yaml_text") is not None else "structured")
        ).strip().lower()
        val_errors: list[str] = []
        parsed_manifest = None
        raw_yaml_to_save: str | None = None

        if mode == "yaml":
            yaml_text = data.get("yaml_text")
            if not isinstance(yaml_text, str) or not yaml_text.strip():
                val_errors = ["Missing required string field 'yaml_text' for yaml mode."]
            else:
                try:
                    loaded = yaml.safe_load(yaml_text)
                    if not isinstance(loaded, Mapping):
                        val_errors = ["Manifest root document must be a YAML mapping."]
                    else:
                        parsed_manifest = parse_manifest_dict(loaded)
                        val_errors = validate_manifest(parsed_manifest)
                        raw_yaml_to_save = yaml_text
                except Exception as exc:
                    val_errors = [str(exc)]
        elif mode == "structured":
            manifest_raw = data.get("manifest")
            if not isinstance(manifest_raw, Mapping):
                val_errors = ["Missing required mapping field 'manifest' for structured mode."]
            else:
                try:
                    parsed_manifest = parse_manifest_dict(manifest_raw)
                    val_errors = validate_manifest(parsed_manifest)
                except Exception as exc:
                    val_errors = [str(exc)]
        else:
            val_errors = [f"Invalid mode '{mode}'; expected 'structured' or 'yaml'."]

        if val_errors or parsed_manifest is None:
            safe_errors = [sanitize_error_text(e) for e in val_errors]
            err_msg = "; ".join(safe_errors) or "Invalid manifest."
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "error": {
                        "code": "MANIFEST_INVALID",
                        "message": err_msg,
                        "details": {"validation_errors": safe_errors},
                    },
                    "error_code": "MANIFEST_INVALID",
                    "message": err_msg,
                    "validation_errors": safe_errors,
                },
            )
            return {"ok": False, "error_code": "MANIFEST_INVALID"}

        created = not target_path.exists()
        written_yaml = save_manifest(target_path, parsed_manifest, raw_yaml=raw_yaml_to_save)
        payload: dict[str, Any] = {
            "ok": True,
            "exists": True,
            "created": created,
            "path": str(target_path),
            "manifest": parsed_manifest.to_dict(),
            "yaml_text": written_yaml,
            "validation_errors": [],
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "created": created, "mode": mode}

    def _handle_ci_templates(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        board_path = _vcs_opt_str(data, "board_path", "board.epro2") or "board.epro2"
        project_name = _vcs_opt_str(data, "project_name") or Path(board_path).stem
        provider = _vcs_opt_str(data, "provider", "all") or "all"
        target = _vcs_opt_str(data, "target", "physics-full") or "physics-full"
        manifest_path = _vcs_opt_str(data, "manifest_path", "eprjphys.yaml") or "eprjphys.yaml"

        manifest_yaml = generate_starter_manifest(
            board_path=board_path,
            project_name=project_name,
        )
        workflows = generate_ci_workflow_templates(
            provider=provider,
            manifest_path=manifest_path,
            target=target,
        )
        payload = {
            "ok": True,
            "manifest_yaml": manifest_yaml,
            "workflows": workflows,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "provider": provider, "workflow_count": len(workflows)}


def _vcs_require_str(data: Mapping[str, Any], field_name: str) -> str:
    raw = data.get(field_name)
    if not isinstance(raw, str) or not raw.strip():
        raise BridgeValidationError(f"Missing or invalid required string field '{field_name}'.")
    return raw.strip()


def _vcs_opt_str(
    data: Mapping[str, Any],
    field_name: str,
    default: str | None = None,
) -> str | None:
    raw = data.get(field_name)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a string.")
    cleaned = raw.strip()
    return cleaned if cleaned else default


def _vcs_opt_dict(data: Mapping[str, Any], field_name: str) -> dict[str, Any] | None:
    raw = data.get(field_name)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a JSON object.")
    return dict(raw)


def _vcs_opt_str_list(data: Mapping[str, Any], field_name: str) -> list[str] | None:
    raw = data.get(field_name)
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a list of strings.")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise BridgeValidationError(f"Each item in '{field_name}' must be a string.")
        cleaned = item.strip()
        if cleaned:
            out.append(cleaned)
    return out


def _vcs_resolve_path(raw_path: str, repo_root: Path | None = None) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute() and repo_root is not None:
        if ".." in candidate.parts:
            raise BridgeValidationError(
                f"Path traversal ('..') is forbidden in relative VCS path: {raw_path!r}"
            )
        base = repo_root.resolve()
        joined = (base / candidate).resolve()
        if not joined.is_relative_to(base):
            raise BridgeValidationError(
                f"Relative VCS path escapes repository root: {raw_path!r}"
            )
        return joined
    return candidate


def _vcs_discover_manifest_path(
    manifest_path_raw: str | None,
    repo_root: Path | None,
) -> Path | None:
    if manifest_path_raw is not None:
        return _vcs_resolve_path(manifest_path_raw, repo_root)
    if repo_root is not None:
        for fname in ("eprjphys.yaml", "eprjphys.yml"):
            candidate = repo_root / fname
            if candidate.is_file():
                return candidate
    return None


def _vcs_discover_intent_path(
    intent_raw: str | None,
    *,
    manifest_path: Path | None,
    manifest_intent: str | None,
    repo_root: Path | None,
) -> Path | None:
    if intent_raw is not None:
        return _vcs_resolve_path(intent_raw, repo_root)
    if manifest_intent:
        raw = Path(manifest_intent)
        if raw.is_absolute():
            if raw.is_file():
                return raw
        else:
            if manifest_path is not None:
                cand = manifest_path.parent / raw
                if cand.is_file():
                    return cand
            if repo_root is not None:
                cand = repo_root / raw
                if cand.is_file():
                    return cand
    if repo_root is not None:
        cand = repo_root / "power-intent.yaml"
        if cand.is_file():
            return cand
    return None


def _vcs_safe_checkout_name(relpath: Any, *, fallback: str) -> str:
    raw = str(relpath or "").strip().replace("\\", "/")
    name = Path(raw).name if raw else ""
    if name in {"", ".", ".."}:
        return fallback
    return name


def _vcs_compute_diff_bundle(
    data: Mapping[str, Any],
    *,
    solve_semaphore: threading.Semaphore | None = None,
    conditions_out: dict[str, Any] | None = None,
    intent_override: PowerIntent | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    repo_root = _vcs_opt_str(data, "repo_root")
    base_ref = _vcs_opt_str(data, "base_ref")
    head_ref = _vcs_opt_str(data, "head_ref")
    base_path_raw = _vcs_opt_str(data, "base_path")
    head_path_raw = _vcs_opt_str(data, "head_path")
    include_physics = bool(data.get("include_physics", False))
    move_tolerance_mm = 0.05
    if data.get("move_tolerance_mm") is not None:
        move_tolerance_mm = _parse_finite_float(
            data["move_tolerance_mm"], "move_tolerance_mm", min_val=0.0, max_val=1000.0
        )
    if conditions_out is not None:
        conditions_out["move_tolerance_mm"] = float(move_tolerance_mm)

    if base_ref is None and base_path_raw is None:
        raise BridgeValidationError("Provide either 'base_ref' or 'base_path'.")
    if head_ref is None and head_path_raw is None:
        raise BridgeValidationError("Provide either 'head_ref' or 'head_path'.")
    if (base_ref is not None or head_ref is not None) and repo_root is None:
        raise BridgeValidationError(
            "Parameter 'repo_root' is required when comparing repository refs."
        )

    repo = HardwareRepo(repo_root) if repo_root is not None else None
    repo_base = repo.root_dir if repo is not None else None

    if base_ref is not None:
        assert repo is not None
        base_snapshot = repo.load_snapshot(base_ref)
    else:
        assert base_path_raw is not None
        base_p = _vcs_resolve_path(base_path_raw, repo_base)
        if not base_p.exists():
            raise FileNotFoundError(f"Base board path does not exist: {base_path_raw}")
        base_snapshot = extract_board_snapshot(base_p)

    if head_ref is not None:
        assert repo is not None
        head_snapshot = repo.load_snapshot(head_ref)
    else:
        assert head_path_raw is not None
        head_p = _vcs_resolve_path(head_path_raw, repo_base)
        if not head_p.exists():
            raise FileNotFoundError(f"Head board path does not exist: {head_path_raw}")
        head_snapshot = extract_board_snapshot(head_p)

    diff_result = compute_semantic_diff(
        base_snapshot, head_snapshot, move_tolerance_mm=move_tolerance_mm
    )

    if include_physics:
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        raw_intent_field = data.get("intent")
        intent_raw = (
            (_vcs_opt_str(data, "power_intent") or _vcs_opt_str(data, "intent_path"))
            if isinstance(raw_intent_field, Mapping)
            else (
                _vcs_opt_str(data, "intent")
                or _vcs_opt_str(data, "power_intent")
                or _vcs_opt_str(data, "intent_path")
            )
        )
        manifest_p = _vcs_discover_manifest_path(manifest_path_raw, repo_base)
        discovered_manifest = None
        if manifest_p is not None:
            if manifest_path_raw is not None:
                discovered_manifest = load_manifest(manifest_p)
            else:
                with contextlib.suppress(Exception):
                    discovered_manifest = load_manifest(manifest_p)

        target_cfg = None
        if discovered_manifest is not None:
            requested_target = _vcs_opt_str(data, "target")
            if requested_target and requested_target in discovered_manifest.targets:
                target_cfg = discovered_manifest.targets[requested_target]
            elif "physics-full" in discovered_manifest.targets and (
                "physics" in discovered_manifest.targets["physics-full"].stages
            ):
                target_cfg = discovered_manifest.targets["physics-full"]
            elif "tapeout-signoff" in discovered_manifest.targets:
                target_cfg = discovered_manifest.targets["tapeout-signoff"]
            else:
                for cfg in discovered_manifest.targets.values():
                    if "physics" in cfg.stages:
                        target_cfg = cfg
                        break

        if data.get("dx_mm") is not None:
            dx_mm = _parse_finite_float(
                data["dx_mm"], "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
            )
        elif target_cfg is not None:
            dx_mm = float(target_cfg.dx_mm)
        else:
            dx_mm = 0.5

        if data.get("coupled") is not None:
            coupled = bool(data["coupled"])
        elif target_cfg is not None:
            coupled = bool(target_cfg.coupled)
        else:
            coupled = False

        if data.get("include_return_path") is not None:
            include_return_path = bool(data["include_return_path"])
        elif target_cfg is not None:
            include_return_path = bool(target_cfg.include_return_path)
        else:
            include_return_path = True

        if data.get("include_impedance") is not None:
            include_impedance = bool(data["include_impedance"])
        elif target_cfg is not None:
            include_impedance = bool(target_cfg.include_impedance)
        else:
            include_impedance = True

        if conditions_out is not None:
            conditions_out.update(
                {
                    "include_physics": True,
                    "dx_mm": float(dx_mm),
                    "coupled": bool(coupled),
                    "include_return_path": bool(include_return_path),
                    "include_impedance": bool(include_impedance),
                }
            )

        intent_p = _vcs_discover_intent_path(
            intent_raw,
            manifest_path=manifest_p,
            manifest_intent=(
                discovered_manifest.project.intent if discovered_manifest is not None else None
            ),
            repo_root=repo_base,
        )

        with (
            contextlib.ExitStack() as stack,
            tempfile.TemporaryDirectory(prefix="eprjphys_bridge_diff_") as tmpdir,
        ):
            tmp_root = Path(tmpdir)
            effective_intent_p = intent_p
            if intent_raw is None and intent_override is not None:
                tmp_intent_file = tmp_root / "power-intent.yaml"
                save_intent(intent_override, tmp_intent_file)
                effective_intent_p = tmp_intent_file
            phys_base: Path | None = None
            phys_head: Path | None = None

            if base_ref is not None and repo is not None:
                base_commit = repo.get_commit(base_ref)
                base_fname = _vcs_safe_checkout_name(
                    base_commit.get("board_relpath"),
                    fallback="base.epro2",
                )
                phys_base = tmp_root / "base" / base_fname
                repo.checkout(base_ref, phys_base)
            elif base_path_raw is not None:
                phys_base = _vcs_resolve_path(base_path_raw, repo_base)

            if head_ref is not None and repo is not None:
                head_commit = repo.get_commit(head_ref)
                head_fname = _vcs_safe_checkout_name(
                    head_commit.get("board_relpath"),
                    fallback="head.epro2",
                )
                phys_head = tmp_root / "head" / head_fname
                repo.checkout(head_ref, phys_head)
            elif head_path_raw is not None:
                phys_head = _vcs_resolve_path(head_path_raw, repo_base)

            if (
                phys_base is not None
                and phys_head is not None
                and phys_base.exists()
                and phys_head.exists()
            ):
                phys_base = stack.enter_context(materialized_board_path(phys_base))
                phys_head = stack.enter_context(materialized_board_path(phys_head))
                if solve_semaphore is not None:
                    with solve_semaphore:
                        physics_diff = run_board_diff(
                            phys_base,
                            phys_head,
                            intent_path=effective_intent_p,
                            dx_mm=dx_mm,
                            coupled=coupled,
                            include_return_path=include_return_path,
                            include_impedance=include_impedance,
                        )
                else:
                    physics_diff = run_board_diff(
                        phys_base,
                        phys_head,
                        intent_path=effective_intent_p,
                        dx_mm=dx_mm,
                        coupled=coupled,
                        include_return_path=include_return_path,
                        include_impedance=include_impedance,
                    )
                diff_result = attach_physics_diff(diff_result, physics_diff)

    history_ledger: list[dict[str, Any]] | None = None
    if repo is not None and repo.is_initialized():
        with contextlib.suppress(Exception):
            history_ledger = repo.read_ledger(limit=50)

    return diff_result, history_ledger


def _vcs_ref_revision(repo_root: str | None, ref: str) -> dict[str, Any]:
    sha: str | None = None
    if repo_root:
        with contextlib.suppress(Exception):
            sha = HardwareRepo(repo_root).resolve_ref(ref)
    return {"kind": "commit", "sha": sha or ref, "dirty": False, "ref": ref}


def _vcs_diff_provenance(
    data: Mapping[str, Any],
    diff_result: Mapping[str, Any],
    conditions: Mapping[str, Any],
) -> dict[str, Any]:
    """Provenance for board-scope semantic / visual diffs (always freshly solved)."""
    repo_root = _vcs_opt_str(data, "repo_root")
    head_ref = _vcs_opt_str(data, "head_ref")
    base_ref = _vcs_opt_str(data, "base_ref")
    head_meta = diff_result.get("head_meta") or {}
    base_meta = diff_result.get("base_meta") or {}
    head_canon = head_meta.get("canonical_sha256") if isinstance(head_meta, Mapping) else None
    base_canon = base_meta.get("canonical_sha256") if isinstance(base_meta, Mapping) else None
    if head_ref is not None:
        revision = _vcs_ref_revision(repo_root, head_ref)
    else:
        revision = _working_revision(
            repo_root,
            _vcs_opt_str(data, "head_path"),
            canonical_sha256=head_canon,
        )
    if base_ref is not None:
        base_revision = _vcs_ref_revision(repo_root, base_ref)
    else:
        base_revision = {"kind": "working", "sha": None, "dirty": None}
    cond = dict(conditions) if conditions else {"include_physics": False}
    return _build_provenance(
        scope="board",
        net=None,
        revision=revision,
        conditions=cond,
        geometry_hash=head_canon or None,
        computed_at=None,
        source="solved",
        geometry_hash_kind="canonical_sha256",
        base_revision=base_revision,
        base_geometry_hash=base_canon or None,
    )


def create_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    max_cached_boards: int = 8,
    cache: BoardCache | None = None,
    analysis_cache: AnalysisCache | None = None,
    cache_dir: Path | str | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    quiet: bool = False,
    mcp_host: Any = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    ota_root: Path | str | None = None,
    ota_catalog_store: OtaCatalogStore | None = None,
    ota_sync_client: OtaRemoteSyncClient | None = None,
    ota_scheduler: OtaAutoUpdateScheduler | None = None,
    ota_auto_update_config: OtaAutoUpdateConfig | None = None,
    coordinator: RequestCoordinator | None = None,
    lease_manager: BrokerLeaseManager | None = None,
    execution_history: ExecutionHistory | None = None,
    solver_runner: TerminableSolverRunner | None = None,
    enable_worker_isolation: bool = False,
    telemetry_tracker: TelemetryTracker | None = None,
) -> BridgeServer:
    """Instantiate a configured `BridgeServer` (pass `port=0` for an ephemeral test port)."""
    return BridgeServer(
        host,
        int(port),
        max_cached_boards=max_cached_boards,
        mcp_host=mcp_host,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        ota_root=ota_root,
        ota_catalog_store=ota_catalog_store,
        ota_sync_client=ota_sync_client,
        ota_scheduler=ota_scheduler,
        ota_auto_update_config=ota_auto_update_config,
        coordinator=coordinator,
        lease_manager=lease_manager,
        execution_history=execution_history,
        solver_runner=solver_runner,
        enable_worker_isolation=enable_worker_isolation,
        cache=cache,
        analysis_cache=analysis_cache,
        cache_dir=cache_dir,
        max_body_bytes=max_body_bytes,
        quiet=quiet,
        telemetry_tracker=telemetry_tracker,
    )


def run_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
    cache_dir: Path | str | None = None,
    max_cached_boards: int = 8,
    mcp_host: Any = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    ota_root: Path | str | None = None,
    ota_catalog_store: OtaCatalogStore | None = None,
    ota_sync_client: OtaRemoteSyncClient | None = None,
    ota_scheduler: OtaAutoUpdateScheduler | None = None,
    ota_auto_update_config: OtaAutoUpdateConfig | None = None,
    coordinator: RequestCoordinator | None = None,
    lease_manager: BrokerLeaseManager | None = None,
    execution_history: ExecutionHistory | None = None,
    solver_runner: TerminableSolverRunner | None = None,
    enable_worker_isolation: bool = False,
    telemetry_tracker: TelemetryTracker | None = None,
) -> int:
    """Start the local HTTP bridge server and block until interrupted (Ctrl+C)."""
    resolved_cache_dir = _default_disk_cache_dir() if cache_dir is None else Path(cache_dir)
    server = create_bridge_server(
        host=host,
        port=port,
        quiet=quiet,
        cache_dir=resolved_cache_dir,
        max_cached_boards=max_cached_boards,
        mcp_host=mcp_host,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        ota_root=ota_root,
        ota_catalog_store=ota_catalog_store,
        ota_sync_client=ota_sync_client,
        ota_scheduler=ota_scheduler,
        ota_auto_update_config=ota_auto_update_config,
        coordinator=coordinator,
        lease_manager=lease_manager,
        execution_history=execution_history,
        solver_runner=solver_runner,
        enable_worker_isolation=enable_worker_isolation,
        telemetry_tracker=telemetry_tracker,
    )
    bound_host, bound_port = server.server_address[:2]
    if ":" in bound_host:
        bound_host = f"[{bound_host}]"
    print(
        dumps_canonical(
            {
                "ok": True,
                "service": DAEMON_SERVICE_NAME,
                "version": server.build_trust.effective_version,
                "base_version": server.build_trust.base_version,
                "build_stamp": server.build_trust.effective_build_stamp,
                "git_commit": server.build_info["git_commit"],
                "abi_fingerprint": server.abi_fingerprint,
                "is_dev": server.build_trust.is_dev,
                "build_channel": server.build_trust.channel,
                "build_trust": server.build_trust.to_dict(),
                "url": f"http://{bound_host}:{bound_port}",
                "health": f"http://{bound_host}:{bound_port}/health",
                "status": f"http://{bound_host}:{bound_port}/status",
                "mcp": f"http://{bound_host}:{bound_port}/mcp",
                "cache_dir": str(resolved_cache_dir),
            }
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0

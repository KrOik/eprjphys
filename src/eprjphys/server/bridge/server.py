"""BridgeServer lifecycle, GND frame cache, request tracking, and entry points."""

from __future__ import annotations

import contextlib
import contextvars
import os
import secrets
import socket
import threading
import time
import uuid
import weakref
from collections import OrderedDict, deque
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eprjphys.core.observability import ExecutionHistory
from eprjphys.core.payload import dumps_canonical
from eprjphys.core.performance_mode import DEFAULT_PERF_MAX_OUTPUT_BYTES, MAX_SOLVE_SLOTS
from eprjphys.core.telemetry import TelemetryTracker, bucket_count, get_telemetry_tracker
from eprjphys.core.topology import BoardTopology
from eprjphys.core.vault_crypto import (
    HostVaultBinding,
    current_vault_key,
    process_vault_key,
    vault_key_fingerprint,
    vault_key_scope,
)
from eprjphys.server.broker_lease import BrokerLeaseManager
from eprjphys.server.build_info import get_abi_fingerprint, get_build_info
from eprjphys.server.coordinator import RequestCoordinator
from eprjphys.server.daemon import DAEMON_SERVICE_NAME
from eprjphys.server.engine_upgrade import EngineUpgradeCoordinator
from eprjphys.server.jobs import Job, Scheduler
from eprjphys.server.lifecycle import Lifecycle
from eprjphys.server.managed import Runtime, service
from eprjphys.server.ota import OtaBundleStore, is_loopback_host
from eprjphys.server.ota_catalogs import (
    OTA_SYNC_URL_ENV,
    OtaCatalogStore,
    OtaRemoteSyncClient,
    OtaRemoteSyncConfig,
)
from eprjphys.server.ota_scheduler import (
    HostLoadProbe,
    OtaAutoUpdateConfig,
    OtaAutoUpdateScheduler,
)
from eprjphys.server.progressive_jobs import ProgressiveJobRegistry
from eprjphys.server.release_trust import BuildTrustResult, get_runtime_build_trust
from eprjphys.server.result_pages import ResultPages
from eprjphys.solvers.worker_runner import TerminableSolverRunner

from .cache import (
    AnalysisCache,
    BoardCache,
    _ImpedanceCache,
    _LayoutAuditCache,
    _ReturnPathCache,
    resolve_cache_ttl_seconds,
)
from .common import (
    _GND_FRAME_CACHE_MAX_SCANS,
    _GND_LAZY_FRAME_STRIP_KEYS,
    DEFAULT_HOST,
    DEFAULT_PORT,
    MAX_BODY_BYTES,
    MAX_RECENT_TIMINGS,
    OTA_ROOT_ENV,
    SolveSemaphore,
    _default_disk_cache_dir,
    _KeyLock,
    _ttl_seconds,
    load_or_create_local_vault_key,
)
from .handler import _BridgeRequestHandler
from .heatmaps import _select_default_gnd_frame_index
from .workspace import _prune_expired_managed_workspaces

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_current_request_token: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "_current_request_token", default=None
)

_DEFAULT_MCP_HOST_FACTORY: Callable[..., Any] | None = None


def register_default_mcp_host_factory(factory: Callable[..., Any] | None) -> None:
    """Register the composition-root factory used when `BridgeServer` has no explicit `mcp_host`."""
    global _DEFAULT_MCP_HOST_FACTORY
    _DEFAULT_MCP_HOST_FACTORY = factory


def get_default_mcp_host_factory() -> Callable[..., Any] | None:
    """Return the currently registered default `BridgeServer` MCP host factory, if any."""
    return _DEFAULT_MCP_HOST_FACTORY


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
        mcp_host_factory: Callable[..., Any] | None = None,
        enable_unsafe: bool = False,
        dynamic_toolsets: bool = True,
        allowed_workspace_roots: Sequence[Path | str] | None = None,
        allowed_repo_roots: Sequence[Path | str] | None = None,
    ) -> None:
        server_address = (str(host[0]), int(host[1])) if isinstance(host, tuple) else (str(host), int(port))

        # Pick the policy from the actual bind address, never the request Host.
        # Resolve once: a name must not resolve to loopback here and bind remotely later.
        if server_address[0] == "::1":
            self.address_family = socket.AF_INET6
        if server_address[0] and self.address_family == socket.AF_INET:
            server_address = (socket.gethostbyname(server_address[0]), server_address[1])
        self.is_loopback_bound = is_loopback_host(server_address[0])
        # High-entropy per-daemon capability token required for opaque Origin: null
        # browser requests. Held in memory only and exposed exclusively to non-browser
        # loopback callers with no Origin header.
        self.bridge_session_token: str = secrets.token_urlsafe(32)
        self.ephemeral_vault_key = (
            load_or_create_local_vault_key() if self.is_loopback_bound else process_vault_key()
        )
        self.cache_ttl_seconds = resolve_cache_ttl_seconds(self.is_loopback_bound)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        raw_allowed_roots = (
            (allowed_workspace_roots,)
            if isinstance(allowed_workspace_roots, (str, Path))
            else tuple(allowed_workspace_roots or ())
        )
        self.allowed_workspace_roots: tuple[Path, ...] = tuple(
            Path(root).expanduser().resolve() for root in raw_allowed_roots
        )
        if allowed_repo_roots is None:
            self.allowed_repo_roots: tuple[Path, ...] = ()
        elif isinstance(allowed_repo_roots, (str, Path)):
            cleaned_root = str(allowed_repo_roots).strip()
            self.allowed_repo_roots = (
                (Path(cleaned_root).expanduser().resolve(),) if cleaned_root else ()
            )
        else:
            normalized_roots: list[Path] = []
            for raw_root in allowed_repo_roots:
                cleaned_root = str(raw_root).strip()
                if not cleaned_root:
                    continue
                resolved_root = Path(cleaned_root).expanduser().resolve()
                if resolved_root not in normalized_roots:
                    normalized_roots.append(resolved_root)
            self.allowed_repo_roots = tuple(normalized_roots)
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
        self._state_lock = threading.Lock()
        self._active_request_tokens: set[object] = set()
        self._job_request_tokens: dict[str, tuple[object, threading.Thread]] = {}
        self.scheduler = Scheduler(
            # Leave one of the physical semaphore permits for short thermal trials.
            max_regular_solves=MAX_SOLVE_SLOTS - Scheduler.FAST_SLOTS,
            on_reclaim=self._on_scheduler_job_reclaimed,
            on_job_start=self._on_scheduler_job_started,
        )
        # Live admission belongs to Scheduler. Do not freeze a low startup
        # sample into the safety ceiling for in-flight solver calls.
        self.solve_semaphore = SolveSemaphore(MAX_SOLVE_SLOTS)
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
        # An isolated board solve includes Windows interpreter startup and
        # numerical imports. Share the scheduler deadline across all stages
        # instead of giving the coupled solve the standalone plugin's 10 s.
        board_timeout_ms = int(self.scheduler.default_run_timeout_s * 1000)
        self._owns_solver_runner: bool = solver_runner is None
        self.solver_runner: TerminableSolverRunner = (
            solver_runner if solver_runner is not None else TerminableSolverRunner(
                # Scheduler owns live admission, including mixed-mode requests.
                max_workers=MAX_SOLVE_SLOTS,
                default_timeout_ms=board_timeout_ms,
                max_timeout_ms=board_timeout_ms,
                # Coupled board fields exceed the standalone plugin envelope.
                max_output_bytes=DEFAULT_PERF_MAX_OUTPUT_BYTES,
            )
        )
        self.enable_worker_isolation: bool = bool(enable_worker_isolation)
        self.telemetry_tracker: TelemetryTracker = (
            telemetry_tracker if telemetry_tracker is not None else get_telemetry_tracker()
        )
        if mcp_host is not None:
            self.mcp_host: Any = mcp_host
        else:
            host_factory = (
                mcp_host_factory
                if mcp_host_factory is not None
                else _DEFAULT_MCP_HOST_FACTORY
            )
            if host_factory is not None:
                self.mcp_host = host_factory(
                    self,
                    enable_unsafe=self._enable_unsafe_mcp,
                    dynamic_toolsets=self._dynamic_toolsets_mcp,
                    autostart=False,
                )
            else:
                self.mcp_host = None

        self._ci_jobs_lock = threading.Lock()
        self.ci_jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._active_plans: int = 0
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
        self.upgrade_coordinator = EngineUpgradeCoordinator(self)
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

    def serve_forever(self, poll_interval: float | None = None) -> None:
        if poll_interval is None:
            poll_interval = 0.01 if getattr(self, "is_loopback_bound", False) else 0.5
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
        if getattr(self, "panel_mailbox", None) is not None:
            with contextlib.suppress(Exception):
                self.panel_mailbox.close()
        if getattr(self, "mcp_host", None) is not None:
            with contextlib.suppress(Exception):
                self.mcp_host.close()
        for job in self.progressive_jobs.cancel_all():
            self.scheduler.cancel(job.owner, job.scheduler_id)
        if getattr(self, "_owns_solver_runner", False) and hasattr(self.solver_runner, "shutdown"):
            with contextlib.suppress(Exception):
                self.solver_runner.shutdown()
        self._flush_result_caches()
        if hasattr(self, "runtime"):
            self.runtime.close()
        self.life.close()
        self._stop_ota_scheduler()
        self._stop_telemetry_worker()
        super().server_close()
        self._release_host_scope()

    def get_key_lock(self, cache_key: str) -> _KeyLock:
        with self._key_locks_guard:
            wrapper = self._key_locks.get(cache_key)
            if wrapper is None:
                wrapper = _KeyLock()
                self._key_locks[cache_key] = wrapper
            return wrapper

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

    def _on_scheduler_job_started(self, job: Job) -> None:
        tok = _current_request_token.get()
        if tok is not None:
            with self._state_lock:
                self._job_request_tokens[job.id] = (tok, threading.current_thread())

    def _on_scheduler_job_reclaimed(self, job: Job) -> None:
        with self._state_lock:
            owner = self._job_request_tokens.pop(job.id, None)
            if owner is not None:
                tok, thread = owner
                self._active_request_tokens.discard(tok)
                self._last_active_request_mono = time.monotonic()
        if owner is not None:
            with self.life.lock:
                self.life.work_posts.discard(thread)

    @property
    def active_requests(self) -> int:
        with self._state_lock:
            return len(self._active_request_tokens)

    def pending_requests_count(self) -> int:
        with self.life.lock:
            admitted = len(self.life.work_posts)
        with self._state_lock:
            active_http = len(self._active_request_tokens)
        with self._ci_jobs_lock:
            async_ci = sum(j.get("status") == "running" for j in self.ci_jobs.values())
        jobs_total = self.scheduler.counts()[2]
        panel_mailbox = getattr(self, "panel_mailbox", None)
        panel_pending_fn = getattr(panel_mailbox, "pending_count", None)
        panel_pending = int(panel_pending_fn()) if callable(panel_pending_fn) else 0
        return (
            max(
                admitted,
                active_http,
                jobs_total,
                getattr(self.solver_runner, "active_workers", 0),
                self.coordinator.pending_count,
            )
            + async_ci
            + self.lease_manager.pending_count()
            + panel_pending
        )

    def is_busy_for_upgrade(self) -> bool:
        return bool(
            self.pending_requests_count()
            or self.active_plans
            or getattr(self.solver_runner, "active_workers", 0)
            or self.coordinator.pending_count
            or self.has_uncertain_state()
        )

    def has_uncertain_state(self) -> bool:
        panel_mailbox = getattr(self, "panel_mailbox", None)
        panel_uncertain_fn = getattr(panel_mailbox, "has_uncertain_writes", None)
        panel_uncertain = bool(panel_uncertain_fn()) if callable(panel_uncertain_fn) else False
        return self.lease_manager.has_uncertain_peers() or panel_uncertain

    @contextmanager
    def track_active_request(self) -> Iterator[None]:
        tok = object()
        ctx_tok = _current_request_token.set(tok)
        with self._state_lock:
            self._active_request_tokens.add(tok)
        try:
            yield
        finally:
            _current_request_token.reset(ctx_tok)
            with self._state_lock:
                self._active_request_tokens.discard(tok)
                stale_jobs = [k for k, v in self._job_request_tokens.items() if v[0] is tok]
                for k in stale_jobs:
                    self._job_request_tokens.pop(k, None)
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
    mcp_host_factory: Callable[..., Any] | None = None,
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
    allowed_workspace_roots: Sequence[Path | str] | None = None,
    allowed_repo_roots: Sequence[Path | str] | None = None,
) -> BridgeServer:
    """Instantiate a configured `BridgeServer` (pass `port=0` for an ephemeral test port)."""
    return BridgeServer(
        host,
        int(port),
        max_cached_boards=max_cached_boards,
        mcp_host=mcp_host,
        mcp_host_factory=mcp_host_factory,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        allowed_workspace_roots=allowed_workspace_roots,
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
        allowed_repo_roots=allowed_repo_roots,
    )


def run_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
    cache_dir: Path | str | None = None,
    max_cached_boards: int = 8,
    mcp_host: Any = None,
    mcp_host_factory: Callable[..., Any] | None = None,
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
    allowed_workspace_roots: Sequence[Path | str] | None = None,
    allowed_repo_roots: Sequence[Path | str] | None = None,
) -> int:
    """Start the local HTTP bridge server and block until interrupted (Ctrl+C)."""
    from eprjphys import __version__
    from eprjphys.core.sentry_setup import (
        flush_sentry,
        init_sentry,
        register_environment_resolver,
    )
    from eprjphys.server.build_info import get_build_info
    from eprjphys.server.release_trust import get_runtime_build_trust

    def _sentry_env() -> str:
        info = get_build_info()
        trust = get_runtime_build_trust(
            version=str(info.get("version") or __version__),
            build_stamp=str(info.get("build_stamp") or "source"),
        )
        return "development" if trust.is_dev else "production"

    register_environment_resolver(_sentry_env)
    init_sentry(surface="daemon")
    resolved_cache_dir = _default_disk_cache_dir() if cache_dir is None else Path(cache_dir)
    server = create_bridge_server(
        host=host,
        port=port,
        quiet=quiet,
        cache_dir=resolved_cache_dir,
        max_cached_boards=max_cached_boards,
        mcp_host=mcp_host,
        mcp_host_factory=mcp_host_factory,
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
        allowed_workspace_roots=allowed_workspace_roots,
        allowed_repo_roots=allowed_repo_roots,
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
        flush_sentry(timeout=2.0)
    return 0

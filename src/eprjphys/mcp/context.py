"""Lifespan- and session-scoped runtime context for EprjPhys MCP v2.

Zero module-level mutable singletons: every server instance owns an explicit
`McpRuntimeContext`, and per-client dynamic toolset unlocks live in
`McpSessionState` bound to each MCP connection.
"""

import secrets
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler
from mcp.types import ToolAnnotations
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from eprjphys.mcp.artifacts import ArtifactResourceStore
from eprjphys.mcp.handle_store import HandleRecord, HandleStore
from eprjphys.mcp.session_binding import current_session_binding
from eprjphys.naming import PCB_PROFILE as PCB_PROBES_PROFILE
from eprjphys.naming import STANDARD_PROFILE

if TYPE_CHECKING:
    from eprjphys.mcp.toolsets import ToolsetCatalog

SchedulerLane = Literal["normal", "write"]
ProfileName = Literal["standard", "pcb-probes"]

VALID_PROFILES: frozenset[str] = frozenset({STANDARD_PROFILE, PCB_PROBES_PROFILE})

DEFAULT_MAX_INLINE_CHARS: int = 24_000
DEFAULT_SESSION_CACHE_LIMIT: int = 512

LATENCY_BUCKETS_MS: tuple[float, ...] = (
    10.0,
    50.0,
    100.0,
    250.0,
    500.0,
    1000.0,
    2500.0,
    5000.0,
    15000.0,
    60000.0,
)


def default_tool_annotations(*, read_only: bool = True) -> ToolAnnotations:
    """Create standard MCP `ToolAnnotations` with safe hardware-analysis defaults."""
    return ToolAnnotations(
        readOnlyHint=read_only,
        destructiveHint=False,
        idempotentHint=read_only,
        openWorldHint=False,
    )


@dataclass(frozen=True, slots=True)
class ToolExecutionMeta:
    """Declarative execution policy, scheduler lane, and exposure profile for a tool."""

    toolset: str
    lane: SchedulerLane = "normal"
    timeout_s: float = 180.0
    requires_live_eda: bool = False
    offline_if_present: tuple[str, ...] = ()
    unsafe: bool = False
    annotations: ToolAnnotations = field(default_factory=default_tool_annotations)
    profiles: tuple[str, ...] = (STANDARD_PROFILE,)

    def needs_live_eda(self, arguments: Mapping[str, Any]) -> bool:
        """A nonblank offline source can satisfy a conditional live-data requirement."""
        for key in self.offline_if_present:
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                return False
        return self.requires_live_eda


class McpSessionState:
    """Thread-safe per-connection state tracking dynamically enabled toolsets."""

    def __init__(
        self,
        session_id: str | None = None,
        *,
        initial_toolsets: Iterable[str] = ("core",),
    ) -> None:
        self.session_id: str = (session_id or "").strip() or f"sess_{secrets.token_hex(6)}"
        self._lock = threading.RLock()
        self._initial = frozenset(t.strip().lower() for t in initial_toolsets if t.strip()) | {
            "core"
        }
        self._enabled = self._initial
        self.subscription_bus = InMemorySubscriptionBus()
        self.listen = ListenHandler(self.subscription_bus)

    @property
    def enabled_toolsets(self) -> frozenset[str]:
        with self._lock:
            return self._enabled

    def update_toolsets(
        self, action: str, targets: Iterable[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Atomically change this session and return immutable before/after snapshots."""
        with self._lock:
            before = self._enabled
            if action == "enable":
                self._enabled = before.union(targets)
            elif action == "disable":
                self._enabled = before.difference(targets) | {"core"}
            elif action == "reset":
                self._enabled = self._initial
            elif action != "list":
                raise ValueError(f"Unknown toolset action: {action}")
            return before, self._enabled


@dataclass(slots=True)
class _ToolRedStats:
    """Internal per-tool Rate / Errors / Duration accumulator."""

    calls_total: int = 0
    errors_total: int = 0
    timeouts_total: int = 0
    cancelled_total: int = 0
    in_flight: int = 0
    duration_ms_sum: float = 0.0
    duration_ms_max: float = 0.0
    bucket_counts: dict[str, int] = field(
        default_factory=lambda: {
            **{f"le_{int(b)}ms": 0 for b in LATENCY_BUCKETS_MS},
            "gt_60000ms": 0,
        }
    )
    error_codes: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        avg_ms = (self.duration_ms_sum / self.calls_total) if self.calls_total > 0 else 0.0
        return {
            "calls_total": self.calls_total,
            "errors_total": self.errors_total,
            "timeouts_total": self.timeouts_total,
            "cancelled_total": self.cancelled_total,
            "in_flight": self.in_flight,
            "duration_ms_sum": round(self.duration_ms_sum, 3),
            "duration_ms_avg": round(avg_ms, 3),
            "duration_ms_max": round(self.duration_ms_max, 3),
            "latency_histogram": dict(self.bucket_counts),
            "error_codes": dict(self.error_codes),
        }


class McpMetricsRegistry:
    """Thread-safe per-tool RED metrics counter and latency histogram."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tools: dict[str, _ToolRedStats] = {}

    def on_start(self, tool_name: str) -> None:
        with self._lock:
            stats = self._tools.get(tool_name)
            if stats is None:
                stats = _ToolRedStats()
                self._tools[tool_name] = stats
            stats.in_flight += 1

    def on_finish(
        self,
        tool_name: str,
        *,
        duration_ms: float,
        status: Literal["ok", "error", "timeout", "cancelled"],
        error_code: str | None = None,
    ) -> None:
        clamped_ms = max(0.0, float(duration_ms))
        with self._lock:
            stats = self._tools.get(tool_name)
            if stats is None:
                stats = _ToolRedStats()
                self._tools[tool_name] = stats
            stats.in_flight = max(0, stats.in_flight - 1)
            stats.calls_total += 1
            stats.duration_ms_sum += clamped_ms
            if clamped_ms > stats.duration_ms_max:
                stats.duration_ms_max = clamped_ms

            if status == "error":
                stats.errors_total += 1
            elif status == "timeout":
                stats.errors_total += 1
                stats.timeouts_total += 1
            elif status == "cancelled":
                stats.cancelled_total += 1

            if error_code:
                stats.error_codes[error_code] = stats.error_codes.get(error_code, 0) + 1

            placed = False
            for bound in LATENCY_BUCKETS_MS:
                if clamped_ms <= bound:
                    key = f"le_{int(bound)}ms"
                    stats.bucket_counts[key] = stats.bucket_counts.get(key, 0) + 1
                    placed = True
                    break
            if not placed:
                stats.bucket_counts["gt_60000ms"] = stats.bucket_counts.get("gt_60000ms", 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            total_calls = sum(s.calls_total for s in self._tools.values())
            total_errors = sum(s.errors_total for s in self._tools.values())
            in_flight = sum(s.in_flight for s in self._tools.values())
            return {
                "total_calls": total_calls,
                "total_errors": total_errors,
                "in_flight": in_flight,
                "tools": {name: stats.to_dict() for name, stats in sorted(self._tools.items())},
            }


_CONNECTION_STATE_KEY: str = "eprjphys_mcp_session_state"


@dataclass(slots=True)
class McpRuntimeContext:
    """Server-scoped dependency container (zero global mutable singletons)."""

    profile: str = STANDARD_PROFILE
    enable_unsafe: bool = False
    dynamic_toolsets: bool = False
    artifacts: ArtifactResourceStore = field(default_factory=ArtifactResourceStore)
    handles: HandleStore = field(default_factory=HandleStore)
    metrics: McpMetricsRegistry = field(default_factory=McpMetricsRegistry)
    plan_runner: Any = None
    bridge_server: Any = None
    telemetry_tracker: Any = None
    api_policy: Any = None
    log_stream: Any = None
    log_file_path: Path | None = None
    max_inline_chars: int = DEFAULT_MAX_INLINE_CHARS
    catalog: "ToolsetCatalog | None" = field(default=None, init=False, repr=False)
    initial_dynamic_toolsets: tuple[str, ...] = ("core",)
    _sessions_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _sessions_by_id: OrderedDict[str, McpSessionState] = field(
        default_factory=OrderedDict,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        clean_profile = (self.profile or STANDARD_PROFILE).strip().lower()
        if clean_profile not in VALID_PROFILES:
            raise ValueError(
                f"Unsupported MCP profile {self.profile!r}; "
                f"expected one of {sorted(VALID_PROFILES)}."
            )
        self.profile = clean_profile
        if self.profile == PCB_PROBES_PROFILE:
            # The fixed probe profile has no toolset manager.
            self.dynamic_toolsets = False
        if self.max_inline_chars < 512:
            raise ValueError("max_inline_chars must be >= 512")

    def get_session_state(self, request_ctx: Any = None) -> McpSessionState:
        """Resolve or initialize per-connection `McpSessionState` for `request_ctx`.

        Prefers `Connection.state` on the active MCP connection so session state
        is automatically garbage-collected when the connection closes; falls back
        to a bounded LRU map keyed by `session_id` when a string ID is passed.
        """
        if isinstance(request_ctx, McpSessionState):
            return request_ctx

        if isinstance(request_ctx, str) and request_ctx.strip():
            return self._get_or_create_named_session(request_ctx.strip())

        # Envelope protocols create a fresh SDK Connection on every request.
        if getattr(request_ctx, "protocol_version", None) in MODERN_PROTOCOL_VERSIONS:
            stream = getattr(request_ctx, "lifespan_context", None)
            if isinstance(stream, McpSessionState):
                return stream
            binding = current_session_binding.get()
            if binding:
                return self._get_or_create_named_session(f"http:{binding}", private=True)

        session = getattr(request_ctx, "session", request_ctx)
        connection = getattr(session, "_connection", None) or getattr(
            request_ctx, "connection", None
        )
        if connection is not None:
            conn_state = getattr(connection, "state", None)
            if isinstance(conn_state, dict):
                with self._sessions_lock:
                    existing = conn_state.get(_CONNECTION_STATE_KEY)
                    if isinstance(existing, McpSessionState):
                        return existing
                    conn_session_id = getattr(connection, "session_id", None)
                    created = McpSessionState(
                        session_id=conn_session_id or f"conn_{id(connection):x}",
                        initial_toolsets=self.initial_dynamic_toolsets,
                    )
                    conn_state[_CONNECTION_STATE_KEY] = created
                    return created

        if request_ctx is None:
            return self._get_or_create_named_session("default")
        session_id = getattr(session, "session_id", None)
        if isinstance(session_id, str) and session_id.strip():
            return self._get_or_create_named_session(session_id.strip())
        # A transport without a stable identity cannot share a default client's unlocks.
        return McpSessionState(initial_toolsets=self.initial_dynamic_toolsets)

    def _get_or_create_named_session(
        self, session_id: str, *, private: bool = False
    ) -> McpSessionState:
        with self._sessions_lock:
            existing = self._sessions_by_id.get(session_id)
            if existing is not None:
                self._sessions_by_id.move_to_end(session_id)
                return existing
            while len(self._sessions_by_id) >= DEFAULT_SESSION_CACHE_LIMIT:
                self._sessions_by_id.popitem(last=False)
            created = McpSessionState(
                session_id=None if private else session_id,
                initial_toolsets=self.initial_dynamic_toolsets,
            )
            self._sessions_by_id[session_id] = created
            return created

    def mint_board_ref(
        self,
        board_path: Path | str,
        *,
        pcb_index: int | None = None,
        board_name: str = "",
        fingerprint: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        """Register or refresh a `c_*` board handle in `self.handles`."""
        resolved_path = str(Path(board_path).resolve())
        key = {"board_path": resolved_path, "pcb_index": pcb_index}
        payload: dict[str, Any] = {
            "board_path": resolved_path,
            "pcb_index": pcb_index,
            "board_name": board_name,
        }
        return self.handles.register(
            key,
            prefix="c",
            payload=payload,
            fingerprint=fingerprint,
            metadata=metadata,
        )

    def resolve_board_ref(self, board_ref: str) -> HandleRecord:
        """Resolve a `c_*` board handle into its `HandleRecord`."""
        return self.handles.resolve(board_ref, expected_prefix="c")

    def mint_patch_refs(
        self,
        board_ref: str,
        patches: Sequence[Mapping[str, Any]],
        *,
        board_path: Path | str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """Register candidate patches for `board_ref` and return `p_*` handles."""
        resolved_path_str = str(Path(board_path).resolve()) if board_path is not None else None
        base_meta = dict(metadata) if metadata is not None else {}
        handles: list[str] = []
        for idx, patch in enumerate(patches):
            patch_dict = dict(patch)
            payload: dict[str, Any] = {"board_ref": board_ref, "patch": patch_dict}
            if resolved_path_str is not None:
                payload["board_path"] = resolved_path_str
            item_meta: dict[str, Any] = {
                "net": patch_dict.get("net"),
                "kind": patch_dict.get("kind"),
                "patch_id": patch_dict.get("patch_id"),
                **base_meta,
            }
            handle = self.handles.register(
                {
                    "board_ref": board_ref,
                    "index": idx,
                    "patch": patch_dict,
                    "workspace_token": base_meta.get("workspace_token"),
                },
                prefix="p",
                payload=payload,
                metadata=item_meta,
            )
            handles.append(handle)
        return handles

    def resolve_patch_refs(
        self,
        patch_refs: Sequence[str],
        *,
        expected_board_ref: str | None = None,
    ) -> list[dict[str, Any]]:
        """Resolve a sequence of `p_*` patch handles back into patch dictionaries."""
        expected_fields = (
            {"board_ref": expected_board_ref} if expected_board_ref is not None else None
        )
        resolved: list[dict[str, Any]] = []
        for ref in patch_refs:
            record = self.handles.resolve(
                ref,
                expected_prefix="p",
                expected_fields=expected_fields,
            )
            patch_val = record.payload.get("patch")
            resolved.append(dict(patch_val) if isinstance(patch_val, Mapping) else {})
        return resolved


__all__ = [
    "DEFAULT_MAX_INLINE_CHARS",
    "LATENCY_BUCKETS_MS",
    "McpMetricsRegistry",
    "McpRuntimeContext",
    "McpSessionState",
    "PCB_PROBES_PROFILE",
    "ProfileName",
    "STANDARD_PROFILE",
    "SchedulerLane",
    "ToolExecutionMeta",
    "VALID_PROFILES",
    "default_tool_annotations",
]

"""Transport-agnostic service error and structural runtime contracts for `eprjphys.services`.

Defines `ServiceError`, structural `Protocol` contracts for runtime context,
tool-call context, bridge access, toolset catalogs, and macro execution hooks so
`eprjphys.services.*` never imports `eprjphys.mcp.*` or `eprjphys.server.*` at runtime.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from eprjphys.core.ir import BoardGeometry
from eprjphys.naming import STANDARD_PROFILE
from eprjphys.orchestration.handle_store import HandleStore
from eprjphys.orchestration.panel_scope import current_bridge

_SERVICE_ERROR_CLS: type[ServiceError] | None = None


class ServiceError(RuntimeError):
    """Transport-agnostic structured domain error raised by service modules."""

    def __new__(cls, *args: Any, **kwargs: Any) -> ServiceError:
        target = (
            _SERVICE_ERROR_CLS
            if (cls is ServiceError and _SERVICE_ERROR_CLS is not None)
            else cls
        )
        return super().__new__(target)

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "TOOL_EXECUTION_ERROR",
        recovery_hints: list[str] | tuple[str, ...] | None = None,
        retry_safe: bool = True,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.recovery_hints = list(recovery_hints) if recovery_hints else []
        self.retry_safe = retry_safe
        self.details = dict(details) if details is not None else None


def register_service_error_class(error_cls: type[ServiceError]) -> None:
    """Register the transport-layer subclass (e.g. `McpToolError`) for `ServiceError`."""
    global _SERVICE_ERROR_CLS
    _SERVICE_ERROR_CLS = error_cls


@runtime_checkable
class ToolCallContextProtocol(Protocol):
    """Structural contract for per-call progress, cancellation, and mirror scheduling."""

    tool_name: str
    correlation_id: str
    session_id: str
    cancel_event: threading.Event
    request_context: Any
    _loop_token: Any
    schedule_mirror_commit: Callable[[Callable[[], Any]], Any] | None
    deadline_monotonic: float | None

    @property
    def is_cancelled(self) -> bool: ...

    def report_progress_sync(
        self,
        progress: float,
        total: float | None = None,
        message: str | None = None,
    ) -> None: ...


@runtime_checkable
class BridgeProtocol(Protocol):
    """Structural contract for an attached local daemon BridgeServer."""

    board_cache: Any
    panel_mailbox: Any
    lease_manager: Any


@runtime_checkable
class RuntimeContextProtocol(Protocol):
    """Structural contract for a server/session runtime container."""

    profile: str
    handles: HandleStore
    artifacts: Any
    bridge_server: Any
    catalog: Any
    plan_runner: Any


@runtime_checkable
class RegisteredToolProtocol(Protocol):
    """Structural contract for a registered tool entry in a toolset catalog."""

    name: str
    meta: Any
    input_schema: Mapping[str, Any]

    def prepare_invocation(
        self,
        arguments: Mapping[str, Any],
        runtime: Any,
        call_ctx: Any,
    ) -> tuple[Callable[[], Any], bool]: ...


@runtime_checkable
class ToolsetCatalogProtocol(Protocol):
    """Structural contract for a toolset catalog consumed by `macro_service`."""

    @property
    def all_tools(self) -> Any: ...

    def get(self, name: str) -> Any: ...

    def is_permitted_by_runtime(self, tool: Any, runtime: Any) -> bool: ...


@dataclass(slots=True)
class DefaultToolCallContext:
    """Fallback per-call context when `macro_service` runs without MCP middleware."""

    tool_name: str
    correlation_id: str
    session_id: str = "macro"
    cancel_event: threading.Event = field(default_factory=threading.Event)
    request_context: Any = None
    _loop_token: Any = None
    schedule_mirror_commit: Callable[[Callable[[], Any]], Any] | None = None
    deadline_monotonic: float | None = None

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def report_progress_sync(
        self,
        progress: float,
        total: float | None = None,
        message: str | None = None,
    ) -> None:
        return None


@dataclass(slots=True)
class DefaultRuntimeContext:
    """Lightweight fallback runtime container when services are called without MCP."""

    profile: str = STANDARD_PROFILE
    handles: HandleStore = field(default_factory=HandleStore)
    artifacts: Any = None
    bridge_server: Any = None
    catalog: Any = None
    plan_runner: Any = None


def _default_bind_scope(
    _runtime: Any,
    _meta: Any,
    _step_args: Mapping[str, Any],
    tool_name: str = "",
) -> AbstractContextManager[None]:
    del tool_name
    return contextlib.nullcontext()


def _default_execute_step(
    *,
    runtime: Any,
    tool_name: str,
    meta: Any,
    step_args: Mapping[str, Any],
    inner_ctx: Any,
    outer_call_ctx: Any,
    bound_fn: Callable[[], Any],
    is_async: bool,
) -> Any:
    del runtime, tool_name, meta, step_args, outer_call_ctx
    if inner_ctx.cancel_event.is_set():
        raise RuntimeError("CANCELLED")
    if is_async:
        import anyio
        import anyio.from_thread

        if inner_ctx._loop_token is not None:
            return anyio.from_thread.run(bound_fn, token=inner_ctx._loop_token)
        return anyio.run(bound_fn)
    return bound_fn()


def _default_cache_board_metadata(_runtime: Any, _payload: dict[str, Any]) -> None:
    return None


def _default_get_correlation_id() -> str | None:
    return None


def _default_map_exception(
    exc: Exception,
    _tool_name: str,
    _correlation_id: str | None,
    *,
    meta: Any = None,
    execution_started: bool | None = None,
) -> dict[str, Any]:
    annotations = getattr(meta, "annotations", None) if meta is not None else None
    is_non_idempotent_write = (
        meta is not None
        and not bool(getattr(annotations, "read_only_hint", False))
        and not bool(getattr(annotations, "idempotent_hint", False))
    )
    if isinstance(exc, ServiceError):
        retry_safe = exc.retry_safe
        if is_non_idempotent_write and execution_started is not False:
            retry_safe = False
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": exc.error_code,
            "message": exc.message,
            "recovery_hints": list(exc.recovery_hints),
            "retry_safe": retry_safe,
            **({"details": exc.details} if exc.details is not None else {}),
        }
        if is_non_idempotent_write and execution_started is False:
            payload["executed"] = False
        elif is_non_idempotent_write and exc.error_code == "EXECUTION_UNCERTAIN":
            payload["execution_state"] = "uncertain"
        return payload
    if isinstance(exc, TimeoutError):
        payload = {
            "ok": False,
            "error_code": "TOOL_TIMEOUT",
            "message": str(exc) or "TimeoutError",
            "error": str(exc) or "TimeoutError",
            "timeout": True,
            "retry_safe": not (is_non_idempotent_write and execution_started is not False),
        }
        if is_non_idempotent_write and execution_started is not False:
            payload["execution_state"] = "uncertain"
        return payload
    payload = {
        "ok": False,
        "error_code": "INTERNAL_TOOL_ERROR",
        "message": str(exc) or type(exc).__name__,
        "error": str(exc) or type(exc).__name__,
    }
    if is_non_idempotent_write and execution_started is not False:
        payload["retry_safe"] = False
        payload["execution_state"] = "uncertain"
    elif is_non_idempotent_write and execution_started is False:
        payload["executed"] = False
    return payload


@dataclass(frozen=True, slots=True)
class MacroExecutionHooks:
    """Injectable transport callbacks for `macro_service` step execution."""

    bind_routing_and_bridge_scope: Callable[..., AbstractContextManager[Any]] = _default_bind_scope
    maybe_cache_board_metadata: Callable[[Any, dict[str, Any]], None] = (
        _default_cache_board_metadata
    )
    get_correlation_id: Callable[[], str | None] = _default_get_correlation_id
    map_exception_to_error_payload: Callable[..., dict[str, Any]] = _default_map_exception
    create_call_context: Callable[..., Any] = DefaultToolCallContext
    create_default_runtime: Callable[[], Any] = DefaultRuntimeContext
    execute_step: Callable[..., Any] = _default_execute_step


def _default_get_current_call_context() -> Any:
    return None


_CURRENT_CALL_CONTEXT_GETTER: Callable[[], Any] = _default_get_current_call_context
_BOARD_RESOURCE_CACHER: Callable[[Any, str, BoardGeometry], Any] | None = None
_DEFAULT_MACRO_HOOKS: MacroExecutionHooks = MacroExecutionHooks()


def register_current_call_context_getter(getter: Callable[[], Any]) -> None:
    global _CURRENT_CALL_CONTEXT_GETTER
    _CURRENT_CALL_CONTEXT_GETTER = getter


def get_current_call_context() -> ToolCallContextProtocol | None:
    return _CURRENT_CALL_CONTEXT_GETTER()


def register_board_resource_cacher(
    cacher: Callable[[Any, str, BoardGeometry], Any],
) -> None:
    global _BOARD_RESOURCE_CACHER
    _BOARD_RESOURCE_CACHER = cacher


def cache_board_geometry_resources(
    store: Any,
    board_ref: str,
    board: BoardGeometry,
) -> dict[str, Any] | None:
    """Delegate board resource caching to the registered transport cacher if available."""
    if store is None:
        return None
    if _BOARD_RESOURCE_CACHER is not None:
        return _BOARD_RESOURCE_CACHER(store, board_ref, board)
    return None


def register_macro_execution_hooks(hooks: MacroExecutionHooks) -> None:
    global _DEFAULT_MACRO_HOOKS
    _DEFAULT_MACRO_HOOKS = hooks


def get_macro_execution_hooks() -> MacroExecutionHooks:
    return _DEFAULT_MACRO_HOOKS


__all__ = [
    "BridgeProtocol",
    "DefaultRuntimeContext",
    "DefaultToolCallContext",
    "MacroExecutionHooks",
    "RegisteredToolProtocol",
    "RuntimeContextProtocol",
    "ServiceError",
    "ToolCallContextProtocol",
    "ToolsetCatalogProtocol",
    "cache_board_geometry_resources",
    "current_bridge",
    "get_current_call_context",
    "get_macro_execution_hooks",
    "register_board_resource_cacher",
    "register_current_call_context_getter",
    "register_macro_execution_hooks",
    "register_service_error_class",
]

"""6-layer MCP v2 tool execution pipeline.

Layers (outermost to innermost):
1. Correlation ID (`contextvars`) + structured JSONL logging to `stderr` / optional log file
   (strictly NEVER `sys.stdout`).
2. Per-tool RED metrics counter & latency histogram on `McpRuntimeContext` + optional
   `TelemetryTracker` hook.
3. Session routing & `bridge_scope(ctx.bridge_server)` + `lease_manager.resolve_target` /
   `routing_context` binding when `target_client_id` / `target_document_uuid` are supplied
   (or `requires_live_eda=True`).
4. Scheduler lane dispatch (`ctx.bridge_server.scheduler.run(..., lane=meta.lane)`) running
   synchronous domain handlers in a worker thread via `anyio.to_thread.run_sync` +
   `anyio.fail_after(meta.timeout_s)` + MCP progress helper (`report_progress`) & cancellation.
5. Payload budget guardrail (`MAX_INLINE_CHARS = 24_000`): spills oversized payloads to
   `ctx.artifacts` and returns compact summary + `resource_uri = "eprjphys://artifacts/<id>"`.
6. Domain error boundary converting `BridgeValidationError`, `LeaseRoutingError`,
   `CoordinatorError`, `JobRejectedError`, `DesignPlanError`, `ValueError`,
   `FileNotFoundError`, and domain exceptions into structured `CallToolResult(isError=True)`
   with `error_code`, `message`, and `recovery_hints`.
"""

import contextlib
import contextvars
import json
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any, Literal

import anyio
import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
import mcp.types as types
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from eprjphys.core.observability import redact_pii
from eprjphys.mcp.artifacts import ArtifactNotFoundError, ArtifactSliceError, ArtifactStoreError
from eprjphys.mcp.context import (
    DEFAULT_MAX_INLINE_CHARS,
    PCB_PROBES_PROFILE,
    McpRuntimeContext,
    ToolExecutionMeta,
    session_scope,
)
from eprjphys.mcp.design_plan import DesignPlanError
from eprjphys.mcp.handle_store import HandleStoreError, handle_recovery_hint
from eprjphys.mcp.result_detail import result_view
from eprjphys.mcp.schemas.common import ArtifactSpillEnvelope
from eprjphys.server.broker_lease import LeaseRoutingError, routing_context
from eprjphys.server.coordinator import CoordinatorError
from eprjphys.server.jobs import JobRejectedError
from eprjphys.server.panel import bridge_scope
from eprjphys.services.runtime_contracts import (
    MacroExecutionHooks,
    ServiceError,
    register_current_call_context_getter,
    register_macro_execution_hooks,
    register_service_error_class,
)

MAX_INLINE_CHARS: int = DEFAULT_MAX_INLINE_CHARS

CORRELATION_ID_VAR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "eprjphys_mcp_correlation_id",
    default=None,
)

_LOG_WRITE_LOCK = threading.Lock()


def get_correlation_id() -> str | None:
    """Return the correlation ID bound to the active MCP tool invocation."""
    return CORRELATION_ID_VAR.get()


class McpToolError(ServiceError):
    """Explicit structured domain error convertible to `CallToolResult(isError=True)`."""


register_service_error_class(McpToolError)


@dataclass(slots=True)
class ToolCallContext:
    """Per-call helper exposed to domain handlers for progress reporting and cancellation."""

    tool_name: str
    correlation_id: str
    session_id: str
    cancel_event: threading.Event
    request_context: Any = None
    _loop_token: Any = None
    schedule_mirror_commit: Callable[[Callable[[], Any]], Any] | None = None
    deadline_monotonic: float | None = None
    _active_step_job_id: str | None = None

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    async def report_progress(
        self,
        progress: float,
        total: float | None = None,
        message: str | None = None,
    ) -> None:
        """Send an MCP `notifications/progress` frame if a client progress token is active."""
        req_ctx = self.request_context
        session = getattr(req_ctx, "session", None)
        if session is None:
            return
        meta = getattr(req_ctx, "meta", None)
        progress_token = getattr(meta, "progress_token", None) if meta is not None else None
        if progress_token is None and isinstance(meta, Mapping):
            progress_token = meta.get("progressToken") or meta.get("progress_token")
        if progress_token is None:
            return
        with contextlib.suppress(Exception):
            await session.report_progress(progress, total=total, message=message)

    def report_progress_sync(
        self,
        progress: float,
        total: float | None = None,
        message: str | None = None,
    ) -> None:
        """Thread-safe progress reporter callable from synchronous worker-thread handlers."""
        if self._loop_token is None or self.cancel_event.is_set():
            return
        with contextlib.suppress(Exception):
            anyio.from_thread.run(
                self.report_progress,
                progress,
                total,
                message,
                token=self._loop_token,
            )


CURRENT_TOOL_CALL_CTX: contextvars.ContextVar[ToolCallContext | None] = contextvars.ContextVar(
    "eprjphys_mcp_tool_call_ctx",
    default=None,
)


def get_current_tool_context() -> ToolCallContext | None:
    """Return the active `ToolCallContext` inside an async or worker-thread tool handler."""
    return CURRENT_TOOL_CALL_CTX.get()


def _normalize_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _extract_correlation_id(request_ctx: Any) -> str:
    meta = getattr(request_ctx, "meta", None)
    raw: Any = None
    if isinstance(meta, Mapping):
        raw = meta.get("correlationId") or meta.get("correlation_id")
    elif meta is not None:
        extra = getattr(meta, "model_extra", None)
        if isinstance(extra, Mapping):
            raw = extra.get("correlationId") or extra.get("correlation_id")
    clean = _normalize_optional_str(raw)
    if clean and len(clean) <= 64:
        return clean
    return f"corr_{secrets.token_hex(6)}"


def _resolve_safe_log_stream(runtime: McpRuntimeContext) -> Any:
    stream = runtime.log_stream if runtime.log_stream is not None else sys.stderr
    # Protocol invariant: stdio transport owns stdout exclusively for JSON-RPC frames.
    if stream is sys.stdout or stream is sys.__stdout__:
        return sys.stderr
    return stream


def emit_structured_jsonl_log(
    runtime: McpRuntimeContext,
    record: Mapping[str, Any],
) -> None:
    """Emit a redacted JSONL record to `stderr` (or `runtime.log_stream`) and optional file."""
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    stream = _resolve_safe_log_stream(runtime)
    log_path: Path | None = runtime.log_file_path

    with _LOG_WRITE_LOCK:
        with contextlib.suppress(Exception):
            stream.write(line + "\n")
            stream.flush()
        if log_path is not None:
            with contextlib.suppress(Exception):
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")


_PANEL_ACTIONS = {
    "eprjphys_workbench_current": "current",
    "eprjphys_workbench_sync": "mirror",
    "eprjphys_workbench_drc": "native",
    "eprjphys_workbench_focus": "focus",
    "eprjphys_workbench_zoom": "zoom",
    "eprjphys_workbench_rules": "thresholds",
    "eprjphys_workbench_apply_length_match": "equalize",
    "eprjphys_workbench_apply_route": "orchestrate",
}


@contextmanager
def _bind_routing_and_bridge_scope(
    runtime: McpRuntimeContext,
    meta: ToolExecutionMeta,
    raw_arguments: Mapping[str, Any],
    tool_name: str = "",
) -> Iterator[None]:
    """Layer 3: bind `bridge_scope` and resolve `target_client_id` + `target_document_uuid`."""
    target_cid = _normalize_optional_str(raw_arguments.get("target_client_id"))
    target_doc = _normalize_optional_str(raw_arguments.get("target_document_uuid"))
    has_explicit_target = target_cid is not None or target_doc is not None
    needs_eda = meta.needs_live_eda(raw_arguments)
    bridge = runtime.bridge_server

    with ExitStack() as stack:
        if bridge is None:
            if needs_eda:
                raise McpToolError(
                    "This tool requires a live connected JLC EDA Pro bridge, which is not "
                    "attached in standalone mode.",
                    error_code="BRIDGE_OFFLINE",
                    recovery_hints=[
                        "Run via the local daemon (`eprjphys mcp stdio`) with the target PCB "
                        "active and the EprjPhys extension enabled.",
                        "For offline analysis of saved projects, pass `board_path` to a non-live "
                        "board/power/signal tool.",
                    ],
                    retry_safe=True,
                )
            if has_explicit_target:
                stack.enter_context(
                    routing_context(
                        target_client_id=target_cid,
                        target_document_uuid=target_doc,
                    )
                )
            yield
            return

        stack.enter_context(bridge_scope(bridge))
        lease_mgr = getattr(bridge, "lease_manager", None)
        if lease_mgr is not None:
            evict_fn = getattr(lease_mgr, "evict_expired", None)
            if callable(evict_fn):
                evict_fn()
            if has_explicit_target or needs_eda:
                action = _PANEL_ACTIONS.get(tool_name)
                mailbox = getattr(bridge, "panel_mailbox", None)
                peer, _lease_term, _promoted = lease_mgr.resolve_target(
                    target_client_id=target_cid,
                    target_document_uuid=target_doc,
                    panel_rows=mailbox.peers(lease_mgr) if action and mailbox else None,
                    panel_action=action or "current",
                )
                stack.enter_context(
                    routing_context(
                        target_client_id=peer.client_id,
                        target_document_uuid=peer.document_uuid,
                    )
                )
        elif has_explicit_target:
            stack.enter_context(
                routing_context(
                    target_client_id=target_cid,
                    target_document_uuid=target_doc,
                )
            )
        yield


def _extract_compact_preview(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Extract small scalar/summary highlights from an oversized payload before artifact spill."""
    preview: dict[str, Any] = {}
    scalar_keys = (
        "ok",
        "verdict",
        "status",
        "board_ref",
        "board_token",
        "revision",
        "commit_id",
        "report_id",
        "plan_id",
        "run_id",
        "rail",
        "net",
    )
    for key in scalar_keys:
        val = payload.get(key)
        if isinstance(val, (str, int, float, bool)) and (
            not isinstance(val, str) or len(val) <= 200
        ):
            preview[key] = val

    nested_summary = payload.get("summary")
    if isinstance(nested_summary, Mapping):
        compact_nested: dict[str, Any] = {}
        for k, v in list(nested_summary.items())[:16]:
            if len(str(k)) <= 80 and (
                isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) <= 160)
            ):
                compact_nested[str(k)] = v
        if compact_nested:
            preview["summary"] = compact_nested

    collection_counts: dict[str, int] = {}
    for k, v in list(payload.items())[:32]:
        if len(str(k)) <= 80 and (
            isinstance(v, (list, tuple)) or isinstance(v, Mapping) and k != "summary"
        ):
            collection_counts[str(k)] = len(v)
    if collection_counts:
        preview["collection_sizes"] = collection_counts
    return preview


def _maybe_cache_board_metadata(runtime: McpRuntimeContext, payload: Mapping[str, Any]) -> None:
    """Opportunistically populate `eprjphys://boards/{board_ref}/...` from tool outputs."""
    board_ref = _normalize_optional_str(payload.get("board_ref"))
    if not board_ref:
        return
    board_summary = payload.get("board_summary")
    summary_dict = dict(board_summary) if isinstance(board_summary, Mapping) else {}

    nets_map: dict[str, Mapping[str, Any]] | None = None
    raw_nets = payload.get("nets_by_name")
    if isinstance(raw_nets, Mapping):
        nets_map = {str(k): v for k, v in raw_nets.items() if isinstance(v, Mapping)}

    if summary_dict or nets_map:
        with contextlib.suppress(Exception):
            runtime.artifacts.put_board_snapshot(
                board_ref,
                summary_dict,
                nets=nets_map,
                overwrite_summary=False,
            )


_FALLBACK_WRITE_RECEIPT_TOOLS: frozenset[str] = frozenset(
    {
        "eprjphys_workbench_transaction",
    }
)
_FALLBACK_WRITE_RECEIPT_PREFIXES: tuple[str, ...] = (
    "eprjphys_patch_apply_",
    "eprjphys_workbench_apply_",
)
_COMPACT_RECEIPT_PRIORITY: tuple[str, ...] = (
    "apply_status",
    "status",
    "applied",
    "committed",
    "ok",
    "passed",
    "created",
    "updated",
    "deleted",
    "reused",
    "dry_run",
    "retry_safe",
    "execution_state",
    "attempts",
    "exit_code",
    "applied_count",
    "rolled_back_count",
    "failed_count",
    "patch_count",
    "commit_id",
    "report_id",
    "run_id",
    "plan_id",
    "error_code",
)


def _resolve_tool_meta(
    runtime: McpRuntimeContext | None,
    tool_name: str,
    meta: ToolExecutionMeta | None,
) -> ToolExecutionMeta | None:
    if meta is not None:
        return meta
    catalog = getattr(runtime, "catalog", None) if runtime is not None else None
    if catalog is not None and hasattr(catalog, "get"):
        reg = catalog.get(tool_name)
        reg_meta = getattr(reg, "meta", None)
        if isinstance(reg_meta, ToolExecutionMeta):
            return reg_meta
    return None


def _is_non_read_only(meta: ToolExecutionMeta | None, tool_name: str) -> bool:
    if meta is not None:
        annotations = getattr(meta, "annotations", None)
        return not bool(getattr(annotations, "read_only_hint", False))
    return tool_name in _FALLBACK_WRITE_RECEIPT_TOOLS or tool_name.startswith(
        _FALLBACK_WRITE_RECEIPT_PREFIXES
    )


def _is_non_idempotent_write(meta: ToolExecutionMeta | None, tool_name: str) -> bool:
    if meta is not None:
        annotations = getattr(meta, "annotations", None)
        read_only = bool(getattr(annotations, "read_only_hint", False))
        idempotent = bool(getattr(annotations, "idempotent_hint", False))
        return not read_only and not idempotent
    return tool_name.startswith("eprjphys_patch_apply_")


def _shrink_write_receipt_to_budget(
    compact_envelope: dict[str, Any],
    receipt: Mapping[str, Any],
    payload_dict: Mapping[str, Any],
    max_inline_chars: int,
) -> str:
    compact_envelope.pop("board_ref", None)
    tx = receipt.get("transaction") if isinstance(receipt.get("transaction"), Mapping) else None

    candidate: dict[str, Any] = {}
    for key in _COMPACT_RECEIPT_PRIORITY:
        if key not in receipt:
            continue
        trial = {**candidate, key: receipt[key]}
        compact_envelope["summary"] = trial
        trial_json = ArtifactSpillEnvelope.model_validate(compact_envelope).model_dump_json(
            exclude_unset=True
        )
        if len(trial_json) <= max_inline_chars:
            candidate = trial

    if tx and "status" in tx:
        trial = {**candidate, "transaction": {"status": tx["status"]}}
        compact_envelope["summary"] = trial
        trial_json = ArtifactSpillEnvelope.model_validate(compact_envelope).model_dump_json(
            exclude_unset=True
        )
        if len(trial_json) <= max_inline_chars:
            candidate = trial

    if candidate:
        compact_envelope["summary"] = candidate
        return ArtifactSpillEnvelope.model_validate(compact_envelope).model_dump_json(
            exclude_unset=True
        )

    status = (
        receipt.get("apply_status")
        or receipt.get("status")
        or (tx.get("status") if tx else None)
    )
    if isinstance(status, str) and status.strip():
        compact_envelope["summary"] = {"status": status.strip()[:32]}
    elif "applied" in receipt:
        compact_envelope["summary"] = {"applied": bool(receipt["applied"])}
    else:
        compact_envelope["summary"] = {"ok": bool(payload_dict.get("ok", True))}
    return ArtifactSpillEnvelope.model_validate(compact_envelope).model_dump_json(
        exclude_unset=True
    )


def apply_payload_budget_guardrail(
    runtime: McpRuntimeContext,
    tool_name: str,
    raw_result: Any,
    *,
    response_detail: str = "compact",
    meta: ToolExecutionMeta | None = None,
) -> tuple[types.CallToolResult, str | None]:
    """Layer 5: enforce `runtime.max_inline_chars` (default 24,000 chars) and spill to artifacts."""
    images = []
    if isinstance(raw_result, types.CallToolResult):
        images = [item for item in raw_result.content if isinstance(item, types.ImageContent)]
        if raw_result.is_error:
            return raw_result, None
        if raw_result.structured_content is not None and isinstance(
            raw_result.structured_content, Mapping
        ):
            payload_dict = dict(raw_result.structured_content)
        else:
            total_text = sum(
                len(block.text)
                for block in raw_result.content
                if isinstance(block, types.TextContent)
            )
            if total_text <= runtime.max_inline_chars:
                return raw_result, None
            joined = "\n".join(
                block.text for block in raw_result.content if isinstance(block, types.TextContent)
            )
            payload_dict = {"ok": True, "text": joined}
    elif isinstance(raw_result, BaseModel):
        payload_dict = raw_result.model_dump(mode="json", by_alias=True)
    elif isinstance(raw_result, Mapping):
        payload_dict = dict(raw_result)
    else:
        payload_dict = {"ok": True, "result": raw_result}

    _maybe_cache_board_metadata(runtime, payload_dict)
    original = payload_dict
    payload_dict = result_view(tool_name, original, response_detail)

    serialized = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(serialized) <= runtime.max_inline_chars:
        return (
            types.CallToolResult(
                content=[types.TextContent(type="text", text=serialized), *images],
                structuredContent=payload_dict,
                isError=False,
            ),
            None,
        )

    # A spilled artifact must retain the original audit fields for exact retrieval.
    if original is not payload_dict:
        serialized = json.dumps(original, ensure_ascii=False, separators=(",", ":"), default=str)
    preview = _extract_compact_preview(payload_dict)
    resolved_meta = _resolve_tool_meta(runtime, tool_name, meta)
    receipt: dict[str, Any] = {}
    if _is_non_read_only(resolved_meta, tool_name):
        from eprjphys.mcp.compact_views import write_outcome_receipt

        receipt = write_outcome_receipt(tool_name, payload_dict)
        preview.update(receipt)
    board_ref = _normalize_optional_str(payload_dict.get("board_ref"))
    if board_ref and len(board_ref) > 200:
        board_ref = None
    record = runtime.artifacts.put(
        original,
        tool_name=tool_name,
        board_ref=board_ref,
        summary=preview,
        serialized_text=serialized,
    )
    resource_uri = record.resource_uri
    tool_available = runtime.profile != PCB_PROBES_PROFILE
    tool_hint = (
        f"Call eprjphys_kit_artifact(artifact_id='{record.artifact_id}', pointer='/field') "
        "using the desired JSON Pointer, or "
        if tool_available
        else ""
    )
    read_instructions = (
        f"Check summary first. {tool_hint}read {resource_uri}/slice/<json_pointer>. "
        f"For sequential access start at {resource_uri}/chunk/0/4096. "
        "Follow next_offset or next_uri only as needed. Join text chunks before parsing JSON."
    )
    if receipt:
        read_instructions += " Read resource_uri before any retry."
    compact_envelope: dict[str, Any] = {
        "ok": bool(payload_dict.get("ok", True)),
        "truncated": True,
        "tool": tool_name,
        "artifact_id": record.artifact_id,
        "resource_uri": resource_uri,
        "artifact_uri": resource_uri,
        "first_chunk_uri": f"{resource_uri}/chunk/0/4096",
        "full_char_count": len(serialized),
        "budget_char_limit": runtime.max_inline_chars,
        "top_level_keys": [str(k) for k in list(payload_dict.keys())[:32] if len(str(k)) <= 80],
        "summary": preview,
        "read_instructions": read_instructions,
    }
    if board_ref:
        compact_envelope["board_ref"] = board_ref
    envelope = ArtifactSpillEnvelope.model_validate(compact_envelope)
    compact_json = envelope.model_dump_json(exclude_unset=True)
    if len(compact_json) > runtime.max_inline_chars:
        # Keep a usable hand-off even for the minimum 512-character runtime budget.
        compact_envelope.pop("first_chunk_uri", None)
        compact_envelope.update(
            top_level_keys=[],
            summary={"board_ref": board_ref}
            if board_ref and len(json.dumps(board_ref)) <= 22
            else {},
            read_instructions=(
                "eprjphys_kit_artifact(artifact_id), next_offset or resource_uri + /chunk/0/4096"
                if tool_available
                else "Read resource_uri + /chunk/0/4096 and follow next_uri."
            ),
        )
        if not compact_envelope["summary"]:
            compact_envelope.pop("board_ref", None)
        if receipt:
            # Keep the native outcome ahead of pagination hints on small clients.
            compact_envelope["read_instructions"] = "Read resource_uri before any retry."
            compact_envelope["summary"] = receipt
        compact_json = ArtifactSpillEnvelope.model_validate(compact_envelope).model_dump_json(
            exclude_unset=True
        )
        if receipt and len(compact_json) > runtime.max_inline_chars:
            compact_json = _shrink_write_receipt_to_budget(
                compact_envelope,
                receipt,
                payload_dict,
                runtime.max_inline_chars,
            )
    return (
        types.CallToolResult(
            content=[types.TextContent(type="text", text=compact_json), *images],
            structuredContent=compact_envelope,
            isError=False,
        ),
        record.artifact_id,
    )


def _redact_pii_value(
    value: Any,
    *,
    max_depth: int = 8,
) -> Any:
    """Recursively redact PII in error detail payloads without mutating inputs."""
    seen: set[int] = set()

    def _redact(current: Any, depth: int) -> Any:
        if current is None or isinstance(current, (bool, int, float)):
            return current
        if isinstance(current, PurePath):
            return "<redacted_path>"
        if isinstance(current, str):
            return redact_pii(current)
        if isinstance(current, (Mapping, list, tuple, set, frozenset)):
            if depth >= max_depth:
                return "<truncated>"
            obj_id = id(current)
            if obj_id in seen:
                return "<cyclic>"
            seen.add(obj_id)
            try:
                if isinstance(current, Mapping):
                    redacted_map: dict[str, Any] = {}
                    for raw_key, item_val in current.items():
                        if isinstance(raw_key, PurePath):
                            safe_key = "<redacted_path>"
                        elif isinstance(raw_key, str):
                            safe_key = redact_pii(raw_key)
                        else:
                            safe_key = redact_pii(str(raw_key))
                        redacted_map[safe_key] = _redact(item_val, depth + 1)
                    return redacted_map
                return [_redact(item, depth + 1) for item in current]
            finally:
                seen.discard(obj_id)
        return redact_pii(str(current))

    return _redact(value, 0)


def map_exception_to_error_result(
    exc: BaseException,
    *,
    tool_name: str,
    correlation_id: str,
    meta: ToolExecutionMeta | None = None,
    execution_started: bool | None = None,
) -> tuple[types.CallToolResult, str, Literal["error", "timeout"]]:
    """Layer 6: convert domain and validation errors into `CallToolResult(isError=True)`."""
    error_code = "INTERNAL_TOOL_ERROR"
    message = str(exc).strip() or type(exc).__name__
    hints: list[str] = []
    retry_safe = True
    details: dict[str, Any] | None = None
    metric_status: Literal["error", "timeout"] = "error"
    is_non_idempotent_write = _is_non_idempotent_write(meta, tool_name)
    proven_pre_dispatch = execution_started is False
    unexpected_runtime_error = False

    if isinstance(exc, ServiceError):
        error_code = exc.error_code
        message = exc.message
        hints = list(exc.recovery_hints)
        retry_safe = exc.retry_safe
        details = exc.details
    elif isinstance(exc, HandleStoreError):
        error_code = exc.code
        details = {"handle": exc.handle, **exc.details}
        retry_safe = False
    elif isinstance(exc, PydanticValidationError):
        proven_pre_dispatch = True
        error_code = "INVALID_ARGUMENT"
        issues: list[dict[str, Any]] = []
        field_names: list[str] = []
        for err in exc.errors(include_input=False, include_context=False, include_url=False):
            loc = ".".join(str(p) for p in err.get("loc", ()))
            if loc:
                field_names.append(loc)
            issues.append(
                {
                    "field": loc or "<root>",
                    "message": str(err.get("msg", "")),
                    "type": str(err.get("type", "")),
                }
            )
        joined_fields = ", ".join(field_names[:6]) or "arguments"
        message = f"Validation failed for {tool_name} ({joined_fields})."
        if issues:
            message += f" {issues[0]['message']}"
        hints = [item["message"] for item in issues[:3] if item["type"] == "renamed_argument"]
        hints.append(f"Check fields and types at eprjphys://schemas/{tool_name}/input.")
        details = {"validation_errors": issues[:16]}
    elif isinstance(exc, LeaseRoutingError):
        error_code = exc.code
        message = exc.message
        retry_safe = exc.retry_safe
        details = exc.details or None
        hints = [
            "Call `eprjphys_workbench_peers` (or read `eprjphys://peers/online`) to inspect "
            "connected JLC EDA tabs.",
            "Pass explicit `target_client_id` and `target_document_uuid` when multiple tabs are "
            "online.",
        ]
    elif isinstance(exc, CoordinatorError):
        error_code = exc.error_code
        retry_safe = exc.retry_safe
        if exc.retry_after_ms is not None:
            details = {"retry_after_ms": exc.retry_after_ms}
            hints = [f"Wait at least {exc.retry_after_ms} ms before retrying."]
        else:
            hints = ["Retry once in-flight solver or bridge traffic drains."]
    elif isinstance(exc, JobRejectedError):
        reason = (str(exc).strip() or "JOB_REJECTED").upper()
        if "TIMED_OUT" in reason or "TIMEOUT" in reason:
            error_code = "TOOL_TIMEOUT"
            metric_status = "timeout"
            message = f"Execution of {tool_name} timed out in the local job scheduler."
            hints = [
                "Narrow the query scope (smaller bounding box, fewer nets, or lower mesh density).",
            ]
        elif "QUEUE_FULL" in reason:
            proven_pre_dispatch = True
            error_code = "QUEUE_FULL"
            message = "Local computation scheduler queue is full."
            hints = ["Await in-flight solver runs before submitting new batch requests."]
        elif "CANCEL" in reason:
            error_code = "JOB_CANCELLED"
            message = f"Execution of {tool_name} was cancelled."
            hints = ["Re-issue the tool call if the result is still needed."]
        else:
            error_code = reason
    elif isinstance(exc, TimeoutError):
        error_code = "TOOL_TIMEOUT"
        metric_status = "timeout"
        message = f"Tool {tool_name} exceeded its execution timeout budget."
        hints = [
            "Narrow the analysis scope (specify target rail/net or response_detail='compact').",
        ]
    elif isinstance(exc, DesignPlanError):
        error_code = exc.error_code
        hints = [
            "Verify DAG step IDs, `${steps.<id>.path}` references, and `depends_on` ordering.",
        ]
    elif isinstance(exc, (ArtifactNotFoundError, ArtifactSliceError, ArtifactStoreError)):
        error_code = exc.error_code
        if isinstance(exc, ArtifactNotFoundError):
            hints = ["Obtain a fresh artifact_id from the source tool. Do not replay writes."]
        elif error_code == "INVALID_ARTIFACT_CHUNK":
            hints = ["Use offset=0 or the prior next_offset and limit=1..8192."]
        else:
            hints = ["Use a valid RFC 6901 JSON Pointer path such as `/summary` or `/rows/0`."]
    elif type(exc).__name__ == "BridgeValidationError" or (
        isinstance(exc, ValueError) and hasattr(exc, "error_code")
    ):
        error_code = str(getattr(exc, "error_code", "INVALID_PARAM") or "INVALID_PARAM")
        raw_hints = getattr(exc, "hints", None)
        if isinstance(raw_hints, (list, tuple)):
            hints = [str(h) for h in raw_hints if str(h).strip()]
        user_msg = getattr(exc, "user_message", None)
        if isinstance(user_msg, str) and user_msg.strip() and user_msg.strip() != message:
            details = {"user_message": user_msg.strip()}
        if not hints:
            hints = ["Check input parameters against the tool schema and retry."]
    elif isinstance(exc, FileNotFoundError):
        error_code = "FILE_NOT_FOUND"
        hints = [
            (
                "Verify `board_path` points to an existing JLC EDA (`.eprj3`/`.epro2`), "
                "KiCad (`.kicad_pcb`), IPC-2581 (`.xml`/`.cvg`), or ODB++ "
                "(`.tgz`/`.tar.gz`/`.zip`/directory) path."
            ),
            "If working against live JLC EDA Pro, call `eprjphys_workbench_sync` first.",
        ]
    elif isinstance(exc, PermissionError):
        error_code = (
            "VAULT_ACCESS_DENIED"
            if type(exc).__name__ == "VaultAccessDeniedError"
            else "PERMISSION_DENIED"
        )
        hints = ["Verify file permissions and active workspace vault ownership."]
    elif isinstance(exc, ValueError):
        error_code = "INVALID_VALUE"
        hints = [
            "Check argument values, board references (`c_*`), or pagination cursors and retry."
        ]
    else:
        unexpected_runtime_error = True
        custom_code = getattr(exc, "error_code", None)
        if isinstance(custom_code, str) and custom_code.strip():
            error_code = custom_code.strip()
        hints = [
            "Check daemon logs or `eprjphys://system/status` for diagnostic details.",
        ]

    if error_code in {"HANDLE_NOT_FOUND", "HANDLE_EXPIRED"} and details:
        retry_safe = False
        hint = handle_recovery_hint(details.get("handle"), details.get("reason"))
        if hint:
            if details.get("reason") != "route_dispatched" or not hints:
                hints = [hint]
            message = message.removesuffix(hint).strip()

    execution_state: str | None = None
    executed_flag: bool | None = None
    if is_non_idempotent_write:
        if proven_pre_dispatch:
            executed_flag = False
            if tool_name.startswith("eprjphys_patch_apply_"):
                retry_safe = False
                patch_hint = "Read back the saved PCB before attempting another write."
                if patch_hint not in hints:
                    hints.append(patch_hint)
        else:
            retry_safe = False
            if (
                metric_status == "timeout"
                or error_code in {"TOOL_TIMEOUT", "JOB_CANCELLED", "EXECUTION_UNCERTAIN"}
                or unexpected_runtime_error
            ):
                execution_state = "uncertain"
                if metric_status == "timeout" or error_code == "TOOL_TIMEOUT":
                    write_hint = (
                        "Inspect the target PCB or workspace state before retrying; "
                        "the timed-out write may have already applied."
                    )
                elif error_code == "JOB_CANCELLED":
                    write_hint = (
                        "Inspect the target PCB or workspace state before retrying; "
                        "the write may have been dispatched before cancellation."
                    )
                else:
                    write_hint = (
                        "Inspect the target PCB or workspace state before retrying; "
                        "the write outcome is uncertain after an unexpected error."
                    )
                if write_hint not in hints:
                    hints.append(write_hint)
            if tool_name.startswith("eprjphys_patch_apply_"):
                patch_hint = "Read back the saved PCB before attempting another write."
                if patch_hint not in hints:
                    hints.append(patch_hint)

    safe_message = redact_pii(message) if message else type(exc).__name__
    safe_hints = [redact_pii(str(hint)) for hint in hints]
    error_payload: dict[str, Any] = {
        "ok": False,
        "error_code": error_code,
        "message": safe_message,
        "recovery_hints": safe_hints,
        "correlation_id": correlation_id,
        "retry_safe": retry_safe,
    }
    if metric_status == "timeout":
        error_payload["timeout"] = True
    if execution_state is not None:
        error_payload["execution_state"] = execution_state
    if executed_flag is not None:
        error_payload["executed"] = executed_flag
    if details:
        error_payload["details"] = _redact_pii_value(details)

    serialized = json.dumps(error_payload, ensure_ascii=False, separators=(",", ":"), default=str)
    result = types.CallToolResult(
        content=[types.TextContent(type="text", text=serialized)],
        structuredContent=error_payload,
        isError=True,
    )
    return result, error_code, metric_status


async def _await_review_peer(bridge: Any, arguments: Mapping[str, Any]) -> None:
    """Wait before dispatch only. Never replay a command or substitute a requested ID."""
    manager = getattr(bridge, "lease_manager", None)
    mailbox = getattr(bridge, "panel_mailbox", None)
    if manager is None or not hasattr(mailbox, "peers"):
        return
    client = _normalize_optional_str(arguments.get("target_client_id"))
    document = _normalize_optional_str(arguments.get("target_document_uuid"))
    with anyio.move_on_after(2.6):
        while True:
            peers = mailbox.peers(manager)
            if not client and len(peers) > 1:
                return  # Preserve the broker's explicit multi-client selection requirement.
            for row in peers:
                if client and row.get("client_id") != client:
                    continue
                if row.get("is_ready") and row.get("project_uuid") and row.get("document_uuid"):
                    return  # The broker checks the requested document and project below.
                if document and row.get("document_uuid") not in (None, "", document):
                    return
            await anyio.sleep(0.1)


_ORCHESTRATOR_TOOLS: frozenset[str] = frozenset(
    {
        "eprjphys_plan_run",
        "eprjphys_plan_resume",
    }
)


def _run_in_scheduler_lane(
    *,
    scheduler: Any,
    owner: str,
    tool_name: str,
    meta: ToolExecutionMeta,
    args_dict: Mapping[str, Any],
    call_ctx: ToolCallContext,
    bound_fn: Callable[[], Any],
    is_async: bool,
    job_id: str,
    timeout_s: float | None = None,
) -> Any:
    """Run `bound_fn` synchronously through `scheduler` with `CURRENT_TOOL_CALL_CTX` bound.

    Shared by `execute_tool_pipeline` and per-step plan execution so live
    `eprjphys_workbench_sync` steps defer the write barrier to `commit_mirror`.
    """
    ctx_token = CURRENT_TOOL_CALL_CTX.set(call_ctx)
    timed_out = threading.Event()
    timer: threading.Timer | None = None

    def _on_timeout() -> None:
        timed_out.set()
        if scheduler is not None:
            with contextlib.suppress(Exception):
                scheduler.cancel(owner, job_id=job_id, force=True, check_vault=False)
        if meta.lane == "write" or (
            call_ctx.deadline_monotonic is not None
            and time.monotonic() >= call_ctx.deadline_monotonic
        ):
            call_ctx.cancel_event.set()

    try:
        if not is_async and timeout_s is not None and timeout_s > 0:
            timer = threading.Timer(timeout_s, _on_timeout)
            timer.daemon = True
            timer.start()

        def _invoke_bound() -> Any:
            if not is_async:
                return bound_fn()

            async def _run_async() -> Any:
                inner_token = CURRENT_TOOL_CALL_CTX.set(call_ctx)
                try:
                    if timeout_s is not None:
                        with anyio.fail_after(timeout_s):
                            return await bound_fn()
                    return await bound_fn()
                finally:
                    CURRENT_TOOL_CALL_CTX.reset(inner_token)

            if call_ctx._loop_token is not None:
                return anyio.from_thread.run(_run_async, token=call_ctx._loop_token)
            return anyio.run(_run_async)

        if scheduler is not None:
            def dispatch(fn: Callable[[], Any]) -> Any:
                return scheduler.run(
                    owner,
                    tool_name,
                    fn,
                    meta.lane,
                    job_id=job_id,
                    cancel_event=call_ctx.cancel_event,
                )

            # A live mirror waits for the host's /inspect parse job.
            # Holding the write barrier here would block that very job.
            if (
                not is_async
                and tool_name == "eprjphys_workbench_sync"
                and meta.needs_live_eda(args_dict)
            ):
                call_ctx.schedule_mirror_commit = dispatch
                result = _invoke_bound()
            else:
                result = dispatch(_invoke_bound)
        else:
            result = _invoke_bound()

        if timed_out.is_set():
            raise TimeoutError(f"Tool {tool_name!r} exceeded timeout of {timeout_s:.2f}s.")
        return result
    except JobRejectedError:
        if timed_out.is_set():
            raise TimeoutError(
                f"Tool {tool_name!r} exceeded timeout of {timeout_s:.2f}s."
            ) from None
        raise
    finally:
        if timer is not None:
            timer.cancel()
        CURRENT_TOOL_CALL_CTX.reset(ctx_token)


async def execute_tool_pipeline(
    *,
    tool_name: str,
    meta: ToolExecutionMeta,
    runtime: McpRuntimeContext,
    request_ctx: Any,
    raw_arguments: Mapping[str, Any] | None,
    validate_and_prepare: Callable[
        [Mapping[str, Any], ToolCallContext], tuple[Callable[[], Any], bool]
    ],
) -> types.CallToolResult:
    """Execute a registered tool handler through all 6 middleware layers.

    `validate_and_prepare(args_dict, call_ctx)` validates input arguments and returns
    `(bound_callable, is_async_callable)` so Pydantic validation errors are caught cleanly
    inside Layer 6 while synchronous callables run inside `anyio.to_thread.run_sync`.
    """
    args_dict: dict[str, Any] = dict(raw_arguments) if isinstance(raw_arguments, Mapping) else {}
    correlation_id = _extract_correlation_id(request_ctx)
    session_state = runtime.get_session_state(request_ctx)
    cancel_event = threading.Event()

    loop_token: Any = None
    with contextlib.suppress(Exception):
        loop_token = anyio.lowlevel.current_token()

    call_ctx = ToolCallContext(
        tool_name=tool_name,
        correlation_id=correlation_id,
        session_id=session_state.session_id,
        cancel_event=cancel_event,
        request_context=request_ctx,
        _loop_token=loop_token,
        deadline_monotonic=time.monotonic() + meta.timeout_s,
    )

    corr_token = CORRELATION_ID_VAR.set(correlation_id)
    ctx_token = CURRENT_TOOL_CALL_CTX.set(call_ctx)

    started_ns = time.perf_counter_ns()
    runtime.metrics.on_start(tool_name)
    status: Literal["ok", "error", "timeout", "cancelled"] = "ok"
    error_code: str | None = None
    spilled_artifact_id: str | None = None

    bridge = runtime.bridge_server
    scheduler = getattr(bridge, "scheduler", None) if bridge is not None else None
    job_id = f"mcp_{correlation_id}"
    owner = session_state.session_id or "MCP"
    cancelled_exc_cls = anyio.get_cancelled_exc_class()

    execution_started = False
    try:
        with session_scope(session_state.session_id):
            # Layer 6 wraps Layers 3 -> 4 -> 5 so any validation, routing, scheduler, or solver
            # error becomes an actionable `CallToolResult(isError=True)` instead of a JSON-RPC
            # -32603 crash.
            bound_fn, is_async = validate_and_prepare(args_dict, call_ctx)

            if tool_name == "eprjphys_workbench_peers" or meta.needs_live_eda(args_dict):
                await _await_review_peer(bridge, args_dict)
            with _bind_routing_and_bridge_scope(runtime, meta, args_dict, tool_name):
                # Layer 4: timeout scope + scheduler lane dispatch + worker thread offload.
                outer_scheduler = None if tool_name in _ORCHESTRATOR_TOOLS else scheduler
                try:
                    with anyio.fail_after(meta.timeout_s):
                        execution_started = True
                        if is_async and (outer_scheduler is None or loop_token is None):
                            raw_output = await bound_fn()
                        else:
                            raw_output = await anyio.to_thread.run_sync(
                                lambda: _run_in_scheduler_lane(
                                    scheduler=outer_scheduler,
                                    owner=owner,
                                    tool_name=tool_name,
                                    meta=meta,
                                    args_dict=args_dict,
                                    call_ctx=call_ctx,
                                    bound_fn=bound_fn,
                                    is_async=is_async,
                                    job_id=job_id,
                                ),
                                abandon_on_cancel=True,
                            )
                except (TimeoutError, cancelled_exc_cls):
                    cancel_event.set()
                    if scheduler is not None:
                        with contextlib.suppress(Exception):
                            scheduler.cancel(owner, job_id=job_id, force=True, check_vault=False)
                            if call_ctx._active_step_job_id:
                                scheduler.cancel(
                                    owner,
                                    job_id=call_ctx._active_step_job_id,
                                    force=True,
                                    check_vault=False,
                                )
                    raise

            # Layer 5: payload budget guardrail (>24,000 characters -> ArtifactResourceStore spill).
            tool_result, spilled_artifact_id = apply_payload_budget_guardrail(
                runtime,
                tool_name,
                raw_output,
                response_detail=args_dict.get("response_detail", "compact"),
                meta=meta,
            )
            if tool_result.is_error:
                status = "error"
                if isinstance(tool_result.structured_content, Mapping):
                    raw_code = tool_result.structured_content.get("error_code")
                    error_code = str(raw_code) if raw_code else "TOOL_ERROR"
                else:
                    error_code = "TOOL_ERROR"
            return tool_result

    except cancelled_exc_cls:
        status = "cancelled"
        error_code = "CANCELLED"
        raise

    except Exception as exc:
        tool_result, error_code, status = map_exception_to_error_result(
            exc,
            tool_name=tool_name,
            correlation_id=correlation_id,
            meta=meta,
            execution_started=execution_started,
        )
        return tool_result

    finally:
        duration_ms = (time.perf_counter_ns() - started_ns) / 1_000_000.0
        # Layer 2: RED metrics + optional TelemetryTracker hook.
        runtime.metrics.on_finish(
            tool_name,
            duration_ms=duration_ms,
            status=status,
            error_code=error_code,
        )
        tracker = (
            runtime.telemetry_tracker
            or getattr(bridge, "telemetry_tracker", None)
            or getattr(bridge, "telemetry", None)
        )
        if tracker is not None and hasattr(tracker, "track"):
            with contextlib.suppress(Exception):
                tracker.track(
                    "mcp.tool_call",
                    surface="mcp",
                    properties={
                        "tool": tool_name,
                        "toolset": meta.toolset,
                        "lane": meta.lane,
                        "spilled": spilled_artifact_id is not None,
                    },
                    duration_ms=round(duration_ms, 3),
                    status="ok" if status == "ok" else "error",
                    error_code=error_code,
                )

        # Layer 1: structured JSONL log to stderr (never stdout) and optional log file.
        log_entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "event": "mcp.tool.call",
            "correlation_id": correlation_id,
            "session_id": session_state.session_id,
            "tool": tool_name,
            "toolset": meta.toolset,
            "lane": meta.lane,
            "status": status,
            "duration_ms": round(duration_ms, 3),
        }
        if error_code is not None:
            log_entry["error_code"] = error_code
        if spilled_artifact_id is not None:
            log_entry["artifact_id"] = spilled_artifact_id
        emit_structured_jsonl_log(runtime, log_entry)

        CURRENT_TOOL_CALL_CTX.reset(ctx_token)
        CORRELATION_ID_VAR.reset(corr_token)


def _map_exception_to_error_payload(
    exc: Exception,
    tool_name: str,
    correlation_id: str | None,
    *,
    meta: ToolExecutionMeta | None = None,
    execution_started: bool | None = None,
) -> dict[str, Any]:
    err_result, _, _ = map_exception_to_error_result(
        exc,
        tool_name=tool_name,
        correlation_id=correlation_id or "",
        meta=meta,
        execution_started=execution_started,
    )
    return dict(err_result.structured_content or {"ok": False, "error": str(exc)})


def _execute_macro_step(
    *,
    runtime: McpRuntimeContext,
    tool_name: str,
    meta: ToolExecutionMeta,
    step_args: Mapping[str, Any],
    inner_ctx: ToolCallContext,
    outer_call_ctx: ToolCallContext | None,
    bound_fn: Callable[[], Any],
    is_async: bool,
) -> Any:
    """Execute a single plan step through per-step scheduler lane dispatch and cancellation."""
    if inner_ctx.cancel_event.is_set():
        raise JobRejectedError("CANCELLED")

    base_timeout_s = float(getattr(meta, "timeout_s", 180.0))
    outer_deadline = (
        getattr(outer_call_ctx, "deadline_monotonic", None)
        if outer_call_ctx is not None
        else None
    )
    if outer_deadline is not None:
        remaining_s = outer_deadline - time.monotonic()
        if remaining_s <= 0:
            inner_ctx.cancel_event.set()
            raise TimeoutError(f"Plan timeout budget exhausted before step {tool_name!r}.")
        step_timeout_s = min(base_timeout_s, remaining_s)
    else:
        step_timeout_s = base_timeout_s

    inner_ctx.deadline_monotonic = time.monotonic() + step_timeout_s
    bridge = getattr(runtime, "bridge_server", None)
    scheduler = getattr(bridge, "scheduler", None) if bridge is not None else None
    step_job_id = f"mcp_{inner_ctx.correlation_id}_{secrets.token_hex(4)}"
    owner = inner_ctx.session_id or "MCP"

    prev_step_job_id = (
        getattr(outer_call_ctx, "_active_step_job_id", None)
        if outer_call_ctx is not None
        else None
    )
    if outer_call_ctx is not None and hasattr(outer_call_ctx, "_active_step_job_id"):
        outer_call_ctx._active_step_job_id = step_job_id
    try:
        return _run_in_scheduler_lane(
            scheduler=scheduler,
            owner=owner,
            tool_name=tool_name,
            meta=meta,
            args_dict=step_args,
            call_ctx=inner_ctx,
            bound_fn=bound_fn,
            is_async=is_async,
            job_id=step_job_id,
            timeout_s=step_timeout_s,
        )
    finally:
        if outer_call_ctx is not None and hasattr(outer_call_ctx, "_active_step_job_id"):
            outer_call_ctx._active_step_job_id = prev_step_job_id


def build_mcp_macro_execution_hooks() -> MacroExecutionHooks:
    """Build `MacroExecutionHooks` wired to the live MCP middleware and context."""
    return MacroExecutionHooks(
        bind_routing_and_bridge_scope=_bind_routing_and_bridge_scope,
        maybe_cache_board_metadata=_maybe_cache_board_metadata,
        get_correlation_id=get_correlation_id,
        map_exception_to_error_payload=_map_exception_to_error_payload,
        create_call_context=ToolCallContext,
        create_default_runtime=McpRuntimeContext,
        execute_step=_execute_macro_step,
    )


register_current_call_context_getter(get_current_tool_context)
register_macro_execution_hooks(build_mcp_macro_execution_hooks())


__all__ = [
    "CORRELATION_ID_VAR",
    "CURRENT_TOOL_CALL_CTX",
    "MAX_INLINE_CHARS",
    "McpToolError",
    "ToolCallContext",
    "apply_payload_budget_guardrail",
    "emit_structured_jsonl_log",
    "execute_tool_pipeline",
    "get_correlation_id",
    "get_current_tool_context",
    "map_exception_to_error_result",
]

"""Transport-agnostic `macro` domain service (`launch`, `recover`) backed by `DesignPlanRunner`
and `ToolsetCatalog`.
"""

import contextlib
import json
import secrets
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio
import anyio.from_thread
import mcp.types as types
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.design_plan import (
    DENIED_TOOLS,
    DesignPlanError,
    DesignPlanRunner,
    PlanRunState,
    PlanStepSpec,
)
from eprjphys.mcp.middleware import (
    ToolCallContext,
    _bind_routing_and_bridge_scope,
    _maybe_cache_board_metadata,
    get_correlation_id,
    map_exception_to_error_result,
)
from eprjphys.mcp.router_base import RegisteredTool
from eprjphys.mcp.toolsets import KIT_TOOLS_NAME, ToolsetCatalog
from eprjphys.services.intent_service import validate_output_file_path

_DENIED_RECURSIVE_MACRO_TOOLS: frozenset[str] = frozenset(
    {
        *DENIED_TOOLS,
        "eprjphys_plan_run",
        "eprjphys_plan_resume",
    }
)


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


def resolve_toolset_catalog(
    runtime: McpRuntimeContext | None = None,
    catalog: ToolsetCatalog | None = None,
) -> ToolsetCatalog:
    """Use the caller's catalog, including deliberately restricted server profiles."""
    if runtime is not None and runtime.catalog is not None:
        if catalog is not None and catalog is not runtime.catalog:
            raise DesignPlanError(
                "Plan catalog differs from the active MCP runtime catalog.",
                error_code="PLAN_CATALOG_MISMATCH",
            )
        return runtime.catalog
    if catalog is None:
        raise DesignPlanError(
            "Supply a tool catalog or use the runtime created by the MCP app builder.",
            error_code="PLAN_CATALOG_REQUIRED",
        )
    if runtime is not None:
        runtime.catalog = catalog
    return catalog


def collect_catalog_read_only_tools(catalog: ToolsetCatalog) -> frozenset[str]:
    """Return the set of canonical tool names marked `read_only_hint=True` in `catalog`."""
    return frozenset(
        reg.name
        for reg in catalog.all_tools
        if bool(getattr(reg.meta.annotations, "read_only_hint", False))
    )


def _document_tools(catalog: ToolsetCatalog) -> frozenset[str]:
    """Only tools exposing the routing field may receive an implicit plan target."""
    return frozenset(
        reg.name
        for reg in catalog.all_tools
        if "target_document_uuid" in reg.input_schema.get("properties", {})
    )


def _normalize_step_output(raw_output: Any) -> dict[str, Any]:
    if isinstance(raw_output, types.CallToolResult):
        if isinstance(raw_output.structured_content, Mapping):
            return dict(raw_output.structured_content)
        joined = "\n".join(
            block.text for block in raw_output.content if isinstance(block, types.TextContent)
        )
        if joined:
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(joined)
                if isinstance(parsed, Mapping):
                    return dict(parsed)
        return {"ok": not raw_output.is_error, "text": joined}
    if isinstance(raw_output, BaseModel):
        return raw_output.model_dump(mode="json", by_alias=True)
    if isinstance(raw_output, Mapping):
        return dict(raw_output)
    return {"ok": True, "result": raw_output}


def _invoke_catalog_step(
    reg_tool: RegisteredTool,
    step_args: Mapping[str, Any],
    *,
    runtime: McpRuntimeContext,
    outer_call_ctx: ToolCallContext | None,
) -> dict[str, Any]:
    corr_id = (
        outer_call_ctx.correlation_id
        if outer_call_ctx is not None
        else (get_correlation_id() or f"corr_{secrets.token_hex(6)}")
    )
    inner_ctx = ToolCallContext(
        tool_name=reg_tool.name,
        correlation_id=corr_id,
        session_id=outer_call_ctx.session_id if outer_call_ctx is not None else "macro",
        cancel_event=(
            outer_call_ctx.cancel_event if outer_call_ctx is not None else threading.Event()
        ),
        request_context=outer_call_ctx.request_context if outer_call_ctx is not None else None,
        _loop_token=outer_call_ctx._loop_token if outer_call_ctx is not None else None,
    )

    try:
        bound_fn, is_async = reg_tool.prepare_invocation(step_args, runtime, inner_ctx)
    except PydanticValidationError as exc:
        err_result, _, _ = map_exception_to_error_result(
            exc,
            tool_name=reg_tool.name,
            correlation_id=corr_id,
        )
        payload = dict(err_result.structured_content or {})
        payload["executed"] = False
        payload["retry_safe"] = False
        return payload

    try:
        with _bind_routing_and_bridge_scope(runtime, reg_tool.meta, step_args):
            if is_async:
                if inner_ctx._loop_token is not None:
                    raw_out = anyio.from_thread.run(bound_fn, token=inner_ctx._loop_token)
                else:
                    raw_out = anyio.run(bound_fn)
            else:
                raw_out = bound_fn()
        normalized = _normalize_step_output(raw_out)
        _maybe_cache_board_metadata(runtime, normalized)
        return normalized
    except Exception as exc:
        err_result, _, _ = map_exception_to_error_result(
            exc,
            tool_name=reg_tool.name,
            correlation_id=corr_id,
        )
        return dict(err_result.structured_content or {"ok": False, "error": str(exc)})


def _build_step_executor(
    *,
    runtime: McpRuntimeContext,
    catalog: ToolsetCatalog,
    outer_call_ctx: ToolCallContext | None,
):
    def _executor(step_tool: str, step_args: dict[str, Any]) -> dict[str, Any]:
        clean_tool = (step_tool or "").strip()
        if clean_tool in _DENIED_RECURSIVE_MACRO_TOOLS or clean_tool.startswith("eprjphys_plan_"):
            raise DesignPlanError(
                f"Recursive plan tool '{clean_tool}' is forbidden inside a plan.",
                error_code="PLAN_TOOL_DENIED",
            )

        reg_tool = catalog.get(clean_tool)
        if reg_tool is None:
            return {
                "ok": False,
                "error_code": "UNKNOWN_TOOL",
                "message": f"Unknown MCP tool {clean_tool!r}.",
                "executed": False,
                "retry_safe": False,
            }

        if reg_tool.name == KIT_TOOLS_NAME and step_args.get("action", "list") != "list":
            raise DesignPlanError(
                "Manage session toolsets directly before executing a plan.",
                error_code="PLAN_TOOL_DENIED",
            )

        if reg_tool.meta.unsafe:
            raise DesignPlanError(
                f"Unsafe escape-hatch tool '{clean_tool}' is forbidden inside declarative plans.",
                error_code="PLAN_TOOL_DENIED",
            )

        if not catalog.is_permitted_by_runtime(reg_tool, runtime):
            return {
                "ok": False,
                "error_code": "TOOL_DISABLED_IN_PROFILE",
                "message": (
                    f"Tool {clean_tool!r} is not permitted under profile {runtime.profile!r}."
                ),
                "executed": False,
                "retry_safe": False,
            }

        request_ctx = outer_call_ctx.request_context if outer_call_ctx is not None else None
        if not catalog.is_visible_in_session(reg_tool, runtime, request_ctx):
            return {
                "ok": False,
                "error_code": "TOOLSET_NOT_ENABLED",
                "message": f"Enable toolset {reg_tool.meta.toolset!r} before running this step.",
                "executed": False,
                "retry_safe": False,
            }

        return _invoke_catalog_step(
            reg_tool,
            step_args,
            runtime=runtime,
            outer_call_ctx=outer_call_ctx,
        )

    return _executor


def _resolve_plan_runner(
    runtime: McpRuntimeContext,
    *,
    read_only_tools: frozenset[str],
) -> DesignPlanRunner:
    existing = getattr(runtime, "plan_runner", None)
    if isinstance(existing, DesignPlanRunner):
        return existing
    return DesignPlanRunner(read_only_tools=read_only_tools)


def run_macro_launch(
    plan: Mapping[str, Any] | Sequence[PlanStepSpec | Mapping[str, Any]],
    *,
    log_path: str | Path | None = None,
    run_id: str | None = None,
    target_document_uuid: str | None = None,
    runtime: McpRuntimeContext | None = None,
    catalog: ToolsetCatalog | None = None,
    call_ctx: ToolCallContext | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Compile and execute a declarative multi-step DAG design plan with write-ahead journaling."""
    eff_runtime = runtime if runtime is not None else McpRuntimeContext()
    eff_catalog = resolve_toolset_catalog(eff_runtime, catalog)
    ro_tools = collect_catalog_read_only_tools(eff_catalog)
    runner = _resolve_plan_runner(eff_runtime, read_only_tools=ro_tools)

    validated_log: Path | None = None
    if log_path is not None and str(log_path).strip():
        validated_log = (
            log_path.resolve()
            if isinstance(log_path, Path)
            else validate_output_file_path(
                str(log_path),
                allowed_suffixes=(".jsonl", ".log", ".json"),
                allowed_roots=allowed_output_roots,
            )
        )

    executor = _build_step_executor(
        runtime=eff_runtime,
        catalog=eff_catalog,
        outer_call_ctx=call_ctx,
    )
    state = runner.run(
        plan,
        executor,
        log_path=validated_log,
        read_only_tools=ro_tools,
        target_document_tools=_document_tools(eff_catalog),
        target_document_uuid=target_document_uuid,
        run_id=run_id,
    )
    return plan_run_state_to_dict(state)


def run_macro_recover(
    log_path: str | Path,
    *,
    target_document_uuid: str | None = None,
    runtime: McpRuntimeContext | None = None,
    catalog: ToolsetCatalog | None = None,
    call_ctx: ToolCallContext | None = None,
) -> dict[str, Any]:
    """Safely resume an incomplete DAG plan run from its JSONL journal."""
    if not str(log_path).strip():
        raise DesignPlanError(
            "Provide a non-empty `log_path` to recover a plan run.",
            error_code="PLAN_LOG_NOT_FOUND",
        )
    eff_runtime = runtime if runtime is not None else McpRuntimeContext()
    eff_catalog = resolve_toolset_catalog(eff_runtime, catalog)
    ro_tools = collect_catalog_read_only_tools(eff_catalog)
    runner = _resolve_plan_runner(eff_runtime, read_only_tools=ro_tools)

    executor = _build_step_executor(
        runtime=eff_runtime,
        catalog=eff_catalog,
        outer_call_ctx=call_ctx,
    )
    state = runner.resume_run(
        Path(str(log_path).strip()),
        executor,
        read_only_tools=ro_tools,
        target_document_tools=_document_tools(eff_catalog),
        target_document_uuid=target_document_uuid,
    )
    return plan_run_state_to_dict(state)


__all__ = [
    "collect_catalog_read_only_tools",
    "plan_run_state_to_dict",
    "resolve_toolset_catalog",
    "run_macro_launch",
    "run_macro_recover",
]

"""Transport-agnostic `macro` domain service (`launch`, `recover`) backed by `DesignPlanRunner`
and `ToolsetCatalog`.
"""

import contextlib
import json
import os
import secrets
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import mcp.types as types
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from eprjphys.orchestration.design_plan import (
    DENIED_TOOLS,
    DesignPlanError,
    DesignPlanRunner,
    PlanRunState,
    PlanStepSpec,
)
from eprjphys.services.intent_service import validate_output_file_path
from eprjphys.services.output_paths import check_output_root, require_new_output
from eprjphys.services.runtime_contracts import (
    MacroExecutionHooks,
    RegisteredToolProtocol,
    RuntimeContextProtocol,
    ToolCallContextProtocol,
    ToolsetCatalogProtocol,
    get_macro_execution_hooks,
)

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
    runtime: RuntimeContextProtocol | None = None,
    catalog: ToolsetCatalogProtocol | None = None,
) -> ToolsetCatalogProtocol:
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


def collect_catalog_read_only_tools(catalog: ToolsetCatalogProtocol) -> frozenset[str]:
    """Return the set of canonical tool names marked `read_only_hint=True` in `catalog`."""
    return frozenset(
        reg.name
        for reg in catalog.all_tools
        if bool(getattr(reg.meta.annotations, "read_only_hint", False))
    )


def _normalize_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _document_tools(catalog: ToolsetCatalogProtocol) -> frozenset[str]:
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


def _map_step_exception(
    hooks: MacroExecutionHooks,
    exc: Exception,
    tool_name: str,
    corr_id: str | None,
    *,
    meta: Any,
    execution_started: bool,
) -> dict[str, Any]:
    try:
        return hooks.map_exception_to_error_payload(
            exc,
            tool_name,
            corr_id,
            meta=meta,
            execution_started=execution_started,
        )
    except TypeError:
        return hooks.map_exception_to_error_payload(exc, tool_name, corr_id)


def _invoke_catalog_step(
    reg_tool: RegisteredToolProtocol,
    step_args: Mapping[str, Any],
    *,
    runtime: RuntimeContextProtocol,
    outer_call_ctx: ToolCallContextProtocol | None,
    hooks: MacroExecutionHooks | None = None,
) -> dict[str, Any]:
    eff_hooks = hooks if hooks is not None else get_macro_execution_hooks()
    corr_id = (
        outer_call_ctx.correlation_id
        if outer_call_ctx is not None
        else (eff_hooks.get_correlation_id() or f"corr_{secrets.token_hex(6)}")
    )
    inner_ctx = eff_hooks.create_call_context(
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
        payload = _map_step_exception(
            eff_hooks,
            exc,
            reg_tool.name,
            corr_id,
            meta=reg_tool.meta,
            execution_started=False,
        )
        payload["executed"] = False
        payload["retry_safe"] = False
        return payload

    execution_started = False
    try:
        with eff_hooks.bind_routing_and_bridge_scope(
            runtime,
            reg_tool.meta,
            step_args,
            tool_name=reg_tool.name,
        ):
            execution_started = True
            raw_out = eff_hooks.execute_step(
                runtime=runtime,
                tool_name=reg_tool.name,
                meta=reg_tool.meta,
                step_args=step_args,
                inner_ctx=inner_ctx,
                outer_call_ctx=outer_call_ctx,
                bound_fn=bound_fn,
                is_async=is_async,
            )
        normalized = _normalize_step_output(raw_out)
        eff_hooks.maybe_cache_board_metadata(runtime, normalized)
        return normalized
    except Exception as exc:
        return _map_step_exception(
            eff_hooks,
            exc,
            reg_tool.name,
            corr_id,
            meta=reg_tool.meta,
            execution_started=execution_started,
        )


def _build_step_executor(
    *,
    runtime: RuntimeContextProtocol | None,
    catalog: ToolsetCatalogProtocol | Mapping[str, Any],
    outer_call_ctx: ToolCallContextProtocol | None,
    target_client_id: str | None = None,
    hooks: MacroExecutionHooks | None = None,
):
    eff_hooks = hooks if hooks is not None else get_macro_execution_hooks()
    plan_target_cid = _normalize_optional_str(target_client_id)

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

        effective_args = dict(step_args)
        if plan_target_cid is not None:
            for key in ("target_client_id", "targetClientId"):
                explicit_cid = _normalize_optional_str(effective_args.get(key))
                if explicit_cid is not None and explicit_cid != plan_target_cid:
                    return {
                        "ok": False,
                        "error_code": "PLAN_CLIENT_CONFLICT",
                        "message": (
                            f"Step tool {clean_tool!r} {key} {explicit_cid!r} conflicts with "
                            f"plan target_client_id {plan_target_cid!r}."
                        ),
                        "executed": False,
                        "retry_safe": False,
                    }
            if "target_client_id" in reg_tool.input_schema.get("properties", {}):
                effective_args.pop("targetClientId", None)
                effective_args["target_client_id"] = plan_target_cid

        return _invoke_catalog_step(
            reg_tool,
            effective_args,
            runtime=runtime,
            outer_call_ctx=outer_call_ctx,
            hooks=eff_hooks,
        )

    return _executor


def _resolve_plan_runner(
    runtime: RuntimeContextProtocol,
    *,
    read_only_tools: frozenset[str],
    plan_runner: DesignPlanRunner | None = None,
) -> DesignPlanRunner:
    if plan_runner is not None:
        return plan_runner
    existing = getattr(runtime, "plan_runner", None)
    if isinstance(existing, DesignPlanRunner):
        return existing
    return DesignPlanRunner(read_only_tools=read_only_tools)


def run_macro_launch(
    plan: Mapping[str, Any] | Sequence[PlanStepSpec | Mapping[str, Any]],
    *,
    log_path: str | Path | None = None,
    run_id: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    runtime: RuntimeContextProtocol | None = None,
    catalog: ToolsetCatalogProtocol | None = None,
    call_ctx: ToolCallContextProtocol | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
    hooks: MacroExecutionHooks | None = None,
    plan_runner: DesignPlanRunner | None = None,
) -> dict[str, Any]:
    """Compile and execute a declarative multi-step DAG design plan with write-ahead journaling."""
    eff_hooks = hooks if hooks is not None else get_macro_execution_hooks()
    eff_runtime = runtime if runtime is not None else eff_hooks.create_default_runtime()
    eff_catalog = resolve_toolset_catalog(eff_runtime, catalog)
    ro_tools = collect_catalog_read_only_tools(eff_catalog)
    runner = _resolve_plan_runner(
        eff_runtime, read_only_tools=ro_tools, plan_runner=plan_runner
    )

    validated_log: Path | None = None
    if log_path is not None and str(log_path).strip():
        validated_log = (
            log_path.resolve()
            if isinstance(log_path, Path)
            else validate_output_file_path(
                str(log_path),
                allowed_suffixes=(".jsonl", ".log"),
                allowed_roots=allowed_output_roots,
            )
        )
        require_new_output(validated_log)

    executor = _build_step_executor(
        runtime=eff_runtime,
        catalog=eff_catalog,
        outer_call_ctx=call_ctx,
        target_client_id=target_client_id,
        hooks=eff_hooks,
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
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    runtime: RuntimeContextProtocol | None = None,
    catalog: ToolsetCatalogProtocol | None = None,
    call_ctx: ToolCallContextProtocol | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
    hooks: MacroExecutionHooks | None = None,
    plan_runner: DesignPlanRunner | None = None,
) -> dict[str, Any]:
    """Safely resume an incomplete DAG plan run from its JSONL journal."""
    if not str(log_path).strip():
        raise DesignPlanError(
            "Provide a non-empty `log_path` to recover a plan run.",
            error_code="PLAN_LOG_NOT_FOUND",
        )
    eff_hooks = hooks if hooks is not None else get_macro_execution_hooks()
    eff_runtime = runtime if runtime is not None else eff_hooks.create_default_runtime()
    eff_catalog = resolve_toolset_catalog(eff_runtime, catalog)
    ro_tools = collect_catalog_read_only_tools(eff_catalog)
    runner = _resolve_plan_runner(
        eff_runtime, read_only_tools=ro_tools, plan_runner=plan_runner
    )

    if isinstance(log_path, Path):
        resolved_log = log_path.resolve()
        validated_log = (
            check_output_root(resolved_log, allowed_output_roots)
            if allowed_output_roots is not None or os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
            else resolved_log
        )
    else:
        validated_log = validate_output_file_path(
            str(log_path).strip(),
            allowed_suffixes=(".jsonl", ".log", ".json"),
            allowed_roots=allowed_output_roots,
        )

    executor = _build_step_executor(
        runtime=eff_runtime,
        catalog=eff_catalog,
        outer_call_ctx=call_ctx,
        target_client_id=target_client_id,
        hooks=eff_hooks,
    )
    state = runner.resume_run(
        validated_log,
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

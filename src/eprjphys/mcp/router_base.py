"""Declarative `DomainRouter` for modular EprjPhys MCP v2 tool registration.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
or any `routers/*.py` module so runtime type annotations stay concrete classes after
Cython `.pyd` compilation.
"""

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import mcp.types as types
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpRuntimeContext,
    SchedulerLane,
    ToolExecutionMeta,
)
from eprjphys.mcp.middleware import McpToolError, ToolCallContext, execute_tool_pipeline
from eprjphys.mcp.schemas.common import (
    BoardSourceMixin,
    build_tool_input_schema,
    build_tool_output_schema,
    catalog_input_schema,
)
from eprjphys.naming import MCP_COMMANDS, PREFIX, mcp_name

TOOL_NAME_PREFIX: str = PREFIX

PCB_PROBES_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "eprjphys_board_inspect",
        "eprjphys_board_pinout",
        "eprjphys_power_resistance",
    }
)


def _count_positional_params(fn: Callable[..., Any]) -> tuple[int, bool]:
    """Determine positional arity `(0..3, accepts_varargs)` once at registration time."""
    sig = inspect.signature(fn)
    positional = 0
    has_varargs = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
        elif param.kind == inspect.Parameter.VAR_POSITIONAL:
            has_varargs = True
    return positional, has_varargs


class _LazySchema:
    def __init__(self, make):
        self.make = make

    @cached_property
    def value(self):
        return self.make()


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """Immutable descriptor binding a tool's MCP schema, execution metadata, and handler."""

    name: str
    domain: str
    action: str
    description: str
    meta: ToolExecutionMeta
    handler: Callable[..., Any]
    request_model: type[BaseModel] | None
    response_model: type[BaseModel] | None
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    catalog_schema: dict[str, Any]
    title: str | None = None
    is_async: bool = False
    handler_arity: int = 1
    handler_has_varargs: bool = False

    def __getattribute__(self, name):
        value = object.__getattribute__(self, name)
        if isinstance(value, _LazySchema):
            return value.value
        return value

    def public_input_schema(
        self, profile: str = STANDARD_PROFILE, *, documented: bool = True
    ) -> dict[str, Any]:
        schema = self.input_schema if documented else self.catalog_schema
        if profile == PCB_PROBES_PROFILE:
            fields = schema.get("properties", {})
            blocked = {"out_path", "target_client_id", "target_document_uuid"}
            if blocked.intersection(fields):
                return {
                    **schema,
                    "properties": {k: v for k, v in fields.items() if k not in blocked},
                }
        return schema

    def to_mcp_tool(
        self, profile: str = STANDARD_PROFILE, *, documented: bool = False
    ) -> types.Tool:
        """Publish precomputed schemas. Session filters never edit the registration."""
        annotations = self.meta.annotations
        if profile == PCB_PROBES_PROFILE and self.name == "eprjphys_board_pinout":
            # File export is disabled in this profile, including for a forged call.
            annotations = ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            )
        routing: dict[str, Any] | None = None
        if self.meta.requires_live_eda:
            routing = {"eprjphys/requiresLiveEda": True}
            if self.meta.offline_if_present:
                routing["eprjphys/offlineIfPresent"] = list(self.meta.offline_if_present)
        return types.Tool(
            name=self.name,
            title=self.title,
            description=self.description,
            inputSchema=self.public_input_schema(profile, documented=documented),
            outputSchema=self.output_schema,
            annotations=annotations,
            _meta=routing,
        )

    def prepare_invocation(
        self,
        raw_arguments: Mapping[str, Any],
        runtime: McpRuntimeContext,
        call_ctx: ToolCallContext,
    ) -> tuple[Callable[[], Any], bool]:
        """Validate `raw_arguments` against `request_model` and bind the handler arguments."""
        first_arg: Any
        if self.request_model is not None:
            first_arg = self.request_model.model_validate(dict(raw_arguments))
            if isinstance(first_arg, BoardSourceMixin) and first_arg.missing_source:
                fields = first_arg.source_fields()
                raise McpToolError(
                    "Missing board input. Supply one of " + ", ".join(fields) + ".",
                    error_code="INVALID_ARGUMENT",
                    recovery_hints=[
                        'Pass a saved PCB, e.g. {"board_path": "demo.epro2"}.',
                        "Reuse a c_* board_ref from a prior PCB query or board_token from sync.",
                    ],
                    details={"source_fields": list(fields)},
                )
        else:
            first_arg = dict(raw_arguments)

        fn = self.handler
        if self.handler_has_varargs or self.handler_arity >= 3:
            return (lambda: fn(first_arg, runtime, call_ctx)), self.is_async
        if self.handler_arity == 2:
            return (lambda: fn(first_arg, runtime)), self.is_async
        if self.handler_arity == 1:
            return (lambda: fn(first_arg)), self.is_async
        return (lambda: fn()), self.is_async

    async def invoke(
        self,
        runtime: McpRuntimeContext,
        request_ctx: Any,
        raw_arguments: Mapping[str, Any] | None,
    ) -> types.CallToolResult:
        """Execute this tool through the 6-layer middleware pipeline."""
        return await execute_tool_pipeline(
            tool_name=self.name,
            meta=self.meta,
            runtime=runtime,
            request_ctx=request_ctx,
            raw_arguments=raw_arguments,
            validate_and_prepare=lambda args_dict, call_ctx: self.prepare_invocation(
                args_dict,
                runtime,
                call_ctx,
            ),
        )


class DomainRouter:
    """Declarative collector for tools belonging to a single EprjPhys domain.

    Example for Wave 2 domain routers (`src/eprjphys/mcp/routers/board.py`):
    ```python
    router = DomainRouter(domain="board", default_toolset="board")

    @router.tool(
        "validate",
        description="Parse and validate board structure and stackup.",
        request_model=BoardSanityRequest,
        response_model=BoardSanityResponse,
        lane="normal",
        read_only=True,
    )
    def board_sanity(req: BoardSanityRequest, runtime: McpRuntimeContext) -> dict[str, Any]:
        return run_board_sanity(req)
    ```
    """

    def __init__(self, domain: str, default_toolset: str | None = None) -> None:
        clean_domain = (domain or "").strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9]*", clean_domain):
            raise ValueError(f"Invalid router domain {domain!r}.")
        self.domain: str = clean_domain
        self.default_toolset: str = (default_toolset or clean_domain).strip().lower()
        self._tools: dict[str, RegisteredTool] = {}

    @property
    def tools(self) -> tuple[RegisteredTool, ...]:
        return tuple(self._tools.values())

    def _resolve_tool_identity(self, action_or_name: str) -> tuple[str, str]:
        token = (action_or_name or "").strip()
        if not token:
            raise ValueError("Tool action or canonical name must not be empty.")
        prefix = f"{TOOL_NAME_PREFIX}_{self.domain}_"
        if token.startswith(f"{TOOL_NAME_PREFIX}_") and not token.startswith(prefix):
            raise ValueError(f"Tool {token!r} belongs to a different domain than {self.domain!r}.")
        action = token.removeprefix(prefix).replace("-", "_")
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", action):
            raise ValueError(f"Invalid tool action {action!r}.")
        full_name = mcp_name(self.domain, action)
        if len(full_name) > 64:
            raise ValueError(f"Tool name exceeds 64 characters: {full_name}.")
        return full_name, action

    def add_tool(
        self,
        action_or_name: str,
        handler: Callable[..., Any],
        *,
        description: str | None = None,
        title: str | None = None,
        request_model: type[BaseModel] | None = None,
        response_model: type[BaseModel] | None = None,
        input_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        toolset: str | None = None,
        lane: SchedulerLane = "normal",
        timeout_s: float = 180.0,
        requires_live_eda: bool = False,
        offline_if_present: str | tuple[str, ...] = (),
        unsafe: bool | None = None,
        annotations: ToolAnnotations | None = None,
        read_only: bool | None = None,
        destructive: bool | None = None,
        idempotent: bool | None = None,
        open_world: bool = False,
        profiles: tuple[str, ...] | None = None,
        allow_artifact_spill_in_schema: bool = True,
        delegates_write_lane: bool = False,
    ) -> RegisteredTool:
        """Register a tool handler imperatively and return its `RegisteredTool`."""
        full_name, action = self._resolve_tool_identity(action_or_name)
        if full_name in self._tools:
            raise ValueError(f"Duplicate tool registration on router {self.domain!r}: {full_name}")

        resolved_toolset = (toolset or self.default_toolset).strip().lower()
        resolved_unsafe = (
            bool(unsafe)
            if unsafe is not None
            else (self.domain == "unsafe" or resolved_toolset == "unsafe")
        )

        if annotations is not None:
            resolved_annotations = annotations
        else:
            eff_read_only = (
                read_only if read_only is not None else (lane != "write" and not resolved_unsafe)
            )
            eff_destructive = destructive if destructive is not None else bool(resolved_unsafe)
            eff_idempotent = idempotent if idempotent is not None else bool(eff_read_only)
            resolved_annotations = ToolAnnotations(
                readOnlyHint=eff_read_only,
                destructiveHint=eff_destructive,
                idempotentHint=eff_idempotent,
                openWorldHint=open_world,
            )

        if profiles is not None:
            resolved_profiles = tuple(
                dict.fromkeys(str(p).strip().lower() for p in profiles if str(p).strip())
            )
        elif full_name in PCB_PROBES_TOOL_NAMES:
            resolved_profiles = (STANDARD_PROFILE, PCB_PROBES_PROFILE)
        else:
            resolved_profiles = (STANDARD_PROFILE,)

        if timeout_s <= 0:
            raise ValueError(f"timeout_s must be > 0 for tool {full_name}")

        offline_fields = (
            (offline_if_present,) if isinstance(offline_if_present, str) else offline_if_present
        )
        if offline_fields and not requires_live_eda:
            raise ValueError(f"{full_name}: offline sources require a live-data policy")
        if resolved_annotations.read_only_hint and resolved_annotations.destructive_hint:
            raise ValueError(f"{full_name}: destructive tools cannot be read-only")
        meta = ToolExecutionMeta(
            toolset=resolved_toolset,
            lane=lane,
            timeout_s=float(timeout_s),
            requires_live_eda=bool(requires_live_eda),
            offline_if_present=offline_fields,
            unsafe=resolved_unsafe,
            annotations=resolved_annotations,
            profiles=resolved_profiles,
            delegates_write_lane=bool(delegates_write_lane),
        )

        command = MCP_COMMANDS.get(full_name)
        resolved_desc = (
            description
            or (command.summary if command else None)
            or inspect.getdoc(handler)
            or full_name
        ).strip()
        resolved_input_schema = (
            dict(input_schema)
            if input_schema is not None
            else _LazySchema(lambda: build_tool_input_schema(request_model))
        )
        resolved_output_schema = (
            dict(output_schema)
            if output_schema is not None
            else _LazySchema(lambda: build_tool_output_schema(
                response_model, allow_artifact_spill=allow_artifact_spill_in_schema,
            ))
        )

        for key in offline_fields:
            schema = (resolved_input_schema.value if isinstance(resolved_input_schema, _LazySchema)
                      else resolved_input_schema)
            if key not in schema.get("properties", {}):
                raise ValueError(f"{full_name}: unknown offline selector {key!r}")

        arity, has_varargs = _count_positional_params(handler)
        is_async = inspect.iscoroutinefunction(handler)

        reg = RegisteredTool(
            name=full_name,
            domain=self.domain,
            action=action,
            description=resolved_desc,
            title=title,
            meta=meta,
            handler=handler,
            request_model=request_model,
            response_model=response_model,
            input_schema=resolved_input_schema,
            catalog_schema=(resolved_input_schema if isinstance(resolved_input_schema, _LazySchema)
                            else catalog_input_schema(resolved_input_schema)),
            output_schema=resolved_output_schema,
            is_async=is_async,
            handler_arity=arity,
            handler_has_varargs=has_varargs,
        )
        self._tools[full_name] = reg
        return reg

    def tool(
        self,
        action_or_name: str,
        *,
        description: str | None = None,
        title: str | None = None,
        request_model: type[BaseModel] | None = None,
        response_model: type[BaseModel] | None = None,
        input_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        toolset: str | None = None,
        lane: SchedulerLane = "normal",
        timeout_s: float = 180.0,
        requires_live_eda: bool = False,
        offline_if_present: str | tuple[str, ...] = (),
        unsafe: bool | None = None,
        annotations: ToolAnnotations | None = None,
        read_only: bool | None = None,
        destructive: bool | None = None,
        idempotent: bool | None = None,
        open_world: bool = False,
        profiles: tuple[str, ...] | None = None,
        allow_artifact_spill_in_schema: bool = True,
        delegates_write_lane: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator registering a sync or async domain tool function onto this router."""

        def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.add_tool(
                action_or_name,
                fn,
                description=description,
                title=title,
                request_model=request_model,
                response_model=response_model,
                input_schema=input_schema,
                output_schema=output_schema,
                toolset=toolset,
                lane=lane,
                timeout_s=timeout_s,
                requires_live_eda=requires_live_eda,
                offline_if_present=offline_if_present,
                unsafe=unsafe,
                annotations=annotations,
                read_only=read_only,
                destructive=destructive,
                idempotent=idempotent,
                open_world=open_world,
                profiles=profiles,
                allow_artifact_spill_in_schema=allow_artifact_spill_in_schema,
                delegates_write_lane=delegates_write_lane,
            )
            return fn

        return _decorator


__all__ = [
    "DomainRouter",
    "PCB_PROBES_TOOL_NAMES",
    "RegisteredTool",
    "TOOL_NAME_PREFIX",
]

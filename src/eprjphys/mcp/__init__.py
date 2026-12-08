"""MCP tool manifest, progressive protocol registry, and JSON-RPC 2.0 dispatcher."""

from __future__ import annotations

from eprjphys.mcp.design_plan import DesignPlanError, DesignPlanRunner, compile_plan
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.registry import (
    ApiInvokePolicy,
    PolicyViolationError,
    ToolArgumentError,
    ToolDefinition,
    ToolDefinitionRegistry,
)
from eprjphys.mcp.response_store import ResponseStore
from eprjphys.mcp.server import (
    TOOL_MANIFEST,
    build_tool_registry,
    dispatch_tool,
    dispatch_tool_json,
    dumps_tool_manifest,
    get_api_invoke_policy,
    get_execution_history,
    get_handle_store,
    get_plan_runner,
    get_response_store,
    get_tool_manifest,
    get_tool_registry,
    handle_jsonrpc_request,
    reset_runtime_stores,
    run_stdio_server,
)
from eprjphys.mcp.stdio_framing import (
    FramedMessage,
    encode_content_length_frame,
    read_stdio_frame,
    write_stdio_frame,
)
from eprjphys.mcp.stdio_proxy import StdioMcpProxy, StdioProxyConfig

__all__ = [
    "TOOL_MANIFEST",
    "ApiInvokePolicy",
    "DesignPlanError",
    "DesignPlanRunner",
    "FramedMessage",
    "HandleStore",
    "HandleStoreError",
    "PolicyViolationError",
    "ResponseStore",
    "StdioMcpProxy",
    "StdioProxyConfig",
    "ToolArgumentError",
    "ToolDefinition",
    "ToolDefinitionRegistry",
    "build_tool_registry",
    "compile_plan",
    "dispatch_tool",
    "dispatch_tool_json",
    "dumps_tool_manifest",
    "encode_content_length_frame",
    "get_api_invoke_policy",
    "get_execution_history",
    "get_handle_store",
    "get_plan_runner",
    "get_response_store",
    "get_tool_manifest",
    "get_tool_registry",
    "handle_jsonrpc_request",
    "read_stdio_frame",
    "reset_runtime_stores",
    "run_stdio_server",
    "write_stdio_frame",
]

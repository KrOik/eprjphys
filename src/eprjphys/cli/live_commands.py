"""CLI parser registration and execution for `naming.LIVE_COMMANDS` via MCP v2 routers."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from typing import Any

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from eprjphys import naming
from eprjphys.mcp.context import STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS
from eprjphys.mcp.toolsets import ToolsetCatalog
from eprjphys.server import daemon as daemon_mod


def _unwrap_nullable_schema(prop_schema: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the primary non-null JSON Schema branch from a Pydantic v2 `anyOf` field."""
    any_of = prop_schema.get("anyOf")
    if isinstance(any_of, list):
        non_null = [
            branch
            for branch in any_of
            if isinstance(branch, Mapping) and branch.get("type") != "null"
        ]
        if len(non_null) == 1:
            merged = dict(non_null[0])
            for key in ("description", "default"):
                if key in prop_schema and key not in merged:
                    merged[key] = prop_schema[key]
            return merged
    return dict(prop_schema)


def _resolve_ref(schema: Mapping[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        target = defs.get(ref.removeprefix("#/$defs/"))
        if isinstance(target, Mapping):
            return dict(target)
    return dict(schema)


def _parse_cli_array(item_schema: Mapping[str, Any], defs: Mapping[str, Any]) -> Any:
    resolved_item = _resolve_ref(_unwrap_nullable_schema(item_schema), defs)
    item_type = str(resolved_item.get("type") or "string")
    tuple_len = resolved_item.get("minItems") or (
        len(resolved_item["prefixItems"])
        if isinstance(resolved_item.get("prefixItems"), list)
        else None
    )

    def _parse(raw: str) -> list[Any]:
        text = raw.strip()
        if text.startswith("["):
            data = json.loads(text)
            if not isinstance(data, list):
                raise argparse.ArgumentTypeError("Expected a JSON array.")
            return data
        if item_type == "object":
            raise argparse.ArgumentTypeError("Expected a JSON array of objects.")
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if item_type == "array":
            nums = [float(p) for p in parts]
            step = int(tuple_len) if tuple_len else 3
            if len(nums) % step != 0:
                raise argparse.ArgumentTypeError(
                    f"Expected a JSON array or multiples of {step} comma-separated numbers."
                )
            return [nums[i : i + step] for i in range(0, len(nums), step)]
        if item_type == "number":
            return [float(p) for p in parts]
        if item_type == "integer":
            return [int(p) for p in parts]
        return parts

    return _parse


def _live_catalog() -> ToolsetCatalog:
    catalog = ToolsetCatalog()
    for router in ALL_DOMAIN_ROUTERS:
        catalog.register_router(router)
    return catalog


def add_live_command_parsers(groups: Mapping[str, Any]) -> None:
    """Register CLI parsers for `naming.LIVE_COMMANDS` from canonical MCP v2 tool schemas."""
    catalog = _live_catalog()
    for cmd in naming.LIVE_COMMANDS:
        reg = catalog.get(cmd.mcp)
        if reg is None:
            continue
        parser = groups[cmd.domain].add_parser(cmd.action, help=cmd.summary)
        arg_keys: list[str] = []
        if cmd.action != "regression":
            parser.add_argument("--port", type=int, help="Local shared daemon port")

        root_schema = reg.input_schema
        defs = root_schema.get("$defs") if isinstance(root_schema.get("$defs"), Mapping) else {}
        properties = root_schema.get("properties") or {}
        required_set = set(root_schema.get("required") or ())

        for field_name, raw_prop in properties.items():
            if not isinstance(raw_prop, Mapping):
                continue
            prop = _resolve_ref(_unwrap_nullable_schema(raw_prop), defs)
            arg_keys.append(field_name)
            options: dict[str, Any] = {
                "required": field_name in required_set,
                "default": None,
            }
            desc = prop.get("description")
            if isinstance(desc, str) and desc:
                options["help"] = desc

            prop_type = prop.get("type")
            if prop_type == "boolean":
                options["action"] = argparse.BooleanOptionalAction
            elif prop_type == "array":
                item_schema = prop.get("items")
                if not isinstance(item_schema, Mapping):
                    prefix_items = prop.get("prefixItems")
                    item_schema = (
                        prefix_items[0]
                        if isinstance(prefix_items, list) and prefix_items
                        else {"type": "string"}
                    )
                options["type"] = _parse_cli_array(item_schema, defs)
            elif prop_type == "integer":
                options["type"] = int
            elif prop_type == "number":
                options["type"] = float
            elif prop_type == "object" or "properties" in prop or "additionalProperties" in prop:
                options["type"] = json.loads
            else:
                options["type"] = str

            if isinstance(prop.get("enum"), list):
                options["choices"] = prop["enum"]

            parser.add_argument("--" + field_name.replace("_", "-"), **options)

        parser.set_defaults(
            live_mcp_tool=cmd.mcp,
            live_mcp_action=cmd.action,
            live_mcp_fields=tuple(arg_keys),
        )


async def _call_via_daemon_http(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    port: int,
) -> dict[str, Any]:
    url = f"http://{daemon_mod.DEFAULT_DAEMON_HOST}:{int(port)}/mcp"
    timeout = httpx2.Timeout(10.0, read=180.0)
    async with (
        httpx2.AsyncClient(timeout=timeout, trust_env=False) as http_client,
        streamable_http_client(url, http_client=http_client, terminate_on_close=True) as (
            read_stream,
            write_stream,
        ),
        ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
    ):
        await session.initialize()
        res = await session.call_tool(tool_name, arguments)
        data = res.structured_content
        if isinstance(data, Mapping) and data.get("truncated") is True and data.get("resource_uri"):
            full = await session.read_resource(str(data["resource_uri"]))
            return dict(json.loads(getattr(full.contents[0], "text", "{}")))
        if isinstance(data, Mapping):
            return dict(data)
        return {"ok": not res.is_error}


async def _call_inproc_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    catalog = _live_catalog()
    reg = catalog.get(tool_name)
    if reg is None:
        raise ValueError(f"Unknown live command tool: {tool_name}")
    runtime = McpRuntimeContext(profile=STANDARD_PROFILE)
    res = await reg.invoke(runtime, None, arguments)
    if isinstance(res.structured_content, Mapping):
        data = dict(res.structured_content)
        if data.get("truncated") is True and isinstance(data.get("artifact_id"), str):
            return dict(runtime.artifacts.get_payload(data["artifact_id"]))
        return data
    return {"ok": not res.is_error}


def run_live_cli_command(args: argparse.Namespace) -> dict[str, Any]:
    """Execute a parsed `LIVE_COMMANDS` CLI invocation locally or against the running daemon."""
    tool_name = str(args.live_mcp_tool)
    action = str(args.live_mcp_action)
    field_names: tuple[str, ...] = getattr(args, "live_mcp_fields", ())
    fields = {
        key: getattr(args, key)
        for key in field_names
        if getattr(args, key, None) is not None
    }
    explicit_port = getattr(args, "port", None)
    needs_live_daemon = (
        explicit_port is not None
        and (not fields.get("repo_root") or action == "savepoint")
    ) or (
        tool_name.startswith("eprjphys_workbench_")
        and not fields.get("repo_root")
        and action != "savepoint"
    )

    if needs_live_daemon:
        target_port = int(explicit_port or daemon_mod.DEFAULT_DAEMON_PORT)
        try:
            return anyio.run(
                lambda: _call_via_daemon_http(tool_name, fields, port=target_port)
            )
        except Exception as exc:
            return {
                "ok": False,
                "error_code": "BRIDGE_OFFLINE",
                "error": f"Failed to reach local EprjPhys daemon on 127.0.0.1:{target_port}: {exc}",
            }

    return anyio.run(lambda: _call_inproc_tool(tool_name, fields))

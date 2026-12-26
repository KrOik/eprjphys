"""CLI parser registration and execution for `naming.LIVE_COMMANDS` via MCP v2 routers."""

from __future__ import annotations

import argparse
import importlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys import naming

from .common import add_engine_args, validate_distinct_outputs

_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "anyio": ("anyio", None),
    "STANDARD_PROFILE": ("eprjphys.mcp.context", "STANDARD_PROFILE"),
    "McpRuntimeContext": ("eprjphys.mcp.context", "McpRuntimeContext"),
    "RegisteredTool": ("eprjphys.mcp.router_base", "RegisteredTool"),
    "ALL_DOMAIN_ROUTERS": ("eprjphys.mcp.routers", "ALL_DOMAIN_ROUTERS"),
    "ToolsetCatalog": ("eprjphys.mcp.toolsets", "ToolsetCatalog"),
    "engine_target": ("eprjphys.cli.shared_engine", "engine_target"),
    "run_daemon": ("eprjphys.cli.shared_engine", "run_daemon"),
    "tool_payload": ("eprjphys.cli.shared_engine", "tool_payload"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        module_name, attr_name = target
        mod = importlib.import_module(module_name)
        value = mod if attr_name is None else getattr(mod, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def _unwrap_nullable_schema(prop_schema: Mapping[str, Any]) -> dict[str, Any]:
    """Read nullable types in both JSON Schema and Pydantic union forms."""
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
            return _unwrap_nullable_schema(merged)
    schema = dict(prop_schema)
    if isinstance(schema.get("type"), list):
        kinds = [kind for kind in schema["type"] if kind != "null"]
        if len(kinds) == 1:
            schema["type"] = kinds[0]
    if isinstance(schema.get("enum"), list):
        schema["enum"] = [value for value in schema["enum"] if value is not None]
    return schema


def _resolve_ref(schema: Mapping[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        target = defs.get(ref.removeprefix("#/$defs/"))
        if isinstance(target, Mapping):
            return _unwrap_nullable_schema(target)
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


def _live_catalog() -> Any:
    catalog = _lazy("ToolsetCatalog")()
    for router in _lazy("ALL_DOMAIN_ROUTERS"):
        catalog.register_router(router)
    return catalog


def add_live_command_parsers(
    groups: Mapping[str, Any],
    *,
    domain_filter: str | None = None,
    action_filter: str | None = None,
) -> None:
    """Register CLI parsers for `naming.LIVE_COMMANDS` from canonical MCP v2 tool schemas."""
    matching = [
        cmd
        for cmd in naming.LIVE_COMMANDS
        if cmd.domain in groups
        and (domain_filter is None or cmd.domain == domain_filter)
        and (action_filter is None or cmd.action == action_filter)
    ]
    if not matching:
        return

    catalog = _live_catalog()
    for cmd in matching:
        reg = catalog.get(cmd.mcp)
        if reg is None:
            continue
        parser = groups[cmd.domain].add_parser(cmd.action, help=cmd.summary.replace("%", "%%"))
        arg_keys: list[str] = []
        add_engine_args(parser, live=True)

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
                # MCP descriptions are literal. argparse applies %-interpolation
                # when rendering help, including units such as impedance (%).
                options["help"] = desc.replace("%", "%%")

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
            live_registration=reg,
            live_mcp_fields=tuple(arg_keys),
        )


async def _call_inproc_tool(reg: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    runtime = _lazy("McpRuntimeContext")(profile=_lazy("STANDARD_PROFILE"))
    res = await reg.invoke(runtime, None, arguments)
    data = _lazy("tool_payload")(res)
    if data.get("ok") is not False and data.get("truncated") is True:
        artifact = data.get("artifact_id")
        if not isinstance(artifact, str):
            raise RuntimeError("Truncated local MCP result has no artifact ID.")
        return dict(runtime.artifacts.get_payload(artifact))
    return data


def _requires_daemon(reg: Any, fields: Mapping[str, Any]) -> bool:
    # Even without a connected EDA, cached workspaces and handles belong to the daemon.
    if reg.domain == "workbench" and reg.action == "transaction" and fields.get("action") == "sync":
        return True
    if reg.meta.needs_live_eda(fields):
        return True
    if reg.domain == "workbench" and reg.action in {"peers", "sync", "workspace", "history"}:
        return True
    return any(
        fields.get(key)
        for key in (
            "board_ref",
            "board_token",
            "job_id",
            "target_client_id",
            "target_document_uuid",
            "patch_refs",
        )
    )


def run_live_cli_command(args: argparse.Namespace) -> dict[str, Any]:
    """Send absolute filesystem arguments so daemon cwd cannot select another workspace."""
    tool_name = str(args.live_mcp_tool)
    fields = {
        key: getattr(args, key)
        for key in args.live_mcp_fields
        if getattr(args, key, None) is not None
    }
    for key in (
        "repo_root",
        "base_repo_root",
        "board_path",
        "gateway_export",
        "dsn_input_path",
        "dsn_output_path",
        "ses_input_path",
    ):
        if key in fields:
            path = fields[key].strip()
            if not path:
                raise ValueError(f"--{key.replace('_', '-')} requires a non-empty path.")
            if key == "dsn_output_path" and ".." in Path(path).parts:
                raise ValueError("--dsn-output-path cannot contain '..'.")
            fields[key] = str(Path(path).resolve())
    if fields.get("dsn_output_path"):
        if not fields.get("dsn_input_path"):
            raise ValueError("--dsn-output-path requires --dsn-input-path.")
        validate_distinct_outputs(
            [
                Path(fields[k])
                for k in ("board_path", "dsn_input_path", "ses_input_path")
                if k in fields
            ],
            [Path(fields["dsn_output_path"])],
        )
    cfg, _ = _lazy("engine_target")(
        args,
        prefer_local=True,
        live_required=_requires_daemon(args.live_registration, fields),
    )
    if cfg is not None:
        return _lazy("run_daemon")(cfg, tool_name, fields)
    return _lazy("anyio").run(_call_inproc_tool, args.live_registration, fields)

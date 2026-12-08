"""Thin MCP tool definitions exposing compact, canonical Top-N summaries."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from eprjphys.cli.main import (
    _cmd_analyze,
    _cmd_bench,
    _cmd_doctor,
    _cmd_draft_intent,
    _cmd_patch,
    _cmd_report,
    _cmd_validate,
)
from eprjphys.core.payload import dumps_canonical, error_envelope, sanitize_error_text


def _freeze(obj: Any) -> Any:
    """Recursively freeze dicts/lists into immutable canonical mappings and tuples."""
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _freeze(obj[k]) for k in sorted(obj.keys(), key=str)})
    if isinstance(obj, (list, tuple)):
        return tuple(_freeze(item) for item in obj)
    return obj


def _unfreeze(obj: Any) -> Any:
    """Return a fresh plain JSON-native deep copy of a frozen manifest structure."""
    if isinstance(obj, Mapping):
        return {str(k): _unfreeze(obj[k]) for k in sorted(obj.keys(), key=str)}
    if isinstance(obj, tuple):
        return [_unfreeze(item) for item in obj]
    return obj


_COMMON_ANALYSIS_PROPS: dict[str, Any] = {
    "board_path": {"type": "string"},
    "coupled": {"default": False, "type": "boolean"},
    "current_a": {"type": "number"},
    "dx_mm": {"default": 0.5, "type": "number"},
    "intent_path": {"type": "string"},
    "net": {"type": "string"},
    "sink_refs": {"items": {"type": "string"}, "type": "array"},
    "skip_return_path": {"default": False, "type": "boolean"},
    "source_refs": {"items": {"type": "string"}, "type": "array"},
    "top_n": {"default": 10, "type": "integer"},
    "voltage_v": {"type": "number"},
}

_RAW_TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "name": "eprjphys_doctor",
        "description": "Check solver stack and lceda-pro CLI floor.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {},
            "type": "object",
        },
    },
    {
        "name": "eprjphys_self_benchmark",
        "description": "Run 1 oz trace analytical vs FVM electro-thermal check.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {},
            "type": "object",
        },
    },
    {
        "name": "eprjphys_validate",
        "description": "Validate JLC .eprj3/.epro2/.epcb2 geometry and stackup.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "board_path": {"type": "string"},
                "with_cli": {"default": False, "type": "boolean"},
            },
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_draft_intent",
        "description": "Draft unconfirmed power-intent.yaml from board or netlist JSON.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                "input_path": {"type": "string"},
                "output_yaml": {"type": "string"},
            },
            "required": ["input_path", "output_yaml"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_analyze",
        "description": "Run 2.5D IR-Drop, via, thermal, and return-path scan (Top-N JSON).",
        "input_schema": {
            "additionalProperties": False,
            "properties": dict(_COMMON_ANALYSIS_PROPS),
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_propose_patch",
        "description": "Propose Shapely-verified additive patches (dry_run=true default).",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                **_COMMON_ANALYSIS_PROPS,
                "dry_run": {"default": True, "type": "boolean"},
            },
            "required": ["board_path"],
            "type": "object",
        },
    },
    {
        "name": "eprjphys_report",
        "description": "Render offline HTML heatmap report; return KPIs and path.",
        "input_schema": {
            "additionalProperties": False,
            "properties": {
                **_COMMON_ANALYSIS_PROPS,
                "output_html": {"type": "string"},
            },
            "required": ["board_path", "output_html"],
            "type": "object",
        },
    },
)

TOOL_MANIFEST: tuple[Mapping[str, Any], ...] = _freeze(_RAW_TOOL_MANIFEST)


def get_tool_manifest() -> list[dict[str, Any]]:
    """Return a fresh, canonical JSON-native deep copy of `TOOL_MANIFEST`."""
    return list(_unfreeze(TOOL_MANIFEST))


def dumps_tool_manifest(*, pretty: bool = False) -> str:
    """Serialize `TOOL_MANIFEST` to byte-stable canonical JSON for MCP `tools/list`."""
    return dumps_canonical(TOOL_MANIFEST, pretty=pretty)


def _validate_output_path(
    raw_path: Any,
    *,
    allowed_suffixes: tuple[str, ...],
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output file path against traversal, .git writes, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output path must be a non-empty string.")
    candidate = Path(raw_path)
    safe_raw = sanitize_error_text(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output path: {safe_raw!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"MCP output path {safe_raw!r} must have one of extensions {allowed_suffixes}."
        )
    if ".git" in resolved.parts:
        raise ValueError(f"Writing inside .git directory is forbidden: {safe_raw!r}")

    if allowed_roots is None:
        env_root = os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
        if env_root:
            roots = (Path(env_root).resolve(),)
        else:
            roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
    else:
        roots = tuple(r.resolve() for r in allowed_roots)

    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError("MCP output path is outside allowed output roots.")
    return resolved


def _require_str_arg(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Missing or invalid required string argument: {key!r}")
    return val


def dispatch_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Dispatch coarse-grained tool calls with structured error envelopes and path guards."""
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == "eprjphys_doctor":
            return {"ok": True, **_cmd_doctor()}
        if name == "eprjphys_self_benchmark":
            return {"ok": True, **_cmd_bench()}
        if name == "eprjphys_validate":
            board_path = Path(_require_str_arg(args, "board_path"))
            return {
                "ok": True,
                **_cmd_validate(board_path, with_cli=bool(args.get("with_cli", False))),
            }
        if name == "eprjphys_draft_intent":
            in_path = Path(_require_str_arg(args, "input_path"))
            out_yaml = _validate_output_path(
                args.get("output_yaml"),
                allowed_suffixes=(".yaml", ".yml"),
                allowed_roots=allowed_output_roots,
            )
            return {"ok": True, **_cmd_draft_intent(in_path, out_yaml)}
        if name == "eprjphys_analyze":
            board_path = Path(_require_str_arg(args, "board_path"))
            return {
                "ok": True,
                **_cmd_analyze(
                    board_path,
                    net=args.get("net"),
                    intent_path=Path(args["intent_path"]) if args.get("intent_path") else None,
                    source_refs=args.get("source_refs"),
                    sink_refs=args.get("sink_refs"),
                    voltage_v=args.get("voltage_v"),
                    current_a=args.get("current_a"),
                    dx_mm=float(args.get("dx_mm", 0.5)),
                    coupled=bool(args.get("coupled", False)),
                    skip_return_path=bool(args.get("skip_return_path", False)),
                    top_n=int(args.get("top_n", 10)),
                ),
            }
        if name == "eprjphys_propose_patch":
            board_path = Path(_require_str_arg(args, "board_path"))
            dry_run = bool(args.get("dry_run", True))
            return {
                "ok": True,
                **_cmd_patch(
                    board_path,
                    net=args.get("net"),
                    intent_path=Path(args["intent_path"]) if args.get("intent_path") else None,
                    source_refs=args.get("source_refs"),
                    sink_refs=args.get("sink_refs"),
                    voltage_v=args.get("voltage_v"),
                    current_a=args.get("current_a"),
                    dx_mm=float(args.get("dx_mm", 0.5)),
                    coupled=bool(args.get("coupled", False)),
                    skip_return_path=bool(args.get("skip_return_path", False)),
                    top_n=int(args.get("top_n", 10)),
                    apply=not dry_run,
                ),
            }
        if name == "eprjphys_report":
            board_path = Path(_require_str_arg(args, "board_path"))
            out_html = _validate_output_path(
                args.get("output_html"),
                allowed_suffixes=(".html", ".htm"),
                allowed_roots=allowed_output_roots,
            )
            return {
                "ok": True,
                **_cmd_report(
                    board_path,
                    out_html,
                    net=args.get("net"),
                    intent_path=Path(args["intent_path"]) if args.get("intent_path") else None,
                    source_refs=args.get("source_refs"),
                    sink_refs=args.get("sink_refs"),
                    voltage_v=args.get("voltage_v"),
                    current_a=args.get("current_a"),
                    dx_mm=float(args.get("dx_mm", 0.5)),
                    coupled=bool(args.get("coupled", False)),
                    skip_return_path=bool(args.get("skip_return_path", False)),
                    top_n=int(args.get("top_n", 10)),
                ),
            }
        return error_envelope(f"Unknown EprjPhys MCP tool: {name}", error_type="KeyError")
    except Exception as exc:
        return error_envelope(exc)


def dispatch_tool_json(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
    pretty: bool = False,
) -> str:
    """Dispatch an MCP tool call and return canonical compact JSON."""
    payload = dispatch_tool(
        name,
        arguments,
        allowed_output_roots=allowed_output_roots,
    )
    return dumps_canonical(payload, pretty=pretty)

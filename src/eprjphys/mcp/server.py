"""Thin MCP tool definitions exposing only coarse Top-N summaries to upstream agents."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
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

TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "name": "eprjphys_doctor",
        "description": "Inspect installed solver libraries and lceda-pro CLI version floor.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "eprjphys_self_benchmark",
        "description": "Run built-in 1 oz trace analytical vs FVM electro-thermal verification.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "eprjphys_validate",
        "description": "Parse and validate a JLC .eprj3/.epro2/.epcb2 board geometry and stackup.",
        "input_schema": {
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "with_cli": {"type": "boolean", "default": False},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "eprjphys_draft_intent",
        "description": "Draft an unconfirmed power-intent.yaml from a JLC board or netlist JSON.",
        "input_schema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string"},
                "output_yaml": {"type": "string"},
            },
            "required": ["input_path", "output_yaml"],
            "additionalProperties": False,
        },
    },
    {
        "name": "eprjphys_analyze",
        "description": (
            "Run deterministic 2.5D DC IR-Drop, via current check, optional coupled thermal, "
            "and high-speed return-path analysis; returns compact Top-N metrics only."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "net": {"type": "string"},
                "intent_path": {"type": "string"},
                "source_refs": {"type": "array", "items": {"type": "string"}},
                "sink_refs": {"type": "array", "items": {"type": "string"}},
                "voltage_v": {"type": "number"},
                "current_a": {"type": "number"},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
                "skip_return_path": {"type": "boolean", "default": False},
                "top_n": {"type": "integer", "default": 10},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "eprjphys_propose_patch",
        "description": (
            "Generate Shapely-verified free-space additive layout patches and downgrade advice "
            "(dry_run=True by default)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "net": {"type": "string"},
                "intent_path": {"type": "string"},
                "source_refs": {"type": "array", "items": {"type": "string"}},
                "sink_refs": {"type": "array", "items": {"type": "string"}},
                "voltage_v": {"type": "number"},
                "current_a": {"type": "number"},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["board_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "eprjphys_report",
        "description": (
            "Render an offline interactive single-file HTML heatmap report to disk and return "
            "the file path with compact summary metrics."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "board_path": {"type": "string"},
                "output_html": {"type": "string"},
                "net": {"type": "string"},
                "intent_path": {"type": "string"},
                "source_refs": {"type": "array", "items": {"type": "string"}},
                "sink_refs": {"type": "array", "items": {"type": "string"}},
                "voltage_v": {"type": "number"},
                "current_a": {"type": "number"},
                "dx_mm": {"type": "number", "default": 0.5},
                "coupled": {"type": "boolean", "default": False},
            },
            "required": ["board_path", "output_html"],
            "additionalProperties": False,
        },
    },
)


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
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output path: {raw_path!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"MCP output path {raw_path!r} must have one of extensions {allowed_suffixes}."
        )
    if ".git" in resolved.parts:
        raise ValueError(f"Writing inside .git directory is forbidden: {raw_path!r}")

    if allowed_roots is None:
        env_root = os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
        if env_root:
            roots = (Path(env_root).resolve(),)
        else:
            roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
    else:
        roots = tuple(r.resolve() for r in allowed_roots)

    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError(
            f"MCP output path {str(resolved)!r} is outside allowed roots "
            f"{[str(r) for r in roots]}."
        )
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
                ),
            }
        return {
            "ok": False,
            "error": f"Unknown EprjPhys MCP tool: {name}",
            "error_type": "KeyError",
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
        }

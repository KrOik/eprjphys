"""Thin MCP tool definitions exposing only coarse Top-N summaries to upstream agents."""

from __future__ import annotations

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


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch coarse-grained tool calls without leaking raw solver grids."""
    args = arguments or {}
    if name == "eprjphys_doctor":
        return _cmd_doctor()
    if name == "eprjphys_self_benchmark":
        return _cmd_bench()
    if name == "eprjphys_validate":
        return _cmd_validate(
            Path(args["board_path"]),
            with_cli=bool(args.get("with_cli", False)),
        )
    if name == "eprjphys_draft_intent":
        return _cmd_draft_intent(Path(args["input_path"]), Path(args["output_yaml"]))
    if name == "eprjphys_analyze":
        return _cmd_analyze(
            Path(args["board_path"]),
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
        )
    if name == "eprjphys_propose_patch":
        dry_run = bool(args.get("dry_run", True))
        return _cmd_patch(
            Path(args["board_path"]),
            net=args.get("net"),
            intent_path=Path(args["intent_path"]) if args.get("intent_path") else None,
            source_refs=args.get("source_refs"),
            sink_refs=args.get("sink_refs"),
            voltage_v=args.get("voltage_v"),
            current_a=args.get("current_a"),
            dx_mm=float(args.get("dx_mm", 0.5)),
            coupled=bool(args.get("coupled", False)),
            apply=not dry_run,
        )
    if name == "eprjphys_report":
        return _cmd_report(
            Path(args["board_path"]),
            Path(args["output_html"]),
            net=args.get("net"),
            intent_path=Path(args["intent_path"]) if args.get("intent_path") else None,
            source_refs=args.get("source_refs"),
            sink_refs=args.get("sink_refs"),
            voltage_v=args.get("voltage_v"),
            current_a=args.get("current_a"),
            dx_mm=float(args.get("dx_mm", 0.5)),
            coupled=bool(args.get("coupled", False)),
        )
    raise KeyError(f"Unknown EprjPhys MCP tool: {name}")

"""Read local CLI JSON evidence without sending the entire document to a client."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


def register_slice(dom):
    p = dom["xref"].add_parser(
        "slice",
        help="Select original values from a JSON file or stdin.",
        description="Read one JSON document locally. Use MCP xref_slice for server result_ref.",
    )
    p.add_argument("source", help="JSON file or - for stdin.")
    target = p.add_mutually_exclusive_group()
    target.add_argument(
        "--path", help="One dot/bracket path, for example preview.components[0].pads"
    )
    target.add_argument(
        "--field", dest="paths", action="append", help="Exact field. Repeat up to 8 times."
    )
    target.add_argument("--search", help="Find a case-insensitive substring in keys or values.")
    p.add_argument(
        "--column",
        dest="columns",
        action="append",
        help="Relative field in each row. Repeat in order.",
    )
    p.add_argument("--directory", action="store_true", help="List child paths and sizes.")
    p.add_argument("--offset", type=int, default=0, help="Zero-based start. Resume at next_offset.")
    p.add_argument("--limit", type=int, default=50, help="Max rows or characters within 4 KiB.")
    p.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS)


def _number(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Non-finite number in the JSON input.")
    return value


def _load(source: str):
    if source == "-":
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stream.read()
    else:
        raw = Path(source).read_bytes()
    if not raw:
        raise ValueError("Expected one JSON document. Check the upstream command or file.")
    try:
        value = json.loads(raw, parse_constant=_number, parse_float=_number)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("Expected one UTF-8 or BOM-encoded JSON document.") from exc
    return value, len(raw)


def run(args: argparse.Namespace) -> tuple[dict, int]:
    from eprjphys.mcp.response_store import slice_document

    value, size = _load(args.source)
    # A pipeline must not turn a failed gate green just because its evidence was readable.
    status = {}
    if isinstance(value, dict):
        for key in ("ok", "runnable", "passed", "min_score_passed"):
            if isinstance(value.get(key), bool):
                status[key] = value[key]
        if value.get("verdict") in ("pass", "conditional", "fail"):
            status["verdict"] = value["verdict"]
    meta = {"source_status": status} if status else {}
    reserve = len(json.dumps(meta, separators=(",", ":"))) if meta else 0
    result = slice_document(
        value,
        raw_size=size,
        path=args.path,
        paths=args.paths,
        columns=args.columns,
        search=args.search,
        directory=args.directory,
        offset=args.offset,
        limit=args.limit,
        budget=4096 - reserve,
    )
    code = int(not result["ok"] or False in status.values() or status.get("verdict") == "fail")
    if status.get("runnable") is False:
        code = 2
    return {**result, **meta}, code

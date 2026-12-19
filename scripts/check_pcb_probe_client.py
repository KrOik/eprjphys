"""Check an installed CLI with an independent MCP client and the bundled PCB only.

Use the optional mcp and jsonschema packages in a client environment. The CLI and
its subprocess may use a different Python, or a standalone Windows executable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import subprocess
import tempfile
import tomllib
from importlib.metadata import version
from pathlib import Path


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _prepare(exe, directory):
    env = {
        "EPRJPHYS_HOME": str(directory / "home"),
        "DO_NOT_TRACK": "1",
        "EPRJPHYS_TELEMETRY": "0",
    }

    def about(flag):
        return subprocess.check_output(
            [exe, "kit", "about", flag],
            cwd=directory,
            env={**os.environ, **env},
            encoding="utf-8",
            timeout=60,
        ).strip()

    entry = tomllib.loads(about("--codex-config"))["mcp_servers"]["eprjphys"]
    other = json.loads(about("--mcp-config"))["mcpServers"]["eprjphys"]
    _check(entry == other, "Codex TOML and mcpServers JSON differ")
    demo = Path(about("--demo-board"))
    skill = Path(about("--skill-dir"))
    _check(demo.is_absolute() and demo.is_file(), "Missing bundled example")
    _check(skill.is_absolute() and (skill / "SKILL.md").is_file(), "Missing bundled skill")
    board = directory / "PCB 示例.epro2"
    shutil.copyfile(demo, board)
    return {**entry, "env": {**entry.get("env", {}), **env}}, board


async def _exercise(client, board):
    from jsonschema import Draft202012Validator

    server = await client.initialize()
    listing = await client.list_tools()
    _check(len(listing.tools) == 4 and not listing.nextCursor, "Unexpected tool manifest")
    validators = {}
    for tool in listing.tools:
        Draft202012Validator.check_schema(tool.inputSchema)
        validators[tool.name] = Draft202012Validator(tool.inputSchema)
    sizes = []

    async def call(tool, *, error=False, **args):
        name = "eprjphys_" + tool
        validators[name].validate(args)
        reply = await client.call_tool(name, args)
        body = reply.structuredContent
        _check(reply.isError == error and body is not None, f"Unexpected status from {name}")
        _check(len(reply.content) == 1, f"Missing or duplicate text from {name}")
        text = reply.content[0].text
        _check(json.loads(text) == body, f"Text and structured data disagree for {name}")
        sizes.append(len(text.encode("utf-8")))
        _check(sizes[-1] <= 4096, f"Compact response exceeds 4 KiB for {name}")
        return body

    neighborhood = "board_neighborhood"
    boards = await call(neighborhood, board_path=board.name, view="boards")
    _check(boards["page"]["total"] == 1, "Expected one PCB")
    window = [20, 6, 26, 10]
    region = await call(
        neighborhood,
        board_path=board.name,
        pcb_index=1,
        view="space",
        include_feature_counts=True,
        bbox_mm=window,
        columns=["layer", "coverage_pct"],
    )
    ref = region["board_ref"]
    first = await call(
        neighborhood,
        board_ref=ref,
        view="features",
        kinds=["via"],
        bbox_mm=window,
        page_size=1,
        columns=["index", "net"],
    )
    _check(region["feature_counts"]["via"] == first["page"]["total"] == 3, "Via count")
    cursor = first["page_ref"]
    last, middle = await asyncio.gather(
        call(neighborhood, page_ref=cursor, offset=2),
        call(neighborhood, page_ref=cursor, offset=1),
    )
    pages = (first, middle, last)
    _check([p["page"]["next_offset"] for p in pages] == [1, 2, None], "Page offsets")
    _check(len({p["rows"][0][0] for p in pages}) == 3, "Duplicate via across pages")
    pins = await call("board_pinout", board_ref=ref, designators=["C18"], view="pins")
    _check(pins["page"]["total"] == 2, "C18 pin count")

    pair = [{"from_pad": "C18.2", "to_pad": "U1.36"}]
    moves = [{"refdes": "C18", "dx_mm": 0.5, "dy_mm": 0.1, "rotate_deg": 90}]
    trial = {"board_ref": ref, "moves": moves, "pairs": pair}
    compact = await call(neighborhood, **trial)
    changes = await call(neighborhood, response_detail="changes", **trial)
    for key in ("delta", "result_ref"):
        _check(changes[key] == compact[key], f"Trial views disagree on {key}")
    evidence = await call(
        "xref_slice",
        result_ref=changes["result_ref"],
        path="preview.components[0].pads",
        columns=["pad", "net", "xy_mm"],
    )
    _check(len(evidence["rows"]) == 2, "C18 pad count")
    current = 0.01
    dc = await call(
        "power_resistance",
        board_ref=ref,
        pairs=pair,
        current_a=current,
        dx_mm=0.2,
        check_dx_mm=0.1,
    )
    _check(dc["summary"]["mesh_check"]["compared"] == 1, "Two-grid check failed")
    resistance = "baseline.results[0].resistance_mohm"
    loss = "baseline.results[0].dissipation_w"
    fields = await call(
        "xref_slice",
        result_ref=dc["result_ref"],
        paths=[resistance, loss],
    )
    _check(fields["complete"], "DC evidence incomplete")
    values = fields["values"]
    _check(
        values[resistance] > 0
        and math.isclose(values[resistance], 1e3 * values[loss] / current**2, rel_tol=1e-6),
        "Power loss and resistance disagree",
    )
    expired = await call("xref_slice", result_ref="r-invalid", path="x", error=True)
    _check(expired["error_code"] == "RESULT_EXPIRED", "Missing recovery status")
    await client.send_ping()
    _check((await client.list_tools()).tools == listing.tools, "Manifest changed after error")
    return {
        "client": version("mcp"),
        "protocol": server.protocolVersion,
        "tools": len(validators),
        "tool_calls": len(sizes),
        "expected_errors": 1,
        "max_body_bytes": max(sizes),
    }


async def check(exe):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with tempfile.TemporaryDirectory() as tmp:
        entry, board = _prepare(exe, Path(tmp))
        original = board.read_bytes()
        params = StdioServerParameters(**entry, cwd=tmp)
        async with (
            asyncio.timeout(180),
            stdio_client(params) as streams,
            ClientSession(*streams) as client,
        ):
            result = await _exercise(client, board)
        _check(board.read_bytes() == original, "The demo copy changed")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="eprjphys", help="Installed CLI name or executable path.")
    cli = shutil.which(parser.parse_args().cli)
    if not cli:
        parser.error("Install eprjphys or set --cli to its executable.")
    print(json.dumps(asyncio.run(check(Path(cli).resolve()))))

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

    def about(flag, *args):
        return subprocess.check_output(
            [exe, "kit", "info", flag, *args],
            cwd=directory,
            env={**os.environ, **env},
            encoding="utf-8",
            timeout=60,
        ).strip()

    # Standard sessions now use discovery. This client deliberately tests the
    # fixed, three-tool, read-only profile in both generated configurations.
    options = ("standalone", "--profile", "pcb-probes")
    entry = tomllib.loads(about("--codex-config", *options))["mcp_servers"]["eprjphys"]
    other = json.loads(about("--mcp-config", *options))["mcpServers"]["eprjphys"]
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
    expected = {"eprjphys_board_inspect", "eprjphys_board_pinout", "eprjphys_power_resistance"}
    _check(
        len(listing.tools) == len(expected)
        and {tool.name for tool in listing.tools} == expected
        and not listing.next_cursor,
        "Unexpected tool manifest",
    )
    validators = {}
    for tool in listing.tools:
        Draft202012Validator.check_schema(tool.input_schema)
        validators[tool.name] = Draft202012Validator(tool.input_schema)
    sizes = []
    compact_sizes = []

    async def call(tool, *, error=False, **args):
        name = "eprjphys_" + tool
        validators[name].validate(args)
        reply = await client.call_tool(name, args)
        body = reply.structured_content
        _check(reply.is_error == error and body is not None, f"Unexpected status from {name}")
        _check(len(reply.content) == 1, f"Missing or duplicate text from {name}")
        text = reply.content[0].text
        _check(json.loads(text) == body, f"Text and structured data disagree for {name}")
        sizes.append(len(text.encode("utf-8")))
        if args.get("response_detail") != "full":
            compact_sizes.append(sizes[-1])
            _check(sizes[-1] <= 4096, f"Compact response exceeds 4 KiB for {name}")
        return body

    async def evidence(body, path):
        if uri := body.get("resource_uri"):
            result = await client.read_resource(f"{uri}/slice/{path}")
            return json.loads(result.contents[0].text)
        value = body
        for key in path.split("/"):
            value = value[int(key)] if isinstance(value, list) else value[key]
        return value

    neighborhood = "board_inspect"
    boards = await call(neighborhood, board_path=str(board), view="boards")
    _check(boards["page"]["total"] == 1, "Expected one PCB")
    window = [20, 6, 26, 10]
    region = await call(
        neighborhood,
        board_path=str(board),
        pcb_index=1,
        view="space",
        include_feature_counts=True,
        bbox_mm=window,
        columns=["layer", "coverage_pct"],
    )
    ref = region["board_ref"]
    query = {
        "board_ref": ref,
        "view": "features",
        "kinds": ["via"],
        "bbox_mm": window,
        "limit": 1,
        "columns": ["index", "net"],
    }
    first = await call(neighborhood, **query)
    _check(region["feature_counts"]["via"] == first["page"]["total"] == 3, "Via count")
    last, middle = await asyncio.gather(
        call(neighborhood, offset=2, **query),
        call(neighborhood, cursor=first["nextCursor"], **query),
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
    _check(changes["delta"] == compact["delta"], "Trial views disagree on delta")
    full = await call(neighborhood, response_detail="full", **trial)
    pads = await evidence(full, "preview/components/0/pads")
    _check({p["pad"] for p in pads} == {"C18.1", "C18.2"}, "C18 pad evidence")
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
    full_dc = await call(
        "power_resistance",
        board_ref=ref,
        pairs=pair,
        current_a=current,
        dx_mm=0.2,
        check_dx_mm=0.1,
        response_detail="full",
    )
    values = await evidence(full_dc, "baseline/results/0")
    resistance = values["resistance_mohm"]
    _check(
        resistance > 0
        and math.isclose(resistance, 1e3 * values["dissipation_w"] / current**2, rel_tol=1e-6),
        "Power loss and resistance disagree",
    )
    expired = await call(neighborhood, board_ref="c_invalid", error=True)
    _check(expired["error_code"] == "HANDLE_NOT_FOUND", "Missing recovery status")
    await client.send_ping()
    _check((await client.list_tools()).tools == listing.tools, "Manifest changed after error")
    return {
        "client": version("mcp"),
        "protocol": server.protocol_version,
        "tools": len(validators),
        "tool_calls": len(sizes),
        "expected_errors": 1,
        "max_body_bytes": max(sizes),
        "max_compact_body_bytes": max(compact_sizes),
    }


async def check(exe):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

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

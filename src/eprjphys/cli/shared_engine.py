"""Reuse a verified local engine for read-only CLI jobs over MCP v2 Streamable HTTP."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import uuid
from pathlib import Path
from typing import Any

import anyio
import httpx2
import psutil
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from eprjphys.server.build_info import get_abi_fingerprint


def _connect() -> tuple[str, psutil.Process] | None:
    if os.name != "nt" or "LOCALAPPDATA" not in os.environ:
        return None
    path = Path(os.environ["LOCALAPPDATA"]) / "eprjphys" / "runtime" / "instance.json"
    if not path.is_file():
        return None
    conn = http.client.HTTPConnection("127.0.0.1", 49620, timeout=2)
    try:
        record = json.loads(path.read_text(encoding="utf8"))
        proc = psutil.Process(record["pid"])
        if (
            proc.create_time() != record["created"]
            or proc.exe() != record["path"]
            or proc.username() != psutil.Process().username()
        ):
            return None
        conn.connect()
        if not any(
            c.laddr == conn.sock.getpeername() and c.raddr == conn.sock.getsockname()
            for c in proc.net_connections("tcp4")
        ):
            conn.close()
            return None
        conn.request("GET", "/status")
        status = json.loads(conn.getresponse().read())
        if (
            status.get("instance_id") == record["instance_id"]
            and status.get("protocol_version") == 1
            and status.get("mcp_enabled")
            and not status.get("draining")
            and status.get("abi_fingerprint") == get_abi_fingerprint()
            and proc.is_running()
        ):
            return record["instance_id"], proc
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        psutil.Error,
        http.client.HTTPException,
    ):
        return None
    finally:
        conn.close()
    return None


def _post_lifecycle_checked(
    proc: psutil.Process,
    owner: str,
    path: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    headers = {"X-EprjPhys-Client-Id": owner, "Content-Type": "application/json"}
    conn = http.client.HTTPConnection("127.0.0.1", 49620, timeout=10)
    try:
        conn.connect()
        if not proc.is_running() or not any(
            c.laddr == conn.sock.getpeername() and c.raddr == conn.sock.getsockname()
            for c in proc.net_connections("tcp4")
        ):
            raise RuntimeError("Local engine identity changed")
        conn.request("POST", path, json.dumps(payload).encode("utf-8"), headers)
        resp = conn.getresponse()
        data = json.loads(resp.read())
        if resp.status != 200:
            raise RuntimeError(data.get("error_code", "ENGINE_UNAVAILABLE"))
        return data
    finally:
        conn.close()


async def _invoke_shared_mcp_tool(owner: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    timeout = httpx2.Timeout(30.0, read=180.0)
    async with (
        httpx2.AsyncClient(
            headers={"X-EprjPhys-Client-Id": owner},
            timeout=timeout,
            trust_env=False,
        ) as http_client,
        streamable_http_client(
            "http://127.0.0.1:49620/mcp",
            http_client=http_client,
            terminate_on_close=True,
        ) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
    ):
        await session.initialize()
        result = await session.call_tool(tool, args)
        data = result.structured_content
        if not isinstance(data, dict) or result.is_error:
            raise RuntimeError(str(data or "Engine request failed"))
        if data.get("truncated") is True and isinstance(data.get("resource_uri"), str):
            res_read = await session.read_resource(data["resource_uri"])
            text = getattr(res_read.contents[0], "text", "")
            full_doc = json.loads(text)
            if isinstance(full_doc, dict):
                data = full_doc
        return dict(data)


def run_shared(tool: str, local: Any, board: Any, **kwargs: Any) -> dict[str, Any]:
    # CLI file writers retain the existing output and path validation semantics.
    instance = None if kwargs.get("out_json") else _connect()
    if not instance:
        return local(board, **kwargs)
    instance_id, proc = instance
    owner = "cli-" + uuid.uuid4().hex

    registration = _post_lifecycle_checked(
        proc,
        owner,
        "/api/v1/lifecycle/register",
        {"kind": "cli"},
    )
    try:
        if registration.get("instance_id") != instance_id:
            raise RuntimeError("Engine changed during connection")
        args = {
            k: str(v.resolve()) if isinstance(v, Path) else v
            for k, v in kwargs.items()
            if k not in {"pretty", "out_json"} and v is not None and v != []
        }
        args.update(board_path=str(Path(board).resolve()), response_detail="full")
        data = anyio.run(lambda: _invoke_shared_mcp_tool(owner, tool, args))
        data.pop("board_ref", None)
        return data
    finally:
        with contextlib.suppress(Exception):
            _post_lifecycle_checked(
                proc,
                owner,
                "/api/v1/lifecycle/release",
                {"kind": "cli"},
            )

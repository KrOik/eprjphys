"""Reuse a verified local engine for read-only CLI jobs, without starting a service."""

import contextlib
import http.client
import json
import os
import uuid
from pathlib import Path

import psutil


def _connect():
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


def run_shared(tool, local, board, **kwargs):
    # CLI file writers retain the existing output and path validation semantics.
    instance = None if kwargs.get("out_json") else _connect()
    if not instance:
        return local(board, **kwargs)
    instance, proc = instance
    owner = "cli-" + uuid.uuid4().hex
    headers = {"X-EprjPhys-Client-Id": owner, "Content-Type": "application/json"}

    def request(path, payload):
        conn = http.client.HTTPConnection("127.0.0.1", 49620, timeout=180)
        try:
            conn.connect()
            if not proc.is_running() or not any(
                c.laddr == conn.sock.getpeername() and c.raddr == conn.sock.getsockname()
                for c in proc.net_connections("tcp4")
            ):
                raise RuntimeError("Local engine identity changed")
            conn.request("POST", path, json.dumps(payload).encode(), headers)
            resp = conn.getresponse()
            data = json.loads(resp.read())
            if resp.status != 200:
                raise RuntimeError(data.get("error_code", "ENGINE_UNAVAILABLE"))
            return data
        finally:
            conn.close()

    registration = request("/api/v1/lifecycle/register", {"kind": "cli"})
    try:
        if registration.get("instance_id") != instance:
            raise RuntimeError("Engine changed during connection")
        args = {
            k: str(v.resolve()) if isinstance(v, Path) else v
            for k, v in kwargs.items()
            if k not in {"pretty", "out_json"} and v is not None and v != []
        }
        args.update(board_path=str(Path(board).resolve()), response_detail="full")
        rpc = request(
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            },
        )
        result = rpc.get("result", {})
        data = result.get("structuredContent")
        if not isinstance(data, dict) or result.get("isError"):
            raise RuntimeError(str(data or rpc.get("error", "Engine request failed")))
        data.pop("board_ref", None)
        return data
    finally:
        with contextlib.suppress(Exception):
            request("/api/v1/lifecycle/release", {"kind": "cli"})

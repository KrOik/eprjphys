"""Reusable local HTTP bridge server and JSON client helpers for integration tests."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from eprjphys.server.http_bridge import create_bridge_server


@contextmanager
def running_bridge(
    tmp_path: Path | None = None,
    *,
    cache_dir: Path | None = None,
    max_body_bytes: int | None = None,
    quiet: bool = True,
) -> Iterator[str]:
    """Start an ephemeral local bridge server on 127.0.0.1:0 and yield its base URL."""
    resolved_cache = cache_dir
    if resolved_cache is None and tmp_path is not None:
        resolved_cache = tmp_path / "_bridge_cache"
    kwargs: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 0,
        "quiet": quiet,
    }
    if resolved_cache is not None:
        kwargs["cache_dir"] = resolved_cache
    if max_body_bytes is not None:
        kwargs["max_body_bytes"] = max_body_bytes
    server = create_bridge_server(**kwargs)
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    """Send an HTTP request to the local bridge and return ``(status, parsed_json)``."""
    req_headers: dict[str, str] = {}
    payload: bytes | None = None
    if isinstance(body, dict):
        req_headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode("utf-8")
    elif isinstance(body, bytes):
        req_headers["Content-Type"] = "application/octet-stream"
        payload = body
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=payload, headers=req_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}

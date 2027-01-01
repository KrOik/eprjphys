"""Compatibility shim delegating to canonical helpers in ``tests/bridge_helpers.py``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from bridge_helpers import http_request
from bridge_helpers import running_bridge as _canonical_running_bridge


@contextmanager
def running_bridge(
    tmp_path: Path | None = None,
    *,
    cache_dir: Path | None = None,
    max_body_bytes: int | None = None,
    quiet: bool = True,
) -> Iterator[str]:
    """Start an ephemeral local bridge server on 127.0.0.1:0 and yield its base URL."""
    server_kwargs: dict[str, Any] = {"quiet": quiet}
    if max_body_bytes is not None:
        server_kwargs["max_body_bytes"] = max_body_bytes
    with _canonical_running_bridge(tmp_path, cache_dir=cache_dir, **server_kwargs) as base_url:
        yield base_url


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
    status, _hdrs, raw_bytes = http_request(
        url,
        method=method,
        data=payload,
        headers=req_headers,
        timeout=timeout,
    )
    raw = raw_bytes.decode("utf-8")
    return status, json.loads(raw) if raw else {}

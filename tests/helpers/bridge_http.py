"""Compatibility shim delegating to canonical helpers in ``tests/bridge_helpers.py``."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from bridge_helpers import _http, _post_json, _serve, http_request, serve_bridge
from bridge_helpers import http_json as _canonical_http_json
from bridge_helpers import running_bridge as _canonical_running_bridge

post_json = _post_json


@contextmanager
def running_bridge() -> Iterator[str]:
    """Create and serve a fresh ephemeral loopback ``BridgeServer``."""
    with _canonical_running_bridge(quiet=False) as base_url:
        yield base_url


_running_bridge = running_bridge


def http_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Send an HTTP request and parse the response body as JSON."""
    return _canonical_http_json(url, method=method, data=body, headers=headers)


_http_json = http_json

__all__ = [
    "_http",
    "_http_json",
    "_post_json",
    "_running_bridge",
    "_serve",
    "http_json",
    "http_request",
    "post_json",
    "running_bridge",
    "serve_bridge",
]

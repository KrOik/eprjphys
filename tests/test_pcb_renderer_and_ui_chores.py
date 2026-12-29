"""Integration test for 2D PCB Canvas HTTP bridge board scene endpoint.

Frontend canvas renderer, GND field, thermal canvas, and UI chore tests live in
`jlc-extension/tests/pcb_renderer_and_ui_chores.test.mjs`.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def _running_bridge() -> Iterator[str]:
    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_http_bridge_board_scene_returns_full_geometry() -> None:
    """GET /api/v1/board/scene returns outline/pours/traces/pads/vias/components."""
    raw = demo_board_bytes()
    with _running_bridge() as base_url:
        status, inspected = _http_json(
            f"{base_url}/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert status == 200
        assert inspected["ok"] is True
        board_token = inspected["board_token"]

        sc_status, sc_payload = _http_json(
            f"{base_url}/api/v1/board/scene?board_token={board_token}"
        )
        assert sc_status == 200
        assert sc_payload["ok"] is True
        assert sc_payload["board_token"] == board_token

        scene = sc_payload["scene"]
        assert isinstance(scene, dict)
        for key in ("outline", "pours", "traces", "pads", "vias", "components"):
            assert key in scene, f"Missing scene key: {key}"

        assert isinstance(scene["bbox_mm"], list) and len(scene["bbox_mm"]) == 4
        assert isinstance(scene["outline"], dict)
        assert "exterior" in scene["outline"]
        assert isinstance(scene["pours"], list)
        assert isinstance(scene["traces"], list)
        assert isinstance(scene["pads"], list)
        assert isinstance(scene["vias"], list)
        assert isinstance(scene["components"], list)

"""HTTP bridge integration tests for Wave 58 study endpoints.

Covers:
- POST /api/v1/study/parallel-bus
- POST /api/v1/study/serpentine-delay
- POST /api/v1/study/soldermask-effect
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from eprjphys.server.http_bridge import BridgeServer

pytestmark = pytest.mark.integration


@contextmanager
def _serve(server: BridgeServer) -> Iterator[str]:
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


def _post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


@pytest.mark.integration
def test_wave58_parallel_bus_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/parallel-bus", {"paths": []})
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/parallel-bus",
            {
                "paths": [
                    {"name": "A", "length_mm": 30.0, "width_mm": 1.0, "r_th_k_w": 80.0},
                    {"name": "B", "length_mm": 30.0, "width_mm": 1.0, "r_th_k_w": 25.0},
                ],
                "total_current_a": 4.0,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["kcl_rel_err"] < 1e-12
        assert res["power_rel_err"] < 1e-12


@pytest.mark.integration
def test_wave58_serpentine_delay_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/serpentine-delay", {"n_legs": 1})
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/serpentine-delay",
            {"n_legs": 4, "leg_length_mm": 10.0, "spacing_mm": 0.2},
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["passive"] is True and res["reciprocal"] is True
        assert res["delay_speedup_ps"] > 0.0


@pytest.mark.integration
def test_wave58_soldermask_effect_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/soldermask-effect", {"coating_type": "unknown"}
        )
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/soldermask-effect",
            {"coating_type": "parylene", "coating_thickness_um": 50.0},
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["delta_z0_ohm"] < 0.0
        assert res["cooling_penalty_pct"] > 0.0

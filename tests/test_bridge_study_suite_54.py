"""HTTP bridge integration tests for Wave 54 study endpoints.

Covers:
- POST /api/v1/study/thermal-placement
- POST /api/v1/study/power-sequencing
- POST /api/v1/study/return-via-spacing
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
def test_wave54_thermal_placement_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/thermal-placement", {"devices": []})
        assert st_bad == 400

        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/thermal-placement",
            {
                "devices": [
                    {"refdes": "Q1", "x_mm": 18.0, "y_mm": 18.0, "power_w": 2.0},
                    {"refdes": "Q2", "x_mm": 21.0, "y_mm": 18.0, "power_w": 2.0},
                ],
                "optimize": True,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["after_peak_c"] < res["before_peak_c"]


@pytest.mark.integration
def test_wave54_power_sequencing_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/power-sequencing", {"rails": []})
        assert st_bad == 400

        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/power-sequencing",
            {
                "rails": [
                    {"name": "R1", "c_load_uf": 470.0, "i_limit_a": 4.0},
                    {"name": "R2", "c_load_uf": 470.0, "i_limit_a": 4.0},
                ],
                "optimize": True,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["after_max_droop_v"] <= res["before_max_droop_v"]


@pytest.mark.integration
def test_wave54_return_via_spacing_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/return-via-spacing",
            {"f_max_ghz": 5.0, "stitch_distance_mm": 1.2, "n_stitch_vias": 2},
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["matrix_spd"] is True
        assert res["l_loop_nh"] > 0.0

        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/return-via-spacing",
            {"stitch_distance_mm": 0.1, "via_drill_mm": 0.3},
        )
        assert st_bad == 400

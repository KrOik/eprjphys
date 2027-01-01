"""HTTP bridge integration tests for Wave 100 study endpoints (routes 67-70)."""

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
def test_wave100_routes_ok_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base:
        code, r1 = _post_json(
            f"{base}/api/v1/study/tline-fvm-2d",
            {"topology": "microstrip", "width_mm": 0.35, "height_mm": 0.2, "er": 4.2},
        )
        assert code == 200 and r1["ok"] is True and r1["duality_err"] < 1e-12

        code, r2 = _post_json(
            f"{base}/api/v1/study/bms-thermal",
            {"n_parallel": 4, "total_current_a": 80.0, "topology": "z_config"},
        )
        assert code == 200 and r2["ok"] is True and r2["kcl_rel"] < 1e-12

        code, r3 = _post_json(
            f"{base}/api/v1/study/led-thermal",
            {"i_drive_a": 0.7, "vf_ref_v": 3.0, "r_th_sa_k_w": 6.0},
        )
        assert code == 200 and r3["ok"] is True and r3["energy_balance_err_w"] < 1e-12

        code, r4 = _post_json(
            f"{base}/api/v1/study/cable-shield",
            {"shield_type": "solid_copper", "outer_radius_mm": 3.0, "thickness_mm": 0.12},
        )
        assert code == 200 and r4["ok"] is True and r4["confidence_level"] == "verified"

        bad, _ = _post_json(f"{base}/api/v1/study/tline-fvm-2d", {"er": 0.5})
        assert bad == 400
        bad2, _ = _post_json(f"{base}/api/v1/study/bms-thermal", {"n_parallel": 1})
        assert bad2 == 400
        bad3, _ = _post_json(f"{base}/api/v1/study/led-thermal", {"eta_wpe_ref": 1.5})
        assert bad3 == 400
        bad4, _ = _post_json(f"{base}/api/v1/study/cable-shield", {"outer_radius_mm": 0.0})
        assert bad4 == 400

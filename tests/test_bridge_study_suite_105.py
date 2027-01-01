"""HTTP bridge integration tests for Wave 105 study endpoints (routes 71-73 + CPWG)."""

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
def test_wave105_routes_and_cpwg() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base:
        c0, r0 = _post_json(
            f"{base}/api/v1/study/tline-fvm-2d",
            {"topology": "cpwg", "width_mm": 0.35, "height_mm": 0.2, "spacing_mm": 0.15},
        )
        assert c0 == 200 and r0["ok"] is True and r0["duality_err"] < 1e-12

        c1, r1 = _post_json(f"{base}/api/v1/study/ldo-psrr", {"v_in_v": 5.0, "v_out_v": 3.3})
        assert c1 == 200 and r1["ok"] is True and r1["temp_balance_err_k"] < 1e-12

        c2, r2 = _post_json(f"{base}/api/v1/study/crystal-margin", {"freq_mhz": 24.0})
        assert c2 == 200 and r2["ok"] is True and r2["bvd_res_err_ohm"] < 1e-9

        c3, r3 = _post_json(f"{base}/api/v1/study/ntc-budget", {"r25_ohm": 10000.0})
        assert c3 == 200 and r3["ok"] is True and r3["max_temp_balance_err_k"] < 1e-10

        b1, _ = _post_json(f"{base}/api/v1/study/ldo-psrr", {"v_in_v": 3.0, "v_out_v": 3.3})
        assert b1 == 400
        b2, _ = _post_json(f"{base}/api/v1/study/crystal-margin", {"freq_mhz": 0.0})
        assert b2 == 400
        b3, _ = _post_json(f"{base}/api/v1/study/ntc-budget", {"adc_bits": 2})
        assert b3 == 400

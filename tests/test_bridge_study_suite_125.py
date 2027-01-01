"""HTTP bridge integration tests for Wave 125 study endpoints (routes 86-89)."""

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
def test_wave125_routes_ok_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base:
        c1, r1 = _post_json(f"{base}/api/v1/study/usb-pd-thermal", {"i_load_a": 5.0})
        assert c1 == 200 and r1["ok"] is True and r1["kcl_rel"] < 1e-12

        c2, r2 = _post_json(f"{base}/api/v1/study/rogowski-coil", {"n_turns": 40})
        assert c2 == 200 and r2["ok"] is True and r2["flux_quad_rel_err"] < 1e-12

        c3, r3 = _post_json(f"{base}/api/v1/study/fuse-coordination", {"trace_width_mm": 3.0})
        assert c3 == 200 and r3["ok"] is True and r3["i2t_trace_a2s"] > 0.0

        c4, r4 = _post_json(f"{base}/api/v1/study/mlcc-acoustic", {"dielectric": "c0g_np0"})
        assert c4 == 200 and r4["ok"] is True and r4["spl_dba"] == 0.0

        b1, _ = _post_json(f"{base}/api/v1/study/usb-pd-thermal", {"n_vbus_pins": 0})
        assert b1 == 400
        b2, _ = _post_json(
            f"{base}/api/v1/study/rogowski-coil", {"r_in_mm": 15.0, "r_out_mm": 10.0}
        )
        assert b2 == 400
        b3, _ = _post_json(
            f"{base}/api/v1/study/fuse-coordination",
            {"fuse_i2t_melt_a2s": 100.0, "fuse_i2t_clear_a2s": 50.0},
        )
        assert b3 == 400
        b4, _ = _post_json(f"{base}/api/v1/study/mlcc-acoustic", {"dielectric": "invalid"})
        assert b4 == 400

"""HTTP bridge integration tests for Wave 190 (141 routes / 138 dialogs)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from eprjphys.server.http_bridge import BridgeServer

pytestmark = pytest.mark.integration


def _post_json(base: str, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base + path,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


@pytest.mark.integration
def test_wave190_study_routes_roundtrip() -> None:
    srv = BridgeServer(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    th.start()
    try:
        code, r1 = _post_json(base, "/api/v1/study/board-via-fix", {"n_vias": 2})
        assert code == 200 and r1["ok"] is True and r1["hom_flux_err"] < 1e-11

        code, r2 = _post_json(base, "/api/v1/study/thermal-3d-transient", {"power_w": 4.0})
        assert code == 200 and r2["ok"] is True and r2["energy_err_rel"] < 1e-11

        code, r3 = _post_json(base, "/api/v1/study/ac-proximity-fvm", {"freq_mhz": 5.0})
        assert code == 200 and r3["ok"] is True and r3["power_err_rel"] < 1e-12

        code, r4 = _post_json(base, "/api/v1/study/ibis-lossy-eye", {"line_length_mm": 150.0})
        assert code == 200 and r4["ok"] is True and r4["driver_kcl_err_a"] < 1e-12

        code, err = _post_json(base, "/api/v1/study/thermal-3d-transient", {"power_w": 0.0})
        assert code == 400 and err.get("ok") is False
    finally:
        srv.shutdown()

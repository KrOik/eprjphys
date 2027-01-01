"""HTTP bridge integration tests for Wave 160 (117 routes / 114 dialogs — Phase 4)."""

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
def test_wave160_phase4_deep_routes_roundtrip() -> None:
    srv = BridgeServer(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    th.start()
    try:
        code, r1 = _post_json(base, "/api/v1/study/mna-pdn-transient", {"i_step_a": 8.0})
        assert code == 200 and r1["ok"] is True and r1["max_kcl_res"] < 1e-11

        code, r2 = _post_json(base, "/api/v1/study/eddy-skin-2d", {"freq_khz": 5000.0})
        assert code == 200 and r2["ok"] is True and r2["power_err_rel"] < 1e-12

        code, r3 = _post_json(base, "/api/v1/study/peec-3d-inductance", {"n_bars": 4})
        assert code == 200 and r3["ok"] is True and r3["neumann_err_rel"] < 1e-12

        code, r4 = _post_json(base, "/api/v1/study/thermal-stress-2d-fem", {"delta_t_c": 100.0})
        assert code == 200 and r4["ok"] is True and r4["max_von_mises_mpa"] > 5.0

        code, err = _post_json(base, "/api/v1/study/peec-3d-inductance", {"n_bars": 1})
        assert code == 400 and err.get("ok") is False
    finally:
        srv.shutdown()

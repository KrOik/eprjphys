"""HTTP bridge integration tests for Wave 180 (133 routes / 130 dialogs)."""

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
def test_wave180_study_routes_roundtrip() -> None:
    srv = BridgeServer(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    th.start()
    try:
        code, r1 = _post_json(base, "/api/v1/study/pwm-emi-spectrum", {"t_rise_ns": 10.0})
        assert code == 200 and r1["ok"] is True and r1["parseval_rel"] < 1e-6

        code, r2 = _post_json(base, "/api/v1/study/siw-waveguide", {"freq_ghz": 12.0})
        assert code == 200 and r2["ok"] is True and r2["disp_id_rel"] < 1e-12

        code, r3 = _post_json(base, "/api/v1/study/moisture-caf", {"exposure_hours": 168.0})
        assert code == 200 and r3["ok"] is True and r3["uptake_err_pct"] < 1.0

        code, r4 = _post_json(base, "/api/v1/study/battery-2rc-ecm", {"i_pulse_a": 9.0})
        assert code == 200 and r4["ok"] is True and r4["soc_err"] < 1e-14

        code, err = _post_json(base, "/api/v1/study/moisture-caf", {"rh_pct": 150.0})
        assert code == 400 and err.get("ok") is False
    finally:
        srv.shutdown()

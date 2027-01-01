"""HTTP bridge integration tests for Wave 135 study endpoints (routes 94-97)."""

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
def test_wave135_routes_ok_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base:
        c1, r1 = _post_json(f"{base}/api/v1/study/thermal-via-array", {"via_grid_n": 4})
        assert c1 == 200 and r1["ok"] is True and r1["cond_id_rel"] < 1e-12

        c2, r2 = _post_json(f"{base}/api/v1/study/ddr-flyby", {"data_rate_mtps": 3200.0})
        assert c2 == 200 and r2["ok"] is True and r2["invariant_err"] < 1e-12

        c3, r3 = _post_json(f"{base}/api/v1/study/tvs-surge-8-20", {"v_oc_kv": 2.0})
        assert c3 == 200 and r3["ok"] is True and r3["energy_balance_rel"] < 1e-12

        c4, r4 = _post_json(f"{base}/api/v1/study/inverter-3ph", {"i_phase_rms_a": 25.0})
        assert c4 == 200 and r4["ok"] is True and r4["cond_id_rel"] < 1e-12

        b1, _ = _post_json(f"{base}/api/v1/study/thermal-via-array", {"fill_type": "bad"})
        assert b1 == 400
        b2, _ = _post_json(f"{base}/api/v1/study/ddr-flyby", {"n_chips": 1})
        assert b2 == 400
        b3, _ = _post_json(f"{base}/api/v1/study/tvs-surge-8-20", {"v_oc_kv": 0.0})
        assert b3 == 400
        b4, _ = _post_json(f"{base}/api/v1/study/inverter-3ph", {"f_pwm_khz": 0.0})
        assert b4 == 400

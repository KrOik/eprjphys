"""HTTP bridge integration tests for Wave 170 (125 routes / 122 dialogs — Phase 5)."""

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
def test_wave170_phase5_routes_roundtrip() -> None:
    srv = BridgeServer(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    th.start()
    try:
        code, r1 = _post_json(base, "/api/v1/study/krylov-thermal-rom", {"rom_order": 10})
        assert code == 200 and r1["ok"] is True and r1["dc_err_rel"] < 1e-10

        code, r2 = _post_json(base, "/api/v1/study/board-stackup-pde", {"n_conductors": 3})
        assert code == 200 and r2["ok"] is True and r2["fvm_duality_err"] < 1e-11

        code, r3 = _post_json(base, "/api/v1/study/lhs-si-yield", {"n_samples": 400})
        assert code == 200 and r3["ok"] is True and r3["stratification_ok"] is True

        code, r4 = _post_json(base, "/api/v1/study/redheffer-cascade", {"c_via_pf": 0.3})
        assert code == 200 and r4["ok"] is True and r4["max_sv"] <= 1.0 + 1e-12

        code, err = _post_json(base, "/api/v1/study/lhs-si-yield", {"n_samples": 10})
        assert code == 400 and err.get("ok") is False
    finally:
        srv.shutdown()

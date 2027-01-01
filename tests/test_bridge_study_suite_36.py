"""HTTP bridge integration tests for Wave 36 study endpoints."""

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
def _serve(server: BridgeServer) -> Iterator[tuple[BridgeServer, str]]:
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield server, f"http://{host}:{port}"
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
        with opener.open(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


@pytest.mark.integration
def test_wave36_bridge_study_endpoints_end_to_end() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st_b, b = _post_json(
            f"{base_url}/api/v1/study/bga-escape",
            {"rows": 16, "cols": 16, "pitch_mm": 0.80, "pad_mm": 0.40},
        )
        assert st_b == 200 and b["ok"] is True and b["total_balls"] == 256
        assert b["integrity_seal"]

        st_d, d = _post_json(
            f"{base_url}/api/v1/study/pdn-droop",
            {"v_nom_v": 1.2, "i_step_a": 6.0, "c_cer_f": 47.0e-6},
        )
        assert st_d == 200 and d["ok"] is True and d["max_kcl_residual_a"] < 1.0e-12
        assert d["integrity_seal"]

        st_r, r = _post_json(
            f"{base_url}/api/v1/study/reliability",
            {"tj_use_c": 75.0, "cap_temp_c": 65.0, "target_life_hours": 40000.0},
        )
        assert st_r == 200 and r["ok"] is True and r["limiting_mechanism"]
        assert r["integrity_seal"]

        # 400 validation guards
        st_e1, _ = _post_json(
            f"{base_url}/api/v1/study/bga-escape", {"pitch_mm": 0.4, "pad_mm": 0.5}
        )
        assert st_e1 == 400
        st_e2, _ = _post_json(f"{base_url}/api/v1/study/pdn-droop", {"v_nom_v": -1.0})
        assert st_e2 == 400

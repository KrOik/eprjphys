"""HTTP bridge integration tests for Wave 30 study endpoints."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from eprjphys.demo import demo_board_bytes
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


def _http(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60.0) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def _post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    st, raw = _http(
        url,
        method="POST",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return st, json.loads(raw.decode("utf-8"))


@pytest.mark.integration
def test_wave30_bridge_study_endpoints_end_to_end() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, raw = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=demo_board_bytes(),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "eprjphys_demo.epro2",
            },
        )
        assert st == 200
        info = json.loads(raw.decode("utf-8"))
        token = info["board_token"]

        st_rc, rc = _post_json(
            f"{base_url}/api/v1/study/board-thermal-rc",
            {
                "board_token": token,
                "refdes": "U1",
                "power_w": 0.5,
                "side_mm": 6.0,
                "duration_s": 2.0,
                "dt_s": 0.25,
                "n_stages": 3,
            },
        )
        assert st_rc == 200, rc
        assert rc["ok"] is True
        assert rc["fvm_energy_rel"] < 1.0e-3
        assert rc["integrity_seal"]

        st_tim, tim = _post_json(
            f"{base_url}/api/v1/study/tim-stack",
            {
                "power_w": 8.0,
                "layers": [
                    {"name": "die_attach", "thickness_mm": 0.05, "k_w_mk": 2.0, "area_mm2": 25.0},
                    {"name": "tim", "thickness_mm": 0.5, "k_w_mk": 3.0, "area_mm2": 100.0},
                ],
            },
        )
        assert st_tim == 200, tim
        assert tim["ok"] is True
        assert tim["airflow_sweep"]["sweep"]
        assert tim["integrity_seal"]

        st_esd, esd = _post_json(
            f"{base_url}/api/v1/study/esd-tvs-clamp",
            {"v_charge_kv": 8.0, "r_series_ohm": 22.0, "tvs_l_stub_nh": 0.5},
        )
        assert st_esd == 200, esd
        assert esd["ok"] is True
        assert esd["max_kcl_residual_a"] < 1.0e-9
        assert esd["integrity_seal"]

        # 400 validation guards
        st_b1, _ = _post_json(
            f"{base_url}/api/v1/study/board-thermal-rc", {"board_token": token}
        )
        assert st_b1 == 400
        st_b2, _ = _post_json(f"{base_url}/api/v1/study/tim-stack", {"layers": []})
        assert st_b2 == 400

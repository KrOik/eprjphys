"""HTTP bridge integration tests for Wave 20 study endpoints on the real demo board."""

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
        with opener.open(req, timeout=30.0) as resp:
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
def test_wave20_bridge_study_endpoints_end_to_end() -> None:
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
        assert st == 200, raw.decode("utf-8", errors="replace")
        token = json.loads(raw.decode("utf-8"))["board_token"]

        st_ml, ml = _post_json(
            f"{base_url}/api/v1/study/mlcc-derating",
            {"board_token": token, "rail_voltages_v": {"+5V": 5.0, "3V3": 3.3}, "temp_c": 75.0},
        )
        assert st_ml == 200, ml
        assert ml["ok"] is True
        assert ml["cap_count"] >= 1
        assert ml["integrity_seal"]

        st_cf, cf = _post_json(
            f"{base_url}/api/v1/study/copper-fusing",
            {
                "board_token": token,
                "net_fault_currents_a": {"+5V": 5.0, "3V3": 40.0},
                "fault_duration_s": 0.05,
            },
        )
        assert st_cf == 200, cf
        assert cf["ok"] is True
        assert cf["violation_count"] == 1
        assert cf["integrity_seal"]

        st_sm, sm = _post_json(
            f"{base_url}/api/v1/study/smps-stability",
            {
                "l_f_h": 4.7e-6,
                "c_f_f": 10.0e-6,
                "v_in_v": 12.0,
                "p_out_w": 36.0,
                "f_bw_hz": 100.0e3,
                "auto_design_damper": True,
            },
        )
        assert st_sm == 200, sm
        assert sm["ok"] is True
        assert sm["damper_design"]["passed"] is True
        assert sm["integrity_seal"]

        # 400 validation guards
        st_b1, _ = _post_json(
            f"{base_url}/api/v1/study/mlcc-derating",
            {"board_token": token, "rail_voltages_v": {}},
        )
        assert st_b1 == 400
        st_b2, _ = _post_json(f"{base_url}/api/v1/study/smps-stability", {"l_f_h": 1e-6})
        assert st_b2 == 400

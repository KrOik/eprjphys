"""HTTP bridge integration tests for Wave 18 study endpoints on the real demo board."""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import numpy as np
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
def test_wave18_bridge_study_endpoints_end_to_end() -> None:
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

        # 1. HV clearance & creepage audit
        st_hv, hv = _post_json(
            f"{base_url}/api/v1/study/hv-creepage",
            {
                "board_token": token,
                "net_voltages_v": {"+5V": 400.0, "GND": 0.0},
                "standard": "iec60664",
                "insulation": "reinforced",
            },
        )
        assert st_hv == 200, hv
        assert hv["ok"] is True
        assert hv["confidence_level"] == "screen_only"
        assert hv["violation_count"] >= 1
        assert hv["integrity_seal"]

        # 2. 3D PEEC hot-loop inductance
        st_pl, pl = _post_json(
            f"{base_url}/api/v1/study/peec-loop",
            {
                "board_token": token,
                "power_net": "+5V",
                "return_net": "GND",
                "di_dt_a_per_ns": 1.0,
                "c_oss_pf": 100.0,
                "v_bus_v": 5.0,
            },
        )
        assert st_pl == 200, pl
        assert pl["ok"] is True
        assert pl["is_spd"] is True
        assert pl["l_loop_nh"] > 0.0
        assert pl["overshoot_v"] > 0.0
        assert pl["integrity_seal"]

        # 3. Real-valued Relaxed Vector Fitting (standalone)
        f_hz = np.linspace(1.0e7, 2.0e9, 80)
        s = 1j * 2.0 * math.pi * f_hz
        y = 0.2 + 1.0e8 / (s + 3.0e8) + 2.0e8 / (s + 1.0e8 - 2.0j * math.pi * 8.0e8) + (
            2.0e8 / (s + 1.0e8 + 2.0j * math.pi * 8.0e8)
        )
        st_vf, vf = _post_json(
            f"{base_url}/api/v1/study/vector-fit",
            {
                "f_hz": f_hz.tolist(),
                "response_re": y.real.tolist(),
                "response_im": y.imag.tolist(),
                "n_poles": 4,
                "domain": "transfer",
                "extract_delay": False,
                "subckt_name": "TEST_VF",
            },
        )
        assert st_vf == 200, vf
        assert vf["ok"] is True
        assert vf["all_poles_stable"] is True
        assert vf["rel_rmse"] < 1.0e-5
        assert ".SUBCKT TEST_VF" in vf["spice"]
        assert vf["integrity_seal"]

        # Validation guards
        st_b1, _ = _post_json(
            f"{base_url}/api/v1/study/hv-creepage",
            {"board_token": token, "net_voltages_v": {"+5V": 5.0}},
        )
        assert st_b1 == 400
        st_b2, _ = _post_json(f"{base_url}/api/v1/study/peec-loop", {"board_token": token})
        assert st_b2 == 400
        st_b3, _ = _post_json(f"{base_url}/api/v1/study/vector-fit", {"f_hz": []})
        assert st_b3 == 400

"""HTTP bridge integration tests for Wave 27 study endpoints."""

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
def test_wave27_bridge_study_endpoints_end_to_end() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st_ac, ac = _post_json(
            f"{base_url}/api/v1/study/ac-harmonic-loss",
            {
                "waveform": "triangular",
                "i_dc_a": 2.0,
                "i_peak_a": 1.5,
                "f_sw_hz": 500.0e3,
                "thickness_um": 140.0,
                "foil_mode": "analytical_1d",
            },
        )
        assert st_ac == 200, ac
        assert ac["ok"] is True
        assert ac["f_eff"] > 1.0
        assert ac["integrity_seal"]

        st_pt, pt = _post_json(
            f"{base_url}/api/v1/study/panel-thermal",
            {"nx": 3, "ny": 3, "board_power_w": 2.5, "tab_conductance_w_k": 0.12},
        )
        assert st_pt == 200, pt
        assert pt["ok"] is True
        assert pt["converged"] is True
        assert pt["energy_rel"] < 1.0e-9
        assert pt["hottest_board_rc"] == [1, 1]
        assert pt["integrity_seal"]

        # 400 validation guards
        st_b1, _ = _post_json(
            f"{base_url}/api/v1/study/ac-harmonic-loss", {"waveform": "bogus"}
        )
        assert st_b1 == 400
        st_b2, _ = _post_json(f"{base_url}/api/v1/study/panel-thermal", {"nx": 0})
        assert st_b2 == 400

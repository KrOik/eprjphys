"""HTTP bridge integration tests for Wave 75 study endpoints.

Covers:
- POST /api/v1/study/planar-spiral (happy path + collapsed spiral 400)
- POST /api/v1/study/thermal-spreading (happy path + oversized source 400)
- POST /api/v1/study/decap-synth (happy path + invalid cap limit 400)
"""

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
def test_wave75_planar_spiral_thermal_spreading_decap_synth() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. Planar spiral inductor PEEC
        st_sp, sp = _post_json(
            f"{base_url}/api/v1/study/planar-spiral",
            {"n_turns": 4, "outer_diameter_mm": 12.0, "n_layers": 1, "freq_mhz": 13.56},
        )
        assert st_sp == 200 and sp["ok"] is True, sp
        assert sp["inductance_confidence"] == "verified"
        assert sp["l_dc_nh"] > 0.0
        st_sp_bad, _ = _post_json(
            f"{base_url}/api/v1/study/planar-spiral",
            {"n_turns": 20, "outer_diameter_mm": 10.0, "trace_width_mm": 0.4},
        )
        assert st_sp_bad == 400

        # 2. 3D analytical thermal spreading
        st_ts, ts = _post_json(
            f"{base_url}/api/v1/study/thermal-spreading",
            {"plate_x_mm": 40.0, "plate_y_mm": 40.0, "source_x_mm": 6.0, "source_y_mm": 6.0},
        )
        assert st_ts == 200 and ts["ok"] is True, ts
        assert ts["confidence_level"] == "verified"
        assert ts["r_spreading_avg_k_w"] > 0.0
        st_ts_bad, _ = _post_json(
            f"{base_url}/api/v1/study/thermal-spreading",
            {"plate_x_mm": 20.0, "source_x_mm": 30.0},
        )
        assert st_ts_bad == 400

        # 3. Decoupling capacitor bank synthesizer
        st_ds, ds = _post_json(
            f"{base_url}/api/v1/study/decap-synth",
            {"z_target_ohm": 0.05, "l_vrm_nh": 80.0, "max_total_caps": 40},
        )
        assert st_ds == 200 and ds["ok"] is True, ds
        assert ds["passive"] is True
        assert ds["compliant"] is True
        st_ds_bad, _ = _post_json(
            f"{base_url}/api/v1/study/decap-synth",
            {"max_total_caps": 0},
        )
        assert st_ds_bad == 400

"""HTTP bridge integration tests for Wave 80 study endpoints.

Covers:
- POST /api/v1/study/channel-eye (happy path + invalid CTLE gain 400)
- POST /api/v1/study/busbar-lorentz (happy path + overlapping bars 400)
- POST /api/v1/study/pcb-vibration (happy path + invalid Poisson ratio 400)
- POST /api/v1/study/heatsink-fin (coupled base spreading resistance)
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
def test_wave80_endpoints_and_heatsink_spreading() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. SerDes causal channel eye
        st_ce, ce = _post_json(
            f"{base_url}/api/v1/study/channel-eye",
            {"data_rate_gbps": 16.0, "length_mm": 200.0, "dfe_taps": 2},
        )
        assert st_ce == 200 and ce["ok"] is True, ce
        assert ce["v_eye_pda_v"] <= ce["v_eye_ber_v"] + 1e-12
        st_ce_bad, _ = _post_json(
            f"{base_url}/api/v1/study/channel-eye",
            {"ctle_dc_gain_db": 4.0},
        )
        assert st_ce_bad == 400

        # 2. Busbar short-circuit Lorentz force
        st_bl, bl = _post_json(
            f"{base_url}/api/v1/study/busbar-lorentz",
            {"i_rms_sym_a": 5000.0, "bar_thickness_mm": 3.0, "spacing_mm": 10.0},
        )
        assert st_bl == 200 and bl["ok"] is True, bl
        assert bl["lorentz_confidence"] == "verified"
        assert bl["f_peak_n"] > 0.0
        st_bl_bad, _ = _post_json(
            f"{base_url}/api/v1/study/busbar-lorentz",
            {"bar_thickness_mm": 10.0, "spacing_mm": 8.0},
        )
        assert st_bl_bad == 400

        # 3. PCB modal vibration & Steinberg
        st_pv, pv = _post_json(
            f"{base_url}/api/v1/study/pcb-vibration",
            {"length_x_mm": 100.0, "width_y_mm": 80.0, "boundary": "ssss"},
        )
        assert st_pv == 200 and pv["ok"] is True, pv
        assert pv["modal_confidence"] == "verified"
        assert pv["f_1_hz"] > 0.0
        st_pv_bad, _ = _post_json(
            f"{base_url}/api/v1/study/pcb-vibration",
            {"nu_xy": 0.6},
        )
        assert st_pv_bad == 400

        # 4. Coupled heatsink base spreading resistance
        st_hs, hs = _post_json(
            f"{base_url}/api/v1/study/heatsink-fin",
            {
                "base_length_mm": 50.0,
                "base_width_mm": 50.0,
                "source_x_mm": 10.0,
                "source_y_mm": 10.0,
                "optimize": False,
            },
        )
        assert st_hs == 200 and hs["ok"] is True, hs
        assert hs["optimal"]["r_spreading_avg_k_w"] > 0.0

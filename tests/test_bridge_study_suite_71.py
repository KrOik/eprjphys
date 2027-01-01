"""HTTP bridge integration tests for Wave 71 study endpoints & via-fill regression check.

Covers:
- POST /api/v1/study/heatsink-fin (optimize & invalid input)
- POST /api/v1/study/tdr-profile (impedance plateau + inductive peak + invalid input)
- POST /api/v1/study/inductor-loss (happy path + invalid duty cycle)
- POST /api/v1/study/via-fill (regression check after power_service edit)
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
def test_wave71_heatsink_tdr_inductor_and_via_fill() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. Heatsink fin optimizer
        st_hs, hs = _post_json(
            f"{base_url}/api/v1/study/heatsink-fin",
            {"base_length_mm": 50.0, "base_width_mm": 50.0, "power_w": 15.0, "optimize": True},
        )
        assert st_hs == 200 and hs["ok"] is True, hs
        assert hs["optimal_fin_count"] >= 3
        assert hs["optimal_r_sa_k_w"] > 0.0
        st_hs_bad, _ = _post_json(
            f"{base_url}/api/v1/study/heatsink-fin",
            {"fin_count": 40, "fin_thickness_mm": 2.0, "optimize": False},
        )
        assert st_hs_bad == 400

        # 2. TDR profile synthesizer
        st_tdr, tdr = _post_json(
            f"{base_url}/api/v1/study/tdr-profile",
            {
                "segments": [
                    {"kind": "tline", "z0_ohm": 50.0, "delay_ps": 150.0},
                    {"kind": "series_l", "value_nh": 1.0},
                    {"kind": "tline", "z0_ohm": 75.0, "delay_ps": 250.0},
                    {"kind": "tline", "z0_ohm": 50.0, "delay_ps": 150.0},
                ],
                "z_ref_ohm": 50.0,
                "rise_time_ps": 35.0,
            },
        )
        assert st_tdr == 200 and tdr["ok"] is True, tdr
        assert tdr["passive"] is True
        assert tdr["z_max_ohm"] > 70.0
        st_tdr_bad, _ = _post_json(
            f"{base_url}/api/v1/study/tdr-profile",
            {"segments": [{"kind": "invalid_kind"}]},
        )
        assert st_tdr_bad == 400

        # 3. Power inductor loss & saturation
        st_ind, ind = _post_json(
            f"{base_url}/api/v1/study/inductor-loss",
            {
                "inductance_uh": 4.7,
                "dcr_25c_mohm": 25.0,
                "i_dc_a": 5.0,
                "delta_i_a": 1.5,
                "f_sw_khz": 500.0,
                "i_sat_a": 10.0,
                "core_material": "ferrite_power",
            },
        )
        assert st_ind == 200 and ind["ok"] is True, ind
        assert ind["total_loss_w"] > 0.0
        assert ind["l_eff_uh"] < 4.7
        st_ind_bad, _ = _post_json(
            f"{base_url}/api/v1/study/inductor-loss",
            {"duty_cycle": 0.99},
        )
        assert st_ind_bad == 400

        # 4. Regression check for via-fill after power_service restoration
        st_vf, vf = _post_json(
            f"{base_url}/api/v1/study/via-fill",
            {"drill_mm": 0.30, "plating_mm": 0.025, "current_a": 3.0, "refinement": 1},
        )
        assert st_vf == 200 and vf["ok"] is True, vf
        assert vf["recommended_fill"] == "solid_cu_vippo"

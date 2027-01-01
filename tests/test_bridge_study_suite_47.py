"""HTTP bridge integration tests for Wave 47 study endpoints.

Covers:
- POST /api/v1/study/thermal-homogenization (synthetic stack + real demo board_token)
- POST /api/v1/study/mtl-crosstalk (coupled microstrip bus sweep + passivity/reciprocity)
- POST /api/v1/study/surge-copper (IEC 61000-4-5 surge clamp + copper pulse coupling)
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
def test_wave47_thermal_homogenization_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_syn, res_syn = _post_json(
            f"{base_url}/api/v1/study/thermal-homogenization",
            {"via_count": 12, "roi_area_mm2": 50.0},
        )
        assert st_syn == 200 and res_syn["ok"] is True, res_syn
        assert res_syn["k_xy_eff_w_mk"] > res_syn["k_z_eff_w_mk"] > 0.0
        assert res_syn["k_z_via_boost_w_mk"] > 0.0

        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/thermal-homogenization",
            {"via_count": -1},
        )
        assert st_bad == 400

        st_insp, insp = _post_json(f"{base_url}/api/v1/inspect", {"sample": "builtin"})
        assert st_insp == 200 and insp["ok"] is True
        st_brd, res_brd = _post_json(
            f"{base_url}/api/v1/study/thermal-homogenization",
            {"board_token": insp["board_token"]},
        )
        assert st_brd == 200 and res_brd["ok"] is True, res_brd
        assert res_brd["total_thickness_mm"] > 0.0


@pytest.mark.integration
def test_wave47_mtl_crosstalk_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/mtl-crosstalk",
            {
                "f_start_ghz": 0.2,
                "f_stop_ghz": 4.0,
                "n_points": 12,
                "n_lines": 4,
                "length_m": 0.05,
                "spacing_mm": 0.20,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["passive"] is True and res["reciprocal"] is True
        assert res["confidence_level"] == "screen_only"
        assert len(res["next_db"]) == 12

        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/mtl-crosstalk",
            {"f_start_ghz": 5.0, "f_stop_ghz": 1.0},
        )
        assert st_bad == 400


@pytest.mark.integration
def test_wave47_surge_copper_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/surge-copper",
            {
                "v_surge_v": 1500.0,
                "r_gen_ohm": 2.0,
                "waveform": "1_2_50us",
                "trace_width_mm": 0.50,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["confidence_level"] == "screen_only"
        assert res["provenance"]["conservation"]["passed"] is True
        assert res["circuit_energy_rel"] < 1e-7
        assert len(res["copper_pulse_piecewise_segments"]) >= 1

        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/surge-copper",
            {"waveform": "invalid_wave"},
        )
        assert st_bad == 400

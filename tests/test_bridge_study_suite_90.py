"""HTTP bridge integration tests for Wave 90 study endpoints.

Covers:
- POST /api/v1/study/trace-fuse-1d (happy path + invalid neck width 400)
- POST /api/v1/study/mixed-mode-sparam (happy path + negative skew 400)
- POST /api/v1/study/planar-transformer (happy path + invalid sequence 400)
- POST /api/v1/study/mosfet-soa (happy path + t_case >= t_j_max 400)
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
def test_wave90_endpoints_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. 1D nonlinear transient trace fuse PDE
        st_tf, tf = _post_json(
            f"{base_url}/api/v1/study/trace-fuse-1d",
            {"width_mm": 0.6, "neck_width_mm": 0.15, "current_a": 18.0, "dt_ms": 0.1},
        )
        assert st_tf == 200 and tf["ok"] is True, tf
        assert tf["energy_balance_rel"] < 1e-8
        assert tf["melted"] is True
        st_tf_bad, _ = _post_json(
            f"{base_url}/api/v1/study/trace-fuse-1d",
            {"width_mm": 0.5, "neck_width_mm": 1.0},
        )
        assert st_tf_bad == 400

        # 2. Mixed-mode 4-port differential S-parameters
        st_mm, mm = _post_json(
            f"{base_url}/api/v1/study/mixed-mode-sparam",
            {"length_mm": 100.0, "skew_ps": 5.0, "n_freqs": 30},
        )
        assert st_mm == 200 and mm["ok"] is True, mm
        assert mm["transform_confidence"] == "verified"
        assert mm["passive"] is True
        st_mm_bad, _ = _post_json(
            f"{base_url}/api/v1/study/mixed-mode-sparam", {"skew_ps": -2.0}
        )
        assert st_mm_bad == 400

        # 3. Planar PCB transformer Dowell AC loss & leakage
        st_px, px = _post_json(
            f"{base_url}/api/v1/study/planar-transformer",
            {"layer_sequence": ["P", "S", "P", "S"], "freq_khz": 250.0},
        )
        assert st_px == 200 and px["ok"] is True, px
        assert px["dowell_confidence"] == "verified"
        assert px["mmf_residual"] < 1e-9
        st_px_bad, _ = _post_json(
            f"{base_url}/api/v1/study/planar-transformer",
            {"layer_sequence": ["P", "P"]},
        )
        assert st_px_bad == 400

        # 4. Power MOSFET transient SOA & Spirito
        st_ms, ms = _post_json(
            f"{base_url}/api/v1/study/mosfet-soa",
            {"v_ds_v": 48.0, "i_d_a": 5.0, "pulse_width_ms": 10.0},
        )
        assert st_ms == 200 and ms["ok"] is True, ms
        assert ms["thermal_confidence"] == "verified"
        assert ms["i_soa_limit_a"] > 0.0
        st_ms_bad, _ = _post_json(
            f"{base_url}/api/v1/study/mosfet-soa", {"t_case_c": 160.0, "t_j_max_c": 150.0}
        )
        assert st_ms_bad == 400

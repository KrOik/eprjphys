"""HTTP bridge integration tests for Wave 24 study endpoints."""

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
def test_wave24_bridge_study_endpoints_end_to_end() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st_sw, sw = _post_json(
            f"{base_url}/api/v1/study/switching-loss",
            {
                "v_in_v": 12.0,
                "v_out_v": 3.3,
                "i_out_a": 4.0,
                "f_sw_hz": 500.0e3,
                "inductance_h": 4.7e-6,
            },
        )
        assert st_sw == 200, sw
        assert sw["ok"] is True
        assert sw["converged"] is True
        assert sw["frequency_sweep"]["optimal"] is not None
        assert sw["integrity_seal"]

        st_dv, dv = _post_json(
            f"{base_url}/api/v1/study/diff-via-pair",
            {
                "pitch_mm": 0.80,
                "drill_mm": 0.25,
                "pad_mm": 0.45,
                "antipad_mm": 0.90,
                "stub_length_mm": 0.40,
                "n_gnd_stitch_vias": 2,
            },
        )
        assert st_dv == 200, dv
        assert dv["ok"] is True
        assert dv["passivity_ok"] is True
        assert dv["lumped"]["l_matrix_spd"] is True
        assert dv["antipad_optimization"]["recommended"] is not None
        assert dv["integrity_seal"]

        # 400 validation guards
        st_b1, _ = _post_json(f"{base_url}/api/v1/study/switching-loss", {"v_in_v": 12.0})
        assert st_b1 == 400
        st_b2, _ = _post_json(
            f"{base_url}/api/v1/study/diff-via-pair", {"pad_mm": 0.6, "antipad_mm": 0.4}
        )
        assert st_b2 == 400

"""HTTP bridge integration tests for Wave 22 study endpoints on the real demo board."""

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
def test_wave22_bridge_study_endpoints_end_to_end() -> None:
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

        st_sd, sd = _post_json(
            f"{base_url}/api/v1/study/stencil-dfm",
            {"board_token": token, "stencil_thickness_mm": 0.12},
        )
        assert st_sd == 200, sd
        assert sd["ok"] is True
        assert sd["smd_pad_count"] > 0
        assert sd["integrity_seal"]

        st_iy, iy = _post_json(
            f"{base_url}/api/v1/study/impedance-yield",
            {
                "topology": "diff_microstrip",
                "target_ohm": 90.0,
                "tolerance_pct": 10.0,
                "w_mm": 0.15,
                "s_mm": 0.15,
                "h_mm": 0.10,
                "er": 4.2,
                "n_samples": 600,
                "seed": 42,
            },
        )
        assert st_iy == 200, iy
        assert iy["ok"] is True
        assert iy["n_samples"] == 600
        assert iy["r2_fit"] > 0.90
        assert iy["integrity_seal"]

        # 400 validation guards
        st_b1, _ = _post_json(
            f"{base_url}/api/v1/study/stencil-dfm",
            {"board_token": token, "stencil_thickness_mm": -0.1},
        )
        assert st_b1 == 400
        st_b2, _ = _post_json(
            f"{base_url}/api/v1/study/impedance-yield",
            {"topology": "microstrip"},
        )
        assert st_b2 == 400

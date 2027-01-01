"""HTTP bridge integration tests for Wave 62 study endpoints (42 total study routes)."""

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
def test_wave62_esd_models_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/esd-models", {"hbm_v": -100.0})
        assert st_bad == 400
        st_ok, res = _post_json(f"{base_url}/api/v1/study/esd-models", {"hbm_v": 2000.0})
        assert st_ok == 200 and res["ok"] is True, res
        assert res["provenance"]["conservation"]["passed"] is True
        assert set(res["models"].keys()) == {"hbm", "cdm", "mm"}


@pytest.mark.integration
def test_wave62_thermal_relief_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/thermal-relief", {"current_a": -1.0})
        assert st_bad == 400
        st_ok, res = _post_json(f"{base_url}/api/v1/study/thermal-relief", {"current_a": 2.0})
        assert st_ok == 200 and res["ok"] is True, res
        assert len(res["options"]) == 4


@pytest.mark.integration
def test_wave62_fiber_weave_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/fiber-weave", {"glass_style": "unknown"}
        )
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/fiber-weave",
            {"glass_style": "1080", "length_mm": 150.0, "routing_angle_deg": 10.0},
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["effective_skew_ps"] < res["worst_case_skew_ps"]

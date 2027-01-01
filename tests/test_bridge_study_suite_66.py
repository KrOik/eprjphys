"""HTTP bridge integration tests for Wave 66 study endpoints (45 total study routes)."""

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
def test_wave66_channel_loss_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/channel-loss", {"laminate_tier": "invalid"}
        )
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/channel-loss", {"length_mm": 150.0, "f_nyq_ghz": 5.0}
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert len(res["tier_comparisons"]) == 4


@pytest.mark.integration
def test_wave66_via_fill_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/via-fill", {"drill_mm": -1.0})
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/via-fill", {"current_a": 3.0, "refinement": 1}
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["confidence_level"] == "verified"
        assert res["recommended_fill"] == "solid_cu_vippo"


@pytest.mark.integration
def test_wave66_emi_filter_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/emi-filter", {"l_cm_mh": -1.0})
        assert st_bad == 400
        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/emi-filter", {"l_cm_mh": 2.0, "c_y_nf": 2.2}
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["passive"] is True and res["reciprocal"] is True
        assert res["il_cm_1mhz_db"] > 0.0

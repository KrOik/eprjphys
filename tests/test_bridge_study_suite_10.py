"""HTTP bridge integration tests for Wave 10 study endpoints on the real demo board."""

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
def test_wave10_bridge_study_endpoints_end_to_end() -> None:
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

        # 1. Thermo-mechanical screening
        st_tm, tm = _post_json(
            f"{base_url}/api/v1/study/thermal-stress",
            {"board_token": token, "delta_t_k": 75.0},
        )
        assert st_tm == 200, tm
        assert tm["ok"] is True
        assert tm["confidence_level"] == "screen_only"
        assert tm["warpage"]["model_basis"] == "analytical"
        assert tm["warpage"]["equilibrium_rel_residual"] < 1.0e-9
        assert tm["integrity_seal"]

        # 2. Board copper neck electro-thermal repair study
        st_nk, nk = _post_json(
            f"{base_url}/api/v1/study/copper-neck",
            {"board_token": token, "net": "+5V", "current_a": 1.2, "max_temp_c": 125.0},
        )
        assert st_nk == 200, nk
        assert nk["ok"] is True
        assert nk["net"] == "+5V"
        assert len(nk["sweep"]) >= 2
        assert nk["integrity_seal"]

        # 3. Differential-pair mixed-mode conversion
        st_dm, dm = _post_json(
            f"{base_url}/api/v1/study/diff-mode",
            {
                "board_token": token,
                "pos_net": "USB_D+_PA12",
                "neg_net": "USB_D-_PA11",
                "f_min_hz": 1.0e8,
                "f_max_hz": 5.0e9,
                "n_points": 24,
            },
        )
        assert st_dm == 200, dm
        assert dm["ok"] is True
        assert dm["integrity_seal"]

        # 4a. Signoff dossier (auto-board mode -> includes screen_only -> never signoff_ready)
        st_sd, sd = _post_json(
            f"{base_url}/api/v1/study/signoff-dossier",
            {
                "board_token": token,
                "net": "+5V",
                "pos_net": "USB_D+_PA12",
                "neg_net": "USB_D-_PA11",
            },
        )
        assert st_sd == 200, sd
        assert sd["ok"] is True
        assert sd["dossier"]["overall_status"] in ("screening_only", "blocked")
        assert sd["dossier"]["signoff_eligible"] is False
        assert sd["dossier"]["integrity_seal"]
        assert "Multi-Physics Signoff Dossier" in sd["markdown"]

        # 4b. Signoff dossier (explicit verified passing study -> signoff_ready)
        st_ok, sd_ok = _post_json(
            f"{base_url}/api/v1/study/signoff-dossier",
            {
                "board_name": "verified_demo",
                "studies": {
                    "warpage": {
                        "model_basis": "analytical",
                        "confidence_level": "verified",
                        "passed": True,
                        "max_bow_pct": 0.05,
                    }
                },
            },
        )
        assert st_ok == 200, sd_ok
        assert sd_ok["dossier"]["overall_status"] == "signoff_ready"
        assert sd_ok["dossier"]["signoff_eligible"] is True

        # Validation guard: missing pos_net/neg_net returns 400
        st_bad, bad = _post_json(
            f"{base_url}/api/v1/study/diff-mode", {"board_token": token}
        )
        assert st_bad == 400, bad

"""HTTP bridge integration tests for Wave 15 study endpoints on the real demo board."""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import numpy as np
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
def test_wave15_bridge_study_endpoints_end_to_end() -> None:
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

        # 1. PDN cavity EM resonance screening
        st_cv, cv = _post_json(
            f"{base_url}/api/v1/study/pdn-cavity",
            {"board_token": token, "n_points": 48},
        )
        assert st_cv == 200, cv
        assert cv["ok"] is True
        assert cv["passivity_ok"] is True
        assert cv["first_resonance_hz"] > 1.0e8
        assert cv["integrity_seal"]

        # 2. Compact thermal RC extraction + SPICE Cauer export (standalone)
        t_arr = np.geomspace(1.0e-3, 10.0, 60)
        z_arr = 2.0 * (1.0 - np.exp(-t_arr / 0.05)) + 5.0 * (1.0 - np.exp(-t_arr / 1.5))
        st_rc, rc = _post_json(
            f"{base_url}/api/v1/study/thermal-compact-rc",
            {
                "times_s": t_arr.tolist(),
                "z_th_k_w": z_arr.tolist(),
                "n_stages": 3,
                "subckt_name": "DEMO_PKG",
            },
        )
        assert st_rc == 200, rc
        assert rc["ok"] is True
        assert rc["rel_rmse"] < 0.01
        assert ".SUBCKT DEMO_PKG_CAUER" in rc["spice_cauer"]
        assert rc["integrity_seal"]

        # 3. Radiated EMI dipole/loop screening on real differential pair
        st_em, em = _post_json(
            f"{base_url}/api/v1/study/emi-radiated",
            {
                "board_token": token,
                "pos_net": "USB_D+_PA12",
                "neg_net": "USB_D-_PA11",
                "n_points": 32,
            },
        )
        assert st_em == 200, em
        assert em["ok"] is True
        assert em["confidence_level"] == "screen_only"
        assert math.isfinite(em["worst_margin_db"])
        assert em["integrity_seal"]

        # 4. SerDes equalization thermal corners (standalone)
        st_eq, eq = _post_json(
            f"{base_url}/api/v1/study/si-equalization",
            {"length_mm": 120.0, "bit_rate_hz": 16.0e9, "temps_c": [25.0, 85.0, 105.0]},
        )
        assert st_eq == 200, eq
        assert eq["ok"] is True
        assert eq["fixed_eq_margin_erosion_v"] > 0.0
        assert eq["integrity_seal"]

        # 5. Enhanced signoff dossier includes cavity + EMI and enforces screening_only
        st_sd, sd = _post_json(
            f"{base_url}/api/v1/study/signoff-dossier",
            {
                "board_token": token,
                "net": "+5V",
                "pos_net": "USB_D+_PA12",
                "neg_net": "USB_D-_PA11",
                "include_cavity": True,
                "include_emi": True,
            },
        )
        assert st_sd == 200, sd
        study_names = {row["study"] for row in sd["dossier"]["studies"]}
        assert {"thermal_stress", "copper_neck", "diff_mode", "pdn_cavity", "emi_radiated"} <= (
            study_names
        )
        assert sd["dossier"]["signoff_eligible"] is False

        # 400 validation guards
        st_b1, _ = _post_json(f"{base_url}/api/v1/study/thermal-compact-rc", {"times_s": []})
        assert st_b1 == 400
        st_b2, _ = _post_json(f"{base_url}/api/v1/study/emi-radiated", {"board_token": token})
        assert st_b2 == 400

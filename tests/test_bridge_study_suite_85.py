"""HTTP bridge integration tests for Wave 85 study endpoints.

Covers:
- POST /api/v1/study/efield-2d (happy path + invalid voltage 400)
- POST /api/v1/study/dcdc-bode (happy path + invalid v_out >= v_in 400)
- POST /api/v1/study/enclosure-thermal (happy path + invalid emissivity 400)
- POST /api/v1/study/rf-match (happy path + invalid load R 400)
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
def test_wave85_endpoints_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. 2D FVM electrostatics & breakdown
        st_ef, ef = _post_json(
            f"{base_url}/api/v1/study/efield-2d",
            {"voltage_v": 500.0, "gap_mm": 0.5, "soldermask_thickness_mm": 0.025},
        )
        assert st_ef == 200 and ef["ok"] is True, ef
        assert ef["pde_confidence"] == "verified"
        assert ef["charge_balance_rel"] < 1e-9
        st_ef_bad, _ = _post_json(f"{base_url}/api/v1/study/efield-2d", {"voltage_v": -10.0})
        assert st_ef_bad == 400

        # 2. DC-DC closed-loop Bode stability
        st_db, db = _post_json(
            f"{base_url}/api/v1/study/dcdc-bode",
            {"v_in_v": 12.0, "v_out_v": 3.3, "control_mode": "voltage_mode"},
        )
        assert st_db == 200 and db["ok"] is True, db
        assert db["stable"] is True
        st_db_bad, _ = _post_json(
            f"{base_url}/api/v1/study/dcdc-bode", {"v_in_v": 5.0, "v_out_v": 6.0}
        )
        assert st_db_bad == 400

        # 3. Nonlinear enclosure thermal network
        st_et, et = _post_json(
            f"{base_url}/api/v1/study/enclosure-thermal",
            {"power_w": 15.0, "wall_material": "aluminum", "vent_airflow_cfm": 2.0},
        )
        assert st_et == 200 and et["ok"] is True, et
        assert et["global_energy_rel"] < 1e-10
        st_et_bad, _ = _post_json(
            f"{base_url}/api/v1/study/enclosure-thermal", {"eps_pcb": 2.0}
        )
        assert st_et_bad == 400

        # 4. Complex-load RF matching network
        st_rf, rf = _post_json(
            f"{base_url}/api/v1/study/rf-match",
            {"r_load_ohm": 20.0, "x_load_ohm": -15.0, "freq_mhz": 2440.0, "q_inductor": 45.0},
        )
        assert st_rf == 200 and rf["ok"] is True, rf
        assert rf["all_passive"] is True
        assert len(rf["solutions"]) >= 2
        st_rf_bad, _ = _post_json(f"{base_url}/api/v1/study/rf-match", {"r_load_ohm": 0.0})
        assert st_rf_bad == 400

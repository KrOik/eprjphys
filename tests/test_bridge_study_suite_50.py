"""HTTP bridge integration tests for Wave 50 study endpoint (/api/v1/study/ibis-ssn)."""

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

_SSN_IBS = """
[IBIS Ver] 7.2
[File Name] w50_ssn.ibs
[Component] BUS_DRV
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     D0          IO_DRV     NA    NA    NA

[Model] IO_DRV
Model_type Output
C_comp  1.0pF  0.8pF  1.2pF
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
-1.0  0.05   0.04   0.06
 0.0  0.0    0.0    0.0
 3.3 -0.165 -0.14  -0.19
 4.3 -0.215 -0.18  -0.25
[Pulldown]
-1.0 -0.05  -0.04  -0.06
 0.0  0.0    0.0    0.0
 3.3  0.165  0.14   0.19
 4.3  0.215  0.18   0.25
[Ramp]
dV/dt_r 1.98/0.25n  1.8/0.35n  2.16/0.2n
dV/dt_f 1.98/0.25n  1.8/0.35n  2.16/0.2n
R_load  50ohm
"""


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
def test_wave50_ibis_ssn_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(f"{base_url}/api/v1/study/ibis-ssn", {"n_aggressors": 4})
        assert st_bad == 400

        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/ibis-ssn",
            {"ibis_text": _SSN_IBS, "n_aggressors": 4, "l_gnd_nh": 2.0, "r_gnd_ohm": 0.05},
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["confidence_level"] == "screen_only"
        assert res["max_kcl_residual_a"] < 1e-9
        assert res["max_gnd_bounce_v"] > 0.0
        assert res["quiet_victim_peak_glitch_v"] > 0.0

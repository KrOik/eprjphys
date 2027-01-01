"""HTTP bridge integration tests for Wave 43 study endpoints.

Covers:
- POST /api/v1/study/ibis-multidrop (tbranch & flyby + validation error)
- POST /api/v1/study/via-reliability (3D electro-thermal + Z-CTE fatigue coupling)
- POST /api/v1/study/step-compact-rc (STEP-contact 3D transient -> Foster/Cauer SPICE RC)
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

_CMOS_IBS = """
[IBIS Ver] 7.2
[File Name] w43_cmos.ibs
[Component] DRV
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     SIG         CMOS_50    NA    NA    NA

[Model] CMOS_50
Model_type Output
C_comp  0.0pF  0.0pF  0.0pF
[Voltage Range] 3.0V 2.7V 3.3V
[Pullup]
-1.0  0.0666666667  0.06  0.08
 0.0  0.0           0.0   0.0
 3.0 -0.2          -0.18 -0.24
 4.0 -0.2666666667 -0.24 -0.32
[Pulldown]
-1.0 -0.0666666667 -0.06 -0.08
 0.0  0.0           0.0   0.0
 3.0  0.2           0.18  0.24
 4.0  0.2666666667  0.24  0.32
[Ramp]
dV/dt_r 1.8/0.15n  1.5/0.2n  2.0/0.1n
dV/dt_f 1.8/0.15n  1.5/0.2n  2.0/0.1n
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
def test_wave43_ibis_multidrop_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # Missing ibis_text -> 400
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/ibis-multidrop",
            {"topology": "tbranch", "branches": [{"name": "b1"}]},
        )
        assert st_bad == 400

        # T-branch happy path
        st_tb, res_tb = _post_json(
            f"{base_url}/api/v1/study/ibis-multidrop",
            {
                "ibis_text": _CMOS_IBS,
                "topology": "tbranch",
                "trunk": {"name": "trk", "z0_ohm": 50.0, "delay_s": 0.2e-9},
                "branches": [
                    {"name": "b1", "z0_ohm": 50.0, "delay_s": 0.15e-9, "r_term_ohm": 100.0},
                    {"name": "b2", "z0_ohm": 50.0, "delay_s": 0.20e-9, "r_term_ohm": 100.0},
                ],
                "edge": "rising",
            },
        )
        assert st_tb == 200 and res_tb["ok"] is True, res_tb
        assert res_tb["topology"] == "t_branch"
        assert res_tb["provenance"]["model_basis"] == "numerical"
        assert len(res_tb["branches"]) == 2

        # Fly-by happy path
        st_fb, res_fb = _post_json(
            f"{base_url}/api/v1/study/ibis-multidrop",
            {
                "ibis_text": _CMOS_IBS,
                "topology": "flyby",
                "segments": [
                    {"name": "s1", "z0_ohm": 50.0, "delay_s": 0.15e-9},
                    {"name": "s2", "z0_ohm": 50.0, "delay_s": 0.15e-9},
                ],
                "drops": [
                    {"name": "RX1", "r_term_ohm": 1.0e6, "c_load_pf": 1.5},
                    {"name": "RX2", "r_term_ohm": 50.0, "c_load_pf": 1.5},
                ],
            },
        )
        assert st_fb == 200 and res_fb["ok"] is True, res_fb
        assert res_fb["topology"] == "fly_by"
        assert len(res_fb["drops"]) == 2


@pytest.mark.integration
def test_wave43_via_reliability_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/via-reliability",
            {"layer_thicknesses_mm": [0.035, 0.035], "dielectric_gaps_mm": [0.5, 0.5]},
        )
        assert st_bad == 400

        st_lo, res_lo = _post_json(
            f"{base_url}/api/v1/study/via-reliability",
            {"current_a": 1.5, "refinement": 1, "target_cycles": 1000},
        )
        st_hi, res_hi = _post_json(
            f"{base_url}/api/v1/study/via-reliability",
            {"current_a": 4.0, "refinement": 1, "target_cycles": 1000},
        )
        assert st_lo == 200 and res_lo["ok"] is True, res_lo
        assert st_hi == 200 and res_hi["ok"] is True, res_hi
        assert res_lo["confidence_level"] == "screen_only"
        assert res_lo["electrothermal_confidence"] == "verified"
        assert res_hi["hot_resistance_ohm"] > res_lo["hot_resistance_ohm"]
        assert res_hi["n50_cycles"] < res_lo["n50_cycles"]


@pytest.mark.integration
def test_wave43_step_compact_rc_endpoint() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        st_insp, insp = _post_json(f"{base_url}/api/v1/inspect", {"sample": "builtin"})
        assert st_insp == 200 and insp["ok"] is True, insp
        token = insp["board_token"]

        pre_faces = [
            {"solid_id": 1, "z_mm": 0.0, "box_mm": [-1.15, -0.35, -0.55, 0.35]},
            {"solid_id": 2, "z_mm": 0.0, "box_mm": [0.45, -0.35, 1.05, 0.35]},
        ]
        st_bad, _ = _post_json(
            f"{base_url}/api/v1/study/step-compact-rc",
            {"board_token": token, "pre_extracted_faces": pre_faces},
        )
        assert st_bad == 400

        st_sug, sug = _post_json(
            f"{base_url}/api/v1/study/step-compact-rc",
            {"board_token": token, "refdes": "LED1", "pre_extracted_faces": pre_faces},
        )
        assert st_sug == 200 and sug["mode"] == "alignment_suggestion", sug
        pairs = sug["suggestion"]["draft_selection"]["solid_pins"]

        st_ok, res = _post_json(
            f"{base_url}/api/v1/study/step-compact-rc",
            {
                "board_token": token,
                "refdes": "LED1",
                "pre_extracted_faces": pre_faces,
                "solid_pins": [[p["solid_id"], p["pin"]] for p in pairs],
                "power_step_w": 0.12,
                "package_capacitance_j_per_k": 0.05,
                "side_mm": 8.0,
                "duration_s": 2.0,
                "dt_s": 0.25,
                "n_stages": 3,
                "subckt_name": "LED1_W43",
                "assume_nominal_materials": True,
            },
        )
        assert st_ok == 200 and res["ok"] is True, res
        assert res["mode"] == "step_compact_rc"
        crc = res["compact_rc"]
        assert crc["transient_conservation_passed"] is True
        assert crc["foster_cauer_check"]["max_freq_rel_err"] < 1e-9
        assert ".SUBCKT LED1_W43_CAUER" in crc["spice_cauer"]

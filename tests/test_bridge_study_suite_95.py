"""HTTP bridge integration tests for Wave 95 study endpoints.

Covers:
- POST /api/v1/study/magnetic-shield (happy path + empty layers 400)
- POST /api/v1/study/solder-fatigue (happy path + invalid temp range 400)
- POST /api/v1/study/board-audit (builtin demo fallback & verified superposition)
- POST /api/v1/study/touchstone-validate (MTL .s4p roundtrip & validation)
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
def test_wave95_endpoints_and_validation() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    with _serve(server) as base_url:
        # 1. Multilayer EM shielding effectiveness
        st_sh, sh = _post_json(
            f"{base_url}/api/v1/study/magnetic-shield",
            {"layers": [{"material": "mu_metal", "thickness_mm": 0.2}]},
        )
        assert st_sh == 200 and sh["ok"] is True, sh
        assert sh["confidence_level"] == "verified"
        assert sh["max_schelkunoff_err_db"] < 1e-10
        st_sh_bad, _ = _post_json(
            f"{base_url}/api/v1/study/magnetic-shield", {"layers": [{"material": "unknown"}]}
        )
        assert st_sh_bad == 400

        # 2. Solder-joint shear fatigue
        st_sf, sf = _post_json(
            f"{base_url}/api/v1/study/solder-fatigue",
            {"pkg_length_mm": 15.0, "pkg_width_mm": 15.0, "solder_alloy": "sac305"},
        )
        assert st_sf == 200 and sf["ok"] is True, sf
        assert sf["acceleration_factor"] > 1.0
        st_sf_bad, _ = _post_json(
            f"{base_url}/api/v1/study/solder-fatigue", {"t_min_c": 100.0, "t_max_c": 50.0}
        )
        assert st_sf_bad == 400

        # 3. Real-board multi-physics audit (builtin demo board fallback)
        st_ba, ba = _post_json(f"{base_url}/api/v1/study/board-audit", {"ambient_c": 25.0})
        assert st_ba == 200 and ba["ok"] is True, ba
        assert ba["thermal_coupling"]["max_superposition_err_k"] < 1e-10
        assert len(ba["findings"]) == 4

        # 4. Touchstone exporter & passivity/reciprocity/causality validator
        st_tv, tv = _post_json(
            f"{base_url}/api/v1/study/touchstone-validate",
            {"n_lines": 2, "fmt": "RI", "n_freqs": 24},
        )
        assert st_tv == 200 and tv["ok"] is True, tv
        assert tv["extension"] == ".s4p"
        assert tv["passive"] is True and tv["reciprocal"] is True and tv["causal_ok"] is True
        assert tv["roundtrip_max_err"] < 1e-9
        st_tv_bad, _ = _post_json(
            f"{base_url}/api/v1/study/touchstone-validate", {"n_lines": 5}
        )
        assert st_tv_bad == 400

from __future__ import annotations

import base64

import pytest

from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.gnd_return import parse_gnd_scan_config
from test_bridge_v03 import _post_json, _serve


@pytest.mark.parametrize(
    ("configuration", "message"),
    [
        ({"f_max_hz": 1.2e9}, "f_max_hz.*1 GHz"),
        ({"f_max_mhz": 1200}, "f_max_hz.*1 GHz"),
        ({"dx_mm": 8}, "dx_mm.*5 mm"),
        ({"dx_mm": 0.09}, "dx_mm.*0.1 mm"),
        ({"f_min_hz": 0}, "f_min_hz.*1e-12 Hz"),
        ({"f_max_hz": float("nan")}, "f_max_hz.*1 GHz"),
        ({"f_min_hz": 10000, "f_max_hz": 10000}, "greater than f_min_hz"),
    ],
)
def test_ground_return_rejects_out_of_range_workbench_inputs(configuration, message):
    with pytest.raises(ValueError, match=message):
        parse_gnd_scan_config(configuration, strict_bounds=True)


@pytest.mark.parametrize("pitch_mm", [0.1, 0.125, 5])
def test_ground_return_preserves_valid_user_pitch_and_exact_endpoints(pitch_mm):
    config = parse_gnd_scan_config(
        {"f_min_khz": 0.5, "f_max_mhz": 1000, "dx_mm": pitch_mm}, strict_bounds=True,
    )
    assert config.dx_mm == pitch_mm
    assert config.f_min_hz == 500
    assert config.f_max_hz == 1e9


def test_ground_return_http_rejection_explains_the_scan_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    bridge = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(bridge) as (_, url):
        status, inspected = _post_json(
            url + "/api/v1/inspect",
            {
                "filename": "board.epro2",
                "content_base64": base64.b64encode(demo_board_bytes()).decode(),
            },
        )
        assert status == 200, inspected
        for route, progressive in [
            ("gnd-return/scan", False),
            ("gnd-return/scan", True),
            ("study/return/preview", False),
        ]:
            for field, value in [("f_max_hz", 1.2e9), ("dx_mm", 8)]:
                body = {
                    "board_token": inspected["board_token"],
                    "progressive": progressive,
                    field: value,
                }
                status, result = _post_json(f"{url}/api/v1/{route}", body)
                assert status == 400, result
                assert result["error_code"] == "INVALID_GND_SCAN_PARAM"
                assert field in result["technical_detail"]
                assert "1 GHz" in " ".join(result["hints"])
                assert "0.1–5 mm" in " ".join(result["hints"])

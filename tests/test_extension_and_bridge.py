"""Unit and live-loopback tests for the local HTTP bridge and JLC EDA Pro .eext extension."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eprjphys.cli.main import build_parser
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.server.http_bridge import (
    BoardCache,
    CachedBoardEntry,
    create_bridge_server,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_EPRO2 = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
BUILD_EEXT_SCRIPT = REPO_ROOT / "jlc-extension" / "build_eext.py"


@contextmanager
def _running_bridge(*, max_body_bytes: int = 100 * 1024 * 1024) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        max_body_bytes=max_body_bytes,
        quiet=True,
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _http_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def _assert_cors_and_pna(headers: dict[str, str]) -> None:
    assert headers.get("access-control-allow-origin") == "*"
    assert "POST" in headers.get("access-control-allow-methods", "")
    assert "GET" in headers.get("access-control-allow-methods", "")
    assert "OPTIONS" in headers.get("access-control-allow-methods", "")
    assert "X-Filename" in headers.get("access-control-allow-headers", "")
    assert headers.get("access-control-allow-private-network") == "true"


def test_cli_parser_supports_serve_subcommand() -> None:
    parser = build_parser()
    args = parser.parse_args(["serve", "--host", "127.0.0.1", "--port", "49621"])
    assert args.command == "serve"
    assert args.host == "127.0.0.1"
    assert args.port == 49621


def test_board_cache_lru_eviction() -> None:
    cache = BoardCache(max_entries=2)
    for idx in range(3):
        cache.put(
            CachedBoardEntry(
                board_token=f"tok_{idx}",
                filename=f"b{idx}.epro2",
                board=BoardGeometry(name=f"b{idx}"),
                intent=PowerIntent(),
                intent_dict={},
            )
        )
    assert len(cache) == 2
    assert cache.get("tok_0") is None
    assert cache.get("tok_1") is not None
    assert cache.get("tok_2") is not None


def _make_connected_epcb2_bytes() -> bytes:
    """Build a minimal valid 2-layer .epcb2 stream with connected power rail & HS split crossing."""
    records = [
        (
            {"type": "DOCHEAD", "ticket": 1},
            {"docType": "FOOTPRINT", "uuid": "fp1"},
        ),
        (
            {"type": "PAD", "ticket": 2, "id": "p1"},
            {
                "layerId": 1,
                "num": "1",
                "centerX": 0,
                "centerY": 0,
                "defaultPad": {"padType": "RECT", "width": 40, "height": 40},
                "hole": None,
                "plated": True,
            },
        ),
        (
            {"type": "DOCHEAD", "ticket": 10},
            {"docType": "PCB", "uuid": "pcb_bridge_demo", "editVersion": "4.1.126"},
        ),
        (
            {"type": "META", "ticket": 11, "id": "META"},
            {"title": "bridge_demo"},
        ),
        (
            {"type": "LAYER", "ticket": 12, "id": '["LAYER",1]'},
            {"layerId": 1, "layerType": "TOP", "layerName": "TopLayer", "use": True},
        ),
        (
            {"type": "LAYER", "ticket": 13, "id": '["LAYER",2]'},
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "BottomLayer", "use": True},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 14, "id": '["LAYER_PHYS",1]'},
            {"zIndex": 1000, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 15, "id": '["LAYER_PHYS",361]'},
            {"zIndex": 1001, "thickness": 60.0, "material": "FR4", "permittivity": 4.5},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 16, "id": '["LAYER_PHYS",2]'},
            {"zIndex": 1002, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        ({"type": "NET", "ticket": 20, "id": '["NET","VCC_3V3"]'}, {}),
        ({"type": "NET", "ticket": 21, "id": '["NET","GND"]'}, {}),
        ({"type": "NET", "ticket": 22, "id": '["NET","MIPI_CLK_P"]'}, {}),
        # Connected power trace: U1 (200, 400) -> via (600, 400) on TopLayer -> U2 (1000, 400) Bot
        (
            {"type": "LINE", "ticket": 30, "id": "l_pwr_1"},
            {
                "layerId": 1,
                "netName": "VCC_3V3",
                "startX": 200,
                "startY": 400,
                "endX": 600,
                "endY": 400,
                "width": 20,
            },
        ),
        (
            {"type": "VIA", "ticket": 31, "id": "v_pwr_1"},
            {
                "netName": "VCC_3V3",
                "centerX": 600,
                "centerY": 400,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
            },
        ),
        (
            {"type": "LINE", "ticket": 32, "id": "l_pwr_2"},
            {
                "layerId": 2,
                "netName": "VCC_3V3",
                "startX": 600,
                "startY": 400,
                "endX": 1000,
                "endY": 400,
                "width": 20,
            },
        ),
        # High-speed trace on TopLayer crossing split GND fill on BottomLayer (gap x=500..700 mil)
        (
            {"type": "LINE", "ticket": 33, "id": "l_hs_1"},
            {
                "layerId": 1,
                "netName": "MIPI_CLK_P",
                "startX": 200,
                "startY": 900,
                "endX": 1000,
                "endY": 900,
                "width": 8,
            },
        ),
        (
            {"type": "FILL", "ticket": 34, "id": "f_gnd_left"},
            {
                "layerId": 2,
                "netName": "GND",
                "fillStyle": "SOLID",
                "path": [[100, 700, "L", 500, 700, 500, 1100, 100, 1100, 100, 700]],
            },
        ),
        (
            {"type": "FILL", "ticket": 35, "id": "f_gnd_right"},
            {
                "layerId": 2,
                "netName": "GND",
                "fillStyle": "SOLID",
                "path": [[700, 700, "L", 1100, 700, 1100, 1100, 700, 1100, 700, 700]],
            },
        ),
        # Components U1 (TopLayer) & U2 (BottomLayer) referencing footprint fp1
        (
            {"type": "COMPONENT", "ticket": 40, "id": "c_u1"},
            {"layerId": 1, "x": 200, "y": 400, "angle": 0},
        ),
        (
            {"type": "ATTR", "ticket": 41, "id": "a_u1_d"},
            {"parentId": "c_u1", "key": "Designator", "value": "U1"},
        ),
        (
            {"type": "ATTR", "ticket": 42, "id": "a_u1_f"},
            {"parentId": "c_u1", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 43, "id": '["PAD_NET","c_u1","1","p1"]'},
            {"padNet": "VCC_3V3"},
        ),
        (
            {"type": "COMPONENT", "ticket": 44, "id": "c_u2"},
            {"layerId": 2, "x": 1000, "y": 400, "angle": 0},
        ),
        (
            {"type": "ATTR", "ticket": 45, "id": "a_u2_d"},
            {"parentId": "c_u2", "key": "Designator", "value": "U2"},
        ),
        (
            {"type": "ATTR", "ticket": 46, "id": "a_u2_f"},
            {"parentId": "c_u2", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 47, "id": '["PAD_NET","c_u2","1","p1"]'},
            {"padNet": "VCC_3V3"},
        ),
    ]
    lines = [
        f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(pay, separators=(',', ':'))}|"
        for hdr, pay in records
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_bridge_health_options_inspect_analyze_and_errors() -> None:
    assert MINI_EPRO2.is_file(), f"Missing public fixture: {MINI_EPRO2}"
    raw_epro2 = MINI_EPRO2.read_bytes()

    with _running_bridge() as base_url:
        # 1. GET /health
        status, hdrs, body = _http_request(f"{base_url}/health")
        assert status == 200
        _assert_cors_and_pna(hdrs)
        health = json.loads(body.decode("utf-8"))
        assert health["ok"] is True
        assert health["service"] == "eprjphys"
        assert health["cached_boards"] == 0
        assert health["solver_stack"]["numpy"] is True
        assert health["solver_stack"]["shapely"] is True

        # 2. OPTIONS CORS/PNA preflight
        opt_status, opt_hdrs, _ = _http_request(f"{base_url}/api/v1/analyze", method="OPTIONS")
        assert opt_status == 204
        _assert_cors_and_pna(opt_hdrs)

        # 3. POST /api/v1/inspect via raw binary upload
        st_bin, hdrs_bin, body_bin = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_epro2,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "mini_2layer.epro2",
            },
        )
        assert st_bin == 200
        _assert_cors_and_pna(hdrs_bin)
        insp_bin = json.loads(body_bin.decode("utf-8"))
        assert insp_bin["ok"] is True
        token = insp_bin["board_token"]
        assert len(token) == 64
        assert insp_bin["filename"] == "mini_2layer.epro2"
        assert insp_bin["board_summary"]["counts"]["copper_layers"] >= 2
        assert len(insp_bin["rails"]) >= 1
        assert insp_bin["default_rail"] is not None

        # 4. POST /api/v1/inspect via JSON base64 -> hits cache, same SHA-256 token
        b64_payload = json.dumps(
            {
                "filename": "../evil/path/mini_2layer.epro2",
                "content_base64": base64.b64encode(raw_epro2).decode("ascii"),
            }
        ).encode("utf-8")
        st_b64, hdrs_b64, body_b64 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=b64_payload,
            headers={"Content-Type": "application/json"},
        )
        assert st_b64 == 200
        _assert_cors_and_pna(hdrs_b64)
        insp_b64 = json.loads(body_b64.decode("utf-8"))
        assert insp_b64["board_token"] == token
        assert insp_b64["filename"] == "mini_2layer.epro2"

        # Confirm LRU cache holds only 1 entry after duplicate upload
        _, _, h2 = _http_request(f"{base_url}/health")
        assert json.loads(h2.decode("utf-8"))["cached_boards"] == 1

        # 5. Reject invalid filename extension with CORS error envelope
        bad_st, bad_hdrs, bad_body = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=b"abc",
            headers={"Content-Type": "application/octet-stream", "X-Filename": "malware.exe"},
        )
        assert bad_st == 400
        _assert_cors_and_pna(bad_hdrs)
        assert json.loads(bad_body.decode("utf-8"))["ok"] is False

        # 6. Inspect a connected 2-layer .epcb2 and run full POST /api/v1/analyze
        conn_bytes = _make_connected_epcb2_bytes()
        st_c, hdrs_c, body_c = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=conn_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "connected_demo.epcb2",
            },
        )
        assert st_c == 200
        _assert_cors_and_pna(hdrs_c)
        insp_c = json.loads(body_c.decode("utf-8"))
        assert insp_c["ok"] is True
        assert insp_c["default_rail"] == "VCC_3V3"

        analyze_req = json.dumps(
            {
                "board_token": insp_c["board_token"],
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.5,
                "coupled": True,
                "skip_return_path": False,
                "top_n": 5,
            }
        ).encode("utf-8")
        st_an, hdrs_an, body_an = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=analyze_req,
            headers={"Content-Type": "application/json"},
        )
        assert st_an == 200, body_an.decode("utf-8", errors="replace")
        _assert_cors_and_pna(hdrs_an)
        an = json.loads(body_an.decode("utf-8"))
        assert an["ok"] is True

        summary = an["summary"]
        assert summary["net"] == "VCC_3V3"
        assert summary["max_drop_mv"] > 0.0
        assert summary["min_voltage_v"] < 3.3
        assert summary["peak_j_a_per_mm2"] > 0.0
        assert summary["peak_temp_c"] is not None and summary["peak_temp_c"] >= 25.0
        assert summary["overloaded_vias_count"] >= 1
        assert summary["split_crossings_count"] >= 1
        assert summary["elapsed_ms"] >= 0.0
        assert len(an["bbox_mm"]) == 4
        assert len(an["layers"]) == 2

        assert len(an["hotspots"]) >= 1
        hs0 = an["hotspots"][0]
        assert len(hs0["zoom_box_mil"]) == 4
        left, right, top, bottom = hs0["zoom_box_mil"]
        assert left < right and top > bottom

        assert len(an["overloaded_vias"]) >= 1
        assert len(an["return_path_violations"]) >= 1
        rp0 = an["return_path_violations"][0]
        assert rp0["stitch_via_mil"] is not None

        assert len(an["patches"]) >= 1
        for patch in an["patches"]:
            assert len(patch["zoom_box_mil"]) == 4
            if patch["native_supported"]:
                assert patch["hole_mil"] > 0
                assert patch["diameter_mil"] > patch["hole_mil"]

        assert len(an["heatmaps"]) >= 1
        hm0 = an["heatmaps"][0]
        assert 1 <= hm0["nx"] <= 128
        assert 1 <= hm0["ny"] <= 128
        assert len(hm0["drop_mv"]) == hm0["nx"] * hm0["ny"]
        assert len(hm0["j_a_mm2"]) == hm0["nx"] * hm0["ny"]
        assert hm0["temp_c"] is not None and len(hm0["temp_c"]) == hm0["nx"] * hm0["ny"]

        # 7. Unknown board_token -> 404 JSON error envelope with CORS
        err_st, err_hdrs, err_body = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps({"board_token": "0" * 64}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert err_st == 404
        _assert_cors_and_pna(err_hdrs)
        err_json = json.loads(err_body.decode("utf-8"))
        assert err_json["ok"] is False
        assert err_json["error_type"] == "BoardTokenNotFoundError"


def test_bridge_enforces_max_body_limit() -> None:
    with _running_bridge(max_body_bytes=64) as base_url:
        st, hdrs, body = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=b"x" * 128,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "big.epro2"},
        )
        assert st == 413
        _assert_cors_and_pna(hdrs)
        payload = json.loads(body.decode("utf-8"))
        assert payload["ok"] is False


def test_bridge_supports_chunked_transfer_encoding() -> None:
    """Verify Transfer-Encoding: chunked POST bodies (as sent by JLC EDA sys_ClientUrl)."""
    import http.client
    from urllib.parse import urlparse

    raw_epro2 = MINI_EPRO2.read_bytes()
    payload = json.dumps(
        {
            "filename": "mini_2layer.epro2",
            "content_base64": base64.b64encode(raw_epro2).decode("ascii"),
        }
    ).encode("utf-8")

    with _running_bridge() as base_url:
        parsed = urlparse(base_url)
        conn = http.client.HTTPConnection(
            parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=15
        )
        try:
            conn.putrequest("POST", "/api/v1/inspect")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            mid = len(payload) // 2
            for part in (payload[:mid], payload[mid:]):
                conn.send(f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
            conn.send(b"0\r\n\r\n")
            resp = conn.getresponse()
            body = resp.read()
        finally:
            conn.close()

        assert resp.status == 200, body.decode("utf-8", errors="replace")
        data = json.loads(body.decode("utf-8"))
        assert data["ok"] is True
        assert len(data["board_token"]) == 64


def test_jlc_extension_build_eext_if_present(tmp_path: Path) -> None:
    if not BUILD_EEXT_SCRIPT.is_file():
        pytest.skip("jlc-extension/build_eext.py not yet present")

    out_eext = tmp_path / "eprjphys_test.eext"
    proc = subprocess.run(
        [sys.executable, str(BUILD_EEXT_SCRIPT), "--output", str(out_eext)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"build_eext.py failed:\n{proc.stdout}\n{proc.stderr}"
    assert out_eext.is_file()

    with zipfile.ZipFile(out_eext, "r") as zf:
        names = set(zf.namelist())
        for req_name in ("extension.json", "dist/index.js", "iframe/index.html", "images/logo.png"):
            assert req_name in names, f"Missing {req_name} in .eext package"

        manifest: dict[str, Any] = json.loads(zf.read("extension.json").decode("utf-8"))
        assert manifest["name"] == "eprjphys"
        assert re.fullmatch(r"[0-9a-f]{32}", manifest["uuid"]) is not None
        assert "eda" in manifest["engines"]
        assert "pcb" in manifest["headerMenus"]

        dist_js = zf.read("dist/index.js").decode("utf-8")
        assert "edaEsbuildExportName" in dist_js
        assert not re.search(r"(?m)^\s*export\s+", dist_js)

        iframe_html = zf.read("iframe/index.html").decode("utf-8")
        assert not re.search(
            r"""<(?:script|link)\b[^>]*(?:src|href)=["']https?://""",
            iframe_html,
            re.I,
        )

        png_bytes = zf.read("images/logo.png")
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

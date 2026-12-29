"""Unit and live-loopback tests for the local HTTP bridge and JLC EDA Pro .eext extension."""

from __future__ import annotations

import base64
import io
import json
import math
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

import numpy as np
import pytest

from eprjphys.cli.main import build_parser
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.report.summary import (
    grade_ir_drop,
    layer_display_name,
    translate_bridge_error,
)
from eprjphys.server.http_bridge import (
    AnalysisCache,
    BoardCache,
    CachedBoardEntry,
    _downsample_grid_2d,
    create_bridge_server,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_EPRO2 = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
BUILD_EEXT_SCRIPT = REPO_ROOT / "jlc-extension" / "build_eext.py"


@contextmanager
def _running_bridge(
    *,
    max_body_bytes: int = 100 * 1024 * 1024,
    cache_dir: Path | None = None,
) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        cache_dir=cache_dir,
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
    args = parser.parse_args(["daemon", "run", "--host", "127.0.0.1", "--port", "49621"])
    assert (args.domain, args.cli_action) == ("daemon", "run")
    assert args.host == "127.0.0.1"
    assert args.port == 49621

    http_args = parser.parse_args(["mcp", "serve-http", "--host", "127.0.0.1", "--port", "49622"])
    assert (http_args.domain, http_args.cli_action) == ("mcp", "serve-http")
    assert http_args.host == "127.0.0.1"
    assert http_args.port == 49622


@pytest.mark.integration
def test_board_cache_lru_eviction() -> None:
    cache = BoardCache(max_entries=2)
    for idx in range(3):
        cache.put(
            CachedBoardEntry(
                board_token=f"tok_{idx}",
                filename=f"b{idx}.epro2",
                board=BoardGeometry(name=f"b{idx}"),
                intent=PowerIntent(),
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


@pytest.mark.integration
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
        assert health["service"] == "eprjphys-daemon"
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
        assert "elapsed_ms" not in summary
        assert float(hdrs_an["x-eprjphys-elapsed-ms"]) >= 0.0
        assert float(hdrs_an["x-eprjphys-compute-ms"]) >= 0.0
        assert "cached_at" not in an["cache"]
        assert "age_s" not in an["cache"]
        assert len(an["bbox_mm"]) == 4
        assert len(an["layers"]) == 2

        assert len(an["hotspots"]) >= 1
        hs0 = an["hotspots"][0]
        assert "reason" not in hs0
        assert len(hs0["zoom_box_mil"]) == 4
        left, right, top, bottom = hs0["zoom_box_mil"]
        assert left < right and top > bottom

        # Byte-identical R1 == R2 determinism on repeated cache-hit & force_refresh runs
        st_hit1, hdrs_hit1, body_hit1 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=analyze_req,
            headers={"Content-Type": "application/json"},
        )
        st_hit2, hdrs_hit2, body_hit2 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=analyze_req,
            headers={"Content-Type": "application/json"},
        )
        assert st_hit1 == 200 and st_hit2 == 200
        assert body_hit1 == body_hit2
        assert float(hdrs_hit1["x-eprjphys-elapsed-ms"]) >= 0.0
        assert float(hdrs_hit2["x-eprjphys-cache-age-s"]) >= 0.0

        fresh_req = json.dumps({**json.loads(analyze_req.decode("utf-8")), "force_refresh": True})
        st_f1, _, body_f1 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=fresh_req.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_f1 == 200
        assert body_f1 == body_an

        # Opt-in include_timing=True restores volatile timing fields in JSON body
        timing_req = json.dumps(
            {**json.loads(analyze_req.decode("utf-8")), "include_timing": True}
        ).encode("utf-8")
        st_tm, _, body_tm = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=timing_req,
            headers={"Content-Type": "application/json"},
        )
        assert st_tm == 200
        an_tm = json.loads(body_tm.decode("utf-8"))
        assert an_tm["summary"]["elapsed_ms"] >= 0.0
        assert an_tm["cache"]["compute_elapsed_ms"] >= 0.0
        assert "cached_at" in an_tm["cache"] and "age_s" in an_tm["cache"]

        assert len(an["overloaded_vias"]) >= 1
        assert len(an["return_path_violations"]) >= 1
        rp0 = an["return_path_violations"][0]
        assert rp0["kind"] == "split_crossing"
        assert rp0["stitch_via_mil"] is None
        assert not rp0["fix_patch_ids"] and not rp0["fix_native"]
        assert all(p["kind"] != "add_stitching_via" for p in an["patches"])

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


@pytest.mark.integration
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


@pytest.mark.integration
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


def _repack_zip_with_new_timestamps(raw_zip: bytes) -> bytes:
    """Re-pack a ZIP archive with modified timestamps/comment so raw bytes differ."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zin, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        zout.comment = b"re-exported-at-different-time"
        for info in zin.infolist():
            new_info = zipfile.ZipInfo(info.filename, date_time=(2030, 6, 15, 12, 34, 56))
            zout.writestr(new_info, zin.read(info.filename))
    return buf.getvalue()


def _wrap_epcb2_as_epro2(
    epcb2_bytes: bytes,
    *,
    date_time: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0),
    comment: bytes = b"",
) -> bytes:
    """Wrap an .epcb2 stream into a minimal valid .epro2 ZIP with controlled metadata."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.comment = comment
        info = zipfile.ZipInfo("PCB/board.epcb2", date_time=date_time)
        zout.writestr(info, epcb2_bytes)
    return buf.getvalue()


@pytest.mark.integration
def test_geometry_hash_and_cache_survive_repacked_zip_and_disk_restart(tmp_path: Path) -> None:
    """Re-exporting an unchanged .epro2 with new ZIP timestamps must still hit solver cache."""
    # 1. Verify public fixture MINI_EPRO2 keeps identical geometry_hash when re-packed
    raw_mini_1 = MINI_EPRO2.read_bytes()
    raw_mini_2 = _repack_zip_with_new_timestamps(raw_mini_1)
    assert raw_mini_1 != raw_mini_2

    # 2. Build two .epro2 ZIPs of the connected board with different timestamps/comments
    conn_epcb2 = _make_connected_epcb2_bytes()
    raw_1 = _wrap_epcb2_as_epro2(
        conn_epcb2, date_time=(2026, 1, 1, 8, 0, 0), comment=b"export-1"
    )
    raw_2 = _wrap_epcb2_as_epro2(
        conn_epcb2, date_time=(2030, 6, 15, 12, 34, 56), comment=b"export-2"
    )
    assert raw_1 != raw_2

    cache_dir = tmp_path / "disk_cache"
    with _running_bridge(cache_dir=cache_dir) as base_url:
        _, _, bm1 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_mini_1,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "mini_1.epro2"},
        )
        _, _, bm2 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_mini_2,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "mini_2.epro2"},
        )
        im1 = json.loads(bm1.decode("utf-8"))
        im2 = json.loads(bm2.decode("utf-8"))
        assert im1["board_token"] != im2["board_token"]
        assert im1["geometry_hash"] == im2["geometry_hash"]

        st1, _, b1 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_1,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "board_a.epro2"},
        )
        assert st1 == 200
        insp1 = json.loads(b1.decode("utf-8"))
        assert insp1["cache_hit"] is False
        assert len(insp1["geometry_hash"]) == 64

        st2, _, b2 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_2,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "board_b.epro2"},
        )
        assert st2 == 200
        insp2 = json.loads(b2.decode("utf-8"))
        assert insp1["board_token"] != insp2["board_token"]
        assert insp1["geometry_hash"] == insp2["geometry_hash"]

        # First analyze on token 1 -> computed
        req1 = {
            "board_token": insp1["board_token"],
            "net": insp1["default_rail"],
            "dx_mm": 0.5,
            "coupled": False,
            "top_n": 5,
        }
        st_a1, _, ba1 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(req1).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_a1 == 200, ba1.decode("utf-8", errors="replace")
        an1 = json.loads(ba1.decode("utf-8"))
        assert an1["cache"]["hit"] is False
        assert an1["cache"]["source"] == "computed"
        assert an1["summary"]["cache_hit"] is False
        assert an1["geometry_hash"] == insp1["geometry_hash"]

        # Second analyze on re-packed token 2 with different top_n -> memory cache HIT!
        req2 = {
            "board_token": insp2["board_token"],
            "net": insp2["default_rail"],
            "dx_mm": 0.5,
            "coupled": False,
            "top_n": 1,
        }
        st_a2, _, ba2 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(req2).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_a2 == 200
        an2 = json.loads(ba2.decode("utf-8"))
        assert an2["cache"]["hit"] is True
        assert an2["cache"]["source"] == "memory"
        assert an2["summary"]["cache_hit"] is True
        assert len(an2["hotspots"]) <= 1
        assert an2["summary"]["counts"]["hotspots"]["shown"] == len(an2["hotspots"])

        # force_refresh bypasses cache and recomputes
        req3 = dict(req2, force_refresh=True)
        st_a3, _, ba3 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(req3).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_a3 == 200
        an3 = json.loads(ba3.decode("utf-8"))
        assert an3["cache"]["hit"] is False
        assert an3["cache"]["source"] == "computed"

        # Health reports exact cache stats (1 miss from req1, 1 hit from req2)
        _, _, hb = _http_request(f"{base_url}/health")
        health = json.loads(hb.decode("utf-8"))
        assert health["cached_analyses"] >= 1
        assert health["cache_stats"]["hits"] == 1
        assert health["cache_stats"]["misses"] == 1
        assert health["cache_stats"]["disk_enabled"] is True

    # New bridge server sharing disk cache -> hits disk cache after restart!
    with _running_bridge(cache_dir=cache_dir) as base_url2:
        st_i, _, bi = _http_request(
            f"{base_url2}/api/v1/inspect",
            method="POST",
            data=raw_2,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "board_b.epro2"},
        )
        assert st_i == 200
        insp_new = json.loads(bi.decode("utf-8"))
        st_d, _, bd = _http_request(
            f"{base_url2}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": insp_new["board_token"],
                    "net": insp_new["default_rail"],
                    "dx_mm": 0.5,
                    "coupled": False,
                    "top_n": 3,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_d == 200
        an_disk = json.loads(bd.decode("utf-8"))
        assert an_disk["cache"]["hit"] is True
        assert an_disk["cache"]["source"] == "disk"

        # Clear cache via /api/v1/cache/clear -> next analyze is computed again
        st_cl, _, bcl = _http_request(
            f"{base_url2}/api/v1/cache/clear",
            method="POST",
            data=json.dumps({"board_token": insp_new["board_token"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_cl == 200
        cl_res = json.loads(bcl.decode("utf-8"))
        assert cl_res["ok"] is True
        assert cl_res["cleared_analyses"] >= 1

        st_after, _, b_after = _http_request(
            f"{base_url2}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": insp_new["board_token"],
                    "net": insp_new["default_rail"],
                    "dx_mm": 0.5,
                    "coupled": False,
                    "top_n": 3,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_after == 200
        assert json.loads(b_after.decode("utf-8"))["cache"]["hit"] is False


@pytest.mark.integration
def test_bridge_friendly_errors_and_strict_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn_bytes = _make_connected_epcb2_bytes()
    with _running_bridge() as base_url:
        # Base64 with embedded whitespace/newlines succeeds
        b64_wrapped = base64.encodebytes(conn_bytes).decode("ascii")
        st_i, _, bi = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=json.dumps({"filename": "demo.epcb2", "content_base64": b64_wrapped}).encode(
                "utf-8"
            ),
            headers={"Content-Type": "application/json"},
        )
        assert st_i == 200
        insp = json.loads(bi.decode("utf-8"))
        token = insp["board_token"]

        # Repeat inspect hits cache; force_refresh bypasses it
        st_i2, _, bi2 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=json.dumps({"filename": "demo.epcb2", "content_base64": b64_wrapped}).encode(
                "utf-8"
            ),
            headers={"Content-Type": "application/json"},
        )
        assert st_i2 == 200 and json.loads(bi2.decode("utf-8"))["cache_hit"] is True

        st_i3, _, bi3 = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=json.dumps(
                {
                    "filename": "demo.epcb2",
                    "content_base64": b64_wrapped,
                    "force_refresh": True,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_i3 == 200 and json.loads(bi3.decode("utf-8"))["cache_hit"] is False

        # Unknown board_token -> friendly 404 envelope
        st_404, _, b_404 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps({"board_token": "f" * 64}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_404 == 404
        e404 = json.loads(b_404.decode("utf-8"))
        assert e404["ok"] is False
        assert e404["error_code"] == "BOARD_TOKEN_NOT_FOUND"
        assert e404["user_title"]
        assert e404["user_message"]
        assert len(e404["hints"]) >= 1
        assert e404["recoverable"] is True
        assert "board_token" in e404["technical_detail"]

        # Invalid numeric bounds & NaN/Inf/type errors -> 400 INVALID_PARAM
        bad_payloads = [
            '{"board_token": "' + token + '", "net": "VCC_3V3", "current_a": NaN}',
            '{"board_token": "' + token + '", "net": "VCC_3V3", "voltage_v": Infinity}',
            json.dumps({"board_token": token, "net": "VCC_3V3", "voltage_v": 0.0}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "dx_mm": 0.001}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "dx_mm": 10.0}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "top_n": 999}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "top_n": True}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "current_a": "not-a-num"}),
            json.dumps({"board_token": token, "net": "VCC_3V3", "source_refs": ["NO_SUCH_U99"]}),
            json.dumps(
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U1"],
                }
            ),
        ]
        for raw_body in bad_payloads:
            st_b, _, bb = _http_request(
                f"{base_url}/api/v1/analyze",
                method="POST",
                data=raw_body.encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st_b == 400, f"Expected 400 for {raw_body}, got {st_b}: {bb!r}"
            err = json.loads(bb.decode("utf-8"))
            assert err["ok"] is False
            assert err["error_code"] == "INVALID_PARAM"
            assert err["user_title"] and err["user_message"] and err["hints"]

        # Corrupted .epro2 ZIP -> 400 INVALID_FILE (not 500)
        st_z, _, bz = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=b"not-a-valid-zip-file",
            headers={"Content-Type": "application/octet-stream", "X-Filename": "broken.epro2"},
        )
        assert st_z == 400
        ez = json.loads(bz.decode("utf-8"))
        assert ez["error_code"] == "INVALID_FILE"

        # Malformed JSON raised by board loader -> 400 INVALID_FILE (not INVALID_PARAM)
        def _boom(_path: Path) -> Any:
            raise json.JSONDecodeError("bad json", "{", 1)

        monkeypatch.setattr("eprjphys.server.http_bridge.load_jlc_board", _boom)
        st_m, _, bm = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=b"malformed-board-bytes",
            headers={"Content-Type": "application/octet-stream", "X-Filename": "bad.epcb2"},
        )
        assert st_m == 400
        em = json.loads(bm.decode("utf-8"))
        assert em["error_code"] == "INVALID_FILE"


@pytest.mark.integration
def test_bridge_enriched_findings_heatmap_extent_and_defaults() -> None:
    conn_bytes = _make_connected_epcb2_bytes()
    with _running_bridge() as base_url:
        st_i, _, bi = _http_request(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=conn_bytes,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "demo.epcb2"},
        )
        assert st_i == 200
        insp = json.loads(bi.decode("utf-8"))
        rail0 = next(r for r in insp["rails"] if r["net"] == "VCC_3V3")
        assert rail0["voltage_is_default"] is False  # guessed 3.3V from VCC_3V3
        assert rail0["current_is_default"] is True  # not specified in board
        assert rail0["pad_count"] >= 2
        assert rail0["unanalysable_reason"] is None

        # Uncoupled analyze -> temp_c is None with friendly temp_c_null_reason
        st_u, _, bu = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": insp["board_token"],
                    "net": "VCC_3V3",
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "coupled": False,
                    "top_n": 5,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_u == 200
        an_u = json.loads(bu.decode("utf-8"))
        assert an_u["heatmaps"][0]["temp_c"] is None
        assert an_u["heatmaps"][0]["temp_c_null_reason"]
        assert len(an_u["heatmaps"][0]["extent_mm"]) == 2
        assert an_u["heatmaps"][0]["layer_display"] in {"顶层", "底层"}

        # Coupled analyze -> full findings, enriched summary/vias/splits/patches
        st_c, _, bc = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": insp["board_token"],
                    "net": "VCC_3V3",
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "coupled": True,
                    "top_n": 5,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_c == 200
        an = json.loads(bc.decode("utf-8"))
        s = an["summary"]
        assert s["health_level"] in {"ok", "warn", "error"}
        assert s["voltage_drop_pct"] >= 0.0
        assert s["overall_summary"]
        assert s["peak_temp_rise_c"] is not None
        assert s["actual_dx_mm"] > 0.0
        assert isinstance(s["auto_coarsened"], bool)
        assert isinstance(s["thermal_runaway_risk"], bool)
        assert "hotspots" in s["counts"] and "vias" in s["counts"] and "splits" in s["counts"]

        assert len(an["findings"]) >= 1
        f0 = an["findings"][0]
        assert f0["id"]
        assert f0["category"] in {"ir_drop", "via", "thermal", "return_path"}
        assert f0["severity_level"] in {"error", "warn", "ok"}
        assert f0["title"] and f0["explanation"]
        assert f0["layer_display"]

        # Structured plain-language guidance (ui-spec §15): every finding is explainable.
        for f in an["findings"]:
            assert f["rule_code"]
            assert f["headline"]
            assert f["measured_text"]
            assert f["limit_text"]
            assert f["why"]
            assert isinstance(f["fix_steps"], list)
            assert isinstance(f["fix_patch_ids"], list)
            if f["category"] == "return_path":
                assert not (f["fix_steps"] or f["fix_patch_ids"] or f["fix_suggestion"])
            elif f["severity_level"] != "ok":
                assert f["fix_steps"] and f["fix_suggestion"], f
        patch_ids = {p["patch_id"] for p in an["patches"]}
        for f in an["findings"]:
            assert set(f["fix_patch_ids"]) <= patch_ids
        assert all(p["action_text"] for p in an["patches"])

        # Deterministic finding IDs preserved on cache hit
        st_c2, _, bc2 = _http_request(
            f"{base_url}/api/v1/analyze",
            method="POST",
            data=json.dumps(
                {
                    "board_token": insp["board_token"],
                    "net": "VCC_3V3",
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                    "coupled": True,
                    "top_n": 5,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_c2 == 200
        an2 = json.loads(bc2.decode("utf-8"))
        assert an2["cache"]["hit"] is True
        assert [f["id"] for f in an2["findings"]] == [f["id"] for f in an["findings"]]

        via0 = an["overloaded_vias"][0]
        assert via0["status"] in {"OK", "WARNING", "OVERLOAD"}
        assert via0["severity_level"] in {"ok", "warn", "error"}
        assert via0["estimated_temp_rise_c"] >= 0.0
        assert via0["title"] and via0["fix_suggestion"]

        rp0 = an["return_path_violations"][0]
        assert isinstance(rp0["severity"], float)
        assert rp0["severity_level"] in {"ok", "warn", "error"}
        assert rp0["kind_label"] in {"跨越铜皮缝隙", "经过过孔挖空区", "换层缺回流地孔"}
        assert rp0["title"] and rp0["explanation"] and not rp0["fix_suggestion"]

        native_patches = [p for p in an["patches"] if p["native_supported"]]
        assert len(native_patches) >= 1
        assert native_patches[0]["start_layer"] and native_patches[0]["end_layer"]
        assert native_patches[0]["kind_label"] and native_patches[0]["title"]


@pytest.mark.integration
def test_vectorized_downsample_preserves_exact_extent_and_nans() -> None:
    # Divisible case: 256 x 256 -> 128 x 128
    g_div = np.full((256, 256), np.nan, dtype=np.float64)
    g_div[10, 20] = 42.5
    out_d, dx_d, dy_d, sx_d, sy_d = _downsample_grid_2d(g_div, 0.25, 0.25, max_dim=128)
    assert out_d.shape == (128, 128)
    assert (sx_d, sy_d) == (2, 2)
    assert math.isclose(out_d.shape[1] * dx_d, 256 * 0.25, rel_tol=1e-9)
    assert math.isclose(out_d.shape[0] * dy_d, 256 * 0.25, rel_tol=1e-9)
    assert math.isclose(float(np.nanmax(out_d)), 42.5, rel_tol=1e-9)

    # Non-divisible case: 129 x 257 -> exact extent preserved with zero edge stretch
    g_odd = np.full((129, 257), np.nan, dtype=np.float64)
    g_odd[0, 0] = 3.0
    g_odd[128, 256] = 99.0
    out_o, dx_o, dy_o, sx_o, sy_o = _downsample_grid_2d(g_odd, 0.5, 0.5, max_dim=128)
    assert out_o.shape[0] <= 128 and out_o.shape[1] <= 128
    assert math.isclose(out_o.shape[1] * dx_o, 257 * 0.5, rel_tol=1e-9)
    assert math.isclose(out_o.shape[0] * dy_o, 129 * 0.5, rel_tol=1e-9)
    assert math.isclose(float(out_o[0, 0]), 3.0, rel_tol=1e-9)
    assert math.isclose(float(out_o[-1, -1]), 99.0, rel_tol=1e-9)
    assert np.isnan(out_o[64, 64])


@pytest.mark.integration
def test_summary_helpers_layer_names_grading_and_errors() -> None:
    assert layer_display_name("TopLayer") == "顶层"
    assert layer_display_name("BottomLayer") == "底层"
    assert layer_display_name("Inner1_GND") == "内层1 (GND)"
    assert layer_display_name("TopLayer->BottomLayer") == "顶层→底层"

    # Relative IR-drop grading (100 mV is 10% on 1.0V -> error, vs 0.83% on 12V -> ok)
    sev_1v, pct_1v = grade_ir_drop(100.0, 1.0)
    assert sev_1v == "error" and pct_1v == 10.0
    sev_12v, pct_12v = grade_ir_drop(100.0, 12.0)
    assert sev_12v == "ok" and pct_12v < 1.0
    sev_3v3, _ = grade_ir_drop(120.0, 3.3)
    assert sev_3v3 == "warn"

    env_disc = translate_bridge_error(
        ValueError("All sink terminals are electrically disconnected from voltage sources.")
    )
    assert env_disc["error_code"] == "DISCONNECTED_SINKS"
    assert env_disc["recoverable"] is True and len(env_disc["hints"]) >= 2

    cache = AnalysisCache(max_entries=2, cache_dir=None)
    assert cache.stats()["disk_enabled"] is False


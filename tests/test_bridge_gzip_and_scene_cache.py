"""Tests for Bridge API gzip content negotiation and cached board scene bytes."""

from __future__ import annotations

import gzip
import io
import json
import threading
import urllib.request
from contextlib import contextmanager
from email.message import Message
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import pytest

from eprjphys.core.envelope import pack_envelope, unpack_envelope
from eprjphys.demo import demo_board_bytes
from eprjphys.server.bridge import cache as bridge_cache
from eprjphys.server.bridge import handler as bridge_handler
from eprjphys.server.bridge.common import _accepts_gzip, _fast_dumps_canonical
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def _running_bridge() -> Iterator[tuple[Any, str]]:
    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_raw(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        return resp.status, resp.headers, resp.read()


def _inspect_demo(base_url: str, *, force_refresh: bool = False) -> str:
    suffix = "&force_refresh=1" if force_refresh else ""
    status, _hdrs, raw = _http_raw(
        f"{base_url}/api/v1/inspect?filename=demo.epro2{suffix}",
        method="POST",
        body=demo_board_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert status == 200
    payload = json.loads(raw.decode("utf-8"))
    assert payload["ok"] is True
    return payload["board_token"]


@pytest.mark.parametrize(
    ("header_val", "expected"),
    [
        (None, False),
        ("", False),
        ("identity", False),
        ("deflate, br", False),
        ("gzip", True),
        ("GZIP", True),
        ("x-gzip", True),
        ("gzip, deflate, br", True),
        ("br, gzip;q=0.5", True),
        ("gzip;q=0", False),
        ("gzip; q=0.000, deflate", False),
        ("gzip;q=0, *;q=1.0", False),
        ("*", True),
        ("*;q=0", False),
        ("gzip;q=invalid", False),
        ("gzip;q=nan", False),
    ],
)
def test_accepts_gzip_header_parsing(header_val: str | None, expected: bool) -> None:
    headers = {} if header_val is None else {"Accept-Encoding": header_val}
    assert _accepts_gzip(headers) is expected


def test_accepts_gzip_multiple_header_lines() -> None:
    msg = Message()
    msg.add_header("Accept-Encoding", "deflate")
    msg.add_header("Accept-Encoding", "gzip;q=0.8")
    assert _accepts_gzip(msg) is True

    msg_zero = Message()
    msg_zero.add_header("Accept-Encoding", "*")
    msg_zero.add_header("Accept-Encoding", "gzip;q=0")
    assert _accepts_gzip(msg_zero) is False


@pytest.mark.integration
def test_board_scene_gzip_negotiation_and_byte_identity() -> None:
    with _running_bridge() as (server, base_url):
        board_token = _inspect_demo(base_url)
        url = f"{base_url}/api/v1/board/scene?board_token={board_token}"

        status_raw, hdrs_raw, body_raw = _http_raw(url)
        assert status_raw == 200
        assert hdrs_raw.get("Content-Encoding") is None
        assert hdrs_raw.get("Vary") == "Origin, Accept-Encoding"

        status_q0, hdrs_q0, body_q0 = _http_raw(url, headers={"Accept-Encoding": "gzip;q=0"})
        assert status_q0 == 200
        assert hdrs_q0.get("Content-Encoding") is None
        assert hdrs_q0.get("Vary") == "Origin, Accept-Encoding"
        assert body_q0 == body_raw

        status_gz, hdrs_gz, body_gz = _http_raw(url, headers={"Accept-Encoding": "gzip, deflate"})
        assert status_gz == 200
        assert hdrs_gz.get("Content-Encoding") == "gzip"
        assert hdrs_gz.get("Vary") == "Origin, Accept-Encoding"
        assert int(hdrs_gz.get("Content-Length")) == len(body_gz)
        assert len(body_gz) < len(body_raw)

        decompressed = gzip.decompress(body_gz)
        assert decompressed == body_raw

        entry = server.board_cache.get(board_token)
        assert entry is not None
        expected_canonical = _fast_dumps_canonical(
            {"ok": True, "board_token": board_token, "scene": entry.pcb_scene()}
        ).encode("utf-8")
        assert body_raw == expected_canonical


@pytest.mark.integration
def test_board_scene_repeat_get_skips_fast_dumps_canonical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    orig_cache_dumps = bridge_cache._fast_dumps_canonical
    orig_handler_dumps = bridge_handler._fast_dumps_canonical

    def counted_cache_dumps(payload: Any) -> str:
        nonlocal calls
        calls += 1
        return orig_cache_dumps(payload)

    def counted_handler_dumps(payload: Any) -> str:
        nonlocal calls
        calls += 1
        return orig_handler_dumps(payload)

    with _running_bridge() as (_server, base_url):
        board_token = _inspect_demo(base_url)
        url = f"{base_url}/api/v1/board/scene?board_token={board_token}"

        monkeypatch.setattr(bridge_cache, "_fast_dumps_canonical", counted_cache_dumps)
        monkeypatch.setattr(bridge_handler, "_fast_dumps_canonical", counted_handler_dumps)

        # First GET (gzip): serializes canonical JSON once and caches both raw and gzip bytes.
        s1, h1, b1 = _http_raw(url, headers={"Accept-Encoding": "gzip"})
        assert s1 == 200
        assert h1.get("Content-Encoding") == "gzip"
        assert calls == 1

        # Second GET (gzip): served directly from cache without re-serializing.
        s2, h2, b2 = _http_raw(url, headers={"Accept-Encoding": "gzip"})
        assert s2 == 200
        assert h2.get("Content-Encoding") == "gzip"
        assert b2 == b1
        assert calls == 1

        # Third GET (uncompressed): served directly from cached raw UTF-8 bytes.
        s3, h3, b3 = _http_raw(url)
        assert s3 == 200
        assert h3.get("Content-Encoding") is None
        assert b3 == gzip.decompress(b1)
        assert calls == 1

        # First enveloped GET: partitioned separately, serializes once for enveloped variant.
        s4, h4, b4 = _http_raw(
            url,
            headers={"X-EprjPhys-Envelope": "1", "Accept-Encoding": "gzip"},
        )
        assert s4 == 200
        assert h4.get("Content-Encoding") == "gzip"
        assert calls == 2

        # Second enveloped GET (raw): served from cached enveloped bytes without re-serializing.
        s5, h5, b5 = _http_raw(url, headers={"X-EprjPhys-Envelope": "1"})
        assert s5 == 200
        assert h5.get("Content-Encoding") is None
        assert b5 == gzip.decompress(b4)
        assert calls == 2


@pytest.mark.integration
def test_board_scene_envelope_partitioning_matches_pack_envelope() -> None:
    with _running_bridge() as (server, base_url):
        board_token = _inspect_demo(base_url)
        url = f"{base_url}/api/v1/board/scene?board_token={board_token}"

        _, _, raw_bytes = _http_raw(url)
        _, h_env_gz, env_gz = _http_raw(
            url,
            headers={"X-EprjPhys-Envelope": "1", "Accept-Encoding": "gzip"},
        )
        assert h_env_gz.get("Content-Encoding") == "gzip"
        env_raw = gzip.decompress(env_gz)

        entry = server.board_cache.get(board_token)
        assert entry is not None
        expected_env = _fast_dumps_canonical(
            pack_envelope({"ok": True, "board_token": board_token, "scene": entry.pcb_scene()})
        ).encode("utf-8")
        assert env_raw == expected_env
        assert unpack_envelope(json.loads(env_raw.decode("utf-8"))) == json.loads(
            raw_bytes.decode("utf-8")
        )


@pytest.mark.integration
def test_small_json_response_not_compressed_under_threshold() -> None:
    with _running_bridge() as (_server, base_url):
        status, hdrs, body = _http_raw(
            f"{base_url}/api/v1/jobs/list",
            headers={"Accept-Encoding": "gzip"},
        )
        assert status == 200
        assert len(body) <= 1024
        assert hdrs.get("Content-Encoding") is None
        assert hdrs.get("Vary") == "Origin, Accept-Encoding"
        assert json.loads(body.decode("utf-8"))["ok"] is True


@pytest.mark.integration
def test_board_scene_cache_bound_to_entry_snapshot() -> None:
    with _running_bridge() as (server, base_url):
        token1 = _inspect_demo(base_url)
        entry1 = server.board_cache.get(token1)
        assert entry1 is not None

        _, _, gz1 = _http_raw(
            f"{base_url}/api/v1/board/scene?board_token={token1}",
            headers={"Accept-Encoding": "gzip"},
        )
        assert len(entry1._scene_raw_bytes) == 1
        assert len(entry1._scene_gzip_bytes) == 1

        # Evicting and re-inspecting produces a fresh CachedBoardEntry instance.
        server.board_cache.clear()
        token2 = _inspect_demo(base_url)
        entry2 = server.board_cache.get(token2)
        assert entry2 is not None
        assert entry2 is not entry1
        assert entry2._scene_raw_bytes == {}
        assert entry2._scene_gzip_bytes == {}

        _, h2, gz2 = _http_raw(
            f"{base_url}/api/v1/board/scene?board_token={token2}",
            headers={"Accept-Encoding": "gzip"},
        )
        assert h2.get("Content-Encoding") == "gzip"
        decoded2 = json.loads(gzip.decompress(gz2).decode("utf-8"))
        assert decoded2["board_token"] == token2
        assert decoded2["scene"] == json.loads(gzip.decompress(gz1).decode("utf-8"))["scene"]


@pytest.mark.integration
def test_heatmap_analyze_endpoint_gzip_negotiation() -> None:
    with _running_bridge() as (_server, base_url):
        board_token = _inspect_demo(base_url)
        req_body = json.dumps(
            {"board_token": board_token, "include_thermal": False}
        ).encode("utf-8")

        s_raw, h_raw, b_raw = _http_raw(
            f"{base_url}/api/v1/analyze",
            method="POST",
            body=req_body,
            headers={"Content-Type": "application/json"},
        )
        assert s_raw == 200
        assert h_raw.get("Content-Encoding") is None
        assert h_raw.get("Vary") == "Origin, Accept-Encoding"

        s_gz, h_gz, b_gz = _http_raw(
            f"{base_url}/api/v1/analyze",
            method="POST",
            body=req_body,
            headers={
                "Content-Type": "application/json",
                "Accept-Encoding": "gzip",
            },
        )
        assert s_gz == 200
        assert h_gz.get("Content-Encoding") == "gzip"
        assert h_gz.get("Vary") == "Origin, Accept-Encoding"
        assert len(b_gz) < len(b_raw)

        decoded_raw = json.loads(b_raw.decode("utf-8"))
        decoded_gz = json.loads(gzip.decompress(b_gz).decode("utf-8"))
        assert decoded_gz["ok"] is True
        assert decoded_gz["heatmaps"] == decoded_raw["heatmaps"]


def test_send_html_gzip_negotiation() -> None:
    class _FakeHtmlHandler(bridge_handler._BridgeRequestHandler):
        def __init__(self, accept_encoding: str | None) -> None:
            self.headers = Message()
            if accept_encoding is not None:
                self.headers.add_header("Accept-Encoding", accept_encoding)
            self.wfile = io.BytesIO()
            self._sent_status: int | None = None
            self._sent_headers: list[tuple[str, str]] = []
            self._headers_buffer: list[bytes] = []
            self._body_consumed = True

        def send_response(self, code: int, message: str | None = None) -> None:
            self._sent_status = int(code)

        def send_header(self, keyword: str, value: str) -> None:
            self._sent_headers.append((keyword, value))

        def end_headers(self) -> None:
            return None

    large_html = "<html><body>" + ("<p>thermal comparison row</p>" * 80) + "</body></html>"
    small_html = "<html><body>ok</body></html>"

    # Large HTML with Accept-Encoding: gzip -> compressed
    h_gz = _FakeHtmlHandler("gzip")
    h_gz._send_html(HTTPStatus.OK, large_html)
    hdr_map = dict(h_gz._sent_headers)
    assert hdr_map["Content-Encoding"] == "gzip"
    assert hdr_map["Vary"] == "Origin, Accept-Encoding"
    assert int(hdr_map["Content-Length"]) == len(h_gz.wfile.getvalue())
    assert gzip.decompress(h_gz.wfile.getvalue()).decode("utf-8") == large_html

    # Large HTML with gzip;q=0 -> uncompressed
    h_q0 = _FakeHtmlHandler("gzip;q=0")
    h_q0._send_html(HTTPStatus.OK, large_html)
    hdr_map_q0 = dict(h_q0._sent_headers)
    assert "Content-Encoding" not in hdr_map_q0
    assert hdr_map_q0["Vary"] == "Origin, Accept-Encoding"
    assert h_q0.wfile.getvalue().decode("utf-8") == large_html

    # Small HTML (<= 1024 bytes) with Accept-Encoding: gzip -> uncompressed
    h_small = _FakeHtmlHandler("gzip")
    h_small._send_html(HTTPStatus.OK, small_html)
    hdr_map_small = dict(h_small._sent_headers)
    assert "Content-Encoding" not in hdr_map_small
    assert hdr_map_small["Vary"] == "Origin, Accept-Encoding"
    assert h_small.wfile.getvalue().decode("utf-8") == small_html


@pytest.mark.integration
def test_cache_clear_evicts_scene_bytes_and_rebuilds_identically() -> None:
    with _running_bridge() as (server, base_url):
        board_token = _inspect_demo(base_url)
        entry = server.board_cache.get(board_token)
        assert entry is not None

        url = f"{base_url}/api/v1/board/scene?board_token={board_token}"
        s1, _, raw_before = _http_raw(url)
        s2, h_gz_before, gz_before = _http_raw(url, headers={"Accept-Encoding": "gzip"})
        s3, h_env_before, env_gz_before = _http_raw(
            url,
            headers={"X-EprjPhys-Envelope": "1", "Accept-Encoding": "gzip"},
        )
        assert s1 == s2 == s3 == 200
        assert h_gz_before.get("Content-Encoding") == "gzip"
        assert h_env_before.get("Content-Encoding") == "gzip"
        assert entry._scene is not None
        assert len(entry._scene_raw_bytes) == 2
        assert len(entry._scene_gzip_bytes) == 2

        # Default /api/v1/cache/clear keeps the parsed board (clear_boards=False)
        # while clearing derived scene byte caches, bundles, and patches.
        s_clr, _, clr_body = _http_raw(
            f"{base_url}/api/v1/cache/clear",
            method="POST",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert s_clr == 200
        clr_payload = json.loads(clr_body.decode("utf-8"))
        assert clr_payload["ok"] is True
        assert clr_payload["cleared_boards"] == 0
        assert server.board_cache.get(board_token) is entry
        assert entry._scene is None
        assert entry._scene_raw_bytes == {}
        assert entry._scene_gzip_bytes == {}
        assert entry.last_bundles == {}
        assert entry.last_patches == {}

        # Subsequent scene requests lazily rebuild identical payloads from entry.board.
        s4, _, raw_after = _http_raw(url)
        s5, h_gz_after, gz_after = _http_raw(url, headers={"Accept-Encoding": "gzip"})
        s6, h_env_after, env_gz_after = _http_raw(
            url,
            headers={"X-EprjPhys-Envelope": "1", "Accept-Encoding": "gzip"},
        )
        assert s4 == s5 == s6 == 200
        assert h_gz_after.get("Content-Encoding") == "gzip"
        assert h_env_after.get("Content-Encoding") == "gzip"
        assert entry._scene is not None
        assert len(entry._scene_raw_bytes) == 2
        assert len(entry._scene_gzip_bytes) == 2
        assert raw_after == raw_before
        assert gzip.decompress(gz_after) == gzip.decompress(gz_before)
        assert gzip.decompress(env_gz_after) == gzip.decompress(env_gz_before)


"""Shared HTTP bridge server helpers and fixtures for integration tests."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eprjphys.server.http_bridge import BridgeServer, create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@contextmanager
def running_bridge(cache_root: Path) -> Iterator[str]:
    """Start an isolated local HTTP bridge server and yield its base URL."""
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=cache_root / "_bridge_cache",
    )
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.01)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


@contextmanager
def _serve(server: BridgeServer) -> Iterator[tuple[BridgeServer, str]]:
    """Serve a caller-constructed ``BridgeServer`` on a background thread."""
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.01)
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
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def _post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    status, _, raw = _http(
        url,
        method="POST",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return status, json.loads(raw.decode("utf-8"))


def post_bridge_json(
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    """POST JSON to ``base_url + path`` and return ``(status, headers, json_body)``."""
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    payload_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
    status, hdrs, raw = _http(
        f"{base_url}{path}",
        method="POST",
        data=payload_bytes,
        headers=req_headers,
        timeout=30.0,
    )
    return status, hdrs, json.loads(raw.decode("utf-8"))


# 4-layer KiCad PCB containing:
# - VCC_3V3 narrow bottleneck trace on F.Cu (0.3 mm x 16 mm) between U1 and U2 -> widen_trace
# - CLK_100M single-ended high-speed net on F.Cu (microstrip)
# - USB_DP / USB_DM differential pair on F.Cu (edge-coupled with deliberate skew on USB_DM)
# - Unfilled GND zone on B.Cu -> triggers real parse_warnings entry
KICAD_V03_BOARD = """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.2) (epsilon_r 4.2))
      (layer "In1.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 2" (type "core") (thickness 1.06) (epsilon_r 4.5))
      (layer "In2.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2) (epsilon_r 4.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VCC_3V3")
  (net 2 "GND")
  (net 3 "CLK_100M")
  (net 4 "USB_DP")
  (net 5 "USB_DM")

  (footprint "Test:Pad_1x1" (layer "F.Cu") (at 2 5)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC_3V3"))
  )
  (footprint "Test:Pad_1x1" (layer "F.Cu") (at 18 5)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC_3V3"))
  )

  (segment (start 2 5) (end 18 5) (width 0.3) (layer "F.Cu") (net 1))
  (segment (start 2 10) (end 24 10) (width 0.35) (layer "F.Cu") (net 3))
  (segment (start 2 14) (end 20 14) (width 0.2) (layer "F.Cu") (net 4))
  (segment (start 2 14.35) (end 24 14.35) (width 0.2) (layer "F.Cu") (net 5))

  (zone (net 2) (net_name "GND") (layer "In1.Cu") (uuid "zone-gnd-in1")
    (polygon (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
    (filled_polygon (layer "In1.Cu")
      (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )
  (zone (net 2) (net_name "GND") (layer "B.Cu") (uuid "zone-gnd-unfilled")
    (polygon (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )

  (gr_line (start 0 0) (end 30 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 0) (end 30 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 20) (end 0 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 0 20) (end 0 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
)
"""

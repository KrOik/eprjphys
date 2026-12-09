"""Subprocess and in-process tests for the standalone JSON-RPC 2.0 MCP stdio server."""

from __future__ import annotations

import http.server
import io
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from eprjphys.mcp.server import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    dispatch_tool,
    reset_runtime_stores,
    run_analyze,
    run_bench,
    run_compare,
    run_doctor,
    run_draft_intent,
    run_intent_get,
    run_intent_set,
    run_patch,
    run_report,
    run_scan_rails,
    run_stdio_server,
    run_validate,
    run_what_if,
)
from eprjphys.mcp.stdio_framing import encode_content_length_frame, read_stdio_frame
from eprjphys.mcp.stdio_proxy import StdioMcpProxy, StdioProxyConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_connected_two_rail_eprj3(board_dir: Path) -> Path:
    """Create a connected 2-layer .eprj3 fixture with +3V3 and +5V rails for MCP stdio tests."""
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_pad.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")

    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_stdio","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"stdio_two_rail_board"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"+5V\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":33,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        # +3V3 rail: J1 -> U1 (narrower trace -> higher drop)
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l_3v3"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,"endX":1000,"endY":300,"width":24}|',
        '{"type":"LINE","ticket":71,"id":"l_3v3_bot"}||'
        '{"netName":"+3V3","layerId":2,"startX":100,"startY":300,"endX":1000,"endY":300,"width":40}|',
        '{"type":"VIA","ticket":72,"id":"v_3v3"}||'
        '{"netName":"+3V3","centerX":120,"centerY":300,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL"}|',
        # +5V rail: J2 -> U2 (wider trace -> lower drop)
        '{"type":"COMPONENT","ticket":56,"id":"c_j2"}||{"layerId":1,"x":100,"y":480,"angle":0}|',
        '{"type":"ATTR","ticket":57,"id":"a5"}||{"parentId":"c_j2","key":"Designator","value":"J2"}|',
        '{"type":"ATTR","ticket":58,"id":"a6"}||{"parentId":"c_j2","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":59,"id":"c_u2"}||{"layerId":1,"x":1000,"y":480,"angle":0}|',
        '{"type":"ATTR","ticket":62,"id":"a7"}||{"parentId":"c_u2","key":"Designator","value":"U2"}|',
        '{"type":"ATTR","ticket":63,"id":"a8"}||{"parentId":"c_u2","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":64,"id":"[\\"PAD_NET\\",\\"c_j2\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+5V"}|',
        '{"type":"PAD_NET","ticket":65,"id":"[\\"PAD_NET\\",\\"c_u2\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+5V"}|',
        '{"type":"LINE","ticket":73,"id":"l_5v"}||'
        '{"netName":"+5V","layerId":1,"startX":100,"startY":480,"endX":1000,"endY":480,"width":80}|',
        # High-speed crossing split GND pour
        '{"type":"LINE","ticket":74,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,240,0,240,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,240,650,240,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    src_dir = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    if extra:
        env.update(extra)
    return env


def _read_all_content_length_frames(raw_bytes: bytes) -> list[dict[str, Any]]:
    buf = io.BytesIO(raw_bytes)
    out: list[dict[str, Any]] = []
    while True:
        frame = read_stdio_frame(buf, mode="content-length")
        if frame is None:
            break
        assert frame.error_message is None, frame.error_message
        assert frame.framing == "content-length"
        assert frame.raw_text is not None
        out.append(json.loads(frame.raw_text))
    return out


# ---------------------------------------------------------------------------
# 1. Real subprocess NDJSON JSON-RPC 2.0 round-trip (`python -m eprjphys.mcp.server`)
# ---------------------------------------------------------------------------


def test_subprocess_mcp_stdio_ndjson_full_workflow_and_errors(tmp_path: Path) -> None:
    board_dir = _write_connected_two_rail_eprj3(tmp_path / "two_rail.eprj3")
    out_intent = tmp_path / "power-intent.yaml"
    out_html = tmp_path / "comparison.html"

    proc = subprocess.Popen(
        [sys.executable, "-m", "eprjphys.mcp.server", "--max-workers", "1"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_subprocess_env({"EPRJPHYS_MCP_OUTPUT_ROOT": str(tmp_path)}),
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    def _send(obj: dict[str, Any] | str) -> None:
        raw = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
        proc.stdin.write((raw + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _recv() -> dict[str, Any]:
        line = proc.stdout.readline()
        assert line, f"Unexpected EOF from MCP stdio server; stderr={proc.stderr.read().decode()}"
        return json.loads(line.decode("utf-8"))

    try:
        # 1. initialize
        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "clientInfo": {"name": "pytest-client", "version": "1.0"},
                    "capabilities": {},
                },
            }
        )
        init_resp = _recv()
        assert init_resp["jsonrpc"] == "2.0"
        assert init_resp["id"] == 1
        assert init_resp["result"]["protocolVersion"] == "2024-11-05"
        assert init_resp["result"]["serverInfo"]["name"] == "eprjphys"
        assert init_resp["result"]["capabilities"]["tools"]["listChanged"] is False
        assert "eprjphys_remedy_whatif" in init_resp["result"]["instructions"]

        # 2. notifications/initialized (no response expected) + ping
        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        ping_resp = _recv()
        assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

        # 3. tools/list (semantic tools present, raw tools hidden by default)
        _send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        list_resp = _recv()
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        expected_semantic = {
            "eprjphys_kit_preflight",
            "eprjphys_kit_calibrate",
            "eprjphys_board_sanity",
            "eprjphys_intent_draft",
            "eprjphys_power_solve",
            "eprjphys_remedy_propose",
            "eprjphys_power_heatmap",
            "eprjphys_power_triage",
            "eprjphys_remedy_whatif",
            "eprjphys_remedy_outcome",
            "eprjphys_intent_glance",
            "eprjphys_intent_amend",
            "eprjphys_xref_slice",
            "eprjphys_xref_decode",
            "eprjphys_macro_launch",
            "eprjphys_macro_recover",
            "eprjphys_engine_metrics",
        }
        assert expected_semantic.issubset(tool_names)
        assert "eprjphys_unsafe_edaapi" not in tool_names
        assert "eprjphys_unsafe_kernel" not in tool_names

        # 4. tools/call: eprjphys_kit_preflight
        _send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "eprjphys_kit_preflight", "arguments": {}},
            }
        )
        doc_resp = _recv()
        assert doc_resp["result"]["isError"] is False
        assert doc_resp["result"]["structuredContent"]["ok"] is True

        # 5. tools/call: eprjphys_power_triage on connected two-rail board
        _send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_power_triage",
                    "arguments": {"board_path": str(board_dir), "dx_mm": 0.5},
                },
            }
        )
        scan_resp = _recv()
        scan_sc = scan_resp["result"]["structuredContent"]
        assert scan_sc["ok"] is True
        assert scan_sc["scanned_count"] == 2
        assert scan_sc["rails"][0]["net"] == "+3V3"
        assert scan_sc["rails"][0]["rank"] == 1
        board_ref = scan_sc["board_ref"]
        assert board_ref.startswith("c_")

        # 6. tools/call: eprjphys_remedy_propose using board_ref handle
        _send(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_remedy_propose",
                    "arguments": {
                        "board_ref": board_ref,
                        "net": "+3V3",
                        "dx_mm": 0.5,
                        "skip_return_path": True,
                    },
                },
            }
        )
        patch_resp = _recv()
        patch_sc = patch_resp["result"]["structuredContent"]
        assert patch_sc["ok"] is True
        assert patch_sc["dry_run"] is True

        # 7. tools/call: eprjphys_remedy_whatif injecting a parallel via near load U1 reduces drop
        _send(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_remedy_whatif",
                    "arguments": {
                        "board_ref": board_ref,
                        "net": "+3V3",
                        "dx_mm": 0.5,
                        "candidate_vias": [{"x_mm": 25.0, "y_mm": 7.62, "drill_mm": 0.3}],
                    },
                },
            }
        )
        wi_resp = _recv()
        wi_sc = wi_resp["result"]["structuredContent"]
        assert wi_sc["ok"] is True
        assert wi_sc["injected_vias_count"] == 1
        assert wi_sc["after"]["max_drop_mv"] < wi_sc["before"]["max_drop_mv"]
        assert wi_sc["delta"]["max_drop_mv"] < 0.0

        # 8. tools/call: eprjphys_intent_glance -> eprjphys_intent_amend -> read back
        _send(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_intent_glance",
                    "arguments": {"board_ref": board_ref},
                },
            }
        )
        ig_resp = _recv()
        ig_sc = ig_resp["result"]["structuredContent"]
        assert ig_sc["ok"] is True
        assert ig_sc["source"] == "draft"
        assert "intent" in ig_sc

        intent_payload = dict(ig_sc["intent"])
        intent_payload["devices"] = [{"refdes": "U1", "dissipation_w": 1.25, "confirmed": True}]
        _send(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_intent_amend",
                    "arguments": {
                        "output_yaml": str(out_intent),
                        "intent": intent_payload,
                    },
                },
            }
        )
        is_resp = _recv()
        is_sc = is_resp["result"]["structuredContent"]
        assert is_sc["ok"] is True
        assert out_intent.is_file()
        assert is_sc["devices_count"] == 1

        # 9. tools/call: eprjphys_remedy_outcome + offline HTML comparison report
        _send(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_remedy_outcome",
                    "arguments": {
                        "before_board_path": str(board_dir),
                        "after_board_path": str(board_dir),
                        "net": "+3V3",
                        "dx_mm": 0.5,
                        "skip_return_path": True,
                        "output_html": str(out_html),
                    },
                },
            }
        )
        cmp_resp = _recv()
        cmp_sc = cmp_resp["result"]["structuredContent"]
        assert cmp_sc["ok"] is True
        assert cmp_sc["delta"]["max_drop_mv"] == 0.0
        assert out_html.is_file()

        # 10. Proper JSON-RPC 2.0 error responses
        _send("{broken-json")
        err_parse = _recv()
        assert err_parse["error"]["code"] == JSONRPC_PARSE_ERROR

        _send({"jsonrpc": "1.0", "id": 11, "method": "ping"})
        err_ver = _recv()
        assert err_ver["id"] == 11
        assert err_ver["error"]["code"] == JSONRPC_INVALID_REQUEST

        _send({"jsonrpc": "2.0", "id": 12, "method": "no/such/method"})
        err_meth = _recv()
        assert err_meth["id"] == 12
        assert err_meth["error"]["code"] == JSONRPC_METHOD_NOT_FOUND

        _send(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "eprjphys_unsafe_edaapi", "arguments": {"api_path": "eda.x"}},
            }
        )
        err_raw = _recv()
        assert err_raw["id"] == 13
        assert err_raw["error"]["code"] == JSONRPC_INVALID_PARAMS
        assert err_raw["error"]["data"]["executed"] is False
    finally:
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        stderr_text = proc.stderr.read().decode("utf-8", errors="replace")
        assert rc == 0, f"Expected clean exit 0, got {rc}; stderr={stderr_text}"


# ---------------------------------------------------------------------------
# 2. Real subprocess Content-Length framed MCP stdio round-trip
# ---------------------------------------------------------------------------


def test_subprocess_mcp_stdio_content_length_framing() -> None:
    # Include an optional Content-Type header + UTF-8 multibyte text to test byte-exact framing.
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": "init-cl",
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "clientInfo": {"name": "客户端-utf8", "version": "1.0"},
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    init_frame = (
        f"Content-Length: {len(init_body)}\r\n"
        "Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        "\r\n"
    ).encode("ascii") + init_body

    payload = b"".join(
        [
            init_frame,
            encode_content_length_frame(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ),
            encode_content_length_frame({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            encode_content_length_frame({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            encode_content_length_frame(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "eprjphys_kit_preflight", "arguments": {}},
                }
            ),
        ]
    )

    proc = subprocess.run(
        [sys.executable, "-m", "eprjphys.mcp.server", "--max-workers", "1"],
        input=payload,
        capture_output=True,
        env=_subprocess_env(),
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    assert proc.stdout.startswith(b"Content-Length:")

    responses = _read_all_content_length_frames(proc.stdout)
    assert len(responses) == 4
    by_id = {r["id"]: r for r in responses}
    assert by_id["init-cl"]["result"]["serverInfo"]["name"] == "eprjphys"
    assert by_id[2]["result"] == {}
    assert any(t["name"] == "eprjphys_power_solve" for t in by_id[3]["result"]["tools"])
    assert by_id[4]["result"]["structuredContent"]["ok"] is True


# ---------------------------------------------------------------------------
# 3. In-process run_stdio_server: concurrency, expose_raw, framing edge cases
# ---------------------------------------------------------------------------


def test_run_stdio_server_concurrent_non_blocking_and_expose_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eprjphys.mcp.server as server_mod

    reset_runtime_stores()
    slow_entered = threading.Event()
    release_slow = threading.Event()
    original_dispatch = server_mod.dispatch_tool

    def _patched_dispatch(name: str, arguments: dict[str, Any] | None = None, **kw: Any) -> Any:
        if name == "eprjphys_kit_preflight":
            slow_entered.set()
            release_slow.wait(timeout=3.0)
        return original_dispatch(name, arguments, **kw)

    monkeypatch.setattr(server_mod, "dispatch_tool", _patched_dispatch)

    # First request blocks on doctor; second request is ping which unblocks it via custom hook.
    original_handle = server_mod.handle_jsonrpc_request

    def _patched_handle(msg: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        if isinstance(msg, dict) and msg.get("method") == "ping":
            slow_entered.wait(timeout=2.0)
            release_slow.set()
        return original_handle(msg, *args, **kwargs)

    monkeypatch.setattr(server_mod, "handle_jsonrpc_request", _patched_handle)

    in_text = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "eprjphys_kit_preflight", "arguments": {}},
            }
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        + "\n"
    )
    out_buf = io.StringIO()
    rc = run_stdio_server(
        stdin=io.StringIO(in_text),
        stdout=out_buf,
        expose_raw=True,
        max_workers=4,
    )
    assert rc == 0
    replies = {
        r["id"]: r for r in (json.loads(line) for line in out_buf.getvalue().splitlines() if line)
    }
    assert replies[1]["result"]["structuredContent"]["ok"] is True
    assert replies[2]["result"] == {}
    tool_names = {t["name"] for t in replies[3]["result"]["tools"]}
    assert "eprjphys_unsafe_edaapi" in tool_names


def test_run_stdio_server_malformed_content_length_returns_parse_error() -> None:
    bad_input = io.BytesIO(b"Content-Length: notanumber\r\n\r\n{}")
    out_buf = io.BytesIO()
    rc = run_stdio_server(stdin=bad_input, stdout=out_buf, framing="auto", max_workers=1)
    assert rc == 0
    frames = _read_all_content_length_frames(out_buf.getvalue())
    assert len(frames) == 1
    assert frames[0]["error"]["code"] == JSONRPC_PARSE_ERROR


# ---------------------------------------------------------------------------
# 4. StdioMcpProxy Content-Length framing support
# ---------------------------------------------------------------------------


def test_stdio_proxy_supports_content_length_framing() -> None:
    from eprjphys.mcp.server import handle_jsonrpc_request

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            resp = handle_jsonrpc_request(req, expose_raw=False)
            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        proxy = StdioMcpProxy(
            config=StdioProxyConfig(host="127.0.0.1", port=port, auto_start=False)
        )
        in_bytes = io.BytesIO(
            encode_content_length_frame({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            + encode_content_length_frame({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        )
        out_bytes = io.BytesIO()
        assert proxy.serve(stdin=in_bytes, stdout=out_bytes) == 0
        frames = _read_all_content_length_frames(out_bytes.getvalue())
        by_id = {f["id"]: f for f in frames}
        assert by_id[1]["result"] == {}
        assert any(t["name"] == "eprjphys_power_triage" for t in by_id[2]["result"]["tools"])
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 5. eprjphys.pipeline delegation verification (merge contract with @arch)
# ---------------------------------------------------------------------------


def test_mcp_runners_delegate_to_eprjphys_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    fake_pipeline = types.ModuleType("eprjphys.pipeline")

    class _ToDictObj:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def to_dict(self) -> dict[str, Any]:
            return dict(self._payload)

    def _record(name: str, ret: Any) -> Any:
        def _fn(*args: Any, **kwargs: Any) -> Any:
            calls.append((name, {"args": args, "kwargs": kwargs}))
            return ret

        return _fn

    fake_pipeline.run_doctor = _record("run_doctor", {"version": "0.1.0", "from": "pipeline"})  # type: ignore[attr-defined]
    fake_pipeline.run_bench = _record("run_bench", {"benchmark": "mock", "from": "pipeline"})  # type: ignore[attr-defined]
    fake_pipeline.run_validate = _record("run_validate", {"board_name": "b", "valid_parse": True})  # type: ignore[attr-defined]
    fake_pipeline.run_draft_intent = _record("run_draft_intent", {"rails_drafted": 1})  # type: ignore[attr-defined]
    fake_pipeline.run_analyze = _record("run_analyze", {"board_name": "b", "target_net": "+3V3"})  # type: ignore[attr-defined]
    fake_pipeline.run_report = _record("run_report", {"board_name": "b", "target_net": "+3V3"})  # type: ignore[attr-defined]
    fake_pipeline.run_patch = _record(  # type: ignore[attr-defined]
        "run_patch",
        {"board_name": "b", "target_net": "+3V3", "patches": []},
    )
    fake_pipeline.scan_all_rails = _record(  # type: ignore[attr-defined]
        "scan_all_rails",
        _ToDictObj({"board_name": "b", "scanned_count": 1, "rails": []}),
    )
    fake_pipeline.run_what_if = _record(  # type: ignore[attr-defined]
        "run_what_if",
        _ToDictObj({"board_name": "b", "target_net": "+3V3", "injected_vias_count": 1}),
    )

    from eprjphys.core.intent import PowerIntent

    fake_intent = PowerIntent(ground_nets=["GND"])
    fake_pipeline.load_or_draft_intent = _record("load_or_draft_intent", (fake_intent, "file"))  # type: ignore[attr-defined]
    fake_pipeline.save_intent = _record("save_intent", fake_intent)  # type: ignore[attr-defined]
    fake_pipeline.run_board_analysis = _record(  # type: ignore[attr-defined]
        "run_board_analysis",
        types.SimpleNamespace(
            board=types.SimpleNamespace(name="b"),
            target_net="+3V3",
            source_refs=["J1"],
            sink_refs=["U1"],
            voltage_v=3.3,
            current_a=1.0,
        ),
    )
    fake_pipeline.run_recheck = _record(  # type: ignore[attr-defined]
        "run_recheck",
        _ToDictObj({"before": {}, "after": {}, "delta": {}}),
    )

    import eprjphys

    monkeypatch.setitem(sys.modules, "eprjphys.pipeline", fake_pipeline)
    monkeypatch.setattr(eprjphys, "pipeline", fake_pipeline, raising=False)

    assert run_doctor()["from"] == "pipeline"
    assert run_bench()["from"] == "pipeline"
    assert run_validate(tmp_path / "b.eprj3")["valid_parse"] is True
    assert run_draft_intent(tmp_path / "b.eprj3", tmp_path / "out.yaml")["rails_drafted"] == 1
    assert (
        run_analyze(
            tmp_path / "b.eprj3",
            include_loop_gnd=True,
            roi_zoom=True,
            sink_currents={"U1": 1.5},
        )["target_net"]
        == "+3V3"
    )
    assert run_report(tmp_path / "b.eprj3", tmp_path / "r.html")["target_net"] == "+3V3"
    assert run_patch(tmp_path / "b.eprj3", apply=True)["target_net"] == "+3V3"
    assert run_scan_rails(tmp_path / "b.eprj3")["scanned_count"] == 1
    wi_out = run_what_if(tmp_path / "b.eprj3", [{"x_mm": 1.0, "y_mm": 2.0}])
    assert wi_out["injected_vias_count"] == 1
    assert run_intent_get(intent_path=tmp_path / "i.yaml")["source"] == "file"
    assert run_intent_set({"ground_nets": ["GND"]}, tmp_path / "i.yaml")["rails_count"] == 0
    assert run_compare(tmp_path / "before.eprj3", tmp_path / "after.eprj3")["target_net"] == "+3V3"

    # Also verify dispatch_tool forwards Phase 3 kwargs into pipeline.run_analyze
    res = dispatch_tool(
        "eprjphys_power_solve",
        {
            "board_path": str(tmp_path / "b.eprj3"),
            "include_loop_gnd": True,
            "roi_zoom": True,
            "sink_currents": {"U1": 1.5},
            "device_powers_w": {"U1": 2.0},
        },
    )
    assert res["ok"] is True

    called_names = [name for name, _ in calls]
    for expected in (
        "run_doctor",
        "run_bench",
        "run_validate",
        "run_draft_intent",
        "run_analyze",
        "run_report",
        "run_patch",
        "scan_all_rails",
        "run_what_if",
        "load_or_draft_intent",
        "save_intent",
        "run_recheck",
    ):
        assert expected in called_names

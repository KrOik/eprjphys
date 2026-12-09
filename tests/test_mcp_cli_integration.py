"""Integration tests for Wave 2 MCP protocol stack, CLI commands, and architecture boundaries."""

from __future__ import annotations

import ast
import http.server
import io
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from eprjphys.cli.main import _create_bridge_server, _pick_default_rail
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import pick_default_rail
from eprjphys.core.observability import TimingCollector
from eprjphys.mcp.server import (
    TOOL_MANIFEST,
    dispatch_tool,
    get_tool_registry,
    handle_jsonrpc_request,
    reset_runtime_stores,
)
from eprjphys.mcp.stdio_proxy import StdioMcpProxy, StdioProxyConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_mini_eprj3(board_dir: Path) -> Path:
    """Create a tiny connected 2-layer .eprj3 fixture for MCP/CLI integration tests."""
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
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_int","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"mcp_cli_int_board"}|',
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
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":60}|',
        '{"type":"LINE","ticket":71,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        '"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,600,0,600,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,600,650,600,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_mcp_has_no_cli_imports_and_pick_default_rail_reused() -> None:
    for rel in ("src/eprjphys/mcp/server.py", "src/eprjphys/mcp/__init__.py"):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("eprjphys.cli")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("eprjphys.cli")
    assert _pick_default_rail is pick_default_rail
    assert len(TOOL_MANIFEST) == 7


def test_jsonrpc_lifecycle_progressive_exposure_and_policy_guard() -> None:
    reset_runtime_stores()

    init = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }
    )
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "eprjphys"
    assert "eprjphys_xref_slice" in init["result"]["instructions"]

    assert (
        handle_jsonrpc_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    )

    pong = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert pong == {"jsonrpc": "2.0", "id": 2, "result": {}}

    # Progressive exposure: default hides raw tools.
    listed_default = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert listed_default is not None
    names_default = {t["name"] for t in listed_default["result"]["tools"]}
    assert "eprjphys_xref_slice" in names_default
    assert "eprjphys_xref_decode" in names_default
    assert "eprjphys_macro_launch" in names_default
    assert "eprjphys_macro_recover" in names_default
    assert "eprjphys_engine_metrics" in names_default
    assert "eprjphys_unsafe_edaapi" not in names_default
    assert "eprjphys_unsafe_kernel" not in names_default

    # Hidden raw tool rejected before execution with JSON-RPC -32602.
    blocked_raw = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "eprjphys_unsafe_edaapi",
                "arguments": {"api_path": "eda.pcb_document.getInfo"},
            },
        },
        expose_raw=False,
    )
    assert blocked_raw is not None
    assert blocked_raw["error"]["code"] == -32602
    assert blocked_raw["error"]["data"]["executed"] is False
    assert blocked_raw["error"]["data"]["error_code"] == "RAW_TOOL_DISABLED"

    # With expose_raw=True, raw tools appear and ApiInvokePolicy enforces invariants.
    listed_raw = handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, expose_raw=True
    )
    assert listed_raw is not None
    names_raw = {t["name"] for t in listed_raw["result"]["tools"]}
    assert "eprjphys_unsafe_edaapi" in names_raw
    assert "eprjphys_unsafe_kernel" in names_raw

    # Policy blocks direct copper creation.
    denied_call = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "eprjphys_unsafe_edaapi",
                "arguments": {"api_path": "eda.pcb_primitivevia.create", "kwargs": {"x": 10}},
            },
        },
        expose_raw=True,
    )
    assert denied_call is not None
    assert denied_call["result"]["isError"] is True
    sc = denied_call["result"]["structuredContent"]
    assert sc["ok"] is False
    assert sc["error_code"] == "PROTECTED_COPPER_API"
    assert sc["retry_safe"] is False
    assert sc["executed"] is False
    assert sc["recommended_tool"] == "eprjphys_remedy_propose"

    # Policy blocks geometry key mutation on raw modify, allows metadata-only modify.
    denied_geom = dispatch_tool(
        "eprjphys_unsafe_edaapi",
        {"api_path": "eda.pcb_primitivecomponent.modify", "kwargs": {"x": 20.0}},
        expose_raw=True,
    )
    assert denied_geom["ok"] is False
    assert denied_geom["error_code"] == "PROTECTED_GEOMETRY_MUTATION"

    allowed_meta = dispatch_tool(
        "eprjphys_unsafe_edaapi",
        {"api_path": "eda.pcb_primitivecomponent.modify", "kwargs": {"designator": "R1"}},
        expose_raw=True,
    )
    assert allowed_meta["ok"] is True
    assert allowed_meta["policy_allowed"] is True

    # Raw solver plugin invoke works when expose_raw=True.
    solver_raw = dispatch_tool(
        "eprjphys_unsafe_kernel",
        {
            "plugin_id": "return_path",
            "action": "scan_board",
            "payload": {
                "board": {
                    "name": "empty_test",
                    "stackup": [],
                    "polygons": [],
                    "traces": [],
                    "vias": [],
                    "pads": [],
                    "components": [],
                    "keepouts": [],
                }
            },
        },
        expose_raw=True,
    )
    assert solver_raw["ok"] is True
    assert solver_raw["plugin_id"] == "return_path"


def test_response_store_compaction_short_handles_and_diagnostics(tmp_path: Path) -> None:
    reset_runtime_stores()
    fixture = _write_mini_eprj3(tmp_path / "int_board.eprj3")

    # 1. Analyze mints a short c_<10hex> board_ref handle; low threshold triggers ResponseStore.
    compact = dispatch_tool(
        "eprjphys_power_solve",
        {
            "board_path": str(fixture),
            "net": "+3V3",
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
        compact_threshold_bytes=120,
    )
    assert compact["ok"] is True
    assert compact["truncated"] is True
    assert compact["result_ref"].startswith("res_")
    assert compact["board_ref"].startswith("c_")
    assert "eprjphys_xref_slice" in compact["next_action"]

    # 2. Read stored payload via eprjphys_xref_slice (path + search).
    read_net = dispatch_tool(
        "eprjphys_xref_slice",
        {"result_ref": compact["result_ref"], "path": "target_net"},
    )
    assert read_net["ok"] is True
    assert read_net["value"] == "+3V3"

    search_res = dispatch_tool(
        "eprjphys_xref_slice",
        {"result_ref": compact["result_ref"], "search": "USB_DP"},
    )
    assert search_res["ok"] is True
    assert search_res["total_matches"] >= 1

    # 3. Full detail bypasses compaction.
    full = dispatch_tool(
        "eprjphys_power_solve",
        {
            "board_ref": compact["board_ref"],
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
            "response_detail": "full",
        },
        compact_threshold_bytes=120,
    )
    assert full["ok"] is True
    assert "truncated" not in full
    assert full["target_net"] == "+3V3"

    # 4. Propose patch via board_ref mints short p_<10hex> patch_ref handles.
    patched = dispatch_tool(
        "eprjphys_remedy_propose",
        {
            "board_ref": compact["board_ref"],
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
    )
    assert patched["ok"] is True
    assert patched["proposed_count"] >= 1
    assert patched["patch_ref"].startswith("p_")

    resolved_patch = dispatch_tool("eprjphys_xref_decode", {"handle": patched["patch_ref"]})
    assert resolved_patch["ok"] is True
    assert resolved_patch["prefix"] == "p"
    assert resolved_patch["metadata"]["patch_id"]

    # 5. Conflicting explicit net with board_ref raises structured HANDLE_CONFLICT envelope.
    conflict = dispatch_tool(
        "eprjphys_power_solve",
        {"board_ref": compact["board_ref"], "net": "GND"},
    )
    assert conflict["ok"] is False
    assert conflict["error_code"] == "HANDLE_CONFLICT"
    assert conflict["retry_safe"] is False
    assert conflict["phase"] == "handle_resolution"
    assert conflict["next_action"]

    # 6. Zero-PII diagnostics exposes redacted ExecutionHistory + TimingCollector aggregate.
    diag = dispatch_tool("eprjphys_engine_metrics", {"limit": 10})
    assert diag["ok"] is True
    assert len(diag["history"]) >= 4
    assert diag["timing_summary"]["schema_version"] == 1
    assert diag["timing_summary"]["total_requests"] >= 4
    history_blob = json.dumps(diag["history"])
    assert str(fixture) not in history_blob


def test_mcp_and_cli_dag_plan_run_and_resume(tmp_path: Path, capsys: Any) -> None:
    reset_runtime_stores()
    fixture = _write_mini_eprj3(tmp_path / "plan_board.eprj3")

    plan_spec = {
        "plan_id": "verify_and_analyze",
        "steps": [
            {
                "id": "val",
                "tool": "eprjphys_board_sanity",
                "arguments": {"board_path": str(fixture)},
            },
            {
                "id": "ana",
                "tool": "eprjphys_power_solve",
                "arguments": {
                    "board_ref": "${steps.val.board_ref}",
                    "net": "+3V3",
                    "source_refs": ["J1"],
                    "sink_refs": ["U1"],
                    "current_a": 2.0,
                    "dx_mm": 0.5,
                },
            },
        ],
    }

    log_mcp = tmp_path / "mcp_plan.jsonl"
    mcp_res = dispatch_tool(
        "eprjphys_macro_launch",
        {"plan": plan_spec, "log_path": str(log_mcp)},
        allowed_output_roots=(tmp_path,),
    )
    assert mcp_res["ok"] is True
    assert mcp_res["status"] == "completed"
    assert mcp_res["order"] == ["val", "ana"]
    assert log_mcp.is_file()

    # CLI `eprjphys plan run` and `eprjphys plan resume`
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan_spec), encoding="utf-8")
    log_cli = tmp_path / "cli_plan.jsonl"
    assert cli_main(["macro", "launch", str(plan_file), "--log", str(log_cli)]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "completed"
    assert log_cli.is_file()

    # Non-retryable failure (e.g. FILE_NOT_FOUND) refuses auto-replay on resume.
    missing_board = tmp_path / "missing_first.eprj3"
    non_retryable_plan = {
        "plan_id": "non_retryable_demo",
        "steps": [
            {"id": "doc", "tool": "eprjphys_kit_preflight", "arguments": {}},
            {
                "id": "val",
                "tool": "eprjphys_board_sanity",
                "arguments": {"board_path": str(missing_board)},
                "depends_on": ["doc"],
            },
        ],
    }
    nr_file = tmp_path / "non_retryable.json"
    nr_file.write_text(json.dumps(non_retryable_plan), encoding="utf-8")
    nr_log = tmp_path / "non_retryable.jsonl"
    assert cli_main(["macro", "launch", str(nr_file), "--log", str(nr_log)]) == 1
    first_run = json.loads(capsys.readouterr().out)
    assert first_run["status"] == "failed"
    assert first_run["steps"]["doc"]["status"] == "succeeded"
    assert first_run["steps"]["val"]["status"] == "failed"
    assert first_run["steps"]["val"]["retry_safe"] is False

    refused = dispatch_tool("eprjphys_macro_recover", {"log_path": str(nr_log)})
    assert refused["ok"] is False
    assert refused["error_code"] == "PLAN_RECONCILE_REQUIRED"

    # Transient retry_safe=True failure resumes cleanly via CLI without re-running succeeded steps.
    retry_log = tmp_path / "retryable.jsonl"
    retry_events = [
        {
            "event": "plan_started",
            "version": 1,
            "run_id": "run-retry-1",
            "plan_id": "retry_demo",
            "plan_hash": first_run["plan_hash"],
            "plan": {
                "plan_id": "retry_demo",
                "steps": [
                    {
                        "id": "doc",
                        "tool": "eprjphys_kit_preflight",
                        "arguments": {},
                        "read_only": True,
                    },
                    {
                        "id": "val",
                        "tool": "eprjphys_board_sanity",
                        "arguments": {"board_path": str(fixture)},
                        "depends_on": ["doc"],
                        "read_only": True,
                    },
                ],
            },
            "timestamp": "2026-01-01T00:00:00Z",
        },
        {
            "event": "step_finished",
            "run_id": "run-retry-1",
            "step_id": "doc",
            "status": "succeeded",
            "retry_safe": True,
            "result": {"ok": True, "cached": True},
            "timestamp": "2026-01-01T00:00:01Z",
        },
        {
            "event": "step_finished",
            "run_id": "run-retry-1",
            "step_id": "val",
            "status": "failed",
            "retry_safe": True,
            "error": "Transient bridge offline",
            "error_code": "BRIDGE_OFFLINE",
            "result": None,
            "timestamp": "2026-01-01T00:00:02Z",
        },
        {
            "event": "plan_finished",
            "run_id": "run-retry-1",
            "plan_id": "retry_demo",
            "status": "failed",
            "timestamp": "2026-01-01T00:00:02Z",
        },
    ]
    from eprjphys.mcp.design_plan import compile_plan

    compiled_retry = compile_plan(retry_events[0]["plan"])
    retry_events[0]["plan_hash"] = compiled_retry.plan_hash
    retry_log.write_text(
        "\n".join(json.dumps(ev, separators=(",", ":")) for ev in retry_events) + "\n",
        encoding="utf-8",
    )
    assert cli_main(["macro", "recover", str(retry_log)]) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["status"] == "completed"
    assert resumed["steps"]["doc"]["result"] == {"ok": True, "cached": True}
    assert resumed["steps"]["val"]["status"] == "succeeded"


def test_cli_daemon_stdio_proxy_timing_diff_and_bridge_hook(
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. `eprjphys daemon status` against an unbound loopback port reports offline.
    free_port = _free_loopback_port()
    assert cli_main(["engine", "vitals", "--host", "127.0.0.1", "--port", str(free_port)]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["state"] == "offline"
    assert st["port"] == free_port

    # 2. `eprjphys timing-diff` aggregate + `--compare --table`.
    base_file = tmp_path / "base.jsonl"
    curr_file = tmp_path / "curr.jsonl"
    c1 = TimingCollector(request_id="req-1", path="mcp/eprjphys_power_solve")
    with c1.span("solve"):
        pass
    base_file.write_text(c1.to_jsonl() + "\n", encoding="utf-8")

    c2 = TimingCollector(request_id="req-2", path="mcp/eprjphys_power_solve")
    with c2.span("solve"):
        pass
    curr_file.write_text(c2.to_jsonl() + "\n", encoding="utf-8")

    assert cli_main(["kit", "durations", str(base_file)]) == 0
    agg = json.loads(capsys.readouterr().out)
    assert agg["total_requests"] == 1

    compare_argv = ["kit", "durations", "--compare", str(base_file), str(curr_file), "--table"]
    assert cli_main(compare_argv) == 0
    table_out = capsys.readouterr().out
    assert "| Bucket |" in table_out

    # 3. End-to-end stdio proxy forwarding to a live loopback /mcp handler.
    class _McpHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            req = json.loads(raw.decode("utf-8"))
            resp = handle_jsonrpc_request(req, expose_raw=False)
            if resp is None:
                self.send_response(204)
                self.end_headers()
                return
            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _McpHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        proxy = StdioMcpProxy(
            config=StdioProxyConfig(
                host="127.0.0.1",
                port=port,
                auto_start=False,
                expose_raw=False,
                raw_tool_names=get_tool_registry().raw_tool_names(),
            )
        )
        in_buf = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"})
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "eprjphys_kit_preflight", "arguments": {}},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "eprjphys_unsafe_edaapi", "arguments": {"api_path": "x"}},
                }
            )
            + "\n"
        )
        out_buf = io.StringIO()
        assert proxy.serve(stdin=in_buf, stdout=out_buf) == 0
        responses = {
            item["id"]: item
            for item in (json.loads(line) for line in out_buf.getvalue().splitlines() if line)
        }
        assert responses[10]["result"] == {}
        assert responses[11]["result"]["structuredContent"]["ok"] is True
        assert responses[12]["error"]["code"] == -32602
        assert responses[12]["error"]["data"]["forwarded"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()

    # 4. Verify CLI `mcp stdio` delegates to StdioMcpProxy.serve.
    called: dict[str, Any] = {}

    def _fake_serve(self: StdioMcpProxy, stdin: Any = None, stdout: Any = None) -> int:
        called["host"] = self.config.host
        called["port"] = self.config.port
        called["auto_start"] = self.config.auto_start
        called["expose_raw"] = self.config.expose_raw
        return 0

    monkeypatch.setattr(StdioMcpProxy, "serve", _fake_serve)
    assert (
        cli_main(
            [
                "engine", "tunnel",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--expose-raw",
                "--no-auto-start",
            ]
        )
        == 0
    )
    assert called == {"host": "127.0.0.1", "port": port, "auto_start": False, "expose_raw": True}

    # 5. Verify _create_bridge_server cleanly constructs BridgeServer (forwarding mcp_handler).
    srv = _create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    try:
        assert srv.server_address[1] > 0
    finally:
        srv.server_close()

    # Also verify _create_bridge_server forwards mcp_handler when create_bridge_server accepts it.
    import eprjphys.server.http_bridge as hb

    captured_bridge_kwargs: dict[str, Any] = {}

    def _fake_factory(
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        quiet: bool = False,
        mcp_handler: Any = None,
        ota_root: Path | None = None,
    ) -> str:
        captured_bridge_kwargs.update(
            host=host,
            port=port,
            quiet=quiet,
            mcp_handler=mcp_handler,
            ota_root=ota_root,
        )
        return "fake-server"

    monkeypatch.setattr(hb, "create_bridge_server", _fake_factory)
    assert (
        _create_bridge_server(host="127.0.0.1", port=49620, quiet=True, ota_root=tmp_path)
        == "fake-server"
    )
    assert captured_bridge_kwargs["mcp_handler"] is handle_jsonrpc_request
    assert captured_bridge_kwargs["ota_root"] == tmp_path


def test_stdio_proxy_expose_raw_forwards_header_to_bridge_and_enforces_policy() -> None:
    reset_runtime_stores()
    srv = _create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Default StdioMcpProxy (expose_raw=False) hides & locally blocks both raw tools.
        proxy_safe = StdioMcpProxy(host="127.0.0.1", port=port, auto_start=False, expose_raw=False)
        safe_list = proxy_safe.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert safe_list is not None
        safe_names = {t["name"] for t in safe_list["result"]["tools"]}
        assert "eprjphys_unsafe_edaapi" not in safe_names
        assert "eprjphys_unsafe_kernel" not in safe_names

        for raw_name in ("eprjphys_unsafe_edaapi", "eprjphys_unsafe_kernel"):
            blocked = proxy_safe.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": raw_name, "arguments": {}},
                }
            )
            assert blocked is not None
            assert blocked["error"]["code"] == -32602
            assert blocked["error"]["data"]["error_code"] == "RAW_TOOL_DISABLED"
            assert blocked["error"]["data"]["forwarded"] is False

        # 2. StdioMcpProxy(expose_raw=True) forwards X-EprjPhys-Expose-Raw: 1 to live BridgeServer.
        proxy_raw = StdioMcpProxy(host="127.0.0.1", port=port, auto_start=False, expose_raw=True)
        raw_list = proxy_raw.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert raw_list is not None
        raw_names = {t["name"] for t in raw_list["result"]["tools"]}
        assert "eprjphys_unsafe_edaapi" in raw_names
        assert "eprjphys_unsafe_kernel" in raw_names

        # ApiInvokePolicy blocks protected geometry mutation via live proxy -> daemon /mcp.
        geom_denied = proxy_raw.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_unsafe_edaapi",
                    "arguments": {
                        "api_path": "eda.pcb_primitivecomponent.modify",
                        "kwargs": {"x": 12.5, "rotation": 90},
                    },
                },
            }
        )
        assert geom_denied is not None
        assert geom_denied["result"]["isError"] is True
        sc_denied = geom_denied["result"]["structuredContent"]
        assert sc_denied["ok"] is False
        assert sc_denied["error_code"] == "PROTECTED_GEOMETRY_MUTATION"
        assert sc_denied["recommended_tool"] == "eprjphys_remedy_propose"

        # ApiInvokePolicy allows metadata-only modify through the same live seam.
        meta_ok = proxy_raw.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "eprjphys_unsafe_edaapi",
                    "arguments": {
                        "api_path": "eda.pcb_primitivecomponent.modify",
                        "kwargs": {"designator": "U1", "comment": "LDO"},
                    },
                },
            }
        )
        assert meta_ok is not None
        assert meta_ok["result"]["isError"] is False
        assert meta_ok["result"]["structuredContent"]["ok"] is True
        assert meta_ok["result"]["structuredContent"]["policy_allowed"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def _write_two_ic_eprj3(board_dir: Path) -> Path:
    """Create a 2-layer .eprj3 board whose VCC_3V3 rail connects only two ICs (U1, U2)."""
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_ic"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_ic.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")

    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_2ic","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"two_ic_board"}|',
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
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"VCC_3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_u1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_ic"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u2"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u2","key":"Designator","value":"U2"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u2","key":"Footprint","value":"fp_ic"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"VCC_3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u2\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"VCC_3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"VCC_3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":20}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def test_two_ic_rail_board_ref_reuse_in_mcp_and_http_bridge(tmp_path: Path) -> None:
    import urllib.request

    reset_runtime_stores()
    board_dir = _write_two_ic_eprj3(tmp_path / "two_ic.eprj3")

    # 1. MCP eprjphys_power_solve without explicit net mints board_ref binding net="VCC_3V3".
    first = dispatch_tool(
        "eprjphys_power_solve",
        {"board_path": str(board_dir), "dx_mm": 0.5, "skip_return_path": True},
    )
    assert first["ok"] is True
    assert first["target_net"] == "VCC_3V3"
    assert first["source_refs"] == ["U1"]
    assert first["sink_refs"] == ["U2"]
    board_ref = first["board_ref"]
    assert board_ref.startswith("c_")

    # 2. Reusing that board_ref in eprjphys_power_solve must succeed (no empty sinks error).
    reused_analyze = dispatch_tool(
        "eprjphys_power_solve",
        {"board_ref": board_ref, "dx_mm": 0.5, "skip_return_path": True},
    )
    assert reused_analyze["ok"] is True
    assert reused_analyze["target_net"] == "VCC_3V3"
    assert reused_analyze["source_refs"] == ["U1"]
    assert reused_analyze["sink_refs"] == ["U2"]

    # 3. Reusing that board_ref in eprjphys_remedy_propose must also succeed.
    reused_patch = dispatch_tool(
        "eprjphys_remedy_propose",
        {"board_ref": board_ref, "dx_mm": 0.5},
    )
    assert reused_patch["ok"] is True
    assert reused_patch["target_net"] == "VCC_3V3"

    # 4. HTTP bridge /api/v1/analyze with explicit net="VCC_3V3" on the same 2-IC board.
    import base64
    import zipfile

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fpath in sorted(board_dir.rglob("*")):
            if fpath.is_file():
                zf.write(fpath, fpath.relative_to(board_dir).as_posix())
    epro2_b64 = base64.b64encode(zip_buf.getvalue()).decode("ascii")

    srv = _create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        inspect_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/inspect",
            data=json.dumps({"filename": "two_ic.epro2", "content_base64": epro2_b64}).encode(
                "utf-8"
            ),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with opener.open(inspect_req, timeout=10.0) as resp:
            inspected = json.loads(resp.read().decode("utf-8"))
        assert inspected["ok"] is True
        token = inspected["board_token"]

        analyze_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/analyze",
            data=json.dumps(
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "dx_mm": 0.5,
                    "skip_return_path": True,
                }
            ).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with opener.open(analyze_req, timeout=15.0) as resp:
            analyzed = json.loads(resp.read().decode("utf-8"))
        assert analyzed["ok"] is True
        assert analyzed["summary"]["net"] == "VCC_3V3"
        assert analyzed["summary"]["max_drop_mv"] > 0.0
    finally:
        srv.shutdown()
        srv.server_close()

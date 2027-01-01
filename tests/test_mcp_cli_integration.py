"""Integration tests for Clean-Slate MCP v2 protocol stack, CLI commands, and architecture."""

from __future__ import annotations

import ast
import importlib
import io
import json
import socket
import threading
import urllib.request
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from conftest import STANDARD_TOOL_NAMES, McpSyncTestClient, parse_call_tool_dict
from eprjphys.cli.main import _pick_default_rail
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import pick_default_rail
from eprjphys.core.observability import TimingCollector
from eprjphys.mcp.design_plan import compile_plan
from eprjphys.mcp.stdio_tunnel import run_stdio_tunnel_async
from eprjphys.naming import MCP_COMMANDS
from eprjphys.server.http_bridge import create_bridge_server
from test_mcp_hot_reload_and_progressive import _drive_interactive_ndjson

pytestmark = pytest.mark.integration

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
    mcp_files = [
        REPO_ROOT / "src" / "eprjphys" / "mcp" / "server.py",
        REPO_ROOT / "src" / "eprjphys" / "mcp" / "__init__.py",
        *(REPO_ROOT / "src" / "eprjphys" / "mcp" / "routers").glob("*.py"),
    ]
    for path in mcp_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("eprjphys.cli")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("eprjphys.cli")
    assert _pick_default_rail is pick_default_rail
    assert {tool.name for tool in McpSyncTestClient().list_tools()} == STANDARD_TOOL_NAMES


def test_mcp_v2_unsafe_gate_and_api_invoke_policy_guard() -> None:
    safe_client = McpSyncTestClient(enable_unsafe=False)
    names_default = {t.name for t in safe_client.list_tools()}
    assert names_default == STANDARD_TOOL_NAMES
    assert "eprjphys_plan_run" in names_default
    assert "eprjphys_plan_resume" in names_default
    assert "eprjphys_engine_metrics" in names_default
    assert "eprjphys_unsafe_check_eda_api" not in names_default
    assert "eprjphys_unsafe_run_solver" not in names_default

    # Hidden unsafe tool is rejected before execution with UNSAFE_TOOLSET_DISABLED.
    blocked_raw = safe_client.call_tool(
        "eprjphys_unsafe_check_eda_api",
        {"api_path": "eda.pcb_document.getInfo"},
    )
    assert blocked_raw.is_error is True
    blocked_payload = parse_call_tool_dict(blocked_raw)
    assert blocked_payload["ok"] is False
    assert blocked_payload["error_code"] == "UNSAFE_TOOLSET_DISABLED"

    # With enable_unsafe=True, unsafe tools appear and ApiInvokePolicy enforces invariants.
    unsafe_client = McpSyncTestClient(enable_unsafe=True)
    names_raw = {t.name for t in unsafe_client.list_tools()}
    assert names_raw == set(MCP_COMMANDS)
    assert "eprjphys_unsafe_check_eda_api" in names_raw
    assert "eprjphys_unsafe_run_solver" in names_raw

    # Policy blocks direct copper creation.
    denied_call = unsafe_client.call_tool(
        "eprjphys_unsafe_check_eda_api",
        {"api_path": "eda.pcb_primitivevia.create", "kwargs": {"x": 10}},
    )
    assert denied_call.is_error is True
    sc = parse_call_tool_dict(denied_call)
    assert sc["ok"] is False
    assert sc["error_code"] == "PROTECTED_COPPER_API"
    assert sc["retry_safe"] is False
    assert sc["details"]["recommended_tool"] == "eprjphys_patch_propose"

    # Policy blocks geometry key mutation on raw modify, allows metadata-only modify.
    denied_geom_res = unsafe_client.call_tool(
        "eprjphys_unsafe_check_eda_api",
        {"api_path": "eda.pcb_primitivecomponent.modify", "kwargs": {"x": 20.0}},
    )
    assert denied_geom_res.is_error is True
    denied_geom = parse_call_tool_dict(denied_geom_res)
    assert denied_geom["ok"] is False
    assert denied_geom["error_code"] == "PROTECTED_GEOMETRY_MUTATION"

    allowed_meta = unsafe_client.call_dict(
        "eprjphys_unsafe_check_eda_api",
        {"api_path": "eda.pcb_primitivecomponent.modify", "kwargs": {"designator": "R1"}},
    )
    assert allowed_meta["ok"] is True
    assert allowed_meta["policy_allowed"] is True

    # Raw solver plugin invoke works when enable_unsafe=True.
    solver_raw = unsafe_client.call_dict(
        "eprjphys_unsafe_run_solver",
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
    )
    assert solver_raw["ok"] is True
    assert solver_raw["plugin_id"] == "return_path"


@pytest.mark.usefixtures("enable_trace_widening")  # The handle checks need a widening proposal.
def test_artifact_spill_short_handles_and_engine_metrics(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    fixture = _write_mini_eprj3(tmp_path / "int_board.eprj3")

    # 1. Low inline char budget spills oversized response to ArtifactResourceStore (a_*).
    client.runtime.max_inline_chars = 512
    compact = client.call_dict(
        "eprjphys_power_solve",
        {
            "board_path": str(fixture),
            "net": "+3V3",
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
        resolve_spill=False,
    )
    assert compact["ok"] is True
    assert compact["truncated"] is True
    assert compact["artifact_id"].startswith("a_")
    assert compact["resource_uri"].startswith("eprjphys://artifacts/a_")
    board_ref = compact["summary"]["board_ref"]
    assert board_ref.startswith("c_")

    # 2. Read stored payload and RFC 6901 JSON Pointer slice via MCP resources/read.
    full_doc = client.read_resource_json(compact["resource_uri"])
    assert full_doc["target_net"] == "+3V3"

    slice_net = client.read_resource_json(f"{compact['resource_uri']}/slice/target_net")
    assert slice_net["value"] == "+3V3"

    # 3. Standard inline budget (24,000 chars) returns inline result without spilling.
    client.runtime.max_inline_chars = 24_000
    inline = client.call_dict(
        "eprjphys_power_solve",
        {
            "board_ref": board_ref,
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
        resolve_spill=False,
    )
    assert inline["ok"] is True
    assert "truncated" not in inline
    assert inline["target_net"] == "+3V3"

    # 4. Propose patch via board_ref mints short p_<10hex> patch_ref handles in runtime.handles.
    patched = client.call_dict(
        "eprjphys_patch_propose",
        {
            "board_ref": board_ref,
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
    )
    assert patched["ok"] is True
    assert patched["proposed_count"] >= 1
    assert patched["patch_ref"].startswith("p_")

    rec = client.runtime.handles.resolve(patched["patch_ref"], expected_prefix="p")
    assert rec.prefix == "p"
    assert rec.payload["patch"]["patch_id"]

    # 5. Conflicting net on patch_ref or conflicting board_path with board_ref -> HANDLE_CONFLICT.
    conflict_raw = client.call_tool(
        "eprjphys_patch_preview",
        {"patch_refs": [patched["patch_ref"]], "net": "GND"},
    )
    assert conflict_raw.is_error is True
    conflict = parse_call_tool_dict(conflict_raw)
    assert conflict["ok"] is False
    assert conflict["error_code"] == "HANDLE_CONFLICT"
    assert conflict["retry_safe"] is False

    # 6. Zero-PII RED diagnostics exposes per-tool metrics, artifact store, and handle store stats.
    diag = client.call_dict("eprjphys_engine_metrics", {"limit": 10})
    assert diag["ok"] is True
    assert diag["metrics"]["total_calls"] >= 4
    assert diag["artifact_store"]["artifact_count"] >= 1
    assert diag["handle_store"]["entries"] >= 2
    assert str(fixture) not in json.dumps(diag)


def test_mcp_and_cli_dag_plan_run_and_resume(
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    client = McpSyncTestClient()
    fixture = _write_mini_eprj3(tmp_path / "plan_board.eprj3")

    plan_spec = {
        "plan_id": "verify_and_analyze",
        "steps": [
            {
                "id": "val",
                "tool": "eprjphys_board_validate",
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
    mcp_res = client.call_dict(
        "eprjphys_plan_run",
        {"plan": plan_spec, "log_path": str(log_mcp)},
    )
    assert mcp_res["ok"] is True
    assert mcp_res["status"] == "completed"
    assert mcp_res["order"] == ["val", "ana"]
    assert log_mcp.is_file()

    # CLI `eprjphys plan run` and `eprjphys plan resume`
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan_spec), encoding="utf-8")
    log_cli = tmp_path / "cli_plan.jsonl"
    capsys.readouterr()
    assert cli_main(["plan", "run", str(plan_file), "--log", str(log_cli)]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "completed"
    assert log_cli.is_file()

    # Non-retryable failure (e.g. schema/handle error with retry_safe=False) refuses auto-replay.
    non_retryable_plan = {
        "plan_id": "non_retryable_demo",
        "steps": [
            {"id": "doc", "tool": "eprjphys_kit_doctor", "arguments": {}},
            {
                "id": "val",
                "tool": "eprjphys_board_validate",
                "arguments": {"board_path": str(fixture), "invalid_extra_arg": True},
                "depends_on": ["doc"],
            },
        ],
    }
    nr_file = tmp_path / "non_retryable.json"
    nr_file.write_text(json.dumps(non_retryable_plan), encoding="utf-8")
    nr_log = tmp_path / "non_retryable.jsonl"
    assert cli_main(["plan", "run", str(nr_file), "--log", str(nr_log)]) == 1
    first_run = json.loads(capsys.readouterr().out)
    assert first_run["status"] == "failed"
    assert first_run["steps"]["doc"]["status"] == "succeeded"
    assert first_run["steps"]["val"]["status"] == "failed"
    assert first_run["steps"]["val"]["retry_safe"] is False

    refused_raw = client.call_tool("eprjphys_plan_resume", {"log_path": str(nr_log)})
    assert refused_raw.is_error is True
    refused = parse_call_tool_dict(refused_raw)
    assert refused["ok"] is False
    assert refused["error_code"] == "PLAN_RECONCILE_REQUIRED"

    # Transient retry_safe=True failure resumes cleanly via CLI without re-running succeeded steps.
    retry_log = tmp_path / "retryable.jsonl"
    retry_plan_obj = {
        "plan_id": "retry_demo",
        "steps": [
            {
                "id": "doc",
                "tool": "eprjphys_kit_doctor",
                "arguments": {},
                "read_only": True,
            },
            {
                "id": "val",
                "tool": "eprjphys_board_validate",
                "arguments": {"board_path": str(fixture)},
                "depends_on": ["doc"],
                "read_only": True,
            },
        ],
    }
    compiled_retry = compile_plan(retry_plan_obj)
    retry_events = [
        {
            "event": "plan_started",
            "version": 1,
            "run_id": "run-retry-1",
            "plan_id": "retry_demo",
            "plan_hash": compiled_retry.plan_hash,
            "plan": retry_plan_obj,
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
    retry_log.write_text(
        "\n".join(json.dumps(ev, separators=(",", ":")) for ev in retry_events) + "\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert cli_main(["plan", "resume", str(retry_log)]) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["status"] == "completed"
    assert resumed["steps"]["doc"]["result"] == {"ok": True, "cached": True}
    assert resumed["steps"]["val"]["status"] == "succeeded"


def test_cli_daemon_stdio_tunnel_timing_diff_and_serve_http(
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_mod = importlib.import_module("eprjphys.cli.main")

    # 1. `eprjphys daemon status` against an unbound loopback port reports offline.
    free_port = _free_loopback_port()
    assert cli_main(["daemon", "status", "--host", "127.0.0.1", "--port", str(free_port)]) == 1
    st = json.loads(capsys.readouterr().out)
    assert st["state"] == "offline"
    assert st["port"] == free_port

    # 2. `eprjphys kit timing` aggregate + `--compare --table`.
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

    assert cli_main(["kit", "timing", str(base_file)]) == 0
    agg = json.loads(capsys.readouterr().out)
    assert agg["total_requests"] == 1

    compare_argv = ["kit", "timing", "--compare", str(base_file), str(curr_file), "--table"]
    assert cli_main(compare_argv) == 0
    table_out = capsys.readouterr().out
    assert "| Bucket |" in table_out

    # 3. End-to-end stdio tunnel (`run_stdio_tunnel_async`) to live loopback BridgeServer `/mcp`.
    srv = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        requests: list[dict[str, Any]] = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "tunnel-e2e", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 10, "method": "ping"},
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "eprjphys_kit_doctor", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "eprjphys_unsafe_check_eda_api", "arguments": {"api_path": "x"}},
            },
        ]
        frames = anyio.run(
            lambda: _drive_interactive_ndjson(
                lambda sin, sout: run_stdio_tunnel_async(
                    host="127.0.0.1",
                    port=port,
                    ensure_running=False,
                    heartbeat_interval_s=0.0,
                    stdin=sin,  # type: ignore[arg-type]
                    stdout=sout,  # type: ignore[arg-type]
                ),
                requests,
            )
        )
        responses = {item["id"]: item for item in frames if "id" in item}
        assert responses[10]["result"] == {}
        assert responses[11]["result"]["structuredContent"]["ok"] is True
        assert responses[12]["result"]["isError"] is True
        assert (
            responses[12]["result"]["structuredContent"]["error_code"] == "UNSAFE_TOOLSET_DISABLED"
        )
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)

    # 4. Verify CLI `eprjphys mcp stdio` delegates to `run_stdio_tunnel`.
    called: dict[str, Any] = {}

    def _fake_tunnel(
        *,
        host: str,
        port: int,
        profile: str,
        dynamic_toolsets: bool,
        daemon_config: Any,
        ensure_running: bool,
    ) -> int:
        called["host"] = host
        called["port"] = port
        called["profile"] = profile
        called["dynamic_toolsets"] = dynamic_toolsets
        called["ensure_running"] = ensure_running
        called["extra_args"] = daemon_config.extra_args
        return 0

    monkeypatch.setattr(cli_mod, "run_stdio_tunnel", _fake_tunnel)
    assert (
        cli_main(
            [
                "mcp",
                "stdio",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--enable-unsafe",
                "--dynamic-toolsets",
                "--no-auto-start",
            ]
        )
        == 0
    )
    assert called == {
        "host": "127.0.0.1",
        "port": port,
        "profile": "standard",
        "dynamic_toolsets": True,
        "ensure_running": False,
        "extra_args": ("--enable-unsafe", "--dynamic-toolsets"),
    }

    # 5. Verify CLI `eprjphys mcp serve-http` forwards flags to `run_bridge_server`.
    import eprjphys.server.http_bridge as hb

    captured_bridge_kwargs: dict[str, Any] = {}

    def _fake_run_bridge(
        *,
        host: str = "127.0.0.1",
        port: int = 49620,
        quiet: bool = False,
        ota_root: Path | None = None,
        enable_unsafe: bool = False,
        dynamic_toolsets: bool = False,
    ) -> int:
        captured_bridge_kwargs.update(
            host=host,
            port=port,
            quiet=quiet,
            ota_root=ota_root,
            enable_unsafe=enable_unsafe,
            dynamic_toolsets=dynamic_toolsets,
        )
        return 0

    monkeypatch.setattr(hb, "run_bridge_server", _fake_run_bridge)
    assert (
        cli_main(
            [
                "mcp",
                "serve-http",
                "--host",
                "127.0.0.1",
                "--port",
                "49620",
                "--quiet",
                "--ota-root",
                str(tmp_path),
                "--enable-unsafe",
                "--dynamic-toolsets",
            ]
        )
        == 0
    )
    assert captured_bridge_kwargs == {
        "host": "127.0.0.1",
        "port": 49620,
        "quiet": True,
        "ota_root": tmp_path,
        "enable_unsafe": True,
        "dynamic_toolsets": True,
    }


def test_bridge_streamable_http_enable_unsafe_and_policy_enforcement() -> None:
    srv_safe = create_bridge_server(host="127.0.0.1", port=0, quiet=True, enable_unsafe=False)
    srv_unsafe = create_bridge_server(host="127.0.0.1", port=0, quiet=True, enable_unsafe=True)
    t_safe = threading.Thread(target=srv_safe.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t_unsafe = threading.Thread(target=srv_unsafe.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t_safe.start()
    t_unsafe.start()
    try:

        async def _check() -> None:
            # 1. Default BridgeServer (enable_unsafe=False) hides & blocks unsafe tools.
            safe_url = f"http://127.0.0.1:{srv_safe.server_port}/mcp"
            async with (
                streamable_http_client(safe_url) as (rs, ws),
                ClientSession(rs, ws, validate_tool_results=True) as sess_safe,
            ):
                await sess_safe.initialize()
                safe_names = {t.name for t in (await sess_safe.list_tools()).tools}
                assert "eprjphys_unsafe_check_eda_api" not in safe_names
                assert "eprjphys_unsafe_run_solver" not in safe_names

                for raw_name in ("eprjphys_unsafe_check_eda_api", "eprjphys_unsafe_run_solver"):
                    blocked = await sess_safe.call_tool(raw_name, {})
                    assert blocked.is_error is True
                    err_sc = parse_call_tool_dict(blocked)
                    assert err_sc["error_code"] == "UNSAFE_TOOLSET_DISABLED"

            # 2. BridgeServer(enable_unsafe=True) exposes unsafe tools & enforces ApiInvokePolicy.
            unsafe_url = f"http://127.0.0.1:{srv_unsafe.server_port}/mcp/static"
            async with (
                streamable_http_client(unsafe_url) as (ru, wu),
                ClientSession(ru, wu, validate_tool_results=True) as sess_unsafe,
            ):
                await sess_unsafe.initialize()
                raw_names = {t.name for t in (await sess_unsafe.list_tools()).tools}
                assert "eprjphys_unsafe_check_eda_api" in raw_names
                assert "eprjphys_unsafe_run_solver" in raw_names

                geom_denied = await sess_unsafe.call_tool(
                    "eprjphys_unsafe_check_eda_api",
                    {
                        "api_path": "eda.pcb_primitivecomponent.modify",
                        "kwargs": {"x": 12.5, "rotation": 90},
                    },
                )
                assert geom_denied.is_error is True
                sc_denied = parse_call_tool_dict(geom_denied)
                assert sc_denied["ok"] is False
                assert sc_denied["error_code"] == "PROTECTED_GEOMETRY_MUTATION"
                assert sc_denied["details"]["recommended_tool"] == "eprjphys_patch_propose"

                meta_ok = await sess_unsafe.call_tool(
                    "eprjphys_unsafe_check_eda_api",
                    {
                        "api_path": "eda.pcb_primitivecomponent.modify",
                        "kwargs": {"designator": "U1", "comment": "LDO"},
                    },
                )
                assert meta_ok.is_error is False
                sc_ok = parse_call_tool_dict(meta_ok)
                assert sc_ok["ok"] is True
                assert sc_ok["policy_allowed"] is True

        anyio.run(_check)
    finally:
        srv_safe.shutdown()
        srv_safe.server_close()
        srv_unsafe.shutdown()
        srv_unsafe.server_close()
        t_safe.join(timeout=5)
        t_unsafe.join(timeout=5)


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
    import base64
    import zipfile

    client = McpSyncTestClient()
    board_dir = _write_two_ic_eprj3(tmp_path / "two_ic.eprj3")

    # 1. MCP eprjphys_power_solve without explicit net mints board_ref for VCC_3V3.
    first = client.call_dict(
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
    reused_analyze = client.call_dict(
        "eprjphys_power_solve",
        {"board_ref": board_ref, "dx_mm": 0.5, "skip_return_path": True},
    )
    assert reused_analyze["ok"] is True
    assert reused_analyze["target_net"] == "VCC_3V3"
    assert reused_analyze["source_refs"] == ["U1"]
    assert reused_analyze["sink_refs"] == ["U2"]

    # 3. Reusing that board_ref in eprjphys_patch_propose must also succeed.
    reused_patch = client.call_dict(
        "eprjphys_patch_propose",
        {"board_ref": board_ref, "dx_mm": 0.5},
    )
    assert reused_patch["ok"] is True
    assert reused_patch["target_net"] == "VCC_3V3"

    # 4. HTTP bridge /api/v1/analyze with explicit net="VCC_3V3" on the same 2-IC board.
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fpath in sorted(board_dir.rglob("*")):
            if fpath.is_file():
                zf.write(fpath, fpath.relative_to(board_dir).as_posix())
    epro2_b64 = base64.b64encode(zip_buf.getvalue()).decode("ascii")

    srv = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
        thread.join(timeout=5)

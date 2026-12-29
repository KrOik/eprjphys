"""The three-tool PCB probes profile must survive the CLI, stdio tunnel, and HTTP bridge."""

from __future__ import annotations

import json
import os
import sys
import threading
import tomllib
from importlib import import_module
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.cli.main import main
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.demo import demo_board_path
from eprjphys.mcp import project_cache, server
from eprjphys.mcp.router_base import PCB_PROBES_TOOL_NAMES
from eprjphys.naming import PCB_MCP_PATH, PCB_PROFILE
from eprjphys.server.http_bridge import create_bridge_server


def _write_mini_eprj3(board_dir: Path) -> Path:
    """Create a minimal connected 2-layer .eprj3 fixture with a +3V3 trace between J1 and U1."""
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
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_mini","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"mini_probe_board"}|',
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
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1000,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":900,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l_3v3"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,"endX":900,"endY":300,"width":60}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


@pytest.fixture()
def bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    project_cache.clear_projects()
    srv = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
        project_cache.clear_projects()
        reset_default_tracker()


def _http_call(
    bridge: Any,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    path: str = PCB_MCP_PATH,
) -> tuple[bool, dict[str, Any]]:
    port = bridge.server_address[1]
    url = f"http://127.0.0.1:{port}{path}"

    async def _run() -> tuple[bool, dict[str, Any]]:
        async with (
            streamable_http_client(url) as (read_s, write_s),
            ClientSession(read_s, write_s) as session,
        ):
            await session.initialize()
            res = await session.call_tool(tool_name, arguments)
            return bool(res.is_error), parse_call_tool_dict(res)

    return anyio.run(_run)


def _cli_tunnel_call(
    cwd: Path,
    port: int,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    profile: str = PCB_PROFILE,
    extra_args: tuple[str, ...] = (),
) -> tuple[bool, dict[str, Any]]:
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(server.__file__).resolve().parents[2]),
        "PYTHONUTF8": "1",
        "DO_NOT_TRACK": "1",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-B",
            "-m",
            "eprjphys",
            "mcp",
            "stdio",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-auto-start",
            "--profile",
            profile,
            *extra_args,
        ],
        env=env,
        cwd=str(cwd),
    )

    async def _run() -> tuple[bool, dict[str, Any]]:
        async with (
            stdio_client(params) as (read_s, write_s),
            ClientSession(read_s, write_s) as session,
        ):
            await session.initialize()
            res = await session.call_tool(tool_name, arguments)
            return bool(res.is_error), parse_call_tool_dict(res)

    return anyio.run(_run)


@pytest.mark.integration
def test_generated_config_is_bound_to_current_environment_without_client_edits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client_dir = tmp_path / "无环境配置 目录"
    client_dir.mkdir()
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.chdir(client_dir)
    configs: dict[str, dict[str, Any]] = {}
    for transport in ("standalone", "stdio"):
        assert main(["kit", "info", "--mcp-config", transport]) == 0
        exported = json.loads(capsys.readouterr().out)
        assert list(exported) == ["mcpServers"]
        assert list(exported["mcpServers"]) == ["eprjphys"]
        item = exported["mcpServers"]["eprjphys"]
        assert main(["kit", "info", "--codex-config", transport]) == 0
        assert tomllib.loads(capsys.readouterr().out) == {"mcp_servers": {"eprjphys": item}}
        configs[transport] = item
        assert item["args"][-3:] == ["mcp", transport, "--dynamic-toolsets"]
        assert Path(item["command"]) == Path(sys.executable).absolute()
        assert set(item.get("env", {})) <= {"PYTHONPATH"}

    # Streamable HTTP config entry
    assert main(["kit", "info", "--mcp-config", "http", "--profile", "pcb-probes"]) == 0
    http_item = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert http_item["type"] == "streamable-http"
    assert http_item["url"].endswith(PCB_MCP_PATH)

    # Default --mcp-config (no argument) emits stdio
    assert main(["kit", "info", "--mcp-config"]) == 0
    target = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert target == configs["stdio"]
    assert main(["kit", "info", "--codex-config"]) == 0
    assert tomllib.loads(capsys.readouterr().out)["mcp_servers"]["eprjphys"] == target

    # A GUI client's current directory must not shadow the installed package (-P flag).
    (client_dir / "eprjphys.py").write_text(
        "raise AssertionError('client dir shadowed package')", encoding="utf8"
    )
    standalone_cfg = configs["standalone"]
    child_env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "VIRTUAL_ENV"}}
    child_env.update(standalone_cfg.get("env", {}))

    async def _call_standalone() -> dict[str, Any]:
        params = StdioServerParameters(
            command=standalone_cfg["command"],
            args=standalone_cfg["args"],
            env=child_env,
            cwd=str(client_dir),
        )
        async with (
            stdio_client(params) as (read_s, write_s),
            ClientSession(read_s, write_s) as session,
        ):
            await session.initialize()
            res = await session.call_tool(
                "eprjphys_kit_read",
                {
                    "name": "eprjphys_board_inspect",
                    "arguments": {
                        "board_path": str(demo_board_path()),
                        "view": "pads",
                        "refs": ["C18"],
                        "columns": ["pad", "net"],
                    },
                },
            )
            assert not res.is_error
            return parse_call_tool_dict(res)

    payload = anyio.run(_call_standalone)
    assert payload["rows"] == [["C18.1", "GND"], ["C18.2", "3V3"]]
    assert [p.name for p in client_dir.iterdir()] == ["eprjphys.py"]


def test_generated_config_for_standalone_bundle(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("eprjphys.server.launcher.is_frozen_build", lambda: True)
    assert main(["kit", "info", "--mcp-config", "stdio", "--dynamic-toolsets"]) == 0
    config = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert config["args"] == ["mcp", "stdio", "--dynamic-toolsets"]
    assert "env" not in config
    assert main(["kit", "info", "--codex-config", "stdio", "--dynamic-toolsets"]) == 0
    assert tomllib.loads(capsys.readouterr().out)["mcp_servers"]["eprjphys"] == config


def test_codex_toml_roundtrips_non_ascii_and_escaped_install_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = import_module("eprjphys.cli.main")
    value = {
        "command": "C:\\含空格 路径\\🧭\\python.exe",
        "args": ["-m", "eprjphys", "mcp", "standalone"],
        "env": {"PYTHONPATH": "D:\\板子\\源文件", "a.b": 'x"y\n\x7fz'},
    }
    monkeypatch.setattr(
        cli, "_probe_client_config", lambda *_a, **_kw: {"mcpServers": {"eprjphys": value}}
    )
    assert tomllib.loads(cli._probe_codex_config("standalone"))["mcp_servers"] == {
        "eprjphys": value
    }


@pytest.mark.integration
def test_pcb_probes_profile_enforced_over_http_and_in_memory(bridge: Any) -> None:
    port = bridge.server_address[1]

    async def _list_both() -> tuple[set[str], set[str]]:
        async with (
            streamable_http_client(f"http://127.0.0.1:{port}{PCB_MCP_PATH}") as (r1, w1),
            ClientSession(r1, w1) as s1,
        ):
            await s1.initialize()
            probe_names = {t.name for t in (await s1.list_tools()).tools}
        async with (
            streamable_http_client(f"http://127.0.0.1:{port}/mcp/static") as (r2, w2),
            ClientSession(r2, w2) as s2,
        ):
            await s2.initialize()
            std_names = {t.name for t in (await s2.list_tools()).tools}
        return probe_names, std_names

    probe_names, std_names = anyio.run(_list_both)
    assert probe_names == set(PCB_PROBES_TOOL_NAMES)
    assert std_names > probe_names

    # Non-probe tools are rejected on /mcp/pcb-probes
    for blocked_tool in (
        "eprjphys_unsafe_run_solver",
        "eprjphys_power_solve",
        "eprjphys_not_a_tool",
    ):
        is_err, err_doc = _http_call(bridge, blocked_tool, {})
        assert is_err is True
        assert err_doc["error_code"] in {
            "TOOL_DISABLED",
            "TOOL_DISABLED_IN_PROFILE",
            "TOOL_NOT_IN_PROFILE",
            "UNSAFE_TOOLSET_DISABLED",
            "UNKNOWN_TOOL",
        }


@pytest.mark.integration
def test_static_stdio_uses_fixed_endpoint_on_dynamic_daemon(bridge: Any, tmp_path: Path) -> None:
    error, data = _cli_tunnel_call(
        tmp_path,
        bridge.server_address[1],
        "eprjphys_kit_tools",
        {"action": "list"},
        profile="standard",
        extra_args=("--dynamic-toolsets", "false"),
    )
    assert not error and data["dynamic_toolsets"] is False
    assert bridge.mcp_host.server.runtime.dynamic_toolsets is True


@pytest.mark.integration
def test_shared_window_counts_and_cursor_continuations_use_one_selected_board(
    bridge: Any,
    tmp_path: Path,
) -> None:
    port = bridge.server_address[1]
    board = tmp_path / "示例 板.epro2"
    board.write_bytes(demo_board_path().read_bytes())
    bounds = [20, 6, 26, 10]

    is_err, data = _cli_tunnel_call(
        tmp_path,
        port,
        "eprjphys_board_inspect",
        {
            "board_path": board.name,
            "view": "space",
            "bbox_mm": bounds,
            "include_feature_counts": True,
            "columns": ["layer", "coverage_pct"],
        },
    )
    assert not is_err
    assert data["rows"] == [["Top Layer", 38.8978], ["Bottom Layer", 24.9488]]

    is_err1, first = _http_call(
        bridge,
        "eprjphys_board_inspect",
        {
            "board_ref": data["board_ref"],
            "bbox_mm": bounds,
            "kinds": ["via"],
            "columns": ["index", "net", "drill_mm"],
            "limit": 1,
        },
    )
    assert not is_err1
    assert first["page"]["total"] == data["feature_counts"]["via"] == 3
    assert first["rows"] == [[14, "USB_D-_PA11", 0.304998]]
    assert isinstance(first.get("nextCursor"), str)

    is_err2, rows = _cli_tunnel_call(
        tmp_path,
        port,
        "eprjphys_board_inspect",
        {
            "board_ref": data["board_ref"],
            "bbox_mm": bounds,
            "kinds": ["via"],
            "columns": ["index", "net", "drill_mm"],
            "cursor": first["nextCursor"],
            "limit": 2,
        },
    )
    assert not is_err2
    assert rows["rows"] == [[26, "NRST", 0.304998], [31, "GND", 0.3048]]
    assert rows["page"]["next_offset"] is None and rows.get("nextCursor") is None
    assert board.read_bytes() == demo_board_path().read_bytes()


@pytest.mark.integration
def test_relative_saved_paths_belong_to_the_client_and_match_direct_results(
    bridge: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_dir = tmp_path / "客户端 目录"
    daemon_dir = tmp_path / "daemon"
    names = ("初始.eprj3", "候选.eprj3")
    for folder in (client_dir, daemon_dir):
        for name in names:
            _write_mini_eprj3(folder / name)
    edited = client_dir / names[1] / "PCB" / "board.epcb2"
    original = edited.read_bytes()
    edited.write_bytes(original.replace(b'"width":60', b'"width":80'))
    monkeypatch.chdir(daemon_dir)

    pair_args: dict[str, Any] = {
        "pairs": [{"from_pad": "J1.1", "to_pad": "U1.1"}],
        "dx_mm": 0.2,
    }
    is_err, data = _cli_tunnel_call(
        client_dir,
        bridge.server_address[1],
        "eprjphys_power_resistance",
        {"board_path": names[0], "after_board_path": names[1], **pair_args},
    )
    assert not is_err, data
    assert data["board_changed"] is True

    direct_client = McpSyncTestClient(profile=PCB_PROFILE)
    direct = direct_client.call_dict(
        "eprjphys_power_resistance",
        {
            "board_path": str(client_dir / names[0]),
            "after_board_path": str(client_dir / names[1]),
            **pair_args,
        },
    )
    assert data["delta"] == direct["delta"]

    from eprjphys.adapters import load_board
    from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board

    full_board = []
    for phase, name in zip(("baseline", "after"), names, strict=True):
        board = load_board(client_dir / name)
        direct_dc = solve_dc_ir_from_board(
            board,
            "+3V3",
            source_refs=["J1"],
            sink_refs=["U1"],
            v_source=0.0,
            total_current_a=0.01,
            dx_mm=0.2,
            dy_mm=0.2,
            temp_c=25,
            bounds_mm=board.bounding_box_mm(),
        )
        full_board.append(1000 * direct_dc.effective_resistance_ohm)
        assert data[phase]["results"][0]["resistance_mohm"] == pytest.approx(full_board[-1])
    assert full_board[1] < full_board[0]
    assert data["delta"][0]["resistance_mohm"] == pytest.approx(full_board[1] - full_board[0])


@pytest.mark.integration
def test_installed_probe_check_with_standalone_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the independent client's full measurement sequence without a shared daemon."""
    import io
    import runpy
    import subprocess
    from contextlib import redirect_stdout

    pytest.importorskip("jsonschema")
    root = Path(__file__).resolve().parents[1]
    check = runpy.run_path(str(root / "scripts" / "check_pcb_probe_client.py"))

    # Exercise the independent checker's profile selection and real CLI parser.
    # Only replace the console-script launcher, which may not be installed in CI.
    def run_cli(argv, **kwargs):
        assert argv[:3] == ["eprjphys", "kit", "info"]
        with redirect_stdout(io.StringIO()) as stdout:
            assert main(argv[1:]) == 0
        return stdout.getvalue()

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "check_output", run_cli)
        entry, board = check["_prepare"]("eprjphys", tmp_path)
    original = demo_board_path().read_bytes()
    assert board.read_bytes() == original

    async def run():
        params = StdioServerParameters(**entry, cwd=str(tmp_path))
        async with (
            stdio_client(params) as (read_s, write_s),
            ClientSession(read_s, write_s) as session,
        ):
            return await check["_exercise"](session, board)

    summary = anyio.run(run)
    assert summary["tools"] == 3 and summary["tool_calls"] == 12
    assert summary["expected_errors"] == 1
    assert 0 < summary["max_compact_body_bytes"] <= 4096
    assert board.read_bytes() == original

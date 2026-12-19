"""The four-tool PCB profile must survive the CLI, stdio proxy and HTTP bridge."""

from __future__ import annotations

import http.client
import io
import json
import os
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

import pytest

from eprjphys.cli.main import _create_bridge_server
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.demo import demo_board_path
from eprjphys.mcp import server
from eprjphys.mcp.pad_probes import PROFILE_TOOLS
from eprjphys.mcp.stdio_framing import encode_content_length_frame, read_stdio_frame
from eprjphys.mcp.stdio_proxy import StdioMcpProxy
from eprjphys.naming import PCB_MCP_PATH, PCB_PROFILE
from test_mcp_cli_integration import _write_mini_eprj3


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    server.reset_runtime_stores()
    srv = _create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
        server.reset_runtime_stores()
        reset_default_tracker()


def message(tool=None, **args):
    base = dict(jsonrpc="2.0", id=33)
    if tool is None:
        return dict(base, method="tools/list")
    return dict(base, method="tools/call", params={"name": "eprjphys_" + tool, "arguments": args})


def proxy(srv):
    return StdioMcpProxy(
        host="127.0.0.1",
        port=srv.server_address[1],
        profile=PCB_PROFILE,
        expose_raw=True,
        auto_start=False,
        ensure_daemon_fn=lambda _cfg: None,
    )


def post(bridge, query):
    conn = http.client.HTTPConnection(*bridge.server_address[:2], timeout=10)
    try:
        conn.request(
            "POST",
            PCB_MCP_PATH + "?expose_raw=1",
            json.dumps(query),
            {"Content-Type": "application/json", "X-EprjPhys-Expose-Raw": "1"},
        )
        response = conn.getresponse()
        assert response.status == 200
        return json.loads(response.read())
    finally:
        conn.close()


def check_wire(a, b):
    assert a == b
    assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


def test_generated_config_is_bound_to_current_environment_without_client_edits(
    tmp_path,
    monkeypatch,
    capsys,
):
    from eprjphys.cli.main import main

    client_dir = tmp_path / "无环境配置 目录"
    client_dir.mkdir()
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.chdir(client_dir)
    configs = {}
    for transport in ("standalone", "tunnel"):
        assert main(["kit", "about", "--mcp-config", transport]) == 0
        exported = json.loads(capsys.readouterr().out)
        assert list(exported) == ["mcpServers"]
        assert list(exported["mcpServers"]) == ["eprjphys"]
        item = exported["mcpServers"]["eprjphys"]
        assert main(["kit", "about", "--codex-config", transport]) == 0
        assert tomllib.loads(capsys.readouterr().out) == {"mcp_servers": {"eprjphys": item}}
        configs[transport] = item
        assert item["args"][-4:] == ["engine", transport, "--profile", "pcb-probes"]
        assert Path(item["command"]) == Path(sys.executable).absolute()
        assert set(item.get("env", {})) <= {"PYTHONPATH"}
    assert main(["kit", "about", "--mcp-config"]) == 0
    target = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert target == configs["standalone"]
    assert main(["kit", "about", "--codex-config"]) == 0
    assert tomllib.loads(capsys.readouterr().out)["mcp_servers"]["eprjphys"] == target
    # A GUI client's current directory must not override the installed package.
    (client_dir / "eprjphys.py").write_text(
        "raise AssertionError('client dir shadowed package')", encoding="utf8"
    )
    child_env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "VIRTUAL_ENV"}}
    child_env.update(target.get("env", {}))
    req = message(
        "board_neighborhood",
        board_path=str(demo_board_path()),
        view="pads",
        refs=["C18"],
        columns=["pad", "net"],
    )
    run = subprocess.run(
        [target["command"], *target["args"]],
        cwd=client_dir,
        env=child_env,
        input=(json.dumps(req) + "\n").encode(),
        capture_output=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr.decode(errors="replace")
    assert json.loads(run.stdout)["result"]["structuredContent"]["rows"] == [
        ["C18.1", "GND"],
        ["C18.2", "3V3"],
    ]
    assert [p.name for p in client_dir.iterdir()] == ["eprjphys.py"]


def test_generated_config_for_standalone_bundle(monkeypatch, capsys):
    from eprjphys.cli.main import main

    monkeypatch.setattr("eprjphys.server.launcher.is_frozen_build", lambda: True)
    assert main(["kit", "about", "--mcp-config", "tunnel"]) == 0
    config = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert config["args"] == ["engine", "tunnel", "--profile", "pcb-probes"]
    assert "env" not in config
    assert main(["kit", "about", "--codex-config", "tunnel"]) == 0
    assert tomllib.loads(capsys.readouterr().out)["mcp_servers"]["eprjphys"] == config


def test_codex_toml_roundtrips_non_ascii_and_escaped_install_paths(monkeypatch):
    from importlib import import_module

    cli = import_module("eprjphys.cli.main")

    value = {
        "command": "C:\\含空格 路径\\🧭\\python.exe",
        "args": ["-m", "eprjphys", "engine", "standalone"],
        "env": {"PYTHONPATH": "D:\\板子\\源文件", "a.b": 'x"y\n\x7fz'},
    }
    monkeypatch.setattr(cli, "_probe_client_config", lambda _t: {"mcpServers": {"eprjphys": value}})
    assert tomllib.loads(cli._probe_codex_config("standalone"))["mcp_servers"] == {
        "eprjphys": value
    }


def test_tunnel_preserves_profile_even_with_raw_flag(bridge):
    client = proxy(bridge)
    direct = server.handle_jsonrpc_request(message(), profile=PCB_PROFILE)
    check_wire(client.handle_message(message()), direct)
    check_wire(post(bridge, message()), direct)
    assert {t["name"] for t in direct["result"]["tools"]} == PROFILE_TOOLS
    regular = StdioMcpProxy(
        host="127.0.0.1",
        port=bridge.server_address[1],
        auto_start=False,
        ensure_daemon_fn=lambda _cfg: None,
    ).handle_message(message())
    assert {t["name"] for t in regular["result"]["tools"]} > PROFILE_TOOLS

    for query in (
        message("unsafe_kernel"),
        message("board_pinout", out_path="copy.csv"),
        message("board_neighborhood", target_document_uuid="live"),
        message("power_resistance", target_client_id="live"),
        message("not_a_tool"),
    ):
        local = client.handle_message(query)["error"]["data"]
        assert local["forwarded"] is False
        assert local["executed"] is False
        remote = post(bridge, query)["error"]["data"]
        assert remote["executed"] is False
        assert local["error_code"] == remote["error_code"] == "PROFILE_RESTRICTED"


def test_tunnel_does_not_fall_back_to_larger_profile(bridge):
    client = proxy(bridge)
    bridge.mcp_profile_supported = False
    answer = client.handle_message(message())
    assert answer["error"]["data"]["error_code"] == "PROFILE_UNAVAILABLE"
    assert "standalone" in answer["error"]["message"]
    invalid = server.handle_jsonrpc_request(message(), profile=PCB_PROFILE)
    invalid["result"]["tools"][0]["name"] = []
    assert (
        client._post_process_response("tools/list", invalid)["error"]["data"]["error_code"]
        == "PROFILE_UNAVAILABLE"
    )


def cli_tunnel(cwd, port, query, framing):
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(server.__file__).resolve().parents[2]),
        "PYTHONUTF8": "1",
    }
    wire = (
        encode_content_length_frame(query)
        if framing == "content-length"
        else (json.dumps(query, ensure_ascii=False) + "\n").encode()
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "eprjphys",
            "engine",
            "tunnel",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-auto-start",
            "--profile",
            PCB_PROFILE,
            "--framing",
            framing,
        ],
        capture_output=True,
        input=wire,
        env=env,
        cwd=cwd,
        timeout=45,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = io.BytesIO(proc.stdout)
    frame = read_stdio_frame(out)
    assert frame is not None and frame.framing == framing and frame.error_message is None
    assert out.read() == b""
    return json.loads(frame.raw_text)


def test_shared_window_counts_and_continuations_use_one_selected_board(bridge, tmp_path):
    port = bridge.server_address[1]
    board = tmp_path / "示例 板.epro2"
    board.write_bytes(demo_board_path().read_bytes())
    bounds = [20, 6, 26, 10]
    summary = message(
        "board_neighborhood",
        board_path=board.name,
        view="space",
        bbox_mm=bounds,
        include_feature_counts=True,
        columns=["layer", "coverage_pct"],
    )
    paired = cli_tunnel(tmp_path, port, summary, "ndjson")["result"]
    assert not paired["isError"] and len(paired["content"][0]["text"].encode()) <= 4096
    data = paired["structuredContent"]
    assert data["rows"] == [["Top Layer", 38.8978], ["Bottom Layer", 24.9488]]
    lookup = message(
        "board_neighborhood",
        board_ref=data["board_ref"],
        bbox_mm=bounds,
        kinds=["via"],
        columns=["index", "net", "drill_mm"],
        page_size=1,
    )
    first = post(bridge, lookup)["result"]["structuredContent"]
    assert first["page"]["total"] == data["feature_counts"]["via"] == 3
    assert first["rows"] == [[14, "USB_D-_PA11", 0.304998]]
    follow = message("board_neighborhood", page_ref=first["page_ref"], offset=1, page_size=2)
    rows = cli_tunnel(tmp_path, port, follow, "content-length")["result"]["structuredContent"]
    assert rows["rows"] == [[26, "NRST", 0.304998], [31, "GND", 0.3048]]
    assert rows["page"]["next_offset"] is None and "feature_counts" not in rows
    assert board.read_bytes() == demo_board_path().read_bytes()


def test_relative_saved_paths_belong_to_the_client_and_share_cached_results(
    bridge,
    tmp_path,
    monkeypatch,
):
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
    pair_args = dict(pairs=[dict(from_pad="J1.1", to_pad="U1.1")], dx_mm=0.2)
    query = message("power_resistance", board_path=names[0], after_board_path=names[1], **pair_args)
    first = cli_tunnel(client_dir, bridge.server_address[1], query, "ndjson")
    second = cli_tunnel(client_dir, bridge.server_address[1], query, "content-length")
    check_wire(first, second)
    direct = server.handle_jsonrpc_request(
        message(
            "power_resistance",
            board_path=str(client_dir / names[0]),
            after_board_path=str(client_dir / names[1]),
            **pair_args,
        ),
        profile=PCB_PROFILE,
    )
    check_wire(first, direct)
    result = first["result"]
    data = result["structuredContent"]
    assert not result["isError"], data
    check_wire(json.loads(result["content"][0]["text"]), data)
    assert data["board_changed"] is True
    # Solve the full rectangular board independently using component terminals.
    # The daemon's homonymous files would produce zero change.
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
    assert list(data)[-2:] == ["board_ref", "result_ref"]
    read = proxy(bridge).handle_message(
        message("xref_slice", result_ref=data["result_ref"], path="delta[0].resistance_mohm")
    )
    assert not read["result"]["isError"], read
    table = proxy(bridge).handle_message(
        message(
            "xref_slice", result_ref=data["result_ref"], path="delta", columns=["resistance_mohm"]
        )
    )["result"]
    assert not table["isError"], table
    assert table["structuredContent"]["rows"] == [[read["result"]["structuredContent"]["value"]]]

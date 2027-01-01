"""CLI selection, endpoint propagation and no-replay guarantees."""

from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys.cli import board_studies
from eprjphys.cli import live_commands as live
from eprjphys.cli import shared_engine as engine
from eprjphys.cli.main import build_parser, main
from eprjphys.server import daemon
from eprjphys.server.http_bridge import create_bridge_server


@pytest.fixture(scope="module")
def parser():
    return build_parser()


@pytest.mark.parametrize(
    ("domain", "action", "extra"),
    [
        ("ci", "status", []),
        ("ci", "findings", ["--limit", "4", "--no-blocking"]),
        ("ci", "diff", ["--base-repo-root", "base"]),
        ("workbench", "rules", []),
        (
            "workbench",
            "transaction",
            ["--message", "test", "--expected-head", "unborn", "--board-path", "mini.epro2"],
        ),
    ],
)
def test_explicit_endpoint_keeps_repository(
    parser,
    domain,
    action,
    extra,
    tmp_path,
    monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    calls = []

    def remote(cfg, name, fields):
        calls.append((cfg, name, fields))
        return {"ok": True}

    monkeypatch.setattr(live, "run_daemon", remote)
    args = parser.parse_args(
        [
            domain,
            action,
            "--repo-root",
            "head",
            "--host",
            "::1",
            "--port",
            "12455",
            *extra,
        ]
    )
    assert live.run_live_cli_command(args)["ok"]
    ((cfg, name, fields),) = calls
    assert cfg.base_url == "http://[::1]:12455" and name == args.live_mcp_tool
    assert fields["repo_root"] == str(tmp_path / "head")
    assert not {"host", "port", "engine"}.intersection(fields)
    if action == "regression":
        assert fields["base_repo_root"] == str(tmp_path / "base")
    if action == "findings":
        assert fields["limit"] == 4 and fields["blocking"] is False


def test_default_modes_and_target_conflicts(parser, monkeypatch):
    monkeypatch.setattr(live, "run_daemon", lambda cfg, *_: {"daemon": cfg.port})

    async def local(*_):
        return {"local": True}

    monkeypatch.setattr(live, "_call_inproc_tool", local)

    def run(*argv):
        return live.run_live_cli_command(parser.parse_args(argv))

    assert run("ci", "findings", "--repo-root", ".")["local"]
    assert run("ci", "findings", "--job-id", "job")["daemon"] == daemon.DEFAULT_DAEMON_PORT
    assert run("patch", "plan-length-match", "--board-path", "a.epro2")["local"]
    assert (
        run("patch", "plan-length-match", "--board-path", "a.epro2", "--port", "13123")["daemon"]
        == 13123
    )
    assert run("patch", "plan-length-match", "--board-ref", "c_a")["daemon"]
    assert run("workbench", "peers")["daemon"]
    assert run("ci", "findings", "--repo-root", ".", "--host", "localhost")["daemon"]
    with pytest.raises(ValueError, match="conflicts"):
        run("ci", "findings", "--engine", "local", "--port", "12345")
    with pytest.raises(ValueError, match="live daemon"):
        run("workbench", "peers", "--engine", "local")
    with pytest.raises(ValueError, match="loopback"):
        run("workbench", "peers", "--host", "example.org")
    with pytest.raises(ValueError, match="65535"):
        run("workbench", "peers", "--port", "0")


def test_only_auto_can_fallback_before_dispatch(monkeypatch, capsys, tmp_path):
    calls = []
    board = tmp_path / "board.epro2"

    def local(*args, **kwargs):
        calls.append(args)
        return {"ok": True}

    monkeypatch.setattr(
        daemon,
        "status",
        lambda cfg: daemon.DaemonStatus(
            state="offline",
            ok=False,
            host=cfg.host,
            port=cfg.port,
        ),
    )
    assert engine.run_shared("test", local, board)["ok"]
    assert "Running locally" in capsys.readouterr().err
    for args in ({"host": "localhost"}, {"port": 12480}, {"engine": "daemon"}):
        out = tmp_path / "error.json"
        result = engine.run_shared(
            "test", local, board, cli_args=argparse.Namespace(**args), out_json=out
        )
        assert result["error_code"] == "BRIDGE_OFFLINE" and not out.exists()

    monkeypatch.setattr(
        daemon,
        "status",
        lambda cfg: SimpleNamespace(
            state="running",
            payload={"mcp_enabled": True, "protocol_version": 1, "instance_id": "id"},
        ),
    )
    monkeypatch.setattr(daemon, "require_compatible", lambda *a, **kw: None)

    async def fail(*args):
        raise ExceptionGroup("transport", [ConnectionError("connection lost")])

    monkeypatch.setattr(engine, "_call_via_daemon_http", fail)
    failed = engine.run_shared("test", local, board)
    assert failed["retry_safe"] is False and "connection lost" in failed["error"]
    assert calls == [(board,)]


def test_preserve_mcp_errors_and_nullable_enums():
    assert live._unwrap_nullable_schema({"type": ["integer", "null"], "enum": [0, 1, None]}) == {
        "type": "integer",
        "enum": [0, 1],
    }
    err = {"error_code": "VCS_VAULT_LOCKED", "message": "Repository vault locked"}
    payload = engine.tool_payload(
        SimpleNamespace(
            structured_content=None,
            content=[SimpleNamespace(text=json.dumps(err))],
            is_error=True,
        )
    )
    assert not payload["ok"] and payload["error_code"] == err["error_code"]
    assert "--host" in payload["error"] and "--port" in payload["error"]


def test_refuse_output_alias_before_probe(tmp_path):
    board = tmp_path / "board.epro2"
    board.write_bytes(b"source")
    alias = tmp_path / "output.json"
    alias.hardlink_to(board)
    with pytest.raises(ValueError, match="distinct"):
        engine.run_shared("test", None, board, out_json=alias)
    assert board.read_bytes() == b"source"


def test_board_study_limit_and_nets(tmp_path, monkeypatch, capsys):
    args = [
        "signal",
        "crosstalk",
        str(tmp_path / "board.epro2"),
        "--nets",
        "USB_P,USB_N",
        "--limit",
        "5",
    ]
    calls = []

    def local(board, **kwargs):
        calls.append(kwargs["config"])
        return {"ok": True}

    def remote(cfg, tool, arguments, **kwargs):
        calls.append(arguments)
        return {"ok": True}

    monkeypatch.setattr(board_studies, "file_study", local)
    monkeypatch.setattr(engine, "run_daemon", remote)
    assert main([*args, "--engine", "local"]) == 0
    assert main([*args, "--port", "4377"]) == 0
    assert calls[0] == {"top_n": 5, "nets": ["USB_P", "USB_N"]}
    assert calls[1]["config"] == {"limit": 5}
    assert calls[1]["nets"] == ["USB_P", "USB_N"]
    invalid = tmp_path / "old.yaml"
    invalid.write_text("top_n: 2", encoding="utf8")
    assert main([*args, "--config", str(invalid)]) == 2
    assert "limit" in capsys.readouterr().err
    assert len(calls) == 2


@pytest.mark.integration
def test_real_daemon_repo_and_file_output(tmp_path, monkeypatch, capsys):
    # Keep this process's test build stable while developers edit the source tree.
    monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-cli-engine")
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    server = create_bridge_server(port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        endpoint = ["--port", str(server.server_port), "--host", "127.0.0.1"]
        assert main(["workbench", "rules", "--repo-root", str(tmp_path), *endpoint]) == 0
        assert json.loads(capsys.readouterr().out)["ok"]
        board = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
        out = tmp_path / "study.json"
        assert main(["board", "hazards", str(board), "--out-json", str(out), *endpoint]) == 0
        assert json.loads(out.read_text(encoding="utf8")) == json.loads(capsys.readouterr().out)
        assert main(["signal", "impedance", str(board), "--limit", "2", *endpoint]) == 0
        assert "board_ref" not in json.loads(capsys.readouterr().out)
        assert (
            main(
                [
                    "signal",
                    "impedance",
                    "--stackup-preset",
                    "JLC04161H-7628",
                    "--calc-width-mm",
                    "0.35",
                    *endpoint,
                ]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["calculator_mode"] == "calculate"
        failed = tmp_path / "missing.json"
        assert (
            main(
                [
                    "board",
                    "hazards",
                    str(tmp_path / "absent.epro2"),
                    "--out-json",
                    str(failed),
                    *endpoint,
                ]
            )
            != 0
        )
        failure = json.loads(capsys.readouterr().out)
        assert not failure["ok"] and failure["error_code"] != "BRIDGE_OFFLINE"
        assert not failed.exists()
        monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-incompatible-client")
        assert main(["workbench", "rules", "--repo-root", str(tmp_path), *endpoint]) == 1
        assert json.loads(capsys.readouterr().out)["error_code"] == "DAEMON_ABI_MISMATCH"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_dynamic_daemon_isolates_cli_calls_without_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-cli-dynamic")
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    owners = set()
    calls = []
    send = engine.httpx2.AsyncClient.send
    call_tool = engine.ClientSession.call_tool

    async def observe_http(client, request, *args, **kwargs):
        if request.url.path.startswith("/mcp"):
            assert request.url.path == "/mcp/static"
            assert "X-EprjPhys-Mcp-Session" not in request.headers
            owners.add(request.headers["X-EprjPhys-Client-Id"])
        return await send(client, request, *args, **kwargs)

    async def observe_tool(session, name, arguments, *args, **kwargs):
        calls.append((session, name, arguments))
        if name == "eprjphys_workbench_transaction":
            # Simulate a rejected write without touching a real repository.
            return SimpleNamespace(
                is_error=True, structured_content={"error_code": "WRITE_REJECTED"}
            )
        return await call_tool(session, name, arguments, *args, **kwargs)

    monkeypatch.setattr(engine.httpx2.AsyncClient, "send", observe_http)
    monkeypatch.setattr(engine.ClientSession, "call_tool", observe_tool)
    server = create_bridge_server(port=0, quiet=True, dynamic_toolsets=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        cfg = daemon.DaemonConfig(port=server.server_port)
        rules = "eprjphys_workbench_rules"
        commit = "eprjphys_workbench_transaction"
        for _ in range(2):
            result = engine.run_daemon(cfg, rules, {"repo_root": str(tmp_path)})
            assert result["ok"], result
        assert engine.run_daemon(cfg, commit, {})["error_code"] == "WRITE_REJECTED"
        assert [name for _, name, _ in calls] == [rules, rules, commit]
        assert len(owners) == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_daemon_http_slow_call_heartbeats_and_stops_before_release(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-cli-heartbeat")
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setattr(engine, "DEFAULT_CLI_HEARTBEAT_INTERVAL_S", 0.05)

    server = create_bridge_server(port=0, quiet=True)
    clock = [1000.0]
    server.life.clock = lambda: clock[0]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    lifecycle_events: list[tuple[str, dict[str, object]]] = []
    post_dispatch_heartbeats = 0
    tool_dispatched = threading.Event()
    heartbeat_ready = threading.Event()
    send = engine.httpx2.AsyncClient.send
    call_tool = engine.ClientSession.call_tool

    async def observe_http(client, request, *args, **kwargs):
        nonlocal post_dispatch_heartbeats
        if request.url.path.startswith("/api/v1/lifecycle/"):
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            lifecycle_events.append((request.url.path, body))
            if request.url.path == "/api/v1/lifecycle/heartbeat" and tool_dispatched.is_set():
                post_dispatch_heartbeats += 1
                if post_dispatch_heartbeats == 1:
                    raise TimeoutError("transient heartbeat timeout")
                if post_dispatch_heartbeats == 2:
                    clock[0] += 35.0
                    server.life.draining = True
                elif post_dispatch_heartbeats == 3:
                    clock[0] += 35.0
                response = await send(client, request, *args, **kwargs)
                if post_dispatch_heartbeats >= 3:
                    heartbeat_ready.set()
                return response
        return await send(client, request, *args, **kwargs)

    async def slow_call_tool(session, name, arguments, *args, **kwargs):
        result = await call_tool(session, name, arguments, *args, **kwargs)
        tool_dispatched.set()
        anyio_mod = engine.anyio
        with anyio_mod.fail_after(5):
            while not heartbeat_ready.is_set():
                await anyio_mod.sleep(0.01)
        snap = server.life.snapshot()
        assert snap["clients"].get("cli") == 1
        assert snap["lifecycle_state"] == "DRAINING"
        return result

    monkeypatch.setattr(engine.httpx2.AsyncClient, "send", observe_http)
    monkeypatch.setattr(engine.ClientSession, "call_tool", slow_call_tool)
    try:
        cfg = daemon.DaemonConfig(port=server.server_port)
        result = engine.run_daemon(cfg, "eprjphys_workbench_rules", {"repo_root": str(tmp_path)})
        assert result["ok"] is True, result

        paths = [path for path, _ in lifecycle_events]
        assert paths[0] == "/api/v1/lifecycle/register"
        assert paths[-1] == "/api/v1/lifecycle/release"
        heartbeats = [body for path, body in lifecycle_events if path == "/api/v1/lifecycle/heartbeat"]
        assert len(heartbeats) >= 3
        assert all(body == {"kind": "cli"} for body in heartbeats)

        release_idx = paths.index("/api/v1/lifecycle/release")
        assert "/api/v1/lifecycle/heartbeat" not in paths[release_idx + 1 :]
        count_after_return = len(lifecycle_events)
        time.sleep(0.15)
        assert len(lifecycle_events) == count_after_return
        assert server.life.snapshot()["clients"].get("cli", 0) == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_daemon_http_heartbeat_stops_before_release_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-cli-heartbeat-fail")
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setattr(engine, "DEFAULT_CLI_HEARTBEAT_INTERVAL_S", 0.05)

    server = create_bridge_server(port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    lifecycle_events: list[tuple[str, dict[str, object]]] = []
    heartbeat_count = 0
    heartbeat_ready = threading.Event()
    send = engine.httpx2.AsyncClient.send

    async def observe_http(client, request, *args, **kwargs):
        nonlocal heartbeat_count
        if request.url.path.startswith("/api/v1/lifecycle/"):
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            lifecycle_events.append((request.url.path, body))
            response = await send(client, request, *args, **kwargs)
            if request.url.path == "/api/v1/lifecycle/heartbeat":
                heartbeat_count += 1
                if heartbeat_count >= 2:
                    heartbeat_ready.set()
            return response
        return await send(client, request, *args, **kwargs)

    async def failing_call_tool(session, name, arguments, *args, **kwargs):
        anyio_mod = engine.anyio
        with anyio_mod.fail_after(5):
            while not heartbeat_ready.is_set():
                await anyio_mod.sleep(0.01)
        assert server.life.snapshot()["clients"].get("cli") == 1
        raise RuntimeError("simulated solve failure")

    monkeypatch.setattr(engine.httpx2.AsyncClient, "send", observe_http)
    monkeypatch.setattr(engine.ClientSession, "call_tool", failing_call_tool)
    try:
        cfg = daemon.DaemonConfig(port=server.server_port)
        result = engine.run_daemon(cfg, "eprjphys_workbench_rules", {"repo_root": str(tmp_path)})
        assert result["ok"] is False
        assert "simulated solve failure" in result["error"]

        paths = [path for path, _ in lifecycle_events]
        assert paths[0] == "/api/v1/lifecycle/register"
        assert paths[-1] == "/api/v1/lifecycle/release"
        heartbeats = [body for path, body in lifecycle_events if path == "/api/v1/lifecycle/heartbeat"]
        assert len(heartbeats) >= 2
        assert all(body == {"kind": "cli"} for body in heartbeats)

        release_idx = paths.index("/api/v1/lifecycle/release")
        assert "/api/v1/lifecycle/heartbeat" not in paths[release_idx + 1 :]
        count_after_return = len(lifecycle_events)
        time.sleep(0.15)
        assert len(lifecycle_events) == count_after_return
        assert server.life.snapshot()["clients"].get("cli", 0) == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

"""Public CLI contracts for registry clients, local reports and daemon lifecycle."""

import importlib
import json
import tomllib
from pathlib import Path

import pytest

from eprjphys.core.vault_crypto import MAGIC_EPV1, VaultDecryptionError
from eprjphys.mcp.middleware import McpToolError
from eprjphys.services import board_service, intent_service, vcs_service

cli = importlib.import_module("eprjphys.cli.main")


def test_registry_defaults_are_executable():
    descriptor = json.loads((Path(__file__).parents[1] / "server.json").read_text(encoding="utf-8"))
    assert 1 <= len(descriptor["description"]) <= 100
    parser = cli.build_parser()
    for package in descriptor["packages"]:
        argv = []
        for arg in package["packageArguments"]:
            if arg["type"] == "positional":
                argv.append(arg["value"])
            else:
                argv.extend([arg["name"], arg["default"]])
        parsed = parser.parse_args(argv)
        transport = package["transport"]
        assert parsed.dynamic_toolsets is True
        if transport["type"] == "streamable-http":
            assert transport == cli._probe_client_config("http")["mcpServers"]["eprjphys"]
            assert transport["url"] == f"http://{parsed.host}:{parsed.port}/mcp"
            assert "headers" not in transport
        assert parsed.enable_unsafe is False
    for command in (["mcp", "stdio"], ["mcp", "standalone"]):
        args = parser.parse_args(command)
        assert cli.resolve_dynamic(args.profile, args.dynamic_toolsets)
        assert not args.enable_unsafe
    assert parser.parse_args(["mcp", "serve-http"]).dynamic_toolsets is True
    assert parser.parse_args(["mcp", "serve-http", "--dynamic-toolsets"]).dynamic_toolsets
    for command in (["daemon", "run"], ["daemon", "start"]):
        assert parser.parse_args(command).dynamic_toolsets is True
        assert parser.parse_args([*command, "--dynamic-toolsets=false"]).dynamic_toolsets is False


@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize("flag", ["--mcp-config", "--codex-config"])
def test_generated_config_loopback_endpoint(transport, flag, capsys):
    argv = ["kit", "info", flag, transport]
    assert cli.main([*argv, "--host", "::1", "--port", "42123"]) == 0
    streams = capsys.readouterr()
    assert not streams.err
    out = streams.out
    config = (
        json.loads(out)["mcpServers"]["eprjphys"]
        if flag == "--mcp-config"
        else tomllib.loads(out)["mcp_servers"]["eprjphys"]
    )
    if transport == "stdio":
        assert config["args"][-5:] == ["--host", "::1", "--port", "42123", "--dynamic-toolsets"]
    else:
        assert config["url"] == "http://[::1]:42123/mcp"
        assert "http_headers" not in config and "headers" not in config
    assert cli.main([*argv, "--host", "192.0.2.1"]) == 2
    assert cli.main([*argv, "--port", "65536"]) == 2


@pytest.mark.parametrize("transport", ["stdio", "standalone"])
def test_generated_static_and_probe_profiles(transport):
    def args(**kwargs):
        return cli._probe_client_config(transport, **kwargs)["mcpServers"]["eprjphys"]["args"]

    assert args()[-3:] == ["mcp", transport, "--dynamic-toolsets"]
    assert args(dynamic_toolsets=False)[-4:] == ["mcp", transport, "--dynamic-toolsets", "false"]
    assert args(profile="pcb-probes")[-4:] == ["mcp", transport, "--profile", "pcb-probes"]


def test_http_catalog_configs_are_header_free(capsys):
    for flag in ("--mcp-config", "--mcp-config", "--codex-config"):
        assert cli.main(["kit", "info", flag, "http", "--dynamic-toolsets"]) == 0
        streams = capsys.readouterr()
        if flag == "--mcp-config":
            config = json.loads(streams.out)["mcpServers"]["eprjphys"]
        else:
            config = tomllib.loads(streams.out)["mcp_servers"]["eprjphys"]
        assert config["url"].endswith("/mcp/dynamic")
        assert "headers" not in config and "http_headers" not in config
        assert not streams.err

    for profile, path in (("standard", "/mcp/static"), ("pcb-probes", "/mcp/pcb-probes")):
        assert (
            cli.main(
                [
                    "kit",
                    "info",
                    "--mcp-config",
                    "http",
                    "--profile",
                    profile,
                    "--dynamic-toolsets",
                    "false",
                ]
            )
            == 0
        )
        streams = capsys.readouterr()
        config = json.loads(streams.out)["mcpServers"]["eprjphys"]
        assert config["url"].endswith(path) and "headers" not in config
        assert not streams.err


@pytest.mark.parametrize(
    "argv",
    [
        ["kit", "info", "--mcp-config", "http"],
        ["kit", "info", "--codex-config", "stdio"],
        ["mcp", "stdio"],
        ["mcp", "standalone"],
    ],
)
def test_dynamic_toolsets_reject_fixed_profile(argv, capsys):
    assert cli.main([*argv, "--profile", "pcb-probes", "--dynamic-toolsets"]) == 2
    streams = capsys.readouterr()
    assert not streams.out
    assert "--profile standard" in json.loads(streams.err)["error"]


def test_vcs_and_ci_share_repo_root_option(tmp_path):
    parser = cli.build_parser()
    for command in (["vcs", "status"], ["ci", "run"]):
        assert parser.parse_args([*command, "--repo-root", str(tmp_path)]).repo_root == tmp_path
        with pytest.raises(SystemExit) as exc:
            parser.parse_args([*command, "--repo", str(tmp_path)])
        assert exc.value.code == 2


@pytest.mark.parametrize(
    "flags,expected",
    [
        ([], ("--dynamic-toolsets",)),
        (["--dynamic-toolsets", "--enable-unsafe=false"], ("--dynamic-toolsets",)),
        (
            ["--dynamic-toolsets", "false", "--enable-unsafe", "true"],
            ("--enable-unsafe", "--dynamic-toolsets", "false"),
        ),
        (["--dynamic-toolsets=true", "--enable-unsafe"], ("--enable-unsafe", "--dynamic-toolsets")),
    ],
)
def test_stdio_forwards_flags(monkeypatch, flags, expected):
    observed = {}

    def tunnel(**kwargs):
        observed.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_stdio_tunnel", tunnel)
    assert (
        cli.main(
            [
                "mcp",
                "stdio",
                "--host",
                "localhost",
                "--port",
                "42123",
                "--profile",
                "standard",
                *flags,
            ]
        )
        == 0
    )
    cfg = observed["daemon_config"]
    assert cfg.extra_args == expected
    assert cfg.host == observed["host"] == "localhost"
    assert cfg.port == observed["port"] == 42123
    assert observed["profile"] == "standard"
    assert observed["dynamic_toolsets"] == ("false" not in expected)
    assert observed["ensure_running"]


def test_boolean_typo_never_enables_unsafe():
    with pytest.raises(SystemExit) as error:
        cli.build_parser().parse_args(["mcp", "serve-http", "--enable-unsafe", "flase"])
    assert error.value.code == 2


def test_daemon_status_and_config_exit_codes(monkeypatch, capsys):
    def offline(cfg):
        return cli.daemon_mod.DaemonStatus(state="offline", ok=False, host=cfg.host, port=cfg.port)

    monkeypatch.setattr(cli.daemon_mod, "status", offline)
    assert cli.main(["daemon", "status", "--port", "41234"]) == 1
    streams = capsys.readouterr()
    assert json.loads(streams.out)["state"] == "offline"
    assert (
        "daemon start --host 127.0.0.1 --port 41234" in json.loads(streams.err)["recovery_hints"][0]
    )
    assert cli.main(["daemon", "status", "--port", "65536"]) == 2
    assert json.loads(capsys.readouterr().err)["error_code"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "command,handler,result",
    [
        (["kit", "doctor"], "_cmd_doctor", {"ok": False, "error": "Missing dependency"}),
        (["kit", "benchmark"], "_cmd_bench", {"passed": False}),
        (["board", "validate", "demo.epro2"], "_cmd_validate", {"valid_parse": False}),
        (
            ["power", "solve", "demo.epro2"],
            "run_shared",
            {"ok": False, "error_code": "BRIDGE_OFFLINE"},
        ),
        (["signal", "impedance", "demo.epro2"], "run_shared", {"ok": False}),
        (["power", "scan", "demo.epro2"], "_cmd_scan_rails", {"ok": False}),
        (
            ["patch", "propose", "demo.epro2", "--apply"],
            "_cmd_patch",
            {"apply_status": "blocked_cli_unavailable"},
        ),
    ],
)
def test_failed_reports(command, handler, result, monkeypatch, capsys):
    monkeypatch.setattr(cli, handler, lambda *a, **kw: result)
    # Avoid the separate JLC format audit for a synthetic board.
    command = [s.replace("demo.epro2", "demo.kicad_pcb") for s in command]
    assert cli.main(command) == 1
    streams = capsys.readouterr()
    assert json.loads(streams.out) == result
    assert json.loads(streams.err)["ok"] is False


def test_vault_error_recovery(monkeypatch, capsys, tmp_path):
    def locked(*args, **kwargs):
        raise VaultDecryptionError("Vault authentication failed")

    monkeypatch.setattr(cli, "_cmd_validate", locked)
    assert cli.main(["board", "validate", "demo.kicad_pcb"]) == 1
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic["error_code"] == "VCS_VAULT_LOCKED"
    assert "matching local vault key" in diagnostic["recovery_hints"][0]
    board = tmp_path / "board.epro2"
    board.write_bytes(MAGIC_EPV1)
    (tmp_path / ".eprjphys").mkdir()
    (tmp_path / ".eprjphys/config.json").write_text("{}")
    with pytest.raises(McpToolError, match="workspace vault") as mismatch:
        vcs_service.resolve_effective_repo_root(board, str(tmp_path.parent))
    assert mismatch.value.error_code == "WORKSPACE_MISMATCH"
    assert str(tmp_path) not in str(mismatch.value)


def test_reject_local_output_alias_even_with_force(tmp_path, capsys):
    board = tmp_path / "original.json"
    board.write_text("{}")
    assert cli.main(["intent", "draft", str(board), "--output", str(board), "--force"]) == 2
    assert "distinct" in json.loads(capsys.readouterr().err)["error"]
    assert board.read_text() == "{}"


def test_mcp_root_guidance_is_private(tmp_path, monkeypatch):
    root = tmp_path / "private-root"
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(root))
    for validate in (
        board_service.validate_output_path,
        intent_service.validate_output_file_path,
        intent_service.validate_output_dir_path,
        vcs_service.validate_output_path,
    ):
        kwargs = (
            {}
            if validate == intent_service.validate_output_dir_path
            else {"allowed_suffixes": (".json",)}
        )
        with pytest.raises(ValueError, match="EPRJPHYS_MCP_OUTPUT_ROOT") as error:
            validate(str(tmp_path / "output.json"), **kwargs)
        assert str(tmp_path) not in str(error.value)
        assert validate(str(root / "output.json"), **kwargs) == root / "output.json"


def test_output_validators_reject_protected_metadata_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    meta_dir = tmp_path / ".eprjphys"
    meta_dir.mkdir()
    symlink_dir = tmp_path / "meta-link"
    try:
        symlink_dir.symlink_to(meta_dir, target_is_directory=True)
    except OSError:
        symlink_dir = None

    for validate in (
        board_service.validate_output_path,
        intent_service.validate_output_file_path,
        intent_service.validate_output_dir_path,
        vcs_service.validate_output_path,
    ):
        is_dir = validate == intent_service.validate_output_dir_path
        kwargs = {} if is_dir else {"allowed_suffixes": (".json", ".jsonl")}
        blocked_targets = [
            tmp_path / ".git" / ("out" if is_dir else "out.json"),
            tmp_path / ".eprjphys" / ("out" if is_dir else "locks.json"),
            tmp_path / ".EPRJPHYS" / ("out" if is_dir else "locks.jsonl"),
        ]
        if is_dir:
            blocked_targets.append(tmp_path / ".eprjphys")
        if symlink_dir is not None:
            blocked_targets.append(symlink_dir / ("out" if is_dir else "locks.jsonl"))
        for target in blocked_targets:
            with pytest.raises(ValueError, match=r"\.git|\.eprjphys"):
                validate(str(target), **kwargs)


def test_limit_contract_and_config_precedence(monkeypatch, tmp_path, capsys):
    parser = cli.build_parser()
    for argv in (["--limit", "0"], ["--limit", "201"], ["--top-n", "5"]):
        with pytest.raises(SystemExit) as error:
            parser.parse_args(["power", "solve", "board.epro2", *argv])
        assert error.value.code == 2
    for n in (1, 200):
        assert parser.parse_args(["power", "solve", "board.epro2", "--limit", str(n)]).limit == n
    capsys.readouterr()
    config = tmp_path / "study.yaml"
    config.write_text("limit: 6")
    seen = {}

    def fake_integrity(board, action, *, config, intent_path):
        seen.update(config)
        return {"ok": True}

    monkeypatch.setattr("eprjphys.cli.integrity.run_integrity", fake_integrity)
    argv = ["power", "crosstalk", "board.epro2", "--config", str(config)]
    assert cli.main(argv) == 0
    assert seen == {"top_k": 6}
    assert cli.main([*argv, "--limit", "2"]) == 0
    assert seen == {"top_k": 2}
    config.write_text("limit: -1")
    assert cli.main(argv) == 2
    assert "positive integer" in json.loads(capsys.readouterr().err)["error"]


def test_endpoint_override_skips_local_vault(monkeypatch, capsys):
    def no_local_vault():
        pytest.fail("explicit daemon mode must not inspect the local key")

    monkeypatch.setattr("eprjphys.core.vault_crypto.default_local_vault_key_path", no_local_vault)

    def stub(tool, local, board, *, cli_args, **kwargs):
        assert cli_args.port == 44678
        assert board is None
        return {"ok": False, "error_code": "INVALID_ARGUMENT", "message": "Invalid width"}

    monkeypatch.setattr(cli, "run_shared", stub)
    assert cli.main(["signal", "impedance", "--calc-width-mm", "-1", "--port", "44678"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "Invalid width"


def test_static_standard_config_is_explicit_and_probes_need_no_dynamic_flag(monkeypatch, capsys):
    assert (
        cli.main(
            [
                "kit",
                "info",
                "--mcp-config",
                "stdio",
                "--profile",
                "standard",
                "--dynamic-toolsets",
                "false",
            ]
        )
        == 0
    )
    entry = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]
    assert entry["args"][-2:] == ["--dynamic-toolsets", "false"]

    observed = {}

    def tunnel(**kwargs):
        observed.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_stdio_tunnel", tunnel)
    assert cli.main(["mcp", "stdio", "--profile", "pcb-probes"]) == 0
    assert observed["profile"] == "pcb-probes"
    assert observed["dynamic_toolsets"] is False
    assert observed["daemon_config"].extra_args == ()


def test_cli_cold_start_avoids_heavy_imports_and_matches_full_help():
    import subprocess
    import sys

    probe = """
import json, sys
from eprjphys.cli.main import _build_parser_for_argv
for argv in (['--help'], ['--version'], ['kit', 'info'], ['daemon', 'status']):
    _build_parser_for_argv(argv)
heavy = [
    m for m in (
        'eprjphys.mcp',
        'eprjphys.pipeline',
        'eprjphys.solvers',
        'numpy',
        'scipy',
        'shapely',
        'yaml',
    )
    if m in sys.modules
]
print(json.dumps(heavy))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert json.loads(proc.stdout) == []
    assert cli._build_parser_for_argv(["--help"]).format_help() == cli.build_parser().format_help()


def test_unified_outcome_error_envelopes(capsys):
    from eprjphys.cli import outcome

    assert outcome.result_exit_code({"ok": True}) == 0
    assert capsys.readouterr().err == ""

    assert outcome.exception_exit_code(ValueError("bad param"), pretty=False, sanitize=False) == 2
    err = json.loads(capsys.readouterr().err)
    assert err["ok"] is False and err["error_code"] == "INVALID_ARGUMENT"

    assert outcome.exception_exit_code(VaultDecryptionError("locked"), pretty=False) == 1
    verr = json.loads(capsys.readouterr().err)
    assert verr["error_code"] == "VCS_VAULT_LOCKED"
    assert verr["recovery_hints"]


@pytest.mark.parametrize(
    "argv",
    [
        ["--pretty", "board", "inspect", "demo.epro2"],
        ["--pretty", "power", "pdn-impedance", "demo.epro2"],
        ["--pretty", "signal", "waveform", "demo.epro2"],
        ["board", "inspect", "demo.epro2", "--pretty"],
        ["power", "pdn-impedance", "demo.epro2", "--pretty"],
        ["signal", "waveform", "demo.epro2", "--pretty"],
    ],
)
def test_global_pretty_before_subcommand_preserved_across_all_subparsers(argv):
    parser = cli._build_parser_for_argv(argv)
    args = parser.parse_args(argv)
    assert getattr(args, "pretty", False) is True


def test_daemon_exit_code_facade_helpers_are_monkeypatchable(monkeypatch):
    seen: list[str] = []

    def fake_status(_cfg):
        return cli.daemon_mod.DaemonStatus(state="offline", ok=False, host="127.0.0.1", port=41234)

    def fake_result_exit(result, *, failure=None, pretty=False):
        seen.append(f"result:{result.get('state')}:{bool(failure)}:{pretty}")
        return 7

    def fake_exc_exit(exc, *, pretty=False):
        seen.append(f"exc:{type(exc).__name__}:{pretty}")
        return 9

    monkeypatch.setattr(cli.daemon_mod, "status", fake_status)
    monkeypatch.setattr(cli, "_daemon_result_exit_code", fake_result_exit)
    assert cli.main(["daemon", "status", "--port", "41234"]) == 7

    monkeypatch.setattr(cli, "_daemon_exception_exit_code", fake_exc_exit)
    assert cli.main(["daemon", "status", "--port", "65536"]) == 9
    assert seen == ["result:offline:True:False", "exc:ValueError:False"]


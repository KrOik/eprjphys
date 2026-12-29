"""Verify setup version sync, bundled agent guide, and MCP CLI config commands.

Frontend ``engineSetupCommands()`` generation and URL rejection are covered in
``jlc-extension/tests/extension_setup_guide.test.mjs``.
"""

from __future__ import annotations

import json
import shlex
import tomllib
from pathlib import Path

import pytest

from eprjphys.cli.main import main

ROOT = Path(__file__).resolve().parents[1]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_setup_versions_and_bundled_guide(capsys: pytest.CaptureFixture[str]) -> None:
    project = tomllib.loads(_read("pyproject.toml"))
    version = project["project"]["version"]
    server = json.loads(_read("server.json"))
    assert server["version"] == version
    assert {pkg["version"] for pkg in server["packages"]} == {version}
    extension = json.loads(_read("jlc-extension/extension.json"))
    assert _read("jlc-extension/CHANGELOG.md").startswith("# " + extension["version"] + "\n")
    assert json.loads(_read("docs/guide/package.json"))["version"] == version
    lock = json.loads(_read("docs/guide/package-lock.json"))
    assert lock["version"] == lock["packages"][""]["version"] == version
    guide = "skills/eprjphys/AGENT-SETUP.md"
    wheel = project["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["force-include"][guide] == f"eprjphys/{guide}"
    assert main(["kit", "info", "--agent-setup"]) == 0
    assert capsys.readouterr().out.strip() == _read(guide).strip()


@pytest.mark.parametrize(
    ("host", "port"),
    [("127.0.0.1", "49620"), ("localhost", "51515"), ("::1", "51515")],
)
def test_mcp_setup_cli_commands_round_trip(
    host: str, port: str, capsys: pytest.CaptureFixture[str]
) -> None:
    suffix = "" if (host == "127.0.0.1" and port == "49620") else f" --host {host} --port {port}"
    for key, cmd in (
        ("config", f"eprjphys kit info --mcp-config stdio{suffix}"),
        ("codex", f"eprjphys kit info --codex-config stdio{suffix}"),
    ):
        assert main(shlex.split(cmd)[1:]) == 0
        output = capsys.readouterr().out
        if key == "config":
            entry = json.loads(output)["mcpServers"]["eprjphys"]
        else:
            entry = tomllib.loads(output)["mcp_servers"]["eprjphys"]
        args = entry["args"]
        assert "stdio" in args and "--dynamic-toolsets" in args
        assert "pcb-probes" not in args and "--enable-unsafe" not in args
        if port != "49620":
            assert args[args.index("--port") + 1] == port
            assert args[args.index("--host") + 1] == host

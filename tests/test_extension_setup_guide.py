"""Exercise the commands actually shown by the EDA panel against the Python CLI."""

import json
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from eprjphys.cli.main import main

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "jlc-extension" / "iframe" / "src"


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


@pytest.mark.node
@pytest.mark.parametrize("mode", ["dev", "release"])
def test_panel_commands_round_trip(
    mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the extension setup commands")
    version = json.loads(_read("jlc-extension/extension.json"))["version"]
    engine_version = tomllib.loads(_read("pyproject.toml"))["project"]["version"]
    js = (SRC / "js" / "core_state.js").read_text(encoding="utf-8")
    js = js.replace("__EPRJPHYS_VERSION__", version).replace("__EPRJPHYS_BUILD_CHANNEL__", mode)
    js = js.replace("__EPRJPHYS_ATTESTATION_FP__", "0de81f3d7120800d:test")
    js += """
const assert = require('node:assert/strict');
for (const url of ['https://127.0.0.1', 'https://remote.invalid', 'http://example.org',
                   'http://localhost:0','http://localhost:70000','http://127.0.0.1; echo hi',
                   'http://name:token@localhost', 'http://localhost/path', 'bad url']) {
  assert.equal(engineSetupCommands(url), null, url);
}
console.log(JSON.stringify(['', 'http://localhost:51515/', 'http://[::1]:51515']
                            .map(engineSetupCommands)));
"""
    data = subprocess.run(
        [node, "-"], input=js, encoding="utf-8", capture_output=True, check=True, cwd=SRC
    )
    commands = json.loads(data.stdout)
    file = f"eprjphys-{engine_version}-py3-none-any.whl"
    wheel = (
        f".\\{file}"
        if mode == "dev"
        else f"https://github.com/KrOik/eprjphys/releases/download/v{version}/{file}"
    )
    for command, host in zip(commands, ["127.0.0.1", "localhost", "::1"], strict=True):
        port = "49620" if host == "127.0.0.1" else "51515"
        assert command["install"] == (
            f'uv tool install --python ">=3.11" --reinstall-package eprjphys "{wheel}"'
        )
        assert command["pip"] == f'python -m pip install "{wheel}"'
        assert command["start"] == f"eprjphys daemon start --host {host} --port {port}"
        assert "AGENT-SETUP.md" in command["prompt"]
        assert file in command["prompt"]
        assert version in command["prompt"] and port in command["prompt"]
        assert "--enable-unsafe" not in command["prompt"]
        for key in ("config", "codex"):
            assert command[key] in command["prompt"]
            assert main(shlex.split(command[key])[1:]) == 0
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

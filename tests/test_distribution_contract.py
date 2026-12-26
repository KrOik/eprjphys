"""Regression tests for the shared engine, distribution version and public copy."""

from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys import __version__
from eprjphys.server import build_info, daemon

ROOT = Path(__file__).resolve().parents[1]
check_versions = runpy.run_path(str(ROOT / "scripts/check_versions.py"))["check_versions"]


@pytest.fixture
def checkout(tmp_path):
    for name in (
        "pyproject.toml",
        "uv.lock",
        "server.json",
        "CHANGELOG.md",
        "README.md",
        "jlc-extension/extension.json",
        "jlc-extension/CHANGELOG.md",
        "jlc-extension/package.json",
        "jlc-extension/package-lock.json",
        "docs/guide/package.json",
        "docs/guide/package-lock.json",
    ):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    return tmp_path


def test_version_sync_updates_only_the_project_and_all_mcp_transports(checkout):
    assert check_versions() == __version__
    descriptor = checkout / "server.json"
    data = json.loads(descriptor.read_text("utf-8"))
    data["packages"][1]["version"] = "0.0.1"
    descriptor.write_text(json.dumps(data), "utf-8")
    lock = checkout / "jlc-extension/package-lock.json"
    before = json.loads(lock.read_text("utf-8"))
    data = json.loads(lock.read_text("utf-8"))
    data["packages"][""]["version"] = "0.0.2"
    lock.write_text(json.dumps(data), "utf-8")
    with pytest.raises(ValueError, match="server.json"):
        check_versions(checkout)
    assert check_versions(checkout, sync=True) == __version__
    assert json.loads(lock.read_text("utf-8")) == before
    assert json.loads(descriptor.read_text("utf-8")) == json.loads(
        (ROOT / "server.json").read_text("utf-8")
    )


@pytest.mark.parametrize("name", ["CHANGELOG.md", "jlc-extension/CHANGELOG.md", "uv.lock"])
def test_version_sync_does_not_forge_release_notes_or_dependency_lock(checkout, name):
    path = checkout / name
    stale = path.read_text("utf-8").replace(__version__, "0.0.0")
    path.write_text(stale, "utf-8")
    with pytest.raises(ValueError, match=name):
        check_versions(checkout, sync=True)
    assert path.read_text("utf-8") == stale


@pytest.mark.parametrize(
    "name",
    ["skills/eprjphys/SKILL.md", "docs/ci-templates/pipeline.yml", ".github/workflows/ci.yml"],
)
def test_public_copy_guard_leaves_internal_adapters_alone(checkout, name):
    internal = checkout / "src/eprjphys/adapters/kicad_pcb.py"
    internal.parent.mkdir(parents=True)
    internal.write_text("# internal support", "utf-8")
    assert check_versions(checkout) == __version__
    path = checkout / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("KiCaD", "utf-8")
    with pytest.raises(ValueError, match="unadvertised"):
        check_versions(checkout)


def test_mcp_discovery_does_not_advertise_internal_adapters():
    contract = runpy.run_path(str(ROOT / "scripts/check_tool_contract.py"))
    tools = contract["create_mcp_server"](enable_unsafe=True).catalog.all_tools
    private_format = runpy.run_path(str(ROOT / "scripts/check_versions.py"))["PRIVATE_FORMAT"]
    for tool in tools:
        for documented in (False, True):
            payload = contract["list_payload"]([tool], documented=documented)
            assert not private_format.search(payload), tool.name


def test_minor_version_does_not_trigger_daemon_rollover(monkeypatch):
    monkeypatch.delenv(build_info.ABI_FINGERPRINT_ENV, raising=False)
    monkeypatch.setattr(build_info, "_load_compiled_build_constants", lambda: None)
    cfg = daemon.DaemonConfig()
    monkeypatch.setattr(daemon, "verify_listener", lambda st: None)
    fp = build_info.get_abi_fingerprint()
    payload = dict(
        service=daemon.DAEMON_SERVICE_NAME,
        protocol_version=1,
        pid=77,
        port=cfg.port,
        instance_id="instance",
        lifecycle_state="READY",
        abi_fingerprint=fp,
        draining=False,
    )
    status = daemon.DaemonStatus(
        state="running",
        ok=True,
        host=cfg.host,
        port=cfg.port,
        pid=77,
        version=__version__ + "-dev",
        service=daemon.DAEMON_SERVICE_NAME,
        payload=payload,
    )
    for minor in (11, 12, 13, 14):
        monkeypatch.setattr(
            build_info,
            "sys",
            SimpleNamespace(
                modules=sys.modules,
                platform=sys.platform,
                implementation=sys.implementation,
                version_info=SimpleNamespace(major=3, minor=minor),
            ),
        )
        target = build_info.get_abi_fingerprint()
        daemon.require_compatible(status, cfg, expected_abi=target, check_mcp=False)
        assert not daemon._needs_rollover(status, target)
    for bad, code in [
        (replace(status, version="0.0.1"), "DAEMON_ABI_MISMATCH"),
        (replace(status, payload={**payload, "abi_fingerprint": "other"}), "DAEMON_ABI_MISMATCH"),
        (replace(status, payload={**payload, "protocol_version": 2}), "DAEMON_IDENTITY_UNVERIFIED"),
        (replace(status, payload={**payload, "draining": True}), "DAEMON_DRAINING"),
    ]:
        with pytest.raises(daemon.DaemonError) as exc:
            daemon.require_compatible(bad, cfg, expected_abi=fp, check_mcp=False)
        assert exc.value.code == code


def test_installed_python_interpreters_agree_on_the_fingerprint(monkeypatch, tmp_path):
    monkeypatch.delenv(build_info.ABI_FINGERPRINT_ENV, raising=False)
    roots = [ROOT / "src"]
    if packaged := os.getenv("EPRJPHYS_TEST_EEXT"):
        wheel = Path(packaged).with_name(f"eprjphys-{__version__}-py3-none-any.whl")
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(tmp_path)
        roots.append(tmp_path)
    interpreters = {sys.executable}
    if shutil.which("uv"):
        for minor in ("3.11", "3.12", "3.13", "3.14"):
            result = subprocess.run(
                ["uv", "python", "find", "--no-python-downloads", "--system", minor],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                interpreters.add(result.stdout.strip())
    if os.getenv("EPRJPHYS_REQUIRE_CROSS_PYTHON") == "1":
        assert len(interpreters) >= 2, "Install at least two supported Python versions"
    for root in roots:
        expected = build_info.get_abi_fingerprint() if root == ROOT / "src" else None
        versions = set()
        for python in interpreters:
            result = subprocess.run(
                [
                    python,
                    "-I",
                    "-c",
                    (
                        "import sys; sys.path.insert(0, sys.argv[1]); "
                        "from eprjphys.server.build_info import get_abi_fingerprint; "
                        "import eprjphys; print(sys.version_info.minor, eprjphys.__version__, "
                        "get_abi_fingerprint())"
                    ),
                    os.fspath(root),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            minor, version, fingerprint = result.stdout.strip().split()
            versions.add(minor)
            assert version == __version__
            if expected is None:
                expected = fingerprint
            assert fingerprint == expected, python
        if os.getenv("EPRJPHYS_REQUIRE_CROSS_PYTHON") == "1":
            assert len(versions) >= 2, "Python installations must differ by minor version"

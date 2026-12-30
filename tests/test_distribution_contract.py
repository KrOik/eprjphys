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
from eprjphys.vcs.ci.emitters import emit_sarif_210

ROOT = Path(__file__).resolve().parents[1]
check_versions = runpy.run_path(str(ROOT / "scripts/check_versions.py"))["check_versions"]
compliance_mod = runpy.run_path(str(ROOT / "scripts/check_compliance.py"))
check_compliance = compliance_mod["check_compliance"]
collect_compliance_issues = compliance_mod["collect_compliance_issues"]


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


@pytest.fixture
def compliance_checkout(tmp_path: Path) -> Path:
    for name in (
        "pyproject.toml",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "server.json",
        "jlc-extension/extension.json",
        "jlc-extension/build_iframe.py",
        "jlc-extension/build_eext.py",
        "src/eprjphys/demo/demo_snapshot.json",
        "docs/guide/.vitepress/landing.mts",
        "scene/offline.js",
        "src/eprjphys/vcs/ci/emitters.py",
        "netlify.toml",
        "README.md",
        "docs/guide/disclaimer.md",
    ):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    return tmp_path


def test_compliance_script_passes_on_repository():
    assert collect_compliance_issues(ROOT) == []
    check_compliance(ROOT)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_compliance.py")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "PASSED" in proc.stdout


def test_compliance_rejects_missing_netlify_security_headers(compliance_checkout: Path):
    netlify = compliance_checkout / "netlify.toml"
    text = netlify.read_text(encoding="utf-8")
    netlify.write_text(
        "\n".join(line for line in text.splitlines() if "Content-Security-Policy" not in line),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Content-Security-Policy"):
        check_compliance(compliance_checkout)

    netlify.write_text(
        '[[headers]]\n  for = "/assets/*"\n  [headers.values]\n    Cache-Control = "public"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing global"):
        check_compliance(compliance_checkout)


def test_compliance_rejects_stale_owner_strings(compliance_checkout: Path):
    server_json = compliance_checkout / "server.json"
    original_server = server_json.read_text(encoding="utf-8")
    server_json.write_text(
        original_server.replace("io.github.KrOik/eprjphys", "io.github.eprjphys/eprjphys"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="server.json"):
        check_compliance(compliance_checkout)
    server_json.write_text(original_server, encoding="utf-8")

    emitters = compliance_checkout / "src/eprjphys/vcs/ci/emitters.py"
    original_emitters = emitters.read_text(encoding="utf-8")
    emitters.write_text(
        original_emitters.replace(
            "https://github.com/KrOik/eprjphys", "https://github.com/eprjphys/eprjphys"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="emitters.py"):
        check_compliance(compliance_checkout)
    emitters.write_text(original_emitters, encoding="utf-8")

    ext_json = compliance_checkout / "jlc-extension/extension.json"
    ext_data = json.loads(ext_json.read_text(encoding="utf-8"))
    ext_data["repository"]["url"] = "https://github.com/other/eprjphys"
    ext_json.write_text(json.dumps(ext_data), encoding="utf-8")
    with pytest.raises(ValueError, match="extension.json"):
        check_compliance(compliance_checkout)


def test_compliance_rejects_missing_license_files_and_legacy_pyproject_metadata(
    compliance_checkout: Path,
):
    notices = compliance_checkout / "THIRD_PARTY_NOTICES.md"
    notices.unlink()
    with pytest.raises(ValueError, match="THIRD_PARTY_NOTICES.md"):
        check_compliance(compliance_checkout)
    shutil.copyfile(ROOT / "THIRD_PARTY_NOTICES.md", notices)

    pyproject = compliance_checkout / "pyproject.toml"
    original = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(
        original.replace('license = "Apache-2.0"', 'license = { text = "Apache-2.0" }'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SPDX string"):
        check_compliance(compliance_checkout)

    pyproject.write_text(
        original.replace(
            '    "Development Status :: 4 - Beta",',
            '    "Development Status :: 4 - Beta",\n'
            '    "License :: OSI Approved :: Apache Software License",',
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="License ::"):
        check_compliance(compliance_checkout)


def test_compliance_rejects_gpl_tokens_and_incomplete_web_notices(
    compliance_checkout: Path,
):
    for rel, old, new in (
        ("pyproject.toml", None, "\n# LICENSES/GPL-3.0-only.txt\n"),
        ("jlc-extension/extension.json", '"Apache-2.0"', '"GPL-3.0-only"'),
        (
            "src/eprjphys/demo/demo_snapshot.json",
            '"offline-demo-reference-2layer"',
            '"offline-demo-stm32f103"',
        ),
        ("jlc-extension/build_iframe.py", None, "\n# GPL-3.0\n"),
    ):
        target = compliance_checkout / rel
        original = target.read_text(encoding="utf-8")
        mutated = original + new if old is None else original.replace(old, new, 1)
        assert mutated != original, rel
        target.write_text(mutated, encoding="utf-8")
        issues = collect_compliance_issues(compliance_checkout)
        assert any(rel in item and "forbidden GPL-3.0" in item for item in issues), issues
        target.write_text(original, encoding="utf-8")

    for rel, removed in (
        ("docs/guide/.vitepress/landing.mts", "@tscircuit/circuit-to-canvas"),
        ("scene/offline.js", "InteractiveHtmlBom"),
    ):
        target = compliance_checkout / rel
        original = target.read_text(encoding="utf-8")
        target.write_text(original.replace(removed, "REMOVED"), encoding="utf-8")
        issues = collect_compliance_issues(compliance_checkout)
        assert any(rel in item and removed in item for item in issues), issues
        target.write_text(original, encoding="utf-8")


def test_emit_sarif_210_uses_canonical_information_uri():
    payload = emit_sarif_210(
        {
            "board": "demo.epro2",
            "target": "signoff",
            "status": "pass",
            "exit_code": 0,
            "findings": [],
        }
    )
    doc = json.loads(payload)
    driver = doc["runs"][0]["tool"]["driver"]
    assert driver["informationUri"] == "https://github.com/KrOik/eprjphys"


def test_compliance_rejects_missing_trademark_attributions(compliance_checkout: Path):
    for rel, mark in (
        ("README.md", "Keysight ADS"),
        ("docs/guide/disclaimer.md", "立创·地阔星"),
        ("README.md", "KiCad"),
        ("docs/guide/disclaimer.md", "STM32F103"),
    ):
        path = compliance_checkout / rel
        original = path.read_text(encoding="utf-8")
        path.write_text(original.replace(mark, ""), encoding="utf-8")
        with pytest.raises(ValueError, match=mark):
            check_compliance(compliance_checkout)
        path.write_text(original, encoding="utf-8")


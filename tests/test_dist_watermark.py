"""Tests for EPWM v1 distribution watermarking across build_info, build_eext, and Release Shield."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core import watermark as wm
from eprjphys.server import build_info

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
BUILD_EEXT_PY = EXT_DIR / "build_eext.py"
DIST_INDEX_JS = EXT_DIR / "dist" / "index.js"
LOGO_PNG = EXT_DIR / "images" / "logo.png"
IFRAME_HTML = EXT_DIR / "iframe" / "index.html"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_build_eext():
    spec = importlib.util.spec_from_file_location("_test_build_eext", BUILD_EEXT_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_jlc_engine_bundle_uses_python_project_version(tmp_path: Path) -> None:
    from types import SimpleNamespace

    _, _, adapter, _ = _load_release_shield_modules()
    config = SimpleNamespace(repo_root=tmp_path)
    builder = _load_build_eext()
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.4.1"\n', encoding="utf-8")
    runs = tmp_path / ".local" / "runs"
    runs.mkdir(parents=True)
    wheel = runs / "eprjphys-0.4.1-py3-none-any.whl"
    wheel.touch()
    (runs / "eprjphys-0.4.2-py3-none-any.whl").touch()
    assert adapter._engine_bundle(config, builder, tmp_path, embed=True) == ("0.4.1", wheel)
    assert adapter._engine_bundle(config, builder, tmp_path, embed=False) == ("0.4.1", None)


def _load_release_shield_modules():
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    pytest.importorskip("release_shield", reason="Optional release tooling is not installed")
    from release_shield import cli, config, jlc_plugin_adapter, windows_engine_adapter

    return cli, config, jlc_plugin_adapter, windows_engine_adapter


# ---------------------------------------------------------------------------
# 1. src/eprjphys/server/build_info.py
# ---------------------------------------------------------------------------


def test_build_info_distribution_seal_precedence_and_compat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(build_info, "DEFAULT_DISTRIBUTION_SEAL", None)
    monkeypatch.delenv(build_info.DIST_SEAL_ENV, raising=False)

    assert build_info.get_distribution_seal() is None
    unsealed_info = build_info.get_build_info(repo_root=REPO_ROOT)
    assert set(unsealed_info.keys()) == {"version", "build_stamp", "git_commit"}

    # Env var populates get_distribution_seal() and get_build_info()["distribution_seal"]
    monkeypatch.setenv(build_info.DIST_SEAL_ENV, "  epwm1.envseal0123456789abcd  ")
    assert build_info.get_distribution_seal() == "epwm1.envseal0123456789abcd"
    env_info = build_info.get_build_info(repo_root=REPO_ROOT)
    assert env_info["distribution_seal"] == "epwm1.envseal0123456789abcd"

    # Module-level constant wins over env var
    monkeypatch.setattr(build_info, "DEFAULT_DISTRIBUTION_SEAL", "epwm1.constseal0123456789ab")
    assert build_info.get_distribution_seal() == "epwm1.constseal0123456789ab"
    const_info = build_info.get_build_info(repo_root=REPO_ROOT)
    assert const_info["distribution_seal"] == "epwm1.constseal0123456789ab"


def test_build_info_remains_pure_stdlib() -> None:
    src_path = REPO_ROOT / "src" / "eprjphys" / "server" / "build_info.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "numpy" not in imported
    assert "eprjphys" not in imported
    assert imported <= sys.stdlib_module_names


# ---------------------------------------------------------------------------
# 2. jlc-extension/dist/index.js & jlc-extension/build_eext.py
# ---------------------------------------------------------------------------


def test_build_eext_watermarks_archive_logo_and_js_without_mutating_sources(
    tmp_path: Path,
) -> None:
    orig_hashes = {
        DIST_INDEX_JS: _sha256(DIST_INDEX_JS),
        LOGO_PNG: _sha256(LOGO_PNG),
        IFRAME_HTML: _sha256(IFRAME_HTML),
    }

    out_eext = tmp_path / "chan_test.eext"
    stamp = "0.1.0+abc1234+202612120200"
    channel = "test-chan"

    proc = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--output",
            str(out_eext),
            "--build-stamp",
            stamp,
            "--watermark-channel",
            channel,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"build_eext failed:\n{proc.stdout}\n{proc.stderr}"
    assert out_eext.is_file()

    # Source files on disk must be untouched byte-for-byte.
    for path, expected_hash in orig_hashes.items():
        assert _sha256(path) == expected_hash, f"Tracked source mutated: {path}"

    expected_install_fp = wm.compute_install_fp(channel)
    expected_build_fp = wm.compute_build_fp(build_stamp=stamp, channel=channel)

    # Whole archive extraction
    archive_payload = wm.extract_watermark(out_eext)
    assert archive_payload is not None
    assert archive_payload.mac_valid is True
    assert archive_payload.surface == "release_dist"
    assert archive_payload.carrier == "dist_archive"
    assert archive_payload.install_fp == expected_install_fp
    assert archive_payload.build_fp == expected_build_fp

    # All 3 layers present and aligned
    layers = wm.extract_zip_watermarks(out_eext)
    assert {"zip_extra", "png:images/logo.png", "seal:dist/index.js"} <= set(layers.keys())
    for layer_payload in layers.values():
        assert layer_payload.mac_valid is True
        assert layer_payload.surface == "release_dist"
        assert layer_payload.install_fp == expected_install_fp
        assert layer_payload.build_fp == expected_build_fp
        assert layer_payload.epoch_minute == archive_payload.epoch_minute

    expected_seal = wm.encode_payload_seal(layers["zip_extra"])

    # Standalone extracted logo.png verifies cleanly
    with zipfile.ZipFile(out_eext, "r") as zf:
        extracted_logo = zf.read("images/logo.png")
        packaged_js = zf.read("dist/index.js").decode("utf-8")

    logo_payload = wm.extract_watermark(extracted_logo)
    assert logo_payload is not None
    assert logo_payload.mac_valid is True
    assert logo_payload.carrier == "dwt_dct_svd"
    assert logo_payload.install_fp == expected_install_fp
    assert logo_payload.build_fp == expected_build_fp
    assert logo_payload.epoch_minute == archive_payload.epoch_minute

    assert wm.EPWM_DIST_SEAL_PLACEHOLDER not in packaged_js
    assert expected_seal in packaged_js

    # Packaged dist/index.js exposes distSeal in both getBuildInfo() and getClientIdentity()
    node_script = (
        "const fs = require('node:fs');"
        "const code = fs.readFileSync(0, 'utf8');"
        "const ext = new Function(code + '; return edaEsbuildExportName;')();"
        "Promise.resolve(ext.getClientIdentity()).then((ident) => {"
        "  console.log(JSON.stringify({ build: ext.getBuildInfo(), ident }));"
        "});"
    )
    node_proc = subprocess.run(
        ["node", "-e", node_script],
        input=packaged_js,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert node_proc.returncode == 0, node_proc.stderr
    parsed = json.loads(node_proc.stdout.strip().splitlines()[-1])
    assert parsed["build"]["buildStamp"] == stamp
    assert parsed["build"]["distSeal"] == expected_seal
    assert parsed["ident"]["distSeal"] == expected_seal


def test_build_eext_graceful_fallback_without_watermark_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_build_eext()
    monkeypatch.setattr(mod, "_load_watermark_module", lambda _root: None)

    out_eext = tmp_path / "fallback.eext"
    mod.build_eext(EXT_DIR, out_eext, build_stamp="0.1.0+fallback+202612120200")
    assert out_eext.is_file()
    with zipfile.ZipFile(out_eext, "r") as zf:
        assert zf.read("images/logo.png") == LOGO_PNG.read_bytes()
        assert "__EPRJPHYS_DIST_SEAL__" not in zf.read("dist/index.js").decode("utf-8")


# ---------------------------------------------------------------------------
# 3. Release Shield adapters & CLI --channel forwarding
# ---------------------------------------------------------------------------


def test_windows_engine_staging_seal_injection_and_zip_watermark(tmp_path: Path) -> None:
    _, cfg_mod, _, eng_mod = _load_release_shield_modules()
    cfg = cfg_mod.load_config()
    orig_build_info_hash = _sha256(REPO_ROOT / "src" / "eprjphys" / "server" / "build_info.py")

    staging_dir = tmp_path / "staging"
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)

    staged = eng_mod._stage_engine_source(
        cfg,
        staging_dir,
        "0.1.0",
        channel="partner-win",
    )
    assert staged.stamp_injected is True
    assert staged.seal_injected is True
    assert staged.dist_seal.startswith(wm.EPWM_SEAL_PREFIX)

    # Original build_info.py on disk must remain untouched.
    assert _sha256(REPO_ROOT / "src" / "eprjphys" / "server" / "build_info.py") == (
        orig_build_info_hash
    )

    # Import the staged package as a unit, without the development checkout.
    assert _sha256(staged.staged_pkg / "server/build_info.py") == orig_build_info_hash
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import sys, json; sys.path.insert(0, sys.argv[1]); "
                "from eprjphys.server.build_info import get_build_info; "
                "print(json.dumps(get_build_info()))"
            ),
            str(staged.engine_src_root),
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    staged_info = json.loads(result.stdout)
    assert staged_info["version"] == "0.1.0"
    assert staged_info["distribution_seal"] == staged.dist_seal
    assert staged_info["build_stamp"] == staged.build_stamp

    decoded_seal = wm.decode_payload_seal(staged.dist_seal)
    assert decoded_seal is not None and decoded_seal.mac_valid is True
    assert decoded_seal.surface == "release_dist"
    assert decoded_seal.install_fp == wm.compute_install_fp("partner-win")

    # Package dummy engine dist dir -> embed 0x4550 ZIP watermark -> verify & ledger
    dist_dir = tmp_path / "nuitka.dist"
    dist_dir.mkdir()
    (dist_dir / eng_mod.ENGINE_EXE_NAME).write_bytes(b"MZ")
    warnings: list[str] = []
    eng_mod.write_release_extras(dist_dir, demo_board_source=None, warnings=warnings)
    zip_path = tmp_path / eng_mod.ENGINE_ZIP_NAME
    eng_mod._zip_dist_dir(dist_dir, zip_path)

    wm_info = eng_mod._watermark_and_verify_engine_zip(
        zip_path,
        repo_root=REPO_ROOT,
        payload=staged.wm_payload,
        expected_channel="partner-win",
    )
    assert wm_info["verified"] is True
    assert wm_info["dist_seal"] == staged.dist_seal
    assert wm_info["install_fp"] == wm.compute_install_fp("partner-win")

    # UTF-8 flag bit preserved on Chinese launcher after embed_zip_watermark
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = {info.filename: info for info in zf.infolist()}
        assert infos[eng_mod.ENGINE_START_CMD_NAME].flag_bits & 0x800

    ledger_path = eng_mod._append_watermark_ledger(
        vault_dir,
        version="0.1.0",
        entry={"adapter": "windows_engine_adapter", "dist_seal": staged.dist_seal},
    )
    assert ledger_path == vault_dir / "watermark_ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert len(ledger["entries"]) == 1
    assert ledger["entries"][0]["dist_seal"] == staged.dist_seal


def test_jlc_adapter_verify_packaged_eext_and_cli_channel_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli_mod, cfg_mod, jlc_mod, _ = _load_release_shield_modules()

    # CLI --channel parsing & forwarding to both adapters
    parser = cli_mod.build_parser()
    parsed = parser.parse_args(
        ["build", "--version", "0.1.0", "--profile", "balanced", "--channel", "oem-beta"]
    )
    assert parsed.channel == "oem-beta"

    captured: dict[str, Any] = {}

    class _FakeJlc:
        @staticmethod
        def build_protected_eext(
            config: Any, *, version: str, profile: str, channel: str | None = None
        ) -> Any:
            captured["jlc"] = (version, profile, channel)
            return cfg_mod.AdapterResult(name="jlc_plugin_adapter", ok=True)

    class _FakeEng:
        @staticmethod
        def build_protected_engine(
            config: Any, *, version: str, profile: str, channel: str | None = None
        ) -> Any:
            captured["engine"] = (version, profile, channel)
            return cfg_mod.AdapterResult(name="windows_engine_adapter", ok=True)

    def _fake_import(name: str) -> Any:
        if name == "jlc_plugin_adapter":
            return _FakeJlc
        if name == "windows_engine_adapter":
            return _FakeEng
        raise AssertionError(f"Unexpected adapter: {name}")

    cfg = cfg_mod.load_config()
    cfg.work_root = tmp_path / "shield_work"
    monkeypatch.setattr(cli_mod, "_import_adapter", _fake_import)
    rc = cli_mod._cmd_build(
        cfg,
        profile="balanced",
        version="0.1.0",
        channel="oem-beta",
        skip_eext=False,
        skip_engine=False,
        skip_verify=True,
        as_json=True,
    )
    assert rc == 0
    assert captured["jlc"] == ("0.1.0", "balanced", "oem-beta")
    assert captured["engine"] == ("0.1.0", "balanced", "oem-beta")

    # _verify_packaged_eext verifies archive + logo.png + Node VM distSeal
    mod = _load_build_eext()
    stamp = "0.1.0+verify1+202612120200"
    out_eext = tmp_path / "verified.eext"
    mod.build_eext(EXT_DIR, out_eext, build_stamp=stamp, watermark_channel="oem-beta")
    manifest = json.loads((EXT_DIR / "extension.json").read_text(encoding="utf-8"))
    register_fns = jlc_mod._extract_header_menu_register_fns(manifest)

    verify_info = jlc_mod._verify_packaged_eext(
        out_eext,
        src_ext_dir=EXT_DIR,
        expected_stamp=stamp,
        expected_channel="oem-beta",
        register_fns=register_fns,
        obfuscate_enabled=False,
        node_bin="node",
        staging_dir=tmp_path,
        repo_root=REPO_ROOT,
    )
    assert verify_info["zip_valid"] is True
    wm_v = verify_info["watermark_verification"]
    assert wm_v["verified"] is True
    assert wm_v["channel"] == "oem-beta"
    assert wm_v["install_fp"] == wm.compute_install_fp("oem-beta")
    assert verify_info["runtime_vm_check"]["buildInfo"]["distSeal"] == wm_v["dist_seal"]

    # Wrong expected channel must be rejected
    with pytest.raises(ValueError, match="install_fp mismatch"):
        jlc_mod._verify_packaged_eext(
            out_eext,
            src_ext_dir=EXT_DIR,
            expected_stamp=stamp,
            expected_channel="wrong-channel",
            register_fns=register_fns,
            obfuscate_enabled=False,
            node_bin="node",
            staging_dir=tmp_path,
            repo_root=REPO_ROOT,
        )

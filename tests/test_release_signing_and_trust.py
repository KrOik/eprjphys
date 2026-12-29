"""Tests for Ed25519 release signing, artifact-hash attestation, and fail-closed -dev trust."""

from __future__ import annotations

import ast
import base64
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from eprjphys.cli.main import build_parser
from eprjphys.server import release_trust as rt
from eprjphys.server.http_bridge import create_bridge_server

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"


# ---------------------------------------------------------------------------
# 1. Pure-stdlib guarantee & RFC 8032 Ed25519 Official Test Vectors (§7.1)
# ---------------------------------------------------------------------------
def test_release_trust_remains_pure_stdlib() -> None:
    src_path = REPO_ROOT / "src" / "eprjphys" / "server" / "release_trust.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "eprjphys" not in imported
    assert "numpy" not in imported
    assert imported <= sys.stdlib_module_names


@pytest.mark.parametrize(
    ("seed_hex", "pub_hex", "msg_hex", "sig_hex"),
    [
        # RFC 8032 Section 7.1 TEST 1 (empty message)
        (
            "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
            "",
            (
                "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
            ),
        ),
        # RFC 8032 Section 7.1 TEST 2 (1-byte message 0x72)
        (
            "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
            "72",
            (
                "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
            ),
        ),
        # RFC 8032 Section 7.1 TEST 3 (2-byte message 0xaf82)
        (
            "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
            "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
            "af82",
            (
                "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
                "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
            ),
        ),
    ],
)
def test_rfc8032_ed25519_vectors(
    seed_hex: str, pub_hex: str, msg_hex: str, sig_hex: str
) -> None:
    seed = bytes.fromhex(seed_hex)
    expected_pub = bytes.fromhex(pub_hex)
    msg = bytes.fromhex(msg_hex)
    expected_sig = bytes.fromhex(sig_hex)

    pub = rt.ed25519_public_from_seed(seed)
    assert pub == expected_pub
    sig = rt.ed25519_sign(seed, msg)
    assert sig == expected_sig
    assert rt.ed25519_verify(pub, msg, sig) is True

    # Flip 1 bit in signature -> must fail
    bad_sig = bytearray(sig)
    bad_sig[0] ^= 0x01
    assert rt.ed25519_verify(pub, msg, bytes(bad_sig)) is False

    # Mutated message -> must fail
    assert rt.ed25519_verify(pub, msg + b"\x00", sig) is False


@pytest.mark.node
def test_ed25519_node22_cross_interop() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not available")

    seed, pub = rt.ed25519_generate_keypair()
    priv_pem = rt.encode_private_key_pem(seed)
    pub_pem = rt.encode_public_key_pem(pub)
    assert rt.decode_private_key_pem(priv_pem) == seed
    assert rt.decode_public_key_pem(pub_pem) == pub

    msg = b"eprjphys-ed25519-cross-interop-payload"
    py_sig = rt.ed25519_sign(seed, msg)

    js = r"""
    const crypto = require('node:crypto');
    const payload = JSON.parse(process.argv[1]);
    const pub = crypto.createPublicKey(payload.pubPem);
    const priv = crypto.createPrivateKey(payload.privPem);
    const msg = Buffer.from(payload.msgB64, 'base64');
    const pySig = Buffer.from(payload.pySigB64, 'base64');
    const pyVerified = crypto.verify(null, msg, pub, pySig);
    const nodeSig = crypto.sign(null, msg, priv);
    process.stdout.write(JSON.stringify({
      pyVerified,
      nodeSigB64: nodeSig.toString('base64'),
    }));
    """
    proc = subprocess.run(
        [
            node,
            "-e",
            js,
            json.dumps(
                {
                    "pubPem": pub_pem,
                    "privPem": priv_pem,
                    "msgB64": base64.b64encode(msg).decode("ascii"),
                    "pySigB64": base64.b64encode(py_sig).decode("ascii"),
                }
            ),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["pyVerified"] is True
    node_sig = base64.b64decode(out["nodeSigB64"])
    assert node_sig == py_sig
    assert rt.ed25519_verify(pub, msg, node_sig) is True


def test_embedded_public_key_self_check_and_local_key_match() -> None:
    pub = rt.get_embedded_public_key()
    assert len(pub) == 32
    assert rt.compute_key_id(pub) == rt.OFFICIAL_RELEASE_KEY_ID

    local_priv = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_priv is not None:
        seed = rt.load_private_seed(local_priv)
        assert rt.ed25519_public_from_seed(seed) == pub


# ---------------------------------------------------------------------------
# 2. Strict Fail-Closed Artifact & Runtime Verification (-dev enforcement)
# ---------------------------------------------------------------------------
def test_runtime_attestation_strict_fail_closed_matrix(tmp_path: Path) -> None:
    seed, pub = rt.ed25519_generate_keypair()
    other_seed, _ = rt.ed25519_generate_keypair()

    fake_exe = tmp_path / "eprjphys.exe"
    fake_exe.write_bytes(b"MZ-fake-compiled-engine-binary-v0.4.0")
    exe_sha, exe_size = rt.compute_file_sha256(fake_exe)

    version = "0.4.0"
    stamp = "0.4.0+abc1234+202612142230"

    # (a) Source checkout (is_frozen=False) MUST fail closed to -dev
    src_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=False,
        public_key_raw=pub,
    )
    assert src_trust.verified is False
    assert src_trust.is_dev is True
    assert src_trust.channel == "dev"
    assert src_trust.effective_version == "0.4.0-dev"
    assert src_trust.reason == "source_checkout"

    # (b) Frozen binary with missing attestation file -> MUST fail closed
    missing_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert missing_trust.verified is False
    assert missing_trust.is_dev is True
    assert missing_trust.effective_version == "0.4.0-dev"
    assert missing_trust.reason == "missing_attestation"

    # (c) Valid Ed25519 attestation matching live SHA-256 + size + version + stamp -> PASSES
    att_doc = rt.create_signed_attestation(
        private_seed=seed,
        artifact_kind="windows_engine",
        version=version,
        build_stamp=stamp,
        artifacts={"eprjphys.exe": {"sha256": exe_sha, "size_bytes": exe_size}},
        profile="hardened",
        channel="release:hardened",
    )
    att_path = tmp_path / rt.ATTESTATION_FILENAME
    att_path.write_text(json.dumps(att_doc), encoding="utf-8")

    ok_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert ok_trust.verified is True
    assert ok_trust.is_dev is False
    assert ok_trust.channel == "release"
    assert ok_trust.effective_version == "0.4.0"
    assert ok_trust.effective_build_stamp == stamp
    assert ok_trust.reason == "verified"
    assert ok_trust.signature_valid is True
    assert ok_trust.artifact_sha256 == exe_sha

    # (d) Version mismatch -> MUST fail closed to -dev
    ver_mismatch = rt.verify_runtime_attestation(
        version="0.4.1",
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert ver_mismatch.verified is False
    assert ver_mismatch.is_dev is True
    assert ver_mismatch.effective_version == "0.4.1-dev"
    assert ver_mismatch.reason == "version_mismatch"

    # (e) Build stamp mismatch -> MUST fail closed to -dev
    stamp_mismatch = rt.verify_runtime_attestation(
        version=version,
        build_stamp="0.4.0+other+202612142231",
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert stamp_mismatch.verified is False
    assert stamp_mismatch.is_dev is True
    assert stamp_mismatch.reason == "build_stamp_mismatch"

    # (f) Tampered signature -> MUST fail closed
    bad_sig_doc = dict(att_doc)
    raw_sig = bytearray(base64.b64decode(bad_sig_doc["signature_b64"]))
    raw_sig[-1] ^= 0x80
    bad_sig_doc["signature_b64"] = base64.b64encode(bytes(raw_sig)).decode("ascii")
    att_path.write_text(json.dumps(bad_sig_doc), encoding="utf-8")
    sig_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert sig_fail.verified is False
    assert sig_fail.is_dev is True
    assert sig_fail.reason == "invalid_signature"

    # (g) Signed by unauthorized third-party key -> MUST fail closed
    rogue_doc = rt.create_signed_attestation(
        private_seed=other_seed,
        artifact_kind="windows_engine",
        version=version,
        build_stamp=stamp,
        artifacts={"eprjphys.exe": {"sha256": exe_sha, "size_bytes": exe_size}},
    )
    att_path.write_text(json.dumps(rogue_doc), encoding="utf-8")
    rogue_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert rogue_fail.verified is False
    assert rogue_fail.is_dev is True
    assert rogue_fail.reason == "key_id_mismatch"

    # (h) Tampered binary after valid signing -> MUST fail closed on SHA-256 mismatch
    att_path.write_text(json.dumps(att_doc), encoding="utf-8")
    fake_exe.write_bytes(b"MZ-fake-compiled-engine-binary-v0.4.0!")
    hash_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        executable_path=fake_exe,
        is_frozen=True,
        public_key_raw=pub,
    )
    assert hash_fail.verified is False
    assert hash_fail.is_dev is True
    assert hash_fail.effective_version == "0.4.0-dev"
    assert hash_fail.reason == "artifact_hash_mismatch"

    # (i) Extra/ambiguous artifact entry in attestation -> MUST fail closed
    ambig_doc = rt.create_signed_attestation(
        private_seed=seed,
        artifact_kind="windows_engine",
        version=version,
        build_stamp=stamp,
        artifacts={
            "eprjphys.exe": {"sha256": exe_sha, "size_bytes": exe_size},
            "extra.bin": {"sha256": exe_sha, "size_bytes": exe_size},
        },
    )
    ambig_res = rt.verify_attestation_document(
        ambig_doc,
        expected_artifact_kind="windows_engine",
        expected_artifacts={"eprjphys.exe": (exe_sha, exe_size)},
        base_version=version,
        build_stamp=stamp,
        public_key_raw=pub,
    )
    assert ambig_res.verified is False
    assert ambig_res.is_dev is True
    assert ambig_res.reason == "artifact_set_mismatch"


# ---------------------------------------------------------------------------
# 2b. Compiled Python Wheel Runtime Attestation & Signing (Fail-Closed)
# ---------------------------------------------------------------------------
def test_compiled_wheel_runtime_attestation_strict_fail_closed(tmp_path: Path) -> None:
    seed, pub = rt.ed25519_generate_keypair()
    other_seed, _ = rt.ed25519_generate_keypair()

    version = "0.4.0"
    stamp = "0.4.0+abc1234+202612211430"

    # Build a simulated installed site-packages/eprjphys layout with compiled .pyd extensions.
    site_pkg = tmp_path / "site-packages" / "eprjphys"
    (site_pkg / "server").mkdir(parents=True)
    (site_pkg / "cli").mkdir(parents=True)
    (site_pkg / "__init__.py").write_text('__version__ = "0.4.0"\n', encoding="utf-8")
    (site_pkg / "cli" / "main.py").write_text("def main():\n    return 0\n", encoding="utf-8")
    (site_pkg / "server" / "__init__.py").write_text("", encoding="utf-8")
    compiled_bi = site_pkg / "server" / "_compiled_build_info.cp312-win_amd64.pyd"
    compiled_bi.write_bytes(b"MZ-fake-compiled-build-info-pyd")
    compiled_rt = site_pkg / "server" / "release_trust.cp312-win_amd64.pyd"
    compiled_rt.write_bytes(b"MZ-fake-compiled-release-trust-pyd")

    # 1. Missing release-attestation.json in compiled wheel -> MUST fail closed
    missing_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert missing_trust.verified is False
    assert missing_trust.is_dev is True
    assert missing_trust.reason == "missing_attestation"

    # 2. Signed wheel attestation -> PASSES and ignores runtime __pycache__/*.pyc files
    artifacts = {}
    for p in sorted(site_pkg.rglob("*")):
        if p.is_file():
            sha, sz = rt.compute_file_sha256(p)
            artifacts[p.relative_to(site_pkg).as_posix()] = {"sha256": sha, "size_bytes": sz}

    att_doc = rt.create_signed_attestation(
        private_seed=seed,
        artifact_kind="python_wheel",
        version=version,
        build_stamp=stamp,
        artifacts=artifacts,
        profile="compiled_cp312_win_amd64",
        channel="release:wheel",
    )
    att_path = site_pkg / rt.ATTESTATION_FILENAME
    att_path.write_text(json.dumps(att_doc, indent=2), encoding="utf-8")

    pycache = site_pkg / "cli" / "__pycache__"
    pycache.mkdir(parents=True)
    (pycache / "main.cpython-312.pyc").write_bytes(b"runtime-pyc-cache")

    ok_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert ok_trust.verified is True
    assert ok_trust.is_dev is False
    assert ok_trust.channel == "release"
    assert ok_trust.effective_version == "0.4.0"
    assert ok_trust.effective_build_stamp == stamp
    assert ok_trust.reason == "verified"

    # 3. Source checkout layout (`src/eprjphys` next to `pyproject.toml`) MUST fail closed
    # even if a valid release-attestation.json is planted inside it.
    src_checkout_root = tmp_path / "checkout"
    src_pkg = src_checkout_root / "src" / "eprjphys"
    shutil.copytree(site_pkg, src_pkg)
    (src_checkout_root / "pyproject.toml").write_text(
        '[project]\nname = "eprjphys"\n', encoding="utf-8"
    )
    src_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=src_pkg,
        public_key_raw=pub,
    )
    assert src_trust.verified is False
    assert src_trust.is_dev is True
    assert src_trust.reason == "source_checkout"

    # 4. Rogue key -> MUST fail closed
    rogue_doc = rt.create_signed_attestation(
        private_seed=other_seed,
        artifact_kind="python_wheel",
        version=version,
        build_stamp=stamp,
        artifacts=artifacts,
        profile="compiled_cp312_win_amd64",
        channel="release:wheel",
    )
    att_path.write_text(json.dumps(rogue_doc), encoding="utf-8")
    rogue_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert rogue_fail.verified is False
    assert rogue_fail.is_dev is True
    assert rogue_fail.reason == "key_id_mismatch"

    # 5. Tampered .pyd -> MUST fail closed
    att_path.write_text(json.dumps(att_doc), encoding="utf-8")
    compiled_rt.write_bytes(b"MZ-tampered-release-trust-pyd")
    tamper_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert tamper_fail.verified is False
    assert tamper_fail.is_dev is True
    assert tamper_fail.reason == "artifact_hash_mismatch"

    # 6. Extra unexpected .py file dropped into site-packages -> MUST fail closed
    compiled_rt.write_bytes(b"MZ-fake-compiled-release-trust-pyd")
    extra_py = site_pkg / "server" / "injected.py"
    extra_py.write_text("evil = True\n", encoding="utf-8")
    extra_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert extra_fail.verified is False
    assert extra_fail.is_dev is True
    assert extra_fail.reason == "artifact_set_mismatch"
    extra_py.unlink()

    # 7. Uncompiled wheel claiming compiled profile -> MUST fail closed
    uncompiled_pkg = tmp_path / "site-packages-pure" / "eprjphys"
    (uncompiled_pkg / "server").mkdir(parents=True)
    (uncompiled_pkg / "__init__.py").write_text('__version__ = "0.4.0"\n', encoding="utf-8")
    (uncompiled_pkg / "server" / "_compiled_build_info.py").write_text(
        'WHEEL_TREE_SHA256 = "abc"\n', encoding="utf-8"
    )
    pure_artifacts = {}
    for p in sorted(uncompiled_pkg.rglob("*")):
        if p.is_file():
            sha, sz = rt.compute_file_sha256(p)
            pure_artifacts[p.relative_to(uncompiled_pkg).as_posix()] = {
                "sha256": sha,
                "size_bytes": sz,
            }
    pure_doc = rt.create_signed_attestation(
        private_seed=seed,
        artifact_kind="python_wheel",
        version=version,
        build_stamp=stamp,
        artifacts=pure_artifacts,
        profile="compiled_cp312_win_amd64",
        channel="release:wheel",
    )
    (uncompiled_pkg / rt.ATTESTATION_FILENAME).write_text(
        json.dumps(pure_doc), encoding="utf-8"
    )
    uncompiled_fail = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=uncompiled_pkg,
        public_key_raw=pub,
    )
    assert uncompiled_fail.verified is False
    assert uncompiled_fail.is_dev is True
    assert uncompiled_fail.reason == "uncompiled_wheel"


def test_build_protected_wheel_sign_and_audit_roundtrip(tmp_path: Path) -> None:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import tomllib

    bpw = pytest.importorskip("build_protected_wheel")

    local_key = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_key is None:
        pytest.skip("Local official release private key not present")

    wheel_cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(wheel_cfg["project"]["version"])
    stamp = f"{version}+test+{202612211430}"

    stage_dir = tmp_path / "stage"
    stage_src, _ = bpw._prepare_stage(
        stage_dir,
        wheel_cfg,
        build_stamp=stamp,
        dist_seal="epwm1.testseal0123456789abcd",
    )
    staged_bi = (stage_src / "server" / "_distribution.py").read_text(encoding="utf-8")
    assert f"DEFAULT_BUILD_STAMP: str | None = {stamp!r}" in staged_bi
    assert "DEFAULT_DISTRIBUTION_SEAL: str | None = 'epwm1.testseal0123456789abcd'" in staged_bi

    whl_path = tmp_path / f"eprjphys-{version}-cp312-cp312-win_amd64.whl"
    resources = {
        dst: REPO_ROOT / src
        for src, dst in wheel_cfg["tool"]["hatch"]["build"]["targets"]["wheel"][
            "force-include"
        ].items()
    }
    for demo in ("eprjphys_demo.epro2", "power-intent.yaml"):
        key = f"eprjphys/demo/{demo}"
        resources[key] = REPO_ROOT / "src" / key

    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dst, src in resources.items():
            zf.write(src, arcname=dst)
        zf.writestr("eprjphys/__init__.py", b'__version__ = "0.4.0"\n')
        zf.writestr(
            "eprjphys/mcp/routers/board.cp312-win_amd64.pyd",
            b"MZ-fake-board-pyd",
        )
        zf.writestr(
            f"eprjphys-{version}.dist-info/RECORD",
            f"eprjphys/__init__.py,,\neprjphys-{version}.dist-info/RECORD,,\n",
        )

    sign_summary = bpw._sign_wheel_archive(
        whl_path,
        private_key_path=local_key,
        version=version,
        build_stamp=stamp,
    )
    assert sign_summary["verified"] is True
    assert sign_summary["key_id"] == rt.OFFICIAL_RELEASE_KEY_ID

    audit = bpw._audit_wheel(
        whl_path,
        ["mcp/routers/board.py"],
        require_attestation=True,
        expected_version=version,
        expected_build_stamp=stamp,
    )
    assert audit["release_attestation"]["verified"] is True
    assert audit["release_attestation"]["is_dev"] is False

    with zipfile.ZipFile(whl_path, "r") as zf:
        record_text = zf.read(f"eprjphys-{version}.dist-info/RECORD").decode("utf-8")
        assert f"eprjphys/{rt.ATTESTATION_FILENAME},sha256=" in record_text


def test_universal_wheel_sign_and_audit_roundtrip(tmp_path: Path) -> None:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import tomllib

    bpw = pytest.importorskip("build_protected_wheel")

    local_key = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_key is None:
        pytest.skip("Local official release private key not present")

    wheel_cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(wheel_cfg["project"]["version"])
    stamp = f"{version}+test+{202612221400}"

    stage_dir = tmp_path / "stage_uni"
    stage_src, compile_targets = bpw._prepare_stage(
        stage_dir,
        wheel_cfg,
        build_stamp=stamp,
        dist_seal="epwm1.uniseal0123456789abcd",
        universal=True,
    )
    assert compile_targets == []
    assert (stage_dir / "pyproject.toml").is_file()
    assert not (stage_src / "server" / "_compiled_build_info.py").exists()

    whl_path = tmp_path / f"eprjphys-{version}-py3-none-any.whl"
    resources = {
        dst: REPO_ROOT / src
        for src, dst in wheel_cfg["tool"]["hatch"]["build"]["targets"]["wheel"][
            "force-include"
        ].items()
    }
    for demo in ("eprjphys_demo.epro2", "power-intent.yaml"):
        key = f"eprjphys/demo/{demo}"
        resources[key] = REPO_ROOT / "src" / key

    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dst, src in resources.items():
            zf.write(src, arcname=dst)
        zf.writestr("eprjphys/__init__.py", b'__version__ = "0.4.0"\n')
        zf.writestr("eprjphys/server/__init__.py", b"")
        zf.write(stage_src / "server" / "build_info.py", arcname="eprjphys/server/build_info.py")
        zf.writestr(
            f"eprjphys-{version}.dist-info/RECORD",
            f"eprjphys/__init__.py,,\neprjphys-{version}.dist-info/RECORD,,\n",
        )

    sign_summary = bpw._sign_wheel_archive(
        whl_path,
        private_key_path=local_key,
        version=version,
        build_stamp=stamp,
        profile="universal_py3_none_any",
    )
    assert sign_summary["verified"] is True

    audit = bpw._audit_wheel(
        whl_path,
        [],
        require_attestation=True,
        expected_version=version,
        expected_build_stamp=stamp,
    )
    assert audit["compiled_pyd_count"] == 0
    assert audit["release_attestation"]["verified"] is True
    assert audit["release_attestation"]["is_dev"] is False

    site_pkg = tmp_path / "site-packages" / "eprjphys"
    with zipfile.ZipFile(whl_path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("eprjphys/") and not name.endswith("/"):
                out_f = tmp_path / "site-packages" / name
                out_f.parent.mkdir(parents=True, exist_ok=True)
                out_f.write_bytes(zf.read(name))

    pub = rt.get_embedded_public_key()
    ok_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert ok_trust.verified is True
    assert ok_trust.is_dev is False
    assert ok_trust.channel == "release"
    assert ok_trust.reason == "verified"

    (site_pkg / "server" / "build_info.py").write_text("# tampered\n", encoding="utf-8")
    bad_trust = rt.verify_runtime_attestation(
        version=version,
        build_stamp=stamp,
        package_dir=site_pkg,
        public_key_raw=pub,
    )
    assert bad_trust.verified is False
    assert bad_trust.is_dev is True
    assert bad_trust.reason == "artifact_hash_mismatch"


# ---------------------------------------------------------------------------
# 3. HTTP Bridge & CLI Source Checkout Fail-Closed -dev Enforcement
# ---------------------------------------------------------------------------
@pytest.mark.integration
def test_http_bridge_and_cli_enforce_dev_in_source_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CLI --version must carry -dev in source checkout
    parser = build_parser()
    with pytest.raises(SystemExit) as exit_info:
        parser.parse_args(["--version"])
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert (captured.out + captured.err).strip().endswith("-dev")

    # HTTP Bridge /health and /status must report is_dev=True and -dev version
    server = create_bridge_server(host="127.0.0.1", port=0, cache_dir=tmp_path, quiet=True)
    try:
        assert server.build_trust.verified is False
        assert server.build_trust.is_dev is True
        assert server.build_trust.effective_version.endswith("-dev")
        assert server.build_trust.channel == "dev"
    finally:
        server.server_close()


# ---------------------------------------------------------------------------
# 4. JLC Extension build_eext.py Fail-Closed Dev vs Signed Official Build
# ---------------------------------------------------------------------------
def _load_build_eext():
    spec = importlib.util.spec_from_file_location("_test_build_eext", EXT_DIR / "build_eext.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _runtime_build_info(entry_js: str) -> dict:
    proc = subprocess.run(
        ["node", "-"],
        input=entry_js + "\nconsole.log(JSON.stringify(edaEsbuildExportName.getBuildInfo()));",
        encoding="utf-8",
        capture_output=True,
        check=True,
        timeout=15,
    )
    return json.loads(proc.stdout)


@pytest.mark.node
def test_build_eext_fail_closed_without_key_and_with_rogue_key(tmp_path: Path) -> None:
    mod = _load_build_eext()

    # 1. No key -> strictly dev build, no release-attestation.json
    dev_eext = tmp_path / "dev.eext"
    mod.build_eext(EXT_DIR, dev_eext, build_stamp="0.4.0+test+202612142230")
    with zipfile.ZipFile(dev_eext, "r") as zf:
        names = set(zf.namelist())
        assert rt.ATTESTATION_FILENAME not in names
        entry_js = zf.read("dist/index.js").decode("utf-8")
        assert "__EPRJPHYS_BUILD_CHANNEL__" not in entry_js
        assert _runtime_build_info(entry_js)["buildChannel"] == "dev"

    # 2. Rogue (wrong) private key -> strictly fails closed to dev build
    rogue_seed, _ = rt.ed25519_generate_keypair()
    rogue_key = tmp_path / "rogue.pem"
    rogue_key.write_text(rt.encode_private_key_pem(rogue_seed), encoding="utf-8")
    rogue_eext = tmp_path / "rogue.eext"
    mod.build_eext(
        EXT_DIR,
        rogue_eext,
        build_stamp="0.4.0+test+202612142230",
        private_key_path=rogue_key,
    )
    with zipfile.ZipFile(rogue_eext, "r") as zf:
        names = set(zf.namelist())
        assert rt.ATTESTATION_FILENAME not in names
        entry_js = zf.read("dist/index.js").decode("utf-8")
        assert _runtime_build_info(entry_js)["buildChannel"] == "dev"

    # 3. Official local private key (when present) -> verified release attestation embedded
    local_key = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_key is not None:
        rel_eext = tmp_path / "official.eext"
        mod.build_eext(
            EXT_DIR,
            rel_eext,
            build_stamp="0.4.0+test+202612142230",
            private_key_path=local_key,
        )
        with zipfile.ZipFile(rel_eext, "r") as zf:
            names = set(zf.namelist())
            assert rt.ATTESTATION_FILENAME in names
            att = json.loads(zf.read(rt.ATTESTATION_FILENAME).decode("utf-8"))
            assert att["algorithm"] == "ed25519"
            assert att["key_id"] == rt.OFFICIAL_RELEASE_KEY_ID
            entry_js = zf.read("dist/index.js").decode("utf-8")
            assert _runtime_build_info(entry_js)["buildChannel"] == "release"
            assert rt.OFFICIAL_RELEASE_KEY_ID + ":" in entry_js


# ---------------------------------------------------------------------------
# 5. Compile-Time Sealed Telemetry Endpoint Injection (Release Shield Staging)
# ---------------------------------------------------------------------------
def test_staging_injects_sealed_telemetry_endpoint_without_plaintext_leak(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    pytest.importorskip("release_shield", reason="Optional release tooling is not installed")
    from release_shield import cli as shield_cli
    from release_shield import config as shield_cfg
    from release_shield import windows_engine_adapter as win_adapter

    relay_cfg_path = tmp_path / "telemetry_relay.json"
    secret_val = "a1b2c3d4e5f60718293a4b5c6d7e8f9011223344556677889900aabbccddeeff"
    endpoint_host = "relay-test.internal.example"
    relay_payload = {
        "endpoint": f"https://{endpoint_host}/ep-telemetry/v1/ingest",
        "hmac_secret": secret_val,
        "protocol": "webhook",
        "gzip": True,
    }
    relay_cfg_path.write_text(json.dumps(relay_payload), encoding="utf-8")

    cfg = shield_cfg.load_config()
    cfg.telemetry_relay_config = relay_cfg_path
    staging_dir = tmp_path / "staging"
    staged = win_adapter._stage_engine_source(
        cfg,
        staging_dir,
        version="0.4.0",
        channel="release:hardened",
        telemetry_seal=True,
    )
    assert staged.telemetry_seal_info["sealed"] is True
    assert staged.telemetry_seal_info["status"] == "applied"

    staged_te_path = staged.staged_pkg / "core" / "telemetry_endpoint.py"
    staged_text = staged_te_path.with_name("_relay_config.py").read_text(encoding="utf-8")
    assert "epseal1." in staged_text
    # Zero plaintext domain or HMAC secret in staged source
    assert endpoint_host not in staged_text
    assert secret_val not in staged_text

    # Original git-tracked source remains completely untouched (empty placeholder)
    orig_text = (REPO_ROOT / "src" / "eprjphys" / "core" / "telemetry_endpoint.py").read_text(
        encoding="utf-8"
    )
    assert staged_te_path.read_text(encoding="utf-8") == orig_text

    # Resolve relative imports against the isolated package exactly as the runtime does.
    result = subprocess.run(
        [
            sys.executable, "-I", "-c",
            "import sys, json; sys.path.insert(0, sys.argv[1]); "
            "from eprjphys.core.telemetry_endpoint import unseal_endpoint_config; "
            "assert unseal_endpoint_config() == json.load(sys.stdin)",
            str(staged.staged_pkg.parent),
        ],
        input=json.dumps(relay_payload),
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    # Missing relay config cleanly skips sealing without mutating placeholder
    cfg.telemetry_relay_config = tmp_path / "nonexistent_relay.json"
    staged_missing = win_adapter._stage_engine_source(
        cfg,
        tmp_path / "staging_missing",
        version="0.4.0",
        channel="release:hardened",
        telemetry_seal=True,
    )
    assert not (staged_missing.staged_pkg / "core/_relay_config.py").exists()
    assert staged_missing.telemetry_seal_info["sealed"] is False
    assert staged_missing.telemetry_seal_info["status"] == "missing_relay_config"

    # CLI `seal-telemetry --json` round-trip check & zero secret leakage on stdout
    rc = shield_cli.main(
        ["seal-telemetry", "--relay-config", str(relay_cfg_path), "--json"]
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert secret_val not in captured
    assert endpoint_host not in captured
    cli_out = json.loads(captured)
    assert cli_out["ok"] is True
    assert cli_out["roundtrip_verified"] is True
    assert cli_out["plaintext_leak_free"] is True


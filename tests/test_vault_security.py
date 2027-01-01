"""Vault format, isolation and managed workspace lifecycle regressions."""

import base64
import hashlib
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    current_vault_key,
    hkdf_sha256,
    is_sealed_bytes,
    open_bytes,
    seal_bytes,
    vault_key_scope,
)
from eprjphys.server.http_bridge import (
    CACHE_SCHEMA_VERSION,
    AnalysisCache,
    _prune_expired_managed_workspaces,
)
from eprjphys.vcs.archive import compute_file_sha256, materialized_board_path
from eprjphys.vcs.store import HardwareRepo, VcsError
from test_vcs_bridge import KICAD_BASE_BOARD, _post_json, _running_bridge

A = bytes(range(32))
B = A[::-1]
HEADER = "X-EprjPhys-Vault-Key"


def test_hkdf_and_authenticated_storage():
    # RFC 5869 A.1
    assert hkdf_sha256(bytes([11]) * 22, salt=bytes(range(13)), info=bytes(range(240, 250)))[
        :42
    ].hex() == (
        "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865"
    )
    for data in (b"", bytes(range(256))):
        blob = seal_bytes(A, data, aad=b"id")
        assert is_sealed_bytes(blob) and len(blob) == len(data) + 60
        assert blob != seal_bytes(A, data, aad=b"id")
        assert open_bytes(A, blob, aad=b"id") == data
        for i in (0, 4, 28, len(blob) - 1):
            bad = bytearray(blob)
            bad[i] ^= 1
            with pytest.raises(VaultDecryptionError):
                open_bytes(A, bytes(bad), aad=b"id")
        for key, aad in ((A, b"bad"), (B, b"id")):
            with pytest.raises(VaultDecryptionError):
                open_bytes(key, blob, aad=aad)


@pytest.mark.integration
def test_analysis_cache_isolation_and_expiry(tmp_path):
    logical = "ab" * 32
    legacy = tmp_path / (logical + ".json")
    legacy.write_text("legacy")
    entry = {
        "cache_key": logical,
        "schema_version": CACHE_SCHEMA_VERSION,
        "payload": {"net": "secret-net"},
    }
    cache = AnalysisCache(cache_dir=tmp_path)
    assert not legacy.exists()
    with vault_key_scope(A):
        cache.put(logical, entry)
        (path,) = tmp_path.glob("*.enc")
        assert is_sealed_bytes(path.read_bytes()) and path.stem != logical
        assert b"secret-net" not in path.read_bytes()
        assert AnalysisCache(cache_dir=tmp_path).get(logical) == (entry, "disk")
        with vault_key_scope(B):
            assert cache.get(logical)[0] is None
            cache.put(logical, entry)
        assert current_vault_key() == A
        assert cache.get(logical) == (entry, "memory")
        assert AnalysisCache(cache_dir=tmp_path).clear() == 1
        assert not path.exists()
    with vault_key_scope(B):
        cache = AnalysisCache(cache_dir=tmp_path)
        (path,) = tmp_path.glob("*.enc")
        os.utime(path, (1, 1))
        assert cache.get(logical)[0] is None
        assert not path.exists()


def test_materialization_and_repo(tmp_path):
    board = tmp_path / "test.kicad_pcb"
    raw = KICAD_BASE_BOARD.encode()
    board.write_bytes(seal_bytes(A, raw, aad=board.name.encode(), context=b"managed-board"))
    repo = HardwareRepo(tmp_path, vault_key=A)
    repo.init(encrypted=True)
    commit = repo.commit(board, "baseline")
    assert repo.get_blob(commit["raw_blob"]) == raw
    restored = tmp_path / "checkout.kicad_pcb"
    repo.checkout("HEAD", restored)
    assert is_sealed_bytes(restored.read_bytes())
    with vault_key_scope(A):
        assert compute_file_sha256(board) == hashlib.sha256(raw).hexdigest()
        with materialized_board_path(board) as plain:
            assert plain.read_bytes() == raw
        assert not plain.exists()
    with pytest.raises(VcsError) as error:
        HardwareRepo(tmp_path, vault_key=B).get_blob(commit["raw_blob"])
    assert error.value.error_code == "VCS_VAULT_LOCKED"


@pytest.mark.integration
def test_vault_http(tmp_path, monkeypatch):
    root = tmp_path / "managed"
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(root))
    data = {
        "filename": "test.kicad_pcb",
        "content_base64": base64.b64encode(KICAD_BASE_BOARD.encode()).decode(),
    }
    with _running_bridge(tmp_path) as url:

        def post(path, body, key=A):
            status, headers, result = _post_json(
                url, "/api/v1/" + path, body, headers={HEADER: key.hex()} if key else {}
            )
            assert "no-store" in headers["cache-control"]
            return status, result

        assert post("inspect", data, b"bad")[0] == 400
        status, board = post("inspect", data)
        assert status == 200
        token = board["board_token"]
        ws = board["workspace"]
        path = Path(ws["repo_root"])
        assert is_sealed_bytes(Path(ws["board_path"]).read_bytes())
        assert b"(kicad_pcb" not in Path(ws["board_path"]).read_bytes()
        # Materialize the deferred baseline commit on first VCS access.
        assert post("vcs/log", {"repo_root": str(path)})[0] == 200
        objects = list((path / ".eprjphys/objects/sha256").glob("*/*"))
        assert len(objects) == 2
        for file in [*objects, Path(ws["board_path"])]:
            assert is_sealed_bytes(file.read_bytes())
            assert b"(kicad_pcb" not in file.read_bytes()
        scene = url + "/api/v1/board/scene?board_token=" + token
        for key in (None, B):
            for endpoint in ("analyze", "vcs/diff"):
                status, result = post(endpoint, {"board_token": token}, key)
                assert status == 403, result
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(
                    urllib.request.Request(scene, headers={HEADER: key.hex()} if key else {})
                )
            assert error.value.code == 403
            assert "no-store" in error.value.headers["Cache-Control"]
        status, result = post("vcs/log", {"repo_root": str(path)}, B)
        assert status == 403 and result["error_code"] == "VCS_VAULT_LOCKED"
        status, result = post("ci/run", {"board_token": token, "target": "pr-fast"})
        assert status == 200 and result["report"]["target"] == "pr-fast"
        status, other = post("inspect", data, B)
        assert status == 200 and other["board_token"] != token
        other_path = Path(other["workspace"]["repo_root"])
        status, result = post(
            "cache/clear", {"clear_boards": True, "clear_workspaces": True, "board_token": token}
        )
        assert status == 200 and result["cleared_workspaces"] == 0
        assert result["preserved_workspaces"] == 1
        assert path.is_dir() and other_path.is_dir()
        status, copy = post(
            "vcs/revision", {"action": "copy", "repo_root": str(path), "ref": "HEAD"}
        )
        assert status == 200 and copy["content_base64"] == data["content_base64"]
        os.utime(other_path, (1, 1))
        assert _prune_expired_managed_workspaces(60, {str(other_path)}) == 0
        assert _prune_expired_managed_workspaces(60) == 0
        assert other_path.exists()


@pytest.mark.integration
def test_loopback_bound_host_header_guard(tmp_path):
    import http.client
    import json
    import threading
    from urllib.parse import urlparse

    from eprjphys.server.http_bridge import create_bridge_server

    server = create_bridge_server(
        host="127.0.0.1", port=0, cache_dir=tmp_path / "cache", quiet=True
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        assert server.is_loopback_bound is True
        host, port = server.server_address[:2]

        def raw_req(method: str, path: str, host_hdr: str, body: bytes | None = None):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            headers = {"Host": host_hdr}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            conn.close()
            return resp.status, hdrs, json.loads(raw.decode("utf-8")) if raw else None

        # Non-loopback Host headers must be rejected with 403 HOST_FORBIDDEN (GET/POST/OPTIONS).
        for method, path, body in (
            ("GET", "/health", None),
            ("GET", "/status", None),
            ("POST", "/api/v1/inspect", b"{}"),
            ("OPTIONS", "/api/v1/inspect", None),
        ):
            status, hdrs, payload = raw_req(method, path, "attacker.example:49620", body)
            assert status == 403, (method, path, payload)
            assert payload["error_code"] == "HOST_FORBIDDEN"
            assert "access-control-allow-origin" not in hdrs

        # Valid loopback Host headers must succeed
        status, _, payload = raw_req("GET", "/health", f"127.0.0.1:{port}")
        assert status == 200 and payload["ok"] is True
        status, _, payload = raw_req("GET", "/health", f"localhost:{port}")
        assert status == 200 and payload["ok"] is True
        status, _, _ = raw_req("OPTIONS", "/api/v1/inspect", f"127.0.0.1:{port}")
        assert status == 204

        # Non-loopback-bound server permits remote Host headers on normal routes.
        server.is_loopback_bound = False
        status, _, payload = raw_req("GET", "/health", "solver.internal.example:49620")
        assert status == 200 and payload["ok"] is True
        _ = urlparse(f"http://{host}:{port}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

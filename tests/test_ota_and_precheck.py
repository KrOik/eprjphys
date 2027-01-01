"""Tests for build_info, loopback OtaBundleStore, Node 22 sandbox precheck, and hot_update.js."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import re
import subprocess
import sys
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from eprjphys.server import build_info
from eprjphys.server.build_info import (
    BUILD_STAMP_ENV,
    BUILD_STAMP_FALLBACK,
    compute_build_stamp,
    get_build_info,
)
from eprjphys.server.ota import (
    MAX_BUNDLE_BYTES,
    OtaBundleStore,
    OtaError,
    is_loopback_host,
    run_node_precheck,
    verify_ota_manifest_signature,
)
from eprjphys.server.release_trust import compute_key_id, ed25519_generate_keypair

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
PRECHECK_SCRIPT = EXT_DIR / "precheck_task_module.mjs"
TASK_MODULE_JS = EXT_DIR / "task_module.js"
HOT_UPDATE_JS = EXT_DIR / "hot_update.js"
DIST_INDEX_JS = EXT_DIR / "dist" / "index.js"
BUILD_EEXT_PY = EXT_DIR / "build_eext.py"


def _make_valid_task_module(tag: str = "v1", extra_handler: str | None = None) -> str:
    extra = ""
    if extra_handler:
        extra = (
            f"\n    '/bridge/eprjphys/{extra_handler}': async function() "
            f"{{ return {{ ok: true, tag: {json.dumps(tag)} }}; }},"
        )
    return (
        "var eprjphysTaskModule = (() => {\n"
        "  'use strict';\n"
        "  let busyCount = 0;\n"
        "  let guard = null;\n"
        "  let deadline = null;\n"
        "  return {\n"
        "    abi: 1,\n"
        "    tag: " + json.dumps(tag) + ",\n"
        "    isIdle: () => busyCount === 0,\n"
        "    setOwnershipGuard: (fn) => { guard = fn || null; },\n"
        "    setExecutionDeadline: (ts) => { deadline = ts == null ? null : ts; },\n"
        "    handlers: {\n"
        "      '/bridge/eprjphys/ping': async function() {\n"
        "        return { ok: true, tag: "
        + json.dumps(tag)
        + ", hasGuard: Boolean(guard), deadline };\n"
        "      }," + extra + "\n"
        "    },\n"
        "  };\n"
        "})();\n"
    )


def _run_node_precheck_cli(
    code: str | None = None,
    *,
    file_path: Path | None = None,
    timeout_ms: int | None = None,
) -> tuple[int, dict[str, Any]]:
    cmd = ["node", str(PRECHECK_SCRIPT)]
    stdin_data: str | None = None
    if file_path is not None:
        cmd.append(str(file_path))
    else:
        cmd.append("--stdin")
        stdin_data = code if code is not None else ""
    if timeout_ms is not None:
        cmd.extend(["--timeout", str(timeout_ms)])
    cmd.append("--json")

    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        input=stdin_data,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    raw = (proc.stdout if proc.returncode == 0 else proc.stderr).strip()
    assert raw, f"Empty output from precheck CLI (rc={proc.returncode})"
    parsed = json.loads(raw.splitlines()[-1])
    return proc.returncode, parsed


@contextmanager
def _ota_http_server(store: OtaBundleStore) -> Iterator[str]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            resp = store.handle_http_request(
                method,
                self.path,
                client_host=self.client_address[0],
                host_header=self.headers.get("Host"),
            )
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(resp.body)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 1. build_info.py tests
# ---------------------------------------------------------------------------


def test_build_info_compute_format_and_nogit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(BUILD_STAMP_ENV, raising=False)
    monkeypatch.delenv(build_info.GIT_COMMIT_ENV, raising=False)
    monkeypatch.setattr(build_info, "DEFAULT_BUILD_STAMP", None)

    fixed_utc = datetime(2026, 12, 8, 15, 30, 45, tzinfo=UTC)

    # Non-git directory -> 'nogit'
    stamp_nogit = compute_build_stamp("0.1.0", repo_root=tmp_path, now_utc=fixed_utc)
    assert stamp_nogit == "0.1.0+nogit+202612081530"

    # Real repo root -> <version>+<shortHash|nogit>+<YYYYMMDDHHmm>
    stamp_repo = compute_build_stamp("0.1.0", repo_root=REPO_ROOT, now_utc=fixed_utc)
    assert re.fullmatch(r"0\.1\.0\+(?:[0-9a-f]{4,12}|nogit)\+202612081530", stamp_repo)

    # Empty version -> 'source' fallback
    assert compute_build_stamp("", repo_root=tmp_path, now_utc=fixed_utc) == BUILD_STAMP_FALLBACK
    assert compute_build_stamp(None, repo_root=tmp_path, now_utc=fixed_utc) == BUILD_STAMP_FALLBACK


def test_build_info_overrides_and_dict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_info, "DEFAULT_BUILD_STAMP", None)
    monkeypatch.setenv(BUILD_STAMP_ENV, "0.1.0+envabc1+202612081500")
    assert compute_build_stamp("0.1.0", repo_root=tmp_path) == "0.1.0+envabc1+202612081500"

    info = get_build_info(repo_root=REPO_ROOT)
    assert set(info.keys()) == {"version", "build_stamp", "git_commit"}
    assert info["build_stamp"] == "0.1.0+envabc1+202612081500"

    # Module constant override wins over env var
    monkeypatch.setattr(build_info, "DEFAULT_BUILD_STAMP", "0.1.0+const99+202612081505")
    assert compute_build_stamp("0.1.0", repo_root=tmp_path) == "0.1.0+const99+202612081505"


# ---------------------------------------------------------------------------
# 2. OtaBundleStore & loopback guard tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.0.0.1:49620", True),
        ("::1", True),
        ("[::1]", True),
        ("[::1]:49620", True),
        ("localhost", True),
        ("LOCALHOST:49620", True),
        ("0.0.0.0", False),
        ("127.0.0.2", False),
        ("192.168.1.5", False),
        ("localhost.evil.com", False),
        ("example.com", False),
        ("http://127.0.0.1:49620", False),
        ("127.0.0.1:99999", False),
        ("", False),
        (None, False),
    ],
)
def test_is_loopback_host(host: str | None, expected: bool) -> None:
    assert is_loopback_host(host) is expected


def test_ota_store_publish_serve_tamper_and_rollback(tmp_path: Path) -> None:
    store = OtaBundleStore(tmp_path / "ota", allow_js_bundles=True)
    assert store.get_manifest() is None

    # Publish v1 with Node precheck callback
    code_v1 = _make_valid_task_module("v1")
    manifest_v1 = store.publish_bundle(
        code_v1,
        abi=1,
        version="0.1.1",
        build_stamp="0.1.1+abc1234+202612081500",
        precheck=lambda raw: run_node_precheck(raw, script_path=PRECHECK_SCRIPT),
    )
    sha_v1 = hashlib.sha256(code_v1.encode("utf-8")).hexdigest()
    assert manifest_v1["sha256"] == sha_v1
    assert manifest_v1["abi"] == 1
    assert manifest_v1["bytes"] == len(code_v1.encode("utf-8"))
    assert store.get_manifest()["sha256"] == sha_v1
    assert store.get_bundle(sha_v1) == code_v1.encode("utf-8")

    # HTTP serving checks: headers, loopback enforcement, GET-only
    resp_m = store.handle_http_request(
        "GET", "/ota/manifest", client_host="127.0.0.1", host_header="127.0.0.1:49620"
    )
    assert resp_m.status == 200
    assert resp_m.headers["Cache-Control"] == "no-store"
    assert resp_m.headers["X-Content-Type-Options"] == "nosniff"
    assert json.loads(resp_m.body.decode("utf-8"))["sha256"] == sha_v1

    resp_b = store.handle_http_request(
        "GET", f"/ota/bundles/{sha_v1}.js", client_host="::1", host_header="localhost:49620"
    )
    assert resp_b.status == 200
    assert resp_b.body == code_v1.encode("utf-8")
    assert resp_b.headers["Cache-Control"] == "no-store"
    assert resp_b.headers["X-Content-Type-Options"] == "nosniff"

    # Non-loopback client or Host header -> 403
    assert (
        store.handle_http_request("GET", "/ota/manifest", client_host="192.168.1.20").status
        == 403
    )
    assert (
        store.handle_http_request(
            "GET", "/ota/manifest", client_host="127.0.0.1", host_header="evil.com:49620"
        ).status
        == 403
    )

    # Non-GET -> 405
    resp_post = store.handle_http_request("POST", "/ota/manifest", client_host="127.0.0.1")
    assert resp_post.status == 405
    assert resp_post.headers["Allow"] == "GET"

    # Reject ABI != 1 and oversized bundle
    with pytest.raises(OtaError) as abi_exc:
        store.publish_bundle(code_v1, abi=2)
    assert abi_exc.value.code == "OTA_ABI_MISMATCH"

    with pytest.raises(OtaError) as size_exc:
        store.publish_bundle(b"a" * (MAX_BUNDLE_BYTES + 1), abi=1)
    assert size_exc.value.code == "INVALID_TASK_MODULE_SIZE"

    # Publish v2, then rollback to v1 (verifying precheck runs again)
    code_v2 = _make_valid_task_module("v2", extra_handler="extra")
    manifest_v2 = store.publish_bundle(code_v2, abi=1, version="0.1.2")
    sha_v2 = manifest_v2["sha256"]
    assert sha_v2 != sha_v1
    assert store.get_manifest()["sha256"] == sha_v2

    precheck_calls: list[bytes] = []

    def _record_precheck(raw: bytes) -> dict[str, Any]:
        precheck_calls.append(raw)
        return run_node_precheck(raw, script_path=PRECHECK_SCRIPT)

    rolled = store.rollback_bundle(sha_v1, version="0.1.1", precheck=_record_precheck)
    assert rolled["sha256"] == sha_v1
    assert rolled["rolled_back"] is True
    assert len(precheck_calls) == 1
    assert store.get_manifest()["sha256"] == sha_v1

    # Live tamper detection: mutate v1 bundle -> store and HTTP return None / 404
    bundle_file = store.bundles_dir / f"{sha_v1}.js"
    bundle_file.write_bytes(code_v1.encode("utf-8") + b"\n// tampered")
    assert store.get_bundle(sha_v1) is None
    assert store.get_manifest() is None
    assert store.handle_http_request("GET", "/ota/manifest", client_host="127.0.0.1").status == 404
    assert (
        store.handle_http_request(
            "GET", f"/ota/bundles/{sha_v1}.js", client_host="127.0.0.1"
        ).status
        == 404
    )

    # Rollback to tampered bundle fails with OTA_HASH_MISMATCH
    with pytest.raises(OtaError) as tamper_exc:
        store.rollback_bundle(sha_v1)
    assert tamper_exc.value.code == "OTA_HASH_MISMATCH"


# ---------------------------------------------------------------------------
# 3. Node 22 sandbox precheck_task_module.mjs tests
# ---------------------------------------------------------------------------


def test_node_precheck_accepts_repo_task_module() -> None:
    rc, res = _run_node_precheck_cli(file_path=TASK_MODULE_JS)
    assert rc == 0, res
    assert res["ok"] is True
    assert res["abi"] == 1
    assert res["sideEffects"] == 0
    assert res["handlerCount"] >= 1
    assert all(h.startswith("/bridge/eprjphys/") for h in res["handlers"])


@pytest.mark.parametrize(
    ("label", "snippet"),
    [
        ("eda_get", "const x = eda.pcb_Document;"),
        ("eda_set", "eda.foo = 1;"),
        ("setTimeout", "setTimeout(() => {}, 10);"),
        ("setInterval", "setInterval(() => {}, 10);"),
        ("fetch", "fetch('http://127.0.0.1:49620/health');"),
    ],
)
def test_node_precheck_rejects_top_level_side_effects(label: str, snippet: str) -> None:
    bad_code = snippet + "\n" + _make_valid_task_module(label)
    rc, res = _run_node_precheck_cli(bad_code)
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "TOP_LEVEL_SIDE_EFFECT_FORBIDDEN"


def test_node_precheck_rejects_abi_and_handler_violations() -> None:
    # ABI mismatch
    bad_abi = _make_valid_task_module("bad").replace("abi: 1,", "abi: 2,", 1)
    rc_abi, res_abi = _run_node_precheck_cli(bad_abi)
    assert rc_abi == 1
    assert res_abi["code"] == "TASK_MODULE_ABI_MISMATCH"

    # Bad handler prefix
    bad_prefix = _make_valid_task_module("bad").replace(
        "'/bridge/eprjphys/ping'", "'/bridge/evil/ping'"
    )
    rc_pfx, res_pfx = _run_node_precheck_cli(bad_prefix)
    assert rc_pfx == 1
    assert res_pfx["code"] == "TASK_MODULE_HANDLER_INVALID"

    # Invalid timeout
    rc_to, res_to = _run_node_precheck_cli(_make_valid_task_module("ok"), timeout_ms=50)
    assert rc_to == 1
    assert res_to["code"] == "INVALID_PRECHECK_TIMEOUT"


def test_node_precheck_kills_infinite_loop_worker_on_timeout() -> None:
    rc, res = _run_node_precheck_cli("while (true) {}", timeout_ms=300)
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "TASK_MODULE_PRECHECK_TIMEOUT"


def test_node_precheck_blocks_vm_realm_leak_and_dynamic_codegen() -> None:
    # Inert realm-isolation proof: setTimeout.constructor must stay inside the VM realm
    # (hostFn === Function, so leakedHostRealmFunction is false and isIdle() returns false).
    realm_probe = (
        "const hostFn = typeof setTimeout !== 'undefined' && setTimeout\n"
        "  ? setTimeout.constructor : null;\n"
        "const leakedHostRealmFunction = typeof hostFn === 'function' && hostFn !== Function;\n"
        "const eprjphysTaskModule = {\n"
        "  abi: 1,\n"
        "  isIdle: () => leakedHostRealmFunction,\n"
        "  setOwnershipGuard: () => {},\n"
        "  setExecutionDeadline: () => {},\n"
        "  handlers: { '/bridge/eprjphys/realm_check': () => {} },\n"
        "};\n"
    )
    rc, res = _run_node_precheck_cli(realm_probe)
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "TASK_MODULE_ABI_MISMATCH"

    with pytest.raises(OtaError) as ota_exc:
        run_node_precheck(realm_probe, script_path=PRECHECK_SCRIPT)
    assert ota_exc.value.code == "TASK_MODULE_ABI_MISMATCH"

    # Also verify setInterval and fetch constructors belong solely to the VM realm.
    for guard_name in ("setInterval", "fetch"):
        probe = realm_probe.replace("setTimeout", guard_name)
        rc_g, res_g = _run_node_precheck_cli(probe)
        assert rc_g == 1
        assert res_g["ok"] is False
        assert res_g["code"] == "TASK_MODULE_ABI_MISMATCH"

    # Catching a side-effect error must still fail with TOP_LEVEL_SIDE_EFFECT_FORBIDDEN.
    caught_probe = (
        "let leaked = false;\n"
        "try { eda.pcb_Document; } catch (err) {\n"
        "  leaked = err.constructor !== Error || err.constructor.constructor !== Function;\n"
        "}\n"
        + _make_valid_task_module("caught")
    )
    rc_c, res_c = _run_node_precheck_cli(caught_probe)
    assert rc_c == 1
    assert res_c["ok"] is False
    assert res_c["code"] == "TOP_LEVEL_SIDE_EFFECT_FORBIDDEN"

    # Dynamic code generation (eval / new Function) must be blocked by vm codeGeneration.
    for expr in ("eval('1 + 1');", "new Function('return 1')();"):
        rc_d, res_d = _run_node_precheck_cli(expr + "\n" + _make_valid_task_module("codegen"))
        assert rc_d == 1
        assert res_d["ok"] is False
        assert res_d["code"] == "TASK_MODULE_EVAL_ERROR"


def test_node_precheck_enforces_permission_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Verify run_node_precheck invokes Node with --permission, --allow-fs-read, and --stdin.
    recorded_cmds: list[list[str]] = []
    real_run = subprocess.run

    def _spy_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list):
            recorded_cmds.append([str(c) for c in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("eprjphys.server.ota.subprocess.run", _spy_run)
    res = run_node_precheck(_make_valid_task_module("perm"), script_path=PRECHECK_SCRIPT)
    assert res["ok"] is True
    assert len(recorded_cmds) == 1
    ota_cmd = recorded_cmds[0]
    assert "--permission" in ota_cmd
    assert f"--allow-fs-read={PRECHECK_SCRIPT.resolve()}" in ota_cmd
    assert "--stdin" in ota_cmd
    assert not any(arg.startswith("--allow-fs-write") for arg in ota_cmd)
    assert "--allow-worker" not in ota_cmd
    assert "--allow-addons" not in ota_cmd

    # 2. Verify build_eext.run_task_module_precheck also passes --permission and --stdin.
    import importlib.util

    spec = importlib.util.spec_from_file_location("_test_build_eext", BUILD_EEXT_PY)
    assert spec is not None and spec.loader is not None
    build_eext_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_eext_mod)

    build_cmds: list[list[str]] = []

    def _spy_build_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list):
            build_cmds.append([str(c) for c in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(build_eext_mod.subprocess, "run", _spy_build_run)
    build_res = build_eext_mod.run_task_module_precheck(EXT_DIR)
    assert build_res["ok"] is True
    assert len(build_cmds) == 1
    b_cmd = build_cmds[0]
    assert "--permission" in b_cmd
    assert f"--allow-fs-read={PRECHECK_SCRIPT.resolve()}" in b_cmd
    assert "--stdin" in b_cmd
    assert not any(arg.startswith("--allow-fs-write") for arg in b_cmd)
    assert "--allow-worker" not in b_cmd
    assert "--allow-addons" not in b_cmd

    # 3. Verify Node --permission with no --allow-* flags (the child evaluator profile)
    # denies host filesystem read/write, child_process, and worker_threads.
    perm_probe = real_run(
        [
            "node",
            "--permission",
            "--max-old-space-size=64",
            "-e",
            (
                "const fs = require('node:fs');"
                "const cp = require('node:child_process');"
                "const { Worker } = require('node:worker_threads');"
                "const results = {};"
                "for (const [name, fn] of ["
                "  ['fsRead', () => fs.readFileSync('/etc/hosts')],"
                "  ['fsWrite', () => fs.writeFileSync('/tmp/eprjphys_perm_test', 'x')],"
                "  ['childProc', () => cp.spawnSync(process.execPath, ['-v'])],"
                "  ['worker', () => new Worker('1', { eval: true })],"
                "]) {"
                "  try { fn(); results[name] = 'ALLOWED'; }"
                "  catch (err) { results[name] = err && err.code ? err.code : String(err); }"
                "}"
                "console.log(JSON.stringify(results));"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert perm_probe.returncode == 0, perm_probe.stderr
    perm_results = json.loads(perm_probe.stdout.strip().splitlines()[-1])
    assert perm_results == {
        "fsRead": "ERR_ACCESS_DENIED",
        "fsWrite": "ERR_ACCESS_DENIED",
        "childProc": "ERR_ACCESS_DENIED",
        "worker": "ERR_ACCESS_DENIED",
    }


# ---------------------------------------------------------------------------
# 4. hot_update.js state machine tests (live loopback HTTP + Node WebCrypto)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.node
def test_hot_update_state_machine_in_node(tmp_path: Path) -> None:
    store = OtaBundleStore(tmp_path / "ota_live", allow_js_bundles=True)
    code_v2 = _make_valid_task_module("v2", extra_handler="v2check")
    manifest_v2 = store.publish_bundle(code_v2, abi=1, version="0.2.0")

    with _ota_http_server(store) as base_url:
        harness = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const hotUpdateCode = fs.readFileSync({json.dumps(str(HOT_UPDATE_JS))}, 'utf8');
const hotUpdate = new Function(hotUpdateCode + '\\nreturn eprjphysHotUpdate;')();

async function main() {{
  // 1. Reject non-loopback origins strictly
  for (const bad of [
    'https://example.com',
    'http://192.168.1.50:49620',
    'ws://127.0.0.1:49620',
    'http://localhost.evil.com:49620',
    'http://0.0.0.0:49620',
  ]) {{
    assert.throws(
      () => hotUpdate.validateLoopbackOtaOrigin(bad),
      (err) => err && err.code === 'OTA_ORIGIN_NOT_LOOPBACK',
      'Expected rejection for ' + bad
    );
  }}
  assert.equal(hotUpdate.validateLoopbackOtaOrigin('http://127.0.0.1:49620/'), 'http://127.0.0.1:49620');
  assert.equal(hotUpdate.validateLoopbackOtaOrigin('http://localhost:49620'), 'http://localhost:49620');

  const bundled = {{
    abi: 1,
    tag: 'bundled',
    isIdle: () => true,
    setOwnershipGuard: () => {{}},
    setExecutionDeadline: () => {{}},
    handlers: {{
      '/bridge/eprjphys/ping': async () => ({{ ok: true, tag: 'bundled' }}),
    }},
  }};

  // 2. Graceful unsupported fallback when Function or crypto.subtle.digest is unavailable
  const unsupportedNoFn = hotUpdate.createOtaManager({{
    origin: {json.dumps(base_url)},
    bundledModule: bundled,
    FunctionCtor: null,
  }});
  assert.equal(unsupportedNoFn.getStatus().state, 'unsupported');
  const uRes = await unsupportedNoFn.check();
  assert.equal(uRes.ok, false);
  assert.equal(uRes.state, 'unsupported');
  assert.equal(unsupportedNoFn.getModule().tag, 'bundled');

  const unsupportedNoCrypto = hotUpdate.createOtaManager({{
    origin: {json.dumps(base_url)},
    bundledModule: bundled,
    crypto: {{}},
  }});
  assert.equal(unsupportedNoCrypto.getStatus().state, 'unsupported');

  // 3. Idle-only swap barrier (busy -> deferred)
  let isBusy = true;
  const mgr = hotUpdate.createOtaManager({{
    origin: {json.dumps(base_url)},
    bundledModule: bundled,
    busy: () => isBusy,
  }});
  assert.equal(mgr.getStatus().state, 'bundled');
  const busyRes = await mgr.check();
  assert.equal(busyRes.ok, false);
  assert.equal(busyRes.deferred, true);
  assert.equal(busyRes.code, 'TASK_MODULE_BUSY');
  assert.equal(mgr.getModule().tag, 'bundled');

  // 4. bundled -> probation -> confirmed
  isBusy = false;
  const swapRes = await mgr.check();
  assert.equal(swapRes.ok, true);
  assert.equal(swapRes.swapped, true);
  assert.equal(swapRes.revision, {json.dumps(manifest_v2["sha256"])});
  assert.equal(mgr.getStatus().state, 'probation');
  assert.equal(mgr.getModule().tag, 'v2');
  const pingRes = await mgr.getHandlers()['/bridge/eprjphys/ping']();
  assert.equal(pingRes.tag, 'v2');

  assert.equal(mgr.getStatus().state, 'probation');
  assert.equal(mgr.confirmTask, undefined);
  await mgr.taskModule.handlers['/bridge/eprjphys/v2check']();
  assert.equal(mgr.getStatus().state, 'confirmed');
  assert.equal(mgr.getStatus().confirmedTasks, 1);

  // 5. rollback() -> rolled-back + adds bad sha256 to rejected Set -> subsequent check skips it
  const rbStatus = mgr.rollback();
  assert.equal(rbStatus.state, 'rolled-back');
  assert.equal(mgr.getModule().tag, 'bundled');
  assert.equal(mgr.isRejected({json.dumps(manifest_v2["sha256"])}), true);

  const recheck = await mgr.check();
  assert.equal(recheck.ok, true);
  assert.equal(recheck.skipped, true);
  assert.equal(recheck.reason, 'REVISION_REJECTED');
  assert.equal(mgr.getModule().tag, 'bundled');

  // 6. Live SHA-256 mismatch detection via tampered fetch keeps current module intact
  const fakeSha = 'a'.repeat(64);
  const badHashMgr = hotUpdate.createOtaManager({{
    origin: 'http://127.0.0.1:49620',
    bundledModule: bundled,
    fetch: async (url) => {{
      if (url.endsWith('/ota/manifest')) {{
        return {{
          ok: true,
          status: 200,
          text: async () => JSON.stringify({{ abi: 1, sha256: fakeSha, bytes: 5 }}),
        }};
      }}
      return {{ ok: true, status: 200, text: async () => '12345' }};
    }},
  }});
  const badHashRes = await badHashMgr.check();
  assert.equal(badHashRes.ok, false);
  assert.equal(badHashRes.code, 'OTA_HASH_MISMATCH');
  assert.equal(badHashMgr.getStatus().state, 'failed');
  assert.equal(badHashMgr.getModule().tag, 'bundled');

  // 7. Handler superset violation rejected cleanly
  const badSupersetCode =
    'var eprjphysTaskModule = {{ abi: 1, isIdle: () => true, ' +
    'setOwnershipGuard: () => {{}}, setExecutionDeadline: () => {{}}, ' +
    'handlers: {{ "/bridge/eprjphys/other": async () => ({{ ok: true }}) }} }};';
  const cryptoMod = require('node:crypto');
  const badSupersetBytes = Buffer.from(badSupersetCode, 'utf8');
  const badSupersetSha = cryptoMod.createHash('sha256').update(badSupersetBytes).digest('hex');
  const badSupersetMgr = hotUpdate.createOtaManager({{
    origin: 'http://127.0.0.1:49620',
    bundledModule: bundled,
    fetch: async (url) => {{
      if (url.endsWith('/ota/manifest')) {{
        return {{
          ok: true,
          status: 200,
          text: async () => JSON.stringify({{
            abi: 1,
            sha256: badSupersetSha,
            bytes: badSupersetBytes.byteLength,
          }}),
        }};
      }}
      return {{ ok: true, status: 200, text: async () => badSupersetCode }};
    }},
  }});
  const badSupRes = await badSupersetMgr.check();
  assert.equal(badSupRes.ok, false);
  assert.equal(badSupRes.code, 'TASK_MODULE_HANDLER_SUPERSET_VIOLATION');
  assert.equal(badSupersetMgr.getModule().tag, 'bundled');

  console.log(JSON.stringify({{ ok: true }}));
}}

main().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert proc.returncode == 0, (
            f"Node harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
        assert json.loads(proc.stdout.strip().splitlines()[-1])["ok"] is True


# ---------------------------------------------------------------------------
# 5. build_eext.py --precheck & buildStamp embedding tests
# ---------------------------------------------------------------------------


@pytest.mark.node
def test_build_eext_precheck_and_deterministic_build_stamp(tmp_path: Path) -> None:
    # 1. --check-only --precheck passes
    chk = subprocess.run(
        [sys.executable, str(BUILD_EEXT_PY), "--check-only", "--precheck"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert chk.returncode == 0, (
        f"build_eext --check-only --precheck failed:\n{chk.stdout}\n{chk.stderr}"
    )
    assert "precheck OK" in chk.stdout

    # 2. Unbundled dist/index.js falls back to 'source'
    node_check = subprocess.run(
        [
            "node",
            "-e",
            (
                "const fs = require('node:fs');"
                f"const code = fs.readFileSync({json.dumps(str(DIST_INDEX_JS))}, 'utf8');"
                "const ext = new Function(code + '; return edaEsbuildExportName;')();"
                "const info = ext.getBuildInfo();"
                "if (info.buildStamp !== 'source') "
                "throw new Error('Expected source, got ' + info.buildStamp);"
                "const packed = ext.packJsonEnvelope('k', { a: 1 }, false);"
                "const unpacked = ext.unpackJsonEnvelope(packed, 'k');"
                "if (unpacked.a !== 1) throw new Error('Envelope roundtrip failed');"
                "console.log(JSON.stringify(info));"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert node_check.returncode == 0, node_check.stderr
    assert json.loads(node_check.stdout.strip())["buildStamp"] == "source"

    # 3. Packaged .eext embeds explicit deterministic buildStamp without mutating source files
    stamp = "0.1.0+deadbee+202612081530"
    out_eext = tmp_path / "stamped.eext"
    pkg = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--output",
            str(out_eext),
            "--precheck",
            "--build-stamp",
            stamp,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert pkg.returncode == 0, f"build_eext packaging failed:\n{pkg.stdout}\n{pkg.stderr}"
    with zipfile.ZipFile(out_eext, "r") as zf:
        dist_js = zf.read("dist/index.js").decode("utf-8")
        iframe_html = zf.read("iframe/index.html").decode("utf-8")
        assert stamp in dist_js
        assert "__EPRJPHYS_BUILD_STAMP__" not in dist_js
        assert stamp in iframe_html
        assert "__EPRJPHYS_BUILD_STAMP__" not in iframe_html
        # The CLI ships the scripts inline. Check definitions, not just callers,
        # including the local name suffix used by the minifier.
        for name, module, abi in (
            ("task_module.js", "eprjphysTaskModule", "ABI_VERSION"),
            ("hot_update.js", "eprjphysHotUpdate", "EXPECTED_ABI"),
        ):
            assert name not in zf.namelist()
            assert re.search(
                rf"\bvar\s+{module}\d*\s*=\s*\(\(\)\s*=>\s*\{{\s*"
                rf"""["']use strict["'];\s*const\s+{abi}\s*=\s*1;""",
                iframe_html,
            )

    # Source file still retains placeholder token (not mutated on disk)
    assert "__EPRJPHYS_BUILD_STAMP__" in DIST_INDEX_JS.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 6. Store-channel JS hot-swap disablement & Ed25519 signed catalog manifests
# ---------------------------------------------------------------------------


def test_ota_store_disables_js_bundles_by_default_and_signs_catalog_manifests(
    tmp_path: Path,
) -> None:
    # Default store has allow_js_bundles=False
    store = OtaBundleStore(tmp_path / "ota_default")
    assert store.allow_js_bundles is False

    # Even if a legacy .js bundle exists on disk, serving it or its manifest returns 403
    legacy_store = OtaBundleStore(tmp_path / "ota_default", allow_js_bundles=True)
    code_v1 = _make_valid_task_module("v1")
    manifest_v1 = legacy_store.publish_bundle(code_v1, abi=1, version="0.1.1")
    sha_v1 = manifest_v1["sha256"]

    resp_js = store.handle_http_request(
        "GET", f"/ota/bundles/{sha_v1}.js", client_host="127.0.0.1", host_header="127.0.0.1:49620"
    )
    assert resp_js.status == 403
    assert json.loads(resp_js.body.decode("utf-8"))["error_type"] == "OtaJsBundlesDisabledError"

    resp_m_js = store.handle_http_request(
        "GET", "/ota/manifest", client_host="127.0.0.1", host_header="127.0.0.1:49620"
    )
    assert resp_m_js.status == 403
    assert json.loads(resp_m_js.body.decode("utf-8"))["error_type"] == "OtaJsBundlesDisabledError"

    # Publish an Ed25519-signed JSON knowledge pack manifest
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    key_id = compute_key_id(pub)
    catalog_pack = {
        "schema_version": 1,
        "pack_id": "test-knowledge-pack",
        "revision": "2026.12.29-r1",
        "domains": {"numeric_rules": {"design_rules": {"drop_warn_pct": 2.5}}},
    }
    signed_manifest = store.publish_catalog_manifest(
        catalog_pack,
        private_seed=seed,
        version="0.2.0",
    )
    assert signed_manifest["kind"] == "catalog_pack"
    assert signed_manifest["signature_alg"] == "Ed25519"
    assert signed_manifest["key_id"] == key_id
    assert verify_ota_manifest_signature(signed_manifest, public_key_raw_b64=pub_b64)

    # Tampered manifest fails signature verification
    tampered = dict(signed_manifest)
    tampered["revision"] = "2099.01.01-evil"
    assert not verify_ota_manifest_signature(tampered, public_key_raw_b64=pub_b64)

    # Wrong public key fails signature verification
    _, other_pub = ed25519_generate_keypair()
    other_pub_b64 = base64.b64encode(other_pub).decode("ascii")
    assert not verify_ota_manifest_signature(signed_manifest, public_key_raw_b64=other_pub_b64)

    # HTTP serving of signed JSON knowledge pack manifest and payload succeeds
    # when store trusts the signing key (and fails closed under a different key)
    resp_wrong_key = store.handle_http_request(
        "GET", "/ota/manifest", client_host="127.0.0.1", host_header="127.0.0.1:49620"
    )
    assert resp_wrong_key.status == 404

    trusted_store = OtaBundleStore(tmp_path / "ota_default", public_key_raw_b64=pub_b64)
    resp_cat_m = trusted_store.handle_http_request(
        "GET", "/ota/manifest", client_host="127.0.0.1", host_header="127.0.0.1:49620"
    )
    assert resp_cat_m.status == 200
    served_m = json.loads(resp_cat_m.body.decode("utf-8"))
    assert served_m["sha256"] == signed_manifest["sha256"]
    assert verify_ota_manifest_signature(served_m, public_key_raw_b64=pub_b64)

    resp_cat_p = trusted_store.handle_http_request(
        "GET",
        f"/ota/catalogs/{signed_manifest['sha256']}.json",
        client_host="127.0.0.1",
        host_header="127.0.0.1:49620",
    )
    assert resp_cat_p.status == 200
    assert json.loads(resp_cat_p.body.decode("utf-8"))["pack_id"] == "test-knowledge-pack"


def test_build_eext_store_channel_strips_js_hotswap_and_enforces_guard(tmp_path: Path) -> None:
    out_store = tmp_path / "store.eext"
    pkg = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--output",
            str(out_store),
            "--precheck",
            "--watermark-channel",
            "store",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert pkg.returncode == 0, f"store build_eext failed:\n{pkg.stdout}\n{pkg.stderr}"
    with zipfile.ZipFile(out_store, "r") as zf:
        assert "hot_update.js" not in zf.namelist()
        for name in zf.namelist():
            if not name.endswith((".js", ".html")):
                continue
            content = zf.read(name).decode("utf-8")
            assert "new Function" not in content, f"new Function found in {name}"
            assert "/ota/manifest" not in content, f"/ota/manifest found in {name}"
            assert "/ota/bundles/" not in content, f"/ota/bundles/ found in {name}"

    # Verify validate_store_bundle_contents flags remaining new Function or JS OTA fetch calls
    sys.path.insert(0, str(EXT_DIR))
    try:
        import build_eext  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(EXT_DIR))

    errs_fn = build_eext.validate_store_bundle_contents(
        {"iframe/index.html": "<script>const f = new Function('return 1');</script>"},
        {},
        [],
    )
    assert any("Function constructor" in e for e in errs_fn), errs_fn

    errs_manifest = build_eext.validate_store_bundle_contents(
        {"iframe/index.html": "<script>fetch('/ota/manifest');</script>"},
        {},
        [],
    )
    assert any("manifest" in e for e in errs_manifest), errs_manifest

    errs_bundle = build_eext.validate_store_bundle_contents(
        {"dist/index.js": "const u = '/ota/bundles/' + sha + '.js';"},
        {},
        [],
    )
    assert any("bundle" in e for e in errs_bundle), errs_bundle

    errs_eval = build_eext.validate_store_bundle_contents(
        {"dist/index.js": "const x = eval('1 + 1');"},
        {},
        [],
    )
    assert any("eval" in e for e in errs_eval), errs_eval

    errs_exe = build_eext.validate_store_bundle_contents(
        {"dist/index.js": "console.log('ok');"},
        {"engine/Bootstrap.exe": (b"MZ", zipfile.ZIP_STORED)},
        [],
    )
    assert any("engine/Bootstrap.exe" in e for e in errs_exe), errs_exe

    errs_host_dom = build_eext.validate_store_bundle_contents(
        {"dist/index.js": "const id = 'eprjphys-collapsed-panel-style';"},
        {},
        [],
    )
    assert any("stylesheet" in e for e in errs_host_dom), errs_host_dom


@pytest.mark.node
def test_build_eext_defaults_to_store_safe_and_enforces_dev_js_ota_guardrails(
    tmp_path: Path,
) -> None:
    # 1. Default build with NO flags produces a store-safe archive
    out_default = tmp_path / "default.eext"
    pkg_default = subprocess.run(
        [sys.executable, str(BUILD_EEXT_PY), "--output", str(out_default)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert pkg_default.returncode == 0, (
        f"default build_eext failed:\n{pkg_default.stdout}\n{pkg_default.stderr}"
    )
    with zipfile.ZipFile(out_default, "r") as zf:
        assert "hot_update.js" not in zf.namelist()
        dist_js = zf.read("dist/index.js").decode("utf-8")
        iframe_html = zf.read("iframe/index.html").decode("utf-8")
        for name, content in (("dist/index.js", dist_js), ("iframe/index.html", iframe_html)):
            assert "@@BEGIN_DEV_JS_OTA" not in content, name
            assert "@@BEGIN_DEV_HOST_DOM" not in content, name
            assert "eprjphys-collapsed-panel-style" not in content, name
            assert "__eprjphysForwarded" not in content, name
            assert "new Function" not in content, name
            assert "/ota/manifest" not in content, name
            assert "/ota/bundles/" not in content, name
        # Verify runtime build channel token is 'store'
        node_check = subprocess.run(
            ["node", "-"],
            input=dist_js + "\nconsole.log(JSON.stringify(edaEsbuildExportName.getBuildInfo()));",
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
        )
        assert json.loads(node_check.stdout)["buildChannel"] == "store"

    # 2. --dev-js-ota + --sign-key must exit non-zero with a clear error
    fake_key = tmp_path / "dummy.pem"
    fake_key.write_text("dummy", encoding="utf-8")
    bad_signed = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--dev-js-ota",
            "--sign-key",
            str(fake_key),
            "--output",
            str(tmp_path / "bad_signed.eext"),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_signed.returncode != 0
    assert "--dev-js-ota" in bad_signed.stderr
    assert not (tmp_path / "bad_signed.eext").exists()

    # 3. --dev-js-ota + --watermark-channel store must exit non-zero with a clear error
    bad_store_chan = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--dev-js-ota",
            "--watermark-channel",
            "store",
            "--output",
            str(tmp_path / "bad_store_chan.eext"),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_store_chan.returncode != 0
    assert "--dev-js-ota" in bad_store_chan.stderr
    assert not (tmp_path / "bad_store_chan.eext").exists()

    # 4. --dev-js-ota + --store must exit non-zero
    bad_store_flag = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--dev-js-ota",
            "--store",
            "--check-only",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_store_flag.returncode != 0
    assert "--dev-js-ota" in bad_store_flag.stderr

    # 5. --dev-js-ota on an unsigned non-store channel succeeds and sets buildChannel to 'dev'
    out_dev = tmp_path / "dev_ota.eext"
    ok_dev = subprocess.run(
        [sys.executable, str(BUILD_EEXT_PY), "--dev-js-ota", "--output", str(out_dev)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert ok_dev.returncode == 0, f"--dev-js-ota failed:\n{ok_dev.stdout}\n{ok_dev.stderr}"
    with zipfile.ZipFile(out_dev, "r") as zf:
        dev_dist = zf.read("dist/index.js").decode("utf-8")
        dev_check = subprocess.run(
            ["node", "-"],
            input=dev_dist + "\nconsole.log(JSON.stringify(edaEsbuildExportName.getBuildInfo()));",
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
        )
        assert json.loads(dev_check.stdout)["buildChannel"] == "dev"



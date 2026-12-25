"""Tests for jlc-extension/build_iframe.py (deterministic single-file iframe assembly)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
BUILD_IFRAME_PY = EXT_DIR / "build_iframe.py"


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_iframe_under_test", BUILD_IFRAME_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_committed_index_html_matches_assembled_sources() -> None:
    builder = _load_builder()
    assert builder.check() == [], "run `python jlc-extension/build_iframe.py` and commit index.html"
    partials = builder.list_partials()
    assert partials, "template must include partials"
    for rel in partials:
        assert (EXT_DIR / "iframe" / "src" / rel).is_file(), rel


def test_assembly_is_deterministic_and_eol_insensitive(tmp_path: Path) -> None:
    builder = _load_builder()
    src = tmp_path / "src"
    (src / "css").mkdir(parents=True)
    (src / "index.tpl.html").write_bytes(b"<style>\r\n@@include css/a.css\r\n</style>\r\n")
    (src / "css" / "a.css").write_bytes(b".a { color: red; }\n")
    out = tmp_path / "index.html"
    assert builder.assemble(src) == "<style>\n.a { color: red; }\n</style>\n"
    assert builder.write(out, src) is True
    assert builder.write(out, src) is False
    assert builder.check(out, src) == []
    # CRLF checkout of the generated file is still "up to date".
    out.write_bytes(out.read_bytes().replace(b"\n", b"\r\n"))
    assert builder.check(out, src) == []
    (src / "css" / "a.css").write_text(".a { color: blue; }\n", encoding="utf-8")
    problems = builder.check(out, src)
    assert problems and "stale" in problems[0]


def test_include_cycle_and_escape_are_rejected(tmp_path: Path) -> None:
    builder = _load_builder()
    src = tmp_path / "src"
    src.mkdir()
    (src / "index.tpl.html").write_text("@@include a.html\n", encoding="utf-8")
    (src / "a.html").write_text("@@include index.tpl.html\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError, match="cycle"):
        builder.assemble(src)
    (src / "index.tpl.html").write_text("@@include ../x.html\n", encoding="utf-8")
    with pytest.raises(builder.IframeBuildError):
        builder.assemble(src)


def test_build_eext_precheck_runs_iframe_check() -> None:
    sys.path.insert(0, str(EXT_DIR))
    try:
        import build_eext  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(EXT_DIR))
    assert build_eext.run_iframe_build_check(EXT_DIR) > 0


def test_eds_shell_structure_and_tokens_contract() -> None:
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS, extract_token_block

    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
    assert extract_token_block(html_text) == EDS_TOKENS_CSS

    for ws in ("physics", "review", "signoff", "versions", "analytics"):
        assert f'data-ws="{ws}"' in html_text
    assert 'data-rtab="vcs"' not in html_text
    assert 'id="edsContextBar"' in html_text
    assert 'id="edsInspector"' in html_text
    assert 'id="edsStatusBar"' in html_text
    assert 'id="kpiCardTmax"' in html_text
    assert 'id="kpiCardDeltaT"' in html_text
    assert "function MetricAtom(" in html_text
    assert "function VerdictBadge(" in html_text
    assert "function StageCard(" in html_text
    assert "function TrendChart(" in html_text
    assert "function ChangeChip(" in html_text
    assert "Router.navigate" in html_text

    task_js = (EXT_DIR / "task_module.js").read_text(encoding="utf-8")
    assert "getCurrentTheme" in task_js
    assert "hostTheme" in task_js

    # Zero-config auto-load & per-project workspace isolation contracts
    assert "async function readEdaProjectContext(" in html_text
    assert "async function autoLoadOpenPcbIfReady(" in html_text
    assert "function applyAutoWorkspaceFromInspect(" in html_text
    assert "async function restoreAutoWorkspace(" in html_text
    assert "eprjphys_vcs_override_" in html_text
    assert 'id="btnRestoreAutoWorkspace"' in html_text

    # Remote endpoint confirmation, optional remember persistence, per-origin Vault Key,
    # and telemetry loopback guard.
    assert html_text.count("function initBridgeUrl(") == 1
    assert html_text.count("function getValidatedBridgeBase(") == 1
    assert 'id="edsConfirmCheckbox"' in html_text
    assert 'id="edsConfirmCheckboxRow"' in html_text
    assert "BRIDGE_URL_REMEMBER_REMOTE_KEY" in html_text
    assert "function isLoopbackEndpointUrl(" in html_text
    assert "function classifyEngineEndpoint(" in html_text
    assert "async function confirmAndApplyBridgeUrl(" in html_text
    assert "async function getVaultKeyForOrigin(" in html_text
    assert "await VaultSecurity.getVaultKeyForOrigin(baseUrl)" in html_text
    assert (
        "if (typeof isLoopbackEndpointUrl === 'function' && !isLoopbackEndpointUrl(base))"
        in html_text
    )


def test_frontend_endpoint_and_origin_vault_key_logic() -> None:
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    core_state_js = (EXT_DIR / "iframe" / "src" / "js" / "core_state.js").read_text(
        encoding="utf-8"
    )
    vault_js = (EXT_DIR / "iframe" / "src" / "js" / "vault_security.js").read_text(encoding="utf-8")
    script = f"""
const assert = require('assert');
const {{ webcrypto }} = require('crypto');
const store = new Map();
global.localStorage = {{
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}};
global.window = {{ localStorage: global.localStorage }};
Object.defineProperty(global, 'crypto', {{ value: webcrypto, configurable: true }});
{core_state_js}
{vault_js}
(async () => {{
  assert.strictEqual(isLoopbackEndpointUrl('http://127.0.0.1:49620'), true);
  assert.strictEqual(isLoopbackEndpointUrl('http://localhost:49620'), true);
  assert.strictEqual(isLoopbackEndpointUrl('http://[::1]:49620'), true);
  assert.strictEqual(isLoopbackEndpointUrl('http://localhost.evil.com:49620'), false);
  assert.strictEqual(isLoopbackEndpointUrl('https://solver.example.com:49620'), false);

  const plainRemote = classifyEngineEndpoint('http://10.0.0.5:49620');
  assert.strictEqual(plainRemote.isLoopback, false);
  assert.strictEqual(plainRemote.isRemotePlainHttp, true);

  const tlsRemote = classifyEngineEndpoint('https://solver.example.com:8443');
  assert.strictEqual(tlsRemote.isLoopback, false);
  assert.strictEqual(tlsRemote.isRemotePlainHttp, false);
  assert.strictEqual(tlsRemote.isHttps, true);

  const localKey = VaultSecurity.getVaultKey();
  assert.match(localKey, /^[a-f0-9]{{64}}$/);
  assert.strictEqual(await VaultSecurity.getVaultKeyForOrigin('http://127.0.0.1:49620'), localKey);

  const k1 = await VaultSecurity.getVaultKeyForOrigin('https://a.example.com:49620');
  const k2 = await VaultSecurity.getVaultKeyForOrigin('https://b.example.com:49620');
  assert.match(k1, /^[a-f0-9]{{64}}$/);
  assert.match(k2, /^[a-f0-9]{{64}}$/);
  assert.notStrictEqual(k1, localKey);
  assert.notStrictEqual(k2, localKey);
  assert.notStrictEqual(k1, k2);
  assert.strictEqual(await VaultSecurity.getVaultKeyForOrigin('https://a.example.com:49620'), k1);

  // Verify pure-JS HMAC fallback matches WebCrypto HMAC-SHA256 output identically
  const origSubtle = global.crypto.subtle;
  Object.defineProperty(global, 'crypto', {{
    value: {{ getRandomValues: webcrypto.getRandomValues.bind(webcrypto) }},
    configurable: true,
  }});
  const k3Fallback = await VaultSecurity.getVaultKeyForOrigin('https://c.example.com:49620');
  assert.match(k3Fallback, /^[a-f0-9]{{64}}$/);
  assert.notStrictEqual(k3Fallback, localKey);
  Object.defineProperty(global, 'crypto', {{
    value: {{ getRandomValues: webcrypto.getRandomValues.bind(webcrypto), subtle: origSubtle }},
    configurable: true,
  }});
  // Recompute k3 with WebCrypto via a fresh origin key check (rotate clears cache)
  const cryptoKey = await origSubtle.importKey(
    'raw', Buffer.from(localKey, 'hex'), {{ name: 'HMAC', hash: 'SHA-256' }}, false, ['sign']
  );
  const sig = await origSubtle.sign('HMAC', cryptoKey, Buffer.from('eprjphys/origin-vault/v1:https://c.example.com:49620'));
  const expectedK3 = Buffer.from(sig).toString('hex');
  assert.strictEqual(k3Fallback, expectedK3);
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_remote_bridge_remember_opt_in_flow(tmp_path: Path) -> None:
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    core_state_js = (EXT_DIR / "iframe" / "src" / "js" / "core_state.js").read_text(
        encoding="utf-8"
    )
    bridge_js = (EXT_DIR / "iframe" / "src" / "js" / "bridge_client.js").read_text(encoding="utf-8")
    bridge_endpoint_js = bridge_js.split("  function isSingleLineFilesystemPath(")[0]
    dist_js = (EXT_DIR / "dist" / "index.js").read_text(encoding="utf-8")

    js_test = f"""
const assert = require('assert');
const store = new Map();
const localStorageMock = {{
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}};
global.localStorage = localStorageMock;
global.window = {{ localStorage: localStorageMock }};
const bridgeInput = {{ value: '' }};
const techSummary = {{ textContent: '' }};
global.document = {{
  getElementById: (id) => {{
    if (id === 'bridgeUrl') return bridgeInput;
    if (id === 'cfgTechSummary') return techSummary;
    return null;
  }},
}};
let modalCalls = [];
let nextModalResult = {{ accepted: true, checked: false }};
global.openSettingsConfirmModal = async (opts) => {{
  modalCalls.push(opts);
  return nextModalResult;
}};
{core_state_js}
{bridge_endpoint_js}
(async () => {{
  // 1. Unauthorized remote URL without explicit remember key is cleared on init.
  store.set('eprjphys_bridge_url', 'https://remote.untrusted.example:49620');
  initBridgeUrl();
  assert.strictEqual(getValidatedBridgeBase(), 'http://127.0.0.1:49620');
  assert.strictEqual(store.has('eprjphys_bridge_url'), false);

  // 2. Confirming remote URL WITHOUT checking "保存并记住" stays session-only.
  nextModalResult = {{ accepted: true, checked: false }};
  const r1 = await confirmAndApplyBridgeUrl('http://192.168.1.50:49620');
  assert.strictEqual(r1.accepted, true);
  assert.strictEqual(r1.persisted, false);
  assert.strictEqual(getValidatedBridgeBase(), 'http://192.168.1.50:49620');
  assert.strictEqual(modalCalls.length, 1);
  assert.strictEqual(modalCalls[0].checkboxLabel, '保存并记住此外部地址');
  assert.strictEqual(modalCalls[0].checkboxChecked, false);
  assert.strictEqual(store.has('eprjphys_bridge_url'), false);
  assert.strictEqual(store.has('eprjphys_bridge_url_remember_remote'), false);
  assert.ok(techSummary.textContent.includes('仅本次会话'));

  // Reload reverts to loopback because it was not remembered.
  initBridgeUrl();
  assert.strictEqual(getValidatedBridgeBase(), 'http://127.0.0.1:49620');

  // 3. Confirming remote URL WITH checking "保存并记住" persists across reload.
  nextModalResult = {{ accepted: true, checked: true }};
  const r2 = await confirmAndApplyBridgeUrl('https://solver.corp.example:49620');
  assert.strictEqual(r2.accepted, true);
  assert.strictEqual(r2.persisted, true);
  assert.strictEqual(store.get('eprjphys_bridge_url'), 'https://solver.corp.example:49620');
  assert.strictEqual(store.get('eprjphys_bridge_url_remember_remote'), 'https://solver.corp.example:49620');
  assert.ok(techSummary.textContent.includes('已记住'));

  // Simulate reopening the panel / switching projects: remote URL is restored without re-prompting.
  confirmedRemoteOrigins.clear();
  initBridgeUrl();
  assert.strictEqual(getValidatedBridgeBase(), 'https://solver.corp.example:49620');
  assert.strictEqual(bridgeInput.value, 'https://solver.corp.example:49620');
  assert.ok(techSummary.textContent.includes('已记住'));
  const callsBeforeReapply = modalCalls.length;
  const r3 = await confirmAndApplyBridgeUrl('https://solver.corp.example:49620');
  assert.strictEqual(r3.accepted, true);
  assert.strictEqual(r3.persisted, true);
  assert.strictEqual(modalCalls.length, callsBeforeReapply);

  // 4. Switching back to loopback clears the remembered remote key.
  const r4 = await confirmAndApplyBridgeUrl('http://127.0.0.1:49620');
  assert.strictEqual(r4.accepted, true);
  assert.strictEqual(store.get('eprjphys_bridge_url'), 'http://127.0.0.1:49620');
  assert.strictEqual(store.has('eprjphys_bridge_url_remember_remote'), false);
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    script_path = tmp_path / "remember_remote_test.cjs"
    script_path.write_text(js_test, encoding="utf-8")
    proc = subprocess.run([node, str(script_path)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout

    # 5. A remembered remote endpoint suspends the background host.
    dist_preserve_test = f"""
const assert = require('assert');
const store = new Map([
  ['eprjphys_bridge_url', 'https://solver.corp.example:49620'],
  ['eprjphys_bridge_url_remember_remote', 'https://solver.corp.example:49620'],
]);
global.window = {{
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  }},
}};
let requestedUrl = null;
global.eda = {{
  sys_ClientUrl: {{
    request: async (url) => {{
      requestedUrl = url;
      return {{ ok: true, status: 200, json: async () => ({{ ok: true, version: '0.4.0' }}) }};
    }},
  }},
  sys_Message: {{ showToastMessage: () => {{}} }},
  sys_MessageBox: {{ showInformationMessage: () => {{}} }},
}};
{dist_js}
(async () => {{
  await edaEsbuildExportName.sendBridgeHeartbeat();
  assert.strictEqual(requestedUrl, null);
  assert.strictEqual(store.get('eprjphys_bridge_url'), 'https://solver.corp.example:49620');
  assert.strictEqual(store.get('eprjphys_bridge_url_remember_remote'), 'https://solver.corp.example:49620');
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    dist_script = tmp_path / "dist_preserve_test.cjs"
    dist_script.write_text(dist_preserve_test, encoding="utf-8")
    proc2 = subprocess.run([node, str(dist_script)], capture_output=True, text=True, check=False)
    assert proc2.returncode == 0, proc2.stderr or proc2.stdout


def test_plugin_security_and_telemetry_regressions(tmp_path: Path) -> None:
    import shutil
    import subprocess
    import zipfile

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    tw_js = (EXT_DIR / "iframe" / "src" / "js" / "telemetry_watermark.js").read_text(
        encoding="utf-8"
    )
    dist_js = (EXT_DIR / "dist" / "index.js").read_text(encoding="utf-8")

    # 1. CSS injection guard in EpWatermark.normalizeSpec + opt-out persistence + async EDA version
    js_test = f"""
const assert = require('assert');
const store = new Map([
  ['eprjphys.telemetry.enabled', '0'],
  ['eprjphys.telemetry.pending_sync', '1'],
]);
global.localStorage = {{
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}};
global.window = {{
  localStorage: global.localStorage,
  addEventListener: () => {{}},
  innerWidth: 1280,
}};
global.document = {{
  hidden: false,
  documentElement: {{
    setAttribute: () => {{}},
    removeAttribute: () => {{}},
    getAttribute: () => 'light',
  }},
  addEventListener: () => {{}},
  getElementById: () => null,
}};
global.hasEda = () => true;
global.eda = {{
  sys_Environment: {{
    getVersion: () => Promise.resolve('v4.2.15'),
  }},
}};
global.setInterval = () => 0;
global.setTimeout = () => 0;
{tw_js}
(async () => {{
  // Opt-out persisted in localStorage must survive reload
  assert.strictEqual(EpTelemetry.isEnabled(), false);
  assert.strictEqual(EpTelemetry.getPrivacyState().local_enabled, false);

  // Async Promise-based eda.sys_Environment.getVersion() resolves & caches cleanly
  await Promise.resolve();
  assert.strictEqual(EpTelemetry.detectHostEdaVersion(), '4.2.x');

  // CSS injection payload in overlay_data_uri must be rejected
  const bad = EpWatermark.applySpec({{
    overlay_data_uri: 'data:image/png;base64,AAAA"); background-image:url("https://evil.example/x',
  }});
  assert.strictEqual(bad.overlay_data_uri, '');

  // Valid base64 PNG data URI is accepted
  const good = EpWatermark.applySpec({{
    overlay_data_uri: 'data:image/png;base64,iVBORw0KGgo=',
  }});
  assert.strictEqual(good.overlay_data_uri, 'data:image/png;base64,iVBORw0KGgo=');
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    tw_script = tmp_path / "tw_test.cjs"
    tw_script.write_text(js_test, encoding="utf-8")
    proc = subprocess.run([node, str(tw_script)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout

    # 2. dist/index.js must not restore non-loopback bridge URLs from localStorage
    dist_test = f"""
const assert = require('assert');
const store = new Map([['eprjphys_bridge_url', 'https://remote.evil.example:49620']]);
global.window = {{
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  }},
}};
let requestedUrl = null;
global.eda = {{
  sys_ClientUrl: {{
    request: async (url) => {{
      requestedUrl = url;
      return {{ ok: true, status: 200, json: async () => ({{ ok: true, version: '0.4.0' }}) }};
    }},
  }},
  sys_Message: {{ showToastMessage: () => {{}} }},
  sys_MessageBox: {{ showInformationMessage: () => {{}} }},
}};
{dist_js}
(async () => {{
  await edaEsbuildExportName.sendBridgeHeartbeat();
  assert.strictEqual(requestedUrl, 'http://127.0.0.1:49620/health');
  assert.strictEqual(store.has('eprjphys_bridge_url'), false);
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    dist_script = tmp_path / "dist_test.cjs"
    dist_script.write_text(dist_test, encoding="utf-8")
    proc2 = subprocess.run([node, str(dist_script)], capture_output=True, text=True, check=False)
    assert proc2.returncode == 0, proc2.stderr or proc2.stdout

    # 3. Signed .eext attestation hashes must match the exact final packaged ZIP bytes
    from eprjphys.server import release_trust as rt

    local_key = rt.resolve_local_private_key_path(repo_root=REPO_ROOT)
    if local_key is not None:
        sys.path.insert(0, str(EXT_DIR))
        try:
            import build_eext  # type: ignore[import-not-found]
        finally:
            sys.path.remove(str(EXT_DIR))
        out_eext = tmp_path / "signed_exact.eext"
        version = json.loads((EXT_DIR / "extension.json").read_text("utf-8"))["version"]
        stamp = f"{version}+test+202612151200"
        build_eext.build_eext(
            EXT_DIR,
            out_eext,
            build_stamp=stamp,
            private_key_path=local_key,
        )
        with zipfile.ZipFile(out_eext, "r") as zf:
            att = __import__("json").loads(zf.read(rt.ATTESTATION_FILENAME).decode("utf-8"))
            expected_map = {}
            for name in zf.namelist():
                if name == rt.ATTESTATION_FILENAME:
                    continue
                expected_map[name] = rt.compute_bytes_sha256(zf.read(name))
            trust = rt.verify_attestation_document(
                att,
                expected_artifact_kind="jlc_extension",
                expected_artifacts=expected_map,
                base_version=version,
                build_stamp=stamp,
            )
            assert trust.verified is True, trust


def test_ui_ux_bugfix_regressions() -> None:
    import shutil
    import subprocess

    html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")

    # BUG-04: Global opaque <dialog> + #pinoutPreviewDialog surface & ::backdrop;
    # no undefined surface tokens
    assert "#pinoutPreviewDialog::backdrop" in html_text
    assert "dialog::backdrop" in html_text
    assert "--bg-elevated" not in html_text
    assert "--bg-surface" not in html_text
    assert "--border-default" not in html_text

    # BUG-08: Pinout preview & export read project_digest.counts
    assert "function resolvePinoutMeta(" in html_text
    assert "counts.components" in html_text

    # BUG-10 & JSON-free UX: PI dialog tab field isolation + structured regulator/load tables
    assert "const tabFields = {" in html_text
    assert "data-intent-tables" in html_text
    assert "function renderStructuredIntentTables(" in html_text

    # BUG-05: Silkscreen custom image vector SVG + PNG export
    assert "function buildCustomCanvasVectorSvg(" in html_text

    # BUG-12: Top revision breadcrumb prioritizes active VCS branch
    assert "const vcsBr = (state.vcs && state.vcs.initialized" in html_text

    # BUG-14: GND frequency subtitle sync, and virtual via drill unit/placeholder
    assert "2.5D R(f)+jωL+jωC · DC~' + EDS.frequency(fmaxMhz * 1e6)" in html_text
    assert "孔径(mm)" in html_text

    # BUG-03 & BUG-15: SI study preserves activeStudy on net change, shows technical_detail,
    # translates generic
    assert "let activeStudy = null;" in html_text
    assert "generic: '通用规范'" in html_text

    # BUG-17: Filter/ESD mode 2 merges impedance nets and rail role components
    assert "const impChecks = (typeof getImpedanceChecks === 'function'" in html_text

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    # Behavioral JS check for BUG-09 (formatLinePatchSpec ignores via patches)
    # and BUG-08 (resolvePinoutMeta)
    patching_js = (EXT_DIR / "iframe" / "src" / "js" / "physics_patching.js").read_text(
        encoding="utf-8"
    )
    pinout_js = (EXT_DIR / "iframe" / "src" / "js" / "physics_pinout.js").read_text(
        encoding="utf-8"
    )
    fmt_line_fn = (
        patching_js.split("function formatLinePatchSpec(p)")[1]
        .split("function buildNativeApplyPatchPayload")[0]
        .replace("{", "function formatLinePatchSpec(p) {", 1)
    )
    resolve_pinout_fn = (
        pinout_js.split("function resolvePinoutMeta(data, pins)")[1]
        .split("async function exportProjectPinout")[0]
        .replace("{", "function resolvePinoutMeta(data, pins) {", 1)
    )
    script = f"""
const assert = require('assert');
global.state = {{ filename: 'DAPLINK.epro2', projectName: 'DAPLINK' }};
global.MIL_PER_MM = 39.37007874;
global.fmtNum = (v, d) => Number(v).toFixed(d);
global.hasTraceApi = () => false;
global.hasTraceCreateApi = () => false;
{fmt_line_fn}
assert.strictEqual(formatLinePatchSpec({{ kind: 'add_thermal_via', x_mm: 10, y_mm: 20 }}), '');
assert.strictEqual(formatLinePatchSpec({{ kind: 'add_current_via', x_mm: 10, y_mm: 20 }}), '');
assert.strictEqual(formatLinePatchSpec({{ kind: 'add_stitching_via', x_mm: 10, y_mm: 20 }}), '');
assert.ok(
  formatLinePatchSpec({{ kind: 'widen_trace', target_width_mm: 0.6 }}).includes('加宽走线')
);

{resolve_pinout_fn}
const m1 = resolvePinoutMeta({{
  project_digest: {{ project_name: 'DAPLINK', counts: {{ components: 42, pins: 186, nets: 28 }} }},
}}, []);
assert.strictEqual(m1.totalComponents, 42);
assert.strictEqual(m1.totalPins, 186);
assert.strictEqual(m1.totalNets, 28);
const m2 = resolvePinoutMeta({{}}, [
  {{ designator: 'U1', pin: '1', net: '+3V3' }},
  {{ designator: 'U1', pin: '2', net: 'GND' }},
  {{ designator: 'R1', pin: '1', net: '+3V3' }},
]);
assert.strictEqual(m2.totalComponents, 2);
assert.strictEqual(m2.totalPins, 3);
assert.strictEqual(m2.totalNets, 2);
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_development_iframe_derives_version_from_manifest() -> None:
    page = _load_builder().assemble()
    version = json.loads((EXT_DIR / "extension.json").read_text("utf-8"))["version"]
    assert "__EPRJPHYS_VERSION__" not in page
    assert f"const EXTENSION_BASE_VERSION = '{version}'" in page


def test_patch_canvas_tooltip_status_labels_and_hint() -> None:
    """Regression: canvas patch tooltip must clearly explain proposed patches instead of bare '未勾选'."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not available")

    hm_js = (EXT_DIR / "iframe" / "src" / "js" / "physics_heatmap.js").read_text(
        encoding="utf-8"
    )
    fn_src = (
        hm_js.split("function showCanvasPatchTooltip(hb, px, py)")[1]
        .split("  function ", 1)[0]
        .replace("{", "function showCanvasPatchTooltip(hb, px, py) {", 1)
    )
    script = f"""
const assert = require('assert');
const tip = {{
  innerHTML: '',
  offsetWidth: 240,
  offsetHeight: 80,
  style: {{}},
  classList: {{ add() {{}}, remove() {{}} }},
}};
const wrap = {{ getBoundingClientRect: () => ({{ width: 800, height: 600 }}) }};
global.$ = (id) => (id === 'canvasTooltip' ? tip : id === 'heatmapCanvas' ? {{ parentElement: wrap }} : null);
global.escapeHtml = (s) => String(s == null ? '' : s);
global.translatePatchKind = (k) => (k === 'add_thermal_via' ? '散热过孔' : String(k));
global.fmtNum = (v, d) => Number(v).toFixed(d);
global.state = {{ whatIfResult: null }};
let selectableFlag = true;
global.isPatchSelectable = () => selectableFlag;
{fn_src}

const patch = {{
  kind: 'add_thermal_via',
  net: '+3V3',
  x_mm: 14.05,
  y_mm: 3.22,
  hole_mil: 11.8,
  diameter_mil: 23.6,
  explanation: '在高温点附近添加散热过孔',
}};

// Unchecked selectable proposal -> clear '待选建议' + explanatory hint, never cryptic '未勾选'
showCanvasPatchTooltip({{ kind: 'patch', idx: 0, patch, xMm: 14.05, yMm: 3.22, applied: false, checked: false }}, 100, 100);
assert.ok(tip.innerHTML.includes('[待选建议]'), tip.innerHTML);
assert.ok(!tip.innerHTML.includes('[未勾选]'), tip.innerHTML);
assert.ok(tip.innerHTML.includes('非板上已有过孔'), tip.innerHTML);

// Checked proposal -> '已选待应用'
showCanvasPatchTooltip({{ kind: 'patch', idx: 0, patch, xMm: 14.05, yMm: 3.22, applied: false, checked: true }}, 100, 100);
assert.ok(tip.innerHTML.includes('[已选待应用]'), tip.innerHTML);
assert.ok(!tip.innerHTML.includes('非板上已有过孔'), tip.innerHTML);

// Applied proposal -> '已应用'
showCanvasPatchTooltip({{ kind: 'patch', idx: 0, patch, xMm: 14.05, yMm: 3.22, applied: true, checked: false }}, 100, 100);
assert.ok(tip.innerHTML.includes('[已应用]'), tip.innerHTML);

// Non-selectable manual reference -> '仅手动参考'
selectableFlag = false;
showCanvasPatchTooltip({{ kind: 'patch', idx: 0, patch, xMm: 14.05, yMm: 3.22, applied: false, checked: false }}, 100, 100);
assert.ok(tip.innerHTML.includes('[仅手动参考]'), tip.innerHTML);
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout

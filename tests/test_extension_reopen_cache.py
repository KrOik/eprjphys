"""Execute the extension's actual JS in fresh WebView-like contexts sharing only storage."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parents[1] / "jlc-extension" / "iframe" / "src" / "js"
NODE = shutil.which("node")
pytestmark = [pytest.mark.node, pytest.mark.skipif(not NODE, reason="Node.js is needed for extension behavior tests")]

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const scripts = ['sha256_fallback', 'bridge_protocol', 'core_state', 'vault_security', 'components', 'bridge_client',
                 'performance_guard', 'progressive_runner', 'physics_intent', 'physics_board', 'physics_analysis'];
const source = scripts.map(name => fs.readFileSync(name + '.js', 'utf8')).join('\n');

function storage() {
  const values = new Map();
  return {
    values, getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key)
  };
}

function page(localStorage, desktop = true, sessionStorage = storage()) {
  const elements = new Map(), requests = [], banners = [], timers = [];
  const noop = () => {};
  function element(id) {
    if (!elements.has(id)) {
      const attrs = new Map();
      const item = Object.assign(new EventTarget(), {
        value: '', style: {}, dataset: {}, children: [],
        classList: {toggle: noop}, open: false, shows: 0,
        focus: noop, scrollIntoView: noop, querySelector: () => null,
        showModal() { this.open = true; this.shows++; },
        close() { this.open = false; },
        click() { this.dispatchEvent(new Event('click')); this.onclick?.(); },
        getAttribute: k => attrs.get(k) ?? null,
        setAttribute: (k, v) => attrs.set(k, String(v)),
        replaceChildren(...kids) { this.children = [...kids]; },
        appendChild(opt) { this.children.push(opt); if (opt.selected) this.value = opt.value; }
      });
      elements.set(id, item);
    }
    return elements.get(id);
  }
  element('dxSelect').value = '0.5';
  Object.defineProperty(element('bannerBody'), 'innerHTML', {set: v => banners.push(v)});
  const send = (url, method, body, headers) => {
    const req = {url, method, headers, payload: body && JSON.parse(body)};
    requests.push(req);
    return ctx.reply(req);
  };
  const ctx = vm.createContext({
    console, URL, URLSearchParams, AbortController, DOMException, TextEncoder, atob, btoa,
    crypto: webcrypto, localStorage, requests, banners, element,
    window: { localStorage, sessionStorage,
              fetch: (url, o) => send(url, o.method, o.body, o.headers) },
    document: {getElementById: element, createElement: () => element(Symbol()),
               addEventListener: noop, querySelectorAll: () => []},
    eda: desktop ? {sys_ClientUrl: {request: (url, method, body, o) =>
      send(url, method, body, o.headers)}} : null,
    reply: () => ({ok: true}),
    setTimeout: (fn, ms) => ms === 0 ? timers.push(fn) : setTimeout(fn, ms),
    clearTimeout, setInterval, clearInterval,
    EngineController: {observeTask: noop, syncComputeHud: noop},
    AppStore: {refresh: noop, clearSelection: noop}, TopologyWorkbench: {invalidate: noop},
    scheduleHeatmapRender: noop, renderRightPane: noop, renderKpis: noop,
    renderLayerTabs: noop, renderHeatmap: noop, setParseWarnings: noop,
    renderParseWarningsBar: noop, hideCanvasTooltip: noop, updateRailsTabBadge: noop,
    clearEdaHighlights: noop, renderRoleEditor: noop, renderIntentDrawer: noop,
    loadIntentFromBridge: noop, seedRailRolesFromRails: () => ({}),
    getActiveBoundaryOverrides: () => ({}), computeDropPct: () => null,
    escapeHtml: s => String(s ?? ''), syncModeTabs: noop
  });
  vm.runInContext("'use strict';\n" + source, ctx);
  // Run the real intent reset on board changes, without rendering the drawer or
  // sending unrelated intent requests through the analysis-only mock bridge.
  Object.assign(ctx, {
    renderRoleEditor: noop, renderIntentDrawer: noop,
    loadIntentFromBridge: noop, prefetchIntentFromBridge: () => null,
  });
  ctx.s = vm.runInContext('state', ctx);
  ctx.s.connected = true;
  ctx.guard = vm.runInContext('PerformanceGuard', ctx);
  ctx.vault = vm.runInContext('VaultSecurity', ctx);
  ctx.dialog = element('edsPerfConfirmDialog');
  ctx.confirm = () => element('btnPerfConfirm95').click();
  ctx.defer = () => element('btnPerfDeferSolve').click();
  ctx.large = (hash, doc, token = 'transient') => Object.assign(ctx.s, {
    boardToken: token, geometryHash: hash, loadedDocumentUuid: doc,
    boardSummary: {counts: {copper_layers: 6}}, filename: 'private.epro2'
  });
  const analyze = ctx.handleAnalyze;
  ctx.handleAnalyze = opts => ctx.running = analyze(opts);
  ctx.inspect = async (token, cacheSource, { failAfterDelta = false } = {}) => {
    ctx.reply = ({url, payload}) => {
      if (url.endsWith('/inspect')) return {
        ok: true, board_token: token, geometry_hash: 'stable',
        board_summary: {large_project: {is_large: true}},
        rails: [{net:'3V3', nominal_voltage_v:3.3, max_current_a:1, analyzable:true}]
      };
      if (url.includes('/jobs/progress/cancel')) return { ok: true };
      if (url.includes('/jobs/progress')) {
        const params = new URL(url, 'http://127.0.0.1').searchParams;
        const sinceSeq = Number(params.get('since_seq') || 0);
        if (failAfterDelta && sinceSeq === 0) {
          return {
            ok: true, job_id: 'job-1', status: 'running', seq: 1,
            progress: {
              percent: 45, current_label_zh: '电热场已就绪', pending_items: ['layout_audit'],
            },
            deltas: [{ seq: 1, stage_id: 'dc_ir_vias', patch: {
              summary: { net: '3V3', max_drop_mv: 5, board_audits_deferred: true },
              heatmaps: [{ layer: 'Top', drop_mv: [1] }],
            } }],
          };
        }
        return {
          ok: true, job_id: 'job-1', status: 'error', seq: 1,
          error: { error: 'audit interrupted', user_message: 'audit interrupted' },
          deltas: [],
        };
      }
      assert.ok(url.endsWith('/analyze'));
      if (failAfterDelta) {
        return {
          ok: true, progressive_job: true, job_id: 'job-1', status: 'running', seq: 0,
          progress: {
            percent: 5, current_label_zh: '准备物理检查',
            pending_items: ['dc_ir_vias', 'layout_audit'],
          },
        };
      }
      return {
        ok: true, status: 'done', geometry_hash: 'stable',
        performance_mode: payload.performance_mode,
        summary: {net: '3V3', board_audits_deferred: false, max_drop_mv: 5},
        heatmaps: [{ layer: 'Top', drop_mv: [1] }],
        cache: {hit: !!cacheSource, source: cacheSource, age_s: 12}
      };
    };
    await ctx.inspectBoardBase64('private.epro2', 'YWJj', {
      autoAnalyze:true, identity:{documentUuid:'pcb-a'}
    });
    assert.equal(timers.length, 1);
    timers.shift()();
  };
  return ctx;
}
"""


def run_js(body: str) -> None:
    assert NODE is not None
    script = (
        _HARNESS
        + "\n(async () => {\n"
        + body
        + r"""
})().then(() => console.log('completed'), err => {console.error(err); process.exitCode = 1;});
"""
    )
    proc = subprocess.run(
        [NODE, "-"],
        cwd=JS_DIR,
        input=script,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        check=False,
    )
    # A promise waiting on an unexpected dialog must not pass just because Node exited.
    assert proc.returncode == 0 and "completed" in proc.stdout, proc.stderr or proc.stdout


@pytest.mark.parametrize("desktop", [True, False], ids=["eda", "fetch"])
def test_request_headers_are_owned_by_the_endpoint(desktop: bool) -> None:
    run_js(
        "const desktop = "
        + str(desktop).lower()
        + ";\n"
        + r"""
const store = storage(), p = page(store, desktop);
p.s.documentUuid = 'pcb-1';
const supplied = {'x-eprjphys-VAULT-key': 'old', 'X-EprjPhys-Vault-Key': 'old2', 'X-Test':'ok'};
const vaultFields = h => Object.keys(h).filter(n => n.toLowerCase() === 'x-eprjphys-vault-key');
const endpoints = ['http://127.0.0.1:49620', 'https://LOCALHOST/', 'http://[::1]:49620'];
for (const base of endpoints) {
  vm.runInContext('activeBridgeOrigin = ' + JSON.stringify(base), p);
  await p.bridgeRequest('/health', 'GET', null, supplied);
  await p.bridgeRequest('/api/v1/analyze', 'POST', {n: 3}, {headers: supplied});
  const {headers, payload} = p.requests.at(-1);
  assert.equal(headers['X-Test'], 'ok');
  assert.equal(headers['X-EprjPhys-Document-Uuid'], 'pcb-1');
  assert.ok(headers['X-EprjPhys-Client-Id']);
  assert.equal(payload.n, 3);
}
assert.equal(store.values.size, 0); // no creation/lookup of a client key on loopback
assert.equal(vaultFields(supplied).length, 2);
for (const r of p.requests) assert.equal(vaultFields(r.headers).length, 0);
const keys = [];
for (const base of ['https://localhost.invalid', 'https://solver.invalid:443',
                    'https://localhost.invalid']) {
  vm.runInContext('activeBridgeOrigin = ' + JSON.stringify(base), p);
  await p.bridgeRequest('/api/v1/analyze', 'POST', {}, {headers: supplied});
  const headers = p.requests.at(-1).headers;
  assert.equal(vaultFields(headers).length, 1);
  const key = headers['X-EprjPhys-Vault-Key'];
  assert.equal(key, await p.vault.getVaultKeyForOrigin(base));
  assert.notEqual(key, p.vault.getVaultKey());
  keys.push(key);
}
assert.equal(keys[0], keys[2]);
assert.notEqual(keys[0], keys[1]);
"""
    )


def test_reopen_restores_only_the_active_eda_board() -> None:
    run_js(r"""
const store = storage(), tab = storage(), first = page(store, true, tab);
first.large('stable', 'pcb-a', 'board-a');
first.savePanelSessionPointer({selectedRail: '3V3'});
assert.equal(first.loadPanelSessionPointer().boardToken, 'board-a');
assert.equal(page(store).loadPanelSessionPointer(), null);
assert.equal(store.values.size, 0);

const next = page(store, true, tab);
next.eda.dmt_Pcb = {getCurrentPcbInfo: async () => ({uuid: 'pcb-b'})};
next.reply = () => ({
  ok: true, found: true, document_uuid: 'pcb-a', inspect: {board_token: 'board-a'}
});
assert.equal(await next.restoreCachedSession(), false);
const params = new URL(next.requests[0].url).searchParams;
assert.equal(params.get('document_uuid'), 'pcb-b');
assert.equal(params.has('board_token'), false);
assert.ok(!next.s.boardToken);

next.reply = () => ({
  ok: true, found: true, document_uuid: 'pcb-b', inspect: {board_token: 'board-b'}
});
assert.equal(await next.restoreCachedSession(), true);
assert.equal(next.s.boardToken, 'board-b');
assert.equal(next.s.loadedDocumentUuid, 'pcb-b');
""")


def test_preview_does_not_load_another_panels_latest_board() -> None:
    run_js(r"""
const preview = page(storage(), false);
assert.equal(await preview.restoreCachedSession(), false);
assert.equal(preview.requests.length, 0);

const tab = storage(), original = page(storage(), false, tab);
original.s.boardToken = 'sample';
original.savePanelSessionPointer();
const reopened = page(storage(), false, tab);
reopened.reply = () => ({ok: true, found: true, inspect: {board_token: 'other'}});
assert.equal(await reopened.restoreCachedSession(), false);
assert.ok(!reopened.s.boardToken);
assert.equal(new URL(reopened.requests[0].url).searchParams.get('board_token'), 'sample');
reopened.reply = () => ({ok: true, found: true, inspect: {board_token: 'sample'}});
assert.equal(await reopened.restoreCachedSession(), true);
assert.equal(reopened.s.boardToken, 'sample');
""")


def test_reopen_keeps_both_request_keys_and_shows_each_cache_tier() -> None:
    run_js(r"""
const store = storage(), first = page(store);
await first.inspect('archive-one', null);
assert.equal(first.dialog.shows, 1);
assert.match(first.banners.at(-1), /等待确认/);
first.confirm();
await first.running;
assert.equal(first.requests.length, 2);
assert.doesNotMatch(first.banners.at(-1), /命中/);
assert.equal(first.s.perfModeEnabled, false);
const second = page(store);
await second.inspect('archive-two', 'disk');
await second.running;
assert.equal(second.dialog.shows, 0);
assert.equal(second.requests.length, 2);
for (const p of [first, second]) {
  const req = p.requests[1].payload;
  assert.equal(req.progressive, true);
  assert.equal(req.skip_return_path, false);
  assert.equal(req.performance_mode, true);
  assert.equal(req.resource_budget_ratio, 0.75);
  assert.equal(req.force_refresh, false);
  assert.equal(p.s.activePerfModeTasks, 0);
  assert.equal(p.s.analysisCache.size, 1);
  assert.equal(p.s.analysis.summary.board_audits_deferred, false);
}
const comparable = p => p.requests.slice(1).map(({payload:{board_token, ...args}}) => args);
assert.deepEqual(comparable(first), comparable(second));
assert.deepEqual([...first.s.analysisCache.keys()], [...second.s.analysisCache.keys()]);
assert.ok(second.banners.every(msg => !msg.includes('等待确认')));
assert.ok(second.banners.some(msg => msg.includes('沿用性能模式')));
assert.match(second.banners.at(-1), /命中磁盘缓存/);
assert.equal(second.s.lastCacheOrigin, 'server_disk');
await second.handleAnalyze();
assert.equal(second.requests.length, 2);
assert.equal(second.s.lastCacheOrigin, 'client');
await second.handleAnalyze({forceRefresh:true});
assert.equal(second.requests.length, 3);
const forced = second.requests.at(-1).payload;
assert.ok(forced.force_refresh && forced.performance_mode);
assert.doesNotMatch(JSON.stringify([...store.values]), /archive-|private\.epro2|3V3|pcb-a/);
""")


def test_partial_hit_cannot_look_like_a_complete_cached_result() -> None:
    run_js(r"""
const store = storage();
store.setItem('eprjphys_perf_mode_enabled', '1');
for (const mode of ['error', null, 'disk']) {
  const p = page(store);
  await p.inspect('token', mode === 'error' ? null : mode, { failAfterDelta: mode === 'error' });
  await p.running;
  assert.equal(p.dialog.shows, 0);
  if (mode === 'error') {
    assert.match(p.banners.at(-1), /检查中断|已保留已完成的结果/);
    assert.equal(p.s.analysisCache.size, 0);
    assert.equal(p.s.analysis.summary.board_audits_deferred, true);
  } else if (!mode) {
    assert.equal(p.s.lastCacheOrigin, 'computed');
    assert.doesNotMatch(p.banners.at(-1), /命中/);
  } else {
    assert.equal(p.s.lastCacheOrigin, 'server_disk');
    assert.match(p.banners.at(-1), /命中磁盘缓存/);
  }
}
assert.equal(store.values.size, 1); // global preference does not opt in individual boards
""")


def test_workspace_warning_preserves_both_cache_hits_and_diagnostics() -> None:
    run_js(r"""
const p = page(storage());
await p.inspect('token', 'disk');
p.s.workspaceError = '版本库暂不可用。';
p.s.workspaceErrorDetail = '测试诊断详情';
p.confirm();
await p.running;
assert.match(p.element('banner').className, /warn/);
assert.match(p.banners.at(-1), /命中磁盘缓存/);
assert.match(p.banners.at(-1), /版本库暂不可用。/);
assert.match(p.banners.at(-1), /测试诊断详情/);
assert.equal(p.s.lastCacheOrigin, 'server_disk');
""")


def test_explicit_confirmation_is_scoped_reversible_and_large_only() -> None:
    run_js(r"""
const store = storage(), p = page(store);
p.large('geometry-a', 'document');
const decision = p.guard.confirmBeforeSolve();
p.confirm();
assert.equal((await decision).performanceMode, true);
const reopened = page(store);
reopened.large('geometry-b', 'document');
const next = reopened.guard.confirmBeforeSolve({triggerSource: 'auto'});
assert.equal(reopened.dialog.open, true);
reopened.defer();
assert.equal((await next).allowed, false);
reopened.large('geometry-a', 'document');
assert.equal((await reopened.guard.confirmBeforeSolve()).performanceMode, true);
assert.equal(reopened.s.deferredSolve, null);
reopened.s.boardSummary = {counts:{copper_layers:2}};
assert.equal((await reopened.guard.confirmBeforeSolve()).performanceMode, false);
reopened.large('geometry-a', 'document');
reopened.guard.syncStatusPill();
reopened.element('perfModeStatusPill').click();
const afterReset = page(store);
afterReset.large('geometry-a', 'document');
const again = afterReset.guard.confirmBeforeSolve();
assert.equal(afterReset.dialog.open, true);
afterReset.defer();
assert.equal((await again).allowed, false);
""")


def test_document_fallback_never_uses_archive_token_or_an_unrelated_open_tab() -> None:
    run_js(r"""
const store = storage(), p = page(store);
p.large('token-a', 'doc-a', 'token-a');
const first = p.guard.confirmBeforeSolve();
p.confirm();
await first;
assert.doesNotMatch(JSON.stringify([...store.values]), /token-a/);
const reopened = page(store);
reopened.large('token-b', 'doc-a', 'token-b');
assert.equal((await reopened.guard.confirmBeforeSolve()).performanceMode, true);
assert.equal(reopened.dialog.shows, 0);
reopened.s.loadedDocumentUuid = null;
reopened.s.loadedBoardIdentity = null;
reopened.s.documentUuid = 'doc-a';
const unknown = reopened.guard.confirmBeforeSolve();
assert.equal(reopened.dialog.open, true);
reopened.confirm();
await unknown;
assert.doesNotMatch(JSON.stringify([...store.values]), /token-b/);
""")


def test_defer_and_stale_modal_are_not_consent() -> None:
    run_js(r"""
const store = storage(), p = page(store);
p.large('a', 'doc-a');
const pending = p.guard.confirmBeforeSolve();
const duplicate = await p.guard.confirmBeforeSolve({triggerSource:'auto'});
assert.equal(duplicate.coalesced, true);
p.dialog.dispatchEvent(new Event('cancel'));
assert.equal((await pending).allowed, false);
const old = p.guard.confirmBeforeSolve();
p.large('b', 'doc-b');
p.confirm();
assert.equal((await old).superseded, true);
const newer = p.guard.confirmBeforeSolve();
p.large('c', 'doc-c');
const current = p.guard.confirmBeforeSolve({triggerSource:'auto'});
assert.equal((await newer).superseded, true);
assert.equal(p.dialog.open, true);
p.defer();
assert.equal((await current).allowed, false);
assert.equal(store.values.size, 0);
""")


def test_storage_errors_fall_back_to_session_without_changing_the_global_flag() -> None:
    run_js(r"""
const denied = () => {throw Error('storage disabled')};
for (const store of [
  {getItem: denied, setItem: denied},
  {getItem: () => 'invalid-json', setItem: denied},
  {getItem: () => '{}', setItem: denied}
]) {
  const p = page(store);
  p.large('alpha');
  const choice = p.guard.confirmBeforeSolve();
  p.confirm();
  assert.equal((await choice).allowed, true);
  assert.equal((await p.guard.confirmBeforeSolve()).performanceMode, true);
  assert.equal(p.s.perfModeEnabled, false);
  assert.equal(p.dialog.shows, 1);
  const fresh = page(store);
  fresh.large('alpha');
  const pending = fresh.guard.confirmBeforeSolve();
  assert.equal(fresh.dialog.shows, 1);
  fresh.defer();
  await pending;
}
""")

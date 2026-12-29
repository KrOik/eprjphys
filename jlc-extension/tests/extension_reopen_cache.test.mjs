import { webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const JS_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');
const SCRIPTS = [
  'sha256_fallback', 'bridge_protocol', 'core_state', 'vault_security', 'components', 'bridge_client',
  'performance_guard', 'progressive_runner', 'physics_intent', 'physics_board', 'physics_analysis',
];
const SOURCE = SCRIPTS.map(name => readFileSync(resolve(JS_DIR, `${name}.js`), 'utf8')).join('\n');

function storage() {
  const values = new Map();
  return {
    values,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key),
  };
}

function page(localStorage, desktop = true, sessionStorage = storage()) {
  const elements = new Map();
  const requests = [];
  const banners = [];
  const timers = [];
  const noop = () => {};

  function element(id) {
    if (!elements.has(id)) {
      const attrs = new Map();
      const item = Object.assign(new EventTarget(), {
        value: '',
        style: {},
        dataset: {},
        children: [],
        classList: { toggle: noop },
        open: false,
        shows: 0,
        focus: noop,
        scrollIntoView: noop,
        querySelector: () => null,
        showModal() { this.open = true; this.shows += 1; },
        close() { this.open = false; },
        click() { this.dispatchEvent(new Event('click')); this.onclick?.(); },
        getAttribute: k => attrs.get(k) ?? null,
        setAttribute: (k, v) => attrs.set(k, String(v)),
        replaceChildren(...kids) { this.children = [...kids]; },
        appendChild(opt) { this.children.push(opt); if (opt.selected) this.value = opt.value; },
      });
      elements.set(id, item);
    }
    return elements.get(id);
  }

  element('dxSelect').value = '0.5';
  Object.defineProperty(element('bannerBody'), 'innerHTML', { set(v) { banners.push(v); } });

  const send = (url, method, body, headers) => {
    const req = { url, method, headers, payload: body && JSON.parse(body) };
    requests.push(req);
    return ctx.reply(req);
  };

  const ctx = vm.createContext({
    console,
    URL,
    URLSearchParams,
    AbortController,
    DOMException: globalThis.DOMException,
    TextEncoder,
    atob,
    btoa,
    crypto: webcrypto,
    localStorage,
    requests,
    banners,
    element,
    window: {
      localStorage,
      sessionStorage,
      fetch: (url, o) => send(url, o.method, o.body, o.headers),
    },
    document: {
      getElementById: element,
      createElement: () => element(Symbol()),
      addEventListener: noop,
      querySelectorAll: () => [],
    },
    eda: desktop
      ? { sys_ClientUrl: { request: (url, method, body, o) => send(url, method, body, o.headers) } }
      : null,
    reply: () => ({ ok: true }),
    setTimeout: (fn, ms) => (ms === 0 ? timers.push(fn) : setTimeout(fn, ms)),
    clearTimeout,
    setInterval,
    clearInterval,
    EngineController: { observeTask: noop, syncComputeHud: noop },
    AppStore: { refresh: noop, clearSelection: noop },
    TopologyWorkbench: { invalidate: noop },
    scheduleHeatmapRender: noop,
    renderRightPane: noop,
    renderKpis: noop,
    renderLayerTabs: noop,
    renderHeatmap: noop,
    setParseWarnings: noop,
    renderParseWarningsBar: noop,
    hideCanvasTooltip: noop,
    updateRailsTabBadge: noop,
    clearEdaHighlights: noop,
    renderRoleEditor: noop,
    renderIntentDrawer: noop,
    loadIntentFromBridge: noop,
    seedRailRolesFromRails: () => ({}),
    getActiveBoundaryOverrides: () => ({}),
    computeDropPct: () => null,
    escapeHtml: s => String(s ?? ''),
    syncModeTabs: noop,
  });

  vm.runInContext(`'use strict';\n${SOURCE}`, ctx);
  Object.assign(ctx, {
    renderRoleEditor: noop,
    renderIntentDrawer: noop,
    loadIntentFromBridge: noop,
    prefetchIntentFromBridge: () => null,
  });
  ctx.s = vm.runInContext('state', ctx);
  ctx.s.connected = true;
  ctx.guard = vm.runInContext('PerformanceGuard', ctx);
  ctx.vault = vm.runInContext('VaultSecurity', ctx);
  ctx.dialog = element('edsPerfConfirmDialog');
  ctx.confirm = () => element('btnPerfConfirm95').click();
  ctx.defer = () => element('btnPerfDeferSolve').click();
  ctx.large = (hash, doc, token = 'transient') => Object.assign(ctx.s, {
    boardToken: token,
    geometryHash: hash,
    loadedDocumentUuid: doc,
    boardSummary: { counts: { copper_layers: 6 } },
    filename: 'private.epro2',
  });
  const analyze = ctx.handleAnalyze;
  ctx.handleAnalyze = opts => { ctx.running = analyze(opts); return ctx.running; };
  ctx.inspect = async (token, cacheSource, { failAfterDelta = false } = {}) => {
    ctx.reply = ({ url, payload }) => {
      if (url.endsWith('/inspect')) {
        return {
          ok: true,
          board_token: token,
          geometry_hash: 'stable',
          board_summary: { large_project: { is_large: true } },
          rails: [{ net: '3V3', nominal_voltage_v: 3.3, max_current_a: 1, analyzable: true }],
        };
      }
      if (url.includes('/jobs/progress/cancel')) return { ok: true };
      if (url.includes('/jobs/progress')) {
        const params = new URL(url, 'http://127.0.0.1').searchParams;
        const sinceSeq = Number(params.get('since_seq') || 0);
        if (failAfterDelta && sinceSeq === 0) {
          return {
            ok: true, job_id: 'job-1', status: 'running', seq: 1,
            progress: { percent: 45, current_label_zh: '电热场已就绪', pending_items: ['layout_audit'] },
            deltas: [{
              seq: 1, stage_id: 'dc_ir_vias',
              patch: {
                summary: { net: '3V3', max_drop_mv: 5, board_audits_deferred: true },
                heatmaps: [{ layer: 'Top', drop_mv: [1] }],
              },
            }],
          };
        }
        return {
          ok: true, job_id: 'job-1', status: 'error', seq: 1,
          error: { error: 'audit interrupted', user_message: 'audit interrupted' },
          deltas: [],
        };
      }
      expect(url.endsWith('/analyze')).toBe(true);
      if (failAfterDelta) {
        return {
          ok: true, progressive_job: true, job_id: 'job-1', status: 'running', seq: 0,
          progress: { percent: 5, current_label_zh: '准备物理检查', pending_items: ['dc_ir_vias', 'layout_audit'] },
        };
      }
      return {
        ok: true, status: 'done', geometry_hash: 'stable',
        performance_mode: payload.performance_mode,
        summary: { net: '3V3', board_audits_deferred: false, max_drop_mv: 5 },
        heatmaps: [{ layer: 'Top', drop_mv: [1] }],
        cache: { hit: !!cacheSource, source: cacheSource, age_s: 12 },
      };
    };
    await ctx.inspectBoardBase64('private.epro2', 'YWJj', {
      autoAnalyze: true, identity: { documentUuid: 'pcb-a' },
    });
    expect(timers).toHaveLength(1);
    timers.shift()();
  };
  return ctx;
}

describe('extension reopen cache and PerformanceGuard persistence', () => {
  it.each([true, false])('owns request vault headers per endpoint (desktop=%s)', async desktop => {
    const store = storage();
    const p = page(store, desktop);
    p.s.documentUuid = 'pcb-1';
    const supplied = { 'x-eprjphys-VAULT-key': 'old', 'X-EprjPhys-Vault-Key': 'old2', 'X-Test': 'ok' };
    const vaultFields = h => Object.keys(h).filter(n => n.toLowerCase() === 'x-eprjphys-vault-key');

    for (const base of ['http://127.0.0.1:49620', 'https://LOCALHOST/', 'http://[::1]:49620']) {
      vm.runInContext(`activeBridgeOrigin = ${JSON.stringify(base)}`, p);
      await p.bridgeRequest('/health', 'GET', null, supplied);
      await p.bridgeRequest('/api/v1/analyze', 'POST', { n: 3 }, { headers: supplied });
      const { headers, payload } = p.requests.at(-1);
      expect(headers['X-Test']).toBe('ok');
      expect(headers['X-EprjPhys-Document-Uuid']).toBe('pcb-1');
      expect(headers['X-EprjPhys-Client-Id']).toBeTruthy();
      expect(payload.n).toBe(3);
    }
    expect(store.values.size).toBe(0);
    expect(vaultFields(supplied)).toHaveLength(2);
    for (const r of p.requests) expect(vaultFields(r.headers)).toHaveLength(0);

    const keys = [];
    for (const base of ['https://localhost.invalid', 'https://solver.invalid:443', 'https://localhost.invalid']) {
      vm.runInContext(`activeBridgeOrigin = ${JSON.stringify(base)}`, p);
      await p.bridgeRequest('/api/v1/analyze', 'POST', {}, { headers: supplied });
      const headers = p.requests.at(-1).headers;
      expect(vaultFields(headers)).toHaveLength(1);
      const key = headers['X-EprjPhys-Vault-Key'];
      expect(key).toBe(await p.vault.getVaultKeyForOrigin(base));
      expect(key).not.toBe(p.vault.getVaultKey());
      keys.push(key);
    }
    expect(keys[0]).toBe(keys[2]);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it('restores only the active EDA board on reopen', async () => {
    const store = storage();
    const tab = storage();
    const first = page(store, true, tab);
    first.large('stable', 'pcb-a', 'board-a');
    first.savePanelSessionPointer({ selectedRail: '3V3' });
    expect(first.loadPanelSessionPointer().boardToken).toBe('board-a');
    expect(page(store).loadPanelSessionPointer()).toBeNull();
    expect(store.values.size).toBe(0);

    const next = page(store, true, tab);
    next.eda.dmt_Pcb = { getCurrentPcbInfo: async () => ({ uuid: 'pcb-b' }) };
    next.reply = () => ({ ok: true, found: true, document_uuid: 'pcb-a', inspect: { board_token: 'board-a' } });
    expect(await next.restoreCachedSession()).toBe(false);
    const params = new URL(next.requests[0].url).searchParams;
    expect(params.get('document_uuid')).toBe('pcb-b');
    expect(params.has('board_token')).toBe(false);
    expect(next.s.boardToken).toBeFalsy();

    next.reply = () => ({ ok: true, found: true, document_uuid: 'pcb-b', inspect: { board_token: 'board-b' } });
    expect(await next.restoreCachedSession()).toBe(true);
    expect(next.s.boardToken).toBe('board-b');
    expect(next.s.loadedDocumentUuid).toBe('pcb-b');
  });

  it('prevents preview mode from loading another panel latest board', async () => {
    const preview = page(storage(), false);
    expect(await preview.restoreCachedSession()).toBe(false);
    expect(preview.requests).toHaveLength(0);

    const tab = storage();
    const original = page(storage(), false, tab);
    original.s.boardToken = 'sample';
    original.savePanelSessionPointer();
    const reopened = page(storage(), false, tab);
    reopened.reply = () => ({ ok: true, found: true, inspect: { board_token: 'other' } });
    expect(await reopened.restoreCachedSession()).toBe(false);
    expect(reopened.s.boardToken).toBeFalsy();
    expect(new URL(reopened.requests[0].url).searchParams.get('board_token')).toBe('sample');
    reopened.reply = () => ({ ok: true, found: true, inspect: { board_token: 'sample' } });
    expect(await reopened.restoreCachedSession()).toBe(true);
    expect(reopened.s.boardToken).toBe('sample');
  });

  it('keeps both request keys across reopen and displays each cache tier', async () => {
    const store = storage();
    const first = page(store);
    await first.inspect('archive-one', null);
    expect(first.dialog.shows).toBe(1);
    expect(first.banners.at(-1)).toMatch(/等待确认/);
    first.confirm();
    await first.running;
    expect(first.requests).toHaveLength(2);
    expect(first.banners.at(-1)).not.toMatch(/命中/);
    expect(first.s.perfModeEnabled).toBe(false);

    const second = page(store);
    await second.inspect('archive-two', 'disk');
    await second.running;
    expect(second.dialog.shows).toBe(0);
    expect(second.requests).toHaveLength(2);
    for (const p of [first, second]) {
      const req = p.requests[1].payload;
      expect(req.progressive).toBe(true);
      expect(req.skip_return_path).toBe(false);
      expect(req.performance_mode).toBe(true);
      expect(req.resource_budget_ratio).toBe(0.75);
      expect(req.force_refresh).toBe(false);
      expect(p.s.activePerfModeTasks).toBe(0);
      expect(p.s.analysisCache.size).toBe(1);
      expect(p.s.analysis.summary.board_audits_deferred).toBe(false);
    }
    const comparable = p => p.requests.slice(1).map(({ payload: { board_token: _bt, ...args } }) => args);
    expect(comparable(first)).toEqual(comparable(second));
    expect([...first.s.analysisCache.keys()]).toEqual([...second.s.analysisCache.keys()]);
    expect(second.banners.every(msg => !msg.includes('等待确认'))).toBe(true);
    expect(second.banners.some(msg => msg.includes('沿用性能模式'))).toBe(true);
    expect(second.banners.at(-1)).toMatch(/命中磁盘缓存/);
    expect(second.s.lastCacheOrigin).toBe('server_disk');

    await second.handleAnalyze();
    expect(second.requests).toHaveLength(2);
    expect(second.s.lastCacheOrigin).toBe('client');
    await second.handleAnalyze({ forceRefresh: true });
    expect(second.requests).toHaveLength(3);
    const forced = second.requests.at(-1).payload;
    expect(Boolean(forced.force_refresh && forced.performance_mode)).toBe(true);
    expect(JSON.stringify([...store.values])).not.toMatch(/archive-|private\.epro2|3V3|pcb-a/);
  });

  it('prevents partial hits from looking like complete cached results', async () => {
    const store = storage();
    store.setItem('eprjphys_perf_mode_enabled', '1');
    for (const mode of ['error', null, 'disk']) {
      const p = page(store);
      await p.inspect('token', mode === 'error' ? null : mode, { failAfterDelta: mode === 'error' });
      await p.running;
      expect(p.dialog.shows).toBe(0);
      if (mode === 'error') {
        expect(p.banners.at(-1)).toMatch(/检查中断|已保留已完成的结果/);
        expect(p.s.analysisCache.size).toBe(0);
        expect(p.s.analysis.summary.board_audits_deferred).toBe(true);
      } else if (!mode) {
        expect(p.s.lastCacheOrigin).toBe('computed');
        expect(p.banners.at(-1)).not.toMatch(/命中/);
      } else {
        expect(p.s.lastCacheOrigin).toBe('server_disk');
        expect(p.banners.at(-1)).toMatch(/命中磁盘缓存/);
      }
    }
    expect(store.values.size).toBe(1);
  });

  it('preserves cache hits and diagnostics alongside workspace warnings', async () => {
    const p = page(storage());
    await p.inspect('token', 'disk');
    p.s.workspaceError = '版本库暂不可用。';
    p.s.workspaceErrorDetail = '测试诊断详情';
    p.confirm();
    await p.running;
    expect(p.element('banner').className).toMatch(/warn/);
    expect(p.banners.at(-1)).toMatch(/命中磁盘缓存/);
    expect(p.banners.at(-1)).toMatch(/版本库暂不可用。/);
    expect(p.banners.at(-1)).toMatch(/测试诊断详情/);
    expect(p.s.lastCacheOrigin).toBe('server_disk');
  });

  it('scopes, reverses, and restricts explicit performance confirmation to large boards', async () => {
    const store = storage();
    const p = page(store);
    p.large('geometry-a', 'document');
    const decision = p.guard.confirmBeforeSolve();
    p.confirm();
    expect((await decision).performanceMode).toBe(true);

    const reopened = page(store);
    reopened.large('geometry-b', 'document');
    const next = reopened.guard.confirmBeforeSolve({ triggerSource: 'auto' });
    expect(reopened.dialog.open).toBe(true);
    reopened.defer();
    expect((await next).allowed).toBe(false);

    reopened.large('geometry-a', 'document');
    expect((await reopened.guard.confirmBeforeSolve()).performanceMode).toBe(true);
    expect(reopened.s.deferredSolve).toBeNull();
    reopened.s.boardSummary = { counts: { copper_layers: 2 } };
    expect((await reopened.guard.confirmBeforeSolve()).performanceMode).toBe(false);

    reopened.large('geometry-a', 'document');
    reopened.guard.syncStatusPill();
    reopened.element('perfModeStatusPill').click();
    const afterReset = page(store);
    afterReset.large('geometry-a', 'document');
    const again = afterReset.guard.confirmBeforeSolve();
    expect(afterReset.dialog.open).toBe(true);
    afterReset.defer();
    expect((await again).allowed).toBe(false);
  });

  it('never leaks archive tokens or unrelated open tabs into document fallback storage', async () => {
    const store = storage();
    const p = page(store);
    p.large('token-a', 'doc-a', 'token-a');
    const first = p.guard.confirmBeforeSolve();
    p.confirm();
    await first;
    expect(JSON.stringify([...store.values])).not.toMatch(/token-a/);

    const reopened = page(store);
    reopened.large('token-b', 'doc-a', 'token-b');
    expect((await reopened.guard.confirmBeforeSolve()).performanceMode).toBe(true);
    expect(reopened.dialog.shows).toBe(0);
    reopened.s.loadedDocumentUuid = null;
    reopened.s.loadedBoardIdentity = null;
    reopened.s.documentUuid = 'doc-a';
    const unknown = reopened.guard.confirmBeforeSolve();
    expect(reopened.dialog.open).toBe(true);
    reopened.confirm();
    await unknown;
    expect(JSON.stringify([...store.values])).not.toMatch(/token-b/);
  });

  it('never treats defer or stale modal dismissal as consent', async () => {
    const store = storage();
    const p = page(store);
    p.large('a', 'doc-a');
    const pending = p.guard.confirmBeforeSolve();
    const duplicate = await p.guard.confirmBeforeSolve({ triggerSource: 'auto' });
    expect(duplicate.coalesced).toBe(true);
    p.dialog.dispatchEvent(new Event('cancel'));
    expect((await pending).allowed).toBe(false);

    const old = p.guard.confirmBeforeSolve();
    p.large('b', 'doc-b');
    p.confirm();
    expect((await old).superseded).toBe(true);

    const newer = p.guard.confirmBeforeSolve();
    p.large('c', 'doc-c');
    const current = p.guard.confirmBeforeSolve({ triggerSource: 'auto' });
    expect((await newer).superseded).toBe(true);
    expect(p.dialog.open).toBe(true);
    p.defer();
    expect((await current).allowed).toBe(false);
    expect(store.values.size).toBe(0);
  });

  it('falls back to session memory on storage errors without mutating global flag', async () => {
    const denied = () => { throw new Error('storage disabled'); };
    for (const store of [
      { getItem: denied, setItem: denied },
      { getItem: () => 'invalid-json', setItem: denied },
      { getItem: () => '{}', setItem: denied },
    ]) {
      const p = page(store);
      p.large('alpha');
      const choice = p.guard.confirmBeforeSolve();
      p.confirm();
      expect((await choice).allowed).toBe(true);
      expect((await p.guard.confirmBeforeSolve()).performanceMode).toBe(true);
      expect(p.s.perfModeEnabled).toBe(false);
      expect(p.dialog.shows).toBe(1);

      const fresh = page(store);
      fresh.large('alpha');
      const pending = fresh.guard.confirmBeforeSolve();
      expect(fresh.dialog.shows).toBe(1);
      fresh.defer();
      await pending;
    }
  });
});

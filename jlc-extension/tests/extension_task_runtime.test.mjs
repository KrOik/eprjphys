import { createHash, webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const read = rel => readFileSync(resolve(EXT_DIR, rel), 'utf8');
const js = name => read(`iframe/src/js/${name}.js`);

describe('extension task runtime, OTA probation/rollback, and bridge diagnostics', () => {
  it('enforces template binding order, OTA probation/confirm/rollback, vault clearing, and request cancellation', async () => {
    const template = read('iframe/src/index.tpl.html');
    const bindings = template.replaceAll('\r', '').split('\n').filter(line =>
      ['@@task-module', '@@hot-update', '@@include js/task_runtime.js'].includes(line));
    expect(bindings).toEqual(['@@task-module', '@@hot-update', '@@include js/task_runtime.js']);

    const nodes = {};
    const eda = {
      sys_ClientUrl: {},
      sch_ManufactureData: { getNetlistFile: async () => ({ tag: 'fallback' }) },
    };
    const ctx = vm.createContext({
      eda,
      crypto: webcrypto,
      URL,
      AbortController,
      DOMException: globalThis.DOMException,
      TextEncoder,
      console,
      setTimeout,
      clearTimeout,
      window: {},
      atob,
      btoa,
      document: {
        addEventListener() {},
        getElementById(id) { return (nodes[id] ||= { style: {} }); },
      },
    });
    const bundle = read('task_module.js');
    vm.runInContext([
      js('bridge_protocol'),
      js('core_state'),
      js('vault_security'),
      js('bridge_client'),
      js('physics_pinout'),
      js('feature_flags'),
      js('physics_widen'),
      js('canvas_write'),
      bundle,
      read('hot_update.js'),
      js('task_runtime'),
      js('engine_version'),
      js('build_trust'),
      'state.connected = true; globalThis.testState = state;',
    ].join('\n'), ctx);

    let requests = 0;
    let currentBundle;
    function publish(suffix) {
      currentBundle = `${bundle}\n${suffix}`;
      const sha256 = createHash('sha256').update(currentBundle).digest('hex');
      const manifest = { abi: 1, bytes: Buffer.byteLength(currentBundle), sha256 };
      eda.sys_ClientUrl.request = async (url, method, _payload, options) => {
        expect(options.redirect).toBe('error');
        expect(method).toBe('GET');
        requests += 1;
        if (url.endsWith('/ota/manifest')) return { data: manifest };
        expect(url.endsWith(`/ota/bundles/${sha256}.js`)).toBe(true);
        return { data: currentBundle };
      };
      return sha256;
    }

    const status = () => vm.runInContext('otaController.getStatus()', ctx);
    const state = ctx.testState;
    state.engineVersion = '0.3.9';
    ctx.renderBuildTrustUi();
    expect(nodes.cfgBuildTrustDetail.textContent).toMatch(/当前引擎版本较低/);
    expect(nodes.cfgBuildVersionText.textContent).toMatch(/0\.3\.9/);
    expect(nodes.cfgBuildChannelBadge.className).toBe('pill warn');

    state.engineVersion = '0.4.1-dev';
    ctx.renderBuildTrustUi();
    expect(nodes.cfgBuildTrustDetail.textContent).toMatch(/当前引擎运行正常/);

    const rev = publish(`
      eprjphysTaskModule.handlers['/bridge/eprjphys/read-project-pinout'] = async () =>
        eda.pinout ? {ok:true, eda_netlist:{tag:'updated'}} : {ok:false};
      eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches'] = async () => {
        eda.writes++;
        return eda.res || {ok:false, committed:false, rolledBack:false, error:'ROLLBACK_FAILED'};
      };
    `);
    await ctx.syncTaskOta({ ota_enabled: true });
    expect(status().revision).toBe(rev);
    expect(status().activeState).toBe('probation');
    expect((await ctx.readLiveProjectPins()).tag).toBe('fallback');
    expect(status().confirmedTasks).toBe(0);

    const task = ctx.eprjphysTaskModule;
    await task.handlers['/bridge/eprjphys/ping']();
    eda.writes = 0;
    Object.assign(eda, { pcb_Drc: {}, pcb_Document: {}, pcb_PrimitiveVia: {}, pcb_PrimitivePour: {} });
    Object.assign(ctx, {
      canLocateBoardInEda: () => true,
      readEdaProjectContext: async () => ({ documentUuid: 'pcb' }),
      sameCanvas: (a, b) => a.documentUuid === b.documentUuid,
      verifyCanvasBeforeWrite: async () => { eda.checked = true; },
      markCanvasDirty: () => { state.boardDirty = true; },
      showErrorBanner: err => { eda.failure = err.message; },
      getSelectedCandidatePatches: () => [{ kind: 'add_current_via' }],
      getActiveBoundaryOverrides: () => ({}),
      buildNativeApplyPatchPayload: p => p,
      setControlsLocked() {},
      renderRightPane() {},
      scheduleHeatmapRender() {},
      showBanner() {},
    });
    state.boardToken = 'board';
    state.loadedBoardIdentity = { documentUuid: 'pcb' };
    ctx.document.querySelectorAll = () => [];
    await ctx.handleApplySelectedPatches();
    expect(eda.checked).toBe(true);
    expect(state.lastDrcReport.message).toMatch(/ROLLBACK_FAILED/);
    expect(state.lastDrcReport.message).not.toMatch(/已撤销|已完整恢复/);
    expect(eda.writes).toBe(1);
    expect(status().activeState).toBe('probation');

    const good = { ok: true, committed: true, appliedCount: 1, newErrors: 0 };
    expect(ctx.eprjphysHotUpdate.isConfirmedPatchResult(good)).toBe(true);
    for (const invalid of [
      { appliedCount: 0, drcIncomplete: true, newErrors: 2 },
      { appliedCount: 0 },
      { drcIncomplete: true },
      { newErrors: 1 },
      { rolledBack: true },
      { results: [] },
    ]) {
      state.boardDirty = false;
      eda.res = { ...good, ...invalid };
      await ctx.handleApplySelectedPatches();
      expect(state.lastDrcReport.passed).toBe(false);
      expect(state.boardDirty).toBe(true);
      expect(status().activeState).toBe('probation');
    }

    state.boardDirty = false;
    eda.res = { ...good, eprjphysPatchJson: JSON.stringify({ ...good, appliedCount: 2 }) };
    await ctx.handleApplySelectedPatches();
    expect(eda.failure).toMatch(/改板状态不一致/);
    expect(status().activeState).toBe('probation');
    expect(eda.writes).toBe(8);

    task.setExecutionGuard(async () => true);
    expect(() => vm.runInContext('otaController.rollback()', ctx)).toThrow(/busy/);
    expect(ctx.resetTaskOta()).toBe(false);
    task.setExecutionGuard(null);

    eda.pinout = true;
    expect((await ctx.readLiveProjectPins()).tag).toBe('updated');
    expect(status().activeState).toBe('confirmed');
    expect(status().confirmedTasks).toBe(1);
    expect(nodes.cfgTaskOtaStatus.textContent).toMatch(/业务已验证/);

    task.setOwnershipGuard(() => true);
    expect(() => vm.runInContext('otaController.rollback()', ctx)).toThrow(/busy/);
    task.setOwnershipGuard(null);

    nodes.cfgTaskRollback.onclick();
    expect(status().state).toBe('rolled-back');
    expect((await ctx.readLiveProjectPins()).tag).toBe('fallback');
    expect((await vm.runInContext('otaController.check()', ctx)).reason).toBe('REVISION_REJECTED');

    await ctx.syncTaskOta({ ota_enabled: false });
    await ctx.syncTaskOta({ ota_enabled: true });
    expect(status().rejected[0]).toBe(rev);
    expect(status().revision).toBeNull();
    expect((await ctx.readLiveProjectPins()).tag).toBe('fallback');

    const badRev = publish('delete eprjphysTaskModule.handlers["/bridge/eprjphys/silkscreen/place"];');
    await ctx.syncTaskOta({ ota_enabled: true, ota_revision: badRev });
    expect(status().lastError).toMatch(/SUPERSET_VIOLATION/);
    expect(status().activeState).toBe('bundled');

    const before = requests;
    const vault = vm.runInContext('VaultSecurity', ctx);
    const payload = { filename: 'board', base64: btoa('private PCB') };
    await vault.sealUpload(payload);
    expect((await vault.openUpload()).base64).toBe(payload.base64);

    state.boardToken = 'private';
    state.vcs.activeLockToken = 'private-lock';
    state.intentData = { private: true };
    state.analysisCache.set('old', 'secret');
    const readVer = state.boardReadVersion;
    const reqGen = state.requestGen;
    eda.sys_ClientUrl.request = () => new Promise(() => {});
    const stale = ctx.sendBridgeRequest('/health', 'GET', null, { timeoutMs: 5000 });
    const sealing = vault.sealUpload(payload);
    ctx.openSettingsConfirmModal = async () => ({ accepted: true });
    await ctx.confirmAndApplyBridgeUrl('https://remote.example.org:49620');
    await expect(stale).rejects.toMatchObject({ cancelled: true });
    expect(await sealing).toBe(false);
    expect(await vault.openUpload()).toBeNull();
    expect(state.boardToken).toBeNull();
    expect(state.vcs.activeLockToken).toBe('');
    expect(state.intentData).toBeNull();
    expect(state.lastUpload).toBeNull();
    expect(state.analysisCache.size).toBe(0);
    expect(state.requireManualBoardRead).toBe(true);
    expect(state.connected).toBe(false);
    expect(state.requestGen).toBeGreaterThan(reqGen);
    expect(state.boardReadVersion).toBeGreaterThan(readVer);

    await ctx.syncTaskOta({ ota_enabled: true });
    expect(requests).toBe(before);
    expect(vm.runInContext('otaController', ctx)).toBeNull();
    await ctx.confirmAndApplyBridgeUrl('http://127.0.0.1:49620');
    expect(await vault.openUpload()).toBeNull();

    expect(ctx.normalizeError(new Error('Board is locked')).message).toBe('Board is locked');
    expect(ctx.normalizeError({ message: 'Board is locked', hints: [] }).message).toBe('Board is locked');
    expect(ctx.normalizeError({ user_message: 'Board is locked', error_type: 'ValueError' }).message).toBe('Board is locked');
    expect(ctx.normalizeError({ cancelled: true }).code).toBe('CANCELLED');
    expect(ctx.normalizeError({ name: 'AbortError', message: 'aborted' }).code).toBe('CANCELLED');
    expect(ctx.normalizeError({ cancelled: true, message: '超时或已取消' }).code).toBe('CANCELLED');
    expect(ctx.normalizeError({ message: 'Board is locked', technical_detail: 'E_LOCK' }).detail).toMatch(/E_LOCK/);

    ctx.refreshDocumentUuid = async () => null;
    const seen = [];
    ctx.window.fetch = (url, opts) => {
      seen.push([url, opts]);
      if (url.endsWith('/jobs/cancel')) return Promise.resolve({ ok: true, status: 200, data: { ok: true } });
      return new Promise(() => {});
    };
    await expect(ctx.sendBridgeRequest('/api/v1/integrity', 'POST', {}, { timeoutMs: 20 }))
      .rejects.toSatisfy(e => ctx.normalizeError(e).code === 'TIMEOUT');
    expect(seen).toHaveLength(2);
    const id = seen[0][1].headers['X-Request-Id'];
    expect(id).toMatch(/^solve-/);
    expect(seen[1][0].endsWith('/api/v1/jobs/cancel')).toBe(true);
    expect(JSON.parse(seen[1][1].body).request_id).toBe(id);
    expect(seen[1][1].signal.aborted).toBe(false);

    for (const host of [true, false]) {
      ctx.eda = host ? eda : null;
      eda.sys_ClientUrl.request = () => new Promise(() => {});
      ctx.window.fetch = () => new Promise(() => {});
      const controller = new AbortController();
      const waiting = ctx.sendBridgeRequest('/health', 'GET', null, { signal: controller.signal });
      controller.abort('stop requested');
      await expect(waiting).rejects.toSatisfy(
        e => ctx.normalizeError(e).code === 'CANCELLED' && ctx.normalizeError(e).detail.includes('stop requested'),
      );
      await expect(ctx.sendBridgeRequest('/health', 'GET', null, { timeoutMs: 10 }))
        .rejects.toSatisfy(e => ctx.normalizeError(e).code === 'TIMEOUT');
    }
  });
});

import { readFileSync } from 'node:fs';
import { describe, expect, test, vi } from 'vitest';

const readSrc = (rel) => readFileSync(new URL('../iframe/src/' + rel, import.meta.url), 'utf8');

function loadModule(rel, exportName) {
  const code = readSrc('js/' + rel);
  const fn = new Function('window', 'document', 'module', 'process', code + '\nreturn ' + exportName + ';');
  return fn(window, document, undefined, undefined);
}

function makeEdsMock() {
  return {
    VerdictBadge: (lvl, opts = {}) =>
      '<span class="eds-verdict-badge is-' + lvl + '">' + (opts.label || lvl) + '</span>',
    EmptyState: ({ title }) => '<div class="eds-empty">' + title + '</div>',
    ErrorState: (err) => '<div class="eds-error">' + (err.message || err.title) + '</div>',
  };
}

describe('WsSignoff3d standalone waivers & cached mesh reuse', () => {
  test('formats multi-component refdes without space and renders waived badge, filter pill, and collapsible group', () => {
    const mod = loadModule('ws_signoff_3d.js', 'WsSignoff3d');
    const selected = [];
    const ui = {
      collision3dBusy: false,
      collision3dError: null,
      collision3dStrict: false,
      collision3dFilter: 'all',
      collision3dCollapsed: false,
      collision3dResult: {
        ok: true,
        passed: true,
        verdict_status: 'waived',
        coverage_ratio: 1.0,
        total_components: 4,
        covered_components: 4,
        solids_count: 5,
        face_count: 100,
        findings: [
          {
            code: 'TOUCH',
            severity: 'warning',
            refs: ['J2', 'C12'],
            location_mm: [18.4, 24.0, 1.6],
            message: 'J2 touches C12',
          },
        ],
        waived_findings: [
          {
            code: 'INTERSECTION',
            severity: 'error',
            refs: ['U1', 'C4'],
            location_mm: [42.5, 18.2, 1.6],
            message: 'U1 overlaps C4',
            waived_by: {
              rule_id: 'COLLISION3D_INTERSECTION',
              scope: 'U1,C4',
              reason: 'Mechanical housing clearance verified',
              approved_by: 'human:engineer',
              expires_on: '2027-01-30',
            },
          },
        ],
      },
    };
    const deps = {
      state: { boardToken: 'tok1', vcs: {} },
      ui,
      AppStore: { selection: null, select: (s) => selected.push(s) },
      EDS: makeEdsMock(),
      Router: { updateToolbar: vi.fn(), refreshActive: vi.fn() },
      escapeHtml: (s) => String(s ?? ''),
      edsNum: (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
      canCrossProbeFinding: () => true,
    };

    const stats = mod.summarizeCollision3D(ui.collision3dResult, deps);
    expect(stats.normalized[0].refdes).toBe('J2,C12');
    expect(stats.waivedNormalized).toHaveLength(1);
    expect(stats.waivedNormalized[0].refdes).toBe('U1,C4');
    expect(stats.waivedNormalized[0]._waived).toBe(true);
    expect(stats.waivedNormalized[0].blocks_signoff).toBe(false);

    const host = document.createElement('div');
    host.innerHTML = mod.renderCollision3DSection(deps);
    mod.bindCollision3DEvents(host, deps);

    expect(host.innerHTML).toContain('已豁免通过');
    expect(host.querySelector('[data-c3d-filter="waived"]')?.textContent).toContain('已豁免（1）');
    expect(host.querySelector('details[data-c3d-group="waived"]')).not.toBeNull();
    expect(host.innerHTML).toContain('到期 2027-01-30');

    const waivedRow = host.querySelector('details[data-c3d-group="waived"] .so-finding-row.is-waived');
    expect(waivedRow).not.toBeNull();
    waivedRow.click();
    expect(selected).toHaveLength(1);
    expect(selected[0].kind).toBe('check_finding');
    expect(selected[0].item._waived).toBe(true);
    expect(selected[0].item.waived_by.approved_by).toBe('human:engineer');
  });

  test('reuses cached EDA 3D mesh on manifest-triggered refresh when board geometry is unchanged', async () => {
    const mod = loadModule('ws_signoff_3d.js', 'WsSignoff3d');
    const collectMesh = vi.fn(async () => ({
      ok: true,
      obj_text: 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n',
      eda_components: [{ refdes: 'U1' }],
    }));
    const bridgeReq = vi.fn(async () => ({
      ok: true,
      passed: true,
      verdict_status: 'waived',
      face_count: 1,
      solids_count: 1,
      covered_components: 1,
      total_components: 1,
      coverage_ratio: 1,
      findings: [],
      waived_findings: [],
    }));
    const deps = {
      state: { boardToken: 'tok1', canvasRevision: 1, boardDirty: false, vcs: { repoRoot: '/repo' } },
      ui: { collision3dBusy: false, collision3dStrict: false, collision3dFilter: 'all' },
      AppStore: { selection: null, select: vi.fn() },
      EDS: makeEdsMock(),
      Router: { updateToolbar: vi.fn(), refreshActive: vi.fn() },
      bridgeRequest: bridgeReq,
      hasEda: () => true,
      collectHost3DMeshForCollision: collectMesh,
      showBanner: vi.fn(),
      showErrorBanner: vi.fn(),
      escapeHtml: (s) => String(s ?? ''),
      edsNum: (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
    };

    await mod.runCollision3DCheck(deps, { force: true });
    expect(collectMesh).toHaveBeenCalledTimes(1);
    expect(bridgeReq).toHaveBeenCalledTimes(1);
    expect(bridgeReq.mock.calls[0][2].repo_root).toBe('/repo');

    await mod.runCollision3DCheck(deps, { force: true, reuseMesh: true });
    expect(collectMesh).toHaveBeenCalledTimes(1);
    expect(bridgeReq).toHaveBeenCalledTimes(2);
  });
});

describe('WsSignoffDfm standalone waivers & refreshActiveGate', () => {
  test('renders waived chip, filter pills, collapsible waived group, and refreshes active gate', async () => {
    const mod = loadModule('ws_signoff_dfm.js', 'WsSignoffDfm');
    const selected = [];
    let callCount = 0;
    const runMock = vi.fn(async () => {
      callCount += 1;
      if (callCount === 1) {
        return {
          ok: true,
          passed: false,
          verdict: 'fail',
          summary: { errors: 1, warnings: 0, waived: 0 },
          findings: [
            { code: 'MASK_MERGE', severity: 'error', refdes: ['U1', 'C4'], nets: ['VCC', 'GND'], message: 'Mask merge' },
          ],
          waived_findings: [],
        };
      }
      return {
        ok: true,
        passed: true,
        verdict: 'waived',
        summary: { errors: 0, warnings: 0, waived: 1 },
        findings: [],
        waived_findings: [
          {
            code: 'MASK_MERGE',
            severity: 'error',
            refdes: ['U1', 'C4'],
            nets: ['VCC', 'GND'],
            message: 'Mask merge',
            waived_by: {
              rule_id: 'PADCHECK_MASK_MERGE',
              scope: 'U1,C4',
              reason: 'Shared mask window OK',
              approved_by: 'human:engineer',
              expires_on: '2027-01-30',
            },
          },
        ],
      };
    });

    const ui = { gateResultsCollapsed: false, gateSelectedId: null, gateFilter: 'all' };
    const deps = {
      state: { boardToken: 'tok1', vcs: { repoRoot: '/repo' } },
      ui,
      AppStore: { selection: null, select: (s) => selected.push(s), getRuleSpec: () => null },
      EDS: makeEdsMock(),
      ProgressiveRunner: { run: runMock, paint: vi.fn() },
      escapeHtml: (s) => String(s ?? ''),
      edsNum: (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
      formatLayerDisplay: String,
    };

    const panel = document.createElement('div');
    panel.innerHTML = mod.renderGeometryGates(deps);
    document.body.appendChild(panel);
    mod.bindGeometryGates(panel, deps);

    await mod.runGeometryGate('padcheck', deps);
    expect(mod.hasActiveGate(deps)).toBe(true);
    expect(runMock.mock.calls[0][0].payload.repo_root).toBe('/repo');

    // Canonical rule_id for padcheck has PADCHECK_ prefix
    const activeRow = panel.querySelector('.so-gate-row[data-gate-row="0"]');
    expect(activeRow).not.toBeNull();
    activeRow.click();
    expect(selected[0].item.rule_id).toBe('PADCHECK_MASK_MERGE');
    expect(selected[0].item.refdes).toBe('U1,C4');

    // Simulate manifest refresh
    expect(mod.refreshActiveGate(deps)).toBe(true);
    await new Promise((r) => setTimeout(r, 10));

    expect(panel.innerHTML).toContain('已豁免通过');
    expect(panel.querySelector('.so-verdict-chip.is-waived')?.textContent).toContain('已豁免 1');
    expect(panel.querySelector('[data-gate-filter="waived"]')?.textContent).toContain('已豁免（1）');
    const waivedRow = panel.querySelector('details[data-gate-group="waived"] .so-gate-row.is-waived');
    expect(waivedRow).not.toBeNull();
    waivedRow.click();
    const lastSel = selected[selected.length - 1];
    expect(lastSel.item._waived).toBe(true);
    expect(lastSel.item.waived_by.approved_by).toBe('human:engineer');
    panel.remove();
  });
});

describe('ManifestRulesEditor 3D toggles & DFM/3D waiver rule IDs', () => {
  test('includes enable_3d_collision, strict_3d_models, D001-D014, and COLLISION3D_* / NO_3D_MODEL', () => {
    const src = readSrc('js/manifest_rules_editor.js');
    expect(src).toContain("key: 'enable_3d_collision'");
    expect(src).toContain("key: 'strict_3d_models'");
    for (let i = 1; i <= 14; i += 1) {
      const code = 'D' + String(i).padStart(3, '0');
      expect(src).toContain("'" + code + "'");
    }
    for (const rid of [
      'COLLISION3D_INTERSECTION',
      'COLLISION3D_TOUCH',
      'COLLISION3D_HEIGHT',
      'COLLISION3D_OUT_OF_BOARD',
      'COLLISION3D_UNMAPPED',
      'COLLISION3D_NO_3D_MODEL',
      'NO_3D_MODEL',
    ]) {
      expect(src).toContain("'" + rid + "'");
    }
  });
});

describe('ws_signoff EpConfigBus manifest refresh', () => {
  test('refreshes active standalone DFM/padcheck and 3D checks on manifest change without CI report', () => {
    const src = readSrc('js/ws_signoff.js');
    let registeredCb = null;
    const refreshActiveGate = vi.fn(() => true);
    const runCollision3DCheck = vi.fn(() => Promise.resolve());
    const renderWorkspace = vi.fn();

    window.WsSignoffDfm = {
      refreshActiveGate,
      hasActiveGate: () => true,
      renderGeometryGates: () => '',
      bindGeometryGates: () => {},
      abortPending: () => {},
      invalidate: () => {},
    };
    window.WsSignoff3D = {
      runCollision3DCheck,
      renderCollision3DCard: () => '',
      bindCollision3DCard: () => {},
      resetForBoardChange: () => {},
      isCollision3DFinding: () => false,
    };

    const fn = new Function(
      'window',
      'document',
      'state',
      'Bus',
      'Router',
      'AppStore',
      'EpConfigBus',
      'EDS',
      'CHECK_TARGET_LABELS',
      'escapeHtml',
      'fmt',
      'edsNum',
      'formatLayerDisplay',
      'buildBridgeHeaders',
      'bridgeRequest',
      'ProgressiveRunner',
      'isEdaHost',
      'getEdaApi',
      'locateSignoffFindingInEda',
      'vcsRunCiPipeline',
      'openDesignRulesModal',
      'renderWorkspace',
      src,
    );

    const state = {
      boardToken: 'tok1',
      filename: 'board.epro2',
      vcs: { repoRoot: '/repo', ciBusy: false, ciReport: null },
    };
    const Bus = { on: vi.fn(), emit: vi.fn() };
    const Router = {
      register: vi.fn(),
      current: () => 'signoff',
      updateToolbar: vi.fn(),
      updateBadges: vi.fn(),
      refreshActive: vi.fn(),
      navigate: vi.fn(),
    };
    const AppStore = {
      selection: null,
      select: vi.fn(),
      getRuleSpec: () => null,
      createDepsResolver: (buildExtras) => {
        let active = null;
        return {
          resolveDeps(overrides) {
            if (overrides && typeof overrides === 'object') {
              active = Object.assign({ state, AppStore }, buildExtras ? buildExtras(overrides, state, AppStore) : {}, overrides);
              return active;
            }
            return active || Object.assign({ state, AppStore }, buildExtras ? buildExtras(null, state, AppStore) : {});
          },
          resetDeps() {
            active = null;
          },
        };
      },
    };
    const EpConfigBus = {
      registerHandler: vi.fn((_id, _domains, cb) => {
        registeredCb = cb;
      }),
    };

    fn(
      window,
      document,
      state,
      Bus,
      Router,
      AppStore,
      EpConfigBus,
      makeEdsMock(),
      { 'pr-fast': '快速签核' },
      (s) => String(s ?? ''),
      String,
      Number,
      String,
      () => ({}),
      vi.fn(),
      { run: vi.fn(), paint: vi.fn() },
      () => false,
      () => null,
      vi.fn(),
      vi.fn(),
      vi.fn(),
      renderWorkspace,
    );

    expect(typeof registeredCb).toBe('function');
    // Simulate a manifest change (e.g. waiver saved) when no CI report exists
    registeredCb({ domains: ['manifest'], source: 'waiver-modal' });
    expect(refreshActiveGate).toHaveBeenCalledTimes(1);
    expect(Router.updateToolbar).toHaveBeenCalled();

    delete window.WsSignoffDfm;
    delete window.WsSignoff3D;
  });
});

describe('Waiver lifecycle actions, edit mode, banner chips, and Rules filters', () => {
  test('ManifestRulesEditor stamps timestamps and supports updateWaiverAndSave & removeWaiverAndSave', async () => {
    const src = readSrc('js/manifest_rules_editor.js');
    const savedBodies = [];
    const fn = new Function(
      'window',
      'document',
      'state',
      'getStateSafe',
      'deepClone',
      'bridgeRequest',
      'EpConfigBus',
      'EscapeUtils',
      src + '\nreturn ManifestRulesEditor;',
    );
    const editorState = { connected: true, vcs: { repoRoot: '/repo', owner: 'human:alice' } };
    const editor = fn(
      window,
      document,
      editorState,
      (fallback = null) => editorState ?? fallback,
      (v) => (v == null ? v : JSON.parse(JSON.stringify(v))),
      vi.fn(async (path, _method, body) => {
        if (String(path).includes('/manifest/save')) {
          savedBodies.push(body);
          return { ok: true, manifest: body.manifest, yaml_text: body.yaml_text || '' };
        }
        return { ok: true, manifest: { waivers: [] } };
      }),
      { emitChange: vi.fn() },
      { escapeHtml: (s) => String(s ?? '') },
    );

    const addRes = await editor.addWaiverAndSave({
      rule_id: 'PHY_VIA_LOAD',
      scope: 'VCC_3V3',
      reason: 'Thermal derating verified',
      expires_on: '2020-01-01',
    });
    expect(addRes.waiver.created_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(addRes.waiver.updated_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    const origCreatedAt = addRes.waiver.created_at;

    // Extending an expired waiver uses max(today, expires_on) + 30d -> valid immediately
    const todayIso = new Date().toISOString().slice(0, 10);
    const extendedFromExpired = editor.computeExtendedExpiry('2020-01-01', 30);
    expect(extendedFromExpired > todayIso).toBe(true);

    // Extending a future waiver adds 30d to its current expires_on
    const futureBase = '2099-05-01';
    expect(editor.computeExtendedExpiry(futureBase, 30)).toBe('2099-05-31');

    const updRes = await editor.updateWaiverAndSave(addRes.waiver, {
      reason: 'Updated thermal review',
      expires_on: extendedFromExpired,
    });
    expect(updRes.waiver.reason).toBe('Updated thermal review');
    expect(updRes.waiver.expires_on).toBe(extendedFromExpired);
    expect(updRes.waiver.created_at).toBe(origCreatedAt);
    expect(updRes.waiver.updated_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(editor.getManifest().waivers).toHaveLength(1);

    const remRes = await editor.removeWaiverAndSave(updRes.waiver);
    expect(remRes.removed.rule_id).toBe('PHY_VIA_LOAD');
    expect(editor.getManifest().waivers).toHaveLength(0);
    expect(savedBodies.length).toBeGreaterThanOrEqual(3);
  });

  test('WaiverPopover.mountForm edit mode updates existing waiver in place', async () => {
    const src = readSrc('js/waiver_popover.js');
    const updateWaiverAndSave = vi.fn(async (_match, patch) => ({
      waiver: patch,
      changedDomains: ['manifest'],
    }));
    const addWaiverAndSave = vi.fn();
    const emitChange = vi.fn();
    const showBanner = vi.fn();
    const fn = new Function(
      'window',
      'document',
      'state',
      'ManifestRulesEditor',
      'EpConfigBus',
      'EscapeUtils',
      'escapeHtml',
      'showBanner',
      src + '\nreturn WaiverPopover;',
    );
    const pop = fn(
      window,
      document,
      { vcs: { owner: 'human:engineer' } },
      { updateWaiverAndSave, addWaiverAndSave, getManifest: () => ({ waivers: [] }) },
      { emitChange },
      { escapeHtml: (s) => String(s ?? '') },
      (s) => String(s ?? ''),
      showBanner,
    );

    const host = document.createElement('div');
    const orig = {
      rule_id: 'PHY_VIA_LOAD',
      scope: 'VCC_3V3',
      reason: 'Initial reason',
      approved_by: 'human:engineer',
      expires_on: '2027-01-30',
    };
    const onSaved = vi.fn();
    const unmount = pop.mountForm(host, orig, {
      mode: 'edit',
      match: orig,
      source: 'signoff_waiver_edit',
      onSaved,
    });

    expect(host.querySelector('#phyWaiverTitle')?.textContent).toBe('编辑签核豁免');
    expect(host.querySelector('#phyWaiverSave')?.textContent).toBe('保存修改');

    const reasonEl = /** @type {HTMLTextAreaElement} */ (host.querySelector('#phyWaiverReason'));
    reasonEl.value = 'Revised thermal signoff';
    const form = /** @type {HTMLFormElement} */ (host.querySelector('#phyWaiverForm'));
    form.dispatchEvent(new Event('submit', { cancelable: true }));
    await new Promise((r) => setTimeout(r, 10));

    expect(addWaiverAndSave).not.toHaveBeenCalled();
    expect(updateWaiverAndSave).toHaveBeenCalledTimes(1);
    expect(updateWaiverAndSave.mock.calls[0][0]).toBe(orig);
    expect(updateWaiverAndSave.mock.calls[0][1].reason).toBe('Revised thermal signoff');
    expect(emitChange).toHaveBeenCalledWith(['manifest'], { source: 'signoff_waiver_edit' });
    expect(onSaved).toHaveBeenCalledTimes(1);
    unmount();
  });

  test('Signoff Inspector and verdict banner support waived edit/extend/revoke and WAIVER_EXPIRED renew/delete/fallback', async () => {
    const src = readSrc('js/ws_signoff.js');
    const popSrc = readSrc('js/waiver_popover.js');
    let signoffWs = null;
    const updateWaiverAndSave = vi.fn(async (_m, patch) => ({ waiver: patch, changedDomains: ['manifest'] }));
    const removeWaiverAndSave = vi.fn(async (m) => ({ removed: m, changedDomains: ['manifest'] }));
    const emitChange = vi.fn();
    const showBanner = vi.fn();
    let manifestWaivers = [
      {
        rule_id: 'PHY_TEMP',
        scope: 'U9',
        reason: 'Fallback matched expired waiver',
        approved_by: 'human:engineer',
        expires_on: '2025-01-01',
      },
    ];
    const ManifestRulesEditor = {
      updateWaiverAndSave,
      removeWaiverAndSave,
      addWaiverAndSave: vi.fn(),
      getManifest: () => ({ waivers: manifestWaivers }),
      computeExtendedExpiry: (cur, days = 30) => {
        const todayIso = new Date().toISOString().slice(0, 10);
        const baseIso = (cur && /^\d{4}-\d{2}-\d{2}$/.test(cur) && cur > todayIso) ? cur : todayIso;
        return new Date(Date.parse(baseIso + 'T00:00:00Z') + days * 86400000).toISOString().slice(0, 10);
      },
    };
    const popFn = new Function(
      'window',
      'document',
      'state',
      'ManifestRulesEditor',
      'EpConfigBus',
      'EscapeUtils',
      'escapeHtml',
      'showBanner',
      popSrc + '\nreturn WaiverPopover;',
    );
    const WaiverPopover = popFn(
      window,
      document,
      { vcs: {} },
      ManifestRulesEditor,
      { emitChange },
      { escapeHtml: (s) => String(s ?? '') },
      (s) => String(s ?? ''),
      showBanner,
    );

    const state = {
      boardToken: 'tok1',
      filename: 'board.epro2',
      vcs: {
        repoRoot: '/repo',
        ciBusy: false,
        ciTarget: 'pr-fast',
        ciReport: {
          target: 'pr-fast',
          status: 'waived',
          signoff: { level: 'waived', waived_count: 1 },
          stages: [{ id: 'S3:physics', status: 'pass', executed: true }],
          findings: [],
          waived_findings: [
            {
              rule_id: 'PHY_VIA_LOAD',
              stage: 'S3:physics',
              severity: 'error',
              net: 'VCC_3V3',
              message: 'Via current exceeded',
              waived_by: {
                rule_id: 'PHY_VIA_LOAD',
                scope: 'VCC_3V3',
                reason: 'Thermal derating verified',
                approved_by: 'human:engineer',
                expires_on: '2099-05-01',
                created_at: '2026-12-01T10:00:00Z',
                updated_at: '2026-12-30T14:22:00Z',
              },
            },
          ],
        },
      },
    };
    const AppStore = {
      selection: null,
      select: vi.fn((s) => { AppStore.selection = s; }),
      getRuleSpec: () => null,
      createDepsResolver: (buildExtras) => {
        let active = null;
        const make = (overrides) => Object.assign({ state, AppStore, Router }, buildExtras ? buildExtras() : {}, overrides || {});
        return {
          resolveDeps: (deps) => {
            if (deps && typeof deps === 'object') { active = make(deps); return active; }
            return active || make();
          },
          resetDeps: () => { active = null; },
        };
      },
    };
    const Router = {
      register: vi.fn((id, def) => { if (id === 'signoff') signoffWs = def; }),
      current: () => 'signoff',
      updateToolbar: vi.fn(),
      updateBadges: vi.fn(),
      refreshActive: vi.fn(),
      navigate: vi.fn(),
    };
    const edsMock = Object.assign(makeEdsMock(), {
      InspectorSection: (title, body) => '<section data-ins-sec="' + title + '"><h3>' + title + '</h3>' + body + '</section>',
      TechDetails: () => '',
      MetricAtom: () => '',
      StageCard: () => '',
      formatOwnerShort: (v) => String(v || '').replace(/^human:/, ''),
    });

    const fn = new Function(
      'window', 'document', 'state', 'Bus', 'Router', 'AppStore', 'EpConfigBus', 'EDS',
      'CHECK_TARGET_LABELS', 'checkTargetLabel', 'selectedCheckStages', 'escapeHtml', 'fmt', 'edsNum', 'formatLayerDisplay',
      'buildBridgeHeaders', 'bridgeRequest', 'ProgressiveRunner', 'isEdaHost', 'getEdaApi',
      'locateSignoffFindingInEda', 'vcsRunCiPipeline', 'openDesignRulesModal', 'renderWorkspace',
      'ManifestRulesEditor', 'WaiverPopover', 'showBanner',
      src,
    );
    fn(
      window, document, state, { on: vi.fn(), emit: vi.fn() }, Router, AppStore,
      { registerHandler: vi.fn(), emitChange }, edsMock, { 'pr-fast': '快速签核' }, (t) => String(t || 'pr-fast'), () => [],
      (s) => String(s ?? ''), String, (v) => (Number.isFinite(Number(v)) ? Number(v) : null), String,
      () => ({}), vi.fn(), { run: vi.fn(), paint: vi.fn() }, () => false, () => null,
      vi.fn(), vi.fn(), vi.fn(), vi.fn(), ManifestRulesEditor, WaiverPopover, showBanner,
    );

    const ctx = { board: { displayName: 'board.epro2' }, revision: { sha: '' } };
    const panel = document.createElement('div');
    signoffWs.render(panel, ctx);

    // 1) Verdict banner chip click-to-inspect, +30d extend, and revoke
    const chip = panel.querySelector('.so-waiver-item[data-so-waiver-fid]');
    expect(chip).not.toBeNull();
    chip.click();
    expect(AppStore.select).toHaveBeenCalled();
    expect(AppStore.selection.item._waived).toBe(true);

    const chipExtend = panel.querySelector('[data-so-waiver-extend]');
    chipExtend.click();
    await new Promise((r) => setTimeout(r, 10));
    expect(updateWaiverAndSave).toHaveBeenCalledWith(
      expect.objectContaining({ rule_id: 'PHY_VIA_LOAD', scope: 'VCC_3V3' }),
      { expires_on: '2099-05-31' },
    );

    const chipRevoke = panel.querySelector('[data-so-waiver-revoke]');
    chipRevoke.click();
    await new Promise((r) => setTimeout(r, 10));
    expect(removeWaiverAndSave).toHaveBeenCalledWith(
      expect.objectContaining({ rule_id: 'PHY_VIA_LOAD', scope: 'VCC_3V3' }),
    );

    // 2) Inspector for waived finding: timestamps + Edit / Extend +30d / Revoke
    const insBody = document.createElement('div');
    insBody.innerHTML = signoffWs.renderInspector(AppStore.selection, ctx);
    expect(insBody.innerHTML).toContain('创建时间');
    expect(insBody.innerHTML).toContain('2026-12-01 10:00');
    expect(insBody.innerHTML).toContain('更新时间');
    expect(insBody.innerHTML).toContain('2026-12-30 14:22');
    expect(insBody.querySelector('#btnInsSoEditWaiver')).not.toBeNull();
    expect(insBody.querySelector('#btnInsSoExtendWaiver')).not.toBeNull();
    expect(insBody.querySelector('#btnInsSoRevokeWaiver')).not.toBeNull();
    expect(insBody.querySelector('#btnInsSoWaiveFinding')).toBeNull();

    signoffWs.bindInspector(insBody, AppStore.selection);
    insBody.querySelector('#btnInsSoEditWaiver').click();
    expect(insBody.querySelector('#soWaiverDrawer').hidden).toBe(false);
    expect(insBody.querySelector('#soWaiverDrawerTitle')?.textContent).toBe('编辑签核豁免');

    // 3) Inspector for WAIVER_EXPIRED with expired_waiver metadata
    const expiredFinding = {
      _fid: 'exp-1',
      _waived: false,
      rule_id: 'WAIVER_EXPIRED',
      stage: 'waivers',
      severity: 'error',
      message: "Waiver for rule 'PHY_TEMP' (scope 'U1', approved_by 'human:engineer') expired on 2025-12-15.",
      expired_waiver: {
        rule_id: 'PHY_TEMP',
        scope: 'U1',
        reason: 'Old temp waiver',
        approved_by: 'human:engineer',
        expires_on: '2025-12-15',
      },
    };
    const expSel = { ws: 'signoff', kind: 'finding', id: 'exp-1', item: expiredFinding };
    insBody.innerHTML = signoffWs.renderInspector(expSel, ctx);
    expect(insBody.querySelector('#btnInsSoWaiveFinding')).toBeNull();
    expect(insBody.querySelector('#btnInsSoRenewExpiredWaiver')?.disabled).toBe(false);
    expect(insBody.querySelector('#btnInsSoEditExpiredWaiver')?.disabled).toBe(false);
    expect(insBody.querySelector('#btnInsSoDeleteExpiredWaiver')?.disabled).toBe(false);

    updateWaiverAndSave.mockClear();
    removeWaiverAndSave.mockClear();
    signoffWs.bindInspector(insBody, expSel);
    insBody.querySelector('#btnInsSoRenewExpiredWaiver').click();
    await new Promise((r) => setTimeout(r, 10));
    expect(updateWaiverAndSave).toHaveBeenCalledTimes(1);
    expect(updateWaiverAndSave.mock.calls[0][0].rule_id).toBe('PHY_TEMP');
    insBody.querySelector('#btnInsSoDeleteExpiredWaiver').click();
    await new Promise((r) => setTimeout(r, 10));
    expect(removeWaiverAndSave).toHaveBeenCalledWith(expiredFinding.expired_waiver);

    // 4) Fallback when older backend omits expired_waiver: matches manifest waiver or disables buttons
    const fallbackMatchedFinding = {
      _fid: 'exp-2',
      _waived: false,
      rule_id: 'WAIVER_EXPIRED',
      stage: 'waivers',
      severity: 'error',
      message: "Waiver for rule 'PHY_TEMP' (scope 'U9', approved_by 'human:engineer') expired on 2025-01-01.",
    };
    insBody.innerHTML = signoffWs.renderInspector(
      { ws: 'signoff', kind: 'finding', id: 'exp-2', item: fallbackMatchedFinding },
      ctx,
    );
    expect(insBody.querySelector('#btnInsSoDeleteExpiredWaiver')?.disabled).toBe(false);

    manifestWaivers = [];
    insBody.innerHTML = signoffWs.renderInspector(
      { ws: 'signoff', kind: 'finding', id: 'exp-2', item: fallbackMatchedFinding },
      ctx,
    );
    const disabledDel = insBody.querySelector('#btnInsSoDeleteExpiredWaiver');
    expect(disabledDel?.disabled).toBe(true);
    expect(disabledDel?.getAttribute('title')).toContain('设计规则');
  });

  test('ManifestRulesViews.renderWaiversView renders status badges, filters, search, and +30d renew', () => {
    const src = readSrc('js/manifest_rules_views.js');
    const fn = new Function('window', 'document', 'EscapeUtils', 'state', 'getStateSafe', src + '\nreturn ManifestRulesViews;');
    const viewState = { vcs: { owner: 'human:engineer' } };
    const views = fn(
      window,
      document,
      { escapeHtml: (s) => String(s ?? '') },
      viewState,
      (fallback = null) => viewState ?? fallback,
    );

    const todayMs = Date.parse(new Date().toISOString().slice(0, 10) + 'T00:00:00Z');
    const isoOffset = (d) => new Date(todayMs + d * 86400000).toISOString().slice(0, 10);
    let manifestData = {
      waivers: [
        { rule_id: 'PHY_VIA_LOAD', scope: 'VCC_3V3', reason: 'ok', approved_by: 'eng', expires_on: isoOffset(45) },
        { rule_id: 'IMPEDANCE_DIFF', scope: 'USB_DP/DM', reason: 'soon', approved_by: 'eng', expires_on: isoOffset(5) },
        { rule_id: 'PHY_TEMP', scope: 'U1', reason: 'old', approved_by: 'eng', expires_on: isoOffset(-10) },
      ],
    };
    const setManifestDirty = vi.fn();
    const ctx = {
      ensureManifestStructure: (m) => m,
      getManifestData: () => manifestData,
      setManifestData: (m) => { manifestData = m; },
      setManifestDirty,
      getManifestDirty: () => false,
      getManifestMeta: () => ({}),
      COMMON_WAIVER_RULE_IDS: ['PHY_VIA_LOAD', 'PHY_TEMP'],
    };

    const pane = document.createElement('div');
    views.renderWaiversView(pane, ctx);

    expect(pane.querySelectorAll('[data-w-status-badge="active"]')).toHaveLength(1);
    expect(pane.querySelectorAll('[data-w-status-badge="expiring"]')).toHaveLength(1);
    expect(pane.querySelectorAll('[data-w-status-badge="expired"]')).toHaveLength(1);

    // Filter to expired
    pane.querySelector('[data-w-filter="expired"]').click();
    expect(pane.querySelectorAll('tbody tr[data-waiver-status]')).toHaveLength(1);
    expect(pane.querySelector('tbody tr[data-waiver-status="expired"]')).not.toBeNull();

    // Quick +30d renew on the expired row turns it active immediately
    pane.querySelector('[data-w-renew="2"]').click();
    expect(setManifestDirty).toHaveBeenCalledWith(true);
    expect(manifestData.waivers[2].expires_on).toBe(isoOffset(30));
    expect(manifestData.waivers[2].updated_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);

    // Reset filter to all and search by scope
    pane.querySelector('[data-w-filter="all"]').click();
    const searchInp = /** @type {HTMLInputElement} */ (pane.querySelector('#inpMfWaiverSearch'));
    searchInp.value = 'USB_DP';
    searchInp.dispatchEvent(new Event('input'));
    expect(pane.querySelectorAll('tbody tr[data-waiver-status]')).toHaveLength(1);
    expect(pane.querySelector('[data-w-status-badge="expiring"]')).not.toBeNull();
  });
});


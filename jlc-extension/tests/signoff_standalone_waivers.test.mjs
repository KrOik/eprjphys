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

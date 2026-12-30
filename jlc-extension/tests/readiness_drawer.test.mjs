import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import {
  state, Router, EpConfigBus, PhysicsReadiness, PhysicsPanel,
  mountBoardStudies, hydrateRailRoleDefaults, initPhysicsPanelCollapsers,
} from 'panel:readiness';
import wsPhysicsHtml from '../iframe/src/html/ws_physics.html?raw';
import physicsStandardHtml from '../iframe/src/html/physics_standard.html?raw';
import physicsThermalHtml from '../iframe/src/html/physics_thermal.html?raw';
import rulesModalHtml from '../iframe/src/html/rules_modal.html?raw';

const find = (sel) => document.querySelector(sel);

function mountPhysicsDom() {
  const assembled = wsPhysicsHtml
    .replace('@@include html/physics_thermal.html', physicsThermalHtml)
    .replace('@@include html/physics_standard.html', physicsStandardHtml);
  document.body.innerHTML =
    '<div id="edsApp" class="eds-app">' +
      '<div id="edsWsToolbar">' +
        '<span id="edsWsTitle">物理预检</span>' +
        '<span id="edsWsSubtitle"></span>' +
        '<span class="spacer"></span>' +
        '<div id="edsWsSecondary"></div>' +
        '<div id="edsWsPrimarySlot"></div>' +
      '</div>' +
      '<div id="wsPanelPhysics" class="active">' + assembled + '</div>' +
      '<aside class="eds-inspector">' +
        '<div id="edsInspectorTitle">检查器</div>' +
        '<div id="edsInspectorBody"></div>' +
      '</aside>' +
    '</div>';
}

function resetTestState() {
  PhysicsReadiness.abortReadinessCheck();
  Object.assign(state, {
    connected: true,
    boardToken: 'tok-board-1',
    geometryHash: 'geom-1',
    boardDirty: false,
    boardReadVersion: 1,
    boardSummary: { layers: [{ name: 'Top' }, { name: 'In1' }, { name: 'In2' }, { name: 'Bottom' }], stackup_preset: 'JLC04161H-7628' },
    rails: [{ net: '+3V3', nominal_voltage_v: 3.3, source_refs: ['U1'], sink_refs: ['U2'] }],
    railRolesByNet: {},
    devicePowers: [],
    intentData: { schema_version: 1, ambient_temp_c: 25, rails: [], devices: [], models: { capacitors: {} } },
    intentDirty: false,
    intentOpen: false,
    advOpen: false,
    readinessOpen: false,
    readinessData: null,
    readinessBoardToken: null,
    readinessLoading: false,
    readinessError: '',
    readinessErrorObj: null,
    _stackupPresetsCache: null,
    analysis: null,
    activeRightTab: 'overview',
    analysisCache: new Map(),
  });
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.dataset.phyCollapsersBound = '';
  mountPhysicsDom();
  resetTestState();
  vi.stubGlobal('showBanner', vi.fn());
  vi.stubGlobal('showErrorBanner', vi.fn());
  vi.stubGlobal('updateIntentToggleLabel', vi.fn());
  vi.stubGlobal('updateAdvButtonLabel', vi.fn());
  vi.stubGlobal('syncPhysicsParamStaleTag', vi.fn());
  vi.stubGlobal('renderIntentDrawer', vi.fn());
  vi.stubGlobal('syncRailProvenanceChips', vi.fn());
  vi.stubGlobal('renderConditionsChip', vi.fn());
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('switchRightTab', vi.fn());
  vi.stubGlobal('fitPcbCanvasView', vi.fn());
  vi.stubGlobal('syncInspectorCollapseState', vi.fn());
  vi.stubGlobal('getImpedanceChecks', vi.fn(() => ({ se: [], dp: [], raw: {} })));
  vi.stubGlobal('WorkspaceLayout', { syncEdition: vi.fn() });
  vi.stubGlobal('EpTelemetry', { trackPrimaryAction: vi.fn() });
  vi.spyOn(Router, 'current').mockReturnValue('physics');
  vi.spyOn(Router, 'renderInspector').mockImplementation(() => {});
  vi.spyOn(Router, 'updateBadges').mockImplementation(() => {});
  if (typeof globalThis.HTMLDialogElement !== 'undefined' && !globalThis.HTMLDialogElement.prototype.showModal) {
    globalThis.HTMLDialogElement.prototype.showModal = function showModal() { this.setAttribute('open', ''); };
    globalThis.HTMLDialogElement.prototype.close = function close() { this.removeAttribute('open'); };
  }
});

afterEach(() => {
  PhysicsReadiness.abortReadinessCheck();
  document.body.innerHTML = '';
});

test('background readiness check populates toolbar badges and aborts stale board responses', async () => {
  let resolveBoardA;
  let signalBoardA;
  vi.stubGlobal('bridgeRequest', vi.fn((url, method, body, opts) => {
    if (url === '/api/v1/board/readiness' && body.board_token === 'tok-A') {
      signalBoardA = opts.signal;
      return new Promise((resolve) => { resolveBoardA = resolve; });
    }
    if (url === '/api/v1/board/readiness' && body.board_token === 'tok-B') {
      return Promise.resolve({ ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] });
    }
    return Promise.resolve({ ok: true });
  }));

  state.boardToken = 'tok-A';
  const reqA = PhysicsReadiness.checkBoardReadiness({ triggerSource: 'board_sync' });
  expect(signalBoardA).toBeTruthy();
  expect(signalBoardA.aborted).toBe(false);

  // Switch board before tok-A responds
  state.boardToken = 'tok-B';
  await PhysicsReadiness.checkBoardReadiness({ triggerSource: 'board_sync' });
  expect(signalBoardA.aborted).toBe(true);
  expect(find('#readinessBadge').textContent).toBe('输入齐备');

  // Late resolution of tok-A must NOT overwrite tok-B
  resolveBoardA({ ok: true, ready: false, missing_count: 5, items: [{ subject: '+3V3', missing: 'max_current_a' }] });
  await reqA;
  expect(state.readinessBoardToken).toBe('tok-B');
  expect(find('#readinessBadge').textContent).toBe('输入齐备');

  // Now check a board with missing items
  vi.stubGlobal('bridgeRequest', vi.fn(async () => ({
    ok: true,
    ready: false,
    missing_count: 3,
    items: [
      { subject: '+3V3', missing: 'max_current_a', category: 'power' },
      { subject: 'C1', missing: 'rated_voltage_v', category: 'power' },
      { subject: 'PCB', missing: 'permittivity', category: 'stackup' },
    ],
    suggested_autofill: [],
  })));
  state.boardToken = 'tok-C';
  await PhysicsReadiness.checkBoardReadiness({ triggerSource: 'board_sync' });
  expect(find('#readinessBadge').textContent).toBe('待补 3 项');
});

test('heuristic_default indicator appears for unconfirmed rails and clears when confirmed', () => {
  const comps = [
    { refdes: 'U1', role: 'source', pad_count: 2 },
    { refdes: 'U2', role: 'sink', pad_count: 4, current_a: '' },
  ];
  hydrateRailRoleDefaults('+3V3', comps, { net: '+3V3', nominal_voltage_v: 3.3 });
  state.railRolesByNet['+3V3'] = comps;

  PhysicsReadiness.updateToggleUi();
  expect(PhysicsReadiness.hasHeuristicDefaults()).toBe(true);
  expect(find('#btnReadinessToggle').dataset.heuristicDefault).toBe('true');
  expect(find('#readinessHeuristicDot').hidden).toBe(false);
  expect(find('#readinessHeuristicBanner').hidden).toBe(false);

  // Confirming the rail clears the heuristic indicator
  state.intentData.rails = [{ net: '+3V3', confirmed: true }];
  PhysicsReadiness.updateToggleUi();
  expect(PhysicsReadiness.hasHeuristicDefaults()).toBe(false);
  expect(find('#btnReadinessToggle').dataset.heuristicDefault).toBeUndefined();
  expect(find('#readinessHeuristicDot').hidden).toBe(true);
  expect(find('#readinessHeuristicBanner').hidden).toBe(true);
});

test('opens #readinessDrawer in one click inside static #phyDrawerHost with mutually exclusive toggling', async () => {
  vi.stubGlobal('bridgeRequest', vi.fn(async (url) => {
    if (url === '/api/v1/stackup/presets') {
      return {
        presets: [
          { id: 'JLC02161H-7628', label: '2层 1.6mm', layer_count: 2 },
          { id: 'JLC04161H-7628', label: '4层 7628', layer_count: 4 },
          { id: 'JLC04161H-3313', label: '4层 3313', layer_count: 4 },
        ],
      };
    }
    return { ok: true, ready: false, missing_count: 1, items: [{ subject: '+3V3', missing: 'max_current_a', category: 'power' }], suggested_autofill: [] };
  }));

  initPhysicsPanelCollapsers();
  PhysicsPanel.init();
  PhysicsReadiness.bind();

  // Unified mode: toggles in place inside static #phyDrawerHost (no DOM reparenting)
  find('#btnReadinessToggle').click();
  expect(state.readinessOpen).toBe(true);
  expect(find('#phyDrawerHost').contains(find('#readinessDrawer'))).toBe(true);
  expect(find('#phyDrawerHost').hidden).toBe(false);
  expect(find('#readinessDrawer').classList.contains('show')).toBe(true);

  // Close readinessDrawer, open intentDrawer, then open readinessDrawer -> intentDrawer closes
  find('#btnReadinessToggle').click();
  expect(state.readinessOpen).toBe(false);

  state.intentOpen = true;
  PhysicsPanel.drawer('intentDrawer', true);
  expect(find('#intentDrawer').classList.contains('show')).toBe(true);
  find('#btnReadinessToggle').click();
  expect(state.readinessOpen).toBe(true);
  expect(find('#readinessDrawer').classList.contains('show')).toBe(true);
  expect(state.intentOpen).toBe(false);
  expect(find('#intentDrawer').classList.contains('show')).toBe(false);
});

test('stackup preset and ambient temperature sync across state.intentData, #phyAdvAmbientTempC, #thAmbient, and [data-fb="stackup_preset"]', async () => {
  vi.stubGlobal('bridgeRequest', vi.fn(async (url) => {
    if (url === '/api/v1/stackup/presets') {
      return {
        presets: [
          { id: 'JLC02161H-7628', label: '2层 1.6mm', layer_count: 2 },
          { id: 'JLC04161H-7628', label: '4层 7628', layer_count: 4 },
          { id: 'JLC04161H-3313', label: '4层 3313', layer_count: 4 },
        ],
      };
    }
    return { ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] };
  }));

  PhysicsReadiness.bind();

  // Mount impedance board studies to verify backward-compatible sync
  const studyHost = document.createElement('div');
  document.body.appendChild(studyHost);
  mountBoardStudies(studyHost);

  // Open drawer to load 4-layer filtered stackup presets
  PhysicsReadiness.toggleDrawer(true);
  await vi.waitFor(() => {
    const opts = Array.from(find('#readinessStackupPreset').options).map((o) => o.value);
    expect(opts).toContain('JLC04161H-3313');
    expect(opts).not.toContain('JLC02161H-7628');
  });

  // Select stackup preset in #readinessDrawer
  const rdPreset = find('#readinessStackupPreset');
  rdPreset.value = 'JLC04161H-3313';
  rdPreset.dispatchEvent(new Event('change', { bubbles: true }));
  expect(state.intentData.stackup_preset).toBe('JLC04161H-3313');
  expect(studyHost.querySelector('[data-fb="stackup_preset"]').value).toBe('JLC04161H-3313');

  // Change ambient temperature in #readinessDrawer
  const rdAmb = find('#readinessAmbientTempC');
  rdAmb.value = '45';
  rdAmb.dispatchEvent(new Event('change', { bubbles: true }));
  expect(state.intentData.ambient_temp_c).toBe(45);
  expect(find('#phyAdvAmbientTempC').value).toBe('45');
  expect(find('#thAmbient').value).toBe('45');
});

test('one-click autofill preserves confirmed fields, emits EpConfigBus power_intent, and updates badge count', async () => {
  state.intentData = {
    schema_version: 1,
    ambient_temp_c: 25,
    rails: [{ net: '+5V', max_current_a: 2.0, confirmed: true }],
    devices: [],
    models: { capacitors: { C1: { rated_v: 25, confirmed: true } } },
  };
  let intentSavedPayload = null;
  let readinessCalls = 0;
  vi.stubGlobal('bridgeRequest', vi.fn(async (url, method, body) => {
    if (url === '/api/v1/intent' && method === 'POST') {
      intentSavedPayload = body;
      return { ok: true, intent: body.intent };
    }
    if (url === '/api/v1/board/readiness') {
      readinessCalls += 1;
      if (readinessCalls === 1) {
        return {
          ok: true,
          ready: false,
          missing_count: 2,
          items: [
            { subject: '+3V3', missing: 'max_current_a', category: 'power' },
            { subject: 'PCB', missing: 'permittivity', category: 'stackup' },
          ],
          suggested_autofill: [
            { target: '+5V', field: 'max_current_a', value: 0.5, category: 'power' },
            { target: 'C1', field: 'rated_voltage_v', value: 10, category: 'power' },
            { target: '+3V3', field: 'max_current_a', value: 1.2, category: 'power' },
            { target: 'PCB', field: 'stackup_preset', value: 'JLC04161H-3313', category: 'stackup' },
          ],
        };
      }
      return { ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] };
    }
    return { ok: true };
  }));

  const emitSpy = vi.spyOn(EpConfigBus, 'emitChange');
  PhysicsReadiness.bind();
  await PhysicsReadiness.checkBoardReadiness({ forceRefresh: true });
  PhysicsReadiness.toggleDrawer(true);

  const autofillBtn = find('#readinessDrawerBody [data-rd-autofill]');
  expect(autofillBtn).not.toBeNull();
  expect(autofillBtn.textContent).toContain('补齐 4 项');
  autofillBtn.click();

  await vi.waitFor(() => expect(intentSavedPayload).not.toBeNull());
  // Confirmed rail +5V and confirmed capacitor C1 are preserved
  const rail5v = intentSavedPayload.intent.rails.find((r) => r.net === '+5V');
  expect(rail5v.max_current_a).toBe(2.0);
  expect(intentSavedPayload.intent.models.capacitors.C1.rated_v).toBe(25);
  // Unconfirmed rail +3V3 and stackup_preset are filled
  const rail3v3 = intentSavedPayload.intent.rails.find((r) => r.net === '+3V3');
  expect(rail3v3.max_current_a).toBe(1.2);
  expect(intentSavedPayload.intent.stackup_preset).toBe('JLC04161H-3313');
  expect(emitSpy).toHaveBeenCalledWith(['power_intent'], expect.objectContaining({ source: 'readiness_autofill' }));
  await vi.waitFor(() => expect(find('#readinessBadge').textContent).toBe('输入齐备'));
});

test('jump buttons open #intentDrawer and Integrity model importer cleanly without orphaned drawers or lost drafts', async () => {
  vi.stubGlobal('bridgeRequest', vi.fn(async (url) => {
    if (url === '/api/v1/stackup/presets') return { presets: [{ id: 'JLC04161H-3313', label: '4层 3313', layer_count: 4 }] };
    if (url === '/api/v1/integrity') return { ok: true, nets: ['+3V3'], refs: ['U1'], topology: {} };
    return { ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] };
  }));

  // Bind #btnIntentToggle like boot.js
  find('#btnIntentToggle').addEventListener('click', () => {
    state.intentOpen = !state.intentOpen;
    find('#intentDrawer').classList.toggle('show', state.intentOpen);
    PhysicsPanel.drawer('intentDrawer', state.intentOpen);
  });

  PhysicsPanel.init();
  PhysicsPanel.setMode('advanced');
  PhysicsReadiness.bind();

  // Open readiness drawer and create an unsaved draft
  PhysicsReadiness.toggleDrawer(true);
  find('#readinessAmbientTempC').value = '55';
  find('#readinessAmbientTempC').dispatchEvent(new Event('change', { bubbles: true }));
  expect(state.intentData.ambient_temp_c).toBe(55);

  // Jump to Power Intent drawer
  find('#btnReadinessOpenIntent').click();
  expect(state.readinessOpen).toBe(false);
  expect(find('#readinessDrawer').classList.contains('show')).toBe(false);
  expect(state.intentOpen).toBe(true);
  expect(find('#intentDrawer').classList.contains('show')).toBe(true);
  expect(state.intentData.ambient_temp_c).toBe(55);

  // Re-open readiness drawer and jump to Integrity model importer
  PhysicsReadiness.toggleDrawer(true);
  find('#btnReadinessOpenModels').click();
  expect(state.readinessOpen).toBe(false);
  expect(find('#readinessDrawer').classList.contains('show')).toBe(false);
  const dialog = document.querySelector('dialog.pi-dialog');
  expect(dialog).not.toBeNull();
  expect(dialog.hasAttribute('open')).toBe(true);
  expect(dialog.querySelector('[data-intent-drawer]').open).toBe(true);
  expect(state.intentData.ambient_temp_c).toBe(55);
  dialog.close();
});

test('save calibration persists stackup and ambient via POST /api/v1/intent and impedance picker syncs back', async () => {
  let savedReq = null;
  vi.stubGlobal('bridgeRequest', vi.fn(async (url, method, body) => {
    if (url === '/api/v1/stackup/presets') {
      return { presets: [{ id: 'JLC04161H-7628', label: '4层 7628', layer_count: 4 }, { id: 'JLC04161H-3313', label: '4层 3313', layer_count: 4 }] };
    }
    if (url === '/api/v1/intent' && method === 'POST') {
      savedReq = body;
      return { ok: true, saved_to_disk: true, source: 'file', intent: body.intent };
    }
    return { ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] };
  }));

  const emitSpy = vi.spyOn(EpConfigBus, 'emitChange');
  PhysicsReadiness.bind();
  const studyHost = document.createElement('div');
  document.body.appendChild(studyHost);
  mountBoardStudies(studyHost);

  PhysicsReadiness.toggleDrawer(true);
  await vi.waitFor(() => {
    expect(Array.from(find('#readinessStackupPreset').options).some((o) => o.value === 'JLC04161H-3313')).toBe(true);
  });

  // Selecting preset in Impedance study picker syncs back to #readinessStackupPreset
  const fbSel = studyHost.querySelector('[data-fb="stackup_preset"]');
  fbSel.dispatchEvent(new Event('focus'));
  await vi.waitFor(() => {
    expect(Array.from(fbSel.options).some((o) => o.value === 'JLC04161H-7628')).toBe(true);
  });
  fbSel.value = 'JLC04161H-7628';
  fbSel.dispatchEvent(new Event('change', { bubbles: true }));
  expect(find('#readinessStackupPreset').value).toBe('JLC04161H-7628');
  expect(state.intentData.stackup_preset).toBe('JLC04161H-7628');

  // Set ambient temperature and click Save Calibration
  find('#readinessAmbientTempC').value = '40';
  find('#readinessAmbientTempC').dispatchEvent(new Event('change', { bubbles: true }));
  find('#btnReadinessSave').click();

  await vi.waitFor(() => expect(savedReq).not.toBeNull());
  expect(savedReq.save_to_disk).toBe(true);
  expect(savedReq.intent.stackup_preset).toBe('JLC04161H-7628');
  expect(savedReq.intent.ambient_temp_c).toBe(40);
  expect(emitSpy).toHaveBeenCalledWith(['power_intent'], expect.objectContaining({ source: 'readiness_drawer_save' }));
});

test('SI readiness fix buttons route to impedance or diff_z instead of nonexistent si_imp', async () => {
  const openRulesSpy = vi.fn();
  vi.stubGlobal('openDesignRulesModal', openRulesSpy);
  vi.stubGlobal('bridgeRequest', vi.fn(async (url) => {
    if (url === '/api/v1/stackup/presets') return { presets: [] };
    return {
      ok: true,
      ready: false,
      missing_count: 5,
      items: [
        { subject: 'SPI_CLK', missing: 'target_ohm', category: 'impedance' },
        { subject: 'SERDES_LANE0', missing: 'target_ohm', category: 'impedance' },
        { subject: 'USB_DP', missing: 'target_ohm', category: 'impedance' },
        { subject: 'HDMI_CH0', missing: 'interface_profile', category: 'channel' },
        { subject: '+3V3', missing: 'max_current_a', category: 'power' },
      ],
      suggested_autofill: [
        { target: 'SPI_CLK', field: 'target_z0_ohm', value: 50, category: 'impedance' },
        { target: 'SERDES_LANE0', field: 'target_zdiff_ohm', value: 100, category: 'impedance' },
      ],
    };
  }));

  await PhysicsReadiness.checkBoardReadiness({ forceRefresh: true });
  PhysicsReadiness.toggleDrawer(true);

  const fixBtns = Array.from(document.querySelectorAll('#readinessDrawerBody [data-rd-fix]'));
  expect(fixBtns).toHaveLength(5);
  expect(fixBtns.map((b) => b.getAttribute('data-rd-fix'))).toEqual([
    'impedance',
    'diff_z',
    'diff_z',
    'diff_z',
    'pi_intent_full',
  ]);
  expect(document.querySelector('#readinessDrawerBody [data-rd-fix="si_imp"]')).toBeNull();

  // Click each SI fix button and verify openDesignRulesModal receives the right node
  fixBtns[0].click();
  fixBtns[1].click();
  fixBtns[2].click();
  fixBtns[3].click();
  expect(openRulesSpy.mock.calls.map((c) => c[0])).toEqual(['impedance', 'diff_z', 'diff_z', 'diff_z']);

  // Power item still opens power intent drawer instead of rules modal
  fixBtns[4].click();
  expect(openRulesSpy).toHaveBeenCalledTimes(4);
  expect(state.intentOpen).toBe(true);
});

test('openDesignRulesModal maps legacy si_imp alias to impedance while keeping dc_ir fallback for unknown nodes', async () => {
  document.body.insertAdjacentHTML('beforeend', rulesModalHtml);
  vi.stubGlobal('WorkspaceLayout', { standard: () => false, syncEdition: vi.fn() });
  const rulesApi = await import('panel:rules-modal');

  rulesApi.openDesignRulesModal('si_imp');
  expect(document.querySelector('#rulesEditorPane [data-rkey="seTargetZ0Ohm"]')).not.toBeNull();
  expect(document.querySelector('#rulesEditorPane [data-rkey="dpTargetZdiffOhm"]')).toBeNull();

  rulesApi.openDesignRulesModal('diff_z');
  expect(document.querySelector('#rulesEditorPane [data-rkey="dpTargetZdiffOhm"]')).not.toBeNull();

  rulesApi.openDesignRulesModal('unknown_legacy_node_xyz');
  expect(document.querySelector('#rulesEditorPane [data-rkey="seTargetZ0Ohm"]')).toBeNull();
  expect(document.querySelector('#rulesEditorPane [data-rkey="dpTargetZdiffOhm"]')).toBeNull();
  expect(document.querySelector('#rulesEditorPane').textContent).toContain('走线宽度');
});

test('readiness check error renders compact EDS.ErrorState with a working retry button', async () => {
  let readinessCalls = 0;
  const bridgeMock = vi.fn(async (url) => {
    if (url === '/api/v1/stackup/presets') return { presets: [] };
    if (url === '/api/v1/board/readiness') {
      readinessCalls += 1;
      if (readinessCalls === 1) {
        throw new Error('Bridge readiness timeout');
      }
      return { ok: true, ready: true, missing_count: 0, items: [], suggested_autofill: [] };
    }
    return { ok: true };
  });
  vi.stubGlobal('bridgeRequest', bridgeMock);

  PhysicsReadiness.toggleDrawer(true);
  await vi.waitFor(() => {
    expect(find('#readinessDrawerBody .eds-error-state')).not.toBeNull();
  });

  const errorCard = find('#readinessDrawerBody .eds-error-state');
  expect(errorCard.classList.contains('is-compact')).toBe(true);
  expect(errorCard.textContent).toContain('Bridge readiness timeout');
  expect(find('#readinessBadge').textContent).toBe('待重试');
  expect(state.readinessErrorObj).toEqual(expect.objectContaining({
    title: '准备度检查失败',
    message: 'Bridge readiness timeout',
  }));

  const retryBtn = find('#readinessDrawerBody [data-error-action="readiness-retry"]');
  expect(retryBtn).not.toBeNull();
  retryBtn.click();

  await vi.waitFor(() => {
    expect(find('#readinessBadge').textContent).toBe('输入齐备');
  });
  expect(readinessCalls).toBe(2);
  expect(bridgeMock).toHaveBeenCalledWith(
    '/api/v1/board/readiness',
    'POST',
    expect.objectContaining({ board_token: 'tok-board-1', force_refresh: true }),
    expect.any(Object),
  );
  expect(state.readinessError).toBe('');
  expect(state.readinessErrorObj).toBeNull();
  expect(find('#readinessDrawerBody .eds-error-state')).toBeNull();
});


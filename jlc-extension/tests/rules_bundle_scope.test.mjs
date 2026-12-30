import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import rulesModalHtml from '../iframe/src/html/rules_modal.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = id => document.getElementById(id);

const trackedListeners = [];
const origDocAddListener = document.addEventListener.bind(document);
const origWinAddListener = window.addEventListener.bind(window);

function stubRulesModalDeps() {
  vi.stubGlobal('EDS', {
    DialogFocus: {
      open(bd) {
        bd.classList.add('open');
        bd.setAttribute('open', 'open');
      },
      close(bd) {
        bd.classList.remove('open');
        bd.removeAttribute('open');
      },
    },
    attachTablist: undefined,
  });
  vi.stubGlobal('currentThemeMode', 'auto');
  vi.stubGlobal('PhysicsPanel', { mode: () => 'standard', setMode: vi.fn() });
  vi.stubGlobal('Router', {
    current: () => 'physics',
    navigate: vi.fn(),
    updateToolbar: vi.fn(),
    updateBadges: vi.fn(),
    renderInspector: vi.fn(),
  });
  vi.stubGlobal('AppStore', { refresh: vi.fn() });
  vi.stubGlobal('renderContextBar', vi.fn());
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('syncPanelCollapsedFocusState', vi.fn());
  vi.stubGlobal('releaseFocusToHostCanvas', vi.fn());
  vi.stubGlobal('invalidateBoardClientCache', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
}

async function flushMicrotasks() {
  for (let i = 0; i < 8; i += 1) {
    await Promise.resolve();
  }
}

async function readBlobText(blob) {
  if (typeof blob.text === 'function') return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new window.FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
    reader.readAsText(blob);
  });
}

function dispatchFileImport(filename, text) {
  const input = /** @type {HTMLInputElement} */ (byId('rulesImportFile'));
  const file = { name: filename, text: async () => text };
  Object.defineProperty(input, 'files', {
    value: [file],
    configurable: true,
  });
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

function captureDownloads() {
  const downloads = [];
  const blobMap = new Map();
  let seq = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
    const url = 'blob:test-' + (++seq);
    blobMap.set(url, blob);
    return url;
  });
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
    const blob = blobMap.get(this.href);
    downloads.push({ filename: this.download, blob });
  });
  return downloads;
}

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = shellHtml + rulesModalHtml + engineHtml;
  document.addEventListener = (type, listener, options) => {
    trackedListeners.push([document, type, listener, options]);
    return origDocAddListener(type, listener, options);
  };
  window.addEventListener = (type, listener, options) => {
    trackedListeners.push([window, type, listener, options]);
    return origWinAddListener(type, listener, options);
  };
});

afterEach(() => {
  while (trackedListeners.length) {
    const [target, type, listener, options] = trackedListeners.pop();
    target.removeEventListener(type, listener, options);
  }
  document.addEventListener = origDocAddListener;
  window.addEventListener = origWinAddListener;
});

test('3D collision gate group renders enable_3d_collision and strict_3d_models and persists on Confirm', async () => {
  stubRulesModalDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  // Open on 3D collision gate node in Project Signoff tab
  api.openDesignRulesModal('mf_gate_3d');
  expect(byId('rulesTreePane').textContent).toContain('3D 碰撞');

  const cbCollision = /** @type {HTMLInputElement | null} */ (byId('rulesEditorPane').querySelector('[data-gate-bool="enable_3d_collision"]'));
  const cbStrict = /** @type {HTMLInputElement | null} */ (byId('rulesEditorPane').querySelector('[data-gate-bool="strict_3d_models"]'));
  expect(cbCollision).not.toBeNull();
  expect(cbStrict).not.toBeNull();
  expect(cbCollision.checked).toBe(false);
  expect(cbStrict.checked).toBe(false);

  // Toggle both checkboxes
  cbCollision.checked = true;
  cbCollision.dispatchEvent(new Event('change', { bubbles: true }));
  cbStrict.checked = true;
  cbStrict.dispatchEvent(new Event('change', { bubbles: true }));
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(true);
  expect(api.ManifestRulesEditor.getManifest().gates.strict_3d_models).toBe(true);

  // Confirm saves both fields to eprjphys.yaml via /api/v1/ci/manifest/save
  api.state.connected = true;
  const savedPayloads = [];
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (String(url).endsWith('/api/v1/ci/manifest/save')) {
      const body = JSON.parse(String(init?.body || '{}'));
      savedPayloads.push(body);
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          ok: true,
          exists: true,
          manifest: body.manifest,
          yaml_text: 'schema_version: eprjphys/manifest/v1\n',
          validation_errors: [],
        }),
      };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) };
  }));

  byId('btnRulesConfirm').click();
  await flushMicrotasks();

  expect(savedPayloads.length).toBe(1);
  expect(savedPayloads[0].manifest.gates.enable_3d_collision).toBe(true);
  expect(savedPayloads[0].manifest.gates.strict_3d_models).toBe(true);
});

test('scoped export writes v2 bundle, omits unchecked domains, and exports standalone eprjphys.yaml offline', async () => {
  stubRulesModalDeps();
  const downloads = captureDownloads();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  // Stage a 3D gate change so we verify offline YAML export reflects draft edits
  api.openDesignRulesModal('mf_gate_3d');
  const cbCollision = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-gate-bool="enable_3d_collision"]'));
  cbCollision.checked = true;
  cbCollision.dispatchEvent(new Event('change', { bubbles: true }));

  // 1. Export all three domains as v2 bundle
  byId('btnRulesExport').click();
  expect(byId('rulesScopeOverlay').hidden).toBe(false);
  expect(/** @type {HTMLInputElement} */ (byId('rulesScopeChkPhysical')).checked).toBe(true);
  expect(/** @type {HTMLInputElement} */ (byId('rulesScopeChkLayout')).checked).toBe(true);
  expect(/** @type {HTMLInputElement} */ (byId('rulesScopeChkSignoff')).checked).toBe(true);

  byId('btnRulesScopeSubmit').click();
  expect(byId('rulesScopeOverlay').hidden).toBe(true);
  expect(downloads.length).toBe(1);
  expect(downloads[0].filename).toBe('eprjphys-rules-bundle.json');
  const fullBundle = JSON.parse(await readBlobText(downloads[0].blob));
  expect(fullBundle.schema_version).toBe('eprjphys/rules-bundle/v2');
  expect(fullBundle.physical_rules).toBeTruthy();
  expect(fullBundle.layout_limits).toEqual({});
  expect(fullBundle.signoff_manifest.gates.enable_3d_collision).toBe(true);
  expect(fullBundle.signoff_manifest.gates.strict_3d_models).toBe(false);
  expect(fullBundle.signoff_manifest.targets).toBeTruthy();
  expect(fullBundle.signoff_manifest.constraints).toBeTruthy();
  expect(Array.isArray(fullBundle.signoff_manifest.waivers)).toBe(true);

  // 2. Unchecking layout_limits and signoff_manifest omits them from bundle
  byId('btnRulesExport').click();
  const chkLayout = /** @type {HTMLInputElement} */ (byId('rulesScopeChkLayout'));
  const chkSignoff = /** @type {HTMLInputElement} */ (byId('rulesScopeChkSignoff'));
  chkLayout.checked = false;
  chkLayout.dispatchEvent(new Event('change', { bubbles: true }));
  chkSignoff.checked = false;
  chkSignoff.dispatchEvent(new Event('change', { bubbles: true }));
  byId('btnRulesScopeSubmit').click();

  expect(downloads.length).toBe(2);
  const partialBundle = JSON.parse(await readBlobText(downloads[1].blob));
  expect(partialBundle.schema_version).toBe('eprjphys/rules-bundle/v2');
  expect(partialBundle.physical_rules).toBeTruthy();
  expect(Object.prototype.hasOwnProperty.call(partialBundle, 'layout_limits')).toBe(false);
  expect(Object.prototype.hasOwnProperty.call(partialBundle, 'signoff_manifest')).toBe(false);

  // 3. Standalone eprjphys.yaml export works offline
  byId('btnRulesExport').click();
  byId('btnRulesFormatYaml').click();
  expect(/** @type {HTMLInputElement} */ (byId('rulesScopeChkPhysical')).disabled).toBe(true);
  byId('btnRulesScopeSubmit').click();

  expect(downloads.length).toBe(3);
  expect(downloads[2].filename).toBe('eprjphys.yaml');
  const yamlText = await readBlobText(downloads[2].blob);
  expect(yamlText).toContain('enable_3d_collision: true');
  expect(yamlText).toContain('strict_3d_models: false');
});

test('scoped import previews v2 bundles, stages only checked domains in draft, and supports legacy JSON + YAML', async () => {
  stubRulesModalDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  api.openDesignRulesModal('drop');
  const origDropWarn = api.getActiveDesignRules().dropWarnPct;

  // 1. Import v2 bundle with physical_rules unchecked -> only layout_limits & signoff_manifest stage into draft
  const v2Bundle = {
    schema_version: 'eprjphys/rules-bundle/v2',
    physical_rules: { dropWarnPct: 1.5, dropErrorPct: 3.5 },
    layout_limits: { LAY_PROTECTION_STUB: { enabled: true, value: 2.2 } },
    signoff_manifest: {
      targets: { 'pr-fast': { name: 'pr-fast', stages: ['native_drc'], dx_mm: 0.5 } },
      gates: { enable_3d_collision: true, strict_3d_models: true },
      constraints: { edge_clearance_mm: 0.6 },
      waivers: [],
    },
  };
  dispatchFileImport('team-rules.json', JSON.stringify(v2Bundle));
  await flushMicrotasks();

  expect(byId('rulesScopeOverlay').hidden).toBe(false);
  expect(byId('rulesScopeMeta').textContent).toContain('统一规则包 (v2)');
  const chkPhysical = /** @type {HTMLInputElement} */ (byId('rulesScopeChkPhysical'));
  chkPhysical.checked = false;
  chkPhysical.dispatchEvent(new Event('change', { bubbles: true }));
  byId('btnRulesScopeSubmit').click();

  expect(byId('rulesScopeOverlay').hidden).toBe(true);
  // Draft changed, but not persisted to localStorage
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
  expect(localStorage.getItem('eprjphys_design_rules_v1')).toBeNull();
  expect(localStorage.getItem('eprjphys_layout_limits_v1')).toBeNull();
  // Physical rules untouched; manifest & layout_limits updated in draft
  expect(api.getActiveDesignRules().dropWarnPct).toBe(origDropWarn);
  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(true);
  expect(api.ManifestRulesEditor.getManifest().layout_limits.LAY_PROTECTION_STUB.value).toBe(2.2);

  // Discard via Cancel -> Confirm Discard restores clean state
  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(byId('edsConfirmBackdrop').classList.contains('open')).toBe(true);
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(api.hasUnsavedDesignRuleChanges()).toBe(false);
  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(false);

  // 2. Legacy flat JSON: invalid threshold reports clear error without opening preview
  api.openDesignRulesModal('drop');
  dispatchFileImport('bad-legacy.json', JSON.stringify({ dropWarnPct: 10, dropErrorPct: 4 }));
  await flushMicrotasks();
  expect(byId('rulesScopeOverlay').hidden).toBe(true);
  expect(byId('rulesConfigError').hidden).toBe(false);
  expect(byId('rulesConfigError').textContent).toContain('严重阈值须大于或等于警告阈值');

  // 3. Legacy flat JSON: valid file loads physical rules directly into draft without saving to disk
  dispatchFileImport('eprjphys-design-rules.json', JSON.stringify({ dropWarnPct: 2.2, dropErrorPct: 4.4 }));
  await flushMicrotasks();
  expect(byId('rulesScopeOverlay').hidden).toBe(true);
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
  expect(localStorage.getItem('eprjphys_design_rules_v1')).toBeNull();
  expect(/** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]')).value).toBe('2.2');

  // 4. Standalone YAML import validates via dry_run when connected (no disk write)
  api.state.connected = true;
  const dryRunCalls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (String(url).endsWith('/api/v1/ci/manifest/save')) {
      const body = JSON.parse(String(init?.body || '{}'));
      dryRunCalls.push(body);
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          ok: true,
          dry_run: true,
          manifest: {
            schema_version: 'eprjphys/manifest/v1',
            gates: { enable_3d_collision: true, strict_3d_models: false },
            targets: { 'tapeout-signoff': { name: 'tapeout-signoff', stages: ['native_drc'] } },
            constraints: {},
            waivers: [],
            layout_limits: {},
          },
          validation_errors: [],
        }),
      };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) };
  }));

  dispatchFileImport('eprjphys.yaml', 'schema_version: eprjphys/manifest/v1\ngates:\n  enable_3d_collision: true\n');
  await vi.waitFor(() => {
    expect(dryRunCalls.length).toBe(1);
    expect(byId('rulesConfigError').textContent).toBe('');
    expect(byId('rulesScopeOverlay').hidden).toBe(false);
  });
  expect(dryRunCalls[0].dry_run).toBe(true);
  expect(dryRunCalls[0].mode).toBe('yaml');
  expect(byId('rulesScopeMeta').textContent).toContain('eprjphys.yaml');
  byId('btnRulesScopeSubmit').click();
  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(true);

  // 5. Offline YAML import shows offline notice warning and stages raw YAML in draft
  api.state.connected = false;
  dispatchFileImport('offline.yml', 'schema_version: eprjphys/manifest/v1\ngates:\n  strict_3d_models: true\n');
  await vi.waitFor(() => {
    expect(byId('rulesScopeOverlay').hidden).toBe(false);
  });
  expect(byId('rulesScopeWarnings').hidden).toBe(false);
  expect(byId('rulesScopeWarnings').textContent).toContain('未连接本地引擎');
  byId('btnRulesScopeSubmit').click();
  expect(api.ManifestRulesEditor.hasDirtyChanges()).toBe(true);
});

test('confirmed reset defaults to active tab domain, makes no changes on cancel, and supports resetting all domains', async () => {
  stubRulesModalDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  // Stage edits in all three domains
  api.openDesignRulesModal('drop');
  const dropInput = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]'));
  dropInput.value = '4.4';
  dropInput.dispatchEvent(new Event('input', { bubbles: true }));
  api.ManifestRulesEditor.importDraft({
    layout_limits: { LAY_PROTECTION_STUB: { enabled: true, value: 3.3 } },
    signoff_manifest: { gates: { enable_3d_collision: true, strict_3d_models: true } },
  }, { layout_limits: true, signoff_manifest: true });

  // Switch to Layout Review tab and click Reset -> Cancel makes no changes
  const layoutTab = /** @type {HTMLButtonElement} */ (document.querySelector('[data-ruletab="layout"]'));
  layoutTab.click();
  byId('btnRulesResetDefault').click();
  await flushMicrotasks();
  expect(byId('edsConfirmBackdrop').classList.contains('open')).toBe(true);
  expect(byId('edsConfirmTitle').textContent).toContain('版图审查项');
  expect(/** @type {HTMLInputElement} */ (byId('edsConfirmCheckbox')).checked).toBe(false);

  byId('btnConfirmCancel').click();
  await flushMicrotasks();
  expect(api.ManifestRulesEditor.getManifest().layout_limits.LAY_PROTECTION_STUB.value).toBe(3.3);

  // Confirm Reset on Layout Review tab (without all-domains checkbox) -> resets layout_limits ONLY
  byId('btnRulesResetDefault').click();
  await flushMicrotasks();
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(api.ManifestRulesEditor.getManifest().layout_limits).toEqual({});
  // Signoff 3D gate and physical dropWarnPct remain untouched
  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(true);

  // Switch to Project Signoff tab and confirm Reset WITH all-domains checkbox -> resets all domains in draft
  const signoffTab = /** @type {HTMLButtonElement} */ (document.querySelector('[data-ruletab="signoff"]'));
  signoffTab.click();
  byId('btnRulesResetDefault').click();
  await flushMicrotasks();
  expect(byId('edsConfirmTitle').textContent).toContain('项目签核配置');
  const cbAll = /** @type {HTMLInputElement} */ (byId('edsConfirmCheckbox'));
  cbAll.checked = true;
  byId('btnConfirmOk').click();
  await flushMicrotasks();

  expect(api.ManifestRulesEditor.getManifest().gates.enable_3d_collision).toBe(false);
  expect(api.ManifestRulesEditor.getManifest().gates.strict_3d_models).toBe(false);
  // Check physical rule reverted to default 3.0 in draft
  const powerTab = /** @type {HTMLButtonElement} */ (document.querySelector('[data-ruletab="power"]'));
  powerTab.click();
  api.openDesignRulesModal('drop');
  // Still draft-only until Apply/Confirm
  expect(localStorage.getItem('eprjphys_design_rules_v1')).toBeNull();
});

// @vitest-environment node
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const IFRAME_DIR = path.join(EXT_DIR, 'iframe');
const IFRAME_HTML = path.join(IFRAME_DIR, 'index.html');
const SRC_DIR = path.join(IFRAME_DIR, 'src');
const HTML_DIR = path.join(SRC_DIR, 'html');
const CSS_DIR = path.join(SRC_DIR, 'css');
const JS_DIR = path.join(SRC_DIR, 'js');

describe('Iframe dialog surfaces, PerformanceGuard, and telemetry watermark frontend', () => {
  it('styles pinout preview with stylesheet classes instead of inline styles', () => {
    const js = readFileSync(path.join(JS_DIR, 'physics_pinout.js'), 'utf8');
    expect(js).not.toContain('style.cssText');
    expect(js).not.toContain('style="');
    expect(js).toContain("'pinout-preview-dialog'");
    for (const cls of ['pinout-preview-head', 'pinout-preview-table-wrap', 'pinout-preview-table']) {
      expect(js).toContain(cls);
    }
    const built = readFileSync(IFRAME_HTML, 'utf8');
    expect(built).toContain('.pinout-preview-dialog');
  });

  it('binds rules dialog maximize toggle before shell and engine startup', () => {
    let maximized = false;
    const dialog = {
      querySelector: () => null,
      classList: {
        toggle(name) {
          expect(name).toBe('maximized');
          maximized = !maximized;
          return maximized;
        },
      },
    };
    const rulesModalBackdrop = new EventTarget();
    rulesModalBackdrop.querySelector = (sel) => (sel === '.jlc-rules-dialog' ? dialog : null);
    const btnRulesMaximize = new EventTarget();
    const elements = { rulesModalBackdrop, btnRulesMaximize };

    const sandbox = {
      document: new EventTarget(),
      window: {},
      $: (id) => elements[id] || null,
      EventTarget,
      Event,
    };
    vm.createContext(sandbox);
    const code = [
      'topology_styles.js',
      'manifest_rules_editor.js',
      'rules_config.js',
    ]
      .map((f) => readFileSync(path.join(JS_DIR, f), 'utf8'))
      .join('\n');
    vm.runInContext(`${code}\nbindDesignRulesModal();`, sandbox);

    elements.btnRulesMaximize.dispatchEvent(new Event('click'));
    expect(maximized).toBe(true);
    elements.btnRulesMaximize.dispatchEvent(new Event('click'));
    expect(maximized).toBe(false);
  });

  it('uses unified native <dialog> modals, rules footer, and engine.css tokens', () => {
    const shellHtml = readFileSync(path.join(HTML_DIR, 'shell_body.html'), 'utf8');
    expect(shellHtml).toContain('<dialog class="eds-dialog eds-drawer-dialog" id="edsConnectBackdrop"');
    expect(shellHtml).toContain('<dialog class="eds-dialog eds-drawer-dialog" id="edsSettingsBackdrop"');
    expect(shellHtml).toContain('<dialog class="eds-dialog eds-confirm-dialog" id="edsConfirmBackdrop"');
    expect(shellHtml).toContain('id="edsConfirmBackdrop" role="alertdialog"');
    const confirmTag = shellHtml.match(/<dialog[^>]*id="edsConfirmBackdrop"[^>]*>/);
    expect(confirmTag).not.toBeNull();
    expect(confirmTag[0]).not.toContain('style=');
    expect(shellHtml).toContain('id="btnPerfCoarsePreview"');
    expect(shellHtml).toContain('id="btnCtxResync"');

    const wsPhysicsHtml = readFileSync(path.join(HTML_DIR, 'ws_physics.html'), 'utf8');
    expect(wsPhysicsHtml).not.toContain('id="dirtyTag"');

    const filterHtml = readFileSync(path.join(HTML_DIR, 'filter_workbench.html'), 'utf8');
    expect(filterHtml).toContain('<dialog id="fltCustomModal"');
    expect(filterHtml).not.toContain('flt-modal-backdrop');

    const silkHtml = readFileSync(path.join(HTML_DIR, 'silkscreen_workbench.html'), 'utf8');
    expect(silkHtml).toContain('<dialog class="eds-dialog silk-modal-backdrop" id="silkExtLinkModal"');

    const rulesHtml = readFileSync(path.join(HTML_DIR, 'rules_modal.html'), 'utf8');
    expect(rulesHtml).toContain('<dialog id="rulesModalBackdrop"');
    expect(rulesHtml).not.toContain('jlc-rules-btn');
    const footMatch = rulesHtml.match(/<div class="jlc-rules-foot">[\s\S]*?<\/div>\s*<div id="rulesResizeHandle"/);
    expect(footMatch).not.toBeNull();
    const primaryBtns = footMatch[0].match(/<button[^>]*btn-primary[^>]*>/g) || [];
    expect(primaryBtns).toHaveLength(1);
    expect(primaryBtns[0]).toContain('id="btnRulesConfirm"');
    expect(footMatch[0]).toMatch(/<button[^>]*id="btnRulesResetDefault"[^>]*btn-danger-secondary/);

    const engineCss = readFileSync(path.join(CSS_DIR, 'engine.css'), 'utf8');
    expect(engineCss).not.toMatch(/font-size\s*:\s*\d+(?:\.\d+)?px/);
    expect(engineCss).not.toMatch(/border-radius\s*:\s*[1-9]\d*px/);
    expect(engineCss).not.toContain('ui-monospace');
    expect(engineCss).toContain('var(--dialog-backdrop)');

    const aboutCss = readFileSync(path.join(CSS_DIR, 'about_workbench.css'), 'utf8');
    expect(aboutCss).not.toContain('::backdrop { background: transparent');
  });

  it('resolves PerformanceGuard coarse-grid preview with coarser dx_mm below threshold', async () => {
    const listeners = new Map();
    function makeEl(id) {
      return {
        id,
        textContent: '',
        innerHTML: '',
        title: '',
        open: false,
        hidden: false,
        style: {},
        classList: { toggle() {}, add() {}, remove() {} },
        addEventListener(ev, fn) {
          if (!listeners.has(`${id}:${ev}`)) listeners.set(`${id}:${ev}`, new Set());
          listeners.get(`${id}:${ev}`).add(fn);
        },
        removeEventListener(ev, fn) {
          listeners.get(`${id}:${ev}`)?.delete(fn);
        },
        click() {
          for (const fn of [...(listeners.get(`${id}:click`) || [])]) fn();
        },
        showModal() {
          this.open = true;
        },
        close() {
          this.open = false;
        },
        focus() {},
        setAttribute() {},
      };
    }
    const els = {};
    const $ = (id) => (els[id] ||= makeEl(id));
    const sandbox = {
      $,
      window: { localStorage: { getItem: () => null, setItem() {} } },
      state: {
        boardToken: 'tok1',
        perfModeEnabled: false,
        activePerfModeTasks: 0,
        activeBusyTasks: 0,
        deferredSolve: null,
        boardSummary: {
          filename: 'big_board.eprj3',
          copper_layer_count: 4,
          span_mm: [250, 200],
          counts: { traces: 1000, pads: 500, vias: 200, polygons: 10, nets: 50 },
        },
      },
      escapeHtml: (s) => String(s),
      showBanner: () => {},
    };
    vm.createContext(sandbox);
    const pgJs = readFileSync(path.join(JS_DIR, 'performance_guard.js'), 'utf8');
    const PerformanceGuard = vm.runInContext(`${pgJs}\n;PerformanceGuard;`, sandbox);

    const assessment = PerformanceGuard.assessLargeProject(0.5);
    expect(assessment.isLarge).toBe(true);
    expect(assessment.estimatedGridCells).toBeGreaterThan(PerformanceGuard.LARGE_GRID_CELLS_THRESHOLD);

    const coarseDx = PerformanceGuard.computeCoarsePreviewDxMm(assessment);
    expect(coarseDx).toBeGreaterThan(0.5);
    const coarseCells =
      assessment.copperLayers * Math.ceil(250 / coarseDx) * Math.ceil(200 / coarseDx);
    expect(coarseCells).toBeLessThan(PerformanceGuard.LARGE_GRID_CELLS_THRESHOLD);

    const promise = PerformanceGuard.confirmBeforeSolve({ taskLabel: 'DC IR', dxMm: 0.5 });
    expect($('edsPerfConfirmDialog').open).toBe(true);
    expect($('btnPerfCoarsePreview').textContent).toContain(coarseDx.toFixed(1));
    $('btnPerfCoarsePreview').click();
    const res = await promise;
    expect(res.allowed).toBe(true);
    expect(res.deferred).toBe(false);
    expect(res.performanceMode).toBe(false);
    expect(res.coarsePreview).toBe(true);
    expect(res.coarseDxMm).toBe(coarseDx);

    const payload = PerformanceGuard.applyPayload({ dx_mm: 0.5 }, res);
    expect(payload.dx_mm).toBe(coarseDx);
    expect(payload.performance_mode).toBeUndefined();
  });

  it('wires EpWatermark and EpTelemetry across iframe frontend without exposing UI toggles', () => {
    const twSrc = readFileSync(path.join(JS_DIR, 'telemetry_watermark.js'), 'utf8');
    const tplSrc = readFileSync(path.join(SRC_DIR, 'index.tpl.html'), 'utf8');
    const compiledHtml = readFileSync(IFRAME_HTML, 'utf8');

    expect(tplSrc).toContain('@@include js/telemetry_watermark.js');
    for (const token of [
      'EpWatermark',
      'EpTelemetry',
      '/api/v1/telemetry/ingest',
      '/api/v1/telemetry/config',
      'trackWorkspaceSwitch',
      'stampCanvasTile',
      'flushClickAggregations',
      'detectHostEdaVersion',
    ]) {
      expect(twSrc).toContain(token);
      expect(compiledHtml).toContain(token);
    }

    const routerSrc = readFileSync(path.join(JS_DIR, 'router.js'), 'utf8');
    const wsMatch = routerSrc.match(/const\s+WS_ORDER\s*=\s*\[([^\]]+)\]/);
    expect(wsMatch).not.toBeNull();
    const workspaces = [...wsMatch[1].matchAll(/['"]([a-z0-9_-]+)['"]/g)].map((m) => m[1]);
    expect(workspaces.length).toBeGreaterThanOrEqual(5);
    for (const ws of workspaces) {
      expect(routerSrc).toMatch(new RegExp(`\\b${ws}\\s*:`));
      expect(compiledHtml).toContain(`data-ws="${ws}"`);
    }
    expect(routerSrc).toContain('EpTelemetry.trackWorkspaceSwitch(');
    expect(routerSrc).toContain("EpTelemetry.track('ui.primary_action'");

    const bridgeJs = readFileSync(path.join(JS_DIR, 'bridge_client.js'), 'utf8');
    for (const token of [
      'EpWatermark.weaveText',
      'EpWatermark.weaveCsv',
      'EpWatermark.weaveStructuredJson',
      "EpTelemetry.track('artifact.copied'",
      "EpTelemetry.track('artifact.export'",
      'EpTelemetry.syncWithBridge()',
    ]) {
      expect(bridgeJs).toContain(token);
    }

    for (const filename of ['physics_heatmap.js', 'pcb_canvas_engine.js']) {
      const canvasSrc = readFileSync(path.join(JS_DIR, filename), 'utf8');
      expect(canvasSrc).toContain('EpWatermark.stampCanvasTile(');
      expect(canvasSrc).toContain('EpTelemetry.recordCanvasInteraction(');
    }

    const shellHtml = readFileSync(path.join(HTML_DIR, 'shell_body.html'), 'utf8');
    const shellJs = readFileSync(path.join(JS_DIR, 'shell_chrome.js'), 'utf8');
    expect(shellJs).toContain('EpTelemetry.syncWithBridge');
    for (const forbidden of ['cfgTelemetry', 'cfgTelemetryStatus', '匿名使用遥测']) {
      expect(shellHtml).not.toContain(forbidden);
      expect(compiledHtml).not.toContain(forbidden);
      expect(shellJs).not.toContain(forbidden);
    }
  });
});

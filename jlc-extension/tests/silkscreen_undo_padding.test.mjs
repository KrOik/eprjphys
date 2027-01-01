import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

function makeStub2dContext() {
  return {
    fillStyle: '#fff',
    strokeStyle: '#000',
    lineWidth: 1,
    font: '12px sans-serif',
    save() {},
    restore() {},
    setTransform() {},
    translate() {},
    rotate() {},
    scale() {},
    setLineDash() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    arc() {},
    fill() {},
    stroke() {},
    closePath() {},
    clearRect() {},
    fillRect() {},
    strokeRect() {},
    fillText() {},
    measureText: () => ({ width: 20 }),
    drawImage() {},
    createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    getImageData: (_x, _y, w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    putImageData() {},
  };
}

function makeFakeBoardEngine() {
  let scene = null;
  const cam = { scale: 4, offsetX: 100, offsetY: 100 };
  const viewport = { width: 400, height: 300 };
  return {
    cam,
    viewport,
    render: vi.fn(),
    fitToBoard: vi.fn(),
    zoomAt: vi.fn((_sx, _sy, factor) => { cam.scale *= factor; }),
    panBy: vi.fn((dx, dy) => { cam.offsetX += dx; cam.offsetY += dy; }),
    getScene: vi.fn(() => scene),
    setScene: vi.fn((s) => { scene = s; }),
    setSide: vi.fn(),
    setActiveLayer: vi.fn(),
    setLayerColors: vi.fn(),
    worldToScreen: vi.fn((wx, wy) => [cam.offsetX + wx * cam.scale, cam.offsetY - wy * cam.scale]),
    screenToWorld: vi.fn((sx, sy) => [(sx - cam.offsetX) / cam.scale, (cam.offsetY - sy) / cam.scale]),
  };
}

function setInputValue(el, value, { dispatchInput = true, dispatchChange = true } = {}) {
  el.value = String(value);
  if (dispatchInput) el.dispatchEvent(new Event('input', { bubbles: true }));
  if (dispatchChange) el.dispatchEvent(new Event('change', { bubbles: true }));
}

function setCheckboxValue(el, checked, { dispatchInput = true, dispatchChange = true } = {}) {
  el.checked = Boolean(checked);
  if (dispatchInput) el.dispatchEvent(new Event('input', { bubbles: true }));
  if (dispatchChange) el.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('SilkscreenWorkbench padding sync & undo snapshot commits', () => {
  beforeEach(() => {
    document.body.innerHTML = read('../iframe/src/html/silkscreen_workbench.html');

    for (const id of ['silkBoardCanvas', 'silkMarkCanvas', 'silkCustomCanvas', 'silkCompareOrigCanvas', 'silkCompareBinCanvas']) {
      const c = document.getElementById(id);
      if (c) {
        const ctx = makeStub2dContext();
        Object.defineProperty(c, 'getContext', { configurable: true, value: () => ctx });
        if (id === 'silkBoardCanvas') {
          c.setPointerCapture = vi.fn();
          c.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
        }
      }
    }
    const previewWrap = document.getElementById('silkBoardPreviewWrap');
    if (previewWrap) {
      previewWrap.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
    }

    vi.stubGlobal('$', (id) => document.getElementById(id));
    vi.stubGlobal('escapeHtml', (s) => String(s ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;'));
    vi.stubGlobal('Bus', { on: vi.fn(), emit: vi.fn() });
    vi.stubGlobal('PcbCanvasEngine', { create: vi.fn(() => makeFakeBoardEngine()) });
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      disconnect() {}
    });
    vi.stubGlobal('downloadTextBlob', vi.fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  async function mountWorkbench() {
    vi.resetModules();
    const mod = await import('panel:silkscreen-audit');
    mod.state.pcbScene = {
      bbox_mm: [0, 0, 100, 80],
      outline_mm: [[0, 0], [100, 0], [100, 80], [0, 80]],
      layers: [],
    };
    mod.SilkscreenWorkbench.bind();
    mod.SilkscreenWorkbench.open();
    return mod;
  }

  test('synchronizes strip padding and DFM frame padding bidirectionally with matching [0, 20] bounds', async () => {
    const mod = await mountWorkbench();
    const stripPad = document.getElementById('silkStripPadding');
    const dfmPad = document.getElementById('silkDfmFramePaddingMm');

    expect(stripPad.getAttribute('max')).toBe('20');
    expect(stripPad.getAttribute('step')).toBe('0.1');
    expect(dfmPad.getAttribute('max')).toBe('20');
    expect(dfmPad.getAttribute('step')).toBe('0.1');

    // Switch to strip mode
    document.querySelector('#silkModes [data-mode="strip"]').click();

    // Edit strip padding -> updates DFM frame padding
    setInputValue(stripPad, '3.5');
    expect(stripPad.value).toBe('3.5');
    expect(dfmPad.value).toBe('3.5');

    // Values > 20 clamp to 20 in both inputs
    setInputValue(stripPad, '25');
    expect(stripPad.value).toBe('20');
    expect(dfmPad.value).toBe('20');

    // Values < 0 clamp to 0 in both inputs
    setInputValue(dfmPad, '-4');
    expect(dfmPad.value).toBe('0');
    expect(stripPad.value).toBe('0');

    // Edit DFM frame padding -> updates strip padding
    setInputValue(dfmPad, '12.4');
    expect(dfmPad.value).toBe('12.4');
    expect(stripPad.value).toBe('12.4');

    // Undo reverts each committed padding edit in isolation
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmPad.value).toBe('0');
    expect(stripPad.value).toBe('0');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmPad.value).toBe('20');
    expect(stripPad.value).toBe('20');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmPad.value).toBe('3.5');
    expect(stripPad.value).toBe('3.5');
  });

  test('preserves custom strip padding when editing other DFM QC controls and resyncs all 6 DFM inputs on undo/redo', async () => {
    const mod = await mountWorkbench();
    const stripPad = document.getElementById('silkStripPadding');
    const dfmMinStroke = document.getElementById('silkDfmMinStrokeMm');
    const dfmStatutory = document.getElementById('chkSilkDfmStatutory');
    const dfmMinHeight = document.getElementById('silkDfmMinHeightMm');
    const dfmPad = document.getElementById('silkDfmFramePaddingMm');
    const dfmDpi = document.getElementById('silkDfmRasterDpi');
    const dfmMaxPx = document.getElementById('silkDfmRasterMaxPx');

    document.querySelector('#silkModes [data-mode="strip"]').click();

    // Set custom strip padding
    setInputValue(stripPad, '4.2');
    expect(dfmPad.value).toBe('4.2');

    // Edit all other DFM QC controls — none should overwrite custom strip padding
    setInputValue(dfmMinStroke, '0.25');
    setCheckboxValue(dfmStatutory, false);
    setInputValue(dfmMinHeight, '7.5');
    setInputValue(dfmDpi, '1200');
    setInputValue(dfmMaxPx, '1024');

    expect(stripPad.value).toBe('4.2');
    expect(dfmPad.value).toBe('4.2');
    expect(dfmMinStroke.value).toBe('0.25');
    expect(dfmStatutory.checked).toBe(false);
    expect(dfmMinHeight.value).toBe('7.5');
    expect(dfmDpi.value).toBe('1200');
    expect(dfmMaxPx.value).toBe('1024');

    // Undo each DFM edit step-by-step and verify DOM resync
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmMaxPx.value).toBe('2048');
    expect(dfmDpi.value).toBe('1200');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmDpi.value).toBe('600');
    expect(dfmMinHeight.value).toBe('7.5');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmMinHeight.value).toBe('');
    expect(dfmStatutory.checked).toBe(false);

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmStatutory.checked).toBe(true);
    expect(dfmMinStroke.value).toBe('0.25');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(dfmMinStroke.value).toBe('0.15');
    expect(stripPad.value).toBe('4.2');
    expect(dfmPad.value).toBe('4.2');

    // Redo restores DFM values back to DOM
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(dfmMinStroke.value).toBe('0.25');
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(dfmStatutory.checked).toBe(false);
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(dfmMinHeight.value).toBe('7.5');
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(dfmDpi.value).toBe('1200');
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(dfmMaxPx.value).toBe('1024');
  });

  test('isolates single-step undo across parameter edits, project autofill, numeric inputs, and invalid height guard', async () => {
    const mod = await mountWorkbench();
    mod.state.boardSummary = { board_name: 'CTRL-BOARD-V2' };

    // Select board_info_plate mark (has editable params + project autofill)
    mod.SilkscreenWorkbench.selectMark('board_info_plate');
    const getModelInput = () => document.querySelector('#silkParamForm [data-param-key="model"]');
    const initialModel = getModelInput().value;

    // Continuous typing in param input -> single undo step
    setInputValue(getModelInput(), 'REV', { dispatchInput: true, dispatchChange: false });
    setInputValue(getModelInput(), 'REV-A', { dispatchInput: true, dispatchChange: true });
    expect(getModelInput().value).toBe('REV-A');

    // Edit numeric position X with multiple input events -> single undo step
    const posX = document.getElementById('silkPosX');
    const beforeX = posX.value;
    setInputValue(posX, '12', { dispatchInput: true, dispatchChange: false });
    setInputValue(posX, '24.5', { dispatchInput: true, dispatchChange: true });
    expect(posX.value).toBe('24.5');

    // Undo reverts ONLY posX, keeping parameter edit intact (no stale lastCommittedSnap rollback)
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(posX.value).toBe(beforeX);
    expect(getModelInput().value).toBe('REV-A');

    // Project autofill commits its own undo step
    document.getElementById('btnSilkReadProject').click();
    expect(getModelInput().value).toBe('CTRL-BOARD-V2');

    // Undo reverts autofill back to 'REV-A'
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(getModelInput().value).toBe('REV-A');

    // Undo reverts manual param edit back to initialModel
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(getModelInput().value).toBe(initialModel);

    // Invalid height input does not commit an undo step; valid height does
    const heightInput = document.getElementById('silkHeightInput');
    const beforeHeight = heightInput.value;
    setInputValue(heightInput, '999'); // out of range (> 200)
    expect(heightInput.validity.valid).toBe(false);

    // Valid height edit after invalid input commits cleanly
    setInputValue(heightInput, '12', { dispatchInput: true, dispatchChange: false });
    setInputValue(heightInput, '15', { dispatchInput: true, dispatchChange: true });
    expect(heightInput.value).toBe('15');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(heightInput.value).toBe(beforeHeight);
  });

  test('commits undo snapshots on mode switches, exitCustomMode, category exit, and vectorization sliders', async () => {
    const mod = await mountWorkbench();

    // Mode switch single -> custom
    document.querySelector('#silkModes [data-mode="custom"]').click();
    expect(document.querySelector('#silkModes [data-mode="custom"]').getAttribute('aria-pressed')).toBe('true');

    // Vectorization slider continuous input + change commits single step
    const tol = document.getElementById('silkVecTolerance');
    setInputValue(tol, '0.55', { dispatchInput: true, dispatchChange: false });
    setInputValue(tol, '0.72', { dispatchInput: true, dispatchChange: true });
    expect(tol.value).toBe('0.72');
    expect(document.getElementById('silkVecToleranceVal').textContent).toBe('0.72');

    // Exit custom mode via Back to Library button
    document.getElementById('btnSilkBackToLib').click();
    expect(document.querySelector('#silkModes [data-mode="single"]').getAttribute('aria-pressed')).toBe('true');

    // Undo restores custom mode
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(document.querySelector('#silkModes [data-mode="custom"]').getAttribute('aria-pressed')).toBe('true');
    expect(tol.value).toBe('0.72');

    // Undo restores tolerance back to default 0.4
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(Number(tol.value)).toBeCloseTo(0.4, 2);
    expect(document.getElementById('silkVecToleranceVal').textContent).toBe('0.40');

    // Exit custom mode via category tab click commits undo step
    const catTab = document.querySelector('#silkCatTabs [data-cat]:not([data-cat="all"])');
    catTab.click();
    expect(document.querySelector('#silkModes [data-mode="single"]').getAttribute('aria-pressed')).toBe('true');

    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(document.querySelector('#silkModes [data-mode="custom"]').getAttribute('aria-pressed')).toBe('true');
  });

  test('tracks and resyncs #silkPresetSelect across applyPreset, manual strip edits, mode switch, undo, and redo', async () => {
    const mod = await mountWorkbench();
    const presetSelect = document.getElementById('silkPresetSelect');
    const firstPresetOption = Array.from(presetSelect.options).find((o) => o.value);
    expect(firstPresetOption).toBeTruthy();
    const presetId = firstPresetOption.value;

    // Apply preset
    mod.SilkscreenWorkbench.applyPreset(presetId);
    expect(presetSelect.value).toBe(presetId);

    // Manually adding a mark clears activePresetId and #silkPresetSelect
    mod.SilkscreenWorkbench.addMarkToStrip('ce');
    expect(presetSelect.value).toBe('');

    // Undo restores preset selection in DOM
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(presetSelect.value).toBe(presetId);

    // Redo clears it again
    expect(mod.SilkscreenWorkbench.redo()).toBe(true);
    expect(presetSelect.value).toBe('');

    // Undo back to preset, then switch to single mode -> clears preset select
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(presetSelect.value).toBe(presetId);

    document.querySelector('#silkModes [data-mode="single"]').click();
    expect(presetSelect.value).toBe('');

    // Undo mode switch -> restores strip mode and preset select
    expect(mod.SilkscreenWorkbench.undo()).toBe(true);
    expect(document.querySelector('#silkModes [data-mode="strip"]').getAttribute('aria-pressed')).toBe('true');
    expect(presetSelect.value).toBe(presetId);
  });
});

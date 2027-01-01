import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  CanvasScaleController,
  PcbCanvasEngine,
  PcbCanvasField,
  PcbCanvasPalette,
  createThermalCanvas,
  getPhysicsScaleController,
  scalarPlot,
  state,
  updateLegendPointer,
} from 'panel:scale-popover';

afterEach(() => {
  CanvasScaleController.closeAll();
  const phyCtrl = getPhysicsScaleController();
  if (phyCtrl) {
    phyCtrl.reset('drop_mv');
    phyCtrl.reset('j_a_mm2');
    phyCtrl.reset('temp_c');
  }
  document.body.innerHTML = '';
  state.plotRect = null;
  state.analysis = null;
  state.activeMode = 'drop_mv';
  vi.unstubAllGlobals();
});

describe('PcbCanvasPalette scalar palette registry & renderer ramp selection', () => {
  test('exposes physics_heat, viridis, turbo, and grayscale with stable sampler references and CSS gradients', () => {
    const list = PcbCanvasEngine.listScalarPalettes();
    expect(list.map((p) => p.id)).toEqual(['physics_heat', 'viridis', 'turbo', 'grayscale']);

    for (const entry of list) {
      const resolved = PcbCanvasEngine.getScalarPalette(entry.id);
      expect(resolved.sample).toBe(entry.sample);
      const lo = entry.sample(0);
      const hi = entry.sample(1);
      expect(lo).toHaveLength(3);
      expect(hi).toHaveLength(3);
      expect(entry.cssGradient('var(--legend-angle, 90deg)')).toMatch(/^linear-gradient\(var\(--legend-angle, 90deg\), rgb\(/);
    }

    expect(PcbCanvasEngine.getScalarPalette('physics_heat').sample).toBe(PcbCanvasPalette.samplePhysicsHeatRamp);
    expect(PcbCanvasEngine.getScalarPalette('unknown_id').id).toBe('physics_heat');
    expect(PcbCanvasEngine.getScalarPalette('viridis').sample(0)).toEqual([68, 1, 84]);
    expect(PcbCanvasEngine.getScalarPalette('viridis').sample(1)).toEqual([253, 231, 37]);
  });

  test('_buildOverlayOffscreen honors explicit ov.colorRamp for PHYSICS_SCALAR_MODES', () => {
    const engine = PcbCanvasEngine.create();
    engine.setScene({
      bbox_mm: [0, 0, 10, 10],
      layers: [{ name: 'Top' }],
      traces: [],
      pads: [],
      pours: [],
      vias: [],
      components: [],
    });
    const viridis = PcbCanvasEngine.getScalarPalette('viridis');
    const rampSpy = vi.fn((t) => viridis.sample(t));
    const hm = { layer: 'Top', nx: 2, ny: 2, dx_mm: 5, dy_mm: 5, origin_mm: [0, 0] };
    const values = [0, 1, 2, 3];

    const origCreate = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag) => {
      const el = origCreate(tag);
      if (tag === 'canvas') {
        Object.defineProperty(el, 'getContext', {
          value: () => ({
            createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
            putImageData: vi.fn(),
          }),
        });
      }
      return el;
    });

    engine.setHeatmapOverlay({
      hm,
      mode: 'j_a_mm2',
      fieldArr: values,
      vmin: 0,
      vmax: 3,
      unit: 'A/mm²',
      visible: true,
      colorRamp: rampSpy,
    });
    engine._buildOverlayOffscreen();
    expect(rampSpy).toHaveBeenCalled();
  });
});

describe('CanvasScaleController math & validation helpers', () => {
  test('computePercentileBounds clips isolated via singularity', () => {
    const samples = Array.from({ length: 100 }, (_, i) => (i === 99 ? 180 : 10 + i * 0.25));
    const pct = CanvasScaleController.computePercentileBounds(samples, 0.02, 0.98);
    expect(pct).not.toBeNull();
    expect(pct.min).toBeGreaterThanOrEqual(10);
    expect(pct.max).toBeLessThan(40);
  });

  test('computeLogFloor picks smallest positive finite sample or falls back to vmax * 1e-3', () => {
    expect(CanvasScaleController.computeLogFloor([0, NaN, 0, 0.25, 10, 100], 100)).toBe(0.25);
    expect(CanvasScaleController.computeLogFloor([0, 0, 0], 50)).toBeCloseTo(0.05, 8);
    expect(CanvasScaleController.computeLogFloor([100, 100], 100)).toBeCloseTo(0.1, 8);
  });

  test('validateManualBounds rejects Min >= Max, non-numeric, and min/max <= 0 in log mode with Chinese copy', () => {
    const eq = CanvasScaleController.validateManualBounds('10', '10', false);
    expect(eq.ok).toBe(false);
    expect(eq.error).toBe('下限须严格小于上限');
    expect(eq.error).not.toContain('Min < Max');

    expect(CanvasScaleController.validateManualBounds('20', '10', false).ok).toBe(false);
    expect(CanvasScaleController.validateManualBounds('abc', '10', false).ok).toBe(false);
    expect(CanvasScaleController.validateManualBounds('', '10', false).ok).toBe(false);
    expect(CanvasScaleController.validateManualBounds('0', '50', false)).toMatchObject({ ok: true, min: 0, max: 50 });

    const negBoth = CanvasScaleController.validateManualBounds('-5', '0', true);
    expect(negBoth.ok).toBe(false);
    expect(negBoth.error).toContain('大于 0');

    const zeroMin = CanvasScaleController.validateManualBounds('0', '50', true);
    expect(zeroMin.ok).toBe(false);
    expect(zeroMin.error).toContain('大于 0');

    const negMin = CanvasScaleController.validateManualBounds('-1', '50', true);
    expect(negMin.ok).toBe(false);

    expect(CanvasScaleController.validateManualBounds('0.5', '50', true)).toMatchObject({ ok: true, min: 0.5, max: 50, error: '' });
  });

  test('resolveScaleState emits Chinese log badge only when effectiveLog is true and returns logFallbackReason on fallback', () => {
    const baseState = {
      rangeMode: 'auto',
      manualMin: null,
      manualMax: null,
      logScale: true,
      opacity: null,
      paletteId: CanvasScaleController.DEFAULT_PALETTE_ID,
    };

    // Valid positive field starting at 0 -> auto mode uses computeLogFloor and enables effectiveLog
    const posRes = CanvasScaleController.resolveScaleState(baseState, {
      fieldArr: [0, 0.5, 10],
      rawMin: 0,
      rawMax: 10,
      hasData: true,
      defaultOpacity: 0.58,
    });
    expect(posRes.logScale).toBe(true);
    expect(posRes.wantLog).toBe(true);
    expect(posRes.logFallbackReason).toBe('');
    expect(posRes.badgeText).toBe('对数');
    expect(posRes.isCustom).toBe(true);

    // Non-positive field -> linear fallback, no log badge, non-empty fallback reason
    const nonPosRes = CanvasScaleController.resolveScaleState(baseState, {
      fieldArr: [-5, -1, 0],
      rawMin: -5,
      rawMax: 0,
      hasData: true,
      defaultOpacity: 0.58,
    });
    expect(nonPosRes.logScale).toBe(false);
    expect(nonPosRes.wantLog).toBe(true);
    expect(nonPosRes.logFallbackReason).toContain('回退为线性刻度');
    expect(nonPosRes.badgeText).toBe('');
    expect(nonPosRes.isCustom).toBe(false);

    // Manual mode with non-positive lower bound does not silently clamp with computeLogFloor
    const manualNonPos = CanvasScaleController.resolveScaleState(
      { ...baseState, rangeMode: 'manual', manualMin: 0, manualMax: 50 },
      { fieldArr: [0, 1, 50], rawMin: 0, rawMax: 50, hasData: true, defaultOpacity: 0.58 },
    );
    expect(manualNonPos.logScale).toBe(false);
    expect(manualNonPos.vmin).toBe(0);
    expect(manualNonPos.badgeText).toBe('手动');
    expect(manualNonPos.logFallbackReason).toContain('回退为线性刻度');
  });
});

describe('Physics canvas scale popover integration', () => {
  function mountPhysicsDom() {
    document.body.innerHTML =
      '<div id="pcbCanvasToolbar">' +
        '<button id="btnPhyScale" class="btn btn-xs scale-pop-btn" type="button" aria-expanded="false">色阶<span class="scale-pop-badge" hidden></span></button>' +
        '<label id="lblLockTempScale" hidden><input id="chkLockTempScale" type="checkbox" checked /></label>' +
      '</div>' +
      '<span class="legend-bar" id="dropScale">' +
        '<span id="legendMin">0</span>' +
        '<span class="legend-grad"><span id="legendPointer" hidden></span></span>' +
        '<span id="legendMax">0</span>' +
      '</span>';
  }

  test('supports P2-P98, Manual validation, Log floor on vmin=0, opacity, palette, per-mode retention, and Reset', () => {
    mountPhysicsDom();
    const renderSpy = vi.fn();
    vi.stubGlobal('scheduleHeatmapRender', renderSpy);

    const singularityField = Array.from({ length: 100 }, (_, i) => (i === 0 ? 0 : (i === 99 ? 180 : 1 + i * 0.3)));
    const hmTop = {
      layer: 'Top',
      nx: 10,
      ny: 10,
      drop_mv: [0, 2, 5, 10],
      j_a_mm2: singularityField,
      temp_c: [30, 40, 50],
    };
    const hmBot = {
      layer: 'Bottom',
      nx: 10,
      ny: 10,
      temp_c: [25, 85],
    };
    state.analysis = { summary: { net: 'VCC' }, heatmaps: [hmTop, hmBot] };
    state.activeMode = 'j_a_mm2';

    // Default Auto mode
    let plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(0);
    expect(plot.vmax).toBe(180);
    expect(plot.opacity).toBeCloseTo(0.58, 5);
    expect(hmTop.logScale).toBe(false);
    expect(document.getElementById('btnPhyScale').classList.contains('is-active')).toBe(false);

    // Open popover and switch to P2-P98 + Log + Viridis + 80% opacity
    document.getElementById('btnPhyScale').click();
    const pop = document.getElementById('phyScalePopover');
    expect(pop.hidden).toBe(false);
    expect(pop.classList.contains('open')).toBe(true);

    pop.querySelector('[data-scale-range="p98"]').click();
    plot = scalarPlot(hmTop);
    expect(plot.vmax).toBeLessThan(40);
    expect(document.getElementById('btnPhyScale').classList.contains('is-active')).toBe(true);
    expect(document.querySelector('#btnPhyScale .scale-pop-badge').textContent).toBe('P98');

    // Toggle Log scale on Auto mode where raw vmin === 0
    pop.querySelector('[data-scale-range="auto"]').click();
    pop.querySelector('[data-scale-axis="log"]').click();
    plot = scalarPlot(hmTop);
    expect(hmTop.logScale).toBe(true);
    expect(plot.vmin).toBeGreaterThan(0);
    expect(plot.vmin).toBeCloseTo(1.3, 5);
    expect(plot.vmax).toBe(180);
    expect(PcbCanvasField.levelAt(plot.vmin, plot.vmax, hmTop.logScale, 0.5))
      .toBeCloseTo(Math.sqrt(plot.vmin * plot.vmax), 5);

    // Palette updates colorRamp and .legend-grad dynamically
    pop.querySelector('[data-scale-palette="viridis"]').click();
    plot = scalarPlot(hmTop);
    expect(plot.colorRamp).toBe(PcbCanvasEngine.getScalarPalette('viridis').sample);
    const gradStyle = document.querySelector('#dropScale .legend-grad').style.background;
    expect(gradStyle).toContain('rgb(68, 1, 84)');

    // Opacity slider updates opacity
    const slider = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-opacity]'));
    slider.value = '82';
    slider.dispatchEvent(new Event('input', { bubbles: true }));
    plot = scalarPlot(hmTop);
    expect(plot.opacity).toBeCloseTo(0.82, 5);

    // Manual mode with invalid bounds shows inline alert and keeps last valid bounds
    pop.querySelector('[data-scale-range="manual"]').click();
    const minInput = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-min]'));
    const maxInput = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-max]'));
    minInput.value = '5';
    maxInput.value = '40';
    maxInput.dispatchEvent(new Event('input', { bubbles: true }));
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(5);
    expect(plot.vmax).toBe(40);
    expect(document.getElementById('legendMin').textContent).toContain('5');
    expect(document.getElementById('legendMax').textContent).toContain('40');

    // Invalid: Min >= Max
    minInput.value = '50';
    minInput.dispatchEvent(new Event('input', { bubbles: true }));
    const errEl = pop.querySelector('[data-scale-error]');
    expect(errEl.hidden).toBe(false);
    expect(errEl.textContent).toContain('下限须严格小于上限');
    expect(errEl.textContent).not.toContain('Min < Max');
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(5);
    expect(plot.vmax).toBe(40);
    expect(document.querySelector('#btnPhyScale .scale-pop-badge').textContent).toBe('手动·对数');

    // Legend pointer shows overflow when hovered value exceeds manual vmax
    state.plotRect = { engine: { overlay: plot } };
    updateLegendPointer(120);
    const pointer = document.getElementById('legendPointer');
    const dropScale = document.getElementById('dropScale');
    expect(pointer.hidden).toBe(false);
    expect(pointer.style.getPropertyValue('--legend-position')).toBe('100.00%');
    expect(pointer.classList.contains('is-overflow')).toBe(true);
    expect(dropScale.classList.contains('has-overflow')).toBe(true);
    expect(dropScale.dataset.overflow).toContain('40');

    // Switch to temp_c: #chkLockTempScale locks cross-layer bounds in Auto, disabled in Manual
    state.activeMode = 'temp_c';
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(25);
    expect(plot.vmax).toBe(85);
    expect(/** @type {HTMLInputElement} */ (document.getElementById('chkLockTempScale')).disabled).toBe(false);

    // Set manual bounds on temp_c -> disables cross-layer override
    const ctrl = getPhysicsScaleController();
    ctrl.setState('temp_c', { rangeMode: 'manual', manualMin: 35, manualMax: 65 });
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(35);
    expect(plot.vmax).toBe(65);
    expect(/** @type {HTMLInputElement} */ (document.getElementById('chkLockTempScale')).disabled).toBe(true);

    // Switch back to j_a_mm2 -> previous custom settings retained
    state.activeMode = 'j_a_mm2';
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(5);
    expect(plot.vmax).toBe(40);
    expect(plot.opacity).toBeCloseTo(0.82, 5);
    expect(plot.colorRamp).toBe(PcbCanvasEngine.getScalarPalette('viridis').sample);

    // Reset restores global auto range, linear scale, default 0.58 opacity, and physics_heat palette
    pop.querySelector('[data-scale-reset]').click();
    plot = scalarPlot(hmTop);
    expect(plot.vmin).toBe(0);
    expect(plot.vmax).toBe(180);
    expect(hmTop.logScale).toBe(false);
    expect(plot.opacity).toBeCloseTo(0.58, 5);
    expect(plot.colorRamp).toBe(PcbCanvasEngine.getScalarPalette('physics_heat').sample);
    expect(document.getElementById('btnPhyScale').classList.contains('is-active')).toBe(false);
  });

  test('reuses cached percentile/log-floor bounds and performs zero DOM writes on steady-state scalarPlot frames', () => {
    mountPhysicsDom();
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());

    const field = Array.from({ length: 200 }, (_, i) => (i < 10 ? 0 : (i === 199 ? 250 : 0.5 + i * 0.2)));
    const hmTop = {
      layer: 'Top',
      nx: 20,
      ny: 10,
      drop_mv: [0, 1, 2, 3],
      j_a_mm2: field,
      temp_c: [30, 45, 55],
    };
    const hmBot = {
      layer: 'Bottom',
      nx: 20,
      ny: 10,
      temp_c: [25, 90],
    };
    state.analysis = { summary: { net: 'VCC' }, heatmaps: [hmTop, hmBot] };
    state.activeMode = 'j_a_mm2';

    const ctrl = getPhysicsScaleController();
    ctrl.setState('j_a_mm2', { rangeMode: 'p98', logScale: true, paletteId: 'viridis' });

    const sortSpy = vi.spyOn(Float64Array.prototype, 'sort');

    // Cold frame populates caches and synchronizes DOM
    const first = scalarPlot(hmTop);
    expect(sortSpy).toHaveBeenCalledTimes(1);
    expect(hmTop.logScale).toBe(true);
    expect(first.vmin).toBeCloseTo(2.5, 5);

    // Instrument all 9 legend/control DOM write targets
    const lockLbl = document.getElementById('lblLockTempScale');
    const lockEl = /** @type {HTMLInputElement} */ (document.getElementById('chkLockTempScale'));
    const legendMin = document.getElementById('legendMin');
    const legendMax = document.getElementById('legendMax');
    const btn = document.getElementById('btnPhyScale');
    const badge = /** @type {HTMLElement} */ (btn.querySelector('.scale-pop-badge'));
    const grad = /** @type {HTMLElement} */ (document.querySelector('#dropScale .legend-grad'));

    const writes = [];
    const spyProp = (el, prop) => {
      let proto = el;
      let desc = null;
      while (proto && !desc) {
        desc = Object.getOwnPropertyDescriptor(proto, prop);
        proto = Object.getPrototypeOf(proto);
      }
      Object.defineProperty(el, prop, {
        configurable: true,
        get: () => desc.get.call(el),
        set: (val) => {
          writes.push(`${el.id || el.className}.${prop}`);
          desc.set.call(el, val);
        },
      });
    };
    spyProp(lockLbl, 'hidden');
    spyProp(lockEl, 'disabled');
    spyProp(legendMin, 'textContent');
    spyProp(legendMax, 'textContent');
    spyProp(badge, 'textContent');
    spyProp(badge, 'hidden');
    spyProp(grad.style, 'background');
    const toggleSpy = vi.spyOn(btn.classList, 'toggle');
    const setAttrSpy = vi.spyOn(btn, 'setAttribute');

    // Steady-state frames should not re-sort or mutate any DOM property
    for (let i = 0; i < 5; i += 1) {
      const next = scalarPlot(hmTop);
      expect(next.vmin).toBe(first.vmin);
      expect(next.vmax).toBe(first.vmax);
      expect(next.opacity).toBe(first.opacity);
      expect(next.colorRamp).toBe(first.colorRamp);
    }
    expect(sortSpy).toHaveBeenCalledTimes(1);
    expect(writes).toEqual([]);
    expect(toggleSpy).not.toHaveBeenCalled();
    expect(setAttrSpy).not.toHaveBeenCalled();

    // Defensive in-place array resize invalidates cached bounds, percentiles, and log floor
    field.push(0.01);
    const resized = scalarPlot(hmTop);
    expect(sortSpy).toHaveBeenCalledTimes(2);
    expect(resized.vmin).toBeCloseTo(0.01, 5);
  });

  test('updates bounds and DOM accurately across analysis replacement, chkLockTempScale toggle, mode switch, and stitch drawer toggle', () => {
    mountPhysicsDom();
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());

    const hmTop1 = { layer: 'Top', nx: 2, ny: 2, drop_mv: [0, 12], temp_c: [35, 50] };
    const hmBot1 = { layer: 'Bottom', nx: 2, ny: 2, temp_c: [22, 88] };
    state.analysis = { summary: { net: 'VDD' }, heatmaps: [hmTop1, hmBot1] };
    state.activeMode = 'temp_c';

    const lockLbl = document.getElementById('lblLockTempScale');
    const lockEl = /** @type {HTMLInputElement} */ (document.getElementById('chkLockTempScale'));
    const legendMin = document.getElementById('legendMin');
    const legendMax = document.getElementById('legendMax');
    const grad = /** @type {HTMLElement} */ (document.querySelector('#dropScale .legend-grad'));

    // Locked cross-layer temp_c bounds
    let plot = scalarPlot(hmTop1);
    expect(lockLbl.hidden).toBe(false);
    expect(plot.vmin).toBe(22);
    expect(plot.vmax).toBe(88);
    expect(legendMin.textContent).toContain('22');
    expect(legendMax.textContent).toContain('88');
    const physicsGrad = grad.style.background;
    expect(physicsGrad).toContain('linear-gradient');

    // Toggle chkLockTempScale off -> single-layer temp_c bounds
    lockEl.checked = false;
    plot = scalarPlot(hmTop1);
    expect(plot.vmin).toBe(35);
    expect(plot.vmax).toBe(50);
    expect(legendMin.textContent).toContain('35');
    expect(legendMax.textContent).toContain('50');

    // Toggle chkLockTempScale back on -> cross-layer bounds restored
    lockEl.checked = true;
    plot = scalarPlot(hmTop1);
    expect(plot.vmin).toBe(22);
    expect(plot.vmax).toBe(88);

    // Replace state.analysis with a new payload -> recomputes bounds without stale cache
    const hmTop2 = { layer: 'Top', nx: 2, ny: 2, drop_mv: [1, 25], temp_c: [40, 60] };
    const hmBot2 = { layer: 'Bottom', nx: 2, ny: 2, temp_c: [30, 110] };
    state.analysis = { summary: { net: 'VDD' }, heatmaps: [hmTop2, hmBot2] };
    plot = scalarPlot(hmTop2);
    expect(plot.vmin).toBe(30);
    expect(plot.vmax).toBe(110);
    expect(legendMin.textContent).toContain('30');
    expect(legendMax.textContent).toContain('110');

    // Switch activeMode to drop_mv -> hides lock label and updates unit/bounds
    state.activeMode = 'drop_mv';
    plot = scalarPlot(hmTop2);
    expect(lockLbl.hidden).toBe(true);
    expect(plot.vmin).toBe(1);
    expect(plot.vmax).toBe(25);
    expect(legendMin.textContent).toContain('mV');
    expect(legendMax.textContent).toContain('25');

    // Simulate stitch drawer opening (clears gradient and overwrites legend text)
    grad.style.background = '';
    legendMin.textContent = '0 mm';
    legendMax.textContent = '阈值 1.50 mm';
    expect(grad.style.background).toBe('');

    // Closing stitch drawer calls scalarPlot again -> restores exact gradient & numeric bounds
    plot = scalarPlot(hmTop2);
    expect(grad.style.background).toBe(physicsGrad);
    expect(legendMin.textContent).toContain('1');
    expect(legendMin.textContent).toContain('mV');
    expect(legendMax.textContent).toContain('25');
    expect(legendMax.textContent).toContain('mV');
  });

  test('unifies Chinese labels, syncs axis UI and inline notice on linear fallback, and clears notice on recovery/linear/reset', () => {
    mountPhysicsDom();
    const renderSpy = vi.fn();
    vi.stubGlobal('scheduleHeatmapRender', renderSpy);

    const nonPosHm = { layer: 'Top', nx: 2, ny: 2, drop_mv: [0, 0, 0, 0], j_a_mm2: [0, 0, 0, 0], temp_c: [-10, 0] };
    const posHm = { layer: 'Top', nx: 2, ny: 2, drop_mv: [0, 2, 5, 10], j_a_mm2: [0, 1, 2, 3], temp_c: [25, 60] };
    state.analysis = { summary: { net: 'GND' }, heatmaps: [nonPosHm] };
    state.activeMode = 'drop_mv';

    scalarPlot(nonPosHm);
    document.getElementById('btnPhyScale').click();
    const pop = document.getElementById('phyScalePopover');

    // Verify unified Chinese control copy
    expect(pop.querySelector('[data-scale-range="auto"]').textContent).toBe('自动');
    expect(pop.querySelector('[data-scale-range="p98"]').textContent).toBe('P2-P98');
    expect(pop.querySelector('[data-scale-range="manual"]').textContent).toBe('手动');
    expect(pop.querySelector('[data-scale-axis="linear"]').textContent).toBe('线性');
    expect(pop.querySelector('[data-scale-axis="log"]').textContent).toBe('对数');
    const numLabels = Array.from(pop.querySelectorAll('.scale-num-field span')).map((el) => el.textContent);
    expect(numLabels).toEqual(['下限', '上限']);

    const linearBtn = pop.querySelector('[data-scale-axis="linear"]');
    const logBtn = pop.querySelector('[data-scale-axis="log"]');
    const noticeEl = /** @type {HTMLElement} */ (pop.querySelector('[data-scale-notice]'));
    const badge = /** @type {HTMLElement} */ (document.querySelector('#btnPhyScale .scale-pop-badge'));
    expect(noticeEl.getAttribute('role')).toBe('status');
    expect(noticeEl.hidden).toBe(true);

    // Click Log on non-positive field -> falls back to linear, notice visible, Linear stays active, no Log badge
    logBtn.click();
    scalarPlot(nonPosHm);
    expect(nonPosHm.logScale).toBe(false);
    expect(linearBtn.classList.contains('active')).toBe(true);
    expect(linearBtn.getAttribute('aria-pressed')).toBe('true');
    expect(logBtn.classList.contains('active')).toBe(false);
    expect(logBtn.getAttribute('aria-pressed')).toBe('false');
    expect(noticeEl.hidden).toBe(false);
    expect(noticeEl.textContent).toContain('回退为线性刻度');
    expect(badge.hidden).toBe(true);
    expect(badge.textContent).toBe('');
    expect(document.getElementById('btnPhyScale').classList.contains('is-active')).toBe(false);

    // Loading positive field data immediately activates Log and clears notice
    state.analysis = { summary: { net: 'VCC' }, heatmaps: [posHm] };
    scalarPlot(posHm);
    expect(posHm.logScale).toBe(true);
    expect(logBtn.classList.contains('active')).toBe(true);
    expect(logBtn.getAttribute('aria-pressed')).toBe('true');
    expect(linearBtn.classList.contains('active')).toBe(false);
    expect(noticeEl.hidden).toBe(true);
    expect(badge.hidden).toBe(false);
    expect(badge.textContent).toBe('对数');

    // Back to non-positive field -> fallback notice reappears; clicking Linear clears it immediately
    state.analysis = { summary: { net: 'GND' }, heatmaps: [nonPosHm] };
    scalarPlot(nonPosHm);
    expect(noticeEl.hidden).toBe(false);
    linearBtn.click();
    expect(noticeEl.hidden).toBe(true);
    expect(linearBtn.classList.contains('active')).toBe(true);

    // Re-trigger fallback, then click Reset -> clears notice immediately
    logBtn.click();
    scalarPlot(nonPosHm);
    expect(noticeEl.hidden).toBe(false);
    pop.querySelector('[data-scale-reset]').click();
    expect(noticeEl.hidden).toBe(true);
    expect(linearBtn.classList.contains('active')).toBe(true);
  });

  test('blocks manual log toggle when bounds are non-positive without mutating state or emitting change', () => {
    mountPhysicsDom();
    const renderSpy = vi.fn();
    vi.stubGlobal('scheduleHeatmapRender', renderSpy);

    const hm = { layer: 'Top', nx: 2, ny: 2, drop_mv: [0, 5, 10, 20] };
    state.analysis = { summary: { net: 'VCC' }, heatmaps: [hm] };
    state.activeMode = 'drop_mv';

    scalarPlot(hm);
    document.getElementById('btnPhyScale').click();
    const pop = document.getElementById('phyScalePopover');
    const ctrl = getPhysicsScaleController();

    // Switch to manual mode with min=0, max=20 (valid in linear mode)
    pop.querySelector('[data-scale-range="manual"]').click();
    const minInput = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-min]'));
    const maxInput = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-max]'));
    minInput.value = '0';
    maxInput.value = '20';
    maxInput.dispatchEvent(new Event('input', { bubbles: true }));
    scalarPlot(hm);

    renderSpy.mockClear();

    const linearBtn = pop.querySelector('[data-scale-axis="linear"]');
    const logBtn = pop.querySelector('[data-scale-axis="log"]');
    const errEl = /** @type {HTMLElement} */ (pop.querySelector('[data-scale-error]'));
    const badge = /** @type {HTMLElement} */ (document.querySelector('#btnPhyScale .scale-pop-badge'));

    // Attempt to switch to Log while min === 0 -> blocked
    logBtn.click();
    expect(ctrl.getState('drop_mv').logScale).toBe(false);
    expect(renderSpy).not.toHaveBeenCalled();
    expect(errEl.hidden).toBe(false);
    expect(errEl.textContent).toContain('大于 0');
    expect(linearBtn.classList.contains('active')).toBe(true);
    expect(logBtn.classList.contains('active')).toBe(false);
    expect(badge.textContent).toBe('手动');

    // Fix lower bound to positive value, then toggle Log -> succeeds
    minInput.value = '1';
    minInput.dispatchEvent(new Event('input', { bubbles: true }));
    renderSpy.mockClear();
    logBtn.click();
    expect(ctrl.getState('drop_mv').logScale).toBe(true);
    expect(renderSpy).toHaveBeenCalledTimes(1);
    expect(errEl.hidden).toBe(true);
    scalarPlot(hm);
    expect(hm.logScale).toBe(true);
    expect(logBtn.classList.contains('active')).toBe(true);
    expect(badge.textContent).toBe('手动·对数');
  });
});

describe('Thermal canvas scale popover integration', () => {
  test('controls opacity, manual clamping, log pointer, palette, and Reset on thermal canvas', () => {
    document.body.innerHTML =
      '<div class="th-mapbar">' +
        '<label><input id="thTraces" type="checkbox" checked> 布线</label>' +
        '<label><input id="thContours" type="checkbox" checked> 等温线</label>' +
        '<button id="thScaleBtn" class="btn btn-xs scale-pop-btn" type="button" aria-expanded="false">色阶<span class="scale-pop-badge" hidden></span></button>' +
        '<button id="thFit" type="button">适配视图</button>' +
      '</div>' +
      '<div class="th-image"><canvas id="thCanvas" width="300" height="200"></canvas><div id="thTip" hidden></div></div>' +
      '<div id="thFoot">' +
        '<span id="thReadout"></span>' +
        '<span id="thScale" class="legend-bar" hidden>' +
          '<span id="thScaleMin"></span>' +
          '<span class="legend-grad"><span id="thPointer" hidden></span></span>' +
          '<span id="thScaleMax"></span>' +
        '</span>' +
      '</div>';

    const canvas = document.getElementById('thCanvas');
    Object.defineProperty(canvas, 'offsetParent', { value: document.body, configurable: true });
    Object.defineProperty(canvas, 'clientWidth', { value: 300, configurable: true });
    Object.defineProperty(canvas, 'clientHeight', { value: 200, configurable: true });

    let lastOverlayPlot = null;
    const fakeEngine = {
      viewport: { width: 300, height: 200, dpr: 1 },
      cam: { isFitted: false },
      setLayerColors: vi.fn(),
      setViewOptions: vi.fn(),
      _matchLayer: () => true,
      getComponentHitboxes: () => [],
      isPointOnBoard: () => false,
      screenToWorld: () => [0, 0],
    };
    vi.stubGlobal('getPcbCanvasEngine', () => fakeEngine);
    vi.stubGlobal('bindPcbViewport', vi.fn());
    vi.stubGlobal('renderPcbViewport', (_c, opts) => {
      lastOverlayPlot = opts.plot;
      return { engine: fakeEngine };
    });

    const thermal = createThermalCanvas(vi.fn(), { severity: () => 'ok' });
    const board = { layers: [{ name: 'Top' }], bbox_mm: [0, 0, 20, 20] };
    const data = {
      nx: 4,
      ny: 4,
      dx_mm: 5,
      origin_mm: [0, 0],
      min_temp_c: 25,
      peak_temp_c: 100,
      devices: [],
      fields: [{ layer: 'Top', temp_c: [25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 100] }],
    };

    thermal.update(board, data, 0, [], null);
    expect(lastOverlayPlot.vmin).toBe(25);
    expect(lastOverlayPlot.vmax).toBe(100);
    expect(lastOverlayPlot.opacity).toBeCloseTo(0.78, 5);
    expect(document.getElementById('thScaleMin').textContent).toBe('25.0 °C');
    expect(document.getElementById('thScaleMax').textContent).toBe('100.0 °C');

    // Open thermal scale popover, change opacity, manual bounds, log scale, and Turbo palette
    document.getElementById('thScaleBtn').click();
    const pop = document.getElementById('thScalePopover');
    expect(pop.hidden).toBe(false);

    const slider = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-opacity]'));
    slider.value = '45';
    slider.dispatchEvent(new Event('input', { bubbles: true }));
    expect(lastOverlayPlot.opacity).toBeCloseTo(0.45, 5);

    pop.querySelector('[data-scale-range="manual"]').click();
    const minIn = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-min]'));
    const maxIn = /** @type {HTMLInputElement} */ (pop.querySelector('[data-scale-max]'));
    minIn.value = '10';
    maxIn.value = '1000';
    maxIn.dispatchEvent(new Event('input', { bubbles: true }));
    pop.querySelector('[data-scale-axis="log"]').click();
    pop.querySelector('[data-scale-palette="turbo"]').click();

    expect(lastOverlayPlot.vmin).toBe(10);
    expect(lastOverlayPlot.vmax).toBe(1000);
    expect(lastOverlayPlot.hm.logScale).toBe(true);
    expect(lastOverlayPlot.colorRamp).toBe(PcbCanvasEngine.getScalarPalette('turbo').sample);
    expect(document.getElementById('thScaleMin').textContent).toBe('10.0 °C');
    expect(document.getElementById('thScaleMax').textContent).toBe('1000.0 °C');
    expect(document.querySelector('#thScale .legend-grad').style.background).toContain('rgb(48, 18, 59)');

    // Log-scale pointer at geometric mean sqrt(10 * 1000) = 100 -> 50.00%
    thermal.setHoverTemp(100);
    expect(document.getElementById('thPointer').style.getPropertyValue('--legend-position')).toBe('50.00%');
    expect(document.getElementById('thPointer').classList.contains('is-overflow')).toBe(false);

    // Overflow above clamped vmax -> 100.00% + overflow class
    thermal.setHoverTemp(1200);
    expect(document.getElementById('thPointer').style.getPropertyValue('--legend-position')).toBe('100.00%');
    expect(document.getElementById('thPointer').classList.contains('is-overflow')).toBe(true);
    expect(document.getElementById('thScale').classList.contains('has-overflow')).toBe(true);

    // Reset restores Auto range, linear scale, default 0.78 opacity, and physics_heat palette
    pop.querySelector('[data-scale-reset]').click();
    expect(lastOverlayPlot.vmin).toBe(25);
    expect(lastOverlayPlot.vmax).toBe(100);
    expect(lastOverlayPlot.hm.logScale).toBe(false);
    expect(lastOverlayPlot.opacity).toBeCloseTo(0.78, 5);
    expect(lastOverlayPlot.colorRamp).toBe(PcbCanvasEngine.getScalarPalette('physics_heat').sample);
  });
});

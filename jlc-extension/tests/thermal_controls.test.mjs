import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  applyIntentResponseToState,
  buildIntentPayloadForSave,
  devicePowerOrigin,
  getActiveBoundaryOverrides,
  mocks,
  PhysicsHeatmapOverlays,
  renderRoleEditor,
  saveIntentToBridge,
  state,
  ThermalStudy,
} from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';
import physics from '../iframe/src/html/ws_physics.html?raw';

const find = selector => document.querySelector(selector);
const savedRenderIntentDrawer = mocks.renderIntentDrawer;
const savedRenderDevicePowerEditor = mocks.renderDevicePowerEditor;

beforeEach(() => {
  document.body.innerHTML = '';
  mocks.renderIntentDrawer = savedRenderIntentDrawer;
  mocks.renderDevicePowerEditor = savedRenderDevicePowerEditor;
  Object.assign(state, {
    boardToken: null,
    boardDirty: false,
    boardSummary: null,
    analysis: null,
    thermalUnavailableReason: '',
    rails: [],
    railRolesByNet: {},
    devicePowers: [],
    intentData: null,
    intentDirty: false,
    paramsEditedSinceSolve: false,
    showHeatmapOverlay: false,
    highlightFilters: {},
  });
});

afterEach(() => {
  mocks.renderIntentDrawer = savedRenderIntentDrawer;
  mocks.renderDevicePowerEditor = savedRenderDevicePowerEditor;
});

describe('thermal transient mode, waveforms, and scrubber', () => {
  function makeTransientResponse(boardToken, req) {
    const snaps = [
      {
        time_s: 0.0,
        peak_temp_c: 25.0,
        min_temp_c: 25.0,
        mean_temp_c: 25.0,
        total_power_w: 0.0,
        fields: [{ layer: 'Top', temp_c: [25.0, 25.0, 25.0, 25.0] }],
      },
      {
        time_s: 0.06,
        peak_temp_c: 68.4,
        min_temp_c: 25.8,
        mean_temp_c: 41.2,
        total_power_w: 2.0,
        fields: [{ layer: 'Top', temp_c: [26.0, 52.0, 68.4, 34.0] }],
      },
      {
        time_s: 0.2,
        peak_temp_c: 44.1,
        min_temp_c: 26.5,
        mean_temp_c: 34.0,
        total_power_w: 0.0,
        fields: [{ layer: 'Top', temp_c: [27.0, 38.0, 44.1, 31.0] }],
      },
    ];
    return {
      ok: true,
      board_token: boardToken,
      mode: 'transient',
      ambient_temp_c: req.ambient_temp_c,
      dx_mm: req.dx_mm,
      nx: 2,
      ny: 2,
      origin_mm: [0, 0],
      peak_temp_c: 68.4,
      min_temp_c: 25.0,
      boundary_converged: true,
      feedback_converged: true,
      heat_balance_error_w: 1e-6,
      heat_balance_ok: true,
      total_thermal_power_w: 1.0,
      thermal_stage: 'full',
      resistance_pending: false,
      fields: snaps[2].fields,
      devices: [
        {
          refdes: 'U4',
          power_w: req.devices[0].dissipation_w,
          board_temp_c: 68.4,
          junction_temp_c: 132.5,
          final_board_temp_c: 44.1,
          final_junction_temp_c: 58.0,
          peak_board_temp_c: 68.4,
          peak_junction_temp_c: 132.5,
          tj_max_c: 125.0,
          margin_c: -7.5,
          worst_margin_c: -7.5,
          over_temp: true,
          t_reach_tj_max_s: 0.042,
          rating_violations: ['结温超限'],
          review_reasons: [],
          rating_source: 'datasheet',
          thermal_source: 'datasheet_catalog',
        },
      ],
      transient: {
        duration_s: req.transient?.duration_s ?? 0.2,
        n_steps: req.transient?.n_steps ?? 40,
        time_grid_mode: 'piecewise_uniform',
        initial_state: req.transient?.initial_state ?? 'ambient',
        times_s: [0.0, 0.02, 0.042, 0.06, 0.12, 0.2],
        peak_temp_c: [25.0, 42.0, 60.5, 68.4, 53.0, 44.1],
        peak_temp_rise_c: [0.0, 17.0, 35.5, 43.4, 28.0, 19.1],
        mean_temp_c: [25.0, 30.0, 37.0, 41.2, 36.5, 34.0],
        total_power_w: [0.0, 2.0, 2.0, 2.0, 0.0, 0.0],
        storage_heat_w: [0.0, 1.9, 1.7, 1.5, -0.4, -0.2],
        heat_balance_error_w: [0.0, 1e-6, 1e-6, 1e-6, 1e-6, 1e-6],
        boundary_converged: [true, true, true, true, true, true],
        all_steps_converged: true,
        all_steps_balanced: true,
        max_heat_balance_error_w: 1e-6,
        total_heat_capacity_j_per_k: 12.4,
        preconditioner_builds: 2,
        device_junction_temps_c: { U4: [25.0, 92.0, 125.0, 132.5, 76.0, 58.0] },
        device_board_temps_c: { U4: [25.0, 42.0, 60.5, 68.4, 53.0, 44.1] },
        device_powers_w: { U4: [0.0, 2.0, 2.0, 2.0, 0.0, 0.0] },
        device_peak_junction_temp_c: { U4: 132.5 },
        device_peak_board_temp_c: { U4: 68.4 },
        device_worst_margin_c: { U4: -7.5 },
        device_t_reach_tj_max_s: { U4: 0.042 },
        snapshot_scale_min_c: 25.0,
        snapshot_scale_max_c: 68.4,
        snapshots: snaps,
      },
    };
  }

  async function setupTransientHarness(boardToken) {
    document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
      '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
      '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
    Object.assign(state, { boardToken, boardDirty: false, devicePowers: [{ refdes: 'U4', dissipation_w: '1.0' }] });
    vi.stubGlobal('Bus', { on: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('boardSceneKey', v => v);
    const component = { ref: 'U4', value: 'LDO', role: 'ldo', family: 'SOT23' };
    vi.stubGlobal('ensureBoardScene', async () => ({ components: [component], layers: [{ name: 'Top' }], pads: [] }));

    const canvasUpdates = [];
    vi.stubGlobal('createThermalCanvas', () => ({
      fit: vi.fn(),
      update: vi.fn((board, data, side, items, ref, opts) => {
        canvasUpdates.push({ board, data, side, items, ref, opts });
      }),
    }));

    const calls = [];
    vi.stubGlobal('bridgeRequest', async (_, _method, data) => {
      if (data.catalog) return { ok: true, board_token: boardToken, components: [component], packages: [] };
      calls.push(data);
      if (data.mode === 'transient') {
        return makeTransientResponse(boardToken, data);
      }
      return {
        ok: true,
        board_token: boardToken,
        ambient_temp_c: data.ambient_temp_c,
        dx_mm: data.dx_mm,
        peak_temp_c: 50.0,
        min_temp_c: 25.0,
        boundary_converged: true,
        feedback_converged: true,
        heat_balance_error_w: 0,
        total_thermal_power_w: data.devices[0].dissipation_w,
        fields: [{ layer: 'Top', temp_c: [25, 35, 50, 30] }],
        devices: [{
          refdes: 'U4',
          power_w: data.devices[0].dissipation_w,
          board_temp_c: 50.0,
          junction_temp_c: 75.0,
          margin_c: 50.0,
          tj_max_c: 125.0,
          theta_ja_self_c_per_w: 24,
          theta_ja_effective_c_per_w: 25,
          cross_heating_rise_c: 0,
          rating_violations: [],
          review_reasons: [],
          rating_source: 'datasheet',
          thermal_source: 'datasheet_catalog',
        }],
      };
    });

    ThermalStudy.init();
    find('#btnThermal').click();
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    return { calls, canvasUpdates };
  }

  test('steady mode omits transient keys; switching to transient mode enables presets, waveforms, T(t) chart, and locked-scale scrubber', async () => {
    const { calls, canvasUpdates } = await setupTransientHarness('board-tr-1');

    expect(find('#thMode').value).toBe('steady');
    expect(find('#thTransientBar').hidden).toBe(true);
    expect(find('#thScrubberBar').hidden).toBe(true);
    expect(calls[0]).not.toHaveProperty('mode');
    expect(calls[0]).not.toHaveProperty('transient');

    vi.useFakeTimers();
    try {
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      expect(find('#thTransientBar').hidden).toBe(false);
      expect(find('#thTabTransient').hidden).toBe(false);

      find('#thTransientPreset').value = 'pulse_50ms';
      find('#thTransientPreset').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);
    } finally {
      vi.useRealTimers();
    }

    expect(calls.length).toBeGreaterThanOrEqual(2);
    const trReq = calls.at(-1);
    expect(trReq.mode).toBe('transient');
    expect(trReq.mesh_check).toBe(false);
    expect(trReq.transient).toMatchObject({
      duration_s: 0.2,
      n_steps: 40,
      initial_state: 'ambient',
      max_snapshots: 8,
      time_grid_mode: 'piecewise_uniform',
    });
    expect(trReq.devices[0].waveform).toMatchObject({
      kind: 'pulse',
      t_start_s: 0.01,
      pulse_width_s: 0.05,
      scale: 2.0,
      idle_scale: 0.0,
    });

    const svg = find('#thTable svg.th-transient-svg');
    expect(svg).toBeTruthy();
    expect(svg.innerHTML).toContain('Tj,max 125°C');
    expect(svg.querySelectorAll('circle').length).toBeGreaterThanOrEqual(1);
    expect(find('#thDevice').textContent).toContain('到达 Tj,max 时间');
    expect(find('#thDevice').textContent).toContain('42.00 ms');

    expect(find('#thScrubberBar').hidden).toBe(false);
    const range = find('#thScrubRange');
    expect(range.max).toBe('2');
    expect(range.value).toBe('2');
    expect(find('#thScrubTime').textContent).toContain('帧 3/3');

    canvasUpdates.length = 0;
    range.value = '1';
    range.dispatchEvent(new window.Event('input', { bubbles: true }));
    expect(find('#thScrubTime').textContent).toContain('60.00 ms');
    expect(find('#thScrubTime').textContent).toContain('帧 2/3');
    await vi.waitFor(() => expect(canvasUpdates.length).toBeGreaterThanOrEqual(1));
    const snapUpdate = canvasUpdates.at(-1).data;
    expect(snapUpdate.peak_temp_c).toBe(68.4);
    expect(snapUpdate._locked_scale_min_c).toBe(25.0);
    expect(snapUpdate._locked_scale_max_c).toBe(68.4);

    canvasUpdates.length = 0;
    find('#thScrubLockScale').checked = false;
    find('#thScrubLockScale').dispatchEvent(new window.Event('change', { bubbles: true }));
    expect(canvasUpdates.at(-1).data._locked_scale_min_c).toBeUndefined();
  });

  test('per-device waveform and explicit 0.0 J/K junction capacitance override propagate into transient request', async () => {
    const { calls } = await setupTransientHarness('board-tr-2');

    vi.useFakeTimers();
    try {
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const wfKind = find('[data-wf="kind"]');
      wfKind.value = 'duty_cycle';
      wfKind.dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const cthInput = find('[data-spec="junction_capacitance_j_per_k"]');
      cthInput.value = '0';
      cthInput.dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);
    } finally {
      vi.useRealTimers();
    }

    const lastReq = calls.at(-1);
    expect(lastReq.mode).toBe('transient');
    expect(lastReq.devices[0].waveform).toMatchObject({
      kind: 'duty_cycle',
      period_s: 1.0,
      duty_cycle: 0.2,
    });
    expect(lastReq.devices[0].junction_capacitance_j_per_k).toBe(0);
  });

  test('rapid thScrubRange input coalesces via rAF with scrubbing=true, patches playhead in place, and settles on release/idle/change', async () => {
    const { canvasUpdates } = await setupTransientHarness('board-tr-scrub-1');

    const rafQueue = new Map();
    let nextRafId = 1;
    const origRaf = window.requestAnimationFrame;
    const origCaf = window.cancelAnimationFrame;
    const rafMock = vi.fn(cb => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    });
    const cafMock = vi.fn(id => {
      rafQueue.delete(id);
    });
    const flushRaf = () => {
      const entries = [...rafQueue.entries()];
      rafQueue.clear();
      for (const [, cb] of entries) cb(performance.now());
    };

    vi.useFakeTimers();
    vi.stubGlobal('requestAnimationFrame', rafMock);
    vi.stubGlobal('cancelAnimationFrame', cafMock);
    try {
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const tableEl = find('#thTable');
      const svgBefore = find('#thTable svg.th-transient-svg');
      const cursorBefore = svgBefore?.querySelector('.th-transient-cursor');
      expect(svgBefore).toBeTruthy();
      expect(cursorBefore).toBeTruthy();

      const range = find('#thScrubRange');
      canvasUpdates.length = 0;
      rafMock.mockClear();

      // Spy on innerHTML setter on #thTable to ensure no full rebuild happens during scrubbing
      const protoDesc = Object.getOwnPropertyDescriptor(window.Element.prototype, 'innerHTML');
      let innerHtmlWrites = 0;
      Object.defineProperty(tableEl, 'innerHTML', {
        configurable: true,
        get() { return protoDesc.get.call(this); },
        set(val) {
          innerHtmlWrites += 1;
          protoDesc.set.call(this, val);
        },
      });

      try {
        // Rapid drag burst within a single frame
        for (const idx of ['0', '1', '2', '0', '1']) {
          range.value = idx;
          range.dispatchEvent(new window.Event('input', { bubbles: true }));
        }
        // syncScrubberUI() updates immediately on pointer input
        expect(find('#thScrubTime').textContent).toContain('60.00 ms');
        expect(find('#thScrubTime').textContent).toContain('帧 2/3');
        // At most one rAF queued, zero synchronous canvas updates yet
        expect(rafMock).toHaveBeenCalledTimes(1);
        expect(canvasUpdates).toHaveLength(0);

        // Flush the animation frame -> single scrubbing=true update + in-place playhead move
        flushRaf();
        expect(canvasUpdates).toHaveLength(1);
        expect(canvasUpdates[0].opts).toEqual({ scrubbing: true });
        expect(canvasUpdates[0].data.peak_temp_c).toBe(68.4);
        expect(innerHtmlWrites).toBe(0);
        expect(find('#thTable svg.th-transient-svg')).toBe(svgBefore);
        expect(svgBefore.querySelector('.th-transient-cursor')).toBe(cursorBefore);
        // t = 0.06 in [0, 0.2], plotLeft = 48, plotWidth = 564 -> 48 + 0.3 * 564 = 217.2
        expect(cursorBefore.getAttribute('x1')).toBe('217.2');
        expect(cursorBefore.getAttribute('x2')).toBe('217.2');

        // Releasing pointer settles to full 768px resolution (scrubbing: false)
        canvasUpdates.length = 0;
        range.dispatchEvent(new window.Event('pointerup', { bubbles: true }));
        expect(canvasUpdates).toHaveLength(1);
        expect(canvasUpdates[0].opts).toEqual({ scrubbing: false });
        expect(innerHtmlWrites).toBe(0);
        expect(find('#thTable svg.th-transient-svg')).toBe(svgBefore);

        // Subsequent browser 'change' event for the same already-settled index does not duplicate redraw
        range.dispatchEvent(new window.Event('change', { bubbles: true }));
        expect(canvasUpdates).toHaveLength(1);

        // Idle debounce timeout after final input triggers settled full-res redraw
        canvasUpdates.length = 0;
        range.value = '0';
        range.dispatchEvent(new window.Event('input', { bubbles: true }));
        flushRaf();
        expect(canvasUpdates).toHaveLength(1);
        expect(canvasUpdates[0].opts).toEqual({ scrubbing: true });
        expect(cursorBefore.getAttribute('x1')).toBe('48.0');
        expect(cursorBefore.getAttribute('x2')).toBe('48.0');

        await vi.advanceTimersByTimeAsync(200);
        expect(canvasUpdates).toHaveLength(2);
        expect(canvasUpdates[1].opts).toEqual({ scrubbing: false });
        expect(canvasUpdates[1].data.peak_temp_c).toBe(25.0);
        expect(innerHtmlWrites).toBe(0);

        // Slider 'change' cancels pending rAF and settles immediately
        canvasUpdates.length = 0;
        range.value = '2';
        range.dispatchEvent(new window.Event('input', { bubbles: true }));
        expect(rafQueue.size).toBe(1);
        range.dispatchEvent(new window.Event('change', { bubbles: true }));
        expect(rafQueue.size).toBe(0);
        expect(canvasUpdates).toHaveLength(1);
        expect(canvasUpdates[0].opts).toEqual({ scrubbing: false });
        expect(canvasUpdates[0].data.peak_temp_c).toBe(44.1);
        expect(cursorBefore.getAttribute('x1')).toBe('612.0');
        expect(cursorBefore.getAttribute('x2')).toBe('612.0');
        expect(innerHtmlWrites).toBe(0);
      } finally {
        delete tableEl.innerHTML;
      }
    } finally {
      vi.stubGlobal('requestAnimationFrame', origRaf);
      vi.stubGlobal('cancelAnimationFrame', origCaf);
      vi.useRealTimers();
    }
  });

  test('playback stop settles canvas, SVG click scrubs in place, missing SVG falls back to rank(), and mode switch / pagehide cancel timers', async () => {
    const { canvasUpdates } = await setupTransientHarness('board-tr-scrub-2');

    const rafQueue = new Map();
    let nextRafId = 1;
    const origRaf = window.requestAnimationFrame;
    const origCaf = window.cancelAnimationFrame;
    vi.useFakeTimers();
    vi.stubGlobal('requestAnimationFrame', vi.fn(cb => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    }));
    vi.stubGlobal('cancelAnimationFrame', vi.fn(id => {
      rafQueue.delete(id);
    }));
    try {
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const svgBefore = find('#thTable svg.th-transient-svg');
      const cursorBefore = svgBefore?.querySelector('.th-transient-cursor');
      expect(svgBefore).toBeTruthy();
      expect(cursorBefore).toBeTruthy();

      // 1. Playback loop + pause leaves canvas in settled full-res state
      const playBtn = find('#thScrubPlay');
      canvasUpdates.length = 0;
      playBtn.click();
      expect(playBtn.getAttribute('aria-pressed')).toBe('true');
      await vi.advanceTimersByTimeAsync(450);
      expect(canvasUpdates.length).toBeGreaterThanOrEqual(1);
      expect(canvasUpdates.at(-1).opts).toEqual({ scrubbing: false });

      canvasUpdates.length = 0;
      playBtn.click(); // pause -> stopScrubPlay()
      expect(playBtn.getAttribute('aria-pressed')).toBe('false');
      expect(canvasUpdates).toHaveLength(1);
      expect(canvasUpdates[0].opts).toEqual({ scrubbing: false });
      expect(find('#thTable svg.th-transient-svg')).toBe(svgBefore);

      // 2. Click on transient SVG jumps to snapshot at full resolution and updates playhead in place
      canvasUpdates.length = 0;
      svgBefore.getBoundingClientRect = () => ({ left: 0, width: 640, top: 0, height: 136, right: 640, bottom: 136 });
      svgBefore.dispatchEvent(new window.MouseEvent('click', { bubbles: true, clientX: 217 }));
      expect(canvasUpdates).toHaveLength(1);
      expect(canvasUpdates[0].opts).toEqual({ scrubbing: false });
      expect(canvasUpdates[0].data.peak_temp_c).toBe(68.4);
      expect(find('#thTable svg.th-transient-svg')).toBe(svgBefore);
      expect(cursorBefore.getAttribute('x1')).toBe('217.2');

      // 3. Fallback to full rank() when transient SVG is missing
      find('#thTable').innerHTML = '';
      const range = find('#thScrubRange');
      range.value = '0';
      range.dispatchEvent(new window.Event('change', { bubbles: true }));
      const rebuiltSvg = find('#thTable svg.th-transient-svg');
      expect(rebuiltSvg).toBeTruthy();
      expect(rebuiltSvg).not.toBe(svgBefore);
      expect(rebuiltSvg.querySelector('.th-transient-cursor')?.getAttribute('x1')).toBe('48.0');

      // 4. Mode switch cancels pending scrub rAF and settle timer
      canvasUpdates.length = 0;
      range.value = '1';
      range.dispatchEvent(new window.Event('input', { bubbles: true }));
      expect(rafQueue.size).toBe(1);
      find('#thMode').value = 'steady';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      expect(rafQueue.size).toBe(0);

      // 5. pagehide cancels pending scrub rAF and settle timer without throwing
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);
      canvasUpdates.length = 0;
      range.value = '1';
      range.dispatchEvent(new window.Event('input', { bubbles: true }));
      expect(rafQueue.size).toBe(1);
      window.dispatchEvent(new window.Event('pagehide'));
      expect(rafQueue.size).toBe(0);
      await vi.advanceTimersByTimeAsync(300);
      expect(canvasUpdates).toHaveLength(0);
    } finally {
      vi.stubGlobal('requestAnimationFrame', origRaf);
      vi.stubGlobal('cancelAnimationFrame', origCaf);
      vi.useRealTimers();
    }
  });

  test('pad_heat_only preserves waveforms and presets/custom selections propagate transient.waveform and joule_waveform when DC Joule is active', async () => {
    const { calls } = await setupTransientHarness('board-tr-3');

    vi.useFakeTimers();
    try {
      // Enable pad_heat_only on U4 and enable DC Joule heating
      const padOnly = find('[data-spec="pad_heat_only"]');
      expect(padOnly).toBeTruthy();
      padOnly.checked = true;
      padOnly.dispatchEvent(new window.Event('change', { bubbles: true }));

      const jouleCb = find('#thJoule');
      expect(jouleCb).toBeTruthy();
      jouleCb.checked = true;
      jouleCb.dispatchEvent(new window.Event('change', { bubbles: true }));
      const curInput = find('[data-rail-current="VCC"]');
      expect(curInput).toBeTruthy();
      curInput.value = '5';
      curInput.dispatchEvent(new window.Event('change', { bubbles: true }));

      // Switch to transient mode and apply cooldown preset
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      find('#thTransientPreset').value = 'cooldown';
      find('#thTransientPreset').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const cooldownReq = calls.at(-1);
      expect(cooldownReq.joule).toBe(true);
      expect(cooldownReq.devices[0].pad_heat_only).toBe(true);
      expect(cooldownReq.devices[0].waveform).toMatchObject({
        kind: 'cooldown',
        t_off_s: 0.0,
        scale: 1.0,
        idle_scale: 0.0,
      });
      expect(cooldownReq.transient.waveform).toMatchObject({
        kind: 'cooldown',
        t_off_s: 0.0,
        scale: 1.0,
        idle_scale: 0.0,
      });
      expect(cooldownReq.transient.joule_waveform).toMatchObject({
        kind: 'cooldown',
        t_off_s: 0.0,
        scale: 1.0,
        idle_scale: 0.0,
      });

      // Apply pulse_50ms preset
      find('#thTransientPreset').value = 'pulse_50ms';
      find('#thTransientPreset').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const pulseReq = calls.at(-1);
      expect(pulseReq.transient.waveform).toMatchObject({
        kind: 'pulse',
        t_start_s: 0.01,
        pulse_width_s: 0.05,
        scale: 2.0,
        idle_scale: 0.0,
      });
      expect(pulseReq.transient.joule_waveform).toMatchObject({
        kind: 'pulse',
        t_start_s: 0.01,
        pulse_width_s: 0.05,
        scale: 2.0,
        idle_scale: 0.0,
      });

      // Custom per-device waveform edit propagates to joule_waveform instead of stale preset
      const wfKind = find('[data-wf="kind"]');
      wfKind.value = 'duty_cycle';
      wfKind.dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);

      const customReq = calls.at(-1);
      expect(customReq.transient.joule_waveform).toMatchObject({
        kind: 'duty_cycle',
        period_s: 1.0,
        duty_cycle: 0.2,
      });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('thermal inputs, role editor, and ROI overlay', () => {
  const edit = (selector, value) => {
    const field = find(selector);
    field.value = String(value);
    field.dispatchEvent(new Event('input', { bubbles: true }));
    field.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const spec = (key, value) => edit('[data-spec="' + key + '"]', value);
  const demo = [
    {
      ref: 'U1', value: 'STM32F103', role: 'mcu', current_model: 'load', operating_voltage_v: 3.3,
      estimated_dissipation_w: 0.0132,
    },
    {
      ref: 'LDO1', value: 'ME6211', role: 'ldo', current_model: 'ldo', vin_v: 5, vout_v: 3.3, iq_a: 0.00004,
      estimated_dissipation_w: 0.007,
    },
  ].map(row => ({
    ...row,
    operating_current_a: 0.004,
    auto_enable_heat: true,
    is_heat_candidate: true,
    status: { verification_status: 'unverified' },
    power_source: 'assumed_scenario',
    power_basis: '教学示例负载 4 mA',
    power_confidence: 'low',
  }));

  function setupInputs(token, devices = []) {
    document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="3V3">' +
      '<input id="inputCurrent" value="0.5"><input id="inputVoltage" value="3.3">' +
      '<input id="phyAdvAmbientTempC" value="25"><span id="ctxConditionsChip"></span>' +
      '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
    Object.assign(state, {
      boardToken: token,
      boardDirty: false,
      boardSummary: null,
      railRolesByNet: {},
      rails: [{ net: '3V3', max_current_a: 0.5, stress_current_a: 0.5, suggested_current_a: 0.004 }],
      devicePowers: [],
      intentData: null,
      intentDirty: false,
      paramsEditedSinceSolve: false,
    });
    vi.stubGlobal('updateIntentToggleLabel', vi.fn());
    mocks.renderIntentDrawer = vi.fn();
    mocks.renderDevicePowerEditor = vi.fn();
    vi.stubGlobal('Bus', { on: vi.fn() });
    vi.stubGlobal('AppStore', { get: () => ({ conditions: {} }) });
    vi.stubGlobal('EDS', { formatConditionsChip: () => '25 °C' });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());
    vi.stubGlobal('boardSceneKey', key => key);
    vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
    applyIntentResponseToState({ intent: { devices, rails: state.rails } });
  }

  async function openInputs(token, components, { layers = 2, devices = [] } = {}) {
    setupInputs(token, devices);
    const calls = [];
    vi.stubGlobal('ensureBoardScene', async () => ({
      components,
      pads: [],
      layers: Array.from({ length: layers }, (_, i) => ({ name: i ? 'Inner' + i : 'Top' })),
    }));
    vi.stubGlobal('bridgeRequest', async (_, _method, body, options) => {
      const base = { ok: true, board_token: token };
      if (body.catalog) return { ...base, components, packages: [] };
      calls.push({ body, options });
      if (body.stage === 'resistance') return new Promise(() => {});
      const forced = body.convection === 'forced';
      const peak = body.ambient_temp_c + (forced ? 0.8 : 1.3);
      return {
        ...base,
        fields: [{}],
        ambient_temp_c: body.ambient_temp_c,
        peak_temp_c: peak,
        device_power_w: body.devices.reduce((w, d) => w + d.dissipation_w, 0) - (forced ? 1e-12 : 0),
        feedback_converged: true,
        boundary_converged: true,
        heat_balance_ok: true,
        heat_balance_error_w: 0,
        dx_mm: body.dx_mm,
        solver_nodes: layers === 12 ? 644000 : 5000,
        estimated_workspace_mib: 450,
        devices: body.devices.map(row => ({
          ...row,
          power_w: row.dissipation_w,
          board_temp_c: peak - 0.1,
          temperature_kind: 'board_only',
          heat_source_kind: 'component_area',
          tj_max_c: 85,
          margin_c: 75,
          junction_temp_c: null,
          rating_violations: [],
          review_reasons: [],
          ...(layers === 12 ? {} : { theta_ja_self_c_per_w: 60, theta_ja_effective_c_per_w: 70, cross_heating_rise_c: 0 }),
        })),
      };
    });
    ThermalStudy.init();
    find('#btnThermal').click();
    await vi.waitFor(() => expect(find('[data-spec="dissipation_w"]')).toBeTruthy());
    if (find('#thAutoSolve').checked) find('#thAutoSolve').click();
    return calls;
  }

  const solve = async () => {
    find('#thSolve').click();
    await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  };

  test('manually ignored devices have a neutral group title and remain editable', () => {
    setupInputs('ignored-device');
    document.body.innerHTML = physics;
    find('#railSelect').innerHTML = '<option>3V3</option>';
    const rail = { net: '3V3', nominal_voltage_v: 3.3, source_refs: ['REG1'], load_refs: ['U1', 'U2'] };
    state.rails = [rail];
    vi.stubGlobal('EDS', { currents: values => values.join(', ') });
    applyIntentResponseToState({ source: 'file', intent: { rails: [rail] } }, '3V3');
    renderRoleEditor();
    find('.role-row:has(.active-sink) [data-role="ignore"]').click();
    expect(find('.role-ignored-group summary').textContent).toBe('已忽略（1）');
    expect(find('.role-ignored-group').textContent).not.toContain('不计入负载');
    find('.role-ignored-group [data-role="sink"]').click();
    expect(find('.role-ignored-group')).toBeNull();
  });

  test('invalid branch current survives a rail switch without replacing the saved fixed current', async () => {
    setupInputs('branch-current');
    document.body.innerHTML = physics;
    find('#railSelect').innerHTML = '<option>3V3</option><option>5V</option>';
    const original = {
      net: '3V3', nominal_voltage_v: 3.3, source_refs: ['REG1'],
      load_refs: ['U1'], sink_currents: { U1: 0.234 },
    };
    const second = { net: '5V', nominal_voltage_v: 5, source_refs: ['J1'], load_refs: ['U2'] };
    Object.assign(state, { rails: [original, second], boardReadVersion: 4, railSelectionVersion: 0 });
    vi.stubGlobal('EDS', { currents: values => values.join(', ') });
    const report = vi.fn();
    vi.stubGlobal('showBanner', report);
    vi.stubGlobal('invalidateBoardClientCache', vi.fn());
    const request = vi.fn(async (_path, _method, body) => ({ intent: body.intent }));
    vi.stubGlobal('bridgeRequest', request);
    applyIntentResponseToState({ source: 'file', intent: { rails: [original, second] } }, '3V3');
    renderRoleEditor();

    edit('.role-curr', -0.1);
    expect(find('.role-curr').getAttribute('aria-invalid')).toBe('true');
    expect(buildIntentPayloadForSave().rails[0].sink_currents).toEqual({ U1: 0.234 });
    find('#railSelect').value = '5V';
    state.railSelectionVersion++;
    renderRoleEditor();
    await saveIntentToBridge();
    expect(request).not.toHaveBeenCalled();
    expect(report).toHaveBeenLastCalledWith(expect.stringContaining('「3V3」的 U1'), 'warn');

    find('#railSelect').value = '3V3';
    state.railSelectionVersion++;
    renderRoleEditor();
    expect(find('.role-curr').value).toBe('-0.1');
    edit('.role-curr', '');
    await saveIntentToBridge();
    expect(request).toHaveBeenCalledOnce();
    expect(request.mock.calls[0][2].intent.rails[0]).not.toHaveProperty('sink_currents');
  });

  test('demo and direct import select identical board sources without promoting old 0.5 A DC drafts', async () => {
    const old = {
      refdes: 'LDO1', power_source: 'power_tree_derived', estimated_dissipation_w: 0.85,
      dissipation_w: 0.85, confirmed: true, theta_jb_c_per_w: 20, theta_jc_c_per_w: 40, thermal_source: 'package_template',
    };
    const example = await openInputs('demo', demo, { devices: [old] });
    expect(example[0].body.devices.map(d => d.dissipation_w)).toEqual([0.0132, 0.007]);
    expect(example[0].body).not.toHaveProperty('current_a');
    expect(getActiveBoundaryOverrides('3V3')).not.toHaveProperty('device_powers_w');
    expect(getActiveBoundaryOverrides('3V3')).not.toHaveProperty('device_thermal_overrides');
    expect(buildIntentPayloadForSave().devices[0].confirmed).toBe(false);
    const direct = await openInputs('file', demo);
    expect(direct[0].body.devices).toEqual(example[0].body.devices);
    for (const item of direct[0].body.devices) {
      expect(item).toMatchObject({ power_source: 'assumed_scenario', power_confidence: 'low' });
      expect(item).not.toHaveProperty('pad_heat_only');
      expect(item).not.toHaveProperty('use_package_model');
      expect(item).not.toHaveProperty('theta_jb_c_per_w');
    }
    expect(find('#thDevice').textContent).toContain('示例负载 4 mA');
    expect(find('#thDevice').textContent.match(/假设工况/g)).toHaveLength(1);
    expect(find('#thDevice').textContent).not.toMatch(/自动估算|验证[:：]未验证/);
    expect(find('#thDevice').textContent).toContain('未验证');
    expect(find('#thList').textContent.match(/待确认/g)).toHaveLength(2);
    expect(find('#thMetrics').textContent).toContain('2 项估算未确认');
    expect(find('#thDevice').textContent).not.toContain('用户手动');
    expect(find('#thDevice').textContent).toContain('不可用');
    expect(find('#thTable').textContent).not.toContain('75.0 °C');
    expect(find('#thMetrics').textContent).toContain('0.0202');
    edit('#thAmbient', 35);
    expect(find('#ctxConditionsChip').textContent).toContain('热检环境 35 °C');
    expect(find('#phyAdvAmbientTempC').value).toBe('25');
    expect(state.paramsEditedSinceSolve).toBe(false);
    expect(find('#thMetrics').textContent).toContain('上次环境 25.0 °C');
    await solve();
    expect(find('#thMetrics').textContent).toContain('环境 35.0 °C');
    expect(find('#thMetrics').textContent).toContain('相对环境温升+1.3');
    expect(find('#thStatus').textContent).not.toContain('网格复核未完成');
    find('#thCompareAir').click();
    await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
    expect(find('#thMetrics').textContent).toContain('较基准 ΔP 0.000 W');
    expect(direct.at(-1).body).toMatchObject({ convection: 'forced', airflow: 1.5, ambient_temp_c: 35 });
    expect(find('#thMetrics').textContent).toContain('较基准 ΔTb -0.5 °C');
    expect(find('#thMetrics').textContent).toContain('相对环境温升+0.8');
    find('#btnVoltageDrop').click();
    expect(find('#ctxConditionsChip').textContent).toContain('工况 25 °C');
    find('#btnThermal').click();
    expect(find('#ctxConditionsChip').textContent).toContain('热检环境 35 °C');
  });

  test('accepted estimates keep their origin and current inputs only calculate the selected device loss', async () => {
    const calls = await openInputs('unknown', [
      { ref: 'U139', value: 'RK3588', role: 'soc', needs_power_input: true, current_model: 'load', auto_enable_heat: false },
      {
        ref: 'Q1', value: 'MOSFET', role: 'mosfet', needs_power_input: true, current_model: 'resistive',
        resistance_ohm: 0.015, operating_voltage_v: 5, auto_enable_heat: false,
      },
      { ...demo[1], auto_enable_heat: false, power_source: 'power_tree_derived' },
    ]);
    expect(calls).toHaveLength(0);
    expect(find('#thDevice').textContent).toContain('U139');
    expect(find('#thMetrics').textContent).not.toContain('0.000');
    expect(find('[data-spec="dissipation_w"]').value).toBe('');
    find('#thList [data-ref="LDO1"]').click();
    find('[data-trial="estimate"]').click();
    await solve();
    expect(calls.at(-1).body.devices[0]).toMatchObject({ refdes: 'LDO1', dissipation_w: 0.007, power_source: 'power_tree_derived' });
    expect(find('#thStatus').textContent).toContain('结果仅覆盖已启用热源');
    find('#thList [data-ref="Q1"]').click();
    spec('operating_current_a', 2);
    await solve();
    expect(calls.at(-1).body.devices.find(r => r.refdes === 'Q1')).toMatchObject({
      operating_current_a: 2, resistance_ohm: 0.015, dissipation_w: 0.06, power_source: 'circuit_derived',
    });
    find('#thList [data-ref="U139"]').click();
    spec('operating_current_a', 0.7);
    expect(find('#thStatus').textContent).toContain('请补充 U139 的实际工作电压');
    spec('operating_voltage_v', 1.2);
    await solve();
    expect(calls.at(-1).body.devices.find(r => r.refdes === 'U139')).toMatchObject({
      dissipation_w: 0.84, operating_current_a: 0.7, operating_voltage_v: 1.2, power_source: 'circuit_derived',
    });
    spec('dissipation_w', 4);
    await solve();
    const soc = calls.at(-1).body.devices.find(r => r.refdes === 'U139');
    expect(soc).toMatchObject({ dissipation_w: 4, power_source: 'user_manual' });
    expect(soc).not.toHaveProperty('operating_current_a');
    expect(soc).not.toHaveProperty('operating_voltage_v');
    state.railRolesByNet['3V3'] = [{ refdes: 'U139', role: 'sink', current_a: '0.04', _autoEstimatedCurrent: true }];
    find('#inputCurrent').dataset.userEdited = 'true';
    find('#thApply').click();
    const saved = buildIntentPayloadForSave();
    expect(saved.rails[0]).not.toHaveProperty('sink_currents');
    expect(saved.rails[0]).not.toHaveProperty('confirmed');
    expect(saved.devices.find(r => r.refdes === 'Q1')).toMatchObject({ power_source: 'circuit_derived', confirmed: true });
    const ldo = saved.devices.find(r => r.refdes === 'LDO1');
    expect(ldo).not.toHaveProperty('estimated_dissipation_w');
    expect(ldo).not.toHaveProperty('_thermalTrial');
    expect(devicePowerOrigin(ldo)).toMatchObject({ source: 'power_tree_derived', selectedPoint: true });
  });

  test('a large board keeps its solved temperatures while a user-requested resistance pass is cancelled', async () => {
    const calls = await openInputs('large', demo, { layers: 12 });
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toMatchObject({ stage: 'temperature', all_layers: true, dx_mm: 0.5 });
    expect(calls[0].options.timeoutMs).toBe(600000);
    expect(find('#thBalance').textContent).toContain('450 MiB');
    expect(find('#thResistanceStatus').textContent).toContain('温度场已完成');
    expect(find('#thRetryResistance').textContent).toBe('补算热阻');
    find('#thRetryResistance').click();
    expect(calls[1].body.stage).toBe('resistance');
    expect(calls[1].options.timeoutMs).toBe(900000);
    expect(find('#thCancel').hidden).toBe(false);
    find('#thCancel').click();
    expect(calls[1].options.signal.aborted).toBe(true);
    expect(find('#thMetrics').textContent).toContain('26.3');
    expect(find('#thRetryResistance').hidden).toBe(false);
    expect(find('#thSolve').disabled).toBe(false);
  });

  test('the ROI labels and outlines default off without altering background refinement data', () => {
    document.body.innerHTML = physics;
    const roi = { bc_mode: 'schur', boxes_mm: [[2, 1, 5, 4]] };
    Object.assign(state, { analysis: { roi_refinement: roi }, showHeatmapOverlay: true, highlightFilters: {} });
    const ctx = {
      save: vi.fn(), restore: vi.fn(), strokeRect: vi.fn(), fillRect: vi.fn(),
      fillText: vi.fn(), setTransform: vi.fn(), setLineDash: vi.fn(), measureText: () => ({ width: 50 }),
    };
    const draw = () => PhysicsHeatmapOverlays.drawRefinementBoxesOverlay(
      { getContext: () => ctx }, { worldToScreen: (x, y) => [x * 10, y * 10] }, { accent: 'red', accentOn: 'white' },
    );
    expect(find('#chkRefinementOverlay').checked).toBe(false);
    draw();
    expect(ctx.strokeRect).not.toHaveBeenCalled();
    expect(ctx.fillText).not.toHaveBeenCalled();
    find('#chkRefinementOverlay').click();
    draw();
    expect(ctx.strokeRect).toHaveBeenCalledWith(20, 10, 30, 30);
    expect(ctx.fillText.mock.calls[0][0]).toBe('双向精算 #1');
    find('#chkRefinementOverlay').click();
    draw();
    expect(ctx.strokeRect).toHaveBeenCalledTimes(1);
    expect(state.analysis.roi_refinement).toBe(roi);
  });
});

describe('thermal result context and race cancellation', () => {
  const editChange = (selector, value) => {
    find(selector).value = value;
    find(selector).dispatchEvent(new Event('change', { bubbles: true }));
  };
  const feedback = () => [...find('#thBalance').querySelectorAll('.th-line')]
    .find(row => row.firstElementChild.textContent === '电热反馈').lastElementChild.textContent;
  const waitForResult = () => vi.waitFor(() => expect(find('#thCompareAir').disabled).toBe(false));
  const drain = () => new Promise(resolve => setTimeout(resolve, 0));

  async function openThermal(token) {
    document.body.innerHTML = panel + '<div id="edsApp"></div>' +
      '<select id="railSelect"><option>+5V</option><option>3V3</option></select>' +
      '<input id="inputVoltage" type="number" value="5"><input id="inputCurrent" type="number" value="0.5">' +
      '<button id="btnThermal"></button><button id="btnVoltageDrop"></button><button id="btnIntentToggle"></button>';
    const components = [{ ref: 'U1', value: 'LDO', role: 'ldo' }];
    Object.assign(state, {
      boardToken: token,
      boardDirty: false,
      analysis: null,
      thermalUnavailableReason: '',
      rails: [{ net: '+5V', operating_current_a: 0.3 }, { net: '3V3', operating_current_a: 0.1 }],
      railRolesByNet: {},
      devicePowers: [{ refdes: 'U1', dissipation_w: 0.3 }],
    });
    vi.stubGlobal('Bus', { on: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('boardSceneKey', value => value);
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());
    vi.stubGlobal('ensureBoardScene', async () => ({ components, layers: [{ name: 'Top' }], pads: [] }));
    vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
    const calls = [];
    vi.stubGlobal('bridgeRequest', (_, _method, body, { signal }) => {
      if (body.catalog) return Promise.resolve({ ok: true, board_token: token, components, packages: [] });
      return new Promise((resolve, reject) => calls.push({ body, signal, resolve, reject }));
    });
    function answer(call, peak, extra = {}) {
      const electrical = call.body.joule && {
        drop_mv: peak / 20,
        joule_power_w: 0.0004,
        feedback_iterations: 2,
        ...(call.body.include_loop_gnd && {
          return_net: 'GND',
          supply_joule_power_w: 0.0003,
          ground_joule_power_w: 0.0001,
        }),
      };
      call.resolve({
        ok: true,
        board_token: token,
        fields: [{}],
        devices: [{
          refdes: 'U1',
          power_w: 0.3,
          board_temp_c: peak,
          theta_ja_self_c_per_w: 30,
          cross_heating_rise_c: 0,
        }],
        peak_temp_c: peak,
        ambient_temp_c: call.body.ambient_temp_c,
        boundary_converged: true,
        feedback_converged: true,
        device_power_w: 0.3,
        dx_mm: call.body.dx_mm,
        heat_balance_error_w: 0,
        total_thermal_power_w: 0.3,
        ...electrical,
        ...extra,
      });
    }
    ThermalStudy.init();
    find('#btnThermal').click();
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    answer(calls[0], 41);
    await waitForResult();
    find('#thAutoSolve').click();
    return { calls, answer };
  }

  function selectRail(net) {
    find('#railSelect').value = net;
    ThermalStudy.sync();
  }

  test('thermal results keep their solved network, current, return path and feedback across draft changes', async () => {
    const { calls, answer } = await openThermal('thermal-context-labels');
    find('#thJoule').click();
    editChange('#thAmbient', '35');
    editChange('#thConvection', 'forced');
    expect(feedback()).toBe('关闭');
    expect(find('#thMetrics').textContent).toContain('上次环境 25.0 °C');
    expect(find('#thForcedH').textContent).toBe('');
    find('#thSolve').click();
    const fiveVolts = calls.at(-1);
    expect(fiveVolts.body).toMatchObject({
      net: '+5V', current_a: 0.3, include_loop_gnd: true,
      joule: true, ambient_temp_c: 35, convection: 'forced', airflow: 1.5,
    });
    answer(fiveVolts, 44, { h_conv_top_w_per_m2k: 30, h_conv_bottom_w_per_m2k: 20 });
    await waitForResult();
    expect(feedback()).toBe('2 次 · 收敛');
    expect(find('#thDrop').textContent).toBe('+5V · 压降 2.200 mV · 焦耳热 0.400 mW');
    expect(find('#thForcedH').textContent).toContain('30.0');
    find('#thBaseline').click();

    find('[data-rail-gnd="+5V"]').click();
    editChange('[data-rail-current="+5V"]', '0.6');
    find('#thJoule').click();
    selectRail('3V3');
    find('#thJoule').click();
    find('[data-rail-gnd="3V3"]').click();
    expect(calls).toHaveLength(2);
    expect(find('[data-rail-enable="3V3"]').checked).toBe(true);
    expect(find('[data-rail-current="3V3"]').value).toBe('0.1');
    expect(find('#thMetrics').textContent).toContain('上次结果 · 待重算');
    expect(find('#thDrop').textContent).toBe('上次结果 · +5V · 压降 2.200 mV · 焦耳热 0.400 mW');
    expect(find('#thBalance').textContent).toContain('+5V · 0.3 A · 含地回流');
    expect(find('#thBalance').textContent).toContain('回流铜损 · GND');
    expect(feedback()).toBe('2 次 · 收敛');
    expect(find('#thForcedH').textContent).toBe('');

    find('#thSolve').click();
    const threeVolts = calls.at(-1);
    expect(threeVolts.body).toMatchObject({ net: '3V3', current_a: 0.1, include_loop_gnd: false });
    answer(threeVolts, 40, { feedback_iterations: 5, feedback_converged: false });
    await waitForResult();
    expect(feedback()).toBe('5 次 · 未收敛');
    expect(find('#thDrop').textContent).toBe('3V3 · 压降 2.000 mV · 焦耳热 0.400 mW');
    expect(find('#thBalance').textContent).toContain('3V3 · 0.1 A · 仅供电铜损');
    expect(find('#thBalance').textContent).not.toContain('回流铜损 · GND');
    expect(find('#thMetrics').textContent).toContain('较基准 ΔTb -4.0 °C');
    expect(find('#thMetrics .th-vs-base').title).toContain('+5V · 0.3 A · 含地回流');
  });

  test('switching rails or electrical ports cancels the prior temperature and resistance responses', async () => {
    const { calls, answer } = await openThermal('thermal-context-race');
    find('#thJoule').click();
    find('#thSolve').click();
    const oldTemperature = calls.at(-1);
    selectRail('3V3');
    expect(oldTemperature.signal.aborted).toBe(true);
    find('#thSolve').click();
    answer(calls.at(-1), 52, {
      thermal_stage: 'temperature',
      devices: [{ refdes: 'U1', power_w: 0.3, board_temp_c: 52 }],
    });
    await vi.waitFor(() => expect(calls.at(-1).body.stage).toBe('resistance'));
    const oldResistance = calls.at(-1);
    expect(oldResistance.body.net).toBe('3V3');
    answer(oldTemperature, 98);
    await drain();
    expect(find('#thMetrics').textContent).toContain('52.0');
    expect(find('#thDrop').textContent).toContain('3V3 · 压降 2.600 mV');

    state.railRolesByNet['3V3'] = [{ refdes: 'J1', role: 'source' }, { refdes: 'U1', role: 'sink' }];
    ThermalStudy.sync();
    expect(oldResistance.signal.aborted).toBe(true);
    expect(find('#thMetrics').textContent).toContain('待重算');
    find('#thSolve').click();
    expect(calls.at(-1).body.source_refs).toEqual(['J1']);
    answer(calls.at(-1), 49);
    await waitForResult();
    answer(oldResistance, 70, { devices: [{ refdes: 'U1', theta_ja_self_c_per_w: 99, cross_heating_rise_c: 0 }] });
    await drain();
    expect(find('#thMetrics').textContent).toContain('49.0');
    expect(find('#thTable .th-self').textContent).toBe('30.00');
  });
});

describe('thermal vacuum, radiation sink, chassis contacts, and constant convection', () => {
  async function setupVacuumHarness(boardToken) {
    document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
      '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
      '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
    Object.assign(state, {
      boardToken,
      boardDirty: false,
      intentData: null,
      devicePowers: [{ refdes: 'U4', dissipation_w: '1.0' }],
    });
    vi.stubGlobal('Bus', { on: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('boardSceneKey', v => v);
    const component = { ref: 'U4', value: 'LDO', role: 'ldo', vin_v: 5, vout_v: 3.3, iq_a: 0.001, family: 'SOT23' };
    vi.stubGlobal('ensureBoardScene', async () => ({
      components: [component],
      layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
      pads: [],
    }));
    const ctx = { calls: [], request: null };
    vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
    vi.stubGlobal('bridgeRequest', async (_, _method, data) => {
      if (data.catalog) return { ok: true, board_token: boardToken, components: [component], packages: [] };
      ctx.request = data;
      ctx.calls.push(data);
      return {
        ok: true,
        board_token: boardToken,
        boundary_converged: true,
        feedback_converged: true,
        dx_mm: 0.5,
        total_thermal_power_w: 1.0,
        ambient_heat_w: 0.4,
        face_heat_w: 0.4,
        face_convection_heat_w: 0.0,
        face_radiation_heat_w: 0.4,
        top_package_heat_w: 0.0,
        edge_heat_w: 0.0,
        board_sink_heat_w: 0.0,
        chassis_heat_w: 0.35,
        clamp_heat_w: [0.25],
        heat_balance_error_w: 0.0,
        h_conv_top_w_per_m2k: 0.0,
        h_conv_bottom_w_per_m2k: 0.0,
        devices: [{ refdes: 'U4', power_w: 1.0, board_temp_c: 65, junction_temp_c: 75, margin_c: 50, rating_violations: [], review_reasons: [] }],
        fields: [{}],
      };
    });
    ThermalStudy.init();
    find('#btnThermal').click();
    await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThanOrEqual(1));
    return ctx;
  }

  test('vacuum mode, radiation_sink_temp_c, chassis_contacts, edge_clamps, and balance readouts', async () => {
    const ctx = await setupVacuumHarness('vac-chassis-ui');

    const convEl = find('#thConvection');
    expect([...convEl.options].map(o => o.value)).toEqual(
      expect.arrayContaining(['horizontal', 'vertical', 'forced', 'constant', 'vacuum']),
    );
    convEl.value = 'vacuum';
    convEl.dispatchEvent(new Event('change', { bubbles: true }));

    const radSinkEl = find('#thRadSink');
    radSinkEl.value = '-150';
    radSinkEl.dispatchEvent(new Event('change', { bubbles: true }));

    find('#thAddChassis').click();
    find('#thAddClamp').click();

    const before = ctx.calls.length;
    find('#thSolve').click();
    await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(before));

    const req = ctx.request;
    expect(req.convection).toBe('vacuum');
    expect(req.radiation_sink_temp_c).toBe(-150);
    expect(Array.isArray(req.chassis_contacts)).toBe(true);
    expect(req.chassis_contacts).toHaveLength(1);
    expect(Array.isArray(req.edge_clamps)).toBe(true);
    expect(req.edge_clamps).toHaveLength(1);

    const balText = find('#thBalance').textContent;
    expect(balText).toContain('机壳/冷板');
    expect(balText).toContain('0.3500 W');
    expect(balText).toContain('板边夹持');
    expect(balText).toContain('0.2500 W');
  });

  test('constant convection mode allows h_conv = 0 without validation error', async () => {
    const ctx = await setupVacuumHarness('const-zero-h');
    const convEl = find('#thConvection');
    convEl.value = 'constant';
    convEl.dispatchEvent(new Event('change', { bubbles: true }));

    expect(find('#thForcedBar').hidden).toBe(false);
    find('#thHTop').value = '0';
    find('#thHBot').value = '0';

    const before = ctx.calls.length;
    find('#thSolve').click();
    await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(before));

    expect(ctx.request.convection).toBe('constant');
    expect(ctx.request.h_conv_top_w_per_m2k).toBe(0);
    expect(ctx.request.h_conv_bottom_w_per_m2k).toBe(0);
  });
});

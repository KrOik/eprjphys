import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);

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
  vi.stubGlobal('bridgeRequest', async (_, method, data) => {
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

  // 1. Default steady mode stays backward-compatible
  expect(find('#thMode').value).toBe('steady');
  expect(find('#thTransientBar').hidden).toBe(true);
  expect(find('#thScrubberBar').hidden).toBe(true);
  expect(calls[0]).not.toHaveProperty('mode');
  expect(calls[0]).not.toHaveProperty('transient');

  // 2. Switch to transient mode and apply 50 ms pulse preset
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

  // 3. T(t) SVG chart renders with Tj,max threshold and t_reach_tj_max_s indicator
  const svg = find('#thTable svg.th-transient-svg');
  expect(svg).toBeTruthy();
  expect(svg.innerHTML).toContain('Tj,max 125°C');
  expect(svg.querySelectorAll('circle').length).toBeGreaterThanOrEqual(1);
  expect(find('#thDevice').textContent).toContain('到达 Tj,max 时间');
  expect(find('#thDevice').textContent).toContain('42.00 ms');

  // 4. Snapshot scrubber syncs with canvas and preserves locked color scale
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

  // Unlocking color scale removes locked bounds on next canvas update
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
    const curInput = find('#thCurrent');
    if (curInput) curInput.value = '5';
    jouleCb.checked = true;
    jouleCb.dispatchEvent(new window.Event('change', { bubbles: true }));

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

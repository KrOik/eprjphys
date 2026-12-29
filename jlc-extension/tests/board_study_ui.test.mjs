// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const JS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');

function readJs(name) {
  return readFileSync(path.join(JS_DIR, name), 'utf8');
}

function buildCompactSamples() {
  const eye = { high_mv: [400, 380, 390], low_mv: [-400, -380, -390] };
  return {
    readiness: {
      missing_count: 2,
      items: [
        { subject: 'USB_D+_PA12', missing: 'target_ohm', category: 'impedance' },
        { subject: 'Stackup', missing: 'loss_tangent', category: 'stackup' },
      ],
    },
    fabband: {
      single_ended: [
        {
          net: 'USB_D+_PA12',
          layer: 'Bottom Layer',
          length_mm: 39.6,
          fab_band: {
            nominal_ohm: 97.5,
            target_ohm: 50.0,
            wc_ohm: 9.8,
            wc_range: [87.7, 107.3],
            rss_ohm: 5.5,
            rss_range: [92.0, 103.0],
            status: 'nominal_outside',
            rss_status: 'nominal_outside',
            delta_ohm: { er: 2.0, h: 3.0, t: 0.5, w: 4.0 },
          },
        },
      ],
      diff_pairs: [],
      stackups: [
        {
          preset: 'JLC020410',
          source: 'preset',
          checks: {
            'USB_D+_PA12': {
              nominal_ohm: 50.2,
              status: 'pass',
              rss_status: 'pass',
              wc_ohm: 3.1,
              rss_ohm: 1.9,
            },
          },
        },
      ],
      section: {
        net: 'USB_D+_PA12',
        layer: 'Bottom Layer',
        backend: 'fvm',
        z0_ohm: 99.1,
        eps_eff: 2.92,
        fields: {
          x_mm: [0, 1],
          z_mm: [0, 1],
          phi_v: [[0, 1], [0.5, 0.5]],
          e_v_m: [[1, 2], [2, 3]],
          h_a_m: [[0.1, 0.2], [0.2, 0.3]],
          sheet_j_a_m: [[0.5, 1.0], [1.0, 1.5]],
          poynting_w_m2: [[0.2, 0.4], [0.4, 0.8]],
        },
      },
    },
    pdntarget: {
      ics: [
        {
          refdes: 'U1',
          net: '3V3',
          step_a: 0.5,
          ripple_pct: 5.0,
          frequency_hz: [1e3, 1e5, 1e7],
          z_ohm: [0.05, 0.12, 0.4],
          target_ohm: [0.33, 0.33, 0.33],
          worst_ratio: 1.21,
          violations: [{ start_hz: 5e6, end_hz: 1e7, peak_hz: 1e7, peak_ratio: 1.21 }],
          capacitors: [],
        },
      ],
      worst_ic_pdn_ratio: 1.21,
      warnings: [],
    },
    channel: {
      lanes: [
        {
          nets: ['USB_D+_PA12', 'USB_D-_PA11'],
          profile: { name: 'usb2hs', standard: 'USB-IF 2.0 HS', rate_gbps: 0.48 },
          nyquist_hz: 240e6,
          skew_ps: 10.1,
          insertion_loss_db: 0.19,
          return_loss_db: 14.4,
          verdict: 'FAIL',
          warnings: [],
          tdr: { time_ps: [0, 5, 10], z_ohm: [45, 50, 55] },
          sbr: { phase_ui: [-0.5, 0, 0.5], target_ber: 1e-12 },
          mixed_mode: { sdd21_db: -0.2, sdd11_db: -14.4, scd21_db: -31.2, sdc21_db: -31.2 },
          equalization: {
            before: { pda: eye },
            after: { pda: eye, statistical_eye: eye, dfe_taps: [0.1, 0.2] },
          },
        },
      ],
    },
    netlist: {
      filename: 'channels.zip',
      zip_base64: 'UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA==',
      source: 'estimate',
      ports: ['USB_D+_PA12 in', 'USB_D-_PA11 in'],
    },
    exposure: {
      count: 1,
      warning_count: 1,
      worst_aggressor: 'PC13',
      segments: [
        {
          victim: 'USB_D+_PA12',
          aggressor: 'PC13',
          layer: 'Top Layer',
          other_layer: 'Top Layer',
          coupling: 'edge',
          length_mm: 18.2,
          gap_mm: 0.76,
          start_mm: [1, 2],
          end_mm: [19, 2],
          next_pct: 2.5,
          fext_pct: 1.1,
        },
      ],
    },
    hazards: {
      width_mm: 0.3,
      counts: { necks: 1, thin_extensions: 2, unanchored: 0, parallel_paths: 0, internal_conflicts: 0 },
      findings: [
        { kind: 'neck', net: 'GND', layer: 'Top Layer', width_mm: 0.08, xy_mm: [5, 5], nearby: [] },
      ],
      links: [],
      unresolved: 0,
      omitted: 0,
      links_omitted: 0,
      pour_layers: 2,
    },
    xtalk: {
      count: 1,
      segments: [
        {
          victim: 'A',
          aggressor: 'B',
          next_pct: 5,
          fext_pct: 1,
          layer: 'Top',
          start_mm: [1, 2],
          length_mm: 6,
        },
      ],
    },
  };
}

describe('board studies signal panel interactions', () => {
  it('drives readiness, fabband, pdntarget, channel, netlist, exposure, hazards, xtalk, and cancellation', async () => {
    const samples = buildCompactSamples();
    const state = { boardToken: 'demo' };
    let count = 0;
    let point = null;
    let download = false;
    let hold = false;
    let stops = 0;
    let calls = 0;
    let lastConfig;

    const buttons = Object.keys(samples).map((study) => ({ dataset: { study } }));

    function element(type) {
      const nodes = {};
      const row = { addEventListener() {}, dataset: {} };
      const classes = new Set();
      return {
        isConnected: true,
        style: {},
        dataset: {},
        width: 680,
        height: 280,
        row,
        classList: {
          toggle(name, on) {
            if (on) classes.add(name);
            else classes.delete(name);
            return on;
          },
          contains(name) { return classes.has(name); },
        },
        value: type === 'select' ? 'wc' : '',
        get valueAsNumber() { return Number(this.value); },
        reportValidity() { return this.disabled || !this.required || this.value !== ''; },
        getContext: () => ({ fillRect() { count++; } }),
        appendChild(x) { this.child = x; },
        prepend(x) { this.child = x; },
        querySelector(k) {
          if (!nodes[k]) {
            nodes[k] = element(k);
            if (k === '[data-ch="roughness"]') nodes[k].value = 'hvlp';
            if (k === '[data-ch="roughness_model"]') nodes[k].value = 'huray';
            if (k === '[data-xt="lossy"]') nodes[k].checked = true;
            if (k === 'select' && type === 'div') nodes[k].value = 'phi_v';
          }
          return nodes[k];
        },
        querySelectorAll(k) {
          if (k === '[data-study]') return buttons;
          if (k === 'tbody tr') return [row];
          return [];
        },
        closest() { return null; },
        addEventListener() {},
        click() { download = this.download; },
      };
    }

    const host = element('host');
    const sandbox = {
      console,
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
      AbortController: globalThis.AbortController,
      URL: { createObjectURL: () => 'blob:test', revokeObjectURL() {} },
      Blob: globalThis.Blob,
      atob: globalThis.atob,
      Uint8Array,
      Math,
      JSON,
      Number,
      String,
      Boolean,
      Array,
      Object,
      Map,
      Set,
      RegExp,
      Promise,
      Date,
      Error,
      state,
      window: {},
      document: { createElement: element },
      escapeHtml: String,
      fmtNum: (x) => Number(x).toFixed(2),
      locateTarget: (x) => { point = x; },
      async bridgeRequest(reqPath, method, body) {
        expect(method).toBe('POST');
        if (reqPath.endsWith('/cancel')) {
          expect(body.job_id).toBe('busy');
          stops++;
          return { ok: true };
        }
        calls++;
        lastConfig = body.config;
        expect(body.board_token).toBe('demo');
        if (/\/(readiness|pdntarget|hazards)$/.test(reqPath)) {
          expect(body.config.nets).toBeUndefined();
        } else {
          expect(JSON.parse(JSON.stringify(body.config.nets))).toEqual(['USB_D+_PA12', 'USB_D-_PA11']);
        }
        if (reqPath.endsWith('/readiness')) {
          expect(body.config.include_layout).toBe(false);
        } else {
          expect(body.progressive).toBe(true);
        }
        if (hold) return { ok: true, progressive_job: true, job_id: 'busy', progress: { percent: 13 } };
        return samples[reqPath.split('/').at(-1)];
      },
    };

    const source = [
      'store.js',
      'components.js',
      'gnd_charts.js',
      'progressive_runner.js',
      'physics_readiness.js',
      'physics_impedance.js',
    ].map(readJs).join('\n');

    vm.createContext(sandbox);
    vm.runInContext(`${source}\n;globalThis.__mountBoardStudies = mountBoardStudies;`, sandbox);

    sandbox.__mountBoardStudies(host, ['USB_D+_PA12', 'USB_D-_PA11']);
    const main = host.child.querySelector('.si-results');

    for (const b of buttons) {
      const action = b.dataset.study;
      await b.onclick();
      const eqBar = host.child.querySelector('.si-eq-bar');
      expect(eqBar.classList.contains('show')).toBe(action === 'channel');
      expect(String(main.textContent || '').startsWith('检查失败')).toBe(false);

      if (action === 'fabband') {
        expect(main.child, `fabband main: ${main.innerHTML || main.textContent}`).toBeTruthy();
        const section = main.child.querySelector('select');
        const mode = main.querySelector('select');
        expect(count).toBeGreaterThan(0);
        for (const v of ['e_v_m', 'h_a_m', 'sheet_j_a_m', 'poynting_w_m2']) {
          section.value = v;
          section.onchange();
        }
        mode.value = 'rss';
        mode.onchange();
        expect(main.querySelector('div').innerHTML).toContain('USB_D+_PA12');
      }

      if (action === 'channel') {
        expect(main.innerHTML.split('class="eds-mc-svg"').length).toBeGreaterThanOrEqual(3);
        const before = calls;
        const field = eqBar.querySelector('input[type="number"]:invalid');
        let reported = false;
        Object.assign(field, {
          validity: { valid: false },
          closest: () => null,
          reportValidity: () => { reported = true; },
          validationMessage: 'bad CTLE',
        });
        await b.onclick();
        expect(reported).toBe(true);
        expect(calls).toBe(before);
        field.validity.valid = true;
      }

      if (action === 'pdntarget') {
        expect(main.innerHTML).toContain('<svg');
        const bar = host.child.querySelector('[data-study-bar="pdntarget"]');
        const mask = bar.querySelector('[data-pdn="mask"]');
        const before = calls;
        for (const value of [
          'invalid-mask', '[]', 'null', '0.05', '[[1,0]]', '[[2,0.1],[1,0.2]]', '[[1,1e999]]',
        ]) {
          mask.value = value;
          await b.onclick();
          expect(calls).toBe(before);
          expect(main.innerHTML || main.textContent || '').toContain('自定义掩码');
        }
        mask.value = '[[10000,0.05],[10000000,0.1]]';
        await b.onclick();
        expect(calls).toBe(before + 1);
        expect(JSON.parse(JSON.stringify(lastConfig.mask))).toEqual(JSON.parse(mask.value));
      }

      if (action === 'exposure') expect(main.innerHTML).toContain('时钟与开关节点附近');
      if (action === 'hazards') expect(main.innerHTML).toContain('器件通道');

      if (action === 'xtalk') {
        main.row.onclick();
        expect(JSON.parse(JSON.stringify(point))).toEqual({ x_mm: 1, y_mm: 2 });
        expect(lastConfig.lossy).toBe(true);
        const bar = host.child.querySelector('[data-study-bar="xtalk"]');
        const loss = bar.querySelector('[data-xt="lossy"]');
        const tan = bar.querySelector('[data-xt="loss_tangent"]');
        const foil = host.child.querySelector('[data-foil-options]');
        const kind = foil.querySelector('[data-ch="roughness"]');
        const law = foil.querySelector('[data-ch="roughness_model"]');
        const rq = foil.querySelector('[data-ch="rq_um"]');
        expect(rq.disabled).toBe(true);
        loss.checked = false;
        loss.onchange();
        expect(foil.style.display).toBe('none');
        expect(tan.disabled).toBe(true);
        await b.onclick();
        expect(lastConfig.lossy).toBe(false);
        expect(lastConfig.roughness_model).toBeUndefined();
        loss.checked = true;
        loss.onchange();
        expect(foil.style.display).toBe('flex');
        tan.value = '0.015';
        kind.value = 'rtf';
        kind.onchange();
        expect(law.value).toBe('groisse');
        expect(!rq.disabled && rq.required).toBe(true);
        const old = calls;
        await b.onclick();
        expect(calls).toBe(old);
        rq.value = '0.6';
        await b.onclick();
        expect(lastConfig.rq_um).toBe(0.6);
        expect(lastConfig.roughness_model).toBe('groisse');
        expect(lastConfig.loss_tangent).toBe(0.015);
        expect(lastConfig.roughness).toBeUndefined();
        kind.value = 'standard_ed';
        kind.onchange();
        await b.onclick();
        expect(lastConfig.roughness).toBe('standard_ed');
        expect(lastConfig.rq_um).toBeUndefined();
      }

      if (action === 'netlist') expect(download).toBe('channels.zip');
    }

    const picker = host.child.querySelector('.si-net-picker');
    const requestsBefore = calls;
    picker.onchange();
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(calls).toBe(requestsBefore);

    hold = true;
    const study = buttons.find((b) => b.dataset.study === 'xtalk');
    const pending = study.onclick();
    await new Promise((resolve) => setTimeout(resolve, 5));
    const progress = host.child.querySelector('.si-progress');
    expect(progress.innerHTML).toContain('13%');
    expect(progress.innerHTML).toContain('取消');
    progress.onclick({ target: { closest: () => true } });
    await pending;
    expect(stops).toBe(1);
    expect(main.textContent).toContain('已取消');
    expect(progress.style.display).toBe('none');

    const second = study.onclick();
    await new Promise((resolve) => setTimeout(resolve, 5));
    picker.onchange();
    await second;
    expect(stops).toBe(2);
    expect(main.textContent).toContain('网络已切换');
  });
});

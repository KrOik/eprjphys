import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SRC_DIR = resolve(EXT_DIR, 'iframe/src');
const CATALOG_JS = resolve(SRC_DIR, 'js/silkscreen_catalog.js');
const RENDERER_JS = resolve(SRC_DIR, 'js/silkscreen_renderer.js');
const CORE_STATE_JS = resolve(SRC_DIR, 'js/core_state.js');
const WATERMARK_JS = resolve(SRC_DIR, 'js/telemetry_watermark.js');
const TASK_MODULE_JS = resolve(EXT_DIR, 'task_module.js');
const MANIFEST_JSON = resolve(EXT_DIR, 'assets/silkscreen_sources/manifest.json');

function loadCatalogAndRenderer() {
  const ctx = vm.createContext({
    Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError, Promise,
    encodeURIComponent, parseInt, isFinite,
  });
  vm.runInContext(
    `${readFileSync(CATALOG_JS, 'utf8')}\n${readFileSync(RENDERER_JS, 'utf8')}\n`
    + 'globalThis.__cat = SilkscreenCatalog; globalThis.__ren = SilkscreenRenderer;',
    ctx,
  );
  return { cat: ctx.__cat, ren: ctx.__ren };
}

describe('Silkscreen Compliance Studio catalog, renderer, bridge, watermark, and QR/barcode', () => {
  it('validates silkscreen catalog completeness, official SVG provenance, and XSS escaping', () => {
    expect(existsSync(MANIFEST_JSON)).toBe(true);
    const manifest = JSON.parse(readFileSync(MANIFEST_JSON, 'utf8'));
    const marksMap = manifest.marks;
    const manifestKeys = Object.keys(marksMap);
    expect(manifest.fetched_count).toBe(manifestKeys.length);
    expect(manifestKeys.length).toBeGreaterThanOrEqual(26);

    const processedDir = resolve(dirname(MANIFEST_JSON), 'processed');
    for (const [mid, entry] of Object.entries(marksMap)) {
      expect(entry.sha256).toHaveLength(64);
      expect(entry.source_url.startsWith('https://')).toBe(true);
      expect(entry.spec_url.startsWith('https://')).toBe(true);
      const svgFile = resolve(processedDir, `${mid}.svg`);
      expect(existsSync(svgFile)).toBe(true);
      expect(readFileSync(svgFile, 'utf8').trim()).toBe(entry.processed_svg.trim());
    }

    const { cat } = loadCatalogAndRenderer();
    expect(cat.CATEGORIES).toHaveLength(7);
    const catIds = new Set(cat.CATEGORIES.map(c => c.id));
    for (const expectedCat of [
      'regional', 'environmental', 'safety', 'quality_iso', 'pcb_mfg', 'code_label', 'custom',
    ]) {
      expect(catIds.has(expectedCat)).toBe(true);
    }

    const REGULATED_CATS = new Set(['regional', 'environmental', 'safety']);
    const ALLOWED_PARAMETRIC = new Set([
      'qc_pass', 'quality_test_pass', 'iso_custom', 'ul_94v0', 'ipc_a_610',
      'reflow_dir', 'pin1_marker', 'warranty_void', 'board_info_plate',
      'qr_code', 'barcode',
    ]);

    expect(cat.MARKS.length).toBeGreaterThanOrEqual(37);
    const seenIds = new Set();
    let officialCount = 0;
    let parametricCount = 0;

    for (const mark of cat.MARKS) {
      expect(typeof mark.id === 'string' && mark.id.length > 0).toBe(true);
      expect(seenIds.has(mark.id)).toBe(false);
      seenIds.add(mark.id);
      expect(typeof mark.name === 'string' && mark.name.length > 0).toBe(true);
      expect(typeof mark.nameEn === 'string' && mark.nameEn.length > 0).toBe(true);
      expect(catIds.has(mark.category)).toBe(true);
      expect(typeof mark.aspect === 'number' && Number.isFinite(mark.aspect) && mark.aspect > 0).toBe(true);
      expect(typeof mark.minHeightMm === 'number' && Number.isFinite(mark.minHeightMm) && mark.minHeightMm > 0).toBe(true);
      expect(typeof mark.minStrokeRatio === 'number' && Number.isFinite(mark.minStrokeRatio) && mark.minStrokeRatio > 0).toBe(true);
      expect(typeof mark.renderSvg).toBe('function');

      const svg = mark.renderSvg();
      const trimmed = svg.trim();
      expect(trimmed.startsWith('<svg')).toBe(true);
      expect(trimmed.endsWith('</svg>')).toBe(true);
      expect(trimmed).toContain('http://www.w3.org/2000/svg');
      expect(trimmed).toContain('viewBox=');

      if (REGULATED_CATS.has(mark.category)) {
        expect(mark.sourceOrigin).toBe('official_svg');
      }
      if (mark.sourceOrigin === 'official_svg') {
        officialCount += 1;
        expect(typeof mark.sourceLabel === 'string' && mark.sourceLabel.length > 0).toBe(true);
        expect(mark.sourceUrl.startsWith('https://')).toBe(true);
        expect(mark.specUrl.startsWith('https://')).toBe(true);
        const entry = marksMap[mark.id];
        expect(entry).toBeTruthy();
        expect(svg).toBe(entry.processed_svg);
        expect(svg.includes('<mask ') && svg.includes('mask="url(#silk-m-')).toBe(true);
      } else {
        expect(mark.sourceOrigin).toBe('parametric_template');
        expect(ALLOWED_PARAMETRIC.has(mark.id)).toBe(true);
        parametricCount += 1;
      }
    }

    expect(cat.MARKS.length).toBe(manifestKeys.length + 11);
    expect(officialCount).toBe(manifestKeys.length);
    expect(parametricCount).toBe(11);
    expect(cat.PRESETS).toHaveLength(6);

    for (const manifestId of manifestKeys) {
      const m = cat.getMarkById(manifestId);
      expect(m?.sourceOrigin).toBe('official_svg');
    }

    for (const id of [
      'esd_sensitive', 'do_not_touch', 'high_voltage', 'qc_pass', 'quality_test_pass',
      'ce', 'ccc', 'ul_listed', 'weee', 'rohs', 'china_rohs_e', 'china_rohs_50',
      'recycling', 'oshw', 'iso_logo', 'iso_custom', 'board_info_plate',
      'qr_code', 'barcode',
    ]) {
      expect(seenIds.has(id)).toBe(true);
      expect(cat.getMarkById(id).id).toBe(id);
    }

    for (const preset of cat.PRESETS) {
      expect(preset.id.length).toBeGreaterThan(0);
      expect(preset.name.length).toBeGreaterThan(0);
      expect(preset.defaultHeightMm).toBeGreaterThan(0);
      expect(preset.markIds.length).toBeGreaterThan(0);
      for (const mid of preset.markIds) {
        expect(cat.getMarkById(mid)).toBeTruthy();
      }
    }

    expect(cat.getMarksByCategory('regional').length).toBeGreaterThanOrEqual(9);
    expect(cat.searchMarks('CE').some(m => m.id === 'ce')).toBe(true);

    for (const id of ['ccc', 'ul_listed']) {
      const s = cat.getMarkById(id).renderSvg();
      expect(s).toContain(`<mask id="silk-m-${id}"`);
      expect(s).toContain(`fill="currentColor" mask="url(#silk-m-${id})"`);
      expect(s.includes('fill="black"') || s.includes('fill:black')).toBe(true);
    }

    const qcSvg = cat.getMarkById('qc_pass').renderSvg({ title: 'QC OK', sub: '2027-03' });
    expect(qcSvg).toContain('QC OK');
    expect(qcSvg).toContain('2027-03');

    const isoCustomSvg = cat.getMarkById('iso_custom').renderSvg({
      code: 'ISO 27001', year: '2022', sub: 'VERIFIED',
    });
    expect(isoCustomSvg).toContain('ISO 27001');
    expect(isoCustomSvg).toContain('2022');

    const plateSvg = cat.getMarkById('board_info_plate').renderSvg({
      model: 'CTRL-X1', rev: 'V2.1', date: '2026-12', rating: '24V 5A', flammability: 'UL 94V-0',
    });
    expect(plateSvg).toContain('CTRL-X1');
    expect(plateSvg).toContain('V2.1');
    expect(plateSvg).toContain('24V 5A');

    const xssPayload = '<script>alert("xss")</script>&\'';
    for (const [id, params] of [
      ['qc_pass', { title: xssPayload, sub: xssPayload }],
      ['iso_custom', { code: xssPayload, year: '2025', sub: xssPayload }],
      ['board_info_plate', { model: xssPayload, rev: 'R1', date: '2026', rating: '5V' }],
    ]) {
      const rendered = cat.getMarkById(id).renderSvg(params);
      expect(rendered).not.toContain('<script>');
      expect(rendered).toContain('&lt;script&gt;');
      expect(rendered).not.toContain('&amp;lt;');
    }
  });

  it('composes silkscreen strips and evaluates DFM constraints', () => {
    const { cat, ren } = loadCatalogAndRenderer();
    expect(typeof ren.composeStripSvg).toBe('function');
    expect(typeof ren.evaluateDfm).toBe('function');
    expect(typeof ren.rasterizeSvgToPng).toBe('function');
    expect(typeof ren.processCustomImage).toBe('function');

    const ceMark = cat.getMarkById('ce');
    const rohsMark = cat.getMarkById('rohs');
    const items = [{ mark: ceMark, params: {} }, { mark: rohsMark, params: {} }];

    const hStrip = ren.composeStripSvg(items, {
      heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: false, inverted: false,
    });
    expect(hStrip.svg.trim().startsWith('<svg') && hStrip.svg.trim().endsWith('</svg>')).toBe(true);
    expect(Math.abs(hStrip.heightMm - 6)).toBeLessThan(0.05);
    expect(hStrip.widthMm).toBeGreaterThan(6);

    const vStrip = ren.composeStripSvg(items, {
      heightMm: 6, gapMm: 1.5, orientation: 'vertical', border: false, inverted: false,
    });
    expect(vStrip.heightMm).toBeGreaterThan(12);
    expect(vStrip.widthMm).toBeLessThan(hStrip.widthMm);

    const bStrip = ren.composeStripSvg(items, {
      heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: true, inverted: false, paddingMm: 0.8,
    });
    expect(bStrip.widthMm).toBeGreaterThan(hStrip.widthMm + 1.0);
    expect(bStrip.heightMm).toBeGreaterThan(hStrip.heightMm + 1.0);

    const mixed4 = [
      { mark: cat.getMarkById('iso_logo'), params: {} },
      { mark: cat.getMarkById('ipc_a_610'), params: {} },
      { mark: cat.getMarkById('quality_test_pass'), params: {} },
      { mark: cat.getMarkById('iso_custom'), params: {} },
    ];
    for (const orient of ['horizontal', 'vertical', 'grid_2x2']) {
      const res = ren.composeStripSvg(mixed4, {
        heightMm: 6, gapMm: 1.5, orientation: orient, border: false, inverted: false,
      });
      expect(res.svg).toContain('preserveAspectRatio="xMidYMid meet"');
      expect(Math.abs((res.widthMm / res.heightMm) - (res.viewBoxW / res.viewBoxH))).toBeLessThan(1e-4);
      if (orient === 'grid_2x2') {
        expect(Math.abs(res.heightMm - (6 * 2 + 1.5))).toBeLessThan(0.05);
      }
    }

    const invStrip = ren.composeStripSvg(items, {
      heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: false, inverted: true, paddingMm: 0.8,
    });
    expect(invStrip.widthMm).toBeGreaterThan(hStrip.widthMm);
    expect(invStrip.svg).not.toBe(hStrip.svg);

    const dfmSmallCe = ren.evaluateDfm([{ mark: ceMark, params: {} }], 3.5);
    expect(dfmSmallCe.level).toBe('warn');
    expect(dfmSmallCe.checks.some(c => c.code === 'STATUTORY_MIN_HEIGHT' && c.markId === 'ce')).toBe(true);

    const thinMark = {
      id: 'synthetic_thin',
      name: 'Synthetic Thin',
      minHeightMm: 1,
      minStrokeRatio: 0.05,
      renderSvg: () => '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"></svg>',
    };
    const dfmThin = ren.evaluateDfm([{ mark: thinMark, params: {} }], 2.0);
    expect(dfmThin.level).toBe('warn');
    expect(dfmThin.minStrokeMm).toBeLessThan(0.15);
    expect(dfmThin.checks.some(c => c.code === 'JLC_MIN_STROKE_015MM')).toBe(true);

    const dfmPass = ren.evaluateDfm([{ mark: ceMark, params: {} }], 8.0);
    expect(dfmPass.level).toBe('pass');
    expect(dfmPass.minStrokeMm).toBeGreaterThanOrEqual(0.15);
  });

  it('places and deletes silkscreen primitives via task_module handlers', async () => {
    const code = readFileSync(TASK_MODULE_JS, 'utf8');
    const MM_TO_MIL = 1 / 0.0254;
    const SAMPLE_PNG_B64 =
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';

    const loadModule = eda => {
      const ctx = vm.createContext({
        eda,
        Buffer,
        Uint8Array,
        atob: s => Buffer.from(s, 'base64').toString('binary'),
        Blob: typeof Blob === 'function' ? Blob : undefined,
        Date, JSON, Math, Number, String, Map, Set, Object, Array, Error, TypeError, Promise,
      });
      vm.runInContext(`${code}\n;globalThis.__m = eprjphysTaskModule;`, ctx);
      return ctx.__m;
    };

    // 1) Top Silkscreen placement
    {
      const calls = { convert: [], create: [], select: [], zoom: [] };
      const mod = loadModule({
        pcb_MathPolygon: {
          convertImageToComplexPolygon: async (...args) => { calls.convert.push(args); return { polyId: 'CP_1' }; },
        },
        pcb_PrimitiveImage: {
          create: async (...args) => { calls.create.push(args); return { getState_PrimitiveId: () => 'IMG_1' }; },
        },
        pcb_SelectControl: { doSelectPrimitives: async ids => { calls.select.push(ids); } },
        dmt_EditorControl: { zoomToRegion: async (...args) => { calls.zoom.push(args); } },
      });
      const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
        pngBase64: SAMPLE_PNG_B64,
        widthMm: 12, heightMm: 6, xMm: 10, yMm: 20, layerId: 3, rotation: 90,
        mirror: false, lock: true, tolerance: 0.35, simplification: 0.5,
        smoothing: 0.8, despeckling: 2, whiteAsBackground: false, inversion: true,
      });
      const res = JSON.parse(env.eprjphysSilkscreenJson);
      expect(res.ok).toBe(true);
      expect(res.primitiveId).toBe('IMG_1');
      expect(res.layerId).toBe(3);
      expect(Math.abs(res.widthMil - 12 * MM_TO_MIL)).toBeLessThan(1e-3);
      expect(Math.abs(res.heightMil - 6 * MM_TO_MIL)).toBeLessThan(1e-3);
      expect(res.vectorizeParams).toEqual({
        tolerance: 0.35, simplification: 0.5, smoothing: 0.8,
        despeckling: 2, whiteAsBackground: false, inversion: true,
      });
      expect(calls.convert).toHaveLength(1);
      expect(calls.create).toHaveLength(1);
      expect(calls.create[0][3]).toBe(3);
      expect(calls.create[0][6]).toBe(90);
      expect(calls.create[0][8]).toBe(true);
    }

    // 2) Bottom Silkscreen placement
    {
      const createCalls = [];
      const mod = loadModule({
        pcb_MathPolygon: { convertImageToComplexPolygon: async () => ({ polyId: 'CP_2' }) },
        pcb_PrimitiveImage: {
          create: async (...args) => { createCalls.push(args); return { getState_PrimitiveId: () => 'IMG_BOT_1' }; },
        },
      });
      const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
        pngBase64: SAMPLE_PNG_B64, widthMm: 8, heightMm: 5, xMm: 15, yMm: 25,
        layer: 'bottom_silk', rotation: 0, mirror: true, lock: false, zoomToPlaced: false,
      });
      const res = JSON.parse(env.eprjphysSilkscreenJson);
      expect(res.ok).toBe(true);
      expect(res.layerId).toBe(4);
      expect(createCalls[0][3]).toBe(4);
      expect(createCalls[0][7]).toBe(true);
    }

    // 3) Missing host API fallback
    {
      const mod = loadModule({});
      const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
        pngBase64: SAMPLE_PNG_B64, widthMm: 10, heightMm: 5, xMm: 0, yMm: 0, layerId: 3,
      });
      const res = JSON.parse(env.eprjphysSilkscreenJson);
      expect(res.ok).toBe(false);
      expect(res.error).toBe('SILKSCREEN_IMAGE_API_UNAVAILABLE');
    }

    // 4) Delete handler
    {
      const deleted = [];
      const mod = loadModule({
        pcb_PrimitiveImage: {
          delete: async id => {
            if (id === 'IMG_BAD') throw new Error('not found');
            deleted.push(id);
            return true;
          },
        },
      });
      const resOk = JSON.parse((await mod.handlers['/bridge/eprjphys/silkscreen/delete']({
        primitiveIds: ['IMG_1', 'IMG_2'],
      })).eprjphysSilkscreenJson);
      expect(resOk.ok).toBe(true);
      expect(resOk.deletedIds).toEqual(['IMG_1', 'IMG_2']);
      expect(resOk.failedIds).toEqual([]);

      const resPart = JSON.parse((await mod.handlers['/bridge/eprjphys/silkscreen/delete']({
        primitiveIds: ['IMG_3', 'IMG_BAD'],
      })).eprjphysSilkscreenJson);
      expect(resPart.ok).toBe(false);
      expect(resPart.deletedIds).toEqual(['IMG_3']);
      expect(resPart.failedIds).toEqual(['IMG_BAD']);
    }
  });

  it('keeps watermark default-off with hot-reload and source-level lock modes', () => {
    const rawCode = readFileSync(WATERMARK_JS, 'utf8');
    const loadWatermark = overrideMode => {
      const code = overrideMode
        ? rawCode.replace(
          /const WATERMARK_SETTINGS_LOCK_MODE = '[^']+';/,
          `const WATERMARK_SETTINGS_LOCK_MODE = '${overrideMode}';`,
        )
        : rawCode;
      const store = new Map();
      const ctx = vm.createContext({
        window: {
          addEventListener: () => {},
          removeEventListener: () => {},
          localStorage: {
            getItem: k => (store.has(k) ? store.get(k) : null),
            setItem: (k, v) => { store.set(k, String(v)); },
            removeItem: k => { store.delete(k); },
          },
        },
        setInterval: () => 0, clearInterval: () => {}, setTimeout: () => 0, clearTimeout: () => {},
        Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
        Uint8Array, Int32Array,
      });
      vm.runInContext(`${code}\n;globalThis.__wm = EpWatermark;`, ctx);
      return ctx.__wm;
    };

    const wm = loadWatermark(null);
    expect(wm.getSettingsLockMode()).toBe('hidden');
    expect(wm.isEnabled()).toBe(false);
    expect(wm.weaveText('hello world')).toBe('hello world');

    wm.setEncodeFields({ build: '0.1.0', channel: 'dev', author: 'qa', project: 'pcb1', custom: 'tag' });
    wm.setEnabled(true);
    expect(wm.isEnabled()).toBe(true);
    const woven = wm.weaveText('hello world');
    expect(woven).not.toBe('hello world');

    wm.setEnabled(false);
    expect(wm.isEnabled()).toBe(false);
    expect(wm.weaveText('hello world')).toBe('hello world');

    expect(loadWatermark('unlocked').getSettingsLockMode()).toBe('unlocked');
    expect(loadWatermark('readonly').getSettingsLockMode()).toBe('readonly');
    expect(loadWatermark('hidden').getSettingsLockMode()).toBe('hidden');
  });

  it('validates remote solver engine URLs and rejects unsafe endpoints', () => {
    const ctx = vm.createContext({
      URL,
      Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError, Uint8Array,
      localStorage: { getItem: () => null, setItem: () => {} },
    });
    vm.runInContext(
      `${readFileSync(CORE_STATE_JS, 'utf8')}\n;`
      + 'globalThis.__parse = parseEngineEndpointUrl;'
      + 'globalThis.__isBlockedHttp = isBlockedPlainHttpRemoteUrl;',
      ctx,
    );
    const parse = ctx.__parse;
    const isBlockedHttp = ctx.__isBlockedHttp;

    expect(parse('')).toBe('http://127.0.0.1:49620');
    expect(parse('http://127.0.0.1:49620/')).toBe('http://127.0.0.1:49620');
    expect(parse('http://localhost:8080')).toBe('http://localhost:8080');
    expect(parse('https://192.168.1.50:49620')).toBe('https://192.168.1.50:49620');
    expect(parse('https://solver.example.com:8443/')).toBe('https://solver.example.com:8443');

    // Non-loopback plain HTTP is rejected by transport hardening
    expect(parse('http://192.168.1.50:49620')).toBeNull();
    expect(isBlockedHttp('http://192.168.1.50:49620')).toBe(true);

    for (const bad of [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'ftp://192.168.1.50:21',
      'http://user:pass@127.0.0.1:49620',
      'http://127.0.0.1:49620/api',
      'http://127.0.0.1:49620/?q=1',
      'not-a-url',
    ]) {
      expect(parse(bad)).toBeNull();
    }
  });

  it('generates valid QR codes, barcodes, layouts, polarity masks, XSS escaping, and workbench wiring', () => {
    const { cat, ren } = loadCatalogAndRenderer();

    const assertValidQrMatrix = qr => {
      const n = qr.size;
      expect(n).toBe(qr.version * 4 + 17);
      const m = qr.modules;
      expect(m).toHaveLength(n);
      for (const [r0, c0] of [[0, 0], [0, n - 7], [n - 7, 0]]) {
        for (let dr = 0; dr < 7; dr++) {
          for (let dc = 0; dc < 7; dc++) {
            const expectDark = dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4);
            expect(m[r0 + dr][c0 + dc]).toBe(expectDark ? 1 : 0);
          }
        }
      }
      for (let i = 0; i < 8; i++) {
        expect(m[7][i]).toBe(0);
        expect(m[i][7]).toBe(0);
      }
      for (let i = 8; i < n - 8; i++) {
        const exp = i % 2 === 0 ? 1 : 0;
        expect(m[6][i]).toBe(exp);
        expect(m[i][6]).toBe(exp);
      }
      expect(m[n - 8][8]).toBe(1);
    };

    for (const ecc of ['L', 'M', 'Q', 'H']) {
      const qr = cat.encodeQrMatrix('https://docs.example.com/pcb-v2?lang=zh&板卡=主控', ecc);
      assertValidQrMatrix(qr);
      expect(qr.ecc).toBe(ecc);
      expect(qr.version).toBeGreaterThanOrEqual(2);
      expect(qr.version).toBeLessThanOrEqual(15);
    }

    const qrMark = cat.getMarkById('qr_code');
    expect(qrMark.category).toBe('code_label');
    expect(qrMark.dynamicAspect).toBe(true);

    const catCases = [
      { params: { qrCategory: 'text', qrText: '测试板卡 REV 2.0' }, check: p => p.includes('测试板卡 REV 2.0') },
      { params: { qrCategory: 'url', qrUrl: 'github.com/eprjphys/board' }, check: p => p === 'https://github.com/eprjphys/board' },
      {
        params: { qrCategory: 'asset', assetName: 'PSU-CTRL', assetModel: 'EP-500', assetSn: 'SN9988', assetDate: '2026-12', assetFw: 'V2.3' },
        check: p => p.includes('设备: PSU-CTRL') && p.includes('SN: SN9988') && p.includes('固件: V2.3'),
      },
      {
        params: { qrCategory: 'vcard', vcName: 'Li Ming', vcOrg: 'EprjLab', vcTitle: 'EE', vcTel: '+86-13900001111', vcEmail: 'ee@test.cn', vcUrl: 'https://test.cn' },
        check: p => p.startsWith('BEGIN:VCARD') && p.includes('FN:Li Ming') && p.includes('TEL:+86-13900001111') && p.endsWith('END:VCARD'),
      },
      { params: { qrCategory: 'wifi', wifiSsid: 'Lab;WiFi', wifiAuth: 'WPA', wifiPass: 'p@ss:123' }, check: p => p === 'WIFI:T:WPA;S:Lab\\;WiFi;P:p@ss\\:123;;' },
      { params: { qrCategory: 'contact', contactType: 'tel', contactValue: '+86 400 800 1234' }, check: p => p === 'tel:+864008001234' },
      { params: { qrCategory: 'contact', contactType: 'mailto', contactValue: 'hw@example.com', contactSubject: 'Support' }, check: p => p === 'mailto:hw@example.com?subject=Support' },
      { params: { qrCategory: 'trace', traceBatch: 'LOT-99', traceOrder: 'WO-10', traceInspector: 'QA-1', traceDate: '2026-12-14' }, check: p => p.includes('LOT: LOT-99') && p.includes('WO: WO-10') && p.includes('QA: QA-1') },
    ];

    for (const tc of catCases) {
      const built = cat.buildQrPayload(tc.params);
      expect(tc.check(built.payload)).toBe(true);
      assertValidQrMatrix(cat.encodeQrMatrix(built.payload, 'M'));
      const svg = qrMark.renderSvg(tc.params);
      expect(svg.startsWith('<svg') && svg.endsWith('</svg>') && svg.includes('<path d="M')).toBe(true);
    }

    const bc128 = cat.encodeBarcode('SN-2026-0001', 'code128');
    expect(bc128.symbology).toBe('code128');
    expect(bc128.encodedText).toBe('SN-2026-0001');
    expect((bc128.totalModules - 2) % 11).toBe(0);
    expect(bc128.bars.length).toBeGreaterThanOrEqual(12);

    const bc39 = cat.encodeBarcode('pcb-rev2', 'code39');
    expect(bc39.encodedText).toBe('PCB-REV2');
    expect(bc39.hriText).toBe('*PCB-REV2*');
    expect(bc39.bars.length).toBe((bc39.encodedText.length + 2) * 5);

    expect(cat.encodeBarcode('400638133393', 'ean13').encodedText).toBe('4006381333931');
    expect(cat.encodeBarcode('400638133393', 'ean13').totalModules).toBe(95);
    expect(cat.encodeBarcode('690123456789', 'ean13').encodedText).toBe('6901234567892');

    const bcMark = cat.getMarkById('barcode');
    const qrAspects = {};
    for (const layout of ['code_only', 'code_top', 'code_bottom', 'code_left', 'code_right']) {
      const params = {
        qrCategory: 'url', qrUrl: 'https://example.com', layout,
        labelTitle: 'MAIN BOARD', labelSubtitle: 'REV 1.0', borderFrame: 'rounded',
      };
      const svg = qrMark.renderSvg(params);
      expect(svg.startsWith('<svg') && svg.endsWith('</svg>')).toBe(true);
      if (layout !== 'code_only') expect(svg).toContain('MAIN BOARD');
      const composed = ren.composeStripSvg([{ mark: qrMark, params }], { heightMm: 12 });
      qrAspects[layout] = composed.widthMm / composed.heightMm;
      expect(Math.abs(qrAspects[layout] - (composed.viewBoxW / composed.viewBoxH))).toBeLessThan(1e-3);
    }
    expect(qrAspects.code_left).toBeGreaterThan(qrAspects.code_only * 1.4);
    expect(qrAspects.code_right).toBeGreaterThan(qrAspects.code_only * 1.4);
    expect(qrAspects.code_top).toBeLessThan(qrAspects.code_only);
    expect(qrAspects.code_bottom).toBeLessThan(qrAspects.code_only);

    expect(qrMark.renderSvg({ qrCategory: 'text', qrText: 'INV', polarity: 'inverted', layout: 'code_only' }))
      .toContain('<mask id="silk-qr-inv-');
    expect(bcMark.renderSvg({ symbology: 'code128', barcodeValue: 'TEST-01', polarity: 'inverted', layout: 'code_left' }))
      .toContain('<mask id="silk-bc-inv-');

    const xss = '<script>alert(1)</script>&';
    const xssQr = qrMark.renderSvg({ qrCategory: 'text', qrText: 'SAFE', layout: 'code_top', labelTitle: xss });
    expect(xssQr).not.toContain('<script>');
    expect(xssQr).toContain('&lt;script&gt;');
    const xssBc = bcMark.renderSvg({ symbology: 'code128', barcodeValue: 'ABC-123', layout: 'code_bottom', labelTitle: xss });
    expect(xssBc).not.toContain('<script>');
    expect(xssBc).toContain('&lt;script&gt;');

    const dfmSmallQr = ren.evaluateDfm(
      [{ mark: qrMark, params: { qrCategory: 'url', qrUrl: 'https://example.com', layout: 'code_only' } }],
      4.0,
    );
    expect(dfmSmallQr.level).toBe('warn');
    expect(dfmSmallQr.checks.some(c => c.code === 'STATUTORY_MIN_HEIGHT')).toBe(true);

    // Workbench HTML/CSS/JS wiring
    const wbHtml = readFileSync(resolve(SRC_DIR, 'html/silkscreen_workbench.html'), 'utf8');
    const wbJs = readFileSync(resolve(SRC_DIR, 'js/silkscreen_workbench.js'), 'utf8');
    const wbCss = readFileSync(resolve(SRC_DIR, 'css/silkscreen_workbench.css'), 'utf8');
    expect(wbHtml).toContain('silkParamSummary');
    expect(wbHtml).toContain('二维码 / 条形码');
    expect(wbJs).toContain('updateParamSummary');
    expect(wbJs).toContain('isParamVisible');
    expect(wbJs).toContain('qr_code');
    expect(wbCss).toContain('.silk-param-summary');
    expect(wbCss).toContain('.silk-param-field.full-width');
  });
});

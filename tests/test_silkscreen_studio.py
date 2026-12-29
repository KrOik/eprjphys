"""Tests for Silkscreen Compliance Studio catalog, renderer, bridge, and assembled iframe."""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FETCH_SVGS_PY = REPO_ROOT / "scripts" / "fetch_silkscreen_svgs.py"
EXT_DIR = REPO_ROOT / "jlc-extension"
CATALOG_JS = EXT_DIR / "iframe" / "src" / "js" / "silkscreen_catalog.js"
RENDERER_JS = EXT_DIR / "iframe" / "src" / "js" / "silkscreen_renderer.js"
CORE_STATE_JS = EXT_DIR / "iframe" / "src" / "js" / "core_state.js"
WATERMARK_JS = EXT_DIR / "iframe" / "src" / "js" / "telemetry_watermark.js"
SHELL_CSS = EXT_DIR / "iframe" / "src" / "css" / "shell.css"
MANIFEST_JSON = EXT_DIR / "assets" / "silkscreen_sources" / "manifest.json"
TASK_MODULE_JS = EXT_DIR / "task_module.js"
INDEX_HTML = EXT_DIR / "iframe" / "index.html"

_CATALOG_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');
const manifest = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const ctx = vm.createContext({
  Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
});
vm.runInContext(code + '\n;globalThis.__cat = SilkscreenCatalog;', ctx);
const cat = ctx.__cat;

assert.ok(cat && typeof cat === 'object', 'SilkscreenCatalog must be defined');
assert.ok(Array.isArray(cat.CATEGORIES), 'CATEGORIES must be an array');
assert.equal(cat.CATEGORIES.length, 7, 'expected 7 categories');

const catIds = new Set(cat.CATEGORIES.map((c) => c.id));
for (const expectedCat of [
  'regional', 'environmental', 'safety', 'quality_iso', 'pcb_mfg', 'code_label', 'custom',
]) {
  assert.ok(catIds.has(expectedCat), 'missing category: ' + expectedCat);
}

const REGULATED_CATS = new Set(['regional', 'environmental', 'safety']);
const ALLOWED_PARAMETRIC = new Set([
  'qc_pass', 'quality_test_pass', 'iso_custom', 'ul_94v0', 'ipc_a_610',
  'reflow_dir', 'pin1_marker', 'warranty_void', 'board_info_plate',
  'qr_code', 'barcode',
]);

assert.ok(Array.isArray(cat.MARKS), 'MARKS must be an array');
assert.ok(cat.MARKS.length >= 37, 'expected >= 37 marks, got ' + cat.MARKS.length);

const seenIds = new Set();
let officialCount = 0;
let parametricCount = 0;

for (const mark of cat.MARKS) {
  assert.ok(typeof mark.id === 'string' && mark.id.length > 0, 'mark.id missing');
  assert.ok(!seenIds.has(mark.id), 'duplicate mark id: ' + mark.id);
  seenIds.add(mark.id);

  assert.ok(typeof mark.name === 'string' && mark.name.length > 0, 'mark.name missing: ' + mark.id);
  assert.ok(
    typeof mark.nameEn === 'string' && mark.nameEn.length > 0,
    'mark.nameEn missing: ' + mark.id,
  );
  assert.ok(catIds.has(mark.category), 'invalid category on ' + mark.id + ': ' + mark.category);
  assert.ok(
    typeof mark.aspect === 'number' && Number.isFinite(mark.aspect) && mark.aspect > 0,
    'invalid aspect on ' + mark.id,
  );
  assert.ok(
    typeof mark.minHeightMm === 'number'
      && Number.isFinite(mark.minHeightMm)
      && mark.minHeightMm > 0,
    'invalid minHeightMm on ' + mark.id,
  );
  assert.ok(
    typeof mark.minStrokeRatio === 'number'
      && Number.isFinite(mark.minStrokeRatio)
      && mark.minStrokeRatio > 0,
    'invalid minStrokeRatio on ' + mark.id,
  );
  assert.equal(typeof mark.renderSvg, 'function', 'renderSvg must be function on ' + mark.id);

  const svg = mark.renderSvg();
  assert.equal(typeof svg, 'string', 'renderSvg must return string on ' + mark.id);
  const trimmed = svg.trim();
  assert.ok(trimmed.startsWith('<svg'), 'SVG must start with <svg on ' + mark.id);
  assert.ok(trimmed.endsWith('</svg>'), 'SVG must end with </svg> on ' + mark.id);
  assert.ok(
    trimmed.includes('http://www.w3.org/2000/svg'),
    'SVG missing xmlns on ' + mark.id,
  );
  assert.ok(trimmed.includes('viewBox='), 'SVG missing viewBox on ' + mark.id);

  // Strict provenance guard: zero hand-drawn regulatory/environmental/safety marks.
  if (REGULATED_CATS.has(mark.category)) {
    assert.equal(
      mark.sourceOrigin,
      'official_svg',
      'regulated mark must use official_svg: ' + mark.id,
    );
  }
  if (mark.sourceOrigin === 'official_svg') {
    officialCount += 1;
    assert.ok(
      typeof mark.sourceLabel === 'string' && mark.sourceLabel.length > 0,
      'official_svg mark missing sourceLabel: ' + mark.id,
    );
    assert.ok(
      typeof mark.sourceUrl === 'string' && mark.sourceUrl.startsWith('https://'),
      'official_svg mark missing HTTPS sourceUrl: ' + mark.id,
    );
    assert.ok(
      typeof mark.specUrl === 'string' && mark.specUrl.startsWith('https://'),
      'official_svg mark missing HTTPS specUrl: ' + mark.id,
    );
    const entry = manifest.marks[mark.id];
    assert.ok(entry, 'official_svg mark missing from manifest.json: ' + mark.id);
    assert.equal(
      svg,
      entry.processed_svg,
      'catalog SVG does not match manifest processed_svg verbatim for ' + mark.id,
    );
    assert.ok(
      svg.includes('<mask ') && svg.includes('mask="url(#silk-m-'),
      'official_svg must use <mask> true alpha cutout: ' + mark.id,
    );
  } else {
    assert.equal(
      mark.sourceOrigin,
      'parametric_template',
      'unexpected sourceOrigin on ' + mark.id + ': ' + mark.sourceOrigin,
    );
    assert.ok(
      ALLOWED_PARAMETRIC.has(mark.id),
      'non-allowlisted parametric mark: ' + mark.id,
    );
    parametricCount += 1;
  }
}

for (const manifestId of Object.keys(manifest.marks)) {
  const m = cat.getMarkById(manifestId);
  assert.ok(m, 'manifest official mark missing from catalog: ' + manifestId);
  assert.equal(m.sourceOrigin, 'official_svg');
}

const requiredMarks = [
  'esd_sensitive', 'do_not_touch', 'high_voltage', 'qc_pass', 'quality_test_pass',
  'ce', 'ccc', 'ul_listed', 'weee', 'rohs', 'china_rohs_e', 'china_rohs_50',
  'recycling', 'oshw', 'iso_logo', 'iso_custom', 'board_info_plate',
  'qr_code', 'barcode',
];
for (const id of requiredMarks) {
  assert.ok(seenIds.has(id), 'missing required mark: ' + id);
  assert.equal(cat.getMarkById(id).id, id, 'getMarkById failed for ' + id);
}

assert.ok(Array.isArray(cat.PRESETS), 'PRESETS must be an array');
assert.equal(cat.PRESETS.length, 6, 'expected 6 presets');
for (const preset of cat.PRESETS) {
  assert.ok(typeof preset.id === 'string' && preset.id.length > 0, 'preset.id missing');
  assert.ok(typeof preset.name === 'string' && preset.name.length > 0, 'preset.name missing');
  assert.ok(
    typeof preset.defaultHeightMm === 'number' && preset.defaultHeightMm > 0,
    'preset.defaultHeightMm invalid: ' + preset.id,
  );
  assert.ok(
    Array.isArray(preset.markIds) && preset.markIds.length > 0,
    'preset.markIds empty: ' + preset.id,
  );
  for (const mid of preset.markIds) {
    assert.ok(cat.getMarkById(mid), 'preset ' + preset.id + ' references unknown mark ' + mid);
  }
}

assert.ok(cat.getMarksByCategory('regional').length >= 9, 'expected >= 9 regional marks');
assert.ok(cat.searchMarks('CE').some((m) => m.id === 'ce'), 'searchMarks("CE") should find ce');

// True alpha cutout verification for CCC and UL (no white-on-white blob)
for (const id of ['ccc', 'ul_listed']) {
  const s = cat.getMarkById(id).renderSvg();
  assert.ok(s.includes('<mask id="silk-m-' + id + '"'), id + ' missing <mask>');
  assert.ok(
    s.includes('fill="currentColor" mask="url(#silk-m-' + id + ')"'),
    id + ' missing masked rect',
  );
  assert.ok(
    s.includes('fill="black"') || s.includes('fill:black'),
    id + ' missing black cutout inside mask',
  );
}

// Dynamic parameter rendering
const qcSvg = cat.getMarkById('qc_pass').renderSvg({ title: 'QC OK', sub: '2027-03' });
assert.ok(qcSvg.includes('QC OK') && qcSvg.includes('2027-03'), 'qc_pass dynamic params failed');

const isoCustomSvg = cat.getMarkById('iso_custom').renderSvg({
  code: 'ISO 27001', year: '2022', sub: 'VERIFIED',
});
assert.ok(
  isoCustomSvg.includes('ISO 27001') && isoCustomSvg.includes('2022'),
  'iso_custom dynamic params failed',
);

const plateSvg = cat.getMarkById('board_info_plate').renderSvg({
  model: 'CTRL-X1', rev: 'V2.1', date: '2026-12', rating: '24V 5A', flammability: 'UL 94V-0',
});
assert.ok(
  plateSvg.includes('CTRL-X1') && plateSvg.includes('V2.1') && plateSvg.includes('24V 5A'),
  'board_info_plate dynamic params failed',
);

// Single-pass XSS escaping in dynamic parameters (no raw <script>, no double-escaping)
const xssPayload = '<script>alert("xss")</script>&\'';
for (const [id, params] of [
  ['qc_pass', { title: xssPayload, sub: xssPayload }],
  ['iso_custom', { code: xssPayload, year: '2025', sub: xssPayload }],
  ['board_info_plate', { model: xssPayload, rev: 'R1', date: '2026', rating: '5V' }],
]) {
  const rendered = cat.getMarkById(id).renderSvg(params);
  assert.ok(!rendered.includes('<script>'), 'raw <script> leaked in ' + id);
  assert.ok(rendered.includes('&lt;script&gt;'), 'expected escaped &lt;script&gt; in ' + id);
  assert.ok(!rendered.includes('&amp;lt;'), 'double-escaping detected in ' + id);
}

process.stdout.write(JSON.stringify({
  ok: true,
  markCount: cat.MARKS.length,
  officialCount,
  parametricCount,
  presetCount: cat.PRESETS.length,
  categoryCount: cat.CATEGORIES.length,
}) + '\n');
"""

_RENDERER_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const catCode = fs.readFileSync(process.argv[2], 'utf8');
const renCode = fs.readFileSync(process.argv[3], 'utf8');
const ctx = vm.createContext({
  Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError, Promise,
});
vm.runInContext(
  catCode + '\n' + renCode
    + '\n;globalThis.__cat = SilkscreenCatalog; globalThis.__ren = SilkscreenRenderer;',
  ctx,
);
const cat = ctx.__cat;
const ren = ctx.__ren;

assert.ok(ren && typeof ren === 'object', 'SilkscreenRenderer must be defined');
assert.equal(typeof ren.composeStripSvg, 'function');
assert.equal(typeof ren.evaluateDfm, 'function');
assert.equal(typeof ren.rasterizeSvgToPng, 'function');
assert.equal(typeof ren.processCustomImage, 'function');

const ceMark = cat.getMarkById('ce');
const rohsMark = cat.getMarkById('rohs');
const items = [{ mark: ceMark, params: {} }, { mark: rohsMark, params: {} }];

// Horizontal strip
const hStrip = ren.composeStripSvg(items, {
  heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: false, inverted: false,
});
assert.ok(hStrip.svg.trim().startsWith('<svg') && hStrip.svg.trim().endsWith('</svg>'));
assert.ok(Math.abs(hStrip.heightMm - 6) < 0.05, 'horizontal heightMm mismatch: ' + hStrip.heightMm);
assert.ok(hStrip.widthMm > 6, 'horizontal widthMm should exceed single height: ' + hStrip.widthMm);
assert.ok(hStrip.viewBoxW > 0 && hStrip.viewBoxH > 0);

// Vertical strip
const vStrip = ren.composeStripSvg(items, {
  heightMm: 6, gapMm: 1.5, orientation: 'vertical', border: false, inverted: false,
});
assert.ok(vStrip.svg.trim().startsWith('<svg') && vStrip.svg.trim().endsWith('</svg>'));
assert.ok(vStrip.heightMm > 12, 'vertical heightMm should be > 12, got ' + vStrip.heightMm);
assert.ok(vStrip.widthMm > 0 && vStrip.widthMm < hStrip.widthMm);

// Bordered strip
const bStrip = ren.composeStripSvg(items, {
  heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: true, inverted: false, paddingMm: 0.8,
});
assert.ok(bStrip.widthMm > hStrip.widthMm + 1.0, 'bordered widthMm should include padding');
assert.ok(bStrip.heightMm > hStrip.heightMm + 1.0, 'bordered heightMm should include padding');

// 2x2 rectangular corner grid layout & exact aspect ratio preservation across mixed-aspect marks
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
  assert.ok(res.svg.trim().startsWith('<svg') && res.svg.trim().endsWith('</svg>'));
  assert.ok(
    res.svg.includes('preserveAspectRatio="xMidYMid meet"'),
    orient + ' missing aspect guard',
  );
  const mmAspect = res.widthMm / res.heightMm;
  const vbAspect = res.viewBoxW / res.viewBoxH;
  assert.ok(
    Math.abs(mmAspect - vbAspect) < 1e-4,
    orient + ' aspect ratio mismatch: mm=' + mmAspect + ' vb=' + vbAspect,
  );
  if (orient === 'grid_2x2') {
    assert.ok(
      Math.abs(res.heightMm - (6 * 2 + 1.5)) < 0.05,
      'grid_2x2 heightMm should be 2 rows + gap: ' + res.heightMm,
    );
  }
}

// Inverted strip
const invStrip = ren.composeStripSvg(items, {
  heightMm: 6, gapMm: 1.5, orientation: 'horizontal', border: false, inverted: true, paddingMm: 0.8,
});
assert.ok(invStrip.svg.trim().startsWith('<svg') && invStrip.svg.trim().endsWith('</svg>'));
assert.ok(invStrip.widthMm > hStrip.widthMm, 'inverted badge should include padding');
assert.notEqual(invStrip.svg, hStrip.svg, 'inverted SVG must differ from normal SVG');

// DFM: CE < 5 mm triggers STATUTORY_MIN_HEIGHT
const dfmSmallCe = ren.evaluateDfm([{ mark: ceMark, params: {} }], 3.5);
assert.equal(dfmSmallCe.level, 'warn', 'CE at 3.5mm should warn');
assert.ok(
  dfmSmallCe.checks.some((c) => c.code === 'STATUTORY_MIN_HEIGHT' && c.markId === 'ce'),
  'expected STATUTORY_MIN_HEIGHT for ce: ' + JSON.stringify(dfmSmallCe),
);

// DFM: thin stroke < 0.15 mm triggers JLC_MIN_STROKE_015MM
const thinMark = {
  id: 'synthetic_thin',
  name: 'Synthetic Thin',
  minHeightMm: 1,
  minStrokeRatio: 0.05,
  renderSvg: () => '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"></svg>',
};
const dfmThin = ren.evaluateDfm([{ mark: thinMark, params: {} }], 2.0);
assert.equal(dfmThin.level, 'warn', 'thin stroke 0.10mm should warn');
assert.ok(dfmThin.minStrokeMm < 0.15, 'expected minStrokeMm < 0.15');
assert.ok(
  dfmThin.checks.some((c) => c.code === 'JLC_MIN_STROKE_015MM'),
  'expected JLC_MIN_STROKE_015MM: ' + JSON.stringify(dfmThin),
);

// DFM: CE at 8 mm passes
const dfmPass = ren.evaluateDfm([{ mark: ceMark, params: {} }], 8.0);
assert.equal(dfmPass.level, 'pass', 'CE at 8mm should pass: ' + JSON.stringify(dfmPass));
assert.ok(dfmPass.minStrokeMm >= 0.15, 'expected minStrokeMm >= 0.15 at 8mm');

process.stdout.write(JSON.stringify({
  ok: true,
  hWidthMm: hStrip.widthMm,
  vHeightMm: vStrip.heightMm,
  dfmPassLevel: dfmPass.level,
}) + '\n');
"""

_BRIDGE_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');
const MM_TO_MIL = 1 / 0.0254;
const SAMPLE_PNG_B64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';

function loadModule(eda) {
  const ctx = vm.createContext({
    eda,
    Buffer,
    Uint8Array,
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    Blob: typeof Blob === 'function' ? Blob : undefined,
    Date, JSON, Math, Number, String, Map, Set, Object, Array, Error, TypeError, Promise,
  });
  vm.runInContext(code + '\n;globalThis.__m = eprjphysTaskModule;', ctx);
  return ctx.__m;
}

(async () => {
  const out = {};

  // 1) Top Silkscreen placement (layerId=3) + mm->mil conversion + args verification
  {
    const calls = { convert: [], create: [], select: [], zoom: [] };
    const eda = {
      pcb_MathPolygon: {
        convertImageToComplexPolygon: async (...args) => {
          calls.convert.push(args);
          return { polyId: 'CP_1' };
        },
      },
      pcb_PrimitiveImage: {
        create: async (...args) => {
          calls.create.push(args);
          return { getState_PrimitiveId: () => 'IMG_1' };
        },
      },
      pcb_SelectControl: {
        doSelectPrimitives: async (ids) => { calls.select.push(ids); },
      },
      dmt_EditorControl: {
        zoomToRegion: async (...args) => { calls.zoom.push(args); },
      },
    };
    const mod = loadModule(eda);
    const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
      pngBase64: SAMPLE_PNG_B64,
      widthMm: 12,
      heightMm: 6,
      xMm: 10,
      yMm: 20,
      layerId: 3,
      rotation: 90,
      mirror: false,
      lock: true,
      tolerance: 0.35,
      simplification: 0.5,
      smoothing: 0.8,
      despeckling: 2,
      whiteAsBackground: false,
      inversion: true,
    });
    const res = JSON.parse(env.eprjphysSilkscreenJson);
    assert.equal(res.ok, true, JSON.stringify(res));
    assert.equal(res.primitiveId, 'IMG_1');
    assert.equal(res.layerId, 3);
    assert.ok(Math.abs(res.widthMil - 12 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(res.heightMil - 6 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(res.xMil - 10 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(res.yMil - 20 * MM_TO_MIL) < 1e-3);
    assert.deepEqual(res.vectorizeParams, {
      tolerance: 0.35,
      simplification: 0.5,
      smoothing: 0.8,
      despeckling: 2,
      whiteAsBackground: false,
      inversion: true,
    });

    assert.equal(calls.convert.length, 1);
    const cArgs = calls.convert[0];
    assert.ok(cArgs[0], 'convertImageToComplexPolygon expects image blob/bytes');
    assert.ok(Math.abs(cArgs[1] - 12 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(cArgs[2] - 6 * MM_TO_MIL) < 1e-3);
    assert.equal(cArgs[3], 0.35);
    assert.equal(cArgs[4], 0.5);
    assert.equal(cArgs[5], 0.8);
    assert.equal(cArgs[6], 2);
    assert.equal(cArgs[7], false);
    assert.equal(cArgs[8], true);

    assert.equal(calls.create.length, 1);
    const pArgs = calls.create[0];
    assert.ok(Math.abs(pArgs[0] - 10 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(pArgs[1] - 20 * MM_TO_MIL) < 1e-3);
    assert.deepEqual(pArgs[2], { polyId: 'CP_1' });
    assert.equal(pArgs[3], 3);
    assert.ok(Math.abs(pArgs[4] - 12 * MM_TO_MIL) < 1e-3);
    assert.ok(Math.abs(pArgs[5] - 6 * MM_TO_MIL) < 1e-3);
    assert.equal(pArgs[6], 90);
    assert.equal(pArgs[7], false);
    assert.equal(pArgs[8], true);
    out.topPlace = true;
  }

  // 2) Bottom Silkscreen placement via layer alias + mirror=true
  {
    const createCalls = [];
    const eda = {
      pcb_MathPolygon: {
        convertImageToComplexPolygon: async () => ({ polyId: 'CP_2' }),
      },
      pcb_PrimitiveImage: {
        create: async (...args) => {
          createCalls.push(args);
          return { getState_PrimitiveId: () => 'IMG_BOT_1' };
        },
      },
    };
    const mod = loadModule(eda);
    const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
      pngBase64: SAMPLE_PNG_B64,
      widthMm: 8,
      heightMm: 5,
      xMm: 15,
      yMm: 25,
      layer: 'bottom_silk',
      rotation: 0,
      mirror: true,
      lock: false,
      zoomToPlaced: false,
    });
    const res = JSON.parse(env.eprjphysSilkscreenJson);
    assert.equal(res.ok, true, JSON.stringify(res));
    assert.equal(res.layerId, 4);
    assert.equal(createCalls.length, 1);
    assert.equal(createCalls[0][3], 4);
    assert.equal(createCalls[0][7], true);
    out.bottomPlace = true;
  }

  // 3) Missing host API fallback -> SILKSCREEN_IMAGE_API_UNAVAILABLE
  {
    const mod = loadModule({});
    const env = await mod.handlers['/bridge/eprjphys/silkscreen/place']({
      pngBase64: SAMPLE_PNG_B64,
      widthMm: 10,
      heightMm: 5,
      xMm: 0,
      yMm: 0,
      layerId: 3,
    });
    const res = JSON.parse(env.eprjphysSilkscreenJson);
    assert.equal(res.ok, false);
    assert.equal(res.error, 'SILKSCREEN_IMAGE_API_UNAVAILABLE');
    out.apiUnavailableFallback = true;
  }

  // 4) Delete handler (full success + partial failure)
  {
    const deleted = [];
    const eda = {
      pcb_PrimitiveImage: {
        delete: async (id) => {
          if (id === 'IMG_BAD') {
            throw new Error('not found');
          }
          deleted.push(id);
          return true;
        },
      },
    };
    const mod = loadModule(eda);

    const envOk = await mod.handlers['/bridge/eprjphys/silkscreen/delete']({
      primitiveIds: ['IMG_1', 'IMG_2'],
    });
    const resOk = JSON.parse(envOk.eprjphysSilkscreenJson);
    assert.equal(resOk.ok, true, JSON.stringify(resOk));
    assert.deepEqual(resOk.deletedIds, ['IMG_1', 'IMG_2']);
    assert.deepEqual(resOk.failedIds, []);

    const envPart = await mod.handlers['/bridge/eprjphys/silkscreen/delete']({
      primitiveIds: ['IMG_3', 'IMG_BAD'],
    });
    const resPart = JSON.parse(envPart.eprjphysSilkscreenJson);
    assert.equal(resPart.ok, false, JSON.stringify(resPart));
    assert.deepEqual(resPart.deletedIds, ['IMG_3']);
    assert.deepEqual(resPart.failedIds, ['IMG_BAD']);
    out.deleteHandler = true;
  }

  process.stdout.write(JSON.stringify(out) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _run_node(tmp_path: Path, filename: str, script: str, *args: Path) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = tmp_path / filename
    harness.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), *(str(a) for a in args)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    return json.loads(proc.stdout.strip())


def _load_fetch_silkscreen_module():
    spec = importlib.util.spec_from_file_location("fetch_silkscreen_svgs_under_test", FETCH_SVGS_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.node
def test_silkscreen_catalog_completeness_and_svg_rendering(tmp_path: Path) -> None:
    assert MANIFEST_JSON.is_file(), f"missing official SVG manifest: {MANIFEST_JSON}"
    fetcher = _load_fetch_silkscreen_module()
    manifest = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
    marks_map = manifest["marks"]
    assert manifest["fetched_count"] == len(marks_map) >= 26
    processed_dir = MANIFEST_JSON.parent / "processed"
    for mid, entry in marks_map.items():
        assert len(entry["sha256"]) == 64
        assert entry["source_url"].startswith("https://")
        assert entry["spec_url"].startswith("https://")
        fetcher.validate_license_hint(entry.get("license_hint"), mid)
        svg_file = processed_dir / f"{mid}.svg"
        assert svg_file.is_file(), f"missing processed SVG file: {svg_file}"
        assert svg_file.read_text(encoding="utf-8").strip() == entry["processed_svg"].strip()

    result = _run_node(tmp_path, "catalog_harness.cjs", _CATALOG_HARNESS, CATALOG_JS, MANIFEST_JSON)
    assert result["ok"] is True
    assert result["markCount"] == len(marks_map) + 11
    assert result["officialCount"] == len(marks_map)
    assert result["parametricCount"] == 11
    assert result["presetCount"] == 6
    assert result["categoryCount"] == 7


@pytest.mark.node
def test_silkscreen_renderer_compose_and_dfm(tmp_path: Path) -> None:
    result = _run_node(tmp_path, "renderer_harness.cjs", _RENDERER_HARNESS, CATALOG_JS, RENDERER_JS)
    assert result["ok"] is True
    assert result["dfmPassLevel"] == "pass"


@pytest.mark.node
def test_task_module_silkscreen_place_and_delete(tmp_path: Path) -> None:
    result = _run_node(tmp_path, "bridge_harness.cjs", _BRIDGE_HARNESS, TASK_MODULE_JS)
    assert result == {
        "topPlace": True,
        "bottomPlace": True,
        "apiUnavailableFallback": True,
        "deleteHandler": True,
    }


def test_assembled_iframe_silkscreen_contract() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'data-tool-view="silkscreen"',
        "silkscreenWorkbenchPanel",
        "SilkscreenCatalog",
        "SilkscreenRenderer",
        "SilkscreenWorkbench",
        "attachSplitter",
        "引擎地址",
        "eds-path-masked",
        "silkBoardCanvas",
        "silkDropzone",
        "来源与参考",
        "清理本地缓存",
        "jlc-tree-group-hdr",
        "jlc-tree-sub-hdr",
        "collapsedRuleGroups",
        "aria-expanded",
        "color-scheme: dark",
        "select option",
        "select optgroup",
    ):
        assert token in html_text, f"assembled iframe/index.html missing {token}"

    for forbidden in (
        "嘉立创官方",
        "嘉立创推荐",
        "工艺与法规通过",
        "已验证官方参考域名",
        "反白徽章",
        "重置本地缓存密钥",
        'id="rotateVaultKey"',
    ):
        assert forbidden not in html_text, (
            f"assembled iframe/index.html must not contain removed/forbidden text: {forbidden}"
        )

    shell_css = SHELL_CSS.read_text(encoding="utf-8")
    assert "color-scheme: dark" in shell_css
    assert "color-scheme: light" in shell_css
    assert "select option" in shell_css
    assert "select optgroup" in shell_css


_WATERMARK_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const rawCode = fs.readFileSync(process.argv[2], 'utf8');

function loadWatermark(overrideMode) {
  const code = overrideMode
    ? rawCode.replace(
        /const WATERMARK_SETTINGS_LOCK_MODE = '[^']+';/,
        "const WATERMARK_SETTINGS_LOCK_MODE = '" + overrideMode + "';",
      )
    : rawCode;
  const store = new Map();
  const ctx = vm.createContext({
    window: {
      addEventListener: () => {},
      removeEventListener: () => {},
      localStorage: {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => { store.set(k, String(v)); },
        removeItem: (k) => { store.delete(k); },
      },
    },
    setInterval: () => 0,
    clearInterval: () => {},
    setTimeout: () => 0,
    clearTimeout: () => {},
    Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
    Uint8Array, Int32Array,
  });
  vm.runInContext(code + '\n;globalThis.__wm = EpWatermark;', ctx);
  return ctx.__wm;
}

// 1) Default OFF + hidden lock mode
const wm = loadWatermark(null);
assert.equal(wm.getSettingsLockMode(), 'hidden');
assert.equal(wm.isEnabled(), false, 'watermark must default OFF');
assert.equal(wm.weaveText('hello world'), 'hello world', 'weaveText must no-op when OFF');

// 2) Hot-enable + custom encode fields
wm.setEncodeFields({
  build: '0.1.0', channel: 'dev', author: 'qa', project: 'pcb1', custom: 'tag',
});
wm.setEnabled(true);
assert.equal(wm.isEnabled(), true);
const woven = wm.weaveText('hello world');
assert.notEqual(woven, 'hello world', 'weaveText must weave when enabled');
assert.ok(woven.includes('hello world') || woven.length > 'hello world'.length);

// 3) Hot-disable immediately restores no-op
wm.setEnabled(false);
assert.equal(wm.isEnabled(), false);
assert.equal(wm.weaveText('hello world'), 'hello world', 'weaveText must no-op after hot-disable');

// 4) Source-level lock modes: unlocked, readonly, and hidden
assert.equal(loadWatermark('unlocked').getSettingsLockMode(), 'unlocked');
assert.equal(loadWatermark('readonly').getSettingsLockMode(), 'readonly');
assert.equal(loadWatermark('hidden').getSettingsLockMode(), 'hidden');

process.stdout.write(JSON.stringify({ ok: true }) + '\n');
"""


@pytest.mark.node
def test_watermark_default_off_hot_reload_and_lock_modes(tmp_path: Path) -> None:
    result = _run_node(tmp_path, "watermark_harness.cjs", _WATERMARK_HARNESS, WATERMARK_JS)
    assert result == {"ok": True}


_REMOTE_URL_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');
const ctx = vm.createContext({
  URL,
  Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
  Uint8Array,
  localStorage: { getItem: () => null, setItem: () => {} },
});
vm.runInContext(code + '\n;globalThis.__parse = parseEngineEndpointUrl;', ctx);
const parse = ctx.__parse;

assert.equal(parse(''), 'http://127.0.0.1:49620');
assert.equal(parse('http://127.0.0.1:49620/'), 'http://127.0.0.1:49620');
assert.equal(parse('http://localhost:8080'), 'http://localhost:8080');
assert.equal(parse('https://192.168.1.50:49620'), 'https://192.168.1.50:49620');
assert.equal(parse('https://solver.example.com:8443/'), 'https://solver.example.com:8443');

// Unsafe / malformed endpoints (including non-loopback plain HTTP) must be rejected
for (const bad of [
  'http://192.168.1.50:49620',
  'javascript:alert(1)',
  'file:///etc/passwd',
  'ftp://192.168.1.50:21',
  'http://user:pass@127.0.0.1:49620',
  'http://127.0.0.1:49620/api',
  'http://127.0.0.1:49620/?q=1',
  'not-a-url',
]) {
  assert.equal(parse(bad), null, 'expected null for unsafe/invalid endpoint: ' + bad);
}

process.stdout.write(JSON.stringify({ ok: true }) + '\n');
"""


@pytest.mark.node
def test_remote_solver_engine_url_validation(tmp_path: Path) -> None:
    result = _run_node(tmp_path, "remote_url_harness.cjs", _REMOTE_URL_HARNESS, CORE_STATE_JS)
    assert result == {"ok": True}


@pytest.mark.integration
def test_canonical_upload_digest_cache_hit_on_reopened_zip() -> None:
    from eprjphys.server.http_bridge import _canonical_upload_digest

    def _build_zip(ts: tuple[int, int, int, int, int, int], reverse: bool = False) -> bytes:
        buf = io.BytesIO()
        entries = [
            ("project.json", b'{"name":"demo"}'),
            ("PCB/1.epcb", b'["TRACK",0,0,100,100]'),
        ]
        if reverse:
            entries = list(reversed(entries))
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, payload in entries:
                info = zipfile.ZipInfo(name, date_time=ts)
                zf.writestr(info, payload)
        return buf.getvalue()

    zip_open_1 = _build_zip((2026, 12, 14, 10, 0, 0), reverse=False)
    zip_open_2 = _build_zip((2026, 12, 14, 10, 5, 30), reverse=True)
    assert zip_open_1 != zip_open_2, "raw ZIP bytes should differ across re-export timestamps"
    assert _canonical_upload_digest(zip_open_1) == _canonical_upload_digest(zip_open_2)


_QR_BARCODE_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const catCode = fs.readFileSync(process.argv[2], 'utf8');
const renCode = fs.readFileSync(process.argv[3], 'utf8');
const ctx = vm.createContext({
  Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
  encodeURIComponent, parseInt, isFinite,
});
vm.runInContext(
  catCode + '\n' + renCode
    + '\n;globalThis.__cat = SilkscreenCatalog; globalThis.__ren = SilkscreenRenderer;',
  ctx,
);
const cat = ctx.__cat;
const ren = ctx.__ren;

// 1) Verify QR Code finder patterns, separators, timing patterns, dark module across ECC levels
function assertValidQrMatrix(qr) {
  const n = qr.size;
  assert.equal(n, qr.version * 4 + 17, 'QR size must be 4*version + 17');
  const m = qr.modules;
  assert.equal(m.length, n);
  // Check 3 finder patterns (7x7)
  const origins = [[0, 0], [0, n - 7], [n - 7, 0]];
  for (const [r0, c0] of origins) {
    for (let dr = 0; dr < 7; dr++) {
      for (let dc = 0; dc < 7; dc++) {
        const expectDark =
          dr === 0 || dr === 6 || dc === 0 || dc === 6 ||
          (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4);
        assert.equal(
          m[r0 + dr][c0 + dc],
          expectDark ? 1 : 0,
          'finder mismatch at (' + (r0 + dr) + ',' + (c0 + dc) + ')',
        );
      }
    }
  }
  // Check 1-module white separators around top-left finder
  for (let i = 0; i < 8; i++) {
    assert.equal(m[7][i], 0, 'top-left bottom separator');
    assert.equal(m[i][7], 0, 'top-left right separator');
  }
  // Check alternating timing patterns (row 6 & col 6, indices 8..n-9)
  for (let i = 8; i < n - 8; i++) {
    const exp = i % 2 === 0 ? 1 : 0;
    assert.equal(m[6][i], exp, 'row timing mismatch at ' + i);
    assert.equal(m[i][6], exp, 'col timing mismatch at ' + i);
  }
  // Check mandatory dark module
  assert.equal(m[n - 8][8], 1, 'dark module must be 1');
}

for (const ecc of ['L', 'M', 'Q', 'H']) {
  const qr = cat.encodeQrMatrix('https://docs.example.com/pcb-v2?lang=zh&板卡=主控', ecc);
  assertValidQrMatrix(qr);
  assert.equal(qr.ecc, ecc);
  assert.ok(qr.version >= 2 && qr.version <= 15);
}

// 2) Verify all 7 CaoLiao QR categories generate standard structured payloads & valid QR matrices
const qrMark = cat.getMarkById('qr_code');
assert.ok(qrMark, 'qr_code mark missing');
assert.equal(qrMark.category, 'code_label');
assert.equal(qrMark.dynamicAspect, true);

const catCases = [
  {
    params: { qrCategory: 'text', qrText: '测试板卡 REV 2.0' },
    check: (p) => p.includes('测试板卡 REV 2.0'),
  },
  {
    params: { qrCategory: 'url', qrUrl: 'github.com/eprjphys/board' },
    check: (p) => p === 'https://github.com/eprjphys/board',
  },
  {
    params: {
      qrCategory: 'asset',
      assetName: 'PSU-CTRL',
      assetModel: 'EP-500',
      assetSn: 'SN9988',
      assetDate: '2026-12',
      assetFw: 'V2.3',
    },
    check: (p) =>
      p.includes('设备: PSU-CTRL') && p.includes('SN: SN9988') && p.includes('固件: V2.3'),
  },
  {
    params: {
      qrCategory: 'vcard',
      vcName: 'Li Ming',
      vcOrg: 'EprjLab',
      vcTitle: 'EE',
      vcTel: '+86-13900001111',
      vcEmail: 'ee@test.cn',
      vcUrl: 'https://test.cn',
    },
    check: (p) =>
      p.startsWith('BEGIN:VCARD')
      && p.includes('FN:Li Ming')
      && p.includes('TEL:+86-13900001111')
      && p.endsWith('END:VCARD'),
  },
  {
    params: { qrCategory: 'wifi', wifiSsid: 'Lab;WiFi', wifiAuth: 'WPA', wifiPass: 'p@ss:123' },
    check: (p) => p === 'WIFI:T:WPA;S:Lab\\;WiFi;P:p@ss\\:123;;',
  },
  {
    params: { qrCategory: 'contact', contactType: 'tel', contactValue: '+86 400 800 1234' },
    check: (p) => p === 'tel:+864008001234',
  },
  {
    params: {
      qrCategory: 'contact',
      contactType: 'mailto',
      contactValue: 'hw@example.com',
      contactSubject: 'Support',
    },
    check: (p) => p === 'mailto:hw@example.com?subject=Support',
  },
  {
    params: {
      qrCategory: 'trace',
      traceBatch: 'LOT-99',
      traceOrder: 'WO-10',
      traceInspector: 'QA-1',
      traceDate: '2026-12-14',
    },
    check: (p) => p.includes('LOT: LOT-99') && p.includes('WO: WO-10') && p.includes('QA: QA-1'),
  },
];

for (const tc of catCases) {
  const built = cat.buildQrPayload(tc.params);
  assert.ok(
    tc.check(built.payload),
    'payload mismatch for ' + tc.params.qrCategory + ': ' + built.payload,
  );
  const qr = cat.encodeQrMatrix(built.payload, 'M');
  assertValidQrMatrix(qr);
  const svg = qrMark.renderSvg(tc.params);
  assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>') && svg.includes('<path d="M'));
}

// 3) Verify Barcode encoders: Code 128, Code 39, EAN-13
const bc128 = cat.encodeBarcode('SN-2026-0001', 'code128');
assert.equal(bc128.symbology, 'code128');
assert.equal(bc128.encodedText, 'SN-2026-0001');
assert.equal((bc128.totalModules - 2) % 11, 0, 'Code 128 totalModules must be 11*k + 2');
assert.ok(bc128.bars.length >= 12);

const bc39 = cat.encodeBarcode('pcb-rev2', 'code39');
assert.equal(bc39.symbology, 'code39');
assert.equal(bc39.encodedText, 'PCB-REV2');
assert.equal(bc39.hriText, '*PCB-REV2*');
assert.ok(bc39.bars.length === (bc39.encodedText.length + 2) * 5);

const bcEan1 = cat.encodeBarcode('400638133393', 'ean13');
assert.equal(bcEan1.encodedText, '4006381333931', 'EAN-13 check digit mismatch');
assert.equal(bcEan1.totalModules, 95, 'EAN-13 must be exactly 95 modules');
const bcEan2 = cat.encodeBarcode('690123456789', 'ean13');
assert.equal(bcEan2.encodedText, '6901234567892', 'EAN-13 check digit mismatch');

// 4) Verify all 5 layout placements, borders, polarity, XSS escaping & dynamic aspect in renderer
const bcMark = cat.getMarkById('barcode');
assert.ok(bcMark, 'barcode mark missing');

const qrAspects = {};
for (const layout of ['code_only', 'code_top', 'code_bottom', 'code_left', 'code_right']) {
  const params = {
    qrCategory: 'url', qrUrl: 'https://example.com', layout,
    labelTitle: 'MAIN BOARD', labelSubtitle: 'REV 1.0', borderFrame: 'rounded',
  };
  const svg = qrMark.renderSvg(params);
  assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'));
  if (layout !== 'code_only') {
    assert.ok(svg.includes('MAIN BOARD'), 'missing title in layout ' + layout);
  }
  const composed = ren.composeStripSvg([{ mark: qrMark, params }], { heightMm: 12 });
  qrAspects[layout] = composed.widthMm / composed.heightMm;
  assert.ok(Math.abs(qrAspects[layout] - (composed.viewBoxW / composed.viewBoxH)) < 1e-3);
}
assert.ok(
  qrAspects.code_left > qrAspects.code_only * 1.4,
  'code_left should be wider than code_only',
);
assert.ok(
  qrAspects.code_right > qrAspects.code_only * 1.4,
  'code_right should be wider than code_only',
);
assert.ok(qrAspects.code_top < qrAspects.code_only, 'code_top should be taller than code_only');
assert.ok(
  qrAspects.code_bottom < qrAspects.code_only,
  'code_bottom should be taller than code_only',
);

// Inverted polarity uses <mask> cutout
const invQrSvg = qrMark.renderSvg({
  qrCategory: 'text', qrText: 'INV', polarity: 'inverted', layout: 'code_only',
});
assert.ok(invQrSvg.includes('<mask id="silk-qr-inv-'), 'inverted QR should use SVG mask cutout');

const invBcSvg = bcMark.renderSvg({
  symbology: 'code128', barcodeValue: 'TEST-01', polarity: 'inverted', layout: 'code_left',
});
assert.ok(
  invBcSvg.includes('<mask id="silk-bc-inv-'),
  'inverted Barcode should use SVG mask cutout',
);

// XSS escaping on QR and Barcode titles
const xss = '<script>alert(1)</script>&';
const xssQr = qrMark.renderSvg({
  qrCategory: 'text', qrText: 'SAFE', layout: 'code_top', labelTitle: xss,
});
assert.ok(!xssQr.includes('<script>') && xssQr.includes('&lt;script&gt;'));
const xssBc = bcMark.renderSvg({
  symbology: 'code128', barcodeValue: 'ABC-123', layout: 'code_bottom', labelTitle: xss,
});
assert.ok(!xssBc.includes('<script>') && xssBc.includes('&lt;script&gt;'));

// Dynamic DFM check: very small QR triggers JLC_MIN_STROKE_015MM
const dfmSmallQr = ren.evaluateDfm(
  [{
    mark: qrMark,
    params: { qrCategory: 'url', qrUrl: 'https://example.com', layout: 'code_only' },
  }],
  4.0,
);
assert.equal(dfmSmallQr.level, 'warn');
assert.ok(dfmSmallQr.checks.some((c) => c.code === 'STATUTORY_MIN_HEIGHT'));

process.stdout.write(JSON.stringify({ ok: true, qrAspects }) + '\n');
"""


@pytest.mark.node
def test_qr_code_and_barcode_generators_and_layouts(tmp_path: Path) -> None:
    result = _run_node(
        tmp_path, "qr_barcode_harness.cjs", _QR_BARCODE_HARNESS, CATALOG_JS, RENDERER_JS
    )
    assert result["ok"] is True

    # Verify UI wiring in workbench source files
    wb_html = (EXT_DIR / "iframe" / "src" / "html" / "silkscreen_workbench.html").read_text(
        encoding="utf-8"
    )
    wb_js = (EXT_DIR / "iframe" / "src" / "js" / "silkscreen_workbench.js").read_text(
        encoding="utf-8"
    )
    wb_css = (EXT_DIR / "iframe" / "src" / "css" / "silkscreen_workbench.css").read_text(
        encoding="utf-8"
    )
    assert "silkParamSummary" in wb_html
    assert "二维码 / 条形码" in wb_html
    assert "updateParamSummary" in wb_js
    assert "isParamVisible" in wb_js
    assert "qr_code" in wb_js
    assert ".silk-param-summary" in wb_css
    assert ".silk-param-field.full-width" in wb_css


def test_fetch_silkscreen_svgs_license_allowlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetcher = _load_fetch_silkscreen_module()

    for allowed in (
        "Public domain",
        "public domain",
        "  Public   Domain ",
        "PD",
        "CC0",
        "cc0",
        "CC0 1.0",
    ):
        assert fetcher.validate_license_hint(allowed, "sample_mark") == allowed.strip()

    for rejected in (
        "CC BY-SA 3.0",
        "cc-by-sa-3.0",
        "CC BY-SA 4.0",
        "GPL",
        "GPLv3",
        "LGPL",
        "LGPL-2.1",
        "CC BY-NC 4.0",
        "NC",
        "CC BY 4.0",
        "Unknown",
        "",
        None,
    ):
        with pytest.raises(ValueError):
            fetcher.validate_license_hint(rejected, "sample_mark")

    spec = fetcher.MarkSpec(
        "test_mark",
        "Test_Mark.svg",
        "safety",
        "Wikimedia Commons / Test",
        "https://example.org/spec",
        "Test Spec",
    )

    # fetch_commons_metadata must reject copyleft LicenseShortName from Commons API
    api_payload = {
        "query": {
            "pages": {
                "1": {
                    "title": "File:Test_Mark.svg",
                    "imageinfo": [
                        {
                            "mime": "image/svg+xml",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Test_Mark.svg",
                            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Test_Mark.svg",
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC BY-SA 3.0"},
                            },
                        }
                    ],
                }
            }
        }
    }
    monkeypatch.setattr(
        fetcher,
        "_http_get_bytes",
        lambda _url: json.dumps(api_payload).encode("utf-8"),
    )
    with pytest.raises(ValueError, match="disallowed"):
        fetcher.fetch_commons_metadata((spec,))

    # _load_cached_metadata must also reject copyleft license_hint in cached manifest.json
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "test_mark.svg").write_text("<svg/>", encoding="utf-8")
    cached_manifest = tmp_path / "manifest.json"
    cached_manifest.write_text(
        json.dumps(
            {
                "marks": {
                    "test_mark": {
                        "filename": "Test_Mark.svg",
                        "source_url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Test_Mark.svg",
                        "description_url": "https://commons.wikimedia.org/wiki/File:Test_Mark.svg",
                        "license_hint": "cc-by-sa-3.0",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(fetcher, "MANIFEST_PATH", cached_manifest)
    monkeypatch.setattr(fetcher, "RAW_DIR", raw_dir)
    with pytest.raises(ValueError, match="disallowed"):
        fetcher._load_cached_metadata((spec,))

